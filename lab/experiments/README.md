# lab/experiments
> Purpose: which trading ideas are pre-registered, each as one experiment file the research gate runs.
> Owner: quant-researcher · Last reviewed: 2026-11-15

## What's here
| Entry | What |
|---|---|
| `<name>.toml` | one pre-registered idea: a one-sentence hypothesis, the strategy, its grid, costs and windows |
| [`QUEUE.md`](QUEUE.md) | the ideas waiting to be pre-registered, in order |
| [`AGENTS.md`](AGENTS.md) | the research method: new idea, trials, the idea loop, costs, forecasts and alternative data |

A toml goes through `develop` (every configuration a trial in `lab/results/trials.jsonl`), then one holdout look,
then a verdict in [`lab/results/leaderboard.json`][board]. How each step works, what it records and what it refuses:
[the research gate][gate]. The bars live in `registry.DEFAULT_PROMOTION` and `registry.INCUBATION`
(`lab/research/registry.py`); the shares, caps and kills of what trades in `live.MAX_SLEEVE_SHARE`,
`live.ALLOCATION_CAPS` and `live.SLEEVE_KILLS` (`lab/trading/live.py`). Read them there, never from a doc. A toml
with no `trial_family` is deflated by its strategy family until its holdout look: the "Default family" rule in
[the research gate][gate] step 2 (#2244). A toml registered on or after 2026-11-24 is deflated on returns over
T-bills, and `develop` refuses it when the T-bill series does not cover its dev window (ADR 0042 A, same step); with
fewer than five configurations of its own it must be deflated by its idea family; a frozen replication names its
parent and is deflated at least as the parent was (ADR 0042 C, same step). Its own develop bars beyond the DSR,
a yearly return over T-bills and a Sharpe margin over the benchmark, go in `[promotion]` as
`min_dev_excess_over_cash` and `min_dev_sharpe_vs_benchmark` (ADR 0042 B, [the research gate][gate] step 4). A new
backtest or discovery toml must carry `registered = "YYYY-MM-DD"` (its commit date), holdout or not (#3598); since
[ADR 0040][spent] was accepted (2026-11-24), a backtest or discovery toml whose holdout overlaps a spent window needs a forward
holdout (start on or after `registered` and the rule date, a pinned end):
`python -m lab.research.spent_windows <name>` says whether yours does. The holdout stays the one in the toml's first
commit (#3594): to change it, register a new toml under a new name.
The gate also refuses a holdout that starts on or before the develop end (both slices include their ends) and a
pinned holdout with fewer rows than its `min_holdout_days`, which could never pass (`registry.window_problems`, #3537).
`develop` refuses, before any trial is written, a development window its data does not cover: the universe with
closes on under 80% of the window's sessions (`registry.HISTORY`), or a configuration with returns on under half
of them (`registry.DEV_RETURNS`, #3548) or with an infinite return (#3601). A first holdout look is refused before
any data loads, `--force` or not, when the results file already holds a verdict and no holdout (#3608; reopened only
by a new toml) or the selected configuration misses its develop bar (#3621; reopened when develop is re-run after a
genuine data or develop fix and clears the bar, otherwise by a new toml); [the research gate][gate] step 3.

## How to run and test
Heavy runs go through the owner's PC runner (ADR 0034), which opens the results PR:

```bash
ops/pc/research_local.sh develop <name>     # the development window, every configuration a trial
HOLDOUT_REVIEW='#<n>' ops/pc/research_local.sh holdout <name>   # the one look, after its research-review
ops/pc/research_local.sh study <study>      # python -m lab.research.studies.<study>
python -m lab list                          # verdicts, read locally from the registry
python -m lab reassess                      # recompute verdicts from stored holdouts, no new look
```

`ops/pc/trials_guard.py` refuses a commit that edits, reorders or shrinks `trials.jsonl`. The gate's tests,
`tests/research/` and `tests/test_holdout_review.py`, run in the lab suite ([`CLAUDE.md`][run] "Run, test, deploy").

## See also
- [The research gate][gate]: develop, the holdout look, PASS, INCUBATE, baselines, perps and shorts.
- [`AGENTS.md`][rules] "Research rules": the rules that bind what trades.
- [Explore tier protocol][explore]: forward trading of FAIL and new ideas, never research evidence.
- [Research decisions][adr]: the ADRs behind the gate.

[board]: ../results/leaderboard.json
[gate]: ../../docs/reference/research-gate.md
[run]: ../../CLAUDE.md
[rules]: ../../AGENTS.md
[explore]: ../explore/PROTOCOL.md
[adr]: ../../docs/decisions/
[spent]: ../../docs/decisions/0040-spent-holdout-windows-take-forward-holdouts.md
