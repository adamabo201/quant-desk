# 0027: The research gate scores returns above T-bills
Date: 2026-10-25 · Status: Accepted; applied to the saved ETF verdicts on 2026-10-25 (the owner: "Apply now")
## Context
The gate's holdout Sharpe, HAC t and alpha (`lab/metrics.py` `sharpe`, `newey_west_t`, `alpha_beta`) subtract no
risk-free rate. A rule that holds BIL earns about the T-bill yield with almost no volatility, so its raw Sharpe is
above 5 and its alpha against an equity benchmark is large. That counts T-bill interest as skill, the opposite of the
desk's goal (beat T-bills after costs). The forward-holdout review of 2026-10-25
(`docs/research/2026-10-25-forward-holdout-review.md`) found it; the owner chose "Fix it" on 2026-10-25.
## Decision
1. Every new holdout look is scored on daily returns minus the 13-week T-bill yield (Yahoo `^IRX`, `lab.cash_hurdle`)
   divided by the periods per year: Sharpe, HAC t, and alpha, beta and alpha t of that excess on the benchmark's
   excess (`metrics.excess_summary`, saved as `holdout.stress.excess`). The bars (`DEFAULT_PROMOTION`, `INCUBATION`)
   are unchanged; only what they are measured on changes. Drawdown and days stay on raw returns.
   Excess alpha equals raw alpha + rf x (beta - 1), which would credit a beta above 1 with leverage the backtest does
   not finance, so the alpha checks use the lower of the raw and the excess alpha t: the change can only tighten.
2. A holdout is refused before anything is saved when the T-bill series is unavailable or does not cover its dates,
   so no look is burned half-scored.
3. Looks recorded before this ADR keep their verdict until `python -m lab rescore-excess <name> --apply` re-simulates
   the saved configuration over the saved window at stressed cost, checks it reproduces the saved Sharpe within 0.02,
   and adds the excess block. That is not a new look: configuration, window, costs and look count are unchanged, and
   `holdout.rescored` records it. It runs the registry gate checks first and refuses if the re-simulated holdout
   days differ from the saved count. A dry run (no `--apply`) writes nothing. Perps are not rescored (their recorded
   funding frame is not stored).
4. The Sharpe-proportional sleeve weights (`lab/live.py` `holdout_sharpe`) use the excess Sharpe once a look has it.
5. Applying the rescore to the saved verdicts changes live allocation, so it is a separate, owner-approved PR.
   Applied 2026-10-25 to the seven ETF and credit states in the table below (`holdout.rescored`); rescored FAILs
   get the explore admission reason `rescored` and lose their sleeve cards. The crypto states wait for the runner.
## Dry run on the sleeves that passed (2026-10-25, from this container; crypto needs the research runner's Binance)
| experiment | live now | raw Sharpe | Sharpe over T-bills | t | alpha t | verdict |
|---|---|---|---|---|---|---|
| etf-sma-trend | 56% | 0.97 | 0.61 | 1.93 | 0.95 | PASS → INCUBATE |
| etf-tsmom-ls | 10% (capped) | 0.42 | 0.04 | 0.12 | 0.32 | PASS → FAIL |
| credit-spread-equity-filter | 10% | 0.67 | 0.62 | 2.21 | 1.62 | PASS (no change) |
| etf-sma-trend-volmanaged | no | 0.96 | 0.60 | 1.90 | 0.91 | PASS → INCUBATE |
| sma-trend-broad-replication | no | 0.80 | 0.42 | 1.32 | 0.19 | PASS → FAIL |
| etf-sma-trend-presample-replication | no | 1.77 | 1.48 | 3.17 | 3.12 | PASS (no change) |
| etf-tsmom-ls-presample-replication | no | 0.54 | 0.24 | 0.50 | 0.53 | PASS → FAIL |
crypto-trend, crypto-trend-basket and the two atr-stop rules (paused or not live) need the runner; crypto-trend-presample-replication did not reproduce (3.09 vs 2.93) and keeps its raw verdict.
## Expected outcome
No strategy is promoted, or weighted, for returns that T-bills deliver. If the rescore is applied, ETF trend drops to a
labelled 10% incubation sleeve, ETF time-series momentum stops, and the freed equity goes to the T-bill sweep: the
book then holds what has shown skill over cash. ADR 0025's April 2027 rule still reads etf-sma-trend's fill NAV.
## Review date
2027-01-25: was the rescore applied, which sleeves moved, and did any new PASS rest on bill carry.
## Outcome
—
