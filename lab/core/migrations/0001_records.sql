-- The desk database's first schema (ADR 0028): every append-only log record, kept once, never changed.
-- Plain SQL so that a later move to Postgres is a dump and load; STRICT and the trigger syntax are SQLite's own.

CREATE TABLE records (
    id          INTEGER PRIMARY KEY,
    stream      TEXT NOT NULL CHECK (stream <> ''),          -- the log it came from: 'activity', 'analyst/history', ...
    at          TEXT,                                        -- the record's own time (its at/ts/time field), else NULL
    body        TEXT NOT NULL CHECK (json_valid(body)),      -- the line as the writer wrote it, as strict JSON
    original    TEXT,                                        -- the line as written, only when body differs (NaN -> null)
    digest      TEXT NOT NULL CHECK (length(digest) = 64),   -- sha256 of the line as written: one record per line
    source      TEXT NOT NULL,                               -- the file, relative to LAB_LIVE_DIR
    imported_at TEXT NOT NULL,
    UNIQUE (stream, digest)
) STRICT;
CREATE INDEX records_stream_at ON records (stream, at);

CREATE TRIGGER records_no_update BEFORE UPDATE ON records
BEGIN SELECT RAISE(ABORT, 'records are append-only'); END;
CREATE TRIGGER records_no_delete BEFORE DELETE ON records
BEGIN SELECT RAISE(ABORT, 'records are append-only'); END;

-- How far each file has been read: the byte offset after its last complete line, and the digest of its first line,
-- which tells a rotated or rewritten file (activity.jsonl keeps its newest lines only) from one that grew.
CREATE TABLE import_cursors (
    source     TEXT PRIMARY KEY,
    "offset"   INTEGER NOT NULL CHECK ("offset" >= 0),
    head       TEXT,
    updated_at TEXT NOT NULL
) STRICT;

-- A complete line that is not a JSON object: kept as evidence, never dropped and never a record.
CREATE TABLE import_rejects (
    id      INTEGER PRIMARY KEY,
    source  TEXT NOT NULL,
    digest  TEXT NOT NULL,
    reason  TEXT NOT NULL,
    line    TEXT NOT NULL,
    at      TEXT NOT NULL,
    UNIQUE (source, digest)
) STRICT;
