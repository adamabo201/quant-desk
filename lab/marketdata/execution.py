"""Execution payloads of the v2 trader room (docs/product/ui-spec.md, "v2: trader room" -> "New payload fields").

    fill_fields(rows)        fill rows (ledger or perps) + alpha, mainnet_mid, mainnet_venue, mid_at, slip_bps / slip_c,
                             fee_model, latency_ms, mid_age_s, mid_stale from the fill record (lab.marketdata.fills)
    perps_fill_rows(n)       the demo perps fills (lab.trading.perps logs) in the ledger's row shape
    venues(status)           ``venues[]`` of /api/desk: per execution venue its role, keys, orders, fill quality against the
                             mainnet mid and its production readiness (stage and five checks)
    metrics(fills)           slippage percentiles, latency breakdown and price improvement analytics

Slippage is signed so that positive is worse for us; Kalshi's is in cents per contract, the others' in basis points.
A fill whose mid sat further from it than ``fills.MID_MAX_AGE_S`` is stale: it is served with a null mainnet mid and
slippage, its ``mid_age_s`` and the reason in ``mid_error``, and left out of ``quality`` (counted in ``stale_mid``).
A value this module cannot know is null, never a guess. Read-only: nothing here places, cancels or signs anything, and
the readiness ``stage`` is never ``live`` (going live is the user's decision, AGENTS.md).
"""
from __future__ import annotations

import math
import os
import sqlite3
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.marketdata import fills as fq

# (id, name, instruments we execute there). Kalshi's demo perps are retired (flattened only), so Kalshi is events.
EXECUTE = (('alpaca', 'Alpaca', ['us_equity', 'crypto']), ('kalshi', 'Kalshi', ['event']), ('okx', 'OKX', ['perp']),
           ('bybit', 'Bybit', ['perp']), ('binance', 'Binance', ['spot']))
# ``venues[].role``: 'execute', or 'reference' for a venue with no order path (``lab.desk.book.REFERENCE_ONLY``: the Binance
# spot testnet, docs/architecture/venues.md; critique round 2, R2-BB-15). It keeps its row: keys, account read, fill record and
# readiness are still facts about it. ``alphas[]`` builds its own venue roles (lab/desk/alphas.py) and does not read this.
CENTS = frozenset({'kalshi'})   # slippage in cents per contract (Kalshi prices are dollars per contract)
QUALITY_N = 200                 # latest recorded fills behind venues[].quality
ROLL = 10                       # fills in each point of quality.series (rolling median)
FILL_FIELDS = ('alpha', 'mainnet_mid', 'mainnet_venue', 'mid_at', 'slip_bps', 'slip_c', 'fee_model', 'latency_ms', 'mid_age_s',
               'mid_stale', 'alpha_basis')
MEASURED = ('quote', 'bar_1m', 'given')  # mid sources that are a mainnet mid in the fill's own units
PERPS_TAG = 'perps'             # the demo perps account's fills (the ledger tags Alpaca's strategy/probe/other)
STAGES = ('data', 'demo', 'measured', 'ready', 'live')


def measurement_basis(venue: str) -> dict | None:
    """What ``metrics`` venue figures measure where it is not a market order's (#2981): a Kalshi entry is a limit order
    that rests at its +EV limit (``kalshi_trader.REST_MINUTES``, ``FAST_REST_MINUTES`` on fast crypto markets) and is
    then cancelled, so its order-to-fill latency is mostly that resting window, not a delay before the order is sent."""
    if venue != 'kalshi':
        return None
    from lab.predmarkets import kalshi_trader as kt
    return {'latency': f'order sent to fill: entries are limit orders resting up to {kt.REST_MINUTES} min '
                       f'({kt.FAST_REST_MINUTES} min on fast crypto markets) at the +EV limit, so this is mostly the '
                       'resting window, not a delay before the order',
            'slippage': 'fill price against the Kalshi mainnet mid at the fill, in bp of the contract price (1c on a '
                        '30c contract is 333 bp)',
            'scorecards': 'the scanner scorecards price a signal at its decision price, never at the demo fill'}
PROD_KEYS = ("the user's decision, per venue (AGENTS.md); production-money keys are never handled or stored here, "
             'and no code sets the stage to live')


# ------------------------------------------------------------------ fill rows

def _existing(db=None) -> sqlite3.Connection | None:
    """The fill record, or None when it does not exist yet (a read never creates it)."""
    path = Path(db or fq.DB)
    return fq.connect(path) if path.exists() else None


def fill_view(rec: dict | None, venue: str | None) -> dict:
    """The v2 fill fields of one recorded fill (all null when it was not recorded). ``alpha_basis``: why an Alpaca
    stop's ``alpha`` is what it is (``lab.accounting.ledger.stop_alpha``, kept by ``lab.accounting.ledger.relabel_stops``), null for any other
    fill. ``mid_at`` is when the mid was
    taken (``fills.mid_stamp``: a Kalshi quote's read time), ``mid_age_s`` its distance from the fill in seconds (null
    for a mid with no age: given, unavailable, other units) and ``mid_stale`` whether that exceeds the source's cap.
    A stale mid is treated like a mid in other units: ``mainnet_mid``, ``slip_bps`` and ``slip_c`` are null (it is not
    the mainnet mid at the fill) and ``mid_error`` says why, while ``mid_at`` and ``mid_age_s`` stay served."""
    if not rec:
        return {**dict.fromkeys(FILL_FIELDS), 'mid_source': None}
    stale = fq.mid_stale(rec)
    measured = rec.get('slippage') is not None and not stale
    cents = venue in CENTS
    age = fq.mid_age_s(rec)
    age = round(age, 1) if age is not None else None
    error = rec.get('error') or (f'mainnet mid {age:g} s from the fill, over its {fq.max_mid_age_s(rec):g} s cap: '
                                 'no slippage against a stale mid' if stale else None)
    return {'alpha': rec.get('alpha'), 'alpha_basis': rec.get('alpha_basis'),
            'mainnet_mid': rec.get('mid') if rec.get('mid_source') in MEASURED and not stale else None,
            'mainnet_venue': rec.get('ref_venue'), 'mid_at': fq.mid_stamp(rec),
            'slip_bps': round(rec['slippage_bp'], 2) if measured and not cents else None,
            'slip_c': round(rec['slippage'] * 100, 2) if measured and cents else None,
            'fee_model': rec.get('fee_model'), 'latency_ms': rec.get('latency_ms'), 'mid_source': rec.get('mid_source'),
            'mid_age_s': age, 'mid_stale': stale, **({'mid_error': error} if error else {})}


def _record_id(row: dict) -> str:
    """The id the fill record keys a fill by: the broker's own. A ledger row of a non-legacy account (Bybit demo) carries
    ``<account>/<id>`` (``lab.accounting.ledger._scoped``), while ``lab.accounting.ledger.observe`` records the raw id."""
    fid, account = str(row.get('id')), row.get('account')
    return fid[len(account) + 1:] if account and fid.startswith(account + '/') else fid


def fill_fields(rows, db=None) -> list[dict]:
    """Copies of fill rows (``venue`` and ``id``: the ledger's and ``perps_fill_rows``' shape) with the v2 fields."""
    rows = [dict(r) for r in rows or [] if isinstance(r, dict)]
    wanted: dict[str, set] = {}
    for r in rows:
        if r.get('venue') and r.get('id') is not None:
            wanted.setdefault(r['venue'], set()).add(_record_id(r))
    recs: dict = {}
    try:
        con = _existing(db) if wanted else None
    except (sqlite3.Error, OSError):
        con = None
    if con is not None:
        try:
            for venue, ids in wanted.items():
                ids = sorted(ids)
                for i in range(0, len(ids), 500):
                    chunk = ids[i:i + 500]
                    q = f'SELECT * FROM fills WHERE venue=? AND fill_id IN ({",".join("?" * len(chunk))})'
                    recs.update(((venue, r['fill_id']), dict(r)) for r in con.execute(q, (venue, *chunk)))
        except sqlite3.Error:
            pass
        finally:
            con.close()
    for r in rows:
        own = r.get('alpha')  # a row that knows its alpha (the perps fill log) keeps it when the record has none
        r.update(fill_view(recs.get((r.get('venue'), _record_id(r))), r.get('venue')))
        if r.get('alpha') is None and own:
            r['alpha'] = own
    return rows


def perps_fill_rows(limit: int = 50) -> list[dict]:
    """The demo perps fills (``lab.trading.perps`` fill logs, every perps venue), newest first, in the ledger's row shape. They
    are not in the ledger (its P&L is Alpaca and Kalshi); ``qty`` is in coins when the contract size is known. ``tag``
    is the account (``PERPS_TAG``, next to ``venue``: okx/bybit), never the Alpaca ledger's ``strategy``; ``owners``: the
    ``alphas[]`` ids the order served (``lab.trading.perps.order_owners``; null for fills logged before owners were recorded);
    ``alpha``: the fill log's own single owner, kept by ``fill_fields`` when the mainnet fill record has none."""
    from lab.trading import perps
    out = []
    for vid in perps.VENUES:
        for r in perps._read(perps.fills_log(vid), last=max(limit, 1)):
            if not r.get('fill_id'):
                continue
            coins = r.get('coins')
            out.append({'id': r['fill_id'], 'venue': vid, 'env': perps.ENV, 'symbol': r.get('ticker') or r.get('symbol'),
                        'side': r.get('side'), 'qty': coins if coins else r.get('contracts'), 'unit': 'coins' if coins else 'contracts',
                        'price': r.get('price'), 'fee': r.get('fee'), 'at': r.get('ts') or r.get('at'), 'order_id': r.get('order_id'),
                        'tag': PERPS_TAG, 'label': r.get('label'), 'alpha': r.get('alpha'), 'owners': r.get('owners')})
    out.sort(key=lambda r: str(r.get('at') or ''), reverse=True)
    return out[:limit]


def perps_orders_24h(vid: str, now: datetime | None = None) -> int:
    """Orders the perps job sent to ``vid`` in the last 24 hours (its quote log is written just before each send)."""
    from lab.trading import perps
    since = (now or datetime.now(timezone.utc)) - timedelta(days=1)
    n = 0
    for r in perps._read(perps.orders_log(vid), last=2000):
        try:
            t = datetime.fromisoformat(str(r.get('at')).replace('Z', '+00:00'))
        except ValueError:
            continue
        n += (t.tzinfo is not None and t > since)
    return n


# ------------------------------------------------------------------ fill quality and readiness

def _pct(xs: list[float], q: float) -> float | None:
    return xs[max(0, math.ceil(q * len(xs)) - 1)] if xs else None


def _r(x, n=2):
    return round(x, n) if isinstance(x, (int, float)) else None


def _percentile(xs: list[float], q: float) -> float | None:
    """Linearly interpolated percentile for sorted list xs with q in [0, 1]."""
    if not xs:
        return None
    if len(xs) == 1:
        return _r(xs[0])
    k = (len(xs) - 1) * q
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return _r(xs[int(k)])
    val = xs[int(f)] * (c - k) + xs[int(c)] * (k - f)
    return _r(val)


def slippage_distribution(slips: list[float]) -> dict[str, float | None]:
    """Percentiles p10, p25, p50, p75, p90, p99, min, max for slippage in basis points."""
    if not slips:
        return {'p10': None, 'p25': None, 'p50': None, 'p75': None, 'p90': None, 'p99': None, 'min': None, 'max': None}
    xs = sorted(slips)
    return {
        'p10': _percentile(xs, 0.10),
        'p25': _percentile(xs, 0.25),
        'p50': _r(statistics.median(xs)),
        'p75': _percentile(xs, 0.75),
        'p90': _percentile(xs, 0.90),
        'p99': _percentile(xs, 0.99),
        'min': _r(xs[0]),
        'max': _r(xs[-1]),
    }


def latency_distribution(lats: list[float]) -> dict[str, float | None]:
    """Percentiles p50, p90, p99, max for latency in milliseconds."""
    if not lats:
        return {'p50': None, 'p90': None, 'p99': None, 'max': None}
    xs = sorted(lats)
    return {
        'p50': _r(statistics.median(xs)),
        'p90': _percentile(xs, 0.90),
        'p99': _percentile(xs, 0.99),
        'max': _r(xs[-1]),
    }


def _extract_slip(r: dict) -> float | None:
    stale = r.get('mid_stale')
    if stale is None and ('mid_ts' in r or 'mid_source' in r):
        stale = fq.mid_stale(r)
    if stale:
        return None
    val = r.get('slippage_bp')
    if val is None:
        val = r.get('slip_bps')
    if val is None and r.get('venue') not in CENTS and r.get('slippage') is not None and r.get('mid'):
        val = (r['slippage'] / r['mid']) * 1e4
    return float(val) if val is not None and isinstance(val, (int, float)) else None


def _extract_lat(r: dict) -> float | None:
    val = r.get('latency_ms')
    return float(val) if val is not None and isinstance(val, (int, float)) and val >= 0 else None


def metrics(fills: list[dict] | None = None, db=None, venue: str | None = None, alpha: str | None = None, limit: int = 500) -> dict:
    """Execution quality analytics across recorded fills:
    - slippage_bp percentiles: p10, p25, p50, p75, p90, p99, min, max
    - latency_ms percentiles: p50, p90, p99, max
    - price_improvement: {count, volume_pct, avg_improvement_bp}
    - breakdown by venue: {venue: {count, slippage_p50, latency_p50}}, plus ``basis`` where a figure measures
      something other than a market order's (``measurement_basis``: Kalshi's resting limit orders)
    - the window: ``count`` fills (at most ``limit``, newest first), ``since`` the oldest one's ``ts``, ``measured`` those
      with a slippage; every figure here is over that window, which the page names (docs/wiki/Glossary.md "Window label")
    Maintains backwards compatibility with callers expecting a 'slippage' or 'latency' dict."""
    if fills is None:
        try:
            con = _existing(db)
            if con is not None:
                try:
                    clauses = []
                    params = []
                    if venue:
                        clauses.append('venue=?')
                        params.append(venue)
                    if alpha:
                        clauses.append('alpha=?')
                        params.append(alpha)
                    where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
                    q = f'SELECT * FROM fills{where} ORDER BY ts DESC, id DESC LIMIT ?'
                    params.append(limit)
                    fills = [dict(row) for row in con.execute(q, params)]
                except sqlite3.Error:
                    fills = []
                finally:
                    con.close()
            else:
                fills = []
        except Exception:
            fills = []
    else:
        fills = [dict(r) for r in fills if isinstance(r, dict)]
        if venue:
            fills = [r for r in fills if r.get('venue') == venue]
        if alpha:
            fills = [r for r in fills if r.get('alpha') == alpha]
        if limit and len(fills) > limit:
            fills = fills[:limit]

    measured = []
    lats = []
    for r in fills:
        s = _extract_slip(r)
        if s is not None:
            r_copy = dict(r)
            r_copy['_slip'] = s
            measured.append(r_copy)
        lat = _extract_lat(r)
        if lat is not None:
            r_lat = dict(r)
            r_lat['_lat'] = lat
            lats.append(r_lat)

    slip_dist = slippage_distribution([r['_slip'] for r in measured])
    lat_dist = latency_distribution([r['_lat'] for r in lats])

    improved = [r for r in measured if r['_slip'] < 0]
    imp_count = len(improved)
    tot_vol = sum(float(r.get('qty') or 0.0) for r in measured)
    imp_vol = sum(float(r.get('qty') or 0.0) for r in improved)
    if tot_vol > 0:
        vol_pct = _r(imp_vol / tot_vol * 100.0)
    else:
        vol_pct = _r(imp_count / len(measured) * 100.0) if measured else 0.0
    avg_imp = _r(statistics.mean(-r['_slip'] for r in improved)) if improved else None
    price_improvement = {
        'count': imp_count,
        'volume_pct': vol_pct,
        'avg_improvement_bp': avg_imp,
    }

    venues_out = {}
    venues_seen = sorted(set(r.get('venue') for r in fills if r.get('venue')))
    for v in venues_seen:
        v_fills = [r for r in fills if r.get('venue') == v]
        v_measured = [r['_slip'] for r in measured if r.get('venue') == v]
        v_lats = [r['_lat'] for r in lats if r.get('venue') == v]
        venues_out[v] = {
            'count': len(v_fills),
            'slippage_p50': _r(statistics.median(v_measured)) if v_measured else None,
            'latency_p50': _r(statistics.median(v_lats)) if v_lats else None,
        }
        basis = measurement_basis(v)
        if basis:
            venues_out[v]['basis'] = basis

    return {
        'status': 'ok',
        'as_of': fq.iso(fq.now_ms()),
        'count': len(fills),
        'limit': limit,
        'since': min((str(r['ts']) for r in fills if r.get('ts')), default=None),
        'measured': len(measured),
        'slippage_bp': slip_dist,
        'slippage': slip_dist,
        'latency_ms': lat_dist,
        'latency': lat_dist,
        'price_improvement': price_improvement,
        'venues': venues_out,
    }


def _fee_bps(rows: list[dict], key: str) -> float | None:
    """Sum of ``key`` (USD) over the notional of the fills that have it, in bp; null when no fill has it."""
    have = [r for r in rows if r.get(key) is not None and (r.get('price') or 0) * (r.get('qty') or 0) > 0]
    notional = sum(r['price'] * r['qty'] for r in have)
    return _r(sum(r[key] for r in have) / notional * 1e4) if have else None


def quality(venue: str, rows: list[dict]) -> dict:
    """``venues[].quality`` from recorded fills: slippage against the mainnet mid (positive = worse for us; bp, or
    cents for Kalshi), the fee model against the reported fees (bp of notional) and a rolling median series. A fill
    measured against a stale mid (``fills.mid_stale``) is left out of ``n``, the median, p90 and series, and counted
    in ``stale_mid``."""
    unit = 'c' if venue in CENTS else 'bps'
    rows = sorted(rows, key=lambda r: (str(r.get('ts')), r.get('id') or 0))
    slipped = [r for r in rows if r.get('slippage') is not None]
    measured = [(r['ts'], r['slippage'] * 100 if unit == 'c' else r['slippage_bp']) for r in slipped if not fq.mid_stale(r)]
    xs = sorted(v for _, v in measured)
    series = [[t, _r(statistics.median(v for _, v in measured[max(0, i - ROLL + 1):i + 1]))] for i, (t, _) in enumerate(measured)]
    # #861: what each fill's fee rests on: the venue's reported fee, else the model's (a nonzero estimate), else neither
    basis = {'reported': sum(r.get('fee') is not None for r in rows),
             'estimated': sum(r.get('fee') is None and bool(r.get('fee_model')) for r in rows)}
    basis['omitted'] = len(rows) - basis['reported'] - basis['estimated']
    return {'n': len(measured), 'fills': len(rows), 'stale_mid': len(slipped) - len(measured), 'unit': unit,
            f'median_slip_{unit}': _r(statistics.median(xs)) if xs else None, f'p90_slip_{unit}': _r(_pct(xs, 0.9)),
            'fee_model_bps': _fee_bps(rows, 'fee_model'), 'fee_actual_bps': _fee_bps(rows, 'fee'), 'fee_basis': basis,
            'since': rows[0]['ts'] if rows else None, 'series': series}


def stage_of(ready: bool, record_met: bool, sending: bool) -> str:
    """``ready`` exactly when ``fills.readiness()`` says ready (every check but the user's prod_keys); ``measured`` once
    the fill record is met; ``demo`` while the venue executes on its demo/paper account; else ``data`` (mainnet data
    only). Never ``live``."""
    if ready:
        return 'ready'
    if record_met:
        return 'measured'
    return 'demo' if sending else 'data'


def readiness(venue: str, rep: dict, sending: bool) -> dict:
    """The v2 readiness of one venue from ``fills.readiness``: its seven checks grouped into the four of
    ``fills.V2_CHECKS`` plus prod_keys, and the stage. A group passes when all its checks pass, so every v2 check but
    prod_keys passes exactly when ``rep['ready']`` is true (one definition of ready)."""
    c = {x['name']: x for x in rep['checks']}
    n = (rep.get('gap') or {}).get('measured')
    checks = []
    for gid, names in fq.V2_CHECKS.items():
        parts = [c[name] for name in names]
        failing = [f"{x['name']}: {x['detail']}" for x in parts if not x['ok']]
        check = {'id': gid, 'ok': all(x['ok'] for x in parts),
                 'detail': '; '.join(failing) if failing else '; '.join(x['detail'] for x in parts)}
        if gid in ('data_parity', 'fill_record'):
            check.update(n=n, need=fq.READY_FILLS)
        checks.append(check)
    checks.append({'id': 'prod_keys', 'ok': False, 'detail': PROD_KEYS})
    return {'stage': stage_of(bool(rep['ready']), c['fill_record']['ok'], sending), 'checks': checks,
            'fees': {'ok': c['fees_known']['ok'], 'detail': c['fees_known']['detail']},
            'demo_keys': {'ok': c['demo_keys']['ok'], 'detail': c['demo_keys']['detail']}}


def _switch_on(venue: str) -> bool:
    ks = fq.KILL_SWITCH.get(venue)
    return bool(ks and ks[2](os.environ.get(ks[0])))


def venues(status: dict | None = None, db=None, today: date | None = None) -> list[dict]:
    """``venues[]`` of /api/desk, one per execution venue. ``status`` = {venue: {connected, at, orders_24h}} is what the
    service's jobs know (account reads, orders sent); what nobody read is null. A venue with no order path has 0 orders
    and ``role: 'reference'`` (``lab.desk.book.REFERENCE_ONLY``); every other venue's role is ``'execute'``."""
    from lab.desk.book import REFERENCE_ONLY
    from lab.venues import CREDENTIALS, missing_credentials
    status = status or {}
    out = []
    try:
        con = _existing(db)
    except (sqlite3.Error, OSError):
        con = None
    try:
        for vid, name, instruments in EXECUTE:
            st = status.get(vid) or {}
            rows, total = [], 0
            if con is not None:
                try:
                    rows = fq.recent(vid, QUALITY_N, con=con)
                    total = con.execute('SELECT COUNT(*) FROM fills WHERE venue=?', (vid,)).fetchone()[0]
                except sqlite3.Error:
                    rows, total = [], 0
            orders = st.get('orders_24h')
            if orders is None and vid in ('okx', 'bybit'):
                orders = perps_orders_24h(vid)
            elif orders is None and vid not in fq.KILL_SWITCH:
                orders = 0  # no order path to this venue
            keys = bool(CREDENTIALS[vid][1]) and not missing_credentials(vid)
            sending = keys and (_switch_on(vid) or total > 0 or bool(orders))
            try:
                ready = readiness(vid, fq.readiness(vid, db=db, today=today), sending)
            except Exception as e:
                ready = {'stage': None, 'checks': [], 'error': f'{type(e).__name__}: {e}'[:160]}
            out.append({'id': vid, 'name': name, 'env': CREDENTIALS[vid][0],
                        'role': 'reference' if vid in REFERENCE_ONLY else 'execute', 'keys': keys,
                        'connected': st.get('connected'), 'at': st.get('at'), 'instruments': instruments, 'orders_24h': orders,
                        'fills_n': total, 'quality': quality(vid, rows), 'readiness': ready})
    finally:
        if con is not None:
            con.close()
    return out

