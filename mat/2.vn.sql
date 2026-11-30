/*
  VN 检索/过滤物化表与规范化 ID 关联表。
  - vn_summary 仅保留精简展示字段，不再内嵌冗长的全别名检索数组。
  - 检索统一通过 vn_tag_ids / vn_staff_ids / vn_producer_ids / char_vn_ids / char_va_ids 进行精确 ID 匹配。
*/

DROP TABLE IF EXISTS vn_summary;
DROP TABLE IF EXISTS vn_tag_ids;
DROP TABLE IF EXISTS vn_char_ids;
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
-- 只使用未忽略、非谎报、可检索/适用标签；按投票强度和人数综合排序。
RankedTags AS (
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
  GROUP BY
    tv.vid,
    tv.tag
),
-- 展示列仅聚合作品直接命中的 Top 15 准确标签（不含祖先父标签），避免展示噪音。
AggTopTagDisplay AS (
  SELECT
    rt.vid AS vn_id,
    array_agg(t.name ORDER BY rt.rn) AS top_tag_names
  FROM RankedTags AS rt
  JOIN tags AS t ON rt.tag = t.id
  WHERE rt.rn <= 15
  GROUP BY rt.vid
),
PrimaryCharName AS (
  SELECT
    id,
    COALESCE(name, latin, id) AS name
  FROM (
    SELECT
      id,
      name,
      latin,
      ROW_NUMBER() OVER (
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
MainCharDisplay AS (
  SELECT
    cv.vid AS vn_id,
    array_agg(DISTINCT COALESCE(pcn.name, cv.id)) AS main_character_names
  FROM chars_vns AS cv
  LEFT JOIN PrimaryCharName AS pcn ON cv.id = pcn.id
  WHERE cv.role IN ('main', 'primary')
  GROUP BY cv.vid
),
KeyStaffDisplay AS (
  SELECT
    vn_id,
    array_agg(DISTINCT staff_name || ' (' || work_notes || ')') AS key_staff_names
  FROM (
    SELECT
      vn_id,
      staff_id,
      staff_name,
      string_agg(work_note, ', ' ORDER BY work_note) AS work_notes
    FROM (
      SELECT DISTINCT
        vs.id AS vn_id,
        sa_credited.id AS staff_id,
        COALESCE(sa_main.name, sa_credited.name) AS staff_name,
        CASE
          WHEN NULLIF(trim(vs.note), '') IS NOT NULL
            THEN CAST(vs.role AS VARCHAR) || ': ' || trim(vs.note)
          ELSE CAST(vs.role AS VARCHAR)
        END AS work_note
      FROM vn_staff AS vs
      JOIN staff_alias AS sa_credited ON vs.aid = sa_credited.aid
      LEFT JOIN staff AS s ON sa_credited.id = s.id
      LEFT JOIN staff_alias AS sa_main ON s.main = sa_main.aid
      WHERE vs.role IN ('scenario', 'chardesign', 'art', 'music', 'songs', 'director')
    ) AS staff_work_notes
    GROUP BY
      vn_id,
      staff_id,
      staff_name
  ) AS staff_entries
  GROUP BY vn_id
),
AggProducerDisplay AS (
  SELECT
    rvn.vid AS vn_id,
    array_agg(DISTINCT p.name) AS producer_names
  FROM releases_vn AS rvn
  JOIN releases_producers AS rp ON rvn.id = rp.id
  JOIN producers AS p ON rp.pid = p.id
  GROUP BY rvn.vid
),
AggEngines AS (
  SELECT
    rvn.vid AS vn_id,
    array_agg(DISTINCT e.name) AS engines
  FROM releases_vn AS rvn
  JOIN releases AS r ON rvn.id = r.id
  JOIN engines AS e ON r.engine = e.id
  GROUP BY rvn.vid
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
  v.c_image AS c_image,
  v.description AS description,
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
  ra.is_uncensored,
  COALESCE(mcd.main_character_names, []::VARCHAR[]) AS character_names,
  COALESCE(ksd.key_staff_names, []::VARCHAR[]) AS key_staff_names,
  COALESCE(atd.top_tag_names, []::VARCHAR[]) AS tag_names,
  COALESCE(apd.producer_names, []::VARCHAR[]) AS producer_names,
  COALESCE(ae.engines, []::VARCHAR[]) AS engines
FROM vn AS v
CROSS JOIN global_stats AS gs
LEFT JOIN PrimaryTitle AS pt ON v.id = pt.id
LEFT JOIN MainCharDisplay AS mcd ON v.id = mcd.vn_id
LEFT JOIN KeyStaffDisplay AS ksd ON v.id = ksd.vn_id
LEFT JOIN AggTopTagDisplay AS atd ON v.id = atd.vn_id
LEFT JOIN AggProducerDisplay AS apd ON v.id = apd.vn_id
LEFT JOIN AggEngines AS ae ON v.id = ae.vn_id
LEFT JOIN ReleaseAggregs AS ra ON v.id = ra.vn_id
LEFT JOIN vn_years AS vy ON v.id = vy.vid
LEFT JOIN AggVNAliases AS vna ON v.id = vna.id;

-- 规范化 ID 关联表（含所有可检索父级标签闭包，支持精确高速检索）
CREATE TABLE vn_tag_ids AS
WITH RECURSIVE
RankedTags AS (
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
),
AllTagAncestors AS (
  SELECT vid, tag FROM RankedTags WHERE rn <= 15
  UNION
  SELECT ata.vid, tp.parent FROM AllTagAncestors AS ata JOIN tags_parents AS tp ON ata.tag = tp.id
)
SELECT DISTINCT
  ata.vid AS vn_id,
  ata.tag AS tag_id
FROM AllTagAncestors AS ata
JOIN tags AS t ON ata.tag = t.id
WHERE t.searchable = true;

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
