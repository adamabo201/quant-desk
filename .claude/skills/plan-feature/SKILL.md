---
name: plan-feature
description: Turn a task bigger than about an hour into one self-contained plan file that a fresh session can execute without the chat history. Use when a task touches several files or areas, needs more than the three-to-eight-line issue plan of next-task step 5, or the owner says "plan", "spec" or "let's design". Not for one-line fixes (just do them), for running the plan (execute-plan) or for a research pre-registration (lab/experiments, research-review).
---
Reads: `.claude/STATE.md`, the issue or `ROADMAP.md` item, the code the task touches and the code that reads it.
Writes: `.claude/plans/<yyyy-mm-dd>-<slug>.md` and its link on the issue.

Adapted from the agentic kit's `plan-feature` skill. Plans live in `.claude/plans/` and are committed with the PR
that starts the work; the issue links the plan.

1. Orient: `.claude/STATE.md`, the `ROADMAP.md` item or issue this serves, and only the code the task touches.
   Before planning to move, rename or trim a file or section, find the code that reads it (`git grep -n '<file or
   heading>' -- ':!.claude/plans/'`; e.g. `ops/jobs/control_tower.py` parses `.claude/STATE.md` sections) and
   list each reader in the plan with the step that keeps it working.
2. Settle the fork points. Ask at most one question; for everything else pick the sensible default and note it.
   A step that needs an owner decision (money path, spend, a safety rule) is written as a question, not a default.
3. Write `.claude/plans/<yyyy-mm-dd>-<slug>.md` using exactly this template:

   ```markdown
   # <task>
   Goal: <one sentence: what the owner can do after this>
   Why: <issue #n or ROADMAP.md item>
   Size: <S under 1h / M half a day / L more; files touched>
   Role: <role file from .claude/registry.json>; money path: <yes/no (MONEY_PATHS in ops/review_gates.py)>
   Read first: <exact paths, the only context the executor loads besides AGENTS.md>
   ## Cause / chosen defaults
   <why this is needed (the failure or evidence); each fork point and the default picked, or the owner question>
   ## Steps
   1. <change> in `<file>`; verify: `<command>` -> <expected result>
   ## Tests
   <new tests, which fail before the change and pass after>
   ## Out of scope
   ## Risks and rollback
   ## Done when
   - [ ] <checkable outcome>; the suites in CLAUDE.md "Run, test, deploy" green
   ## Deviations
   (the executor appends here)
   ```
4. Every step names its file and its verification command. A step that cannot be verified gets split up. A
   verify grep excludes the plan itself (`git grep ... -- ':!.claude/plans/'`), which quotes the strings it hunts.
   A byte or line target is set after subtracting what must stay (readers from step 1, binding rules), not from
   the current size alone.
5. Link the plan from the issue. A PR that only adds the plan says `Refs #n`, never `Closes #n`: the issue stays
   open for the build. End with: "Plan at `<path>`. Run `/clear`, then `/execute-plan <path>`."
