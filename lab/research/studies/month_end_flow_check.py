"""Calendar kill-check and 60/40 comparator for month-end-rebalancing-flow (queue row 28), pre-registered in its toml
and run before develop.

    python -m lab.research.studies.month_end_flow_check      # dev window only; writes lab/results/month_end_flow_check.json

Is the flow rule just a month-end drift? With the same engine (``backtest.run``, next-open execution, the toml's
stressed cost), it books each grid trial, the two unconditional variants (always SPY / always IEF in the same window,
BIL outside it) and buy-and-hold BIL over dev. A variant's return is its dev stressed CAGR minus buy-and-hold BIL's.
The toml stops the row as FAIL-calendar if, for every trial, the trial's return is not positive or the better
unconditional variant's is more than half of it. It also books 60/40 SPY/IEF (every 21 sessions) for the develop
bar's Sharpe comparator, and records the mean 13-week T-bill over the dev dates. The trials booked here are not
trials of record: develop books and appends them.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import backtest, cash_hurdle, metrics, registry
from lab.strategies.library import STRATEGIES, _every

EXPERIMENT = 'month-end-rebalancing-flow'
OUT = registry.RESULTS / 'month_end_flow_check.json'
SHARE = 0.5


def constant(close: pd.DataFrame, weights: dict, rebalance: int = 21) -> pd.DataFrame:
    """Fixed weights, reset every ``rebalance`` rows; a fund without a price gets 0."""
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for k, v in weights.items():
        w[k] = v
    return _every(w.where(close.notna(), 0.0), rebalance)


def calendar_stop(trials: dict, variants: dict) -> tuple[bool, dict]:
    """``trials`` and ``variants``: name -> dev return over buy-and-hold BIL. True when every trial is not positive or
    trails the better variant by the toml's rule."""
    best = max(variants.values())
    per = {k: {'return': v, 'stopped': v <= 0 or best > SHARE * v} for k, v in trials.items()}
    return all(x['stopped'] for x in per.values()), {'trials': per, 'best_unconditional': best}


def study(exp: registry.Experiment | None = None, prices: dict | None = None, tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    close = p['close']

    def book(w: pd.DataFrame) -> dict:
        s = metrics.summary(backtest.run(p, w, execution='next_open', cost_bps=exp.stress_cost_bps).net.loc[start:end])
        return {k: s.get(k) for k in ('cagr', 'sharpe', 'max_dd', 'turnover_per_year') if k in s}

    fn = STRATEGIES[exp.strategy]
    bil = book(constant(close, {'BIL': 1.0}))
    trials = {f"threshold={t}": book(fn(p, threshold=t, **exp.fixed)) for t in exp.grid['threshold']}
    variants = {m: book(fn(p, mode=m, **exp.fixed)) for m in ('always_equity', 'always_bond')}
    over = lambda s: round(s['cagr'] - bil['cagr'], 6)  # noqa: E731
    stop, detail = calendar_stop({k: over(v) for k, v in trials.items()}, {k: over(v) for k, v in variants.items()})
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    return {'experiment': EXPERIMENT, 'dev': [start, end], 'share': SHARE, 'stop': stop, 'detail': detail,
            'trials_dev': trials, 'unconditional_dev': variants, 'bil_dev': bil,
            'sixty_forty_dev': book(constant(close, {'SPY': 0.6, 'IEF': 0.4})),
            'tbill_mean_dev': rate, 'tbill_reason': reason}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))
    print(f"calendar stop={out['stop']} best_unconditional={out['detail']['best_unconditional']} "
          + ' '.join(f"{k}={v['return']}" for k, v in out['detail']['trials'].items())
          + f" 6040_sharpe={out['sixty_forty_dev'].get('sharpe')} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
