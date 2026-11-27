# Discovery null calibration (D1)

**Hypothesis not met: FPR 1% at N = 50 (CI 0%-5%); FPR 2% at N = 200 (CI 0%-7%); recall 42% at N = 200 (CI 32%-52%).**

Decision (pre-registered): tighten the survivor rule in a new study before any real campaign; never a looser bar.

Zero-edge null signed-rows-v1: a stationary block bootstrap (mean block 5) of the 11 ETFs' demeaned overnight and intraday rows, cut at 2017-12-31 (source rows 2006-02-07..2017-12-29), each leg signed by an independent Rademacher sign, on 2917 dev rows after 400 warm-up rows; candidates drawn from discovery-grammar-v1 (7040 candidates), next_open, 8 bp/side and 1%/yr borrow. Survivor rule: DSR >= 0.9 with N = every candidate and the frozen floor; campaign-level CPCV PBO < 0.5 and >= 8/9 positive paths; both dev halves positive; positive at 2x cost.

Cohorts: 50 calibration campaigns (spawn key (0, k)) froze the floors and kappas (sha256 f6057c1aca3bf672) before 100 assessment campaigns (spawn key (1, c)) evaluated them; 50 dependence-stress campaigns reuse assessment row paths and draws without the signs.

## Assessment (decides the hypothesis; the three rates are paired; rates and intervals are conditional on the frozen floors and kappas)

| config | metric | rate | 95% CI | any DSR >= 0.90 | CPCV ok | both | survivors / campaign | SPA p < 5% | Holm any | BH any | best t > 3 | gross SR |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| null-50 | fpr | 1% | 0%-5% | 1% | 17% | 1% | 0.01 | 2% | 0% | 0% | 1% | -0.047 |
| null-200 | fpr | 2% | 0%-7% | 2% | 22% | 2% | 0.05 | 1% | 1% | 1% | 1% | -0.047 |
| planted-200 | recall | 42% | 32%-52% | 42% | 99% | 42% | 0.44 | 62% | 44% | 44% | 55% | -0.047 |

Plant (a statistical diagnostic of power, not an executable edge): nominal stressed Sharpe 1.00; calibration estimate 1.01 (plain pooled Sharpe over the calibration panels, 5-95% 0.94 to 1.06 across the planted candidates); realized in assessment mean 0.96, median 0.95 (5-95% 0.48 to 1.48); realized mean minus nominal -0.038 (SE 0.030), the check on the frozen kappas' shared calibration error, which the recall interval does not include. The planted candidate reached DSR >= 0.90 in 42%, both halves positive in 98%, positive at 2x cost in 100%, and was the campaign's best in 100%.

Variance floors (per-period Sharpe variance, frozen: the median of the calibration campaigns' own): N = 50: 1.577e-04 (annualized Sharpe sd 0.199), N = 200: 1.382e-04 (annualized Sharpe sd 0.187); independent trials would be 1/rows = 3.428e-04. Assessment own variances (not used to fit the floor; each campaign's DSR uses max(own variance, frozen floor)): null-50 median 1.576e-04, null-200 median 1.552e-04, planted-200 median 1.867e-04.

## Dependence stress (diagnostic: not a zero-edge null, never the FPR certificate)

| config | metric | rate | 95% CI | any DSR >= 0.90 | CPCV ok | both | survivors / campaign | SPA p < 5% | Holm any | BH any | best t > 3 | gross SR |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| stress-50 | survivor_rate_under_dependence_stress | 0% | 0%-7% | 0% | 16% | 0% | 0.00 | n/a | n/a | n/a | n/a | -0.059 |
| stress-200 | survivor_rate_under_dependence_stress | 0% | 0%-7% | 0% | 14% | 0% | 0.00 | n/a | n/a | n/a | n/a | -0.059 |

DSR power (frozen floor): P(DSR >= 0.90) for one candidate of true annualized Sharpe s over the dev rows

| N | E[max] SR | SR needed | s = 0.5 | s = 0.75 | s = 1 | s = 1.25 | s = 1.5 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 0.29 | 0.67 | 28% | 61% | 87% | 98% | 100% |
| 25 | 0.37 | 0.75 | 20% | 50% | 80% | 96% | 99% |
| 50 | 0.42 | 0.80 | 15% | 43% | 75% | 94% | 99% |
| 100 | 0.47 | 0.85 | 12% | 37% | 70% | 91% | 99% |
| 200 | 0.52 | 0.89 | 9% | 31% | 64% | 89% | 98% |
| 430 | 0.56 | 0.94 | 7% | 26% | 58% | 86% | 97% |
| 1000 | 0.61 | 0.98 | 5% | 21% | 52% | 82% | 96% |

DSR power (independent trials): P(DSR >= 0.90) for one candidate of true annualized Sharpe s over the dev rows

| N | E[max] SR | SR needed | s = 0.5 | s = 0.75 | s = 1 | s = 1.25 | s = 1.5 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 0.46 | 0.84 | 12% | 38% | 71% | 92% | 99% |
| 25 | 0.59 | 0.96 | 6% | 23% | 55% | 83% | 97% |
| 50 | 0.67 | 1.05 | 3% | 16% | 44% | 76% | 94% |
| 100 | 0.74 | 1.12 | 2% | 10% | 34% | 67% | 90% |
| 200 | 0.81 | 1.19 | 1% | 7% | 26% | 58% | 85% |
| 430 | 0.88 | 1.26 | 0% | 4% | 19% | 48% | 79% |
| 1000 | 0.96 | 1.33 | 0% | 2% | 13% | 39% | 71% |

MinBTL (years of data below which the best of N skill-less trials is expected to show the Sharpe by luck):

| N | SR 0.5 | SR 1 | SR 1.5 |
|---:|---:|---:|---:|
| 10 | 9.9 | 2.5 | 1.1 |
| 25 | 15.9 | 4.0 | 1.8 |
| 50 | 20.7 | 5.2 | 2.3 |
| 100 | 25.6 | 6.4 | 2.9 |
| 200 | 30.6 | 7.7 | 3.4 |
| 430 | 36.2 | 9.0 | 4.0 |
| 1000 | 42.4 | 10.6 | 4.7 |

Runtime: 551 s (12.3 ms per candidate backtest).

## Caveats

- Zero-edge null (signed-rows-v1): the stationary-bootstrap row path with independent Rademacher signs on each row's overnight and intraday vectors, so every execution-period return has zero conditional mean given all earlier prices and the overnight x intraday product has zero mean; no candidate or execution timing has an expected gross edge. It keeps the within-leg cross-asset correlation and the source rows' magnitudes and short-horizon clustering; it removes skewness, the leverage effect and the same-day overnight-intraday correlation. The mean gross Sharpe of the null candidates is reported as a check (0 in expectation).
- Dependence stress (the demeaned block bootstrap without the signs) is a diagnostic: not a zero-edge null, never the FPR certificate and not in the decision.
- The variance floors and the plant kappas are frozen from the calibration cohort (a disjoint seed namespace) before any assessment campaign; the assessment rates and their Clopper-Pearson intervals are conditional on the frozen floors and the frozen kappas. All 100 kappas come from that one 50-panel cohort, so its estimation error in the pooled Var(net), E[drag] and E[g] moves every planted candidate's true Sharpe together, by a few percent; the recall interval does not include that shared error. The realized planted mean minus the nominal 1.0, with its standard error, is the check on it.
- The planted edge is return-level (+ kappa x exposure on one candidate), calibrated on the calibration cohort to a stressed Sharpe of 1.0 with Var(net) + 2 kappa Cov(net, g) + kappa^2 Var(g): a statistical diagnostic of power, not an executable economic edge. The nominal target, the calibration estimate and the realized assessment distribution are reported separately; related candidates do not share the edge.
- The three assessment configurations share panels and draws (null N = 50 is the first 50 of each N = 200 draw; planted is null N = 200 plus the plant), so their rates are paired: separate intervals do not make the differences between them independent.
- The CPCV leg is campaign-level: it holds for every candidate or none, so a survivor is not individually CPCV-validated.
- N is the campaign's own candidate count. The deployed family-aware rule of discovery-etf-c1 (DSR against the family's cumulative N with the family's rows in the Sharpe variance) is not calibrated by this study: a larger N raises the benchmark only with the variance held fixed, so no lower false-positive rate or recall is claimed for it.
- With 100 campaigns per configuration the 95% interval on a 5% rate runs to about 11%; the decision uses the point estimates as a screening rule, not 95% assurance.
