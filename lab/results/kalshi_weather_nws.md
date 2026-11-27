# NWS point forecast vs Kalshi daily-high markets (D-1 22:00 local)

**Verdict: no edge.** The discovery-selected rule loses money on the holdout after stressed fees and a 1c spread. On Brier the Kalshi mid beats the model in both halves: the market already prices more than the NWS point forecast.

Experiment `kalshi-weather-nws-pfm`. Sample: 2,245 settled events (13,468 markets) over 23 city series, event dates 2025-04-01 to 2026-09-22 (every 3rd date); 12,035 two-sided quotes at the decision. Discovery = dates before 2026-02-19, holdout after. Forecast: the newest NWS Point Forecast Matrices for the settlement station's point, issued ≥5 min before D-1 22:00 local, as max(daytime Max, 3-hourly temperatures in the climate day) (median age 4.8h). Error model per station, fitted on 7,411 discovery station-days: median sd 2.53°F, median bias +0.22°F (CLI high − PFM forecast high).

## Does the model beat the Kalshi mid? (Brier, lower is better)

| half | quotes | subset | model | Kalshi mid | 50/50 blend | model − mid (t, event-clustered) |
|---|---:|---|---:|---:|---:|---:|
| discovery | 4,423 | all | 0.1369 | 0.1221 | 0.1265 | +0.0148 (10.73) |
| discovery | 1,642 | tight | 0.1688 | 0.1498 | 0.1560 | +0.0189 (7.66) |
| holdout | 7,612 | all | 0.1350 | 0.1165 | 0.1219 | +0.0185 (14.93) |
| holdout | 4,190 | tight | 0.1723 | 0.1499 | 0.1568 | +0.0225 (12.2) |

`tight` = spread ≤ 3c and mid 5–95c (where the mid is a real price).

## Trading rule (stressed costs: fee ceil(0.07·P·(1−P)) to the cent + 1c spread)

Grid: 12 rules (θ ∈ [0.0, 0.03, 0.05, 0.1] × sides ['both', 'yes_only', 'no_only']), all appended to `results/trials.jsonl`. Selected by max event-clustered t with ≥150 discovery trades: **θ=0.1, sides=yes_only**. 0 of 12 discovery rules had positive net P&L, 0 with event t ≥ 2 (Bonferroni bar ≈ 2.87).

| half | trades | independent events | days | hit rate | net P&L/contract ¢ | unstressed ¢ | t (event) | t (date) | Brier model / mid (traded) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| discovery | 282 | 235 | 98 | 6.0% | -6.50 | -4.96 | -5.01 | -4.62 | 0.0995 / 0.0494 |
| holdout | 761 | 621 | 72 | 6.3% | -4.63 | -3.08 | -5.42 | -5.19 | 0.0958 / 0.0569 |

## Caveats

- Forecast high = max(PFM daytime Max, 3-hourly PFM temperatures inside the climate day): the Max covers only 7am–7pm while the settlement high covers midnight to midnight local standard time. This construction was fixed after inspecting forecast-vs-CLI errors (no prices) on part of the archive, where pre-frontal midnight highs and a column-dating bug in mid-day updates showed up; per-station bias/sd absorb the rest.
- Forecast coverage: 12,418 of 12,420 station-days have a PFM Max public at the decision; median forecast age 4.9h (the afternoon issuance), 90th pct 8.7h.
- Full-window PFM skill (reported, not used for fitting): MAE 1.88°F after per-station bias, raw bias +0.16°F over 12,375 station-days.
- Quotes are hourly candle closes (top of book, no size); fills of 1 contract at the stressed price are assumed. Median quote staleness 0.0h, 90th pct 0.0h; median spread 2.0c; median prior-24h volume 822 contracts per bracket.
- The earlier study (`kalshi_weather`, no edge) already examined these market dates with model forecasts at other times, so the holdout period is not unseen data in the broad sense; this experiment's forecast, decision time and rules are new.
- Settlement moved from the NWS Daily Climate Report to The Weather Company in Aug 2026; the IEM CLI archive agreed with Kalshi's settled value on every checked event (kalshi_weather), and P&L uses Kalshi's own result.
- KXHIGHTHOU (Houston Hobby) is excluded: Hobby is not a PFM point.
