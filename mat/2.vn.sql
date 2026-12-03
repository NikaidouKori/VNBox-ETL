/*
  VN 检索/过滤物化表与规范化 ID 关联表（精简版，不含离线简介/封面/引擎/冗余人员展示列）。
  - vn_tag_ids 仅存直接命中的 Top 15 标签（含 rank）；父子继承关系由 tag_parents DAG 表达。
  - 检索统一通过 vn_tag_ids / vn_staff_ids / vn_producer_ids / char_vn_ids / char_va_ids 进行精确 ID 匹配。
*/

DROP TABLE IF EXISTS vn_summary;
DROP TABLE IF EXISTS vn_tag_ids;
DROP TABLE IF EXISTS tag_parents;
DROP TABLE IF EXISTS vn_staff_ids;
DROP TABLE IF EXISTS vn_producer_ids;

CREATE TABLE vn_summary AS
WITH
-- 每个 VN 选择一个稳定展示标题，避免 vn_titles join 造成重复行。
PrimaryTitle AS (
  SELECT
    id,
    title,
    latin
  FROM (
    SELECT
      vt.id,
      vt.title,
      vt.latin,
      ROW_NUMBER() OVER (
        PARTITION BY vt.id
        ORDER BY
          CASE
            WHEN vt.lang = v.olang THEN 1
            WHEN vt.lang = 'en' THEN 2
            WHEN vt.lang = 'ja' THEN 3
            ELSE 99
          END,
          CASE WHEN vt.official THEN 0 ELSE 1 END,
          vt.lang
      ) AS rn
    FROM vn_titles AS vt
    JOIN vn AS v ON vt.id = v.id
  )
  WHERE rn = 1
),
ReleaseAggregs AS (
  SELECT
    rvn.vid AS vn_id,
    MIN(CASE WHEN r.released > 0 THEN r.released END) AS earliest_release_date,
    COALESCE(bool_or(r.has_ero), false) AS has_ero,
    COALESCE(bool_or(COALESCE(r.uncensored, false)), false) AS is_uncensored
  FROM releases_vn AS rvn
  JOIN releases AS r ON rvn.id = r.id
  GROUP BY rvn.vid
),
vn_years AS (
  SELECT
    vn_id AS vid,
    MIN(CASE WHEN earliest_release_date >= 10000000 THEN earliest_release_date // 10000 END) AS first_year
  FROM ReleaseAggregs
  GROUP BY vn_id
),
global_stats AS (
  SELECT
    COALESCE(AVG(c_average), 0) AS global_avg,
    100.0 AS threshold
  FROM vn
  WHERE c_votecount > 0 AND c_average IS NOT NULL
),
AggVNAliases AS (
  SELECT
    id,
    array_agg(DISTINCT normed_name) AS aliases
  FROM norm_name
  WHERE entity_type = 'vn'
  GROUP BY id
)
SELECT
  v.id AS id,
  COALESCE(pt.title, pt.latin, v.id) AS titles,
  COALESCE(vna.aliases, []::VARCHAR[]) AS alias,
  v.c_rating AS rating,
  v.c_average AS average,
  v.c_votecount AS votecount,
  ROUND(
    (
      (CAST(COALESCE(v.c_votecount, 0) AS DOUBLE) / (COALESCE(v.c_votecount, 0) + gs.threshold)) * COALESCE(v.c_average, gs.global_avg)
      +
      (gs.threshold / (COALESCE(v.c_votecount, 0) + gs.threshold)) * gs.global_avg
    ) * (
      CASE
        WHEN v.c_rating >= 800 AND v.c_votecount >= 1500 THEN 1.0
        WHEN vy.first_year >= 2015 THEN 1.0
        WHEN vy.first_year >= 2010 THEN 0.9
        WHEN vy.first_year >= 2000 THEN 0.75
        ELSE 0.5
      END
    ),
    2
  ) AS score,
  v.length AS length,
  v.devstatus AS devstatus,
  CAST(v.olang AS VARCHAR) AS olang,
  ra.earliest_release_date AS release_date,
  ra.has_ero,
  ra.is_uncensored
FROM vn AS v
CROSS JOIN global_stats AS gs
LEFT JOIN PrimaryTitle AS pt ON v.id = pt.id
LEFT JOIN ReleaseAggregs AS ra ON v.id = ra.vn_id
LEFT JOIN vn_years AS vy ON v.id = vy.vid
LEFT JOIN AggVNAliases AS vna ON v.id = vna.id;

-- 仅存作品直接命中的 Top 15 可检索标签（父级祖先由客户端通过 tag_parents DAG 动态展开）
CREATE TABLE vn_tag_ids AS
WITH RankedTags AS (
  SELECT
    tv.vid,
    tv.tag,
    ROW_NUMBER() OVER (
      PARTITION BY tv.vid
      ORDER BY
        SUM(CASE WHEN tv.vote > 0 THEN tv.vote ELSE 0 END) DESC,
        COUNT(*) DESC,
        AVG(tv.vote) DESC,
        tv.tag
    ) AS rn
  FROM tags_vn AS tv
  JOIN tags AS t ON tv.tag = t.id
  WHERE
    tv.ignore = false
    AND COALESCE(tv.lie, false) = false
    AND tv.vote > 0
    AND t.searchable = true
    AND t.applicable = true
  GROUP BY tv.vid, tv.tag
)
SELECT
  vid AS vn_id,
  tag AS tag_id,
  CAST(rn AS TINYINT) AS rank
FROM RankedTags
WHERE rn <= 15;

-- 可检索标签的父子 DAG 边（parent_id -> child_id）
CREATE TABLE tag_parents AS
SELECT DISTINCT
  tp.parent AS parent_id,
  tp.id AS child_id
FROM tags_parents AS tp
JOIN tags AS p ON tp.parent = p.id
JOIN tags AS c ON tp.id = c.id
WHERE p.searchable = true AND c.searchable = true;

-- 保留全部人员参与记录与职位角色，支持按角色或任意职位检索
CREATE TABLE vn_staff_ids AS
SELECT DISTINCT
  vs.id AS vn_id,
  s.id AS staff_id,
  CAST(vs.role AS VARCHAR) AS role
FROM vn_staff AS vs
JOIN staff_alias AS sa_credited ON vs.aid = sa_credited.aid
JOIN staff AS s ON sa_credited.id = s.id;

CREATE TABLE vn_producer_ids AS
SELECT DISTINCT
  rvn.vid AS vn_id,
  rp.pid AS producer_id
FROM releases_vn AS rvn
JOIN releases_producers AS rp ON rvn.id = rp.id;
