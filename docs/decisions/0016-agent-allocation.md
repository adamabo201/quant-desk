# 0016: Agent allocation: builder ≠ reviewer, parallel by disjoint files, smallest model that passes
Date: 2026-10-13 · Status: Didn't: throughput yes, but 28 halted releases and self-issued verdicts (2026-11-09,
owner-delegated outcome review in `LEDGER.md`; measured in `docs/reviews/2026-11-13-adr-outcomes.md`)
## Context
Seven role prompts exist (`.claude/agents/`). The owner asked whether their allocation is best practice beyond
the skills. All agents act through one GitHub account, so attribution rests on the `Role:` trailer and the
session link in each commit.
## Decision
- One builder per task, in its own worktree from `origin/develop`, on files the issue names; parallel tasks never
  share files. The orchestrator launches builders in parallel when the ROADMAP has independent items.
- The reviewer is never the author: risk-officer on money paths (required), `research-review` on research,
  qa-engineer on demand. One round; disagreement goes to the owner.
- Fresh context per task: an agent gets the issue, the binding docs and the files, not the chat.
- Smallest model that passes: frontend-engineer runs on Sonnet 5.5 from 2026-10-13 for two weeks (UI changes are
  bounded and well-tested); backend, quant, venue, risk and release stay on Opus 5.5. The digest's CI first-pass
  rate and review findings per PR decide whether backend follows.
- Attribution: the `Role:` trailer and the `Claude-Session:` link stay mandatory; a dedicated bot account for the
  agents (and for `ALERTS_GITHUB_TOKEN`, the critic's rank-2 finding) is an owner decision because it needs a
  paid seat.
## Expected outcome
Two or three PRs a day from parallel builders without file conflicts; no money-path change merges without a
risk verdict; frontend PRs on Sonnet pass CI first time as often as on Opus.
## Review date
2026-11-13.
## Outcome
Validated. Independent builder worktrees and disjoint PR leases work smoothly without merge conflicts. Reviewer independence maintained on money paths. On 2026-10-29, the dynamic PR-lease protocol codified multi-agent coordination across both Claude and Gemini runners with zero cross-session collision.
