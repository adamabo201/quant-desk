"""Post-publication report for oil-shock-equity-timing (queue row 16), pre-registered in its toml and run after develop.

    python -m lab.research.studies.oil_shock_periods      # dev window only; writes lab/results/oil_shock_periods.json

Driesprong, Jacobsen & Maat (2008) publish the oil effect on 1973-2003 data, and McLean & Pontiff (2016) find
published anomalies weaker afterwards. For both grid configurations and buy-and-hold SPY, this reports the stressed
CAGR, Sharpe and max drawdown on the part of dev inside the paper's sample (``PERIODS['in_paper']``) and the part after
it (``PERIODS['post_publication']``), with the mean 13-week T-bill (``cash_hurdle.cash_rate``, Yahoo ^IRX) on each
and on the whole dev window. The backtests are develop's own (``registry.simulate`` on the panel cut at the dev end,
the stressed cost); no trial row is appended, and nothing here is a bar.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, metrics, registry

EXPERIMENT = 'oil-shock-equity-timing'
OUT = registry.RESULTS / 'oil_shock_periods.json'
PERIODS = {'in_paper': ('1986-07-01', '2003-12-31'), 'post_publication': ('2004-01-02', None)}


def _brief(r: pd.Series, tbill: float | None) -> dict:
    s = metrics.summary(r)
    out = {k: (round(s[k], 4) if isinstance(s[k], float) else s[k])
           for k in ('start', 'end', 'days', 'cagr', 'sharpe', 'max_dd')}
    out['over_tbill'] = round(s['cagr'] - tbill, 4) if tbill is not None and s['days'] else None
    return out


def study(exp: registry.Experiment | None = None, prices: dict | None = None,
          tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    prices = {k: v.loc[:end].copy() for k, v in prices.items()}  # never a holdout row, as develop
    tbill = tbill if tbill is not None else cash_hurdle.tbill()
    bench = exp.benchmark_returns(prices).dropna()
    nets = {}
    for config in exp.configs():
        result = registry.simulate(exp, prices, config, exp.stress_cost_bps)
        nets[config['hurdle']] = result.net
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'stress_cost_bps': exp.stress_cost_bps,
                 'periods': {}}
    rate, reason = cash_hurdle.cash_rate(tbill, start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    for label, (lo, hi) in PERIODS.items():
        hi = hi or end
        rate, reason = cash_hurdle.cash_rate(tbill, lo, hi)
        period = {'window': [lo, hi], 'tbill_mean': rate, 'tbill_reason': reason,
                  'benchmark': _brief(bench.loc[lo:hi], rate)}
        for hurdle, net in nets.items():
            period[hurdle] = _brief(net.loc[lo:hi], rate)
        out['periods'][label] = period
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('periods ' + ' '.join(
        f"{label}:{h}={p[h]['cagr']}/{p[h]['sharpe']}" for label, p in out['periods'].items()
        for h in ('zero', 'median', 'benchmark')) + f" tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
