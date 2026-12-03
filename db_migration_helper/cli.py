import argparse
import json
import shutil
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from .archive import extract_archive, sha256_file
from .duckdb_import import execute_import_sql, execute_material_sql, should_skip_copy
from .sql_transform import transform_import_sql
from .utils import elapsed_ms, log
from .vnidx_export import INDEX_FILENAME, SCHEMA_VERSION, export_vnidx_from_duckdb

# Schema version of the exported search dataset.
# v1: Compact custom binary index (vndb.vnidx, VNX1: delta-varint split-stream postings + DAG +
#     NUL-terminated string blob + Zstd) in a stored ZIP (vndb.zip) with manifest.json.
BUNDLE_FILENAME = "vndb.zip"
BUNDLE_MANIFEST = "manifest.json"
DEFAULT_ZSTD_LEVEL = 19

NON_EMPTY_COUNTS: tuple[str, ...] = ("vns", "chars", "tags", "traits")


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


def verify_counts(counts: dict[str, int]) -> None:
    for key in NON_EMPTY_COUNTS:
        if counts.get(key, 0) <= 0:
            raise RuntimeError(f"Verification failed: core entity count '{key}' is empty")


def write_bundle(
    bundle_dir: Path,
    bundle_path: Path,
    counts: dict[str, int],
    dump_source: str | None,
) -> dict[str, object]:
    index_path = bundle_dir / INDEX_FILENAME
    manifest: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "format": "vnidx",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dump_source": dump_source,
        "index": {
            "file": INDEX_FILENAME,
            "size": index_path.stat().st_size,
            "sha256": sha256_file(index_path),
        },
        "counts": counts,
    }
    (bundle_dir / BUNDLE_MANIFEST).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # vndb.vnidx is already Zstd-compressed, so the ZIP only stores (no double compression).
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(bundle_dir / BUNDLE_MANIFEST, BUNDLE_MANIFEST)
        zf.write(index_path, INDEX_FILENAME)
    size_mb = bundle_path.stat().st_size / 1024 / 1024
    log(f"packed {INDEX_FILENAME} + {BUNDLE_MANIFEST} into {bundle_path.name} ({size_mb:.2f} MiB)")
    return manifest


def write_release_manifest(manifest_path: Path, bundle_path: Path, manifest: dict[str, object]) -> None:
    release = dict(manifest)
    release["bundle"] = {
        "filename": bundle_path.name,
        "size": bundle_path.stat().st_size,
        "sha256": sha256_file(bundle_path),
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(release, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"wrote manifest to {manifest_path}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert VNDB PostgreSQL dump (.tar.zst) into the VNBox VNX1 search index (vndb.zip)."
    )
    parser.add_argument(
        "input",
        type=Path,
        help="Path to VNDB dump (.tar.zst) or temp.duckdb (--materialize-only).",
    )
    parser.add_argument(
        "output_dir",
        type=Path,
        help="Directory where vndb.zip (and optional manifest.json) will be written.",
    )
    parser.add_argument(
        "--materialize-only",
        action="store_true",
        help="Skip archive extraction and raw import; materialize from an existing temp.duckdb.",
    )
    parser.add_argument(
        "--keep-index",
        action="store_true",
        help="Also keep the unpacked index directory in output_dir/vndb/ (the layout the client reads).",
    )
    parser.add_argument(
        "--zstd-level",
        type=int,
        default=DEFAULT_ZSTD_LEVEL,
        help=f"Zstd compression level for VNX1 payload (default: {DEFAULT_ZSTD_LEVEL}).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional path to write manifest.json with size, SHA256 hash, and counts.",
    )
    parser.add_argument(
        "--dump-source",
        type=str,
        default=None,
        help="Optional dump source URL or filename recorded in manifest.json.",
    )
    parser.add_argument(
        "--memory-limit",
        type=str,
        default=None,
        help="Optional DuckDB memory_limit setting during ETL (e.g. '4GB' for CI runners).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=None,
        help="Optional DuckDB thread count during ETL.",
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
    bundle_path = output_dir / BUNDLE_FILENAME

    with tempfile.TemporaryDirectory() as td:
        temp_base = Path(td)
        bundle_dir = output_dir / "vndb" if args.keep_index else temp_base / "vndb"
        if bundle_dir.exists():
            shutil.rmtree(bundle_dir)
        bundle_dir.mkdir(parents=True)
        index_path = bundle_dir / INDEX_FILENAME

        if args.materialize_only:
            temp_db_path: Path = args.input
            log(f"materialize-only temp={temp_db_path!r} output={output_dir!r}")
            conn = duckdb.connect(str(temp_db_path))
        else:
            input_path: Path = args.input
            log(f"start input={input_path!r} output={output_dir!r}")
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
            if not args.materialize_only:
                log("executing import SQL")
                execute_import_sql(conn, import_sql)
            execute_material_sql(conn, mat_dir)
            counts = export_vnidx_from_duckdb(conn, index_path, zstd_level=args.zstd_level)
        finally:
            conn.close()

        verify_counts(counts)
        log("verification passed: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
        manifest = write_bundle(
            bundle_dir,
            bundle_path,
            counts,
            dump_source=args.dump_source or args.input.name,
        )

    if args.manifest is not None:
        write_release_manifest(args.manifest, bundle_path, manifest)

    log(f"done in {elapsed_ms(t0)}ms")


if __name__ == "__main__":
    main()
