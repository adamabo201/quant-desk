"""ATR exit overlay: stop-loss, trailing stop and take-profit for any daily long strategy.

Research basis: Kaminski & Lo (2014, "When do stop-loss rules stop losses?") show a
stop adds value only when returns have momentum; Clare, Seaton, Smith & Thomas (2013)
test trailing stops on trend-following portfolios. Experiments ``*-atr-stop`` test this
overlay on each live strategy with the base configuration held fixed.

The rule (one position = one entry into a symbol, long only)
------------------------------------------------------------
* ATR(n): simple mean of the true range over the last ``n`` completed daily bars.
* On entry, record the fill price, the entry date and ``entry_atr`` (ATR of the last
  completed bar before the fill). ``running_high`` starts at the fill price and is raised
  to each completed daily close while the position is open.
* Levels in force after a completed bar with ATR ``atr``:

  - fixed stop:     ``entry_price - k * entry_atr``
  - trailing stop:  ``max(entry_price - k * entry_atr, running_high - k * atr)``
    (chandelier stop on closes; never looser than the initial stop)
  - take-profit:    ``entry_price + tp * entry_atr`` (``tp`` = 0/None: no take-profit)

* Trigger (``trigger``):

  - ``close``: the completed daily close is compared with the levels; an exit is sold at
    the next open (ETFs: the ``open`` session's OPG order; crypto: the 00:10 UTC session,
    i.e. the next UTC day's open). This is what the session-based trader does today.
  - ``intraday``: prices during the next day are compared with those levels (every
    minute live; in the backtest a bar hits the stop if ``low <= stop`` and fills at
    ``min(open, stop)``, a take-profit if ``high >= tp`` and fills at ``max(open, tp)``;
    gaps through a level fill at the open; a bar that touches both counts as the stop).

* Re-entry after a stop or take-profit (``cooloff``):

  - ``cooloff = 0``: flat until the strategy's own target for the symbol is zero at some
    close and then positive again (a fresh entry signal).
  - ``cooloff = N``: as above, or, if sooner, from the N-th completed bar after the exit
    decision (bars = trading days for ETFs, UTC days for crypto) whenever the strategy
    still wants the symbol; re-entry is then a new position with a new entry price/ATR.

  An exit by the strategy's own signal needs no rule.

Everything here is pure: the live trader calls :func:`start`, :func:`roll` and
:func:`evaluate` with numbers from its journal and the latest bars/quotes; the backtest
overlay (:func:`overlay`) calls the same functions day by day, so the two cannot drift.

Live wiring (per sleeve and symbol; ``RECOMMENDED`` holds the validated rule per sleeve)
----------------------------------------------------------------------------------------
Journal per held symbol: ``Position`` fields plus ``blocked`` (bool). ATRs come from
:func:`atr` on completed daily bars only (crypto: UTC days, so never the bar in progress).

1. Fill of a new entry: ``pos = start(fill_price, fill_date, atr_of_last_completed_bar)``.
2. Each session, once a new daily bar has completed (crypto: 00:10 UTC; ETFs: before the
   open session): ``pos = roll(pos, close)``; with ``trigger='close'`` call
   ``evaluate(rule, pos, atr_latest, close)`` and on an exit sell the sleeve's whole
   position in the symbol in this session and set ``blocked``.
3. ``trigger='intraday'`` (crypto only; checked every minute): ``evaluate(rule, pos,
   atr_latest, last_trade_price)``; on an exit sell immediately (market) and set ``blocked``.
4. While ``blocked``, the sleeve's target for the symbol is 0 and its share stays in cash
   (not redistributed, as in the backtest); clear ``blocked`` with :func:`may_reenter`
   (for ``cooloff=0``: once a session computes a zero strategy target for the symbol).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace

import numpy as np
import pandas as pd

from lab.research.backtest import Legs, to_legs

HOLD, STOP, TAKE_PROFIT = 'hold', 'stop', 'take_profit'


@dataclass(frozen=True)
class ExitRule:
    k: float = 3.0              # stop distance in ATRs
    trailing: bool = False      # chandelier stop off the highest close since entry
    tp: float | None = None     # take-profit distance in entry ATRs (None/0 = none)
    atr_window: int = 20
    trigger: str = 'close'      # 'close' (exit at next open) or 'intraday' (exit when touched)
    cooloff: int = 0            # bars after an exit before re-entry (0: wait for a fresh signal)

    def __post_init__(self):
        if self.trigger not in ('close', 'intraday'):
            raise ValueError(f'unknown trigger {self.trigger!r}')
        if not self.k > 0:
            raise ValueError('k must be positive')
        if not self.tp:
            object.__setattr__(self, 'tp', None)  # 0 (TOML has no null) means no take-profit

    @property
    def take_profit(self) -> float | None:
        return self.tp if self.tp else None

    @classmethod
    def config_keys(cls) -> frozenset[str]:
        """Exact overlay keys, including the historical ``exit_atr`` alias."""
        return frozenset(f'exit_{f.name}' for f in fields(cls)) | {'exit_atr'}

    @classmethod
    def from_config(cls, config: dict) -> 'ExitRule | None':
        """Build from supported overlay keys; strategy keys such as ``exit_sma`` stay separate."""
        rule_keys = cls.config_keys()
        keys = {k[5:]: v for k, v in config.items() if k in rule_keys}
        if not keys:
            return None
        if 'atr' in keys:
            keys['atr_window'] = keys.pop('atr')
        return cls(**keys)


@dataclass(frozen=True)
class Position:
    entry_price: float
    entry_date: str
    entry_atr: float
    running_high: float  # highest completed daily close since entry (starts at entry_price)


@dataclass(frozen=True)
class Decision:
    action: str                 # 'hold' | 'stop' | 'take_profit'
    stop: float
    take_profit: float | None

    @property
    def exit(self) -> bool:
        return self.action != HOLD


# ---------------------------------------------------------------- live API (pure)

def start(entry_price: float, entry_date, entry_atr: float) -> Position:
    """A new position after its entry fill. ``entry_atr``: ATR of the last completed bar."""
    return Position(float(entry_price), str(entry_date)[:10], float(entry_atr), float(entry_price))


def roll(pos: Position, close: float) -> Position:
    """Update after a completed daily bar (raises ``running_high`` to the close)."""
    return replace(pos, running_high=close) if close > pos.running_high else pos


def levels(rule: ExitRule, pos: Position, atr: float) -> tuple[float, float | None]:
    """(stop, take_profit) in force, given the ATR of the latest completed bar."""
    entry_atr = pos.entry_atr if math.isfinite(pos.entry_atr) else atr
    stop = pos.entry_price - rule.k * entry_atr
    if rule.trailing and math.isfinite(atr):
        stop = max(stop, pos.running_high - rule.k * atr)
    tp = pos.entry_price + rule.take_profit * entry_atr if rule.take_profit else None
    return stop, tp


def evaluate(rule: ExitRule, pos: Position, atr: float, price: float) -> Decision:
    """What to do at ``price``.

    ``pos.running_high`` and ``atr`` come from completed daily bars only. With
    ``trigger='close'`` call once per completed bar with ``price`` = that close (after
    :func:`roll`) and sell at the next open on an exit. With ``trigger='intraday'`` call
    on every price check with the latest trade price and sell immediately on an exit.
    NaN levels (no ATR yet) never trigger.
    """
    stop, tp = levels(rule, pos, atr)
    if price <= stop:
        return Decision(STOP, stop, tp)
    if tp is not None and price >= tp:
        return Decision(TAKE_PROFIT, stop, tp)
    return Decision(HOLD, stop, tp)


def bar_fill(stop: float, tp: float | None, open_: float, high: float, low: float
             ) -> tuple[str, float] | None:
    """Daily-bar model of intraday monitoring: (action, fill price) or None.

    Gaps through a level fill at the open; a bar touching both levels counts as the stop
    (we cannot know the order within the bar, so assume the worse one)."""
    if open_ <= stop:
        return STOP, open_
    if tp is not None and open_ >= tp:
        return TAKE_PROFIT, open_
    if low <= stop:
        return STOP, stop
    if tp is not None and high >= tp:
        return TAKE_PROFIT, tp
    return None


def may_reenter(rule: ExitRule, signal_reset: bool, bars_since_exit: int) -> bool:
    """May a symbol stopped out (or taken profit on) ``bars_since_exit`` completed bars ago be
    bought again? ``signal_reset``: the strategy's target was zero at some close since the
    exit decision (the decision bar included)."""
    return signal_reset or (rule.cooloff > 0 and bars_since_exit >= rule.cooloff)


def atr(high: pd.DataFrame, low: pd.DataFrame, close: pd.DataFrame, window: int = 20) -> pd.DataFrame:
    """Simple-average true range over ``window`` completed bars (trailing only)."""
    prev = close.shift(1)
    tr = np.maximum(high - low, np.maximum((high - prev).abs(), (low - prev).abs()))
    tr = tr.where(prev.notna(), high - low)
    return tr.rolling(window, min_periods=window).mean()


# Validated exit rule per live sleeve (experiments ``<sleeve>-atr-stop``, 2026-09-25; see
# ``results/exit_overlay.json``). None = no overlay: the strategy's own signal is the exit.
# No sleeve uses a take-profit: every take-profit configuration lowered the dev Sharpe.
RECOMMENDED: dict[str, ExitRule | None] = {
    # Overlay holdout Sharpe 0.72 vs base 0.97 (dev DSR 0.61, FAIL): keep the SMA exit only.
    'etf-sma-trend': None,
    # PASS: holdout Sharpe 0.85 vs 0.60, max DD -21.8% vs -35.0%; fixed stops are a plateau on dev.
    'crypto-trend': ExitRule(k=2, trailing=False, tp=None, atr_window=20, trigger='intraday', cooloff=0),
    # PASS: holdout Sharpe 1.14 vs 0.97, max DD -28.1% vs -43.3%; an isolated dev peak (k=3: ~base).
    'crypto-trend-basket': ExitRule(k=2, trailing=True, tp=None, atr_window=20, trigger='close', cooloff=0),
}


def rule_for(sleeve: str) -> ExitRule | None:
    """The exit rule the live trader should apply to ``sleeve`` (None: no overlay)."""
    return RECOMMENDED.get(sleeve)


# ---------------------------------------------------------------- backtest overlay

def overlay(prices: dict[str, pd.DataFrame], target: pd.DataFrame, execution: str,
            rule: ExitRule) -> Legs:
    """Apply ``rule`` to a strategy's targets; returns Legs for :func:`backtest.run`.

    ``execution`` is the base strategy's (``next_open`` or ``close``). The base target
    is passed through unchanged except that a stopped symbol is held at zero until its
    base target resets (see module docstring). Intraday exits end the day's intraday leg
    at the fill price (``Legs.exit_price``) and hold nothing overnight.
    """
    if execution not in ('next_open', 'close'):
        raise ValueError(f'exit overlay supports next_open/close execution, not {execution!r}')
    close = prices['close'].reindex(columns=target.columns)
    open_ = prices['open'].reindex(columns=target.columns)
    high = prices['high'].reindex(columns=target.columns)
    low = prices['low'].reindex(columns=target.columns)
    a = atr(high, low, close, rule.atr_window)
    target = target.reindex(close.index).fillna(0.0)
    dates = [str(d.date()) for d in close.index]
    out = np.zeros(target.shape)
    exit_px = np.full(target.shape, np.nan)
    cut = np.zeros(target.shape, dtype=bool)  # overnight leg into day i forced flat
    intraday = rule.trigger == 'intraday'
    n = len(close)
    for j, sym in enumerate(target.columns):
        O, H, L, C = (f[sym].to_numpy(float) for f in (open_, high, low, close))
        A, W = a[sym].to_numpy(float), target[sym].to_numpy(float)
        pos, blocked, exited_at = None, False, 0
        for i in range(n):
            if execution == 'next_open' and i > 0:          # open of day i: apply yesterday's decision
                if out[i - 1, j] <= 0:
                    pos = None
                elif pos is None and math.isfinite(O[i]):
                    pos = start(O[i], dates[i], A[i - 1])
            if pos is not None and intraday and i > 0 and math.isfinite(L[i]):
                stop, tp = levels(rule, pos, A[i - 1])
                hit = bar_fill(stop, tp, O[i], H[i], L[i])
                if hit:
                    exit_px[i, j] = hit[1]
                    if i + 1 < n:
                        cut[i + 1, j] = True
                    pos, blocked, exited_at = None, True, i
            if pos is not None and math.isfinite(C[i]):     # close of day i
                pos = roll(pos, C[i])
                if not intraday and evaluate(rule, pos, A[i], C[i]).exit:
                    blocked, exited_at = True, i            # sold at the next open
            if blocked and may_reenter(rule, W[i] <= 0, i - exited_at):
                blocked = False
            out[i, j] = 0.0 if blocked else W[i]
            if execution == 'close':                        # traded at this close
                if out[i, j] <= 0:
                    pos = None
                elif pos is None and math.isfinite(C[i]):
                    pos = start(C[i], dates[i], A[i])
    held = pd.DataFrame(out, index=target.index, columns=target.columns)
    legs = to_legs(held, execution)
    legs.overnight = legs.overnight.mask(pd.DataFrame(cut, index=target.index, columns=target.columns), 0.0)
    legs.exit_price = pd.DataFrame(exit_px, index=target.index, columns=target.columns)
    return legs
