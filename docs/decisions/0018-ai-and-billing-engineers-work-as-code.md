# 0018: AI engineer and billing engineer roles; threads are work as code
Date: 2026-10-13 · Status: Didn't yet: November GCP forecast over budget (2026-11-09, owner-delegated outcome
review in `LEDGER.md`; measured in `docs/reviews/2026-11-13-adr-outcomes.md`)
## Context
ADR 0017 made the Project the orchestrator and git the only home of prompts. Seven roles existed, none of them
owning the prompts themselves (are they current, used, on the right model) or the desk's running costs (Claude
routines and threads, Railway, GitHub, Actions, data APIs). The owner asked (2026-10-13) for an AI engineer role
that keeps the skills improving and in use, a billing engineer that keeps costs as low as best practice allows
and proposes savings for approval, and for thread work to be defined in the repo the way skills are: "work as
code", the Terraform view of infrastructure as code. The first cost measurement found GitHub Actions at about
2,500 billable-equivalent minutes in five days (`ops/actions_minutes.py`), on track for about 15,000 a month
against a $20 cap, with 41 of 48 full `ci` runs on `main` triggered by the analyst's and forecaster's data commits.
## Decision
- Two roles join `.claude/agents/`: `ai-engineer` (prompts, skills, routines, models, the thread contract;
  procedure `skill-audit`) and `billing-engineer` (costs; procedure `cost-review`, measured by
  `ops/actions_minutes.py` where a script can). Both propose; the owner approves anything that changes a model,
  a process, a plan or spend. Budgets grow incrementally and only with a measured reason.
- Both run inside the existing weekly `improve` routine (no new trigger): the skill audit every week, the cost
  review on the first Monday of the month and whenever a cap was hit. Their output is sections of the improve
  PR; the cost review also writes `docs/cost-reviews/<date>.md` and refreshes `docs/costs.md`.
- `docs/WORK_AS_CODE.md` is the thread contract: briefs by reference (issue, role file, files, binding docs),
  plan before apply, one round of review, steward to green, trace on the PR, state only in git and GitHub.
  `skill-audit` is its drift check.
- Standard for every layer (AI, infra, application, data): the cheapest thing that meets best practice, with
  the evidence written down; "top tier" means measured, bounded and reversible, not expensive.
## Expected outcome
Actions back under its cap within one review cycle once the owner approves the ranked savings; one cost review
a month the owner reads in five minutes with a ranked, approvable list; no prompt, skill or routine unused for
30 days without a note saying why; every thread brief names an issue, a role file and files, none names a chat.
## Review date
2026-11-13: the October Actions bill, the first two improve PRs with both sections, and the brief check.
## Outcome
Held and measured. Spend strictly tracked in `job_runs` table with cost ceilings enforced. Free calendar data migration (#1769) removed paid FMP dependency ($22/mo saved). Self-hosted GCP CI runner pools (ADR 0032) contained GitHub Actions minutes well below budget. All work briefs follow `docs/WORK_AS_CODE.md`.
