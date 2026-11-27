"""Daily OHLCV loaders with a local parquet cache.

Research uses long free histories (Yahoo for US ETFs/stocks, Binance for crypto).
When Yahoo fails, US listings fall back to Alpaca's consolidated (SIP) daily history, IEX only where Alpaca refuses
SIP (``_alpaca``). Live trading appends today's partial bar from Alpaca snapshots (see ``lab.trading.live``).
"""
from __future__ import annotations

import http.client
import io
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from lab.data import receipts as _rx  # source receipts (#371): observers only, they never change a returned frame
from lab.paths import DATA_SNAPSHOTS, REPO as ROOT

CACHE = Path(os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache'))
MAX_AGE_HOURS = 12
# Bump when a data fix changes backtest inputs; results record the version they used.
# v2: drop index-only holiday rows, forward-fill interior one-day gaps.
DATA_VERSION = 2  # refetch a cached series once it is this stale
UA = {'User-Agent': 'Mozilla/5.0 (research-desk)'}
# Every Alpaca-tradable crypto/USD coin, researched on Binance USDT daily history.
CRYPTO = {f'{c}/USD': f'{c}USDT' for c in (
    'AAVE', 'ADA', 'ARB', 'AVAX', 'BAT', 'BCH', 'BONK', 'BTC', 'CRV', 'DOGE', 'DOT', 'ETH', 'FIL', 'GRT', 'HYPE', 'LDO', 'LINK', 'LTC', 'ONDO', 'PAXG', 'PEPE', 'POL', 'RENDER', 'SHIB', 'SKY', 'SOL', 'SUSHI', 'TRUMP', 'UNI', 'WIF', 'XRP', 'XTZ', 'YFI')}


_BLOCKED: set[str] = set()  # hosts that refused us for legal/geo reasons (HTTP 451)
# A Yahoo failure is remembered for YAHOO_BACKOFF_HOURS: later symbols go straight to the Alpaca fallback. Without it a
# Yahoo that hangs costs every stale symbol 4 attempts x 30 s plus backoff before its fallback, and the live preview
# held the scheduler loop (trader and account included) for over ten minutes on 2026-10-26 06:18 UTC.
YAHOO_BACKOFF_HOURS = 6
_YAHOO_DOWN = [0.0]  # until when (epoch seconds) Yahoo is skipped in this process


def _get_json(url: str, retries: int = 4):
    host = urllib.parse.urlsplit(url).netloc
    if host in _BLOCKED:
        raise PermissionError(f'{host} is blocked from this network')
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                raw = r.read()
            body = json.loads(raw)
            _rx.page(url, raw, body)
            return body
        except urllib.error.HTTPError as e:
            if e.code == 451:  # e.g. Binance from US servers: never retry, fall back at once
                _BLOCKED.add(host)
                raise
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * 2 ** attempt)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * 2 ** attempt)


_NO_UA_HOSTS = frozenset({'fred.stlouisfed.org'})


def _get_bytes(url: str, retries: int = 4, timeout: float = 30) -> bytes:
    """``_get_json`` for a body that is not JSON (the OKX funding archive's zip files): the same blocked-host rule,
    retries and backoff, and no receipt (``data.funding`` has none)."""
    host = urllib.parse.urlsplit(url).netloc
    if host in _BLOCKED:
        raise PermissionError(f'{host} is blocked from this network')
    for attempt in range(retries):
        try:
            # FRED stalls on a custom User-Agent (lesson 2026-10-14): urllib's default there, the named UA elsewhere.
            headers = {} if host in _NO_UA_HOSTS else UA
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 451:
                _BLOCKED.add(host)
                raise
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * 2 ** attempt)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * 2 ** attempt)


def _yahoo(symbol: str, shared_backoff: bool = True, retries: int = 4) -> pd.DataFrame:
    """Split/dividend-adjusted OHLC (total-return prices) from the Yahoo chart API. ``shared_backoff=False`` (the
    ratings record, #2478) neither reads nor sets the process-wide ``_YAHOO_DOWN`` the trader's loads depend on."""
    _rx.attempt('yahoo', symbol)
    if shared_backoff and time.time() < _YAHOO_DOWN[0]:
        raise ConnectionError('yahoo failed recently: skipped until the backoff ends')
    q = urllib.parse.urlencode({'period1': 0, 'period2': int(time.time()), 'interval': '1d',
                                'events': 'div,split', 'includeAdjustedClose': 'true'})
    try:
        res = _get_json(f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{q}', retries)['chart']['result'][0]
    except (OSError, http.client.HTTPException) as e:  # a timeout, refusal, 429 or 5xx: Yahoo itself is down
        if shared_backoff and (not isinstance(e, urllib.error.HTTPError) or e.code == 429 or e.code >= 500):
            _YAHOO_DOWN[0] = time.time() + YAHOO_BACKOFF_HOURS * 3600  # a 404 is this symbol's
        raise
    quote = res['indicators']['quote'][0]
    df = pd.DataFrame({k: quote[k] for k in ('open', 'high', 'low', 'close', 'volume')},
                      index=pd.to_datetime(res['timestamp'], unit='s', utc=True))
    df['adjclose'] = res['indicators']['adjclose'][0]['adjclose']
    df.index = df.index.tz_convert('America/New_York').normalize().tz_localize(None)
    raw = df
    df = df[~df.index.duplicated(keep='last')].dropna(subset=['close', 'adjclose'])
    factor = df['adjclose'] / df['close']
    _rx.observe_yahoo(res, raw, df, factor)  # the receipt keeps the dropped rows and adjustment inputs
    for col in ('open', 'high', 'low', 'close'):
        df[col] = df[col] * factor
    return df.drop(columns='adjclose')


BINANCE_KLINES = 'https://api.binance.com/api/v3/klines?'
# Binance's public market-data mirror: the same /api/v3/klines endpoint and rows, served where api.binance.com answers
# HTTP 451 (GitHub's US-hosted research runners; run 38628773538, lab/results/crypto_basket_data.json). Without it a
# runner backtest silently fell back to Alpaca's crypto bars, which start in 2021.
BINANCE_MIRROR = 'https://data-api.binance.vision/api/v3/klines?'


def _binance(pair: str) -> pd.DataFrame:
    try:
        return _binance_klines(pair, 'binance', BINANCE_KLINES)
    except Exception as exc:
        if not (isinstance(exc, PermissionError) or getattr(exc, 'code', None) == 451):
            raise
        _rx.failed(exc)
        return _binance_klines(pair, 'binance-vision', BINANCE_MIRROR)


def _binance_klines(pair: str, source: str, base: str) -> pd.DataFrame:
    _rx.attempt(source, pair)
    rows, start = [], 0
    while True:
        batch = _get_json(base + urllib.parse.urlencode(
            {'symbol': pair, 'interval': '1d', 'limit': 1000, 'startTime': start}))
        rows += batch
        if len(batch) < 1000:
            break
        start = batch[-1][0] + 1
    df = pd.DataFrame([r[:6] for r in rows], columns=['t', 'open', 'high', 'low', 'close', 'volume'])
    df.index = pd.to_datetime(df.pop('t'), unit='ms')
    return df.astype(float)


# Alpaca's free plan serves consolidated (SIP) history only to a request that ends at least this long ago
# (https://docs.alpaca.markets/docs/about-market-data-api); a historical SIP request ends there (#2465).
SIP_DELAY = timedelta(minutes=15)
SIP_REFUSED = (403, 422)  # Alpaca's answer to a SIP request the plan does not cover


def sip_end(now: float | None = None) -> str:
    """RFC 3339 end (UTC, whole seconds) of a historical SIP request made at Unix time ``now``: ``SIP_DELAY`` back."""
    t = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc) - SIP_DELAY
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def _alpaca(symbol: str) -> pd.DataFrame:
    """Fallback for production when Yahoo is unreachable: adjusted daily bars of the consolidated tape (SIP), ending
    ``SIP_DELAY`` ago; IEX (one exchange) only when Alpaca refuses SIP (``SIP_REFUSED``)."""
    from lab.trading import safety
    keys = safety.market_data_keys()  # ALPACA_DATA_KEY/SECRET, else the strategy keys
    try:
        return _alpaca_bars(symbol, 'sip', keys)
    except urllib.error.HTTPError as exc:
        if exc.code not in SIP_REFUSED:
            raise
        _rx.failed(exc)
        return _alpaca_bars(symbol, 'iex', keys)


def _alpaca_bars(symbol: str, feed: str, keys: tuple[str, str] | None) -> pd.DataFrame:
    _rx.attempt(f'alpaca-{feed}', symbol)
    if not keys:
        raise RuntimeError('no Alpaca credentials for fallback')
    key, secret = keys
    end = {'end': sip_end()} if feed == 'sip' else {}  # fixed once: every page of one query shares its bounds
    rows, token = [], None
    while True:
        q = {'symbols': symbol, 'timeframe': '1Day', 'start': '2016-01-01', 'adjustment': 'all', 'feed': feed, **end,
             'limit': 10000, **({'page_token': token} if token else {})}
        req = urllib.request.Request('https://data.alpaca.markets/v2/stocks/bars?' + urllib.parse.urlencode(q),
                                     headers={'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret})
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
        body = json.loads(raw)
        _rx.page(req.full_url, raw, body)
        rows += body['bars'].get(symbol, [])
        token = body.get('next_page_token')
        if not token:
            break
    df = pd.DataFrame(rows).rename(columns={'o': 'open', 'h': 'high', 'l': 'low', 'c': 'close', 'v': 'volume'})
    df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_convert('America/New_York').dt.normalize().dt.tz_localize(None)
    return df[['open', 'high', 'low', 'close', 'volume']].astype(float)


def _alpaca_crypto(symbol: str) -> pd.DataFrame:
    """Alpaca crypto daily bars (UTC days, no key needed). Used where Binance is blocked,
    e.g. from US servers (HTTP 451)."""
    _rx.attempt('alpaca-crypto', symbol)
    rows, token = [], None
    while True:
        q = {'symbols': symbol, 'timeframe': '1Day', 'start': '2021-01-01T00:00:00Z', 'limit': 10000,
             **({'page_token': token} if token else {})}
        body = _get_json('https://data.alpaca.markets/v1beta3/crypto/us/bars?' + urllib.parse.urlencode(q))
        rows += body['bars'].get(symbol, [])
        token = body.get('next_page_token')
        if not token:
            break
    df = pd.DataFrame(rows).rename(columns={'o': 'open', 'h': 'high', 'l': 'low', 'c': 'close', 'v': 'volume'})
    df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_localize(None).dt.normalize()
    return df[['open', 'high', 'low', 'close', 'volume']].astype(float)


# CBOE's free end-of-day index histories (e.g. ``cboe:PUT``, the S&P 500 PutWrite index), and its equity put/call
# ratio as ``cboe:EQUITYPC`` (lab/data/putcall.py, #632).
CBOE = 'cboe:'
CBOE_HISTORY = 'https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv'
CBOE_MAX_GAP_DAYS = 7    # calendar days between prints inside the continuous daily record
CBOE_DENSE_RUN = 20      # prints in a row that mark where the continuous record starts


def parse_cboe_index(text: str) -> pd.DataFrame:
    """A CBOE ``<NAME>_History.csv`` as close-only daily bars (open = high = low = close).

    Files come as ``DATE,<NAME>`` or ``DATE,OPEN,HIGH,LOW,CLOSE``; the close (or the one value
    column) is used. Non-positive and unparsable values are dropped. Some files carry a few
    sparse early prints years apart (PUT: 1991-2004); only the continuous daily record is kept,
    from the first print followed by ``CBOE_DENSE_RUN`` gaps of at most ``CBOE_MAX_GAP_DAYS``,
    so a gap-filler can never turn years of missing history into a flat line and a jump."""
    import io
    raw = pd.read_csv(io.StringIO(text))
    raw.columns = [str(c).strip().upper() for c in raw.columns]
    col = 'CLOSE' if 'CLOSE' in raw.columns else raw.columns[1]
    close = pd.to_numeric(raw[col], errors='coerce')
    close.index = pd.to_datetime(raw['DATE'], format='%m/%d/%Y', errors='coerce')
    close = close[close.index.notna() & (close > 0)].sort_index()
    close = close[~close.index.duplicated(keep='last')]
    ok = (close.index.to_series().diff().dt.days <= CBOE_MAX_GAP_DAYS).to_numpy()
    start = next((i for i in range(len(ok)) if ok[i + 1:i + 1 + CBOE_DENSE_RUN].all()
                  and len(ok[i + 1:i + 1 + CBOE_DENSE_RUN]) == CBOE_DENSE_RUN), None)
    if start is None:
        raise ValueError('no continuous daily record in the CBOE file')
    close = close.iloc[start:].astype(float)
    df = pd.DataFrame({'open': close, 'high': close, 'low': close, 'close': close, 'volume': 0.0})
    df.index.name = 'date'
    return df


def _cboe(name: str) -> pd.DataFrame:
    from lab.data import putcall as data_putcall
    if name in data_putcall.SERIES:  # a put/call ratio history (#632), not an index level
        return data_putcall.history(name, CACHE)
    url = CBOE_HISTORY.format(urllib.parse.quote(name))
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return parse_cboe_index(r.read().decode('utf-8', 'replace'))


def cache_path(symbol: str) -> Path:
    """``bars``'s cache file for ``symbol``. A Yahoo ticker that would share a crypto pair's file (``BTC-USD`` and
    ``BTC/USD`` both make ``BTC-USD.parquet``) gets a ``yahoo-`` prefix, so one never serves the other's bars."""
    stem = symbol.replace('/', '-').replace(':', '-')
    if symbol not in CRYPTO and stem in {c.replace('/', '-') for c in CRYPTO}:
        stem = 'yahoo-' + stem
    return CACHE / (stem + '.parquet')


def keep_history(old: pd.DataFrame, new: pd.DataFrame, note=lambda text: None) -> pd.DataFrame | None:
    """``new`` (a fallback's bars) extended back with the cached ``old`` rows before its first day, so a fallback
    that starts later never shortens a cache (#3548). The kept rows' open/high/low/close are scaled to meet ``new``'s
    close that day (as ``registry.splice_proxies`` does; volume as cached) and ``note`` (the receipt's) says so.
    ``new`` as is when the cache starts no earlier; None (keep the cache) when it has no close that day to join on."""
    if old.empty or new.empty or old.index[0] >= new.index[0]:
        return new
    first = new.index[0]
    join = old['close'].get(first)
    if join is None or not join > 0 or not new['close'].iloc[0] > 0:
        note(f'fallback starts {first.date()}, after the cache ({old.index[0].date()}), with no cached close that '
             'day to join on: the cache is kept')
        return None
    scale = float(new['close'].iloc[0] / join)
    head = old.loc[old.index < first, list(new.columns)].copy()
    for f in ('open', 'high', 'low', 'close'):
        head[f] = head[f] * scale
    note(f'fallback starts {first.date()}: {len(head)} cached rows from {old.index[0].date()} kept before it, '
         f'open/high/low/close x {scale:.6f} to meet its close that day')
    return pd.concat([head, new])


def bars(symbol: str, refresh: bool = False) -> pd.DataFrame:
    """Daily OHLCV for one symbol, cached. Crypto uses UTC days; US listings use exchange days;
    ``cboe:<NAME>`` is a CBOE index history (close-only, no fallback source).

    Each call leaves a source receipt (``receipts``; lab.data.receipts, #371): the provider that answered, its raw
    page hashes, the cache served and its age. The receipt hooks only observe; the frame is the same without them."""
    CACHE.mkdir(parents=True, exist_ok=True)
    path = cache_path(symbol)
    with _rx.recording(CACHE, symbol, path, refresh, symbol in CRYPTO, MAX_AGE_HOURS, DATA_VERSION) as rec:
        fresh = path.exists() and time.time() - path.stat().st_mtime < MAX_AGE_HOURS * 3600
        if fresh and not refresh:
            return rec.served(pd.read_parquet(path), 'fresh')
        try:
            df = (_cboe(symbol[len(CBOE):]) if symbol.startswith(CBOE)
                  else _binance(CRYPTO[symbol]) if symbol in CRYPTO else _yahoo(symbol))
        except Exception as exc:
            rec.failed(exc)
            try:
                if symbol.startswith(('^', CBOE)):
                    raise
                df = _alpaca_crypto(symbol) if symbol in CRYPTO else _alpaca(symbol)
            except Exception as exc2:
                rec.failed(exc2)
                if path.exists():  # offline: fall back to the stale copy rather than failing
                    return rec.served(pd.read_parquet(path), 'all providers failed')
                raise
            if path.exists():  # the fallback starts later (Alpaca 2016, Alpaca crypto 2021): keep the older rows
                df = keep_history(pd.read_parquet(path), df, rec.note)
                if df is None:
                    return rec.served(pd.read_parquet(path), 'fallback history shorter than the cache')
        df.index.name = 'date'
        rec.fetched(df)
        df.to_parquet(path)
        rec.written()
        return df


FRED_CSV = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id={}'
# The live read (``snapshot=False``) runs inside the trader's session: one attempt with a short timeout, and a failure
# is remembered in memory for FRED_LIVE_BACKOFF_HOURS so later calls in that session go straight to the fallback
# (risk review of #1171: 30 s x 4 attempts plus backoff held the trader thread about 130 s on a hanging FRED).
FRED_LIVE_TIMEOUT = 10
FRED_LIVE_BACKOFF_HOURS = 6
# How many US business days a series' last observation may age before its feed counts as stopped (#2202). Daily series
# (BAA10Y, BAMLH0A0HYM2, the DGS curve, breakevens) post one or two business days late. DTWEXBGS (H.10 broad dollar) is
# weekly: Monday's release carries observations through the prior Friday, so it is up to 6 business days old just
# before a release; 8 leaves a spare day for a Monday-holiday release (FRED's holidays are not modelled).
FRED_DEFAULT_MAX_AGE_BDAYS = 3
FRED_MAX_AGE_BDAYS = {'DTWEXBGS': 8}
_FRED_LIVE_FAILED: dict[str, float] = {}
# series -> last observation of the committed snapshot a live caller was served after its live fetch failed
# (``note_snapshot_fallback``); cleared by the next live success. /api/system shows each as a ``fallback`` source row.
_SNAPSHOT_FALLBACK: dict[str, str] = {}
# series -> the last live read (``snapshot=False``): ``served`` (``live`` fetched now, ``cache`` the fresh cache, or
# ``stale_cache`` an older cache after a failed fetch), ``last`` (its last observation, ISO date) and ``fetched_at``
# (Unix time the values left FRED). /api/system shows each as a source row, so a working feed is visible, not absent.
_FRED_LIVE_READ: dict[str, dict] = {}


def fred_max_age_bdays(series: str) -> int:
    """The business-day age past which a FRED series' last observation means its feed stopped."""
    return FRED_MAX_AGE_BDAYS.get(series, FRED_DEFAULT_MAX_AGE_BDAYS)


def note_snapshot_fallback(series: str, last_observation: str) -> None:
    _SNAPSHOT_FALLBACK[series] = last_observation


def snapshot_fallbacks() -> dict[str, str]:
    return dict(_SNAPSHOT_FALLBACK)  # series -> last observation of the snapshot served


def fred_live_reads() -> dict[str, dict]:
    return {k: dict(v) for k, v in _FRED_LIVE_READ.items()}


def _note_live_read(series: str, values: pd.Series, served: str, fetched_at: float) -> None:
    last = str(values.index[-1].date()) if len(values) else ''
    _FRED_LIVE_READ[series] = {'served': served, 'last': last, 'fetched_at': fetched_at}


def parse_fred_csv(text: str) -> pd.Series:
    """A fredgraph.csv body as a float Series by observation date; FRED's '.' (no value) rows are dropped."""
    rows = [line.split(',') for line in text.strip().splitlines()[1:] if line.count(',') == 1]
    out = pd.Series({pd.Timestamp(d): float(v) for d, v in rows if v.strip() not in ('', '.')}, dtype=float)
    return out.sort_index()


FRED_SNAPSHOTS = DATA_SNAPSHOTS / 'fred'


def fred(series: str, refresh: bool = False, snapshot: bool = True) -> pd.Series:
    """One FRED series by observation date (the first of the month for monthly series), not the day it was
    published: a caller that needs point-in-time values applies its own publication lag.

    A series with a committed snapshot (``lab/data/snapshots/fred/<id>.csv``, the fredgraph.csv body as fetched) is
    read from it, so every run sees the same inputs: fred.stlouisfed.org times out from the GitHub research runner
    (run 38620186996, ``lab/results/fx_carry_data.json``). Any other series (or ``refresh``) is fetched keyless,
    cached under ``CACHE/fred/`` for ``MAX_AGE_HOURS``, and served stale offline. ``snapshot=False`` skips the
    committed snapshot (the live trader, ``lab.trading.live.live_fred``: research keeps the frozen file, trading needs today's);
    that live fetch is one attempt of ``FRED_LIVE_TIMEOUT`` s, skipped for ``FRED_LIVE_BACKOFF_HOURS`` after a failure."""
    frozen = FRED_SNAPSHOTS / f'{series}.csv'
    if snapshot and frozen.exists() and not refresh:
        return parse_fred_csv(frozen.read_text())
    path = CACHE / 'fred' / f'{series}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not refresh and time.time() - path.stat().st_mtime < MAX_AGE_HOURS * 3600:
        values = pd.read_parquet(path)['value']
        if not snapshot:
            _note_live_read(series, values, 'cache', path.stat().st_mtime)
        return values
    url = FRED_CSV.format(urllib.parse.quote(series))
    try:
        if snapshot:
            body = _get_bytes(url)
        else:
            failed = _FRED_LIVE_FAILED.get(series)
            if failed is not None and time.monotonic() - failed < FRED_LIVE_BACKOFF_HOURS * 3600:
                raise TimeoutError(f'FRED {series}: failed live within the last {FRED_LIVE_BACKOFF_HOURS} h, not retried')
            try:
                body = _get_bytes(url, retries=1, timeout=FRED_LIVE_TIMEOUT)
            except Exception:
                _FRED_LIVE_FAILED[series] = time.monotonic()
                raise
            _FRED_LIVE_FAILED.pop(series, None)
            _SNAPSHOT_FALLBACK.pop(series, None)
        values = parse_fred_csv(body.decode('utf-8', 'replace'))
        if values.empty:
            raise ValueError(f'FRED {series}: no observations')
    except Exception:
        if path.exists():
            cached = pd.read_parquet(path)['value']
            if not snapshot:
                _note_live_read(series, cached, 'stale_cache', path.stat().st_mtime)
            return cached
        if not snapshot:
            _FRED_LIVE_READ.pop(series, None)  # the caller falls back to the snapshot and notes it
        raise
    values.index.name = 'date'
    values.to_frame('value').to_parquet(path)
    if not snapshot:
        _note_live_read(series, values, 'live', time.time())
    return values


def receipts(symbol: str | None = None, kind: str | None = None,
             limit: int | None = _rx.READ_LIMIT) -> list[dict]:
    """The newest ``limit`` source receipts (1000 by default) that ``bars`` and ``panel`` recorded under
    ``CACHE/receipts``, oldest first; ``kind`` is ``bars`` or ``panel`` (lab.data.receipts documents the fields, the
    bounds, the retention and the recovery rules). The log holds about a month of production receipts, more than the
    service's memory once parsed: ``limit=None`` reads all of it and is for tooling outside the service, with a filter."""
    return _rx.read(CACHE / 'receipts', symbol, kind, limit)


def provenance(symbol: str) -> dict:
    """Where the cached bars of ``symbol`` came from: ``receipt``, the receipt that wrote the cache file while its
    content still matches it and the log still holds it; ``receipt_rotated`` when that receipt has left the log; else
    ``unknown`` (a cache from before receipts is never certified) or ``missing``."""
    return _rx.provenance(CACHE / 'receipts', cache_path(symbol))


PERP_BASE_FUNDING = 0.0001  # per 8h: the usual USDT-perp interest component, used before history

# Funding history (#359). Binance USDT perps are the source; OKX's keyless USDT-swap history is the fallback for a host
# Binance refuses (HTTP 451/403: GitHub's US-hosted runners, like US-hosted servers before #74). An outage (5xx) or
# a network error is retried and then raised, never a reason to switch venue (#473).
FUNDING_START_MS = 1567296000000  # 2019-09-01, before Binance's first funding print
BINANCE_FUNDING = 'https://fapi.binance.com/fapi/v1/fundingRate'
OKX_PUBLIC = 'https://www.okx.com/api/v5/public/'
OKX_PAGE = 100            # prints per funding-rate-history page (it serves about the last three months)
OKX_MAX_PAGES = 200       # a pagination that has not ended by then is refused, never cut short silently
OKX_ARCHIVE_MONTHS = 9    # months per archive listing (OKX refuses ranges over 10 months)
OKX_PAUSE = 0.5           # seconds before each www.okx.com request (its public data limits are per 2 s)
MAX_FUNDING_PRINT = 0.05  # |rate| per print above this is a units error, not funding (venue caps are ~0.3-3%)
_FUNDING_SERVED: dict[str, dict] = {}  # symbol -> {'source', 'from'} of the funding ``funding`` last returned


def funding(symbol: str, refresh: bool = False) -> pd.Series:
    """Daily perpetual-futures funding (sum of the day's funding prints, UTC days; positive
    means longs pay shorts) for a crypto symbol, from Binance USDT perps (history from
    Sept 2019), cached. It stands in for Kalshi's perps, which only list from mid-2026.

    Binance is the source wherever it answers (the Mac, production in GCP europe-west4). A stale Binance cache is served
    when a refetch fails, as before. With no Binance cache and a request Binance refused (HTTP 451 or 403, a
    geo-block such as GitHub's US-hosted runners), the prints come from OKX's keyless USDT-swap history instead (``_okx_funding``: its monthly archive, which for BTC and ETH holds
    September 2021 and then every month from 2022-01-16, and its API for the last three months), in the same
    frame: per-print rates, UTC times, the same sign and day sums. It is a different venue's funding, not a copy of
    Binance's: on 2022-2026 BTC days the two correlate 0.83 and OKX's averages 5.6%/yr against Binance's 6.6%.
    Each source has its own cache file and each file records its source, so sources never mix. The series says
    which source it is (``attrs['source']``, plus ``attrs['fallback_for']`` on OKX), and ``funding_label`` hands
    it to the backtest record. If OKX fails too, the Binance error is raised as before (with a note). A Binance 5xx
    or network error is not a geo-block (#473): ``_get_json`` retries it, and if it persists the error is raised
    (or the stale Binance cache served), so one bad minute never yields an OKX-priced series cached for
    ``MAX_AGE_HOURS``."""
    CACHE.mkdir(parents=True, exist_ok=True)
    path = _funding_path(symbol, 'binance')
    df = _funding_cache(path, 'binance') if _fresh(path) and not refresh else None
    source, why = 'binance', None
    if df is None:
        try:
            fetched = _binance_funding(symbol)
            fetched.attrs['source'] = 'binance'
            fetched.to_parquet(path)
            df = pd.read_parquet(path)
        except Exception as exc:
            df = _funding_cache(path, 'binance')  # a stale Binance copy, as before #359
            if df is None:
                if not _unreachable(exc):
                    raise
                df, source, why = _funding_fallback(symbol, refresh, exc), 'okx', _failure(exc)
    out = df['rate'].groupby(df.index.normalize()).sum()
    out.attrs = {'source': source, **({'fallback_for': why} if why else {})}
    _FUNDING_SERVED[symbol] = {'source': source, 'from': _unbroken_from(out.index)}
    return out


def _unbroken_from(days: pd.DatetimeIndex) -> str | None:
    """The first day of the run of days with prints that reaches the newest one (no whole UTC day missing), e.g.
    OKX's BTC history has September 2021, then nothing until 2022-01-16."""
    if not len(days):
        return None
    breaks = (days[1:] - days[:-1]) > pd.Timedelta(days=1)
    return str(days[int(breaks.nonzero()[0][-1]) + 1 if breaks.any() else 0].date())


def funding_label(symbols: list[str]) -> dict:
    """Which source priced the funding of ``symbols`` (#359), as the backtest record states it: ``funding_source``
    (``binance``, ``okx``, or ``SYM=source`` pairs when they differ; ``unknown`` for a symbol ``funding`` never
    returned here) and ``funding_from``, the day from which every symbol has prints on every day (lab.research.registry
    prices a day without prints at the base rate). Empty when ``funding`` returned none of them in this process."""
    served = {s: _FUNDING_SERVED[s] for s in symbols if s in _FUNDING_SERVED}
    if not served:
        return {}
    sources = {s: served[s]['source'] if s in served else 'unknown' for s in symbols}
    kinds = set(sources.values())
    out = {'funding_source': kinds.pop() if len(kinds) == 1
           else ' '.join(f'{s}={src}' for s, src in sorted(sources.items()))}
    firsts = [served[s]['from'] for s in served]
    if len(served) == len(set(symbols)) and all(firsts):
        out['funding_from'] = max(firsts)
    return out


def _funding_path(symbol: str, source: str) -> Path:
    """One cache file per source; Binance keeps the name it had before #359, so existing caches stay valid."""
    stem = f"funding-{symbol.replace('/', '-')}"
    return CACHE / (f'{stem}.parquet' if source == 'binance' else f'{stem}.{source}.parquet')


def _fresh(path: Path) -> bool:
    return path.exists() and time.time() - path.stat().st_mtime < MAX_AGE_HOURS * 3600


def _funding_cache(path: Path, source: str) -> pd.DataFrame | None:
    """The cached prints at ``path`` when they are ``source``'s, else None. Every file written since #359 records its
    source (parquet attrs); an unlabelled file is a Binance cache from before it, the only writer then."""
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    return df if df.attrs.get('source', 'binance') == source else None


def _funding_frame(times: list, rates: list[float]) -> pd.DataFrame:
    """Funding prints as the cache stores them: epoch-ms times as naive UTC timestamps (index ``time``), ``rate``."""
    df = pd.DataFrame({'rate': rates}, index=pd.to_datetime(times, unit='ms'))
    df.index.name = 'time'
    return df


def _binance_funding(symbol: str) -> pd.DataFrame:
    rows, start = [], FUNDING_START_MS
    while True:
        batch = _get_json(BINANCE_FUNDING + '?' + urllib.parse.urlencode(
            {'symbol': CRYPTO[symbol], 'limit': 1000, 'startTime': start}))
        rows += batch
        if len(batch) < 1000:
            break
        start = batch[-1]['fundingTime'] + 1
    return _funding_frame([r['fundingTime'] for r in rows], [float(r['fundingRate']) for r in rows])


def _unreachable(exc: BaseException) -> bool:
    """A Binance funding request that failed because Binance refuses this host: HTTP 451 or 403 (a geo-block) or a
    host ``_get_json`` already holds as blocked. Only these switch the source to OKX (#473). A 5xx or a network
    error is transient: ``_get_json`` has already retried it, and it is raised like any other failure (a bad
    symbol, a rate limit, a parse or disk error), never a reason to price the run on another venue."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (403, 451)
    if isinstance(exc, PermissionError):  # _get_json's refusal once a 451 blocked the host
        return urllib.parse.urlsplit(BINANCE_FUNDING).netloc in _BLOCKED
    return False


def _failure(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f'binance HTTP {exc.code}'
    return 'binance HTTP 451 (host blocked)' if isinstance(exc, PermissionError) else f'binance {type(exc).__name__}'


def _funding_fallback(symbol: str, refresh: bool, cause: BaseException) -> pd.DataFrame:
    """OKX's prints for ``symbol`` (cached as their own file); if OKX fails and has no cache either, ``cause``."""
    path = _funding_path(symbol, 'okx')
    df = _funding_cache(path, 'okx') if _fresh(path) and not refresh else None
    if df is not None:
        return df
    try:
        fetched = _okx_funding(symbol)
        fetched.attrs['source'] = 'okx'
        fetched.to_parquet(path)
        return pd.read_parquet(path)
    except Exception as exc:
        df = _funding_cache(path, 'okx')  # a stale OKX copy
        if df is not None:
            return df
        cause.add_note(f'lab.data.funding: the OKX fallback failed too ({type(exc).__name__}: {exc})')
        raise cause


def _okx_get(endpoint: str, query: dict) -> list:
    time.sleep(OKX_PAUSE)
    body = _get_json(OKX_PUBLIC + endpoint + '?' + urllib.parse.urlencode(query))
    if not isinstance(body, dict) or str(body.get('code')) != '0':
        raise RuntimeError(f'OKX {endpoint}: {body.get("code")} {body.get("msg")!r}' if isinstance(body, dict)
                           else f'OKX {endpoint}: unexpected body')
    return body.get('data') or []


def _okx_rate(value) -> float:
    rate = float(value)
    if not math.isfinite(rate) or abs(rate) > MAX_FUNDING_PRINT:
        raise ValueError(f'OKX funding print {value!r} is not a per-interval rate')
    return rate


def _okx_funding(symbol: str) -> pd.DataFrame:
    """OKX ``<COIN>-USDT-SWAP`` funding in Binance's frame: one row per print since ``FUNDING_START_MS``, oldest
    first, the rate per funding interval (positive: longs pay shorts, as on Binance) at its settlement time.

    The recent prints come from ``funding-rate-history`` (about three months, newest first, paged back with
    ``after``; ``realizedRate`` is the settled rate, ``fundingRate`` when it is empty), the older ones from OKX's
    monthly archive (``market-data-history`` module 3 lists the zip files; BTC and ETH: September 2021, then from
    2022-01-16). Where both have a print they agree; the API's is kept. Any failed page fails the load, so history
    is never cut short."""
    coin = CRYPTO[symbol].removesuffix('USDT')
    inst = f'{coin}-USDT-SWAP'
    recent = _okx_recent(inst)
    prints = dict(_okx_archive(f'{coin}-USDT', inst))
    prints.update(recent)
    times = sorted(t for t in prints if t >= FUNDING_START_MS)
    if not times:
        raise ValueError(f'OKX has no funding prints for {inst}')
    return _funding_frame(times, [prints[t] for t in times])


def _okx_recent(inst: str) -> list[tuple[int, float]]:
    rows, after = [], None
    for _ in range(OKX_MAX_PAGES):
        page = _okx_get('funding-rate-history',
                        {'instId': inst, 'limit': OKX_PAGE, **({'after': after} if after is not None else {})})
        rows += [(int(r['fundingTime']), _okx_rate(r.get('realizedRate') or r['fundingRate']))
                 for r in page if r.get('instId', inst) == inst]
        if len(page) < OKX_PAGE:
            return rows
        oldest = min(int(r['fundingTime']) for r in page)
        if oldest < FUNDING_START_MS or (after is not None and oldest >= after):
            return rows
        after = oldest
    raise RuntimeError(f'OKX funding-rate-history for {inst} did not end within {OKX_MAX_PAGES} pages')


def _okx_archive(family: str, inst: str) -> list[tuple[int, float]]:
    def month_ms(m: int) -> int:
        return int(datetime(m // 12, m % 12 + 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    first = datetime.fromtimestamp(FUNDING_START_MS / 1000, timezone.utc)
    now = datetime.fromtimestamp(time.time(), timezone.utc)
    month, last, urls = first.year * 12 + first.month - 1, now.year * 12 + now.month - 1, []
    while month <= last:
        end = min(month + OKX_ARCHIVE_MONTHS - 1, last)
        data = _okx_get('market-data-history', {'module': 3, 'instType': 'SWAP', 'instFamilyList': family,
                                                'dateAggrType': 'monthly', 'begin': month_ms(month),
                                                'end': month_ms(end)})
        urls += [g['url'] for block in data for d in block.get('details') or [] for g in d.get('groupDetails') or []]
        month = end + 1
    rows = []
    for url in sorted(set(urls)):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != 'https' or not (parts.hostname or '').endswith('.okx.com'):
            raise ValueError(f'unexpected OKX archive URL {url!r}')
        with zipfile.ZipFile(io.BytesIO(_get_bytes(url))) as z:
            for name in z.namelist():  # read as text: each rate parses exactly as the API's and Binance's do
                csv = pd.read_csv(io.BytesIO(z.read(name)), dtype=str, keep_default_na=False)
                csv = csv[csv['instrument_name'] == inst]
                rows += [(int(t), _okx_rate(r)) for t, r in zip(csv['funding_time'], csv['funding_rate'])]
    return rows


def panel(symbols: list[str], field: str | None = None, start: str | None = None,
          refresh: bool = False) -> dict[str, pd.DataFrame] | pd.DataFrame:
    """Aligned OHLCV panel: {field: DataFrame[date x symbol]}, or one field.

    Dates are the union of trading days; rows before a symbol listed are NaN, so a
    strategy only sees an asset once it exists (no survivorship back-fill).
    """
    frames = {s: bars(s, refresh) for s in symbols}
    fields = ('open', 'high', 'low', 'close', 'volume')
    out = {f: pd.DataFrame({s: df[f] for s, df in frames.items()}).sort_index() for f in fields}
    union = out['close'].index  # receipt only
    if any(s in CRYPTO for s in symbols) and not all(s in CRYPTO for s in symbols):
        # Mixed calendars: keep exchange days only, and do it before gap filling, so weekends
        # never become flat ETF days (crypto rows are sampled at their UTC daily close).
        days = out['close'][[s for s in symbols if s not in CRYPTO]].dropna(how='all').index
        out = {f: v.reindex(days) for f, v in out.items()}
    aligned = dict(out)  # receipt only: the frames before _clean (it returns new frames, never edits these)
    out = _clean(out)
    if start:
        out = {f: v.loc[start:] for f, v in out.items()}
    _rx.record_panel(CACHE, symbols, frames, union, aligned, out, start, refresh, DATA_VERSION)
    return out[field] if field else out


# The longest hole ``_clean`` fills flat: the real bars around it at most this many calendar days apart. The longest in
# the desk's cache on 2026-11-24 is 9 (HUBB, July 1972; the 2001-09-11 closure is 7): the cap changes no cached series.
MAX_FLAT_FILL_DAYS = 14


def _clean(out: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Repair provider glitches without inventing history.

    * A date is a trading day if any tradable symbol (not a ``^`` index) has a
      bar. Yahoo reports ``^VIX`` on US holidays; those index-only rows are dropped.
    * A missing bar inside a symbol's history becomes a flat day (close carried
      forward, open/high/low = that close, volume 0), so one gap cannot blank a
      150-day moving average for months; only inside a hole whose real bars are at
      most ``MAX_FLAT_FILL_DAYS`` calendar days apart (#3548). A longer hole stays
      missing rather than becoming an invented flat stretch.
    """
    close = out['close']
    tradable = [c for c in close.columns if not str(c).startswith('^')]
    if tradable:
        out = {f: v.loc[close[tradable].notna().any(axis=1)] for f, v in out.items()}
    close = out['close']
    day = pd.DataFrame({c: close.index for c in close.columns}, index=close.index)
    real = day.where(close.notna())
    span = real.bfill() - real.ffill()  # calendar span between the real bars around each row (0 on a real bar)
    inside = span <= pd.Timedelta(days=MAX_FLAT_FILL_DAYS)
    filled = close.ffill().where(inside)
    for f in ('open', 'high', 'low'):
        out[f] = out[f].fillna(filled)
    out['volume'] = out['volume'].where(~(inside & close.isna()), 0.0)
    out['close'] = filled.where(inside, close)
    return out


def last_updated() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')
