# E8: the AI forecaster's calibration against the market, measurement pre-registration v2

Status: **pre-registered 2026-11-15, amended 2026-11-15 after the research review on #2892 (before any window record
existed); statistic NOT RUN on production data.** Issue #2801, evidence step E8
(`.claude/plans/2026-11-14-evidence-program.md`), sized by question 6 of `docs/research/2026-11-14-forward-plan.md`.
Measurement only: no trial of a strategy, no verdict, no order, no size. The author wrote the bars and floors without
reading the settled forecasts or the served track record; the code is tested on fixtures only
(`tests/predmarkets/test_calibration.py` `VersusMarket`, `ops/tests/test_jobs.py`).

**Question.** Are the desk's AI forecasts on settled binary Kalshi events better calibrated than the Kalshi mid at the
moments the forecasts were set? Framing: Halawi et al. (2024, arXiv 2402.18563) score a language-model system at Brier
0.179 against the crowd's 0.149; liquid markets are the hard baseline (`lab/forecasts/PLAYBOOK.md` "Rules").

**Relation to `ai_calls_preregistration.md`.** Its arm (a) stays as written: its own window, its t of 2 clustered
by Kalshi event, its Holm step over three arms. E8 is a separate measurement on overlapping records, with its own
statistic and looks. It does not enter arm (a)'s Holm step and neither result overrides the other; both are reported.

## What is recorded (code: `ops/jobs/forecaster.py` `log_pair`, `start_history`, `tracked`)
- Each forecast carries an append-only `history`: one `{at, action, p, mid}` entry per `seed`, `set`, `move` and
  `retire`, with the probability and the live Kalshi mid at that moment; at most 40 entries, later ones dropped.
- `seed`: on the first run after this ships, every active forecast with a live mid gets its current pair, once.
  `set`: a new event. `move`: a move that passed its guards. `retire`: logged, not scored (the probability is withdrawn).
- A retired forecast with a history keeps its market read every run until it settles; the outcome is recorded on it
  and its pairs are scored like any other. Moving toward the market or retiring cannot remove a pair already logged.
- An owner-run session that sets, moves or retires a forecast appends the same entry by hand (`lab/forecasts/PLAYBOOK.md`).

## Statistic (code: `lab/predmarkets/calibration.py` `versus_market`, `counts`, constants `E8_*`)
- Per pair: `d = (p - o)^2 - (mid - o)^2`, outcome `o` 0 or 1. Every `seed`, `set` and `move` pair is scored. Per
  ticker, the mean `d` over its pairs, so each ticker weighs one whatever the number of moves. Negative beats the market.
- One row per market ticker across writers: the row whose first history entry is earliest. A ticker with an outcome
  and no scoreable pair is counted as "no history" and never scored from its last stored pair.
- Reported at a look: tickers `n`, families, the mean of the per-ticker `d`, the skill score `1 - sum BS_ai / sum
  BS_market` over tickers, and a 95% percentile interval from 10,000 bootstrap resamples of whole families (seed 2801).
- Family: related series are one family by prefix (`FAMILY_GROUPS`: CPI with CPI year-on-year and core, FED with
  FEDDECISION and RATECUT, every daily high and low temperature series, GDP, the jobs series, PCE, gas); any other
  ticker's family is its series, the text before the first `-`.

## Event set and window
Every row in the served copy (`GET /api/forecasts`), active writer or owner session, with an outcome of 0 or 1,
`settled_at` on or after the window start and before the look's date. The window starts on 2026-11-20 (`E8_START`),
or the day after the first history entry if that is later (`window_start`): it opens only once production records
every pair. Outcomes before it are counted, never scored.

## Looks
- **Look 1, on or after 2027-01-15**: tickers settled from the window start through 2027-01-14.
- **Look 2 (final), on or after 2027-02-16**: tickers settled from the window start through 2027-02-15.
- Each look ends **skill** (upper bound of the 95% interval below 0), **worse than the market** (lower bound above 0),
  **no skill**, or **insufficient** (fewer than 50 tickers or fewer than 20 families: a percentile bootstrap over
  fewer clusters gives intervals too narrow). Two looks at 2.5% one-sided each keep the familywise error for "skill"
  at 5% (Bonferroni). The window is never extended to reach a floor.
- Between looks the weekly `job-review` section prints counts only: tickers, families, versions, duplicates, no
  history, retired still tracked, and the events still needed on the planning SD. No difference, interval or skill.
  On or after a look it prints that look's result with the look's cutoff applied.

## Power, honestly
The "events needed" line uses `ceil(((1.960 + 0.842) * s / delta)^2 * deff)`, one-sided 2.5% and 80% power, with
`s` the planning SD 0.12 (between looks always; at a look the observed SD once 20 tickers are scored, with the design
effect from the family bootstrap, floored at 1, from 5 families). `delta` 0.02 and 0.01 are **planning bounds, not
plausible effects**. A move or a new event must end within 0.15 of the mid (`MAX_MOVE`), and a forecaster that knows
the true probability gains only the square of the market's error: a gain of 0.02 needs the market wrong by about 0.14
on average, 0.01 by about 0.10. A realistic edge (the market off by 0.03 to 0.05) gains 0.001 to 0.0025 and needs
several thousand to tens of thousands of tickers. Since `|d| <= |p - mid| * |p + mid - 2o|`, 0.12 is likely high, which
overstates the events needed. "Insufficient" at both looks is the expected result, and it is a result.

## Prompt versions are trials
- A version is the pair (`model`, `prompt_version`) stamped on each forecast. The in-service `prompt_version` is the
  last commit to `ops/jobs/forecaster.py`, so a code change also opens a version: it over-counts, the safe direction.
- The headline pools every version: one pre-registered trial, no version picked after the fact.
- A claim about one version, or one version against another, is a secondary test at 2.5% divided by the number of
  versions that scored a ticker in the window, under the same floors.
- A version runs until its stated sample is complete: `docs/routines/README.md` "Prompt versions are trials".

## What each outcome changes
Nothing trades on it. Skill would be an input to a new pre-registered experiment (for example the cheap-contract bias
the plan names, question 6); no skill, worse or insufficient changes nothing.

## Cannot conclude
Skill on events the forecaster did not choose (it picks its markets); anything about the AI-ideas or ratings sleeves;
anything about real money; whether another model or prompt would do better than the pooled record.
