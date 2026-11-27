"""After a sharp five-minute BTC perp move, the alt perps that lag their beta catch up (QUEUE row 88, #3462).

    python -m lab.research.studies.btc_shock_alt_lag --size        # file counts and a timed 20-file sample, then stop
    python -m lab.research.studies.btc_shock_alt_lag --fetch-only  # download and cache the development data only
    python -m lab.research.studies.btc_shock_alt_lag               # development window (appends the four trials)
    python -m lab.research.studies.btc_shock_alt_lag --holdout     # the one forward look, on or after 2027-05-17

Experiment ``lab/experiments/btc-shock-alt-lag.toml`` (pre-registered; every rule, cost, window and bar is fixed
there, and its dated amendment block fixes the readings this module follows). Data, public and keyless, from
data.binance.vision USDT-M futures: monthly 1-minute klines (daily files for the window's last month) and monthly
``fundingRate`` files.

Clock: a 1-minute bar is labelled by its start, so the frame here is indexed by minute ends: the bar starting 12:04
is the close at 12:05. At an event minute t: r_btc = log(close_t / close_{t-5}); sigma is the sample sd of the 288
non-overlapping 5-minute returns ending t - 5 .. t - 1440; beta the OLS slope on 8,640 such returns ending t - 5;
residual = beta x r_btc - r_coin. A lagging coin's residual has r_btc's sign and is at least 28 bp. Every eligible
coin (bars at t - 5, t and t + 1, enough beta pairs, its series not ended) is traded in r_btc's direction from the
close at t + 1 to the close at t + 1 + H, or its first close after that (late), or its series' last close (final).
Nothing read for a decision at t is later than t; nothing requested is later than the window's last day.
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

from lab.research import metrics, registry
from lab.research.studies import funding_carry_xs as fx
from lab.research.studies import okx_basis_carry as bc
from lab.research.studies import perp_crowding as pc
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

EXPERIMENT = 'btc-shock-alt-lag'
STUDY = 'btc_shock_alt_lag'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
LOOK_FROM = date.fromisoformat(FIX['look_after'])
BENCH = EXP.benchmark
COINS = list(EXP.universe)
MINUTE = pd.Timedelta(minutes=1)
MOVE = FIX['move_minutes']
SIGMA_N = FIX['sigma_window_minutes'] // MOVE                  # 288 returns
BETA_N = FIX['beta_window_days'] * 1440 // MOVE                # 8,640 returns
MIN_PAIRS = FIX['min_beta_pairs']
MIN_RESIDUAL_BP = FIX['min_residual_bps']
LATENCY = FIX['entry_latency_minutes']
SIDE_COST = FIX['cost_bps'] * FIX['cost_stress'] / 1e4         # 14 bp a side
ROUND_TRIP = 2 * SIDE_COST                                     # 28 bp
STOP_GROSS = FIX['cost_first_stop_multiple'] * ROUND_TRIP      # 56 bp
MAX_GAP = 60                                                   # minutes: the toml's "Gaps" rule
SECONDARY_LATENCIES = (0, 3)                                   # entry at t and t + 3: reported, not trials
FETCH_START = date(2021, 12, 1)                                # the 30-day beta window is full on 2022-01-01
WARMUP = timedelta(days=31)                                    # the holdout's warm-up before its start
SAMPLE_FILES, MAX_FETCH_SECONDS = 20, 3 * 3600
ARCHIVE = 'https://data.binance.vision/data/futures/um'
OUT = xc.RESULTS / f'{STUDY}.json'
MD = xc.RESULTS / f'{STUDY}.md'
CACHE = xd.CACHE.parent / STUDY


# ---------------------------------------------------------------- the minute frame

def _pos(index: pd.DatetimeIndex, t: pd.Timestamp) -> int:
    """Row of minute end ``t`` in a regular minute index (may be outside it)."""
    return int((t - index[0]) // MINUTE)


def _val(close: pd.DataFrame, col: str, t: pd.Timestamp) -> float:
    p = _pos(close.index, t)
    return float(close[col].iat[p]) if 0 <= p < len(close) else math.nan


def close_frame(series: dict[str, pd.Series], start: date, through: date) -> pd.DataFrame:
    """Closes by minute end from ``start`` 00:01 to ``through`` + 1 day 00:00 (the bar starting ``through`` 23:59),
    one column per symbol, NaN where no bar; ``series`` are closes indexed by the bar's start."""
    idx = pd.date_range(pd.Timestamp(start) + MINUTE, pd.Timestamp(through) + pd.Timedelta(days=1), freq='min')
    return pd.DataFrame({k: pd.Series(s.to_numpy(dtype=float), index=pd.DatetimeIndex(s.index) + MINUTE)
                         .reindex(idx).astype('float32') for k, s in series.items()}, index=idx)


def five_minute(close):
    """The log return over (t - 5, t] at every minute end t."""
    return np.log(close / close.shift(MOVE))


def sigma(r5_btc: pd.Series) -> pd.Series:
    """At t, the sample sd of the 288 returns ending t - 5, t - 10, ..., t - 1440; NaN unless every BTC close from
    t - 1445 to t - 5 is there (a missing bar in the 24 hours gives no event)."""
    lagged = r5_btc.shift(MOVE)
    out = np.full(len(r5_btc), np.nan)
    for phase in range(MOVE):
        out[phase::MOVE] = lagged.iloc[phase::MOVE].rolling(SIGMA_N, min_periods=SIGMA_N).std().to_numpy()
    span = SIGMA_N * MOVE - MOVE + 1                     # r5 at t - 1440 .. t - 5 covers closes t - 1445 .. t - 5
    full = lagged.notna().rolling(span, min_periods=span).sum().to_numpy() == span
    return pd.Series(np.where(full, out, np.nan), index=r5_btc.index)


def events(r5_btc: pd.Series, sig: pd.Series, k: float, hold: int) -> pd.DataFrame:
    """Event minutes in the given span: |r_btc| >= k x sigma, and none before the previous event's hold has ended
    (t' >= t + 1 + H). Gated on BTC alone. Columns: r_btc, sigma; indexed by t."""
    hit = (r5_btc.abs() >= k * sig).to_numpy() & sig.notna().to_numpy()
    cand = r5_btc.index[hit]
    taken, i = [], 0
    while i < len(cand):
        t = cand[i]
        taken.append(t)
        i = cand.searchsorted(t + (LATENCY + hold) * MINUTE, side='left')
    at = pd.DatetimeIndex(taken)
    return pd.DataFrame({'r_btc': r5_btc.reindex(at).to_numpy(), 'sigma': sig.reindex(at).to_numpy()}, index=at)


def end_of_series(close: pd.DataFrame, max_gap: int = MAX_GAP) -> dict:
    """Per coin, the minute end of the last close before its first own gap of more than ``max_gap`` minutes (None if
    none): minutes where BTC has no bar neither count nor break the run; minutes before its first bar are no gap."""
    btc = close[BENCH].notna().to_numpy()
    out = {}
    for coin in close.columns:
        if coin == BENCH:
            continue
        have = close[coin].notna().to_numpy()
        bars = np.flatnonzero(have)
        seen = np.cumsum(have)                           # bars up to and including each minute
        counts = np.bincount(seen[~have & btc], minlength=len(bars) + 1)
        counts[0] = 0                                    # before the first bar
        over = np.flatnonzero(counts > max_gap)
        out[coin] = close.index[bars[over[0] - 1]] if over.size else None
    return out


def beta(close: pd.DataFrame, coin: str, t: pd.Timestamp) -> float | None:
    """OLS slope (with intercept) of the coin's 5-minute log returns on BTC's, the 8,640 returns ending t - 5,
    t - 10, ...; a pair needs both bars of both; None under ``MIN_PAIRS`` pairs."""
    p = _pos(close.index, t)
    rows = p - MOVE * np.arange(BETA_N + 1, 0, -1)       # closes at t - 5 x (BETA_N + 1) .. t - 5, in time order
    rows = rows[rows >= 0]
    x = np.diff(np.log(close[BENCH].to_numpy()[rows].astype(float)))   # slice first: never copy the whole column
    y = np.diff(np.log(close[coin].to_numpy()[rows].astype(float)))
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < MIN_PAIRS:
        return None
    x, y = x[ok] - x[ok].mean(), y[ok] - y[ok].mean()
    vx = float(x @ x)
    return float(x @ y) / vx if vx > 0 else None


def split(t: pd.Timestamp, r_btc: float, close: pd.DataFrame, betas: dict, ends: dict,
          latency: int = LATENCY) -> tuple[dict, dict, int]:
    """(lagging, control, skipped): residual by coin. Eligible: a beta, bars at t - 5, t and the entry t + latency,
    and its series not ended by then. Lagging: residual with r_btc's sign and >= 28 bp (rounded to 1e-9 bp)."""
    lag, control, skipped = {}, {}, 0
    for coin, b in betas.items():
        end = ends.get(coin)
        c0, c1, ce = _val(close, coin, t - MOVE * MINUTE), _val(close, coin, t), _val(close, coin, t + latency * MINUTE)
        if b is None or (end is not None and t + latency * MINUTE > end) or not np.isfinite([c0, c1, ce]).all():
            skipped += 1
            continue
        resid = b * r_btc - math.log(c1 / c0)
        if np.sign(resid) == np.sign(r_btc) and round(abs(resid) * 1e4, 9) >= MIN_RESIDUAL_BP:
            lag[coin] = resid
        else:
            control[coin] = resid
    return lag, control, skipped


def exit_of(close: pd.DataFrame, coin: str, at: pd.Timestamp) -> tuple[pd.Timestamp, float, str]:
    """(minute, close, kind) of the exit scheduled at ``at``: 'on_time'; 'late' at the first close after it; 'final'
    at the series' last close when it never prints again in the data."""
    col = close[coin].to_numpy()
    p = _pos(close.index, at)
    if np.isfinite(col[p]):
        return at, float(col[p]), 'on_time'
    for q in range(p + 1, len(col), 1440):
        found = np.flatnonzero(np.isfinite(col[q:q + 1440]))
        if found.size:
            return close.index[q + found[0]], float(col[q + found[0]]), 'late'
    for q in range(p, 0, -1440):
        found = np.flatnonzero(np.isfinite(col[max(0, q - 1440):q]))
        if found.size:
            i = max(0, q - 1440) + found[-1]
            return close.index[i], float(col[i]), 'final'
    raise ValueError(f'{coin}: no close at all')


def funding_paid(prints: pd.Series | None, side: int, entry: pd.Timestamp, exit_: pd.Timestamp) -> float:
    """Stressed funding a position of ``side`` pays on prints stamped inside (entry, exit] (stamps are minutes)."""
    if prints is None or prints.empty:
        return 0.0
    lo, hi = prints.index.searchsorted(entry, side='right'), prints.index.searchsorted(exit_, side='right')
    return float(sum(pc.stressed_funding(side, r) for r in prints.to_numpy()[lo:hi]))


def trade(close: pd.DataFrame, funding: dict, coin: str, t: pd.Timestamp, side: int, hold: int,
          latency: int = LATENCY, hedge_beta: float | None = None) -> dict:
    """One coin-trade entered at the close at t + latency, exited at t + latency + H (or late, or final).
    Net = gross - 28 bp - stressed funding; ``hedge_beta`` adds a short of BTC at beta (secondary only)."""
    entry = t + latency * MINUTE
    due = entry + hold * MINUTE
    when, px_out, kind = exit_of(close, coin, due)
    gross = side * (px_out / _val(close, coin, entry) - 1)
    fund = funding_paid(funding.get(coin), side, entry, when)
    cost = ROUND_TRIP
    if hedge_beta is not None:
        h = -side * hedge_beta                           # BTC held per unit of coin notional
        hs = int(np.sign(h))
        _, btc_out, _ = exit_of(close, BENCH, when)
        gross += h * (btc_out / _val(close, BENCH, entry) - 1)
        cost += ROUND_TRIP * abs(h)
        fund += abs(h) * funding_paid(funding.get(BENCH), hs, entry, when) if hs else 0.0
    return {'entry': entry, 'exit': when, 'kind': kind,
            'late_minutes': int((when - due) // MINUTE) if kind == 'late' else None,
            'gross': gross, 'funding': fund, 'net': gross - cost - fund}


BOOK_COLUMNS = ['t', 'coin', 'group', 'side', 'residual', 'entry', 'exit', 'kind', 'late_minutes', 'gross',
                'funding', 'net']


def book(ev: pd.DataFrame, close: pd.DataFrame, funding: dict, betas: dict, ends: dict, hold: int,
         latency: int = LATENCY, hedged: bool = False) -> pd.DataFrame:
    """One row per coin-trade (group 'lag' or 'control'). An event with no lagging coin trades nothing
    (``no_lag_events``); an event whose scheduled exit is past the data is not taken (``beyond_data``)."""
    rows, no_lag, skipped, beyond = [], 0, 0, 0
    for t, r in ev['r_btc'].items():
        if _pos(close.index, t + (latency + hold) * MINUTE) >= len(close):
            beyond += 1
            continue
        lag, control, sk = split(t, r, close, betas[t], ends, latency)
        skipped += sk
        if not lag:
            no_lag += 1
            continue
        side = 1 if r > 0 else -1
        for group, members in (('lag', lag), ('control', control)):
            for coin, resid in members.items():
                rows.append({'t': t, 'coin': coin, 'group': group, 'side': side, 'residual': resid,
                             **trade(close, funding, coin, t, side, hold, latency,
                                     betas[t][coin] if hedged else None)})
    out = pd.DataFrame(rows, columns=BOOK_COLUMNS)
    out.attrs.update({'no_lag_events': no_lag, 'skipped_coin_events': skipped, 'beyond_data': beyond})
    return out


def event_table(b: pd.DataFrame) -> pd.DataFrame:
    """Per event with a lagging coin: entry (the lagging coins' entry minute), n_lag, n_control, net and gross
    (lagging means), control (mean net, NaN with no control coin), diff = net - control."""
    cols = ['entry', 'n_lag', 'n_control', 'net', 'gross', 'control', 'diff']
    if b.empty:
        return pd.DataFrame(columns=cols, index=pd.DatetimeIndex([], name='t'))
    lag, ctl = b[b['group'] == 'lag'].groupby('t'), b[b['group'] == 'control'].groupby('t')
    tab = pd.DataFrame({'entry': lag['entry'].min(), 'n_lag': lag.size(), 'net': lag['net'].mean(),
                        'gross': lag['gross'].mean()})
    tab['n_control'] = ctl.size().reindex(tab.index).fillna(0).astype(int)
    tab['control'] = ctl['net'].mean().reindex(tab.index)
    tab['diff'] = tab['net'] - tab['control']
    return tab[cols]


def sleeve(b: pd.DataFrame, start: str, end: str) -> pd.Series:
    """Daily UTC sleeve return: each lagging coin-trade's net / (lagging coins in its event) on its exit's date, 0 on
    days with none; from ``start`` to the later of ``end`` and the last exit."""
    lag = b[b['group'] == 'lag']
    if lag.empty:
        return pd.Series(0.0, index=pd.date_range(start, end, freq='D'))
    w = lag['net'] / lag.groupby('t')['coin'].transform('size')
    days = pd.date_range(start, max(pd.Timestamp(end), pd.Timestamp(lag['exit'].max()).normalize()), freq='D')
    return w.groupby(pd.DatetimeIndex(lag['exit']).normalize()).sum().reindex(days, fill_value=0.0)


def _t(values: pd.Series) -> float | None:
    return pc.clustered_t(values.reset_index(drop=True), pd.Series(np.arange(len(values))))


def control_test(b: pd.DataFrame) -> dict:
    """Lag minus control over the events with a control coin: count, mean (bp) and t."""
    d = event_table(b)['diff'].dropna()
    return {'events_with_control': int(len(d)), 'lag_minus_control_bp': xc.r(d.mean() * 1e4, 2) if len(d) else None,
            't_control': _t(d) if len(d) else None}


def late_exits(b: pd.DataFrame) -> list[dict]:
    """Every late or final exit: coin, event time, group, minutes from the scheduled exit to the exit bar ('never'
    for a final exit) and the trade's net and gross."""
    x = b[b['kind'] != 'on_time']
    return [{'coin': r.coin, 't': str(r.t), 'group': r.group, 'kind': r.kind,
             'minutes': 'never' if r.kind == 'final' else int(r.late_minutes),
             'net_bp': xc.r(r.net * 1e4, 2), 'gross_bp': xc.r(r.gross * 1e4, 2)} for r in x.itertuples()]


def stats(b: pd.DataFrame, start: str, end: str, cash: float | None) -> tuple[pd.Series, dict]:
    tab = event_table(b)
    lag = b[b['group'] == 'lag']
    late = b[b['kind'] != 'on_time']
    r = sleeve(b, start, end)
    s = {**xc.stats(r), 'events': int(len(tab)), 'coin_trades': int(len(lag)),
         'mean_gross_bp': xc.r(lag['gross'].mean() * 1e4, 2) if len(lag) else None,
         'mean_net_bp': xc.r(tab['net'].mean() * 1e4, 2) if len(tab) else None,
         't_event': _t(tab['net']) if len(tab) else None,
         't_date': pc.clustered_t(tab['net'].reset_index(drop=True),
                                  pd.Series(pd.DatetimeIndex(tab['entry']).normalize())) if len(tab) else None,
         **control_test(b), 'no_lag_events': b.attrs.get('no_lag_events'),
         'skipped_coin_events': b.attrs.get('skipped_coin_events'), 'beyond_data': b.attrs.get('beyond_data'),
         'late_exits': int((late['kind'] == 'late').sum()), 'final_exits': int((late['kind'] == 'final').sum()),
         'late_final_mean_net_bp': xc.r(late['net'].mean() * 1e4, 2) if len(late) else None,
         'overlapping_coin_trades': overlapping(b), **unfunded(b, end)}
    if cash is not None and s.get('ann_return') is not None:
        s['excess_over_cash'] = round(s['ann_return'] - cash, 6)
    return r, s


def overlapping(b: pd.DataFrame) -> int:
    """Coin-trades entered while the same coin's previous trade (a late or final exit) was still open."""
    if b.empty:
        return 0
    x = b.sort_values(['coin', 'entry'])
    before = x.groupby('coin')['exit'].shift(1)
    return int((before > x['entry']).sum())


def unfunded(b: pd.DataFrame, end: str) -> dict:
    """Holds in the window's last month, for which no funding file is read (``plan_files``): coin-trades and events."""
    x = b[b['entry'] >= pd.Timestamp(end).to_period('M').start_time]
    return {'no_funding_read_coin_trades': int(len(x)), 'no_funding_read_events': int(x['t'].nunique())}


def without_late(b: pd.DataFrame) -> dict | None:
    """Lag minus control with every late or final trade left out, when any is in a lagging set (else None)."""
    late_lag = ((b['group'] == 'lag') & (b['kind'] != 'on_time')).any()
    return control_test(b[b['kind'] == 'on_time']) if late_lag else None


def coin_report(report: dict, ends: dict) -> dict:
    """Each symbol's first and last bar, and where the 60-minute rule ended its series (None: never)."""
    return {c: {**r, 'series_ended_at': str(ends[c]) if ends.get(c) is not None else None} for c, r in report.items()}


def costs_stop(books: dict[str, pd.DataFrame]) -> tuple[bool, dict]:
    """Row 27's cost-first stop: every rule's mean gross per lagging coin-trade below 2 x the 28 bp round trip."""
    out = {}
    for k, b in books.items():
        g = b.loc[b['group'] == 'lag', 'gross']
        mean = float(g.mean()) if len(g) else 0.0
        out[k] = {'coin_trades': int(len(g)), 'mean_gross_bp': xc.r(mean * 1e4, 2), 'ok': mean >= STOP_GROSS}
    return not any(v['ok'] for v in out.values()), out


def dev_bar(dsr: float, s: dict) -> tuple[bool, list[str]]:
    exc = s.get('excess_over_cash')
    checks = [((s.get('mean_net_bp') or -1) > 0 and (s.get('t_event') or 0) >= FIX['develop_t']
               and (s.get('t_date') or 0) >= FIX['develop_t'],
               f"net per event {s.get('mean_net_bp')} bp, event t {s.get('t_event')}, date t {s.get('t_date')} "
               f"vs > 0 and >= {FIX['develop_t']}"),
              ((s.get('lag_minus_control_bp') or -1) > 0 and (s.get('t_control') or 0) >= FIX['control_t_develop'],
               f"lag minus control {s.get('lag_minus_control_bp')} bp, t {s.get('t_control')} vs > 0 and "
               f">= {FIX['control_t_develop']}"),
              (s.get('events', 0) >= FIX['min_dev_events'], f"events {s.get('events', 0)} vs >= {FIX['min_dev_events']}"),
              ((exc if exc is not None else -1) >= FIX['min_excess_over_cash'],
               f"sleeve over the T-bill {bc.pct(exc)} vs >= {FIX['min_excess_over_cash']:.0%}"),
              (dsr >= registry.DEFAULT_PROMOTION['min_dsr'], f"dev DSR {dsr:.2f} vs >= {registry.DEFAULT_PROMOTION['min_dsr']}")]
    return all(ok for ok, _ in checks), [m for _, m in checks]


def holdout_bar(s: dict) -> tuple[bool, list[str]]:
    exc, dd = s.get('excess_over_cash'), s.get('max_dd')
    checks = [((s.get('mean_net_bp') or -1) > 0 and (s.get('t_event') or 0) >= FIX['holdout_t'],
               f"net per event {s.get('mean_net_bp')} bp, event t {s.get('t_event')} vs > 0 and >= {FIX['holdout_t']}"),
              ((s.get('t_control') or 0) >= FIX['control_t_holdout'],
               f"lag minus control t {s.get('t_control')} vs >= {FIX['control_t_holdout']}"),
              (s.get('events', 0) >= FIX['min_holdout_events'],
               f"events {s.get('events', 0)} vs >= {FIX['min_holdout_events']}"),
              ((exc if exc is not None else -1) >= FIX['min_excess_over_cash'],
               f"sleeve over the T-bill {bc.pct(exc)} vs >= {FIX['min_excess_over_cash']:.0%}"),
              ((dd if dd is not None else -1) > FIX['holdout_max_dd'], f"max DD {bc.pct(dd)} vs > {FIX['holdout_max_dd']:.0%}")]
    return all(ok for ok, _ in checks), [m for _, m in checks]


def family_srs() -> list[float | None]:
    """Per-period Sharpes for the DSR: own rows' sr_per_period; a family row that stores none gives its annualised
    Sharpe over the root of its ``deflation_annualisation`` (None, still counted in N, when it has neither)."""
    ann = FIX['deflation_annualisation']
    out = []
    for row in registry.family_rows(EXPERIMENT, FIX['deflation_family']):
        sr = row.get('sr_per_period')
        if sr is None and row.get('sharpe') is not None and row.get('experiment') in ann:
            sr = row['sharpe'] / math.sqrt(ann[row['experiment']])
        out.append(sr)
    return out


# ---------------------------------------------------------------- data

def symbol(coin: str) -> str:
    return f"{fx.PERP_ALIAS.get(('binance', coin), (coin, 1.0))[0]}USDT"


SYMBOLS = {c: symbol(c) for c in [BENCH, *COINS]}


def kline_rows(raw: bytes) -> pd.DataFrame:
    """(t, close) of one 1-minute archive zip, t the bar's start; a header row, if any, dropped. A bar with zero
    volume is no bar: the archive keeps printing flat zero-volume bars for a delisted symbol."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    df = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), header=None, usecols=[0, 4, 5])
    t = pd.to_numeric(df[0], errors='coerce')
    traded = t.notna() & (pd.to_numeric(df[5], errors='coerce') > 0)
    df, t = df[traded], t[traded].astype('int64')
    t = np.where(t > 10 ** 14, t // 1000, t)             # microsecond stamps
    return pd.DataFrame({'t': pd.to_datetime(t, unit='ms'), 'close': df[4].astype(float).to_numpy()})


def funding_rows(raw: bytes) -> pd.Series:
    """Funding prints with their stamps floored to the minute (the archive stamps a few ms after settlement)."""
    s = pc.funding_rows(raw)
    s.index = pd.DatetimeIndex(s.index).floor('min')
    return s


def _get(url: str) -> bytes | None:
    try:
        return xd.get(url, raw=True)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _settled(last_day: date) -> bool:
    """A file covering days up to ``last_day`` is final in the archive (a missing one stays missing)."""
    return last_day < date.today() - timedelta(days=7)


def _cached(path, build, keep: bool) -> pd.DataFrame:
    if path.exists():
        return pd.read_parquet(path)
    df = build()
    if keep:
        xd._save(path, df)
    return df


def plan_files(sym: str, start: date, through: date) -> list[tuple[str, str, date]]:
    """(kind, url, last day covered) of every file the window needs: monthly klines and funding for the months before
    ``through``'s month, daily klines for that month up to ``through``. Nothing later is ever requested."""
    out = []
    last = pd.Period(f'{through:%Y-%m}', freq='M')
    for m in pd.period_range(f'{start:%Y-%m}', f'{through:%Y-%m}', freq='M'):
        if m < last:
            end = m.end_time.date()
            out.append(('klines', f'{ARCHIVE}/monthly/klines/{sym}/1m/{sym}-1m-{m}.zip', end))
            out.append(('funding', f'{ARCHIVE}/monthly/fundingRate/{sym}/{sym}-fundingRate-{m}.zip', end))
        else:
            for d in pd.date_range(m.start_time, pd.Timestamp(through), freq='D'):
                out.append(('klines', f'{ARCHIVE}/daily/klines/{sym}/1m/{sym}-1m-{d:%Y-%m-%d}.zip', d.date()))
    return out


def _cache_path(url: str):
    kind = 'funding' if '/fundingRate/' in url else 'klines'
    sym, name = url.split('/')[-3 if kind == 'klines' else -2], url.rsplit('/', 1)[-1].removesuffix('.zip')
    return CACHE / ('traded' if kind == 'klines' else kind) / sym / f'{name}.parquet'   # traded minutes only


def fetch(kind: str, url: str, last_day: date) -> pd.DataFrame:
    """One archive file as a frame (t, close) or (t, rate), cached once final; empty when the archive lacks it."""
    def build():
        raw = _get(url)
        if kind == 'klines':
            return kline_rows(raw) if raw is not None else pd.DataFrame({'t': pd.DatetimeIndex([]), 'close': []})
        s = funding_rows(raw) if raw is not None else pd.Series(dtype=float, index=pd.DatetimeIndex([]))
        return pd.DataFrame({'t': s.index, 'rate': s.to_numpy()})
    return _cached(_cache_path(url), build, _settled(last_day))


def load(start: date, through: date) -> tuple[pd.DataFrame, dict, dict]:
    """(closes by minute end, funding prints by coin, report) for bars starting ``start`` .. ``through`` 23:59."""
    closes, funding, report = {}, {}, {}
    for coin, sym in SYMBOLS.items():
        k, f, missing_funding = [], [], 0
        for kind, url, last_day in plan_files(sym, start, through):
            df = fetch(kind, url, last_day)
            if kind == 'klines':
                k.append(df)
            elif df.empty:
                missing_funding += 1
            else:
                f.append(df)
        bars = pd.concat(k, ignore_index=True).drop_duplicates('t').sort_values('t')
        bars = bars[bars['t'] < pd.Timestamp(through) + pd.Timedelta(days=1)]
        closes[coin] = pd.Series(bars['close'].to_numpy(), index=pd.DatetimeIndex(bars['t']))
        prints = pd.concat(f, ignore_index=True) if f else pd.DataFrame({'t': pd.DatetimeIndex([]), 'rate': []})
        s = pd.Series(prints['rate'].to_numpy(dtype=float), index=pd.DatetimeIndex(prints['t']))
        funding[coin] = s[~s.index.duplicated(keep='first')].sort_index()
        report[coin] = {'symbol': sym, 'bars': int(len(bars)),
                        'first_bar': str(bars['t'].min()) if len(bars) else None,
                        'last_bar': str(bars['t'].max()) if len(bars) else None,
                        'funding_prints': int(len(funding[coin])), 'funding_months_missing': missing_funding}
        print(f"  {sym}: {report[coin]['bars']} bars {report[coin]['first_bar']}..{report[coin]['last_bar']}, "
              f"{report[coin]['funding_prints']} funding prints", flush=True)
    return close_frame(closes, start, through), funding, report


def size(start: date, through: date) -> float:
    """Print the file counts and the time a sample of uncached kline files implies for the rest; returns seconds."""
    files = [f for sym in SYMBOLS.values() for f in plan_files(sym, start, through)]
    todo = [f for f in files if not _cache_path(f[1]).exists()]
    klines = [f for f in todo if f[0] == 'klines']
    sample = klines[::max(1, len(klines) // SAMPLE_FILES)][:SAMPLE_FILES]
    t0 = time.time()
    for f in sample:
        fetch(*f)
    per = (time.time() - t0) / len(sample) if sample else 0.0
    estimate = per * (len(todo) - len(sample))
    print(f'{EXPERIMENT}: {len(files)} files ({sum(f[0] == "klines" for f in files)} kline, '
          f'{sum(f[0] == "funding" for f in files)} funding), {len(todo)} not cached; sample {len(sample)} files at '
          f'{per:.1f} s each: about {estimate / 3600:.1f} h for the rest')
    return estimate


# ---------------------------------------------------------------- run

def configs() -> list[dict]:
    return [{'k': k, 'hold_minutes': h} for k in EXP.grid['k'] for h in EXP.grid['hold_minutes']]


def _key(c: dict) -> str:
    return json.dumps(c, sort_keys=True)


def window_events(r5: pd.Series, sig: pd.Series, k: float, hold: int, start: str, end: str) -> pd.DataFrame:
    """Events at minute ends from ``start`` 00:00 to ``end`` 23:59 whose scheduled exit is inside the data."""
    last = min(pd.Timestamp(end) + pd.Timedelta(hours=23, minutes=59), r5.index[-1] - (LATENCY + hold) * MINUTE)
    return events(r5.loc[start:last], sig.loc[start:last], k, hold)


def prepare(close: pd.DataFrame, start: str, end: str) -> tuple[dict, dict, dict]:
    """Every config's events, each event minute's betas, and the series ends."""
    r5 = five_minute(close[BENCH].astype(float))
    sig = sigma(r5)
    evs = {_key(c): window_events(r5, sig, c['k'], c['hold_minutes'], start, end) for c in configs()}
    times = sorted(set().union(*[set(e.index) for e in evs.values()]))
    betas = {t: {coin: beta(close, coin, t) for coin in COINS} for t in times}
    return evs, betas, end_of_series(close)


def secondary(close, funding, ev, betas, ends, best: dict, start: str, end: str, b: pd.DataFrame) -> dict:
    """Reports, never trials: other entry latencies, the hedged form, per coin and per year, late and final exits."""
    h = best['hold_minutes']
    out = {f'entry_t_plus_{lat}m': stats(book(ev, close, funding, betas, ends, h, latency=lat), start, end, None)[1]
           for lat in SECONDARY_LATENCIES}
    out['hedged'] = stats(book(ev, close, funding, betas, ends, h, hedged=True), start, end, None)[1]
    lag = b[b['group'] == 'lag']
    out['by_coin'] = {c: {'trades': int(len(g)), 'mean_gross_bp': xc.r(g['gross'].mean() * 1e4, 2),
                          'mean_net_bp': xc.r(g['net'].mean() * 1e4, 2)} for c, g in lag.groupby('coin')}
    tab = event_table(b)
    out['by_year'] = {int(y): {'events': int(len(g)), 'mean_net_bp': xc.r(g['net'].mean() * 1e4, 2), 't_event': _t(g['net'])}
                      for y, g in tab.groupby(tab.index.year)}
    out['late_and_final_exits'] = late_exits(b)
    out['lag_minus_control_without_late_exits'] = without_late(b)
    return out


def _write(res: dict) -> None:
    OUT.write_text(json.dumps(xc.jsonable(res), indent=1, default=str) + '\n')
    lines = [f'# {EXPERIMENT}', '', f"{res['verdict']}: {res['verdict_line']}", '',
             '| rule | events | coin-trades | gross/trade bp | net/event bp | event t | date t | lag-control bp | t | '
             'sleeve/yr | Sharpe |', '|---|---|---|---|---|---|---|---|---|---|---|']
    for k, s in (res.get('dev') or {}).get('all', {}).items():
        lines.append(f"| {k} | {s.get('events')} | {s.get('coin_trades')} | {s.get('mean_gross_bp')} | "
                     f"{s.get('mean_net_bp')} | {s.get('t_event')} | {s.get('t_date')} | {s.get('lag_minus_control_bp')} | "
                     f"{s.get('t_control')} | {bc.pct(s.get('ann_return'))} | {s.get('sharpe')} |")
    MD.write_text('\n'.join(lines) + '\n')


def _blocked(reason: str, extra: dict) -> None:
    OUT.write_text(json.dumps(xc.jsonable({'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': reason,
                                           'dev_bar_passed': False, **extra, 'requests': dict(xd.STATS)}),
                              indent=1, default=str) + '\n')
    print(f'{EXPERIMENT}: {reason}, no trial appended: {json.dumps(xc.jsonable(extra), default=str)[:400]}')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--holdout', action='store_true')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--size', action='store_true')
    ap.add_argument('--fetch-only', action='store_true')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    through = date.fromisoformat(DEV[1])
    if args.size:
        if size(FETCH_START, through) > MAX_FETCH_SECONDS:
            raise SystemExit(f'{EXPERIMENT}: the download would take over {MAX_FETCH_SECONDS // 3600} hours: stop')
        return None
    if args.fetch_only:
        load(FETCH_START, through)
        return None
    previous = xc.guard_one_look(OUT, EXPERIMENT, args.force)
    if args.holdout:
        return holdout(previous, args.force)
    t0 = time.time()
    provenance = registry.provenance_start()
    try:
        close, funding, report = load(FETCH_START, through)
    except Exception as e:  # noqa: BLE001 - a data failure is a recorded result, not a lost run
        return _blocked('blocked (data)', {'error': f'{type(e).__name__}: {str(e)[:400]}'})
    start, end = DEV
    evs, betas, ends = prepare(close, start, end)
    cash = xc.cash_rate(start, end)
    books, sims, dev_stats, rows = {}, {}, {}, []
    for c in configs():
        k = _key(c)
        books[k] = book(evs[k], close, funding, betas, ends, c['hold_minutes'])
        sims[k], dev_stats[k] = stats(books[k], start, end, cash)
        rows.append({'config': c, **{f: dev_stats[k].get(f) for f in (
            'days', 'cagr', 'sharpe', 'max_dd', 't_stat', 'sr_per_period', 'ann_return', 'excess_over_cash', 'events',
            'mean_gross_bp', 'mean_net_bp', 't_event', 't_date', 'lag_minus_control_bp', 't_control')}})
    xc.append_trials(EXPERIMENT, rows, start, end, inputs={'data': {'close': close, 'funding': funding}, 'cash': cash},
                     provenance=provenance)
    stopped, cost_detail = costs_stop(books)       # read only after all four trials are appended
    best_key = max(dev_stats, key=lambda k: dev_stats[k].get('t_event') if dev_stats[k].get('t_event') is not None else -99)
    best, d = json.loads(best_key), dev_stats[best_key]
    own = metrics.finite_srs(registry.trial_srs(EXPERIMENT, family=[]))
    srs = family_srs()
    dsr = metrics.dsr(sims[best_key], srs, var_floor=float(np.var(own, ddof=1)) if len(own) >= 2 else None)
    passed, reasons = dev_bar(dsr, d)
    gross = ', '.join(f"{k} {v['mean_gross_bp']} bp" for k, v in cost_detail.items())
    if stopped:
        verdict, line = 'FAIL-costs', (f'untradable: every rule\'s mean gross per trade is below '
                                       f'{STOP_GROSS * 1e4:.0f} bp ({gross}); the holdout is never read')
        passed = False
    elif passed:
        verdict, line = 'developed', f'{best} clears the develop bar; the forward holdout is looked at once on or after {LOOK_FROM}'
    else:
        verdict, line = 'FAIL', f'FAIL at the develop bar: {best}; the forward look is cancelled'
    res = {'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': verdict,
           'verdict_line': line + ' (' + '; '.join(reasons) + ')', 'reasons': reasons, 'contaminated': False,
           'summary': {'verdict_reason': line + ': ' + '; '.join(reasons),
                       'bar': 'cost-first stop (best mean gross per trade >= 56 bp), then net per event > 0 with event '
                              'and date t >= 2, lag minus control > 0 with t >= 2, >= 300 events, sleeve >= T-bill + '
                              '3%/yr, dev DSR >= 0.90 with the family; all at 28 bp a round trip'},
           'selected': best, 'dev_dsr': xc.r(dsr), 'dev_bar_passed': passed,
           'trials': {'this_run': len(rows), 'own': len(own), 'deflation': len(srs)},
           'stops': {'costs': {'stopped': stopped, 'threshold_bp': xc.r(STOP_GROSS * 1e4, 2), **cost_detail}},
           'dev': {'window': [start, end], 'selected': d, 'all': dev_stats,
                   'secondary': secondary(close, funding, evs[best_key], betas, ends, best, start, end, books[best_key])},
           'dev_lookahead': {'status': 'unchecked', 'reason': 'event study on minute bars, no registry Signal: the '
                             'time joins (sigma and beta end at t - 5, the residual reads t - 5 and t, entry at t + 1, '
                             'the control side from r_btc only) are unit-tested and mutation-checked in '
                             'tests/research/studies/test_btc_shock_alt_lag.py'},
           'data': coin_report(report, ends),
           'cash_rate_dev': cash, 'code_commit': bc.code_commit(), 'holdout_look_from': str(LOOK_FROM),
           'runtime_seconds': round(time.time() - t0), 'requests': dict(xd.STATS)}
    _write(res)
    print(f"{EXPERIMENT}: {verdict} - {res['summary']['verdict_reason']}")
    for k, s in dev_stats.items():
        print(f"  {k}: events {s.get('events')}, gross/trade {s.get('mean_gross_bp')} bp, net/event "
              f"{s.get('mean_net_bp')} bp (t {s.get('t_event')}), lag-control {s.get('lag_minus_control_bp')} bp "
              f"(t {s.get('t_control')}), {bc.pct(s.get('ann_return'))}/yr")


def holdout(previous: dict | None, force: bool = False, today: date | None = None) -> None:
    """The one forward look at the dev-selected rule. Refused unless the dev bar passed; before ``look_after`` only
    with --force, recorded as an early look that fails the verdict."""
    if not previous or not previous.get('dev_bar_passed'):
        raise SystemExit(f'{EXPERIMENT}: no dev result that passed the develop bar; the holdout is not evaluated')
    early = (today or date.today()) < LOOK_FROM
    if early and not force:
        raise SystemExit(f'{EXPERIMENT}: the forward holdout is looked at on or after {LOOK_FROM}')
    best = previous['selected']
    start, end = HOLD
    close, funding, report = load(date.fromisoformat(start) - WARMUP, date.fromisoformat(end))
    r5 = five_minute(close[BENCH].astype(float))
    ev = window_events(r5, sigma(r5), best['k'], best['hold_minutes'], start, end)
    betas = {t: {coin: beta(close, coin, t) for coin in COINS} for t in ev.index}
    ends = end_of_series(close)
    cash = xc.cash_rate(start, end)
    b = book(ev, close, funding, betas, ends, best['hold_minutes'])
    _, h = stats(b, start, end, cash)
    ok, reasons = holdout_bar(h)
    v = 'PASS' if ok else 'FAIL'
    if early:
        v = 'FAIL'
        reasons.append(f'early look before {LOOK_FROM} (forced): the verdict fails')
    res = {**previous, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons, 'verdict_line': f'{v}: ' + '; '.join(reasons),
           'holdout': {'selected': {**h, 'config': best}, 'early_look': early, 'data': coin_report(report, ends),
                       'late_and_final_exits': late_exits(b),
                       'lag_minus_control_without_late_exits': without_late(b)},
           'previous_holdouts': xc.previous_holdouts(previous), 'contaminated': bool(previous.get('holdout')) or early,
           'cash_rate_holdout': cash}
    _write(res)
    print(f'{EXPERIMENT}: {v} - ' + '; '.join(reasons))


if __name__ == '__main__':
    main()
