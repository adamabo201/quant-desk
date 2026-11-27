# Kalshi in-play game-winner response to a jump (Choi & Hui 2014)

**FAIL on the development window, holdout not looked at: the dev-selected rule (J = 0.15 follow_expected, 7006 trades / 7006 games, -3.45c per contract, event t -6.83, date t -7.14, control -3.59c) needs net > 0, event t >= 2 and a mean above its no-jump control.**

Experiment `lab/experiments/kalshi-inplay-scoring-response.toml` (#2630). Sample: 30323 games with two or three settled markets in 125 Sports *GAME series, closing 2025-08-01..2026-03-31 ({'2': 24385, '3': 5938} by number of markets), 30316 with 1-minute candles. Production public tape only (ADR 0026).

1-minute candle coverage by close month (feasibility, read before any outcome):

| month | games | missing | share missing |
|---|---:|---:|---:|
| 2025-08 | 825 | 0 | 0.0% |
| 2025-09 | 1027 | 1 | 0.1% |
| 2025-10 | 919 | 1 | 0.1% |
| 2025-11 | 2845 | 0 | 0.0% |
| 2025-12 | 3073 | 2 | 0.1% |
| 2026-01 | 5402 | 3 | 0.1% |
| 2026-02 | 7332 | 0 | 0.0% |
| 2026-03 | 8900 | 0 | 0.0% |

Costs: entry at the t + 1 minute standing quote plus 1c, the stressed taker fee ceil(0.07 P (1 - P)) to the cent on every series, held to settlement. Net is per contract, equal weight per trade; t is clustered on the game and on the close UTC date. The control is the same market and side at the first quiet minute (|jump| < 2c) at least 10 minutes later. The bankroll is $10,000 at capacity size (min(10% of the next 5 minutes of volume, 100) contracts), annualized by calendar days.

## The four rules on the development window (every row is a trial)

| J | arm | trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.08 | follow_expected | 12745 | 12745 | -4.25c | -10.87 | -10.58 | 70.2% | 0.726 | -3.96c (11102) | -150.2% |
| 0.08 | fade_surprising | 12674 | 12674 | -3.95c | -9.62 | -9.92 | 54.5% | 0.566 | -4.00c (11200) | -150.2% |
| 0.15 | follow_expected | 7006 | 7006 | -3.45c | -6.83 | -7.14 | 74.7% | 0.764 | -3.59c (5000) | -150.2% |
| 0.15 | fade_surprising | 7948 | 7948 | -4.29c | -8.10 | -8.92 | 45.8% | 0.482 | -4.31c (6286) | -150.2% |

Skipped jumps (no quote at entry / price outside 0.10-0.90): J=0.08 follow_expected: 2774 / 3107; J=0.08 fade_surprising: 2734 / 467; J=0.15 follow_expected: 1468 / 2136; J=0.15 fade_surprising: 1663 / 191

## Entry at t + 2 minutes (dev, not trials)

| J | arm | trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.08 | follow_expected | 12655 | 12655 | -4.24c | -10.79 | -10.18 | 70.1% | 0.725 | -3.79c (11098) | -150.2% |
| 0.08 | fade_surprising | 12545 | 12545 | -4.09c | -9.92 | -10.22 | 54.4% | 0.566 | -4.17c (11085) | -150.2% |
| 0.15 | follow_expected | 6926 | 6926 | -3.35c | -6.57 | -7.01 | 74.2% | 0.759 | -3.33c (4971) | -150.2% |
| 0.15 | fade_surprising | 7916 | 7916 | -4.11c | -7.73 | -8.23 | 46.1% | 0.483 | -3.91c (6249) | -150.2% |

## The other arm's mirror (dev, not trials)

| J | arm | trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.08 | fade_expected | 13605 | 13605 | -3.20c | -8.63 | -8.28 | 28.2% | 0.295 | -3.27c (12010) | -150.2% |
| 0.08 | follow_surprising | 12579 | 12579 | -3.79c | -9.18 | -9.37 | 44.4% | 0.463 | -3.42c (11237) | -150.2% |
| 0.15 | fade_expected | 7709 | 7709 | -3.72c | -7.91 | -8.64 | 23.7% | 0.257 | -3.48c (5620) | -150.2% |
| 0.15 | follow_surprising | 7836 | 7836 | -3.51c | -6.55 | -7.17 | 53.4% | 0.550 | -3.03c (6234) | -150.2% |

## The same rules without the 1c (dev, not trials)

| J | arm | trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.08 | follow_expected | 13027 | 13027 | -3.27c | -8.51 | -8.30 | 70.7% | 0.721 | -3.00c (11371) | -150.2% |
| 0.08 | fade_surprising | 12653 | 12653 | -2.94c | -7.14 | -7.37 | 54.8% | 0.559 | -3.01c (11208) | -150.2% |
| 0.15 | follow_expected | 7223 | 7223 | -2.47c | -4.99 | -5.19 | 75.2% | 0.759 | -2.58c (5173) | -150.2% |
| 0.15 | fade_surprising | 7914 | 7914 | -3.28c | -6.16 | -6.74 | 46.0% | 0.473 | -3.33c (6270) | -150.2% |

## Two-way and three-way games apart (dev, not trials)

| ways | J | arm | trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2 | 0.08 | follow_expected | 10560 | 10560 | -4.66c | -10.73 | -10.67 | 69.4% | 0.722 | -4.31c (9347) | -150.2% |
| 3 | 0.08 | follow_expected | 2185 | 2185 | -2.28c | -2.56 | -2.78 | 74.0% | 0.746 | -2.07c (1755) | -73.2% |
| 2 | 0.08 | fade_surprising | 10364 | 10364 | -4.15c | -9.09 | -9.72 | 57.3% | 0.596 | -4.24c (9308) | -150.2% |
| 3 | 0.08 | fade_surprising | 2310 | 2310 | -3.07c | -3.26 | -3.53 | 41.8% | 0.430 | -2.80c (1892) | -74.0% |
| 2 | 0.15 | follow_expected | 5223 | 5223 | -3.66c | -6.23 | -6.17 | 74.6% | 0.766 | -3.87c (3484) | -150.2% |
| 3 | 0.15 | follow_expected | 1783 | 1783 | -2.85c | -2.86 | -2.84 | 74.8% | 0.760 | -2.93c (1516) | -68.6% |
| 2 | 0.15 | fade_surprising | 5909 | 5909 | -4.69c | -7.55 | -8.68 | 47.9% | 0.507 | -4.93c (4628) | -150.2% |
| 3 | 0.15 | fade_surprising | 2039 | 2039 | -3.16c | -3.10 | -3.33 | 39.7% | 0.409 | -2.59c (1658) | -75.0% |

## By sport, >= 20 trades (dev, not trials)

| sport | J | arm | trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseball | 0.08 | follow_expected | 1161 | 1161 | -5.72c | -4.29 | -4.22 | 68.3% | 0.722 | -4.60c (1058) | -72.8% |
| Basketball | 0.08 | follow_expected | 6398 | 6398 | -4.56c | -8.15 | -8.31 | 69.3% | 0.721 | -4.19c (5671) | -150.2% |
| Esports | 0.08 | follow_expected | 1003 | 1003 | -4.44c | -3.24 | -3.55 | 68.6% | 0.713 | -3.90c (728) | -44.4% |
| Football | 0.08 | follow_expected | 860 | 860 | -4.62c | -3.04 | -2.88 | 69.3% | 0.721 | -4.57c (821) | -58.1% |
| Hockey | 0.08 | follow_expected | 1132 | 1132 | -4.47c | -3.39 | -3.37 | 71.5% | 0.741 | -4.81c (1064) | -77.2% |
| Soccer | 0.08 | follow_expected | 2182 | 2182 | -2.25c | -2.53 | -2.75 | 74.0% | 0.746 | -2.05c (1752) | -72.0% |
| Baseball | 0.08 | fade_surprising | 1087 | 1087 | -4.02c | -2.78 | -2.62 | 51.4% | 0.535 | -4.11c (1019) | -51.9% |
| Basketball | 0.08 | fade_surprising | 6359 | 6359 | -3.63c | -6.28 | -6.97 | 60.0% | 0.617 | -3.53c (5713) | -150.2% |
| Esports | 0.08 | fade_surprising | 1000 | 1000 | -4.58c | -3.13 | -2.79 | 53.9% | 0.566 | -6.79c (749) | -44.4% |
| Football | 0.08 | fade_surprising | 833 | 833 | -3.58c | -2.22 | -2.19 | 60.3% | 0.619 | -3.85c (793) | -39.4% |
| Hockey | 0.08 | fade_surprising | 1075 | 1075 | -7.52c | -5.25 | -5.51 | 48.7% | 0.543 | -7.01c (1029) | -118.9% |
| Soccer | 0.08 | fade_surprising | 2306 | 2306 | -3.05c | -3.23 | -3.47 | 41.8% | 0.430 | -2.76c (1888) | -73.4% |
| Baseball | 0.15 | follow_expected | 611 | 611 | -5.29c | -3.00 | -2.90 | 73.5% | 0.771 | -5.17c (506) | -43.0% |
| Basketball | 0.15 | follow_expected | 3064 | 3064 | -3.33c | -4.38 | -4.34 | 75.0% | 0.766 | -3.91c (1792) | -137.2% |
| Esports | 0.15 | follow_expected | 358 | 358 | -3.46c | -1.53 | -1.52 | 72.6% | 0.744 | -0.56c (171) | -7.1% |
| Football | 0.15 | follow_expected | 378 | 378 | -4.27c | -1.91 | -2.21 | 74.6% | 0.772 | -4.07c (284) | -23.5% |
| Hockey | 0.15 | follow_expected | 811 | 811 | -3.35c | -2.25 | -2.19 | 75.2% | 0.768 | -3.47c (730) | -42.7% |
| Soccer | 0.15 | follow_expected | 1782 | 1782 | -2.87c | -2.88 | -2.85 | 74.8% | 0.760 | -2.93c (1516) | -68.9% |
| Baseball | 0.15 | fade_surprising | 666 | 666 | -6.49c | -3.54 | -3.44 | 42.0% | 0.466 | -6.26c (603) | -55.0% |
| Basketball | 0.15 | fade_surprising | 3481 | 3481 | -4.37c | -5.39 | -6.13 | 49.3% | 0.517 | -4.44c (2554) | -150.2% |
| Esports | 0.15 | fade_surprising | 417 | 417 | -3.90c | -1.70 | -1.84 | 46.5% | 0.485 | -4.25c (230) | -17.5% |
| Football | 0.15 | fade_surprising | 448 | 448 | -0.58c | -0.25 | -0.24 | 54.0% | 0.526 | -2.01c (379) | -10.0% |
| Hockey | 0.15 | fade_surprising | 894 | 894 | -7.04c | -4.41 | -4.73 | 44.6% | 0.497 | -6.97c (862) | -93.4% |
| Soccer | 0.15 | fade_surprising | 2038 | 2038 | -3.15c | -3.09 | -3.31 | 39.7% | 0.409 | -2.57c (1657) | -74.6% |

## By league, >= 50 trades (dev, not trials)

| league | J | arm | trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| KXALEAGUEGAME | 0.08 | follow_expected | 57 | 57 | -2.95c | -0.51 | -0.52 | 73.7% | 0.750 | -6.58c (45) | -2.7% |
| KXBRASILEIROGAME | 0.08 | follow_expected | 56 | 56 | -5.79c | -0.96 | -1.01 | 69.6% | 0.737 | -7.96c (49) | -3.5% |
| KXBUNDESLIGAGAME | 0.08 | follow_expected | 120 | 120 | +2.77c | 0.78 | 0.68 | 78.3% | 0.739 | +0.41c (94) | +4.3% |
| KXCBAGAME | 0.08 | follow_expected | 156 | 156 | -8.69c | -2.42 | -2.60 | 65.4% | 0.723 | -5.69c (124) | -15.4% |
| KXCODGAME | 0.08 | follow_expected | 56 | 56 | -8.73c | -1.49 | -1.36 | 66.1% | 0.731 | -11.12c (34) | -5.1% |
| KXCS2GAME | 0.08 | follow_expected | 488 | 488 | -3.56c | -1.81 | -2.05 | 68.9% | 0.706 | -4.31c (371) | -17.0% |
| KXDOTA2GAME | 0.08 | follow_expected | 97 | 97 | -1.55c | -0.37 | -0.36 | 71.1% | 0.708 | +1.82c (66) | -0.9% |
| KXEFLCHAMPIONSHIPGAME | 0.08 | follow_expected | 137 | 137 | +0.53c | 0.15 | 0.16 | 78.1% | 0.759 | +0.99c (116) | +1.5% |
| KXEPLGAME | 0.08 | follow_expected | 171 | 171 | -6.29c | -1.75 | -1.70 | 70.2% | 0.748 | -5.60c (142) | -16.7% |
| KXEREDIVISIEGAME | 0.08 | follow_expected | 79 | 79 | -12.08c | -2.33 | -2.62 | 64.6% | 0.749 | -15.74c (62) | -9.2% |
| KXEUROCUPGAME | 0.08 | follow_expected | 53 | 53 | -7.57c | -1.22 | -0.97 | 66.0% | 0.719 | -1.33c (42) | -4.6% |
| KXEUROLEAGUEGAME | 0.08 | follow_expected | 195 | 195 | -10.68c | -3.17 | -3.45 | 62.6% | 0.714 | -11.87c (164) | -28.7% |
| KXJBLEAGUEGAME | 0.08 | follow_expected | 68 | 68 | -7.91c | -1.37 | -1.54 | 64.7% | 0.709 | -3.73c (44) | -7.4% |
| KXKBLGAME | 0.08 | follow_expected | 75 | 75 | -1.76c | -0.35 | -0.35 | 72.0% | 0.720 | -0.89c (62) | -0.8% |
| KXLALIGAGAME | 0.08 | follow_expected | 121 | 121 | -3.64c | -0.93 | -0.93 | 72.7% | 0.747 | -3.34c (101) | -4.8% |
| KXLIGAMXGAME | 0.08 | follow_expected | 57 | 57 | -2.44c | -0.47 | -0.48 | 73.7% | 0.746 | -3.80c (45) | -1.1% |
| KXLIGAPORTUGALGAME | 0.08 | follow_expected | 56 | 56 | -5.91c | -1.05 | -1.01 | 73.2% | 0.775 | -3.23c (39) | -2.3% |
| KXLIGUE1GAME | 0.08 | follow_expected | 94 | 94 | +0.45c | 0.10 | 0.11 | 77.7% | 0.756 | +4.62c (73) | -3.3% |
| KXLOLGAME | 0.08 | follow_expected | 175 | 175 | -7.01c | -2.09 | -1.94 | 68.0% | 0.733 | -2.46c (122) | -12.6% |
| KXMLBGAME | 0.08 | follow_expected | 841 | 841 | -6.07c | -3.88 | -3.61 | 68.1% | 0.723 | -5.63c (798) | -61.2% |
| KXMLBSTGAME | 0.08 | follow_expected | 287 | 287 | -6.05c | -2.24 | -2.94 | 67.2% | 0.715 | -2.15c (234) | -14.4% |
| KXMLSGAME | 0.08 | follow_expected | 88 | 88 | +2.83c | 0.69 | 0.62 | 78.4% | 0.739 | +2.71c (78) | +2.8% |
| KXNBAGAME | 0.08 | follow_expected | 967 | 967 | -3.86c | -2.65 | -2.86 | 69.6% | 0.716 | -4.18c (910) | -54.6% |
| KXNBLGAME | 0.08 | follow_expected | 66 | 66 | -10.06c | -1.83 | -1.84 | 62.1% | 0.704 | -11.61c (54) | -10.0% |
| KXNCAAFGAME | 0.08 | follow_expected | 575 | 575 | -5.20c | -2.81 | -2.73 | 69.0% | 0.724 | -5.44c (545) | -45.2% |
| KXNCAAMBGAME | 0.08 | follow_expected | 3622 | 3622 | -4.00c | -5.40 | -5.75 | 70.0% | 0.721 | -4.02c (3350) | -150.2% |
| KXNCAAWBGAME | 0.08 | follow_expected | 878 | 878 | -4.78c | -3.21 | -3.19 | 69.4% | 0.724 | -4.18c (678) | -40.9% |
| KXNFLGAME | 0.08 | follow_expected | 278 | 278 | -3.82c | -1.40 | -1.42 | 69.4% | 0.714 | -3.24c (271) | -14.4% |
| KXNHLGAME | 0.08 | follow_expected | 1114 | 1114 | -4.44c | -3.34 | -3.30 | 71.5% | 0.741 | -4.73c (1054) | -75.3% |
| KXSAUDIPLGAME | 0.08 | follow_expected | 81 | 81 | -2.16c | -0.49 | -0.46 | 76.5% | 0.772 | -2.11c (63) | -2.8% |
| KXSERIEAGAME | 0.08 | follow_expected | 131 | 131 | +3.55c | 1.13 | 1.17 | 82.4% | 0.773 | +3.84c (108) | +3.9% |
| KXSUPERLIGGAME | 0.08 | follow_expected | 62 | 62 | -0.27c | -0.06 | -0.05 | 72.6% | 0.712 | +6.30c (50) | -1.2% |
| KXUCLGAME | 0.08 | follow_expected | 96 | 96 | -4.29c | -0.99 | -1.03 | 72.9% | 0.756 | -2.97c (79) | -6.1% |
| KXUELGAME | 0.08 | follow_expected | 62 | 62 | +8.13c | 2.10 | 1.78 | 85.5% | 0.757 | +8.45c (49) | +7.3% |
| KXVALORANTGAME | 0.08 | follow_expected | 137 | 137 | -2.32c | -0.64 | -0.69 | 71.5% | 0.721 | -6.62c (103) | -1.6% |
| KXWNBAGAME | 0.08 | follow_expected | 107 | 107 | +1.00c | 0.24 | 0.27 | 75.7% | 0.729 | +4.47c (99) | +1.6% |
| KXALEAGUEGAME | 0.08 | fade_surprising | 51 | 51 | +4.20c | 0.61 | 0.66 | 51.0% | 0.449 | +3.95c (42) | +1.5% |
| KXARGPREMDIVGAME | 0.08 | fade_surprising | 60 | 60 | -0.38c | -0.07 | -0.07 | 36.7% | 0.352 | -0.55c (49) | +2.3% |
| KXBELGIANPLGAME | 0.08 | fade_surprising | 52 | 52 | -2.31c | -0.34 | -0.36 | 44.2% | 0.447 | +0.67c (42) | -2.5% |
| KXBRASILEIROGAME | 0.08 | fade_surprising | 62 | 62 | +6.18c | 1.12 | 1.07 | 53.2% | 0.452 | +3.75c (52) | +6.9% |
| KXBUNDESLIGAGAME | 0.08 | fade_surprising | 123 | 123 | -4.04c | -1.00 | -0.99 | 40.7% | 0.428 | -1.27c (99) | -6.0% |
| KXCBAGAME | 0.08 | fade_surprising | 164 | 164 | -5.54c | -1.62 | -1.61 | 52.4% | 0.561 | -5.56c (134) | -12.3% |
| KXCODGAME | 0.08 | fade_surprising | 51 | 51 | -2.49c | -0.38 | -0.40 | 54.9% | 0.555 | -8.69c (39) | -2.3% |
| KXCS2GAME | 0.08 | fade_surprising | 487 | 487 | -4.38c | -2.10 | -2.10 | 55.6% | 0.581 | -5.29c (389) | -25.5% |
| KXDOTA2GAME | 0.08 | fade_surprising | 100 | 100 | -5.74c | -1.20 | -1.20 | 49.0% | 0.528 | -9.19c (73) | -1.9% |
| KXEFLCHAMPIONSHIPGAME | 0.08 | fade_surprising | 174 | 174 | -10.83c | -3.50 | -3.73 | 32.2% | 0.411 | -8.61c (140) | -22.8% |
| KXEPLGAME | 0.08 | fade_surprising | 179 | 179 | -5.71c | -1.62 | -1.71 | 41.3% | 0.452 | -5.89c (151) | -15.3% |
| KXEREDIVISIEGAME | 0.08 | fade_surprising | 87 | 87 | -6.22c | -1.26 | -1.48 | 37.9% | 0.423 | -4.58c (64) | -6.1% |
| KXEUROCUPGAME | 0.08 | fade_surprising | 54 | 54 | -5.17c | -0.81 | -1.01 | 61.1% | 0.644 | -5.47c (43) | -2.9% |
| KXEUROLEAGUEGAME | 0.08 | fade_surprising | 182 | 182 | -6.77c | -1.88 | -1.71 | 56.6% | 0.614 | -7.56c (167) | -19.0% |
| KXJBLEAGUEGAME | 0.08 | fade_surprising | 86 | 86 | -15.00c | -3.10 | -2.82 | 40.7% | 0.538 | -10.49c (59) | -17.6% |
| KXKBLGAME | 0.08 | fade_surprising | 73 | 73 | -10.14c | -1.95 | -2.03 | 49.3% | 0.575 | -11.32c (62) | -9.9% |
| KXLALIGAGAME | 0.08 | fade_surprising | 147 | 147 | -1.31c | -0.34 | -0.35 | 44.2% | 0.437 | -3.80c (128) | -2.3% |
| KXLIGAMXGAME | 0.08 | fade_surprising | 54 | 54 | -4.96c | -0.85 | -0.86 | 40.7% | 0.439 | -8.66c (44) | -4.2% |
| KXLIGAPORTUGALGAME | 0.08 | fade_surprising | 58 | 58 | -9.57c | -1.65 | -1.91 | 31.0% | 0.389 | -6.59c (44) | -8.9% |
| KXLIGUE1GAME | 0.08 | fade_surprising | 98 | 98 | -0.65c | -0.14 | -0.13 | 43.9% | 0.427 | +1.68c (78) | -2.1% |
| KXLOLGAME | 0.08 | fade_surprising | 185 | 185 | -3.44c | -1.00 | -1.02 | 54.1% | 0.557 | -8.66c (123) | -6.0% |
| KXMLBGAME | 0.08 | fade_surprising | 756 | 756 | -4.24c | -2.41 | -2.53 | 52.9% | 0.552 | -4.08c (735) | -40.1% |
| KXMLBSTGAME | 0.08 | fade_surprising | 288 | 288 | -3.18c | -1.15 | -0.90 | 47.6% | 0.488 | -3.93c (251) | -7.5% |
| KXMLSGAME | 0.08 | fade_surprising | 84 | 84 | -6.60c | -1.34 | -1.63 | 40.5% | 0.452 | -6.21c (73) | -5.1% |
| KXNBAGAME | 0.08 | fade_surprising | 918 | 918 | -4.34c | -2.78 | -2.89 | 60.1% | 0.625 | -4.80c (867) | -57.9% |
| KXNBLGAME | 0.08 | fade_surprising | 69 | 69 | -2.22c | -0.40 | -0.38 | 58.0% | 0.583 | -1.97c (61) | -3.1% |
| KXNCAAFGAME | 0.08 | fade_surprising | 559 | 559 | -3.12c | -1.60 | -1.63 | 61.0% | 0.622 | -3.41c (534) | -21.6% |
| KXNCAAMBGAME | 0.08 | fade_surprising | 3509 | 3509 | -3.34c | -4.28 | -4.96 | 61.6% | 0.631 | -3.07c (3291) | -150.2% |
| KXNCAAWBGAME | 0.08 | fade_surprising | 967 | 967 | -2.49c | -1.73 | -1.79 | 59.2% | 0.598 | -2.56c (768) | -30.0% |
| KXNFLGAME | 0.08 | fade_surprising | 268 | 268 | -4.40c | -1.52 | -1.52 | 59.0% | 0.614 | -4.75c (255) | -16.8% |
| KXNHLGAME | 0.08 | fade_surprising | 1052 | 1052 | -7.79c | -5.37 | -5.73 | 48.8% | 0.546 | -7.37c (1011) | -118.9% |
| KXSAUDIPLGAME | 0.08 | fade_surprising | 66 | 66 | +2.36c | 0.44 | 0.48 | 54.5% | 0.503 | +0.86c (56) | +3.0% |
| KXSERIEAGAME | 0.08 | fade_surprising | 142 | 142 | -4.58c | -1.17 | -1.26 | 38.7% | 0.415 | -5.91c (115) | -6.8% |
| KXSUPERLIGGAME | 0.08 | fade_surprising | 60 | 60 | +3.32c | 0.57 | 0.63 | 45.0% | 0.398 | -0.47c (51) | +4.7% |
| KXUCLGAME | 0.08 | fade_surprising | 95 | 95 | -7.31c | -1.50 | -1.60 | 42.1% | 0.475 | -4.11c (82) | -9.0% |
| KXUELGAME | 0.08 | fade_surprising | 58 | 58 | -3.24c | -0.60 | -0.37 | 44.8% | 0.463 | -4.27c (49) | -3.0% |
| KXVALORANTGAME | 0.08 | fade_surprising | 132 | 132 | -4.42c | -1.11 | -1.19 | 55.3% | 0.578 | -6.77c (95) | -1.0% |
| KXWNBAGAME | 0.08 | fade_surprising | 102 | 102 | -1.53c | -0.33 | -0.32 | 58.8% | 0.585 | -1.79c (95) | -1.9% |
| KXBUNDESLIGAGAME | 0.15 | follow_expected | 101 | 101 | +2.63c | 0.68 | 0.58 | 79.2% | 0.748 | +1.99c (86) | +3.4% |
| KXCBAGAME | 0.15 | follow_expected | 58 | 58 | -0.05c | -0.01 | -0.01 | 75.9% | 0.743 | +5.73c (22) | -0.2% |
| KXCS2GAME | 0.15 | follow_expected | 184 | 184 | -4.48c | -1.42 | -1.35 | 71.2% | 0.739 | -0.87c (82) | -4.4% |
| KXEFLCHAMPIONSHIPGAME | 0.15 | follow_expected | 130 | 130 | -0.59c | -0.16 | -0.18 | 76.9% | 0.758 | +0.38c (113) | -1.1% |
| KXEPLGAME | 0.15 | follow_expected | 135 | 135 | -9.73c | -2.45 | -2.46 | 68.9% | 0.770 | -9.47c (116) | -19.9% |
| KXEREDIVISIEGAME | 0.15 | follow_expected | 69 | 69 | -12.49c | -2.18 | -2.50 | 65.2% | 0.760 | -14.96c (57) | -7.6% |
| KXEUROLEAGUEGAME | 0.15 | follow_expected | 114 | 114 | +0.22c | 0.06 | 0.05 | 77.2% | 0.753 | -2.71c (55) | +0.1% |
| KXLALIGAGAME | 0.15 | follow_expected | 103 | 103 | -3.68c | -0.86 | -0.83 | 72.8% | 0.747 | -4.98c (89) | -4.6% |
| KXLIGUE1GAME | 0.15 | follow_expected | 74 | 74 | +3.89c | 0.85 | 0.82 | 82.4% | 0.769 | +6.05c (64) | +1.2% |
| KXLOLGAME | 0.15 | follow_expected | 55 | 55 | +1.73c | 0.31 | 0.29 | 80.0% | 0.767 | +4.12c (33) | -0.9% |
| KXMLBGAME | 0.15 | follow_expected | 462 | 462 | -4.12c | -2.09 | -2.09 | 75.5% | 0.780 | -3.65c (403) | -26.7% |
| KXMLBSTGAME | 0.15 | follow_expected | 134 | 134 | -10.77c | -2.61 | -2.39 | 64.9% | 0.739 | -13.14c (91) | -17.4% |
| KXMLSGAME | 0.15 | follow_expected | 68 | 68 | +0.09c | 0.02 | 0.02 | 77.9% | 0.762 | +0.76c (59) | -2.3% |
| KXNBAGAME | 0.15 | follow_expected | 485 | 485 | -3.00c | -1.61 | -1.67 | 76.3% | 0.776 | -2.74c (274) | -22.8% |
| KXNCAAFGAME | 0.15 | follow_expected | 249 | 249 | -5.88c | -2.10 | -2.56 | 72.7% | 0.769 | -5.68c (191) | -21.6% |
| KXNCAAMBGAME | 0.15 | follow_expected | 1780 | 1780 | -3.11c | -3.12 | -3.05 | 75.6% | 0.770 | -4.06c (1102) | -76.2% |
| KXNCAAWBGAME | 0.15 | follow_expected | 410 | 410 | -3.71c | -1.75 | -1.61 | 73.2% | 0.752 | -1.61c (237) | -15.0% |
| KXNFLGAME | 0.15 | follow_expected | 127 | 127 | -1.52c | -0.41 | -0.39 | 78.0% | 0.778 | -0.77c (93) | -2.5% |
| KXNHLGAME | 0.15 | follow_expected | 805 | 805 | -3.38c | -2.26 | -2.18 | 75.3% | 0.769 | -3.35c (728) | -41.8% |
| KXSAUDIPLGAME | 0.15 | follow_expected | 59 | 59 | -4.54c | -0.85 | -0.79 | 74.6% | 0.775 | -6.62c (47) | -3.6% |
| KXSERIEAGAME | 0.15 | follow_expected | 113 | 113 | +3.89c | 1.12 | 1.13 | 83.2% | 0.777 | +3.54c (102) | +4.6% |
| KXUCLGAME | 0.15 | follow_expected | 80 | 80 | -0.21c | -0.05 | -0.05 | 78.8% | 0.773 | -2.12c (65) | -0.3% |
| KXUELGAME | 0.15 | follow_expected | 52 | 52 | +5.06c | 1.04 | 0.97 | 82.7% | 0.759 | +6.18c (45) | +3.9% |
| KXARGPREMDIVGAME | 0.15 | fade_surprising | 56 | 56 | +0.59c | 0.10 | 0.10 | 35.7% | 0.333 | +0.09c (46) | +2.3% |
| KXBELGIANPLGAME | 0.15 | fade_surprising | 50 | 50 | -3.50c | -0.51 | -0.56 | 42.0% | 0.436 | -2.05c (39) | -3.4% |
| KXBRASILEIROGAME | 0.15 | fade_surprising | 53 | 53 | +2.40c | 0.38 | 0.43 | 49.1% | 0.447 | +0.13c (46) | +3.2% |
| KXBUNDESLIGAGAME | 0.15 | fade_surprising | 116 | 116 | -1.54c | -0.36 | -0.35 | 41.4% | 0.410 | +2.14c (96) | -2.3% |
| KXCBAGAME | 0.15 | fade_surprising | 72 | 72 | -13.01c | -2.47 | -2.28 | 38.9% | 0.499 | -29.59c (32) | -13.4% |
| KXCS2GAME | 0.15 | fade_surprising | 198 | 198 | -3.90c | -1.18 | -1.40 | 48.0% | 0.499 | -4.77c (111) | -8.0% |
| KXEFLCHAMPIONSHIPGAME | 0.15 | fade_surprising | 166 | 166 | -10.04c | -3.08 | -3.44 | 31.9% | 0.401 | -6.86c (133) | -21.8% |
| KXEPLGAME | 0.15 | fade_surprising | 162 | 162 | -5.04c | -1.41 | -1.47 | 39.5% | 0.426 | -4.78c (132) | -11.9% |
| KXEREDIVISIEGAME | 0.15 | fade_surprising | 80 | 80 | -8.00c | -1.52 | -1.73 | 35.0% | 0.411 | -5.72c (58) | -7.3% |
| KXEUROLEAGUEGAME | 0.15 | fade_surprising | 96 | 96 | -8.52c | -1.69 | -1.75 | 44.8% | 0.514 | -6.29c (55) | -12.3% |
| KXLALIGAGAME | 0.15 | fade_surprising | 132 | 132 | +0.01c | 0.00 | 0.00 | 43.2% | 0.413 | -2.95c (114) | +0.7% |
| KXLIGAPORTUGALGAME | 0.15 | fade_surprising | 51 | 51 | -5.08c | -0.84 | -1.04 | 33.3% | 0.366 | -3.58c (38) | -5.0% |
| KXLIGUE1GAME | 0.15 | fade_surprising | 93 | 93 | +0.38c | 0.07 | 0.07 | 44.1% | 0.418 | +3.08c (74) | -0.8% |
| KXLOLGAME | 0.15 | fade_surprising | 84 | 84 | -0.30c | -0.06 | -0.06 | 47.6% | 0.460 | +2.02c (46) | +0.7% |
| KXMLBGAME | 0.15 | fade_surprising | 479 | 479 | -6.67c | -3.05 | -3.12 | 42.0% | 0.467 | -7.00c (451) | -41.1% |
| KXMLBSTGAME | 0.15 | fade_surprising | 169 | 169 | -5.05c | -1.40 | -1.29 | 43.8% | 0.469 | -3.04c (136) | -10.7% |
| KXMLSGAME | 0.15 | fade_surprising | 74 | 74 | -4.59c | -0.84 | -0.92 | 40.5% | 0.432 | -5.36c (64) | -2.7% |
| KXNBAGAME | 0.15 | fade_surprising | 528 | 528 | -3.96c | -1.90 | -2.03 | 51.5% | 0.535 | -6.55c (400) | -32.6% |
| KXNCAAFGAME | 0.15 | fade_surprising | 302 | 302 | -1.49c | -0.54 | -0.50 | 53.0% | 0.525 | -2.64c (260) | -12.8% |
| KXNCAAMBGAME | 0.15 | fade_surprising | 2028 | 2028 | -4.23c | -3.96 | -4.42 | 49.4% | 0.516 | -3.13c (1602) | -120.4% |
| KXNCAAWBGAME | 0.15 | fade_surprising | 483 | 483 | -4.63c | -2.19 | -2.25 | 48.4% | 0.511 | -5.57c (325) | -30.8% |
| KXNFLGAME | 0.15 | fade_surprising | 145 | 145 | +1.54c | 0.38 | 0.38 | 56.6% | 0.530 | -0.27c (118) | +3.3% |
| KXNHLGAME | 0.15 | fade_surprising | 885 | 885 | -7.06c | -4.39 | -4.77 | 44.9% | 0.499 | -7.06c (856) | -92.9% |
| KXSAUDIPLGAME | 0.15 | fade_surprising | 52 | 52 | +2.87c | 0.47 | 0.47 | 50.0% | 0.452 | +1.22c (45) | +1.8% |
| KXSERIEAGAME | 0.15 | fade_surprising | 125 | 125 | -3.40c | -0.81 | -0.85 | 39.2% | 0.407 | -4.30c (103) | -5.3% |
| KXSUPERLIGGAME | 0.15 | fade_surprising | 51 | 51 | +5.51c | 0.81 | 0.86 | 45.1% | 0.376 | +3.23c (44) | +5.6% |
| KXUCLGAME | 0.15 | fade_surprising | 87 | 87 | -6.01c | -1.16 | -1.29 | 41.4% | 0.455 | -2.86c (73) | -7.4% |

## Caveats

- Candles carry the top of book at each minute end, not depth; capacity is a volume share, not a fill.
- No start-time field: a pre-game jump counts too (the toml).
- Family: this file and `kalshi-event-news-drift` test one effect; its holdout needs event t >= 2.24.
