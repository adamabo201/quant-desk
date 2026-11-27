"""Classical nowcasts vs Kalshi macro markets (CPI, GDP, payrolls, unemployment), net of fees.

    python -m lab.research.studies.kalshi_nowcast [--rps 3.3] [--offline]

Question: the bot trades Kalshi macro markets on probabilities written by an AI analyst. Would
free, classical nowcasts priced through their own historical error distribution do better than
the Kalshi quote, before we even ask whether an AI adds anything?

Design (fixed before looking at market prices, Brier scores or P&L):

* Universe: every settled market of KXCPI (CPI m/m), KXCPICORE (core m/m), KXCPIYOY, KXCPICOREYOY,
  KXGDP (advance real GDP, SAAR), KXPAYROLLS (NFP change), KXU3 (unemployment rate) and
  KXFEDDECISION (market-only: no free historical futures-implied probabilities exist).
  Only "above X" markets are modelled (``strike_type == 'greater'``; older markets without
  strike metadata are parsed from the ticker suffix ``-T0.3`` / ``-TN0.4``). Kalshi's own result
  is the ground truth for P&L and scoring.
* Decisions at H in {7d, 1d} before ``close_time`` (Kalshi closes each macro market minutes
  before the scheduled 08:30 ET release). Quote = latest hourly candle ending at or before the
  decision; needs 0 < bid < ask < 1. Spread is recorded.
* Models (no look-ahead; every input is dated strictly before the decision's ET calendar date):
    - CPI (m/m, core m/m, y/y, core y/y): Cleveland Fed inflation nowcast, daily real-time
      vintages per target month (clevelandfed.org webchart JSON, since 2013-07).
    - GDP: Atlanta Fed GDPNow real-time archive (``TrackingArchives`` sheet of
      GDPTrackingModelDataAndForecasts.xlsx, since 2014).
    - Payrolls: mean of the last three monthly changes in the real-time ALFRED vintage (PAYEMS).
    - Unemployment: last published rate in the real-time ALFRED vintage (UNRATE), a random walk.
  Point forecast -> probability through the *empirical* error distribution of the same model at
  the same horizon (actual first print minus nowcast), using only target periods whose actual was
  published before the decision (expanding window), smoothed with a Gaussian kernel (Silverman
  bandwidth). COVID target periods 2020-03..2021-06 are excluded from the error history. At least
  MIN_ERRORS past errors are required. Outcomes are published rounded (0.1 pp, 1k jobs), so
  "above X" = actual >= (smallest published value above X) - step/2. Model probabilities are clipped to [0.01, 0.99].
* Trading (one rule, declared here, not selected): buy YES at the ask if
  p - ask - fee(ask) > THETA, buy NO at 1 - bid if (1-p) - (1-bid) - fee(1-bid) > THETA, with
  THETA = 0.03 (the live scanners' EDGE). Primary unit: ONE trade per release and horizon within a
  market type (the strike with the largest fee-adjusted edge across every strike, and for CPI every
  m/m / y/y / core variant, of that release), so correlated strikes count once. Brier differences
  and P&L are t-tested with clusters = release date (payrolls and unemployment share a release).
  Fees: Kalshi taker fee ceil(0.07 * C * P * (1-P)) rounded up to the cent per order of
  ORDER_SIZE contracts; a stress test rounds up per single contract (1-2c per contract).
* There are no fitted trading parameters and the error distributions are expanding-window, so
  every event is out of sample. Verdict per market type: 'edge' needs >= MIN_EVENTS traded releases,
  positive mean P&L and t >= 2; fewer events is 'inconclusive'.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from lab.predmarkets import kalshi
from lab.paths import REPO as ROOT
from lab.research.studies.kalshi_weather import brier, calibration_table, cluster_ci, cluster_t, _r

RESULTS = ROOT / 'lab' / 'results'
CACHE = Path(os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache')) / 'kalshi_nowcast'
ET_TZ = ZoneInfo('America/New_York')

# series -> (model kind, publication step of the settled value)
SERIES = {
    'KXCPI': ('cpi_mom', 0.1), 'KXCPICORE': ('core_mom', 0.1), 'KXCPIYOY': ('cpi_yoy', 0.1),
    'KXCPICOREYOY': ('core_yoy', 0.1), 'KXGDP': ('gdp', 0.1), 'KXPAYROLLS': ('payrolls', 1000.0),
    'KXU3': ('u3', 0.1), 'KXFEDDECISION': ('fed', None),
}
TYPE_OF = {'cpi_mom': 'CPI', 'core_mom': 'CPI', 'cpi_yoy': 'CPI', 'core_yoy': 'CPI', 'gdp': 'GDP',
           'payrolls': 'Payrolls', 'u3': 'Unemployment', 'fed': 'Fed'}
CLEVELAND = {  # kind -> (json file, nowcast series, actual series)
    'cpi_mom': ('month', 'CPI Inflation', 'Actual CPI Inflation'),
    'core_mom': ('month', 'Core CPI Inflation', 'Actual Core CPI Inflation'),
    'cpi_yoy': ('year', 'CPI Inflation', 'Actual CPI Inflation'),
    'core_yoy': ('year', 'Core CPI Inflation', 'Actual Core CPI Inflation'),
}
HORIZONS = {'7d': 7, '1d': 1}
THETA = 0.03
THETA_DIAGNOSTIC = (0.0, 0.05, 0.10)
ORDER_SIZE = 100
MIN_ERRORS = 24
MIN_EVENTS = 30
P_CLIP = (0.01, 0.99)
COVID = ('2020-03', '2021-06')     # target periods excluded from error histories
CANDLE_LOOKBACK_DAYS = 12
MONTHS = {m: i + 1 for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split())}
ABBR = {i + 1: m.title() for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split())}

CLEVELAND_URL = 'https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting/nowcast_{}.json?sc_lang=en'
GDPNOW_URL = ('https://www.atlantafed.org/-/media/Project/Atlanta/FRBA/Documents/research-and-data/data/gdpnow/'
              'GDPTrackingModelDataAndForecasts.xlsx')
ALFRED_URL = 'https://alfred.stlouisfed.org/graph/alfredgraph.csv'


# ---------------------------------------------------------------- pure functions (unit-tested)

def fee_cents(price: float, contracts: float = ORDER_SIZE) -> float:
    """Kalshi taker fee for one order in dollars: ceil(0.07 * C * P * (1 - P)) to the next cent."""
    return math.ceil(round(kalshi.TAKER_RATE * contracts * price * (1 - price) * 100, 6)) / 100


def fee_per_contract(price: float, contracts: float = ORDER_SIZE) -> float:
    return fee_cents(price, contracts) / contracts


def silverman(errors) -> float:
    e = np.asarray(errors, float)
    sd = float(e.std(ddof=1))
    iqr = float(np.subtract(*np.quantile(e, [0.75, 0.25])))
    spread = min(sd, iqr / 1.34) if iqr > 0 else sd
    return max(0.9 * spread * len(e) ** -0.2, 1e-9)


def _phi(z: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.vectorize(math.erf)(z / math.sqrt(2.0)))


def yes_threshold(floor: float, step: float) -> float:
    """Continuous actual at which a value published rounded to ``step`` first exceeds ``floor``.

    'above 0.3' (step 0.1) -> published 0.4+ -> actual >= 0.35; 'above 215999' (step 1000) -> 216k+ -> 215,500."""
    k = math.floor(floor / step + 1e-6) + 1
    return k * step - step / 2


def prob_above(point: float, errors, floor: float, step: float, bandwidth: float | None = None,
               clip: tuple[float, float] | None = P_CLIP) -> float:
    """P(published value > floor) when actual = point + e, e drawn from a kernel-smoothed empirical
    error distribution, and the value is published rounded to ``step``."""
    e = np.asarray(errors, float)
    bw = silverman(e) if bandwidth is None else bandwidth
    p = float(np.mean(_phi((point + e - yes_threshold(floor, step)) / bw)))
    return min(max(p, clip[0]), clip[1]) if clip else p


def best_trade(p: float, bid: float, ask: float, theta: float = THETA, contracts: float = ORDER_SIZE,
               per_contract_fee: bool = False) -> dict | None:
    """Taker entry if the model's fee-adjusted edge exceeds theta: YES at the ask or NO at 1 - bid."""
    size = 1 if per_contract_fee else contracts
    fy, fn = fee_per_contract(ask, size), fee_per_contract(1 - bid, size)
    ey, en = p - ask - fy, (1 - p) - (1 - bid) - fn
    if max(ey, en) <= theta:
        return None
    if ey >= en:
        return {'side': 'yes', 'cost': ask, 'fee': fy, 'edge': ey}
    return {'side': 'no', 'cost': 1 - bid, 'fee': fn, 'edge': en}


def trade_pnl(trade: dict, y: int) -> float:
    """Settled P&L per contract after the entry fee (no exit fee: held to settlement)."""
    won = y if trade['side'] == 'yes' else 1 - y
    return won - trade['cost'] - trade['fee']


def parse_value(s) -> float | None:
    """Kalshi expiration_value ('0.4', '4.10', '236,000', '.9%') -> float."""
    if s is None:
        return None
    s = str(s).replace(',', '').replace('%', '').strip()
    try:
        return float(s)
    except ValueError:
        return None


def parse_floor(m: dict) -> float | None:
    """Floor of an 'above X' market; older markets carry it only in the ticker (-T0.3, -TN0.4, -T-0.3)."""
    if m.get('strike_type') == 'greater' and m.get('floor_strike') is not None:
        return round(float(m['floor_strike']), 3)   # 4.099999 is Kalshi's float for 4.1 (settles NO at 4.1)
    if m.get('strike_type') in (None, ''):
        g = re.search(r'-T(N|-)?(\d+(?:\.\d+)?)$', m['ticker'])
        if g:
            return (-1 if g.group(1) else 1) * float(g.group(2))
    return None


def target_month(event_ticker: str) -> tuple[int, int] | None:
    """KXCPI-26MAY -> (2026, 5); PROLLS-23DECB -> (2023, 12)."""
    g = re.search(r'-(\d{2})([A-Z]{3})', event_ticker)
    if not g or g.group(2) not in MONTHS:
        return None
    return 2000 + int(g.group(1)), MONTHS[g.group(2)]


def gdp_quarter(close_day: date) -> date:
    """Quarter reported by an advance release on/after close_day: the last quarter end >= 20 days before it."""
    d = close_day - timedelta(days=20)
    q_end_month = ((d.month - 1) // 3) * 3  # last completed quarter-end month
    if q_end_month == 0:
        return date(d.year - 1, 12, 31)
    return (date(d.year, q_end_month + 1, 1) - timedelta(days=1))


def in_covid(period: str) -> bool:
    return COVID[0] <= period[:7] <= COVID[1]


# ---------------------------------------------------------------- IO helpers

def _read(path: Path):
    if path.exists():
        with path.open() as f:
            return json.load(f)
    return None


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    with tmp.open('w') as f:
        json.dump(obj, f, separators=(',', ':'))
    tmp.replace(path)


OFFLINE = {'on': False}
HTTP = {'requests': 0}


def _download(url: str, path: Path, headers: dict | None = None) -> Path:
    if path.exists():
        return path
    if OFFLINE['on']:
        raise RuntimeError(f'offline and not cached: {path}')
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(5):
        try:
            HTTP['requests'] += 1
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
            tmp = path.with_suffix('.part')
            tmp.write_bytes(data)
            tmp.replace(path)
            return path
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2 * 2 ** attempt)
    return path


def et_date(ts: int) -> date:
    return datetime.fromtimestamp(ts, ET_TZ).date()


# ---------------------------------------------------------------- Cleveland Fed nowcasts

def cleveland(freq: str) -> dict:
    """{(series name, 'YYYY-MM'): {'dates': [...], 'values': [...], 'actual': x, 'release': date}}.

    Each chart is one target month with daily real-time nowcast vintages; the data point on the
    CPI release day carries the 'CPI <Mon>' marker in its tooltip, and the 'Actual' series appears
    at the release."""
    path = _download(CLEVELAND_URL.format(freq), CACHE / 'sources' / f'clev_nowcast_{freq}.json',
                     {'User-Agent': 'Mozilla/5.0'})
    out = {}
    for chart in json.loads(path.read_text()):
        y, m = map(int, chart['chart']['subcaption'].split('-'))
        period = f'{y:04d}-{m:02d}'
        release = None
        for s in chart['dataset']:
            dates, vals = [], []
            for pt in s['data']:
                parts = (pt.get('tooltext') or '').split('{br}')
                md = next((p for p in parts if re.fullmatch(r'\d{2}/\d{2}', p)), None)
                if md is None:
                    continue
                mm, dd = int(md[:2]), int(md[3:])
                d = date(y if mm >= m else y + 1, mm, dd)
                if f'CPI {ABBR[m]}' in parts[2:] and release is None:
                    release = d
                v = parse_value(pt.get('value'))
                if v is not None:
                    dates.append(d)
                    vals.append(v)
            out[(s['seriesname'], period)] = {'dates': dates, 'values': vals}
        for key in [k for k in out if k[1] == period]:
            out[key]['release'] = release
    for (name, period), rec in out.items():
        if name.startswith('Actual'):
            continue
        act = out.get(('Actual ' + name, period), {})
        rec['actual'] = act['values'][0] if act.get('values') else None
    return out


def latest_before(dates: list[date], values: list[float], cutoff: date) -> float | None:
    """Most recent value dated strictly before ``cutoff``."""
    best = None
    for d, v in zip(dates, values):
        if d < cutoff and (best is None or d > best[0]):
            best = (d, v)
    return None if best is None else best[1]


def cleveland_errors(cl: dict, name: str, h: int) -> list[tuple[date, str, float]]:
    """(release date, period, actual - nowcast at release - h days) for every target month."""
    out = []
    for (n, period), rec in cl.items():
        if n != name or rec.get('release') is None or rec.get('actual') is None or in_covid(period):
            continue
        now = latest_before(rec['dates'], rec['values'], rec['release'] - timedelta(days=h))
        if now is not None:
            out.append((rec['release'], period, rec['actual'] - now))
    return sorted(out)


# ---------------------------------------------------------------- GDPNow

_NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
       'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}


def xlsx_sheet(path: Path, name: str) -> list[list]:
    """Minimal stdlib reader for one sheet of an .xlsx (values only; strings resolved)."""
    z = zipfile.ZipFile(path)
    wb = ET.fromstring(z.read('xl/workbook.xml'))
    rels = {r.get('Id'): r.get('Target') for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
    rid = next(s.get('{%s}id' % _NS['r']) for s in wb.find('m:sheets', _NS) if s.get('name') == name)
    target = rels[rid].lstrip('/')
    target = target if target.startswith('xl/') else 'xl/' + target
    strings = []
    if 'xl/sharedStrings.xml' in z.namelist():
        for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', _NS):
            strings.append(''.join(t.text or '' for t in si.iter('{%s}t' % _NS['m'])))
    rows = []
    for _, el in ET.iterparse(z.open(target)):
        if el.tag != '{%s}row' % _NS['m']:
            continue
        row = {}
        for c in el.findall('m:c', _NS):
            v = c.find('m:v', _NS)
            if v is None:
                continue
            col = 0
            for ch in re.match(r'[A-Z]+', c.get('r')).group(0):
                col = col * 26 + ord(ch) - 64
            row[col - 1] = strings[int(v.text)] if c.get('t') == 's' else v.text
        rows.append(row)
        el.clear()
    width = max((max(r) for r in rows if r), default=-1) + 1
    return [[r.get(j) for j in range(width)] for r in rows]


def _xl_date(x) -> date | None:
    try:
        return date(1899, 12, 30) + timedelta(days=int(float(x)))
    except (TypeError, ValueError):
        return None


def gdpnow() -> pd.DataFrame:
    """GDPNow real-time archive: forecast_date, quarter (end date), nowcast, advance, pub_date."""
    csv_path = CACHE / 'sources' / 'gdpnow_tracking.csv'
    if not csv_path.exists():
        xl = _download(GDPNOW_URL, CACHE / 'sources' / 'gdpnow.xlsx', {'User-Agent': 'Mozilla/5.0'})
        rows = xlsx_sheet(xl, 'TrackingArchives')
        head = rows[0]
        ix = {k: head.index(k) for k in ('Forecast Date', 'Quarter being forecasted', 'GDP Nowcast',
                                          'Advance Estimate From BEA', 'Publication Date of Advance Estimate')}
        recs = []
        for r in rows[1:]:
            fd, q = _xl_date(r[ix['Forecast Date']]), _xl_date(r[ix['Quarter being forecasted']])
            now = parse_value(r[ix['GDP Nowcast']])
            if fd is None or q is None or now is None:
                continue
            pub = _xl_date(r[ix['Publication Date of Advance Estimate']])
            recs.append({'forecast_date': fd.isoformat(), 'quarter': q.isoformat(), 'nowcast': now,
                         'advance': parse_value(r[ix['Advance Estimate From BEA']]),
                         'pub_date': pub.isoformat() if pub else None})
        pd.DataFrame(recs).to_csv(csv_path, index=False)
    return pd.read_csv(csv_path)


def gdp_errors(gn: pd.DataFrame, h: int) -> list[tuple[date, str, float]]:
    out = []
    for q, g in gn.groupby('quarter'):
        g = g.dropna(subset=['advance', 'pub_date'])
        if g.empty or in_covid(q):
            continue
        pub = date.fromisoformat(g['pub_date'].iloc[0])
        before = g[g['forecast_date'] < (pub - timedelta(days=h)).isoformat()]
        if len(before):
            out.append((pub, q, float(g['advance'].iloc[0]) - float(before.sort_values('forecast_date')['nowcast'].iloc[-1])))
    return sorted(out)


def gdp_nowcast_at(gn: pd.DataFrame, quarter: date, cutoff: date) -> float | None:
    g = gn[(gn['quarter'] == quarter.isoformat()) & (gn['forecast_date'] < cutoff.isoformat())]
    return None if g.empty else float(g.sort_values('forecast_date')['nowcast'].iloc[-1])


# ---------------------------------------------------------------- ALFRED real-time vintages

def alfred(series: str, vintages: list[date]) -> dict[date, dict[str, float]]:
    """{vintage date: {'YYYY-MM': value}} as of each vintage date; 12 vintages per request, cached per vintage."""
    out, missing = {}, []
    for v in sorted(set(vintages)):
        rec = _read(CACHE / 'alfred' / series / f'{v.isoformat()}.json')
        if rec is None:
            missing.append(v)
        else:
            out[v] = rec
    if missing and OFFLINE['on']:
        raise RuntimeError(f'offline: {len(missing)} ALFRED vintages of {series} not cached')
    for i in range(0, len(missing), 12):
        batch = missing[i:i + 12]
        url = ALFRED_URL + '?' + urllib.parse.urlencode({'id': ','.join([series] * len(batch)),
                                                         'vintage_date': ','.join(v.isoformat() for v in batch)})
        for attempt in range(5):
            try:
                HTTP['requests'] += 1
                with urllib.request.urlopen(url, timeout=120) as r:
                    text = r.read().decode()
                break
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(3 * 2 ** attempt)
        rows = list(csv.reader(io.StringIO(text)))
        head = rows[0]
        for j, v in enumerate(batch, start=1):
            # ALFRED echoes the requested as-of date, or clamps it to its latest vintage date for today's requests
            assert head[j].startswith(f'{series}_') and head[j][-8:] <= v.strftime('%Y%m%d'), (head[j], v)
            rec = {r[0][:7]: float(r[j]) for r in rows[1:] if len(r) > j and r[j] not in ('', '.')}
            _write(CACHE / 'alfred' / series / f'{v.isoformat()}.json', rec)
            out[v] = rec
        time.sleep(0.5)
    return out


def _prev_month(period: str, k: int = 1) -> str:
    y, m = int(period[:4]), int(period[5:7])
    m -= k
    while m <= 0:
        m += 12
        y -= 1
    return f'{y:04d}-{m:02d}'


def alfred_point(kind: str, vint: dict[str, float]) -> tuple[float | None, str | None]:
    """Point forecast for the month after the vintage's last observation, and that last month."""
    if not vint:
        return None, None
    last = max(vint)
    if kind == 'u3':
        return vint[last], last
    lv = [vint.get(_prev_month(last, k)) for k in (3, 2, 1, 0)]
    if any(x is None for x in lv):
        return None, last
    return 1000.0 * float(np.mean(np.diff(lv))), last   # PAYEMS is in thousands; Kalshi strikes in jobs


def first_print(kind: str, period: str, vintages: dict[date, dict[str, float]]) -> tuple[float | None, date | None]:
    """Value of ``period`` in the earliest vintage that contains it (headline change for payrolls)."""
    for v in sorted(vintages):
        rec = vintages[v]
        if period in rec:
            if kind == 'u3':
                return rec[period], v
            prev = rec.get(_prev_month(period))
            return (1000.0 * (rec[period] - prev), v) if prev is not None else (None, v)
    return None, None


def monthly_20ths(start: str, end: date) -> list[date]:
    y, m = int(start[:4]), int(start[5:7])
    out = []
    while date(y, m, 20) <= end:
        out.append(date(y, m, 20))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def alfred_errors(kind: str, hist: dict[date, dict[str, float]]) -> list[tuple[date, str, float]]:
    """(first-print vintage date, month, first print - point forecast from the 20th of that month)."""
    out = []
    for v in sorted(hist):
        point, last = alfred_point(kind, hist[v])
        if point is None:
            continue
        period = f'{v.year:04d}-{v.month:02d}'
        if last != _prev_month(period) or in_covid(period):
            continue   # release of the previous month was late; not a clean real-time info set
        actual, seen = first_print(kind, period, {k: x for k, x in hist.items() if k > v})
        if actual is not None:
            out.append((seen, period, actual - point))
    return sorted(out)


# ---------------------------------------------------------------- Kalshi

def series_markets(series: str) -> list[dict]:
    path = CACHE / 'markets' / f'{series}.json'
    cached = _read(path)
    if cached is not None:
        return cached
    if OFFLINE['on']:
        raise RuntimeError(f'offline: {path}')
    seen: dict[str, dict] = {}
    for p, params in (('/markets', {'series_ticker': series, 'status': 'settled'}),
                      ('/historical/markets', {'series_ticker': series})):
        for m in kalshi._page(p, params):
            if m.get('result') in ('yes', 'no'):
                seen.setdefault(m['ticker'], {k: m.get(k) for k in (
                    'ticker', 'event_ticker', 'strike_type', 'floor_strike', 'cap_strike', 'result', 'open_time',
                    'close_time', 'expected_expiration_time', 'expiration_value', 'volume_fp', 'volume', 'market_type')})
    out = sorted(seen.values(), key=lambda m: (m['close_time'], m['ticker']))
    _write(path, out)
    return out


def event_candles(series: str, event: str, markets: list[dict]) -> dict[str, list[dict]]:
    """Hourly candles from CANDLE_LOOKBACK_DAYS before the 7d decision to just past the 1d decision."""
    path = CACHE / 'candles' / series / f'{event.replace(" ", "_")}.json'
    out = _read(path) or {}
    missing = [m for m in markets if m['ticker'] not in out]
    if not missing:
        return out
    if OFFLINE['on']:
        raise RuntimeError(f'offline: {path}')
    close = max(kalshi.ts(m['close_time']) for m in missing)
    end = close - 86400 * min(HORIZONS.values()) + 3600
    start = max(min(kalshi.ts(m['open_time']) for m in missing),
                close - 86400 * (max(HORIZONS.values()) + CANDLE_LOOKBACK_DAYS)) - 3600
    if end <= start:
        for m in missing:
            out[m['ticker']] = []
        _write(path, out)
        return out
    params = {'start_ts': start, 'end_ts': end, 'period_interval': 60}
    tickers = [m['ticker'] for m in missing]
    per = (end - start) // 3600 + 2
    chunk = max(1, min(100, 9000 // per))
    for i in range(0, len(tickers), chunk):
        d = kalshi.get('/markets/candlesticks', dict(params, market_tickers=','.join(tickers[i:i + chunk])))
        for m in d.get('markets') or []:
            out[m['market_ticker']] = [kalshi._slim_candle(c) for c in m.get('candlesticks') or []]
    for t in tickers:
        if t not in out:
            try:
                d = kalshi.get(f'/historical/markets/{urllib.parse.quote(t, safe="")}/candlesticks', params)
                out[t] = [kalshi._slim_candle(c) for c in d.get('candlesticks') or []]
            except RuntimeError as e:
                if '404' not in str(e) and '400' not in str(e):
                    raise
                out[t] = []
    _write(path, out)
    return out


def quote_at(candles: list[dict], t: int) -> dict | None:
    best = None
    for c in candles:
        if c['t'] <= t and (best is None or c['t'] > best['t']):
            best = c
    return best


# ---------------------------------------------------------------- model probabilities per event

class Models:
    """Point forecasts and error histories for every kind, loaded once."""

    def __init__(self, event_decision_dates: dict[str, list[date]]):
        self.cl = {'month': cleveland('month'), 'year': cleveland('year')}
        self.gn = gdpnow()
        today = datetime.now(timezone.utc).date()
        self.alfred_hist, self.alfred_events = {}, {}
        for kind, sid in (('payrolls', 'PAYEMS'), ('u3', 'UNRATE')):
            self.alfred_hist[kind] = alfred(sid, monthly_20ths('2009-10', today))
            self.alfred_events[kind] = alfred(sid, event_decision_dates.get(kind, []))
        self.errors = {}
        for kind, (freq, name, _) in CLEVELAND.items():
            for h in HORIZONS.values():
                self.errors[(kind, h)] = cleveland_errors(self.cl[freq], name, h)
        for h in HORIZONS.values():
            self.errors[('gdp', h)] = gdp_errors(self.gn, h)
        for kind in ('payrolls', 'u3'):
            e = alfred_errors(kind, self.alfred_hist[kind])
            for h in HORIZONS.values():
                self.errors[(kind, h)] = e

    def point(self, kind: str, event: str, close_day: date, cutoff: date) -> tuple[float | None, str | None]:
        """(point forecast, target period) using only data dated before ``cutoff``."""
        if kind in CLEVELAND:
            tm = target_month(event)
            if tm is None:
                return None, None
            freq, name, _ = CLEVELAND[kind]
            rec = self.cl[freq].get((name, f'{tm[0]:04d}-{tm[1]:02d}'))
            return (latest_before(rec['dates'], rec['values'], cutoff) if rec else None), f'{tm[0]:04d}-{tm[1]:02d}'
        if kind == 'gdp':
            q = gdp_quarter(close_day)
            return gdp_nowcast_at(self.gn, q, cutoff), q.isoformat()
        if kind in ('payrolls', 'u3'):
            tm = target_month(event)
            if tm is None:
                return None, None
            period = f'{tm[0]:04d}-{tm[1]:02d}'
            vint = self.alfred_events[kind].get(cutoff - timedelta(days=1), {})
            vint = {k: v for k, v in vint.items() if k < period}
            point, last = alfred_point(kind, vint)
            if last is None or last < _prev_month(period, 2):
                return None, period
            return point, period
        return None, None

    def history(self, kind: str, h: int, cutoff: date) -> np.ndarray:
        return np.array([e for pub, _, e in self.errors[(kind, h)] if pub < cutoff], float)

    def official(self, kind: str, period: str | None) -> float | None:
        """Official first-print value from our source, to check Kalshi's settlement value."""
        if period is None:
            return None
        if kind in CLEVELAND:
            freq, name, _ = CLEVELAND[kind]
            rec = self.cl[freq].get((name, period))
            return rec.get('actual') if rec else None
        if kind == 'gdp':
            g = self.gn[self.gn['quarter'] == period].dropna(subset=['advance'])
            return float(g['advance'].iloc[0]) if len(g) else None
        if kind in ('payrolls', 'u3'):
            return first_print(kind, period, self.alfred_hist[kind])[0]
        return None


# ---------------------------------------------------------------- observations

def load_markets() -> tuple[list[dict], dict]:
    out, skipped = [], defaultdict(int)
    for s, (kind, step) in SERIES.items():
        for m in series_markets(s):
            m = dict(m, series=s, kind=kind, step=step)
            if kind != 'fed':
                f = parse_floor(m)
                if f is None:
                    skipped[f'{s}:not_above_x'] += 1
                    continue
                m['floor'] = f
                v = parse_value(m.get('expiration_value'))
                if v is not None and (v > f + 1e-9) != (m['result'] == 'yes'):
                    skipped[f'{s}:result_inconsistent_with_value'] += 1
                    continue
            out.append(m)
    return out, dict(skipped)


def decision_dates(markets: list[dict]) -> dict[str, list[date]]:
    """ET dates (minus one day) used as ALFRED vintages for each payroll/U3 decision."""
    out = defaultdict(set)
    for m in markets:
        if m['kind'] in ('payrolls', 'u3'):
            for h in HORIZONS.values():
                out[m['kind']].add(et_date(kalshi.ts(m['close_time']) - 86400 * h) - timedelta(days=1))
    return {k: sorted(v) for k, v in out.items()}


def observations(markets: list[dict], cndl: dict, models: Models) -> tuple[pd.DataFrame, dict, list[dict]]:
    events = defaultdict(list)
    for m in markets:
        events[(m['series'], m['event_ticker'])].append(m)
    rows, skipped, checks = [], defaultdict(int), []
    for (s, e), ms in events.items():
        kind, step = SERIES[s]
        close = max(kalshi.ts(m['close_time']) for m in ms)
        close_day = et_date(close)
        kv = next((parse_value(m.get('expiration_value')) for m in ms if parse_value(m.get('expiration_value')) is not None), None)
        excluded = None
        if kind != 'fed':
            _, period = models.point(kind, e, close_day, close_day)
            off = models.official(kind, period)
            if off is not None and kv is not None:
                rounded = round(off / step) * step
                checks.append({'series': s, 'event': e, 'period': period, 'kalshi_value': kv, 'official': round(off, 4),
                               'agree_rounded': abs(rounded - kv) < step / 2})
                if abs(rounded - kv) > 1.01 * step:
                    excluded = 'kalshi_value_differs_from_official_by_more_than_one_step'
        if excluded:
            skipped[f'{s}:{excluded}'] += len(ms)
            continue
        for hname, h in HORIZONS.items():
            t = close - 86400 * h
            cutoff = et_date(t)
            p_model, point, n_err = float('nan'), None, 0
            if kind != 'fed':
                point, period = models.point(kind, e, close_day, cutoff)
                errs = models.history(kind, h, cutoff)
                n_err = len(errs)
                if point is None:
                    skipped[f'{s}:{hname}:no_nowcast'] += len(ms)
                    continue
                if n_err < MIN_ERRORS:
                    skipped[f'{s}:{hname}:short_error_history'] += len(ms)
                    continue
            for m in ms:
                if kalshi.ts(m['open_time']) > t:
                    skipped[f'{s}:{hname}:not_open'] += 1
                    continue
                c = quote_at(cndl.get(m['ticker']) or [], t)
                if c is None:
                    skipped[f'{s}:{hname}:no_candle'] += 1
                    continue
                bid, ask = c['bid'], c['ask']
                if bid is None or ask is None or not (0 < bid < ask < 1):
                    skipped[f'{s}:{hname}:one_sided'] += 1
                    continue
                if kind != 'fed':
                    p_model = prob_above(point, errs, m['floor'], step)
                cs = cndl.get(m['ticker']) or []
                rows.append({
                    'ticker': m['ticker'], 'event': e, 'series': s, 'kind': kind, 'type': TYPE_OF[kind],
                    'horizon': hname, 'close': datetime.fromtimestamp(close, timezone.utc).date().isoformat(),
                    'release': close_day.isoformat(),
                    'floor': m.get('floor'), 'point': point, 'n_errors': n_err, 'p': p_model,
                    'bid': bid, 'ask': ask, 'mid': (bid + ask) / 2, 'spread': ask - bid,
                    'stale_h': (t - c['t']) / 3600, 'vol24': float(sum(x['vol'] for x in cs if t - 86400 < x['t'] <= t)),
                    'y': 1 if m['result'] == 'yes' else 0,
                })
    return pd.DataFrame(rows), dict(skipped), checks


# ---------------------------------------------------------------- metrics

def log_loss(p, y) -> float:
    p = np.clip(np.asarray(p, float), 0.01, 0.99)
    y = np.asarray(y, float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))) if len(p) else float('nan')


def score_table(g: pd.DataFrame) -> dict:
    pm, pk, y = g['p'].to_numpy(), g['mid'].to_numpy(), g['y'].to_numpy()
    diff = (pm - y) ** 2 - (pk - y) ** 2
    return {'markets': len(g), 'events': int(g['event'].nunique()), 'releases': int(g['release'].nunique()),
            'brier_model': _r(brier(pm, y)), 'brier_market_mid': _r(brier(pk, y)),
            'brier_blend_50_50': _r(brier((pm + pk) / 2, y)),
            'model_minus_market': _r(diff.mean(), 5), 't_release': _r(cluster_t(diff, g['release']), 2),
            'logloss_model': _r(log_loss(pm, y)), 'logloss_market_mid': _r(log_loss(pk, y)),
            'median_spread': _r(g['spread'].median(), 4)}


def trades(df: pd.DataFrame, theta: float = THETA, per_event: bool = True, per_contract_fee: bool = False) -> pd.DataFrame:
    rows = []
    for r in df.itertuples(index=False):
        tr = best_trade(r.p, r.bid, r.ask, theta, per_contract_fee=per_contract_fee)
        if tr:
            rows.append({**r._asdict(), **tr, 'pnl': trade_pnl(tr, r.y)})
    t = pd.DataFrame(rows)
    if t.empty or not per_event:
        return t
    # one trade per release and horizon: every strike (and every CPI variant) of one release is one bet
    return t.sort_values('edge', ascending=False).groupby(['release', 'horizon'], as_index=False).head(1)


def pnl_stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {'trades': 0, 'releases': 0}
    pnl = t['pnl'].to_numpy()
    out = {'trades': len(t), 'releases': int(t['release'].nunique()), 'mean_pnl': _r(pnl.mean(), 4),
           'total_pnl': _r(pnl.sum(), 3), 'hit_rate': _r((pnl > 0).mean(), 3),
           'return_on_cost': _r(pnl.sum() / (t['cost'] + t['fee']).sum(), 4),
           'mean_edge_claimed': _r(t['edge'].mean(), 4), 'mean_cost': _r(t['cost'].mean(), 4),
           'yes': int((t['side'] == 'yes').sum()), 'no': int((t['side'] == 'no').sum())}
    if len(t) >= 2:
        out['t_release'] = _r(cluster_t(pnl, t['release']), 2)
        out['release_cluster95'] = [_r(x, 4) for x in cluster_ci(pnl, t['release'])]
    return out


def verdict_for(primary: dict) -> tuple[str, str]:
    n, m, t = primary.get('releases', 0), primary.get('mean_pnl'), primary.get('t_release')
    if n < MIN_EVENTS or m is None:
        return 'inconclusive', f'only {n} independent traded releases (< {MIN_EVENTS})' + (
            f', mean {m * 100:+.1f}c/contract' if m is not None else '')
    if m > 0 and (t or 0) >= 2:
        return 'edge', f'{n} releases, mean {m * 100:+.1f}c/contract, t={t}'
    if m <= 0:
        return 'no edge', f'{n} releases, mean {m * 100:+.1f}c/contract, t={t}'
    return 'inconclusive', f'{n} releases, mean {m * 100:+.1f}c/contract but t={t} < 2'


def by_type(df: pd.DataFrame, fn) -> dict:
    out = {}
    for (typ, h), g in df.groupby(['type', 'horizon']):
        out.setdefault(typ, {})[h] = fn(g)
    for (s, h), g in df.groupby(['series', 'horizon']):
        out.setdefault('by_series', {}).setdefault(s, {})[h] = fn(g)
    return out


# ---------------------------------------------------------------- live snapshot (AI forecasts vs classical)

def live_snapshot(models: Models) -> list[dict]:
    """Classical probability for the AI analyst's current macro forecasts (illustration, not evidence)."""
    path = ROOT / 'lab' / 'forecasts' / 'forecasts.json'
    out = []
    today = datetime.now(ET_TZ).date()
    for f in json.loads(path.read_text()) if path.exists() else []:
        if f.get('status') != 'active':
            continue
        series = f['market'].split('-')[0]
        if series not in SERIES or SERIES[series][0] == 'fed':
            continue
        kind, step = SERIES[series]
        event = f['market'].rsplit('-', 1)[0]
        floor = parse_floor({'ticker': f['market'], 'strike_type': None})
        row = {'forecast_id': f['id'], 'market': f['market'], 'ai_p': f['probability'], 'ai_band': [f.get('low'), f.get('high')],
               'market_mid_at_forecast': f.get('market_at_forecast')}
        try:
            m = kalshi.get(f"/markets/{f['market']}")['market']
            close = kalshi.ts(m['close_time'])
            bid, ask = parse_value(m.get('yes_bid_dollars')), parse_value(m.get('yes_ask_dollars'))
            row.update(live_bid=bid, live_ask=ask)
            h = max(1, (et_date(close) - today).days)
            if kind in ('payrolls', 'u3'):
                sid = 'PAYEMS' if kind == 'payrolls' else 'UNRATE'
                models.alfred_events[kind].update(alfred(sid, [today - timedelta(days=1)]))
            point, period = models.point(kind, event, et_date(close), today)
            if kind in CLEVELAND:
                freq, name, _ = CLEVELAND[kind]
                errs = np.array([e for pub, _, e in cleveland_errors(models.cl[freq], name, h) if pub < today])
            elif kind == 'gdp':
                errs = np.array([e for pub, _, e in gdp_errors(models.gn, h) if pub < today])
                if point is None:   # the archive ends with the last published quarter; FRED carries the live GDPNow
                    with urllib.request.urlopen(f'https://fred.stlouisfed.org/graph/fredgraph.csv?id=GDPNOW', timeout=60) as r:
                        rows = list(csv.reader(io.StringIO(r.read().decode())))
                    q_start = (date.fromisoformat(period) - timedelta(days=80)).replace(day=1).isoformat()
                    point = next((float(x[1]) for x in rows[1:] if x[0] == q_start and x[1] not in ('', '.')), None)
                    row['point_source'] = 'FRED GDPNOW (latest value)'
            else:
                errs = models.history(kind, 1, today)
            if point is not None and floor is not None and len(errs) >= MIN_ERRORS:
                row.update(classical_p=_r(prob_above(point, errs, floor, step), 3), point=_r(point, 3),
                           days_to_release=h, n_errors=len(errs), target=period)
            else:
                row['classical_p'] = None
                row['note'] = 'no real-time point forecast available in the archive for this target yet' \
                    if point is None else 'insufficient error history'
        except Exception as ex:  # network or archive gaps: the snapshot is illustration only
            row['note'] = f'snapshot failed: {ex}'[:160]
        out.append(row)
    return out


# ---------------------------------------------------------------- interpretation (written after the run)

LITERATURE = [
    {'cite': 'Halawi, Zhang, Yueh-Han & Steinhardt (2024), Approaching Human-Level Forecasting with Language Models',
     'finding': 'Retrieval + fine-tuned LLM system: Brier 0.179 vs crowd 0.149 on 914 questions; only matches the crowd on '
                'selected subsets.', 'url': 'https://arxiv.org/abs/2402.18563'},
    {'cite': 'Schoenegger et al. (2024), Wisdom of the Silicon Crowd, Science Advances',
     'finding': 'A 12-LLM ensemble matched a 925-person crowd on 31 questions but showed acquiescence bias; seeing the '
                'human median improved models 17-28%, yet a plain human/model average did better still.',
     'url': 'https://www.science.org/doi/10.1126/sciadv.adp1528'},
    {'cite': 'Karger et al., ForecastBench (ICLR 2025) and FRI updates (Jan/Jul 2026)',
     'finding': 'Superforecasters 0.096 vs best LLM 0.122 Brier in the paper; on market questions the LLM scored 0.078 '
                'with the market price shown and 0.136 without (it relays the market). FRI (Jul 2026) reports rough '
                'parity with superforecasters on general questions.', 'url': 'https://arxiv.org/abs/2409.19839'},
    {'cite': 'Metaculus AI Benchmarking / FutureEval (2024-2026)',
     'finding': 'Pro forecasters beat the best bots every quarter through Q2 2025 (head-to-head -20, p<0.001); in '
                'Spring 2026 the gap (-1.25) was no longer significant.',
     'url': 'https://www.metaculus.com/notebooks/40456/q2-ai-benchmark-results/'},
    {'cite': 'Prophet Arena, LLM-as-a-Prophet (2025) and Prediction Arena (2026)',
     'finding': 'Against live Kalshi prices the best LLM tied the market on Brier (0.184 vs 0.187) and no model broke '
                'even in simulated betting (fees ignored); six LLMs trading Kalshi live lost 16-31% in 57 days.',
     'url': 'https://arxiv.org/abs/2510.17638'},
    {'cite': 'Diercks, Katz & Wright (2026), Fed FEDS 2026-010',
     'finding': 'Kalshi macro markets match the Bloomberg consensus on core CPI and unemployment and are significantly '
                'better on headline CPI; perfect record on FOMC decisions the day before.',
     'url': 'https://www.federalreserve.gov/econres/feds/files/2026010pap.pdf'},
    {'cite': 'Zhao et al. (2026), LiveMacroEval',
     'finding': 'Live, leak-free: GPT-5 roughly tied the Bloomberg consensus overall but LLMs trailed on CPI (top '
                'economist nowcasts beat all LLMs); somewhat better on GDP.', 'url': 'https://arxiv.org/abs/2608.30110'},
    {'cite': 'Paleka, Goel, Geiping & Tramer (2025), Pitfalls in Evaluating Language Model Forecasters',
     'finding': 'Backtests of LLM forecasters leak the future (date-filtered search, question selection, training '
                'cutoffs); only live, profit-based evaluation is trustworthy.', 'url': 'https://arxiv.org/abs/2506.00723'},
]

RECOMMENDATION = {
    'ai_forecaster': 'Modify: keep it as a researcher, not a trader. The public nowcasts it reads lose to the Kalshi mid on '
                     'Brier (7 of 8 type x horizon cells, pooled t 2.8-3.8), it has zero settled forecasts, and the '
                     'literature finds LLMs at best tie liquid markets and lose after fees. Stop filling ai_forecast '
                     'signals in the Kalshi book until its own scorecard is promising (>=50 settled releases, net > 0, '
                     't >= 2); keep the shadow signals. In the playbook, default to the market price and only depart '
                     'from it for dated information published after the market last moved.',
    'classical_scanner': 'Add it as a shadow-only benchmark, not an automatic trader: every cell is inconclusive or '
                         'negative. Inputs: Cleveland Fed CPI nowcast (m/m, y/y, core), GDPNow and FRED GDPNOW, ALFRED '
                         'real-time UNRATE. Probability: nowcast + expanding-window empirical error distribution at the '
                         'same days-to-release, kernel-smoothed, rounded to the publication step (this module). Entry: '
                         'once per release at 7 days before, taker at the ask when edge after the per-order fee > 3c, '
                         'at most one strike per release (largest edge), spread <= 4c. Exit: hold to settlement. Skip '
                         'payrolls (the naive model loses). Score it next to ai_forecast so the AI must beat both the '
                         'market and this baseline.',
}


# ---------------------------------------------------------------- report

def c(x, nd=1):
    return '—' if x is None else f'{x * 100:.{nd}f}'


def write_markdown(res: dict, path: Path) -> None:
    lines = ['# Classical nowcasts vs Kalshi macro markets', '',
             f"**Verdict: {res['verdict']}.** {res['summary']['verdict_reason']}", '',
             res['summary']['sample_line'], '',
             '## Scores (lower is better) and the pre-declared trade rule', '',
             '| type | horizon | markets | releases | Brier model | Brier Kalshi mid | model − mid (t) | log loss model / mid | '
             'traded releases | P&L ¢/contract | t (release) | hit % | median spread ¢ |',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for typ in ('CPI', 'GDP', 'Payrolls', 'Unemployment'):
        for h in HORIZONS:
            s = res['scores'].get(typ, {}).get(h)
            p = res['trading']['primary'].get(typ, {}).get(h, {})
            if not s:
                continue
            lines.append(f"| {typ} | {h} | {s['markets']} | {s['releases']} | {s['brier_model']:.4f} | {s['brier_market_mid']:.4f} | "
                         f"{s['model_minus_market']:+.4f} ({s['t_release']}) | {s['logloss_model']:.3f} / {s['logloss_market_mid']:.3f} | "
                         f"{p.get('releases', 0)} | {c(p.get('mean_pnl'))} | {p.get('t_release', '—')} | {c(p.get('hit_rate'), 0)} | "
                         f"{c(s['median_spread'])} |")
    fed = res['fed_market_only']
    lines += ['', 'Fed decisions (market only, no free historical futures-implied probabilities): ' +
              '; '.join(f"{h}: {x['markets']} markets / {x['releases']} meetings, Kalshi mid Brier {x['brier_market_mid']}"
                        for h, x in fed.items()) + '.', '',
              '## Verdict per market type', '']
    for typ, v in res['verdict_by_type'].items():
        lines.append(f"- **{typ}**: {v['verdict']} ({v['reason']})")
    snap = [x for x in res['live_snapshot_ai_vs_classical'] if x.get('classical_p') is not None]
    if snap:
        lines += ['', '## Live snapshot: AI forecast vs classical model vs Kalshi (illustration, not evidence)', '',
                  '| market | AI p (band) | classical p | Kalshi bid/ask |', '|---|---:|---:|---:|']
        lines += [f"| {x['market']} | {x['ai_p']:.2f} ({x['ai_band'][0]}–{x['ai_band'][1]}) | {x['classical_p']:.2f} | "
                  f"{x.get('live_bid')}/{x.get('live_ask')} |" for x in snap]
    rec = res['recommendation']
    lines += ['', '## Recommendation', '', f"- **AI forecaster:** {rec['ai_forecaster']}",
              f"- **Classical nowcast scanner:** {rec['classical_scanner']}", '', '## Literature', '']
    lines += [f"- {x['cite']}: {x['finding']} {x['url']}" for x in res['literature']]
    lines += ['', '## Caveats', ''] + [f'- {x}' for x in res['summary']['caveats']]
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--rps', type=float, default=3.3, help='Kalshi requests/second')
    ap.add_argument('--offline', action='store_true', help='use cached downloads only')
    ap.add_argument('--no-live', action='store_true', help='skip the live AI-vs-classical snapshot')
    args = ap.parse_args(argv)
    OFFLINE['on'] = args.offline
    kalshi.LIMITER = kalshi.RateLimiter(args.rps)
    t0 = time.time()

    print('markets ...', flush=True)
    markets, skipped_markets = load_markets()
    print(f'  {len(markets)} markets', flush=True)
    print('models ...', flush=True)
    models = Models(decision_dates(markets))
    print('candles ...', flush=True)
    cndl = {}
    events = defaultdict(list)
    for m in markets:
        events[(m['series'], m['event_ticker'])].append(m)
    for i, ((s, e), ms) in enumerate(sorted(events.items(), key=lambda kv: kv[1][0]['close_time'])):
        cndl.update(event_candles(s, e, ms))
        if (i + 1) % 50 == 0:
            print(f'  {i + 1}/{len(events)} events, {kalshi.STATS}', flush=True)
    df, skipped, checks = observations(markets, cndl, models)
    CACHE.mkdir(parents=True, exist_ok=True)
    df.to_parquet(CACHE / 'observations.parquet', index=False)

    macro = df[df['kind'] != 'fed']
    fed = df[df['kind'] == 'fed']
    contested = macro[macro['mid'].between(0.05, 0.95)]
    scores = by_type(macro, score_table)
    scores_contested = by_type(contested, score_table)
    primary = by_type(macro, lambda g: pnl_stats(trades(g)))
    all_strikes = by_type(macro, lambda g: pnl_stats(trades(g, per_event=False)))
    stress = by_type(macro, lambda g: pnl_stats(trades(g, per_contract_fee=True)))
    diag = {str(th): by_type(macro, lambda g, th=th: pnl_stats(trades(g, theta=th))) for th in THETA_DIAGNOSTIC}
    pooled = {h: pnl_stats(pd.concat([trades(gt) for _, gt in g.groupby('type')])) for h, g in macro.groupby('horizon')}
    pooled_scores = {h: score_table(g) for h, g in macro.groupby('horizon')}
    stability = {}
    for early, g in macro.groupby(macro['release'] < '2024-07-01'):
        for h, gh in g.groupby('horizon'):
            s_ = score_table(gh)
            stability[f"{'2021-07..2024-06' if early else '2024-07..2026-09'}|{h}"] = dict(
                pnl_stats(pd.concat([trades(gt) for _, gt in gh.groupby('type')])),
                brier_model=s_['brier_model'], brier_market_mid=s_['brier_market_mid'])
    calib = {f'{typ}|{h}':{'model': calibration_table(g, 'p'), 'market_mid': calibration_table(g, 'mid')}
             for (typ, h), g in macro.groupby(['type', 'horizon'])}

    vby = {}
    for typ in ('CPI', 'GDP', 'Payrolls', 'Unemployment'):
        per_h = {h: verdict_for(primary.get(typ, {}).get(h, {})) for h in HORIZONS}
        worst = 'edge' if all(v[0] == 'edge' for v in per_h.values()) else \
            'no edge' if any(v[0] == 'no edge' for v in per_h.values()) else 'inconclusive'
        mkt_better = sum(1 for h in HORIZONS if scores.get(typ, {}).get(h, {}).get('model_minus_market', 0) > 0)
        vby[typ] = {'verdict': worst, 'reason': '; '.join(f'{h}: {v[0]}, {v[1]}' for h, v in per_h.items()) +
                    f'; Kalshi mid beats the model on Brier at {mkt_better} of {len(HORIZONS)} horizons'}
    pooled_v = {h: verdict_for(p) for h, p in pooled.items()}
    overall = 'edge' if all(v[0] == 'edge' for v in pooled_v.values()) else \
        'no edge' if any(v[0] == 'no edge' for v in pooled_v.values()) else 'inconclusive'
    n_mkt_better = sum(1 for typ in vby for h in HORIZONS
                       if scores.get(typ, {}).get(h, {}).get('model_minus_market', 0) > 0)
    reason = ('Pooled over all macro types, the pre-declared rule (θ=3c, one trade per release, type and horizon, taker at the ask): ' +
              '; '.join(f'{h}: {v[0]} ({v[1]})' for h, v in pooled_v.items()) +
              f'. The Kalshi mid has a lower Brier score than the classical model in {n_mkt_better} of '
              f'{sum(1 for typ in vby for h in HORIZONS if scores.get(typ, {}).get(h))} type × horizon cells.')

    agree = defaultdict(lambda: [0, 0])
    for ch in checks:
        agree[ch['series']][0] += 1
        agree[ch['series']][1] += int(ch['agree_rounded'])
    err_summary = {}
    for (kind, h), errs in models.errors.items():
        e = np.array([x for _, _, x in errs])
        if len(e):
            err_summary[f'{kind}|{h}d'] = {'n': len(e), 'first': errs[0][1], 'last': errs[-1][1], 'mean': _r(e.mean(), 3),
                                          'sd': _r(e.std(ddof=1), 3), 'mae': _r(np.abs(e).mean(), 3)}
    ev_counts = {s: {'events': int(g['event'].nunique()), 'markets': int(g['ticker'].nunique()),
                     'first_close': g['close'].min(), 'last_close': g['close'].max()} for s, g in df.groupby('series')}
    snapshot = [] if args.no_live or args.offline else live_snapshot(models)

    caveats = [
        'Sample sizes are small: one release per month (per quarter for GDP). The primary rule makes one trade per release, '
        'type and horizon, so its n is the number of releases, not the number of strikes; below 30 traded releases a type is '
        '"inconclusive" by construction. Brier comparisons use every strike but cluster standard errors by release.',
        'Quotes are hourly candle closes (top of book, no size). Fills at the quoted ask/bid are assumed; no slippage, no queue. '
        f'Median staleness {df["stale_h"].median():.1f}h, 90th pct {df["stale_h"].quantile(0.9):.1f}h.',
        'Nowcast vintages: every nowcast is the latest value dated strictly before the decision\'s ET calendar date (Cleveland '
        'Fed daily webchart vintages; GDPNow TrackingArchives; ALFRED vintages as of the day before the decision). This handicaps '
        'the models by up to a day; the 1d decision therefore uses the nowcast from two days before the release.',
        'The Cleveland Fed webchart is the bank\'s own archive of its daily nowcasts; we assume, as the bank states, that it '
        'reports the real-time values (not re-estimated history). The Oct-2025 CPI (government shutdown) has no nowcast.',
        'Payroll and unemployment models are deliberately naive (3-month mean of changes; random walk). No free archive of '
        'the Bloomberg/Reuters consensus exists, and ADP/claims-based nowcasts were not built; a better classical model '
        'for these may exist.',
        'Fed decisions: no free historical record of CME FedWatch / fed funds futures-implied probabilities was found, so the '
        'Fed is scored for the market only.',
        f'Fees: ceil to the cent of 0.07·C·P·(1−P) per order of {ORDER_SIZE} contracts (primary) and per single contract '
        '(stress). Kalshi reports fees to $0.0001 on fills (lab.kalshi.ceil_fee), so the primary costs are slightly '
        'conservative. P&L is per contract held to settlement.',
        'Events whose Kalshi expiration value differs from our official first print by more than one rounding step are '
        'excluded (settlement anomalies, e.g. KXGDP-25OCT30 during the 2025 shutdown); see sample.skipped.',
        'Horizons are anchored on Kalshi close_time, the scheduled release; delayed releases settle later but trading '
        'stops at the scheduled time.',
        'The AI analyst has no settled forecasts yet (first forecasts written 2026-09-25), so its accuracy cannot be '
        'measured directly; the live snapshot is illustration only.',
        'Run history: the first full run (same design) had a rounding bug for payroll floors such as 215999 (found by the '
        'unit test) and clustered by Kalshi event instead of release date; both were fixed and the study re-run once. No '
        'model, threshold, horizon or cost was changed after seeing results; the per-period split is a diagnostic only.',
    ]
    n_ev_macro = int(macro['release'].nunique())
    sample_line = (f"Sample: {len(markets):,} settled markets in {len(events):,} events across {len(SERIES)} series; "
                   f"{len(df):,} market × horizon quotes with a two-sided book ({len(macro):,} macro quotes in "
                   f"{n_ev_macro} releases, {len(fed):,} Fed quotes). Closes {df['close'].min()} to {df['close'].max()}. "
                   f"Decisions {', '.join(HORIZONS)} before the scheduled release.")
    res = {
        'verdict': overall,
        'summary': {'verdict_reason': reason, 'sample_line': sample_line, 'caveats': caveats,
                    'runtime_seconds': round(time.time() - t0), 'kalshi_requests': kalshi.STATS['requests'],
                    'other_requests': HTTP['requests']},
        'method': {
            'models': {
                'CPI': 'Cleveland Fed inflation nowcast (daily real-time vintages per target month; m/m and y/y, headline and core)',
                'GDP': 'Atlanta Fed GDPNow real-time archive (TrackingArchives)',
                'Payrolls': 'mean of last 3 monthly changes, ALFRED PAYEMS real-time vintage',
                'Unemployment': 'last published rate (random walk), ALFRED UNRATE real-time vintage',
                'Fed': 'none (market-only scoring)'},
            'probability': 'P(actual >= yes_threshold(floor, step)), actual = point + e, e from the expanding-window empirical error '
                           'distribution at the same horizon, Gaussian-kernel smoothed (Silverman), clipped to [0.01, 0.99]; '
                           f'COVID targets {COVID[0]}..{COVID[1]} excluded; >= {MIN_ERRORS} errors required',
            'rule': f'taker: YES at ask if p - ask - fee > {THETA}, NO at 1-bid if (1-p) - (1-bid) - fee > {THETA}; one trade '
                    'per release, type and horizon (largest edge across strikes and CPI variants); held to settlement',
            'fees': f'ceil to the cent of 0.07*C*P*(1-P) per order, C={ORDER_SIZE}; stress C=1',
            'horizons_days': HORIZONS, 'error_distributions': err_summary,
        },
        'sample': {'markets': len(markets), 'events': len(events), 'observations': len(df),
                   'observations_by': {f'{t}|{h}': int(n) for (t, h), n in df.groupby(['type', 'horizon']).size().items()},
                   'by_series': ev_counts, 'skipped_markets': skipped_markets, 'skipped': skipped,
                   'kalshi_vs_official_agreement': {k: {'events': v[0], 'agree_after_rounding': v[1]} for k, v in agree.items()},
                   'official_mismatches': [ch for ch in checks if not ch['agree_rounded']]},
        'scores': scores, 'scores_pooled': pooled_scores,
        'scores_contested_5_95': scores_contested,
        'calibration': calib,
        'trading': {'primary': primary, 'pooled_primary': pooled, 'pooled_by_period_diagnostic': stability,'all_strikes_event_clustered': all_strikes,
                    'stress_fee_per_contract': stress, 'theta_diagnostic_not_selected': diag},
        'verdict_by_type': vby,
        'fed_market_only': {h: score_table(g.assign(p=g['mid'])) for h, g in fed.groupby('horizon')},
        'live_snapshot_ai_vs_classical': snapshot,
        'recommendation': RECOMMENDATION,
        'literature': LITERATURE,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / 'kalshi_nowcast.json').write_text(json.dumps(res, indent=1, default=str))
    write_markdown(res, RESULTS / 'kalshi_nowcast.md')
    print(f'verdict: {overall} — {reason}')
    print(f'wrote {RESULTS / "kalshi_nowcast.json"} in {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()
