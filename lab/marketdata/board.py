"""Markets payloads of the v2 trader room (docs/product/ui-spec.md, "v2: trader room" -> "New payload fields"), built from
the cross-venue snapshots (``lab.marketdata.cross``, mainnet public data) and the scanners' records. Read-only.

    record(snaps)                   one history point per coin (the marketdata job, every minute), kept KEEP_DAYS
    cross_venue(snaps)              the v2 fields of ``cross_venue`` in /api/desk: reference, venues[], rows[], events[]
    detail(coin, range, snap)       the v2 fields of /api/markets/cross: series (reference, deviation, funding), brackets
    events()                        matched Kalshi questions against Polymarket and sportsbooks

The reference price is Coinbase spot (USD). Prices are USD (USDT legs converted at the USDT/USD mid, as in ``cross``);
``funding_ann`` is a fraction a year (0.098 = 9.8%). A stale or failed leg has null values and says why (``error``;
``blocked`` when the venue refused us by region, as Binance and Bybit can do from a cloud region with HTTP 451/403). History
starts when the recording started: a series or a 24 h change that reaches back further is shorter, or null.
Each row's ``scenarios`` are its candidates on fresh quotes between two different venues, and ``best`` is the one with
the widest net: ``spot_gap`` (long the cheapest spot, short the richest, now: ``horizon: 'instant'``; needs inventory on
both venues) or ``funding_carry`` (long the perp with the lowest funding, short the highest, if today's rates held for
``HOLD_DAYS``: ``horizon: '7d'``). ``kind`` keeps its values (``price`` | ``funding`` | ``basis``, docs/product/ui-spec.md);
``scenario_kind`` (``spot_gap`` | ``funding_carry`` | ``basis``) is the classification #234 added beside it. Every
scenario is ``mode: 'shadow'`` (nothing trades it) and carries its own ``cost_basis``: the fee and spread components,
per leg and in total, in bp, that come off its own ``gross_bps``, so ``net_bps`` = ``gross_bps`` −
``cost_basis.total_bps`` over that scenario's horizon. No ``basis`` candidate is built here today; one would carry
``horizon: null`` with ``horizon_reason`` (``SCENARIOS``), never a spot-gap or funding horizon. ``net_bps`` = ``gross_bps`` − ``fees_bps`` (four taker fills,
open and close on both legs, at each venue's fee schedule, stressed 2x as AGENTS.md asks) − ``spread_bps`` (half the
quoted spread on each of those four fills, so each leg's full spread). A leg whose fee schedule or spread is not known
here is left out. Venues tied at the lowest or highest value are all tried and the pair with the widest net wins;
ties never pair a venue with itself; with no two qualifying venues ``best`` is null and the row's
``best_why`` says why. ``tradeable`` means the net is positive on fresh quotes; no strategy trades these rows
(research only).
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
from pathlib import Path

from lab.marketdata import ROOT, iso, now_ms, parse_ms

DB = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'cross_history.sqlite'
REFERENCE = 'coinbase'
KEEP_DAYS = 8
HOLD_DAYS = 7          # the funding candidate's holding period
FEE_STRESS = 2.0       # AGENTS.md: costs are stressed by default
RANGES = {'1D': (86_400_000, 300_000), '7D': (7 * 86_400_000, 3_600_000)}  # span, bucket (ms)
EVENTS_MAX = 10
EVENT_MARK_AGE_H = 3   # a cross_venue forecast mark older than this is not a live question any more
BRACKETS_NOTE = ('not served yet: no perp-implied probability model is built (the crypto_fair scanner prices brackets '
                 'from spot and its own volatility, not from perps)')


# ------------------------------------------------------------------ fees (taker, bp) by venue and leg

def taker_bps(venue: str, kind: str) -> float | None:
    """The taker fee of one fill, in bp, from the venue adapters' schedules (as of their FEES_AS_OF) and the venue
    survey in docs/architecture/venues.md; None where no schedule is recorded (Coinbase and Kraken spot are tiered)."""
    from lab.venues import alpaca, ccxt_venue
    if venue in ('okx', 'bybit'):
        fees = ccxt_venue.EXCHANGES[venue]['fees'].get(kind)
        return fees[1] if fees else None
    if venue == 'binance':
        fees = ccxt_venue.EXCHANGES['binance' if kind == 'spot' else 'binanceusdm']['fees'].get(kind)
        return fees[1] if fees else None
    if venue == 'alpaca' and kind == 'spot':
        return alpaca.CRYPTO_FEES[1]
    return {('hyperliquid', 'perp'): 4.5, ('kraken', 'perp'): 5.0}.get((venue, kind))  # docs/architecture/venues.md survey


# ------------------------------------------------------------------ history (one point per coin per job run)

def _connect(db=None) -> sqlite3.Connection:
    path = Path(db or DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    con.execute('CREATE TABLE IF NOT EXISTS points(coin TEXT NOT NULL, t INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(coin, t))')
    return con


def point(snap: dict) -> dict:
    """The compact history point of one snapshot: reference mid, and per venue its fresh spot mid (``m``), perp mid
    (``p``) and funding (``f``, a fraction a year), all USD."""
    ref, q = None, {}
    for r in snap.get('rows') or []:
        if r.get('stale') or not r.get('mid_usd'):
            continue
        e = q.setdefault(r['venue'], {})
        if r['kind'] == 'spot':
            e['m'] = r['mid_usd']
            ref = r['mid_usd'] if r['venue'] == REFERENCE else ref
        else:
            e['p'] = r['mid_usd']
            if r.get('funding_apr') is not None:
                e['f'] = r['funding_apr']
    return {'ref': ref, 'q': q}


def record(snaps: dict, db=None, now: int | None = None) -> int:
    """Store one point per coin (at the snapshot's time) and drop points older than KEEP_DAYS."""
    now = now or now_ms()
    con = _connect(db)
    try:
        n = 0
        for coin, snap in (snaps or {}).items():
            t = parse_ms(snap.get('at')) or now
            con.execute('INSERT OR REPLACE INTO points VALUES(?,?,?)', (coin, t, json.dumps(point(snap), separators=(',', ':'))))
            n += 1
        con.execute('DELETE FROM points WHERE t < ?', (now - KEEP_DAYS * 86_400_000,))
        con.commit()
        return n
    finally:
        con.close()


def history(coin: str, since: int, db=None) -> list[tuple[int, dict]]:
    path = Path(db or DB)
    if not path.exists():
        return []
    con = _connect(path)
    try:
        return [(t, json.loads(d)) for t, d in con.execute('SELECT t, data FROM points WHERE coin=? AND t>=? ORDER BY t', (coin, since))]
    finally:
        con.close()


def _buckets(points: list[tuple[int, dict]], step: int) -> list[tuple[int, dict]]:
    """The last point of each ``step``-ms bucket."""
    out: dict[int, tuple[int, dict]] = {}
    for t, p in points:
        out[t // step] = (t, p)
    return [out[k] for k in sorted(out)]


def _dislocation(p: dict) -> float | None:
    mids = [e['m'] for e in p['q'].values() if e.get('m')]
    return round((max(mids) - min(mids)) / p['ref'] * 1e4, 2) if p.get('ref') and len(mids) > 1 else None


# ------------------------------------------------------------------ cross_venue rows

def _blocked(error: str | None) -> bool:
    return bool(error) and ('HTTP 451' in error or 'HTTP 403' in error)


def quotes(snap: dict) -> dict:
    """{venue: {mid, spread_bps, perp_mid, perp_spread_bps, funding_ann, next_funding_at, basis_bps, stale, error,
    blocked}} from one refreshed snapshot; stale legs give nulls."""
    out = {}
    for r in snap.get('rows') or []:
        q = out.setdefault(r['venue'], {'mid': None, 'spread_bps': None, 'perp_mid': None, 'perp_spread_bps': None, 'funding_ann': None,
                                        'next_funding_at': None, 'basis_bps': None, 'stale': True, 'error': None, 'blocked': False})
        fresh = not r.get('stale') and r.get('mid_usd') is not None
        if fresh and r['kind'] == 'spot':
            q.update(mid=r['mid_usd'], spread_bps=r.get('spread_bp'))
        elif fresh:
            q.update(perp_mid=r['mid_usd'], perp_spread_bps=r.get('spread_bp'), funding_ann=r.get('funding_apr'),
                     next_funding_at=r.get('next_funding'))
        q['stale'] = q['stale'] and not fresh
        if r.get('error'):
            q['error'] = q['error'] or r['error']
            q['blocked'] = q['blocked'] or _blocked(r['error'])
    ref = (out.get(REFERENCE) or {}).get('mid')
    for q in out.values():
        q['basis_bps'] = round((q['perp_mid'] / ref - 1) * 1e4, 2) if ref and q['perp_mid'] else None
    return out


COSTS = f'net of 4 taker fills (fees stressed {FEE_STRESS:g}x) and half the quoted spread on each of those fills'
NO_PAIR = 'no two distinct venues have fresh quotes with a known fee schedule'


# Each ``kind`` (unchanged values, docs/product/ui-spec.md) -> its ``scenario_kind`` (#234), the horizon its gross and net cover,
# and what the gross is. A spot gap is captured at once; funding accrues. A perp-vs-spot basis converges at no fixed
# time, so it has no horizon: null, with the reason, never one of the other two.
SCENARIOS = {'price': {'scenario_kind': 'spot_gap', 'horizon': 'instant',
                       'gross_basis': 'the spot mid gap between the two venues now'},
             'funding': {'scenario_kind': 'funding_carry', 'horizon': f'{HOLD_DAYS}d',
                         'gross_basis': f"the annual funding spread x {HOLD_DAYS}/365, if today's rates held {HOLD_DAYS} days"},
             'basis': {'scenario_kind': 'basis', 'horizon': None,
                       'horizon_reason': 'a perp-spot basis converges at no fixed time: no horizon is assumed',
                       'gross_basis': 'the perp-spot basis between the two venues now'}}


def _candidate(kind, long, short, gross, leg_kind, spreads):
    """``fees_bps``: four taker fills (open and close, both legs) at each venue's rate, stressed. ``spread_bps``: half the
    quoted spread on each of those four fills, i.e. each leg's full spread, unstressed. ``net_bps`` = gross − both.
    ``cost_basis`` holds those components per leg (``fees``/``spread``: {long, short}) and their ``total_bps``, all over
    the scenario's own ``horizon``; ``mode`` is always ``shadow``: no strategy trades these rows."""
    fee = {'long': FEE_STRESS * 2 * taker_bps(long, leg_kind), 'short': FEE_STRESS * 2 * taker_bps(short, leg_kind)}
    half = {'long': spreads[long] / 2, 'short': spreads[short] / 2}
    fees = fee['long'] + fee['short']
    spread = 2 * (half['long'] + half['short'])
    net = gross - fees - spread
    cost = {'fees_bps': round(fees, 2), 'spread_bps': round(spread, 2), 'total_bps': round(fees + spread, 2),
            'fees': {k: round(v, 2) for k, v in fee.items()}, 'spread': {k: round(2 * v, 2) for k, v in half.items()},
            'fills': 4, 'fee_stress': FEE_STRESS, 'instrument': leg_kind}
    return {'kind': kind, 'long': long, 'short': short, 'gross_bps': round(gross, 2), 'fees_bps': round(fees, 2),
            'spread_bps': round(spread, 2), 'net_bps': round(net, 2), 'tradeable': net > 0,
            **SCENARIOS[kind], 'cost_basis': cost, 'mode': 'shadow'}


def _ends(values: dict) -> list[tuple[str, str]]:
    """Every (lowest, highest) pair of two different venues: when several venues tie at the lowest or the highest value
    (funding often sits at the same 0.01%/8h floor), each tied venue is a candidate, so ``best_why`` can take the pair
    with the widest net (lower fees, tighter spreads) rather than whichever came first. Never a venue against itself."""
    order = sorted(values, key=values.get)
    tie = lambda a, b: math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    lows = [v for v in order if tie(values[v], values[order[0]])]
    highs = [v for v in order if tie(values[v], values[order[-1]])]
    return [(lo, hi) for lo in lows for hi in highs if lo != hi]


def best_why(qs: dict) -> tuple[dict | None, str | None]:
    """(the widest net candidate on fresh quotes, None), or (None, why) when no two distinct venues qualify."""
    cands, why = scenarios_why(qs)
    return (max(cands, key=lambda c: c['net_bps']), None) if cands else (None, why)


def scenarios_why(qs: dict) -> tuple[list[dict], str | None]:
    """([the price (spot-gap) candidate, the funding (funding-carry) candidate], None), each present when two distinct venues qualify for
    it, or ([], why) when neither does. A leg qualifies with a fresh mid (spot gap) or funding rate (funding carry), its
    quoted spread and a recorded fee schedule. Venues tied at an end are all tried (``_ends``); per kind the pair with
    the highest ``net_bps`` is kept."""
    cands = []
    spot = {v: q['mid'] for v, q in qs.items() if q['mid'] and q.get('spread_bps') is not None and taker_bps(v, 'spot') is not None}
    if len(spot) > 1:
        c = max((_candidate('price', lo, hi, (spot[hi] / spot[lo] - 1) * 1e4, 'spot', {v: qs[v]['spread_bps'] for v in (lo, hi)})
                 for lo, hi in _ends(spot)), key=lambda c: c['net_bps'])
        lo, hi = c['long'], c['short']
        c['why'] = (f'{lo} spot {c["gross_bps"]:.1f} bp below {hi}; needs inventory on both venues; {COSTS}' if c['tradeable']
                    else 'fees and spreads exceed the spot price gap')
        cands.append(c)
    fund = {v: q['funding_ann'] for v, q in qs.items()
            if q['funding_ann'] is not None and q.get('perp_spread_bps') is not None and taker_bps(v, 'perp') is not None}
    if len(fund) > 1:
        c = max((_candidate('funding', lo, hi, (fund[hi] - fund[lo]) * HOLD_DAYS / 365 * 1e4, 'perp', {v: qs[v]['perp_spread_bps'] for v in (lo, hi)})
                 for lo, hi in _ends(fund)), key=lambda c: c['net_bps'])
        lo, hi = c['long'], c['short']
        c['why'] = (f'short {hi} ({fund[hi]:.1%}/yr), long {lo} ({fund[lo]:.1%}/yr) if these rates held {HOLD_DAYS} days; {COSTS}'
                    if c['tradeable'] else f'fees and spreads exceed {HOLD_DAYS} days of the funding spread')
        cands.append(c)
    return (cands, None) if cands else ([], NO_PAIR)


def best(qs: dict) -> dict | None:
    """The widest net candidate (see ``best_why``), or None."""
    return best_why(qs)[0]


def row(coin: str, snap: dict, hist: list[tuple[int, dict]], now: int) -> dict:
    qs = quotes(snap)
    cands, why = scenarios_why(qs)
    top = max(cands, key=lambda c: c['net_bps']) if cands else None
    ref = (qs.get(REFERENCE) or {}).get('mid')
    mids = [q['mid'] for q in qs.values() if q['mid']]
    then = [p['ref'] for t, p in hist if p.get('ref') and abs(t - (now - 86_400_000)) <= 1_800_000]
    spark = [[iso(t), d] for t, p in _buckets([(t, p) for t, p in hist if t >= now - 86_400_000], 3_600_000)
             if (d := _dislocation(p)) is not None]
    return {'symbol': coin, 'ref_mid': ref, 'change_24h': round(ref / then[-1] - 1, 5) if ref and then else None, 'quotes': qs,
            'dislocation_bps': round((max(mids) - min(mids)) / ref * 1e4, 2) if ref and len(mids) > 1 else None,
            'best': top, 'best_why': why, 'scenarios': cands, 'spark': spark}


def cross_venue(snaps: dict | None, db=None, now: int | None = None, scanners_db=None) -> dict:
    """The v2 fields of ``cross_venue`` (merged by the service next to the v1 ``coins`` block)."""
    from lab.marketdata import cross
    now = now or now_ms()
    rows, venues = [], [REFERENCE]
    for coin, snap in (snaps or {}).items():
        s = cross.refresh(snap, now)
        rows.append(row(coin, s, history(coin, now - 86_400_000 - 1_800_000, db), now))
        venues += [r['venue'] for r in s.get('rows') or [] if r['venue'] not in venues]
    try:
        evs = events(scanners_db, now)
    except Exception as e:  # the scanners database is optional here: the crypto board still serves
        evs, err = [], f'{type(e).__name__}: {e}'[:120]
    else:
        err = None
    return {'reference': REFERENCE, 'venues': venues, 'rows': rows, 'events': evs, **({'events_error': err} if err else {})}


# ------------------------------------------------------------------ /api/markets/cross detail

def detail(coin: str, rng: str, db=None, now: int | None = None) -> dict:
    """``{range, since, series: {ref, dev_bps: {venue: [[t, bps]]}, funding_ann: {venue: [[t, x]]}}, brackets}`` of one
    coin over ``rng`` (1D: 5-minute points; 7D: hourly). ``dev_bps`` is each venue's spot mid against the reference."""
    span, step = RANGES[rng]
    now = now or now_ms()
    pts = _buckets(history(coin, now - span, db), step)
    ref, dev, fund = [], {}, {}
    for t, p in pts:
        at = iso(t)
        if p.get('ref'):
            ref.append([at, p['ref']])
        for v, e in p['q'].items():
            if e.get('m') and p.get('ref') and v != REFERENCE:
                dev.setdefault(v, []).append([at, round((e['m'] / p['ref'] - 1) * 1e4, 2)])
            if e.get('f') is not None:
                fund.setdefault(v, []).append([at, e['f']])
    return {'range': rng, 'since': iso(pts[0][0]) if pts else None, 'series': {'ref': ref, 'dev_bps': dev, 'funding_ann': fund},
            'brackets': None, 'brackets_note': BRACKETS_NOTE}


# ------------------------------------------------------------------ events: Kalshi against Polymarket and sportsbooks

def _event(question, alpha, ticker, mid, spread, poly, book, at) -> dict | None:
    from lab.predmarkets.kalshi_account import fee
    ext = [x for x in (poly, book) if x is not None]
    if not ext or mid is None or spread is None or not 0 < mid < 1:
        return None
    gap = sum(ext) / len(ext) - mid
    entry = min(0.99, mid + spread / 2) if gap > 0 else min(0.99, 1 - mid + spread / 2)  # the side we would buy, at its ask
    fee_c = round(fee(entry) * 100, 2)
    net = round(abs(gap) * 100 - fee_c - spread * 50, 2)
    return {'question': question, 'alpha': alpha, 'kalshi': {'ticker': ticker, 'mid': round(mid, 4), 'spread': round(spread, 4)},
            'polymarket': {'mid': round(poly, 4)} if poly is not None else None,
            'sportsbook': {'mid': round(book, 4)} if book is not None else None,
            'gap_c': round(gap * 100, 2), 'fee_c': fee_c, 'net_c': net, 'tradeable': net > 0, 'at': at}


def events(scanners_db=None, now: int | None = None) -> list[dict]:
    """Matched questions, widest net first: the ``cross_venue`` scanner's latest marks (Kalshi against the Polymarket
    price of the same question, within EVENT_MARK_AGE_H) and the ``event_consensus`` scanner's signals of the last day
    (Kalshi against Polymarket and de-vigged sportsbooks, at signal time). ``net_c`` = |gap| − the taker fee of one
    contract at the ask − half the spread, in cents; the scanners' own entry rule adds a further edge threshold."""
    from lab.scanners import engine as scanners
    now = now or now_ms()
    path = Path(scanners_db or scanners.DB)
    if not path.exists():
        return []
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    out = []
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        names = ({r['ticker']: r['name'] for r in con.execute('SELECT ticker, name FROM market_names')} if 'market_names' in tables else {})
        if 'forecast_marks' in tables:
            questions = {f.get('id'): f.get('question') for f in scanners.load_forecasts()}
            since = iso(now - EVENT_MARK_AGE_H * 3_600_000)
            for r in con.execute('SELECT m.* FROM forecast_marks m JOIN (SELECT market, MAX(at) at FROM forecast_marks '
                                 'WHERE ext_p IS NOT NULL AND at >= ? GROUP BY market) l ON m.market = l.market AND m.at = l.at',
                                 (since[:19],)):
                bid, ask = r['bid'] or 0, r['ask'] or 0
                if 0 < bid < ask < 1:
                    e = _event(questions.get(r['forecast_id']) or names.get(r['market']) or r['market'], 'cross_venue', r['market'],
                               (bid + ask) / 2, ask - bid, r['ext_p'], None, r['at'])
                    if e:
                        out.append(e)
        if 'signals' in tables:
            since = iso(now - 86_400_000)
            for r in con.execute("SELECT * FROM signals WHERE scanner='event_consensus' AND resolved_at IS NULL AND created_at >= ? "
                                 'ORDER BY created_at DESC LIMIT 50', (since[:19],)):
                meta = json.loads(r['meta'] or '{}')
                src = meta.get('sources') or {}
                if not src or r['market_p'] is None or r['model_p'] is None:
                    continue
                fair0 = sum(src.values()) / len(src)
                flip = abs(r['model_p'] - fair0) > 1e-9  # the Kalshi market is the other side of the matched game
                side = lambda x: None if x is None else (1 - x if flip else x)
                mid = r['market_p']
                spread = 2 * (r['price'] - mid) if r['side'] == 'yes' else 2 * (r['price'] - (1 - mid))
                e = _event(names.get(r['market']) or r['market'], 'event_consensus', r['market'], mid, max(spread, 0.0),
                           side(src.get('polymarket')), side(src.get('sportsbooks')), r['created_at'])
                if e:
                    out.append(e)
    finally:
        con.close()
    out.sort(key=lambda e: e['net_c'], reverse=True)
    return out[:EVENTS_MAX]

