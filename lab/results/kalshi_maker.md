# Kalshi maker side against longshot takers

**The dev-selected rule does not clear the holdout bar after the stressed fee and haircut.**

Data: Kalshi public trade tape, 1460 one-minute slices over 2025-01-01..2025-12-31 (4 per UTC day, fixed seed, at most 2,000 fills each; 3 slices hit the cap): 272765 fills read, 215915 used within 7 days of scheduled expiry across 35138 markets, 17269 events, 886 series.

Costs: the maker side price, a stressed maker fee ceil_4dp(0.0175 x 100 x P(1-P))/100 on every series, and a 1c queue haircut. Weight min(count, 100) per fill. Capital is locked from the fill to the close.

## Rules on the development window (every row is a trial)

| taker price <= | segment | fills | events | maker P&L/contract | t (event) | t (date) | maker win | maker price | ann. RoC |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.10 | fast | 1962 | 780 | +1.46c | 2.16 | 2.36 | 97.0% | 0.945 | +7573.6% |
| 0.10 | slow | 18467 | 3291 | +1.58c | 3.85 | 3.92 | 98.0% | 0.953 | +955.1% |
| 0.20 | fast | 4183 | 1329 | -1.45c | -0.99 | -0.81 | 89.1% | 0.894 | -8266.0% |
| 0.20 | slow | 35803 | 4893 | +1.09c | 1.12 | 1.19 | 92.7% | 0.905 | +791.0% |
| 0.35 | fast | 7412 | 1904 | -0.95c | -0.80 | -0.66 | 82.9% | 0.826 | -6079.2% |
| 0.35 | slow | 66712 | 7477 | -0.62c | -0.49 | -0.52 | 83.1% | 0.825 | -574.4% |
| 1.00 | fast | 21565 | 3038 | -0.28c | -0.45 | -0.42 | 50.5% | 0.495 | -2990.6% |
| 1.00 | slow | 194350 | 14231 | +0.81c | 2.03 | 2.04 | 55.2% | 0.531 | +1305.8% |

## Same rules without the 1c haircut (diagnostic)

| taker price <= | segment | fills | events | maker P&L/contract | t (event) | t (date) | maker win | maker price | ann. RoC |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.10 | fast | 1962 | 780 | +2.46c | 3.64 | 3.98 | 97.0% | 0.945 | +12758.8% |
| 0.10 | slow | 18467 | 3291 | +2.58c | 6.29 | 6.40 | 98.0% | 0.953 | +1560.7% |
| 0.20 | fast | 4183 | 1329 | -0.45c | -0.31 | -0.25 | 89.1% | 0.894 | -2571.5% |
| 0.20 | slow | 35803 | 4893 | +2.09c | 2.14 | 2.28 | 92.7% | 0.905 | +1515.3% |
| 0.35 | fast | 7412 | 1904 | +0.05c | 0.04 | 0.04 | 82.9% | 0.826 | +334.0% |
| 0.35 | slow | 66712 | 7477 | +0.38c | 0.29 | 0.31 | 83.1% | 0.825 | +345.6% |
| 1.00 | fast | 21565 | 3038 | +0.72c | 1.15 | 1.07 | 50.5% | 0.495 | +7609.9% |
| 1.00 | slow | 194350 | 14231 | +1.81c | 4.53 | 4.54 | 55.2% | 0.531 | +2907.9% |

## By category, taker price <= 0.20, with haircut (dev, diagnostic)

| category | fills | events | maker P&L/contract | t (event) |
|---|---:|---:|---:|---:|
| Sports | 29894 | 3364 | +1.26c | 1.12 |
| Crypto | 3911 | 1171 | -1.24c | -0.81 |
| Climate and Weather | 2167 | 795 | -2.37c | -1.58 |
| Mentions | 1757 | 291 | +1.56c | 2.98 |
| Entertainment | 772 | 191 | -2.48c | -1.37 |
| Economics | 419 | 58 | +3.72c | 5.84 |
| Financials | 415 | 221 | -3.90c | -1.35 |
| Politics | 370 | 68 | +4.45c | 3.42 |
| Science and Technology | 147 | 22 | +3.46c | 4.85 |
| Elections | 126 | 35 | -4.26c | -1.15 |

## Holdout (one look)

Window 2026-01-01..2026-10-15: 1975120 fills read, 1582628 used, 88882 events. Mean 13-week T-bill 3.68%, cash bar 5.68%.

| taker price <= | segment | fills | events | maker P&L/contract | t (event) | t (date) | maker win | maker price | ann. RoC |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.10 | slow | 93692 | 15532 | -0.01c | -0.01 | -0.01 | 96.4% | 0.954 | -6.2% |

Maker notional in this rule, scaled from the sampled minutes: about $25,802,179 per day.

### Every rule on the holdout (diagnostic, not trials; only the selected row is the verdict)

| taker price <= | segment | fills | events | maker P&L/contract | t (event) | t (date) | maker win | maker price | ann. RoC |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.10 | fast | 90902 | 5136 | -0.45c | -0.79 | -0.78 | 96.4% | 0.958 | -3012.2% |
| 0.10 | slow | 93692 | 15532 | -0.01c | -0.01 | -0.01 | 96.4% | 0.954 | -6.2% |
| 0.20 | fast | 146755 | 7155 | -0.74c | -0.92 | -0.89 | 92.2% | 0.918 | -5174.6% |
| 0.20 | slow | 176315 | 24797 | -0.22c | -0.35 | -0.36 | 91.8% | 0.909 | -229.8% |
| 0.35 | fast | 238274 | 9961 | -0.24c | -0.27 | -0.27 | 85.6% | 0.846 | -1867.9% |
| 0.35 | slow | 307753 | 37649 | +0.26c | 0.48 | 0.48 | 85.1% | 0.836 | +350.7% |
| 1.00 | fast | 677693 | 14840 | -1.02c | -4.19 | -4.02 | 52.0% | 0.518 | -12956.2% |
| 1.00 | slow | 904935 | 74042 | -0.58c | -2.76 | -2.53 | 54.2% | 0.535 | -1420.6% |

## Caveats

- Population maker return: the tape shows what resting orders earned on average. A new maker joins the back of the queue and is filled more often when price moves through it; the 1c haircut stands in for that.
- Fills are sampled by minute, so large-volume series dominate; t is clustered by event and by date.
- The maker fee is charged on every series (most series charge makers nothing), so costs are stressed.
- Kalshi pays interest on positions; it is ignored, so the cash comparison is conservative.
