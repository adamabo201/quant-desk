## consensus-etf-vote-ls: dev report (2008-06-01..2017-12-31, stressed costs)

**dev FAIL: registry dev DSR 0.5585 (needs >= 0.9); family DSR 0.0069 (needs >= 0.9); paired HAC t vs the mean vote -1.9917 (needs >= 1.0); short leg paired contribution (mean > 0, HAC t) 0.476 (needs >= 1.0, mean > 0). No holdout (pre-registered).**

Selected `3of4+short:4of4`; dev Sharpe 0.13 (recomputed 0.13); 3 trials (grid 2 + references 1).

Frozen inputs: `consensus-etf-vote-ls.dev-manifest.json` identity `9047dbb9f8a74dca` (31 code and spec files, CPython 3.12.14, numpy 2.5.3, pandas 3.0.6); 1 reference and 2 develop rows equal their recomputation.

Report identity `4cf788ab0135a1cd`: family ledger of 235 trials (235 distinct rows, `0c246b5b436f81d7`), 5 evaluated return series.

| condition | value | bar | ok |
|---|---:|---|---|
| registry dev DSR | 0.558 | >= 0.9 | **no** |
| family DSR | 0.007 | >= 0.9 | **no** |
| paired HAC t vs the mean vote | -1.992 | >= 1.0 | **no** |
| CPCV PBO | 0.289 | < 0.5 | yes |
| short leg paired contribution (mean > 0, HAC t) | 0.476 | >= 1.0, mean > 0 | **no** |

Family DSR: 235 distinct trials over 17 experiments, expected max Sharpe 0.93 annualized. Paired vs the mean vote: -4.2%/yr. CPCV: 45 splits, 9/9 paths with Sharpe > 0, picks {'3of4+short:4of4': 45}.
Short leg paired contribution: 0.3%/yr, HAC t 0.48.

| series | Sharpe | CAGR | max DD | exposure | turnover/yr | cost/yr | short |
|---|---:|---:|---:|---:|---:|---:|---:|
| 3of4+short:4of4 | 0.13 | 0.7% | -14.8% | 0.34 | 6.1 | 0.6% | 0.01 |
| 3of4+short:3of4 | -0.02 | -0.5% | -21.4% | 0.37 | 6.9 | 0.7% | 0.11 |
| ref:short_leg | 0.15 | 0.5% | -7.3% | 0.01 | 0.3 | 0.0% | 0.01 |
| cmp:mean vote | 0.63 | 5.0% | -11.8% | 0.86 | 7.0 | 0.7% | 0.00 |
| cmp:long side | 0.09 | 0.4% | -15.5% | 0.34 | 6.3 | 0.6% | 0.00 |

Vote diversity over 26554 asset-days (agreement when both vote; Yule's Q of bullish calls):

| pair | co-active | agreement | Yule Q |
|---|---:|---:|---:|
| V1-V2 | 0.55 | 0.71 | 0.62 |
| V1-V3 | 0.37 | 0.72 | 0.45 |
| V1-V4 | 0.52 | 0.37 | -0.33 |
| V2-V3 | 0.21 | 0.50 | -0.00 |
| V2-V4 | 0.29 | 0.22 | -0.55 |
| V3-V4 | 0.20 | 0.52 | 0.10 |

Hit rate and IC on 1243 sampled asset-rebalances, next 21 rows open to open (base rate up 0.58):

| signal | n long | hit long | n short | hit short | IC |
|---|---:|---:|---:|---:|---:|
| V1 | 856 | 0.58 | 387 | 0.41 | -0.024 |
| V2 | 339 | 0.58 | 339 | 0.45 | 0.037 |
| V3 | 242 | 0.59 | 217 | 0.36 | -0.056 |
| V4 | 323 | 0.55 | 323 | 0.45 | 0.003 |
| mean | 673 | 0.59 | 353 | 0.42 | -0.017 |
| consensus | 84 | 0.56 | 5 | 0.40 | -0.011 |
