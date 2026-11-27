"""Perp liquidation-burst reversion, forward (QUEUE row 95, #3255).

    python -m lab.research.studies.perp_liquidation_reversion --status   # data completeness only: no price, return or P&L
    python -m lab.research.studies.perp_liquidation_reversion --look     # the one look, on or after fixed.look_after

Experiment ``lab/experiments/perp-liquidation-reversion.toml``: its notes fix the rule, the costs, the window and the
bar, and every rule constant here is read from its ``[fixed]`` and ``[grid]`` tables or quotes its notes. Shadow only:
no account, key or order of any kind. Data: the desk's recording of Bybit's public ``allLiquidation`` feed and its
heartbeat (``lab/marketdata/liquidations.py``, read through its own readers), with OKX ``liquidation-orders`` as a
cross-check only; Bybit's public 1-minute linear klines and funding history, fetched at the look.

Clock and look-ahead: times are UTC epoch ms. A 5-minute bucket ending at T holds the items whose Bybit time ``T`` (the
push time) is in [T - 5 m, T) and were received by T + 1 minute (ruling 12). A burst at T reads only that bucket and
the trailing buckets ending at T - 5 m and before; the trade enters at the open of the 1-minute kline starting
T + 1 minute, so every input of a signal was received by its entry. A no-burst control keeps the signal's side and takes a bucket at least an hour after the
signal, never before it (``lab/experiments/AGENTS.md``, matched controls).

One-look discipline: ``status`` reports counts and coverage only, never a burst, price, return or P&L. ``look``
refuses while ``OPEN_POINTS`` is not empty (``--force`` never lifts it), and without ``--force`` before
``fixed.look_after``, a second time, on code that is not the frozen one (``frozen_check``) and on a copy of the
recording that differs from its manifest (``write_manifest``, ``manifest_problems``); a forced look fails.
The research review of #3640 (2026-11-25) ruled the points the pre-registration left open; its rulings are the
toml's dated note and are cited below by number.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import re
import subprocess
import tomllib
import urllib.parse
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

import numpy as np
import pandas as pd

from lab.marketdata import liquidations as liq
from lab.paths import REPO
from lab.research import backtest, metrics, registry

EXPERIMENT = 'perp-liquidation-reversion'
STUDY = 'perp_liquidation_reversion'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS

MIN_MS, HOUR_MS, DAY_MS = 60_000, 3_600_000, 86_400_000
COINS = tuple(EXP.universe)
SIDES = ('long', 'short')            # the side of the position liquidated (Bybit ``S``: Buy, Sell), also the side taken
BUCKET_MS = FIX['bucket_minutes'] * MIN_MS
TRAIL = FIX['quantile_window_days'] * DAY_MS // BUCKET_MS  # trailing buckets: 2,016
MIN_TRAIL_SHARE = 0.80               # notes: "at least 80% of them recorded, else no signal"
MIN_BURST_USD = FIX['min_burst_usd']
LATENCY_MS = FIX['entry_latency_minutes'] * MIN_MS
DIAG_LATENCY_MS = 5 * MIN_MS         # notes, secondary: "entry at T + 5 minutes"
CONTROL_GAP_MS = 3_600_000           # notes, secondary: "the first bucket at least an hour away"
SHARE = 1 / len(COINS)               # fixed.position_share: 1/11 of the sleeve per coin, 1x
COST = FIX['stress_cost_bps'] / 1e4  # every bar: 15 bp a side
BASE_COST = FIX['cost_bps'] / 1e4    # reported beside it
STRESS = backtest.FUNDING_STRESS     # fixed.funding_stress: paying x1.5, receiving x0.5
GRID = tuple((q, h) for q in EXP.grid['q'] for h in EXP.grid['hold_hours'])
PRIMARY = (FIX['primary']['q'], FIX['primary']['hold_hours'])
DEFLATION_FAMILY = tuple(FIX['deflation_family'])
DEFLATION_TRIALS = 24                # notes: these 4 plus 4 + 8 + 8
PPY = 365                            # notes: UTC days, 365 a year
FETCH_PAD_MS = DAY_MS                # klines, funding and recording past the window: 4-hour holds and the controls
KLINE_FALLBACK_MS = 5 * MIN_MS      # ruling 6: a missing kline takes the first open within 5 minutes after it
MODULE_PATH = 'lab/research/studies/perp_liquidation_reversion.py'
RECORDER_PATH = 'lab/marketdata/liquidations.py'
TOML_PATH = f'lab/experiments/{EXPERIMENT}.toml'
MANIFEST = 'MANIFEST.json'           # under the copied root: sha256 of every file the look reads (ruling A7)
BYBIT_KLINE = 'https://api.bybit.com/v5/market/kline'
OKX_INSTRUMENTS = 'https://www.okx.com/api/v5/public/instruments?instType=SWAP'


def _day_ms(d: str) -> int:
    x = date.fromisoformat(d)
    return int(datetime(x.year, x.month, x.day, tzinfo=timezone.utc).timestamp() * 1000)


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


WINDOW = (_day_ms(EXP.holdout[0]), _day_ms(EXP.holdout[1]) + DAY_MS)  # signal bucket ends T in (start, end]
LOOK_AFTER = date.fromisoformat(FIX['look_after'])

# The research review of #3640 (2026-11-25) ruled every point the pre-registration left open; the rulings (1-12) are
# the toml's dated note of that day and are implemented here. One point stays open until a follow-up PR fills
# fixed.study_commit with the commit that merged this module (a toml-only change): until then the look is refused.
OPEN_POINTS = () if re.fullmatch(r'[0-9a-f]{40}', str(FIX.get('study_commit'))) else (
    'study_commit not pinned: a follow-up PR fills fixed.study_commit with the commit that merged this module',)


# ---------------------------------------------------------------- the recording

def _open(path: Path):
    return gzip.open(path, 'rt', encoding='utf-8') if path.suffix == '.gz' else path.open(encoding='utf-8')


def day_lines(folder: Path, days, counts: dict | None = None) -> Iterator[dict]:
    """Every JSON object line of ``days``' files (``<day>.ndjson.gz`` and ``<day>.ndjson``) in ``folder``; any other
    line is skipped and counted in ``counts['bad_lines']``."""
    for day in days:
        for path in (folder / f'{day}.ndjson.gz', folder / f'{day}.ndjson'):
            if not path.exists():
                continue
            with _open(path) as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        rec = None
                    if isinstance(rec, dict):
                        yield rec
                    elif counts is not None:
                        counts['bad_lines'] = counts.get('bad_lines', 0) + 1


def bybit_items(rec: dict) -> Iterator[tuple[str, str, int, float, tuple]]:
    """``(coin, liquidated side, T ms, notional v x p, the item's raw fields)`` of each item of one recorded Bybit
    push; an item of another symbol, or with a missing or unreadable field, is skipped."""
    m = rec.get('m') if isinstance(rec.get('m'), dict) else {}
    for d in m.get('data') or []:
        try:
            s = d['s']
            coin = s[:-4] if s.endswith('USDT') else None
            if coin not in COINS:
                continue
            yield (coin, liq.liquidated_side(d['S']), int(d['T']), float(d['v']) * float(d['p']),
                   (s, d['S'], d['T'], d['v'], d['p']))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue


def okx_items(rec: dict, ct_val: dict[str, float]) -> Iterator[tuple[str, int, float]]:
    """``(coin, ts ms, notional sz x ctVal x bkPx)`` of each detail of one recorded OKX push (the cross-check)."""
    m = rec.get('m') if isinstance(rec.get('m'), dict) else {}
    for d in m.get('data') or []:
        if not isinstance(d, dict):
            continue
        coin = str(d.get('instId', '')).removesuffix('-USDT-SWAP')
        if coin not in ct_val:
            continue
        for x in d.get('details') or []:
            try:
                yield coin, int(x['ts']), float(x['sz']) * ct_val[coin] * float(x['bkPx'])
            except (KeyError, TypeError, ValueError):
                continue


def utc_days(lo: int, hi: int) -> list[str]:
    """The UTC days from the day of ``lo`` to the day of ``hi``, both included."""
    first, last = date.fromisoformat(_day(lo)), date.fromisoformat(_day(hi))
    return [date.fromordinal(o).isoformat() for o in range(first.toordinal(), last.toordinal() + 1)]


def data_days(lo: int, hi: int) -> list[str]:
    """The data files a recording of buckets ending in (lo, hi] reads: an item counts only when received by its
    bucket's end + 1 minute, so the receipt days run from the day before ``lo`` to the day of ``hi`` + 1 minute."""
    return utc_days(lo - DAY_MS, hi + LATENCY_MS)


def beat_days(lo: int, hi: int) -> list[str]:
    """The heartbeat files it reads: a session that came up the day before ``lo``, to the day of ``hi``."""
    return utc_days(lo - DAY_MS, hi)


def bucket_end(t: int) -> int:
    """The end of the bucket [end - 5 m, end) holding time ``t``: an item at exactly a bucket end is in the next one."""
    return (t // BUCKET_MS + 1) * BUCKET_MS


def recorded_flags(spans: list[tuple[int, int]], lo: int, hi: int) -> np.ndarray:
    """``flag[i]`` for the buckets ending in (lo, hi]: one heartbeat span (s, e) covers the bucket whole,
    s <= end - 5 m and end <= e (ruling 2)."""
    n = (hi - lo) // BUCKET_MS
    flag = np.zeros(max(n, 0), dtype=bool)
    for s, e in spans:
        first = max(-(-(s - lo) // BUCKET_MS), 0)       # the first i with end(i) - 5 m >= s
        last = min((e - lo) // BUCKET_MS - 1, n - 1)    # the last i with end(i) <= e
        if last >= first:
            flag[first:last + 1] = True
    return flag


class Recording:
    """The Bybit recording as 5-minute buckets ending in (``lo``, ``hi``] (multiples of 5 minutes): bucket ``i`` ends
    at ``end(i)``; ``flag[i]`` says one heartbeat span covers it whole; ``notional[(coin, side)][i]`` is its
    liquidated notional as known at its decision minute: only items received (``rx``) by its end + 1 minute count
    (ruling 12; the others are counted in ``late_excluded``). Items are placed by their own ``T`` and read from the
    files of ``data_days`` (a file holds a day of receipt). Exact duplicates across pushes all count and are reported
    in ``duplicates`` (ruling 5)."""

    def __init__(self, root: Path, lo: int, hi: int):
        self.root, self.lo, self.hi = Path(root), lo, hi
        self.n = max((hi - lo) // BUCKET_MS, 0)
        self.counts = {'pushes': 0, 'items': 0, 'late_excluded': 0, 'duplicates': 0, 'bad_lines': 0}
        self.notional = {(c, s): np.zeros(self.n) for c in COINS for s in SIDES}
        seen = set()
        for rec in day_lines(self.root / 'bybit', data_days(lo, hi), self.counts):
            self.counts['pushes'] += 1
            rx = rec.get('rx')
            for coin, side, t, usd, raw in bybit_items(rec):
                end = bucket_end(t)
                i = self.index(end)
                if i is None:
                    continue
                if raw in seen:
                    self.counts['duplicates'] += 1
                seen.add(raw)
                if not isinstance(rx, int) or rx > end + LATENCY_MS:
                    self.counts['late_excluded'] += 1  # not known at the bucket's decision minute
                    continue
                self.notional[(coin, side)][i] += usd
                self.counts['items'] += 1
        self.spans = liq.intervals(liq.read_beats(self.root / 'bybit' / 'beats', beat_days(lo, hi)))
        self.flag = recorded_flags(self.spans, lo, hi)
        self.cum = np.concatenate([[0], np.cumsum(self.flag)])

    def end(self, i: int) -> int:
        return self.lo + (i + 1) * BUCKET_MS

    def index(self, end: int) -> int | None:
        if (end - self.lo) % BUCKET_MS:
            return None
        i = (end - self.lo) // BUCKET_MS - 1
        return i if 0 <= i < self.n else None


# ---------------------------------------------------------------- the signal

def valid(rec: Recording, i: int) -> bool:
    """Bucket ``i`` can signal: it is recorded, and so are at least 80% of its trailing 7 days (the buckets ending at
    T - 5 m back to T - 7 d)."""
    return i >= TRAIL and bool(rec.flag[i]) and bool(rec.cum[i] - rec.cum[i - TRAIL] >= MIN_TRAIL_SHARE * TRAIL)


def burst(rec: Recording, coin: str, side: str, i: int, q: float) -> bool:
    """Bucket ``i``'s notional of ``coin``'s ``side`` liquidations is at least min_burst_usd and above the q-quantile
    of the same coin and side's recorded trailing buckets, zeros included. Reads indices up to ``i`` only."""
    x = rec.notional[(coin, side)][i]
    if x < MIN_BURST_USD or not valid(rec, i):
        return False
    trail = rec.notional[(coin, side)][i - TRAIL:i][rec.flag[i - TRAIL:i]]
    return x > float(np.quantile(trail, q))


@dataclass(frozen=True)
class Trade:
    coin: str
    d: int          # +1: buy after a burst of long liquidations (forced sells); -1: sell after short liquidations
    signal: int     # the burst bucket's end T
    entry: int      # the start of the entry's 1-minute kline
    exit: int       # the start of the exit's 1-minute kline

    @property
    def side(self) -> str:
        return 'long' if self.d > 0 else 'short'


def window_indices(rec: Recording, window: tuple[int, int] | None = None) -> range:
    """The buckets ending in (window start, window end]."""
    lo, hi = window or WINDOW
    return range(max((lo - rec.lo) // BUCKET_MS, 0), max(min((hi - rec.lo) // BUCKET_MS, rec.n), 0))


def simulate(rec: Recording, q: float, hold_hours: float, latency: int = LATENCY_MS,
             window: tuple[int, int] | None = None) -> tuple[list[Trade], dict]:
    """One (q, hold) over the window: a burst on one side of a coin takes the other side; a bucket where both sides
    burst trades nothing; a burst while that coin's position is open is ignored. Counts beside the trades."""
    trades, open_until = [], dict.fromkeys(COINS, -math.inf)
    counts = {'bursts': 0, 'both_sides': 0, 'ignored_open': 0}
    for i in window_indices(rec, window):
        t = rec.end(i)
        for coin in COINS:
            hits = [s for s in SIDES if burst(rec, coin, s, i, q)]
            if not hits:
                continue
            counts['bursts'] += 1
            if len(hits) == 2:
                counts['both_sides'] += 1
                continue
            if t < open_until[coin]:
                counts['ignored_open'] += 1
                continue
            entry = t + latency
            trade = Trade(coin, 1 if hits[0] == 'long' else -1, t, entry, entry + round(hold_hours * HOUR_MS))
            trades.append(trade)
            open_until[coin] = trade.exit
    return trades, counts


def control(rec: Recording, trade: Trade, q: float) -> Trade | None:
    """A trade's no-burst control: the same coin and direction at the first bucket ending at least an hour after the
    signal that can signal and has no burst on either side; the same latency and hold. None past the recording."""
    first = rec.index(bucket_end(trade.signal + CONTROL_GAP_MS - 1))
    if first is None:
        return None
    for i in range(first, rec.n):
        if valid(rec, i) and not any(burst(rec, trade.coin, s, i, q) for s in SIDES):
            t = rec.end(i)
            return Trade(trade.coin, trade.d, t, t + trade.entry - trade.signal, t + trade.exit - trade.signal)
    return None


# ---------------------------------------------------------------- coverage

def window_hours(lo: int | None = None, hi: int | None = None) -> list[int]:
    return list(range(WINDOW[0] if lo is None else lo, WINDOW[1] if hi is None else hi, HOUR_MS))


def coverage(rec: Recording, lo: int | None = None, hi: int | None = None) -> dict:
    """The window's hours (or [lo, hi)): those the heartbeat covers (``liquidations.covered_hours``) and those the
    rule counts as recorded, heartbeat-covered with every bucket able to signal (ruling 3)."""
    hours = window_hours(lo, hi)
    if not hours:
        return {'hours': 0, 'heartbeat_hours': 0, 'covered_hours': 0, 'share': None, 'uncovered_count': 0}
    beat = set(liq.covered_hours(rec.spans, hours[0], hours[-1] + HOUR_MS))
    per = HOUR_MS // BUCKET_MS
    covered = set()
    for h in hours:
        i = rec.index(h + BUCKET_MS)
        if h in beat and i is not None and i + per <= rec.n and all(valid(rec, j) for j in range(i, i + per)):
            covered.add(h)
    uncovered = [liq.iso(h) for h in hours if h not in covered]
    return {'hours': len(hours), 'heartbeat_hours': len(beat), 'covered_hours': len(covered),
            'share': round(len(covered) / len(hours), 4), 'uncovered_count': len(uncovered), 'uncovered': uncovered[:48]}


# ---------------------------------------------------------------- prices, funding and P&L (the look only)

def funding_paid(d: int, rate: float) -> float:
    """What a position pays on one funding print (negative: receives), stressed: paying x1.5, receiving x0.5."""
    owed = d * rate
    leg = 'long' if d > 0 else 'short'
    return owed * (STRESS[f'{leg}_pay'] if owed > 0 else STRESS[f'{leg}_receive'])


def open_at(klines: dict[int, tuple], t: int) -> tuple | None:
    """The kline starting at minute ``t``, else the first one starting within 5 minutes after it (ruling 6)."""
    for start in range(t, t + KLINE_FALLBACK_MS + 1, MIN_MS):
        if start in klines:
            return klines[start]
    return None


def price(trade: Trade, klines: dict[int, tuple], funding: list[tuple[int, float]], cost: float = COST) -> dict | None:
    """One trade's returns as fractions of its entry notional: gross between the entry and exit opens (ruling 6's
    fallback), ``cost`` a side, stressed funding on every print in (entry, exit] on the notional at the print, entry
    notional x the print minute's open / the entry open (ruling 9). None, unpriced, when a price has no kline."""
    a, b = open_at(klines, trade.entry), open_at(klines, trade.exit)
    if a is None or b is None or a[0] <= 0:
        return None
    gross = trade.d * (b[0] / a[0] - 1)
    prints = []
    for t, r in funding:
        if trade.entry < t <= trade.exit:
            at = open_at(klines, t // MIN_MS * MIN_MS)
            if at is None:
                return None
            prints.append((t, funding_paid(trade.d, r) * at[0] / a[0]))
    paid = sum(p for _, p in prints)
    return {'coin': trade.coin, 'side': trade.side, 'signal': trade.signal, 'entry': trade.entry, 'exit': trade.exit,
            'date': _day(trade.entry), 'p0': a[0], 'p1': b[0], 'gross': gross, 'funding': paid, 'cost': 2 * cost,
            'net': gross - paid - 2 * cost, 'range': (a[1] - a[2]) / a[0], 'prints': prints}


def price_all(trades: list[Trade], klines: dict, funding: dict, cost: float = COST) -> tuple[list[dict], int]:
    """The priced trades and how many had no kline to price them (unpriced, dropped)."""
    rows = [price(t, klines.get(t.coin, {}), funding.get(t.coin, []), cost) for t in trades]
    return [r for r in rows if r is not None], sum(r is None for r in rows)


def daily_series(rows: list[dict], klines: dict, window: tuple[int, int] | None = None) -> pd.Series:
    """The sleeve's daily returns over every UTC day of the window and to the last exit, 0 on days with no position:
    each position is 1/11 of the sleeve, marked at each 00:00 UTC kline open it spans (a missing one is skipped), its
    entry and exit at the prices ``price`` used (ruling 6's fallback), its two costs on the entry and exit days, its
    funding on the print's day (ruling 7)."""
    lo, hi = window or WINDOW
    out = dict.fromkeys(utc_days(lo, max([hi - 1, *(r['exit'] for r in rows)])), 0.0)
    for r in rows:
        k, d, p0 = klines[r['coin']], 1 if r['side'] == 'long' else -1, r['p0']
        marks = [(m, k[m][0]) for m in range((r['entry'] // DAY_MS + 1) * DAY_MS, r['exit'], DAY_MS) if m in k]
        t, p = r['entry'], p0
        for m, pm in [*marks, (r['exit'], r['p1'])]:
            out[_day(t)] += SHARE * d * (pm - p) / p0
            t, p = m, pm
        out[_day(r['entry'])] -= SHARE * r['cost'] / 2
        out[_day(r['exit'])] -= SHARE * r['cost'] / 2
        for ft, paid in r['prints']:
            out[_day(ft - 1)] -= SHARE * paid  # a print at 00:00 closes the day before
    s = pd.Series(out, dtype=float).sort_index()
    s.index = pd.DatetimeIndex(s.index)
    return s


def cluster_t(x: list[float], groups: list) -> float:
    """t of the mean, cluster-robust (CR1): se^2 = G/(G-1) sum_g (sum_i (x_i - m))^2 / n^2."""
    n = len(x)
    if n == 0:
        return float('nan')
    m = sum(x) / n
    sums: dict = {}
    for a, g in zip(x, groups):
        sums[g] = sums.get(g, 0.0) + a - m
    g = len(sums)
    if g < 2:
        return float('nan')
    se = math.sqrt(g / (g - 1) * sum(v * v for v in sums.values())) / n
    return m / se if se > 0 else float('nan')


def _num(x):
    return None if x is None or not math.isfinite(x) else float(x)


def brief(rows: list[dict], key: str = 'net') -> dict:
    x = [r[key] for r in rows]
    return {'trades': len(x), 'mean': _num(sum(x) / len(x)) if x else None,
            't_date': _num(cluster_t(x, [r['date'] for r in rows]))}


def stats(rows: list[dict], series: pd.Series) -> dict:
    """The bar's statistics: per trade (mean net, date-clustered t) and on the daily sleeve series."""
    out = brief(rows)
    sd = float(series.std()) if len(series) > 1 else 0.0
    out.update({'days': len(series), 'sr_per_period': _num(float(series.mean()) / sd) if sd > 0 else None,
                'sharpe': _num(metrics.sharpe(series, PPY)) if len(series) > 1 else None,
                'max_dd': _num(metrics.max_drawdown(series)) if len(series) else None,
                **annual(series),
                'gross_mean': brief(rows, 'gross')['mean'], 'funding_mean': brief(rows, 'funding')['mean']})
    return out


def annual(series: pd.Series) -> dict:
    """Ruling 8: the sleeve return the T-bill bar reads, the lower of the mean daily return x 365 and the compounded
    return annualised by 365 (``ann_return``), with both beside it."""
    if not len(series):
        return {'ann_return': None, 'ann_mean': None, 'ann_compounded': None}
    mean = float(series.mean()) * PPY
    comp = float((1 + series).prod()) ** (PPY / len(series)) - 1
    return {'ann_return': _num(min(mean, comp)), 'ann_mean': _num(mean), 'ann_compounded': _num(comp)}


def bars(sel: dict, cash: float | None, dsr: float | None) -> list[str]:
    """The primary rule's bar: the reasons any part fails (empty: every part holds)."""
    out = []
    if sel['trades'] < FIX['min_trades']:
        out.append(f"{sel['trades']} trades < {FIX['min_trades']}")
    if not (sel['mean'] or 0) > 0:
        out.append(f"net per trade {sel['mean']} is not > 0")
    if sel['t_date'] is None or sel['t_date'] < FIX['holdout_t']:
        out.append(f"date-clustered t {sel['t_date']} < {FIX['holdout_t']}")
    hurdle = None if cash is None else cash + FIX['min_excess_over_cash']
    if hurdle is None or sel['ann_return'] is None or sel['ann_return'] < hurdle:
        out.append(f"sleeve return {sel['ann_return']} < T-bill + {FIX['min_excess_over_cash']} ({hurdle})")
    min_dsr = registry.DEFAULT_PROMOTION['min_dsr']
    if dsr is None or dsr < min_dsr:
        out.append(f'DSR {dsr} < {min_dsr}')
    if sel['max_dd'] is None or not sel['max_dd'] > FIX['holdout_max_dd']:
        out.append(f"max drawdown {sel['max_dd']} is not better than {FIX['holdout_max_dd']}")
    return out


# ---------------------------------------------------------------- sources fetched at the look (never in tests)

class PublicSources:
    """Bybit's public 1-minute linear klines and funding history, OKX's swap contract values, the T-bill series."""

    def klines(self, coin: str, lo: int, hi: int) -> dict[int, tuple[float, float, float]]:
        """``{kline start ms: (open, high, low)}`` of ``<coin>USDT`` in [lo, hi); a venue error stops the look."""
        from lab.research.studies import xvenue_data as xd
        rows, e = {}, hi - 1
        while e >= lo:
            d = xd.get(f'{BYBIT_KLINE}?' + urllib.parse.urlencode(
                {'category': 'linear', 'symbol': f'{coin}USDT', 'interval': '1', 'start': lo, 'end': e, 'limit': 1000}))
            lst = (d.get('result') or {}).get('list')
            if d.get('retCode') not in (0, '0') or lst is None:
                raise SystemExit(f"{EXPERIMENT}: Bybit kline {coin}: {d.get('retCode')} {d.get('retMsg')!r}; "
                                 'the look stops')
            rows.update({int(r[0]): (float(r[1]), float(r[2]), float(r[3])) for r in lst})
            if len(lst) < 1000:
                break
            e = min(int(r[0]) for r in lst) - 1
        return rows

    def funding(self, coin: str, lo: int, hi: int) -> list[tuple[int, float]]:
        from lab.research.studies import xvenue_data as xd
        return sorted(xd.FUNDING['bybit'](coin, lo, hi))

    def okx_ct_val(self) -> dict[str, float]:
        from lab.research.studies import xvenue_data as xd
        return {x['instId'].removesuffix('-USDT-SWAP'): float(x['ctVal'])
                for x in xd.get(OKX_INSTRUMENTS).get('data') or []
                if x.get('instId') in {f'{c}-USDT-SWAP' for c in COINS}}

    def cash(self) -> tuple[float | None, str | None]:
        from lab.research import cash_hurdle
        return cash_hurdle.cash_rate(cash_hurdle.tbill(), *EXP.holdout)


def okx_check(rec: Recording, ct_val: dict[str, float], lo: int, hi: int) -> dict:
    """Bybit against OKX liquidation notional per hour and coin, over the hours both heartbeats cover."""
    okx_spans = liq.intervals(liq.read_beats(rec.root / 'okx' / 'beats', beat_days(lo, hi)))
    both = sorted(set(liq.covered_hours(rec.spans, lo, hi)) & set(liq.covered_hours(okx_spans, lo, hi)))
    okx: dict = {c: {} for c in COINS}
    for r in day_lines(rec.root / 'okx', data_days(lo, hi)):
        for coin, ts, usd in okx_items(r, ct_val):
            h = ts // HOUR_MS * HOUR_MS
            okx[coin][h] = okx[coin].get(h, 0.0) + usd
    per = HOUR_MS // BUCKET_MS
    out: dict = {'hours': len(both)}
    for coin in COINS:
        by = []
        for h in both:
            i = rec.index(h + BUCKET_MS)
            by.append(0.0 if i is None else float(sum(rec.notional[(coin, s)][i:i + per].sum() for s in SIDES)))
        ok = [okx[coin].get(h, 0.0) for h in both]
        corr = float(np.corrcoef(by, ok)[0, 1]) if len(both) > 2 and np.std(by) > 0 and np.std(ok) > 0 else None
        out[coin] = {'bybit_usd': sum(by), 'okx_usd': sum(ok), 'hourly_corr': corr}
    return out


# ---------------------------------------------------------------- the look's data path (ruling A7) and frozen code

def load_span() -> tuple[int, int]:
    """The buckets the look reads: from the 7-day warm-up before the window to a day after it (the controls)."""
    return WINDOW[0] - (TRAIL + 1) * BUCKET_MS, WINDOW[1] + FETCH_PAD_MS


def load(root: Path) -> Recording:
    return Recording(root, *load_span())


def look_files(root: Path) -> list[str]:
    """Every file under ``root`` the look reads, relative: both venues' data files of ``data_days`` and heartbeat
    files of ``beat_days`` over ``load_span``, plain or gzipped, that exist."""
    root, (lo, hi) = Path(root), load_span()
    out = []
    for venue in liq.VENUES:
        for folder, days in ((venue, data_days(lo, hi)), (f'{venue}/beats', beat_days(lo, hi))):
            for day in days:
                out += [f'{folder}/{day}{ext}' for ext in ('.ndjson.gz', '.ndjson')
                        if (root / folder / f'{day}{ext}').exists()]
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(root: Path, now_ms: int) -> dict:
    """Step 1 of the look's data path, run where the recording lives (production: in the ``desk-liq`` container, on
    ``<DESK_DATA_DIR>/liquidations``, ``python -m lab.research.studies.perp_liquidation_reversion --manifest``; it
    writes only this one file): ``<root>/MANIFEST.json``, the sha256 of every file the look reads. Refused until the
    last day it reads is over, so no file in it still grows. Step 2 copies the root to the PC as is (``gcloud compute
    scp --recurse --tunnel-through-iap`` of the volume's ``liquidations`` folder, MANIFEST.json included); step 3, the
    look, refuses a copy whose files differ from the manifest (``manifest_problems``)."""
    root = Path(root)
    last = data_days(*load_span())[-1]
    if now_ms < _day_ms(last) + DAY_MS:
        raise SystemExit(f'{EXPERIMENT}: the manifest waits until {last} is over: the look reads its files')
    files = {rel: _sha256(root / rel) for rel in look_files(root)}
    man = {'experiment': EXPERIMENT, 'made_at': liq.iso(now_ms), 'files': files}
    (root / MANIFEST).write_text(json.dumps(man, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return {'files': len(files), 'sha256': hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()}


def manifest_problems(root: Path) -> list[str]:
    """Step 3: the copied files the look would read against ``MANIFEST.json``, by hash only (no content parsed).
    Empty: the copy is the recording."""
    root = Path(root)
    try:
        listed = json.loads((root / MANIFEST).read_text(encoding='utf-8')).get('files') or {}
    except (OSError, ValueError, AttributeError):
        return [f'no readable {MANIFEST} under {root}: run --manifest where the recording lives, then copy']
    here = look_files(root)
    out = [f'{rel} is not in the manifest' for rel in here if rel not in listed]
    out += [f'{rel} is in the manifest but not in the copy' for rel in listed if rel not in here]
    out += [f'{rel} differs from the manifest' for rel in here if rel in listed and _sha256(root / rel) != listed[rel]]
    return out


def _git_show(spec: str) -> str | None:
    try:
        return subprocess.run(['git', 'show', spec], cwd=REPO, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def _git_time(commit: str) -> int | None:
    """A commit's committer time, epoch ms."""
    try:
        out = subprocess.run(['git', 'show', '-s', '--format=%ct', commit], cwd=REPO, capture_output=True, text=True,
                             check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return int(out) * 1000 if out.isdigit() else None


def _toml_but_pin(text: str | None) -> dict | None:
    """The parsed toml without ``fixed.study_commit`` (comments are not parsed); None when it does not parse (#3653)."""
    try:
        raw = tomllib.loads(text or '')
    except tomllib.TOMLDecodeError:
        return None
    (raw.get('fixed') or {}).pop('study_commit', None)
    return raw


def frozen_check(study_commit: str | None = None, recorder_commit: str | None = None,
                 show: Callable[[str], str | None] = _git_show, when: Callable[[str], int | None] = _git_time) -> list[str]:
    """Ruling 11, after ``kalshi_maker_queue_forward.frozen_check``: a commit not filled or not dated before the window
    opens, this module differing from its copy at ``study_commit``, the toml, all of it but ``fixed.study_commit``,
    differing from its copy there (#3653: a later edit to the grid, windows, universe or recorder pin fails), or the
    recorder differing from its copy at ``recorder_commit`` (the whole file: it has no frozen block). Empty: frozen."""
    sc = FIX.get('study_commit') if study_commit is None else study_commit
    rc = FIX.get('recorder_commit') if recorder_commit is None else recorder_commit
    out = [f'{n} is not a commit: {c!r}' for n, c in (('study_commit', sc), ('recorder_commit', rc))
           if not re.fullmatch(r'[0-9a-f]{40}', str(c))]
    if out:
        return out
    for name, c in (('study_commit', sc), ('recorder_commit', rc)):
        at = when(c)
        if at is None or at >= WINDOW[0]:
            out.append(f'{name} {c[:12]} is not dated before the window opens ({liq.iso(at) if at else None})')
    if show(f'{sc}:{MODULE_PATH}') != (REPO / MODULE_PATH).read_text(encoding='utf-8'):
        out.append(f'{MODULE_PATH} differs from study_commit {sc[:12]}')
    if _toml_but_pin(show(f'{sc}:{TOML_PATH}')) != _toml_but_pin((REPO / TOML_PATH).read_text(encoding='utf-8')):
        out.append(f'{TOML_PATH} (all of it but fixed.study_commit) differs from study_commit {sc[:12]}')
    if show(f'{rc}:{RECORDER_PATH}') != (REPO / RECORDER_PATH).read_text(encoding='utf-8'):
        out.append(f'{RECORDER_PATH} differs from recorder_commit {rc[:12]}')
    return out


# ---------------------------------------------------------------- the look

def evaluate(rec: Recording, src) -> dict:
    """Everything the look computes, in the toml's order: coverage first (under min_coverage: FAIL as untestable and
    nothing is priced), then the four configurations and the primary rule's diagnostics."""
    cov = coverage(rec)
    out = {'coverage': cov, 'recording': dict(rec.counts),
           'untestable': [] if cov['share'] >= FIX['min_coverage'] else
           [f"covered hours {cov['share']} < {FIX['min_coverage']}"]}
    if out['untestable']:
        return out
    lo, hi = WINDOW[0], WINDOW[1] + FETCH_PAD_MS
    klines = {c: src.klines(c, lo, hi) for c in COINS}
    funding = {c: src.funding(c, lo, hi) for c in COINS}
    configs, primary = {}, None
    for q, h in GRID:
        trades, counts = simulate(rec, q, h)
        rows, unpriced = price_all(trades, klines, funding)
        series = daily_series(rows, klines)
        configs[f'q{q}_h{h}'] = {'q': q, 'hold_hours': h, **counts, 'unpriced': unpriced, **stats(rows, series)}
        if (q, h) == PRIMARY:
            primary = (trades, rows, series)
    out['configs'], out['primary'] = configs, f'q{PRIMARY[0]}_h{PRIMARY[1]}'
    out['series'] = {str(k.date()): v for k, v in primary[2].items()}
    out['diagnostics'] = diagnostics(rec, primary[0], primary[1], klines, funding, src)
    out['cash_rate'], out['cash_reason'] = src.cash()
    return out


def diagnostics(rec: Recording, trades: list[Trade], rows: list[dict], klines: dict, funding: dict, src) -> dict:
    """The toml's secondary reports on the primary rule: never trials, never part of the verdict."""
    q, h = PRIMARY
    ctrl = [c for c in (control(rec, t, q) for t in trades) if c is not None]
    late, _ = simulate(rec, q, h, latency=DIAG_LATENCY_MS)
    ranges = [r['range'] for r in rows]
    return {
        'no_burst_control': brief(price_all(ctrl, klines, funding)[0]) | {'without_control': len(trades) - len(ctrl)},
        'entry_t_plus_5m': brief(price_all(late, klines, funding)[0]),
        'by_burst_side': {s: brief([r for r in rows if r['side'] == s]) for s in SIDES},
        'by_coin': {c: brief([r for r in rows if r['coin'] == c]) for c in COINS},
        'btc_eth_only': brief([r for r in rows if r['coin'] in ('BTC', 'ETH')]),
        'entry_minute_range': {'mean': _num(float(np.mean(ranges))) if ranges else None,
                               'median': _num(float(np.median(ranges))) if ranges else None},
        'base_cost_8bp': brief(price_all(trades, klines, funding, BASE_COST)[0]),
        'zero_cost_gross': brief(rows, 'gross'),
        'bybit_vs_okx': okx_check(rec, src.okx_ct_val(), *WINDOW),
    }


def guard(prior: dict, today: date, force: bool, frozen: list[str] = ()) -> bool:
    """The refusals, before any recorded or public data is read: an open pre-registration point (``--force`` never
    lifts it), a second look, a look before ``look_after`` and code that is not the frozen one (each without
    ``--force``). Returns whether the look is early."""
    if OPEN_POINTS:
        raise SystemExit(f'{EXPERIMENT}: refused: {len(OPEN_POINTS)} pre-registration point is open: '
                         + '; '.join(OPEN_POINTS))
    if prior.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the look was already taken on {prior['holdout'].get('at')}; re-running needs "
                         '--force, is recorded as contaminated and cannot change the verdict')
    early = today < LOOK_AFTER
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the one look is on or after {LOOK_AFTER}; an earlier look needs --force and fails')
    if frozen and not force:
        raise SystemExit(f"{EXPERIMENT}: refused, the code is not the frozen one: {'; '.join(frozen)}")
    return early


def family_srs() -> list[float | None]:
    """The deflation family's trial Sharpes, with this experiment's own earlier rows (a forced second look's)."""
    return registry.trial_srs(EXPERIMENT, family=list(DEFLATION_FAMILY))


def look(previous: dict | None, loader: Callable[[], Recording], src, *, today: date, force: bool = False,
         trials: Path | None = None, family: Callable[[], list] = family_srs, frozen: list[str] | None = None,
         verify: Callable[[], list[str]] = lambda: ['no manifest check given']) -> dict:
    """The one look (``guard`` first, then ``verify``, the copy against its manifest; ``loader`` reads the recording
    only after both). The four configurations are appended to trials.jsonl; the primary rule's DSR deflates over them
    and the family (at least 24 trials). A forced look is recorded as early, repeated, unfrozen or off its manifest and
    fails; a forced second look keeps the first look's verdict."""
    prior = previous or {}
    frozen = frozen_check() if frozen is None else frozen
    early = guard(prior, today, force, frozen)
    data = verify()
    if data and not force:
        raise SystemExit(f"{EXPERIMENT}: refused, the copy is not the recording: {'; '.join(data[:5])}")
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    prior_srs = family()
    ev = evaluate(loader(), src)
    configs = ev.get('configs') or {}
    rows = []
    for q, h in GRID:
        c = configs.get(f'q{q}_h{h}') or {}
        rows.append({'experiment': EXPERIMENT, 'at': at, 'kind': 'crypto_study', 'config': {'q': q, 'hold_hours': h},
                     'primary': (q, h) == PRIMARY, 'start': EXP.holdout[0], 'end': EXP.holdout[1],
                     'trades': c.get('trades'), 'mean_pnl': c.get('mean'), 't_date': c.get('t_date'),
                     'sr_per_period': c.get('sr_per_period'), 'sharpe': c.get('sharpe'), 'max_dd': c.get('max_dd'),
                     'ann_return': c.get('ann_return')})
    registry.append_trials(rows, registry.input_fingerprint({'coverage': ev['coverage'], 'configs': configs}),
                           provenance, path=trials or TRIALS, default=float)
    srs = [*prior_srs, *(r['sr_per_period'] for r in rows)]
    if ev['untestable']:
        v, why = 'no edge', 'FAIL as untestable: ' + '; '.join(ev['untestable'])
    else:
        ev['dsr_trials'] = max(DEFLATION_TRIALS, len(srs))
        ev['dsr'] = _num(metrics.dsr(pd.Series(ev['series'], dtype=float), srs, n_trials=ev['dsr_trials']))
        ev['reasons'] = bars(configs[ev['primary']], ev['cash_rate'], ev['dsr'])
        v, why = ('no edge', 'FAIL: ' + '; '.join(ev['reasons'])) if ev['reasons'] else ('edge', 'PASS: every bar holds')
    repeated = bool(prior.get('holdout'))
    flags = (('early look', early), ('repeated look', repeated), ('code not frozen', bool(frozen)),
             ('copy off its manifest', bool(data)))
    if any(on for _, on in flags):
        why += ' (' + ', '.join(x for x, on in flags if on) + ': fails by rule)'
    verdict = prior.get('verdict') if repeated else ('no edge' if (early or frozen or data) else v)
    return {**prior, 'experiment': EXPERIMENT, 'study': STUDY, 'run_at': at, 'verdict': verdict,
            'holdout': {'at': at, 'early_look': early, 'frozen_problems': frozen, 'manifest_problems': data, **ev},
            'previous_holdouts': [*(prior.get('previous_holdouts') or []), *([prior['holdout']] if repeated else [])],
            'contaminated': repeated or bool(frozen) or bool(data), 'summary': {'verdict_reason': why}}


# ---------------------------------------------------------------- status: counts only

def file_days(folder: Path) -> list[str]:
    if not folder.is_dir():
        return []
    return sorted({p.name.split('.')[0] for p in folder.glob('*.ndjson*') if p.name[:4].isdigit()})


def status(root: Path, now_ms: int) -> dict:
    """Data completeness, never a price, return or P&L: per venue the days with a data and a heartbeat file, the days
    missing between, the pushes recorded; Bybit's heartbeat coverage since its first day; the warm-up's recorded
    buckets; and in the window so far the hours the rule covers and the buckets that can signal. Never a burst or
    anything split by side (ruling A6)."""
    root = Path(root)
    out: dict = {'as_of': liq.iso(now_ms), 'root': str(root), 'venues': {}}
    for venue in liq.VENUES:
        data, beats = file_days(root / venue), file_days(root / venue / 'beats')
        known = sorted({*data, *beats})
        span = utc_days(_day_ms(known[0]), _day_ms(known[-1])) if known else []
        counts: dict = {}
        pushes = sum(1 for _ in day_lines(root / venue, data, counts))
        out['venues'][venue] = {'first_day': known[0] if known else None, 'last_day': known[-1] if known else None,
                                'data_days': len(data), 'beat_days': len(beats),
                                'days_without_data': [d for d in span if d not in data],
                                'days_without_beats': [d for d in span if d not in beats],
                                'pushes': pushes, 'bad_lines': counts.get('bad_lines', 0)}
    first, end = out['venues']['bybit']['first_day'], now_ms // HOUR_MS * HOUR_MS
    if first is not None and end > _day_ms(first):
        out['bybit_coverage'] = {k: v for k, v in liq.coverage(root, 'bybit', _day_ms(first), end).items()
                                 if k != 'uncovered'}
    hi = min(WINDOW[1], now_ms // BUCKET_MS * BUCKET_MS)
    rec = Recording(root, load_span()[0], max(hi, WINDOW[0]))
    warm = rec.flag[:TRAIL + 1]
    out['warm_up'] = {'buckets': int(warm.size), 'recorded': int(warm.sum()), 'needs_share': MIN_TRAIL_SHARE}
    out['recording'] = dict(rec.counts)
    if hi <= WINDOW[0]:
        out['window'] = {'note': f'the forward window opens on {EXP.holdout[0]}'}
        return out
    window = (WINDOW[0], hi)
    cov = coverage(rec, WINDOW[0], hi // HOUR_MS * HOUR_MS)
    out['window'] = {'through': liq.iso(hi), **{k: v for k, v in cov.items() if k != 'uncovered'},
                     'valid_buckets': sum(valid(rec, i) for i in window_indices(rec, window)),
                     'note': 'counts only; bursts, prices, funding and returns are computed at the look'}
    return out


def write_markdown(res: dict, path: Path) -> None:
    lines = ['# Perp liquidation-burst reversion (forward, QUEUE row 95)', '',
             f"**{(res.get('summary') or {}).get('verdict_reason', 'Forward window open; no look yet.')}**", '',
             "After a 5-minute burst of one side's liquidations on a Bybit USDT perp, take the other side for 1 or 4 "
             'hours at 15 bp a side and stressed funding. Primary rule: q 0.99, 1 hour; the other three are secondary.',
             '']
    for key, title in (('status', 'Data so far (counts only)'), ('holdout', 'The look')):
        if res.get(key):
            lines += [f'## {title}', '', '```', json.dumps(res[key], indent=1, default=str), '```', '']
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}', description=__doc__.split('\n')[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--status', action='store_true')
    g.add_argument('--look', action='store_true')
    g.add_argument('--manifest', action='store_true', help='where the recording lives: hash the files the look reads')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--root', type=Path, default=None, help='the recorder root (default: <DESK_DATA_DIR>/liquidations)')
    args = ap.parse_args(argv)
    if args.look:  # the one look needs its research-review first (#2184), before anything is read
        registry.holdout_review(EXPERIMENT)
    path = RESULTS / f'{STUDY}.json'
    res = json.loads(path.read_text()) if path.exists() else {'experiment': EXPERIMENT, 'study': STUDY, 'holdout': None}
    root = args.root or liq.default_root()
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    if args.manifest:  # writes only <root>/MANIFEST.json, never a results file
        print(json.dumps(write_manifest(root, now)))
        return
    if args.status:
        res['status'] = status(root, now)
    else:
        res = look(res, lambda: load(root), PublicSources(), today=datetime.now(timezone.utc).date(), force=args.force,
                   verify=lambda: manifest_problems(root))
    path.write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(json.dumps(res.get('summary') or res.get('status'), default=str)[:2000])


if __name__ == '__main__':
    main()
