/*
  非主表实体元数据表 (entity_meta)：仅存 tag / trait / staff / producer 4 类实体。
  - vn 与 char 的名称/分数/提示已直接由 vn_summary / char_summary / char_vn_ids 在运行时生成，不再重复存储。
  - 不存储任何实体简介/说明；tag / trait 按 DAG 后代闭包统计热度。
*/
DROP TABLE IF EXISTS entity_meta;

CREATE TABLE entity_meta AS
WITH RECURSIVE
TagClosure AS (
  SELECT tag_id, vn_id FROM vn_tag_ids
  UNION
  SELECT tp.parent_id AS tag_id, tc.vn_id
  FROM TagClosure AS tc
  JOIN tag_parents AS tp ON tp.child_id = tc.tag_id
),
TagCounts AS (
  SELECT tag_id AS id, COUNT(*)::INTEGER AS cnt
  FROM TagClosure
  GROUP BY tag_id
),
TraitClosure AS (
  SELECT trait_id, char_id FROM char_trait_ids
  UNION
  SELECT tp.parent_id AS trait_id, tc.char_id
  FROM TraitClosure AS tc
  JOIN trait_parents AS tp ON tp.child_id = tc.trait_id
),
TraitCounts AS (
  SELECT trait_id AS id, COUNT(*)::INTEGER AS cnt
  FROM TraitClosure
  GROUP BY trait_id
),
StaffCounts AS (
  SELECT staff_id AS id, COUNT(DISTINCT vn_id)::INTEGER AS cnt
  FROM (
    SELECT staff_id, vn_id FROM vn_staff_ids
    UNION ALL
    SELECT va_id AS staff_id, vn_id FROM char_va_ids
  )
  GROUP BY staff_id
),
ProducerCounts AS (
  SELECT producer_id AS id, COUNT(*)::INTEGER AS cnt
  FROM vn_producer_ids
  GROUP BY producer_id
),
StaffMainAlias AS (
  SELECT
    s.id,
    COALESCE(sa_main.name, sa_any.name, s.id) AS primary_name,
    COALESCE(sa_main.latin, sa_any.latin) AS latin_name
  FROM staff AS s
  LEFT JOIN staff_alias AS sa_main ON s.main = sa_main.aid
  LEFT JOIN (
    SELECT id, MIN(name) AS name, MIN(latin) AS latin
    FROM staff_alias
    GROUP BY id
  ) AS sa_any ON s.id = sa_any.id
)
-- Tags
SELECT
  'tag' AS entity_type,
  t.id,
  t.name AS primary_name,
  NULL::VARCHAR AS latin_name,
  COALESCE(tc.cnt, 0) AS score
FROM tags AS t
LEFT JOIN TagCounts AS tc ON t.id = tc.id
WHERE t.searchable = true

UNION ALL

-- Traits
SELECT
  'trait' AS entity_type,
  t.id,
  t.name AS primary_name,
  NULL::VARCHAR AS latin_name,
  COALESCE(tc.cnt, 0) AS score
FROM traits AS t
LEFT JOIN TraitCounts AS tc ON t.id = tc.id
WHERE t.searchable = true

UNION ALL

-- Staff
SELECT
  'staff' AS entity_type,
  s.id,
  sma.primary_name,
  sma.latin_name,
  COALESCE(sc.cnt, 0) AS score
FROM staff AS s
JOIN StaffMainAlias AS sma ON s.id = sma.id
LEFT JOIN StaffCounts AS sc ON s.id = sc.id

UNION ALL

-- Producers
SELECT
  'producer' AS entity_type,
  p.id,
  COALESCE(p.name, p.latin, p.id) AS primary_name,
  p.latin AS latin_name,
  COALESCE(pc.cnt, 0) AS score
FROM producers AS p
LEFT JOIN ProducerCounts AS pc ON p.id = pc.id;
