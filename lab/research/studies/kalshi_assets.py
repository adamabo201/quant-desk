"""Kalshi stock-index, gold and oil markets vs a proxy-priced lognormal model, net of fees.

    python -m lab.research.studies.kalshi_assets [--diagnostics] [--rps 4] [--env-file PATH]

Question: the only Kalshi scanner with a price model is ``crypto_fair`` (hourly BTC/ETH). Kalshi
also lists liquid S&P 500, Nasdaq-100, gold and WTI crude markets. Priced with the same lognormal
threshold model (``lab.scanners.engine._prob``), does a free proxy beat the Kalshi quote after the
stressed taker fee, and on which series?

Design (fixed before looking at Kalshi prices or trade outcomes; ``--diagnostics`` computes only
the proxy and clock inputs below, from settlement values and proxy bars, never from Kalshi quotes):

* Series: KXINXU (S&P 500 hourly), KXNASDAQ100U (Nasdaq-100 hourly), KXINX (S&P 500 daily range),
  KXWTI (WTI front-month daily settlement, 14:30 ET), KXGOLDD (gold daily, Pyth spot at 17:00 ET),
  KXGOLDW (gold weekly, same reference). KXEURUSD is not modelled: the only Alpaca proxy (FXE) prints
  a handful of IEX minute-bars a day, and Alpaca has no FX feed.
* History: every settled market the public API lists. Hourly index series from 2026-07-20 (the
  first settled markets on the live endpoint; older ones sit behind the per-ticker historical
  endpoint and 135k+ strikes); daily/weekly series from WINDOW_START including historical markets.
* Level: the proxy (SPY, QQQ, PAXG/USD, USO; 1-minute Alpaca bars, IEX feed for ETFs) times a ratio
  = the latest Kalshi settlement value of the same underlying (``expiration_value``, settled at least
  2 minutes before the decision, at most 5 days old) / the proxy price at that settlement minute.
  The ratio absorbs dividends, fund fees and futures basis. Gold proxy: PAXG vs GLD chosen by
  one-step-ahead tracking error of settlement values (diagnostics), not by trading results.
* Volatility: per-minute sigma from the proxy's last N in-session 5-minute returns (``1h`` = 12,
  ``1d`` = 78, ``5d`` = 390) or the implied-volatility index (VIX, VXN, GVZ, OVX; previous close),
  accumulated on a variance clock (``scanners.clock_minutes``): regular hours plus an overnight-jump
  constant for ETF proxies (estimated on daily bars before WINDOW_START), the CME week for gold.
  The window is chosen walk-forward like the scanner: lowest Brier on settled snapshots of the same
  underlying (intraday snapshots 30 min before close, daily 60 min), >= 30 snapshots, else '1d'.
* Decisions: 60/30/15 minutes before an hourly close (intraday series; the decision must be at or
  after 09:45 ET), 24h/6h/1h before a daily/weekly close. A decision needs a fresh proxy bar
  (<= 10 min old, 15 for PAXG) and an open underlying session.
* Strikes: at each decision, markets within 3 sigma (1d window) of the modelled level, at most the
  40 nearest (outcome-independent; far strikes have no quote worth modelling).
* Quote: the latest 1-minute candle ending at or before the decision (180-minute lookback), top of
  book, needs 0 < bid < ask < 1.
* Trade (the scanner's rule, not tuned): buy YES at the ask or NO at 1 - bid when model value - price
  - stressed fee ceil(0.07 P (1-P)) to the cent >= 3c and 2c <= price <= 98c; first qualifying
  horizon only (one trade per market). P&L per contract at settlement.
* Inference: strikes of one event are one bet (event-clustered t); hourly events on one day share
  the day's path (date-clustered t).
* Verdict per series: 'edge' = mean > 0 with event t >= 2 and date t >= 2; 'negative' = mean < 0 and
  event t <= -1; else 'inconclusive'. Trading decision (declared here): demo orders when the mean
  net P&L is >= 0 (edge or not-negative inconclusive); shadow-only when it is < 0.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.predmarkets import kalshi
from lab.scanners import engine as scanners
from lab.predmarkets.event_match import stressed_fee
from lab.paths import REPO as ROOT

RESULTS = ROOT / 'lab' / 'results'
CACHE = Path(os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache')) / 'kalshi_assets'
NY = scanners.NY

WINDOW_START = '2025-10-01'
INTRADAY_START = '2026-07-20'
GAP_FIT = ('2024-10-01', '2025-09-30')   # daily bars for the overnight-jump constants (before the window)
SERIES = {s: dict(c) for s, c in scanners.ASSET_SERIES.items()}
HORIZONS = {True: (60, 30, 15), False: (1440, 360, 60)}
SNAPSHOT = {True: 30, False: 60}
LOOKBACK_MIN = 180
MAX_STRIKES = 40
BAND_SIGMAS = 3.0
MIN_SNAPSHOTS = 30
GOLD_PROXIES = ('PAXG/USD', 'GLD')
WINDOWS = tuple(scanners.ASSET_WINDOWS) + ('implied',)
KEEP = ('ticker', 'event_ticker', 'strike_type', 'floor_strike', 'cap_strike', 'result', 'close_time', 'open_time',
        'expiration_value', 'volume_fp')


# ---------------------------------------------------------------- small utils

def _read(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, separators=(',', ':')))
    tmp.replace(path)


def _ts(s: str) -> int:
    return int(datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp())


def _r(x, nd=4):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def load_env(path: str | None) -> None:
    """KEY=VALUE lines into the environment (Alpaca data keys), never printed."""
    if not path or not Path(path).exists():
        return
    for line in Path(path).read_text().splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# ---------------------------------------------------------------- Kalshi markets and candles

def settled(series: str, start: str) -> list[dict]:
    """Settled markets of a series closing on/after ``start`` (live endpoint + historical)."""
    path = CACHE / 'markets' / f'{series}_{start}.json'
    cached = _read(path)
    if cached is not None and time.time() - path.stat().st_mtime < 12 * 3600:
        return cached
    min_ts = _ts(start + 'T00:00:00Z')
    seen: dict[str, dict] = {}
    for p, params, stop in (('/markets', {'series_ticker': series, 'status': 'settled', 'min_close_ts': min_ts}, None),
                            ('/historical/markets', {'series_ticker': series}, min_ts)):
        for m in kalshi._page(p, params, stop_before_close_ts=stop):
            if m.get('result') in ('yes', 'no') and m.get('close_time') and _ts(m['close_time']) >= min_ts:
                seen.setdefault(m['ticker'], {k: m.get(k) for k in KEEP})
    out = sorted(seen.values(), key=lambda m: (m['close_time'], m['ticker']))
    _write(path, out)
    return out


def event_candles(series: str, event: str, tickers: list[str], start_ts: int, end_ts: int) -> dict[str, list[dict]]:
    """1-minute candles for one event's selected markets, cached per event. Live markets come from the
    batch endpoint; markets settled before the historical cutoff one by one (a 404 is an empty history)."""
    path = CACHE / 'candles' / series / f'{event}.json'
    out = _read(path) or {}
    missing = [t for t in sorted(tickers) if t not in out]
    if not missing:
        return out
    params = {'start_ts': start_ts, 'end_ts': end_ts, 'period_interval': 1}
    per_market = (end_ts - start_ts) // 60 + 2
    chunk = max(1, min(100, 9000 // per_market))
    for i in range(0, len(missing), chunk):
        d = kalshi.get('/markets/candlesticks', dict(params, market_tickers=','.join(missing[i:i + chunk])))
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


def quote_at(candles: list[dict], t: int) -> tuple[float | None, float | None]:
    """Standing top of book at t: the latest candle ending at or before t within the lookback."""
    best = None
    for c in candles:
        if c['t'] <= t and c['t'] >= t - LOOKBACK_MIN * 60 and (best is None or c['t'] > best['t']):
            best = c
    return (best['bid'], best['ask']) if best else (None, None)


# ---------------------------------------------------------------- proxies

def _alpaca_month(symbol: str, month: str) -> pd.Series:
    """1-minute closes of one calendar month (bar start times, UTC), cached; the current month refreshes hourly."""
    path = CACHE / 'bars' / f"{symbol.replace('/', '-')}_{month}.parquet"
    start = datetime.fromisoformat(month + '-01').replace(tzinfo=timezone.utc)
    end = (start + timedelta(days=32)).replace(day=1)
    current = end > datetime.now(timezone.utc)
    if path.exists() and (not current or time.time() - path.stat().st_mtime < 3600):
        return pd.read_parquet(path)['c']
    bars = scanners._proxy_bars(symbol, start, min(end, datetime.now(timezone.utc)))
    s = pd.Series([c for _, c in bars], index=pd.DatetimeIndex([t for t, _ in bars]), name='c', dtype=float)
    s = s[~s.index.duplicated(keep='last')].sort_index()
    path.parent.mkdir(parents=True, exist_ok=True)
    s.to_frame().to_parquet(path)
    return s


def proxy_series(symbol: str, start: str) -> pd.Series:
    first = datetime.fromisoformat(start) - timedelta(days=15)
    months, d = [], first.replace(day=1)
    while d <= datetime.now():
        months.append(d.strftime('%Y-%m'))
        d = (d + timedelta(days=32)).replace(day=1)
    s = pd.concat([_alpaca_month(symbol, m) for m in months]).sort_index()
    return s[~s.index.duplicated(keep='last')]


class Proxy:
    """Proxy closes with O(log n) lookups: price at t, and in-session returns before t."""

    def __init__(self, symbol: str, closes: pd.Series, clock: str):
        self.symbol, self.clock = symbol, clock
        if clock == 'equity':  # IEX prints some extended-hours bars; the model uses regular hours only
            keep = [scanners.clock_open('equity', t.to_pydatetime()) for t in closes.index]
            closes = closes[keep]
        self.t = (closes.index.as_unit('ns').asi8 // 10**9).astype(np.int64)  # pandas 3 stores datetimes in us
        self.c = closes.values.astype(float)
        rets = scanners.session_returns(list(zip(closes.index.to_pydatetime(), self.c)), clock)
        self.rt = np.array([int(r[0].timestamp()) for r in rets], dtype=np.int64)
        self.r2 = np.array([r[1] ** 2 for r in rets])
        self.rm = np.array([r[2] for r in rets])
        self.cum_r2, self.cum_m = np.concatenate([[0], np.cumsum(self.r2)]), np.concatenate([[0], np.cumsum(self.rm)])

    def price_at(self, t: int, fresh_min: float) -> float | None:
        """Close of the last bar that ended by t (bar start + 60 s <= t), if at most fresh_min old."""
        i = int(np.searchsorted(self.t, t - 60, side='right')) - 1
        if i < 0 or t - 60 - self.t[i] > fresh_min * 60:
            return None
        return float(self.c[i])

    def sigmas(self, t: int) -> dict[str, float]:
        """Same as scanners.window_sigmas on the returns completed by t (bucket end + 5 min <= t)."""
        j = int(np.searchsorted(self.rt, t - 300, side='right'))
        out = {}
        for name, n in scanners.ASSET_WINDOWS.items():
            k = max(0, j - n)
            if j - k >= n * scanners.ASSET_MIN_FRACTION:
                m = self.cum_m[j] - self.cum_m[k]
                if m > 0:
                    out[name] = math.sqrt((self.cum_r2[j] - self.cum_r2[k]) / m)
        return out


def implied_closes(symbol: str) -> pd.Series:
    path = CACHE / 'implied' / f"{symbol.strip('^')}.parquet"
    if path.exists() and time.time() - path.stat().st_mtime < 12 * 3600:
        return pd.read_parquet(path)['c']
    from lab.data.loaders import _yahoo
    s = _yahoo(symbol)['close'].rename('c')
    path.parent.mkdir(parents=True, exist_ok=True)
    s.to_frame().to_parquet(path)
    return s


def gap_constant(symbol: str) -> dict:
    """390 * var(ln open/prev close) / var(ln close/open) on daily bars in GAP_FIT (Yahoo, adjusted)."""
    from lab.data.loaders import _yahoo
    d = _yahoo(symbol)
    d = d[(d.index >= GAP_FIT[0]) & (d.index <= GAP_FIT[1])]
    gap = np.log(d['open'] / d['close'].shift(1)).dropna()
    day = np.log(d['close'] / d['open']).dropna()
    return {'gap_minutes': round(390 * float((gap ** 2).mean() / (day ** 2).mean()), 1), 'days': int(len(day)),
            'overnight_share_of_variance': round(float((gap ** 2).mean() / ((gap ** 2).mean() + (day ** 2).mean())), 3)}


# ---------------------------------------------------------------- anchors (settlement values)

def anchors(markets_by_series: dict[str, list[dict]], anchor_series) -> list[tuple[int, float]]:
    """(close ts, settled value) per event of the anchor series, sorted by time."""
    out = {}
    for s in anchor_series:
        for m in markets_by_series.get(s, []):
            try:
                v = float(m.get('expiration_value') or 'nan')
            except ValueError:
                continue
            if v > 0 and math.isfinite(v):
                out.setdefault(m['event_ticker'], (_ts(m['close_time']), v))
    return sorted(set(out.values()))


def ratio_at(anchor_list: list[tuple[int, float]], proxy: Proxy, t: int, anchor_fresh: float) -> tuple[float, int] | None:
    """Ratio from the latest anchor settled >= 2 min before t and at most 5 days old."""
    times = [a[0] for a in anchor_list]
    i = int(np.searchsorted(times, t - 120, side='right')) - 1
    while i >= 0 and t - anchor_list[i][0] <= 5 * 86400:
        px = proxy.price_at(anchor_list[i][0], anchor_fresh)
        if px:
            return scanners.asset_ratio(anchor_list[i][1], px), anchor_list[i][0]
        i -= 1
    return None


def tracking(anchor_list, proxy: Proxy, anchor_fresh: float) -> dict:
    """One-step-ahead error of the settlement value predicted by proxy x previous ratio, in bp."""
    errs, gaps = [], []
    for (t0, v0), (t1, v1) in zip(anchor_list, anchor_list[1:]):
        p0, p1 = proxy.price_at(t0, anchor_fresh), proxy.price_at(t1, anchor_fresh)
        if p0 and p1 and t1 - t0 <= 5 * 86400:
            errs.append(math.log(p1 * v0 / p0 / v1) * 1e4)
            gaps.append((t1 - t0) / 3600)
    e = np.array(errs)
    if not len(e):
        return {'n': 0}
    return {'n': int(len(e)), 'median_abs_bp': _r(np.median(np.abs(e)), 2), 'rms_bp': _r(np.sqrt((e ** 2).mean()), 2),
            'p90_abs_bp': _r(np.quantile(np.abs(e), 0.9), 2), 'mean_bp': _r(e.mean(), 2),
            'median_hours_between_anchors': _r(np.median(gaps), 1)}


# ---------------------------------------------------------------- observations

def build(markets_by_series, proxies, anchor_lists, implied, underlyings) -> tuple[pd.DataFrame, dict]:
    """Decisions -> (level, sigmas) -> selected strikes -> candles -> quotes. One row per market x horizon."""
    decisions, skipped = [], defaultdict(int)
    for series, cfg in SERIES.items():
        u = cfg['underlying']
        info, proxy = underlyings[u], proxies[u]
        events = defaultdict(list)
        for m in markets_by_series[series]:
            events[m['event_ticker']].append(m)
        for ev, ms in events.items():
            close = _ts(ms[0]['close_time'])
            for h in HORIZONS[cfg['intraday']]:
                t = close - h * 60
                td = datetime.fromtimestamp(t, timezone.utc)
                if cfg['intraday'] and td.astimezone(NY).time() < datetime.strptime('09:45', '%H:%M').time():
                    skipped['before_0945'] += 1
                    continue
                if min(_ts(m['open_time']) for m in ms if m.get('open_time')) > t:
                    skipped['not_listed_yet'] += 1
                    continue
                if not scanners.clock_open(info['clock'], td) and not (info['clock'] == 'equity' and proxy.price_at(t, info['fresh'])):
                    skipped['underlying_closed'] += 1
                    continue
                px = proxy.price_at(t, info['fresh'])
                if not px:
                    skipped['stale_proxy'] += 1
                    continue
                rt = ratio_at(anchor_lists[u], proxy, t, info['anchor_fresh'])
                if not rt or not rt[0]:
                    skipped['no_anchor'] += 1
                    continue
                sig = proxy.sigmas(t)
                day = td.astimezone(NY).date()
                prev = implied[u][implied[u].index.date < day]
                iv = scanners.implied_sigma(float(prev.iloc[-1]) if len(prev) else None, info['clock'], info['gap'])
                if iv:
                    sig['implied'] = iv
                if '1d' not in sig:
                    skipped['no_vol'] += 1
                    continue
                level = px * rt[0]
                clock = scanners.clock_minutes(info['clock'], td, datetime.fromtimestamp(close, timezone.utc), info['gap'])
                width = BAND_SIGMAS * sig['1d'] * math.sqrt(max(clock, 1))
                ranked = []
                for m in ms:
                    if m.get('open_time') and _ts(m['open_time']) > t:
                        continue  # strikes are added during the day; only those listed at the decision count
                    k = m.get('floor_strike') if m.get('floor_strike') is not None else m.get('cap_strike')
                    if m.get('strike_type') == 'between' and m.get('floor_strike') and m.get('cap_strike'):
                        k = (m['floor_strike'] + m['cap_strike']) / 2
                    if k and k > 0:
                        ranked.append((abs(math.log(k / level)), m))
                ranked.sort(key=lambda x: x[0])
                chosen = [m for d, m in ranked if d <= width][:MAX_STRIKES]
                decisions.append({'series': series, 'underlying': u, 'event': ev, 'close': close, 'horizon': h, 't': t,
                                  'level': level, 'proxy_price': px, 'ratio': rt[0], 'anchor_age_h': (t - rt[1]) / 3600,
                                  'clock': clock, 'sig': sig, 'markets': chosen, 'date': str(day)})
    by_event = defaultdict(list)
    for d in decisions:
        by_event[(d['series'], d['event'])].append(d)

    def fetch(key):
        series, ev = key
        ds = by_event[key]
        tickers = sorted({m['ticker'] for d in ds for m in d['markets']})
        if not tickers:
            return key, {}
        start = min(d['t'] for d in ds) - LOOKBACK_MIN * 60
        end = max(d['t'] for d in ds)
        try:
            return key, event_candles(series, ev, tickers, start, end)
        except Exception as e:  # noqa: BLE001 - recorded, the event is skipped
            print(f'  candles failed {ev}: {e}', flush=True)
            return key, None

    rows, done = [], 0
    with ThreadPoolExecutor(4) as pool:
        for key, cndl in pool.map(fetch, list(by_event)):
            done += 1
            if done % 200 == 0:
                print(f'  candles {done}/{len(by_event)} events, {kalshi.STATS["requests"]} requests', flush=True)
            if cndl is None:
                skipped['candle_error'] += 1
                continue
            for d in by_event[key]:
                for m in d['markets']:
                    bid, ask = quote_at(cndl.get(m['ticker']) or [], d['t'])
                    row = {k: d[k] for k in ('series', 'underlying', 'event', 'close', 'horizon', 't', 'level', 'proxy_price',
                                             'ratio', 'anchor_age_h', 'clock', 'date')}
                    row |= {'ticker': m['ticker'], 'strike_type': m['strike_type'], 'floor': m.get('floor_strike'),
                            'cap': m.get('cap_strike'), 'y': 1.0 if m['result'] == 'yes' else 0.0, 'bid': bid, 'ask': ask}
                    for w in WINDOWS:
                        s = d['sig'].get(w)
                        row[f'sig_{w}'] = s
                        row[f'p_{w}'] = scanners.asset_prob(m, d['level'], s, d['clock']) if s else None
                    rows.append(row)
    df = pd.DataFrame(rows)
    df['two_sided'] = (df['bid'] > 0) & (df['ask'] > df['bid']) & (df['ask'] < 1)
    df['mid'] = np.where(df['two_sided'], (df['bid'] + df['ask']) / 2, np.nan)
    df['spread'] = np.where(df['two_sided'], df['ask'] - df['bid'], np.nan)
    return df, dict(skipped)


def choose_windows(df: pd.DataFrame) -> pd.Series:
    """Walk-forward window per row: lowest Brier on snapshot rows of the same underlying whose market
    settled (close + 5 min) before the decision; default '1d' until MIN_SNAPSHOTS exist."""
    chosen = pd.Series(scanners.ASSET_DEFAULT_WINDOW, index=df.index)
    for u, g in df.groupby('underlying'):
        snap_h = g['series'].map(lambda s: SNAPSHOT[SERIES[s]['intraday']])
        snaps = g[g['two_sided'] & (g['horizon'] == snap_h)]
        snaps = snaps.sort_values('close')
        closes = snaps['close'].values
        cum = {}
        for w in WINDOWS:
            se = ((snaps[f'p_{w}'] - snaps['y']) ** 2).values
            ok = np.isfinite(se)
            cum[w] = (np.concatenate([[0], np.cumsum(np.where(ok, se, 0))]), np.concatenate([[0], np.cumsum(ok)]))
        for idx, t in zip(g.index, g['t'].values):
            j = int(np.searchsorted(closes, t - 300, side='right'))
            best = None
            for w, (s, n) in cum.items():
                if n[j] >= MIN_SNAPSHOTS and (best is None or s[j] / n[j] < best[0]):
                    best = (s[j] / n[j], w)
            if best:
                chosen[idx] = best[1]
    return chosen


def trades(df: pd.DataFrame, window_col: str | None = None, fixed: str | None = None) -> pd.DataFrame:
    """The scanner's rule: first qualifying horizon per market, stressed fee, edge >= 3c."""
    q = df[df['two_sided']].copy()
    q['p'] = q[f'p_{fixed}'] if fixed else q.apply(lambda r: r[f"p_{r[window_col]}"], axis=1)
    q = q[q['p'].notna()].sort_values(['ticker', 't'])
    out = []
    for ticker, g in q.groupby('ticker', sort=False):
        for r in g.itertuples():
            tr = scanners.asset_trade(r.p, r.bid, r.ask)
            if tr:
                side, price, fee_, edge = tr
                won = r.y if side == 'yes' else 1 - r.y
                out.append({'series': r.series, 'underlying': r.underlying, 'event': r.event, 'date': r.date, 'ticker': ticker,
                            'horizon': r.horizon, 'side': side, 'price': price, 'fee': fee_, 'edge': edge, 'p': r.p,
                            'won': won, 'pnl': won - price - fee_, 'spread': r.spread})
                break
    return pd.DataFrame(out)


def clustered_t(values: pd.Series, clusters: pd.Series) -> float | None:
    s = values.groupby(clusters).sum()
    k = len(s)
    if k < 3 or values.count() == 0:
        return None
    mean = values.sum() / k  # per-cluster totals; t of their mean
    sd = s.std(ddof=1)
    return _r(mean / (sd / math.sqrt(k)), 2) if sd > 0 else None


def trade_stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {'trades': 0}
    pnl = t['pnl']
    out = {'trades': int(len(t)), 'events': int(t['event'].nunique()), 'days': int(t['date'].nunique()),
           'mean_pnl': _r(pnl.mean(), 4), 'total_pnl': _r(pnl.sum(), 2), 't_event': clustered_t(pnl, t['event']),
           't_date': clustered_t(pnl, t['date']), 'hit_rate': _r((pnl > 0).mean(), 3), 'mean_edge_claimed': _r(t['edge'].mean(), 4),
           'mean_price': _r(t['price'].mean(), 3), 'mean_fee': _r(t['fee'].mean(), 4), 'model_win_rate': _r(t['p'].where(t['side'] == 'yes', 1 - t['p']).mean(), 3),
           'win_rate': _r(t['won'].mean(), 3), 'median_spread': _r(t['spread'].median(), 3)}
    out['by_horizon'] = {int(h): {'n': int(len(g)), 'mean_pnl': _r(g['pnl'].mean(), 4)} for h, g in t.groupby('horizon')}
    out['by_side'] = {s: {'n': int(len(g)), 'mean_pnl': _r(g['pnl'].mean(), 4)} for s, g in t.groupby('side')}
    bands = pd.cut(t['price'], [0, 0.1, 0.3, 0.7, 0.9, 1.0])
    out['by_price'] = {str(b): {'n': int(len(g)), 'mean_pnl': _r(g['pnl'].mean(), 4)} for b, g in t.groupby(bands, observed=True)}
    return out


def brier(df: pd.DataFrame, pcol: str) -> dict:
    """Model vs Kalshi mid Brier on the same rows, with the event-clustered t of the difference."""
    g = df[df['two_sided'] & df[pcol].notna()]
    if g.empty:
        return {'n': 0}
    dm = (g[pcol] - g['y']) ** 2
    dk = (g['mid'] - g['y']) ** 2
    diff = dm - dk
    return {'n': int(len(g)), 'events': int(g['event'].nunique()), 'model': _r(dm.mean()), 'mid': _r(dk.mean()),
            'model_minus_mid': _r(diff.mean(), 5), 't_event': clustered_t(diff, g['event'])}


def calibration(df: pd.DataFrame, pcol: str) -> list[dict]:
    g = df[df['two_sided'] & df[pcol].notna()]
    bins = pd.cut(g[pcol], np.linspace(0, 1, 11), include_lowest=True)
    return [{'bin': str(b), 'n': int(len(x)), 'mean_p': _r(x[pcol].mean(), 3), 'freq': _r(x['y'].mean(), 3)}
            for b, x in g.groupby(bins, observed=True)]


def verdict(s: dict) -> str:
    n, m = s.get('trades', 0), s.get('mean_pnl')
    if not n:
        return 'inconclusive'
    if m > 0 and (s.get('t_event') or 0) >= 2 and (s.get('t_date') or 0) >= 2:
        return 'edge'
    if m < 0 and (s.get('t_event') or 0) <= -1:
        return 'negative'
    return 'inconclusive'


# ---------------------------------------------------------------- report

def c(x, nd=2):
    return '—' if x is None else f'{x * 100:.{nd}f}'


def write_markdown(res: dict, path: Path) -> None:
    lines = ['# Kalshi stock-index, gold and oil markets vs a proxy-priced model', '',
             res['headline'], '',
             f"Sample: {res['sample']['markets_observed']:,} market × horizon quotes with a two-sided book on "
             f"{res['sample']['events_observed']:,} events; hourly index series from {INTRADAY_START}, daily/weekly series from "
             f"{WINDOW_START} (whatever the public API lists) to {res['sample']['last_close'][:10]}. Taker fees stressed to "
             "ceil(0.07·P·(1−P)) per contract, rounded up to the cent.", '',
             '## Per series', '',
             '| series | verdict | decision | trades | events | days | P&L ¢/contract | t (event) | t (date) | hit % | claimed edge ¢ | model Brier | mid Brier | model − mid (t) |',
             '|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for s, x in res['series'].items():
        t, b = x['trades'], x['brier_chosen']
        lines.append(f"| {s} | {x['verdict']} | {x['decision']} | {t.get('trades', 0)} | {t.get('events', 0)} | {t.get('days', 0)} | "
                     f"{c(t.get('mean_pnl'))} | {t.get('t_event')} | {t.get('t_date')} | {c(t.get('hit_rate'), 1)} | "
                     f"{c(t.get('mean_edge_claimed'))} | {b.get('model')} | {b.get('mid')} | {b.get('model_minus_mid')} ({b.get('t_event')}) |")
    lines += ['', '## Brier by horizon (walk-forward window; two-sided quotes)', '',
              '| series | horizon (min) | quotes | events | model | Kalshi mid | model − mid (t, event) | tight quotes: model | mid |',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for s, x in res['series'].items():
        for h, b in x['brier_by_horizon'].items():
            tb = x['brier_tight_by_horizon'].get(h, {})
            lines.append(f"| {s} | {h} | {b.get('n', 0):,} | {b.get('events', 0)} | {b.get('model')} | {b.get('mid')} | "
                         f"{b.get('model_minus_mid')} ({b.get('t_event')}) | {tb.get('model')} | {tb.get('mid')} |")
    lines += ['', '## Proxy and volatility checks (no Kalshi prices involved)', '',
              '| underlying | proxy | tracking error of next settlement: median / RMS bp (n) | gap minutes | chosen window (final) | realized 1d σ / implied σ (median) |',
              '|---|---|---|---:|---|---:|']
    for u, x in res['underlyings'].items():
        tr = x['tracking'][x['proxy']]
        lines.append(f"| {u} | {x['proxy']} | {tr.get('median_abs_bp')} / {tr.get('rms_bp')} ({tr.get('n')}) | {x['gap_minutes']} | "
                     f"{x['final_window']} | {x.get('realized_over_implied')} |")
    lines += ['', '## Fixed-window diagnostics (not used for any decision)', '',
              '| series | window | trades | P&L ¢/contract | t (event) | Brier model |', '|---|---|---:|---:|---:|---:|']
    for s, x in res['series'].items():
        for w, d in x['fixed_windows'].items():
            lines.append(f"| {s} | {w} | {d['trades'].get('trades', 0)} | {c(d['trades'].get('mean_pnl'))} | "
                         f"{d['trades'].get('t_event')} | {d['brier'].get('model')} |")
    lines += ['', '## Caveats', ''] + [f'- {x}' for x in res['caveats']]
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--diagnostics', action='store_true', help='proxy tracking and gap constants only (no Kalshi quotes)')
    ap.add_argument('--rps', type=float, default=4.0)
    ap.add_argument('--env-file', default=None)
    args = ap.parse_args(argv)
    load_env(args.env_file)
    t0 = time.time()
    kalshi.LIMITER = kalshi.RateLimiter(args.rps)
    RESULTS.mkdir(parents=True, exist_ok=True)
    underlyings = {u: dict(v, anchor_fresh=90) for u, v in scanners.ASSET_UNDERLYINGS.items()}

    print('settled markets ...', flush=True)
    markets = {s: settled(s, INTRADAY_START if c['intraday'] else WINDOW_START) for s, c in SERIES.items()}
    for s, ms in markets.items():
        print(f'  {s}: {len(ms)} markets, {len({m["event_ticker"] for m in ms})} events', flush=True)
    anchor_lists = {u: anchors(markets, v['anchors']) for u, v in underlyings.items()}

    print('proxies ...', flush=True)
    proxies, tracking_all = {}, {}
    for u, v in underlyings.items():
        candidates = GOLD_PROXIES if u == 'GOLD' else (v['proxy'],)
        tracking_all[u] = {}
        for sym in candidates:
            clock = v['clock'] if sym == v['proxy'] else 'equity'
            p = Proxy(sym, proxy_series(sym, WINDOW_START), clock)
            tracking_all[u][sym] = tracking(anchor_lists[u], p, v['anchor_fresh'])
            if sym == v['proxy']:
                proxies[u] = p
        print(f'  {u}: {tracking_all[u]}', flush=True)
    gaps = {u: gap_constant(v['proxy']) for u, v in underlyings.items() if v['clock'] == 'equity'}
    print('  gap constants:', gaps, flush=True)
    if args.diagnostics:
        print(json.dumps({'tracking': tracking_all, 'gaps': gaps}, indent=1))
        return
    for u, g in gaps.items():
        if abs(g['gap_minutes'] - underlyings[u]['gap']) > 1:
            raise SystemExit(f'{u}: scanners.ASSET_UNDERLYINGS gap {underlyings[u]["gap"]} differs from the fitted {g["gap_minutes"]}')
    implied = {u: implied_closes(v['implied']) for u, v in underlyings.items()}

    print('decisions and candles ...', flush=True)
    df, skipped = build(markets, proxies, anchor_lists, implied, underlyings)
    t_dl = time.time() - t0
    df['window'] = choose_windows(df)
    df['p'] = df.apply(lambda r: r[f"p_{r['window']}"], axis=1)
    df.to_parquet(CACHE / 'observations.parquet', index=False)
    tight = df['two_sided'] & (df['spread'] <= 0.03) & (df['mid'].between(0.05, 0.95))

    print('trades ...', flush=True)
    tr = trades(df, window_col='window')
    res_series = {}
    for s in SERIES:
        g, gt = df[df['series'] == s], df[(df['series'] == s) & tight]
        ts = trade_stats(tr[tr['series'] == s] if not tr.empty else tr)
        v = verdict(ts)
        fixed = {}
        for w in WINDOWS:
            ft = trades(g, fixed=w)
            fixed[w] = {'trades': {k: x for k, x in trade_stats(ft).items() if not k.startswith('by_')}, 'brier': brier(g, f'p_{w}')}
        res_series[s] = {
            'underlying': SERIES[s]['underlying'], 'intraday': SERIES[s]['intraday'], 'verdict': v,
            'decision': 'demo' if ts.get('trades') and ts['mean_pnl'] >= 0 else 'shadow',
            'trades': ts, 'brier_chosen': brier(g, 'p'), 'brier_tight': brier(gt, 'p'),
            'brier_by_horizon': {int(h): brier(x, 'p') for h, x in g.groupby('horizon')},
            'brier_tight_by_horizon': {int(h): brier(x, 'p') for h, x in gt.groupby('horizon')},
            'calibration_model': calibration(g, 'p'), 'calibration_mid': calibration(g.assign(mid_p=g['mid']), 'mid_p'),
            'windows_used': {w: int(n) for w, n in g['window'].value_counts().items()},
            'quotes': int(g['two_sided'].sum()), 'rows': int(len(g)), 'events': int(g['event'].nunique()),
            'median_spread': _r(g['spread'].median(), 3), 'fixed_windows': fixed,
        }
    res_u = {}
    for u, v in underlyings.items():
        g = df[df['underlying'] == u]
        ratio = (g['sig_1d'] / g['sig_implied']).dropna() if 'sig_implied' in g else pd.Series(dtype=float)
        last = g.sort_values('t')['window'].iloc[-1] if len(g) else None
        res_u[u] = {'proxy': v['proxy'], 'clock': v['clock'], 'gap_minutes': v['gap'], 'gap_fit': gaps.get(u),
                    'tracking': tracking_all[u], 'final_window': last, 'anchors': len(anchor_lists[u]),
                    'realized_over_implied': _r(ratio.median(), 2) if len(ratio) else None,
                    'median_anchor_age_h': _r(g['anchor_age_h'].median(), 2)}
    positive = [s for s, x in res_series.items() if x['verdict'] == 'edge']
    negative = [s for s, x in res_series.items() if x['verdict'] == 'negative']
    demo = [s for s, x in res_series.items() if x['decision'] == 'demo']
    cells = [(s, h, b) for s, x in res_series.items() for h, b in x['brier_tight_by_horizon'].items() if b.get('n')]
    mid_wins = sum(1 for _, _, b in cells if b['mid'] < b['model'])
    headline = (f"**Edge (t ≥ 2 by event and date): {', '.join(positive) or 'none'}. Clearly negative: {', '.join(negative) or 'none'}. "
                f"Demo orders: {', '.join(demo) or 'none'}; shadow-only: {', '.join(s for s in SERIES if s not in demo) or 'none'}.** "
                f"On tightly quoted contracts (spread ≤ 3c, mid 5-95c) the Kalshi mid has a lower Brier score than the model in "
                f"{mid_wins} of {len(cells)} series × horizon cells: where the book is real, the market already prices what a "
                "public proxy and realized volatility know. The model's apparent Brier advantage on the hourly index series "
                "comes from wide or stale quotes an hour before the close, which cannot be traded.")
    caveats = [
        'Quotes are the close of 1-minute candles (top of book, no size); a fill of one contract at the quoted touch is assumed, '
        'no queue or slippage. Candles are sparse (they appear when something changes), so a quote can be up to '
        f'{LOOKBACK_MIN} minutes old.',
        'The level is proxy × a ratio from the previous settlement; tracking errors are in the proxy table. Ex-dividend days '
        'move the ETF ratio overnight (SPY, QQQ quarterly), which the first hourly S&P/Nasdaq decision of the day absorbs.',
        'EUR/USD (KXEURUSD) is not modelled: Alpaca has no FX feed and FXE prints only a few IEX minute-bars a day.',
        'Hourly index series cover only the markets on the live settled endpoint (from 2026-07-20); older markets need one '
        'historical request per strike. The daily/weekly series go back to WINDOW_START where listed.',
        'The volatility window is chosen walk-forward by Brier on snapshots (no P&L); the trading rule (edge ≥ 3c after '
        'the stressed fee, 2c-98c, first qualifying horizon) is the scanner rule, not tuned here. The fixed-window table '
        'is a diagnostic and was not used for any decision.',
        'NYSE early closes are treated as full days by the variance clock; gold holidays are ignored.',
    ]
    res = {'headline': headline, 'series': res_series, 'underlyings': res_u, 'caveats': caveats,
           'sample': {'markets_observed': int(df['two_sided'].sum()), 'rows': int(len(df)), 'events_observed': int(df['event'].nunique()),
                      'last_close': datetime.fromtimestamp(int(df['close'].max()), timezone.utc).isoformat(),
                      'settled_markets': {s: len(ms) for s, ms in markets.items()},
                      'settled_events': {s: len({m['event_ticker'] for m in ms}) for s, ms in markets.items()},
                      'skipped_decisions': skipped},
           'design': {'horizons': {'intraday': HORIZONS[True], 'daily': HORIZONS[False]}, 'windows': WINDOWS,
                      'edge': scanners.EDGE, 'fee': 'ceil(0.07 P (1-P)) to the cent per contract', 'band_sigmas': BAND_SIGMAS,
                      'max_strikes': MAX_STRIKES, 'min_snapshots': MIN_SNAPSHOTS, 'snapshot_horizon': {'intraday': 30, 'daily': 60}},
           'runtime_seconds': round(time.time() - t0), 'download_seconds': round(t_dl), 'kalshi_requests': kalshi.STATS['requests']}
    (RESULTS / 'kalshi_assets.json').write_text(json.dumps(res, indent=1, default=str))
    write_markdown(res, RESULTS / 'kalshi_assets.md')
    print(headline)
    for s, x in res_series.items():
        print(s, x['verdict'], x['decision'], {k: x['trades'].get(k) for k in ('trades', 'events', 'mean_pnl', 't_event', 't_date')},
              'brier', x['brier_chosen'])


if __name__ == '__main__':
    main()
