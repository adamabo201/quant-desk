"""Factories and business investment (free, official, tier 1: the Fed's industrial production and capacity
utilization, Census core capital goods orders, and the Philadelphia and New York Fed manufacturing surveys, all through
FRED's keyless CSV), so a growth read can say whether output and capex are rising or rolling over instead of quoting
GDP alone:

* ``production``: industrial production against a year ago, and capacity utilization against a year ago and its
  long-run average;
* ``orders``: core capital goods orders (nondefense, excluding aircraft: the market's capex gauge), 3-month average
  against the same months a year ago;
* ``surveys``: the Philadelphia Fed and Empire State current-activity indexes (above zero: more firms report growth).

``read()`` serves them with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/industry`` serves it and ``python -m lab.macro.industry`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.consumer import level, yoy3
from lab.macro.fuel import _get as fred_csv, history, parse
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, source)
    'production': ('INDPRO', 'Industrial production', 'Federal Reserve'),
    'utilization': ('TCU', 'Capacity utilization', 'Federal Reserve'),
    'core_orders': ('NEWORDER', 'Core capital goods orders', 'Census'),
    'philly': ('GACDFSA066MSFRBPHI', 'Philadelphia Fed manufacturing', 'Philadelphia Fed'),
    'empire': ('GACDISA066MSFRBNY', 'Empire State manufacturing', 'New York Fed'),
}
UTIL_AVERAGE = 79.5      # capacity utilization's long-run average (1972 onward), %
ORDERS_SOFT = 2.0        # % y/y core orders below which capex is soft
SURVEY_WEAK = -10.0      # a regional survey at or below this is clearly contracting
PRODUCTION_DOWN = -2.0   # % y/y industrial production at or below this is a downturn
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def production(rows: list[tuple[str, float]]) -> dict | None:
    """Industrial production's latest month and its % change on the same month a year ago."""
    x = level(rows)
    if not x or not x['year_ago']:
        return None
    return {'month': x['period'], 'index': round(x['value'], 1), 'change_y_y_pct': round(100 * (x['value'] / x['year_ago'] - 1), 1)}


def judge(prod: dict | None, util: dict | None, orders: dict | None, philly: dict | None, empire: dict | None) -> list[str]:
    """Factories and business investment in words, by rule."""
    out = []
    if prod:
        line = f"Industrial production ({prod['month']}): {prod['change_y_y_pct']:+.1f}% on a year ago"
        if util:
            ago = f"{util['year_ago']:.1f}% a year ago, " if util.get('year_ago') is not None else ''
            v = util['value']
            line += f"; capacity utilization {v:.1f}% ({ago}long-run average {UTIL_AVERAGE:.1f}%)"
            line += ': slack' if v < UTIL_AVERAGE - 2 else ': tight' if v > UTIL_AVERAGE + 2 else ''
        out.append(line)
    if orders and orders.get('change_y_y_pct') is not None:
        c = orders['change_y_y_pct']
        word = 'falling' if c < 0 else 'soft' if c < ORDERS_SOFT else 'growing'
        out.append(f"Core capital goods orders ({orders['month']}): 3-month average {c:+.1f}% on a year ago; business "
                   f"investment {word}")
    surveys = [(name, s) for name, s in (('Philadelphia Fed', philly), ('Empire State', empire)) if s]
    if surveys:
        signs = {v['value'] > 0 for _, v in surveys}
        word = ('expanding' if signs == {True} else 'contracting' if signs == {False} else 'mixed')
        parts = ', '.join(f"{name} {s['value']:+.1f}" for name, s in surveys)
        out.append(f"Regional factory surveys ({surveys[0][1]['period']}): {parts} (above zero: more firms growing); {word}")
    return out


def read(fetch=None) -> dict:
    """GET /api/industry: production, utilization, core orders and the regional surveys with the read in words."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        rows, status = {}, {}
        for key, (sid, name, source) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': f'{source} via FRED', 'tier': 1, 'url': FRED_PAGE.format(sid)}
            try:
                rows[key] = parse(fetch(sid))
                status[key] = {**base, 'status': 'ok' if rows[key] else 'missing',
                               **({'date': rows[key][-1][0], 'value': rows[key][-1][1], 'history': history(rows[key])}
                                  if rows[key] else {})}
            except Exception as e:
                rows[key] = []
                status[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        prod, util, orders = production(rows['production']), level(rows['utilization']), yoy3(rows['core_orders'])
        philly, empire = level(rows['philly']), level(rows['empire'])
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status,
                'production': {'output': prod, 'utilization': util}, 'orders': orders,
                'surveys': {'philly': philly, 'empire': empire},
                'read': judge(prod, util, orders, philly, empire),
                'note': 'Monthly series, dated by the month described; the surveys are diffusion indexes (zero: as many '
                        'firms report declines as growth).'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('industry')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['industry'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """Factories and business investment in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
