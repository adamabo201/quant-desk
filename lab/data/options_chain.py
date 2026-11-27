"""Daily option chain recorder: SPY, QQQ and IWM chains into the desk database, once per NYSE session near the close.

Why: no free history of option quotes exists (#2454), so the desk records its own from now on; the vol metrics
(lab/quant/surface.py) and the shadow book read this recording. Plan: .claude/plans/2026-11-13-quant-vol-desk.md step 3.

Source (tier 1, the exchange feed relayed by the broker): Alpaca market data, read-only.
- Option snapshots ``GET https://data.alpaca.markets/v1beta1/options/snapshots/{underlying}`` with ``feed=indicative``
  (the free feed; ``opra`` is a paid plan, the owner's decision): latest quote, trade, daily bar, Alpaca's IV and Greeks.
- Open interest ``GET https://paper-api.alpaca.markets/v2/options/contracts`` (paper endpoint, read only).
- Spot ``GET https://data.alpaca.markets/v2/stocks/snapshots`` with ``feed=iex``.
Keys: ``lab.trading.safety.market_data_headers()`` (ALPACA_DATA_KEY/ALPACA_DATA_SECRET, else the strategy pair), read
here and sent only to the GET endpoints above; none set means the recorder is off, never a crash. Rate: about 30 requests a session, far under the free plan's 200 a minute.

What is kept per underlying: expiries 7 to 45 days out (every listed one that is a Friday) plus third-Friday monthlies
out to 120 days, strikes within ±15% of spot. About 8,000 rows a session across the three underlyings.
A failed request raises; an underlying that returns no contract is an error, never an empty success.
"""
from __future__ import annotations

import json
import re
import sqlite3
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

UNDERLYINGS = ('SPY', 'QQQ', 'IWM')
FEED = 'indicative'
WEEKLY_DAYS = (7, 45)
MONTHLY_MAX_DAYS = 120
STRIKE_BAND = 0.15
SNAPSHOT_MINUTES_BEFORE_CLOSE = 5
NY = ZoneInfo('America/New_York')
DATA = 'https://data.alpaca.markets'
TRADING = 'https://paper-api.alpaca.markets'
OCC = re.compile(r'^([A-Z]{1,6})(\d{6})([CP])(\d{8})$')

Getter = Callable[[str, dict], dict]


class ChainError(RuntimeError):
    """A chain could not be recorded (a failed request or an empty chain)."""


def http_get(url: str, headers: dict) -> dict:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def parse_occ(symbol: str) -> tuple[str, str, str, float]:
    """(root, expiry ISO date, 'call'|'put', strike) of an OCC option symbol."""
    m = OCC.match(symbol)
    if not m:
        raise ValueError(f'not an OCC option symbol: {symbol!r}')
    root, ymd, cp, strike = m.groups()
    expiry = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:])).isoformat()
    return root, expiry, 'call' if cp == 'C' else 'put', int(strike) / 1000


def third_friday(d: date) -> bool:
    return d.weekday() == 4 and 15 <= d.day <= 21


def kept_expiry(expiry: date, day: date) -> bool:
    """A Friday expiry WEEKLY_DAYS out, or a third-Friday monthly out to MONTHLY_MAX_DAYS."""
    days = (expiry - day).days
    if expiry.weekday() != 4:
        return False
    return WEEKLY_DAYS[0] <= days <= WEEKLY_DAYS[1] or (WEEKLY_DAYS[0] <= days <= MONTHLY_MAX_DAYS and third_friday(expiry))


def _paged(get: Getter, url: str, params: dict, headers: dict, key: str) -> list:
    out, token = [], None
    while True:
        q = {**params, **({'page_token': token} if token else {})}
        body = get(url + '?' + urllib.parse.urlencode(q), headers)
        page = body.get(key) or ({} if key == 'snapshots' else [])
        out.extend(page.items() if isinstance(page, dict) else page)
        token = body.get('next_page_token')
        if not token:
            return out


def spots(get: Getter, headers: dict, underlyings=UNDERLYINGS) -> dict[str, tuple[float, str]]:
    """{underlying: (last trade price, its time)} from IEX snapshots."""
    body = get(f'{DATA}/v2/stocks/snapshots?' + urllib.parse.urlencode({'symbols': ','.join(underlyings),
                                                                        'feed': 'iex'}), headers)
    out = {}
    for u in underlyings:
        trade = (body.get(u) or {}).get('latestTrade') or {}
        if not trade.get('p'):
            raise ChainError(f'{u}: no spot price in the stock snapshot')
        out[u] = (float(trade['p']), trade['t'])
    return out


def rows_for(underlying: str, day: date, spot: tuple[float, str], snapshots: list, contracts: list,
             recorded_at: str) -> list[dict]:
    """One row per kept contract from snapshot items ``(symbol, snapshot)`` and contract records (for OI)."""
    oi = {c['symbol']: c for c in contracts}
    s, s_at = spot
    lo, hi = s * (1 - STRIKE_BAND), s * (1 + STRIKE_BAND)
    out = []
    for symbol, snap in snapshots:
        root, expiry, kind, strike = parse_occ(symbol)
        if root != underlying or not lo <= strike <= hi or not kept_expiry(date.fromisoformat(expiry), day):
            continue
        q, t, bar, g = (snap.get('latestQuote') or {}), (snap.get('latestTrade') or {}), (snap.get('dailyBar') or {}), (snap.get('greeks') or {})
        c = oi.get(symbol) or {}
        bar_today = bar.get('t', '')[:10] == day.isoformat()
        out.append({
            'day': day.isoformat(), 'recorded_at': recorded_at, 'underlying': underlying, 'symbol': symbol,
            'expiry': expiry, 'kind': kind, 'strike': strike,
            'bid': q.get('bp') if q.get('bp') else None, 'ask': q.get('ap') if q.get('ap') else None,
            'bid_size': q.get('bs'), 'ask_size': q.get('as'), 'quote_at': q.get('t'),
            'last': t.get('p'), 'last_at': t.get('t'), 'volume': int(bar['v']) if bar_today and 'v' in bar else 0,
            'open_interest': int(c['open_interest']) if c.get('open_interest') not in (None, '') else None,
            'oi_date': c.get('open_interest_date'),
            'vendor_iv': snap.get('impliedVolatility'), 'vendor_delta': g.get('delta'), 'vendor_gamma': g.get('gamma'),
            'vendor_vega': g.get('vega'), 'vendor_theta': g.get('theta'),
            'spot': s, 'spot_at': s_at, 'feed': FEED})
    return out


def fetch(underlying: str, day: date, spot: tuple[float, str], headers: dict, get: Getter = http_get,
          recorded_at: str | None = None) -> list[dict]:
    """The kept contracts of one underlying's chain, with open interest. Raises ChainError on an empty chain."""
    s = spot[0]
    bounds = {'strike_price_gte': round(s * (1 - STRIKE_BAND), 2), 'strike_price_lte': round(s * (1 + STRIKE_BAND), 2),
              'expiration_date_gte': (day + timedelta(days=WEEKLY_DAYS[0])).isoformat(),
              'expiration_date_lte': (day + timedelta(days=MONTHLY_MAX_DAYS)).isoformat()}
    snaps = _paged(get, f'{DATA}/v1beta1/options/snapshots/{underlying}', {**bounds, 'feed': FEED, 'limit': 1000},
                   headers, 'snapshots')
    contracts = _paged(get, f'{TRADING}/v2/options/contracts', {**bounds, 'underlying_symbols': underlying,
                                                                 'limit': 10000}, headers, 'option_contracts')
    rows = rows_for(underlying, day, spot, snaps, contracts,
                    recorded_at or datetime.now(timezone.utc).isoformat(timespec='seconds'))
    if not rows:
        raise ChainError(f'{underlying}: no contract recorded for {day} ({len(snaps)} snapshots returned)')
    return rows


COLUMNS = ('day', 'recorded_at', 'underlying', 'symbol', 'expiry', 'kind', 'strike', 'bid', 'ask', 'bid_size',
           'ask_size', 'quote_at', 'last', 'last_at', 'volume', 'open_interest', 'oi_date', 'vendor_iv', 'vendor_delta',
           'vendor_gamma', 'vendor_vega', 'vendor_theta', 'spot', 'spot_at', 'feed')


def store(con: sqlite3.Connection, rows: list[dict]) -> int:
    """Insert rows; a contract already recorded for its day is kept as first recorded. Returns rows added."""
    sql = (f'INSERT OR IGNORE INTO option_quotes ({", ".join(COLUMNS)}) '
           f'VALUES ({", ".join("?" * len(COLUMNS))})')
    with con:
        before = con.total_changes
        con.executemany(sql, [tuple(r[c] for c in COLUMNS) for r in rows])
        return con.total_changes - before


def session_day(now: datetime) -> date | None:
    """The New York date when ``now`` is on an NYSE session day, else None."""
    from lab.calendars import nyse
    d = now.astimezone(NY).date()
    if d.weekday() >= 5 or d.isoformat() in nyse.HOLIDAYS or not nyse.covers(d):
        return None
    return d


def due(now: datetime, con: sqlite3.Connection, underlyings=UNDERLYINGS) -> tuple[date, list[str]] | None:
    """(session day, underlyings with no rows for it yet) when ``now`` is at or after SNAPSHOT_MINUTES_BEFORE_CLOSE
    before the close of a session and some underlying is still missing, else None. A failed underlying is retried on
    the next pass the same day."""
    from lab.calendars import nyse
    d = session_day(now)
    if d is None:
        return None
    h, m = nyse.close_time(d)
    at = datetime(d.year, d.month, d.day, h, m, tzinfo=NY) - timedelta(minutes=SNAPSHOT_MINUTES_BEFORE_CLOSE)
    if now < at:
        return None
    seen = {u for (u,) in con.execute('SELECT DISTINCT underlying FROM option_quotes WHERE day = ?', (d.isoformat(),))}
    missing = [u for u in underlyings if u not in seen]
    return (d, missing) if missing else None


def record(con: sqlite3.Connection, now: datetime, headers: dict | None = None, get: Getter = http_get,
           underlyings=UNDERLYINGS) -> dict:
    """Record every underlying's chain when due. Returns what happened; raises ChainError when an underlying failed
    (the others are still stored)."""
    if headers is None:
        from lab.trading import safety
        headers = safety.market_data_headers()
    if not headers:
        return {'off': 'no Alpaca market-data keys'}
    todo = due(now, con, underlyings)
    if todo is None:
        return {'idle': 'not due'}
    d, missing = todo
    recorded_at = now.astimezone(timezone.utc).isoformat(timespec='seconds')
    sp = spots(get, headers, missing)
    added, errors = {}, []
    for u in missing:
        try:
            added[u] = store(con, fetch(u, d, sp[u], headers, get, recorded_at))
        except Exception as e:  # noqa: BLE001 - one underlying failing must not lose the others
            errors.append(f'{u}: {type(e).__name__}: {e}'[:200])
    if errors:
        raise ChainError(f'{d}: recorded {added}; failed {errors}')
    return {'day': d.isoformat(), 'rows': added}
