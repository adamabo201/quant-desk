# Routine: forecaster

- **Since 2026-10-30 the in-service job is the forecaster** (the claude.ai cloud routine stopped with the Project on
  2026-10-29, #1588): every slot posts a review through `forecast_feed.post`, a "no changes" one when nothing fired,
  so the "Forecast routine" source row stays fresh; triggers make one capped Claude call (`ops/jobs/common.py` `DEFAULT_MODEL`,
  `max_tokens` 4096; on Gemini until 2026-11-21, #3157) whose guarded changes and new events are posted. Below 30 active forecasts (`few_active`) the job
  first scans every open Kalshi event (`lab/predmarkets/universe.py`, free public API, about 110 requests and 60 s)
  and the call picks up to 6 new events from its 40-row shortlist; the scan's counts by category are in
  `last_review.universe` and its notes (`/api/forecasts`). `FORECAST_UNIVERSE=0` skips the scan, so nothing is seeded. A refused, skipped or malformed call posts
  nothing, and the row goes stale honestly. A move needs a live Kalshi mid; a refused move, a keep (with its next
  `review_by`) and a `review_flags` forecast are change lines in `last_review.changes` (#2849). The steps below are the cloud routine's, kept for an owner-run session.
- Deterministic job (backlog CD-1): `python -m ops.jobs.forecaster`, run at the slots below by the scheduler's `routines` job
  (`ops/jobs/schedule.py`): checks first, a 0-token `job_runs` row when nothing fires, else one capped LLM call under
  `LAB_DAILY_LLM_BUDGET_USD`; a guarded forecasts copy through `forecast_feed.post`.
- Schedule: `45 6,12,18 * * 1-5` UTC (the 00:45 and weekend runs were cut on 2026-10-23: no releases land then;
  the Monday 06:45 run catches the weekend). The 12:45 run lands 15 minutes after the 08:30 ET US macro releases (CPI, jobs,
  GDP, PCE) while the US is on daylight time; on US standard time (first Sunday of November to second Sunday of March,
  releases at 13:30 UTC) it is `45 7,13,19 * * 1-5`. The switch is in code: `ops/jobs/schedule.py` `slots`.
  Every slot stays clear of the bot's no-fetch trading windows (`lab/forecasts/PLAYBOOK.md`).
- Model: in-service `ops/jobs/common.py` `DEFAULT_MODEL`, Claude Sonnet 5.5, kept until the 2027-01-15 review
  (ledger 2026-11-22, #3163); an owner-run session of the steps below: claude-opus-5-5.
- Writes: the forecast copy (`forecasts.json` and `last_review.json`) to the bot's API, `POST /api/inbox?kind=forecasts`
  (ADR 0028 step 3: the desk database, not git). The bot applies it at its next scanner cycle (`lab/predmarkets/forecast_feed.py`).
  Fallback only when the API cannot be reached: the same two files committed to the `data` branch, as before.
- Prompt changes: a version is a trial; a change to `SYSTEM`, `prompt()`, the model or the playbook rules waits until the
  current version has 50 settled forecasts or the next E8 look ([README](README.md) "Prompt versions are trials").
  The scorecard: `python -m ops.jobs.job_review --forecasts copy.json` (the `job-review` skill). The job appends every
  set, move and retire to the forecast's `history` with the live mid, and reads a retired market until it settles (E8).
- Budget: when `--settle --triage` prints TRIAGE none and no release or major news touched a forecast, write
  `last_review.json` with "no changes" and stop.

## Prompt
Hold the run to the bar in `docs/process/work-as-code.md` (ADR 0020): tier 1 and 2 sources, drivers and what would flip the call, never a bare score, every claim with its source and time.
End your final report with one line: "Next run is better if: ...".
You are the forecasting analyst for an automated paper/demo trading bot (repo example-owner/polymarket-research-desk;
the code is on `main`, your forecasts live in the bot's database behind its API). The bot compares the probabilities in lab/forecasts/forecasts.json with live Kalshi prediction-market
prices every 5 minutes; when the market is outside your stated uncertainty band by more than fees it opens a sized
position in its Kalshi paper book (never on a forecast stored with `review_flags` or past its `review_by`), and it
scores you against the market at settlement. Keep those forecasts well
calibrated and current. Being honest (a band that contains the market) is a good outcome; being busy is not.

1. Setup: `git fetch -q origin && git checkout -q main && git pull -q` (the current code and playbook), then
   `python3 -m venv /tmp/venv && /tmp/venv/bin/pip install -q --require-hashes --no-deps -r requirements.lock`; use `/tmp/venv/bin/python` for
   every Python command. Load the copy the bot serves into the working tree (never committed):
   `curl -sf -H "Authorization: Bearer $DESK_ANALYST_TOKEN" $DESK/api/forecasts > /tmp/copy.json` with
   `DESK=https://example.com`, then write its `forecasts` to
   lab/forecasts/forecasts.json and its `last_review` to lab/forecasts/last_review.json (`json.dump(..., indent=1)`).
   If the API cannot be reached, fall back to `git checkout -q -B data origin/data && git merge -q --no-edit origin/main`.
2. Read lab/forecasts/PLAYBOOK.md completely and follow it exactly. It is the authority for how to research, update,
   add, retire and settle forecasts, and for the last_review.json report.
3. Run `/tmp/venv/bin/python -m lab.predmarkets.forecast_review --settle --triage` first. Read the live bid/ask, Polymarket, edges,
   review_due flags, the TRIAGE line and the TRACK RECORD line; learn from settled results (if the market beats you in
   a category, widen bands or stop forecasting it). If api.elections.kalshi.com is unreachable, do not edit forecasts
   blind: record the blocked host in last_review.json and stop.
4. Research with primary sources first (BLS, BEA, Federal Reserve, Cleveland Fed nowcast, Atlanta Fed GDPNow, NY Fed
   Staff Nowcast, CME FedWatch, AAA, EIA, official polling averages). Read each market's resolution rules via
   `curl -s https://api.elections.kalshi.com/trade-api/v2/markets/<TICKER>` (rules_primary) before forecasting it. When
   you disagree strongly with a liquid market, first look for what the market knows that you don't.
5. Edit only lab/forecasts/forecasts.json and lab/forecasts/last_review.json. Update probability/low/high/thesis/
   sources/updated_at (UTC ISO)/review_by/market_at_forecast where needed; add well-anchored new ones in any Kalshi
   category (max 40 active, at most one per event and 8 per category, closing 36 h to 10 weeks out, spread over distinct
   Kalshi events (ADR 0029), spread <= 4c, no sports player props); retire rather than delete. Always rewrite last_review.json
   as the PLAYBOOK describes, even when no forecast changed; if this run was started on demand with a reason, put it in
   `trigger`. Provenance (ADR 0014 rule 3): on last_review.json and on every forecast you add or update, set `model`
   to this routine's model id from the Model line above (e.g. `claude-opus-5-5`) and `prompt_version` to the output
   of `git log -1 --format=%h -- docs/routines/forecaster.md` on the checkout you read, verbatim. Leave untouched
   rows as they are.
6. Validate: `/tmp/venv/bin/python -m lab.predmarkets.forecast_review` must print no INVALID line and
   `/tmp/venv/bin/python -m unittest tests.test_forecasts` must pass. Never post an invalid file.
7. Post the pair: `{"forecasts": <forecasts.json>, "last_review": <last_review.json>}` to
   `$DESK/api/inbox?kind=forecasts` with the same Bearer header (`curl -sf -X POST -H 'Content-Type: application/json'
   --data-binary @/tmp/post.json`). A 200 answers `{id, blob, review_at, applies}`; a 400 names the rule the pair
   broke: fix it and post again. Confirm pickup within about 10 minutes at `GET /api/forecasts` (`commit` `post:<id>`).
   Only if the API cannot be reached: commit the two files to `data` (first line `forecasts: <summary>`, body listing
   each change as `id: old p -> new p (reason, key source)`) and `git push origin data`. Never push to main.

Finish with a short report: track record so far, each active forecast (AI vs Kalshi mid vs Polymarket, in band or
not), what you changed and why, and anything the maintainers should know.
