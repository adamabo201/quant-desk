"""Market-data plane (docs/archive/PROGRAM.md (in git history) workstream B): one read-only MAINNET public data layer across venues.

Principle "production data, demo execution": signals, fair values, UI prices and cost estimates read mainnet
public data from here; demo accounts only execute, and each demo fill is recorded next to the mainnet mid
(``lab.marketdata.fills``). Nothing in this package places, cancels or signs anything.

    quote(venue, symbol)             -> Ticker   bid/ask/last, top-of-book sizes (base units), venue time
    book(venue, symbol, depth)       -> Book     top levels, sizes in base units
    funding(venue, symbol)           -> Funding  current rate per interval, interval hours, next settlement
    funding_history(venue, symbol)   -> [FundingRate]
    bars(venue, symbol, timeframe)   -> [Bar]    OHLCV, oldest first
    lab.marketdata.cross.snapshot('BTC')         every venue's mid, spread, funding and basis vs a spot index

Symbols are ccxt-style unified symbols: ``BTC/USDT`` (spot), ``BTC/USDT:USDT`` (linear perp),
``BTC/USD:USD`` (Kraken Futures), ``BTC/USDC:USDC`` (Hyperliquid); Alpaca takes ``BTC/USD`` or ``SPY``, Kalshi a
market ticker. Venues: ``okx``, ``binance`` (spot api.binance.com; perps fapi), ``bybit``, ``coinbase`` (spot),
``kraken`` (spot; perps on Kraken Futures), ``hyperliquid`` (perps), ``alpaca`` (existing client, needs its
data keys), ``kalshi`` (production public API).

Transport: ``rest`` (default) is plain HTTP to each venue's public endpoints, stdlib only, the same choice
``lab.scanners.engine`` made for its BRTI tickers. ``ccxt`` (``LAB_MARKETDATA_TRANSPORT=ccxt`` or ``transport='ccxt'``)
uses keyless ccxt clients for breadth in research. It is imported lazily, loads only the market type it needs
and caches that metadata on disk. ccxt is in requirements.txt for the OKX perps job (lab/trading/perps.py), but this
package never imports it on the REST path: importing ccxt costs about 68 MB of RSS.

Every request is time-bounded (``TIMEOUT``) and throttled per host (``HOST_GAP``). A host that answers
403/451 (region block) is skipped for ``BLOCK_BACKOFF``, and one that answers 429/5xx for ``ERROR_BACKOFF``.
Results sit in a small bounded in-process cache (``cached``). Instrument metadata that rarely changes (OKX
contract values, Binance funding intervals, ccxt markets) is cached on disk under ``data/cache/marketdata``.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from lab.core import fsio
from lab.paths import REPO as ROOT
from lab.venues import Bar, Book, FundingRate, Unsupported  # noqa: F401  (the shared normalised shapes)

CACHE_DIR = Path(os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache')) / 'marketdata'  # as lab.data.loaders.CACHE
TIMEOUT = 4.0              # seconds per HTTP request
HOST_GAP = 0.05            # seconds between two requests to one host (public limits are 10-20 req/s)
BLOCK_BACKOFF = 900        # seconds a host that refused us by region (403/451) is skipped
ERROR_BACKOFF = 30         # seconds a host that answered 429 or 5xx is skipped
META_TTL = 24 * 3600       # seconds instrument metadata on disk stays fresh
MAX_ENTRIES = 512          # in-process cache entries (each a quote, a funding rate or a short list)
USER_AGENT = 'research-desk-marketdata'
VENUES = ('okx', 'binance', 'bybit', 'coinbase', 'kraken', 'hyperliquid', 'alpaca', 'kalshi')
TRANSPORTS = ('rest', 'ccxt')
TIMEFRAMES = ('1m', '5m', '15m', '1h', '4h', '1d')
TF_SECONDS = {'1m': 60, '5m': 300, '15m': 900, '1h': 3600, '4h': 14400, '1d': 86400}


class SourceError(RuntimeError):
    """A venue's public endpoint failed, refused us or is in backoff."""


# ------------------------------------------------------------------ normalised shapes

@dataclass(frozen=True)
class Ticker:
    venue: str
    symbol: str
    bid: float | None
    ask: float | None
    last: float | None = None
    bid_size: float | None = None     # base units (coins, shares, contracts for Kalshi)
    ask_size: float | None = None
    ts: int | None = None             # venue time of the quote, epoch ms (None when the venue gives none)
    fetched: int | None = None        # when we read it, epoch ms
    mark: float | None = None
    index: float | None = None

    @property
    def mid(self) -> float | None:
        return (self.bid + self.ask) / 2 if self.bid and self.ask and self.ask >= self.bid else None

    @property
    def spread_bp(self) -> float | None:
        m = self.mid
        return (self.ask - self.bid) / m * 1e4 if m else None

    @property
    def time(self) -> int | None:
        """The quote's time: the venue's own when it gives one, else when we read it."""
        return self.ts or self.fetched


@dataclass(frozen=True)
class Funding:
    venue: str
    symbol: str
    rate: float                       # current (predicted) rate for the running interval, as a fraction
    interval_h: float                 # hours between settlements
    next_ts: int | None = None        # next settlement, epoch ms
    ts: int | None = None             # venue time of the reading, epoch ms
    mark: float | None = None
    index: float | None = None

    @property
    def rate_8h(self) -> float:
        """The rate scaled to an 8-hour interval, to compare venues that settle hourly (Hyperliquid, Kraken)."""
        return self.rate * 8 / self.interval_h

    @property
    def apr(self) -> float:
        return self.rate * 8760 / self.interval_h


# ------------------------------------------------------------------ time helpers

def now_ms() -> int:
    return int(time.time() * 1000)


def iso(ms: int | float | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def parse_ms(stamp) -> int | None:
    """Epoch ms from an ISO string (nanosecond fractions allowed), epoch seconds or epoch ms."""
    if stamp in (None, ''):
        return None
    if isinstance(stamp, (int, float)) or str(stamp).isdigit():
        x = float(stamp)
        return int(x if x > 1e11 else x * 1000)
    s = str(stamp).replace('Z', '+00:00')
    if '.' in s:  # Python parses at most 6 fractional digits
        head, rest = s.split('.', 1)
        digits = ''.join(ch for ch in rest if ch.isdigit())
        tz = rest[len(digits):]
        s = f'{head}.{digits[:6]}{tz}'
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float('inf') else None


# ------------------------------------------------------------------ HTTP: throttled, time-bounded, backoff per host

_host_lock = threading.Lock()
_host_next: dict[str, float] = {}
_host_block: dict[str, tuple[float, str]] = {}
_host_stats: dict[str, dict] = {}   # per host: request and error times, last success, last error (``host_stats``)
STATS_KEEP = 4000                   # request times kept per host (at most one per HOST_GAP: > 3 minutes)
# The web process in split mode (terminal/split.py): the trader's last published ``host_stats``, which its feeds fill.
_published_hosts: dict[str, dict] = {}


def _note(host: str, error: str | None = None) -> None:
    """Count one request to ``host`` (and its failure) for ``lab.marketdata.health``."""
    with _host_lock:
        s = _host_stats.setdefault(host, {'requests': deque(maxlen=STATS_KEEP), 'errors': deque(maxlen=STATS_KEEP),
                                          'ok_at': None, 'error': None, 'error_at': None})
        t = time.time()
        s['requests'].append(t)
        if error is None:
            s['ok_at'] = t
        else:
            s['errors'].append(t)
            s['error'], s['error_at'] = error, t


def host_stats(now: float | None = None) -> dict[str, dict]:
    """{host: {requests_1m, errors_1h, ok_at, error, error_at, blocked}} of every host the REST transport has asked
    (epoch seconds). Hosts not asked since the process started are absent. In the web process of a split deployment,
    the trader's published rows (``load_host_stats``) come first and this process's own asks are added beside them."""
    now = now or time.time()
    with _host_lock:
        published = {h: dict(r) for h, r in _published_hosts.items()}
        out = {h: {'requests_1m': sum(1 for t in s['requests'] if t > now - 60),
                   'errors_1h': sum(1 for t in s['errors'] if t > now - 3600),
                   'ok_at': s['ok_at'], 'error': s['error'], 'error_at': s['error_at']} for h, s in _host_stats.items()}
    for h, b in list(_host_block.items()):
        out.setdefault(h, {'requests_1m': 0, 'errors_1h': 0, 'ok_at': None, 'error': None, 'error_at': None})
    for h, row in out.items():
        row['blocked'] = blocked(h)
    return {**published, **{h: r for h, r in out.items() if h not in published}}


def load_host_stats(rows: dict[str, dict]) -> None:
    """Keep the trader's published ``host_stats`` rows for this process's ``host_stats`` (terminal/split.py)."""
    with _host_lock:
        _published_hosts.clear()
        _published_hosts.update({h: dict(r) for h, r in rows.items() if isinstance(r, dict)})


def _throttle(host: str) -> None:
    with _host_lock:
        now = time.monotonic()
        start = max(now, _host_next.get(host, 0.0))
        _host_next[host] = start + HOST_GAP
    if start > now:
        time.sleep(start - now)


def blocked(host: str) -> str | None:
    """Why ``host`` is in backoff, or None."""
    b = _host_block.get(host)
    return b[1] if b and b[0] > time.time() else None


def http_json(url: str, body: dict | None = None, timeout: float = TIMEOUT):
    """GET (or POST ``body`` as JSON) and decode JSON. The only network call of the REST transport."""
    host = urlsplit(url).netloc
    why = blocked(host)
    if why:
        raise SourceError(f'{host} in backoff: {why}')
    _throttle(host)
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'User-Agent': USER_AGENT, 'Accept': 'application/json',
                                          **({'Content-Type': 'application/json'} if body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.load(r)
        _note(host)
        return out
    except urllib.error.HTTPError as e:
        _note(host, f'HTTP {e.code}')
        if e.code in (403, 451):
            _host_block[host] = (time.time() + BLOCK_BACKOFF, f'HTTP {e.code} (region block?)')
        elif e.code == 429 or e.code >= 500:
            _host_block[host] = (time.time() + ERROR_BACKOFF, f'HTTP {e.code}')
        raise SourceError(f'{host}: HTTP {e.code}') from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        _note(host, type(e).__name__)
        raise SourceError(f'{host}: {type(e).__name__}') from e
    except ValueError as e:
        _note(host, 'bad JSON')
        raise SourceError(f'{host}: bad JSON') from e


def reset_backoff() -> None:
    with _host_lock:
        _host_block.clear()
        _host_next.clear()
        _host_stats.clear()


# ------------------------------------------------------------------ in-process cache (bounded, one load per key at a time)

_cache: OrderedDict = OrderedDict()
_cache_lock = threading.Lock()
_key_locks: dict = {}


def cached(key, ttl: float, fn):
    """``fn()`` cached for ``ttl`` seconds. Concurrent callers of one key wait for a single load; failures are
    not cached (the host backoff in ``http_json`` keeps a failing venue from being hammered)."""
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            _cache.move_to_end(key)
            return hit[1]
        lock = _key_locks.setdefault(key, threading.Lock())
    with lock:
        with _cache_lock:
            hit = _cache.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
        value = fn()
        with _cache_lock:
            _cache[key] = (time.monotonic() + ttl, value)
            _cache.move_to_end(key)
            while len(_cache) > MAX_ENTRIES:
                old, _ = _cache.popitem(last=False)
                _key_locks.pop(old, None)
        return value


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
        _key_locks.clear()


# ------------------------------------------------------------------ disk cache for instrument metadata

def meta(name: str, fn, ttl: float = META_TTL, cache_dir: Path | None = None):
    """Small JSON metadata cached on disk for ``ttl`` (shared by processes and restarts). A failed refresh
    falls back to the old file, however old: contract values and funding intervals rarely change."""
    path = Path(cache_dir or CACHE_DIR) / f'{name}.json'
    old = None
    if path.exists():
        try:
            old = json.loads(path.read_text())
        except (OSError, ValueError):
            old = None
        if old is not None and time.time() - path.stat().st_mtime < ttl:
            return old
    try:
        value = fn()
    except Exception:
        if old is not None:
            return old
        raise
    try:
        fsio.write_json_atomic(path, value, fsync=False, default=str)
    except OSError:
        pass  # a read-only disk costs a refetch next time, nothing more
    return value


# ------------------------------------------------------------------ symbols

def split_symbol(symbol: str) -> tuple[str, str, str | None]:
    """(base, quote, settle) of a unified symbol; settle is None for spot."""
    pair, _, settle = symbol.partition(':')
    base, _, quote = pair.partition('/')
    if not base or not quote:
        raise ValueError(f'symbol {symbol!r}: expected BASE/QUOTE or BASE/QUOTE:SETTLE')
    return base.upper(), quote.upper(), (settle.upper() or None)


def kind_of(symbol: str) -> str:
    return 'perp' if ':' in symbol else 'spot'


# ------------------------------------------------------------------ dispatch

_sources: dict = {}
_sources_lock = threading.Lock()


def default_transport() -> str:
    t = os.environ.get('LAB_MARKETDATA_TRANSPORT', 'rest')
    return t if t in TRANSPORTS else 'rest'


def source(venue: str, transport: str | None = None):
    """The data source for ``venue``: a REST source (default), a keyless ccxt source, or the existing Alpaca and
    Kalshi clients (those two ignore ``transport``)."""
    if venue not in VENUES:
        raise KeyError(f'unknown venue {venue!r}; known: {", ".join(VENUES)}')
    transport = transport or default_transport()
    if venue in ('alpaca', 'kalshi'):
        transport = 'client'
    key = (venue, transport)
    with _sources_lock:
        if key not in _sources:
            if transport == 'client':
                from lab.marketdata.clients import AlpacaData, KalshiData
                _sources[key] = AlpacaData() if venue == 'alpaca' else KalshiData()
            elif transport == 'ccxt':
                from lab.marketdata.ccxt_source import CcxtData
                _sources[key] = CcxtData(venue)
            else:
                from lab.marketdata.rest import REST
                _sources[key] = REST[venue]()
        return _sources[key]


def reset_sources() -> None:
    with _sources_lock:
        _sources.clear()


def quote(venue: str, symbol: str, transport: str | None = None) -> Ticker:
    return source(venue, transport).ticker(symbol)


def book(venue: str, symbol: str, depth: int = 10, transport: str | None = None) -> Book:
    return source(venue, transport).book(symbol, depth)


def funding(venue: str, symbol: str, transport: str | None = None) -> Funding:
    if kind_of(symbol) != 'perp':
        raise Unsupported(f'{symbol}: funding exists for perps only')
    return source(venue, transport).funding(symbol)


def funding_history(venue: str, symbol: str, limit: int = 100, since: int | None = None,
                    transport: str | None = None) -> list[FundingRate]:
    if kind_of(symbol) != 'perp':
        raise Unsupported(f'{symbol}: funding exists for perps only')
    return source(venue, transport).funding_history(symbol, limit, since)


def bars(venue: str, symbol: str, timeframe: str = '1d', limit: int = 100, transport: str | None = None) -> list[Bar]:
    if timeframe not in TIMEFRAMES:
        raise ValueError(f'timeframe is one of {TIMEFRAMES}')
    return source(venue, transport).bars(symbol, timeframe, limit)
