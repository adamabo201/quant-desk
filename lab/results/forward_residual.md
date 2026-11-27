# Factor-adjusted forward returns per sleeve (interim read, 2026-11-23)

Pre-registration: `lab/research/studies/forward_residual_preregistration.md` (#2984), beside the forward scorecard (`lab/results/forward_scorecard.json`, interim read 2026-11-15). Exposures are fitted on each stored holdout and frozen in `lab/results/forward_residual_fit.json`. No residual, mean or t before the look.

| sleeve | benchmark | status | b market (se) | b trend (se) | fit spans | signal on | raw: still needed 100% / 50% | residual: still needed 100% / 50% | residual mean (ann) | HAC t | variance explained |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ai-ideas | T-bills | no record | no fit | no fit | - | - | no prediction | no prediction | - | - | - |
| ai-ratings | SPY | no record | no fit | no fit | - | - | no prediction | counts only here: its figures wait for its own look (lab/research/studies/ai_ratings_forward_preregistration.md) | - | - | - |
| credit-spread-equity-filter | SPY | no record | 0.214 (0.010) | 0.562 (0.017) | 2768 | 77% | 1516 / 6057 | 16030 / 64110 | - | - | - |
| crypto-trend | BTC/USD | no record | 0.185 (0.026) | 0.572 (0.039) | 432 | 52% | 1928 / 7704 | no prediction | - | - | - |
| crypto-trend-basket | BTC/USD | no record | 0.162 (0.050) | 0.339 (0.063) | 455 | 65% | 727 / 2900 | 5746 / 22967 | - | - | - |
| etf-sma-trend | SPY | no record | 0.139 (0.020) | 0.224 (0.029) | 439 | 82% | 729 / 2909 | 39907 / 159589 | - | - | - |
| tokenized-gap | T-bills | no record | no fit | no fit | - | - | no prediction | counts only here: its figures wait for its own look (lab/research/studies/tokenized_gap_forward_preregistration.md) | - | - | - |

Notes:
- ai-ideas: no holdout
- ai-ratings: no holdout
- credit-spread-equity-filter: fitted
- crypto-trend: fitted
- crypto-trend-basket: fitted
- etf-sma-trend: fitted
- tokenized-gap: no holdout

How to read it: for a trend sleeve the trend factor is close to its own rule, so removing it removes most of the strategy by construction; a residual near zero there means "this sleeve is the factor", not "no skill". The exposures and the residual's sessions still needed are fitted on the holdout itself, so they are noisy in both directions. Measurement only: no figure here is a bar for a verdict, a cap or a kill.
