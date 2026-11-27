---
name: next-task
description: Orient a session from git state and pick, lease, plan and staff the next task - read .claude/STATE.md and the open issues, check open PRs and alerts, avoid leased files, open the issue, choose the role from .claude/registry.json and start one builder. Use when the owner says "what's next", "continue", "pick something up" or "run the desk", or a session starts with no bounded task; read-only, for "where are we" at the start of a session or after /clear. Not for a task the owner already named (go straight to its role), shipping a PR (pr-driver) or releasing (deploy).
---
Reads: `.claude/STATE.md`, the open issues, `ROADMAP.md`, the tail of `.claude/failures.jsonl`, `ops/github/board.py`, the open PRs (leases), `.claude/registry.json`.
Writes: nothing in the read-only orient; otherwise an issue with its plan, labelled `in-progress`; a worktree and branch; one role subagent's brief; `.claude/STATE.md` in the task's PR.

Owner decision 2026-10-29 (`docs/decisions/LEDGER.md`; AGENTS.md "Session start and leases"): any session, from any vendor, may take a task and
owns it end-to-end. There is no orchestrator loop and no static file ownership; files are leased by open PRs.

**Read-only orient** ("where are we", start of a session, after /clear; the `prime` skill folded in, 2026-11-22):
steps 1 and 2 only, plus the `## Now` and `## Next` sections of `ROADMAP.md`, the last five lines of
`.claude/failures.jsonl`, `git status -sb` and `git log --oneline -10`. Answer in at most eight lines: where the desk
stands (branch, uncommitted work, open PRs), anything broken or half-done (dirty tree, red develop CI, an open alert,
a recent failure), the top roadmap or open-issue candidate as a hint only. It changes nothing and opens no issue; do
not start building until the owner agrees, then continue at step 3.

1. **Sync.** `git fetch origin`; build in your own worktree off `origin/develop` (on the PC, from WSL:
   `git worktree add --lock -b <branch> ~/wt/<topic> origin/develop`, `docs/operations/local-pc.md`; elsewhere
   `../<topic>`), never by switching branches in a checkout another session uses. Read `.claude/STATE.md`
   (the session-start hook prints it with the top `in-progress` issues).
2. **Look for fires first.** `python3 ops/github/board.py` (open PRs and checks, in-progress issues with no PR,
   alerts, LIVE and ORPHAN worktrees; an ORPHAN is `handoff` "Pick up" work) and develop's last runs (`gh api 'repos/{owner}/{repo}/actions/runs?branch=develop&per_page=5' -q
   '.workflow_runs[] | [.name, .conclusion] | @tsv'`). An open alert or a red develop outranks the rest: `incident-triage`.
   When triage finds the alert is a code bug, not an outage: open a separate task issue linking the alert (the
   alert issue belongs to `ops/jobs/alerts.py`, which closes it), then go to step 5 or `plan-feature` for it.
3. **Leases.** The board's open PRs and LIVE worktrees, `gh pr list --state open --json number,files` for the files,
   and `git branch -r --sort=-committerdate | head -20`. A file in an open PR or on a branch pushed in the last day is leased: pick work that avoids it.
   Exempt: `.claude/STATE.md`, which every task may edit and which rebases trivially (keep both sides of a conflict).
4. **Pick.** Issues are the to-do list: the first unblocked Now item in `ROADMAP.md`, else an open issue with no PR
   and no `in-progress` label whose files are not leased (`gh issue list --state open --limit 30`). First drop
   candidates already done: a merged PR naming it (`gh pr list --state merged --search '<issue or title>' --limit
   5`); close such an issue with that PR. Reuse its open issue or open one (`gh api repos/{owner}/{repo}/issues -f title='<title>' -F
   body=@issue.md -f 'labels[]=in-progress'`; `gh` here is the REST adapter, no GraphQL) with `## Scope` and
   `## Acceptance Criteria` checkboxes.
5. **Plan before apply.** Three to eight lines in the issue: what changes, which files, risk, rollback, money path
   yes/no (`MONEY_PATHS` in `ops/review_gates.py`). A plan that needs an owner decision stops here with one question.
   A plan that builds an order path from a ledger line first restates the line in one sentence and has the owner
   confirm it (`docs/decisions/README.md`).
6. **Staff.** Find the role by trigger in `.claude/registry.json` (or the routing table in `docs/process/work-as-code.md`).
   Small and in-context: do it in this session under that role's file. Long or parallel: start that role as one
   subagent in a worktree, briefed by reference only (issue URL, role file, files it may touch, binding docs,
   acceptance criteria). Work spanning roles is one issue per role with the interface written in both.
7. **Review once and ship.** Money path: risk-officer, once, independent. Research: `research-review`. Then the
   `pr-driver` skill to merge and `deploy` to release.
8. **Record.** Tick the issue; update `.claude/STATE.md` in the same PR when the work changes it; an ADR for a decision; `ops/jobs/control_tower.py --apply` rewrites #1220 after a merge (never a
   status comment on #1220 or #1522). Then back to step 2, or stop.

Stop and tell the owner in one message: red `ci` on develop or main, a `risk:block`, an open P0 alert, or any step
that needs a secret, a purchase, a live order, `LAB_LIVE_EXECUTE`, a dashboard-only change or a ruleset bypass.

Guardrails: `docs/reference/agent-guardrails.md`.
