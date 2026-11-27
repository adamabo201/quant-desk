"""Favorite-longshot bias on Kalshi, net of fees.

    HOLDOUT_REVIEW=<review> python -m lab.research.studies.kalshi_longshot [--max-markets N] [--force]   # every run is a look

Design (fixed before looking at outcomes):

* Universe: settled binary yes/no markets whose scheduled expiry falls in
  [WINDOW_START, WINDOW_END). Series are drawn at random (fixed seed) within each
  category group, random events per series (capped per series and per event),
  until a group reaches its market target. Combos (KXMVE*) and 15-minute/hourly
  series are excluded; markets with zero volume are dropped. Nothing in the draw
  looks at outcomes or prices.
* Horizon anchor: ``expected_expiration_time``, which is set at listing. Actual
  ``close_time`` moves to the resolution moment for markets that close early (a
  "by date X" market that resolves YES closes the day it happens), so measuring
  horizons from it would leak the outcome. At t = anchor - H a market counts only if
  it was open at t, which a trader can observe.
* Quote at t: the latest hourly candle ending at or before t (candles are sparse and
  only appear when something changed, so the last one is the standing quote). A
  horizon needs a two-sided book (0 < bid < ask < 1).
* Prices: taker buys YES at the ask and NO at 1 - bid; fees at ORDER_SIZE contracts
  per order. Maker figures assume a passive fill at the bid and are optimistic
  (no queue, no adverse selection).
* Discovery / holdout split at the median scheduled expiry of the drawn events
  (Kalshi's listings grew sharply in 2026, so a calendar midpoint would leave the
  discovery half thin). The split uses only listing times, never outcomes. Rule
  parameters are chosen on discovery only; HEADLINE_H and PRIMARY_RULE are declared
  here, not selected.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import time
from statistics import NormalDist
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.research import registry
from lab.predmarkets import kalshi
from lab.paths import REPO as ROOT

RESULTS = ROOT / 'lab' / 'results'

SEED = 20260925
WINDOW_START = '2025-04-01T00:00:00Z'
WINDOW_END = '2026-09-20T00:00:00Z'
HORIZONS = (24, 6, 1)            # hours before the scheduled expiry
HEADLINE_H = 24
LOOKBACK_H = 72                  # quote search window before the earliest horizon
ORDER_SIZE = 100                 # contracts per fill for fee rounding (to $0.0001, so size barely matters)
MARKETS_PER_SERIES = 40         # stop drawing events from a series past this many markets
MARKETS_PER_EVENT = 12          # random traded markets per drawn event (bracket ladders are long)
TARGET_PER_GROUP = 450
SERIES_BUDGET_PER_GROUP = 260
MIN_TRADES, MIN_EVENTS = 100, 30  # a rule must reach this on discovery to be ranked
BOOT = 2000
TIGHT_SPREAD = 0.03              # liquidity cut for a secondary calibration table

GROUPS = {
    'Politics': 'Politics', 'Elections': 'Politics', 'Sports': 'Sports', 'Entertainment': 'Entertainment',
    'Financials': 'Financials', 'Economics': 'Economics', 'Mentions': 'Mentions',
    'Climate and Weather': 'Weather', 'Science and Technology': 'SciTech', 'Crypto': 'Crypto',
    'Companies': 'Companies', 'World': 'World', 'Health': 'Health', 'Commodities': 'Commodities',
}
EXCLUDED_FREQ = {'fifteen_min', 'hourly'}
EDGES = [0.0, 0.01, 0.05, 0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95, 0.99, 1.0]
COARSE = [0.0, 0.10, 0.30, 0.70, 0.90, 1.0]

# Rule grid. "fav" sides express the favorite-longshot bias, the others its opposite.
SIDES = {
    'no_on_longshot': ('ask_le', 'no_taker'),     # buy NO at 1-bid when yes_ask <= x
    'yes_on_favorite': ('bid_ge', 'yes_taker'),   # buy YES at ask when yes_bid >= x
    'yes_on_longshot': ('ask_le', 'yes_taker'),   # buy YES at ask when yes_ask <= x
    'no_on_favorite': ('bid_ge', 'no_taker'),     # buy NO at 1-bid when yes_bid >= x
}
LOW_X = (0.03, 0.05, 0.10, 0.15, 0.20, 0.30)
HIGH_X = (0.70, 0.80, 0.85, 0.90, 0.95, 0.97)
PRIMARY_RULE = {'side': 'no_on_longshot', 'threshold': 0.10, 'horizon': 24, 'category': 'ALL'}


def ts(iso: str) -> int:
    return kalshi.ts(iso)


def iso(t: int | float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ---------------------------------------------------------------- statistics

def wilson(k: float, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float('nan'), float('nan'))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def cluster_sums(values: np.ndarray, clusters: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    _, inv = np.unique(clusters, return_inverse=True)
    return np.bincount(inv, weights=values), np.bincount(inv).astype(float)


def cluster_bootstrap(values, clusters, n_boot: int = BOOT, seed: int = SEED, alpha: float = 0.05):
    """Mean with a percentile CI from resampling whole clusters (ratio of sums)."""
    values = np.asarray(values, float)
    if len(values) == 0:
        return {'mean': float('nan'), 'lo': float('nan'), 'hi': float('nan'), 'se': float('nan')}
    s, n = cluster_sums(values, np.asarray(clusters))
    g = len(s)
    rng = np.random.default_rng(seed)
    means = np.empty(n_boot)
    for start in range(0, n_boot, 200):
        idx = rng.integers(0, g, size=(min(200, n_boot - start), g))
        means[start:start + len(idx)] = s[idx].sum(1) / n[idx].sum(1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return {'mean': float(values.mean()), 'lo': float(lo), 'hi': float(hi), 'se': float(means.std(ddof=1))}


def cluster_t(values, clusters) -> float:
    """Mean / cluster-robust (CR1) standard error."""
    values = np.asarray(values, float)
    n = len(values)
    if n < 2:
        return float('nan')
    mean = values.mean()
    s, _ = cluster_sums(values - mean, np.asarray(clusters))
    g = len(s)
    if g < 2:
        return float('nan')
    se = math.sqrt(g / (g - 1) * float((s ** 2).sum())) / n
    return float(mean / se) if se > 0 else float('nan')


# ---------------------------------------------------------------- sampling

@dataclass
class Sample:
    markets: list[dict]
    series_tried: dict[str, int]
    series_used: dict[str, int]
    events_available: dict[str, int]


def _eligible(m: dict, lo: int, hi: int) -> bool:
    if m.get('market_type') != 'binary' or m.get('result') not in ('yes', 'no'):
        return False
    if float(m.get('volume_fp') or 0) <= 0:
        return False
    anchor = ts(m['expected_expiration_time']) if m.get('expected_expiration_time') else ts(m['close_time'])
    return lo <= anchor < hi


def sample_group(group: str, series: list[dict], target: int, lo: int, hi: int) -> tuple[list[dict], int, int, int]:
    rng = random.Random(f'{SEED}-{group}')
    order = sorted(series, key=lambda s: s['ticker'])
    rng.shuffle(order)
    out: list[dict] = []
    tried = used = available = 0
    for s in order[:SERIES_BUDGET_PER_GROUP]:
        if len(out) >= target:
            break
        tried += 1
        markets = [m for m in kalshi.settled_markets(s['ticker'], lo - 2 * 86400, hi + 30 * 86400) if _eligible(m, lo, hi)]
        events: dict[str, list[dict]] = defaultdict(list)
        for m in markets:
            events[m['event_ticker']].append(m)
        if not events:
            continue
        used += 1
        available += len(events)
        keys = sorted(events)
        rng.shuffle(keys)
        taken = 0
        for e in keys:
            if taken >= MARKETS_PER_SERIES or len(out) >= target:
                break
            ms = sorted(events[e], key=lambda m: m['ticker'])
            rng.shuffle(ms)
            for m in ms[:MARKETS_PER_EVENT]:
                taken += 1
                out.append(m | {'series': s['ticker'], 'category': s['category'], 'group': group,
                                'fee_type': s.get('fee_type') or 'quadratic',
                                'fee_multiplier': float(s.get('fee_multiplier') if s.get('fee_multiplier') is not None else 1)})
    return out, tried, used, available


def draw_sample(max_markets: int | None) -> Sample:
    lo, hi = ts(WINDOW_START), ts(WINDOW_END)
    by_group: dict[str, list[dict]] = defaultdict(list)
    for s in kalshi.all_series():
        if s['ticker'].startswith('KXMVE') or s.get('frequency') in EXCLUDED_FREQ:
            continue
        by_group[GROUPS.get(s.get('category'), 'Other')].append(s)
    groups = sorted(by_group)
    target = TARGET_PER_GROUP if not max_markets else max(1, math.ceil(max_markets / len(groups)))
    with ThreadPoolExecutor(len(groups)) as pool:
        results = dict(zip(groups, pool.map(lambda g: sample_group(g, by_group[g], target, lo, hi), groups)))
    markets = [m for g in groups for m in results[g][0]]
    return Sample(markets, {g: results[g][1] for g in groups}, {g: results[g][2] for g in groups},
                  {g: results[g][3] for g in groups})


# ---------------------------------------------------------------- quotes

def anchor_of(m: dict) -> int:
    return ts(m['expected_expiration_time']) if m.get('expected_expiration_time') else ts(m['close_time'])


def fetch_candles(markets: list[dict]) -> dict[str, list[dict]]:
    events: dict[str, list[dict]] = defaultdict(list)
    for m in markets:
        events[m['event_ticker']].append(m)

    def one(item):
        e, ms = item
        anchors = [anchor_of(m) for m in ms]
        start = min(anchors) - (max(HORIZONS) + LOOKBACK_H) * 3600
        end = max(min(max(anchors) - min(HORIZONS) * 3600, max(ts(m['close_time']) for m in ms)), start + 3600)
        return kalshi.candles(e, sorted(m['ticker'] for m in ms), start, end)

    out: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(8) as pool:
        for i, res in enumerate(pool.map(one, events.items())):
            out.update(res)
            if (i + 1) % 250 == 0:
                print(f'  candles: {i + 1}/{len(events)} events, {kalshi.STATS["requests"]} requests', flush=True)
    return out


def fee(price: float, m: dict, maker: bool = False) -> float:
    return kalshi.fee_per_contract(price, ORDER_SIZE, m['fee_multiplier'], maker=maker, fee_type=m['fee_type'])


def event_anchors(markets: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for m in markets:
        a = anchor_of(m)
        out[m['event_ticker']] = min(a, out.get(m['event_ticker'], a))
    return out


def split_time(markets: list[dict]) -> int:
    return int(np.median(list(event_anchors(markets).values())))


def observations(markets: list[dict], cndl: dict[str, list[dict]], split: int) -> tuple[pd.DataFrame, dict]:
    rows, skipped = [], defaultdict(int)
    event_anchor = event_anchors(markets)
    for m in markets:
        a, opened, closed = anchor_of(m), ts(m['open_time']), ts(m['close_time'])
        cs = sorted(cndl.get(m['ticker'], []), key=lambda c: c['t'])
        times = np.array([c['t'] for c in cs])
        y = 1 if m['result'] == 'yes' else 0
        for h in HORIZONS:
            t = a - h * 3600
            if not (opened <= t < closed):
                skipped[f'{h}h_not_open'] += 1
                continue
            i = int(np.searchsorted(times, t, side='right')) - 1
            if i < 0:
                skipped[f'{h}h_no_candle'] += 1
                continue
            c = cs[i]
            bid, ask = c['bid'], c['ask']
            if bid is None or ask is None or not (0 < bid < ask < 1):
                skipped[f'{h}h_one_sided'] += 1
                continue
            last = next((cs[j]['last'] if cs[j]['last'] is not None else cs[j]['prev']
                         for j in range(i, -1, -1) if cs[j]['last'] is not None or cs[j]['prev'] is not None), None)
            vol24 = float(sum(x['vol'] for x in cs[:i + 1] if x['t'] > t - 86400))
            no_px, no_px_maker = 1 - bid, 1 - ask
            rows.append({
                'ticker': m['ticker'], 'event': m['event_ticker'], 'series': m['series'], 'group': m['group'],
                'category': m['category'], 'horizon': h, 'anchor': a, 't': t,
                'half': 'discovery' if event_anchor[m['event_ticker']] < split else 'holdout',
                'bid': bid, 'ask': ask, 'mid': (bid + ask) / 2, 'spread': ask - bid, 'last': last,
                'stale_h': (t - c['t']) / 3600, 'vol24': vol24, 'oi': c['oi'], 'y': y,
                'fee_type': m['fee_type'], 'fee_multiplier': m['fee_multiplier'],
                'yes_gross': y - ask, 'no_gross': (1 - y) - no_px,
                'yes_taker': y - ask - fee(ask, m), 'no_taker': (1 - y) - no_px - fee(no_px, m),
                'yes_maker': y - bid - fee(bid, m, maker=True),
                'no_maker': (1 - y) - no_px_maker - fee(no_px_maker, m, maker=True),
                'no_cost': no_px, 'yes_cost': ask,
            })
    return pd.DataFrame(rows), dict(skipped)


# ---------------------------------------------------------------- tables

def _r(x, nd=4):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def bucket_table(df: pd.DataFrame, edges=EDGES, boot: bool = True) -> list[dict]:
    out = []
    if df.empty:
        return out
    labels = pd.cut(df['mid'], edges, right=False, include_lowest=True)
    for iv, g in df.groupby(labels, observed=True):
        n = len(g)
        k = int(g['y'].sum())
        row = {
            'bucket': f'{iv.left * 100:.0f}-{iv.right * 100:.0f}c', 'n': n, 'events': int(g['event'].nunique()),
            'series': int(g['series'].nunique()), 'mean_mid': _r(g['mid'].mean()), 'mean_bid': _r(g['bid'].mean()),
            'mean_ask': _r(g['ask'].mean()), 'win_rate': _r(k / n), 'wilson95': [_r(v) for v in wilson(k, n)],
            'median_spread': _r(g['spread'].median()), 'median_vol24': _r(g['vol24'].median(), 1),
        }
        if boot:
            wr = cluster_bootstrap(g['y'], g['event'])
            bias = cluster_bootstrap(g['y'] - g['mid'], g['event'])
            row['win_rate_cluster95'] = [_r(wr['lo']), _r(wr['hi'])]
            row['bias_win_minus_mid'] = _r(bias['mean'])
            row['bias_cluster95'] = [_r(bias['lo']), _r(bias['hi'])]
        for col in ('yes_taker', 'no_taker', 'yes_maker', 'no_maker'):
            row[f'ev_{col}'] = _r(g[col].mean())
            if boot and col in ('yes_taker', 'no_taker'):
                b = cluster_bootstrap(g[col], g['event'])
                row[f'ev_{col}_cluster95'] = [_r(b['lo']), _r(b['hi'])]
                row[f'ev_{col}_t_event'] = _r(cluster_t(g[col], g['event']), 2)
        out.append(row)
    return out


def rule_mask(df: pd.DataFrame, side: str, x: float, h: int, cat: str) -> pd.Series:
    kind, _ = SIDES[side]
    mask = (df['horizon'] == h) & ((df['ask'] <= x) if kind == 'ask_le' else (df['bid'] >= x))
    if cat != 'ALL':
        mask &= df['group'] == cat
    return mask


def rule_stats(df: pd.DataFrame, side: str, x: float, h: int, cat: str, full: bool = False) -> dict:
    col = SIDES[side][1]
    g = df[rule_mask(df, side, x, h, cat)]
    n = len(g)
    res = {'side': side, 'threshold': x, 'horizon': h, 'category': cat, 'trades': n,
           'events': int(g['event'].nunique()) if n else 0, 'series': int(g['series'].nunique()) if n else 0}
    if n == 0:
        return res
    pnl = g[col].to_numpy()
    cost = g['no_cost' if col.startswith('no') else 'yes_cost'].to_numpy()
    res |= {'mean_pnl': _r(pnl.mean(), 5), 't_event': _r(cluster_t(pnl, g['event']), 2),
            't_series': _r(cluster_t(pnl, g['series']), 2), 'hit_rate': _r((pnl > 0).mean()),
            'mean_cost': _r(cost.mean()), 'return_on_cost': _r(pnl.sum() / cost.sum(), 5)}
    if full:
        ev = g.assign(p=pnl).groupby('event')['p'].sum()
        b = cluster_bootstrap(pnl, g['event'])
        res |= {'total_pnl_1_contract_each': _r(pnl.sum(), 2), 'worst_event_pnl': _r(ev.min(), 3),
                'worst_event': ev.idxmin(), 'event_cluster95': [_r(b['lo'], 5), _r(b['hi'], 5)],
                'mean_gross': _r(g[col.replace('taker', 'gross')].mean(), 5),
                'mean_maker_optimistic': _r(g[col.replace('taker', 'maker')].mean(), 5),
                'median_vol24_contracts': _r(g['vol24'].median(), 1), 'median_spread': _r(g['spread'].median()),
                'by_group': {k: {'n': len(v), 'mean_pnl': _r(v[col].mean(), 5)}
                             for k, v in g.groupby('group')}}
    return res


def rule_grid(df: pd.DataFrame, groups: list[str]) -> list[dict]:
    out = []
    for side, (kind, _) in SIDES.items():
        for x in (LOW_X if kind == 'ask_le' else HIGH_X):
            for h in HORIZONS:
                for cat in ['ALL'] + groups:
                    out.append(rule_stats(df, side, x, h, cat))
    return out


def pooled_regions(df: pd.DataFrame) -> list[dict]:
    """Longshot (mid < 20c) and favorite (mid > 80c) regions across all horizons, all spreads and tight spreads.

    A market can appear at several horizons, so these pool correlated observations;
    the event-cluster bootstrap absorbs that.
    """
    out = []
    for label, sub in (('all spreads', df), (f'spread <= {TIGHT_SPREAD * 100:.0f}c', df[df['spread'] <= TIGHT_SPREAD + 1e-9])):
        for region, mask, fav in (('longshots mid<20c', sub['mid'] < 0.2, 'no_taker'),
                                  ('favorites mid>80c', sub['mid'] > 0.8, 'yes_taker')):
            g = sub[mask]
            if g.empty:
                continue
            b = cluster_bootstrap(g['y'] - g['mid'], g['event'])
            out.append({'region': f'{region}, {label}', 'n': len(g), 'events': int(g['event'].nunique()),
                        'mean_mid': _r(g['mid'].mean()), 'win_rate': _r(g['y'].mean()), 'bias': _r(b['mean']),
                        'bias_lo': _r(b['lo']), 'bias_hi': _r(b['hi']), 'ev_fav_taker': _r(g[fav].mean()),
                        'ev_fav_taker_t_event': _r(cluster_t(g[fav], g['event']), 2), 'fav_trade': fav})
    return out


# ---------------------------------------------------------------- capacity

def depth_snapshot(rule: dict, series: list[str], limit: int = 40) -> dict:
    """Present-day touch depth on open markets meeting the rule's price condition."""
    kind, col = SIDES[rule['side']]
    x = rule['threshold']
    books, checked = [], 0
    for s in series:
        if len(books) >= limit or checked >= 40:
            break
        checked += 1
        try:
            ms = kalshi.open_markets(s)
        except Exception:
            continue
        for m in ms:
            if len(books) >= limit:
                break
            bid, ask = m.get('yes_bid'), m.get('yes_ask')
            if bid is None or ask is None or not (0 < bid < ask < 1):
                continue
            if (kind == 'ask_le' and ask <= x) or (kind == 'bid_ge' and bid >= x):
                ob = kalshi.orderbook(m['ticker'], depth=3)
                # Buying YES lifts the best NO bid; buying NO hits the best YES bid.
                ladder = ob['no'] if col.startswith('yes') else ob['yes']
                if ladder:
                    px, size = ladder[-1]
                    books.append({'ticker': m['ticker'], 'touch_contracts': size, 'touch_dollars': round(size * (1 - px), 2)})
    if not books:
        return {'books': 0}
    sizes = np.array([b['touch_contracts'] for b in books])
    return {'books': len(books), 'median_touch_contracts': float(np.median(sizes)),
            'p25_touch_contracts': float(np.quantile(sizes, 0.25)), 'p75_touch_contracts': float(np.quantile(sizes, 0.75)),
            'median_touch_cost_dollars': float(np.median([b['touch_dollars'] for b in books])),
            'examples': books[:5], 'note': 'snapshot of currently open markets, not historical depth'}


# ---------------------------------------------------------------- report

def verdict(primary: dict, selected: dict) -> tuple[str, str]:
    def sig(r):
        return (r.get('trades', 0) > 0 and (r.get('mean_pnl') or 0) > 0
                and (r.get('t_event') or 0) >= 2 and (r.get('t_series') or 0) >= 2)
    if sig(primary) or sig(selected):
        which = 'primary' if sig(primary) else 'selected'
        return 'edge', f'The {which} rule is profitable net of taker fees in the holdout with event- and series-clustered t >= 2.'
    if (primary.get('mean_pnl') or 0) <= 0 and (selected.get('mean_pnl') or 0) <= 0:
        return 'no edge', 'Neither the pre-declared nor the discovery-selected rule makes money net of taker fees in the holdout.'
    return 'inconclusive', 'Holdout P&L is positive for at least one rule but not significant under clustered inference.'


def fmt_pct(x):
    return '—' if x is None else f'{x * 100:.1f}'


def write_markdown(res: dict, path: Path) -> None:
    s = res['sample']
    cal = res['calibration']['by_horizon'][str(HEADLINE_H)]
    lines = [
        '# Kalshi favorite–longshot study',
        '',
        f"**Verdict: {res['verdict']}.** {res['summary']['verdict_reason']}",
        '',
        f"Sample: {s['markets']:,} settled binary markets ({s['events']:,} events, {s['series']:,} series, "
        f"{len(s['groups'])} category groups), scheduled expiry {WINDOW_START[:10]} to {WINDOW_END[:10]}; "
        f"{s['observations']:,} market-horizon quotes with a two-sided book. Discovery = expiry before {s['split'][:10]}, "
        f"holdout after. Taker fees at {ORDER_SIZE}-contract orders; maker columns assume free passive fills (optimistic).",
        '',
        f'## Calibration, {HEADLINE_H}h before scheduled expiry (bucket on mid)',
        '',
        '| bucket | n | events | mid % | win % | event-cluster 95% | spread ¢ | EV buy YES @ask ¢ | EV buy NO @1-bid ¢ | EV YES maker ¢ | EV NO maker ¢ |',
        '|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|',
    ]
    for r in cal:
        ci = r.get('win_rate_cluster95') or [None, None]
        lines.append(
            f"| {r['bucket']} | {r['n']} | {r['events']} | {fmt_pct(r['mean_mid'])} | {fmt_pct(r['win_rate'])} | "
            f"{fmt_pct(ci[0])}–{fmt_pct(ci[1])} | {fmt_pct(r['median_spread'])} | "
            f"{fmt_pct(r['ev_yes_taker'])} | {fmt_pct(r['ev_no_taker'])} | "
            f"{fmt_pct(r['ev_yes_maker'])} | {fmt_pct(r['ev_no_maker'])} |")
    lines += ['', 'Maker columns in wide-spread buckets mostly measure the spread, not mispricing: a resting bid '
              'in a 20¢-wide book fills mainly when informed flow hits it.', '',
              '| pooled region (all horizons) | n | events | mid % | win % | win − mid, event-cluster 95% | EV NO/YES taker ¢ |',
              '|---|---:|---:|---:|---:|---|---:|']
    for r in res['summary']['pooled_regions']:
        lines.append(f"| {r['region']} | {r['n']} | {r['events']} | {fmt_pct(r['mean_mid'])} | {fmt_pct(r['win_rate'])} | "
                     f"{fmt_pct(r['bias'])} ({fmt_pct(r['bias_lo'])} to {fmt_pct(r['bias_hi'])}) | {fmt_pct(r['ev_fav_taker'])} |")
    p, sel = res['holdout']['primary'], res['holdout']['selected']
    lines += [
        '',
        '## Rules',
        '',
        f"Grid: {res['summary']['configs_evaluated']} configurations (4 sides × 6 thresholds × {len(HORIZONS)} horizons × "
        f"{len(res['sample']['groups']) + 1} category filters) evaluated on discovery; ranked by event-clustered t "
        f"(≥{MIN_TRADES} trades, ≥{MIN_EVENTS} events). Bonferroni |t| for that many tests ≈ {res['summary']['bonferroni_t']:.2f}.",
        '',
        '| rule | half | trades | events | P&L/contract ¢ | t (event) | t (series) | hit % | worst event $ |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for name, d, h in (('primary (declared)', res['candidate_rules']['primary_discovery'], p),
                       ('best on discovery', res['candidate_rules']['selected'], sel)):
        label = f"{name}: {d['side']} x={d['threshold']} {d['horizon']}h {d['category']}"
        for half, r in (('discovery', d), ('holdout', h)):
            lines.append(f"| {label} | {half} | {r.get('trades', 0)} | {r.get('events', 0)} | "
                         f"{fmt_pct(r.get('mean_pnl'))} | {r.get('t_event')} | {r.get('t_series')} | "
                         f"{fmt_pct(r.get('hit_rate'))} | {r.get('worst_event_pnl', '—')} |")
    stab = res['summary']['stability']
    lines += [
        '',
        f"Stability ({HEADLINE_H}h buckets): {stab}",
        '',
        '## Caveats',
        '',
    ] + [f'- {c}' for c in res['summary']['caveats']]
    path.write_text('\n'.join(lines) + '\n')


def stability_note(disc: list[dict], hold: list[dict]) -> tuple[str, list[dict]]:
    hmap = {r['bucket']: r for r in hold}
    rows, found, survived = [], 0, 0
    for r in disc:
        h = hmap.get(r['bucket'])
        for col in ('yes_taker', 'no_taker'):
            t = r.get(f'ev_{col}_t_event')
            if t is not None and t >= 2 and r[f'ev_{col}'] > 0:
                found += 1
                ok = bool(h and h[f'ev_{col}'] is not None and h[f'ev_{col}'] > 0 and (h.get(f'ev_{col}_t_event') or 0) >= 2)
                survived += ok
                rows.append({'bucket': r['bucket'], 'trade': col, 'discovery_ev': r[f'ev_{col}'], 'discovery_t': t,
                             'holdout_ev': h and h[f'ev_{col}'], 'holdout_t': h and h.get(f'ev_{col}_t_event'),
                             'survives': ok})
    note = (f'{found} bucket-side(s) show positive net taker EV with event-clustered t>=2 in discovery; '
            f'{survived} of them are still positive with t>=2 in holdout.')
    return note, rows


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--max-markets', type=int, default=None, help='cap the sample (spread over category groups)')
    ap.add_argument('--no-depth', action='store_true', help='skip the live order-book depth snapshot')
    ap.add_argument('--force', action='store_true', help='re-run after the holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    # #2184: every run reports the holdout half, so every run is a look: reviewed, once, a re-run only forced.
    registry.holdout_review('kalshi_longshot')
    previous = json.loads((RESULTS / 'kalshi_longshot.json').read_text()) if (RESULTS / 'kalshi_longshot.json').exists() else {}
    if previous.get('holdout') and not args.force:
        raise SystemExit('kalshi_longshot: the holdout was already evaluated; re-running needs --force and is recorded '
                         'as contaminated')
    t0 = time.time()
    RESULTS.mkdir(parents=True, exist_ok=True)

    print('sampling series/markets ...', flush=True)
    sample = draw_sample(args.max_markets)
    markets = sample.markets
    t_list = time.time() - t0
    print(f'  {len(markets)} markets in {t_list:.0f}s ({kalshi.STATS["requests"]} requests)', flush=True)
    print('fetching candles ...', flush=True)
    cndl = fetch_candles(markets)
    t_dl = time.time() - t0
    print(f'  done in {t_dl:.0f}s total ({kalshi.STATS["requests"]} requests, {kalshi.STATS["retries"]} retries)', flush=True)

    split = split_time(markets)
    df, skipped = observations(markets, cndl, split)
    df.to_parquet(kalshi.ensure_cache() / 'longshot_observations.parquet', index=False)
    groups = sorted(df['group'].unique())
    head = df[df['horizon'] == HEADLINE_H]

    calibration = {
        'bucket_on': 'mid of yes bid/ask at the latest candle before t',
        'by_horizon': {str(h): bucket_table(df[df['horizon'] == h]) for h in HORIZONS},
        'by_last_trade_headline': bucket_table(head.dropna(subset=['last']).assign(mid=lambda d: d['last']), boot=False),
        'by_category_headline': {g: bucket_table(head[head['group'] == g], COARSE, boot=False) for g in groups},
        'by_half_headline': {hf: bucket_table(head[head['half'] == hf]) for hf in ('discovery', 'holdout')},
        f'by_horizon_spread_le_{TIGHT_SPREAD:.2f}': {str(h): bucket_table(df[(df['horizon'] == h) & (df['spread'] <= TIGHT_SPREAD + 1e-9)])
                                                  for h in HORIZONS},
    }
    stab_note, stab_rows = stability_note(calibration['by_half_headline']['discovery'],
                                          calibration['by_half_headline']['holdout'])

    disc, hold = df[df['half'] == 'discovery'], df[df['half'] == 'holdout']
    grid = rule_grid(disc, groups)
    ranked = sorted((r for r in grid if r['trades'] >= MIN_TRADES and r['events'] >= MIN_EVENTS
                     and r.get('t_event') is not None),
                    key=lambda r: r['t_event'], reverse=True)
    n_cfg = len(grid)
    bonf_t = NormalDist().inv_cdf(1 - 0.05 / (2 * n_cfg))
    sel = ranked[0] if ranked else PRIMARY_RULE | {'trades': 0}
    key = ('side', 'threshold', 'horizon', 'category')
    primary_disc = rule_stats(disc, *(PRIMARY_RULE[k] for k in key), full=True)
    selected_disc = rule_stats(disc, *(sel[k] for k in key), full=True)
    holdout = {
        'primary': rule_stats(hold, *(PRIMARY_RULE[k] for k in key), full=True),
        'selected': rule_stats(hold, *(sel[k] for k in key), full=True),
        'top5_on_holdout': [rule_stats(hold, *(r[k] for k in key)) for r in ranked[:5]],
        'primary_full_sample': rule_stats(df, *(PRIMARY_RULE[k] for k in key), full=True),
    }
    depth = {}
    if not args.no_depth:
        for name, r in (('primary', PRIMARY_RULE), ('selected', sel)):
            ser = sorted(df[df['group'] == r['category']]['series'].unique()) if r['category'] != 'ALL' else sorted(df['series'].unique())
            random.Random(SEED).shuffle(ser)
            depth[name] = depth_snapshot(r, ser)

    v, reason = verdict(holdout['primary'], holdout['selected'])
    stale = df['stale_h']
    caveats = [
        f'Fees use each series\' current fee_type/fee_multiplier; historical fee schedules may have differed. '
        'Fees are rounded up to $0.0001 per fill, matching fee_cost on verified demo fills, so fill size barely '
        'changes the per-contract fee (older cent-rounding would add up to 1¢ on 1-contract fills of cheap contracts).',
        'Quotes are hourly candle closes (top of book at the end of the last hour with activity), not tick data; '
        f'median staleness {stale.median():.1f}h, 90th pct {stale.quantile(0.9):.1f}h. Candle closes carry no size.',
        'Maker returns assume every passive order fills at the bid with no queue or adverse selection — an upper bound.',
        'Horizons are measured from expected_expiration_time (set at listing) to avoid early-close look-ahead; '
        'series whose trading stops well before expiry (e.g. weather, data releases) only enter at longer horizons.',
        f'Sampling caps each series at ~{MARKETS_PER_SERIES} markets ({MARKETS_PER_EVENT} per event), so high-frequency series are down-weighted '
        'relative to their share of Kalshi volume. Events within a series are not independent (series-clustered t is reported).',
        'Capital is locked until settlement; returns per contract ignore interest Kalshi pays on positions and the time value of money.',
        'Implementation: Kalshi now shards markets by exchange_index (crypto/commodities 2; baseball, tennis, basketball 3; '
        'combos 1) and has retired POST /portfolio/orders (410) for POST /portfolio/events/orders, so any execution '
        'path must handle per-shard routing; this study only reads public market data.',
    ]
    if depth:
        caveats.append('Present-day touch depth for rule-eligible open markets: ' + '; '.join(
            f"{k}: median {d.get('median_touch_contracts', '—')} contracts over {d.get('books', 0)} books" for k, d in depth.items()))

    res = {
        'contaminated': bool(previous.get('holdout')),
        'verdict': v,
        'summary': {
            'verdict_reason': reason, 'configs_evaluated': n_cfg, 'configs_ranked': len(ranked),
            'bonferroni_t': round(bonf_t, 2), 'stability': stab_note, 'pooled_regions': pooled_regions(df), 'stability_rows': stab_rows,
            'download_seconds': round(t_dl), 'listing_seconds': round(t_list), 'requests': kalshi.STATS['requests'],
            'retries': kalshi.STATS['retries'], 'caveats': caveats, 'headline_horizon_h': HEADLINE_H,
            'order_size_for_fees': ORDER_SIZE,
        },
        'calibration': calibration,
        'candidate_rules': {
            'grid_size': n_cfg, 'selection': f'max event-clustered t on discovery, trades>={MIN_TRADES}, events>={MIN_EVENTS}',
            'primary_declared': PRIMARY_RULE, 'primary_discovery': primary_disc, 'selected': selected_disc,
            'top10_discovery': ranked[:10],
        },
        'holdout': holdout | {'depth_snapshot': depth},
        'sample': {
            'window': [WINDOW_START, WINDOW_END], 'split': iso(split), 'seed': SEED, 'horizons_h': list(HORIZONS),
            'markets': len(markets), 'events': len({m['event_ticker'] for m in markets}),
            'series': len({m['series'] for m in markets}), 'observations': len(df),
            'observations_by_horizon': {str(h): int((df['horizon'] == h).sum()) for h in HORIZONS},
            'observations_by_half': df.groupby('half').size().to_dict(),
            'groups': {g: {'markets': sum(m['group'] == g for m in markets),
                           'series_listed': sample.series_tried[g], 'series_with_events': sample.series_used[g],
                           'events_available_in_used_series': sample.events_available[g],
                           'observations_headline': int((head['group'] == g).sum())}
                       for g in sorted(sample.series_tried)},
            'skipped_horizons': skipped,
            'yes_rate_markets': round(sum(m['result'] == 'yes' for m in markets) / max(1, len(markets)), 4),
            'method': ('Series shuffled with a fixed seed inside each category group and listed in order until the '
                       f'group reached its market target ({TARGET_PER_GROUP if not args.max_markets else "capped"}) or '
                       f'{SERIES_BUDGET_PER_GROUP} series were tried; random events per series until ~{MARKETS_PER_SERIES} '
                       f'markets, up to {MARKETS_PER_EVENT} random traded markets per event. Excluded: KXMVE combos, 15-minute and hourly series, '
                       'scalar/void results, zero-volume markets.'),
        },
    }
    (RESULTS / 'kalshi_longshot.json').write_text(json.dumps(res, indent=1, default=str))
    write_markdown(res, RESULTS / 'kalshi_longshot.md')
    print(f'verdict: {v} — {reason}')
    print(f'wrote {RESULTS / "kalshi_longshot.json"} and .md in {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()
