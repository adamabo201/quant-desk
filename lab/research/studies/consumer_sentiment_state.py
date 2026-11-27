"""State kill-check and 60/40 comparator for consumer-sentiment-contrarian (queue row 44), pre-registered in its toml and
run before develop.

    python -m lab.research.studies.consumer_sentiment_state   # dev window only; writes lab/results/consumer_sentiment_state.json

Is the rule just a fixed mix? For each grid trial it counts the dev checks (every ``rebalance`` sessions, on the rows
``sentiment_contrarian`` changes its target) in the gloomy (all-SPY) state and the number of state changes, from the
rule's own weights; no returns of the rule are booked. The toml stops the row if, for every trial, that share is under
10% or over 90% or there are fewer than 6 changes. It also books the fixed 60/40 SPY/IEF (reset every 21 sessions,
next-open execution, the toml's stressed cost) over dev for the develop bar, and records the mean 13-week T-bill.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from lab.research import backtest, cash_hurdle, metrics, registry
from lab.strategies.library import STRATEGIES
from lab.research.studies.month_end_flow_check import constant

EXPERIMENT = 'consumer-sentiment-contrarian'
OUT = registry.RESULTS / 'consumer_sentiment_state.json'
LOW, HIGH, MIN_CHANGES = 0.10, 0.90, 6


def state_share(weights: pd.DataFrame, rebalance: int, equity: str, start: str, end: str) -> dict:
    """Share of the dev checks with ``equity`` at full weight, and how often that state changes."""
    rows = np.arange(len(weights)) % rebalance == 0
    days = weights.index[rows]
    days = days[(days >= pd.Timestamp(start)) & (days <= pd.Timestamp(end))]
    held = weights.loc[days, equity] >= 1.0
    return {'checks': int(len(days)), 'gloomy': int(held.sum()),
            'share': round(float(held.mean()), 6) if len(days) else None,
            'changes': int((held.astype(int).diff().abs() > 0).sum())}


def state_stop(trials: dict) -> bool:
    """True when every trial is a fixed mix: share under ``LOW`` or over ``HIGH``, or fewer than ``MIN_CHANGES``."""
    return all(t['share'] is None or t['share'] < LOW or t['share'] > HIGH or t['changes'] < MIN_CHANGES
               for t in trials.values())


def study(exp: registry.Experiment | None = None, prices: dict | None = None, tbill: pd.Series | None = None,
          macro_loader=None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    close = p['close']
    fn = STRATEGIES[exp.strategy]
    extra = {'macro_loader': macro_loader} if macro_loader else {}
    trials = {f'window={n}': state_share(fn(p, window=n, **exp.fixed, **extra), exp.fixed['rebalance'], 'SPY',
                                         start, end)
              for n in exp.grid['window']}
    s = metrics.summary(backtest.run(p, constant(close, {'SPY': 0.6, 'IEF': 0.4}), execution='next_open',
                                     cost_bps=exp.stress_cost_bps).net.loc[start:end])
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    return {'experiment': EXPERIMENT, 'dev': [start, end], 'bounds': [LOW, HIGH], 'min_changes': MIN_CHANGES,
            'stop': state_stop(trials), 'trials': trials,
            'sixty_forty_dev': {k: s.get(k) for k in ('cagr', 'sharpe', 'max_dd', 'turnover_per_year') if k in s},
            'tbill_mean_dev': rate, 'tbill_reason': reason}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))
    print(f"state stop={out['stop']} " + ' '.join(f"{k}={v['share']}/{v['changes']}" for k, v in out['trials'].items())
          + f" 6040_sharpe={out['sixty_forty_dev'].get('sharpe')} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
