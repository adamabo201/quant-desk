"""Channel-breakout trend following (Donchian channels, the "turtle" rules), long and short.

Registered into the shared STRATEGIES table via the ``strategy`` decorator. A negative weight is a short
(``lab.research.backtest`` charges the experiment's borrow on it); gross exposure never exceeds ``max_gross``.

How this differs from the return-sign trend rules in ``lab.strategies.ls`` (``tsmom_ls``, ``trend_multi_ls``):
those hold every asset long or short by the sign of a fixed-horizon trailing return, re-read on a calendar
(every 5 or 21 sessions) and size the book by inverse close-to-close volatility with a book volatility target.
Here an asset enters only on an event, a close beyond its N-session extreme, keeps the position until the
*opposite* M-session channel is crossed (M < N, so exits are faster than entries), and is otherwise flat; the
state is path dependent (three states with hysteresis) and is read every session. Each position is sized once,
on its entry day, to a fixed fraction of equity per average true range (ATR, which includes the overnight gap)
and held at that weight until it exits.

Look-ahead: every input at day t is known at that day's close. The channels are the extremes of the sessions
*before* t (today excluded), the ATR uses completed bars up to t, and the backtester trades the target set at
the close of t at the next open (``execution='next_open'``).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.trading.exits import atr as average_true_range
from lab.strategies.library import strategy


def donchian_channels(high: pd.DataFrame, low: pd.DataFrame, window: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(upper, lower): the highest high and the lowest low of the ``window`` sessions before each day, today
    excluded; NaN until ``window`` earlier sessions exist."""
    upper = high.rolling(window, min_periods=window).max().shift(1)
    lower = low.rolling(window, min_periods=window).min().shift(1)
    return upper, lower


def breakout_state(close: pd.DataFrame, entry_upper: pd.DataFrame, entry_lower: pd.DataFrame,
                   exit_upper: pd.DataFrame, exit_lower: pd.DataFrame,
                   ready: pd.DataFrame | None = None) -> pd.DataFrame:
    """+1 long, -1 short, 0 flat per asset and day, from each close against the prior-day channels.

    Exits are checked first: a long closes on a close below the exit (M-session) low, a short on a close above the
    exit high. Then, from flat: long on a close strictly above the entry (N-session) high, short strictly below the
    entry low. A close through the opposite entry channel therefore exits and reverses on the same day. The state
    is 0 (and any position is dropped) on a day where an input is missing or ``ready`` is False: before listing and
    during the warm-up."""
    frames = [close, entry_upper, entry_lower, exit_upper, exit_lower]
    c, eu, el, xu, xl = (f.reindex_like(close).to_numpy(dtype=float) for f in frames)
    ok = np.isfinite(c) & np.isfinite(eu) & np.isfinite(el) & np.isfinite(xu) & np.isfinite(xl)
    if ready is not None:
        ok &= ready.reindex_like(close).fillna(False).to_numpy(dtype=bool)
    out = np.zeros(c.shape)
    for j in range(c.shape[1]):
        pos = 0.0
        for i in range(c.shape[0]):
            if not ok[i, j]:
                pos = 0.0
            else:
                x = c[i, j]
                if (pos > 0 and x < xl[i, j]) or (pos < 0 and x > xu[i, j]):
                    pos = 0.0
                if pos == 0.0:
                    pos = 1.0 if x > eu[i, j] else -1.0 if x < el[i, j] else 0.0
            out[i, j] = pos
    return pd.DataFrame(out, index=close.index, columns=close.columns)


def entry_sized(state: pd.DataFrame, atr_pct: pd.DataFrame, risk: float) -> pd.DataFrame:
    """Signed weight per position, fixed on its entry day: ``risk / (ATR / close)`` on that day, so a one-ATR move
    against the position costs ``risk`` of equity (the turtles' unit). Held unchanged until the position exits or
    reverses (a reversal is a new entry with a new size); 0 when flat."""
    prev = state.shift(1).fillna(0.0)
    entry = state.ne(0.0) & state.ne(prev)
    unit = (risk / atr_pct).where(entry).ffill()
    return (state * unit).where(state.ne(0.0), 0.0).fillna(0.0)


@strategy('donchian_ls')
def donchian_ls(p, channels: tuple | list = (55, 20), atr_window: int = 20, risk: float = 0.002,
                max_gross: float = 1.0):
    """Donchian channel breakout, long and short (the turtle traders' System 2 at ``channels=(55, 20)``, System 1
    at ``(20, 10)``; tested on futures by Szakmary, Shen & Sharma 2010; the trend premium it harvests is time-series
    momentum, Moskowitz, Ooi & Pedersen 2012; Hurst, Ooi & Pedersen 2017). ``channels`` is (entry N, exit M): long
    on a close above the prior N-session high, short below the prior N-session low, out on a close through the
    opposite prior M-session channel (``breakout_state``). Each position is sized on entry to ``risk`` of equity per
    ATR(``atr_window``) and held at that weight (``entry_sized``); when the sum of |weights| exceeds ``max_gross``
    every position is scaled down pro rata (no leverage)."""
    entry, exit_ = (int(n) for n in channels)
    if entry < 1 or exit_ < 1:
        raise ValueError(f'channels must be positive session counts, not {channels!r}')
    close, high, low = p['close'], p.get('high', p['close']), p.get('low', p['close'])
    eu, el = donchian_channels(high, low, entry)
    xu, xl = donchian_channels(high, low, exit_)
    atr_pct = average_true_range(high, low, close, atr_window) / close
    state = breakout_state(close, eu, el, xu, xl, ready=atr_pct.gt(0) & np.isfinite(atr_pct))
    w = entry_sized(state, atr_pct, risk)
    gross = w.abs().sum(axis=1)
    return w.div((gross / max_gross).clip(lower=1.0), axis=0)

