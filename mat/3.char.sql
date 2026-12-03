/*
  角色检索/过滤物化表与规范化 ID 关联表（精简版，已移除简介、头像、血型、身高、体重、三围、罩杯、生日、年龄等非必要字段）。
  - char_trait_ids 仅存角色直接标注的非剧透/非谎报特征；父子继承关系由 trait_parents DAG 表达。
  - 检索统一通过 char_trait_ids / char_vn_ids / char_va_ids 进行精确 ID 匹配。
*/
DROP TABLE IF EXISTS char_summary;
DROP TABLE IF EXISTS char_trait_ids;
DROP TABLE IF EXISTS trait_parents;
DROP TABLE IF EXISTS char_vn_ids;
DROP TABLE IF EXISTS char_va_ids;

CREATE TABLE char_summary AS
WITH PrimaryName AS (
  SELECT
    id,
    name,
    latin
  FROM (
    SELECT
      id,
      name,
      latin,
      ROW_NUMBER() OVER(
        PARTITION BY id
        ORDER BY
          CASE
            WHEN lang = 'en' THEN 1
            WHEN lang = 'ja' THEN 2
            ELSE 99
          END,
          lang
      ) AS rn
    FROM chars_names
  )
  WHERE rn = 1
),
AggAliases AS (
  SELECT
    id,
    array_agg(DISTINCT normed_name) AS all_aliases
  FROM norm_name
  WHERE entity_type = 'char'
  GROUP BY id
),
CharScores AS (
  SELECT
    cv.id AS char_id,
    MAX(
      (CASE
        WHEN cv.role = 'main'    THEN 100
        WHEN cv.role = 'primary' THEN 95
        WHEN cv.role = 'side'    THEN 20
        ELSE 5
      END)
      *
      COALESCE(vn_summary.score, 0)
    )::INTEGER AS score
  FROM chars_vns cv
  JOIN vn_summary ON cv.vid = vn_summary.id
  GROUP BY cv.id
)
SELECT
  c.id,
  pn.name AS primary_name,
  pn.latin AS primary_name_latin,
  COALESCE(alias.all_aliases, []::VARCHAR[]) AS all_aliases,
  COALESCE(scores.score, 0) AS score,
  CAST(c.sex AS VARCHAR) AS sex,
  CAST(c.gender AS VARCHAR) AS gender
FROM
  chars AS c
  LEFT JOIN PrimaryName AS pn ON c.id = pn.id
  LEFT JOIN AggAliases AS alias ON c.id = alias.id
  LEFT JOIN CharScores AS scores ON c.id = scores.char_id;

-- 仅存角色直接标注的可检索特征（父级祖先由客户端通过 trait_parents DAG 动态展开）
CREATE TABLE char_trait_ids AS
SELECT DISTINCT
  ct.id AS char_id,
  ct.tid AS trait_id
FROM chars_traits AS ct
JOIN traits AS t ON ct.tid = t.id
WHERE ct.spoil = 0 AND ct.lie = false AND t.searchable = true;

-- 可检索特征的父子 DAG 边（parent_id -> child_id）
CREATE TABLE trait_parents AS
SELECT DISTINCT
  tp.parent AS parent_id,
  tp.id AS child_id
FROM traits_parents AS tp
JOIN traits AS p ON tp.parent = p.id
JOIN traits AS c ON tp.id = c.id
WHERE p.searchable = true AND c.searchable = true;

-- 角色-作品双向关联表（携带 role，同时服务于按角色找作品和按作品找角色）
CREATE TABLE char_vn_ids AS
SELECT DISTINCT
  cv.id AS char_id,
  cv.vid AS vn_id,
  CAST(cv.role AS VARCHAR) AS role
FROM chars_vns AS cv;

-- 角色-声优-作品三元关联表（同时服务于按声优找角色和按声优找作品）
CREATE TABLE char_va_ids AS
SELECT DISTINCT
  vs.cid AS char_id,
  s.id AS va_id,
  vs.id AS vn_id
FROM vn_seiyuu AS vs
JOIN staff_alias AS sa_credited ON vs.aid = sa_credited.aid
JOIN staff AS s ON sa_credited.id = s.id;
