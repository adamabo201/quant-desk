"""Classic technical signals on the desk's ETF universe (queue rows 63-66), each long-or-cash, equal weight per fund.

Every rule is a pure function of closes up to and including row t (a decision at close t executes at the next open, the
engine's convention), with the literature's parameters fixed rather than tuned. A fund without a price that day
does not count in the 1/N split; cash is the remainder. None of these is live: they run through `lab develop` only.
"""
from __future__ import annotations

import pandas as pd

from lab.strategies.library import _every, strategy


def _equal_weight(state: pd.DataFrame, close: pd.DataFrame) -> pd.DataFrame:
    """``state`` (1.0 held, 0.0 not) split 1/N over the funds that have a price on the row; the rest is cash."""
    live = close.notna().sum(axis=1).clip(lower=1)
    return state.where(close.notna(), 0.0).div(live, axis=0)


@strategy('golden_cross')
def golden_cross(p, fast=50, slow=200, rebalance=1):
    """Golden/death cross (Brock, Lakonishok & LeBaron 1992 for the moving-average crossover; the 50/200 pair is the
    practitioner convention, Murphy 1999): long a fund while its ``fast``-session average of closes is above its
    ``slow``-session average (golden cross held), cash after the fast average falls below it (death cross). Needs
    ``slow`` closes; until then the fund is in cash."""
    close = p['close']
    f = close.rolling(fast, min_periods=fast).mean()
    s = close.rolling(slow, min_periods=slow).mean()
    state = (f > s).astype(float)
    return _every(_equal_weight(state, close), rebalance)


def macd_histogram(close: pd.DataFrame, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    """Appel's MACD line (EMA fast minus EMA slow of closes) minus its ``signal``-session EMA, NaN until
    ``slow + signal`` closes (EMAs are the recursive form, ``adjust=False``)."""
    macd = close.ewm(span=fast, adjust=False, min_periods=fast).mean() - close.ewm(span=slow, adjust=False,
                                                                                    min_periods=slow).mean()
    line = macd.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return (macd - line).where(close.notna().cumsum() >= slow + signal)


@strategy('macd_trend')
def macd_trend(p, fast=12, slow=26, signal=9, rebalance=1):
    """MACD trend (Appel, 1979; 12/26/9 are his daily settings): long a fund while its MACD line is above its signal
    line (positive histogram), cash otherwise."""
    close = p['close']
    state = (macd_histogram(close, fast, slow, signal) > 0).astype(float)
    return _every(_equal_weight(state, close), rebalance)


@strategy('high_52w_trend')
def high_52w_trend(p, window=252, near=0.90, rebalance=1):
    """52-week-high anchor in time series (George & Hwang 2004; Li & Yu 2012 find nearness to the 52-week high of the
    aggregate market predicts its return): long a fund while its close is at least ``near`` of the highest close of the
    trailing ``window`` sessions (today included), cash when it is more than 1 - ``near`` below it. 0.90 is the
    convention for a correction, fixed in advance, not fitted."""
    close = p['close']
    ratio = close / close.rolling(window, min_periods=window).max()
    return _every(_equal_weight((ratio >= near).astype(float), close), rebalance)


@strategy('low_52w_rebound')
def low_52w_rebound(p, window=252, hold=21, rebalance=1):
    """Capitulation rebound off the 52-week low (De Bondt & Thaler 1985; Jegadeesh 1990 for the one-month reversal
    horizon): buy a fund the session its close is the lowest of the trailing ``window`` closes (today included), hold it
    ``hold`` sessions (a new low inside the hold restarts the count), cash otherwise. Contrarian: George & Hwang predict
    the opposite for stocks far from their highs, which is what this tests on funds."""
    close = p['close']
    new_low = (close <= close.rolling(window, min_periods=window).min()) & close.notna()
    state = new_low.astype(float).rolling(hold, min_periods=1).max()
    return _every(_equal_weight(state, close), rebalance)
