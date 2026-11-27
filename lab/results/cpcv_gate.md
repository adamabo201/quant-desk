# CPCV re-score of the PASS/INCUBATE experiments

**CPCV disagrees with the gate on 3 of 9: crypto-trend, etf-sma-trend, etf-tsmom-ls. No gate change here; see the recommendation.**

Combinatorial purged CV (skfolio 1.3.4): 10 folds, 2 test folds, purge 5 rows, embargo 21 rows = 45 splits and 9 paths per experiment. Each experiment's current grid is backtested at its stressed cost on its own development window (prices cut at its dev end; no holdout row read). On each split the best training Sharpe is selected, as the gate does. Agreement (pre-registered): PBO < 0.5 and >= 8 of 9 paths with Sharpe > 0.

| experiment | gate | trials | grid | dev DSR | PBO | median logit | paths > 0 | median path SR | min path SR | CPCV |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| crypto-trend | INCUBATE | 16 | 16 | 0.992 | 0.62 | -0.12 | 9/9 | 1.03 | 0.57 | **disagrees** |
| crypto-trend-basket | INCUBATE | 12 | 12 | 0.983 | 0.33 | 0.81 | 9/9 | 1.57 | 1.18 | agrees |
| crypto-trend-atr-stop | PASS | 72 | 72 | 0.947 | 0.42 | 0.25 | 9/9 | 0.91 | 0.76 | agrees |
| crypto-trend-basket-atr-stop | PASS | 72 | 72 | 0.991 | 0.33 | 0.78 | 9/9 | 1.34 | 1.00 | agrees |
| etf-sma-trend | PASS | 18 | 18 | 0.968 | 0.64 | -0.32 | 9/9 | 0.59 | 0.46 | **disagrees** |
| etf-sma-trend-volmanaged | PASS | 6 | 6 | 0.981 | 0.27 | 0.92 | 9/9 | 0.66 | 0.66 | agrees |
| etf-tsmom-ls | PASS | 4 | 4 | 0.966 | 0.89 | -1.39 | 9/9 | 0.31 | 0.10 | **disagrees** |
| ibs-reversion | PASS | 24 | 24 | 0.922 | 0.16 | 1.66 | 9/9 | 0.62 | 0.46 | agrees |
| sma-trend-broad-replication | PASS | 1 | 1 | 0.994 | — | — | 9/9 | 0.74 | 0.74 | agrees |

Reproduction check (the gate-selected configuration's dev Sharpe, recorded vs recomputed with prices cut at the dev end):

- crypto-trend: 1.469975 vs 1.47; CPCV picked 7 distinct configuration(s) over 45 splits
- crypto-trend-basket: 1.572494 vs 1.5725; CPCV picked 3 distinct configuration(s) over 45 splits
- crypto-trend-atr-stop: 1.680781 vs 1.6808; CPCV picked 6 distinct configuration(s) over 45 splits
- crypto-trend-basket-atr-stop: 1.838783 vs 1.8388; CPCV picked 6 distinct configuration(s) over 45 splits
- etf-sma-trend: 0.718537 vs 0.7185; CPCV picked 8 distinct configuration(s) over 45 splits
- etf-sma-trend-volmanaged: 0.662096 vs 0.6621; CPCV picked 1 distinct configuration(s) over 45 splits
- etf-tsmom-ls: 0.592017 vs 0.592; CPCV picked 4 distinct configuration(s) over 45 splits
- ibs-reversion: 0.682199 vs 0.6833; CPCV picked 3 distinct configuration(s) over 45 splits
- sma-trend-broad-replication: 0.7419 vs 0.7419; CPCV picked 1 distinct configuration(s) over 45 splits

## Caveats

- Grids are each experiment's current grid; trials recorded earlier under other grids are not re-scored.
- The gate-selected configuration was chosen on the same dev window, so CPCV here tests the selection procedure, not new data; the holdout remains the out-of-sample test.
- Paths share most rows with each other (only the selected configuration differs by split), so the path Sharpes are strongly dependent; with one configuration all 9 paths equal the full dev series.
- Daily rows: purge 5 and embargo 21 rows guard serial correlation around test folds; strategy signals use trailing windows computed on the full dev history, which is causal and not label leakage.
- perp-funding-carry (PASS) is out of scope: a crypto_study whose trials are not registry backtests.
