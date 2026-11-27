"""Read-only reconciliation of the Alpaca strategy paper account (#372, items 1 and 2; ``docs/operations/reconciliation.md``).

``reconcile(records)`` is a pure function over already-acquired records: the ledger's fills (with their account and
fee basis, ``lab.accounting.ledger`` v4/v6), its reported fee rows, broker orders, the account activity stream, and an opening
and a closing snapshot of cash and positions. Each source carries its own ``status`` (``complete`` / ``partial`` /
``unavailable``) and ``as_of``; the function never paginates, never reads the network or a file, and never writes.
It answers the design's three questions apart (order lifecycle; fills in the window; account activity in the window)
and serves the two identities with the residual as its own line, never smoothed. A total whose source is not
complete is ``partial`` (its lines served, no residual) or ``unavailable`` (nothing solved for); an unknown activity
type or an id with two payloads makes the totals it can touch ``unavailable``, never balanced by assumption. A ledger
fill or fee row and its posting in the activity stream are one row in two shapes (``_same_posting``): matched field by
field, never a conflict by shape; a complete stream then proves the window's ``fills`` and ``fees`` both ways (every
posting in the ledger, every ledger row of the window in the stream), which lifts a time-cursor ``partial`` to
``complete`` (``window_proven_by_activity_stream``) or shows a ``complete`` claim short (``..._not_in_activity_stream``).

``from_ledger`` builds the records from what the desk stores today (the ledger read-only, the account job's latest
read: its closing snapshot and its one page of orders, the newest receipted daily opening snapshot before it,
``lab.accounting.snapshot``, the newest receipted daily activity acquisition, ``lab.accounting.activities``, ``complete`` only when
census proves it covers the window, and the newest receipted daily order census read after the window start,
``lab.accounting.orders_census``, checked against the desk's own order attempts, ``local_attempts`` from ``fill_splits.jsonl``,
``partial`` with census's reason until the walks and the attempts prove it), marking every source
that is not acquired ``unavailable`` and the ledger's time-cursor reads and the order page ``partial``, so
the served block (``/api/system`` ``reconciliation``) is honest on real state.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from lab.core import fsio
from lab.accounting import activities, cashflow, census, ledger, orders_census, snapshot
from lab.trading import options_fence

log = logging.getLogger(__name__)

CONTRACT = 'docs/operations/reconciliation.md'
ATTEMPTS_FILE = 'fill_splits.jsonl'  # lab.accounting.fill_nav.SPLITS, beside the ledger (a test pins the equality)
STATUSES = ('complete', 'partial', 'unavailable')
SOURCES = ('opening', 'closing', 'fills', 'fees', 'orders', 'activities', 'allocations')
LINES = ('external_flows', 'dividends_interest', 'corporate_actions', 'trades', 'fees_reported')
LINE_SOURCE = {'external_flows': 'activities', 'dividends_interest': 'activities', 'corporate_actions': 'activities',
               'trades': 'fills', 'fees_reported': 'fees'}  # the source each cash line is read from
TERMINAL = census.TERMINAL_ORDER_STATUSES
FEE_TYPES = frozenset(ledger.FEE_TYPES)
ALLOCATION_NOTE = 'allocation accounting between sleeves (lab.fill_nav capital_flow); never an external flow'
CRYPTO_GROSS_ESTIMATED = 'crypto_gross_from_estimate'  # a crypto buy's broker quantity recovered from the ledger's 25 bp netting, no posting
# A fill moves the broker's cash by its notional rounded to the cent (a crypto fill's qty * price has sub-cent digits):
# summed unrounded, settled day 2026-10-23's 27 fills left -0.0064; rounded per fill (half up; a tie is unverified), 0.00
CENT = Decimal('0.01')
FINDINGS_NAMED = 25  # mismatched ids and unmatched fills the order check names; the rest are counted
# The ledger stores a fill's qty as a float64 (REAL, ~16 significant digits); the broker's filled_qty carries up to 18
# (#3560: 64956124.471458773 PEPE sold, 64956124.47145877 stored). The order check allows that representation and no more:
FLOAT_ULPS = 4  # ulps of a stored quantity: its storage, the coin-fee product and its shortest repr, half an ulp each
ESTIMATE_QUANTUM = Decimal('5e-10')  # half the nine-decimal quantum an estimated crypto-buy gross is rounded to (_gross)
WINDOW_PROVEN = 'window_proven_by_activity_stream'
CASHFLOW_NOTE = ("the broker's portfolio-history cashflow (lab.accounting.cashflow), read beside the residual: never in "
                 'the identity, never a status or a verdict')
CASHFLOW_MAX_DAYS = 7  # a longer window (no opening snapshot) is not read against daily bars
_RANK = {s: i for i, s in enumerate(STATUSES)}
_HARD = ('conflict', 'unknown_activity_type')  # reasons that make a total unavailable whatever its sources say


# ------------------------------------------------------------------ values

def _dec(v) -> Decimal | None:
    """A finite Decimal from a number or decimal text (a float by its shortest repr: the ledger's own precision), else
    None. Never a NaN or an infinity."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        if isinstance(v, float):
            d = Decimal(repr(v))
        elif isinstance(v, (int, Decimal)):
            d = Decimal(v)
        else:
            d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _num(d: Decimal | None) -> float | None:
    return float(d) if d is not None else None


def _time(s) -> datetime | None:
    """An ISO UTC instant (``Z`` or an offset; up to nine fractional digits, kept to the microsecond), else None."""
    if not isinstance(s, str) or 'T' not in s:
        return None
    text = s.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    if '.' in text:
        head, _, rest = text.partition('.')
        i = 0
        while i < len(rest) and rest[i].isdigit():
            i += 1
        text = f'{head}.{rest[:i][:6].ljust(6, "0")}{rest[i:]}'
    try:
        t = datetime.fromisoformat(text)
    except ValueError:
        return None
    return t.astimezone(timezone.utc) if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _day(s) -> datetime | None:
    """The UTC midnight of a date-only value (``YYYY-MM-DD``), else None."""
    if not isinstance(s, str) or len(s.strip()) != 10:
        return None
    try:
        return datetime.strptime(s.strip(), '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso(t: datetime | None) -> str | None:
    return t.isoformat().replace('+00:00', 'Z') if t else None


def _sym(s) -> str | None:
    """The symbol as the positions list writes it (``BTCUSD``, ``SPY``): upper case, no ``/``."""
    return s.strip().upper().replace('/', '') if isinstance(s, str) and s.strip() else None


def _fingerprint(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()


def _worst(*statuses: str) -> str:
    return max(statuses, key=lambda s: _RANK.get(s, 2)) if statuses else 'complete'


def _status(statuses: dict[str, str], reasons: list[str]) -> dict:
    """``{status, reason}`` of a total from its sources' statuses and its own reasons (``docs/operations/reconciliation.md``,
    "Status of a total"): an unavailable source or a hard reason is ``unavailable``; any other reason is at least
    ``partial``; the reason names each non-complete source as ``source:status``."""
    status = _worst(*statuses.values())
    why = [f'{k}:{v}' for k, v in statuses.items() if v != 'complete'] + reasons
    if 'unavailable' in statuses.values() or any(r.startswith(_HARD) for r in reasons):
        status = 'unavailable'
    elif reasons:
        status = _worst(status, 'partial')
    return {'status': status, 'reason': '; '.join(dict.fromkeys(why)) or None}


# ------------------------------------------------------------------ sources

def _source(records: dict, name: str) -> dict:
    """One source normalised: ``{source, as_of, status, reason, rows}`` (a snapshot also ``cash`` and ``positions``; any
    source its ``receipts`` when it carries them),
    ``unavailable`` when not supplied, when its status is not one of ``STATUSES``, or when a snapshot lacks its
    ``as_of``, ``cash`` or ``positions``."""
    raw = records.get(name)
    if not isinstance(raw, dict):
        return {'source': None, 'as_of': None, 'status': 'unavailable', 'reason': 'not_supplied', 'rows': []}
    status, reason = raw.get('status'), raw.get('reason')
    if status not in STATUSES:
        status, reason = 'unavailable', f'status_invalid:{status!r}'
    rows = raw.get('rows')
    out = {'source': raw.get('source'), 'as_of': raw.get('as_of'), 'status': status, 'reason': reason,
           'rows': [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []}
    if name in ('opening', 'closing'):
        out['cash'] = _dec(raw.get('cash'))
        acct = raw.get('account')  # the snapshot's other balances (lab.accounting.snapshot.ACCOUNT_FIELDS), read beside a residual
        out['account'] = {k: _dec(acct.get(k)) for k in snapshot.ACCOUNT_FIELDS} if isinstance(acct, dict) else None
        pos = raw.get('positions')
        if isinstance(pos, list):
            pos = {p.get('symbol'): p.get('qty') for p in pos if isinstance(p, dict)}
        out['positions'] = {_sym(k): _dec(v) for k, v in pos.items() if _sym(k)} if isinstance(pos, dict) else None
        if status != 'unavailable' and (_time(out['as_of']) is None or out['cash'] is None or out['positions'] is None
                                        or None in out['positions'].values()):
            out['status'], out['reason'] = 'unavailable', 'snapshot_incomplete: as_of, cash and every position qty are required'
    if isinstance(raw.get('receipts'), list):  # a receipted source (lab.accounting.snapshot, lab.accounting.activities) serves its receipts as evidence
        out['receipts'] = [r for r in raw['receipts'] if isinstance(r, dict)]
    if isinstance(raw.get('conflicts'), dict):  # the acquirer's own conflicts, by id: the fields that disagreed (lab.accounting.orders_census)
        out['conflicts'] = raw['conflicts']
    return out


def _window(records: dict, opening: dict, closing: dict) -> tuple[datetime | None, datetime | None]:
    w = records.get('window') if isinstance(records.get('window'), dict) else {}
    start = _time(opening['as_of']) if opening['status'] != 'unavailable' else _time(w.get('start'))
    end = _time(closing['as_of']) if closing['status'] != 'unavailable' else _time(w.get('end'))
    return start, end


def _place(row: dict, start: datetime | None, end: datetime | None, key: str = 'at') -> str:
    """``in``, ``out``, ``boundary`` (a date-only day meeting a window edge) or ``untimed`` for one row's effective
    time (``key``, else ``transaction_time``, else ``date``) against ``(start, end]``."""
    t = _time(row.get(key)) or _time(row.get('transaction_time')) or _time(row.get('date'))
    if t is not None:
        return 'in' if (start is None or t > start) and (end is None or t <= end) else 'out'
    day = _day(row.get(key)) or _day(row.get('date'))
    if day is None:
        return 'untimed'
    d0, d1 = day, day + timedelta(days=1)  # the day's instants are [d0, d1)
    if (end is not None and d0 > end) or (start is not None and d1 <= start):
        return 'out'
    if (start is None or d0 >= start) and (end is None or d1 <= end):
        return 'in'  # a day beginning at ``start`` is inside: the snapshot at midnight precedes its postings
    return 'boundary'


def _same_posting(ledger_row: dict, name: str, activity: dict) -> bool | None:
    """Whether a ledger row of ``name`` (``fills`` or ``fees``) and an activity with the same id are one posting in two
    shapes: None when the activity is not of that source's type (not comparable), else their fields compared. A fill:
    symbol, side, price, order, time (the ledger stores the activity's own) and quantity, a crypto buy's net of the
    25 bp estimate the ledger takes in coins (``lab.accounting.ledger.sync_alpaca``: the float product, or the exact one). A fee:
    type, symbol, order, amount and quantity."""
    typ = activity.get('activity_type')
    if name == 'fills':
        if typ != census.FILL:
            return None
        if (_sym(ledger_row.get('symbol')) != _sym(activity.get('symbol')) or ledger_row.get('side') != activity.get('side')
                or _dec(ledger_row.get('price')) != _dec(activity.get('price'))
                or _time(ledger_row.get('at')) != _time(activity.get('transaction_time'))
                or str(ledger_row.get('order_id') or '') != str(activity.get('order_id') or '')):
            return False
        qty, posted = _dec(ledger_row.get('qty')), _dec(activity.get('qty'))
        if qty is None or posted is None:
            return False
        if ledger_row.get('side') == 'buy' and ledger._is_crypto(str(ledger_row.get('symbol'))):
            return qty in (posted * (1 - _dec(ledger.CRYPTO_FEE)), _dec(float(posted) * (1 - ledger.CRYPTO_FEE)))
        return qty == posted
    if typ not in FEE_TYPES:
        return None
    return (ledger_row.get('activity_type') == typ and _sym(ledger_row.get('symbol')) == _sym(activity.get('symbol'))
            and str(ledger_row.get('order_id') or '') == str(activity.get('order_id') or '')
            and _dec(ledger_row.get('net_amount')) == _dec(activity.get('net_amount'))
            and _dec(ledger_row.get('qty')) == _dec(activity.get('qty')))


def _distinct(sources: dict[str, dict]) -> tuple[dict[str, list[dict]], int, dict[str, int], dict[str, list[str]], dict[str, Decimal]]:
    """Rows of the id-carrying sources with exact repeats dropped (within and across sources), the repeat count, the
    ledger rows matched by their posting in the stream (``_same_posting``, counted per ledger source; the posting is
    dropped, the ledger row kept), the conflicting ids (one id, two payloads: the sources that hold them), removed
    from every source, and the broker's own quantity of each matched fill by id (its FILL posting's ``qty``: a crypto
    buy's gross, before the coin fee the ledger nets off)."""
    seen: dict[str, tuple[str, str, dict]] = {}
    out: dict[str, list[dict]] = {}
    duplicates, matched, conflicts, posted = 0, {'fills': 0, 'fees': 0}, {}, {}
    for name in ('fills', 'fees', 'activities'):
        rows = []
        for r in sources[name]['rows']:
            rid = r.get('id')
            if rid is None or rid == '':
                rows.append(r)  # no identity: counted once as seen, flagged by the caller's row checks
                continue
            key, fp = str(rid), _fingerprint(r)
            if key in seen:
                first_fp, first_name, first = seen[key]
                same = _same_posting(first, first_name, r) if name == 'activities' and first_name != name else None
                if same is None:
                    same = first_fp == fp
                    duplicates += same
                else:
                    matched[first_name] += same
                    if same and first_name == 'fills':
                        posted[key] = _dec(r.get('qty'))
                if not same:
                    conflicts.setdefault(key, [first_name]).append(name)
                continue
            seen[key] = (fp, name, r)
            rows.append(r)
        out[name] = rows
    for name, rows in out.items():
        out[name] = [r for r in rows if str(r.get('id')) not in conflicts]
    return out, duplicates, matched, {k: sorted(set(v)) for k, v in sorted(conflicts.items())}, posted


def _gross(f: dict, qty: Decimal, posted: Decimal | None) -> tuple[Decimal, bool]:
    """(the quantity the broker traded for a ledger fill, whether it was recovered from the estimate). A crypto buy
    is stored net of the 25 bp coin fee the ledger takes off (``lab.accounting.ledger.sync_alpaca``); the broker charged cash
    for the gross and the coin fee posts as its own CFEE journal, so the identities take the gross: the matched FILL
    posting's own quantity, else the netting undone (an estimate, at the broker's nine decimals). Any other fill is
    what the ledger holds."""
    if f.get('side') != 'buy' or not ledger._is_crypto(str(f.get('symbol'))):
        return qty, False
    if posted is not None:
        return posted, False
    return (qty / (1 - _dec(ledger.CRYPTO_FEE))).quantize(Decimal('1e-9')), True


# ------------------------------------------------------------------ the reconciliation

def reconcile(records: dict) -> dict:
    """The reconciliation of ``records`` (``docs/operations/reconciliation.md``: inputs, the three questions, statuses and the
    served shape). ``records['account']`` must be the strategy account (the first implementation is strategy only);
    ``records['window']`` names ``start``/``end`` for the lines when a snapshot is unavailable."""
    account = records.get('account', ledger.STRATEGY)
    if account != ledger.STRATEGY:
        raise ValueError(f'reconcile: {account!r} is not {ledger.STRATEGY} (strategy paper account only, #372 item 1)')
    sources = {name: _source(records, name) for name in SOURCES}
    opening, closing = sources['opening'], sources['closing']
    start, end = _window(records, opening, closing)
    rows, duplicates, matched, conflicts, broker_qty = _distinct(sources)
    fills = [f for f in rows['fills'] if f.get('account') in (None, account)]
    closing_at = _time(closing['as_of']) if closing['status'] != 'unavailable' else end
    reasons: dict[str, list[str]] = defaultdict(list)
    if len(rows['fills']) != len(fills):
        reasons['fills'].append(f"other_account_rows_ignored:{len(rows['fills']) - len(fills)}")
    conflict_syms = {_sym(r.get('symbol')) for n in ('fills', 'fees', 'activities') for r in sources[n]['rows']
                     if str(r.get('id')) in conflicts}

    # cross-source evidence, both ways: a FILL or fee activity the ledger does not hold shows that source short of
    # complete; a complete stream that lacks a ledger row of the window shows the same; a complete stream that holds
    # every ledger row of the window and nothing the ledger lacks proves the window's rows of a time-cursor read
    fill_ids = {str(f.get('id')) for f in fills}
    fee_ids = {str(f.get('id')) for f in rows['fees']}
    posted = {'fills': {str(a.get('id')) for a in sources['activities']['rows'] if a.get('activity_type') == census.FILL},
              'fees': {str(a.get('id')) for a in sources['activities']['rows'] if a.get('activity_type') in FEE_TYPES}}
    unproven = {'fills': False, 'fees': False}
    acts, activity = [], {'counted': 0, 'duplicates': duplicates, 'matched': matched, 'conflicts': conflicts, 'late': 0,
                          'out_of_window': 0, 'unclassified': []}
    for a in rows['activities']:
        typ = a.get('activity_type')
        if typ == census.FILL or typ in FEE_TYPES:
            name, ids = ('fills', fill_ids) if typ == census.FILL else ('fees', fee_ids)
            if str(a.get('id')) not in ids:
                unproven[name] = True
                if sources[name]['status'] == 'complete':
                    sources[name]['status'], sources[name]['reason'] = 'partial', f'{name[:-1]}_activity_missing_from_ledger'
            continue
        acts.append(a)
    if sources['activities']['status'] == 'complete':
        for name, held in (('fills', fills), ('fees', rows['fees'])):
            src = sources[name]
            if src['status'] == 'unavailable':
                continue
            absent = sum(1 for r in held if _place(r, start, end) == 'in' and str(r.get('id')) not in posted[name])
            if absent:
                src['status'], src['reason'] = 'partial', f'ledger_{name[:-1]}_not_in_activity_stream:{absent}'
            elif src['status'] == 'partial' and not unproven[name]:
                src['status'], src['reason'] = 'complete', WINDOW_PROVEN
    # a fill or fee row with no time is never placed in the window, so no stream can prove it and no total can count it
    # (fees #3547, fills #3552): named, never counted as out of the window
    for name, held in (('fills', fills), ('fees', rows['fees'])):
        untimed = sum(1 for r in held if _place(r, start, end) == 'untimed')
        if untimed:
            code = f'{name[:-1]}_untimed:{untimed}'
            reasons[name].append(code)
            src = sources[name]
            if src['status'] != 'unavailable':
                kept = src['reason'] if src['status'] == 'partial' and src['reason'] != WINDOW_PROVEN else None
                src['status'], src['reason'] = 'partial', '; '.join(filter(None, [kept, code]))

    def late(r: dict) -> bool:
        seen = _time(r.get('observed_at'))
        return bool(closing_at and seen and seen > closing_at)

    # question 2: fills in the window
    trades, trade_n = Decimal(0), 0
    qty_by_sym: dict[str, Decimal] = defaultdict(Decimal)
    crypto: set[str] = set()
    estimated_syms: set[str] = set()  # symbols with a fill in the window whose gross is an estimate
    fees = {'reported': {'amount': Decimal(0), 'n': 0, 'in_coin': {'n': 0, 'usd': Decimal(0)}},
            'estimated': {'amount': Decimal(0), 'n': 0}, 'none': {'amount': Decimal(0), 'n': 0}, 'omitted': {'amount': None, 'n': 0}}
    fills_of_order: dict[str, Decimal] = defaultdict(Decimal)
    for f in fills:
        sym = _sym(f.get('symbol'))
        qty, price, side = _dec(f.get('qty')), _dec(f.get('price')), f.get('side')
        if sym is None or qty is None or side not in ('buy', 'sell', 'sell_short'):
            reasons['fills'].append('fill_row_invalid')
            continue
        if ledger._is_crypto(str(f.get('symbol'))):
            crypto.add(sym)
        qty, estimated = _gross(f, qty, broker_qty.get(str(f.get('id'))))
        if f.get('order_id') not in (None, ''):
            fills_of_order[str(f['order_id'])] += qty
        place = _place(f, start, end)
        if place != 'in':  # an estimate here only feeds the order check, never the identities
            activity['out_of_window'] += place != 'untimed'  # an untimed fill is named above, never out of the window
            continue
        if estimated:
            reasons['fills'].append(CRYPTO_GROSS_ESTIMATED)
            estimated_syms.add(sym)
        if price is None:
            reasons['fills'].append('fill_price_missing')
            continue
        trade_n += 1
        # the broker moves cash per fill, in cents; an option contract is priced per share (x options_fence.MULTIPLIER)
        cost = (qty * price * options_fence.multiplier(f.get('symbol'))).quantize(CENT, rounding=ROUND_HALF_UP)
        trades += -cost if side == 'buy' else cost
        qty_by_sym[sym] += qty if side == 'buy' else -qty
        basis = f.get('fee_basis')
        if basis == 'estimated':
            fees['estimated']['n'] += 1
            fees['estimated']['amount'] += _dec(f.get('fee_estimated')) or Decimal(0)
        elif basis == 'none':  # a US equity: zero is the fee (ledger ``_basis``), nothing sits in the residual
            fees['none']['n'] += 1
        elif basis == 'omitted':
            fees['omitted']['n'] += 1
        elif basis != 'reported':
            reasons['fills'].append('fee_basis_missing')

    # question 3: account activity in the window (fees from the ledger's fee rows; the rest from the stream)
    lines: dict[str, dict] = {k: {'amount': Decimal(0), 'n': 0} for k in LINES}
    journals: dict[str, Decimal] = defaultdict(Decimal)
    splits: dict[str, Decimal] = defaultdict(Decimal)
    split_missing: set[str] = set()
    for r in rows['fees']:
        place = _place(r, start, end)
        if place == 'boundary':
            reasons['fees'].append('date_only_on_boundary')
        if place != 'in':
            activity['out_of_window'] += place == 'out'
            continue
        activity['counted'] += 1
        activity['late'] += late(r)
        cost, valuation = _dec(r.get('cost_usd')), r.get('valuation')
        if valuation == 'cash' and cost is not None:
            fees['reported']['n'] += 1
            fees['reported']['amount'] += cost
        elif valuation == 'coins' and cost is not None:
            fees['reported']['in_coin']['n'] += 1
            fees['reported']['in_coin']['usd'] += cost
            coin, sym = _dec(r.get('qty')), _sym(r.get('symbol'))
            if coin is None or sym is None:
                reasons['fees'].append('coin_fee_qty_missing')
            else:
                journals[sym] += coin  # the activity's own signed quantity, applied once
        else:
            reasons['fees'].append('unvalued_fee_rows')
    lines['fees_reported'] = {'amount': fees['reported']['amount'], 'n': fees['reported']['n']}
    lines['trades'] = {'amount': trades, 'n': trade_n}
    for a in acts:
        place = _place(a, start, end, key='transaction_time')
        if place == 'boundary':
            reasons['activities'].append('date_only_on_boundary')
        if place == 'untimed':
            reasons['activities'].append('effective_time_missing')
        if place != 'in':
            activity['out_of_window'] += place == 'out'
            continue
        activity['counted'] += 1
        activity['late'] += late(a)
        typ = a.get('activity_type')
        term = census.CASH_TERMS.get(typ) if isinstance(typ, str) else None
        if term is None:
            activity['unclassified'].append(str(a.get('id')))
            reasons['activities'].append('unknown_activity_type')
            continue
        if a.get('status') not in (None, 'executed'):
            reasons['activities'].append('activity_status_unknown')
            continue
        amount = _dec(a.get('net_amount'))
        if amount is None:
            reasons['activities'].append('amount_missing')
        else:
            lines[term]['amount'] += amount
            lines[term]['n'] += 1
        sym, qty = _sym(a.get('symbol')), _dec(a.get('qty'))
        if typ in census.SIGNED_QTY_TYPES:
            if sym is None or qty is None:
                reasons['activities'].append('journal_qty_missing')
            else:
                journals[sym] += qty
        elif typ in census.RATIO_TYPES:
            if sym is None or qty is None:
                split_missing.add(sym or '?')
            else:
                splits[sym] += qty
    activity['unclassified'].sort()

    # allocation transfers: reported apart, never a flow
    alloc = sources['allocations']
    known = alloc['status'] != 'unavailable'
    allocation = {'status': alloc['status'], 'transfers': len(alloc['rows']) if known else None,
                  'usd': _num(sum((_dec(r.get('usd')) or Decimal(0) for r in alloc['rows']), Decimal(0))) if known else None,
                  'note': ALLOCATION_NOTE}

    # the cash identity
    conflict_reason = ['conflict:' + ','.join(conflicts)] if conflicts else []
    served_lines = {}
    for k, v in lines.items():
        src = LINE_SOURCE[k]
        st = _status({src: sources[src]['status']}, reasons[src] + conflict_reason)
        served_lines[k] = {'amount': _num(v['amount']) if st['status'] != 'unavailable' else None, 'n': v['n'], **st}
    cash = _status({k: sources[k]['status'] for k in ('opening', 'closing', 'fills', 'fees', 'activities')},
                   reasons['fills'] + reasons['fees'] + reasons['activities'] + conflict_reason)
    cash.update(opening=_num(opening['cash']) if opening['status'] != 'unavailable' else None,
                closing=_num(closing['cash']) if closing['status'] != 'unavailable' else None, lines=served_lines,
                fees={'reported': {'amount': _num(fees['reported']['amount']), 'n': fees['reported']['n'],
                                   'in_coin': {'n': fees['reported']['in_coin']['n'], 'usd': _num(fees['reported']['in_coin']['usd'])}},
                      'estimated': {'amount': _num(fees['estimated']['amount']), 'n': fees['estimated']['n']},
                      'none': {'amount': 0.0, 'n': fees['none']['n']},
                      'omitted': {'amount': None, 'n': fees['omitted']['n']}},
                expected_closing=None, residual=None, balanced=None)
    if cash['status'] == 'complete':
        expected = (opening['cash'] + lines['external_flows']['amount'] + lines['dividends_interest']['amount']
                    + lines['corporate_actions']['amount'] + trades - fees['reported']['amount'])
        residual = closing['cash'] - expected
        cash.update(expected_closing=_num(expected), residual=_num(residual), balanced=residual == 0)
    cash['account'] = _account_moves(opening, closing)
    cash['broker_cashflow'] = _broker_cashflow(records.get('cashflow'), start, end, sources['activities'],
                                               _dec(cash['residual']) if cash['residual'] is not None else None)

    # the position identity, per symbol
    symbols = set(qty_by_sym) | set(journals) | set(splits) | split_missing | conflict_syms
    for snap in (opening, closing):
        if snap['status'] != 'unavailable':
            symbols |= set(snap['positions'])
    need = {k: sources[k]['status'] for k in ('opening', 'closing', 'fills', 'fees', 'activities')}
    positions = {}
    for sym in sorted(s for s in symbols if s):
        why = [r for r in reasons['fills'] if r != CRYPTO_GROSS_ESTIMATED] + [r for r in reasons['activities'] if r.startswith('unknown_activity')]
        why += [CRYPTO_GROSS_ESTIMATED] if sym in estimated_syms else []
        why += ['split_qty_missing'] if sym in split_missing else []
        why += ['conflict:' + sym] if sym in conflict_syms else []
        st = _status(need, why)
        o = opening['positions'].get(sym, Decimal(0)) if opening['status'] != 'unavailable' else None
        c = closing['positions'].get(sym, Decimal(0)) if closing['status'] != 'unavailable' else None
        moved = qty_by_sym.get(sym, Decimal(0)), journals.get(sym, Decimal(0)), splits.get(sym, Decimal(0))
        row = {**st, 'opening': _num(o), 'fills': _num(moved[0]), 'journals': _num(moved[1]), 'splits': _num(moved[2]),
               'expected_closing': None, 'closing': _num(c), 'residual': None, 'balanced': None}
        if st['status'] == 'complete':
            expected = o + sum(moved, Decimal(0))
            row.update(expected_closing=_num(expected), residual=_num(c - expected), balanced=c - expected == 0)
        positions[sym] = row
    pos_status = (_worst(*(p['status'] for p in positions.values())) if positions
                  else _status({k: need[k] for k in ('opening', 'closing', 'fills')}, [])['status'])

    # question 1: the order lifecycle, over every fill supplied
    orders = _orders(sources, fills_of_order, fills, crypto, conflict_reason, broker_qty)

    served = {k: {kk: v for kk, v in s.items() if kk not in ('cash', 'positions', 'rows')} | {'rows': len(s['rows'])}
              for k, s in sources.items()}
    return {'contract': CONTRACT, 'account': account, 'status': _worst(cash['status'], pos_status, orders['status']),
            'window': {'start': _iso(start), 'end': _iso(end)}, 'sources': served, 'cash': cash,
            'positions': {'status': pos_status, 'symbols': positions}, 'orders': orders, 'activity': activity,
            'allocation': allocation}


def _account_moves(opening: dict, closing: dict) -> dict:
    """``cash.account``: the snapshots' other balances (``lab.accounting.snapshot.ACCOUNT_FIELDS``) at the opening and the closing
    and how much each moved between them, so a cash residual is read against the broker's own figures (accrued fees,
    pending transfers, the market values the equity is made of) instead of guessed at. Never enters the identity; a
    field either snapshot lacks moves ``None``."""
    o = opening.get('account') if opening['status'] != 'unavailable' else None
    c = closing.get('account') if closing['status'] != 'unavailable' else None
    moved = {k: _num(c[k] - o[k]) if o and c and o.get(k) is not None and c.get(k) is not None else None
             for k in snapshot.ACCOUNT_FIELDS}
    return {'opening': {k: _num(o.get(k)) for k in snapshot.ACCOUNT_FIELDS} if o else None,
            'closing': {k: _num(c.get(k)) for k in snapshot.ACCOUNT_FIELDS} if c else None, 'moved': moved}


def _broker_cashflow(raw, start: datetime | None, end: datetime | None, stream: dict, residual: Decimal | None) -> dict:
    """``cash.broker_cashflow`` (#2437): the broker's own cashflow of the window's daily bars (``lab.accounting.cashflow``),
    by type, so a flow the activity stream never serves (a JNLC journal) is named beside the cash residual instead of
    left unexplained. The window's bars are the UTC days from its start's to the day before its end's (the start's
    day alone when both fall on one day). ``not_in_stream``: the types with a non-zero amount of which a ``complete``
    stream has no posting in or on the edge of the window (``None`` while the stream is not complete: unproven).
    ``explained_by``: the types whose amount equals the residual to the cent, else all of ``not_in_stream`` when their
    sum does; ``None`` without a residual or a complete stream. ``partial`` when a window day has no bar or its bar was
    read before the day ended; ``unavailable`` (never zero) when the read is missing or malformed. Evidence only
    (``CASHFLOW_NOTE``)."""
    out = {'source': None, 'as_of': None, 'status': 'unavailable', 'reason': 'not_supplied', 'bars': [], 'by_type': None,
           'not_in_stream': None, 'explained_by': None, 'note': CASHFLOW_NOTE}
    if not isinstance(raw, dict):
        return out
    out.update(source=raw.get('source'), as_of=raw.get('as_of'), status=raw.get('status'), reason=raw.get('reason'))
    if out['status'] not in STATUSES:
        out.update(status='unavailable', reason=f"status_invalid:{out['status']!r}")
    if out['status'] == 'unavailable':
        return out
    read, got = _time(raw.get('as_of')), raw.get('bars')
    if not isinstance(got, dict) or read is None or start is None or end is None:
        return {**out, 'status': 'unavailable', 'reason': 'bars, as_of and the window are required'}
    first = start.date()
    days = [first + timedelta(days=i) for i in range((end.date() - first).days)] or [first]
    if len(days) > CASHFLOW_MAX_DAYS:
        return {**out, 'status': 'unavailable', 'reason': f'window_over_{CASHFLOW_MAX_DAYS}_days'}
    why: list[str] = []
    by_type: dict[str, Decimal] = defaultdict(Decimal)
    for d in days:
        bar = got.get(d.isoformat())
        if not isinstance(bar, dict):
            why.append(f'no_bar:{d.isoformat()}')
            continue
        if read < datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(days=1):
            why.append(f'bar_read_before_day_end:{d.isoformat()}')
        for typ, v in bar.items():
            amount = _dec(v)
            if amount is None:
                return {**out, 'status': 'unavailable', 'reason': f'amount_invalid:{typ}'}
            by_type[str(typ)] += amount
    nonzero = {k: v for k, v in sorted(by_type.items()) if v}
    out.update(bars=[d.isoformat() for d in days], by_type={k: _num(v) for k, v in nonzero.items()},
               status='partial' if why else 'complete', reason='; '.join(why) or None)
    if stream['status'] != 'complete':
        out['reason'] = '; '.join(why + [f"activities:{stream['status']}"])
        return out
    posted = {a.get('activity_type') for a in stream['rows']
              if _place(a, start, end, key='transaction_time') in ('in', 'boundary')}
    missing = {k: v.quantize(CENT, rounding=ROUND_HALF_UP) for k, v in nonzero.items() if k not in posted}
    out['not_in_stream'] = {k: _num(v) for k, v in missing.items()}
    if residual is not None:
        r = residual.quantize(CENT, rounding=ROUND_HALF_UP)
        single = sorted(k for k, v in missing.items() if r and v == r)
        out['explained_by'] = single or (sorted(missing) if r and missing and sum(missing.values()) == r else [])
    return out


def _float_slack(qty: float, estimated: bool) -> Decimal:
    """How far a ledger quantity can sit from the broker's decimal by representation alone: ``FLOAT_ULPS`` ulps of the
    stored float64, plus half the nine-decimal quantum when it is an estimated crypto-buy gross (``_gross``). About
    1e-15 of the quantity, so a real shortfall (one unit in a million, and far less) is still a mismatch."""
    slack = Decimal(FLOAT_ULPS * math.ulp(abs(qty)))
    return slack + ESTIMATE_QUANTUM if estimated else slack


def _orders(sources: dict, fills_of_order: dict[str, Decimal], fills: list[dict], crypto: set[str], conflict_reason: list[str],
            broker_qty: dict[str, Decimal] | None = None) -> dict:
    """Question 1 (``docs/operations/reconciliation.md``): each terminal order's fills, over the order's whole life, against its
    ``filled_qty``; an order that is not terminal is ``open_at_snapshot``; a fill whose order a complete list lacks
    is a mismatch. Never compared with the window. ``mismatched`` names at most ``FINDINGS_NAMED`` ids, equities
    first, with every mismatch counted in ``mismatched_n`` and the crypto ones in ``mismatched_crypto``;
    ``unmatched_fills`` names the first fills no listed order carries. A fill after the census was read
    (``as_of``) cannot be in it: counted in ``fills_after_census``, left out of the order sums and never a mismatch."""
    src = sources['orders']
    out = {'total': 0, 'reconciled': 0, 'open_at_snapshot': 0, 'mismatched': [], 'mismatched_n': 0, 'mismatched_crypto': 0,
           'fills_without_order': 0, 'unmatched_fills': [], 'fills_after_census': 0, 'balanced': None}
    need = {'orders': src['status'], 'fills': sources['fills']['status']}
    if src['status'] == 'unavailable':
        return {**_status(need, []), **out}
    observed = _time(src.get('as_of'))
    after = [f for f in fills if observed and (_time(f.get('at')) or observed) > observed]
    out['fills_after_census'] = len(after)
    late_of_order: dict[str, Decimal] = defaultdict(Decimal)
    for f in after:
        if f.get('order_id') not in (None, '') and _dec(f.get('qty')) is not None:
            late_of_order[str(f['order_id'])] += _gross(f, _dec(f['qty']), (broker_qty or {}).get(str(f.get('id'))))[0]  # as summed
    fills = [f for f in fills if f not in after]
    slack_of_order: dict[str, Decimal] = defaultdict(Decimal)  # the float64 bound of the quantities the ledger supplied
    for f in fills:
        qty = _dec(f.get('qty'))
        if f.get('order_id') not in (None, '') and qty is not None and str(f.get('id')) not in (broker_qty or {}):
            slack_of_order[str(f['order_id'])] += _float_slack(float(qty), _gross(f, qty, None)[1])
    why, ids, mismatched = [], set(), []
    for o in src['rows']:
        oid = o.get('id')
        if oid in (None, ''):
            why.append('order_without_id')
            continue
        ids.add(str(oid))
        out['total'] += 1
        if o.get('status') not in TERMINAL:
            out['open_at_snapshot'] += 1
            continue
        filled = _dec(o.get('filled_qty'))
        if filled is None:
            why.append('filled_qty_missing')
            continue
        is_crypto = _sym(o.get('symbol')) in crypto
        summed = fills_of_order.get(str(oid), Decimal(0)) - late_of_order.get(str(oid), Decimal(0))
        if abs(summed - filled) <= slack_of_order.get(str(oid), Decimal(0)):  # exact but for the float64 (#3560)
            out['reconciled'] += 1
        else:
            mismatched.append((is_crypto, str(oid)))
    # the ids named first are the equity ones; the rest are counted
    out['mismatched'] = [oid for _, oid in sorted(mismatched)][:FINDINGS_NAMED]
    out['mismatched_n'] = len(mismatched)
    out['mismatched_crypto'] = sum(1 for is_crypto, _ in mismatched if is_crypto)
    unmatched = [f for f in fills if f.get('order_id') not in (None, '') and str(f['order_id']) not in ids]
    out['fills_without_order'] = len(unmatched)
    out['unmatched_fills'] = [{k: f.get(k) for k in ('id', 'symbol', 'side', 'qty', 'at', 'order_id')} for f in unmatched[:FINDINGS_NAMED]]
    if out['fills_without_order'] and src['status'] != 'complete':
        why.append('fills_without_order_unproven')
    st = _status(need, why + conflict_reason)
    if st['status'] == 'complete':
        out['balanced'] = not out['mismatched_n'] and not out['fills_without_order']
    return {**st, **out}


# ------------------------------------------------------------------ the desk's records today

NO_OPENING = 'no opening snapshot is stored yet: the account job writes one at its first current read of each UTC day (lab.snapshot)'
FILLS_PARTIAL = 'ledger sync resumes from MAX(at), not an activity cursor; bounds unproven (CENSUS52 v1.1 §2)'
FEES_PARTIAL = 'ledger fee read uses a time checkpoint with a one-day overlap, not an ID cursor; bounds unproven'
ORDERS_UNAVAILABLE = ("the account job's order rows carry no order id and are one page of 100; "
                      'the lifecycle read is a separately sanctioned acquisition')
ORDERS_PARTIAL = ("the account job's order page: the newest 100 orders by time, no ID cursor, no terminal page; "
                  'bounds unproven (CENSUS52 v1.1 §4A), so a fill without an order on the page is not a mismatch')
ORDERS_NOT_READ = 'the account read carries no order rows'
ORDER_COLS = ('id', 'symbol', 'side', 'qty', 'filled_qty', 'status', 'submitted_at')
ACTIVITIES_UNAVAILABLE = ('no activity stream is stored yet: the account job acquires it once per UTC day after the opening '
                          'snapshot (lab.activities)')
ALLOCATIONS_UNAVAILABLE = 'sleeve capital flows are not read in this slice; they never enter the identities'
FEE_COLS = 'id, activity_type, order_id, symbol, qty, price, net_amount, cost_usd, valuation, at, observed_at'


def _other_venue(rec: dict) -> bool:
    """An attempt line another venue answered. A line that names its ``venue`` (``fill_nav.record_split``, since #2839)
    is another venue's unless it says ``alpaca``, so a Bybit request that raised (no order id) is never an Alpaca
    attempt. An older line falls back to the id's shape: an ``order_id`` of all decimal digits (Bybit and OKX demo order
    ids; Alpaca's are UUIDs); no ``order_id``, a UUID or any other shape stays an Alpaca attempt. The crypto sleeves'
    Bybit demo orders share ``fill_splits.jsonl`` since 2026-10-28 (#2827)."""
    venue = rec.get('venue')
    if isinstance(venue, str) and venue:
        return venue != 'alpaca'
    oid = rec.get('order_id')
    return isinstance(oid, (str, int)) and not isinstance(oid, bool) and str(oid).isascii() and str(oid).isdigit()


def local_attempts(start: str | None, end: str | None, splits: Path | None = None) -> tuple[dict | None, str | None]:
    """The desk's own order attempts on the strategy account submitted in ``[start, end)``, for the order census's
    jointly-missing check (``docs/operations/reconciliation.md``, "Order attempts"): ``({cid: submitted_at}, reason)``, read-only
    from ``fill_splits.jsonl`` (``ledger.split_records``: one line per order ``lab.trading.live`` sent since
    ``ledger.SPLITS_SINCE``, every path, whether the broker accepted it or the request raised). ``reason`` is the
    statement that the record covers the window, for census when no attempt is left (``declared_empty``); None when
    ``start`` precedes the record (an empty set then proves nothing). A submission the broker refused with HTTP 4xx
    (``ledger._refused``) created no order and is left out, as is an order another venue answered (``_other_venue``:
    a numeric Bybit or OKX demo id, never an Alpaca order); a request that raised otherwise may have reached the
    broker and is kept; an unreadable ``submitted_at`` is kept (it may fall in the window). ``(None, None)`` when the
    window does not parse, the record file does not exist (absent is not empty) or it cannot be read (logged): census
    then says ``local_attempts_not_supplied``."""
    s, e = snapshot._instant(start), snapshot._instant(end)
    if s is None or e is None:
        return None, None
    try:
        splits = Path(splits) if splits is not None else ledger.DB.parent / ATTEMPTS_FILE
        if not splits.exists():
            return None, None
        records = ledger.split_records(splits)
    except Exception:
        log.exception('reconcile: the order attempt record could not be read; attempts not supplied')
        return None, None
    attempts: dict[str, str | None] = {}
    for r in records:
        cid = r.get('cid')
        if not isinstance(cid, str) or not cid or cid in attempts or ledger._refused(r) or _other_venue(r):
            continue
        t = snapshot._instant(r.get('submitted_at'))
        if t is None or s <= t < e:
            attempts[cid] = r.get('submitted_at')
    covered = snapshot._instant(ledger.SPLITS_SINCE)
    reason = (f'no lab.live order attempt (fill_splits.jsonl, the attempt record since {ledger.SPLITS_SINCE}) submitted in '
              f'[{start}, {end}); probe orders (lab.probe) are not in that record' if covered and s >= covered else None)
    return attempts, reason


def _ledger_sources(path: Path | None) -> tuple[dict, dict]:
    """The ledger's fills (with their fee basis) and reported fee rows of the strategy account as the ``fills`` and
    ``fees`` sources, read-only, both ``partial`` (time-cursor reads; the activity stream may prove a window's rows,
    ``reconcile``); ``unavailable`` with the reason when the ledger is missing or unreadable. Never creates it."""
    fills = {'source': 'ledger fills (lab.ledger v4/v6)', 'as_of': None, 'status': 'unavailable', 'reason': 'ledger_not_found', 'rows': []}
    fees = {'source': 'ledger alpaca_fees (lab.ledger v5)', 'as_of': None, 'status': 'unavailable', 'reason': 'ledger_not_found', 'rows': []}
    try:
        con = ledger._ro(path or ledger.DB)
    except Exception as e:  # the file cannot be opened
        fills['reason'] = fees['reason'] = f'ledger_unreadable: {type(e).__name__}'
        return fills, fees
    if con is None:  # no ledger file: never created by a read
        return fills, fees
    try:
        where, params = ledger._where(con, {'alpaca': ledger.STRATEGY})
        rows = [dict(r) for r in con.execute(f'SELECT {ledger.FILL_COLS}, f.account FROM fills f WHERE {where} ORDER BY f.at, f.id', params)]
        rows = ledger.fee_fields(rows, con)
        fills.update(status='partial', reason=FILLS_PARTIAL, rows=rows, as_of=max((r['at'] for r in rows if r.get('at')), key=lambda t: str(ledger.utc_stamp(t)), default=None))
        if ledger._table(con, 'alpaca_fees'):
            fee_rows = [dict(r) for r in con.execute(f'SELECT {FEE_COLS} FROM alpaca_fees WHERE account = ? ORDER BY at, id',
                                                     (ledger.STRATEGY,))]
            fees.update(status='partial', reason=FEES_PARTIAL, rows=fee_rows,
                        as_of=max((r['observed_at'] for r in fee_rows if r.get('observed_at')), default=None))
        else:
            fees['reason'] = 'ledger_pre_v5: no alpaca_fees table'
    except Exception as e:
        fills.update(status='unavailable', reason=f'ledger_unreadable: {type(e).__name__}', rows=[])
        fees.update(status='unavailable', reason=f'ledger_unreadable: {type(e).__name__}', rows=[])
    finally:
        con.close()
    return fills, fees


def _option_rows(value: dict) -> list:
    """The account job's option positions (``live.options_view``, served apart from ``positions``, #2613): the broker's
    cash and equity include them, so the closing snapshot holds the whole account."""
    opts = value.get('options')
    rows = opts.get('positions') if isinstance(opts, dict) else None
    return rows if isinstance(rows, list) else []


def from_ledger(account_value: dict | None, now: datetime | None = None, path: Path | None = None,
                snapshots: Path | None = None, activity_dir: Path | None = None, order_dir: Path | None = None,
                splits: Path | None = None, cashflow_dir: Path | None = None) -> dict:
    """The records of the strategy account as the desk stores them, read-only: the ledger's fills with their fee
    basis and its reported fee rows (both ``partial``: time-cursor reads), the account job's current read as the
    closing snapshot (``complete`` when current, else ``unavailable`` with the read's failure), the newest stored
    daily opening snapshot before it (``lab.accounting.snapshot``, ``complete`` when its bodies match their receipts), the newest
    daily activity acquisition (``lab.accounting.activities``, ``complete`` only when census proves it covers the window), the
    newest daily order census read after the window start (``lab.accounting.orders_census``, checked against the desk's own
    attempts in the window, ``local_attempts`` from ``fill_splits.jsonl`` beside the ledger, ``splits`` to name it;
    ``complete`` only when census proves it; the account job's order page, ``partial``, when none is stored), and
    every other source ``unavailable`` with the reason. Never creates the ledger; a missing or unreadable file is ``unavailable``."""
    now = now or datetime.now(timezone.utc)
    value = account_value if isinstance(account_value, dict) else {}
    a = value.get('account') if isinstance(value.get('account'), dict) else None
    closing = {'source': 'account job (lab.live.status)', 'as_of': None, 'status': 'unavailable', 'reason': 'not_read_yet'}
    if a and a.get('status') == 'current' and not a.get('error') and isinstance(value.get('positions'), list):
        closing.update(as_of=a.get('asOf'), status='complete', reason=None, cash=a.get('cash'),
                       positions=[{'symbol': p.get('symbol'), 'qty': p.get('qty')} for p in value['positions'] + _option_rows(value)
                                  if isinstance(p, dict)],
                       account={'equity': a.get('equity'), 'last_equity': a.get('lastEquity'),  # what the live read carries
                                'long_market_value': a.get('positionMarketValue'), 'short_market_value': a.get('shortMarketValue')})
    elif a and a.get('error'):
        closing['reason'] = f"account read failed: {str(a.get('error'))[:120]}"
    fills, fees = _ledger_sources(path)
    end = closing.get('as_of') or now.isoformat(timespec='seconds').replace('+00:00', 'Z')
    orders = {'source': 'account job order page (lab.live.status)', 'as_of': None, 'status': 'unavailable',
              'reason': ORDERS_NOT_READ, 'rows': []}
    page = value.get('orders') if isinstance(value.get('orders'), list) else None
    if page is not None:
        rows = [{k: o.get(k) for k in ORDER_COLS} for o in page if isinstance(o, dict)]
        if any(r['id'] not in (None, '') for r in rows):  # rows from before the id was carried stay unavailable
            orders.update(status='partial', reason=ORDERS_PARTIAL, rows=rows, as_of=closing.get('as_of'))
        else:
            orders['reason'] = ORDERS_UNAVAILABLE
    opening = snapshot.opening(before=closing.get('as_of'), root=snapshots) or \
        {'source': 'none', 'as_of': None, 'status': 'unavailable', 'reason': NO_OPENING}
    start = opening['as_of'] if opening['status'] != 'unavailable' else ledger.START
    acts = activities.latest(start, end, root=activity_dir) or \
        {'source': 'none', 'as_of': None, 'status': 'unavailable', 'reason': ACTIVITIES_UNAVAILABLE, 'rows': []}
    attempts, why = local_attempts(start, end, splits or (path or ledger.DB).parent / ATTEMPTS_FILE)
    orders = orders_census.latest(start, end, root=order_dir, local_cids=attempts, local_cids_empty_reason=why) \
        or orders  # the receipted walk when one is stored, checked against the desk's attempts, else the page
    return {'account': ledger.STRATEGY, 'window': {'start': ledger.START, 'end': end},
            'opening': opening,
            'closing': closing, 'fills': fills, 'fees': fees,
            'orders': orders,
            'activities': acts, 'cashflow': cashflow.latest(root=cashflow_dir),
            'allocations': {'source': 'none', 'as_of': None, 'status': 'unavailable', 'reason': ALLOCATIONS_UNAVAILABLE, 'rows': []}}


def view(account_value: dict | None, now: datetime | None = None, path: Path | None = None,
         snapshots: Path | None = None, activity_dir: Path | None = None, order_dir: Path | None = None,
         splits: Path | None = None, cashflow_dir: Path | None = None) -> dict:
    """``/api/system`` ``reconciliation``: ``reconcile(from_ledger(...))``, read-only."""
    return reconcile(from_ledger(account_value, now, path, snapshots, activity_dir, order_dir, splits, cashflow_dir))


NO_CLOSED_DAY = ('no settled day yet: the last settled day runs from one daily opening snapshot to the next with a '
                 'day after it for late postings (lab.snapshot), and fewer than three are stored')


def closed_day(path: Path | None = None, snapshots: Path | None = None, activity_dir: Path | None = None,
               order_dir: Path | None = None, splits: Path | None = None, cashflow_dir: Path | None = None) -> dict:
    """The records of the last settled day, read-only: the window from the third-newest stored opening snapshot to
    the second-newest (``lab.accounting.snapshot``: the closing is the next day's opening), a whole day before the newest
    snapshot, so the postings that reach the broker's stream late (a crypto fee posts the next day) are in. The
    ledger's fills and fee rows; the newest activity acquisition (read right after the newest snapshot, so it
    observed through the window's end and the day after, and from ``LOOKBACK`` before it, so from before the window's
    start: it can be ``complete`` for this window, which the live window's stream never is once the closing read
    moves on) and the newest order census read after the window's start, checked against the desk's own attempts.
    The sources that are not acquired are ``unavailable``; without three snapshots the closing is ``unavailable``
    with ``NO_CLOSED_DAY`` and the window starts at the oldest snapshot stored."""
    newest = snapshot.opening(root=snapshots)
    closing = snapshot.opening(before=newest['as_of'], root=snapshots) if newest else None
    opening = snapshot.opening(before=closing['as_of'], root=snapshots) if closing else None
    if opening is None:
        opening = closing or newest or {'source': 'none', 'as_of': None, 'status': 'unavailable', 'reason': NO_OPENING}
        closing = {'source': snapshot.SOURCE, 'as_of': None, 'status': 'unavailable', 'reason': NO_CLOSED_DAY}
    start = opening['as_of'] if opening['status'] != 'unavailable' else ledger.START
    end = closing['as_of'] or _iso(datetime.now(timezone.utc))
    fills, fees = _ledger_sources(path)
    acts = activities.latest(start, end, root=activity_dir) or \
        {'source': 'none', 'as_of': None, 'status': 'unavailable', 'reason': ACTIVITIES_UNAVAILABLE, 'rows': []}
    attempts, why = local_attempts(start, end, splits or (path or ledger.DB).parent / ATTEMPTS_FILE)
    orders = orders_census.latest(start, end, root=order_dir, local_cids=attempts, local_cids_empty_reason=why) or \
        {'source': orders_census.SOURCE, 'as_of': None, 'status': 'unavailable', 'rows': [],
         'reason': 'no order census read after the window start is stored (lab.orders_census)'}
    return {'account': ledger.STRATEGY, 'window': {'start': start, 'end': end}, 'opening': opening, 'closing': closing,
            'fills': fills, 'fees': fees, 'orders': orders, 'activities': acts,
            'cashflow': cashflow.latest(root=cashflow_dir),
            'allocations': {'source': 'none', 'as_of': None, 'status': 'unavailable', 'reason': ALLOCATIONS_UNAVAILABLE, 'rows': []}}


def view_closed_day(path: Path | None = None, snapshots: Path | None = None, activity_dir: Path | None = None,
                    order_dir: Path | None = None, splits: Path | None = None, cashflow_dir: Path | None = None) -> dict:
    """``/api/system`` ``reconciliation_day``: ``reconcile(closed_day(...))``, the last settled day, read-only."""
    return reconcile(closed_day(path, snapshots, activity_dir, order_dir, splits, cashflow_dir))


# ------------------------------------------------------------------ the record of settled days

RECORD_DIR = 'reconciliation'  # <LAB_LIVE_DIR>/reconciliation/<day>.json: one verdict per settled day, kept
RECORD_REFRESH = timedelta(hours=1)  # a day whose verdict is not complete is re-judged at most this often
RECORD_DAYS = 28  # days the served history carries (four weeks: real-money precondition 1, docs/strategy/live-roadmap.md §4)
CLEAN_WEEKS_TARGET = 4
_RECORD_WARNED: dict = {}


def record_directory() -> Path:
    from lab.trading import live
    return live.STATE_DIR / RECORD_DIR


def _record(out: dict, now: datetime) -> dict:
    """The compact verdict of one settled day from a reconciliation: what the four-week record needs (statuses,
    residuals, what was unbalanced), never the rows. ``day`` is the date the window opens on (the daily opening
    snapshot is taken just after midnight UTC, so the settled day is the calendar day it starts). ``clean`` needs the
    cash, every position and the orders balanced; an order check that is not ``True`` (unknown included) is not clean."""
    cash, positions, orders = out['cash'], out['positions'], out['orders']
    syms = positions['symbols']
    return {'contract': out['contract'], 'account': out['account'], 'day': out['window']['start'][:10], 'window': out['window'],
            'recorded_at': _iso(now), 'status': out['status'],
            'clean': (out['status'] == 'complete' and bool(cash['balanced']) and all(p['balanced'] for p in syms.values())
                      and orders['balanced'] is True),
            'cash': {'status': cash['status'], 'reason': cash['reason'], 'residual': cash['residual'], 'balanced': cash['balanced'],
                     'lines': {k: v['amount'] for k, v in cash['lines'].items()},  # what the residual is read against
                     'account_moved': {k: v for k, v in (cash.get('account') or {}).get('moved', {}).items() if v},
                     'broker_cashflow': {k: (cash.get('broker_cashflow') or {}).get(k)
                                         for k in ('status', 'by_type', 'not_in_stream', 'explained_by')}},
            'positions': {'status': positions['status'], 'symbols': len(syms),
                          'unbalanced': sorted(s for s, p in syms.items() if p['balanced'] is False),
                          'residuals': {s: p['residual'] for s, p in sorted(syms.items()) if p['balanced'] is False},  # _settle
                          'unsolved': sorted(s for s, p in syms.items() if p['status'] != 'complete')},
            'orders': {'status': orders['status'], 'reason': orders['reason'], 'balanced': orders['balanced'],
                       'mismatched': orders['mismatched_n'], 'mismatched_ids': orders['mismatched'],
                       'mismatched_crypto': orders['mismatched_crypto'], 'fills_without_order': orders['fills_without_order']},
            'sources': {k: {'status': v['status'], 'reason': v['reason']} for k, v in out['sources'].items()}}


def _with_venue(rec: dict, splits: Path, venue_dir: Path | None) -> dict:
    """The verdict with the crypto venue's order census (``lab.accounting.venue_census.judge``, #2839) as its own source
    ``bybit_orders``, its detail under ``venue_orders``. Report-only while ``venue_census.GATES_CLEAN`` is False: the
    day's ``status`` and ``clean`` stay as ``_record`` computed them; with it on, ``status`` is the worse of the two and
    ``clean`` needs the census ``complete`` too. A day whose window starts before the census began is returned
    unchanged, so no day kept before it is broken or blessed by it. A judgement that raises is ``unavailable`` with its
    reason."""
    from lab.accounting import venue_census
    try:
        src = venue_census.judge(rec['window']['start'], rec['window']['end'], splits, venue_dir)
    except Exception as e:  # noqa: BLE001 - visible in the verdict, never raised into the account job
        src = {'source': venue_census.SOURCE, 'venue': venue_census.VENUE, 'status': 'unavailable',
               'reason': f'venue_census_failed: {type(e).__name__}: {str(e)[:80]}'}
    if src is None:
        return rec
    out = {**rec, 'sources': {**rec['sources'], venue_census.KEY: {'status': src['status'], 'reason': src['reason']}},
           'venue_orders': src}
    if venue_census.GATES_CLEAN:
        out.update(status=_worst(rec['status'], src['status']), clean=bool(rec['clean']) and src['status'] == 'complete')
    return out


def checked_venues() -> tuple[str, ...]:
    """The venues whose order attempts a census reads: Alpaca (the order census, ``local_attempts``) and the crypto
    venue census's (``venue_census.VENUE``)."""
    from lab.accounting import venue_census
    return ('alpaca', venue_census.VENUE)


def unchecked_attempts(start: str, end: str, splits: Path) -> dict[str, int] | None:
    """The desk's attempts submitted in ``[start, end)`` on a venue no census reads (``checked_venues``; today OKX demo
    with ``CRYPTO_VENUE=okx``, #3644), counted per venue, one per cid: ``{venue: n}``, empty when there is none. Only
    lines that name their ``venue`` (``fill_nav.record_split``, since #2839) count; an older line is the Alpaca
    census's (``_other_venue``). Every such line counts, refused or raised alike: nothing checked it. An unreadable
    ``submitted_at`` is kept (it may fall in the window). None when the window does not parse or the record is absent
    or unreadable (the order census then says ``local_attempts_not_supplied``). Read-only."""
    s, e = snapshot._instant(start), snapshot._instant(end)
    if s is None or e is None:
        return None
    try:
        if not Path(splits).exists():
            return None
        records = ledger.split_records(Path(splits))
    except Exception:  # noqa: BLE001 - the verdict is kept without the count; the order census names the gap
        log.exception('reconcile: the order attempt record could not be read; unchecked attempts not counted')
        return None
    checked, seen, out = checked_venues(), set(), defaultdict(int)
    for r in records:
        venue, cid = r.get('venue'), r.get('cid')
        if not isinstance(venue, str) or not venue or venue in checked or not isinstance(cid, str) or not cid:
            continue
        if (venue, cid) in seen:
            continue
        t = snapshot._instant(r.get('submitted_at'))
        if t is None or s <= t < e:
            seen.add((venue, cid))
            out[venue] += 1
    return dict(sorted(out.items()))


def _with_unchecked(rec: dict, splits: Path) -> dict:
    """The verdict with ``unchecked_orders`` when the day has attempts on a venue no census reads (``unchecked_attempts``,
    #3644): ``{n, by_venue, checked_venues, reason}``, and ``clean`` False, so such a day never reads as clean and
    checked (an unchecked attempt never makes a day cleaner; ``_settle`` never settles it). ``status`` stays as it was:
    the sources it judges were read. A day with none, or whose attempt record cannot be read, is returned unchanged."""
    by_venue = unchecked_attempts(rec['window']['start'], rec['window']['end'], splits)
    if not by_venue:
        return rec
    n, checked = sum(by_venue.values()), checked_venues()
    return {**rec, 'clean': False,
            'unchecked_orders': {'n': n, 'by_venue': by_venue, 'checked_venues': list(checked),
                                 'reason': (f"{n} order attempt(s) on {', '.join(by_venue)} that no census reads "
                                            f"(checked: {', '.join(checked)}); the day is not clean until one does")}}


def record_settled_day(now: datetime | None = None, root: Path | None = None, venue_dir: Path | None = None,
                       **kw) -> dict | None:
    """Judge the last settled day (``view_closed_day``) and keep its verdict as ``<root>/<day>.json``, once: a day
    already recorded ``complete`` is left alone, one recorded otherwise is re-judged after ``RECORD_REFRESH`` (its
    evidence may still arrive: a late fee row the ledger reads, a day file written after this read) and replaced
    (atomically). The verdict, or None when no settled day exists yet, when the day is already recorded, or when
    the read or write failed (logged once a day; the account job is never affected). ``kw`` names the stores
    (``path``, ``snapshots``, ``activity_dir``, ``order_dir``, ``splits``, ``cashflow_dir``) as ``closed_day`` takes them;
    ``venue_dir`` the crypto venue's order census (``_with_venue``); attempts no census reads are counted
    (``_with_unchecked``)."""
    now = now or datetime.now(timezone.utc)
    root = root or record_directory()
    try:
        out = view_closed_day(**kw)
        if out['sources']['closing']['status'] == 'unavailable' or not out['window']['end']:
            return None
        splits = kw.get('splits') or (kw.get('path') or ledger.DB).parent / ATTEMPTS_FILE
        rec = _with_unchecked(_with_venue(_record(out, now), splits, venue_dir), splits)
        target = root / f"{rec['day']}.json"
        if target.exists():
            try:
                have = json.loads(target.read_text())
            except (OSError, ValueError):
                have = {}
            at = _time(have.get('recorded_at')) if isinstance(have, dict) else None
            if isinstance(have, dict) and (have.get('status') == 'complete' or (at and now - at < RECORD_REFRESH)):
                return None
        fsio.write_json_atomic(target, rec, fsync=False, separators=(',', ':'), sort_keys=True)
        return rec
    except Exception as e:  # noqa: BLE001 - the account job must not fail on the record
        day = now.date().isoformat()
        if _RECORD_WARNED.get('day') != day:
            _RECORD_WARNED['day'] = day
            log.warning('reconcile: the settled day was not recorded on %s: %s: %s', day, type(e).__name__, str(e)[:120])
        return None


FEE_PUBLISHED_LATE = 'fee_published_late'  # the named timing reason a kept day is settled by (#3560)


def _settle(rec: dict, fee_rows: list[dict], now: datetime) -> dict | None:
    """A kept verdict settled by fee rows the broker published after it was judged, or None. Alpaca dates a weekend
    crypto fee on its own day (``at``, when the cash moved) but publishes it with Monday's activities, so the desk
    first reads it on Tuesday, after Saturday's and Sunday's verdicts were kept (#3560). Settled only when every
    other part of the verdict held (``complete``, orders balanced, nothing unsolved), at least one fee row timed
    inside the window was first observed after ``recorded_at``, every such row is valued, and those rows net the
    cash residual and each unbalanced symbol's residual (``positions.residuals``) to exactly zero; a coin fee on a
    balanced symbol, or an unbalanced symbol without its stored residual, settles nothing. No tolerance and no
    assumed fee: the day stays unclean until the rows arrive. The settled verdict keeps the first one verbatim under
    ``original`` and names the rows under ``settled``."""
    if (not isinstance(rec, dict) or rec.get('clean') or rec.get('settled') or rec.get('status') != 'complete'
            or rec.get('unchecked_orders')):  # a fee never checks an order no census read
        return None
    cash, pos, orders = rec.get('cash') or {}, rec.get('positions') or {}, rec.get('orders') or {}
    residual = _dec(cash.get('residual'))
    if orders.get('balanced') is not True or pos.get('unsolved') or cash.get('status') != 'complete' or residual is None:
        return None
    window = rec.get('window') or {}
    start, end, recorded = _time(window.get('start')), _time(window.get('end')), _time(rec.get('recorded_at'))
    if start is None or end is None or recorded is None:
        return None
    late = [r for r in fee_rows if _place(r, start, end) == 'in' and (_time(r.get('observed_at')) or recorded) > recorded]
    if not late:
        return None
    fees, coins = Decimal(0), defaultdict(Decimal)
    for r in late:
        cost, sym, qty = _dec(r.get('cost_usd')), _sym(r.get('symbol')), _dec(r.get('qty'))
        if r.get('valuation') == 'cash' and cost is not None:
            fees += cost
        elif r.get('valuation') == 'coins' and cost is not None and sym and qty is not None:
            coins[sym] += qty  # a journal: the expected closing moves by it, the residual by its negation
        else:
            return None
    unbalanced, stored = set(pos.get('unbalanced') or []), pos.get('residuals') or {}
    for sym in unbalanced | set(coins):
        before = _dec(stored.get(sym)) if sym in unbalanced else Decimal(0)
        if before is None or before - coins[sym] != 0:
            return None
    if residual + fees != 0:
        return None
    original = dict(rec)
    lines = dict(cash.get('lines') or {})
    if lines.get('fees_reported') is not None:
        lines['fees_reported'] = _num(_dec(lines['fees_reported']) + fees)
    return {**rec, 'clean': True, 'cash': {**cash, 'residual': 0.0, 'balanced': True, 'lines': lines},
            'positions': {**pos, 'unbalanced': [], 'residuals': {}}, 'original': original,
            'settled': {'reason': FEE_PUBLISHED_LATE, 'at': _iso(now), 'rows': sorted(str(r.get('id')) for r in late),
                        'fees_usd': _num(fees), 'coins': {k: _num(v) for k, v in sorted(coins.items())}}}


# Alpaca published Saturday's fee with Monday's activities and the desk read it Tuesday (#3560): three days after the
# day; seven covers that lag twice over with a Monday holiday, and an older unclean day costs nothing.
SETTLE_DAYS = 7
_SETTLE_LAST: dict[str, datetime] = {}  # record directory -> the last pass (at most one per RECORD_REFRESH)


def _settleable(rec) -> bool:
    """Whether a kept verdict could still be settled by a late fee: complete, unclean, not settled, its orders
    balanced and a non-zero cash residual (``_settle`` decides; this only spares the ledger read)."""
    cash, orders = (rec.get('cash') or {}, rec.get('orders') or {}) if isinstance(rec, dict) else ({}, {})
    return (isinstance(rec, dict) and rec.get('status') == 'complete' and not rec.get('clean') and not rec.get('settled')
            and not rec.get('unchecked_orders') and orders.get('balanced') is True and _dec(cash.get('residual')) not in (None, Decimal(0)))


def _fee_rows_between(path: Path | None, first: date, last: date) -> list[dict]:
    """The strategy account's ledger fee rows whose ``at`` falls on ``first``..``last`` (UTC dates, a day of margin
    each side; ``_place`` then judges each row exactly), read-only; [] without a ledger or its fee table."""
    con = ledger._ro(path or ledger.DB)
    if con is None:
        return []
    try:
        if not ledger._table(con, 'alpaca_fees'):
            return []
        lo, hi = (first - timedelta(days=1)).isoformat(), (last + timedelta(days=2)).isoformat()
        return [dict(r) for r in con.execute(f'SELECT {FEE_COLS} FROM alpaca_fees WHERE account = ? AND at >= ? AND at < ? '
                                             'ORDER BY at, id', (ledger.STRATEGY, lo, hi))]
    finally:
        con.close()


def settle_kept_days(now: datetime | None = None, root: Path | None = None, path: Path | None = None,
                     days: int = SETTLE_DAYS) -> list[str]:
    """Settle the kept verdicts of the last ``days`` days that fee rows published late now balance (``_settle``), each
    rewritten atomically with its first verdict kept inside; the days settled. At most one pass per ``RECORD_REFRESH``
    per directory; an older day's file is never opened, and the ledger is read, for the candidates' dates only, only
    when a day could still settle (``_settleable``). Read-only on the ledger; never raises (logged once a day)."""
    now = now or datetime.now(timezone.utc)
    root = root or record_directory()
    done: list[str] = []
    last = _SETTLE_LAST.get(str(root))
    if last is not None and timedelta(0) <= now - last < RECORD_REFRESH:
        return done
    _SETTLE_LAST[str(root)] = now
    try:
        kept = []
        oldest = (now - timedelta(days=days)).date()
        for p in reversed(_record_files(root)):
            if (_day(p.stem) or datetime.min.replace(tzinfo=timezone.utc)).date() < oldest:
                break  # sorted by day: every file after this one is older
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if _settleable(rec):
                kept.append((p, rec))
        if not kept:
            return done
        dates = [date.fromisoformat(p.stem) for p, _ in kept]
        fee_rows = _fee_rows_between(path, min(dates), max(dates))
        for p, rec in kept:
            settled = _settle(rec, fee_rows, now)
            if settled is not None:
                fsio.write_json_atomic(p, settled, fsync=False, separators=(',', ':'), sort_keys=True)
                done.append(settled['day'])
    except Exception as e:  # noqa: BLE001 - the account job must not fail on the record
        day = now.date().isoformat()
        if _RECORD_WARNED.get('settle') != day:
            _RECORD_WARNED['settle'] = day
            log.warning('reconcile: kept days were not settled on %s: %s: %s', day, type(e).__name__, str(e)[:120])
    return done


def _record_files(root: Path) -> list[Path]:
    try:
        return sorted(p for p in root.glob('????-??-??.json') if p.is_file())
    except OSError:
        return []


def record_history(root: Path | None = None, days: int = RECORD_DAYS, now: datetime | None = None) -> dict:
    """``/api/system`` ``reconciliation_record``: the newest ``days`` settled-day verdicts, newest first, their ISO
    weeks (``clean`` when every one of the week's seven days is recorded and clean: ``complete`` with the cash,
    every position and the orders balanced; a week with a day missing or unclean is not; ``settled`` when a day of it was
    settled by a late fee, ``settle_kept_days``: the file holds the settled verdict, the first one under ``original``),
    and ``clean_weeks_in_a_row``: the
    consecutive clean weeks ending with the newest whole week before today, against ``target`` (four, real-money
    precondition 1). Read-only; an unreadable record is skipped."""
    root = root or record_directory()
    now = now or datetime.now(timezone.utc)
    recs = []
    for p in reversed(_record_files(root)):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and _day(d.get('day')):
            recs.append(d)
        if len(recs) >= days:
            break
    by_day = {r['day']: r for r in recs}
    weeks: dict[str, dict] = {}
    for r in recs:
        y, w, _ = date.fromisoformat(r['day']).isocalendar()
        key = f'{y}-W{w:02d}'
        wk = weeks.setdefault(key, {'week': key, 'days': 0, 'clean_days': 0, 'clean': False, 'settled': False})
        wk['days'] += 1
        wk['clean_days'] += bool(r.get('clean'))
        wk['settled'] = wk['settled'] or bool(r.get('settled'))  # a day of it clean only once a late fee settled it
    for wk in weeks.values():
        wk['clean'] = wk['days'] == 7 and wk['clean_days'] == 7
    # the weeks that are over: the newest whole ISO week ends on the Sunday before today
    last_sunday = now.date() - timedelta(days=now.date().isoweekday())
    streak, monday = 0, last_sunday - timedelta(days=6)
    while True:
        y, w, _ = monday.isocalendar()
        wk = weeks.get(f'{y}-W{w:02d}')
        if not wk or not wk['clean']:
            break
        streak += 1
        monday -= timedelta(days=7)
    return {'days': recs, 'weeks': sorted(weeks.values(), key=lambda w: w['week'], reverse=True),
            'clean_weeks_in_a_row': streak, 'target': CLEAN_WEEKS_TARGET, 'recorded': len(by_day), 'directory': RECORD_DIR}


def last_clean_day(root: Path | None = None) -> str | None:
    """The newest settled day whose kept verdict is clean (``complete`` with the cash, every position and the orders
    balanced, ``_record``), over every record kept, not only ``RECORD_DAYS``; None when none is or no directory exists yet. A
    file that is not JSON is skipped like ``record_history`` does, but a directory or file the disk refuses to read
    raises ``OSError``: an unread record is never "none clean". The public record's verification line (#3263)."""
    root = root or record_directory()
    if not root.exists():
        return None
    for p in sorted((p for p in root.iterdir() if re.fullmatch(r'\d{4}-\d\d-\d\d\.json', p.name) and p.is_file()), reverse=True):
        try:
            d = json.loads(p.read_text())
        except ValueError:
            continue
        if isinstance(d, dict) and d.get('day') == p.stem and d.get('clean') is True and d.get('status') == 'complete':
            return p.stem
    return None


def day_blockers(rec: dict) -> list[str]:
    """Why one settled-day verdict (``_record``) is not clean, as stable reason codes, most basic first: a source not
    complete (``source:<name>:<status>``), an unbalanced cash residual (``cash_residual``, then
    ``cash_residual_explained_by:<TYPE>`` when the broker's cashflow names it), a cash total not solved
    (``cash:<status>``), unbalanced or unsolved positions (``position_unbalanced:<SYM>``, ``position_unsolved:<SYM>``)
    an order check not solved (``orders:<status>``) and, once solved, each order whose fills do not tie its
    ``filled_qty`` (``order_unbalanced:<order id>``, then ``order_unbalanced_unnamed`` for those past ``FINDINGS_NAMED``)
    and a fill no listed order carries (``order_fill_without_order``), then each venue whose attempts no census reads
    (``orders_unchecked:<venue>``, ``_with_unchecked``). A clean day has none; a day marked unclean with no
    named cause gets ``unclean_unexplained`` so a record can never look clean by omission."""
    if not isinstance(rec, dict):
        return ['unreadable']
    from lab.accounting import venue_census
    out = []
    for name, src in sorted((rec.get('sources') or {}).items()):
        st = (src or {}).get('status')
        if st != 'complete' and (name != venue_census.KEY or venue_census.GATES_CLEAN):  # a report-only source blocks nothing
            out.append(f'source:{name}:{st}')
    cash = rec.get('cash') or {}
    if cash.get('status') != 'complete':
        out.append(f"cash:{cash.get('status')}")
    elif cash.get('balanced') is False:
        out.append('cash_residual')
        named = (cash.get('broker_cashflow') or {}).get('explained_by')
        if named:  # the broker's cashflow names the residual; the day stays unclean (a residual is never smoothed)
            out.append('cash_residual_explained_by:' + '+'.join(named))
    pos = rec.get('positions') or {}
    out += [f'position_unbalanced:{s}' for s in pos.get('unbalanced') or []]
    out += [f'position_unsolved:{s}' for s in pos.get('unsolved') or []]
    orders = rec.get('orders') or {}
    if orders.get('status') not in (None, 'complete'):
        out.append(f"orders:{orders.get('status')}")
    else:  # counts, not ``balanced``, so a record kept before ``balanced`` and ``mismatched_ids`` were stored is read too
        named = orders.get('mismatched_ids') or []
        out += [f'order_unbalanced:{o}' for o in named]
        if (orders.get('mismatched') or 0) > len(named):
            out.append('order_unbalanced_unnamed')
        if orders.get('fills_without_order'):
            out.append('order_fill_without_order')
    unchecked = rec.get('unchecked_orders') or {}
    out += [f'orders_unchecked:{v}' for v in sorted(unchecked.get('by_venue') or {})]
    if not rec.get('clean') and not out:
        out.append('unclean_unexplained')
    return [] if rec.get('clean') else out


def _reason_key(code: str) -> str:
    """A reason code without its symbol or order id (``position_unbalanced:SPY`` -> ``position_unbalanced``,
    ``order_unbalanced:o1`` -> ``order_unbalanced``); a source keeps its name (``source:fees:partial`` -> ``source:fees``)."""
    parts = code.split(':')
    return ':'.join(parts[:2]) if parts[0] == 'source' else parts[0] if parts[0].startswith(('position_', 'order_')) else code


def blockers(history: dict, now: datetime | None = None) -> dict:
    """What stands between ``record_history`` and four clean weeks: each unclean day's reasons (``day_blockers``),
    the reasons ranked by how many days they cost, the days of the current and last whole week that are missing, and
    ``earliest_target``: the first Sunday on which ``CLEAN_WEEKS_TARGET`` clean weeks in a row could be read if every
    day from now on is clean (the current week counts only while every settled day of it is clean). Pure."""
    now = now or datetime.now(timezone.utc)
    days = [d for d in (history or {}).get('days') or [] if isinstance(d, dict) and _day(d.get('day'))]
    unclean = [{'day': d['day'], 'reasons': day_blockers(d), 'residual': (d.get('cash') or {}).get('residual')}
               for d in days if not d.get('clean')]
    counts: dict[str, int] = defaultdict(int)
    for u in unclean:
        for r in u['reasons']:
            counts[_reason_key(r)] += 1
    today = now.date()
    recorded = {d['day'] for d in days}
    last_sunday = today - timedelta(days=today.isoweekday())
    window = [last_sunday - timedelta(days=i) for i in range(6, -1, -1)] + \
             [last_sunday + timedelta(days=i) for i in range(1, (today - last_sunday).days)]
    missing = [d.isoformat() for d in window if d.isoformat() not in recorded]
    streak = int((history or {}).get('clean_weeks_in_a_row') or 0)
    target = int((history or {}).get('target') or CLEAN_WEEKS_TARGET)
    by_day = {d['day']: d for d in days}
    # the current week can still be clean only if every settled day of it so far is recorded clean
    this_week = all((by_day.get(x.isoformat()) or {}).get('clean') for x in window[7:])
    if streak >= target:
        earliest = last_sunday
    elif this_week:
        earliest = last_sunday + timedelta(days=7 * (target - streak))
    else:
        earliest = last_sunday + timedelta(days=7 * (target + 1))
    return {'unclean_days': unclean, 'by_reason': dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))),
            'missing_days': missing, 'clean_weeks_in_a_row': streak, 'target': target,
            'earliest_target': earliest.isoformat()}
