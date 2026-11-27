# Stale Kalshi quotes after a spot move (hourly above ladders, BTC, ETH, S&P 500, Nasdaq-100)

**FAIL on the development window, holdout not looked at: net -3.24c per contract is not > 0; event-clustered t -2.31 < 2; trade minus control -0.1694 is not > 0. Dev-selected rule k = 3, m = 1: 1094 trades / 1094 events, -3.24c per contract, event t -2.31, date t -2.01, trade minus control -0.1694.**

Experiment `kalshi-hourly-spot-lag-post-cutoff`. Development window 2026-09-17..2026-11-12 (event close, UTC date): 3,239 events, 132,799 decision minutes. Costs: the bought side's quote one minute after the signal plus 1c, and the taker fee ceil(0.07·P·(1−P)) per contract.

## Feasibility (no settlement read; a series under 100 signals at k = 2, m = 1 is dropped)

| series | events | days | signals (events) k2 m1 | per day | signal minutes per day | entry quote age median / p90 s | fresh at t+1 | kept |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| KXBTCD | 1333 | 57 | 1126 | 19.75 | 57.12 | 0.0 / 0.0 | 1.0 | yes |
| KXETHD | 1332 | 57 | 1074 | 18.84 | 52.77 | 0.0 / 0.0 | 1.0 | yes |
| KXINXU | 287 | 41 | 154 | 3.76 | 7.71 | 0.0 / 0.0 | 1.0 | yes |
| KXNASDAQ100U | 287 | 39 | 73 | 1.87 | 3.31 | 0.0 / 0.0 | 1.0 | no |

## The four rules on the development window (every row is a trial)

| k | m | trades | events | days | net ¢/contract | t (event) | t (date) | hit | price | trade − control ¢ (t, n) | bankroll ann. |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2 | 1 | 2354 | 2354 | 57 | -4.61 | -4.76 | -4.43 | 0.486 | 0.5127 | -11.04 (-12.56, 2351) | -507.00% |
| 2 | 3 | 2048 | 2048 | 57 | -4.36 | -4.24 | -3.47 | 0.494 | 0.5185 | -18.57 (-19.43, 2046) | -371.34% |
| 3 | 1 | 1094 | 1094 | 57 | -3.24 | -2.31 | -2.01 | 0.5 | 0.5133 | -16.94 (-12.19, 1094) | -106.74% |
| 3 | 3 | 817 | 817 | 57 | -5.23 | -3.24 | -2.98 | 0.486 | 0.5191 | -26.29 (-16.07, 817) | -185.57% |

Mean 13-week T-bill over the development window: 0.0404 (cash bar + 2%/yr: 0.060399999999999995); report only, the bar applies on the holdout.

## Per series (development, every rule)

| k | m | series | trades | net ¢/contract | t (event) |
|---:|---:|---|---:|---:|---:|
| 2 | 1 | KXBTCD | 1126 | -4.38 | -3.06 |
| 2 | 1 | KXETHD | 1074 | -5.55 | -3.96 |
| 2 | 1 | KXINXU | 154 | +0.36 | 0.1 |
| 2 | 3 | KXBTCD | 972 | -3.61 | -2.37 |
| 2 | 3 | KXETHD | 936 | -5.09 | -3.38 |
| 2 | 3 | KXINXU | 140 | -4.71 | -1.26 |
| 3 | 1 | KXBTCD | 544 | -3.11 | -1.53 |
| 3 | 1 | KXETHD | 506 | -3.84 | -1.91 |
| 3 | 1 | KXINXU | 44 | +2.14 | 0.31 |
| 3 | 3 | KXBTCD | 410 | -3.30 | -1.41 |
| 3 | 3 | KXETHD | 367 | -7.57 | -3.26 |
| 3 | 3 | KXINXU | 40 | -3.58 | -0.47 |

## Secondary (not trials)

| rule | entry at t | entry at t+2 | fresh t+1 quote only | without the 1c |
|---|---|---|---|---|
| k2_m1 | 2360 tr, -4.67¢, t -4.77 | 2350 tr, -4.60¢, t -4.78 | 2354 tr, -4.61¢, t -4.76 | 2351 tr, -3.62¢, t -3.74 |
| k2_m3 | 2050 tr, -4.10¢, t -3.93 | 2044 tr, -4.54¢, t -4.46 | 2048 tr, -4.36¢, t -4.24 | 2050 tr, -3.39¢, t -3.3 |
| k3_m1 | 1102 tr, -3.75¢, t -2.62 | 1089 tr, -3.41¢, t -2.46 | 1094 tr, -3.24¢, t -2.31 | 1096 tr, -2.23¢, t -1.59 |
| k3_m3 | 821 tr, -5.26¢, t -3.16 | 817 tr, -5.59¢, t -3.45 | 817 tr, -5.23¢, t -3.24 | 820 tr, -4.15¢, t -2.57 |

## Overlap with the crypto_fair and asset_fair shadow signals

| rule | share of trades on a shadow market | net ¢ there | net ¢ elsewhere | share on a shadow event |
|---|---:|---:|---:|---:|
| k2_m1 | 0.81 | -4.29 | -5.97 | 0.855 |
| k2_m3 | 0.807 | -3.50 | -7.96 | 0.846 |
| k3_m1 | 0.825 | -3.08 | -3.99 | 0.864 |
| k3_m3 | 0.826 | -4.73 | -7.62 | 0.864 |

## Caveats

- Quotes are 1-minute candle closes (top of book, no size); a 1-contract fill at the quoted touch plus 1c is assumed. Capacity is read from traded volume in the 5 minutes after entry, because candles carry no depth.
- Index ladders settle on the S&P 500 and Nasdaq-100 index values; the move is measured on SPY and QQQ IEX bars, which print only IEX trades, so a missing IEX minute removes the decisions whose 60-return window it touches.
- Crypto ladders settle on CF Benchmarks RTI averages; the move is the Coinbase close.
- The live crypto_fair and asset_fair shadows recorded signals on these series through 2026-11-12, so the holdout is pinned forward (2026-11-16..2027-01-15); the overlap table shows how many dev trades shared a market with them.
