"""When should the live sleeves trade? Execution timing on the days they actually rebalance.

The ETF sleeves (etf-sma-trend, etf-tsmom-ls) decide on the previous close and are
backtested with fills at the next official open; live they send market orders just after the
bell (09:31-09:45 ET). The crypto sleeves decide on the completed UTC daily bar and trade from
00:10 UTC. This study replays each sleeve's historical rebalance trades (the selected
configuration's target changes of at least 0.5% of sleeve capital, as ``lab.trading.live`` ignores
smaller ones) and asks what the same trade would have cost at other times of the day.

For a trade in direction s (+1 buy, -1 sell) executed at price P_x instead of the reference
P_ref (the official open for ETFs, the 00:00 UTC price for crypto), the timing cost is

    cost_bp = 1e4 * s * (P_x / P_ref - 1)

Positive means the trade paid more (bought higher or sold lower) than at the reference.
Means are weighted by traded size |dw| and t-statistics are clustered by trade day (the
day's weighted mean is one observation), since every symbol traded on a day moves together.

Data (honest limits):
* ETFs: Alpaca SIP minute bars (``feed=sip``, split/dividend adjusted), 04:00-20:00 ET, from
  2016; free historical SIP access excludes only the last 15 minutes, so no IEX-only
  volume problem here (IEX alone carries ~2-3% of volume and has no bars before ~08:00 ET).
  A "price at hh:mm" is the VWAP of the five minute bars from hh:mm; the official open and
  close come from Alpaca's SIP daily bars. Extended-hours spreads are sampled from SIP NBBO
  quotes on recent days (``spreads``), because bars carry no quotes.
* Crypto: Alpaca crypto hourly bars (its own venue, UTC) from 2021; a price at hh:00 is the
  VWAP of that hour's bar (its close if it had no trades), so the live 00:10 fill is proxied by
  the 00:00-01:00 VWAP. (Alpaca serves crypto bars ~700 per page, which makes minute history for
  32 coins impractically slow.) Spreads are sampled from Alpaca crypto quotes.

    python -m lab.research.studies.execution_timing [etf] [crypto]   # download (cached) and write the report
"""
from __future__ import annotations

import json
import math
import os
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES

DATA_API = 'https://data.alpaca.markets'
MINUTES = data.CACHE / 'minute'          # {SYMBOL}/{YYYY-MM}.parquet, 1-minute SIP bars
CRYPTO_BARS = data.CACHE / 'crypto1h'    # {COIN-USD}/{YYYY}.parquet, hourly bars
OUT_JSON = registry.RESULTS / 'execution_timing.json'
OUT_MD = registry.RESULTS / 'execution_timing.md'
NY = 'America/New_York'
MIN_TRADE = 0.005  # lab.trading.live.MIN_TRADE_FRACTION: smaller rebalances are not sent
ETF_SLEEVES = ('etf-sma-trend', 'etf-tsmom-ls')
CRYPTO_SLEEVES = ('crypto-trend', 'crypto-trend-basket')
ETF_START = '2016-01'
CRYPTO_START = '2021-01'

# Execution points for an ETF trade on day d (signal from the close of d-1).
# (label, day offset, window start, window end (exclusive), kind)
ETF_POINTS = [
    ('close d-1 (MOC, early signal)', -1, None, None, 'close'),
    ('after-hours d-1 16:05-17:00', -1, '16:05', '17:00', 'vwap'),
    ('pre-market 08:00-09:25', 0, '08:00', '09:25', 'vwap'),
    ('pre-market 09:00-09:25', 0, '09:00', '09:25', 'vwap'),
    ('open (backtest)', 0, None, None, 'open'),
    ('09:31-09:45 (live now)', 0, '09:31', '09:46', 'vwap'),
    ('09:45', 0, '09:45', '09:50', 'vwap'),
    ('10:00', 0, '10:00', '10:05', 'vwap'),
    ('10:30', 0, '10:30', '10:35', 'vwap'),
    ('12:00 (midday)', 0, '12:00', '12:05', 'vwap'),
    ('14:00', 0, '14:00', '14:05', 'vwap'),
    ('VWAP 09:30-16:00', 0, '09:30', '16:00', 'vwap'),
    ('15:45', 0, '15:45', '15:50', 'vwap'),
    ('close d (MOC)', 0, None, None, 'close'),
]
# Crypto points (UTC, same calendar day as the 00:00 reference unless offset 1).
CRYPTO_POINTS = [('00:00-01:00 VWAP (live 00:10)', '00:00'), ('01:00-02:00', '01:00'), ('02:00-03:00', '02:00'),
                 ('04:00-05:00', '04:00'), ('08:00-09:00 (London open)', '08:00'), ('12:00-13:00', '12:00'),
                 ('13:00-14:00 (NY open, EDT)', '13:00'), ('14:00-15:00 (NY open, EST)', '14:00'), ('16:00-17:00', '16:00'),
                 ('20:00-21:00', '20:00'), ('23:00-24:00', '23:00')]
QUOTE_TIMES = ['04:30', '07:00', '08:30', '09:15', '09:31', '09:45', '10:00', '12:00', '15:50', '16:30', '18:00']
CRYPTO_QUOTE_HOURS = ['00:10', '04:00', '08:00', '12:00', '14:00', '16:00', '20:00']


# ------------------------------------------------------------------ pure functions

def signed_cost_bp(price: float | pd.Series, reference: float | pd.Series, direction: float | pd.Series):
    """Timing cost in basis points of filling at `price` instead of `reference` for a trade in
    `direction` (+1 buy, -1 sell): positive when the fill is worse than the reference."""
    return 1e4 * np.sign(direction) * (price / reference - 1)


def trades_from_target(target: pd.DataFrame, execution: str = 'next_open', min_trade: float = MIN_TRADE) -> pd.DataFrame:
    """Rebalance trades implied by a daily target-weight frame. A target decided at the close
    of t trades on the next row (``next_open``) or at t (``close``). Changes smaller than
    `min_trade` (fraction of sleeve capital) are skipped, as the live trader skips them, and the
    held weight then stays where it was (so later changes are measured from what is held)."""
    target = target.fillna(0.0)
    rows = []
    held = pd.Series(0.0, index=target.columns)
    idx = target.index
    for i, day in enumerate(idx):
        delta = target.iloc[i] - held
        big = delta[delta.abs() >= min_trade]
        if big.empty:
            continue
        if execution == 'next_open':
            if i + 1 >= len(idx):
                break
            when = idx[i + 1]
        else:
            when = day
        for sym, d in big.items():
            rows.append({'date': when, 'decided': day, 'symbol': sym, 'delta': float(d),
                         'direction': float(np.sign(d)), 'size': float(abs(d))})
            held[sym] = target.iloc[i][sym]
    return pd.DataFrame(rows, columns=['date', 'decided', 'symbol', 'delta', 'direction', 'size'])


def window_vwap(bars: pd.DataFrame, start: str, end: str) -> float:
    """VWAP of the minute bars of one day (index: local timestamps) in [start, end); NaN if no
    volume traded. Bars carry their own VWAP (``vw``) and volume (``v``)."""
    if bars is None or bars.empty:
        return float('nan')
    t = bars.index.strftime('%H:%M')
    sub = bars[(t >= start) & (t < end)]
    vol = sub['v'].sum() if len(sub) else 0
    return float((sub['vw'] * sub['v']).sum() / vol) if vol > 0 else float('nan')


def clustered_summary(df: pd.DataFrame, value: str = 'cost_bp', weight: str = 'size', cluster: str = 'date') -> dict:
    """Size-weighted mean with a t-statistic that treats each trade day as one observation."""
    df = df.dropna(subset=[value])
    if df.empty:
        return {'mean_bp': None, 't': None, 'trades': 0, 'days': 0}
    w = df[weight]
    daily = (df[value] * w).groupby(df[cluster]).sum() / w.groupby(df[cluster]).sum()
    day_w = w.groupby(df[cluster]).sum()
    mean = float((daily * day_w).sum() / day_w.sum())
    n = len(daily)
    sd = float(daily.std(ddof=1)) if n > 1 else float('nan')
    t = mean / (sd / math.sqrt(n)) if n > 2 and sd > 0 else None
    return {'mean_bp': round(mean, 2), 't': round(t, 2) if t is not None else None, 'trades': int(len(df)),
            'days': int(n), 'median_bp': round(float(df[value].median()), 2),
            'share_worse': round(float((df[value] > 0).mean()), 3)}


def half_spread_bp(bid: pd.Series, ask: pd.Series) -> float:
    """Median quoted half-spread in bp over valid (positive, uncrossed) quotes."""
    ok = (bid > 0) & (ask > bid)
    if not ok.any():
        return float('nan')
    mid = (bid[ok] + ask[ok]) / 2
    return float(((ask[ok] - bid[ok]) / 2 / mid * 1e4).median())


# ------------------------------------------------------------------ Alpaca downloads (cached)

def _headers() -> dict:
    key, secret = os.environ.get('ALPACA_STRATEGY_KEY'), os.environ.get('ALPACA_STRATEGY_SECRET')
    if not (key and secret):
        raise RuntimeError('ALPACA_STRATEGY_KEY/SECRET are not set')
    return {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}


_LIMIT = []


def _limiter():
    """One limiter per process, shared by the download threads (Alpaca allows 200 calls/minute)."""
    if not _LIMIT:
        from lab.data.alt import _RateLimit
        _LIMIT.append(_RateLimit(2.0))
    return _LIMIT[0]


def _get(url: str, headers: dict, limiter, attempts: int = 8) -> dict:
    """GET with the shared limiter; a rate-limit refusal (HTTP 429) waits for the next minute."""
    import time
    import urllib.error
    from lab.data.alt import _http_json
    for attempt in range(attempts):
        limiter.wait()
        try:
            return _http_json(url, headers, retries=2)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == attempts - 1:
                raise
            time.sleep(30)


def _frame(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=['o', 'h', 'l', 'c', 'v', 'vw', 'n'])
    df.index = pd.to_datetime(df.pop('t'), utc=True)
    df.index.name = 't'
    return df[['o', 'h', 'l', 'c', 'v', 'vw', 'n']].astype({'o': 'float64', 'h': 'float64', 'l': 'float64',
                                                          'c': 'float64', 'v': 'float64', 'vw': 'float64', 'n': 'int32'})


def download_minutes(symbols: list[str], start: str = ETF_START, end: str | None = None, log=print,
                     workers: int = 6) -> None:
    """1-minute SIP bars (all sessions, adjusted for splits and dividends) per symbol and month.
    Past months are immutable once cached; the current month is refetched."""
    from concurrent.futures import ThreadPoolExecutor
    headers, limiter = _headers(), _limiter()
    now = pd.Timestamp.now(tz='UTC')
    current = now.strftime('%Y-%m')

    def one(month: str) -> None:
        todo = [s for s in symbols if month >= current or not (MINUTES / s / f'{month}.parquet').exists()]
        if not todo:
            return
        p = pd.Period(month, 'M')
        stop = min((p + 1).start_time.tz_localize('UTC'), now - pd.Timedelta(minutes=20))
        rows: dict[str, list] = {s: [] for s in todo}
        token = None
        while True:
            q = {'symbols': ','.join(todo), 'timeframe': '1Min', 'start': f'{p.start_time:%Y-%m-%d}T00:00:00Z',
                 'end': stop.strftime('%Y-%m-%dT%H:%M:%SZ'), 'feed': 'sip', 'adjustment': 'all', 'limit': 10000,
                 **({'page_token': token} if token else {})}
            body = _get(f'{DATA_API}/v2/stocks/bars?{urllib.parse.urlencode(q)}', headers, limiter)
            for s, bars in (body.get('bars') or {}).items():
                rows.setdefault(s, []).extend(bars)
            token = body.get('next_page_token')
            if not token:
                break
        for s in todo:
            (MINUTES / s).mkdir(parents=True, exist_ok=True)
            df = _frame(rows.get(s, []))
            df.astype({'o': 'float32', 'h': 'float32', 'l': 'float32', 'c': 'float32', 'v': 'float32',
                       'vw': 'float32'}).to_parquet(MINUTES / s / f'{month}.parquet', compression='zstd')
        log(f'minute bars {month}: {sum(len(v) for v in rows.values())} bars for {len(todo)} symbols')

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, [str(m) for m in pd.period_range(start, end or current, freq='M')]))


def load_minutes(symbol: str) -> pd.DataFrame:
    """Every cached minute bar of a symbol, indexed by New York local time."""
    files = sorted(f for f in (MINUTES / symbol).glob('20*.parquet'))
    frames = [f for f in (pd.read_parquet(f) for f in files) if len(f)]
    df = pd.concat(frames).astype('float64', errors='ignore')
    df.index = pd.to_datetime(df.index, utc=True).tz_convert(NY)
    return df[~df.index.duplicated()].sort_index()


def download_daily(symbols: list[str], start: str = '2015-12-01') -> dict[str, pd.DataFrame]:
    """Official daily open/close (Alpaca SIP daily bars, adjusted), cached per symbol."""
    headers, limiter, out = _headers(), _limiter(), {}
    for s in symbols:
        path = MINUTES / s / 'daily.parquet'
        if path.exists() and (datetime.now().timestamp() - path.stat().st_mtime) < 12 * 3600:
            out[s] = pd.read_parquet(path)
            continue
        rows, token = [], None
        while True:
            q = {'symbols': s, 'timeframe': '1Day', 'start': f'{start}T00:00:00Z', 'feed': 'sip', 'adjustment': 'all',
                 'limit': 10000, 'end': (pd.Timestamp.now(tz='UTC') - pd.Timedelta(minutes=20)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                 **({'page_token': token} if token else {})}
            body = _get(f'{DATA_API}/v2/stocks/bars?{urllib.parse.urlencode(q)}', headers, limiter)
            rows += (body.get('bars') or {}).get(s, [])
            token = body.get('next_page_token')
            if not token:
                break
        df = _frame(rows)
        df.index = df.index.tz_convert(NY).normalize().tz_localize(None)
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path)
        out[s] = df
    return out


def download_crypto(symbols: list[str], start: str = CRYPTO_START, log=print, workers: int = 6) -> None:
    """Hourly Alpaca crypto bars per coin and year (the current year is refetched)."""
    from concurrent.futures import ThreadPoolExecutor
    headers, limiter = _headers(), _limiter()
    this_year = pd.Timestamp.now(tz='UTC').year

    def one(job: tuple[int, tuple[str, ...]]) -> None:
        year, group = job
        todo = [s for s in group if year == this_year or not (CRYPTO_BARS / s.replace('/', '-') / f'{year}.parquet').exists()]
        if not todo:
            return
        rows: dict[str, list] = {s: [] for s in todo}
        token = None
        while True:
            q = {'symbols': ','.join(todo), 'timeframe': '1Hour', 'start': f'{year}-01-01T00:00:00Z',
                 'end': f'{year + 1}-01-01T00:00:00Z', 'limit': 10000, **({'page_token': token} if token else {})}
            body = _get(f'{DATA_API}/v1beta3/crypto/us/bars?{urllib.parse.urlencode(q)}', headers, limiter)
            for s, bars in (body.get('bars') or {}).items():
                rows.setdefault(s, []).extend(bars)
            token = body.get('next_page_token')
            if not token:
                break
        for s in todo:
            folder = CRYPTO_BARS / s.replace('/', '-')
            folder.mkdir(parents=True, exist_ok=True)
            _frame(rows.get(s, [])).to_parquet(folder / f'{year}.parquet', compression='zstd')
        log(f'crypto 1h {year}: {sum(len(v) for v in rows.values())} bars for {len(todo)} coins')

    groups = [tuple(symbols[i:i + 6]) for i in range(0, len(symbols), 6)]
    jobs = [(y, g) for y in range(int(start[:4]), this_year + 1) for g in groups]
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, jobs))


def load_crypto(symbol: str) -> pd.DataFrame:
    files = sorted((CRYPTO_BARS / symbol.replace('/', '-')).glob('*.parquet'))
    df = pd.concat([pd.read_parquet(f) for f in files]) if files else pd.DataFrame()
    return df[~df.index.duplicated()].sort_index() if len(df) else df


def sample_spreads(symbols: list[str], days: list[str], times: list[str] = QUOTE_TIMES, seconds: int = 60,
                   crypto: bool = False) -> dict:
    """Median quoted half-spread (bp) per symbol and time of day, from the first `seconds` of
    NBBO quotes (SIP; Alpaca's venue for crypto) after each time on each sample day. Cached."""
    path = (CRYPTO_BARS if crypto else MINUTES) / 'spreads.json'
    cache = json.loads(path.read_text()) if path.exists() else {}
    headers, limiter = _headers(), _limiter()
    tz = 'UTC' if crypto else NY
    for s in symbols:
        for day in days:
            for hhmm in times:
                key = f'{s}|{day}|{hhmm}'
                if key in cache:
                    continue
                t0 = pd.Timestamp(f'{day} {hhmm}', tz=tz).tz_convert('UTC')
                q = {'symbols': s, 'start': t0.strftime('%Y-%m-%dT%H:%M:%SZ'),
                     'end': (t0 + pd.Timedelta(seconds=seconds)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'limit': 1000,
                     **({} if crypto else {'feed': 'sip'})}
                url = (f'{DATA_API}/v1beta3/crypto/us/quotes?' if crypto else f'{DATA_API}/v2/stocks/quotes?') + urllib.parse.urlencode(q)
                try:
                    quotes = (_get(url, headers, limiter).get('quotes') or {}).get(s, [])
                except Exception:
                    quotes = []
                bid = pd.Series([x.get('bp', 0) for x in quotes], dtype=float)
                ask = pd.Series([x.get('ap', 0) for x in quotes], dtype=float)
                hs = half_spread_bp(bid, ask) if len(quotes) else float('nan')
                cache[key] = None if math.isnan(hs) else round(hs, 3)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache))
    return cache


def spread_table(cache: dict, times: list[str]) -> dict:
    """{symbol: {time: median half-spread over sample days}}."""
    out: dict = {}
    for key, v in cache.items():
        s, _, hhmm = key.split('|')
        if hhmm in times and v is not None:
            out.setdefault(s, {}).setdefault(hhmm, []).append(v)
    return {s: {t: round(float(np.median(v)), 2) for t, v in sorted(d.items())} for s, d in out.items()}


# ------------------------------------------------------------------ ETF analysis

def sleeve_target(name: str, prices: dict | None = None, close_override: pd.Series | None = None,
                  asof: pd.Timestamp | None = None) -> pd.DataFrame:
    """Target weights of a sleeve's selected configuration. With `asof` and `close_override`,
    the history ends at `asof` and that day's close is replaced (an early-signal replay)."""
    exp, state = registry.Experiment.load(name), registry.load_state(name)
    prices = prices if prices is not None else exp.prices()
    config = {k: v for k, v in state['selected'].items() if not k.startswith('exit_')}
    p = {k: v[exp.universe] for k, v in prices.items()} if not exp.signal_symbols else prices
    if asof is not None:
        p = {k: v.loc[:asof].copy() for k, v in p.items()}
        if close_override is not None:
            for sym, px in close_override.items():
                if sym in p['close'] and pd.notna(px):
                    p['close'].loc[asof, sym] = px
                    p['high'].loc[asof, sym] = max(p['high'].loc[asof, sym], px)
                    p['low'].loc[asof, sym] = min(p['low'].loc[asof, sym], px)
    return STRATEGIES[exp.strategy](p, **config).reindex(columns=exp.universe).fillna(0.0)


def _hhmm(text: str) -> int:
    return int(text[:2]) * 100 + int(text[3:5])


def etf_day_prices(minutes: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    """One row per trading day: official open/close, the VWAP at every intraday point (same
    half-open windows as ``window_vwap``) and volume by session."""
    hm = minutes.index.hour * 100 + minutes.index.minute
    day = minutes.index.tz_localize(None).normalize()
    pv, vol = minutes['vw'] * minutes['v'], minutes['v']

    def vwap(start: int, end: int) -> pd.Series:
        m = (hm >= start) & (hm < end)
        v = vol[m].groupby(day[m]).sum()
        return (pv[m].groupby(day[m]).sum() / v.where(v > 0))

    def volume(start: int, end: int) -> pd.Series:
        m = (hm >= start) & (hm < end)
        return vol[m].groupby(day[m]).sum()
    out = pd.DataFrame({'open': daily['o'], 'close': daily['c']})
    for label, _, start, end, kind in ETF_POINTS:
        if kind == 'vwap':
            out[f'{start}-{end}'] = vwap(_hhmm(start), _hhmm(end))
    out['close_1545'] = vwap(1544, 1546)
    out['vol_regular'] = volume(930, 1600)
    out['vol_pre'] = volume(400, 930)
    out['vol_post'] = volume(1600, 2400)
    have = pd.DatetimeIndex(sorted(set(day)))
    return out.loc[out.index.intersection(have)].sort_index()


def point_prices(days: pd.DataFrame) -> pd.DataFrame:
    """Price at every execution point for a trade on each day (row), from ``etf_day_prices``;
    points on the previous trading day (offset -1) are shifted in."""
    cols = {}
    for label, offset, start, end, kind in ETF_POINTS:
        col = days[kind] if kind in ('open', 'close') else days[f'{start}-{end}']
        cols[label] = col.shift(-offset) if offset else col
    return pd.DataFrame(cols, index=days.index)


def etf_costs(trades: pd.DataFrame, day_prices: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Every trade with its timing cost (bp vs the official open) at each execution point."""
    out = []
    points = {s: point_prices(d) for s, d in day_prices.items()}
    for tr in trades.itertuples():
        pts = points.get(tr.symbol)
        if pts is None or tr.date not in pts.index:
            continue
        row = pts.loc[tr.date]
        out.append({'date': tr.date, 'symbol': tr.symbol, 'size': tr.size, 'direction': tr.direction,
                    **{label: float(signed_cost_bp(row[label], day_prices[tr.symbol].at[tr.date, 'open'], tr.direction))
                       for label in pts.columns}})
    return pd.DataFrame(out)


def early_signal_agreement(name: str, prices: dict, trades: pd.DataFrame, day_prices: dict[str, pd.DataFrame]) -> dict:
    """Would the close-of-(d-1) trade have been the same with the signal computed at 15:45?
    Recomputes the target on each decision day with that day's close replaced by the 15:45
    price (ratio to the minute-bar close applied to the research close)."""
    decided = sorted(trades['decided'].unique())
    same, total, changed = 0, 0, []
    exp = registry.Experiment.load(name)
    for day in decided:
        early = {}
        for s in exp.universe:
            dp = day_prices.get(s)
            if dp is None or day not in dp.index or not dp.at[day, 'close'] or pd.isna(dp.at[day, 'close_1545']):
                continue
            early[s] = prices['close'].at[day, s] * dp.at[day, 'close_1545'] / dp.at[day, 'close']
        if not early:
            continue
        final = sleeve_target(name, prices, asof=day).iloc[-1]
        prev = sleeve_target(name, prices, asof=day).iloc[-2]
        alt = sleeve_target(name, prices, pd.Series(early), asof=day).iloc[-1]
        d_final, d_alt = final - prev, alt - prev
        for s in exp.universe:
            if abs(d_final[s]) >= MIN_TRADE or abs(d_alt[s]) >= MIN_TRADE:
                total += 1
                ok = np.sign(d_final[s]) == np.sign(d_alt[s]) and abs(d_final[s] - d_alt[s]) < max(MIN_TRADE, 0.1 * abs(d_final[s]))
                same += ok
                if not ok:
                    changed.append(f'{day.date()} {s}')
    return {'trades_checked': total, 'same_trade': same, 'agreement': round(same / total, 3) if total else None,
            'examples_changed': changed[:10]}


# ------------------------------------------------------------------ crypto analysis

def crypto_point_price(bars: pd.DataFrame, day: pd.Timestamp, hhmm: str) -> float:
    """VWAP of the bar starting at `hhmm` UTC on `day` (its close if no trades;
    the latest earlier close if the bar is missing)."""
    t = pd.Timestamp(f'{day.date()} {hhmm}', tz='UTC')
    if t in bars.index:
        b = bars.loc[t]
        return float(b['vw'] if b['v'] > 0 and b['vw'] > 0 else b['c'])
    prior = bars.loc[:t - pd.Timedelta(seconds=1)]
    return float(prior['c'].iloc[-1]) if len(prior) and t - prior.index[-1] <= pd.Timedelta(hours=2) else float('nan')


def crypto_costs(trades: pd.DataFrame, bars: dict[str, pd.DataFrame]) -> pd.DataFrame:
    out = []
    for tr in trades.itertuples():
        b = bars.get(tr.symbol)
        if b is None or b.empty:
            continue
        t0 = pd.Timestamp(f'{tr.date.date()} 00:00', tz='UTC')
        if t0 not in b.index:
            continue
        ref = float(b.at[t0, 'o'])
        row = {'date': tr.date, 'symbol': tr.symbol, 'size': tr.size, 'direction': tr.direction}
        for label, hhmm in CRYPTO_POINTS:
            row[label] = float(signed_cost_bp(crypto_point_price(b, tr.date, hhmm), ref, tr.direction))
        nxt = pd.Timestamp(f'{(tr.date + pd.Timedelta(days=1)).date()} 00:00', tz='UTC')
        row['next day 00:00 (a day late)'] = float(signed_cost_bp(b.at[nxt, 'o'], ref, tr.direction)) if nxt in b.index else float('nan')
        out.append(row)
    return pd.DataFrame(out)


# ------------------------------------------------------------------ report

def _table(costs: pd.DataFrame, labels: list[str], splits: dict[str, tuple]) -> dict:
    res = {}
    for label in labels:
        res[label] = {'all': clustered_summary(costs.rename(columns={label: 'cost_bp'})[['date', 'size', 'cost_bp']])}
        for split, (a, b) in splits.items():
            sub = costs[(costs['date'] >= a) & (costs['date'] <= b)]
            res[label][split] = clustered_summary(sub.rename(columns={label: 'cost_bp'})[['date', 'size', 'cost_bp']])
    return res


def run_etf(log=print) -> dict:
    symbols = sorted({s for n in ETF_SLEEVES for s in registry.Experiment.load(n).universe})
    download_minutes(symbols, log=log)
    daily = download_daily(symbols)
    day_prices = {}
    for s in symbols:
        day_prices[s] = etf_day_prices(load_minutes(s), daily[s])
        log(f'{s}: {len(day_prices[s])} days with minute bars')
    first = max(dp.index[0] for dp in day_prices.values())
    splits = {'2016-2020': (pd.Timestamp('2016-01-01'), pd.Timestamp('2020-12-31')),
              '2021-2026': (pd.Timestamp('2021-01-01'), pd.Timestamp('2026-12-31')),
              '2025-2026': (pd.Timestamp('2025-01-01'), pd.Timestamp('2026-12-31'))}
    labels = [p[0] for p in ETF_POINTS]
    out = {'symbols': symbols, 'minute_data_from': str(first.date()), 'sleeves': {}}
    for name in ETF_SLEEVES:
        exp = registry.Experiment.load(name)
        prices = exp.prices()
        trades = trades_from_target(sleeve_target(name, prices))
        trades = trades[trades['date'] >= first]
        costs = etf_costs(trades, day_prices)
        state = registry.load_state(name)
        turnover = (state.get('holdout') or {}).get('stress', {}).get('turnover_per_year')
        out['sleeves'][name] = {
            'trades': int(len(costs)), 'trade_days': int(costs['date'].nunique()),
            'mean_trade_size': round(float(costs['size'].mean()), 4), 'turnover_per_year': turnover,
            'buys': int((costs['direction'] > 0).sum()), 'sells': int((costs['direction'] < 0).sum()),
            'table': _table(costs, labels, splits),
            'by_side': {side: {label: clustered_summary(costs[costs['direction'] == sgn].rename(columns={label: 'cost_bp'})
                                                         [['date', 'size', 'cost_bp']]) for label in labels}
                        for side, sgn in (('buys', 1), ('sells', -1))},
            'early_signal': early_signal_agreement(name, prices, trades[trades['date'] >= first], day_prices),
        }
        log(f'{name}: {len(costs)} trades on {costs["date"].nunique()} days')
    # Unconditional baseline: every day, every symbol, as a buy (the average intraday path).
    base = []
    for s, days in day_prices.items():
        pts = point_prices(days).iloc[1:]
        bp = 1e4 * (pts.div(days['open'].iloc[1:], axis=0) - 1)
        base.append(bp.assign(date=bp.index, symbol=s, size=1.0))
    base = pd.concat(base, ignore_index=True)
    out['all_days_as_buys'] = {label: clustered_summary(base.rename(columns={label: 'cost_bp'})[['date', 'size', 'cost_bp']])
                               for label in labels}
    # Liquidity outside regular hours (volume share) and quoted spreads on recent days.
    liq = {}
    for s, days in day_prices.items():
        recent = days.loc['2025-01-01':]
        liq[s] = {'pre_share_of_regular': round(float((recent['vol_pre'] / recent['vol_regular']).median()), 4),
                  'post_share_of_regular': round(float((recent['vol_post'] / recent['vol_regular']).median()), 4)}
    out['extended_hours_volume'] = liq
    sample_days = [str(d.date()) for d in day_prices['SPY'].index[-60:][::6]]
    cache = sample_spreads(symbols, sample_days)
    out['half_spread_bp'] = spread_table(cache, QUOTE_TIMES)
    out['spread_sample_days'] = sample_days
    return out


def run_crypto(log=print) -> dict:
    coins = sorted({s for n in CRYPTO_SLEEVES for s in registry.Experiment.load(n).universe})
    download_crypto(coins, log=log)
    bars = {c: load_crypto(c) for c in coins}
    labels = [p[0] for p in CRYPTO_POINTS] + ['next day 00:00 (a day late)']
    splits = {'2021-2022': (pd.Timestamp('2021-01-01'), pd.Timestamp('2022-12-31')),
              '2023-2026': (pd.Timestamp('2023-01-01'), pd.Timestamp('2026-12-31')),
              '2025-2026': (pd.Timestamp('2025-01-01'), pd.Timestamp('2026-12-31'))}
    out = {'sleeves': {}, 'bars_from': {c: str(b.index[0].date()) for c, b in bars.items() if len(b)}}
    for name in CRYPTO_SLEEVES:
        exp = registry.Experiment.load(name)
        trades = trades_from_target(sleeve_target(name, exp.prices()))
        trades = trades[trades['date'] >= pd.Timestamp(CRYPTO_START)]
        costs = crypto_costs(trades, bars)
        state = registry.load_state(name)
        out['sleeves'][name] = {'trades': int(len(costs)), 'trade_days': int(costs['date'].nunique()) if len(costs) else 0,
                                'turnover_per_year': (state.get('holdout') or {}).get('stress', {}).get('turnover_per_year'),
                                'table': _table(costs, labels, splits) if len(costs) else {}}
        log(f'{name}: {len(costs)} trades on {costs["date"].nunique() if len(costs) else 0} days')
    days = [str(d.date()) for d in pd.date_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=2), periods=8, freq='5D')]
    cache = sample_spreads(['BTC/USD', 'ETH/USD', 'SOL/USD', 'DOGE/USD', 'LINK/USD', 'AVAX/USD'], days,
                           CRYPTO_QUOTE_HOURS, seconds=120, crypto=True)
    out['half_spread_bp'] = spread_table(cache, CRYPTO_QUOTE_HOURS)
    out['spread_sample_days'] = days
    return out


def _fmt(x, nd=1):
    return '' if x is None or (isinstance(x, float) and math.isnan(x)) else f'{x:.{nd}f}'


def markdown(res: dict) -> str:
    lines = ['# Execution timing study', '',
             f"Generated {res['generated_at']}. Code: `lab/studies/execution_timing.py`. Cost = signed price difference vs the "
             'reference fill in bp (positive = worse than the reference; buys paying more or sells receiving less), weighted '
             'by trade size, t-statistic clustered by trade day.', '']
    if res.get('recommendation'):
        lines += ['## Recommendation', ''] + [f'* {r}' for r in res['recommendation']] + ['']
    etf = res['etf']
    for name, s in etf['sleeves'].items():
        lines += [f'## {name} ({s["trades"]} trades on {s["trade_days"]} days since {etf["minute_data_from"]}; '
                  f'{s["buys"]} buys, {s["sells"]} sells; mean size {s["mean_trade_size"]:.1%} of the sleeve)', '',
                  '| execution point | cost vs open, bp | t | 2016-2020 | 2021-2026 | 2025-2026 | share worse |',
                  '|---|---:|---:|---:|---:|---:|---:|']
        for label, row in s['table'].items():
            a = row['all']
            lines.append(f"| {label} | {_fmt(a['mean_bp'])} | {_fmt(a['t'], 2)} | {_fmt(row['2016-2020']['mean_bp'])} | "
                         f"{_fmt(row['2021-2026']['mean_bp'])} | {_fmt(row['2025-2026']['mean_bp'])} | {_fmt(a.get('share_worse'), 2)} |")
        e = s['early_signal']
        lines += ['', f"Signal computed at 15:45 on the decision day matches the final-close trade in {e['same_trade']} of "
                      f"{e['trades_checked']} cases ({_fmt((e['agreement'] or 0) * 100, 0)}%).", '']
    lines += ['## Baseline: every day, every ETF, as a buy (the average intraday path)', '',
              '| point | bp vs open | t |', '|---|---:|---:|']
    for label, a in etf['all_days_as_buys'].items():
        lines.append(f"| {label} | {_fmt(a['mean_bp'])} | {_fmt(a['t'], 2)} |")
    lines += ['', '## Liquidity outside regular hours (2025-2026 medians)', '',
              '| ETF | pre-market volume / regular | after-hours volume / regular | ' +
              ' | '.join(f'half-spread {t}' for t in QUOTE_TIMES) + ' |',
              '|---|---:|---:|' + '---:|' * len(QUOTE_TIMES)]
    for s, liq in etf['extended_hours_volume'].items():
        hs = etf['half_spread_bp'].get(s, {})
        lines.append(f"| {s} | {liq['pre_share_of_regular']:.1%} | {liq['post_share_of_regular']:.1%} | " +
                     ' | '.join(_fmt(hs.get(t), 2) for t in QUOTE_TIMES) + ' |')
    lines += ['', f"Spreads: median quoted NBBO half-spread in bp over the first minute after each time, on "
                  f"{len(etf['spread_sample_days'])} sample days ({etf['spread_sample_days'][0]} to {etf['spread_sample_days'][-1]}).", '']
    cr = res['crypto']
    for name, s in cr['sleeves'].items():
        lines += [f'## {name} ({s["trades"]} coin trades on {s["trade_days"]} rebalance days, Alpaca hourly bars)', '',
                  '| execution point (UTC) | cost vs 00:00, bp | t | 2021-2022 | 2023-2026 | 2025-2026 |', '|---|---:|---:|---:|---:|---:|']
        for label, row in s['table'].items():
            a = row['all']
            lines.append(f"| {label} | {_fmt(a['mean_bp'])} | {_fmt(a['t'], 2)} | {_fmt(row['2021-2022']['mean_bp'])} | "
                         f"{_fmt(row['2023-2026']['mean_bp'])} | {_fmt(row['2025-2026']['mean_bp'])} |")
        lines.append('')
    lines += ['## Crypto quoted half-spreads by hour (bp, Alpaca venue, recent sample days)', '',
              '| coin | ' + ' | '.join(CRYPTO_QUOTE_HOURS) + ' |', '|---|' + '---:|' * len(CRYPTO_QUOTE_HOURS)]
    for c, hs in cr['half_spread_bp'].items():
        lines.append(f'| {c} | ' + ' | '.join(_fmt(hs.get(t), 2) for t in CRYPTO_QUOTE_HOURS) + ' |')
    lines += ['', '## Caveats', ''] + [f'* {c}' for c in res.get('caveats', [])]
    return '\n'.join(lines) + '\n'


def main(parts: tuple[str, ...] = ('etf', 'crypto')) -> None:
    previous = json.loads(OUT_JSON.read_text()) if OUT_JSON.exists() else {}
    res = {**previous, 'generated_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    if 'etf' in parts:
        res['etf'] = run_etf()
    if 'crypto' in parts:
        res['crypto'] = run_crypto()
    res.setdefault('recommendation', [])  # written by hand after reading the tables
    res.setdefault('caveats', [])
    OUT_JSON.write_text(json.dumps(res, indent=1, default=str) + '\n')
    if 'etf' in res and 'crypto' in res:
        OUT_MD.write_text(markdown(res))
        print(OUT_MD.read_text())


if __name__ == '__main__':
    import sys
    main(tuple(sys.argv[1:]) or ('etf', 'crypto'))
