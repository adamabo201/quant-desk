"""State kill-check for fed-policy-stance-equity (queue row 40), pre-registered in its toml and run before develop.

    python -m lab.research.studies.fed_policy_state   # dev window only; writes lab/results/fed_policy_state.json

Is the rule just a fixed holding? It counts the warm dev sessions (those with a usable target change behind them) in
the easing state and the number of state changes, from the signal alone; no returns of the rule are booked. The toml
stops the row if the easing share is under 10% or over 90%, or there are fewer than 6 state changes.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import registry
from lab.data import loaders as data
from lab.strategies.ls import fed_target, policy_state

EXPERIMENT = 'fed-policy-stance-equity'
OUT = registry.RESULTS / 'fed_policy_state.json'
LOW, HIGH, MIN_CHANGES = 0.10, 0.90, 6


def state_stats(state: pd.Series, start: str, end: str) -> dict:
    """Easing share and state changes over the warm sessions of ``state`` between ``start`` and ``end``."""
    s = state.loc[start:end].dropna()
    return {'sessions': int(len(s)), 'easing': int((s == 1.0).sum()),
            'share': round(float((s == 1.0).mean()), 6) if len(s) else None,
            'changes': int((s.diff().abs() > 0).sum())}


def state_stop(stats: dict) -> bool:
    share = stats['share']
    return share is None or share < LOW or share > HIGH or stats['changes'] < MIN_CHANGES


def study(exp: registry.Experiment | None = None, prices: dict | None = None, target_loader=None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    index = prices['close'].loc[:end].index   # never a holdout row, as develop
    state = policy_state(fed_target(target_loader or data.fred), index, exp.fixed['lag_sessions'])
    stats = state_stats(state, start, end)
    return {'experiment': EXPERIMENT, 'dev': [start, end], 'bounds': [LOW, HIGH], 'min_changes': MIN_CHANGES,
            'stop': state_stop(stats), **stats}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))
    print(f"state stop={out['stop']} share={out['share']} changes={out['changes']}")


if __name__ == '__main__':
    main()
