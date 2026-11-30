import argparse
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from .archive import compress_file, extract_archive, sha256_file
from .duckdb_import import execute_import_sql, execute_material_sql, should_skip_copy
from .sql_transform import transform_import_sql
from .utils import elapsed_ms, log

# Schema version of the materialized tables exported into data.duckdb.
# Bump this if breaking column/table changes are made in mat/*.sql.
SCHEMA_VERSION = 1

# DuckDB uses row-group min/max zone maps instead of heavy uncompressed ART indexes.
# Sorting each exported table by its primary filter/join key achieves sub-20ms queries
# while keeping data.duckdb compact (~135MB instead of ~900MB with ART indexes) and
# requiring zero external extensions (e.g. fts) at runtime.
EXPORT_TABLE_ORDERS: tuple[tuple[str, str], ...] = (
    ("vn_summary", "score DESC NULLS LAST, id"),
    ("char_summary", "score DESC NULLS LAST, id"),
    ("norm_name", "entity_type, normed_name_lower, id"),
    ("entity_meta", "entity_type, id"),
    ("vn_tag_ids", "tag_id, vn_id"),
    ("vn_staff_ids", "staff_id, vn_id"),
    ("vn_producer_ids", "producer_id, vn_id"),
    ("char_trait_ids", "trait_id, char_id"),
    ("char_vn_ids", "vn_id, char_id"),
    ("char_va_ids", "va_id, char_id"),
)

NON_EMPTY_TABLES: tuple[str, ...] = (
    "vn_summary",
    "char_summary",
    "norm_name",
    "entity_meta",
)


def configure_connection(
    conn: duckdb.DuckDBPyConnection,
    memory_limit: str | None = None,
    threads: int | None = None,
    temp_directory: Path | None = None,
) -> None:
    if memory_limit:
        conn.execute(f"SET memory_limit = '{memory_limit}';")
        log(f"duckdb memory_limit = {memory_limit}")
    if threads and threads > 0:
        conn.execute(f"SET threads = {threads};")
        log(f"duckdb threads = {threads}")
    if temp_directory is not None:
        temp_directory.mkdir(parents=True, exist_ok=True)
        conn.execute(f"SET temp_directory = '{temp_directory.as_posix()}';")


def export_final_database(
    conn: duckdb.DuckDBPyConnection,
    final_db_path: Path,
    storage_version: str | None = "v1.2.0",
) -> None:
    if final_db_path.exists():
        final_db_path.unlink()

    final_db_path.parent.mkdir(parents=True, exist_ok=True)
    log(f"exporting sorted tables to final database: {final_db_path}")

    attach_opts = f" (STORAGE_VERSION '{storage_version}')" if storage_version else ""
    conn.execute(f"ATTACH '{final_db_path.as_posix()}' AS final_db{attach_opts};")

    existing_tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    for table_name, order_by in EXPORT_TABLE_ORDERS:
        if table_name not in existing_tables:
            raise RuntimeError(f"Expected materialized table missing: {table_name}")
        log(f"copying table {table_name} ORDER BY {order_by}")
        conn.execute(
            f"CREATE TABLE final_db.{table_name} AS "
            f"SELECT * FROM main.{table_name} ORDER BY {order_by};"
        )

    conn.execute("CHECKPOINT final_db;")
    conn.execute("DETACH final_db;")


def verify_final_database(final_db_path: Path) -> dict[str, int]:
    log(f"verifying final database (read-only): {final_db_path}")
    conn = duckdb.connect(str(final_db_path), read_only=True)
    try:
        existing_tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
        counts: dict[str, int] = {}
        for table_name, _ in EXPORT_TABLE_ORDERS:
            if table_name not in existing_tables:
                raise RuntimeError(f"Verification failed: table missing: {table_name}")
            row = conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()
            count = int(row[0]) if row else 0
            counts[table_name] = count
            if table_name in NON_EMPTY_TABLES and count <= 0:
                raise RuntimeError(
                    f"Verification failed: core table {table_name} is empty"
                )
        log(
            "verification passed: "
            + ", ".join(f"{k}={v}" for k, v in counts.items())
        )
        return counts
    finally:
        conn.close()


def write_manifest(
    manifest_path: Path,
    final_db_path: Path,
    compressed_path: Path | None,
    table_counts: dict[str, int],
    storage_version: str | None,
    dump_source: str | None,
) -> None:
    manifest: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "duckdb_version": duckdb.__version__,
        "storage_version": storage_version,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dump_source": dump_source,
        "tables": table_counts,
        "database": {
            "filename": final_db_path.name,
            "size": final_db_path.stat().st_size,
            "sha256": sha256_file(final_db_path),
        },
    }
    if compressed_path is not None and compressed_path.exists():
        manifest["compressed"] = {
            "filename": compressed_path.name,
            "format": "zstd",
            "size": compressed_path.stat().st_size,
            "sha256": sha256_file(compressed_path),
        }

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    log(f"wrote manifest to {manifest_path}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert VNDB PostgreSQL dump (.tar.zst) into VNBox DuckDB database."
    )
    parser.add_argument(
        "input",
        type=Path,
        help="Path to VNDB dump (.tar.zst), or temp.duckdb when --materialize-only is set.",
    )
    parser.add_argument(
        "output_dir",
        type=Path,
        help="Directory where data.duckdb (and optional .zst / manifest.json) will be written.",
    )
    parser.add_argument(
        "--materialize-only",
        action="store_true",
        help="Skip archive extraction and raw import; materialize from an existing temp.duckdb.",
    )
    parser.add_argument(
        "--compress",
        action="store_true",
        help="Also compress data.duckdb to data.duckdb.zst using multi-threaded zstd.",
    )
    parser.add_argument(
        "--zstd-level",
        type=int,
        default=15,
        help="Zstd compression level when --compress is enabled (default: 15).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional path to write manifest.json with sizes, SHA256 hashes, and row counts.",
    )
    parser.add_argument(
        "--dump-source",
        type=str,
        default=None,
        help="Optional dump source URL or filename recorded in manifest.json.",
    )
    parser.add_argument(
        "--storage-version",
        type=str,
        default="v1.2.0",
        help="DuckDB STORAGE_VERSION for final data.duckdb (default: v1.2.0; pass empty string to use default).",
    )
    parser.add_argument(
        "--memory-limit",
        type=str,
        default=None,
        help="Optional DuckDB memory_limit setting (e.g. '4GB' for CI runners).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=None,
        help="Optional DuckDB thread count.",
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Keep intermediate temp.duckdb inside output_dir instead of cleaning it up.",
    )
    parser.add_argument(
        "--save-import-sql",
        action="store_true",
        help="Save transformed import.sql inside output_dir for debugging.",
    )
    return parser


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()

    t0 = time.perf_counter()
    mat_dir = Path(__file__).resolve().parent.parent.joinpath("mat")
    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    final_db_path = output_dir / "data.duckdb"
    storage_version = args.storage_version or None

    if args.materialize_only:
        temp_db_path: Path = args.input
        log(f"materialize-only temp={temp_db_path!r} output={output_dir!r}")
        conn = duckdb.connect(str(temp_db_path))
        try:
            configure_connection(
                conn,
                memory_limit=args.memory_limit,
                threads=args.threads,
            )
            execute_material_sql(conn, mat_dir)
            export_final_database(conn, final_db_path, storage_version=storage_version)
        finally:
            conn.close()
    else:
        input_path: Path = args.input
        log(f"start input={input_path!r} output={output_dir!r}")
        with tempfile.TemporaryDirectory() as td:
            temp_base = Path(td)
            import_sql, schema_sql = extract_archive(
                input_path,
                temp_base,
                skip_table_fn=should_skip_copy,
            )
            if not import_sql:
                print("missing import.sql in archive", file=sys.stderr)
                sys.exit(2)
            if not schema_sql:
                print("missing schema_plain.sql in archive", file=sys.stderr)
                sys.exit(3)

            import_sql = transform_import_sql(import_sql, schema_sql, temp_base)
            if args.save_import_sql:
                saved_sql = output_dir / "import.sql"
                saved_sql.write_text(import_sql, encoding="utf-8")
                log(f"saved final import SQL to {saved_sql}")

            temp_db_path = (
                output_dir / "temp.duckdb" if args.keep_temp else temp_base / "temp.duckdb"
            )
            if temp_db_path.exists():
                temp_db_path.unlink()

            conn = duckdb.connect(str(temp_db_path))
            try:
                configure_connection(
                    conn,
                    memory_limit=args.memory_limit,
                    threads=args.threads,
                    temp_directory=temp_base / "duckdb_tmp",
                )
                log("executing import SQL")
                execute_import_sql(conn, import_sql)
                execute_material_sql(conn, mat_dir)
                export_final_database(
                    conn,
                    final_db_path,
                    storage_version=storage_version,
                )
            finally:
                conn.close()

    table_counts = verify_final_database(final_db_path)

    compressed_path: Path | None = None
    if args.compress:
        compressed_path = output_dir / "data.duckdb.zst"
        t_comp = time.perf_counter()
        comp_size = compress_file(
            final_db_path,
            compressed_path,
            level=args.zstd_level,
            threads=-1,
        )
        raw_size = final_db_path.stat().st_size
        ratio = (comp_size / raw_size * 100.0) if raw_size > 0 else 0.0
        log(
            f"compressed {raw_size / 1024 / 1024:.2f} MB -> "
            f"{comp_size / 1024 / 1024:.2f} MB ({ratio:.1f}%) in {elapsed_ms(t_comp)}ms"
        )

    if args.manifest is not None:
        write_manifest(
            manifest_path=args.manifest,
            final_db_path=final_db_path,
            compressed_path=compressed_path,
            table_counts=table_counts,
            storage_version=storage_version,
            dump_source=args.dump_source or args.input.name,
        )

    elapsed = elapsed_ms(t0)
    log(f"done in {elapsed}ms")


if __name__ == "__main__":
    main()
