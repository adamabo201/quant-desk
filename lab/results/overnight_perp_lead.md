# overnight-perp-lead

Dev window (2025-10-14..2026-07-31, 24 names): best of 8 rules is follow >= 100 bp, exit next_open: Sharpe -0.808, t -0.72, 179 active sessions, -13.22 bp net per active session, CAGR -30.68% vs T-bill 3.64%. Develop bar NOT MET (t < 2.0, under 2%/yr over cash or too few sessions); holdout refused.

## Does the overnight perp call the open? (dev window, not a trial)

3760 name-sessions over 24 names: correlation with the cash open gap 0.887, sign hit rate 80.9%, mean absolute miss 75.1 bp.

| Signal size | Samples | Sign hit rate |
|---|---|---|
| under_15bp | 397 | 50.9% |
| 15_to_40bp | 633 | 67.3% |
| over_40bp | 2730 | 88.4% |

## Development grid (stressed costs, 10 bp/side)

| Direction | Threshold (bp) | Exit | Active sessions | Net bp / active | Sharpe | t | Hit | CAGR | Max DD |
|---|---|---|---|---|---|---|---|---|---|
| follow | 50 | day | 187 | -17.17 | -1.678 | -1.495 | 0.444 | -35.21% | -31.05% |
| follow | 50 | next_open | 187 | -20.51 | -1.625 | -1.448 | 0.492 | -41.03% | -37.90% |
| follow | 100 | day | 179 | -13.36 | -1.054 | -0.939 | 0.469 | -28.99% | -28.07% |
| follow | 100 | next_open | 179 | -13.22 | -0.808 | -0.72 | 0.486 | -30.68% | -32.80% |
| fade | 50 | day | 187 | -22.83 | -2.231 | -1.987 | 0.449 | -43.31% | -42.85% |
| fade | 50 | next_open | 187 | -19.49 | -1.544 | -1.375 | 0.439 | -39.57% | -40.46% |
| fade | 100 | day | 179 | -26.64 | -2.1 | -1.871 | 0.453 | -47.40% | -46.30% |
| fade | 100 | next_open | 179 | -26.78 | -1.636 | -1.458 | 0.43 | -48.97% | -44.68% |
