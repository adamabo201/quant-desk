-- Each AI idea with its outcome: the shadow record joined to its first score (lab/analyst/shadow_ideas.py), open until
-- scored.
-- needs: desk.records
CREATE VIEW ai.shadow_ideas AS
WITH ideas AS (
    SELECT body::JSON AS idea FROM desk.records WHERE stream = 'shadow_ideas'
), scores AS (
    SELECT idea_id, arg_min(score, id) AS score
    FROM (SELECT id, body::JSON ->> 'idea_id' AS idea_id, body AS score FROM desk.records
          WHERE stream = 'shadow_idea_scores')
    GROUP BY idea_id
)
SELECT idea ->> 'id' AS id, CAST(idea ->> 'decided_at' AS TIMESTAMPTZ) AS decided_at, idea ->> 'symbol' AS symbol,
       idea ->> 'side' AS side, TRY_CAST(idea ->> 'conviction' AS DOUBLE) AS conviction, idea ->> 'verdict' AS verdict,
       idea ->> 'model' AS model, idea ->> 'prompt_version' AS prompt_version, idea ->> 'thesis' AS thesis,
       CASE WHEN s.score IS NULL THEN 'open' ELSE 'scored' END AS status,
       TRY_CAST(s.score::JSON ->> 'return_pct' AS DOUBLE) AS return_pct,
       TRY_CAST(s.score::JSON ->> 'excess_pct' AS DOUBLE) AS excess_pct,
       s.score::JSON -> 'exit' ->> 'reason' AS exit_reason
FROM ideas
LEFT JOIN scores s ON s.idea_id = (ideas.idea ->> 'id');  -- parenthesised: = binds before ->>
