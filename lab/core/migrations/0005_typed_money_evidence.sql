-- ADR 0028 step 5, first part: typed tables for the money evidence, projected from `records` (step 1's import of
-- valuations.jsonl and fill_splits.jsonl). The writers are untouched and the JSON-lines files stay the source; a row
-- here points at its record (`record_id`), so dropping both tables loses nothing. Foreign keys to the ledger's fills
-- wait for step 6, which moves the ledger into this file.

CREATE TABLE valuations (
    record_id     INTEGER PRIMARY KEY REFERENCES records(id),
    valuation_id  TEXT NOT NULL UNIQUE,      -- '<run id>:<sleeve>'
    at            TEXT NOT NULL,
    date          TEXT,
    sleeve        TEXT NOT NULL,
    status        TEXT,
    capital       REAL,
    capital_flow  REAL,
    model_nav     REAL,
    fill_nav      REAL,
    divergence    REAL,
    fees          REAL,
    fees_total    REAL,
    killed        INTEGER NOT NULL DEFAULT 0 CHECK (killed IN (0, 1))
) STRICT;
CREATE INDEX valuations_sleeve_at ON valuations (sleeve, at);

CREATE TABLE fill_splits (
    record_id     INTEGER PRIMARY KEY REFERENCES records(id),
    cid           TEXT,                      -- client order id
    order_id      TEXT,
    submitted_at  TEXT,
    symbol        TEXT,
    side          TEXT,
    kind          TEXT,
    status        TEXT,
    ref_price     REAL,
    split         TEXT NOT NULL CHECK (json_valid(split))   -- {sleeve: fraction}
) STRICT;
CREATE INDEX fill_splits_symbol ON fill_splits (symbol, submitted_at);

CREATE TRIGGER valuations_no_update BEFORE UPDATE ON valuations
BEGIN SELECT RAISE(ABORT, 'valuations are append-only'); END;
CREATE TRIGGER fill_splits_no_update BEFORE UPDATE ON fill_splits
BEGIN SELECT RAISE(ABORT, 'fill splits are append-only'); END;
