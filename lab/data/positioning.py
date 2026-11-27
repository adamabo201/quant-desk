"""Free positioning data keyed by its publication date (#2467): FINRA daily short-sale volume and equity short
interest, SEC fails-to-deliver and CFTC Commitments of Traders. All four are tier 1 (the self-regulator, the regulator
or the agency that compiles them), keyless and free.

Every row carries ``as_of`` (the trade, settlement or report date its numbers describe), ``available_at`` (the UTC
instant from which research may use it) and is indexed by ``published`` (``available_at``'s New York date). ``known``
keeps the rows available at an instant; ``daily`` lines a column up on a session index, each session seeing only what
was available at its close (a bare date means that day's NYSE close, the desk's decision time). No file states when it
was published, so each dataset's ``available_at`` is the source's own release rule, made conservative where the rule
is loose (measured 2026-11-13):

* ``short_volume`` (FINRA daily short sale volume files, Consolidated NMS, since 2018-08-01): "FINRA posts the Daily
  Short Sale Volume Files ... no later than 6:00:00pm ET of the same day on the relevant trade date" -> the trade date
  at 18:00 ET (the 2026-11-12 file was modified 17:18 ET). The files hold trades reported to a FINRA facility (TRF,
  ADF, ORF), so ``total_volume`` is off-exchange volume, not the consolidated tape; volumes are fractional (fractional
  shares).
* ``short_interest`` (FINRA equity short interest, every exchange-listed and OTC equity, the API's rolling five years:
  settlement 2020-04-15 on): "provided for publication on the 7th business day after the reporting settlement date",
  no hour given -> the end (23:59:59 ET) of the 7th business day, counted on ``_market_closed`` (US federal holidays,
  NYSE holidays and unscheduled closures together: a superset of FINRA's closed days, so the count can only land late).
* ``fails`` (SEC fails-to-deliver, quarterly files 2004-2009Q2, then half-months): "The first half of a given month is
  available at the end of the month. The second half ... at about the 15th of the next month. We cannot guarantee that
  the data will be posted by a particular date." The file's HTTP Last-Modified is its posting time from 2021 on (the
  2021-2026 halves land on the 29th-3rd and the 15th-18th), but SEC re-uploaded every older file on 2020-12-19, and
  some halves come very late (2025-11 H2 and 2026-01 H1 on 2026-02-05; 2026-09 H1 to 2026-10 H1 on 2026-11-09).
  So: Last-Modified when it falls after the period ends and within ``FTD_MODIFIED_WINDOW_DAYS`` of it (a later
  re-upload can only make it late), else the rule with a margin: the ``FTD_A_DAY``th of the next month for a first
  half, the ``FTD_B_DAY``th for a second half, ``FTD_QUARTER_LAG_DAYS`` after a quarter, pushed past a federal
  shutdown (``SHUTDOWNS``) by ``FTD_SHUTDOWN_MARGIN_DAYS``; the end of that day.
* ``cot`` (CFTC Commitments of Traders, futures only: legacy since 1986, disaggregated and financial futures since
  2006): "generally published each Friday at 3:30 pm Eastern Time" from "the immediately preceding Tuesday", and
  "Federal holidays may delay release by one or two days" -> the Friday of the report week at 15:30 ET, or the next
  federal business day when a federal holiday or closure falls on its Wednesday to Friday (this reproduces every
  holiday release on CFTC's 2026 schedule). CFTC's Historical Special Announcements give the exceptions, in
  ``COT_PUBLISHED`` (the 2025 shutdown catch-up and the 2023 ION incident, exact) and ``COT_BACKLOGS`` (the 2013 and
  2018-19 shutdowns, announced only as rolling: dated the day each backlog cleared). No release dates survive before
  2004 (CFTC's FAQ), so a report dated earlier is taken as available ``COT_EARLY_LAG_DAYS`` after it (an assumption).

Fair access: FINRA's CDN and CFTC refuse urllib's default User-Agent and get ``lab.data.loaders.UA``; SEC gets
``lab.data.filings.UA``'s User-Agent (owner, 2026-11-13). Each host has a ``lab.data.alt`` limiter (``RATES``) and one
refresh call sends at most ``budget`` requests (default ``MAX_REQUESTS``; the rest are reported ``skipped``). No key.

Cache, under ``<lab.data.loaders.CACHE>/positioning/<dataset>`` (``data/`` is not committed): one parquet per source
file (a trade day, a settlement month, a half-month or quarter, a report year), with ``available_at`` computed at
fetch time and ``attrs`` naming the URL, the raw body's sha256, Last-Modified and ``fetched_at``; ``absent.json`` (files
the source does not have: a holiday, a half not posted yet) and ``state.json`` (the last refresh). A write goes to a
temporary file renamed over the target; a failed fetch or a body that does not parse never replaces a good file: it is
reported (``failed``) and the old file stays. Past files are kept; the open period (the current COT year, a short
interest month within ``SI_REVISION_DAYS``) is refetched once older than ``REFETCH_HOURS``. Reads never touch the
network: no cache raises LookupError, and ``attrs['stale']`` is set when no clean refresh ran within ``STALE_HOURS``.
Each refresh appends one receipt (kind ``RECEIPT_KIND``) through ``lab.data.receipts.append``.

CLI: ``python -m lab.data.positioning refresh short-volume --start 2026-11-02 --end 2026-11-12`` (datasets
short-volume, short-interest, fails, cot [--report legacy|disaggregated|tff]), ``show <dataset> [--symbol X] [--at DATE]``.
"""
from __future__ import annotations

import argparse
import csv
import email.utils
import gzip
import hashlib
import io
import json
import re
import secrets
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from pandas.tseries.holiday import GoodFriday, USFederalHolidayCalendar

from lab.calendars import nyse
from lab.core import fsio
from lab.core.clock import now as _now
from lab.data import alt, filings, receipts
from lab.data import loaders as data

NY = ZoneInfo('America/New_York')
SV_URL = 'https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day:%Y%m%d}.txt'
SV_FIRST = date(2018, 8, 1)
SV_HOUR = (18, 0)
SI_URL = 'https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest'
SI_FIRST = date(2020, 4, 1)
SI_PAGE = 5000
SI_BUSINESS_DAYS = 7
SI_REVISION_DAYS = 45
SI_MONTH_REQUESTS = 12            # a month: one count, then two settlement dates of ~22,500 rows (~5 pages each)
FTD_URLS = ('https://www.sec.gov/files/data/fails-deliver-data/',
            'https://www.sec.gov/files/data/frequently-requested-foia-document-fails-deliver-data/')
FTD_FIRST_HALF = (2009, 7)        # half-month files from here; quarterly ones (2004Q1-2009Q2) before
FTD_A_DAY, FTD_B_DAY = 7, 22      # rule: a first half by the 7th of the next month, a second half by the 22nd
FTD_QUARTER_LAG_DAYS = 92
FTD_MODIFIED_WINDOW_DAYS = 180
FTD_SHUTDOWN_MARGIN_DAYS = 30
COT_BASE = 'https://www.cftc.gov/files/dea/history/'
COT_FILES = {  # report: (history zip and the years it serves, yearly zip pattern)
    'legacy': (None, 'deacot{year}.zip'),
    'disaggregated': (('fut_disagg_txt_hist_2006_2016.zip', 2006, 2009), 'fut_disagg_txt_{year}.zip'),
    'tff': (('fin_fut_txt_2006_2016.zip', 2006, 2009), 'fut_fin_txt_{year}.zip')}
COT_FIRST = {'legacy': 1986, 'disaggregated': 2006, 'tff': 2006}
COT_HOUR = (15, 30)
COT_RULE_FROM = date(2004, 1, 1)
COT_EARLY_LAG_DAYS = 21
COT_PUBLISHED = {  # report as-of date -> actual release, CFTC Historical Special Announcements
    **{a: p for a, p in (
        ('2025-09-30', '2025-11-19'), ('2025-10-07', '2025-11-21'), ('2025-10-14', '2025-11-25'),
        ('2025-10-21', '2025-12-02'), ('2025-10-28', '2025-12-05'), ('2025-11-04', '2025-12-09'),
        ('2025-11-10', '2025-12-10'), ('2025-11-18', '2025-12-12'), ('2025-11-25', '2025-12-15'),
        ('2025-12-02', '2025-12-17'), ('2025-12-09', '2025-12-19'), ('2025-12-16', '2025-12-23'),
        ('2025-12-23', '2025-12-29'))},                                   # lapse in appropriations, 2025-12-09 table
    **{a: p for a, p in (
        ('2023-01-31', '2023-02-24'), ('2023-02-07', '2023-03-03'), ('2023-02-14', '2023-03-08'),
        ('2023-02-21', '2023-03-10'), ('2023-02-28', '2023-03-14'), ('2023-03-07', '2023-03-16'),
        ('2023-03-14', '2023-03-21'))},                                   # ION cyber incident
    '2014-12-23': '2014-12-30'}                                           # Dec 25-26 2014 closures
COT_BACKLOGS = (('2013-10-01', '2013-10-29', '2013-11-08'), ('2018-12-22', '2019-02-26', '2019-03-08'))
SHUTDOWNS = (('2013-10-01', '2013-10-16'), ('2018-12-22', '2019-01-25'), ('2025-10-01', '2025-11-12'))
FEDERAL_CLOSURES = frozenset({  # federal offices closed by executive order or a national day of mourning
    '2007-01-02', '2012-10-29', '2012-10-30', '2012-12-24', '2014-12-26', '2015-12-24', '2018-12-05', '2018-12-24',
    '2019-12-24', '2020-12-24', '2024-12-24', '2025-01-09'})
RATES = {'finra': 4.0, 'sec': 8.0, 'cftc': 2.0}
MAX_REQUESTS = 1000
TIMEOUT = 120
REFETCH_HOURS = 24
STALE_HOURS = {'short_volume': 36, 'short_interest': 24 * 8, 'fails': 24 * 20, 'cot': 24 * 8}
ABSENT_FINAL_DAYS = 10            # a file still absent this long after its period is not asked for again
RECEIPT_KIND = 'positioning'
RECEIPT_SCHEMA = 'lab.data.positioning.receipt/1'
RECEIPT_FILES = 100
_LICENCE = 'US public data, free; no key'
SOURCES = {
    'short_volume': {'provider': 'FINRA', 'tier': 1, 'endpoint': SV_URL, 'licence': _LICENCE, 'cost_usd_month': 0,
                     'page': 'https://www.finra.org/finra-data/browse-catalog/short-sale-volume-data/'
                             'daily-short-sale-volume-files'},
    'short_interest': {'provider': 'FINRA', 'tier': 1, 'endpoint': SI_URL, 'licence': _LICENCE, 'cost_usd_month': 0,
                       'page': 'https://www.finra.org/finra-data/browse-catalog/equity-short-interest'},
    'fails': {'provider': 'SEC', 'tier': 1, 'endpoint': FTD_URLS[0], 'licence': _LICENCE + '; SEC fair access',
              'cost_usd_month': 0, 'page': 'https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data'},
    'cot': {'provider': 'CFTC', 'tier': 1, 'endpoint': COT_BASE, 'licence': _LICENCE, 'cost_usd_month': 0,
            'page': 'https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm'}}
DATASETS = tuple(SOURCES)
_LIMITS = {host: alt._RateLimit(rate) for host, rate in RATES.items()}
_HEADERS = {'finra': data.UA, 'sec': {'User-Agent': filings.UA['User-Agent']}, 'cftc': data.UA}
_ABSENT_CODES = {'finra': (403, 404), 'sec': (404,), 'cftc': (404,)}   # FINRA's CDN answers 403 for a missing day


class _Absent(Exception):
    """The source has no such file (an HTTP status in ``_ABSENT_CODES``); not a failure."""


# ------------------------------------------------------------------ publication rules

@lru_cache(maxsize=None)
def _federal_closed() -> np.ndarray:
    days = USFederalHolidayCalendar().holidays('1985-01-01', '2035-12-31')
    return np.array(sorted({d.date().isoformat() for d in days} | FEDERAL_CLOSURES), dtype='datetime64[D]')


@lru_cache(maxsize=None)
def _market_closed() -> np.ndarray:
    """Federal closed days, Good Friday and the NYSE calendar's closures: every day FINRA might not count."""
    good_friday = {d.date().isoformat() for d in GoodFriday.dates('1985-01-01', '2035-12-31')}
    extra = good_friday | set(nyse.HOLIDAYS) | {str(d) for d in _federal_closed()}
    return np.array(sorted(extra), dtype='datetime64[D]')


def _at(day: date, hour: int, minute: int, second: int = 0) -> pd.Timestamp:
    return pd.Timestamp(datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=NY)).tz_convert('UTC')


def _end_of(day: date) -> pd.Timestamp:
    return _at(day, 23, 59, 59)


def _busday(d: date, offset: int, holidays: np.ndarray) -> date:
    return np.busday_offset(np.datetime64(d, 'D'), offset, roll='forward', holidays=holidays).astype(date)


def short_volume_available(trade_day: date) -> pd.Timestamp:
    """FINRA posts a trade day's file by 18:00 ET that day."""
    return _at(trade_day, *SV_HOUR)


def short_interest_available(settlement: date) -> pd.Timestamp:
    """The end of the 7th business day after the settlement date (``_market_closed`` days not counted)."""
    return _end_of(_busday(settlement, SI_BUSINESS_DAYS, _market_closed()))


def _period_end(period: str) -> date:
    y, rest = int(period[:4]), period[4:]
    if rest.startswith('q'):
        q = int(rest[1])
        return date(y + (q == 4), 1 if q == 4 else 3 * q + 1, 1) - timedelta(days=1)
    m = int(rest[:2])
    if rest[2] == 'a':
        return date(y, m, 15)
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def fails_available(period: str, last_modified: str | None = None) -> pd.Timestamp:
    """When a fails-to-deliver file (``200907a``, ``2004q1``) was public: its Last-Modified when credible, else the
    rule with its margins (module doc)."""
    end = _period_end(period)
    if last_modified:
        try:
            lm = pd.Timestamp(email.utils.parsedate_to_datetime(last_modified)).tz_convert('UTC')
        except (TypeError, ValueError):
            lm = None
        if lm is not None and end < lm.tz_convert(NY).date() <= end + timedelta(days=FTD_MODIFIED_WINDOW_DAYS):
            return lm
    if period[4] == 'q':
        due = end + timedelta(days=FTD_QUARTER_LAG_DAYS)
    else:
        nxt = date(end.year + (end.month == 12), end.month % 12 + 1, 1)
        due = nxt.replace(day=FTD_A_DAY if period.endswith('a') else FTD_B_DAY)
    for lo, hi in SHUTDOWNS:
        if date.fromisoformat(lo) <= due <= date.fromisoformat(hi):
            due = date.fromisoformat(hi) + timedelta(days=FTD_SHUTDOWN_MARGIN_DAYS)
    return _end_of(_busday(due, 0, _federal_closed()))


def cot_available(as_of: date) -> pd.Timestamp:
    """When the COT report dated ``as_of`` (a Tuesday, or the Monday of a holiday week) was released (module doc)."""
    key = as_of.isoformat()
    if key in COT_PUBLISHED:
        return _at(date.fromisoformat(COT_PUBLISHED[key]), *COT_HOUR)
    for lo, hi, published in COT_BACKLOGS:
        if lo <= key <= hi:
            return _at(date.fromisoformat(published), *COT_HOUR)
    if as_of < COT_RULE_FROM:
        return _end_of(as_of + timedelta(days=COT_EARLY_LAG_DAYS))
    friday = as_of + timedelta(days=(4 - as_of.weekday()) % 7)
    closed = _federal_closed()
    week = np.arange(np.datetime64(friday - timedelta(days=2), 'D'), np.datetime64(friday + timedelta(days=1), 'D'))
    release = _busday(friday + timedelta(days=1), 0, closed) if np.isin(week, closed).any() else friday
    return _at(release, *COT_HOUR)


def _stamp(df: pd.DataFrame, available: pd.Series) -> pd.DataFrame:
    """Add ``available_at`` and index by ``published`` (its New York date), sorted."""
    df = df.copy()
    df['available_at'] = pd.DatetimeIndex(list(available)).tz_convert('UTC').as_unit('ns')
    published = df['available_at'].dt.tz_convert(NY).dt.tz_localize(None).dt.normalize()
    df.index = pd.DatetimeIndex(published, name='published')
    return df.sort_values(['available_at', 'as_of'], kind='stable')


# ------------------------------------------------------------------ parsing

SV_COLUMNS = ('as_of', 'symbol', 'short_volume', 'short_exempt_volume', 'total_volume', 'markets')
SI_FIELDS = {'settlementDate': 'as_of', 'symbolCode': 'symbol', 'issueName': 'issue_name', 'marketClassCode': 'market',
             'currentShortPositionQuantity': 'short_interest', 'previousShortPositionQuantity': 'previous_short_interest',
             'changePreviousNumber': 'change', 'changePercent': 'change_pct',
             'averageDailyVolumeQuantity': 'avg_daily_volume', 'daysToCoverQuantity': 'days_to_cover',
             'revisionFlag': 'revision_flag', 'stockSplitFlag': 'split_flag'}
FTD_COLUMNS = ('as_of', 'cusip', 'symbol', 'fails', 'description', 'price')
_SI_TEXT = ('symbol', 'issue_name', 'market', 'revision_flag', 'split_flag')


def parse_short_volume(raw: bytes) -> pd.DataFrame:
    """A FINRA daily short sale volume file (pipe-delimited, a header, a trailing record count). Raises ValueError on
    a missing header, no rows or a count that does not match (a truncated file)."""
    lines = [ln for ln in raw.decode('latin-1').splitlines() if ln.strip()]
    if not lines or not lines[0].startswith('Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market'):
        raise ValueError('not a FINRA short sale volume file')
    trailer = int(lines.pop()) if lines[-1].strip().isdigit() else None
    rows = [ln.split('|') for ln in lines[1:]]
    if not rows or (trailer is not None and trailer != len(rows)):
        raise ValueError(f'{len(rows)} rows against a trailer count of {trailer}')
    df = pd.DataFrame(rows, columns=list(SV_COLUMNS))
    df['as_of'] = pd.to_datetime(df['as_of'], format='%Y%m%d')
    for col in ('short_volume', 'short_exempt_volume', 'total_volume'):
        df[col] = pd.to_numeric(df[col], errors='raise').astype('float64')
    return df


def parse_short_interest(records: list) -> pd.DataFrame:
    """Records of FINRA's consolidatedShortInterest dataset, renamed (``SI_FIELDS``)."""
    df = pd.DataFrame([{k: r.get(k) for k in SI_FIELDS} for r in records or []], columns=list(SI_FIELDS))
    df = df.rename(columns=SI_FIELDS)
    df['as_of'] = pd.to_datetime(df['as_of'], format='%Y-%m-%d')
    for col in set(SI_FIELDS.values()) - {'as_of', *_SI_TEXT}:
        df[col] = pd.to_numeric(df[col], errors='coerce').astype('float64')
    for col in _SI_TEXT:
        df[col] = df[col].astype('string')
    return df.dropna(subset=['as_of', 'symbol'])


def parse_fails(raw: bytes) -> pd.DataFrame:
    """Every pipe-delimited member of a fails-to-deliver zip; the trailer's record count, when present, must match."""
    rows, trailer = [], 0
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for member in z.namelist():
            for ln in z.read(member).decode('latin-1').splitlines():
                parts = ln.split('|')
                if m := re.match(r'Trailer record count\s+(\d+)', ln.strip()):
                    trailer += int(m.group(1))
                elif len(parts) >= 6 and re.fullmatch(r'\d{8}', parts[0].strip()):
                    rows.append([p.strip() for p in parts[:6]])
    if not rows or (trailer and trailer != len(rows)):
        raise ValueError(f'{len(rows)} rows against a trailer count of {trailer}')
    df = pd.DataFrame(rows, columns=list(FTD_COLUMNS))
    df['as_of'] = pd.to_datetime(df['as_of'], format='%Y%m%d')
    df['fails'] = pd.to_numeric(df['fails'], errors='coerce').astype('float64')
    df['price'] = pd.to_numeric(df['price'], errors='coerce').astype('float64')
    return df


def _snake(name: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', name.strip().lower()).strip('_')


def parse_cot(raw: bytes) -> pd.DataFrame:
    """Every comma-separated member of a CFTC COT zip (legacy, disaggregated or TFF, futures only): columns in
    snake case, ``as_of`` from the YYYY-MM-DD report date, ``code`` and ``market`` named, every all-numeric column
    as float64 ('.' is blank)."""
    frames = []
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for member in z.namelist():
            reader = csv.reader(io.StringIO(z.read(member).decode('latin-1')))
            header = [_snake(h) for h in next(reader, [])]
            day = next((h for h in header if h.endswith('yyyy_mm_dd')), None)
            if day is None or 'cftc_contract_market_code' not in header:
                continue
            body = [r for r in reader if len(r) == len(header)]
            frames.append(pd.DataFrame(body, columns=header).rename(columns={
                day: 'as_of', 'cftc_contract_market_code': 'code', 'market_and_exchange_names': 'market'}))
    if not frames:
        raise ValueError('no COT table in the zip')
    df = pd.concat(frames, ignore_index=True).apply(lambda s: s.str.strip())
    if df.empty:
        raise ValueError('the COT table held no rows')
    cols = {}
    for col in df.columns:
        s = df[col]
        if col == 'as_of':
            s = pd.to_datetime(s, format='%Y-%m-%d')
        elif col not in ('code', 'market'):
            blank = s.isin(['', '.'])
            num = pd.to_numeric(s.where(~blank), errors='coerce')
            s = num.astype('float64') if num.notna().sum() == (~blank).sum() else s
        cols[col] = s
    return pd.DataFrame(cols)


# ------------------------------------------------------------------ fetching and the cache

def _today() -> date:
    return _now().astimezone(NY).date()


def _root(dataset: str, root: Path | None = None) -> Path:
    return Path(root) if root else data.CACHE / 'positioning' / dataset


def _get(url: str, headers: dict, body: bytes | None = None) -> tuple[bytes, dict]:
    """One request; (body, lower-cased headers). Raises on any failure."""
    req = urllib.request.Request(url, headers=headers, data=body)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw, head = r.read(), {k.lower(): v for k, v in r.headers.items()}
    return (gzip.decompress(raw) if head.get('content-encoding') == 'gzip' else raw), head


def _fetch(host: str, url: str, headers: dict | None = None, body: bytes | None = None) -> tuple[bytes, dict]:
    _LIMITS[host].wait()
    try:
        return _get(url, {**_HEADERS[host], **(headers or {})}, body)
    except urllib.error.HTTPError as e:
        if e.code in _ABSENT_CODES[host]:
            raise _Absent(f'HTTP {e.code}') from e
        raise


def _write_atomic(path: Path, blob: bytes) -> None:
    """``blob`` to ``path`` through ``lab.core.fsio`` (no fsync, as before #2186); the tests stamp its mtime."""
    fsio.write_atomic(path, blob, fsync=False)


def _store(path: Path, df: pd.DataFrame, **attrs) -> str:
    df = df.copy()
    df.attrs = {**attrs, 'fetched_at': _now().isoformat(timespec='seconds')}
    buf = io.BytesIO()
    df.to_parquet(buf)
    blob = buf.getvalue()
    _write_atomic(path, blob)
    return hashlib.sha256(blob).hexdigest()


def _age_hours(path: Path) -> float | None:
    try:
        return (_now().timestamp() - path.stat().st_mtime) / 3600
    except FileNotFoundError:
        return None


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


class _Run:
    """One refresh call: its budget, the absent list, the per-file outcomes, the receipt and ``state.json``."""

    def __init__(self, dataset: str, directory: Path, budget: int, refresh: bool):
        self.dataset, self.dir, self.budget, self.refresh = dataset, directory, budget, refresh
        self.absent = _read_json(self.dir / 'absent.json')
        self.files: dict[str, dict] = {}
        self.started = _now()

    def due(self, key: str, final_after: date, refetch_until: date | None = None, cost: int = 1) -> bool:
        """Whether ``key`` should be fetched, recording fresh, absent and skipped files. A cached file is refetched
        only while today is on or before ``refetch_until`` and it is older than ``REFETCH_HOURS``; an absent one is
        asked for again once a day until it was still absent after ``final_after``. ``cost`` requests are budgeted."""
        age = _age_hours(self.dir / f'{key}.parquet')
        if age is not None and not self.refresh and (refetch_until is None or _today() > refetch_until
                                                     or age < REFETCH_HOURS):
            self.files[key] = {'outcome': 'fresh'}
            return False
        checked = self.absent.get(key)
        if checked and not self.refresh and (checked >= _today().isoformat() or checked > final_after.isoformat()):
            self.files[key] = {'outcome': 'absent', 'checked': checked}
            return False
        if self.budget < cost:
            self.files[key] = {'outcome': 'skipped', 'error': 'budget'}
            return False
        self.budget -= cost
        return True

    def one(self, key: str, url: str, fetch, build) -> None:
        """``fetch()`` -> (raw, headers); ``build(raw, headers)`` -> a stamped frame. A failure keeps the old file."""
        try:
            raw, head = fetch()
            df = build(raw, head)
            if df.empty:
                raise ValueError('the body held no rows')
        except _Absent as e:
            self.absent[key] = _today().isoformat()
            self.files[key] = {'outcome': 'absent', 'url': url, 'error': str(e)}
            return
        except Exception as e:  # noqa: BLE001 - reported; the old file stays
            self.files[key] = {'outcome': 'failed', 'url': url, 'error': f'{type(e).__name__}: {e}'[:300],
                               'cache_age_hours': _age_hours(self.dir / f'{key}.parquet')}
            return
        self.absent.pop(key, None)
        raw_sha = hashlib.sha256(raw).hexdigest()
        sha = _store(self.dir / f'{key}.parquet', df, source_url=url, raw_sha256=raw_sha,
                     last_modified=head.get('last-modified'))
        self.files[key] = {'outcome': 'ok', 'url': url, 'rows': len(df), 'raw_sha256': raw_sha, 'raw_bytes': len(raw),
                           'output_sha256': sha, 'last_modified': head.get('last-modified'),
                           'published_min': str(df.index.min().date()), 'published_max': str(df.index.max().date())}

    def finish(self) -> dict:
        counts = {k: sum(f['outcome'] == k for f in self.files.values())
                  for k in ('ok', 'fresh', 'absent', 'failed', 'skipped')}
        outcome = 'failed' if counts['failed'] and not counts['ok'] else 'partial' if counts['failed'] else 'ok'
        out = {'dataset': self.dataset, 'outcome': outcome, **counts, 'files': self.files}
        self.dir.mkdir(parents=True, exist_ok=True)
        _write_atomic(self.dir / 'absent.json', json.dumps(self.absent, indent=0, sort_keys=True).encode())
        state = _read_json(self.dir / 'state.json')
        state.update(last_refresh=self.started.isoformat(timespec='seconds'), last_outcome=outcome, last_counts=counts)
        if outcome == 'ok':
            state['last_clean_refresh'] = self.started.isoformat(timespec='seconds')
        _write_atomic(self.dir / 'state.json', json.dumps(state, indent=1).encode())
        self._receipt(out)
        return out

    def _receipt(self, out: dict) -> None:
        """Append one receipt; a receipt problem is printed and never stops a refresh."""
        if not receipts.enabled():
            return
        listed = {k: v for k, v in self.files.items() if v['outcome'] != 'fresh'}
        try:
            receipts.append(data.CACHE / 'receipts', {
                'schema': RECEIPT_SCHEMA, 'kind': RECEIPT_KIND, 'symbol': self.dataset,
                'id': f'pos-{self.started:%Y%m%dT%H%M%S}Z-{secrets.token_hex(5)}',
                'recorded_at': _now().isoformat(timespec='milliseconds'), 'source': SOURCES[self.dataset],
                'started_at': self.started.isoformat(timespec='seconds'),
                **{k: v for k, v in out.items() if k != 'files'},
                'files': dict(sorted(listed.items())[-RECEIPT_FILES:]), 'files_listed': min(len(listed), RECEIPT_FILES)})
        except Exception as e:  # noqa: BLE001 - a receipt must never fail the refresh
            print(f'positioning: receipt not written: {e!r}', file=sys.stderr)


def _build_short_volume(raw: bytes, head: dict) -> pd.DataFrame:
    df = parse_short_volume(raw)
    return _stamp(df, df['as_of'].dt.date.map(short_volume_available))


def _build_short_interest(raw: bytes, head: dict) -> pd.DataFrame:
    df = parse_short_interest(json.loads(raw))
    return _stamp(df, df['as_of'].dt.date.map(short_interest_available))


def _build_fails(period: str, raw: bytes, head: dict) -> pd.DataFrame:
    df = parse_fails(raw).assign(period=period)
    return _stamp(df, pd.Series([fails_available(period, head.get('last-modified'))] * len(df)))


def _day(x) -> date:
    return x if isinstance(x, date) and not isinstance(x, datetime) else pd.Timestamp(x).date()


def refresh_short_volume(start, end=None, root: Path | None = None, budget: int = MAX_REQUESTS,
                         refresh: bool = False) -> dict:
    """FINRA's Consolidated NMS file for every weekday from ``start`` to ``end`` (default today), one parquet each."""
    run = _Run('short_volume', _root('short_volume', root), budget, refresh)
    lo, hi = max(_day(start), SV_FIRST), _day(end or _today())
    for d in pd.bdate_range(lo, hi):
        day = d.date()
        if not run.due(f'{day:%Y%m%d}', day + timedelta(days=ABSENT_FINAL_DAYS)):
            continue
        url = SV_URL.format(day=day)
        run.one(f'{day:%Y%m%d}', url, lambda u=url: _fetch('finra', u), _build_short_volume)
    return run.finish()


def settlement_dates(month: pd.Period) -> list[date]:
    """FINRA's two reporting settlement dates of ``month``: the 15th (or the business day before) and the month's last
    business day. A Dec 31 that is only a federal observance of New Year's Day is a settlement day."""
    closed = np.array([d for d in _market_closed() if not str(d).endswith('-12-31')], dtype='datetime64[D]')
    days = (date(month.year, month.month, 15), month.end_time.date())
    return [np.busday_offset(np.datetime64(d, 'D'), 0, roll='backward', holidays=closed).astype(date) for d in days]


def _si_query(q: dict) -> tuple[list, dict]:
    raw, head = _fetch('finra', SI_URL, {'Accept': 'application/json', 'Content-Type': 'application/json'},
                       json.dumps(q).encode())
    return (json.loads(raw) if raw.strip() else []), head


def _si_month(month: pd.Period) -> tuple[bytes, dict]:
    """Every record of ``month``'s settlement dates: one EQUAL query per date, sorted by symbol so the pages are stable
    (FINRA sorts only under an EQUAL filter on its partition key). Raises unless they add up to the month's
    Record-Total (a wrong settlement date shows there) and are unique per date, symbol and market."""
    rng = [{'fieldName': 'settlementDate', 'startDate': str(month.start_time.date()),
            'endDate': str(month.end_time.date())}]
    _, head = _si_query({'limit': 1, 'dateRangeFilters': rng})
    total = int(head.get('record-total') or 0)
    records = []
    for day in settlement_dates(month):
        offset = 0
        while True:
            page, _ = _si_query({'limit': SI_PAGE, 'offset': offset, 'sortFields': ['symbolCode'], 'compareFilters': [
                {'compareType': 'EQUAL', 'fieldName': 'settlementDate', 'fieldValue': str(day)}]})
            records += page
            offset += SI_PAGE
            if len(page) < SI_PAGE:
                break
    if not total and not records:
        raise _Absent('no settlement date published in the month yet')
    keys = {(r.get('settlementDate'), r.get('symbolCode'), r.get('marketClassCode')) for r in records}
    if len(records) != total or len(keys) != len(records):
        raise ValueError(f'{len(records)} records ({len(keys)} unique) on {settlement_dates(month)} against the '
                         f"month's Record-Total of {total}")
    return json.dumps(records).encode(), head


def refresh_short_interest(start=None, end=None, root: Path | None = None, budget: int = MAX_REQUESTS,
                           refresh: bool = False) -> dict:
    """FINRA consolidated short interest for every settlement month from ``start`` (default ``SI_FIRST``) to ``end``,
    one parquet per month; a month whose last day is within ``SI_REVISION_DAYS`` is refetched once a day (revisions)."""
    run = _Run('short_interest', _root('short_interest', root), budget, refresh)
    lo, hi = max(_day(start or SI_FIRST), SI_FIRST), _day(end or _today())
    for month in pd.period_range(lo, hi, freq='M'):
        last = month.end_time.date()
        until = last + timedelta(days=SI_REVISION_DAYS)
        if not run.due(f'{month:%Y%m}', until, refetch_until=until, cost=SI_MONTH_REQUESTS):
            continue
        run.one(f'{month:%Y%m}', SI_URL, lambda m=month: _si_month(m), _build_short_interest)
    return run.finish()


def _fails_periods(lo: date, hi: date) -> list[str]:
    out = []
    for q in pd.period_range(max(lo, date(2004, 1, 1)), min(hi, date(2009, 6, 30)), freq='Q'):
        out.append(f'{q.year}q{q.quarter}')
    for m in pd.period_range(max(lo, date(*FTD_FIRST_HALF, 1)), hi, freq='M'):
        out += [f'{m:%Y%m}a', f'{m:%Y%m}b']
    return out


def _fails_get(period: str) -> tuple[bytes, dict]:
    name = f'cnsp_sec_fails_{period}.zip' if period[4] == 'q' else f'cnsfails{period}.zip'
    for i, base in enumerate(FTD_URLS):
        try:
            return _fetch('sec', base + name)
        except _Absent:
            if i == len(FTD_URLS) - 1:
                raise
    raise AssertionError('unreachable')


def refresh_fails(start, end=None, root: Path | None = None, budget: int = MAX_REQUESTS, refresh: bool = False) -> dict:
    """SEC fails-to-deliver files covering ``start`` to ``end`` (quarters before 2009-07, half-months after)."""
    run = _Run('fails', _root('fails', root), budget, refresh)
    for period in _fails_periods(_day(start), _day(end or _today())):
        if not run.due(period, _period_end(period) + timedelta(days=FTD_MODIFIED_WINDOW_DAYS)):
            continue
        run.one(period, FTD_URLS[0], lambda p=period: _fails_get(p),
                lambda raw, head, p=period: _build_fails(p, raw, head))
    return run.finish()


def _cot_files(report: str, lo: int, hi: int) -> list[tuple[str, str, int, int]]:
    """(cache key, URL, first year, last year) of the zips covering ``lo``..``hi``."""
    hist, yearly = COT_FILES[report]
    out, years = [], range(max(lo, COT_FIRST[report]), hi + 1)
    if hist and any(y <= hist[2] for y in years):
        out.append(('hist', COT_BASE + hist[0], hist[1], hist[2]))
    out += [(str(y), COT_BASE + yearly.format(year=y), y, y) for y in years if not (hist and y <= hist[2])]
    return out


def refresh_cot(report: str = 'legacy', start: int | None = None, end: int | None = None, root: Path | None = None,
                budget: int = MAX_REQUESTS, refresh: bool = False) -> dict:
    """CFTC futures-only COT archives for report years ``start``..``end`` (default: the report's first year to now);
    the current year is refetched once a day."""
    if report not in COT_FILES:
        raise ValueError(f'report must be one of {sorted(COT_FILES)}, not {report!r}')
    run = _Run('cot', _root('cot', root) / report, budget, refresh)
    this_year = _today().year
    for key, url, y0, y1 in _cot_files(report, start or COT_FIRST[report], end or this_year):
        last = date(y1, 12, 31)
        if not run.due(key, last + timedelta(days=ABSENT_FINAL_DAYS), refetch_until=last + timedelta(days=14)):
            continue

        def build(raw, head, y0=y0, y1=y1):
            df = parse_cot(raw)
            df = df[df['as_of'].dt.year.between(y0, y1)].copy()
            df['report'] = report
            return _stamp(df, df['as_of'].dt.date.map(cot_available))
        run.one(key, url, lambda u=url: _fetch('cftc', u), build)
    return run.finish()


# ------------------------------------------------------------------ reading (cache only, never the network)

def _load(dataset: str, directory: Path, keep=lambda stem: True, filters=None) -> pd.DataFrame:
    files = sorted(p for p in directory.glob('*.parquet') if keep(p.stem))
    if not files:
        raise LookupError(f'no {dataset} cache in {directory} '
                          f'(python -m lab.data.positioning refresh {dataset.replace("_", "-")})')
    frames = [pd.read_parquet(f, filters=filters) for f in files]
    df = pd.concat([f for f in frames if not f.empty] or frames[:1])
    df = df.sort_values(['available_at', 'as_of'], kind='stable')
    state = _read_json(directory / 'state.json')
    clean = state.get('last_clean_refresh')
    age = (_now() - datetime.fromisoformat(clean)).total_seconds() / 3600 if clean else None
    df.attrs = {'dataset': dataset, 'source': SOURCES[dataset], 'files': len(files), 'last_clean_refresh': clean,
                'last_outcome': state.get('last_outcome'), 'refresh_age_hours': None if age is None else round(age, 2),
                'stale': age is None or age > STALE_HOURS[dataset]}
    return df


def _symbols(symbols) -> list | None:
    if symbols is None:
        return None
    return [s.upper() for s in ([symbols] if isinstance(symbols, str) else symbols)]


def short_volume(symbols=None, start=None, end=None, root: Path | None = None) -> pd.DataFrame:
    """Cached FINRA daily short volume (``SV_COLUMNS`` plus ``available_at``), trade dates ``start``..``end``."""
    lo, hi = f'{_day(start or SV_FIRST):%Y%m%d}', f'{_day(end or _today()):%Y%m%d}'
    syms = _symbols(symbols)
    return _load('short_volume', _root('short_volume', root), lambda s: lo <= s <= hi,
                 [('symbol', 'in', syms)] if syms else None)


def short_interest(symbols=None, start=None, end=None, root: Path | None = None) -> pd.DataFrame:
    """Cached FINRA short interest, one row per symbol and settlement date (``as_of``)."""
    lo, hi = f'{_day(start or SI_FIRST):%Y%m}', f'{_day(end or _today()):%Y%m}'
    syms = _symbols(symbols)
    return _load('short_interest', _root('short_interest', root), lambda s: lo <= s <= hi,
                 [('symbol', 'in', syms)] if syms else None)


def fails_to_deliver(symbols=None, root: Path | None = None) -> pd.DataFrame:
    """Cached SEC fails-to-deliver, one row per CUSIP and settlement date (``as_of``), with its file ``period``."""
    syms = _symbols(symbols)
    return _load('fails', _root('fails', root), filters=[('symbol', 'in', syms)] if syms else None)


def cot(report: str = 'legacy', codes=None, root: Path | None = None) -> pd.DataFrame:
    """Cached CFTC COT rows of one report type, every column of CFTC's file (snake case); ``codes`` keeps those
    CFTC contract market codes."""
    keep = None if codes is None else [str(c).upper() for c in ([codes] if isinstance(codes, str) else codes)]
    return _load('cot', _root('cot', root) / report, filters=[('code', 'in', keep)] if keep else None)


def _close(day: date) -> pd.Timestamp:
    return _at(day, *nyse.close_time(day))


def _instant(when) -> pd.Timestamp:
    """A bare date (a ``date``, 'YYYY-MM-DD', a naive midnight Timestamp) is that day's NYSE close; a naive time is New
    York's; an aware one is used as is."""
    if isinstance(when, date) and not isinstance(when, datetime):
        return _close(when)
    t = pd.Timestamp(when)
    if t.tzinfo is None:
        if t == t.normalize():
            return _close(t.date())
        t = t.tz_localize(NY)
    return t.tz_convert('UTC')


def known(df: pd.DataFrame, when) -> pd.DataFrame:
    """The rows of ``df`` available at ``when`` (``_instant``)."""
    return df[df['available_at'] <= _instant(when)]


def daily(df: pd.DataFrame, sessions, column: str, by: str = 'symbol') -> pd.DataFrame:
    """Sessions x ``by`` frame of ``column``: at each session's close the value of the latest ``as_of`` available by
    then, carried forward; NaN before the first one is available."""
    sessions = pd.DatetimeIndex(sessions)
    closes = pd.DatetimeIndex([_close(d.date()) for d in sessions]).as_unit('ns').asi8
    at = np.searchsorted(closes, pd.DatetimeIndex(df['available_at']).as_unit('ns').asi8, side='left')
    rows = df.assign(_at=at)
    rows = rows[rows['_at'] < len(sessions)].sort_values(['_at', 'as_of'], kind='stable')
    wide = rows.pivot_table(index='_at', columns=by, values=column, aggfunc='last')
    return wide.reindex(range(len(sessions))).ffill().set_axis(sessions, axis=0).rename_axis(columns=by)


# ------------------------------------------------------------------ CLI

def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='python -m lab.data.positioning', description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('refresh')
    r.add_argument('dataset', choices=('short-volume', 'short-interest', 'fails', 'cot'))
    r.add_argument('--start')
    r.add_argument('--end')
    r.add_argument('--report', default='legacy', choices=sorted(COT_FILES))
    r.add_argument('--budget', type=int, default=MAX_REQUESTS)
    r.add_argument('--refresh', action='store_true', help='refetch cached files too')
    s = sub.add_parser('show')
    s.add_argument('dataset', choices=('short-volume', 'short-interest', 'fails', 'cot'))
    s.add_argument('--symbol', help='a ticker, or a CFTC contract market code for cot')
    s.add_argument('--report', default='legacy', choices=sorted(COT_FILES))
    s.add_argument('--at', help='only what was available then (a date means its close)')
    args = p.parse_args(argv)
    if args.cmd == 'refresh':
        kw = {'budget': args.budget, 'refresh': args.refresh}
        if args.dataset == 'short-volume':
            res = refresh_short_volume(args.start or _today() - timedelta(days=7), args.end, **kw)
        elif args.dataset == 'short-interest':
            res = refresh_short_interest(args.start, args.end, **kw)
        elif args.dataset == 'fails':
            res = refresh_fails(args.start or _today() - timedelta(days=62), args.end, **kw)
        else:
            res = refresh_cot(args.report, int(args.start) if args.start else None,
                              int(args.end) if args.end else None, **kw)
        res['files'] = {k: v for k, v in res['files'].items() if v['outcome'] not in ('fresh', 'ok')}
        print(json.dumps(res, indent=1, default=str))
        return int(res['outcome'] != 'ok')
    if args.dataset == 'short-volume':
        df = short_volume(args.symbol)
    elif args.dataset == 'short-interest':
        df = short_interest(args.symbol)
    elif args.dataset == 'fails':
        df = fails_to_deliver(args.symbol)
    else:
        df = cot(args.report, args.symbol)
    if args.at:
        df = known(df, args.at)
    print(df.tail(20).to_string())
    print(json.dumps(df.attrs, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
