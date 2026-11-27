# 0041: How to read the April 2027 test: a go / wait / stop table fixed before the result
Date: 2026-11-16 · Status: Accepted 2026-11-24 with every default of "Choices for the owner" (1 yes, 2 yes, 3 the 99%
curve, 4 the band from -5% to 0 stays a stop, 5 wait means session 252, 6 the band cuts and the 0.6 edge kept;
`docs/decisions/LEDGER.md`, that day) · Adds a reading to ADR 0025 and, by choice 2, amends its "both hold": a failed
behaviour check turns a go into a wait. Changes no verdict, cap, kill, cost or window

## Context
- [ADR 0025](0025-april-2027-real-money-decision.md) keeps the money goal only if etf-sma-trend's fill NAV is positive
  over its first 126 live sessions (2026-09-25 to about 2027-03-29) and the books reconcile clean four weeks running.
  The owner's answer on #2799 (2026-11-15): write the go / wait / stop table before the result; ADR 0025's two
  conditions stay as written; the owner picks the thresholds.
- The sign of 126 sessions of P&L is weak evidence. Over 126 sessions the standard error of an annual Sharpe is about
  1.4, so a real edge and no edge produce a positive half-year almost as often as each other
  (forward plan, question 1; Bailey and Lopez de Prado 2012,
  "The Sharpe Ratio Efficient Frontier"). Live results also fall short of backtests: McLean and Pontiff (2016) find
  anomaly returns 58% lower after publication, Suhonen, Lennkh and Perez (2017) a median backtest Sharpe of 1.20
  against 0.31 live (question 3). The window can answer a different question well: does live behave like the
  backtest? That is the reading Van Hemert et al. (2020, "Drawdowns", Journal of Portfolio Management) argue for,
  with drawdown limits that loosen with time. Their paper was not read (abstract only), so the limits below are
  simulated from the backtest, not taken from it.
- **What was read to write this.** Only etf-sma-trend's stored holdout in
  [`lab/results/etf-sma-trend.json`](../../lab/results/etf-sma-trend.json) (`holdout.stress`: the stressed-cost
  Sharpe 0.97, volatility 7.3%, maximum drawdown and the 440-point equity series, 2018-01-02 to 2026-09-24). About 37
  of the 126 sessions have been traded; their fill NAV, P&L, fills and valuations were not read, and no backtest was
  run and no holdout looked at. The probabilities are unconditional: they are what the table would say at session 0.

## Decision (proposed)
Read the result on the first session after the 126th, with the books' trust settled as
[E1](../../lab/research/studies/forward_scorecard_preregistration.md) fixes it, in three steps:

1. **Books.** Fewer than four clean reconciliation weeks in a row: the money goal is dropped (ADR 0025, unchanged).
2. **Behaviour.** Does live behave like the backtest? Three checks, computed on the fill NAV:
   - **Tracking**: E1's reading of live against the replay of the same rule on the same dates (E1's window,
     2026-11-17 to 2027-03-31); "behind the replay" (HAC t of the shortfall at or below -2) fails.
   - **Drawdown**: the worst drawdown so far, read at sessions 20, 40, 60, 90 and 126, deeper than the 99% limit for
     that session fails. The limits loosen with time.
   - **Volatility**: realized volatility over the window outside the 98% range fails.
   Drawdown and volatility are measured on the fill NAV at every fifth session from the window's start, the grid the
   simulation uses; a daily drawdown is deeper and would fail more often than the stated rates.
3. **Return.** The band of the 126-session fill-NAV return gives the action below. **Proposed:** a failed behaviour
   check turns a "go" into **wait**; a "stop" stays a stop.

Actions: **go** keeps the money goal and starts the preconditions of
`docs/strategy/live-roadmap.md` section 4 (ADR 0025's "both hold"). **wait** keeps the
desk on paper, starts no real-money work and reads the record again at session 252 (about late September 2027) with this table
recomputed for that length, in a new ADR. **stop** drops the money goal (ADR 0025's "either fails").

### The table
<!-- e4-table:start (python -m lab.research.studies.april_decision_table; tests/research/studies/test_april_decision_table.py pins it) -->
| Fill-NAV return over 126 sessions | Realized Sharpe about | P(with edge) | P(no edge) | Likelihood ratio | P(edge) after, prior 50% / 25% | ADR 0025 | Proposed |
|---|---|---:|---:|---:|---|---|---|
| -5% or worse | -1.4 or less | 6% | 13% | 0.45 | 31% / 13% | drop the goal | **stop** |
| -5% to 0 | -1.4 to 0.0 | 26% | 38% | 0.71 | 41% / 19% | drop the goal | **stop** |
| 0 to +3% | 0.0 to 0.8 | 26% | 25% | 1.03 | 51% / 26% | keep the goal | **go** |
| +3% to +6% | 0.8 to 1.6 | 23% | 15% | 1.46 | 59% / 33% | keep the goal | **go** |
| above +6% | above 1.6 | 19% | 9% | 2.15 | 68% / 42% | keep the goal | **go** |

All of "positive" (ADR 0025's test): 68% with an edge, 49% without, likelihood ratio 1.37 (normal model: 66%, 50%, 1.33).

| Band | Normal model: P(with edge) | P(no edge) | Likelihood ratio |
|---|---:|---:|---:|
| -5% or worse | 8% | 17% | 0.49 |
| -5% to 0 | 25% | 33% | 0.76 |
| 0 to +3% | 23% | 22% | 1.03 |
| +3% to +6% | 21% | 16% | 1.31 |
| above +6% | 23% | 12% | 1.88 |

| Sessions into the window | Drawdown limit, 95% of edge paths stay above | 99% stay above | 99% limit / holdout max drawdown |
|---:|---:|---:|---:|
| 20 | -3.5% | -5.3% | 0.63x |
| 40 | -4.8% | -6.9% | 0.82x |
| 60 | -5.9% | -8.2% | 0.97x |
| 90 | -7.1% | -9.6% | 1.13x |
| 126 | -8.2% | -10.7% | 1.27x |

Crossing any 99% limit: 2.9% of edge paths, 4.8% of no-edge paths; any 95% limit: 13.1% and 18.7%. Realized volatility over the window, 98% range: 3.5% to 11.1% (stored 7.3%); 2.0% of no-edge paths fall outside. Tracking "behind the replay" (E1, t <= -2) by chance when live tracks: about 2.3%.

| Share of the stored Sharpe kept live | Sharpe | P(positive), bootstrap | Likelihood ratio | P(positive), normal | Likelihood ratio |
|---:|---:|---:|---:|---:|---:|
| 40% | 0.39 | 61% | 1.24 | 61% | 1.22 |
| 75% | 0.73 | 71% | 1.44 | 70% | 1.39 |
| 100% | 0.97 | 77% | 1.56 | 75% | 1.51 |

The stored 5-session returns have a lag-one autocorrelation of -0.10, so the spread of the half-year return in the bootstrap is 0.87x that of the normal model. Standard error of an annual Sharpe over 126 sessions: 1.41. Sessions needed to tell a Sharpe of 0.6 from zero at 95% (normal moments): about 1,897.
<!-- e4-table:end -->

**How to read it in a minute.** The likelihood ratio is how much a result moves the odds of an edge: 1 is no
information, 2 doubles them. No band gets past about 2 either way, so even the best half-year leaves an even prior
below 70%. The return decides go or stop because ADR 0025 says it does, not because it is strong evidence. The
behaviour checks are what the window can actually test: a live book that tracks its replay, stays inside the
drawdown limits and has the backtest's volatility is the backtested strategy; one that does not is something else,
whatever it earned. Drawdown barely separates edge from no edge (2.9% against 4.8%); it separates "as designed" from
"broken".

### Assumptions behind every number
Computed by [`lab/research/studies/april_decision_table.py`](../../lab/research/studies/april_decision_table.py);
[`tests/research/studies/test_april_decision_table.py`](../../tests/research/studies/test_april_decision_table.py)
fails if this file and the script disagree.
- **With an edge**: the raw fill-NAV return has an annual Sharpe of 0.6, the forward plan's figure; that is 62% of the
  stored stressed holdout Sharpe (0.97), inside the 40% to 75% decay range of question 3. The last table shows 40%,
  75% and 100%.
- **No edge**: a Sharpe of 0 on the raw return (mean zero). This is the strictest "no": a long-only ETF book with no
  timing skill would still earn some market drift, which makes a positive result weaker evidence still.
- **Bootstrap model** (main table, drawdown and volatility): the stored equity series' 5-session returns (438 full
  steps), demeaned, shifted to the hypothesis's Sharpe and resampled in blocks (stationary bootstrap, Politis and
  Romano 1994, mean block 4 steps), 25 steps (125 sessions, one short of 126), 20,000 paths, seed 20261116. It keeps
  the backtest's fat tails and its runs of good and bad weeks; it assumes the next half-year looks like 2018-2026.
  The stored steps mean-revert slightly, so its half-year spread is narrower than the normal model's (the
  table's last line). The series is pinned by sha256: a rewritten results file is refused, not silently re-tabled.
- **Normal model** (the check beside it): independent normal daily returns at the stored volatility, 126 sessions.
- **Priors** in the posterior column: 50% is ADR 0025's "about even"; 25% is a judgement after
  [E2](../../lab/results/desk_reality_check.md), which puts the strategy's holdout Sharpe over T-bills at or below
  the best expected by luck on its window. Any other prior: posterior odds = prior odds x likelihood ratio.
- **Tracking**: E1's fixed reading; its false-alarm rate is the one-sided normal tail at t = -2. Its power against a
  real shortfall depends on live-versus-replay noise, which no backtest holds, so it is not computed.
- The band cuts (-5%, 0, +3%, +6%) were set in round steps from the stored volatility alone (a half-year standard
  deviation of about 5%) before any probability was computed. The "realized Sharpe about" column converts them at
  the stored volatility.

### Choices for the owner
Pick before the result; each default is the recommendation. Before about 2027-03-01, since part of the record is
already visible on the terminal.
1. **Accept the table as the reading of ADR 0025** (default yes). It adds information, not a condition.
2. **Behaviour override**: may a failed behaviour check turn a "go" into a "wait"? (Recommended yes. This adds a
   condition to ADR 0025's "both hold", so a yes amends ADR 0025 and is a LEDGER line in your words.)
3. **Drawdown limit**: the 99% curve (recommended; about 3% false alarms on an edge) or the 95% curve (about 13%).
4. **The band from -5% to 0**: keep ADR 0025's stop (default), or make it a wait. The evidence there is close to
   nothing (likelihood ratio 0.7); a wait costs half a year more on paper. A wait here amends ADR 0025.
5. **What "wait" means**: re-read at session 252 with the table recomputed (proposed), or another length.
6. **The band cuts and the assumed edge** (Sharpe 0.6): keep, or name others; the script recomputes any of them.

## Expected outcome (how we will know)
On the review day the owner reads one row and the three checks and acts on the action he chose in advance; nothing
about the reading is decided after the number is known. If the record behaves like the backtest and the return is
small, the table says plainly that April settles little and the money question rests on the prior.

## Review date
2027-04-15, with ADR 0025.

## Outcome (filled at review)
- 2026-11-16, a note, not an edit of ADR 0025: ADR 0025 calls etf-sma-trend a PASS. Its results file was rescored
  under [ADR 0027](0027-gate-scores-returns-above-t-bills.md) (2026-10-25) and the board now shows another tier; the
  verdict lives only in [`lab/results/etf-sma-trend.json`](../../lab/results/etf-sma-trend.json) and on
  `/api/research`. ADR 0025's test reads the fill NAV, not the tier, so the table is unaffected; the owner may want
  ADR 0025's wording brought in line at its review.
