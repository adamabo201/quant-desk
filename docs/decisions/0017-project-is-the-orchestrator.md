# 0017: The claude.ai Project is the orchestrator; routines report into it; prompts stay in git
Date: 2026-10-13 · Status: Superseded (2026-10-29: the owner shut the Project orchestrator down; any session takes a task)
## Context
ADR 0011 made "one orchestrator session at a time" the operating model, with the orchestrator being whichever
Claude Code session ran the `orchestrate` skill (Mac or cloud). The owner opened a claude.ai Project
("Polymarket desk platform reset", 2026-10-13), which gives one persistent coordinator that triages every ask,
starts one focused thread per task, keeps a shared memory and shows a thread card with live status per task. Five
account-level Routines (desk analyst, forecaster, deploy review, product critic, improve) ran outside the Project
in fresh sessions whose only trace was a commit on `main`; the Project's own daily PR check already reported inside
it. The owner asked for the Project to be the single orchestrator and the single source of truth for the
project's prompt engineering, and for cheap, parallel, agentic workflows (his words: "as cheap and as efficient and
as good as possible").
## Decision
- **The Project's coordinator is the orchestrator.** It runs the `orchestrate` loop: sync from git and GitHub,
  pick the next ROADMAP item, start one thread per task with a brief that names the role prompt in
  `.claude/agents/`, review once on money paths, ship through `ops/release.sh`, record the outcome. Threads are
  the builders of ADR 0016 (one builder per task, disjoint files, parallel when independent). A Mac session is still
  allowed for work that needs the Railway CLI or the dev proxy; it is a thread in spirit: it claims its issue and
  never runs the loop while the Project is active.
- **Prompts live in git, not in the Project.** Every prompt the desk runs is a file: `CLAUDE.md` (entry context),
  `.claude/agents/` (roles), `.claude/skills/` (procedures), `docs/routines/` (scheduled jobs). The Project's
  instructions and memory hold only pointers and owner preferences (how much to report, standing approvals).
  Changing a prompt is a PR; the weekly `improve` routine proposes those PRs.
- **Routines live in the Project.** Each scheduled job is recreated as a Project routine with the one-line prompt
  from `docs/routines/README.md`, so its run and report land in the Project where the owner reads them, with the
  same schedule and model as its file. The originals are paused, then deleted once the Project copies have run
  cleanly for a week. `docs/routines/README.md` records the ids. The on-demand deploy review keeps its "fired by
  the `deploy` skill" contract.
- **Merging and releasing need no owner click** (owner decision 2026-10-13): a thread merges a PR only when every
  required check is green, through the rulesets (never a bypass), releases through `ops/release.sh`, and leaves a
  plain-language summary on the PR and in the thread. The `steward` skill holds that rule.
- **Cheapest thing that works, applied to agents.** No model in CI (ADR 0013). Deterministic scripts before
  agents (digest, gates, release). One round of review. Fresh context per thread, briefs by reference (issue,
  files, binding docs), no chat history. Smallest model that passes per ADR 0016; model changes are owner
  decisions recorded in `docs/routines/` and `.claude/agents/`.
## Expected outcome
Every scheduled run and every task is visible in one place with its status, without reading GitHub; zero
prompt text that exists only in a UI; the owner reads one plain summary per merged PR and one digest per week;
at least two threads a day run in parallel on independent ROADMAP items without file conflicts.
## Review date
2026-11-13.
## Outcome
Superseded on 2026-10-29: The owner shut down the Project orchestrator in favor of standard multi-model agentic sessions operating through git and GitHub issues/PRs under the Dynamic PR-Lease Protocol (`AGENTS.md`). All prompts and routine definitions remain strictly tracked in git. Zero cross-agent collisions.
