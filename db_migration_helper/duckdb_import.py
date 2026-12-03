import re
import time
from pathlib import Path

import duckdb

from .utils import elapsed_ms, list_sql_files, log, split_statements

SKIP_COPY_PREFIXES = ("u", "i")
SKIP_COPY_SUBSTRINGS = (
    "entry",
    "ext",
    "rlist",
    "vn_screenshots",
    "votes",
)


def should_skip_copy(table_name: str) -> bool:
    ltn = table_name.lower()
    if ltn.startswith(SKIP_COPY_PREFIXES):
        return True
    return any(token in ltn for token in SKIP_COPY_SUBSTRINGS)


def execute_import_sql(conn: duckdb.DuckDBPyConnection, import_sql: str) -> None:
    is_copy_re = re.compile(r"^\s*COPY\b", flags=re.IGNORECASE)
    tbl_capture_re = re.compile(r"^\s*COPY\s+(\w+)\b", flags=re.IGNORECASE)
    for s in split_statements(import_sql):
        sql = f"{s};"
        if is_copy_re.match(s):
            match_obj = tbl_capture_re.match(s)
            tn = match_obj.group(1) if match_obj else "<unknown>"
            if should_skip_copy(tn):
                log(f"SKIP COPY {tn}")
                continue
            t1 = time.perf_counter()
            conn.execute(sql)
            dt = elapsed_ms(t1)
            log(f"COPY {tn} took {dt}ms")
        else:
            conn.execute(sql)


def execute_material_sql(conn: duckdb.DuckDBPyConnection, mat_dir: Path) -> None:
    for fp in list_sql_files(mat_dir):
        buf = fp.read_text(encoding="utf-8", errors="replace")
        t1 = time.perf_counter()
        for stmt in split_statements(buf):
            conn.execute(f"{stmt};")
        dt = elapsed_ms(t1)
        log(f"material_sql {fp.name} took {dt}ms")
