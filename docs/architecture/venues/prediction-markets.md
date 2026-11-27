# Prediction-market venues (2026-10-24)
> Purpose: reach, fees, demo and account limits of each prediction market (read 2026-10-24), and where an edge could be.
> Type: reference · Owner: backend-engineer · Audience: quant-researcher and the owner · Last reviewed: 2026-11-12

The venue matrix behind ADR 0026: for each prediction market, whether we can reach it, what it costs, which idea
could have an edge there after costs, and what limits the account holder (the owner, a non-US resident; production
servers in Amsterdam). Facts were read on 2026-10-24 from the sources linked; nothing here is legal advice or an
eligibility confirmation, and no account, key or order was created.

"Container" is the cloud session's network (what research can read today). "Production" is the GCP VM in
europe-west4 (docs/architecture/venues.md, region probe of 2026-09-26).

## Matrix

| Venue | Reach (container / production) | Fees | Demo or test | Account limits | Desk use |
|---|---|---|---|---|---|
| **Kalshi** | API yes / yes (prod and demo) | taker `ceil(0.07·C·P·(1−P))`; maker `0.0175·C·P·(1−P)` on series that charge it; no settlement fee | real demo exchange, synthetic book with no real taker flow | Member Agreement restricts by domicile; the owner's country and the Netherlands are not listed (docs/architecture/venues.md); liquidity program excludes non-US members | demo orders (AI forecasts), shadow scanners, tape studies; real money needs the live-roadmap preconditions and the owner |
| **Polymarket (international)** | gamma, clob, data-api yes / gamma, clob, geoblock yes | Fee Structure V2 since 2026-03-30: taker `C·rate·P·(1−P)`, rate 0.04 (politics, finance, mentions, tech), 0.05 (sports, economics, culture, weather, other), 0.07 (crypto), 0 (geopolitics); makers pay 0 and get 15-25% of taker fees back as rebates. Each market carries its own `feeSchedule` in gamma | none | the owner's country is not on the blocked or close-only lists; the Netherlands is close-only on the website only, the API is not restricted. Prosecutors in the owner's country charged two people in 2026 over bets on classified information (live-roadmap section 6) | the owner confirmed on 2026-10-24 that he may trade it. No demo exists, so it stays data only until a study passes and a forward shadow holds; then real money only through live-roadmap section 4 and his go (ADR 0026) |
| **Polymarket US** | blocked / untested | uniform taker 0.05, maker rebate 0.0125 (reported) | none | US residents only | none |
| **IBKR ForecastEx** | blocked / untested | no commission reported; IBKR pays an incentive coupon on open positions | IBKR paper (whether it carries Forecast Contracts is unconfirmed) | Forecast Contracts only for clients of IB LLC, Canada, Hong Kong, Ireland and Singapore, age 21+; US election contracts US-only. Buy-only: exit by buying the opposite contract | not pursued: residents of the owner's country are reportedly barred from Forecast Contracts on every IBKR entity (a forum quote of IBKR's restriction, not the official page); IBKR's local affiliate is an introducing broker to IB LLC, so the same rule applies. Revisit only if IBKR support says otherwise |
| **Manifold** | blocked / untested | none (play money) | the whole site is play money | open | not a venue: mana is not money, so a fill there is not evidence |
| **PredictIt** | blocked / untested | 10% of profit, 5% withdrawal | none | US only, $850 per contract cap | none |
| **Betfair, Smarkets** | blocked / untested | 2-5% commission on net winnings | none | not confirmed for the owner's country | none until eligibility is read |
| **Limitless, Myriad, Opinion and other on-chain books** | blocked / untested | not published in a form we could read | none | offshore, no KYC; eligibility unknown | none: no reliable fee or terms record |

Hosts blocked in the container are not proof that production cannot reach them; a production probe comes first if a
venue moves up.

## Where an edge could be after costs

Already tested (do not re-test; verdicts: `/api/research`): Kalshi taker scanners (closed family), the Kalshi maker
side against longshots (`kalshi-maker-longshot`), the weather settlement lag (`kalshi-weather-settlement-lag`), the
Kalshi fade toward Polymarket (`kalshi-polymarket-gap-fade`), following profitable Polymarket wallets
(`polymarket-smart-money-follow`) and Kalshi's implied Fed move as a signal for TLT or SPY (`fed-implied-etf`).
Running: the forward Kalshi maker shadow in Mentions, Economics and Financials (`kalshi-maker-categories-forward`,
ADR 0023, one look on or after 2027-02-01).

What changed in 2026 and is new evidence to test:

1. **Polymarket makers pay nothing and are paid rebates** (Fee Structure V2). The Kalshi maker holdout earned
   +0.99¢ per contract before its 1¢ queue haircut, and Kalshi charges makers on some series. On Polymarket the
   same side keeps the spread, pays no fee and gets a share of the taker's fee. The top 1% of Polymarket accounts,
   who take most of its profit, post limit orders (live-roadmap section 8.1). Pre-registered as
   `polymarket-maker-rebate`; verdict: `/api/research`.
2. **Polymarket's fee is smallest where the favourite sits.** `rate·P·(1−P)` is 0.3¢ at 95¢ even at the crypto
   rate. If the favourite-longshot bias survives there, buying the favourite late in a market's life is cheap to
   test and cheap to trade. Kalshi's own tape showed longshots overpriced (kalshi_longshot), so this is a
   cross-venue test of a seen pattern, disclosed as such. Pre-registered as `polymarket-favourite-taker`;
   verdict: `/api/research`.
3. **ForecastEx's incentive coupon** offsets the cash drag that sinks long-dated favourites against T-bills, but
   residents of the owner's country appear barred from it; no public tape was found either.

## What expansion means in practice

- Evidence comes from production tapes (Kalshi and Polymarket public trades), never demo fills: Kalshi demo has no
  real taker flow and Polymarket has no test market.
- Demo trading grows only where it measures something real: the order path, rejects, latency and our own fill
  bookkeeping. A tape PASS earns a forward shadow, then a risk-reviewed demo-order proposal on Kalshi, then a real
  money decision by the owner through the live roadmap section 4 preconditions.
- Polymarket gets no order-signing code until a study passes and its forward shadow holds (the owner confirmed eligibility on 2026-10-24; there is no demo, so the first order would be real money).
- The crypto venues (Bybit, OKX) are ADR 0010's move and stay with the back end thread.

## Owner questions

1. ~~May you trade Polymarket as a non-US resident?~~ Yes (the owner, 2026-10-24 22:42 UTC).
2. ~~Can your IBKR account trade ForecastEx?~~ the owner was not sure (2026-10-24); the restriction above makes it unlikely. One support question to IBKR would settle it.

Sources: [Polymarket fees](https://docs.polymarket.com/trading/fees),
[Polymarket geoblocking](https://docs.polymarket.com/polymarket-learn/FAQ/geoblocking),
[Polymarket maker rebates](https://docs.polymarket.com/polymarket-learn/trading/maker-rebates-program),
[Fee Structure V2 summary (Sacra)](https://www.sacra.com/c/polymarket/),
[Kalshi fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf),
[IBKR event trading API](https://www.interactivebrokers.com/campus/ibkr-api-page/event-trading/),
[ForecastEx order rules](https://www.interactivebrokers.com/docs/tws-api/doc/event-trading/order-submission/introduction),
gamma-api market records (`feesEnabled`, `feeType`, `feeSchedule`) read 2026-10-24.
