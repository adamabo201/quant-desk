# Classical nowcasts vs Kalshi macro markets

**Verdict: inconclusive.** Pooled over all macro types, the pre-declared rule (θ=3c, one trade per release, type and horizon, taker at the ask): 1d: inconclusive (139 releases, mean +2.8c/contract but t=0.86 < 2); 7d: inconclusive (137 releases, mean +4.2c/contract but t=1.23 < 2). The Kalshi mid has a lower Brier score than the classical model in 7 of 8 type × horizon cells.

Sample: 3,547 settled markets in 359 events across 8 series; 3,587 market × horizon quotes with a two-sided book (3,495 macro quotes in 143 releases, 92 Fed quotes). Closes 2021-07-12 to 2026-09-16. Decisions 7d, 1d before the scheduled release.

## Scores (lower is better) and the pre-declared trade rule

| type | horizon | markets | releases | Brier model | Brier Kalshi mid | model − mid (t) | log loss model / mid | traded releases | P&L ¢/contract | t (release) | hit % | median spread ¢ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| CPI | 7d | 1006 | 63 | 0.1359 | 0.1113 | +0.0246 (2.03) | 0.434 / 0.352 | 62 | 6.7 | 1.21 | 42 | 4.0 |
| CPI | 1d | 940 | 63 | 0.1504 | 0.1090 | +0.0414 (3.06) | 0.479 / 0.348 | 63 | 2.5 | 0.46 | 33 | 3.0 |
| GDP | 7d | 129 | 18 | 0.1455 | 0.1292 | +0.0163 (1.08) | 0.449 / 0.399 | 18 | -0.8 | -0.07 | 33 | 4.0 |
| GDP | 1d | 119 | 18 | 0.1375 | 0.1518 | -0.0144 (-0.83) | 0.445 / 0.469 | 18 | 18.1 | 1.46 | 50 | 3.0 |
| Payrolls | 7d | 337 | 42 | 0.2252 | 0.1875 | +0.0378 (2.03) | 0.636 / 0.552 | 41 | -5.7 | -0.92 | 22 | 3.0 |
| Payrolls | 1d | 336 | 42 | 0.2299 | 0.1828 | +0.0472 (2.77) | 0.650 / 0.542 | 40 | -6.1 | -1.05 | 20 | 2.0 |
| Unemployment | 7d | 320 | 62 | 0.1349 | 0.1344 | +0.0006 (0.04) | 0.419 / 0.409 | 54 | 10.3 | 1.56 | 37 | 4.0 |
| Unemployment | 1d | 308 | 62 | 0.1408 | 0.1306 | +0.0102 (0.81) | 0.436 / 0.399 | 55 | 4.7 | 0.73 | 33 | 3.0 |

Fed decisions (market only, no free historical futures-implied probabilities): 1d: 37 markets / 18 meetings, Kalshi mid Brier 0.0159; 7d: 55 markets / 25 meetings, Kalshi mid Brier 0.0459.

## Verdict per market type

- **CPI**: inconclusive (7d: inconclusive, 62 releases, mean +6.7c/contract but t=1.21 < 2; 1d: inconclusive, 63 releases, mean +2.5c/contract but t=0.46 < 2; Kalshi mid beats the model on Brier at 2 of 2 horizons)
- **GDP**: inconclusive (7d: inconclusive, only 18 independent traded releases (< 30), mean -0.8c/contract; 1d: inconclusive, only 18 independent traded releases (< 30), mean +18.1c/contract; Kalshi mid beats the model on Brier at 1 of 2 horizons)
- **Payrolls**: no edge (7d: no edge, 41 releases, mean -5.7c/contract, t=-0.92; 1d: no edge, 40 releases, mean -6.1c/contract, t=-1.05; Kalshi mid beats the model on Brier at 2 of 2 horizons)
- **Unemployment**: inconclusive (7d: inconclusive, 54 releases, mean +10.3c/contract but t=1.56 < 2; 1d: inconclusive, 55 releases, mean +4.7c/contract but t=0.73 < 2; Kalshi mid beats the model on Brier at 2 of 2 horizons)

## Live snapshot: AI forecast vs classical model vs Kalshi (illustration, not evidence)

| market | AI p (band) | classical p | Kalshi bid/ask |
|---|---:|---:|---:|
| KXCPI-26SEP-T0.5 | 0.52 (0.38–0.66) | 0.30 | 0.63/0.65 |
| KXGDP-26OCT30-T3.0 | 0.66 (0.52–0.78) | 0.93 | 0.66/0.7 |
| KXPAYROLLS-26SEP-T100000 | 0.40 (0.28–0.52) | 0.36 | 0.36/0.38 |
| KXU3-26SEP-T4.0 | 0.72 (0.6–0.82) | 0.53 | 0.68/0.72 |

## Recommendation

- **AI forecaster:** Modify: keep it as a researcher, not a trader. The public nowcasts it reads lose to the Kalshi mid on Brier (7 of 8 type x horizon cells, pooled t 2.8-3.8), it has zero settled forecasts, and the literature finds LLMs at best tie liquid markets and lose after fees. Stop filling ai_forecast signals in the Kalshi book until its own scorecard is promising (>=50 settled releases, net > 0, t >= 2); keep the shadow signals. In the playbook, default to the market price and only depart from it for dated information published after the market last moved.
- **Classical nowcast scanner:** Add it as a shadow-only benchmark, not an automatic trader: every cell is inconclusive or negative. Inputs: Cleveland Fed CPI nowcast (m/m, y/y, core), GDPNow and FRED GDPNOW, ALFRED real-time UNRATE. Probability: nowcast + expanding-window empirical error distribution at the same days-to-release, kernel-smoothed, rounded to the publication step (this module). Entry: once per release at 7 days before, taker at the ask when edge after the per-order fee > 3c, at most one strike per release (largest edge), spread <= 4c. Exit: hold to settlement. Skip payrolls (the naive model loses). Score it next to ai_forecast so the AI must beat both the market and this baseline.

## Literature

- Halawi, Zhang, Yueh-Han & Steinhardt (2024), Approaching Human-Level Forecasting with Language Models: Retrieval + fine-tuned LLM system: Brier 0.179 vs crowd 0.149 on 914 questions; only matches the crowd on selected subsets. https://arxiv.org/abs/2402.18563
- Schoenegger et al. (2024), Wisdom of the Silicon Crowd, Science Advances: A 12-LLM ensemble matched a 925-person crowd on 31 questions but showed acquiescence bias; seeing the human median improved models 17-28%, yet a plain human/model average did better still. https://www.science.org/doi/10.1126/sciadv.adp1528
- Karger et al., ForecastBench (ICLR 2025) and FRI updates (Jan/Jul 2026): Superforecasters 0.096 vs best LLM 0.122 Brier in the paper; on market questions the LLM scored 0.078 with the market price shown and 0.136 without (it relays the market). FRI (Jul 2026) reports rough parity with superforecasters on general questions. https://arxiv.org/abs/2409.19839
- Metaculus AI Benchmarking / FutureEval (2024-2026): Pro forecasters beat the best bots every quarter through Q2 2025 (head-to-head -20, p<0.001); in Spring 2026 the gap (-1.25) was no longer significant. https://www.metaculus.com/notebooks/40456/q2-ai-benchmark-results/
- Prophet Arena, LLM-as-a-Prophet (2025) and Prediction Arena (2026): Against live Kalshi prices the best LLM tied the market on Brier (0.184 vs 0.187) and no model broke even in simulated betting (fees ignored); six LLMs trading Kalshi live lost 16-31% in 57 days. https://arxiv.org/abs/2510.17638
- Diercks, Katz & Wright (2026), Fed FEDS 2026-010: Kalshi macro markets match the Bloomberg consensus on core CPI and unemployment and are significantly better on headline CPI; perfect record on FOMC decisions the day before. https://www.federalreserve.gov/econres/feds/files/2026010pap.pdf
- Zhao et al. (2026), LiveMacroEval: Live, leak-free: GPT-5 roughly tied the Bloomberg consensus overall but LLMs trailed on CPI (top economist nowcasts beat all LLMs); somewhat better on GDP. https://arxiv.org/abs/2608.30110
- Paleka, Goel, Geiping & Tramer (2025), Pitfalls in Evaluating Language Model Forecasters: Backtests of LLM forecasters leak the future (date-filtered search, question selection, training cutoffs); only live, profit-based evaluation is trustworthy. https://arxiv.org/abs/2506.00723

## Caveats

- Sample sizes are small: one release per month (per quarter for GDP). The primary rule makes one trade per release, type and horizon, so its n is the number of releases, not the number of strikes; below 30 traded releases a type is "inconclusive" by construction. Brier comparisons use every strike but cluster standard errors by release.
- Quotes are hourly candle closes (top of book, no size). Fills at the quoted ask/bid are assumed; no slippage, no queue. Median staleness 7.4h, 90th pct 20.4h.
- Nowcast vintages: every nowcast is the latest value dated strictly before the decision's ET calendar date (Cleveland Fed daily webchart vintages; GDPNow TrackingArchives; ALFRED vintages as of the day before the decision). This handicaps the models by up to a day; the 1d decision therefore uses the nowcast from two days before the release.
- The Cleveland Fed webchart is the bank's own archive of its daily nowcasts; we assume, as the bank states, that it reports the real-time values (not re-estimated history). The Oct-2025 CPI (government shutdown) has no nowcast.
- Payroll and unemployment models are deliberately naive (3-month mean of changes; random walk). No free archive of the Bloomberg/Reuters consensus exists, and ADP/claims-based nowcasts were not built; a better classical model for these may exist.
- Fed decisions: no free historical record of CME FedWatch / fed funds futures-implied probabilities was found, so the Fed is scored for the market only.
- Fees: ceil to the cent of 0.07·C·P·(1−P) per order of 100 contracts (primary) and per single contract (stress). Kalshi reports fees to $0.0001 on fills (lab.kalshi.ceil_fee), so the primary costs are slightly conservative. P&L is per contract held to settlement.
- Events whose Kalshi expiration value differs from our official first print by more than one rounding step are excluded (settlement anomalies, e.g. KXGDP-25OCT30 during the 2025 shutdown); see sample.skipped.
- Horizons are anchored on Kalshi close_time, the scheduled release; delayed releases settle later but trading stops at the scheduled time.
- The AI analyst has no settled forecasts yet (first forecasts written 2026-09-25), so its accuracy cannot be measured directly; the live snapshot is illustration only.
- Run history: the first full run (same design) had a rounding bug for payroll floors such as 215999 (found by the unit test) and clustered by Kalshi event instead of release date; both were fixed and the study re-run once. No model, threshold, horizon or cost was changed after seeing results; the per-period split is a diagnostic only.
