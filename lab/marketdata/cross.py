"""Cross-venue snapshot of one coin: every venue's mid, spread, top-of-book size and funding, and each price's
basis against a spot index, with staleness flags.

    snapshot('BTC')                 one coin (``/api/markets/cross?symbol=BTC``)
    snapshot_many(('BTC', 'ETH'))   several coins, all legs fetched in parallel under one deadline (the desk job)
    compact(snapshots)              the small ``cross_venue`` block of ``/api/desk``

Legs: spot on Coinbase, Kraken, Binance, OKX, Bybit and Alpaca (its crypto data needs no key), and perps on OKX,
Binance, Bybit, Kraken Futures and Hyperliquid (``legs``).

Quote currencies are converted to USD before comparing. USDT legs are multiplied by the USDT/USD mid (Coinbase
``USDT-USD``, falling back to Kraken), which is typically a few basis points below 1. USDC counts as 1 USD. The
**index** is the median USD mid of the fresh spot legs. ``basis_bp`` is each leg's USD mid against it: for a perp
this is its basis, for a spot leg its dislocation. ``funding_8h_bp`` scales every venue's current rate to 8 hours,
because Hyperliquid and Kraken settle hourly and the others every 8 hours.

Time bounds: every request has a 4 s timeout, and the whole snapshot waits at most ``DEADLINE`` seconds. A leg
that has not answered by then, or that fails, shows its last good values, marked ``stale`` with an ``error``. A
leg with no last good values shows an ``error`` alone. A leg is ``stale`` when its quote is older than
``STALE_S``, measured again each time it is served.
"""
from __future__ import annotations

import statistics
import threading
from concurrent.futures import ThreadPoolExecutor, wait

from lab.marketdata import SourceError, Unsupported, iso, now_ms, parse_ms, source, split_symbol

COINS = ('BTC', 'ETH', 'SOL')                    # the desk block
ALLOWED = ('BTC', 'ETH', 'SOL', 'XRP', 'DOGE', 'LTC', 'LINK', 'AVAX', 'ADA')  # /api/markets/cross
SPOT = (('coinbase', '{c}/USD'), ('kraken', '{c}/USD'), ('binance', '{c}/USDT'), ('okx', '{c}/USDT'), ('bybit', '{c}/USDT'),
        ('alpaca', '{c}/USD'))
PERP = (('okx', '{c}/USDT:USDT'), ('binance', '{c}/USDT:USDT'), ('bybit', '{c}/USDT:USDT'), ('kraken', '{c}/USD:USD'),
        ('hyperliquid', '{c}/USDC:USDC'))
FX_LEGS = (('coinbase', 'USDT/USD'), ('kraken', 'USDT/USD'))
STALE_S = 120       # a quote older than this is stale (the desk job refreshes every 60 s)
DEADLINE = 6.0      # seconds a snapshot waits for all its legs
WORKERS = 12

_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()
_last: dict = {}    # (venue, symbol) -> last good raw leg


def reset() -> None:
    """Forget the last good legs (tests)."""
    _last.clear()


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(WORKERS, thread_name_prefix='marketdata')
        return _pool


def legs(coin: str) -> list[tuple[str, str, str]]:
    """(venue, kind, symbol) of every leg of ``coin``'s snapshot."""
    return [(v, 'spot', s.format(c=coin)) for v, s in SPOT] + [(v, 'perp', s.format(c=coin)) for v, s in PERP]


def _fetch_leg(get, venue: str, kind: str, symbol: str) -> dict:
    src = get(venue)
    t = src.ticker(symbol)
    raw = {'ticker': t, 'funding': None, 'funding_error': None}
    if kind == 'perp':
        try:
            raw['funding'] = src.funding(symbol)
        except (Unsupported, SourceError, KeyError, ValueError, TypeError, IndexError) as e:
            raw['funding_error'] = _err(e)
    _last[(venue, symbol)] = raw
    return raw


def _fetch_fx(get) -> float | None:
    for venue, symbol in FX_LEGS:
        try:
            mid = get(venue).ticker(symbol).mid
        except Exception:
            continue
        if mid and 0.9 < mid < 1.1:
            _last[('fx', 'USDT')] = mid
            return mid
    return None


def _err(e: BaseException) -> str:
    return f'{type(e).__name__}: {e}'[:160]


def _r(x, n=2):
    return round(x, n) if isinstance(x, (int, float)) else None


def _p(x):
    """A computed price (mid, USD mid, index) to 12 significant digits: no float noise in the payload."""
    return float(f'{x:.12g}') if isinstance(x, (int, float)) else None


def _row(venue: str, kind: str, symbol: str, raw: dict | None, error: str | None, fx: dict, now: int) -> dict:
    quote_ccy = split_symbol(symbol)[1]
    row = {'venue': venue, 'kind': kind, 'symbol': symbol, 'quote_ccy': quote_ccy, 'bid': None, 'ask': None, 'mid': None,
           'mid_usd': None, 'spread_bp': None, 'bid_size': None, 'ask_size': None, 'last': None, 'mark': None,
           'funding_rate': None, 'funding_interval_h': None, 'funding_8h_bp': None, 'funding_apr': None, 'next_funding': None,
           'basis_bp': None, 'ts': None, 'age_s': None, 'stale': True, 'error': error}
    if raw:
        t, f = raw['ticker'], raw.get('funding')
        mid, rate = t.mid, fx.get(quote_ccy)
        row.update(bid=t.bid, ask=t.ask, mid=_p(mid), mid_usd=_p(mid * rate) if mid and rate else None, spread_bp=_r(t.spread_bp),
                   bid_size=t.bid_size, ask_size=t.ask_size, last=t.last, mark=t.mark if t.mark is not None else (f.mark if f else None),
                   ts=iso(t.time))
        if f:
            row.update(funding_rate=f.rate, funding_interval_h=f.interval_h, funding_8h_bp=_r(f.rate_8h * 1e4, 3),
                       funding_apr=_r(f.apr, 4), next_funding=iso(f.next_ts))
        elif kind == 'perp' and raw.get('funding_error') and not error:
            row['error'] = 'funding ' + raw['funding_error']
    return _age(row, now)


def _age(row: dict, now: int) -> dict:
    ts = parse_ms(row.get('ts'))
    row['age_s'] = round((now - ts) / 1000, 1) if ts else None
    quote_failed = row.get('error') and not str(row['error']).startswith('funding ')
    row['stale'] = bool(quote_failed or row['mid'] is None or row['age_s'] is None or row['age_s'] > STALE_S)
    return row


def _summary(coin: str, rows: list[dict], usdt: float | None, at: int) -> dict:
    spots = [r for r in rows if r['kind'] == 'spot' and not r['stale'] and r['mid_usd']]
    index = _p(statistics.median(r['mid_usd'] for r in spots)) if spots else None
    for r in rows:
        r['basis_bp'] = _r((r['mid_usd'] / index - 1) * 1e4) if index and r['mid_usd'] else None
    fresh_spot = [r['mid_usd'] for r in spots]
    perps = [r for r in rows if r['kind'] == 'perp' and not r['stale'] and r['funding_8h_bp'] is not None]
    hi = max(perps, key=lambda r: r['funding_8h_bp'], default=None)
    lo = min(perps, key=lambda r: r['funding_8h_bp'], default=None)
    return {'symbol': coin, 'at': iso(at), 'age_s': 0.0, 'stale': index is None, 'stale_after_s': STALE_S,
            'index': index, 'index_n': len(spots), 'index_venues': [r['venue'] for r in spots], 'usdt_usd': usdt,
            'spot_range_bp': _r((max(fresh_spot) - min(fresh_spot)) / index * 1e4) if index and len(fresh_spot) > 1 else None,
            'funding_range_8h_bp': _r(hi['funding_8h_bp'] - lo['funding_8h_bp'], 3) if hi and lo and hi is not lo else None,
            'funding_high': hi['venue'] if hi and lo and hi is not lo else None,
            'funding_low': lo['venue'] if hi and lo and hi is not lo else None,
            'rows': rows}


def snapshot_many(coins=COINS, deadline: float = DEADLINE, get=None, now: int | None = None) -> dict:
    """{coin: snapshot}. All legs of all coins (and the USDT/USD rate) are fetched in parallel; the call returns
    within about ``deadline`` seconds whatever the venues do."""
    get = get or source
    pool = _executor()
    plan = [(coin, leg) for coin in coins for leg in legs(coin)]
    fx_future = pool.submit(_fetch_fx, get)
    futures = {pool.submit(_fetch_leg, get, *leg): (coin, leg) for coin, leg in plan}
    wait(list(futures) + [fx_future], timeout=deadline)
    for fut in list(futures) + [fx_future]:
        fut.cancel()  # legs still queued behind slow ones never start; running ones end at their own timeout
    at = now or now_ms()
    # a future cancelled at the deadline is done too, and its exception() raises CancelledError: check it first
    usdt = fx_future.result() if fx_future.done() and not fx_future.cancelled() and not fx_future.exception() else None
    usdt_known = usdt or _last.get(('fx', 'USDT'))
    fx = {'USD': 1.0, 'USDC': 1.0, 'USDT': usdt_known}
    rows: dict[str, list] = {coin: [] for coin in coins}
    for fut, (coin, (venue, kind, symbol)) in futures.items():
        raw, error = None, None
        if not fut.done() or fut.cancelled():
            error, raw = 'timeout', _last.get((venue, symbol))
        elif fut.exception():
            error, raw = _err(fut.exception()), _last.get((venue, symbol))
        else:
            raw = fut.result()
        rows[coin].append(_row(venue, kind, symbol, raw, error, fx, at))
    return {coin: _summary(coin, rows[coin], usdt_known, at) for coin in coins}


def snapshot(coin: str, deadline: float = DEADLINE, get=None, now: int | None = None) -> dict:
    return snapshot_many((coin,), deadline, get, now)[coin]


def refresh(snap: dict, now: int | None = None) -> dict:
    """A copy of ``snap`` with ages and stale flags measured at ``now`` (for serving a stored snapshot)."""
    now = now or now_ms()
    at = parse_ms(snap.get('at'))
    rows = [_age(dict(r), now) for r in snap.get('rows') or []]
    age = round((now - at) / 1000, 1) if at else None
    return {**snap, 'rows': rows, 'age_s': age, 'stale': snap.get('index') is None or age is None or age > STALE_S}


COMPACT_ROW = ('venue', 'kind', 'mid', 'spread_bp', 'funding_8h_bp', 'basis_bp', 'age_s', 'stale', 'error')
COMPACT_COIN = ('index', 'usdt_usd', 'spot_range_bp', 'funding_range_8h_bp', 'funding_high', 'funding_low', 'age_s', 'stale')


def compact(snapshots: dict | None, now: int | None = None) -> dict | None:
    """The ``cross_venue`` block of ``/api/desk``: per coin the index and summary, and one short row per leg."""
    if not snapshots:
        return None
    now = now or now_ms()
    coins = {}
    for coin, snap in snapshots.items():
        s = refresh(snap, now)
        coins[coin] = {**{k: s.get(k) for k in COMPACT_COIN}, 'rows': [{k: r.get(k) for k in COMPACT_ROW} for r in s['rows']]}
    at = min((parse_ms(s.get('at')) or now for s in snapshots.values()), default=now)
    return {'at': iso(at), 'stale_after_s': STALE_S, 'coins': coins}
