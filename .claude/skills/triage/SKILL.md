---
name: triage
description: Sweep everything in flight and leave it in its true state - open PRs driven to merged or handed back, in-progress issues with no PR resumed, closed or re-labelled, stale drafts closed, and a release when merged work is waiting - starting from ops/github/board.py, then one short report. Use when the owner asks "how are we doing on PRs and issues", "finish all the PRs", "fix all the issues", "is it time to release", or before a session ends with work open; and unattended until a stop time ("keep working until 7am", "work in iterations while I'm away", /loop). Not for picking one new task (next-task), driving a single PR (pr-driver), an alert (incident-triage) or the PC research loops (ops/pc/pc_loop.sh).
---
Reads: `ops/github/board.py`; unattended, `/healthz` and what `next-task` reads.
Writes: merges through `pr-driver`, fixes under an hour, issue labels and closures, a release through `deploy`, a short report; unattended, what `next-task` writes and the morning report `docs/wiki/Sessions/<date>.md` in a docs PR.

The owner tracks work through issues and PRs, not chat; this leaves every item true, quietly (AGENTS.md "Shipping").

1. **Board.** `python3 ops/github/board.py` (one call; do not rebuild it with `gh pr view` per PR). An open alert or
   red develop outranks everything: `incident-triage` first.
2. **PRs**, oldest first. Leased by a LIVE session (board) or pushed in the last hour by someone else: leave it.
   - green and ready: `pr-driver` step 4 (merge), one at a time, `git fetch` between merges (a stale-green merge
     turned develop red, 2026-11-11).
   - red: reproduce with `python3 ops/check.py` on its branch in your own worktree; a fix under an hour is yours
     (`pr-driver`); longer, comment the cause once and leave it to its role.
   - money path with no verdict: risk-officer, once, with the diff (`pr-driver` step 2).
   - draft untouched for 7 days: ask the owner in the report, never close another session's draft yourself.
3. **In-progress issues with no PR.** Look for its branch (`git branch -r | grep <n>`) and an ORPHAN worktree:
   work found → `handoff` "Pick up". Nothing found and untouched for 7 days → remove `in-progress`, one line why.
   Done by a merged PR (`gh pr list --state merged --search '#<n>'`) → close it naming the PR. A plan row in
   `.claude/plans/README.md` that no longer matches its plan's `## Deviations` → fix the rows in this sweep's PR.
4. **Release.** Merged PRs waiting on develop and no release running → `deploy`. One release at a time.
5. **Report**, readable in 30 seconds: merged, released, fixed, left and why, what needs the owner. No comment on #1220
   or #1522; `ops/jobs/control_tower.py --apply` refreshes #1220 after a merge.

**Unattended** (the `overnight` skill folded in, 2026-11-22): `/loop triage until <HH:MM> in the owner's local time; skip #<n>`
(self-paced). First iteration only: convert the stop time to UTC; write down the issues the owner named and any
"never touch" PRs; `handoff` "Pick up" once. Each iteration, in order, then schedule the next wake-up (20-30 min
idle, sooner while a CI run is pending):
6. **Health.** `curl -s https://example.com/healthz`. Not ok or not live → `incident-triage`, and no other change
   this iteration.
7. **Sweep.** Steps 1-4 above.
8. **Build.** With fewer than two builders running: `next-task` (or the owner's named list first), one role
   subagent in its own worktree. Money paths get their risk verdict before merge. Nothing that needs the owner
   (`pr-driver` step 8): note it for the report instead.
9. **Stop** starting new work 30 minutes before the stop time; finish or `handoff` "Leave" what is open. At the stop
   time write the morning report `docs/wiki/Sessions/<date>.md` in a docs PR (merged, released, open with why, needs
   the owner), and its summary as the session's last message.

Never, unattended: touch secrets or `LAB_LIVE_EXECUTE`, restart the GPU labelling or the PC loops, run more than two
builders (the PC hard-resets under load), push to another session's branch, or bypass a ruleset.

At most two builder subagents at a time (the PC has hard-reset under load, `docs/operations/local-pc.md`
"Stability"). Stop conditions are `pr-driver` step 8's. Guardrails: `docs/reference/agent-guardrails.md`.
