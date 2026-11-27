## consensus-etf-vote: dev report (2008-06-01..2017-12-31, stressed costs)

**dev FAIL: registry dev DSR 0.1965 (needs >= 0.9); family DSR 0.0081 (needs >= 0.9); paired HAC t vs the mean vote -2.2648 (needs >= 1.0); CPCV PBO 0.7778 (needs < 0.5). No holdout (pre-registered).**

Selected `3of4-scaled`; dev Sharpe 0.15 (recomputed 0.15); 8 trials (grid 3 + references 5).

Frozen inputs: `consensus-etf-vote.dev-manifest.json` identity `299227f0d94c3571` (31 code and spec files, CPython 3.12.14, numpy 2.5.3, pandas 3.0.6); 5 reference and 3 develop rows equal their recomputation.

Report identity `c3af74a1294913a8`: family ledger of 235 trials (235 distinct rows, `0c246b5b436f81d7`), 9 evaluated return series.

| condition | value | bar | ok |
|---|---:|---|---|
| registry dev DSR | 0.197 | >= 0.9 | **no** |
| family DSR | 0.008 | >= 0.9 | **no** |
| paired HAC t vs the mean vote | -2.265 | >= 1.0 | **no** |
| CPCV PBO | 0.778 | < 0.5 | **no** |

Family DSR: 235 distinct trials over 17 experiments, expected max Sharpe 0.93 annualized. Paired vs the mean vote: -4.3%/yr. CPCV: 45 splits, 4/9 paths with Sharpe > 0, picks {'3of4-scaled': 30, '4of4': 15}.

| series | Sharpe | CAGR | max DD | exposure | turnover/yr | cost/yr | short |
|---|---:|---:|---:|---:|---:|---:|---:|
| 3of4 | 0.11 | 0.5% | -14.8% | 0.34 | 6.3 | 0.5% | 0.00 |
| 3of4-scaled | 0.15 | 0.8% | -11.8% | 0.32 | 5.7 | 0.5% | 0.00 |
| 4of4 | 0.12 | 0.3% | -4.7% | 0.04 | 0.9 | 0.1% | 0.00 |
| ref:V1 | 0.82 | 6.4% | -13.6% | 0.94 | 4.0 | 0.3% | 0.00 |
| ref:V2 | 0.74 | 7.0% | -14.6% | 0.81 | 5.7 | 0.5% | 0.00 |
| ref:V3 | 0.40 | 2.9% | -16.1% | 0.39 | 7.8 | 0.6% | 0.00 |
| ref:V4 | 0.27 | 2.2% | -27.8% | 0.72 | 2.5 | 0.2% | 0.00 |
| ref:mean | 0.64 | 5.1% | -11.6% | 0.86 | 7.0 | 0.6% | 0.00 |
| cmp:mean vote | 0.64 | 5.1% | -11.6% | 0.86 | 7.0 | 0.6% | 0.00 |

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
| consensus | 84 | 0.56 | 0 | — | -0.014 |
