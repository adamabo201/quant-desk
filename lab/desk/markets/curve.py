"""The U.S. Treasury curve as a trading view (``/api/markets/curve``).

Source: the Federal Reserve Board's H.15 constant-maturity Treasury yields (Treasury's own par curve, republished
daily), TIPS real yields and breakevens, read keyless from FRED (``lab.data.loaders.fred``, cached ``MAX_AGE_HOURS``, served
stale offline). Tier 1. H.15 prints the previous business day's curve around 16:15 ET, so ``as_of`` is a date and the
board says how many days old it is (``lag_days``); a series older than ``STALE_DAYS`` reads ``stale``.

Served:

* ``curve``: today's yields 1m..30y and the same tenors one week, one month and one year ago (the last print on or
  before that date), with the changes in basis points;
* ``spreads``: 2s10s, 3m10y and 5s30s in bp as daily series over ``HISTORY_DAYS`` (five years), each with its
  percentile in that window, its 1-week and 1-month change and every inversion period (``start``, ``end`` or None
  while inverted, ``days``, the deepest point) and the last sign change (``last_cross``);
* ``regime``: over one week and one month, bull or bear steepener or flattener (or a parallel move, or unchanged),
  from the 2-year and 10-year changes (``classify``);
* ``real`` and ``breakevens``: 5y/10y/30y TIPS yields and 5y/10y breakevens plus the 5y5y forward.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from lab.desk.markets import stats

TENORS = (  # (label, FRED id, years)
    ('1m', 'DGS1MO', 1 / 12), ('3m', 'DGS3MO', 0.25), ('6m', 'DGS6MO', 0.5), ('1y', 'DGS1', 1.0), ('2y', 'DGS2', 2.0),
    ('3y', 'DGS3', 3.0), ('5y', 'DGS5', 5.0), ('7y', 'DGS7', 7.0), ('10y', 'DGS10', 10.0), ('20y', 'DGS20', 20.0),
    ('30y', 'DGS30', 30.0))
REAL = (('5y', 'DFII5'), ('10y', 'DFII10'), ('30y', 'DFII30'))
BREAKEVENS = (('5y', 'T5YIE'), ('10y', 'T10YIE'), ('5y5y', 'T5YIFR'))
SPREADS = (  # key, name, long leg, short leg
    ('2s10s', '2s10s (10y minus 2y)', 'DGS10', 'DGS2'),
    ('3m10y', '3m10y (10y minus 3m)', 'DGS10', 'DGS3MO'),
    ('5s30s', '5s30s (30y minus 5y)', 'DGS30', 'DGS5'))
AGO = (('w1', 7), ('m1', 30), ('y1', 365))  # comparison curves: calendar days back
HISTORY_DAYS = 1826  # five years of spread history
WEEK, MONTH = 5, 21  # observations
SHAPE_BP = 3   # a slope change under this is no change of shape
LEVEL_BP = 3   # a level change under this is no move
STALE_DAYS = 5
SOURCE = {'key': 'fred_h15', 'name': 'Federal Reserve H.15 / U.S. Treasury constant-maturity yields, via FRED',
          'tier': 1, 'url': 'https://fred.stlouisfed.org/series/{}'}


def ids() -> list[str]:
    return [i for _, i, _ in TENORS] + [i for _, i in REAL] + [i for _, i in BREAKEVENS]


def fetch_all(fetch=None) -> tuple[dict, dict]:
    """``({FRED id: Series}, {FRED id: error text})``; each id fails on its own."""
    if fetch is None:
        from lab.data import loaders as data

        def fetch(sid):
            return stats.from_pandas(data.fred(sid, snapshot=False))
    out, errors = {}, {}
    for sid in ids():
        try:
            out[sid] = fetch(sid)
        except Exception as e:  # noqa: BLE001
            errors[sid] = f'{type(e).__name__}: {str(e)[:120]}'
    return out, errors


def bp(x: float | None) -> int | None:
    return None if x is None else round(x * 100)


def classify(d2: float | None, d10: float | None) -> dict:
    """The curve's move from the 2y and 10y changes (bp): a slope change of ``SHAPE_BP`` or more is a steepener or
    flattener, bull when the leg that moved more fell, bear when it rose; else a parallel rise or fall (``LEVEL_BP``),
    else unchanged."""
    if d2 is None or d10 is None:
        return {'label': None, 'd2y_bp': d2, 'd10y_bp': d10, 'dslope_bp': None}
    slope = d10 - d2
    if abs(slope) >= SHAPE_BP:
        lead = d2 if abs(d2) >= abs(d10) else d10
        label = f"{'bull' if lead < 0 else 'bear'} {'steepener' if slope > 0 else 'flattener'}"
    elif abs((d2 + d10) / 2) >= LEVEL_BP:
        label = 'parallel rise' if d2 + d10 > 0 else 'parallel fall'
    else:
        label = 'unchanged'
    return {'label': label, 'd2y_bp': d2, 'd10y_bp': d10, 'dslope_bp': slope}


def months(two: stats.Series, ten: stats.Series, n: int = 24) -> list[dict]:
    """The curve's move in each of the last ``n`` calendar months (month-end against the month-end before it)."""
    ends: dict[str, tuple[float, float]] = {}
    for d, a, b in stats.align(two, ten):
        ends[d[:7]] = (a, b)
    keys = sorted(ends)
    out = []
    for prev, cur in zip(keys, keys[1:]):
        (a0, b0), (a1, b1) = ends[prev], ends[cur]
        out.append({'month': cur, **classify(round((a1 - a0) * 100, 1), round((b1 - b0) * 100, 1))})
    return out[-n:]


def inversions(series: stats.Series) -> list[dict]:
    """Every run of negative values: ``{start, end, days, min_bp, min_at}``; ``end`` is None while it lasts, else the
    last inverted observation."""
    out, cur = [], None
    for d, v in series:
        if v < 0:
            if cur is None:
                cur = {'start': d, 'end': d, 'obs': 0, 'min_bp': v, 'min_at': d}
            cur['end'], cur['obs'] = d, cur['obs'] + 1
            if v < cur['min_bp']:
                cur['min_bp'], cur['min_at'] = v, d
        elif cur is not None:
            out.append(cur)
            cur = None
    if cur is not None:
        cur['end'] = None
        out.append(cur)
    for r in out:
        last = r['end'] or series[-1][0]
        r['days'] = (date.fromisoformat(last) - date.fromisoformat(r['start'])).days + 1
    return out


def spread(key: str, name: str, long: stats.Series, short: stats.Series, since: str) -> dict:
    rows = [(d, round((a - b) * 100, 1)) for d, a, b in stats.align(long, short) if d >= since]
    vals = [v for _, v in rows]
    if not rows:
        return {'key': key, 'name': name, 'status': 'missing', 'series': [], 'inversions': []}
    inv = inversions(rows)
    cross = next((rows[i][0] for i in range(len(rows) - 1, 0, -1) if (rows[i][1] < 0) != (rows[i - 1][1] < 0)), None)
    return {'key': key, 'name': name, 'status': 'ok', 'unit': 'bp', 'now_bp': vals[-1], 'as_of': rows[-1][0],
            'chg_1w_bp': stats.change(vals, WEEK), 'chg_1m_bp': stats.change(vals, MONTH),
            'pct_2y': stats.percentile(vals, len(vals)), 'inverted': vals[-1] < 0,
            'inverted_since': inv[-1]['start'] if inv and inv[-1]['end'] is None else None,
            'last_cross': cross, 'inversions': inv, 'series': [[d, v] for d, v in rows]}


def _move(series: stats.Series, n: int) -> float | None:
    vals = [v for _, v in series]
    c = stats.change(vals, n)
    return None if c is None else round(c * 100, 1)


def _level(pairs, raw: dict, today: date) -> dict:
    out = {}
    for label, sid in pairs:
        s = raw.get(sid) or []
        if not s:
            out[label] = {'id': sid, 'status': 'missing'}
            continue
        d, v = s[-1]
        out[label] = {'id': sid, 'value': v, 'as_of': d, 'chg_1w_bp': _move(s, WEEK), 'chg_1m_bp': _move(s, MONTH),
                      'status': 'stale' if stats.age_days(d, today) > STALE_DAYS else 'ok', 'spark': stats.spark(s, 90)}
    return out


def compute(raw: dict, errors: dict | None = None, today: date | None = None) -> dict:
    """The board from ``{FRED id: Series}`` (pure; ``build`` fetches)."""
    today = today or datetime.now(timezone.utc).date()
    errors = dict(errors or {})
    ten = raw.get('DGS10') or []
    if not ten:
        raise ValueError('no 10-year yield: the curve cannot be dated')
    now_day = ten[-1][0]
    points, stale = [], []
    for label, sid, years in TENORS:
        s = raw.get(sid) or []
        now = stats.at_or_before(s, now_day)
        row = {'tenor': label, 'years': round(years, 4), 'id': sid,
               'now': now[1] if now else None, 'as_of': now[0] if now else None}
        if now and stats.age_days(now[0], today) > STALE_DAYS:
            stale.append(sid)
        prev = [x for x in s if now and x[0] < now[0]][-1:]
        row['chg_d1_bp'] = bp(now[1] - prev[0][1]) if (now and prev) else None
        for key, back in AGO:
            hit = stats.at_or_before(s, stats.days_before(now_day, back))
            row[key] = hit[1] if hit else None
            row[f'{key}_as_of'] = hit[0] if hit else None
            row[f'chg_{key}_bp'] = bp(row['now'] - hit[1]) if (now and hit) else None
        points.append(row)
    since = stats.days_before(now_day, HISTORY_DAYS)
    spreads = {k: spread(k, n, raw.get(a) or [], raw.get(b) or [], since) for k, n, a, b in SPREADS}
    two = raw.get('DGS2') or []
    regime = {k: classify(_move(two, n), _move(ten, n)) for k, n in (('w1', WEEK), ('m1', MONTH))}
    lag = stats.age_days(now_day, today)
    monthly = months(two, ten)
    return {'as_of': now_day, 'last_print': now_day, 'lag_days': lag,
            'status': 'stale' if lag > STALE_DAYS else 'ok', 'stale_series': stale,
            'curve': {'date': now_day, 'points': points,
                      'dates': {k: stats.days_before(now_day, back) for k, back in AGO}},
            'spreads': spreads, 'regime': regime, 'monthly': monthly,
            'real': _level(REAL, raw, today), 'breakevens': _level(BREAKEVENS, raw, today),
            'errors': errors, 'source': SOURCE, 'units': {'yield': '%', 'spread': 'bp', 'change': 'bp'}}


def build(fetch=None) -> dict:
    raw, errors = fetch_all(fetch)
    return compute(raw, errors)
