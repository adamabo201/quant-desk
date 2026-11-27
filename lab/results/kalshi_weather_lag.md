# Settlement lag on Kalshi daily-high weather markets (evening favourite)

**FAIL on the development window, holdout not looked at: no rule reached 200 trades and 100 city-days, and every rule lost money.**

Sample: 7674 settled markets / 1279 city-days over 7 series, event dates 2025-01-01..2025-12-31 (every 2nd date); 575 two-sided quotes at the decisions. Settlement sources in the rules text: {'nws_cli': '7482', 'other': '192'}.

Costs: the favourite side's ask + 1c and the taker fee at 100-lot rounding (lab.kalshi.fee_per_contract). Capital is locked from the decision to the market's close (about 01:00 local the next day).

## Rules on the development window (every row is a trial)

| decision (local) | favourite >= | trades | city-days | P&L/contract | t (event) | t (date) | hit | price paid | ann. RoC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 18:00 | 0.85 | 175 | 113 | -3.13c | -1.34 | -1.42 | 93.7% | 0.966 | -4769.0% |
| 18:00 | 0.95 | 66 | 51 | -1.70c | -0.57 | -0.60 | 97.0% | 0.986 | -2556.7% |
| 21:00 | 0.85 | 62 | 41 | -10.73c | -1.99 | -2.14 | 85.5% | 0.960 | -33028.4% |
| 21:00 | 0.95 | 21 | 16 | -3.48c | -0.71 | -0.71 | 95.2% | 0.986 | -10349.5% |

## Calibration at the decisions (dev, diagnostic)

| hour | mid bucket | n | mean mid | YES rate |
|---:|---|---:|---:|---:|
| 18 | (0.0, 0.02] | 33 | 0.016 | 0.061 |
| 18 | (0.02, 0.05] | 69 | 0.037 | 0.014 |
| 18 | (0.05, 0.1] | 42 | 0.073 | 0.048 |
| 18 | (0.1, 0.15] | 25 | 0.125 | 0.160 |
| 18 | (0.15, 0.5] | 72 | 0.307 | 0.375 |
| 18 | (0.5, 0.85] | 53 | 0.715 | 0.585 |
| 18 | (0.85, 0.9] | 18 | 0.878 | 1.000 |
| 18 | (0.9, 0.95] | 53 | 0.933 | 0.962 |
| 18 | (0.95, 0.98] | 51 | 0.970 | 0.980 |
| 18 | (0.98, 1.0] | 20 | 0.985 | 0.950 |
| 21 | (0.0, 0.02] | 8 | 0.018 | 0.000 |
| 21 | (0.02, 0.05] | 20 | 0.033 | 0.050 |
| 21 | (0.05, 0.1] | 11 | 0.076 | 0.091 |
| 21 | (0.1, 0.15] | 14 | 0.123 | 0.357 |
| 21 | (0.15, 0.5] | 26 | 0.316 | 0.269 |
| 21 | (0.5, 0.85] | 25 | 0.661 | 0.560 |
| 21 | (0.85, 0.9] | 8 | 0.887 | 0.875 |
| 21 | (0.9, 0.95] | 9 | 0.930 | 0.889 |
| 21 | (0.95, 0.98] | 13 | 0.969 | 1.000 |
| 21 | (0.98, 1.0] | 5 | 0.985 | 0.800 |

## Caveats

- In the evening most brackets have a one-sided book (dead brackets show no YES bid and a 1c ask), so only contested brackets carry a two-sided quote: the settlement lag is already priced at the 1c tick.
- Hourly candles: the quote is the standing book at the end of the latest candle before t (up to 6 h old); the 1c spread stress stands in for movement since then.
- The day's high is usually set by mid-afternoon but not always (fronts, warm nights); that residual risk is what the market prices and what the rule bets against.
- Brackets within a city-day are dependent: t is clustered by city-day and by date.
