# Kalshi event-market news drift (Hong & Stein 1999; Gil & Levitt 2007)

**FAIL on the development window, holdout not looked at: dev net -2.72c per contract is not > 0; event-clustered t -0.909 < 2.0. Development window only; the holdout has not been looked at. Dev-selected rule: J=0.10, L=1h, 240 trades / 163 events, -2.72c per contract (event t -0.909, date t -0.884, series t -0.931); vs its no-move control 53 matched, difference +9.37c (event t 1.209).**

Data: Kalshi production public tape (settled markets, hourly candles; series categories read 2026-11-15T21:47:07+00:00). Dev window (entry time) 2025-01-01..2025-12-31: 9535 series in the categories, 71000 settled markets listed, 5577 could enter (2004 events), 5577 with hourly history.

Costs: entry at the ask + 1c (YES) or 1 - bid + 1c (NO) on the candle ending one hour after the signal, and the taker fee ceil(0.07 P (1-P)) to the cent for one contract. P&L per contract, held to settlement.

## Feasibility (J = 0.10, L = 1; before any outcome)

| category | signals | markets | with candles |
|---|---:|---:|---:|
| Politics | 131 | 1227 | 1227 |
| Elections | 3 | 111 | 111 |
| Economics | 40 | 822 | 822 |
| World | 2 | 39 | 39 |
| Entertainment | 435 | 3052 | 3052 |
| Science and Technology | 24 | 257 | 257 |
| Companies | 0 | 21 | 21 |
| Health | 0 | 23 | 23 |
| Social | 4 | 21 | 21 |
| Transportation | 0 | 4 | 4 |

Dropped (< 50 signals): Companies, Economics, Elections, Health, Science and Technology, Social, Transportation, World.

Signals by month: 2025-01 76, 2025-02 85, 2025-03 68, 2025-04 66, 2025-05 31, 2025-06 46, 2025-07 44, 2025-08 38, 2025-09 37, 2025-10 54, 2025-11 41, 2025-12 53

## Rules on the development window (every row is a trial)

| J | L (h) | trades | events | P&L/contract | t (event) | t (date) | t (series) | hit | price | control matched | vs control | t (vs control) | bankroll CAGR |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.10 | 1 | 240 | 163 | -2.72c | -0.909 | -0.884 | -0.931 | 55.4% | 0.56 | 53 | +9.37c | 1.209 | -2.5% |
| 0.10 | 6 | 437 | 274 | -6.06c | -2.519 | -2.48 | -2.732 | 49.0% | 0.53 | 68 | +4.18c | 0.648 | -7.6% |
| 0.20 | 1 | 87 | 70 | +6.80c | 1.462 | 1.455 | 1.408 | 70.1% | 0.61 | 21 | -0.14c | -0.015 | +4.0% |
| 0.20 | 6 | 227 | 158 | -7.89c | -2.503 | -2.446 | -2.595 | 54.2% | 0.60 | 32 | -6.41c | -0.542 | -3.9% |

Funnel per rule (signals, no quote at entry, outside 15-85c, over the per-event cap, trades): J=0.10 L=1: {'signals': 566, 'no_entry_quote': 161, 'out_of_band': 151, 'event_cap': 14, 'trades': 240}; J=0.10 L=6: {'signals': 1048, 'out_of_band': 286, 'no_entry_quote': 266, 'event_cap': 59, 'trades': 437}; J=0.20 L=1: {'signals': 208, 'out_of_band': 67, 'no_entry_quote': 54, 'event_cap': 0, 'trades': 87}; J=0.20 L=6: {'signals': 566, 'out_of_band': 173, 'no_entry_quote': 157, 'event_cap': 9, 'trades': 227}

## Secondary (not trials)

| rule | no 1c | t | exit at bid after 24 h | t | fade mirror trades | fade P&L | t |
|---|---:|---:|---:|---:|---:|---:|---:|
| J=0.1,L=1 | -1.73c | -0.576 | -5.98c | -3.069 | 268 | -5.34c | -1.939 |
| J=0.1,L=6 | -5.07c | -2.104 | -9.35c | -6.716 | 471 | -1.54c | -0.658 |
| J=0.2,L=1 | +7.77c | 1.668 | -2.68c | -0.893 | 97 | -16.11c | -3.859 |
| J=0.2,L=6 | -6.92c | -2.192 | -11.00c | -5.118 | 258 | -0.58c | -0.193 |

### J=0.1,L=1: by category and by entry price

| group | trades | events | P&L/contract | t (event) | hit | price |
|---|---:|---:|---:|---:|---:|---:|
| Entertainment | 182 | 116 | -3.06c | -0.876 | 55.5% | 0.57 |
| Politics | 58 | 47 | -1.65c | -0.283 | 55.2% | 0.55 |
| [0.15, 0.3) | 20 | 20 | -4.35c | -0.48 | 20.0% | 0.23 |
| [0.3, 0.5) | 68 | 57 | -6.24c | -1.04 | 35.3% | 0.40 |
| [0.5, 0.7) | 77 | 67 | -3.51c | -0.639 | 57.1% | 0.59 |
| [0.7, 0.85) | 75 | 66 | +1.71c | 0.382 | 81.3% | 0.78 |

### J=0.1,L=6: by category and by entry price

| group | trades | events | P&L/contract | t (event) | hit | price |
|---|---:|---:|---:|---:|---:|---:|
| Entertainment | 324 | 191 | -9.13c | -3.239 | 46.6% | 0.54 |
| Politics | 113 | 83 | +2.74c | 0.619 | 55.8% | 0.51 |
| [0.15, 0.3) | 68 | 64 | -4.10c | -0.87 | 20.6% | 0.23 |
| [0.3, 0.5) | 123 | 104 | -3.76c | -0.783 | 37.4% | 0.39 |
| [0.5, 0.7) | 121 | 108 | -8.88c | -1.885 | 52.1% | 0.59 |
| [0.7, 0.85) | 125 | 104 | -6.66c | -1.722 | 72.8% | 0.78 |

### J=0.2,L=1: by category and by entry price

| group | trades | events | P&L/contract | t (event) | hit | price |
|---|---:|---:|---:|---:|---:|---:|
| Entertainment | 66 | 53 | +1.46c | 0.256 | 66.7% | 0.63 |
| Politics | 21 | 17 | +23.62c | 3.673 | 81.0% | 0.55 |
| [0.15, 0.3) | 6 | 6 | -24.00c | -10.733 | 0.0% | 0.22 |
| [0.3, 0.5) | 17 | 17 | +10.53c | 0.846 | 52.9% | 0.40 |
| [0.5, 0.7) | 26 | 24 | +11.19c | 1.276 | 73.1% | 0.60 |
| [0.7, 0.85) | 38 | 31 | +7.00c | 1.235 | 86.8% | 0.78 |

### J=0.2,L=6: by category and by entry price

| group | trades | events | P&L/contract | t (event) | hit | price |
|---|---:|---:|---:|---:|---:|---:|
| Entertainment | 179 | 118 | -10.14c | -2.772 | 52.0% | 0.60 |
| Politics | 48 | 40 | +0.48c | 0.079 | 62.5% | 0.60 |
| [0.15, 0.3) | 12 | 12 | -10.33c | -0.954 | 16.7% | 0.25 |
| [0.3, 0.5) | 50 | 48 | -0.26c | -0.038 | 42.0% | 0.40 |
| [0.5, 0.7) | 86 | 70 | -11.21c | -2.104 | 51.2% | 0.60 |
| [0.7, 0.85) | 79 | 66 | -8.75c | -1.762 | 70.9% | 0.78 |

## Caveats

- Candles carry no depth: the entry is the candle's closing ask (or bid) + 1c and capacity is 10% of that hour's traded volume, at most 100 contracts.
- Candles are sparse: a quote exists only on an hour whose candle exists, so moves are measured between active hours only.
- Fees use today's taker formula at 1 contract, rounded up to the cent, on every series.
- Markets within an event are dependent: t is clustered by event, entry date and series.
- Categories come from today's /series list; a series missing from it is not in the universe.
