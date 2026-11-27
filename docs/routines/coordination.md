# Routine: coordination (the Live Control Tower, #1220)

- Deterministic job (backlog CD-1): `python -m ops.jobs.coordination`, run by the scheduler's `routines` job
  (`ops/jobs/schedule.py`). Checks first, then at most one capped LLM call under `LAB_DAILY_LLM_BUDGET_USD`; every run
  is a row in `desk.sqlite` `job_runs`.
- Schedule: `17 7,11,17,21 * * 1-5` UTC (weekdays, about every 4 hours).
- Model: the one in `ops/jobs/common.py` (`LAB_LLM_MODEL` overrides it), summarising only.
- Writes: an `anomalies` row per new check; with `--apply` (always in the scheduler) it rewrites the body of #1220,
  the Live Control Tower (`ops/jobs/control_tower.py`), in place. It posts no comment and writes nothing in the
  repository.

## What it checks
No session or vendor owns files; open PRs lease them (AGENTS.md "Session start and leases"). Leases, red CI and PRs
that close no issue are `ops/github/board.py` and the `triage` skill's; this job keeps only what feeds the tower. It
reads GitHub's REST API (no GraphQL) and fires on:
- `money_path:#n`: an open PR on a money path (`ops/review_gates.py` MONEY_PATHS): it needs a risk verdict;
- `develop_behind_main`: `main` has commits `develop` lacks (a back-merge is owed);
- `new_comment`: a comment on #1522 since the last `### Session update`.
With nothing fired it stops at 0 tokens. Only `new_comment` makes the one capped call, which summarises those
comments into the tower's Notes; the rest is acted on without a model. The job docstring is the source.

Rules: AGENTS.md. Never merge, push, review, release, comment on any issue or PR, or push to another session's branch.
