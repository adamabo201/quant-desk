"""Overlap kill-check for fed-net-liquidity-equity (queue row 48), pre-registered in its toml and run before develop.

    python -m lab.research.studies.net_liquidity_overlap   # dev window only; writes lab/results/net_liquidity_overlap.json

Is the net-liquidity rule a re-run of SPY's own trend? For each grid trial, at each weekly check inside dev (every 5th
row, the schedule the rule trades on), the trial's state (SPY held or not) is compared with SPY's trend state (its close
above its 200-session simple moving average) at the same close. The toml stops the row if every trial agrees with it on
more than 80% of checks. It records the mean 13-week T-bill over the dev dates too. No return of the rule is computed
here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'fed-net-liquidity-equity'
OUT = registry.RESULTS / 'net_liquidity_overlap.json'
LIMIT = 0.80
SMA = 200


def study(exp: registry.Experiment | None = None, prices: dict | None = None, macro_loader=None,
          tbill: pd.Series | None = None) -> dict:
    """``macro_loader`` and ``tbill`` replace the FRED snapshots and Yahoo ^IRX in tests."""
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    full = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    close = full['close']
    checks = close.index[::exp.fixed['rebalance']]
    window = lambda s: s.reindex(checks).loc[start:end]  # noqa: E731
    spy = close['SPY'].dropna()
    sma = spy.rolling(SMA, min_periods=SMA).mean()
    trend = window((spy > sma).astype(float).where(sma.notna()).reindex(close.index))
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'sma_sessions': SMA,
                 'checks': int(trend.notna().sum()), 'trend_spy_share': round(float(trend.mean()), 4), 'lookback': {}}
    extra = {'macro_loader': macro_loader} if macro_loader else {}
    for lb in exp.grid['lookback']:
        state = window((STRATEGIES[exp.strategy](full, lookback=lb, **exp.fixed, **extra)['SPY'] > 0).astype(float))
        both = trend.notna()
        agree = round(float((state[both] == trend[both]).mean()), 4)
        out['lookback'][str(lb)] = {'agreement': agree, 'spy_share': round(float(state.mean()), 4),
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
