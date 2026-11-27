"""State kill-check and 60/40 comparator for stock-bond-correlation-hedge (queue row 38), pre-registered in its toml and
run before develop.

    python -m lab.research.studies.stock_bond_correlation_state   # dev window only; writes lab/results/stock_bond_correlation_state.json

Is the rule just a fixed mix? For each grid trial it counts the warm dev checks (every ``rebalance`` sessions, on the
rows ``correlation_hedge`` changes its target) whose bond leg sits in BIL, from the rule's own weights; no returns of
the rule are booked. The toml stops the row if that share is under 10% or over 90% for every trial. It also books the
fixed 60/40 SPY/IEF (reset every 21 sessions, next-open execution, the toml's stressed cost) over dev for the develop
bar, and records the mean 13-week T-bill over the dev dates.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from lab.research import backtest, cash_hurdle, metrics, registry
from lab.strategies.library import STRATEGIES
from lab.research.studies.month_end_flow_check import constant

EXPERIMENT = 'stock-bond-correlation-hedge'
OUT = registry.RESULTS / 'stock_bond_correlation_state.json'
LOW, HIGH = 0.10, 0.90


def state_share(close: pd.DataFrame, weights: pd.DataFrame, lookback: int, rebalance: int, safe: str,
                start: str, end: str) -> dict:
    """Share of the warm dev checks with the bond leg in ``safe``; a check is warm once ``lookback`` returns exist."""
    rows = np.arange(len(close)) % rebalance == 0
    warm = np.arange(len(close)) >= lookback   # row i has i returns behind it
    days = close.index[rows & warm]
    days = days[(days >= pd.Timestamp(start)) & (days <= pd.Timestamp(end))]
    held = weights.loc[days, safe] > 0
    return {'checks': int(len(days)), 'positive': int(held.sum()),
            'share': round(float(held.mean()), 6) if len(days) else None,
            'switches': int((held.astype(int).diff().abs() > 0).sum())}


def state_stop(shares: dict) -> bool:
    """True when every trial's share is under ``LOW`` or over ``HIGH`` (or has no warm check)."""
    return all(s is None or s < LOW or s > HIGH for s in shares.values())


def study(exp: registry.Experiment | None = None, prices: dict | None = None, tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    close = p['close']
    fn = STRATEGIES[exp.strategy]
    trials = {}
    for lb in exp.grid['lookback']:
        w = fn(p, lookback=lb, **exp.fixed)
        trials[f"lookback={lb}"] = state_share(close, w, lb, exp.fixed['rebalance'], exp.fixed['safe'], start, end)
    s = metrics.summary(backtest.run(p, constant(close, {'SPY': 0.6, 'IEF': 0.4}), execution='next_open',
                                     cost_bps=exp.stress_cost_bps).net.loc[start:end])
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    return {'experiment': EXPERIMENT, 'dev': [start, end], 'bounds': [LOW, HIGH],
            'stop': state_stop({k: v['share'] for k, v in trials.items()}), 'trials': trials,
            'sixty_forty_dev': {k: s.get(k) for k in ('cagr', 'sharpe', 'max_dd', 'turnover_per_year') if k in s},
            'tbill_mean_dev': rate, 'tbill_reason': reason}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))
    print(f"state stop={out['stop']} " + ' '.join(f"{k}={v['share']}" for k, v in out['trials'].items())
          + f" 6040_sharpe={out['sixty_forty_dev'].get('sharpe')} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
