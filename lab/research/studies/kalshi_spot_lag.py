"""Stale Kalshi quotes after a spot move: hourly 'above' ladders on BTC, ETH, the S&P 500 and the Nasdaq-100.

    python -m lab.research.studies.kalshi_spot_lag --fetch-only    # download the development inputs, compute nothing
    python -m lab.research.studies.kalshi_spot_lag --feasibility   # signal counts and quote ages; no settlement read
    python -m lab.research.studies.kalshi_spot_lag                 # the development window: the four trials
    python -m lab.research.studies.kalshi_spot_lag --holdout       # the one look, on or after the toml's look_after

Experiment ``lab/experiments/kalshi-hourly-spot-lag-post-cutoff.toml`` (row 79 re-registered 2026-11-21, #2958), the
rule of ``kalshi-hourly-spot-lag.toml`` (pre-registered 2026-11-13, #2630, amended on PR #2631; superseded, never run).
The toml's ``[fixed]`` table is the specification and every number below is read from it or restates it. Inputs
are production public data only (ADR 0026): Kalshi settled markets and 1-minute candles, Coinbase BTC-USD and
ETH-USD 1-minute bars (``xvenue_data``), Alpaca SPY and QQQ 1-minute IEX bars in regular hours (``kalshi_assets``).

Readings the toml leaves to this module, fixed here before any window was read:

* A one-minute return at a minute end s is ln(P(s) / P(s - 60)) with both bars present, so none spans a missing
  minute or, for SPY and QQQ (regular-hours bars only), the overnight close. sigma at t - m is the sample standard
  deviation (ddof 1) of the 60 returns ending at t - m, all 60 present; the m-minute move needs P(t) and P(t - m).
* A qualifying signal is a decision minute with |r| >= k sigma sqrt(m), a strike (the toml's ``strike`` rule at t)
  and a valid entry at t + 1 (the bought side's quote present, price with its 1c within 0.05..0.95). The first
  qualifying signal per event is the rule's trade, as a scanner that fires on the first one it can trade.
* Control: the first decision minute of the same event with |r_1| < 0.5 sigma_1, at least 5 minutes from the
  signal, with a strike and a valid entry on the trade's side at its own t + 1. "Its mean P&L beats the no-move
  control's" (the develop bar) is read as the matched mean trade-minus-control > 0 over trades with a control.
* Feasibility: a series' "dev signals at k = 2, m = 1" are its events with a qualifying signal (the trades that
  rule would make; settlement is not read). A series with fewer than ``MIN_FEASIBLE`` is dropped before any P&L.
* Capacity: floor(min(10% of the contracts traded in the market's candles ending in (e, e + 5 min], 100)), e the
  entry minute end; the bankroll pays the 1-contract stressed fee per contract.
* Bankroll: every trade of the rule in entry order across the pooled series; free cash is $10,000 plus settled
  P&L minus the capital (entry price + fee per contract) of trades not yet settled, released at the close time.
* Overlap with the closed taker family: a trade overlaps when its market ticker carried a ``crypto_fair`` or
  ``asset_fair`` shadow signal (the production desk's stored signals, ``/api/export?kind=signals``, analyst token);
  event-level overlap is reported beside it.
"""
from __future__ import annotations

import argparse
import csv
import io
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
from lab.predmarkets.event_match import stressed_fee
from lab.research import cash_hurdle, registry
from lab.research.studies import kalshi_assets as ka
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd
from lab.research.studies.kalshi_weather import cluster_t
from lab.scanners import engine as scanners

# The experiment the study runs: row 79 re-registered on a development window after Kalshi's 2026-09-16 historical
# cutoff (owner decision 2026-11-21, #2958). The first registration (never run, no trial) is superseded and refused, so
# one hypothesis never gets two holdout looks on overlapping forward data. The toml names its results stem (``study``)
# and its one look (``[fixed] look_after``, else LOOK_AFTER).
EXPERIMENT = 'kalshi-hourly-spot-lag-post-cutoff'
SUPERSEDED = {'kalshi-hourly-spot-lag': EXPERIMENT}
STUDY = 'kalshi_spot_lag'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = kalshi.CACHE.parent / 'spot_lag'
SERIES = {'KXBTCD': ('coinbase', 'BTC'), 'KXETHD': ('coinbase', 'ETH'), 'KXINXU': ('alpaca', 'SPY'),
          'KXNASDAQ100U': ('alpaca', 'QQQ')}
LADDER = ('greater', 'greater_or_equal')
DECISION_MIN = (10, 50)          # minutes to the scheduled close
SIGMA_N = 60                     # one-minute returns in sigma
QUOTE_AGE = 600                  # a standing quote is the latest candle within 10 minutes
MAX_SPREAD = 0.03
ENTRY_LAG = 1                    # minutes from signal to entry (one fast scanner cycle)
SPREAD_STRESS = 0.01
PRICE_BAND = (0.05, 0.95)
CONTROL_SIGMA, CONTROL_GAP = 0.5, 300
CAPACITY_SHARE, CAPACITY_MAX, CAPACITY_WINDOW = 0.10, 100, 300
BANKROLL = 10_000.0
CASH_SPREAD = 0.02
MIN_FEASIBLE = 100
LOOK_AFTER = '2027-01-20'
PAD = 3660                       # candles from close - 61 min: the earliest decision's 10-minute lookback and more
EPS = 1e-9
SIGNAL_EXPORT = 'https://example.com/api/export'
SHADOW_SCANNERS = ('crypto_fair', 'asset_fair')


def spec(name: str = EXPERIMENT, *, superseded_ok: bool = False) -> dict:
    """The run's configuration from its toml; a superseded registration is refused unless a test reads it to compare."""
    if name in SUPERSEDED and not superseded_ok:
        raise SystemExit(f'{name}: superseded by {SUPERSEDED[name]} (#2958); it never runs')
    exp = registry.Experiment.load(name)
    if list(exp.universe) != list(SERIES):
        raise SystemExit(f'{name}: universe {exp.universe} differs from the module series {list(SERIES)}')
    f = exp.fixed
    return {'experiment': name, 'study': exp.study or STUDY, 'look_after': str(f.get('look_after') or LOOK_AFTER),
            'dev': list(exp.dev), 'holdout': list(exp.holdout), 'k': [float(x) for x in exp.grid['k']],
            'm': [int(x) for x in exp.grid['m']], 'min_dev_trades': int(f['min_dev_trades']),
            'min_holdout_events': int(f['min_holdout_events'])}


def rules(cfg: dict) -> list[tuple[float, int]]:
    return [(k, m) for k in cfg['k'] for m in cfg['m']]


def _day_ts(d: str) -> int:
    return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp())


def window_bounds(window) -> tuple[int, int]:
    """[start, end) in UTC seconds of the event close times a window holds (its first and last UTC dates)."""
    return _day_ts(window[0]), _day_ts(window[1]) + 86400


# ---------------------------------------------------------------- Kalshi markets and candles

def series_markets(series: str, window) -> list[dict]:
    """Settled ladder markets of a series whose close falls in the window (live endpoint and historical)."""
    lo, hi = window_bounds(window)
    path = CACHE / 'markets' / f'{series}_{window[0]}_{window[1]}.json'
    if path.exists():
        return json.loads(path.read_text())
    seen: dict[str, dict] = {}
    for ep, params, stop in (('/markets', {'series_ticker': series, 'status': 'settled', 'min_close_ts': lo,
                                           'max_close_ts': hi}, None),
                             ('/historical/markets', {'series_ticker': series}, lo)):
        for m in kalshi._page(ep, params, stop_before_close_ts=stop):
            if (m.get('result') in ('yes', 'no') and m.get('strike_type') in LADDER and m.get('close_time')
                    and m.get('floor_strike') is not None and lo <= kalshi._ts(m['close_time']) < hi):
                seen.setdefault(m['ticker'], {k: m.get(k) for k in ('ticker', 'event_ticker', 'strike_type',
                                                                      'floor_strike', 'result', 'close_time', 'open_time')})
    out = sorted(seen.values(), key=lambda m: (m['close_time'], m['ticker']))
    if hi <= time.time():  # a window still open is never cached
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, separators=(',', ':')))
    return out


def event_candles(series: str, event: str, tickers: list[str], start_ts: int, end_ts: int) -> dict[str, list[dict]]:
    """1-minute candles of one event's ladder over [start_ts, end_ts], cached per event. The batch endpoint serves
    markets on both sides of the historical cutoff; a ticker it omits is read one by one (a 404 is no history)."""
    path = CACHE / 'candles' / series / f'{event}.json'
    out = json.loads(path.read_text()) if path.exists() else {}
    missing = [t for t in sorted(tickers) if t not in out]
    if not missing:
        return out
    params = {'start_ts': start_ts, 'end_ts': end_ts, 'period_interval': 1}
    chunk = max(1, min(100, 9000 // ((end_ts - start_ts) // 60 + 2)))
    for i in range(0, len(missing), chunk):
        d = kalshi.get('/markets/candlesticks', dict(params, market_tickers=','.join(missing[i:i + chunk])))
        for m in d.get('markets') or []:
            out[m['market_ticker']] = [kalshi._slim_candle(c) for c in m.get('candlesticks') or []]
    for t in missing:
        if t not in out:
            try:
                d = kalshi.get(f'/historical/markets/{urllib.parse.quote(t, safe="")}/candlesticks', params)
                out[t] = [kalshi._slim_candle(c) for c in d.get('candlesticks') or []]
            except RuntimeError as e:
                if '404' not in str(e):
                    raise
                out[t] = []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, separators=(',', ':')))
    return out


def by_event(markets: list[dict]) -> dict[str, list[dict]]:
    out = defaultdict(list)
    for m in markets:
        out[m['event_ticker']].append(m)
    return {e: sorted(ms, key=lambda m: (float(m['floor_strike']), m['ticker'])) for e, ms in out.items()}


def fetch_all(markets: dict[str, list[dict]], workers: int = 4) -> dict[tuple[str, str], dict]:
    jobs = [(s, e, ms) for s, evs in markets.items() for e, ms in by_event(evs).items()]

    def one(job):
        s, e, ms = job
        close = kalshi._ts(ms[0]['close_time'])
        last = close - DECISION_MIN[0] * 60
        tickers = [m['ticker'] for m in ms if not m.get('open_time') or kalshi._ts(m['open_time']) <= last]
        try:
            return (s, e), event_candles(s, e, tickers, close - PAD, close)
        except Exception as ex:  # noqa: BLE001 - recorded, the event is skipped
            print(f'  candles failed {e}: {ex}', flush=True)
            return (s, e), None

    out, t0 = {}, time.time()
    with ThreadPoolExecutor(workers) as pool:
        for i, (key, c) in enumerate(pool.map(one, jobs)):
            out[key] = c
            if (i + 1) % 250 == 0:
                print(f'  candles {i + 1}/{len(jobs)} events, {kalshi.STATS} {time.time() - t0:.0f}s', flush=True)
    return out


# ---------------------------------------------------------------- the underlying

class Tape:
    """One-minute closes on a minute grid keyed by the bar's end (start + 60 s): the close 'at t' is the bar that
    starts at t - 60 and ends at t (the toml's ``timestamps``). Missing minutes stay missing."""

    def __init__(self, closes: pd.Series, session: str | None = None):
        closes = closes.dropna().sort_index()
        start = (closes.index.as_unit('ns').asi8 // 10**9).astype(np.int64)
        keep = np.ones(len(start), bool)
        if session == 'equity':  # regular US hours only: IEX also prints some extended-hours bars
            keep = np.array([scanners.clock_open('equity', datetime.fromtimestamp(int(s), timezone.utc)) for s in start],
                            bool)
        end_min = (start[keep] + 60) // 60
        vals = closes.to_numpy(float)[keep]
        self.lo = int(end_min.min()) if len(end_min) else 0
        n = int(end_min.max()) - self.lo + 1 if len(end_min) else 0
        self.p = np.full(n, np.nan)
        self.p[end_min - self.lo] = vals
        self.r1 = np.full(n, np.nan)
        if n > 1:
            self.r1[1:] = np.log(self.p[1:] / self.p[:-1])
        self.sd = pd.Series(self.r1).rolling(SIGMA_N, min_periods=SIGMA_N).std(ddof=1).to_numpy()

    def _at(self, arr: np.ndarray, idx: np.ndarray) -> np.ndarray:
        ok = (idx >= 0) & (idx < len(arr))
        out = np.full(idx.shape, np.nan)
        out[ok] = arr[idx[ok]]
        return out

    def price(self, ts) -> np.ndarray:
        return self._at(self.p, np.asarray(ts, np.int64) // 60 - self.lo)

    def move(self, ts, m: int) -> tuple[np.ndarray, np.ndarray]:
        """(the m-minute log return over (t - m, t], sigma of the 60 one-minute returns ending at t - m)."""
        i = np.asarray(ts, np.int64) // 60 - self.lo
        r = np.log(self._at(self.p, i) / self._at(self.p, i - m))
        return r, self._at(self.sd, i - m)


def coinbase_tape(coin: str, window) -> Tape:
    first = (pd.Timestamp(window[0]) - pd.Timedelta(days=1)).date().isoformat()
    end = (pd.Timestamp(window[1]) + pd.Timedelta(days=1)).date().isoformat()
    bars = xd.minutes('coinbase', coin, 'spot', first, end)['close']
    return Tape(bars[bars.index < pd.Timestamp(end)])


def alpaca_tape(symbol: str, window) -> Tape:
    first = (pd.Timestamp(window[0]) - pd.Timedelta(days=5)).date()
    months, d = [], first.replace(day=1)
    while d <= date.fromisoformat(window[1]):
        months.append(d.strftime('%Y-%m'))
        d = (d + timedelta(days=32)).replace(day=1)
    s = pd.concat([ka._alpaca_month(symbol, mo) for mo in months]).sort_index()
    s = s[~s.index.duplicated(keep='last')]
    idx = s.index.tz_convert('UTC') if s.index.tz is not None else s.index.tz_localize('UTC')
    s.index = idx
    end = pd.Timestamp(window[1], tz='UTC') + pd.Timedelta(days=1)
    return Tape(s[s.index < end], session='equity')


def tapes(window, series=SERIES) -> dict[str, Tape]:
    out = {}
    for s, (src, sym) in series.items():
        if sym not in out:
            out[sym] = coinbase_tape(sym, window) if src == 'coinbase' else alpaca_tape(sym, window)
    return out


# ---------------------------------------------------------------- Kalshi quotes on a minute grid

def quote_grid(markets: list[dict], candles: dict[str, list[dict]], grid: np.ndarray) -> dict[str, np.ndarray]:
    """bid, ask, age (seconds) of each market's standing quote at each minute end of ``grid``: the latest candle
    ending at or before it within QUOTE_AGE (Kalshi writes a candle when the book or a trade changes), none before
    the market lists; ``vol``: contracts traded in the candle ending exactly at each minute end."""
    M, T = len(markets), len(grid)
    bid, ask, age, vol = np.full((M, T), np.nan), np.full((M, T), np.nan), np.full((M, T), np.nan), np.zeros((M, T))
    for i, m in enumerate(markets):
        cs = sorted(candles.get(m['ticker']) or [], key=lambda c: c['t'])
        if not cs:
            continue
        ct = np.array([c['t'] for c in cs], np.int64)
        cb = np.array([np.nan if c.get('bid') is None else c['bid'] for c in cs], float)
        ca = np.array([np.nan if c.get('ask') is None else c['ask'] for c in cs], float)
        j = np.searchsorted(ct, grid, side='right') - 1
        a = np.where(j >= 0, grid - ct[np.maximum(j, 0)], np.inf)
        ok = (j >= 0) & (a <= QUOTE_AGE)
        if m.get('open_time'):
            ok &= grid >= kalshi._ts(m['open_time'])
        bid[i, ok], ask[i, ok], age[i, ok] = cb[j[ok]], ca[j[ok]], a[ok]
        pos = np.searchsorted(grid, ct)
        hit = (pos < T) & (grid[np.minimum(pos, T - 1)] == ct)
        np.add.at(vol[i], pos[hit], np.array([c.get('vol') or 0.0 for c in cs], float)[hit])
    return {'bid': bid, 'ask': ask, 'age': age, 'vol': vol}


def select_strike(bid: np.ndarray, ask: np.ndarray) -> np.ndarray:
    """Per column, the row (ladder sorted by strike, ascending) whose quote is two-sided with spread <= 3c and mid
    closest to 0.50; a tie goes to the lower strike; -1 where none qualifies."""
    with np.errstate(invalid='ignore'):
        two = (bid > 0) & (ask > bid) & (ask < 1) & (ask - bid <= MAX_SPREAD + EPS)
        dist = np.where(two, np.round(np.abs((bid + ask) / 2 - 0.5), 6), np.inf)
    sel = np.argmin(dist, axis=0)
    return np.where(np.isfinite(dist[sel, np.arange(dist.shape[1])]), sel, -1)


def event_rows(series: str, event: str, markets: list[dict], candles: dict, tape: Tape) -> list[dict]:
    """One row per decision minute t of one event: the underlying's moves and sigmas at t, the strike chosen at t,
    and that strike's standing quote, quote age and following 5-minute volume at t, t + 1 and t + 2 minutes."""
    close = kalshi._ts(markets[0]['close_time'])
    grid = np.arange(close - PAD, close + 1, 60, dtype=np.int64)
    dec = np.arange(close - DECISION_MIN[1] * 60, close - DECISION_MIN[0] * 60 + 1, 60, dtype=np.int64)
    col = ((dec - grid[0]) // 60).astype(int)
    q = quote_grid(markets, candles, grid)
    sel = select_strike(q['bid'][:, col], q['ask'][:, col])
    moves = {m: tape.move(dec, m) for m in (1, 3)}
    day = datetime.fromtimestamp(close, timezone.utc).date().isoformat()
    rows = []
    for n, t in enumerate(dec):
        row = {'series': series, 'event': event, 'close': close, 'date': day, 't': int(t),
               'r1': moves[1][0][n], 's1': moves[1][1][n], 'r3': moves[3][0][n], 's3': moves[3][1][n],
               'ticker': None, 'strike': np.nan}
        i = int(sel[n])
        if i >= 0:
            row['ticker'], row['strike'] = markets[i]['ticker'], float(markets[i]['floor_strike'])
            for o in (0, 1, 2):
                c = col[n] + o
                row |= {f'bid{o}': q['bid'][i, c], f'ask{o}': q['ask'][i, c], f'age{o}': q['age'][i, c],
                        f'vol{o}': float(q['vol'][i, c + 1:c + 1 + CAPACITY_WINDOW // 60].sum())}
        rows.append(row)
    return rows


def observations(markets: dict[str, list[dict]], candles: dict, tps: dict[str, Tape]) -> tuple[pd.DataFrame, dict]:
    rows, skipped = [], defaultdict(int)
    for s, evs in markets.items():
        tape = tps[SERIES[s][1]]
        for e, ms in by_event(evs).items():
            c = candles.get((s, e))
            if c is None:
                skipped['candle_error'] += 1
                continue
            rows += event_rows(s, e, ms, c, tape)
    df = pd.DataFrame(rows)
    for o in (0, 1, 2):
        for f in ('bid', 'ask', 'age', 'vol'):
            if f'{f}{o}' not in df:
                df[f'{f}{o}'] = np.nan
    return df, dict(skipped)


def results_map(markets: dict[str, list[dict]]) -> dict[str, float]:
    return {m['ticker']: 1.0 if m['result'] == 'yes' else 0.0 for ms in markets.values() for m in ms}


# ---------------------------------------------------------------- rules

def _entry(df: pd.DataFrame, yes: np.ndarray, offset: int, spread: float, fresh_only: bool) -> tuple[np.ndarray, np.ndarray]:
    """(price with its stress, valid) of buying the side at the standing quote ``offset`` minutes after t."""
    ask, bid = df[f'ask{offset}'].to_numpy(float), df[f'bid{offset}'].to_numpy(float)
    with np.errstate(invalid='ignore'):
        price = np.where(yes, ask + spread, 1 - bid + spread)
        ok = np.where(yes, ask > 0, bid > 0) & np.isfinite(price)
        ok &= (price >= PRICE_BAND[0] - EPS) & (price <= PRICE_BAND[1] + EPS)
        if fresh_only:
            ok &= df[f'age{offset}'].to_numpy(float) == 0
    return np.round(price, 6), ok


def signals(df: pd.DataFrame, k: float, m: int, offset: int = ENTRY_LAG, spread: float = SPREAD_STRESS,
            fresh_only: bool = False) -> pd.DataFrame:
    """Qualifying signal minutes of rule (k, m): |r| >= k sigma sqrt(m), a strike and a valid entry."""
    r, s = df[f'r{m}'].to_numpy(float), df[f's{m}'].to_numpy(float)
    with np.errstate(invalid='ignore'):
        fire = np.isfinite(r) & np.isfinite(s) & (s > 0) & (np.abs(r) >= k * s * math.sqrt(m)) & df['ticker'].notna().to_numpy()
    yes = r > 0
    price, ok = _entry(df, yes, offset, spread, fresh_only)
    out = df[fire & ok].copy()
    out['side'] = np.where(yes[fire & ok], 'yes', 'no')
    out['price'] = price[fire & ok]
    out['entry_age'] = out[f'age{offset}']
    out['entry_vol'] = out[f'vol{offset}']
    out['entry_t'] = out['t'] + 60 * offset
    return out


def first_per_event(sig: pd.DataFrame) -> pd.DataFrame:
    return sig.sort_values(['event', 't']).drop_duplicates('event', keep='first').reset_index(drop=True)


def price_trades(tr: pd.DataFrame, results: dict[str, float]) -> pd.DataFrame:
    tr = tr.copy()
    y = tr['ticker'].map(results).astype(float)
    tr['won'] = np.where(tr['side'] == 'yes', y, 1 - y)
    tr['fee'] = [stressed_fee(p) for p in tr['price']]
    tr['pnl'] = tr['won'] - tr['price'] - tr['fee']
    return tr


def controls(df: pd.DataFrame, tr: pd.DataFrame, offset: int = ENTRY_LAG, spread: float = SPREAD_STRESS) -> pd.DataFrame:
    """Each trade's control: the first decision minute of its event with |r_1| < 0.5 sigma_1 at least CONTROL_GAP
    from the signal, the strike rule at that minute and the trade's side bought at its own t + offset."""
    if tr.empty:
        return pd.DataFrame(columns=['event', 'ticker', 'side', 'price', 't'])
    r, s = df['r1'].to_numpy(float), df['s1'].to_numpy(float)
    with np.errstate(invalid='ignore'):
        calm = np.isfinite(r) & np.isfinite(s) & (s > 0) & (np.abs(r) < CONTROL_SIGMA * s) & df['ticker'].notna().to_numpy()
    cand = df[calm]
    cand = cand.merge(tr[['event', 't', 'side']].rename(columns={'t': 't_signal'}), on='event')
    cand = cand[(cand['t'] - cand['t_signal']).abs() >= CONTROL_GAP]
    if cand.empty:
        return pd.DataFrame(columns=['event', 'ticker', 'side', 'price', 't'])
    price, ok = _entry(cand, (cand['side'] == 'yes').to_numpy(), offset, spread, False)
    cand = cand.assign(price=price)[ok]
    return cand.sort_values(['event', 't']).drop_duplicates('event', keep='first').reset_index(drop=True)


def capacity(tr: pd.DataFrame) -> np.ndarray:
    return np.floor(np.minimum(CAPACITY_SHARE * tr['entry_vol'].fillna(0).to_numpy(float), CAPACITY_MAX))


def bankroll(tr: pd.DataFrame, window) -> dict:
    """Capacity-sized trades on BANKROLL in entry order, each limited by free cash; capital is locked from entry to
    the close. Return = net P&L / BANKROLL, annualized by the window's calendar days."""
    days = (date.fromisoformat(window[1]) - date.fromisoformat(window[0])).days + 1
    if tr.empty:
        return {'trades_sized': 0, 'net_usd': 0.0, 'return': 0.0, 'return_ann': 0.0, 'days': days}
    tr = tr.assign(size=capacity(tr)).sort_values(['entry_t', 'event'])
    cash, open_, net, sized, contracts, peak = BANKROLL, [], 0.0, 0, 0, 0.0
    for r in tr.itertuples():
        cash += sum(cap + pnl for close, cap, pnl in open_ if close <= r.entry_t)   # settled: the payout comes back
        open_ = [o for o in open_ if o[0] > r.entry_t]
        unit = r.price + r.fee
        n = int(min(r.size, math.floor(cash / unit + EPS))) if unit > 0 else 0
        if n <= 0:
            continue
        cash -= n * unit
        open_.append((r.close, n * unit, n * r.pnl))
        net += n * r.pnl
        sized += 1
        contracts += n
        peak = max(peak, sum(o[1] for o in open_))
    ret = net / BANKROLL
    return {'trades_sized': sized, 'contracts': int(contracts), 'net_usd': xc.r(net, 2), 'return': xc.r(ret, 5),
            'return_ann': xc.r(ret * 365 / days, 5), 'days': days, 'peak_locked_usd': xc.r(peak, 2),
            'median_size': xc.r(float(np.median(tr['size'])), 1), 'zero_capacity_share': xc.r(float((tr['size'] == 0).mean()), 3)}


def _t(x) -> float | None:
    return xc.r(x, 2) if x is not None and math.isfinite(x) else None


def trade_stats(tr: pd.DataFrame) -> dict:
    if tr.empty:
        return {'trades': 0, 'events': 0, 'days': 0}
    return {'trades': int(len(tr)), 'events': int(tr['event'].nunique()), 'days': int(tr['date'].nunique()),
            'mean_pnl': xc.r(float(tr['pnl'].mean())), 't_event': _t(cluster_t(tr['pnl'], tr['event'])),
            't_date': _t(cluster_t(tr['pnl'], tr['date'])), 'hit_rate': xc.r(float(tr['won'].mean()), 3),
            'mean_price': xc.r(float(tr['price'].mean())), 'mean_fee': xc.r(float(tr['fee'].mean())),
            'yes_share': xc.r(float((tr['side'] == 'yes').mean()), 3)}


def control_stats(tr: pd.DataFrame, ctl: pd.DataFrame) -> dict:
    if tr.empty or ctl.empty:
        return {'matched': 0}
    pair = tr[['event', 'date', 'pnl']].merge(ctl[['event', 'pnl']].rename(columns={'pnl': 'pnl_control'}), on='event')
    if pair.empty:
        return {'matched': 0}
    diff = pair['pnl'] - pair['pnl_control']
    return {'matched': int(len(pair)), 'trade_mean': xc.r(float(pair['pnl'].mean())),
            'control_mean': xc.r(float(pair['pnl_control'].mean())), 'diff_mean': xc.r(float(diff.mean())),
            'diff_t_event': _t(cluster_t(diff, pair['event'])), 'diff_t_date': _t(cluster_t(diff, pair['date']))}


def rule_run(df: pd.DataFrame, results: dict, k: float, m: int, window, offset: int = ENTRY_LAG,
             spread: float = SPREAD_STRESS, fresh_only: bool = False, with_control: bool = True) -> tuple[dict, pd.DataFrame]:
    tr = first_per_event(signals(df, k, m, offset, spread, fresh_only))
    tr = price_trades(tr, results) if len(tr) else tr.assign(won=[], fee=[], pnl=[])
    out = {'k': k, 'm': m, **trade_stats(tr)}
    if len(tr):
        out['by_series'] = {s: trade_stats(g) for s, g in tr.groupby('series')}
    if with_control:
        ctl = controls(df, tr, offset, spread)
        ctl = price_trades(ctl, results) if len(ctl) else ctl
        out['control'] = control_stats(tr, ctl)
        out['bankroll'] = bankroll(tr, window)
    return out, tr


def select(grid: list[dict], min_trades: int) -> dict | None:
    ok = [g for g in grid if g['trades'] >= min_trades and g.get('t_event') is not None]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def develop_bar(sel: dict | None, min_trades: int) -> tuple[bool, str]:
    if sel is None:
        return False, f'no rule reached {min_trades} development trades'
    c = sel.get('control') or {}
    misses = []
    if not (sel.get('mean_pnl') or 0) > 0:
        misses.append(f"net {100 * (sel.get('mean_pnl') or 0):+.2f}c per contract is not > 0")
    if not (sel.get('t_event') or 0) >= 2:
        misses.append(f"event-clustered t {sel.get('t_event')} < 2")
    if not (c.get('matched') and (c.get('diff_mean') or 0) > 0):
        misses.append(f"trade minus control {c.get('diff_mean')} is not > 0")
    return (not misses), '; '.join(misses)


def holdout_verdict(h: dict, cash: float | None, min_events: int) -> tuple[str, str]:
    """The pre-registered bar on the holdout; every clause must hold."""
    c, b = h.get('control') or {}, h.get('bankroll') or {}
    if h.get('events', 0) < min_events:
        return 'inconclusive', f"the selected rule traded {h.get('events', 0)} holdout events (needs {min_events})"
    bar = None if cash is None else cash + CASH_SPREAD
    ok = ((h.get('mean_pnl') or 0) > 0 and (h.get('t_event') or 0) >= 2 and (h.get('t_date') or 0) >= 2
          and (c.get('diff_mean') or 0) > 0 and (c.get('diff_t_event') or 0) >= 2
          and bar is not None and (b.get('return_ann') if b.get('return_ann') is not None else -1) >= bar)
    if ok:
        return 'edge', 'the selected rule clears every holdout clause: net > 0, event and date t >= 2, beats its control, the cash bar'
    return 'no edge', 'the selected rule misses at least one holdout clause after the stressed fee and 1c'


# ---------------------------------------------------------------- feasibility (no settlement read)

def feasibility(df: pd.DataFrame, cfg: dict) -> dict:
    out = {}
    for s in SERIES:
        g = df[df['series'] == s]
        if g.empty:
            out[s] = {'events': 0, 'signals_k2_m1': 0, 'dropped': True}
            continue
        has = g['r1'].notna() & g['s1'].notna()
        sig = signals(g, 2.0, 1)
        first = first_per_event(sig)
        days = int(g.loc[has, 'date'].nunique())
        age = sig['entry_age']
        per_rule = {}
        for k, m in rules(cfg):
            x = signals(g, k, m)
            per_rule[f'k{k:g}_m{m}'] = {'signal_minutes': int(len(x)), 'events': int(x['event'].nunique())}
        out[s] = {'events': int(g['event'].nunique()), 'decision_minutes': int(len(g)),
                  'minutes_with_sigma': int(has.sum()), 'minutes_with_strike': int(g['ticker'].notna().sum()),
                  'days_with_decisions': days, 'signal_minutes_k2_m1': int(len(sig)), 'signals_k2_m1': int(len(first)),
                  'signals_per_day': xc.r(len(first) / days, 2) if days else None,
                  'signal_minutes_per_day': xc.r(len(sig) / days, 2) if days else None,
                  'entry_quote_age_s': {'median': xc.r(float(age.median()), 1) if len(age) else None,
                                        'p90': xc.r(float(age.quantile(0.9)), 1) if len(age) else None,
                                        'fresh_share': xc.r(float((age == 0).mean()), 3) if len(age) else None},
                  'by_rule': per_rule, 'dropped': len(first) < MIN_FEASIBLE}
    return out


# ---------------------------------------------------------------- overlap with the closed taker family

def shadow_markets(window) -> tuple[set[str] | None, str | None]:
    """Tickers that carried a crypto_fair or asset_fair shadow signal, from the production desk's stored signals
    (resolved in the window, plus two days), cached; (None, reason) when they cannot be read."""
    path = CACHE / 'shadow' / f'{window[0]}_{window[1]}.json'
    if path.exists():
        return set(json.loads(path.read_text())), None
    tf = Path(os.environ.get('DESK_ANALYST_TOKEN_FILE', Path.home() / '.config' / 'desk' / 'analyst_token'))
    token = os.environ.get('DESK_ANALYST_TOKEN') or (tf.read_text(encoding='utf-8-sig').strip() if tf.exists() else '')
    if not token:
        return None, 'no analyst token'
    csv.field_size_limit(10**8)
    out, d, last = set(), date.fromisoformat(window[0]), date.fromisoformat(window[1]) + timedelta(days=3)
    try:
        while d < last:
            q = urllib.parse.urlencode({'kind': 'signals', 'since': d.isoformat(), 'until': (d + timedelta(days=2)).isoformat()})
            req = urllib.request.Request(f'{SIGNAL_EXPORT}?{q}', headers={'Authorization': 'Bearer ' + token,
                                                                         'User-Agent': 'research-desk/lab'})
            with urllib.request.urlopen(req, timeout=120) as r:
                body = r.read().decode('utf-8-sig')
            out |= {x['market'] for x in csv.DictReader(io.StringIO(body)) if x.get('scanner') in SHADOW_SCANNERS}
            d += timedelta(days=2)
    except (OSError, ValueError) as e:
        return None, f'signal export: {type(e).__name__}'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(out)))
    return out, None


def overlap(tr: pd.DataFrame, shadow: set[str] | None, reason: str | None) -> dict:
    if shadow is None:
        return {'available': False, 'reason': reason}
    if tr.empty:
        return {'available': True, 'trades': 0}
    events = {t.rsplit('-', 1)[0] for t in shadow}
    hit, ev = tr['ticker'].isin(shadow), tr['event'].isin(events)
    part = lambda g: {'trades': int(len(g)), 'mean_pnl': xc.r(float(g['pnl'].mean())) if len(g) else None}
    return {'available': True, 'shadow_markets': len(shadow), 'share_market': xc.r(float(hit.mean()), 3),
            'share_event': xc.r(float(ev.mean()), 3), 'market_overlap': part(tr[hit]), 'no_market_overlap': part(tr[~hit]),
            'event_overlap': part(tr[ev]), 'no_event_overlap': part(tr[~ev])}


# ---------------------------------------------------------------- run

def load(window, series=SERIES, workers: int = 4) -> tuple[dict, dict, dict]:
    markets = {s: series_markets(s, window) for s in series}
    print({s: (len(ms), len({m['event_ticker'] for m in ms})) for s, ms in markets.items()}, flush=True)
    tps = tapes(window, series)
    candles = fetch_all(markets, workers)
    return markets, tps, candles


def build(window, series=SERIES, workers: int = 4) -> tuple[pd.DataFrame, dict, dict]:
    markets, tps, candles = load(window, series, workers)
    df, skipped = observations(markets, candles, tps)
    sample = {'window': list(window), 'skipped': skipped, 'events': int(df['event'].nunique()) if len(df) else 0,
              'markets': {s: len(ms) for s, ms in markets.items()},
              'events_by_series': {s: len({m['event_ticker'] for m in ms}) for s, ms in markets.items()},
              'decision_minutes': int(len(df))}
    return df, markets, sample


def develop(cfg: dict, workers: int = 4) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    df, markets, sample = build(cfg['dev'], workers=workers)
    feas = feasibility(df, cfg)                                   # before any settlement is read
    kept = [s for s in SERIES if not feas[s]['dropped']]
    df = df[df['series'].isin(kept)]
    results = results_map({s: markets[s] for s in kept})
    grid, trades = [], {}
    for k, m in rules(cfg):
        st, tr = rule_run(df, results, k, m, cfg['dev'])
        grid.append(st)
        trades[(k, m)] = tr
    registry.append_trials([{'experiment': cfg['experiment'], 'at': at, 'kind': 'kalshi_study', 'config': {'k': g['k'], 'm': g['m']},
                             'start': cfg['dev'][0], 'end': cfg['dev'][1], 'series': kept, 'trades': g['trades'],
                             'events': g['events'], 'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'),
                             't_date': g.get('t_date'), 'hit_rate': g.get('hit_rate'),
                             'control_diff': (g.get('control') or {}).get('diff_mean'),
                             'control_t': (g.get('control') or {}).get('diff_t_event'),
                             'return_ann': (g.get('bankroll') or {}).get('return_ann')} for g in grid],
                           registry.input_fingerprint({'observations': df, 'results': results}), provenance, path=TRIALS)
    sel = select(grid, cfg['min_dev_trades'])
    passed, misses = develop_bar(sel, cfg['min_dev_trades'])
    secondary = {}
    for k, m in rules(cfg):
        secondary[f'k{k:g}_m{m}'] = {
            'entry_t0': rule_run(df, results, k, m, cfg['dev'], offset=0, with_control=False)[0],
            'entry_t2': rule_run(df, results, k, m, cfg['dev'], offset=2, with_control=False)[0],
            'fresh_t1_only': rule_run(df, results, k, m, cfg['dev'], fresh_only=True, with_control=False)[0],
            'no_1c': rule_run(df, results, k, m, cfg['dev'], spread=0.0, with_control=False)[0]}
    shadow, why = shadow_markets(cfg['dev'])
    over = {f'k{k:g}_m{m}': overlap(trades[(k, m)], shadow, why) for k, m in rules(cfg)}
    cash, cash_err = None, None
    try:
        cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['dev'])
    except Exception as e:  # noqa: BLE001 - report-only on develop
        cash_err = f'{type(e).__name__}: {e}'[:200]
    if sel is None or not passed:
        verdict, reason = 'no edge', (f'FAIL on the development window, holdout not looked at: {misses}.')
    else:
        verdict, reason = None, ('Development bar met; the holdout is pinned forward '
                                 f"({cfg['holdout'][0]}..{cfg['holdout'][1]}) and is read once on or after {cfg['look_after']} "
                                 'after a research-review.')
    if sel is not None:
        reason += (f" Dev-selected rule k = {sel['k']:g}, m = {sel['m']}: {sel['trades']} trades / {sel['events']} events, "
                   f"{100 * sel['mean_pnl']:+.2f}c per contract, event t {sel['t_event']}, date t {sel['t_date']}, "
                   f"trade minus control {(sel.get('control') or {}).get('diff_mean')}.")
    res = {'experiment': cfg['experiment'], 'study': cfg['study'], 'developed_at': at, 'sample': {'dev': sample},
           'feasibility': {'series': feas, 'kept': kept, 'min_signals': MIN_FEASIBLE},
           'rules': {'grid': grid, 'selected': None if sel is None else {'k': sel['k'], 'm': sel['m']},
                     'selected_dev': sel, 'min_dev_trades': cfg['min_dev_trades'], 'develop_bar_met': passed},
           'secondary': secondary, 'overlap': over,
           'dev_cash': {'tbill_mean': cash, 'reason': cash_err, 'bar': None if cash is None else cash + CASH_SPREAD},
           'summary': {'verdict_reason': reason, 'bar': 'develop: the selected rule (highest event-clustered t with >= '
                       f"{cfg['min_dev_trades']} trades) nets > 0 per contract after the stressed fee and 1c, event t >= 2, "
                       'and beats its no-move control'},
           'holdout': None, 'caveats': CAVEATS}
    if verdict:
        res['verdict'] = verdict
    return res


def holdout(res: dict, cfg: dict, force: bool, workers: int = 4) -> dict:
    name, look = cfg['experiment'], cfg['look_after']
    if datetime.now(timezone.utc).date() < date.fromisoformat(look):
        raise SystemExit(f'{name}: the one look is on or after {look}')
    sel = (res.get('rules') or {}).get('selected')
    if not sel or not res['rules'].get('develop_bar_met'):
        raise SystemExit(f'{name}: no rule met the development bar; the holdout is not read')
    if res.get('holdout') and not force:
        raise SystemExit(f"{name}: the holdout was read on {res['holdout']['at']}; --force records a contaminated re-run")
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    kept = res['feasibility']['kept']
    df, markets, sample = build(cfg['holdout'], {s: SERIES[s] for s in kept}, workers)
    hold, tr = rule_run(df, results_map(markets), sel['k'], sel['m'], cfg['holdout'])
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = holdout_verdict(hold, cash, cfg['min_holdout_events'])
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD, 'cash_reason': cash_err,
                      'review': os.environ.get('HOLDOUT_REVIEW')}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


CAVEATS = [
    'Quotes are 1-minute candle closes (top of book, no size); a 1-contract fill at the quoted touch plus 1c is assumed. '
    'Capacity is read from traded volume in the 5 minutes after entry, because candles carry no depth.',
    'Index ladders settle on the S&P 500 and Nasdaq-100 index values; the move is measured on SPY and QQQ IEX bars, '
    'which print only IEX trades, so a missing IEX minute removes the decisions whose 60-return window it touches.',
    'Crypto ladders settle on CF Benchmarks RTI averages; the move is the Coinbase close.',
    'The live crypto_fair and asset_fair shadows recorded signals on these series through 2026-11-12, so the holdout is '
    'pinned forward (2026-11-16..2027-01-15); the overlap table shows how many dev trades shared a market with them.',
]


def _c(x, nd=2) -> str:
    return '-' if x is None else f'{100 * x:+.{nd}f}'


def write_markdown(res: dict, path: Path) -> None:
    d = res['sample']['dev']
    lines = ['# Stale Kalshi quotes after a spot move (hourly above ladders, BTC, ETH, S&P 500, Nasdaq-100)', '',
             f"**{res['summary']['verdict_reason']}**", '',
             f"Experiment `{res['experiment']}`. Development window {d['window'][0]}..{d['window'][1]} (event close, UTC date): "
             f"{d['events']:,} events, {d['decision_minutes']:,} decision minutes. Costs: the bought side's quote one "
             'minute after the signal plus 1c, and the taker fee ceil(0.07·P·(1−P)) per contract.', '',
             '## Feasibility (no settlement read; a series under '
             f"{res['feasibility']['min_signals']} signals at k = 2, m = 1 is dropped)", '',
             '| series | events | days | signals (events) k2 m1 | per day | signal minutes per day | entry quote age median / p90 s | fresh at t+1 | kept |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---|']
    for s, f in res['feasibility']['series'].items():
        a = f.get('entry_quote_age_s') or {}
        lines.append(f"| {s} | {f.get('events', 0)} | {f.get('days_with_decisions', 0)} | {f.get('signals_k2_m1', 0)} | "
                     f"{f.get('signals_per_day')} | {f.get('signal_minutes_per_day')} | {a.get('median')} / {a.get('p90')} | "
                     f"{a.get('fresh_share')} | {'no' if f.get('dropped') else 'yes'} |")
    lines += ['', '## The four rules on the development window (every row is a trial)', '',
              '| k | m | trades | events | days | net ¢/contract | t (event) | t (date) | hit | price | trade − control ¢ (t, n) | bankroll ann. |',
              '|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for g in res['rules']['grid']:
        c, b = g.get('control') or {}, g.get('bankroll') or {}
        ann = '-' if b.get('return_ann') is None else f"{b['return_ann']:+.2%}"
        lines.append(f"| {g['k']:g} | {g['m']} | {g['trades']} | {g['events']} | {g.get('days', 0)} | {_c(g.get('mean_pnl'))} | "
                     f"{g.get('t_event')} | {g.get('t_date')} | {g.get('hit_rate')} | {g.get('mean_price')} | "
                     f"{_c(c.get('diff_mean'))} ({c.get('diff_t_event')}, {c.get('matched', 0)}) | "
                     f'{ann} |')
    cash = res.get('dev_cash') or {}
    lines += ['', f"Mean 13-week T-bill over the development window: {cash.get('tbill_mean')} (cash bar + 2%/yr: "
              f"{cash.get('bar')}); report only, the bar applies on the holdout.", '',
              '## Per series (development, every rule)', '', '| k | m | series | trades | net ¢/contract | t (event) |',
              '|---:|---:|---|---:|---:|---:|']
    for g in res['rules']['grid']:
        for s, x in (g.get('by_series') or {}).items():
            lines.append(f"| {g['k']:g} | {g['m']} | {s} | {x['trades']} | {_c(x.get('mean_pnl'))} | {x.get('t_event')} |")
    lines += ['', '## Secondary (not trials)', '',
              '| rule | entry at t | entry at t+2 | fresh t+1 quote only | without the 1c |', '|---|---|---|---|---|']
    for name, x in res['secondary'].items():
        cell = lambda y: f"{y['trades']} tr, {_c(y.get('mean_pnl'))}¢, t {y.get('t_event')}"
        lines.append(f"| {name} | {cell(x['entry_t0'])} | {cell(x['entry_t2'])} | {cell(x['fresh_t1_only'])} | {cell(x['no_1c'])} |")
    lines += ['', '## Overlap with the crypto_fair and asset_fair shadow signals', '',
              '| rule | share of trades on a shadow market | net ¢ there | net ¢ elsewhere | share on a shadow event |',
              '|---|---:|---:|---:|---:|']
    for name, o in res['overlap'].items():
        if not o.get('available'):
            lines.append(f"| {name} | unavailable ({o.get('reason')}) | | | |")
        elif o.get('trades') == 0:
            lines.append(f'| {name} | no trades | | | |')
        else:
            lines.append(f"| {name} | {o['share_market']} | {_c(o['market_overlap']['mean_pnl'])} | "
                         f"{_c(o['no_market_overlap']['mean_pnl'])} | {o['share_event']} |")
    h = res.get('holdout')
    if h:
        x = h['selected']
        lines += ['', '## Holdout (one look)', '',
                  f"{x.get('trades', 0)} trades / {x.get('events', 0)} events, net {_c(x.get('mean_pnl'))}¢ per contract, "
                  f"event t {x.get('t_event')}, date t {x.get('t_date')}, control {x.get('control')}, bankroll {x.get('bankroll')}; "
                  f"cash bar {h.get('cash_bar')}."]
    lines += ['', '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    path.write_text('\n'.join(lines) + '\n')


def write_feasibility(df: pd.DataFrame, cfg: dict, sample: dict) -> dict:
    out = {'experiment': cfg['experiment'], 'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
           'note': 'feasibility counts on the development window; no settlement was read', 'sample': sample,
           'series': feasibility(df, cfg), 'min_signals': MIN_FEASIBLE}
    (RESULTS / f"{cfg['study']}_feasibility.json").write_text(json.dumps(xc.jsonable(out), indent=1) + '\n')
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.kalshi_spot_lag')
    ap.add_argument('--holdout', action='store_true', help="the one holdout look, on or after the toml's look_after")
    ap.add_argument('--force', action='store_true', help='re-run a holdout look (recorded as contaminated)')
    ap.add_argument('--feasibility', action='store_true', help='signal counts and quote ages only; no settlement read')
    ap.add_argument('--fetch-only', action='store_true', help='download the development inputs, then stop')
    ap.add_argument('--rps', type=float, default=4.0)
    ap.add_argument('--workers', type=int, default=4)
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    kalshi.LIMITER = kalshi.RateLimiter(args.rps)
    cfg = spec()
    path = RESULTS / f"{cfg['study']}.json"
    if args.fetch_only:
        markets, _, candles = load(cfg['dev'], workers=args.workers)
        print(f"fetched {len(candles)} events ({sum(c is None for c in candles.values())} failed), "
              f"{kalshi.STATS['requests']} Kalshi requests; nothing computed")
        return
    if args.feasibility:
        df, _, sample = build(cfg['dev'], workers=args.workers)
        out = write_feasibility(df, cfg, sample)
        print(json.dumps({s: {k: v for k, v in f.items() if k != 'by_rule'} for s, f in out['series'].items()}, indent=1,
                         default=str))
        return
    res = holdout(json.loads(path.read_text()), cfg, args.force, args.workers) if args.holdout else develop(cfg, args.workers)
    res = xc.jsonable(res)
    path.write_text(json.dumps(res, indent=1) + '\n')
    write_markdown(res, RESULTS / f"{cfg['study']}.md")
    print(res['summary']['verdict_reason'])


if __name__ == '__main__':
    main()
