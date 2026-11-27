# 0019: Gate rules for the 2026-10-07 strategy program (#611)
Date: 2026-10-14 · Status: Accepted
## Context
The 2026-10-07 program (`docs/state/2026-10-07-program.md`) left eleven questions only the owner could answer
(#611): how a PASS whose holdout was seen through its parts is sized, which holdouts the next experiments use,
short limits, explore-tier scope, AI roles and sentiment tilts. The first holdout look of any consensus,
sentiment or discovery experiment waited on OD1. On 2026-10-14 the owner answered "yes to all recommendations".
## Decision
- OD1: a PASS whose holdout was already seen through its components (consensus, sentiment overlay, discovery
  survivor) is capped at 10% with the latched −25% kill until its forward record matches (the 2026-09-27 rule:
  ≥126 sessions on fill NAV, drawdown ≤ 1.5× holdout max DD, kill never hit, forward Sharpe > 0).
- OD2: etf-trend-ls-nonequity-shorts and consensus-etf-vote-forward use pinned forward holdouts (~250 sessions),
  not the 2018+ window seven experiments have seen.
- OD3: strategy-account short limits (net ≥ −25% of equity, short gross ≤ 50%, per-name short ≤ 10% of equity and
  ≤ 1% of 20-day ADV), observe-only first, enforced by a risk-reviewed PR before a second long/short sleeve trades.
- OD4: open; the owner confirms in the Alpaca UI that the explore account is margin with shorting on.
- OD5: directional perps stay out of the explore demo tier.
- OD6: short dividends and stressed borrow are recorded beside the model NAV for 4 weeks; then the owner decides
  whether the kill basis includes them (a risk-reviewed migration, thresholds unchanged).
- OD7: the analyst routine may run one extra role prompt (bull, bear or risk reviewer) per run on the same sealed
  packet, inside the #370 cap, no paid API, proposals only.
- OD8: an LLM hypothesis proposer for discovery-llm-c1, inside a session or routine with no API spend, scored
  forward against random grammar draws, after discovery-etf-c1.
- OD9: the staging Alpaca data keys become a `research.yml` secret for Benzinga tone; the AAII file is not bought.
- OD10: a sentiment overlay or Black-Litterman tilt is adopted only after a holdout PASS, a RISK verdict, a
  ≥20-session shadow record and the owner's explicit decision.
- OD11: if consensus-etf-vote fails dev, its frozen 3of4 rule may trade as an explore cohort-2 member at cohort
  2's date, labelled "exploration, not evidence".
None of these changes DEFAULT_PROMOTION, INCUBATION or the Sharpe allocation rule; caps and kills only lower
exposure.
## Expected outcome
No program experiment stalls on a missing answer; the next holdout looks of the consensus and trend-shorts
experiments are on unseen data; no seen-holdout PASS ever trades above 10% before its forward record matches.
## Review date
2026-12-14: which of these rules were exercised, and whether OD6's four weeks of borrow and dividend data
changed the kill basis.
## Outcome
Enforced in `lab/` and `live.py`. Component-seen PASSes (including `credit-spread-equity-filter` #1145) trade capped at 10% under OD1; pinned ~250-session forward holdouts guarded against lookahead contamination; OD6 borrow and short dividends are recorded beside the model NAV (`lab/accounting/short_costs.py`). OD3's short limits were not enforced before 2026-11-14 (this line said "active" until then): since the PR that closes #2675, `pretrade.short_limits` (`lab/trading/pretrade.py`) withholds, in `lab/trading/live.py` before the per-order ceiling, every Alpaca strategy-account order that opens or enlarges a short past them, with its reason (`short_limit`). Gate integrity strictly maintained.
