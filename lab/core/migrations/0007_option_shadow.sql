-- The options shadow book (lab/quant/shadow.py): every pre-registered rule of lab/quant/shadow_rules.toml replayed
-- over the recorded chains, one row per rule per session. A simulation, not evidence, never a balance; replaced
-- whole on each replay.

CREATE TABLE IF NOT EXISTS option_shadow (
    day          TEXT NOT NULL,
    rule         TEXT NOT NULL,
    pnl          REAL NOT NULL,
    delta        REAL NOT NULL,
    gamma        REAL NOT NULL,
    theta        REAL NOT NULL,
    vega         REAL NOT NULL,
    residual     REAL NOT NULL,
    hedge        REAL NOT NULL,
    costs        REAL NOT NULL,
    stale_marks  INTEGER NOT NULL,
    cum_pnl      REAL NOT NULL,
    capital      REAL,
    open         INTEGER NOT NULL,
    detail       TEXT NOT NULL CHECK (json_valid(detail)),
    PRIMARY KEY (rule, day)
) STRICT;
