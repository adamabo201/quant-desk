"""RSI divergence (Wilder 1978): momentum-oscillator divergence as an exhaustion and reversal signal.

Registered into the shared STRATEGIES table. Regular divergence only:

* bullish: two consecutive confirmed swing lows of the close, the later one lower in price (a lower low) while
  RSI at the later one is higher (a higher low): go long;
* bearish: two consecutive confirmed swing highs, the later one higher in price (a higher high) while RSI is
  lower (a lower high): go short (perps for crypto; ETFs pay borrow; ``long_only`` drops this side).

Swing points use a fixed ``pivot`` = k rule on closes: a swing low at bar j is strictly below each of the k
closes before it and at or below each of the k closes after it (a flat bottom counts once, at its first bar); a
swing high mirrors it. A swing at j is only known at the close of j + k (its confirmation lag), and the signal is
generated then, never at j: ``divergence_events`` walks forward in time and at bar t looks at closes up to t only.
The two swings must be ``min_gap``..``max_gap`` bars apart, and both must lie at least ``min_history`` bars into the
symbol's own history (RSI warm-up).

A position opens at the confirmation close if RSI has not already crossed 50 the other way (else the exit is
already due), and the optional trend filter agrees (longs only above the ``trend_window``-day SMA, shorts only
below). It closes when RSI(14) crosses ``exit_level`` (>= for longs, <= for shorts) or after ``max_hold`` bars; an
opposite divergence flips it, a same-side one restarts its clock. Each symbol is one equal slot of capital
(1 / the number of symbols with a price that day), so gross exposure never exceeds 1.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import _rsi, strategy


def divergence_events(close: np.ndarray, rsi: np.ndarray, pivot: int, min_gap: int = 10, max_gap: int = 60,
                      start: int = 0) -> np.ndarray:
    """+1 / -1 at the bar t where a bullish / bearish regular divergence is confirmed (t = later swing + pivot),
    else 0. Walks forward: the decision at t reads ``close[:t + 1]`` and ``rsi[:t + 1]`` only."""
    if pivot < 1:
        raise ValueError(f'pivot must be >= 1, not {pivot}')
    close, rsi = np.asarray(close, float), np.asarray(rsi, float)
    n = len(close)
    events = np.zeros(n, dtype=int)
    last = {1: None, -1: None}  # the most recent confirmed swing low (+1) and swing high (-1), as bar indices
    for t in range(2 * pivot, n):
        j = t - pivot  # the candidate swing bar, confirmed by closes j+1..t
        if j < start:
            continue
        x, left, right = close[j], close[j - pivot:j], close[j + 1:t + 1]
        if not (np.isfinite(x) and np.isfinite(left).all() and np.isfinite(right).all() and np.isfinite(rsi[j])):
            continue
        if x < left.min() and x <= right.min():
            side = 1
        elif x > left.max() and x >= right.max():
            side = -1
        else:
            continue
        prev, last[side] = last[side], j
        if prev is None or not min_gap <= j - prev <= max_gap:
            continue
        if side == 1 and close[j] < close[prev] and rsi[j] > rsi[prev]:
            events[t] = 1
        elif side == -1 and close[j] > close[prev] and rsi[j] < rsi[prev]:
            events[t] = -1
    return events


def hold_positions(events: np.ndarray, rsi: np.ndarray, up: np.ndarray, down: np.ndarray, max_hold: int,
                   exit_level: float = 50.0, long_only: bool = False) -> np.ndarray:
    """The +1 / 0 / -1 position decided at each close from the divergence events (see the module docstring)."""
    out = np.zeros(len(events))
    pos, age = 0, 0
    for t in range(len(events)):
        if pos:
            age += 1
            if (age >= max_hold or (pos > 0 and rsi[t] >= exit_level)
                    or (pos < 0 and rsi[t] <= exit_level)):
                pos = 0
        if events[t] > 0 and rsi[t] < exit_level and up[t]:
            pos, age = 1, 0
        elif events[t] < 0 and not long_only and rsi[t] > exit_level and down[t]:
            pos, age = -1, 0
        out[t] = pos
    return out


@strategy('rsi_divergence')
def rsi_divergence(p, pivot=5, max_hold=20, trend_window=0, rsi_n=14, min_gap=10, max_gap=60, exit_level=50.0,
                   min_history=60, long_only=False):
    """Regular RSI divergence (Wilder 1978) traded both ways as a short-horizon reversal: long after a confirmed
    bullish divergence, short after a bearish one, out on RSI crossing ``exit_level`` or after ``max_hold`` bars,
    one equal slot per symbol. ``trend_window`` > 0 takes longs only above that SMA and shorts only below it."""
    close = p['close']
    held = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for sym in close.columns:
        first = close[sym].first_valid_index()
        if first is None:
            continue
        s = close[sym].loc[first:]
        rsi = _rsi(s, rsi_n).to_numpy(float)
        if trend_window:
            sma = s.rolling(trend_window).mean()
            up, down = (s > sma).to_numpy(), (s < sma).to_numpy()
        else:
            up = down = np.ones(len(s), dtype=bool)
        events = divergence_events(s.to_numpy(float), rsi, pivot, min_gap, max_gap, start=min_history)
        held.loc[s.index, sym] = hold_positions(events, rsi, up, down, max_hold, exit_level, long_only)
    live = close.notna().sum(axis=1).clip(lower=1)
    return held.where(close.notna(), 0.0).div(live, axis=0)
