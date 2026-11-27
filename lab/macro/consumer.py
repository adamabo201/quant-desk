"""Housing and the household (free, official, tier 1: Census permits, starts and real retail sales, Freddie Mac's
mortgage rate, BEA's saving rate, the Fed's card delinquency rate and Michigan sentiment, all through FRED's keyless
CSV), so a growth or recession read can say whether the consumer is spending, saving or stretched instead of quoting
one retail-sales print:

* ``housing``: building permits and starts (3-month averages against the same months a year ago; permits lead starts)
  and the 30-year mortgage rate against a year ago;
* ``spending``: real (inflation-adjusted) retail sales, 3-month average against a year ago;
* ``cushion``: the personal saving rate and the credit card delinquency rate, each against a year ago;
* ``sentiment``: the University of Michigan's consumer sentiment against a year ago.

``read()`` serves them with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/consumer`` serves it and ``python -m lab.macro.consumer`` prints it. Descriptive only: no order input.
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
    'permits': ('PERMIT', 'Building permits', 'Census'),
    'starts': ('HOUST', 'Housing starts', 'Census'),
    'mortgage': ('MORTGAGE30US', '30-year mortgage rate', 'Freddie Mac'),
    'real_retail': ('RRSFS', 'Real retail sales', 'Census'),
    'saving': ('PSAVERT', 'Personal saving rate', 'BEA'),
    'card_delinquency': ('DRCCLACBS', 'Credit card delinquency rate', 'Federal Reserve'),
    'sentiment': ('UMCSENT', 'Consumer sentiment (Michigan)', 'University of Michigan'),
}
HOUSING_MOVE = 10.0      # % y/y in permits that counts as expanding or contracting
SOFT = 1.0               # % y/y real retail sales below which spending is soft
THIN = 4.0               # % saving rate at or below which the cushion is thin
DELINQ_UP = 0.3          # pp y/y rise in card delinquencies that counts as rising
GLOOM, UPBEAT = 60.0, 85.0
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _month(d: str) -> str:
    return datetime.strptime(d[:7], '%Y-%m').strftime('%b %Y')


def _quarter(d: str) -> str:
    return f"Q{(int(d[5:7]) - 1) // 3 + 1} {d[:4]}"


def _year_ago(rows: list[tuple[str, float]]) -> float | None:
    """The value on the same date a year before the latest (monthly and quarterly series)."""
    d = rows[-1][0]
    return dict(rows).get(f'{int(d[:4]) - 1}{d[4:]}')


def yoy3(rows: list[tuple[str, float]]) -> dict | None:
    """A monthly series' latest month, its 3-month average and that average's % change on the same months a year ago."""
    if len(rows) < 3:
        return None
    by = dict(rows)
    now = [v for _, v in rows[-3:]]
    ago = [by.get(f'{int(d[:4]) - 1}{d[4:]}') for d, _ in rows[-3:]]
    out = {'month': _month(rows[-1][0]), 'latest': rows[-1][1], 'avg3': round(sum(now) / 3, 1)}
    if all(a for a in ago):
        out['change_y_y_pct'] = round(100 * (sum(now) / sum(ago) - 1), 1)
    return out


def level(rows: list[tuple[str, float]], label=_month, weekly=False) -> dict | None:
    """The latest value and the value a year earlier (52 weeks for a weekly series)."""
    if not rows:
        return None
    ago = (rows[-53][1] if len(rows) >= 53 else None) if weekly else _year_ago(rows)
    return {'period': rows[-1][0] if weekly else label(rows[-1][0]), 'value': rows[-1][1], 'year_ago': ago}


def judge(permits: dict | None, starts: dict | None, mortgage: dict | None, retail: dict | None, saving: dict | None,
          delinq: dict | None, mich: dict | None) -> list[str]:
    """Housing and the household in words, by rule."""
    out = []
    ago = lambda x, fmt: f", {fmt.format(x['year_ago'])} a year ago" if x.get('year_ago') is not None else ''
    if permits and permits.get('change_y_y_pct') is not None:
        p = permits['change_y_y_pct']
        word = ('contracting (permits lead starts)' if p <= -HOUSING_MOVE else
                'expanding (permits lead starts)' if p >= HOUSING_MOVE else 'flat')
        line = f"Housing ({permits['month']}): permits {permits['avg3']:,.0f}k at an annual rate (3-month average, {p:+.1f}% on a year ago)"
        if starts and starts.get('change_y_y_pct') is not None:
            line += f", starts {starts['avg3']:,.0f}k ({starts['change_y_y_pct']:+.1f}%)"
        line += f"; {word}"
        if mortgage:
            line += f"; 30-year mortgage {mortgage['value']:.2f}%{ago(mortgage, '{:.2f}%')}"
        out.append(line)
    if retail and retail.get('change_y_y_pct') is not None:
        r = retail['change_y_y_pct']
        word = 'shrinking' if r < 0 else 'soft' if r < SOFT else 'growing'
        out.append(f"Real retail sales ({retail['month']}): 3-month average {r:+.1f}% on a year ago; real spending {word}")
    parts = []
    if saving:
        s = f"saving rate {saving['value']:.1f}% ({saving['period']}{ago(saving, '{:.1f}%')})"
        parts.append(s + (': a thin cushion' if saving['value'] <= THIN else ''))
    if delinq:
        d = f"card delinquencies {delinq['value']:.2f}% ({delinq['period']}{ago(delinq, '{:.2f}%')})"
        if delinq.get('year_ago') is not None and delinq['value'] - delinq['year_ago'] >= DELINQ_UP:
            d += ': rising'
        parts.append(d)
    if parts:
        out.append('Household cushion: ' + '; '.join(parts))
    if mich:
        v = mich['value']
        word = 'gloomy' if v < GLOOM else 'upbeat' if v >= UPBEAT else 'middling'
        out.append(f"Michigan sentiment {v:.1f} ({mich['period']}{ago(mich, '{:.1f}')}): {word}")
    return out


def read(fetch=None) -> dict:
    """GET /api/consumer: housing, real spending, the household cushion and sentiment with the read in words."""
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
        permits, starts, retail = yoy3(rows['permits']), yoy3(rows['starts']), yoy3(rows['real_retail'])
        mortgage = level(rows['mortgage'], weekly=True)
        saving, mich = level(rows['saving']), level(rows['sentiment'])
        delinq = level(rows['card_delinquency'], label=_quarter)
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status,
                'housing': {'permits': permits, 'starts': starts, 'mortgage': mortgage}, 'spending': retail,
                'cushion': {'saving': saving, 'card_delinquency': delinq}, 'sentiment': mich,
                'read': judge(permits, starts, mortgage, retail, saving, delinq, mich),
                'note': 'Permits and starts are thousands of units at an annual rate; monthly and quarterly series are '
                        'dated by the period described; the mortgage rate is weekly.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('consumer')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['consumer'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """Housing and the household in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
