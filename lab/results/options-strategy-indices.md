# CBOE option-strategy indices vs SPY (BXMD, CNDR, PPUT): FAIL

**Verdict: FAIL** on the registry bar. The selected index, BXMD (30-delta buy-write), has a holdout alpha t of
−1.90 vs the 1.0 bar (beta 0.81). Every other check clears: dev DSR 0.986 vs 0.90 (3 trials), holdout Sharpe
0.61 vs 0.4, holdout t 2.08 vs 1.0, holdout max DD −32.7% vs −35%, and 2,203 holdout days. The hypothesis's own
claim, a higher stressed Sharpe than SPY, holds in dev by 0.02 (0.61 vs 0.59) and fails in the holdout (0.61 vs
0.82).

**None of the three indices earns an options sleeve on this evidence.** These are index results, so they are an
**upper bound** on what our own SPY-option fills would earn. CBOE prices its options at mid quotes or a VWAP,
settles European SPX options in cash and pays no costs. The backtest charges a stressed premium-based roll cost
on top, but American, physically settled SPY options in 100-share lots, discrete strikes and real fills could do
worse. `live = false`.

Experiment `options-strategy-indices`, issue #636 (tracking #627). It was pre-registered in 0387cc1 and pushed
before any run. The data check and development results are in d11e497. Trials are lines 727–729 of `trials.jsonl`
(`"at": "2026-10-07T16:19:22+00:00"`). The holdout was looked at once, at 16:21:55 UTC, at the pinned commit
d11e497. Its stress net returns are in `baselines/fabf33d2….json`. The risk table is in
`options-strategy-indices-report.json` and the data check in `options-strategy-indices-data.json`.

## What was tested

- **Rule:** hold 1.0x one CBOE option-strategy index. The weight is decided once, so there is no signal and
  nothing to look ahead with. It is held as next-open legs on close-only data, entered in 1990, before the dev
  window.
- **Candidates (3 trials):**
  - BXMD: long the S&P 500, short a monthly 0.30-delta call.
  - CNDR: an iron condor. Short the 0.20-delta put and call, long the 0.05-delta put and call, on T-bills of 10x
    the wider wing.
  - PPUT: long the S&P 500 and a monthly 95% put. This is the premium-paying control.
- **Selection:** the highest stressed dev Sharpe.
- **Roll cost (`lab/strategies_optidx.py`):** charged on each monthly expiration. Each option costs 2 transactions
  (open, and close before expiry) × its Black-Scholes premium at the previous close's VIX, over the account value.
  - Base: 2% of premium per transaction. Stress, used for the verdict: 5%.
  - A typical SPY monthly half-spread is 0.3–0.8% of premium near the money and 1–2.5% on 5-delta wings.
- **Windows:** dev 1993-02-01..2017-12-31; holdout 2018-01-01 onward.
- **Benchmark:** SPY total return. BXM and PUT are holdout reference series only.
- **Not candidates:**
  - CLL (collar): CBOE's free file starts 2008-08-26 and lacks about 44 trading days since.
  - BXM: its continuous file starts in 2002.
  - PUT: it already failed in `spy-putwrite-vrp`.

## Data feasibility (pre-registered, run before develop)

All three records start in 1986. Coverage was 99.98% of 6,276 dev SPY days and 99.82% of 2,203 holdout days, with a
longest missing run of 1 day. The only dev days with an index move above 8% were BXMD's four days in 2008, all with
SPY moves of 3% or more. **Usable.**

## Development (stress cost; reporting columns from `report`, no trials)

| trial | Sharpe | Sortino | CAGR | vol | max DD | CVaR 95% daily | premium traded/yr | cost drag/yr | break-even for SPY's Sharpe |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **BXMD** (selected) | **0.61** | 0.71 | 8.5% | 15.4% | −48.6% | −2.41% | 25% | 1.25% | 6.1% of premium |
| PPUT | 0.48 | 0.69 | 5.7% | 13.6% | −43.9% | −1.91% | 15% | 0.73% | none |
| CNDR | 0.24 | 0.23 | 1.5% | 7.5% | −29.7% | −1.29% | 75% | 3.77% | 1.5% of premium |
| SPY | 0.59 | 0.76 | 9.6% | 18.4% | −55.2% | −2.74% | | | |

Dev DSR of the selected BXMD: 0.986 over 3 trials, so the holdout ran once.

## Holdout (one look, BXMD)

| series | CAGR | vol | Sharpe | Sortino | HAC t | max DD | CVaR 95% daily | beta | alpha/yr (t) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| BXMD, 5% of premium (stress) | 9.0% | 16.2% | 0.61 | 0.65 | 2.08 | −32.7% | −2.58% | 0.81 | −2.7% (−1.90) |
| BXMD, 2% of premium (base) | 9.8% | 16.2% | 0.66 | 0.70 | 2.25 | −32.5% | | 0.81 | −1.9% (−1.37) |
| SPY | 14.7% | 19.0% | 0.82 | 1.01 | 2.70 | −33.7% | −2.88% | | |
| BXM (reference) | 7.4% | 13.9% | 0.59 | 0.56 | 2.04 | −30.3% | | | |

Compared with the reference indices, the stressed BXMD has:

- vs BXM: beta 1.14, alpha +0.7% a year (t 0.57);
- vs PUT: beta 1.15, alpha −0.2% a year (t −0.19).

The holdout trails SPY's Sharpe even at zero cost. To first order, the break-even cost is −8.0% of premium for
Sharpe = SPY's and −5.6% for alpha = 0; a negative break-even means no cost level reaches it.

**One-row artifact, recorded rather than re-run:** the look ran at 12:21 ET, during the session. The panel's last
row, 2026-10-07, is SPY's intraday bar (−0.34%), and BXMD has no print that day. The strategy is therefore flat that
day while the benchmark keeps its partial move. That one day raises BXMD's alpha by about 0.03% a year, so it
favours the strategy and does not cause the FAIL. Per AGENTS.md, nothing was re-run.

## Why it fails

- **Mostly beta.** BXMD is beta 0.81 to SPY plus a thin premium. In a strong equity decade (SPY Sharpe 0.82), the
  short calls capped the rallies. The premium did not make up for it: stressed alpha was −2.7% a year, and about
  −1.4% even at zero cost. This matches Israelov & Nielsen (2015): a covered call is equity beta plus a short-vol
  premium plus an uncompensated short exposure to equity rebounds.
- **Little crash protection.** The holdout max drawdown (−32.7%) and daily CVaR (−2.58%) are only slightly better
  than SPY's (−33.7%, −2.88%). In dev, the −48.6% drawdown is also close to SPY's −55.2%.
- **Protection costs more than it saves.** PPUT's dev Sharpe (0.48) is below SPY's even at zero cost, as Israelov
  (2017) found for protective puts.
- **The condor is a cost question.** CNDR is sized at 10x its maximum loss, so it trades about 75% of its account in
  premium a year. At the stress cost it earns 1.5% a year. At 1.5% of premium per transaction it would have matched
  SPY's dev Sharpe (beta 0.15, max DD −29.7%). It was not selected, so its holdout was never computed. This file
  makes no holdout claim for it.

## Not fully blind

The researcher knew the published BXM/PUT records in broad terms. BXM's and PUT's 2018+ records were already seen in
`spy-putwrite-vrp`. All three indices launched on 2015-08-03 (CBOE methodologies), so their dev values before that date are CBOE's own back-calculations, while the whole holdout is live-published.

## Decision

FAIL. Nothing trades, and the bars are unchanged. Answer to the question asked: **no CBOE option-strategy index
earns a real options sleeve on a risk-adjusted basis against SPY.**

- The 30-delta buy-write came closest, and it lost to SPY on Sharpe and alpha out of sample, even before costs.
- The protective put loses at any cost.
- The iron condor only competes if real fills are far tighter than the stress assumes.

This experiment is not relabelled or re-run. Any later options work needs a new hypothesis and its own
pre-registration. Examples:

- measured SPY-option fills from a forward paper record, before trusting any condor result, since CNDR's dev
  history is now seen;
- options used as a drawdown overlay judged on drawdown rather than Sharpe.

Building live options execution on Alpaca is a separate team and owner decision. This study does not support an
options income sleeve.
