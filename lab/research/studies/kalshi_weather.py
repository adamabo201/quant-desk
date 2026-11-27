"""Free weather forecasts vs Kalshi daily high-temperature markets, net of fees.

    HOLDOUT_REVIEW=<review> python -m lab.research.studies.kalshi_weather [--series KXHIGHNY,KXHIGHCHI] [--no-depth] [--force]

Question: does a free, archived numerical forecast (Open-Meteo) priced through a simple
error model beat the Kalshi quote on daily-high bracket markets after taker fees?

Design (fixed before looking at market outcomes or P&L):

* Universe: every settled KXHIGH* series whose settlement station is a US NWS
  climate site (CLIxxx) — see STATIONS. Event dates in [WINDOW_START, WINDOW_END],
  every SAMPLE_EVERY_N_DAYS-th calendar date (all cities on that date) because Kalshi's
  historical candle endpoint is one request per ticker and throttled.
  Event date D is parsed from the event ticker (e.g. KXHIGHNY-26SEP23 -> 2026-09-23).
* Ground truth: the Kalshi result of each market (P&L) and the event's
  ``expiration_value`` (the settled high, used to fit/verify the error model).
* Forecast vintage (no look-ahead). Open-Meteo Previous Runs API,
  ``temperature_2m_previous_dayN`` (hourly, °F). Verified empirically against the
  Single Runs API: the value at valid hour h comes from the latest model run with
  init <= h - 24N hours. The forecast high for day D is the max of those hourly values
  over the NWS climate day (00:00-24:00 local *standard* time). So every input was
  initialised no later than (D 23:00 LST) - 24N:
    - decision ``d1_14`` = D-1 14:00 local clock, uses previous_day2
      -> latest init <= D-1 00:00 local daylight time (>= 14h before the decision);
    - decision ``d0_08`` = D   08:00 local clock, uses previous_day1
      -> latest init <= D 00:00 local daylight time (>= 8h before the decision,
         longer than any used model's publication lag of <= ~7h).
  Both forecasts are older than the newest run available at decision time, which
  handicaps the model but guarantees it was public.
* Error model: actual_high - forecast_high ~ Normal(bias, sd) per (city, decision),
  fitted on discovery events only; the settled high is an integer, so
  P(Y = k) = Phi((k+.5-mu)/sd) - Phi((k-.5-mu)/sd). Kalshi strikes: 'greater' f -> Y >= f+1,
  'less' c -> Y <= c-1, 'between' [f, c] inclusive.
* Model selection (forecast skill only, no prices): among MODELS the one with the
  lowest discovery MAE of the bias-corrected forecast high, pooled over cities.
* Quote at decision time t: the latest hourly candle ending at or before t (candles
  are sparse: they appear only when something changed). Needs 0 < bid < ask < 1.
* Trade: buy YES at ask if p - ask - fee(ask) > theta; buy NO at 1-bid if
  (1-p) - (1-bid) - fee(1-bid) > theta; at most one side per market. Fees: taker,
  0.07 * C * P * (1-P) for one ORDER_SIZE-contract fill, rounded up as lab.predmarkets.kalshi.taker_fee
  does (lab.predmarkets.kalshi.taker_fee), per contract.
* Split: first 60% of distinct event dates = discovery, last 40% = holdout (calendar
  split on date only). The theta grid x decision x price-band filter is evaluated on
  discovery; ONE rule (max event-clustered t with >= MIN_TRADES trades) is then
  reported on the holdout once.
"""
from __future__ import annotations

import argparse
import http.client
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from lab.research import registry
from lab.predmarkets import kalshi
from lab.paths import REPO as ROOT

RESULTS = ROOT / 'lab' / 'results'
CACHE = ROOT / 'data' / 'cache' / 'weather'

WINDOW_START = '2025-04-01'
WINDOW_END = '2026-09-22'          # event dates, inclusive
DISCOVERY_FRAC = 0.60
# Kalshi serves candles of markets settled before its historical cutoff one ticker per request and
# throttles that endpoint to ~2-3 req/s, so events are sampled on every Nth calendar date (all cities
# on a sampled date; outcome-independent). The error model still uses every day.
SAMPLE_EVERY_N_DAYS = 3
ORDER_SIZE = 100                   # contracts per order for fee rounding
MIN_TRADES = 200                   # a discovery rule must reach this to be ranked
MIN_SD = 1.0                       # floor on the fitted error sd, °F
THETAS = (0.0, 0.02, 0.05, 0.08, 0.10, 0.15, 0.20)
BANDS = {'all': (0.0, 1.0), 'mid_10_90': (0.10, 0.90)}   # filter on the price paid
SIDE_FILTERS = ('both', 'yes_only', 'no_only')
MODELS = ('ncep_nbm_conus', 'gfs_seamless', 'ecmwf_ifs025')
BOOT = 2000
SEED = 20260925

# decision name -> (day offset from event date, local clock hour, previous_dayN)
DECISIONS = {'d1_14': (-1, 14, 2), 'd0_08': (0, 8, 1)}

# Series -> (NWS climate station in the rules, lat, lon, IANA tz). Coordinates are the
# ASOS site the climate report is taken from.
STATIONS = {
    'KXHIGHNY': ('CLINYC', 40.7789, -73.9692, 'America/New_York'),     # Central Park
    'KXHIGHCHI': ('CLIMDW', 41.7842, -87.7553, 'America/Chicago'),     # Chicago Midway
    'KXHIGHMIA': ('CLIMIA', 25.7906, -80.3164, 'America/New_York'),    # Miami Intl
    'KXHIGHAUS': ('CLIAUS', 30.1831, -97.6799, 'America/Chicago'),     # Austin Bergstrom
    'KXHIGHDEN': ('CLIDEN', 39.8466, -104.6562, 'America/Denver'),     # Denver Intl
    'KXHIGHLAX': ('CLILAX', 33.9382, -118.3866, 'America/Los_Angeles'),  # LAX
    'KXHIGHPHIL': ('CLIPHL', 39.8733, -75.2268, 'America/New_York'),   # Philadelphia Intl
    'KXHIGHTATL': ('CLIATL', 33.6301, -84.4418, 'America/New_York'),   # Atlanta Hartsfield
    'KXHIGHTBOS': ('CLIBOS', 42.3606, -71.0097, 'America/New_York'),   # Boston Logan
    'KXHIGHTDAL': ('CLIDFW', 32.8998, -97.0403, 'America/Chicago'),    # Dallas/Fort Worth
    'KXHIGHTDC': ('CLIDCA', 38.8483, -77.0342, 'America/New_York'),    # Reagan National
    'KXHIGHTEWR': ('CLIEWR', 40.6825, -74.1694, 'America/New_York'),   # Newark
    'KXHIGHTHOU': ('CLIHOU', 29.6375, -95.2825, 'America/Chicago'),    # Houston Hobby
    'KXHIGHTLV': ('CLILAS', 36.0719, -115.1634, 'America/Los_Angeles'),  # Las Vegas
    'KXHIGHTMIN': ('CLIMSP', 44.8831, -93.2289, 'America/Chicago'),    # Minneapolis-St Paul
    'KXHIGHTNOLA': ('CLIMSY', 29.9933, -90.2511, 'America/Chicago'),   # New Orleans Armstrong
    'KXHIGHTOKC': ('CLIOKC', 35.3889, -97.6006, 'America/Chicago'),    # Oklahoma City
    'KXHIGHTPHX': ('CLIPHX', 33.4278, -112.0036, 'America/Phoenix'),   # Phoenix Sky Harbor
    'KXHIGHTSATX': ('CLISAT', 29.5443, -98.4839, 'America/Chicago'),   # San Antonio
    'KXHIGHTSDF': ('CLISDF', 38.1811, -85.7392, 'America/New_York'),   # Louisville
    'KXHIGHTSEA': ('CLISEA', 47.4447, -122.3144, 'America/Los_Angeles'),  # Seattle-Tacoma
    'KXHIGHTSFO': ('CLISFO', 37.6197, -122.3656, 'America/Los_Angeles'),  # San Francisco Intl
    'KXHIGHTSAN': ('CLISAN', 32.7336, -117.1831, 'America/Los_Angeles'),  # San Diego
    'KXHIGHTTTN': ('CLITTN', 40.2767, -74.8156, 'America/New_York'),   # Trenton Mercer
}

MONTHS = {m: i + 1 for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split())}
MARKET_KEEP = ('ticker', 'event_ticker', 'strike_type', 'floor_strike', 'cap_strike', 'result', 'open_time',
               'close_time', 'expected_expiration_time', 'expiration_value', 'volume_fp', 'open_interest_fp',
               'market_type')


# ---------------------------------------------------------------- small utils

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


def event_date(event_ticker: str) -> date:
    """KXHIGHNY-26SEP23 -> 2026-09-23."""
    code = event_ticker.rsplit('-', 1)[1]
    return date(2000 + int(code[:2]), MONTHS[code[2:5]], int(code[5:7]))


def std_offset(tz: str) -> timedelta:
    """UTC offset of local *standard* time (January has no DST in the US)."""
    return datetime(2025, 1, 15, tzinfo=ZoneInfo(tz)).utcoffset()


def climate_day_utc(d: date, tz: str) -> tuple[datetime, datetime]:
    """NWS climate day: midnight to midnight local standard time, as naive UTC bounds."""
    start = datetime(d.year, d.month, d.day) - std_offset(tz)
    return start, start + timedelta(days=1)


def decision_time(d: date, tz: str, decision: str) -> int:
    """Unix time of the decision (local clock, DST-aware)."""
    off, hour, _ = DECISIONS[decision]
    dd = d + timedelta(days=off)
    return int(datetime(dd.year, dd.month, dd.day, hour, tzinfo=ZoneInfo(tz)).timestamp())


def latest_init_used(d: date, tz: str, decision: str) -> int:
    """Upper bound on the init time of any model run behind the forecast (Unix)."""
    _, end = climate_day_utc(d, tz)
    lead_days = DECISIONS[decision][2]
    last_hour = end - timedelta(hours=1)
    return int((last_hour - timedelta(hours=24 * lead_days)).replace(tzinfo=timezone.utc).timestamp())


# ---------------------------------------------------------------- Kalshi markets

def _slim_market(m: dict) -> dict:
    out = {k: m.get(k) for k in MARKET_KEEP}
    rules = m.get('rules_primary') or ''
    out['source'] = ('weather_company' if 'Weather Company' in rules
                     else 'nws_cli' if 'National Weather Service' in rules else 'other')
    st = re.search(r'\((CLI[A-Z]{3})\)', rules)
    out['rules_station'] = st.group(1) if st else None
    out['rules_place'] = (re.search(r'recorded (?:at|in) (.*?) for ', rules) or [None, None])[1]
    return out


def series_markets(series: str) -> list[dict]:
    """Settled markets of a series with event dates in the window (live + historical)."""
    path = CACHE / 'markets' / f'{series}_{WINDOW_START}_{WINDOW_END}.json'
    cached = _read(path)
    if cached is not None:
        return cached
    lo, hi = date.fromisoformat(WINDOW_START), date.fromisoformat(WINDOW_END)
    min_close = int(datetime(lo.year, lo.month, lo.day, tzinfo=timezone.utc).timestamp())
    seen: dict[str, dict] = {}
    for path_, params, stop in (
            ('/markets', {'series_ticker': series, 'status': 'settled', 'min_close_ts': min_close}, None),
            ('/historical/markets', {'series_ticker': series}, min_close)):
        for m in kalshi._page(path_, params, stop_before_close_ts=stop):
            try:
                d = event_date(m['event_ticker'])
            except (ValueError, KeyError, IndexError):
                continue
            if lo <= d <= hi and m.get('result') in ('yes', 'no'):
                seen.setdefault(m['ticker'], _slim_market(m))
    out = sorted(seen.values(), key=lambda m: (m['event_ticker'], m['ticker']))
    _write(path, out)
    return out


# ---------------------------------------------------------------- Kalshi candles

def event_candles(series: str, event: str, tickers: list[str], start_ts: int, end_ts: int) -> dict[str, list[dict]]:
    """Hourly candles for one event's markets, cached per event.

    Live markets come from the batch endpoint; markets settled before the historical
    cutoff are silently omitted there and fetched one by one from /historical.
    """
    path = CACHE / 'candles' / series / f'{event}.json'
    out = _read(path) or {}
    missing = [t for t in tickers if t not in out]
    if not missing:
        return out
    params = {'start_ts': start_ts, 'end_ts': end_ts, 'period_interval': 60}
    d = kalshi.get('/markets/candlesticks', dict(params, market_tickers=','.join(missing)))
    for m in d.get('markets') or []:
        out[m['market_ticker']] = [kalshi._slim_candle(c) for c in m.get('candlesticks') or []]
    for t in missing:
        if t not in out:
            try:
                d = kalshi.get(f'/historical/markets/{t}/candlesticks', params)
                out[t] = [kalshi._slim_candle(c) for c in d.get('candlesticks') or []]
            except RuntimeError as e:
                if '404' not in str(e):
                    raise
                out[t] = []
    _write(path, out)
    return out


# ---------------------------------------------------------------- Open-Meteo forecasts

OM_URL = 'https://previous-runs-api.open-meteo.com/v1/forecast'
OM_STATS = {'requests': 0}


def _json_get(url: str, retries: int = 6) -> dict:
    """GET JSON with retries on throttling, server errors and truncated bodies."""
    for attempt in range(retries):
        if url.startswith(OM_URL):
            OM_STATS['requests'] += 1
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=kalshi.UA), timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode('utf-8', 'replace')
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise RuntimeError(f'HTTP {e.code} for {url[:80]}: {body}') from e
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, ValueError):
            if attempt == retries - 1:
                raise
        time.sleep(min(60.0, 2.0 * 2 ** attempt))
    raise RuntimeError('unreachable')


def _om_get(params: dict) -> dict:
    return _json_get(OM_URL + '?' + urllib.parse.urlencode(params))


def hourly_forecasts(series: str, model: str) -> pd.DataFrame:
    """Hourly previous_day1/day2 2 m temperature (°F, UTC index) for a station, cached."""
    _, lat, lon, _ = STATIONS[series]
    path = CACHE / 'openmeteo' / f'{series}_{model}_{WINDOW_START}_{WINDOW_END}.json'
    d = _read(path)
    if d is None:
        start = date.fromisoformat(WINDOW_START) - timedelta(days=2)
        end = date.fromisoformat(WINDOW_END) + timedelta(days=1)
        d = _om_get({'latitude': lat, 'longitude': lon, 'start_date': start.isoformat(), 'end_date': end.isoformat(),
                     'hourly': 'temperature_2m_previous_day1,temperature_2m_previous_day2',
                     'temperature_unit': 'fahrenheit', 'timezone': 'UTC', 'models': model})
        _write(path, d)
    h = d['hourly']
    df = pd.DataFrame({'d1': h['temperature_2m_previous_day1'], 'd2': h['temperature_2m_previous_day2']},
                      index=pd.to_datetime(h['time']), dtype=float)
    df.attrs['grid'] = (d.get('latitude'), d.get('longitude'), d.get('elevation'))
    return df


def forecast_high(hourly: pd.DataFrame, d: date, tz: str, lead_days: int, min_hours: int = 22) -> float:
    """Max of the lead-``lead_days`` hourly forecast over the NWS climate day, NaN if too sparse."""
    start, end = climate_day_utc(d, tz)
    col = f'd{lead_days}'
    vals = hourly.loc[(hourly.index >= start) & (hourly.index < end), col].dropna()
    return float(vals.max()) if len(vals) >= min_hours else float('nan')


def load_universe() -> list[dict]:
    """All settled markets for STATIONS series, with series/station attached."""
    with ThreadPoolExecutor(6) as pool:
        lists = dict(zip(STATIONS, pool.map(series_markets, STATIONS)))
    out = []
    for s, ms in lists.items():
        for m in ms:
            if in_sample(event_date(m['event_ticker'])):
                out.append(m | {'series': s, 'date': event_date(m['event_ticker']).isoformat()})
    return out


def in_sample(d: date) -> bool:
    return (d - date.fromisoformat(WINDOW_START)).days % SAMPLE_EVERY_N_DAYS == 0


def fetch_all_candles(markets: list[dict], threads: int = 8) -> dict[str, list[dict]]:
    """Candles for every event from its earliest open to one hour past the last decision."""
    events: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for m in markets:
        events[(m['series'], m['event_ticker'])].append(m)

    def one(item):
        (s, e), ms = item
        tz = STATIONS[s][3]
        d = event_date(e)
        start = min(kalshi.ts(m['open_time']) for m in ms) - 3600
        end = max(decision_time(d, tz, k) for k in DECISIONS) + 3600
        return event_candles(s, e, sorted(m['ticker'] for m in ms), start, max(end, start + 7200))

    out: dict[str, list[dict]] = {}
    items = sorted(events.items(), key=lambda kv: (event_date(kv[0][1]), kv[0][1]))  # oldest first
    t0 = time.time()
    with ThreadPoolExecutor(threads) as pool:
        for i, res in enumerate(pool.map(one, items)):
            out.update(res)
            if (i + 1) % 100 == 0:
                print(f'  candles: {i + 1}/{len(items)} events, {kalshi.STATS} '
                      f'{time.time() - t0:.0f}s', flush=True)
    return out


# ---------------------------------------------------------------- NWS CLI truth (IEM archive)

IEM_URL = 'https://mesonet.agron.iastate.edu/json/cli.py'


def cli_highs(series: str) -> dict[str, int]:
    """Daily highs from the NWS Daily Climate Report (IEM archive), keyed by ISO date."""
    station = 'K' + STATIONS[series][0][3:]
    out: dict[str, int] = {}
    for year in range(date.fromisoformat(WINDOW_START).year, date.fromisoformat(WINDOW_END).year + 1):
        path = CACHE / 'cli' / f'{station}_{year}.json'
        d = _read(path)
        if d is None or (year == date.fromisoformat(WINDOW_END).year and not _covers(d, WINDOW_END)):
            d = _json_get(IEM_URL + '?' + urllib.parse.urlencode({'station': station, 'year': year}))
            _write(path, d)
        for row in d.get('results') or []:
            if isinstance(row.get('high'), (int, float)):
                out[row['valid']] = int(row['high'])
    return out


def _covers(d: dict, day: str) -> bool:
    return any(r.get('valid', '') >= day for r in d.get('results') or [])


# ---------------------------------------------------------------- probability model

def integer_range(strike_type: str, floor, cap) -> tuple[float, float]:
    """Inclusive integer range [lo, hi] of the settled high that makes the market YES."""
    if strike_type == 'greater':
        return math.floor(float(floor)) + 1, math.inf
    if strike_type == 'less':
        return -math.inf, math.ceil(float(cap)) - 1
    if strike_type == 'between':
        return math.ceil(float(floor)), math.floor(float(cap))
    raise ValueError(f'unknown strike_type {strike_type}')


def bracket_prob(mu: float, sd: float, strike_type: str, floor, cap) -> float:
    """P(integer high in the market's YES range) for a Normal(mu, sd) continuous high rounded to °F."""
    lo, hi = integer_range(strike_type, floor, cap)
    nd = NormalDist(mu, sd)
    upper = 1.0 if hi == math.inf else nd.cdf(hi + 0.5)
    lower = 0.0 if lo == -math.inf else nd.cdf(lo - 0.5)
    return max(0.0, upper - lower)


def market_yes(strike_type: str, floor, cap, high: float) -> bool:
    lo, hi = integer_range(strike_type, floor, cap)
    return lo <= high <= hi


def forecast_table(dates: list[date]) -> pd.DataFrame:
    """Forecast highs per (series, date) for every model and lead, plus the model mean."""
    rows = []
    for s, (_, _, _, tz) in STATIONS.items():
        hourly = {m: hourly_forecasts(s, m) for m in MODELS}
        cli = cli_highs(s)
        for d in dates:
            r = {'series': s, 'date': d.isoformat(), 'cli_high': cli.get(d.isoformat(), np.nan)}
            for lead in (1, 2):
                vals = [forecast_high(hourly[m], d, tz, lead) for m in MODELS]
                for m, v in zip(MODELS, vals):
                    r[f'{m}_{lead}'] = v
                r[f'mean3_{lead}'] = float(np.mean(vals)) if all(np.isfinite(vals)) else np.nan
            rows.append(r)
    return pd.DataFrame(rows)


FORECASTS = MODELS + ('mean3',)


def fit_error_model(ft: pd.DataFrame, split: str) -> tuple[dict, dict, list[dict]]:
    """Choose one forecast per decision and fit Normal(bias, sd) per (series, decision).

    Uses only dates < split. Returns (chosen forecast per decision, params, skill table).
    """
    disc = ft[(ft['date'] < split) & ft['cli_high'].notna()]
    chosen, params, skill = {}, {}, []
    for dec, (_, _, lead) in DECISIONS.items():
        best = None
        for f in FORECASTS:
            col = f'{f}_{lead}'
            g = disc.dropna(subset=[col])
            resid = g['cli_high'] - g[col]
            centred = resid - resid.groupby(g['series']).transform('mean')
            row = {'decision': dec, 'forecast': f, 'lead_days': lead, 'n': len(g),
                   'bias': round(float(resid.mean()), 3), 'sd_raw': round(float(resid.std()), 3),
                   'mae_city_bias_corrected': round(float(centred.abs().mean()), 3),
                   'rmse_city_bias_corrected': round(float(np.sqrt((centred ** 2).mean())), 3)}
            skill.append(row)
            if best is None or row['mae_city_bias_corrected'] < best['mae_city_bias_corrected']:
                best = row
        chosen[dec] = best['forecast']
        col = f'{best["forecast"]}_{lead}'
        g = disc.dropna(subset=[col])
        for s, gs in g.groupby('series'):
            resid = gs['cli_high'] - gs[col]
            params[(s, dec)] = {'bias': float(resid.mean()), 'sd': max(MIN_SD, float(resid.std())), 'n': len(gs)}
    return chosen, params, skill


# ---------------------------------------------------------------- observations

def quote_at(candles: list[dict], t: int) -> dict | None:
    """Latest candle ending at or before t (candles are sparse; the last one is the standing quote)."""
    best = None
    for c in candles:
        if c['t'] <= t and (best is None or c['t'] > best['t']):
            best = c
    return best


def taker_fee(price: float) -> float:
    """Per-contract taker fee: lab.predmarkets.kalshi.taker_fee for one ORDER_SIZE-contract fill (all KXHIGH series: m=1)."""
    return kalshi.taker_fee(price, ORDER_SIZE, 1.0) / ORDER_SIZE


def observations(markets: list[dict], cndl: dict, ft: pd.DataFrame, chosen: dict, params: dict,
                 split: str) -> tuple[pd.DataFrame, dict]:
    fmap = ft.set_index(['series', 'date'])
    events: dict[str, list[dict]] = defaultdict(list)
    for m in markets:
        events[m['event_ticker']].append(m)
    rows, skipped = [], defaultdict(int)
    for e, ms in events.items():
        if sum(m['result'] == 'yes' for m in ms) != 1:
            skipped['event_not_exactly_one_yes'] += 1
            continue
        s, d = ms[0]['series'], event_date(e)
        tz = STATIONS[s][3]
        for dec, (_, _, lead) in DECISIONS.items():
            t = decision_time(d, tz, dec)
            f = fmap.loc[(s, d.isoformat()), f'{chosen[dec]}_{lead}']
            p_ = params.get((s, dec))
            if not np.isfinite(f) or p_ is None:
                skipped[f'{dec}_no_forecast'] += len(ms)
                continue
            mu, sd = f + p_['bias'], p_['sd']
            for m in ms:
                if not (kalshi.ts(m['open_time']) <= t < kalshi.ts(m['close_time'])):
                    skipped[f'{dec}_not_open'] += 1
                    continue
                cs = cndl.get(m['ticker']) or []
                c = quote_at(cs, t)
                if c is None:
                    skipped[f'{dec}_no_candle'] += 1
                    continue
                bid, ask = c['bid'], c['ask']
                if bid is None or ask is None or not (0 < bid < ask < 1):
                    skipped[f'{dec}_one_sided'] += 1
                    continue
                y = 1 if m['result'] == 'yes' else 0
                p = bracket_prob(mu, sd, m['strike_type'], m['floor_strike'], m['cap_strike'])
                no_px = 1 - bid
                rows.append({
                    'ticker': m['ticker'], 'event': e, 'series': s, 'date': d.isoformat(), 'decision': dec,
                    'half': 'discovery' if d.isoformat() < split else 'holdout', 'source': m['source'],
                    'strike_type': m['strike_type'], 'p': p, 'mu': mu, 'sd': sd, 'bid': bid, 'ask': ask,
                    'mid': (bid + ask) / 2, 'spread': ask - bid, 'stale_h': (t - c['t']) / 3600,
                    'vol24': float(sum(x['vol'] for x in cs if t - 86400 < x['t'] <= t)), 'y': y,
                    'edge_yes': p - ask - taker_fee(ask), 'edge_no': (1 - p) - no_px - taker_fee(no_px),
                    'pnl_yes': y - ask - taker_fee(ask), 'pnl_no': (1 - y) - no_px - taker_fee(no_px),
                    'cost_yes': ask, 'cost_no': no_px,
                })
    return pd.DataFrame(rows), dict(skipped)


# ---------------------------------------------------------------- statistics

def cluster_t(values, clusters) -> float:
    """Mean / cluster-robust (CR1) standard error."""
    values = np.asarray(values, float)
    n = len(values)
    if n < 2:
        return float('nan')
    _, inv = np.unique(np.asarray(clusters), return_inverse=True)
    s = np.bincount(inv, weights=values - values.mean())
    g = len(s)
    if g < 2:
        return float('nan')
    se = math.sqrt(g / (g - 1) * float((s ** 2).sum())) / n
    return float(values.mean() / se) if se > 0 else float('nan')


def cluster_ci(values, clusters, n_boot: int = BOOT, seed: int = SEED) -> list[float]:
    values = np.asarray(values, float)
    if len(values) == 0:
        return [float('nan'), float('nan')]
    _, inv = np.unique(np.asarray(clusters), return_inverse=True)
    s, n = np.bincount(inv, weights=values), np.bincount(inv).astype(float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(s), size=(n_boot, len(s)))
    means = s[idx].sum(1) / n[idx].sum(1)
    return [float(x) for x in np.quantile(means, [0.025, 0.975])]


def brier(p, y) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float(np.mean((p - y) ** 2)) if len(p) else float('nan')


def _r(x, nd=4):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def brier_table(df: pd.DataFrame) -> dict:
    out = {}
    for (dec, half), g in df.groupby(['decision', 'half']):
        pm, pk, y = g['p'].to_numpy(), g['mid'].to_numpy(), g['y'].to_numpy()
        diff = (pm - y) ** 2 - (pk - y) ** 2
        out.setdefault(dec, {})[half] = {
            'markets': len(g), 'events': int(g['event'].nunique()),
            'brier_model': _r(brier(pm, y)), 'brier_market_mid': _r(brier(pk, y)),
            'brier_blend_50_50': _r(brier((pm + pk) / 2, y)),
            'model_minus_market': _r(diff.mean(), 5), 't_event_model_minus_market': _r(cluster_t(diff, g['event']), 2),
        }
    return out


def calibration_table(df: pd.DataFrame, col: str) -> list[dict]:
    edges = [0, 0.05, 0.15, 0.3, 0.5, 0.7, 0.85, 0.95, 1.0001]
    out = []
    for iv, g in df.groupby(pd.cut(df[col], edges, right=False), observed=True):
        out.append({'bucket': f'{iv.left:.2f}-{min(iv.right, 1):.2f}', 'n': len(g),
                    'mean_prob': _r(g[col].mean()), 'win_rate': _r(g['y'].mean())})
    return out


def trades(df: pd.DataFrame, rule: dict) -> pd.DataFrame:
    """Apply a rule: one side per market-decision, the larger fee-adjusted edge if > theta."""
    g = df[df['decision'] == rule['decision']]
    lo, hi = BANDS[rule['band']]
    yes_ok = (g['edge_yes'] > rule['theta']) & g['cost_yes'].between(lo, hi)
    no_ok = (g['edge_no'] > rule['theta']) & g['cost_no'].between(lo, hi)
    if rule['sides'] == 'yes_only':
        no_ok &= False
    elif rule['sides'] == 'no_only':
        yes_ok &= False
    take_yes = yes_ok & (~no_ok | (g['edge_yes'] >= g['edge_no']))
    take_no = no_ok & ~take_yes
    t = pd.concat([g[take_yes].assign(side='yes', pnl=lambda x: x['pnl_yes'], cost=lambda x: x['cost_yes'],
                                      edge=lambda x: x['edge_yes']),
                   g[take_no].assign(side='no', pnl=lambda x: x['pnl_no'], cost=lambda x: x['cost_no'],
                                     edge=lambda x: x['edge_no'])])
    return t.sort_values(['date', 'ticker'])


def rule_stats(df: pd.DataFrame, rule: dict, full: bool = False) -> dict:
    t = trades(df, rule)
    res = dict(rule, trades=len(t), events=int(t['event'].nunique()) if len(t) else 0,
               days=int(t['date'].nunique()) if len(t) else 0)
    if len(t) < 2:
        return res
    pnl = t['pnl'].to_numpy()
    res |= {'mean_pnl': _r(pnl.mean(), 5), 't_event': _r(cluster_t(pnl, t['event']), 2),
            't_date': _r(cluster_t(pnl, t['date']), 2), 'hit_rate': _r((pnl > 0).mean()),
            'total_pnl': _r(pnl.sum(), 2), 'return_on_cost': _r(pnl.sum() / t['cost'].sum(), 4)}
    if full:
        by_day = t.groupby('date')['pnl'].sum()
        cum = by_day.cumsum()
        res |= {
            'mean_edge_claimed': _r(t['edge'].mean(), 4), 'mean_cost': _r(t['cost'].mean(), 4),
            'yes_trades': int((t['side'] == 'yes').sum()), 'no_trades': int((t['side'] == 'no').sum()),
            'event_cluster95': [_r(x, 5) for x in cluster_ci(pnl, t['event'])],
            'worst_day_pnl': _r(by_day.min(), 3), 'worst_day': by_day.idxmin(), 'best_day_pnl': _r(by_day.max(), 3),
            'max_drawdown': _r((cum - cum.cummax()).min(), 3),
            'median_spread': _r(t['spread'].median(), 4), 'median_vol24_contracts': _r(t['vol24'].median(), 1),
            'by_series': {s: {'n': len(v), 'mean_pnl': _r(v['pnl'].mean(), 4)} for s, v in t.groupby('series')},
            'by_side': {s: {'n': len(v), 'mean_pnl': _r(v['pnl'].mean(), 4)} for s, v in t.groupby('side')},
            'by_source': {s: {'n': len(v), 'mean_pnl': _r(v['pnl'].mean(), 4)} for s, v in t.groupby('source')},
        }
    return res


def rule_grid() -> list[dict]:
    return [{'decision': d, 'theta': th, 'band': b, 'sides': sd}
            for d in DECISIONS for th in THETAS for b in BANDS for sd in SIDE_FILTERS]


# ---------------------------------------------------------------- liquidity snapshot

def depth_snapshot(limit: int = 60) -> dict:
    """Present-day touch depth (contracts at best ask for YES and NO) on open KXHIGH markets."""
    rows = []
    for s in STATIONS:
        if len(rows) >= limit:
            break
        try:
            ms = kalshi.open_markets(s)
        except Exception:
            continue
        for m in ms[:6]:
            try:
                ob = kalshi.orderbook(m['ticker'], depth=3)
            except Exception:
                continue
            # buying YES lifts the best NO bid; buying NO hits the best YES bid
            ya = ob['no'][-1] if ob['no'] else None
            na = ob['yes'][-1] if ob['yes'] else None
            rows.append({'ticker': m['ticker'], 'yes_ask_px': ya and round(1 - ya[0], 4), 'yes_ask_size': ya and ya[1],
                         'no_ask_px': na and round(1 - na[0], 4), 'no_ask_size': na and na[1]})
    sizes = [r[k] for r in rows for k in ('yes_ask_size', 'no_ask_size') if r[k]]
    if not sizes:
        return {'books': len(rows)}
    return {'books': len(rows), 'median_touch_contracts': float(np.median(sizes)),
            'p25_touch_contracts': float(np.quantile(sizes, 0.25)), 'p75_touch_contracts': float(np.quantile(sizes, 0.75)),
            'taken_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%MZ'),
            'note': 'snapshot of currently open markets, not historical depth'}


# ---------------------------------------------------------------- report

def verdict(hold: dict) -> tuple[str, str]:
    n, m = hold.get('trades', 0), hold.get('mean_pnl')
    if n < 30 or m is None:
        return 'inconclusive', f'The selected rule made only {n} holdout trades.'
    if m > 0 and (hold.get('t_event') or 0) >= 2 and (hold.get('t_date') or 0) >= 2:
        return 'edge', 'The discovery-selected rule is profitable net of taker fees on the holdout with event- and date-clustered t >= 2.'
    if m <= 0:
        return 'no edge', 'The discovery-selected rule loses money net of taker fees on the holdout.'
    return 'inconclusive', 'Holdout P&L is positive but not significant under event/date-clustered inference.'


def c(x, nd=1):
    return '—' if x is None else f'{x * 100:.{nd}f}'


def write_markdown(res: dict, path: Path) -> None:
    s, b, r, h = res['sample'], res['brier'], res['rules'], res['holdout']
    sel_d, sel_h = r['selected_discovery'], h['selected']
    fc = res['summary']['forecast']
    lines = [
        '# Kalshi daily-high weather markets vs free forecasts',
        '',
        f"**Verdict: {res['verdict']}.** {res['summary']['verdict_reason']}",
        '',
        f"Sample: {s['markets']:,} settled markets / {s['events']:,} events over {s['series']} US city series, event dates "
        f"{s['window'][0]} to {s['window'][1]}; {s['observations']:,} market-decision quotes with a two-sided book. "
        f"Events on every {SAMPLE_EVERY_N_DAYS}rd date. Discovery = dates before {s['split']} "
        f"({s['events_by_half']['discovery']:,} events), holdout after ({s['events_by_half']['holdout']:,} events). Forecasts: Open-Meteo Previous Runs "
        f"(`previous_day2` for D-1 14:00 local, `previous_day1` for D 08:00 local; every run initialised ≥8h before the decision). "
        f"Chosen forecast (lowest discovery MAE vs NWS CLI highs): {fc['chosen']}; error sd ≈ {fc['median_sd']}. "
        f"Taker fees at {ORDER_SIZE}-contract orders.",
        '',
        '## Does the market already beat the model? (Brier, lower is better)',
        '',
        '| decision | half | markets | model | Kalshi mid | 50/50 blend | model − mid (t, event-clustered) |',
        '|---|---|---:|---:|---:|---:|---:|',
    ]
    for dec, halves in b['by_decision'].items():
        for half, x in halves.items():
            lines.append(f"| {dec} | {half} | {x['markets']:,} | {x['brier_model']:.4f} | {x['brier_market_mid']:.4f} | "
                         f"{x['brier_blend_50_50']:.4f} | {x['model_minus_market']:+.4f} ({x['t_event_model_minus_market']}) |")
    lines += [
        '',
        '## Trading rule',
        '',
        f"Grid: {r['configs_evaluated']} rules (2 decisions × {len(THETAS)} edge thresholds θ × {len(BANDS)} price bands × "
        f"{len(SIDE_FILTERS)} side filters) on discovery, plus {fc['configs_evaluated']} forecast/decision skill comparisons "
        f"(no prices). Selected by max event-clustered t with ≥{MIN_TRADES} trades: **{sel_d['decision']}, θ={sel_d['theta']}, "
        f"band={sel_d['band']}, sides={sel_d['sides']}**. {r['ranked_positive_note']}",
        '',
        '| half | trades | events | days | P&L/contract ¢ | t (event) | t (date) | hit % | worst day $ | max DD $ | median spread ¢ |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for half, x in (('discovery', sel_d), ('holdout', sel_h)):
        lines.append(f"| {half} | {x.get('trades', 0):,} | {x.get('events', 0):,} | {x.get('days', 0)} | {c(x.get('mean_pnl'), 2)} | "
                     f"{x.get('t_event')} | {x.get('t_date')} | {c(x.get('hit_rate'))} | {x.get('worst_day_pnl', '—')} | "
                     f"{x.get('max_drawdown', '—')} | {c(x.get('median_spread'))} |")
    liq = res['summary']['liquidity']
    lines += ['', 'Liquidity at the decision times: ' + '; '.join(
        f"{d}: median spread {c(x['median_spread'])}¢, median prior-24h volume {x['median_vol24_contracts']:,.0f} contracts "
        f"per bracket, {c(x['share_one_sided_skipped'], 0)}% of brackets one-sided (skipped)" for d, x in liq.items()) + '.']
    lines += ['', '## Caveats', ''] + [f'- {x}' for x in res['summary']['caveats']]
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--no-depth', action='store_true', help='skip the live order-book depth snapshot')
    ap.add_argument('--rps', type=float, default=3.3, help='Kalshi requests/second (historical candle endpoint sustains ~3)')
    ap.add_argument('--force', action='store_true', help='re-run after the holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    # #2184: every run reports the holdout half, so every run is a look: reviewed, once, a re-run only forced.
    registry.holdout_review('kalshi_weather')
    previous = json.loads((RESULTS / 'kalshi_weather.json').read_text()) if (RESULTS / 'kalshi_weather.json').exists() else {}
    if previous.get('holdout') and not args.force:
        raise SystemExit('kalshi_weather: the holdout was already evaluated; re-running needs --force and is recorded '
                         'as contaminated')
    t0 = time.time()
    kalshi.LIMITER = kalshi.RateLimiter(args.rps)
    RESULTS.mkdir(parents=True, exist_ok=True)

    print('listing settled markets ...', flush=True)
    markets = load_universe()
    fees = {x['ticker']: (x.get('fee_type'), x.get('fee_multiplier')) for x in kalshi.all_series()}
    odd_fees = {k: v for k, v in fees.items() if k in STATIONS and v != ('quadratic', 1)}
    ev_dates = sorted({m['date'] for m in markets})
    split = ev_dates[int(len(ev_dates) * DISCOVERY_FRAC)]
    print(f'  {len(markets)} markets, split {split}', flush=True)

    print('forecasts + NWS CLI highs ...', flush=True)
    lo, hi = date.fromisoformat(WINDOW_START), date.fromisoformat(WINDOW_END)
    all_dates = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
    ft = forecast_table(all_dates)
    chosen, params, skill = fit_error_model(ft, split)

    # agreement of the CLI archive with Kalshi's own settled value
    cli = ft.set_index(['series', 'date'])['cli_high']
    agree = defaultdict(lambda: [0, 0])
    for m in {m['event_ticker']: m for m in markets}.values():
        try:
            v = float(m['expiration_value'])
        except (TypeError, ValueError):
            continue
        x = cli.get((m['series'], m['date']))
        if x is not None and np.isfinite(x):
            agree[m['source']][0] += 1
            agree[m['source']][1] += int(round(v) == x)

    print('candles ...', flush=True)
    cndl = fetch_all_candles(markets, threads=4)
    t_dl = time.time() - t0
    df, skipped = observations(markets, cndl, ft, chosen, params, split)
    df.to_parquet(CACHE / 'observations.parquet', index=False)
    disc, hold = df[df['half'] == 'discovery'], df[df['half'] == 'holdout']

    grid = [rule_stats(disc, rl) for rl in rule_grid()]
    ranked = sorted((g for g in grid if g['trades'] >= MIN_TRADES and g.get('t_event') is not None),
                    key=lambda g: g['t_event'], reverse=True)
    key = ('decision', 'theta', 'band', 'sides')
    sel = {k: ranked[0][k] for k in key} if ranked else {'decision': 'd0_08', 'theta': 0.05, 'band': 'all', 'sides': 'both'}
    bonf_t = NormalDist().inv_cdf(1 - 0.05 / (2 * len(grid)))
    n_pos_sig = sum(1 for g in grid if (g.get('mean_pnl') or 0) > 0 and (g.get('t_event') or 0) >= 2)
    n_pos = sum(1 for g in grid if (g.get('mean_pnl') or 0) > 0)
    selected_disc = rule_stats(disc, sel, full=True)
    selected_hold = rule_stats(hold, sel, full=True)
    diag = [rule_stats(hold, {k: g[k] for k in key}) for g in grid]
    v, reason = verdict(selected_hold)
    brier_by = brier_table(df)
    cells = [x for halves in brier_by.values() for x in halves.values()]
    n_mkt_better = sum(1 for x in cells if x['brier_market_mid'] < x['brier_model'])
    reason += (f' The Kalshi mid has a lower Brier score than the forecast model in {n_mkt_better} of {len(cells)} '
               'decision × half cells, i.e. the market already prices more information than the free forecast.'
               if n_mkt_better == len(cells) else
               f' The Kalshi mid beats the model on Brier in {n_mkt_better} of {len(cells)} decision × half cells.')
    depth = {} if args.no_depth else depth_snapshot()

    sd_all = [p['sd'] for p in params.values()]
    stale = df['stale_h']
    caveats = [
        'Forecasts are deliberately stale: the D-1 14:00 decision uses runs initialised by D-1 00:00 local daylight time and the '
        'D 08:00 decision runs initialised by D 00:00 local daylight time (Open-Meteo `previous_dayN`, verified to be the latest run '
        'with init ≤ valid hour − 24N). A trader with the newest runs, HRRR updates and morning observations would do better; '
        'this tests only what free archived forecasts can do.',
        'Forecast high = max of hourly 2 m temperature over the NWS climate day (local standard time); hourly sampling '
        'under-reads the true max, which the per-city bias absorbs. Error model is Normal per city × decision, fitted on '
        'discovery-period NWS CLI highs from the IEM archive (also for cities listed on Kalshi only after the split).',
        f"Settlement source changed from the NWS Daily Climate Report to The Weather Company in Aug 2026 "
        f"({int((df['source'] == 'weather_company').sum()):,} of {len(df):,} quotes). CLI archive vs Kalshi settled value "
        f"agreement: " + ', '.join(f'{k} {v[1]}/{v[0]}' for k, v in sorted(agree.items())) + '.',
        f'Quotes are hourly candle closes (top of book, no size); median staleness {stale.median():.1f}h, 90th pct '
        f'{stale.quantile(0.9):.1f}h. Fills at the quoted ask/bid for 1 contract per market are assumed; no slippage, no queue.',
        f'Fees are Kalshi taker fees 0.07·C·P·(1−P) for one {ORDER_SIZE}-contract fill, rounded up as lab.kalshi.taker_fee '
        'does (to $0.0001 per fill at the time of this run); P&L is per contract with 1 contract per market assumed '
        'fillable at the quoted touch.',
        f"Kalshi's expiration_value is blank for {sum(1 for m in {m['event_ticker']: m for m in markets}.values() if not str(m['expiration_value']).replace('.', '').isdigit())} "
        'events; P&L uses the market result, which always exists.',
        f"Discovery ({WINDOW_START} to {split}) is dominated by the 7 original cities; the {len(STATIONS) - 7} newer "
        f"cities (listed Jan–Aug 2026) are mostly holdout, so the holdout also tests transfer to new stations and a "
        f"different season mix (late winter to September).",
        f'Events are sampled on every {SAMPLE_EVERY_N_DAYS}rd calendar date (all cities on that date, outcome-independent) '
        'because Kalshi serves pre-cutoff candles one ticker per request under tight throttling.',
        'During development the full-sample forecast error summary (forecast vs settled high, no prices) was inspected once '
        'to validate the climate-day construction.',
    ]
    if odd_fees:
        caveats.append(f'Non-standard fee settings: {odd_fees}.')
    if depth.get('books'):
        caveats.append(f"Present-day touch depth on open KXHIGH markets: median {depth.get('median_touch_contracts')} contracts "
                       f"(IQR {depth.get('p25_touch_contracts')}–{depth.get('p75_touch_contracts')}) over {depth['books']} books.")

    series_counts = defaultdict(lambda: {'events': 0, 'markets': 0})
    ev_seen = set()
    for m in markets:
        series_counts[m['series']]['markets'] += 1
        if m['event_ticker'] not in ev_seen:
            ev_seen.add(m['event_ticker'])
            series_counts[m['series']]['events'] += 1
    for s_ in series_counts:
        ds = sorted({m['date'] for m in markets if m['series'] == s_})
        series_counts[s_] |= {'first': ds[0], 'last': ds[-1], 'station': STATIONS[s_][0],
                              'lat_lon': STATIONS[s_][1:3]}
    ev_half = {'discovery': len({m['event_ticker'] for m in markets if m['date'] < split}),
               'holdout': len({m['event_ticker'] for m in markets if m['date'] >= split})}

    res = {
        'contaminated': bool(previous.get('holdout')),
        'verdict': v,
        'summary': {
            'verdict_reason': reason,
            'forecast': {'chosen': chosen, 'skill_discovery': skill, 'configs_evaluated': len(skill),
                         'median_sd': round(float(np.median(sd_all)), 2),
                         'params': {f'{k[0]}|{k[1]}': {kk: round(vv, 3) for kk, vv in p.items()} for k, p in params.items()},
                         'vintage': {d: f'previous_day{lead}, decision D{off:+d} {hr:02d}:00 local'
                                     for d, (off, hr, lead) in DECISIONS.items()}},
            'runtime_seconds': round(time.time() - t0), 'download_seconds': round(t_dl),
            'kalshi_requests': kalshi.STATS['requests'], 'kalshi_throttled': kalshi.STATS['throttled'],
            'openmeteo_requests': OM_STATS['requests'], 'order_size_for_fees': ORDER_SIZE,
            'caveats': caveats, 'depth_snapshot': depth,
            'liquidity': {dec: {'median_spread': _r(g['spread'].median(), 4), 'mean_spread': _r(g['spread'].mean(), 4),
                                'median_vol24_contracts': _r(g['vol24'].median(), 1),
                                'share_one_sided_skipped': _r(skipped.get(f'{dec}_one_sided', 0)
                                                              / max(1, skipped.get(f'{dec}_one_sided', 0) + len(g)), 3)}
                          for dec, g in df.groupby('decision')},
        },
        'sample': {
            'window': [WINDOW_START, WINDOW_END], 'split': split, 'discovery_frac': DISCOVERY_FRAC,
            'series': len(series_counts), 'markets': len(markets), 'events': len(ev_seen), 'events_by_half': ev_half,
            'observations': len(df),
            'observations_by': {f'{d}|{h}': int(n) for (d, h), n in df.groupby(['decision', 'half']).size().items()},
            'by_series': dict(sorted(series_counts.items())), 'skipped': skipped,
            'cli_vs_kalshi_agreement': {k: {'events': v[0], 'agree': v[1]} for k, v in agree.items()},
        },
        'brier': {
            'by_decision': brier_by,
            'calibration_model': {f'{d}|{h}': calibration_table(g, 'p') for (d, h), g in df.groupby(['decision', 'half'])},
            'calibration_mid': {f'{d}|{h}': calibration_table(g, 'mid') for (d, h), g in df.groupby(['decision', 'half'])},
            'note': 'Brier over every market-decision with a two-sided quote; model = forecast-implied probability, '
                    'mid = (yes_bid + yes_ask)/2 at the latest candle before the decision.',
        },
        'rules': {
            'configs_evaluated': len(grid), 'bonferroni_t': round(bonf_t, 2), 'min_trades': MIN_TRADES,
            'selection': 'max event-clustered t on discovery among rules with >= MIN_TRADES trades',
            'selected': sel, 'selected_discovery': selected_disc, 'top10_discovery': ranked[:10],
            'discovery_positive_t2': n_pos_sig,
            'discovery_positive': n_pos,
            'ranked_positive_note': f'{n_pos} of {len(grid)} discovery rules had positive P&L net of fees, {n_pos_sig} with '
                                    f'event t ≥ 2 (Bonferroni bar ≈ {bonf_t:.2f}); the selected rule is the least-bad by t.'
                                    if n_pos_sig == 0 else
                                    f'{n_pos} of {len(grid)} discovery rules had positive P&L net of fees, {n_pos_sig} with '
                                    f'event t ≥ 2 (Bonferroni bar ≈ {bonf_t:.2f}).',
            'grid_discovery': grid,
        },
        'holdout': {
            'selected': selected_hold,
            'grid_diagnostic': {
                'note': 'every grid rule on the holdout, NOT used for selection',
                'rules_positive': sum(1 for g in diag if (g.get('mean_pnl') or 0) > 0),
                'rules_positive_t2': sum(1 for g in diag if (g.get('mean_pnl') or 0) > 0 and (g.get('t_event') or 0) >= 2),
                'rules_with_trades': sum(1 for g in diag if g['trades'] >= 2),
                'median_mean_pnl': _r(float(np.median([g['mean_pnl'] for g in diag if g.get('mean_pnl') is not None])), 5),
            },
        },
    }
    (RESULTS / 'kalshi_weather.json').write_text(json.dumps(res, indent=1, default=str))
    write_markdown(res, RESULTS / 'kalshi_weather.md')
    print(f'verdict: {v} — {reason}')
    print(f'wrote {RESULTS / "kalshi_weather.json"} and .md in {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()
