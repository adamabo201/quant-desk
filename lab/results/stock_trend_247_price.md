# stock-trend-247-price

Dev window (2017-01-03..2025-12-31), 6 trials, N* = 200: the 24/7 arm Sharpe 1.37, CAGR 25.20% vs T-bill 2.36%, max DD -23.49%; minus the close arm 0.0166 bp per session, HAC t 0.093 vs 3.00; dev DSR 0.949 vs 0.9 over 152 book-family trials. Develop bar NOT MET (pair); holdout refused.

## Development trials (10 bp/side stressed)

| N | Decision price | Sharpe | CAGR | Max DD | Turnover / yr | Names held |
|---|---|---|---|---|---|---|
| 50 | close | 1.168 | 18.46% | -26.46% | 16.92 | 12.39 |
| 50 | pre_open | 1.246 | 19.94% | -26.30% | 16.84 | 12.41 |
| 100 | close | 1.177 | 19.67% | -24.62% | 11.77 | 13.07 |
| 100 | pre_open | 1.216 | 20.46% | -24.37% | 11.8 | 13.1 |
| 200 | close | 1.361 | 25.13% | -24.43% | 6.89 | 14.0 |
| 200 | pre_open | 1.37 | 25.20% | -23.49% | 7.06 | 14.0 |

Diagnostics (dev, report only, never bars; DSR and excess over T-bills are not evidence on this hindsight universe):

- 24/7 minus close by window: N 50: 0.4948 bp, t 1.766, 1457 nonzero, N 100: 0.2625 bp, t 1.003, 1199 nonzero, N 200: 0.0166 bp, t 0.093, 787 nonzero.
- The same without PLTR, MSTR, COIN, HOOD, NVDA: N 50: 0.2424 bp, t 0.85, 1338 nonzero, N 100: 0.1249 bp, t 0.526, 1070 nonzero, N 200: 0.0627 bp, t 0.331, 734 nonzero.
- Base-cost Sharpe 1.39; vs SPY's legs beta 0.7143685701634772, alpha t 3.219769060101282 (SPY CAGR 14.98%); vs equal-weight buy-and-hold of the same names beta 0.5211000014491912, alpha t 1.7988380392636725 (its CAGR 37.02%).
- No entry VWAP on 0.0043 of listed name-days; median mark age by year (minutes before 09:30): {2017: 1.0, 2018: 1.0, 2019: 1.0, 2020: 1.0, 2021: 1.0, 2022: 1.0, 2023: 1.0, 2024: 1.0, 2025: 1.0}.

| N | Year | Eligible name-days | No mark | Arms split |
|---|---|---|---|---|
| 50 | 2017 | 4518 | 0.1047 | 0.0266 |
| 50 | 2018 | 4518 | 0.0779 | 0.0312 |
| 50 | 2019 | 4536 | 0.0692 | 0.0375 |
| 50 | 2020 | 4569 | 0.0488 | 0.0407 |
| 50 | 2021 | 4980 | 0.0068 | 0.0373 |
| 50 | 2022 | 5271 | 0.007 | 0.0292 |
| 50 | 2023 | 5250 | 0.0015 | 0.0358 |
| 50 | 2024 | 5292 | 0.0 | 0.0372 |
| 50 | 2025 | 5659 | 0.0016 | 0.0414 |
| 100 | 2017 | 4518 | 0.1047 | 0.0135 |
| 100 | 2018 | 4518 | 0.0779 | 0.0332 |
| 100 | 2019 | 4536 | 0.0692 | 0.0311 |
| 100 | 2020 | 4554 | 0.049 | 0.0283 |
| 100 | 2021 | 4845 | 0.007 | 0.026 |
| 100 | 2022 | 5271 | 0.007 | 0.0197 |
| 100 | 2023 | 5250 | 0.0015 | 0.0253 |
| 100 | 2024 | 5292 | 0.0 | 0.0246 |
| 100 | 2025 | 5509 | 0.0005 | 0.0229 |
| 200 | 2017 | 4518 | 0.1047 | 0.004 |
| 200 | 2018 | 4518 | 0.0779 | 0.0164 |
| 200 | 2019 | 4536 | 0.0692 | 0.0218 |
| 200 | 2020 | 4554 | 0.049 | 0.0211 |
| 200 | 2021 | 4653 | 0.0071 | 0.0161 |
| 200 | 2022 | 5163 | 0.0072 | 0.0103 |
| 200 | 2023 | 5250 | 0.0015 | 0.0164 |
| 200 | 2024 | 5292 | 0.0 | 0.011 |
| 200 | 2025 | 5272 | 0.0 | 0.0154 |
