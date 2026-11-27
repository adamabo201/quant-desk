"""The demo-to-production gap, measured per fill, and the per-venue production-readiness report.

``record_fill(venue, env, symbol, side, price, qty, ts)`` stores one demo/paper/testnet fill next to the MAINNET
mid at the fill's time, with the slippage against that mid. Slippage is signed so that positive means the fill was
worse than mainnet (a buy above the mid, a sell below it): ``slippage`` is in price units and ``slippage_bp`` is
slippage / mid × 1e4. The mid comes from:
* ``quote``: the live mainnet quote, when the fill is at most ``FRESH_S`` old. Its time is the venue's quote time,
  except on a venue whose quotes carry none (``READ_TIME_VENUES``: Kalshi), where it is when we read it;
* ``bar_1m``: the open/close midpoint of the mainnet 1-minute bar that contains the fill, for older fills (up to
  ``MAX_LOOKBACK_MIN``);
* ``given``: a mid the caller passes (``mid=``), for example one it read when it placed the order.
The reference market is the same symbol on the same venue's mainnet (``REFERENCE``). Kalshi's demo perps have no
production market, so they use Coinbase spot, and their slippage then includes the perp basis. A mid more than 2×
away from the fill price is treated as a unit mismatch (``unit_mismatch``) and gets no slippage. The row is always
written; when the mid cannot be read it has ``mid_source='unavailable'``, and readiness counts that against coverage.

A mid whose time sits more than ``MID_MAX_AGE_S`` from the fill's, either way (quote 120 s, 1-minute bar 90 s, Kalshi
quote 120 s), is stale: the row keeps its slippage, but ``gap``, ``slippage_table`` and the v2 payloads
(``lab.marketdata.execution``) leave it out of every statistic and count it as ``stale_mid``.

Storage: ``fill_quality.sqlite`` in ``LAB_LIVE_DIR`` (in production, the volume next to the scanners database), in one
table ``fills``. A fill with an id is recorded once per (venue, env, fill_id). Each row may also carry what placed the
order (``alpha``) and, for an Alpaca stop, why that owner (``alpha_basis``: its split record, its client id, or why it
is ``unattributed``; ``lab.accounting.ledger.stop_alpha``), when the order was sent (``order_ts``, giving ``latency_ms`` to the
fill) and the fee the venue's fee model expected (``fee_model``, next to the reported ``fee``).

The order paths never call ``record_fill`` themselves: they call ``observe_fill``, which only puts the fill on a bounded
in-process queue and returns at once, without raising. One background thread records the queue. So a failing or slow
mainnet read (up to the 4 s request timeout per read) can never block, delay or retry an order, and it changes nothing
about what is ordered. ``LAB_FILL_RECORD=0`` stops the recording (orders are unaffected either way).

``slippage_table(db_path, since)`` summarises the record per venue (fills, stale mids, median/p90/mean slippage in bp, median mid age) and
``python -m lab.marketdata.fills slippage-table [--db PATH] [--since DATE] [--json]`` prints it as markdown. Both open the
record read-only (``mode=ro``) and never write it, so they are safe to run against the production volume.

``readiness(venue)`` reports the checklist in docs/architecture/venues.md: mainnet data, the fill record, data parity, fees,
a kill switch, limits and demo keys. ``ready`` means every check passes. Going live still needs the user's
decision (AGENTS.md), and this module has no switch for it.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sqlite3
import statistics
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from lab.marketdata import ROOT, bars, iso, now_ms, parse_ms, quote

DB = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'fill_quality.sqlite'
FRESH_S = 90                 # a fill this recent is compared with the live mainnet quote
MAX_LOOKBACK_MIN = 1000      # older fills than this (minutes) are past the 1-minute bars we fetch
UNIT_RATIO = 2.0             # |price / mid| beyond this (or below its inverse): a unit mismatch, not slippage
SIDES = ('buy', 'sell')

# demo/paper venue -> the marketdata venue whose mainnet prices it is measured against (same symbol)
REFERENCE = {'okx': 'okx', 'bybit': 'bybit', 'binance': 'binance', 'binanceusdm': 'binance', 'alpaca': 'alpaca',
             'kalshi': 'kalshi', 'coinbase': 'coinbase', 'kraken': 'kraken', 'hyperliquid': 'hyperliquid'}
# (venue, symbol) -> (reference venue, reference symbol), where the demo market has no mainnet twin
REFERENCE_SYMBOL = {('kalshi-perps', f'KX{c}PERP1'): ('coinbase', f'{c}/USD') for c in ('BTC', 'ETH', 'SOL', 'XRP', 'DOGE', 'LTC', 'LINK')}

# ``qty`` is in base units (coins, shares, Kalshi contracts) and may be NULL: a fill whose size the order path cannot
# convert (a perps fill without a known contract value) is recorded with its price and slippage but no size, never a
# guessed one. Records written before v3 had ``qty NOT NULL``; ``connect`` rebuilds such a table once (``_qty_nullable``).
SCHEMA = '''CREATE TABLE IF NOT EXISTS fills(
    id INTEGER PRIMARY KEY, venue TEXT NOT NULL, env TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
    price REAL NOT NULL, qty REAL, ts TEXT NOT NULL, fill_id TEXT, fee REAL,
    ref_venue TEXT, ref_symbol TEXT, mid REAL, bid REAL, ask REAL, mid_source TEXT, mid_ts TEXT,
    slippage REAL, slippage_bp REAL, recorded_at TEXT NOT NULL, error TEXT,
    UNIQUE(venue, env, fill_id))'''
# v2 columns (added in place to an existing table): what placed the order, when it was sent, and the modelled fee;
# then why a stop's ``alpha`` is what it is (review of #747, finding 3: ``lab.accounting.ledger.stop_alpha``'s basis)
EXTRA_COLUMNS = (('alpha', 'TEXT'), ('order_ts', 'TEXT'), ('latency_ms', 'REAL'), ('fee_model', 'REAL'), ('alpha_basis', 'TEXT'))


def _qty_not_null(con) -> bool:
    return any(r[1] == 'qty' and r[3] for r in con.execute('PRAGMA table_info(fills)'))


def _qty_nullable(con: sqlite3.Connection) -> None:
    """v3: rebuild a record whose ``qty`` is NOT NULL into the current schema, keeping every row, id and column. Runs
    under the write lock and re-checks there, so connections opening an old record at once rebuild it once."""
    if not _qty_not_null(con):
        return
    con.commit()
    con.execute('BEGIN IMMEDIATE')
    try:
        if _qty_not_null(con):
            cols = [r[1] for r in con.execute('PRAGMA table_info(fills)')]
            extra = ''.join(f', {c} {k}' for c, k in EXTRA_COLUMNS)
            con.execute(SCHEMA.replace('IF NOT EXISTS fills(', 'fills_v3(').replace('UNIQUE(', extra.lstrip(', ') + ', UNIQUE('))
            names = ', '.join(cols)
            con.execute(f'INSERT INTO fills_v3({names}) SELECT {names} FROM fills')
            con.execute('DROP TABLE fills')
            con.execute('ALTER TABLE fills_v3 RENAME TO fills')
        con.commit()
    except BaseException:
        con.rollback()
        raise


def connect(db: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db or DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute(SCHEMA)
    cols = {r[1] for r in con.execute('PRAGMA table_info(fills)')}
    for col, kind in EXTRA_COLUMNS:
        if col not in cols:
            try:
                con.execute(f'ALTER TABLE fills ADD COLUMN {col} {kind}')
            except sqlite3.OperationalError as e:  # another connection added it between our check and our ALTER
                if 'duplicate column' not in str(e).lower():
                    raise
    _qty_nullable(con)
    con.execute('CREATE INDEX IF NOT EXISTS fills_venue_ts ON fills(venue, env, ts)')
    return con


def reference(venue: str, symbol: str) -> tuple[str, str] | None:
    """The mainnet (venue, symbol) a demo fill on ``venue``/``symbol`` is measured against, or None."""
    if (venue, symbol) in REFERENCE_SYMBOL:
        return REFERENCE_SYMBOL[(venue, symbol)]
    ref = REFERENCE.get(venue)
    return (ref, symbol) if ref else None


def mainnet_mid(ref_venue: str, ref_symbol: str, ts: int, now: int | None = None) -> dict:
    """{'mid', 'bid', 'ask', 'source', 'ts'} of the reference market at ``ts`` (epoch ms)."""
    now = now or now_ms()
    age_s = (now - ts) / 1000
    if age_s <= FRESH_S:
        t = quote(ref_venue, ref_symbol)
        if t.mid is None:
            raise ValueError(f'{ref_venue} {ref_symbol}: no two-sided quote')
        when = (t.fetched or now) if ref_venue in READ_TIME_VENUES else t.time
        return {'mid': t.mid, 'bid': t.bid, 'ask': t.ask, 'source': 'quote', 'ts': iso(when)}
    minutes = int(age_s // 60) + 2
    if minutes > MAX_LOOKBACK_MIN:
        raise ValueError(f'fill is {minutes} minutes old; 1-minute bars reach back {MAX_LOOKBACK_MIN}')
    for b in bars(ref_venue, ref_symbol, '1m', minutes + 1):
        start = parse_ms(b.ts)
        if start is not None and start <= ts < start + 60_000:
            return {'mid': (b.open + b.close) / 2, 'bid': None, 'ask': None, 'source': 'bar_1m', 'ts': b.ts}
    raise ValueError(f'{ref_venue} {ref_symbol}: no 1-minute bar at {iso(ts)}')


def slippage(side: str, price: float, mid: float) -> tuple[float, float]:
    """(price units, bp): positive when the fill was worse than the mainnet mid."""
    diff = price - mid if side == 'buy' else mid - price
    return diff, diff / mid * 1e4


def record_fill(venue: str, env: str, symbol: str, side: str, price: float, qty: float, ts, *, fill_id: str | None = None,
                fee: float | None = None, mid: float | None = None, alpha: str | None = None, order_ts=None,
                fee_model: float | None = None, alpha_basis: str | None = None, db=None, con: sqlite3.Connection | None = None,
                now: int | None = None) -> dict:
    """Record one demo/paper/testnet fill with the mainnet mid at its time and the slippage against it (see the
    module doc). ``ts`` and ``order_ts`` are ISO times, epoch seconds or epoch ms. ``qty`` is in base units, or None
    when the caller does not know the size (stored as NULL; the slippage is still measured). Returns the stored row; a fill
    already recorded (same venue, env and ``fill_id``) is returned as stored, not re-read. Order paths use
    ``observe_fill``, never this function directly."""
    if env == 'live':
        raise ValueError('record_fill measures demo, paper and testnet fills against mainnet; env is not live')
    if side not in SIDES:
        raise ValueError(f'side is one of {SIDES}')
    if not price or price <= 0 or (qty is not None and (not qty or qty <= 0)):
        raise ValueError('price must be positive, and qty positive or None (size unknown)')
    ts_ms = parse_ms(ts)
    if ts_ms is None:
        raise ValueError(f'unreadable fill time {ts!r}')
    own = con is None
    con = con or connect(db)
    try:
        if fill_id is not None:
            row = con.execute('SELECT * FROM fills WHERE venue=? AND env=? AND fill_id=?', (venue, env, str(fill_id))).fetchone()
            if row:
                return dict(row)
        ref = reference(venue, symbol)
        sent = parse_ms(order_ts)
        rec = {'venue': venue, 'env': env, 'symbol': symbol, 'side': side, 'price': float(price), 'qty': None if qty is None else float(qty),
               'ts': iso(ts_ms), 'fill_id': None if fill_id is None else str(fill_id), 'fee': fee,
               'ref_venue': ref[0] if ref else None, 'ref_symbol': ref[1] if ref else None, 'mid': None, 'bid': None, 'ask': None,
               'mid_source': 'unavailable', 'mid_ts': None, 'slippage': None, 'slippage_bp': None,
               'recorded_at': iso(now or now_ms()), 'error': None, 'alpha': alpha, 'order_ts': iso(sent),
               'latency_ms': float(ts_ms - sent) if sent is not None and ts_ms >= sent else None,
               'fee_model': None if fee_model is None else float(fee_model), 'alpha_basis': alpha_basis}
        if mid is not None:
            rec.update(mid=float(mid), mid_source='given', mid_ts=rec['ts'])
        elif ref is None:
            rec['error'] = f'no mainnet reference for {venue} {symbol}'
        else:
            try:
                m = mainnet_mid(ref[0], ref[1], ts_ms, now)
                rec.update(mid=m['mid'], bid=m['bid'], ask=m['ask'], mid_source=m['source'], mid_ts=m['ts'])
            except Exception as e:
                rec['error'] = f'{type(e).__name__}: {e}'[:200]
        if rec['mid']:
            ratio = rec['price'] / rec['mid']
            if ratio > UNIT_RATIO or ratio < 1 / UNIT_RATIO:
                rec.update(mid_source='unit_mismatch', error=f'price/mid = {ratio:.3g}: different units, no slippage')
            else:
                rec['slippage'], rec['slippage_bp'] = slippage(side, rec['price'], rec['mid'])
        cols = ', '.join(rec)
        con.execute(f'INSERT OR IGNORE INTO fills({cols}) VALUES({", ".join("?" * len(rec))})', tuple(rec.values()))
        con.commit()
        return rec
    finally:
        if own:
            con.close()


# ------------------------------------------------------------------ observe-only hand-off from the order paths

RECORD_SWITCH = 'LAB_FILL_RECORD'   # 0 stops recording fills (orders are never affected either way)
QUEUE_MAX = 1000                    # fills waiting to be recorded; beyond this new ones are dropped (and counted)
OBSERVE_KEYS = ('fill_id', 'fee', 'mid', 'alpha', 'order_ts', 'fee_model', 'alpha_basis')
STATS = {'queued': 0, 'recorded': 0, 'errors': 0, 'meta_errors': 0, 'dropped': 0, 'last_error': None, 'last_recorded_at': None}
_queue: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def recording() -> bool:
    return os.environ.get(RECORD_SWITCH, '1') == '1'


def observe_fill(venue: str, env: str, symbol: str, side: str, price, qty, ts, *, meta=None, **kw) -> bool:
    """Hand one confirmed fill to the fill record without waiting for it: the fill goes on a bounded queue and a
    background thread calls ``record_fill`` (which reads the mainnet mid, network). ``meta`` is an optional callable,
    run on that thread, that returns more fields (``alpha``, ``order_ts``) for lookups the caller should not wait for.
    Returns whether the fill was queued. Never raises and never blocks: the caller is an order path."""
    try:
        if not recording():
            return False
        _ensure_worker()
        _queue.put_nowait(((venue, env, symbol, side, price, qty, ts), {k: v for k, v in kw.items() if k in OBSERVE_KEYS}, meta))
        STATS['queued'] += 1
        return True
    except Exception:  # queue.Full, a thread that cannot start, anything: the order path must not notice
        STATS['dropped'] += 1
        return False


def _ensure_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, name='fill-record', daemon=True)
            _worker.start()


def _work() -> None:
    while True:
        args, kw, meta = _queue.get()
        try:
            if meta is not None:
                try:  # a failed lookup costs the extra fields, not the fill
                    extra = meta() or {}
                except Exception as e:
                    extra = {}
                    STATS['meta_errors'] += 1
                    STATS['last_error'] = f'meta {type(e).__name__}: {e}'[:200]
                kw = {**{k: v for k, v in extra.items() if k in OBSERVE_KEYS and v is not None}, **kw}
            record_fill(*args, **kw)
            STATS['recorded'] += 1
            STATS['last_recorded_at'] = iso(now_ms())
        except Exception as e:
            STATS['errors'] += 1
            STATS['last_error'] = f'{type(e).__name__}: {e}'[:200]
        finally:
            _queue.task_done()


def drain(timeout: float = 10.0) -> bool:
    """Wait until every queued fill is recorded (tests, the CLI). True when the queue emptied in time."""
    end = time.monotonic() + timeout
    while _queue.unfinished_tasks:
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


def recent(venue: str, n: int = 50, env: str | None = None, db=None, con: sqlite3.Connection | None = None) -> list[dict]:
    """The venue's latest ``n`` recorded fills, newest first ([] before the record exists: a read never creates it)."""
    own = con is None
    if own and not Path(db or DB).exists():
        return []
    con = con or connect(db)
    try:
        q = 'SELECT * FROM fills WHERE venue=?' + (' AND env=?' if env else '') + ' ORDER BY ts DESC, id DESC LIMIT ?'
        return [dict(r) for r in con.execute(q, (venue, env, n) if env else (venue, n))]
    finally:
        if own:
            con.close()


# ------------------------------------------------------------------ mid age: a mid far from its fill is stale

# Mids read from mainnet after the fill ("quote": the live quote; "bar_1m": the 1-minute bar's open/close midpoint). A
# "given" mid is stamped with the fill's own time (record_fill), so its age is zero by construction and says nothing.
AGED_SOURCES = ('quote', 'bar_1m')
# The most a mid's time may sit from its fill's, in seconds, either way, before the mid is stale. A stale mid's
# slippage stays in the record but is left out of every statistic (gap, slippage_table, execution.quality) and
# counted as ``stale_mid``; execution.fill_fields serves its mid and slippage as null, with its age and the reason.
# record_fill reads a quote at most FRESH_S after the fill and picks the 1-minute bar that contains it, so its rows
# pass unless the venue stamped the quote with an old time (a ticker that stopped updating). (reference venue,
# source) pairs may set their own cap.
MID_MAX_AGE_S = {'quote': 120.0, 'bar_1m': 90.0}
MID_MAX_AGE_S_VENUE = {('kalshi', 'quote'): 120.0}
# Reference venues whose quotes carry no quote time, so a mid from them is as of when we read it. Kalshi's market
# ``updated_time`` tracks metadata and non-trading changes and is never a quote time (docs/product/ui-spec.md, #213).
READ_TIME_VENUES = frozenset({'kalshi'})


def _ref_venue(row: dict) -> str | None:
    return row.get('ref_venue') or row.get('venue')


def mid_stamp(row: dict) -> str | None:
    """When the row's mainnet mid was taken, as stored: ``mid_ts``, except for a quote from a ``READ_TIME_VENUES``
    market, whose mid is as of its read. Rows recorded before mainnet_mid stamped the read stored Kalshi's
    ``updated_time`` in ``mid_ts`` (a metadata time, often months before the read); the read came just after
    ``recorded_at`` (record_fill stamps the row, then reads), and newer rows store the read time itself, so the later
    of the two is the read for both."""
    mid_ts = row.get('mid_ts')
    if row.get('mid_source') == 'quote' and _ref_venue(row) in READ_TIME_VENUES:
        read, at = parse_ms(mid_ts), parse_ms(row.get('recorded_at'))
        if at is not None and (read is None or at > read):
            return row.get('recorded_at')
    return mid_ts


def mid_age_s(row: dict) -> float | None:
    """Seconds between the fill and its mainnet mid's time (``mid_stamp``), in either direction (a quote is read just
    after the fill, a 1-minute bar starts just before it); None for a mid whose time carries no age (see
    ``AGED_SOURCES``) or a row without the times."""
    if row.get('mid_source') not in AGED_SOURCES:
        return None
    ts, at = parse_ms(row.get('ts')), parse_ms(mid_stamp(row))
    return None if ts is None or at is None else abs(at - ts) / 1000


def max_mid_age_s(row: dict) -> float | None:
    """The cap on the row's mid age: its (reference venue, source) cap, else its source's; None for an unaged source."""
    source = row.get('mid_source')
    return MID_MAX_AGE_S_VENUE.get((_ref_venue(row), source), MID_MAX_AGE_S.get(source))


def mid_stale(row: dict) -> bool:
    """True when the row's mid sat further from the fill than its cap. A row with no known age is not stale."""
    age, cap = mid_age_s(row), max_mid_age_s(row)
    return age is not None and cap is not None and age > cap


def measured(row: dict) -> bool:
    """The row has a slippage against a mid that is not stale: it counts in the statistics."""
    return row.get('slippage_bp') is not None and not mid_stale(row)


def gap(rows: list[dict]) -> dict:
    """The demo-to-production gap over ``rows``: coverage and the slippage distribution. A fill whose slippage was
    measured against a stale mid (``mid_stale``) is left out of ``measured``, the coverage and every statistic, and
    counted in ``stale_mid``."""
    slipped = [r for r in rows if r.get('slippage_bp') is not None]
    measured_rows = [r for r in slipped if not mid_stale(r)]
    bps = sorted(r['slippage_bp'] for r in measured_rows)
    units = sorted(r['slippage'] for r in measured_rows)
    p90 = sorted(abs(x) for x in bps)[max(0, int(round(0.9 * len(bps))) - 1)] if bps else None
    return {'fills': len(rows), 'measured': len(measured_rows),
            'coverage': round(len(measured_rows) / len(rows), 3) if rows else None, 'stale_mid': len(slipped) - len(measured_rows),
            'median_bp': round(statistics.median(bps), 2) if bps else None, 'mean_bp': round(statistics.fmean(bps), 2) if bps else None,
            'p90_abs_bp': round(p90, 2) if p90 is not None else None,
            'median_price': round(statistics.median(units), 6) if units else None}


# ------------------------------------------------------------------ per-venue slippage table (read-only; issue #24)

TABLE_COLUMNS = (('venue', 'venue'), ('fills', 'fills'), ('n', 'n measured'), ('stale_mid', 'stale mid'), ('coverage', 'coverage'),
                 ('median_bp', 'median bp'), ('p90_abs_bp', 'p90 abs bp'), ('mean_bp', 'mean bp'),
                 ('median_mid_age_s', 'median mid age s'))


def _open_readonly(db_path: Path | str) -> sqlite3.Connection:
    """The fill record opened read-only (SQLite's ``mode=ro``): any write through it raises, and it creates nothing,
    not even a missing file. ``connect`` is not used: it creates the table and indexes and may rebuild the schema."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f'no fill record at {path}')
    con = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def slippage_table(db_path: Path | str | None = None, since=None, venues=()) -> list[dict]:
    """Per venue, how far the demo/paper fills sat from the mainnet mid: one dict per venue, sorted by name.

    Reads ``db_path`` (default ``DB``) read-only; it never writes it, and a missing file raises ``FileNotFoundError``.
    ``since`` keeps fills at or after that time (ISO date or time, epoch seconds or ms; UTC when no zone is given).
    ``venues`` names venues to list even when they have no fills in the window (zeros and Nones).

    Keys: ``fills`` (rows), ``n`` (fills with a measured slippage against a mid that is not stale, the sample behind
    the statistics), ``stale_mid`` (fills whose slippage was measured against a stale mid, ``MID_MAX_AGE_S``: left out
    of n and every statistic), ``coverage`` (n / fills), ``median_bp``, ``mean_bp`` and ``p90_abs_bp`` (``gap``'s
    figures, positive = worse than the mid; None when ``n`` is 0), ``median_price`` (``gap``'s median in price units,
    for Kalshi's ±1¢ judgement) and ``median_mid_age_s`` over the n (None when none has a mid with a time:
    ``mid_age_n`` counts those that do)."""
    floor = ''
    if since is not None:
        since_ms = parse_ms(since)
        if since_ms is None:
            raise ValueError(f'unreadable since {since!r}: use an ISO date or time, or epoch seconds')
        floor = iso(since_ms) or ''
    con = _open_readonly(db_path or DB)
    try:
        rows = [dict(r) for r in con.execute('SELECT venue, ts, ref_venue, mid_source, mid_ts, recorded_at, slippage, slippage_bp '
                                             'FROM fills WHERE ts >= ? ORDER BY venue, ts, id', (floor,))]
    finally:
        con.close()
    by_venue: dict[str, list[dict]] = {v: [] for v in venues}
    for r in rows:
        by_venue.setdefault(r['venue'], []).append(r)
    table = []
    for venue in sorted(by_venue):
        vrows = by_venue[venue]
        g = gap(vrows)
        ages = [a for a in (mid_age_s(r) for r in vrows if measured(r)) if a is not None]
        table.append({'venue': venue, 'fills': g['fills'], 'n': g['measured'], 'stale_mid': g['stale_mid'], 'coverage': g['coverage'],
                      'median_bp': g['median_bp'], 'p90_abs_bp': g['p90_abs_bp'], 'mean_bp': g['mean_bp'],
                      'median_price': g['median_price'], 'median_mid_age_s': round(statistics.median(ages), 1) if ages else None,
                      'mid_age_n': len(ages)})
    return table


def slippage_markdown(table: list[dict], since=None) -> str:
    """The ``slippage_table`` rows as a markdown table, ready for docs/architecture/venues.md, with a note on how to read it."""
    def cell(key: str, v) -> str:
        if v is None:
            return '—'
        if key == 'coverage':
            return f'{v:.0%}'
        if key == 'median_mid_age_s':
            return f'{v:.1f}'
        return str(v) if key in ('venue', 'fills', 'n', 'stale_mid') else f'{v:.2f}'
    head = [name for _, name in TABLE_COLUMNS]
    lines = ['| ' + ' | '.join(head) + ' |', '|' + '|'.join('---' if i == 0 else '---:' for i in range(len(head))) + '|']
    for r in table:
        lines.append('| ' + ' | '.join(cell(k, r.get(k)) for k, _ in TABLE_COLUMNS) + ' |')
    if not table:
        lines.append('| — |' + ' — |' * (len(head) - 1))
    window = f' Fills since {iso(parse_ms(since)) or since}.' if since is not None else ''
    caps = ', '.join(f'{k} {v:g} s' for k, v in MID_MAX_AGE_S.items())
    lines += ['', '_Slippage is signed: positive means the fill was worse than the mainnet mid. n counts the fills with a '
                  'measured slippage, and the statistics are over those. Mid age is the gap in seconds between the fill and the '
                  "mid's time, for mids read from mainnet (quote, 1-minute bar); a fill whose mid sat further from it than "
                  f'its cap ({caps}) counts as stale mid, not in n. Kalshi parity is judged in price (1¢), see '
                  f'`--json` median_price.{window}_']
    return '\n'.join(lines)


# ------------------------------------------------------------------ production readiness

READY_FILLS = 20            # measured fills needed before data parity is judged
PARITY_MAX_BP = 10.0        # |median slippage| a venue may show and still count as at parity with mainnet
PARITY_MAX_PRICE = {'kalshi': 0.01}  # Kalshi prices are dollars per contract: judge the median in price (1¢)
FEES_MAX_AGE_DAYS = 120


def _perps_on(vid: str, value: str | None) -> bool:
    """The demo perps job (lab.trading.perps) sends orders to ``vid`` only with its switch at 1, LAB_LIVE_EXECUTE=1, the hedge
    job on (KALSHI_HEDGE, default 1), PERPS_VENUE naming it (default okx) and no Kalshi-perps rollback."""
    env = os.environ
    return (value == '1' and env.get('LAB_LIVE_EXECUTE') == '1' and env.get('KALSHI_HEDGE', '1') == '1'
            and (env.get('PERPS_VENUE') or 'okx').strip().lower() == vid and env.get('KALSHI_PERPS_TRADE', '0') != '1')


def _kalshi_perps_on(value: str | None) -> bool:
    """Kalshi demo perps orders: the retired venue's flatten (``KALSHI_PERPS_UNWIND``, default 1) or, under the
    ``KALSHI_PERPS_TRADE=1`` rollback, the old hedge (``KALSHI_HEDGE``, default 1); LAB_LIVE_EXECUTE=1 either way."""
    env = os.environ
    if env.get('LAB_LIVE_EXECUTE') != '1':
        return False
    if env.get('KALSHI_PERPS_TRADE', '0') == '1':
        return env.get('KALSHI_HEDGE', '1') == '1'
    return (value or '1') == '1'


# The environment variable that stops a venue's order flow, and what reading it means. A venue without one has no
# order path (Binance is wired as an adapter only).
KILL_SWITCH = {
    'okx': ('OKX_PERPS_TRADE', 'perps orders are sent only when it is 1 (default 0), with LAB_LIVE_EXECUTE=1 and PERPS_VENUE=okx',
            lambda v: _perps_on('okx', v)),
    'bybit': ('BYBIT_PERPS_TRADE', 'perps orders are sent only when it is 1 (default 0), with LAB_LIVE_EXECUTE=1 and PERPS_VENUE=bybit',
              lambda v: _perps_on('bybit', v)),
    'alpaca': ('LAB_LIVE_EXECUTE', 'orders are sent only when it is 1', lambda v: v == '1'),
    'kalshi': ('KALSHI_DEMO_TRADING', 'orders stop unless it is 1 (default 1)', lambda v: (v or '1') == '1'),
    'kalshi-perps': ('KALSHI_PERPS_UNWIND', 'the retired venue\'s flatten orders stop unless it is 1 (default 1; LAB_LIVE_EXECUTE '
                     'must be 1 too; KALSHI_HEDGE does not stop it); under the KALSHI_PERPS_TRADE=1 rollback, KALSHI_HEDGE stops the hedge',
                     _kalshi_perps_on),
}
READINESS_VENUES = ('okx', 'bybit', 'binance', 'alpaca', 'kalshi', 'kalshi-perps')
# The v2 terminal's four readiness checks (plus prod_keys, always the user's) as groups of this module's seven. Every
# check here belongs to exactly one group, so "every v2 check but prod_keys passes" is the same statement as
# ``readiness()['ready']``: one definition of ready (lab.marketdata.execution builds its checks from this).
V2_CHECKS = {'data_parity': ('mainnet_data', 'data_parity', 'fees_known'), 'fill_record': ('fill_record', 'demo_keys'),
             'kill_switch': ('kill_switch',), 'limits': ('limits',)}


def _limits(venue: str) -> dict | None:
    """The risk limits the venue's order code enforces, read from that code; None when it has none."""
    if venue == 'alpaca':
        from lab.trading import live
        return live.plan_limits()
    if venue == 'kalshi':
        from lab.predmarkets import kalshi_trader as kt
        return {'per_order': kt.MAX_ORDER, 'per_event': kt.MAX_EVENT, 'open': kt.MAX_OPEN, 'kelly': kt.KELLY}
    if venue == 'kalshi-perps':
        from lab.predmarkets import kalshi_perps
        return kalshi_perps.limits()
    if venue in ('okx', 'bybit'):  # one perps job (lab.trading.perps), on whichever venue PERPS_VENUE names
        from lab.trading import perps
        return {**perps.limits(), 'budget_usd': perps.budget_setting(), 'leverage': perps.leverage_setting()}
    return None


def _fees(venue: str) -> tuple[date, str] | None:
    """(as of, schedule) of the venue adapter's fee model (lab.venues), without building a client."""
    if venue in ('okx', 'bybit', 'binance', 'binanceusdm'):
        from lab.venues import ccxt_venue
        spec = ccxt_venue.EXCHANGES.get(venue)
        if not spec:
            return None
        fees = ', '.join(f'{k} {m:g}/{t:g} bp' for k, (m, t) in spec['fees'].items())
        return ccxt_venue.FEES_AS_OF, f'{fees} maker/taker ({spec.get("fee_source", "")})'
    if venue == 'alpaca':
        from lab.venues import alpaca
        return alpaca.FEES_AS_OF, f'crypto {alpaca.CRYPTO_FEES[0]:g}/{alpaca.CRYPTO_FEES[1]:g} bp maker/taker; stocks $0'
    if venue in ('kalshi', 'kalshi-perps'):
        from lab.predmarkets import kalshi_account
        from lab.venues import kalshi
        if venue == 'kalshi':
            return kalshi.FEES_AS_OF, f'taker ceil({kalshi_account.TAKER_RATE}·C·P·(1−P))'
        return kalshi.PERPS_FEES_AS_OF, 'perps 2/12 bp maker/taker'
    return None


def readiness(venue: str, n: int = 50, check_data: bool = False, db=None, today: date | None = None) -> dict:
    """The production-readiness checklist of ``venue`` (docs/architecture/venues.md) over its last ``n`` recorded fills.
    ``check_data`` also reads one live mainnet quote (network)."""
    from lab.venues import CREDENTIALS, missing_credentials
    if venue not in CREDENTIALS:
        raise KeyError(f'unknown venue {venue!r}; known: {", ".join(CREDENTIALS)}')
    today = today or date.today()
    env = CREDENTIALS[venue][0]
    checks = []

    def check(name, ok, detail):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})

    # 1. mainnet public data
    sample = {'okx': 'BTC/USDT:USDT', 'bybit': 'BTC/USDT:USDT', 'binance': 'BTC/USDT', 'alpaca': 'BTC/USD',
              'kalshi': None, 'kalshi-perps': 'KXBTCPERP1'}.get(venue)
    ref = reference(venue, sample) if sample else ((REFERENCE.get(venue), None) if REFERENCE.get(venue) else None)
    if not ref:
        check('mainnet_data', False, 'no mainnet reference market is mapped')
    elif check_data and ref[1]:
        try:
            t = quote(*ref)
            age = (now_ms() - (t.time or 0)) / 1000
            check('mainnet_data', t.mid is not None and age < 120, f'{ref[0]} {ref[1]}: mid {t.mid}, {age:.0f} s old')
        except Exception as e:
            check('mainnet_data', False, f'{ref[0]} {ref[1]}: {type(e).__name__}: {e}'[:200])
    else:
        check('mainnet_data', True, f'mainnet {ref[0]}' + (f' {ref[1]}' if ref[1] else ' (same ticker)') + ' (not read now)')

    # 2-3. fill record and data parity over the last n fills
    rows = recent(venue, n, db=db)
    g = gap(rows)
    check('fill_record', g['measured'] >= READY_FILLS,
          f"{g['measured']} of the last {g['fills']} fills have a fresh mainnet mid (need {READY_FILLS})"
          + (f"; {g['stale_mid']} more have a stale one, not counted" if g['stale_mid'] else ''))
    if g['measured'] < READY_FILLS:
        check('data_parity', False, 'not measured yet')
    elif venue in PARITY_MAX_PRICE:
        limit = PARITY_MAX_PRICE[venue]
        check('data_parity', abs(g['median_price']) <= limit,
              f"median slippage {g['median_price']:+.4f} per contract (limit ±{limit}), p90 |{g['p90_abs_bp']}| bp")
    else:
        check('data_parity', abs(g['median_bp']) <= PARITY_MAX_BP,
              f"median slippage {g['median_bp']:+.2f} bp (limit ±{PARITY_MAX_BP:g}), p90 |{g['p90_abs_bp']}| bp, mean {g['mean_bp']:+.2f} bp")

    # 4. fees
    fees = _fees(venue)
    if not fees:
        check('fees_known', False, 'no fee schedule in the venue adapter')
    else:
        age = (today - fees[0]).days
        stale = fees[0] + timedelta(days=FEES_MAX_AGE_DAYS + 1)
        check('fees_known', age <= FEES_MAX_AGE_DAYS,
              f"{fees[1]}, as of {fees[0]} ({age} days; stale from {stale}: re-read the venue's published fee page and "
              "move the adapter's FEES_AS_OF)")

    # 5. kill switch
    ks = KILL_SWITCH.get(venue)
    if not ks:
        check('kill_switch', False, 'none: this venue has no production order path yet')
    else:
        name, meaning, on = ks
        check('kill_switch', True, f"{name}: {meaning}; orders {'on' if on(os.environ.get(name)) else 'off'} in this environment")

    # 6. limits
    try:
        lim = _limits(venue)
    except Exception as e:
        lim, why = None, f'{type(e).__name__}: {e}'[:120]
    else:
        why = 'none set in code'
    check('limits', bool(lim), ', '.join(f'{k} {v}' for k, v in lim.items()) if lim else why)

    # 7. demo keys (never live ones: production-money keys are not handled here, AGENTS.md)
    names = CREDENTIALS[venue][1]
    missing = missing_credentials(venue)
    check('demo_keys', bool(names) and not missing,
          ('set' if not missing else 'missing: ' + ', '.join(missing)) + f' ({env}; this environment only)' if names else 'public data only')

    return {'venue': venue, 'env': env, 'ready': all(c['ok'] for c in checks), 'checks': checks, 'gap': g,
            'go_live': "the user's decision, per venue, after a strategy clears the gate (AGENTS.md); nothing here switches it"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m lab.marketdata.fills', description='Fill-quality record, read-only.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    t = sub.add_parser('slippage-table', help='per-venue slippage against the mainnet mid, from the fill record')
    t.add_argument('--db', help=f'fill_quality.sqlite (default {DB})')
    t.add_argument('--since', help='only fills at or after this time (ISO date or time, or epoch seconds)')
    t.add_argument('--venue', action='append', default=[], help='list this venue even with no fills (repeatable)')
    t.add_argument('--json', action='store_true', help='print the rows as JSON instead of markdown')
    a = ap.parse_args(argv)
    try:
        table = slippage_table(a.db, a.since, a.venue)
    except (FileNotFoundError, ValueError, sqlite3.Error) as e:
        print(f'slippage-table: {e}', file=sys.stderr)
        return 2
    print(json.dumps(table, indent=1) if a.json else slippage_markdown(table, a.since))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
