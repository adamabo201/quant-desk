"""Fill-attributed net NAV per sleeve, next to the model-target NAV (issue #124).

``lab.trading.live`` keeps each sleeve's *model* NAV: its target holdings marked from close to close, before fees
(``live.track_sleeve``). That series moves even when every order was rejected, so it is not evidence of what the
account earned. The kill rules still read it (unchanged until a risk-reviewed migration); this module adds a second
series beside it, built only from what the broker actually filled.

How it works (all state in ``journal['fill_book']``, saved with the rest of ``state.json``):

* **Orders.** Every order the trader sends (sessions, the reconciler, intraday stops) is recorded under its client
  order id with ``split``: each sleeve's signed fraction of the order, from each sleeve's requested change (its target
  minus its fill-attributed holding). The account order nets the sleeves, so a sleeve on the opposite side gets a
  negative fraction (its part was crossed internally against the others). Only the part of the order the sleeves'
  requests explain is attributed (``min(1, |sum of requests| / order size)``); the rest belongs to no sleeve.
* **Fills.** ``sync`` reads the bot's orders from Alpaca and, once an order is done, gives each sleeve
  ``filled qty x its fraction`` at the order's average fill price. A partial fill scales everyone's part; a zero fill
  changes nothing. An order Alpaca refused at submission (HTTP 4xx) is done with zero fill; one whose submission
  failed otherwise (timeout, 5xx) may still exist, so it stays unreconciled until the order list shows it or its
  absence is certain.
* **Fees.** Crypto fees reported by the account's CFEE/FEE activities for the order's id are charged at their USD
  value; when the account does not report them, or its activities cannot be read in full (a page that is malformed or
  missing, or a history longer than ``FEE_PAGES`` pages), crypto is charged the fee schedule (``CRYPTO_FEE_BPS``) and
  the record says so (``fee_basis``). The schedule is the venue's own when the broker states one (``crypto_fee_bps``:
  Bybit spot 10 bp), else ``CRYPTO_FEE_BPS``.
* **Regulatory fees (#2826).** US equities trade without commission at Alpaca, but the paper account is charged REG,
  TAF and CAT fees, posted the evening after the trade as ``FEE`` activities with the trade ``date``, no order id and
  no symbol. An equity trade is booked with fee 0 and ``fee_basis: 'fee pending'``, and its sleeve's part of the day
  (sold USD, sold shares, gross USD) goes in ``fee_days``. Once a day's fees are posted (``REG_FEE_POSTED`` after the
  trade date), ``sync`` reads them (``_regulatory_fees``, Alpaca only) and splits each row among the sleeves that traded
  that day (``allocate_fees``): REG by sold USD and TAF by sold shares, over the larger of the sleeves' total and the
  account's own figure in the row's description; CAT by gross USD over the sleeves' total. The share no sleeve's trades
  explain (an order outside the fill book, an unparsable row, a day no sleeve traded, a sleeve whose book closed) is
  booked at account level in ``account_fees``, labelled, never dropped. A sleeve's part waits in ``fee_adj`` and is
  charged at its next valuation with ``fee_basis: 'reported-activity'``. Until then the record lists the day in
  ``fees_pending``. Fees of the days before the first read (``reg_fee_from``) are booked once from ``FEE_CATCHUP``
  (written by ``lab.accounting.fill_attest fee-catchup``), as one labelled catch-up line per sleeve.
* **Fees in coin (#1919).** A crypto buy whose fee the venue takes in the coin (Alpaca's CFEE with a negative coin
  ``qty``, Bybit's fill fee in the base currency) leaves the account holding the net quantity, so the book takes the
  buy net of those coins: the reported coin quantity, else the schedule's coins when nothing is reported. The fee is
  charged once, as its USD value at the fill price on the net quantity's trade, which is exactly the cash paid for the
  coins the account never received; a fee reported in cash takes no coin. A gross book kept the fee coins as a ghost
  that a full exit (sized from the account's net quantity) could never sell, and ``_overclaimed`` then flagged it.
* **Valuation.** At each session, the same closes that mark the model NAV mark the sleeve's filled holdings:
  ``pnl = held x (close - last mark) + fills x (close - fill price) - fees``, and ``fill_nav *= 1 + pnl / capital`` with
  the capital of the previous valuation (a change in allocation is a capital flow, recorded, never P&L). When a sleeve
  has an unreconciled order, a held symbol without a mark, or claims more of a symbol than the account holds, the
  day's fill NAV is ``unavailable`` (never a synthetic profit, never zero) and the P&L waits in the book until the next
  reconciled valuation.
* **Inception.** A new sleeve starts empty at NAV 1.0. A sleeve that already held positions when this module was
  deployed is seeded once from the account's positions, pro rata by the sleeves' current targets and capped at each
  target, and its first record says so (``status: 'inception'``). Inception comes from the book, never from the
  rolling last 200 reports. A seed is broker-confirmed only through a seed attestation (#2826, ``ATTESTATIONS``,
  append only, written by ``lab.accounting.fill_attest seed``): per seeded symbol the broker's FILL ids, the net filled
  quantity, the fill VWAP and the inception mark. ``history`` accepts it only when the filled quantities equal the
  seeded holdings exactly and no other sleeve held the symbols, and then serves the cost-basis residual
  (``sum q x (mark - vwap)``) in place of the seed flag; the NAV series itself is never changed.
* **Records.** Every valuation appends one line to ``valuations.jsonl`` (``LEDGER``) under the live state dir, append
  only, keyed ``<run id>:<sleeve>`` (a rerun after a crash can repeat a key; readers keep the last).
* **Mark basis (#778).** A valuation the trader hands a ``marks_basis`` (``live._marks_basis``, ``lab.accounting.marks_basis``)
  keeps it on its record as given: which source, adjustment and vintage priced each mark and, for a Yahoo vintage,
  ``factor_at_mark`` (``adjclose / close`` of the marked row). Display only: nothing here reads it, so the NAVs, the
  book and the other fields are the same with or without it. Records from before #778, and ``skip`` records (no
  marks), have no such field; readers treat it as absent.
* **Split records (#321, #372, contract #367).** A pending split disappears when its order settles, so every order
  ``lab.trading.live`` sends also leaves one line in ``fill_splits.jsonl`` (``SPLITS``), with the original split and the exact
  inputs it came from, so the split replays bit for bit from the record alone. ``record_split`` queues it after
  ``record_order`` (``live._send``, in its own guard), ``live._save`` appends it (``flush_splits``: append only, never
  rotated or rewritten), and a failure of either is logged and never changes an order, a split or ``state.json``. The
  queue is ``split_outbox`` (at most ``SPLIT_OUTBOX_MAX``; older records it had to drop are counted in
  ``split_dropped``). Floats are written by ``json`` (``repr``: the shortest string that reads back as the same
  binary64), never rounded. Record, ``schema: 1``::

      {schema, cid, order_id, submitted_at, sent_at, returned_at, source_commit, runtime, path, symbol, side, kind,
       sent: {type, time_in_force, qty | notional}, status, submit_error,
       split, record_order_ok, ref_price, inputs, inputs_error, planner, decision, exit, venue}

  - ``venue`` (#2839): the broker the order went to (``alpaca``, ``bybit``); absent on lines written before it.
  - ``submitted_at`` is the time ``record_order`` stores. ``sent_at`` and ``returned_at`` are read just before the
    order request and just after it returned or raised. ``source_commit`` is ``DESK_COMMIT_SHA`` (lab/core/build_info.py), else
    ``unknown``. ``runtime`` is the interpreter, e.g. ``CPython 3.12.7``: ``sum`` of floats changed in 3.12, so an
    exact replay names the arithmetic it reproduces. ``path`` is one of ``crypto_session``, ``equity_session``,
    ``reconcile`` or ``intraday_stop``.
  - ``split`` is the split ``record_order`` was given; it stores that dict in pending when it is not empty.
  - ``inputs`` (``split_with_inputs``) holds ``split``'s arguments as given (``kind``, ``symbol``, ``side``, the
    unrounded ``size``, the exact ``price``) and ``order``, the sleeve names in the loop's actual iteration order over
    ``set(targets) | set(fill-book sleeves)``. A set's order depends on the hash seed, and the float sum depends on the
    order, so a replay follows ``order`` and never re-sorts. ``sleeves`` has one row per name in that order:
    ``{name, has_book, kind_present, book_kind, in_targets, seeded, inception, eligible, want, have_qty, have_used,
    request}``. ``request`` is null when the ``1e-9`` filter dropped it or the book is another kind
    (``eligible: false``). ``total`` and ``share`` are as computed; ``share`` is null when no split was made. An
    intraday stop's fixed ``{sleeve: 1.0}`` has ``method: 'fixed'``. A fenced order's exit leg (``live._fence_exit``,
    #373) has ``method: 'fence_exit'``: what sized it (``held``, ``price``, the journal's ``prior`` and ``target``
    holdings, ``cuts``, ``unowned``, ``size``; #446: ``adds``, each sleeve's withheld increase, and ``leaving``, the
    other-side holdings of sleeves that left the journal that run, netted into it), then what split it (``book_legs``,
    the fill book's over-holders, or ``split_error``). When the inputs could not be read, ``inputs`` is null and
    ``inputs_error`` says why.
  - Where each row's book quantity came from (#367: seeded quantities are not broker-origin ownership evidence,
    ``holdings_origin_unknown``). These fields are read from the same book and targets ``split`` reads and never
    change its arithmetic:

    - ``has_book`` is ``bool(book)``: ``split``'s own test, so a missing entry and an empty ``{}`` both read as no book.
    - ``kind_present`` says whether the book has a ``kind`` key. ``book_kind`` is that key's value, or null.
      A book without one is eligible by ``split``'s default (``book.get('kind', kind)``), so
      ``has_book: true, kind_present: false`` is the evidenced missing-kind default.
    - ``in_targets`` says whether the name is in ``targets(journal, kind)``, the live sleeves. There, ``want: 0.0``
      means the sleeve has no target for the symbol. False is a name only in the fill book, such as a retired sleeve's
      book that still holds a position (a signed contributor with target 0).
    - ``seeded`` is the book's ``seeded`` flag: the book began from the account's positions (``seed``: pro rata by
      targets and capped at them, in ``live._fill_sync`` after the planner's positions read). Its quantity can then
      include holdings assigned from the account rather than evidenced by fills, and ``sum q_i = Q`` over such books
      can hold by construction.
    - ``inception`` is the book's ``inception``: the epoch the quantity belongs to. A kill that leaves a sleeve flat
      pops its book, and a revived sleeve starts a new book with a new inception. Null without a book.
  - ``decision`` and ``exit`` (#529 items 2 and 4; still ``schema: 1``, a record from before carries neither key) are
    what the call site read from the journal after the order was built (``live._annotate``, each in its own guard,
    never read to size or send). ``decision`` is the equity planner's decision price: ``{price, source, at, sleeve |
    idea}``, ``source`` ``journal_mark`` (the sleeves' mark the target shares were sized at, ``live._mark_of``'s read)
    or ``ai_idea exit_trigger_price`` / ``ai_idea quote_price`` (an AI idea's own price for its symbol), null when no
    record holds one (a killed sleeve's marks leave with it). ``ref_price`` is the ``price`` the call site passed (a
    crypto session, an intraday stop), else ``decision.price``, so an equity record carries one too. ``exit`` is the
    exit evidence the journal held when the order went out, per sleeve of the split: ``kill`` ``{sleeve: {at}}``
    (``killed``), ``stop`` ``{sleeve: {blocked_at}}`` (``exits[sleeve][symbol]`` blocked) and ``ai_ideas`` (the ideas
    exiting the symbol: ``key``, ``exit_reason``, ``exit_signal_at``, ``exit_trigger_price``, ``side``); null when
    there is none. Copied at send time, so a trip keeps its exit reason after the journal record goes (a kill cleared
    by hand, a stopped coin's record reset with its target, a closed idea past the last 300); when the records are
    cleared is unchanged.
  - ``planner`` is what the planner consumed, which can differ from the inventory at submission (#372, CENSUS53 #4).
    ``snapshot`` covers its one ``GET /v2/positions`` (``live._read_positions``, the read the planner always made):
    ``read_started_at``, ``read_at``, ``count`` and ``sha256`` of the parsed response re-serialised as
    ``json.dumps(response, sort_keys=True, separators=(',', ':'))`` (not of the HTTP bytes). When hashing fails,
    ``sha256`` is null and ``sha256_error`` holds the reason. ``position`` is the symbol's raw position object as
    returned (deep copy), or null (``position_matches`` counts the rows that matched, when the planner kept the last
    of several). ``consumed`` holds the planner's own unrounded values. For a crypto session these are ``Q``
    (coins), ``M`` (market value), ``coin_px`` (``M / Q``), ``px`` (the price ``split`` got), ``price_source``
    (``account`` for ``coin_px``, ``journal_mark`` for ``live._mark_of``, null for none), ``size``, ``desired`` and
    ``delta``. For shares they are ``Q``, ``desired``, ``want``, ``delta`` and ``size``. For an intraday stop they
    are ``Q``, ``qty``, ``last_trade``, ``sleeve_notional``, ``sleeve_mark`` and ``price_source``. If the capture
    itself failed, ``planner`` is ``{error}``.
  - A crypto session reads these inputs after the order is built, each in its own guard (``live._crypto_fill_inputs``,
    #138), so a failure never changes or blocks the order. It is logged and kept here as ``'<stage>: <Error>:
    <message>'``: ``price`` (the lookup or the size failed: ``split`` is ``{}``, ``ref_price`` null, and both
    ``planner.error`` and ``inputs_error`` hold the reason), ``planner`` (``planner`` is ``{error}``; the split is
    unaffected) or ``split`` (``split`` is ``{}``, ``inputs`` null and ``inputs_error`` the reason). A ``{}`` split is
    not pending, so its fill is attributed to no sleeve.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import platform
import re
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from lab import paths
from lab.core.build_info import commit as _commit

LEDGER = 'valuations.jsonl'
CRYPTO_FEE_BPS = 25.0   # Alpaca crypto taker fee schedule (AGENTS.md: about 25 bp/side), used when no fee is reported
COIN_FEE_NET = True     # crypto buys are booked net of a fee taken in coin (#1919); lab.trading.switch_crypto_venue's re-incept requires it
DONE = {'filled', 'canceled', 'expired', 'rejected', 'replaced', 'done_for_day', 'stopped', 'suspended'}
QTY_TOL = {'shares': 0.5, 'crypto': 0.01}  # absolute qty tolerance of the position check; crypto also 1% (fees in kind)
MODEL_LABEL = 'model NAV: target holdings marked on closes, before fees (drives the kill rules)'
FILL_LABEL = 'fill NAV: broker-filled holdings marked on the same closes, net of fees'
HISTORY_POINTS = 400
ORDER_PAGE = 500  # Alpaca's largest order-list page
FEE_PAGE = 100  # rows of one CFEE/FEE activities page (``page_size``; ``lab.accounting.ledger.sync_alpaca_fees`` reads the same size)
FEE_PAGES = 20  # pages one fee read may take (2000 rows): a longer history is a truncated read, not a partial one
PENDING_MAX_AGE = pd.Timedelta(days=7)  # an order still unresolved after this stops pinning the order-list query
OUTBOX_MAX = 2000  # valuation records kept for retry while the ledger cannot be written (bounds state.json)
SPLITS = 'fill_splits.jsonl'  # one record per sent order: its original split and the exact split inputs (append only)
SPLIT_SCHEMA = 1
# Split records kept for retry while SPLITS cannot be written: about two weeks of orders at ~2-3 KB each, so state.json
# stays within a few MB (decision_trace.OUTBOX_MAX is the same).
SPLIT_OUTBOX_MAX = 1000
ATTESTATIONS = 'seed_attestations.jsonl'  # seed attestations (#2826): append only, read by ``history``
FEE_CATCHUP = 'fee_catchup.jsonl'  # regulatory-fee catch-up lines (#2826): append only, booked once by ``sync``
REG_FEES = ('REG', 'TAF', 'CAT')  # Alpaca's regulatory FEE sub-types: account level, no order id, posted the next evening
REG_FEE_POSTED = timedelta(hours=36)  # a trade date's fees are read once this long after its 00:00 UTC (they post ~01:00 UTC)
ACCOUNT_FEES_MAX = 500  # account-level fee rows kept in the book; ``account_fees_total`` keeps the sum of all
NY = ZoneInfo('America/New_York')
FEE_PENDING = 'fee pending'  # an equity trade whose day's regulatory fees are not read yet
FEE_REPORTED = 'reported-activity'  # a regulatory fee read from the account's FEE activities
FEE_CATCHUP_BASIS = 'reported-activity (catch-up)'  # the one catch-up line for the days before ``reg_fee_from``
FEE_UNBOOKED = 'awaiting catch-up'  # a day before ``reg_fee_from`` whose fees only the catch-up line books
UNBOOKED_BASES = ('commission-free', FEE_UNBOOKED)  # fee bases that booked an equity's regulatory fees as 0


def _book(journal: dict) -> dict:
    fb = journal.setdefault('fill_book', {})
    fb.setdefault('sleeves', {})
    fb.setdefault('pending', {})
    fb.setdefault('outbox', [])
    return fb


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def config_version(exp) -> dict:
    """The sleeve's strategy and selected configuration, with a short hash that changes when either does."""
    fixed = {k: v for k, v in sorted((getattr(exp, 'fixed', None) or {}).items())}
    text = json.dumps({'strategy': getattr(exp, 'strategy', None), 'universe': list(getattr(exp, 'universe', []) or []),
                       'fixed': fixed}, sort_keys=True, default=str)
    return {'strategy': getattr(exp, 'strategy', None), 'hash': hashlib.sha1(text.encode()).hexdigest()[:12]}


# ------------------------------------------------------------------ orders


def targets(journal: dict, kind: str) -> dict[str, dict[str, float]]:
    """{sleeve: {symbol: target}} of one kind: ``shares`` (US equities, share counts) or ``crypto`` (USD notional)."""
    key = 'shares' if kind == 'shares' else 'notional'
    return {name: dict(sl.get(key) or {}) for name, sl in (journal.get('sleeves') or {}).items() if isinstance(sl, dict)}


def split(journal: dict, symbol: str, kind: str, side: str, size: float, price: float | None = None) -> dict[str, float]:
    """Each sleeve's signed fraction of one account order (see the module doc). ``size``: the order's size in shares
    (``shares``) or USD (``crypto``); ``price`` converts a crypto sleeve's coin holding to USD."""
    return _split(journal, symbol, kind, side, size, price)[0]


def split_with_inputs(journal: dict, symbol: str, kind: str, side: str, size: float,
                      price: float | None = None) -> tuple[dict[str, float], dict]:
    """``split``'s fractions (the same computation, so the same values) and the exact inputs it read (``_split``)."""
    return _split(journal, symbol, kind, side, size, price)


def _split(journal: dict, symbol: str, kind: str, side: str, size: float,
           price: float | None) -> tuple[dict[str, float], dict]:
    """``split``'s arithmetic (develop's statements, unchanged, so the same fractions) and ``inputs``: what it read, in
    the order it read it (module doc, **Split records**). Per row: ``has_book``, ``kind_present``, ``book_kind``
    (the fill book's ``kind``, null without a book or key), ``in_targets``, ``seeded`` and ``inception`` say where the
    book quantity came from; ``want`` is the target as read (used as ``float(want)``); ``have_qty`` the book quantity as
    a float; ``have_used`` what was subtracted (for crypto ``have_qty * (price or 0.0)``). The bookkeeping only reads the
    book dict and the targets the next statements read and writes fresh lists and dicts. A falsy book reads as ``{}``,
    and a truthy book that is not a dict fails develop's ``book.get('kind', kind)`` too, so it cannot fail where
    develop's ``split`` would not."""
    fb = _book(journal)
    want = {name: t.get(symbol, 0.0) for name, t in targets(journal, kind).items()}
    req = {}
    order, rows = [], []
    inputs = {'method': 'fill_nav.split', 'kind': kind, 'symbol': symbol, 'side': side, 'size': size, 'price': price,
              'order': order, 'sleeves': rows, 'total': None, 'share': None}
    for name in set(want) | set(fb['sleeves']):
        book = fb['sleeves'].get(name) or {}
        row = {'name': name, 'has_book': bool(book), 'kind_present': 'kind' in book,
               'book_kind': book.get('kind') if book else None, 'in_targets': name in want,
               'seeded': bool(book.get('seeded')), 'inception': book.get('inception'), 'eligible': False,
               'want': want.get(name, 0.0), 'have_qty': None, 'have_used': None, 'request': None}
        order.append(name)
        rows.append(row)
        if book and book.get('kind', kind) != kind:
            continue
        row['eligible'] = True
        have = float((book.get('qty') or {}).get(symbol, 0.0))
        row['have_qty'] = have
        if kind == 'crypto':
            have *= price or 0.0
        row['have_used'] = have
        d = float(want.get(name, 0.0)) - have
        if abs(d) > 1e-9:
            req[name] = d
            row['request'] = d
    total = sum(req.values())
    inputs['total'] = total
    sign = 1 if side == 'buy' else -1
    if not size or abs(total) < 1e-9 or total * sign <= 0:
        return {}, inputs
    share = min(1.0, abs(total) / float(size))
    inputs['share'] = share
    return {name: share * d / total for name, d in req.items()}, inputs


def _duplicate_id_error(order: dict, error: Exception | None) -> bool:
    """Whether an HTTP 4xx reports that ``client_order_id`` already exists at the broker (e.g. a resend after a crash
    before ``state.json`` was saved): the order stays pending so ``sync`` settles it from the broker's order list."""
    if not isinstance(error, urllib.error.HTTPError) or not 400 <= error.code < 500:
        return False
    if error.code == 409:
        return True
    body = ''
    if not order.get('error') and hasattr(error, 'read'):
        try:
            raw = error.read(4096)
            body = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw or '')
        except Exception:
            body = ''
    low = f"{error} {getattr(error, 'reason', '')} {order.get('error') or ''} {order.get('result') or ''} {body}".lower()
    return 'must be unique' in low or 'duplicate' in low or 'already exist' in low


def record_order(journal: dict, order: dict, kind: str, at: str, frac: dict[str, float], result=None,
                 error: Exception | None = None, price: float | None = None) -> None:
    """Remember a sent order and its split until ``sync`` sees how much filled. A refused submission (HTTP 4xx other
    than a duplicate ``client_order_id``) is done with zero fill at once; any other submission error, including a
    duplicate ``client_order_id``, stays pending until Alpaca's order list settles it."""
    if not frac:
        return
    dup = _duplicate_id_error(order, error)
    refused = isinstance(error, urllib.error.HTTPError) and 400 <= error.code < 500 and not dup
    fb = _book(journal)
    fb['pending'][order['client_order_id']] = {
        'symbol': order['symbol'], 'side': order['side'], 'kind': kind, 'submitted_at': at, 'split': frac,
        'order_id': (result or {}).get('id') if isinstance(result, dict) else None, 'ref_price': price,
        'submit_error': (f'{type(error).__name__}: {error}'[:160] if error else None)}
    if refused:
        _settle(fb, order['client_order_id'], filled=0.0, price=None, fee=0.0, basis='refused', status='rejected')


def record_split(journal: dict, order: dict, kind: str, at: str, frac: dict[str, float], result=None,
                 error: Exception | None = None, price: float | None = None, capture: dict | None = None,
                 body: dict | None = None, sent_at: str | None = None, returned_at: str | None = None,
                 record_order_ok: bool | None = None, venue: str | None = None) -> dict:
    """Queue one sent order's split record (``SPLIT_SCHEMA``) for ``fill_splits.jsonl`` and return it.

    Separate from ``record_order`` and called after it (``live._send``, in its own guard): it reads the order, the split
    and ``capture`` and writes only ``split_outbox``/``split_dropped``, so it cannot change the order, the pending entry
    or the split. The record is a deep copy, so later changes to the journal never reach a queued record.

    Arguments: ``frac`` is the split ``record_order`` was given (it stores that dict when it is not empty); ``capture``
    is what the call site collected (``path``, ``inputs`` or ``inputs_error``, ``planner``); ``body`` the request body
    sent (default ``order``); ``sent_at``/``returned_at`` the clock just before the order request and just after it
    returned or raised; ``record_order_ok`` whether ``record_order`` returned normally; ``venue`` the broker the order
    went to (``alpaca``, ``bybit``, ...), so the reconciliation's censuses split the attempts by venue, never by the
    order id's shape (#2839). The fields are described in the module doc (**Split records**)."""
    capture = capture if isinstance(capture, dict) else {}
    body = body if isinstance(body, dict) else order
    decision = capture.get('decision') if isinstance(capture.get('decision'), dict) else None
    record = {
        'schema': SPLIT_SCHEMA, 'cid': order.get('client_order_id'),
        'order_id': (result or {}).get('id') if isinstance(result, dict) else None,
        'submitted_at': at, 'sent_at': sent_at, 'returned_at': returned_at,
        'source_commit': _commit() or 'unknown',
        'runtime': f'{platform.python_implementation()} {platform.python_version()}',
        'path': capture.get('path'), 'symbol': order.get('symbol'), 'side': order.get('side'), 'kind': kind,
        'sent': {k: body[k] for k in ('type', 'time_in_force', 'qty', 'notional') if k in body},
        'status': (result or {}).get('status') if isinstance(result, dict) else None,
        'submit_error': (f'{type(error).__name__}: {error}'[:160] if error else None),
        'split': dict(frac or {}), 'record_order_ok': record_order_ok,
        'ref_price': price if price is not None else (decision or {}).get('price'),
        'inputs': capture.get('inputs'), 'inputs_error': capture.get('inputs_error'),
        'planner': capture.get('planner'), 'decision': decision, 'exit': capture.get('exit'), 'venue': venue}
    record = copy.deepcopy(record)
    _queue_split(journal.setdefault('fill_book', {}), record)
    return record


def _queue_split(fb: dict, record: dict) -> None:
    rows = (fb.get('split_outbox') or []) + [record]
    if len(rows) > SPLIT_OUTBOX_MAX:  # the file has been failing for a long time: the oldest are lost, and counted
        fb['split_dropped'] = int(fb.get('split_dropped') or 0) + len(rows) - SPLIT_OUTBOX_MAX
        rows = rows[-SPLIT_OUTBOX_MAX:]
    fb['split_outbox'] = rows


def _settle(fb: dict, cid: str, filled: float, price: float | None, fee: float | None, basis: str, status: str,
            fee_coins: float = 0.0, filled_at: str | None = None) -> None:
    """``fee_coins``: coins of a buy's fee taken in kind (module doc, **Fees in coin**): each sleeve's part of the
    order is booked net of the same fraction, so the books together hold what the account received. ``filled_at``:
    the broker's fill time, kept on each trade when given (the tokenized-gap book's entry time, #2405)."""
    o = fb['pending'].pop(cid)
    sign = 1 if o['side'] == 'buy' else -1
    net = 1.0 - min(max(fee_coins / filled, 0.0), 1.0) if sign > 0 and fee_coins and filled else 1.0
    moves = {name: sign * filled * f * net for name, f in o['split'].items()}
    gross = sum(abs(q) for q in moves.values()) or 1.0
    for name, q in moves.items():
        if abs(q) < 1e-12 or not price:
            continue
        book = fb['sleeves'].setdefault(name, _new_book(o['kind'], None, None, o['submitted_at']))
        book['qty'][o['symbol']] = book['qty'].get(o['symbol'], 0.0) + q
        if abs(book['qty'][o['symbol']]) < 1e-9:
            book['qty'].pop(o['symbol'])
        book.setdefault('trades', []).append({'symbol': o['symbol'], 'qty': q, 'price': price,
                                              'fee': (fee or 0.0) * abs(q) / gross, 'fee_basis': basis, 'order': cid,
                                              **({'filled_at': filled_at} if filled_at else {})})
        if basis == FEE_PENDING:  # the day's regulatory fees are read once posted (``_regulatory_fees``)
            day = fb.setdefault('fee_days', {}).setdefault(trade_date(filled_at or o['submitted_at']), {})
            part = day.setdefault(name, {'sold_usd': 0.0, 'sold_qty': 0.0, 'gross_usd': 0.0})
            part['gross_usd'] += abs(q) * price
            if q < 0:
                part['sold_usd'] += -q * price
                part['sold_qty'] += -q
    fb.setdefault('settled', []).append({'order': cid, 'symbol': o['symbol'], 'status': status, 'filled': filled,
                                         'price': price, 'fee': fee, 'fee_basis': basis,
                                         **({'fee_coins': fee_coins} if net < 1.0 else {})})
    fb['settled'] = fb['settled'][-200:]


def _new_book(kind: str, capital: float | None, at: str | None, since: str) -> dict:
    return {'kind': kind, 'qty': {}, 'marks': {}, 'trades': [], 'capital': capital, 'nav': 1.0, 'peak': 1.0,
            'inception': at or since, 'valued': at is not None}


def _fee_coins(r: dict, base: str | None) -> float:
    """Coins of the order's own base currency one fee row took in kind, else 0: a venue row that names its
    ``fee_currency`` (``lab.venues.broker_shape``: ``fee_qty`` coins, or its USD value at the fill price), or an Alpaca
    CFEE that moved no cash and took a negative coin ``qty``."""
    if r.get('fee_currency') is not None:
        if not base or str(r['fee_currency']).upper() != base.upper():
            return 0.0
        coins = _num(r.get('fee_qty'))
        if coins is None:
            usd, price = _num(r.get('net_amount')), _num(r.get('price'))
            coins = abs(usd) / price if usd and price else None
        return abs(coins) if coins else 0.0
    if r.get('activity_type') == 'CFEE' and not _num(r.get('net_amount')):
        qty = _num(r.get('qty'))
        return -qty if qty is not None and qty < 0 else 0.0
    return 0.0


def _fees(api, cids: dict[str, str], since: datetime, bases: dict[str, str] | None = None,
          coins: dict[str, float] | None = None) -> dict[str, float] | None:
    """USD fees the account reports per order id (CFEE/FEE activities from ``since``), or None when the history cannot
    be read in full. ``coins``, when given, is filled with the coins of each order's base currency (``bases``: order id
    -> base coin) its fees took in kind (``_fee_coins``); it is meaningful only when the result is not None. Pages like ``lab.accounting.ledger.sync_alpaca_fees``: ``page_token`` is the last row's id, at most
    ``FEE_PAGES`` pages of ``FEE_PAGE`` rows. A short page ends the history. A page that is not a list, a full page
    whose last row has no id to page from, a request that raises, or a full last page after ``FEE_PAGES`` pages
    (truncated) gives None: the fees read so far are dropped, so every order keeps its labelled estimate
    (``CRYPTO_FEE_BPS``) and a partial read never decides which orders are charged the reported fee."""
    if not cids:
        return {}
    out: dict[str, float] = {}
    token, seen = None, set()  # an activity id counted once, even if a page boundary re-delivers its row (QA #573)
    try:
        for _ in range(FEE_PAGES):
            q = urllib.parse.urlencode({'activity_types': 'CFEE,FEE', 'after': since.isoformat(), 'direction': 'asc',
                                        'page_size': FEE_PAGE, **({'page_token': token} if token else {})})
            rows = api.get(f'/v2/account/activities?{q}')
            if not isinstance(rows, list):
                return None
            for r in rows:
                oid = r.get('order_id') if isinstance(r, dict) else None
                if oid not in cids.values():
                    continue
                if r.get('id'):
                    if r['id'] in seen:
                        continue
                    seen.add(r['id'])
                usd = abs(_num(r.get('net_amount')) or 0.0) or abs((_num(r.get('qty')) or 0.0) * (_num(r.get('price')) or 0.0))
                out[oid] = out.get(oid, 0.0) + usd
                if coins is not None:
                    coins[oid] = coins.get(oid, 0.0) + _fee_coins(r, (bases or {}).get(oid))
            if len(rows) < FEE_PAGE:
                return out
            token = rows[-1].get('id') if isinstance(rows[-1], dict) else None
            if not token:
                return None
    except Exception:
        return None
    return None  # FEE_PAGES full pages: the history goes on


def _expire(fb: dict, now) -> dict[str, str]:
    """Give up on pending orders older than PENDING_MAX_AGE: one that never resolves would pin the order-list query's
    start, and after ORDER_PAGE later orders nothing newer could settle. The order is dropped unsettled (its fills, if
    any, are not counted), recorded as ``unreconciled-expired`` in ``settled`` and on each sleeve's book
    (``expired``), and the sleeves' valuation that day is unavailable with the reason."""
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz='UTC')
    now = now.tz_localize('UTC') if now.tzinfo is None else now
    out = {}
    for cid, o in list(fb['pending'].items()):
        at = pd.Timestamp(o['submitted_at'])
        at = at.tz_localize('UTC') if at.tzinfo is None else at
        if now - at < PENDING_MAX_AGE:
            continue
        fb['pending'].pop(cid)
        why = (f'order {cid} unreconciled-expired: unresolved after {PENDING_MAX_AGE.days} days, '
               f'its fills (if any) are not counted')
        fb.setdefault('settled', []).append({'order': cid, 'symbol': o['symbol'], 'status': 'unreconciled-expired',
                                             'filled': None, 'price': None, 'fee': None, 'fee_basis': None, 'reason': why})
        fb['settled'] = fb['settled'][-200:]
        for name in o['split']:
            book = fb['sleeves'].get(name)
            if book is not None:
                book['expired'] = (book.get('expired') or []) + [cid]
            out.setdefault(name, why)
    return out


def trade_date(at) -> str:
    """The New York trade date (``YYYY-MM-DD``) of a fill time: the ``date`` Alpaca's regulatory FEE rows carry."""
    t = pd.Timestamp(at)
    t = t.tz_localize('UTC') if t.tzinfo is None else t
    return t.tz_convert(NY).date().isoformat()


def _now(now) -> pd.Timestamp:
    t = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz='UTC')
    return t.tz_localize('UTC') if t.tzinfo is None else t.tz_convert('UTC')


def _desc_amount(text, pattern: str) -> float | None:
    m = re.search(pattern, str(text or ''))
    return _num(m.group(1).replace(',', '')) if m else None


def fee_kind(row: dict) -> str | None:
    """REG, TAF or CAT for an Alpaca regulatory FEE row (``activity_sub_type``, else the description's first word),
    else None: a fee with an order id is the order's own (crypto, ``_fees``)."""
    if not isinstance(row, dict) or row.get('activity_type') != 'FEE' or row.get('order_id'):
        return None
    kind = str(row.get('activity_sub_type') or str(row.get('description') or '').split(' ')[0]).upper()
    return kind if kind in REG_FEES else None


def allocate_fees(rows: list[dict], parts: dict[str, dict]) -> tuple[dict[str, float], list[dict]]:
    """Split one trade date's regulatory FEE rows among the sleeves that traded that day (module doc, **Regulatory
    fees**). ``parts``: {sleeve: {sold_usd, sold_qty, gross_usd}} of the day. REG goes by sold USD over the larger of
    the sleeves' total and the account's proceeds in the row ("REG fee for proceed of $762.96 ..."), TAF by sold
    shares likewise ("... of 1 shares ..."), CAT by gross USD over the sleeves' total. Returns ({sleeve: USD} and the
    account-level rows ``{id, date, kind, amount, reason}`` for the share no sleeve explains."""
    out: dict[str, float] = {}
    account = []
    for r in rows:
        kind, amount = fee_kind(r), abs(_num(r.get('net_amount')) or 0.0)
        if not kind or not amount:
            continue
        key, stated = (('sold_usd', _desc_amount(r.get('description'), r'\$([\d,]+(?:\.\d+)?)')) if kind == 'REG' else
                       ('sold_qty', _desc_amount(r.get('description'), r'of ([\d,]+(?:\.\d+)?) shares')) if kind == 'TAF' else
                       ('gross_usd', None))
        weights = {n: float(p.get(key) or 0.0) for n, p in parts.items() if float(p.get(key) or 0.0) > 0}
        total = sum(weights.values())
        denom = max(total, stated or 0.0)
        booked = 0.0
        for n, w in weights.items():
            usd = amount * w / denom
            out[n] = out.get(n, 0.0) + usd
            booked += usd
        rest = amount - booked
        if rest > 1e-9:
            why = ('no sleeve of the fill book traded that day' if not total else
                   f"the account's {'proceeds' if kind == 'REG' else 'shares sold'} that day exceed the sleeves' "
                   f'({stated:g} vs {total:g}): orders outside the fill book')
            account.append({'id': r.get('id'), 'date': r.get('date'), 'kind': kind, 'amount': rest, 'reason': why})
    return out, account


def _account_fee(fb: dict, row: dict) -> None:
    """Book a regulatory fee no sleeve explains at account level: kept, labelled, never dropped."""
    fb['account_fees_total'] = float(fb.get('account_fees_total') or 0.0) + float(row['amount'])
    fb['account_fees'] = ((fb.get('account_fees') or []) + [row])[-ACCOUNT_FEES_MAX:]


def _reg_fee_rows(api, start: str) -> list[dict] | None:
    """Alpaca's regulatory FEE rows created from ``start`` (a date; they post the evening after their trade date), or
    None when the history cannot be read in full (paged like ``_fees``)."""
    out, token, seen = [], None, set()
    try:
        for _ in range(FEE_PAGES):
            q = urllib.parse.urlencode({'activity_types': 'FEE', 'after': f'{start}T00:00:00Z', 'direction': 'asc',
                                        'page_size': FEE_PAGE, **({'page_token': token} if token else {})})
            rows = api.get(f'/v2/account/activities?{q}')
            if not isinstance(rows, list):
                return None
            for r in rows:
                if fee_kind(r) and r.get('id') not in seen:
                    seen.add(r.get('id'))
                    out.append(r)
            if len(rows) < FEE_PAGE:
                return out
            token = rows[-1].get('id') if isinstance(rows[-1], dict) else None
            if not token:
                return None
    except Exception:
        return None
    return None


def _regulatory_fees(api, fb: dict, now) -> None:
    """Read the regulatory fees of every trade date posted since the last read and book them (module doc). The first
    call only stamps ``reg_fee_from`` (today's trade date): earlier days belong to the catch-up line. A failed read
    keeps the days pending (``fees_pending`` on the records) with ``reg_fee_error``; never raises."""
    t = _now(now)
    if not fb.get('reg_fee_from'):
        fb['reg_fee_from'] = trade_date(t)
        fb['reg_fee_through'] = (date.fromisoformat(fb['reg_fee_from']) - timedelta(days=1)).isoformat()
    days = fb.setdefault('fee_days', {})
    for d in [d for d in days if d < fb['reg_fee_from']]:  # a trade settled late: its day is in the catch-up line
        for name in days.pop(d):
            book = fb['sleeves'].get(name)
            if book is not None:
                book.setdefault('fee_adj', []).append({'amount': 0.0, 'date': d, 'kind': 'catch-up day',
                                                       'fee_basis': FEE_UNBOOKED})
    cutoff = (t - REG_FEE_POSTED).date().isoformat()
    through = fb['reg_fee_through']
    if cutoff <= through:
        return
    start = (date.fromisoformat(through) + timedelta(days=1)).isoformat()
    rows = _reg_fee_rows(api, start)
    if rows is None:
        fb['reg_fee_error'] = f'regulatory FEE activities unreadable from {start}: the days stay pending'
        return
    fb.pop('reg_fee_error', None)
    by_day: dict[str, list] = {}
    for r in rows:
        d = str(r.get('date') or '')[:10]
        if start <= d <= cutoff:
            by_day.setdefault(d, []).append(r)
    for d in sorted(set(by_day) | {d for d in days if start <= d <= cutoff}):
        parts = days.pop(d, {})
        shares, account = allocate_fees(by_day.get(d, []), parts)
        for name in parts:
            book = fb['sleeves'].get(name)
            usd = shares.get(name, 0.0)
            if book is None:
                if usd:
                    _account_fee(fb, {'id': None, 'date': d, 'kind': 'sleeve', 'amount': usd,
                                      'reason': f'{name}: its fill book closed before the fee posted'})
                continue
            book.setdefault('fee_adj', []).append({'amount': usd, 'date': d, 'kind': 'regulatory', 'fee_basis': FEE_REPORTED,
                                                   'ids': [r.get('id') for r in by_day.get(d, [])]})
        for row in account:
            _account_fee(fb, row)
    fb['reg_fee_through'] = cutoff


def read_catchups(state_dir: Path) -> list[dict]:
    """The catch-up lines of ``FEE_CATCHUP`` (append only), oldest first; a line that does not parse is skipped."""
    path = Path(state_dir) / FEE_CATCHUP
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get('id'):
            out.append(r)
    return out


def _apply_catchups(fb: dict, entries: list[dict]) -> None:
    """Book each catch-up line once (``fee_catchups`` holds the ids booked): every equity sleeve's book gets one
    labelled ``fee_adj`` entry (0 where the line gives it nothing, so its record says the catch-up is in), a sleeve
    without a book and the line's ``account`` part go to ``account_fees``. A line that does not end before
    ``reg_fee_from`` would double-count the forward reads: it is not booked and ``fee_catchup_error`` says why."""
    applied = fb.setdefault('fee_catchups', [])
    start = fb.get('reg_fee_from')
    for e in entries:
        if e['id'] in applied:
            continue
        if not start or not e.get('through') or str(e['through']) >= start:
            fb['fee_catchup_error'] = (f"catch-up {e['id']} ends {e.get('through')}, not before the first fee read "
                                       f'{start}: not booked')
            continue
        sleeves = {n: float(v) for n, v in (e.get('sleeves') or {}).items()}
        label = {'id': e['id'], 'from': e.get('from'), 'through': e['through']}
        for name, book in fb['sleeves'].items():
            if book.get('kind', 'shares') == 'shares':
                book.setdefault('fee_adj', []).append({'amount': sleeves.pop(name, 0.0), 'date': e['through'],
                                                       'kind': 'catch-up', 'fee_basis': FEE_CATCHUP_BASIS, **label})
        for name, usd in sleeves.items():
            if usd:
                _account_fee(fb, {'id': e['id'], 'date': e['through'], 'kind': 'catch-up', 'amount': usd,
                                  'reason': f'{name}: no equity fill book when the catch-up was booked'})
        for row in e.get('account') or []:
            _account_fee(fb, {**row, 'kind': row.get('kind') or 'catch-up', 'catchup': e['id']})
        applied.append(e['id'])
        fb.pop('fee_catchup_error', None)


def live_dir() -> Path:
    """The live state dir, as ``lab.trading.live.STATE_DIR`` resolves it (``LAB_LIVE_DIR``)."""
    return Path(os.environ.get('LAB_LIVE_DIR', paths.DATA_LIVE))


def sync(api, journal: dict, now=None, state_dir: Path | None = None) -> dict:
    """Settle the pending orders Alpaca reports done, then, on Alpaca (a venue broker has no regulatory fees), book
    the regulatory fees posted since the last read and any new catch-up line in ``state_dir`` (default ``live_dir``).
    Returns ``{'unreconciled': {sleeve: reason}}`` for the sleeves whose orders are still unknown (working, unreadable
    or missing from the order list) or were just given up on (``_expire``). ``now``: the session's time (default: the
    clock). The fee step never raises and never changes the returned reasons."""
    out = _sync_orders(api, journal, now)
    if getattr(api, 'venue_client_id', None) is None:
        fb = _book(journal)
        try:
            _regulatory_fees(api, fb, now)
            _apply_catchups(fb, read_catchups(state_dir or live_dir()))
        except Exception as e:  # visible on the book, never a stopped sync
            fb['reg_fee_error'] = f'regulatory fee step failed ({type(e).__name__})'
    return out


def _sync_orders(api, journal: dict, now=None) -> dict:
    fb = _book(journal)
    expired = _expire(fb, now)
    pending = fb['pending']
    if not pending:
        return {'unreconciled': expired}
    since = min(pd.Timestamp(o['submitted_at']) for o in pending.values()) - pd.Timedelta(seconds=1)
    # Every order since the oldest pending one, no symbol filter: an order missing from a complete list was never placed.
    q = urllib.parse.urlencode({'status': 'all', 'after': since.isoformat(), 'direction': 'asc', 'limit': ORDER_PAGE,
                                'nested': 'false'})
    try:
        rows = [o for o in api.get(f'/v2/orders?{q}') or [] if isinstance(o, dict)]
        listed, error = {o.get('client_order_id'): o for o in rows}, None
        complete = len(rows) < ORDER_PAGE
    except Exception as e:
        listed, error, complete = {}, f'order list unreadable ({type(e).__name__})', False
    # #2421: a venue broker (lab.venues.broker_shape) sends a hash of an id the venue refuses (a Bybit stop id is over 36
    # characters); a row it cannot map back to the trader's id reports the hash, so the order is matched under both.
    venue_id = getattr(api, 'venue_client_id', None)
    rows = {cid: listed.get(cid) or (listed.get(venue_id(cid)) if venue_id else None) for cid in pending}
    done = {cid: o for cid, o in rows.items() if o is not None and o.get('status') in DONE}
    crypto_ids = {cid: o.get('id') for cid, o in done.items() if pending[cid]['kind'] == 'crypto' and o.get('id')}
    bases = {oid: str(pending[cid]['symbol']).split('/')[0] for cid, oid in crypto_ids.items()}
    in_kind: dict[str, float] = {}
    fees = _fees(api, crypto_ids, since.to_pydatetime(), bases, in_kind) if crypto_ids else {}
    bps = _num(getattr(api, 'crypto_fee_bps', None)) or CRYPTO_FEE_BPS  # the venue's own schedule when it states one
    for cid, o in done.items():
        filled, price = _num(o.get('filled_qty')) or 0.0, _num(o.get('filled_avg_price'))
        fee, basis, coins = 0.0, FEE_PENDING, 0.0  # an equity's regulatory fees post the next evening (#2826)
        if pending[cid]['kind'] == 'crypto':
            buy = pending[cid]['side'] == 'buy'
            reported = (fees or {}).get(o.get('id'))
            if reported is not None:  # coins taken in kind are valued at the fill price, the cash part at face value
                coins = in_kind.get(o.get('id'), 0.0) if buy else 0.0
                fee, basis = reported, 'reported'
            else:  # Alpaca and Bybit take a buy's fee in the coin and a sell's in the quote currency
                fee, basis = filled * (price or 0.0) * bps / 1e4, f'schedule {bps:g} bp'
                coins = filled * bps / 1e4 if buy else 0.0
        _settle(fb, cid, filled, price, fee, basis, o.get('status'), coins, o.get('filled_at'))
    out = dict(expired)
    for cid, o in list(pending.items()):
        seen = rows[cid]
        if complete and seen is None and o.get('submit_error'):
            # The submission failed and the complete order list has no such order: it never reached the book.
            _settle(fb, cid, 0.0, None, 0.0, 'not placed', 'not placed')
            continue
        why = error or (f"order {cid} still {seen.get('status')}" if seen else f'order {cid} not in the order list')
        for name in o['split']:
            out.setdefault(name, why)
    return {'unreconciled': out}


# ------------------------------------------------------------------ inception


def seed(journal: dict, kind: str, account_qty: dict[str, float], marks: dict[str, float] | None = None,
         at: str | None = None) -> list[str]:
    """Give sleeves that already hold targets but have no fill book (deployed mid-flight) a book seeded from the
    account's positions: per symbol, what no seeded book claims, pro rata by the unseeded sleeves' targets and capped
    at each target (``marks`` convert crypto USD targets to coins). Returns the seeded sleeves."""
    fb = _book(journal)
    fresh = {n: t for n, t in targets(journal, kind).items() if n not in fb['sleeves'] and t
             and n not in (journal.get('killed') or {})}
    if not fresh:
        return []
    for name in fresh:
        fb['sleeves'][name] = _new_book(kind, None, None, at or '')
        fb['sleeves'][name]['seeded'] = True
    for sym in {s for t in fresh.values() for s in t}:
        claimed = sum(b['qty'].get(sym, 0.0) for n, b in fb['sleeves'].items() if n not in fresh)
        free = float(account_qty.get(sym, 0.0)) - claimed
        want = {}
        for name, t in fresh.items():
            w = float(t.get(sym, 0.0))
            if kind == 'crypto':
                px = (marks or {}).get(sym)
                w = w / px if px else 0.0
            if w * free > 0:
                want[name] = w
        total = sum(want.values())
        if not total:
            continue
        for name, w in want.items():
            q = math.copysign(min(abs(w), abs(free) * abs(w) / abs(total)), w)
            if q:
                fb['sleeves'][name]['qty'][sym] = q
    return list(fresh)


# ------------------------------------------------------------------ valuation


def value(journal: dict, exp, kind: str, last: pd.Series, capital: float, run_id: str, at: str, model_nav: float | None,
          model_peak: float | None, unreconciled: dict | None, account_qty: dict[str, float] | None,
          data_through: str | None = None, killed: bool = False, session: str | None = None,
          marks_basis: dict | None = None, venue: str | None = None) -> dict | None:
    """Value one sleeve's fill book on ``last`` (the closes that mark its model NAV), queue its valuation record and
    return the fields the session report serves. None for a killed sleeve with no book (nothing left to value).
    ``marks_basis`` (#778), when given, is written on the record as is and read by nothing here (module doc); ``venue``
    too. A book a venue switch started (``epoch_start: 'model'``, ``lab.trading.switch_crypto_venue``) incepts at the model NAV,
    so the kill basis carries (LEDGER #468) and the new epoch starts with divergence 0; it waits for a model NAV."""
    fb = _book(journal)
    name = exp.name
    book = fb['sleeves'].get(name)
    reasons, status, period_fees, trades, adj, booked_adj = [], 'reconciled', 0.0, [], [], []
    if book is None and killed:
        return None
    if book is None or not book.get('valued'):
        seeded = bool(book and book.get('seeded'))
        book = book or _new_book(kind, capital, at, at)
        switched = book.get('epoch_start') == 'model'
        start = float(model_nav) if switched and model_nav is not None else 1.0
        book.update(capital=capital, inception=at, valued=True, nav=start, peak=start, trades=[])
        missing = [s for s, q in book['qty'].items() if q and _num(last.get(s)) is None]
        if switched and model_nav is None:
            book['valued'] = False
            status, reasons = 'unavailable', ['venue switch: the new fill epoch waits for a model NAV to start from']
        elif missing:  # a seeded holding without a close cannot start the series
            book['valued'] = False
            status, reasons = 'unavailable', [f"no mark for {', '.join(sorted(missing))}"]
        else:
            book['marks'] = {s: float(last[s]) for s, q in book['qty'].items() if q}
            status = 'inception'
            reasons = (['seeded from account positions pro rata by targets' if seeded else 'new sleeve, starts flat']
                       if not switched else [f"re-incept: the fill book on {book.get('venue')} restarts from the account's "
                                             'holdings at the model NAV (the kill basis carries, LEDGER #468)'
                                             if book.get('epoch_reason') == 'reincept' else
                                             f"venue switch: a new fill epoch on {book.get('venue')} starts at the model NAV "
                                             '(the kill basis carries, LEDGER #468)'])
            book.pop('epoch_start', None)
            book.pop('epoch_reason', None)
        fb['sleeves'][name] = book
        capital_flow = 0.0
    else:
        capital_flow = float(capital) - float(book.get('capital') or 0.0)
        if (unreconciled or {}).get(name):
            reasons.append(unreconciled[name])
        trades = book.get('trades') or []
        adj = book.get('fee_adj') or []  # regulatory fees read since the last valuation (#2826)
        period_fees = sum(t.get('fee', 0.0) for t in trades) + sum(float(a.get('amount') or 0.0) for a in adj)
        before = dict(book['qty'])
        for t in trades:
            before[t['symbol']] = before.get(t['symbol'], 0.0) - t['qty']
        syms = {s for s, q in before.items() if abs(q) > 1e-12} | {t['symbol'] for t in trades} | set(book['qty'])
        no_mark = sorted(s for s in syms if _num(last.get(s)) is None)
        stale = sorted(s for s, q in before.items() if abs(q) > 1e-12 and s not in (book.get('marks') or {}))
        if no_mark:
            reasons.append(f"no mark for {', '.join(no_mark)}")
        if stale:
            reasons.append(f"no previous mark for {', '.join(stale)}")
        over = _overclaimed(fb, kind, book['qty'], account_qty)
        if over:
            reasons.append(f"sleeves claim more than the account holds: {', '.join(over)}")
        if reasons:
            status = 'unavailable'
        else:
            pnl = sum(q * (float(last[s]) - book['marks'][s]) for s, q in before.items() if abs(q) > 1e-12)
            pnl += sum(t['qty'] * (float(last[t['symbol']]) - t['price']) - t.get('fee', 0.0) for t in trades)
            pnl -= sum(float(a.get('amount') or 0.0) for a in adj)
            base = float(book.get('capital') or 0.0)
            book['nav'] = book['nav'] * (1 + pnl / base) if base else book['nav']
            book['peak'] = max(book['peak'], book['nav'])
            book['fees_total'] = float(book.get('fees_total') or 0.0) + period_fees
            book['marks'] = {s: float(last[s]) for s, q in book['qty'].items() if abs(q) > 1e-12}
            book['trades'] = []
            book['fee_adj'] = []
            booked_adj = adj
            book['capital'] = capital
    pending_days = sorted(d for d, parts in (fb.get('fee_days') or {}).items() if name in parts)
    bases = ({t.get('fee_basis') for t in trades if t.get('fee_basis') and t.get('fee_basis') != FEE_PENDING}
             | {a.get('fee_basis') for a in adj if a.get('fee_basis')} | ({FEE_PENDING} if pending_days else set()))
    record = {
        'id': f'{run_id}:{name}', 'at': at, 'date': data_through, 'session': session, 'sleeve': name,
        'config': config_version(exp), 'tier': getattr(exp, 'tier', None), 'allocation': getattr(exp, 'allocation', None),
        'capital': capital, 'capital_flow': round(capital_flow, 6),
        'model_nav': model_nav, 'model_peak': model_peak,
        'fill_nav': book['nav'] if status != 'unavailable' else None, 'fill_peak': book['peak'] if status != 'unavailable' else None,
        'status': status, 'reason': '; '.join(reasons) or None, 'inception': book.get('inception'),
        # this valuation's fees (on an unavailable day: the fees waiting in the book for the next valuation)
        'fees': round(period_fees, 6), 'fees_total': round(float(book.get('fees_total') or 0.0), 6),
        'fee_basis': sorted(bases) or None,
        'holdings': {s: q for s, q in book['qty'].items()}, 'killed': bool(killed),
        'expired_orders': list(book.get('expired') or []),
    }
    if pending_days:  # #2826: these days' regulatory fees are not read yet (never booked as 0)
        record['fees_pending'] = pending_days
        if fb.get('reg_fee_error'):
            record['fee_error'] = fb['reg_fee_error']
    catchup = [{k: a.get(k) for k in ('id', 'from', 'through', 'amount')} for a in booked_adj if a.get('kind') == 'catch-up']
    if catchup:  # the one labelled catch-up line of the fees booked as 0 before ``reg_fee_from``
        record['fee_catchup'] = catchup
    record['divergence'] = (round(model_nav - record['fill_nav'], 8) if model_nav is not None and record['fill_nav'] is not None
                            else None)
    if marks_basis is not None:  # #778: display only, after every computed field; nothing here reads it
        record['marks_basis'] = marks_basis
    if venue is not None:
        record['venue'] = venue
    _queue(fb, record)
    if killed and status != 'unavailable' and not book['qty'] and not any(name in o['split'] for o in fb['pending'].values()):
        fb['sleeves'].pop(name, None)  # flat after a kill: the epoch ends; a revived sleeve starts a new book
        record['epoch_closed'] = True
    return {'nav_basis': 'model', 'fill_nav': record['fill_nav'], 'fill_status': status, 'fill_reason': record['reason'],
            'fill_inception': record['inception'], 'divergence': record['divergence']}


def skip(journal: dict, exp, run_id: str, at: str, capital: float, reason: str, session: str | None = None) -> None:
    """A session that could not value the sleeve (stale data) still leaves a record: both NAVs unavailable, the book
    untouched (its move is booked at the next valuation). Nothing for a sleeve without a started book."""
    fb = _book(journal)
    book = fb['sleeves'].get(exp.name)
    if not book or not book.get('valued'):
        return
    pending_days = sorted(d for d, parts in (fb.get('fee_days') or {}).items() if exp.name in parts)
    _queue(fb, {
        'id': f'{run_id}:{exp.name}', 'at': at, 'date': None, 'session': session, 'sleeve': exp.name,
        'config': config_version(exp), 'tier': getattr(exp, 'tier', None), 'allocation': getattr(exp, 'allocation', None),
        'capital': capital, 'capital_flow': round(float(capital) - float(book.get('capital') or 0.0), 6),
        'model_nav': None, 'model_peak': None, 'fill_nav': None, 'fill_peak': None, 'status': 'unavailable',
        'reason': reason, 'inception': book.get('inception'), 'fees': round(sum(t.get('fee', 0.0) for t in book.get('trades') or []), 6),
        'fees_total': round(float(book.get('fees_total') or 0.0), 6), 'fee_basis': None,
        'holdings': dict(book['qty']), 'killed': False, 'divergence': None,
        **({'fees_pending': pending_days} if pending_days else {})})


def _overclaimed(fb: dict, kind: str, qty: dict[str, float], account_qty: dict[str, float] | None) -> list[str]:
    """Symbols of this sleeve where all sleeves' fill books together claim more than the account holds."""
    if account_qty is None:
        return []
    out = []
    for sym in qty:
        claimed = sum((b.get('qty') or {}).get(sym, 0.0) for b in fb['sleeves'].values() if b.get('kind', kind) == kind)
        held = float(account_qty.get(sym, 0.0))
        tol = QTY_TOL[kind] + (0.01 * abs(claimed) if kind == 'crypto' else 0.0)
        if (claimed > 0 and held < claimed - tol) or (claimed < 0 and held > claimed + tol):
            out.append(sym)
    return sorted(out)


# ------------------------------------------------------------------ ledger and views


def _queue(fb: dict, record: dict) -> None:
    fb['outbox'] = (fb.get('outbox') or [])[-(OUTBOX_MAX - 1):] + [record]


def flush(journal: dict, state_dir: Path) -> int:
    """Append the queued valuation records to the ledger (before state.json is written). Returns how many. On a
    failure it raises and keeps the queue (at most OUTBOX_MAX records) for the next save; ``live._save`` catches it,
    so a ledger failure never stops state.json from being written. A partly written batch is retried whole, and
    ``read`` keeps one record per id."""
    fb = journal.get('fill_book') or {}
    rows = fb.get('outbox') or []
    if not rows:
        return 0
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(state_dir / LEDGER, 'a') as f:
        for r in rows:
            f.write(json.dumps(r, default=str) + '\n')
    fb['outbox'] = []
    return len(rows)


def flush_splits(journal: dict, state_dir: Path) -> int:
    """Append the queued split records to ``fill_splits.jsonl`` (append only, never rotated or rewritten) and clear
    the queue. Returns how many. On a failure it raises and keeps the queue for the next save; ``live._save`` catches
    it after the other ledgers, so it never stops them or ``state.json``. A crash between this append and
    ``state.json`` appends the same records again at the next save, as byte-identical lines: readers drop exact
    duplicate lines, never records that merely share a ``cid`` (a refused duplicate submission is its own attempt). A
    torn last line is closed first, so a new record never joins it; readers skip a line that does not parse."""
    fb = journal.get('fill_book') or {}
    rows = fb.get('split_outbox') or []
    if not rows:
        return 0
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / SPLITS
    lines = ''.join(json.dumps(r, default=str, separators=(',', ':')) + '\n' for r in rows)
    size = path.stat().st_size if path.exists() else 0
    with open(path, 'a+b') as f:
        if size:
            f.seek(size - 1)
            if f.read(1) != b'\n':
                f.write(b'\n')
        f.write(lines.encode())
    fb['split_outbox'] = []
    return len(rows)


def read(state_dir: Path) -> list[dict]:
    """The ledger's records, oldest first, the last one per id (a rerun after a crash may repeat one)."""
    path = Path(state_dir) / LEDGER
    if not path.exists():
        return []
    rows: dict[str, dict] = {}
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get('id'):
            rows.pop(r['id'], None)
            rows[r['id']] = r
    return list(rows.values())


def read_attestations(state_dir: Path) -> list[dict]:
    """The seed attestations of ``ATTESTATIONS`` (append only), oldest first; a line that does not parse is skipped."""
    path = Path(state_dir) / ATTESTATIONS
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get('sleeve') and r.get('inception'):
            out.append(r)
    return out


def check_attestation(record: dict, att: dict) -> dict:
    """Whether a seed attestation proves a seeded inception record (module doc, **Inception**): every seeded symbol's
    net broker-filled quantity equals its seeded quantity exactly, each with at least one fill id, a VWAP and a mark,
    no filled symbol outside the seed, and no other sleeve holding the symbols. Returns ``{status: 'attested' |
    'mismatch', reason, residual_usd, id, at, mark_source, fills}``; ``residual_usd`` is ``sum q x (mark - vwap)``,
    recomputed here from the attested numbers (the seed's cost basis against the broker's), null on a mismatch."""
    held = {s: float(q) for s, q in (record.get('holdings') or {}).items() if abs(float(q or 0.0)) > 1e-12}
    syms = att.get('symbols') if isinstance(att.get('symbols'), dict) else {}
    problems = []
    for s, q in sorted(held.items()):
        a = syms.get(s) if isinstance(syms.get(s), dict) else None
        filled = _num((a or {}).get('filled'))
        if a is None or filled is None:
            problems.append(f'{s}: no fill attested')
        elif abs(filled - q) > 1e-9:
            problems.append(f'{s}: filled {filled:g}, seeded {q:g}')
        elif not a.get('fill_ids'):
            problems.append(f'{s}: no broker fill id')
        elif _num(a.get('vwap')) is None or _num(a.get('mark')) is None:
            problems.append(f'{s}: no fill price or inception mark')
    for s, a in sorted(syms.items()):
        if s not in held and abs(_num((a or {}).get('filled')) or 0.0) > 1e-9:
            problems.append(f'{s}: filled but not seeded')
    for s, names in sorted((att.get('others') or {}).items()):
        problems.append(f"{s}: also held by {', '.join(sorted(names))}")
    if att.get('sleeve') != record.get('sleeve') or att.get('inception') != record.get('inception'):
        problems.append('the attestation names another sleeve or inception')
    base = {'id': att.get('id'), 'at': att.get('at'), 'mark_source': att.get('mark_source'),
            'fills': sum(len(syms[s].get('fill_ids') or []) for s in held if isinstance(syms.get(s), dict))}
    if problems:
        return base | {'status': 'mismatch', 'reason': 'seed attestation failed: ' + '; '.join(problems), 'residual_usd': None}
    residual = sum(q * (float(syms[s]['mark']) - float(syms[s]['vwap'])) for s, q in held.items())
    return base | {'status': 'attested', 'reason': None, 'residual_usd': round(residual, 2)}


def history(records: list[dict], attestations: list[dict] | None = None) -> dict:
    """Per sleeve: ``model`` and ``fill`` series ([at, nav]; fill is null on an unavailable day), ``divergence``
    ([at, model - fill] or null), the latest status and reason, the epoch's inception and the counts.

    What in the epoch's fill NAV is not broker-confirmed (#162 review): ``seeded`` (its inception holdings were
    allocated pro rata from the account's positions, not filled; it stays true, a fact about the epoch, and
    ``seed_attestation`` says whether the broker's fills prove the seed, #2826), ``estimated_fees`` ([at, fee bases] of each valuation whose
    fees came from the fee schedule because the account reported none), ``fees_unbooked`` (valuations that booked an
    equity's regulatory fees as 0, counted until the catch-up line lands) and ``fees_pending`` (the latest record's
    trade dates whose regulatory fees are not read yet). The series compounds, so one estimated input carries into
    every later point of the epoch. ``attestations``: ``read_attestations``; the last one per sleeve and inception wins."""
    atts = {(a.get('sleeve'), a.get('inception')): a for a in attestations or []}
    out: dict[str, dict] = {}
    for r in records:
        name = r.get('sleeve')
        if not name:
            continue
        h = out.setdefault(name, {'model': [], 'fill': [], 'divergence': [], 'seeded': False, 'estimated_fees': [],
                                  'fees_unbooked': 0, 'fees_pending': [], 'seed_attestation': None})
        if r.get('status') == 'inception' and h['fill']:  # a new epoch (revived after a kill, a venue switch): its own series
            h.setdefault('epochs', []).append({'inception': h.get('inception'), 'venue': h.get('venue'),  # its own label (#1922 review)
                                               **{k: h[k][-HISTORY_POINTS:] for k in ('model', 'fill', 'divergence')}})
            h.update(model=[], fill=[], divergence=[], seeded=False, estimated_fees=[], fees_unbooked=0,
                     seed_attestation=None)
        if r.get('status') == 'inception' or 'inception' not in h:
            h['inception'] = r.get('inception')
        if r.get('status') == 'inception' and str(r.get('reason') or '').startswith('seeded'):
            att = atts.get((name, r.get('inception')))
            h['seeded'] = True
            h['seed_attestation'] = check_attestation(r, att) if att else None
        estimated = [b for b in r.get('fee_basis') or [] if str(b).startswith('schedule')]
        if estimated:
            h['estimated_fees'].append([r['at'], estimated])
        if r.get('fee_catchup'):  # the catch-up line books every fee the earlier records booked as 0
            h['fees_unbooked'] = 0
        elif set(r.get('fee_basis') or []) & set(UNBOOKED_BASES):
            h['fees_unbooked'] += 1
        h['fees_pending'] = list(r.get('fees_pending') or [])
        h['fee_error'] = r.get('fee_error')
        h['model'].append([r['at'], r.get('model_nav')])
        h['fill'].append([r['at'], r.get('fill_nav')])
        h['divergence'].append([r['at'], r.get('divergence')])
        h.update(status=r.get('status'), reason=r.get('reason'), config=r.get('config'), fees_total=r.get('fees_total'))
        if r.get('venue'):
            h['venue'] = r['venue']
    for h in out.values():
        h['n'] = len(h['fill'])
        h['available_n'] = sum(v is not None for _, v in h['fill'])
        for k in ('model', 'fill', 'divergence'):
            h[k] = h[k][-HISTORY_POINTS:]
    return out
