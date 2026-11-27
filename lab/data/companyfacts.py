"""SEC XBRL company facts as point-in-time US fundamentals (free, official, tier 1; #2466).

``companyfacts`` holds every value a company tagged in every 10-K, 10-Q, 8-K and amendment since XBRL began (2009 for
large filers, 2011 for all), each with the date it was ``filed``. The same period reported again in a later filing is
a new row, so a restatement never overwrites what was known before it. ``frames`` keeps only the latest filing per
period and is not used.

* ``refresh(companies)``: per-company fetch of ``data.sec.gov/api/xbrl/companyfacts/CIK##########.json`` into the
  cache, skipping a company whose cache is younger than ``FACTS_TTL_HOURS`` (the incremental route).
* ``refresh_bulk(zip_path=None, ciks=None)``: SEC's nightly ``companyfacts.zip`` (about 1.3 GB, every filer), streamed
  to disk, then one cache file per member (the backfill route; ``ciks`` keeps a subset).
* ``as_of(company, concept, date)``: the value known on ``date`` (latest period end among the facts filed on or before
  ``date``; for that period the latest such filing). ``known`` gives every period as known on ``date``; ``facts`` the
  whole cached history. ``company`` is a ticker or a CIK.

Point in time: ``filed`` is a date with no time of day, and a filing accepted after the close is dated that day, so a
value is visible on its ``filed`` date. A backtest deciding at a session's close should ask for the previous day
(``lab.data.alt.fundamentals_daily`` uses the first session strictly after ``filed`` for that reason). Later filings
also restate per-share values for splits (Apple's FY2018 diluted EPS: 11.91 as filed, 2.98 in the 2020 10-K) and switch
concepts (revenue moved to ``RevenueFromContractWithCustomerExcludingAssessedTax`` under ASC 606): ``as_of`` returns
what was filed, never adjusted.

Ticker to CIK: SEC's ``www.sec.gov/files/company_tickers.json`` (current listings only: a delisted or renamed company
is asked for by its CIK). Fair access: SEC allows at most 10 requests a second and wants a User-Agent naming the
caller; requests go through ``lab.data.alt``'s limiter at ``REQUESTS_PER_SECOND`` with ``lab.data.filings.UA``, and one
``refresh`` call sends at most ``MAX_REQUESTS`` (the rest are reported ``skipped: budget``). No key; free.

Cache, under ``<lab.data.loaders.CACHE>/sec/companyfacts`` (``data/`` is not committed): ``CIK##########.parquet`` (one
row per fact, ``COLUMNS``; its ``attrs`` name the source URL, the raw body's sha256 and ``fetched_at``) and
``company_tickers.json``. A write goes to a temporary file renamed over the target, and a failed fetch or a body with no
facts never replaces a good cache: it is reported (``outcome: failed``) and the old file stays. Reads never touch the
network: ``facts`` raises ``LookupError`` for a company with no cache, and flags a cache older than ``FACTS_TTL_HOURS``
as ``stale`` in its ``attrs``. Every refresh appends one receipt (kind ``RECEIPT_KIND``) through
``lab.data.receipts.append`` (``LAB_DATA_RECEIPTS=0`` turns them off).

CLI: ``python -m lab.data.companyfacts refresh AAPL MSFT``, ``bulk [--zip PATH] [--cik N ...]``,
``as-of AAPL AccountsPayableCurrent 2018-06-30 [--period instant|quarter|year]``.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import secrets
import sys
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd

from lab.core import fsio
from lab.core.clock import now as _now
from lab.data import alt, filings, receipts
from lab.data import loaders as data

COMPANYFACTS = 'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json'
BULK = 'https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip'
TICKERS = filings.TICKERS
REQUESTS_PER_SECOND = 8.0
MAX_REQUESTS = 500
FACTS_TTL_HOURS = 24
TICKERS_TTL_HOURS = 24
TIMEOUT = 60
CHUNK = 1 << 20
RECEIPT_KIND = 'sec-companyfacts'
RECEIPT_SCHEMA = 'lab.data.companyfacts.receipt/1'
SOURCE = {'provider': 'SEC EDGAR', 'tier': 1, 'endpoint': COMPANYFACTS, 'bulk': BULK, 'licence': 'US government '
          'public data; SEC fair-access policy (<=10 requests/s, a declared User-Agent)', 'cost_usd_month': 0}
COLUMNS = ('taxonomy', 'concept', 'unit', 'start', 'end', 'val', 'accn', 'fy', 'fp', 'form', 'filed', 'frame')
PERIODS = {'quarter': (80, 100), 'year': (340, 380)}   # days from start to end, both included
_LIMIT = alt._RateLimit(REQUESTS_PER_SECOND)


def _root(root: Path | None = None) -> Path:
    return Path(root) if root else data.CACHE / 'sec' / 'companyfacts'


def _path(cik: int, root: Path | None = None) -> Path:
    return _root(root) / f'CIK{cik:010d}.parquet'


def _get(url: str) -> bytes:
    """One SEC request, paced by the shared limiter; the body, gunzipped. Raises on any failure."""
    _LIMIT.wait()
    with urllib.request.urlopen(urllib.request.Request(url, headers=filings.UA), timeout=TIMEOUT) as r:
        raw = r.read()
        return gzip.decompress(raw) if r.headers.get('Content-Encoding') == 'gzip' else raw


# ------------------------------------------------------------------ parsing

def parse(body: dict) -> pd.DataFrame:
    """One row per fact of a companyfacts body (``COLUMNS``); dates as Timestamps, ``start`` NaT for an instant."""
    rows = [(tax, concept, unit, f.get('start'), f.get('end'), f.get('val'), f.get('accn'), f.get('fy'), f.get('fp'),
             f.get('form'), f.get('filed'), f.get('frame'))
            for tax, concepts in ((body or {}).get('facts') or {}).items()
            for concept, spec in (concepts or {}).items()
            for unit, fs in ((spec or {}).get('units') or {}).items()
            for f in fs or []]
    df = pd.DataFrame(rows, columns=list(COLUMNS))
    for col in ('start', 'end', 'filed'):
        df[col] = pd.to_datetime(df[col], errors='coerce')
    df['val'] = pd.to_numeric(df['val'], errors='coerce').astype('float64')
    df['fy'] = pd.to_numeric(df['fy'], errors='coerce').astype('Int64')
    df = df.dropna(subset=['end', 'filed', 'val'])
    return df.sort_values(['taxonomy', 'concept', 'unit', 'end', 'filed', 'accn'], kind='stable').reset_index(drop=True)


# ------------------------------------------------------------------ ticker -> CIK

def tickers(root: Path | None = None, refresh: bool = False, fetch: bool = True) -> dict[str, int]:
    """{TICKER: CIK} from the cached ``company_tickers.json``, fetched when missing, older than ``TICKERS_TTL_HOURS``
    or ``refresh``. A failed fetch with a cache on disk keeps the cache (the error is printed); with none it raises.
    ``fetch=False`` (the read path) never calls SEC: no cache raises LookupError."""
    path = _root(root) / 'company_tickers.json'
    age = _age_hours(path)
    if not fetch and age is None:
        raise LookupError('no company_tickers.json cache (python -m lab.data.companyfacts refresh <ticker>)')
    if fetch and (refresh or age is None or age > TICKERS_TTL_HOURS):
        try:
            raw = _get(TICKERS)
            parsed = filings.ciks(json.loads(raw))
            if not parsed:
                raise ValueError('company_tickers.json held no tickers')
            fsio.write_atomic(path, raw, fsync=False)
        except Exception as e:  # noqa: BLE001 - reported, and the cache (if any) stays
            if age is None:
                raise
            print(f'companyfacts: ticker map refresh failed, keeping the {age:.0f} h old cache: {e!r}', file=sys.stderr)
    return filings.ciks(json.loads(path.read_bytes()))


def cik(company, root: Path | None = None, refresh: bool = False, fetch: bool = True) -> int:
    """A CIK from a CIK (int or digits) or a ticker ('BRK.B' and 'BRK-B' alike). Raises LookupError for a ticker SEC
    does not list. ``fetch=False`` reads the cached ticker map only."""
    s = str(company).strip().upper()
    if s.removeprefix('CIK').isdigit():
        return int(s.removeprefix('CIK'))
    found = tickers(root, refresh, fetch).get(s.replace('.', '-'))
    if found is None:
        raise LookupError(f'{company}: not in SEC company_tickers.json (a delisted or renamed company needs its CIK)')
    return found


# ------------------------------------------------------------------ refresh

def _age_hours(path: Path) -> float | None:
    try:
        return (_now().timestamp() - path.stat().st_mtime) / 3600
    except FileNotFoundError:
        return None


def _store(df: pd.DataFrame, cik_: int, url: str, raw_sha: str, root: Path | None) -> str:
    """Write one company's facts; returns the parquet file's sha256."""
    df = df.copy()
    df.attrs = {'cik': cik_, 'source_url': url, 'raw_sha256': raw_sha, 'fetched_at': _now().isoformat(timespec='seconds')}
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    blob = buf.getvalue()
    fsio.write_atomic(_path(cik_, root), blob, fsync=False)
    return hashlib.sha256(blob).hexdigest()


def _summary(df: pd.DataFrame) -> dict:
    return {'rows': len(df), 'concepts': int(df[['taxonomy', 'concept']].drop_duplicates().shape[0]),
            'filed_min': str(df['filed'].min().date()), 'filed_max': str(df['filed'].max().date())}


def _revision(old: pd.DataFrame | None, new: pd.DataFrame) -> dict | None:
    """Rows the new body added and dropped against the cache it replaces (a dropped row is a fact SEC withdrew)."""
    if old is None:
        return None
    key = ['taxonomy', 'concept', 'unit', 'start', 'end', 'accn', 'val']
    both = old[key].merge(new[key], how='outer', indicator=True)
    return {'rows_added': int((both['_merge'] == 'right_only').sum()),
            'rows_dropped': int((both['_merge'] == 'left_only').sum())}


def _receipt(**fields) -> None:
    """Append one receipt; a receipt problem is printed and never stops a refresh."""
    if not receipts.enabled():
        return
    try:
        receipts.append(data.CACHE / 'receipts', {
            'schema': RECEIPT_SCHEMA, 'kind': RECEIPT_KIND,
            'id': f'xbrl-{_now():%Y%m%dT%H%M%S}Z-{secrets.token_hex(5)}',
            'recorded_at': _now().isoformat(timespec='milliseconds'), 'source': SOURCE, **fields})
    except Exception as e:  # noqa: BLE001 - a receipt must never fail the refresh
        print(f'companyfacts: receipt not written: {e!r}', file=sys.stderr)


def _one(cik_: int, root: Path | None) -> dict:
    url = COMPANYFACTS.format(cik=cik_)
    path = _path(cik_, root)
    age = _age_hours(path)
    try:
        raw = _get(url)
        df = parse(json.loads(raw))
        if df.empty:
            raise ValueError('the body held no facts')
    except Exception as e:  # noqa: BLE001 - reported; the old cache stays
        out = {'outcome': 'failed', 'error': f'{type(e).__name__}: {e}', 'cache_age_hours': age}
        _receipt(symbol=f'CIK{cik_:010d}', route='api', url=url, **out)
        return out
    try:
        old = pd.read_parquet(path) if age is not None else None
    except Exception:  # noqa: BLE001 - an unreadable old cache is replaced; the receipt shows no revision
        old = None
    raw_sha = hashlib.sha256(raw).hexdigest()
    sha = _store(df, cik_, url, raw_sha, root)
    out = {'outcome': 'ok', **_summary(df), 'revision': _revision(old, df)}
    _receipt(symbol=f'CIK{cik_:010d}', route='api', url=url, raw_sha256=raw_sha, raw_bytes=len(raw),
             output_sha256=sha, cache={'file': path.name, 'age_hours_before': age}, **out)
    return out


def refresh(companies, root: Path | None = None, max_age_hours: float = FACTS_TTL_HOURS,
            budget: int = MAX_REQUESTS) -> dict[str, dict]:
    """Fetch each company's facts whose cache is missing or older than ``max_age_hours`` (0 refetches all), at most
    ``budget`` requests. Returns {company: {'outcome': ok | fresh | failed | skipped, ...}}; never raises for one
    company's failure."""
    out: dict[str, dict] = {}
    for company in companies:
        try:
            c = cik(company, root)
        except Exception as e:  # noqa: BLE001 - an unknown ticker or an unreadable map is that company's failure
            out[str(company)] = {'outcome': 'failed', 'error': f'{type(e).__name__}: {e}'}
            continue
        age = _age_hours(_path(c, root))
        if age is not None and age < max_age_hours:
            out[str(company)] = {'outcome': 'fresh', 'cik': c, 'cache_age_hours': round(age, 2)}
        elif budget <= 0:
            out[str(company)] = {'outcome': 'skipped', 'cik': c, 'error': 'budget'}
        else:
            budget -= 1
            out[str(company)] = {'cik': c, **_one(c, root)}
    return out


def _download(url: str, dest: Path) -> str:
    """Stream ``url`` to ``dest`` (through a temporary file); returns the body's sha256."""
    h = hashlib.sha256()

    with fsio.atomic_path(dest, fsync=False) as tmp:
        _LIMIT.wait()
        req = urllib.request.Request(url, headers={'User-Agent': filings.UA['User-Agent']})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r, open(tmp, 'wb') as f:
            while chunk := r.read(CHUNK):
                h.update(chunk)
                f.write(chunk)
    return h.hexdigest()


def refresh_bulk(zip_path: Path | None = None, ciks=None, root: Path | None = None) -> dict:
    """Unpack SEC's ``companyfacts.zip`` into the cache: the file at ``zip_path``, else a fresh download (kept as
    ``companyfacts.zip`` in the cache until the next bulk run replaces it). ``ciks`` keeps only those companies.
    Returns counts and the failed members; a failed download raises and leaves every cache file as it was."""
    started = _now()
    if zip_path is None:
        zip_path = _root(root) / 'companyfacts.zip'
        zip_sha = _download(BULK, zip_path)
    else:
        zip_path = Path(zip_path)
        with open(zip_path, 'rb') as f:
            zip_sha = hashlib.file_digest(f, 'sha256').hexdigest()
    keep = None if ciks is None else {int(c) for c in ciks}
    written, empty, failed = 0, 0, {}
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            stem = Path(name).stem
            if not (stem.startswith('CIK') and stem[3:].isdigit()):
                continue
            c = int(stem[3:])
            if keep is not None and c not in keep:
                continue
            try:
                raw = z.read(name)
                df = parse(json.loads(raw))
                if df.empty:
                    empty += 1   # a filer with no XBRL facts (SEC lists it with an empty body)
                    continue
                _store(df, c, f'{BULK}#{name}', hashlib.sha256(raw).hexdigest(), root)
                written += 1
            except Exception as e:  # noqa: BLE001 - one bad member is reported, the rest go on
                failed[name] = f'{type(e).__name__}: {e}'
    out = {'outcome': 'ok' if not failed else 'partial', 'written': written, 'empty': empty,
           'failed': len(failed), 'failed_members': dict(list(failed.items())[:50])}
    _receipt(symbol='bulk', route='bulk', url=BULK, raw_sha256=zip_sha, raw_bytes=zip_path.stat().st_size,
             started_at=started.isoformat(timespec='seconds'), **out)
    return out


# ------------------------------------------------------------------ reading (cache only, never the network)

def facts(company, root: Path | None = None) -> pd.DataFrame:
    """Every cached fact of ``company`` (``COLUMNS``); ``attrs`` add ``cache_age_hours`` and ``stale``. Raises
    LookupError when the company has no cache (run ``refresh`` first)."""
    c = cik(company, root, fetch=False)
    path = _path(c, root)
    age = _age_hours(path)
    if age is None:
        raise LookupError(f'{company}: no companyfacts cache for CIK {c} (python -m lab.data.companyfacts refresh)')
    df = pd.read_parquet(path)
    df.attrs = {**df.attrs, 'cache_age_hours': round(age, 2), 'stale': age > FACTS_TTL_HOURS}
    return df


def _day(t) -> str | None:
    return None if pd.isna(t) else str(t.date())


def _period(df: pd.DataFrame) -> pd.Series:
    days = (df['end'] - df['start']).dt.days + 1
    out = pd.Series('other', index=df.index)
    out[df['start'].isna()] = 'instant'
    for name, (lo, hi) in PERIODS.items():
        out[days.between(lo, hi)] = name
    return out


def known(company, concept: str, date, unit: str | None = None, taxonomy: str | None = None,
          period: str | None = None, root: Path | None = None) -> pd.DataFrame:
    """Every period of ``concept`` as known on ``date``: per (start, end), the value of the latest filing filed on or
    before ``date`` (ties on one day: the higher accession number). Columns ``COLUMNS`` plus ``period`` (instant,
    quarter, year, other). ``unit`` and ``taxonomy`` may be left out when the concept has only one."""
    df = facts(company, root)
    df = df[df['concept'] == concept]
    if df.empty:
        raise LookupError(f'{company}: no {concept} facts in companyfacts')
    for col, want in (('taxonomy', taxonomy), ('unit', unit)):
        if want is not None:
            df = df[df[col] == want]
        elif df[col].nunique() > 1:
            raise ValueError(f'{concept} has several {col}s {sorted(df[col].unique())}: pass {col}=')
    df = df.assign(period=_period(df))
    if period is not None:
        if period not in ('instant', 'other', *PERIODS):
            raise ValueError(f'period must be instant, quarter, year or other, not {period!r}')
        df = df[df['period'] == period]
    df = df[df['filed'] <= pd.Timestamp(date)]
    df = df.sort_values(['filed', 'accn'], kind='stable').drop_duplicates(['start', 'end'], keep='last')
    return df.sort_values(['end', 'start'], kind='stable').reset_index(drop=True)


def as_of(company, concept: str, date, unit: str | None = None, taxonomy: str | None = None,
          period: str | None = None, root: Path | None = None) -> dict | None:
    """The value of ``concept`` known on ``date``: the latest period end among facts filed on or before ``date``, and
    for that period the latest such filing. None when nothing was filed by then. Raises ValueError when the latest end
    has more than one period length (a 10-K's quarter and year both end on its last day): pass ``period``."""
    df = known(company, concept, date, unit, taxonomy, period, root)
    if df.empty:
        return None
    last = df[df['end'] == df['end'].max()]
    if len(last) > 1:
        raise ValueError(f'{concept} on {last["end"].iloc[0].date()} has periods {sorted(last["period"])}: pass period=')
    r = last.iloc[0]
    return {'value': float(r['val']), 'concept': concept, 'taxonomy': r['taxonomy'], 'unit': r['unit'],
            'period': r['period'], 'start': _day(r['start']), 'end': _day(r['end']), 'filed': _day(r['filed']),
            'form': r['form'], 'accn': r['accn'], 'fy': None if pd.isna(r['fy']) else int(r['fy']), 'fp': r['fp'],
            'as_of': str(pd.Timestamp(date).date()), 'source': 'SEC EDGAR companyfacts', 'tier': 1}


# ------------------------------------------------------------------ CLI

def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='python -m lab.data.companyfacts', description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('refresh')
    r.add_argument('companies', nargs='+')
    r.add_argument('--max-age-hours', type=float, default=FACTS_TTL_HOURS)
    b = sub.add_parser('bulk')
    b.add_argument('--zip', type=Path)
    b.add_argument('--cik', type=int, nargs='*')
    a = sub.add_parser('as-of')
    a.add_argument('company')
    a.add_argument('concept')
    a.add_argument('date')
    a.add_argument('--unit')
    a.add_argument('--period', choices=('instant', 'quarter', 'year', 'other'))
    args = p.parse_args(argv)
    if args.cmd == 'refresh':
        res = refresh(args.companies, max_age_hours=args.max_age_hours)
        print(json.dumps(res, indent=1, default=str))
        return int(any(v['outcome'] == 'failed' for v in res.values()))
    if args.cmd == 'bulk':
        res = refresh_bulk(args.zip, args.cik)
        print(json.dumps(res, indent=1, default=str))
        return int(res['failed'] > 0)
    print(json.dumps(as_of(args.company, args.concept, args.date, unit=args.unit, period=args.period), indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
