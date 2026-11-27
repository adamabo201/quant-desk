# tokenized-gap-live-rule

Dev window (2025-10-14..2026-07-31), the live rule, 1 trial: Sharpe 0.564, t 0.502, 200 active sessions, 9.87 bp net per active session, CAGR 16.50% vs T-bill 3.64%, max DD -29.79%; dev DSR 0.000 vs 0.9 over 27 family trials. Develop bar NOT MET (t, dsr); holdout refused.

## Development (10 bp/side stressed, sleeve capital)

| Active sessions | Net bp / active | Sharpe | t | Hit | CAGR | Max DD | DSR |
|---|---|---|---|---|---|---|---|
| 200 | 9.87 | 0.564 | 0.502 | 0.46 | 16.50% | -29.79% | 0.0 |

Diagnostics (dev, not trials): 199 sessions with a candidate, 597 legs, 28.11 bp gross per leg before costs, 208 stops, 141 flip_day skips, 0 names without an entry VWAP, 3.0 names held on average; the -20% kill would have latched on 2025-12-04.
