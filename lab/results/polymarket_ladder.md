# Monotonicity arbitrage on Polymarket date and threshold ladders

**Development window only; the holdout has not been looked at. Dev-selected rule: threshold ladders, quotes <= 15 min old, edge >= 2.0c: 47 confirmed pairs / 31 events, +0.53c per pair, event t 0.10; FAIL on dev: below the develop bar (net > 0 and event t >= 2), no holdout look.**

Data: 1468 of 1468 closed ladder events live in the dev window 2025-01-01..2025-12-31: 12847 adjacent pairs (338 date, 12509 threshold), 4164185 taker prints; 0 tapes unreadable. Matcher error rate (pairs whose resolution broke monotonicity): 0.3%.

Costs: the wider market's YES and the nested market's NO, each at its confirming print + 1c and the taker fee rate x P(1-P) at the larger of the market's own rate and its category's. Capital is locked to the later close. A pair is confirmed only when both legs print on the same side within 15 minutes after the decision.

## Rules on the development window (every row is a trial)

| ladder | lookback | min edge | slice | flags | unconfirmed | sets | events | net per set | t (event) | t (date) | legs | cost | hold days | median size | $/yr | ann. RoC |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| date | 15m | 0.5c |  | 63 | 50 | 13 | 9 | +9.59c | 0.43 | 0.43 | 2.0 | 0.981 | 13.9 | 10 | 527 | +766.3% |
| date | 15m | 2.0c |  | 60 | 48 | 12 | 9 | +10.84c | 0.45 | 0.45 | 2.0 | 0.975 | 15.0 | 10 | 528 | +768.6% |
| date | 60m | 0.5c |  | 160 | 137 | 23 | 12 | -2.06c | -0.10 | -0.13 | 2.0 | 0.890 | 16.0 | 17 | 411 | +522.6% |
| date | 60m | 2.0c |  | 151 | 133 | 18 | 10 | -1.71c | -0.06 | -0.09 | 2.0 | 0.850 | 15.2 | 15 | 413 | +550.9% |
| threshold | 15m | 0.5c |  | 279 | 227 | 52 | 34 | -1.99c | -0.41 | -0.42 | 2.0 | 1.058 | 10.7 | 40 | 1,103 | +1561.1% |
| threshold | 15m | 2.0c |  | 219 | 172 | 47 | 31 | +0.53c | 0.10 | 0.11 | 2.0 | 1.037 | 11.4 | 44 | 814 | +1177.7% |
| threshold | 60m | 0.5c |  | 755 | 672 | 83 | 53 | -3.99c | -1.00 | -1.09 | 2.0 | 1.100 | 8.4 | 17 | 1,113 | +1433.0% |
| threshold | 60m | 2.0c |  | 645 | 572 | 73 | 48 | -1.52c | -0.35 | -0.38 | 2.0 | 1.084 | 9.1 | 17 | 836 | +1104.0% |

## With each market's own recorded fee (diagnostic)

| ladder | lookback | min edge | slice | flags | unconfirmed | sets | events | net per set | t (event) | t (date) | legs | cost | hold days | median size | $/yr | ann. RoC |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| date | 15m | 0.5c |  | 70 | 51 | 19 | 14 | +6.35c | 0.42 | 0.42 | 2.0 | 0.989 | 15.9 | 10 | 531 | +584.4% |
| date | 15m | 2.0c |  | 65 | 51 | 14 | 10 | +9.58c | 0.46 | 0.46 | 2.0 | 0.976 | 13.0 | 10 | 541 | +805.8% |
| date | 60m | 0.5c |  | 168 | 139 | 29 | 17 | -1.07c | -0.06 | -0.09 | 2.0 | 0.907 | 16.9 | 17 | 419 | +416.5% |
| date | 60m | 2.0c |  | 162 | 139 | 23 | 12 | -0.77c | -0.04 | -0.05 | 2.0 | 0.877 | 16.1 | 13 | 430 | +558.6% |
| threshold | 15m | 0.5c |  | 346 | 283 | 63 | 40 | +1.62c | 0.37 | 0.39 | 2.0 | 1.047 | 10.4 | 35 | 1,362 | +1219.5% |
| threshold | 15m | 2.0c |  | 291 | 236 | 55 | 36 | +0.91c | 0.19 | 0.18 | 2.0 | 1.045 | 11.5 | 36 | 1,298 | +1223.2% |
| threshold | 60m | 0.5c |  | 907 | 805 | 102 | 61 | -1.54c | -0.46 | -0.51 | 2.0 | 1.084 | 8.0 | 20 | 1,199 | +641.9% |
| threshold | 60m | 2.0c |  | 784 | 696 | 88 | 55 | -1.73c | -0.45 | -0.48 | 2.0 | 1.086 | 8.8 | 15 | 1,319 | +1168.8% |

## Without slippage (diagnostic)

| ladder | lookback | min edge | slice | flags | unconfirmed | sets | events | net per set | t (event) | t (date) | legs | cost | hold days | median size | $/yr | ann. RoC |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| date | 15m | 0.5c |  | 102 | 65 | 37 | 23 | +3.58c | 0.47 | 0.47 | 2.0 | 0.991 | 9.0 | 26 | 483 | +381.2% |
| date | 15m | 2.0c |  | 66 | 51 | 15 | 11 | +10.41c | 0.54 | 0.54 | 2.0 | 0.963 | 12.6 | 17 | 544 | +802.7% |
| date | 60m | 0.5c |  | 212 | 161 | 51 | 27 | +1.51c | 0.15 | 0.21 | 2.0 | 0.946 | 11.4 | 26 | 493 | +306.1% |
| date | 60m | 2.0c |  | 164 | 139 | 25 | 14 | +0.49c | 0.02 | 0.03 | 2.0 | 0.875 | 15.1 | 18 | 435 | +562.3% |
| threshold | 15m | 0.5c |  | 492 | 405 | 87 | 58 | +1.58c | 0.43 | 0.45 | 2.0 | 1.042 | 9.2 | 36 | 1,321 | +848.5% |
| threshold | 15m | 2.0c |  | 300 | 243 | 57 | 38 | -0.18c | -0.04 | -0.04 | 2.0 | 1.037 | 10.0 | 36 | 1,270 | +1725.3% |
| threshold | 60m | 0.5c |  | 1253 | 1120 | 133 | 82 | -0.64c | -0.22 | -0.24 | 2.0 | 1.067 | 7.5 | 20 | 1,224 | +713.6% |
| threshold | 60m | 2.0c |  | 800 | 712 | 88 | 56 | -2.00c | -0.53 | -0.58 | 2.0 | 1.077 | 8.1 | 18 | 1,297 | +1618.2% |

## At the decision quotes, unconfirmed (diagnostic upper bound, not executable)

| ladder | lookback | min edge | slice | flags | unconfirmed | sets | events | net per set | t (event) | t (date) | legs | cost | hold days | median size | $/yr | ann. RoC |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| date | 15m | 0.5c |  | 42 | 0 | 42 | 11 | -26.56c | -1.07 | -1.86 | 2.0 | 0.718 | 17.8 | — | — | — |
| date | 15m | 2.0c |  | 41 | 0 | 41 | 11 | -27.24c | -1.09 | -1.89 | 2.0 | 0.711 | 18.2 | — | — | — |
| date | 60m | 0.5c |  | 105 | 0 | 105 | 16 | -36.17c | -2.03 | -3.88 | 2.0 | 0.657 | 18.0 | — | — | — |
| date | 60m | 2.0c |  | 99 | 0 | 99 | 14 | -38.41c | -2.23 | -4.15 | 2.0 | 0.637 | 18.1 | — | — | — |
| threshold | 15m | 0.5c |  | 220 | 0 | 220 | 99 | +19.42c | 8.84 | 10.74 | 2.0 | 0.856 | 24.5 | — | — | — |
| threshold | 15m | 2.0c |  | 184 | 0 | 184 | 80 | +22.72c | 10.56 | 11.54 | 2.0 | 0.827 | 27.3 | — | — | — |
| threshold | 60m | 0.5c |  | 563 | 0 | 563 | 182 | +20.96c | 12.75 | 13.75 | 2.0 | 0.842 | 25.9 | — | — | — |
| threshold | 60m | 2.0c |  | 494 | 0 | 494 | 157 | +23.45c | 15.83 | 14.67 | 2.0 | 0.820 | 28.2 | — | — | — |

## By category (dev, diagnostic)

| ladder | lookback | min edge | slice | flags | unconfirmed | sets | events | net per set | t (event) | t (date) | legs | cost | hold days | median size | $/yr | ann. RoC |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| date | 15m | 0.5c | geopolitics | — | — | 9 | 6 | -9.60c | -0.48 | -0.48 | 2.0 | 0.985 | 9.9 | 10 | -59 | -1573.3% |
| date | 15m | 0.5c | politics | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| date | 15m | 0.5c | pop-culture | — | — | 2 | 1 | +104.80c | — | — | 2.0 | 0.952 | 44.6 | 279 | 586 | +901.6% |
| date | 15m | 0.5c | weather | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| date | 15m | 2.0c | geopolitics | — | — | 8 | 6 | -10.13c | -0.45 | -0.45 | 2.0 | 0.976 | 11.1 | 10 | -57 | -1541.7% |
| date | 15m | 2.0c | politics | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| date | 15m | 2.0c | pop-culture | — | — | 2 | 1 | +104.80c | — | — | 2.0 | 0.952 | 44.6 | 279 | 586 | +901.6% |
| date | 15m | 2.0c | weather | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| date | 60m | 0.5c | geopolitics | — | — | 15 | 6 | -23.46c | -1.15 | -1.67 | 2.0 | 0.835 | 14.5 | 18 | -188 | -1616.3% |
| date | 60m | 0.5c | politics | — | — | 4 | 3 | -6.11c | -2.41 | -1.78 | 2.0 | 1.061 | 13.6 | 14 | -2 | -91.2% |
| date | 60m | 0.5c | pop-culture | — | — | 3 | 2 | +108.32c | 23.10 | 23.10 | 2.0 | 0.917 | 31.8 | 209 | 600 | +921.3% |
| date | 60m | 0.5c | weather | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| date | 60m | 2.0c | geopolitics | — | — | 13 | 6 | -27.47c | -1.28 | -1.82 | 2.0 | 0.813 | 13.5 | 10 | -187 | -1925.2% |
| date | 60m | 2.0c | politics | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| date | 60m | 2.0c | pop-culture | — | — | 3 | 2 | +108.32c | 23.10 | 23.10 | 2.0 | 0.917 | 31.8 | 209 | 600 | +921.3% |
| date | 60m | 2.0c | weather | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 0.5c | crypto | — | — | 25 | 17 | -13.93c | -2.22 | -2.25 | 2.0 | 1.179 | 1.4 | 20 | 931 | +3938.1% |
| threshold | 15m | 0.5c | economy | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 0.5c | finance | — | — | 16 | 8 | +11.56c | 1.51 | 1.50 | 2.0 | 0.947 | 11.1 | 50 | 142 | +693.7% |
| threshold | 15m | 0.5c | politics | — | — | 7 | 5 | +13.88c | 1.02 | 1.33 | 2.0 | 0.861 | 22.5 | 36 | 33 | +476.4% |
| threshold | 15m | 0.5c | pop-culture | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 0.5c | tech | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 0.5c | unknown | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 2.0c | crypto | — | — | 22 | 14 | -10.92c | -1.59 | -1.53 | 2.0 | 1.155 | 1.3 | 22 | 638 | +2666.4% |
| threshold | 15m | 2.0c | economy | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 2.0c | finance | — | — | 14 | 8 | +14.67c | 1.67 | 1.63 | 2.0 | 0.925 | 11.5 | 50 | 146 | +784.6% |
| threshold | 15m | 2.0c | politics | — | — | 7 | 5 | +13.88c | 1.02 | 1.33 | 2.0 | 0.861 | 22.5 | 36 | 33 | +476.4% |
| threshold | 15m | 2.0c | pop-culture | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 2.0c | tech | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 15m | 2.0c | unknown | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 60m | 0.5c | crypto | — | — | 49 | 32 | -11.78c | -2.75 | -2.77 | 2.0 | 1.199 | 1.2 | 11 | 920 | +3669.9% |
| threshold | 60m | 0.5c | economy | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 60m | 0.5c | finance | — | — | 19 | 10 | +7.32c | 1.09 | 1.08 | 2.0 | 0.979 | 10.0 | 50 | 140 | +674.9% |
| threshold | 60m | 0.5c | politics | — | — | 10 | 6 | +16.21c | 1.35 | 1.75 | 2.0 | 0.838 | 25.6 | 29 | 59 | +478.3% |
| threshold | 60m | 0.5c | pop-culture | — | — | 2 | 2 | -14.71c | -5.07 | -5.07 | 2.0 | 1.147 | 5.4 | 10 | -3 | -890.4% |
| threshold | 60m | 0.5c | tech | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 60m | 0.5c | unknown | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 60m | 2.0c | crypto | — | — | 42 | 28 | -9.53c | -1.97 | -1.95 | 2.0 | 1.191 | 1.2 | 11 | 636 | +2559.1% |
| threshold | 60m | 2.0c | economy | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 60m | 2.0c | finance | — | — | 16 | 9 | +11.41c | 1.42 | 1.41 | 2.0 | 0.948 | 10.8 | 50 | 145 | +770.5% |
| threshold | 60m | 2.0c | politics | — | — | 10 | 6 | +16.21c | 1.35 | 1.75 | 2.0 | 0.838 | 25.6 | 29 | 59 | +478.3% |
| threshold | 60m | 2.0c | pop-culture | — | — | 2 | 2 | -14.71c | -5.07 | -5.07 | 2.0 | 1.147 | 5.4 | 10 | -3 | -890.4% |
| threshold | 60m | 2.0c | tech | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |
| threshold | 60m | 2.0c | unknown | — | — | 1 | 1 | — | — | — | — | — | — | — | — | — |

## Caveats

- Prints are not a book: a confirming print shows the price traded, not that it was still there for us.
- The matcher reads titles; a pair it gets wrong is priced at its true resolution, so it shows as loss.
- Only events that have closed are in the universe, as every resolution study must.
