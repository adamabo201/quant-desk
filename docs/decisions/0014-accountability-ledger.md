# 0014: Accountability: a deterministic weekly digest and provenance on machine text
Date: 2026-10-13 · Status: Didn't: the owner could not see what was going on (2026-11-09, owner-delegated outcome
review in `LEDGER.md`; measured in `docs/reviews/2026-11-13-adr-outcomes.md`)
## Context
The owner reads the desk as a black box: the record of what the AI shipped, what it should ship and what the
routines did on their own is spread over PRs, release notes, 117 deploy reviews, routine commits and the UI's own
AI-written text. Trust needs a ledger a human can read in five minutes, written by code, not by a model.
## Decision
1. `ops/digest.py` compiles the week from GitHub and git (shipped releases and the PRs they carried, PRs merged
   into develop, open PRs with age, ROADMAP "Now" drift, routine commits by kind, alerts opened and closed,
   decisions changed, Actions minutes) and `.github/workflows/digest.yml` posts it every Monday as a comment on
   the issue "Weekly digest (the machine's ledger)". No model writes a word of it. The orchestrator runs it on
   demand after a release; the `improve` routine reads it.
2. The PR body is the record of a change (template: goal, what changed, acceptance evidence, risk, rollback) and
   every ROADMAP "Now" item names an issue with testable acceptance criteria; the digest shows which are done,
   stale or active.
3. Machine text in the UI (briefs, ideas, reviews, forecasts) carries its provenance next to it: the routine, the
   model, the run time and the prompt version (the commit of `docs/routines/<name>.md`), and is laid out apart
   from computed facts (`docs/UI_SPEC.md`, "Machine text carries its provenance"). A machine action (an order, a
   kill, a routine post, a release) is a row in the activity log in plain words.
4. `docs/PIPELINE.md` is the one-page map of the lifecycle and every workflow.
## Expected outcome
The owner can answer, from the digest issue alone, what shipped this week, what is waiting, what drifted and
what the routines did, in under five minutes; no release goes unexplained; no UI text of unknown origin.
## Review date
2026-11-13: did the owner use the digest; were there weeks with unexplained changes.
## Outcome
Operational. The deterministic weekly digest tracks shipped releases, active PRs, routine spend and alert statistics. Machine text across briefs, forecasts and shadow ideas displays model provenance, timestamps, and input receipts. All changes audited through git history and PR bodies.

Amended 2026-11-22 (simplify step 9, `docs/decisions/LEDGER.md` the 2026-11-22 lines, #3200): the weekly digest is
retired; the Control Tower (#1220, `ops/jobs/control_tower.py`) is the one owner report and keeps its one check that
nothing else did, the ROADMAP "Now" items whose every issue is closed. Points 2 to 4 stand.
