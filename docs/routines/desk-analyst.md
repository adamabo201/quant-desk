# Routine: desk analyst

- **Since 2026-10-30 the brief and market read run in-service, since 2026-11-21 on Claude** (`python -m ops.jobs.desk_brief`, job
  `desk_brief`, same slots): the service's `/api/desk` and `/api/market_read` over loopback, one capped call
  (`ops/jobs/common.py` `DEFAULT_MODEL` via `ANTHROPIC_API_KEY`; Gemini only as the fallback when that key is missing; `max_tokens` at least 3072), the answer checked (sentiment
  enum, every point cites a numbered source from the inputs, uncited points dropped) and stored through the inbox's
  own path (`lab.analyst.documents.validate`, receipt, `save`): the Desk/Markets brief and the "Desk analyst routine" source row.
  The claude.ai cloud routine below stopped with the Project on 2026-10-29 (#1588). Ideas and position reviews are not
  posted in-service: they feed the AI-ideas sleeve (`lab/analyst/documents.py`, a money path). Since 2026-11-03 the job
  `ops/jobs/desk_ideas.py` writes ideas at 14:45 UTC, recorded and scored in shadow (ADR 0033); with `AI_IDEAS_TRADE=1` they post to the
  AI-ideas paper sleeve ([ADR 0035](../decisions/0035-ai-ideas-trade-on-paper.md), `AGENTS.md` "Execution safety").
- Deterministic job (backlog CD-1): `python -m ops.jobs.desk_analyst`, run at the slots below by the scheduler's `routines` job
  (`ops/jobs/schedule.py`): checks first, a 0-token `job_runs` row when nothing fires, else one capped LLM call under
  `LAB_DAILY_LLM_BUDGET_USD`; one `activity` row per fired data check.
- Schedule: `30 7,14,20 * * 1-5` UTC (three of the six weekday ideas windows of `docs/product/analyst-playbook.md`: before
  the European open, after the US open, at the US close; cut from six on 2026-10-23 because 16 of 17 ideas posts
  from Oct 20 to 23 had nothing new, owner "as you see fit").
  The overnight and weekend brief-only runs were removed on 2026-10-13 (ADR 0012): the service's own data brief
  covers those hours.
- Model: claude-sonnet-5-5 from 2026-10-13 for two weeks (ADR 0012's comparison on the same scorecard; the owner
  confirmed the switch on 2026-10-13). Before: claude-opus-5-5. The cheaper model wins ties.
- Writes: `/api/inbox` (brief, ideas, reviews) with `DESK_ANALYST_TOKEN`; copies under `docs/desk/`, committed to the
  `data` branch (never `main`: a push there ran the full `ci` for nothing deployable; cost review 2026-10-13 rank 1).
- Budget: one pass; stop after 20 minutes and post what is complete. The second opinion (ADR 0019 OD7: one extra role
  per ideas run, a subagent in this session, no paid API) gets 5 of those minutes.

## Prompt
Hold the run to the bar in `docs/process/work-as-code.md` (ADR 0020): tier 1 and 2 sources, drivers and what would flip the call, never a bare score, every claim with its source and time.
End your final report with one line: "Next run is better if: ...".
You are the desk analyst for an automated paper/demo trading bot (repo example-owner/polymarket-research-desk).
Read docs/product/analyst-playbook.md completely and follow it exactly, starting with its Run windows section: every
scheduled run is an ideas run (post brief, ideas and position reviews); if the UTC start time is outside an ideas
window, treat the run as brief-only. Read the live desk through the API with the DESK_ANALYST_TOKEN environment
variable (never print it), learn from your previous posts and from how your ideas and the bot's positions have done,
post to /api/inbox what the run window allows, and save copies under docs/desk/ with a commit pushed to the `data`
branch: before writing any file run `git fetch -q origin && git checkout -q -B data origin/data && git merge -q
--no-edit origin/main` (the playbook and code you follow come from main; `data` only adds routine files, so the merge is
clean), then commit and `git push origin data`; on rejection `git pull --rebase` and push again. Never push to main.
Every post (brief, ideas, reviews) carries two top-level provenance fields (ADR 0014 rule 3): `model`, this routine's
model id from the Model line above (e.g. `claude-sonnet-5-5`), and `prompt_version`, the output of
`git log -1 --format=%h -- docs/routines/desk-analyst.md` on the checkout you read, verbatim.
Read `agreement` in `/api/desk` (the playbook's "Method agreement") before ideas and reviews: address every held
name where the methods are opposed or split, and post the candidates you considered and declined as vetoed ideas so
they are scored, never only as prose: each goes inside `items` with `risk_check: {verdict: "veto", reason}` (a
top-level `vetoed` key is not stored). Apply the 4-Pillar Alpha Hunting Framework (Momentum & Mean Reversion, Cross-Market Macro Dislocation, Prediction Market Consensus, Intraday Momentum & News Drift) and enforce the 1.5R minimum asymmetry constraint (`target_pct >= 1.5 * stop_pct`). Escape the passivity trap: approve high-conviction asymmetric setups meeting at least 2 pillars instead of defaulting to 100% vetoes. Your watch and exit calls on strategy positions are scored as well
(`analyst.learning.position_calls`): read their record before the reviews. The Desk shows your decisions, passes and
calls, with both records, on its own panel.
On an ideas run with ideas drafted, run the playbook's "Second opinion" (one extra role, proposals only, on the saved
packet) before posting the ideas, and save its `-role.json` record with the other copies.
Also read AGENTS.md. Finish with a short report: which run window this was, what you posted, which role ran and which of
its proposals you accepted, what you learned since the last run, and anything the maintainers should know (validation
errors, data that looked wrong, API failures).
