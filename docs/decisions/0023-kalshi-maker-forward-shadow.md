# 0023: A forward shadow of the Kalshi maker side in Mentions, Economics and Financials
Date: 2026-10-23 · Status: Accepted
## Context
Three pre-registered prediction-market ideas failed on 2026-10-23 (#1176, QUEUE rows 19-21): the maker side against
longshot takers (holdout −0.01¢/contract, t −0.01), the evening settlement lag on weather markets (FAIL on dev), and
the maker fade of Kalshi fills away from Polymarket (holdout +0.46¢, t 0.19). One diagnostic of the maker holdout,
not pre-registered, showed makers who sold to takers paying 20¢ or less earning about +2¢ per contract after the
stressed fee and haircut in Mentions (t 4.3), Economics (t 2.5) and Financials (t 2.2), while sports and crypto,
most of the volume, lost. A pattern found in a holdout is not evidence; only data nobody has seen can test it. The owner
said yes to a forward-only shadow on 2026-10-23.
## Decision
- Pre-register `kalshi-maker-categories-forward`: one rule, one trial, forward window 2026-10-24..2027-01-22 by
  fill time, one look on or after 2027-02-01 (`python -m lab.studies.kalshi_maker_forward --look`). Every fill in
  the three categories, not a sample. Costs and bar as kalshi-maker-longshot, including the cash bar.
- The shadow is scored on Kalshi's public production tape. It places no order, demo or real, and needs no key.
  Kalshi demo's order book is synthetic and has no real taker flow, so demo fills would not measure this effect.
- Until the look, status reports carry counts only (fills, events, markets), never P&L, so nobody peeks.
- ADR 0006 still holds: this is scoring, not a scanner. No scheduler job, no UI, no change to `paper_book`.
- If it passes, the next step is a separate proposal, with a risk review, for small Kalshi demo maker orders in
  these categories to measure queue position and fill rates. Real money stays out (ADR 0001) and would need the
  owner's own decision, venue eligibility in writing (docs/LIVE_ROADMAP.md section 6) and the real-money preconditions.
## Expected outcome (how we will know)
At the look, at least 50 independent events in the rule. Either the bar is met (net > 0, clustered t ≥ 2, RoC ≥
T-bill + 2%/yr) and a demo-order proposal follows, or it fails and Kalshi research stops until a new idea earns a
pre-registration. Cost: one study run at the look and a few status runs. The look reads every fill of 13 weeks (several hours of
throttled Kalshi requests, past the research runner's 45-minute limit), so it runs in a session; the cache resumes.
## Review date
2027-02-01, at the look.
## Outcome
—
