# Kalshi long-horizon favourite underpricing (Page & Clemen 2013)

**The dev-selected rule does not clear the holdout bar after stressed costs.**

Data: prediction-market-analysis archive (PMA_DATA_VERSION 1, ETag "18f290309fb5d12915d667fc5ee199e4-4294"), scheduled expiries from Kalshi /historical/markets. Dev window (scheduled expiry) 2021-07-01..2024-12-31: 23723 markets, 4029 events, 697 series (47 candidates without an expiry from the API were dropped); 3597 market-horizon observations {'7': 1991, '30': 1191, '90': 415}.

Costs: entry at the favourite side's last taker price within 72 h before t, + 1c, and the taker fee ceil(0.07 P (1-P)) to the cent for one contract. P&L per contract.

## Rules on the development window (every row is a trial)

| H (days) | favourite >= | trades | events | P&L/contract | t (event) | t (date) | hit | mean price | ann. RoC |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 7 | 0.60 | 1497 | 662 | -3.26c | -3.70 | -3.50 | 83.4% | 0.85 | -223.6% |
| 7 | 0.75 | 1156 | 586 | -1.78c | -1.98 | -1.73 | 89.8% | 0.90 | -96.2% |
| 7 | 0.90 | 653 | 427 | -3.00c | -3.05 | -2.46 | 93.7% | 0.96 | -164.8% |
| 30 | 0.60 | 947 | 445 | -2.64c | -2.20 | -2.11 | 82.9% | 0.84 | -40.6% |
| 30 | 0.75 | 702 | 393 | -3.04c | -2.48 | -2.27 | 87.9% | 0.90 | -43.7% |
| 30 | 0.90 | 353 | 254 | -1.70c | -1.42 | -1.11 | 95.2% | 0.96 | -20.9% |
| 90 | 0.60 | 349 | 179 | -3.50c | -1.88 | -1.65 | 82.0% | 0.84 | -20.9% |
| 90 | 0.75 | 270 | 151 | -1.19c | -0.70 | -0.63 | 88.9% | 0.89 | -6.6% |
| 90 | 0.90 | 127 | 83 | +1.81c | 1.59 | 1.56 | 98.4% | 0.96 | +8.0% |

## Calibration on the development window (reference price vs YES rate; diagnostic)

| H (days) | bucket | n | events | mean price | YES rate |
|---:|---|---:|---:|---:|---:|
| 7 | (-0.001, 0.1] | 598 | 400 | 0.038 | 0.037 |
| 7 | (0.1, 0.2] | 204 | 184 | 0.151 | 0.128 |
| 7 | (0.2, 0.3] | 136 | 132 | 0.251 | 0.191 |
| 7 | (0.3, 0.4] | 107 | 104 | 0.352 | 0.374 |
| 7 | (0.4, 0.5] | 97 | 97 | 0.445 | 0.412 |
| 7 | (0.5, 0.6] | 117 | 111 | 0.555 | 0.521 |
| 7 | (0.6, 0.7] | 116 | 114 | 0.657 | 0.603 |
| 7 | (0.7, 0.8] | 131 | 126 | 0.759 | 0.817 |
| 7 | (0.8, 0.9] | 175 | 165 | 0.858 | 0.840 |
| 7 | (0.9, 1.0] | 310 | 222 | 0.961 | 0.961 |
| 30 | (-0.001, 0.1] | 293 | 215 | 0.039 | 0.044 |
| 30 | (0.1, 0.2] | 129 | 118 | 0.152 | 0.093 |
| 30 | (0.2, 0.3] | 94 | 89 | 0.255 | 0.266 |
| 30 | (0.3, 0.4] | 86 | 76 | 0.353 | 0.279 |
| 30 | (0.4, 0.5] | 61 | 58 | 0.451 | 0.311 |
| 30 | (0.5, 0.6] | 73 | 72 | 0.553 | 0.520 |
| 30 | (0.6, 0.7] | 94 | 93 | 0.655 | 0.649 |
| 30 | (0.7, 0.8] | 83 | 76 | 0.759 | 0.771 |
| 30 | (0.8, 0.9] | 121 | 109 | 0.856 | 0.810 |
| 30 | (0.9, 1.0] | 157 | 123 | 0.956 | 0.955 |
| 90 | (-0.001, 0.1] | 92 | 61 | 0.050 | 0.033 |
| 90 | (0.1, 0.2] | 66 | 54 | 0.158 | 0.167 |
| 90 | (0.2, 0.3] | 35 | 34 | 0.248 | 0.286 |
| 90 | (0.3, 0.4] | 25 | 25 | 0.349 | 0.400 |
| 90 | (0.4, 0.5] | 23 | 23 | 0.452 | 0.304 |
| 90 | (0.5, 0.6] | 28 | 25 | 0.546 | 0.536 |
| 90 | (0.6, 0.7] | 34 | 34 | 0.654 | 0.588 |
| 90 | (0.7, 0.8] | 29 | 28 | 0.758 | 0.621 |
| 90 | (0.8, 0.9] | 32 | 30 | 0.849 | 1.000 |
| 90 | (0.9, 1.0] | 51 | 36 | 0.952 | 1.000 |

## Holdout (one look)

{"horizon_days": 90, "min_favourite_price": 0.9, "trades": 241, "events": 122, "series": 113, "mean_pnl": -0.01884, "t_event": -1.262, "t_date": -1.32, "hit_rate": 0.9461, "mean_price": 0.9549, "mean_fee": 0.01, "roc_ann": -0.0793, "median_quote_age_h": 15.31}

## Caveats

- Trade prices, not quotes: the entry is the latest price a taker actually paid for the favourite side within 72 h before t, plus 1c; a stale print can differ from the book at t.
- Fees use today's taker formula at 1 contract, rounded up to the cent; Kalshi charged differently in 2021-2023. Capital is locked for H days; Kalshi's interest on positions is ignored.
- Markets within an event (strike ladders) are dependent: t is event-clustered and date-clustered.
- Series frequency comes from today's /series list; series missing from it are kept.
