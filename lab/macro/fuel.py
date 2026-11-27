"""U.S. fuel prices from the EIA (free, official, tier 1), read through FRED's keyless CSV, so the forecaster's gasoline
forecasts rest on a published number instead of a search snippet (AAA's site returns nothing to the containers).

* ``retail_regular``: U.S. regular gasoline retail price, weekly (EIA's Monday survey; FRED GASREGW), $/gal;
* ``retail_diesel``: U.S. on-highway diesel retail price, weekly (GASDESW), $/gal;
* ``spot_nyh`` / ``spot_gulf``: conventional gasoline spot prices at New York Harbor and the Gulf Coast, daily
  (DGASNYH, DGASUSGULF), $/gal. Wholesale moves reach the pump with a lag of about one to two weeks.
* ``wti_front`` / ``rbob_front``: NYMEX front-month WTI crude ($/bbl) and RBOB gasoline ($/gal) futures, the current
  anchor: EIA publishes its daily spot prices once a week (Wednesday, through the Monday or Tuesday before), so FRED's
  and EIA's own daily series run three to eight days behind. Read keyless from Yahoo Finance's chart endpoint (the
  exchange's delayed price), each with its contract, the quote's time (``as_of``), the day's change and the daily
  closes of the continuous front month (a week's change can span a contract roll).

``pump_nowcast`` (lab.macro.pump) projects EIA's next two Monday surveys from the spot and RBOB moves since the last one.

``read()`` serves each series' latest value and date, its change over one and four observations' worth of time and its
source URL; ``/api/fuel`` serves it and ``python -m lab.macro.fuel`` prints it. A failed series reads ``status: 'error'`` on
its own; nothing is raised into a caller. Descriptive only: no order input.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

FRED_CSV = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id={}&cosd={}'  # two years is plenty, except for lab.macro.pump
FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, observations in a week, in four weeks)
    'retail_regular': ('GASREGW', 'U.S. regular gasoline, retail (EIA weekly)', 1, 4),
    'retail_diesel': ('GASDESW', 'U.S. on-highway diesel, retail (EIA weekly)', 1, 4),
    'spot_nyh': ('DGASNYH', 'Conventional gasoline spot, New York Harbor (EIA daily)', 5, 20),
    'spot_gulf': ('DGASUSGULF', 'Conventional gasoline spot, Gulf Coast (EIA daily)', 5, 20),
}
FUTURES = {  # key: (Yahoo symbol, name, unit)
    'wti_front': ('CL=F', 'WTI crude, NYMEX front-month futures (delayed)', '$/bbl'),
    'rbob_front': ('RB=F', 'RBOB gasoline, NYMEX front-month futures (delayed)', '$/gal'),
}
YAHOO_CHART = 'https://query1.finance.yahoo.com/v8/finance/chart/{}?range=3mo&interval=1d'
YAHOO_PAGE = 'https://finance.yahoo.com/quote/{}'
FUTURES_SOURCE = 'NYMEX via Yahoo Finance'
TIMEOUT = 15
TTL = 6 * 3600
FUTURES_TTL, FUTURES_FAIL_TTL = 3600, 300
_CACHE: dict = {}
_LOCK = threading.Lock()


def rank(prior: list[float], v: float) -> int | None:
    """``v``'s percentile among ``prior`` readings, 0 to 100, ties counted half: a level FRED prints to two decimals
    often repeats, and counting only readings strictly below it put a flat series at the bottom of its year."""
    return round(100 * sum((x < v) + (x == v) / 2 for x in prior) / len(prior)) if prior else None


HISTORY_POINTS = 26


def history(rows: list[tuple[str, float]], n: int = HISTORY_POINTS) -> list[list]:
    """A sparkline: ``[[ISO date, value], ...]`` oldest first, ending on the latest row. It covers the past year thinned
    to at most ``n`` points (a daily or weekly series), or the last ``n`` rows when the year holds fewer (monthly)."""
    if not rows:
        return []
    start = (date.fromisoformat(rows[-1][0][:10]) - timedelta(days=365)).isoformat()
    year = [r for r in rows if r[0] >= start]
    pick = year[::-1][::max(1, round(len(year) / n))][::-1][-n:] if len(year) > n else rows[-n:]
    return [[d, round(v, 4)] for d, v in pick]


def parse(text: str) -> list[tuple[str, float]]:
    """[(ISO date, value)] from a FRED graph CSV (header ``observation_date,<ID>``; '.' marks a missing value)."""
    out = []
    for row in csv.reader(io.StringIO(text or '')):
        if len(row) < 2 or not row[0][:4].isdigit():
            continue
        try:
            out.append((row[0][:10], float(row[1])))
        except ValueError:
            continue
    return out


def _get(series_id: str, start: str = '2024-01-01') -> str:
    # urllib's default User-Agent: FRED's edge stalls or resets some custom ones (checked 2026-10-14)
    with urllib.request.urlopen(FRED_CSV.format(series_id, start), timeout=TIMEOUT) as r:
        return r.read().decode()


def summary(rows: list[tuple[str, float]], week: int, month: int) -> dict | None:
    """The latest value and its changes over ``week`` and ``month`` observations (None without rows)."""
    if not rows:
        return None
    d, v = rows[-1]
    change = lambda n: round(v - rows[-1 - n][1], 3) if len(rows) > n else None
    return {'value': round(v, 3), 'date': d, 'change_1w': change(week), 'change_4w': change(month),
            'previous': [{'date': a, 'value': round(b, 3)} for a, b in rows[-1 - month:-1]][::-1]}


def _quote(symbol: str) -> dict:
    from lab.data.loaders import UA
    req = urllib.request.Request(YAHOO_CHART.format(urllib.parse.quote(symbol)), headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.load(r)


def front(chart: dict) -> dict | None:
    """A Yahoo chart response as the front month's latest ``value`` (the exchange's delayed price), its ``contract``,
    ``date`` (the session, exchange time), ``as_of`` (the quote's time, UTC), ``change_1d`` (on the contract's prior
    settle), ``change_1w`` (five sessions back) and ``change_4w`` (twenty) on the continuous front month, and
    ``previous`` daily closes, newest first. None without a price."""
    res = ((chart or {}).get('chart') or {}).get('result') or []
    if not res:
        return None
    meta = res[0].get('meta') or {}
    offset = timedelta(seconds=meta.get('gmtoffset') or 0)
    v, t = meta.get('regularMarketPrice'), meta.get('regularMarketTime')
    if v is None or not t:
        return None
    day = lambda ts: (datetime.fromtimestamp(ts, timezone.utc) + offset).date().isoformat()
    closes = ((res[0].get('indicators') or {}).get('quote') or [{}])[0].get('close') or []
    rows = [(day(ts), c) for ts, c in zip(res[0].get('timestamp') or [], closes) if c is not None]
    session = day(t)
    prior = [r for r in rows if r[0] < session]  # settled sessions before the quote's
    change = lambda n: round(v - prior[-n][1], 3) if len(prior) >= n else None
    d1 = meta.get('fulldayChange')
    return {'value': round(v, 3), 'contract': meta.get('shortName'), 'date': session,
            'as_of': datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'change_1d': round(d1, 3) if d1 is not None else change(1), 'change_1w': change(5), 'change_4w': change(20),
            'previous': [{'date': a, 'value': round(b, 3)} for a, b in prior[-20:]][::-1]}


def futures(quote=_quote) -> dict:
    """``FUTURES``, each read on its own; cached an hour unless ``quote`` is given, a failed read five minutes."""
    cached = quote is _quote
    if cached:
        with _LOCK:
            hit = _CACHE.get('futures')
            if hit and time.time() - hit[0] < FUTURES_TTL:
                return hit[1]
    out = {}
    for key, (symbol, name, unit) in FUTURES.items():
        base = {'name': name, 'unit': unit, 'source': FUTURES_SOURCE, 'tier': 2, 'series': symbol,
                'url': YAHOO_PAGE.format(urllib.parse.quote(symbol))}
        try:
            s = front(quote(symbol))
            out[key] = {**base, 'status': 'ok', **s} if s else {**base, 'status': 'missing'}
        except Exception as e:
            code = getattr(e, 'code', None)
            out[key] = {**base, 'status': 'error', 'error': f'{type(e).__name__}' + (f' {code}' if code else '')}
    if cached:
        ok = any(s['status'] == 'ok' for s in out.values())
        with _LOCK:
            _CACHE['futures'] = (time.time() - (0 if ok else FUTURES_TTL - FUTURES_FAIL_TTL), out)
    return out


def read(fetch=_get, quote=None) -> dict:
    """GET /api/fuel: every ``SERIES`` with its latest value, date, changes and source, each read on its own, then the
    ``FUTURES`` (read live in the served process, or through ``quote``; left out when only ``fetch`` is injected)."""
    quote = quote or (_quote if fetch is _get else None)
    value = _eia(fetch)
    if not quote:
        return value
    from lab.macro import pump
    return {**value, 'series': {**value['series'], **futures(quote)},
            'pump_nowcast': pump.read(None if fetch is _get else fetch, None if quote is _quote else quote)}


def _eia(fetch) -> dict:
    def load():
        out = {}
        for key, (sid, name, week, month) in SERIES.items():
            base = {'name': name, 'unit': '$/gal', 'source': 'EIA via FRED', 'tier': 1, 'series': sid,
                    'url': FRED_PAGE.format(sid)}
            try:
                s = summary(parse(fetch(sid)), week, month)
                out[key] = {**base, 'status': 'ok', **s} if s else {**base, 'status': 'missing'}
            except Exception as e:
                code = getattr(e, 'code', None)
                out[key] = {**base, 'status': 'error', 'error': f'{type(e).__name__}' + (f' {code}' if code else '')}
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': out,
                'note': 'Retail is EIA\'s Monday survey (published Monday evening ET); spot is daily but published '
                        'weekly, so it runs days behind; the NYMEX front months are the current anchor (as_of). '
                        'Spot and futures reach the pump in about one to two weeks. AAA\'s daily average is not read '
                        'here.'}
    if fetch is not _get:
        return load()
    with _LOCK:
        hit = _CACHE.get('fuel')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    if any(s['status'] == 'ok' for s in value['series'].values()):
        with _LOCK:
            _CACHE['fuel'] = (time.time(), value)
    return value


if __name__ == '__main__':
    out = read()
    for k, s in out['series'].items():
        print(f"{k}: {s.get('value')} on {s.get('date')} ({s['status']}{', as of ' + s['as_of'] if s.get('as_of') else ''}); 1w {s.get('change_1w')}, 4w {s.get('change_4w')}"
              f" — {s['name']}, {s['url']}")
    if out.get('pump_nowcast'):
        from lab.macro.pump import text
        print(text(out['pump_nowcast']))
    if '--json' in sys.argv:
        print(json.dumps(out, indent=1))
