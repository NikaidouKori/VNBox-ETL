/*
  Disambiguate color traits whose direct parent is an eye/hair category.

  The downstream summary/index scripts aggregate trait names directly. Plain
  color names such as "Blue" or "Brown" are ambiguous when they are used under
  both eye and hair parent traits, so append the parent-specific suffix here.

  This script is intentionally idempotent: names already ending in Eyes/Hair
  are left unchanged.
*/

WITH color_words(color_name) AS (
  VALUES
    ('amber'),
    ('aqua'),
    ('auburn'),
    ('beige'),
    ('black'),
    ('blond'),
    ('blonde'),
    ('blue'),
    ('brown'),
    ('cyan'),
    ('gold'),
    ('golden'),
    ('gray'),
    ('green'),
    ('grey'),
    ('orange'),
    ('pink'),
    ('purple'),
    ('red'),
    ('silver'),
    ('violet'),
    ('white'),
    ('yellow')
),
ParentKinds AS (
  SELECT
    t.id,
    CASE
      WHEN lower(p.name) LIKE '%eye%' THEN ' Eyes'
      WHEN lower(p.name) LIKE '%hair%' THEN ' Hair'
    END AS suffix
  FROM traits AS t
  JOIN color_words AS cw ON lower(trim(t.name)) = cw.color_name
  JOIN traits_parents AS tp ON tp.id = t.id
  JOIN traits AS p ON p.id = tp.parent
  WHERE
    lower(p.name) LIKE '%eye%'
    OR lower(p.name) LIKE '%hair%'
),
Targets AS (
  SELECT
    id,
    max(suffix) AS suffix
  FROM ParentKinds
  GROUP BY id
  HAVING count(DISTINCT suffix) = 1
)
UPDATE traits AS t
SET name = t.name || targets.suffix
FROM Targets AS targets
WHERE
  t.id = targets.id
  AND lower(t.name) NOT LIKE '% eyes'
  AND lower(t.name) NOT LIKE '% hair';
