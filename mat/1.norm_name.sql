/*
  将各个实体的名称字段（包括主名、拉丁名、别名）铺平并规范化到一张 norm_name 表中。
  别名可能包含多行（\n 分隔），在此会被拆分为多条记录。
  同时保存 normed_name_lower 以便进行大小写无关的精确/前缀检索。
*/
DROP TABLE IF EXISTS norm_name;
CREATE TABLE norm_name AS
SELECT
    row_number() OVER () AS fid,
    entity_type,
    id,
    normed_name,
    lower(normed_name) AS normed_name_lower
FROM (
    -- Tags (仅保留可检索标签，包含父级分类标签)
    SELECT DISTINCT 'tag' AS entity_type, t.id, trim(sub.normed_name) AS normed_name
    FROM (
        SELECT id, name AS normed_name FROM tags
        UNION ALL
        SELECT id, unnest(string_split(alias, '\n')) AS normed_name FROM tags
    ) AS sub
    JOIN tags t ON sub.id = t.id
    WHERE t.searchable = true
      AND sub.normed_name IS NOT NULL
      AND trim(sub.normed_name) != ''

    UNION

    -- Characters (角色)
    SELECT DISTINCT 'char' AS entity_type, c.id, trim(sub.normed_name) AS normed_name
    FROM (
        SELECT id, name AS normed_name FROM chars_names
        UNION ALL
        SELECT id, latin AS normed_name FROM chars_names
        UNION ALL
        SELECT id, name AS normed_name FROM chars_alias
        UNION ALL
        SELECT id, latin AS normed_name FROM chars_alias
    ) AS sub
    JOIN chars c ON sub.id = c.id
    WHERE sub.normed_name IS NOT NULL AND trim(sub.normed_name) != ''

    UNION

    -- Traits (仅保留可检索特征，包含父级分类特征)
    SELECT DISTINCT 'trait' AS entity_type, t.id, trim(sub.normed_name) AS normed_name
    FROM (
        SELECT id, name AS normed_name FROM traits
        UNION ALL
        SELECT id, unnest(string_split(alias, '\n')) AS normed_name FROM traits
    ) AS sub
    JOIN traits t ON sub.id = t.id
    WHERE t.searchable = true
      AND sub.normed_name IS NOT NULL
      AND trim(sub.normed_name) != ''

    UNION

    -- Staff (人员)
    SELECT DISTINCT 'staff' AS entity_type, s.id, trim(sub.normed_name) AS normed_name
    FROM (
        SELECT id, name AS normed_name FROM staff_alias
        UNION ALL
        SELECT id, latin AS normed_name FROM staff_alias
    ) AS sub
    JOIN staff s ON sub.id = s.id
    WHERE sub.normed_name IS NOT NULL AND trim(sub.normed_name) != ''

    UNION

    -- Producers (制作方)
    SELECT DISTINCT 'producer' AS entity_type, p.id, trim(sub.normed_name) AS normed_name
    FROM (
        SELECT id, name AS normed_name FROM producers
        UNION ALL
        SELECT id, latin AS normed_name FROM producers
        UNION ALL
        SELECT id, unnest(string_split(alias, '\n')) AS normed_name FROM producers
    ) AS sub
    JOIN producers p ON sub.id = p.id
    WHERE sub.normed_name IS NOT NULL AND trim(sub.normed_name) != ''

    UNION

    -- Visual Novels (作品)
    SELECT DISTINCT 'vn' AS entity_type, v.id, trim(sub.normed_name) AS normed_name
    FROM (
        SELECT id, title AS normed_name FROM vn_titles
        UNION ALL
        SELECT id, latin AS normed_name FROM vn_titles
        UNION ALL
        SELECT id, unnest(string_split(alias, '\n')) AS normed_name FROM vn
    ) AS sub
    JOIN vn v ON sub.id = v.id
    WHERE sub.normed_name IS NOT NULL AND trim(sub.normed_name) != ''
) AS all_norm_names;
