"""The latest official macro prints (free, official, tier 1: BLS, BEA, Census and the Department of Labor through
FRED's keyless CSV), so a brief or a forecast says what the last CPI, payrolls or claims number was instead of
recalling it:

* ``SERIES``: CPI and core CPI, PCE and core PCE prices, PPI final demand (month over month and year over year, %),
  nonfarm payrolls (monthly change, thousands), the unemployment rate (%), retail sales (m/m %) and initial jobless
  claims (weekly, thousands, with the 4-week average);
* each with the period it describes (the observation date, not the release date: FRED posts a print within hours of
  its release) and the value before it.

``read()`` serves every series, each read on its own (a failed one reads ``status: 'error'``); ``/api/prints`` serves
it and ``python -m lab.macro.prints`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.fuel import _get as fred_csv, history, parse
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
# key: (FRED id, name, how: 'pct' = m/m and y/y % of an index, 'diff' = change in thousands, 'level', 'claims')
SERIES = {
    'cpi': ('CPIAUCSL', 'CPI', 'pct'),
    'core_cpi': ('CPILFESL', 'Core CPI', 'pct'),
    'pce': ('PCEPI', 'PCE prices', 'pct'),
    'core_pce': ('PCEPILFE', 'Core PCE prices', 'pct'),
    'ppi': ('PPIFIS', 'PPI final demand', 'pct'),
    'payrolls': ('PAYEMS', 'Nonfarm payrolls', 'diff'),
    'unemployment': ('UNRATE', 'Unemployment rate', 'level'),
    'retail_sales': ('RSAFS', 'Retail sales', 'pct'),
    'claims': ('ICSA', 'Initial jobless claims', 'claims'),
}
# BLS states CPI's year-over-year change on the unadjusted index (what Kalshi's y/y markets settle on): m/m comes from
# the seasonally adjusted series above, y/y from these
YOY_NSA = {'cpi': 'CPIAUCNS', 'core_cpi': 'CPILFENS'}
EXTREME_MONTHS = 6  # a m/m print beyond every one of at least this many months before it is named as such
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _month(d: str) -> str:
    return datetime.strptime(d[:7], '%Y-%m').strftime('%b %Y')


def extreme(rows: list[tuple[str, float]]) -> dict | None:
    """Whether the latest month-over-month change is the highest or lowest for ``EXTREME_MONTHS`` or more: the month
    of the last print at least as extreme (``since``), or the first month on record when there is none."""
    moms = [(rows[i][0], rows[i][1] / rows[i - 1][1] - 1) for i in range(1, len(rows))]
    if len(moms) <= EXTREME_MONTHS:
        return None
    (_, now), before = moms[-1], moms[:-1]
    for side, beats in (('highest', lambda x: x >= now), ('lowest', lambda x: x <= now)):
        back = next((i for i in range(len(before) - 1, -1, -1) if beats(before[i][1])), None)
        months = len(before) - (back if back is not None else -1) - 1
        if months >= EXTREME_MONTHS:
            return {'side': side, 'months': months, 'since': _month(before[back][0]) if back is not None else None,
                    'record_from': _month(before[0][0])}
    return None


def summary(rows: list[tuple[str, float]], how: str, nsa: list[tuple[str, float]] | None = None) -> dict | None:
    """The latest print of one series and the one before it, in the series' own terms (``nsa``: the unadjusted index
    the year-over-year change is taken from, when it is stated that way)."""
    if len(rows) < 2:
        return None
    (d, v), (_, v0) = rows[-1], rows[-2]
    if how == 'pct':
        mom = lambda i: round((rows[i][1] / rows[i - 1][1] - 1) * 100, 2)
        idx = nsa if nsa and nsa[-1][0] == d else rows
        yoy = round((idx[-1][1] / idx[-13][1] - 1) * 100, 2) if len(idx) >= 13 else None
        out = {'period': _month(d), 'mom_pct': mom(-1), 'yoy_pct': yoy, 'previous_mom_pct': mom(-2) if len(rows) >= 3 else None}
        out['text'] = f"{out['mom_pct']:+.2f}% m/m" + (f", {yoy:.1f}% y/y" if yoy is not None else '')
        x = extreme(rows)
        if x:
            out['extreme'] = x
            out['text'] += (f", the {x['side']} m/m since {x['since']}" if x['since'] else
                            f", the {x['side']} m/m since at least {x['record_from']}")
    elif how == 'diff':
        out = {'period': _month(d), 'change_k': round(v - v0), 'previous_change_k': round(v0 - rows[-3][1]) if len(rows) >= 3 else None}
        out['text'] = f"{out['change_k']:+,}k"
    elif how == 'level':
        out = {'period': _month(d), 'value': round(v, 2), 'previous': round(v0, 2)}
        out['text'] = f"{v:.1f}% (from {v0:.1f}%)"
    else:  # claims: weekly, thousands, with the 4-week average
        avg = round(sum(x for _, x in rows[-4:]) / 4 / 1000, 1) if len(rows) >= 4 else None
        out = {'period': f'week ending {d}', 'value_k': round(v / 1000, 1), 'previous_k': round(v0 / 1000, 1), 'avg4_k': avg}
        out['text'] = f"{v / 1000:.0f}k (4-week average {avg:.0f}k)" if avg else f"{v / 1000:.0f}k"
    return {**out, 'date': d}


def shown(rows: list[tuple[str, float]], how: str) -> list[tuple[str, float]]:
    """The series of what each print's ``text`` shows: the m/m % ('pct'), the change in thousands ('diff'), the level
    ('level') or the weekly count in thousands ('claims'), dated like the rows."""
    if how == 'pct':
        return [(rows[i][0], round((rows[i][1] / rows[i - 1][1] - 1) * 100, 2)) for i in range(1, len(rows))]
    if how == 'diff':
        return [(rows[i][0], round(rows[i][1] - rows[i - 1][1])) for i in range(1, len(rows))]
    return [(d, round(v / 1000, 1) if how == 'claims' else v) for d, v in rows]


def read(fetch=None) -> dict:
    """GET /api/prints: the latest print of every ``SERIES``, each read on its own (cached unless ``fetch`` is given)."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        out = {}
        for key, (sid, name, how) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': 'FRED (BLS, BEA, Census, DOL)', 'tier': 1, 'url': FRED_PAGE.format(sid)}
            try:
                rows = parse(fetch(sid))
                s = summary(rows, how, parse(fetch(YOY_NSA[key])) if key in YOY_NSA else None)
                out[key] = ({**base, 'status': 'ok', **s, 'history': history(shown(rows, how))} if s else
                            {**base, 'status': 'missing'})
            except Exception as e:
                out[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': out,
                'note': 'Periods are what each print describes; FRED posts a release within hours of it.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('prints')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['prints'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """Each latest print in words, for the brief."""
    return [f"{s['name']} {s['period']}: {s['text']}" for s in ((r or {}).get('series') or {}).values() if s.get('status') == 'ok']


if __name__ == '__main__':
    print('\n'.join(brief_text(read())))
