# perp-premarket-lead

Dev window (2025-10-14..2026-07-31, 24 names): best of 2 rules is residual >= 50 bp: Sharpe -0.692, t -0.617, 32 active sessions, -10.82 bp net per active session, CAGR -4.46% vs T-bill 3.64%. Develop bar NOT MET (t < 2.0, under 2%/yr over cash or too few sessions); holdout refused.

Diagnostic (dev, not a trial): 3760 name-sessions, median |residual| 5.8 bp, correlation of residual with the 12:00 UTC-to-open return 0.049.

## Development grid (20 bp/side stressed)

| Threshold (bp) | Active sessions | Net bp / active | Sharpe | t | Hit | CAGR | Max DD |
|---|---|---|---|---|---|---|---|
| 25 | 117 | -13.73 | -2.11 | -1.88 | 0.385 | -18.71% | -16.99% |
| 50 | 32 | -10.82 | -0.692 | -0.617 | 0.406 | -4.46% | -5.92% |
