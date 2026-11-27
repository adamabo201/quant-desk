"""Where EIA's weekly retail gasoline price is heading: a nowcast of the next two Monday surveys from wholesale moves,
so a gas forecast has an anchor between surveys (AAA's daily average returns nothing to the containers).

The pump follows wholesale with a lag: about 40% of a week's spot move shows up in that Monday's survey and another 30%
over the next three. ``fit`` estimates that by least squares on weekly data since 2015 (EIA via FRED, tier 1):

    retail change = b0..b3 x the last four weeks' spot changes + b4 x (last week's retail minus spot) + c

where a week's spot is the mean of the New York Harbor and Gulf Coast conventional gasoline spot prices over the seven
days before the survey. It is fitted on the first 70% of weeks and scored on the rest, against "no change": the
holdout's mean absolute error, one and two surveys ahead, is served beside the nowcast (``fit``) so a reader can see
how much to trust it.

EIA publishes daily spot once a week, so it runs days behind. ``extend`` carries spot forward to today with the NYMEX
RBOB futures contract that is front month now (the same contract on both dates, so a roll never shows up as a move).
For the survey after next, spot is held at its latest level. Each projection carries ``band_80``, the holdout's 10th
to 90th percentile misses around it, and ``chance(n, strike)`` (``python -m lab.macro.pump --above 4.30``) reads the same
misses as the probability that a survey lands above a strike. Descriptive only: no order input.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

import numpy as np

from lab.macro import fuel

START = '2015-01-01'
RETAIL, SPOTS = 'GASREGW', ('DGASNYH', 'DGASUSGULF')
LAGS = 4
TRAIN = 0.7
MONTHS = dict(zip(('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'), 'FGHJKMNQUVXZ'))
SOURCE = 'Desk model on EIA retail and spot (via FRED) and NYMEX RBOB (via Yahoo Finance)'
TTL, FAIL_TTL = 3600, 300
_CACHE: dict = {}
_LOCK = threading.Lock()


def spot_daily(nyh: list[tuple[str, float]], gulf: list[tuple[str, float]]) -> dict[date, float]:
    """The mean of the two spot prices on each day both printed."""
    g = dict(gulf)
    return {date.fromisoformat(d): (v + g[d]) / 2 for d, v in nyh if d in g}


def week_spot(spot: dict[date, float], monday: date) -> float | None:
    """Spot's mean over the seven days before a Monday survey (None when none printed)."""
    v = [spot[d] for k in range(1, 8) if (d := monday - timedelta(days=k)) in spot]
    return sum(v) / len(v) if v else None


def weeks(retail: list[tuple[str, float]], spot: dict[date, float]) -> list[tuple[date, float, float]]:
    """[(survey Monday, retail, that week's spot)] for every survey with spot behind it."""
    out = []
    for d, v in retail:
        m = date.fromisoformat(d)
        if (s := week_spot(spot, m)) is not None:
            out.append((m, v, s))
    return out


def _x(r: list[float], s: list[float], i: int) -> list[float]:
    return [s[i - k] - s[i - k - 1] for k in range(LAGS)] + [r[i - 1] - s[i - 1], 1.0]


def project(r: list[float], s: list[float], future: list[float], coef) -> list[float]:
    """Retail for the next ``len(future)`` surveys, given known retail ``r`` and spot ``s`` (one per survey) and each
    future survey's spot."""
    r, s = list(r), list(s)
    for f in future:
        s.append(f)
        r.append(r[-1] + float(np.dot(_x(r, s, len(s) - 1), coef)))
    return r[len(r) - len(future):]


def fit(rows: list[tuple[date, float, float]], spot: dict[date, float]) -> dict | None:
    """Least squares on the first ``TRAIN`` share of ``rows``, scored on the rest one and two surveys ahead (the second
    with spot held at its last daily print before the first survey, as live)."""
    r, s = [v for _, v, _ in rows], [x for *_, x in rows]
    idx = list(range(LAGS + 1, len(rows)))
    if len(idx) < 100:
        return None
    X, Y = np.array([_x(r, s, i) for i in idx]), np.array([r[i] - r[i - 1] for i in idx])
    cut = int(len(idx) * TRAIN)
    coef = np.linalg.lstsq(X[:cut], Y[:cut], rcond=None)[0]
    one, two, flat1, flat2 = [], [], [], []  # signed misses (actual minus projected), then no change's
    for i in idx[cut:-1]:
        last = max((d for d in spot if d < rows[i][0]), default=None)
        p1, p2 = project(r[:i], s[:i], [s[i], spot[last]], coef)
        one.append(r[i] - p1)
        two.append(r[i + 1] - p2)
        flat1.append(abs(r[i - 1] - r[i]))
        flat2.append(abs(r[i - 1] - r[i + 1]))
    mae = lambda e: round(float(np.mean(np.abs(e))), 4)
    return {'coef': [round(float(c), 4) for c in coef], 'weeks': len(idx), 'holdout_from': rows[idx[cut]][0].isoformat(),
            'mae_1w': mae(one), 'mae_2w': mae(two), 'no_change_mae_1w': mae(flat1), 'no_change_mae_2w': mae(flat2),
            'errors': [sorted(round(e, 4) for e in one), sorted(round(e, 4) for e in two)]}


def chance(n: dict, strike: float) -> list[float | None]:
    """For each projected survey, the share of the holdout's misses that would have put it above ``strike``: the
    nowcast as a probability to set beside a market's (EIA's survey, not AAA's)."""
    if n.get('status') != 'ok':
        return [None for _ in n.get('next') or []]
    return [round(sum(x['value'] + e > strike for e in errs) / len(errs), 3) for x, errs in zip(n['next'], n['errors'])]


def contract(short_name: str | None) -> str | None:
    """Yahoo's contract symbol for a front-month name: 'RBOB Gasoline Dec 26' is 'RBZ26.NYM'."""
    m = re.search(r'\b([A-Z][a-z]{2}) (\d{2})$', short_name or '')
    return f'RB{MONTHS[m[1]]}{m[2]}.NYM' if m and m[1] in MONTHS else None


def extend(spot: dict[date, float], bars: list[tuple[date, float]]) -> dict[date, float]:
    """``spot`` carried past its last print with one futures contract's daily ``bars``: each later day is the last spot
    plus the contract's move since that day. Unchanged when the contract has no bar on spot's last day."""
    last = max(spot)
    base = dict(bars).get(last)
    if base is None:
        return dict(spot)
    return {**spot, **{d: spot[last] + v - base for d, v in bars if d > last}}


def _bars(chart: dict) -> list[tuple[date, float]]:
    res = chart['chart']['result'][0]
    off = timedelta(seconds=res['meta'].get('gmtoffset') or 0)
    closes = res['indicators']['quote'][0]['close']
    return [((datetime.fromtimestamp(t, timezone.utc) + off).date(), c) for t, c in zip(res['timestamp'], closes)
            if c is not None]


def nowcast(retail, nyh, gulf, quote=None) -> dict:
    """The next two surveys' projected retail price, the fit's holdout scores and the inputs' dates."""
    spot = spot_daily(nyh, gulf)
    rows = weeks(retail, spot)
    f = fit(rows, spot)
    if not f or not rows:
        return {'status': 'missing', 'source': SOURCE, 'tier': 2}
    futures = None
    if quote:
        try:
            name = fuel.front(quote('RB=F'))['contract']
            if symbol := contract(name):
                bars = _bars(quote(symbol))
                spot, futures = extend(spot, bars), {'contract': name, 'symbol': symbol, 'through': bars[-1][0].isoformat()}
        except Exception:  # futures unreadable: EIA spot alone, said so below
            futures = None
    last_retail = date.fromisoformat(retail[-1][0])
    known = [x for x in rows if x[0] <= last_retail]
    targets = [last_retail + timedelta(days=7), last_retail + timedelta(days=14)]
    latest = spot[max(spot)]
    future = [week_spot(spot, t) or latest for t in targets]  # a week with no print yet holds spot at its latest
    p = project([v for _, v, _ in known], [x for *_, x in known], future, f['coef'])
    return {'status': 'ok', 'source': SOURCE, 'tier': 2, 'unit': '$/gal',
            'last': {'date': retail[-1][0], 'value': round(retail[-1][1], 3)},
            'next': [{'date': t.isoformat(), 'value': round(v, 3), 'change': round(v - retail[-1][1], 3),
                      'band_80': [round(v + float(np.quantile(e, 0.1)), 3), round(v + float(np.quantile(e, 0.9)), 3)]}
                     for t, v, e in zip(targets, p, f['errors'])],
            'spot_through': max(spot).isoformat(), 'eia_spot_through': max(spot_daily(nyh, gulf)).isoformat(),
            'futures': futures, 'fit': {k: v for k, v in f.items() if k not in ('coef', 'errors')},
            'coef': f['coef'], 'errors': f['errors'],
            'note': 'EIA\'s Monday survey, not AAA\'s daily average (usually a few cents apart). The second survey holds '
                    'spot at its latest level.'}


def read(fetch=None, quote=None) -> dict:
    """The nowcast from live FRED and Yahoo reads, cached an hour (a failed read five minutes); ``fetch(series_id,
    start)`` and ``quote(symbol)`` replace them in tests."""
    cached = fetch is None
    if cached:
        with _LOCK:
            hit = _CACHE.get('pump')
            if hit and time.time() - hit[0] < TTL:
                return hit[1]
    fetch, quote = fetch or fuel._get, quote or (fuel._quote if cached else None)
    try:
        value = nowcast(*(fuel.parse(fetch(sid, START)) for sid in (RETAIL, *SPOTS)), quote=quote)
    except Exception as e:
        value = {'status': 'error', 'error': type(e).__name__, 'source': SOURCE, 'tier': 2}
    value['at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    if cached:
        with _LOCK:
            _CACHE['pump'] = (time.time() - (0 if value['status'] == 'ok' else TTL - FAIL_TTL), value)
    return value


def text(n: dict) -> str:
    """One line: 'EIA retail regular nowcast: Oct 26 $4.21 (-0.07), Nov 2 $4.18 (...); last $4.284 on Oct 19 ...'."""
    if n.get('status') != 'ok':
        return f"EIA retail gasoline nowcast: unavailable ({n.get('status')})"
    nxt = ', '.join(f"{datetime.fromisoformat(x['date']):%b %-d} ${x['value']:.3f} ({x['change']:+.3f}; 80% "
                    f"${x['band_80'][0]:.2f}-{x['band_80'][1]:.2f})" for x in n['next'])
    f = n['fit']
    fut = f", {n['futures']['contract']} futures through {n['futures']['through']}" if n.get('futures') else ''
    return (f"EIA retail regular nowcast: {nxt}; last ${n['last']['value']:.3f} on {n['last']['date']}. Spot through "
            f"{n['eia_spot_through']}{fut}. Holdout error since {f['holdout_from']}: {f['mae_1w']:.3f} one survey "
            f"ahead (no change {f['no_change_mae_1w']:.3f}), {f['mae_2w']:.3f} two ahead ({f['no_change_mae_2w']:.3f}).")


if __name__ == '__main__':
    import sys
    n = read()
    print(text(n))
    if '--above' in sys.argv:
        strike = float(sys.argv[sys.argv.index('--above') + 1])
        for x, p in zip(n.get('next') or [], chance(n, strike)):
            print(f"P(EIA survey {x['date']} > ${strike:.3f}) = {p:.0%} on the holdout's misses")
