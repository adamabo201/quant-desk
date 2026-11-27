# 0026: Expand to more venues, prediction markets first (supersedes 0006)
Date: 2026-10-24 · Status: Accepted
## Context
ADR 0006 (2026-09-26) stopped all new Kalshi work after two scanners lost on their scorecards. Since then six
pre-registered prediction-market ideas failed (Kalshi maker vs longshots, weather settlement lag, the fade toward
Polymarket, Polymarket smart-money following, and the two scanners), and one forward shadow runs (ADR 0023). On
2026-10-24 the owner asked to increase the desk's presence on every venue, not only Alpaca, and most of all in
prediction markets. That overrides 0006's "stop building".

One fact changed underneath our earlier studies: Polymarket's Fee Structure V2 (2026-03-30) charges takers
`rate·P·(1−P)` by category (0.04-0.07, geopolitics free), charges makers nothing and pays them 15-25% of the taker
fee as a rebate. Each market records its schedule in gamma (`feeSchedule`). The venue matrix and the edge list are
in `docs/venues/prediction-markets.md`.
## Decision
- **0006 is superseded.** Kalshi and Polymarket get new work again: studies, scanners, data adapters and UI. What
  0006 protected still holds by other rules: the `EARN_FIRST` scanners stay shadow-only until their own scorecard is
  promising (`lab/paper_book.py`), every idea goes through the research gate (ADR 0002), and ADR 0023's forward
  shadow is unchanged.
- **Evidence comes from production tapes, not demo fills.** Kalshi demo has no real taker flow; Polymarket has no
  test market. A pre-registered tape PASS earns a forward shadow; a shadow that holds earns a risk-reviewed proposal
  for Kalshi demo orders; real money only through docs/LIVE_ROADMAP.md section 4 and the owner's own decision (ADR 0001).
  Demo trading grows only where it measures the order path, rejects or fill bookkeeping.
- **Venue order:** Kalshi (demo orders and production data, as today); Polymarket, which the owner confirmed on
  2026-10-24 (22:42 UTC, in the Project) that he may trade as a non-US resident. Polymarket has no demo, so any
  order there is real money: order code is built only after a study passes and its forward shadow holds, and it
  trades only through docs/LIVE_ROADMAP.md section 4 and the owner's own go; IBKR ForecastEx not for now (residents of the owner's country
  appear barred from Forecast Contracts; one IBKR support answer could reopen it). Polymarket US, PredictIt, Manifold (play money), Betfair,
  Smarkets and the offshore on-chain books are not pursued (reasons in the matrix).
- **First two tests, pre-registered now:** `polymarket-maker-rebate` (the resting side of taker fills in the last
  7 days before a market's scheduled end, with a stressed half rebate and a 1¢ queue haircut) and
  `polymarket-favourite-taker` (buying the favourite at a fixed lead before the scheduled end, stressed 0.07 fee and
  1¢ slippage). Both read the public tape in a session, not on the hosted runner (Actions budget, ADR 0021).
- The crypto venue move (Bybit, OKX) stays under ADR 0010 and its owner thread; nothing here changes it.
## Expected outcome (how we will know)
By 2026-11-30 both studies have a verdict from their one holdout look and the owner has answered the two owner questions
in the matrix. If either passes, a forward-shadow ADR follows within a week. If both fail and nothing new earns a
pre-registration, prediction-market building stops again by evidence, and this ADR is marked Didn't.
## Review date
2026-11-30.
## Outcome (filled at review)
— (2026-10-24: both first studies FAIL on their one holdout look: the maker side -0.61¢ per contract, t -0.53,
the rebate worth about 0.03¢; late favourites -4.17¢, t -1.04. Running: ADR 0023's Kalshi forward shadow.)
