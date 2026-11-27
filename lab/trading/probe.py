"""Execution-quality probes: tiny paper round trips that check our cost math.

Each probe records the quote at decision time, the fills, the latency and the
fees the broker actually reports, then compares them with the cost model the
backtests use. Results append to ``<LAB_LIVE_DIR>/probes.jsonl``.

Caveat: Alpaca *paper* fills are simulated against the quote, so slippage seen
here measures the simulator, not real market impact. Fee accounting and our
P&L arithmetic are what these probes genuinely verify.

    python -m lab.trading.probe crypto [--notional 100]
    python -m lab.trading.probe equity [--symbol SPY]      # market hours only
    python -m lab.trading.probe kalshi                     # demo account, 1 contract
    python -m lab.trading.probe bybit [--notional 100]     # Bybit demo spot, BTC/USDT (ADR 0010)

The ``bybit_spot`` probe (``venue_round_trip``) is the same round trip on the demo spot venue ADR 0010 moves the
crypto sleeves to, through ``lab.venues`` (idempotent ``place``, the venue's own fill and fee records), recorded in the
same shape as the Alpaca crypto probe so the two venues' measured costs sit side by side (ADR 0010's expected outcome,
#321). It is not on the strategy account, so the restore fence does not apply to it. It runs only while the venue's spot
kill switch is on (``BYBIT_SPOT_TRADE=1``); off, ``run_due`` records ``skipped_trade_switch_off`` once that day and the
manual CLI refuses the same way.

Verified 2026-09-25: Alpaca crypto fees are 25 bp per side, taken in kind (fewer
coins received on a buy, lower USD proceeds on a sell) and never reported as
CFEE/FEE activities. Kalshi fees match ``lab.predmarkets.kalshi_account.fee`` to the $0.0001.

While the post-restore entry fence stands (``lab.trading.live.restore_fence``, #373) the
Alpaca probes open nothing: ``round_trip`` returns ``skipped_restore_fence``
before any broker call, and ``run_due`` records it for the day. A probe that
bought before the fence appeared still sells what it bought. The Kalshi demo
probe is not on the strategy account and is not fenced.
"""
from __future__ import annotations

import argparse
import json
import logging
import time
import urllib.parse
from datetime import datetime, timezone
from functools import partial

import os
from zoneinfo import ZoneInfo

from lab.core.clock import now_iso
from lab.trading import safety
from lab.trading.live import DATA_API, STATE_DIR, Alpaca, restore_fence

_now = partial(now_iso, 'auto')  # ISO with microseconds, as before #2186
log = logging.getLogger(__name__)
NY = ZoneInfo('America/New_York')
# kind -> New York time of day; equity avoids the trader's open/close windows.
SCHEDULE = {'crypto': (8, 0), 'bybit_spot': (8, 15), 'kalshi': (9, 0), 'equity': (11, 30)}

MODEL_BPS = {'crypto': 30.0, 'bybit_spot': 30.0, 'equity': 3.0}  # per side, as used by the experiments
# Demo spot round trips through ``lab.venues`` (ADR 0010): probe kind -> (venue id, ccxt symbol).
VENUE_PROBES = {'bybit_spot': ('bybit', 'BTC/USDT')}
VENUE_PROBE_MAX_NOTIONAL = 100.0  # a hard cap on a venue probe's size, whatever the caller asks (risk review of #1398)
TERMINAL = ('filled', 'canceled', 'expired', 'rejected')


def _wait_fill(api: Alpaca, order_id: str, timeout: float = 30) -> dict:
    start = time.time()
    while True:
        order = api.get(f'/v2/orders/{order_id}')
        if order['status'] in ('filled', 'canceled', 'expired', 'rejected') or time.time() - start > timeout:
            return order
        time.sleep(0.5)


def _quote(api: Alpaca, symbol: str, crypto: bool) -> dict:
    if crypto:
        q = api._call(f"{DATA_API}/v1beta3/crypto/us/latest/quotes?symbols={urllib.parse.quote(symbol)}")['quotes'][symbol]
    else:
        q = api._call(f'{DATA_API}/v2/stocks/{symbol}/quotes/latest?feed=iex')['quote']
    bid, ask = float(q['bp']), float(q['ap'])
    return {'bid': bid, 'ask': ask, 'mid': (bid + ask) / 2, 'spread_bps': (ask - bid) / ((ask + bid) / 2) * 1e4, 'at': q['t']}


def _activities(api: Alpaca, after: str) -> list[dict]:
    q = urllib.parse.urlencode({'activity_types': 'FILL,CFEE,FEE', 'after': after, 'direction': 'asc', 'page_size': 100})
    return api.get(f'/v2/account/activities?{q}')


def _leg(api: Alpaca, body: dict, symbol: str, crypto: bool) -> dict:
    quote = _quote(api, symbol, crypto)
    sent = time.time()
    order = api.order(body)
    done = _wait_fill(api, order['id'])
    price = float(done.get('filled_avg_price') or 'nan')
    side = 1 if body['side'] == 'buy' else -1
    return {'order_id': done['id'], 'status': done['status'], 'side': body['side'], 'quote': quote,
            'filled_qty': float(done.get('filled_qty') or 0), 'fill_price': price,
            'slippage_vs_mid_bps': side * (price - quote['mid']) / quote['mid'] * 1e4,
            'slippage_vs_touch_bps': side * (price - (quote['ask'] if side > 0 else quote['bid'])) / quote['mid'] * 1e4,
            'latency_ms': round((time.time() - sent) * 1000),
            'submitted_at': done.get('submitted_at'), 'filled_at': done.get('filled_at')}


def round_trip(kind: str, symbol: str, notional: float | None = None, qty: int | None = None) -> dict:
    if safety.staging():  # STAGING=1: no probe order
        return safety.skipped('probe.round_trip', kind=kind, symbol=symbol)
    fence = restore_fence(STATE_DIR)  # #373: the buy is a new entry on the strategy account; checked before any call
    if fence:
        return {'kind': kind, 'symbol': symbol, 'status': 'skipped_restore_fence', 'at': _now(), 'reason': fence['reason']}
    api = Alpaca()
    if not api.configured:
        raise SystemExit('strategy account not configured')
    crypto = kind == 'crypto'
    if not crypto and not api.get('/v2/clock')['is_open']:
        return {'kind': kind, 'status': 'skipped_market_closed', 'at': _now()}
    start = _now()
    cash0 = float(api.get('/v2/account')['cash'])
    tif = 'gtc' if crypto else 'day'
    pos_symbol = symbol.replace('/', '')
    position = lambda: next((float(p['qty']) for p in api.get('/v2/positions') if p['symbol'] == pos_symbol), 0.0)
    before = position()  # the strategy may already hold this symbol; only the probe's shares are sold
    tag = f'probe-{kind}-{int(time.time())}'
    buy = {'symbol': symbol, 'side': 'buy', 'type': 'market', 'time_in_force': tif, 'client_order_id': tag + '-buy',
           **({'notional': str(notional)} if notional else {'qty': str(qty)})}
    entry = _leg(api, buy, symbol, crypto)
    time.sleep(2)  # from here on only the exit: it sells what the probe bought, fence or not
    held = position() - before
    if held <= 0:
        return {'kind': kind, 'symbol': symbol, 'at': start, 'status': 'entry_not_filled', 'entry': entry}
    exit_ = _leg(api, {'symbol': symbol, 'side': 'sell', 'type': 'market', 'time_in_force': tif, 'client_order_id': tag + '-sell',
                       'qty': f'{held:.9f}'.rstrip('0').rstrip('.') if crypto else str(int(round(held)))}, symbol, crypto)
    time.sleep(3)
    cash1 = float(api.get('/v2/account')['cash'])
    acts = _activities(api, start)
    fees = [a for a in acts if a.get('activity_type') in ('CFEE', 'FEE')]

    notional_in = entry['filled_qty'] * entry['fill_price']
    gross = exit_['filled_qty'] * exit_['fill_price'] - notional_in
    cash_pnl = cash1 - cash0
    fee_in_kind_qty = entry['filled_qty'] - held  # crypto buy fees are taken from the coins received
    model_cost = notional_in * 2 * MODEL_BPS[kind] / 1e4
    return {
        'kind': kind, 'symbol': symbol, 'at': start, 'status': 'ok' if exit_['status'] == 'filled' else 'incomplete',
        'entry': entry, 'exit': exit_, 'position_after_buy': held,
        'fee_in_kind_qty': fee_in_kind_qty, 'fee_in_kind_usd': fee_in_kind_qty * entry['fill_price'],
        'fee_activities': [{k: a.get(k) for k in ('activity_type', 'net_amount', 'qty', 'symbol', 'date')} for a in fees],
        'gross_pnl_from_fills': gross, 'cash_pnl': cash_pnl,
        # Sell-side fee comes out of the USD proceeds: whatever cash P&L the fills don't explain.
        'sell_fee_usd': gross - cash_pnl if crypto else None,
        'fee_bps_buy': fee_in_kind_qty / entry['filled_qty'] * 1e4 if crypto and entry['filled_qty'] else None,
        'fee_bps_sell': (gross - cash_pnl) / (exit_['filled_qty'] * exit_['fill_price']) * 1e4 if crypto and exit_['filled_qty'] else None,
        'notional': notional_in,
        'actual_cost_bps_round_trip': -cash_pnl / notional_in * 1e4 if notional_in else None,
        'model_cost_bps_round_trip': 2 * MODEL_BPS[kind],
        'model_cost_usd': model_cost,
        'model_minus_actual_usd': model_cost - (-cash_pnl),
    }


def _venue_leg(venue, symbol: str, side: str, qty: float, client_id: str, timeout: float = 30) -> dict:
    """One market order on a ``lab.venues`` adapter, waited to a terminal status, with the quote at decision time and
    the venue's own fill records (``fee``, ``fee_currency``: Bybit spot takes a buy's fee in the coin and a sell's in
    USDT). ``fill_price`` is the order's average, else the fills' volume-weighted price."""
    from lab.venues import OrderRequest
    q = venue.quote(symbol)
    mid = (q.bid + q.ask) / 2
    quote = {'bid': q.bid, 'ask': q.ask, 'mid': mid, 'spread_bps': (q.ask - q.bid) / mid * 1e4, 'at': q.ts}
    sent = time.time()
    order = venue.place(OrderRequest(symbol, side, client_id, qty=qty, type='market'))
    while order.status not in TERMINAL and time.time() - sent < timeout:
        time.sleep(0.5)
        order = venue.order_by_client_id(client_id, symbol) or order
    latency = round((time.time() - sent) * 1000)
    cancelled = False
    if order.status not in TERMINAL and order.id:  # timed out still working: nothing of the probe's is left resting
        try:
            venue.cancel(order.id, symbol)
            cancelled = True
            order = venue.order_by_client_id(client_id, symbol) or order
        except Exception as e:  # the record says so; the daily probe does not retry
            log.warning('probe: cancel of %s failed: %s', client_id, e)
    fills = [f for f in venue.fills(symbol, limit=50) if (f.order_id and f.order_id == order.id) or f.client_id == client_id]
    filled = order.filled_qty or sum(f.qty for f in fills)
    price = order.avg_price or (sum(f.qty * f.price for f in fills) / filled if fills and filled else float('nan'))
    fee = sum(f.fee or 0.0 for f in fills)
    ccy = next((f.fee_currency for f in fills if f.fee_currency), None)
    sign = 1 if side == 'buy' else -1
    return {'order_id': order.id, 'client_order_id': client_id, 'status': order.status, 'side': side, 'quote': quote,
            'filled_qty': filled, 'fill_price': price,
            'slippage_vs_mid_bps': sign * (price - mid) / mid * 1e4,
            'slippage_vs_touch_bps': sign * (price - (q.ask if sign > 0 else q.bid)) / mid * 1e4,
            'latency_ms': latency, 'fee': fee, 'fee_currency': ccy, 'fills': len(fills), 'submitted_at': order.ts,
            'cancelled': cancelled}


def _spot_switch(venue_id: str) -> str:
    """The venue's spot kill switch env var, as ``broker_shape.VenueBroker.trading_enabled`` names it."""
    from lab.venues.broker_shape import TRADE_SWITCH
    return TRADE_SWITCH.get(venue_id, f'{venue_id.upper()}_SPOT_TRADE')


def venue_round_trip(kind: str = 'bybit_spot', notional: float = 100.0) -> dict:
    """A demo spot round trip on a ``VENUE_PROBES`` venue (ADR 0010), recorded like ``round_trip('crypto', …)`` so the
    venues' costs compare: buy ``notional`` of the coin at the ask, sell what the buy left net of its coin fee. Costs are
    the venue's own fee records valued at the fill: a fee in the coin at the leg's fill price, a fee in the quote currency
    as it is; ``cash_pnl`` is the quote currency received less paid, fees included. Not the strategy account: no
    restore fence. ``skipped_trade_switch_off`` when the venue's spot kill switch (``broker_shape.TRADE_SWITCH``,
    ``BYBIT_SPOT_TRADE``) is not 1, checked before the venue is built (owner pause of Bybit, 2026-11-18);
    ``skipped_not_configured`` when the venue's demo keys are not set."""
    if safety.staging():  # STAGING=1: no probe order
        return safety.skipped('probe.venue_round_trip', kind=kind)
    venue_id, symbol = VENUE_PROBES[kind]
    notional = min(float(notional), VENUE_PROBE_MAX_NOTIONAL)
    start = _now()
    switch = _spot_switch(venue_id)
    if os.environ.get(switch) != '1':  # the same read as VenueBroker.trading_enabled: the session's orders are off too
        return {'kind': kind, 'venue': venue_id, 'symbol': symbol, 'status': 'skipped_trade_switch_off', 'at': start,
                'reason': f'{switch} is not 1: {venue_id} spot orders are off'}
    from lab import venues
    v = venues.get(venue_id, kind='spot')
    if not v.configured:  # a property on the ccxt venues (2026-10-24: calling it crashed every bybit_spot probe)
        return {'kind': kind, 'venue': venue_id, 'symbol': symbol, 'status': 'skipped_not_configured', 'at': start,
                'reason': f"{venue_id} demo keys not set ({', '.join(venues.missing_credentials(venue_id))})"}
    base, quote_ccy = symbol.split('/')
    ask = v.quote(symbol).ask
    if not ask or ask <= 0:
        return {'kind': kind, 'venue': venue_id, 'symbol': symbol, 'status': 'no_quote', 'at': start}
    tag = f'probe-{kind}-{int(time.time())}'
    entry = _venue_leg(v, symbol, 'buy', notional / ask, v.client_id(tag + '-buy'))
    if entry['status'] != 'filled' or not entry['filled_qty']:
        return {'kind': kind, 'venue': venue_id, 'symbol': symbol, 'at': start, 'status': 'entry_not_filled', 'entry': entry}
    in_kind = entry['fee'] if entry['fee_currency'] == base else 0.0  # the buy's fee taken from the coins received
    held = entry['filled_qty'] - in_kind
    time.sleep(2)  # from here on only the exit: it sells what the probe bought
    free = v.free_balance(base) if hasattr(v, 'free_balance') else None  # a late fee record: never ask for more
    sell = min(held, free) if free is not None else held  # than the venue will release (risk review of #1398)
    exit_ = _venue_leg(v, symbol, 'sell', sell, v.client_id(tag + '-sell'))
    fee_usd = lambda leg: leg['fee'] if leg['fee_currency'] == quote_ccy else leg['fee'] * leg['fill_price'] if leg['fee_currency'] == base else 0.0
    notional_in = entry['filled_qty'] * entry['fill_price']
    paid = notional_in + (entry['fee'] if entry['fee_currency'] == quote_ccy else 0.0)
    gross_out = exit_['filled_qty'] * exit_['fill_price']
    received = gross_out - fee_usd(exit_)
    cash_pnl = received - paid
    model_cost = notional_in * 2 * MODEL_BPS[kind] / 1e4
    fee_model = v.fee_model(symbol)
    return {
        'kind': kind, 'venue': venue_id, 'symbol': symbol, 'at': start,
        'status': 'ok' if exit_['status'] == 'filled' and exit_['filled_qty'] else 'incomplete',
        'entry': entry, 'exit': exit_, 'position_after_buy': held, 'sell_qty': sell,
        'position_left_qty': held - exit_['filled_qty'],  # coins the probe left on the account (dust or an unfilled sell)
        'fee_in_kind_qty': in_kind, 'fee_in_kind_usd': in_kind * entry['fill_price'],
        'gross_pnl_from_fills': gross_out - notional_in, 'cash_pnl': cash_pnl,
        'sell_fee_usd': fee_usd(exit_),
        'fee_bps_buy': fee_usd(entry) / notional_in * 1e4 if notional_in else None,
        'fee_bps_sell': fee_usd(exit_) / gross_out * 1e4 if gross_out else None,
        'notional': notional_in,
        'actual_cost_bps_round_trip': -cash_pnl / notional_in * 1e4 if notional_in else None,
        'model_cost_bps_round_trip': 2 * MODEL_BPS[kind],
        'venue_fee_bps_round_trip': 2 * fee_model.taker_bps, 'venue_fees_as_of': fee_model.as_of.isoformat(),
        'model_cost_usd': model_cost,
        'model_minus_actual_usd': model_cost - (-cash_pnl),
    }


def kalshi_round_trip(max_spread: float = 0.02, min_depth: float = 20) -> dict:
    """Buy 1 YES at the ask and sell it at the bid on a demo market with real depth."""
    if safety.staging():  # STAGING=1: no probe order or transfer
        return safety.skipped('probe.kalshi_round_trip', kind='kalshi')
    from lab.predmarkets.kalshi_account import Kalshi, fee, public
    k = Kalshi('demo')
    if not k.configured:
        raise SystemExit('KALSHI_DEMO_CREDENTIALS_JSON not set')
    markets, cursor = [], ''
    for _ in range(15):
        page = public('/markets?status=open&limit=1000' + (f'&cursor={cursor}' if cursor else ''))
        markets += page.get('markets', [])
        cursor = page.get('cursor')
        if not cursor:
            break
    candidates = sorted((m for m in markets if 0.15 <= float(m.get('yes_bid_dollars') or 0) and float(m.get('yes_ask_dollars') or 1) <= 0.85
                         and float(m['yes_ask_dollars']) - float(m['yes_bid_dollars']) <= max_spread),
                        key=lambda m: float(m['yes_ask_dollars']) - float(m['yes_bid_dollars']))
    chosen = None
    for m in candidates[:40]:  # market-level quotes can be stale: confirm on the real book
        book = public(f"/markets/{m['ticker']}/orderbook?depth=3").get('orderbook_fp', {})
        yes, no = book.get('yes_dollars') or [], book.get('no_dollars') or []
        if yes and no:
            bid, ask = float(yes[-1][0]), 1 - float(no[-1][0])
            if float(yes[-1][1]) >= min_depth and float(no[-1][1]) >= min_depth and ask - bid <= max_spread:
                chosen = {**m, 'book_bid': bid, 'book_ask': ask}
                break
    if not chosen:
        return {'kind': 'kalshi', 'status': 'skipped_no_liquid_market', 'at': _now(), 'scanned': len(markets)}
    shard = int(chosen.get('exchange_index') or 0)
    bal = k.balance()
    if bal['shards'].get(shard, 0) < 5:
        source = max(bal['shards'], key=bal['shards'].get)
        k.transfer(20, source, shard)
        time.sleep(2)
    series = chosen['ticker'].split('-')[0]
    multiplier = float(public(f'/series/{series}').get('series', {}).get('fee_multiplier') or 1)
    start_bal = k.balance()['total_usd']
    legs = []
    for side, price in (('bid', chosen['book_ask']), ('ask', chosen['book_bid'])):
        sent = time.time()
        o = k.order(chosen['ticker'], side, price, 1, shard, reduce_only=(side == 'ask'))
        latency = round((time.time() - sent) * 1000)
        time.sleep(1.5)
        fills = k.fills(10, order_id=o['order_id'])
        px = float(fills[0]['yes_price_dollars']) if fills else None
        legs.append({'side': side, 'order_id': o.get('order_id'), 'limit': price, 'filled': float(o.get('fill_count') or 0), 'fill_price': px,
                     'latency_ms': latency, 'fee_reported': sum(float(f['fee_cost']) for f in fills),
                     'fee_model': fee(px, 1, multiplier) if px is not None else None})
        if not fills:
            break
    end_bal = k.balance()['total_usd']
    gross = legs[1]['fill_price'] - legs[0]['fill_price'] if len(legs) == 2 and legs[1]['fill_price'] is not None else None
    fees = sum(l['fee_reported'] for l in legs)
    return {'kind': 'kalshi', 'venue': 'kalshi_demo', 'ticker': chosen['ticker'], 'shard': shard, 'fee_multiplier': multiplier,
            'at': _now(), 'status': 'ok' if gross is not None else 'incomplete', 'legs': legs,
            'gross_pnl': gross, 'fees_reported': fees, 'fees_model': sum(l['fee_model'] or 0 for l in legs),
            'cash_pnl': round(end_bal - start_bal, 4),
            'fee_model_matches': all(l['fee_model'] is not None and abs(l['fee_model'] - l['fee_reported']) < 1e-6 for l in legs),
            'cash_reconciles': gross is not None and abs((end_bal - start_bal) - (gross - fees)) < 1e-3}


def record(result: dict) -> dict:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / 'probes.jsonl').open('a') as f:
        f.write(json.dumps(result, default=str) + '\n')
    return result


def run_due(now: datetime | None = None) -> list[dict]:
    """Run each scheduled probe at most once per New York day (called every minute). While the restore fence stands
    the Alpaca probes are recorded as ``skipped_restore_fence`` and not retried that day: the schedule keeps them out
    of the trader's session windows."""
    if safety.staging():  # STAGING=1: no probe runs (nothing recorded, so staging's history stays empty)
        return safety.skipped_list('probe.run_due')
    if os.environ.get('LAB_PROBES', '1') != '1':
        return []
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(NY)
    done = {(r['kind'], r.get('day')) for r in history(500)}
    out = []
    for kind, (hh, mm) in SCHEDULE.items():
        if (kind, local.date().isoformat()) in done or (local.hour, local.minute) < (hh, mm):
            continue
        if kind == 'equity' and local.weekday() >= 5:
            continue
        try:
            if kind == 'kalshi':
                result = kalshi_round_trip()
            elif kind == 'crypto':
                result = round_trip('crypto', 'BTC/USD', notional=100)
            elif kind in VENUE_PROBES:
                result = venue_round_trip(kind, notional=100)
            else:
                result = round_trip('equity', 'SPY', qty=1)
        except Exception as e:  # recorded, so a broken probe does not retry every minute
            result = {'kind': kind, 'status': 'error', 'error': f'{type(e).__name__}: {e}'[:300], 'at': now.isoformat()}
        if result.get('status') == 'skipped_market_closed':
            continue  # holiday: try again tomorrow without recording
        out.append(record({**result, 'kind': kind, 'day': local.date().isoformat()}))
    return out


ERROR_MAX_AGE_DAYS = 7


def _at(row: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(row.get('at')).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _live_error(recent: list[dict], ok_rows: list[dict], now: datetime | None = None) -> dict | None:
    """The newest probe error still worth showing: under 7 days old and not followed by an ok row of its kind."""
    now = now or datetime.now(timezone.utc)
    latest_ok = {}
    for r in ok_rows:
        t = _at(r)
        if t and (r['kind'] not in latest_ok or t > latest_ok[r['kind']]):
            latest_ok[r['kind']] = t
    live = []
    for r in recent:
        t = _at(r)
        if r.get('status') != 'error' or t is None or (now - t).days >= ERROR_MAX_AGE_DAYS:
            continue
        if r['kind'] in latest_ok and latest_ok[r['kind']] > t:
            continue
        live.append((t, r))
    return max(live, key=lambda x: x[0])[1] if live else None


def summary(now: datetime | None = None) -> dict:
    """Measured execution costs versus the backtest cost model, for the terminal."""
    rows = [r for r in history(500) if r.get('status') == 'ok']
    out = {}
    for kind in ('crypto', 'bybit_spot', 'equity', 'kalshi'):
        k = [r for r in rows if r['kind'] == kind]
        if not k:
            out[kind] = {'probes': 0}
            continue
        last = k[-1]
        if kind == 'kalshi':
            out[kind] = {'probes': len(k), 'last_at': last['at'], 'fee_model_matches': all(r.get('fee_model_matches') for r in k),
                         'cash_reconciles': all(r.get('cash_reconciles') for r in k),
                         'avg_round_trip_cost_usd': sum(-r['cash_pnl'] for r in k) / len(k), 'last': last}
        else:
            actual = [r['actual_cost_bps_round_trip'] for r in k if r.get('actual_cost_bps_round_trip') is not None]
            slip = [r[leg]['slippage_vs_mid_bps'] for r in k for leg in ('entry', 'exit')]
            lat = [r[leg]['latency_ms'] for r in k for leg in ('entry', 'exit')]
            out[kind] = {'probes': len(k), 'last_at': last['at'],
                         'avg_actual_cost_bps': sum(actual) / len(actual) if actual else None,
                         'model_cost_bps': MODEL_BPS[kind] * 2,
                         'avg_slippage_vs_mid_bps': sum(slip) / len(slip), 'avg_latency_ms': sum(lat) / len(lat),
                         'last': {x: last.get(x) for x in ('at', 'symbol', 'venue', 'actual_cost_bps_round_trip', 'fee_bps_buy', 'fee_bps_sell', 'cash_pnl')}}
    out['last_error'] = _live_error(history(50), rows, now)
    out['schedule_ny'] = {k: f'{h:02d}:{m:02d}' for k, (h, m) in SCHEDULE.items()}
    return out


def history(limit: int = 50) -> list[dict]:
    path = STATE_DIR / 'probes.jsonl'
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()[-limit:] if line.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(prog='lab.trading.probe')
    ap.add_argument('kind', choices=['crypto', 'equity', 'kalshi', 'bybit'])
    ap.add_argument('--symbol')
    ap.add_argument('--notional', type=float, default=100.0)
    ap.add_argument('--qty', type=int, default=1)
    a = ap.parse_args(argv)
    if a.kind == 'kalshi':
        out = kalshi_round_trip()
    elif a.kind == 'crypto':
        out = round_trip('crypto', a.symbol or 'BTC/USD', notional=a.notional)
    elif a.kind == 'bybit':
        out = venue_round_trip('bybit_spot', notional=a.notional)
    else:
        out = round_trip('equity', a.symbol or 'SPY', qty=a.qty)
    print(json.dumps(record(out), indent=1, default=str))


if __name__ == '__main__':
    main()
