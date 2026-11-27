# Kalshi fills away from Polymarket: the maker side

**The dev-selected rule does not clear the holdout bar after the stressed fee and haircut.**

Sample: 1252 matched games ({'cbb': 13, 'cfb': 104, 'mlb': 298, 'nba': 263, 'nfl': 299, 'nhl': 227, 'wnba': 48}), 1249 with fills, ET dates 2025-04-01..2025-12-31; 3772696 Kalshi fills from 24h to 10 min before the start with a Polymarket minute price at most 10 min old. Gap quantiles (taker price - Polymarket): {'0.01': -0.010000000000000009, '0.05': -0.0050000000000000044, '0.25': 0.0050000000000000044, '0.5': 0.0050000000000000044, '0.75': 0.015000000000000013, '0.95': 0.015000000000000013, '0.99': 0.025000000000000022}.

Costs: the maker side price, a stressed maker fee ceil_4dp(0.0175 x 100 x P(1-P))/100 and a 1c queue haircut; weight min(count, 100) per fill. Capital is locked from the fill to start + 3h.

## Rules on the development window (every row is a trial)

| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.02 | 92279 | 1003 | -5.11c | -1.56 | -1.35 | 46.1% | +2.5c | -8534.5% |
| 0.04 | 4098 | 188 | +12.39c | 1.67 | 1.48 | 57.2% | +7.4c | +23722.2% |
| 0.06 | 1945 | 103 | +16.02c | 1.92 | 1.85 | 56.4% | +11.2c | +36105.8% |

## Diagnostics (dev, not trials)

Without the haircut:

| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.02 | 92279 | 1003 | -4.11c | -1.25 | -1.08 | 46.1% | +2.5c | -6863.5% |
| 0.04 | 4098 | 188 | +13.39c | 1.81 | 1.60 | 57.2% | +7.4c | +25636.9% |
| 0.06 | 1945 | 103 | +17.02c | 2.04 | 1.96 | 56.4% | +11.2c | +38359.3% |

Mirror (the taker paid less than Polymarket by at least the gap):

| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.02 | 6054 | 301 | -3.04c | -0.29 | -0.27 | 54.3% | -3.6c | -4589.5% |
| 0.04 | 1573 | 76 | -24.20c | -1.33 | -1.31 | 41.3% | -7.4c | -35485.7% |
| 0.06 | 831 | 43 | -33.39c | -1.68 | -1.67 | 37.1% | -9.6c | -44236.2% |

Every fill:

| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| all | 3772696 | 1249 | -1.11c | -0.92 | -0.80 | 51.9% | +0.7c | -2247.3% |

By league, gap >= 0.02:

| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| cbb | 1944 | 12 | -5.28c | -1.59 | -1.88 | 42.0% | +3.7c | -10263.7% |
| cfb | 11784 | 84 | +2.64c | 0.37 | 0.37 | 52.0% | +2.2c | +4625.6% |
| mlb | 4249 | 199 | +22.31c | 2.98 | 2.95 | 68.2% | +3.0c | +50157.3% |
| nba | 29606 | 255 | +1.39c | 0.31 | 0.28 | 53.8% | +2.6c | +1946.4% |
| nfl | 34243 | 203 | -19.92c | -3.54 | -3.21 | 32.4% | +2.5c | -37179.4% |
| nhl | 8959 | 202 | +3.30c | 0.40 | 0.39 | 52.0% | +2.7c | +5723.2% |
| wnba | 1494 | 48 | +14.45c | 2.57 | 2.59 | 66.8% | +2.7c | +19688.7% |

## Holdout (one look)

2082 games, 6127428 fills, 2026-01-01..2026-09-22; mean 13-week T-bill 3.65%, cash bar 5.65%.

| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.06 | 10592 | 282 | +0.46c | 0.19 | 0.20 | 41.0% | +11.2c | +1484.1% |

### Every rule on the holdout (diagnostic, not trials)

| gap >= | fills | games | maker P&L/contract | t (game) | t (date) | maker win | mean gap | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.02 | 166330 | 1602 | -2.42c | -1.23 | -1.22 | 44.2% | +3.3c | -4928.4% |
| 0.04 | 22020 | 453 | -0.24c | -0.12 | -0.15 | 44.0% | +7.9c | -646.8% |
| 0.06 | 10592 | 282 | +0.46c | 0.19 | 0.20 | 41.0% | +11.2c | +1484.1% |

## Caveats

- Polymarket minute prices are the venue's own price series (last trade or mid), not a quote we could hit.
- Population maker return: a new maker sits behind the queue; the 1c haircut stands in for that.
- Games are the event clusters; t is also clustered by ET date.
