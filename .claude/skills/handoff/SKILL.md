---
name: handoff
description: Hand work between sessions without losing it - "Leave" puts every change on a pushed branch and its issue, updates STATE.md when the desk changed, and prints a short continuation prompt; "Pick up" finds what crashed or ended sessions left (ORPHAN worktrees, unpushed branches, in-progress issues with no PR) and resumes or files it. Use when the owner says "write a prompt for a new session", "I'm going to bed", "continue the session that crashed", "proceed with the last session", before a context limit, or after the PC reset. Not for picking new work (next-task) or sweeping all PRs (triage).
---
Reads: the working tree, `ops/github/board.py` (ORPHAN worktrees), the branch's PR and issue.
Writes: a pushed commit and a draft PR; `.claude/STATE.md` when the desk changed; a continuation prompt in chat; never a deleted worktree or branch.

The PC hard-resets and long sessions compact; the repo, not the chat, must hold the state (AGENTS.md rule 1).

## Leave
1. Commit everything to the task branch with a real message (a WIP commit is fine: `wip(x): <what is left>`), push,
   and open the PR as a draft if none exists, `Closes #n` first. Nothing stays only on disk.
2. The issue gets one comment only if the PR body cannot say what is left; keep the PR body's What & Why current.
3. `.claude/STATE.md` only when the desk changed (a new thread, a decision waiting on the owner), in the same PR.
4. Print the continuation prompt: goal; the issue and PR numbers; the branch and worktree path;
   done; next step; the verification command (`python3 ops/check.py`); leases to avoid; what needs the owner.
   It points at the issue and PR; it never repeats them.

## Pick up
1. `python3 ops/github/board.py`. LIVE means another session is in it right now: leave it.
2. For each ORPHAN worktree: `git -C <path> status` and `git -C <path> diff --stat`; read the branch's PR or issue
   for intent. Still wanted: commit it there as `wip(x): recovered from <worktree>` and push, then continue under
   its role or leave it a draft PR with what is left. Unclear or superseded by develop: tell the owner; never delete
   a worktree or branch without the owner's yes (`git worktree remove` only, never `prune` from WSL).
3. In-progress issues with no PR and no branch: resume, or remove `in-progress` with one line why.
4. Report one line per item recovered, resumed or left.
