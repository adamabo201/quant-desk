# 0029: AI calls earn size from their forward record; volume first
Date: 2026-10-25 · Status: Accepted
## Context
The owner asked the desk to trade more on AI calls, Kalshi included (2026-10-25). AI calls already trade under ADR 0008:
the desk analyst's ideas in the labelled 5% `ai-ideas` paper sleeve, and the forecaster's and analyst's Kalshi
probabilities on the demo account, shadowed on the production book (`lab/paper_book.py`). The live desk on
2026-10-25 05:45 UTC:
- AI ideas: 14 ideas since 2026-09-28, 9 vetoed by the analyst itself, 3 closed (+$39.58 net of stressed costs), 1
  open. The budget ($4,942) is not what limits it: one open idea uses under 40% of it.
- Kalshi: 4 active forecasts, each within 0-3c of the Kalshi mid (the playbook anchors to the market); 6 resolved
  shadow bets over 2 events (-12.6c per contract); 14 demo orders sent, 2 filled. The analyst had posted no Kalshi
  forecast at all (`ai_forecast_analyst` n = 0).
- The forecaster's Brier against the market read n = 0: the settled forecasts were scored from their very last mark,
  taken after Kalshi closed the market a minute before the print, when the book shows 0/1 and has no mid. Fixed in
  the same PR (`lab/scanners.py` `_scoring_mark`: the last two-sided mark, with a backfill of the unscored rows).

How much record decides it: a 5-session single-name idea has a net return sd of about 5%, so +1% per idea at t = 2
needs (2 x 5 / 1)^2 = 100 ideas. On Kalshi the paired Brier gain per event of a forecast that sits d away from a
correct market is about d^2 with an sd of about d, so t = 2 needs about 4 / d^2 events: 1,600 at 5c of disagreement,
400 at 10c. A forecast at the market carries no information about skill. At today's pace (about 3 booked ideas and
2 settled Kalshi events a month) neither record decides before 2028, so more size now would be a bet on a skill
nobody has measured, and pushing the AI to disagree more without edge pays fees for nothing.
## Decision
1. Volume first, at the same risk per call. The forecaster keeps up to about 20 active forecasts (was about 12),
   settling in 1-10 weeks (was 2-10), spread over distinct Kalshi events (`lab/forecasts/PLAYBOOK.md`,
   `docs/routines/forecaster.md`). The analyst posts a Kalshi forecast wherever it has dated evidence newer than the
   market's last move, even at the market (`docs/ANALYST_PLAYBOOK.md`). Sizing, caps and kills are unchanged.
2. Size up, pre-registered here, applied by a PR with a risk verdict:
   - `ai-ideas` 5% -> 10% of equity at the first review with >= 100 closed ideas over >= 40 NYSE sessions whose mean
     net return above the T-bill over each holding period is >= +0.5% per idea, session-clustered t >= 2, and whose
     paired mean against the chase-the-tape baseline is > 0 with t >= 1.
   - Kalshi AI forecasts (curated and analyst, pooled and per author) become a candidate for the real-money list of
     `docs/LIVE_ROADMAP.md` at >= 100 settled events where the forecast stood >= 3c from the market, with the paired
     Brier against the time-matched market better at event-clustered t >= 2 and the production-book shadow P&L per
     contract after taker fees > 0. Demo size is never the reward: demo fills measure the demo book.
3. Drop: `ai-ideas` keeps its -15% latched kill and stops opening ideas at >= 40 closed ideas with t <= -2. A
   Kalshi author whose paired Brier is worse than the market at t <= -2 over >= 40 events forecasts only at the
   market (its band holds the mid, so it trades nothing) until a new prompt version starts a new record.
4. Vetoes do not stop trading (the owner, 2026-10-25: "make sure we are not vetoing everything to the point we are not
   trading"). An Alpaca idea the analyst's own risk check vetoes still trades in the `ai-ideas` sleeve at a quarter
   of its weight and of the per-idea cap (`lab/live.py` `AI_VETO_SIZE`), inside the same 5% budget, stops and kill,
   marked `vetoed`. The book view splits the record (`alpha_approved`, `alpha_vetoed`), so fills show whether the
   veto earns its keep; the snapshot veto record (`lab/vetoes.py`) is kept beside it. Rule skips (no price, size
   zero, short refused, killed) still book nothing.
5. Nothing here bypasses the research gate, touches real money or trades Polymarket (data only, ADR 0026).
## Expected outcome
The forecaster's record against the market is visible on the desk from the next settlement cycle, and the AI
records grow at about 10 settled Kalshi events and 5 ideas a month or more. By the review date the desk can say
whether either record is heading toward its bar, instead of sizing on opinion.
## Review date
2027-01-31: events and ideas per month, paired Brier t per author, ai-ideas excess t; keep, change or stop the rule.
## Outcome
—
