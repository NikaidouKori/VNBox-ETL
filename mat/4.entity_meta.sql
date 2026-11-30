/*
  统一实体元数据表 (entity_meta)。
  为所有 6 类实体提供规范主名、拉丁名、热度分数 (score) 和简短提示 (hint)，
  用于 search_entities 按 ID 去重、结合热度排序，以及 get_detail 获取标签/特征/人员/制作商信息。
*/
DROP TABLE IF EXISTS entity_meta;

CREATE TABLE entity_meta AS
WITH
TagCounts AS (
  SELECT tag_id AS id, COUNT(*)::DOUBLE AS cnt
  FROM vn_tag_ids
  GROUP BY tag_id
),
TraitCounts AS (
  SELECT trait_id AS id, COUNT(*)::DOUBLE AS cnt
  FROM char_trait_ids
  GROUP BY trait_id
),
StaffCounts AS (
  SELECT staff_id AS id, COUNT(DISTINCT vn_id)::DOUBLE AS cnt
  FROM (
    SELECT staff_id, vn_id FROM vn_staff_ids
    UNION ALL
    SELECT va_id AS staff_id, vn_id FROM char_va_ids
  )
  GROUP BY staff_id
),
ProducerCounts AS (
  SELECT producer_id AS id, COUNT(*)::DOUBLE AS cnt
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
-- Visual Novels
SELECT
  'vn' AS entity_type,
  v.id,
  v.titles AS primary_name,
  NULL::VARCHAR AS latin_name,
  COALESCE(v.score, 0.0) AS score,
  concat_ws(
    ' | ',
    CASE WHEN v.release_date >= 10000000 THEN CAST(v.release_date // 10000 AS VARCHAR) END,
    CASE WHEN v.rating IS NOT NULL THEN 'rating ' || CAST(ROUND(v.rating / 100.0, 2) AS VARCHAR) END,
    CASE WHEN v.votecount IS NOT NULL AND v.votecount > 0 THEN CAST(v.votecount AS VARCHAR) || ' votes' END
  ) AS hint
FROM vn_summary AS v

UNION ALL

-- Characters
SELECT
  'char' AS entity_type,
  c.id,
  COALESCE(c.primary_name, c.primary_name_latin, c.id) AS primary_name,
  c.primary_name_latin AS latin_name,
  COALESCE(CAST(c.score AS DOUBLE), 0.0) AS score,
  CASE
    WHEN len(c.appearance_names) > 0 THEN array_to_string(c.appearance_names[1:2], ', ')
    ELSE ''
  END AS hint
FROM char_summary AS c

UNION ALL

-- Tags
SELECT
  'tag' AS entity_type,
  t.id,
  t.name AS primary_name,
  NULL::VARCHAR AS latin_name,
  COALESCE(tc.cnt, 0.0) AS score,
  LEFT(regexp_replace(replace(COALESCE(t.description, ''), '\n', ' '), '\s+', ' ', 'g'), 160) AS hint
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
  COALESCE(tc.cnt, 0.0) AS score,
  LEFT(regexp_replace(replace(COALESCE(t.description, ''), '\n', ' '), '\s+', ' ', 'g'), 160) AS hint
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
  COALESCE(sc.cnt, 0.0) AS score,
  LEFT(regexp_replace(replace(COALESCE(s.description, ''), '\n', ' '), '\s+', ' ', 'g'), 160) AS hint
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
  COALESCE(pc.cnt, 0.0) AS score,
  LEFT(regexp_replace(replace(COALESCE(p.description, ''), '\n', ' '), '\s+', ' ', 'g'), 160) AS hint
FROM producers AS p
LEFT JOIN ProducerCounts AS pc ON p.id = pc.id;
