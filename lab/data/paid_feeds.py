"""The two paid data feeds the owner approved on 2026-10-14, CoinGlass (never bought, owner 2026-11-13) and Financial Modeling Prep,
and Coinalyze, the free source of the same crypto series (#2473).

Each stays idle until its key is set as a service variable (``COINGLASS_API_KEY``, ``COINALYZE_API_KEY``,
``FMP_API_KEY``; names only here, never values). Without a key every call answers ``{'status': 'no_key'}`` and
nothing is fetched.

* CoinGlass (Hobbyist plan): aggregated open interest and liquidations across the major exchanges, daily, for BTC and
  ETH; read by ``lab.desk.sentiment`` as two more crypto readings. API v4, ``CG-API-KEY`` header.
* Coinalyze (free): the same two series, summed over the coin's perpetual markets on the ``EXCHANGES`` venues
  (Coinalyze serves per-market series, no all-exchange aggregate). The key goes in an ``api_key`` header, never the
  URL. 40 calls a minute per key, each symbol in a request counting as one; daily history is never deleted.
* ``CRYPTO_POSITIONING_SOURCE`` (``coinglass``, the default, or ``coinalyze``) picks which of the two ``positioning()``
  serves to ``lab.desk.sentiment``.
* FMP (Starter plan): the earnings calendar, so the desk analyst never guesses an earnings date (served at
  ``/api/earnings?symbols=AMAT,NVDA``).

The paths and field names follow the vendors' public documentation; the parsers accept the documented field names
and their common variants, and ``python -m lab.data.paid_feeds --check`` (run once after the keys are set) prints what each
feed actually returned, so a schema surprise shows on the first day, not in a read. A failure is reported, never
raised into a caller.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

COINGLASS = 'https://open-api-v4.coinglass.com'
COINALYZE = 'https://api.coinalyze.net/v1'
FMP = 'https://financialmodelingprep.com/stable'
EXCHANGES = 'Binance,OKX,Bybit,Bitget,Gate,Hyperliquid'  # the liquidation aggregate's exchange list
TIMEOUT = 10
TTL = {'coinglass': 3 * 3600, 'coinalyze': 3 * 3600, 'coinalyze_markets': 24 * 3600, 'earnings': 6 * 3600}
HISTORY_DAYS = 1000  # days of daily history asked of Coinalyze (CoinGlass: limit 1000)
# Coinalyze bills each symbol in a request as one of its 40 calls a minute: two history requests of at most this many
# markets plus the two market-list calls (cached a day) stay under it
COINALYZE_MAX_MARKETS = 18
POSITIONING = ('coinglass', 'coinalyze')  # the sources CRYPTO_POSITIONING_SOURCE may name
EARNINGS_DAYS = 45  # days ahead the earnings calendar covers
MAX_SYMBOLS = 20
_CACHE: dict = {}
_LOCK = threading.Lock()


def key(name: str) -> str | None:
    value = os.environ.get(name, '').strip()
    return value or None


def _get(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'research-desk', **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.load(r)


def _cached(k, ttl: float, fn):
    with _LOCK:
        hit = _CACHE.get(k)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _LOCK:
        _CACHE[k] = (time.time(), value)
    return value


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def _day(t) -> str | None:
    """A row's time (epoch seconds or milliseconds, or an ISO date) as a UTC date."""
    v = _num(t)
    if v is not None:
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc).date().isoformat()
    return str(t)[:10] if t else None


# ------------------------------------------------------------------ CoinGlass

def parse_open_interest(body) -> list[tuple[str, float]]:
    """[(UTC date, open interest in USD at the close)] from an aggregated OI history (``data``: rows of
    {time, open, high, low, close})."""
    rows = (body or {}).get('data') if isinstance(body, dict) else None
    out = []
    for r in rows or []:
        d, v = _day(r.get('time') or r.get('t')), _num(r.get('close', r.get('c')))
        if d and v is not None:
            out.append((d, v))
    return sorted(dict(out).items())


def parse_liquidations(body) -> list[tuple[str, float, float]]:
    """[(UTC date, long liquidations USD, short liquidations USD)] from an aggregated liquidation history."""
    rows = (body or {}).get('data') if isinstance(body, dict) else None
    out = {}
    for r in rows or []:
        d = _day(r.get('time') or r.get('t'))
        lo = _num(r.get('aggregated_long_liquidation_usd', r.get('long_liquidation_usd', r.get('longLiquidationUsd'))))
        sh = _num(r.get('aggregated_short_liquidation_usd', r.get('short_liquidation_usd', r.get('shortLiquidationUsd'))))
        if d and lo is not None and sh is not None:
            out[d] = (lo, sh)
    return [(d, lo, sh) for d, (lo, sh) in sorted(out.items())]


def _coinglass(path: str, params: dict):
    k = key('COINGLASS_API_KEY')
    body = _get(f'{COINGLASS}{path}?{urllib.parse.urlencode(params)}', {'CG-API-KEY': k})
    if isinstance(body, dict) and str(body.get('code', '0')) not in ('0', '200'):
        raise RuntimeError(f"coinglass {path}: {body.get('code')} {str(body.get('msg'))[:80]}")
    return body


def coinglass(coin: str) -> dict:
    """{'status', 'open_interest': [(date, usd)], 'liquidations': [(date, long_usd, short_usd)], 'error'} for ``coin``."""
    if not key('COINGLASS_API_KEY'):
        return {'status': 'no_key'}

    def load():
        out = {'status': 'ok', 'open_interest': [], 'liquidations': [], 'error': None}
        try:
            out['open_interest'] = parse_open_interest(_coinglass('/api/futures/open-interest/aggregated-history',
                                                                  {'symbol': coin, 'interval': '1d', 'limit': 1000}))
            out['liquidations'] = parse_liquidations(_coinglass('/api/futures/liquidation/aggregated-history',
                                                                {'symbol': coin, 'interval': '1d', 'limit': 1000,
                                                                 'exchange_list': EXCHANGES}))
        except Exception as e:
            out.update(status='error', error=f'{type(e).__name__}: {str(e)[:160]}')
        return out
    return _cached(('coinglass', coin), TTL['coinglass'], load)


# ------------------------------------------------------------------ Coinalyze (free)

def _norm(name) -> str:
    return ''.join(ch for ch in str(name or '').lower() if ch.isalnum())


def select_markets(exchanges, markets, coin: str) -> tuple[list[str], int]:
    """(symbols, dropped): ``coin``'s perpetual markets on the ``EXCHANGES`` venues from Coinalyze's ``/exchanges`` and
    ``/future-markets`` lists, in ``EXCHANGES`` order, at most ``COINALYZE_MAX_MARKETS`` (``dropped`` counts the rest).
    Exchanges are matched by name ("Gate.io" is Gate), never by a hard-coded exchange code."""
    wanted = [_norm(x) for x in EXCHANGES.split(',')]
    order = {}
    for e in exchanges if isinstance(exchanges, list) else []:
        if not isinstance(e, dict) or e.get('code') is None:
            continue
        hit = next((i for i, w in enumerate(wanted) if _norm(e.get('name')).startswith(w)), None)
        if hit is not None:
            order[str(e['code'])] = hit
    picked = sorted((order[str(m.get('exchange'))], str(m['symbol']))
                    for m in (markets if isinstance(markets, list) else [])
                    if isinstance(m, dict) and m.get('symbol') and m.get('is_perpetual') is True
                    and str(m.get('base_asset', '')).upper() == coin.upper() and str(m.get('exchange')) in order)
    symbols = [s for _, s in picked]
    return symbols[:COINALYZE_MAX_MARKETS], max(0, len(symbols) - COINALYZE_MAX_MARKETS)


def _series(body) -> dict[str, dict[str, dict]]:
    """{symbol: {UTC date: row}} from a Coinalyze history response (a list of {symbol, history: [{t, ...}]})."""
    out: dict[str, dict[str, dict]] = {}
    for item in body if isinstance(body, list) else []:
        if not isinstance(item, dict) or not item.get('symbol'):
            continue
        rows = out.setdefault(str(item['symbol']), {})
        for r in item.get('history') or []:
            d = _day(r.get('t')) if isinstance(r, dict) else None
            if d:
                rows[d] = r
    return out


def parse_coinalyze_open_interest(body) -> tuple[list[tuple[str, float]], int]:
    """([(UTC date, open interest in USD at the close, summed over the markets)], gap days) from
    ``/open-interest-history`` (``convert_to_usd=true``). A market counts from its first day; a day on which a market
    that had started has no close is dropped and counted as a gap, so a missing venue never reads as leverage leaving."""
    per = {s: {d: v for d, r in rows.items() if (v := _num(r.get('c'))) is not None} for s, rows in _series(body).items()}
    first = {s: min(rows) for s, rows in per.items() if rows}
    out, gaps = [], 0
    for d in sorted({d for rows in per.values() for d in rows}):
        live = [s for s, f in first.items() if f <= d]
        if all(d in per[s] for s in live):
            out.append((d, sum(per[s][d] for s in live)))
        else:
            gaps += 1
    return out, gaps


def parse_coinalyze_liquidations(body) -> list[tuple[str, float, float]]:
    """[(UTC date, long liquidations USD, short liquidations USD)] summed over the markets from ``/liquidation-history``
    (``convert_to_usd=true``; ``l`` longs, ``s`` shorts). Liquidations are a flow: a market with no row that day adds 0."""
    out: dict[str, list[float]] = {}
    for rows in _series(body).values():
        for d, r in rows.items():
            lo, sh = _num(r.get('l')), _num(r.get('s'))
            if lo is not None and sh is not None:
                acc = out.setdefault(d, [0.0, 0.0])
                acc[0] += lo
                acc[1] += sh
    return [(d, lo, sh) for d, (lo, sh) in sorted(out.items())]


def _coinalyze(path: str, params: dict | None = None):
    """GET a Coinalyze endpoint with the key in the ``api_key`` header. An HTTP error names its status and, on a 429,
    the ``Retry-After`` seconds; the key is never in the URL or the error."""
    q = f'?{urllib.parse.urlencode(params)}' if params else ''
    try:
        return _get(f'{COINALYZE}{path}{q}', {'api_key': key('COINALYZE_API_KEY')})
    except urllib.error.HTTPError as e:
        wait = e.headers.get('Retry-After') if e.headers else None
        raise RuntimeError(f'coinalyze {path}: HTTP {e.code}' + (f', retry after {wait}s' if wait else '')) from None


def coinalyze(coin: str, now: float | None = None) -> dict:
    """{'status', 'open_interest': [(date, usd)], 'liquidations': [(date, long_usd, short_usd)], 'error', 'markets',
    'dropped', 'gap_days'} for ``coin``: the shape ``coinglass()`` returns plus what the sum covers."""
    if not key('COINALYZE_API_KEY'):
        return {'status': 'no_key'}

    def load():
        out = {'status': 'ok', 'open_interest': [], 'liquidations': [], 'error': None, 'markets': [], 'dropped': 0,
               'gap_days': 0}
        try:
            symbols, out['dropped'] = select_markets(
                _cached(('coinalyze_markets', 'exchanges'), TTL['coinalyze_markets'], lambda: _coinalyze('/exchanges')),
                _cached(('coinalyze_markets', 'future'), TTL['coinalyze_markets'], lambda: _coinalyze('/future-markets')),
                coin)
            if not symbols:
                raise RuntimeError(f'coinalyze: no {coin} perpetual market on {EXCHANGES}')
            out['markets'] = symbols
            t = int(now or time.time())
            params = {'symbols': ','.join(symbols), 'interval': 'daily', 'from': t - HISTORY_DAYS * 86400, 'to': t,
                      'convert_to_usd': 'true'}
            out['open_interest'], out['gap_days'] = parse_coinalyze_open_interest(
                _coinalyze('/open-interest-history', params))
            out['liquidations'] = parse_coinalyze_liquidations(_coinalyze('/liquidation-history', params))
        except Exception as e:
            out.update(status='error', error=f'{type(e).__name__}: {str(e)[:160]}')
        return out
    return _cached(('coinalyze', coin), TTL['coinalyze'], load)


def positioning_source() -> str:
    """The crypto positioning source ``lab.desk.sentiment`` reads: ``CRYPTO_POSITIONING_SOURCE`` (default ``coinglass``)."""
    return os.environ.get('CRYPTO_POSITIONING_SOURCE', '').strip().lower() or 'coinglass'


def positioning(coin: str) -> dict:
    """``coin``'s open interest and liquidations from the chosen source, with ``source`` naming it. An unknown source
    name is an error, never a silent switch to the other feed."""
    src = positioning_source()
    if src not in POSITIONING:
        return {'status': 'error', 'source': src, 'open_interest': [], 'liquidations': [],
                'error': f"CRYPTO_POSITIONING_SOURCE={src!r} is not one of {', '.join(POSITIONING)}"}
    return {**(coinglass(coin) if src == 'coinglass' else coinalyze(coin)), 'source': src}


# ------------------------------------------------------------------ FMP earnings

def parse_earnings(body, symbols: set[str]) -> dict[str, dict]:
    """{symbol: the next report} from an FMP earnings-calendar list: the first row per symbol on or after today, with
    its date, timing (bmo/amc where served), whether the date is confirmed (where served) and the EPS estimate."""
    out: dict[str, dict] = {}
    today = date.today().isoformat()
    rows = body if isinstance(body, list) else (body or {}).get('data') or []
    for r in sorted((r for r in rows if isinstance(r, dict)), key=lambda r: str(r.get('date'))):
        sym = str(r.get('symbol') or '').upper()
        d = str(r.get('date') or '')[:10]
        if sym not in symbols or sym in out or d < today:
            continue
        timing = r.get('time') or r.get('reportTime') or r.get('timing')
        confirmed = r.get('confirmed', r.get('isConfirmed'))
        out[sym] = {'date': d, 'timing': timing, 'confirmed': confirmed if isinstance(confirmed, bool) else None,
                    'eps_estimate': _num(r.get('epsEstimated', r.get('epsEstimate'))),
                    'revenue_estimate': _num(r.get('revenueEstimated', r.get('revenueEstimate'))),
                    'updated': r.get('lastUpdated') or r.get('updatedFromDate')}
    return out


def earnings(symbols: str) -> dict:
    """GET /api/earnings: the next earnings report of each of ``symbols`` (comma separated, at most ``MAX_SYMBOLS``)
    within ``EARNINGS_DAYS``; a symbol with none in that window is listed under ``none_within_days``."""
    wanted = sorted({s.strip().upper() for s in (symbols or '').split(',') if s.strip()})[:MAX_SYMBOLS]
    base = {'source': 'Financial Modeling Prep earnings calendar', 'tier': 2, 'days': EARNINGS_DAYS,
            'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    if not key('FMP_API_KEY'):
        return {**base, 'status': 'no_key', 'note': 'FMP_API_KEY is not set: no confirmed earnings dates yet; say a date '
                                                     'is unconfirmed rather than estimating it', 'reports': {}}

    def load():
        start = date.today()
        q = urllib.parse.urlencode({'from': start.isoformat(), 'to': (start + timedelta(days=EARNINGS_DAYS)).isoformat(),
                                    'apikey': key('FMP_API_KEY')})
        return _get(f'{FMP}/earnings-calendar?{q}')
    try:
        body = _cached(('earnings', date.today().isoformat()), TTL['earnings'], load)
    except Exception as e:
        # the URL carries the key: report the error's type and status only, never its text
        code = getattr(e, 'code', None)
        return {**base, 'status': 'error', 'error': f'{type(e).__name__}' + (f' {code}' if code else ''), 'reports': {}}
    if isinstance(body, dict) and ('Error Message' in body or 'message' in body):
        err = body.get('Error Message') or body.get('message')
        return {**base, 'status': 'restricted', 'note': f'FMP plan limit: {str(err)[:120]}', 'reports': {}}
    reports = parse_earnings(body, set(wanted))
    return {**base, 'status': 'ok', 'reports': reports, 'none_within_days': [s for s in wanted if s not in reports]}


# ------------------------------------------------------------------ the first-day check

def check() -> int:
    """Print what each keyed feed returns (counts, newest rows, errors); exit 1 when a set key fails."""
    bad = 0
    if key('COINGLASS_API_KEY'):
        for coin in ('BTC', 'ETH'):
            r = coinglass(coin)
            print(f"coinglass {coin}: {r['status']} {r.get('error') or ''}; open interest {len(r.get('open_interest') or [])} "
                  f"days, newest {(r.get('open_interest') or [None])[-1]}; liquidations {len(r.get('liquidations') or [])} "
                  f"days, newest {(r.get('liquidations') or [None])[-1]}")
            bad |= r['status'] != 'ok' or not r.get('open_interest')
    else:
        print('coinglass: COINGLASS_API_KEY not set')
    if key('COINALYZE_API_KEY'):
        for coin in ('BTC', 'ETH'):
            r = coinalyze(coin)
            print(f"coinalyze {coin}: {r['status']} {r.get('error') or ''}; markets {r.get('markets')} (dropped "
                  f"{r.get('dropped')}); open interest {len(r.get('open_interest') or [])} days, newest "
                  f"{(r.get('open_interest') or [None])[-1]}, gap days {r.get('gap_days')}; liquidations "
                  f"{len(r.get('liquidations') or [])} days, newest {(r.get('liquidations') or [None])[-1]}")
            bad |= r['status'] != 'ok' or not r.get('open_interest')
    else:
        print('coinalyze: COINALYZE_API_KEY not set')
    print(f'sentiment reads: {positioning_source()}')
    if key('FMP_API_KEY'):
        r = earnings('AAPL,MSFT,NVDA,AMAT,JPM')
        print(f"fmp earnings: {r['status']} {r.get('error') or ''}; {json.dumps(r.get('reports'))[:600]}")
        bad |= r['status'] != 'ok'
    else:
        print('fmp: FMP_API_KEY not set')
    return int(bool(bad))


if __name__ == '__main__':
    sys.exit(check() if '--check' in sys.argv else 0)
