"""Write-up check for stablecoin-supply-bitcoin (queue row 46), dev window only; it changes no pre-registered bar.

    python -m lab.research.studies.stablecoin_supply_years   # writes lab/results/stablecoin_supply_years.json

The selected trial met its develop bar. This books, per calendar year of dev, the trial's stressed return and its
average weight in BTC beside buy-and-hold BTC/USD, so the write-up and the research-review can see whether the edge
comes from one stretch (USDT's supply barely moved in 2015-2016, when the rule sat in cash by construction) or from
many years. Nothing from the holdout window is read.
"""
from __future__ import annotations

import json

from lab.research import metrics, registry

EXPERIMENT = 'stablecoin-supply-bitcoin'
OUT = registry.RESULTS / 'stablecoin_supply_years.json'


def study(exp: registry.Experiment | None = None, prices: dict | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    state = registry.load_state(EXPERIMENT)
    prices = prices if prices is not None else {k: v.loc[:end] for k, v in exp.prices().items()}
    result = registry.simulate(exp, prices, state['selected'], exp.stress_cost_bps)
    rule = result.net.loc[start:end]
    btc = prices['close'][exp.benchmark].pct_change().loc[start:end].reindex(rule.index).fillna(0.0)
    weight = result.weights[exp.benchmark].loc[start:end]
    years = {}
    for y in sorted(set(rule.index.year)):
        r, b = rule[rule.index.year == y], btc[btc.index.year == y]
        years[str(y)] = {'rule': round(float((1 + r).prod() - 1), 4), 'btc': round(float((1 + b).prod() - 1), 4),
                         'in_btc': round(float(weight[weight.index.year == y].mean()), 3)}
    halves = {}
    for label, a, z in (('2015-2016', start, '2016-12-31'), ('2017-dev_end', '2017-01-01', end)):
        rs, bs = metrics.summary(rule.loc[a:z]), metrics.summary(btc.loc[a:z])
        halves[label] = {'rule_sharpe': rs.get('sharpe'), 'btc_sharpe': bs.get('sharpe'),
                         'rule_max_dd': rs.get('max_dd'), 'btc_max_dd': bs.get('max_dd')}
    return {'experiment': EXPERIMENT, 'selected': state['selected'], 'years': years, 'halves': halves}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))


if __name__ == '__main__':
    main()
