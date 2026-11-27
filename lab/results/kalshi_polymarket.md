# Kalshi vs Polymarket on the same games

**Verdict: inconclusive.** Primary rule (first hourly crossing 24h..1h before start, edge >= 0.03 after the stressed fee): 202 trades, mean -1.5c/contract, date-clustered t=-0.52.

**Demo decision:** shadow-only (EARN_FIRST): net P&L is negative (-1.5c/contract, t=-0.52), not significant but not the "positive or not negative" result the demo needs

Sample: 3,334 settled games matched on both venues (nfl 376, cfb 132, mlb 652, nba 653, nhl 457, wnba 253, cbb 59, atp 371, wta 381), 504 game days, 2025-04-15 to 2026-09-23. Quotes: Kalshi hourly candles (bid/ask), Polymarket hourly price history. Fee: ceil(0.07·P·(1−P)) to the cent per contract.

## Where Kalshi volume is (open markets, 24h contracts)

| category | markets | 24h volume | share | ≤2 days | ≤30 days | >30 days | mean spread (5–95c) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Sports | 77,258 | 44,889,734 | 70.7% | 67% | 12% | 21% | 18.7¢ |
| Elections | 21,857 | 6,859,096 | 10.8% | 0% | 0% | 100% | 52.6¢ |
| Crypto | 3,851 | 4,423,916 | 7.0% | 88% | 5% | 8% | 11.0¢ |
| Entertainment | 10,104 | 2,277,744 | 3.6% | 2% | 52% | 46% | 42.8¢ |
| Mentions | 966 | 1,205,507 | 1.9% | 0% | 81% | 19% | 22.4¢ |
| Economics | 5,213 | 900,121 | 1.4% | 6% | 33% | 61% | 33.2¢ |
| Politics | 2,713 | 834,388 | 1.3% | 15% | 19% | 66% | 32.9¢ |
| Climate and Weather | 1,099 | 783,658 | 1.2% | 78% | 8% | 14% | 18.6¢ |
| Financials | 9,955 | 444,498 | 0.7% | 31% | 39% | 30% | 33.1¢ |
| Science and Technology | 1,167 | 416,163 | 0.7% | 0% | 63% | 37% | 35.3¢ |
| Commodities | 1,362 | 404,531 | 0.6% | 90% | 8% | 2% | 10.7¢ |
| Companies | 575 | 21,922 | 0.0% | 0% | 0% | 100% | 45.3¢ |

Share of Kalshi 24h volume in series each scanner covers: crypto_fair 4.2%, range_arb 0.4%, ai_forecast / cross_venue 0.5%, event_consensus 24.3%.

## Matcher

| series | settled games | drawn | matched | reasons |
|---|---:|---:|---:|---|
| KXNFLGAME | 408 | 408 | 376 | ok: 379, no Polymarket game: 29, no reliable start time: 3 |
| KXNCAAFGAME | 1,384 | 700 | 132 | no Polymarket game: 568, ok: 132 |
| KXMLBGAME | 4,569 | 700 | 652 | ok: 655, no Polymarket game: 45, no reliable start time: 3 |
| KXNBAGAME | 1,446 | 700 | 653 | ok: 654, no Polymarket game: 46, venues settled differently or 50/50: 1 |
| KXNHLGAME | 1,567 | 700 | 457 | ok: 457, no Polymarket game: 242, several Polymarket games fit (doubleheader?): 1 |
| KXWNBAGAME | 635 | 635 | 253 | no Polymarket game: 382, ok: 253 |
| KXNCAAMBGAME | 5,269 | 700 | 59 | no Polymarket game: 641, ok: 59 |
| KXATPMATCH | 2,105 | 700 | 371 | ok: 424, no Polymarket game: 276, no reliable start time: 53 |
| KXWTAMATCH | 2,175 | 700 | 381 | ok: 473, no reliable start time: 92, no Polymarket game: 227 |

Live check on open markets: 321 pairs matched, 0 rejected as ambiguous; precision checks in the JSON (`matcher.precision`).

## Who is closer to the outcome? (Brier, lower is better)

| horizon | league | games | Kalshi mid | Polymarket | average | Kalshi − Poly (t, date-clustered) | median |gap| | gap > 5c | median Kalshi spread |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1h | atp | 342 | 0.2220 | 0.2223 | 0.2221 | -0.00024 (-0.49) | 1.0¢ | 0% | 1.0¢ |
| 1h | cbb | 57 | 0.1646 | 0.1661 | 0.1653 | -0.00144 (-1.09) | 0.5¢ | 2% | 1.0¢ |
| 1h | cfb | 127 | 0.1487 | 0.1490 | 0.1488 | -0.00036 (-0.36) | 0.5¢ | 2% | 1.0¢ |
| 1h | mlb | 631 | 0.2439 | 0.2436 | 0.2437 | +0.00030 (1.08) | 0.0¢ | 0% | 1.0¢ |
| 1h | nba | 635 | 0.2059 | 0.2066 | 0.2062 | -0.00068 (-1.24) | 0.5¢ | 1% | 1.0¢ |
| 1h | nfl | 374 | 0.2218 | 0.2223 | 0.2220 | -0.00047 (-0.71) | 0.5¢ | 1% | 1.0¢ |
| 1h | nhl | 434 | 0.2423 | 0.2431 | 0.2427 | -0.00073 (-0.96) | 0.5¢ | 1% | 1.0¢ |
| 1h | wnba | 250 | 0.1929 | 0.1925 | 0.1926 | +0.00040 (0.39) | 1.0¢ | 1% | 1.0¢ |
| 1h | wta | 354 | 0.1969 | 0.1967 | 0.1968 | +0.00015 (0.32) | 0.5¢ | 0% | 1.0¢ |
| 1h | ALL | 3204 | 0.2169 | 0.2172 | 0.2170 | -0.00025 (-1.18) | 0.5¢ | 1% | 1.0¢ |
| 6h | atp | 338 | 0.2220 | 0.2218 | 0.2219 | +0.00014 (0.26) | 1.0¢ | 0% | 1.0¢ |
| 6h | cbb | 56 | 0.1648 | 0.1635 | 0.1641 | +0.00127 (1.02) | 0.7¢ | 0% | 1.0¢ |
| 6h | cfb | 132 | 0.1438 | 0.1428 | 0.1433 | +0.00094 (1.47) | 0.5¢ | 0% | 1.0¢ |
| 6h | mlb | 575 | 0.2440 | 0.2433 | 0.2436 | +0.00077 (1.51) | 0.4¢ | 0% | 1.0¢ |
| 6h | nba | 635 | 0.2078 | 0.2082 | 0.2079 | -0.00034 (-0.74) | 0.5¢ | 1% | 1.0¢ |
| 6h | nfl | 372 | 0.2209 | 0.2214 | 0.2211 | -0.00050 (-1.15) | 0.5¢ | 0% | 1.0¢ |
| 6h | nhl | 434 | 0.2425 | 0.2430 | 0.2426 | -0.00040 (-0.53) | 0.5¢ | 2% | 1.0¢ |
| 6h | wnba | 249 | 0.1912 | 0.1919 | 0.1915 | -0.00070 (-1.36) | 0.5¢ | 0% | 1.0¢ |
| 6h | wta | 348 | 0.1961 | 0.1965 | 0.1963 | -0.00042 (-0.91) | 1.0¢ | 0% | 1.0¢ |
| 6h | ALL | 3139 | 0.2162 | 0.2163 | 0.2162 | -0.00007 (-0.35) | 0.5¢ | 1% | 1.0¢ |
| 24h | atp | 111 | 0.2118 | 0.2088 | 0.2102 | +0.00299 (1.55) | 0.5¢ | 2% | 1.0¢ |
| 24h | cbb | 56 | 0.1583 | 0.1677 | 0.1616 | -0.00937 (-1.23) | 1.5¢ | 14% | 3.0¢ |
| 24h | cfb | 127 | 0.1454 | 0.1450 | 0.1452 | +0.00038 (0.59) | 0.5¢ | 2% | 1.0¢ |
| 24h | mlb | 342 | 0.2433 | 0.2433 | 0.2432 | -0.00001 (-0.01) | 0.5¢ | 0% | 1.0¢ |
| 24h | nba | 627 | 0.2104 | 0.2108 | 0.2105 | -0.00044 (-0.47) | 0.5¢ | 3% | 1.0¢ |
| 24h | nfl | 371 | 0.2211 | 0.2207 | 0.2209 | +0.00039 (1.0) | 0.5¢ | 0% | 1.0¢ |
| 24h | nhl | 422 | 0.2462 | 0.2464 | 0.2463 | -0.00026 (-0.51) | 0.5¢ | 1% | 1.0¢ |
| 24h | wnba | 245 | 0.1928 | 0.1906 | 0.1914 | +0.00222 (1.56) | 1.0¢ | 4% | 1.0¢ |
| 24h | wta | 103 | 0.1718 | 0.1750 | 0.1732 | -0.00321 (-1.66) | 1.0¢ | 3% | 1.0¢ |
| 24h | ALL | 2404 | 0.2150 | 0.2150 | 0.2149 | -0.00007 (-0.19) | 0.5¢ | 2% | 1.0¢ |

## Trading Kalshi toward Polymarket (edge ≥ 3c after the stressed fee, one trade per game)

| rule | league | trades | days | P&L ¢/contract | gross ¢ | fee ¢ | claimed edge ¢ | hit % | model win % | t (game) | t (date) | 95% CI (date bootstrap) ¢ | total $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| first crossing | ALL | 202 | 129 | -1.49 | 0.36 | 1.85 | 9.24 | 38.6 | 50.3 | -0.48 | -0.52 | -7.2 to 3.7 | -3.01 |
| first crossing | atp | 34 | 23 | 1.82 | 3.74 | 1.91 | 12.51 | 44.1 | 44.1 | 0.22 | 0.21 | -14.9 to 18.2 | 0.62 |
| first crossing | cbb | 16 | 15 | 2.62 | 4.31 | 1.69 | 7.77 | 43.8 | 48.9 | 0.28 | 0.33 | -11.9 to 18.4 | 0.42 |
| first crossing | cfb | 7 | 5 | 1.71 | 3.29 | 1.57 | 8.44 | 28.6 | 51.8 | 0.12 | 0.14 | -25.8 to 19.1 | 0.12 |
| first crossing | mlb | 5 | 4 | 22.20 | 24.00 | 1.80 | 10.10 | 60.0 | 51.7 | 1.07 | 1.45 | -0.2 to 55.0 | 1.11 |
| first crossing | nba | 48 | 40 | -5.38 | -3.44 | 1.94 | 6.86 | 41.7 | 51.2 | -0.86 | -0.91 | -16.5 to 6.9 | -2.58 |
| first crossing | nfl | 5 | 4 | -1.60 | 0.40 | 2.00 | 6.00 | 40.0 | 64.4 | -0.07 | -0.06 | -39.5 to 55.0 | -0.08 |
| first crossing | nhl | 20 | 11 | -13.40 | -11.40 | 2.00 | 7.43 | 30.0 | 51.3 | -1.3 | -1.76 | -27.5 to 0.6 | -2.68 |
| first crossing | wnba | 20 | 17 | 10.00 | 11.80 | 1.80 | 6.53 | 45.0 | 48.2 | 0.96 | 1.0 | -8.7 to 30.2 | 2.0 |
| first crossing | wta | 47 | 32 | -4.13 | -2.38 | 1.74 | 12.08 | 29.8 | 52.8 | -0.69 | -0.76 | -14.2 to 6.4 | -1.94 |
| H=24h | ALL | 26 | 25 | 5.65 | 7.38 | 1.73 | 7.62 | 42.3 | 48.6 | 0.81 | 0.82 | -7.6 to 19.5 | 1.47 |
| H=24h | atp | 2 | 2 | 44.00 | 46.00 | 2.00 | 3.50 | 100.0 | 59.5 | 5.5 | 5.5 | 36.0 to 52.0 | 0.88 |
| H=24h | cbb | 6 | 6 | 1.00 | 2.83 | 1.83 | 13.67 | 33.3 | 49.8 | 0.06 | 0.06 | -24.7 to 33.3 | 0.06 |
| H=24h | cfb | 2 | 2 | -8.50 | -7.50 | 1.00 | 7.00 | 0.0 | 15.5 | -1.55 | -1.55 | -14.0 to -3.0 | -0.17 |
| H=24h | mlb | 1 | 1 | 53.00 | 55.00 | 2.00 | 5.00 | 100.0 | 52.0 | None | None | 53.0 to 53.0 | 0.53 |
| H=24h | nba | 7 | 7 | 3.14 | 5.00 | 1.86 | 6.21 | 42.9 | 53.1 | 0.21 | 0.21 | -24.0 to 32.0 | 0.22 |
| H=24h | nfl | 1 | 1 | 41.00 | 43.00 | 2.00 | 3.50 | 100.0 | 62.5 | None | None | 41.0 to 41.0 | 0.41 |
| H=24h | wnba | 5 | 4 | -9.60 | -8.20 | 1.40 | 7.20 | 20.0 | 50.8 | -0.83 | -0.88 | -32.8 to 5.3 | -0.48 |
| H=24h | wta | 2 | 2 | 1.00 | 3.00 | 2.00 | 3.50 | 50.0 | 38.0 | 0.03 | 0.03 | -37.0 to 39.0 | 0.02 |
| H=6h | ALL | 11 | 10 | 15.27 | 17.18 | 1.91 | 6.36 | 54.5 | 50.4 | 1.03 | 1.15 | -10.2 to 40.1 | 1.68 |
| H=6h | nba | 5 | 5 | 17.60 | 19.60 | 2.00 | 6.80 | 60.0 | 41.2 | 0.71 | 0.71 | -25.5 to 58.4 | 0.88 |
| H=6h | nhl | 5 | 4 | 16.80 | 18.80 | 2.00 | 6.60 | 60.0 | 51.0 | 0.7 | 0.89 | -16.5 to 56.2 | 0.84 |
| H=6h | wta | 1 | 1 | -4.00 | -3.00 | 1.00 | 3.00 | 0.0 | 93.0 | None | None | -4.0 to -4.0 | -0.04 |
| H=1h | ALL | 20 | 20 | -17.50 | -15.50 | 2.00 | 6.50 | 35.0 | 48.5 | -1.76 | -1.76 | -35.5 to 2.0 | -3.5 |
| H=1h | cbb | 1 | 1 | -39.00 | -37.00 | 2.00 | 4.50 | 0.0 | 56.5 | None | None | -39.0 to -39.0 | -0.39 |
| H=1h | cfb | 2 | 2 | -4.00 | -2.00 | 2.00 | 9.75 | 50.0 | 32.8 | -0.12 | -0.12 | -36.0 to 28.0 | -0.08 |
| H=1h | nba | 8 | 8 | -21.00 | -19.00 | 2.00 | 5.62 | 37.5 | 49.9 | -1.35 | -1.35 | -46.2 to 9.2 | -1.68 |
| H=1h | nfl | 2 | 2 | -49.00 | -47.00 | 2.00 | 5.50 | 0.0 | 63.0 | -4.45 | -4.45 | -60.0 to -38.0 | -0.98 |
| H=1h | nhl | 4 | 4 | -22.50 | -20.50 | 2.00 | 5.88 | 25.0 | 49.1 | -0.83 | -0.83 | -51.0 to 32.5 | -0.9 |
| H=1h | wnba | 3 | 3 | 17.67 | 19.67 | 2.00 | 8.83 | 66.7 | 42.2 | 0.55 | 0.55 | -43.0 to 67.0 | 0.53 |

Sensitivity (reported, not used to choose anything): first_crossing_actual_fee_100_lots: 202 trades, -1.03¢, t(date) -0.36; first_crossing_first_half: 88 trades, 1.59¢, t(date) 0.4; first_crossing_second_half: 114 trades, -3.87¢, t(date) -0.95; by claimed edge: 3-5c: 87 trades, -3.56¢, t -0.81; 5-10c: 66 trades, 1.94¢, t 0.38; 10c+: 49 trades, -2.43¢, t -0.4.

## Perps

Yes. Kalshi lists perpetual futures through a separate margin API (/trade-api/v2/margin, hosts external-api.kalshi.com and external-api.demo.kalshi.co): 22 active on production (Crypto 18, Metals 4), led by BTC and ETH, and 41 on demo (also FX, equities, energy). Trading needs a separate margin account that each user must apply for (production is rolling out member by member); the perps fee schedule and funding endpoints need authentication. Our earlier perps campaign (Sept 2026, see README History) lost money after fees, and no strategy in the lab has passed on a perps venue, so nothing trades perps yet.

## Caveats

- Recall is not precision: slug lookup misses games whose Polymarket codes differ from Kalshi's (college, NHL, WNBA); the misses depend on team codes, not on prices or outcomes, so they shrink the sample without biasing it.
- Quotes are hourly: Kalshi candle closes (standing top of book, no size) and Polymarket's hourly price (its mid, or last trade when its spread is wide). Gaps that live for minutes are invisible here, and a fill at the candle ask is assumed.
- The live scanner uses Polymarket's live book (mid only when its spread <= 3c) every 5 minutes; the study cannot see historical Polymarket spreads, so it is a slightly looser reference than the scanner uses.
- Rules differ in rare cases: MLB games cancelled or moved > 2 days (Kalshi fair price, Polymarket waits), tennis walkovers (50/50 vs fair price). Games the venues settled differently or 50/50 are dropped.
- Tennis history covers only 2026-04-01 onward (listing by day); team sports from 2025-04-01.
- Sportsbook odds (The Odds API) are not in the study: historical odds need a paid plan. The scanner uses them only when ODDS_API_KEY is set.
