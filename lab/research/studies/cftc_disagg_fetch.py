"""Data fetch for cot-hedging-pressure-commodities (queue row 41), pre-registered in its toml: the runner downloads
CFTC's disaggregated futures-only Commitments of Traders archive (this container cannot reach cftc.gov), keeps the
five pre-registered contract market codes and writes their producer/merchant positions, unchanged, to
lab/results/cftc_disagg.json. It computes no signal and reads no prices; it also counts each code's reports for the
toml's 90% coverage stop.

    python -m lab.research.studies.cftc_disagg_fetch

The file is then copied into lab/data/snapshots/cftc/ in a data-only commit before develop.
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta, timezone

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'cftc_disagg.json'
BASE = 'https://www.cftc.gov/files/dea/history/'
HISTORY = BASE + 'fut_disagg_txt_hist_2006_2016.zip'
FIRST_YEAR, LAST_YEAR = 2017, 2026
CODES = {'USO': '067651', 'UNG': '023651', 'GLD': '088691', 'SLV': '084691', 'CPER': '085692'}
SPAN = ('2006-06-13', '2026-10-20')  # the toml's coverage window, both Tuesdays
COLUMNS = {'date': 'reportdateasyyyymmdd', 'code': 'cftccontractmarketcode', 'name': 'marketandexchangenames',
           'long': 'prodmercpositionslongall', 'short': 'prodmercpositionsshortall', 'oi': 'openinterestall'}


def urls() -> list[str]:
    return [HISTORY] + [f'{BASE}fut_disagg_txt_{y}.zip' for y in range(FIRST_YEAR, LAST_YEAR + 1)]


def _key(name: str) -> str:
    return re.sub(r'[^a-z0-9]', '', name.lower())


def _num(s: str) -> float | None:
    s = (s or '').strip().replace(',', '')
    return float(s) if s and s != '.' else None


def parse(blob: bytes, codes: set[str]) -> list[dict]:
    """Rows of every text file in one zip whose contract market code is in ``codes``."""
    out = []
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for member in z.namelist():
            text = z.read(member).decode('latin-1')
            reader = csv.reader(io.StringIO(text))
            header = [_key(h) for h in next(reader, [])]
            if not all(c in header for c in COLUMNS.values()):
                continue
            at = {k: header.index(c) for k, c in COLUMNS.items()}
            for r in reader:
                if len(r) < len(header) or r[at['code']].strip() not in codes:
                    continue
                out.append({'date': r[at['date']].strip()[:10], 'code': r[at['code']].strip(),
                            'name': r[at['name']].strip(), 'long': _num(r[at['long']]),
                            'short': _num(r[at['short']]), 'oi': _num(r[at['oi']])})
    return out


def tuesdays(span=SPAN) -> int:
    d, end, n = date.fromisoformat(span[0]), date.fromisoformat(span[1]), 0
    while d <= end:
        n, d = n + 1, d + timedelta(days=7)
    return n


def collect(get=None, sources=None) -> dict:
    """{code: [[date, long, short, open interest, name], ...]} sorted by date, one row per date (the last one read)."""
    get = get or (lambda u: data._get_bytes(u, timeout=180))
    found: dict[str, dict[str, list]] = {c: {} for c in CODES.values()}
    for url in sources or urls():
        for r in parse(get(url), set(CODES.values())):
            found[r['code']][r['date']] = [r['date'], r['long'], r['short'], r['oi'], r['name']]
    return {c: [rows[d] for d in sorted(rows)] for c, rows in found.items()}


def coverage(series: dict, span=SPAN) -> dict:
    want = tuesdays(span)
    out = {}
    for etf, code in CODES.items():
        n = sum(1 for r in series.get(code, []) if span[0] <= r[0] <= span[1])
        out[etf] = {'code': code, 'reports': n, 'expected': want, 'share': round(n / want, 4), 'ok': n >= 0.9 * want}
    return out


def main() -> None:
    series = collect()
    cov = coverage(series)
    out = {'sources': urls(), 'fields': ['date', 'prod_merc_long_all', 'prod_merc_short_all', 'open_interest_all',
                                         'market'],
           'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'codes': CODES,
           'coverage': cov, 'blocked': not all(v['ok'] for v in cov.values()), 'series': series}
    OUT.write_text(json.dumps(out) + '\n')
    for etf, v in cov.items():
        rows = series[v['code']]
        names = sorted({r[4] for r in rows})
        print(f"{etf} {v['code']}: {v['reports']}/{v['expected']} reports ({v['share']:.1%}), "
              f"{rows[0][0] if rows else None}..{rows[-1][0] if rows else None}, names {names}")
    print('blocked' if out['blocked'] else 'coverage ok')


if __name__ == '__main__':
    main()
