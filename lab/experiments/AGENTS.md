# Research method (lab/experiments)

Binding for every agent, moved from the root `AGENTS.md` (which keeps the holdout, PASS/INCUBATE, explore-tier and
short-limit rules because they bind what trades). The gate: `docs/reference/research-gate.md`, indexed by `README.md` here.

- New idea = new `lab/experiments/<name>.toml` with a one-sentence hypothesis naming the economic effect or paper. Never
  tweak a failed experiment and relabel it; a different hypothesis gets a new file.
- `develop` touches only the development window. Every configuration is a trial; `lab/results/trials.jsonl` is
  append-only; never delete trials to improve a Deflated Sharpe. A re-run on identical inputs is not a trial, one on
  changed data, code or window is (`registry.distinct_trials`); no row is deleted, only the count changes. The
  develop bar (`min_dsr`) is read on returns over T-bills, with a standard error on the autocorrelation-adjusted
  sample size (ADR 0042 F), for a toml registered on or after 2026-11-24 (ADR 0042 A;
  `docs/reference/research-gate.md` step 2); an earlier toml keeps its raw-return DSR. Such a toml with fewer than
  five configurations of its own takes its idea family's N and variance (`trial_family`, the strategy family or a
  copied `[deflation]`; a frozen replication names its parent and is deflated at least as the parent was, by
  whatever the parent was deflated by), else the gate refuses it (ADR 0042 C, same step). A develop bar beyond the
  DSR goes in `[promotion]`, never in `notes` only: `min_dev_excess_over_cash` and `min_dev_sharpe_vs_benchmark`
  (ADR 0042 B, `docs/reference/research-gate.md` step 4), which the registry enforces. The Sharpe margin is against
  the toml's `benchmark`: to compare with another portfolio (a 60/40, say) make it the benchmark; a max-drawdown
  develop bar cannot be enforced yet.
  A trial row on that basis (`sr_basis = "over_tbills"`) never deduplicates against a raw row of the same
  configuration: each counts.
- `develop` checks the selected configuration's signal for look-ahead and warm-up dependence
  (`lab/research/lookahead.py`, after freqtrade's lookahead- and recursive-analysis, #3264): re-run with the bars after
  eight sampled decision dates removed (a leg-based signal is cut per leg: an overnight leg after the prior close, an intraday leg at
  that date's open, a stop fill after its own bar), the signal on those dates
  must not move; re-run from two later starts, it must agree after the warm-up. It records `dev_lookahead` in
  `lab/results/<name>.json` (a holdout of an experiment developed before it runs it first) and the holdout records its
  status. `fail` refuses the holdout: a leak is fixed as a new experiment, a start-dependent signal the check misreads
  goes to an issue for the owner. A mismatch at any cut fails even when other cuts raised (#3537); `unchecked` (no
  mismatch, but a cut could not run, named in `errored`) does not block. Signals only; inputs a
  strategy loads itself are not cut; it never touches a holdout or verdict. Read-only audit:
  `python -m lab.research.lookahead <name>`.
- The nightly idea loop (`lab/research/local_ideas.py`, ADR 0036) only pre-registers and develops the local model's ideas;
  their one holdout is the research loop's, after the research-review checks the citation. Its development trials
  record `code_commit: null`, `input_provenance: "dirty"` on purpose (#3057): the loop writes the experiment's toml
  and its QUEUE row before it develops, so the checkout is never the commit alone, and `registry` never calls that
  pinned. An unpinned row always counts as a trial (`registry.distinct_trials`: no re-run of it is ever dropped from
  the count); the holdout runs after the PR merges, from a clean checkout, and is pinned.
- Costs are stressed: Alpaca crypto about 25 bp/side plus spread; Kalshi taker `ceil(0.07·C·P·(1−P))`. Prefer
  daily-or-slower horizons. A close-executed strategy must survive its signal computed ~15 minutes early
  (`lab/research/studies/ibs_timing.py`) before it goes live.
- A matched control (a no-move or no-signal comparison a bar is tested against) uses only what was known at the
  control's own minute. It never takes its side from a later move: its minute comes after the signal, or it carries a
  side of its own. Row 79's control bought the signal's side at the event's first calm minute, usually before the
  move, and scored 11c to 26c a contract above the trades (#3441); a control that earns money is the sign to look for.
- AI forecasts are data in `lab/forecasts/forecasts.json` under `lab/forecasts/PLAYBOOK.md`; code never rides along.
  Alternative data uses free sources first; a paid feed only after a free study shows an edge and the owner approves.
