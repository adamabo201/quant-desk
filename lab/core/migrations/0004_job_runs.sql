-- The routine jobs' run log and their anomalies (ops/jobs, #1569). ops/jobs/common.py created these with
-- IF NOT EXISTS before this migration existed, so the same statements here are a no-op on such a database.

CREATE TABLE IF NOT EXISTS job_runs (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    day         TEXT NOT NULL,
    status      TEXT NOT NULL,
    triggers    TEXT NOT NULL,
    model       TEXT,
    tokens_in   INTEGER NOT NULL DEFAULT 0,
    tokens_out  INTEGER NOT NULL DEFAULT 0,
    cost_usd    REAL NOT NULL DEFAULT 0,
    output      TEXT
) STRICT;
CREATE INDEX IF NOT EXISTS job_runs_day ON job_runs (day, job);

CREATE TABLE IF NOT EXISTS anomalies (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,
    at          TEXT NOT NULL,
    check_name  TEXT NOT NULL,
    subject     TEXT NOT NULL,
    detail      TEXT NOT NULL CHECK (json_valid(detail))
) STRICT;
CREATE INDEX IF NOT EXISTS anomalies_job_at ON anomalies (job, at);
