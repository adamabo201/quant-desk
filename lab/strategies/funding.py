"""Perpetual-futures funding strategies (experiment crypto-funding-contrarian).

Registered into the shared STRATEGIES table via the ``strategy`` decorator. These trade the universe as USDT
perpetuals (``instrument = "perp"``: both directions, 24/7, paying or earning the actual funding), so negative
weights are allowed. The signal reads each coin's daily funding (``lab.data.loaders.funding``: the sum of the UTC day's
prints, positive when longs pay), aligned to the price rows the strategy is given, so a development run that is
handed prices up to its window's end never sees a later funding print either.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import strategy, _inverse_vol


def _daily_funding(close: pd.DataFrame) -> pd.DataFrame:
    """Each column's daily funding from ``lab.data.loaders.funding`` on ``close``'s rows (NaN where there is no print)."""
    from lab.data import loaders as data  # lazy: the strategy table must import without the data layer's network code
    return pd.DataFrame({s: data.funding(s).reindex(close.index) for s in close.columns}, index=close.index)


def funding_zscore(funding: pd.DataFrame, lookback: int, sigma_floor: float) -> pd.DataFrame:
    """z[t] = (f[t] - mean) / max(std, sigma_floor), the mean and std over the `lookback` days ending t-1 (all of
    them present). Day t is compared with history it is not part of; the floor keeps a coin whose funding sat at
    the base rate for weeks (std near 0) from calling a trivial deviation extreme."""
    past = funding.shift(1).rolling(lookback, min_periods=lookback)
    return (funding - past.mean()) / past.std().clip(lower=sigma_floor)


def funding_triggers(funding: pd.DataFrame, lookback: int, z_entry: float, sigma_floor: float) -> pd.DataFrame:
    """-1 where the crowded longs pay an extreme (z > z_entry and f > 0), +1 where the crowded shorts do
    (z < -z_entry and f < 0), 0 elsewhere, including every row without a z-score."""
    z = funding_zscore(funding, lookback, sigma_floor)
    short = (z > z_entry) & (funding > 0)
    long = (z < -z_entry) & (funding < 0)
    return pd.DataFrame(np.where(short, -1.0, np.where(long, 1.0, 0.0)), index=funding.index,
                        columns=funding.columns)


@strategy('funding_contrarian')
def funding_contrarian(p, lookback=90, z_entry=2.0, hold=3, vol_window=30, sigma_floor=0.0003, funding=None):
    """Crowded-leverage reversal on perpetual funding (Schmeling, Schrimpf & Todorov 2023, "Crypto carry": funding
    prices leveraged trend-chasing demand; He, Manela, Ross & von Wachter 2022 on funding mechanics).

    Per coin and UTC day t: a trigger (``funding_triggers``) takes the side opposite the crowd, and the position is
    the latest trigger of the last `hold` rows (t - hold + 1 .. t; a new trigger restarts the clock and may flip
    the side), else flat. Its size is the coin's inverse-vol share (std of `vol_window` daily returns) of all
    coins whose z-score exists that day, so gross <= 1 and a quiet book is mostly cash. `funding` (date x symbol,
    daily sums) is for tests; by default it comes from ``lab.data.loaders.funding``. Every input is trailing: the target
    at t uses funding and closes up to t only, and next-open execution fills it at the following UTC open."""
    close = p['close']
    f = (_daily_funding(close) if funding is None else funding.reindex(index=close.index, columns=close.columns))
    f = f.where(close.notna())  # no position on a day the coin has no price
    trig = funding_triggers(f, lookback, z_entry, sigma_floor)
    state = trig.replace(0.0, np.nan).ffill(limit=max(hold - 1, 0)).fillna(0.0) if hold > 1 else trig
    has_signal = funding_zscore(f, lookback, sigma_floor).notna()
    iv = _inverse_vol(close, vol_window).where(has_signal)
    share = iv.div(iv.sum(axis=1), axis=0).fillna(0.0)
    return (state * share).where(close.notna(), 0.0)
