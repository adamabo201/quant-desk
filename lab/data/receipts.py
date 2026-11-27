"""Source receipts for the daily loaders in ``lab.data.loaders`` (#371, first slice).

A receipt says which data a load actually used: the request, the provider, feed and venue that answered (the
fallback when there was one), the canonical symbol and quote currency next to the source's, the hash of every raw
response page, the normalized output's hash and coverage, the cache (served or not, its real age, its provenance),
the adjustment inputs and every transformation between the raw pages and the returned frame.

Scope: ``data.bars`` loads served by Yahoo (US listings and ``^`` indices) and its Alpaca IEX fallback, and by
Binance spot USDT klines and its Alpaca crypto fallback, including cache hits and the stale-cache fallback; plus one
``panel`` receipt per ``data.panel`` call (calendar alignment and the cells ``_clean`` imputed). ``cboe:`` histories
and ``data.funding`` get none yet (funding labels its source, Binance or its OKX fallback, on the series and in the
trial record instead, #359).

Receipts never change data. Every hook in ``lab.data.loaders`` is an observer: it reads what the loader already built and
hands back what it was given. Each hook is a guarded wrapper (``_guard``): anything its steps raise, ``enabled()``,
the clock, the JSON encoding and the file writes included, is caught and logged, so a receipt problem can neither
change nor stop a load. ``LAB_DATA_RECEIPTS=0`` turns them off (the test suite defaults to off: tests/__init__.py).

Storage, under ``<lab.data.loaders.CACHE>/receipts``, with declared bounds:

* ``receipts.jsonl``: one JSON object per line, append-only; no entry is ever edited. When the next line would take
  it past ``LOG_SEGMENT_BYTES`` the file is renamed whole, never over an existing file, to
  ``receipts-<utc>-<pid>-<nn>.jsonl``, and only the newest ``LOG_SEGMENTS_KEPT`` renamed segments are kept (the oldest
  is deleted). On disk: at most ``(LOG_SEGMENTS_KEPT + 1) * LOG_SEGMENT_BYTES`` (256 MiB). One receipt is at most
  ``MAX_RECEIPT_BYTES``: past it, its date lists are dropped first (the counts stay). Appends and rotations hold
  ``_LOCK`` (threads) and an exclusive ``flock`` on ``receipts.lock`` (processes sharing the cache, e.g. the service
  and a local run), so two processes never rotate the same file. On a filesystem without flock (not the case on the
  Mac; the production volume is untested here) appends go on under ``_LOCK`` alone, and a rotation that loses a race to
  another process drops its own second name for the file and appends to the new log, and ``read`` reads a file with
  two names once. ``read`` returns the newest ``READ_LIMIT`` matches unless the caller passes ``limit=None``.
* ``raw/<sha256>.json.gz``: the response bodies of the pages a load used, content-addressed. At most
  ``RAW_MAX_BYTES`` (96 MiB): the least recently used bodies are deleted first, never those of the load just written.
  Page hashes outlive the bodies; ``raw_page`` returns None once a body was pruned.
* ``current/<cache file>.json``: which receipt wrote each cache parquet (by output sha256), written once that receipt
  is in the log and replaced on each fetch. It is an index, not evidence. A cache without one, or whose content no
  longer matches it (caches from before receipts, copies, a crash between the parquet and the index), has provenance
  ``unknown``: never certified, never guessed from the symbol. The index can outlive its receipt in the rotated log:
  ``provenance`` then says ``receipt_rotated``. A receipt's own ``cache.provenance`` is the index at load time.
* In memory only: ``loaded(close)`` names the receipts behind a close panel ``data.panel`` returned in this process
  (the panel receipt and, per symbol, the bars receipt of the frame it used: id, output hash, source, vintage, raw
  pages), for that very frame object while it lives (#778). Unlike the index, a later refetch cannot change it.

Retention in production (#390 review; synthetic pages of production's shape, measured, not read from production): the
hourly ``preview`` job (terminal/service.py CADENCE) plans every live sleeve, and each calls
``data.panel(..., refresh=True)`` (lab/trading/live.py ``_plan``, lab/trading/live_crypto.py ``_plan_crypto``): 51 refetches and 4 panel receipts an hour
for today's four sleeves (6 + 11 ETFs, 2 + 32 coins), about 300 KB of receipts (Yahoo ~9 KB each with its dividend
list, Binance ~4 KB, panel ~3 KB) and 3.9 MB of new gzip raw pages (a 1.04 MB Yahoo page is ~455 KB). With the
daily open and crypto sessions that is ~25 such passes, ~7.5 MB of receipts a day, so the 256 MiB log keeps the last
34 to 36 days (31 full 8 MiB segments right after a rotation, 32 just before) and the 96 MiB raw store the last ~26
hours. Per-row adjustment inputs (``adjustment_inputs``) therefore last about a day; after that a receipt still has
the factor's hash, range and newest inferred steps and every dividend and split the provider reported (newest 400
each). More sleeves or symbols shorten both horizons in proportion. Disk: at most 352 MiB plus one small index file
per cache parquet, on the service volume (receipts sit under the cache, which lab/core/backup.py does not back up).

Recovery: a torn last line (a crash mid-append) is sealed with a newline by the next append and comes back from
``read`` as an ``unreadable`` entry; nothing is repaired, rewritten or silently dropped. Temporary files get a name no
other write holds (pid, thread, counter, random token; created exclusively) and are renamed over their target;
one a crash leaves behind in ``raw`` is deleted after an hour.
"""
from __future__ import annotations

import collections
import contextvars
import errno
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
import gzip
import hashlib
import itertools
import json
import logging
import math
import os
import re
import secrets
import threading
import time
import weakref
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

SCHEMA = 'lab.data.receipt/1'
FRAME_HASH = 'lab.data.frame/1'     # column names + dates (int64 ns) + float64 values, NaN canonical; dtypes listed apart
LOG = 'receipts.jsonl'
LOG_SEGMENT_BYTES = 8 * 2 ** 20
LOG_SEGMENTS_KEPT = 31            # the log's bound: (31 + 1) x 8 MiB = 256 MiB, ~34 days in production (module doc)
RAW_MAX_BYTES = 96 * 2 ** 20      # retained raw page bodies
MAX_RECEIPT_BYTES = 256 * 2 ** 10
READ_LIMIT = 1000                 # read()'s default: the newest 1000 matches; limit=None reads the whole log
LOCK_FILE = 'receipts.lock'       # flock'd around every append and rotation, across processes
LOCK_WAIT_SECONDS = 2.0           # an append waits at most this long for another process's append
TMP_SUFFIX = '.tmp'                # temporary files (a unique name each, see _tmp)
LISTED = 20                       # dates listed per case; the counts are always complete
EVENTS_LISTED = 400               # corporate actions listed per receipt (the newest)
FACTOR_STEP = 1e-5                # relative change in adjclose/close counted as an inferred adjustment step
NYSE_FROM, NYSE_TO = '2025-01-01', '2027-12-31'   # lab.calendars.nyse's coverage (FIRST_YEAR..LAST_YEAR)
EQUITY_DAYS, UTC_DAYS = 'exchange days (America/New_York)', 'UTC days'

# Each route, from the code and the providers' documentation. The entitlement keeps three questions apart: is the
# endpoint documented, has this account's access been verified, may the data be used or redistributed. Unknown stays
# unknown; nothing here implies a purchase or a connection.
SOURCES = {
    'yahoo': {'provider': 'yahoo', 'endpoint': 'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}',
              'feed': 'chart 1d (consolidated)', 'venue': 'US listing (exchange in the response meta)',
              'calendar': EQUITY_DAYS, 'quote_basis': 'the response meta.currency',
              'entitlement': {'endpoint': 'no official documentation (unofficial public endpoint)',
                              'account_access': 'not applicable (no key sent)', 'data_rights': 'unknown'}},
    'alpaca-sip': {'provider': 'alpaca', 'endpoint': 'https://data.alpaca.markets/v2/stocks/bars',
                   'feed': 'sip, adjustment=all, end 15 min back', 'venue': 'consolidated tape (SIP)',
                   'calendar': EQUITY_DAYS, 'quote_basis': 'assumed USD: the response carries no currency field',
                   'entitlement': {'endpoint': 'documented',
                                   'account_access': 'unverified (keys sent; the entitlement is not read)',
                                   'data_rights': 'unknown'}},
    'alpaca-iex': {'provider': 'alpaca', 'endpoint': 'https://data.alpaca.markets/v2/stocks/bars',
                   'feed': 'iex, adjustment=all', 'venue': 'IEX (one exchange, not the consolidated tape)',
                   'calendar': EQUITY_DAYS, 'quote_basis': 'assumed USD: the response carries no currency field',
                   'entitlement': {'endpoint': 'documented',
                                   'account_access': 'unverified (keys sent; the entitlement is not read)',
                                   'data_rights': 'unknown'}},
    'binance': {'provider': 'binance', 'endpoint': 'https://api.binance.com/api/v3/klines',
                'feed': 'spot klines 1d', 'venue': 'Binance spot', 'calendar': UTC_DAYS,
                'quote_basis': 'the requested pair (klines carry no currency field)',
                'entitlement': {'endpoint': 'documented public', 'account_access': 'not applicable (no key sent)',
                                'data_rights': 'unknown'}},
    'binance-vision': {'provider': 'binance', 'endpoint': 'https://data-api.binance.vision/api/v3/klines',
                       'feed': 'spot klines 1d (public market-data mirror)', 'venue': 'Binance spot',
                       'calendar': UTC_DAYS, 'quote_basis': 'the requested pair (klines carry no currency field)',
                       'entitlement': {'endpoint': 'documented public', 'account_access': 'not applicable (no key sent)',
                                       'data_rights': 'unknown'}},
    'alpaca-crypto': {'provider': 'alpaca', 'endpoint': 'https://data.alpaca.markets/v1beta3/crypto/us/bars',
                      'feed': 'crypto/us 1Day', 'venue': 'Alpaca crypto (US)', 'calendar': UTC_DAYS,
                      'quote_basis': 'the requested symbol',
                      'entitlement': {'endpoint': 'documented', 'account_access': 'not applicable (no key sent)',
                                      'data_rights': 'unknown'}},
}
NO_IMPUTATION = {'step': 'imputation', 'rule': 'none at load; data.panel fills interior gaps (its panel receipt '
                                               'lists the cells)'}
# What each route does between its raw pages and the returned frame (lab.data.loaders._binance/_alpaca/_alpaca_crypto; the
# Yahoo steps are observed per load, with counts).
TRANSFORMS = {
    'binance': [{'step': 'timestamps', 'rule': 'kline open time (ms, UTC) -> UTC date'},
                {'step': 'columns', 'rule': 'the first six kline fields as float; quote volume, trades and taker '
                                            'volumes dropped; duplicate dates kept as served'}],
    'binance-vision': [{'step': 'timestamps', 'rule': 'kline open time (ms, UTC) -> UTC date'},
                       {'step': 'columns', 'rule': 'the first six kline fields as float; quote volume, trades and '
                                                   'taker volumes dropped; duplicate dates kept as served'}],
    **dict.fromkeys(('alpaca-sip', 'alpaca-iex'), [
        {'step': 'timestamps', 'rule': 'bar time (UTC) -> America/New_York calendar date'},
        {'step': 'provider_adjustment', 'rule': 'adjustment=all applied by Alpaca; its inputs are not returned'},
        {'step': 'columns', 'rule': 'o/h/l/c/v as float; vw and n dropped; duplicate dates kept as served'}]),
    'alpaca-crypto': [{'step': 'timestamps', 'rule': 'bar time (UTC) -> UTC date'},
                      {'step': 'columns', 'rule': 'o/h/l/c/v as float; vw and n dropped; duplicate dates kept as '
                                                  'served'}],
}
ADJUSTMENT = {**dict.fromkeys(('alpaca-sip', 'alpaca-iex'),
                              {'method': 'provider-side adjustment=all; its inputs are not returned'}),
              'binance': {'method': 'none (crypto spot)'}, 'binance-vision': {'method': 'none (crypto spot)'},
              'alpaca-crypto': {'method': 'none (crypto spot)'}}
QUOTES = ('FDUSD', 'USDT', 'USDC', 'BUSD', 'USD')

log = logging.getLogger(__name__)
_CURRENT: contextvars.ContextVar = contextvars.ContextVar('lab_data_receipt', default=None)
_LOCK = threading.Lock()   # the log's appends and rotations within this process
# id(frame) -> (weak reference to the frame, receipt id, output sha256, _load_facts) for each frame a bars receipt in
# the log returned: data.panel's receipt links the very frame it was handed, without hashing it again. Entries go with
# frames.
_FRAMES: dict = {}
# id(close panel) -> (weak reference to it, {'panel': receipt id, 'bars': {symbol: _load_facts}}) for each close frame
# data.panel returned once its panel receipt was in the log (``loaded``, #778). Entries go with the frames.
_PANELS: dict = {}
_TMP = itertools.count()   # with the pid, the thread and a random token: one temporary file name per write
_PER_NS = {'s': 10 ** 9, 'ms': 10 ** 6, 'us': 10 ** 3, 'ns': 1}
_I8 = np.iinfo(np.int64)
DAY_NS = 86_400 * 10 ** 9


def enabled() -> bool:
    return os.environ.get('LAB_DATA_RECEIPTS', '1') != '0'


def _guard(what: str, fn, *args):
    """Run one receipt step for a hook. Any error it raises is logged and swallowed and None is returned, so a receipt
    can neither change nor stop a load. Every hook ``lab.data.loaders`` calls is a thin wrapper around this (see the hooks)."""
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - a receipt must never fail the load
        try:
            _warn(what)
        except Exception:  # noqa: BLE001 - not even through its warning
            pass
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def _new_id(prefix: str) -> str:
    return f'{prefix}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}Z-{secrets.token_hex(5)}'


def _code_commit() -> str:
    # DESK_COMMIT_SHA directly, not lab.core.build_info: the price path's import closure is pinned by research studies
    # (lab/research/studies/consensus.py DATA_LAZY). The image bakes it in, so the transitional fallback is not needed here.
    sha = os.environ.get('DESK_COMMIT_SHA', '').strip()
    return sha if re.fullmatch(r'[0-9a-f]{7,40}', sha) else 'unknown'


def _warn(what: str) -> None:
    log.warning('data receipt: %s failed; the load itself is unaffected', what, exc_info=True)


def _day(ts) -> str:
    return pd.Timestamp(ts).strftime('%Y-%m-%d')


def _dates(index, n: int = LISTED) -> list[str]:
    if not len(index):
        return []
    return pd.DatetimeIndex(index[:n]).strftime('%Y-%m-%d').tolist()


def _ns_dates(ns: np.ndarray, n: int = LISTED) -> list[str]:
    return _dates(pd.DatetimeIndex(np.asarray(ns[:n], dtype='<i8').view('datetime64[ns]')), n)


def _ns(index) -> np.ndarray:
    """A DatetimeIndex as int64 nanoseconds, equal to ``as_unit('ns').asi8`` (a Yahoo frame is in seconds, its parquet
    read back in milliseconds) without that call's per-element checks; out of range, it defers to it (and its error)."""
    idx = pd.DatetimeIndex(index)
    a = idx.asi8
    per = _PER_NS.get(getattr(idx, 'unit', None))
    if per == 1:
        return a
    nat = a == _I8.min
    if per is None or (np.abs(a[~nat]) > _I8.max // per).any():
        return idx.as_unit('ns').asi8
    out = a * per
    out[nat] = _I8.min
    return out


def _num(x):
    x = float(x)
    return x if math.isfinite(x) else str(x)


def _error(exc: BaseException) -> str:
    return f'{type(exc).__name__}: {str(exc)[:300]}'


def _quote(instrument: str) -> str | None:
    if '/' in instrument:
        return instrument.split('/', 1)[1]
    return next((q for q in QUOTES if instrument.endswith(q)), None)


# ------------------------------------------------------------------ hashing and frame facts

def _values(s: pd.Series) -> np.ndarray:
    a = np.array(s.to_numpy(dtype='float64', na_value=np.nan), dtype='<f8')
    a[np.isnan(a)] = np.nan   # one NaN bit pattern
    return a


def frame_sha256(df: pd.DataFrame) -> str:
    """Hash of a frame's values as returned (``FRAME_HASH``): column names, dates and float64 values. The same
    values read back from parquet hash the same; the dtypes are recorded next to it, not in it."""
    h = hashlib.sha256(json.dumps({'encoding': FRAME_HASH, 'columns': [str(c) for c in df.columns],
                                   'index_name': str(df.index.name), 'rows': len(df)}, sort_keys=True).encode())
    h.update(np.ascontiguousarray(_ns(df.index), dtype='<i8').tobytes())
    for c in df.columns:
        try:
            h.update(_values(df[c]).tobytes())
        except (TypeError, ValueError):
            h.update(pd.util.hash_pandas_object(df[c], index=False).to_numpy().tobytes())
    return h.hexdigest()


def _frame_facts(df: pd.DataFrame, sha: str, calendar: str) -> tuple[dict, dict]:
    idx = pd.DatetimeIndex(df.index)
    dup = idx.duplicated(keep='first')
    output = {'sha256': sha, 'hash': FRAME_HASH, 'rows': len(df), 'columns': [str(c) for c in df.columns],
              'dtypes': {str(c): str(t) for c, t in df.dtypes.items()}, 'index_dtype': str(idx.dtype)}
    cov = {'calendar': calendar, 'rows': len(df), 'first': _day(idx.min()) if len(idx) else None,
           'last': _day(idx.max()) if len(idx) else None, 'sorted': bool(idx.is_monotonic_increasing),
           'duplicate_dates': int(dup.sum()), 'duplicate_dates_listed': _dates(idx[dup]),
           'nan_cells': {str(c): int(n) for c, n in df.isna().sum().items() if n}}
    days = idx if cov['sorted'] and not cov['duplicate_dates'] else pd.DatetimeIndex(idx.unique()).sort_values()
    ns = _ns(days)
    if len(days) > 1:
        cov['largest_gap_days'] = int(np.diff(ns).max() // DAY_NS)
    if len(days) and calendar == UTC_DAYS:
        span = np.arange(ns[0], ns[-1] + 1, DAY_NS)   # every UTC day from the first to the last row
        missing = _minus(span, ns)
        cov.update(missing_days=len(missing), missing_days_listed=_ns_dates(missing))
    elif len(days):
        cov['nyse_sessions'] = _nyse(days)
    return output, cov


def _minus(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Sorted values of ``a`` not in ``b``, both free of duplicates (what DatetimeIndex.difference returns)."""
    return np.sort(a[~np.isin(a, b, assume_unique=True)])


def _holidays() -> np.ndarray:
    from lab.calendars import nyse as nyse_calendar
    return np.array(sorted(nyse_calendar.HOLIDAYS), dtype='datetime64[D]')


def _nyse(days: pd.DatetimeIndex) -> dict:
    """Sessions missing or extra against lab.calendars.nyse, over the years it covers (weekdays less its holidays)."""
    lo, hi = max(days[0], pd.Timestamp(NYSE_FROM)), min(days[-1], pd.Timestamp(NYSE_TO))
    out = {'checked_from': None, 'checked_to': None, 'before_2025': 'not certified (lab.nyse_calendar starts 2025)'}
    if lo > hi:
        return out
    one_day = np.timedelta64(1, 'D')   # not a bare 1: numpy 2.5 deprecates the generic unit (an error later)
    span = np.arange(np.datetime64(lo.normalize().date(), 'D'), np.datetime64(hi.normalize().date(), 'D') + one_day)
    expected = span[np.is_busday(span, holidays=_holidays())].astype('datetime64[ns]').view('<i8')
    d = _ns(days)
    have = d[(d >= lo.value) & (d <= hi.value)]
    missing, extra = _minus(expected, have), _minus(have, expected)
    out.update(checked_from=_day(lo), checked_to=_day(hi), missing=len(missing), missing_listed=_ns_dates(missing),
               extra=len(extra), extra_listed=_ns_dates(extra))
    return out


def _revision(old: pd.DataFrame, new: pd.DataFrame) -> dict:
    """What a refetch changed against the cache it replaces: dates added, dates removed and revised values."""
    if pd.DatetimeIndex(old.index).has_duplicates or pd.DatetimeIndex(new.index).has_duplicates:
        return {'computed': False, 'reason': 'duplicate dates'}
    oi, ni = _ns(old.index), _ns(new.index)
    common, at_old, at_new = np.intersect1d(oi, ni, assume_unique=True, return_indices=True)
    added, removed = _minus(ni, oi), _minus(oi, ni)
    cols = [c for c in new.columns if c in old.columns]
    a = np.column_stack([_values(old[c])[at_old] for c in cols]) if cols else np.empty((len(common), 0))
    b = np.column_stack([_values(new[c])[at_new] for c in cols]) if cols else np.empty((len(common), 0))
    rows = ~((a == b) | (np.isnan(a) & np.isnan(b))).all(axis=1)
    changed = common[rows]
    out = {'computed': True, 'previous_rows': len(old), 'added': len(added),
           'added_listed': _ns_dates(added[-LISTED:]), 'removed': len(removed), 'removed_listed': _ns_dates(removed),
           'revised': len(changed), 'revised_listed': _ns_dates(changed), 'columns_compared': [str(c) for c in cols]}
    if len(changed) and 'close' in cols:
        k = cols.index('close')
        with np.errstate(divide='ignore', invalid='ignore'):
            rel = np.abs(b[rows, k] / a[rows, k] - 1)
        out['max_rel_close_revision'] = _num(np.nanmax(rel)) if np.isfinite(rel).any() else None
    return out


def _page_rows(body) -> int | None:
    if isinstance(body, list):
        return len(body)
    if isinstance(body, dict):
        if isinstance(body.get('bars'), dict):
            return sum(len(v) for v in body['bars'].values() if isinstance(v, list))
        try:
            return len(body['chart']['result'][0]['timestamp'])
        except (KeyError, IndexError, TypeError):
            return None
    return None


def _cache_provenance(root: Path, cache_name: str, sha: str) -> dict:
    ptr = _pointer(root, cache_name)
    if not ptr:
        return {'status': 'unknown', 'reason': 'no receipt wrote this cache file (written before receipts or outside '
                                               'data.bars)', 'cache_sha256': sha}
    if ptr.get('output_sha256') != sha:
        return {'status': 'unknown', 'reason': 'the cache no longer matches the receipt that wrote it',
                'cache_sha256': sha, 'indexed_receipt': ptr.get('receipt')}
    return {'status': 'receipt', 'receipt': ptr.get('receipt'), 'retrieved_at': ptr.get('retrieved_at'),
            'source': ptr.get('source'), 'cache_sha256': sha}


# ------------------------------------------------------------------ the recorder

class _Null:
    """Receipts off or out of scope, or a recorder that could not be built: every hook passes through. It holds no
    receipt code, so nothing in it can fail."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def failed(self, exc):
        pass

    def served(self, df, reason):
        return df

    def fetched(self, df):
        pass

    def written(self):
        pass

    def note(self, text):
        pass


_NULL = _Null()


class _Load:
    """One ``data.bars`` call: collects what the loader did and appends the receipt when the call ends."""

    def __init__(self, root: Path, symbol: str, path: Path, refresh: bool, crypto: bool, max_age_hours: float,
                 data_version: int):
        self.root, self.symbol, self.path, self.crypto, self.max_age = root, symbol, path, crypto, max_age_hours
        self.id = _new_id('r')
        self.request = {'symbol': symbol, 'refresh': bool(refresh), 'max_age_hours': max_age_hours,
                        'data_version': data_version, 'cache_file': path.name,
                        'configured_route': ['binance', 'binance-vision', 'alpaca-crypto'] if crypto else
                        ['yahoo'] if symbol.startswith('^') else ['yahoo', 'alpaca-sip', 'alpaca-iex']}
        try:
            st = path.stat()
            self.cache_before = {'exists': True, 'age_seconds': _num(time.time() - st.st_mtime), 'bytes': st.st_size}
        except OSError:
            self.cache_before = {'exists': False}
        self.attempts: list[dict] = []
        self.raw: dict[str, bytes] = {}
        self.notes: list[str] = []
        self.cache: dict = {}
        self.transforms: list[dict] = []
        self.df = self.sha = self.revision = self.adjustment = self.meta = None
        self.event_dates: list[str] = []
        self.token = None
        self.facts = None   # _load_facts of the receipt, once it is in the log

    # ---- the boundary lab.data.loaders calls directly. Each is a guarded wrapper (``_guard``) that returns what lab.data.loaders
    # expects whatever happens inside: __enter__ the recorder, __exit__ False (never swallows the load's own error),
    # served the frame it was handed, the others None.
    def __enter__(self):
        _guard('context', self._enter)
        return self

    def __exit__(self, typ, exc, tb):
        _guard('receipt', self._exit, exc)
        return False

    def failed(self, exc: BaseException) -> None:
        _guard('failed()', self._failed, exc)

    def served(self, df: pd.DataFrame, reason: str) -> pd.DataFrame:
        _guard('served()', self._served, df, reason)
        return df

    def fetched(self, df: pd.DataFrame) -> None:
        _guard('fetched()', self._fetched, df)

    def written(self) -> None:
        _guard('written()', self._written)

    def note(self, text: str) -> None:
        _guard('note()', self.notes.append, text)

    # ---- the steps behind them
    def _enter(self) -> None:
        self.token = _CURRENT.set(self)   # pages fetched inside the with-block land on this load

    def _exit(self, exc: BaseException | None) -> None:
        _guard('context reset', self._reset)
        self._close(exc)   # the receipt is in the log from here on (it raises when it could not be appended)
        if exc is None and self.df is not None and self.sha:
            key = id(self.df)
            _FRAMES[key] = (weakref.ref(self.df, lambda ref, k=key: _FRAMES.pop(k, None)
                                        if _FRAMES.get(k, (None,))[0] is ref else None), self.id, self.sha, self.facts)
        if self.cache.get('written'):
            _guard('index', self._index)

    def _reset(self) -> None:
        if self.token is not None:
            _CURRENT.reset(self.token)

    # ---- what lab.data.loaders reports through the module hooks (attempt, page, observe_yahoo)
    def attempt(self, source: str, instrument: str) -> None:
        self.attempts.append({'source': source, 'instrument': instrument, 'ok': None, 'pages': [],
                              'started_at': _now_iso()})

    def page(self, url: str, raw: bytes, body) -> None:
        if not self.attempts:
            self.attempt('unknown', self.symbol)
        sha = hashlib.sha256(raw).hexdigest()
        info = {'url': url, 'sha256': sha, 'bytes': len(raw), 'rows': _page_rows(body), 'received_at': _now_iso()}
        if isinstance(body, dict) and 'next_page_token' in body:
            info['next_page_token'] = bool(body.get('next_page_token'))
        self.attempts[-1]['pages'].append(info)
        self.raw[sha] = raw

    def _failed(self, exc: BaseException) -> None:
        if self.attempts and self.attempts[-1].get('exc') is exc:
            self.notes.append('no fallback route for this symbol: the primary error was raised as is')
            return
        if not self.attempts or self.attempts[-1]['ok'] is not None:
            self.attempt('unknown', self.symbol)
        self.attempts[-1].update(ok=False, error=_error(exc), exc=exc)

    def observe_yahoo(self, res: dict, raw: pd.DataFrame, kept: pd.DataFrame, factor: pd.Series) -> None:
        meta = res.get('meta') or {}
        self.meta = {k: meta[k] for k in ('currency', 'symbol', 'exchangeName', 'fullExchangeName',
                                          'instrumentType', 'exchangeTimezoneName', 'dataGranularity') if k in meta}
        dup = raw.index.duplicated(keep='last')
        deduped = raw[~dup]
        null = (deduped['close'].isna() | deduped['adjclose'].isna()).to_numpy()
        self.transforms = [
            {'step': 'timestamps', 'rule': 'epoch seconds (UTC) -> America/New_York calendar date', 'rows': len(raw)},
            {'step': 'dedupe', 'rule': 'duplicate dates: the last row kept', 'rows_dropped': int(dup.sum()),
             'dates': _dates(raw.index[dup])},
            {'step': 'drop_null', 'rule': 'rows with a null close or adjclose dropped',
             'rows_dropped': int(null.sum()), 'dates': _dates(deduped.index[null])},
            {'step': 'adjust', 'rule': 'open, high, low, close x (adjclose / close); adjclose dropped; volume '
                                       'unadjusted', 'rows': len(kept)},
            NO_IMPUTATION]
        f = factor.to_numpy(dtype='float64', na_value=np.nan)
        idx = pd.DatetimeIndex(kept.index)
        h = hashlib.sha256(np.ascontiguousarray(idx.as_unit('ns').asi8, dtype='<i8').tobytes())
        h.update(np.ascontiguousarray(f, dtype='<f8').tobytes())
        with np.errstate(divide='ignore', invalid='ignore'):
            at = np.flatnonzero(np.abs(f[1:] / f[:-1] - 1) > FACTOR_STEP) + 1
        events = res.get('events') or {}
        divs = sorted((int(v.get('date', k)), v.get('amount')) for k, v in (events.get('dividends') or {}).items())
        splits = sorted((int(v.get('date', k)), f"{v.get('numerator')}:{v.get('denominator')}")
                        for k, v in (events.get('splits') or {}).items())

        def ny(t):
            return _day(pd.Timestamp(t, unit='s', tz='UTC').tz_convert('America/New_York'))
        div_rows = [[ny(t), a] for t, a in divs[-EVENTS_LISTED:]]
        split_rows = [[ny(t), r] for t, r in splits[-EVENTS_LISTED:]]
        self.event_dates = sorted({d for d, _ in div_rows} | {d for d, _ in split_rows})
        self.adjustment = {
            'method': 'yahoo adjclose / close per row (split and dividend adjusted), applied to open/high/low/close',
            'rows': len(f), 'factor_sha256': h.hexdigest(),
            'factor_first': _num(f[0]) if len(f) else None, 'factor_last': _num(f[-1]) if len(f) else None,
            'factor_min': _num(np.nanmin(f)) if len(f) else None, 'factor_max': _num(np.nanmax(f)) if len(f) else None,
            'inferred_steps': len(at), 'step_threshold': FACTOR_STEP,
            'inferred_steps_listed': [[_day(idx[i]), _num(f[i - 1]), _num(f[i])] for i in at[-LISTED:]],
            'events': {'dividends': len(divs), 'splits': len(splits), 'dividends_listed': div_rows,
                       'splits_listed': split_rows},
            'inputs': 'the unadjusted close and adjclose of every row are in the raw page: '
                      'data_receipts.adjustment_inputs(receipt) while the page is retained'}

    def _served(self, df: pd.DataFrame, reason: str) -> None:
        self.df, self.sha = df, frame_sha256(df)
        age = self.cache_before.get('age_seconds')
        self.cache = {'served_from_cache': True, 'reason': reason, 'age_seconds': age,
                      'stale': isinstance(age, float) and age >= self.max_age * 3600,
                      'provenance': _cache_provenance(self.root, self.path.name, self.sha)}

    def _fetched(self, df: pd.DataFrame) -> None:
        if self.attempts and self.attempts[-1]['ok'] is None:
            self.attempts[-1]['ok'] = True
        self.df, self.sha = df, frame_sha256(df)
        self.cache = {'served_from_cache': False, 'written': False, 'previous': self.cache_before,
                      'reason': 'refresh' if self.request['refresh'] else
                      'older than max age' if self.cache_before.get('exists') else 'no cache'}
        _guard('revision', self._revise, df)

    def _revise(self, df: pd.DataFrame) -> None:
        if not self.path.exists():
            return
        try:
            old = pd.read_parquet(self.path)
        except Exception as e:  # noqa: BLE001 - e.g. another thread is rewriting it (to_parquet is not atomic)
            self.revision = {'computed': False, 'reason': f'the previous cache file could not be read: {_error(e)}'}
            return
        self.revision = {**_revision(old, df),
                         'previous_provenance': _cache_provenance(self.root, self.path.name, frame_sha256(old))}
        prev = _pointer(self.root, self.path.name)
        if not prev:
            return
        old_pages, new_pages = prev.get('pages') or [], [p['sha256'] for p in (self._used() or {}).get('pages', [])]
        self.revision['pages'] = {
            'previous_receipt': prev.get('receipt'), 'previous_count': len(old_pages), 'count': len(new_pages),
            'same': sum(a == b for a, b in zip(old_pages, new_pages)),
            'changed': [i for i, (a, b) in enumerate(zip(old_pages, new_pages)) if a != b]}
        if self.adjustment and prev.get('factor_sha256'):
            old_events, new_events = set(prev.get('event_dates') or []), set(self.event_dates)
            self.adjustment['changed_vs_previous'] = {
                'previous_receipt': prev.get('receipt'),
                'factor_changed': prev['factor_sha256'] != self.adjustment['factor_sha256'],
                'events_added': sorted(new_events - old_events)[-LISTED:],
                'events_removed': sorted(old_events - new_events)[-LISTED:]}

    def _written(self) -> None:
        self.cache['written'] = True   # the parquet is on disk; _exit indexes it once the receipt is in the log

    def _index(self) -> None:
        """Point ``current/<cache>.json`` at this receipt (already in the log) and keep the used pages' raw bodies."""
        pages = [p['sha256'] for p in (self._used() or {}).get('pages', [])]
        _write_json(self.root / 'current' / (self.path.name + '.json'), {
            'receipt': self.id, 'symbol': self.symbol, 'output_sha256': self.sha,
            'retrieved_at': self._retrieved_at(), 'source': self._source(), 'pages': pages,
            'factor_sha256': (self.adjustment or {}).get('factor_sha256'), 'event_dates': self.event_dates})
        _keep_raw(self.root, {s: self.raw[s] for s in pages if s in self.raw})

    # ---- the receipt
    def _used(self) -> dict | None:
        return next((a for a in reversed(self.attempts) if a['ok']), None)

    def _retrieved_at(self) -> str | None:
        used = self._used()
        return used['pages'][-1]['received_at'] if used and used['pages'] else None

    def _source(self) -> dict:
        if self.cache.get('served_from_cache'):
            prov = self.cache.get('provenance') or {}
            return {**(prov.get('source') or {'key': 'unknown'}), 'via': 'cache',
                    'written_by': prov.get('receipt')}
        used = self._used()
        if not used:
            return {'key': 'unknown'}
        key, s = used['source'], SOURCES.get(used['source'], {})
        quote = (self.meta or {}).get('currency') if key == 'yahoo' else \
            'USD' if key in ('alpaca-sip', 'alpaca-iex') else _quote(used['instrument'])
        return {'key': key, 'provider': s.get('provider', 'unknown'), 'feed': s.get('feed'), 'venue': s.get('venue'),
                'endpoint': s.get('endpoint'), 'instrument': used['instrument'], 'quote_currency': quote or 'unknown',
                'quote_basis': s.get('quote_basis'), 'fallback_used': key != self.request['configured_route'][0],
                'entitlement': s.get('entitlement'), **({'response_meta': self.meta} if key == 'yahoo' else {})}

    def _close(self, exc: BaseException | None) -> None:
        source = self._source()
        key = source.get('key')
        calendar = SOURCES.get(key, {}).get('calendar')
        output = coverage = None
        if self.df is not None and self.sha:
            output, coverage = _frame_facts(self.df, self.sha, calendar or (UTC_DAYS if self.crypto else EQUITY_DAYS))
            coverage['calendar_basis'] = 'the source' if calendar else 'the symbol route (source unknown)'
        canonical = self.symbol.split('/', 1)[1] if '/' in self.symbol else 'USD'
        src_quote = source.get('quote_currency')
        src_quote = None if src_quote in (None, 'unknown') else src_quote
        receipt = {
            'schema': SCHEMA, 'kind': 'bars', 'id': self.id, 'symbol': self.symbol, 'recorded_at': _now_iso(),
            'code_commit': _code_commit(), 'request': self.request,
            'outcome': 'raised' if exc is not None else 'cache' if self.cache.get('served_from_cache') else 'fetched',
            'error': _error(exc) if exc is not None else None,
            'source': source, 'retrieved_at': self._retrieved_at(),
            'attempts': [{k: v for k, v in a.items() if k != 'exc'} for a in self.attempts],
            'currency': {'canonical_symbol': self.symbol, 'canonical_quote': canonical,
                         'canonical_basis': 'desk symbol <COIN>/USD' if '/' in self.symbol else
                         'desk convention: US listings trade in USD',
                         'source_quote': src_quote or 'unknown',
                         'mismatch': None if src_quote is None else src_quote != canonical,
                         'conversion': 'unknown' if src_quote is None else
                         f'none: {src_quote} prices are used as {canonical} unchanged (no FX or {src_quote}/'
                         f'{canonical} basis applied)' if src_quote != canonical else 'none needed'},
            'cache': self.cache, 'output': output, 'coverage': coverage, 'revision': self.revision,
            'adjustment': self.adjustment if key == 'yahoo' and not self.cache.get('served_from_cache')
            else ADJUSTMENT.get(key) if self._used() else None,
            'transformations': [] if not self._used() else
            self.transforms if key == 'yahoo' else TRANSFORMS.get(key, []) + [NO_IMPUTATION],
            'notes': self.notes}
        append(self.root, receipt)
        self.facts = _guard('load facts', _load_facts, receipt)


def _load_facts(receipt: dict) -> dict:
    """What a mark priced from this load needs to name it (``loaded``, #778), read from the receipt as appended: its id
    and output hash, the source that answered, when it answered and the raw pages used. For a cache hit: the source
    and time of the receipt that wrote the cache file and that receipt's id, as the index said when ``_served`` ran,
    matched to the served frame by its hash only (pages None). That match is not bound to the parquet read: a writer
    of an identical frame indexed in between is named instead, so ``marks_basis`` certifies no mark through it (#784
    QA)."""
    cached = receipt.get('outcome') == 'cache'
    prov = (receipt.get('cache') or {}).get('provenance') or {}
    used = next((a for a in reversed(receipt.get('attempts') or []) if a.get('ok')), None)
    return {'receipt': receipt.get('id'), 'output_sha256': (receipt.get('output') or {}).get('sha256'),
            'outcome': receipt.get('outcome'), 'source': (receipt.get('source') or {}).get('key'),
            'retrieved_at': prov.get('retrieved_at') if cached else receipt.get('retrieved_at'),
            'written_by': prov.get('receipt') if cached else receipt.get('id'),
            'pages': None if cached else [p['sha256'] for p in (used or {}).get('pages') or []]}


# ------------------------------------------------------------------ hooks for lab.data.loaders
# Each hook is a guarded wrapper (``_guard``): whatever its steps raise, including ``enabled()``, the clock, the
# encoding and the file writes, is logged and swallowed, and the hook returns what lab.data.loaders expects.

def recording(cache: Path, symbol: str, path: Path, refresh: bool, crypto: bool, max_age_hours: float,
              data_version: int):
    """The context ``data.bars`` runs in: a recorder for Yahoo/Alpaca equities and Binance/Alpaca crypto, a
    pass-through for ``cboe:`` histories, when receipts are off, or when the recorder cannot be built."""
    rec = _guard('recording()', _recording, cache, symbol, path, refresh, crypto, max_age_hours, data_version)
    return _NULL if rec is None else rec


def _recording(cache, symbol, path, refresh, crypto, max_age_hours, data_version):
    if not enabled() or ':' in symbol:
        return None
    return _Load(Path(cache) / 'receipts', symbol, path, refresh, crypto, max_age_hours, data_version)


def attempt(source: str, instrument: str) -> None:
    """A provider function started: ``source`` is its SOURCES key."""
    _guard('attempt()', _to_current, 'attempt', source, instrument)


def failed(exc: BaseException) -> None:
    """A provider function failed and the loader tries another route itself (``data._binance``'s mirror)."""
    _guard('failed()', _to_current, 'failed', exc)


def page(url: str, raw: bytes, body) -> None:
    """One response page arrived and parsed: its URL, its exact bytes and the parsed body (only counted)."""
    _guard('page()', _to_current, 'page', url, raw, body)


def observe_yahoo(res: dict, raw: pd.DataFrame, kept: pd.DataFrame, factor: pd.Series) -> None:
    """``data._yahoo``'s intermediate frames: every normalized row, the rows kept, and the adjustment factors."""
    _guard('observe_yahoo()', _to_current, 'observe_yahoo', res, raw, kept, factor)


def _to_current(method: str, *args) -> None:
    rec = _CURRENT.get()
    if rec is not None:
        getattr(rec, method)(*args)


def record_panel(cache: Path, symbols: list, frames: dict, union: pd.Index, aligned: dict, out: dict, start,
                 refresh: bool, data_version: int) -> None:
    """One receipt per ``data.panel`` call: the bars receipt behind each symbol's frame, the rows the calendar
    alignment dropped, and every row ``_clean`` dropped or cell it filled within the returned window."""
    _guard('record_panel()', _record_panel, cache, symbols, frames, union, aligned, out, start, refresh, data_version)


def _frame_receipt(df: pd.DataFrame) -> tuple[str | None, str, dict | None]:
    """The bars receipt that returned this very frame, its hash (no second hash) and its ``_load_facts``, else (None,
    its hash, None)."""
    hit = _FRAMES.get(id(df))
    if hit and hit[0]() is df:
        return hit[1], hit[2], hit[3]
    return None, frame_sha256(df), None


def _record_panel(cache, symbols, frames, union, aligned, out, start, refresh, data_version) -> None:
    if not enabled():
        return
    root = Path(cache) / 'receipts'
    close = out['close']
    fields = ('open', 'high', 'low')
    before = {f: (aligned[f].loc[start:] if start else aligned[f]).reindex(index=close.index, columns=close.columns)
              for f in ('close', *fields)}
    window = aligned['close'].loc[start:] if start else aligned['close']
    dropped = window.index.difference(close.index)
    closed = before['close'].isna() & close.notna()   # an interior gap: close carried forward, volume 0
    n_closed = closed.sum()
    n_cells = {f: (before[f].isna() & out[f].notna()).sum() for f in fields}
    imputed = {}
    for s in close.columns:
        cells = {f: int(n_cells[f][s]) for f in fields}
        if n_closed[s] or any(cells.values()):
            imputed[str(s)] = {'close': int(n_closed[s]), **cells, 'volume_zeroed': int(n_closed[s]),
                               'close_dates': _dates(close.index[closed[s].to_numpy()])}
    bars, loads = {}, {}
    for s, df in frames.items():
        receipt, sha, loads[str(s)] = _frame_receipt(df)
        bars[str(s)] = {'output_sha256': sha, 'receipt': receipt}
    lost = union.difference(aligned['close'].index)
    pid = _new_id('p')
    append(root, {
        'schema': SCHEMA, 'kind': 'panel', 'id': pid, 'recorded_at': _now_iso(),
        'code_commit': _code_commit(),
        'request': {'symbols': [str(s) for s in symbols], 'start': None if start is None else str(start),
                    'refresh': bool(refresh), 'data_version': data_version},
        'bars': bars,
        'calendar': {'rule': 'crypto mixed with exchange listings keeps exchange days only (crypto at its UTC '
                             'daily close)',
                     'union_rows': len(union), 'rows_after_alignment': len(aligned['close']),
                     'dropped': len(lost), 'dropped_listed': _dates(lost[-LISTED:])},
        'imputation': {'rule': 'rows with no tradable bar (index-only, e.g. ^VIX on a holiday) dropped; an '
                               'interior missing close takes the previous close, open/high/low that close and '
                               'volume 0; a missing open/high/low takes the close; nothing before a listing is '
                               'filled',
                       'rows_dropped': len(dropped), 'rows_dropped_listed': _dates(dropped),
                       'cells_filled': int(sum(v['close'] + v['open'] + v['high'] + v['low']
                                               for v in imputed.values())),
                       'symbols': imputed},
        'output': {'rows': len(close), 'first': _day(close.index.min()) if len(close) else None,
                   'last': _day(close.index.max()) if len(close) else None, 'hash': FRAME_HASH,
                   'sha256': {f: frame_sha256(v) for f, v in out.items()}}})
    key = id(close)   # the panel receipt is in the log: name its loads for this very frame (``loaded``)
    _PANELS[key] = (weakref.ref(close, lambda ref, k=key: _PANELS.pop(k, None)
                                if _PANELS.get(k, (None,))[0] is ref else None), {'panel': pid, 'bars': loads})


def loaded(close) -> dict | None:
    """The receipts behind ``close``, when it is the very close frame a ``data.panel`` call in this process returned
    and its panel receipt is in the log: ``{'panel': receipt id, 'bars': {symbol: facts | None}}`` with each symbol's
    ``_load_facts`` (None when its frame had no bars receipt). None for any other frame: a cut or a copy of it, a panel
    loaded with receipts off, or one whose receipt could not be appended (#778). A new dict; nothing here changes."""
    hit = _PANELS.get(id(close))
    if not hit or hit[0]() is not close:
        return None
    info = hit[1]
    return {'panel': info['panel'], 'bars': {s: None if f is None else {**f, 'pages': None if f['pages'] is None
                                                                        else list(f['pages'])}
                                             for s, f in info['bars'].items()}}


# ------------------------------------------------------------------ storage

def _jsonable(x):
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (bool, str)) or x is None:
        return x
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return _num(x)
    return str(x)


def _drop_lists(x):
    if isinstance(x, dict):
        return {k: None if k.endswith('_listed') or k in ('dates', 'close_dates') else _drop_lists(v)
                for k, v in x.items()}
    if isinstance(x, list):
        return [_drop_lists(v) for v in x]
    return x


def _encode(receipt: dict) -> bytes:
    body = _jsonable(receipt)
    line = json.dumps(body, sort_keys=True, separators=(',', ':'), allow_nan=False)
    if len(line) > MAX_RECEIPT_BYTES:
        body = {**_drop_lists(body), 'truncated': 'date lists dropped to stay within MAX_RECEIPT_BYTES'}
        line = json.dumps(body, sort_keys=True, separators=(',', ':'), allow_nan=False)
    if len(line) > MAX_RECEIPT_BYTES:
        keep = {k: body.get(k) for k in ('schema', 'kind', 'id', 'symbol', 'recorded_at', 'outcome')}
        line = json.dumps({**keep, 'truncated': 'receipt exceeded MAX_RECEIPT_BYTES'}, sort_keys=True,
                          separators=(',', ':'))
    return (line + '\n').encode()


def append(root: Path, receipt: dict) -> None:
    """Append one receipt as one line; when the log is full, rename it whole first (see the module doc). The size check,
    the rotation and the write run under ``_LOCK`` (this process's threads) and ``_flock`` (other processes)."""
    data = _encode(receipt)
    with _LOCK:
        os.makedirs(root, exist_ok=True)
        lock = _flock(root)
        try:
            path = root / LOG
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                size = 0
            if size and size + len(data) > LOG_SEGMENT_BYTES:
                _rotate(root, path)
                size = 0
            fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                if size:
                    if hasattr(os, 'pread'):
                        trailing = os.pread(fd, 1, size - 1)
                    else:
                        os.lseek(fd, size - 1, os.SEEK_SET)
                        trailing = os.read(fd, 1)
                    if trailing != b'\n':
                        data = b'\n' + data   # seal a torn last line: it stays as it was, on its own line
                os.write(fd, data)
            finally:
                os.close(fd)
        finally:
            os.close(lock)   # releases the flock


def _flock(root: Path) -> int:
    """An exclusive flock on ``LOCK_FILE``: two processes sharing one cache (the service and a local run) append and
    rotate one at a time. It waits at most ``LOCK_WAIT_SECONDS``, then raises TimeoutError (the hook's guard logs it and
    the load goes on without that receipt). Returns the descriptor that holds the lock; closing it releases the lock,
    and so does the holder's exit. A filesystem without flock gets the descriptor unlocked (see the module doc)."""
    fd = os.open(root / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
    if fcntl is None:
        return fd
    try:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'{LOCK_FILE} held by another process for {LOCK_WAIT_SECONDS} s') from None
                time.sleep(0.002)
            except OSError as e:
                if e.errno not in (errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP):
                    raise
                return fd   # no flock on this filesystem
    except BaseException:
        os.close(fd)
        raise


def _segments(root: Path) -> list[Path]:
    return sorted(root.glob('receipts-*.jsonl'))


def _rotate(root: Path, path: Path) -> None:
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    for n in range(100):
        target = root / f'receipts-{stamp}-{os.getpid()}-{n:02d}.jsonl'   # sorts in rotation order
        try:
            os.link(path, target)   # refuses to overwrite
        except FileExistsError:
            continue
        except FileNotFoundError:
            return   # a writer outside the lock rotated it first
        try:
            os.unlink(path)
        except FileNotFoundError:
            # A writer outside the lock renamed the same file between our link and this unlink: its segment holds
            # this inode, so drop our second name for it; the caller appends to a new log, and no receipt is lost.
            os.unlink(target)
            return
        break
    segments = _segments(root)
    for old in segments[:max(0, len(segments) - LOG_SEGMENTS_KEPT)]:
        try:
            old.unlink()
        except OSError:
            pass


def _tmp(path: Path) -> Path:
    """A temporary name no other write can hold: pid, thread, a per-process counter and a random token."""
    return path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.{next(_TMP)}.'
                          f'{secrets.token_hex(4)}{TMP_SUFFIX}')


def _write_atomic(path: Path, data: bytes) -> None:
    """Write ``data`` to its own temporary file (created exclusively: never one another write holds), then rename it
    over ``path``. Concurrent writers of one path each land whole; the last rename wins."""
    os.makedirs(path.parent, exist_ok=True)
    tmp = _tmp(path)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_json(path: Path, value: dict) -> None:
    _write_atomic(path, json.dumps(_jsonable(value), sort_keys=True).encode())


def _pointer(root: Path, cache_name: str) -> dict | None:
    try:
        value = json.loads((root / 'current' / (cache_name + '.json')).read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _keep_raw(root: Path, pages: dict[str, bytes]) -> None:
    raw = root / 'raw'
    os.makedirs(raw, exist_ok=True)
    now = time.time()
    for sha, body in pages.items():
        path = raw / f'{sha}.json.gz'
        try:
            os.utime(path, (now, now))   # kept already: recently used, pruned last
            continue
        except FileNotFoundError:
            pass
        _write_atomic(path, gzip.compress(body, compresslevel=1, mtime=0))   # fast: this runs on the load path
        os.utime(path, (now, now))
    files = []
    with os.scandir(raw) as it:
        for e in it:
            try:
                st = e.stat()
            except OSError:
                continue
            if e.name.endswith('.json.gz'):
                files.append((st.st_mtime, e.name, st.st_size, e.path))
            elif e.name.endswith(TMP_SUFFIX) and now - st.st_mtime > 3600:
                try:
                    os.unlink(e.path)   # left by a crash between the write and the rename
                except OSError:
                    pass
    total = sum(f[2] for f in files)
    for _, name, size, p in sorted(files):
        if total <= RAW_MAX_BYTES:
            break
        if name[:-len('.json.gz')] in pages:
            continue
        try:
            os.unlink(p)
            total -= size
        except OSError:
            pass


# ------------------------------------------------------------------ reading

def read(root: Path, symbol: str | None = None, kind: str | None = None,
         limit: int | None = READ_LIMIT) -> list[dict]:
    """The newest ``limit`` matching receipts (``READ_LIMIT`` by default), oldest first (the renamed segments, then the
    current log). A line that does not parse comes back as ``{'kind': 'unreadable', 'segment', 'line', 'bytes'}``.
    ``symbol`` matches a bars receipt's symbol or a symbol in a panel receipt's request; unreadable lines are kept under
    any symbol filter, since their symbol is unknown. A file that is another name of one already read (the same inode)
    is read once. Segments are read one at a time; the result is what stays in memory. Parsed receipts take about 4.4
    to 5.4 times their size on disk (#390 review), so the default holds ~20 MB for production's mix of receipts, while
    ``limit=None`` on a full log (256 MiB, about a month in production) would take over 1 GB, more than the service's
    memory: only tooling outside the service should pass it, with ``symbol`` or ``kind``."""
    out = [] if limit is None else collections.deque(maxlen=limit)   # memory: the result, plus one segment at a time
    root = Path(root)
    seen = set()
    for seg in [*_segments(root), root / LOG]:
        try:
            with open(seg, 'rb') as f:
                st = os.fstat(f.fileno())
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
                lines = f.read().split(b'\n')
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
                if not isinstance(r, dict):
                    raise ValueError('not an object')
            except ValueError:
                r = {'kind': 'unreadable', 'segment': seg.name, 'line': i, 'bytes': len(line)}
            if kind and r.get('kind') != kind:
                continue
            if symbol and r.get('kind') != 'unreadable' and r.get('symbol') != symbol and \
                    symbol not in ((r.get('request') or {}).get('symbols') or []):
                continue
            out.append(r)
    return list(out)


def in_log(root: Path, receipt_id: str) -> bool:
    """Whether ``read`` can still return the receipt with this id (the current log first, then the newest segments)."""
    token = json.dumps(str(receipt_id)).encode()
    root = Path(root)
    for seg in [root / LOG, *reversed(_segments(root))]:
        try:
            data = seg.read_bytes()
        except OSError:
            continue
        at = data.find(token)
        while at >= 0:
            lo, hi = data.rfind(b'\n', 0, at) + 1, data.find(b'\n', at)
            hi = len(data) if hi < 0 else hi
            try:
                if json.loads(data[lo:hi]).get('id') == receipt_id:
                    return True
            except (ValueError, AttributeError):
                pass
            at = data.find(token, hi)
    return False


def raw_page(root: Path, sha256: str) -> bytes | None:
    """A retained raw response body by its hash, checked against it; None once it was pruned (or never kept)."""
    if not re.fullmatch(r'[0-9a-f]{64}', sha256 or ''):
        return None
    try:
        body = gzip.decompress((Path(root) / 'raw' / f'{sha256}.json.gz').read_bytes())
    except (OSError, EOFError):
        return None
    return body if hashlib.sha256(body).hexdigest() == sha256 else None


def adjustment_inputs(root: Path, receipt: dict) -> pd.DataFrame | None:
    """A Yahoo receipt's adjustment inputs per row (unadjusted close, adjclose, factor), from its retained raw page and
    normalized as ``data._yahoo`` does; None when the page is gone or the receipt is not a Yahoo fetch."""
    used = next((a for a in reversed(receipt.get('attempts') or []) if a.get('ok')), None)
    if not used or used.get('source') != 'yahoo' or not used.get('pages'):
        return None
    body = raw_page(root, used['pages'][-1]['sha256'])
    if body is None:
        return None
    res = json.loads(body)['chart']['result'][0]
    df = pd.DataFrame({'close': res['indicators']['quote'][0]['close'],
                       'adjclose': res['indicators']['adjclose'][0]['adjclose']},
                      index=pd.to_datetime(res['timestamp'], unit='s', utc=True))
    df.index = df.index.tz_convert('America/New_York').normalize().tz_localize(None)
    df = df[~df.index.duplicated(keep='last')].dropna(subset=['close', 'adjclose'])
    df['factor'] = df['adjclose'] / df['close']
    df.index.name = 'date'
    return df


def provenance(root: Path, path: Path) -> dict:
    """A cache file's provenance now. ``receipt``: the receipt that wrote it, its content still matches and ``read``
    still returns that receipt. ``receipt_rotated``: the index still names a matching receipt, but it has left the log
    (rotated out past the bound); the index entry is then the only evidence left. ``unknown``: no receipt wrote the
    file, or its content no longer matches. ``missing``: no cache file."""
    path = Path(path)
    if not path.exists():
        return {'status': 'missing'}
    out = _cache_provenance(Path(root), path.name, frame_sha256(pd.read_parquet(path)))
    if out['status'] == 'receipt' and not in_log(root, out['receipt']):
        out.update(status='receipt_rotated',
                   reason='the receipt that wrote this cache is no longer in the log (rotated out past its bound); '
                          'only the index entry remains')
    return out
