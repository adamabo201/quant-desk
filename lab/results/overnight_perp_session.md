# overnight-perp-session

Dev window (2025-10-14..2026-07-31, 16 names): best of 4 rules is fade >= 100 bp: Sharpe -0.588, t -0.524, 138 active nights, -8.21 bp net per active night, CAGR -15.80% vs T-bill 3.64%. Develop bar NOT MET (t < 2.0, under 2%/yr over cash or too few nights); holdout refused.

## Development grid (10 bp/side stressed plus 2 bp funding per trade)

| Direction | Threshold (bp) | Active nights | Net bp / active | Sharpe | t | Hit | CAGR | Max DD |
|---|---|---|---|---|---|---|---|---|
| follow | 50 | 177 | -30.68 | -3.582 | -3.191 | 0.412 | -50.52% | -45.00% |
| follow | 100 | 138 | -35.79 | -2.55 | -2.272 | 0.42 | -47.96% | -44.14% |
| fade | 50 | 177 | -13.32 | -1.56 | -1.389 | 0.379 | -27.04% | -25.59% |
| fade | 100 | 138 | -8.21 | -0.588 | -0.524 | 0.428 | -15.80% | -24.30% |
