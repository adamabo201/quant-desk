"""Overlap kill-check for dollar-cycle-em-equity (queue row 15), pre-registered in its toml and run before develop.

    python -m lab.research.studies.dollar_em_overlap      # dev window only; writes lab/results/dollar_em_overlap.json

Is the dollar rule just EEM's own trend? For each grid window, the share of dev sessions on which the daily dollar
state (``strategies.ls.real_rate_state`` on DX-Y.NYB, exactly as ``dollar_em`` computes it, before its monthly check)
equals EEM's own 150-session SMA state (the proxied EEM close strictly above the mean of its trailing 150 closes,
itself included: ``sma_trend`` with band 0), counted over sessions where both are defined. Above 80% the toml stops
the row as a re-run of the trend family. It also records the mean 13-week T-bill over the dev dates
(``cash_hurdle.cash_rate``, Yahoo ^IRX), the basis of the toml's develop bar of +2%/yr over bills. No return of the
strategy is computed here; develop does that.
"""
from __future__ import annotations

import json

import pandas as pd

from lab.research import cash_hurdle, registry
from lab.data import loaders as data
from lab.strategies.ls import real_rate_state

EXPERIMENT = 'dollar-cycle-em-equity'
OUT = registry.RESULTS / 'dollar_em_overlap.json'
SMA = 150
LIMIT = 0.80


def trend_state(close: pd.Series, window: int = SMA) -> pd.Series:
    """1.0 where ``close`` is strictly above the mean of its trailing ``window`` closes (itself included), 0.0 where
    not, NaN before the mean is warm or without a close."""
    mean = close.rolling(window, min_periods=window).mean()
    return (close > mean).astype(float).where(mean.notna() & close.notna())


def agreement(dollar_on: pd.Series, trend_on: pd.Series) -> tuple[float | None, int]:
    """(share of sessions on which both states are defined and equal, number of such sessions)."""
    both = dollar_on.notna() & trend_on.notna()
    n = int(both.sum())
    return (round(float((dollar_on[both] == trend_on[both]).mean()), 4) if n else None), n


def study(exp: registry.Experiment | None = None, dollar: pd.Series | None = None,
          prices: dict | None = None, tbill: pd.Series | None = None) -> dict:
    exp = exp or registry.Experiment.load(EXPERIMENT)
    start, end = exp.dev
    prices = prices if prices is not None else exp.prices()
    close = prices['close'].loc[:end]  # never a holdout row, as develop
    dollar = dollar if dollar is not None else data.bars(exp.fixed['series'])['close']
    fixed = exp.fixed
    trend = trend_state(close[fixed['risky']]).loc[start:end]
    out: dict = {'experiment': EXPERIMENT, 'dev': [start, end], 'sma': SMA, 'limit': LIMIT, 'windows': {}}
    for window in exp.grid.get('window', [fixed.get('window')]):
        state = real_rate_state(dollar, close.index, window, fixed['publication_lag_sessions'],
                                fixed['max_stale_sessions']).loc[start:end]
        share, n = agreement(state, trend)
        out['windows'][str(window)] = {
            'agreement': share, 'sessions': n,
            'dollar_risk_on_share': round(float(state.mean()), 4) if state.notna().any() else None,
            'over_limit': share is not None and share > LIMIT}
    out['trend_risk_on_share'] = round(float(trend.mean()), 4) if trend.notna().any() else None
    out['all_over_limit'] = all(w['over_limit'] for w in out['windows'].values())
    rate, reason = cash_hurdle.cash_rate(tbill if tbill is not None else cash_hurdle.tbill(), start, end)
    out['tbill_mean_dev'], out['tbill_reason'] = rate, reason
    return out


def main() -> None:
    out = study()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))
    print('overlap ' + ' '.join(f"w{k}={v['agreement']}" for k, v in out['windows'].items())
          + f" stop={out['all_over_limit']} tbill={out['tbill_mean_dev']}")


if __name__ == '__main__':
    main()
