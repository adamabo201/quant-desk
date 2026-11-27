# Kalshi daily-high weather markets vs free forecasts

**Verdict: no edge.** The discovery-selected rule loses money net of taker fees on the holdout. The Kalshi mid has a lower Brier score than the forecast model in 4 of 4 decision × half cells, i.e. the market already prices more information than the free forecast.

Sample: 13,912 settled markets / 2,319 events over 24 US city series, event dates 2025-04-01 to 2026-09-22; 23,266 market-decision quotes with a two-sided book. Events on every 3rd date. Discovery = dates before 2026-02-19 (842 events), holdout after (1,477 events). Forecasts: Open-Meteo Previous Runs (`previous_day2` for D-1 14:00 local, `previous_day1` for D 08:00 local; every run initialised ≥8h before the decision). Chosen forecast (lowest discovery MAE vs NWS CLI highs): {'d1_14': 'ncep_nbm_conus', 'd0_08': 'ncep_nbm_conus'}; error sd ≈ 2.56. Taker fees at 100-contract orders.

## Does the market already beat the model? (Brier, lower is better)

| decision | half | markets | model | Kalshi mid | 50/50 blend | model − mid (t, event-clustered) |
|---|---|---:|---:|---:|---:|---:|
| d0_08 | discovery | 3,889 | 0.1513 | 0.1254 | 0.1336 | +0.0260 (14.2) |
| d0_08 | holdout | 6,700 | 0.1590 | 0.1266 | 0.1359 | +0.0324 (18.76) |
| d1_14 | discovery | 4,391 | 0.1443 | 0.1304 | 0.1346 | +0.0138 (10.78) |
| d1_14 | holdout | 8,286 | 0.1383 | 0.1188 | 0.1244 | +0.0195 (16.95) |

## Trading rule

Grid: 84 rules (2 decisions × 7 edge thresholds θ × 2 price bands × 3 side filters) on discovery, plus 8 forecast/decision skill comparisons (no prices). Selected by max event-clustered t with ≥200 trades: **d1_14, θ=0.15, band=all, sides=no_only**. 0 of 84 discovery rules had positive P&L net of fees, 0 with event t ≥ 2 (Bonferroni bar ≈ 3.43); the selected rule is the least-bad by t.

| half | trades | events | days | P&L/contract ¢ | t (event) | t (date) | hit % | worst day $ | max DD $ | median spread ¢ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| discovery | 205 | 180 | 92 | -7.78 | -2.43 | -2.5 | 53.7 | -2.083 | -16.663 | 3.0 |
| holdout | 756 | 654 | 72 | -5.60 | -3.51 | -3.28 | 52.9 | -5.03 | -43.318 | 1.0 |

Liquidity at the decision times: d0_08: median spread 2.0¢, median prior-24h volume 2,414 contracts per bracket, 24% of brackets one-sided (skipped); d1_14: median spread 1.0¢, median prior-24h volume 195 contracts per bracket, 8% of brackets one-sided (skipped).

## Caveats

- Forecasts are deliberately stale: the D-1 14:00 decision uses runs initialised by D-1 00:00 local daylight time and the D 08:00 decision runs initialised by D 00:00 local daylight time (Open-Meteo `previous_dayN`, verified to be the latest run with init ≤ valid hour − 24N). A trader with the newest runs, HRRR updates and morning observations would do better; this tests only what free archived forecasts can do.
- Forecast high = max of hourly 2 m temperature over the NWS climate day (local standard time); hourly sampling under-reads the true max, which the per-city bias absorbs. Error model is Normal per city × decision, fitted on discovery-period NWS CLI highs from the IEM archive (also for cities listed on Kalshi only after the split).
- Settlement source changed from the NWS Daily Climate Report to The Weather Company in Aug 2026 (2,896 of 23,266 quotes). CLI archive vs Kalshi settled value agreement: nws_cli 1860/1862, weather_company 297/297.
- Quotes are hourly candle closes (top of book, no size); median staleness 0.0h, 90th pct 0.0h. Fills at the quoted ask/bid for 1 contract per market are assumed; no slippage, no queue.
- Fees are Kalshi taker fees 0.07·C·P·(1−P) for one 100-contract fill, rounded up as lab.kalshi.taker_fee does (to $0.0001 per fill at the time of this run); P&L is per contract with 1 contract per market assumed fillable at the quoted touch.
- Kalshi's expiration_value is blank for 157 events; P&L uses the market result, which always exists.
- Discovery (2025-04-01 to 2026-02-19) is dominated by the 7 original cities; the 17 newer cities (listed Jan–Aug 2026) are mostly holdout, so the holdout also tests transfer to new stations and a different season mix (late winter to September).
- Events are sampled on every 3rd calendar date (all cities on that date, outcome-independent) because Kalshi serves pre-cutoff candles one ticker per request under tight throttling.
- During development the full-sample forecast error summary (forecast vs settled high, no prices) was inspected once to validate the climate-day construction.
- Present-day touch depth on open KXHIGH markets: median 60.0 contracts (IQR 24.59–112.21) over 60 books.
