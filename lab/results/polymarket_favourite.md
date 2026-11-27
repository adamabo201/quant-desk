# Buying the late favourite on Polymarket

**The dev-selected rule does not clear the holdout bar after the stressed fee and slippage.**

Data: 6600 drawn markets (300 per resolution month, 2025-01..2026-10-15); dev window 2025-01-01..2025-12-31: 2494 entry prints.

Costs: the print price + 1c slippage and a stressed taker fee 0.07 x P(1-P) on every market. Capital is locked from entry to the close.

## Rules on the development window (every row is a trial)

| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 1d |  | 388 | 373 | -1.55c | -1.08 | -1.09 | 90.7% | 0.917 | 2.0 | -305.1% |
| 0.80 | 7d |  | 223 | 207 | -1.11c | -0.56 | -0.59 | 90.6% | 0.911 | 6.0 | -73.8% |
| 0.90 | 1d |  | 236 | 231 | -1.47c | -0.99 | -0.92 | 94.5% | 0.956 | 2.0 | -285.4% |
| 0.90 | 7d |  | 121 | 117 | +1.31c | 0.93 | 0.96 | 97.5% | 0.959 | 6.8 | +73.3% |
| 0.95 | 1d |  | 119 | 119 | -2.19c | -1.18 | -1.18 | 95.8% | 0.978 | 2.2 | -379.4% |
| 0.95 | 7d |  | 68 | 67 | +0.56c | 0.38 | 0.38 | 98.5% | 0.978 | 7.1 | +29.4% |

## With each market's own recorded fee (diagnostic)

| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 1d |  | 388 | 373 | -0.98c | -0.68 | -0.69 | 90.7% | 0.917 | 2.0 | -193.2% |
| 0.80 | 7d |  | 223 | 207 | -0.51c | -0.26 | -0.27 | 90.6% | 0.911 | 6.0 | -33.9% |
| 0.90 | 1d |  | 236 | 231 | -1.12c | -0.75 | -0.70 | 94.5% | 0.956 | 2.0 | -217.1% |
| 0.90 | 7d |  | 121 | 117 | +1.65c | 1.16 | 1.21 | 97.5% | 0.959 | 6.8 | +91.8% |
| 0.95 | 1d |  | 119 | 119 | -1.97c | -1.06 | -1.06 | 95.8% | 0.978 | 2.2 | -341.8% |
| 0.95 | 7d |  | 68 | 67 | +0.77c | 0.53 | 0.52 | 98.5% | 0.978 | 7.1 | +40.6% |

## Without slippage (diagnostic)

| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 1d |  | 479 | 449 | -0.84c | -0.69 | -0.69 | 91.9% | 0.922 | 2.1 | -157.7% |
| 0.80 | 7d |  | 280 | 249 | -0.55c | -0.33 | -0.35 | 91.8% | 0.918 | 6.5 | -33.0% |
| 0.90 | 1d |  | 327 | 309 | -0.91c | -0.77 | -0.72 | 95.1% | 0.957 | 2.1 | -166.3% |
| 0.90 | 7d |  | 178 | 164 | +0.84c | 0.68 | 0.69 | 97.2% | 0.961 | 7.4 | +43.0% |
| 0.95 | 1d |  | 210 | 202 | -1.57c | -1.18 | -1.18 | 96.2% | 0.976 | 2.3 | -258.8% |
| 0.95 | 7d |  | 125 | 118 | -0.19c | -0.14 | -0.14 | 97.6% | 0.976 | 7.8 | -9.1% |

## By fee type (dev, diagnostic)

| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 1d | none | 387 | 372 | -1.56c | -1.08 | -1.09 | 90.7% | 0.917 | 2.0 | -306.7% |
| 0.80 | 7d | none | 221 | 206 | -1.14c | -0.57 | -0.60 | 90.5% | 0.910 | 5.9 | -76.4% |
| 0.90 | 1d | none | 235 | 230 | -1.48c | -0.99 | -0.93 | 94.5% | 0.956 | 2.0 | -287.8% |
| 0.90 | 7d | none | 119 | 116 | +1.29c | 0.90 | 0.93 | 97.5% | 0.958 | 6.8 | +72.4% |
| 0.95 | 1d | none | 118 | 118 | -2.22c | -1.19 | -1.18 | 95.8% | 0.978 | 2.2 | -384.5% |
| 0.95 | 7d | none | 66 | 66 | +0.50c | 0.33 | 0.33 | 98.5% | 0.978 | 7.1 | +26.4% |

## By year (dev, diagnostic)

| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 1d | 2025 | 388 | 373 | -1.55c | -1.08 | -1.09 | 90.7% | 0.917 | 2.0 | -305.1% |
| 0.80 | 7d | 2025 | 223 | 207 | -1.11c | -0.56 | -0.59 | 90.6% | 0.911 | 6.0 | -73.8% |
| 0.90 | 1d | 2025 | 236 | 231 | -1.47c | -0.99 | -0.92 | 94.5% | 0.956 | 2.0 | -285.4% |
| 0.90 | 7d | 2025 | 121 | 117 | +1.31c | 0.93 | 0.96 | 97.5% | 0.959 | 6.8 | +73.3% |
| 0.95 | 1d | 2025 | 119 | 119 | -2.19c | -1.18 | -1.18 | 95.8% | 0.978 | 2.2 | -379.4% |
| 0.95 | 7d | 2025 | 68 | 67 | +0.56c | 0.38 | 0.38 | 98.5% | 0.978 | 7.1 | +29.4% |

## Holdout (one look)

Window 2026-01-01..2026-10-15: 1293 entry prints. Mean 13-week T-bill 3.68%, cash bar 5.68%.

| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 7d |  | 69 | 69 | -4.17c | -1.04 | -1.06 | 87.0% | 0.905 | 4.5 | -375.0% |

## Every rule on the holdout (diagnostic, not trials)

| favourite >= | lead | slice | trades | events | P&L per $1 contract | t (event) | t (date) | win | entry | hold days | ann. RoC |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.80 | 1d |  | 219 | 218 | -4.18c | -1.84 | -1.88 | 86.8% | 0.903 | 1.3 | -1316.3% |
| 0.80 | 7d |  | 69 | 69 | -4.17c | -1.04 | -1.06 | 87.0% | 0.905 | 4.5 | -375.0% |
| 0.90 | 1d |  | 107 | 107 | -4.29c | -1.58 | -1.59 | 91.6% | 0.955 | 1.4 | -1182.8% |
| 0.90 | 7d |  | 37 | 37 | -6.33c | -1.24 | -1.23 | 89.2% | 0.951 | 4.4 | -554.2% |
| 0.95 | 1d |  | 55 | 55 | -7.00c | -1.79 | -1.81 | 90.9% | 0.977 | 1.5 | -1741.6% |
| 0.95 | 7d |  | 17 | 17 | -3.69c | -0.63 | -0.63 | 94.1% | 0.976 | 4.8 | -284.5% |

## Caveats

- The entry print is a past taker fill, not a quote we could have hit; 1c slippage stands in for the spread.
- Polymarket pays no interest on positions, so locked capital earns nothing until the close.
