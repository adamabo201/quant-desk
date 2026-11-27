"""A reusable walk-forward harness: choose on each training window, trade the next test window, stitch the tests.

    folds = walk_forward.folds(index, train=504, test=63, anchored=False)
    out = walk_forward.run(prices, grid, signal, folds, cost_bps=8, tbill=0.04)

Research tooling, not a verdict: the research gate (``lab.research.registry``: develop, one holdout look) stays the only way a
strategy is judged, and nothing here appends to ``results/trials.jsonl``. What it adds is the question a single
dev/holdout split cannot answer: does choosing the parameters on the past keep working as the past moves forward?

* ``folds``: consecutive (train, test) index windows, rolling (fixed length) or anchored (growing from the start).
  Test windows never overlap and each starts the bar after its train window ends: no look-ahead by construction.
* ``run``: for each fold, every configuration in ``grid`` is scored on the train window (annualised Sharpe of its
  daily returns net of ``cost_bps`` per side on turnover); the best is traded on the test window. The stitched
  test returns are the walk-forward record: Sharpe, CAGR, excess over T-bills (``tbill``, annual, simple), max
  drawdown, and ``overfit_rate``: the share of folds where the train winner ranked in the bottom half on its test
  window (the fold-wise analogue of the probability of backtest overfitting, Bailey et al. 2017).
* ``signal(prices, **params)`` returns target weights indexed like ``prices`` (one column per asset), known at each
  bar's close; returns are earned from the next bar (weights are shifted by one), so a signal cannot trade on the
  close it was computed from.

Pure over the frames passed in: no network, no file, deterministic.
"""
from __future__ import annotations

import itertools
import math
from collections.abc import Callable

import numpy as np
import pandas as pd

ANNUAL = 252


def grid_configs(grid: dict[str, list]) -> list[dict]:
    """Every combination of a parameter grid, in a stable order."""
    keys = sorted(grid)
    return [dict(zip(keys, vals)) for vals in itertools.product(*(grid[k] for k in keys))]


def folds(index, train: int, test: int, anchored: bool = False, step: int | None = None) -> list[tuple[slice, slice]]:
    """(train, test) positional slices over ``index``; ``step`` defaults to ``test`` (non-overlapping tests)."""
    n, step = len(index), step or test
    if train <= 0 or test <= 0 or step <= 0:
        raise ValueError('train, test and step must be positive')
    out, start = [], 0
    while True:
        tr_lo = 0 if anchored else start
        tr_hi = start + train
        te_hi = tr_hi + test
        if te_hi > n:
            break
        out.append((slice(tr_lo, tr_hi), slice(tr_hi, te_hi)))
        start += step
    return out


def strategy_returns(prices: pd.DataFrame, weights: pd.DataFrame, cost_bps: float = 0.0) -> pd.Series:
    """Daily portfolio returns of ``weights`` (held from the next bar) less ``cost_bps`` per side on turnover."""
    rets = prices.pct_change().fillna(0.0)
    w = weights.reindex(prices.index).fillna(0.0).shift(1).fillna(0.0)
    gross = (w * rets).sum(axis=1)
    turnover = w.diff().abs().sum(axis=1).fillna(w.abs().sum(axis=1))
    return gross - turnover * cost_bps / 1e4


def sharpe(r: pd.Series) -> float | None:
    r = r.dropna()
    sd = r.std(ddof=1)
    if len(r) < 2 or not sd or not math.isfinite(sd):
        return None
    return float(r.mean() / sd * math.sqrt(ANNUAL))


def max_drawdown(r: pd.Series) -> float:
    nav = (1 + r.fillna(0)).cumprod()
    return float((1 - nav / nav.cummax()).max()) if len(nav) else 0.0


def summary(r: pd.Series, tbill: float | None = None) -> dict:
    n = len(r)
    nav = float((1 + r.fillna(0)).prod())
    cagr = nav ** (ANNUAL / n) - 1 if n and nav > 0 else None
    return {'days': n, 'sharpe': sharpe(r), 'cagr': cagr, 'max_dd': max_drawdown(r),
            'excess_tbill': None if cagr is None or tbill is None else cagr - tbill}


def run(prices: pd.DataFrame, grid: dict[str, list], signal: Callable[..., pd.DataFrame], fold_list: list,
        cost_bps: float = 0.0, tbill: float | None = None) -> dict:
    """The walk-forward record (module doc). The signal sees prices up to each window's end only."""
    configs = grid_configs(grid)
    if not configs:
        raise ValueError('empty grid')
    if not fold_list:
        return {'folds': [], 'configs': len(configs), 'oos': summary(pd.Series(dtype=float), tbill), 'overfit_rate': None}
    stitched, rows, low = [], [], 0
    for k, (tr, te) in enumerate(fold_list):
        seen = prices.iloc[:te.stop]  # what is known by the end of the test window; the signal is causal
        scores = []
        for cfg in configs:
            r = strategy_returns(seen, signal(seen, **cfg), cost_bps)
            scores.append((sharpe(r.iloc[tr]), sharpe(r.iloc[te]), cfg, r.iloc[te]))
        ranked_train = sorted(scores, key=lambda s: -1e9 if s[0] is None else s[0], reverse=True)
        best = ranked_train[0]
        test_sharpes = sorted((s[1] for s in scores if s[1] is not None))
        rank = (sum(x < best[1] for x in test_sharpes) / len(test_sharpes)) if best[1] is not None and test_sharpes else None
        if rank is not None and rank < 0.5:
            low += 1
        stitched.append(best[3])
        rows.append({'fold': k, 'train': [str(prices.index[tr.start]), str(prices.index[tr.stop - 1])],
                     'test': [str(prices.index[te.start]), str(prices.index[te.stop - 1])], 'chosen': best[2],
                     'train_sharpe': best[0], 'test_sharpe': best[1], 'test_rank': rank})
    oos = pd.concat(stitched)
    return {'folds': rows, 'configs': len(configs), 'oos': summary(oos, tbill),
            'overfit_rate': low / len(rows), 'oos_returns': oos,
            'basis': 'train-window Sharpe picks the configuration; stitched test windows are the record; not a verdict'}


def synthetic_prices(n: int = 1500, assets: int = 3, drift: float = 0.0003, vol: float = 0.01, seed: int = 0,
                     regime_every: int | None = None) -> pd.DataFrame:
    """Deterministic geometric random walks for tests and dry runs (no data download). With ``regime_every``, the
    drift flips sign every that many bars, a trend a moving-average rule can follow."""
    rng = np.random.default_rng(seed)
    mu = np.full((n, assets), drift)
    if regime_every:
        sign = np.where((np.arange(n) // regime_every) % 2 == 0, 1.0, -1.0)
        mu = mu * sign[:, None] * 5
    r = mu + rng.normal(0, vol, (n, assets))
    idx = pd.bdate_range('2015-01-02', periods=n)
    return pd.DataFrame(100 * np.exp(np.cumsum(r, axis=0)), index=idx, columns=[f'A{i}' for i in range(assets)])


def sma_signal(prices: pd.DataFrame, window: int = 50) -> pd.DataFrame:
    """Equal-weight long when above the ``window`` moving average, else flat: the harness's reference signal."""
    above = (prices > prices.rolling(window, min_periods=window).mean()).astype(float)
    return above.div(prices.shape[1])
