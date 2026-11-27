"""Equity-perp funding carry (QUEUE row 86, pre-registered in #2945, built in #3647).

    python -m lab.research.studies.equity_perp_funding_carry --status     # data coverage only: counts, never a rate
    python -m lab.research.studies.equity_perp_funding_carry --develop    # the dev window's four trials and its bar
    python -m lab.research.studies.equity_perp_funding_carry --look       # the one forward look, on or after look_after
    python -m lab.research.studies.equity_perp_funding_carry --pull-okx   # archive OKX's public funding (secondary)

Experiment ``lab/experiments/equity-perp-funding-carry.toml``: its notes fix the rule, the costs, the windows and the
bars, and every rule constant here is read from its ``[fixed]`` and ``[grid]`` tables or quotes its notes. Long the
stock (Alpaca SIP 1-minute bars, split-adjusted), short its Hyperliquid trade.xyz perp (4h candle opens, hourly
funding: the proxy for the OKX demo X-perp), equal notional, while the trailing funding is rich. Shadow only: no
account, key or order of any kind; the market-data reads are other studies' public readers (``xvenue_data``,
``tokenized_stock_gap``), pinned by ``fixed.recorder_commit``.

Clock and look-ahead: times are UTC epoch ms. One decision a session day at 20:00 UTC. The decision on day D reads
the funding prints stamped on UTC days D-L..D-1 (all public by D 00:00) and the two marks of that instant: the perp's
4h candle opening at 20:00 and the close of the stock's 1-minute bar starting 19:59 (its close is the 20:00 price).
Nothing stamped after the mark is read by a decision (``test_later_data_never_changes_a_decision``). A pair earns the
funding prints stamped in (previous mark, mark], each on the perp notional at the print.

One-look discipline: ``status`` reports counts only, never a rate, price, return or P&L. ``develop`` and ``look``
refuse while ``OPEN_POINTS`` is not empty, whatever ``--force`` says, and on code that is not the frozen one
(``frozen_check``). ``look`` also refuses, ``--force`` or not, without a develop pass that cleared its bar or over a
saved verdict (the gate's #3608 and #3621 rules, which bind backtest tomls, applied here by hand); and without
``--force`` before ``fixed.look_after`` or a second time; a forced look fails. Each run records the sha256 of every
data file it read (``manifest``).

Disclosures (the review of #3651, in every result as ``disclosures``): A7, the universe is the names OKX demo listed on
2026-11-13, the end of the dev window, which flatters the dev result (the forward holdout is clean); A8, the DSR mixes
this study's per-session Sharpes with the carry family's per-calendar-day ones, so the family spread is about
sqrt(365/252) too small, as the toml's own words fix it.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import re
import subprocess
import tomllib
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from lab.calendars import nyse
from lab.data import loaders as data
from lab.paths import REPO
from lab.research import backtest, cash_hurdle, metrics, registry

EXPERIMENT = 'equity-perp-funding-carry'
STUDY = 'equity_perp_funding_carry'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS

MIN_MS, HOUR_MS, DAY_MS = 60_000, 3_600_000, 86_400_000
CANDLE_MS = 4 * HOUR_MS
NAMES = tuple(EXP.universe)
PERP_FOR = {'QQQ': 'xyz:XYZ100', 'SPY': 'xyz:SP500'}     # notes: the index perps stand for the two ETFs
GRID = tuple((lb, e) for lb in EXP.grid['lookback_days'] for e in EXP.grid['entry_apr'])
EXIT_APR = FIX['exit_apr']
K = FIX['capital_per_notional']                         # 1.5: the stock at 1.0, the perp margin at 0.5
MIN_DIVISOR = FIX['min_names_divisor']                  # each active name gets 1 / max(active names, 4) of capital
STOCK_COST = FIX['stock_cost_bps'] * FIX['cost_stress'] / 1e4   # 10 bp a side
PERP_COST = FIX['perp_cost_bps'] * FIX['cost_stress'] / 1e4     # 14 bp a side
STRESS = backtest.FUNDING_STRESS                        # fixed.funding_stress: receiving x0.5, paying x1.5
MARGIN_MOVE = FIX['margin_close_move']
MARGIN_PENALTY = FIX['margin_close_penalty_bps'] / 1e4
DECISION_MS = sum(int(x) * u for x, u in zip(FIX['decision_clock_utc'].split(':'), (HOUR_MS, MIN_MS)))
MAX_MISSING_SHARE = 0.05             # notes: a name with more than 5% of its base hours missing is dropped
MIN_FUNDING_SHARE = 0.50             # notes, holdout bar: funding share > 50%
STOCK_LOOKBACK_MS = 5 * MIN_MS       # P9: a missing 19:59 bar takes the last bar starting 19:55..19:58, never later
DEFLATION_FAMILY = tuple(FIX['deflation_family'])
PPY = 365                            # calendar annualisation (P12)
LEAD_DAYS = 10                       # data read before a window: the lookback and the first period's start
MODULE_PATH = f'lab/research/studies/{STUDY}.py'
TOML_PATH = f'lab/experiments/{EXPERIMENT}.toml'
# P2: the reader functions fixed.recorder_commit pins, by name (both files are shared, so not the whole file).
READER = {'lab/research/studies/xvenue_data.py': ('get', '_throttle', '_ms', '_funding_hyperliquid',
                                                     '_okx_month_files', '_funding_okx', 'symbol'),
          'lab/research/studies/tokenized_stock_gap.py': ('_alpaca', 'alpaca_frame')}
HL_INFO = 'https://api.hyperliquid.xyz/info'
CACHE = data.CACHE / STUDY
OKX_ARCHIVE = 'okx-funding.json'
OKX_INSTRUMENTS = 'https://www.okx.com/api/v5/public/instruments?instType=SWAP'
OKX_HISTORY_DAYS = 92                # OKX serves about three months of funding history (the notes)
DEV = tuple(EXP.dev)
HOLDOUT = tuple(EXP.holdout)
LOOK_AFTER = date.fromisoformat(FIX['look_after'])
assert FIX['funding_stress'] == 'backtest.FUNDING_STRESS'

# The blind research review of PR #3651 (2026-11-25) ruled every point the pre-registration left open (P1-P17, the
# toml's dated note of that day; P3 and P17 changed, the rest accepted as coded) and asked for fixes A1-A6, all applied
# and cited below by those names. One point stays open until a follow-up PR fills fixed.study_commit with the commit
# that merged this module (a toml-only change): until then develop and the look are refused.
# Disclosures the review asked for (A7, A8), written into every develop and look result:
DISCLOSURES = (
    'A7: the universe is the names OKX demo listed as USDT perps on 2026-11-13, the end of the dev window, so it was '
    'chosen knowing which equity perps had survived to then; that flatters the dev result. The forward holdout is clean.',
    "A8: the DSR deflates this study's per-session Sharpes (about 252 a year) with the carry family's per-calendar-day "
    "Sharpes (365 a year), so the family's spread is about sqrt(365/252) too small; this follows the toml's own words.",
)
OPEN_POINTS = (() if re.fullmatch(r'[0-9a-f]{40}', str(FIX.get('study_commit'))) else (
    'study_commit not pinned: a follow-up PR fills fixed.study_commit with the commit that merged this module',))


def _ms(d: str | date) -> int:
    x = date.fromisoformat(d) if isinstance(d, str) else d
    return int(datetime(x.year, x.month, x.day, tzinfo=timezone.utc).timestamp() * 1000)


def _day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


def _z(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _iso(ms: int | None) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec='seconds')


def _num(x) -> float | None:
    return None if x is None or not math.isfinite(x) else float(x)


def perp_name(ticker: str) -> str:
    return PERP_FOR.get(ticker, f'xyz:{ticker}')


# ---------------------------------------------------------------- calendar and marks

def decision_days(start: str, end: str) -> list[date]:
    """The window's decision days: NYSE sessions (P11) less the 13:00 ET early closes, which the notes treat as
    non-session days (no decision, no trade, no mark; their funding accrues to the next mark)."""
    lo, hi = date.fromisoformat(start), date.fromisoformat(end)
    out = []
    for o in range(lo.toordinal(), hi.toordinal() + 1):
        d = date.fromordinal(o)
        if d.weekday() < 5 and d.isoformat() not in nyse.HOLIDAYS and d.isoformat() not in nyse.EARLY_CLOSES:
            out.append(d)
    return out


def mark_of(d: date) -> int:
    return _ms(d) + DECISION_MS


def previous_mark(d: date) -> int:
    """The decision mark before day ``d``'s (the first period's start)."""
    x = d - timedelta(days=1)
    while not decision_days(x.isoformat(), x.isoformat()):
        x -= timedelta(days=1)
    return mark_of(x)


@dataclass
class Minutes:
    """One name's 1-minute bars: start times (ms, sorted) and closes."""
    t: np.ndarray
    c: np.ndarray

    @classmethod
    def of(cls, rows: dict[int, float]) -> 'Minutes':
        ts = sorted(rows)
        return cls(np.asarray(ts, dtype=np.int64), np.asarray([rows[t] for t in ts], dtype=float))

    def at_mark(self, m: int) -> float | None:
        """The close at mark ``m``: the bar starting m - 1 minute, else the last starting in [m - 5 m, m - 1 m) (P9);
        never a bar starting at or after ``m``."""
        i = int(np.searchsorted(self.t, m - MIN_MS, 'right')) - 1
        return float(self.c[i]) if i >= 0 and self.t[i] >= m - STOCK_LOOKBACK_MS else None

    def next_close(self, t: int) -> float | None:
        """The close of the first bar starting at or after ``t`` - 1 minute (its close is at or after ``t``), in any
        session (P7)."""
        i = int(np.searchsorted(self.t, t - MIN_MS, 'left'))
        return float(self.c[i]) if i < len(self.t) else None


@dataclass
class Data:
    """What a run reads: per name the hourly funding prints, the perp's 4h candle opens and the stock's minutes, the
    stock's split ex-dates; the T-bill series; and the files read (``manifest``)."""
    funding: dict[str, list[tuple[int, float]]]
    perp: dict[str, dict[int, float]]
    stock: dict[str, Minutes]
    splits: dict[str, set[date]] = field(default_factory=dict)
    tbill: pd.Series | None = None
    files: list[Path] = field(default_factory=list)
    okx: dict = field(default_factory=dict)          # the OKX archive (secondary); its file is in ``files`` (A5)


# ---------------------------------------------------------------- funding: coverage and the signal

def paid_day(t: int) -> date:
    """Ruling P3: the UTC day of the hour a print pays for, the day of floor-to-hour(t) - 1 ms; the print stamped at
    00:00 closes the day before, as funding_carry's day D holds the prints in (D-1, D]."""
    return _day(t // HOUR_MS * HOUR_MS - 1)


def first_complete_day(prints: list[tuple[int, float]]) -> date | None:
    """The first UTC day with 24 distinct hourly prints paying for it (P4)."""
    hours: dict[date, set[int]] = {}
    for t, _ in prints:
        hours.setdefault(paid_day(t), set()).add(t // HOUR_MS)
    return min((d for d, h in hours.items() if len(h) >= 24), default=None)


def coverage(prints: list[tuple[int, float]], start: str, end: str) -> dict:
    """Counts only (the notes' pre-trial report): the prints in the base, every hour from the name's first print (or
    ``start`` if later) through ``end``, and the hours of that base with no print. ``drop``: more than 5% missing."""
    lo, hi = _ms(start), _ms(end) + DAY_MS
    stamped = sorted({t // HOUR_MS * HOUR_MS for t, _ in prints if t < hi})
    if not stamped:
        return {'prints': 0, 'base_hours': 0, 'missing_hours': 0, 'first_print': None, 'first_complete_day': None,
                'drop': True}
    base0 = max(lo, stamped[0])
    base = (hi - base0) // HOUR_MS
    have = sum(1 for h in stamped if h >= base0)
    fc = first_complete_day(prints)
    return {'prints': have, 'base_hours': int(base), 'missing_hours': int(base - have), 'first_print': _iso(stamped[0]),
            'first_complete_day': fc.isoformat() if fc else None,
            'drop': bool(base <= 0 or (base - have) / base > MAX_MISSING_SHARE)}


class Signal:
    """One name's trailing funding signal: per UTC day the sum and count of its prints, and its first complete day."""

    def __init__(self, prints: list[tuple[int, float]]):
        self.sums: dict[int, tuple[float, int]] = {}
        for t, r in prints:
            o = paid_day(t).toordinal()
            s, n = self.sums.get(o, (0.0, 0))
            self.sums[o] = (s + r, n + 1)
        fc = first_complete_day(prints)
        self.first = fc.toordinal() if fc else None

    def apr(self, d: date, lookback: int) -> float | None:
        """s for a decision on ``d``: the mean hourly print paying for days d-L..d-1, annualised x 24 x 365; none
        unless at least half of the L x 24 hours are present, as funding_carry's signal (rulings P3, P4)."""
        lo = d.toordinal() - lookback
        if self.first is None or lo < self.first:
            return None
        s = n = 0
        for o in range(lo, d.toordinal()):
            a, b = self.sums.get(o, (0.0, 0))
            s, n = s + a, n + b
        return s / n * 24 * 365 if n and n >= lookback * 24 / 2 else None


def funding_paid(rate: float) -> float:
    """What the short perp pays on one print per unit notional (negative: receives), stressed (P8)."""
    owed = -rate                     # longs pay a positive rate: the short receives it
    return owed * (STRESS['short_pay'] if owed > 0 else STRESS['short_receive'])


def perp_at(candles: dict[int, float], t: int) -> float | None:
    """The open of the latest 4h candle starting at or before ``t`` (P8)."""
    c = t // CANDLE_MS * CANDLE_MS
    for k in range(c, c - 7 * DAY_MS, -CANDLE_MS):
        if k in candles:
            return candles[k]
    return None


# ---------------------------------------------------------------- the rule

@dataclass
class Pair:
    us: float          # stock units (long)
    up: float          # perp units (short)
    s: float           # the last stock mark
    p: float           # the last perp mark
    entry_p: float     # the perp price at the pair's entry (the margin check)


def simulate(d: Data, lookback: int, entry_apr: float, days: list[date], names: tuple[str, ...] = NAMES,
             close_at_end: bool = True) -> dict:
    """One configuration over ``days`` (decision days, in order): one row per mark with its return on the capital at
    the previous mark and the parts, and the active set after the mark's decision. Every decision at mark m reads
    only prints stamped before its day and the two marks at m."""
    sig = {n: Signal(d.funding.get(n, [])) for n in names}
    fund = {n: sorted(d.funding.get(n, [])) for n in names}
    stamps = {n: [t for t, _ in fund[n]] for n in names}
    pos: dict[str, Pair] = {}
    equity, rows = 1.0, []
    counts = {'entries': 0, 'exits': 0, 'margin_closes': 0, 'split_flats': 0, 'resizes': 0,
              'missing_marks': dict.fromkeys(names, 0), 'carried_unpriced': 0, 'unpriced_margin_stock': 0,
              'closed_unpriced_at_end': 0}
    per_name = {n: {'funding': 0.0, 'basis': 0.0, 'cost': 0.0, 'held_marks': 0} for n in names}
    for i, day in enumerate(days):
        m1 = mark_of(day)
        m0 = previous_mark(day) if i == 0 else mark_of(days[i - 1])
        cap0, held = equity, len(pos)
        part = {'funding': 0.0, 'funding_raw': 0.0, 'basis': 0.0, 'cost': 0.0, 'penalty': 0.0}
        late = 0.0                                          # funding of the mark's own hour, received after it
        closed_by_margin = set()
        for n in list(pos):
            x = pos[n]
            per_name[n]['held_marks'] += 1
            trig = None
            for c in range((m0 // CANDLE_MS + 1) * CANDLE_MS, m1 + 1, CANDLE_MS):
                px = d.perp.get(n, {}).get(c)
                if px is not None and px / x.entry_p - 1 > MARGIN_MOVE:
                    trig = (c, px)
                    break
            end = trig[0] if trig else m1
            # the prints whose hour (a print is stamped a few ms after it) is in (m0, end]: marks are on the hour
            for t, r in fund[n][bisect_left(stamps[n], m0 + HOUR_MS):bisect_left(stamps[n], end + HOUR_MS)]:
                at = perp_at(d.perp.get(n, {}), t // HOUR_MS * HOUR_MS)
                if at is not None:
                    f = -funding_paid(r) * x.up * at
                    part['funding'] += f
                    late += f if t > m1 else 0.0
                    part['funding_raw'] += r * x.up * at
                    per_name[n]['funding'] += f / cap0
            if trig:
                s1 = d.stock[n].next_close(trig[0]) if n in d.stock else None
                if s1 is None:
                    s1 = x.s
                    counts['unpriced_margin_stock'] += 1
                b = x.us * (s1 - x.s) - x.up * (trig[1] - x.p)
                cost = x.us * s1 * STOCK_COST + x.up * trig[1] * PERP_COST
                pen = MARGIN_PENALTY * x.up * trig[1]
                part['basis'] += b
                part['cost'] += cost
                part['penalty'] += pen
                per_name[n]['basis'] += b / cap0
                per_name[n]['cost'] += (cost + pen) / cap0
                del pos[n]
                closed_by_margin.add(n)
                counts['margin_closes'] += 1
                continue
            s1 = d.stock[n].at_mark(m1) if n in d.stock else None
            p1 = d.perp.get(n, {}).get(m1)
            if s1 is None or p1 is None:
                continue                                    # P9: carried, caught up at the next priced mark
            b = x.us * (s1 - x.s) - x.up * (p1 - x.p)
            part['basis'] += b
            per_name[n]['basis'] += b / cap0
            x.s, x.p = s1, p1
        # the decision at m1
        last = close_at_end and i == len(days) - 1
        nxt = days[i + 1] if i + 1 < len(days) else None
        marks, want = {}, set()
        for n in names:
            s1 = d.stock[n].at_mark(m1) if n in d.stock else None
            p1 = d.perp.get(n, {}).get(m1)
            if s1 is None or p1 is None:
                counts['missing_marks'][n] += 1
                if n in pos and last:                       # A6: closed at its last prices, charged, counted
                    marks[n] = (pos[n].s, pos[n].p)
                    counts['closed_unpriced_at_end'] += 1
                elif n in pos:
                    counts['carried_unpriced'] += 1
                    want.add(n)                             # cannot trade: held as is
                continue
            marks[n] = (s1, p1)
            split_next = nxt is not None and any(day < x <= nxt for x in d.splits.get(n, ()))
            if split_next:
                counts['split_flats'] += n in pos
                continue
            s = sig[n].apr(day, lookback)
            if last or s is None:
                continue
            if n in pos and s >= EXIT_APR:
                want.add(n)
            elif n not in pos and n not in closed_by_margin and s >= entry_apr:
                want.add(n)
        changed = bool(closed_by_margin) or set(pos) != want
        for n in [n for n in pos if n not in want]:          # exits, at the mark's prices
            x, (s1, p1) = pos.pop(n), marks[n]
            cost = x.us * s1 * STOCK_COST + x.up * p1 * PERP_COST
            part['cost'] += cost
            per_name[n]['cost'] += cost / cap0
            counts['exits'] += 1
        if changed and want:
            equity_now = cap0 + part['funding'] - late + part['basis'] - part['cost'] - part['penalty']  # by m1
            notional = equity_now / max(len(want), MIN_DIVISOR) / K
            for n in sorted(want):
                if n not in marks:
                    continue                                # unpriced: not re-sized
                s1, p1 = marks[n]
                x = pos.get(n)
                if x is None:
                    x = pos[n] = Pair(0.0, 0.0, s1, p1, p1)
                    counts['entries'] += 1
                else:
                    counts['resizes'] += 1
                us, up = notional / s1, notional / p1
                cost = abs(us - x.us) * s1 * STOCK_COST + abs(up - x.up) * p1 * PERP_COST
                part['cost'] += cost
                per_name[n]['cost'] += cost / cap0
                x.us, x.up, x.s, x.p = us, up, s1, p1
        net = part['funding'] + part['basis'] - part['cost'] - part['penalty']
        equity = cap0 + net
        rows.append({'day': day, 'm0': m0, 'm1': m1, 'ret': net / cap0, 'held': held,
                     **{k: v / cap0 for k, v in part.items()}, 'active': tuple(sorted(pos)),
                     'units': {n: (x.us, x.up) for n, x in sorted(pos.items())}})
    return {'rows': rows, 'counts': counts, 'per_name': per_name}


# ---------------------------------------------------------------- statistics

def rf_series(rows: list[dict], tbill: pd.Series) -> pd.Series:
    """Each period's T-bill return: the ^IRX close on or before the previous mark's day x calendar days / 365 (P12)."""
    s = tbill.sort_index()
    out = []
    for r in rows:
        y = s.loc[:pd.Timestamp(_day(r['m0']))]
        out.append(float(y.iloc[-1]) * (r['m1'] - r['m0']) / DAY_MS / PPY if len(y) else math.nan)
    return pd.Series(out, index=pd.DatetimeIndex([pd.Timestamp(r['day']) for r in rows]), dtype=float)


def annual(r: pd.Series, days: float) -> dict:
    """P12: the return the T-bill bar reads, the lower of sum(r) / calendar days x 365 and the compounded return
    annualised by calendar days, with both beside it."""
    if not len(r) or days <= 0:
        return {'ann_return': None, 'ann_mean': None, 'ann_compounded': None}
    mean = float(r.sum()) / days * PPY
    growth = float((1 + r).prod())
    comp = growth ** (PPY / days) - 1 if growth > 0 else -1.0
    return {'ann_return': _num(min(mean, comp)), 'ann_mean': _num(mean), 'ann_compounded': _num(comp)}


def stats(sim: dict, tbill: pd.Series, window: tuple[str, str]) -> dict:
    """The bars' statistics of one simulated window: annual return over the window's mean T-bill, the HAC t and the
    per-period Sharpe of the excess series, max drawdown, active sessions, the funding share, the parts."""
    rows = sim['rows']
    r = pd.Series([x['ret'] for x in rows], index=pd.DatetimeIndex([pd.Timestamp(x['day']) for x in rows]),
                  dtype=float)
    rf = rf_series(rows, tbill)
    if rf.isna().any():
        raise SystemExit(f'{EXPERIMENT}: the T-bill series does not cover {window[0]}..{window[1]}; nothing scored')
    ex = r - rf
    days = (rows[-1]['m1'] - rows[0]['m0']) / DAY_MS if rows else 0
    cash, why = cash_hurdle.cash_rate(tbill, *window)
    if cash is None:
        raise SystemExit(f'{EXPERIMENT}: {why}; nothing scored')
    ann = annual(r, days)
    sd = float(ex.std()) if len(ex) > 1 else 0.0
    sums = {k: float(sum(x[k] for x in rows)) for k in ('funding', 'funding_raw', 'basis', 'cost', 'penalty')}
    net = float(r.sum())
    return {'sessions': len(rows), 'active_sessions': int(sum(x['held'] > 0 for x in rows)), 'calendar_days': days,
            **ann, 'cash_rate': cash,
            'excess_over_cash': _num(ann['ann_return'] - cash) if ann['ann_return'] is not None else None,
            't_stat': _num(metrics.newey_west_t(ex)), 'sr_per_period': _num(float(ex.mean()) / sd) if sd > 0 else None,
            'sharpe': _num(float(ex.mean()) / sd * math.sqrt(len(ex) / days * PPY)) if sd > 0 and days > 0 else None,
            'max_dd': _num(metrics.max_drawdown(r)) if len(r) else None,
            'funding_share': _num(sums['funding'] / net) if net > 0 else None, 'net_sum': net,
            **{f'{k}_sum': v for k, v in sums.items()},
            'counts': {k: v for k, v in sim['counts'].items()}}


def develop_reasons(s: dict, dsr: float | None) -> list[str]:
    """The develop bar (notes): every reason it fails; empty: it holds."""
    out = []
    if s['excess_over_cash'] is None or s['excess_over_cash'] < FIX['min_excess_over_cash']:
        out.append(f"annual return over the T-bill {s['excess_over_cash']} < {FIX['min_excess_over_cash']}")
    if s['t_stat'] is None or s['t_stat'] < FIX['develop_t']:
        out.append(f"HAC t {s['t_stat']} < {FIX['develop_t']}")
    if s['active_sessions'] < FIX['min_active_sessions_dev']:
        out.append(f"{s['active_sessions']} active sessions < {FIX['min_active_sessions_dev']}")
    min_dsr = registry.DEFAULT_PROMOTION['min_dsr']
    if dsr is None or dsr < min_dsr:
        out.append(f'DSR {dsr} < {min_dsr}')
    return out


def holdout_reasons(s: dict) -> list[str]:
    """The holdout bar (notes): every reason it fails; empty: it holds."""
    out = []
    if s['excess_over_cash'] is None or s['excess_over_cash'] < FIX['min_excess_over_cash']:
        out.append(f"annual return over the T-bill {s['excess_over_cash']} < {FIX['min_excess_over_cash']}")
    if s['t_stat'] is None or s['t_stat'] < FIX['holdout_t']:
        out.append(f"HAC t {s['t_stat']} < {FIX['holdout_t']}")
    if s['max_dd'] is None or not s['max_dd'] > FIX['holdout_max_dd']:
        out.append(f"max drawdown {s['max_dd']} is not better than {FIX['holdout_max_dd']}")
    if s['active_sessions'] < FIX['min_active_sessions_holdout']:
        out.append(f"{s['active_sessions']} active sessions < {FIX['min_active_sessions_holdout']}")
    if s['funding_share'] is None or not s['funding_share'] > MIN_FUNDING_SHARE:
        out.append(f"funding share {s['funding_share']} is not > {MIN_FUNDING_SHARE} (net before the T-bill "
                   f"{s['net_sum']})")
    return out


def family_srs(rows: list[dict] | None = None) -> list[float]:
    """P16: the per-period Sharpes the DSR deflates by: the carry family's distinct rows and this experiment's; a row
    with no ``sr_per_period`` uses its annualised ``sharpe`` over the root of 365 (the notes). A row with neither is
    refused: dropping it would deflate by fewer trials."""
    rows = registry.family_rows(EXPERIMENT, list(DEFLATION_FAMILY)) if rows is None else rows
    out = []
    for row in rows:
        sr = row.get('sr_per_period')
        if sr is None and isinstance(row.get('sharpe'), (int, float)):
            sr = row['sharpe'] / math.sqrt(365)
        if sr is None:
            raise SystemExit(f"{EXPERIMENT}: a family row of {row.get('experiment')} ({row.get('at')}) has no Sharpe")
        out.append(float(sr))
    return out


def excess_series(sim: dict, tbill: pd.Series) -> pd.Series:
    rows = sim['rows']
    r = pd.Series([x['ret'] for x in rows], index=pd.DatetimeIndex([pd.Timestamp(x['day']) for x in rows]))
    return r - rf_series(rows, tbill)


# ---------------------------------------------------------------- secondary reports (never a bar)

def weekday_funding(prints: list[tuple[int, float]], start: str, end: str) -> dict:
    """Mean hourly print, annualised, on Saturday-Sunday vs Monday-Friday UTC (the notes' secondary)."""
    lo, hi = _ms(start), _ms(end) + DAY_MS
    wk = [r for t, r in prints if lo <= t < hi and _day(t).weekday() >= 5]
    wd = [r for t, r in prints if lo <= t < hi and _day(t).weekday() < 5]
    apr = lambda x: _num(sum(x) / len(x) * 24 * 365) if x else None  # noqa: E731
    return {'weekend_apr': apr(wk), 'weekday_apr': apr(wd), 'weekend_prints': len(wk), 'weekday_prints': len(wd)}


def okx_compare(hl: list[tuple[int, float]], okx: dict[int, float]) -> dict:
    """HL against OKX funding, annualised by the span, over the hours both cover (secondary; the notes)."""
    if not hl or not okx:
        return {'overlap_days': 0}
    lo, hi = max(min(t for t, _ in hl), min(okx)), min(max(t for t, _ in hl), max(okx))
    if hi <= lo:
        return {'overlap_days': 0}
    years = (hi - lo) / DAY_MS / 365
    return {'overlap_days': round((hi - lo) / DAY_MS, 2),
            'hl_apr': _num(sum(r for t, r in hl if lo < t <= hi) / years),
            'okx_apr': _num(sum(r for t, r in okx.items() if lo < t <= hi) / years)}


def secondary(d: Data, sim: dict, window: tuple[str, str], names: tuple[str, ...]) -> dict:
    s = sim['rows']
    return {'unstressed_funding_sum': float(sum(x['funding_raw'] for x in s)),
            'basis_sum': float(sum(x['basis'] for x in s)),
            'per_name': sim['per_name'],
            'weekend_vs_weekday': {n: weekday_funding(d.funding.get(n, []), *window) for n in names},
            'okx': {n: okx_compare(d.funding.get(n, []), {int(t): r for t, r in d.okx.get(n, {}).items()})
                    for n in names}}


# ---------------------------------------------------------------- frozen code (P2)

def _git(*args: str) -> str | None:
    try:
        return subprocess.run(['git', *args], cwd=REPO, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def _git_show(spec: str) -> str | None:
    return _git('show', spec)


def _git_time(commit: str) -> int | None:
    out = (_git('show', '-s', '--format=%ct', commit) or '').strip()
    return int(out) * 1000 if out.isdigit() else None


def defs(text: str | None, names: tuple[str, ...]) -> dict[str, str | None]:
    """The source of each top-level function ``names`` in ``text`` (None: missing or unparsable)."""
    try:
        tree = ast.parse(text or '')
    except SyntaxError:
        return dict.fromkeys(names)
    got = {n.name: ast.get_source_segment(text, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    return {k: got.get(k) for k in names}


def _toml_but_pin(text: str | None) -> dict | None:
    """A2: the parsed toml without ``fixed.study_commit`` (comments are not parsed); None when it does not parse."""
    try:
        raw = tomllib.loads(text or '')
    except tomllib.TOMLDecodeError:
        return None
    (raw.get('fixed') or {}).pop('study_commit', None)
    return raw


def frozen_check(cutoff_ms: int, study_commit: str | None = None, recorder_commit: str | None = None,
                 show: Callable[[str], str | None] = _git_show, when: Callable[[str], int | None] = _git_time) -> list[str]:
    """After ``perp_liquidation_reversion.frozen_check``: a pin that is not a full commit or is not dated before
    ``cutoff_ms``; this module differing from its copy at ``study_commit``; the toml, all of it but
    ``fixed.study_commit``, differing from its copy there (A2: a later edit to the grid, windows or universe fails); a READER function differing from its source at ``recorder_commit``.
    Empty: frozen."""
    sc = FIX.get('study_commit') if study_commit is None else study_commit
    rc = FIX.get('recorder_commit') if recorder_commit is None else recorder_commit
    out = [f'{n} is not a commit: {c!r}' for n, c in (('study_commit', sc), ('recorder_commit', rc))
           if not re.fullmatch(r'[0-9a-f]{40}', str(c))]
    if out:
        return out
    for name, c in (('study_commit', sc), ('recorder_commit', rc)):
        at = when(c)
        if at is None or at >= cutoff_ms:
            out.append(f'{name} {c[:12]} is not dated before {_iso(cutoff_ms)} ({_iso(at)})')
    if show(f'{sc}:{MODULE_PATH}') != (REPO / MODULE_PATH).read_text(encoding='utf-8'):
        out.append(f'{MODULE_PATH} differs from study_commit {sc[:12]}')
    if _toml_but_pin(show(f'{sc}:{TOML_PATH}')) != _toml_but_pin((REPO / TOML_PATH).read_text(encoding='utf-8')):
        out.append(f'{TOML_PATH} (all of it but fixed.study_commit) differs from study_commit {sc[:12]}')
    for path, names in READER.items():
        now = defs((REPO / path).read_text(encoding='utf-8'), names)
        pinned = defs(show(f'{rc}:{path}'), names)
        out += [f'{path} {n} differs from recorder_commit {rc[:12]}' for n in names if now[n] is None
                or now[n] != pinned[n]]
    return out


# ---------------------------------------------------------------- data files (never read in tests)

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def manifest(files: list[Path]) -> dict:
    """The sha256 of every data file a run read, relative to the cache, and one hash over them."""
    got = {str(Path(p).relative_to(CACHE)) if Path(p).is_relative_to(CACHE) else str(p): _sha256(Path(p))
           for p in sorted(set(files), key=str)}
    return {'files': got, 'sha256': hashlib.sha256(json.dumps(got, sort_keys=True).encode()).hexdigest()}


class Sources:
    """The public reads, each cached once under ``data/cache/equity_perp_funding_carry/<window>/`` and never refreshed:
    Hyperliquid funding (``xvenue_data``, P1) and 4h candles, Alpaca SIP split-adjusted 1-minute bars and raw vs split
    daily closes (``tokenized_stock_gap._alpaca``), the T-bill series. A span still open (ending after now) is refused."""

    def __init__(self, tag: str, start: str, end: str, now_ms: int):
        self.lo = _ms(date.fromisoformat(start) - timedelta(days=LEAD_DAYS))
        self.hi = _ms(end) + DAY_MS      # P13 closes every pair at the last mark: nothing after the window is read
        if self.hi > now_ms:
            raise SystemExit(f'{EXPERIMENT}: {tag} data runs to {_iso(self.hi)}, after now: not read until it is over')
        self.dir = CACHE / f'{tag}-{_day(self.lo)}-{_day(self.hi)}'
        self.files: list[Path] = []

    def _cached(self, name: str, build: Callable[[], object]):
        path = self.dir / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(build()), encoding='utf-8')
        self.files.append(path)
        return json.loads(path.read_text(encoding='utf-8'))

    def complete(self, what: str, last: int | None, within: int) -> None:
        """A3: refuse, before anything is cached, a fetch whose last stamp is more than ``within`` before ``hi``
        (``xvenue_data`` stops paging on an empty batch, so a failed page would look like the end of the data)."""
        if last is None or last < self.hi - within:
            raise SystemExit(f'{EXPERIMENT}: {what} ends at {_iso(last)}, more than {within // HOUR_MS} h before '
                             f'{_iso(self.hi)}: a truncated fetch is not cached; re-run later')

    def funding(self, n: str, fetch: Callable[[str, int, int], list] | None = None) -> list[tuple[int, float]]:
        if fetch is None:
            from lab.research.studies import xvenue_data as xd
            fetch = xd.FUNDING['hyperliquid']

        def build():
            rows = sorted(set(fetch(perp_name(n), self.lo, self.hi)))
            self.complete(f'{perp_name(n)} funding', rows[-1][0] if rows else None, 2 * HOUR_MS)
            return rows
        return [(int(t), float(r)) for t, r in self._cached(f'hl-funding-{n}.json', build)]

    def perp(self, n: str, get: Callable[[str, dict], list] | None = None) -> dict[int, float]:
        if get is None:
            from lab.research.studies import xvenue_data as xd
            get = xd.get

        def build():
            rows = get(HL_INFO, {'type': 'candleSnapshot', 'req': {'coin': perp_name(n), 'interval': '4h',
                                                                  'startTime': self.lo, 'endTime': self.hi}}) or []
            if len(rows) >= 5000:
                raise SystemExit(f'{EXPERIMENT}: {perp_name(n)} 4h candles truncated at 5000')
            out = sorted([int(r['t']), float(r['o'])] for r in rows if int(r['t']) < self.hi)
            self.complete(f'{perp_name(n)} 4h candles', out[-1][0] if out else None, CANDLE_MS)  # last: hi - 4h
            return out
        return {int(t): float(o) for t, o in self._cached(f'hl-4h-{n}.json', build)}

    def stock(self, n: str) -> Minutes:
        from lab.research.studies import tokenized_stock_gap as tg

        def build():
            rows = tg._alpaca(n, '1Min', _z(self.lo), _z(self.hi), 'split')
            return [[int(pd.Timestamp(r['t']).timestamp() * 1000), float(r['c'])] for r in rows]
        return Minutes.of({int(t): float(c) for t, c in self._cached(f'sip-split-1Min-{n}.json', build)})

    def splits(self, n: str) -> set[date]:
        """The sessions whose raw / split-adjusted daily close ratio changes: a split's ex-date (P10)."""
        from lab.research.studies import tokenized_stock_gap as tg
        closes = {}
        for adj in ('raw', 'split'):
            rows = self._cached(f'sip-{adj}-1Day-{n}.json', lambda adj=adj: [
                [r['t'][:10], float(r['c'])] for r in tg._alpaca(n, '1Day', _z(self.lo), _z(self.hi), adj)])
            closes[adj] = dict(rows)
        ratio = [(d, closes['raw'][d] / closes['split'][d]) for d in sorted(closes['raw']) if d in closes['split']]
        return {date.fromisoformat(d) for (_, a), (d, b) in zip(ratio, ratio[1:]) if abs(b / a - 1) > 1e-6}

    def load(self, names: tuple[str, ...], okx_path: Path | None = None) -> Data:
        out = Data({n: self.funding(n) for n in names}, {n: self.perp(n) for n in names},
                   {n: self.stock(n) for n in names}, {n: self.splits(n) for n in names}, cash_hurdle.tbill())
        okx_path = okx_path or okx_archive_path()
        if okx_path.exists():                                # A5: the archive the run reads is in its manifest
            out.okx = read_okx(okx_path)
            self.files.append(okx_path)
        out.files = list(self.files)
        return out


def okx_archive_path() -> Path:
    return CACHE / OKX_ARCHIVE


def read_okx(path: Path | None = None) -> dict[str, dict[str, float]]:
    path = path or okx_archive_path()
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def okx_inst(ticker: str) -> str:
    """Ruling P17: an OKX X-perp's instId is ``<TICKER>-USDT-SWAP`` (as ``xvenue_data.symbol``)."""
    return f'{ticker}-USDT-SWAP'


def okx_swaps() -> set[str]:
    """Every instId of OKX's public SWAP instrument list."""
    from lab.research.studies import xvenue_data as xd
    return {x.get('instId') for x in xd.get(OKX_INSTRUMENTS).get('data') or []}


def pull_okx(now_ms: int, fetch: Callable[[str, int, int], list] | None = None, path: Path | None = None,
             swaps: Callable[[], set[str]] = okx_swaps) -> dict:
    """The notes' pull (ruling P17): OKX's public funding history of each name's X-perp merged into
    ``okx-funding.json``, from the dev start for a name the archive does not hold yet, else about three months back.
    Refused, before any funding is read, when SPY's or QQQ's instId is not in OKX's instrument list (a wrong id would
    archive nothing, silently). Reports counts only: whether the name is listed, prints archived and new, the first
    and last stamp, and a span lost when this pull's first print comes more than a day after the archive's last."""
    listed = swaps()
    unknown = [okx_inst(n) for n in ('SPY', 'QQQ') if okx_inst(n) not in listed]
    if unknown:
        raise SystemExit(f"{EXPERIMENT}: OKX lists no {', '.join(unknown)}: the X-perp instIds are wrong; nothing pulled")
    if fetch is None:
        from lab.research.studies import xvenue_data as xd
        fetch = xd.FUNDING['okx']
    path = path or okx_archive_path()
    arch = read_okx(path)
    out = {}
    for n in NAMES:
        old = {int(t): r for t, r in (arch.get(n) or {}).items()}
        try:
            lo = now_ms - OKX_HISTORY_DAYS * DAY_MS if old else _ms(DEV[0])
            got = {int(t): float(r) for t, r in fetch(n, lo, now_ms)}
        except Exception as e:  # noqa: BLE001 - one name's error is reported, never stops the others
            out[n] = {'error': f'{type(e).__name__}: {e}'[:160], 'archived': len(old)}
            continue
        new = [t for t in got if t not in old]
        lost = bool(old and got and min(got) - max(old) > DAY_MS)
        old.update(got)
        arch[n] = {str(t): old[t] for t in sorted(old)}
        out[n] = {'listed': okx_inst(n) in listed, 'archived': len(old), 'new': len(new), 'first': _iso(min(old)) if old else None,
                  'last': _iso(max(old)) if old else None, 'span_lost_before_this_pull': lost}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(arch, sort_keys=True) + '\n', encoding='utf-8')
    return out


# ---------------------------------------------------------------- develop, look and status

def guard_develop(state: dict, frozen: list[str]) -> None:
    """develop's refusals, before anything is read: an open point; a develop already run (A1: a second pass that
    cleared the bar would replace a saved ``no edge``, and under #3608 a saved verdict closes the row); a holdout
    already looked at; unfrozen code."""
    if OPEN_POINTS:
        raise SystemExit(f'{EXPERIMENT}: refused: {len(OPEN_POINTS)} pre-registration points are open: '
                         + '; '.join(OPEN_POINTS))
    if state.get('dev'):
        raise SystemExit(f"{EXPERIMENT}: refused: develop already ran on {state['dev'].get('at')}; it runs once")
    if state.get('holdout'):
        raise SystemExit(f'{EXPERIMENT}: the holdout was looked at; a new develop would re-select after it')
    if frozen:
        raise SystemExit(f"{EXPERIMENT}: refused, the code is not the frozen one: {'; '.join(frozen)}")


def develop(state: dict, loader: Callable[[], Data], *, now_ms: int, trials: Path | None = None,
            family: Callable[[], list[float]] = family_srs, frozen: list[str] | None = None) -> dict:
    """The dev window: coverage first (a name with more than 5% of its hours missing is dropped, before any trial),
    the four configurations appended to trials.jsonl, the highest HAC t selected, its DSR over the carry family, the
    develop bar. A miss saves the verdict ``no edge`` with no holdout, so the look is refused."""
    frozen = frozen_check(now_ms) if frozen is None else frozen
    guard_develop(state, frozen)
    at = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    d = loader()
    cov = {n: coverage(d.funding.get(n, []), *DEV) for n in NAMES}
    names = tuple(n for n in NAMES if not cov[n]['drop'])
    days = decision_days(*DEV)
    configs, sims = {}, {}
    for lb, e in GRID:
        sims[(lb, e)] = simulate(d, lb, e, days, names)
        configs[f'L{lb}_in{e}'] = {'lookback_days': lb, 'entry_apr': e, **stats(sims[(lb, e)], d.tbill, DEV)}
    man = manifest(d.files)
    rows = [{'experiment': EXPERIMENT, 'at': at, 'kind': 'alpha_study', 'config': {'lookback_days': lb, 'entry_apr': e},
             'start': DEV[0], 'end': DEV[1], 'sr_basis': 'over_tbills',
             **{k: configs[f'L{lb}_in{e}'][k] for k in ('sr_per_period', 'sharpe', 't_stat', 'ann_return',
                                                         'excess_over_cash', 'max_dd', 'active_sessions')}}
            for lb, e in GRID]
    registry.append_trials(rows, registry.input_fingerprint({'manifest': man['sha256'], 'names': list(names)}),
                           provenance, path=trials or TRIALS, default=float)
    key = max(configs, key=lambda k: (configs[k]['t_stat'] if configs[k]['t_stat'] is not None else -math.inf))
    sel = configs[key]
    srs = family()
    ex = excess_series(sims[(sel['lookback_days'], sel['entry_apr'])], d.tbill)
    dsr = _num(metrics.dsr(ex, srs, n_trials=len(srs))) if len(srs) else None
    reasons = develop_reasons(sel, dsr)
    dev = {'at': at, 'window': list(DEV), 'coverage': cov, 'names': list(names),
           'dropped': [n for n in NAMES if n not in names], 'configs': configs, 'selected': key, 'dsr': dsr,
           'dsr_trials': len(srs), 'reasons': reasons, 'cleared': not reasons, 'manifest': man,
           'secondary': secondary(d, sims[(sel['lookback_days'], sel['entry_apr'])], DEV, names),
           'disclosures': list(DISCLOSURES)}
    why = (f"develop {DEV[0]}..{DEV[1]}: selected {key} (highest HAC t of {len(GRID)}); "
           + ('develop bar met; the look waits for its research review and look_after' if not reasons else
              'develop bar missed: ' + '; '.join(reasons) + '; the holdout is not looked at'))
    out = {**state, 'experiment': EXPERIMENT, 'study': STUDY, 'dev': dev, 'holdout': None,
           'rules': {'selected': {'lookback_days': sel['lookback_days'], 'entry_apr': sel['entry_apr']}},
           'summary': {'verdict_reason': why}}
    if reasons:
        out['verdict'] = 'no edge'
    else:
        out.pop('verdict', None)
    return out


def guard_look(state: dict, today: date, force: bool, frozen: list[str]) -> bool:
    """The look's refusals, before any data is read. Never lifted: an open point, no develop pass, a saved verdict
    with no holdout (#3608's rule), a develop bar missed (#3621's rule). Lifted by ``--force`` (the look then fails):
    a second look, a look before ``look_after``, unfrozen code. Returns whether the look is early."""
    if OPEN_POINTS:
        raise SystemExit(f'{EXPERIMENT}: refused: {len(OPEN_POINTS)} pre-registration points are open: '
                         + '; '.join(OPEN_POINTS))
    dev = state.get('dev') or {}
    if not dev.get('selected'):
        raise SystemExit(f'{EXPERIMENT}: refused: run --develop first')
    if not state.get('holdout') and state.get('verdict') is not None:
        raise SystemExit(f"{EXPERIMENT}: refused: the results hold verdict {state['verdict']!r} with no holdout; a "
                         'closed row is reopened only by a new pre-registered experiment')
    if not dev.get('cleared'):
        raise SystemExit(f"{EXPERIMENT}: refused: the selected configuration missed its develop bar "
                         f"({'; '.join(dev.get('reasons') or [])}); by the pre-registered rule the holdout is not "
                         'looked at')
    if state.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the look was already taken on {state['holdout'].get('at')}; re-running needs "
                         '--force, is recorded as contaminated and cannot change the verdict')
    early = today < LOOK_AFTER
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the one look is on or after {LOOK_AFTER}; an earlier look needs --force and '
                         'fails')
    if frozen and not force:
        raise SystemExit(f"{EXPERIMENT}: refused, the code is not the frozen one: {'; '.join(frozen)}")
    return early


def look(state: dict, loader: Callable[[], Data], *, today: date, force: bool = False,
         frozen: list[str] | None = None) -> dict:
    """The one forward look of the selected configuration, on the names the develop pass kept. A forced look is
    recorded as early, repeated or unfrozen and fails; a forced second look keeps the first look's verdict."""
    prior = state or {}
    dev = prior.get('dev') or {}
    if frozen is None:
        dev_at = dev.get('at')
        cutoff = int(datetime.fromisoformat(dev_at).timestamp() * 1000) if dev_at else 0
        frozen = frozen_check(cutoff)
    early = guard_look(prior, today, force, frozen)
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    sel = dev['configs'][dev['selected']]
    names = tuple(dev.get('names') or NAMES)
    d = loader()
    sim = simulate(d, sel['lookback_days'], sel['entry_apr'], decision_days(*HOLDOUT), names)
    s = stats(sim, d.tbill, HOLDOUT)
    reasons = holdout_reasons(s)
    v = 'no edge' if reasons else 'edge'
    why = ('FAIL: ' + '; '.join(reasons)) if reasons else 'PASS: every holdout bar holds'
    repeated = bool(prior.get('holdout'))
    flags = (('early look', early), ('repeated look', repeated), ('code not frozen', bool(frozen)))
    if any(on for _, on in flags):
        why += ' (' + ', '.join(x for x, on in flags if on) + ': fails by rule)'
    verdict = prior.get('verdict') if repeated else ('no edge' if (early or frozen) else v)
    line = (f"holdout {HOLDOUT[0]}..{HOLDOUT[1]}, {dev['selected']}: {s['ann_return']} a year vs T-bill "
            f"{s['cash_rate']}, HAC t {s['t_stat']}, max DD {s['max_dd']}, {s['active_sessions']} active sessions, "
            f"funding share {s['funding_share']}")
    hold = {'at': at, 'early_look': early, 'frozen_problems': frozen, 'reasons': reasons, 'manifest': manifest(d.files),
            'selected': {**s, 'cagr': s['ann_return'], 'start': HOLDOUT[0], 'end': HOLDOUT[1], 'summary_line': line},
            'secondary': secondary(d, sim, HOLDOUT, names), 'disclosures': list(DISCLOSURES)}
    return {**prior, 'experiment': EXPERIMENT, 'study': STUDY, 'run_at': at, 'verdict': verdict, 'holdout': hold,
            'previous_holdouts': [*(prior.get('previous_holdouts') or []), *([prior['holdout']] if repeated else [])],
            'contaminated': repeated or bool(frozen), 'summary': {'verdict_reason': why}}


def status(now_ms: int, funding: Callable[[str, int, int], list[tuple[int, float]]]) -> dict:
    """Data coverage only, never a rate, price, return or P&L: per name the hourly prints and the hours missing over
    the dev base (the notes' pre-trial report, with the >5% drop), and in the forward window so far; the OKX
    archive's counts; the open points."""
    lo = _ms(date.fromisoformat(DEV[0]) - timedelta(days=LEAD_DAYS))
    dev_hi, hold_hi = _ms(DEV[1]) + DAY_MS, min(_ms(HOLDOUT[1]) + DAY_MS, now_ms // HOUR_MS * HOUR_MS)
    out: dict = {'as_of': _iso(now_ms), 'open_points': len(OPEN_POINTS), 'names': {}}
    arch = read_okx()
    for n in NAMES:
        prints = funding(n, lo, max(dev_hi, hold_hi))
        dev = coverage([p for p in prints if p[0] < dev_hi], *DEV)
        row = {'dev': dev, 'okx_archived': len(arch.get(n) or {})}
        if hold_hi > _ms(HOLDOUT[0]):
            fwd = [p for p in prints if _ms(HOLDOUT[0]) <= p[0] < hold_hi]
            hours = (hold_hi - _ms(HOLDOUT[0])) // HOUR_MS
            row['forward'] = {'through': _iso(hold_hi), 'hours': int(hours),
                              'missing_hours': int(hours - len({t // HOUR_MS for t, _ in fwd}))}
        out['names'][n] = row
    out['dropped_at_develop'] = [n for n, r in out['names'].items() if r['dev']['drop']]
    return out


def write_markdown(res: dict, path: Path) -> None:
    lines = ['# Equity-perp funding carry (QUEUE row 86)', '',
             f"**{(res.get('summary') or {}).get('verdict_reason', 'Not developed yet.')}**", '',
             'Long the stock on Alpaca, short its trade.xyz perp, equal notional, while the trailing funding is rich; '
             'stressed costs (10 bp stock, 14 bp perp a side) and funding received at half. Bar: the T-bill + 2%/yr '
             'on 1.5x-notional capital.', '']
    for key, title in (('status', 'Data coverage (counts only)'), ('dev', 'Development'), ('holdout', 'The look')):
        if res.get(key):
            lines += [f'## {title}', '', '```', json.dumps(res[key], indent=1, default=str), '```', '']
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}', description=__doc__.split('\n')[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--status', action='store_true')
    g.add_argument('--develop', action='store_true')
    g.add_argument('--look', action='store_true')
    g.add_argument('--pull-okx', action='store_true', help='archive OKX X-perp funding (run at least monthly)')
    ap.add_argument('--force', action='store_true', help='the look only: recorded as contaminated, and fails')
    args = ap.parse_args(argv)
    if args.look:  # the one look needs its research-review first (#2184), before anything is read
        registry.holdout_review(EXPERIMENT)
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    if args.pull_okx:  # writes only the archive under data/cache, never a results file
        print(json.dumps(pull_okx(now)))
        return
    path = RESULTS / f'{STUDY}.json'
    res = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'experiment': EXPERIMENT, 'study': STUDY}
    if args.status:
        from lab.research.studies import xvenue_data as xd
        res['status'] = status(now, lambda n, lo, hi: sorted(set(xd.FUNDING['hyperliquid'](perp_name(n), lo, hi))))
    elif args.develop:
        res = develop(res, lambda: Sources('dev', *DEV, now).load(NAMES), now_ms=now)
    else:
        names = tuple((res.get('dev') or {}).get('names') or NAMES)
        res = look(res, lambda: Sources('holdout', *HOLDOUT, now).load(names),
                   today=datetime.now(timezone.utc).date(), force=args.force)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(json.dumps(res.get('summary') or res.get('status'), default=str)[:2000])


if __name__ == '__main__':
    main()
