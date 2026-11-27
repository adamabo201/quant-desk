"""Overlap of the technical-signal experiments (queue rows 63-66) with the live trend sleeve, run before develop.

    python -m lab.research.studies.signal_overlap      # dev window only; writes lab/results/signal_overlap.json

Golden/death cross and MACD are lagging trend rules like etf-sma-trend (Faber 2007), and a 52-week-high rule is a
nearness-to-trend rule. For each experiment this records, on the dev window, the daily-return correlation (gross of
costs, weights lagged one row, summed over funds) of its rule with Faber's canonical 200-session SMA rule on the
same funds, and the share of fund-days on which both hold the fund. No trial is appended and no verdict is set: the
number says whether a pass would be a new source of return or the same sleeve again.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES

EXPERIMENTS = ('golden-cross-etf', 'macd-trend-etf', 'high-52w-trend-etf', 'low-52w-rebound-etf')
OUT = registry.RESULTS / 'signal_overlap.json'


def gross_returns(weights: pd.DataFrame, close: pd.DataFrame) -> pd.Series:
    return (weights.shift(1).fillna(0) * close.pct_change(fill_method=None).fillna(0)).sum(axis=1)


def compare(weights: pd.DataFrame, ref: pd.DataFrame, close: pd.DataFrame, start, end) -> dict:
    a, b = gross_returns(weights, close).loc[start:end], gross_returns(ref, close).loc[start:end]
    held, ref_held = (weights > 0).loc[start:end], (ref > 0).loc[start:end]
    return {'return_corr': round(float(a.corr(b)), 4),
            'same_state_share': round(float((held == ref_held).to_numpy().mean()), 4),
            'avg_exposure': round(float(weights.loc[start:end].sum(axis=1).mean()), 4),
            'ref_avg_exposure': round(float(ref.loc[start:end].sum(axis=1).mean()), 4)}


def study(prices_by_exp: dict | None = None) -> dict:
    out: dict = {'reference': 'sma_trend window=200 rebalance=1 band=0 (Faber 2007)', 'experiments': {}}
    for name in EXPERIMENTS:
        exp = registry.Experiment.load(name)
        start, end = exp.dev
        prices = (prices_by_exp or {}).get(name) or exp.prices()
        p = {field: v.loc[:end] for field, v in prices.items()}  # never a holdout row, as develop
        weights = STRATEGIES[exp.strategy](p, **exp.fixed, **{k: v[0] for k, v in exp.grid.items()})
        ref = STRATEGIES['sma_trend'](p, window=200, rebalance=1, band=0.0)
        out['experiments'][name] = compare(weights, ref, p['close'], start, end)
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == '__main__':
    main()
