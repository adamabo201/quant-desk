"""Financial conditions and stress (free, official, tier 1: the Chicago Fed's National Financial Conditions Index and
its adjusted version, and the St. Louis Fed's Financial Stress Index, all weekly through FRED's keyless CSV), so a
risk-off read can say whether money is getting harder to raise across markets instead of pointing at one price:

* ``nfci``: the NFCI (zero is the historical average, above zero tighter than average), its 4-week change and where
  it sits in its past year;
* ``anfci``: the adjusted NFCI (conditions net of the economy: above zero is tighter than the cycle would imply);
* ``stress``: the St. Louis Fed Financial Stress Index (zero is normal stress, above 1 is elevated).

``read()`` serves them with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/conditions`` serves it and ``python -m lab.macro.conditions`` prints it. Descriptive only: no order input.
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
    'nfci': ('NFCI', 'Financial conditions (NFCI)', 'Chicago Fed'),
    'anfci': ('ANFCI', 'Adjusted financial conditions (ANFCI)', 'Chicago Fed'),
    'stress': ('STLFSI4', 'Financial stress (STLFSI)', 'St. Louis Fed'),
}
MONTH, YEAR = 4, 52      # weekly observations
LOOSE = -0.3             # NFCI at or below this is loose
TIGHTENING = 0.1         # NFCI rise over 4 weeks that counts as tightening fast
STRESS_HIGH = 1.0
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def summary(rows: list[tuple[str, float]]) -> dict | None:
    """A weekly index's latest value, its 4-week change and its percentile rank in the past year (0 lowest)."""
    if not rows:
        return None
    v = rows[-1][1]
    out = {'week_ending': rows[-1][0], 'value': round(v, 2)}
    if len(rows) > MONTH:
        out['change_4w'] = round(v - rows[-1 - MONTH][1], 2)
    prior = [x for _, x in rows[-1 - YEAR:-1]]
    if len(prior) >= 25:
        out['rank_1y'] = rank(prior, v)
    return out


def judge(nfci: dict | None, anfci: dict | None, stress: dict | None) -> list[str]:
    """Financial conditions in words, by rule."""
    out = []
    if nfci:
        v = nfci['value']
        state = 'tighter than average' if v > 0 else 'loose' if v <= LOOSE else 'looser than average'
        line = f"Financial conditions (NFCI {v:+.2f}, week ending {nfci['week_ending']}): {state}"
        c = nfci.get('change_4w')
        if c is not None:
            line += f"; {c:+.2f} over 4 weeks" + (': tightening fast' if c >= TIGHTENING else
                                                  ': easing fast' if c <= -TIGHTENING else '')
        if nfci.get('rank_1y') is not None:
            line += f"; tighter than {nfci['rank_1y']}% of the past year"
        if anfci:
            line += (f"; adjusted for the economy {anfci['value']:+.2f} "
                     f"({'tighter' if anfci['value'] > 0 else 'looser'} than the cycle implies)")
        out.append(line)
    if stress:
        v = stress['value']
        state = 'elevated' if v >= STRESS_HIGH else 'above normal' if v > 0 else 'below normal'
        line = f"Financial stress (St. Louis Fed {v:+.2f}, week ending {stress['week_ending']}): {state}"
        if stress.get('change_4w') is not None:
            line += f"; {stress['change_4w']:+.2f} over 4 weeks"
        out.append(line)
    return out


def read(fetch=None) -> dict:
    """GET /api/conditions: the NFCI, adjusted NFCI and the St. Louis stress index with the read in words."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        got, status = {}, {}
        for key, (sid, name, source) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': f'{source} via FRED', 'tier': 1, 'url': FRED_PAGE.format(sid)}
            try:
                rows = parse(fetch(sid))
                got[key] = summary(rows)
                status[key] = {**base, 'status': 'ok' if rows else 'missing', **(got[key] or {}),
                               **({'history': history(rows)} if rows else {})}
            except Exception as e:
                got[key] = None
                status[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status, **got,
                'read': judge(got['nfci'], got['anfci'], got['stress']),
                'note': 'Weekly indexes; zero is average (NFCI) or normal stress (STLFSI); above zero is tighter.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('conditions')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['conditions'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """Financial conditions in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
