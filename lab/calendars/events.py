"""Event calendars known in advance: FOMC scheduled announcement days (fetched, cached) and the official macro release
times the desk's catalysts use (``release_schedule``, from the committed table ``lab/calendars/release_calendar.json``)."""
from __future__ import annotations

import json
import re
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.data.loaders import CACHE, UA
from lab.paths import RELEASE_CALENDAR

_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
          'September', 'October', 'November', 'December']
MONTHS = {**{m: i for i, m in enumerate(_NAMES, 1)}, **{m[:3]: i for i, m in enumerate(_NAMES, 1)}}
MONTH_RE = '|'.join(sorted(MONTHS, key=len, reverse=True))
FED = 'https://www.federalreserve.gov/monetarypolicy/'


def _get(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read().decode('utf-8', 'replace')


def _last_day(year: int, month_text: str, days: str) -> date | None:
    """Spans like 'Jan/Feb 31-1' or 'July 31-August 1' end in the last month named."""
    months = [MONTHS[m] for m in re.findall(MONTH_RE, month_text + ' ' + days)]
    nums = [int(n) for n in re.findall(r'\d+', days)]
    if not months or not nums:
        return None
    return date(year, months[-1], nums[-1])


def fomc_announcements(first_year: int = 2000, refresh: bool = False) -> list[str]:
    """Last day of every *scheduled* FOMC meeting (the statement day), ISO dates."""
    path = CACHE / 'fomc.json'
    if path.exists() and not refresh:
        return json.loads(path.read_text())
    out: set[date] = set()
    current = _get(FED + 'fomccalendars.htm')
    blocks = re.split(r'(\d{4}) FOMC Meetings', current)
    for year, block in zip(blocks[1::2], blocks[2::2]):
        for month, days in re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<', block, re.S):
            if 'notation' in days.lower() or 'unscheduled' in days.lower():
                continue
            d = _last_day(int(year), month, days)
            if d:
                out.add(d)
    for year in range(first_year, min(out).year if out else date.today().year):
        for title in re.findall(r'<h5[^>]*>([^<]*Meeting[^<]*)</h5>', _get(FED + f'fomchistorical{year}.htm')):
            m = re.match(r'\s*(.+?)\s+Meeting', title)
            if m and 'unscheduled' not in title.lower():
                head = re.match(r'([A-Za-z/]+)\s+(.*)', m.group(1).strip())
                d = _last_day(year, head.group(1), head.group(2)) if head else None
                if d:
                    out.add(d)
    # Back-to-back entries (e.g. Sept 15 and 16, 2003) are one event: keep the later day.
    ordered = sorted(out)
    dates = [d.isoformat() for i, d in enumerate(ordered) if i + 1 == len(ordered) or (ordered[i + 1] - d).days > 2]
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dates))
    return dates


# ------------------------------------------------------------------ official macro release times (critique round 1, rank 7)
# The table is copied by hand from the agencies' published schedules (BLS, BEA, the Fed, and the Department of Labor's
# weekly claims dates as the St. Louis Fed lists them); each release names its source_url and when it was read. Nothing
# here derives a date: a release missing from the table is missing, and lab.desk.intel.calendar serves Kalshi's own row for
# it, marked as a market close rather than a release time.
RELEASE_TABLE = RELEASE_CALENDAR
RELEASE_FIELDS = ('key', 'label', 'release', 'agency', 'importance', 'kalshi_series', 'source_url', 'retrieved', 'time', 'dates')
_RELEASES: dict = {}


def _clock(value, what: str) -> tuple[int, int]:
    m = re.fullmatch(r'([01]\d|2[0-3]):([0-5]\d)', str(value))
    if not m:
        raise ValueError(f'{what}: time {value!r} is not HH:MM')
    return int(m.group(1)), int(m.group(2))


def _load(path: Path | None) -> dict:
    """The table at ``path`` (default ``RELEASE_TABLE``), validated: {rows, coverage}. Read once per file version."""
    path = Path(path or RELEASE_TABLE)
    stamp = (str(path), path.stat().st_mtime_ns)
    if _RELEASES.get('stamp') == stamp:
        return _RELEASES
    table = json.loads(path.read_text())
    tz = ZoneInfo(table['timezone'])
    try:
        through = date.fromisoformat(str(table['covered_through']))
    except (KeyError, ValueError) as e:
        raise ValueError(f'covered_through must be a date (YYYY-MM-DD): {e}') from None
    rows, retrieved = [], []
    for fam in table['releases']:
        what = f"release {fam.get('key')!r}"
        missing = [f for f in RELEASE_FIELDS if f not in fam]
        if missing:
            raise ValueError(f'{what}: missing {missing}')
        if fam['importance'] not in (1, 2, 3) or isinstance(fam['importance'], bool):
            raise ValueError(f'{what}: importance must be 1, 2 or 3')
        if not str(fam['source_url']).startswith('https://'):
            raise ValueError(f'{what}: source_url must be an https URL')
        datetime.strptime(str(fam['retrieved']), '%Y-%m-%dT%H:%MZ')
        retrieved.append(fam['retrieved'])
        if not isinstance(fam['kalshi_series'], list) or not fam['dates']:
            raise ValueError(f'{what}: kalshi_series must be a list and dates not empty')
        default = _clock(fam['time'], what)
        last = None
        for d in fam['dates']:
            day = date.fromisoformat(d['date'])
            if day > through:
                raise ValueError(f"{what}: {d['date']} is after covered_through {through}")
            h, m = _clock(d['time'], what) if 'time' in d else default
            local = datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
            if last is not None and local <= last:
                raise ValueError(f"{what}: {d['date']} is not after the row before it")
            last = local
            rows.append({'key': fam['key'], 'label': fam['label'], 'release': fam['release'], 'reference': d.get('reference'),
                         'agency': fam['agency'], 'importance': fam['importance'], 'kalshi_series': list(fam['kalshi_series']),
                         'at': local.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                         'local': local.strftime('%Y-%m-%d %H:%M'), 'source_url': fam['source_url'],
                         'retrieved': fam['retrieved']})
    rows.sort(key=lambda r: (r['at'], r['key']))
    _RELEASES.clear()
    _RELEASES.update(stamp=stamp, rows=rows, coverage={'covered_through': through.isoformat(),
                                                       'retrieved': min(retrieved) if retrieved else None})
    return _RELEASES


def release_schedule(path: Path | None = None) -> list[dict]:
    """Every release in the official table, sorted by time: {key, label, release, reference, agency, importance,
    kalshi_series, at, local, source_url, retrieved}. ``at`` is the release time in UTC ('YYYY-MM-DDTHH:MM:SSZ', the
    format lab.desk.intel.calendar serves), ``local`` the same time in New York as published ('YYYY-MM-DD HH:MM').

    Strict: a release without a field, an https source or a retrieval time, an importance outside 1-3, a malformed date or
    time, dates out of order, or a table without ``covered_through`` (or with a date after it) raises ValueError
    (tests/calendars/test_release_calendar.py keeps the committed table valid). Read once per file version."""
    return [{**r, 'kalshi_series': list(r['kalshi_series'])} for r in _load(path)['rows']]


def release_coverage(path: Path | None = None) -> dict:
    """What the table covers: {covered_through, retrieved}. ``covered_through`` (YYYY-MM-DD) is the last day through
    which it lists every release of every series it holds; after it the catalysts have no official times (lab.desk.intel
    serves this as ``release_table``). ``retrieved`` is the oldest of the releases' read times. Raises as
    ``release_schedule`` does."""
    return dict(_load(path)['coverage'])
