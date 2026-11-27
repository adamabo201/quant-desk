"""Full-set arbitrage in Polymarket negRisk events (Saguillo, Ghafouri, Kiffer & Suarez-Tangil 2025, arXiv 2508.03474).

    python -m lab.research.studies.polymarket_negrisk              # development window only (appends the 8 trials)
    python -m lab.research.studies.polymarket_negrisk --holdout    # the one holdout look of the dev-selected rule
                                                                   # (refused once done; --force: contaminated re-run)

Experiment ``lab/experiments/polymarket-negrisk-sum-arb.toml`` (pre-registered 2026-11-15). Data only (ADR 0026): no
key, no order, no signing.

In a negRisk event exactly one of the mutually exclusive outcomes resolves YES, so buying every outcome's YES pays $1
and buying every outcome's NO pays (legs - 1). A set bought for less, after fees and slippage, is locked profit.

* Universe: every closed, non-augmented negRisk gamma event with volume >= $10k and >= 2 markets whose markets all
  resolved; listed before any tape is read (``universe``).
* Tape: the event's taker fills (data-api v2 ``/trades?event_id=``, cursor pages of 1,000), cached per event. Each
  print is one side of one leg's book: a taker BUY of YES at p (or SELL of NO at 1 - p) shows a YES ask at p; a taker
  SELL of YES at p (or BUY of NO at 1 - p) a YES bid at p (``quotes``).
* Decision at each minute's end m: the legs live at m (created at or before m, not closed) each need a same-side print
  in [m - lookback, m). The YES set costs sum(ask + 1c + fee); the NO set sum(1 - bid + 1c + fee); the stressed fee is
  rate x P x (1 - P) at the larger of the market's own rate and its category's (``stressed_rate``). Flag when the
  guaranteed payout (1, or live legs - 1) less that cost >= min_edge.
* Confirmation from the tape (prints are not a book): each leg fills at its first same-side print in [m, m + 15 min),
  at that print + 1c and the stressed fee; a leg with no such print and the flag is unconfirmed, no trade. Set size is
  the smallest fill print. P&L is the actual resolution payout of the live legs less the fill cost; capital is locked
  to the event's last close. One trade per event and side per fill window.
"""
from __future__ import annotations

import argparse
import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.research import cash_hurdle, registry
from lab.research.studies import polymarket_tape as tape
from lab.research.studies.kalshi_maker import CASH_SPREAD, wcluster_t
from lab.research.studies.polymarket_smart_money import _read, _ts, _write, get

EXPERIMENT = 'polymarket-negrisk-sum-arb'
STUDY = 'polymarket_negrisk'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
CACHE = tape.CACHE.parent / 'polymarket_negrisk'
EVENTS = 'https://gamma-api.polymarket.com/events/keyset'
TRADES_V2 = 'https://data-api.polymarket.com/v2/trades'
EVENT_PAGE = 50            # /events pages above 50 are served gzip-only
TRADE_PAGE = 1000          # the v2 maximum
MINUTE, YEAR = 60, 365 * 86400
END_MIN, END_MAX = '2025-01-01T00:00:00Z', '2026-11-14T00:00:00Z'
CATEGORY_RATES = {'crypto': 0.07, 'sports': 0.05, 'esports': 0.05, 'economy': 0.05, 'economics': 0.05,
                  'culture': 0.05, 'pop-culture': 0.05, 'weather': 0.05, 'politics': 0.04, 'finance': 0.04,
                  'mentions': 0.04, 'tech': 0.04, 'geopolitics': 0.04}
UNKNOWN_RATE = 0.07
QCOLS = ['ts', 'leg', 'kind', 'px', 'size']


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    f, g = exp.fixed, exp.grid
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout), 'sides': list(g['side']),
            'lookbacks': [int(x) for x in g['lookback_minutes']], 'edges': [float(x) for x in g['min_edge']],
            'fill': int(f['fill_minutes']) * MINUTE, 'slippage': float(f['slippage']),
            'min_volume': float(f['min_volume']), 'max_volume': float(f['max_volume']),
            'min_trades': int(f['min_trades']),
            'min_events': int(f['min_events']), 'min_capacity': float(f['min_capacity_usd_year'])}


def _epoch(day: str, end: bool = False) -> int:
    return int((pd.Timestamp(day, tz='UTC') + pd.Timedelta(days=1 if end else 0)).timestamp())


# ---------------------------------------------------------------- reads (cached, keyless)

def events(refresh: bool = False) -> list[dict]:
    """Every closed negRisk event ending 2025-01-01..2026-11-14 with volume >= $10k, the fields the study needs."""
    path = CACHE / 'events.json.gz'
    cached = None if refresh else _read(path)
    if cached is not None:
        return cached
    part = CACHE / 'events.partial.json.gz'
    state = _read(part) or {'out': [], 'cursor': None, 'pages': 0}
    out, cursor, pages = state['out'], state['cursor'], state['pages']
    while True:
        params = {'closed': 'true', 'limit': EVENT_PAGE, 'volume_min': 10000, 'end_date_min': END_MIN,
                  'end_date_max': END_MAX}
        page = get(EVENTS, params | ({'after_cursor': cursor} if cursor else {}))
        for e in page.get('events') or []:
            if not e.get('negRisk'):
                continue
            out.append({'id': str(e['id']), 'augmented': bool(e.get('negRiskAugmented')),
                        'volume': float(e.get('volume') or 0), 'tags': [t.get('slug') for t in e.get('tags') or []],
                        'markets': [{'cid': m.get('conditionId'), 'created': m.get('createdAt'),
                                     'closed': m.get('closedTime'), 'prices': m.get('outcomePrices'),
                                     'fees_enabled': bool(m.get('feesEnabled')),
                                     'fee_rate': float((m.get('feeSchedule') or {}).get('rate') or 0.0)}
                                    for m in e.get('markets') or []]})
        cursor, pages = page.get('next_cursor'), pages + 1
        if not cursor or not page.get('events'):
            break
        if pages % 100 == 0:
            _write(part, {'out': out, 'cursor': cursor, 'pages': pages})
            print(f'events: {pages} pages, {len(out)} negRisk so far', flush=True)
    _write(path, out)
    part.unlink(missing_ok=True)
    return out


def stressed_rate(own_rate: float, fees_enabled: bool, tags: list[str]) -> float:
    """The larger of the market's own taker rate and its category's (Fee Structure V2); an unknown category 0.07."""
    cats = [CATEGORY_RATES[t] for t in tags if t in CATEGORY_RATES]
    return max(own_rate if fees_enabled else 0.0, max(cats) if cats else UNKNOWN_RATE)


def _yes_price(prices) -> float | None:
    try:
        p = [float(x) for x in (json.loads(prices) if isinstance(prices, str) else prices)]
    except (TypeError, ValueError):
        return None
    return p[0] if len(p) == 2 and p[0] in (0.0, 0.5, 1.0) and abs(p[0] + p[1] - 1) < 1e-9 else None


def universe(evs: list[dict], min_volume: float, max_volume: float) -> list[dict]:
    """Closed non-augmented negRisk events in the volume band, >= 2 markets, every market resolved; epoch times."""
    out = []
    for e in evs:
        if e['augmented'] or not min_volume <= e['volume'] <= max_volume or len(e['markets']) < 2:
            continue
        legs = []
        for m in e['markets']:
            y = _yes_price(m['prices'])
            if y is None or not m['cid'] or not m['created'] or not m['closed']:
                legs = None
                break
            legs.append({'cid': m['cid'], 'created': _ts(m['created']), 'closed': _ts(m['closed']), 'yes': y,
                         'rate': stressed_rate(m['fee_rate'], m['fees_enabled'], e['tags']),
                         'own_rate': m['fee_rate'] if m['fees_enabled'] else 0.0})
        if legs:
            cat = next((t for t in e['tags'] if t in CATEGORY_RATES), 'unknown')
            out.append({'id': e['id'], 'volume': e['volume'], 'category': cat, 'legs': legs,
                        'start': min(x['created'] for x in legs), 'end': max(x['closed'] for x in legs)})
    return sorted(out, key=lambda e: int(e['id']))


def event_tape(event_id: str) -> list[list] | None:
    """The event's taker fills [ts, cid, side (+1 BUY / -1 SELL), outcome index, price, size], newest first."""
    path = CACHE / 'tape' / f'{event_id}.json.gz'
    cached = _read(path)
    if cached is not None:
        return cached
    part = CACHE / 'tape' / f'{event_id}.partial.json.gz'
    state = _read(part) or {'rows': [], 'cursor': None}
    rows, cursor = state['rows'], state['cursor']
    while True:
        params = {'event_id': event_id, 'limit': TRADE_PAGE, 'taker_only': 'true'}
        page = get(TRADES_V2, params | ({'cursor': cursor} if cursor else {}))
        if 'error' in page and 'data' not in page:
            if cursor is None:
                return None
            rows, cursor = [], None     # an expired cursor: start the walk again
            continue
        rows += [[int(r['timestamp']), r['condition_id'], 1 if r['side'] == 'BUY' else -1, int(r['outcome_index']),
                  float(r['price']), float(r['size'])] for r in page.get('data') or []]
        cursor = (page.get('pagination') or {}).get('next_cursor')
        if not cursor:
            break
        if len(rows) % (50 * TRADE_PAGE) == 0:
            _write(part, {'rows': rows, 'cursor': cursor})
    _write(path, rows)
    part.unlink(missing_ok=True)
    return rows


def quotes(rows: list[list], legs: list[dict]) -> pd.DataFrame:
    """Each print as a YES ask (kind +1) or YES bid (kind -1) of its leg, oldest first."""
    index = {x['cid']: i for i, x in enumerate(legs)}
    df = pd.DataFrame(rows, columns=['ts', 'cid', 'side', 'outcome', 'price', 'size'])
    df = df[df['cid'].isin(index)]
    if df.empty:
        return pd.DataFrame(columns=QCOLS)
    yes = df['outcome'] == 0
    kind = np.where(yes, df['side'], -df['side'])        # BUY YES / SELL NO lift the YES ask
    px = np.where(yes, df['price'], 1 - df['price'])     # in YES terms
    out = pd.DataFrame({'ts': df['ts'].to_numpy(), 'leg': df['cid'].map(index).to_numpy(), 'kind': kind,
                        'px': px, 'size': df['size'].to_numpy()})
    return out.sort_values('ts', kind='stable').reset_index(drop=True)


# ---------------------------------------------------------------- the scan

def _fee(p, rate):
    return rate * p * (1 - p)


def scan(ev: dict, q: pd.DataFrame, side: str, lookback: int, min_edge: float, window: tuple[int, int],
         fill: int, slippage: float, own_fee: bool = False, at_quote: bool = False) -> tuple[list[dict], dict]:
    """Flagged and tape-confirmed full sets of one event and side, decisions in [window). ``at_quote`` (diagnostic)
    fills at the decision quotes with no confirmation: the print-only gap, an upper bound."""
    lo, hi = window
    kind = 1 if side == 'yes' else -1
    legs = ev['legs']
    n = len(legs)
    s = q[(q['kind'] == kind) & (q['ts'] < hi + fill)]
    counts = {'flags': 0, 'unconfirmed': 0}
    if s.empty:
        return [], counts
    buy = s['px'].to_numpy() if side == 'yes' else 1 - s['px'].to_numpy()   # the price of the token bought
    ts, leg, size = s['ts'].to_numpy(), s['leg'].to_numpy(), s['size'].to_numpy()
    mins = np.unique((ts // MINUTE + 1) * MINUTE)
    mins = mins[(mins >= lo) & (mins < hi)]
    if not len(mins):
        return [], counts
    created = np.array([x['created'] for x in legs])
    closed = np.array([x['closed'] for x in legs])
    yes = np.array([x['yes'] for x in legs])
    rate = np.array([x['own_rate'] if own_fee else x['rate'] for x in legs])
    payout = yes if side == 'yes' else 1 - yes
    won_at = closed[yes == 1.0].min() if (yes == 1.0).any() else np.inf   # the event is decided once a YES closes
    mins = mins[mins < won_at]
    live = (created[None, :] <= mins[:, None]) & (closed[None, :] > mins[:, None])
    cost = np.zeros((len(mins), n))
    per_leg = [np.flatnonzero(leg == i) for i in range(n)]
    for i, idx in enumerate(per_leg):
        if not len(idx):
            cost[:, i] = np.nan
            continue
        t = ts[idx]
        j = np.searchsorted(t, mins, side='left') - 1          # the last print strictly before m
        p = buy[idx][np.maximum(j, 0)]
        ok = (j >= 0) & (t[np.maximum(j, 0)] >= mins - lookback * MINUTE)
        cost[:, i] = np.where(ok, p + slippage + _fee(p, rate[i]), np.nan)
    nlive = live.sum(axis=1)
    cost = np.where(live, cost, 0.0)
    total = cost.sum(axis=1)                                     # NaN when a live leg has no fresh print
    guaranteed = 1.0 if side == 'yes' else nlive - 1.0
    edge = guaranteed - total
    flag = (nlive >= 2) & np.isfinite(edge) & (edge >= min_edge - 1e-12)
    out, free_at = [], -1
    for k in np.flatnonzero(flag):
        m = int(mins[k])
        if m < free_at:
            continue
        counts['flags'] += 1
        on = np.flatnonzero(live[k])
        if at_quote:
            fills = [(cost[k, i], np.nan) for i in on]
        else:
            fills = []
            for i in on:
                idx = per_leg[i]
                j = np.searchsorted(ts[idx], m, side='left')
                if j >= len(idx) or ts[idx][j] >= m + fill:
                    break
                p = buy[idx][j]
                fills.append((p + slippage + _fee(p, rate[i]), size[idx][j]))
            if len(fills) < len(on):
                counts['unconfirmed'] += 1
                continue
        paid = float(sum(c for c, _ in fills))
        out.append({'event_id': ev['id'], 'category': ev['category'], 'side': side, 'ts': m, 'legs': len(on),
                    'quote_edge': float(edge[k]), 'cost': paid, 'payout': float(payout[on].sum()),
                    'pnl': float(payout[on].sum()) - paid,
                    'size': float(np.nanmin([z for _, z in fills])) if not at_quote else float('nan'),
                    'hold_years': max(3600, ev['end'] - m) / YEAR})
        free_at = m + fill
    return out, counts


# ---------------------------------------------------------------- build and score

def live_in(ev: dict, window: tuple[int, int]) -> bool:
    return ev['start'] < window[1] and ev['end'] >= window[0]


VARIANTS = {'grid': {}, 'own_fee': {'own_fee': True}, 'no_slippage': {'slippage': 0.0}, 'at_quote': {'at_quote': True}}


def event_trades(ev: dict, q: pd.DataFrame, rule_list: list[dict], window: tuple[int, int], cfg: dict) -> dict:
    """{(variant, rule index): (trade rows, flag counts)} of one event: every rule and diagnostic in one pass."""
    out = {}
    for v, kw in VARIANTS.items():
        for i, r in enumerate(rule_list):
            out[v, i] = scan(ev, q, r['side'], r['lookback_minutes'], r['min_edge'], window, cfg['fill'],
                             kw.get('slippage', cfg['slippage']), own_fee=kw.get('own_fee', False),
                             at_quote=kw.get('at_quote', False))
    return out


def collect(window_days: list[str], cfg: dict, rule_list: list[dict], workers: int = 8) -> tuple[dict, dict, dict]:
    """Scan the universe's events live in the window, one event in memory per worker; each tape is cut at the
    window's end plus one fill window before it is priced. Returns the trades per (variant, rule), the sample and the
    per-event input digests (the trial fingerprint)."""
    lo, hi = _epoch(window_days[0]), _epoch(window_days[1], end=True)
    every = events()
    evs = [e for e in universe(every, cfg['min_volume'], cfg['max_volume']) if live_in(e, (lo, hi))]
    big = [e for e in universe(every, math.nextafter(cfg['max_volume'], math.inf), math.inf) if live_in(e, (lo, hi))]

    def work(e):
        rows = event_tape(e['id'])
        if rows is None:
            return None
        q = quotes(rows, e['legs'])
        q = q[q['ts'] < hi + cfg['fill']].reset_index(drop=True)
        return len(q), registry.input_fingerprint({'quotes': q}), event_trades(e, q, rule_list, (lo, hi), cfg)

    acc = {k: ([], {'flags': 0, 'unconfirmed': 0}) for k in ((v, i) for v in VARIANTS for i in range(len(rule_list)))}
    digests, unread, prints, legs, vol = {}, 0, 0, 0, 0.0
    with ThreadPoolExecutor(workers) as ex:
        for n, (e, got) in enumerate(zip(evs, ex.map(work, evs)), 1):
            if n % 250 == 0:
                print(f'{STUDY}: {n}/{len(evs)} events scanned', flush=True)
            if got is None:
                unread += 1
                continue
            k, digest, per = got
            prints, legs, vol, digests[e['id']] = prints + k, legs + len(e['legs']), vol + e['volume'], digest
            for key, (rows, counts) in per.items():
                acc[key][0].extend(rows)
                acc[key][1]['flags'] += counts['flags']
                acc[key][1]['unconfirmed'] += counts['unconfirmed']
    sample = {'window': list(window_days), 'events': len(evs), 'events_read': len(digests), 'events_unread': unread,
              'prints': prints, 'legs': legs, 'volume_read': vol, 'events_over_max_volume': len(big),
              'volume_over_max': float(sum(e['volume'] for e in big))}
    return {k: (pd.DataFrame(rows), counts) for k, (rows, counts) in acc.items()}, sample, digests


def stats(tr: pd.DataFrame, row: dict, years: float) -> dict:
    out = dict(row) | {'trades': len(tr), 'events': int(tr['event_id'].nunique()) if len(tr) else 0}
    if len(tr) < 2:
        return out
    x, w = tr['pnl'].to_numpy(), np.ones(len(tr))
    date = pd.to_datetime(tr['ts'], unit='s', utc=True).dt.strftime('%Y-%m-%d')
    out.update({'mean_pnl': float(x.mean()), 't_event': wcluster_t(x, w, tr['event_id']), 't_date': wcluster_t(x, w, date),
                'mean_legs': float(tr['legs'].mean()), 'mean_cost': float(tr['cost'].mean()),
                'mean_hold_days': float(tr['hold_years'].mean() * 365), 'hit_rate': float((x > 0).mean())})
    if tr['size'].notna().all():
        z = tr['size'].to_numpy()
        profit = float((x * z).sum())
        cap = float((tr['cost'] * z * tr['hold_years']).sum())
        out.update({'median_size': float(np.median(z)), 'profit_usd': profit,
                    'capacity_usd_year': profit / years if years > 0 else None,
                    'roc_ann': profit / cap if cap > 0 else None})
    return out


def rules(cfg: dict) -> list[dict]:
    return [{'side': s, 'lookback_minutes': lb, 'min_edge': me}
            for s in cfg['sides'] for lb in cfg['lookbacks'] for me in cfg['edges']]


def select(grid: list[dict], cfg: dict) -> dict | None:
    ok = [g for g in grid if g['trades'] >= cfg['min_trades'] and g['events'] >= cfg['min_events']
          and isinstance(g.get('t_event'), float) and math.isfinite(g['t_event'])]
    return max(ok, key=lambda g: g['t_event']) if ok else None


def dev_bar(sel: dict | None) -> bool:
    """The dev-selected rule goes to its holdout only with net > 0 per set and event-clustered t >= 2."""
    return bool(sel) and sel.get('mean_pnl', 0) > 0 and sel.get('t_event', 0) >= 2


def verdict(hold: dict, cash: float | None, cfg: dict) -> tuple[str, str]:
    if hold.get('events', 0) < cfg['min_events']:
        return 'inconclusive', (f"The selected rule traded only {hold.get('events', 0)} independent holdout events "
                                f"(needs {cfg['min_events']}).")
    bar = None if cash is None else cash + CASH_SPREAD
    ok = (hold.get('mean_pnl', 0) > 0 and hold.get('t_event', 0) >= 2
          and (hold.get('capacity_usd_year') or 0) >= cfg['min_capacity']
          and bar is not None and (hold.get('roc_ann') or -1) >= bar)
    if ok:
        return 'edge', ('The dev-selected rule clears the holdout bar: net > 0 per set, event-clustered t >= 2, '
                        'the capacity floor and the cash bar.')
    return 'no edge', 'The dev-selected rule does not clear the holdout bar after the stressed fees and slippage.'


def _years(window_days: list[str]) -> float:
    return (_epoch(window_days[1], end=True) - _epoch(window_days[0])) / YEAR


def evaluate(scans: dict, rule_list: list[dict], window_days: list[str]) -> dict:
    years = _years(window_days)
    out = {v: [stats(scans[v, i][0], r | scans[v, i][1], years) for i, r in enumerate(rule_list)] for v in VARIANTS}
    out['by_category'] = [stats(g, r | {'category': k}, years) for i, r in enumerate(rule_list)
                          for k, g in (scans['grid', i][0].groupby('category') if len(scans['grid', i][0]) else [])]
    return out


def append_trials(grid: list[dict], window: list[str], at: str, inputs: dict,
                  provenance: tuple[str | None, str]) -> None:
    """Every rule is a trial, stamped with the fingerprint of the loaded ``inputs`` (#2099)."""
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'side': g['side'], 'lookback_minutes': g['lookback_minutes'],
                                        'min_edge': g['min_edge']},
                             'start': window[0], 'end': window[1], 'trades': g['trades'], 'events': g['events'],
                             'mean_pnl': g.get('mean_pnl'), 't_stat': g.get('t_event'), 't_date': g.get('t_date'),
                             'roc_ann': g.get('roc_ann'), 'capacity_usd_year': g.get('capacity_usd_year')}
                            for g in grid],
                           registry.input_fingerprint(inputs), provenance, path=TRIALS)


def _inputs(digests: dict, sample: dict) -> dict:
    return {'events': sorted(digests.items()), 'sample': sample}


def develop(cfg: dict) -> dict:
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    scans, sample, digests = collect(cfg['dev'], cfg, rules(cfg))
    ev = evaluate(scans, rules(cfg), cfg['dev'])
    append_trials(ev['grid'], cfg['dev'], at, _inputs(digests, sample), provenance)
    sel = select(ev['grid'], cfg)
    passed = dev_bar(sel)
    reason = 'Development window only; the holdout has not been looked at. ' + (
        f"Dev-selected rule: {sel['side'].upper()} set, quotes <= {sel['lookback_minutes']} min old, edge >= "
        f"{100 * sel['min_edge']:.1f}c: {sel['trades']} confirmed sets / {sel['events']} events, "
        f"{100 * sel.get('mean_pnl', 0):+.2f}c per set, event t {sel.get('t_event', float('nan')):.2f}"
        + ('' if passed else '; FAIL on dev: below the develop bar (net > 0 and event t >= 2), no holdout look')
        + '.' if sel else 'FAIL on dev: no rule reached the minimum confirmed sets and events.')
    return {'experiment': EXPERIMENT, 'study': STUDY, 'developed_at': at, 'sample': {'dev': sample},
            'rules': {**ev, 'selected': sel, 'dev_bar': passed}, 'summary': {'verdict_reason': reason},
            'holdout': None, 'verdict': None if passed else 'no edge'}


def holdout(res: dict, cfg: dict, force: bool) -> dict:
    rs = res.get('rules') or {}
    sel = rs.get('selected')
    if not sel or not rs.get('dev_bar'):
        raise SystemExit(f'{EXPERIMENT}: no dev-selected rule cleared the develop bar; nothing to look at')
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the holdout was already evaluated on {res['holdout']['at']}; "
                         're-running needs --force and is recorded as contaminated')
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    grid = rules(cfg)
    scans, sample, digests = collect(cfg['holdout'], cfg, grid)
    diag = evaluate(scans, grid, cfg['holdout'])
    hold = diag['grid'][grid.index({k: sel[k] for k in ('side', 'lookback_minutes', 'min_edge')})]
    append_trials([hold], cfg['holdout'], at, _inputs(digests, sample), provenance)
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *cfg['holdout'])
    v, why = verdict(hold, cash, cfg)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': hold, 'looks': len(res.get('previous_holdouts') or []) + 1,
                      'cash_rate': cash, 'cash_bar': None if cash is None else cash + CASH_SPREAD,
                      'cash_reason': cash_err, 'diagnostics': diag}
    res['sample']['holdout'] = sample
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = v if not res['contaminated'] else 'no edge'
    res['summary']['verdict_reason'] = why + (' (contaminated re-run: fails by rule)' if res['contaminated'] else '')
    return res


# ---------------------------------------------------------------- report

HEAD = ['| side | lookback | min edge | slice | flags | unconfirmed | sets | events | net per set | t (event) | '
        't (date) | legs | cost | hold days | median size | $/yr | ann. RoC |',
        '|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']


def _f(v, fmt):
    return '—' if v is None or (isinstance(v, float) and not math.isfinite(v)) else format(v, fmt)


def _row(g: dict) -> str:
    head = (f"| {g['side']} | {g['lookback_minutes']}m | {100 * g['min_edge']:.1f}c | {g.get('category', '')} | "
            f"{g.get('flags', '—')} | {g.get('unconfirmed', '—')} | {g['trades']} | {g['events']} |")
    if 'mean_pnl' not in g:
        return head + ' — |' * 9
    return head + (f" {100 * g['mean_pnl']:+.2f}c | {_f(g['t_event'], '.2f')} | {_f(g['t_date'], '.2f')} | "
                   f"{g['mean_legs']:.1f} | {g['mean_cost']:.3f} | {g['mean_hold_days']:.1f} | "
                   f"{_f(g.get('median_size'), '.0f')} | {_f(g.get('capacity_usd_year'), ',.0f')} | "
                   f"{_f(g.get('roc_ann'), '+.1%')} |")


def _table(title: str, rows: list[dict]) -> list[str]:
    return ['', f'## {title}', '', *HEAD, *[_row(g) for g in rows]]


def write_markdown(res: dict, path) -> None:
    d = res['sample']['dev']
    r = res['rules']
    lines = ['# Full-set arbitrage in Polymarket negRisk events', '', f"**{res['summary']['verdict_reason']}**", '',
             f"Data: {d['events_read']} of {d['events']} closed non-augmented negRisk events live in the dev window "
             f"{d['window'][0]}..{d['window'][1]} ({d['legs']} legs, {d['prints']} taker prints; "
             f"{d['events_unread']} tapes unreadable).", '',
             'Costs: every leg at its confirming print + 1c slippage and the taker fee rate x P(1-P) at the larger of '
             "the market's own rate and its category's. Capital is locked to the event's last close. Sets are "
             'confirmed only when every live leg prints on the same side within 15 minutes after the decision.']
    lines += _table('Rules on the development window (every row is a trial)', r['grid'])
    lines += _table("With each market's own recorded fee (diagnostic)", r['own_fee'])
    lines += _table('Without slippage (diagnostic)', r['no_slippage'])
    lines += _table('At the decision quotes, unconfirmed (diagnostic upper bound, not executable)', r['at_quote'])
    lines += _table('By category (dev, diagnostic)', r['by_category'])
    h = res.get('holdout')
    if h:
        hd = res['sample']['holdout']
        cash = '—' if h['cash_rate'] is None else f"{h['cash_rate']:.2%}, cash bar {h['cash_bar']:.2%}"
        lines += ['', '## Holdout (one look)', '',
                  f"Window {hd['window'][0]}..{hd['window'][1]}: {hd['events_read']} events. "
                  f"Mean 13-week T-bill {cash}.", '', *HEAD, _row(h['selected'])]
        lines += _table('Every rule on the holdout (diagnostic, not trials)', h['diagnostics']['grid'])
    lines += ['', '## Caveats', '',
              '- Prints are not a book: a confirming print shows the price traded, not that it was still there for us; '
              'the 1c per leg and the smallest print as size stand in for queue and depth.',
              '- Only events that have closed are in the universe, as every resolution study must.',
              '- A NO set could be converted to cash at once through the negRisk adapter; the study locks it to '
              'resolution anyway (stressed).']
    path.write_text('\n'.join(lines) + '\n')


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.polymarket_negrisk')
    ap.add_argument('--holdout', action='store_true', help='the one holdout look of the dev-selected rule')
    ap.add_argument('--force', action='store_true', help='re-run a holdout look (recorded as contaminated)')
    args = ap.parse_args(argv)
    if args.holdout:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    cfg = spec()
    path = RESULTS / f'{STUDY}.json'
    res = holdout(json.loads(path.read_text()), cfg, args.force) if args.holdout else develop(cfg)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(res['summary']['verdict_reason'])


if __name__ == '__main__':
    main()
