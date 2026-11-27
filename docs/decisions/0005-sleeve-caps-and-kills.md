# 0005: etf-tsmom-ls capped at 10%; etf-sma-trend −20% kill
Date: 2026-09-26, "matches the backtest" defined 2026-09-27 · Status: Accepted
## Context
etf-tsmom-ls passed the gate but with CPCV PBO 0.89 and holdout t 1.36, so its edge is doubtful; etf-sma-trend is
the one robust PASS sleeve and needed a kill rule before running unattended.
## Decision
etf-tsmom-ls is held at 10% of equity (`live.ALLOCATION_CAPS`) and the −25% incubation kill until its forward record
matches the backtest: ≥126 live trading days on fill-based NAV, worst drawdown no worse than 1.5× the holdout max DD
(−17.1%), the kill never triggered, forward Sharpe > 0. etf-sma-trend is killed automatically at a −20% sleeve
drawdown (about 2.3× its worst holdout drawdown), latched until the user clears it.
## Expected outcome
Capital stays mostly in the sleeve with the strongest evidence; a cap lift, if any, is a PR with risk review and
a forward record behind it.
## Review date
2027-03 (126 live sessions from 2026-09-26).
## Outcome
Active and enforced. `etf-tsmom-ls` remains strictly capped at 10% under `live.ALLOCATION_CAPS` with freed capital allocated to trend / cash. `etf-sma-trend` latched kill is enforced in `live.SLEEVE_KILLS`. Both rules are tested and guarded in `tests/test_switches.py` and `tests/test_liveness.py`. Review scheduled for 2027-03 at the 126-session mark.
