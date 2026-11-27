# Execution timing study

Generated 2026-09-25T16:07:16+00:00. Code: `lab/studies/execution_timing.py`. Cost = signed price difference vs the reference fill in bp (positive = worse than the reference; buys paying more or sells receiving less), weighted by trade size, t-statistic clustered by trade day.

## Recommendation

* ETF sleeves (etf-sma-trend, etf-tsmom-ls): trade at 10:00 ET (market day orders, window 10:00-10:10; the reconciler follows). Vs the backtest open, 10:00 cost -0.5 bp (t -0.15) and 0.0 bp (t 0.01) on the sleeves' trade days; nothing between the open and 10:30 differs from the open by more than 3 bp or |t| 0.8, so the choice rests on spreads: at 10:00 every ETF quotes at its narrowest (VNQ 0.5 bp half-spread vs 2.5 bp at 09:31; GLD 0.66 vs 0.88), and the opening minutes' price discovery is over. 09:45 is equivalent (+2.7 bp, t 0.76 for sma; +0.5, t 0.58 for tsmom).
* Do not trade the ETF sleeves pre-market or after-hours. For etf-sma-trend the previous evening is significantly worse than the next open: +20.7 bp at the d-1 close (t 3.3) and +30.4 bp in the 16:05-17:00 after-hours session (t 4.0), in both 2016-2020 and 2021-2026 and for buys (+16 bp, t 2.3) and sells (+25 bp, t 2.4) alike (the trend-crossing day partly reverses overnight). Pre-market is no better than the open (+0.3 bp, t 0.1) and costs far more to cross: 2025-2026 pre-market quoted half-spreads run 8-282 bp for DBC, VNQ, EFA, EEM and LQD (0.5-1.7 bp at 10:00), and those ETFs trade 0.0-0.4% of their regular volume before 09:30. Market-on-close with a 15:45 signal would reproduce the final-close trade (100% of sma trades, 97% of tsmom) but is not cheaper (sma +20.7 bp, tsmom +3.7 bp).
* Late-day execution (12:00-close) is not better either: sma +5 to +13 bp (|t| <= 1.5), tsmom about 0. The annual stake is small (etf-sma-trend turns over ~1.8x a year, so 20 bp is ~4 bp a year), which is why the recommendation is about avoiding the bad windows, not about chasing a better one.
* Crypto sleeves: keep 00:10 UTC and trade as soon as the daily bar completes. The 00:00-01:00 VWAP is the cheapest point measured (crypto-trend-basket -4.5 bp, t -1.0; crypto-trend +0.3 bp). Waiting costs the basket steadily: +24 bp by 08:00 UTC (t 1.5), +41 bp by 12:00 (t 1.9), +52 bp at 16:00 (t 2.1) and +70 bp a full day late (t 2.5), consistent in 2021-2022 and 2023-2026. At its ~10.9x a year turnover, trading at 12:00 instead would cost ~4.5% a year. Alpaca crypto spreads do not narrow at the London or New York open (BTC 1.5 bp, alts 5-37 bp half-spread at every hour), so there is no liquidity reason to wait. Implication for the catch-up path in lab.live: a missed 00:10 session run hours later gives up tens of bp on the basket; alert on it.

## etf-sma-trend (115 trades on 76 days since 2016-01-04; 58 buys, 57 sells; mean size 16.7% of the sleeve)

| execution point | cost vs open, bp | t | 2016-2020 | 2021-2026 | 2025-2026 | share worse |
|---|---:|---:|---:|---:|---:|---:|
| close d-1 (MOC, early signal) | 20.7 | 3.26 | 33.7 | 9.1 | 17.1 | 0.61 |
| after-hours d-1 16:05-17:00 | 30.4 | 4.04 | 47.8 | 14.8 | 22.5 | 0.64 |
| pre-market 08:00-09:25 | 0.3 | 0.13 | 4.6 | -2.4 | -5.9 | 0.48 |
| pre-market 09:00-09:25 | -0.3 | -0.14 | 7.7 | -5.4 | -6.5 | 0.53 |
| open (backtest) | 0.0 |  | 0.0 | 0.0 | 0.0 | 0.00 |
| 09:31-09:45 (live now) | 0.7 | 0.33 | -1.5 | 2.7 | 4.2 | 0.48 |
| 09:45 | 2.7 | 0.76 | -1.2 | 6.2 | -1.4 | 0.56 |
| 10:00 | -0.5 | -0.15 | -2.9 | 1.6 | -2.9 | 0.54 |
| 10:30 | 0.9 | 0.18 | 0.3 | 1.4 | -0.9 | 0.46 |
| 12:00 (midday) | 5.2 | 0.67 | 8.4 | 2.3 | 9.6 | 0.47 |
| 14:00 | 13.2 | 1.45 | 19.1 | 8.0 | -2.3 | 0.50 |
| VWAP 09:30-16:00 | 7.1 | 1.10 | 8.2 | 6.1 | -3.5 | 0.51 |
| 15:45 | 10.6 | 1.13 | 4.6 | 15.8 | -8.9 | 0.51 |
| close d (MOC) | 8.7 | 0.90 | 1.2 | 15.4 | -7.2 | 0.53 |

Signal computed at 15:45 on the decision day matches the final-close trade in 115 of 115 cases (100%).

## etf-tsmom-ls (1702 trades on 505 days since 2016-01-04; 892 buys, 810 sells; mean size 5.5% of the sleeve)

| execution point | cost vs open, bp | t | 2016-2020 | 2021-2026 | 2025-2026 | share worse |
|---|---:|---:|---:|---:|---:|---:|
| close d-1 (MOC, early signal) | 3.7 | 1.48 | 8.2 | 0.6 | 5.2 | 0.51 |
| after-hours d-1 16:05-17:00 | 3.7 | 1.36 | 6.7 | 2.0 | 4.7 | 0.52 |
| pre-market 08:00-09:25 | -0.5 | -0.44 | -2.5 | 0.7 | 3.6 | 0.48 |
| pre-market 09:00-09:25 | -0.0 | -0.03 | 1.2 | -0.7 | 0.9 | 0.50 |
| open (backtest) | 0.0 |  | 0.0 | 0.0 | 0.0 | 0.00 |
| 09:31-09:45 (live now) | -0.3 | -0.61 | -0.3 | -0.4 | -0.3 | 0.48 |
| 09:45 | 0.5 | 0.58 | 0.9 | 0.2 | -0.9 | 0.49 |
| 10:00 | 0.0 | 0.01 | 0.8 | -0.5 | 1.0 | 0.48 |
| 10:30 | 0.0 | 0.02 | 1.8 | -1.2 | 4.1 | 0.48 |
| 12:00 (midday) | -0.5 | -0.29 | 4.8 | -4.2 | 4.9 | 0.48 |
| 14:00 | -0.2 | -0.11 | 9.4 | -6.7 | 6.8 | 0.48 |
| VWAP 09:30-16:00 | -0.0 | -0.00 | 5.9 | -4.0 | 5.8 | 0.49 |
| 15:45 | -0.7 | -0.28 | 7.2 | -6.0 | 9.8 | 0.48 |
| close d (MOC) | -0.7 | -0.29 | 7.4 | -6.2 | 9.7 | 0.48 |

Signal computed at 15:45 on the decision day matches the final-close trade in 1249 of 1283 cases (97%).

## Baseline: every day, every ETF, as a buy (the average intraday path)

| point | bp vs open | t |
|---|---:|---:|
| close d-1 (MOC, early signal) | -2.4 | -2.52 |
| after-hours d-1 16:05-17:00 | -2.3 | -2.41 |
| pre-market 08:00-09:25 | -0.1 | -0.51 |
| pre-market 09:00-09:25 | -0.0 | -0.01 |
| open (backtest) | 0.0 |  |
| 09:31-09:45 (live now) | -0.4 | -2.04 |
| 09:45 | -0.4 | -1.51 |
| 10:00 | -0.2 | -0.61 |
| 10:30 | 0.1 | 0.20 |
| 12:00 (midday) | 0.3 | 0.43 |
| 14:00 | 0.4 | 0.55 |
| VWAP 09:30-16:00 | -0.6 | -0.99 |
| 15:45 | 0.7 | 0.80 |
| close d (MOC) | 0.9 | 0.94 |

## Liquidity outside regular hours (2025-2026 medians)

| ETF | pre-market volume / regular | after-hours volume / regular | half-spread 04:30 | half-spread 07:00 | half-spread 08:30 | half-spread 09:15 | half-spread 09:31 | half-spread 09:45 | half-spread 10:00 | half-spread 12:00 | half-spread 15:50 | half-spread 16:30 | half-spread 18:00 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| DBC | 0.2% | 3.0% |  | 172.29 | 50.90 | 281.73 | 1.77 | 1.69 | 1.69 | 1.68 | 1.68 | 8.09 |  |
| EEM | 0.4% | 6.8% | 18.50 | 14.77 | 14.22 | 5.17 | 0.75 | 0.75 | 0.75 | 0.76 | 0.76 | 15.64 | 24.49 |
| EFA | 0.1% | 7.2% | 21.33 | 43.27 | 33.84 | 25.35 | 0.47 | 0.47 | 0.47 | 0.47 | 0.47 | 9.94 | 95.80 |
| GLD | 4.2% | 4.8% | 1.35 | 1.29 | 1.23 | 1.17 | 0.88 | 0.63 | 0.66 | 0.51 | 0.27 | 1.13 | 4.17 |
| IEF | 0.8% | 7.4% | 5.36 | 6.48 | 3.37 | 0.54 | 0.54 | 0.54 | 0.54 | 0.54 | 0.54 | 0.55 | 9.08 |
| IWM | 2.5% | 6.6% | 0.69 | 0.83 | 0.59 | 0.51 | 0.34 | 0.34 | 0.34 | 0.34 | 0.34 | 0.50 | 1.85 |
| LQD | 0.0% | 4.2% | 8.77 | 10.56 | 8.21 | 9.90 | 0.47 | 0.47 | 0.47 | 0.47 | 0.47 | 8.02 | 11.77 |
| QQQ | 4.1% | 8.3% | 0.49 | 0.52 | 0.58 | 0.42 | 0.35 | 0.42 | 0.43 | 0.25 | 0.35 | 0.32 | 0.71 |
| SPY | 2.4% | 14.7% | 0.39 | 0.33 | 0.34 | 0.27 | 0.20 | 0.13 | 0.16 | 0.13 | 0.20 | 0.23 | 0.66 |
| TLT | 5.0% | 15.7% | 1.19 | 0.61 | 0.61 | 0.61 | 0.60 | 0.60 | 0.60 | 0.61 | 0.61 | 0.61 | 3.33 |
| VNQ | 0.1% | 3.9% | 141.50 | 38.02 | 29.68 | 27.79 | 2.52 | 0.51 | 0.51 | 0.51 | 0.51 | 19.20 | 19.94 |

Spreads: median quoted NBBO half-spread in bp over the first minute after each time, on 10 sample days (2026-07-02 to 2026-09-18).

## crypto-trend (163 coin trades on 100 rebalance days, Alpaca hourly bars)

| execution point (UTC) | cost vs 00:00, bp | t | 2021-2022 | 2023-2026 | 2025-2026 |
|---|---:|---:|---:|---:|---:|
| 00:00-01:00 VWAP (live 00:10) | 0.3 | 0.05 | -2.4 | 1.0 | 14.5 |
| 01:00-02:00 | 7.3 | 0.74 | 7.3 | 7.3 | 18.7 |
| 02:00-03:00 | 7.1 | 0.61 | 18.9 | 3.8 | 13.9 |
| 04:00-05:00 | 1.0 | 0.08 | 15.4 | -3.0 | 16.5 |
| 08:00-09:00 (London open) | 15.2 | 0.85 | 13.0 | 15.8 | 42.8 |
| 12:00-13:00 | -2.7 | -0.12 | 1.0 | -3.7 | 36.0 |
| 13:00-14:00 (NY open, EDT) | -5.5 | -0.23 | -50.0 | 6.6 | 38.0 |
| 14:00-15:00 (NY open, EST) | 7.7 | 0.29 | -73.3 | 29.8 | 20.3 |
| 16:00-17:00 | 21.4 | 0.75 | -73.1 | 47.2 | 27.9 |
| 20:00-21:00 | 32.9 | 0.98 | -82.3 | 64.3 | 40.6 |
| 23:00-24:00 | 43.9 | 1.31 | -118.2 | 88.1 | 80.2 |
| next day 00:00 (a day late) | 43.8 | 1.32 | -117.6 | 87.8 | 84.3 |

## crypto-trend-basket (1410 coin trades on 265 rebalance days, Alpaca hourly bars)

| execution point (UTC) | cost vs 00:00, bp | t | 2021-2022 | 2023-2026 | 2025-2026 |
|---|---:|---:|---:|---:|---:|
| 00:00-01:00 VWAP (live 00:10) | -4.5 | -0.97 | -16.8 | 0.1 | -1.5 |
| 01:00-02:00 | -3.1 | -0.35 | -17.8 | 2.4 | -11.8 |
| 02:00-03:00 | 2.7 | 0.22 | -18.5 | 10.7 | -15.8 |
| 04:00-05:00 | 3.8 | 0.25 | -18.7 | 12.2 | -10.9 |
| 08:00-09:00 (London open) | 24.3 | 1.53 | 8.3 | 30.2 | 30.5 |
| 12:00-13:00 | 41.1 | 1.89 | 25.2 | 47.1 | 37.0 |
| 13:00-14:00 (NY open, EDT) | 29.3 | 1.22 | 11.2 | 36.1 | 42.3 |
| 14:00-15:00 (NY open, EST) | 41.0 | 1.78 | 52.5 | 36.6 | 51.2 |
| 16:00-17:00 | 52.3 | 2.11 | 81.6 | 41.3 | 42.0 |
| 20:00-21:00 | 65.7 | 2.52 | 96.6 | 54.0 | 67.3 |
| 23:00-24:00 | 69.4 | 2.40 | 99.2 | 58.1 | 79.9 |
| next day 00:00 (a day late) | 70.1 | 2.51 | 97.7 | 59.5 | 82.6 |

## Crypto quoted half-spreads by hour (bp, Alpaca venue, recent sample days)

| coin | 00:10 | 04:00 | 08:00 | 12:00 | 14:00 | 16:00 | 20:00 |
|---|---:|---:|---:|---:|---:|---:|---:|
| BTC/USD | 1.55 | 1.54 | 1.53 | 1.58 | 1.52 | 1.53 | 1.50 |
| ETH/USD | 2.75 | 1.88 | 2.59 | 1.99 | 2.35 | 2.02 | 2.28 |
| SOL/USD | 5.15 | 5.32 | 5.25 | 5.00 | 5.20 | 5.34 | 5.08 |
| DOGE/USD | 19.93 | 18.54 | 20.29 | 19.72 | 19.66 | 18.84 | 18.89 |
| LINK/USD | 10.40 | 10.88 | 11.42 | 10.97 | 10.99 | 10.89 | 10.90 |
| AVAX/USD | 35.91 | 35.84 | 35.97 | 37.59 | 34.33 | 37.07 | 37.26 |

## Caveats

* ETF prices are Alpaca SIP (consolidated) minute bars, adjusted, 2016-01 to 2026-09 (not IEX-only: IEX has no bars before ~08:00 ET and a few percent of volume). The official open/close come from Alpaca SIP daily bars; their open/close ratio matches the Yahoo series the backtests use (median difference 0 bp, 95th percentile <= 5.5 bp).
* A point price is the VWAP of the next five minute bars (a small order worked over a few minutes), not a guaranteed fill; extended-hours VWAPs come from thin volume and ignore the spread, so the quoted half-spread table is the better guide to what crossing would cost outside regular hours. Spreads are sampled on 10 recent days (first minute after each time), so they describe current conditions, not 2016.
* Trades are replayed from each sleeve's selected configuration on research (Yahoo) prices, keeping only changes of at least 0.5% of sleeve capital as lab.live does. etf-sma-trend has only 115 trades on 76 days since 2016, so its intraday differences below ~10 bp are noise. The opening auction is the backtest reference but not an available live fill on Alpaca paper (OPG orders expired on Sept 25).
* Crypto uses Alpaca hourly bars on Alpaca's own venue (2021 onward; minute bars page at ~700 rows and were impractical for 32 coins); the live 00:10 fill is proxied by the 00:00-01:00 VWAP. Thin alt coins have hours without trades (the last close is used). Results are gross of fees, which do not depend on the hour.
