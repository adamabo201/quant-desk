"""Overlap kill-check for macro-momentum-duration (queue row 26), pre-registered in its toml and run before develop.

    python -m lab.research.studies.macro_momentum_overlap      # dev window only; writes lab/results/macro_momentum_overlap.json

Is macro momentum just the curve-slope rule? For each grid trial, at each monthly check inside dev (every 21st row of
the price panel, the schedule both rules trade on), the trial's state (IEF held or not) is compared with
``curve_duration``'s at treasury-curve-duration's dev-selected config (its results file). Above 80% for every trial the
toml stops the row as a re-run of the slope rule. It also records how often each state holds IEF and the mean 13-week
T-bill over the dev dates (``cash_hurdle.cash_rate``, Yahoo ^IRX), the basis of the toml's develop bar of +1%/yr over
bills. No return of either rule is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'macro-momentum-duration'
SLOPE = 'treasury-curve-duration'
OUT = registry.RESULTS / 'macro_momentum_overlap.json'
LIMIT = 0.80


def study(exp: registry.Experiment | None = None, prices: dict | None = None, macro: dict | None = None,
          spread: pd.Series | None = None, slope_config: dict | None = None, tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    fixed = exp.fixed
    every = fixed['rebalance']
    macro = macro if macro is not None else {s: data.fred(s) for s in (fixed['growth_series'], fixed['inflation_series'])}
    if slope_config is None:
        slope_config = json.loads((registry.RESULTS / f'{SLOPE}.json').read_text())['selected']
    slope = STRATEGIES['curve_duration'](p, spread_loader=(lambda _s: spread) if spread is not None else None,
                                         **slope_config)
    checks = slope.index[::every]
    held = lambda w: (w['IEF'] > 0).astype(float).loc[checks].loc[start:end]  # noqa: E731
    base = held(slope)
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'checks': len(base),
                 'slope_config': slope_config, 'slope_ief_share': round(float(base.mean()), 4), 'need': {}}
    for need in exp.grid['need']:
        state = held(STRATEGIES['macro_momentum_duration'](p, need=need, macro_loader=macro.__getitem__, **fixed))
        share = round(float((state == base).mean()), 4) if len(base) else None
        out['need'][need] = {'agreement': share, 'ief_share': round(float(state.mean()), 4),
                             'over_limit': share is not None and share > LIMIT}
    out['all_over_limit'] = all(v['over_limit'] for v in out['need'].values())
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('overlap ' + ' '.join(f"{k}={v['agreement']}" for k, v in out['need'].items())
          + f" stop={out['all_over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
