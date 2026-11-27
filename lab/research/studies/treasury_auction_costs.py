"""Costs kill-check for treasury-auction-cycle (queue row 36), pre-registered in its toml and run before develop.

    python -m lab.research.studies.treasury_auction_costs   # dev window only; writes lab/results/treasury_auction_costs.json

Can stepping out of IEF before 10-year auctions pay for itself? For each grid trial and each dev auction day that is a
session of the panel, the gross gain from stepping out is BIL's compounded return minus IEF's over the window sessions
(the ``window`` sessions ending at the auction day, close to close). The toml stops the row if, for every trial, the
mean gain is below the stressed cost of one switch out and back (four one-way trades at stress_cost_bps). It records
the mean 13-week T-bill over the dev dates too.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.paths import DATA_SNAPSHOTS

EXPERIMENT = 'treasury-auction-cycle'
OUT = registry.RESULTS / 'treasury_auction_costs.json'
SNAPSHOT = DATA_SNAPSHOTS / 'treasury_10y_auctions.json'


def window_gains(close: pd.DataFrame, auctions, window: int, start: str, end: str) -> pd.Series:
    """Per dev auction day: BIL's compounded return minus IEF's over the ``window`` sessions ending at it."""
    close = close[['IEF', 'BIL']].dropna()
    ret = close.pct_change()
    days = close.index[close.index.isin(pd.DatetimeIndex(pd.to_datetime(list(auctions))))]
    out = {}
    for d in days[(days >= pd.Timestamp(start)) & (days <= pd.Timestamp(end))]:
        i = close.index.get_loc(d)
        if i - window + 1 < 1:
            continue
        r = (1 + ret.iloc[i - window + 1:i + 1]).prod() - 1
        out[d] = r['BIL'] - r['IEF']
    return pd.Series(out, dtype=float)


def costs_stop(mean_gain: dict, cost: float) -> bool:
    """True when every trial's mean gain per auction is below one stressed switch out and back."""
    return all(v < cost for v in mean_gain.values())


def study(exp: registry.Experiment | None = None, prices: dict | None = None, auctions=None,
          tbill: pd.Series | None = None) -> dict:
    """``auctions`` and ``tbill`` replace the committed snapshot and Yahoo ^IRX in tests."""
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    if auctions is None:
        auctions = [a['auction_date'] for a in json.loads(SNAPSHOT.read_text())['auctions']]
    prices = prices if prices is not None else exp.prices()
    close = prices['close'].loc[:end]                       # never a holdout row, as develop
    cost = 4 * exp.stress_cost_bps / 1e4
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'stressed_round_trip': cost, 'window': {}}
    for window in exp.grid['window']:
        g = window_gains(close, auctions, window, start, end)
        out['window'][str(window)] = {'auctions': len(g), 'mean_gain': round(float(g.mean()), 6),
                                      'median_gain': round(float(g.median()), 6),
                                      'hit_rate': round(float((g > 0).mean()), 4),
                                      't_stat': round(float(g.mean() / g.std(ddof=1) * np.sqrt(len(g))), 3)}
    out['stop'] = costs_stop({k: v['mean_gain'] for k, v in out['window'].items()}, cost)
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('costs ' + ' '.join(f"{k}={v['mean_gain']}" for k, v in out['window'].items())
          + f" cost={out['stressed_round_trip']} stop={out['stop']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
