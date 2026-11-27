-- The daily option chain recording (lab/data/options_chain.py) and the vol metrics computed from it
-- (lab/quant/surface.py), plan .claude/plans/2026-11-13-quant-vol-desk.md steps 3 and 4. One row per contract per
-- session; every value keeps its own timestamp (a quote recorded late is not fresh).

CREATE TABLE IF NOT EXISTS option_quotes (
    day             TEXT NOT NULL,           -- New York session date the snapshot belongs to
    recorded_at     TEXT NOT NULL,           -- UTC time the desk took the snapshot
    underlying      TEXT NOT NULL,
    symbol          TEXT NOT NULL,           -- OCC symbol, e.g. SPY261218P00675000
    expiry          TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('call', 'put')),
    strike          REAL NOT NULL,
    bid             REAL,
    ask             REAL,
    bid_size        INTEGER,
    ask_size        INTEGER,
    quote_at        TEXT,
    last            REAL,
    last_at         TEXT,
    volume          INTEGER,                 -- the session's contracts traded (daily bar), when it is this session's
    open_interest   INTEGER,
    oi_date         TEXT,
    vendor_iv       REAL,                    -- Alpaca's own implied vol and Greeks, kept as a check on ours
    vendor_delta    REAL,
    vendor_gamma    REAL,
    vendor_vega     REAL,
    vendor_theta    REAL,
    spot            REAL NOT NULL,
    spot_at         TEXT NOT NULL,
    feed            TEXT NOT NULL,
    PRIMARY KEY (day, symbol)
) STRICT;
CREATE INDEX IF NOT EXISTS option_quotes_underlying_day ON option_quotes (underlying, day);

CREATE TABLE IF NOT EXISTS vol_metrics (
    day         TEXT NOT NULL,
    underlying  TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       REAL,
    as_of       TEXT NOT NULL,
    PRIMARY KEY (day, underlying, metric)
) STRICT;
