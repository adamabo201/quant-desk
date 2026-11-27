"""Keyless, read-only recorder of Kalshi order books, for ``kalshi-maker-queue-forward`` (#3498, the study #3500).

Every Kalshi maker study so far stands a fixed 1c haircut in for queue position, and no public Kalshi L2 history
exists, so this recorder is that study's data: it keeps the books as Kalshi sends them and computes nothing from them
but counts and coverage (no mid, spread, signal or P&L). The study's rule lives in its toml
(``lab/experiments/kalshi-maker-queue-forward.toml``); this recorder only has to cover it (``fixed.recorder``).

Source (tier 1, the exchange; free, no key, no account, no order of any kind): Kalshi's production market-data API
(``BASE``, the host ``lab.predmarkets.kalshi`` reads), unauthenticated GETs only:

* ``/markets/orderbooks?tickers=..`` (up to ``BATCH`` tickers a request; Kalshi's own rate cost 10, the same as one
  ``/markets/{ticker}/orderbook``): ``{"orderbooks": [{"ticker", "orderbook_fp": {"yes_dollars": [[price, size],
  ...], "no_dollars": [...]}}]}``, each ladder the resting bids of that side in dollars and contracts as strings,
  best price last, the whole book (the batch endpoint takes no depth). The recorder keeps the best ``DEPTH`` levels.
* the candidates, re-listed every ``RELIST_S`` in their own thread (a sweep never waits for them): open markets of
  the series whose ``/series`` category is Economics or Financials closing within ``HORIZON_S`` (one paged
  ``/markets?status=open&min_close_ts&max_close_ts&mve_filter=exclude`` read; KXMVE combos excluded, as
  ``kalshi_maker_forward``); every open market of a Mentions series, with no close filter (their ``close_time`` and
  ``expected_expiration_time`` are backstops months out: ``/events?status=open`` then ``/markets?event_ticker``);
  and every open market of ``PINNED_SERIES`` (``KXFEDDECISION``), whatever its close. A market's series is its event
  ticker's head (``KX`` + head for the few legacy tickers).
* The universe (``select``, the frozen rule below): every candidate whose listed ``volume_24h`` is at least
  ``MIN_VOLUME_24H`` contracts, and every pinned market; only when that exceeds ``CAP`` are the rest ranked (the
  pinned first, then 24-hour volume descending, the soonest close, the ticker) and the tail dropped.

Cadence: one sweep every ``SWEEP_S`` reads every market of the universe (``BATCH`` per request). Requests are spaced
at least ``GAP_S`` apart (listing pages ``LIST_GAP_S``), so never more than 2 a second; a 429 pauses every request
for a backoff doubling from ``BACKOFF_FIRST`` to ``BACKOFF_CAP``; a 5xx or network error is retried ``RETRIES``
times, then that request's markets count as failed in the sweep's line. A failed re-list is tried again after
``RELIST_RETRY_S``, doubling up to ``RELIST_S`` (a truncated listing waits ``RELIST_S`` at once, #3511).

Files, under ``root`` (production: ``<DESK_DATA_DIR>/kalshi_books``, the volume; append-only, one file per UTC day,
a past day gzipped by the recorder at the day's turn, ``liquidations.compact_days``):

* ``books/<day>.ndjson[.gz]``: one line per market whose book changed since this process last wrote it (the first
  sweep after a start writes every book): ``{"t": <request sent ms>, "r": <response received ms>, "k": <ticker>,
  "yes": [[p, s], ...], "no": [...]}``, best price last, the strings as Kalshi sent them.
* ``beats/<day>.ndjson[.gz]``: ``up`` when a session starts, one ``beat`` per sweep that read at least ``OK_SHARE``
  of the universe, ``miss`` (with ``reason``) for one that did not or could not write, ``down`` when it stops. Each
  sweep line has ``start`` and ``t`` (its end), ``universe``, ``polled``, ``changed``, ``failed`` with up to
  ``FAILED_NAMED`` of them named (``failed_tickers``), ``relist_t`` (the ``relist`` line its universe came from) and ``batches``: one ``[sent ms,
  received ms, ok 1 or 0, lo, hi]`` per request, ``lo:hi`` the batch's slice of that line's ``kept`` list. So each
  market's poll time is known whether its book changed (a ``books`` row) or not (its batch, ok).
* ``universe/<day>.ndjson[.gz]``: ``relist`` per re-list (``rule``, ``kept``: the universe's tickers, sorted;
  ``candidates``: every candidate as ``[ticker, volume_24h, status]``, status ``kept``, ``low`` (under
  ``MIN_VOLUME_24H``) or ``cap`` (over ``CAP``)), ``relist_failed`` with its reason (the previous universe stays),
  and ``series`` each time ``/series`` is read: ``{series: [category, fee_type, fee_multiplier]}`` for every series
  the three category reads returned.
* ``fails/<day>.ndjson[.gz]``: for each sweep that failed any market, every failed ticker, keyed by the sweep line's
  ``t`` (``read_fails``).
* ``status.json``: the recorder's own status, rewritten (atomically) after every heartbeat line: the last line, the
  last sweep's counts and the last ``HOURS_KEPT`` hours' covered hours and beats per hour, computed as the lines are
  written. It is the only file the desk's watch reads (``status``), so the trader process holds a few KB whatever
  the day files hold (#3504 risk review: 1,500-ticker failed lists in two days of beat lines cost it ~270 MiB).
* ``first_seen/<day>.ndjson[.gz]``: one line when a ticker first enters the universe: ``event_ticker``, ``series``,
  ``category``, ``open_time``, ``close_time``, ``expected_expiration_time``, ``price_level_structure`` from the
  listing and the series' ``fee_type`` and ``fee_multiplier``. Tickers seen in the last ``SEEN_DAYS`` are known at
  a restart; should a ticker get a second line, the earliest is its first sight.

A restart sweeps at once from the last ``relist`` line's universe while the re-list runs in the background, so a
restart costs minutes, not an hour (the study counts an hour with ``fixed.min_polls_per_hour`` beats, whatever the
session). ``coverage`` and ``status`` keep the liquidation recorder's stricter rule (one span of ``beat`` lines, no
two more than ``BEAT_GAP_S`` apart, covers the hour) for the desk's own watch.

Disk: below ``KALSHI_BOOKS_FREE_FLOOR_MB`` free on the volume a sweep writes no book (a ``miss`` line says so; the
volume is the trader's too); over ``KALSHI_BOOKS_WARN_MB`` the status warns. Nothing is ever deleted. Memory: the
universe (at most ``CAP`` markets), one hash per market, the candidates of one re-list and one listing page at a time.

Runs: ``python -m lab.marketdata.kalshi_books run``, production's own container ``desk-kbooks`` that a deploy does not
restart (``terraform/prod_vm.cloud-init.yaml``); one writer per root by the liquidation recorder's ``claim`` lock.
The desk's scheduler job ``kbook_record`` only reads the heartbeat (``KALSHI_BOOKS=status``; anything else: off).
CLI: ``run``, ``status``, ``coverage --from YYYY-MM-DD --to YYYY-MM-DD``. The study reads the files through
``read_books``, ``read_sweeps``, ``read_fails``, ``read_universe``, ``read_first_seen`` and ``coverage``.
"""
from __future__ import annotations

import argparse
import gzip
import http.client
import json
import os
import shutil
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

from lab.marketdata import liquidations as liq
from lab.paths import REPO

BASE = 'https://api.elections.kalshi.com/trade-api/v2'  # as lab.predmarkets.kalshi.BASE (a test keeps them equal)
UA = {'User-Agent': 'research-desk/lab (market-data only)', 'Accept': 'application/json'}

# ---- Frozen for kalshi-maker-queue-forward (lab/experiments/kalshi-maker-queue-forward.toml, fixed.recorder and Frozen
# (a)-(c)) for its window, 2026-12-14..2027-03-12: the universe rule (these categories, the window, the pinned series,
# MIN_VOLUME_24H, CAP and its ranking in ``select``), the cadence (SWEEP_S, RELIST_S), the depth (DEPTH) and what a
# full sweep is (OK_SHARE) do not change during it. Only a fix that restores coverage may (a crash, a rate-limit
# back-off, an endpoint move), and it is logged with its time in the study's results.
CATEGORIES = ('Mentions', 'Economics', 'Financials')  # the toml's fixed.categories
WINDOW_CATEGORIES = ('Economics', 'Financials')        # listed by close window; Mentions with no close filter
PINNED_SERIES = ('KXFEDDECISION',)                    # every open market, any close, any volume, always kept
EXCLUDED_PREFIX = 'KXMVE'                             # multivariate combos, as kalshi_maker_forward
HORIZON_S = 7 * 86400   # Economics and Financials: markets closing within 7 days (the toml's max_days_to_expiry)
MIN_VOLUME_24H = 100    # contracts of listed volume_24h: the toml's min_volume_24h (500) / 5, a margin between re-lists
CAP = 1500              # a ceiling: ranked and cut only when the rule keeps more
DEPTH = 10              # levels kept per side
SWEEP_S = 60            # seconds between sweep starts
RELIST_S = 3600         # seconds between re-lists
OK_SHARE = 0.95         # a sweep is a beat when it read at least this share of the universe (fixed.min_cycle_market_share)
# ---- operating constants (not the rule)
BATCH = 100             # tickers per /markets/orderbooks request (Kalshi refuses 101)
SERIES_S = 6 * 3600     # seconds between /series reads
LIST_PAGE = 1000        # markets per listing page
EVENTS_PAGE = 200       # events per listing page (Kalshi's maximum)
MAX_PAGES = 200         # pages per listing; a listing that would need more is refused as truncated
GAP_S = 0.5             # minimum seconds between any two requests
LIST_GAP_S = 1.0        # minimum seconds before a listing request
TIMEOUT_S = 20
RETRIES = 2             # retries of a request after a 5xx or a network error
BACKOFF_FIRST, BACKOFF_CAP = 2.0, 60.0  # seconds every request pauses after a 429: doubling, reset by a success
RELIST_RETRY_S = 120    # seconds before a failed re-list is tried again, doubling up to RELIST_S
STALE_UNIVERSE_S = 3 * RELIST_S  # status: a universe older than this fails the desk's watch (#3511)
SEEN_DAYS = 30          # days of first_seen files read at a start
BEAT_GAP_S = 150        # coverage: sweep lines further apart than this break the span
DOWN_GRACE_S = 180      # status: no healthy sweep line for this long is down
FREE_FLOOR_MB = int(os.environ.get('KALSHI_BOOKS_FREE_FLOOR_MB', '1024'))
WARN_MB = int(os.environ.get('KALSHI_BOOKS_WARN_MB', '6144'))  # ~4 GB expected by 2027-04 at the frozen rule
FOLDERS = ('books', 'beats', 'universe', 'first_seen', 'fails')
TRUNCATED = 'the listing is truncated'
FAILED_NAMED = 20       # failed tickers named in a sweep line; every one is in fails/
STATUS_NAME = 'status.json'  # the recorder's own small status file: the only file the desk's watch reads
STATUS_MAX_BYTES = 256 << 10  # a status file larger than this is refused unread (it is a few KB)
HOURS_KEPT = 26         # hours of per-hour counts kept in the status file


def default_root() -> Path:
    """``<DESK_DATA_DIR>/kalshi_books``, or ``data/kalshi_books`` in a checkout."""
    base = os.environ.get('DESK_DATA_DIR')
    return (Path(base) if base else REPO / 'data') / 'kalshi_books'


def _compact(obj) -> str:
    return json.dumps(obj, separators=(',', ':'), ensure_ascii=False)


# ---------------------------------------------------------------- requests: spaced, backed off, counted

def _urlopen(url: str) -> tuple[int, bytes]:
    """One GET: ``(status, body)``; an HTTP error status is returned, a network failure raises ``OSError``."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT_S) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:300]


class Http:
    """Thread-safe GETs on ``BASE``: at least ``gap`` seconds after the previous request, every request held back
    after a 429, a 5xx or network error retried. ``opener`` (``url -> (status, body)``), ``clock`` (monotonic
    seconds) and ``sleep`` are injectable for tests; once ``stop`` is set no request is sent. Counts requests, bytes,
    429s and failures."""

    def __init__(self, opener: Callable[[str], tuple[int, bytes]] = _urlopen, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], object] | None = None, stop: threading.Event | None = None):
        self.stop = stop or threading.Event()
        self.opener, self.clock, self.sleep = opener, clock, sleep or self.stop.wait
        self.lock = threading.Lock()
        self.next_at = 0.0
        self.backoff = BACKOFF_FIRST
        self.requests = self.bytes = self.throttled = self.errors = 0

    def _wait(self, gap: float) -> None:
        with self.lock:
            now = self.clock()
            start = max(now, self.next_at)
            self.next_at = start + gap
        if start > now:
            self.sleep(start - now)

    def _throttle(self) -> None:
        with self.lock:
            self.throttled += 1
            self.next_at = max(self.next_at, self.clock() + self.backoff)
            self.backoff = min(self.backoff * 2, BACKOFF_CAP)

    def get(self, path: str, params: dict | None = None, gap: float = GAP_S) -> dict:
        """The decoded JSON object, or ``RuntimeError`` naming the last failure (never an empty answer)."""
        url = BASE + path + ('?' + urllib.parse.urlencode(params, doseq=True) if params else '')
        error = ''
        for attempt in range(RETRIES + 1):
            self._wait(gap)
            if self.stop.is_set():
                raise RuntimeError(f'Kalshi {path}: the recorder is stopping')
            try:
                status, body = self.opener(url)
            except (OSError, http.client.HTTPException) as e:
                status, body, error = None, b'', f'{type(e).__name__}: {str(e)[:120]}'
            with self.lock:
                self.requests += 1
                self.bytes += len(body)
            if status == 200:
                with self.lock:
                    self.backoff = BACKOFF_FIRST
                out = json.loads(body)
                if not isinstance(out, dict):
                    raise ValueError(f'Kalshi {path}: a JSON {type(out).__name__}, not an object')
                return out
            if status == 429:
                self._throttle()
                error = 'HTTP 429'
                continue
            if status is not None:
                error = f'HTTP {status}'
                if status < 500:
                    break  # a refusal (bad ticker list, gone endpoint) is not retried
            if attempt < RETRIES:
                self.sleep(min(BACKOFF_FIRST * 2 ** attempt, BACKOFF_CAP))
        with self.lock:
            self.errors += 1
        raise RuntimeError(f'Kalshi {path}: {error}')


# ---------------------------------------------------------------- parsing

def parse_book(ob: dict) -> tuple[str, list, list]:
    """One ``orderbooks`` item: ``(ticker, yes, no)``, each ladder the best ``DEPTH`` levels as sent (``[price, size]``
    strings, best price last; an empty side is ``[]``). ``ValueError`` for anything else."""
    if not isinstance(ob, dict) or not isinstance(ob.get('ticker'), str):
        raise ValueError('an order book without a ticker')
    book = {} if ob.get('orderbook_fp') is None else ob['orderbook_fp']
    if not isinstance(book, dict):
        raise ValueError(f"{ob['ticker']}: orderbook_fp is not an object")
    sides = []
    for key in ('yes_dollars', 'no_dollars'):
        ladder = book.get(key) or []
        if not isinstance(ladder, list) or not all(
                isinstance(lv, list) and len(lv) == 2 and all(isinstance(x, str) for x in lv) for lv in ladder):
            raise ValueError(f"{ob['ticker']}: {key} is not a list of [price, size] strings")
        sides.append(ladder[-DEPTH:])
    return ob['ticker'], sides[0], sides[1]


@dataclass(frozen=True)
class Candidate:
    ticker: str
    series: str
    category: str
    close_time: str
    volume_24h: float
    event_ticker: str = ''
    open_time: str = ''
    expected_expiration_time: str = ''
    price_level_structure: str = ''


def series_of(event_ticker: str, cats: dict) -> str | None:
    """The series of an event ticker among ``cats``: its head (``KXFEDDECISION-26DEC`` -> ``KXFEDDECISION``), or ``KX``
    + its head for the legacy tickers (``CHINAUSGDP`` -> ``KXCHINAUSGDP``); None outside ``cats``."""
    head = event_ticker.split('-', 1)[0]
    return head if head in cats else ('KX' + head if 'KX' + head in cats else None)


def candidate(m: dict, cats: dict, series: str | None = None) -> Candidate | None:
    """A listed market as a ``Candidate`` when it is open and its series is in ``cats`` (never a KXMVE combo)."""
    ticker, event = m.get('ticker'), m.get('event_ticker')
    if not isinstance(ticker, str) or not isinstance(event, str) or ticker.startswith(EXCLUDED_PREFIX):
        return None
    if m.get('status') not in ('active', 'open'):
        return None
    series = series or series_of(event, cats)
    if series is None or series not in cats:
        return None
    try:
        vol = float(m.get('volume_24h_fp') or 0)
    except (TypeError, ValueError):
        vol = 0.0
    text = lambda k: str(m.get(k) or '')  # noqa: E731
    return Candidate(ticker, series, cats[series], text('close_time'), vol, event, text('open_time'),
                     text('expected_expiration_time'), text('price_level_structure'))


def _rank(c: Candidate):
    return (c.series not in PINNED_SERIES, -c.volume_24h, c.close_time, c.ticker)


def select(cands, cap: int = CAP) -> tuple[list[Candidate], dict[str, tuple[float, str]]]:
    """The frozen rule: ``(kept, status)``. Every pinned candidate and every one with ``volume_24h >=
    MIN_VOLUME_24H``; only when they are more than ``cap`` are they ranked (``_rank``: pinned first, then volume
    descending, the soonest close, the ticker) and cut. ``kept`` is sorted by ticker; ``status`` maps every
    candidate to ``(volume_24h, 'kept' | 'low' | 'cap')``. A market listed twice counts once (its higher volume)."""
    uniq: dict[str, Candidate] = {}
    for c in cands:
        if c.ticker not in uniq or c.volume_24h > uniq[c.ticker].volume_24h:
            uniq[c.ticker] = c
    wanted = sorted((c for c in uniq.values() if c.series in PINNED_SERIES or c.volume_24h >= MIN_VOLUME_24H), key=_rank)
    kept = wanted[:cap]
    names = {c.ticker for c in kept}
    status = {t: (c.volume_24h, 'kept' if t in names else
                  'cap' if c.series in PINNED_SERIES or c.volume_24h >= MIN_VOLUME_24H else 'low')
              for t, c in uniq.items()}
    return sorted(kept, key=lambda c: c.ticker), status


# ---------------------------------------------------------------- listing

def read_series(http: Http) -> dict[str, list]:
    """``{series: [category, fee_type, fee_multiplier]}`` for every series the ``/series?category=`` reads of
    ``CATEGORIES`` return (Kalshi also returns series that only list the category among theirs; their own category is
    kept). A read with none of the three categories is a failure."""
    out = {}
    for cat in CATEGORIES:
        for s in http.get('/series', {'category': cat}, gap=LIST_GAP_S).get('series') or []:
            t = s.get('ticker') if isinstance(s, dict) else None
            if isinstance(t, str):
                out[t] = [s.get('category'), s.get('fee_type'), s.get('fee_multiplier')]
    if not any(v[0] in CATEGORIES for v in out.values()):
        raise RuntimeError('Kalshi /series: no series in ' + ', '.join(CATEGORIES))
    return out


def categories_of(series: dict[str, list]) -> dict[str, str]:
    """``{series: category}`` of the series whose own category is one of ``CATEGORIES`` (never KXMVE)."""
    return {t: v[0] for t, v in series.items() if v[0] in CATEGORIES and not t.startswith(EXCLUDED_PREFIX)}


def series_categories(http: Http) -> dict[str, str]:
    """``categories_of(read_series(http))``."""
    return categories_of(read_series(http))


def _paged(http: Http, path: str, params: dict, key: str) -> Iterator[dict]:
    cursor, pages = None, 0
    while True:
        d = http.get(path, {**params, **({'cursor': cursor} if cursor else {})}, gap=LIST_GAP_S)
        pages += 1
        yield from (x for x in d.get(key) or [] if isinstance(x, dict))
        cursor = d.get('cursor')
        if not cursor:
            return
        if pages >= MAX_PAGES:
            raise RuntimeError(f'Kalshi {path}: more than {MAX_PAGES} pages, {TRUNCATED}')


def window_candidates(http: Http, cats: dict, now_s: int) -> list[Candidate]:
    """Open markets of ``WINDOW_CATEGORIES`` series closing within ``HORIZON_S``: one paged listing, a page at a time."""
    params = {'status': 'open', 'limit': LIST_PAGE, 'min_close_ts': now_s, 'max_close_ts': now_s + HORIZON_S,
              'mve_filter': 'exclude'}
    out = []
    for m in _paged(http, '/markets', params, 'markets'):
        c = candidate(m, cats)
        if c is not None and c.category in WINDOW_CATEGORIES:
            out.append(c)
    return out


def pinned_candidates(http: Http, cats: dict) -> list[Candidate]:
    """Every open market of ``PINNED_SERIES`` (category from ``/series``; Economics if Kalshi stops listing it)."""
    out, cats = [], {**cats, **{s: cats.get(s, 'Economics') for s in PINNED_SERIES}}
    for s in PINNED_SERIES:
        for m in _paged(http, '/markets', {'series_ticker': s, 'status': 'open', 'limit': LIST_PAGE}, 'markets'):
            c = candidate(m, cats, s)
            if c is not None:
                out.append(c)
    return out


def mentions_candidates(http: Http, cats: dict) -> list[Candidate]:
    """Every open market of every open event of a Mentions series, whatever its close."""
    events = [(e['event_ticker'], e['series_ticker'])
              for e in _paged(http, '/events', {'status': 'open', 'limit': EVENTS_PAGE}, 'events')
              if isinstance(e.get('event_ticker'), str) and cats.get(e.get('series_ticker')) == 'Mentions']
    out = []
    for event, series in events:
        for m in _paged(http, '/markets', {'event_ticker': event, 'status': 'open', 'limit': LIST_PAGE}, 'markets'):
            c = candidate(m, cats, series)
            if c is not None:
                out.append(c)
    return out


# ---------------------------------------------------------------- files

def day_of(ms: int) -> str:
    return liq.day_of(ms)


def iso(ms: int | None) -> str | None:
    return liq.iso(ms)


class Store:
    """Append-only day files under ``root``. A file is checked once per process for a torn last line (a kill
    mid-write) and gets the missing newline before anything is appended, so lines never merge."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.day = None
        self.checked: set[Path] = set()
        self.lock = threading.Lock()

    def roll(self, ms: int) -> str:
        day = day_of(ms)
        if day != self.day:
            for name in FOLDERS:
                (self.root / name).mkdir(parents=True, exist_ok=True)
                liq.compact_days(self.root / name, day)
            self.day = day
            self.checked.clear()
        return day

    def append(self, folder: str, ms: int, lines: list[str]) -> None:
        if not lines:
            return
        with self.lock:  # the sweep and the re-list both write
            path = self.root / folder / f'{self.roll(ms)}.ndjson'
            with path.open('ab') as f:
                if path not in self.checked:
                    self.checked.add(path)
                    if f.tell() > 0:
                        with path.open('rb') as r:
                            r.seek(-1, os.SEEK_END)
                            if r.read(1) != b'\n':
                                f.write(b'\n')
                f.write(''.join(line + '\n' for line in lines).encode('utf-8'))


def free_mb(root: Path) -> int:
    return shutil.disk_usage(root).free // (1 << 20)


# ---------------------------------------------------------------- the recorder

class Recorder:
    """One recorder: ``run`` resumes the last saved universe, starts the re-list thread and sweeps every ``SWEEP_S``
    until ``stop``. ``http``, ``clock`` (wall seconds) and ``free`` (MB free on the volume) are injectable for tests."""

    def __init__(self, root: Path, stop: threading.Event | None = None, http: Http | None = None,
                 clock: Callable[[], float] = time.time, free: Callable[[Path], int] = free_mb, cap: int = CAP):
        self.root, self.stop = Path(root), stop or threading.Event()
        self.http = http or Http(stop=self.stop)
        self.clock, self.free, self.cap = clock, free, cap
        self.store = Store(self.root)
        self.lock = threading.Lock()
        self.universe: list[str] = []   # tickers, sorted: the ``kept`` list of the relist line ``relisted_at``
        self.relisted_at = None         # ms of that relist line
        self.relist_error = None        # the last re-list's failure, until one succeeds
        self.last: dict[str, int] = {}  # ticker -> hash of the book last written this process
        self.series: dict[str, list] = {}
        self.series_at = None
        self.seen: set[str] | None = None  # tickers with a first_seen line (loaded at the first re-list)
        self.session = None
        self.rows_today = 0
        self.rows_day = None
        self.covered: set[int] | None = None  # covered hour starts (ms), loaded from status.json at the first line
        self.hour_beats: dict[int, int] = {}
        self.span = self.span_last = None
        self.last_sweep: dict | None = None

    def now_ms(self) -> int:
        return int(self.clock() * 1000)

    # ---- the universe

    def resume(self) -> bool:
        """Take the universe of the newest ``relist`` line of today or yesterday, so a restart sweeps at once."""
        t = self.now_ms()
        last = None
        for rec in _records(self.root / 'universe', [day_of(t - 86_400_000), day_of(t)], marker='"event":"relist"'):
            if rec.get('event') == 'relist' and isinstance(rec.get('kept'), list) and (last is None or rec['t'] > last['t']):
                last = rec
        if not last or not last['kept']:
            return False
        with self.lock:
            self.universe, self.relisted_at = sorted(k for k in last['kept'] if isinstance(k, str)), last['t']
        return True

    def _load_seen(self) -> set[str]:
        t = self.now_ms()
        days = [day_of(t - d * 86_400_000) for d in range(SEEN_DAYS, -1, -1)]
        return {r['ticker'] for r in _records(self.root / 'first_seen', days) if isinstance(r.get('ticker'), str)}

    def relist(self) -> dict:
        """Re-list the universe and swap it in; writes ``series`` (when read), ``first_seen`` for new tickers and the
        ``relist`` line. A failure raises (the old universe stays)."""
        t = self.now_ms()
        if self.series_at is None or t - self.series_at >= SERIES_S * 1000:
            self.series, self.series_at = read_series(self.http), t
            self.store.append('universe', t, [_compact({'t': t, 'at': iso(t), 'event': 'series', 'series': self.series})])
        cats = categories_of(self.series)
        cands = (window_candidates(self.http, cats, t // 1000) + pinned_candidates(self.http, cats)
                 + mentions_candidates(self.http, cats))
        kept, status = select(cands, self.cap)
        if not kept:
            raise RuntimeError('the re-list kept no market in ' + ', '.join(CATEGORIES))
        if self.seen is None:
            self.seen = self._load_seen()
        new = [c for c in kept if c.ticker not in self.seen]
        self.store.append('first_seen', t, [_compact({
            't': t, 'at': iso(t), 'event': 'first_seen', 'ticker': c.ticker, 'event_ticker': c.event_ticker,
            'series': c.series, 'category': c.category, 'open_time': c.open_time, 'close_time': c.close_time,
            'expected_expiration_time': c.expected_expiration_time, 'price_level_structure': c.price_level_structure,
            'fee_type': (self.series.get(c.series) or [None, None, None])[1],
            'fee_multiplier': (self.series.get(c.series) or [None, None, None])[2]}) for c in new])
        self.seen = (self.seen & set(status)) | {c.ticker for c in new}  # bounded by the candidates
        tickers = [c.ticker for c in kept]
        rec = {'t': t, 'at': iso(t), 'event': 'relist',
               'rule': {'min_volume_24h': MIN_VOLUME_24H, 'cap': self.cap, 'horizon_s': HORIZON_S,
                        'pinned': list(PINNED_SERIES), 'categories': list(CATEGORIES)},
               'candidates_count': len(status), 'kept_count': len(kept),
               'capped': sum(1 for _, s in status.values() if s == 'cap'),
               'by_category': {cat: sum(1 for c in kept if c.category == cat) for cat in CATEGORIES},
               'pinned': sum(1 for c in kept if c.series in PINNED_SERIES), 'first_seen': len(new),
               'kept': tickers, 'candidates': [[k, v, s] for k, (v, s) in sorted(status.items())]}
        self.store.append('universe', t, [_compact(rec)])
        with self.lock:
            self.universe, self.relisted_at, self.relist_error = tickers, t, None
            names = set(tickers)
            self.last = {k: h for k, h in self.last.items() if k in names}
        return rec

    def relist_loop(self) -> None:
        failures = 0
        while not self.stop.is_set():
            try:
                self.relist()
                failures, wait = 0, RELIST_S
            except Exception as e:  # noqa: BLE001 - a failed re-list is its line; the old universe stays
                failures += 1
                reason = f'{type(e).__name__}: {e}'[:300]
                self.relist_error = reason
                # #3511: a truncated listing is not re-downloaded within the hour; other failures back off to it.
                wait = RELIST_S if TRUNCATED in reason else min(RELIST_RETRY_S * 2 ** (failures - 1), RELIST_S)
                t = self.now_ms()
                try:
                    self.store.append('universe', t, [_compact({'t': t, 'at': iso(t), 'event': 'relist_failed',
                                                                'reason': reason, 'retry_s': wait})])
                except OSError:
                    pass
            self.stop.wait(wait)

    # ---- the sweep

    def sweep(self) -> dict:
        """Read every book of the universe once; write the changed ones and the sweep's line. Returns the line."""
        start = self.now_ms()
        with self.lock:
            tickers, relist_t = list(self.universe), self.relisted_at
        polled, failed, pending, reasons, batches = 0, [], {}, [], []
        for i in range(0, len(tickers), BATCH):
            chunk = tickers[i:i + BATCH]
            sent = self.now_ms()
            try:
                d = self.http.get('/markets/orderbooks', {'tickers': chunk})
                books = {}
                for ob in d.get('orderbooks') or []:
                    try:
                        k, yes, no = parse_book(ob)
                    except ValueError as e:
                        reasons.append(f'ValueError: {e}'[:160])
                        continue
                    books[k] = (yes, no)
            except (RuntimeError, ValueError) as e:
                batches.append([sent, self.now_ms(), 0, i, i + len(chunk)])
                failed += chunk
                reasons.append(str(e)[:160])
                continue
            got = self.now_ms()
            batches.append([sent, got, 1, i, i + len(chunk)])
            for k in chunk:
                if k not in books:
                    failed.append(k)
                    continue
                polled += 1
                yes, no = books[k]
                h = hash(_compact([yes, no]))
                if self.last.get(k) != h:
                    pending[k] = (h, f'{{"t":{sent},"r":{got},"k":{_compact(k)},"yes":{_compact(yes)},'
                                     f'"no":{_compact(no)}}}')
        written, reason = False, None
        if pending:
            floor_left = self.free(self.root)
            if floor_left < FREE_FLOOR_MB:
                reason = f'disk floor: {floor_left} MB free on the volume, under {FREE_FLOOR_MB} MB; no book written'
            else:
                self.store.append('books', start, [line for _, line in pending.values()])
                written = True
                with self.lock:  # a market a re-list dropped meanwhile keeps no hash
                    names = set(self.universe)
                    self.last.update((k, h) for k, (h, _) in pending.items() if k in names)
        day = day_of(start)
        if self.rows_day != day:
            self.rows_day, self.rows_today = day, 0
        self.rows_today += len(pending) if written else 0
        if reason is None and (not tickers or polled < OK_SHARE * len(tickers)):
            reason = (f'{polled} of {len(tickers)} books read' + (f': {reasons[0]}' if reasons else '')
                      if tickers else 'no universe yet')
        end = self.now_ms()
        if failed:  # every failed ticker, for the study, in a file the desk's watch never reads
            self.store.append('fails', end, [_compact({'t': end, 'start': start, 'session': self.session,
                                                       'relist_t': relist_t, 'failed': len(failed),
                                                       'failed_tickers': failed})])
        rec = {'t': end, 'at': iso(end), 'start': start, 'event': 'miss' if reason else 'beat', 'session': self.session,
               'universe': len(tickers), 'relist_t': relist_t, 'relist_error': self.relist_error, 'polled': polled,
               'changed': len(pending) if written else 0, 'failed': len(failed), 'failed_tickers': failed[:FAILED_NAMED],
               'batches': batches, 'rows_today': self.rows_today, 'ms': end - start, 'requests': self.http.requests,
               'bytes': self.http.bytes, 'throttled': self.http.throttled, **({'reason': reason[:300]} if reason else {})}
        self.store.append('beats', end, [_compact(rec)])
        self.note(rec)
        return rec

    def beat(self, event: str, reason: str | None = None) -> None:
        t = self.now_ms()
        rec = {'t': t, 'at': iso(t), 'event': event, 'session': self.session, 'universe': len(self.universe),
               'relist_t': self.relisted_at, 'rows_today': self.rows_today, **({'reason': reason[:300]} if reason else {})}
        self.store.append('beats', t, [_compact(rec)])
        self.note(rec)

    # ---- the status file: what the desk's watch reads, bounded whatever the day files hold

    def _load_status(self) -> None:
        old = read_status(self.root) or {}
        self.covered = {int(h) for h in old.get('covered_hours') or [] if isinstance(h, int)}
        self.hour_beats = {int(h): n for h, n in (old.get('beats_per_hour') or {}).items()
                           if str(h).isdigit() and isinstance(n, int)}
        self.span = self.span_last = None  # a new process starts a new span (liquidations.intervals)
        self.last_sweep = old.get('last_sweep')

    def note(self, rec: dict) -> None:
        """Fold one heartbeat line into the coverage state and rewrite ``status.json`` (atomically). Spans as
        ``liquidations.intervals``: ``up`` opens one, a ``beat`` within ``BEAT_GAP_S`` of the last extends it (else
        opens one), ``down`` extends then ends it, ``miss`` ends it; an hour is covered once a span runs over all of it."""
        if self.covered is None:
            self._load_status()
        t, event = rec['t'], rec['event']
        gap_ok = self.span_last is not None and t - self.span_last <= BEAT_GAP_S * 1000
        if event == 'up':
            self.span, self.span_last = t, t
        elif event in ('beat', 'down'):
            if self.span is None or not gap_ok:
                self.span = t if event == 'beat' else None
            if self.span is not None:
                h = -(-self.span // liq.HOUR_MS) * liq.HOUR_MS
                while h + liq.HOUR_MS <= t:
                    self.covered.add(h)
                    h += liq.HOUR_MS
                self.span_last = t
            if event == 'down':
                self.span = self.span_last = None
        else:
            self.span = self.span_last = None
        if event == 'beat':
            hour = t // liq.HOUR_MS * liq.HOUR_MS
            self.hour_beats[hour] = self.hour_beats.get(hour, 0) + 1
        keep_from = t // liq.HOUR_MS * liq.HOUR_MS - HOURS_KEPT * liq.HOUR_MS
        self.covered = {h for h in self.covered if h >= keep_from}
        self.hour_beats = {h: n for h, n in self.hour_beats.items() if h >= keep_from}
        if event in ('beat', 'miss'):
            self.last_sweep = {k: rec.get(k) for k in ('t', 'event', 'universe', 'relist_t', 'relist_error', 'polled',
                                                       'failed', 'ms', 'rows_today', 'reason')}
        state = {'t': t, 'at': iso(t), 'event': event, 'session': rec.get('session'), 'reason': rec.get('reason'),
                 'last_sweep': self.last_sweep, 'covered_hours': sorted(self.covered),
                 'beats_per_hour': {str(h): n for h, n in sorted(self.hour_beats.items())}}
        tmp = self.root / (STATUS_NAME + '.tmp')
        self.root.mkdir(parents=True, exist_ok=True)
        tmp.write_text(_compact(state), encoding='utf-8')
        os.replace(tmp, self.root / STATUS_NAME)

    def run(self) -> None:
        """Resume the saved universe, re-list in a thread, then sweep every ``SWEEP_S`` until ``stop`` (without a saved
        universe the first sweep waits for the first re-list)."""
        self.resume()
        lister = threading.Thread(target=self.relist_loop, name='kbooks-relist', daemon=True)
        lister.start()
        while not self.universe and not self.stop.wait(1.0):
            pass
        if self.stop.is_set():
            return
        self.session = self.now_ms()
        self.beat('up')
        next_at = time.monotonic()
        while not self.stop.is_set():
            try:
                self.sweep()
            except Exception as e:  # noqa: BLE001 - a recorder never dies of a sweep: the failure is its miss line
                try:
                    self.beat('miss', f'{type(e).__name__}: {e}')
                except OSError:
                    pass
            next_at += SWEEP_S
            now = time.monotonic()
            if next_at < now:  # a sweep that overran: the next starts now, not in a burst of catch-ups
                next_at = now
            self.stop.wait(next_at - now)
        try:
            self.beat('down', 'stopped')
        except OSError:
            pass
        lister.join(RELIST_RETRY_S)


# ---------------------------------------------------------------- the read side: loader, coverage, status

def _days(first: str, last: str) -> list[str]:
    d, end, out = date.fromisoformat(first), date.fromisoformat(last), []
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _records(folder: Path, days, marker: str | None = None) -> Iterator[dict]:
    """The JSON lines of ``days`` in ``folder``, plain or gzipped; ``marker``: only lines holding that text are parsed."""
    for day in days:
        for path, opener in ((folder / f'{day}.ndjson.gz', gzip.open), (folder / f'{day}.ndjson', open)):
            if not path.exists():
                continue
            with opener(path, 'rt', encoding='utf-8') as f:
                for line in f:
                    if marker is not None and marker not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue  # a torn line from a kill mid-write
                    if isinstance(rec, dict) and isinstance(rec.get('t'), int):
                        yield rec


def read_books(root: Path, first: str, last: str, tickers=None) -> Iterator[dict]:
    """The recorded books of UTC days ``first``..``last`` (``YYYY-MM-DD``, inclusive), oldest first: ``{t, r, k, yes,
    no}`` (``t`` request sent, ``r`` response received, ms; ``yes``/``no``: ``[[price, size], ...]`` strings, best
    price last). A book is unchanged between two of its rows while the sweeps between them polled it (``read_sweeps``:
    its batch ok); ``tickers`` keeps only those markets."""
    keep = set(tickers) if tickers is not None else None
    for rec in _records(Path(root) / 'books', _days(first, last)):
        if keep is None or rec.get('k') in keep:
            yield rec


def read_sweeps(root: Path, first: str, last: str) -> list[dict]:
    """Every heartbeat line (``up``, ``beat``, ``miss``, ``down``) of the days, oldest first."""
    return sorted(_records(Path(root) / 'beats', _days(first, last)), key=lambda r: r['t'])


def read_universe(root: Path, first: str, last: str) -> list[dict]:
    """Every ``relist``, ``relist_failed`` and ``series`` line of the days, oldest first."""
    return sorted(_records(Path(root) / 'universe', _days(first, last)), key=lambda r: r['t'])


def read_first_seen(root: Path, first: str, last: str) -> dict[str, dict]:
    """``{ticker: its first first_seen line}`` of the days (the earliest wins)."""
    out: dict[str, dict] = {}
    for rec in sorted(_records(Path(root) / 'first_seen', _days(first, last)), key=lambda r: r['t']):
        out.setdefault(rec.get('ticker'), rec)
    return out


def read_fails(root: Path, first: str, last: str) -> dict[int, list[str]]:
    """``{sweep end ms: every ticker that sweep failed}`` for the days: the full lists behind each sweep line's
    ``failed`` count and its ``FAILED_NAMED`` sample (``fails/``; a sweep that failed none has no line)."""
    return {r['t']: list(r.get('failed_tickers') or []) for r in _records(Path(root) / 'fails', _days(first, last))}


def _spans(beats: list[dict]) -> list[tuple[int, int]]:
    # Only full sweeps count: up and beat extend a span; miss, down and anything else end it (liquidations.intervals).
    return liq.intervals(beats, BEAT_GAP_S * 1000)


def coverage(root: Path, start_ms: int, end_ms: int) -> dict:
    """Hours of ``[start_ms, end_ms)`` complete by ``end_ms``, how many were recorded, and which were not."""
    beats = read_sweeps(root, day_of(start_ms - 86_400_000), day_of(end_ms))
    hours = list(range(-(-start_ms // liq.HOUR_MS) * liq.HOUR_MS, end_ms - liq.HOUR_MS + 1, liq.HOUR_MS))
    covered = set(liq.covered_hours(_spans(beats), start_ms, end_ms))
    missing = [iso(h) for h in hours if h not in covered]
    return {'from': iso(start_ms), 'to': iso(end_ms), 'hours': len(hours), 'covered': len(covered),
            'share': round(len(covered) / len(hours), 4) if hours else None, 'uncovered': missing[:48],
            'uncovered_count': len(missing)}


def disk(root: Path, free: Callable[[Path], int] = free_mb) -> dict:
    """The recorder's folder size and the volume's free space; ``warn`` names a bound passed (nothing is deleted)."""
    root = Path(root)
    size = sum(p.stat().st_size for name in FOLDERS if (root / name).is_dir() for p in (root / name).iterdir())
    left = free(root) if root.exists() else None
    warn = []
    if size >= WARN_MB << 20:
        warn.append(f'kalshi_books holds {size >> 20} MB, over {WARN_MB} MB')
    if left is not None and left < FREE_FLOOR_MB:
        warn.append(f'{left} MB free on the volume, under {FREE_FLOOR_MB} MB: books are not written')
    return {'bytes': size, 'free_mb': left, 'warn': warn}


def read_status(root: Path) -> dict | None:
    """The recorder's ``status.json``, or None when it is missing, larger than ``STATUS_MAX_BYTES`` or unreadable. The
    one file the desk's watch reads: its size is bounded by the recorder, never by the day files (#3504 risk review)."""
    path = Path(root) / STATUS_NAME
    try:
        with path.open('rb') as f:
            data = f.read(STATUS_MAX_BYTES + 1)
    except OSError:
        return None
    if len(data) > STATUS_MAX_BYTES:
        return None
    try:
        out = json.loads(data)
    except ValueError:
        return None
    return out if isinstance(out, dict) and isinstance(out.get('t'), int) else None


def status(root: Path, now_ms: int | None = None, free: Callable[[Path], int] = free_mb) -> dict:
    """The recorder's state from ``status.json`` alone (``read_status``; never a day file, so the trader process that
    runs this every minute holds a few KB whatever the recorder wrote): ``connected`` (an ``up`` or ``beat`` within
    ``DOWN_GRACE_S``) or ``down`` with ``reason`` (the last miss's, or how long the heartbeat is silent); the last
    sweep's counts, the universe's age (``universe_age_s``; ``stale`` past ``STALE_UNIVERSE_S``, with the last
    re-list's failure), rows today, the last 24 complete hours' coverage and ``disk``. Counts only."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    root = Path(root)
    end = now_ms // liq.HOUR_MS * liq.HOUR_MS
    last = read_status(root)
    sweep = (last or {}).get('last_sweep') or {}
    age = None if last is None else round((now_ms - last['t']) / 1000)
    healthy = last is not None and last.get('event') in ('up', 'beat') and age <= DOWN_GRACE_S
    if healthy:
        reason = None
    elif last is None:
        reason = 'no heartbeat yet' if not (root / STATUS_NAME).exists() else 'status file unreadable'
    elif last.get('event') in ('miss', 'down'):
        reason = last.get('reason') or last['event']
    else:
        reason = f'no heartbeat for {age} s'
    relist_t = sweep.get('relist_t')
    universe_age = round((now_ms - relist_t) / 1000) if isinstance(relist_t, int) else None
    covered = [h for h in (last or {}).get('covered_hours') or []
               if isinstance(h, int) and end - 24 * liq.HOUR_MS <= h and h + liq.HOUR_MS <= end]
    sweep_t = sweep.get('t')
    return {'as_of': iso(now_ms), 'root': str(root), 'state': 'connected' if healthy else 'down', 'reason': reason,
            'session_since': iso(last.get('session')) if healthy else None,
            'last_beat_at': iso(last['t']) if last else None, 'last_beat_age_s': age,
            'universe': sweep.get('universe'), 'relisted_at': iso(relist_t), 'universe_age_s': universe_age,
            'stale': universe_age is not None and universe_age > STALE_UNIVERSE_S,
            'relist_error': sweep.get('relist_error'), 'sweep_ms': sweep.get('ms'),
            'polled': sweep.get('polled'), 'failed': sweep.get('failed'),
            'rows_today': sweep.get('rows_today') or 0 if isinstance(sweep_t, int) and day_of(sweep_t) == day_of(now_ms) else 0,
            'hours_covered_24h': len(covered), 'hours_24h': 24, 'disk': disk(root, free)}


# ---------------------------------------------------------------- the runner

def run_forever(root: Path, stop: threading.Event | None = None, wait_s: float = liq.CLAIM_WAIT_S) -> int:
    """``run``: wait for the one-writer lock on ``root`` (``liquidations.claim``), then record until ``stop``."""
    stop = stop or threading.Event()
    held = liq.claim(root)
    if held is None:
        print(f'another process records {root}: waiting for its lock', flush=True)
    while held is None and not stop.wait(wait_s):
        held = liq.claim(root)
    if held is None:
        return 0
    try:
        Recorder(root, stop).run()
    finally:
        held.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m lab.marketdata.kalshi_books', description=__doc__.split('\n')[0])
    ap.add_argument('--root', type=Path, default=None, help='default: <DESK_DATA_DIR>/kalshi_books')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('run', help='record in the foreground until interrupted')
    sub.add_parser('status', help='state, last sweep, universe age, rows today, last 24 h coverage, disk')
    cov = sub.add_parser('coverage', help='recorded hours between two UTC dates (from inclusive, to exclusive)')
    cov.add_argument('--from', dest='start', required=True)
    cov.add_argument('--to', dest='end', required=True)
    args = ap.parse_args(argv)
    root = args.root or default_root()
    if args.cmd == 'run':
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):  # docker stop, Ctrl-C: a clean ``down stopped`` line
            signal.signal(sig, lambda *_: stop.set())
        return run_forever(root, stop)
    if args.cmd == 'status':
        print(json.dumps(status(root), indent=1))
        return 0
    ms = lambda d: int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() * 1000)  # noqa: E731
    print(json.dumps(coverage(root, ms(args.start), min(ms(args.end), int(time.time() * 1000))), indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
