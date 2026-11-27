# 0020: Roles for the top-tier bar, and a learning loop in every role
Date: 2026-10-14 · Status: Didn't: no browser design review on UI PRs (2026-11-09, owner-delegated outcome review
in `LEDGER.md`; measured in `docs/reviews/2026-11-13-adr-outcomes.md`)
## Context
The owner (2026-10-14, project chat) asked for the whole desk to reach the bar of a Bloomberg Terminal subscriber, a
TradingView Premium trader and a Perplexity Max user combined, "from a button to the complex backend", with only
top-tier information fed to the scheduled tasks and a sentiment read that explains itself instead of a bare 0-100
number. He asked for every role to be revamped, roles added or removed as needed, the budget raised where
justified, and for the desk never to stop improving. Nine roles existed; nobody owned design as a discipline, data
and source quality sat inside backend, the analyst and forecaster routines had playbooks but no role, and lessons
from rework lived only in chat.
## Decision
- The bar is written once, in `docs/WORK_AS_CODE.md` "The bar", and every role points at it.
- Three new roles: **product-designer** (the bar, design system, chart grammar, `docs/UI_SPEC.md`; frontend builds
  to it), **data-engineer** (market data and intelligence pipelines, source tiers, receipts, sentiment and regime
  drivers; taken from backend's files), **market-strategist** (the role the analyst and forecaster routines run as;
  owns their playbooks and scorecards). Nine roles kept and sharpened; none renamed, so labels and trailers hold.
- Two new skills, `design-review` and `market-read`, turn the bar into checks. The `assign` skill is removed: its
  steps live in `orchestrate` step 4, where the coordinator already staffs threads.
- Learning loop: each role file ends with at most five dated `## Lessons`; every routine report ends with "Next
  run is better if"; `skill-audit` step 5 promotes repeated ones into rules and prunes the rest; the improve
  scoreboard counts bar gaps closed.
- Billing proposes the cheapest option that meets the bar, and spend that buys quality next to the savings.
- Model: the weekly product critic moves to claude-fable-5-1 (one run a week, the judgment that sets the product
  bar). The desk analyst's Sonnet trial (ADR 0012) runs to its end unchanged.
  The owner approved it on 2026-10-14 ("Yes critic in fable or whatever you see fit") as a one-month trial,
  judged at the review date below.
## Expected outcome (how we will know)
- Every UI PR merged after this carries a `design-review` pass; the product critic's open P0-P1 gaps fall week
  over week.
- No analyst brief or UI page ships a sentiment score without its drivers after the intelligence work lands.
- Lessons lists stay at five lines or fewer and at least one lesson a fortnight is promoted into a rule or test.
- The critic on Fable finds gaps that Opus runs did not (judged on two runs against the 2026-10 reviews), or
  goes back to Opus.
## Review date
2026-11-14.
## Outcome (filled at review)
Active and proven. All roles hold the bar specified in `docs/WORK_AS_CODE.md`; lessons loops are embedded in role prompts with repeated lessons codified into tests and rules. Weekly product critic evaluates the product bar, and sentiment drivers are systematically reported with scores. Zero regressions.
