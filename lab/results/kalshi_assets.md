# Kalshi stock-index, gold and oil markets vs a proxy-priced model

**Edge (t ≥ 2 by event and date): none. Clearly negative: KXINXU, KXNASDAQ100U, KXINX. Demo orders: KXWTI, KXGOLDW; shadow-only: KXINXU, KXNASDAQ100U, KXINX, KXGOLDD.** On tightly quoted contracts (spread ≤ 3c, mid 5-95c) the Kalshi mid has a lower Brier score than the model in 13 of 15 series × horizon cells: where the book is real, the market already prices what a public proxy and realized volatility know. The model's apparent Brier advantage on the hourly index series comes from wide or stale quotes an hour before the close, which cannot be traded.

Sample: 34,587 market × horizon quotes with a two-sided book on 1,203 events; hourly index series from 2026-07-20, daily/weekly series from 2025-10-01 (whatever the public API lists) to 2026-09-25. Taker fees stressed to ceil(0.07·P·(1−P)) per contract, rounded up to the cent.

## Per series

| series | verdict | decision | trades | events | days | P&L ¢/contract | t (event) | t (date) | hit % | claimed edge ¢ | model Brier | mid Brier | model − mid (t) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| KXINXU | negative | shadow | 1297 | 270 | 49 | -4.54 | -3.41 | -3.19 | 39.1 | 6.89 | 0.1209 | 0.1277 | -0.00684 (-3.94) |
| KXNASDAQ100U | negative | shadow | 3557 | 283 | 49 | -2.82 | -2.22 | -2.29 | 37.0 | 6.77 | 0.1347 | 0.138 | -0.0033 (-2.13) |
| KXINX | negative | shadow | 378 | 185 | 183 | -2.56 | -1.1 | -1.08 | 45.5 | 7.25 | 0.1188 | 0.1173 | 0.00148 (1.37) |
| KXWTI | inconclusive | demo | 718 | 130 | 117 | 2.30 | 0.96 | 0.94 | 63.9 | 10.12 | 0.126 | 0.1188 | 0.00719 (1.54) |
| KXGOLDD | inconclusive | shadow | 715 | 97 | 97 | -2.52 | -0.99 | -0.99 | 27.1 | 9.43 | 0.1036 | 0.0939 | 0.00967 (2.31) |
| KXGOLDW | inconclusive | demo | 118 | 25 | 25 | 1.77 | 0.38 | 0.38 | 29.7 | 10.56 | 0.0874 | 0.0858 | 0.0016 (0.19) |

## Brier by horizon (walk-forward window; two-sided quotes)

| series | horizon (min) | quotes | events | model | Kalshi mid | model − mid (t, event) | tight quotes: model | mid |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| KXINXU | 15 | 2,163 | 338 | 0.1222 | 0.117 | 0.00526 (3.89) | 0.1399 | 0.136 |
| KXINXU | 30 | 2,449 | 288 | 0.1168 | 0.1122 | 0.00454 (3.56) | 0.1354 | 0.1314 |
| KXINXU | 60 | 3,088 | 287 | 0.1232 | 0.1475 | -0.02433 (-6.38) | 0.0949 | 0.0936 |
| KXNASDAQ100U | 15 | 5,535 | 337 | 0.1356 | 0.1342 | 0.00137 (0.71) | 0.1479 | 0.1428 |
| KXNASDAQ100U | 30 | 6,332 | 289 | 0.1271 | 0.1253 | 0.00181 (1.13) | 0.1334 | 0.1331 |
| KXNASDAQ100U | 60 | 6,964 | 284 | 0.1409 | 0.1526 | -0.01166 (-3.58) | 0.119 | 0.1193 |
| KXINX | 60 | 854 | 243 | 0.1549 | 0.1506 | 0.00434 (1.48) | 0.1566 | 0.1471 |
| KXINX | 360 | 1,687 | 241 | 0.1082 | 0.1079 | 0.00035 (0.33) | 0.1197 | 0.1193 |
| KXINX | 1440 | 415 | 45 | 0.0874 | 0.0872 | 0.00019 (0.13) | 0.1221 | 0.118 |
| KXWTI | 60 | 709 | 135 | 0.1051 | 0.0932 | 0.01196 (1.81) | 0.1229 | 0.1045 |
| KXWTI | 1440 | 1,781 | 110 | 0.1343 | 0.1291 | 0.00529 (0.89) | 0.155 | 0.1479 |
| KXGOLDD | 60 | 599 | 98 | 0.0896 | 0.0747 | 0.01487 (1.87) | 0.1212 | 0.099 |
| KXGOLDD | 360 | 1,687 | 99 | 0.1085 | 0.1007 | 0.00782 (1.98) | 0.1428 | 0.1323 |
| KXGOLDW | 60 | 76 | 25 | 0.1034 | 0.0871 | 0.01635 (0.9) | 0.1921 | 0.1491 |
| KXGOLDW | 360 | 248 | 26 | 0.0825 | 0.0854 | -0.00292 (-0.41) | 0.1177 | 0.1264 |

## Proxy and volatility checks (no Kalshi prices involved)

| underlying | proxy | tracking error of next settlement: median / RMS bp (n) | gap minutes | chosen window (final) | realized 1d σ / implied σ (median) |
|---|---|---|---:|---|---:|
| SPX | SPY | 0.92 / 5.11 (582) | 191.1 | 1d | 0.59 |
| NDX | QQQ | 1.0 / 1.79 (337) | 207.8 | 1h | 0.63 |
| GOLD | PAXG/USD | 7.36 / 21.04 (126) | 0.0 | 1h | 0.91 |
| WTI | USO | 13.63 / 102.1 (154) | 494.2 | 1d | 0.73 |

## Fixed-window diagnostics (not used for any decision)

| series | window | trades | P&L ¢/contract | t (event) | Brier model |
|---|---|---:|---:|---:|---:|
| KXINXU | 1h | 1300 | -1.56 | -1.17 | 0.1185 |
| KXINXU | 1d | 1297 | -4.54 | -3.41 | 0.1209 |
| KXINXU | 5d | 1443 | -4.78 | -3.68 | 0.1215 |
| KXINXU | implied | 2755 | -3.55 | -5.01 | 0.1358 |
| KXNASDAQ100U | 1h | 3134 | -1.49 | -1.09 | 0.1333 |
| KXNASDAQ100U | 1d | 3829 | -3.60 | -2.93 | 0.1365 |
| KXNASDAQ100U | 5d | 4152 | -4.48 | -3.66 | 0.1375 |
| KXNASDAQ100U | implied | 6159 | -3.22 | -3.89 | 0.1475 |
| KXINX | 1h | 510 | -4.73 | -2.38 | 0.1225 |
| KXINX | 1d | 380 | -2.38 | -1.02 | 0.1187 |
| KXINX | 5d | 385 | -2.18 | -1.02 | 0.1195 |
| KXINX | implied | 703 | -1.23 | -0.9 | 0.1255 |
| KXWTI | 1h | 934 | 0.53 | 0.27 | 0.1291 |
| KXWTI | 1d | 713 | 2.34 | 0.97 | 0.1256 |
| KXWTI | 5d | 625 | 3.37 | 1.31 | 0.1248 |
| KXWTI | implied | 780 | 3.07 | 1.38 | 0.125 |
| KXGOLDD | 1h | 764 | -1.55 | -0.67 | 0.1026 |
| KXGOLDD | 1d | 688 | -4.24 | -1.73 | 0.1047 |
| KXGOLDD | 5d | 617 | -4.71 | -1.78 | 0.1043 |
| KXGOLDD | implied | 651 | -4.25 | -1.82 | 0.1045 |
| KXGOLDW | 1h | 127 | 1.25 | 0.28 | 0.0924 |
| KXGOLDW | 1d | 99 | -0.12 | -0.03 | 0.0915 |
| KXGOLDW | 5d | 107 | -0.75 | -0.16 | 0.0911 |
| KXGOLDW | implied | 88 | 0.26 | 0.06 | 0.0918 |

## Caveats

- Quotes are the close of 1-minute candles (top of book, no size); a fill of one contract at the quoted touch is assumed, no queue or slippage. Candles are sparse (they appear when something changes), so a quote can be up to 180 minutes old.
- The level is proxy × a ratio from the previous settlement; tracking errors are in the proxy table. Ex-dividend days move the ETF ratio overnight (SPY, QQQ quarterly), which the first hourly S&P/Nasdaq decision of the day absorbs.
- EUR/USD (KXEURUSD) is not modelled: Alpaca has no FX feed and FXE prints only a few IEX minute-bars a day.
- Hourly index series cover only the markets on the live settled endpoint (from 2026-07-20); older markets need one historical request per strike. The daily/weekly series go back to WINDOW_START where listed.
- The volatility window is chosen walk-forward by Brier on snapshots (no P&L); the trading rule (edge ≥ 3c after the stressed fee, 2c-98c, first qualifying horizon) is the scanner rule, not tuned here. The fixed-window table is a diagnostic and was not used for any decision.
- NYSE early closes are treated as full days by the variance clock; gold holidays are ignored.
