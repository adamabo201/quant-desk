# 0035: The model's own ideas trade the AI-ideas paper sleeve
Date: 2026-11-09 · Status: Accepted (owner: "i want us to actually have some agentic trading, something that is not hard
coded, can we get something working?", 2026-11-09) · Amends ADR 0033

## Context
- ADR 0033 restarted AI ideas in shadow: `ops/jobs/desk_ideas.py` makes one capped model call a weekday at 14:45 UTC,
  cleans each idea with the analyst's rules (a cited source, number grounding, bear case, risk check, reward ≥ 1.5×
  risk) and scores it in `lab/shadow_ideas.py`. "Reaching the sleeve is the owner's decision."
- The only "agentic" trader that ever booked ideas, `lab/agentic_trader.py`, wrote three hard-coded ideas labelled as a
  model's; it was removed (#1926, #1927). The AI-ideas sleeve has had no idea since 2026-10-29.
- The sleeve itself (`lab.live.refresh_ai_sleeve`) is complete and unchanged here: 5% of equity (2026-09-25), at most 40%
  of that per idea, a vetoed idea at 25% size (ADR 0029), stops and targets checked every reconcile, a five-day
  horizon, the pre-trade price and Rule 201 checks, entries and exits priced from the account's own fills, stressed
  costs, and a latched −15% kill only the owner clears.
- A backtest of LLM decisions before the model's training cutoff is contaminated (docs/ENDGAME.md): only a forward
  record counts. So this sleeve is a forward experiment, labelled unproven, never research-gate evidence.

## Decision
1. With `AI_IDEAS_TRADE=1` the job also posts its cleaned ideas through `lab.analyst.validate` and `save('ideas')`, the
   file the sleeve books from. Ids are `ai-<symbol>-<side>`, so a repeated view extends the open idea instead of
   stacking. Unset or any other value: shadow only, as in ADR 0033. Production sets it in `terraform/production.tfvars`.
2. The model is shown its own scored shadow record in the prompt (counts, mean return and excess over SPY, the newest
   ten ideas with how they ended), so each day's ideas are made knowing what lost.
3. Nothing in the job sizes or sends an order; every size, cap, stop and kill stays in `lab/live.py`.
   `ops/jobs/desk_ideas.py` joins MONEY_PATHS, since it now decides what the sleeve may book.
4. The shadow record continues beside the sleeve: the same ideas scored at the next close, and on the account's fills.

## Expected outcome (how we will know)
- From the first weekday after the release: an ideas post each weekday the model finds one, booked by the sleeve, at
  under $0.05 a day of model cost (inside `LAB_DAILY_LLM_BUDGET_USD`).
- One look, on the later of 2027-03-01 and 40 closed fill-priced ideas: mean net excess over SPY per idea above zero with
  t ≥ 2 keeps the sleeve; otherwise `AI_IDEAS_TRADE` is turned off. The −15% kill ends it earlier if hit.

## Review date
2027-03-01.
