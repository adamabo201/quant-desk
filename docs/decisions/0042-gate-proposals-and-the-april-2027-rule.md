# 0042: Four gate proposals and the April 2027 decision rule, for the owner to accept or reject
Date: 2026-11-24 · Status: Accepted 2026-11-24, item by item as each recommends (`docs/decisions/LEDGER.md`, that
day): A, B, D, E and F accepted, C rejected as a bar and its small-grid rule accepted. A, B, C and F need code and
nothing in them is enforced until each item's PR lands (#3585, #3586 and #3587, #3588, #3589); D is ADR 0040 (#2933);
E is a reading, no code · Changes no existing verdict, bar, cap, kill, cost or window; builds on ADR 0025, 0027, 0040
and 0041

## Context
- The gate has four known soft spots, each measured below from committed files. No experiment was run and no holdout
  was looked at to write this: every figure comes from `lab/results/*.json`, `lab/results/trials.jsonl`,
  `lab/experiments/` and the code cited, read on 2026-11-24 at `db8fad97`. A figure that needs a re-run is marked
  "estimate"; one that could not be reproduced is marked "not verified".
- April 2027 is close ([ADR 0025](0025-april-2027-real-money-decision.md)). The forward scorecard
  ([`forward_scorecard.md`](../../lab/results/forward_scorecard.md)) says how little 126 sessions can show, so the rule
  for reading April should be fixed before any April result exists.
- **Existing verdicts do not change under any item here.** `AGENTS.md` "Research rules": "Never change code, costs or
  windows after seeing it and re-run." Items A to C bind only tomls registered on or after the day the owner accepts
  them (`Experiment.registered`, `lab/research/registry.py:180`); every "would have" below is a measure of the soft
  spot, not a re-judgement.

## Decision (proposed; six items, each accepted or rejected on its own)

### A. Deflated Sharpe on returns over T-bills. Recommendation: adopt
**Accepted 2026-11-24, for tomls registered on or after that day; implementation: #3585. Implemented by
#3599 (`registry.ADR_0042_FROM`, `registry.dsr_basis`). Family trials scored before it stay raw: they count in N
and their recorded variance floors the over-T-bills one (`registry._over_tbills_deflation`), never rescored.
The over-T-bills DSR can come out higher than the raw one when the rival configurations' raw Sharpes are mostly
cash interest (their spread, and so the luck benchmark, shrinks once the rate is taken out; the raw-trial variance
floor limits this when the family has raw rows): that is the calculation this item asks for, and the holdout bar is
unchanged.**
- **Today.** `develop` computes the Deflated Sharpe (DSR) on raw returns against zero:
  `'dev_dsr': round(metrics.dsr(best_r, srs, **deflate), 4)` (`lab/research/registry.py:1133`; `metrics.psr`,
  `lab/research/metrics.py:57-66`). The holdout is already scored over T-bills
  ([ADR 0027](0027-gate-scores-returns-above-t-bills.md), `registry.verdict`, `registry.py:1529`); the develop bar is
  not. A long-biased timing rule collects the cash rate and the market's drift and clears 0.90 with room: 33 of the
  34 PASS, INCUBATE and DEVELOPED backtests on the board have a stored `dev_dsr` of 0.94 or more.
- **Proposal.** For a toml registered on or after the adoption date, `develop` computes the DSR on
  `metrics.excess_returns(best_r, rf)` (`metrics.py:122`), with the trials' per-period Sharpes on the same basis,
  and refuses to run when the T-bill series does not cover the dev window (as `registry._excess` does for a holdout,
  `registry.py:1455`). Would change: `registry.develop` (`registry.py:1079-1143`) and the trial statistics it appends.
- **Measured consequence (estimate, not recomputed).** Had it applied, 10 of the 34 would be below 0.90:

  | experiment | board today | stored DSR | Sharpe, raw → over T-bills | DSR over T-bills |
  |---|---|---:|---|---:|
  | etf-sma-trend-presample-replication | PASS | 0.99 | 1.07 → 0.23 | 0.69 |
  | bond-equity-cross-momentum | DEVELOPED | 1.00 | 0.95 → 0.54 | 0.73 |
  | treasury-curve-duration | DEVELOPED | 0.98 | 0.50 → 0.22 | 0.79 |
  | high-yield-credit-trend | DEVELOPED | 1.00 | 0.80 → 0.42 | 0.80 |
  | golden-cross-etf | DEVELOPED | 0.98 | 0.67 → 0.47 (stored) | 0.89 |
  | bond-momentum-replication (closed, see B) | DEVELOPED | 0.95 | 0.63 → 0.51 (stored) | 0.89 |
  | fed-policy-stance-equity (QUEUE FAIL, see B) | DEVELOPED | 0.98 | 0.57 → 0.41 | 0.86 |
  | breakeven-tips-rotation (QUEUE FAIL, see B) | DEVELOPED | 0.96 | 0.57 → 0.29 | 0.68 |
  | copper-gold-duration (QUEUE FAIL, see B) | DEVELOPED | 0.97 | 0.56 → 0.23 | 0.55 |
  | macro-momentum-duration (QUEUE FAIL, see B) | DEVELOPED | 1.00 | 0.81 → 0.06 | 0.19 |

  The other 24 stay at 0.90 or above: bitcoin-leads-nasdaq lands on the line (0.97 → 0.90), etf-sma-trend holds
  (0.96 → 0.92) and the crypto sleeves barely move (high volatility, near-zero rates in their dev windows).
- **How it was computed.** Each stored `dev_dsr` was first reproduced to within 0.0005 from the results file alone
  (`dev_stats.psr` and `sr_per_period`, and `metrics.expected_max_sr` over the trials `registry.dev_deflation`
  records). The Sharpe was then replaced by the Sharpe over T-bills: the stored `dev_excess.sharpe` where the file has
  one (7 rows), else raw Sharpe minus mean ^IRX over the dev window divided by the stored volatility (27 rows; the
  formula matches the stored figure to 0.001 on the 7 rows that have both; ^IRX came from the local bar cache, which
  is not a committed file). The luck benchmark and the skew and kurtosis term were kept at their raw-return values.
  Only a develop re-run gives the exact figure.
- **What it does not do.** etf-sma-trend-presample-replication keeps its PASS and the DEVELOPED rows keep the bar
  they were registered with and their one forward look.

### B. The registry enforces each toml's own develop bar. Recommendation: adopt
**Accepted 2026-11-24, both parts, the four design closures recorded the same way; implementation: #3586 (part 1,
the fields), #3587 (part 2, the results-file FAILs, risk-reviewed).**
- **Today.** `registry.dev_bar_check` (`registry.py:1521`) knows one develop bar, `promotion['min_dsr']`. Many backtest
  tomls pre-register a second one in their `notes` only ("Develop bar: the holdout is looked at only if ... AND the
  selected trial already meets both report bars", for example `lab/experiments/copper-gold-duration.toml:42`):
  return over cash, and Sharpe against a benchmark. The registry cannot read prose, so `registry.board_verdict`
  (`registry.py:1573`) shows DEVELOPED, "awaiting its one holdout look", for rows whose own rule says the holdout
  is never looked at. `lab/experiments/QUEUE.md` says so itself in its header.
- **Measured.** Of the 25 DEVELOPED rows in [`leaderboard.json`](../../lab/results/leaderboard.json), 14 are recorded
  as FAIL in their own QUEUE row. Ten failed their own pre-registered develop bar: breakeven-tips-rotation,
  consumer-sentiment-contrarian, copper-gold-duration, curve-slope-sector-tilt, fed-policy-stance-equity,
  gold-real-rate-timing, macro-momentum-duration, oil-shock-equity-timing, stock-bond-correlation-hedge and
  vol-managed-efa-replication. Four were closed by their research-review as design failures:
  bond-momentum-replication, bond-momentum-volmanaged-replication, sector-momentum-replication-bonds and
  sector-momentum-volmanaged-replication. All 14 say `live = false`, so nothing trades on the gap; the risk is a
  holdout look in late 2027 on a row whose rule forbade it, and a board that overstates what is in progress.
- **Proposal.** (1) For new tomls, two optional `[promotion]` fields, `min_dev_excess_over_cash` (a yearly return over
  the mean T-bill) and `min_dev_sharpe_vs_benchmark` (a margin over the benchmark's dev Sharpe), read by
  `dev_bar_check` from the `dev_stats`, `dev_excess` and `dev_benchmark` blocks `develop` already saves, so `verdict`
  and `board_verdict` both apply them. `registry.gate_problems` (`registry.py:424`) accepts the two keys (it refuses
  any key outside `DEFAULT_PROMOTION` today, `registry.py:444-446`). (2) One risk-reviewed PR writes the FAIL each
  QUEUE row already records, with its reason, into the ten results files (`lab/results/<name>.json`, a verdict
  path). It changes no bar and looks at no holdout. The four design closures can ride in the same PR with their own
  reason, if the owner wants them recorded the same way.
- **Consequence.** The board's DEVELOPED count goes from 25 to 15, or to 11 with the four, which matches the QUEUE.

### C. Desk-wide trial count as the deflator. Recommendation: reject as a bar, keep it reported, close the small-grid gap
**Accepted 2026-11-24 as recommended: rejected as a bar, kept report-only, the small-grid rule for tomls registered
on or after that day; implementation: #3588.**
- **Measured.** `leaderboard.json` `total_trials` is 1,063; `registry.distinct_trials` over today's `trials.jsonl`
  gives 1,077 of 1,130 rows. The desk reality check counts holdout looks, not trials (47 looks in 32 families), and
  its own summary reads: "9 PASS/INCUBATE looks checked: 3 at or below the best Sharpe expected by luck from their
  window's looks (crypto-trend, etf-sma-trend, etf-sma-trend-volmanaged); 7 at or below the desk-wide one
  (credit-spread-equity-filter, crypto-trend, crypto-trend-atr-stop, crypto-trend-basket,
  crypto-trend-basket-atr-stop, etf-sma-trend, etf-sma-trend-volmanaged). Report-only: no verdict, bar or cap changes."
  ([`desk_reality_check.json`](../../lab/results/desk_reality_check.json) `summary.verdict_reason`).
- **With every trial as N.** The expected best of 1,063 skill-less trials is 3.27 standard errors
  (`metrics.expected_max_sr`'s formula, `metrics.py:74-102`); at the reality check's theory sigma, 1 / sqrt(years),
  the hurdle is a Sharpe over T-bills of 0.99 on the 11.0-year window, 1.11 on etf-sma-trend's 8.7 years, 1.51 to 1.69
  on the crypto windows, 1.56 on the 4.4-year pre-sample window and 2.67 on the 1.5-year one. Eight of the nine scored
  PASS and INCUBATE looks are below it (holdout Sharpes over T-bills 0.46 to 1.48); crypto-trend-presample-replication
  (2.90 on 1.5 years) is above; perp-funding-carry has no stored series and is not scored. The research plan's single
  figure of 1.43 and "every PASS and INCUBATE fails" are **not verified**: no committed file holds them. The count
  treats grid neighbours as independent, so it overstates N.
- **Why not a bar.** Few daily strategies with a realistic Sharpe clear 1.1 over 8.7 years of one history. As a bar
  it ends research on this data and says nothing new; ADR 0040 already answers "the window is used up" with forward
  holdouts. Keep the number on the board (ADR 0040 decision 5, `luck_hurdle`), report-only.
- **The real gap.** With fewer than two trials `expected_max_sr` returns 0 (`metrics.py:96-97`), so the DSR is the
  plain probabilistic Sharpe; with two to four the cross-trial variance is an estimate from two to four numbers. The
  default strategy family (#2244, `registry.strategy_family`, `registry.py:953`; `dsr_family`, `registry.py:967-974`)
  closed part of this, but only for tomls that share a `strategy` function with another toml and have had no look.
  Of the 125 backtest and discovery tomls, 85 have one to four distinct trials of their own (27 have exactly one);
  51 of those were deflated by a family of five or more, 34 were deflated at N below 5, and 11 at N = 1, which is no
  deflation at all. Three of the 11 are on the board as PASS or INCUBATE: credit-spread-equity-filter,
  etf-sma-trend-presample-replication and crypto-trend-presample-replication.
- **Proposal.** For new tomls, `registry.gate_problems` refuses a backtest whose own grid has fewer than five
  configurations unless its DSR takes its idea family's N and variance: a declared `trial_family`, or the strategy
  family when that has at least five trials, or `[deflation] n_trials` and `var_floor` copied from the family the
  QUEUE names for it. Would change: `gate_problems` and `registry.deflation_args` (`registry.py:1008`; today the
  variance floor needs two own trials). A frozen replication keeps one trial but is deflated as its parent was.

### D. Accept ADR 0040 (spent windows). Recommendation: accept
**Accepted 2026-11-24: ADR 0040 is accepted and switched on by #2933.**
- [ADR 0040](0040-spent-holdout-windows-take-forward-holdouts.md) has been Proposed since 2026-11-15 and #2933 waits
  on it. `registry.SPENT_WINDOW_RULE_FROM` is `None` (`registry.py:118`), so the check in `gate_problems`
  (`registry.py:490`) refuses nothing.
- **What acceptance turns on.** The accepting PR (#2933) sets the constant to the acceptance date. From then
  `spent_windows.enforced` runs inside `gate_problems`, so `develop`, `holdout` and `reassess` refuse a new backtest
  or discovery toml whose holdout sits on a spent window unless the holdout is forward (starts on or after its
  `registered` date and the rule date, with a pinned end). `python -m lab.research.spent_windows` today reports 8 of
  the 10 recorded windows SPENT: every one that starts in 2013 or later, for example 2018-01-01..open with 37 looks
  against a limit of 4.
- **Grandfathered.** Every toml committed before acceptance is exempt while its holdout window is unchanged:
  `lab/research/spent_windows_baseline.txt` lists 158 today and the accepting PR rewrites it for all tomls in
  `lab/experiments/` on that day (177 today). ADR 0040 counted 23 of them with a look still pending on 2026-11-15
  (not recounted here); its owner question 2 lets the owner end that exemption.

### E. The April 2027 decision rule. Recommendation: accept this wording, or edit it, before 2027-03-01
**Accepted 2026-11-24, the six lines as written; ADR 0041 is accepted with it.**
- **Why 126 sessions cannot confirm.** The forward scorecard's "still needed at 100% / 50%" column reads 1516 / 6057
  for credit-spread-equity-filter, 1928 / 7704 for crypto-trend, 727 / 2900 for crypto-trend-basket and 729 / 2909
  for etf-sma-trend: "Bailey & Lopez de Prado (2012) minimum track record length at 95% from each holdout's stored
  stressed per-period Sharpe, normal moments (g3 = 0, g4 = 3); fat tails make the true figure longer"
  (`forward_scorecard.md`). So the live sleeves need 727 to 1,928 sessions to confirm, three to eight years; 126
  sessions can only catch a disaster or a book that does not behave like its backtest.
- **What it builds on.** ADR 0025, decision 1: "The desk keeps the goal of trading real money only if both hold:
  etf-sma-trend's fill NAV (`lab/fill_nav.py`, net of fees) is positive over those 126 sessions, and the books
  reconcile clean four weeks in a row ... If either fails, the money goal is dropped". ADR 0041 (Proposed), decision
  2: tracking, "'behind the replay' (HAC t of the shortfall at or below -2) fails"; drawdown, "deeper than the 99%
  limit for that session fails", the limits being -5.3%, -6.9%, -8.2%, -9.6% and -10.7% at sessions 20, 40, 60, 90
  and 126; volatility, "Realized volatility over the window, 98% range: 3.5% to 11.1% (stored 7.3%)".
- **Proposed wording** (written on 2026-11-24, before any April result; the fill NAV so far was not read):
  1. **Stop.** Fewer than 4 clean reconciliation weeks in a row, or etf-sma-trend's 126-session fill-NAV return at or
     below zero: the money goal is dropped (ADR 0025, unchanged).
  2. **Wait.** ADR 0025's two conditions hold but a behaviour check fails (tracking t at or below -2, a breach of the
     99% drawdown limit, or volatility outside 3.5% to 11.1%): the desk stays on paper, starts no real-money work and
     reads the record again at session 252.
  3. **Go to the preconditions.** ADR 0025 holds and every behaviour check passes: the seven conditions of
     `live-roadmap.md` section 4 start, for etf-sma-trend only, at the size its
     condition 6 allows and with the caps and kills it has on paper (`live.ALLOCATION_CAPS`, `live.SLEEVE_KILLS`).
  4. **Kalshi making** joins only if the row-22 look on or after 2027-02-01 passes
     ([ADR 0023](0023-kalshi-maker-forward-shadow.md), `lab/experiments/QUEUE.md` row 22) **and** the
     `kalshi-maker-queue-forward` look (results as of 2027-03-22, `lab/experiments/kalshi-maker-queue-forward.toml`)
     passes its own bar with a net-positive result; and then on Kalshi demo first, never straight to real money.
  5. **The AI looks never decide money**: the forecaster's read against the market (E8, #2801) and the AI ideas
     ([ADR 0033](0033-shadow-ai-ideas.md), ADR 0035) inform, nothing more.
  6. **No strategy is called "confirmed" in April.** The words are "not stopped" and "behaves like its backtest".
- **What accepting it settles.** ADR 0041's choices 1 (the table as a reading), 2 (behaviour override: yes), 3 (the
  99% curve), 4 (the band from -5% to 0 stays a stop) and 5 (wait means session 252). Line 2 adds a condition to
  ADR 0025's "both hold", so it needs the owner's own words in the ledger; this ADR writes none.
  Would change if accepted: the status lines of ADR 0041 and this file, and one `AGENTS.md` line under "Owner
  decisions now in force". No code.

### F. A dependence-adjusted Sharpe test for new experiments. To be decided with this ADR (added 2026-11-24)
**Accepted 2026-11-24, for tomls registered on or after that day; implementation: #3589, which names the one
method (effective sample size or HAC) before any new result. Implemented by #3600: an effective sample size,
`metrics.effective_n`, n over the variance ratio of the returns' Newey-West (1987) long-run variance (Bartlett
kernel, the code of `metrics.newey_west_t`) to their plain variance. Lags (`metrics.hac_lags`): the larger of the
Newey-West (1994) rule of thumb floor(4 (n/100)^(2/9)) and the Andrews (1991) AR(1) plug-in bandwidth, at most
n / 2. This is Lo's (2002) non-IID standard error approximated by the mean's variance ratio (dependence in squared
returns ignored) and a minimum correction: a finite-lag kernel still under-corrects very persistent dependence. The
ratio is floored at 1 and the adjusted PSR is the lower of it and the nominal one, so the test is never more
confident than nominal n on either side of the benchmark. It applies to `registry.develop`'s DSR; a study runner
keeps the statistic its toml pre-registered. The develop block records it as `dev_dsr_se`.**
- **Status.** Accepted 2026-11-24 (above). The owner's "do as you recommend" of 2026-11-24
  (`docs/decisions/LEDGER.md`, #3556) first put the question here.
- **Today.** `metrics.psr` (`lab/research/metrics.py:57-66`), and so the DSR built on it, scales the Sharpe by the
  nominal `sqrt(n - 1)`: it treats every period as independent, with no adjustment for autocorrelation in the
  returns. Trend and volatility-managed rules hold positions for weeks, so their daily returns can be dependent, and
  then the test is too confident. The same file already has a Newey-West (HAC) t a few lines above `psr`; the PSR does
  not use it.
- **Evidence.** An outside review (2026-11-24) raised it. Two committed results sit near the 0.90 bar, where it could
  matter: crypto-trend-atr-stop at 0.947 (PASS) and crypto-trend-presample-replication at 0.922 (INCUBATE). Their
  actual autocorrelation was not measured, so whether either would fall below 0.90 is not known.
- **Proposal.** For tomls registered on or after the adoption date, the PSR and DSR use an effective sample size
  (n shrunk by the returns' measured autocorrelation) or a HAC-adjusted standard error of the Sharpe, in place of the
  nominal n. Existing verdicts are not re-judged. Would change: `metrics.psr`, the registry calls that choose it by
  `Experiment.registered`, and their tests.

## What this does not decide
- **The holdout t bar.** The gate asks for a holdout t of 1.0 (`registry.DEFAULT_PROMOTION['min_holdout_t']`,
  `registry.py:120-127`; INCUBATE at `registry.py:1517`). Harvey, Liu and Zhu (2016, "... and the Cross-Section of
  Expected Returns") argue a new factor should clear t > 3. That gap is real and is not proposed here, for one
  reason: t is about Sharpe x sqrt(years), so on 8.7 years of daily data t > 3 needs a Sharpe above 1.0, and a
  Sharpe of 0.6 needs 25 years. No sleeve on the desk can reach it on its history, so the bar would fail everything
  and teach nothing. The desk's answer is elsewhere: forward records (ADR 0005, ADR 0040's forward holdouts) and
  prediction-market studies, where hundreds of independent events make t > 3 reachable (ADR 0026).
- The incubation bar, costs, windows, caps and kills; the verdict of any existing experiment; ADR 0040's look limit.

## Expected outcome (how we will know)
- A and B: no toml registered after adoption reaches a holdout look with a DSR over T-bills below 0.90 or with its
  own develop bar missed; the board's DEVELOPED rows equal the QUEUE's.
- C: no new one-trial toml has a DSR equal to its plain probabilistic Sharpe.
- D: as ADR 0040 states. E: on the review day the owner reads the six lines and acts; nothing about the reading is
  decided after the number is known.

## Owner questions
One answer each: accept, reject or change. A (from which date), B (both parts, or the fields only), C (report-only
plus the small-grid rule), D (ADR 0040, with its own three questions), E (the wording, line by line), F (effective sample size or HAC, new
experiments only).

## Review date
2027-04-15, with ADR 0025 and ADR 0041; the gate items again at ADR 0040's review, 2027-05-15.

## Outcome (filled at review)
