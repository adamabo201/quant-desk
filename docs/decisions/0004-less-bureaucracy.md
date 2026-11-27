# 0004: Risk verdict only on the order core; QA on demand; no release window
Date: 2026-09-26, tightened 2026-10-07 · Status: Accepted
## Context
Each PR needed QA and risk verdicts and releases waited for trading windows. With a week-old paper desk, shipping
mattered more than uptime, and the verdict queue was the bottleneck.
## Decision
A formal RISK verdict is required only for `MONEY_PATHS` in `ops/review_gates.py` (code that can place, size, stop or
kill orders, or decide what trades). Everything else ships on green `ci` and `review-gates` with an optional review.
QA is on demand. Releases run at any time; the acceptance-box check is advisory. Guard rails get re-tightened by
owner decision once the desk is latency-sensitive or executes many actions at once.
## Expected outcome
More merged PRs per week with no increase in production incidents caused by unreviewed money-path changes.
## Review date
2026-12: incidents from unreviewed changes (target 0) against PRs shipped per week.
## Outcome
Successful. PR throughput increased substantially without compromising execution safety. Restricting formal risk reviews to `MONEY_PATHS` (with runner infra re-added on 2026-10-24) eliminated developer bottlenecks while strictly safeguarding the live order engine. Zero money-path incidents occurred from unreviewed changes.
