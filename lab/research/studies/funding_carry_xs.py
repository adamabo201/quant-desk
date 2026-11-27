"""Cross-sectional funding carry: long spot / short perp on the K highest-funding coins of a fixed universe.

    python -m lab.research.studies.funding_carry_xs              # development window only (appends the trials)
    python -m lab.research.studies.funding_carry_xs --holdout    # the one holdout look, after review

Experiment ``lab/experiments/crypto-funding-carry-xs.toml`` (pre-registered; every design choice is fixed
there). The cost and margin model is perp-funding-carry's (``lab.research.studies.funding_carry``): capital = 1.5 x
notional, stressed fill = 2 x (taker + half-spread) per leg, re-size on a 20% move. New here: a point-in-time
universe of 25 coins, daily ranking by trailing funding with a hysteresis buffer, delisting exits, and a
liquidation rule for the 2x perp leg on the day's intraday high.

Development mode fetches nothing after the development window's last 00:00 price, so it cannot see the holdout.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import itertools
import json
import math
import os
import subprocess
import time
import urllib.error
import urllib.parse
import zipfile
from dataclasses import dataclass

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd
from lab.research.studies.funding_carry import signal as trailing_apr

EXPERIMENT = 'crypto-funding-carry-xs'
STUDY = 'funding_carry_xs'
EXP = registry.Experiment.load(EXPERIMENT)
FIX = EXP.fixed
DEV, HOLD = EXP.dev, EXP.holdout
VENUES = tuple(FIX['venues'])
SELECTABLE = tuple(FIX['selectable_venues'])
CAP_PER_NOTIONAL = FIX['capital_per_notional']
MARGIN = FIX['perp_margin_fraction']
MOVE = FIX['rebalance_move']
TRANSFER = FIX['transfer_cost_bp'] / 1e4
MMR = FIX['maintenance_margin']
DELIST = FIX['delist_exit_cost']
STRESS = FIX['cost_stress']
EXIT_APR = FIX['exit_apr']
BUFFER = FIX['hysteresis']
MAX_GAP_DAYS = 2
FETCH_START = '2021-11-15'   # warm-up for the 14-day lookback and the listing check
# perp symbols quoted per 1000 coins: (symbol coin, price divisor)
PERP_ALIAS = {('binance', 'SHIB'): ('1000SHIB', 1000.0), ('bybit', 'SHIB'): ('SHIB1000', 1000.0)}


# ---------------------------------------------------------------- pure rules

def fill_cost(venue: str, market: str, coin: str) -> float:
    """Stressed cost of one taker fill, fraction of notional (taker table and half-spreads from the toml)."""
    hs = FIX['half_spread_bp']
    return STRESS * (FIX['taker_fee_bp'][f'{venue}_{market}'] + hs.get(coin, hs['default'])) / 1e4


def truncate_at_gap(s: pd.Series, max_gap: int = MAX_GAP_DAYS) -> pd.Series:
    """The series up to its first run of more than ``max_gap`` missing days; everything after is dropped
    (a delisting, or a ticker reused by another asset, e.g. LUNA 2.0 under LUNAUSDT)."""
    s = s.dropna()
    if s.empty:
        return s
    step = s.index.to_series().diff().dt.days
    gaps = step[step > max_gap + 1]
    return s if gaps.empty else s[s.index < gaps.index[0]]


def listed_on(spot: pd.Series, perp: pd.Series, day) -> bool:
    """Point-in-time listing check: both legs have a price on ``day``."""
    day = pd.Timestamp(day)
    return bool(np.isfinite(spot.get(day, np.nan)) and np.isfinite(perp.get(day, np.nan)))


def select(held, apr: dict, k: int, enter: float, exit_apr: float = EXIT_APR, buffer: int = BUFFER) -> list[str]:
    """Coins to hold after today's decision. ``apr`` holds only the coins tradable today with a signal.
    A held coin stays while its rank <= k + buffer and its APR >= exit_apr; free slots go, in rank order, to
    coins ranked <= k with APR > enter. Ties rank alphabetically (deterministic)."""
    ranked = sorted(apr, key=lambda c: (-apr[c], c))
    rank = {c: i + 1 for i, c in enumerate(ranked)}
    keep = [c for c in ranked if c in held and rank[c] <= k + buffer and apr[c] >= exit_apr]
    for c in ranked[:k]:
        if len(keep) >= k:
            break
        if c not in keep and apr[c] > enter:
            keep.append(c)
    return keep


def liquidation_price(ref_p: float, margin: float = MARGIN, mmr: float = MMR) -> float:
    """Perp price x at which a short margined at ``margin`` x notional at ``ref_p`` (no top-up since) has equity
    = mmr x notional: margin*q*ref_p + q*(ref_p - x) = mmr*q*x, for any size q."""
    return ref_p * (1 + margin) / (1 + mmr)


@dataclass
class Slot:
    cap: float     # slot equity: spot value + perp margin equity, after costs
    q: float       # coins long spot = coins short perp
    ref: float     # spot price at the last sizing (entry or re-size)
    ref_p: float   # perp price at the last margin setting
    last_s: float  # last spot price seen (forced exits on a gap)


def simulate(panel: dict, rule: dict, venue: str, days: pd.DatetimeIndex) -> pd.DataFrame:
    """Daily returns of the whole book. ``panel[coin]`` is a frame on calendar days with columns s, p (spot and
    perp at D 00:00), hi (perp high during day D), f (funding per unit perp notional paid over (D, D+1],
    positive = longs pay) and the scalar attrs ``end`` (last day with both prices) and ``delisted`` (data
    stopped before the window). Decisions run on ``days``; each needs the D+1 prices."""
    k, enter, lb = rule['top_k'], rule['enter_apr'], rule['lookback_days']
    nxt = days + pd.Timedelta(days=1)
    cols = {}
    for c, x in panel.items():
        cols[c] = {'s0': x['s'].reindex(days).to_numpy(), 's1': x['s'].reindex(nxt).to_numpy(),
                   'p0': x['p'].reindex(days).to_numpy(), 'p1': x['p'].reindex(nxt).to_numpy(),
                   'hi': x['hi'].reindex(days).to_numpy(), 'f': x['f'].reindex(days).to_numpy(),
                   'sig': trailing_apr(x['f'], lb).reindex(days).to_numpy(),
                   'cs': fill_cost(venue, 'spot', c), 'cp': fill_cost(venue, 'perp', c),
                   'end': x.attrs.get('end'), 'delisted': bool(x.attrs.get('delisted'))}
    cash, hold = 1.0, {}
    out = np.zeros((len(days), 9))
    for i, d in enumerate(days):
        eq0 = cash + sum(h.cap for h in hold.values())
        cost = fund = basis = 0.0
        liq = delist = entries = 0

        def ok(c):
            x = cols[c]
            return all(math.isfinite(x[n][i]) for n in ('s0', 's1', 'p0', 'p1'))

        for c in [c for c in hold if not ok(c)]:          # data gap or end: forced exit at the last price
            h, x = hold.pop(c), cols[c]
            px = x['s0'][i] if math.isfinite(x['s0'][i]) else h.last_s
            ended = x['delisted'] and x['end'] is not None and d >= x['end']
            fee = h.q * px * (x['cs'] + x['cp']) + (DELIST * h.q * px if ended else 0.0)
            delist += int(ended)
            cash += h.cap - fee
            cost += fee
        apr = {c: cols[c]['sig'][i] for c in cols if ok(c) and math.isfinite(cols[c]['sig'][i])}
        target = select(set(hold), apr, k, enter)
        for c in [c for c in hold if c not in target]:
            h, x = hold.pop(c), cols[c]
            fee = h.q * x['s0'][i] * (x['cs'] + x['cp'])
            cash += h.cap - fee
            cost += fee
        new = [c for c in target if c not in hold]
        for c in hold:                                    # re-size on a 20% move (perp-funding-carry's rule)
            h, x = hold[c], cols[c]
            s0 = x['s0'][i]
            if abs(s0 / h.ref - 1) >= MOVE:
                q_new = h.cap / CAP_PER_NOTIONAL / s0
                fee = abs(q_new - h.q) * s0 * (x['cs'] + x['cp']) + TRANSFER * abs(h.q * (s0 - h.ref))
                h.cap -= fee
                cost += fee
                h.q, h.ref, h.ref_p = q_new, s0, x['p0'][i]
        if new:
            alloc = cash / (k - len(hold))
            for c in new:
                x = cols[c]
                notional = alloc / CAP_PER_NOTIONAL
                fee = notional * (x['cs'] + x['cp'])
                hold[c] = Slot(alloc - fee, notional / x['s0'][i], x['s0'][i], x['p0'][i], x['s0'][i])
                cash -= alloc
                cost += fee
                entries += 1
        for c in list(hold):
            h, x = hold[c], cols[c]
            s0, s1, p0, p1, hi = x['s0'][i], x['s1'][i], x['p0'][i], x['p1'][i], x['hi'][i]
            margin_eq = MARGIN * h.q * h.ref_p + h.q * (h.ref_p - p0)
            if math.isfinite(hi) and hi >= liquidation_price(h.ref_p):
                # perp liquidated intraday: its whole margin is lost, no funding, the spot leg is sold at D+1
                fee = h.q * s1 * x['cs']
                pnl = h.q * (s1 - s0) - margin_eq - fee
                cost += fee
                basis += pnl + fee
                cash += h.cap + pnl
                del hold[c]
                liq += 1
                continue
            b = h.q * (s1 - s0) - h.q * (p1 - p0)
            fr = h.q * p0 * (x['f'][i] if math.isfinite(x['f'][i]) else 0.0)
            h.cap += b + fr
            h.last_s = s1
            basis += b
            fund += fr
        eq1 = cash + sum(h.cap for h in hold.values())
        out[i] = [eq1 / eq0 - 1, len(hold), fund / eq0, basis / eq0, cost / eq0, liq, delist, entries, eq1]
    return pd.DataFrame(out, index=days, columns=['ret', 'held', 'funding', 'basis', 'cost', 'liquidations',
                                                   'delist_exits', 'entries', 'equity'])


def configs() -> list[dict]:
    g = EXP.grid
    return [{'venue': v, 'lookback_days': lb, 'top_k': k, 'enter_apr': e}
            for v, lb, k, e in itertools.product(g['venue'], g['lookback_days'], g['top_k'], g['enter_apr'])]


def label(cfg: dict) -> str:
    return f"{cfg['venue']}:L{cfg['lookback_days']}/K{cfg['top_k']}/in{cfg['enter_apr']:.2f}"


def pick(dev_stats: dict, cfgs: list[dict]) -> dict:
    """Highest dev Sharpe among the selectable venues' trials."""
    return max((c for c in cfgs if c['venue'] in SELECTABLE), key=lambda c: dev_stats[label(c)].get('sharpe', -99))


# ---------------------------------------------------------------- data (public, no keys)

def _months(start: str, end: str) -> list[str]:
    return [p.strftime('%Y-%m') for p in pd.period_range(start[:7], end[:7], freq='M')]


def _archive_csv(url: str) -> pd.DataFrame | None:
    try:
        z = zipfile.ZipFile(io.BytesIO(xd.get(url, raw=True)))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return pd.read_csv(io.BytesIO(z.read(z.namelist()[0])), header=None)


def _ts(x) -> pd.Timestamp:
    x = int(x)
    return pd.Timestamp(x // 1000 if x > 10 ** 14 else x, unit='ms')   # spot archives switched to microseconds in 2025


def _bars_binance(sym: str, market: str, start: str, end: str) -> list[tuple]:
    base = 'spot' if market == 'spot' else 'futures/um'
    rows = []
    for m in _months(start, end):
        df = _archive_csv(f'https://data.binance.vision/data/{base}/monthly/klines/{sym}/1d/{sym}-1d-{m}.zip')
        if df is None:
            continue
        df = df[pd.to_numeric(df[0], errors='coerce').notna()]   # newer futures files carry a header row
        rows += [(_ts(t), float(h), float(c)) for t, h, c in zip(df[0], df[2], df[4])]
    return rows


def _bars_bybit(sym: str, market: str, start: str, end: str) -> list[tuple]:
    rows, e, s = [], xd._ms(end) - 1, xd._ms(start)
    while e >= s:
        d = xd.get('https://api.bybit.com/v5/market/kline?' + urllib.parse.urlencode(
            {'category': 'linear' if market == 'perp' else 'spot', 'symbol': sym, 'interval': 'D', 'start': s,
             'end': e, 'limit': 1000}))
        lst = (d.get('result') or {}).get('list') or []
        rows += [(pd.Timestamp(int(r[0]), unit='ms'), float(r[2]), float(r[4])) for r in lst]
        if len(lst) < 1000:
            break
        e = min(int(r[0]) for r in lst) - 1
    return rows


def _bars_okx(inst: str, start: str, end: str) -> list[tuple]:
    rows, after, s = [], xd._ms(end), xd._ms(start)
    while True:
        d = xd.get('https://www.okx.com/api/v5/market/history-candles?' + urllib.parse.urlencode(
            {'instId': inst, 'bar': '1Dutc', 'limit': 100, 'after': after}))
        data = d.get('data') or []
        rows += [(pd.Timestamp(int(r[0]), unit='ms'), float(r[2]), float(r[4])) for r in data if int(r[0]) >= s]
        if len(data) < 100:
            break
        after = min(int(r[0]) for r in data)
        if after <= s:
            break
    return rows


def _sym(venue: str, coin: str, market: str) -> tuple[str, float]:
    alias, scale = PERP_ALIAS.get((venue, coin), (coin, 1.0)) if market == 'perp' else (coin, 1.0)
    return xd.symbol(venue, alias, market), scale


def bars(venue: str, coin: str, market: str, end: str) -> pd.DataFrame:
    """Daily bars indexed by the bar's UTC start day: high and close, in USDT per coin. Cached; empty when
    the venue does not serve the symbol."""
    sym, scale = _sym(venue, coin, market)
    path = xd.CACHE / 'xs-daily' / f'{venue}-{sym}-{market}-{FETCH_START}-{end}.parquet'
    if path.exists():
        return pd.read_parquet(path)
    try:
        rows = {'binance': lambda: _bars_binance(sym, market, FETCH_START, end),
                'bybit': lambda: _bars_bybit(sym, market, FETCH_START, end),
                'okx': lambda: _bars_okx(sym, FETCH_START, end)}[venue]()
    except Exception as e:  # noqa: BLE001 - an unserved symbol is a data hole, reported, not fatal
        print(f'  {venue} {sym} {market}: {type(e).__name__} {str(e)[:80]}')
        rows = []
    df = pd.DataFrame(rows, columns=['day', 'high', 'close']).drop_duplicates('day').set_index('day').sort_index()
    df.index = pd.DatetimeIndex(df.index)
    df = df[(df.index >= pd.Timestamp(FETCH_START)) & (df.index < pd.Timestamp(end))] / scale
    xd._save(path, df)
    return df


def _funding_binance(sym: str, start: str, end: str) -> pd.Series:
    rows = []
    for m in _months(start, end):
        df = _archive_csv(f'https://data.binance.vision/data/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{m}.zip')
        if df is None:
            continue
        df = df[pd.to_numeric(df[0], errors='coerce').notna()]
        rows += [(_ts(t), float(r)) for t, r in zip(df[0], df[2])]
    s = pd.Series(dict(rows), dtype=float).sort_index()
    return s[(s.index >= pd.Timestamp(start)) & (s.index < pd.Timestamp(end))]


def funding_prints(venue: str, coin: str, end: str) -> pd.Series:
    alias = PERP_ALIAS.get((venue, coin), (coin, 1.0))[0]
    if venue == 'binance':
        sym = xd.symbol('binance', alias, 'perp')
        path = xd.CACHE / 'xs-funding' / f'binance-{sym}-{FETCH_START}-{end}.parquet'
        if path.exists():
            return pd.read_parquet(path)['rate']
        s = _funding_binance(sym, FETCH_START, end).rename('rate')
        xd._save(path, s.to_frame())
        return s
    try:
        return xd.funding(venue, alias, FETCH_START, end + 'T06:00:00')
    except Exception as e:  # noqa: BLE001
        print(f'  {venue} {coin} funding: {type(e).__name__} {str(e)[:80]}')
        return pd.Series(dtype=float)


def coin_frame(venue: str, coin: str, end: str) -> tuple[pd.DataFrame, dict]:
    """One coin on one venue: s, p (00:00 prices), hi (perp high of day D), f (daily funding), truncated at
    the first long gap; attrs end/delisted; and a coverage note."""
    spot, perp = bars(venue, coin, 'spot', end), bars(venue, coin, 'perp', end)
    at = lambda b: pd.Series(b['close'].to_numpy(), index=pd.DatetimeIndex(b.index) + pd.Timedelta(days=1), dtype=float)  # noqa: E731
    s, p = truncate_at_gap(at(spot)), truncate_at_gap(at(perp))
    idx = s.index.intersection(p.index)
    last = idx.max() if len(idx) else None
    if last is not None:
        s, p = s[s.index <= last], p[p.index <= last]
    hi = perp['high'].astype(float)
    hi.index = pd.DatetimeIndex(hi.index)
    if last is not None:
        hi = hi[hi.index < last]   # bar start = day D
    f = xd.daily_funding(funding_prints(venue, coin, end))
    days = pd.date_range(FETCH_START, end, freq='D')
    df = pd.DataFrame({'s': s.reindex(days), 'p': p.reindex(days), 'hi': hi.reindex(days),
                       'f': f.reindex(days) if len(f) else np.nan}, index=days)
    if last is not None:
        df.loc[df.index > last, 'f'] = np.nan
    window_last = pd.Timestamp(end) - pd.Timedelta(days=MAX_GAP_DAYS)
    df.attrs = {'end': last, 'delisted': last is not None and last < window_last}
    first = idx.min() if len(idx) else None
    return df, {'first': None if first is None else str(first.date()), 'last': None if last is None else str(last.date()),
                'funding_days': int(len(f)), 'delisted': bool(df.attrs['delisted'])}


def universe(end: str) -> tuple[list[str], dict]:
    """The first ``universe_size`` candidates with both Binance legs listed on the check day (archive data)."""
    check, out, why = pd.Timestamp(FIX['listing_check_day']), [], {}
    for c in EXP.universe:
        if len(out) >= FIX['universe_size']:
            break
        b_s, b_p = bars('binance', c, 'spot', end), bars('binance', c, 'perp', end)
        # a bar starting on the check day exists for both legs
        ok = check in b_s.index and check in b_p.index
        why[c] = 'in' if ok else 'not listed on Binance spot + USDT-M perp on the check day'
        if ok:
            out.append(c)
    return out, why


PROBE = {'binance': 'https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2022-01.zip',
         'bybit': 'https://api.bybit.com/v5/market/time', 'okx': 'https://www.okx.com/api/v5/public/time'}


def reachable(venue: str) -> str | None:
    """None when the venue's public data answers; else the error (one request, no retries: a geo-block is not
    worth minutes of backoff per symbol)."""
    try:
        xd.get(PROBE[venue], raw=True, retries=1)
        return None
    except Exception as e:  # noqa: BLE001
        return f'{type(e).__name__}: {str(e)[:120]}'


def load(end: str) -> dict:
    """Panels per venue (own data, or the Binance archive as proxy for coins the venue no longer serves)."""
    blocked = {v: err for v in VENUES if (err := reachable(v))}
    if blocked:
        raise SystemExit(f'{EXPERIMENT}: public data unreachable from this host, nothing appended: {blocked}')
    coins, why = universe(end)
    if len(coins) * 2 <= FIX['universe_size']:
        raise SystemExit(f'{EXPERIMENT}: only {len(coins)} candidates pass the Binance listing check (archive unreachable?); '
                         'nothing appended')
    check = pd.Timestamp(FIX['listing_check_day']) + pd.Timedelta(days=1)  # the check day's bar closes here
    binance = {c: coin_frame('binance', c, end) for c in coins}
    out = {'coins': coins, 'universe_check': why, 'venues': {}}
    print(f'  universe {len(coins)} coins, binance loaded ({xd.STATS["requests"]} requests)', flush=True)
    for v in VENUES:
        panel, cover = {}, {}
        for c in coins:
            df, note = binance[c] if v == 'binance' else coin_frame(v, c, end)
            own = note['first'] is not None and pd.Timestamp(note['first']) <= check and df['f'].notna().sum() > 0
            if not own:
                df, note = binance[c][0], {**binance[c][1], 'proxy': True}
            panel[c], cover[c] = df, {**note, 'proxy': not own}
        n_own = sum(not x['proxy'] for x in cover.values())
        firsts = [panel[c]['f'].first_valid_index() for c in coins if not cover[c]['proxy']]
        firsts = [t for t in firsts if t is not None]
        if firsts:  # a proxy coin gets no funding before the venue's own history starts (OKX: 2022-01-16)
            for c in coins:
                if cover[c]['proxy']:
                    panel[c] = panel[c].copy()
                    panel[c].loc[panel[c].index < min(firsts), 'f'] = np.nan
                    panel[c].attrs = dict(binance[c][0].attrs)
        print(f'  {v}: own data for {n_own}/{len(coins)} coins ({xd.STATS["requests"]} requests)', flush=True)
        out['venues'][v] = {'panel': panel, 'coverage': cover, 'own': n_own, 'runnable': n_own * 2 > len(coins)}
    return out


def fingerprint(panel: dict) -> str:
    h = hashlib.sha256()
    for c in sorted(panel):
        h.update(c.encode())
        h.update(pd.util.hash_pandas_object(panel[c].fillna(-1e18), index=True).to_numpy().tobytes())
    return h.hexdigest()[:16]


def code_commit() -> str:
    sha = os.environ.get('GITHUB_SHA', '')
    if sha:
        return sha
    try:
        return subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return 'unknown'


# ---------------------------------------------------------------- report

def describe(sim: pd.DataFrame, lo: str, hi: str, bench: pd.Series, cash: float | None) -> dict:
    x = sim.loc[lo:hi]
    out = xc.stats(x['ret'], bench)
    n = max(len(x), 1)
    for k_ in ('funding', 'basis', 'cost'):
        out[f'{k_}_per_year'] = xc.r(float(x[k_].sum() / n * 365), 5)
    out['excess_over_cash'] = None if cash is None or out.get('ann_return') is None else xc.r(out['ann_return'] - cash, 5)
    out['avg_held'] = xc.r(float(x['held'].mean()), 2)
    out['entries_per_year'] = xc.r(float(x['entries'].sum() / n * 365), 1)
    out['liquidations'] = int(x['liquidations'].sum())
    out['delist_exits'] = int(x['delist_exits'].sum())
    if len(x) > 20:
        out['worst_day'] = xc.r(float(x['ret'].min()), 5)
        out['worst_day_date'] = str(x['ret'].idxmin().date())
        out['drawdowns'] = xc.drawdown_episodes(x['ret'])
    return out


def moves(panel: dict, lo: str, hi: str) -> dict:
    """Largest daily perp moves per coin: close-to-close and the intraday high over the 00:00 price."""
    out = {}
    for c, x in panel.items():
        y = x.loc[lo:hi]
        cc = (y['p'].shift(-1) / y['p'] - 1)
        up = y['hi'] / y['p'] - 1
        out[c] = {'max_close_up': xc.r(cc.max(), 3), 'max_close_down': xc.r(cc.min(), 3), 'max_intraday_up': xc.r(up.max(), 3)}
    return out


def funding_table(data: dict, lo: str, hi: str) -> dict:
    return {c: {v: xc.r(float(data['venues'][v]['panel'][c]['f'].loc[lo:hi].mean() * 365), 4) for v in VENUES}
            for c in data['coins']}


def pct(x, nd=1):
    return '—' if x is None else f'{x * 100:.{nd}f}%'


def write_markdown(res: dict) -> None:
    sel = res['selected']
    d = res['dev']['selected']
    lines = [f"# Cross-sectional funding carry (top-K spot long / perp short): {res['verdict']}", '',
             f"**{res['verdict_line']}**", '',
             f"Experiment `{EXPERIMENT}`, run {res['run_at']}. Dev {DEV[0]}..{DEV[1]}"
             + (f", holdout {HOLD[0]}..{HOLD[1]}" if res.get('holdout') else ' (holdout not looked at)')
             + f". {res['trials']['this_run']} configurations this run; {res['trials']['own']} trials of this experiment, "
             f"{res['trials']['deflation']} with perp-funding-carry's (DSR uses all). T-bill over dev {pct(res['cash_rate_dev'])}.", '',
             f"Dev-selected (OKX/Bybit, highest dev Sharpe): **{label(sel)}**: {pct(d.get('ann_return'))}/yr, excess over T-bill "
             f"{pct(d.get('excess_over_cash'))}, Sharpe {d.get('sharpe', 0):.2f}, HAC t {d.get('t_stat', 0):.2f}, max DD "
             f"{pct(d.get('max_dd'))}, dev DSR {res['dev_dsr']:.2f}.", '',
             '## Every trial on the dev window (sorted by dev Sharpe)', '',
             '| trial | ann. return | excess over T-bill | Sharpe | HAC t | max DD | funding/yr | basis/yr | costs/yr | avg held | entries/yr | liquidations | delist exits |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name, x in sorted(res['dev']['all'].items(), key=lambda kv: -(kv[1].get('sharpe') or -99)):
        lines.append(f"| {name} | {pct(x.get('ann_return'))} | {pct(x.get('excess_over_cash'))} | {x.get('sharpe', 0):.2f} | "
                     f"{x.get('t_stat', 0):.2f} | {pct(x.get('max_dd'))} | {pct(x.get('funding_per_year'))} | {pct(x.get('basis_per_year'))} | "
                     f"{pct(x.get('cost_per_year'))} | {x.get('avg_held')} | {x.get('entries_per_year')} | {x.get('liquidations')} | {x.get('delist_exits')} |")
    if res.get('holdout'):
        h = res['holdout']['selected']
        lines += ['', '## Holdout (the one look)', '', h['summary_line'], '', f"Gate: {'; '.join(res['reasons'])}."]
    lines += ['', '## Universe and data coverage', '',
              f"Universe ({len(res['universe'])}): {', '.join(res['universe'])}. Candidates left out: "
              + (', '.join(f'{c} ({w})' for c, w in res['universe_check'].items() if w != 'in') or 'none') + '.', '',
              '| venue | own data | proxy (Binance archive) | delisted in window |', '|---|---:|---|---|']
    for v, x in res['coverage'].items():
        lines.append(f"| {v} | {x['own']}/{len(res['universe'])} | {', '.join(x['proxy']) or '—'} | {', '.join(x['delisted']) or '—'} |")
    lines += ['', '## Mean dev funding APR by coin and venue', '', '| coin | ' + ' | '.join(VENUES) + ' |', '|---|' + '---:|' * len(VENUES)]
    for c, row in res['funding_table_dev'].items():
        lines.append(f'| {c} | ' + ' | '.join(pct(row[v]) for v in VENUES) + ' |')
    lines += ['', '## Largest daily perp moves on the dev window (selected venue)', '',
              '| coin | max close-to-close up | max down | max intraday high over 00:00 |', '|---|---:|---:|---:|']
    for c, m in sorted(res['moves_dev'].items(), key=lambda kv: -(kv[1]['max_intraday_up'] or 0)):
        lines.append(f"| {c} | {pct(m['max_close_up'])} | {pct(m['max_close_down'])} | {pct(m['max_intraday_up'])} |")
    lines += ['', '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    (xc.RESULTS / f'{STUDY}.md').write_text('\n'.join(lines) + '\n')


CAVEATS = [
    'Liquidation is checked on the perp\'s daily high against the margin set at the last re-size (no intraday top-up), '
    'with a stressed 5% maintenance margin; the whole margin is lost on a breach. A real desk tops margin up intraday, so '
    'this is harsher than practice; the 20% re-size rule still lets a coin drift close to its liquidation price.',
    'Idle slots earn nothing; the T-bill comparison is on the whole book, so a mostly idle book cannot beat cash.',
    'Funding is the realized print, decided on prints already published (trailing mean over D-L..D-1).',
    'Spot and perp sit in separate margin pools (capital 1.5 x notional), as in perp-funding-carry; unified accounts '
    'would need less capital.',
    'USDT is treated as $1. Spot depth for small alts on OKX/Bybit in 2022 is thinner than the half-spread table assumes '
    'at size; no capacity statement is made in development.',
    'A coin a venue no longer serves uses Binance archive prices and funding with that venue\'s fees (proxy column); '
    'its funding then differs from what the venue paid.',
    'OKX funding history before 2022-01-16 is not public, so the OKX book starts once its trailing funding is warm '
    '(late January 2022); proxy coins get no funding before the venue\'s own history starts.',
]


# ---------------------------------------------------------------- main

def run_all(data: dict, cfgs: list[dict], days: pd.DatetimeIndex) -> dict:
    return {label(c): simulate(data['venues'][c['venue']]['panel'], c, c['venue'], days) for c in cfgs}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--holdout', action='store_true', help='the one holdout look (needs a passed dev bar and a review)')
    ap.add_argument('--force', action='store_true', help='re-run after a holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    out_json = xc.RESULTS / f'{STUDY}.json'
    previous = xc.guard_one_look(out_json, EXPERIMENT, args.force)
    if args.holdout:
        return holdout(previous)
    t0 = time.time()
    provenance = registry.provenance_start()
    end = str((pd.Timestamp(DEV[1]) + pd.Timedelta(days=2)).date())   # last bar: DEV[1]+1, closing at DEV[1]+2 00:00
    data = load(end)
    for v in SELECTABLE:
        x = data['venues'][v]
        if not x['runnable']:
            raise SystemExit(f'{EXPERIMENT}: {v} serves its own history for only {x["own"]} of {len(data["coins"])} coins; '
                             'nothing appended (toml: a selectable venue must be runnable)')
    cfgs = [c for c in configs() if data['venues'][c['venue']]['runnable']]
    days = pd.date_range(DEV[0], DEV[1], freq='D')
    sims = run_all(data, cfgs, days)
    bench = xd_bench(data, days)
    cash = xc.cash_rate(*DEV)
    commit = code_commit()
    fps = {v: fingerprint(x['panel']) for v, x in data['venues'].items()}
    dev_stats, rows = {}, []
    for c in cfgs:
        s = describe(sims[label(c)], DEV[0], DEV[1], bench, cash)
        dev_stats[label(c)] = s
        rows.append({'config': c, 'days': s.get('days'), 'cagr': s.get('cagr'), 'sharpe': s.get('sharpe'),
                     'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'), 'sr_per_period': s.get('sr_per_period'),
                     'ann_return': s.get('ann_return'), 'excess_over_cash': s.get('excess_over_cash')})
    xc.append_trials(EXPERIMENT, rows, DEV[0], DEV[1], inputs={'data': data, 'cash': cash}, provenance=provenance)
    own = metrics.finite_srs(registry.trial_srs(EXPERIMENT, family=[]))  # the variance floor's input
    srs = registry.trial_srs(EXPERIMENT, family=FIX['deflation_family'])  # every trial counts in N (#2113)
    best = pick(dev_stats, cfgs)
    dev_r = sims[label(best)]['ret']
    dsr = metrics.dsr(dev_r, srs, var_floor=float(np.var(own, ddof=1)) if len(own) >= 2 else None)
    d = dev_stats[label(best)]
    bar_ok = dsr >= registry.DEFAULT_PROMOTION['min_dsr'] and (d.get('excess_over_cash') or -1) > 0
    reasons = [f"dev DSR {dsr:.2f} vs {registry.DEFAULT_PROMOTION['min_dsr']} ({len(srs)} trials incl. perp-funding-carry)",
               f"dev excess over T-bill {pct(d.get('excess_over_cash'))} vs > 0"]
    verdict = 'developed' if bar_ok else 'no edge'
    line = (f"{label(best)} clears the develop bar; the one holdout look waits for a research-review"
            if bar_ok else f"FAIL at the develop bar: {label(best)}; holdout not evaluated")
    sel_venue = data['venues'][best['venue']]
    res = {
        'experiment': EXPERIMENT, 'run_at': xc.now(), 'verdict': verdict, 'verdict_line': line + ' (' + '; '.join(reasons) + ')',
        'reasons': reasons, 'contaminated': False, 'previous_holdouts': [],
        'summary': {'verdict_reason': line + ': ' + '; '.join(reasons),
                    'bar': 'registry DEFAULT_PROMOTION unchanged, plus holdout excess over the 13-week T-bill > 0'},
        'selected': best, 'rules': {'selected': label(best)}, 'dev_dsr': xc.r(dsr), 'dev_bar_passed': bar_ok,
        'trials': {'this_run': len(cfgs), 'own': len(own), 'deflation': len(srs)},
        'dev': {'selected': d, 'all': dev_stats}, 'cash_rate_dev': cash,
        'universe': data['coins'], 'universe_check': data['universe_check'],
        'coverage': {v: {'own': x['own'], 'runnable': x['runnable'],
                         'proxy': [c for c, n in x['coverage'].items() if n['proxy']],
                         'delisted': [f"{c} ({n['last']})" for c, n in x['coverage'].items() if n['delisted']],
                         'coins': x['coverage']} for v, x in data['venues'].items()},
        'funding_table_dev': funding_table(data, *DEV), 'moves_dev': moves(sel_venue['panel'], *DEV),
        'costs': {f'{v}:{m}:{c}': xc.r(fill_cost(v, m, c), 6) for v in VENUES for m in ('spot', 'perp') for c in data['coins']},
        'data_fingerprints': fps, 'code_commit': commit, 'caveats': CAVEATS, 'runtime_seconds': round(time.time() - t0),
        'requests': dict(xd.STATS),
    }
    out_json.write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    write_markdown(xc.jsonable(res))
    top = sorted(dev_stats.items(), key=lambda kv: -(kv[1].get('sharpe') or -99))[:6]
    lines = [f'{EXPERIMENT}: {verdict} - {res["summary"]["verdict_reason"]}']
    lines += [f"  {name}: {pct(s.get('ann_return'))}/yr, excess {pct(s.get('excess_over_cash'))}, Sharpe {s.get('sharpe', 0):.2f}, "
              f"t {s.get('t_stat', 0):.2f}, maxDD {pct(s.get('max_dd'))}, liq {s.get('liquidations')}" for name, s in top]
    lines.append('  coverage: ' + '; '.join(f"{v} own {x['own']}/{len(data['coins'])}" for v, x in data['venues'].items()))
    print('\n'.join(lines))
    _annotate('notice', ' | '.join(x.strip() for x in lines))


def xd_bench(data: dict, days: pd.DatetimeIndex) -> pd.Series:
    """BTC spot day return D -> D+1 (Binance archive), the alpha benchmark."""
    s = data['venues']['binance']['panel']['BTC']['s']
    return (s.shift(-1) / s - 1).reindex(days)


def holdout(previous: dict | None) -> None:
    """The one look: re-runs the dev-selected trial through the holdout. Refused unless the dev bar passed."""
    if not previous or not previous.get('dev_bar_passed'):
        raise SystemExit(f'{EXPERIMENT}: no dev result that passed the develop bar; the holdout is not evaluated')
    best = previous['selected']
    end = str((pd.Timestamp(HOLD[1]) + pd.Timedelta(days=2)).date())
    data = load(end)
    days = pd.date_range(DEV[0], HOLD[1], freq='D')
    sim = simulate(data['venues'][best['venue']]['panel'], best, best['venue'], days)
    bench = xd_bench(data, days)
    cash = xc.cash_rate(*HOLD)
    h = describe(sim, HOLD[0], HOLD[1], bench, cash)
    v, reasons = xc.gate(previous['dev_dsr'], previous['trials']['deflation'], h)
    ex_ok = (h.get('excess_over_cash') or -1) > 0
    reasons.append(f"holdout excess over T-bill {pct(h.get('excess_over_cash'))} vs > 0")
    if v == 'edge' and not ex_ok:
        v = 'no edge'
    h['summary_line'] = (f"holdout {label(best)}: {pct(h.get('ann_return'))}/yr net, excess over T-bill {pct(h.get('excess_over_cash'))}, "
                         f"Sharpe {h.get('sharpe', 0):.2f}, t {h.get('t_stat', 0):.2f}, max DD {pct(h.get('max_dd'))}")
    res = {**previous, 'run_at': xc.now(), 'verdict': v, 'reasons': reasons, 'verdict_line': f'{v}: ' + '; '.join(reasons),
           'summary': {**previous['summary'], 'verdict_reason': f'{label(best)}: ' + '; '.join(reasons)},
           'holdout': {'selected': {**h, 'config': label(best)}}, 'cash_rate_holdout': cash,
           'dev_recomputed': describe(sim, DEV[0], DEV[1], bench, previous.get('cash_rate_dev'))}
    (xc.RESULTS / f'{STUDY}.json').write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    write_markdown(xc.jsonable(res))
    print(f'{EXPERIMENT}: {v} - {h["summary_line"]}')


def _annotate(level: str, msg: str) -> None:
    """On the hosted runner, also print the line as a workflow annotation (readable through the checks API when the
    summary artifact is not)."""
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print(f'::{level}::' + msg.replace('\n', ' ')[:3900], flush=True)


if __name__ == '__main__':
    try:
        main()
    except SystemExit as e:
        if e.code not in (None, 0):
            _annotate('error', str(e.code))
        raise
