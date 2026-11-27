"""Read-only market data for the terminal: chart candles, quotes and the strategy account's equity curve.

Four GET endpoints, all cached in-process so a room full of open browser tabs costs the
upstream APIs almost nothing:

    /api/bars?symbol=BTC/USD&tf=1Hour&limit=300   Alpaca candles (crypto if the symbol has a '/'; stocks: IEX intraday,
                                                  SIP daily and weekly with an IEX fallback: ``SIP_DELAY``)
    /api/quotes?symbols=BTC/USD,SPY               latest price, bid/ask and change vs the last finished session's close (5 s cache)
    /api/equity?period=1D                         intraday equity of the Alpaca strategy paper account (1 min cache;
                                                  points off the account snapshot are dropped and counted in dropped_n)
    /api/kalshi/candles?ticker=KX...&interval=60  Kalshi production candlesticks plus market metadata (public API)

Inputs are validated strictly, errors are JSON (``{"error": code, "detail": text}``), and a failing
upstream falls back to the last good value (marked ``stale``). Without Alpaca keys the Alpaca
endpoints answer 503 ``not_configured`` so the UI can show a placeholder. Bars and quotes are
market data and read ``lab.trading.safety.market_data_keys`` (the empty data account, else the strategy keys);
equity is the strategy account's own data and reads the strategy keys only. Nothing here places
orders or needs production money credentials; the Kalshi calls are unauthenticated market data.
``/api/sparks`` (hourly closes for v1's blotter sparklines; no v2 caller) was retired in #538 B3: it answers 404.

The account marks (``marks``: held US symbols' regular-session closes and stale coins' quotes, for ``/api/desk``'s
``positions_index``) are no endpoint: a request reads their cache, and a background thread refreshes it (``serve_marks``).
"""
from datetime import datetime, timezone
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ALPACA_DATA = 'https://data.alpaca.markets'
KALSHI = 'https://api.elections.kalshi.com/trade-api/v2'

# Stocks/ETFs (BRK.B style allowed) or crypto pairs such as BTC/USD.
SYMBOL = re.compile(r'^[A-Z0-9]{1,10}(\.[A-Z]{1,2})?(/(USD|USDT|USDC|BTC))?$')
TICKER = re.compile(r'^[A-Z0-9][A-Z0-9.\-]{2,79}$')
TIMEFRAMES = {'1Min': 60, '5Min': 300, '15Min': 900, '1Hour': 3600, '4Hour': 14400, '1Day': 86400, '1Week': 604800}
KALSHI_INTERVALS = (1, 60, 1440)
MAX_SYMBOLS = 60
ERROR_TTL = 15  # seconds a failed upstream call is remembered, so retries do not hammer it
# The service ran in 1 GB (sized so on GCP too): the cache is capped by entries and by the rows (bars, candles,
# equity points) it holds, and the oldest entries are evicted first. ~60k rows is roughly 30 MB.
MAX_ENTRIES = 256
MAX_ROWS = 60_000
# Daily and weekly stock bars (critic round 3, rank 18: R3-TV-08): the consolidated SIP tape, split and dividend
# adjusted (``adjustment=all``), as the signals read their daily bars (lab/desk/regime.py ``daily_bars``, lab/trading/live.py), so a
# rule level drawn on the chart is measured on the same closes. The request ends ``SIP_DELAY`` back, since Alpaca's basic
# plan refuses SIP data newer than 15 minutes; when SIP is refused or fails, the same bars come from IEX (no end bound)
# and the response says so (``feed_id: 'iex'``, ``fallback``). Intraday timeframes stay on IEX with ``adjustment=split``.
SIP_DELAY = 900  # seconds
FEEDS = {'sip': 'Alpaca SIP (consolidated US tape) through 15 min ago, split and dividend adjusted',
         'iex': 'Alpaca IEX (a subset of US volume)', 'crypto': 'Alpaca crypto (US)'}


class MarketError(Exception):
    def __init__(self, status: int, code: str, detail: str = ''):
        super().__init__(detail or code)
        self.status, self.code, self.detail = status, code, detail


_cache: dict = {}
_lock = threading.Lock()


def _rows(value) -> int:
    """Approximate size of a cached value: the number of bars, candles or points it carries."""
    if not isinstance(value, dict):
        return 1
    return max(1, sum(len(value[k]) for k in ('bars', 'candles', 'points', 'quotes') if isinstance(value.get(k), (list, dict))))


def _store(key, entry):
    """Insert under the lock, then evict the oldest entries until both caps hold."""
    entry['rows'] = _rows(entry.get('value') if entry.get('ok') else entry.get('last'))
    _cache.pop(key, None)  # re-insert so dict order is insertion (age) order
    _cache[key] = entry
    total = sum(e['rows'] for e in _cache.values())
    while len(_cache) > 1 and (len(_cache) > MAX_ENTRIES or total > MAX_ROWS):
        oldest = next(iter(_cache))
        total -= _cache.pop(oldest)['rows']


def fetch_json(url: str, headers: dict | None = None, timeout: int = 10):
    """The single network call of this module (tests patch it)."""
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'research-desk-terminal', **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def cached(key, ttl: float, fn):
    """Value for ``key`` if younger than ``ttl``; otherwise recompute. On failure serve the last good value."""
    now = time.time()
    with _lock:
        hit = _cache.get(key)
    if hit and now - hit['at'] < (ttl if hit['ok'] else ERROR_TTL):
        if hit['ok']:
            return hit['value']
        if hit.get('last') is not None:
            return {**hit['last'], 'stale': True}
        raise hit['error']
    try:
        value = fn()
    except MarketError as e:
        if e.status < 500:
            raise  # a bad request is not an upstream outage
        error = e
    except urllib.error.HTTPError as e:
        error = MarketError(404 if e.code == 404 else 502, 'not_found' if e.code == 404 else 'upstream_error', f'upstream HTTP {e.code}')
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as e:
        error = MarketError(502, 'upstream_error', type(e).__name__)
    else:
        with _lock:
            _store(key, {'at': now, 'ok': True, 'value': value})
        return value
    last = hit['value'] if hit and hit['ok'] else (hit or {}).get('last')
    with _lock:
        _store(key, {'at': now, 'ok': False, 'error': error, 'last': last})
    if last is not None and error.status >= 500:
        return {**last, 'stale': True}
    raise error


def clear_cache():
    with _lock:
        _cache.clear()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _epoch(stamp) -> int | None:
    try:
        return int(datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).timestamp())
    except (TypeError, ValueError):
        return None


def _num(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float('inf') else None


# ------------------------------------------------------------------ Alpaca

def _market_data_headers() -> dict:
    """Headers for market-data reads only (bars, quotes): ALPACA_DATA_KEY/SECRET (the empty data
    account, staging and production), else the strategy keys, via ``lab.trading.safety.market_data_keys``."""
    from lab.trading import safety
    headers = safety.market_data_headers()
    if not headers:
        raise MarketError(503, 'not_configured', 'Alpaca market data keys are not set in this environment')
    return headers


def _account_headers() -> dict:
    """Headers for the strategy account's own data (equity history): the strategy keys only, never the data key."""
    from lab.trading.live import Alpaca
    a = Alpaca()
    if not a.configured:
        raise MarketError(503, 'not_configured', 'Alpaca strategy account keys are not set in this environment')
    return {'APCA-API-KEY-ID': a.key, 'APCA-API-SECRET-KEY': a.secret}


def _symbol(value: str) -> str:
    s = (value or '').strip().upper()
    if not SYMBOL.match(s):
        raise MarketError(400, 'bad_symbol', 'symbols look like SPY, BRK.B or BTC/USD')
    return s


def _symbols(value: str) -> list[str]:
    items = [x for x in (value or '').split(',') if x.strip()]
    if not items or len(items) > MAX_SYMBOLS:
        raise MarketError(400, 'bad_symbols', f'pass 1 to {MAX_SYMBOLS} comma-separated symbols')
    return sorted({_symbol(x) for x in items})


def _bar(b: dict) -> dict | None:
    t = _epoch(b.get('t'))
    vals = [_num(b.get(k)) for k in 'ohlc']
    if t is None or any(v is None for v in vals):
        return None
    return {'t': t, 'o': vals[0], 'h': vals[1], 'l': vals[2], 'c': vals[3], 'v': _num(b.get('v')) or 0.0}


def _bars_url(symbols: list[str], crypto: bool, params: dict, feed: str = 'iex', adjustment: str = 'split') -> str:
    q = urllib.parse.urlencode({'symbols': ','.join(symbols), **params}, safe='/,')
    return f'{ALPACA_DATA}/v1beta3/crypto/us/bars?{q}' if crypto else f'{ALPACA_DATA}/v2/stocks/bars?{q}&feed={feed}&adjustment={adjustment}'


def _upstream(e: Exception) -> str:
    """A failed upstream call in a few words for the response (``fallback.error``): never a URL or a header."""
    return f'HTTP {e.code}' if isinstance(e, urllib.error.HTTPError) else type(e).__name__


ATR_N = 20  # sessions in the daily bars' average true range


def atr(rows: list[dict], n: int = ATR_N) -> dict | None:
    """The simple average of the last ``n`` true ranges of daily bars (max of high-low, |high-prev close|, |low-prev
    close|), in price and as a share of the last close, so a stop can be sized on any name (the desk analyst's ideas);
    None with fewer than ``n`` + 1 bars."""
    if len(rows) < n + 1:
        return None
    tr = [max(b['h'] - b['l'], abs(b['h'] - p['c']), abs(b['l'] - p['c'])) for p, b in zip(rows[-n - 1:-1], rows[-n:])]
    value, last = sum(tr) / n, rows[-1]['c']
    return {'n': n, 'value': round(value, 4), 'pct': round(value / last, 5) if last else None, 'through': rows[-1]['t']}


def bars(symbol: str, tf: str = '1Hour', limit: int = 300) -> dict:
    symbol = _symbol(symbol)
    if tf not in TIMEFRAMES:
        raise MarketError(400, 'bad_timeframe', 'tf is one of ' + ', '.join(TIMEFRAMES))
    if not 10 <= limit <= 1000:
        raise MarketError(400, 'bad_limit', 'limit is 10 to 1000')
    headers = _market_data_headers()
    crypto = '/' in symbol

    def load():
        secs = TIMEFRAMES[tf]
        # Stocks only trade ~6.5 of 24 hours and 5 of 7 days, so look further back for the same bar count.
        stretch = 1.3 if crypto else (1.6 if secs >= 86400 else 5.0)
        now = time.time()
        start = now - limit * secs * stretch - (0 if crypto else 4 * 86400)
        params = {'timeframe': tf, 'start': _iso(start), 'limit': limit, 'sort': 'desc'}
        out = {'symbol': symbol, 'tf': tf, 'asset_class': 'crypto' if crypto else 'us_equity'}
        if crypto or secs < 86400:  # unchanged: crypto bars, and IEX split-adjusted stock bars for intraday
            body = fetch_json(_bars_url([symbol], crypto, params), headers)
            feed, adjustment = ('crypto', None) if crypto else ('iex', 'split')
        else:  # daily and weekly stock bars: SIP, all-adjusted, ending SIP_DELAY back; IEX when SIP fails (SIP_DELAY)
            end = _iso(now - SIP_DELAY)
            feed, adjustment = 'sip', 'all'
            try:
                body = fetch_json(_bars_url([symbol], False, {**params, 'end': end}, 'sip', 'all'), headers)
                out['end'] = end
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as e:
                body, feed = fetch_json(_bars_url([symbol], False, params, 'iex', 'all'), headers), 'iex'
                out['fallback'] = {'from': 'sip', 'error': _upstream(e)}
        rows = [b for b in map(_bar, (body.get('bars') or {}).get(symbol) or []) if b]
        rows.sort(key=lambda b: b['t'])
        label = FEEDS[feed] + (' (SIP unavailable: ' + out['fallback']['error'] + '), split and dividend adjusted'
                               if 'fallback' in out else '')
        # ``adjustment`` is what the request asked for: 'split' prices (dividends not added) read basis 'price', 'all'
        # (split and dividend adjusted) read basis 'total', as lab/desk/regime.py labels its all-adjusted returns
        return {**out, 'feed': label, 'feed_id': feed, 'adjustment': adjustment, 'basis': 'total' if adjustment == 'all' else 'price',
                'bars': rows, **({'atr': atr(rows)} if tf == '1Day' else {}), 'at': _iso(time.time())}

    return cached(('bars', symbol, tf, limit), 30 if TIMEFRAMES[tf] < 86400 else 300, load)


def _prior_close(day: dict, prev: dict, now: datetime | None = None) -> tuple[float | None, str | None, bool | None]:
    """``(close, session, market_open)`` of the session a US stock's move is measured from: the last finished session (the
    snapshot's ``dailyBar`` before the open, after hours and on a weekend), or the one before today's while NYSE trades
    (its ``prevDailyBar``). Alpaca's ``prevDailyBar`` is only the day before ``dailyBar``, so before 09:30 it is two
    sessions back. ``(None, None, None)`` when no bar is the right one or the calendar does not cover the day."""
    try:
        where = nyse_session(now or datetime.now(timezone.utc))
    except Exception:  # noqa: BLE001 - a calendar gap must not cost the quote
        where = None
    if not where:
        return None, None, None
    regular = where['state'] == 'regular'
    for bar in (day, prev):
        close, session = _num(bar.get('c')), _session_of(bar.get('t'))
        if close and session and (session < where['session'] if regular else session == where['session']):
            return close, session, regular
    return None, None, regular


def _quote(snap: dict, crypto: bool) -> dict:
    q, trade = snap.get('latestQuote') or {}, snap.get('latestTrade') or {}
    day, prev = snap.get('dailyBar') or {}, snap.get('prevDailyBar') or {}
    bid, ask, last = _num(q.get('bp')), _num(q.get('ap')), _num(trade.get('p'))
    # Crypto trades on Alpaca are sparse; the quote midpoint is the better live price there.
    price = (bid + ask) / 2 if crypto and bid and ask and ask >= bid else last or _num(day.get('c'))
    session = market_open = None
    if crypto:
        ref = _num(prev.get('c'))
    else:  # a stock moves from the last finished session's close, not from the one before it (#2355)
        ref, session, market_open = _prior_close(day, prev)
    return {'price': price, 'bid': bid, 'ask': ask, 'prev_close': ref, 'prev_close_session': session, 'market_open': market_open,
            'change': price - ref if price and ref else None,
            'change_pct': price / ref - 1 if price and ref else None, 'day_high': _num(day.get('h')), 'day_low': _num(day.get('l')),
            'at': q.get('t') if crypto else trade.get('t') or q.get('t'), 'asset_class': 'crypto' if crypto else 'us_equity'}


def quotes(symbols: str) -> dict:
    symbols = _symbols(symbols)
    headers = _market_data_headers()

    def load():
        crypto, stocks, out = [s for s in symbols if '/' in s], [s for s in symbols if '/' not in s], {}
        if crypto:
            q = urllib.parse.urlencode({'symbols': ','.join(crypto)}, safe='/,')
            for s, snap in (fetch_json(f'{ALPACA_DATA}/v1beta3/crypto/us/snapshots?{q}', headers).get('snapshots') or {}).items():
                out[s] = _quote(snap or {}, True)
        if stocks:
            q = urllib.parse.urlencode({'symbols': ','.join(stocks), 'feed': 'iex'}, safe=',')
            for s, snap in (fetch_json(f'{ALPACA_DATA}/v2/stocks/snapshots?{q}', headers) or {}).items():
                out[s] = _quote(snap or {}, False)
        return {'quotes': out, 'at': _iso(time.time()),
                'note': 'Crypto: quote midpoint, change since 00:00 UTC. Stocks: IEX last trade, change vs the close of the last finished session (prev_close_session).'}

    return cached(('quotes', tuple(symbols)), 5, load)


EQUITY_PERIODS = {'1D': '5Min', '1W': '15Min', '1M': '1D', '3M': '1D', '1A': '1D', 'ALL': '1D'}
EQUITY_REQUEST = {'ALL': '1A'}  # Alpaca has no "all": the longest period it serves is a year, and the account is younger
FLOW_TYPES = ('JNLC', 'CSD', 'CSW')  # the broker's cash journals and deposits/withdrawals; fees and dividends are performance
EQUITY_BAND = (0.5, 1.5)  # a history point outside this multiple of the account's prior close is not this account's equity


def _equity_reference(account, base) -> tuple[float | None, str | None]:
    """What history points are checked against: the account's prior close (``last_equity``, the baseline the header
    uses), else its current equity (a paper account before its first close), else the history's own ``base_value``
    (when the account read failed)."""
    a = account if isinstance(account, dict) else {}
    for value, source in ((a.get('last_equity'), 'account_last_equity'), (a.get('equity'), 'account_equity'), (base, 'history_base_value')):
        x = _num(value)
        if x and x > 0:
            return x, source
    return None, None


def _guard_points(h: dict, ref, since=None) -> tuple[list, int]:
    """(kept points, number of nonzero points dropped) of one portfolio-history response, checked against ``ref``.
    Values are kept exactly as sent or dropped, never rescaled. ``since`` drops nothing, it only trims the window."""
    base = _num(h.get('base_value'))
    lo, hi = (EQUITY_BAND[0] * ref, EQUITY_BAND[1] * ref) if ref else (None, None)
    points, dropped = [], 0
    for t, v in zip(h.get('timestamp') or [], map(_num, h.get('equity') or [])):
        if not isinstance(t, (int, float)) or not v or (since is not None and t < since):
            continue  # before the account was funded Alpaca reports zeros: no data, not a bad value
        # Multi-day intraday history on a young paper account can report P&L-sized numbers as equity (below
        # 0.2 x base), and a 1D window can double-count the funding (above the band); neither is drawn.
        if (base and v <= 0.2 * base) or (ref and not lo <= v <= hi):
            dropped += 1
            continue
        points.append([int(t), v])
    return points, dropped


def _daily_fields(h: dict, points: list) -> dict:
    """``first_at``, ``markers`` (the broker's deposits and journals on a kept bar: ``kind: 'cashflow'``, ``amount``) and
    ``change`` (last minus first, without them) of a daily history; recorded values, nothing filled in."""
    flows = h.get('cashflow') if isinstance(h.get('cashflow'), dict) else {}
    kept = {p[0] for p in points}
    markers = []
    for i, t in enumerate(h.get('timestamp') or []):
        amount = sum(_num(s[i]) or 0 for k, s in flows.items() if k in FLOW_TYPES and isinstance(s, list) and i < len(s))
        if t in kept and amount:
            markers.append({'at': int(t), 'kind': 'cashflow', 'amount': round(amount, 2)})
    change = round(points[-1][1] - points[0][1] - sum(m['amount'] for m in markers if m['at'] > points[0][0]), 2) if len(points) > 1 else None
    return {'first_at': _iso(points[0][0]) if points else None, 'markers': markers, 'change': change,
            'basis': "Alpaca's daily portfolio history (the broker's own read); the first bar is the first funded day"}


def equity(period: str = '1D') -> dict:
    """Intraday equity of the Alpaca strategy paper account (portfolio history, 24h reporting for crypto).

    Points that disagree with the account snapshot are dropped, never rescaled: outside ``EQUITY_BAND`` times the
    account's ``last_equity`` (issue #69: on 2026-09-25/26 Alpaca's 1D history booked the paper account's funding as
    +$100,000 profit and reported every point at twice the real equity, while 1W at the same timestamps was right).
    ``dropped_n`` counts the nonzero points dropped so the UI can say the curve has a gap; ``guard`` says what they were
    checked against. When the guard drops more than half of a 1D history, the same 24 hours are read from the 1W history
    (15Min) and put through the same guard; if they pass, they are served with ``source: '1W-fallback'`` (``dropped_n``
    still counts the rejected 1D points), otherwise what survived of the 1D history is served."""
    if period not in EQUITY_PERIODS:
        raise MarketError(400, 'bad_period', 'period is one of ' + ', '.join(EQUITY_PERIODS))
    headers = _account_headers()

    def history(p):
        from lab.trading.live import PAPER
        q = {'period': EQUITY_REQUEST.get(p, p), 'timeframe': EQUITY_PERIODS[p], 'intraday_reporting': 'continuous'}
        if EQUITY_PERIODS[p] == '1D':
            q['cashflow_types'] = 'ALL'  # daily bars carry the deposits and journals, which are marked, not performance
        q = urllib.parse.urlencode(q)
        return fetch_json(f'{PAPER}/v2/account/portfolio/history?{q}', headers)

    def load():
        from lab.trading.live import PAPER
        h = history(period)
        try:  # the snapshot the points are checked against; without it the history's own base is the reference
            account = fetch_json(f'{PAPER}/v2/account', headers)
        except Exception as e:  # noqa: BLE001 - a failed snapshot read must not cost the chart
            print(f'equity guard: account read failed ({type(e).__name__}); checking against base_value', flush=True)
            account = None
        base = _num(h.get('base_value'))
        ref, ref_source = _equity_reference(account, base)
        points, dropped = _guard_points(h, ref)
        out = {'period': period, 'timeframe': EQUITY_PERIODS[period], 'points': points, 'base_value': base, 'dropped_n': dropped,
               'source': 'history', 'guard': {'reference': ref, 'source': ref_source, 'band': list(EQUITY_BAND)}, 'at': _iso(time.time())}
        if EQUITY_PERIODS[period] == '1D':
            out |= _daily_fields(h, points)
        if dropped:
            print(f'equity guard: dropped {dropped} of {dropped + len(points)} {period} points '
                  f'(reference {ref} from {ref_source}, band {list(EQUITY_BAND)}, base_value {base})', flush=True)
        if period == '1D' and dropped * 2 > dropped + len(points):
            stamps = [t for t in h.get('timestamp') or [] if isinstance(t, (int, float))]
            since = min(stamps) if stamps else time.time() - 86400  # the same 24 hours the 1D window covers
            try:
                week = history('1W')
            except Exception as e:  # noqa: BLE001 - the fallback read failing leaves the guarded 1D history
                print(f'equity guard: 1W fallback read failed ({type(e).__name__}); serving the guarded 1D history', flush=True)
                return {**out, 'fallback': {'source': '1W', 'error': type(e).__name__}}
            alt, alt_dropped = _guard_points(week, ref, since)
            if alt and alt_dropped * 2 <= alt_dropped + len(alt):
                print(f'equity guard: serving {len(alt)} 1W points for the 1D curve ({alt_dropped} dropped)', flush=True)
                return {**out, 'points': alt, 'timeframe': EQUITY_PERIODS['1W'], 'source': '1W-fallback',
                        'fallback': {'source': '1W', 'dropped_n': alt_dropped}}
            print(f'equity guard: the 1W fallback failed the guard too ({alt_dropped} of {alt_dropped + len(alt)} dropped)', flush=True)
            return {**out, 'fallback': {'source': '1W', 'dropped_n': alt_dropped, 'rejected': True}}
        return out

    return cached(('equity', period), 60, load)


# ------------------------------------------------------------------ account marks (critique round 4)

# What the strategy account's position rows need besides Alpaca's own marks (expert critique round 4, slice
# account-truth-after-hours: R4-BB-07, R4-TV-05). A background thread reads them into this module's cache: a read of the
# cache (``marks``) that finds it a minute old starts one (``serve_marks``, which terminal/service.py ``main`` turns on)
# and never waits for it, so a request never reads upstream.
# * ``closes``: each held US symbol's regular-session close of the last NYSE session that has closed (``nyse_session``).
#   From ``SIP_DELAY`` after that close (16:15 ET; 13:15 on an early close) it is the SIP daily bar, unadjusted: the
#   consolidated tape's official close, final for its session. Before then, or while SIP fails, it is IEX's
#   regular-session close (its snapshot's ``dailyBar``: IEX's last regular-hours trade, a proxy a few bp off the official
#   close), read after the close only, and replaced by the SIP close once that is read.
# * ``quotes``: the latest Alpaca quote of each coin the account job flagged stale (``stale_quote``), with its midpoint.
# * ``at`` and ``errors``: when the cache was last refreshed, and each feed whose latest read failed (``{feed: {error,
#   at}}``: ``sip``, ``iex``, ``quotes``, or ``refresh`` when the whole refresh failed, keys missing included), so a
#   failed read is served as failed and never as one not made yet (review of #750; terminal/service.py ``marks_status``).
MARKS_EVERY = 60    # seconds: a read of the cache starts a background refresh when the last one started this long ago
MARKS_RETRY = 300   # seconds a feed that failed for a session is left alone before it is tried again
CLOSE_SOURCES = {
    'sip': 'Alpaca SIP daily bar, unadjusted: the official regular-session close (consolidated tape), read from 15 min '
           'after the close',
    'iex': "Alpaca IEX regular-session close (IEX's last regular-hours trade): a proxy for the official close, read after "
           'the close until the SIP daily bar is read (15 min after it)'}
_MARKS = {'closes': {}, 'quotes': {}, 'at': None, 'errors': {}, 'tried': {}}
_MARKS_LOCK = threading.Lock()
_REFRESH = {'stop': None, 'wanted': None, 'thread': None, 'started': float('-inf'), 'last_error': None}  # ``serve_marks``


def _ny_tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo('America/New_York')


def nyse_session(at: datetime) -> dict | None:
    """Where NYSE stands at ``at`` (an aware time), from ``lab.calendars.nyse`` (holidays and early closes included):
    ``{'state': 'regular', 'session', 'closes_at'}`` from 09:30 New York to that day's close on a trading day, else
    ``{'state': 'closed', 'session', 'closes_at'}`` with ``session`` the last session whose close is at or before ``at``
    (after hours, pre-market, a weekend or a holiday). ``session`` is its New York date (ISO), ``closes_at`` its close as
    an aware UTC time. None when the calendar does not cover the dates."""
    from datetime import timedelta
    from lab.calendars import nyse as nyse_calendar
    ny = _ny_tz()
    d = at.astimezone(ny).date()
    for _ in range(10):  # a weekend plus a holiday is at most four days back
        if not nyse_calendar.covers(d):
            return None
        if d.weekday() < 5 and d.isoformat() not in nyse_calendar.HOLIDAYS:
            h, m = nyse_calendar.close_time(d)
            closes = datetime(d.year, d.month, d.day, h, m, tzinfo=ny)
            if at >= closes:
                return {'state': 'closed', 'session': d.isoformat(), 'closes_at': closes.astimezone(timezone.utc)}
            if at >= datetime(d.year, d.month, d.day, 9, 30, tzinfo=ny):
                return {'state': 'regular', 'session': d.isoformat(), 'closes_at': closes.astimezone(timezone.utc)}
        d -= timedelta(days=1)
    return None


def _session_of(stamp) -> str | None:
    """The New York date (ISO) of a daily bar's ``t`` (Alpaca stamps a session's bar at its New York midnight)."""
    t = _epoch(stamp)
    return None if t is None else datetime.fromtimestamp(t, _ny_tz()).date().isoformat()


def _sip_closes(symbols: list[str], session: str, closes_at: datetime, headers: dict) -> dict[str, float]:
    """{symbol: close} of ``session``'s SIP daily bars, unadjusted (positions are marked in raw prices), requested from
    the session's New York midnight to its close: one request for every symbol."""
    from datetime import date
    d = date.fromisoformat(session)
    start = datetime(d.year, d.month, d.day, tzinfo=_ny_tz()).timestamp()
    body = fetch_json(_bars_url(symbols, False, {'timeframe': '1Day', 'start': _iso(start), 'end': _iso(closes_at.timestamp()),
                                                 'limit': 1000}, 'sip', 'raw'), headers)
    out = {}
    for s, rows in (body.get('bars') or {}).items():
        for b in rows or []:
            c = _num((b or {}).get('c'))
            if s in symbols and c and c > 0 and _session_of(b.get('t')) == session:
                out[s] = c
    return out


def _iex_closes(symbols: list[str], session: str, headers: dict) -> dict[str, float]:
    """{symbol: close} of ``session`` from IEX snapshots: the ``dailyBar`` (IEX's regular-session bar of the latest
    session), only when it is ``session``'s. Read after that session's close only (``refresh_marks``)."""
    q = urllib.parse.urlencode({'symbols': ','.join(symbols), 'feed': 'iex'}, safe=',')
    out = {}
    for s, snap in (fetch_json(f'{ALPACA_DATA}/v2/stocks/snapshots?{q}', headers) or {}).items():
        bar = (snap or {}).get('dailyBar') or {}
        c = _num(bar.get('c'))
        if s in symbols and c and c > 0 and _session_of(bar.get('t')) == session:
            out[s] = c
    return out


def _coin_quotes(coins: list[str], headers: dict, read_at: str) -> dict[str, dict]:
    """{pair: {price, bid, ask, at, read_at}} from Alpaca's latest crypto quotes: ``price`` is the midpoint of a
    two-sided quote (bid > 0, ask >= bid), ``at`` the quote's own time; a one-sided or crossed quote is left out."""
    q = urllib.parse.urlencode({'symbols': ','.join(coins)}, safe='/,')
    out = {}
    for s, x in ((fetch_json(f'{ALPACA_DATA}/v1beta3/crypto/us/latest/quotes?{q}', headers) or {}).get('quotes') or {}).items():
        bid, ask = _num((x or {}).get('bp')), _num((x or {}).get('ap'))
        if s in coins and bid and ask and bid > 0 and ask >= bid:
            out[s] = {'price': (bid + ask) / 2, 'bid': bid, 'ask': ask, 'at': x.get('t'), 'read_at': read_at}
    return out


def refresh_marks(stocks=(), coins=(), now: datetime | None = None) -> dict:
    """One read of the account marks (a background refresh's, ``serve_marks``; never a request's): the regular-session closes of
    ``stocks`` (US symbols) and the latest quotes of ``coins`` (pairs such as ``YFI/USD``), into the cache. Returns
    ``marks()``. Outside regular hours only, the closes of the last closed session (``nyse_session``) that the cache does
    not hold yet: SIP once ``SIP_DELAY`` has passed since that close, else (or for what SIP did not answer) IEX; a close
    already held is not read again, except an IEX one, which SIP replaces. A failed feed keeps what the cache holds, is
    named in ``errors`` (``{feed: {error, at}}``, ``at`` its failed attempt) and is retried after ``MARKS_RETRY``; until
    then, and while that session's closes are still wanted from it, its error stays named, so a failure is never served
    as no error between two attempts. A feed that answers, or is no longer needed, drops its error. Raises
    ``MarketError`` (503 ``not_configured``) without Alpaca market-data keys (``_refresh_once`` records that)."""
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    stocks = sorted({s for s in (str(x).strip().upper() for x in stocks or ()) if SYMBOL.match(s) and '/' not in s})
    coins = sorted({s for s in (str(x).strip().upper() for x in coins or ()) if SYMBOL.match(s) and '/' in s})
    headers = _market_data_headers()
    stamp, ts = _iso(now.timestamp()), now.timestamp()
    with _MARKS_LOCK:
        held, tried, before = dict(_MARKS['closes']), dict(_MARKS['tried']), dict(_MARKS['errors'])
    errors, got = {}, {}
    state = nyse_session(now)
    if stocks and state and state['state'] == 'closed':
        session, closes_at = state['session'], state['closes_at']
        mine = {s: c for s, c in held.items() if c.get('session') == session}
        sip_due = now >= closes_at + timedelta(seconds=SIP_DELAY)
        want = [s for s in stocks if s not in mine or (sip_due and mine[s].get('basis') != 'sip')]
        due = lambda feed: ts - tried.get(f'{feed}:{session}', float('-inf')) >= MARKS_RETRY
        for feed, read in (('sip', _sip_closes), ('iex', _iex_closes)):
            todo = [s for s in want if s not in got and (feed == 'sip' or s not in mine)]
            if not todo or (feed == 'sip' and not sip_due):
                continue
            if not due(feed):  # it failed for this session within MARKS_RETRY: still failed, as far as anyone knows
                if isinstance(before.get(feed), dict):
                    errors[feed] = before[feed]
                continue
            try:
                closes = read(todo, session, closes_at, headers) if feed == 'sip' else read(todo, session, headers)
            except Exception as e:  # noqa: BLE001 - display data: a failed feed keeps the cache and is retried later
                errors[feed], tried[f'{feed}:{session}'] = {'error': _upstream(e), 'at': stamp}, ts
                continue
            got.update({s: {'session': session, 'price': c, 'basis': feed, 'read_at': stamp} for s, c in closes.items()})
    quotes = None
    if coins:
        try:
            quotes = _coin_quotes(coins, headers, stamp)
        except Exception as e:  # noqa: BLE001 - as above: the cached quotes stay and age out (terminal/service.py)
            errors['quotes'] = {'error': _upstream(e), 'at': stamp}
    with _MARKS_LOCK:
        _MARKS['closes'] = {s: got.get(s) or _MARKS['closes'][s] for s in stocks if s in got or s in _MARKS['closes']}
        if quotes is not None or not coins:
            _MARKS['quotes'] = quotes or {}
        _MARKS['tried'] = {k: v for k, v in tried.items() if ts - v < MARKS_RETRY}
        _MARKS['at'], _MARKS['errors'] = stamp, errors
    return marks()


def marks() -> dict:
    """The cached account marks, a copy: ``{closes: {SYMBOL: {session, price, basis, read_at}}, quotes: {PAIR: {price,
    bid, ask, at, read_at}}, at, errors: {feed: {error, at}}}`` (``refresh_marks``; ``basis`` is a ``CLOSE_SOURCES`` key;
    ``at`` null and ``errors`` empty before the first refresh). Never reads upstream, so a request that serves them
    never waits on a fetch; while ``serve_marks`` is on, a stale cache starts one background refresh (``_kick``) and is
    served as it is."""
    with _MARKS_LOCK:
        out = {'closes': {k: dict(v) for k, v in _MARKS['closes'].items()},
               'quotes': {k: dict(v) for k, v in _MARKS['quotes'].items()}, 'at': _MARKS['at'],
               'errors': {k: dict(v) for k, v in _MARKS['errors'].items()}}
        _kick(time.time())
    return out


def clear_marks():
    with _MARKS_LOCK:
        _MARKS.update(closes={}, quotes={}, at=None, errors={}, tried={})


def serve_marks(stop, wanted):
    """Turn on the background refresh (terminal/service.py ``main``, while it serves): until ``stop`` is set, a
    ``marks()`` read that finds the last refresh started ``MARKS_EVERY`` or more ago starts one ``refresh_marks`` of
    ``wanted()`` (``(stocks, coins)``: the account job's held US symbols and stale coins) on a daemon thread, one at a
    time, and returns at once with what the cache holds. Off until this is called and again once ``stop`` is set, so a
    process that does not serve (tests, scripts) never reads upstream for them, and nothing is read while nobody reads."""
    with _MARKS_LOCK:
        _REFRESH.update(stop=stop, wanted=wanted, started=float('-inf'))


def _kick(now: float):
    """Start one background refresh when ``serve_marks`` turned it on and it is due (``marks``; under ``_MARKS_LOCK``)."""
    r = _REFRESH
    if (r['stop'] is None or r['stop'].is_set() or (r['thread'] is not None and r['thread'].is_alive())
            or now - r['started'] < MARKS_EVERY):
        return
    thread = threading.Thread(target=_refresh_once, args=(r['wanted'],), daemon=True, name='account-marks')
    thread.start()
    r['thread'], r['started'] = thread, now


def _failed(error: str, now: datetime | None = None):
    """Record a refresh that failed as a whole (``_refresh_once``): ``errors`` gains ``{'refresh': {error, at}}`` and
    ``at`` is its time, while the cached closes and quotes stay (and the quotes age out in terminal/service.py), so the
    desk serves the failure, never a cache that looks unread. The feeds' own errors stay too (#760, review of #750): a
    feed ``refresh_marks`` leaves alone for ``MARKS_RETRY`` carries its error forward from them, so the next refresh
    still serves it as failed, never as read."""
    stamp = _iso((now or datetime.now(timezone.utc)).timestamp())
    with _MARKS_LOCK:
        _MARKS['at'], _MARKS['errors'] = stamp, {**_MARKS['errors'], 'refresh': {'error': error, 'at': stamp}}


def _refresh_once(wanted):
    """One background refresh: ``refresh_marks`` of ``wanted()``, never raising. Without Alpaca market-data keys it
    reads nothing and records ``not_configured`` (``_failed``), unlogged; any other failure of the whole refresh is
    recorded the same way. A failure is logged once per new error, and the cache keeps its last values."""
    error = None
    try:
        stocks, coins = wanted()
        if stocks or coins:
            error = {k: v.get('error') for k, v in refresh_marks(stocks, coins)['errors'].items()} or None
    except MarketError as e:
        _failed(e.code)
        error = None if e.code == 'not_configured' else e.code
    except Exception as e:  # noqa: BLE001 - a failed refresh must not end in a traceback storm; the next read retries
        _failed(type(e).__name__)
        error = type(e).__name__
    if error and error != _REFRESH['last_error']:
        print(f'account marks: read failed ({error}); the cache keeps its last values', flush=True)
    _REFRESH['last_error'] = error


# ------------------------------------------------------------------ Kalshi

def _ticker(value: str) -> str:
    t = (value or '').strip().upper()
    if not TICKER.match(t):
        raise MarketError(400, 'bad_ticker', 'Kalshi tickers look like KXFEDDECISION-26OCT-H25')
    return t


def kalshi_market(ticker: str) -> dict:
    ticker = _ticker(ticker)

    def load():
        try:
            m = fetch_json(f'{KALSHI}/markets/{urllib.parse.quote(ticker)}').get('market') or {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise MarketError(404, 'unknown_ticker', 'Kalshi has no market with this ticker') from e
            raise
        return {'ticker': ticker, 'event': m.get('event_ticker'), 'series': (m.get('event_ticker') or ticker).split('-')[0],
                'title': m.get('title'), 'subtitle': m.get('yes_sub_title') or m.get('subtitle'), 'status': m.get('status'),
                'result': m.get('result') or None, 'open_time': m.get('open_time'), 'close_time': m.get('close_time'),
                'bid': _num(m.get('yes_bid_dollars')), 'ask': _num(m.get('yes_ask_dollars')), 'last': _num(m.get('last_price_dollars')),
                'volume': _num(m.get('volume_fp')), 'open_interest': _num(m.get('open_interest_fp'))}

    return cached(('kalshi-market', ticker), 60, load)


def _candle(c: dict) -> dict | None:
    t, price, bid, ask = c.get('end_period_ts'), c.get('price') or {}, c.get('yes_bid') or {}, c.get('yes_ask') or {}
    b, a = _num(bid.get('close_dollars')), _num(ask.get('close_dollars'))
    # Only a real two-sided quote makes a usable midpoint (an empty book reads 0 bid / 1 ask).
    mid = (a + b) / 2 if a is not None and b is not None and b > 0 and a < 1 and 0 <= a - b <= 0.5 else None
    close = _num(price.get('close_dollars'))
    if not isinstance(t, int) or (close is None and mid is None):
        return None
    o, h, lo = (_num(price.get(k)) for k in ('open_dollars', 'high_dollars', 'low_dollars'))
    # No trade in the period: draw the quote midpoint so the line stays continuous.
    c0 = close if close is not None else mid
    return {'t': t, 'o': o if o is not None else c0, 'h': h if h is not None else c0, 'l': lo if lo is not None else c0, 'c': c0,
            'traded': close is not None, 'bid': b if b else None, 'ask': a if a is not None and a < 1 else None, 'v': _num(c.get('volume_fp')) or 0.0}


def kalshi_candles(ticker: str, interval: int | None = None, days: float | None = None) -> dict:
    ticker = _ticker(ticker)
    if interval is not None and interval not in KALSHI_INTERVALS:
        raise MarketError(400, 'bad_interval', 'interval is 1, 60 or 1440 minutes')
    if days is not None and not 0.02 <= days <= 365:
        raise MarketError(400, 'bad_days', 'days is 0.02 to 365')
    meta = kalshi_market(ticker)

    def load():
        now = int(time.time())
        opened, closes = _epoch(meta.get('open_time')), _epoch(meta.get('close_time'))
        end = min(now, closes + 60) if closes else now
        start = max(opened or 0, end - int((days or 7) * 86400))
        span = end - start
        step = interval or (1 if span <= 86400 else 60 if span <= 30 * 86400 else 1440)
        start = max(start, end - step * 60 * 4000)  # stay under Kalshi's per-request candle cap
        q = urllib.parse.urlencode({'start_ts': start, 'end_ts': end, 'period_interval': step})
        body = fetch_json(f"{KALSHI}/series/{urllib.parse.quote(meta['series'])}/markets/{urllib.parse.quote(ticker)}/candlesticks?{q}")
        rows = sorted((c for c in map(_candle, body.get('candlesticks') or []) if c), key=lambda c: c['t'])
        return {**meta, 'interval': step, 'candles': rows, 'at': _iso(now)}

    return cached(('kalshi-candles', ticker, interval, days), 60, load)


# ------------------------------------------------------------------ routing

def _param(query: dict, name: str, cast=str, default=None):
    values = query.get(name)
    if not values:
        return default
    try:
        return cast(values[0])
    except ValueError as e:
        raise MarketError(400, f'bad_{name}', f'{name} is not valid') from e


def _earnings(symbols: str, days: int = 21) -> dict:
    from lab.calendars import earnings as earnings_calendar  # free Nasdaq calendar (replaces FMP; subscription can be cancelled)
    return earnings_calendar.earnings(symbols, days=days)


def _filings(symbols: str, days: int | None) -> dict:
    from lab.data import filings  # SEC EDGAR: free, official; each symbol's price-moving filings of the last days
    return filings.recent(symbols, days)


def _fuel() -> dict:
    from lab.macro import fuel  # EIA retail and spot gasoline via FRED's keyless CSV, for the forecaster's gas forecasts
    return fuel.read()


def _prints() -> dict:
    from lab.macro import prints  # the latest official macro prints (CPI, PCE, PPI, payrolls, claims...), via FRED
    return prints.read()


def _dollar() -> dict:
    from lab.macro import dollar  # the dollar, oil, gas, copper and the ECB deposit rate, via FRED
    return dollar.read()


def _releases() -> dict:
    from lab.macro import releases  # the past week's releases: actual against Kalshi's central before them, and the surprise
    return {'releases': releases.recent(), 'note': 'Newest first; actual is the figure Kalshi settled on, consensus its '
                                                   'central estimate (consensus_source says which read).'}


def _growth() -> dict:
    from lab.macro import growth  # the weekly economic index, the CFNAI, the recession probability and freight, via FRED
    return growth.read()


def _credit() -> dict:
    from lab.macro import credit  # M2, bank lending and the Fed's loan officer survey, via FRED
    return credit.read()


def _macro() -> dict:
    from lab.macro import board as macro  # every official macro read in one board, unusual readings first
    return macro.read()


def _industry() -> dict:
    from lab.macro import industry  # production, utilization, core capex orders and the regional factory surveys, via FRED
    return industry.read()


def _conditions() -> dict:
    from lab.macro import conditions  # the Chicago Fed NFCI and the St. Louis Fed stress index, via FRED
    return conditions.read()


def _consumer() -> dict:
    from lab.macro import consumer  # housing, real spending, the household cushion and Michigan sentiment, via FRED
    return consumer.read()


def _labor() -> dict:
    from lab.macro import labor  # the Sahm rule, claims against a year ago and JOLTS, via FRED
    return labor.read()


def _expectations() -> dict:
    from lab.macro import expectations  # inflation expectations: breakevens, 5y5y, Cleveland Fed model, Michigan survey
    return expectations.read()


def _liquidity() -> dict:
    from lab.macro import liquidity  # net dollar liquidity (Fed assets, TGA, reverse repo), reserves and funding, via FRED
    return liquidity.read()


def _rates() -> dict:
    from lab.macro import rates  # the Treasury curve, real yields, breakevens and credit spreads, via FRED
    return rates.read()


def _auctions() -> dict:
    from lab.macro import auctions  # Treasury coupon auctions ahead and recent results, for the rates read
    return auctions.read()


def _fed() -> dict:
    from lab.macro import fed  # the Board's speakers and the FOMC clock (blackout), for Fed forecasts and the rates read
    return fed.read()


def _nowcasts() -> dict:
    from lab.macro import nowcasts  # Cleveland Fed inflation nowcasts and GDPNow, for the forecaster's macro forecasts
    return nowcasts.read()


def _chart_inputs(symbol: str) -> dict:
    """What the chart drawer's context reads besides the bars (lab/desk/markets/chart.py), each read on its own so one
    failure marks only its block: the desk's fills (ledger), the current ideas, the release table, the earnings date."""
    out: dict = {}
    try:
        from lab.accounting import ledger
        out['fills'] = ledger.summary(1000).get('recent_fills') or []
    except Exception as e:
        out['fills'], out['fills_error'] = None, type(e).__name__
    try:
        from lab.analyst import documents as analyst
        out['ideas'] = analyst.load('ideas', max_age_hours=36)
    except Exception:
        out['ideas'] = None
    try:
        from lab.calendars import events as calendars
        out['schedule'] = calendars.release_schedule()
    except Exception:
        out['schedule'] = None
    out['earnings'] = None
    if '/' not in symbol:
        try:
            out['earnings'] = _earnings(symbol)
        except Exception as e:
            out['earnings'] = {'status': 'failed', 'error': type(e).__name__}
    return out


def bars_view(symbol: str, tf: str = '1Hour', limit: int = 300, rng: str | None = None, compare: bool = False,
              inputs=_chart_inputs) -> dict:
    """``GET /api/bars`` (docs/product/ui-spec.md, Overhaul 2026-10-30, New payload fields 4): ``bars`` as before; with
    ``range`` the interval and count come from it, and the body adds ``markers``, ``levels``, ``catalysts`` (each with
    its status in ``context``) and, with ``compare=1``, ``benchmark``."""
    if rng is None:
        return bars(symbol, tf, limit)
    from lab.desk.markets import chart
    sym = _symbol(symbol)
    try:
        tf, limit = chart.range_params(rng, '/' in sym)
    except ValueError as e:
        raise MarketError(400, 'bad_range', str(e)) from e
    limit = max(10, min(1000, limit))
    out = dict(bars(sym, tf, limit))
    rows = out.get('bars') or []
    t0, t1 = (rows[0]['t'], rows[-1]['t']) if rows else (None, None)
    got = cached(('chart_inputs', sym), 60, lambda: inputs(sym))
    now = _iso(time.time())
    if got.get('fills') is None:
        out['markers'] = []
        mk = {'status': 'failed', 'error': got.get('fills_error') or 'ledger unreadable'}
    else:
        out['markers'] = chart.markers(got['fills'], sym, t0, t1)
        mk = {'status': 'ok'}
    out['levels'] = chart.levels(got.get('ideas'), sym, rows, out['markers'])
    out['catalysts'], cat = chart.catalysts(got.get('schedule'), got.get('earnings'), sym, t0, t1, '/' in sym)
    out['range'] = rng
    out['context'] = {'markers': {**mk, 'source': 'desk ledger fills (lab/ledger.py)', 'as_of': now},
                      'levels': {k: out['levels'][k] for k in ('status', 'source', 'as_of')}, 'catalysts': cat}
    if compare:
        bsym = chart.benchmark_symbol(sym)
        try:
            b = bars(bsym, tf, limit)
            out['benchmark'] = {'symbol': bsym, 'bars': [{'t': x['t'], 'c': x['c']} for x in b.get('bars') or []],
                                'status': 'ok', 'source': b.get('feed'), 'as_of': b.get('at')}
        except MarketError as e:
            out['benchmark'] = {'symbol': bsym, 'bars': [], 'status': 'failed', 'error': e.code, 'source': None, 'as_of': None}
    return out


def _movers() -> dict:
    from lab.desk import markets  # the cross-asset movers board (lab/desk/markets/movers.py)
    return markets.serve('movers')


def _board(universe: str, limit: int) -> dict:
    from lab.desk.markets import contract  # the CoinMarketCap-style board (docs/product/ui-spec.md, New payload fields 3)
    return contract.board(universe, limit)


ROUTES = {
    '/api/bars': lambda q: bars_view(_param(q, 'symbol', default=''), _param(q, 'tf', default='1Hour'), _param(q, 'limit', int, 300),
                                     _param(q, 'range'), _param(q, 'compare', default='0') == '1'),
    '/api/quotes': lambda q: quotes(_param(q, 'symbols', default='')),
    '/api/equity': lambda q: equity(_param(q, 'period', default='1D')),
    '/api/earnings': lambda q: _earnings(_param(q, 'symbols', default=''), _param(q, 'days', int, 21)),
    '/api/fuel': lambda q: _fuel(),
    '/api/nowcasts': lambda q: _nowcasts(),
    '/api/fed': lambda q: _fed(),
    '/api/auctions': lambda q: _auctions(),
    '/api/prints': lambda q: _prints(),
    '/api/rates': lambda q: _rates(),
    '/api/liquidity': lambda q: _liquidity(),
    '/api/expectations': lambda q: _expectations(),
    '/api/labor': lambda q: _labor(),
    '/api/consumer': lambda q: _consumer(),
    '/api/conditions': lambda q: _conditions(),
    '/api/industry': lambda q: _industry(),
    '/api/macro': lambda q: _macro(),
    '/api/dollar': lambda q: _dollar(),
    '/api/credit': lambda q: _credit(),
    '/api/growth': lambda q: _growth(),
    '/api/releases': lambda q: _releases(),
    '/api/filings': lambda q: _filings(_param(q, 'symbols', default=''), _param(q, 'days', int, 7)),
    # the Markets boards (lab/desk/markets/), each served from its last background build with ``board`` status
    '/api/markets/board': lambda q: _board(_param(q, 'universe', default='crypto'), _param(q, 'limit', int, 50)),
    '/api/markets/movers': lambda q: _movers(),
    '/api/kalshi/candles': lambda q: kalshi_candles(_param(q, 'ticker', default=''), _param(q, 'interval', int), _param(q, 'days', float)),
}


def handle(path: str, query: str) -> tuple[int, dict]:
    """(HTTP status, JSON body) for one market-data request."""
    if len(query) > 2000:
        return 400, {'error': 'bad_request', 'detail': 'query too long'}
    try:
        parsed = urllib.parse.parse_qs(query, strict_parsing=bool(query), max_num_fields=8)
        return 200, ROUTES[path](parsed)
    except MarketError as e:
        return e.status, {'error': e.code, 'detail': e.detail}
    except ValueError:
        return 400, {'error': 'bad_request', 'detail': 'malformed query string'}
