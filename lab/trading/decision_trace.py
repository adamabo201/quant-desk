"""The decision trace of the Alpaca strategy trader (``lab.trading.live``): one record per decision, written when it is made.

Proposal SYNC-20260926-C19 on #122, contract on #160. A record answers, for one sleeve and one symbol in one session
(or one reconcile order, or one intraday stop): what was decided, from which inputs, under which constraints, and which
orders carried it out. It is written at decision time only. Nothing here reconstructs history: an order sent before this
shipped, or by a path it does not cover yet, has no record, and readers say ``not recorded``.

Record, ``schema: 1`` (``decision_trace.jsonl`` in the live state dir, one JSON object per line, append-only)::

    {schema, trace_id, decided_at, code_commit, config, session, run_id, sleeve, status,
     decision: {symbol, unit, target_qty, target_weight, prior_qty, delta, reason_code},
     account: {held_qty, net_target_qty} | null,
     inputs: [{name, value, unit, as_of, source}],
     constraints: [{rule, value, limit, effect}],
     orders: [client_order_id], submissions: [{client_order_id, result, http_status}]}

* ``unit`` is ``shares`` (US equities, whole shares, signed: a short is negative), ``USD`` (crypto sleeve targets, the
  notional) or ``coins`` (an intraday stop's sale). ``target_weight`` is the strategy's weight of the sleeve's capital
  (a fraction; null when the record is not a sleeve's). ``delta`` is ``target_qty - prior_qty`` for the sleeve.
* ``sleeve`` is the sleeve's name, or ``account`` for an order no sleeve decision of that run explains (a reconcile
  order, a target left from an earlier session, the AI sleeve, a position no sleeve owns).
* ``status``: ``decided`` (no order of its own: the target is unchanged, netted or below a minimum), ``sent`` (an order
  carrying it was accepted at submission, or its submission's outcome is unknown), ``rejected`` (every order carrying it
  was refused at submission, HTTP 4xx) or ``skipped`` (a constraint stopped it: stale data, a refused short, nothing held,
  a crypto buy held by the price guard: ``crypto_buy_guard``).
* Fills and outcomes are not stored here. They are joined at read time by ``client_order_id`` from the fill book and
  the valuation ledger (``lab.accounting.fill_nav``, #137), so nothing is duplicated.
* ``code_commit`` is ``DESK_COMMIT_SHA`` (lab/core/build_info.py) when it is set, else ``unknown``; ``config`` is the sleeve's strategy
  and selected-configuration hash (``fill_nav.config_version``).
* ``trace_id`` is deterministic (``trace_id``): a retried attempt joins its trace, and ``read`` merges the attempts.
* Every input's ``as_of`` is the time of the value used (a bar's date, the account read at decision time, a trade's own
  time), never the write time; null when the source gave none.
* What is recorded: each sleeve evaluated in a session, per symbol it holds, targets or was stopped out of, including
  no-action (``hold``) and blocked decisions (kill, stale data, a refused short, a minimum size); a sleeve with none of
  those gets one sleeve-level record (``flat`` or ``killed``). Reconcile orders and fired intraday stops get one each.
  Nothing is written per poll: a reconcile pass or a session window that decides nothing leaves no record.

Writing follows ``lab.accounting.fill_nav``: records wait in ``journal['decision_trace']['outbox']`` (at most ``OUTBOX_MAX``) and
``live._save`` appends them before ``state.json`` is written, catching any failure, so a trace failure never blocks an
order or the state file. A crash between the two repeats a ``trace_id``; ``read`` keeps the last. When the file passes
``MAX_BYTES`` it is renamed to ``decision_trace.1.jsonl`` (the previous one is dropped), so the trace is bounded.
A trace that could not be built or written leaves a marker (``mark_failed``) that the evidence API serves as missing
evidence with its time, so a failure is never silent and never reads as ``not recorded``.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = 1
FILE = 'decision_trace.jsonl'
ROTATED = 'decision_trace.1.jsonl'
MAX_BYTES = 16 * 2 ** 20
OUTBOX_MAX = 1000
MAX_INPUTS, MAX_CONSTRAINTS = 40, 16
STATUSES = ('decided', 'sent', 'rejected', 'skipped')
REASON_CODES = {
    'enter': 'the strategy wants a position it did not hold',
    'exit': 'the strategy wants none of a position it held',
    'rebalance': "the strategy's target changed",
    'hold': "the strategy's target is unchanged",
    'flat': 'the sleeve wants no position in its universe',
    'min_trade_hold': 'the change is below the minimum trade size, so the prior target is kept',
    'short_refused': 'the short failed the borrow check, so it is not opened or enlarged',
    'exit_rule_stop': "the sleeve's exit rule stopped the coin; it waits for a fresh signal",
    'killed': "the sleeve's kill rule has fired: its targets are zero",
    'stale_data': 'the sleeve was not re-planned: a bar it needs is missing',
    'stop': "the last trade reached the sleeve's intraday stop",
    'reconcile': 'the account is brought back to the sleeves\' net target',
    'account_net': "the account order nets the sleeves' targets against the position; no sleeve decision of this run explains it",
}
BAR_SOURCE = {'open': 'lab.data daily bars (completed sessions)',
              'close': "Alpaca IEX snapshot (today's bar so far)",
              'crypto': 'lab.data daily bars (completed UTC days)'}
INPUT_UNITS = {'close': None, 'sma': None, 'enter_above': None, 'exit_below': None, 'distance_pct': 'fraction',
               'momentum': 'fraction', 'sma_window': 'days', 'lookback': 'days', 'side': 'text',
               'signal': 'text', 'pending': 'text', 'rebalance': 'bars', 'bars_to_rebalance': 'bars',
               'next_rebalance': 'date (estimate)', 'unsized': 'text'}
HTTP_CODE = re.compile(r'HTTP Error (\d{3})')
COMMIT = re.compile(r'[0-9a-f]{7,40}')


# ------------------------------------------------------------------ primitives

def code_commit() -> str:
    from lab.core.build_info import commit
    sha = commit()
    return sha if COMMIT.fullmatch(sha) else 'unknown'


def trace_id(key: str, session: str, sleeve: str, symbol: str | None) -> str:
    """``dt-<key>-<10 hex of session|sleeve|symbol>``, deterministic (Astra's amendment 2 on #122): ``key`` is the
    session's run id (``2026-09-26-open``, ``2026-09-26-crypto``) or the day for the reconciler and the stops, so a
    retried attempt (a crypto session retried after stale data, a crash rerun, a reconcile order re-sent for the same
    symbol that day) joins the same trace; ``read`` keeps its last record and the orders of every attempt."""
    h = hashlib.sha256(f'{session}|{sleeve}|{symbol or ""}'.encode()).hexdigest()[:10]
    return f"dt-{re.sub(r'[^A-Za-z0-9._-]', '', key)[:60]}-{h}"


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _clean(v):
    """A JSON-safe value: finite numbers (ints kept), strings, bools, None, short lists of those."""
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float) or hasattr(v, '__float__'):
        x = _num(v)
        return float(f'{x:.12g}') if x is not None else None  # 56000.00000000001 -> 56000.0
    if isinstance(v, (list, tuple, set)):
        return [_clean(x) for x in list(v)[:20]]
    return str(v)


def inp(name: str, value, unit: str | None, as_of, source: str) -> dict:
    return {'name': name, 'value': _clean(value), 'unit': unit, 'as_of': str(as_of) if as_of is not None else None,
            'source': source}


def constraint(rule: str, value, effect: str, limit=None) -> dict:
    return {'rule': rule, 'value': _clean(value), 'limit': _clean(limit), 'effect': effect}


def submission(order: dict) -> dict:
    """What the submission of an order returned: ``accepted`` (the broker's status then), ``refused`` (HTTP 4xx other
    than a duplicate ``client_order_id``) or ``unknown`` (it failed in transit or the client id already exists; the fill
    book settles whether it exists). No upstream error text is kept."""
    result = str(order.get('result') or '')
    code = HTTP_CODE.search(result)
    http = int(code.group(1)) if code else None
    if result.startswith('error'):
        low = f"{result} {order.get('error') or ''}".lower()
        exists = http == 409 or 'must be unique' in low or 'duplicate' in low or 'already exist' in low
        kind = 'refused' if http and 400 <= http < 500 and not exists else 'unknown'
    else:
        kind = 'accepted' if result else 'unknown'
    return {'client_order_id': order.get('client_order_id'), 'result': kind, 'http_status': http,
            'broker_status': result if kind == 'accepted' else None}


def make(*, run_id: str, session: str, sleeve: str, at: str, decision: dict, inputs=(), constraints=(), orders=(),
         account: dict | None = None, config: dict | None = None, status: str | None = None, key: str | None = None) -> dict:
    """One record. ``orders`` are the order dicts that carry it (after ``live._send``, so with their ``result``);
    the status follows from their submissions unless ``status`` says otherwise."""
    subs = [submission(o) for o in orders]
    if status is None:
        if subs:
            status = 'rejected' if all(s['result'] == 'refused' for s in subs) else 'sent'
        else:
            status = 'decided'
    assert status in STATUSES and decision.get('reason_code') in REASON_CODES
    d = {k: _clean(decision.get(k)) for k in ('symbol', 'unit', 'target_qty', 'target_weight', 'prior_qty', 'delta',
                                              'reason_code')}
    return {'schema': SCHEMA, 'trace_id': trace_id(key or run_id, session, sleeve, decision.get('symbol')), 'decided_at': at,
            'code_commit': code_commit(), 'config': config, 'session': session, 'run_id': run_id, 'sleeve': sleeve,
            'status': status, 'decision': d,
            'account': {k: _clean(v) for k, v in account.items()} if account else None,
            'inputs': list(inputs)[:MAX_INPUTS], 'constraints': list(constraints)[:MAX_CONSTRAINTS],
            'orders': [s['client_order_id'] for s in subs], 'submissions': subs}


# ------------------------------------------------------------------ queue, flush, read

def queue(journal: dict, records: list[dict]) -> None:
    if not records:
        return
    box = journal.setdefault('decision_trace', {})
    rows = (box.get('outbox') or []) + list(records)
    if len(rows) > OUTBOX_MAX:  # the ledger has been failing for a long time: the oldest are lost, and counted
        box['dropped'] = int(box.get('dropped') or 0) + len(rows) - OUTBOX_MAX
        rows = rows[-OUTBOX_MAX:]
    box['outbox'] = rows


def flush(journal: dict, state_dir: Path) -> int:
    """Append the queued records (before ``state.json`` is written). Raises on a failure and keeps the queue;
    ``live._save`` catches it. Rotates the file once it passes ``MAX_BYTES``."""
    box = journal.get('decision_trace') or {}
    rows = box.get('outbox') or []
    if not rows:
        return 0
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / FILE
    lines = ''.join(json.dumps(r, default=str, separators=(',', ':')) + '\n' for r in rows)
    size = path.stat().st_size if path.exists() else 0
    if size and size + len(lines) > MAX_BYTES:
        path.replace(state_dir / ROTATED)
        size = 0
    with open(path, 'a+b') as f:
        if size:  # a crash mid-line must not glue the next record onto a broken one
            f.seek(size - 1)
            if f.read(1) != b'\n':
                f.write(b'\n')
        f.write(lines.encode())
    box['outbox'] = []
    return len(rows)


def fold(old: dict | None, r: dict) -> dict:
    """Combine a newer record ``r`` onto an older one sharing its ``trace_id``: the earlier's submissions and orders
    not already in ``r``, ``attempts`` summed (each side defaults to 1: a raw, not-yet-merged row carries none) and
    ``first_decided_at`` kept from the earliest. ``r`` wins on every other field, since it is the later one. Used
    row-by-row by ``merge`` and to join two already-merged bundles (``lab.desk.evidence``'s incremental cache, #177)."""
    if not old:
        return r
    seen = {s.get('client_order_id') for s in r.get('submissions') or [] if isinstance(s, dict)}
    earlier = [s for s in old.get('submissions') or [] if isinstance(s, dict) and s.get('client_order_id') not in seen]
    return {**r, 'submissions': earlier + list(r.get('submissions') or []),
            'orders': list(dict.fromkeys([c for c in old.get('orders') or []] + list(r.get('orders') or []))),
            'attempts': int(old.get('attempts') or 1) + int(r.get('attempts') or 1),
            'first_decided_at': old.get('first_decided_at') or old.get('decided_at')}


def merge(rows) -> dict[str, dict]:
    """{trace_id: record} of schema-1 rows in write order: the last record per id, carrying the orders and submissions
    of every earlier attempt of the same id (``attempts`` counts them)."""
    out: dict[str, dict] = {}
    for r in rows:
        if not (isinstance(r, dict) and r.get('schema') == SCHEMA and isinstance(r.get('trace_id'), str)):
            continue
        out[r['trace_id']] = fold(out.pop(r['trace_id'], None), r)
    return out


def _iter_raw(state_dir: Path | str) -> list[dict]:
    """Read raw records from desk.sqlite (stream = 'decision_trace' ORDER BY id ASC), overlaid with
    ROTATED (decision_trace.1.jsonl) and FILE (decision_trace.jsonl), deduplicating identical lines
    so records already in desk.sqlite are not double-counted while preserving order."""
    p = Path(state_dir)
    dir_path = p.parent if (p.is_file() or p.name.endswith('.jsonl')) else p
    rows: list[dict] = []
    seen: set[str] = set()

    db_path = dir_path / 'desk.sqlite'
    if db_path.exists():
        try:
            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                cur = con.execute("SELECT body FROM records WHERE stream = 'decision_trace' ORDER BY id ASC")
                for (body,) in cur:
                    stripped = body.strip()
                    if not stripped or stripped in seen:
                        continue
                    seen.add(stripped)
                    try:
                        r = json.loads(body)
                    except ValueError:
                        continue
                    if isinstance(r, dict):
                        rows.append(r)
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            pass

    for name in (ROTATED, FILE):
        file_path = dir_path / name
        if not file_path.exists():
            continue
        try:
            for line in file_path.read_text(encoding='utf-8').splitlines():
                stripped = line.strip()
                if not stripped or stripped in seen:
                    continue
                seen.add(stripped)
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
        except (OSError, UnicodeDecodeError):
            pass

    return rows


def read(state_dir: Path | str) -> list[dict]:
    """The records, oldest first (desk.sqlite overlay, then the rotated file, then the current one),
    merged per ``trace_id``. Lines that do not parse, or carry another schema, are skipped."""
    return list(merge(_iter_raw(state_dir)).values())


def read_traces(state_dir: Path | str) -> list[dict]:
    """The merged decision trace records (alias for read)."""
    return read(state_dir)


def latest_by_sleeve(state_dir: Path | str) -> dict[str, dict]:
    """The latest merged decision trace record per sleeve."""
    by_sleeve: dict[str, dict] = {}
    for r in read(state_dir):
        sleeve = r.get('sleeve')
        if sleeve:
            by_sleeve[sleeve] = r
    return by_sleeve


def trace_summary(state_dir: Path | str) -> dict:
    """Summary of merged decision traces: total count, counts by status, and latest trace per sleeve."""
    traces = read(state_dir)
    return {
        'total': len(traces),
        'by_status': {s: sum(1 for t in traces if t.get('status') == s) for s in STATUSES},
        'by_sleeve': latest_by_sleeve(state_dir),
    }


FAILURES_KEPT, FAILURE_ORDERS = 20, 50


def mark_failed(journal: dict, stage: str, at: str, orders=()) -> None:
    """Astra's amendment 4: a trace that could not be built (``build``) or written (``write``) is explicit missing
    evidence, not silence. Keeps the last FAILURES_KEPT markers ({stage, at, orders}) in ``journal['decision_trace']``;
    the evidence API serves an affected order as ``missing`` with the reason and ``failed_at``."""
    box = journal.setdefault('decision_trace', {})
    cids = [c for c in orders if isinstance(c, str)][:FAILURE_ORDERS]
    box['failures'] = (box.get('failures') or [])[-(FAILURES_KEPT - 1):] + [{'stage': stage, 'at': at, 'orders': cids}]


# ------------------------------------------------------------------ builders (read-only over what lab.trading.live decided)

def _sleeve_constraints(info: dict, allocation: dict | None) -> list[dict]:
    """The allocation rule, the 70% share limit, a user cap (and where its weight went), cash_share and the kill rule
    of one sleeve, each with the value it produced."""
    rule = info.get('rule') or {}
    out = []
    if rule.get('rule') == 'incubation':
        out.append(constraint('incubation_allocation', rule.get('rule_allocation'), 'fixed share of equity for an INCUBATE sleeve'))
    elif rule.get('rule') == 'sharpe':
        out.append(constraint('sharpe_allocation', rule.get('rule_allocation'),
                              'share of equity in proportion to the stressed holdout Sharpe'))
    limit = info.get('share_limit')
    if limit is not None and _num(rule.get('rule_allocation')) is not None:
        binds = abs(rule['rule_allocation'] - limit) < 1e-9
        out.append(constraint('max_sleeve_share', rule['rule_allocation'],
                              'binds: clipped at 70% of the promoted budget' if binds else 'not binding', limit))
    cap = rule.get('cap') or {}
    if cap:
        out.append(constraint('allocation_cap', info.get('allocation'),
                              f"user cap ({cap.get('by')}, {cap.get('decided')}): {cap.get('freed', 0):.4f} of equity freed, "
                              f"{cap.get('to_cash', 0):.4f} left in cash", cap.get('max')))
    if rule.get('freed_in'):
        out.append(constraint('allocation_cap_freed_in', rule['freed_in'],
                              f"received from the cap on {', '.join(sorted(set(rule.get('freed_from') or [])))}"))
    cash = _num((allocation or {}).get('cap_cash'))
    if cash and (cap or rule.get('freed_in')):
        out.append(constraint('cash_share', cash, (allocation or {}).get('cash_reason') or 'equity left in cash by a cap'))
    return out


def _kill_name(rule) -> str:
    rule = str(rule or 'kill')
    return rule if rule.endswith('kill') else f'{rule}_kill'  # incubation_kill, allocation_cap_kill, sleeve_kill


def _kill_constraint(info: dict, plan: dict, at: str) -> dict | None:
    kill = info.get('kill') or {}
    if plan.get('skipped') == 'killed':
        fired = plan.get('at') == at
        return constraint(_kill_name(plan.get('rule') or kill.get('rule')), plan.get('drawdown'),
                          'fired this session: targets set to zero, latched until a person clears it' if fired else
                          f"latched since {plan.get('at')}: targets zero until a person clears it",
                          plan.get('kill_drawdown', kill.get('kill_drawdown')))
    if kill:
        return constraint(_kill_name(kill['rule']), plan.get('drawdown'), 'not triggered', kill.get('kill_drawdown'))
    return None


def _symbol_inputs(explain: dict, sym: str, as_of, source: str, price_unit: str) -> list[dict]:
    out = []
    for k, v in (explain.get(sym) or {}).items():
        unit = INPUT_UNITS.get(k, 'value')
        out.append(inp(f'{sym} {k}', v, unit or price_unit, as_of, source))
    return out


def _config_inputs(info: dict, name: str) -> list[dict]:
    return [inp(f'config {k}', v, 'config', None, f'lab/results/{name}.json selected configuration')
            for k, v in sorted((info.get('config') or {}).items()) if isinstance(v, (int, float, str, bool))]


def _reason(target, prior, *, held_small=False, short=False, stopped=False) -> str:
    if stopped:
        return 'exit_rule_stop'
    if short:
        return 'short_refused'
    if held_small:
        return 'min_trade_hold'
    if abs(prior) < 1e-9 and abs(target) >= 1e-9:
        return 'enter'
    if abs(prior) >= 1e-9 and abs(target) < 1e-9:
        return 'exit'
    return 'rebalance' if abs(target - prior) >= 1e-9 else 'hold'


def session_records(*, kind: str, session: str, run_id: str, at: str, equity: float, report: dict, journal: dict,
                    prior: dict, sleeves: dict, planned: list[str], positions: dict, desired: dict,
                    holds: dict | None = None, below_min: dict | None = None, stopped_now: dict | None = None,
                    execution: str | None = None, tif: str | None = None, min_trade: float | None = None,
                    held_buys: dict | None = None) -> list[dict]:
    """The records of one equity (``kind='shares'``) or crypto (``kind='crypto'``) session, after its orders were sent.

    ``prior``: each sleeve's targets before the session; ``sleeves``: ``{name: info}`` (tier, allocation, rule, config,
    kill, share_limit); ``planned``: the sleeves decided in this session; ``positions``: the account's (shares, or the
    USD market value for crypto); ``desired``: the account's net target per symbol after the session; ``holds``:
    ``{sleeve: {symbol: requested qty}}`` of the changes kept at the prior target (``min_trade`` of capital);
    ``below_min``: ``{symbol: (delta, minimum)}`` of crypto orders not sent for size; ``held_buys``: ``{symbol: record}``
    of the crypto buys the price guard held (``lab.trading.live.crypto_buy_holds``): each record of that symbol is ``skipped``
    with a ``crypto_buy_guard`` constraint (the reason, both prices and their times), and a held buy no sleeve record
    covers gets an ``account`` record, so no held buy is silent."""
    key, unit = ('shares', 'shares') if kind == 'shares' else ('notional', 'USD')
    price_unit = 'USD/share' if kind == 'shares' else 'USD/coin'
    orders = {o['symbol']: o for o in report.get('orders') or []}
    source = BAR_SOURCE.get(session, 'lab.data daily bars')
    session_c = constraint('session', session, f'{execution} sleeves decide in this session; {tif} orders'
                           if execution else 'crypto sleeves decide on the completed UTC daily bar; gtc orders by notional or quantity')
    records, explained = [], set()
    for name in planned:
        plan = (report.get('sleeves') or {}).get(name) or {}
        info = sleeves.get(name) or {}
        config = info.get('config_version')
        base = [inp('account equity', equity, 'USD', at, 'Alpaca paper account (/v2/account)'),
                inp('sleeve allocation', info.get('allocation'), 'fraction of equity', at, 'lab.live.passing (registry, caps)')]
        if _num(plan.get('capital')) is not None:
            base.append(inp('sleeve capital', plan['capital'], 'USD', at, 'account equity x sleeve allocation'))
        if _num(plan.get('nav')) is not None:
            base.append(inp('forward model NAV', plan['nav'], 'NAV (1.0 at inception)', plan.get('data_through'),
                            'journal: forward model NAV (targets marked on these closes, before fees)'))
        common = [session_c] + _sleeve_constraints(info, report.get('allocation'))
        kill = _kill_constraint(info, plan, at)
        if kill:
            common.append(kill)
        if plan.get('skipped') == 'stale_data':
            records.append(make(run_id=run_id, session=session, sleeve=name, at=at, config=config, status='skipped',
                                decision={'symbol': None, 'unit': unit, 'reason_code': 'stale_data'},
                                inputs=base + _config_inputs(info, name),
                                constraints=common + [constraint('stale_data', plan.get('symbols'),
                                                                 'sleeve not re-planned; its last targets stand; the next session retries')]))
            continue
        killed = plan.get('skipped') == 'killed'
        before = dict((prior.get(name) or {}))
        after = {} if killed else dict(((journal.get('sleeves') or {}).get(name) or {}).get(key) or {})
        weights = {} if killed else dict(plan.get('weights') or {})
        explain = plan.get('explain') or {}
        shorts = (plan.get('shorts_skipped') or {})
        small = dict((holds or {}).get(name) or {})
        stopped = set((stopped_now or {}).get(name) or []) | {
            s for s, st in ((journal.get('exits') or {}).get(name) or {}).items() if isinstance(st, dict) and st.get('blocked')}
        symbols = sorted(set(before) | set(after) | set(weights) | set(small) | set(shorts) | (stopped & set(explain)))
        symbols = [s for s in symbols if abs(before.get(s, 0) or 0) >= 1e-9 or abs(after.get(s, 0) or 0) >= 1e-9
                   or abs(weights.get(s, 0) or 0) >= 1e-9 or s in shorts or s in stopped]
        if not symbols:
            records.append(make(run_id=run_id, session=session, sleeve=name, at=at, config=config,
                                decision={'symbol': None, 'unit': unit, 'target_qty': 0, 'prior_qty': 0, 'delta': 0,
                                          'reason_code': 'killed' if killed else 'flat'},
                                inputs=(base + [x for s in sorted(explain) for x in _symbol_inputs(explain, s, plan.get('data_through'), source, price_unit)]
                                        + _config_inputs(info, name)),
                                constraints=common))
            continue
        for sym in symbols:
            target, old = float(after.get(sym, 0) or 0), float(before.get(sym, 0) or 0)
            reason = 'killed' if killed else _reason(target, old, held_small=sym in small, short=sym in shorts,
                                                      stopped=sym in stopped and not weights.get(sym))
            cons = list(common)
            price = _num((explain.get(sym) or {}).get('close'))
            if sym in small and price:
                cons.append(constraint('min_trade_fraction', abs(float(small[sym]) - old) * price,
                                       f'requested {small[sym]:g} {unit}; the change is below the minimum, so the prior target is kept',
                                       (min_trade or 0) * float(plan.get('capital') or 0)))
            if sym in shorts:
                cons.append(constraint('short_borrow_check', shorts[sym], 'short not opened or enlarged'))
            if sym in stopped and not weights.get(sym):
                st = ((journal.get('exits') or {}).get(name) or {}).get(sym) or {}
                cons.append(constraint('exit_rule_stop', st.get('blocked_at'), st.get('reason') or 'stopped; waits for a fresh signal'))
            if kind == 'shares' and weights.get(sym) and not target and not old and price:
                cons.append(constraint('whole_shares', float(plan.get('capital') or 0) * weights[sym] / price,
                                       'rounds to zero whole shares'))
            order = orders.get(sym)
            if order and order.get('note'):
                cons.append(constraint('no_flip_through_zero', order['note'], 'flat first; the other side opens next session'))
            if sym in (below_min or {}):
                d, floor = below_min[sym]
                cons.append(constraint('min_crypto_order', abs(d), 'no order: the account is within the minimum of its target', floor))
            carried = [order] if order and (abs(target) >= 1e-9 or abs(old) >= 1e-9) else []
            if carried:
                explained.add(sym)
            status = None
            if not carried and reason in ('short_refused', 'stale_data'):
                status = 'skipped'
            guard = (held_buys or {}).get(sym)
            if guard and not carried:
                cons.append(_buy_guard_constraint(guard))
                status = 'skipped'
                explained.add(sym)
            records.append(make(
                run_id=run_id, session=session, sleeve=name, at=at, config=config, status=status,
                decision={'symbol': sym, 'unit': unit, 'target_qty': target, 'target_weight': weights.get(sym, 0.0),
                          'prior_qty': old, 'delta': target - old, 'reason_code': reason},
                account={'held_qty': positions.get(sym, 0.0), 'net_target_qty': desired.get(sym, 0.0)},
                inputs=(base + _symbol_inputs(explain, sym, plan.get('data_through'), source, price_unit)
                        + (_buy_guard_inputs(sym, guard) if guard and not carried else []) + _config_inputs(info, name)),
                constraints=cons, orders=carried))
    for sym, order in sorted(orders.items()):
        if sym in explained:
            continue
        owners = [(n, (sl.get(key) or {}).get(sym)) for n, sl in (journal.get('sleeves') or {}).items()
                  if isinstance(sl, dict) and (sl.get(key) or {}).get(sym)]
        held, want = positions.get(sym, 0.0), desired.get(sym, 0.0)
        cons = [session_c]
        if order.get('note'):
            cons.append(constraint('no_flip_through_zero', order['note'], 'flat first; the other side opens next session'))
        records.append(make(
            run_id=run_id, session=session, sleeve='account', at=at, orders=[order],
            decision={'symbol': sym, 'unit': unit, 'target_qty': want, 'target_weight': None, 'prior_qty': held,
                      'delta': want - held, 'reason_code': 'account_net'},
            account={'held_qty': held, 'net_target_qty': want},
            inputs=[inp(f'{sym} held', held, unit, at, 'Alpaca paper account (/v2/positions)')]
                   + [inp(f'{sym} target of {n}', q, unit, at, 'journal: sleeve targets') for n, q in owners],
            constraints=cons))
    for sym, guard in sorted((held_buys or {}).items()):
        if sym in explained:
            continue
        held, want = positions.get(sym, 0.0), desired.get(sym, 0.0)
        records.append(make(
            run_id=run_id, session=session, sleeve='account', at=at, status='skipped',
            decision={'symbol': sym, 'unit': unit, 'target_qty': want, 'target_weight': None, 'prior_qty': held,
                      'delta': want - held, 'reason_code': 'account_net'},
            account={'held_qty': held, 'net_target_qty': want},
            inputs=[inp(f'{sym} held', held, unit, at, 'Alpaca paper account (/v2/positions)')] + _buy_guard_inputs(sym, guard),
            constraints=[session_c, _buy_guard_constraint(guard)]))
    return records


def _buy_guard_constraint(guard: dict) -> dict:
    """``crypto_buy_guard``: value is the reason (``stale_price`` | ``price_mismatch`` | ``reference_unavailable``),
    limit the bound in bp; the buy was not sent."""
    return constraint('crypto_buy_guard', guard.get('reason'),
                      f"buy of ${float(guard.get('buy_usd') or 0):,.2f} held: {guard.get('detail')}", guard.get('limit_bp'))


def _buy_guard_inputs(sym: str, guard: dict) -> list[dict]:
    """The two prices the guard compared, each at its own time."""
    return [inp(f'{sym} Alpaca last trade', guard.get('alpaca_price'), 'USD/coin', guard.get('alpaca_at'),
                'Alpaca latest crypto trade (v1beta3)'),
            inp(f'{sym} Coinbase mid', guard.get('coinbase_mid'), 'USD/coin', guard.get('coinbase_at'),
                guard.get('coinbase_source') or 'Coinbase spot (lab.marketdata)'),
            inp(f'{sym} Alpaca vs Coinbase', guard.get('diff_bp'), 'bp', guard.get('alpaca_at'), 'crypto buy guard')]


def reconcile_records(*, report: dict, at: str, positions: dict, desired: dict, tries: dict, attempts: int) -> list[dict]:
    """One record per reconcile order (the reconciler's skips repeat every five minutes and stay in its run report).

    ``tries[symbol]['seq']`` is a per-symbol, per-day sequence that ``lab.trading.live.reconcile`` advances only when the
    symbol's target changes, so it is folded into the trace key: a retry at the same target joins its trace (the
    same seq), and a target that changes during the day gets its own (#177 — a shared per-day id let an earlier
    order's evidence show a later decision)."""
    out = []
    for order in report.get('orders') or []:
        sym = order['symbol']
        held, want = positions.get(sym, 0.0), desired.get(sym, 0.0)
        if held * want < 0:
            want = 0.0
        info = tries.get(sym) if isinstance(tries.get(sym), dict) else {}
        n, seq = info.get('n'), int(info.get('seq') or 0)
        out.append(make(
            run_id=report['id'], key=f"{report['id'][:10]}-reconcile-{seq}", session='reconcile', sleeve='account', at=at, orders=[order],
            decision={'symbol': sym, 'unit': 'shares', 'target_qty': want, 'target_weight': None, 'prior_qty': held,
                      'delta': want - held, 'reason_code': 'reconcile'},
            account={'held_qty': held, 'net_target_qty': desired.get(sym, 0.0)},
            inputs=[inp(f'{sym} held', held, 'shares', at, 'Alpaca paper account (/v2/positions)'),
                    inp(f'{sym} net target', desired.get(sym, 0.0), 'shares', at, 'journal: sleeve targets, summed')],
            constraints=[constraint('session', 'reconcile', 'regular hours; market day orders; never flips through zero'),
                         constraint('reconcile_attempts', n, 'attempts at this target today', attempts)]))
    return out


def stop_records(*, fired: list[dict], at: str, journal: dict, held: dict, sent: bool, trades: dict | None = None) -> list[dict]:
    """One record per intraday stop that fired. The last trade's ``as_of`` is the trade's own time (null when the feed
    gave none), never the write time."""
    out = []
    t = datetime.fromisoformat(at)
    run, day = f"stop-{t:%Y%m%d%H%M}", f'{t:%Y-%m-%d}-stop'

    for f in fired:
        name, sym, order = f['sleeve'], f['symbol'], f.get('order') or {}
        sl = (journal.get('sleeves') or {}).get(name) or {}
        mark = (sl.get('marks') or {}).get(sym)
        st = ((journal.get('exits') or {}).get(name) or {}).get(sym) or {}
        qty = float(f.get('qty') or 0)
        carried = [order] if sent and qty > 0 else []
        out.append(make(
            run_id=run, key=day, session='stop', sleeve=name, at=at, orders=carried, status=None if carried else 'skipped',
            decision={'symbol': sym, 'unit': 'coins', 'target_qty': 0.0, 'target_weight': 0.0, 'prior_qty': qty,
                      'delta': -qty, 'reason_code': 'stop'},
            account={'held_qty': held.get(sym, 0.0), 'net_target_qty': None},
            inputs=[inp(f'{sym} last trade', f.get('price'), 'USD/coin', ((trades or {}).get(sym) or {}).get('t'),
                        'Alpaca crypto latest trade'),
                    inp(f'{sym} mark', mark, 'USD/coin', sl.get('updated'), 'journal: sleeve marks (last session close)'),
                    inp(f'{sym} entry price', st.get('entry_price'), 'USD/coin', st.get('entry_date'), 'journal: exit state'),
                    inp(f'{sym} ATR', st.get('atr') or st.get('entry_atr'), 'USD/coin', None, 'journal: exit state'),
                    inp(f'{sym} held', held.get(sym, 0.0), 'coins', at, 'Alpaca paper account (/v2/positions)')],
            constraints=[constraint('exit_stop', f.get('price'),
                                    "last trade at or below the stop: the sleeve's share is sold; re-entry waits for a fresh signal"
                                    if qty > 0 else 'last trade at or below the stop; nothing held to sell', f.get('stop'))]))
    return out
