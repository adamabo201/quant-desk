"""Vectorized daily backtester with separate overnight and intraday legs.

A strategy returns target weights decided with information up to the close of
day t. ``execution`` controls when those targets become positions:

* ``next_open`` (default): traded at the open of t+1. The overnight gap into
  t+1 is still held at the old weights, which is what actually happens.
* ``close``: traded at the close of t (market-on-close). Only valid when the
  signal can be computed a few minutes before the close.
* ``legs``: the strategy supplies both legs explicitly (overnight/intraday
  effects such as "hold only overnight").

Weights are fractions of equity, rebalanced to target at each trade point, so
turnover is |change in target|. Weight drift between rebalances is ignored; that
is a second-order effect at daily resolution. Costs are charged per unit of
turnover in basis points (half-spread + slippage + commission/fee).

Shorts are negative weights: they earn minus the asset's return, and trading them
costs the same per unit of turnover as longs (covering a short and opening a long
are both |change in weight|, so flipping from -1 to +1 is turnover 2). A short held
overnight also pays a borrow fee: ``borrow`` is an annual rate (a scalar or one per
symbol), charged on the overnight leg's short exposure for the calendar days since
the previous row (a Friday-to-Monday short pays three days), which is how brokers
accrue it on end-of-day short positions. Short sale proceeds earn nothing here,
which is conservative. ``daily`` reports long and short exposure and the gross
contribution of each side separately.

Perpetual futures pay ``funding`` instead of borrow (positive: longs pay, shorts receive). An
optional ``funding_stress`` (#624, an experiment's ``[funding_stress]`` table) scales it by side:
a payment by the side's ``*_pay`` multiplier and a receipt by its ``*_receive``, never milder than
FUNDING_STRESS. Without one (the default) funding is booked exactly as before.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class Legs:
    overnight: pd.DataFrame  # held from close t-1 to open t (indexed by t)
    intraday: pd.DataFrame   # held from open t to close t
    # Optional intraday exit fills (e.g. a stop-loss): where set, the intraday leg of day t
    # ends at this price instead of the close. The caller must hold nothing overnight after.
    exit_price: pd.DataFrame | None = None
    # Optional extra turnover (fraction of equity per symbol) charged at the cost rate on its
    # day without changing the position, e.g. an option overlay's monthly roll.
    roll: pd.DataFrame | None = None


@dataclass
class Result:
    daily: pd.DataFrame      # gross, cost, net, turnover, exposure
    weights: pd.DataFrame    # end-of-day (intraday leg) weights

    @property
    def net(self) -> pd.Series:
        return self.daily['net']


def to_legs(target: pd.DataFrame, execution: str = 'next_open') -> Legs:
    target = target.fillna(0.0)
    if execution == 'close':
        held = target.shift(1).fillna(0.0)
        return Legs(held, held)
    if execution == 'next_open':
        return Legs(target.shift(2).fillna(0.0), target.shift(1).fillna(0.0))
    raise ValueError(f'unknown execution {execution!r}')


def _per_symbol(value: float | pd.Series, columns: pd.Index) -> float | pd.Series:
    return value if np.isscalar(value) else value.reindex(columns).fillna(float(value.mean()))


def run(prices: dict[str, pd.DataFrame], target: pd.DataFrame | Legs,
        execution: str = 'next_open', cost_bps: float | pd.Series = 3.0,
        borrow: float | pd.Series = 0.0, funding: pd.DataFrame | None = None,
        funding_stress: dict | None = None) -> Result:
    """``funding`` (perpetual futures): the day's summed funding rate per symbol, paid by
    the intraday-leg position (positive: longs pay, shorts receive). ``funding_stress`` (#624):
    None books it as is; a ``[funding_stress]`` table (completed by ``funding_stress_multipliers``)
    scales each symbol's day by its side and by whether it pays or receives (``_stressed_funding``)."""
    open_, close = prices['open'], prices['close']
    legs = target if isinstance(target, Legs) else to_legs(target, execution)
    on = legs.overnight.reindex_like(close).fillna(0.0)
    intra = legs.intraday.reindex_like(close).fillna(0.0)
    # An asset cannot be held on a day it has no price (before listing, halts).
    tradable = close.notna() & open_.notna()
    on, intra = on.where(tradable, 0.0), intra.where(tradable, 0.0)

    r_on = (open_ / close.shift(1) - 1).where(tradable, 0.0).fillna(0.0)
    end = close if legs.exit_price is None else legs.exit_price.reindex_like(close).fillna(close)
    r_id = (end / open_ - 1).where(tradable, 0.0).fillna(0.0)
    port_on = (on * r_on).sum(axis=1)
    port_id = (intra * r_id).sum(axis=1)
    gross = (1 + port_on) * (1 + port_id) - 1

    def side(sign: int) -> pd.Series:  # additive gross contribution of the long (+1) or short (-1) book
        return (((on * sign).clip(lower=0) * r_on).sum(axis=1)
                + ((intra * sign).clip(lower=0) * r_id).sum(axis=1)) * sign

    bps = _per_symbol(cost_bps, close.columns)
    trade_open = (intra - on).abs()
    trade_close = (on.shift(-1).fillna(intra) - intra).abs()  # into tomorrow's overnight leg
    turnover = trade_open + trade_close
    if legs.roll is not None:
        turnover = turnover + legs.roll.reindex_like(close).fillna(0.0).abs().where(tradable, 0.0)
    cost = (turnover * bps).sum(axis=1) / 1e4

    days = pd.Series(close.index, index=close.index).diff().dt.days.fillna(1).clip(lower=1)
    borrow_cost = ((-on).clip(lower=0) * _per_symbol(borrow, close.columns)).sum(axis=1) * days / 365
    paid = (intra * funding.reindex_like(close).fillna(0.0)).sum(axis=1) if funding is not None else gross * 0
    if funding_stress is not None:  # #624: off (None) leaves ``paid`` exactly as above
        if funding is None:
            raise ValueError('funding_stress needs funding')
        funding_stress = funding_stress_multipliers(funding_stress)
        paid = _stressed_funding(intra, funding.reindex_like(close).fillna(0.0), funding_stress)

    daily = pd.DataFrame({'gross': gross, 'cost': cost, 'borrow': borrow_cost, 'funding': paid,
                          'net': gross - cost - borrow_cost - paid,
                          'turnover': turnover.sum(axis=1),
                          'exposure': intra.abs().sum(axis=1),
                          'long': intra.clip(lower=0).sum(axis=1),
                          'short': (-intra).clip(lower=0).sum(axis=1),
                          'gross_long': side(1), 'gross_short': side(-1)})
    if funding is not None:  # which source priced the funding, for the trial record (#359; metrics.summary)
        daily.attrs.update(_funding_label(funding))
    if funding_stress is not None:
        daily.attrs['funding_stress'] = dict(funding_stress)
    # Start on the day of the first trade (it may be the close before the first held day).
    first = (on.abs().sum(axis=1) + intra.abs().sum(axis=1) + turnover.sum(axis=1)).to_numpy().nonzero()[0]
    start = daily.index[first[0]] if len(first) else daily.index[-1]
    return Result(daily.loc[start:], intra.loc[start:])


FUNDING_LABEL = ('funding_source', 'funding_from')

# funding_stress (#624): the multipliers on funding a perps position pays or receives, by side. With these defaults a
# long pays 150% of positive funding and receives 50% of negative funding, and a short receives 50% of positive funding
# and pays 150% of negative funding. An experiment turns it on with a ``[funding_stress]`` table (lab.research.registry); each
# key it names replaces that default. Tighten-only against these defaults, as [promotion] is against
# DEFAULT_PROMOTION (#653): a ``*_pay`` multiplier is at least its default (1.5) and a ``*_receive`` multiplier lies in
# [0, its default (0.5)], so a table never stresses funding less than #624 specifies.
FUNDING_STRESS = {'long_pay': 1.5, 'long_receive': 0.5, 'short_pay': 1.5, 'short_receive': 0.5}


def _finite_number(value) -> bool:
    """A real number that is finite as a float (a TOML integer may be too large for one)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def funding_stress_problems(table) -> list[str]:
    """Every way a ``[funding_stress]`` table is not a stress at least as severe as FUNDING_STRESS (empty when it
    is one)."""
    if not isinstance(table, dict):
        return ['[funding_stress] must be a table']
    out = []
    for key, value in table.items():
        if key not in FUNDING_STRESS:
            out.append(f'[funding_stress] {key} is not a multiplier (only {", ".join(FUNDING_STRESS)})')
        elif not _finite_number(value):
            shown = repr(value) if len(repr(value)) <= 40 else f'{repr(value)[:20]}...'
            out.append(f'[funding_stress] {key} = {shown} is not a finite number')
        elif key.endswith('_pay') and value < FUNDING_STRESS[key]:
            out.append(f'[funding_stress] {key} = {value} is below {FUNDING_STRESS[key]}: milder than the #624 '
                       'stress (a cost may only be raised further)')
        elif key.endswith('_receive') and not 0 <= value <= FUNDING_STRESS[key]:
            out.append(f'[funding_stress] {key} = {value} is outside [0, {FUNDING_STRESS[key]}]: a receipt may only '
                       'shrink further than the #624 stress')
    return out


def funding_stress_multipliers(table: dict | None) -> dict | None:
    """The complete multipliers of a ``[funding_stress]`` table: None when there is none (off), else FUNDING_STRESS
    with the table's own values, as floats. Raises ValueError for a table that is not a stress."""
    if table is None:
        return None
    problems = funding_stress_problems(table)
    if problems:
        raise ValueError('; '.join(problems))
    return {key: float(table.get(key, default)) for key, default in FUNDING_STRESS.items()}


def _stressed_funding(intra: pd.DataFrame, rate: pd.DataFrame, stress: dict) -> pd.Series:
    """The day's funding paid (positive) or received (negative) by the book, each symbol's amount scaled by its side
    (the sign of its intraday weight) and by whether it pays (amount > 0) or receives (amount < 0)."""
    owed = intra * rate
    long = intra > 0
    scale = np.where(owed > 0, np.where(long, stress['long_pay'], stress['short_pay']),
                     np.where(long, stress['long_receive'], stress['short_receive']))
    return (owed * scale).sum(axis=1)


def _funding_label(funding: pd.DataFrame) -> dict:
    """Which source priced ``funding`` (#359): the frame's own ``funding_source``/``funding_from`` attrs when it
    carries them, else what ``lab.data.loaders.funding`` last returned for its columns in this process. lab.research.registry builds
    the frame from ``data.funding(symbol)`` just before the run, and a DataFrame built from a dict of series keeps
    none of their attrs. Empty when neither knows (e.g. a synthetic frame): the record then says nothing."""
    own = {k: funding.attrs[k] for k in FUNDING_LABEL if funding.attrs.get(k)}
    if own:
        return own
    from lab.data import loaders as data  # lazy: nothing else here needs the data layer
    return data.funding_label([str(c) for c in funding.columns])


def buy_and_hold(prices: dict[str, pd.DataFrame], symbol: str) -> Result:
    close = prices['close'][[symbol]]
    target = pd.DataFrame(1.0, index=close.index, columns=[symbol]).where(close.notna(), 0.0)
    sub = {k: v[[symbol]] for k, v in prices.items()}
    return run(sub, target, 'close', 0.0)
