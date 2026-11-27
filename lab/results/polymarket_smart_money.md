# Following Polymarket smart money

**The selected rule traded only 9 independent holdout events (needs 50).**

## Step 0: feasibility

7593 of 8100 drawn markets have a complete tape (93.7%), holding 96.8% of drawn volume; 29,616,132 wallet rows. Bar: 80% and 50%. Feasible.

## Development window (every row is a trial)

| skill quantile | delay | trades | markets | wallets | P&L per $1 contract | t (market) | t (date) | win | entry | ann. RoC |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.01 | 5m | 699 | 536 | 49 | -1.88c | -1.10 | -1.15 | 0.604 | 0.609 | -1.493 |
| 0.01 | 60m | 635 | 502 | 47 | -2.22c | -1.28 | -1.35 | 0.591 | 0.600 | -1.707 |
| 0.05 | 5m | 1850 | 880 | 127 | -1.86c | -1.66 | -1.85 | 0.607 | 0.613 | -1.141 |
| 0.05 | 60m | 1727 | 855 | 122 | -2.54c | -2.19 | -2.58 | 0.592 | 0.606 | -1.523 |

### Bottom quantile ('dumb money' mirror), not trials

| skill quantile | delay | trades | markets | wallets | P&L per $1 contract | t (market) | t (date) | win | entry | ann. RoC |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.01 | 5m | 1 | 1 | | | | | | | |
| 0.01 | 60m | 2 | 2 | 2 | -22.10c | -0.86 | -0.86 | 0.500 | 0.711 | -46.205 |
| 0.05 | 5m | 118 | 90 | 20 | -4.84c | -1.39 | -1.43 | 0.525 | 0.563 | -1.549 |
| 0.05 | 60m | 113 | 86 | 20 | -5.21c | -1.43 | -1.55 | 0.513 | 0.554 | -1.62 |

### No delay, not trials

| skill quantile | delay | trades | markets | wallets | P&L per $1 contract | t (market) | t (date) | win | entry | ann. RoC |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.01 | 0m | 718 | 555 | 51 | -1.09c | -0.65 | -0.66 | 0.609 | 0.606 | -0.862 |
| 0.05 | 0m | 1935 | 926 | 131 | -1.07c | -0.98 | -1.09 | 0.613 | 0.611 | -0.632 |

## Holdout (one look)

| skill quantile | delay | trades | markets | wallets | P&L per $1 contract | t (market) | t (date) | win | entry | ann. RoC |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.01 | 5m | 9 | 9 | 6 | +0.01c | 0.00 | 0.00 | 0.667 | 0.654 | 0.021 |

Mean 13-week T-bill 0.0366, cash bar 0.0566.

