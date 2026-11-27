"""The crypto session (the venue client and its checks, seeded coins, sale quantities, the session's open orders and
``_plan_crypto``): moved out of lab/trading/live.py (the split plan, #2491). lab/trading/live.py
binds every name here back; the crypto price guards and ``_send``/``_ceiling_check`` stay there."""
from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from decimal import Decimal
from decimal import InvalidOperation
from lab.accounting import fill_nav
from lab.data import loaders as data
from lab.trading import decision_trace
from lab.trading import exits
from pathlib import Path
from typing import Any
import copy
import logging
import math
import os
import pandas as pd

log = logging.getLogger('lab.trading.live')


def _crypto_symbol(position_symbol: str) -> str:
    """Alpaca reports crypto positions as BTCUSD; orders and data use BTC/USD."""
    return position_symbol if '/' in position_symbol else position_symbol[:-3] + '/USD'


def _balance(text) -> Decimal | None:
    """A quantity string from Alpaca's position row as a finite Decimal, never through a float; None otherwise."""
    if not isinstance(text, str):
        return None
    try:
        d = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def sell_qty(qty: float, position: dict | None) -> str:
    """The ``qty`` string of a crypto sell of ``qty`` coins, given the broker's raw ``position`` row (CLAUDE-PEPE344).

    Every crypto sell rendered ``f'{qty:.9f}'`` of a float parsed from Alpaca's string. Above 2**23 units a double holds
    fewer than 9 decimals, so a full exit could ask for a few 1e-9 more than the account holds (2026-10-10: "insufficient
    balance for PEPE (requested: 61034510.946698166, available: 61034510.946698163)", refused every session) or leave a
    few 1e-9 behind (SHIB's 4e-9 dust). So when the sell takes the whole position (``qty`` is at least the float of the
    row's ``qty``) or its rendering is above the balance (compared as Decimals), the order sends the broker's own string:
    the smaller of ``qty_available`` and ``qty``, in plain notation, cut to 9 decimals (a no-op on Alpaca's strings) and
    with trailing zeros and dot stripped, as the rendering does. Otherwise the rendering is sent as before, and so it is
    when the row has no positive balance string (a sale is refused either way when nothing is available). Pure."""
    text = f'{qty:.9f}'.rstrip('0').rstrip('.')
    row = position if isinstance(position, dict) else {}
    held, free, sent = _balance(row.get('qty')), _balance(row.get('qty_available')), _balance(text)
    cap = min((d for d in (held, free) if d is not None), default=None)
    if cap is None or cap <= 0 or sent is None:
        return text
    if not ((held is not None and qty >= float(row['qty'])) or sent > cap):
        return text
    plain = format(cap, 'f')
    if '.' in plain:
        whole, frac = plain.split('.')
        plain = f'{whole}.{frac[:9]}'.rstrip('0').rstrip('.')
    return plain


def crypto_api(api, venue: str | None = None, state_dir: Path | None = None):
    """The broker the crypto session, its stops and its stale-order cancels talk to: ``api`` (Alpaca) when CRYPTO_VENUE is
    ``alpaca``, else an Alpaca-shaped broker over that venue's demo spot account (ADR 0010; state under ``state_dir``,
    default STATE_DIR)."""
    venue = live.CRYPTO_VENUE if venue is None else venue
    if venue == 'alpaca':
        return api
    from lab.venues import broker_shape, get as get_venue
    return broker_shape.VenueBroker(get_venue(venue, kind='spot'), state_dir or live.STATE_DIR)


def alpaca_crypto_held(api) -> float:
    """USD of crypto the Alpaca strategy account still holds above ``RESTORE_CRYPTO_TOLERANCE_USD`` (0.0 when none):
    read only while the crypto session runs on another venue, so a flip never leaves a sleeve held on both. An
    unreadable account counts as held (fail closed)."""
    try:
        rows = api.get('/v2/positions') or []
    except Exception as e:
        log.warning('alpaca crypto positions unreadable (%s): the crypto session waits', type(e).__name__)
        return math.inf
    usd = sum(abs(live._num(p.get('market_value')) or 0.0) for p in rows if isinstance(p, dict) and p.get('asset_class') == 'crypto')
    return usd if usd > live.RESTORE_CRYPTO_TOLERANCE_USD else 0.0


VENUE_CHECK_CLOSED = timedelta(hours=48)  # after the newest crypto run on a venue, an unreadable venue counts as held


def venue_crypto_check(journal: dict, now: datetime | None = None) -> dict:
    """Per demo venue the crypto session can run on besides Alpaca, whether it still holds spot crypto (the rollback
    guard, risk review of #1405): ``{venue: {status, usd, last_run}}`` with ``status`` ``skipped`` (no crypto session
    ever ran there per ``runs[].venue``, or no keys), ``clear``, ``held`` (above ``RESTORE_CRYPTO_TOLERANCE_USD``) or
    ``unreadable`` (the venue failed; ``usd`` None). A desk that never switched reads nothing."""
    from lab.venues import get as get_venue, missing_credentials
    last_run: dict[str, str] = {}
    for r in journal.get('runs') or []:
        if isinstance(r, dict) and r.get('session') == 'crypto' and r.get('venue') and str(r.get('at') or '') >= last_run.get(r['venue'], ''):
            last_run[r['venue']] = str(r.get('at') or '')
    out: dict[str, dict[str, Any]] = {}
    for venue in live.OTHER_CRYPTO_VENUES:
        if venue == live.CRYPTO_VENUE or venue not in last_run or missing_credentials(venue):
            out[venue] = {'status': 'skipped', 'usd': None, 'last_run': last_run.get(venue) or None}
            continue
        try:
            usd = sum(abs(float(p.market_value)) for p in get_venue(venue, kind='spot').positions()
                      if p.kind == 'spot' and p.qty > 0 and p.market_value is not None)
        except Exception as e:
            log.warning('%s positions unreadable (%s): the double-holding check cannot run', venue, type(e).__name__)
            out[venue] = {'status': 'unreadable', 'usd': None, 'last_run': last_run[venue] or None, 'error': type(e).__name__}
            continue
        out[venue] = {'status': 'held' if usd > live.RESTORE_CRYPTO_TOLERANCE_USD else 'clear', 'usd': round(usd, 2),
                      'last_run': last_run[venue] or None}
    return out


def venue_crypto_held(journal: dict, now: datetime | None = None, check: dict | None = None) -> float:
    """USD a demo venue still holds (``venue_crypto_check``) that must stop the Alpaca crypto session, so a rollback never
    re-buys the sleeves while the venue still holds them: the held USD, or ``inf`` when the venue is unreadable within
    ``VENUE_CHECK_CLOSED`` of its newest crypto run (the day a rollback happens, the one day a double hold is likely:
    fail closed); after that an unreadable venue fails open with a warning, since a demo venue's outage must not stop
    the production crypto session for the months its runs stay in the journal (risk review of #1413)."""
    now = now or datetime.now(timezone.utc)
    usd = 0.0
    for venue, c in (venue_crypto_check(journal, now) if check is None else check).items():
        if c['status'] == 'held':
            usd += c['usd']
        elif c['status'] == 'unreadable':
            age = live._age(now, c.get('last_run'))
            if age is not None and age < VENUE_CHECK_CLOSED:
                return math.inf
            log.warning('%s unreadable %s after its last crypto session: the crypto session runs on %s without the '
                        'double-holding check', venue, live._age_text(age) if age is not None else 'at an unknown time', live.CRYPTO_VENUE)
    return usd


def crypto_api_detail(venue: str | None = None) -> str:
    venue = live.CRYPTO_VENUE if venue is None else venue
    from lab.venues import missing_credentials
    return f"set {' / '.join(missing_credentials(venue))}" if venue != 'alpaca' else 'set ALPACA_STRATEGY_KEY / ALPACA_STRATEGY_SECRET'


FLAT_DUST_USD = 10.0  # a fill-book coin worth less than this is dust, not a holding (ccxt_venue.MIN_SPOT_POSITION_USD)


PROBE_GUARD = (8, 0)  # New York: from here until today's ``bybit_spot`` probe is recorded, a probe may be in flight


def _venue_not_flat(capi, journal: dict, utc: datetime) -> str | None:
    """Why the desk is not provably flat on the crypto venue (None when it is): a crypto sleeve with a target, a
    fill-book coin worth ``FLAT_DUST_USD`` or more (or of unknown worth: no mark or a mark of 0; a book without a
    ``kind`` is read as crypto), a pending crypto order the venue has not settled, an open order on
    the venue, or today's ``bybit_spot`` probe due and not recorded (``PROBE_GUARD``). Anything unreadable is a
    reason."""
    try:
        for name, sl in (journal.get('sleeves') or {}).items():
            if sl.get('kind') == 'crypto' and any(live._num(v) for v in (sl.get('notional') or {}).values()):
                return f'{name} has crypto targets'
        fb = journal.get('fill_book') or {}
        for name, book in (fb.get('sleeves') or {}).items():
            if book.get('kind', 'crypto') != 'crypto':  # a book without a kind may hold coins: it is read (#3039)
                continue
            for sym, q in (book.get('qty') or {}).items():
                q, mark = live._num(q) or 0.0, live._num((book.get('marks') or {}).get(sym))
                if q and (mark is None or mark <= 0 or abs(q * mark) >= FLAT_DUST_USD):  # a mark of 0 is unknown worth
                    return f'the {name} fill book holds {q:g} {sym}'
        if any(o.get('kind') == 'crypto' for o in (fb.get('pending') or {}).values()):
            return 'a crypto order is pending in the fill book'
    except Exception as e:  # noqa: BLE001 - an unreadable journal is not flat
        return f'journal unreadable ({type(e).__name__})'
    try:
        open_rows = capi.get('/v2/orders?status=open&limit=200')
    except Exception as e:  # noqa: BLE001 - an unreadable order list is not flat
        return f'open orders unreadable ({type(e).__name__})'
    if not isinstance(open_rows, list) or open_rows:
        return f'{len(open_rows) if isinstance(open_rows, list) else "unknown"} open orders on {live.CRYPTO_VENUE}'
    if os.environ.get('LAB_PROBES', '1') == '1':
        local = utc.astimezone(live.NY)
        if (local.hour, local.minute) >= PROBE_GUARD:
            try:
                from lab.trading import probe
                done = any(r.get('kind') == 'bybit_spot' and r.get('day') == local.date().isoformat() for r in probe.history(500))
            except Exception as e:  # noqa: BLE001 - an unreadable probe record is not flat
                return f'probe records unreadable ({type(e).__name__})'
            if not done:
                return "today's bybit_spot probe is due or in flight"
    return None


def _settle_crypto_pending(capi, journal: dict, utc: datetime) -> None:
    """Settle the pending crypto orders the venue reports done (``fill_nav.sync``) before the flat check, which
    otherwise runs before ``_plan_crypto`` (the only other place they settle) and held every retry until the 7-day
    expiry (#3039). A failed read leaves them pending, so the desk stays not flat. Never raises."""
    if not any(o.get('kind') == 'crypto' for o in ((journal.get('fill_book') or {}).get('pending') or {}).values()):
        return
    try:
        fill_nav.sync(capi, journal, utc.isoformat())
    except Exception as e:  # noqa: BLE001 - the orders stay pending: not flat, nothing registered
        log.warning('crypto pending-order settle before the baseline check failed (%s)', live.failure_text(e))


def _venue_baseline(capi, journal: dict, utc: datetime) -> dict | None:
    """Register a seeded crypto venue's baseline (#3022) when it has none and the desk is flat there
    (``_venue_not_flat``), then read the account once so the breaker's book holds today's equity on the new base
    (``switch_crypto_venue seed-equity``): the session says "no prior close" today and is armed from tomorrow. Logged
    once in the activity log with the asset count and the equity. None when the broker is not over a seeded venue
    or a baseline exists (never replaced here: ``python -m lab.venues check <venue> --kind spot --reset-baseline``).
    Not flat: raises ``BaselineError`` with the reason, so the session fails closed and nothing is sent."""
    venue = getattr(capi, 'venue', None)
    if venue is None or not getattr(venue, 'seeded', False) or venue.baseline() is not None:  # a corrupt one raises
        return None
    from lab.core import activity
    from lab.venues.ccxt_venue import BaselineError
    _settle_crypto_pending(capi, journal, utc)
    why = _venue_not_flat(capi, journal, utc)
    if why:
        raise BaselineError(f'{live.CRYPTO_VENUE} spot has no baseline and the desk is not provably flat there ({why}): '
                            'not registered; the crypto session sends nothing until a flat session registers it')
    doc = venue.register_baseline()  # create-only: a baseline written meanwhile is kept, never replaced
    equity = live._num(capi.get('/v2/account').get('equity'))
    out = {'registered': doc['at'], 'assets': len(doc['balances']), 'equity': equity}
    activity.log('trader', f'{live.CRYPTO_VENUE} demo spot baseline registered: {out["assets"]} assets; the crypto sleeves '
                 f'now size on ${equity:,.2f} (USDT plus their own coins)', venue=live.CRYPTO_VENUE, **out)
    log.warning('%s spot baseline registered automatically (%s assets, equity %s)', live.CRYPTO_VENUE, out['assets'], equity)
    return out


def _seed_sale_skip(journal: dict, sym: str) -> str | None:
    """Why the sale of ``sym`` (held, no sleeve target) is skipped on a seeded venue, None when it goes out as always.
    Skipped only when the journal has never held the coin on ``CRYPTO_VENUE``: no non-dust fill book quantity, buy trade
    or pending buy order for it on this venue, no sleeve target, and no past session buy order on this venue. An
    unreadable journal fails closed (the sale waits)."""
    if live.CRYPTO_VENUE not in live.SEEDED_CRYPTO_VENUES:
        return None
    try:
        for sl in (journal.get('sleeves') or {}).values():
            if any((sl.get(k) or {}).get(sym) for k in ('notional', 'weights', 'shares')):
                return None
        fb = journal.get('fill_book') or {}
        for b in (fb.get('sleeves') or {}).values():
            if (live._num((b.get('qty') or {}).get(sym)) or 0.0) >= fill_nav.QTY_TOL['crypto']:
                return None
            if any(t.get('symbol') == sym and (live._num(t.get('qty')) or 0.0) > 0 and t.get('fee_basis') == 'reported'
                   for t in b.get('trades') or []):
                return None
        if any(o.get('symbol') == sym and o.get('side') == 'buy' for o in (fb.get('pending') or {}).values()):
            return None
        # only a buy on this venue that reached the broker and did not raise shows the bot held the coin there: a plan,
        # a pre-switch Alpaca crypto run (session=='crypto' with no venue), a withheld order or a failed request does not
        if any((r.get('venue') or ('alpaca' if r.get('session') == 'crypto' else live.CRYPTO_VENUE)) == live.CRYPTO_VENUE
               and o.get('symbol') == sym and o.get('side') == 'buy' and live._submitted(o) and not live._raised(o)
               for r in journal.get('runs') or [] for o in r.get('orders') or []):
            return None
    except Exception as e:
        return f'journal unreadable ({type(e).__name__}): sale waits'
    return f'{live.CRYPTO_VENUE} demo seed: the journal never held {sym}'


def _session_open_orders(api: live.Alpaca, run_id: str) -> tuple[dict, str | None]:
    """The venue's open orders that a crypto session ``run_id`` sent (client id ``lab-{run_id}-…``), by coin:
    ``{symbol: {client_order_id, side, status, submitted_at}}``, and the read's error (``None`` when it was read)."""
    prefix = f'lab-{run_id}-'
    try:
        rows = api.get('/v2/orders?status=open&limit=200') or []
        return {_crypto_symbol(o['symbol']): {k: o.get(k) for k in ('client_order_id', 'side', 'status', 'submitted_at')}
                for o in rows if str(o.get('client_order_id') or '').startswith(prefix)}, None
    except Exception as e:
        return {}, f'{type(e).__name__}: {e}'[:200]


def _plan_crypto(api: live.Alpaca, journal: dict, utc: datetime, run_id: str, execute: bool,
                 quotes_at: datetime | None = None, fence: dict | None = None) -> dict:
    """Daily crypto rebalance toward dollar targets from the completed UTC daily bar. ``quotes_at`` is when the
    Alpaca prices are judged stale (default ``utc``): the preview plans a later session but reads today's trades.
    While the restore ``fence`` stands (#373) every buy (spot crypto is long-only: a buy opens or adds) is withheld,
    before the buy guard; sells go out as without it, and so do the sleeves' exits netted into a withheld buy
    (``_fence_exit``, from ``MIN_CRYPTO_ORDER``). When a sleeve buys inside a sale or an in-line plan, the larger of the
    plan's sale and that exit goes out (``_fence_replace``, #446)."""
    sleeves = [e for e in live.passing() if live.is_crypto(e)]
    if not sleeves:
        return {'status': 'idle', 'detail': 'no live crypto strategies'}
    account = api.get('/v2/account')
    equity = float(account['equity'])
    fence, loss = live._breaker(fence, account, utc.date().isoformat())  # the daily-loss breaker: sells only past the limit
    ctx = live._checks_ctx(execute, fence, loss, journal,  # the order receipts (order_checks): read here, never read to send
                      path='preview' if run_id.startswith('preview') else 'session')
    rows, snapshot = live._read_positions(api)
    held = {_crypto_symbol(p['symbol']): p for p in rows if p.get('asset_class') == 'crypto'}
    report: dict[str, Any] = {'id': run_id, 'at': utc.isoformat(), 'session': 'crypto', 'equity': equity, 'daily_loss': loss,
              'executed': bool(execute), 'sleeves': {}, 'orders': []}
    if live.CRYPTO_VENUE != 'alpaca':  # which account this session traded (ADR 0010): the rollback guard reads it
        report['venue'] = live.CRYPTO_VENUE
    recorded = journal.get('crypto_venue')
    if recorded is None and execute:  # the first record (LEDGER #468): nothing is reset, only the venue noted
        journal['crypto_venue'] = live.CRYPTO_VENUE
    elif recorded is not None and recorded != live.CRYPTO_VENUE:  # never reset here: the kill basis carries (#1918)
        report['venue_mismatch'] = {
            'journal': recorded, 'env': live.CRYPTO_VENUE,
            'detail': f'the fill records are still the {recorded} epoch; run python -m lab.trading.switch_crypto_venue epoch '
                      f'--to {live.CRYPTO_VENUE} after the flatten (the kill basis carries either way)'}
        log.warning('crypto session: CRYPTO_VENUE=%s but the journal records %s; fill records not re-incepted',
                    live.CRYPTO_VENUE, recorded)
    if fence:
        report['restore_fence'] = live._fence_block(fence)
    coins = {s: float(p['qty']) for s, p in held.items() if live._num(p.get('qty')) is not None}
    coin_px = {s: float(p['market_value']) / coins[s] for s, p in held.items() if coins.get(s) and live._num(p.get('market_value'))}
    recon = live._fill_sync(api, journal, 'crypto', coins, coin_px, utc.isoformat()) if execute else None
    start = live._fence_prior(journal, fence, copy.deepcopy(journal['sleeves'])) if fence else None  # before any sleeve changes
    live_names = {e.name for e in live.passing()} | {live.AI_SLEEVE, live.TREASURY, live.TOKENIZED_GAP_SLEEVE, live.RATINGS_SLEEVE}  # equity-only sleeves are the equity sessions' call
    journal['sleeves'] = {k: v for k, v in journal['sleeves'].items() if k in live_names}
    prior, below_min = (live._trace_prior(journal, 'notional') if execute else {}), {}  # decision trace only
    yesterday = pd.Timestamp(utc.date()) - pd.Timedelta(days=1)
    for exp in sleeves:
        if live._paused(journal, exp, report):
            continue
        capital = equity * exp.allocation
        prices = data.panel(exp.universe, refresh=True)
        loaded = prices['close']  # the frame data.panel returned: names the loads behind the marks (#778, display only)
        prices = {k: v.loc[:yesterday] for k, v in prices.items()}  # completed UTC days only
        stale = live.stale_symbols(prices['close'][exp.universe].dropna(axis=1, how='all'), yesterday)
        if stale:
            report['sleeves'][exp.name] = {'skipped': 'stale_data', 'symbols': stale, 'tier': exp.tier}
            if execute:
                live._fill_skip(journal, exp, run_id, utc.isoformat(), capital, stale, 'crypto')
            continue
        last = prices['close'].iloc[-1]
        basis = live._marks_basis(journal, exp, 'crypto', prices['close'], last, None, loaded) if execute else None  # #778
        nav, peak = live.track_sleeve(journal['sleeves'].get(exp.name), last)
        killed = live._killed(journal, exp, nav, peak, utc.isoformat())
        fill = live._fill_value(journal, exp, 'crypto', last, capital, run_id, utc.isoformat(), nav, peak, recon, coins,
                           str(prices['close'].index[-1].date()), killed, 'crypto', basis, venue=live.CRYPTO_VENUE) if execute else None
        if killed:
            report['sleeves'][exp.name] = {'skipped': 'killed', 'tier': exp.tier, **journal['killed'][exp.name], **(fill or {})}
            continue
        weights = live.sleeve_targets(exp, prices)
        stopped: list[str] = []
        evals: dict[str, Any] | None = None
        if (rule := exits.rule_for(exp.name)):
            if not execute and rule.trigger == 'close':  # the preview's stop_eval (display only); a session never collects it
                evals = {}
            weights, stopped = live.apply_exit_rule(journal, exp.name, rule, prices, weights, utc.isoformat(), evals=evals)
        notional = {s: round(capital * w, 2) for s, w in weights.items()}
        journal['sleeves'][exp.name] = {'kind': 'crypto', 'notional': notional, 'weights': weights, 'capital': capital,
                                        'tier': exp.tier, 'updated': utc.isoformat(), 'nav': nav, 'peak': peak,
                                        'marks': {s: float(last[s]) for s in notional if pd.notna(last.get(s))}}
        report['sleeves'][exp.name] = {'weights': weights, 'notional': notional, 'capital': capital, 'tier': exp.tier,
                                       'nav': nav, 'drawdown': nav / peak - 1, 'stopped': stopped,
                                       **({'stop_eval': live.stop_eval(evals, quotes_at or utc)} if evals is not None else {}),
                                       **live._explain_fields(exp, prices), 'data_through': str(prices['close'].index[-1].date()),
                                       **(fill or {'nav_basis': 'model'})}
    desired: dict[str, float] = {}
    for sleeve in journal['sleeves'].values():
        for sym, usd in sleeve.get('notional', {}).items():
            desired[sym] = desired.get(sym, 0.0) + usd
    coins_now = sorted(set(desired) | set(held))
    # Buys go out only on a fresh Alpaca price that agrees with the Coinbase mid (a stale mark mis-sizes the gap and a
    # market buy meets a thin book: crypto_buy_holds, #261); sells always go out, so a held coin can still be cut or
    # exited. If the trades read fails, no coin's price is known and every buy is held.
    quotes_now = quotes_at or utc
    try:
        trades, trades_error = live.latest_crypto_trades(api, coins_now), None
        stale_px = live.stale_quotes(api, coins_now, quotes_now, trades=trades)
    except Exception as e:
        trades, trades_error = {}, f'latest trades unavailable ({type(e).__name__})'
        stale_px = {s: {'last_trade_at': None, 'reason': trades_error} for s in coins_now}
    # #2183 (a), #2263: every executed attempt first reads the venue's open orders: a coin whose order from an earlier
    # attempt is still open gets no second one. An unreadable list sends nothing on a retry: an earlier attempt is in
    # ``runs``, or (one that aborted after sending writes no ``runs`` row) its ids are pending in the saved fill book.
    # On a first attempt it is reported and the session goes on (an unreadable list never stops a day's first orders).
    still_open, open_error = _session_open_orders(api, run_id) if execute else ({}, None)
    if still_open:
        report['open_orders'] = still_open
    if open_error and not (any(isinstance(r, dict) and r.get('id') == run_id for r in journal.get('runs') or [])
                           or any(str(c).startswith(f'lab-{run_id}-') for c in (journal.get('fill_book') or {}).get('pending') or {})):
        report['open_orders_unread'] = open_error
        log.warning('crypto session %s: open orders not read (%s); no earlier attempt, so it goes on', run_id, open_error)
        open_error = None
    if open_error:
        report.update(executed=False, open_orders_error=open_error)  # crypto_due retries after CRYPTO_RETRY
        log.error('crypto retry %s sends nothing: open orders not read (%s)', run_id, open_error)
    floor = max(live.MIN_CRYPTO_ORDER, live.MIN_TRADE_FRACTION * equity * 0.1)
    deltas, in_line = {}, set()
    for sym in coins_now:
        position = held.get(sym)
        delta = desired.get(sym, 0.0) - (float(position['market_value']) if position else 0.0)
        if abs(delta) < floor:
            below_min[sym] = (delta, floor)
            if fence:  # in line, and no order unless the fence sends an exit in the plan's place (_fence_replace)
                deltas[sym] = delta
                in_line.add(sym)
        else:
            deltas[sym] = delta
    buys = {s: d for s, d in deltas.items() if d > 0 and not fence and not open_error and s not in still_open}  # fenced buys never reach the guard
    try:
        held_buys = live.crypto_buy_holds(buys, quotes_now, trades, trades_error)
    except Exception as e:  # the check itself failed: hold every buy (fail closed); sells still go out
        log.exception('crypto_buy_holds failed')
        held_buys = {s: {'buy_usd': round(d, 2), 'reason': 'reference_unavailable', 'detail': f'price check failed ({type(e).__name__})',
                         'alpaca_price': live._num((trades.get(s) or {}).get('p')), 'alpaca_at': (trades.get(s) or {}).get('t'),
                         'coinbase_mid': None, 'coinbase_at': None, 'coinbase_source': None, 'diff_bp': None,
                         'limit_bp': live.PRICE_MISMATCH_BP} for s, d in buys.items()}
    # A sell on a stale mark (#856) is a marketable limit on the fresh Coinbase mid, else market: stale_sell_terms. Every
    # stale coin the session may sell is priced once: a sale (delta < 0), or any stale coin while the fence can turn a plan
    # into an exit leg. The order's size, the targets and the buy guard above are unchanged.
    stale_sells = live.stale_sell_terms([s for s, d in deltas.items() if s in stale_px and (d < 0 or fence)], quotes_now, stale_px)
    for sym, delta in deltas.items():
        if open_error or sym in still_open:  # never a second copy of an order an earlier attempt may still fill
            continue
        position = held.get(sym)
        current = float(position['market_value']) if position else 0.0
        if sym in held_buys:
            # the preview says the buy waits for a fresh price (served ``status`` and text), never drops it silently (#856)
            held_buys[sym]['status'] = 'not sent' if execute else 'held unless fresh'
            held_buys[sym]['checks'] = live.order_checks({'symbol': sym, 'side': 'buy', 'notional': f'{delta:.2f}'}, 'crypto',
                                                    held=held_buys[sym], **ctx)
            if sym in stale_px:
                stale_px[sym]['blocked'] = f"buy of ${delta:,.2f} {held_buys[sym]['status']}"
            continue
        if delta < 0 and not desired.get(sym) and (why := _seed_sale_skip(journal, sym)):
            report.setdefault('seed_sales_skipped', {})[sym] = {'qty': live._num((position or {}).get('qty')), 'value_usd': round(current, 2),
                                                                'reason': why}
            continue
        order: dict[str, Any] = {'symbol': sym, 'side': 'buy' if delta > 0 else 'sell', 'type': 'market', 'time_in_force': 'gtc',
                 'client_order_id': f"lab-{run_id}-{utc:%H%M}-{sym.replace('/', '')}"}  # unique per attempt
        if delta > 0:
            order['notional'] = f'{delta:.2f}'
        else:
            qty = float(position['qty']) * min(1.0, -delta / current) if (position and current) else 0.0
            order['qty'] = live.sell_qty(qty, position)
        exit_inputs = None  # set only for a fenced order's exit leg
        if fence and start is not None:  # the restore fence: a buy opens or adds (spot crypto is long only); sells go out (_fence_replace)
            mark = coin_px.get(sym) or live._mark_of(journal, sym)
            coins_held = coins.get(sym, 0.0)
            planned = 0.0 if sym in in_line else None if delta > 0 else qty  # coins the plan sells, as _fence_exit's
            exit_inputs = live._fence_replace(journal, fence, start, 'crypto', sym, coins_held, planned, mark,
                                         live.MIN_CRYPTO_ORDER / mark if mark and coins_held > 0 else math.inf)
            if exit_inputs is None:  # the plan's sale (none in line) goes out: the sleeves hold their targets
                live._fence_keep(journal, fence, 'crypto', sym)
                if sym in in_line:
                    continue
            else:
                size = exit_inputs['size'] if coins_held > 0 else 0.0  # spot crypto is long only: an exit is a sale
                if planned is None and not (mark and size * mark >= live.MIN_CRYPTO_ORDER):  # dust: under the smallest order
                    size = 0.0  # (an exit that replaces a sale or an in-line plan is never dust: _fence_replace)
                leg = {'symbol': sym, 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc',
                       'client_order_id': order['client_order_id'], 'qty': live.sell_qty(size, position)}
                live._withhold(report, live._fence_in_line(sym) if sym in in_line else order, current, desired.get(sym, 0.0),
                          {'side': leg['side'], 'qty': leg['qty'], 'sleeves': exit_inputs['cuts'],
                           'unowned': exit_inputs['unowned']} if size else None, exit_inputs['adds'], ctx=ctx, kind='crypto')
                if not size:
                    continue
                order, delta = leg, -size * (mark or 0.0)  # the exit goes out
        if order['side'] == 'sell' and sym in stale_sells:  # #856: the stale-mark sell's type; its qty is as sized above
            order['type'] = stale_sells[sym]['type']
            if stale_sells[sym]['type'] == 'limit':
                order['limit_price'] = stale_sells[sym]['limit_price']
            stale_px[sym]['sell'] = stale_sells[sym]['text']
            report.setdefault('stale_sells', {})[sym] = stale_sells[sym]
        if execute:  # the order is final here; the fill NAV's inputs are read in guards and never change it (#138)
            frac, px, capture = live._crypto_fill_inputs(journal, snapshot, sym, order['side'], delta, current, position,
                                                    coins, coin_px, desired)
            if exit_inputs is not None:  # the exit leg's split: attribution only, the order above is final
                frac = live._fence_split(journal, 'crypto', sym, coins.get(sym, 0.0), size, exit_inputs, mark)
                capture['inputs'] = exit_inputs
                capture.pop('inputs_error', None)
            live._annotate(capture, journal, 'crypto', sym, frac, decision=False, side=order['side'],
                      held=coins.get(sym, 0.0), fence=fence)  # the record's exit evidence (#529)
            live._send(api, journal, order, 'crypto', utc.isoformat(), frac, price=px, capture=capture, ctx=ctx)
        else:  # planned under LAB_LIVE_EXECUTE=0: the receipt records the switch as the rung that held it
            order['checks'] = live.order_checks(order, 'crypto', withheld_by=None if ctx['path'] == 'preview' else 'switch', **ctx)
        report['orders'].append(order)
    if fence:
        live._fence_prune(journal, fence, 'crypto', coins_now)
    if report.get('seed_sales_skipped') and execute:  # once per session
        log.warning('%s: sale not planned for %s', live.CRYPTO_VENUE, '; '.join(
            f"{k} ({v['reason']})" for k, v in report['seed_sales_skipped'].items()))
    if stale_px:
        report['stale_quotes'] = stale_px
    if held_buys:
        report['held_buys'] = held_buys
    if held_buys and execute:
        log.warning('crypto buys held: %s', '; '.join(f"{s} {h['reason']} ({h['detail']})" for s, h in held_buys.items()))
    if fence and report['restore_fence']['withheld'] and execute:
        log.warning('%s: crypto session withheld %s', live._fence_name(report), live._order_text(report['restore_fence']['withheld']))
    if execute:  # after every order is sent; a trace failure is logged and changes nothing above
        live._trace(journal, lambda: decision_trace.session_records(
            kind='crypto', session='crypto', run_id=run_id, at=utc.isoformat(), equity=equity, report=report, journal=journal,
            prior=prior, sleeves=live._trace_sleeves(live.passing()), planned=[e.name for e in sleeves],
            positions={s: float(p['market_value']) for s, p in held.items() if live._num(p.get('market_value')) is not None},
            desired=desired, below_min=below_min, held_buys=held_buys,
            stopped_now={n: v.get('stopped') for n, v in report['sleeves'].items() if v.get('stopped')}), report['orders'], utc.isoformat())
    return report


from lab.trading import live  # noqa: E402 - bottom import, see the split plan
