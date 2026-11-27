"""Crowded-leverage fade on USDT perps: extreme 24h funding with open interest rising in the move's direction (QUEUE row 94).

    python -m lab.research.studies.perp_crowding              # development window only (appends the four trials)
    python -m lab.research.studies.perp_crowding --holdout    # the one forward look, on or after 2027-06-03

Experiment ``lab/experiments/perp-crowding-funding-oi.toml`` (pre-registered; every rule, cost, window and bar is fixed
there, #3254). Data, all public and keyless, from data.binance.vision USDT-M futures: the daily ``metrics`` files
(5-minute ``sum_open_interest`` in coins, de-duplicated on ``create_time``), the monthly 1-minute klines (only the
minutes around each decision time are kept) and the monthly ``fundingRate`` files.

Point in time, at each decision time t (00:05, 08:05, 16:05 UTC): funding prints stamped in (t - 24h, t]; open
interest from the last row stamped at or before t - 5 min (a stamp may open its 5 minutes); the close of the last
1-minute kline that ends at or before t (it starts at or before t - 1 min); z-scores over the decision times of the 90
days before t, t excluded. A value further than ``STALE`` from the time it stands for is missing, never carried.
Trades enter at the open of the kline starting t + 1 minute and exit at the open of the kline starting H hours
later; P&L is booked on the exit's UTC date, 1/11 of the sleeve per position.

Development reads nothing that settles after the dev window's last entry plus one hold, so it cannot see the
holdout (2026-12-01..2027-05-31), which starts eleven months after it.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import time
import urllib.error
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

from lab.research import backtest, metrics, registry
from lab.research.studies import okx_basis_carry as bc
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

EXPERIMENT = 'perp-crowding-funding-oi'
STUDY = 'perp_crowding'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
LOOK_FROM = date.fromisoformat(FIX['look_after'])
COINS = list(EXP.universe)
SHARE = 1 / len(COINS)
SIDE_COST = FIX['stress_cost_bps'] / 1e4          # every bar is judged at the stressed cost
BASE_COST = FIX['cost_bps'] / 1e4
ARCHIVE = 'https://data.binance.vision/data/futures/um'
OUT = xc.RESULTS / f'{STUDY}.json'
CACHE = xd.CACHE.parent / STUDY
STALE = pd.Timedelta(minutes=30)
OI_LAG = pd.Timedelta(minutes=5)
TIMES = [pd.Timedelta(hours=int(h), minutes=int(m)) for h, m in (s.split(':') for s in FIX['decision_times_utc'])]
PER_DAY = len(TIMES)
WINDOW = FIX['lookback_days'] * PER_DAY            # decision times in the z-score history
MIN_HISTORY = math.ceil(0.8 * WINDOW)
LATENCY = pd.Timedelta(minutes=FIX['entry_latency_minutes'])
SECONDARY_LATENCIES = (5, 15)                      # minutes: reported, not trials
KEEP_BEFORE, KEEP_AFTER = pd.Timedelta(minutes=12), pd.Timedelta(minutes=17)  # kline minutes kept around each t
MIN_COIN_MONTH_COVER = 0.90
MIN_COINS, MIN_MONTHS = 5, 24


# ---------------------------------------------------------------- pure rules

def _ts(x) -> pd.Timestamp:
    x = int(x)
    return pd.Timestamp(x // 1000 if x > 10 ** 14 else x, unit='ms')


def _csv(raw: bytes, header) -> pd.DataFrame:
    z = zipfile.ZipFile(io.BytesIO(raw))
    return pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), header=header)


def oi_rows(raw: bytes) -> pd.Series:
    """One daily metrics file as OI (coins) by stamp: header dropped, repeated stamps kept once (the archive repeats
    rows: 2020-10-01 BTCUSDT has 576 rows for 288 stamps)."""
    df = _csv(raw, header=0)
    t = pd.to_datetime(df['create_time'])
    s = pd.Series(pd.to_numeric(df['sum_open_interest'], errors='coerce').values, index=t)
    s = s[~s.index.duplicated(keep='first')].dropna()
    return s.sort_index()


def kline_rows(raw: bytes) -> pd.DataFrame:
    """(t, open, close) of one 1-minute archive zip, t the bar's open time; a header row, if any, is dropped."""
    df = _csv(raw, header=None)
    df = df[pd.to_numeric(df[0], errors='coerce').notna()]
    return pd.DataFrame({'t': [_ts(t) for t in df[0]], 'open': df[1].astype(float).values,
                         'close': df[4].astype(float).values})


def funding_rows(raw: bytes) -> pd.Series:
    df = _csv(raw, header=None)
    df = df[pd.to_numeric(df[0], errors='coerce').notna()]
    return pd.Series([float(r) for r in df[2]], index=[_ts(t) for t in df[0]], dtype=float)


def keep_minutes(bars: pd.DataFrame) -> pd.DataFrame:
    """Only the klines within [t - 12 min, t + 17 min) of a decision time: every read the study makes."""
    tod = bars['t'] - bars['t'].dt.normalize()
    near = np.zeros(len(bars), dtype=bool)
    for at in TIMES:
        lo, hi = at - KEEP_BEFORE, at + KEEP_AFTER
        d = tod.values
        if lo < pd.Timedelta(0):  # wraps past midnight
            near |= (d >= (lo + pd.Timedelta(days=1)).to_timedelta64()) | (d < hi.to_timedelta64())
        else:
            near |= (d >= lo.to_timedelta64()) & (d < hi.to_timedelta64())
    return bars[near].reset_index(drop=True)


def decision_times(start: str, end: str) -> pd.DatetimeIndex:
    days = pd.date_range(start, end, freq='D')
    return pd.DatetimeIndex(sorted(d + at for d in days for at in TIMES))


def asof(series: pd.Series, at: pd.DatetimeIndex, stale: pd.Timedelta = STALE) -> pd.Series:
    """The last value stamped at or before each time, missing when its stamp is more than ``stale`` before it."""
    if series.empty:
        return pd.Series(np.nan, index=at)
    s = series.sort_index()
    pos = s.index.searchsorted(at, side='right') - 1
    ok = pos >= 0
    vals = np.full(len(at), np.nan)
    stamps = s.index[np.where(ok, pos, 0)]
    fresh = ok & ((at - stamps) <= stale)
    vals[fresh] = s.values[pos[fresh]]
    return pd.Series(vals, index=at)


def close_at(bars: pd.DataFrame, at: pd.DatetimeIndex) -> pd.Series:
    """Close of the last 1-minute kline ending at or before each time (it opens at or before time - 1 minute)."""
    s = pd.Series(bars['close'].values, index=pd.DatetimeIndex(bars['t']))
    return pd.Series(asof(s, at - pd.Timedelta(minutes=1)).values, index=at)


def open_at(bars: pd.DataFrame, at: pd.DatetimeIndex) -> pd.Series:
    """Open of the kline that starts exactly at each time, else missing (no fill without that minute)."""
    s = pd.Series(bars['open'].values, index=pd.DatetimeIndex(bars['t']))
    s = s[~s.index.duplicated(keep='first')]
    return s.reindex(at)


DAY = pd.Timedelta(hours=24)


def funding_sum(prints: pd.Series, at: pd.DatetimeIndex, span: pd.Timedelta = DAY) -> pd.Series:
    """Sum of prints stamped in (t - span, t] at each time; missing when none is (no funding history yet)."""
    if prints.empty:
        return pd.Series(np.nan, index=at)
    p = prints.sort_index()
    c = np.concatenate([[0.0], np.cumsum(p.values)])
    hi = p.index.searchsorted(at, side='right')
    lo = p.index.searchsorted(at - span, side='right')
    out = c[hi] - c[lo]
    return pd.Series(np.where(hi > lo, out, np.nan), index=at)


def zscore(x: pd.Series, floor: float) -> pd.Series:
    """(x - mean) / max(sd, floor) of the WINDOW decision times before each, t excluded, at least MIN_HISTORY present."""
    past = x.shift(1).rolling(WINDOW, min_periods=MIN_HISTORY)
    return (x - past.mean()) / np.maximum(past.std(), floor)


def features(oi: pd.Series, prints: pd.Series, bars: pd.DataFrame, at: pd.DatetimeIndex) -> pd.DataFrame:
    """F24, dOI, r24 and their z-scores at each decision time of one coin (``at`` a regular grid, gaps as NaN)."""
    f24 = funding_sum(prints, at)
    oi = oi[oi > 0]  # the archive has zero rows (2022 ETHUSDT): a zero is a missing value, not an OI
    now = asof(oi, at - OI_LAG).values
    d_oi = pd.Series(np.log(now / asof(oi, at - pd.Timedelta(hours=24) - OI_LAG).values), index=at)
    c = close_at(bars, at)
    r24 = np.log(c / close_at(bars, at - pd.Timedelta(hours=24)).values)
    f = pd.DataFrame({'F24': f24, 'dOI': d_oi, 'r24': r24,
                      'zF': zscore(f24, FIX['funding_sd_floor']), 'zOI': zscore(d_oi, FIX['oi_sd_floor'])})
    # The toml: a coin enters only with lookback_days of both funding and OI history (the 80% rule comes on top).
    f.loc[f.index < entered(oi, prints), ['zF', 'zOI']] = np.nan
    return f


def entered(oi: pd.Series, prints: pd.Series) -> pd.Timestamp:
    """The first time a coin has ``lookback_days`` of both OI (positive rows) and funding history."""
    oi = oi[oi > 0]
    if oi.empty or prints.empty:
        return pd.Timestamp.max
    return max(oi.index.min(), prints.index.min()) + pd.Timedelta(days=FIX['lookback_days'])


def triggers(f: pd.DataFrame, z_entry: float, legs: str = 'both') -> pd.Series:
    """-1 short the crowded longs, +1 long the crowded shorts, 0 none. ``legs`` 'funding' or 'oi' drops the other
    condition (secondary reports only)."""
    use_f, use_oi = legs in ('both', 'funding'), legs in ('both', 'oi')
    up, down = f['r24'] > 0, f['r24'] < 0
    oi_ok = (f['zOI'] >= z_entry) if use_oi else True
    short = up & oi_ok & (((f['zF'] >= z_entry) & (f['F24'] > 0)) if use_f else True)
    long_ = down & oi_ok & (((f['zF'] <= -z_entry) & (f['F24'] < 0)) if use_f else True)
    return pd.Series(np.where(short, -1, np.where(long_, 1, 0)), index=f.index)


def stressed_funding(side: int, rate: float) -> float:
    """What a position of ``side`` pays on one print (positive rate: longs pay), with backtest.FUNDING_STRESS."""
    s = backtest.FUNDING_STRESS
    paid = side * rate
    if side > 0:
        return paid * (s['long_pay'] if paid > 0 else s['long_receive'])
    return paid * (s['short_pay'] if paid > 0 else s['short_receive'])


def trades(signal: pd.Series, bars: pd.DataFrame, prints: pd.Series, hold_hours: int, *,
           latency: pd.Timedelta = LATENCY, side_cost: float = SIDE_COST) -> pd.DataFrame:
    """One coin's trades: a trigger at t enters at the open of the kline starting t + latency and exits at the open
    of the kline starting H hours later; a trigger while the coin is open is ignored (counted in ``ignored``). A
    trade with no entry or exit minute is skipped (counted in ``no_price``). Net = side x price return - 2 x the
    side cost - the stressed funding of every print in (entry, exit]."""
    hold = pd.Timedelta(hours=hold_hours)
    fired = signal[signal != 0]
    entries = pd.DatetimeIndex(fired.index) + latency
    opens_in, opens_out = open_at(bars, entries), open_at(bars, entries + hold)
    p = prints.sort_index() if len(prints) else pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    rows, busy_until, ignored, no_price = [], pd.Timestamp.min, 0, 0
    for (t, side), e in zip(fired.items(), entries):
        if t < busy_until:  # still open at the decision time (it exits at busy_until)
            ignored += 1
            continue
        px_in, px_out = opens_in.get(e), opens_out.get(e + hold)
        if not (np.isfinite(px_in) and np.isfinite(px_out)):
            no_price += 1
            continue
        window = p[(p.index > e) & (p.index <= e + hold)]
        fund = sum(stressed_funding(int(side), r) for r in window.values)
        gross = side * (px_out / px_in - 1)
        rows.append({'t': t, 'entry': e, 'exit': e + hold, 'side': int(side), 'gross': gross,
                     'funding': fund, 'net': gross - 2 * side_cost - fund})
        busy_until = e + hold
    out = pd.DataFrame(rows, columns=['t', 'entry', 'exit', 'side', 'gross', 'funding', 'net'])
    out.attrs.update({'ignored': ignored, 'no_price': no_price})
    return out


def sleeve(book: pd.DataFrame, start: str, end: str) -> pd.Series:
    """The daily sleeve return: each trade's net x 1/11 on its exit's UTC date, 0 on days with none; the days run
    from ``start`` to the later of ``end`` and the last exit (a last-day entry exits the next day)."""
    if book.empty:
        return pd.Series(0.0, index=pd.date_range(start, end, freq='D'))
    last = max(pd.Timestamp(end), pd.Timestamp(book['exit'].max()).normalize())
    days = pd.date_range(start, last, freq='D')
    by_day = (book['net'] * SHARE).groupby(pd.DatetimeIndex(book['exit']).normalize()).sum()
    return by_day.reindex(days, fill_value=0.0)


def clustered_t(values: pd.Series, clusters: pd.Series) -> float | None:
    """t of the mean of per-cluster sums (date clusters: one UTC entry date's trades move together)."""
    s = values.groupby(clusters.values).sum()
    k = len(s)
    if k < 3:
        return None
    sd = s.std(ddof=1)
    return round(float(s.mean() / (sd / math.sqrt(k))), 3) if sd > 0 else None


def trade_stats(book: pd.DataFrame) -> dict:
    if book.empty:
        return {'trades': 0}
    dates = pd.DatetimeIndex(book['entry']).normalize()
    return {'trades': int(len(book)), 'dates': int(dates.nunique()), 'longs': int((book['side'] > 0).sum()),
            'shorts': int((book['side'] < 0).sum()), 'mean_net_bp': xc.r(book['net'].mean() * 1e4, 2),
            'mean_gross_bp': xc.r(book['gross'].mean() * 1e4, 2),
            'mean_funding_bp': xc.r(book['funding'].mean() * 1e4, 2),
            't_date': clustered_t(book['net'], pd.Series(dates)), 'hit_rate': xc.r((book['net'] > 0).mean(), 3)}


def coverage(oi: pd.Series, start: str, end: str) -> pd.Series:
    """Share of the expected 5-minute OI stamps present per month (stamps already de-duplicated; zero rows, which
    ``features`` drops, do not count)."""
    oi = oi[oi > 0]
    months = pd.period_range(start[:7], end[:7], freq='M')
    have = pd.Series(1, index=oi.index).groupby(oi.index.to_period('M')).sum() if len(oi) else pd.Series(dtype=float)
    want = pd.Series({m: m.days_in_month * 288 for m in months})
    return (have.reindex(months, fill_value=0) / want).clip(upper=1.0)


# ---------------------------------------------------------------- data

def _get(url: str) -> bytes | None:
    try:
        return xd.get(url, raw=True)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _cached(path, build):
    if path.exists():
        return pd.read_parquet(path)
    df = build()
    xd._save(path, df)
    return df


def load_oi(coin: str, start: date, end: date) -> pd.Series:
    """Daily metrics files of [start, end], one cache file per month (a month still open is not cached)."""
    sym = f'{coin}USDT'
    parts = []
    for m in pd.period_range(f'{start:%Y-%m}', f'{end:%Y-%m}', freq='M'):
        def build(m=m):
            got = []
            for d in pd.date_range(m.start_time, m.end_time.normalize(), freq='D'):
                raw = _get(f'{ARCHIVE}/daily/metrics/{sym}/{sym}-metrics-{d:%Y-%m-%d}.zip')
                if raw is not None:
                    s = oi_rows(raw)
                    got.append(pd.DataFrame({'t': s.index, 'oi': s.values}))
            return pd.concat(got, ignore_index=True) if got else pd.DataFrame({'t': [], 'oi': []})
        path = CACHE / 'oi' / sym / f'{m}.parquet'
        df = _cached(path, build) if m.end_time.date() < date.today() - timedelta(days=3) else build()
        parts.append(df)
    df = pd.concat(parts, ignore_index=True)
    s = pd.Series(df['oi'].astype(float).values, index=pd.DatetimeIndex(df['t']))
    return s[~s.index.duplicated(keep='first')].sort_index()


def load_klines(coin: str, start: date, end: date) -> pd.DataFrame:
    """The kept minutes of [start, end] (monthly files, else that month's daily files), cached per month."""
    sym = f'{coin}USDT'
    parts = []
    for m in pd.period_range(f'{start:%Y-%m}', f'{end:%Y-%m}', freq='M'):
        def build(m=m):
            raw = _get(f'{ARCHIVE}/monthly/klines/{sym}/1m/{sym}-1m-{m}.zip')
            if raw is not None:
                return keep_minutes(kline_rows(raw))
            got = []
            for d in pd.date_range(m.start_time, min(m.end_time, pd.Timestamp(end)).normalize(), freq='D'):
                raw = _get(f'{ARCHIVE}/daily/klines/{sym}/1m/{sym}-1m-{d:%Y-%m-%d}.zip')
                if raw is not None:
                    got.append(keep_minutes(kline_rows(raw)))
            return pd.concat(got, ignore_index=True) if got else pd.DataFrame({'t': [], 'open': [], 'close': []})
        path = CACHE / 'klines' / sym / f'{m}.parquet'
        parts.append(_cached(path, build) if m.end_time.date() < date.today() - timedelta(days=3) else build())
    df = pd.concat(parts, ignore_index=True)
    df['t'] = pd.to_datetime(df['t'])
    return df.drop_duplicates('t').sort_values('t').reset_index(drop=True)


def load_funding(coin: str, start: date, end: date) -> pd.Series:
    sym = f'{coin}USDT'
    parts = []
    for m in pd.period_range(f'{start:%Y-%m}', f'{end:%Y-%m}', freq='M'):
        raw = _get(f'{ARCHIVE}/monthly/fundingRate/{sym}/{sym}-fundingRate-{m}.zip')
        if raw is not None:
            parts.append(funding_rows(raw))
    s = pd.concat(parts).sort_index() if parts else pd.Series(dtype=float)
    return s[~s.index.duplicated(keep='first')]


def load(window: tuple[str, str]) -> dict:
    """Every coin's inputs for ``window``, from ``lookback_days`` + 2 before its start (the z-score history) to one
    day after its end (the last exits)."""
    s, e = date.fromisoformat(window[0]), date.fromisoformat(window[1])
    lo, hi = s - timedelta(days=FIX['lookback_days'] + 2), e + timedelta(days=2)
    out = {}
    for coin in COINS:
        out[coin] = {'oi': load_oi(coin, lo, hi), 'bars': load_klines(coin, lo, hi), 'funding': load_funding(coin, lo, hi)}
        print(f"  {coin}: {len(out[coin]['oi'])} OI rows, {len(out[coin]['bars'])} kline minutes, "
              f"{len(out[coin]['funding'])} funding prints", flush=True)
    return out


# ---------------------------------------------------------------- run

def configs() -> list[dict]:
    return [{'z_entry': z, 'hold_hours': h} for z in EXP.grid['z_entry'] for h in EXP.grid['hold_hours']]


def eligible(data: dict, window: tuple[str, str]) -> tuple[dict, str | None, dict]:
    """Per coin, the months with >= 90% OI cover that start once the coin has ``lookback_days`` of OI and funding
    history (``entered``); the effective start (the first month with >= 5 such coins) or None when fewer than 24
    months of the window have them (the toml's feasibility stop)."""
    cover = {c: coverage(d['oi'], *window) for c, d in data.items()}
    born = {c: entered(d['oi'], d['funding']) for c, d in data.items()}
    ok = {c: {m for m in cv.index[cv >= MIN_COIN_MONTH_COVER] if m.start_time >= born[c]} for c, cv in cover.items()}
    months = pd.period_range(window[0][:7], window[1][:7], freq='M')
    counts = pd.Series({m: sum(m in s for s in ok.values()) for m in months})
    good = counts[counts >= MIN_COINS]
    report = {'coins_per_month': {str(m): int(n) for m, n in counts.items()},
              'coin_first_month': {c: (str(min(s)) if s else None) for c, s in ok.items()}}
    if len(good) < MIN_MONTHS:
        return ok, None, report
    return ok, str(good.index[0].start_time.date()), report


def book_for(data: dict, ok: dict, start: str, end: str, z: float, hold: int, *, legs: str = 'both',
             latency: pd.Timedelta = LATENCY, side_cost: float = SIDE_COST, feats: dict | None = None) -> pd.DataFrame:
    """Every coin's trades whose decision time is in [start, end] and in one of the coin's covered months."""
    at = decision_times((pd.Timestamp(start) - pd.Timedelta(days=FIX['lookback_days'] + 1)).strftime('%Y-%m-%d'), end)
    books = []
    for coin, d in data.items():
        f = feats[coin] if feats is not None else features(d['oi'], d['funding'], d['bars'], at)
        sig = triggers(f, z, legs)
        sig = sig[(sig.index >= pd.Timestamp(start)) & (sig.index.to_period('M').isin(list(ok[coin])))]
        b = trades(sig, d['bars'], d['funding'], hold, latency=latency, side_cost=side_cost)
        b['coin'] = coin
        books.append(b)
    book = pd.concat(books, ignore_index=True).sort_values('entry').reset_index(drop=True)
    book.attrs.update({k: sum(b.attrs.get(k, 0) for b in books) for k in ('ignored', 'no_price')})
    return book


def summarise(book: pd.DataFrame, start: str, end: str, cash: float | None) -> tuple[pd.Series, dict]:
    r = sleeve(book, start, end)
    s = xc.stats(r)
    if cash is not None and s.get('ann_return') is not None:
        s['excess_over_cash'] = round(s['ann_return'] - cash, 6)
    return r, {**s, **trade_stats(book), 'ignored': book.attrs.get('ignored'), 'no_price': book.attrs.get('no_price')}


def dev_bar(dsr: float, s: dict) -> tuple[bool, list[str]]:
    checks = [(dsr >= registry.DEFAULT_PROMOTION['min_dsr'], f"dev DSR {dsr:.2f} vs >= {registry.DEFAULT_PROMOTION['min_dsr']}"),
              ((s.get('mean_net_bp') or -1) > 0 and (s.get('t_date') or 0) >= FIX['develop_t'],
               f"net per trade {s.get('mean_net_bp')} bp, date t {s.get('t_date')} vs > 0 and >= {FIX['develop_t']}"),
              (s.get('trades', 0) >= FIX['min_dev_trades'], f"dev trades {s.get('trades', 0)} vs >= {FIX['min_dev_trades']}"),
              ((s.get('excess_over_cash') if s.get('excess_over_cash') is not None else -1) >= FIX['min_excess_over_cash'],
               f"excess over the T-bill {bc.pct(s.get('excess_over_cash'))} vs >= {FIX['min_excess_over_cash']:.0%}")]
    return all(ok for ok, _ in checks), [m for _, m in checks]


def secondary(data: dict, ok: dict, start: str, end: str, best: dict, feats: dict) -> dict:
    """Reports, never trials: the two legs alone, later entries, each side, per coin and year, zero cost."""
    z, h = best['z_entry'], best['hold_hours']
    out = {}
    for legs in ('funding', 'oi'):
        out[f'{legs}_only'] = trade_stats(book_for(data, ok, start, end, z, h, legs=legs, feats=feats))
    for m in SECONDARY_LATENCIES:
        out[f'entry_t_plus_{m}m'] = trade_stats(book_for(data, ok, start, end, z, h, feats=feats,
                                                         latency=pd.Timedelta(minutes=m)))
    book = book_for(data, ok, start, end, z, h, feats=feats)
    out['longs'] = trade_stats(book[book['side'] > 0])
    out['shorts'] = trade_stats(book[book['side'] < 0])
    out['by_coin'] = {c: trade_stats(g) for c, g in book.groupby('coin')}
    out['by_year'] = {int(y): trade_stats(g) for y, g in book.groupby(pd.DatetimeIndex(book['entry']).year)}
    out['zero_cost_mean_bp'] = xc.r((book['net'] + 2 * SIDE_COST).mean() * 1e4, 2) if len(book) else None
    out['base_cost_mean_bp'] = xc.r((book['net'] + 2 * (SIDE_COST - BASE_COST)).mean() * 1e4, 2) if len(book) else None
    return out


def _blocked(reason: str, extra: dict) -> None:
    OUT.write_text(json.dumps(xc.jsonable({'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': reason,
                                           'dev_bar_passed': False, **extra, 'requests': dict(xd.STATS)}),
                              indent=1, default=str) + '\n')
    print(f'{EXPERIMENT}: {reason}, no trial appended: {json.dumps(xc.jsonable(extra), default=str)[:400]}')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--holdout', action='store_true')
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    previous = xc.guard_one_look(OUT, EXPERIMENT, args.force)
    if args.holdout:
        return holdout(previous, args.force)
    t0 = time.time()
    provenance = registry.provenance_start()
    try:
        data = load(DEV)
    except Exception as e:  # noqa: BLE001 - a data failure is a recorded result, not a lost run
        return _blocked('blocked (data)', {'error': f'{type(e).__name__}: {str(e)[:400]}'})
    ok, start, feas = eligible(data, DEV)
    if start is None:
        return _blocked('inconclusive (feasibility)', {'feasibility': feas})
    end = DEV[1]
    at = decision_times((pd.Timestamp(start) - pd.Timedelta(days=FIX['lookback_days'] + 1)).strftime('%Y-%m-%d'), end)
    feats = {c: features(d['oi'], d['funding'], d['bars'], at) for c, d in data.items()}
    cash = xc.cash_rate(start, end)
    sims, dev_stats, rows = {}, {}, []
    for c in configs():
        key = json.dumps(c, sort_keys=True)
        book = book_for(data, ok, start, end, c['z_entry'], c['hold_hours'], feats=feats)
        r, s = summarise(book, start, end, cash)
        sims[key], dev_stats[key] = r, s
        rows.append({'config': c, **{k: s.get(k) for k in ('days', 'cagr', 'sharpe', 'max_dd', 't_stat', 'sr_per_period',
                                                             'ann_return', 'excess_over_cash', 'trades', 'mean_net_bp',
                                                             't_date')}})
    inputs = {coin: {'oi': d['oi'], 'funding': d['funding'], 'bars': d['bars'].set_index('t')} for coin, d in data.items()}
    xc.append_trials(EXPERIMENT, rows, start, end, inputs={'data': inputs, 'cash': cash}, provenance=provenance)
    best_key = max(dev_stats, key=lambda k: dev_stats[k].get('sharpe') if dev_stats[k].get('sharpe') is not None else -99)
    best, d = json.loads(best_key), dev_stats[best_key]
    own = metrics.finite_srs(registry.trial_srs(EXPERIMENT, family=[]))
    srs = registry.trial_srs(EXPERIMENT, family=FIX['deflation_family'])
    dsr = metrics.dsr(sims[best_key], srs, var_floor=float(np.var(own, ddof=1)) if len(own) >= 2 else None)
    passed, reasons = dev_bar(dsr, d)
    line = (f"{best} clears the develop bar; the forward holdout is looked at once on or after {LOOK_FROM}" if passed
            else f"FAIL at the develop bar: {best}; the forward look is cancelled")
    res = {'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': 'developed' if passed else 'FAIL',
           'verdict_line': line + ' (' + '; '.join(reasons) + ')', 'reasons': reasons, 'contaminated': False,
           'summary': {'verdict_reason': line + ': ' + '; '.join(reasons),
                       'bar': 'dev DSR >= 0.90 (12 trials with crypto-funding-contrarian), net per trade > 0 with date '
                              't >= 2, >= 100 trades, excess over the 13-week T-bill >= 2%/yr; all at 15 bp/side'},
           'selected': best, 'dev_dsr': xc.r(dsr), 'dev_bar_passed': passed,
           'trials': {'this_run': len(rows), 'own': len(own), 'deflation': len(srs)},
           'dev': {'window': [start, end], 'selected': d, 'all': {k: v for k, v in dev_stats.items()},
                   'secondary': secondary(data, ok, start, end, best, feats)},
           'feasibility': feas, 'cash_rate_dev': cash, 'code_commit': bc.code_commit(),
           'holdout_look_from': str(LOOK_FROM), 'runtime_seconds': round(time.time() - t0), 'requests': dict(xd.STATS)}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f"{EXPERIMENT}: {res['verdict']} - {res['summary']['verdict_reason']}")
    for k, s in dev_stats.items():
        print(f"  {k}: trades {s.get('trades')}, net {s.get('mean_net_bp')} bp (t_date {s.get('t_date')}), "
              f"{bc.pct(s.get('ann_return'))}/yr, Sharpe {s.get('sharpe') or 0:.2f}, maxDD {bc.pct(s.get('max_dd'))}")
    print(f"  effective dev {start}..{end}; T-bill {bc.pct(cash)}")


def holdout(previous: dict | None, force: bool = False, today: date | None = None) -> None:
    """The one forward look at the dev-selected rule. Refused unless the dev bar passed; before ``look_after`` only
    with --force, recorded as an early look that fails the verdict."""
    if not previous or not previous.get('dev_bar_passed'):
        raise SystemExit(f'{EXPERIMENT}: no dev result that passed the develop bar; the holdout is not evaluated')
    early = (today or date.today()) < LOOK_FROM
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the forward holdout is looked at on or after {LOOK_FROM}')
    best = previous['selected']
    window = (HOLD[0], HOLD[1])
    data = load(window)
    ok, _, feas = eligible(data, window)  # the same 90% coin-month rule; the window never moves
    cash = xc.cash_rate(*window)
    book = book_for(data, ok, *window, best['z_entry'], best['hold_hours'])
    r, h = summarise(book, *window, cash)
    srs = registry.trial_srs(EXPERIMENT, family=FIX['deflation_family'])
    own = metrics.finite_srs(registry.trial_srs(EXPERIMENT, family=[]))  # the same variance floor as develop
    dsr = metrics.dsr(r, srs, var_floor=float(np.var(own, ddof=1)) if len(own) >= 2 else None)
    checks = [(h.get('trades', 0) >= FIX['min_holdout_trades'], f"trades {h.get('trades', 0)} vs >= {FIX['min_holdout_trades']}"),
              ((h.get('mean_net_bp') or -1) > 0 and (h.get('t_date') or 0) >= FIX['holdout_t'],
               f"net per trade {h.get('mean_net_bp')} bp, date t {h.get('t_date')} vs > 0 and >= {FIX['holdout_t']}"),
              ((h.get('excess_over_cash') if h.get('excess_over_cash') is not None else -1) >= FIX['min_excess_over_cash'],
               f"excess over the T-bill {bc.pct(h.get('excess_over_cash'))} vs >= {FIX['min_excess_over_cash']:.0%}"),
              (dsr >= registry.DEFAULT_PROMOTION['min_dsr'], f"holdout DSR {dsr:.2f} vs >= 0.90 ({len(srs)} trials)"),
              ((h.get('max_dd') if h.get('max_dd') is not None else -1) > FIX['holdout_max_dd'],
               f"max DD {bc.pct(h.get('max_dd'))} vs > {FIX['holdout_max_dd']:.0%}")]
    v = 'PASS' if all(c for c, _ in checks) else 'FAIL'
    reasons = [m for _, m in checks]
    if early:
        v = 'FAIL'
        reasons.append(f'early look before {LOOK_FROM} (forced): the verdict fails')
    res = {**previous, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons, 'verdict_line': f'{v}: ' + '; '.join(reasons),
           'holdout': {'selected': {**h, 'config': best, 'dsr': xc.r(dsr)}, 'early_look': early, 'feasibility': feas},
           'previous_holdouts': xc.previous_holdouts(previous), 'contaminated': bool(previous.get('holdout')) or early,
           'cash_rate_holdout': cash}
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    print(f'{EXPERIMENT}: {v} - ' + '; '.join(reasons))


if __name__ == '__main__':
    main()
