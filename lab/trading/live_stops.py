"""The intraday stops (stop evaluation and levels, stop client ids, the minute stop check and the stale-mark stop-limit
follow-up): moved out of lab/trading/live.py (the split plan, #2491). lab/trading/live.py binds
every name here back."""
from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from lab.trading import decision_trace
from lab.trading import exits
from typing import Any
import logging
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger('lab.trading.live')


def _stop_eval(rule: exits.ExitRule, pos: exits.Position, atr: float, close: float, bar) -> dict:
    """One coin's evaluation as ``apply_exit_rule`` ran it: ``level``, the stop ``exits.evaluate`` compared ``close`` with,
    from ``running_high`` and ``atr``, on the daily bar of ``data_through`` (a UTC date). Display only."""
    return {'level': exits.evaluate(rule, pos, atr, close).stop, 'close': close, 'atr': atr,
            'running_high': pos.running_high, 'data_through': str(bar)[:10]}


def stop_eval(evals: dict, asof: datetime) -> dict:
    """A planned sleeve's ``stop_eval`` (``plan.value.crypto.sleeves.<sleeve>.stop_eval``, docs/product/ui-spec.md): per coin
    its daily-close exit rule evaluated in this plan, ``apply_exit_rule``'s ``evals`` plus ``complete``, whether that bar
    (it closes at the next 00:00 UTC) had closed at ``asof``, when the plan read it. On an unfinished bar the trailing
    high and the ATR include the bar in progress, so ``level`` is the plan's own and not the stop in force
    (``stop_levels``); the 00:10 UTC session decides on the closed bar. Display only."""
    out: dict[str, Any] = {}
    for sym, ev in evals.items():
        closes = datetime.fromisoformat(ev['data_through']).replace(tzinfo=timezone.utc) + timedelta(days=1)
        out[sym] = {**ev, 'complete': asof >= closes}
    return out


def stop_levels(journal: dict) -> dict[str, dict]:
    """Stop level in force per sleeve and coin, for the terminal."""
    out: dict[str, dict] = {}
    for name, coins in journal.get('exits', {}).items():
        rule = exits.rule_for(name)
        if not rule:
            continue
        for sym, st in coins.items():
            pos = exits.Position(st['entry_price'], st['entry_date'], st['entry_atr'], st['running_high'])
            stop, tp = exits.levels(rule, pos, st.get('atr') or st['entry_atr'])
            out.setdefault(name, {})[sym] = {'stop': stop, 'take_profit': tp, 'entry': st['entry_price'], 'blocked': st.get('blocked', False),
                                             'rule': f"{'trailing ' if rule.trailing else ''}{rule.k:g}×ATR stop, checked "
                                                     f"{'every minute' if rule.trigger == 'intraday' else 'at the daily close'}"}
    return out


STOP_ID_MAX = 128  # characters: Alpaca's limit on a client_order_id


def stop_client_id(now: datetime, name: str, sym: str) -> str:
    """A minute stop's client id, ``lab-stop-{YYYYmmddTHHMMZ}-{sleeve}-{SYM}`` with the full sleeve name (critique round 4,
    rank 21). The id sent before, ``lab-stop-{YYYYmmddHHMM}-{sleeve[:12]}-{SYM}``, cut the name to 12 characters, so
    crypto-trend's and crypto-trend-basket's were the same. The ``T…Z`` stamp tells ``lab.accounting.ledger._stop_sleeve`` which form
    it reads; the stamp is the minute in UTC, as the ledger reads both forms. An id over ``STOP_ID_MAX`` (a sleeve name of
    about 95 characters) falls back to the 12-character form, so Alpaca never refuses a stop for its id."""
    t, sym = now.astimezone(timezone.utc) if now.tzinfo else now, sym.replace('/', '')
    cid = f'lab-stop-{t:%Y%m%dT%H%MZ}-{name}-{sym}'
    return cid if len(cid) <= STOP_ID_MAX else f'lab-stop-{t:%Y%m%d%H%M}-{name[:12]}-{sym}'


def check_intraday_stops(api: live.Alpaca, journal: dict, now: datetime, execute: bool) -> list[dict]:
    """Every minute: sell a sleeve's share of any coin whose last trade is at or below its stop."""
    watch = [(name, sym, st, rule) for name, coins in journal.get('exits', {}).items()
             if (rule := exits.rule_for(name)) and rule.trigger == 'intraday' and name in journal.get('sleeves', {})
             for sym, st in coins.items() if not st.get('blocked')]  # a killed/retired sleeve holds nothing to stop
    # #856, #3540: every stop sell sent (a stale-mark limit, a fresh-mark market order, a failed send: #2183 (b)) is followed
    # until it fills or its unfilled rest is re-sent as market (_follow_stop_limits)
    pending = [(name, sym, st) for name, coins in journal.get('exits', {}).items() for sym, st in coins.items()
               if st.get('blocked') and isinstance(st.get('exit_order'), dict)]
    if not watch and not pending:
        return []
    symbols = sorted({sym for _, sym, _, _ in watch} | {sym for _, sym, _ in pending})
    trades = api._call(f"{live.DATA_API}/v1beta3/crypto/us/latest/trades?symbols={','.join(symbols)}").get('trades', {})
    rows, snapshot = live._read_positions(api)
    held = {live._crypto_symbol(p['symbol']): float(p['qty']) for p in rows if p.get('asset_class') == 'crypto'}
    rows_by = {live._crypto_symbol(p['symbol']): p for p in rows if p.get('asset_class') == 'crypto'}  # the strings, for sell_qty
    fired, resent = [], []
    stale = live.stale_quotes(api, [sym for _, sym, _, _ in watch], now, trades=trades)  # the marks the stops fire on
    try:  # #2330: a raise on a later record (a guard, a send) still saves the stops fired before it
        for name, sym, st, rule in watch:
            price = (trades.get(sym) or {}).get('p')
            if not price:
                continue
            pos = exits.Position(st['entry_price'], st['entry_date'], st['entry_atr'], st['running_high'])
            decision = exits.evaluate(rule, pos, st.get('atr') or st['entry_atr'], float(price))
            if not decision.exit:
                continue
            sleeve = journal['sleeves'].get(name, {})
            mark, notional = sleeve.get('marks', {}).get(sym), sleeve.get('notional', {}).get(sym, 0.0)
            qty = min(held.get(sym, 0.0), notional / mark if mark else 0.0)
            order = {'symbol': sym, 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': live.sell_qty(qty, rows_by.get(sym)),
                     'client_order_id': live.stop_client_id(now, name, sym)}
            terms = live.stale_sell_terms([sym], now, stale).get(sym)  # #856: a stop on a stale mark is a marketable limit
            if terms:
                order['type'] = terms['type']
                if terms['type'] == 'limit':
                    order['limit_price'] = terms['limit_price']
            if execute and qty > 0:
                capture = {'path': 'intraday_stop',  # the split record only (fill_splits.jsonl); never read to size or send
                           'inputs': {'method': 'fixed', 'kind': 'crypto', 'symbol': sym, 'side': 'sell', 'sleeve': name,
                                      'reason': 'intraday stop: the stopped sleeve owns the whole order'},
                           'planner': live._planner_capture(snapshot, rows=rows, match=lambda p, s=sym: (
                               p.get('asset_class') == 'crypto' and live._crypto_symbol(p['symbol']) == s),
                               Q=held.get(sym, 0.0), sleeve_notional=notional, sleeve_mark=mark, qty=qty, last_trade=price,
                               price_source='latest_trade')}
                live._send(api, journal, order, 'crypto', now.isoformat(), {name: 1.0}, price=float(price), capture=capture,
                      ctx=live._checks_ctx(execute, None, None, journal, path='stop'))
                # #2337: recorded only once _send returned, so a raise before it leaves no unsent order for
                # _follow_stop_limits to read as not_found and sell again as market. #3540: a market stop too, so one that
                # stays open or is cancelled is re-sent within STALE_ORDER, not at the next daily session.
                st['exit_order'] = {'client_order_id': order['client_order_id'], 'type': order['type'], 'at': now.isoformat(),
                                    'qty': order['qty'], **({'limit_price': order['limit_price']} if 'limit_price' in order else {})}
                if (failed := _stop_failed(order)):  # #2183 (b): followed by its client id until a stop sell is at the broker
                    st['exit_order']['failed'] = failed
                    log.error('stop %s not sent (%s); re-sent next minute unless the broker has it', order['client_order_id'], failed)
            st.update(blocked=True, blocked_at=now.isoformat(), reason=f'last trade {float(price):.6g} at or below stop {decision.stop:.6g}')
            if mark and notional:  # the forward NAV books the stopped leg's move from its mark to the stop
                sleeve['realized_pnl'] = float(sleeve.get('realized_pnl') or 0.0) + notional * (float(price) / mark - 1)
            sleeve.get('notional', {}).pop(sym, None)
            fired.append({'sleeve': name, 'symbol': sym, 'price': float(price), 'stop': decision.stop, 'qty': qty, 'order': order,
                          **({'stale_mark': terms['text']} if terms else {}),
                          **({'failed': st['exit_order']['failed']} if (st.get('exit_order') or {}).get('failed') else {})})
        resent = _follow_stop_limits(api, journal, now, execute, pending, trades, held, rows, rows_by, snapshot)
        if fired and execute:
            live._trace(journal, lambda: decision_trace.stop_records(fired=fired, at=now.isoformat(), journal=journal, held=held, sent=True,
                                                                trades=trades), [f['order'] for f in fired], now.isoformat())
    finally:
        if (fired or resent) and execute:
            live._save(journal)
    return fired + resent


def _stop_failed(order: dict) -> str | None:
    """Why a stop sell did not reach the broker (its request raised, or a guard withheld it), else None."""
    if live._submitted(order) and not live._raised(order):
        return None
    return str(order.get('error') or order.get('result') or 'not sent')[:live.ERROR_MAX]


def _follow_stop_limits(api: live.Alpaca, journal: dict, now: datetime, execute: bool, pending: list, trades: dict, held: dict,
                        rows: list, rows_by: dict, snapshot) -> list[dict]:
    """#856, #3540: each stop sell sent (``exits[sleeve][coin]['exit_order']``: a stale-mark limit, a market stop, a failed
    send), looked up by its client id. Filled: the record is dropped. Still open after ``STALE_ORDER``: cancelled (``cancel_stale`` normally did
    this already in the same run); the next minute re-sends. Cancelled, expired, rejected or unknown to the broker (a
    submission that raised: Alpaca's 404, or an order missing from a venue's recent lists for STALE_ORDER since the
    first miss, ``missing_since``): the rest of the quantity, at most what the account holds, goes out as a market
    order with a fresh stop client id, so a stop exit waits at most one STALE_ORDER window. A read that fails waits for
    the next minute. Returns the market re-sends (``{sleeve, symbol, qty, order, fallback}``); never sends while the limit may
    still be live. Every change to a record (a first miss, a miss cleared, a record dropped) is saved at once when
    executing: ``run`` reloads ``state.json`` every minute, so an unsaved change would come back (#2263)."""
    out, dirty = [], False
    try:  # #2330: a raise on a later record (a guard, a send) still saves the changes made before it
        for name, sym, st in pending:
            rec = st['exit_order']
            try:
                o = api.get('/v2/orders:by_client_order_id?client_order_id=' + urllib.parse.quote(rec['client_order_id']))
                # #2263: None is an order not in a broker_shape venue's recent lists. A fill can lag them (place_idempotent),
                # so one miss never sends: still missing STALE_ORDER after the first miss (kept in state.json), it reads
                # as Alpaca's 404.
                if o is None:
                    missing = live._age(now, rec.get('missing_since'))
                    if missing is None:
                        if execute:
                            rec['missing_since'] = now.isoformat()
                            dirty = True
                        log.warning('stop %s not in the venue\'s order lists; re-sent only if still missing after %s',
                                    rec['client_order_id'], live._age_text(live.STALE_ORDER))
                        continue
                    if missing < live.STALE_ORDER:
                        continue
                    o, status = {}, 'not_found'
                else:
                    if rec.pop('missing_since', None) is not None:  # seen again: the wait restarts on the next miss
                        dirty = True
                    status = str(o.get('status') or 'unknown')
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    continue
                o, status = {}, 'not_found'
            except Exception:
                continue
            if status == 'filled':
                st.pop('exit_order', None)
                dirty = True
                continue
            if status not in live.STOP_UNFILLED:  # open (new, partially_filled, pending_cancel, ...): wait, cancelling once it is stale
                order_age = live._age(now, rec.get('at'))
                if execute and o.get('id') and order_age is not None and order_age >= live.STALE_ORDER:
                    try:
                        api.cancel(o['id'])
                    except Exception:
                        log.exception('stop limit %s not cancelled', rec['client_order_id'])
                continue
            qty = min(max((live._num(rec.get('qty')) or 0.0) - (live._num(o.get('filled_qty')) or 0.0), 0.0), held.get(sym, 0.0))
            if qty <= 0:
                st.pop('exit_order', None)
                dirty = True
                continue
            order = {'symbol': sym, 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': live.sell_qty(qty, rows_by.get(sym)),
                     'client_order_id': live.stop_client_id(now, name, sym)}
            price = (trades.get(sym) or {}).get('p')
            if execute:
                capture = {'path': 'intraday_stop',  # the split record only (fill_splits.jsonl); never read to size or send
                           'inputs': {'method': 'fixed', 'kind': 'crypto', 'symbol': sym, 'side': 'sell', 'sleeve': name,
                                      'reason': f"intraday stop: the stale-mark limit {rec['client_order_id']} was {status}; "
                                                'the rest goes as market'},
                           'planner': live._planner_capture(snapshot, rows=rows, match=lambda p, s=sym: (
                               p.get('asset_class') == 'crypto' and live._crypto_symbol(p['symbol']) == s),
                               Q=held.get(sym, 0.0), qty=qty, last_trade=price, price_source='latest_trade')}
                live._send(api, journal, order, 'crypto', now.isoformat(), {name: 1.0}, price=live._num(price), capture=capture,
                      ctx=live._checks_ctx(execute, None, None, journal, path='stop'))
                st['exit_order'] = {'client_order_id': order['client_order_id'], 'type': 'market', 'at': now.isoformat(),
                                    'qty': order['qty'], 'after': rec['client_order_id'], 'after_status': status}
                if (failed := _stop_failed(order)):  # followed again next minute, never dropped
                    st['exit_order']['failed'] = failed
                    log.error('stop %s not sent (%s); re-sent next minute unless the broker has it', order['client_order_id'], failed)
            out.append({'sleeve': name, 'symbol': sym, 'qty': qty, 'order': order,
                        'fallback': f"{'stale-mark stop limit' if rec.get('type') == 'limit' and not rec.get('failed') else 'stop'} "
                                    f"{rec['client_order_id']} {status}: market for the rest",
                        **({'failed': st['exit_order']['failed']} if execute and st['exit_order'].get('failed') else {})})
    finally:
        if (dirty or out) and execute:  # a re-send before the raise too: check_intraday_stops never reaches its save
            live._save(journal)
    return out


from lab.trading import live  # noqa: E402 - bottom import, see the split plan
