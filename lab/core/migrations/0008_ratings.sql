-- Quant Desk ratings (#2478): the desk's own Overweight / Neutral / Underweight calls, pushed nightly from the owner
-- PC (ops/pc/ratings_local.py) to POST /api/ingest/ratings, checked there by lab.ratings.schema.validate. One row per
-- rating; a name's current view is its newest row. `doc` holds the whole validated rating (thesis, bear case,
-- catalysts, refs, the Street summary); the columns repeat what the sleeve and /api/ratings filter and sort on.

CREATE TABLE IF NOT EXISTS ratings (
    id              INTEGER PRIMARY KEY,
    symbol          TEXT NOT NULL,
    asset           TEXT NOT NULL CHECK (asset IN ('stock', 'crypto')),
    asof            TEXT NOT NULL,
    at              TEXT NOT NULL,
    model           TEXT NOT NULL,
    prompt_version  TEXT NOT NULL,
    sheet_sha       TEXT NOT NULL,
    rating          TEXT NOT NULL CHECK (rating IN ('OW', 'N', 'UW')),
    conviction      REAL NOT NULL,
    target_pct      REAL NOT NULL,
    doc             TEXT NOT NULL,
    received_at     TEXT NOT NULL,
    UNIQUE (symbol, at, model)
) STRICT;
CREATE INDEX IF NOT EXISTS ratings_symbol_at ON ratings (symbol, at);
