# The research gate
> Purpose: look up how an experiment runs through develop and its one holdout look, and what the gate records.
> Type: reference · Owner: quant-researcher · Audience: quant agents, research reviewers and the owner · Last reviewed: 2026-11-15

The rules that bind what trades are [`AGENTS.md`](../../AGENTS.md) "Research rules"; the research method is
[`lab/experiments/AGENTS.md`](../../lab/experiments/AGENTS.md). This page is the gate's mechanics. Every bar, share and
kill below is named by the code that owns it; read the value there, never from a doc.

## How an experiment runs
1. `python -m lab develop <name>`: runs the parameter grid on the **development window** only, with stressed costs.
   Every configuration is appended to `lab/results/trials.jsonl`; the count never resets. A re-run on evidenced
   identical inputs (fingerprints or a receipt) is kept in the file but not counted again (`registry.distinct_trials`).
   Each new row carries `data_fingerprint` (`sha256:` of `DATA_VERSION` and the loaded frames), `code_commit` (the
   clean checkout's full SHA, as holdout provenance below) and `input_provenance` (`pinned`, or why a fingerprint is
   null: `dirty`, `changed`, `unavailable`, `no data fingerprint`); a row with a null fingerprint always counts
   (#1939). Study writers get the same stamp through `registry.append_trials`, with `registry.input_fingerprint` of
   what they loaded; date-indexed frames are cut at the window's last day, and later data elsewhere can only add a
   trial. The stamp overrides a study's own commit (#2099). A configuration with an infinite return in the
   development window refuses the run before any statistic or trial row is computed (#3601); `metrics.effective_n`
   refuses one too, with an error that says so.
2. The best development configuration is picked automatically. Its **Deflated Sharpe Ratio** (Bailey & López de
   Prado) accounts for how many configurations were tried. A toml may name a `trial_family` (experiment names, or
   `campaign:<id>` for the trial rows of a campaign): the DSR then deflates by the family's distinct trials, with the
   variance floored at the experiment's own, so a family only tightens it. `[deflation]` `n_trials` and `var_floor`
   set an explicit N and variance floor (`metrics.expected_max_sr`); both can only lower the DSR. **Default family**
   (#2244, owner decision 2026-11-15, "new experiments only"): a backtest toml with no `trial_family` whose holdout
   has not been looked at deflates by its strategy family, every other committed backtest or discovery toml with the
   same `strategy` (`registry.strategy_family`), exactly as if it had declared them: N is the family's distinct trials
   and the variance is floored at the experiment's own. A floor alone would not deflate a one-trial grid, since
   `expected_max_sr` is 0 for N < 2. A recorded look keeps its stored DSR. A re-run of develop after a look keeps the
   default family develop recorded (`deflation.default_family`), with the members' rows cut at the look, so a DSR
   never rises because a look happened; a look recorded without one (every look before #2244) keeps its own trials
   (`registry.dsr_family`, `registry.dev_deflation`). The default family adds no `live = false` requirement. Discovery tomls and
   family tomls are committed with `live = false`; they are refused otherwise, and a separate risk-reviewed PR flips
   one live (#623). A trial row with no `sr_per_period` (a study row judged on its t-stat) gives no DSR:
   `registry.trial_srs` refuses it with an error naming the rows (#2110). **Over T-bills** ([ADR 0042](../decisions/0042-gate-proposals-and-the-april-2027-rule.md) item A,
   #3585): a backtest toml with `registered` on or after `registry.ADR_0042_FROM` (2026-11-24) gets its DSR on the
   selected configuration's returns over the 13-week T-bill (`metrics.excess_returns`), and every trial row it writes
   carries `sr_basis = "over_tbills"` and `sr_per_period_over_tbills` beside the raw `sr_per_period`; the state says
   `dev_dsr_basis`. `develop` refuses such a toml, before any trial is written, when the T-bill series does not cover
   its dev window (`registry._dev_tbill`, as `registry._excess` refuses a holdout). Raw-basis trials in its family
   (every row written before) are not recomputed: they count in N, and the variance of their recorded Sharpes floors
   the cross-trial variance (`deflation.raw_basis`), so the two bases never share one variance and the DSR is never
   looser than with the raw trials left out (it is not a rescoring of them over T-bills: their daily returns are not
   stored). The yield must be known on the first dev session with no gap over 10 days in the window. **Dependence**
   (ADR 0042 item F, #3589): the same tomls' PSR and DSR take their standard error on `metrics.effective_n`, n over
   the Newey-West (Bartlett) variance ratio of the returns, with `metrics.hac_lags` lags (the larger of the
   Newey-West 1994 rule of thumb and the Andrews 1991 AR(1) plug-in), the ratio floored at 1 and the PSR the lower
   of adjusted and nominal, so never more confident than nominal n; a minimum correction for very persistent
   dependence. `dev_dsr_se` records it. `dev_stats.psr` stays nominal, and study runners keep their own
   pre-registered statistic. **Small grids** (ADR 0042 item C, #3588): the gate refuses such a backtest toml
   whose own grid has fewer than `registry.SMALL_GRID` (5) configurations unless its DSR takes its idea family's N
   and variance: a declared `trial_family`, or else the default strategy family, holding at least five distinct
   trials besides its own, or `[deflation]` with `n_trials` of at least five plus its own configurations and a
   `var_floor` above 0, copied from the family the QUEUE names (`registry.small_grid_problems`). Discovery tomls are
   outside this rule on purpose: their grids are generated campaigns, deflated by `campaign:` families. A frozen
   replication keeps its one trial and names its parent as its `trial_family`. Such a thin grid's DSR is then
   floored (`registry.thin_grid_floors`) at each member's own deflation, resolved recursively
   (`registry.member_deflation`: the deflation its develop recorded, else its declared `trial_family`, default
   strategy family or `[deflation]`), with N at least that member's N plus its own trials and the variance at least
   that member's, and at the variance of every family trial but its own and of each member's own trials: it is
   deflated at least as its parent was, whatever the parent was deflated by. A member that cannot be resolved (a
   cycle, a missing or refused toml) refuses the toml. `develop` records the floor in `deflation`, and a recorded DSR
   reproduces from it. Beyond ADR 0042 C's wording (tighten-only, from the research review of #3609): a
   thin grid, which also means a grid of five or more whose own trials give fewer than five distinct Sharpes (a
   parameter that changes nothing), has its variance floored at the no-skill variance of one Sharpe estimate, 1 /
   the scored series' length in per-period units (the desk reality check's theory sigma, 1 / sqrt(years)
   annualised), so a soft family, a tiny copied `var_floor` or a padded grid cannot make the deflation vanish. A
   padded grid is known thin only once `develop` has its trials, so the gate admits it at load without resolving
   its family, and when a member of that family is missing, refused or in a cycle, `develop` refuses it: it appends
   the trials, then raises before it records a DSR or a state, so no DSR is ever recorded with less deflation
   (#3614). A static check of grid keys against the strategy's signature would not catch it earlier: a key the
   strategy does not take already fails at `develop`, and a padded key is one it takes and ignores. The
   desk-wide trial count stays report-only. A toml registered earlier, or with no `registered`
   date, keeps the raw-return DSR on the nominal sqrt(n - 1), unchanged.
3. `python -m lab holdout <name>`: evaluates that one configuration **once** on the untouched holdout window. A second
   look is refused unless forced, and a forced look fails the verdict. A holdout pinned in advance
   (`holdout = [start, end]`) is looked at only after its end: an earlier look needs `--force`, is recorded as
   `holdout.early_look` and fails the verdict, including every later look (#623). Every look, a forced one too, needs
   `HOLDOUT_REVIEW` set to its research-review (`#n` or a GitHub PR or issue URL), checked by
   `registry.holdout_review` before any data loads and recorded as `holdout.review` (#2184). A row not yet looked at
   is refused its look before any data loads, `--force` or not, with nothing written (`registry.holdout_refusal`,
   every toml whatever its `registered` date) when its results file already holds a `verdict` (a FAIL recorded at
   development, ADR 0042 B; #3608), reopened only by a new pre-registered experiment; or when its selected
   configuration misses its develop bar (`registry.dev_bar_check`, step 4, a DSR that is not a number included;
   #3621), reopened when develop is re-run after a genuine data or develop fix and clears the bar, otherwise only by
   a new pre-registered experiment. `verdict` applies the same develop bar, so such a look could only have been a
   FAIL; it is refused, not spent. A row already looked at is left to the second-look rules above: a data-fix re-look
   after a re-developed DSR fell below the bar runs, and `verdict` saves its FAIL. `holdout all` skips every
   experiment already looked at or refused this way, naming why, and refuses `--force`: a second or data-fix look is
   run by name.
4. **PASS** clears every bar of `registry.DEFAULT_PROMOTION` (development DSR, holdout Sharpe, t-stat, alpha t versus
   the benchmark, drawdown and length, all after stressed costs). An experiment's `[promotion]` table may only raise
   these bars. A lower value is refused at develop, holdout and reassess, and the leaderboard shows the experiment as
   ERROR, unless `registry.PROMOTION_ALLOWLIST` lists it (the overrides audited in #516) or it is the explore promotion
   route (`min_holdout_alpha_t = inf` and a pinned holdout end). Widening the allowlist edits a money path. An
   experiment whose selected development DSR is below its bar stops at develop and its holdout is never run: the
   leaderboard shows it as **FAIL** (`verdict_reason` `develop bar`, with `dev_dsr` and `dev_bar`), not DEVELOPED,
   while its results file is left as it is (#360). **Own develop bars** ([ADR 0042](../decisions/0042-gate-proposals-and-the-april-2027-rule.md)
   item B, #3586): a backtest toml registered on or after `registry.ADR_0042_FROM` may add two optional `[promotion]`
   keys (only from that date, since develop saves `dev_excess` for every such toml while older results files may lack
   it: 9 of the 10 recorded-FAIL files have none), each a finite number >= 0 (`registry.DEV_REPORT_BARS`): `min_dev_excess_over_cash`, the selected trial's
   stressed dev CAGR less the mean 13-week T-bill over its dev days (`dev_stats.cagr` - `dev_excess.rf_mean`, a yearly
   return: 0.01 is +1%/yr), and `min_dev_sharpe_vs_benchmark`, its stressed dev Sharpe less the benchmark's
   (`dev_stats.sharpe` - `dev_benchmark.sharpe`, both on raw returns over the dev window). `registry.dev_bar_check`
   adds them to the DSR bar, so `verdict` and the leaderboard apply the same rule; a missing block or value is a
   miss, never a pass. A missed one shows FAIL `develop bar` even over a saved verdict that is not FAIL; the saved
   verdict, which `live.passing()` reads, is not changed, and the gate warns (`registry.late_dev_bar`, in
   `gate_warnings` on the leaderboard row and at develop and holdout; a warning, never a refusal; #3621): since a first
   look below the bar is refused (step 3), that is a key added after the look or a develop re-run after it (until a
   data-fix re-look or `reassess` saves the FAIL), and a new develop bar is a new pre-registered experiment. An older or undated toml, or a non-backtest one, that sets either key is refused by
   the gate.
5. PASS strategies trade automatically on a **separate Alpaca paper account**, sharing the budget left after
   incubation sleeves in proportion to their stressed holdout Sharpe, each capped at `live.MAX_SLEEVE_SHARE`
   (`lab/trading/live.py`). An owner decision can cap one sleeve's share of equity after that rule
   (`live.ALLOCATION_CAPS`, with its reason and date); the freed weight goes to the named sleeves within the same cap
   and the rest stays in cash (`plan.allocation`, `limits.cash_share`); a cap may carry the incubation kill (`kill`),
   which then applies to that sleeve while the cap stands. The owner can also hold a PASS sleeve to a drawdown kill
   without a cap (`live.SLEEVE_KILLS`). Forward paper results are the final test.
6. **INCUBATE**: a strategy that clears every check except alpha significance, at the lower bars of
   `registry.INCUBATION`, trades a labelled paper allocation to gather forward evidence; it graduates on forward
   results and is killed at the sleeve drawdown that table names. `python -m lab reassess` recomputes verdicts from the
   stored holdouts without a new look.

**Robustness diagnostics** (#2700), reported beside the verdict and never a bar, a verdict, a cap or a kill
(`lab/research/robustness.py`; turning either into a bar is a separate pre-registered decision that may only tighten
the gate for new experiments):
- *Parameter neighbours.* A neighbour moves one grid axis one step (the adjacent value, numeric axes in value order)
  and keeps every other parameter. `develop` prints, writes on every trial row (`neighbours`) and saves for the
  selected configuration (`dev_neighbours`): how many there are, the share with stressed development Sharpe above 0,
  their median Sharpe and the configuration's own. A low share or a median far under the selected Sharpe marks an
  isolated spike. The leaderboard row carries `dev_neighbours`, from the trial rows of the current grid for an
  experiment developed before #2700.
- *Drawdown distribution.* A stationary block bootstrap (Politis & Romano 1994; mean block `MEAN_BLOCK` sessions,
  `REPS` paths, seed `SEED`, each path as long as the series) gives the max-drawdown `median`, the 95th percentile
  depth `p95` and `share_deeper` beside the single `historical` max drawdown. The row's `drawdown_bootstrap.holdout`
  is computed from the stored stressed holdout returns, never a new look: the baseline artifact (`source`
  `baseline`), else the saved equity curve (`equity_curve`; when it was downsampled, `sessions_per_return` > 1, the
  block is scaled to the same sessions and `historical` is the curve's, no deeper than `holdout_max_dd`).
  `drawdown_bootstrap.dev` is the selected configuration's development series, saved by `develop` from #2700 on
  (null until an experiment is developed again).
- *Random-entry null* (#3092). `develop` rotates each symbol's target weights of the selected configuration, within
  the development window, by a seeded random offset (`NULL_REPS` paths, seed `NULL_SEED`), so the holding spells keep
  their lengths, sizes, exposure and turnover and only their dates move, and re-costs each path at the stressed cost
  (Aronson 2006). `dev_random_entry` gives the configuration's Sharpe, the null's median and 95th percentile and its
  `percentile` among the paths: near the median the edge is the market exposure. A leg-based target (a leg strategy
  or an exit overlay) gives a `reason` instead; null until an experiment is developed again.
- *Grid edge* (#3092). `dev_grid_edge` lists the numeric grid axes on which the selected value is the smallest or the
  largest tested (a two-value axis always is), so the best value may lie outside the range; the leaderboard derives it
  from the stored selection for an experiment developed before.

**Spent holdout windows** ([ADR 0040](../decisions/0040-spent-holdout-windows-take-forward-holdouts.md), #2918;
Proposed, so off until the owner accepts it). A span is spent once the looks covering at least half of its days,
counted as the desk reality check counts them, exceed `spent_windows.look_limit`. That limit is the largest N whose
expected best zero-skill Sharpe on the span's current length stays below the gate's holdout Sharpe bar. Once
`registry.SPENT_WINDOW_RULE_FROM` is set, `registry.gate_problems` refuses a backtest or discovery toml whose holdout's
seen days were spent at registration. This applies to tomls outside `lab/research/spent_windows_baseline.txt`, or
whose holdout changed since it; only other experiments' looks count, and none after its own. A forward holdout is
not refused: `registered = "YYYY-MM-DD"` on or before its start, the start on or after the rule date, and a pinned
end. `registered` may not be before the toml's first commit. Every backtest or discovery toml outside the baseline
needs a valid `registered` (on or after the rule date, not in the future) even with no holdout
(`registry.registration_problems`, #3598), so ADR 0042 keys on it. `python -m lab.research.spent_windows [name ...]`
prints the recorded and forward windows' looks, years, limit and state, and what the rule says about the named tomls.

Every verdict is read from [`lab/results/leaderboard.json`](../../lab/results/leaderboard.json) (served at
`/api/research`); `python -m lab list` prints it.

## Holdout provenance
New registry holdouts record `holdout.evaluated_at_commit`, `evaluation_provenance` and `data_version`. A full commit
is recorded only when executable and config source is clean and the checkout is unchanged between registry import,
evaluation start and completion. Dirty, unavailable or changed checkouts keep the commit null; they do not change the
verdict. Known generated files in `lab/results/` (`.json`, `.jsonl`, `.csv`, `.md`, `.png`) and git-ignored caches
and logs do not dirty the source identity; new or modified code or config files still do. Run research in a fresh
process against a committed checkout. This is code and data-version provenance, not a hash of the market data or a
dependency lock. Historical holdouts remain unpinned: loading, reassessing or archiving one never invents its
evaluation revision, and no holdout is rerun to acquire it.

## Baselines
Authorized registry holdouts also export the already-computed stress net return series to
`lab/results/baselines/<sha256>.json`; `holdout.baseline` holds the reference or an explicit unavailable reason. These
immutable, full-resolution artifacts keep float precision, selected config and spec hashes, source revision and data
version, normalized price and funding hashes, costs, bounds and session labels. The exporter never downloads data or
reruns the strategy. The recorded look is saved before publication; a storage or provenance failure leaves the
baseline unavailable and does not permit another holdout look. The research runner stages `lab/results` recursively,
baseline artifacts included.

Calendar alignment is checked against the actual evaluation panel after the backtest's first trade and within the
requested holdout bounds. This is **not a complete-market-calendar certificate**: `lab.data.loaders` fills internal
missing bars and mixed panels keep exchange days, so band eligibility stays `unavailable` until a compatible complete
calendar and forward-accounting basis can be certified. `lab.research.baselines.read` checks artifact, config,
session and input-manifest hashes; optionally supply the consumed source hashes to compare their identity. Historical
chart equity points are never substituted for missing daily baselines, and no backfill or relook is authorized.
`lab.research.baselines.assess_readiness` reports what still blocks a baseline from forward bands.

## Studies and Kalshi ideas
Kalshi ideas are experiments too (`kind = "kalshi_study"`, e.g. `kalshi-weather-nws-pfm`): their study module
(`python -m lab.research.studies.<study>`) runs the rule grid on the discovery half, appends every rule to
`trials.jsonl`, looks at the holdout once, only under `--holdout` (or `--look`) with `HOLDOUT_REVIEW` through the same
`registry.holdout_review` (a re-run needs `--force` and is recorded as contaminated), and writes the verdict the
leaderboard shows. The terminal's **Research** page shows the leaderboard and, per row, the holdout equity curve
against its benchmark.

Three studies check the gate and the allocation, and none changes them: `python -m lab.research.studies.cpcv_gate`
re-scores the PASS and INCUBATE grids with combinatorial purged CV (`cpcv-gate-check`);
`python -m lab.research.studies.allocators` compares HRP with the live Sharpe rule (`hrp-allocator`);
`python -m lab.research.studies.discovery_null` calibrates the strategy-discovery survivor rule on synthetic zero-edge
and planted-edge campaigns (`discovery-null-calibration`, #615), using the discovery grammar, composition and
statistics in `lab/research/discovery/`; `--timing` estimates its runtime without data. All three need the
research-only extras, which the image never installs: `pip install --require-hashes --no-deps -r requirements-research.lock`.
`python -m lab.research.studies.desk_reality_check` (`desk-reality-check`, #2797) reads only recorded holdout looks:
per holdout window, the best Sharpe expected by luck from its looks (Bailey & López de Prado 2014) and a bootstrap
reality check on the stored series (White 2000; Hansen 2005). The board's report-only `luck_hurdle` field carries,
beside each PASS and INCUBATE, the window hurdle (`hurdle`) and the desk-wide one (`desk_wide_hurdle`,
`clears_desk_wide`), read from [`desk_reality_check.json`](../../lab/results/desk_reality_check.json) (`source`); the
Research page's "vs luck" column shows the window hurdle.
`python -m lab.research.studies.combined_book` (`combined-book`, #2798) backtests the book `live.passing()` builds, at
each sleeve's recorded config and stressed cost, with the sleeves' correlations, the number of independent effects in
them and the Sharpe-only weights against equal and inverse-volatility ones; seen through its components, report-only.
`python -m lab.research.studies.long_short` compares the long/short experiments with their long-only counterparts and
the live book.

Research harnesses are reusable, network-free helpers a pre-registered study can call; none appends a trial or sets a
verdict: `lab/research/studies/walk_forward.py` (rolling or anchored folds, choose on train, stitch the tests, a
fold-wise overfit rate; seeded `synthetic_prices` for dry runs), `lab/research/studies/implied_divergence.py` (an FOMC
market against the fed funds futures strip, FedWatch's method, and Kalshi/Polymarket pairs, after fees) and
`lab/research/studies/position_sizing.py` (Kelly on the edge over T-bills shrunk by its standard error, volatility
targeting, a soft and hard drawdown breaker). An idea that uses one is still a new `<name>.toml` through develop and
one holdout look.

## Shorts and perps
Shorts are negative weights (`lab/strategies/ls.py`). Backtests charge a borrow fee on overnight short exposure at the
stressed rates of `registry.BORROW` (override with `borrow = {default = ...}`) and report the long and short books
separately. `instrument = "perp"` models perpetual futures with historical funding (Binance USDT perps; where Binance
refuses the host, OKX's keyless history; each trial row records `funding_source` and `funding_from`, #359; a window
with days on which a symbol has no print, priced at the base rate, is flagged as `dev_funding_gap` or the holdout's
`funding_gap`, and such a holdout is refused unless `--force`, #473), and `proxies` backfills a young ETF from its
underlying. The live trader shorts only names Alpaca reports as shortable and easy to borrow, and never shorts spot
crypto.

Perps research plumbing (#624), off unless asked for: a strategy that names a `funding_signal` parameter receives, per
coin, the mean daily funding over the complete UTC days before its decision, lagged so every day it uses is known to
be complete (`registry.lagged_funding`, whose docstring holds the window and the completeness rule); it is read from
the source that prices the funding (refused otherwise). A `[funding_stress]` table stresses funding in develop and in
the holdout's stress run (an empty table uses `backtest.FUNDING_STRESS`; `long_pay`, `long_receive`, `short_pay`,
`short_receive` may only make it dearer). Each trial row records the table, a holdout whose table differs from
develop's is refused, and a data-fix re-look is clean only with the table the previous look was priced with.

## Adding a strategy
Write a function in `lab/strategies/library.py` that returns target weights using only data up to each day's close,
then add `lab/experiments/<name>.toml` and run it through develop and the holdout above.
