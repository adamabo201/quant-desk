"""The comparator for bitcoin-leads-nasdaq (queue row 54) and its replications (rows 55-56), pre-registered in their
tomls: the fund's own trend rule (the same strategy with signal = the risky fund: QQQ while QQQ is above its 50-session
mean, else BIL), booked on the dev window after the stressed cost, as develop books the rule.

    python -m lab.research.studies.qqq_own_trend [experiment]   # writes lab/results/qqq_own_trend.json for row 54,
                                                         # lab/results/own_trend_<experiment>.json for another

It reads dev rows only, never a holdout row.
"""
from __future__ import annotations

import json
import sys

from lab.research import backtest, metrics, registry
from lab.strategies.library import STRATEGIES

EXPERIMENT = 'bitcoin-leads-nasdaq'
OUT = registry.RESULTS / 'qqq_own_trend.json'


def study(exp: registry.Experiment | None = None, prices: dict | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end] for field, v in prices.items()}
    risky = exp.fixed.get('risky', 'QQQ')
    w = STRATEGIES[exp.strategy](p, **{**exp.fixed, 'signal': risky}).reindex(columns=exp.universe).fillna(0)
    trade = {field: v[exp.universe] for field, v in p.items()}
    s = metrics.summary(backtest.run(trade, w, execution='next_open', cost_bps=exp.stress_cost_bps).net.loc[start:end])
    return {'experiment': exp.name, 'dev': [start, end], 'cost_bps': exp.stress_cost_bps,
            'qqq_own_trend_dev': {k: s.get(k) for k in ('start', 'end', 'cagr', 'sharpe', 'max_dd', 'turnover_per_year')
                                  if k in s}}


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else EXPERIMENT
    out = study(registry.Experiment.load(name))
    path = OUT if name == EXPERIMENT else registry.RESULTS / f'own_trend_{name}.json'
    path.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))


if __name__ == '__main__':
    main()
