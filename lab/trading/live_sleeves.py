"""The treasury sweep, the owned-book sleeves (tokenized gap, ai-ratings: fill book, kill, stops) and their targets:
moved out of lab/trading/live.py (the split plan, #2491). lab/trading/live.py binds every
name here back."""
from __future__ import annotations

from datetime import datetime
from lab.accounting import fill_nav
from lab.data import loaders as data
from lab.research import registry
from lab.trading import safety
from typing import Any
import copy
import logging
import math
import os
import pandas as pd
import re

log = logging.getLogger('lab.trading.live')


RATINGS_MAX_NAME_SHARE = 0.10  # of the sleeve per name, at equal risk (inverse RATINGS_VOL_DAYS volatility)


def treasury_on() -> bool:
    return os.environ.get('TREASURY_SWEEP_FORCE') == '1'


def _free_cash(account: dict, rows: list) -> float | None:
    """The account's cash less its short positions' market value (Alpaca's ``cash`` includes short proceeds); None when
    the account read carries no cash."""
    try:
        cash = float(account['cash'])
    except (KeyError, TypeError, ValueError):
        return None
    shorts = sum(min(0.0, float(p.get('market_value') or 0)) for p in rows if p.get('asset_class', 'us_equity') == 'us_equity')
    return cash + shorts


def treasury_shares(journal: dict, sleeves: list[registry.Experiment], equity: float, price: float,
                    held: float | None = None, cash: float | None = None) -> tuple[int, dict]:
    """``(shares, why)``: the BIL target that holds what the other sleeves leave idle. Idle is equity less the reserve
    (``TREASURY_BUFFER``, the crypto sleeves' capital and the AI budget) less every other equity sleeve's long target at
    its own marks; short proceeds are not counted. With ``cash`` (``_free_cash``) it is also at most the account's free
    cash less the buffer plus the treasury's own BIL, so unmanaged positions or short margin are never swept. A change
    under ``MIN_TRADE_FRACTION`` of equity keeps the previous target, as the sleeves skip tiny rebalances. The account's
    netted BIL order (``held``: the BIL position, against every sleeve's BIL target) stays within ``TREASURY_STEP`` of
    the per-order ceiling, so it is never withheld; a bigger change is reached over several sessions. With
    ``TREASURY_SWEEP`` off the target is zero, reached the same way."""
    crypto = sum(equity * e.allocation for e in sleeves  # ADR 0010: only crypto that trades from Alpaca cash
                 if live.is_crypto(e) and not live.sleeve_pause(e.name, 'alpaca')) if live.CRYPTO_VENUE == 'alpaca' else 0.0
    reserve = equity * live.TREASURY_BUFFER + crypto + equity * live.AI_ALLOCATION
    long_usd, others = 0.0, 0
    for name, sl in journal['sleeves'].items():
        if name in (live.TREASURY, live.AI_SLEEVE) or not isinstance(sl, dict):
            continue
        for sym, q in (sl.get('shares') or {}).items():
            px = (sl.get('marks') or {}).get(sym) or live._mark_of(journal, sym)
            if q > 0 and px:
                long_usd += q * float(px)
        others += int((sl.get('shares') or {}).get(live.TREASURY_SYMBOL, 0))
    old = int(((journal['sleeves'].get(live.TREASURY) or {}).get('shares') or {}).get(live.TREASURY_SYMBOL, 0))
    idle = max(0.0, equity - reserve - long_usd)
    why = {'equity': equity, 'reserve': reserve, 'crypto_reserve': crypto, 'long_usd': long_usd, 'idle': idle,
           'price': price, 'switch': treasury_on()}
    if cash is not None:
        why['free_cash'] = free = max(0.0, cash - equity * live.TREASURY_BUFFER + old * price)
        idle = min(idle, free)
    shares = int(idle // price) if price > 0 and treasury_on() else 0
    why['target'] = shares
    if shares and old and abs(shares - old) * price < live.MIN_TRADE_FRACTION * equity:
        return old, {**why, 'kept': old}
    ceiling = live.order_ceiling()
    if ceiling and price > 0:
        step = int(ceiling * live.TREASURY_STEP // price)
        base = (old + others) if held is None else int(held)  # the account's BIL before this session's order
        lo, hi = max(0, base - others - step), max(0, base - others + step)
        if not lo <= shares <= hi:
            return min(max(shares, lo), hi), {**why, 'step': step}
    return shares, why


def refresh_treasury(journal: dict, sleeves: list[registry.Experiment], equity: float, day: str, now: datetime,
                     held: float | None = None, cash: float | None = None) -> dict:
    """Set the treasury sleeve's BIL target for this open session (``treasury_shares``) on the last completed close.
    A stale or missing bar keeps the previous target."""
    close = data.panel([live.TREASURY_SYMBOL], refresh=True)['close'][live.TREASURY_SYMBOL].loc[:pd.Timestamp(day) - pd.Timedelta(days=1)].dropna()
    if close.empty:
        return {'skipped': 'no_price'}
    price = float(close.iloc[-1])
    shares, why = treasury_shares(journal, sleeves, equity, price, held=held, cash=cash)
    if not shares and not treasury_on():
        journal['sleeves'].pop(live.TREASURY, None)  # wound down: the sleeve leaves the journal
        return {**why, 'symbol': live.TREASURY_SYMBOL, 'data_through': str(close.index[-1].date())}
    journal['sleeves'][live.TREASURY] = {'shares': {live.TREASURY_SYMBOL: shares} if shares else {}, 'tier': 'treasury',
                                    'capital': shares * price, 'updated': now.isoformat(),
                                    'marks': {live.TREASURY_SYMBOL: price}, 'goal': why['target']}
    return {**why, 'symbol': live.TREASURY_SYMBOL, 'data_through': str(close.index[-1].date())}


def _tokenized_gap_held(journal: dict) -> dict | None:
    return _book_held(journal, live.TOKENIZED_GAP_BOOK)


def _book_held(journal: dict, spec) -> dict | None:
    """Why an owned-book sleeve (``TOKENIZED_GAP_BOOK``, ``RATINGS_BOOK``) plans no target, or None. It has no registry
    experiment, so ``_paused`` and ``_killed`` never see it (#2400): an owner pause (``SLEEVE_PAUSES``) or a latched
    kill (``state.json['killed']``, written by ``value_sleeve_book`` when the sleeve's fill NAV breaks its
    ``SLEEVE_KILLS`` rule, cleared only by hand)."""
    if pause := live.SLEEVE_PAUSES.get(spec.name):
        return {'skipped': 'paused', **pause}
    if killed := (journal.get('killed') or {}).get(spec.name):
        return {'skipped': 'killed', **killed}
    streak = int((journal.get(spec.state) or {}).get('unavailable_streak') or 0)
    if streak >= spec.hold:
        return {'skipped': 'book_unavailable', 'sessions': streak,
                'reason': f'the sleeve book was unavailable {streak} open sessions in a row, so its kill could not be '
                          'checked: held flat, not latched, until a valuation succeeds'}
    return None


def _entry_session(cid: str) -> str:
    """The run that sent an order, from its client order id: ``open`` or ``close`` (``lab-<day>-<session>-<sym>``),
    ``reconcile`` (``lab-rec-...``), else ``other``."""
    if cid.startswith('lab-rec-'):
        return 'reconcile'
    m = re.match(r'lab-\d{4}-\d{2}-\d{2}-(open|close)-', cid)
    return m.group(1) if m else 'other'


def _book_fills(state: dict, trades: list[dict], signal_at: str | None, count_realized: bool) -> None:
    """Apply the sleeve's fills (the fill book's ``trades``, oldest first) to its positions at average cost: a fill on
    the held side (or from flat) adds at its price; one on the other side realizes ``qty x (price - entry)`` on the
    shares it closes, and any rest opens the other side at the fill price. Fees are realized. ``count_realized``
    False: the fills before the series started set the entries but not the realized P&L."""
    positions = state.setdefault('positions', {})
    for t in trades:
        sym, q, px = t['symbol'], float(t['qty']), float(t['price'])
        realized = -float(t.get('fee') or 0.0)
        p = positions.get(sym)
        fresh = False
        if p and p.get('entry_price') is not None and p['qty'] * q < 0:
            closed = math.copysign(min(abs(q), abs(p['qty'])), p['qty'])
            realized += closed * (px - p['entry_price'])
            rest = p['qty'] + q
            if abs(rest) < 1e-9:
                positions.pop(sym)
            elif rest * p['qty'] > 0:
                p['qty'] = rest
            else:  # through flat: the rest opens the other side
                positions[sym], fresh = {'qty': rest, 'entry_price': px}, True
        elif p and p.get('entry_price') is not None:
            p['entry_price'] = (p['qty'] * p['entry_price'] + q * px) / (p['qty'] + q)
            p['qty'] += q
        else:
            positions[sym], fresh = {'qty': q, 'entry_price': px}, True
        if fresh:  # where the entry came from (#2353 AC 2)
            positions[sym].update(entry_order=t.get('order'), entry_session=_entry_session(str(t.get('order') or '')),
                                  entry_filled_at=t.get('filled_at'), signal_at=signal_at)
        if count_realized:
            state['realized_usd'] = round(float(state.get('realized_usd') or 0.0) + realized, 6)


def _book_summary(state: dict) -> dict:
    """The session report's copy of an owned book's ``journal[spec.state]`` (positions and marks stay in the journal)."""
    return {k: state.get(k) for k in ('status', 'reason', 'nav', 'peak', 'drawdown', 'realized_usd', 'unrealized_usd',
                                      'killed', 'unavailable_streak', 'as_of')}


def _guarded_tokenized_gap_book(api, journal: dict, equity: float, now: datetime, run_id: str,
                                recon: dict | None, positions: dict | None) -> dict:
    return _guarded_book(api, journal, live.TOKENIZED_GAP_BOOK, equity, now, run_id, recon, positions)


def _guarded_book(api, journal: dict, spec, equity: float, now: datetime, run_id: str,
                  recon: dict | None, positions: dict | None) -> dict:
    """``value_sleeve_book``; a valuation that raises is an unavailable one: it counts toward the book's ``hold``
    (risk review of #2647), so a book that keeps failing holds the sleeve flat."""
    try:
        return value_sleeve_book(api, journal, spec, equity, now, run_id, recon, positions)
    except Exception as e:
        log.exception('%s book: valuation failed; counted as unavailable', spec.name)
        state = journal.setdefault(spec.state, {})
        state.update(as_of=now.isoformat(), status='unavailable', reason=f'valuation failed ({type(e).__name__}: {e})'[:160],
                     unavailable_streak=int(state.get('unavailable_streak') or 0) + 1)
        return _book_summary(state)


def value_tokenized_gap_book(api, journal: dict, equity: float, now: datetime, run_id: str,
                             recon: dict | None, positions: dict | None) -> dict:
    return value_sleeve_book(api, journal, live.TOKENIZED_GAP_BOOK, equity, now, run_id, recon, positions)


def value_sleeve_book(api, journal: dict, spec, equity: float, now: datetime, run_id: str,
                      recon: dict | None, positions: dict | None) -> dict:
    """Value an owned-book sleeve's own fill book and check its kill rule (#2405; ``spec`` is ``TOKENIZED_GAP_BOOK``
    or ``RATINGS_BOOK``); called once per open session, before the sleeve plans.

    The book is the sleeve's share of the bot's fills (``fill_nav.split``), valued by ``fill_nav.value`` on capital
    ``spec.allocation`` x equity at the latest Alpaca trade of every held or traded name. An unreconciled
    order, a missing mark or a book claiming more than the account holds makes the valuation ``unavailable``: the NAV
    does not move, the P&L waits in the book and the kill is not checked. ``journal[spec.state]`` keeps the
    positions (average-cost entry from the sleeve's fills, the filling order, ``entry_session``, ``entry_filled_at``,
    ``signal_at``; a holding without a booked fill has ``entry_price`` None), realized and unrealized USD, the NAV, its
    peak and ``as_of``. A drawdown from the peak at or past the sleeve's ``SLEEVE_KILLS`` rule latches
    ``journal['killed'][spec.name]``; ``_book_held`` then holds the sleeve flat, and only a person clears it (a
    recovery does not re-arm it). ``spec.hold`` unavailable valuations in a row hold the sleeve flat without latching
    (``_book_held``) until one succeeds: a kill never goes unchecked."""
    at, name = now.isoformat(), spec.name
    state = journal.setdefault(spec.state, {})
    killed = name in (journal.get('killed') or {})
    book = ((journal.get('fill_book') or {}).get('sleeves') or {}).get(name)
    if book is None:  # no fill of the sleeve yet (or flat after a kill): nothing to value, no record written
        state.update(as_of=at, status='no_book', reason='no fill of the sleeve on the fill book', nav=None, peak=None,
                     drawdown=None, positions={}, unrealized_usd=None, unavailable_streak=0,
                     killed=(journal.get('killed') or {}).get(name))
        return _book_summary(state)
    trades = [dict(t) for t in book.get('trades') or []]
    was_valued = bool(book.get('valued'))
    syms = sorted(set(book.get('qty') or {}) | {t['symbol'] for t in trades} | set(state.get('positions') or {}))
    marks, mark_error = {}, None
    if syms:
        try:
            snaps = api.snapshots(syms) or {}
            marks = {s: float(p) for s in syms if (p := ((snaps.get(s) or {}).get('latestTrade') or {}).get('p'))}
        except Exception as e:
            mark_error = f'marks unreadable ({type(e).__name__})'
    recon = dict(recon or {})
    if '*' in recon:
        recon[name] = recon['*']
    if mark_error:
        recon[name] = '; '.join(filter(None, [recon.get(name), mark_error]))
    capital = equity * spec.allocation
    # The fills are booked on a copy first, so a failure here leaves them in the fill book for the next valuation.
    booked = copy.deepcopy(state)
    live._book_fills(booked, trades, (journal['sleeves'].get(name) or {}).get('signal_at'), was_valued)
    out = fill_nav.value(journal, spec, 'shares', pd.Series(marks, dtype=float), capital, run_id, at,
                         None, None, recon, positions, None, killed, 'open') or {}  # None only without a book
    after = ((journal.get('fill_book') or {}).get('sleeves') or {}).get(name)
    if trades and not (after or {}).get('trades'):  # the valuation took these fills: keep them booked, once
        state['positions'], state['realized_usd'] = booked.get('positions', {}), booked.get('realized_usd', 0.0)
    held = (after or {}).get('qty') or {}
    pos = state.setdefault('positions', {})
    for sym in [s for s in pos if s not in held]:
        pos.pop(sym)
    for sym, q in held.items():
        p = pos.setdefault(sym, {'entry_price': None,
                                 'entry_status': 'unavailable: held before the sleeve booked a fill for it'})
        p['qty'] = q
    status = out.get('fill_status', 'unavailable')
    nav = out.get('fill_nav')
    peak = (after or {}).get('peak') if nav is not None else None
    unpriced = [s for s, p in pos.items() if p.get('entry_price') is None or s not in marks]
    state.update(
        as_of=at, status=status, reason=out.get('fill_reason'), capital=round(capital, 2),
        nav=nav, peak=peak, drawdown=(nav / peak - 1) if nav is not None and peak else None,
        inception=out.get('fill_inception'), marks={s: marks[s] for s in pos if s in marks},
        realized_usd=state.get('realized_usd', 0.0),
        unrealized_usd=None if unpriced else round(sum(p['qty'] * (marks[s] - p['entry_price']) for s, p in pos.items()), 6))
    rule = live.kill_rule(spec)
    if not killed and rule and nav is not None and peak and nav / peak - 1 <= rule['kill_drawdown'] + 1e-12:
        journal.setdefault('killed', {})[name] = {'at': at, 'nav': nav, 'peak': peak, 'drawdown': nav / peak - 1, **rule}
    state['killed'] = (journal.get('killed') or {}).get(name)
    state['unavailable_streak'] = int(state.get('unavailable_streak') or 0) + 1 if status == 'unavailable' else 0
    return _book_summary(state)


def _stop_level(side: str, basis: float, stop: float) -> float:
    return basis * (1 - stop) if side == 'long' else basis * (1 + stop)


def tokenized_gap_holdings(journal: dict) -> dict[str, dict]:
    return sleeve_holdings(journal, live.TOKENIZED_GAP_BOOK)


def sleeve_holdings(journal: dict, spec) -> dict[str, dict]:
    """An owned-book sleeve's held positions ``{symbol: {qty (signed shares), entry_price, ...}}``: its booked book
    (``journal[spec.state]['positions']``) plus the fill book's trades not yet valued, applied on a copy
    (``_book_fills``). Read by the stops below."""
    state = journal.get(spec.state) or {}
    projected: dict = {'positions': copy.deepcopy(state.get('positions') or {})}
    book = ((journal.get('fill_book') or {}).get('sleeves') or {}).get(spec.name) or {}
    live._book_fills(projected, [dict(t) for t in book.get('trades') or []], None, False)
    return {s: p for s, p in projected['positions'].items() if abs(float(p.get('qty') or 0)) >= 1e-9}


def check_tokenized_gap_stops(api, journal: dict, now: datetime) -> dict:
    return check_sleeve_stops(api, journal, live.TOKENIZED_GAP_BOOK, now)


def check_sleeve_stops(api, journal: dict, spec, now: datetime) -> dict:
    """An owned-book sleeve's stops (``spec``: ``TOKENIZED_GAP_BOOK``, #2405, Q2 answered by the risk officer on PR
    #2657; ``RATINGS_BOOK``, ADR 0038), checked on every reconcile pass before the targets are netted.

    The sleeve's positions are its booked book (``journal[spec.state]['positions']``) plus the fill book's trades
    not yet valued, applied on a copy (``_book_fills``), so an entry filled at today's open has a stop today. Each held
    name keeps ``journal[spec.state]['stops'][symbol]``: its side and a stop ``spec.stop`` adverse from
    the sleeve's average entry fill (``stop_basis`` ``entry_fill``), or, for a holding with no booked entry fill, from
    the plan's mark for it (``plan_mark``: the stop only, never an entry or P&L). Without either the name is
    ``unprotected``, said on every pass. A later fill re-bases the level only when that tightens it; a partial
    reduction keeps it; flat or through zero ends the record, and the new side gets its own.

    A latest trade at or through the level, printed at or after the entry fill, marks the stop ``exiting`` (the trigger
    trade, its time and the pass) and drops the name from the sleeve's target, so the reconciler sends a market day
    order toward the other sleeves' net, never across zero, with fresh attempts. An ``exiting`` stop keeps the name off
    the target on every pass and across the day's end until the account no longer holds the sleeve's shares; the
    reconciler re-sends an exit that was cancelled, expired or rejected. Only a newer open-session signal that targets
    the name again (``signal_at`` after the trigger) starts a fresh record. Unreadable marks fire nothing (``error``).
    Returns the report block; ``fired`` lists this pass's exits."""
    at = now.isoformat()
    if safety.staging():
        return safety.skipped('live.check_sleeve_stops')
    state = journal.get(spec.state) or {}
    held = sleeve_holdings(journal, spec)
    if not held and not state.get('stops'):  # the sleeve holds nothing: no stop to keep, nothing written
        return {'as_of': at, 'fired': [], 'unprotected': [], 'stops': {}}
    stops = journal.setdefault(spec.state, state).setdefault('stops', {})
    for sym in [s for s in stops if s not in held]:
        stops.pop(sym)
    sleeve = journal['sleeves'].get(spec.name) or {}
    signal_at, plan_marks = sleeve.get('signal_at'), sleeve.get('marks') or {}
    out: dict[str, Any] = {'as_of': at, 'fired': [], 'unprotected': []}
    for sym, p in held.items():
        side = 'long' if p['qty'] > 0 else 'short'
        if p.get('entry_price') is not None:
            basis, kind, since = float(p['entry_price']), 'entry_fill', p.get('entry_filled_at')
        elif plan_marks.get(sym):
            basis, kind, since = float(plan_marks[sym]), 'plan_mark', sleeve.get('updated')
        else:
            stops.pop(sym, None)
            out['unprotected'].append(sym)
            continue
        level = _stop_level(side, basis, spec.stop)
        st = stops.get(sym)
        if (st and st['status'] == 'exiting' and sym in (sleeve.get('shares') or {}) and signal_at
                and live._ts(signal_at) > live._ts(st['triggered_at'])):
            st = None  # a newer open-session signal targets the name again: a fresh record on what is held
        if not st or st['side'] != side:
            stops[sym] = {'side': side, 'qty': p['qty'], 'basis_price': basis, 'stop_basis': kind, 'stop': level,
                          'since': since, 'set_at': at, 'entry_order': p.get('entry_order'), 'status': 'armed'}
            continue
        st['qty'] = p['qty']
        if st['status'] == 'armed' and (level > st['stop'] if side == 'long' else level < st['stop']):
            st.update(basis_price=basis, stop_basis=kind, stop=level, since=since, rebased_at=at)
    armed = sorted(s for s, st in stops.items() if st['status'] == 'armed')
    trades: dict[str, dict] = {}
    if armed:
        try:
            snaps = api.snapshots(armed) or {}
            trades = {s: t for s in armed if (t := (snaps.get(s) or {}).get('latestTrade') or {}).get('p')}
        except Exception as e:
            out['error'] = f'marks unreadable ({type(e).__name__}: {e})'[:160]
    out['unpriced'] = [] if 'error' in out else [s for s in armed if s not in trades]
    out['before_entry'] = []
    for sym in armed:
        if sym not in trades:
            continue
        st, trade = stops[sym], trades[sym]
        px, px_at = float(trade['p']), trade.get('t')
        st.update(last_trade=px, last_trade_at=px_at, checked_at=at)
        if st.get('since') and (not px_at or live._ts(px_at) < live._ts(st['since'])):
            out['before_entry'].append(sym)  # a print from before the entry never fires its stop
            continue
        if (px <= st['stop']) if st['side'] == 'long' else (px >= st['stop']):
            st.update(status='exiting', trigger_price=px, trigger_trade_at=px_at, triggered_at=at)
            out['fired'].append({'symbol': sym, 'side': st['side'], 'qty': st['qty'], 'stop': st['stop'],
                                 'stop_basis': st['stop_basis'], 'basis_price': st['basis_price'], 'price': px,
                                 'trade_at': px_at})
    for sym, st in stops.items():  # an exiting stop keeps its name off the target: no buy-back before a newer signal
        if st['status'] == 'exiting':
            (sleeve.get('shares') or {}).pop(sym, None)
    out['stops'] = {s: {k: st.get(k) for k in ('side', 'stop_basis', 'basis_price', 'stop', 'status', 'last_trade',
                                               'last_trade_at', 'triggered_at')} for s, st in stops.items()}
    return out


def refresh_tokenized_gap_sleeve(api, journal: dict, equity: float, now: datetime,
                                 fence: dict | None = None, positions: dict | None = None) -> dict:
    """Turn 24/7 overnight tokenized gap signals into Alpaca paper opening orders.

    Reads overnight gap signals from Bybit/OKX tokenized spot markets (lab.scanners.tokenized.gap_signals).
    Gaps of at least the scanner's conviction floor generate target positions sized up to
    TOKENIZED_GAP_MAX_SYMBOL_ALLOCATION of equity, bounded by the per-order ceiling. Orders are market orders only:
    no stop or take-profit order is sent, and nothing flattens the sleeve at the close. Its positions are held until the
    next open session, which replaces the targets with that session's candidates (none: the targets go to zero, so
    the session sells them), unless a reconcile pass finds one through its stop first (``check_tokenized_gap_stops``).
    A pause or a latched kill holds the sleeve flat (``_tokenized_gap_held``).

    #2353 (owner approved 2026-11-13): the open session reads the gap the minute before the 09:30 bell
    (``gap_signals(pre_open=True)``), so it trades the overnight move although it runs at 10:00. A candidate whose side
    is against the account's held position (``positions``, signed shares) is skipped as ``flip_day``: Alpaca cannot
    flip in one order, so the new side would open at the close auction, which is not the open entry the strategy is.
    """
    if safety.staging():
        return safety.skipped('live.refresh_tokenized_gap_sleeve')
    held = _tokenized_gap_held(journal)
    if held:
        journal['sleeves'].pop(live.TOKENIZED_GAP_SLEEVE, None)
        return {**held, 'candidates': 0, 'shares': {}}
    from lab.scanners import tokenized
    try:
        sig = tokenized.gap_signals(now=now, pre_open=True)
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'[:160]}

    candidates = sig.get('execution_candidates') or []
    prev_sleeve = journal['sleeves'].get(live.TOKENIZED_GAP_SLEEVE) or {}
    prev_shares = prev_sleeve.get('shares') or {}
    why = {k: sig[k] for k in ('candidates_withheld', 'reference_skipped', 'signal_at') if sig.get(k)}
    flips = {}
    for cand in candidates:
        held_qty = (positions or {}).get(cand.get('symbol'), 0)
        if held_qty and (held_qty > 0) != (cand.get('side', 'buy') == 'buy'):
            flips[cand['symbol']] = (f"flip_day: holds {held_qty:g}, the gap says {cand.get('side')}; the new side "
                                     'would open at the close auction, not the open (#2353)')
    candidates = [c for c in candidates if c.get('symbol') not in flips]
    if flips:
        why['flip_day'] = flips

    if fence:
        return {'fenced': True, 'candidates': len(candidates), **why}

    if not candidates:
        if prev_shares:
            journal['sleeves'].pop(live.TOKENIZED_GAP_SLEEVE, None)
        return {'candidates': 0, 'shares': {}, 'summary': 'no_actionable_gaps', **why}

    ceiling = live.order_ceiling() or live.ORDER_CEILING_DEFAULT
    max_symbol_usd = min(equity * live.TOKENIZED_GAP_MAX_SYMBOL_ALLOCATION, ceiling)
    total_budget = equity * live.TOKENIZED_GAP_ALLOCATION

    target_shares: dict[str, int] = {}
    marks: dict[str, float] = {}
    planned_orders: list[dict] = []
    used_capital = 0.0

    for cand in candidates:
        sym = cand.get('symbol')
        side = cand.get('side', 'buy')
        mark = cand.get('mark_price', 0.0)
        gap_bp = cand.get('gap_bp', 0.0)
        if not sym or mark <= 0 or used_capital >= total_budget:
            continue

        alloc_usd = min(max_symbol_usd, total_budget - used_capital)
        qty = int(alloc_usd // mark)
        if qty <= 0:
            continue

        signed_qty = qty if side == 'buy' else -qty
        target_shares[sym] = signed_qty
        marks[sym] = float(mark)
        used_capital += qty * mark

        planned_orders.append({
            'symbol': sym,
            'side': side,
            'shares': signed_qty,
            'mark': mark,
            'gap_bp': gap_bp,
            'protection': live.TOKENIZED_GAP_PROTECTION,
            'stop_pct': live.TOKENIZED_GAP_STOP * 100,
            'conviction': cand.get('conviction', 'moderate'),
        })

    journal['sleeves'][live.TOKENIZED_GAP_SLEEVE] = {
        'shares': target_shares,
        'capital': round(used_capital, 2),
        'budget': round(total_budget, 2),  # TOKENIZED_GAP_ALLOCATION x equity: the mirror's weights divide by it (#2620)
        'updated': now.isoformat(),
        'marks': marks,
        'orders': planned_orders,
        'summary': sig.get('summary_line', ''),
        'signal_at': sig.get('signal_at'),  # the reading these targets came from; the book stamps its entries (#2353)
    }

    return {
        'candidates': len(candidates),
        'allocated_capital': round(used_capital, 2),
        'shares': target_shares,
        'orders': planned_orders,
        'summary': sig.get('summary_line', ''),
    }


def ratings_trade_on() -> bool:
    """``AI_RATINGS_TRADE=1``: the ratings sleeve plans targets (ADR 0038). Unset or any other value: it plans none, so
    the next open session sells what it held."""
    return os.environ.get(live.RATINGS_ENV) == '1'


def _stored_ratings() -> list[dict]:
    """The newest stored rating of each name (``lab.ratings.store.newest``), read from the desk database."""
    from lab.core import desk_db
    from lab.ratings import store
    con = desk_db.connect()
    try:
        return store.newest(con)
    finally:
        con.close()


def _ratings_universe() -> set[str]:
    from lab.ratings import universe
    return {r['symbol'] for r in universe.load()}


def ratings_weights(vol: dict[str, float], cap: float = RATINGS_MAX_NAME_SHARE) -> dict[str, float]:
    """Equal-risk weights (inverse volatility) of the sleeve, none above ``cap``: a capped name's excess goes to the
    uncapped names pro rata, and with fewer than ``1 / cap`` names the rest stays cash. Names without a positive
    volatility get no weight."""
    free = {s: 1 / v for s, v in vol.items() if v and v > 0}
    weights: dict[str, float] = {}
    while free:
        left = 1.0 - sum(weights.values())
        total = sum(free.values())
        over = [s for s, x in free.items() if left * x / total > cap + 1e-12]
        if not over:
            weights.update({s: left * x / total for s, x in free.items()})
            break
        for s in over:
            weights[s] = cap
            free.pop(s)
    return weights


def ratings_committed(journal: dict, rows: list, equity: float, sleeves: list) -> dict:
    """The free cash this session has already spoken for when the ratings sleeve is funded (#2764), in USD:
    ``buys``, every other equity sleeve's planned net buys (its share targets over what the account holds beyond the
    ratings sleeve's own shares, at the sleeve's marks; the treasury and AI sleeves excluded), ``ai``, the AI-ideas
    budget its open ideas do not use (none once its kill latched), and ``crypto``, the capital of the crypto sleeves
    that trade from Alpaca cash (as ``treasury_shares`` reserves it). ``total`` is their sum."""
    held: dict[str, float] = {}
    for p in rows:
        if p.get('asset_class', 'us_equity') == 'us_equity':
            held[p['symbol']] = held.get(p['symbol'], 0.0) + live._signed_qty(p)
    for s, q in ((journal['sleeves'].get(live.RATINGS_SLEEVE) or {}).get('shares') or {}).items():
        held[s] = held.get(s, 0.0) - float(q)  # what the ratings sleeve holds is its own, not another sleeve's
    want: dict[str, float] = {}
    px: dict[str, float] = {}
    for name, sl in journal['sleeves'].items():
        if name in (live.RATINGS_SLEEVE, live.TREASURY, live.AI_SLEEVE) or not isinstance(sl, dict) or sl.get('kind') == 'crypto':
            continue
        for s, q in (sl.get('shares') or {}).items():
            mark = (sl.get('marks') or {}).get(s) or live._mark_of(journal, s)
            if q and q > 0 and mark:
                want[s] = want.get(s, 0.0) + float(q)
                px.setdefault(s, float(mark))
    buys = sum(max(0.0, q - max(0.0, held.get(s, 0.0))) * px[s] for s, q in want.items())
    book = journal.get('ai_ideas') or {}
    ai_used = sum(float(i.get('entry_price') or i.get('quote_price') or 0) * float(i.get('shares') or 0)
                  for i in (book.get('ideas') or {}).values() if i.get('status') in ('open', 'exiting'))
    ai = 0.0 if book.get('killed') else max(0.0, equity * live.AI_ALLOCATION - ai_used)
    crypto = sum(equity * e.allocation for e in sleeves
                 if live.is_crypto(e) and not live.sleeve_pause(e.name, 'alpaca')) if live.CRYPTO_VENUE == 'alpaca' else 0.0
    return {'buys': round(buys, 2), 'ai': round(ai, 2), 'crypto': round(crypto, 2), 'total': round(buys + ai + crypto, 2)}


def _rating_age_days(r: dict, now: datetime) -> float:
    return (now - live._ts(r['at'])).total_seconds() / 86400


def ratings_exits(old, newest: dict[str, dict], names: set[str], now: datetime) -> dict[str, str]:
    """Why each name the ratings sleeve holds (``old``) is sold at this open session, symbol -> the reason: it left the
    universe, it has no rating, its rating was cut from OW, or its newest rating is older than
    ``RATINGS_STALE_EXIT_DAYS``. A held name with none of these is absent. Pure: ``refresh_ratings_sleeve`` and the
    stock lookup (``lab.desk.lookup``) both read it, so the reason the desk shows is the trader's own."""
    exits = {}
    for s in old:
        r = newest.get(s)
        why = ('left the universe' if s not in names else 'no rating' if r is None
               else f"cut to {r['rating']}" if r['rating'] != 'OW'
               else f'rating {_rating_age_days(r, now):.0f} days old: sold past {live.RATINGS_STALE_EXIT_DAYS}'
               if _rating_age_days(r, now) > live.RATINGS_STALE_EXIT_DAYS else None)
        if why:
            exits[s] = why
    return exits


def ratings_selection(newest: dict[str, dict], names: set[str], stopped: dict[str, str], keep, now: datetime) -> dict:
    """The weekly rebalance's candidates (ADR 0038), pure: every universe Overweight in ``newest`` either ``ranked``
    (by conviction, then the newest rating, then symbol) or ``held_back`` with its reason (its stop sold it and no
    rating since, or a rating older than ``RATINGS_MAX_AGE_DAYS`` on a name not in ``keep``). ``chosen`` is the first
    ``RATINGS_TOP_N`` of ``ranked``, ``beyond_top`` how many ranked names it leaves out, and ``stopped`` the stop
    holds still in force (a rating made after the stop clears one). ``refresh_ratings_sleeve`` sizes ``chosen``; the
    stock lookup (``lab.desk.lookup``) words the same result for one name."""
    stopped = {s: t for s, t in stopped.items()
               if not (newest.get(s) and live._ts(newest[s]['at']) > live._ts(t))}  # a newer rating clears the stop's hold
    held_back = {}
    cands = []
    for s, r in newest.items():
        if r['rating'] != 'OW' or s not in names:
            continue
        age = _rating_age_days(r, now)
        if s in stopped:
            held_back[s] = 'its stop sold it: waits for a rating made after the stop'
        elif age > live.RATINGS_MAX_AGE_DAYS and s not in keep:
            held_back[s] = f'rating {age:.0f} days old: opens nothing past {live.RATINGS_MAX_AGE_DAYS}'
        else:
            cands.append(r)
    cands.sort(key=lambda r: (-float(r['conviction']), -live._ts(r['at']).timestamp(), r['symbol']))
    ranked = [r['symbol'] for r in cands]
    return {'ranked': ranked, 'chosen': ranked[:live.RATINGS_TOP_N], 'held_back': held_back,
            'beyond_top': max(0, len(ranked) - live.RATINGS_TOP_N), 'stopped': stopped}


def refresh_ratings_sleeve(api, journal: dict, equity: float, now: datetime, day: str, previous_session,
                           fence: dict | None = None, cash: float | None = None, ratings: list[dict] | None = None,
                           universe: set[str] | None = None, committed: dict | None = None) -> dict:
    """The ratings sleeve's share targets for this open session (ADR 0038): the desk's own Overweights, long only.

    Reads the newest stored rating per name (``lab.ratings.store``; ``ratings`` in tests), stocks only, and the
    committed universe (``lab.ratings.universe``). Every open session a held name is dropped when its rating is cut to
    N or UW, when it has no rating or when it leaves the universe. The first open session of each ISO week rebalances:
    the top ``RATINGS_TOP_N`` Overweights by conviction (newest first, then symbol), each weighted at equal risk on its
    ``RATINGS_VOL_DAYS``-day volatility of completed closes and at most ``RATINGS_MAX_NAME_SHARE`` of the sleeve, on a
    budget of ``RATINGS_ALLOCATION`` x equity funded from free cash above ``TREASURY_BUFFER`` less what the session
    already committed (``committed``, ``ratings_committed``: the other sleeves' planned buys, the unused AI budget and
    Alpaca-funded crypto capital; with the cash unread, only what the sleeve holds). A held name whose newest
    rating is older than ``RATINGS_STALE_EXIT_DAYS`` is sold at the next open session. A name is at most the per-order ceiling. A rating older than ``RATINGS_MAX_AGE_DAYS``
    opens or adds nothing (a held name on it can only shrink); a name its stop sold (``check_ratings_stops``) re-enters
    only on a rating made after the stop; a name without fresh bars or a volatility keeps its held shares; a held name
    within ``RATINGS_DRIFT_BAND`` of its new target keeps its shares while that stays inside the per-name cap. With the
    restore ``fence`` the rebalance waits (exits still apply). Off (``ratings_trade_on``), paused or killed (a latched
    ``SLEEVE_KILLS`` rule, checked on the fill NAV by ``value_sleeve_book``): no target, so the session sells. No stored
    rating at all keeps the last targets (an empty table is not a sell signal). Orders are the session's: the daily-loss
    breaker, the short limits and ``_ceiling_check`` apply to them as to every sleeve."""
    if safety.staging():
        return safety.skipped('live.refresh_ratings_sleeve')
    held = _book_held(journal, live.RATINGS_BOOK)
    if held is None and not ratings_trade_on():
        held = {'skipped': 'switch_off', 'reason': f'{live.RATINGS_ENV} is not 1: no target, so the session sells what it held'}
    if held:
        journal['sleeves'].pop(live.RATINGS_SLEEVE, None)
        (journal.get(live.RATINGS_BOOK.state) or {}).pop('week', None)  # the next start rebalances at once
        return {**held, 'shares': {}}
    prev = journal['sleeves'].get(live.RATINGS_SLEEVE) or {}
    old = {s: int(q) for s, q in (prev.get('shares') or {}).items() if q}
    newest = {r['symbol']: r for r in (live._stored_ratings() if ratings is None else ratings) if r.get('asset') == 'stock'}
    if not newest:
        return {'skipped': 'no_ratings', 'reason': 'no stored stock rating: the last targets are kept', 'shares': old}
    names = live._ratings_universe() if universe is None else set(universe)
    state = journal.setdefault(live.RATINGS_BOOK.state, {})
    age = {s: _rating_age_days(r, now) for s, r in newest.items()}
    exits = ratings_exits(old, newest, names, now)
    keep = {s: q for s, q in old.items() if s not in exits}
    marks = {s: float(px) for s, px in (prev.get('marks') or {}).items() if s in keep and px}
    week = now.astimezone(live.NY).strftime('%G-W%V')
    out: dict[str, Any] = {'week': week, 'exits': exits, 'label': 'model view, not advice; paper only'}
    if state.get('week') == week or fence:
        out['rebalance'] = 'fenced' if state.get('week') != week else False
        shares, budget, signal_at = keep, prev.get('budget'), prev.get('signal_at')
    else:
        pick = ratings_selection(newest, names, state.get('stopped') or {}, keep, now)
        stopped, held_back, chosen = pick['stopped'], pick['held_back'], pick['chosen']
        close = data.panel(sorted(set(chosen) | set(keep)), refresh=True)['close']
        close = close.loc[:pd.Timestamp(day) - pd.Timedelta(days=1)]  # completed bars only
        stale = set(live.stale_symbols(close, previous_session))
        last, vol, unsized = {}, {}, {}
        for s in sorted(set(chosen) | set(keep)):
            series = close[s].dropna() if s in close.columns else pd.Series(dtype=float)
            if s in stale or series.empty:
                if s in chosen:
                    unsized[s] = 'no completed bar for the last session'
                continue
            last[s] = float(series.iloc[-1])
            rets = series.pct_change().dropna().iloc[-live.RATINGS_VOL_DAYS:]
            if s in chosen and len(rets) >= live.RATINGS_VOL_DAYS and float(rets.std()) > 0:
                vol[s] = float(rets.std())
            elif s in chosen:
                unsized[s] = f'fewer than {live.RATINGS_VOL_DAYS} daily returns'
        marks.update(last)
        held_usd = sum(q * marks[s] for s, q in keep.items() if s in marks)
        spoken = float((committed or {}).get('total') or 0.0)
        free = max(0.0, cash - equity * live.TREASURY_BUFFER - spoken) if cash is not None else 0.0
        budget = min(equity * live.RATINGS_ALLOCATION, held_usd + free)
        ceiling = live.order_ceiling() or live.ORDER_CEILING_DEFAULT
        weights = ratings_weights(vol)
        shares = {s: keep[s] for s in chosen if s in unsized and s in keep}  # a data gap holds, never sells
        banded = []
        for s, w in weights.items():
            q = int(min(budget * w, ceiling) // last[s])
            o = keep.get(s, 0)
            if age[s] > live.RATINGS_MAX_AGE_DAYS:
                q = min(q, o)  # a stale rating only shrinks a held name
            elif o and q and abs(q - o) <= live.RATINGS_DRIFT_BAND * q and o * last[s] <= budget * RATINGS_MAX_NAME_SHARE:
                banded.append((s, q))
                q = o
            if q >= 1:
                shares[s] = q
        if sum(q * marks.get(s, 0.0) for s, q in shares.items()) > budget:  # the band never lifts the sleeve over its budget
            for s, q in banded:
                shares[s] = q
        for s in keep:
            if s not in shares and s not in exits:
                exits[s] = f'not in the top {live.RATINGS_TOP_N} Overweights by conviction' if s not in chosen else 'sized to zero'
        state.update(week=week, stopped=stopped)
        signal_at = now.isoformat()
        out.update(rebalance=True, chosen=chosen, unsized=unsized, held_back=held_back,
                   beyond_top=pick['beyond_top'], banded=sorted(s for s, _ in banded),
                   funding={'allocation_usd': round(equity * live.RATINGS_ALLOCATION, 2), 'held_usd': round(held_usd, 2),
                            'free_cash_above_buffer': None if cash is None else round(free, 2),
                            'committed': committed or None})
    journal['sleeves'][live.RATINGS_SLEEVE] = {
        'shares': dict(shares), 'tier': 'ai', 'budget': budget, 'updated': now.isoformat(), 'signal_at': signal_at,
        'capital': round(sum(q * marks.get(s, 0.0) for s, q in shares.items()), 2),
        'marks': {s: marks[s] for s in shares if s in marks},
        'ratings': {s: {k: newest[s].get(k) for k in ('rating', 'conviction', 'target_pct', 'at')}
                    for s in shares if s in newest}}
    return {**out, 'shares': dict(shares), 'budget': None if budget is None else round(float(budget), 2),
            'capital': journal['sleeves'][live.RATINGS_SLEEVE]['capital']}


def check_ratings_stops(api, journal: dict, now: datetime) -> dict:
    """The ratings sleeve's per-name stops (``RATINGS_STOP`` from its entry fill, ``check_sleeve_stops``), checked on
    every reconcile pass. A name a stop fires on is remembered in ``journal['ai_ratings']['stopped']``, so the weekly
    rebalance re-buys it only on a rating made after the stop."""
    out = check_sleeve_stops(api, journal, live.RATINGS_BOOK, now)
    if out.get('fired'):
        stopped = journal.setdefault(live.RATINGS_BOOK.state, {}).setdefault('stopped', {})
        for f in out['fired']:
            stopped[f['symbol']] = now.isoformat()
    return out


from lab.trading import live  # noqa: E402 - bottom import, see the split plan
