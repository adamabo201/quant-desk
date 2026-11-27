"""The 50/50 comparator for eth-btc-ratio-rotation (queue row 53), pre-registered in its toml: a fixed 50/50 BTC/ETH
hold reset every 30 days, booked on the dev window after the stressed cost, as develop books the rule.

    python -m lab.research.studies.eth_btc_fifty_fifty   # writes lab/results/eth_btc_fifty_fifty.json

It reads dev rows only, never a holdout row.
"""
from __future__ import annotations

import json

from lab.research import backtest, metrics, registry
from lab.research.studies.month_end_flow_check import constant

EXPERIMENT = 'eth-btc-ratio-rotation'
OUT = registry.RESULTS / 'eth_btc_fifty_fifty.json'
REBALANCE = 30


def study(exp: registry.Experiment | None = None, prices: dict | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    p = {field: v.loc[:end, exp.universe] for field, v in prices.items()}
    w = constant(p['close'], {'BTC/USD': 0.5, 'ETH/USD': 0.5}, REBALANCE)
    s = metrics.summary(backtest.run(p, w, execution='next_open', cost_bps=exp.stress_cost_bps).net.loc[start:end])
    return {'experiment': EXPERIMENT, 'dev': [start, end], 'rebalance': REBALANCE, 'cost_bps': exp.stress_cost_bps,
            'fifty_fifty_dev': {k: s.get(k) for k in ('start', 'end', 'cagr', 'sharpe', 'max_dd', 'turnover_per_year')
                                if k in s}}


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True, default=float) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True, default=float))


if __name__ == '__main__':
    main()
