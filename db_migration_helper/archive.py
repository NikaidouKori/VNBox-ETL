import hashlib
import shutil
import tarfile
from pathlib import Path
from typing import Callable

import zstandard as zstd

from .utils import log

COPY_BUFFER_BYTES = 1024 * 1024


def extract_archive(
    input_path: Path,
    temp_base: Path,
    skip_table_fn: Callable[[str], bool] | None = None,
) -> tuple[str, str]:
    import_sql = ""
    schema_sql = ""
    extracted_files = 0
    skipped_files = 0

    with open(input_path, "rb") as f:
        dctx = zstd.ZstdDecompressor()
        with dctx.stream_reader(f) as reader:
            with tarfile.open(fileobj=reader, mode="r|") as tar:
                log("begin iterating tar entries")
                for m in tar:
                    name = m.name
                    if name.endswith("import.sql"):
                        ef = tar.extractfile(m)
                        if ef:
                            import_sql = ef.read().decode("utf-8", errors="replace")
                            log("found import.sql")
                    elif name.endswith("schema_plain.sql"):
                        ef = tar.extractfile(m)
                        if ef:
                            schema_sql = ef.read().decode("utf-8", errors="replace")
                            log("found schema_plain.sql")
                    elif name.startswith("db/"):
                        if m.isdir():
                            (temp_base / name).mkdir(parents=True, exist_ok=True)
                            continue
                        table_name = Path(name).name
                        if skip_table_fn is not None and skip_table_fn(table_name):
                            skipped_files += 1
                            continue
                        target = temp_base / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        ef = tar.extractfile(m)
                        if ef:
                            with open(target, "wb") as out:
                                shutil.copyfileobj(ef, out, length=COPY_BUFFER_BYTES)
                            extracted_files += 1

    log(f"archive extracted: {extracted_files} data files kept, {skipped_files} skipped")
    return import_sql, schema_sql


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(COPY_BUFFER_BYTES):
            h.update(chunk)
    return h.hexdigest()
