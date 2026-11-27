"""Large US IPOs before and on their first trade, from Nasdaq's public IPO calendar (tier 2: EDGAR Online data that the
exchange publishes; no key), for the catalyst calendar (``lab.desk.intel.calendar``) and the first-day listings
(``lab.desk.intel.new_listings``, which take the offer price from here).

``read`` fetches ``api.nasdaq.com/api/ipo/calendar?date=YYYY-MM`` for the current New York month, and from the 20th also
the next one (at most ``MONTHS_MAX`` x 24h / ``TTL`` requests a day, $0), and keeps the deals worth at least
``MIN_DEAL_USD``: ``upcoming`` rows (``status: 'expected'``, dated by Nasdaq's "Expected IPO Date", the expected first
trade) and ``priced`` rows (``status: 'priced'``). A month that fails keeps its last good read for ``MAX_STALE``
(``status: 'stale'``), then the read is ``unavailable`` with the error: a failed read is never an empty calendar. A 200
whose ``data`` is null, a body over ``MAX_BYTES``, or one without the ``upcoming.upcomingTable.rows`` and ``priced.rows``
tables (null or a list each) is a failed read; a ticker that is not ``SYMBOL`` is dropped and the company name is capped,
so neither reaches a URL or a prompt unchecked (#3069). Read only in the served process (``lab.desk.sentiment.loads``) and unless
``IPO_CALENDAR=0``; otherwise ``status: 'off'``. Display and prompt input only: nothing here sizes, books or blocks a trade.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

URL = 'https://api.nasdaq.com/api/ipo/calendar?date={}'
SOURCE = 'Nasdaq IPO calendar (EDGAR Online)'
SOURCE_URL = 'https://www.nasdaq.com/market-activity/ipos'
TIER = 2
MIN_DEAL_USD = 1e9  # a deal this size moves index flows and the day's tape; smaller ones are not a desk catalyst
MAJOR_DEAL_USD = 10e9  # importance 3 on the calendar from here, else 2
TTL, FAIL_TTL, MAX_STALE = 6 * 3600, 3 * 3600, 24 * 3600
MONTHS_MAX = 2  # requests a day: at most MONTHS_MAX x 24 h / TTL = 8 while reads succeed, x 24 h / FAIL_TTL = 16 while they fail
MAX_BYTES = 1_000_000  # a month's response is about 6 kB
SYMBOL = re.compile(r'^[A-Z][A-Z0-9.]{0,9}$')
NEXT_MONTH_FROM_DAY = 20
STATUSES = ('ok', 'stale', 'unavailable', 'off')
ET = ZoneInfo('America/New_York')
_CACHE: dict[str, dict] = {}  # month -> {'at': epoch of the last good read, 'rows': [...], 'failed_at', 'error'}
_LOCK = threading.Lock()


def enabled() -> bool:
    from lab.desk.sentiment import loads
    return os.environ.get('IPO_CALENDAR', '1') != '0' and loads()


def _fetch(month: str) -> dict:
    req = urllib.request.Request(URL.format(month), headers={'User-Agent': 'Mozilla/5.0 research-desk', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError(f'Nasdaq IPO calendar response over {MAX_BYTES} bytes')
    return json.loads(body)


def _number(text) -> float | None:
    clean = re.sub(r'[^0-9.]', '', str(text or ''))
    try:
        return float(clean) if clean else None
    except ValueError:
        return None


def _day(text) -> str | None:
    try:
        return datetime.strptime(str(text), '%m/%d/%Y').date().isoformat()
    except ValueError:
        return None


def deals(body) -> list[dict]:
    """Every expected and priced deal of one month's response, any size; ``ValueError`` when ``data`` is not an object
    (the month is unknown, not empty)."""
    data = body.get('data') if isinstance(body, dict) else None
    if not isinstance(data, dict):
        status = body.get('status') if isinstance(body, dict) else None
        raise ValueError(f'Nasdaq IPO calendar returned no data object (status {status!r})'[:200])
    upcoming, priced = _table(data, 'upcoming', 'upcomingTable'), _table(data, 'priced')
    out = []
    for status, day_key, rows in (('expected', 'expectedPriceDate', upcoming), ('priced', 'pricedDate', priced)):
        for r in rows:
            symbol = str(r.get('proposedTickerSymbol') or '').strip().upper() if isinstance(r, dict) else ''
            day = _day(r.get(day_key)) if symbol else None
            if not SYMBOL.match(symbol) or not day:
                continue
            out.append({'symbol': symbol, 'company': str(r.get('companyName') or symbol)[:80],
                        'exchange': r.get('proposedExchange'), 'offer_price': _number(r.get('proposedSharePrice')),
                        'shares': _number(r.get('sharesOffered')), 'deal_usd': _number(r.get('dollarValueOfSharesOffered')),
                        'listing_date': day, 'status': status, 'deal_id': r.get('dealID')})
    return out


def _table(data: dict, *path: str) -> list:
    """The ``rows`` of ``data[path...]``: a list, or [] when Nasdaq serves null for a month with none; ``ValueError`` when
    the table is missing or renamed, or ``rows`` is neither (the shape changed: the month is unknown, not empty)."""
    node = data
    for key in path:
        if not isinstance(node, dict) or key not in node:
            raise ValueError(f"Nasdaq IPO calendar has no {'.'.join(path)} table")
        node = node[key]
    rows = node.get('rows', 'missing') if isinstance(node, dict) else 'missing'
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ValueError(f"Nasdaq IPO calendar {'.'.join(path)}.rows is not a list")
    return rows


def _months(today: date) -> list[str]:
    out = [today.strftime('%Y-%m')]
    if today.day >= NEXT_MONTH_FROM_DAY:
        out.append((today.replace(day=1) + timedelta(days=32)).strftime('%Y-%m'))
    return out[:MONTHS_MAX]


def read(now: datetime | None = None, fetch=None, on: bool | None = None) -> dict:
    """``{status, rows, retrieved, error, source, source_url, tier, min_deal_usd}``: the deals of at least
    ``MIN_DEAL_USD`` listing from ``now``'s New York date on, soonest first, each with its ``source``, ``source_url`` and
    ``retrieved`` (UTC, when that month was read). ``status``: 'ok', 'stale' (a month is served from a read older than
    ``TTL`` because the latest failed; ``error`` names it), 'unavailable' (a month has no read within ``MAX_STALE``;
    its deals are unknown, never absent) or 'off' (not the served process, or ``IPO_CALENDAR=0``)."""
    now = now or datetime.now(timezone.utc)
    head = {'source': SOURCE, 'source_url': SOURCE_URL, 'tier': TIER, 'min_deal_usd': MIN_DEAL_USD}
    if not (enabled() if on is None else on):
        return {**head, 'status': 'off', 'rows': [], 'retrieved': None, 'error': None}
    fetch = fetch or _fetch
    t, today = now.timestamp(), now.astimezone(ET).date()
    rows, status, errors, retrieved = [], 'ok', [], []
    for month in _months(today):
        with _LOCK:
            hit = _CACHE.setdefault(month, {})
            due = t - hit.get('at', float('-inf')) >= TTL and t - hit.get('failed_at', float('-inf')) >= FAIL_TTL
            if due:
                try:
                    hit.update(rows=deals(fetch(month)), at=t, error=None)
                    hit.pop('failed_at', None)
                except Exception as e:  # noqa: BLE001 - kept on the month and served as its status
                    hit.update(failed_at=t, error=f'{type(e).__name__}: {e}'[:160])
            entry = dict(hit)
        if 'at' not in entry or t - entry['at'] > MAX_STALE:
            status = 'unavailable'
            errors.append(f"{month}: {entry.get('error') or 'never read'}")
            continue
        if entry.get('error'):
            status = 'unavailable' if status == 'unavailable' else 'stale'
            errors.append(f"{month}: {entry['error']}")
        stamp = datetime.fromtimestamp(entry['at'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        retrieved.append(stamp)
        rows += [{**d, 'source': SOURCE, 'source_url': SOURCE_URL, 'retrieved': stamp} for d in entry['rows']
                 if (d['deal_usd'] or 0) >= MIN_DEAL_USD and d['listing_date'] >= today.isoformat()]
    seen, unique = set(), []
    for r in sorted(rows, key=lambda r: (r['listing_date'], -(r['deal_usd'] or 0))):
        if (r['symbol'], r['listing_date']) not in seen:
            seen.add((r['symbol'], r['listing_date']))
            unique.append(r)
    return {**head, 'status': status, 'rows': unique, 'retrieved': min(retrieved) if retrieved else None,
            'error': '; '.join(errors) or None}


def calendar_rows(ipo: dict, fields: tuple[str, ...]) -> list[dict]:
    """``read``'s deals as ``lab.desk.intel.calendar`` rows (every key of ``fields``): ``kind: 'ipo'``, ``at`` the
    listing day's 09:30 ET open (Nasdaq publishes a day, not a time: ``time_basis: 'expected listing day'``), the deal
    in ``reference`` and in ``ipo``."""
    out = []
    for d in ipo.get('rows') or []:
        day = date.fromisoformat(d['listing_date'])
        at = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        size = f"${d['deal_usd'] / 1e9:,.1f}bn" if d.get('deal_usd') else 'size not published'
        price = f"${d['offer_price']:,.2f}" if d.get('offer_price') else 'price not published'
        verb = 'priced at' if d['status'] == 'priced' else 'expected at'
        out.append({k: None for k in fields} | {
            'at': at, 'kind': 'ipo', 'label': f"IPO: {d['company']} ({d['symbol']})",
            'importance': 3 if (d.get('deal_usd') or 0) >= MAJOR_DEAL_USD else 2, 'time_basis': 'expected listing day',
            'release_key': f"ipo:{d.get('deal_id') or d['symbol']}",
            'reference': f"{size} {verb} {price} a share on {d.get('exchange') or 'an exchange not named'}",
            'source': d['source'], 'source_url': d['source_url'], 'retrieved': d['retrieved'], 'odds': [], 'estimates': [],
            'ipo': {k: d.get(k) for k in ('symbol', 'company', 'exchange', 'offer_price', 'shares', 'deal_usd', 'listing_date',
                                          'status', 'deal_id')}})
    return out


def offer_prices(ipo: dict, day: date) -> dict[str, dict]:
    """``{symbol: deal}`` for the deals listing on New York date ``day`` (the first-day listings' reference)."""
    return {d['symbol']: d for d in ipo.get('rows') or [] if d.get('listing_date') == day.isoformat()}
