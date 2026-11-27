"""Overlap kill-check for inflation-momentum-commodities (queue row 33), pre-registered in its toml and run before develop.

    python -m lab.research.studies.inflation_momentum_overlap   # dev window only; writes lab/results/inflation_momentum_overlap.json

Is the inflation rule a re-run of DBC's own price trend? For each grid trial, at each monthly check inside dev (every
21st row with a DBC close, the schedule the rule trades on), the trial's state (DBC held or not) is compared with DBC's
trend state (its close above its 210-session simple moving average) at the same close. The toml stops the row if every
trial agrees with it on more than 80% of checks. It records the mean 13-week T-bill over the dev dates too. No return of
the rule is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'inflation-momentum-commodities'
OUT = registry.RESULTS / 'inflation_momentum_overlap.json'
LIMIT = 0.80


def study(exp: registry.Experiment | None = None, prices: dict | None = None, macro_loader=None,
          tbill: pd.Series | None = None) -> dict:
    """``macro_loader`` and ``tbill`` replace the FRED snapshot and Yahoo ^IRX in tests."""
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    full = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    close = full['close']
    checks = close.index[close['DBC'].notna()][::exp.fixed['rebalance']]
    window = lambda s: s.reindex(checks).loc[start:end]  # noqa: E731
    dbc = close['DBC'].dropna()
    sma = dbc.rolling(exp.fixed['sma'], min_periods=exp.fixed['sma']).mean()
    trend = window((dbc > sma).astype(float).where(sma.notna()).reindex(close.index))
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'sma_sessions': exp.fixed['sma'],
                 'checks': int(trend.notna().sum()), 'trend_dbc_share': round(float(trend.mean()), 4), 'filter': {}}
    extra = {'macro_loader': macro_loader} if macro_loader else {}
    for f in exp.grid['filter']:
        state = window((STRATEGIES[exp.strategy](full, filter=f, **exp.fixed, **extra)['DBC'] > 0).astype(float))
        both = trend.notna()
        agree = round(float((state[both] == trend[both]).mean()), 4)
        out['filter'][f] = {'agreement': agree, 'dbc_share': round(float(state.mean()), 4), 'over_limit': agree > LIMIT}
    out['all_over_limit'] = all(v['over_limit'] for v in out['filter'].values())
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('overlap ' + ' '.join(f"{k}={v['agreement']}" for k, v in out['filter'].items())
          + f" stop={out['all_over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
