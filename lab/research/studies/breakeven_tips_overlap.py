"""Overlap kill-check for breakeven-tips-rotation (queue row 31), pre-registered in its toml and run before develop.

    python -m lab.research.studies.breakeven_tips_overlap      # dev window only; writes lab/results/breakeven_tips_overlap.json

Is the breakeven rule a re-run of price momentum between the same two funds? For each grid trial, at each monthly check
inside dev (every 21st row with an IEF close, the schedule the rule trades on), the trial's state (TIP held or not) is
compared with the momentum state "TIP's trailing 126-session return is above IEF's" at the same close. The toml stops
the row if every trial agrees with it on more than 80% of checks. It records the mean 13-week T-bill over the dev dates
too. No return of the rule is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'breakeven-tips-rotation'
OUT = registry.RESULTS / 'breakeven_tips_overlap.json'
LIMIT = 0.80
MOMENTUM = 126


def study(exp: registry.Experiment | None = None, prices: dict | None = None, series_loader=None,
          tbill: pd.Series | None = None) -> dict:
    """``series_loader`` and ``tbill`` replace the FRED snapshot and Yahoo ^IRX in tests."""
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    full = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    close = full['close']
    checks = close.index[close['IEF'].notna()][::exp.fixed['rebalance']]
    window = lambda s: s.reindex(checks).loc[start:end]  # noqa: E731
    trail = close.pct_change(MOMENTUM, fill_method=None)
    momentum = window((trail['TIP'] > trail['IEF']).astype(float).where(trail.notna().all(axis=1)))
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'momentum_sessions': MOMENTUM,
                 'checks': int(momentum.notna().sum()), 'momentum_tip_share': round(float(momentum.mean()), 4),
                 'lookback': {}}
    extra = {'series_loader': series_loader} if series_loader else {}
    for lookback in exp.grid['lookback']:
        state = window((STRATEGIES[exp.strategy](full, lookback=lookback, **exp.fixed, **extra)['TIP'] > 0)
                       .astype(float))
        both = momentum.notna()
        agree = round(float((state[both] == momentum[both]).mean()), 4)
        out['lookback'][str(lookback)] = {'agreement': agree, 'tip_share': round(float(state.mean()), 4),
                                          'over_limit': agree > LIMIT}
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
