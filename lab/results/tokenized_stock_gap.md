# tokenized-stock-gap-scorecard

Dev 2025-07-01..2026-11-13: bybit: bybit/k1.5/h30 fails the dev bar (net per event -43.51 bp vs > 0; date-clustered t -5.154 vs >= 2.0; events 68 vs >= 50); okx: okx/k1.5/h30 fails the dev bar (net per event 261.5 bp vs > 0; date-clustered t 0.863 vs >= 2.0; events 7 vs >= 50); scorecard stop: no venue clears the dev bar, the forward look is cancelled.

## bybit (C = 100.0 bp)

Feasibility: 293 dev events at threshold 1.0 (C 100 bp) over 9 tokens vs >= 30

| rule | events | gross/event bp | net/event bp | date t | hit | capacity return/yr |
|---|---|---|---|---|---|---|
| bybit/k1.0/h5 | 202 | 29.49 | -70.51 | -16.258 | 0.134 | -6.3% |
| bybit/k1.0/h30 | 202 | 35.5 | -64.5 | -14.955 | 0.149 | -5.4% |
| bybit/k1.5/h5 | 68 | 53.52 | -46.48 | -5.978 | 0.294 | -0.9% |
| bybit/k1.5/h30 | 68 | 56.49 | -43.51 | -5.154 | 0.309 | -0.9% |

## okx (C = 60.0 bp)

Feasibility: 234 dev events at threshold 1.0 (C 60 bp) over 3 tokens vs >= 30

| rule | events | gross/event bp | net/event bp | date t | hit | capacity return/yr |
|---|---|---|---|---|---|---|
| okx/k1.0/h5 | 35 | 26.82 | -33.18 | -1.268 | 0.057 | +1.1% |
| okx/k1.0/h30 | 35 | 69.15 | 9.15 | 0.159 | 0.143 | +8.4% |
| okx/k1.5/h5 | 7 | 153.94 | 93.94 | 0.662 | 0.286 | +3.1% |
| okx/k1.5/h30 | 7 | 321.5 | 261.5 | 0.863 | 0.286 | +9.8% |

