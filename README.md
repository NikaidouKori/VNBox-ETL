# vndb-etl

将 VNDB 官方 PostgreSQL Dump (`vndb-db-latest.tar.zst`) 转换为 VNBox 检索功能使用的只读 DuckDB 数据库 (`data.duckdb` / `data.duckdb.zst`)。

## 本地运行

```bash
pip install -r requirements.txt
python db_migration_helper.py vndb-db-latest.tar.zst ./out --compress --manifest ./out/manifest.json
```

## GitHub Actions

内置工作流 `.github/workflows/vndb-etl.yml`：
- 每周日 UTC 03:00 自动拉取最新 VNDB Dump 并构建。
- 支持在 Actions 页面手动触发 (`workflow_dispatch`)。
- 自动将 `data.duckdb.zst` 与 `manifest.json` 发布到固定 Release Tag `vndb-data-latest`。
