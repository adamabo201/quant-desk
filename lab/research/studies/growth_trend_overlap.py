"""Overlap kill-check and SMA comparator for growth-trend-equity-timing (queue row 25), pre-registered in its toml and
run before develop.

    python -m lab.research.studies.growth_trend_overlap      # dev window only; writes lab/results/growth_trend_overlap.json

Is the growth gate just the trend rule? For each grid trial, at each monthly check inside dev (every 21st row of the
price panel, the schedule ``growth_trend`` trades on), the trial's state (SPY held or not) is compared with the plain
SMA rule's (SPY while its close is at or above the mean of its trailing 210 closes, else BIL; SPY before the mean is
warm). Above 90% for every trial the toml stops the row as a re-run of the trend family. The plain SMA rule is also
booked with the same engine (``backtest.run``, next-open execution, the toml's stressed cost) on the same schedule, and
its dev stressed Sharpe is the toml's third develop bar. It records the mean 13-week T-bill over the dev dates
(``cash_hurdle.cash_rate``, Yahoo ^IRX) too. No return of the growth-trend rule is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import backtest, cash_hurdle, metrics, registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES, _every

EXPERIMENT = 'growth-trend-equity-timing'
OUT = registry.RESULTS / 'growth_trend_overlap.json'
LIMIT = 0.90


def sma_rule(close: pd.DataFrame, sma: int, rebalance: int, risky: str = 'SPY', safe: str = 'BIL') -> pd.DataFrame:
    """The plain trend rule: ``risky`` at 1.0 unless its close is strictly below its trailing ``sma``-close mean, then
    ``safe``; a fund without a price gets 0. Checked every ``rebalance`` rows."""
    mean = close[risky].rolling(sma, min_periods=sma).mean()
    off = (close[risky] < mean) & mean.notna()
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[risky], w[safe] = (~off).astype(float), off.astype(float)
    return _every(w.where(close.notna(), 0.0), rebalance)


def agreement(a: pd.Series, b: pd.Series) -> float | None:
    return round(float((a == b).mean()), 4) if len(a) else None


def study(exp: registry.Experiment | None = None, prices: dict | None = None, unemp: pd.Series | None = None,
          tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end, exp.universe] for field, v in prices.items()}  # never a holdout row, as develop
    fixed = exp.fixed
    every = fixed['rebalance']
    unemp = unemp if unemp is not None else data.fred(fixed['series'])
    plain = sma_rule(p['close'], fixed['sma'], every)
    checks = plain.index[::every]
    held = lambda w: (w['SPY'] > 0).astype(float).loc[checks].loc[start:end]  # noqa: E731
    base = held(plain)
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'limit': LIMIT, 'checks': len(base),
                 'sma_on_share': round(float(base.mean()), 4) if len(base) else None, 'growth': {}}
    for growth in exp.grid['growth']:
        w = STRATEGIES['growth_trend'](p, growth=growth, unemp_loader=lambda _s: unemp, **fixed)
        state = held(w)
        share = agreement(state, base)
        out['growth'][growth] = {'agreement': share, 'spy_on_share': round(float(state.mean()), 4),
                                 'over_limit': share is not None and share > LIMIT}
    out['all_over_limit'] = all(v['over_limit'] for v in out['growth'].values())
    result = backtest.run(p, plain, execution='next_open', cost_bps=exp.stress_cost_bps)
    stats = metrics.summary(result.net.loc[start:end])
    out['sma_rule_dev'] = {k: stats.get(k) for k in ('cagr', 'sharpe', 'max_dd', 'turnover_per_year') if k in stats}
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))
    print('overlap ' + ' '.join(f"{k}={v['agreement']}" for k, v in out['growth'].items())
          + f" stop={out['all_over_limit']} sma_sharpe={out['sma_rule_dev'].get('sharpe')} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
