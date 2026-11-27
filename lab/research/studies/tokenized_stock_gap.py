"""A tokenized stock against its share in US hours, traded beyond a stressed hedged round trip (QUEUE row 89, #3518).

    python -m lab.research.studies.tokenized_stock_gap --fetch-only  # download and cache the development data only
    python -m lab.research.studies.tokenized_stock_gap               # development window (appends the trials)
    python -m lab.research.studies.tokenized_stock_gap --holdout     # the one forward look, on or after 2027-03-01

Experiment ``lab/experiments/tokenized-stock-gap-scorecard.toml``: its notes fix the rule, costs, windows and bars, its
amendment of 2026-11-24 the readings followed here. Data: Bybit v5 public spot klines and OKX demo history-candles
(the toml's OKX instruments exist only there), 1 minute, token vs USDT taken as $1, with the Coinbase USDT-USD close
reported beside them; Alpaca SIP 1-minute stock bars (adjustment raw) and daily raw and split-adjusted closes (split
days).

Clock: a bar is labelled by its start, so every frame here is indexed by minute ends (UTC): the bar starting 14:30 is
the close at 14:31. At minute end t (open + 5 .. close - 7 ET) where both legs traded, g = token / stock - 1; an event
is |g| >= threshold x C, one per token per 30 minutes. Entry at the closes ending t + 1; the exit signal is the first
e >= t + 2 with |g_e| <= |g_t| / 2 (both traded at e), or t + 1 + H, or close - 5; the fill is at the first minute end
from e + 1 where both legs traded. A decision at t reads nothing later than t; nothing requested is later than the
window's last day.
"""
from __future__ import annotations

import argparse
import json
import math
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from lab.calendars import nyse
from lab.research import metrics, registry
from lab.research.studies import okx_basis_carry as bc
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd
from lab.research.studies.kalshi_weather import cluster_t

EXPERIMENT = 'tokenized-stock-gap-scorecard'
STUDY = 'tokenized_stock_gap'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
LOOK_FROM = date.fromisoformat(FIX['look_after'])
NY = 'America/New_York'
MINUTE = pd.Timedelta(minutes=1)
VENUES = tuple(EXP.grid['venue'])
UNIVERSE = {'bybit': tuple(EXP.universe), 'okx': ('AAPL', 'AMZN', 'TSLA')}  # the toml's notes: "the three OKX lists"
STOCK_SIDE = FIX['stock_cost_bps'] * FIX['cost_stress'] / 1e4               # 10 bp a side
TOKEN_SIDE = {'bybit': FIX['bybit_token_cost_bps'] * FIX['cost_stress'] / 1e4,  # 40 bp a side
              'okx': FIX['okx_token_cost_bps'] * FIX['cost_stress'] / 1e4}      # 20 bp a side
ROUND_TRIP = {v: 2 * (TOKEN_SIDE[v] + STOCK_SIDE) for v in VENUES}           # C: Bybit 100 bp, OKX 60 bp
LATENCY = FIX['entry_latency_minutes']
SPACING = FIX['event_spacing_minutes'] * MINUTE
OPEN_OFFSET = int(FIX['hours_et'][0].split(':')[1]) - 30                     # 09:35 = open + 5
CLOSE_OFFSET = 60 - int(FIX['hours_et'][1].split(':')[1])                    # 15:55 = close - 5
HALF_WAY = 0.5
OKX_DEMO = {'x-simulated-trading': '1'}
EXTENDED = pd.Timedelta(hours=4)                    # pre-open 04:00-09:30, after hours close to close + 4 h
ALPACA_BARS = 'https://data.alpaca.markets/v2/stocks/bars'
SPLIT_LEAD = timedelta(days=10)                     # daily bars before a window, to see a split on its first day
CACHE = xd.CACHE.parent / STUDY
OUT = xc.RESULTS / f'{STUDY}.json'
MD = xc.RESULTS / f'{STUDY}.md'


def configs(venue: str) -> list[dict]:
    return [{'venue': venue, 'threshold': k, 'hold_minutes': h}
            for k in EXP.grid['threshold'] for h in EXP.grid['hold_minutes']]


def label(c: dict) -> str:
    return f"{c['venue']}/k{c['threshold']}/h{c['hold_minutes']}"


# ---------------------------------------------------------------- clock

def minute_ends(bars: pd.DataFrame) -> pd.DataFrame:
    """Bars indexed by their start (naive UTC; columns close, volume) to the traded bars indexed by their end (UTC):
    close, dv (dollar volume, close x volume). A zero-volume bar is no bar."""
    b = bars[bars['volume'] > 0]
    idx = (pd.DatetimeIndex(b.index) + MINUTE).tz_localize('UTC')
    out = pd.DataFrame({'close': b['close'].to_numpy(float), 'dv': (b['close'] * b['volume']).to_numpy(float)},
                       index=idx)
    return out[~out.index.duplicated(keep='last')].sort_index()


def sessions(start: str, end: str) -> list[date]:
    """NYSE sessions from ``start`` to ``end`` (lab/calendars/nyse.py; every year of a window must be covered)."""
    days = [d.date() for d in pd.date_range(start, end, freq='B')]
    if not all(nyse.covers(d) for d in days):
        raise SystemExit(f'{EXPERIMENT}: lab/calendars/nyse.py does not cover {start}..{end}')
    return [d for d in days if d.isoformat() not in nyse.HOLIDAYS]


def session_bounds(d: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    """(09:30 open, regular close) of a session as UTC instants: 16:00, or 13:00 on an early close."""
    h, m = nyse.close_time(d)
    return (pd.Timestamp(datetime(d.year, d.month, d.day, 9, 30), tz=NY).tz_convert('UTC'),
            pd.Timestamp(datetime(d.year, d.month, d.day, h, m), tz=NY).tz_convert('UTC'))


def et_date(t: pd.Timestamp) -> date:
    return t.tz_convert(NY).date()


def entry_session(first_bar: pd.Timestamp | None, days: list[date]) -> date | None:
    """The first session whose 09:30 open is after the token's first bar (any volume), or None."""
    if first_bar is None:
        return None
    return next((d for d in days if session_bounds(d)[0] > first_bar), None)


# ---------------------------------------------------------------- the pair and the rule

def pair(tok: pd.DataFrame, stk: pd.DataFrame) -> pd.DataFrame:
    """The union of both legs' traded minute ends: tok, stk (NaN where that leg did not trade), dv30 (the token's
    dollar volume over the bars ending t - 29 .. t)."""
    f = pd.concat({'tok': tok['close'], 'stk': stk['close'], 'dv': tok['dv']}, axis=1, sort=True)
    f['dv30'] = f['dv'].fillna(0.0).rolling('30min').sum()
    return f.drop(columns='dv')


def _both(f: pd.DataFrame) -> pd.DatetimeIndex:
    return f.index[f['tok'].notna().to_numpy() & f['stk'].notna().to_numpy()]


def day_grid(f: pd.DataFrame, d: date) -> tuple[pd.DatetimeIndex, np.ndarray, np.ndarray]:
    """The session's minute ends from open + 1 to the close, with the token and stock closes (NaN: no trade)."""
    o, c = session_bounds(d)
    grid = pd.date_range(o + MINUTE, c, freq='min')
    sub = f.reindex(grid)
    return grid, sub['tok'].to_numpy(float), sub['stk'].to_numpy(float)


def session_events(grid: pd.DatetimeIndex, gap: np.ndarray, rt: float, threshold: float,
                   latency: int = LATENCY) -> list[int]:
    """Row positions of a session's events: |g| >= threshold x C at the minute ends open + 5 .. close - 6 - latency
    (the entry comes before the last exit-signal minute, close - 5), none within 30 minutes of the one before."""
    first, last_event = OPEN_OFFSET - 1, len(grid) - 2 - CLOSE_OFFSET - latency   # grid[0] is open + 1
    hits = np.flatnonzero(np.nan_to_num(np.abs(gap), nan=0.0) >= threshold * rt)
    out, prev = [], None
    for i in hits[(hits >= first) & (hits <= last_event)]:
        if prev is None or grid[i] >= prev + SPACING:
            out.append(int(i))
            prev = grid[i]
    return out


def count_events(f: pd.DataFrame, days: list[date], rt: float, threshold: float) -> int:
    """The feasibility count: events only, no entry, exit or P&L read."""
    n = 0
    for d in days:
        grid, tok, stk = day_grid(f, d)
        n += len(session_events(grid, tok / stk - 1, rt, threshold))
    return n


def session_trades(f: pd.DataFrame, both: pd.DatetimeIndex, d: date, rt: float, threshold: float, hold: int,
                   latency: int = LATENCY, blocked_after: list[date] = ()) -> tuple[list[dict], dict]:
    """One session's trades on one pair, and its counts (events, skipped, unfilled). ``both`` is every minute end where
    both legs traded (the fill search); a fill after a date in ``blocked_after`` (a dropped split day) is unfilled."""
    grid, tok, stk = day_grid(f, d)
    gap = tok / stk - 1
    last_signal = len(grid) - 1 - CLOSE_OFFSET               # close - 5
    events = session_events(grid, gap, rt, threshold, latency)
    rows, counts = [], {'events': len(events), 'skipped': 0, 'unfilled': 0}
    for i in events:
        g = gap[i]
        j = i + latency
        if not (math.isfinite(tok[j]) and math.isfinite(stk[j])):
            counts['skipped'] += 1
            continue
        cap = min(i + 1 + hold, last_signal)
        e, kind = cap, 'close' if cap == last_signal and i + 1 + hold > last_signal else 'hold'
        for k in range(j + 1, cap + 1):
            if math.isfinite(gap[k]) and abs(gap[k]) <= HALF_WAY * abs(g):
                e, kind = k, 'half_way'
                break
        p = both.searchsorted(grid[e] + MINUTE)
        fill = both[p] if p < len(both) else None
        if fill is None or any(d < s <= et_date(fill) for s in blocked_after):
            counts['unfilled'] += 1
            continue
        tf, sf = float(f.at[fill, 'tok']), float(f.at[fill, 'stk'])
        side = 1.0 if g > 0 else -1.0                        # +1: the token is rich (sold), the stock bought
        gross = -side * (tf / tok[j] - 1) + side * (sf / stk[j] - 1)
        rows.append({'t': grid[i], 'gap': g, 'side': int(side), 'entry': grid[j], 'exit_signal': grid[e],
                     'kind': kind, 'fill': fill, 'late_minutes': int((fill - grid[e] - MINUTE) // MINUTE),
                     'gross': gross, 'net': gross - rt, 'dv30': float(f.at[grid[i], 'dv30'])})
    return rows, counts


def pair_trades(f: pd.DataFrame, days: list[date], rt: float, threshold: float, hold: int, latency: int = LATENCY,
                splits: list[date] = ()) -> tuple[list[dict], dict]:
    both = _both(f)
    rows, counts = [], {'events': 0, 'skipped': 0, 'unfilled': 0}
    for d in days:
        r, c = session_trades(f, both, d, rt, threshold, hold, latency, splits)
        rows += r
        for k in counts:
            counts[k] += c[k]
    return rows, counts


def census(f: pd.DataFrame, days: list[date], rt: float) -> dict:
    """Counts only, no convergence P&L: US-hours minutes (open + 5 .. close - 5), those with a token trade, a stock
    trade, both, and |g| >= C; the same for the pre-open (04:00-09:30) and the after hours (close to close + 4 h)."""
    out = {'minutes': 0, 'token_traded': 0, 'stock_traded': 0, 'both_traded': 0, 'gap_ge_C': 0,
           'pre_open_both': 0, 'pre_open_gap_ge_C': 0, 'after_hours_both': 0, 'after_hours_gap_ge_C': 0}
    both = f[f['tok'].notna() & f['stk'].notna()]
    big = (both['tok'] / both['stk'] - 1).abs() >= rt
    for d in days:
        grid, tok, stk = day_grid(f, d)
        w = slice(OPEN_OFFSET - 1, len(grid) - CLOSE_OFFSET)
        t, s = np.isfinite(tok[w]), np.isfinite(stk[w])
        g = np.abs(tok[w] / stk[w] - 1)
        out['minutes'] += len(grid[w])
        out['token_traded'] += int(t.sum())
        out['stock_traded'] += int(s.sum())
        out['both_traded'] += int((t & s).sum())
        out['gap_ge_C'] += int(((t & s) & (np.nan_to_num(g) >= rt)).sum())
        o, c = session_bounds(d)
        for name, lo, hi in (('pre_open', o - pd.Timedelta(hours=5, minutes=30), o), ('after_hours', c, c + EXTENDED)):
            sel = big[(big.index > lo) & (big.index <= hi)]
            out[f'{name}_both'] += int(len(sel))
            out[f'{name}_gap_ge_C'] += int(sel.sum())
    m = out['minutes'] or 1
    out.update({'token_traded_share': xc.r(out['token_traded'] / m), 'both_traded_share': xc.r(out['both_traded'] / m),
                'gap_ge_C_share': xc.r(out['gap_ge_C'] / m)})
    return out


# ---------------------------------------------------------------- statistics and the bars

def score(rows: list[dict], span: list[date], cash: float | None) -> tuple[pd.Series, dict]:
    """Per-event and daily statistics of a venue's pooled trades over its sessions ``span``."""
    daily = pd.Series(0.0, index=pd.DatetimeIndex([pd.Timestamp(d) for d in span]))
    if not rows:
        return daily, {'events': 0, 'mean_net_bp': None, 'mean_gross_bp': None, 't_date': None, 'hit_rate': None,
                       'sharpe': None, 'sr_per_period': None, 'capacity_return_ann': None}
    b = pd.DataFrame(rows)
    dates = [et_date(t) for t in b['t']]
    net = b['net'].to_numpy(float)
    by_day = pd.Series(net, index=pd.DatetimeIndex([pd.Timestamp(d) for d in dates])).groupby(level=0).sum()
    daily = daily.add(by_day, fill_value=0.0).reindex(daily.index, fill_value=0.0)
    sd = float(daily.std())
    sr = float(daily.mean()) / sd if len(daily) > 1 and sd > 0 else None
    size = np.minimum(FIX['max_event_usd'], FIX['max_volume_share'] * b['dv30'].to_numpy(float))
    years = max((span[-1] - span[0]).days + 1, 1) / 365.25 if span else 1.0
    cap = float((net * size).sum()) / FIX['sleeve_usd'] / years
    s = {'events': int(len(b)), 'mean_net_bp': xc.r(net.mean() * 1e4, 2),
         'mean_gross_bp': xc.r(b['gross'].mean() * 1e4, 2), 't_date': xc.r(cluster_t(net, dates), 3),
         'trade_days': int(len(set(dates))), 'hit_rate': xc.r(float((net > 0).mean()), 3),
         'sharpe': xc.r(sr * math.sqrt(252), 3) if sr is not None else None, 'sr_per_period': xc.r(sr, 6),
         'capacity_return_ann': xc.r(cap, 5), 'mean_event_usd': xc.r(float(size.mean()), 0),
         'half_way_exits': int((b['kind'] == 'half_way').sum()), 'close_exits': int((b['kind'] == 'close').sum()),
         'late_fills': int((b['late_minutes'] > 0).sum()),
         'fills_after_close': int(sum(et_date(x) != d or x > session_bounds(d)[1]
                                      for x, d in zip(b['fill'], dates)))}
    if cash is not None:
        s['capacity_excess_over_cash'] = xc.r(cap - cash, 5)
    return daily, s


def dev_bar(s: dict) -> tuple[bool, list[str]]:
    checks = [((s.get('mean_net_bp') or -1) > 0, f"net per event {s.get('mean_net_bp')} bp vs > 0"),
              ((s.get('t_date') or 0) >= FIX['develop_t'], f"date-clustered t {s.get('t_date')} vs >= {FIX['develop_t']}"),
              (s.get('events', 0) >= FIX['min_dev_events'], f"events {s.get('events', 0)} vs >= {FIX['min_dev_events']}")]
    return all(ok for ok, _ in checks), [m for _, m in checks]


def forward_bar(s: dict, cash: float | None) -> tuple[bool, list[str]]:
    exc = s.get('capacity_excess_over_cash')
    checks = [((s.get('mean_net_bp') or -1) > 0, f"net per event {s.get('mean_net_bp')} bp vs > 0"),
              ((s.get('t_date') or 0) >= FIX['forward_t'], f"date-clustered t {s.get('t_date')} vs >= {FIX['forward_t']}"),
              (s.get('events', 0) >= FIX['min_forward_events'],
               f"events {s.get('events', 0)} vs >= {FIX['min_forward_events']}"),
              (cash is not None and exc is not None and exc >= FIX['min_excess_over_cash'],
               f"capacity-limited return over the T-bill {bc.pct(exc)} vs >= {FIX['min_excess_over_cash']:.0%}")]
    return all(ok for ok, _ in checks), [m for _, m in checks]


def select(stats: dict[str, dict]) -> str:
    """The configuration with the highest dev date-clustered t; ties (and no t) to the first in grid order."""
    keys = list(stats)
    return max(keys, key=lambda k: (stats[k]['t_date'] if stats[k].get('t_date') is not None else -math.inf,
                                    -keys.index(k)))


def family_srs() -> list[float | None]:
    """Per-period Sharpes of this experiment's and its deflation family's trials (None still counts in N)."""
    return [row.get('sr_per_period') for row in registry.family_rows(EXPERIMENT, FIX['deflation_family'])]


# ---------------------------------------------------------------- data

def _alpaca(symbol: str, timeframe: str, start: str, end: str, adjustment: str) -> list[dict]:
    from lab.trading import safety
    keys = safety.market_data_keys()
    if keys is None:
        raise SystemExit(f'{EXPERIMENT}: no Alpaca market-data keys in the environment')
    rows, token = [], None
    while True:
        q = {'symbols': symbol, 'timeframe': timeframe, 'start': start, 'end': end, 'feed': 'sip',
             'adjustment': adjustment, 'limit': 10000, **({'page_token': token} if token else {})}
        req = urllib.request.Request(f'{ALPACA_BARS}?{urllib.parse.urlencode(q)}',
                                     headers={'APCA-API-KEY-ID': keys[0], 'APCA-API-SECRET-KEY': keys[1]})
        for attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    body = json.load(resp)
                break
            except Exception:  # noqa: BLE001 - retried, then raised
                if attempt == 4:
                    raise
                time.sleep(2 ** attempt)
        rows += (body.get('bars') or {}).get(symbol, [])
        token = body.get('next_page_token')
        time.sleep(0.35)                                     # 200 requests a minute
        if not token:
            return rows


def alpaca_frame(rows: list[dict]) -> pd.DataFrame:
    """Alpaca bars to the shape of ``xvenue_data`` minute bars: index the bar's start (naive UTC), close, volume."""
    if not rows:
        return pd.DataFrame({'close': [], 'volume': []}, index=pd.DatetimeIndex([], name='time'))
    idx = pd.to_datetime([r['t'] for r in rows], utc=True).tz_localize(None)
    return pd.DataFrame({'close': [float(r['c']) for r in rows], 'volume': [float(r['v']) for r in rows]},
                        index=pd.DatetimeIndex(idx, name='time')).sort_index()


def _bounds(start: str, end: str) -> tuple[str, str]:
    """A window's UTC request bounds: its first day 00:00 to the day after its last, 00:00 (exclusive)."""
    return f'{start}T00:00:00Z', f'{(date.fromisoformat(end) + timedelta(days=1)).isoformat()}T00:00:00Z'


def _cached(name: str, build) -> pd.DataFrame:
    path = CACHE / f'{name}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    df = build()
    xd._save(path, df)
    return df


def stock_minutes(symbol: str, start: str, end: str) -> pd.DataFrame:
    lo, hi = _bounds(start, end)
    return _cached(f'sip-raw-1Min-{symbol}-{start}-{end}', lambda: alpaca_frame(_alpaca(symbol, '1Min', lo, hi, 'raw')))


def split_days(symbol: str, start: str, end: str) -> list[date]:
    """Sessions on which the ratio of raw to split-adjusted daily closes changes (a split's ex-date)."""
    lo = (date.fromisoformat(start) - SPLIT_LEAD).isoformat()
    a, b = (_cached(f'sip-{adj}-1Day-{symbol}-{lo}-{end}',
                    lambda adj=adj: alpaca_frame(_alpaca(symbol, '1Day', *_bounds(lo, end), adj)))['close']
            for adj in ('raw', 'split'))
    ratio = (a / b).dropna()
    step = (ratio / ratio.shift(1) - 1).abs() > 1e-6
    return [t.date() for t in ratio.index[step.to_numpy()] if t.date() >= date.fromisoformat(start)]


def _okx_demo_day(coin: str, day: str) -> pd.DataFrame:
    path = xd.CACHE / 'minute' / f'okxdemo-{coin}-spot' / f'{day}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    s = xd._ms(day)
    rows = xd._klines_okx(xd.symbol('okx', coin, 'spot'), '1m', s, s + 86400000, headers=OKX_DEMO)
    df = pd.DataFrame(rows, columns=['t', 'close', 'volume']).drop_duplicates('t').sort_values('t')
    df.index = pd.to_datetime(df.pop('t'), unit='ms')
    df.index.name = 'time'
    if day < datetime.now(timezone.utc).date().isoformat():
        xd._save(path, df)
    return df


def token_bars(venue: str, stock: str, start: str, end: str) -> pd.DataFrame:
    """Every 1-minute bar (zero volume too) of the token, indexed by its start (naive UTC), for UTC days start..end."""
    coin = f'{stock}X'
    days = [d.date().isoformat() for d in pd.date_range(start, end, freq='D')]
    frames = [(_okx_demo_day(coin, d) if venue == 'okx' else xd.minute_bars('bybit', coin, 'spot', d)) for d in days]
    frames = [f for f in frames if len(f)]
    return pd.concat(frames).sort_index() if frames else pd.DataFrame({'close': [], 'volume': []},
                                                                       index=pd.DatetimeIndex([], name='time'))


def usdt_minutes(start: str, end: str) -> pd.Series:
    """Coinbase USDT-USD closes by minute end (UTC), reported beside the USDT = $1 reading."""
    days = [d.date().isoformat() for d in pd.date_range(start, end, freq='D')]
    frames = [f for f in (xd.minute_bars('coinbase', 'USDT', 'spot', d) for d in days) if len(f)]
    if not frames:
        return pd.Series(dtype=float)
    return minute_ends(pd.concat(frames).sort_index())['close']


def load(start: str, end: str) -> dict:
    """Both venues' pairs, entry sessions, split days and coverage for the UTC days ``start`` .. ``end``."""
    days = sessions(start, end)
    stocks = sorted({s for v in VENUES for s in UNIVERSE[v]})
    stk = {s: minute_ends(stock_minutes(s, start, end)) for s in stocks}
    splits = {s: split_days(s, start, end) for s in stocks}
    out = {'days': days, 'pairs': {}, 'entry': {}, 'coverage': {}, 'splits': {s: [str(d) for d in v] for s, v in
                                                                              splits.items()}}
    for v in VENUES:
        for s in UNIVERSE[v]:
            bars = token_bars(v, s, start, end)
            tok = minute_ends(bars)
            first = pd.Timestamp(bars.index.min()).tz_localize('UTC') if len(bars) else None
            key = f'{v}:{s}'
            out['pairs'][key] = pair(tok, stk[s])
            out['entry'][key] = entry_session(first, days)
            out['coverage'][key] = {'token': f'{s}X', 'bars': int(len(bars)), 'traded_bars': int(len(tok)),
                                    'first_bar': str(first) if first is not None else None,
                                    'last_bar': str(bars.index.max()) if len(bars) else None,
                                    'entry_session': str(out['entry'][key]) if out['entry'][key] else None,
                                    'stock_traded_bars': int(len(stk[s])), 'split_days': out['splits'][s]}
            print(f"  {key}: {len(bars)} bars, {len(tok)} traded, first {first}, enters "
                  f"{out['entry'][key]}", flush=True)
    out['splits_d'] = splits
    out['usdt'] = usdt_minutes(start, end)
    return out


def _pair_days(ds: dict, key: str) -> list[date]:
    e, stock = ds['entry'][key], key.split(':')[1]
    drop = set(ds['splits_d'][stock])
    return [d for d in ds['days'] if e is not None and d >= e and d not in drop]


def venue_run(ds: dict, venue: str, cfg: dict, latency: int = LATENCY) -> tuple[list[dict], dict]:
    rows, counts = [], {'events': 0, 'skipped': 0, 'unfilled': 0}
    for s in UNIVERSE[venue]:
        key = f'{venue}:{s}'
        r, c = pair_trades(ds['pairs'][key], _pair_days(ds, key), ROUND_TRIP[venue], cfg['threshold'],
                           cfg['hold_minutes'], latency, ds['splits_d'][s])
        rows += [{**x, 'stock': s} for x in r]
        for k in counts:
            counts[k] += c[k]
    return rows, counts


def venue_span(ds: dict, venue: str) -> list[date]:
    entries = [e for s in UNIVERSE[venue] if (e := ds['entry'][f'{venue}:{s}']) is not None]
    return [d for d in ds['days'] if entries and d >= min(entries)]


# ---------------------------------------------------------------- reports

def usdt_report(rows: list[dict], usdt: pd.Series) -> dict:
    if not rows or usdt.empty:
        return {'events_with_usdt_close': 0}
    u = usdt.reindex(pd.DatetimeIndex([r['t'] for r in rows])).to_numpy(float)
    dev = np.abs(u[np.isfinite(u)] - 1) * 1e4
    return {'events_with_usdt_close': int(len(dev)), 'median_abs_dev_bp': xc.r(np.median(dev), 2) if len(dev) else None,
            'max_abs_dev_bp': xc.r(dev.max(), 2) if len(dev) else None}


def tables(rows: list[dict]) -> dict:
    if not rows:
        return {'by_token': {}, 'by_month': {}}
    b = pd.DataFrame(rows)
    b['month'] = [t.tz_convert(NY).strftime('%Y-%m') for t in b['t']]

    def agg(g):
        return {'events': int(len(g)), 'mean_net_bp': xc.r(g['net'].mean() * 1e4, 2),
                'mean_gross_bp': xc.r(g['gross'].mean() * 1e4, 2)}
    return {'by_token': {k: agg(g) for k, g in b.groupby('stock')}, 'by_month': {k: agg(g) for k, g in b.groupby('month')}}


def _write(res: dict) -> None:
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    lines = [f'# {EXPERIMENT}', '', res['summary']['verdict_reason'], '']
    for v, r in res['venues'].items():
        lines += [f'## {v} (C = {r["round_trip_bp"]} bp)', '', f"Feasibility: {r['feasibility']['line']}", '']
        if r.get('all'):
            lines += ['| rule | events | gross/event bp | net/event bp | date t | hit | capacity return/yr |',
                      '|---|---|---|---|---|---|---|']
            for k, s in r['all'].items():
                lines.append(f"| {k} | {s['events']} | {s['mean_gross_bp']} | {s['mean_net_bp']} | {s['t_date']} | "
                             f"{s['hit_rate']} | {bc.pct(s['capacity_return_ann'])} |")
            lines.append('')
    MD.write_text('\n'.join(lines) + '\n')


# ---------------------------------------------------------------- run

def feasibility(ds: dict, venue: str) -> dict:
    per = {s: census(ds['pairs'][f'{venue}:{s}'], _pair_days(ds, f'{venue}:{s}'), ROUND_TRIP[venue])
           for s in UNIVERSE[venue]}
    n = sum(count_events(ds['pairs'][f'{venue}:{s}'], _pair_days(ds, f'{venue}:{s}'), ROUND_TRIP[venue], 1.0)
            for s in UNIVERSE[venue])
    stop = n < FIX['min_feasibility_events']
    line = (f"{n} dev events at threshold 1.0 (C {ROUND_TRIP[venue] * 1e4:.0f} bp) over {len(UNIVERSE[venue])} tokens "
            f"vs >= {FIX['min_feasibility_events']}" + ('; stop: no gaps, its trials are not appended' if stop else ''))
    return {'events_at_1': n, 'stop': stop, 'line': line, 'census': per}


def develop() -> dict:
    t0 = time.time()
    provenance = registry.provenance_start()
    start, end = DEV
    ds = load(start, end)
    cash = xc.cash_rate(start, end)
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'run_at': xc.now(), 'window': [start, end], 'venues': {},
           'coverage': ds['coverage'], 'splits': ds['splits'], 'cash_rate_dev': cash, 'holdout': None,
           'holdout_look_from': str(LOOK_FROM), 'contaminated': False}
    trial_rows, sims = [], {}
    for v in VENUES:
        feas = feasibility(ds, v)
        res['venues'][v] = {'round_trip_bp': xc.r(ROUND_TRIP[v] * 1e4, 1), 'feasibility': feas}
        if feas['stop']:
            continue
        span = venue_span(ds, v)
        allstats, books = {}, {}
        for c in configs(v):
            rows, counts = venue_run(ds, v, c)
            daily, s = score(rows, span, cash)
            s.update({'signals': counts['events'], 'skipped_no_bar': counts['skipped'], 'unfilled': counts['unfilled']})
            allstats[label(c)], books[label(c)], sims[label(c)] = s, rows, daily
            trial_rows.append({'config': c, **{k: s.get(k) for k in (
                'events', 'mean_net_bp', 'mean_gross_bp', 't_date', 'hit_rate', 'sharpe', 'sr_per_period',
                'capacity_return_ann', 'signals')}})
        res['venues'][v].update({'all': allstats, 'span': [str(span[0]), str(span[-1])], '_books': books})
    if trial_rows:
        inputs = {'pairs': ds['pairs'], 'usdt': ds['usdt'], 'splits': ds['splits'], 'cash': cash}
        xc.append_trials(EXPERIMENT, trial_rows, start, end, kind='alpha_study', inputs=inputs, provenance=provenance)
    srs = family_srs()
    lines, cleared_any = [], False
    for v, r in res['venues'].items():
        if r['feasibility']['stop']:
            lines.append(f"{v}: stop: no gaps ({r['feasibility']['line']})")
            r.update({'scorecard': 'stop', 'cleared_develop_bar': False})
            continue
        books = r.pop('_books')
        best = select(r['all'])
        ok, reasons = dev_bar(r['all'][best])
        cfg = next(c for c in configs(v) if label(c) == best)
        zero, _ = venue_run(ds, v, cfg, latency=0)
        r.update({'selected': cfg, 'selected_label': best, 'cleared_develop_bar': ok, 'reasons': reasons,
                  'scorecard': None if ok else 'stop',
                  'dev_dsr_reported': xc.r(metrics.dsr(sims[best], srs)), 'deflation_trials': len(srs),
                  'secondary': {'zero_latency_entry': score(zero, venue_span(ds, v), cash)[1],
                                'usdt_usd_at_events': usdt_report(books[best], ds['usdt']), **tables(books[best])}})
        cleared_any |= ok
        lines.append(f"{v}: {best} {'clears' if ok else 'fails'} the dev bar ({'; '.join(reasons)})")
    verdict = 'in-progress' if cleared_any else 'no edge'
    tail = (f'the forward window is looked at once on or after {LOOK_FROM}, after its research-review' if cleared_any
            else 'scorecard stop: no venue clears the dev bar, the forward look is cancelled')
    res.update({'verdict': verdict, 'scorecard': None if cleared_any else 'stop',
                'summary': {'verdict_reason': f"Dev {start}..{end}: " + '; '.join(lines) + f'; {tail}.'},
                'rules': {'selected': {v: r.get('selected') for v, r in res['venues'].items()}},
                'trials': {'this_run': len(trial_rows), 'deflation': len(srs)},
                'dev_lookahead': {'status': 'unchecked', 'reason': 'event study on minute bars, no registry Signal: '
                                  'the gap at t reads the closes ending t, the entry t + 1, the exit signal e >= t + 2 '
                                  'and the fill e + 1 or later; truncation and mutation tests in '
                                  'tests/research/studies/test_tokenized_stock_gap.py'},
                'code_commit': bc.code_commit(), 'runtime_seconds': round(time.time() - t0),
                'requests': dict(xd.STATS)})
    return res


def holdout(previous: dict | None, force: bool = False, today: date | None = None) -> dict:
    """The one forward look at each venue's dev-selected rule that cleared the dev bar; refused otherwise, and before
    ``look_after`` unless forced (an early look, which can only say stop)."""
    cleared = [v for v, r in ((previous or {}).get('venues') or {}).items() if r.get('cleared_develop_bar')]
    if not cleared:
        raise SystemExit(f'{EXPERIMENT}: no venue cleared the develop bar; the forward window is never looked at')
    early = (today or date.today()) < LOOK_FROM
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the forward window is looked at on or after {LOOK_FROM}')
    start, end = HOLD
    ds = load(start, end)
    cash = xc.cash_rate(start, end)
    out, promising = {}, False
    for v in cleared:
        cfg = previous['venues'][v]['selected']
        rows, counts = venue_run(ds, v, cfg)
        _, s = score(rows, venue_span(ds, v), cash)
        ok, reasons = forward_bar(s, cash)
        ok = ok and not early and not previous.get('holdout')
        out[v] = {'selected': {**s, **counts, 'config': cfg}, 'scorecard': 'promising' if ok else 'stop',
                  'reasons': reasons}
        promising |= ok
    res = {**previous, 'run_at': xc.now(), 'verdict': 'in-progress' if promising else 'no edge',
           'scorecard': 'promising' if promising else 'stop',
           'holdout': {'venues': out, 'early_look': early, 'coverage': ds['coverage'], 'cash_rate': cash,
                       'review': registry.holdout_review(EXPERIMENT)},
           'previous_holdouts': xc.previous_holdouts(previous), 'contaminated': bool(previous.get('holdout')) or early}
    res['summary'] = {'verdict_reason': f"Forward {start}..{end}: " + '; '.join(
        f"{v} {o['scorecard']} ({'; '.join(o['reasons'])})" for v, o in out.items())}
    return res


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--holdout', action='store_true')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--fetch-only', action='store_true')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    if args.fetch_only:
        load(*DEV)
        return None
    previous = xc.guard_one_look(OUT, EXPERIMENT, args.force)
    res = holdout(previous, args.force) if args.holdout else develop()
    _write(res)
    print(f"{EXPERIMENT}: {res['verdict']} - {res['summary']['verdict_reason']}")
    for v, r in res['venues'].items():
        for k, s in (r.get('all') or {}).items():
            print(f"  {k}: {s['events']} events, gross {s['mean_gross_bp']} bp, net {s['mean_net_bp']} bp, "
                  f"date t {s['t_date']}, capacity {bc.pct(s['capacity_return_ann'])}/yr")


if __name__ == '__main__':
    main()
