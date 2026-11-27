# Routines as code
> Purpose: which scheduled AI runs the desk has, where each runs, on what model, and what it may write.

Each routine is one file here: schedule, model, what the run may write, and the prompt or the job's rules. A change to
a routine's behaviour, schedule or model is a PR to this folder and to the code that runs it (ADR 0012); the
`skill-audit` drift step compares each file with what runs.

Two places run them, and no routine runs in a cloud scheduler any more:
- **In the service**: `ops/jobs/schedule.py` holds the UTC weekday slots and the scheduler's `routines` job runs each
  slot once (`terminal/scheduler.py`). Each job is deterministic checks first, then at most one capped model call
  under `ops/jobs/common.py`'s guard rails (`LAB_DAILY_LLM_BUDGET_USD`), and every run is a `job_runs` row in the desk
  database. The provider is `LAB_LLM_PROVIDER` (default `anthropic`: the Claude API, owner 2026-11-21, #3157) and
  the model `common.DEFAULT_MODEL` unless `LAB_LLM_MODEL` or a job's `LAB_LLM_MODEL_<JOB>` overrides it; with no
  Anthropic key but a `GEMINI_API_KEY` a run falls back to `common.GEMINI_MODEL`. `LAB_ROUTINE_JOBS=0` turns them
  off; `LAB_ROUTINE_APPLY=0` keeps them as dry runs.
- **On the owner's PC**: `ops/pc/pc_loop.ps1` registers the Windows tasks that run `ops/pc/pc_loop.sh` in WSL with
  `claude -p` and a tool allowlist that can open PRs and nothing else (local PC,
  ADR 0034, 0036).

| Routine | File | Runs | Writes |
|---|---|---|---|
| Desk brief and analyst | [desk-analyst.md](desk-analyst.md) | service: `ops/jobs/desk_brief.py` and `ops/jobs/desk_analyst.py`, slots `desk_brief`, `desk_analyst` | the brief and market read through the inbox; `anomalies` rows |
| AI ideas | [desk-analyst.md](desk-analyst.md) | service: `ops/jobs/desk_ideas.py`, slot `desk_ideas` (ADR 0033, 0035) | the scored shadow record; with `AI_IDEAS_TRADE=1` the AI-ideas paper sleeve's ideas |
| Forecaster | [forecaster.md](forecaster.md) | service: `ops/jobs/forecaster.py`, slots on US daylight time (`schedule.slots`) | forecasts through `forecast_feed.post` into the desk database (ADR 0028) |
| Coordination | [coordination.md](coordination.md) | service: `ops/jobs/coordination.py`, slot `coordination` | money-path and back-merge `anomalies` rows and the body of #1220, the Live Control Tower, rewritten in place; no comment, nothing in the repo |
| Research | [research.md](research.md) | PC: `ops/pc/pc_loop.sh research`, weekly (Wednesdays, `pc_loop.ps1`), only when `QUEUE.md` has a ready row or an idea-loop PR is open | one PR to `develop` on `research/loop-<date>`: experiment tomls, results, `lab/experiments/QUEUE.md` lines |
| Idea loop | none (no prompt: `lab/research/local_ideas.py`) | PC: `ops/pc/pc_loop.sh ideas`, weekly (Tuesdays), paused since 2026-11-24 (owner; `docs/operations/local-pc.md`), at most 5 ideas (`--ideas 5`), local model only | pre-registered tomls and develop runs through `ops/pc/research_local.sh ideas` |
| Ratings (#2478) | none (no prompt: `ops/pc/ratings_local.py`) | PC: `ops/pc/pc_loop.sh ratings`, nightly, Ollama `LAB_OLLAMA_MODEL` | `POST /api/ingest/ratings` into the desk database; nothing in the repo |
| Ratings fallback | none (`ops/jobs/ratings_fallback.py`) | service: slot `ratings_fallback`. With `RATINGS_BATCH=1` (production, #3163) the desk's daily rater: each slot collects the open Message Batch, then submits the never-rated and stalest names not rated in `RATINGS_BATCH_STALE_HOURS`, booked at worst case under `RATINGS_FALLBACK_USD` ($3/day in production); otherwise one stale name a slot, idle while the PC keeps every rating under 10 days old | checked ratings into the desk database; one `job_runs` row per batch with its measured cost |

The deploy review is not a routine: it runs on demand under
the deploy-review playbook. The weekly improve step was cut on 2026-11-22
(ledger, #3200): the `skill-audit` and `cost-review` skills run monthly by hand.

## Rules every routine follows
`AGENTS.md`; the playbook its file names; commit only the files its row lists, to the branch its row names; never edit
code, tests, results or forecasts outside that list; never place orders; never print secrets; finish with a short
report. A routine reads the live desk through the API, never by computing from the UI, and reads whole-body routes with
`?fields=`; `GET /api/openapi.json` lists every route, parameter and credential (`terminal/openapi.py`).

## Prompt versions are trials
A routine's version is its (`model`, `prompt_version`) stamp; each one is a trial (#2801). Before a PR changes a
routine's prompt, system text, model or playbook rules, its body states the current version's scored count and the
sample it waits for: the forecaster 50 settled forecasts or the next look of
[the E8 pre-registration](../../lab/research/studies/ai_calibration_preregistration.md), whichever comes first; AI ideas
20 scored ideas (`python -m ops.jobs.ideas_review`). No change mid-sample, except a bug, guard or API-field fix, which
the PR names as one; it still opens a new version. Versions are compared only once both are past their sample.

The `data` branch: `lab/predmarkets/forecast_feed.py` (`BRANCH`) still polls it for a forecast copy, but the
in-service jobs post through the inbox into the desk database instead (ADR 0028); the forecaster's file keeps a commit
there only as the fallback when the API cannot be reached.
