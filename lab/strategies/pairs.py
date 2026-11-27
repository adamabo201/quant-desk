"""Pairs trading: relative-value statistical arbitrage between economically linked ETFs.

Registered into the shared STRATEGIES table (``lab.strategies.library`` imports this module). The book is
dollar neutral: every open pair is long one leg and short the other with equal capital, so a
negative weight is a short that pays borrow (``lab.research.backtest``). Gross exposure never exceeds 1.

Distance method of Gatev, Goetzmann & Rouwenhorst (2006, RFS, "Pairs Trading: Performance of a
Relative-Value Arbitrage Rule"): at each formation date the candidate pairs are ranked by the sum
of squared deviations (SSD) between their normalized price paths over a trailing formation window,
and the closest ``n_pairs`` are traded until the next formation date. A traded pair opens when its
log price spread moves more than ``entry`` formation standard deviations from its formation mean
and closes when the spread returns to the mean. Every quantity at row t uses closes up to t only:
formation dates come from the trading calendar seen so far and the selection, mean and standard
deviation from the trailing window that ends at the formation close (the backtester adds the
execution lag).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab.strategies.library import strategy


def formation_rows(index: pd.DatetimeIndex, months: int) -> np.ndarray:
    """Row positions of the first trading day of each ``months``-month block (January and July for 6).

    A row is the first trading day of its month when the previous row lies in another month, so it is
    known from the index up to that row; the very first row has no previous row and never counts."""
    if months < 1 or 12 % months:
        raise ValueError(f'trade_months must divide 12, not {months!r}')
    month = np.asarray(index.month)
    first = np.r_[False, month[1:] != month[:-1]]
    return np.flatnonzero(first & ((month - 1) % months == 0))


def select_pairs(close: pd.DataFrame, pairs, end: int, formation: int, n_pairs: int) -> list[tuple]:
    """The ``n_pairs`` closest candidate pairs on the ``formation`` closes ending at row ``end`` (inclusive).

    Each entry is ``(ssd, a, b, mean, std)``: GGR's distance (sum of squared differences of the two
    price paths, each normalized to 1 on the window's first close) and the mean and sample standard
    deviation of the log spread ``log(a) - log(b)`` over the same window. A pair needs a positive,
    finite close for both legs on every row of the window. Ties sort by the pair's names."""
    start = end - formation + 1
    if start < 0:
        return []
    scored = []
    for a, b in pairs:
        if a not in close or b not in close:
            continue
        xa = close[a].to_numpy(dtype=float)[start:end + 1]
        xb = close[b].to_numpy(dtype=float)[start:end + 1]
        if not (np.isfinite(xa).all() and np.isfinite(xb).all() and (xa > 0).all() and (xb > 0).all()):
            continue
        ssd = float(np.sum((xa / xa[0] - xb / xb[0]) ** 2))
        spread = np.log(xa) - np.log(xb)
        mean, std = float(spread.mean()), float(spread.std(ddof=1))
        if not std > 0:
            continue
        scored.append((ssd, a, b, mean, std))
    scored.sort(key=lambda row: (row[0], row[1], row[2]))
    return scored[:n_pairs]


def pair_positions(z: np.ndarray, entry: float, exit: float, stop: float, max_hold: int) -> np.ndarray:
    """Position in the spread ``log(a) - log(b)`` on each row of one trading period, from its z-score.

    +1 is long the spread (long a, short b), opened when z < -entry; -1 is short the spread, opened
    when z > entry. Never opened beyond ``stop``. An open position closes when z returns to the mean
    (z <= exit for a short spread, z >= -exit for a long one) and may reopen on a later divergence.
    It is stopped when |z| > ``stop`` or once held ``max_hold`` rows, and a non-finite z (a missing
    price) closes it; after a stop the pair stays flat until the next formation date."""
    out = np.zeros(len(z))
    pos, age, done = 0, 0, False
    for i, zi in enumerate(z):
        if not np.isfinite(zi):
            pos, done = 0, True
        elif pos:
            age += 1
            if abs(zi) > stop or age >= max_hold:
                pos, done = 0, True
            elif (pos < 0 and zi <= exit) or (pos > 0 and zi >= -exit):
                pos = 0
        if not pos and not done and np.isfinite(zi) and entry < abs(zi) <= stop:
            pos, age = (-1 if zi > 0 else 1), 0
        out[i] = pos
    return out


@strategy('pairs_distance_ls')
def pairs_distance_ls(p, pairs=(), formation=252, trade_months=6, n_pairs=4, entry=2.0, exit=0.0, stop=4.0,
                      max_hold=63):
    """GGR (2006) distance-method pairs trading on pre-specified, economically linked ETF pairs.

    On the first trading day of every ``trade_months`` block the candidate ``pairs`` are ranked by
    SSD over the trailing ``formation`` closes and the ``n_pairs`` closest are traded from that close
    until the next formation date (``select_pairs``). Every position is reset at a formation date
    (GGR close all open pairs at the end of the trading period); a re-selected pair whose new z-score
    is still past ``entry`` re-opens on the same close, so it trades nothing. The z-score is the log
    spread minus the formation mean over the formation standard deviation (``pair_positions``). Each
    pair slot holds 0.5 / ``n_pairs`` of capital per leg, so the book is dollar neutral with gross at
    most 1; unused slots (fewer eligible or open pairs) stay in cash."""
    if n_pairs < 1 or formation < 20 or max_hold < 1:
        raise ValueError('need n_pairs >= 1, formation >= 20 and max_hold >= 1')
    if not 0 <= exit < entry < stop:
        raise ValueError('need 0 <= exit < entry < stop')
    pairs = [tuple(pair) for pair in pairs]
    if any(len(pair) != 2 or pair[0] == pair[1] for pair in pairs) or len(set(map(frozenset, pairs))) != len(pairs):
        raise ValueError('pairs must be distinct (a, b) pairs of two different symbols')
    close = p['close']
    log_close = np.log(close.where(close > 0)).to_numpy(dtype=float)
    col = {c: i for i, c in enumerate(close.columns)}
    weights = np.zeros(close.shape)
    slot = 0.5 / n_pairs
    starts = list(formation_rows(close.index, trade_months))
    for f, end in zip(starts, starts[1:] + [len(close)]):
        for _, a, b, mean, std in select_pairs(close, pairs, f, formation, n_pairs):
            z = (log_close[f:end, col[a]] - log_close[f:end, col[b]] - mean) / std
            pos = pair_positions(z, entry, exit, stop, max_hold)
            weights[f:end, col[a]] += pos * slot
            weights[f:end, col[b]] -= pos * slot
    return pd.DataFrame(weights, index=close.index, columns=close.columns)
