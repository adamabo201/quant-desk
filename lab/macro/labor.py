"""The labor market beneath the headline (free, official, tier 1: the Department of Labor's claims, BLS JOLTS and the
unemployment count, and the real-time Sahm rule, all through FRED's keyless CSV), so a payrolls or recession read can
say whether the market is cooling by hiring or by firing instead of quoting one number:

* ``sahm``: the real-time Sahm rule (the 3-month average unemployment rate against its low of the prior 12 months; 0.50
  or more has marked every U.S. recession since 1970), with the month it describes;
* ``claims``: the 4-week average of initial and of continuing claims against the same weeks a year ago;
* ``jolts``: job openings per unemployed person and the quits rate (workers' confidence to leave), for the latest JOLTS
  month, against a year earlier.

``read()`` serves them with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/labor`` serves it and ``python -m lab.macro.labor`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.fuel import _get as fred_csv, history, parse
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, source)
    'sahm': ('SAHMREALTIME', 'Real-time Sahm rule', 'Federal Reserve (Sahm)'),
    'initial_claims': ('ICSA', 'Initial jobless claims', 'Department of Labor'),
    'continuing_claims': ('CCSA', 'Continuing claims', 'Department of Labor'),
    'openings': ('JTSJOL', 'Job openings (JOLTS)', 'BLS'),
    'unemployed': ('UNEMPLOY', 'Unemployed persons', 'BLS'),
    'quits_rate': ('JTSQUR', 'Quits rate (JOLTS)', 'BLS'),
}
SAHM_TRIGGER, SAHM_WATCH = 0.5, 0.3
CLAIMS_UP = 10.0     # % above a year ago that counts as rising
TIGHT, SLACK = 1.2, 1.0  # openings per unemployed
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _month(d: str) -> str:
    return datetime.strptime(d[:7], '%Y-%m').strftime('%b %Y')


def _avg4(rows: list[tuple[str, float]], end: int) -> float | None:
    """The 4-week average ending at index ``end`` (negative from the latest)."""
    window = rows[len(rows) + end - 3:len(rows) + end + 1] if end < 0 else None
    return sum(v for _, v in window) / 4 if window and len(window) == 4 else None


def claims(rows: list[tuple[str, float]]) -> dict | None:
    """A weekly claims series' latest week, its 4-week average and the same average a year (52 weeks) earlier."""
    if len(rows) < 4:
        return None
    now, ago = _avg4(rows, -1), _avg4(rows, -53) if len(rows) >= 56 else None
    return {'week_ending': rows[-1][0], 'latest_k': round(rows[-1][1] / 1000, 1), 'avg4_k': round(now / 1000, 1),
            'avg4_year_ago_k': round(ago / 1000, 1) if ago else None,
            'change_y_y_pct': round(100 * (now / ago - 1), 1) if ago else None}


def jolts(openings: list, unemployed: list, quits: list) -> dict | None:
    """Openings per unemployed person and the quits rate for the latest JOLTS month, against a year earlier."""
    if not openings:
        return None
    d = openings[-1][0]
    by_month = dict(unemployed or [])
    ratio = lambda day, o: round(o / by_month[day], 2) if by_month.get(day) else None
    ago_day = f'{int(d[:4]) - 1}{d[4:]}'
    o_ago = dict(openings).get(ago_day)
    out = {'month': _month(d), 'openings_k': round(openings[-1][1]), 'per_unemployed': ratio(d, openings[-1][1]),
           'per_unemployed_year_ago': ratio(ago_day, o_ago) if o_ago else None}
    q = dict(quits or [])
    if q.get(d) is not None:
        out.update(quits_rate=q[d], quits_rate_year_ago=q.get(ago_day))
    return out


def judge(sahm: tuple | None, initial: dict | None, cont: dict | None, j: dict | None) -> list[str]:
    """The labor market in words, by rule."""
    out = []
    if sahm:
        d, v = sahm
        state = ('triggered: every reading this high since 1970 came with a recession' if v >= SAHM_TRIGGER else
                 'rising toward its 0.50 trigger' if v >= SAHM_WATCH else 'no recession signal (triggers at 0.50)')
        out.append(f"Sahm rule {v:.2f} ({_month(d)}): {state}")
    if initial and cont and initial.get('change_y_y_pct') is not None and cont.get('change_y_y_pct') is not None:
        i, c = initial['change_y_y_pct'], cont['change_y_y_pct']
        word = ('layoffs rising' if i >= CLAIMS_UP else
                'low firing but slow hiring: the jobless take longer to find work' if c >= CLAIMS_UP else
                'improving: fewer layoffs and the jobless finding work' if i <= -CLAIMS_UP and c <= -CLAIMS_UP else 'steady')
        out.append(f"Claims (4-week averages, week ending {initial['week_ending']}): initial {initial['avg4_k']:.0f}k "
                   f"({i:+.1f}% on a year ago), continuing {cont['avg4_k'] / 1000:.2f}m ({c:+.1f}%); {word}")
    if j and j.get('per_unemployed') is not None:
        r = j['per_unemployed']
        state = 'tight' if r >= TIGHT else 'balanced' if r >= SLACK else 'slack: more jobless than openings'
        line = f"Openings per unemployed {r:.2f} ({j['month']}"
        line += f", {j['per_unemployed_year_ago']:.2f} a year earlier)" if j.get('per_unemployed_year_ago') else ')'
        line += f": {state}"
        if j.get('quits_rate') is not None:
            line += f"; quits rate {j['quits_rate']:.1f}%"
            if j.get('quits_rate_year_ago') is not None:
                line += f" (from {j['quits_rate_year_ago']:.1f}%)"
        out.append(line)
    return out


def read(fetch=None) -> dict:
    """GET /api/labor: the Sahm rule, claims and JOLTS with the read in words (cached unless ``fetch`` is given)."""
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
        sahm = rows['sahm'][-1] if rows['sahm'] else None
        initial, cont = claims(rows['initial_claims']), claims(rows['continuing_claims'])
        j = jolts(rows['openings'], rows['unemployed'], rows['quits_rate'])
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status,
                'sahm': {'month': _month(sahm[0]), 'value': sahm[1]} if sahm else None,
                'claims': {'initial': initial, 'continuing': cont}, 'jolts': j,
                'read': judge(sahm, initial, cont, j),
                'note': 'Claims are weekly (thousands); JOLTS and the Sahm rule are monthly, dated by the month described.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('labor')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['labor'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """The labor market in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
