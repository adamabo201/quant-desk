"""Kalshi in-play game-winner prices after a jump: underreaction to expected news, overreaction to surprise.

    python -m lab.research.studies.kalshi_inplay_response              # development window only (appends the 4 trials)
    python -m lab.research.studies.kalshi_inplay_response --holdout    # the one holdout look of the dev-selected rule
                                                                     # (refused once done; --force records a contaminated re-run)

Experiment ``lab/experiments/kalshi-inplay-scoring-response.toml`` (pre-registered 2026-11-13, #2630; Choi & Hui 2014,
JEBO 107; Gil & Levitt 2007). Its ``[fixed]`` table is the specification; every constant below quotes it.

* Universe: Kalshi series of category Sports whose ticker ends in GAME; settled yes/no markets split by close time;
  events with two or three such markets. Production public tape only (ADR 0026): 1-minute candles from
  ``/historical/markets/{t}/candlesticks`` (settled before the historical cutoff) or
  ``/series/{s}/markets/{t}/candlesticks``, over each market's whole life, in chunks of < 5000 minutes.
* Quote at a minute end: the latest candle ending at or before it within 10 minutes; two-sided (0 < bid <= ask < 1)
  with spread <= 4c, else no quote. Jump at t: mid(t) - mid(t - 2 min), both quoted, |jump| >= J.
* Favourite: the event's market with the highest mid at t - 2 among its quoted markets; a tie, no signal. Several
  markets jumping at one t: the largest |jump|, then the lowest ticker. Expected: the favourite's market up or another
  outcome's down; surprising: the reverse. follow_expected buys the side the market moved toward, fade_surprising the
  side it moved away from.
* Entry: the standing quote at t + 1 minute, YES at ask + 1c, NO at 1 - bid + 1c, price in [0.10, 0.90], else no
  trade (counted). Hold to settlement. P&L per contract = payoff - price - ``event_match.stressed_fee(price)``.
  At most one trade per game per rule.
* Control: per trade, the same market and side at the first minute >= 10 minutes after the jump with |jump| < 2c and an
  entry in the band, entered by the same rule.
* Inference: t clustered on the event (game) and on the close's UTC date. Selection: highest dev event t among rules
  with >= ``min_dev_trades``; it goes to the holdout only with dev net > 0, event t >= 2 and a mean above its control's.

Readings of the toml's prose, fixed here before any outcome was read:
* "the first qualifying jump" is the first jump of the rule's type whose entry has a quote in the band; a jump whose
  entry has no quote or a price outside the band is counted (``skipped``) and the scan goes on.
* "every minute the market trades counts": every minute end from the market's first candle to 10 minutes after its last.
* A game's candles are missing (feasibility) when none of its markets has a 1-minute candle.
* The fee is on the price paid, the 1c included. Net per contract is the equal-weight mean over trades; the
  capacity-weighted mean is reported beside it. Capacity: min(10% of the volume of the 5 one-minute candles after the
  entry minute, 100) contracts, fractional allowed.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import time
import urllib.parse
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.predmarkets import kalshi
from lab.predmarkets.event_match import stressed_fee
from lab.research import cash_hurdle, registry
from lab.research.studies.kalshi_maker import wcluster_t

EXPERIMENT = 'kalshi-inplay-scoring-response'
STUDY = 'kalshi_inplay_response'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = kalshi.CACHE.parent / 'kalshi_inplay'
MINUTE = 60
DAY = 86400
QUOTE_AGE = 10 * MINUTE        # quote: latest candle within 10 minutes
MAX_SPREAD = 0.04              # two-sided with spread <= 4c
JUMP_LAG = 2                   # mid(t) - mid(t - 2 minutes)
ENTRY_LAG = 1                  # the standing quote at t + 1 minute
SLIP = 0.01                    # ask + 1c, 1 - bid + 1c
BAND = (0.10, 0.90)
CONTROL_GAP = 10               # control: at least 10 minutes from the jump
CONTROL_JUMP = 0.02            # |jump| < 2c
CAPACITY_SHARE, CAPACITY_MAX, CAPACITY_MINUTES = 0.10, 100.0, 5
BANKROLL = 10_000.0
FAMILY_T = 2.24                # the holdout's event t (two looks at 2.5% one-sided, with kalshi-event-news-drift)
CASH_SPREAD = 0.02
CHUNK_MINUTES = 4990           # the candlestick endpoints serve at most 5000 per request
EPS = 1e-9
KEEP = ('ticker', 'event_ticker', 'result', 'open_time', 'close_time', 'settlement_ts')
ARMS = {'follow_expected': ('expected', 'toward'), 'fade_surprising': ('surprising', 'away'),
        'fade_expected': ('expected', 'away'), 'follow_surprising': ('surprising', 'toward')}
GRID_ARMS = ('follow_expected', 'fade_surprising')
MIRROR = {'follow_expected': 'fade_expected', 'fade_surprising': 'follow_surprising'}


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f = exp.fixed
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'J': [float(j) for j in exp.grid['J']],
            'arms': list(exp.grid['arm']), 'min_dev_trades': int(f['min_dev_trades']),
            'min_holdout_games': int(f['min_holdout_games'])}


def _ts(s: str) -> int:
    return int(datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp())


def _window_ts(window) -> tuple[int, int]:
    """[first day 00:00 UTC, the day after the last day 00:00 UTC)."""
    return _ts(window[0] + 'T00:00:00Z'), _ts(window[1] + 'T00:00:00Z') + DAY


# ---------------------------------------------------------------- data

def game_series() -> dict[str, str]:
    """Series ticker -> sport (its first tag) for every Sports series whose ticker ends in GAME."""
    return {s['ticker']: (s.get('tags') or ['other'])[0] for s in kalshi.all_series()
            if s.get('category') == 'Sports' and s['ticker'].endswith('GAME')}


def settled(series: str, window, cutoff: int) -> list[dict]:
    """Settled yes/no markets of one series closing inside ``window``, cached per (series, window)."""
    lo, hi = _window_ts(window)
    path = CACHE / 'markets' / f'{series}_{window[0]}_{window[1]}.json'
    cached = kalshi._read_cache(path)
    if cached is not None:
        return cached
    sources = []
    if hi > cutoff:
        sources.append(('/markets', {'series_ticker': series, 'status': 'settled', 'min_close_ts': lo, 'max_close_ts': hi}, None))
    if lo < cutoff:
        sources.append(('/historical/markets', {'series_ticker': series}, lo))
    seen: dict[str, dict] = {}
    for p, params, stop in sources:
        for m in kalshi._page(p, params, stop_before_close_ts=stop):
            if m.get('result') in ('yes', 'no') and m.get('close_time') and lo <= _ts(m['close_time']) < hi:
                seen.setdefault(m['ticker'], {k: m.get(k) for k in KEEP})
    out = sorted(seen.values(), key=lambda m: (m['close_time'], m['ticker']))
    kalshi._write_cache(path, out)
    return out


def market_candles(series: str, m: dict, cutoff: int) -> list[list]:
    """[[end_ts, bid, ask, volume], ...] of one market's whole life, one row per candle."""
    o, c = _ts(m['open_time']), _ts(m['close_time'])
    settled_at = _ts(m['settlement_ts']) if m.get('settlement_ts') else c
    t = urllib.parse.quote(m['ticker'], safe='')
    paths = [f'/historical/markets/{t}/candlesticks', f'/series/{series}/markets/{t}/candlesticks']
    if settled_at >= cutoff:
        paths.reverse()
    for path in paths:
        rows: dict[int, list] = {}
        try:
            s = o
            while s < c:
                e = min(c, s + CHUNK_MINUTES * MINUTE)
                d = kalshi.get(path, {'start_ts': s, 'end_ts': e, 'period_interval': 1})
                for x in d.get('candlesticks') or []:
                    sc = kalshi._slim_candle(x)
                    rows[int(sc['t'])] = [int(sc['t']), sc['bid'], sc['ask'], sc['vol']]
                s = e
        except RuntimeError as err:
            if '404' not in str(err):
                raise
            continue
        return [rows[k] for k in sorted(rows)]
    return []


def event_candles(series: str, event: str, markets: list[dict], cutoff: int) -> dict[str, list[list]]:
    path = CACHE / 'candles' / series / f'{event}.json.gz'
    if path.exists():
        try:
            return json.loads(gzip.decompress(path.read_bytes()))
        except (gzip.BadGzipFile, EOFError, zlib.error, ValueError):
            pass  # an unreadable cache file (a hard reset zero-fills it) counts as missing: download again
    out = {m['ticker']: market_candles(series, m, cutoff) for m in markets}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_bytes(gzip.compress(json.dumps(out, separators=(',', ':')).encode()))
    tmp.replace(path)
    return out


def games(window, cutoff: int, series_sport: dict[str, str]) -> list[dict]:
    """Events with two or three settled markets closing inside the window."""
    out = []
    for s in sorted(series_sport):
        by_event: dict[str, list[dict]] = {}
        for m in settled(s, window, cutoff):
            by_event.setdefault(m['event_ticker'], []).append(m)
        for ev, ms in sorted(by_event.items()):
            if len(ms) in (2, 3):
                out.append({'event': ev, 'series': s, 'sport': series_sport[s],
                            'markets': sorted(ms, key=lambda m: m['ticker']),
                            'close': max(m['close_time'] for m in ms)})
    return out


# ---------------------------------------------------------------- one game

class Panel:
    """One game's markets on a common minute grid: standing quotes, mids, jumps, volume and the favourite at t - 2."""

    def __init__(self, markets: list[dict], candles: dict[str, list[list]]):
        self.markets = sorted(markets, key=lambda m: m['ticker'])
        ts = [r[0] for m in self.markets for r in candles.get(m['ticker']) or []]
        k = len(self.markets)
        if not ts:
            self.grid = np.array([], dtype=np.int64)
        else:
            lo, hi = min(ts) // MINUTE * MINUTE, max(ts) // MINUTE * MINUTE
            self.grid = np.arange(lo, hi + QUOTE_AGE + MINUTE, MINUTE, dtype=np.int64)
        n = len(self.grid)
        self.bid, self.ask = np.full((k, n), np.nan), np.full((k, n), np.nan)
        self.vol = np.zeros((k, n))
        for i, m in enumerate(self.markets):
            rows = candles.get(m['ticker']) or []
            if not rows or not n:
                continue
            arr = np.array([[r[0], np.nan if r[1] is None else r[1], np.nan if r[2] is None else r[2], r[3] or 0.0]
                            for r in rows], dtype=float)
            ct = arr[:, 0]
            idx = np.searchsorted(ct, self.grid, side='right') - 1
            have = idx >= 0
            j = np.where(have, idx, 0)
            fresh = have & (self.grid - ct[j] <= QUOTE_AGE)
            b, a = arr[j, 1], arr[j, 2]
            with np.errstate(invalid='ignore'):
                ok = fresh & np.isfinite(b) & np.isfinite(a) & (b > 0) & (a < 1) & (a >= b) & (a - b <= MAX_SPREAD + EPS)
            self.bid[i] = np.where(ok, b, np.nan)
            self.ask[i] = np.where(ok, a, np.nan)
            pos = ((ct // MINUTE * MINUTE) - self.grid[0]) // MINUTE
            inside = (pos >= 0) & (pos < n)
            np.add.at(self.vol[i], pos[inside].astype(int), arr[inside, 3])
        self.mid = (self.bid + self.ask) / 2
        self.jump = np.full((k, n), np.nan)
        if n > JUMP_LAG:
            self.jump[:, JUMP_LAG:] = self.mid[:, JUMP_LAG:] - self.mid[:, :-JUMP_LAG]
        self.fav = np.full(n, -1, dtype=int)
        if n > JUMP_LAG and k:
            prev = np.where(np.isfinite(self.mid[:, :-JUMP_LAG]), self.mid[:, :-JUMP_LAG], -np.inf)
            top = prev.max(axis=0)
            ties = (np.abs(prev - top) <= EPS).sum(axis=0)
            fav = np.where(np.isfinite(top) & (ties == 1), prev.argmax(axis=0), -1)
            self.fav[JUMP_LAG:] = fav

    def entry(self, k: int, e: int, buy_yes: bool, slip: float) -> float | None:
        """The price paid at grid minute ``e`` (None when there is no quote there)."""
        if e >= len(self.grid):
            return None
        b, a = self.bid[k, e], self.ask[k, e]
        if not (np.isfinite(b) and np.isfinite(a)):
            return None
        return float(a + slip) if buy_yes else float(1 - b + slip)

    def won(self, k: int, buy_yes: bool) -> float:
        return float((self.markets[k]['result'] == 'yes') == buy_yes)


def in_band(price: float) -> bool:
    return BAND[0] - EPS <= price <= BAND[1] + EPS


def first_trade(p: Panel, J: float, arm: str, lag: int = ENTRY_LAG, slip: float = SLIP) -> tuple[dict | None, dict]:
    """The rule's one trade on a game (or None) and the counts of the jumps it skipped."""
    kind, way = ARMS[arm]
    skipped = {'no_quote': 0, 'band': 0}
    if not len(p.grid):
        return None, skipped
    a = np.round(np.abs(np.nan_to_num(p.jump, nan=0.0)), 6)
    elig = np.where(a >= J - EPS, a, -1.0)
    kk = elig.argmax(axis=0)                          # largest |jump|, then the lowest ticker (markets sorted)
    best = elig.max(axis=0)
    for n in np.nonzero((best >= 0) & (p.fav >= 0))[0]:
        k = int(kk[n])
        d = float(p.jump[k, n])
        up = d > 0
        expected = (k == p.fav[n]) == up
        if (kind == 'expected') != expected:
            continue
        buy_yes = up if way == 'toward' else not up
        price = p.entry(k, n + lag, buy_yes, slip)
        if price is None:
            skipped['no_quote'] += 1
            continue
        if not in_band(price):
            skipped['band'] += 1
            continue
        e = n + lag
        vol5 = float(p.vol[k, e + 1:e + 1 + CAPACITY_MINUTES].sum())
        fee = stressed_fee(price)
        won = p.won(k, buy_yes)
        return {'n': int(n), 'k': k, 'ticker': p.markets[k]['ticker'], 'side': 'yes' if buy_yes else 'no',
                'jump': d, 'favourite': bool(k == p.fav[n]), 'jump_ts': int(p.grid[n]), 'entry_ts': int(p.grid[e]),
                'price': price, 'fee': fee, 'won': won, 'pnl': won - price - fee,
                'size': min(CAPACITY_SHARE * vol5, CAPACITY_MAX),
                'close_ts': _ts(p.markets[k]['close_time'])}, skipped
    return None, skipped


def control(p: Panel, trade: dict, lag: int = ENTRY_LAG, slip: float = SLIP) -> dict | None:
    """The same market and side at the first minute >= 10 minutes after the jump with |jump| < 2c and an entry in band."""
    k, buy_yes = trade['k'], trade['side'] == 'yes'
    j = p.jump[k]
    with np.errstate(invalid='ignore'):
        quiet = np.isfinite(j) & (np.abs(j) < CONTROL_JUMP - EPS)
    for n in np.nonzero(quiet)[0]:
        if n < trade['n'] + CONTROL_GAP:
            continue
        price = p.entry(k, n + lag, buy_yes, slip)
        if price is None or not in_band(price):
            continue
        fee = stressed_fee(price)
        won = p.won(k, buy_yes)
        return {'n': int(n), 'price': price, 'pnl': won - price - fee}
    return None


def configs(cfg: dict) -> list[dict]:
    """The four grid rules (trials), then the secondary views the toml names (not trials)."""
    out = [{'set': 'grid', 'J': J, 'arm': arm, 'lag': ENTRY_LAG, 'slip': SLIP} for J in cfg['J'] for arm in cfg['arms']]
    out += [{'set': 'entry_t+2', 'J': J, 'arm': arm, 'lag': 2, 'slip': SLIP} for J in cfg['J'] for arm in cfg['arms']]
    out += [{'set': 'mirror', 'J': J, 'arm': MIRROR[arm], 'lag': ENTRY_LAG, 'slip': SLIP} for J in cfg['J'] for arm in cfg['arms']]
    out += [{'set': 'no_1c', 'J': J, 'arm': arm, 'lag': ENTRY_LAG, 'slip': 0.0} for J in cfg['J'] for arm in cfg['arms']]
    return out


def key(c: dict) -> str:
    return f"{c['set']}|J={c['J']:.2f}|{c['arm']}"


def game_rows(g: dict, candles: dict[str, list[list]], rules: list[dict]) -> tuple[list[dict], dict]:
    p = Panel(g['markets'], candles)
    rows, skipped = [], {}
    for c in rules:
        t, sk = first_trade(p, c['J'], c['arm'], c['lag'], c['slip'])
        skipped[key(c)] = sk
        if t is None:
            continue
        ctl = control(p, t, c['lag'], c['slip'])
        rows.append({'rule': key(c), 'event': g['event'], 'series': g['series'], 'sport': g['sport'],
                     'ways': len(g['markets']), 'date': datetime.fromtimestamp(t['close_ts'], timezone.utc).date().isoformat(),
                     **{k: v for k, v in t.items() if k not in ('n', 'k')},
                     'control_pnl': None if ctl is None else ctl['pnl'], 'control_price': None if ctl is None else ctl['price']})
    return rows, skipped


# ---------------------------------------------------------------- the sample

def coverage(gs: list[dict], has: dict[str, bool], window) -> dict:
    """Per close month: games and the share whose candles are missing; the dev start the toml's floor gives."""
    months: dict[str, list[int]] = {}
    for g in gs:
        mth = g['close'][:7]
        months.setdefault(mth, [0, 0])
        months[mth][0] += 1
        months[mth][1] += 0 if has[g['event']] else 1
    first = pd.Period(window[0][:7], 'M')
    last = pd.Period(window[1][:7], 'M')
    table = {str(m): {'games': months.get(str(m), [0, 0])[0], 'missing': months.get(str(m), [0, 0])[1]}
             for m in pd.period_range(first, last, freq='M')}
    start = None
    for m, v in table.items():
        v['share_missing'] = (v['missing'] / v['games']) if v['games'] else 1.0
        if start is None and v['games'] and v['share_missing'] <= 0.5:
            start = m
    remaining = 0 if start is None else len(pd.period_range(pd.Period(start, 'M'), last, freq='M'))
    return {'months': table, 'start_month': start, 'months_left': remaining}


def build(window, cfg: dict, workers: int = 4, floor: bool = False) -> tuple[pd.DataFrame, dict]:
    cut = kalshi.get('/historical/cutoff')
    cutoff = _ts(cut.get('market_settled_ts') or cut['trades_created_ts'])
    series_sport = game_series()
    t0 = time.time()
    gs = games(window, cutoff, series_sport)
    print(f'  {len(gs)} games in {len(series_sport)} series, {time.time() - t0:.0f}s {kalshi.STATS}', flush=True)
    rules = configs(cfg)

    def one(g):
        return g, event_candles(g['series'], g['event'], g['markets'], cutoff)

    has, per_game = {}, {}
    with ThreadPoolExecutor(workers) as ex:
        for i, (g, cd) in enumerate(ex.map(one, gs)):
            has[g['event']] = any(cd.get(m['ticker']) for m in g['markets'])
            per_game[g['event']] = game_rows(g, cd, rules)
            if (i + 1) % 500 == 0:
                print(f'  candles: {i + 1}/{len(gs)} games, {kalshi.STATS} {time.time() - t0:.0f}s', flush=True)
    cov = coverage(gs, has, window)
    start = window[0]
    if floor and cov['start_month'] and cov['start_month'] > window[0][:7]:
        start = cov['start_month'] + '-01'
    kept = [g for g in gs if g['close'][:10] >= start]
    rows, skipped = [], {key(c): {'no_quote': 0, 'band': 0} for c in rules}
    for g in kept:
        r, sk = per_game[g['event']]
        rows += r
        for kk, v in sk.items():
            for a, b in v.items():
                skipped[kk][a] += b
    df = pd.DataFrame(rows)
    sample = {'window': list(window), 'effective_start': start, 'games': len(kept), 'games_listed': len(gs),
              'games_with_candles': sum(has[g['event']] for g in kept),
              'by_ways': {str(w): sum(len(g['markets']) == w for g in kept) for w in (2, 3)},
              'by_sport': dict(sorted(pd.Series([g['sport'] for g in kept]).value_counts().items())) if kept else {},
              'series': len({g['series'] for g in kept}), 'coverage': cov, 'skipped': skipped,
              'requests': dict(kalshi.STATS)}
    return df, sample


# ---------------------------------------------------------------- stats

def bankroll(r: pd.DataFrame, days: float) -> dict:
    """$10,000, each trade at capacity size limited by free cash; capital locked from entry to settlement."""
    cash, locked, pnl, used = BANKROLL, [], 0.0, 0
    for t in r.sort_values(['entry_ts', 'event']).itertuples():
        still = []
        for close_ts, back in locked:
            if close_ts <= t.entry_ts:
                cash += back
            else:
                still.append((close_ts, back))
        locked = still
        cost = t.price + t.fee
        size = min(t.size, max(cash, 0.0) / cost) if cost > 0 else 0.0
        if size <= 0:
            continue
        used += 1
        cash -= size * cost
        locked.append((t.close_ts, size * t.won))
        pnl += size * t.pnl
    ret = pnl / BANKROLL
    return {'net_usd': pnl, 'return': ret, 'return_ann': ret * 365 / days if days > 0 else None, 'trades_sized': used}


def stats(r: pd.DataFrame, days: float) -> dict:
    out = {'trades': len(r), 'games': int(r['event'].nunique()) if len(r) else 0}
    if len(r) < 2:
        return out
    x = r['pnl'].to_numpy(float)
    w = np.ones(len(x))
    c = r[r['control_pnl'].notna()]
    cx = c['control_pnl'].to_numpy(float)
    size = r['size'].to_numpy(float)
    out.update({'mean_pnl': float(x.mean()), 't_event': wcluster_t(x, w, r['event']), 't_date': wcluster_t(x, w, r['date']),
                'win_rate': float(r['won'].mean()), 'mean_price': float(r['price'].mean()), 'mean_fee': float(r['fee'].mean()),
                'mean_abs_jump': float(r['jump'].abs().mean()),
                'cap_weighted_pnl': float((size * x).sum() / size.sum()) if size.sum() > 0 else None,
                'mean_size': float(size.mean()),
                'control': {'n': len(c), 'mean_pnl': float(cx.mean()) if len(c) else None,
                            't_event': wcluster_t(cx, np.ones(len(cx)), c['event']) if len(c) > 1 else None},
                'bankroll': bankroll(r, days)})
    out['beats_control'] = bool(len(c) and out['mean_pnl'] > out['control']['mean_pnl'])
    return out


def window_days(sample: dict) -> float:
    lo, hi = _window_ts((sample['effective_start'], sample['window'][1]))
    return (hi - lo) / DAY


def rule_stats(df: pd.DataFrame, c: dict, days: float, skipped: dict) -> dict:
    r = df[df['rule'] == key(c)] if len(df) else df
    return {'J': c['J'], 'arm': c['arm'], 'set': c['set'], 'skipped': skipped.get(key(c))} | stats(r, days)


def evaluate(df: pd.DataFrame, cfg: dict, sample: dict) -> dict:
    days = window_days(sample)
    rules = configs(cfg)
    out = {s: [rule_stats(df, c, days, sample['skipped']) for c in rules if c['set'] == s]
           for s in ('grid', 'entry_t+2', 'mirror', 'no_1c')}
    grid = [c for c in rules if c['set'] == 'grid']
    if len(df):
        out['by_ways'] = [{'ways': w} | rule_stats(df[df['ways'] == w], c, days, {}) for c in grid for w in (2, 3)]
        out['by_sport'] = [{'sport': s} | rule_stats(x, c, days, {}) for c in grid
                           for s, x in sorted(df.groupby('sport'), key=lambda kv: kv[0])
                           if (x['rule'] == key(c)).sum() >= 20]
        out['by_league'] = [{'league': s} | rule_stats(x, c, days, {}) for c in grid
                            for s, x in sorted(df.groupby('series'), key=lambda kv: kv[0])
                            if (x['rule'] == key(c)).sum() >= 50]
    return out


def select(grid: list[dict], min_trades: int) -> dict | None:
    ok = [g for g in grid if g['trades'] >= min_trades and isinstance(g.get('t_event'), float) and math.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def dev_go(sel: dict | None) -> bool:
    """The selected rule goes to the holdout only with dev net > 0, event t >= 2 and a mean above its control's."""
    return bool(sel and sel.get('mean_pnl', 0) > 0 and sel.get('t_event', 0) >= 2 and sel.get('beats_control'))


def verdict(hold: dict, cash: float | None, min_games: int) -> tuple[str, str]:
    if hold.get('games', 0) < min_games:
        return 'inconclusive', f"The selected rule traded only {hold.get('games', 0)} holdout games (needs {min_games})."
    bar = None if cash is None else cash + CASH_SPREAD
    ann = (hold.get('bankroll') or {}).get('return_ann')
    if (hold.get('mean_pnl', 0) > 0 and hold.get('t_event', 0) >= FAMILY_T and hold.get('t_date', 0) >= 2
            and bar is not None and ann is not None and ann >= bar):
        return 'edge', (f'The dev-selected rule clears the holdout bar: net > 0, event t >= {FAMILY_T}, date t >= 2 '
                        'and the bankroll return above the T-bill + 2%.')
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after the stressed fee and 1c.'


# ---------------------------------------------------------------- run

def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict, provenance) -> None:
    """Every grid rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'J': g['J'], 'arm': g['arm']}, 'start': window[0], 'end': window[1],
                             'trades': g['trades'], 'events': g['games'], 'mean_pnl': g.get('mean_pnl'),
                             't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'control_mean_pnl': (g.get('control') or {}).get('mean_pnl'),
                             'roc_ann': (g.get('bankroll') or {}).get('return_ann')} for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS, default=float)


def develop(cfg: dict, workers: int = 4) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    df, sample = build(tuple(cfg['dev']), cfg, workers, floor=True)
    res = {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample}, 'holdout': None}
    if sample['coverage']['months_left'] < 3:  # the toml's feasibility stop: no trial, holdout never read
        res['verdict'] = 'inconclusive'
        res['summary'] = {'verdict_reason': 'Inconclusive before any outcome: fewer than three dev months have 1-minute '
                                            'candles for at least half their games; the holdout is not read.'}
        return res
    ev = evaluate(df, cfg, sample)
    append_trials(ev['grid'], [sample['effective_start'], cfg['dev'][1]], at,
                  {'trades': df, 'sample': {k: v for k, v in sample.items() if k != 'requests'}}, provenance)
    sel = select(ev['grid'], cfg['min_dev_trades'])
    go = dev_go(sel)
    res['rules'] = {**ev, 'selected': sel, 'go_holdout': go}
    if sel is None:
        res['verdict'] = 'no edge'
        reason = f"FAIL on the development window, holdout not looked at: no rule reached {cfg['min_dev_trades']} trades."
    else:
        desc = (f"J = {sel['J']:.2f} {sel['arm']}, {sel['trades']} trades / {sel['games']} games, "
                f"{100 * sel['mean_pnl']:+.2f}c per contract, event t {sel['t_event']:.2f}, date t {sel['t_date']:.2f}, "
                f"control {100 * (sel['control']['mean_pnl'] or 0):+.2f}c")
        if go:
            reason = f'Development window only; the holdout has not been looked at. Dev-selected rule: {desc}.'
        else:
            res['verdict'] = 'no edge'
            reason = (f'FAIL on the development window, holdout not looked at: the dev-selected rule ({desc}) needs '
                      'net > 0, event t >= 2 and a mean above its no-jump control.')
    res['summary'] = {'verdict_reason': reason}
    return res


def holdout(res: dict, cfg: dict, force: bool, workers: int = 4) -> dict:
    sel = (res.get('rules') or {}).get('selected')
    if not sel or not res['rules'].get('go_holdout'):
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule cleared the develop bar; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    df, sample = build(tuple(cfg['holdout']), cfg, workers, floor=False)   # the holdout is never moved
    c = {'set': 'grid', 'J': sel['J'], 'arm': sel['arm'], 'lag': ENTRY_LAG, 'slip': SLIP}
    hold = rule_stats(df, c, window_days(sample), sample['skipped'])
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash, cfg['min_holdout_games'])
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD, 'cash_reason': cash_err,
                      'diagnostics': evaluate(df, cfg, sample)}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


def _c(x, nd=2) -> str:
    return '—' if x is None or (isinstance(x, float) and not math.isfinite(x)) else f'{x:.{nd}f}'


def _row(g: dict, label: str | None = None) -> str:
    name = label or f"{g['J']:.2f} | {g['arm']}"
    if 'mean_pnl' not in g:
        return f"| {name} | {g['trades']} | {g['games']} | — | — | — | — | — | — | — |"
    ctl_mean = g['control']['mean_pnl']
    ctl = '—' if ctl_mean is None else f'{100 * ctl_mean:+.2f}c'
    ann = (g.get('bankroll') or {}).get('return_ann')
    return (f"| {name} | {g['trades']} | {g['games']} | {100 * g['mean_pnl']:+.2f}c | {_c(g['t_event'])} | {_c(g['t_date'])} | "
            f"{g['win_rate']:.1%} | {g['mean_price']:.3f} | {ctl} ({g['control']['n']}) | "
            f"{'—' if ann is None else f'{ann:+.1%}'} |")


COLUMNS = 'trades | games | net/contract | t (event) | t (date) | win | price | control (n) | bankroll ann. |'
RULE = '---:|---:|---:|---:|---:|---:|---:|---:|---:|'


def _table(rows: list[dict], label: str | None = None) -> list[str]:
    if label is None:
        return [f'| J | arm | {COLUMNS}', f'|---|---|{RULE}'] + [_row(g) for g in rows]
    return ([f'| {label} | J | arm | {COLUMNS}', f'|---|---|---|{RULE}'] +
            [_row(g, f"{g[label]} | {g['J']:.2f} | {g['arm']}") for g in rows])


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    cov = d['coverage']
    lines = ['# Kalshi in-play game-winner response to a jump (Choi & Hui 2014)', '',
             f"**{res['summary']['verdict_reason']}**", '',
             f"Experiment `lab/experiments/{EXPERIMENT}.toml` (#2630). Sample: {d['games']} games with two or three settled "
             f"markets in {d['series']} Sports *GAME series, closing {d['effective_start']}..{d['window'][1]} "
             f"({d['by_ways']} by number of markets), {d['games_with_candles']} with 1-minute candles. "
             f"Production public tape only (ADR 0026).", '',
             '1-minute candle coverage by close month (feasibility, read before any outcome):', '',
             '| month | games | missing | share missing |', '|---|---:|---:|---:|']
    lines += [f"| {m} | {v['games']} | {v['missing']} | {v['share_missing']:.1%} |" for m, v in cov['months'].items()]
    if 'rules' not in res:
        path.write_text('\n'.join(lines) + '\n')
        return
    r = res['rules']
    lines += ['', 'Costs: entry at the t + 1 minute standing quote plus 1c, the stressed taker fee ceil(0.07 P (1 - P)) to '
              'the cent on every series, held to settlement. Net is per contract, equal weight per trade; t is clustered on '
              'the game and on the close UTC date. The control is the same market and side at the first quiet minute '
              '(|jump| < 2c) at least 10 minutes later. The bankroll is $10,000 at capacity size (min(10% of the next 5 '
              'minutes of volume, 100) contracts), annualized by calendar days.', '',
              '## The four rules on the development window (every row is a trial)', ''] + _table(r['grid'])
    lines += ['', 'Skipped jumps (no quote at entry / price outside 0.10-0.90): ' +
              '; '.join(f"J={g['J']:.2f} {g['arm']}: {g['skipped']['no_quote']} / {g['skipped']['band']}" for g in r['grid'])]
    for s, title in (('entry_t+2', 'Entry at t + 2 minutes'), ('mirror', "The other arm's mirror"),
                     ('no_1c', 'The same rules without the 1c')):
        lines += ['', f'## {title} (dev, not trials)', ''] + _table(r[s])
    if r.get('by_ways'):
        lines += ['', '## Two-way and three-way games apart (dev, not trials)', ''] + _table(r['by_ways'], 'ways')
    if r.get('by_sport'):
        lines += ['', '## By sport, >= 20 trades (dev, not trials)', ''] + _table(r['by_sport'], 'sport')
    if r.get('by_league'):
        lines += ['', '## By league, >= 50 trades (dev, not trials)', ''] + _table(r['by_league'], 'league')
    h = res.get('holdout')
    if h:
        hd = res['sample']['holdout']
        lines += ['', '## Holdout (one look)', '',
                  f"{hd['games']} games, {hd['window'][0]}..{hd['window'][1]}; mean 13-week T-bill "
                  f"{_c(h['cash_rate'], 4)}, cash bar {_c(h['cash_bar'], 4)}.", ''] + _table([h['selected']])
    lines += ['', '## Caveats', '',
              '- Candles carry the top of book at each minute end, not depth; capacity is a volume share, not a fill.',
              '- No start-time field: a pre-game jump counts too (the toml).',
              '- Family: this file and `kalshi-event-news-drift` test one effect; its holdout needs event t >= 2.24.']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog=f'python -m lab.research.studies.{STUDY}')
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule')
    ap.add_argument('--force', action='store_true', help='re-run a holdout look (recorded as contaminated)')
    ap.add_argument('--workers', type=int, default=4, help='parallel candle downloads (the rate limit is shared)')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    path = RESULTS / f'{STUDY}.json'
    res = holdout(json.loads(path.read_text()), cfg, args.force, args.workers) if args.holdout else develop(cfg, args.workers)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])


if __name__ == '__main__':
    main()
