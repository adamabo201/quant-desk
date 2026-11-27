# earnings-drift-large-caps

Dev-selected: reaction >= 3%, hold 60, long: 3230 events, Sharpe 0.052, monthly t 0.133, 0.13%/yr over SPY, drawdown -0.209. Below the develop bar (t >= 2.5, Sharpe >= 0.5): the holdout is not looked at.

Sample: {'tickers': 747, 'events': 13893, 'skipped': {'no_cik': 79, 'no_bars': 0}, 'members_sha256': '36326709d46d6cd25834de5df457b16f5f96fad3a06b9beac28f7b88aa0b0d54'}

| reaction % | hold | sides | events | Sharpe | t | %/yr over SPY | drawdown |
|---|---|---|---|---|---|---|---|
| 3 | 20 | long | 3230 | -0.161 | -0.378 | -1.84 | -0.389 |
| 3 | 20 | long_short | 6326 | -1.038 | -2.675 | -5.22 | -0.33 |
| 3 | 60 | long | 3230 | 0.052 | 0.133 | 0.13 | -0.209 |
| 3 | 60 | long_short | 6326 | -1.175 | -3.507 | -2.89 | -0.204 |
| 5 | 20 | long | 1729 | -0.419 | -1.05 | -5.23 | -0.433 |
| 5 | 20 | long_short | 3503 | -0.786 | -2.15 | -5.54 | -0.352 |
| 5 | 60 | long | 1729 | -0.037 | -0.155 | -0.55 | -0.246 |
| 5 | 60 | long_short | 3503 | -1.163 | -3.587 | -4.05 | -0.255 |
