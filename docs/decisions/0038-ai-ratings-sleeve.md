# 0038: The desk's own ratings trade a capped paper sleeve
Date: 2026-11-14 · Status: Parked (2026-11-22, owner, `LEDGER.md` simplification 6 line: `AI_RATINGS_TRADE` 0, the
ratings still made and scored, review 2027-01-15); was Accepted (owner, 2026-11-13 in #2478: "Day one, small cap";
2026-11-14: "continue as per your recommendation") · Amends ADR 0035 (the rule that any other AI sleeve needs a gate experiment and the owner's go)

## Context
- The owner, 2026-11-13 (#2478, as recorded in `.claude/plans/2026-11-13-ai-analyst-ratings.md`; the full message is
  not in git): "we will be the bank of quant desk recommendations ... our decision making will be independent of
  theirs". Asked whether the ratings should trade from day one or wait for a forward record, he answered: "Day one,
  small cap".
- The owner, 2026-11-14, on the recommendation to write this ADR from his #2478 words: "continue as per your
  recommendation".
- The desk now rates every large US stock Overweight / Neutral / Underweight (#2478, PRs 1-4, last #2616): the local
  model on the owner's PC writes the ratings, `POST /api/ingest/ratings` stores them in the desk database
  (`lab.ratings.store`), and `GET /api/ratings` serves them with a forward record against the banks'
  (`lab.ratings.scorecard`).
- An LLM rating cannot be backtested, because the model has seen the prices (ADR 0035 Context). As with AI ideas, the
  only evidence is a forward record, and this sleeve is a labelled forward experiment, never research-gate evidence.
- AGENTS.md "AI ideas": any other AI sleeve needs a gate experiment and the owner's go. There is no gate experiment
  for a model's view, so this ADR records the owner's go and fixes the one look that decides whether it continues.

## Decision
1. **The sleeve.** `ai-ratings` (`lab/trading/live.py` `RATINGS_SLEEVE`) on the Alpaca strategy paper account, long
   only, with `AI_RATINGS_TRADE=1` (production sets it in `terraform/production.tfvars`; unset or any other value:
   no target, so the next open session sells what it held).
2. **What it holds.** The top 20 Overweights by conviction among the stocks in the committed universe
   (`lab/ratings/universe.csv`), from the ratings stored in the desk database, never from a model call in the
   trader. Each name at equal risk (inverse 60-day volatility of completed closes) and at most 10% of the sleeve; a
   name is never sized over the per-order ceiling. Crypto ratings and Underweights are scored only: the crypto
   sleeves are paused (ADR 0025), and shorting waits for ADR 0019's limits on a second long/short sleeve.
3. **Size.** 10% of account equity, funded from free cash above the 5% `TREASURY_BUFFER`; with the cash unread
   nothing new is funded.
4. **When it trades.** Rebalanced at the first open session of each week, with a ±25% drift band (inside the per-name
   cap). Every open session a held name is sold when its rating is cut to Neutral or Underweight, when it has no
   rating, or when it leaves the universe. A rating older than 14 days opens or adds nothing.
5. **Stops and kill.** A −20% per-name stop from the sleeve's own average entry fill, checked every reconcile pass; a
   stopped name re-enters only on a rating made after the stop. A latched −15% kill on the sleeve's fill NAV
   (`live.SLEEVE_KILLS['ai-ratings']`) that only the owner clears.
6. **Guards.** Its orders are the session's and reconciler's: the daily-loss rule (reductions only past
   `DAILY_LOSS_LIMIT_PCT`), the ADR 0019 short limits, the restore fence, the staging guard (`STAGING=1` books
   nothing) and `_ceiling_check` last. `LAB_LIVE_EXECUTE` is unchanged and stays the owner's.
7. **Label.** Every rating and the sleeve are shown as "model view, not advice; paper only".

The numbers in 2-5 are the plan's; the risk officer confirms them in the verdict on the sleeve PR, and may only
tighten them.

## Expected outcome (how we will know)
- From the first open session after `AI_RATINGS_TRADE=1` is live: about 20 long positions, rebalanced weekly, at no
  more than 10% of equity, and no order the desk's own guards should have caught refused by Alpaca.
- One look, on the later of 2027-06-01 and 126 sessions of the sleeve's fill NAV: it keeps trading if its fill-NAV
  return net of costs is above SPY's over the same sessions and the record's Overweight-minus-Underweight spread
  (`/api/ratings` `record`) is above zero; otherwise `AI_RATINGS_TRADE` is turned off. The −15% kill ends it earlier.

## Review date
2027-06-01, or 126 sessions after the sleeve's first fill if that is later.

## Outcome (filled at review)
