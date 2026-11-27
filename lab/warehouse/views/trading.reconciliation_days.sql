-- One row per settled day's reconciliation verdict (desk.records stream reconciliation, #2816): the newest version of
-- each day. A day re-judged later keeps every version as a record, so counting records would count a day twice.
-- needs: desk.records
CREATE VIEW trading.reconciliation_days AS
SELECT day, recorded_at, status, clean, versions, body
FROM (SELECT json_extract_string(body, '$.day') AS day, "at" AS recorded_at,
             json_extract_string(body, '$.status') AS status, CAST(json_extract(body, '$.clean') AS BOOLEAN) AS clean,
             count(*) OVER (PARTITION BY json_extract_string(body, '$.day')) AS versions, body,
             row_number() OVER (PARTITION BY json_extract_string(body, '$.day') ORDER BY "at" DESC, id DESC) AS newest
      FROM desk.records
      WHERE stream = 'reconciliation')
WHERE newest = 1 AND day IS NOT NULL;
