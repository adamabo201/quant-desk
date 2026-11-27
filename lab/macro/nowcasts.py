"""The public nowcasts behind the forecaster's macro markets (free, official, tier 1), so a CPI or GDP forecast starts
from the published model instead of a search snippet:

* inflation: the Cleveland Fed's daily inflation nowcast (CPI, core CPI, PCE, core PCE; month-over-month and
  year-over-year, in %) for each month not yet released, with the day of its latest update; and the last released
  month's actual beside the nowcast's final reading before the release (how far off the model was);
* GDP: the Atlanta Fed's GDPNow estimate of real GDP growth (SAAR, %) for the current quarter, read through FRED.

``read()`` serves both, each part on its own (a failed part reads ``status: 'error'``, nothing is raised); ``/api/
nowcasts`` serves it and ``python -m lab.macro.nowcasts`` prints it. The study ``lab/research/studies/kalshi_nowcast.py`` found the
Kalshi price beat these nowcasts on Brier in 7 of 8 tests: they are an anchor to compare with the market, not an edge.
Descriptive only: no order input.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from datetime import date, datetime, timezone

from lab.macro.fuel import parse as parse_csv
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

CLEVELAND = 'https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting/nowcast_{}.json?sc_lang=en'
CLEVELAND_PAGE = 'https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting'
GDPNOW = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id=GDPNOW&cosd=2024-01-01'
GDPNOW_PAGE = 'https://www.atlantafed.org/cqer/research/gdpnow'
MEASURES = {'CPI Inflation': 'cpi', 'Core CPI Inflation': 'core_cpi', 'PCE Inflation': 'pce',
            'Core PCE Inflation': 'core_pce'}
FREQS = {'month': 'mom', 'year': 'yoy'}  # Cleveland's file name: our key
TIMEOUT = 30
TTL = 3 * 3600  # Cleveland updates once a day; GDPNow a few times a month
FAIL_TTL = 900  # a failed read is not retried by every caller for this long (the brief asks on every refresh)
_CACHE: dict = {}
_LOCK = threading.Lock()


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'} if 'clevelandfed' in url else {})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode('utf-8-sig')


def _points(series: dict, y: int, m: int) -> list[tuple[str, float]]:
    """[(ISO date, value)] of one chart series; the tooltip carries 'MM/DD' (a target month's vintages run into the
    months after it, so a month before the target's is next year's)."""
    out = []
    for pt in series.get('data') or []:
        parts = (pt.get('tooltext') or '').split('{br}')
        md = next((p for p in parts if re.fullmatch(r'\d{2}/\d{2}', p)), None)
        try:
            v = float(pt.get('value'))
        except (TypeError, ValueError):
            continue
        if md:
            mm, dd = int(md[:2]), int(md[3:])
            out.append((date(y if mm >= m else y + 1, mm, dd).isoformat(), round(v, 3)))
    return out


def inflation(charts: dict[str, list]) -> dict:
    """``charts``: {'month': [...], 'year': [...]} Cleveland webchart JSON. The pending months' latest nowcasts and the
    last released month's actual against the final nowcast."""
    months: dict[str, dict] = {}
    for freq, key in FREQS.items():
        for chart in charts.get(freq) or []:
            try:
                y, m = map(int, chart['chart']['subcaption'].split('-'))
            except (KeyError, ValueError):
                continue
            rec = months.setdefault(f'{y:04d}-{m:02d}', {})
            for s in chart.get('dataset') or []:
                name = s.get('seriesname') or ''
                actual = name.startswith('Actual ')
                measure = MEASURES.get(name.removeprefix('Actual '))
                pts = _points(s, y, m)
                if measure and pts:
                    rec.setdefault(measure, {})[('actual_' if actual else '') + key] = pts[-1] if actual else pts
    pending, released = [], None
    for month in sorted(months):
        rec = months[month]
        if any('actual_mom' in v or 'actual_yoy' in v for k, v in rec.items() if k in ('cpi', 'core_cpi')):
            released, pending = (month, rec), []  # a month never released (Oct 2025, the shutdown) is not pending
        elif rec:
            pending.append(month)
    out = {'pending': []}
    for month in pending[-2:]:
        rec = months[month]
        row = {'month': month}
        for measure, v in rec.items():
            row[measure] = {k: v[k][-1][1] for k in FREQS.values() if v.get(k)}
            row['as_of'] = max([row.get('as_of', '')] + [v[k][-1][0] for k in FREQS.values() if v.get(k)])
        out['pending'].append(row)
    if released:
        month, rec = released
        row = {'month': month}
        for measure in ('cpi', 'core_cpi'):
            v = rec.get(measure) or {}
            for k in FREQS.values():
                act = v.get('actual_' + k)
                if not act:
                    continue
                final = [p for p in v.get(k) or [] if p[0] < act[0]]  # the model's last reading before the release
                row.setdefault(measure, {})[k] = {'actual': act[1], 'nowcast': final[-1][1] if final else None,
                                                  'miss': round(act[1] - final[-1][1], 3) if final else None}
                row['released'] = act[0]
        out['last_release'] = row
    # PCE comes out about two weeks after CPI: the next PCE month is the first after the last one with a PCE actual
    pce = [m for m in sorted(months) if any(k.startswith('actual_') for k in (months[m].get('pce') or {}))]
    nxt = next((m for m in sorted(months) if (not pce or m > pce[-1]) and (months[m].get('pce') or {}).get('mom')), None)
    if nxt:
        v = months[nxt]
        out['pce_next'] = {'month': nxt, **{ms: {k: v[ms][k][-1][1] for k in FREQS.values() if v[ms].get(k)}
                                            for ms in ('pce', 'core_pce') if v.get(ms)},
                           'as_of': v['pce']['mom'][-1][0]}
    return out


def gdp(text: str) -> dict | None:
    """GDPNow's latest estimate from FRED's CSV (one row per quarter, the quarter's first day)."""
    rows = parse_csv(text)
    if not rows:
        return None
    d, v = rows[-1]
    q = f'{d[:4]}-Q{(int(d[5:7]) - 1) // 3 + 1}'
    prev = rows[-2] if len(rows) > 1 else None
    return {'quarter': q, 'saar_pct': round(v, 2),
            **({'previous_quarter': f'{prev[0][:4]}-Q{(int(prev[0][5:7]) - 1) // 3 + 1}',
                'previous_final_estimate': round(prev[1], 2)} if prev else {})}


def read(fetch=None) -> dict:
    """GET /api/nowcasts: the Cleveland Fed inflation nowcasts and GDPNow, each read on its own (cached unless
    ``fetch`` is given)."""
    cached, fetch = fetch is None, fetch or (lambda url: _get(url))
    def load():
        out = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        try:
            charts = {f: json.loads(fetch(CLEVELAND.format(f))) for f in FREQS}
            out['inflation'] = {'status': 'ok', **inflation(charts), 'unit': '% change', 'tier': 1,
                                'source': 'Federal Reserve Bank of Cleveland, Inflation Nowcasting', 'url': CLEVELAND_PAGE}
        except Exception as e:
            out['inflation'] = {'status': 'error', 'error': type(e).__name__, 'url': CLEVELAND_PAGE}
        try:
            g = gdp(fetch(GDPNOW))
            out['gdp'] = {'status': 'ok', **g, 'tier': 1, 'source': 'Federal Reserve Bank of Atlanta, GDPNow (via FRED)',
                          'url': GDPNOW_PAGE} if g else {'status': 'missing', 'url': GDPNOW_PAGE}
        except Exception as e:
            out['gdp'] = {'status': 'error', 'error': type(e).__name__, 'url': GDPNOW_PAGE}
        out['note'] = ('Anchors, not edges: across 3,547 settled Kalshi macro markets the Kalshi price beat these '
                       'nowcasts on Brier in 7 of 8 tests (lab/results/kalshi_nowcast.md). Kalshi CPI markets settle on '
                       'the BLS print rounded to one decimal.')
        return out
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('nowcasts')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = 'ok' in (value['inflation']['status'], value['gdp']['status'])
    with _LOCK:  # a failure is kept for FAIL_TTL only: stamped as if it were that much short of TTL
        _CACHE['nowcasts'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def _pct(x) -> str:
    return f'{x:+.2f}%' if isinstance(x, (int, float)) else '?'


def kind(label: str) -> str | None:
    """'gdp', 'pce' or 'cpi' for a release label the nowcasts cover, else None."""
    text = (label or '').upper()
    if 'GDP' in text or 'GROSS DOMESTIC' in text:
        return 'gdp'
    if 'PCE' in text or 'PERSONAL INCOME' in text or 'PERSONAL CONSUMPTION' in text:
        return 'pce'
    return 'cpi' if 'CPI' in text or 'CONSUMER PRICE' in text else None


def for_release(label: str, nc: dict | None) -> str | None:
    """The nowcast for a scheduled release named ``label`` (a calendar row: CPI, PCE, GDP), in words, else None."""
    nc, which = nc or {}, kind(label)
    inf, g = nc.get('inflation') or {}, nc.get('gdp') or {}
    if which == 'gdp':
        return (f"GDPNow {g['quarter']}: {g['saar_pct']:.1f}% SAAR (Atlanta Fed)"
                if g.get('status') == 'ok' and g.get('saar_pct') is not None else None)
    if inf.get('status') != 'ok':
        return None
    if which == 'pce':
        row, pair = inf.get('pce_next'), ('pce', 'core_pce', 'PCE', 'core PCE')
    elif which == 'cpi':
        row, pair = next(iter(inf.get('pending') or []), None), ('cpi', 'core_cpi', 'CPI', 'core')
    else:
        return None
    if not row or not row.get(pair[0]):
        return None
    head, core = row[pair[0]], row.get(pair[1]) or {}
    yoy = lambda v: f" ({v['yoy']:.1f}% y/y)" if isinstance(v.get('yoy'), (int, float)) else ''
    return (f"Cleveland Fed nowcast for {row['month']}: {pair[2]} {_pct(head.get('mom'))} m/m{yoy(head)}"
            + (f", {pair[3]} {_pct(core.get('mom'))} m/m{yoy(core)}" if core else '') + f" (as of {row.get('as_of')})")


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
