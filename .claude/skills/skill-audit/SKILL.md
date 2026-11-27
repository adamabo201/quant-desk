---
name: skill-audit
description: Audit the desk's prompts as code: are the role agents, skills, their registry (.claude/registry.json), routines and the work contract current, used, and on the right model and tooling; add, merge or retire a role or skill; propose at most three small changes with evidence. Use monthly by hand, after a session or routine failed for a prompt reason, or when the owner asks whether the desk works at the state of the art. Not for cost questions (cost-review) or editing trading code.
---
Reads: `.claude/registry.json`, `.claude/agents/`, `.claude/skills/`, `docs/routines/`, `docs/process/work-as-code.md`, thirty days of git and PR history, `job_runs`, `.claude/failures.jsonl`.
Writes: at most three small changes to those files and `last_reviewed` in the registry, in a draft PR; model and process changes only as proposals.

Owner rule (2026-10-13, ADR 0018): prompts, models and the way threads are briefed and run are desired state in
git (`docs/process/work-as-code.md`); this audit is the drift check. It changes nothing on its own: its output is a
proposal in a draft PR, and model or process changes wait for the owner's approval and an ADR line.

1. **Inventory, scripted.** `python3 ops/github/agent_registry.py` first: it lists every file without a registry entry,
   and every frontmatter/registry mismatch (`Role:` trailers were dropped on 2026-11-22). Then `.claude/registry.json`,
   `docs/routines/`, `docs/process/work-as-code.md`, `CLAUDE.md`; per file its last change (`git log -1 --format=%cs -- <file>`).
2. **Usage, from traces not memory.** For the last 30 days: PRs merged into develop (`gh pr list --base develop
   --state merged --limit 50 --json number,labels`) and their `role:*` labels; routine commits on `main` by prefix (`git log origin/main --since=30.days
   --format=%s | cut -d: -f1 | sort | uniq -c`); `job_runs` rows for the `ops/jobs/` routines. On the owner's PC, what sessions actually did:
   `python3 ops/pc/session_stats.py --days 30` (skills loaded, roles started, repeated command families with no
   skill or script, what filled the context); a family run by hand 100+ times is a script or skill candidate. A role,
   skill or routine step with no trace is listed under "not used" with the likely reason (no task of that kind,
   the brief did not name it, the step is dead).
3. **Drift.** Each routine file against what runs (`ops/jobs/`, schedule, model, budget) and against what it
   actually wrote (files on `main`); each agent's registry `paths` against the files its PRs touched (a role that
   lives outside its paths needs its entry or a new role); each skill against the commands it names (every command still exists and runs;
   `gh` paths work through `ops/github/ghrest/gh` in the cloud); task briefs against the contract in
   `docs/process/work-as-code.md` (issue, role, files, binding docs; no chat history).
4. **Quality and fit.** Per role and per model: `python3 ops/github/agent_scorecard.py --days 30` (first-pass CI,
   rework, reverts; about a minute); add review findings per PR and median time to merge. Per routine: budget hits, empty runs, scorecard (analyst: `/api/research` AI-ideas
   scorecard; forecaster: Brier from `lab/forecasts/last_review.json`). The cheaper model keeps the job when it
   ties (ADR 0016).
5. **Learning loop** (ADR 0020). Read every role's `## Lessons` and the week's routine reports' "Next run is
   better if" lines (the routine reports and `job_runs`). A lesson or line seen twice becomes a rule in the role
   body, a skill step, a playbook line or a test, and leaves the list; a lesson older than four weeks that never
   recurred is deleted. Each list stays at five lines. This housekeeping does not count toward the three changes.
   Then check one role against `docs/process/work-as-code.md` "The bar": the gap that cost the most this week, one line.
6. **Relevance.** Per routine and skill, one line: runs this month, what it produced, who or what consumed it
   (a merged PR, an inbox read, a scorecard move, an owner reply), cost (minutes, model). Verdict: keep / scale
   up / scale down / retire / replace by a script. A job whose output nobody consumed for four weeks is proposed
   for retirement; a repeated manual step or a failure class without an owner is proposed as a new skill or
   routine, with its budget and review date. Retire and add are owner decisions in the PR body.
7. **Top tier.** Read the `claude-api` skill's current model and feature list and the Claude Code release notes
   once; list, one line each, a capability that the evidence says would pay here (a smaller model that passes, a
   feature that removes a manual step, a tool that replaces a prompt), with its cost and what it replaces. No
   speculative adoption; a new capability enters as an experiment with a scorecard and a review date.
8. **Propose, and keep the registry true.** A role or skill added, merged or retired moves its file and its
   `.claude/registry.json` entry in the same commit (`docs/process/work-as-code.md` "Adding or retiring a role or skill");
   set `last_reviewed` on every entry you judged. At most three changes to `.claude/agents/`, `.claude/skills/`, `docs/routines/`,
   `docs/process/work-as-code.md` or `CLAUDE.md`, each small and reversible, with its evidence line and expected outcome,
   in a draft PR on a `<vendor>/<topic>` branch. Model and process changes are proposal
   lines in the PR body for the owner; prompt wording fixes with a clear failure behind them go in the diff.
   Finish with the "not used" list, the drift list and the top-tier list, each kept short.

Guardrails: `docs/reference/agent-guardrails.md`.
