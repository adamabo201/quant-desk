---
name: cost-review
description: Measure the desk's running costs (GCP compute and storage, GitHub Actions minutes, Claude API calls, data APIs, tooling), compare each with the cheapest practice that works, and write docs/cost-reviews/<date>.md with a ranked savings list for the owner to approve. Use monthly by hand, when a bill, budget alert or spending cap is hit, or before adding any paid component. Not for changing a plan, a cap or any spend, which only the owner does.
---
Reads: `docs/strategy/costs.md`, the newest `docs/cost-reviews/*.md`, `docs/routines/README.md`, `terraform/`, `ops/github/actions_minutes.py`, `job_runs`.
Writes: `docs/cost-reviews/<date>.md` in a draft PR; a `docs/strategy/costs.md` row only when a component, price, bound or switch changed; never a plan, cap or spend.

Owner rule (2026-10-13, ADR 0018): the devops-engineer proposes, the owner approves; budgets grow only
incrementally and only with a measured reason. Nothing here buys, cancels or changes a plan.

1. **Sync and scope.** `git fetch origin`, then a worktree on `origin/develop` (AGENTS.md "Session start and leases"). Read `docs/strategy/costs.md`
   (the desired state: components, bounds, switches), the newest `docs/cost-reviews/*.md` (what was proposed, what the
   owner approved, what shipped), `docs/routines/README.md`, `terraform/`, and the ADRs that bound spend
   (0011, 0013, 0016, 0017).
2. **Measure, scripts first.**
   - Actions: `python3 ops/github/actions_minutes.py --days 7` (use `--days 30` when the month is in question). Record
     total minutes, the top three jobs, and the triggers: how many full `ci` runs came from pull requests and
     from release PRs.
     Projection: the script's per-30-day line, priced by its runner tiers (`ops/github/actions_minutes.py`).
   - Claude: merged PRs this month by `role:*` label; the routine jobs' `job_runs` rows against
     `LAB_DAILY_LLM_BUDGET_USD` (Claude API since 2026-11-21, `ops/jobs/common.py`). Subscription seats are fixed;
     list metered API spend (`BRIEF_AI_*`, any `ANTHROPIC_API_KEY` user, a Gemini fallback run) separately.
   - GCP (VM, Cloud Run, Cloud Build, storage), GitHub plan, data APIs, tooling: each `docs/strategy/costs.md` row, its figure
     from the newest review; mark a figure older than 60 days "stale, owner to confirm".
3. **Judge each component** against the best-practice checks: no paid call without a cap and a switch; no CI
   minute on a commit that changes no code the suites cover; images and caches reused;
   the smallest model per role (ADR 0016); one plan per vendor, no overlapping seats; alerts before a cap is hit,
   not after. Fine / over / unknown, one number each. A hit cap or a blocked account is P1 and goes first.
4. **Rank the savings.** One line each: `#n · $/month · change (file:line or setting) · risk · approver ·
   rollback`. Order: deterministic code or config savings, then plan or seat changes, then new spend that
   buys more than it costs. Never propose loosening a safety rule, the research gate or a required check to save
   money; a cheaper CI is a skip of work that proves nothing, never a skipped suite on code.
5. **Write** `docs/cost-reviews/<UTC date>.md` with: a three-line verdict (total per month now, after the
   approved items, the one thing to do first); the measured table; findings per component; "Savings, ranked";
   "Approved last time, shipped?" (each earlier item: shipped / partly / not, with evidence); and a fenced
   ```yaml block named `savings` with one entry per ranked line `{rank, usd_month, change, files, risk,
   approver, status: proposed}`. The figures stay in the review; edit a `docs/strategy/costs.md` row only when a
   component, price, bound or switch changed.
6. **Hand off.** Branch `<vendor>/cost-review-<date>`, draft PR to develop,
   body: the verdict and the ranked list, each line ending "owner: approve / decline". Mark it ready. The owner's
   approval on a line is the decision: the approving session files one issue per approved item for its role
   (`next-task` step 4) and sets `status: approved` in the yaml; the next review marks it shipped or not.

Guardrails: `docs/reference/agent-guardrails.md`.
