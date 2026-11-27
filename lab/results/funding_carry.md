# Perp funding carry (spot long / perp short, or reverse): edge

**Verdict: edge** (PASS on the registry bar). dev DSR 0.94 vs 0.9 (36 trials); holdout Sharpe 8.46 vs 0.4; holdout t 7.29 vs 1.0; holdout max DD -1.2% vs -35%; holdout days 998 vs 250; holdout alpha t 7.28 vs 1.0 (beta -0.00).

Experiment `perp-funding-carry`, run 2026-09-25T20:41:40+00:00. Dev 2022-01-01..2023-12-31, holdout 2024-01-01..2026-09-24. 36 configurations this run, 36 trials in total for this experiment (DSR uses all). Selected on dev Sharpe: **hyperliquid:L14/in0.00/long-only**. Stressed cost per fill = 2 × (taker + half-spread); capital = 1.5 × notional; borrow {'BTC': 0.1, 'ETH': 0.1, 'SOL': 0.2}. Cash (13-week T-bill) averaged 4.3% over the holdout.

## Selected configuration

| window | ann. return | excess over cash | Sharpe | HAC t | max DD | funding/yr | basis/yr | costs/yr | borrow/yr | in market |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| dev | 11.4% | 7.9% | 10.87 | 5.14 | -0.4% | 13.0% | -0.1% | 1.5% | 0.0% | 21% |
| holdout | 7.5% | 3.2% | 8.46 | 7.29 | -1.2% | 9.0% | 0.0% | 1.6% | 0.0% | 90% |

Deepest holdout drawdowns: [{'start': '2025-02-16', 'trough': '2025-05-08', 'recovered': '2025-07-14', 'depth': -0.0123}, {'start': '2026-01-29', 'trough': '2026-07-02', 'recovered': '2026-09-05', 'depth': -0.0101}, {'start': '2024-08-16', 'trough': '2024-08-22', 'recovered': '2024-08-27', 'depth': -0.0011}]; worst day -0.14% on 2026-04-19.

## Every venue (diagnostic: holdout of each venue's dev-best rule and of always-on; NOT used for selection)

| venue | dev-best rule | dev Sharpe | holdout ann. return | holdout Sharpe | holdout t | holdout max DD | always-on holdout return | always-on Sharpe | capacity (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| binance | binance:L14/in0.10/long-only | 5.23 | 3.3% | 7.99 | 6.23 | -0.1% | 3.8% | 8.70 | 151,658,506 |
| okx | okx:L14/in0.10/long-only | 2.04 | 3.2% | 6.93 | 5.47 | -0.3% | 3.9% | 6.96 | 43,591,020 |
| bybit | bybit:L14/in0.10/long-only | 4.97 | 3.2% | 6.65 | 5.43 | -0.4% | 4.0% | 8.57 | 77,753,104 |
| hyperliquid | hyperliquid:L14/in0.00/long-only | 10.87 | 7.5% | 8.46 | 7.29 | -1.2% | 8.3% | 10.02 | 69,909,875 |

## Funding by venue and year (mean APR, share of negative days)

| venue:coin | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---:|---:|---:|---:|---:|
| binance:BTC | 4.2% (18%) | 7.9% (6%) | 11.9% (7%) | 5.1% (8%) | 2.9% (26%) |
| binance:ETH | 0.8% (34%) | 8.3% (6%) | 12.9% (3%) | 4.9% (9%) | 1.8% (30%) |
| binance:SOL | -38.1% (44%) | 1.4% (28%) | 13.6% (8%) | 0.4% (36%) | -1.2% (50%) |
| okx:BTC | 1.6% (34%) | 6.0% (22%) | 11.5% (13%) | 4.9% (12%) | 3.4% (20%) |
| okx:ETH | -4.2% (62%) | 6.6% (25%) | 12.2% (10%) | 3.4% (23%) | 2.6% (24%) |
| okx:SOL | -41.1% (65%) | -0.1% (40%) | 14.9% (14%) | 0.4% (37%) | -0.3% (46%) |
| bybit:BTC | 3.0% (27%) | 8.9% (6%) | 11.9% (8%) | 5.1% (12%) | 2.4% (29%) |
| bybit:ETH | 1.9% (32%) | 8.6% (10%) | 12.4% (10%) | 4.8% (18%) | 2.4% (27%) |
| bybit:SOL | -36.4% (39%) | 4.7% (18%) | 14.0% (13%) | 1.9% (32%) | -0.3% (46%) |
| hyperliquid:BTC | — | 13.6% (30%) | 24.1% (3%) | 10.6% (5%) | 5.0% (20%) |
| hyperliquid:ETH | — | 20.1% (14%) | 22.0% (6%) | 8.5% (16%) | 5.7% (16%) |
| hyperliquid:SOL | — | 11.8% (42%) | 28.1% (7%) | 5.3% (25%) | -0.3% (41%) |

## Caveats

- Daily 00:00 UTC closes cannot see intraday wicks: the perp leg is posted at 2x, so an adverse move above ~50% within a day before re-margining would liquidate it. Largest daily perp move in the window: {'BTC': 0.154, 'ETH': 0.219, 'SOL': 0.509}.
- Funding is the realized print; the position is decided on prints already published (trailing mean), never on the rate that will be paid. Funding is paid on the perp notional at the D 00:00 price (approximation).
- Spot and perp sit in separate margin pools (no unified/portfolio margin), which is stressed: unified accounts on OKX, Bybit and Binance let the spot leg collateralize the perp and would lower capital per notional from 1.5 toward ~1.1.
- Hyperliquid pays hourly funding in USDC and its spot leg is on Binance: moving margin crosses chains (Arbitrum USDC <-> USDT), charged at 1 bp per transfer plus the stressed fills.
- Coin borrow for the reverse carry is charged at a flat stressed rate; real margin borrow rates spike when funding is deeply negative (everyone wants to short spot), so reverse-carry results are optimistic in those episodes.
- The USDT stablecoin is treated as $1 (the carry is USDT-margined); a USDT depeg is an unmodelled tail risk.
- Capacity uses one public snapshot at 2026-09-25T20:41:29+00:00 (1% of open interest, capped at 2% of 24h perp volume), not history.
- OKX funding history before 2022-01-16 is not public (monthly CDN files start there), so OKX starts two weeks later.
