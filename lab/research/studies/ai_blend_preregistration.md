# The AI forecaster blended with the market and recalibrated, measurement pre-registration v1

Status: **pre-registered 2026-11-21, amended the same day after its research review, before any fit; nothing fitted
or scored.** Issue #2983; the owner's go-ahead of 2026-11-17 ("as you see necessary") is in the issue body. This is
shadow measurement only, which the 2026-09-26 ledger line ("Kalshi: keep scoring, stop building") allows: nothing a
trader reads is built or changed. Measurement in shadow only: no trial of a strategy, no verdict, no order, no
size; what the Kalshi demo trader reads does not change until the bar below is met and a separate risk-reviewed PR
switches it. The author wrote the methods, floors and dates without reading the settled forecasts or their outcomes.
Amended again on 2026-11-23 by the session that wrote the code (`lab/research/studies/ai_blend.py`,
`lab.predmarkets.calibration.versus_raw`), still before any fit: the rules under "Amendment 2026-11-23" below. That
author read no settled forecast, outcome or `forecast_outcomes` row; the code was tested on synthetic rows only.
The 2026-11-21 text is commits `ae82f710` and `691c3bb0` on `origin/claude/ai-blend-prereg`; the code's research
review (#3422) added the last block of rules below, also before any fit.

**Question.** The forecaster's settled record is behind the Kalshi mid (E8 framing, `ai_calibration_preregistration.md`),
and nothing in `lab/` or `ops/` learns from past forecasts. Does a forecast that gives the AI's probability the weight
its record earns beside the market price, or a recalibrated AI probability, score better than the raw AI probability
on events it has not been fitted to? Methods: logit pooling of a forecast and a price (Ranjan & Gneiting 2010,
"Combining probability forecasts", JRSS B 72(1); Satopää et al. 2014, "Combining multiple probability predictions
using a simple logit model", IJF 30(2)) and Platt (1999) scaling, shrunk toward no change because the fit set is small.

**Relation to E8.** E8 (`ai_calibration_preregistration.md`, looks on or after 2027-01-15 and 2027-02-16) scores the
raw forecast against the mid and is unchanged. This measurement uses the same recorded pairs but never reads E8's
statistic, interval or skill before E8's final look: its own one look is on or after **2027-03-01**, and between now
and then it reports counts only. Neither result overrides the other; both are reported.

## Data (code: `lab/predmarkets/calibration.py`, `lab/scanners/engine.py` `forecast_outcomes`)
- **Scored pairs** are E8's: a `seed`, `set` or `move` history entry `{at, p, mid}` of a forecast with an outcome of 0
  or 1, one row per market ticker after E8's dedupe (the row whose first history entry is earliest, across writers),
  families as E8's `FAMILY_GROUPS`.
- **Fit rows** are the forecaster's settled `forecast_outcomes` records (`ai_p`, `market_p`, `outcome`), the record
  the scorecards served before E8's history existed. Corrected 2026-11-23 (review of #3422): the pair is not "at the
  forecast" but the last two-sided mark before settlement (`engine._scoring_mark`), and the analyst's rows
  (`analyst-` ids, another forecaster with no E8 history) are left out. The mid is sharpest just before settlement,
  so the fit is biased toward a small `w`: an untested blend arm (`w = 0`) is a likely outcome, and it is a result.
- `ops/jobs/forecaster.py` and the history schema do not change: a change there would open a new E8 prompt version
  mid-sample (`lab/forecasts/PLAYBOOK.md`). `q` and `r` are fixed functions of `(p, mid)` and the frozen maps, computed
  only by this measurement's scoring code (beside `versus_market`), at the look; the `job-review` section shows
  counts only before it. That is the shadow record.

## Fit set and frozen maps (fitted once, after this file merges, never refitted inside the window)
- **Fit set:** the `forecast_outcomes` rows whose market settled on a day before E8's `window_start` (E8 counts those
  outcomes and never scores them), one row per market ticker (the earliest), weighted one each. It is disjoint from
  every ticker E8 scores by construction. Its size is read only by the fitting code and recorded with the maps; this
  file does not know it (the served record showed about 19 settled rows on 2026-11-21, a count, not a fit).
- **(a) Blend:** `logit(q) = (1 - w) logit(mid) + w logit(p)`, with `w` in `{0, 0.1, ..., 1.0}` chosen by the lowest
  mean Brier of `q` on the fit set (`market_p` as `mid`, `ai_p` as `p`); a tie goes to the smaller `w`.
- **(b) Recalibration:** `logit(r) = alpha + beta logit(p)`, minimising, over the fit set's tickers,
  `sum_t logloss(o_t, sigmoid(alpha + beta logit(p_t))) + 1.0 x (alpha^2 + (beta - 1)^2)` (summed, not averaged, so
  the penalty weighs as one ticker), by `scipy.optimize.minimize` (BFGS, gtol 1e-8) from `(0, 1)`.
- Probabilities are clipped to [0.01, 0.99] only inside a logit; `p`, `mid`, `q` and `r` are Brier-scored as produced.
- The fitted `w`, `alpha`, `beta`, the fit set's ticker count and a sha256 of its pairs are committed in
  `lab/results/ai_blend_fit.json` before any pair in the window is scored.
- **A degenerate arm runs no test.** If the fit set has fewer than 10 tickers, both arms are recorded "not fitted" and
  nothing is tested: the follow-up is a v2 pre-registration that fits on E8's scored sample after E8's final look
  (2027-02-16), when it is no longer blind, and scores forward from then. If the grid picks `w = 0`, `q` is the mid and
  arm (a) is E8's own question (reported under E8, not here); if the penalised fit returns `beta = 1, alpha = 0` within
  1e-6, `r` is `p` and arm (b) cannot differ. A degenerate arm is recorded and not tested, and the other arm takes the
  full one-sided 2.5%.

## Shadow record
`q` (blend) and `r` (recalibrated) are computed from each recorded `(p, mid)` pair and the frozen maps by the scoring
code, as "Data" says; the forecaster's job and its history are unchanged. Nothing that trades reads `q` or `r`.
(Corrected 2026-11-23: this section still described the job recording `q` and `r`, which the review's answer 2 had
already removed from "Data".)

## Amendment 2026-11-23 (before any fit; cases the text above left open)
- "The earliest" fit row of a ticker is the one with the earliest `resolved_at`, then the lowest `forecast_id`. A row
  with a missing `ai_p` or `market_p`, either outside [0, 1], or an outcome other than 0 or 1 is not in the fit set.
- The blend's "lowest mean Brier" is compared after rounding to 12 decimals, so a floating-point difference is a tie.
- The fit runs in the research environment (scipy is a research dependency only); applying the maps and scoring need
  no scipy and live beside E8's code.
- "The committer time of `ai_blend_fit.json` on `origin/develop`" is the UTC committer time of the first commit that
  added the file. A ticker's "first scoreable pair" is its earliest `seed`, `set` or `move` entry with a probability
  and a mid in [0, 1]. Until the file is committed nothing is counted.
- The fit refuses to run twice (the file exists), and the look takes a `HOLDOUT_REVIEW` reference like every look.
- "E8 statistic not worse" (bar 3) is `<=` on the two point estimates over the same tickers.

Added after the code's research review (#3422), before any fit:
- "The earliest" fit row is the ticker's earliest *valid* row: an invalid earlier row is skipped, not the ticker.
- `w = 1` is degenerate too: the blend is then the raw forecast clipped to [0.01, 0.99]. It is recorded and not
  tested, and the other arm takes the full one-sided 2.5%.
- The recalibration uses the point BFGS returns whatever its `success` flag (at gtol 1e-8 it can stop on precision
  loss at the optimum); the gradient norm there is recorded. Inside the fit's log loss a probability is clipped to
  [1e-12, 1 - 1e-12].
- The window rule for duplicate writers is the text's: a ticker is out when any writer's row of it has a scoreable
  pair before the fit's commit, not only the kept row.
- The fit's commit is read on `origin/develop`, whichever checkout runs the read. Nothing is counted or scored
  unless the fit file in the working copy equals that committed copy and exactly one commit there has ever touched
  it: git is the record.
- v1 makes no per-prompt-version claim: the headline pools every version, and no per-version figure is computed.
- A method whose interval is below 0 but whose E8 statistic is worse than the raw forecast's (bar 3 fails) reads
  "no gain".

## Statistic and window
- Window: after E8's dedupe, tickers whose first scoreable pair is at or after the committer time of
  `lab/results/ai_blend_fit.json` on `origin/develop`, and whose `settled_at` day is before the look's date (as E8). A
  ticker with any pair before that time is out, whichever writer's pair is later. Outcomes before it are counted,
  never scored.
- Per ticker, the mean over its pairs of `d_raw = (x - o)^2 - (p - o)^2` for `x` in `{q, r}`; negative means the
  transformed forecast beats the raw one. Also reported beside it: `(x - o)^2 - (mid - o)^2` (E8's statistic for `x`).
- Interval: from 10,000 bootstrap resamples of whole families (seed 2983), the 97.5% percentile interval (the 1.25th
  and 98.75th percentiles) of the mean per-ticker `d_raw`: each method at one-sided 1.25% (two methods, Bonferroni from
  2.5%); a single tested method uses the 95% interval (one-sided 2.5%).
- Prompt versions: the headline pools every version, and v1 makes no claim about one version (amended 2026-11-23:
  no per-version figure is computed); a version change never refits the maps.

## The bar: the minimum settled sample before the blend may replace the raw forecast
At the one look (on or after 2027-03-01), a method **may replace the raw forecast** only if all hold:
1. at least **50 tickers in at least 20 families** settled in the window (E8's floors; the window is never extended);
2. the upper bound of its interval for `d_raw` is below 0 (it beats the raw forecast);
3. its E8 statistic against the mid is not worse than the raw forecast's (point estimate).
If both methods pass, the blend (a) is chosen, as the simpler use of the market price. Otherwise the result is
"no gain", "worse than raw" (lower bound above 0) or "insufficient" (floors not met). A pass is input to a separate
risk-reviewed PR that would switch what the trader reads; this measurement never switches it. That PR has to say that
reading `q` narrows the AI-against-mid gap the trader's edge rung trades on.

## Power, honestly
With E8's planning SD of 0.12 per ticker, 50 tickers resolve a mean `d_raw` of about 0.05 at one-sided 1.25% and 80%
power, times the family design effect (E8's `_needed`, floored at 1). Since `|d_raw| <= |x - p| x |x + p - 2o|`, the
gap shrinks as `w` or `beta` near 1, so 0.12 is loose and only a large miscalibration of the raw forecast (a
confident forecaster the blend pulls toward the market) can pass. "Insufficient" or "no gain" is the expected result, and it is a result.

## Cannot conclude
That the blend or the recalibrated forecast beats the market (that is E8's question, for `q` and `r` reported
alongside only); anything about events the forecaster did not choose, other models or prompts, or real money.
