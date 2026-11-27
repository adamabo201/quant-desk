"""Family-level Deflated Sharpe (program 2026-10-07, resolution 4; #613).

    python -m lab.research.studies.family <experiment>      # the selected dev config's DSR against its family's trials

An experiment's own DSR deflates by its own trials only. A new idea built from components the desk already tried
(trend, momentum, regime) inherits their search: the family DSR deflates the selected configuration's dev returns by
the expected maximum Sharpe of every distinct trial of the named family experiments (``lab.research.registry.trial_rows``, so
identical re-runs do not count and rows without a per-period Sharpe, such as study diagnostics, are skipped). It is
the single implementation until registry tightening (#623) moves it into the registry as ``trial_family``. Read-only:
it appends no trial and changes no verdict.

The DSR reads the family from one read of trials.jsonl (``family_ledger``) and returns what it read with it
(``ledger_snapshot``: the ordered distinct rows by their position in the file, each row's sha256 and the Sharpe used,
their hash and the effective N), so a report can name the exact family it evaluated. New trials are never frozen out:
a later read that includes them is a different snapshot.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math

import pandas as pd

from lab.research import metrics, registry

# The ETF trend/momentum/regime family named in #613 and both consensus tomls' notes; discovery candidates join it
# when they exist (program resolution 4).
ETF_TREND = ('etf-sma-trend', 'etf-sma-trend-atr-stop', 'etf-sma-trend-ls', 'etf-sma-trend-volmanaged', 'etf-tsmom',
             'etf-tsmom-ls', 'multi-asset-trend-ls', 'dual-momentum', 'sector-momentum', 'vix-term-regime-ls',
             'sma-trend-broad-replication', 'momentum-turning-points', 'commodity-trend-carry-ls',
             'country-momentum-ls', 'sector-rs-ls')
CONSENSUS = ('consensus-etf-vote', 'consensus-etf-vote-ls')
FAMILIES = {'etf-trend': ETF_TREND + CONSENSUS}
MEMBER_OF = {name: family for family, names in FAMILIES.items() for name in names}


def family_of(name: str) -> tuple[str, ...]:
    if name not in MEMBER_OF:
        raise SystemExit(f'{name}: not in a named family ({", ".join(FAMILIES)})')
    return FAMILIES[MEMBER_OF[name]]


def family_ledger(names) -> list[tuple[int, dict]]:
    """The distinct trial rows of the ``names`` experiments from one read of trials.jsonl, as (position, row): per
    experiment what ``registry.trial_rows`` keeps (``registry.distinct_trials``), experiments in ``names`` order, rows
    in file order. The position is the row's place among the file's rows (append-only: it never moves)."""
    rows = registry._trial_rows()
    out = []
    for name in names:
        mine = [(i, row) for i, row in enumerate(rows) if row.get('experiment') == name]
        kept = {id(row) for row in registry.distinct_trials([row for _, row in mine])}
        out += [(i, row) for i, row in mine if id(row) in kept]
    return out


def _sr(row: dict) -> float | None:
    s = row.get('sr_per_period')
    return float(s) if isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(s) else None


def _sha256(x) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def family_srs(names, ledger=None) -> dict[str, list[float | None]]:
    """{experiment: per-period Sharpes of its distinct trials}, from ``ledger`` (else one read). A None or nonfinite
    Sharpe is kept as None: the trial counts in the DSR's N, never in its variance (#2113)."""
    out = {name: [] for name in names}
    for _, row in family_ledger(names) if ledger is None else ledger:
        out[row['experiment']].append(_sr(row))
    return out


def ledger_snapshot(names, ledger) -> dict:
    """The family rows a DSR read: ``rows`` = [position, experiment, Sharpe used (None: skipped), row sha256] in the
    order read, ``sha256`` over the exact (position, row) pairs, ``n`` the deduplicated N (every row, None Sharpes too)."""
    entries = [[i, row['experiment'], _sr(row), _sha256(row)] for i, row in ledger]
    return {'experiments': list(names), 'distinct_rows': len(entries), 'n': len(entries),
            'sha256': _sha256([[i, row] for i, row in ledger]), 'rows': entries}


def family_dsr(r: pd.Series, names) -> dict:
    """The DSR of the returns ``r`` against every distinct trial of the ``names`` experiments, with the ledger
    snapshot it read (``ledger``)."""
    ledger = family_ledger(names)
    by_name = family_srs(names, ledger)
    srs = [s for values in by_name.values() for s in values]
    emax = metrics.expected_max_sr(srs)
    return {'experiments': list(names), 'trials': len(srs), 'trials_by_experiment': {k: len(v) for k, v in by_name.items()},
            'expected_max_sr_per_period': round(emax, 6), 'expected_max_sharpe_ann': round(emax * math.sqrt(252), 4),
            'dsr': round(metrics.dsr(r, srs), 4), 'ledger': ledger_snapshot(names, ledger)}


def selected_dev_returns(name: str) -> pd.Series:
    """The developed experiment's selected configuration, re-simulated at its stressed cost on its dev window with
    prices cut at the dev end (no holdout row is read)."""
    exp, state = registry.Experiment.load(name), registry.load_state(name)
    if 'selected' not in state:
        raise SystemExit(f'{name}: run develop first')
    prices = {k: v.loc[:exp.dev[1]] for k, v in exp.prices().items()}
    return registry.simulate(exp, prices, state['selected'], exp.stress_cost_bps).net.loc[exp.dev[0]:exp.dev[1]]


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.family')
    ap.add_argument('experiment')
    args = ap.parse_args(argv)
    out = {'experiment': args.experiment, **family_dsr(selected_dev_returns(args.experiment), family_of(args.experiment))}
    print(json.dumps(out, indent=1))
    return out


if __name__ == '__main__':
    main()
