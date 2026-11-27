# 0008: AI ideas sleeve 5% with stops and kill; same-day ideas
Date: 2026-09-25, same-day ideas 2026-09-28 · Status: Accepted; amended by ADR 0033 (2026-11-03: the ideas restart
in shadow, written by `ops/jobs/desk_ideas.py`) and ADR 0035 (2026-11-09: with `AI_IDEAS_TRADE=1` they trade this sleeve)
## Context
The desk analyst routine posts ideas. Without a bounded sleeve and a scorecard they would be opinions, not evidence.
## Decision
AI ideas trade a labelled 5% `ai-ideas` paper sleeve with mandatory stops, liquid names only, a −15% latched kill
and a recorded forward track record; same-day ideas trade 5% of the explore account, booked only on the post's NY
trading day, flattened by 15:50 ET (or the early close), never overnight. Both are judged against simple baselines
(chase-the-tape, SPY open momentum). `docs/ANALYST_PLAYBOOK.md` changes with the contract.
## Expected outcome
A scorecard with enough events to say whether the analyst adds alpha; at 2026-09-28 it was n = 0 (10 ideas, 1
booked, 9 vetoed).
## Review date
2026-12: alpha n, mean and t against the baselines; keep, shrink or stop the sleeve.
## Outcome
Evaluated and updated. On 2026-11-03 (ADR 0033), AI ideas restarted in shadow mode (`ops/jobs/desk_ideas.py`): recorded and scored without writing to `lab.analyst.save`, so ideas do not trade live until a gate experiment demonstrates positive excess alpha across at least 50 settled ideas and the owner approves. Mandatory stops and risk caps remain codified.
