"""Overlap kill-check for copper-gold-duration (queue row 29), pre-registered in its toml and run before develop.

    python -m lab.research.studies.copper_gold_overlap      # dev window only; writes lab/results/copper_gold_overlap.json

Is the copper-to-gold rule a re-run of the lab's other duration-timing rules? For each grid trial, at each monthly check
inside dev (every 21st NYSE row, the schedule the rules trade on), the trial's state (IEF held or not) is compared with
treasury-curve-duration's (curve slope, its dev-selected config) and macro-momentum-duration's (macro momentum, its
dev-selected config). The toml stops the row if every trial agrees with either comparator on more than 80% of checks.
It records the mean 13-week T-bill over the dev dates too. No return of the rule is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'copper-gold-duration'
COMPARATORS = {'treasury-curve-duration': 'curve_duration', 'macro-momentum-duration': 'macro_momentum_duration'}
OUT = registry.RESULTS / 'copper_gold_overlap.json'
LIMIT = 0.80


def selected(name: str) -> dict:
    return json.loads((registry.RESULTS / f'{name}.json').read_text())['selected']


def study(exp: registry.Experiment | None = None, prices: dict | None = None, comparators: dict | None = None,
          tbill: pd.Series | None = None) -> dict:
    """``comparators``: name -> a weights frame over the dev panel (tests); by default each comparator's strategy at its
    dev-selected config on this panel (it reads its own committed FRED snapshots)."""
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    full = {field: v.loc[:end] for field, v in prices.items()}  # never a holdout row, as develop
    trade = {field: v[exp.universe] for field, v in full.items()}
    sessions = trade['close'].index[trade['close']['IEF'].notna()]
    checks = sessions[::exp.fixed['rebalance']]
    held = lambda w: (w['IEF'] > 0).astype(float).reindex(checks).loc[start:end]  # noqa: E731
    if comparators is None:
        comparators = {n: STRATEGIES[s](trade, **selected(n)) for n, s in COMPARATORS.items()}
    base = {n: held(w) for n, w in comparators.items()}
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT,
                 'checks': len(next(iter(base.values()))) if base else 0,
                 'comparator_ief_share': {n: round(float(b.mean()), 4) for n, b in base.items()}, 'lookback': {}}
    for lookback in exp.grid['lookback']:
        state = held(STRATEGIES[exp.strategy](full, lookback=lookback, **exp.fixed))
        agree = {n: round(float((state == b).mean()), 4) for n, b in base.items()}
        out['lookback'][str(lookback)] = {'agreement': agree, 'ief_share': round(float(state.mean()), 4),
                                          'over_limit': any(v > LIMIT for v in agree.values())}
    out['all_over_limit'] = all(v['over_limit'] for v in out['lookback'].values())
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('overlap ' + ' '.join(f"{k}={v['agreement']}" for k, v in out['lookback'].items())
          + f" stop={out['all_over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
