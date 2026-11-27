"""The dollar and commodities (free, official, tier 1: the Fed's broad dollar index and exchange rates, EIA oil and
natural gas spot prices, the IMF copper price and the ECB deposit rate, all through FRED's keyless CSV), so a cross-
asset read can say whether the dollar, oil or copper is doing something unusual instead of quoting one move:

* ``dollar``: the broad trade-weighted dollar, EUR/USD and USD/JPY, each with its week and month change in % and where
  it sits in its past year;
* ``energy``: WTI and Brent crude and Henry Hub natural gas, the same way, with the Brent-WTI spread;
* ``copper``: the monthly copper price against a year ago (a read on global industrial demand);
* ``ecb``: the ECB deposit rate and its change over three months.

``read()`` serves them with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/dollar`` serves it and ``python -m lab.macro.dollar`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.fuel import _get as fred_csv, history, parse, rank
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, source)
    'broad_dollar': ('DTWEXBGS', 'Broad dollar index', 'Federal Reserve'),
    'eurusd': ('DEXUSEU', 'EUR/USD', 'Federal Reserve'),
    'usdjpy': ('DEXJPUS', 'USD/JPY', 'Federal Reserve'),
    'wti': ('DCOILWTICO', 'WTI crude', 'EIA'),
    'brent': ('DCOILBRENTEU', 'Brent crude', 'EIA'),
    'natgas': ('DHHNGSP', 'Henry Hub natural gas', 'EIA'),
    'copper': ('PCOPPUSDM', 'Copper (monthly)', 'IMF'),
    'ecb_deposit': ('ECBDFR', 'ECB deposit rate', 'ECB'),
}
DAILY = ('broad_dollar', 'eurusd', 'usdjpy', 'wti', 'brent', 'natgas')
WEEK, MONTH, YEAR = 5, 21, 252   # sessions
EDGE = 95                        # above this share of its past year (or below 100 minus it) is at its edge
DOLLAR_MOVE, OIL_MOVE = 3.0, 10.0  # % a month's dollar move and a week's oil move that count as large
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def summary(rows: list[tuple[str, float]]) -> dict | None:
    """A daily series' latest value, its week and month change in % and its percentile in the past year."""
    if not rows:
        return None
    d, v = rows[-1]
    pct = lambda n: round(100 * (v / rows[-1 - n][1] - 1), 1) + 0.0 if len(rows) > n and rows[-1 - n][1] else None
    prior = [x for _, x in rows[-1 - YEAR:-1]]
    return {'date': d, 'value': round(v, 3 if v < 10 else 2), 'change_1w_pct': pct(WEEK), 'change_1m_pct': pct(MONTH),
            'rank_1y': rank(prior, v)}


def _edge(s: dict) -> str:
    r = s.get('rank_1y')
    return ', at the top of its year' if r is not None and r >= EDGE else (
        ', at the bottom of its year' if r is not None and r <= 100 - EDGE else '')


def _moves(s: dict) -> str:
    parts = [f"{s[k]:+.1f}% on the {w}" for k, w in (('change_1w_pct', 'week'), ('change_1m_pct', 'month'))
             if s.get(k) is not None]
    return f" ({', '.join(parts)})" if parts else ''


def judge(s: dict, copper: dict | None, ecb: dict | None) -> list[str]:
    """The dollar and commodities in words, by rule."""
    out = []
    b = s.get('broad_dollar')
    if b:
        m = b.get('change_1m_pct')
        word = ('strengthening fast' if m is not None and m >= DOLLAR_MOVE else
                'weakening fast' if m is not None and m <= -DOLLAR_MOVE else
                'firmer' if m is not None and m > 0 else 'softer' if m is not None and m < 0 else 'flat')
        line = f"Dollar: broad index {b['value']:.2f} on {b['date']}{_moves(b)}, {word}{_edge(b)}"
        fx = [f"{name} {x['value']:.4g}" + (f" ({x['change_1m_pct']:+.1f}% on the month)" if x.get('change_1m_pct')
                                             is not None else '') for name, x in (('EUR/USD', s.get('eurusd')),
                                                                                 ('USD/JPY', s.get('usdjpy'))) if x]
        out.append(line + (f"; {', '.join(fx)}" if fx else ''))
    w, br = s.get('wti'), s.get('brent')
    if w or br:
        parts = [f"{name} ${x['value']:.2f}{_moves(x)}{_edge(x)}" for name, x in (('WTI', w), ('Brent', br)) if x]
        line = f"Oil ({(w or br)['date']}): " + '; '.join(parts)
        if w and br:
            line += f"; Brent over WTI ${br['value'] - w['value']:.2f}"
        wk = (w or br).get('change_1w_pct')
        if wk is not None and abs(wk) >= OIL_MOVE:
            line += f": a {'spike' if wk > 0 else 'collapse'} this week"
        out.append(line)
    g = s.get('natgas')
    if g:
        out.append(f"Natural gas (Henry Hub) ${g['value']:.2f}{_moves(g)}{_edge(g)}")
    if copper and copper.get('year_ago'):
        c = 100 * (copper['value'] / copper['year_ago'] - 1)
        word = 'global industrial demand firm' if c >= 10 else 'demand soft' if c <= -10 else 'steady'
        out.append(f"Copper ${copper['value']:,.0f}/t ({copper['month']}, {c:+.1f}% on a year ago): {word}")
    if ecb:
        line = f"ECB deposit rate {ecb['value']:.2f}%"
        if ecb.get('three_months_ago') is not None:
            d = round(100 * (ecb['value'] - ecb['three_months_ago']))
            line += f" ({d:+d}bp over three months{': cutting' if d < 0 else ': hiking' if d > 0 else ''})"
        out.append(line)
    return out


def _copper(rows: list) -> dict | None:
    if not rows:
        return None
    d = rows[-1][0]
    return {'month': datetime.strptime(d[:7], '%Y-%m').strftime('%b %Y'), 'value': rows[-1][1],
            'year_ago': dict(rows).get(f'{int(d[:4]) - 1}{d[4:]}')}


def _ecb(rows: list) -> dict | None:
    if not rows:
        return None
    d = rows[-1][0]
    y, m = int(d[:4]), int(d[5:7]) - 3
    y, m = (y - 1, m + 12) if m < 1 else (y, m)
    ago = None
    for day, x in rows:  # the rate on the same day three months back, or the last change before it
        if day > f'{y:04d}-{m:02d}{d[7:]}':
            break
        ago = x
    return {'date': d, 'value': rows[-1][1], 'three_months_ago': ago}


def read(fetch=None) -> dict:
    """GET /api/dollar: the dollar, oil, gas, copper and the ECB with the read in words (cached unless ``fetch``)."""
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
        daily = {k: summary(rows[k]) for k in DAILY}
        copper, ecb = _copper(rows['copper']), _ecb(rows['ecb_deposit'])
        for k, s in daily.items():
            if s and status[k]['status'] == 'ok':
                status[k].update(s)
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status,
                'daily': daily, 'copper': copper, 'ecb': ecb, 'read': judge(daily, copper, ecb),
                'note': 'Daily series in their own units (the dollar index, EUR/USD in dollars per euro, USD/JPY in yen '
                        'per dollar, oil and gas in dollars); copper is monthly, dollars per tonne.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('dollar')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['dollar'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """The dollar and commodities in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
