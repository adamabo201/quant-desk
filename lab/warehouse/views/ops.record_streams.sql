-- What the desk database holds: rows, first and last record time and source files per log stream (desk.records).
-- needs: desk.records
CREATE VIEW ops.record_streams AS
SELECT stream, count(*) AS rows, min("at") AS first_at, max("at") AS last_at, count(DISTINCT source) AS files
FROM desk.records
GROUP BY stream;
