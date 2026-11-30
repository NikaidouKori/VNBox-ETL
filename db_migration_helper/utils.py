import re
import sys
import time
from pathlib import Path
from typing import Iterable, Iterator

STMT_RE = re.compile(r";\s*")


def log(message: str) -> None:
    print(f"[dbMigrationHelper] {message}", file=sys.stderr)


def split_statements(sql: str) -> Iterator[str]:
    for raw in STMT_RE.split(sql):
        s = raw.strip()
        if s:
            yield s


def elapsed_ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


def ensure_parent(path: Path) -> None:
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)


def list_sql_files(directory: Path) -> Iterable[Path]:
    if not directory.exists():
        return []
    return sorted(
        [p for p in directory.iterdir() if p.is_file() and p.suffix == ".sql"],
        key=lambda p: p.name,
    )
