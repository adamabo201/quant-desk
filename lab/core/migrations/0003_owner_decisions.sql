-- ADR 0028 step 4: owner decisions and release records move into desk.sqlite.
-- The decision journal reads desk.sqlite with live-file fallback to AGENTS.md and docs/releases/.

CREATE TABLE owner_decisions (
    id          INTEGER PRIMARY KEY,
    decided_at  TEXT NOT NULL,
    words       TEXT NOT NULL CHECK (words <> ''),
    detail      TEXT NOT NULL,
    source      TEXT NOT NULL,
    link        TEXT,
    related_id  TEXT,
    digest      TEXT NOT NULL CHECK (length(digest) = 64),
    imported_at TEXT NOT NULL,
    UNIQUE (digest)
) STRICT;

CREATE TRIGGER owner_decisions_no_update BEFORE UPDATE ON owner_decisions
BEGIN SELECT RAISE(ABORT, 'owner decisions are append-only'); END;
CREATE TRIGGER owner_decisions_no_delete BEFORE DELETE ON owner_decisions
BEGIN SELECT RAISE(ABORT, 'owner decisions are append-only'); END;

CREATE TABLE releases (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    released_at TEXT,
    title       TEXT NOT NULL,
    detail      TEXT NOT NULL,
    prs         TEXT NOT NULL CHECK (json_valid(prs) AND json_type(prs) = 'array'),
    source      TEXT NOT NULL,
    link        TEXT,
    imported_at TEXT NOT NULL
) STRICT;

CREATE TRIGGER releases_no_update BEFORE UPDATE ON releases
BEGIN SELECT RAISE(ABORT, 'releases are append-only'); END;
CREATE TRIGGER releases_no_delete BEFORE DELETE ON releases
BEGIN SELECT RAISE(ABORT, 'releases are append-only'); END;
