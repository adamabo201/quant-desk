---
name: execute-plan
description: Build a task from a plan file in a fresh context - load only AGENTS.md, the plan and the files it lists, run each step's verification, and record deviations in the plan. Use right after /clear with a plan path from plan-feature, or when given a plan file to implement. Not for writing the plan (plan-feature), for a small task with only an issue plan (its role directly) or for merging the PR (pr-driver).
---
Reads: `AGENTS.md`, the plan file and its "Read first" files.
Writes: the plan's changes on the role's branch; `## Deviations` and the `## Done when` ticks in the plan; a PR handed to `pr-driver`.

Adapted from the agentic kit's `execute-plan` skill.

1. Read the plan given as the argument and its "Read first" files. Nothing else up front; open another file only
   when a step needs it. Work as the role the plan names, on a `<vendor>/<topic>` branch from `origin/develop`, or
   from an open PR's branch when the plan or owner says the work stacks on it (say so in the PR body).
2. Owner constraints given now (in the request, not the plan) go under `## Deviations` first, one line each,
   before any step runs; they win over the plan.
3. Check the plan is buildable: each step has a file and a verification. If one does not, fix the plan first and
   say so.
4. Do the steps in order. After each one, run its verification. When a step fails twice, stop and report; do not
   improvise a redesign.
5. When reality differs from the plan, append one line under `## Deviations` (what changed, why) and carry on only
   if the goal is still the same. A step's progress goes in its own plan file only; leave the index
   (`.claude/plans/README.md`) to the PR that finishes or parks the plan, so step PRs of two plans never conflict (#2859).
6. Finish with the suites in `CLAUDE.md` "Run, test, deploy" that cover the change, and `ruff check .`. Tick
   `## Done when`. Report the exact commands, their results and the diff summary, then hand the PR to `pr-driver`,
   unless it waits on an owner approval or a stacked base: then leave it draft, name what it waits on, and label
   its issue `status:needs-user`, with a `Recommendation:` line in its body, when the owner must answer
   (`pr-driver` step 6).
7. When anything went wrong along the way (a failed step, a deviation, a red suite), run `retro`.
