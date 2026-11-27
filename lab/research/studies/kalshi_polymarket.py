"""Kalshi vs Polymarket on the same games: who is right, and does trading Kalshi toward
Polymarket pay after fees?

    python -m lab.research.studies.kalshi_polymarket [--per-league N]

Hypothesis (Rothschild & Sethi 2016; the cross-venue literature on prediction-market
arbitrage): when two real-money venues price the same event differently, the deeper and more
active venue is closer to the truth, so buying the cheap side on Kalshi when Polymarket's
price exceeds Kalshi's ask by more than fees + 3c earns money at settlement.

Design, fixed before looking at any prices or outcomes:

* Universe: settled Kalshi two-way game markets (NFL, college football, MLB, NBA, NHL, WNBA,
  men's college basketball, ATP, WTA) whose ET game date is in [WINDOW_START, WINDOW_END],
  at most ``--per-league`` games per league drawn at random (fixed seed) before matching
  (tennis from PLAYER_WINDOW_START only: its Polymarket slugs abbreviate names, so settled
  matches are listed day by day instead of looked up by slug).
  Each game is matched to Polymarket by ``lab.predmarkets.event_match`` (league + date + both
  participants, names must confirm); unmatched and ambiguous games are counted and dropped.
* Anchor: the scheduled start from Polymarket's ``gameStartTime`` when it falls on the slug's
  ET date, else the start time in the Kalshi MLB ticker; games with neither are dropped.
* Quotes at t = start - H: Kalshi = latest hourly candle ending at or before t (candles are
  sparse, the latest is the standing quote), two-sided 0 < bid < ask < 1 required.
  Polymarket = latest hourly price-history point at or before t and no older than 2h; a
  price stuck at exactly 0.50 since listing (no book yet) is treated as missing.
* Rule: for each of the game's two Kalshi markets take the best taker trade toward the
  Polymarket probability (YES at the ask, NO at 1 - bid) with the stressed fee
  ceil(0.07 P (1-P)) to the cent; trade the better one if edge >= 3c and 2c <= price <= 98c.
  One trade per game. P&L = payoff - price - fee, per contract.
  Primary: the first hour in H = 24..1 at which the rule fires (what a scanner that runs
  continuously would do). Secondary: fixed H = 24, 6, 1.
* Inference: one trade per game, so the game is the event cluster; t is also reported
  clustered by ET date (games on one day share news, and it is the conservative choice).
  Verdict: "edge" if mean > 0 and date-clustered t >= 2; "no edge" if mean < 0 and t <= -1
  (the scanner scorecard's failing bar); else "inconclusive". No parameter is tuned.
* Brier: Kalshi mid vs Polymarket price on the away/first-listed side at each fixed H.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from lab.core import fsio
from lab.predmarkets import event_match as em
from lab.predmarkets import kalshi
from lab.paths import REPO as ROOT
from lab.research.studies.kalshi_weather import _r, brier, cluster_ci, cluster_t

RESULTS = ROOT / 'lab' / 'results'
CACHE = kalshi.CACHE.parent / 'kalshi_polymarket'
SEED = 20260925
WINDOW_START, WINDOW_END = '2025-04-01', '2026-09-22'
PLAYER_WINDOW_START = '2026-04-01'  # tennis: Polymarket listing is paged day by day, so a shorter window
HORIZONS = (24, 6, 1)
GRID = tuple(range(24, 0, -1))
EDGE = 0.03
PRICE_BAND = (0.02, 0.98)
POLY_STALE_S = 2 * 3600
PER_LEAGUE = 700
UA = {'User-Agent': 'Mozilla/5.0 (research-desk study)'}


# ---------------------------------------------------------------- cached HTTP

class Limiter:
    def __init__(self, rps: float):
        self.gap, self.lock, self.next = 1 / rps, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            d = max(0.0, self.next - now)
            self.next = max(now, self.next) + self.gap
        if d:
            time.sleep(d)


POLY_LIMIT = Limiter(8)


def poly_get(url: str, retries: int = 6):
    for a in range(retries):
        POLY_LIMIT.wait()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or a == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if a == retries - 1:
                raise
        time.sleep(min(30, 1.5 * 2 ** a))


def _read(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def _write(path: Path, obj) -> None:
    fsio.write_json_atomic(path, obj, fsync=False, separators=(',', ':'))


def team_table(league: str) -> dict[str, str]:
    """Polymarket /teams for a league: normalised name/alias -> full name (colliding keys dropped)."""
    path = CACHE / 'teams' / f'{league}.json'
    rows = _read(path)
    if rows is None:
        rows, off = [], 0
        while True:
            page = poly_get(f'{em.GAMMA}/teams?league={league}&limit=1000&offset={off}') or []
            rows += page
            if len(page) < 100:
                break
            off += len(page)
        _write(path, rows)
    return em.team_names(rows, em.STATIC_TEAMS.get(league))


KEEP = ('ticker', 'event_ticker', 'yes_sub_title', 'title', 'result', 'status', 'open_time', 'close_time',
        'expected_expiration_time', 'occurrence_datetime', 'volume_fp', 'market_type')


def settled_games(series: str) -> list[dict]:
    """Settled Kalshi markets of one game series with ET date in the window (cached)."""
    path = CACHE / 'kalshi_settled' / f'{series}_{WINDOW_START}_{WINDOW_END}.json'
    cached = _read(path)
    if cached is not None:
        return cached
    lo = kalshi.ts(WINDOW_START + 'T00:00:00Z') - 86400
    hi = kalshi.ts(WINDOW_END + 'T00:00:00Z') + 4 * 86400
    seen = {}
    live = kalshi._page('/markets', {'series_ticker': series, 'status': 'settled', 'min_close_ts': lo, 'max_close_ts': hi})
    hist = kalshi._page('/historical/markets', {'series_ticker': series}, stop_before_close_ts=lo)
    for m in list(live) + list(hist):
        d = em.kalshi_event_date(m.get('event_ticker') or '')
        if d and WINDOW_START <= d.isoformat() <= WINDOW_END:
            seen.setdefault(m['ticker'], {k: m.get(k) for k in KEEP})
    out = sorted(seen.values(), key=lambda m: m['ticker'])
    _write(path, out)
    return out


def poly_markets_by_slug(slugs: list[str], league: str) -> dict[str, dict | None]:
    """Closed Polymarket markets by slug (20 per request), cached per league (None = no such slug)."""
    path = CACHE / 'poly_slugs' / f'{league}.json'
    have: dict = _read(path) or {}
    todo = [s for s in dict.fromkeys(slugs) if s not in have]
    keep = ('slug', 'question', 'outcomes', 'outcomePrices', 'clobTokenIds', 'gameStartTime', 'sportsMarketType',
            'closed', 'closedTime', 'endDate', 'volumeNum', 'umaResolutionStatuses', 'description')
    lock = threading.Lock()

    def one(chunk):
        q = urllib.parse.urlencode([('slug', s) for s in chunk] + [('closed', 'true'), ('limit', 100)])
        got = {m['slug']: {k: m.get(k) for k in keep} for m in poly_get(f'{em.GAMMA}/markets?{q}') or []}
        with lock:
            for s in chunk:
                have[s] = got.get(s)

    chunks = [todo[i:i + 20] for i in range(0, len(todo), 20)]
    with ThreadPoolExecutor(4) as pool:
        for i, _ in enumerate(pool.map(one, chunks)):
            if (i + 1) % 50 == 0:
                _write(path, have)
                print(f'    {league}: {i + 1}/{len(chunks)} slug batches', flush=True)
    _write(path, have)
    return have


def poly_listed_games(league: str, start: str, end: str) -> list[dict]:
    """Closed Polymarket moneyline markets of one league listed day by day from its series
    (tennis slugs abbreviate player names, so they cannot be derived from Kalshi tickers)."""
    path = CACHE / 'poly_listed' / f'{league}_{start}_{end}.json'
    cached = _read(path)
    if cached is not None:
        return cached
    sid = next(s['series'] for s in poly_get(f'{em.GAMMA}/sports') if s['sport'] == league)
    keep = ('slug', 'question', 'outcomes', 'outcomePrices', 'clobTokenIds', 'gameStartTime', 'sportsMarketType', 'closed')
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    days = [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]

    def one(day):
        out = []
        for off in range(0, 1000, 100):
            q = urllib.parse.urlencode({'series_id': sid, 'closed': 'true', 'limit': 100, 'offset': off,
                                        'start_date_min': f'{day}T00:00:00Z', 'start_date_max': f'{day + timedelta(days=1)}T00:00:00Z'})
            page = poly_get(f'{em.GAMMA}/events?{q}') or []
            for e in page if isinstance(page, list) else []:
                out += [{k: m.get(k) for k in keep} for m in e.get('markets') or [] if m.get('sportsMarketType') == 'moneyline']
            if not isinstance(page, list) or len(page) < 100:
                break
        return out

    with ThreadPoolExecutor(4) as pool:
        rows = [m for ms in pool.map(one, days) for m in ms]
    rows = list({m['slug']: m for m in rows}.values())
    _write(path, rows)
    return rows


def poly_history(token: str, start: int, end: int) -> list[dict]:
    path = CACHE / 'poly_history' / f'{token[:40]}_{start}_{end}.json'
    cached = _read(path)
    if cached is not None:
        return cached
    q = urllib.parse.urlencode({'market': token, 'startTs': start, 'endTs': end, 'fidelity': 60})
    hist = (poly_get(f'{em.CLOB}/prices-history?{q}') or {}).get('history') or []
    _write(path, hist)
    return hist


# ---------------------------------------------------------------- sample

def game_start(poly: dict, kal: dict) -> int | None:
    s = poly.get('start')
    if s is not None and s.astimezone(em.NY).date() == poly['date']:
        return int(s.timestamp())
    if kal.get('start'):
        hh, mm = int(kal['start'][:2]), int(kal['start'][2:])
        local = datetime(kal['date'].year, kal['date'].month, kal['date'].day, hh, mm, tzinfo=em.NY)
        return int(local.timestamp())
    return None


def build_sample(per_league: int) -> tuple[list[dict], dict]:
    games, report = [], {}
    for series, info in em.LEAGUES.items():
        league = info['poly']
        markets = settled_games(series)
        events = defaultdict(list)
        for m in markets:
            events[m['event_ticker']].append(m)
        teams = team_table(league) if info['kind'] == 'team' else {}
        kal = [g for g in (em.kalshi_game({'event_ticker': e, 'markets': ms}, league, info['kind']) for e, ms in sorted(events.items())) if g]
        kal = [g for g in kal if all(m.get('result') in ('yes', 'no') for m in g['markets'])
               and sum(m['result'] == 'yes' for m in g['markets']) == 1]
        if info['kind'] == 'player':  # listed from Polymarket instead of looked up by slug, over a shorter window
            kal = [g for g in kal if g['date'].isoformat() >= PLAYER_WINDOW_START]
            listed = defaultdict(list)
            for m in poly_listed_games(league, PLAYER_WINDOW_START, WINDOW_END):
                pg = em.poly_game(m, teams)
                if pg:
                    listed[pg['date']].append(pg)
        rng = random.Random(f'{SEED}-{series}')
        rng.shuffle(kal)
        drawn = kal[:per_league]
        if info['kind'] == 'team':
            slugs = [s for g in drawn for s in em.candidate_slugs(g, league, em.CODE_ALIASES.get(league))]
            found = poly_markets_by_slug(slugs, league)
        reasons = Counter()
        for g in drawn:
            if info['kind'] == 'player':
                polys = listed.get(g['date'], [])
            else:
                polys = [em.poly_game(found[s], teams) for s in em.candidate_slugs(g, league, em.CODE_ALIASES.get(league)) if found.get(s)]
                polys = [p for p in polys if p]
            match, why = em.match_game(g, polys)
            reasons[why] += 1
            if not match:
                continue
            p = match['poly']
            try:
                prices = [float(x) for x in json.loads(p['market']['outcomePrices'])]
            except (TypeError, ValueError):
                prices = []
            start = game_start(p, g)
            if start is None:
                reasons['no reliable start time'] += 1
                continue
            winner_k = next(i for i, m in enumerate(g['markets']) if m['result'] == 'yes')
            if sorted(prices) != [0.0, 1.0] or prices[match['mapping'][winner_k]] != 1.0:
                reasons['venues settled differently or 50/50'] += 1
                continue
            games.append({'series': series, 'league': league, 'kalshi': g, 'poly': p, 'mapping': match['mapping'], 'start': start})
        report[series] = {'settled_games': len(kal), 'drawn': len(drawn), 'matched': sum(1 for x in games if x['series'] == series),
                          'reasons': dict(reasons)}
        print(f'  {series}: {report[series]}', flush=True)
    return games, report


def attach_quotes(games: list[dict]) -> None:
    """Kalshi hourly candles (grouped per series and date) and Polymarket hourly prices."""
    by_day = defaultdict(list)
    for g in games:
        by_day[(g['series'], g['kalshi']['date'].isoformat())].append(g)

    def kal(item):
        (series, day), gs = item
        start = min(g['start'] for g in gs) - 27 * 3600
        end = max(g['start'] for g in gs) + 3600
        tickers = sorted(m['ticker'] for g in gs for m in g['kalshi']['markets'])
        return kalshi.candles(f'kp_{series}_{day}', tickers, start, end, period=60)

    candles = {}
    with ThreadPoolExecutor(4) as pool:
        for i, res in enumerate(pool.map(kal, by_day.items())):
            candles.update(res)
            if (i + 1) % 100 == 0:
                print(f'    kalshi candles: {i + 1}/{len(by_day)} days', flush=True)
    for g in games:
        g['candles'] = [candles.get(m['ticker'], []) for m in g['kalshi']['markets']]

    def poly(g):
        return poly_history(g['poly']['tokens'][0], g['start'] - 27 * 3600, g['start'])

    with ThreadPoolExecutor(6) as pool:
        for i, (g, h) in enumerate(zip(games, pool.map(poly, games))):
            g['poly_hist'] = h
            if (i + 1) % 500 == 0:
                print(f'    polymarket history: {i + 1}/{len(games)}', flush=True)


# ---------------------------------------------------------------- observations

def kalshi_quote(candles: list[dict], t: int) -> tuple[float, float] | None:
    best = None
    for c in candles:
        if c['t'] <= t and (best is None or c['t'] > best['t']):
            best = c
    if not best or best['bid'] is None or best['ask'] is None or not (0 < best['bid'] < best['ask'] < 1):
        return None
    return best['bid'], best['ask']


def poly_price(hist: list[dict], t: int) -> float | None:
    """Latest Polymarket price at or before t, at most POLY_STALE_S old; None while the price has
    sat at exactly 0.50 since listing (a placeholder before any book)."""
    pts = [h for h in hist if h['t'] <= t]
    if not pts:
        return None
    last = max(pts, key=lambda h: h['t'])
    if t - last['t'] > POLY_STALE_S:
        return None
    if all(abs(h['p'] - 0.5) < 1e-9 for h in pts):
        return None
    p = float(last['p'])
    return p if 0 < p < 1 else None


def decide(g: dict, t: int) -> dict | None:
    """Quotes and the rule's trade (if any) for one game at time t."""
    p0 = poly_price(g['poly_hist'], t)  # probability of Polymarket outcome 0
    if p0 is None:
        return None
    quotes = [kalshi_quote(c, t) for c in g['candles']]
    if any(q is None for q in quotes):
        return None
    best = None
    for i, (bid, ask) in enumerate(quotes):
        p = p0 if g['mapping'][i] == 0 else 1 - p0
        tr = em.best_trade(p, bid, ask)
        if tr and PRICE_BAND[0] <= tr[1] <= PRICE_BAND[1] and (best is None or tr[3] > best['edge']):
            best = {'market': i, 'side': tr[0], 'price': tr[1], 'fee': tr[2], 'edge': tr[3], 'p': p}
    k0 = next(i for i in range(2) if g['mapping'][i] == 0)
    bid, ask = quotes[k0]
    return {'p_poly0': p0, 'k_mid0': (bid + ask) / 2, 'k_spread0': ask - bid, 'best': best}


def observations(games: list[dict]) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    quotes, trades, skipped = [], [], Counter()
    for g in games:
        win = next(i for i, m in enumerate(g['kalshi']['markets']) if m['result'] == 'yes')
        y0 = 1.0 if g['mapping'][win] == 0 else 0.0
        base = {'game': g['kalshi']['event_ticker'], 'series': g['series'], 'league': g['league'],
                'date': g['kalshi']['date'].isoformat(), 'start': g['start'], 'slug': g['poly']['slug']}
        first = None
        for h in GRID:
            d = decide(g, g['start'] - h * 3600)
            if d is None:
                if h in HORIZONS:
                    skipped[f'{h}h_missing_quote'] += 1
                continue
            if h in HORIZONS:
                quotes.append(base | {'horizon': h, 'y0': y0, 'p_poly': d['p_poly0'], 'k_mid': d['k_mid0'],
                                      'k_spread': d['k_spread0'], 'gap': d['p_poly0'] - d['k_mid0']})
            b = d['best']
            if b and b['edge'] >= EDGE:
                m = g['kalshi']['markets'][b['market']]
                y = 1.0 if m['result'] == 'yes' else 0.0
                won = y if b['side'] == 'yes' else 1 - y
                row = base | {'rule': None, 'horizon': h, 'ticker': m['ticker'], 'side': b['side'], 'price': b['price'],
                              'fee': b['fee'], 'edge': b['edge'], 'p': b['p'], 'won': won,
                              'pnl': won - b['price'] - b['fee'], 'gross': won - b['price']}
                if h in HORIZONS:
                    trades.append(row | {'rule': f'H={h}h'})
                if first is None:
                    first = row | {'rule': 'first crossing'}
        if first:
            trades.append(first)
    return pd.DataFrame(quotes), pd.DataFrame(trades), dict(skipped)


# ---------------------------------------------------------------- statistics

def rule_stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {'trades': 0}
    pnl = t['pnl'].to_numpy()
    by_day = t.groupby('date')['pnl'].sum().sort_index()
    ci = cluster_ci(pnl, t['date'])
    return {'trades': len(t), 'games': int(t['game'].nunique()), 'days': int(t['date'].nunique()),
            'mean_pnl': _r(pnl.mean()), 'mean_gross': _r(t['gross'].mean()), 'mean_fee': _r(t['fee'].mean()),
            'mean_edge_claimed': _r(t['edge'].mean()), 'mean_price': _r(t['price'].mean()),
            'hit_rate': _r((t['won'] > 0).mean()), 'expected_win_rate': _r(t['p'].mean()),
            'total_pnl': _r(pnl.sum(), 2), 't_game': _r(cluster_t(pnl, t['game']), 2), 't_date': _r(cluster_t(pnl, t['date']), 2),
            'ci95_date_bootstrap': [_r(x) for x in ci], 'worst_day': _r(by_day.min(), 2),
            'max_drawdown': _r(float((by_day.cumsum() - by_day.cumsum().cummax()).min()), 2),
            'share_yes': _r((t['side'] == 'yes').mean())}


def verdict(s: dict) -> tuple[str, str]:
    n, m, t = s.get('trades', 0), s.get('mean_pnl'), s.get('t_date')
    if not n or m is None:
        return 'inconclusive', 'no trades'
    if m > 0 and (t or 0) >= 2:
        return 'edge', f'{n} trades, mean {m * 100:+.1f}c/contract, date-clustered t={t}'
    if m < 0 and (t or 0) <= -1:
        return 'no edge', f'{n} trades, mean {m * 100:+.1f}c/contract, date-clustered t={t}'
    return 'inconclusive', f'{n} trades, mean {m * 100:+.1f}c/contract, date-clustered t={t}'


def brier_table(q: pd.DataFrame) -> dict:
    out = {}
    for (h, league), g in list(q.groupby(['horizon', 'league'])) + [((h, 'ALL'), g) for h, g in q.groupby('horizon')]:
        y, pk, pp = g['y0'].to_numpy(), g['k_mid'].to_numpy(), g['p_poly'].to_numpy()
        diff = (pk - y) ** 2 - (pp - y) ** 2
        out.setdefault(f'{h}h', {})[league] = {
            'games': len(g), 'brier_kalshi_mid': _r(brier(pk, y)), 'brier_polymarket': _r(brier(pp, y)),
            'brier_average': _r(brier((pk + pp) / 2, y)), 'kalshi_minus_poly': _r(diff.mean(), 5),
            't_date': _r(cluster_t(diff, g['date']), 2), 'median_abs_gap': _r(np.median(np.abs(g['gap']))),
            'share_gap_over_5c': _r(float((np.abs(g['gap']) > 0.05).mean())), 'median_kalshi_spread': _r(g['k_spread'].median())}
    return out


# ---------------------------------------------------------------- liquidity map (open Kalshi markets)

SCANNER_SERIES = {'crypto_fair': ('KXBTCD', 'KXBTC', 'KXETHD', 'KXETH'),
                  'range_arb': ('KXBTC', 'KXETH', 'KXINX', 'KXNASDAQ100', 'KXHIGHNY', 'KXHIGHCHI', 'KXHIGHMIA',
                                'KXHIGHAUS', 'KXHIGHLAX', 'KXHIGHDEN'),
                  'ai_forecast / cross_venue': ('KXFEDDECISION', 'KXCPI', 'KXGDP', 'KXAAAGASM', 'KXPAYROLLS', 'KXU3'),
                  'event_consensus': tuple(em.LEAGUES)}


def open_snapshot(path: Path | None = None) -> list[dict]:
    """Every open Kalshi event with its markets (one paged pass, cached per day)."""
    path = path or CACHE / f'open_events_{datetime.now(timezone.utc):%Y%m%d}.json'
    cached = _read(path)
    if cached is not None:
        return cached
    keep = ('ticker', 'status', 'close_time', 'expected_expiration_time', 'volume_fp', 'volume_24h_fp', 'open_interest_fp',
            'yes_bid_dollars', 'yes_ask_dollars', 'title', 'yes_sub_title', 'market_type')
    out, cursor = [], None
    while True:
        q = {'status': 'open', 'with_nested_markets': 'true', 'limit': 200} | ({'cursor': cursor} if cursor else {})
        d = kalshi.get('/events', q)
        for e in d.get('events') or []:
            e['markets'] = [{k: m.get(k) for k in keep} for m in e.get('markets') or []]
            e.pop('settlement_sources', None)
            out.append(e)
        cursor = d.get('cursor')
        if not cursor or not d.get('events'):
            break
    _write(path, out)
    return out


def liquidity_map(events: list[dict], at: datetime) -> dict:
    f = lambda x: float(x or 0)
    cats, series = defaultdict(Counter), defaultdict(Counter)
    for e in events:
        c = 'Combos (KXMVE*)' if e['series_ticker'].startswith('KXMVE') else e.get('category') or 'Other'
        for m in e['markets']:
            v, oi = f(m.get('volume_24h_fp')), f(m.get('open_interest_fp'))
            b, a = f(m.get('yes_bid_dollars')), f(m.get('yes_ask_dollars'))
            end = kalshi.ts(m.get('expected_expiration_time') or m['close_time'])
            days = (end - at.timestamp()) / 86400
            hor = 'le_2d' if days <= 2 else 'le_30d' if days <= 30 else 'gt_30d'
            for k in (cats[c], series[(c, e['series_ticker'])]):
                k['markets'] += 1
                k['vol24'] += v
                k['oi'] += oi
                k[f'vol24_{hor}'] += v
                if 0 < b < a < 1 and 0.05 <= (a + b) / 2 <= 0.95:
                    k['quoted_5_95'] += 1
                    k['spread_sum'] += a - b
                    k['tight_2c'] += a - b <= 0.02 + 1e-9
        cats[c]['events'] += 1
    total = sum(v['vol24'] for v in cats.values())
    covered = {name: sum(v['vol24'] for (c, s), v in series.items() if s in ss) for name, ss in SCANNER_SERIES.items()}

    def row(v):
        return {'markets': v['markets'], 'vol24_contracts': round(v['vol24']), 'share_vol24': _r(v['vol24'] / total if total else 0),
                'open_interest': round(v['oi']), 'vol24_share_le_2d': _r(v['vol24_le_2d'] / v['vol24'] if v['vol24'] else 0, 3),
                'vol24_share_le_30d': _r(v['vol24_le_30d'] / v['vol24'] if v['vol24'] else 0, 3),
                'vol24_share_gt_30d': _r(v['vol24_gt_30d'] / v['vol24'] if v['vol24'] else 0, 3),
                'quoted_5_95': v['quoted_5_95'], 'tight_le_2c': v['tight_2c'],
                'mean_spread_quoted': _r(v['spread_sum'] / v['quoted_5_95'] if v['quoted_5_95'] else None, 3)}
    return {'at': at.isoformat(timespec='seconds'), 'events': len(events), 'markets': sum(len(e['markets']) for e in events),
            'total_vol24_contracts': round(total),
            'categories': {c: row(v) | {'events': v['events']} for c, v in sorted(cats.items(), key=lambda x: -x[1]['vol24'])},
            'top_series': [{'series': s, 'category': c} | row(v) for (c, s), v in sorted(series.items(), key=lambda x: -x[1]['vol24'])[:40]],
            'scanner_coverage_vol24_share': {k: _r(v / total if total else 0) for k, v in covered.items()}}


# ---------------------------------------------------------------- live matcher check

def live_match_check(events: list[dict]) -> dict:
    """Match today's open Kalshi games to open Polymarket games; list every pair for review."""
    sports = {s['sport']: s for s in poly_get(f'{em.GAMMA}/sports')}
    out = {'by_league': {}, 'pairs': [], 'rejected': []}
    for series, info in em.LEAGUES.items():
        league = info['poly']
        teams = team_table(league) if info['kind'] == 'team' else {}
        polys = []
        sid = (sports.get(league) or {}).get('series')
        for off in range(0, 1000, 100):
            page = poly_get(f'{em.GAMMA}/events?series_id={sid}&closed=false&limit=100&offset={off}') if sid else []
            for e in page or []:
                for m in e.get('markets') or []:
                    g = em.poly_game(m, teams)
                    if g and m.get('sportsMarketType') == 'moneyline':
                        polys.append(g)
            if not page or len(page) < 100:
                break
        kal = [em.kalshi_game(e, league, info['kind']) for e in events if e['series_ticker'] == series]
        reasons = Counter()
        for g in [k for k in kal if k]:
            m, why = em.match_game(g, polys)
            reasons[why] += 1
            if m:
                out['pairs'].append({'kalshi': g['event_ticker'], 'kalshi_sides': [s['name'] for s in g['sides']],
                                     'poly': m['poly']['slug'], 'poly_sides': [m['poly']['sides'][m['mapping'][i]]['name'] for i in range(2)]})
            elif why != 'no Polymarket game':
                out['rejected'].append({'kalshi': g['event_ticker'], 'why': why, 'sides': [s['name'] for s in g['sides']]})
        out['by_league'][series] = {'kalshi_games': sum(1 for k in kal if k), 'polymarket_games': len(polys), 'reasons': dict(reasons)}
    return out


# ---------------------------------------------------------------- perps

def perps_snapshot() -> dict:
    """Does Kalshi list perpetual futures? Public margin market data, production and demo (cached per day)."""
    path = CACHE / f'perps_markets_{datetime.now(timezone.utc):%Y%m%d}.json'
    data = _read(path)
    if data is None:
        data = {}
        for env, base in (('prod', 'https://external-api.kalshi.com'), ('demo', 'https://external-api.demo.kalshi.co')):
            try:
                data[env] = poly_get(f'{base}/trade-api/v2/margin/markets?limit=200').get('markets', [])
            except Exception as e:
                data[env] = {'error': str(e)[:120]}
        _write(path, data)
    out = {}
    for env, rows in data.items():
        if not isinstance(rows, list):
            out[env] = rows
            continue
        active = [m for m in rows if m.get('status') == 'active']
        top = sorted(active, key=lambda m: -float(m.get('volume_24h_notional_value_dollars') or 0))[:8]
        out[env] = {'markets': len(rows), 'active': len(active),
                    'asset_classes': dict(Counter(m.get('asset_class') for m in active)),
                    'top_by_24h_notional': [{'ticker': m['ticker'], 'vol24_usd': round(float(m.get('volume_24h_notional_value_dollars') or 0)),
                                             'open_interest_usd': round(float(m.get('open_interest_notional_value_dollars') or 0)),
                                             'leverage_estimate': m.get('leverage_estimate')} for m in top]}
    prod = out.get('prod', {})
    out['finding'] = (
        f"Yes. Kalshi lists perpetual futures through a separate margin API (/trade-api/v2/margin, hosts external-api.kalshi.com "
        f"and external-api.demo.kalshi.co): {prod.get('active', '?')} active on production "
        f"({', '.join(f'{k} {v}' for k, v in (prod.get('asset_classes') or {}).items())}), led by BTC and ETH, and "
        f"{out.get('demo', {}).get('active', '?')} on demo (also FX, equities, energy). Trading needs a separate margin account "
        'that each user must apply for (production is rolling out member by member); the perps fee schedule and funding '
        'endpoints need authentication. Our earlier perps campaign (Sept 2026, see README History) lost money after fees, and '
        'no strategy in the lab has passed on a perps venue, so nothing trades perps yet.')
    return out


# ---------------------------------------------------------------- report

def demo_decision(v: str, s: dict) -> str:
    """The rule set before the study: trade on the demo account when net P&L is positive, or
    inconclusive but not negative, over a sensible sample; otherwise shadow-only until the
    scanner's own scorecard is promising (paper_book.EARN_FIRST)."""
    if v == 'no edge':
        return 'shadow-only (EARN_FIRST): the primary rule loses money with t <= -1'
    if s.get('trades', 0) < 100:
        return 'shadow-only (EARN_FIRST): too few trades to judge'
    if (s.get('mean_pnl') or 0) < 0:
        return (f"shadow-only (EARN_FIRST): net P&L is negative ({s['mean_pnl'] * 100:+.1f}c/contract, t={s.get('t_date')}), "
                'not significant but not the "positive or not negative" result the demo needs')
    return 'trade on the demo account (paper_book.SCANNERS): net P&L ' + ('positive' if v == 'edge' else 'inconclusive, not negative')


def c(x, nd=1):
    return '—' if x is None else f'{x * 100:.{nd}f}'


def write_markdown(res: dict, path: Path) -> None:
    s, liq = res['sample'], res['liquidity_map']
    lines = ['# Kalshi vs Polymarket on the same games', '',
             f"**Verdict: {res['verdict']}.** {res['summary']['verdict_reason']}", '',
             f"**Demo decision:** {res['summary']['decision_for_demo']}", '',
             f"Sample: {s['games']:,} settled games matched on both venues ({', '.join(f'{k} {v}' for k, v in s['games_by_league'].items())}), "
             f"{s['days']} game days, {s['first_start'][:10] if s['first_start'] else '—'} to {s['last_start'][:10] if s['last_start'] else '—'}. "
             f"Quotes: Kalshi hourly candles (bid/ask), Polymarket hourly price history. Fee: ceil(0.07·P·(1−P)) to the cent per contract.", '',
             '## Where Kalshi volume is (open markets, 24h contracts)', '',
             '| category | markets | 24h volume | share | ≤2 days | ≤30 days | >30 days | mean spread (5–95c) |', '|---|---:|---:|---:|---:|---:|---:|---:|']
    for cat, x in list(liq['categories'].items())[:12]:
        lines.append(f"| {cat} | {x['markets']:,} | {x['vol24_contracts']:,} | {c(x['share_vol24'])}% | {c(x['vol24_share_le_2d'], 0)}% | "
                     f"{c(x['vol24_share_le_30d'], 0)}% | {c(x['vol24_share_gt_30d'], 0)}% | {c(x['mean_spread_quoted'])}¢ |")
    lines += ['', 'Share of Kalshi 24h volume in series each scanner covers: ' + ', '.join(
        f'{k} {c(v)}%' for k, v in liq['scanner_coverage_vol24_share'].items()) + '.', '',
        '## Matcher', '', '| series | settled games | drawn | matched | reasons |', '|---|---:|---:|---:|---|']
    for k, x in res['matcher']['history'].items():
        lines.append(f"| {k} | {x['settled_games']:,} | {x['drawn']} | {x['matched']} | {', '.join(f'{a}: {b}' for a, b in x['reasons'].items())} |")
    live = res['matcher']['live_check']
    lines += ['', f"Live check on open markets: {len(live['pairs'])} pairs matched, {len(live['rejected'])} rejected as ambiguous; "
              f"precision checks in the JSON (`matcher.precision`).", '',
              '## Who is closer to the outcome? (Brier, lower is better)', '',
              '| horizon | league | games | Kalshi mid | Polymarket | average | Kalshi − Poly (t, date-clustered) | median |gap| | gap > 5c | median Kalshi spread |',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for h, by in res['brier'].items():
        for lg, x in by.items():
            lines.append(f"| {h} | {lg} | {x['games']} | {x['brier_kalshi_mid']:.4f} | {x['brier_polymarket']:.4f} | {x['brier_average']:.4f} | "
                         f"{x['kalshi_minus_poly']:+.5f} ({x['t_date']}) | {c(x['median_abs_gap'])}¢ | {c(x['share_gap_over_5c'], 0)}% | {c(x['median_kalshi_spread'])}¢ |")
    lines += ['', '## Trading Kalshi toward Polymarket (edge ≥ 3c after the stressed fee, one trade per game)', '',
              '| rule | league | trades | days | P&L ¢/contract | gross ¢ | fee ¢ | claimed edge ¢ | hit % | model win % | t (game) | t (date) | 95% CI (date bootstrap) ¢ | total $ |',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|']
    for rule in ('first crossing', 'H=24h', 'H=6h', 'H=1h'):
        for lg, x in res['rules'].get(rule, {}).items():
            if not x.get('trades'):
                continue
            ci = x['ci95_date_bootstrap']
            lines.append(f"| {rule} | {lg} | {x['trades']} | {x['days']} | {c(x['mean_pnl'], 2)} | {c(x['mean_gross'], 2)} | {c(x['mean_fee'], 2)} | "
                         f"{c(x['mean_edge_claimed'], 2)} | {c(x['hit_rate'])} | {c(x['expected_win_rate'])} | {x['t_game']} | {x['t_date']} | "
                         f"{c(ci[0])} to {c(ci[1])} | {x['total_pnl']} |")
    sens = res['sensitivity_not_selectable']
    if sens:
        lines += ['', 'Sensitivity (reported, not used to choose anything): ' + '; '.join(
            f"{k}: {v.get('trades', 0)} trades, {c(v.get('mean_pnl'), 2)}¢, t(date) {v.get('t_date')}"
            for k, v in sens.items() if isinstance(v, dict) and 'trades' in v) + '; by claimed edge: ' + '; '.join(
            f"{k}: {v.get('trades', 0)} trades, {c(v.get('mean_pnl'), 2)}¢, t {v.get('t_date')}"
            for k, v in sens.get('first_crossing_by_edge', {}).items()) + '.']
    lines += ['', '## Perps', '', res.get('perps', {}).get('finding', ''), '', '## Caveats', ''] + [f'- {x}' for x in res['summary']['caveats']]
    path.write_text('\n'.join(lines) + '\n')


# ---------------------------------------------------------------- main

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--per-league', type=int, default=PER_LEAGUE)
    ap.add_argument('--snapshot', type=str, default=None, help='cached open-events snapshot to use for the liquidity map')
    args = ap.parse_args(argv)
    t0 = time.time()
    snap_path = Path(args.snapshot) if args.snapshot else None
    events = open_snapshot(snap_path)
    at = datetime.fromtimestamp((snap_path or CACHE).stat().st_mtime, timezone.utc) if snap_path else datetime.now(timezone.utc)
    liq = liquidity_map(events, at)
    print('liquidity map done', flush=True)
    live = live_match_check(events)
    print('live matcher:', {k: v['reasons'] for k, v in live['by_league'].items()}, flush=True)
    games, report = build_sample(args.per_league)
    attach_quotes(games)
    quotes, trades, skipped = observations(games)
    rules = {}
    for rule, t in trades.groupby('rule'):
        rules[rule] = {'ALL': rule_stats(t)} | {lg: rule_stats(x) for lg, x in t.groupby('league')}
    primary = rules.get('first crossing', {}).get('ALL', {'trades': 0})
    v, reason = verdict(primary)
    starts = sorted(g['start'] for g in games)
    res = {
        'verdict': v,
        'summary': {
            'verdict_reason': f'Primary rule (first hourly crossing 24h..1h before start, edge >= {EDGE:.2f} after the '
                              f'stressed fee): {reason}.',
            'decision_for_demo': None,
            'seconds': round(time.time() - t0),
        },
        'liquidity_map': liq,
        'matcher': {'live_check': live, 'history': report,
                    'rules': 'league + ET date + both participants; each Kalshi outcome maps to exactly one Polymarket '
                             'outcome, by code or name, and at least one side confirmed by name; doubleheaders need equal '
                             'start times; games the venues settled differently or 50/50 are dropped.'},
        'sample': {'window': [WINDOW_START, WINDOW_END], 'per_league_cap': args.per_league, 'seed': SEED,
                   'games': len(games), 'days': len({g['kalshi']['date'] for g in games}),
                   'first_start': em.utc(starts[0]).isoformat() if starts else None,
                   'last_start': em.utc(starts[-1]).isoformat() if starts else None,
                   'games_by_league': dict(Counter(g['league'] for g in games)), 'quotes_by_horizon':
                       {f'{h}h': int((quotes['horizon'] == h).sum()) for h in HORIZONS} if not quotes.empty else {},
                   'skipped': skipped},
        'brier': brier_table(quotes) if not quotes.empty else {},
        'rules': rules,
        'sensitivity_not_selectable': {},
    }
    if not trades.empty:  # the same trades with Kalshi's actual fee (per-contract, $0.0001) for reference only
        ft = trades[trades['rule'] == 'first crossing'].copy()
        mult = ft['series'].map(lambda s: 0.5 if s == 'KXMLBGAME' else 1.0)
        actual = [kalshi.taker_fee(p, 100, m) / 100 for p, m in zip(ft['price'], mult)]
        ft['pnl'] = ft['won'] - ft['price'] - actual
        ft['fee'] = actual
        res['sensitivity_not_selectable']['first_crossing_actual_fee_100_lots'] = rule_stats(ft)
        for half, x in (('first half', trades[(trades['rule'] == 'first crossing') & (trades['start'] < np.median(starts))]),
                        ('second half', trades[(trades['rule'] == 'first crossing') & (trades['start'] >= np.median(starts))])):
            res['sensitivity_not_selectable'][f'first_crossing_{half.replace(" ", "_")}'] = rule_stats(x)
        gap = trades[trades['rule'] == 'first crossing']
        res['sensitivity_not_selectable']['first_crossing_by_edge'] = {
            lbl: rule_stats(gap[(gap['edge'] >= lo) & (gap['edge'] < hi)])
            for lbl, lo, hi in (('3-5c', 0.03, 0.05), ('5-10c', 0.05, 0.10), ('10c+', 0.10, 9))}
    res['summary']['decision_for_demo'] = demo_decision(v, primary)
    if not quotes.empty:
        q1 = quotes[quotes['horizon'] == 1]
        far = q1[(q1['gap'].abs() > 0.15)]
        res['matcher']['precision'] = {
            'live_pairs_matched': len(live['pairs']), 'live_rejected_ambiguous': len(live['rejected']),
            'history_1h_quotes': len(q1), 'history_1h_gap_over_15c': len(far),
            'history_1h_gap_over_15c_examples': far.sort_values('gap', key=abs, ascending=False).head(10)[
                ['game', 'slug', 'p_poly', 'k_mid', 'k_spread']].to_dict('records'),
            'note': 'A wrong match (other game or swapped teams) shows up as a large price gap; games whose venues '
                    'settled differently are counted in matcher.history.reasons.'}
    res['perps'] = perps_snapshot()
    res['summary']['caveats'] = [
        'Recall is not precision: slug lookup misses games whose Polymarket codes differ from Kalshi\'s (college, NHL, WNBA); '
        'the misses depend on team codes, not on prices or outcomes, so they shrink the sample without biasing it.',
        'Quotes are hourly: Kalshi candle closes (standing top of book, no size) and Polymarket\'s hourly price (its mid, or '
        'last trade when its spread is wide). Gaps that live for minutes are invisible here, and a fill at the candle ask is assumed.',
        'The live scanner uses Polymarket\'s live book (mid only when its spread <= 3c) every 5 minutes; the study cannot see '
        'historical Polymarket spreads, so it is a slightly looser reference than the scanner uses.',
        'Rules differ in rare cases: MLB games cancelled or moved > 2 days (Kalshi fair price, Polymarket waits), tennis '
        'walkovers (50/50 vs fair price). Games the venues settled differently or 50/50 are dropped.',
        'Tennis history covers only ' + PLAYER_WINDOW_START + ' onward (listing by day); team sports from ' + WINDOW_START + '.',
        'Sportsbook odds (The Odds API) are not in the study: historical odds need a paid plan. The scanner uses them only '
        'when ODDS_API_KEY is set.',
    ]
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / 'kalshi_polymarket.json').write_text(json.dumps(res, indent=1, default=str))
    write_markdown(res, RESULTS / 'kalshi_polymarket.md')
    trades.to_csv(CACHE / 'trades.csv', index=False)
    quotes.to_csv(CACHE / 'quotes.csv', index=False)
    print(json.dumps({'verdict': v, 'reason': reason, 'sample': res['sample']}, indent=1, default=str))


if __name__ == '__main__':
    main()
