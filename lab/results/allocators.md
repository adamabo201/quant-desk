# HRP vs the live Sharpe rule across strategy sleeves (development window)

**HRP does not beat the live Sharpe rule on the dev window in both sleeve sets with paired HAC t >= 1: FAIL on dev; no holdout look, and the live allocation rule is unchanged.**

skfolio 1.3.4; rebalance every 21 rows; lookbacks [126, 252]; stressed rebalance costs. Every allocator is scored on the same rows (from the longest lookback on).

## etf: etf-sma-trend, etf-tsmom-ls, etf-sma-trend-volmanaged, ibs-reversion, sma-trend-broad-replication

Window 2006-06-01..2017-12-31 (2917 rows). Selected lookback (best HRP dev Sharpe): 252. HRP − rule Sharpe -0.04, paired daily difference -0.39%/yr, HAC t -0.40.

| allocator@lookback | Sharpe | CAGR | vol | max DD | t | rebalance cost/yr |
|---|---:|---:|---:|---:|---:|---:|
| sharpe_rule@126 | 0.70 | 5.0% | 7.3% | -8.9% | 2.63 | 0.32% |
| hrp@126 | 0.73 | 4.5% | 6.2% | -7.6% | 2.64 | 0.20% |
| inverse_vol@126 | 0.83 | 5.1% | 6.2% | -7.2% | 2.97 | 0.04% |
| equal@126 | 0.92 | 5.8% | 6.3% | -7.1% | 3.28 | 0.01% |
| sharpe_rule@252 | 0.82 | 5.3% | 6.6% | -9.0% | 2.97 | 0.20% |
| hrp@252 | 0.78 | 4.9% | 6.4% | -8.1% | 2.79 | 0.10% |
| inverse_vol@252 | 0.84 | 5.2% | 6.3% | -7.1% | 2.99 | 0.03% |
| equal@252 | 0.92 | 5.8% | 6.3% | -7.1% | 3.28 | 0.01% |

Last weights at the selected lookback (members in the order above):

- sharpe_rule (2017-12-04): [0.2471, 0.1386, 0.2471, 0.1444, 0.2228]
- hrp (2017-12-04): [0.1499, 0.2883, 0.1499, 0.1654, 0.2465]
- inverse_vol (2017-12-04): [0.2284, 0.1913, 0.2284, 0.1449, 0.2071]
- equal (2017-12-04): [0.2, 0.2, 0.2, 0.2, 0.2]

## crypto: crypto-trend, crypto-trend-basket, crypto-trend-atr-stop, crypto-trend-basket-atr-stop

Window 2019-10-01..2021-12-31 (823 rows). Selected lookback (best HRP dev Sharpe): 252. HRP − rule Sharpe +0.12, paired daily difference -2.18%/yr, HAC t -0.40.

| allocator@lookback | Sharpe | CAGR | vol | max DD | t | rebalance cost/yr |
|---|---:|---:|---:|---:|---:|---:|
| sharpe_rule@126 | 2.76 | 196.0% | 42.7% | -18.9% | 3.56 | 1.63% |
| hrp@126 | 2.84 | 184.6% | 39.6% | -18.6% | 3.60 | 0.92% |
| inverse_vol@126 | 2.85 | 193.6% | 40.8% | -19.0% | 3.62 | 0.54% |
| equal@126 | 2.85 | 210.1% | 43.0% | -19.3% | 3.65 | 0.31% |
| sharpe_rule@252 | 2.77 | 195.3% | 42.5% | -19.5% | 3.56 | 0.74% |
| hrp@252 | 2.89 | 192.2% | 39.9% | -18.2% | 3.65 | 0.83% |
| inverse_vol@252 | 2.86 | 197.4% | 41.1% | -18.9% | 3.64 | 0.66% |
| equal@252 | 2.85 | 209.3% | 43.0% | -19.3% | 3.65 | 0.56% |

Last weights at the selected lookback (members in the order above):

- sharpe_rule (2021-12-28): [0.228, 0.2681, 0.0972, 0.4067]
- hrp (2021-12-28): [0.2239, 0.1026, 0.3497, 0.3238]
- inverse_vol (2021-12-28): [0.2442, 0.1623, 0.3053, 0.2882]
- equal (2021-12-28): [0.25, 0.25, 0.25, 0.25]

## Caveats

- Sleeve returns use each experiment's dev-selected configuration, so they are in-sample for that selection; the bias is shared by every allocator.
- The live rule weights by the stressed holdout Sharpe; on the dev window its stand-in is the trailing Sharpe, the only estimate available without looking ahead.
- The crypto set has 2.25 years of common dev data; after a 252-row lookback it scores about 1.6 years.
- Rebalance costs charge the full change in sleeve weight at the sleeve's stressed cost; netting between sleeves that hold the same symbols would lower it.
