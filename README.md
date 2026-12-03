# VNBox-etl

将 VNDB 官方 PostgreSQL Dump (`vndb-db-latest.tar.zst`) 转换为 VNBox 检索功能使用的紧凑二进制索引 (`vndb.zip`，内含 `vndb.vnidx` 与 `manifest.json`)。

## 产物

`vndb.zip` 是仅打包、不再二次压缩的 ZIP（`vndb.vnidx` 负载已由 Zstd 压缩），客户端下载后解包到 `vn_search/vndb/`，由客户端内置的纯 Rust 倒排索引引擎直接加载查询（无需 DuckDB 或外部运行时）：

- `manifest.json`：schema 版本（当前 `1`）、生成时间、数据来源、`vndb.vnidx` 大小与 SHA256，以及实体与关联边统计。
- `vndb.vnidx`（`VNX1` 格式，Delta + ULEB128 差值变长编码 + Zstd 压缩）：
  - **作品与角色列存**：按热度 `score DESC` 分配稠密下标（天然支持 Top-K 提前终止），不包含离线简介，且角色已移除血型/身高/三围等非必要字段。
  - **实体元数据**：`tag` / `trait` / `staff` / `producer` 主名、拉丁名与去重别名（不含任何简介/释义）。
  - **DAG 父子表**：`tag_parents` 与 `trait_parents` 有向无环图，客户端运行时动态展开父级闭包，避免关联表重复膨胀。
  - **关联表**：`vn -> tags`（按 rank 顺序存储，rank 由位置隐含；客户端加载时反建 `tag -> vn`）、`trait -> char`、`staff -> (vn, role)`、`producer -> vn`、`vn -> (char, role)`、`va -> (char, vn)`（vn 以该角色出场作品列表内的序号存储），倒排表按“条数 / 差分下标 / 属性”拆分为独立流，均采用 Delta + ULEB128 编码。
  - **字符串区**：所有字符串以 NUL 结尾、按实体分组集中存放在负载末尾（利于 Zstd 压缩）；同分作品/角色的 ID 采用区间内差分编码。

## 本地运行

```bash
pip install -r requirements.txt
python db_migration_helper.py vndb-db-latest.tar.zst ./out --manifest ./out/manifest.json
```

- `--keep-index`：额外保留解包后的 `out/vndb/` 目录（即客户端读取的布局，可直接复制到 VNBox 的 `resources/vn_search/vndb/`）。
- `--keep-temp` + `--materialize-only`：保留并复用中间库 `temp.duckdb`，只重跑物化与导出。

## GitHub Actions

内置工作流 `.github/workflows/vndb-etl.yml`：
- 每周日 UTC 03:00 自动拉取最新 VNDB Dump 并构建。
- 支持在 Actions 页面手动触发 (`workflow_dispatch`)。
- 自动将 `vndb.zip` 与 `manifest.json` 发布到固定 Release Tag `vndb-data-latest`。
