"""The post-restore entry fence (#373): restore_fence, reconcile_restore, clear_restore_fence and the fence exit
sizing, moved out of lab/trading/live.py (the split plan, #2491). Its constants (RESTORE_*,
FENCE_RULE, FENCE_HOLDS, BOT_ORDER_PREFIX) and _fence_exit, _fence_keep, _fence_exit_inputs stay in live.py;
lab/trading/live.py binds every name here back."""
from __future__ import annotations

from datetime import datetime
from datetime import timezone
from lab.accounting import fill_nav
from lab.core.backup import FENCE_SCHEMA
from pathlib import Path
from typing import Any
import copy
import hashlib
import json
import logging
import os
import stat
import urllib.request

log = logging.getLogger('lab.trading.live')


def _fence_text(v, n: int = 120) -> str | None:
    return v[:n] if isinstance(v, str) else None


def _fence_view(path: Path, doc: dict | None, error: str | None) -> dict:
    """What a run, the status and the logs say about a fence: never more of the marker than these fields."""
    d: dict[str, Any] = doc or {}
    b: dict[str, Any] = dict(d['backup']) if isinstance(d.get('backup'), dict) else {}
    view: dict[str, Any] = {'fenced': True, 'path': str(path), 'status': _fence_text(d.get('status'), 20), 'error': error,
            'fenced_at': _fence_text(d.get('fenced_at'), 40), 'restored_at': _fence_text(d.get('restored_at'), 40),
            'backup': {'key': _fence_text(b.get('key')), 'created_at': _fence_text(b.get('created_at'), 40),
                       'commit': _fence_text(b.get('commit'), 64), 'archive_sha256': _fence_text(b.get('archive_sha256'), 64)},
            'rule': live.FENCE_RULE}
    view['reason'] = (f"restore fence marker {error}" if error else
                      f"restored from {view['backup']['key']} (backup of {view['backup']['created_at']}) at "
                      f"{view['restored_at'] or view['fenced_at']}, status {view['status']}")
    return view


def restore_fence(state_dir: Path | None = None) -> dict | None:
    """The post-restore entry fence, or None when there is none. Fails closed: anything at the marker's name that is
    not a readable ``restore-fence/v1`` JSON object (a link, a directory, a fifo, bad JSON, another schema, a file over
    ``RESTORE_FENCE_MAX``, a name that cannot be checked) is a fence with ``error`` set. The marker is opened without
    following a link and without blocking, and read at most ``RESTORE_FENCE_MAX`` + 1 bytes."""
    path = Path(state_dir or live.STATE_DIR) / live.RESTORE_FENCE
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
                     | getattr(os, 'O_CLOEXEC', 0))
    except FileNotFoundError:
        if os.path.lexists(path):  # a dangling link: something is there
            return _fence_view(path, None, 'is not a regular file')
        return None
    except OSError as e:  # a link (O_NOFOLLOW), no permission, a parent that is not a directory, ...
        return _fence_view(path, None, f'cannot be opened ({type(e).__name__})')
    try:
        with os.fdopen(fd, 'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return _fence_view(path, None, 'is not a regular file')
            raw = f.read(live.RESTORE_FENCE_MAX + 1)
    except Exception as e:
        return _fence_view(path, None, f'cannot be read ({type(e).__name__})')
    if len(raw) > live.RESTORE_FENCE_MAX:
        return _fence_view(path, None, f'is larger than {live.RESTORE_FENCE_MAX} bytes')
    try:
        doc = json.loads(raw)
    except Exception as e:
        return _fence_view(path, None, f'is not JSON ({type(e).__name__})')
    if not isinstance(doc, dict) or doc.get('schema') != FENCE_SCHEMA:
        return _fence_view(path, None, f'has no {FENCE_SCHEMA} schema')
    return _fence_view(path, doc, None)


def _reduces(held: float, want: float) -> bool:
    """Whether moving a position from ``held`` to ``want`` brings it closer to zero without crossing it: the only
    orders that go out while the restore fence stands. Opening (``held`` 0) or adding to a position is withheld."""
    return abs(want) < abs(held) and want * held >= 0


def _fence_block(fence: dict) -> dict:
    """A session report's record of the fence and of the orders it withheld."""
    return {'kind': fence.get('kind') or 'restore', 'reason': fence.get('reason'), 'status': fence.get('status'),
            'error': fence.get('error'), 'backup': fence.get('backup'), 'rule': fence.get('rule') or live.FENCE_RULE, 'withheld': []}


def _withhold(report: dict, order: dict, held: float, want: float, exits: dict | None = None,
              adds: dict | None = None, ctx: dict | None = None, kind: str = 'shares') -> None:
    """Record ``order``, the plan's order for a symbol (``_fence_in_line`` when the plan sends none), as withheld.
    ``exits``: the exit that goes out on its own in its place (``_fence_exit``), recorded as ``exit_leg`` {side, qty,
    sleeves, unowned}; ``adds``: each sleeve's increase the fence withheld (``_fence_adds``). With ``ctx``
    (``_checks_ctx``) the row carries its receipt (``checks``), held at the fence's rung."""
    fence_kind = report['restore_fence'].get('kind')
    row = {**order, 'held': held, 'want': want, 'result': 'withheld: daily loss limit' if fence_kind == 'daily_loss' else 'withheld: restore fence'}
    if adds is not None:
        row['adds'] = adds
    if exits:
        row['exit_leg'] = exits
    if ctx is not None:
        row['checks'] = live.order_checks(row, kind, sleeves=sorted(adds or {}), withheld_by='daily_loss' if fence_kind == 'daily_loss' else 'restore_fence', **ctx)
    report['restore_fence']['withheld'].append(row)


def _fence_name(report: dict) -> str:
    """What held the orders, for the log: the restore fence or the daily loss limit."""
    return 'daily loss limit' if (report.get('restore_fence') or {}).get('kind') == 'daily_loss' else 'restore fence'


def _fence_in_line(symbol: str) -> dict:
    """The withheld row's order when the plan sends no order for ``symbol`` (it is in line) but the fence sends an exit
    in its place (#446)."""
    return {'symbol': symbol, 'qty': '0', 'note': 'in line: the plan sends no order'}


def _fence_adds(prior: dict[str, float], target: dict[str, float]) -> dict[str, float]:
    """Each sleeve that opens or adds to a holding (``prior`` -> ``target``, as ``_fence_exit`` reads them), with the
    increase the fence withholds from it: all of an open or an add, the part of a flip beyond zero."""
    out: dict[str, Any] = {}
    for name in sorted(set(prior) | set(target)):
        p, t = prior.get(name, 0.0), target.get(name, 0.0)
        if not (t == p or _reduces(p, t)):
            out[name] = abs(t) if t * p < 0 else abs(t - p)
    return out


def _fence_id(fence: dict) -> str:
    """Which fence a hold record belongs to: a new restore, or a replaced marker, starts a new record."""
    b: dict[str, Any] = dict(fence['backup']) if isinstance(fence.get('backup'), dict) else {}
    return json.dumps([fence.get('fenced_at'), b.get('key'), b.get('archive_sha256'), fence.get('error')], default=str)


def _fence_record(journal: dict, fence: dict, kind: str) -> dict:
    """This fence's hold record for ``kind`` (``journal[FENCE_HOLDS]``): {symbol: {sleeve: holding}}. Each entry is a
    holding the fence kept below the sleeve's target because it withheld the increase; without it the next run would
    read the withheld target as held. A record of another fence, or one that is not a dict, is replaced."""
    rec = journal.get(live.FENCE_HOLDS)
    if not isinstance(rec, dict) or rec.get('fence') != _fence_id(fence):
        rec = journal[live.FENCE_HOLDS] = {'fence': _fence_id(fence)}
    if not isinstance(rec.get(kind), dict):
        rec[kind] = {}
    return rec[kind]


def _fence_holdings(sleeves: dict, kind: str, symbol: str, mark: float | None = None) -> dict[str, float] | None:
    """Each sleeve's holding of ``symbol`` as the journal records it (``sleeves``: ``journal['sleeves']``, or its copy
    from before the run planned): its target in shares, or for crypto its notional in coins at the sleeve's own mark
    (at ``mark`` when it has none), the model's coins. None when a crypto holding has no mark to convert at."""
    out: dict[str, Any] = {}
    for name, sl in sleeves.items():
        if not isinstance(sl, dict):
            continue
        if kind == 'shares':
            q = live._num((sl.get('shares') or {}).get(symbol))
            if q:
                out[name] = q
            continue
        usd = live._num((sl.get('notional') or {}).get(symbol))
        if not usd:
            continue
        px = live._num((sl.get('marks') or {}).get(symbol)) or mark
        if not px:
            return None
        out[name] = usd / px
    return out


def _fence_prune(journal: dict, fence: dict, kind: str, seen) -> None:
    """Drop the hold record of each symbol a run did not visit (not in ``seen``): no sleeve targets it and the account
    holds none, so no sleeve holds it either."""
    rec = _fence_record(journal, fence, kind)
    for symbol in [s for s in rec if s not in seen]:
        rec.pop(symbol)


def _fence_prior(journal: dict, fence: dict, before: dict) -> dict:
    """The run's starting point for ``_fence_exit``: the journal's sleeves before this run planned (a copy) and this
    fence's hold record, per kind."""
    rec = journal.get(live.FENCE_HOLDS)
    rec_d: dict[str, Any] = rec if isinstance(rec, dict) else {}
    ok = bool(rec_d) and rec_d.get('fence') == _fence_id(fence)
    return {'sleeves': before, 'holds': {k: dict(rec_d.get(k) or {}) if ok and isinstance(rec_d.get(k), dict) else {}
                                          for k in ('shares', 'crypto')}}


def _fence_replace(journal: dict, fence: dict, start: dict, kind: str, symbol: str, held: float,
                   planned: float | None, mark: float | None = None, minimum: float = 0.0) -> dict | None:
    """While the restore fence stands, whether the plan's order for ``symbol`` gives way to the fence's exit (#373,
    #446). ``planned``: how far the plan's order takes the position toward zero, in ``held``'s units (0 when the plan is
    in line and sends none), or None when it opens or adds to the position. The rule, which never lets exposure rise:
    - an order that opens or adds is withheld, and the exit inside it (``_fence_exit``: develop's order if no sleeve
      opened or added) goes out on its own;
    - an order that reduces, or none, goes out as develop sends it, unless a sleeve opens or adds in the symbol
      (``_fence_adds``, against its holding before this run, a withheld increase not counted as held) and the exit
      takes the position further toward zero (by at least ``minimum``, the smallest order worth sending). Then the
      exit goes out in its place: the larger reduction of the two. So another sleeve's add never takes over a kill's,
      a retirement's or a cut's shares; its increase is withheld and it is recorded at what it keeps.
    Both orders only reduce and neither crosses zero, so exposure never rises and nothing sells more than is held.
    Returns the exit's inputs (``_fence_exit_inputs``) with the hold record updated to what each sleeve keeps, when
    the exit replaces the plan's order; None when the plan's order goes out (the caller drops the record: the sleeves
    hold their targets, as develop assumes)."""
    inputs, keep = live._fence_exit_inputs(journal, start, kind, symbol, held, mark)
    if planned is not None and not (inputs['adds'] and inputs['size'] >= minimum
                                    and inputs['size'] > planned + 1e-9 * max(1.0, planned)):
        return None
    if keep is not None:
        live._fence_keep(journal, fence, kind, symbol, keep, inputs['target'])
    return inputs


def _fence_planned(held: float, want: float) -> float | None:
    """``_fence_replace``'s ``planned`` for a share order ``held`` -> ``want``: 0 in line (less than a share apart),
    the shares it sells toward zero, or None when it opens or adds."""
    delta = abs(want - held)
    return 0.0 if delta < 1 else delta if _reduces(held, want) else None


def _fence_exit_split(journal: dict, kind: str, symbol: str, held: float, size: float,
                      price: float | None = None) -> tuple[dict[str, float], dict[str, float]]:
    """Who the fill NAV books a fenced exit to (#373): attribution only, read once the order is final and never fed
    back into it. The sleeves whose fill book holds more of ``symbol`` on the account's side than their target (all of
    it after a kill or a retirement), each in proportion, over at most the whole order (``fill_nav.split`` scales a
    split the same way). Returns ``(split, legs)``. It reads the fill book, so it may raise: the callers then send the
    same order with no split, as develop does when ``fill_nav.split`` fails."""
    books = (journal.get('fill_book') or {}).get('sleeves') or {}
    targets = fill_nav.targets(journal, kind)
    legs = {}
    for name in sorted(books):
        book = books[name]
        if not isinstance(book, dict) or book.get('kind', kind) != kind:
            continue
        have = float((book.get('qty') or {}).get(symbol, 0.0))
        if not have * held > 0:  # nothing held, or the other side of the account
            continue
        target = float((targets.get(name) or {}).get(symbol, 0.0))
        if kind == 'crypto' and target:
            if not price:
                continue
            target /= price
        out = abs(have) - (min(abs(target), abs(have)) if target * have > 0 else 0.0)
        if out > 1e-12:
            legs[name] = out
    total = sum(legs.values())
    if not size or total <= 0:
        return {}, legs
    share = min(1.0, total / size)
    return {name: share * q / total for name, q in legs.items()}, legs


def _fence_split(journal: dict, kind: str, symbol: str, held: float, size: float, inputs: dict,
                 price: float | None = None) -> dict[str, float]:
    """``_fence_exit_split`` in a guard: on any failure the split is empty (nothing booked to a sleeve) and
    ``inputs['split_error']`` says why. The order is already final either way."""
    try:
        split, legs = live._fence_exit_split(journal, kind, symbol, held, size, price)
        inputs['book_legs'] = legs
        return split
    except Exception as e:
        log.exception('restore fence: exit split not read for %s; the order is unchanged', symbol)
        inputs['split_error'] = f'{type(e).__name__}: {e}'[:160]
        return {}


def _order_text(orders: list[dict]) -> str:
    return ', '.join(f"{o.get('side')} {o.get('qty') or '$' + str(o.get('notional'))} {o.get('symbol')}" if o.get('side')
                     else f"in-line {o.get('symbol')}" for o in orders)  # in line: _fence_in_line


def _fence_log(state_dir: Path, record: dict) -> None:
    """Append ``record`` to ``restore-fence.jsonl`` and sync it. Raises when it cannot: no fence is cleared unrecorded."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / live.RESTORE_FENCE_LOG).open('a') as f:
        f.write(json.dumps(record, default=str, sort_keys=True) + '\n')
        f.flush()
        os.fsync(f.fileno())


def _restored_journal(state_dir: Path) -> tuple[dict | None, str | None, str | None]:
    """``(journal, sha256 of state.json, problem)``: the restored journal as the trader will read it, read only."""
    try:
        raw = (state_dir / 'state.json').read_bytes()
    except FileNotFoundError:
        return None, None, 'no state.json: there is no restored journal to reconcile'
    except OSError as e:
        return None, None, f'state.json cannot be read ({type(e).__name__})'
    digest = hashlib.sha256(raw).hexdigest()
    try:
        journal = json.loads(raw)
    except ValueError as e:
        return None, digest, f'state.json is not JSON ({type(e).__name__})'
    fb = journal.get('fill_book', {}) if isinstance(journal, dict) else None
    if not (isinstance(journal, dict) and isinstance(journal.get('sleeves'), dict) and isinstance(journal.get('runs'), list)
            and isinstance(fb, dict) and isinstance(fb.get('sleeves', {}), dict) and isinstance(fb.get('pending', {}), dict)):
        return None, digest, 'state.json has no readable sleeves, runs and fill book'
    return journal, digest, None


def _when_utc(stamp) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _compare_holdings(journal: dict, positions: list, fenced_at) -> tuple[list[dict], list[str]]:
    """Per symbol, the broker's position against the restored journal's holdings (its fill book: what the bot's own
    fills put in each sleeve), within ``RESTORE_SHARE_TOLERANCE`` / ``RESTORE_CRYPTO_TOLERANCE(_USD)``. Returns the rows
    and the problems. A book seeded from the account after the fence was written holds the broker's numbers, not the
    journal's, so it is a problem in itself (``fill_nav.seed`` runs in the fenced sessions)."""
    problems = []
    mine: dict[str, float] = {}
    price: dict[str, Any] = {}
    since = _when_utc(fenced_at)
    for name, book in (journal['fill_book'].get('sleeves') or {}).items():
        qty = {s: float(q) for s, q in ((book or {}).get('qty') or {}).items()}
        for s, q in qty.items():
            mine[s] = mine.get(s, 0.0) + q
        if (book or {}).get('seeded') and any(abs(q) > 1e-12 for q in qty.values()):
            at = _when_utc((book or {}).get('inception'))
            if since is None or at is None or at >= since:
                problems.append(f"sleeve {name}'s holdings were seeded from the account at {book.get('inception')}, after "
                                'the restore: they are the broker\'s numbers, not evidence of the restored journal')
    theirs: dict[str, float] = {}
    venue: dict[str, tuple[Any, float]] = {}
    for p in positions:
        sym = live._crypto_symbol(p['symbol']) if p.get('asset_class') == 'crypto' else p['symbol']
        q = live._signed_qty(p)
        theirs[sym] = theirs.get(sym, 0.0) + q
        if p.get('venue'):  # a demo crypto venue's balance (broker_shape): may hold coins the bot never booked
            venue[sym] = (p['venue'], venue.get(sym, (None, 0.0))[1] + q)
        px = live._num(p.get('current_price')) or ((live._num(p.get('market_value')) or 0.0) / q if q else None)
        if px:
            price[sym] = abs(px)
    rows = []
    for sym in sorted(set(mine) | set(theirs)):
        b, j = theirs.get(sym, 0.0), mine.get(sym, 0.0)
        if abs(b) < 1e-12 and abs(j) < 1e-12:
            continue
        diff = b - j
        if '/' in sym:  # crypto: compared in dollars
            px = price.get(sym) or live._mark_of(journal, sym)
            tol = max(live.RESTORE_CRYPTO_TOLERANCE_USD, live.RESTORE_CRYPTO_TOLERANCE * abs(b) * float(px)) if px else None
            ok = abs(diff) < 1e-12 or (tol is not None and px is not None and abs(diff) * float(px) <= tol)
            row = {'symbol': sym, 'broker': b, 'journal': j, 'diff': diff, 'price': px, 'tolerance_usd': tol, 'ok': ok}
            held_on, vq = venue.get(sym, (None, 0.0))
            if not ok and held_on and j >= 0 and diff > 0 and abs(b - vq) < 1e-12:  # all of it on the venue
                # More coin on the demo venue than the journal ever booked (the account's own starting coins): reported
                # as an unbooked venue balance, never a fence problem and never folded into the books. A shortfall, or
                # an excess beyond what the venue itself holds (crypto left on Alpaca), stays a problem.
                row.update(ok=True, unbooked={'symbol': sym, 'venue': held_on, 'qty': diff, 'usd': diff * px if px else None})
                ok = True
        else:
            ok = abs(diff) <= live.RESTORE_SHARE_TOLERANCE
            row = {'symbol': sym, 'broker': b, 'journal': j, 'diff': diff, 'tolerance_shares': live.RESTORE_SHARE_TOLERANCE, 'ok': ok}
        rows.append(row)
        if not ok:
            problems.append(f"{sym}: the broker holds {b:g}, the restored journal {j:g}")
    return rows, problems


def _compare_open_orders(journal: dict, orders: list) -> tuple[dict, list[str]]:
    """The broker's open orders against the orders the restored journal still waits on (``fill_book.pending``): each
    open order must be one the journal sent, and each order it waits on must still be open."""
    pending = dict(journal['fill_book'].get('pending') or {})
    listed = [(o.get('client_order_id'), o.get('symbol')) for o in orders]
    unknown = sorted(((c, s) for c, s in listed if c not in pending), key=lambda x: str(x[0]))
    gone = sorted(c for c in pending if c not in {c for c, _ in listed})
    problems = ([f'open at the broker but not in the restored journal: {c} ({s})' for c, s in unknown] +
                [f'the restored journal waits on {c} ({pending[c].get("symbol")}), which the broker neither lists open nor '
                 'reports settled' for c in gone])
    return {'broker_open': len(listed), 'journal_pending': len(pending), 'unknown_at_broker': [str(c) for c, _ in unknown],
            'missing_at_broker': gone}, problems


def _journal_order_ids(journal: dict) -> set[str]:
    """Every order id the journal records sending: waited on (``fill_book.pending``), settled (``fill_book.settled``)
    or sent by a session (``runs[].orders``)."""
    fb = journal.get('fill_book') or {}
    ids = set(fb.get('pending') or {})
    ids |= {s.get('order') for s in fb.get('settled') or [] if isinstance(s, dict)}
    runs = journal.get('runs')
    runs_list: list[Any] = runs if isinstance(runs, list) else []
    ids |= {o.get('client_order_id') for r in runs_list if isinstance(r, dict)
            for o in (r.get('orders') or []) if isinstance(o, dict)}
    return {str(i) for i in ids if i}


def _order_row(o: dict) -> dict:
    return {k: _fence_text(o.get(k), 80) for k in ('client_order_id', 'symbol', 'side', 'qty', 'notional', 'status',
                                                   'filled_qty', 'filled_avg_price', 'submitted_at')}


def _compare_order_history(journals: tuple[dict, ...], history: list, since: datetime) -> tuple[dict, list[str]]:
    """The broker's orders submitted since the backup (``since``: its ``created_at`` less ``RESTORE_ORDER_MARGIN``)
    against the restored journal. Every bot order (``BOT_ORDER_PREFIX``) must be one the journal records sending
    (``_journal_order_ids``, of any of ``journals``). One it does not know means the bot ran after the backup: whatever
    that run decided or latched (an entry and its exit, a kill and its flattening, an AI idea) is missing from the
    restored journal even when the positions ended where they were, so it is a problem, named. Orders the bot did not
    send (``probe-`` execution probes, manual orders) are listed for the owner, not judged: the positions check covers
    what they left."""
    known = set().union(*(_journal_order_ids(j) for j in journals))
    unknown, other, matched = [], [], 0
    for o in history:
        if not isinstance(o, dict):
            continue
        at = _when_utc(o.get('submitted_at'))
        if at is not None and at < since:  # outside the window the broker was asked for (``after``)
            continue
        cid = str(o.get('client_order_id') or '')
        if not cid.startswith(live.BOT_ORDER_PREFIX):
            other.append(_order_row(o))
        elif cid in known:
            matched += 1
        else:
            unknown.append(_order_row(o))
    problems = [f"a bot order since the backup that the restored journal does not know: {u['client_order_id']} "
                f"({u['side']} {u['qty'] or '$' + str(u['notional'])} {u['symbol']}, {u['status']}, filled {u['filled_qty']}, "
                f"submitted {u['submitted_at']})" for u in unknown]
    return {'since': since.isoformat(), 'read': len(history), 'bot_known': matched, 'bot_unknown': unknown[:100],
            'bot_unknown_count': len(unknown), 'not_bot': other[:100], 'not_bot_count': len(other)}, problems


class _RestoreBrokers:
    """The equity broker (Alpaca) and the crypto venue (CRYPTO_VENUE, ADR 0010) read as one account for the
    reconciliation: positions and order lists are both brokers' rows, fees (crypto only) are the venue's. The venue's
    order history is read from the venue itself (``orders_since``), never from its local order book, which a restore
    rolls back with the journal; a full page of it is an incomplete read. A venue client id that is the hash of a
    journal id (``VenueBroker.venue_client_id``, the mapping ``fill_nav.sync`` matches by too: a Bybit stop id is over
    36 characters, and a row of one sent before #2263 reports the hash) reads as that journal id, and any other hashed
    bot id (``lab`` and hex, without the dash on a letters-and-digits venue such as OKX) reads as an unknown bot order.
    A start older than ``RESTORE_VENUE_HISTORY`` is refused: the venue would not list it all. Read only."""

    def __init__(self, api, capi, journal_ids=(), now: datetime | None = None):
        self.api, self.capi, self.now = api, capi, now or datetime.now(timezone.utc)
        venue_id = getattr(capi, 'venue_client_id', None)
        self.alias = {venue_id(i): i for i in journal_ids} if venue_id else {}

    @property
    def configured(self) -> bool:
        return bool(self.api.configured and self.capi.configured)

    def _venue_orders(self, path: str) -> list:
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
        if q.get('status') == 'open' or not hasattr(getattr(self.capi, 'venue', None), 'orders_since'):
            return self.capi.get(path)
        after = _when_utc(q.get('after'))
        if after is None:
            raise ValueError(f'the venue order history needs a start, not {q.get("after")!r}')
        if self.now - after > live.RESTORE_VENUE_HISTORY:
            raise ValueError(f'the backup is older than {live.RESTORE_VENUE_HISTORY.days} days: the venue does not list every '
                             'order since, so only the owner can clear the fence')
        return [self.capi._order_row(o) for o in self.capi.venue.orders_since(after)]  # raises on a full page

    def _journal_id(self, cid):
        if cid in self.alias:
            return self.alias[cid]
        cid = str(cid or '')
        if cid.startswith('lab') and not cid.startswith(live.BOT_ORDER_PREFIX):
            return live.BOT_ORDER_PREFIX + cid[3:]  # a bot id the venue took without its dash: still the bot's
        return cid

    def get(self, path: str):
        if path.startswith('/v2/account/activities'):
            return self.capi.get(path)
        if path == '/v2/positions' or path.startswith('/v2/orders?'):
            rows = [self.api.get(path), self.capi.get(path) if path == '/v2/positions' else self._venue_orders(path)]
            if not all(isinstance(r, list) for r in rows):
                raise ValueError('a broker answered something other than a list')
            venue = [{**r, 'client_order_id': self._journal_id(r.get('client_order_id'))} if isinstance(r, dict) else r
                     for r in rows[1]]
            return rows[0] + venue
        raise NotImplementedError(f'the reconciliation reads no {path}')


def reconcile_restore(api=None, now: datetime | None = None, state_dir: Path | None = None) -> dict:
    """The explicit post-restore reconciliation (#373). Clears the fence only when every check passes; each attempt is
    appended to ``restore-fence.jsonl`` before anything is removed. Reads the broker (GET only) and ``state.json``;
    it writes neither and never orders, cancels or flattens.

    1. The marker records a finished restore (``status: 'restored'``) and when the backup was taken
       (``backup.created_at``); an unreadable marker needs the owner.
    2. ``state.json`` is readable, with its sleeves, runs and fill book.
    3. The broker's positions, open orders and order history since the backup (every status, from ``created_at`` less
       ``RESTORE_ORDER_MARGIN``) are all read. A failed read, or a full page of open orders or of history, compares
       nothing.
    4. On a copy of the journal, ``fill_nav.sync`` settles the orders the journal waits on from the broker's order list
       (the ledger sync every session runs, never seeding), then: every position matches the journal's holdings within
       tolerance (``_compare_holdings``), the open orders are exactly the ones the journal waits on
       (``_compare_open_orders``), and every bot order since the backup is one the journal records sending
       (``_compare_order_history``: a round trip after the backup leaves the positions as they were, not its orders).
    5. Neither ``state.json`` nor the marker changed while it ran (a running session or a new restore: run it again).

    Returns ``{'status': 'cleared' | 'fenced' | 'not_fenced', 'problems': [...], ...}``."""
    state_dir = Path(state_dir or live.STATE_DIR)
    now = now or datetime.now(timezone.utc)
    fence = live.restore_fence(state_dir)
    if fence is None:
        return {'status': 'not_fenced', 'at': now.isoformat(), 'path': str(state_dir / live.RESTORE_FENCE)}
    problems = []
    holdings: list[dict] = []
    orders_view, sync_view, history_view = None, None, None
    if fence.get('error'):
        problems.append(f"the fence marker {fence['error']}: only the owner can clear it (docs/operations/ops.md)")
    elif fence.get('status') != 'restored':
        problems.append(f"the restore that wrote the fence did not finish (status {fence.get('status')!r}): restore "
                        'again, or the owner clears it')
    since = _when_utc(((fence.get('backup') or {}).get('created_at')))
    if since is None:
        if not fence.get('error'):
            problems.append(f"the fence does not say when the backup was taken (backup.created_at "
                            f"{(fence.get('backup') or {}).get('created_at')!r}): the orders since cannot be read, so only "
                            'the owner can clear it')
    else:
        since -= live.RESTORE_ORDER_MARGIN
    journal, digest, why = _restored_journal(state_dir)
    if why:
        problems.append(why)
    api = api or live.Alpaca()
    capi = live.crypto_api(api, state_dir=state_dir)  # crypto trades on CRYPTO_VENUE: its coins and orders are read there, not only at Alpaca
    if capi is not api:
        api = _RestoreBrokers(api, capi, _journal_order_ids(journal) if journal else (), now)
    positions = orders = history = None
    if not api.configured:
        problems.append('the Alpaca strategy keys are not set: the broker cannot be read' if capi is api else
                        f'Alpaca or the {live.CRYPTO_VENUE} crypto venue is not configured: the brokers cannot be read')
    else:
        try:
            positions = api.get('/v2/positions')
            orders = api.get(f'/v2/orders?status=open&limit={live.RESTORE_OPEN_ORDERS}&nested=false')
            if since is not None:
                q = urllib.parse.urlencode({'status': 'all', 'after': since.isoformat(), 'direction': 'asc',
                                            'limit': live.RESTORE_ORDER_PAGE, 'nested': 'false'})
                history = api.get(f'/v2/orders?{q}')
            if not all(isinstance(v, list) for v in (positions, orders) + ((history,) if since is not None else ())):
                raise ValueError('the broker answered something other than a list')
            if len(orders) >= live.RESTORE_OPEN_ORDERS:
                raise ValueError(f'{len(orders)} open orders fill the page: the list may be incomplete')
            if history is not None and len(history) >= live.RESTORE_ORDER_PAGE:
                raise ValueError(f'{len(history)} orders since the backup fill the page: the history may be incomplete')
        except Exception as e:
            positions = orders = history = None
            problems.append(f'broker read failed ({live.failure_text(e)}): nothing is compared on a partial read')
    if journal is not None and positions is not None:
        view = copy.deepcopy(journal)
        try:
            sync_view = fill_nav.sync(api, view, now)['unreconciled']
            holdings, found = _compare_holdings(view, positions, fence.get('fenced_at'))
            problems += found
            if orders is not None:
                orders_view, found_orders = _compare_open_orders(view, orders)
                problems += found_orders
            if history is not None and since is not None:
                history_view, found_history = _compare_order_history((journal, view), history, since)
                problems += found_history
        except Exception as e:
            problems.append(f'the journal could not be compared ({live.failure_text(e)})')
    if _restored_journal(state_dir)[1] != digest:
        problems.append('state.json changed while reconciling (a session ran): run it again')
    if live.restore_fence(state_dir) != fence:
        problems.append('the fence marker changed while reconciling (another restore?): run it again')
    result = {'status': 'fenced' if problems else 'cleared', 'at': now.isoformat(), 'by': 'reconciliation',
              'fence': fence, 'problems': problems[:100], 'problem_count': len(problems),
              'positions': holdings[:200], 'orders': orders_view, 'orders_since_backup': history_view,
              'unsettled_after_sync': sync_view,
              'unbooked_venue_balance': [r['unbooked'] for r in holdings if r.get('unbooked')]}
    _fence_log(state_dir, result)  # raises: nothing is cleared without its record
    if not problems:
        try:
            os.unlink(state_dir / live.RESTORE_FENCE)
        except OSError as e:
            result = {**result, 'status': 'fenced', 'problems': [f'the fence was not removed ({type(e).__name__})'],
                      'problem_count': 1}
            _fence_log(state_dir, result)
        else:
            log.warning('restore fence cleared by reconciliation: %s', fence.get('reason'))
    return result


def clear_restore_fence(owner: str, reason: str, now: datetime | None = None, state_dir: Path | None = None) -> dict:
    """The owner's clear (#373, docs/operations/ops.md): removes the fence whatever its state (an unreadable marker, a partial
    restore, a reconciliation that cannot pass), after recording who cleared it and why in ``restore-fence.jsonl``. A
    link at the marker's name is removed, never its target; a directory is refused (remove it by hand)."""
    owner, reason = (owner or '').strip(), (reason or '').strip()
    if not owner or not reason:
        raise ValueError('an owner clear needs the owner and a reason')
    state_dir = Path(state_dir or live.STATE_DIR)
    now = now or datetime.now(timezone.utc)
    fence = live.restore_fence(state_dir)
    if fence is None:
        return {'status': 'not_fenced', 'at': now.isoformat(), 'path': str(state_dir / live.RESTORE_FENCE)}
    try:
        if stat.S_ISDIR(os.lstat(state_dir / live.RESTORE_FENCE).st_mode):  # checked before the record: no unkept clear
            raise ValueError(f'{state_dir / live.RESTORE_FENCE} is a directory: inspect and remove it by hand')
    except FileNotFoundError:
        pass
    record = {'status': 'owner_cleared', 'at': now.isoformat(), 'by': 'owner', 'owner': owner[:80], 'reason': reason[:500],
              'fence': fence}
    _fence_log(state_dir, record)
    os.unlink(state_dir / live.RESTORE_FENCE)
    log.warning('restore fence cleared by the owner (%s): %s', owner[:80], reason[:200])
    return record


from lab.trading import live  # noqa: E402 - bottom import, see the split plan
