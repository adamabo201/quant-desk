# 0002: Pre-registration, append-only trials, one holdout look
Date: 2026-09-25 (re-run rule 2026-09-27, #122) · Status: Accepted
## Context
Minute-scale strategies had died on fees and repeated tweaks of failed experiments were inflating apparent edge.
## Decision
A new idea is a new `lab/experiments/<name>.toml` with one hypothesis. `develop` touches only the development
window; every configuration is a trial in an append-only ledger and the Deflated Sharpe counts them all; the holdout
is looked at once; costs are stressed. Re-runs on identical inputs do not count; re-runs on changed inputs do.
Only PASS trades automatically; INCUBATE gets a labelled 10%.
## Expected outcome
Forward records match backtests within the stated bands more often than not; no strategy is admitted by a widened
bar. Of 47 specs and 726 trials at 2026-09-28, one (etf-sma-trend) cleared holdout t ≥ 2.
## Review date
2027-01: compare each live sleeve's forward Sharpe and drawdown with its holdout.
## Outcome
Held strictly. `lab/results/trials.jsonl` remains append-only with distinct trial counting preserved. All experiments run through pre-registered configs with stressed costs. Only PASS/INCUBATE strategies trade paper sleeves under automated allocation. Deflated Sharpe calculations remain the binding research bar.
