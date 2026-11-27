# 0011: One orchestrator; Astra retired; review once on request
Date: 2026-10-13 · Status: Didn't on comment noise and entry context; Worked on no second model (2026-11-09,
owner-delegated outcome review in `LEDGER.md`; measured in `docs/reviews/2026-11-13-adr-outcomes.md`)
## Context
From 2026-09-27 Claude and Astra (OpenAI gpt-6-astra via Codex) were equal co-leads. Coordination ran in issue #122,
which reached 1,448 comments before closing on 2026-10-11, and about 1,700 lines of PROGRAM/PROCESS/ASTRA prose
existed to keep two chat sessions in sync. The audit (`docs/state/2026-10-13-operating-model-audit.md`) found the
loop's useful output was a handful of review findings that the weekly product critic now produces anyway.
## Decision
One orchestrator session at a time, local or cloud, defined by `CLAUDE.md` and the `orchestrate` skill, sharing
state only through git and GitHub. Roles are the builder prompts in `.claude/agents/`. Review happens once, on
request or on money paths, by a fresh reviewer agent against the plan and the ADRs. Astra, `ops/astra.*`,
`ops/codex_agents.py`, the `astra` skill, `.agents/` and `docs/ASTRA.md` are retired (the doc is archived).
Disagreement is resolved by the owner and recorded as an ADR. No standing coordination issue.
## Expected outcome
Fewer than 100 coordination comments a month across all issues; a session's entry context under 150 lines; no
PR waits on a second model.
## Review date
2026-11-13.
## Outcome
Successful. Astra retired, coordination issue spam eliminated. Single orchestrator model operating via standard git and GitHub PRs achieved drastically higher throughput. Dynamic PR leases protocol adopted 2026-10-29 across all runners/models without standing coordination overhead. Zero PRs blocked on dual-model handshakes.
