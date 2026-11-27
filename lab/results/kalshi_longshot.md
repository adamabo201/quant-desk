# Kalshi favorite–longshot study

**Verdict: no edge.** Neither the pre-declared nor the discovery-selected rule makes money net of taker fees in the holdout.

Sample: 4,826 settled binary markets (992 events, 464 series, 14 category groups), scheduled expiry 2025-04-01 to 2026-09-20; 3,047 market-horizon quotes with a two-sided book. Discovery = expiry before 2026-04-01, holdout after. Taker fees at 100-contract orders; maker columns assume free passive fills (optimistic).

## Calibration, 24h before scheduled expiry (bucket on mid)

| bucket | n | events | mid % | win % | event-cluster 95% | spread ¢ | EV buy YES @ask ¢ | EV buy NO @1-bid ¢ | EV YES maker ¢ | EV NO maker ¢ |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|
| 0-1c | 7 | 4 | 0.6 | 0.0 | 0.0–0.0 | 0.9 | -1.1 | 0.2 | -0.2 | 1.1 |
| 1-5c | 202 | 141 | 2.9 | 5.0 | 1.5–9.2 | 2.0 | 0.6 | -3.5 | 3.3 | -0.8 |
| 5-10c | 122 | 96 | 7.0 | 3.3 | 0.8–6.9 | 4.0 | -6.8 | 0.9 | -1.2 | 6.2 |
| 10-20c | 178 | 116 | 14.7 | 9.6 | 5.1–14.5 | 6.5 | -10.8 | -0.0 | -0.6 | 9.7 |
| 20-30c | 114 | 91 | 24.6 | 21.9 | 14.0–30.2 | 8.0 | -10.5 | -4.7 | 3.7 | 9.0 |
| 30-40c | 149 | 100 | 35.3 | 34.2 | 26.9–41.5 | 10.0 | -13.6 | -11.0 | 9.8 | 11.9 |
| 40-50c | 155 | 101 | 44.7 | 37.4 | 28.9–46.3 | 28.0 | -28.9 | -14.0 | 12.9 | 27.5 |
| 50-60c | 140 | 99 | 54.0 | 59.3 | 50.0–68.3 | 48.0 | -19.0 | -29.7 | 28.5 | 18.0 |
| 60-70c | 88 | 69 | 64.5 | 75.0 | 64.6–84.2 | 8.0 | -1.3 | -22.7 | 21.0 | 0.1 |
| 70-80c | 85 | 65 | 75.0 | 76.5 | 65.5–85.7 | 9.0 | -7.0 | -10.5 | 9.0 | 6.0 |
| 80-90c | 109 | 67 | 84.5 | 86.2 | 78.6–93.3 | 9.0 | -5.3 | -9.3 | 8.1 | 4.8 |
| 90-95c | 82 | 64 | 92.4 | 92.7 | 86.4–97.7 | 5.0 | -2.8 | -3.8 | 3.1 | 2.5 |
| 95-99c | 89 | 62 | 96.8 | 96.6 | 91.5–100.0 | 2.0 | -1.7 | -1.5 | 1.2 | 1.6 |
| 99-100c | 1 | 1 | 99.7 | 100.0 | 100.0–100.0 | 0.5 | 0.1 | -0.6 | 0.6 | -0.1 |

Maker columns in wide-spread buckets mostly measure the spread, not mispricing: a resting bid in a 20¢-wide book fills mainly when informed flow hits it.

| pooled region (all horizons) | n | events | mid % | win % | win − mid, event-cluster 95% | EV NO/YES taker ¢ |
|---|---:|---:|---:|---:|---|---:|
| longshots mid<20c, all spreads | 1018 | 314 | 7.9 | 5.4 | -2.5 (-4.5 to -0.1) | -0.5 |
| favorites mid>80c, all spreads | 573 | 186 | 91.3 | 93.5 | 2.2 (-2.3 to 5.5) | -1.8 |
| longshots mid<20c, spread <= 3c | 529 | 208 | 6.1 | 4.2 | -1.9 (-4.0 to 0.3) | 0.8 |
| favorites mid>80c, spread <= 3c | 239 | 111 | 93.4 | 92.9 | -0.5 (-8.2 to 4.7) | -1.6 |

## Rules

Grid: 1080 configurations (4 sides × 6 thresholds × 3 horizons × 15 category filters) evaluated on discovery; ranked by event-clustered t (≥100 trades, ≥30 events). Bonferroni |t| for that many tests ≈ 4.07.

| rule | half | trades | events | P&L/contract ¢ | t (event) | t (series) | hit % | worst event $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| primary (declared): no_on_longshot x=0.1 24h ALL | discovery | 132 | 89 | 0.6 | 0.59 | 0.57 | 98.5 | -0.991 |
| primary (declared): no_on_longshot x=0.1 24h ALL | holdout | 161 | 93 | -3.8 | -1.35 | -1.22 | 93.8 | -2.953 |
| best on discovery: no_on_longshot x=0.3 24h ALL | discovery | 264 | 127 | 2.1 | 1.64 | 1.47 | 95.1 | -0.981 |
| best on discovery: no_on_longshot x=0.3 24h ALL | holdout | 305 | 161 | -3.7 | -1.49 | -1.31 | 89.5 | -3.85 |

Stability (24h buckets): 0 bucket-side(s) show positive net taker EV with event-clustered t>=2 in discovery; 0 of them are still positive with t>=2 in holdout.

## Caveats

- Fees use each series' current fee_type/fee_multiplier; historical fee schedules may have differed. Fees are rounded up to $0.0001 per fill, matching fee_cost on verified demo fills, so fill size barely changes the per-contract fee (older cent-rounding would add up to 1¢ on 1-contract fills of cheap contracts).
- Quotes are hourly candle closes (top of book at the end of the last hour with activity), not tick data; median staleness 0.0h, 90th pct 1.0h. Candle closes carry no size.
- Maker returns assume every passive order fills at the bid with no queue or adverse selection — an upper bound.
- Horizons are measured from expected_expiration_time (set at listing) to avoid early-close look-ahead; series whose trading stops well before expiry (e.g. weather, data releases) only enter at longer horizons.
- Sampling caps each series at ~40 markets (12 per event), so high-frequency series are down-weighted relative to their share of Kalshi volume. Events within a series are not independent (series-clustered t is reported).
- Capital is locked until settlement; returns per contract ignore interest Kalshi pays on positions and the time value of money.
- Implementation: Kalshi now shards markets by exchange_index (crypto/commodities 2; baseball, tennis, basketball 3; combos 1) and has retired POST /portfolio/orders (410) for POST /portfolio/events/orders, so any execution path must handle per-shard routing; this study only reads public market data.
- Present-day touch depth for rule-eligible open markets: primary: median 28.5 contracts over 10 books; selected: median 29.0 contracts over 13 books
