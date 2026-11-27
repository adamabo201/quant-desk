# The per-sleeve forward scorecard: measurement pre-registration v1

Status: **pre-registered 2026-11-14; collection, code and analysis NOT RUN.** Source basis `develop` 71ed0c06,
`lab.data.loaders.DATA_VERSION` 2. Measurement only: no trial, no holdout look, no verdict, no order, size, stop, kill,
cap or switch. Evidence-program step E1 (`.claude/plans/2026-11-14-evidence-program.md`), issue #2796, ranked item 8 of
`docs/research/2026-11-14-forward-plan.md`. The study code (on the research warehouse, #2762) and the `/api/research`
field and Research panel (after the `terminal/service.py` split, #2491) are later PRs; this file comes first so the
statistics are fixed before more of the record is seen. The author did not read any sleeve's production record
(`valuations.jsonl`, fills, NAV, P&L, `drift.jsonl`) or any holdout result before writing it; each backtest
prediction is read from its results file by the study at the look, never copied here.

**Question.** Per trading sleeve: how far is its forward record, and does live trading deliver what the backtest
replay of the same rule delivers on the same dates? The second half is the question a short window answers well
(`docs/research/2026-11-14-forward-plan.md`, research question 1); whether an edge exists is not, and the file says
how many sessions that would take. Framing: live results fall short of backtests (Suhonen, Lennkh & Perez 2017,
"Quantifying backtest overfitting in alternative beta strategies", JPM; McLean & Pontiff 2016, "Does academic research
destroy stock return predictability?", JF); a short record is judged by its minimum track record length (Bailey &
Lopez de Prado 2012, "The Sharpe ratio efficient frontier", Journal of Risk).

## Population: the sleeves
Every sleeve with at least one fill-NAV valuation in the window: the sleeves `lab.trading.live.passing()` returns, the
owned books (`TOKENIZED_GAP_BOOK`, `RATINGS_BOOK`) and `ai-ideas`. At 71ed0c06 that is the list below; a sleeve that
joins later enters from its first valuation, one that leaves is reported to its last. Verdicts are on
`/api/research` (`lab/results/leaderboard.json`), caps and kills in `live.ALLOCATION_CAPS` and `live.SLEEVE_KILLS`.

| Sleeve | Authority | Benchmark | Backtest prediction (read at the look) | Replay on the window |
|---|---|---|---|---|
| etf-sma-trend | gate | toml `benchmark` | `lab/results/etf-sma-trend.json` holdout | `registry.simulate`, selected config |
| crypto-trend | gate | toml `benchmark` | `lab/results/crypto-trend.json` holdout | `registry.simulate`, selected config |
| crypto-trend-basket | gate | toml `benchmark` | `lab/results/crypto-trend-basket.json` holdout | `registry.simulate`, selected config |
| credit-spread-equity-filter | gate | toml `benchmark` | `lab/results/credit-spread-equity-filter.json` holdout | `registry.simulate`, selected config |
| tokenized-gap | owner, 2026-11-07 | T-bills (SPY as context) | none: `lab/experiments/tokenized-gap-live-rule.toml` has no holdout result | none in v1: the window lies inside that toml's unrun holdout |
| ai-ratings | owner, ADR 0038 | SPY | none: a model view cannot be backtested | none |
| ai-ideas | owner, ADR 0033/0035 | T-bills | none | none |

"toml `benchmark`" is the experiment's declared series as `lab.accounting.forward_benchmark.declaration` reads it.
Excluded: the treasury buffer (not a strategy), the explore tier (never research evidence, `lab/explore/PROTOCOL.md`),
Kalshi scanners (`scanner_shadow_preregistration.md`), the options sleeve (shadow first, ADR 0037).

## Window and look (fixed now)
- **Start, per sleeve**: the later of the first NYSE session after the day this file merges and the sleeve's first
  fill-NAV valuation in its current epoch (`lab.calendars.nyse`). Earlier records are development: they may be
  described, never used to move anything fixed here.
- **End**: 2027-03-31, the last session before ADR 0025's April 2027 decision (about 90 sessions from a 2026-11-17
  start). A kill, pause or switch-off ends a sleeve's record at that session; a new epoch is not part of this window.
- **One look**, on or after 2027-04-02 (the 2027-03-31 valuations, closes and DTB3 settled; a missing 2027-03-31
  valuation does not move it). Interim reads give counts
  only: sessions, valued sessions, clean reconciliation sessions, fills, the trust status and its reason, and
  sessions still needed (which reads the backtest only). Never a return, excess, tracking figure, drawdown or t
  before the look. The terminal shows sleeve positions and summary figures throughout (`/api/desk`, `drift`);
  nothing fixed here changes on reading them, and the researcher running the look does not use them before it.
- A sleeve with its own forward pre-registration whose look is later (ai-ratings, tokenized-gap, in
  `ai_ratings_forward_preregistration.md` and `tokenized_gap_forward_preregistration.md`) shows counts only at this
  look; its figures wait for its own look. Those files' bars govern those sleeves; this file adds no bar to them.
- This file does not judge ADR 0025's conditions (126 sessions of `etf-sma-trend` fill NAV, four clean weeks); it
  reports beside them.

## Trust (before any number)
A sleeve's figures are shown only when its books are trusted; otherwise the row says **not trusted** with the reason
and the counts, never a number (#372, #1561, #2791):
- **Basis broker-confirmed**: the epoch current at the start is not `seeded`, and no valuation in the window has
  `estimated_fees` (`lab.accounting.fill_nav.history`); else the basis is **modelled** and the sleeve is not trusted.
  Either is a fact of the books, fixed before the window; this file is not amended for it.
- **Valued**: at least 90% of the sleeve's window sessions have an available fill-NAV valuation.
- **Reconciled**: at least 80% of the sleeve's window NYSE sessions are clean in the venue account's per-day
  reconciliation verdicts (Alpaca: `<LAB_LIVE_DIR>/reconciliation/<day>.json`, `lab.accounting.reconcile`
  `RECORD_DIR`; `/api/system` serves only the newest `RECORD_DAYS`), pulled with a sha256 per file. A Bybit demo
  sleeve needs the same from a reconciliation of the Bybit account (#2751); while none exists it is not trusted.
These are the conditions of the two sleeve pre-registrations above. `estimated_fees` arises only for crypto
(`fill_nav`: US equities trade commission-free at Alpaca), so for those two equity sleeves the conditions agree; each
file takes its shares over its own window. Every figure names its basis.

## Statistics (fixed now, per trusted sleeve, on the window)
An observation is the span between two consecutive available fill-NAV valuations of the sleeve. An `unavailable`
valuation moves no NAV, so the next span covers the gap; it stays one observation, never split. Every comparator
(benchmark, T-bills, replay) is compounded over the same span: the declared series' closes from `lab.data.loaders`
(dividend-adjusted for an ETF; for `BTC/USD` the loader's daily close, weekends included), T-bills as FRED DTB3
simple interest per calendar day (`lab.research.drift.accrual`). Annualisation: by the sleeve's valuations per year
on its own schedule (252 for one valued once per NYSE session, 365 for one valued daily), stated on the row. HAC t:
`lab.research.metrics.newey_west_t(x, lags=5)` over observations.
1. **Sessions**: NYSE sessions in the window, valued sessions, observations.
2. **Fill-NAV return**: chain-linked over the window.
3. **Excess over T-bills**: total, annualised Sharpe of `r - r_tbill`, and its HAC t.
4. **Excess over the benchmark**: total active return, information ratio, its HAC t, and beta to the benchmark.
5. **Tracking against the replay** (gate sleeves only): the backtest engine run with the rule and the configuration
   the sleeve traded at the window's start (`registry.simulate` with `state['selected']` as `live.passing()` merges it
   then; the first interim read records that config with its commit). A sleeve whose selection, verdict or
   `holdout_stale` changes during the window ends its record there, like a kill. Signals use the full price history
   to each date; replay returns are compounded over each observation's span, on the data version at the look. The
   reading uses the toml's base `cost_bps`, like for like with paper fills; the replay at `stress_cost_bps` is shown
   beside it. Per observation `d = r_live - r_replay`: tracking error (sd of `d`, annualised), the correlation of
   `r_live` and `r_replay`, the annualised mean of `d` (implementation shortfall) and its HAC t. The one fixed
   reading, on at least 40 observations: **behind the replay** when that t ≤ −2, **ahead** when ≥ 2, else
   **tracks**; under 40, insufficient.
   Each gate sleeve's holdout was run once, on data that ended before this window. The replay calls
   `registry.simulate` directly, never `registry.holdout`, so it is not a holdout look; it writes no trial row, no
   `lab/results` file and no leaderboard entry. Three holdouts are open-ended (`etf-sma-trend`, `crypto-trend`,
   `crypto-trend-basket`): any later re-run of one (a data-fix re-look, AGENTS.md "Research rules") must end at its
   original run's last date, or record this window's dates as already seen. tokenized-gap gets no replay here: this
   window lies inside its toml's unrun forward holdout (2026-11-16 to 2027-03-31).
6. **Worst drawdown against the holdout's**: the fill NAV's worst peak-to-trough in the window divided by the
   holdout's maximum drawdown from the results file; reported as a ratio beside the multiple AGENTS.md "Research
   rules" names for a lift, never as a decision. Volatility: live annualised volatility over the holdout's. A
   sleeve with no holdout result shows "no prediction".
7. **Sessions still needed**: the minimum track record length to tell the backtest's Sharpe from zero at 95%
   (Bailey & Lopez de Prado 2012: `MinTRL = 1 + (1 - g3 x SR + (g4 - 1) / 4 x SR^2) x (z / SR)^2`, z = 1.645, `g4`
   Pearson kurtosis, 3 for a normal). The published holdout summary carries the stressed per-period Sharpe
   (`sr_per_period`) but no skew or kurtosis, and its `equity` curve is downsampled, so the inputs are fixed now as
   that stored `sr_per_period` (raw returns, stress costs, the results file's own period) with normal moments
   (`g3 = 0`, `g4 = 3`): `MinTRL = 1 + (1 + SR^2 / 2) x (z / SR)^2` periods, converted to
   sessions by multiplying by 252 over the results file's periods per year. Fat tails make the true figure longer,
   and the row says so. Shown at 100% and at 50% of that Sharpe (the forward plan's 40% to 75% decay range,
   research question 3), minus valued sessions so far, floored at zero. A sleeve with no holdout result, or a stored
   Sharpe at or below zero, shows "no prediction". This reads only results already published, so interim reads may
   show it.

No figure here is a bar for a verdict, a cap or a kill.

## Power (what the look can and cannot show)
About 90 sessions give a standard error of an annualised Sharpe near `sqrt(252/90)` = 1.67: statistics 3 and 4 can
show a large loss, not a modest edge, and statistic 7 will say how far short the record is (about 1,900 sessions at a
Sharpe of 0.6). Statistic 5 has far more power: a sleeve that trades its rule faithfully has a small `sd(d)`, so a
shortfall of a few points a year can show within the window. That is the reading this scorecard exists for.

## What each outcome changes
Nothing by itself. The scorecard is input to the April decision table (E4, #2799) and the owner's read. A sleeve
**behind the replay** opens an issue to trace the cause (costs, fills, marks or a bug); any size, cap, kill or verdict
change is a separate pre-registered experiment or risk-reviewed PR.

## Data and feasibility (from the code at 71ed0c06, no live values read)
| input | source | served |
|---|---|---|
| per-session fill NAV, status, basis | `valuations.jsonl` (`fill_nav.read`, `fill_nav.history`) | **no** (#2816) |
| fills | `/api/export?kind=fills`; the warehouse (#2762) | yes |
| per-day reconciliation verdicts | `<LAB_LIVE_DIR>/reconciliation/<day>.json` (Alpaca) | **no**: `/api/system` serves the newest 28 days (#2816) |
| backtest prediction, holdout series | `lab/results/<name>.json` | in git |
| replay | `registry.simulate` on the owner's PC (`ops/pc/research_local.sh study`) | at the look |

**Blocked today: the valuation series and the per-day verdicts (#2816), and a Bybit reconciliation (#2751).**
Without them at the look the affected rows are "blocked" or "not trusted", and no estimate stands in.

## Tests the study PR must carry
Synthetic valuations with a known answer for each statistic: a sleeve equal to its replay (tracking error 0, tracks),
one shifted by a known daily shortfall (behind), a seeded epoch and an `estimated_fees` epoch (not trusted, no
number), an `unavailable` gap (one spanning observation), a selection change mid-window (record ends), and a
known MinTRL.

## Cannot conclude
Anything about real money (paper and demo fills, no impact); whether a sleeve has an edge (statistic 7 says how far
from it the record is); anything about a sleeve whose books are not trusted.
