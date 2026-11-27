"""Realized-volatility estimators from daily open, high, low and close prices, annualised.

Each estimator takes a DataFrame with ``open``, ``high``, ``low`` and ``close`` columns (one row per session, oldest
first) and returns either one annualised volatility over the whole frame (``realized_vol``) or a rolling series
(``rolling_vol``). The assumptions and where each breaks are in docs/reference/quant-options.md; the proofs are
tests/quant/test_realized.py (unbiased on simulated paths, robust to drift and opening gaps where claimed, more
efficient than close-to-close).

- ``close``: close-to-close, the sample standard deviation of log returns. Needs only closes; least efficient.
- ``parkinson``: from the high-low range (Parkinson 1980). Open-to-close variance only (misses overnight gaps),
  biased by drift and low by discrete sampling of the true high and low.
- ``garman_klass``: range plus open-to-close (Garman & Klass 1980). Open-to-close only; assumes no drift.
- ``rogers_satchell``: drift-independent range estimator (Rogers & Satchell 1991). Open-to-close only.
- ``yang_zhang``: overnight variance + k x open-to-close variance + (1 - k) x Rogers-Satchell (Yang & Zhang 2000).
  Drift-independent and includes the overnight gap: the default for total daily volatility.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

YEAR = 252
METHODS = ('close', 'parkinson', 'garman_klass', 'rogers_satchell', 'yang_zhang')
_LN2 = math.log(2)


def _logs(df: pd.DataFrame) -> dict[str, pd.Series]:
    o, h, lo, c = (df[k].astype(float) for k in ('open', 'high', 'low', 'close'))
    if ((h < lo) | (o <= 0) | (lo <= 0)).any():
        raise ValueError('prices must be positive with high >= low')
    return {'hl': np.log(h / lo), 'co': np.log(c / o), 'hc': np.log(h / c), 'ho': np.log(h / o),
            'lc': np.log(lo / c), 'lo': np.log(lo / o), 'ret': np.log(c / c.shift(1)),
            'gap': np.log(o / c.shift(1))}


def yz_k(n: int) -> float:
    """Yang-Zhang's weight on the open-to-close variance that minimises the estimator's variance, for ``n`` periods."""
    return 0.34 / (1.34 + (n + 1) / (n - 1))


def rolling_variance(df: pd.DataFrame, window: int, method: str = 'yang_zhang') -> pd.Series:
    """Per-period (daily) variance over a trailing ``window`` of sessions, NaN until the window is full. Estimators
    that use the previous close (``close``, ``yang_zhang``) start one row later."""
    if method not in METHODS:
        raise ValueError(f'unknown method {method!r}; one of {METHODS}')
    if window < 2:
        raise ValueError('window must be at least 2')
    x = _logs(df)
    rs = x['hc'] * x['ho'] + x['lc'] * x['lo']
    if method == 'close':
        return x['ret'].rolling(window).var(ddof=1)
    if method == 'parkinson':
        return (x['hl'] ** 2).rolling(window).mean() / (4 * _LN2)
    if method == 'garman_klass':
        return (0.5 * x['hl'] ** 2 - (2 * _LN2 - 1) * x['co'] ** 2).rolling(window).mean()
    if method == 'rogers_satchell':
        return rs.rolling(window).mean()
    k = yz_k(window)
    gap = x['gap'].rolling(window).var(ddof=1)
    oc = x['co'].where(x['gap'].notna()).rolling(window).var(ddof=1)
    return gap + k * oc + (1 - k) * rs.where(x['gap'].notna()).rolling(window).mean()


def rolling_vol(df: pd.DataFrame, window: int, method: str = 'yang_zhang', periods: int = YEAR) -> pd.Series:
    """Annualised rolling volatility: sqrt(periods x per-period variance); a negative Garman-Klass variance (possible
    on tiny windows) is clipped to zero."""
    return np.sqrt(rolling_variance(df, window, method).clip(lower=0) * periods)


def realized_vol(df: pd.DataFrame, method: str = 'yang_zhang', periods: int = YEAR) -> float:
    """Annualised volatility over the whole frame (every usable session)."""
    n = len(df) - (1 if method in ('close', 'yang_zhang') else 0)
    return float(rolling_vol(df, n, method, periods).iloc[-1])
