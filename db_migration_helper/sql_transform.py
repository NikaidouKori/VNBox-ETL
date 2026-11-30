import re
from pathlib import Path


def transform_import_sql(import_sql: str, schema_sql: str, temp_base: Path) -> str:
    import_sql = import_sql.replace("DOMAIN", "TYPE")
    import_sql = import_sql.replace("language", "lang")
    schema_sql = schema_sql.replace("language", "lang")
    schema_sql = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\[\]", "VARCHAR", schema_sql)
    import_sql = re.sub(r"CHECK.*?;", ";", import_sql, flags=re.IGNORECASE | re.DOTALL)
    import_sql = re.sub(r"ALTER.*?;", "", import_sql, flags=re.IGNORECASE | re.DOTALL)
    import_sql = re.sub(
        r"\\copy\s+(\w+)\s+from\s+'([^']+)'",
        r"COPY \1 FROM '\2' (FORMAT 'csv', DELIMITER '\t', HEADER false, QUOTE '', ESCAPE '', NULL '\\N')",
        import_sql,
        flags=re.IGNORECASE,
    )
    import_sql = re.sub(
        r"SELECT.*?endif", schema_sql, import_sql, flags=re.DOTALL | re.IGNORECASE
    )

    copy_from_re = re.compile(
        r"COPY\s+(\w+)\s+FROM\s+'([^']+)'(?:\s*\([^)]*\))?",
        flags=re.IGNORECASE,
    )

    def _abs_copy(m: re.Match) -> str:
        tbl = m.group(1)
        rel = m.group(2)
        abs_path = (temp_base / rel).resolve()
        return (
            f"COPY {tbl} FROM '{abs_path.as_posix()}' "
            "(FORMAT 'csv', DELIMITER '\t', HEADER false, QUOTE '', ESCAPE '', NULL '\\N');"
        )

    return copy_from_re.sub(_abs_copy, import_sql)
