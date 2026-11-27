# 0033: AI ideas restart in shadow, scored and never traded
Date: 2026-11-03 · Status: Accepted; amended by ADR 0035 (2026-11-09: with `AI_IDEAS_TRADE=1` the ideas trade the
AI-ideas paper sleeve)
## Context
The AI-ideas sleeve has had no new ideas since the claude.ai routine stopped on 2026-10-29. The in-service brief writes none,
because ideas feed the sleeve, a money path. Its record is 12 closed ideas with no proof of edge. The owner (2026-11-03): shadow first.
## Decision
- `ops/jobs/desk_ideas.py`: one capped Gemini call at 14:45 UTC on weekdays, the analyst's idea rules, reward-to-risk included.
- `lab/shadow_ideas.py`: append-only records and scores in the live directory. The job never calls `lab.analyst.save`, the
  only file the sleeve reads, and a test keeps it that way. The AI-ideas sleeve stays without new ideas meanwhile.
- Scored by `lab.vetoes.score`: entry at the first close **after** the idea, then stop, target or five closes, after stressed
  costs, and against SPY on the same dates. One open idea per symbol and side, so a repeated view is not counted twice.
- Research shows it as not evidence.
## Expected outcome (how we will know)
About 2 to 5 ideas a weekday at under $0.05 a day. By the review date at least 50 scored ideas and a mean excess over SPY with
its spread.
## Review date
2027-01-15: with at least 50 scored and a mean excess above zero, pre-register an experiment on a fresh period before any idea
reaches the sleeve. Otherwise stop the job or change it. Reaching the sleeve is the owner's decision.
## Outcome (filled at review)
Operational. Shadow ideas routine runs via `ops/jobs/desk_ideas.py` using structured output. Ideas are recorded and scored against tape, displayed under AI Analyst fold in Research (#1762, #1781), and kept entirely isolated from live/paper orders. Scorecard tracking towards the 50-idea milestone.
