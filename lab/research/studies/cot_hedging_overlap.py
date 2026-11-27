"""Overlap kill-check for cot-hedging-pressure-commodities (queue row 41), pre-registered in its toml and run before
develop.

    python -m lab.research.studies.cot_hedging_overlap   # dev window only; writes lab/results/cot_hedging_overlap.json

Is hedging pressure a re-run of each commodity's own price trend? At each weekly check inside dev (every 5th row, the
schedule the rule trades on), for each ETF with a close, the rule's state (``hedging_on`` for its market) is compared
with the ETF's trend state (its 252-session return above BIL's) at the same close. The toml stops the row if they agree
on more than 80% of the pooled ETF-weeks. It records the mean 13-week T-bill over the dev dates too. No return of the
rule is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.strategies import ls as s

EXPERIMENT = 'cot-hedging-pressure-commodities'
OUT = registry.RESULTS / 'cot_hedging_overlap.json'
LIMIT = 0.80
LOOKBACK = 252


def study(exp: registry.Experiment | None = None, prices: dict | None = None, loader=None,
          tbill: pd.Series | None = None) -> dict:
    """``loader`` and ``tbill`` replace the COT snapshot and Yahoo ^IRX in tests."""
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    close = prices['close'].loc[:end, exp.universe]  # never a holdout row, as develop
    f = exp.fixed
    checks = close.index[::f['rebalance']]
    checks = checks[(checks >= pd.Timestamp(start)) & (checks <= pd.Timestamp(end))]
    bil = close['BIL'].pct_change(LOOKBACK, fill_method=None)
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'lookback_sessions': LOOKBACK,
                 'etf': {}}
    agree_all, n_all = 0, 0
    for etf, code in f['codes'].items():
        on = s.hedging_on((loader or s.cot_positions)(code), close.index, f['window'], f['release_lag_days'])
        trend = close[etf].pct_change(LOOKBACK, fill_method=None) > bil
        ok = close[etf].notna() & close[etf].shift(LOOKBACK).notna() & bil.notna()
        at = checks[ok.reindex(checks).to_numpy()]
        same = int((on.reindex(at) == trend.reindex(at)).sum())
        out['etf'][etf] = {'code': code, 'checks': len(at), 'agreement': round(same / len(at), 4) if len(at) else None,
                           'on_share': round(float(on.reindex(at).mean()), 4) if len(at) else None,
                           'trend_share': round(float(trend.reindex(at).mean()), 4) if len(at) else None}
        agree_all, n_all = agree_all + same, n_all + len(at)
    out['checks'] = n_all
    out['agreement'] = round(agree_all / n_all, 4) if n_all else None
    out['over_limit'] = bool(n_all) and agree_all / n_all > LIMIT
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
