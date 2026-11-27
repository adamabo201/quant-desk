# Kalshi hourly BTC/ETH vs production-vol fair value: no edge

**Verdict: no edge.** The discovery-selected rule loses money on the holdout after stressed fees and a 1c spread.

Experiment `kalshi-crypto-vol-fair`. 5,605 settled events, 167,061 market × horizon rows (66,713 two-sided) closing 2026-07-27..2026-09-24; discovery dates < 2026-09-01, holdout after. Selected θ = **0.1** (max discovery event-t with ≥100 trades). Stressed: YES at ask + 1c or NO at 1 − bid + 1c, plus ceil(0.07·P·(1−P)) to the cent.

| half | trades | events | days | hit | net ¢/contract | claimed edge ¢ | t (event) | t (date) | median contracts traded in prior hour |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| discovery | 996 | 633 | 36 | 0.361 | -2.98 | 13.55 | -2.22 | -1.47 | 3915.0 |
| holdout | 638 | 314 | 24 | 0.371 | -3.21 | 13.31 | -1.95 | -1.59 | 4039.0 |

## Every θ (discovery; holdout as a diagnostic, NOT used for selection)

| θ | disc trades | disc net ¢ | disc t | holdout trades | holdout net ¢ | holdout t (event) |
|---:|---:|---:|---:|---:|---:|---:|
| 0.03 | 5437 | -2.62 | -4.65 | 3765 | -4.1 | -6.25 |
| 0.06 | 2663 | -2.9 | -3.62 | 1747 | -4.11 | -4.15 |
| 0.1 | 996 | -2.98 | -2.22 | 638 | -3.21 | -1.95 |

## Model vs Kalshi mid (Brier, two-sided quotes; lower is better)

| half/horizon | quotes | events | model | mid | model − mid (t) | tight quotes | tight model − mid (t) |
|---|---:|---:|---:|---:|---:|---:|---:|
| discovery/15 | 15,372 | 3335 | 0.106 | 0.1025 | 0.00357 (8.52) | 7,192 | 0.00519 (7.55) |
| discovery/30 | 20,559 | 3346 | 0.1084 | 0.1066 | 0.00187 (5.37) | 10,356 | 0.00291 (5.21) |
| discovery/60 | 416 | 131 | 0.0824 | 0.0902 | -0.00776 (-3.06) | 121 | -0.00737 (-1.77) |
| holdout/15 | 12,809 | 2232 | 0.1055 | 0.1036 | 0.00192 (5.18) | 6,410 | 0.00239 (3.99) |
| holdout/30 | 17,220 | 2238 | 0.1058 | 0.1031 | 0.00276 (7.63) | 9,225 | 0.00392 (7.1) |
| holdout/60 | 337 | 95 | 0.0844 | 0.0801 | 0.00433 (1.38) | 105 | 0.01146 (2.37) |

Chosen volatility windows (share of rows): {'1h': 0.968, '24h': 0.023, 'perp24h': 0.007, '6h': 0.002}. Level tracking vs Kalshi's settled value: {'60m': {'n': 5601, 'median_abs_bp': 17.5}}.

## Caveats

- The live crypto_fair scanner traded this window on demo and in the paper book (the desk brief of 2026-09-25 reported t=0.98 on 358 signals and -$151 in the paper book): the holdout is unseen by this study's rule selection only.
- Quotes are 1-minute candle closes (top of book, no size); fills of one contract at the stressed price are assumed. Earlier paper-book work found BTC often moved before a signal could be filled, which this study does not model beyond the 1c stress.
- Kalshi settles on the CF Benchmarks BRTI (a 60-second average of several exchanges); the level is the Coinbase close. The tracking row compares the decision-time level to the settled value (it mixes tracking error with the move to close).
- Only markets on the live endpoint after Kalshi's historical cutoff (2026-07-27) are covered; older markets need one request per strike.
- Strikes are the 20 nearest within 3 sigma; far strikes (1-2c or 98-99c) are excluded by both the band and the 2c..98c rule.
