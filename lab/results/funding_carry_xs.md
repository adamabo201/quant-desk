# Cross-sectional funding carry (top-K spot long / perp short): no edge

**FAIL at the develop bar: okx:L14/K5/in0.20; holdout not evaluated (dev DSR 0.00 vs 0.9 (52 trials incl. perp-funding-carry); dev excess over T-bill -4.0% vs > 0)**

Experiment `crypto-funding-carry-xs`, run 2026-10-14T07:04:55+00:00. Dev 2022-01-01..2023-12-31 (holdout not looked at). 16 configurations this run; 16 trials of this experiment, 52 with perp-funding-carry's (DSR uses all). T-bill over dev 3.5%.

Dev-selected (OKX/Bybit, highest dev Sharpe): **okx:L14/K5/in0.20**: -0.4%/yr, excess over T-bill -4.0%, Sharpe -0.34, HAC t -0.53, max DD -2.1%, dev DSR 0.00.

## Every trial on the dev window (sorted by dev Sharpe)

| trial | ann. return | excess over T-bill | Sharpe | HAC t | max DD | funding/yr | basis/yr | costs/yr | avg held | entries/yr | liquidations | delist exits |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| binance:L14/K3/in0.20 | 0.5% | -3.0% | 1.72 | 1.86 | -0.2% | 0.9% | 0.0% | 0.4% | 0.15 | 2.5 | 0 | 0 |
| binance:L14/K5/in0.20 | 0.2% | -3.3% | 1.15 | 2.11 | -0.1% | 0.6% | 0.0% | 0.4% | 0.18 | 4.5 | 0 | 0 |
| okx:L14/K5/in0.20 | -0.4% | -4.0% | -0.34 | -0.53 | -2.1% | 1.9% | -0.8% | 1.5% | 0.73 | 12.5 | 1 | 0 |
| binance:L14/K5/in0.05 | -1.6% | -5.1% | -0.59 | -0.84 | -4.2% | 5.1% | -1.2% | 5.5% | 4.6 | 42.0 | 2 | 0 |
| okx:L14/K3/in0.20 | -2.2% | -5.7% | -0.68 | -0.96 | -5.4% | 2.3% | -2.3% | 2.2% | 0.56 | 10.5 | 1 | 0 |
| binance:L14/K3/in0.05 | -2.5% | -6.0% | -0.90 | -1.30 | -5.5% | 5.5% | -0.4% | 7.6% | 2.86 | 35.0 | 2 | 0 |
| binance:L3/K5/in0.20 | -2.3% | -5.9% | -1.15 | -1.57 | -4.7% | 1.3% | -1.2% | 2.4% | 0.45 | 20.5 | 1 | 0 |
| okx:L14/K5/in0.05 | -4.5% | -8.0% | -1.35 | -1.87 | -9.1% | 4.3% | 1.5% | 10.2% | 3.67 | 69.0 | 3 | 2 |
| okx:L14/K3/in0.05 | -15.0% | -18.5% | -2.05 | -2.91 | -26.6% | 4.5% | -5.1% | 14.3% | 2.26 | 57.0 | 4 | 2 |
| binance:L3/K3/in0.20 | -1.3% | -4.8% | -2.06 | -3.25 | -2.6% | 1.4% | 0.2% | 2.9% | 0.29 | 15.0 | 0 | 0 |
| okx:L3/K3/in0.20 | -8.4% | -11.9% | -2.29 | -2.92 | -15.6% | 2.9% | 0.3% | 11.6% | 0.72 | 53.5 | 2 | 0 |
| okx:L3/K5/in0.20 | -6.9% | -10.5% | -3.04 | -3.57 | -13.1% | 2.5% | 0.1% | 9.5% | 1.05 | 74.5 | 2 | 0 |
| binance:L3/K5/in0.05 | -18.4% | -21.9% | -6.60 | -9.07 | -30.7% | 5.4% | -2.5% | 21.3% | 4.55 | 176.0 | 4 | 0 |
| binance:L3/K3/in0.05 | -26.7% | -30.2% | -6.99 | -9.60 | -41.3% | 5.8% | -1.8% | 30.7% | 2.85 | 152.5 | 1 | 0 |
| okx:L3/K3/in0.05 | -42.3% | -45.8% | -7.91 | -10.79 | -57.2% | 5.2% | -2.1% | 45.4% | 2.51 | 219.0 | 3 | 0 |
| okx:L3/K5/in0.05 | -34.1% | -37.6% | -8.11 | -10.71 | -49.6% | 4.7% | -3.2% | 35.6% | 3.9 | 287.5 | 5 | 0 |

## Universe and data coverage

Universe (25): BTC, ETH, BNB, SOL, ADA, XRP, LUNA, DOT, AVAX, DOGE, SHIB, MATIC, LTC, LINK, UNI, ALGO, NEAR, BCH, TRX, ATOM, XLM, MANA, AXS, VET, SAND. Candidates left out: CRO (not listed on Binance spot + USDT-M perp on the check day), FTT (not listed on Binance spot + USDT-M perp on the check day).

| venue | own data | proxy (Binance archive) | delisted in window |
|---|---:|---|---|
| okx | 21/25 | BNB, LUNA, MATIC, VET | LUNA (2022-02-26), VET (2022-02-26) |
| binance | 25/25 | — | SOL (2022-02-26), XRP (2022-02-26), LUNA (2022-02-26), LTC (2022-02-26), NEAR (2022-02-26), TRX (2022-02-26), XLM (2022-02-26), MANA (2022-02-26), VET (2022-02-26), SAND (2022-02-26) |

## Mean dev funding APR by coin and venue

| coin | okx | binance |
|---|---:|---:|
| BTC | 3.9% | 6.0% |
| ETH | 1.3% | 4.5% |
| BNB | -10.1% | -10.5% |
| SOL | -20.0% | 0.9% |
| ADA | -0.9% | 3.1% |
| XRP | 2.2% | 5.8% |
| LUNA | -2.3% | -1.6% |
| DOT | -4.0% | -6.3% |
| AVAX | -3.0% | 1.1% |
| DOGE | 6.2% | 6.7% |
| SHIB | 5.8% | 5.2% |
| MATIC | 1.9% | 1.8% |
| LTC | 5.6% | 2.1% |
| LINK | 3.3% | 8.1% |
| UNI | 5.4% | 8.2% |
| ALGO | 1.1% | 7.0% |
| NEAR | 2.1% | -2.8% |
| BCH | -5.5% | -7.5% |
| TRX | -8.4% | -7.5% |
| ATOM | -5.1% | -1.6% |
| XLM | -2.3% | 2.1% |
| MANA | 0.4% | -6.3% |
| AXS | -39.8% | -33.6% |
| VET | 5.1% | 6.6% |
| SAND | 0.3% | -9.5% |

## Largest daily perp moves on the dev window (selected venue)

| coin | max close-to-close up | max down | max intraday high over 00:00 |
|---|---:|---:|---:|
| XLM | 61.2% | -15.8% | 105.6% |
| XRP | 73.1% | -18.9% | 101.7% |
| AXS | 40.1% | -24.5% | 96.5% |
| DOGE | 45.1% | -21.2% | 81.0% |
| MANA | 44.6% | -30.9% | 66.0% |
| SOL | 42.1% | -46.8% | 54.9% |
| SHIB | 34.0% | -25.3% | 47.5% |
| BCH | 36.5% | -16.9% | 45.0% |
| MATIC | 37.6% | -24.2% | 42.2% |
| SAND | 29.0% | -23.6% | 37.7% |
| DOT | 21.1% | -20.0% | 35.6% |
| LTC | 28.3% | -18.9% | 32.1% |
| UNI | 26.1% | -19.3% | 30.0% |
| ADA | 23.4% | -18.7% | 28.4% |
| ATOM | 24.5% | -20.6% | 28.0% |
| NEAR | 24.5% | -31.9% | 27.3% |
| AVAX | 24.4% | -30.1% | 26.2% |
| ALGO | 20.9% | -22.9% | 24.2% |
| LINK | 20.9% | -19.2% | 22.7% |
| ETH | 18.1% | -17.4% | 22.4% |
| LUNA | 12.7% | -16.3% | 20.7% |
| BTC | 14.6% | -15.4% | 20.0% |
| TRX | 18.9% | -17.5% | 19.9% |
| BNB | 14.0% | -18.5% | 18.7% |
| VET | 11.7% | -15.0% | 11.7% |

## Caveats

- Liquidation is checked on the perp's daily high against the margin set at the last re-size (no intraday top-up), with a stressed 5% maintenance margin; the whole margin is lost on a breach. A real desk tops margin up intraday, so this is harsher than practice; the 20% re-size rule still lets a coin drift close to its liquidation price.
- Idle slots earn nothing; the T-bill comparison is on the whole book, so a mostly idle book cannot beat cash.
- Funding is the realized print, decided on prints already published (trailing mean over D-L..D-1).
- Spot and perp sit in separate margin pools (capital 1.5 x notional), as in perp-funding-carry; unified accounts would need less capital.
- USDT is treated as $1. Spot depth for small alts on OKX/Bybit in 2022 is thinner than the half-spread table assumes at size; no capacity statement is made in development.
- A coin a venue no longer serves uses Binance archive prices and funding with that venue's fees (proxy column); its funding then differs from what the venue paid.
- OKX funding history before 2022-01-16 is not public, so the OKX book starts once its trailing funding is warm (late January 2022); proxy coins get no funding before the venue's own history starts.
