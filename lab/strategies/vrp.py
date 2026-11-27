"""Variance risk premium timing of SPY (Bollerslev, Tauchen & Zhou 2009, "Expected Stock Returns and Variance Risk
Premia", RFS 22(11)).

BTZ show that the variance risk premium, implied variance minus realised variance, predicts S&P 500 excess returns,
most strongly at one- to three-month horizons: a high premium is followed by high returns. Here the premium is only a
predictor for the underlying; no option is traded (unlike ``putwrite_index``, which harvests it by selling puts, and
``vix_regime_ls``, which times equities by the VIX term-structure slope).

On each close t, in annualised variance units (BTZ's monthly units divide both by 12, which a rank ignores):

* implied ``IV_t = (VIX_t / 100) ** 2``, the S&P 500 risk-neutral variance over the next 30 days;
* realised ``RV_t = 252 * mean(r ** 2)`` over the last ``rv_window`` daily log returns of the traded asset's close;
* ``VRP_t = IV_t - RV_t``, averaged over the last ``smooth`` closes;
* ``pct_t``: the expanding percentile rank of that average among all its values up to and including t (none after),
  once ``min_history`` of them exist.

The target exposure to the asset is then ``rule = 'switch'``: 1 when ``pct_t >= threshold``, else 0 (``off = 'flat'``)
or -1 (``off = 'short'``); or ``rule = 'scale'``: ``pct_t`` (flat) or ``2 * pct_t - 1`` (short), so gross <= 1.
Before the rank is ready the target is 0. Targets change every ``rebalance`` rows and are traded at the next open
(the VIX closes at 16:15 ET, after the cash close), so nothing is executed on the close it was computed from.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import _every, strategy

RULES = ('switch', 'scale')
OFF = ('flat', 'short')


def realised_variance(close: pd.Series, window: int = 21) -> pd.Series:
    """Annualised realised variance from the last ``window`` daily log returns (needs all of them)."""
    r = np.log(close / close.shift(1))
    return (r ** 2).rolling(window).mean() * 252


def variance_risk_premium(vix: pd.Series, close: pd.Series, rv_window: int = 21) -> pd.Series:
    """BTZ's VRP in annualised variance units: (VIX / 100)^2 minus the past month's realised variance."""
    return (vix / 100) ** 2 - realised_variance(close, rv_window)


def expanding_percentile(x: pd.Series, min_history: int = 252) -> pd.Series:
    """Percentile rank of each value among all non-missing values up to and including it (ties share the average
    rank), NaN until ``min_history`` values exist and on days without a value."""
    return x.expanding(min_periods=min_history).rank(pct=True).where(x.notna())


def exposure(pct: pd.Series, rule: str = 'switch', off: str = 'flat', threshold: float = 0.5) -> pd.Series:
    """Target exposure from the VRP percentile (0 where the percentile is unknown)."""
    if rule not in RULES or off not in OFF:
        raise ValueError(f'unknown rule {rule!r} or off {off!r}')
    if rule == 'switch':
        w = pd.Series(np.where(pct >= threshold, 1.0, -1.0 if off == 'short' else 0.0), index=pct.index)
    else:
        w = 2 * pct - 1 if off == 'short' else pct.astype(float)
    return w.where(pct.notna(), 0.0)


@strategy('vrp_timing')
def vrp_timing(p, asset='SPY', vix='^VIX', rule='switch', off='flat', rebalance=21, rv_window=21, smooth=5,
               threshold=0.5, min_history=252):
    """SPY exposure by the variance risk premium's expanding percentile (module docstring). Returns the target
    weight of ``asset`` only; the VIX is a signal series and is never traded."""
    close = p['close']
    vrp = variance_risk_premium(close[vix], close[asset], rv_window).rolling(smooth).mean()
    w = exposure(expanding_percentile(vrp, min_history), rule, off, threshold)
    w = w.where(close[asset].notna(), 0.0)
    return _every(w.to_frame(asset), rebalance)
