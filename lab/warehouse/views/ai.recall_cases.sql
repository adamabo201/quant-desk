-- The past cases the AI jobs recall (lab/analyst/recall.py, #2763): each scored shadow idea with its first score and
-- the symbol, triggers and regime it matches on (null on rows written before #2763), and each desk_brief lesson.
-- needs: desk.records
CREATE VIEW ai.recall_cases AS
WITH ideas AS (
    SELECT body::JSON AS idea FROM desk.records WHERE stream = 'shadow_ideas'
), scores AS (
    SELECT idea_id, arg_min(score, id) AS score
    FROM (SELECT id, body::JSON ->> 'idea_id' AS idea_id, body AS score FROM desk.records
          WHERE stream = 'shadow_idea_scores')
    GROUP BY idea_id
)
SELECT 'idea' AS kind, CAST(idea ->> 'decided_at' AS TIMESTAMPTZ) AS at, upper(idea ->> 'symbol') AS symbol,
       CAST(idea -> 'triggers' AS VARCHAR) AS triggers, idea ->> 'regime' AS regime, idea ->> 'thesis' AS text,
       TRY_CAST(s.score::JSON ->> 'return_pct' AS DOUBLE) AS return_pct,
       TRY_CAST(s.score::JSON ->> 'excess_pct' AS DOUBLE) AS excess_pct
FROM ideas
JOIN scores s ON s.idea_id = (ideas.idea ->> 'id')  -- parenthesised: = binds before ->>
UNION ALL
SELECT 'lesson', CAST(b ->> 'at' AS TIMESTAMPTZ), NULL, NULL, b ->> 'regime', b -> 'receipt' ->> 'lesson', NULL, NULL
FROM (SELECT body::JSON AS b FROM desk.records WHERE stream = 'analyst/history')
WHERE (b ->> 'kind') = 'brief' AND (b -> 'receipt' ->> 'lesson') IS NOT NULL;  -- parenthesised, as above
