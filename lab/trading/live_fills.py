"""_fill_split, _crypto_fill_inputs, _fill_failed, _decision_capture and more: moved out of lab/trading/live.py (the
split plan, #2491). lab/trading/live.py binds every name here back."""
from __future__ import annotations

from datetime import datetime
from datetime import timezone
from lab.accounting import fill_nav
from typing import Any
import copy
import hashlib
import json
import logging

log = logging.getLogger('lab.trading.live')


def _fill_split(journal: dict, symbol: str, kind: str, side: str, size: float, price: float | None = None,
                capture: dict | None = None) -> dict:
    """``fill_nav.split``, or ``{}`` if it fails. With ``capture`` (a dict), the split comes from
    ``fill_nav.split_with_inputs`` (the same computation, so the same fractions) and its exact inputs go to
    ``capture['inputs']`` for the order's split record. If that fails, ``capture['inputs_error']`` says why and the
    plain ``split`` decides the split, exactly as without a capture: the capture never changes a split or blocks an order."""
    if capture is not None:
        try:
            frac, inputs = fill_nav.split_with_inputs(journal, symbol, kind, side, size, price)
            capture['inputs'] = inputs
            return frac
        except Exception as e:
            log.exception('fill_nav: split inputs not captured for %s', symbol)
            try:
                capture.pop('inputs', None)
                capture['inputs_error'] = f'{type(e).__name__}: {e}'[:160]
            except Exception:
                pass
    try:
        return fill_nav.split(journal, symbol, kind, side, size, price)
    except Exception:
        log.exception('fill_nav: could not split %s', symbol)
        return {}


def _crypto_fill_inputs(journal: dict, snapshot: dict | None, sym: str, side: str, delta: float, current: float,
                        position, coins: dict, coin_px: dict, desired: dict) -> tuple:
    """``(split, price, capture)`` for one crypto session order's ``_send``: what the fill NAV adds to the order loop,
    read after the order is built and never fed back into it (#138). Never raises.

    The same statements as before, in the same order: the price (the account's ``market_value / qty``, else the
    sleeves' last mark, ``_mark_of``), the size, the planner capture and ``_fill_split``. Each runs in its own guard;
    a failure is logged (``fill_nav: <stage> not read for <symbol>``) and kept in the order's split record
    (``_fill_failed``). If the price or size fails, the order goes out with split ``{}`` and no price: nothing of it is
    attributed to a sleeve (as when ``_fill_split`` fails), rather than a split computed without the price."""
    capture: dict[str, Any] = {'path': 'crypto_session'}  # the split record only (fill_splits.jsonl); never read to size or send
    try:
        px = coin_px.get(sym) or live._mark_of(journal, sym)
        size = abs(delta) if delta > 0 else min(-delta, current)
    except Exception as e:
        _fill_failed(capture, 'price', sym, e)
        return {}, None, capture
    try:
        capture['planner'] = live._planner_capture(snapshot, position=position, Q=coins.get(sym), M=current,
                                              coin_px=coin_px.get(sym), px=px, size=size,
                                              desired=desired.get(sym, 0.0), delta=delta)
    except Exception as e:
        _fill_failed(capture, 'planner', sym, e)
    try:
        return live._fill_split(journal, sym, 'crypto', side, size, px, capture), px, capture
    except Exception as e:
        _fill_failed(capture, 'split', sym, e)
        return {}, px, capture


def _fill_failed(capture: dict, stage: str, symbol: str, e: Exception) -> None:
    """Log a failed fill-NAV input (``stage``: ``price``, ``planner`` or ``split``) and keep the reason in the order's
    split record: ``planner`` becomes ``{error}`` (price, planner) and ``inputs`` null with ``inputs_error`` (price,
    split), both ``'<stage>: <Error>: <message>'``. Never raises."""
    try:
        log.exception('fill_nav: %s not read for %s; the order is sent unchanged', stage, symbol)
    except Exception:
        pass
    try:
        why = f'{stage}: {type(e).__name__}: {e}'[:160]
    except Exception:
        why = f'{stage}: failed'
    try:
        if stage in ('price', 'planner'):
            capture['planner'] = {'error': why}
        if stage in ('price', 'split'):
            capture.pop('inputs', None)
            capture['inputs_error'] = why
    except Exception:
        pass


# The split records' planner snapshot (#372, CENSUS53 #4): the planner sizes from its own GET /v2/positions, read
# before sync, data, targets and guards, so the broker's inventory at submission can differ. Each order's record binds
# the read the planner consumed. Observational only: the read is the one the planner already made, returned unchanged.


def _decision_capture(journal: dict, symbol: str) -> dict | None:
    """The price the equity planner decided at, for the order's split record (#529 item 2): the sleeves' mark of
    ``symbol`` (``_mark_of``'s read: the session close the target shares were sized at, with the sleeve it came from
    and that sleeve's ``updated`` time), else an AI idea's own price for the symbol (``exit_trigger_price`` of an idea
    exiting it, ``quote_price`` of one pending or open there). None when no record holds one: a killed sleeve's marks
    leave with it. Display only, read after the order is built; never raises."""
    try:
        for name, sl in (journal.get('sleeves') or {}).items():
            px = (sl.get('marks') or {}).get(symbol) if isinstance(sl, dict) else None
            if px:
                return {'price': float(px), 'source': 'journal_mark', 'sleeve': name, 'at': sl.get('updated')}
        ideas = (journal.get('ai_ideas') or {}).get('ideas') or {}
        for status, field, when in (('exiting', 'exit_trigger_price', 'exit_signal_at'),
                                    ('pending', 'quote_price', 'booked_at'), ('open', 'quote_price', 'booked_at')):
            for key in sorted(ideas, key=str):
                idea = ideas[key]
                if (isinstance(idea, dict) and idea.get('symbol') == symbol and idea.get('status') == status
                        and (live._num(idea.get(field)) or 0) > 0):
                    return {'price': float(idea[field]), 'source': f'ai_idea {field}', 'idea': str(idea.get('key') or key),
                            'at': idea.get(when)}
    except Exception:
        log.exception('split record: decision price not read for %s; the order is unaffected', symbol)
    return None


def _exit_capture(journal: dict, symbol: str, frac: dict | None, kind: str | None = None, side: str | None = None,
                  held: float | None = None, fence: dict | None = None) -> dict | None:
    """The exit evidence the journal holds as the order goes out, for its split record (#529 item 4): per sleeve of
    the split, its kill record (``killed[sleeve].at``) and its stop record for the symbol (``exits[sleeve][symbol]``
    blocked, ``blocked_at``), and the AI ideas exiting the symbol (key, ``exit_reason``, ``exit_signal_at``,
    ``exit_trigger_price``, ``side``). A copy, so a trip keeps its exit reason after the journal record is cleared;
    when the records are cleared is unchanged. When the order reduces the position (``side`` against ``held``, #2233
    T9) it also records the fence it went out under (``fence: {kind}``: ``daily_loss`` or ``restore``) and, per
    sleeve of the split still in the journal, ``intent``: ``signal`` when the sleeve's target for the symbol is zero
    (its ``shares``, a crypto sleeve's ``notional``), else ``rebalance``. None when there is none. Never raises."""
    try:
        out: dict = {}
        reduces = held is not None and ((side == 'sell' and held > 0) or (side == 'buy' and held < 0))
        if reduces and isinstance(fence, dict) and fence.get('fenced'):
            out['fence'] = {'kind': str(fence.get('kind') or 'restore')}
        sleeves = journal.get('sleeves') or {}
        if reduces and isinstance(sleeves, dict):
            field = 'notional' if kind == 'crypto' else 'shares'
            for name in sorted(frac or {}, key=str):
                sl = sleeves.get(name)
                if isinstance(sl, dict):
                    targets = sl.get(field)
                    target = targets.get(symbol) if isinstance(targets, dict) else None
                    out.setdefault('intent', {})[name] = 'rebalance' if live._num(target) else 'signal'

        killed, stops = journal.get('killed') or {}, journal.get('exits') or {}
        for name in sorted(frac or {}, key=str):
            rec = killed.get(name) if isinstance(killed, dict) else None
            if isinstance(rec, dict):
                out.setdefault('kill', {})[name] = {'at': rec.get('at')}
            coins = stops.get(name) if isinstance(stops, dict) else None
            st = coins.get(symbol) if isinstance(coins, dict) else None
            if isinstance(st, dict) and st.get('blocked') is True:
                out.setdefault('stop', {})[name] = {'blocked_at': st.get('blocked_at')}
        ideas = (journal.get('ai_ideas') or {}).get('ideas') or {}
        exiting = [{'key': str(i.get('key') or k), 'exit_reason': i.get('exit_reason'), 'exit_signal_at': i.get('exit_signal_at'),
                    'exit_trigger_price': live._num(i.get('exit_trigger_price')), 'side': i.get('side')}
                   for k, i in sorted(ideas.items(), key=lambda kv: str(kv[0]))
                   if isinstance(i, dict) and i.get('symbol') == symbol and i.get('status') == 'exiting']
        if exiting:
            out['ai_ideas'] = exiting
        return out or None
    except Exception:
        log.exception('split record: exit evidence not read for %s; the order is unaffected', symbol)
        return None


def _annotate(capture: dict | None, journal: dict, kind: str, symbol: str, frac: dict | None, decision: bool = True,
              side: str | None = None, held: float | None = None, fence: dict | None = None) -> None:
    """Add ``decision`` (shares only: a crypto order's price is the planner's own) and ``exit`` to one order's capture
    (``fill_nav.record_split`` writes them; ``side``, ``held`` and ``fence`` feed ``_exit_capture``'s close record).
    Read after the order is built and the split is made, each in its own guard: nothing here sizes, sends, stops or
    kills, and a failure leaves the capture as it was. Never raises."""
    if not isinstance(capture, dict):
        return
    try:
        if decision and kind == 'shares':
            capture['decision'] = live._decision_capture(journal, symbol)
    except Exception:
        pass
    try:
        capture['exit'] = live._exit_capture(journal, symbol, frac, kind, side, held, fence)
    except Exception:
        pass


def _capture_now() -> str | None:
    """The split records' clock (UTC, ISO 8601; tests pin it). Never raises: None if the clock fails."""
    try:
        return datetime.now(timezone.utc).isoformat()
    except Exception:
        return None


def _read_positions(api) -> tuple:
    """``(response, snapshot)``: the planner's one ``GET /v2/positions``, returned as the bare call returned it (the same
    object, no extra request; a failed read raises exactly as before), and its snapshot for the split records
    (``_snapshot_meta``, which never raises)."""
    started = live._capture_now()
    rows = api.get('/v2/positions')
    return rows, _snapshot_meta(rows, started, live._capture_now())


def _snapshot_meta(rows, started: str | None, read_at: str | None) -> dict | None:
    """``{endpoint, read_started_at, read_at, sha256, sha256_error, count}``. ``sha256`` is of the whole response as
    canonical JSON, ``json.dumps(rows, sort_keys=True, separators=(',', ':'))`` UTF-8 encoded; if that fails it is null
    and ``sha256_error`` says why. Never raises (None at worst)."""
    try:
        meta = {'endpoint': '/v2/positions', 'read_started_at': started, 'read_at': read_at, 'sha256': None,
                'sha256_error': None, 'count': len(rows) if isinstance(rows, list) else None}
        try:
            meta['sha256'] = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        except Exception as e:
            meta['sha256_error'] = f'{type(e).__name__}: {e}'[:160]
        return meta
    except Exception:
        return None


def _planner_capture(snapshot: dict | None, position=None, rows=None, match=None, **consumed) -> dict:
    """What the planner consumed for one order, for its split record: ``snapshot`` (``_read_positions``), ``position``
    (the symbol's raw position object from that response, deep-copied, all fields as returned; null when the account
    held none) and ``consumed`` (the planner's own values, unrounded). With ``match``, the position is the last row of
    ``rows`` it accepts, as the planner's own dict kept it (``position_matches`` counts the rows). For a crypto session
    (``coin_px`` and ``px`` given) ``price_source`` says which price ``split`` got: ``account`` (``market_value / qty``)
    or ``journal_mark`` (``_mark_of``), null for none. Never raises: on any error it returns ``{'error': ...}``."""
    try:
        out: dict[str, Any] = {'snapshot': copy.deepcopy(snapshot), 'position': None, 'position_matches': None}
        if match is not None:
            hits = [p for p in (rows if isinstance(rows, list) else []) if isinstance(p, dict) and match(p)]
            position = hits[-1] if hits else None
            out['position_matches'] = len(hits)
        out['position'] = copy.deepcopy(position)
        consumed = dict(consumed)
        if 'coin_px' in consumed and 'px' in consumed and 'price_source' not in consumed:
            consumed['price_source'] = 'account' if consumed['coin_px'] else ('journal_mark' if consumed['px'] else None)
        out['consumed'] = copy.deepcopy(consumed)
        return out
    except Exception as e:
        try:
            return {'error': f'{type(e).__name__}: {e}'[:160]}
        except Exception:
            return {'error': 'capture failed'}


def _mark_of(journal: dict, symbol: str) -> float | None:
    """A sleeve's last mark for ``symbol`` (converts a crypto target to coins when the account holds none)."""
    for sl in (journal.get('sleeves') or {}).values():
        px = (sl.get('marks') or {}).get(symbol)
        if px:
            return float(px)
    return None


def _fill_sync(api, journal: dict, kind: str, account_qty: dict, marks: dict | None, at: str) -> dict:
    """Settle done orders, seed sleeves deployed without a fill book, and return {sleeve: reason} of the sleeves
    whose orders cannot be reconciled now (``{'*': reason}`` when the sync itself failed)."""
    try:
        out = fill_nav.sync(api, journal, at)['unreconciled']
        fill_nav.seed(journal, kind, account_qty, marks, at)
        return out
    except Exception as e:
        log.exception('fill_nav: sync failed')
        return {'*': f'fill sync failed ({type(e).__name__})'}


def _fill_skip(journal, exp, run_id, at, capital, stale, session) -> None:
    try:
        fill_nav.skip(journal, exp, run_id, at, capital, f"stale data: {', '.join(stale)}", session)
    except Exception:
        log.exception('fill_nav: could not record the skipped valuation of %s', exp.name)


def _short_costs(journal: dict, name: str, prev: dict | None, nav: float, through, at: str) -> None:
    """Record the sleeve's short dividends and stressed borrow beside its model NAV (ADR 0019 OD6, ``lab.accounting.short_costs``).
    Writes only ``journal['short_costs']``, which nothing in the trader reads; a failure is logged and the session goes
    on unchanged."""
    try:
        from lab.accounting import short_costs
        short_costs.record(journal, name, prev, nav, through, at)
    except Exception:
        log.exception('short_costs: nothing recorded for %s; the session is unaffected', name)


def _marks_basis(journal, exp, session, close, last, snaps=None, loaded=None) -> dict:
    """The price basis of this run's marks for the sleeve's valuation record (#778, ``lab.accounting.marks_basis``). Display only:
    it reads the journal, the panels (``loaded``: the frame data.panel returned, which names the loads), the marks and
    lab.data.loaders's receipts, and returns a new dict that only the record holds; nothing here or in the session reads it. A
    failure, the import included, is logged and recorded as ``unavailable`` with its reason, and the session goes on
    unchanged."""
    try:
        from lab.accounting import marks_basis
        return marks_basis.capture(journal, exp.name, exp.universe, session, close, last, snaps, loaded=loaded)
    except Exception as e:
        log.exception('marks_basis: no receipt for %s; the session is unaffected', exp.name)
        return {'schema': 1, 'status': 'unavailable', 'reason': f'receipt read failed ({type(e).__name__}: {e})'[:200]}


def _fill_value(journal, exp, kind, last, capital, run_id, at, nav, peak, recon, account_qty, data_through, killed,
                session, marks_basis=None, venue=None) -> dict:
    """The sleeve's fill-NAV fields for the session report (``nav_basis``, ``fill_nav``, ``fill_status``,
    ``fill_reason``, ``fill_inception``, ``divergence``), after queueing its valuation record (with ``marks_basis``,
    #778, when given)."""
    recon = dict(recon or {})
    if '*' in recon:
        recon[exp.name] = recon['*']
    model = nav
    if killed:  # the model NAV that tripped the kill, on the session it tripped; none afterwards
        k = (journal.get('killed') or {}).get(exp.name) or {}
        model = k.get('nav') if k.get('at') == at else None
    try:
        out = fill_nav.value(journal, exp, kind, last, capital, run_id, at, model, peak if model is not None else None,
                             recon, account_qty, data_through, killed, session, marks_basis=marks_basis, venue=venue)
    except Exception as e:
        log.exception('fill_nav: valuation failed for %s', exp.name)
        out = {'fill_nav': None, 'fill_status': 'unavailable', 'fill_reason': f'valuation failed ({type(e).__name__})',
               'divergence': None}
    return {'nav_basis': 'model', **(out or {})}


from lab.trading import live  # noqa: E402 - bottom import, see the split plan
