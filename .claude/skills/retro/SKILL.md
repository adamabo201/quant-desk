---
name: retro
description: Fix the system, not just the bug - after a red CI, a review finding, rework or an owner correction, find which check, skill step, rule or role lesson would have prevented it, make the smallest such change, and log it in .claude/failures.jsonl. Use after any rework, when the owner says "this keeps happening" or "don't do that again", or at hand-off of a task that went wrong. Not for fixing the bug itself (its role) or the weekly promotion of lessons (skill-audit).
---
Reads: the evidence of the failure (a commit, a PR, the CI run), `.claude/failures.jsonl`.
Writes: one change (a check, a skill step, a role lesson or a reference doc) and one line in `.claude/failures.jsonl`.

Adapted from the agentic kit's `retro` skill; the learning loop is ADR 0020 and `docs/process/work-as-code.md`
"Continuous improvement".

1. State what went wrong in one sentence, with the evidence (a commit, a PR, the CI run, the error text).
2. Find the cheapest layer that would have prevented it; a higher layer is better:
   1. **A check**: a test, a lint rule, a CI step, `ops/review_gates.py` or a hook. Deterministic, cannot be forgotten.
   2. **A skill step**: the procedure in `.claude/skills/<name>/SKILL.md` missed a step.
   3. **A role lesson**: one dated line under the role file's `## Lessons` (cause, rule, PR; five lines max).
      A rule for every agent is proposed for `AGENTS.md` in the PR body; agents never edit its rules themselves.
   4. **A reference doc**: the agent lacked domain knowledge; add `docs/reference/<topic>.md` and link it from the
      `AGENTS.md` pointer table.
3. Make that one change, in the bug-fix PR when possible.
4. Append one JSON line to `.claude/failures.jsonl`, LF-terminated:
   `{"at": "<UTC ISO>", "source": "<ci|session|review|owner>", "kind": "<short-slug>", "summary": "<what happened, PR #>", "target": "<file changed>", "rule": "<layer>: <the rule or check>"}`
5. If `.claude/failures.jsonl` already has two or more lines with this `kind` (`grep -c '"kind": "<slug>"'
   .claude/failures.jsonl`), the fix must be a check (layer 1).
6. Report the one change and the log line.
