"""Kalshi hourly BTC/ETH brackets vs a lognormal probability from production spot/perp/implied vol.

    python -m lab.research.studies.kalshi_crypto_vol [--rps 5] [--holdout] [--force]   # without --holdout: discovery only

Experiment ``lab/experiments/kalshi-crypto-vol-fair.toml`` (pre-registered). A production-data re-check of
the ``crypto_fair`` scanner's model; the scanner's live signals were scored on demo fills and in the paper
book, never through a dev/holdout study.

* Markets: every settled KXBTCD, KXETHD (above/below) and KXBTC, KXETH (range) market closing
  2026-07-27..2026-09-24 on Kalshi's public production API (the live endpoint after the historical cutoff).
* Decisions at 60/30/15 minutes before close. Level = Coinbase 1-minute close of the last bar that
  ended by the decision (<= 5 minutes old). Volatility per minute from 5-minute log returns completed
  by the decision: Coinbase 1h (12), 6h (72), 24h (288); Binance USD-M perp 24h (288); Deribit DVOL
  (the last hourly print completed by the decision). The window is chosen walk-forward by Brier on
  30-minute snapshot rows of the same coin that settled >= 5 minutes before the decision (>= 30 rows),
  else 6h, as the scanner does. Probability: ``lab.scanners.engine._prob`` (lognormal, zero drift).
* Strikes listed at the decision within 3 sigma (24h window) of the level, at most 20 nearest.
  Quote: the latest 1-minute candle ending at or before the decision within 60 minutes; two-sided.
* Stressed costs: YES at ask + 1c or NO at 1 - bid + 1c, plus the taker fee ceil(0.07 P (1-P)) to the
  cent for a 1-contract order. Edge is measured at the stressed price. One trade per market: the first
  horizon (60, 30, 15) whose edge >= theta, price within 2c..98c.
* Split: the first 60% of event dates (UTC close date) are discovery. theta in {0.03, 0.06, 0.10}
  (appended to ``results/trials.jsonl``); the highest discovery event-clustered t with >= 100 trades is
  looked at once on the holdout.
* Bar: holdout net > 0 per contract, >= 50 independent events, event- and date-clustered t >= 2.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from bisect import bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import registry
from lab.predmarkets import kalshi
from lab.scanners import engine as scanners
from lab.predmarkets.event_match import stressed_fee
from lab.research.studies import kalshi_assets as ka
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd
from lab.research.studies.kalshi_weather import cluster_t

EXPERIMENT = 'kalshi-crypto-vol-fair'
STUDY = 'kalshi_crypto_vol'
EXP = registry.Experiment.load(EXPERIMENT)
SERIES = {'KXBTCD': 'BTC', 'KXETHD': 'ETH', 'KXBTC': 'BTC', 'KXETH': 'ETH'}
START, END = EXP.dev[0], '2026-09-25'
HORIZONS = (60, 30, 15)
SNAPSHOT_H = 30
LOOKBACK_MIN = 60
MAX_STRIKES = 20
BAND_SIGMAS = 3.0
FRESH_MIN = 5
MIN_SNAPSHOTS = 30
DEFAULT_WINDOW = '6h'
WINDOWS = {'1h': ('coinbase', 12), '6h': ('coinbase', 72), '24h': ('coinbase', 288), 'perp24h': ('binance', 288)}
ALL_WINDOWS = tuple(WINDOWS) + ('dvol',)
THETAS = tuple(EXP.grid['theta'])
SPREAD_STRESS = 0.01
MIN_TRADES, MIN_EVENTS = 100, 50
DISCOVERY_FRAC = 0.6


# ---------------------------------------------------------------- inputs (production, public)

class Tape:
    """1-minute closes of one source with O(log n) lookups: price at t and 5-minute return stdevs before t."""

    def __init__(self, closes: pd.Series):
        closes = closes.dropna().sort_index()
        self.t = (closes.index.as_unit('ns').asi8 // 10**9).astype(np.int64)   # bar start, seconds
        self.c = closes.to_numpy(float)
        five = closes.resample('5min', label='left', closed='left').last().dropna()
        r = np.log(five / five.shift(1)).dropna()
        self.rt = (r.index.as_unit('ns').asi8 // 10**9).astype(np.int64) + 300  # bucket end
        self.r = r.to_numpy(float)
        self.cs = np.concatenate([[0], np.cumsum(self.r)])
        self.cs2 = np.concatenate([[0], np.cumsum(self.r ** 2)])

    def price_at(self, t: int, fresh_min: float = FRESH_MIN) -> float | None:
        i = int(np.searchsorted(self.t, t - 60, side='right')) - 1   # bar ended by t
        if i < 0 or t - 60 - self.t[i] > fresh_min * 60:
            return None
        return float(self.c[i])

    def sigma(self, t: int, n: int) -> float | None:
        """Per-minute sigma from the last n 5-minute returns whose bucket ended by t (population sd)."""
        j = int(np.searchsorted(self.rt, t, side='right'))
        k = j - n
        if k < 0 or n < 6:
            return None
        s, s2 = self.cs[j] - self.cs[k], self.cs2[j] - self.cs2[k]
        var = max(s2 / n - (s / n) ** 2, 0.0)
        return math.sqrt(var) / math.sqrt(5) if var > 0 else None


def dvol_sigma(dv: pd.Series, t: int) -> float | None:
    """Per-minute sigma from the last DVOL hourly close completed by t."""
    ts = (dv.index.as_unit('ns').asi8 // 10**9) + 3600
    i = int(np.searchsorted(ts, t, side='right')) - 1
    if i < 0 or t - ts[i] > 3 * 3600:
        return None
    return float(dv.iloc[i]) / 100 / math.sqrt(525600)


def quote_at(candles: list[dict], t: int, lookback_min: int = LOOKBACK_MIN) -> tuple[float | None, float | None, float]:
    best, vol = None, 0.0
    for c in candles:
        if t - lookback_min * 60 <= c['t'] <= t:
            vol += c.get('vol') or 0.0
            if best is None or c['t'] > best['t']:
                best = c
    return (best['bid'], best['ask'], vol) if best else (None, None, vol)


def strike_of(m: dict) -> float | None:
    if m.get('strike_type') == 'between' and m.get('floor_strike') and m.get('cap_strike'):
        return (m['floor_strike'] + m['cap_strike']) / 2
    k = m.get('floor_strike') if m.get('floor_strike') is not None else m.get('cap_strike')
    return k if k and k > 0 else None


# ---------------------------------------------------------------- observations

def decisions(markets: dict[str, list[dict]], tapes: dict, dvols: dict) -> tuple[list[dict], dict]:
    out, skipped = [], defaultdict(int)
    for series, coin in SERIES.items():
        events = defaultdict(list)
        for m in markets[series]:
            events[m['event_ticker']].append(m)
        for ev, ms in events.items():
            close = ka._ts(ms[0]['close_time'])
            for h in HORIZONS:
                t = close - h * 60
                listed = [m for m in ms if not m.get('open_time') or ka._ts(m['open_time']) <= t]
                if not listed:
                    skipped['not_listed'] += 1
                    continue
                level = tapes[('coinbase', coin)].price_at(t)
                if not level:
                    skipped['stale_level'] += 1
                    continue
                sig = {}
                for w, (src, n) in WINDOWS.items():
                    s = tapes[(src, coin)].sigma(t, n)
                    if s:
                        sig[w] = s
                dv = dvol_sigma(dvols[coin], t)
                if dv:
                    sig['dvol'] = dv
                if '24h' not in sig:
                    skipped['no_vol'] += 1
                    continue
                width = BAND_SIGMAS * sig['24h'] * math.sqrt(h)
                ranked = sorted(((abs(math.log(k / level)), m) for m in listed if (k := strike_of(m))), key=lambda x: x[0])
                chosen = [m for d, m in ranked if d <= width][:MAX_STRIKES]
                if not chosen:
                    skipped['no_strike_in_band'] += 1
                    continue
                out.append({'series': series, 'coin': coin, 'event': ev, 'close': close, 'horizon': h, 't': t, 'level': level,
                            'sig': sig, 'markets': chosen, 'date': datetime.fromtimestamp(close, timezone.utc).date().isoformat()})
    return out, dict(skipped)


def observations(decs: list[dict], workers: int = 4) -> tuple[pd.DataFrame, dict]:
    by_event = defaultdict(list)
    for d in decs:
        by_event[(d['series'], d['event'])].append(d)
    skipped = defaultdict(int)

    def fetch(key):
        series, ev = key
        ds = by_event[key]
        tickers = sorted({m['ticker'] for d in ds for m in d['markets']})
        try:
            return key, ka.event_candles(series, ev, tickers, min(d['t'] for d in ds) - LOOKBACK_MIN * 60, max(d['t'] for d in ds))
        except Exception as e:  # noqa: BLE001 - recorded, the event is skipped
            print(f'  candles failed {ev}: {e}', flush=True)
            return key, None

    rows, done = [], 0
    with ThreadPoolExecutor(workers) as pool:
        for key, cndl in pool.map(fetch, list(by_event)):
            done += 1
            if done % 500 == 0:
                print(f'  candles {done}/{len(by_event)} events, {kalshi.STATS["requests"]} requests', flush=True)
            if cndl is None:
                skipped['candle_error'] += 1
                continue
            for d in by_event[key]:
                for m in d['markets']:
                    bid, ask, vol = quote_at(cndl.get(m['ticker']) or [], d['t'])
                    row = {k: d[k] for k in ('series', 'coin', 'event', 'close', 'horizon', 't', 'level', 'date')}
                    row |= {'ticker': m['ticker'], 'strike_type': m['strike_type'], 'floor': m.get('floor_strike'),
                            'cap': m.get('cap_strike'), 'y': 1.0 if m['result'] == 'yes' else 0.0, 'bid': bid, 'ask': ask,
                            'vol60': vol, 'settled_value': m.get('expiration_value')}
                    for w in ALL_WINDOWS:
                        s = d['sig'].get(w)
                        row[f'p_{w}'] = scanners._prob(m, d['level'], s, d['horizon']) if s else None
                    rows.append(row)
    df = pd.DataFrame(rows)
    df['two_sided'] = (df['bid'] > 0) & (df['ask'] > df['bid']) & (df['ask'] < 1)
    df['mid'] = np.where(df['two_sided'], (df['bid'] + df['ask']) / 2, np.nan)
    df['spread'] = np.where(df['two_sided'], df['ask'] - df['bid'], np.nan)
    return df, dict(skipped)


def choose_windows(df: pd.DataFrame) -> pd.Series:
    """Walk-forward window per row: lowest Brier on 30-minute snapshot rows of the same coin whose market
    settled >= 5 minutes before the decision; DEFAULT_WINDOW until MIN_SNAPSHOTS exist."""
    chosen = pd.Series(DEFAULT_WINDOW, index=df.index, dtype=object)
    for coin, g in df.groupby('coin'):
        snaps = g[g['two_sided'] & (g['horizon'] == SNAPSHOT_H)].sort_values('close')
        closes = snaps['close'].to_numpy()
        cum = {}
        for w in ALL_WINDOWS:
            p = snaps[f'p_{w}']
            err = ((p - snaps['y']) ** 2).where(p.notna(), 0.0).to_numpy(float)
            cnt = p.notna().to_numpy(float)
            cum[w] = (np.concatenate([[0], np.cumsum(err)]), np.concatenate([[0], np.cumsum(cnt)]))
        for i, t in zip(g.index, g['t'].to_numpy()):
            j = bisect_right(closes, t - 300)
            best = None
            for w, (e, c) in cum.items():
                if c[j] >= MIN_SNAPSHOTS:
                    b = e[j] / c[j]
                    if best is None or b < best[0]:
                        best = (b, w)
            if best:
                chosen.at[i] = best[1]
    return chosen


def add_model(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df['window'] = choose_windows(df)
    p = np.full(len(df), np.nan)
    for w in ALL_WINDOWS:
        mask = (df['window'] == w).to_numpy()
        p[mask] = pd.to_numeric(df.loc[mask, f'p_{w}'], errors='coerce').to_numpy(float)
    df['p'] = p
    ask_s = df['ask'] + SPREAD_STRESS
    no_s = 1 - df['bid'] + SPREAD_STRESS
    fee_y = ask_s.map(lambda x: stressed_fee(min(max(x, 0.0), 1.0)) if pd.notna(x) else np.nan)
    fee_n = no_s.map(lambda x: stressed_fee(min(max(x, 0.0), 1.0)) if pd.notna(x) else np.nan)
    df['edge_yes'] = df['p'] - ask_s - fee_y
    df['edge_no'] = (1 - df['p']) - no_s - fee_n
    df['pnl_yes'] = df['y'] - ask_s - fee_y
    df['pnl_no'] = (1 - df['y']) - no_s - fee_n
    df['px_yes'], df['px_no'] = ask_s, no_s
    return df


def trades(df: pd.DataFrame, theta: float) -> pd.DataFrame:
    """One trade per market: the first horizon (60, 30, 15) with a stressed edge >= theta, 2c..98c."""
    q = df[df['two_sided'] & df['p'].notna()].copy()
    yes = q['edge_yes'] >= q['edge_no']
    q['side'] = np.where(yes, 'yes', 'no')
    q['edge'] = np.where(yes, q['edge_yes'], q['edge_no'])
    q['price'] = np.where(yes, q['px_yes'], q['px_no'])
    q['pnl'] = np.where(yes, q['pnl_yes'], q['pnl_no'])
    q = q[(q['edge'] >= theta) & q['price'].between(0.02, 0.98)]
    q = q.sort_values(['ticker', 'horizon'], ascending=[True, False]).drop_duplicates('ticker', keep='first')
    return q[['ticker', 'event', 'date', 'series', 'horizon', 'side', 'price', 'edge', 'pnl', 'p', 'mid', 'y', 'window', 'half',
              'vol60']].reset_index(drop=True)


def rule_stats(t: pd.DataFrame) -> dict:
    if t is None or t.empty:
        return {'trades': 0, 'events': 0, 'days': 0}
    return {'trades': int(len(t)), 'events': int(t['event'].nunique()), 'days': int(t['date'].nunique()),
            'mean_pnl': xc.r(float(t['pnl'].mean())), 'hit_rate': xc.r(float((t['pnl'] > 0).mean()), 3),
            't_event': xc.r(cluster_t(t['pnl'], t['event']), 2), 't_date': xc.r(cluster_t(t['pnl'], t['date']), 2),
            'mean_price': xc.r(float(t['price'].mean())), 'claimed_edge': xc.r(float(t['edge'].mean())),
            'median_contracts_60m_before': xc.r(float(t['vol60'].median()), 1),
            'by_series': {s: {'trades': int(len(g)), 'mean_pnl': xc.r(float(g['pnl'].mean())),
                              't_event': xc.r(cluster_t(g['pnl'], g['event']), 2)} for s, g in t.groupby('series')}}


def verdict(h: dict) -> tuple[str, str]:
    n, m = h.get('events', 0), h.get('mean_pnl')
    if n < MIN_EVENTS or m is None:
        return 'inconclusive', f'The selected rule traded only {n} independent holdout events (needs {MIN_EVENTS}).'
    if m > 0 and (h.get('t_event') or 0) >= 2 and (h.get('t_date') or 0) >= 2:
        return 'edge', 'Profitable on the holdout after stressed fees and a 1c spread, event- and date-clustered t >= 2.'
    if m <= 0:
        return 'no edge', 'The discovery-selected rule loses money on the holdout after stressed fees and a 1c spread.'
    return 'inconclusive', 'Holdout P&L is positive but not significant (event/date-clustered t < 2).'


def brier_table(df: pd.DataFrame) -> dict:
    out = {}
    q = df[df['two_sided'] & df['p'].notna()]
    for (half, h), g in q.groupby(['half', 'horizon']):
        diff = (g['p'] - g['y']) ** 2 - (g['mid'] - g['y']) ** 2
        tight = g[(g['spread'] <= 0.03) & g['mid'].between(0.05, 0.95)]
        dt = (tight['p'] - tight['y']) ** 2 - (tight['mid'] - tight['y']) ** 2
        out[f'{half}/{h}'] = {'quotes': int(len(g)), 'events': int(g['event'].nunique()),
                              'brier_model': xc.r(float(((g['p'] - g['y']) ** 2).mean())),
                              'brier_mid': xc.r(float(((g['mid'] - g['y']) ** 2).mean())),
                              'model_minus_mid': xc.r(float(diff.mean()), 5), 't_event': xc.r(cluster_t(diff, g['event']), 2),
                              'tight_quotes': int(len(tight)), 'tight_model_minus_mid': xc.r(float(dt.mean()), 5) if len(tight) else None,
                              'tight_t_event': xc.r(cluster_t(dt, tight['event']), 2) if len(tight) > 2 else None}
    return out


def write_markdown(res: dict) -> None:
    s, sel, h = res['sample'], res['rules']['selected_discovery'], res['holdout']['selected']
    lines = [f'# Kalshi hourly BTC/ETH vs production-vol fair value: {res["verdict"]}', '',
             f"**Verdict: {res['verdict']}.** {res['summary']['verdict_reason']}", '',
             f"Experiment `{EXPERIMENT}`. {s['events']:,} settled events, {s['observations']:,} market × horizon rows "
             f"({s['two_sided']:,} two-sided) closing {START}..2026-09-24; discovery dates < {s['split']}, holdout after. "
             f"Selected θ = **{res['rules']['selected']['theta']}** (max discovery event-t with ≥{MIN_TRADES} trades). Stressed: "
             'YES at ask + 1c or NO at 1 − bid + 1c, plus ceil(0.07·P·(1−P)) to the cent.', '',
             '| half | trades | events | days | hit | net ¢/contract | claimed edge ¢ | t (event) | t (date) | median contracts traded in prior hour |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name, x in (('discovery', sel), ('holdout', h)):
        lines.append(f"| {name} | {x.get('trades', 0)} | {x.get('events', 0)} | {x.get('days', 0)} | {x.get('hit_rate')} | "
                     f"{'—' if x.get('mean_pnl') is None else round(x['mean_pnl'] * 100, 2)} | "
                     f"{'—' if x.get('claimed_edge') is None else round(x['claimed_edge'] * 100, 2)} | {x.get('t_event')} | "
                     f"{x.get('t_date')} | {x.get('median_contracts_60m_before')} |")
    lines += ['', '## Every θ (discovery; holdout as a diagnostic, NOT used for selection)', '',
              '| θ | disc trades | disc net ¢ | disc t | holdout trades | holdout net ¢ | holdout t (event) |', '|---:|---:|---:|---:|---:|---:|---:|']
    for g, hh in zip(res['rules']['grid_discovery'], res['holdout']['grid_diagnostic']['rules']):
        lines.append(f"| {g['theta']} | {g.get('trades', 0)} | {'—' if g.get('mean_pnl') is None else round(g['mean_pnl'] * 100, 2)} | "
                     f"{g.get('t_event')} | {hh.get('trades', 0)} | {'—' if hh.get('mean_pnl') is None else round(hh['mean_pnl'] * 100, 2)} | "
                     f"{hh.get('t_event')} |")
    lines += ['', '## Model vs Kalshi mid (Brier, two-sided quotes; lower is better)', '',
              '| half/horizon | quotes | events | model | mid | model − mid (t) | tight quotes | tight model − mid (t) |',
              '|---|---:|---:|---:|---:|---:|---:|---:|']
    for k, x in res['brier'].items():
        lines.append(f"| {k} | {x['quotes']:,} | {x['events']} | {x['brier_model']} | {x['brier_mid']} | {x['model_minus_mid']} ({x['t_event']}) | "
                     f"{x['tight_quotes']:,} | {x['tight_model_minus_mid']} ({x['tight_t_event']}) |")
    lines += ['', f"Chosen volatility windows (share of rows): {res['windows']}. Level tracking vs Kalshi's settled value: {res['tracking']}.", '',
              '## Caveats', ''] + [f'- {c}' for c in res['caveats']]
    (xc.RESULTS / f'{STUDY}.md').write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--rps', type=float, default=5.0)
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule (needs HOLDOUT_REVIEW)')
    ap.add_argument('--force', action='store_true', help='re-run after a holdout look (recorded as contaminated)')
    ap.add_argument('--fetch-only', action='store_true', help='download markets, tapes and candles, then stop')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    out_json = xc.RESULTS / f'{STUDY}.json'
    previous = xc.guard_one_look(out_json, EXPERIMENT, args.force or args.fetch_only)
    kalshi.LIMITER = kalshi.RateLimiter(args.rps)
    t0 = time.time()
    provenance = registry.provenance_start()
    end_ts = ka._ts(END + 'T00:00:00Z')
    markets = {s: [m for m in ka.settled(s, START) if ka._ts(m['close_time']) < end_ts] for s in SERIES}
    print({s: len(v) for s, v in markets.items()}, flush=True)
    first = (pd.Timestamp(START) - pd.Timedelta(days=2)).date().isoformat()
    tapes = {}
    for coin in ('BTC', 'ETH'):
        tapes[('coinbase', coin)] = Tape(xd.minutes('coinbase', coin, 'spot', first, END)['close'])
        perp = xd.minutes('binance', coin, 'perp', first, END)
        tapes[('binance', coin)] = Tape(perp['close'])
    dvols = {c: xd.dvol(c, first, END) for c in ('BTC', 'ETH')}
    decs, skipped = decisions(markets, tapes, dvols)
    print(f'{len(decs)} decisions, skipped {skipped}', flush=True)
    df, sk2 = observations(decs)
    skipped |= sk2
    if args.fetch_only:
        print(f'fetched candles for {df["event"].nunique()} events ({kalshi.STATS["requests"]} requests); no results computed')
        return
    dates = sorted(df['date'].unique())
    split = dates[int(len(dates) * DISCOVERY_FRAC)]
    df['half'] = np.where(df['date'] < split, 'discovery', 'holdout')
    df = add_model(df)
    ka.CACHE.mkdir(parents=True, exist_ok=True)
    disc, hold = df[df['half'] == 'discovery'], df[df['half'] == 'holdout']
    grid = [{'theta': th, **rule_stats(trades(disc, th))} for th in THETAS]
    xc.append_trials(EXPERIMENT, [{'config': {'theta': g['theta']}, 'trades': g['trades'], 'events': g['events'],
                                   'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                                   'hit_rate': g.get('hit_rate')} for g in grid], START, split, kind='kalshi_study',
                     inputs={'discovery': disc}, provenance=provenance)
    ranked = sorted((g for g in grid if g['trades'] >= MIN_TRADES and g.get('t_event') is not None), key=lambda g: g['t_event'], reverse=True)
    theta = ranked[0]['theta'] if ranked else THETAS[0]
    sel_disc = {'theta': theta, **rule_stats(trades(disc, theta))}
    if not args.holdout:  # #2184: a run without --holdout develops only; the look is its own reviewed run
        print(f'{EXPERIMENT}: dev selected theta={theta}; holdout not looked at (--holdout with HOLDOUT_REVIEW)')
        return
    sel_hold = rule_stats(trades(hold, theta))                               # the one holdout look
    v, reason = verdict(sel_hold)
    trk = df.drop_duplicates('event')
    trk = trk[pd.to_numeric(trk['settled_value'], errors='coerce') > 0]
    errs = np.log(trk['level'] / pd.to_numeric(trk['settled_value'])) * 1e4
    tracking = {f'{h}m': {'n': int(len(e)), 'median_abs_bp': xc.r(float(e.abs().median()), 1)}
                for h, e in errs.groupby(trk['horizon'])}
    caveats = [
        'The live crypto_fair scanner traded this window on demo and in the paper book (the desk brief of 2026-09-25 reported '
        't=0.98 on 358 signals and -$151 in the paper book): the holdout is unseen by this study\'s rule selection only.',
        'Quotes are 1-minute candle closes (top of book, no size); fills of one contract at the stressed price are assumed. '
        'Earlier paper-book work found BTC often moved before a signal could be filled, which this study does not model beyond the 1c stress.',
        'Kalshi settles on the CF Benchmarks BRTI (a 60-second average of several exchanges); the level is the Coinbase close. The '
        'tracking row compares the decision-time level to the settled value (it mixes tracking error with the move to close).',
        'Only markets on the live endpoint after Kalshi\'s historical cutoff (2026-07-27) are covered; older markets need one request per strike.',
        'Strikes are the 20 nearest within 3 sigma; far strikes (1-2c or 98-99c) are excluded by both the band and the 2c..98c rule.',
    ]
    res = {
        'experiment': EXPERIMENT, 'verdict': v, 'run_at': xc.now(),
        'contaminated': bool(previous and previous.get('holdout')), 'previous_holdouts': xc.previous_holdouts(previous),
        'summary': {'verdict_reason': reason, 'bar': f'holdout net > 0 after stressed costs, >= {MIN_EVENTS} events, event- and date-clustered t >= 2'},
        'sample': {'split': split, 'events': int(df['event'].nunique()), 'observations': int(len(df)), 'two_sided': int(df['two_sided'].sum()),
                   'markets_by_series': {s: len(x) for s, x in markets.items()}, 'skipped': skipped,
                   'events_by_half': {k: int(g['event'].nunique()) for k, g in df.groupby('half')}},
        'rules': {'selected': {'theta': theta}, 'selected_discovery': sel_disc, 'grid_discovery': grid, 'min_trades': MIN_TRADES},
        'holdout': {'selected': sel_hold, 'grid_diagnostic': {'note': 'every theta on the holdout, NOT used for selection',
                                                             'rules': [{'theta': th, **rule_stats(trades(hold, th))} for th in THETAS]}},
        'brier': brier_table(df), 'windows': {k: xc.r(float(x), 3) for k, x in df['window'].value_counts(normalize=True).items()},
        'tracking': tracking, 'caveats': caveats, 'runtime_seconds': round(time.time() - t0),
    }
    out_json.write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    write_markdown(xc.jsonable(res))
    print(f'{EXPERIMENT}: {v} — {reason}')


if __name__ == '__main__':
    main()
