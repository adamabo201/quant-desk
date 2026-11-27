"""Overlap kill-check for sector-52w-high-rotation (queue row 18), pre-registered in its toml and run before develop.

    python -m lab.research.studies.sector_52w_overlap      # dev window only; writes lab/results/sector_52w_overlap.json

Is nearness to the 52-week high just sector momentum? For each grid k, at each monthly check inside dev (every 21st
row of the price panel, the schedule both strategies trade on), the set of funds ``sector_52w_high`` holds is compared
with the set ``sector_momentum`` holds at its defaults (12-1 month return: lookback 252, skip 21) with the same k and no
trend filter, counted over checks where both hold k funds. If the sets are identical on more than 80% of checks for
every k, the toml stops the row as a re-run of sector momentum. It also records the mean share of slots in common
and the mean 13-week T-bill over the dev dates (``cash_hurdle.cash_rate``, Yahoo ^IRX), the basis of the toml's
develop bar of +2%/yr over bills. No return of the strategy is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'sector-52w-high-rotation'
OUT = registry.RESULTS / 'sector_52w_overlap.json'
LIMIT = 0.80


def picks(weights: pd.DataFrame, every: int, start, end) -> list[frozenset]:
    """The set of held funds on the check rows (every ``every``-th row of ``weights``, row 0 first) from ``start`` to
    ``end``."""
    rows = weights.iloc[::every].loc[start:end]
    return [frozenset(c for c, v in row.items() if v > 0) for _, row in rows.iterrows()]


def overlap(near: list[frozenset], mom: list[frozenset], k: int) -> dict:
    both = [(a, b) for a, b in zip(near, mom) if len(a) == k and len(b) == k]
    n = len(both)
    if not n:
        return {'identical': None, 'slots_in_common': None, 'checks': 0, 'over_limit': False}
    same = sum(a == b for a, b in both) / n
    slots = sum(len(a & b) for a, b in both) / (n * k)
    return {'identical': round(same, 4), 'slots_in_common': round(slots, 4), 'checks': n, 'over_limit': same > LIMIT}


def study(exp: registry.Experiment | None = None, prices: dict | None = None,
          tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end] for field, v in prices.items()}  # never a holdout row, as develop
    fixed = exp.fixed
    every = fixed['rebalance']
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'top': {}}
    for k in exp.grid['top']:
        near = STRATEGIES['sector_52w_high'](p, window=fixed['window'], top=k, rebalance=every)
        mom = STRATEGIES['sector_momentum'](p, lookback=252, skip=21, top=k, rebalance=every,
                                            trend_filter=False)
        out['top'][str(k)] = overlap(picks(near, every, start, end), picks(mom, every, start, end), k)
    out['all_over_limit'] = all(v['over_limit'] for v in out['top'].values())
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('overlap ' + ' '.join(f"k{k}={v['identical']}" for k, v in out['top'].items())
          + f" stop={out['all_over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
