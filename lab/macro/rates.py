"""Rates and credit (free, official, tier 1: the Treasury's daily curve and the ICE BofA spreads through FRED's
keyless CSV), so a rates read says where yields and spreads are, how far they moved and what kind of move it was,
instead of a single "yields rose":

* ``SERIES``: the 3-month bill, 2-, 10- and 30-year Treasury yields, the 2s10s and 3m10y curves, the 10-year real yield
  (TIPS) and breakeven inflation, and the high-yield and investment-grade option-adjusted spreads, each with its latest
  value (%), its change over a week (5 sessions) and a month (21), in basis points, and where it sits in its past year;
* ``read``: the move in words, by rule: the curve's shape and the kind of move (a bull or bear steepener or flattener,
  from the 2- and 10-year changes on the same dates), what drove the 10-year (real yields or breakevens, on the same
  dates) and whether credit is tight, wide or widening.

``read()`` serves both (each series read on its own; a failed one reads ``status: 'error'``); ``/api/rates`` serves it
and ``python -m lab.macro.rates`` prints it. Descriptive only: no order input.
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
    'bill_3m': ('DGS3MO', '3-month bill', 'U.S. Treasury'),
    'two_year': ('DGS2', '2-year Treasury', 'U.S. Treasury'),
    'ten_year': ('DGS10', '10-year Treasury', 'U.S. Treasury'),
    'thirty_year': ('DGS30', '30-year Treasury', 'U.S. Treasury'),
    'curve_2s10s': ('T10Y2Y', '2s10s curve', 'U.S. Treasury'),
    'curve_3m10y': ('T10Y3M', '3m10y curve', 'U.S. Treasury'),
    'real_10y': ('DFII10', '10-year real yield (TIPS)', 'U.S. Treasury'),
    'breakeven_10y': ('T10YIE', '10-year breakeven inflation', 'U.S. Treasury'),
    'hy_oas': ('BAMLH0A0HYM2', 'High-yield spread (OAS)', 'ICE BofA'),
    'ig_oas': ('BAMLC0A0CM', 'Investment-grade spread (OAS)', 'ICE BofA'),
}
WEEK, MONTH, YEAR = 5, 21, 252  # sessions
SHAPE_BP = 3     # a curve move under this, in a week, is no change of shape
DRIVER_BP = 3    # a 10-year move under this, in a week, has no driver worth naming
TIGHT, WIDE, WIDENING_BP = 20, 80, 25  # credit: year percentiles, and a week's widening that counts as fast
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _bp(x: float) -> int:
    return round(x * 100)


def summary(rows: list[tuple[str, float]]) -> dict | None:
    """The latest value, its week and month changes in basis points and its place in the past year (None without
    rows). ``rank_1y``: the share of the past year's sessions it is above, 0 to 100."""
    if not rows:
        return None
    d, v = rows[-1]
    change = lambda n: _bp(v - rows[-1 - n][1]) if len(rows) > n else None
    prior = [x for _, x in rows[-1 - YEAR:-1]]
    out = {'value': round(v, 2), 'date': d, 'change_1w_bp': change(WEEK), 'change_1m_bp': change(MONTH),
           'rank_1y': rank(prior, v),
           'low_1y': min(prior + [v]), 'high_1y': max(prior + [v])}
    moves = ', '.join(f"{c:+d}bp on the {w}" for c, w in ((out['change_1w_bp'], 'week'), (out['change_1m_bp'], 'month'))
                      if c is not None)
    out['text'] = f"{v:.2f}%" + (f" ({moves})" if moves else '') + (
        f", above {out['rank_1y']}% of its past year" if out['rank_1y'] is not None else '')
    return out


def _at(rows: list[tuple[str, float]], day: str) -> float | None:
    """The value on ``day`` or the last session before it."""
    v = None
    for d, x in rows:
        if d > day:
            break
        v = x
    return v


def _week(rows: dict, *keys: str) -> tuple[str, str, dict] | None:
    """Each series' change in basis points over the same week: from the session ``WEEK`` before the latest date they
    all have, to that date (None without enough rows)."""
    if any(len(rows.get(k) or []) <= WEEK for k in keys):
        return None
    end = min(rows[k][-1][0] for k in keys)
    base = [d for d, _ in rows[keys[0]] if d <= end]
    if len(base) <= WEEK:
        return None
    start = base[-1 - WEEK]
    moves = {}
    for k in keys:
        a, b = _at(rows[k], start), _at(rows[k], end)
        if a is None or b is None:
            return None
        moves[k] = _bp(b - a)
    return start, end, moves


def judge(rows: dict, s: dict) -> list[str]:
    """The move in words, by rule (``rows``: each key's [(date, value)]; ``s``: each key's ``summary``)."""
    out = []
    two, ten = s.get('two_year'), s.get('ten_year')
    if two and ten:
        slope = _bp(ten['value'] - two['value'])
        shape = 'inverted' if slope < 0 else 'flat' if slope < 25 else 'positively sloped'
        line = f"Curve: 2s10s {slope:+d}bp, {shape}"
        if (w := _week(rows, 'two_year', 'ten_year')):
            d2, d10 = w[2]['two_year'], w[2]['ten_year']
            turn = d10 - d2
            if abs(turn) < SHAPE_BP:
                line += f"; little change in shape this week (2-year {d2:+d}bp, 10-year {d10:+d}bp)"
            else:
                kind = ('steepener' if turn > 0 else 'flattener')
                lead = 'bull' if (d2 + d10) < 0 else 'bear'
                why = {('bull', 'steepener'): 'the front end rallied most: easing being priced',
                       ('bear', 'steepener'): 'the long end sold off most: term premium, supply or growth',
                       ('bear', 'flattener'): 'the front end sold off most: fewer cuts or more hikes priced',
                       ('bull', 'flattener'): 'the long end rallied most: growth worries or a flight to duration'}
                line += (f"; a {lead} {kind} this week ({turn:+d}bp: 2-year {d2:+d}bp, 10-year {d10:+d}bp), "
                         f"{why[lead, kind]}")
        out.append(line)
    if (w := _week(rows, 'ten_year', 'real_10y', 'breakeven_10y')):
        d10, real, be = w[2]['ten_year'], w[2]['real_10y'], w[2]['breakeven_10y']
        if abs(d10) >= DRIVER_BP:
            led = ('real yields (growth, policy or term premium, not inflation)' if abs(real) >= abs(be)
                   else 'breakevens (inflation expectations)')
            out.append(f"10-year {d10:+d}bp from {w[0]} to {w[1]}: real yields {real:+d}bp, breakevens {be:+d}bp; "
                       f"led by {led}")
    hy = s.get('hy_oas')
    if hy and hy.get('rank_1y') is not None:
        r = hy['rank_1y']
        state = ('at the tight end of its year: lenders relaxed' if r <= TIGHT else
                 'at the wide end of its year: lenders getting careful' if r >= WIDE else 'in the middle of its year')
        wk = hy.get('change_1w_bp')
        fast = f"; widening fast ({wk:+d}bp this week)" if wk is not None and wk >= WIDENING_BP else ''
        out.append(f"Credit: high-yield spread {_bp(hy['value'])}bp, above {r}% of its past year, {state}{fast}")
    return out


def read(fetch=None) -> dict:
    """GET /api/rates: every ``SERIES`` and the read in words (cached unless ``fetch`` is given)."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        series, rows = {}, {}
        for key, (sid, name, source) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': f'{source} via FRED', 'tier': 1, 'url': FRED_PAGE.format(sid)}
            try:
                rows[key] = parse(fetch(sid))
                s = summary(rows[key])
                series[key] = {**base, 'status': 'ok', **s, 'history': history(rows[key])} if s else {**base, 'status': 'missing'}
            except Exception as e:
                series[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        ok = {k: v for k, v in series.items() if v['status'] == 'ok'}
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': series, 'read': judge(rows, ok),
                'note': 'Daily closes; each series on its own latest date. Moves in basis points.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('rates')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['rates'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


BRIEF_KEYS = ('two_year', 'ten_year', 'thirty_year', 'real_10y', 'breakeven_10y', 'hy_oas', 'ig_oas')


def brief_text(r: dict | None) -> list[str]:
    """The read and the key levels, in words, for the brief."""
    r = r or {}
    series = r.get('series') or {}
    levels = [f"{series[k]['name']} {series[k]['text']}" for k in BRIEF_KEYS if (series.get(k) or {}).get('status') == 'ok']
    return list(r.get('read') or []) + levels


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
