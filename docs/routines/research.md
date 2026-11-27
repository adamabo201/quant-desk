# Routine: research (the weekly research loop, docs/process/autonomy.md)

- Schedule: weekly, Wednesdays 08:00 local on the owner's PC (`ops/pc/pc_loop.ps1` registers the task), and only when
  `lab/experiments/QUEUE.md` has a ready row (status `open`, not `needs code`, a data check or an `open (forward)` row
  before its look date) or an idea-loop PR is open; otherwise `ops/pc/pc_loop.sh` exits 0 before Claude starts
  (2026-11-22) and logs the `needs code` count.
- Model: the PC's `claude` default (`pc_loop.sh` names none), run as the quant-researcher role
  (`.claude/agents/quant-researcher.md`).
- Writes: one PR to `develop` on branch `research/loop-<UTC date>`: new `lab/experiments/<name>.toml` files, the
  runner's results, and its lines in `lab/experiments/QUEUE.md`. Never code, never `AGENTS.md`, never `main`.
- Budget: 60 minutes; at most two experiments per run.
- Where: the owner's PC (ADR 0034), started by `ops/pc/pc_loop.ps1`; every research command runs through
  `ops/pc/research_local.sh` (the hosted `research.yml` was retired in #1801).

## Prompt
Run as the quant-researcher role (`.claude/agents/quant-researcher.md`) and the bar in `docs/process/work-as-code.md` (ADR 0020).
End your final report with one line: "Next run is better if: ...".
You are the research loop of a paper/demo trading desk (repo example-owner/polymarket-research-desk). Read
CLAUDE.md, AGENTS.md (the research rules bind you), lab/experiments/README.md and lab/experiments/QUEUE.md. Work on
branch `research/loop-<UTC date>` from origin/develop.
1. Health of what trades: run `ops/pc/research_local.sh reassess` on your branch and read its summary. For each live sleeve
   (PASS, INCUBATE, capped), compare its forward record (/api/research and /api/desk with DESK_ANALYST_TOKEN, never
   printed) with the rule AGENTS.md sets for it. List any sleeve that breaks its rule; never change a cap, kill or
   allocation yourself.
2. Pick the top `open` line of QUEUE.md (its table) whose data is free. Never add or pick an idea from the closed
   families its header names. A line that is a venue check or needs a machine you lack stays open; take the next. Write its `.toml` (one-sentence
   hypothesis naming the economic effect or paper, stressed costs, the standard windows), using strategy code that
   already exists in `lab/strategies/`; if the idea needs new strategy code, mark the line "needs code" and take
   the next one. Commit and push, then run `ops/pc/research_local.sh develop <name>`. If the development bar is met, get one
   `research-review` comment on the PR and run `HOLDOUT_REVIEW=<that comment's URL> ops/pc/research_local.sh holdout <name>`
   once (the script refuses a holdout without it). Merge the runner's results PR into your branch, or note its URL.
3. Repeat step 2 once more at most.
4. Update QUEUE.md: write each result on the idea's own line in the status column: the date, verdict, return over
   T-bills and the one number that decided it.
   A failed idea is never retried under a new name. Then rebuild the board, which develop, holdout and study never
   do: `~/.venvs/desk/bin/python -m lab board` (rewrites `lab/results/leaderboard.json` and `cash_hurdle.json` from
   the tomls, results files and `trials.jsonl`; it writes no results file) and commit it with QUEUE.md.
5. Open the PR to develop, titled with what it found (the title is its `CHANGELOG.md` line). Its body: the verdicts, the sleeves breaking
   their rule, and the next two queue lines. A verdict that changes what trades is a money path and asks for the
   risk-officer review in the body.
Finish with a short report: what was tested, the verdicts, any sleeve breaking its rule, the PR URL.
