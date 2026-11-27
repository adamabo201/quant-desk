"""Options-derived timing of an equity index ETF (#632, ``lab/experiments/options-sentiment-timing.toml``).

Two free CBOE end-of-day series are read as signals, never traded:

* ``cboe:EQUITYPC``: equity-option put volume / call volume for the day (``lab/data/putcall.py``). A crowd
  buying puts is fear; read contrarily at the index level (Simon & Wiggins 2001), it is a reason to own the index.
  Pan & Poteshman (2006) find that option volume informs future prices, but their evidence is non-public
  open-buy volume on single stocks, and it carries the informed sign. The index-level contrarian sign is the
  weaker, contested claim tested here.
* ``cboe:SKEW``: the SKEW index, the price of far out-of-the-money S&P 500 puts relative to at-the-money ones.
  It rises with hedging demand for crash insurance (Bollen & Whaley 2004; Garleanu, Pedersen & Poteshman 2009).
  The pre-registered reading is to step aside while it is extreme.

Both rules rank the series' ``smooth``-day mean in its own trailing ``window`` sessions, so the slow level drift
of CBOE's volumes and of SKEW does not move the threshold. Every value uses closes up to day t only. The
backtester's ``next_open`` lag trades a day-t signal at the open of t+1, because both series are final only
after the 16:15 ET options close.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import strategy

# rule -> (the parameter naming the series it reads, the asset weight while the signal is active, otherwise)
RULES = {'pc_fear': ('pc', 1.0, 0.0), 'skew_cut': ('skew', 0.0, 1.0)}


def trailing_rank(x: pd.Series, window: int) -> pd.Series:
    """Share of the ``window`` most recent values (today included) that are at or below today's value: 1.0
    means a new trailing high, 1/window a new low. NaN until ``window`` values exist or while any is missing."""
    return x.rolling(window, min_periods=window).apply(lambda a: float((a <= a[-1]).mean()), raw=True)


def sentiment_state(series: pd.Series, smooth: int = 5, window: int = 252, q: float = 0.9,
                    hold: int = 5) -> pd.Series:
    """True on day t when the ``smooth``-day mean reached its trailing top ``1 - q`` on any of the last
    ``hold`` sessions (t included). An undefined rank (warm-up, missing data) is never extreme."""
    level = series.rolling(smooth, min_periods=smooth).mean()
    extreme = (trailing_rank(level, window) >= q).astype(float)  # NaN >= q is False
    return extreme.rolling(hold, min_periods=1).max() > 0


@strategy('options_sentiment')
def options_sentiment(p, rule='pc_fear', hold=5, asset='SPY', pc='cboe:EQUITYPC', skew='cboe:SKEW',
                      smooth=5, window=252, q=0.9):
    """Hold ``asset`` by an options-sentiment state. ``pc_fear``: long (1.0) for ``hold`` sessions after the
    equity put/call ratio's ``smooth``-day mean enters the top ``1 - q`` of its trailing ``window``, cash
    otherwise. ``skew_cut``: long, except flat for ``hold`` sessions after SKEW does the same. No leverage,
    no shorts; days the asset has no price get no weight."""
    if rule not in RULES:
        raise ValueError(f'unknown options_sentiment rule {rule!r}; expected one of {sorted(RULES)}')
    key, active_weight, idle_weight = RULES[rule]
    close = p['close']
    series = close[{'pc': pc, 'skew': skew}[key]]
    active = sentiment_state(series, smooth, window, q, hold)
    weight = pd.Series(np.where(active, active_weight, idle_weight), index=close.index)
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    w[asset] = weight.where(close[asset].notna(), 0.0)
    return w
