# Combined-book backtest (E3, #2798), seen through its components

**Seen through its components, 2019-10-01..2026-09-24: the 4 live sleeves hold 2.8 independent effects (participation ratio, 90% interval 2.6-2.9: several). Sharpe over T-bills, max drawdown: Alpaca book 0.29, -6.2%; crypto-venue book 0.91, -9.4%; the rule's one-equity book 1.17, -12.4%. Causal Sharpe weights against equal -0.07 (not distinguishable) and inverse-vol -0.03 (not distinguishable); holdout-Sharpe weights (in-sample) against equal 0.01 (not distinguishable); the live mix against its best sleeve, crypto-trend-basket, 0.05 (not distinguishable). Report-only: no weight, verdict, cap or kill changes.**

1755 NYSE sessions 2019-10-01..2026-09-24; each sleeve re-simulated at its recorded selected config and stressed cost on prices cut at 2026-09-24; crypto days compounded onto sessions; Sharpe over T-bills (^IRX). Every session was already seen by a look or study of each sleeve, so this is not holdout evidence.

## Books

| book | CAGR | vol | Sharpe | Sharpe over T-bills | t | max DD | beta to SPY | DR^2 | Meucci ENB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| live | 14.1% | 9.2% | 1.48 | 1.17 | 2.98 | -12.4% | 0.22 | 1.86 | 1.74 |
| live_tbill | 15.2% | 9.2% | 1.58 | 1.28 | 3.25 | -12.4% | 0.22 | 1.86 | 1.74 |
| alpaca | 3.9% | 3.8% | 1.03 | 0.29 | 0.84 | -6.2% | 0.14 | 1.30 | 2.36 |
| crypto_venue | 9.9% | 7.6% | 1.28 | 0.91 | 2.32 | -9.4% | 0.09 | 1.19 | 1.04 |
| scheme: live_mix | 22.0% | 14.2% | 1.48 | 1.28 | 3.25 | -18.6% | 0.34 | 1.86 | 1.74 |
| scheme: holdout_sharpe | 34.8% | 23.5% | 1.39 | 1.27 | 3.18 | -27.8% | 0.43 | 1.52 | 1.15 |
| scheme: equal | 30.7% | 20.8% | 1.39 | 1.26 | 3.17 | -25.5% | 0.43 | 1.63 | 1.29 |
| scheme: trailing_sharpe | 38.1% | 28.0% | 1.29 | 1.19 | 3.06 | -29.9% | 0.39 | 1.52 | 1.17 |
| scheme: inverse_vol | 17.9% | 11.7% | 1.46 | 1.22 | 3.19 | -17.9% | 0.37 | 2.03 | 2.45 |
| sleeve: credit-spread-equity-filter | 9.4% | 16.1% | 0.64 | 0.47 | 1.43 | -33.7% | 0.66 | — | — |
| sleeve: crypto-trend | 39.9% | 36.3% | 1.10 | 1.03 | 2.68 | -38.9% | 0.39 | — | — |
| sleeve: crypto-trend-basket | 62.8% | 46.2% | 1.29 | 1.23 | 3.02 | -43.0% | 0.46 | — | — |
| sleeve: etf-sma-trend | 8.3% | 7.7% | 1.07 | 0.71 | 2.02 | -8.5% | 0.21 | — | — |

## Weights (trailing_sharpe and inverse_vol: mean over the window, range in the json)

| sleeve | live allocation | live_mix | holdout_sharpe | equal | trailing_sharpe | inverse_vol |
|---|---:|---:|---:|---:|---:|---:|
| credit-spread-equity-filter | 0.10 | 0.15 | 0.22 | 0.25 | 0.18 | 0.28 |
| crypto-trend | 0.10 | 0.15 | 0.21 | 0.25 | 0.29 | 0.11 |
| crypto-trend-basket | 0.10 | 0.15 | 0.35 | 0.25 | 0.29 | 0.09 |
| etf-sma-trend | 0.35 | 0.54 | 0.22 | 0.25 | 0.24 | 0.52 |
| cash | 0.35 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |

## Correlation of excess returns

| | credit-spread-equity-filter | crypto-trend | crypto-trend-basket | etf-sma-trend |
|---|---:|---:|---:|---:|
| credit-spread-equity-filter | 1.00 | 0.20 | 0.19 | 0.51 |
| crypto-trend | 0.20 | 1.00 | 0.68 | 0.20 |
| crypto-trend-basket | 0.19 | 0.68 | 1.00 | 0.17 |
| etf-sma-trend | 0.51 | 0.20 | 0.17 | 1.00 |

Participation ratio 2.79 (eigenvalues [1.9842, 1.2053, 0.4936, 0.3169]); on the 176 sessions in SPY's lowest decile 2.89, pairwise 0.16 to 0.72.

| year | sessions | participation ratio | pairwise min | pairwise max |
|---|---:|---:|---:|---:|
| 2019 | 64 | 3.50 | -0.08 | 0.51 |
| 2020 | 253 | 2.62 | 0.19 | 0.80 |
| 2021 | 252 | 2.28 | 0.22 | 0.84 |
| 2022 | 251 | 3.34 | 0.05 | 0.42 |
| 2023 | 250 | 2.71 | 0.13 | 0.65 |
| 2024 | 252 | 2.66 | 0.17 | 0.69 |
| 2025 | 250 | 2.74 | 0.09 | 0.59 |
| 2026 | 183 | 2.92 | 0.12 | 0.56 |

## Weightings compared (holdout_sharpe rows are in-sample: only "contradicted" informs)

| comparison | Sharpe difference | 95% interval | two-sided share | reading |
|---|---:|---|---:|---|
| trailing_sharpe - equal | -0.07 | -0.31 to 0.16 | 0.520 | not distinguishable |
| trailing_sharpe - inverse_vol | -0.03 | -0.45 to 0.35 | 0.801 | not distinguishable |
| holdout_sharpe - equal | 0.01 | -0.07 to 0.10 | 0.815 | not distinguishable |
| holdout_sharpe - inverse_vol | 0.04 | -0.30 to 0.37 | 0.841 | not distinguishable |
| live_mix - best_sleeve | 0.05 | -0.35 to 0.46 | 0.769 | not distinguishable |

## Reproduction of the recorded holdout Sharpes (integrity check, not a look)

| sleeve | window | recorded | re-simulated | days (recorded) | within 0.02 |
|---|---|---:|---:|---|---|
| credit-spread-equity-filter | 2007-01-03..2017-12-29 | 0.671 | 0.671 | 2769 (2769) | yes |
| crypto-trend | 2022-01-01..2026-09-24 | 0.595 | 0.598 | 1728 (1729) | yes |
| crypto-trend-basket | 2023-01-01..2026-09-24 | 0.970 | 0.965 | 1363 (1364) | yes |
| etf-sma-trend | 2018-01-01..2026-09-24 | 0.969 | 0.971 | 2194 (2194) | yes |

## Caveats

- Seen through its components: every session of the window was in a recorded look or study of each sleeve; this measures the book, it is not out-of-sample evidence for it.
- Today's allocation is held over the whole window; the live book had other sleeves and weights in the past.
- The one-equity book rebalances across venues each session, which two separate accounts (Alpaca, the crypto venue) cannot; the per-venue books show each account on its own.
- Cash earns 0 in the primary book (paper cash, BIL wound down); live_tbill shows the book with cash at T-bills.
- Four sleeves and about seven years: a Sharpe difference between weightings needs to be large to be told apart.
- The holdout_sharpe weights are in-sample: three of their four inputs (etf-sma-trend 2018 on, crypto-trend 2022 on, crypto-trend-basket 2023 on) were measured inside this window, so only a "contradicted" reading there informs; the trailing_sharpe rows carry the reading. live.holdout_sharpe is over T-bills where the look carries it and raw otherwise (holdout_sharpe_basis).
- Not a path to live weights on its own: etf-sma-trend and both crypto sleeves are INCUBATE, held at a labelled 10% (AGENTS.md); Sharpe weights on them would need the owner as well as a risk-reviewed PR.
- The four-sleeve book leaves out the treasury buffer, the AI-ideas, ai-ratings and tokenized-gap sleeves, and the crypto venue's idle cash (80% of its equity at today's allocations).
- Crypto days end at 00:00 UTC, three to four hours after the NYSE close, so part of a crypto move lands one session later than the ETF move it answers: the ETF-crypto correlation is slightly understated and the effective number slightly overstated.
- crypto-trend-basket trades today's coin list over the whole window (survivorship inherited from its experiment).
- A session before a sleeve's data starts counts as a 0 return; every sleeve has history before 2019-10-01.
- The lowest-decile correlation is conditional on a tail and biased toward zero under normality (Boyer, Gibson & Loretan 1999); read it beside the full-window matrix, not alone.
