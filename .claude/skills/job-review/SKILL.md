---
name: job-review
description: Score what the desk's in-service AI jobs (`desk_brief`, `desk_ideas`, `forecaster`, `desk_analyst`, `coordination`) actually produced in `job_runs` - right (acted/stored), wrong (refused by schema, source or number-grounding guards), sourced (citation coverage), and stale (past SLA), the scored shadow ideas by prompt version, and the forecaster against the market (E8). Use weekly or after a routine failure to audit AI job output quality and prompt-to-playbook fidelity. Not for role/skill file drift (`skill-audit`) or cloud infrastructure billing (`cost-review`).
---
Reads: `job_runs` through `ops/jobs/job_review.py` and `ops/jobs/ideas_review.py`, `/api/forecasts`, `docs/product/analyst-playbook.md`, `lab/forecasts/PLAYBOOK.md`.
Writes: a report in chat; a small PR with a regression test when a guard or a prompt line needs fixing; no paid model call.

Owner rule (issue #1804): review what the AI jobs actually produce in `job_runs`, not just their prompt text. Run the deterministic scorer first and make no paid model call.

1. **Run the deterministic scorer.** Execute `python -m ops.jobs.job_review --days 7` (or `--json` for structured output) against `desk.sqlite`. It reports per job (`desk_brief`, `desk_ideas`, `forecaster`, `desk_analyst`, `coordination`):
   - `right`: runs that passed validation and acted (`stored brief`, `recorded N shadow idea(s)`, `posted` forecasts, or `checked` settlements).
   - `wrong` and `refused_items`: runs where the model output was rejected (`answer refused`, `ungrounded number`, `cites no known source`, `store refused`) or individual shadow ideas failed the 1.5R asymmetry / citation guards.
   - `sourced`: fraction of brief points, shadow ideas, and forecast events carrying explicit citations (`refs` / `sources`).
   - `stale`: whether `age_hours` since the last healthy run exceeds `SLA_HOURS`.
2. **Inspect failures by cause.** When `wrong > 0` or `refused_items > 0`, read the rejected rows directly:
   `sqlite3 data/live/desk.sqlite "SELECT job, started_at, status, substr(output, 1, 300) FROM job_runs WHERE status IN ('rejected', 'load_error', 'llm_error') ORDER BY id DESC LIMIT 10;"`
   Classify each refusal into:
   - **Ungrounded number**: model invented or mis-rounded a figure not in `inputs`/`sources` (`ops/jobs/desk_brief.py` `_ungrounded_numbers`).
   - **Uncited claim**: point or idea lacked a valid source index in `refs`.
   - **Asymmetry / playbook violation**: `target_pct < 1.5 * stop_pct` or non-universe ticker (`docs/product/analyst-playbook.md`, `lab/forecasts/PLAYBOOK.md`).
   - **Recall** (#2763): each `acted` row of `desk_brief`, `desk_ideas` and `forecaster` ends `recalled: n`, the past cases its prompt carried (`lab/analyst/recall.py`), or `recalled: 0 (recall failed: <reason>)` when the read failed and the run went on without it (#3299). Count the rows that say recall failed apart from the rest, so a daily failure does not read as "nothing matched". `recalled: 0` with no failure on every run, while the desk has scored ideas or settled forecasts, means the match is not finding them. Say which it is.
3. **Results by prompt version.** `python -m ops.jobs.ideas_review` (or `--json`; `--state-dir DIR` for another state dir)
   groups the scored shadow ideas by the `prompt_version` that wrote them: date range, n, wins, mean after costs, mean
   against SPY, vetoed and open. Judge a prompt change only between versions not flagged `too few (<20)`; until then,
   do not change the prompt again on its results alone.
4. **Forecaster against the market (E8).** Save the served copy, then score it:
   `curl -sf -H "Authorization: Bearer $DESK_ANALYST_TOKEN" https://example.com/api/forecasts > /tmp/forecasts.json && python -m ops.jobs.job_review --forecasts /tmp/forecasts.json`.
   The last section prints, between looks, counts only: tickers settled, families, versions, duplicates, no history,
   retired still tracked and the events still needed at the planning bounds. On or after a look it adds that look's
   Brier difference, clustered interval, skill score and verdict, with the look's cutoff
   (`lab/research/studies/ai_calibration_preregistration.md`). Quote what it prints; hold a prompt change to
   `docs/routines/README.md` "Prompt versions are trials".
5. **Verify playbook grounding.** Confirm that `ops/jobs/desk_brief.py`, `ops/jobs/desk_ideas.py`, and `ops/jobs/forecaster.py` cite `docs/product/analyst-playbook.md` and `lab/forecasts/PLAYBOOK.md` rules in their `SYSTEM` prompts and enforce number grounding across points, standouts, watch items, and idea theses.
6. **Propose or fix.** Tightening a deterministic guard in `ops/jobs/` or fixing a prompt instruction that caused repeated `rejected` rows goes in a small PR on a `<vendor>/<topic>` branch with a regression test in `ops/tests/test_desk_brief.py`.

Guardrails: `docs/reference/agent-guardrails.md`. Differs: `python -m ops.jobs.job_review` makes zero LLM calls.
