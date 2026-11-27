# 0022: etf-tsmom-ls is retired at its review unless it beats T-bills
Date: 2026-10-23 · Status: Accepted
## Context
etf-tsmom-ls is the weakest PASS sleeve. Its 2018+ holdout earned +2.68%/yr against 2.64% for the 13-week T-bill
(+0.04%/yr, t 1.36, CPCV PBO 0.89). Its 2002-06 pre-sample replication earned +1.49%/yr over bills, and its short
book lost 3.4%/yr gross there. ADR 0005 already caps it at 10% with a −25% kill until its forward record matches the
backtest, but that test never asks whether it beats cash. Research queue row 9 put the rule to the owner; he approved it
on 2026-10-23 ("Strategy decisions: yes to all recommendations").
## Decision
At its 126-session fill-NAV review (ADR 0005), etf-tsmom-ls is retired unless its forward return beats the
13-week T-bill (`lab/cash_hurdle.py`) over the same sessions. Retired means flattened and removed from the live
allocation by a PR; the freed weight follows ADR 0005 (ETF trend sleeve within the 70% cap, the rest in cash).
Until the review, the 10% cap and the −25% kill stand. Passing the cash test does not lift the cap: that still
needs every ADR 0005 condition.
## Expected outcome
Capital is never held in a sleeve that earns no more than cash. Most likely result at the review: retired.
## Review date
2027-03 (with ADR 0005, 126 live sessions from 2026-09-26).
## Outcome
Retired 2026-10-25, before its review: the ADR 0027 rescore (#1469) set its verdict to FAIL, so it left the live
allocation that day, and #2803 set `live = false` in its experiment. The retirement's one home is `live.RETIRED`
(`lab/trading/live.py`, #3011), which keeps it out of `live.passing()` whatever its results file says; its 10% cap
left `live.ALLOCATION_CAPS` with it.
