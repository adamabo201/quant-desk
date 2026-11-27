# The AI's forecasts and calls vs outcomes: measurement pre-registration v1

Status: **pre-registered 2026-11-11; collection, code and analysis NOT RUN.** Source basis `develop` 35f955aa,
`lab.data.loaders.DATA_VERSION` 2. Measurement only: no trial, no verdict, no order, no size. Plan:
`.claude/plans/2026-11-11-own-data-studies.md` (study 2). The author did not read the production scorecards
(`analyst_scorecard`, `review_calls`, `forecast_review`) before fixing the bars; each bar is the conventional one for its
question (skill over the market price > 0, a clustered t of 2) and the n floors are each module's own (`MIN_N`) or round
conventional minimums, not from the record so far.

**Question.** Do the desk's AI outputs beat the obvious baseline on outcomes: the market price for Kalshi forecasts,
holding for position warnings, T-bills for booked ideas? Framing: LLM forecasting against human and market baselines
(Halawi, Zhang, Yueh-Han & Steinhardt 2024, "Approaching Human-Level Forecasting with Language Models", arXiv
2402.18563; Schoenegger, Tuminauskaite, Park & Tetlock 2024, "Wisdom of the Silicon Crowd", Science Advances). Not the
`job-review` skill, which audits operational output quality; this scores outcomes only.

## Arms (each with its own n floor; Holm across the three, familywise 5%, one-sided)
**(a) AI Kalshi forecasts.** Population: forecasts in `lab/forecasts/forecasts.json` settled by
`python -m lab.predmarkets.forecast_review --settle` whose market resolved in the window. Metric: the paired Brier difference
`brier_market − brier_ai` per forecast as that module records it at the source commit (`market_at_forecast` as the
market's probability), clustered by Kalshi event. Skill: mean > 0, t ≥ 2, Holm-adjusted p < 0.05, n ≥ 50 resolved
forecasts. The desk holds few forecasts; this arm is expected to end **insufficient**, and that is a result.

**(b) Analyst position calls on rule-sleeve holdings.** Population: `lab.analyst.review_calls` calls posted in the window whose
`HORIZON` (5 sessions) ends by the look. Metric: held-side gross return over the horizon, flagged (`watch`, `exit`) minus
`keep`, inference as `lab.analyst.vetoes.clustered` (date-clustered, overlap-aware). Skill: difference < 0 with t ≤ −2,
Holm-adjusted p < 0.05, n ≥ 40 flags.

**(c) Booked AI ideas.** Population: AI-ideas sleeve ideas closed on fills in the window (`lab.analyst.scorecard`'s
population, net of its stressed costs). Metric: net return minus 3-month T-bills over the same calendar days
(`excess_tbill`, FRED DTB3 via `lab.research.drift.accrual`), ideas clustered by entry date. Skill: mean > 0 with t ≥ 2,
Holm-adjusted p < 0.05, n ≥ 20 closed ideas (`MIN_N`).

Each arm ends **skill**, **no skill** or **insufficient**; Holm runs over the arms that are not insufficient.
The floors of arms a and b are round conventional minimums, not powered from the record: counting it would show the
author the seen values. An arm under its floor ends insufficient; the window is never extended to reach it.

## Window
Forecasts resolved, calls posted and ideas closed 2026-11-16 through 2027-02-12; one look on or after 2027-02-16 (arm b
reads bars to 5 sessions after the window). Interim reads give counts only. Everything before 2026-11-16 is development
and is never used to move a bar. If this file merges after 2026-11-15, the window starts the day after the merge and keeps 13 weeks,
and the look moves with it: on or after the window's last day plus 4 days.

## What each outcome changes
A skill result is input to ADR 0029 (calls earn size from their record); any size change is a separate risk-reviewed
PR, and the owner's yes for anything beyond the AI-ideas sleeve (AGENTS.md). No skill or insufficient: nothing changes.

## Data and feasibility (from the route code at 35f955aa, no live values read)
| arm | field | route | served |
|---|---|---|---|
| a | `probability`, `market_at_forecast`, `outcome`, `brier_ai`, `brier_market`, `status`, `market` | `/api/forecasts` | yes |
| b | per-call verdict, held side, horizon return, post time | `review_calls.json` in the state dir | **no**: read by the analyst prompt only |
| c | closed ideas with net return and days held | `/api/desk` (full view) `accounts.ai_ideas.closed` | last 20 only; the core view drops them |

**Arm b blocked: the per-call rows of `review_calls.json`; arm c blocked when more than 20 ideas close in the window.**
Both wait on a served read (#2260); without it the arm is "blocked", and no estimate stands in. Pulls as in
`live_costs_preregistration.md`: `DESK_ANALYST_TOKEN` on the owner's PC, git-ignored `data/own/<date>/`, sha256 per file.

## Cannot conclude
Whether a model would do better with other prompts, sources or models; anything about real money; anything from a
handful of forecasts. Arm b is gross of costs and hypothetical: the bot never follows a call on a rule holding.
