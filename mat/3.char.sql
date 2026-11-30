/*
  角色检索/过滤物化表与规范化 ID 关联表。
  - char_summary 仅保留精简展示字段，不再内嵌冗长的全别名检索数组。
  - 检索统一通过 char_trait_ids / char_vn_ids / char_va_ids 进行精确 ID 匹配。
*/
DROP TABLE IF EXISTS char_summary;
DROP TABLE IF EXISTS char_trait_ids;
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
-- 展示列仅聚合角色直接标注的非剧透/非谎报特征（不含父特征闭包），避免展示冗余。
BaseTraits AS (
  SELECT DISTINCT
    id AS char_id,
    tid AS trait_id
  FROM chars_traits
  WHERE
    spoil = 0
    AND lie = false
),
AggTraitDisplay AS (
  SELECT
    bt.char_id,
    array_agg(DISTINCT t.name) AS trait_names
  FROM BaseTraits AS bt
  JOIN traits AS t ON bt.trait_id = t.id
  WHERE t.searchable = true
  GROUP BY bt.char_id
),
PrimaryVNTitle AS (
  SELECT
    id,
    COALESCE(title, latin, id) AS title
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
AggVNDisplay AS (
  SELECT
    cv.id AS char_id,
    array_agg(DISTINCT COALESCE(pvt.title, cv.vid)) AS appearance_names
  FROM chars_vns AS cv
  LEFT JOIN PrimaryVNTitle AS pvt ON cv.vid = pvt.id
  GROUP BY cv.id
),
AggVADisplay AS (
  SELECT
    vs.cid AS char_id,
    array_agg(DISTINCT COALESCE(sa_main.name, sa_credited.name)) AS voice_actor_names
  FROM vn_seiyuu AS vs
  JOIN staff_alias AS sa_credited ON vs.aid = sa_credited.aid
  LEFT JOIN staff AS s ON sa_credited.id = s.id
  LEFT JOIN staff_alias AS sa_main ON s.main = sa_main.aid
  GROUP BY vs.cid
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
  c.image AS image,
  COALESCE(alias.all_aliases, []::VARCHAR[]) AS all_aliases,
  c.description,
  COALESCE(trait_display.trait_names, []::VARCHAR[]) AS trait_names,
  COALESCE(vn_display.appearance_names, []::VARCHAR[]) AS appearance_names,
  COALESCE(va_display.voice_actor_names, []::VARCHAR[]) AS voice_actor_names,
  COALESCE(scores.score, 0) AS score,
  CAST(c.bloodt AS VARCHAR) AS bloodt,
  CAST(c.cup_size AS VARCHAR) AS cup_size,
  CAST(c.sex AS VARCHAR) AS sex,
  CAST(c.gender AS VARCHAR) AS gender,
  c.s_bust,
  c.s_waist,
  c.s_hip,
  c.birthday,
  c.height,
  c.weight,
  c.age
FROM
  chars AS c
  LEFT JOIN PrimaryName AS pn ON c.id = pn.id
  LEFT JOIN AggAliases AS alias ON c.id = alias.id
  LEFT JOIN AggTraitDisplay AS trait_display ON c.id = trait_display.char_id
  LEFT JOIN AggVNDisplay AS vn_display ON c.id = vn_display.char_id
  LEFT JOIN AggVADisplay AS va_display ON c.id = va_display.char_id
  LEFT JOIN CharScores AS scores ON c.id = scores.char_id;

-- 规范化 ID 关联表（含所有父级特征闭包，支持精确高速检索）
CREATE TABLE char_trait_ids AS
WITH RECURSIVE BaseTraits AS (
  SELECT id AS char_id, tid AS trait_id FROM chars_traits WHERE spoil = 0 AND lie = false
),
AllTraitAncestors AS (
  SELECT char_id, trait_id FROM BaseTraits
  UNION
  SELECT ata.char_id, tp.parent FROM AllTraitAncestors AS ata JOIN traits_parents AS tp ON ata.trait_id = tp.id
)
SELECT DISTINCT
  ata.char_id,
  ata.trait_id
FROM AllTraitAncestors AS ata
JOIN traits AS t ON ata.trait_id = t.id
WHERE t.searchable = true;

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
