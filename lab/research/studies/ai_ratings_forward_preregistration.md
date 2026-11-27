# The ai-ratings paper sleeve's forward record: measurement pre-registration v1

Status: **pre-registered 2026-11-14; collection, code and analysis NOT RUN.** Source basis `develop` 71ed0c06,
`lab.data.loaders.DATA_VERSION` 2. Measurement only: no trial, no holdout in the registry sense, no verdict, no order,
size, stop, kill, cap or switch. Issue #2802; ranked item 7 of `docs/research/2026-11-14-forward-plan.md`.
The sleeve trades on the owner's decision (`docs/decisions/0038-ai-ratings-sleeve.md`, LEDGER.md 2026-11-14), not on a
gate verdict: an LLM rating cannot be backtested, so its forward record is the only evidence there will be. This file
fixes, before any of that record is seen, how it will be read. The author did not read the sleeve's or the ratings'
production record (`/api/ratings` `record`, `valuations.jsonl`, fills, the sleeve's NAV or P&L) before fixing the
bars; production held no stored ratings when the switch PR (#2761) was reviewed. The bars are the conventional ones
(a HAC t of 2 for, a one-sided 95% bound for against) and the floors are round minimums, not powered from any record.

**Question.** Does the sleeve's fill NAV, net of costs, beat SPY over its forward window, and do the desk's new
Overweight and Underweight calls in the same window separate after costs? Framing: sell-side recommendations carry
information but little net of costs (Womack 1996, "Do brokerage analysts' recommendations have investment value?",
JF; Barber, Lehavy, McNichols & Trueman 2001, "Can investors profit from the prophets?", JF); a language model's read
of headlines predicts next-day returns (Lopez-Lira & Tang 2023, "Can ChatGPT forecast stock price movements?
Return predictability and large language models", SSRN 4412788). ADR 0038's own continuation rule (its "Expected
outcome") is the owner's and is unchanged. This file does not compute that rule: at the look it quotes the ADR's
inputs as served then (the `/api/ratings` `record` and the sleeve's figures, with the date read) beside its own
reading, and where the two disagree both are reported.

## Population
- **(a) The sleeve.** The `ai-ratings` records of `valuations.jsonl` (`lab.accounting.fill_nav`, written by
  `lab.trading.live.value_sleeve_book` once per open session) in the sleeve's current epoch: the fill NAV of the
  sleeve's share of the bot's Alpaca strategy-account fills, marked at the latest trade, on capital = its allocation
  of account equity, net of fees. Idle sleeve capital earns nothing in the book, as live. A capital change is a flow,
  never a return. An `unavailable` valuation moves no NAV: the next available valuation's return spans the gap; it
  is spread equally over the k sessions it covers (each gets `(1 + x)^(1/k) - 1`, for the sleeve and every
  comparator), so every mean, annualisation and HAC lag counts sessions.
- **(b) The calls.** Desk ratings in the `ratings` table that enter `lab.ratings.scorecard` as a new call (a first
  rating or a change, never a re-affirmation) with an entry close in the window, scored at the 1-month horizon as that
  module defines `excess` at the source commit (OW long, UW short, both after its stressed costs, against SPY). Crypto
  ratings are excluded (the sleeve holds none). A call whose 1-month exit is after the window's end is excluded and
  counted, so the look's date moves nothing.
- Excluded and counted: probe, reconcile and unattributed fills; anything before the window starts.

## Benchmark
SPY's daily total return (dividend-adjusted closes from `lab.data.loaders`, the same session dates), the comparator
ADR 0038 names. Second comparator: 3-month T-bills, FRED DTB3, simple interest per calendar day
(`lab.research.drift.accrual`), over the same days.

## Window and look (fixed now)
- **Start**: the later of the first NYSE session after the day this file merges and the first session with a fill of
  the sleeve on its book (`lab.calendars.nyse`). Everything before the start is development: it may be described,
  never used to move a bar.
- **End**: the later of the 126th NYSE session from the start (start included) and 2027-05-28, the last session before
  ADR 0038's review date. If the start is 2026-11-17, the 126th session is 2027-05-19 and the end is 2027-05-28.
- **One look**, on or after the later of 2027-06-01 and the end plus 3 calendar days (valuations, closes and DTB3
  settled). Interim reads give counts only: sessions in the window, sessions with an available valuation, fills,
  names held, clean reconciliation sessions, calls entered and scored. Never a return, NAV, excess, t or hit rate.
  The terminal serves the ratings record (`/api/ratings` `record`, `ow_minus_uw_pct` among it) and the sleeve's
  positions throughout; nothing fixed here (bars, floors, window, exclusions) changes on reading them, and the
  researcher running the look does not use them before it.
- If the latched kill (`live.SLEEVE_KILLS['ai-ratings']`) fires or `AI_RATINGS_TRADE` is turned off before the end,
  arm (a)'s record ends at that session; the look keeps its date, the statistics run on the shorter record, and the
  event is reported beside them. A kill is not by itself "evidence against". A new epoch (a revival after a kill) is
  not part of this window.

## Metric and standard error
- **(a)** Per session, active return `a = r_sleeve - r_SPY`, excess `e = r_sleeve - r_tbill`, and their stressed
  versions `a_s = a - c`, `e_s = e - c`, where `c` is 10 bp (5 bp stressed 2x, as
  `lab/experiments/tokenized-gap-live-rule.toml` prices Alpaca stocks) on each side of the sleeve's traded notional
  that session over its capital, since Alpaca paper fills at the quote with no impact. Means annualised by 252;
  information ratio `mean(a) / sd(a) x sqrt(252)`; t by Newey-West HAC with 5 lags (one weekly rebalance),
  `lab.research.metrics.newey_west_t(x, lags=5)`; the same for `e` (Sharpe over T-bills). Reported beside them, never a
  bar: the sleeve's beta to SPY, worst drawdown of the fill NAV, turnover.
- **(b)** Per entry week (ISO week of the entry close), `s_w` = mean OW excess + mean UW excess of that week's calls
  (`ow_minus_uw_pct`'s definition, per week); mean over weeks with both. Calls on one date move together, so the week
  is the cluster, and a 1-month horizon makes neighbouring weeks share about three of their four weeks of prices, so
  the t is `newey_west_t(s, lags=4)` over weeks.

## Bars (fixed now)
**Books trusted** (arm (a) needs it for a number; otherwise its result is "not trusted" with counts only), on the
NYSE sessions from start to end:
- the epoch current at the start is not `seeded` (`fill_nav.history`). Seeding gives a book only to a sleeve that
  holds targets with no fill book (`fill_nav.seed`); this sleeve's book opens from its own fills
  (`value_sleeve_book`), so seeding is not expected. If it is seeded, the result is not trusted, and this file is not
  amended for it;
- at least 90% of window sessions have an available valuation;
- at least 80% of window sessions are clean in the Alpaca account's per-day reconciliation verdicts
  (`<LAB_LIVE_DIR>/reconciliation/<day>.json`, `lab.accounting.reconcile` `RECORD_DIR`; `/api/system` serves only the
  newest `RECORD_DAYS`), pulled with a sha256 per file.

ADR 0025's four clean weeks are a separate condition this file does not judge. Arm (b) scores calls on market closes,
not on the books, so it needs no trust gate.

| | Evidence for | Evidence against | Insufficient |
|---|---|---|---|
| (a) sleeve vs SPY | HAC t of the stressed `a_s` ≥ 2.0 and mean `e_s` > 0 | HAC t of the unstressed `a` ≤ −1.645 (even at paper costs, the one-sided 95% upper bound is below zero) | fewer than 60 available valuations, books not trusted, or neither bar met |
| (b) OW − UW calls | HAC t over weeks ≥ 2.0 | HAC t over weeks ≤ −1.645 | fewer than 20 weeks with both sides (`newey_west_t` returns 0 below 20), fewer than 50 scored OW or 20 scored UW calls, or neither bar met |

Each arm is its own question; no pooling. Arm (a) is the sleeve's answer; arm (b) says whether the ratings carry
information the sleeve's construction may waste. A thin arm ends insufficient, which is a result, never a reason to
extend the window.

## Power (what the one look can and cannot show)
Over 126 sessions (133 from a 2026-11-17 start to 2027-05-28; the figures barely move) the standard error of an
annualised information ratio is about `sqrt(252/126)` = 1.41, so the for-bar needs an observed IR near 2.8. With a true IR of 0.6 (a good long-only stock picker) the chance of "evidence
for" is about 6%, and of "evidence against" about 2%; with no edge, 2% and 5%. The minimum track record length
(Bailey & Lopez de Prado 2012, "The Sharpe ratio efficient frontier", Journal of Risk) to tell an IR of 0.6 from zero
at 95% is about 1,900 sessions. So the expected outcome of arm (a) is **insufficient**. What the look can show: a
large shortfall against SPY (a mean active return several points a year below zero), a kill, or a record whose
volatility and beta are far from those of the long book ADR 0038 describes. Arm (b) removes the market from each call,
but with about 26 entry weeks and a 4-week overlap it holds only about 6 to 7 independent periods, so it too will most
likely end insufficient. What neither can show: that a modest edge exists.

## What each outcome changes
Nothing by itself. The results are input to ADR 0038's review (its rule decides whether `AI_RATINGS_TRADE` stays on);
any size, cap or kill change is a separate risk-reviewed PR and, beyond the sleeve, the owner's yes (AGENTS.md).
Evidence for does not make the sleeve a gate PASS: there is no gate experiment for a model's view.

## Data and feasibility (from the code at 71ed0c06, no live values read)
| arm | field | source | served |
|---|---|---|---|
| a | per-session fill NAV, status, capital, inception | `valuations.jsonl` in the live state dir | **no**: `/api/desk` drops `sleeve_valuations` (`DESK_UNSERVED`) |
| a | the sleeve's fills and their split | `fill_splits.jsonl`, `/api/export?kind=fills` | splits: no; fills: yes |
| a | per-day reconciliation verdicts | `<LAB_LIVE_DIR>/reconciliation/<day>.json` | **no**: `/api/system` serves the newest 28 days |
| b | per-call entry, exit, `excess` | `lab.ratings.scorecard` record | `/api/ratings` `record` (aggregates; per-call rows to confirm) |

**Arm (a) blocked today: the valuation series and the per-day verdicts.** Both wait on a served read or a warehouse
table (#2816; #2762 loads the desk database, not these files); without them at the look the arm is "blocked", and no
estimate stands in.
Pulls as in `live_costs_preregistration.md`: `DESK_ANALYST_TOKEN` on the owner's PC, git-ignored `data/own/<date>/`,
sha256 per file.

## Cannot conclude
Anything about real money (Alpaca paper fills at the quote, with no impact); whether another model, prompt or
universe would do better; whether the edge, if any, survives a regime the window did not see.
