"""Overlap kill-check for bond-equity-cross-momentum (queue row 24), pre-registered in its toml and run before develop.

    python -m lab.research.studies.bond_equity_overlap      # dev window only; writes lab/results/bond_equity_overlap.json

Is the cross-asset equity leg just SPY's own trend? At each monthly check inside dev (every 21st row of the price
panel, the schedule ``bond_equity_xmom`` trades on), arm "equity"'s state (SPY held or not) is compared with SPY's own
12-month time-series momentum state (SPY's trailing 252-session return strictly above BIL's), counted over checks
where both are defined. Above 80% the toml stops the row as a re-run of the trend family. It also records how often
each state is on and the mean 13-week T-bill over the dev dates (``cash_hurdle.cash_rate``, Yahoo ^IRX), the basis of
the toml's develop bar of +2%/yr over bills. No return of the strategy is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'bond-equity-cross-momentum'
OUT = registry.RESULTS / 'bond_equity_overlap.json'
LIMIT = 0.80


def own_trend(close: pd.DataFrame, lookback: int, equity: str = 'SPY', cash: str = 'BIL') -> pd.Series:
    """1.0 where ``equity``'s trailing ``lookback``-row return is strictly above ``cash``'s, 0.0 where not, NaN
    before both are defined."""
    ret = close[[equity, cash]] / close[[equity, cash]].shift(lookback) - 1
    return (ret[equity] > ret[cash]).astype(float).where(ret.notna().all(axis=1))


def study(exp: registry.Experiment | None = None, prices: dict | None = None,
          tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end] for field, v in prices.items()}  # never a holdout row, as develop
    fixed = exp.fixed
    every, lookback = fixed['rebalance'], fixed['lookback']
    w = STRATEGIES['bond_equity_xmom'](p, arm='equity', lookback=lookback, rebalance=every)
    checks = w.index[::every]
    held = (w['SPY'] > 0).astype(float).loc[checks].loc[start:end]
    trend = own_trend(p['close'], lookback).loc[checks].loc[start:end]
    both = trend.notna()
    n = int(both.sum())
    share = round(float((held[both] == trend[both]).mean()), 4) if n else None
    out = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'checks': n, 'agreement': share,
           'equity_leg_on_share': round(float(held[both].mean()), 4) if n else None,
           'own_trend_on_share': round(float(trend[both].mean()), 4) if n else None,
           'over_limit': share is not None and share > LIMIT}
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print(f"overlap agreement={out['agreement']} stop={out['over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
