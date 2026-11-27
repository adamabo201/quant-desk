"""CBOE put/call ratio history, served by ``lab.data.loaders.bars`` as ``cboe:EQUITYPC`` (#632).

The ratio is the day's put volume divided by its call volume for CBOE-listed equity options, built from
three free sources (no key):

* ``equitypcarchive.csv``: 2003-10-17 to 2012-06-07;
* ``equitypc.csv``: 2006-11-01 to 2019-10-04, the newer vintage. Where both files have a day the newer one
  wins (the two differ by more than 0.011 on 23% of their 1,410 shared days, at most 0.15: volume revisions);
* CBOE's daily market statistics, one JSON page per session from 2019-10-07 (``EQUITY OPTIONS`` volume), used
  only after the last CSV day.

The files' own two-decimal ratio column is not used: every source gives call and put volumes, and the
ratio is computed from them. Daily pages are cached per session in ``<cache>/cboe-daily-options.json``,
so a refresh fetches only sessions it has not seen. A page CBOE's storage does not have (a weekend,
holiday or the current session before publication) answers 403/404 with an S3 ``AccessDenied`` or
``NoSuchKey`` body. Such a day is cached as missing once it is ``MISS_FINAL_DAYS`` old. Any other failure
is retried and then raised, so a block or an outage is never cached as missing. The values are final only
after the 16:15 ET options close, so a signal from day t can trade at the next open, not at t's close.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd

SERIES = frozenset({'EQUITYPC'})
CSV_URL = 'https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/{}'
CSV_FILES = ('equitypcarchive.csv', 'equitypc.csv')  # oldest first; a later file wins from its first day on
DAILY_URL = 'https://cdn.cboe.com/data/us/options/market_statistics/daily/{}_daily_options'
DAILY_SECTION = 'EQUITY OPTIONS'
DAILY_FROM = date(2019, 10, 7)  # the first session with a daily page (equitypc.csv ends 2019-10-04)
DAILY_CACHE = 'cboe-daily-options.json'
MISS_FINAL_DAYS = 5   # a page still missing this many days after its session is cached as missing
PAUSE = 0.2           # seconds between daily-page requests
RETRIES = 3
SAVE_EVERY = 50       # pages between cache writes, so an interrupted first download keeps its progress
UA = {'User-Agent': 'Mozilla/5.0 (research-desk)'}
_DATE_ROW = re.compile(r'^\s*(\d{1,2}/\d{1,2}/\d{4})\s*,')
_MISSING_BODY = (b'AccessDenied', b'NoSuchKey')

Getter = Callable[[str], tuple[int, bytes]]


def _get(url: str) -> tuple[int, bytes]:
    """(HTTP status, body) for a GET; network errors other than an HTTP status raise."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b''


def parse_csv(text: str) -> pd.DataFrame:
    """A CBOE put/call CSV as daily ``call`` and ``put`` volumes.

    The files open with free-text disclaimer lines (not always UTF-8) and a header whose wording differs
    between vintages, then rows ``M/D/YYYY, calls, puts, total, ratio`` (some with spaces after the commas).
    Only rows that start with a date are read. Rows with a missing or non-positive volume are dropped, the
    rows are sorted (the archive has one out of order) and a repeated date keeps its last row."""
    rows = []
    for line in text.splitlines():
        m = _DATE_ROW.match(line)
        if not m:
            continue
        cells = [c.strip() for c in line.split(',')]
        if len(cells) < 3:
            continue
        rows.append((m.group(1), cells[1], cells[2]))
    df = pd.DataFrame(rows, columns=['date', 'call', 'put'])
    df.index = pd.to_datetime(df.pop('date'), format='%m/%d/%Y')
    df = df.apply(pd.to_numeric, errors='coerce').astype(float)
    df = df[(df['call'] > 0) & (df['put'] > 0)].sort_index()
    df = df[~df.index.duplicated(keep='last')]
    df.index.name = 'date'
    return df


def splice(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """Join histories given oldest first: each later frame replaces everything from its own first day on."""
    out = None
    for df in frames:
        if df.empty:
            continue
        out = df if out is None else pd.concat([out.loc[:df.index[0] - pd.Timedelta(days=1)], df])
    if out is None:
        raise ValueError('no put/call rows in any source')
    return out


def parse_daily(body: dict) -> tuple[float, float] | None:
    """(call, put) volume of ``DAILY_SECTION`` from one daily statistics page; None when the page has no
    such section or a non-positive volume (a page for a closed day)."""
    for row in body.get(DAILY_SECTION) or ():
        if isinstance(row, dict) and str(row.get('name', '')).upper() == 'VOLUME':
            try:
                call, put = float(row['call']), float(row['put'])
            except (KeyError, TypeError, ValueError):
                return None
            return (call, put) if call > 0 and put > 0 else None
    return None


def _missing(status: int, body: bytes) -> bool:
    return status in (403, 404) and any(tag in body for tag in _MISSING_BODY)


def _fetch_page(day: date, get: Getter, pause: float) -> tuple[float, float] | None | str:
    """The day's (call, put), None when CBOE has no page for it, 'empty' for a page without volumes."""
    last = None
    for attempt in range(RETRIES):
        status, body = get(DAILY_URL.format(day.isoformat()))
        if status == 200:
            try:
                parsed = parse_daily(json.loads(body))
            except ValueError:
                parsed = 'bad'
            if parsed != 'bad':
                return 'empty' if parsed is None else parsed
            last = f'unparsable page for {day}'
        elif _missing(status, body):
            return None
        else:
            last = f'HTTP {status} for {day}'
        time.sleep(pause * 5 * 2 ** attempt)
    raise RuntimeError(f'CBOE daily statistics: {last}')


def _load_cache(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_cache(path: Path, pages: dict) -> None:
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(pages, sort_keys=True))
    os.replace(tmp, path)


def daily_volumes(cache_dir: Path, after: date, get: Getter = _get, today: date | None = None,
                  pause: float = PAUSE) -> pd.DataFrame:
    """Daily ``call``/``put`` volumes from the daily statistics pages, for weekdays after ``after`` (and not
    before ``DAILY_FROM``) up to ``today``. Cached pages are never fetched again; a missing page is cached
    as missing (null) once ``MISS_FINAL_DAYS`` old, and a page without volumes the same way."""
    today = today or date.today()
    Path(cache_dir).mkdir(parents=True, exist_ok=True)
    path = Path(cache_dir) / DAILY_CACHE
    pages = _load_cache(path)
    start = max(after + timedelta(days=1), DAILY_FROM)
    fetched = 0
    try:
        for day in pd.bdate_range(start, today).date:
            key = day.isoformat()
            if key in pages:
                continue
            if fetched:
                time.sleep(pause)
            got = _fetch_page(day, get, pause)
            fetched += 1
            if got in (None, 'empty'):
                if (today - day).days >= MISS_FINAL_DAYS:
                    pages[key] = None
            else:
                pages[key] = list(got)
            if fetched % SAVE_EVERY == 0:
                _save_cache(path, pages)
    finally:
        if fetched:
            _save_cache(path, pages)
    rows = {pd.Timestamp(k): v for k, v in pages.items() if v and pd.Timestamp(k).date() > after}
    df = pd.DataFrame.from_dict(rows, orient='index', columns=['call', 'put'], dtype=float).sort_index()
    df.index.name = 'date'
    return df


def history(name: str, cache_dir: Path, get: Getter = _get, today: date | None = None,
            pause: float = PAUSE) -> pd.DataFrame:
    """The put/call ratio as close-only daily bars (open = high = low = close = put / call, volume 0),
    the shape ``lab.data.loaders.parse_cboe_index`` gives an index history."""
    if name not in SERIES:
        raise ValueError(f'unknown CBOE put/call series {name!r}')
    frames = []
    for fname in CSV_FILES:
        status, body = get(CSV_URL.format(fname))
        if status != 200:
            raise RuntimeError(f'CBOE {fname}: HTTP {status}')
        frames.append(parse_csv(body.decode('latin-1')))
    csv = splice(frames)
    daily = daily_volumes(cache_dir, csv.index[-1].date(), get, today, pause)
    vol = splice([csv, daily]) if len(daily) else csv
    ratio = (vol['put'] / vol['call']).astype(float)
    df = pd.DataFrame({'open': ratio, 'high': ratio, 'low': ratio, 'close': ratio, 'volume': 0.0})
    df.index.name = 'date'
    return df
