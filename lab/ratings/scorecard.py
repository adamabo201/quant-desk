"""The ratings record (#2478): who has been right, the desk or the banks, scored the same way.

Measurement only. Nothing here sizes, books or sends an order, and no trading code reads it.

One scorer for both books. A desk rating (the ``ratings`` table) and a Street call (the ``street.newest`` each stored
rating carries, Buy / Hold / Sell read as OW / N / UW) each enter as a call when it is new: the first one on a name
(for the Street, per firm) or one that changes the rating. A re-affirmed rating is not a new entry, so one unchanged
view re-rated every week is not counted 52 times over overlapping windows.

Each call enters at the **first close completed after it is published** (``lab.analyst.shadow_ideas.first_close_after``,
the shadow ideas' rule), so a call gets no credit for a move already in the news it read. It is marked at 1, 3, 6 and
12 calendar months (the first close on or after the entry date plus the horizon) against SPY, BTC for a coin, on the
same dates, after stressed costs:

* OW is a long: ``excess`` = return - costs - benchmark. A hit when > 0.
* UW is a short (scored only, never traded): ``excess`` = -return - costs - borrow + benchmark. A hit when > 0.
* N is no position: ``excess`` = return - benchmark, a hit when within +/-``NEUTRAL_BAND_PCT``.

``ow_minus_uw_pct`` is the mean OW excess plus the mean UW excess: the long-short spread after both legs' costs.
``vs_street`` puts the desk against each scored Street call on the same name and window: the desk's rating in force
when the bank published (at most ``store.STALE_DAYS`` old) marked on the bank's own entry and exit closes.

A call with no entry close yet, a horizon not reached, or prices that failed is ``pending`` (counted, never a zero):
a group with nothing scored has ``hit_rate`` None. Windows overlap and calls on one date move together, so the
interval is descriptive only. The scheduler's hourly veto job writes the record (``refresh``) next to the desk
database; ``GET /api/ratings`` serves it as ``record`` (``read``).

Prices (``Prices``) never cost the trader: a name is read from the bars cache (the trader's file or the record's own,
whichever is newer) and downloaded only when both are over ``REFRESH_HOURS`` old, at most ``MAX_DOWNLOADS`` a run,
one attempt each, from Yahoo (Binance for a coin) without the shared Yahoo backoff and never from Alpaca, into the
record's own cache. A run stops reading prices after ``RUN_SECONDS``; the names left are pending until the next run.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import pandas as pd

from lab.accounting.fill_nav import CRYPTO_FEE_BPS
from lab.analyst import vetoes
from lab.analyst.shadow_ideas import _on, first_close_after
from lab.ratings import crypto, schema, store
from lab.ratings.street import BUCKETS, _word
from lab.research import registry

FILE = 'ratings_record.json'
HORIZONS = {'1m': 1, '3m': 3, '6m': 6, '12m': 12}
BENCHMARK = {'stock': 'SPY', 'crypto': crypto.BENCHMARK}
STREET = {'Buy': 'OW', 'Hold': 'N', 'Sell': 'UW'}
NEUTRAL_BAND_PCT = schema.MIN_EDGE  # an N is right while the name stays within the edge an OW or UW must claim
# Stressed costs per side: the AI sleeve's stock model (lab.trading.live.AI_COST_BPS; the universe holds no ETF), and
# twice the crypto taker schedule; a UW pays the stressed stock borrow for the days held.
CRYPTO_COST_BPS = 2 * CRYPTO_FEE_BPS
BORROW = registry.BORROW['stock']
MAX_DOWNLOADS = 20     # price downloads a run: ~725 names refresh over a day or two of hourly runs
RUN_SECONDS = 120.0    # a run's price reads stop here; the veto thread is never held for long
REFRESH_HOURS = 24     # a cached copy younger than this is used as is
OWN_CACHE = 'ratings'  # under lab.data.loaders.CACHE: the record never writes the trader's cache files
SINCE_MARGIN = pd.Timedelta(days=7)  # bars kept before a name's earliest call (``_since``); any bar older closed before it
BASIS = ('hypothetical: each new or changed call enters at the first close after it is published and is marked against '
         'the benchmark on the same dates after stressed costs; windows overlap, so intervals are descriptive')


def _asset(symbol: str) -> str:
    return 'crypto' if symbol in crypto.SYMBOLS or symbol.endswith('/USD') else 'stock'


def _stock_cost_bps() -> float:
    from lab.trading.live import AI_COST_BPS
    return AI_COST_BPS['stock']


def _cost_bps(symbol: str) -> float:
    return CRYPTO_COST_BPS if _asset(symbol) == 'crypto' else _stock_cost_bps()


def _new_calls(calls: list[dict], key) -> list[dict]:
    """The calls that are new: the first per ``key`` (name, or name and firm) and each that changes its rating."""
    last: dict = {}
    out = []
    for call in sorted(calls, key=lambda c: (c['at'], c['symbol'])):
        k = key(call)
        if last.get(k) != call['rating']:
            out.append(call)
        last[k] = call['rating']
    return out


def calls(docs: list[dict]) -> tuple[list[dict], list[dict], int]:
    """(desk calls, Street calls, Street calls whose rating word maps to no bucket) from stored rating documents. A
    Street call is the ``street.newest`` a rating's fact sheet saw, kept once per (name, firm, time)."""
    ours = [{'source': 'ours', 'symbol': d['symbol'], 'rating': d['rating'], 'at': d['at']} for d in docs]
    seen, street, unmapped = set(), [], 0
    for d in docs:
        newest = (d.get('street') or {}).get('newest')
        if not newest or not newest.get('firm'):
            continue
        key = (d['symbol'], newest['firm'].lower(), newest['at'])
        if key in seen:
            continue
        seen.add(key)
        bucket = BUCKETS.get(_word(newest['to']))
        if bucket is None:
            unmapped += 1
            continue
        street.append({'source': 'street', 'symbol': d['symbol'], 'firm': newest['firm'], 'rating': STREET[bucket],
                       'at': newest['at']})
    return (_new_calls(ours, lambda c: c['symbol']),
            _new_calls(street, lambda c: (c['symbol'], c['firm'].lower())), unmapped)


def _download(symbol: str) -> pd.DataFrame:
    """One attempt at a name's full daily history: Yahoo without the shared backoff, Binance for a coin; no Alpaca."""
    from lab.data import loaders
    if symbol in loaders.CRYPTO:
        return loaders._binance(loaders.CRYPTO[symbol])
    return loaders._yahoo(symbol, shared_backoff=False, retries=1)


class Prices:
    """``bars`` for ``record``: a frame with ``close``, or a string saying why a name has none this run (it stays
    pending). Counts what it did in ``counts``. ``fetch``, ``cache_dir``, ``clock`` and ``wall`` are for tests."""

    def __init__(self, fetch=None, cache_dir=None, max_downloads: int = MAX_DOWNLOADS, seconds: float = RUN_SECONDS,
                 clock=time.monotonic, wall=time.time):
        from lab.data import loaders
        self.shared, self.own = loaders.cache_path, Path(cache_dir or loaders.CACHE / OWN_CACHE)
        self.fetch, self.left, self.clock, self.wall = fetch or _download, max_downloads, clock, wall
        self.deadline = clock() + seconds
        self.counts = {'downloaded': 0, 'failed': 0, 'stale_served': 0, 'capped': 0, 'timed_out': 0}

    def __call__(self, symbol: str):
        if self.clock() > self.deadline:
            self.counts['timed_out'] += 1
            return 'time limit: the run stopped reading prices; next run'
        copies = [p for p in (self.shared(symbol), self.own / self.shared(symbol).name) if p.exists()]
        copy = max(copies, key=lambda p: p.stat().st_mtime, default=None)
        if copy is not None and self.wall() - copy.stat().st_mtime < REFRESH_HOURS * 3600:
            return pd.read_parquet(copy)
        if self.left <= 0:
            if copy is not None:
                self.counts['stale_served'] += 1
                return pd.read_parquet(copy)
            self.counts['capped'] += 1
            return f'download cap: {MAX_DOWNLOADS} a run reached; next run'
        self.left -= 1
        try:
            df = self.fetch(symbol)
        except Exception as e:  # noqa: BLE001 - the name keeps its stale copy, or stays pending with the reason
            self.counts['failed'] += 1
            if copy is not None:
                self.counts['stale_served'] += 1
                return pd.read_parquet(copy)
            return f'prices failed: {type(e).__name__}'
        self.own.mkdir(parents=True, exist_ok=True)
        df.to_parquet(self.own / self.shared(symbol).name)
        self.counts['downloaded'] += 1
        return df


def window(symbol: str, at: str, months: int, closes, bench, now: datetime, missing: str = 'prices failed') -> dict:
    """The price window of a call published at ``at`` on ``symbol``: the entry close (the first completed after
    ``at``), the exit close ``months`` later and the benchmark's closes on both dates, or ``pending`` with the reason
    (``missing`` when ``closes`` is None)."""
    if closes is None:
        return {'status': 'pending', 'reason': missing}
    reference = first_close_after({'decided_at': at, 'symbol': symbol}, closes, now)
    if reference is None:
        return {'status': 'pending', 'reason': 'no entry close yet'}
    cal = vetoes.calendar_of({'symbol': symbol})
    days = [(d, v) for d, v in closes if vetoes._num(v) and (end := vetoes.bar_close_time(cal, d)) is not None
            and end <= now]
    i = next(i for i, (d, _) in enumerate(days) if vetoes.bar_close_time(cal, d).isoformat() == reference['as_of'])
    entry_day = pd.Timestamp(days[i][0]).date()
    due = (pd.Timestamp(entry_day) + pd.DateOffset(months=months)).date()
    exit_ = next(((d, v) for d, v in days[i + 1:] if pd.Timestamp(d).date() >= due), None)
    if exit_ is None:
        return {'status': 'pending', 'reason': 'horizon not reached', 'entry': reference}
    exit_day = pd.Timestamp(exit_[0]).date()
    a, b = _on(bench or [], entry_day.isoformat()), _on(bench or [], exit_day.isoformat())
    if not a or not b:
        return {'status': 'pending', 'reason': 'benchmark close missing', 'entry': reference}
    return {'status': 'scored', 'entry': reference, 'exit': {'price': float(exit_[1]), 'date': exit_day.isoformat()},
            'return_pct': (float(exit_[1]) / reference['price'] - 1) * 100, 'benchmark_pct': (b / a - 1) * 100,
            'days': (exit_day - entry_day).days}


def mark(rating: str, symbol: str, win: dict) -> dict:
    """One call's score on a scored ``window``: ``excess_pct`` (the rules in the module docstring) and ``hit``."""
    ret, bench = win['return_pct'], win['benchmark_pct']
    costs = 2 * _cost_bps(symbol) / 100
    if rating == 'OW':
        excess = ret - costs - bench
    elif rating == 'UW':
        excess = -ret - costs - BORROW * win['days'] / 365 * 100 + bench
    else:
        excess = ret - bench
    hit = abs(excess) <= NEUTRAL_BAND_PCT if rating == 'N' else excess > 0
    return {'excess_pct': round(excess, 3), 'hit': hit}


def _group(marks: list[dict], pending: int) -> dict:
    hits = sum(m['hit'] for m in marks)
    n = len(marks)
    return {'n': n, 'pending': pending, 'hits': hits, 'hit_rate': round(hits / n, 3) if n else None,
            'hit_rate_ci95': vetoes.wilson(hits, n) if n else None,
            'mean_excess_pct': round(sum(m['excess_pct'] for m in marks) / n, 3) if n else None}


def _book(scored: dict[str, list[tuple[dict, dict]]]) -> dict:
    """Per horizon: the groups by rating and the OW-minus-UW spread (None until both sides have a scored call)."""
    out = {}
    for h, rows in scored.items():
        by = {}
        for r in schema.RATINGS:
            mine = [(c, w) for c, w in rows if c['rating'] == r]
            done = [mark(r, c['symbol'], w) for c, w in mine if w['status'] == 'scored']
            by[r] = _group(done, len(mine) - len(done))
        ow, uw = by['OW']['mean_excess_pct'], by['UW']['mean_excess_pct']
        out[h] = {'by_rating': by, 'ow_minus_uw_pct': round(ow + uw, 3) if ow is not None and uw is not None else None}
    return out


def _in_force(ours: list[dict], symbol: str, at: str) -> dict | None:
    """The desk's newest rating on ``symbol`` published by ``at`` and at most ``store.STALE_DAYS`` old then."""
    when = vetoes._when(at)
    mine = [c for c in ours if c['symbol'] == symbol and vetoes._when(c['at']) <= when]
    if not mine:
        return None
    newest = max(mine, key=lambda c: c['at'])
    return newest if when - vetoes._when(newest['at']) <= timedelta(days=store.STALE_DAYS) else None


def _since(entries: list[dict]) -> dict[str, pd.Timestamp]:
    """The first bar day each name (and each benchmark) can need: ``SINCE_MARGIN`` before its earliest call. A bar
    older than that closed before every call on the name, so no entry, exit or benchmark close is ever read from it."""
    out: dict[str, pd.Timestamp] = {}
    for c in entries:
        when = vetoes._when(c['at'])
        if when is None:  # an unreadable time never enters (first_close_after), so it needs no bars
            continue
        day = pd.Timestamp(when.date()) - SINCE_MARGIN
        for name in (c['symbol'], BENCHMARK[_asset(c['symbol'])]):
            out[name] = min(out.get(name, day), day)
    return out


def _closes(df: pd.DataFrame, since: pd.Timestamp | None) -> list[tuple]:
    """``df``'s (day, close) pairs from ``since`` on, and at least its last one (``prices_as_of``). A name's full
    history runs to decades of rows; held whole for ~725 names it cost the trader hundreds of MB a run (#3449)."""
    close = df['close']
    if since is not None and isinstance(df.index, pd.DatetimeIndex) and df.index.tz is None and len(df):
        keep = df.index >= since
        close = close[keep] if keep.any() else close.iloc[-1:]
    return list(zip(close.index, close))


def record(docs: list[dict], bars: Callable, now: datetime | None = None) -> dict:
    """The record of every stored rating document (oldest first or not). ``bars(symbol)`` (``Prices``) gives daily
    bars with a ``close`` column, or a string saying why there are none; a name without bars (or whose read raised)
    leaves its calls pending and is named in ``bars_failed``."""
    now = now or datetime.now(timezone.utc)
    ours_new, street_new, unmapped = calls(docs)
    every = sorted(docs, key=lambda d: d['at'])
    ours_all = [{'symbol': d['symbol'], 'rating': d['rating'], 'at': d['at']} for d in every]
    cache, why = {}, {}
    since = _since(ours_new + street_new)

    def closes_of(symbol):
        if symbol not in cache:
            try:
                df = bars(symbol)
            except Exception as e:  # noqa: BLE001 - that name stays pending, and is named
                df = f'prices failed: {type(e).__name__}'
            if isinstance(df, str):
                cache[symbol], why[symbol] = None, df
            else:
                cache[symbol] = _closes(df, since.get(symbol))
        return cache[symbol]

    def windows(call, h):
        bench = BENCHMARK[_asset(call['symbol'])]
        closes, bench_closes = closes_of(call['symbol']), closes_of(bench)
        return window(call['symbol'], call['at'], HORIZONS[h], closes, bench_closes, now,
                      why.get(call['symbol'], why.get(bench, '')))

    books = {}
    for name, entries in (('ours', ours_new), ('street', street_new)):
        books[name] = {'calls': len(entries), **_book({h: [(c, windows(c, h)) for c in entries] for h in HORIZONS})}
    books['street']['unmapped'] = unmapped
    versus = {}
    for h in HORIZONS:
        pairs = []
        for call in street_new:
            mine = _in_force(ours_all, call['symbol'], call['at'])
            win = windows(call, h)
            if mine is not None and win['status'] == 'scored':
                pairs.append((mark(mine['rating'], call['symbol'], win), mark(call['rating'], call['symbol'], win),
                              mine['rating'] == call['rating']))
        versus[h] = {'pairs': len(pairs), 'agree': sum(p[2] for p in pairs),
                     'ours': _group([p[0] for p in pairs], 0), 'street': _group([p[1] for p in pairs], 0)}
    used = [d for v in cache.values() if v for d, _ in v[-1:]]
    return {'as_of': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'prices_as_of': str(pd.Timestamp(max(used)).date()) if used else None,
            'horizons': list(HORIZONS), 'benchmarks': BENCHMARK, 'neutral_band_pct': NEUTRAL_BAND_PCT,
            'costs': {'stock_per_side_bps': _stock_cost_bps(),
                      'crypto_per_side_bps': CRYPTO_COST_BPS, 'uw_borrow_annual': BORROW},
            **books, 'vs_street': versus, 'bars_failed': [f'{k}: {v}' for k, v in why.items()][:20],
            'prices': dict(getattr(bars, 'counts', {})), 'basis': BASIS}


def _slim(doc: dict) -> dict:
    """The fields ``record`` reads from a stored rating; the thesis, cases and references are dropped as each row is
    read, so the whole table is never held parsed."""
    return {'symbol': doc['symbol'], 'rating': doc['rating'], 'at': doc['at'],
            'street': {'newest': (doc.get('street') or {}).get('newest')}}


def refresh(live_dir, bars: Callable | None = None, now: datetime | None = None) -> dict:
    """Score every rating in ``<live_dir>/desk.sqlite`` and write the record to ``<live_dir>/ratings_record.json``
    (whole, atomically), with prices from a fresh ``Prices`` unless ``bars`` is given. Returns the counts the veto job
    shows."""
    from lab.core import desk_db
    live_dir = Path(live_dir)
    con = desk_db.connect(live_dir / 'desk.sqlite')
    try:
        docs = [_slim(json.loads(doc)) for (doc,) in con.execute('SELECT doc FROM ratings ORDER BY at, id')]
    finally:
        con.close()
    rec = record(docs, bars or Prices(), now)
    tmp = live_dir / (FILE + '.tmp')
    tmp.write_text(json.dumps(rec, sort_keys=True), encoding='utf-8')
    os.replace(tmp, live_dir / FILE)
    return {'ours': rec['ours']['calls'], 'street': rec['street']['calls'], 'bars_failed': len(rec['bars_failed']),
            **rec['prices']}


def read(live_dir) -> dict:
    """The written record, or ``status: pending`` before the first run and ``status: error`` when it is unreadable."""
    try:
        text = (Path(live_dir) / FILE).read_text(encoding='utf-8')
    except FileNotFoundError:
        return {'status': 'pending', 'reason': 'not scored yet: the hourly veto job writes the record'}
    except OSError as e:
        return {'status': 'error', 'reason': f'{type(e).__name__}'}
    try:
        return {'status': 'ok', **json.loads(text)}
    except ValueError:
        return {'status': 'error', 'reason': 'the record is not JSON'}
