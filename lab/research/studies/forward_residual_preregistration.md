# Factor-adjusted forward returns per sleeve, measurement pre-registration v1 (an extension of E1)

Status: **pre-registered 2026-11-21, amended the same day after its research review and before any residual or fit
was computed on backtest or forward data; NOT RUN.** Issue #2984 (owner go-ahead 2026-11-17, "as you see necessary").
What the author saw: E1's window opened on 2026-11-16. Before writing, the author read `/api/desk` once (2026-11-21)
for an unrelated diagnosis (#2979): etf-sma-trend's fill-NAV series and drift stats, and crypto-trend-basket's status.
No other sleeve's window figure was read, and no residual, beta or factor return was computed. The factors are the
two the issue names (benchmark, trend), chosen before that read. Amended again on 2026-11-23 by the session that
wrote the code (`forward_residual.py`), still before any fit or residual: the rules under "Amendment 2026-11-23"
below. What that author saw: one `/api/desk` read on 2026-11-23 for the risk review of #3377 (whether etf-tsmom-ls
held a position or was in the plan), and the length, spacing and first and last date of each gate sleeve's stored
holdout series (to write the reader); no window return, residual, beta or factor return. It extends the per-sleeve forward scorecard
(`forward_scorecard_preregistration.md`, E1, #2821), which stays exactly as written: same population, window, trust
gate, pins and one look. Measurement only: no trial, no verdict, cap, window, cost or kill changes.

**Question.** `/api/desk` compares each sleeve with SPY or BTC, labelled "not risk-adjusted". How much of a sleeve's
forward excess return is left after the part its declared benchmark and a plain trend factor explain? The residual
has less variance than the raw return, so the same sessions say more (Grinold & Kahn 2000, "Active Portfolio
Management", ch. 3: the information ratio of the residual), and it separates "the sleeve lost" from "the market fell
and the sleeve was long". Trend factor: the 200-day moving-average rule (Faber 2007, "A Quantitative Approach to
Tactical Asset Allocation", Journal of Wealth Management), one form of time-series momentum (Moskowitz, Ooi & Pedersen
2012, JFE 104(2)).

## Factors (fixed now)
For a sleeve with benchmark `B` = E1's row `benchmark` (`forward_benchmark.declaration` for a gate sleeve, E1's own
table `forward_scorecard.OWNED` for an owned book; T-bills `rf` from FRED DTB3, `lab.research.drift.tbill`, as E1):
- **Market:** `B`'s daily total return minus `rf`.
- **Trend:** `B` held while its close is above the simple average of its own 200 most recent daily closes in the
  loader (`lab.data.loaders`, adjusted closes at the look's `DATA_VERSION`, the same in the fit and forward windows;
  for BTC/USD that is 200 calendar days, weekends included), the signal at t's close held over t + 1, else T-bills,
  minus `rf`.
- Both factors are daily returns, compounded over each E1 observation's span exactly as E1 compounds its comparators.
- A sleeve whose benchmark is T-bills has no market or trend factor: its residual is its raw excess, and the row says
  so. A sleeve with no stored backtest (ai-ratings, ai-ideas, tokenized-gap) has no exposures: the residual is not
  computed and the row says "no fit". A sleeve E1 shows as counts only at its look (its own later look) shows counts only
  here too.

## Exposures: fitted on the backtest, frozen before the forward record is read
- Fit window: the sleeve's stored stressed **holdout** net returns as `lab.research.robustness.holdout_returns` gives
  them: the full-resolution baseline artifact, else the stored equity curve at its own spacing (most holdouts are
  stored about every 5 sessions), with the factors compounded over the same spans (`sessions_per_return`). The
  development window is never used: it is the sample the configuration was selected on.
- Regression: `r - rf = a + b_m Market + b_t Trend + e`, OLS on the fit window's spans. `b_m`, `b_t`, their standard
  errors, the share of fit spans with the trend signal on, the fit window, its span count and spacing, and a sha256 of
  its inputs are written to their own file, `lab/results/forward_residual_fit.json`, by this study's first read (which
  reads backtest data only), with E1's pinned config hash and commit copied into it; E1's own file is never edited.
  `a` is reported, never used. No forward session is regressed before that file is committed.
- No refit inside the window: a selection or verdict change ends the record (E1's pin rule), so frozen exposures
  always belong to the configuration that trades.

## Amendment 2026-11-23 (before any fit; cases the text above left open)
- **A fit needs at least 20 usable spans** (a span is usable when the benchmark's closes and DTB3 cover it). Fewer:
  "no fit", with the count.
- **A trend signal that never changes in the fit window** (on in every usable span, or off in every one) makes Trend
  equal to Market, or to zero, and the two exposures cannot be told apart: Trend is dropped, `b_t` = 0 is recorded
  with the reason, and the regression is `r - rf = a + b_m Market + e`.
- Before a benchmark has 200 closes in the loader its trend signal is off (T-bills).
- The 20-span floor was set after seeing each stored series' length: none of the four gate sleeves is near it (the
  shortest has 433 points), so it excludes no sleeve today.
- "No stored backtest" wins over "benchmark is T-bills": ai-ideas and tokenized-gap are "no fit", as the list under
  Factors says. A T-bill benchmark with a stored holdout has residual = raw excess, and its residual sessions still
  needed is E1's raw figure.
- **The freeze is enforced in git, added after the code's research review (#3413):** no exposure is fitted once E1's
  look exists; the residual look refuses a fit file that is not committed unchanged with its last commit older than
  E1's look, or one fitted at a `DATA_VERSION` other than the look's (a data fix then needs a dated amendment here, not
  a silent refit); the fit file records E1's `as_of` and `through` at fit time. The look also refuses a record whose
  observation count or compounded fill-NAV return differs from E1's look.

## Statistic (at E1's one look only, on E1's trusted records)
- Per forward session: `resid = (r - rf) - b_m Market - b_t Trend` on the sleeve's fill-NAV returns over E1's
  window (E1's observations, gaps as E1 spans them).
- Reported beside E1's raw excess over T-bills: the residual's mean (annualized by E1's periods per year), its HAC t
  (Newey-West, E1's lag rule), its information ratio, and `1 - var(resid) / var(raw excess)`, unclipped (out of sample
  it can be below zero).
- **Sessions still needed** for each to mean something: for the raw excess, E1's statistic 7 itself (from the stored
  holdout `sr_per_period`, so the figure equals E1's); for the residual, the same MinTRL rule applied to the fit
  window's residual information ratio per period; at 100% and 50% of each; "no prediction" where there is no fit.
  Shown at every interim read, which reads the backtest only.
- Interim reads: counts and sessions still needed only, never a residual, mean, t or share before the look.

## What each outcome changes
Nothing by itself. A residual with t >= 2 at the look is evidence that the sleeve adds something beyond its benchmark
and trend, which goes into the owner's April 2027 review (ADR 0025) beside E1's raw figures; a residual near zero
says the sleeve's forward result was its factor exposure.

## Cannot conclude
Skill on any factor not named here (carry, value, volatility); anything about a sleeve E1 does not trust; any change
to a bar, cap, kill or allocation. For a trend sleeve (etf-sma-trend, crypto-trend, crypto-trend-basket) the trend
factor is close to the rule itself and the two factors are close to collinear (Trend is Market while the signal is on),
so a residual near zero is the expected result there and says little about skill; the split between `b_m` and `b_t`
is reported with its standard errors and not read on its own.
