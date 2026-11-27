# tokenized-equity-weekend-lead

Dev window (2021-01-01..2025-12-31): selected ['SPY', 'QQQ'] at thresh 2.0 (Sharpe 2.656, t 1.473, 16 trades, mean net 54.17 bp, CAGR 1.93% vs T-bill 3.21%). Develop bar NOT MET (t < 2.0 or excess < 2%); holdout refused.

## Development Grid Results

| Assets | Threshold | Trades | Mean Net (bp) | Sharpe | t-stat | Hit Rate | CAGR | Max DD |
|---|---|---|---|---|---|---|---|---|
| SPY | 1.0 | 56 | 16.76 | 1.31 | 1.359 | 0.5 | 2.09% | -7.69% |
| SPY | 1.5 | 26 | 35.35 | 2.093 | 1.48 | 0.462 | 2.05% | -4.31% |
| SPY | 2.0 | 16 | 42.96 | 2.369 | 1.314 | 0.562 | 1.53% | -3.17% |
| SPY,QQQ | 1.0 | 56 | 21.61 | 1.536 | 1.594 | 0.518 | 2.70% | -7.77% |
| SPY,QQQ | 1.5 | 26 | 44.88 | 2.453 | 1.735 | 0.5 | 2.60% | -4.03% |
| SPY,QQQ | 2.0 | 16 | 54.17 | 2.656 | 1.473 | 0.562 | 1.93% | -3.06% |
