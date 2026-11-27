"""Inflation expectations (free, tier 1: market-implied from Treasury breakevens, model-based from the Cleveland Fed,
survey-based from the University of Michigan, all through FRED's keyless CSV), so a CPI or Fed read can say whether
expectations are anchored, and whose expectations moved, instead of "inflation worries":

* ``SERIES``: the 5-year breakeven and the 5-year, 5-year forward rate (the Fed's own gauge of long-run anchoring;
  daily), the Cleveland Fed's 1- and 10-year expected inflation (monthly) and Michigan consumers' year-ahead
  expectation (monthly, published about two weeks into the month after the survey);
* ``read``: by rule, whether the 5y5y is anchored near the Fed's target (breakevens run about 0.3 points above PCE
  inflation: they price CPI), drifting up or slipping, whether near-term expectations sit above the long run (a scare
  the market sees as temporary) and how far consumers sit above markets.

``read()`` serves both (each series read on its own; a failed one reads ``status: 'error'``); ``/api/expectations``
serves it and ``python -m lab.macro.expectations`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.fuel import _get as fred_csv, history, parse, rank
from lab.macro.rates import MONTH, WEEK, YEAR, _bp
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, source, 'daily' or 'monthly')
    'breakeven_5y': ('T5YIE', '5-year breakeven inflation', 'U.S. Treasury', 'daily'),
    'forward_5y5y': ('T5YIFR', '5-year, 5-year forward inflation', 'U.S. Treasury', 'daily'),
    'cleveland_1y': ('EXPINF1YR', 'Cleveland Fed 1-year expected inflation', 'Cleveland Fed', 'monthly'),
    'cleveland_10y': ('EXPINF10YR', 'Cleveland Fed 10-year expected inflation', 'Cleveland Fed', 'monthly'),
    'michigan_1y': ('MICH', 'Michigan consumers, year-ahead inflation', 'University of Michigan', 'monthly'),
}
ANCHOR = (2.0, 2.6)   # the 5y5y band (CPI terms) consistent with 2% PCE inflation
DRIFT_BP = 15         # a month's 5y5y move this large is drift, whatever the level
SCARE_PP = 0.3        # 1-year above 10-year by this much is a near-term scare
GAP_PP = 1.0          # consumers above markets by this much is worth naming
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _month(d: str) -> str:
    return datetime.strptime(d[:7], '%Y-%m').strftime('%b %Y')


def summary(rows: list[tuple[str, float]], freq: str) -> dict | None:
    """The latest value, its changes and its place in the past year (None without rows). Daily: week and month in bp;
    monthly: the month before in points, and the period (the survey month)."""
    if not rows:
        return None
    d, v = rows[-1]
    if freq == 'daily':
        change = lambda n: _bp(v - rows[-1 - n][1]) if len(rows) > n else None
        prior = [x for _, x in rows[-1 - YEAR:-1]]
        out = {'value': round(v, 2), 'date': d, 'change_1w_bp': change(WEEK), 'change_1m_bp': change(MONTH)}
        moves = ', '.join(f"{c:+d}bp on the {w}" for c, w in ((out['change_1w_bp'], 'week'), (out['change_1m_bp'], 'month'))
                          if c is not None)
        out['text'] = f"{v:.2f}%" + (f" ({moves})" if moves else '')
    else:
        prev = rows[-2][1] if len(rows) >= 2 else None
        prior = [x for _, x in rows[-13:-1]]
        out = {'value': round(v, 2), 'date': d, 'period': _month(d), 'previous': round(prev, 2) if prev is not None else None}
        out['text'] = f"{v:.2f}% in {out['period']}" + (f" (from {prev:.2f}%)" if prev is not None else '')
    out['rank_1y'] = rank(prior, v)
    return out


def judge(s: dict) -> list[str]:
    """Expectations in words, by rule (``s``: each ok key's ``summary``)."""
    out = []
    f = s.get('forward_5y5y')
    if f:
        lo, hi = ANCHOR
        m = f.get('change_1m_bp')
        state = ('above the band consistent with the Fed\'s 2% target: long-run anchoring in question' if f['value'] > hi else
                 'below the band consistent with the Fed\'s 2% target' if f['value'] < lo else 'anchored near the Fed\'s target')
        if m is not None and abs(m) >= DRIFT_BP:
            state += f", but {'drifting up' if m > 0 else 'slipping'} ({m:+d}bp on the month)"
        out.append(f"Long-run: 5y5y forward {f['value']:.2f}%, {state}")
    one, ten = s.get('cleveland_1y'), s.get('cleveland_10y')
    if one and ten:
        gap = round(one['value'] - ten['value'], 2)
        shape = ('near-term above the long run: a scare markets see as temporary' if gap >= SCARE_PP else
                 'near-term below the long run: disinflation expected' if gap <= -SCARE_PP else 'near-term and long run alike')
        moved = f" (from {one['previous']:.2f}%)" if one.get('previous') is not None else ''
        out.append(f"Term: Cleveland Fed 1-year {one['value']:.2f}%{moved} vs 10-year {ten['value']:.2f}% ({one['period']}), {shape}")
    mich, be = s.get('michigan_1y'), s.get('breakeven_5y')
    if mich:
        line = f"Consumers: Michigan year-ahead {mich['value']:.1f}% ({mich['period']}"
        line += f", from {mich['previous']:.1f}%)" if mich.get('previous') is not None else ')'
        if be and mich['value'] - be['value'] >= GAP_PP:
            line += f", {mich['value'] - be['value']:.1f} points above the 5-year breakeven: households feel it more than markets price it"
        out.append(line)
    return out


def read(fetch=None) -> dict:
    """GET /api/expectations: every ``SERIES`` and the read in words (cached unless ``fetch`` is given)."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        series = {}
        for key, (sid, name, source, freq) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': f'{source} via FRED', 'tier': 1, 'frequency': freq,
                    'url': FRED_PAGE.format(sid)}
            try:
                rows = parse(fetch(sid))
                s = summary(rows, freq)
                series[key] = {**base, 'status': 'ok', **s, 'history': history(rows)} if s else {**base, 'status': 'missing'}
            except Exception as e:
                series[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        ok = {k: v for k, v in series.items() if v['status'] == 'ok'}
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': series, 'read': judge(ok),
                'note': 'Breakevens price CPI (about 0.3 points above PCE). Monthly series are dated by the survey month.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('expectations')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['expectations'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """The read and the levels, in words, for the brief."""
    r = r or {}
    levels = [f"{s['name']} {s['text']}" for s in (r.get('series') or {}).values() if s.get('status') == 'ok']
    return list(r.get('read') or []) + levels


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
