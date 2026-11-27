"""NWS point forecasts for Kalshi daily-high markets: stations, PFM parsing, bracket odds.

Kalshi's US daily-high series (KXHIGHNY, KXHIGHCHI, ...) settle on the maximum temperature at
one NWS climate station (e.g. CLINYC = Central Park) for the climate day, midnight to
midnight local *standard* time. The rules name the station and, since Aug 2026, The Weather
Company as the reporting source (its value agreed with the NWS Daily Climate Report on every
checked event, see ``results/kalshi_weather.md``).

The forecast is the NWS forecasters' own point forecast for that station, as published in the
Point Forecast Matrices product (PFM, issued by each Weather Forecast Office ~2-6 times a day).
The same product is archived by the Iowa Environmental Mesonet (backtests) and served live by
api.weather.gov (the scanner), so the backtest and the live scanner read identical inputs.
The PFM daytime Max covers 7am-7pm local standard time while the settlement high covers the whole
climate day, so the forecast high is the larger of the Max and the 3-hourly temperatures forecast
inside the climate day (before a cold front the high can come at midnight); the per-station error
model (bias, sd) absorbs what remains.
"""
from __future__ import annotations

import json
import math
import re
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import NormalDist
from zoneinfo import ZoneInfo

NWS_API = 'https://api.weather.gov'
NWS_UA = {'User-Agent': 'research-desk weather_fair (paper research; github.com/example-user)',
          'Accept': 'application/ld+json'}


@dataclass(frozen=True)
class Station:
    climate: str       # NWS climate site named in the Kalshi rules (CLIxxx)
    lat: float
    lon: float
    tz: str
    wfo: str           # forecast office whose PFM carries the point


# Kalshi series -> settlement station. Coordinates are the ASOS site of the climate report;
# the PFM point nearest to them (within MAX_POINT_KM) is used.
STATIONS = {
    'KXHIGHNY': Station('CLINYC', 40.7789, -73.9692, 'America/New_York', 'OKX'),       # Central Park
    'KXHIGHCHI': Station('CLIMDW', 41.7842, -87.7553, 'America/Chicago', 'LOT'),       # Chicago Midway
    'KXHIGHMIA': Station('CLIMIA', 25.7906, -80.3164, 'America/New_York', 'MFL'),      # Miami Intl
    'KXHIGHAUS': Station('CLIAUS', 30.1831, -97.6799, 'America/Chicago', 'EWX'),       # Austin Bergstrom
    'KXHIGHDEN': Station('CLIDEN', 39.8466, -104.6562, 'America/Denver', 'BOU'),       # Denver Intl
    'KXHIGHLAX': Station('CLILAX', 33.9382, -118.3866, 'America/Los_Angeles', 'LOX'),  # LAX
    'KXHIGHPHIL': Station('CLIPHL', 39.8733, -75.2268, 'America/New_York', 'PHI'),     # Philadelphia Intl
    'KXHIGHTATL': Station('CLIATL', 33.6301, -84.4418, 'America/New_York', 'FFC'),     # Atlanta Hartsfield
    'KXHIGHTBOS': Station('CLIBOS', 42.3606, -71.0097, 'America/New_York', 'BOX'),     # Boston Logan
    'KXHIGHTDAL': Station('CLIDFW', 32.8998, -97.0403, 'America/Chicago', 'FWD'),      # Dallas/Fort Worth
    'KXHIGHTDC': Station('CLIDCA', 38.8483, -77.0342, 'America/New_York', 'LWX'),      # Reagan National
    'KXHIGHTEWR': Station('CLIEWR', 40.6825, -74.1694, 'America/New_York', 'OKX'),     # Newark
    'KXHIGHTHOU': Station('CLIHOU', 29.6375, -95.2825, 'America/Chicago', 'HGX'),      # Houston Hobby
    'KXHIGHTLV': Station('CLILAS', 36.0719, -115.1634, 'America/Los_Angeles', 'VEF'),  # Las Vegas
    'KXHIGHTMIN': Station('CLIMSP', 44.8831, -93.2289, 'America/Chicago', 'MPX'),      # Minneapolis-St Paul
    'KXHIGHTNOLA': Station('CLIMSY', 29.9933, -90.2511, 'America/Chicago', 'LIX'),     # New Orleans Armstrong
    'KXHIGHTOKC': Station('CLIOKC', 35.3889, -97.6006, 'America/Chicago', 'OUN'),      # Oklahoma City
    'KXHIGHTPHX': Station('CLIPHX', 33.4278, -112.0036, 'America/Phoenix', 'PSR'),     # Phoenix Sky Harbor
    'KXHIGHTSATX': Station('CLISAT', 29.5443, -98.4839, 'America/Chicago', 'EWX'),     # San Antonio
    'KXHIGHTSDF': Station('CLISDF', 38.1811, -85.7392, 'America/New_York', 'LMK'),     # Louisville
    'KXHIGHTSEA': Station('CLISEA', 47.4447, -122.3144, 'America/Los_Angeles', 'SEW'),  # Seattle-Tacoma
    'KXHIGHTSFO': Station('CLISFO', 37.6197, -122.3656, 'America/Los_Angeles', 'MTR'),  # San Francisco Intl
    'KXHIGHTSAN': Station('CLISAN', 32.7336, -117.1831, 'America/Los_Angeles', 'SGX'),  # San Diego
    'KXHIGHTTTN': Station('CLITTN', 40.2767, -74.8156, 'America/New_York', 'PHI'),     # Trenton Mercer
}
MAX_POINT_KM = 15.0
TZ_ABBR = {'EST': -5, 'EDT': -4, 'CST': -6, 'CDT': -5, 'MST': -7, 'MDT': -6, 'PST': -8, 'PDT': -7}
MONTHS = {m: i + 1 for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split())}
AVAILABLE_AFTER = 300  # seconds from issuance until a product is assumed public (it is sent at once)


# ---------------------------------------------------------------- PFM parsing

def _km(lat1, lon1, lat2, lon2) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


_ISSUED = re.compile(r'^\s*(\d{1,4}) (AM|PM) ([A-Z]{3}) \w{3} (\w{3}) (\d{1,2}) (\d{4})\s*$', re.M)
_WMO = re.compile(r'^[A-Z]{4}\d{2} [A-Z]{4} (\d{2})(\d{2})(\d{2})', re.M)
_LATLON = re.compile(r'^\s*(\d+\.\d+)([NS])\s+(\d+\.\d+)([EW])\s+Elev', re.M)


def issued_at(text: str) -> datetime | None:
    """Issuance time (UTC) of one product: the WMO header's day/hour/minute, dated by the
    human-readable issuance line (which carries month and year)."""
    m = _ISSUED.search(text)
    if not m or m.group(3) not in TZ_ABBR or m.group(4).upper() not in MONTHS:
        return None
    hhmm = m.group(1).zfill(4)
    hour = int(hhmm[:2]) % 12 + (12 if m.group(2) == 'PM' else 0)
    local = datetime(int(m.group(6)), MONTHS[m.group(4).upper()], int(m.group(5)), hour, int(hhmm[2:]))
    t = (local - timedelta(hours=TZ_ABBR[m.group(3)])).replace(tzinfo=timezone.utc)
    w = _WMO.search(text)
    if w:  # the WMO time is the transmission time; take it when it is within a day of the issuance line
        day, hh, mm = int(w.group(1)), int(w.group(2)), int(w.group(3))
        for delta in (0, -1, 1):
            base = t + timedelta(days=delta)
            try:
                cand = base.replace(day=day, hour=hh, minute=mm, second=0)
            except ValueError:
                continue
            if abs((cand - t).total_seconds()) <= 6 * 3600:
                return max(cand, t)
    return t


def _tokens(line: str) -> list[tuple[int, str]]:
    """(end column, token) for each whitespace-separated token."""
    return [(m.end(), m.group()) for m in re.finditer(r'\S+', line)]


def point_block(text: str, lat: float, lon: float, max_km: float = MAX_POINT_KM) -> str | None:
    """The PFM point block nearest to (lat, lon), if one lies within max_km."""
    best = None
    for block in text.split('$$'):
        m = _LATLON.search(block)
        if not m:
            continue
        plat = float(m.group(1)) * (1 if m.group(2) == 'N' else -1)
        plon = float(m.group(3)) * (1 if m.group(4) == 'E' else -1)
        d = _km(lat, lon, plat, plon)
        if d <= max_km and (best is None or d < best[0]):
            best = (d, block)
    return best[1] if best else None


def first_column_utc(lines: list[str], utc_i: int, h0: int, issued: datetime) -> datetime:
    """UTC time of the table's first 3-hourly column. The table can start hours before issuance
    (a 1pm update starts at 4am local), so the date comes from the Date row's first label and the
    hour from the local-time row; without them, the latest h0 at or before issuance + 3h."""
    date_row = next((ln for ln in lines[max(0, utc_i - 3):utc_i] if ln.startswith('Date')), '')
    local_row = lines[utc_i - 1] if utc_i else ''
    d = re.search(r'(\d{2})/(\d{2})/(\d{2})', date_row)
    lab = local_row.split()
    if d and len(lab) > 2 and lab[0] in TZ_ABBR and lab[2].isdigit():
        local = datetime(2000 + int(d.group(3)), int(d.group(1)), int(d.group(2)), int(lab[2]))
        t0 = (local - timedelta(hours=TZ_ABBR[lab[0]])).replace(tzinfo=timezone.utc)
        if t0.hour == h0 and abs((t0 - issued).total_seconds()) <= 24 * 3600:
            return t0
    t0 = issued.replace(minute=0, second=0, microsecond=0) + timedelta(hours=3)
    while t0.hour != h0:
        t0 -= timedelta(hours=1)
    return t0


def block_highs(block: str, issued: datetime, tz: str) -> dict[str, int]:
    """Daytime Max temperatures per local date from the 3-hourly section of one PFM point.

    The Min/Max row puts each value under the 3-hourly column that ends its period: a
    daytime Max under the ~7pm local column, an overnight Min under the ~7am column."""
    lines = block.splitlines()
    utc_i = next((i for i, ln in enumerate(lines) if ln.startswith('UTC 3hrly')), None)
    if utc_i is None:
        return {}
    cols = [(end, int(tok)) for end, tok in _tokens(lines[utc_i])[2:] if tok.isdigit()]
    if not cols:
        return {}
    row = next((ln for ln in lines[utc_i + 1:utc_i + 4] if ln.startswith(('Min/Max', 'Max/Min'))), None)
    if row is None:
        return {}
    t0 = first_column_utc(lines, utc_i, cols[0][1], issued)
    zone = ZoneInfo(tz)
    at = lambda k: (t0 + timedelta(hours=3 * k)).astimezone(zone)
    col = lambda end: next((i for i, (e, _) in enumerate(cols) if abs(e - end) <= 1), None)
    out = {}
    for end, tok in _tokens(row)[1:]:
        k = col(end)
        if k is not None and re.fullmatch(r'-?\d{1,3}', tok) and 16 <= at(k).hour <= 21:
            out[at(k).date().isoformat()] = int(tok)  # end of the daytime period -> the Max for that local date
    # The settlement high covers the climate day (midnight to midnight local standard time), not just
    # 7am-7pm: before a cold front the day's high can come at midnight. Take the larger of the daytime
    # Max and the 3-hourly temperatures forecast inside that climate day.
    temp = next((ln for ln in lines[utc_i + 1:utc_i + 6] if ln.startswith('Temp ')), None)
    std = datetime(2025, 1, 15, tzinfo=zone).utcoffset()  # local standard time (no DST in January)
    for end, tok in _tokens(temp)[1:] if temp else []:
        k = col(end)
        if k is None or not re.fullmatch(r'-?\d{1,3}', tok):
            continue
        day = ((t0 + timedelta(hours=3 * k)).replace(tzinfo=None) + std).date().isoformat()
        if day in out:
            out[day] = max(out[day], int(tok))
    return out


def split_products(raw: str) -> list[str]:
    """Split an archive dump (products separated by ^A ... ^C) into product texts."""
    parts = [p for p in re.split(r'\x01', raw) if p.strip()]
    return [p.split('\x03')[0] for p in parts]


def parse_pfm(text: str, series: str) -> tuple[datetime, dict[str, int]] | None:
    """(issued UTC, {local date: forecast daytime max °F}) for the series' station, or None."""
    st = STATIONS[series]
    issued = issued_at(text)
    block = point_block(text, st.lat, st.lon)
    if issued is None or block is None:
        return None
    highs = block_highs(block, issued, st.tz)
    return (issued, highs) if highs else None


# ---------------------------------------------------------------- live product (api.weather.gov)

def _nws_get(url: str, timeout: int = 20) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=NWS_UA), timeout=timeout) as r:
        return json.load(r)


def latest_pfm(wfo: str, get=_nws_get) -> str | None:
    """Text of the newest PFM issued by a forecast office (api.weather.gov, needs a User-Agent)."""
    listing = get(f'{NWS_API}/products/types/PFM/locations/{wfo}')
    items = listing.get('@graph') or listing.get('features') or []
    if not items:
        return None
    pid = items[0].get('id') or items[0].get('@id', '').rsplit('/', 1)[-1]
    return get(f'{NWS_API}/products/{pid}').get('productText')


# ---------------------------------------------------------------- probability of a bracket

def climate_date(event_ticker: str) -> date:
    """KXHIGHNY-26SEP23 -> 2026-09-23."""
    code = event_ticker.rsplit('-', 1)[1]
    return date(2000 + int(code[:2]), MONTHS[code[2:5]], int(code[5:7]))


def integer_range(strike_type: str, floor, cap) -> tuple[float, float]:
    """Inclusive integer range of the settled high that pays YES ('greater' f -> >= f+1,
    'less' c -> <= c-1, 'between' [f, c])."""
    if strike_type == 'greater':
        return math.floor(float(floor)) + 1, math.inf
    if strike_type == 'less':
        return -math.inf, math.ceil(float(cap)) - 1
    if strike_type == 'between':
        return math.ceil(float(floor)), math.floor(float(cap))
    raise ValueError(f'unknown strike_type {strike_type}')


def bracket_prob(mu: float, sd: float, strike_type: str, floor, cap) -> float:
    """P(settled integer high in the market's YES range) for a Normal(mu, sd) high rounded to °F."""
    lo, hi = integer_range(strike_type, floor, cap)
    nd = NormalDist(mu, sd)
    upper = 1.0 if hi == math.inf else nd.cdf(hi + 0.5)
    lower = 0.0 if lo == -math.inf else nd.cdf(lo - 0.5)
    return min(1.0, max(0.0, upper - lower))
