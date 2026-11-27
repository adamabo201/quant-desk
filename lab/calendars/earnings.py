"""Large-company earnings around today, from Nasdaq's public calendar (tier 2, no key), for the desk brief
and the /api/earnings endpoint, with Yahoo Finance's earnings calendar (tier 2, no key) for a date Nasdaq fails.

Production's VM gets HTTP 403 from ``api.nasdaq.com`` while the owner's PC gets 200 (#3074), so ``_fetch`` reads
Nasdaq first and, when that fails, ``query1.finance.yahoo.com/ws/screeners/v1/finance/calendar-events`` for the same
New York day (one request, ``getDataInOneDay`` so the day is never cut at 100 rows; a day whose ``totalCount`` exceeds
its rows is a failed date). Production already reads Yahoo's chart from that host. Yahoo rows carry no market cap, so
on a Yahoo date ``window`` keeps the big names only; each row names its ``source`` and the answer lists the dates
Yahoo served with Nasdaq's error (``fallback``), so the switch is never silent. ``EARNINGS_YAHOO=0`` turns Yahoo off.

``window`` reads ``api.nasdaq.com/api/calendar/earnings`` once per date per ``TTL`` and keeps the names that move the
index: the desk's big names (``lab.desk.intel.BIG_NAMES``) and anything worth at least ``MIN_CAP``. A date that fails is
left out and named in ``failed``: the brief then says nothing about that day rather than guessing. A 200 whose ``data``
is null or missing is a failed date too (Nasdaq answers a real empty day, a holiday, with ``data.rows`` null, and a null
``data`` only beside a status message), so a soft outage never reads as "no report". Dates are US/Eastern: "today"
is the exchange's day, so an evening run (after 00:00 UTC) still reads tonight's after-the-close reports. Each ``window``
row carries ``status`` (``report_status``): ``reported``, ``upcoming`` or ``due today`` (time not given), so a reader of a
window that reaches back never takes yesterday's report for a coming one (#2483: a morning brief read "AMAT reports
Nov 12" on Nov 13). Display and prompt input only: nothing here sizes, books or blocks a trade.

Supersedes the paid Financial Modeling Prep (FMP) feed (~$22/month); the FMP API subscription can now be cancelled.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, time as clock, timedelta, timezone
from zoneinfo import ZoneInfo

URL = 'https://api.nasdaq.com/api/calendar/earnings?date={}'
SOURCE = 'Nasdaq earnings calendar'
SOURCE_URL = 'https://www.nasdaq.com/market-activity/earnings'
YAHOO_URL = ('https://query1.finance.yahoo.com/ws/screeners/v1/finance/calendar-events?modules=earnings'
             '&getDataInOneDay=true&countPerDay=1000&startDate={}&endDate={}')
YAHOO_SOURCE = 'Yahoo Finance earnings calendar'
YAHOO_SOURCE_URL = 'https://finance.yahoo.com/calendar/earnings'
YAHOO_TIME = {'BMO': 'time-pre-market', 'AMC': 'time-after-hours'}  # Yahoo's timing codes in Nasdaq's words
MIN_CAP = 20e9
TTL = 6 * 3600
MAX_ROWS = 40
MAX_SYMBOLS = 20
DEFAULT_DAYS = 21
ET = ZoneInfo('America/New_York')
WHEN = {'time-pre-market': 'before the open', 'time-after-hours': 'after the close'}
OUT_BY = {'before the open': clock(9, 30), 'after the close': clock(16, 0)}  # ET: a report of that timing is out by then
_CACHE: dict[str, tuple[float, list[dict]]] = {}
_FALLBACK: dict[str, str] = {}  # date -> Nasdaq's error, for the dates Yahoo served


def rows_of(body) -> list[dict]:
    """The report rows of one Nasdaq response; ``ValueError`` when ``data`` is null, missing or not an object (the day's
    reports are unknown, not absent)."""
    data = body.get('data') if isinstance(body, dict) else None
    if not isinstance(data, dict):
        status = body.get('status') if isinstance(body, dict) else None
        raise ValueError(f'Nasdaq calendar returned no data object (status {status!r})'[:200])
    return data.get('rows') or []


def _get(url: str):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 research-desk', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def _nasdaq(day: str) -> list[dict]:
    return [{**r, 'source': SOURCE} for r in rows_of(_get(URL.format(day)))]


def yahoo_rows(body, day: str) -> list[dict]:
    """The US report rows of ``day`` in one Yahoo calendar-events response, in Nasdaq's row shape (no ``marketCap``);
    ``ValueError`` when the body has no earnings result, no bucket for ``day`` or the day is cut short (``totalCount``
    above its rows)."""
    result = ((body or {}).get('finance') or {}).get('result') if isinstance(body, dict) else None
    days = result.get('earnings') if isinstance(result, dict) else None
    if not isinstance(days, list):
        raise ValueError('Yahoo calendar returned no earnings result')
    out, found = [], False
    for bucket in days:
        if not isinstance(bucket, dict) or bucket.get('timestampString') != day:
            continue
        found = True
        records = bucket.get('records') or []
        if len(records) < (bucket.get('totalCount') or 0):
            raise ValueError(f'Yahoo calendar cut {day} at {len(records)} of {bucket.get("totalCount")} reports')
        for x in records:
            symbol = str(x.get('ticker') or '')
            if not symbol or '.' in symbol:  # a suffix is a non-US listing (DKS.MX); the desk reads US names
                continue
            actual = x.get('epsActual')
            out.append({'symbol': symbol, 'name': x.get('companyShortName'), 'marketCap': None,
                        'time': YAHOO_TIME.get(x.get('startDateTimeType'), 'time-not-supplied'),
                        'epsForecast': x.get('epsEstimate'), 'eps': actual,
                        'surprise': x.get('surprisePercent') if actual is not None else None,
                        'fiscalQuarterEnding': ' '.join(str(v) for v in (x.get('quarter'), x.get('fiscalYear')) if v),
                        'source': YAHOO_SOURCE})
    if not found:  # Yahoo answers a day without reports with an empty bucket (totalCount 0), so none is unknown
        raise ValueError(f'Yahoo calendar returned no bucket for {day}')
    return out


def _yahoo(day: str) -> list[dict]:
    start = datetime.combine(date.fromisoformat(day), clock(0), ET)
    ms = lambda t: int(t.timestamp() * 1000)
    return yahoo_rows(_get(YAHOO_URL.format(ms(start), ms(start + timedelta(days=1)) - 1)), day)


def _why(exc: Exception) -> str:
    """A failed read in one line: the HTTP status and the answering server when there is one (#3074's 403)."""
    if isinstance(exc, urllib.error.HTTPError):
        server = exc.headers.get('Server') if exc.headers else None
        return f'HTTP {exc.code}' + (f' from {server}' if server else '')
    return f'{type(exc).__name__}: {exc}'[:160]


def _fetch(day: str) -> list[dict]:
    """One date's rows, each naming its ``source``: Nasdaq's, else Yahoo's (``_FALLBACK`` keeps Nasdaq's error)."""
    try:
        rows = _nasdaq(day)
    except Exception as exc:  # noqa: BLE001 - any Nasdaq failure tries Yahoo; both failing raises
        primary = _why(exc)
        if os.environ.get('EARNINGS_YAHOO') == '0':
            raise OSError(f'Nasdaq {primary}; Yahoo fallback off (EARNINGS_YAHOO=0)') from exc
        try:
            rows = _yahoo(day)
        except Exception as second:  # noqa: BLE001
            raise OSError(f'Nasdaq {primary}; Yahoo {_why(second)}') from second
        _FALLBACK[day] = primary
        return rows
    _FALLBACK.pop(day, None)
    return rows


def et_today(now: datetime | None) -> date:
    """The US/Eastern calendar date of ``now`` (a naive ``now`` is UTC; ``None`` is the current time)."""
    now = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(ET).date()


def _fetch_day(day: str, fetch=None) -> list[dict]:
    """Fetch raw rows for a date, caching with TTL and falling back to stale cache on error."""
    hit = _CACHE.get(day)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    fn = fetch or _fetch
    try:
        raw = fn(day)
        _CACHE[day] = (time.time(), raw)
        return raw
    except Exception:
        if hit:
            return hit[1]  # graceful fallback to stale cache
        raise


def _money(text) -> float | None:
    clean = re.sub(r'[^0-9.\-]', '', str(text or ''))
    try:
        return float(clean) if clean else None
    except ValueError:
        return None


def parse(rows: list[dict], day: str, big: set[str]) -> list[dict]:
    """The rows of one date worth a brief, largest first."""
    out = []
    for r in rows:
        symbol, cap = str(r.get('symbol') or '').upper(), _money(r.get('marketCap'))
        if symbol and (symbol in big or (cap or 0) >= MIN_CAP):
            out.append({'symbol': symbol, 'name': str(r.get('name') or symbol)[:60], 'date': day, 'when': WHEN.get(r.get('time')),
                        'market_cap': cap, 'eps_forecast': _money(r.get('epsForecast')), 'eps': _money(r.get('eps')),
                        'surprise_pct': _money(r.get('surprise')), 'source': r.get('source') or SOURCE})
    return sorted(out, key=lambda x: -(x['market_cap'] or 0))


def report_status(day: str, when: str | None, now: datetime, eps=None) -> str:
    """``reported`` when the report of ``day`` (ET) and ``when`` is out at ``now``: an actual EPS, an earlier date, or today
    past its timing; ``due today`` when it is today with no timing given; else ``upcoming``."""
    today = et_today(now)
    d = date.fromisoformat(day)
    if eps is not None or d < today:
        return 'reported'
    if d > today:
        return 'upcoming'
    if when not in OUT_BY:
        return 'due today'
    now_et = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(ET).time()
    return 'reported' if now_et >= OUT_BY[when] else 'upcoming'


def window(now: datetime, back: int = 3, ahead: int = 5, fetch=None) -> dict:
    """``{rows, failed, source, url}``: reports from ``back`` days ago to ``ahead`` days on, largest of each day first,
    each with its ``status`` at ``now``."""
    from lab.desk.intel import BIG_NAMES
    today = et_today(now)
    rows, failed, read = [], [], []
    for k in range(-back, ahead + 1):
        day = today + timedelta(days=k)
        if day.weekday() >= 5:
            continue
        key = day.isoformat()
        read.append(key)
        try:
            raw = _fetch_day(key, fetch=fetch)
        except Exception:  # noqa: BLE001 - one date failing keeps the others
            failed.append(key)
            continue
        rows += [{**r, 'status': report_status(key, r['when'], now, r['eps'])} for r in parse(raw, key, set(BIG_NAMES))]
    return {'rows': rows[:MAX_ROWS], 'failed': failed, 'source': SOURCE, 'url': SOURCE_URL, **_fallback(read)}


def _fallback(days: list[str]) -> dict:
    """``{fallback: {source, url, dates, nasdaq_error}}`` when Yahoo served any of ``days``, else {}."""
    used = [d for d in days if d in _FALLBACK]
    if not used:
        return {}
    return {'fallback': {'source': YAHOO_SOURCE, 'url': YAHOO_SOURCE_URL, 'tier': 2, 'dates': used,
                         'nasdaq_error': _FALLBACK[used[-1]]}}


def earnings(symbols: str = '', days: int = DEFAULT_DAYS, now: datetime | None = None, fetch=None) -> dict:
    """GET /api/earnings: the next earnings report of each of ``symbols`` (comma separated, at most ``MAX_SYMBOLS``)
    within ``days``; a symbol with none in that window is listed under ``none_within_days``.

    Free Nasdaq earnings calendar feed, Yahoo's for a date Nasdaq fails (replaces the paid FMP calendar, cancelled).
    """
    now_dt = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    today = et_today(now_dt)
    wanted = sorted({s.strip().upper() for s in (symbols or '').split(',') if s.strip()})[:MAX_SYMBOLS]
    reports: dict[str, dict] = {}
    failed: list[str] = []
    asked: list[str] = []  # dates asked of the calendar, failed ones included

    for k in range(0, max(1, days) + 1):
        day = today + timedelta(days=k)
        if day.weekday() >= 5:
            continue
        key = day.isoformat()
        asked.append(key)
        try:
            raw = _fetch_day(key, fetch=fetch)
        except Exception:
            failed.append(key)
            continue
        for r in raw:
            sym = str(r.get('symbol') or '').upper()
            if not sym:
                continue
            if sym in wanted and sym not in reports:
                timing = WHEN.get(r.get('time')) or r.get('time') or 'time-not-supplied'
                reports[sym] = {
                    'symbol': sym,
                    'date': key,
                    'timing': timing,
                    'when': WHEN.get(r.get('time')),
                    'confirmed': True,
                    'eps_forecast': _money(r.get('epsForecast')),
                    'eps_estimate': _money(r.get('epsForecast')),
                    'eps': _money(r.get('eps')),   # an actual EPS: the report is out (``report_status``)
                    'fiscal_quarter': r.get('fiscalQuarterEnding'),
                    'market_cap': _money(r.get('marketCap')),
                    'name': str(r.get('name') or sym)[:60],
                    'source': r.get('source') or SOURCE,
                }
        if wanted and all(s in reports for s in wanted):
            break

    # #3064: every date failing is an error whether or not symbols were asked (it served 'ok' with no rows and 16
    # failed dates); some failing is 'partial', so a missing name or an empty day is never read as "no earnings".
    status = 'error' if failed and (len(failed) == len(asked) or (wanted and not reports)) else 'partial' if failed else 'ok'
    out = {
        'source': SOURCE,
        'source_url': SOURCE_URL,
        'tier': 2,
        'days': days,
        'at': now_dt.isoformat(timespec='seconds'),
        'status': status,
        'reports': reports,
        'none_within_days': [s for s in wanted if s not in reports],
        'note': 'Free Nasdaq earnings calendar (lab/calendars/earnings.py). FMP API subscription is no longer required and can be cancelled.',
        'fmp_status': 'cancelled_or_unneeded',
        **_fallback(asked),
    }
    if failed:
        out['failed_dates'] = failed
    if status == 'error':
        out['error'] = f'Earnings calendar (Nasdaq, then Yahoo) unreadable for {len(failed)} of {len(asked)} dates'
    if not wanted:
        try:
            out['rows'] = window(now_dt, back=1, ahead=5, fetch=fetch).get('rows', [])
        except Exception:
            out['rows'] = []
    return out
