# 0007: Explore tier forward-trades unproven strategies; never evidence
Date: 2026-09-28 · Status: Parked (2026-11-22, owner, `LEDGER.md` simplification 6 line: the entry gate stays shut,
#2341 is not built, review 2027-01-15); was Accepted
## Context
The owner wanted to learn how FAIL and unrun strategies behave while held, at an expected loss, without
contaminating the research record.
## Decision
An explore tier on a separate Alpaca explore paper account and a separate crypto demo budget ($5,000): equal risk
per member, ≤10% each, long exposure ≤100%, −20% latched kill per member, −10% tier pause, 126-session box, a
committed roster per member before its first order. Its records never enter `trials.jsonl`, the leaderboard or
`verdict()`. Promotion only through a new pre-registered experiment with a ≥126-session forward holdout, to
INCUBATE, never straight to PASS. (`lab/explore/PROTOCOL.md`)
## Expected outcome
Behavioural knowledge of held strategies at a bounded, labelled cost; no member is admitted by having been held.
## Review date
At the end of the first 126-session box: NYSE session 126 counting the roster's start as session 1 (`lab.explore.review_date`), whenever the start is set; the start is unset today (corrected 2026-11-12, #2322). Cohort P&L against its luck benchmark, kills fired, promotions.
## Outcome
Operational under `lab/explore.py` and `lab/explore/PROTOCOL.md`. Separation from the primary strategy paper account is enforced in code; no explore record contaminates research trials or affects incubation without a pre-registered experiment. The first cohort box has not started (corrected 2026-11-12, #2291): the roster's start is unset and the explore trader refuses every trading session while the explore entry gate (`lab.safety.EXPLORE_PARTITION`) is shut, so no explore order has been sent.
