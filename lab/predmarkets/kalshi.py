"""Kalshi public market-data client with a disk cache, plus the fee schedule.

Only unauthenticated GET endpoints are used. Settled markets live in two places:
``/markets?status=settled`` holds markets settled after the exchange's historical
cutoff (``/historical/cutoff``), ``/historical/markets`` holds everything older.
``/historical/markets`` ignores ``min_close_ts``/``max_close_ts`` and returns
markets newest-first, so we page until we pass the window start.

Candles come from the batch endpoint ``/markets/candlesticks`` (max 100 tickers and
10,000 candles per request), which serves both live and historical tickers.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable

from lab.core import fsio
from lab.paths import REPO as ROOT

BASE = 'https://api.elections.kalshi.com/trade-api/v2'
CACHE = Path(os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache')) / 'kalshi'
UA = {'User-Agent': 'research-desk/lab (market-data only)', 'Accept': 'application/json'}

TAKER_RATE = 0.07
MAKER_RATE = 0.0175

# Fields kept from market payloads (the full payload carries long rule text).
MARKET_FIELDS = (
    'ticker', 'event_ticker', 'market_type', 'status', 'result', 'open_time', 'close_time',
    'expected_expiration_time', 'expiration_time', 'settlement_ts', 'can_close_early',
    'volume_fp', 'open_interest_fp', 'last_price_dollars', 'settlement_value_dollars',
    'strike_type', 'price_level_structure',
)


# ---------------------------------------------------------------- fees

def ceil_fee(x: float) -> float:
    """Round a fee up to $0.0001, as Kalshi reports ``fee_cost`` per fill.

    Verified on demo fills: 40 @ 0.46 (m=1) -> 0.6956; 1 @ 0.41 (m=0.5) -> 0.0085.
    The round(..., 6) guards float noise such as 0.07000000001.
    """
    return math.ceil(round(x * 10_000, 6)) / 10_000


def taker_fee(price: float, contracts: float = 1, multiplier: float = 1.0) -> float:
    """Kalshi taker fee in dollars for one fill: ceil_4dp(0.07 * m * C * P * (1 - P))."""
    return ceil_fee(TAKER_RATE * multiplier * contracts * price * (1 - price))


def maker_fee(price: float, contracts: float = 1, multiplier: float = 1.0,
              fee_type: str = 'quadratic_with_maker_fees') -> float:
    """Kalshi maker fee in dollars for one fill.

    Series report ``fee_type``: ``quadratic`` charges takers only (resting orders are
    free); ``quadratic_with_maker_fees`` also charges makers 0.0175 * m * C * P * (1 - P).
    ``fee_multiplier`` is per series (0.5 on e.g. some baseball series, 0 on a few).
    """
    if 'maker' not in (fee_type or ''):
        return 0.0
    return ceil_fee(MAKER_RATE * multiplier * contracts * price * (1 - price))


def fee_per_contract(price: float, order_size: int, multiplier: float = 1.0, *, maker: bool = False,
                     fee_type: str = 'quadratic') -> float:
    """Fee per contract when ``order_size`` contracts fill in one order at ``price``."""
    fee = (maker_fee(price, order_size, multiplier, fee_type) if maker
           else taker_fee(price, order_size, multiplier))
    return fee / order_size


# ---------------------------------------------------------------- HTTP

class RateLimiter:
    """Thread-safe minimum spacing between requests."""

    def __init__(self, per_second: float):
        self.interval = 1.0 / per_second
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay:
            time.sleep(delay)

    def pause(self, seconds: float) -> None:
        """Hold every thread back, used after a 429."""
        with self.lock:
            self.next_at = max(self.next_at, time.monotonic() + seconds)


LIMITER = RateLimiter(float(os.environ.get('KALSHI_RPS', '6')))
STATS = {'requests': 0, 'retries': 0, 'throttled': 0}


def get(path: str, params: dict[str, Any] | None = None, retries: int = 10) -> dict:
    """GET with a shared rate limit. A 429 pauses every thread, escalating up to a minute."""
    url = BASE + path + ('?' + urllib.parse.urlencode(params) if params else '')
    for attempt in range(retries):
        LIMITER.wait()
        STATS['requests'] += 1
        backoff = min(60.0, 0.5 * 2 ** attempt)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                body = e.read()[:300].decode('utf-8', 'replace')
                raise RuntimeError(f'Kalshi {e.code} for {path}: {body}') from e
            if e.code == 429:
                STATS['throttled'] += 1
                LIMITER.pause(backoff)
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
            if attempt == retries - 1:
                raise
        STATS['retries'] += 1
        time.sleep(backoff)
    raise RuntimeError('unreachable')


def _read_cache(path: Path):
    if path.exists():
        with path.open() as f:
            return json.load(f)
    return None


def _write_cache(path: Path, obj) -> None:
    fsio.write_json_atomic(path, obj, fsync=False, separators=(',', ':'))


def ensure_cache() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE


# ---------------------------------------------------------------- series / markets

def all_series(refresh: bool = False) -> list[dict]:
    """Every series with category, frequency, fee_type and fee_multiplier (one request)."""
    path = ensure_cache() / 'series.json'
    cached = None if refresh else _read_cache(path)
    if cached is not None:
        return cached
    keep = ('ticker', 'title', 'category', 'frequency', 'fee_type', 'fee_multiplier', 'tags')
    series = [{k: s.get(k) for k in keep} for s in get('/series')['series']]
    _write_cache(path, series)
    return series


def _slim(m: dict) -> dict:
    return {k: m.get(k) for k in MARKET_FIELDS}


def _page(path: str, params: dict, stop_before_close_ts: int | None = None) -> Iterable[dict]:
    cursor = None
    while True:
        q = dict(params, limit=1000)
        if cursor:
            q['cursor'] = cursor
        d = get(path, q)
        markets = d.get('markets') or []
        yield from markets
        cursor = d.get('cursor')
        if not cursor or not markets:
            return
        if stop_before_close_ts is not None:
            oldest = min(_ts(m['close_time']) for m in markets)
            if oldest < stop_before_close_ts:
                return


def settled_markets(series_ticker: str, min_close_ts: int, max_close_ts: int) -> list[dict]:
    """Settled markets of one series closing in [min_close_ts, max_close_ts), live + historical.

    Cached per (series, window); the window is fixed by the study so reruns are free.
    """
    path = ensure_cache() / 'markets' / f'{series_ticker}_{min_close_ts}_{max_close_ts}.json'
    cached = _read_cache(path)
    if cached is not None:
        return cached
    seen: dict[str, dict] = {}
    live = _page('/markets', {'series_ticker': series_ticker, 'status': 'settled',
                              'min_close_ts': min_close_ts, 'max_close_ts': max_close_ts})
    hist = _page('/historical/markets', {'series_ticker': series_ticker}, stop_before_close_ts=min_close_ts)
    for m in list(live) + list(hist):
        if m.get('close_time') and min_close_ts <= _ts(m['close_time']) < max_close_ts:
            seen.setdefault(m['ticker'], _slim(m))
    out = sorted(seen.values(), key=lambda m: (m['close_time'], m['ticker']))
    _write_cache(path, out)
    return out


# ---------------------------------------------------------------- candles

def _num(x) -> float | None:
    return None if x in (None, '') else float(x)


def _slim_candle(c: dict) -> dict:
    """Flatten a candle; batch/series endpoints use ``*_dollars`` keys, /historical uses bare keys."""
    def pick(block: dict | None, key: str):
        block = block or {}
        return _num(block.get(f'{key}_dollars', block.get(key)))
    return {
        't': c['end_period_ts'],
        'ask': pick(c.get('yes_ask'), 'close'),
        'bid': pick(c.get('yes_bid'), 'close'),
        'last': pick(c.get('price'), 'close'),
        'prev': pick(c.get('price'), 'previous'),
        'vol': _num(c.get('volume_fp', c.get('volume'))) or 0.0,
        'oi': _num(c.get('open_interest_fp', c.get('open_interest'))),
    }


def candles(key: str, tickers: list[str], start_ts: int, end_ts: int, period: int = 60) -> dict[str, list[dict]]:
    """Candles (hourly by default) for tickers sharing one window, cached under ``key``.

    Candles are sparse: an interval appears only when the quote or trades changed, so
    the latest candle at or before a time carries the standing quote. The batch endpoint
    silently omits markets settled before the historical cutoff; those are fetched one
    by one from ``/historical/markets/{ticker}/candlesticks``.
    """
    path = ensure_cache() / 'candles' / f'{key}.json'
    out: dict[str, list[dict]] = _read_cache(path) or {}
    if all(t in out for t in tickers):
        return out
    tickers = [t for t in tickers if t not in out]
    params = {'start_ts': start_ts, 'end_ts': end_ts, 'period_interval': period}
    per_market = max(1, (end_ts - start_ts) // (period * 60) + 2)
    chunk = max(1, min(100, 9000 // per_market))
    for i in range(0, len(tickers), chunk):
        batch = tickers[i:i + chunk]
        d = get('/markets/candlesticks', dict(params, market_tickers=','.join(batch)))
        for m in d.get('markets') or []:
            out[m['market_ticker']] = [_slim_candle(c) for c in m.get('candlesticks') or []]
    for t in tickers:
        if t not in out:
            d = get(f'/historical/markets/{urllib.parse.quote(t, safe="")}/candlesticks', params)  # older tickers hold '>'
            out[t] = [_slim_candle(c) for c in d.get('candlesticks') or []]
    _write_cache(path, out)
    return out


def orderbook(ticker: str, depth: int = 5) -> dict:
    """Live order book: ``yes`` and ``no`` bid ladders as [[price, size], ...], best price last."""
    ob = get(f'/markets/{ticker}/orderbook', {'depth': depth}).get('orderbook_fp') or {}
    return {'yes': [[float(p), float(s)] for p, s in ob.get('yes_dollars') or []],
            'no': [[float(p), float(s)] for p, s in ob.get('no_dollars') or []]}


def open_markets(series_ticker: str) -> list[dict]:
    return [_slim(m) | {'yes_bid': _num(m.get('yes_bid_dollars')), 'yes_ask': _num(m.get('yes_ask_dollars'))}
            for m in _page('/markets', {'series_ticker': series_ticker, 'status': 'open'})]


# ---------------------------------------------------------------- misc

def _ts(iso: str) -> int:
    from datetime import datetime
    return int(datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp())


ts = _ts
