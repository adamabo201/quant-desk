"""Overlap kill-check for sector-residual-momentum (queue row 30), pre-registered in its toml and run before develop.

    python -m lab.research.studies.sector_residual_overlap      # dev window only; writes lab/results/sector_residual_overlap.json

Is residual momentum just sector momentum? At each monthly check inside dev (every 21st row, the schedule both rules
trade on), the top-k set by residual momentum is compared with sector_momentum's top-k set at its dev-selected config
(lab/results/sector-momentum.json: lookback 126, skip 21) with the same k and no trend filter. The toml stops the row
if the share of held slots in common is above 70% for every k. It records the mean 13-week T-bill over the dev dates
too. No return of the rule is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES
from lab.research.studies.sector_52w_overlap import picks

EXPERIMENT = 'sector-residual-momentum'
COMPARATOR = 'sector-momentum'
OUT = registry.RESULTS / 'sector_residual_overlap.json'
LIMIT = 0.70


def overlap(res: list[frozenset], mom: list[frozenset], k: int) -> dict:
    both = [(a, b) for a, b in zip(res, mom) if len(a) == k and len(b) == k]
    n = len(both)
    if not n:
        return {'identical': None, 'slots_in_common': None, 'checks': 0, 'over_limit': False}
    slots = sum(len(a & b) for a, b in both) / (n * k)
    return {'identical': round(sum(a == b for a, b in both) / n, 4), 'slots_in_common': round(slots, 4),
            'checks': n, 'over_limit': slots > LIMIT}


def study(exp: registry.Experiment | None = None, prices: dict | None = None, mom_config: dict | None = None,
          tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end] for field, v in prices.items()}  # never a holdout row, as develop
    fixed = exp.fixed
    every = fixed['rebalance']
    if mom_config is None:
        mom_config = json.loads((registry.RESULTS / f'{COMPARATOR}.json').read_text())['selected']
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'comparator_config': mom_config,
                 'top': {}}
    for k in exp.grid['top']:
        res = STRATEGIES[exp.strategy](p, top=k, **fixed)
        mom = STRATEGIES['sector_momentum'](p, lookback=mom_config['lookback'], skip=mom_config['skip'], top=k,
                                            rebalance=every, trend_filter=False, market=fixed['market'])
        out['top'][str(k)] = overlap(picks(res, every, start, end), picks(mom, every, start, end), k)
    out['all_over_limit'] = all(v['over_limit'] for v in out['top'].values())
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('overlap ' + ' '.join(f"k{k}={v['slots_in_common']}" for k, v in out['top'].items())
          + f" stop={out['all_over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
