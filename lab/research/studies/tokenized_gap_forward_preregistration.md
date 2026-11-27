# The tokenized-gap paper sleeve's forward record: measurement pre-registration v1

Status: **pre-registered 2026-11-14; collection, code and analysis NOT RUN.** Source basis `develop` 71ed0c06,
`lab.data.loaders.DATA_VERSION` 2. Measurement only: no trial, no holdout in the registry sense, no verdict, no order,
size, stop, kill, cap or switch. Issue #2802; ranked item 7 of `docs/research/2026-11-14-forward-plan.md`.
The sleeve trades on the owner's decision (LEDGER.md 2026-11-07), not on a gate verdict; its cap, stop and kill are
in `lab/trading/live.py`. Its live rule was pre-registered as `lab/experiments/tokenized-gap-live-rule.toml` (#2723)
and run on its development window (#2767); that experiment's verdict is on `/api/research`
(`lab/results/leaderboard.json`), and its holdout was not run. This file fixes, before any
of the sleeve's forward record is seen, how that record will be read. The author did not read the sleeve's production
record (`valuations.jsonl`, fills, its NAV or P&L) before fixing the bars; he had read the published develop result,
and no bar comes from it. The bars are the conventional ones (a HAC t of 2 for, a one-sided 95% bound for against),
the excess hurdle is the toml's own (`min_excess_over_cash`), and the floors are round minimums or the toml's.

**Question.** Does the live sleeve's fill NAV, net of costs, beat 3-month T-bills over its forward window by the
toml's hurdle? Framing as the toml: intraday momentum after the open (Gao, Han, Li & Zhou 2018, "Market intraday
momentum", JFE) against the overnight-then-intraday reversal (Lou, Polk & Skouras 2019, "A tug of war: Overnight
versus intraday expected returns", JFE). Prior: low, as the toml states.

## Population
The `tokenized-gap` records of `valuations.jsonl` (`lab.accounting.fill_nav`, written by
`lab.trading.live.value_sleeve_book` once per open session) in the sleeve's current epoch: the fill NAV of the
sleeve's share of the bot's Alpaca strategy-account fills (entries, exits and stops), marked at the latest trade, on
capital = its allocation of account equity, net of fees. Idle sleeve capital earns nothing in the book, as live and as
the toml prices it. A capital change is a flow, never a return. An `unavailable` valuation moves no NAV: the next
available valuation's return spans the gap; it is spread equally over the k sessions it covers (each gets
`(1 + x)^(1/k) - 1`, for the sleeve and every comparator), so every mean, annualisation and HAC lag counts sessions.
Excluded and counted: probe, reconcile and unattributed fills; other sleeves' fills; anything before the start.

## Benchmark
3-month T-bills, FRED DTB3, simple interest per calendar day (`lab.research.drift.accrual`), the toml's hurdle. The
sleeve is long or short by the gap's sign, so SPY (the toml's declared `benchmark`) is reported as context only: the
active return against SPY's daily total return and the sleeve's beta to it.

## Window and look (fixed now)
- **Start**: the later of the first NYSE session after the day this file merges and the first session with a fill of
  the sleeve on its book (`lab.calendars.nyse`). Everything before the start is development: it may be described,
  never used to move a bar.
- **End**: the 126th NYSE session from the start (start included). Merged on 2026-11-16: start 2026-11-17, end
  2027-05-19. Merged on 2026-11-15 or before: start 2026-11-16, end 2027-05-18.
- **One look**, on or after the end plus 3 calendar days (2027-05-22 for a 2026-11-16 merge). Interim reads give
  counts only: sessions in the window, sessions with an available valuation, sessions with a position, clean
  reconciliation sessions, fills and stops. Never a return, NAV, excess, t or hit rate. The terminal shows the
  sleeve's positions and summary figures throughout; nothing fixed here (bars, floors, window, exclusions) changes on
  reading them, and the researcher running the look does not use them before it.
- If the latched kill (`live.SLEEVE_KILLS['tokenized-gap']`) fires or the sleeve is switched off before the end, the
  record ends at that session; the look keeps its date, the statistics run on the shorter record, and the event is
  reported beside them. A kill is not by itself "evidence against". A new epoch is not part of this window.
- The window overlaps the toml's forward holdout (2026-11-16 to 2027-03-31), which was not run. This file measures
  the sleeve's own fills only: it runs no replay of the toml's rule, writes no trial row, no `lab/results` file and
  no leaderboard entry, and does not reopen that holdout. A gate verdict for this rule can only come from a new
  pre-registered experiment.

## Metric and standard error
Per session, excess `e = r_sleeve - r_tbill`, and the stressed excess `e_s = e - c`, where `c` is 10 bp (the toml's
`cost_bps` times its `cost_stress`) on each side of the sleeve's traded notional that session over its capital: the
toml's hypothesis is stated after stressed costs, and Alpaca paper fills at the quote with no impact. Mean excess
annualised by 252; Sharpe over T-bills `mean / sd x sqrt(252)`; t by Newey-West HAC with 5 lags,
`lab.research.metrics.newey_west_t(x, lags=5)`. Reported beside them, never a bar: the active return and beta against
SPY, the worst drawdown of the fill NAV, turnover.

## Bars (fixed now)
**Books trusted** (needed for any number; otherwise the result is "not trusted" with counts only), on the NYSE
sessions from start to end:
- the epoch current at the start is not `seeded` (`fill_nav.history`). Seeding gives a book only to a sleeve that
  holds targets with no fill book (`fill_nav.seed`); this sleeve's book opens from its own fills
  (`value_sleeve_book`), so seeding is not expected. If it is seeded, the result is not trusted, and this file is not
  amended for it;
- at least 90% of window sessions have an available valuation;
- at least 80% of window sessions are clean in the Alpaca account's per-day reconciliation verdicts
  (`<LAB_LIVE_DIR>/reconciliation/<day>.json`, `lab.accounting.reconcile` `RECORD_DIR`; `/api/system` serves only the
  newest `RECORD_DAYS`), pulled with a sha256 per file.

ADR 0025's four clean weeks are a separate condition this file does not judge.
- **Evidence for**: HAC t of the stressed excess `e_s` ≥ 2.0 and its annualised mean ≥ the toml's
  `min_excess_over_cash`.
- **Evidence against**: HAC t of the unstressed excess `e` ≤ −1.645 (even at paper costs, the one-sided 95% upper
  bound of the excess is below zero).
- **Insufficient**: fewer than 60 available valuations, fewer than the toml's `min_active_sessions` sessions with a
  position, books not trusted, or neither bar met. A thin record ends insufficient, which is a result, never a reason
  to extend the window.

## Power (what the one look can and cannot show)
Over 126 sessions the standard error of an annualised Sharpe is about `sqrt(252/126)` = 1.41, so the for-bar needs an
observed Sharpe near 2.8. With a true Sharpe of 1.0 over T-bills the chance of "evidence for" is about 10%; with 0.6
about 6%; with none 2%, against a 5% chance of "evidence against". The minimum track record length (Bailey & Lopez
de Prado 2012, "The Sharpe ratio efficient frontier", Journal of Risk) to tell a Sharpe of 0.6 from zero at 95% is
about 1,900 sessions, and of 1.0 about 680. So the expected outcome is **insufficient**. What the look can show: a
clear loss against T-bills, or a kill. What it cannot show: that the modest edge the hypothesis names exists.

## What each outcome changes
Nothing by itself. The result is input to the owner's review of his 2026-11-07 decision; any size, cap, stop or kill
change is a separate risk-reviewed PR, and a gate verdict needs a new pre-registered experiment on an era neither the
toml's development nor this window saw.

## Data and feasibility (from the code at 71ed0c06, no live values read)
| field | source | served |
|---|---|---|
| per-session fill NAV, status, capital, inception | `valuations.jsonl` in the live state dir | **no**: `/api/desk` drops `sleeve_valuations` (`DESK_UNSERVED`) |
| the sleeve's fills, stops and their split | `fill_splits.jsonl`, `/api/export?kind=fills` | splits: no; fills: yes |
| per-day reconciliation verdicts | `<LAB_LIVE_DIR>/reconciliation/<day>.json` | **no**: `/api/system` serves the newest 28 days |

**Blocked today: the valuation series and the per-day verdicts.** Both wait on a served read or a warehouse table
(#2816; #2762 loads the desk database, not these files); without them at the look the result is "blocked", and no
estimate stands in. Pulls
as in `live_costs_preregistration.md`: `DESK_ANALYST_TOKEN` on the owner's PC, git-ignored `data/own/<date>/`, sha256
per file.

## Cannot conclude
Anything about real money (paper fills at the quote, no impact, no borrow cost); the rule's edge on an era the window
did not see; whether another threshold, entry time or book size would do better (each is a new experiment).
