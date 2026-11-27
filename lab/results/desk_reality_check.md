# Desk-level reality check (E2, #2797)

**9 PASS/INCUBATE looks checked: 3 at or below the best Sharpe expected by luck from their window's looks (crypto-trend, etf-sma-trend, etf-sma-trend-volmanaged); 7 at or below the desk-wide one (credit-spread-equity-filter, crypto-trend, crypto-trend-atr-stop, crypto-trend-basket, crypto-trend-basket-atr-stop, etf-sma-trend, etf-sma-trend-volmanaged). Report-only: no verdict, bar or cap changes.**

47 experiments with a stored holdout series, 47 looks counted (15 same-config DATA_VERSION re-looks counted once), 32 families; 5 holdouts without an equity series listed, not scored. Sharpes are over T-bills (^IRX) on the stored equity points. Hurdle = expected best Sharpe of N zero-skill trials (Bailey & López de Prado 2014); RC = White (2000), SPA = Hansen (2005) consistent p; stationary bootstrap, 5000 reps, mean block 10, seed 20261114.

## Windows

| window | looks | families | eff. N | years | sigma theory / emp. | hurdle at families | at eff. N | at looks | best | RC p | SPA p |
|---|---:|---:|---:|---:|---|---|---|---|---|---:|---:|
| 2002-01-02..2006-05-31 | 2 | 2 | 1.4 | 4.4 | 0.48 / 0.86 | 0.25 / 0.45 | 0.00 / 0.00 | 0.25 / 0.45 | etf-sma-trend-presample-replication | 0.002 | 0.001 |
| 2007-01-03..2017-12-29 | 1 | 1 | — | 11.0 | 0.30 / — | 0.00 / — | — | 0.00 / — | credit-spread-equity-filter | 0.006 | 0.010 |
| 2013-01-01..open | 2 | 2 | 1.9 | 13.7 | 0.27 / 0.13 | 0.14 / 0.07 | 0.14 / 0.07 | 0.14 / 0.07 | turn-of-month | 0.328 | 0.269 |
| 2016-01-01..open | 2 | 2 | 2.0 | 10.7 | 0.31 / 0.90 | 0.16 / 0.47 | 0.16 / 0.47 | 0.16 / 0.47 | halloween | 0.102 | 0.102 |
| 2016-07-01..2017-12-31 | 1 | 1 | — | 1.5 | 0.82 / — | 0.00 / — | — | 0.00 / — | crypto-trend-presample-replication | 0.001 | 0.000 |
| 2018-01-01..open | 26 | 20 | 5.2 | 8.7 | 0.34 / 0.38 | 0.64 / 0.72 | 0.40 / 0.45 | 0.68 / 0.77 | ibs-reversion | 0.142 | 0.144 |
| 2018-01-02..2026-10-22 | 1 | 1 | — | 8.8 | 0.34 / — | 0.00 / — | — | 0.00 / — | credit-filter-post-holdout-era | 0.143 | 0.137 |
| 2022-01-01..open | 6 | 4 | 3.8 | 4.7 | 0.46 / 0.30 | 0.48 / 0.31 | 0.48 / 0.31 | 0.60 / 0.39 | news-drift-big-names | 0.287 | 0.010 |
| 2023-01-01..2026-09-25 | 1 | 1 | — | 3.7 | 0.52 / — | 0.00 / — | — | 0.00 / — | crypto-trend-basket-voltarget | 0.080 | 0.086 |
| 2023-01-01..open | 5 | 4 | 1.8 | 3.7 | 0.52 / 0.35 | 0.54 / 0.37 | 0.27 / 0.18 | 0.62 / 0.42 | crypto-risk-regime | 0.096 | 0.129 |
| 2018-01-01..open + 2018-01-02..2026-10-22 | 27 | 21 | 5.1 | 8.7 | 0.34 / 0.38 | 0.65 / 0.72 | 0.40 / 0.45 | 0.69 / 0.76 | ibs-reversion | 0.154 | 0.180 |
| 2023-01-01..2026-09-25 + 2023-01-01..open | 6 | 4 | 1.7 | 3.7 | 0.52 / 0.33 | 0.54 / 0.35 | 0.27 / 0.17 | 0.67 / 0.43 | crypto-risk-regime | 0.098 | 0.136 |

## PASS and INCUBATE against their window

| experiment | verdict | window | Sharpe over T-bills (recorded daily) | hurdle (looks, theory) | range | desk-wide at looks | clears | Holm p |
|---|---|---|---|---:|---|---:|---|---:|
| credit-spread-equity-filter | PASS | 2007-01-03..2017-12-29 | 0.65 (0.62) | 0.00 | 0.00–0.68 | 0.68 | yes | 0.016 |
| crypto-trend | INCUBATE | 2022-01-01..open | 0.46 (—) | 0.60 | 0.31–1.04 | 1.04 | **no** | 0.636 |
| crypto-trend-atr-stop | PASS | 2022-01-01..open | 0.69 (—) | 0.60 | 0.31–1.04 | 1.04 | yes | 0.329 |
| crypto-trend-basket | INCUBATE | 2023-01-01..open | 0.86 (—) | 0.62 | 0.18–1.17 | 1.17 | yes | 0.143 |
| crypto-trend-basket-atr-stop | PASS | 2023-01-01..open | 0.93 (—) | 0.62 | 0.18–1.17 | 1.17 | yes | 0.143 |
| crypto-trend-presample-replication | INCUBATE | 2016-07-01..2017-12-31 | 2.90 (—) | 0.00 | 0.00–1.84 | 1.84 | yes | 0.000 |
| etf-sma-trend | INCUBATE | 2018-01-01..open | 0.62 (0.61) | 0.68 | 0.40–0.86 | 0.76 | **no** | 0.851 |
| etf-sma-trend-presample-replication | PASS | 2002-01-02..2006-05-31 | 1.48 (1.48) | 0.25 | 0.00–1.94 | 1.07 | yes | 0.002 |
| etf-sma-trend-volmanaged | INCUBATE | 2018-01-01..open | 0.61 (0.60) | 0.68 | 0.40–0.86 | 0.76 | **no** | 0.851 |
- perp-funding-carry (PASS): not covered, no stored holdout equity series

## Caveats

- Sharpes come from the stored equity points (about 400 per look, every 2 to 6 sessions), not the daily series; the recorded daily Sharpe over T-bills is shown beside where the results file has one.
- Cash is the ^IRX yield on the interval start x calendar days / 365, an approximation good to a few basis points a year.
- Effective N is the participation ratio of the aligned series' correlation matrix; it counts correlated looks as fewer, it is not a cluster count, and it is rounded when used as N.
- The empirical sigma includes any true dispersion of skill across looks; the theory sigma assumes none.
- A window with one look has a hurdle of 0 at N = 1; its desk-wide hurdle is the relevant one.
- Development-only trials never looked at a holdout and are not counted here; the gate deflates them in each experiment's DSR.
- Harvey & Liu (2015) is not implemented: only a secondary summary of it was read (see the toml notes).
