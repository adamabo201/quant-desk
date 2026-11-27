"""Shared Alpaca paper broker census (CENSUS52 v1.1, issues #372 and #321): pure checks over recorded responses.

This is a library, not an acquisition. It never makes a request, reads a credential, opens a file or keeps state:
every function takes already-recorded response objects or bytes from its caller and returns a new value. The desk
uses its receipts, manifests and order/activity walks (lab/accounting/reconcile.py, lab/accounting/activities.py, lab/accounting/orders_census.py);
the #321 shortfall adapter that used its merge, link and population checks was deleted 2026-11-13 (#2296), the unused
inventory, anchor, fee-link and public-view functions were removed 2026-11-09, and the merge, L1 row, fill-link, 4B
and finality/population functions that only that adapter called were removed 2026-11-24 (git history restores all).

Design: v0 (issue #372, comment 5858186987), v1 (5858286436) and v1.1 (5858308575), after the ASTRA-CENSUS53
reviews (5858262051, 5858292734, 5858349079). The #367 feasibility contract is Codex's and is not changed here; this
module supplies the census inputs it names and never assigns ownership.

Conventions
-----------
* **Exact numbers.** Quantities, prices and amounts are ``Decimal`` built from the provider's decimal strings (or
  JSON numbers parsed as ``Decimal`` by ``parse_body``), never ``float``. A float in a payload is refused, and so is
  text the decimal module cannot represent (``to_decimal`` gives ``None``, ``parse_body`` ``number_invalid``): every
  ``Decimal`` is built under the module's context, never a ``NaN`` from the thread's traps.
* **Fingerprints.** ``fingerprint`` is SHA-256 of ``canonical_json``: sorted keys, separators ``(',', ':')``,
  ``ensure_ascii=False``, UTF-8, with a ``Decimal`` written as its own decimal text. Two records with one id and two
  fingerprints are an identity ``conflict``: both are kept, in the order acquired, never newest-wins. An order's identity
  (``order_identity``, the order walks and the time walk) is the fingerprint of the record with every RFC 3339
  timestamp cut to microseconds and its trailing zeros dropped: Alpaca renders the same order's ``submitted_at``,
  ``created_at``, ``updated_at`` and ``filled_at`` at nanoseconds on one page and microseconds on another
  (2026-10-23/24: ``...45.882601451Z`` on the plain page, ``...45.882601Z`` on the cursor and ``after`` pages), the
  same instant twice, which is not a lifecycle change. The bytes of every page stay in the receipts as served; a
  difference in any other field is a conflict as before.
* **No ambient state.** Every ``Decimal`` operation and every ``Decimal`` written as text (fingerprints) goes through the module's own fully pinned context (``_context``, ``capitals=1``),
  never the thread's context or ``decimal.DefaultContext``; JSON integers are read (``parse_body``, at most 4300
  digits) and written (fingerprints) in chunks, whatever ``sys.set_int_max_str_digits`` says: identical inputs give
  byte-identical output.
* **Times.** RFC 3339 strings are compared as integer nanoseconds (Alpaca returns up to nine fractional digits).
  Bounds and lifetimes are ``timedelta`` values supplied by the caller; an undocumented bound is ``None``.
* **Statuses.** Enumeration: ``complete``, ``incomplete``, ``unknown``, ``conflict`` (precedence in that reverse
  order: a conflict wins, then positive evidence of a gap, then an unproven result). A missing input makes a result
  ``unknown`` or ``unavailable``; zero is never a stand-in for missing data, and a missing activity row is never a zero
  delta.
* **Conflicts are always stated.** Every function that can be wrong about a conflicted record takes the
  cross-acquisition conflicts as a required input with no default (``conflicts``): ``{}`` means none, and ``None``
  means not supplied, which is never read as "no conflict" (coverage is then ``unknown``).
* **Distinct ids.** A fill or activity id counts once wherever rows are counted (an exact repeat is not another
  row), and one id with two payloads is a conflict there too.
* **Errors.** ``CensusError`` carries a fixed code only, never an input value, so a private price or fee cannot
  leak through an error message (fixture 10). Functions return statuses for data defects and raise only for a
  caller's programming error (a bad argument type or an impossible interval).

Layers
------
* **L0 receipts** (v0 §3): ``receipt``, ``page_from_receipt``, ``manifest``, ``verify_manifest``, ``parse_body``.
* **4A order enumeration** (v1.1 §4A): ``walk``, ``order_census`` (ascending ``after_order_id`` and descending
  ``before_order_id`` walks, ``limit`` 500, no time filters, local ``[A - L, B)`` selection with its own status,
  local attempt cids, which the caller must supply), ``order_time_walk`` (the time-only fallback: tied or saturated
  boundaries stay ``incomplete``). Matching walks are consistency evidence only: both can omit the same record.
* **4C posting coverage**: ``enumerate_activities``, ``activity_coverage``. The earliest reachable order and activity
  are recorded as observed facts (``earliest_reachable``), never as a retention guarantee.
* Removed as unused (git history restores them): on 2026-11-09 the 6A/6B inventory functions and the C1 interval
  reconciliation and blinding functions (``inventory``, ``anchor_from_positions``, ``consumed_q``, ``planner_crosscheck``,
  ``link_fees``, ``account_identity``, ``reconcile_interval``, ``crypto_disclosure``, ``public_view``); on 2026-11-24
  the L1 rows, fill links, 4B subset and 4C finality that only the #321 adapter used (``merge_acquisitions``,
  ``normalized_rows``, ``link_fills``, ``window_fills``, ``reconcile_orders``, ``execution_coverage``, ``finality``,
  ``population``).

Not here: order **roles** (v0 §5: crypto session, reconcile, probe, stop/kill, else ``unknown``). A role needs the
original order plus the desk's causal records (journal, trace, the probe set), never a cid prefix alone, and v1 §6B
leaves attribution to the #367 exporter; this module sees broker responses only.

Unverified provider facts (marked (verify) in the design) are kept conservative here:

* activities ``after``/``until`` and order ``after``/``until`` are treated as exclusive;
* CFEE rows are linked to fills only through an ``order_id`` field when present;
* a non-trade activity whose ``status`` is not ``executed`` has an unknown effect;
* the symbol format of CFEE and other non-trade rows (``BTCUSD``, ``BTC/USD`` or the bare coin ``BTC``) is unknown,
  and so is how a cross pair (``ETH/BTC``) moves its quote coin: a row naming the same base asset in another form
  (``BTC``, ``BTCUSDT``) or as a pair's quote (``ETHBTC``) is ambiguous for ``BTCUSD``, never skipped; the other way
  round, a bare-coin CFEE is ambiguous for any target that is not a crypto pair (an equity ``BTC``, such as a bitcoin
  trust's ticker), and a bare-coin JNLS or ACATS for an equity whose ticker is the base of a crypto pair in view;
* the symbol format of FILL rows: Alpaca is expected to write a crypto trade in pair form (``BTC/USD``), but a FILL
  naming the bare coin (``BTC``) cannot be told from an equity trade in that ticker, so it is ambiguous for an equity
  whose ticker is the base of a crypto pair in view, as a JNLS or ACATS is (#416 item 7);
* the unit of a CFEE is unknown when it carries both a nonzero ``qty`` (coin) and a nonzero ``net_amount`` (cash):
  such a row is ambiguous for both inventory and cash;
* whether every fee the broker charges (regulatory SEC and FINRA TAF fees included) is posted as an activity row is
  unknown: a fee without a row is v0 §7's ``omitted`` class and can only appear in the residual;
* option exercise, assignment and expiry rows (and any other unfamiliar type) may move the underlying: an unknown
  type naming the target, no symbol, the target's base asset, or an OCC option contract on the target's root makes
  that target's inventory ``unknown``;
* a positions or account snapshot reflects an unknown instant between its request and its response
  (``read_started_at`` .. ``t0``/``at``): a delta inside that read makes the result ``unknown``;
* an activity posts at or after its effect (v1 §4C), within the undocumented lag F; a date-only effect may lie
  anywhere in its day, so proving the activities of ``(t0, t]`` needs postings from a day-span before ``t0``.
"""
from __future__ import annotations

import decimal
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType

ORDER_LIMIT = 500  # GET /v2/orders: largest page
ACTIVITY_PAGE_SIZE = 100  # GET /v2/account/activities: largest page

# Order states after which nothing more fills. Any other status (including an unfamiliar one) is open at the snapshot.
TERMINAL_ORDER_STATUSES = frozenset({'filled', 'canceled', 'expired', 'rejected', 'replaced'})

FILL = 'FILL'
SIGNED_QTY_TYPES = frozenset({'CFEE', 'JNLS', 'ACATS'})  # inventory moves by the activity's own signed qty, once
RATIO_TYPES = frozenset({'SSP', 'MA'})  # inventory moves by a caller-supplied ratio (per activity id)
CASH_TERMS = MappingProxyType({
    FILL: 'fills',
    'FEE': 'fees', 'CFEE': 'fees', 'PTC': 'fees', 'PTR': 'fees', 'DIVFEE': 'fees',
    'CSD': 'external_flows', 'CSW': 'external_flows', 'JNLC': 'external_flows', 'TRANS': 'external_flows',
    'ACATC': 'external_flows', 'JNLS': 'external_flows', 'ACATS': 'external_flows',
    'DIV': 'dividends_interest', 'DIVCGL': 'dividends_interest', 'DIVCGS': 'dividends_interest',
    'DIVFT': 'dividends_interest', 'DIVNRA': 'dividends_interest', 'DIVROC': 'dividends_interest',
    'DIVTW': 'dividends_interest', 'DIVTXEX': 'dividends_interest', 'INT': 'dividends_interest',
    'INTNRA': 'dividends_interest', 'INTTW': 'dividends_interest',
    'CIL': 'corporate_actions', 'SSP': 'corporate_actions', 'MA': 'corporate_actions',
})


_NS = 10 ** 9
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_TS = re.compile(r'(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})', re.ASCII)
_DECIMAL_TEXT = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?', re.ASCII)
_HEX64 = re.compile(r'[0-9a-f]{64}')

# Walk parameters (v1.1 §4A for orders; v0 §3/§4 for activities). Anything outside ``allowed`` is refused: a filter
# (symbols, side, activity types, date) would make the walk something other than a census of the account.
_WALKS = MappingProxyType({
    ('orders', 'asc'): ('after_order_id', 'limit', frozenset({'status', 'nested', 'limit', 'direction'})),
    ('orders', 'desc'): ('before_order_id', 'limit', frozenset({'status', 'nested', 'limit', 'direction'})),
    ('activities', 'asc'): ('page_token', 'page_size', frozenset({'after', 'until', 'direction', 'page_size'})),
    ('activities', 'desc'): ('page_token', 'page_size', frozenset({'after', 'until', 'direction', 'page_size'})),
})
_MAX_LIMIT = MappingProxyType({'orders': ORDER_LIMIT, 'activities': ACTIVITY_PAGE_SIZE})
_CONFLICT_REASONS = frozenset({'fingerprint_conflict', 'direction_fingerprint_conflict',
                               'time_walk_fingerprint_conflict'})
# Unproven, not a gap: page-bound exhaustion (v1.1 §4A: "unknown", never truncated-complete), a lookback with no
# declared maximum order lifetime, and an order census whose caller did not supply the local attempts.
# A cursor page that returns no id the walk had not read (``cursor_fixed_point``, Alpaca 2026-10-21: the cursor order's
# own page again, or two pages in a cycle) is the same: the walk stopped where the documented cursor stopped advancing.
_UNKNOWN_REASONS = frozenset({'page_bound_exhausted', 'lookback_unknown', 'local_attempts_not_supplied',
                              'cursor_fixed_point'})


class CensusError(ValueError):
    """A caller error with a fixed code. It never carries an input value (prices and fees stay out of errors)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# --------------------------------------------------------------------------------------------------------------
# Exact values, canonical JSON and times

# Ints and text: every interpreter converts an int of up to 640 digits (``sys.set_int_max_str_digits`` accepts 0,
# unlimited, or at least 640), so ints are read and written in chunks of 600 digits and the process-wide limit never
# decides a result (#416 item 2). A JSON integer longer than CPython's default limit, fixed here, is refused.
_INT_DIGITS = 4300
_INT_CHUNK = 600
_INT_CHUNK_BOUND = 10 ** _INT_CHUNK


def _int_from_text(text: str) -> int:
    """The int of a JSON integer's text (``-?(0|[1-9][0-9]*)``), built in chunks: the same under any
    ``sys.set_int_max_str_digits``."""
    negative = text[:1] == '-'
    digits = text[1:] if negative else text
    value = 0
    for i in range(0, len(digits), _INT_CHUNK):
        chunk = digits[i:i + _INT_CHUNK]
        value = value * 10 ** len(chunk) + int(chunk)
    return -value if negative else value


def _int_text(n: int) -> str:
    """``int.__repr__``'s text of an int, written in chunks: the same under any ``sys.set_int_max_str_digits``, never
    its ``ValueError``."""
    if -_INT_CHUNK_BOUND < n < _INT_CHUNK_BOUND:
        return int.__repr__(n)
    sign, rest, parts = '-' if n < 0 else '', abs(n), []
    while rest:
        rest, low = divmod(rest, _INT_CHUNK_BOUND)
        parts.append(low)
    return sign + int.__repr__(parts[-1]) + ''.join(f'{p:0{_INT_CHUNK}d}' for p in reversed(parts[:-1]))


def _context() -> decimal.Context:
    """A fresh context per computation (no shared mutable state): wide precision, and any rounding raises. Every
    field is pinned, so nothing is copied from ``decimal.DefaultContext`` (a ``Context`` field left ``None`` is), and
    ``capitals=1`` fixes how a ``Decimal`` is written (``_str``)."""
    return decimal.Context(prec=200, rounding=decimal.ROUND_HALF_EVEN, Emin=decimal.MIN_EMIN,
                           Emax=decimal.MAX_EMAX, capitals=1, clamp=0, flags=[],
                           traps=[decimal.Inexact, decimal.InvalidOperation, decimal.Overflow,
                                  decimal.DivisionByZero])


def _str(value) -> str:
    """Text of a value, with a ``Decimal`` written by the module's own context (``1E+2``), never by ``str()``, which
    reads the thread's ambient ``capitals`` (``1e+2`` under ``capitals=0``)."""
    if isinstance(value, Decimal):
        return _context().to_sci_string(value)
    return str(value)


def to_decimal(value) -> Decimal | None:
    """The exact ``Decimal`` of a provider value (a decimal string, an int or a ``Decimal``), else ``None``.

    Floats, booleans, non-finite values and loose text (whitespace, underscores) are refused: they are either
    already rounded or not what the provider sent. So is text the decimal module cannot represent (an exponent beyond
    its range): it is built exactly under the module's own context, never the thread's, so it is ``None`` whatever the
    ambient traps are, never a ``NaN`` and never a raw ``decimal`` exception."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int) or (isinstance(value, str) and _DECIMAL_TEXT.fullmatch(value)):
        return _exact(value)
    return None


def _exact(value) -> Decimal | None:
    """``Decimal(value)`` built exactly, with the module's context deciding a conversion error (the constructor's own
    ``context`` argument: the thread's context is neither read nor changed); ``None`` for anything not finite."""
    try:
        number = Decimal(value, _context())
    except decimal.DecimalException:
        return None
    return number if number.is_finite() else None


def _emit(obj, out: list) -> None:
    if obj is None:
        out.append('null')
    elif obj is True:
        out.append('true')
    elif obj is False:
        out.append('false')
    elif isinstance(obj, str):
        out.append(json.dumps(obj, ensure_ascii=False))
    elif isinstance(obj, int):
        out.append(_int_text(obj))  # never int.__repr__ alone: past the process's digit limit it raises
    elif isinstance(obj, Decimal):
        if not obj.is_finite():
            raise CensusError('nonfinite_number')
        out.append(_str(obj))  # never str(obj): its exponent letter follows the ambient context
    elif isinstance(obj, float):
        raise CensusError('float_value')
    elif isinstance(obj, (list, tuple)):
        out.append('[')
        for i, item in enumerate(obj):
            if i:
                out.append(',')
            _emit(item, out)
        out.append(']')
    elif isinstance(obj, Mapping):
        if not all(isinstance(k, str) for k in obj):
            raise CensusError('non_string_key')
        out.append('{')
        for i, key in enumerate(sorted(obj)):
            if i:
                out.append(',')
            out.append(json.dumps(key, ensure_ascii=False))
            out.append(':')
            _emit(obj[key], out)
        out.append('}')
    else:
        raise CensusError('unsupported_type')


def canonical_json(obj) -> str:
    """Canonical JSON text: ``json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False)`` for plain
    JSON values, with a ``Decimal`` written as its decimal text (``Decimal('1.50')`` -> ``1.50``, ``Decimal('1E+2')``
    -> ``1E+2`` under any ambient decimal context). Floats are refused."""
    out: list[str] = []
    _emit(obj, out)
    return ''.join(out)


def fingerprint(obj) -> str:
    """SHA-256 (hex) of ``canonical_json(obj)`` in UTF-8."""
    text = canonical_json(obj)
    try:
        data = text.encode('utf-8')
    except UnicodeEncodeError:
        data = None
    if data is None:
        raise CensusError('encoding_invalid')
    return hashlib.sha256(data).hexdigest()


def _order_canonical(obj):
    """``obj`` with every RFC 3339 timestamp string rounded to the nearest microsecond (half up, the carry into the
    seconds included) and its fraction's trailing zeros dropped, and without an order's ``source`` key; other values
    as they are. Alpaca serves one order in two renderings (production census files 2026-10-14 to 2026-11-14, #2791):
    nanoseconds with ``source: null``, and microseconds rounded, not cut, with ``source: "access_key"``
    (``...54.658913949Z`` and ``...54.658914Z`` both read ``...54.658914Z``). ``source`` is the channel that placed
    the order, not its lifecycle; the reconciliation never reads it (``lab.accounting.reconcile.ORDER_COLS``)."""
    if isinstance(obj, str):
        m = _TS.fullmatch(obj)
        if m is None:
            return obj
        y, mo, d, h, mi, sec, frac, tz = m.groups()
        ns = int((frac or '').ljust(9, '0'))
        try:
            t = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec)) + timedelta(microseconds=(ns + 500) // 1000)
        except ValueError:
            return obj
        us = f'{t.microsecond:06d}'.rstrip('0')
        return (f'{t.year:04d}-{t.month:02d}-{t.day:02d}T{t.hour:02d}:{t.minute:02d}:{t.second:02d}'
                + (f'.{us}' if us else '') + tz)
    if isinstance(obj, Mapping):
        return {k: _order_canonical(v) for k, v in obj.items() if k != 'source'}
    if isinstance(obj, (list, tuple)):
        return [_order_canonical(v) for v in obj]
    return obj


def order_identity(record) -> str:
    """An order record's identity: ``fingerprint`` of ``_order_canonical(record)``, so Alpaca's two renderings of
    one order (nanoseconds with ``source`` null, microseconds rounded with ``source`` set) are one record and any other
    difference is a conflict. The activity walks keep the exact ``fingerprint``."""
    return fingerprint(_order_canonical(record))


def _record_fingerprint(kind: str, record) -> str:
    return order_identity(record) if kind == 'orders' else fingerprint(record)


def parse_body(body: bytes):
    """Parse recorded response bytes as strict JSON: UTF-8, numbers with a fraction or exponent as ``Decimal``,
    duplicate keys and NaN/Infinity refused. Raises ``CensusError`` with a fixed code (never the body's text). A number
    the decimal module cannot represent (an exponent beyond its range) is ``number_invalid`` under any ambient context:
    each one is built under the module's context, so the same bytes always parse, or fail, the same way. Integers are
    ``int``, built in chunks so the process-wide ``sys.set_int_max_str_digits`` never decides them (#416 item 2); one
    longer than 4300 digits (CPython's default limit, fixed here) is ``number_invalid`` in every process."""
    if not isinstance(body, (bytes, bytearray)):
        raise CensusError('body_not_bytes')
    try:
        text = bytes(body).decode('utf-8')
    except UnicodeDecodeError:
        text = None
    if text is None:
        raise CensusError('encoding_invalid')
    failure = None

    def pairs(items):
        seen = {}
        for key, value in items:
            if key in seen:
                raise CensusError('duplicate_key')
            seen[key] = value
        return seen

    def constant(_name):
        raise CensusError('nonfinite_number')

    def number(text):
        value = _exact(text)
        if value is None:
            raise CensusError('number_invalid')  # never NaN, never a raw decimal exception
        return value

    def integer(text):
        if len(text.lstrip('-')) > _INT_DIGITS:
            raise CensusError('number_invalid')
        return _int_from_text(text)

    try:
        parsed = json.loads(text, parse_float=number, parse_int=integer, parse_constant=constant,
                            object_pairs_hook=pairs)
    except CensusError as e:
        failure = e.code
    except ValueError:
        failure = 'json_invalid'
    if failure:
        raise CensusError(failure)
    return parsed


def _parse_ns(ts) -> int | None:
    if not isinstance(ts, str):
        return None
    m = _TS.fullmatch(ts)
    if not m:
        return None
    y, mo, d, h, mi, s, frac, tz = m.groups()
    try:
        base = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=timezone.utc)
    except ValueError:
        return None
    delta = base - _EPOCH
    secs = delta.days * 86_400 + delta.seconds
    if tz != 'Z':
        sign = 1 if tz[0] == '+' else -1
        hours, minutes = int(tz[1:3]), int(tz[4:6])
        if hours > 23 or minutes > 59:
            return None
        secs -= sign * (hours * 3600 + minutes * 60)
    return secs * _NS + int((frac or '').ljust(9, '0') or 0)


def _ns(ts) -> int:
    value = _parse_ns(ts)
    if value is None:
        raise CensusError('time_invalid')
    return value


def _iso(ns: int) -> str:
    secs, frac = divmod(ns, _NS)
    text = (_EPOCH + timedelta(seconds=secs)).strftime('%Y-%m-%dT%H:%M:%S')
    if frac:
        text += '.' + f'{frac:09d}'.rstrip('0')
    return text + 'Z'


def _dur_ns(value, code: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, timedelta) or value < timedelta(0):
        raise CensusError(code)
    return (value.days * 86_400 + value.seconds) * _NS + value.microseconds * 1000


def _hex64(value) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def _uint(text) -> int | None:
    return int(text) if isinstance(text, str) and text.isascii() and text.isdigit() else None


def _pstr(value) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return _str(value)


def _status(reasons: Iterable[str]) -> str:
    reasons = set(reasons)
    if reasons & _CONFLICT_REASONS:
        return 'conflict'
    if reasons - _UNKNOWN_REASONS:
        return 'incomplete'
    if reasons:
        return 'unknown'
    return 'complete'


# --------------------------------------------------------------------------------------------------------------
# L0: receipts and the acquisition manifest (v0 §3)


def receipt(endpoint: str, params: Mapping, requested_at: str, status: int, body_bytes: bytes, *,
            id_key: str = 'id') -> dict:
    """One request's receipt: endpoint path, full params, request time, HTTP status, the SHA-256 of the exact
    response bytes, their size, the row count and the first/last row id (for a JSON array body).

    The body itself is not in the receipt; the caller stores it content-addressed under ``sha256``. ``parse`` is
    ``list``, ``object``, ``other`` or ``invalid`` (bytes that are not strict JSON still get a receipt)."""
    if not isinstance(endpoint, str) or not endpoint.startswith('/') or '?' in endpoint or '://' in endpoint:
        raise CensusError('endpoint_invalid')
    if not isinstance(params, Mapping) or not all(isinstance(k, str) for k in params):
        raise CensusError('params_invalid')
    clean = {}
    for key, value in params.items():
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise CensusError('params_invalid')
        clean[key] = value
    _ns(requested_at)
    if isinstance(status, bool) or not isinstance(status, int):
        raise CensusError('status_invalid')
    if not isinstance(body_bytes, (bytes, bytearray)):
        raise CensusError('body_not_bytes')
    body = bytes(body_bytes)
    out = {'endpoint': endpoint, 'params': dict(sorted(clean.items())), 'requested_at': requested_at,
           'status': status, 'sha256': hashlib.sha256(body).hexdigest(), 'size': len(body),
           'parse': 'invalid', 'row_count': None, 'first_id': None, 'last_id': None}
    try:
        parsed = parse_body(body)
    except CensusError:
        return out
    if isinstance(parsed, list):
        out['parse'] = 'list'
        out['row_count'] = len(parsed)
        if parsed:
            first, last = parsed[0], parsed[-1]
            out['first_id'] = first.get(id_key) if isinstance(first, Mapping) and isinstance(
                first.get(id_key), str) else None
            out['last_id'] = last.get(id_key) if isinstance(last, Mapping) and isinstance(
                last.get(id_key), str) else None
    else:
        out['parse'] = 'object' if isinstance(parsed, Mapping) else 'other'
    return out


def page_from_receipt(rec: Mapping, body_bytes: bytes) -> dict:
    """A walk page from a receipt and its stored bytes, after checking the bytes match the receipt's SHA-256.

    The page carries ``sha256`` and ``status``, which is what makes a walk ``receipt_bound``."""
    if not isinstance(rec, Mapping) or not isinstance(body_bytes, (bytes, bytearray)):
        raise CensusError('receipt_invalid')
    if hashlib.sha256(bytes(body_bytes)).hexdigest() != rec.get('sha256'):
        raise CensusError('receipt_mismatch')
    rows = parse_body(body_bytes)
    if not isinstance(rows, list):
        raise CensusError('page_not_list')
    return {'params': dict(rec.get('params') or {}), 'requested_at': rec.get('requested_at'),
            'status': rec.get('status'), 'sha256': rec.get('sha256'), 'rows': rows}


def manifest(receipts: Sequence[Mapping], *, cutoff: str | None = None) -> dict:
    """The acquisition manifest: every receipt in request order (never re-sorted), the fixed cutoff, and the
    SHA-256 of their canonical JSON."""
    if cutoff is not None:
        _ns(cutoff)
    rows = [dict(r) for r in receipts]
    body = {'cutoff': cutoff, 'receipts': rows}
    return {'cutoff': cutoff, 'count': len(rows), 'receipts': rows, 'sha256': fingerprint(body)}


def verify_manifest(m: Mapping) -> bool:
    """True when the manifest's hash and count match its receipts and cutoff."""
    try:
        rows = list(m['receipts'])
        return (m.get('count') == len(rows)
                and fingerprint({'cutoff': m.get('cutoff'), 'receipts': rows}) == m.get('sha256'))
    except (CensusError, KeyError, TypeError):
        return False


# --------------------------------------------------------------------------------------------------------------
# 4A: cursor walks, the order census and the time-only fallback


def _check_params(kind: str, direction: str, fixed: Mapping[str, str], allowed: frozenset,
                  limit_key: str) -> set[str]:
    reasons = set()
    if set(fixed) - allowed:
        reasons.add('time_filter_with_cursor' if kind == 'orders' and {'after', 'until'} & set(fixed)
                    else 'param_not_allowed')
    if fixed.get('direction') != direction:
        reasons.add('direction_invalid')
    limit = _uint(fixed.get(limit_key))
    if limit is None or not 0 < limit <= _MAX_LIMIT[kind]:
        reasons.add('limit_invalid')
    if kind == 'orders':
        if fixed.get('status') != 'all':
            reasons.add('status_filter')
        if fixed.get('nested', '').lower() != 'false':
            reasons.add('nested_invalid')
    else:
        after, until = _parse_ns(fixed.get('after')), _parse_ns(fixed.get('until'))
        if after is None or until is None or until <= after:
            reasons.add('interval_invalid')
    return reasons


def walk(pages: Sequence[Mapping], *, kind: str, direction: str, max_pages: int) -> dict:
    """Check one recorded cursor walk: ``kind`` is ``orders`` or ``activities``, ``direction`` ``asc`` or ``desc``.

    A page is ``{'params', 'requested_at', 'rows'}`` plus, from ``page_from_receipt``, ``status`` and ``sha256``.
    Orders advance ``after_order_id`` (asc) or ``before_order_id`` (desc) and must not carry ``after``/``until``;
    activities advance ``page_token`` inside a fixed ``after``/``until``. Every page's cursor must be the last id of
    the previous non-empty page (none on the first request), and every other parameter must stay the same.

    Termination (v1.1 §4A): a page shorter than the limit followed by one more cursor request that returns empty. A
    short page alone is not proof. Only the first ``max_pages`` pages count: a walk that has not terminated within them
    is ``unknown`` (``page_bound_exhausted``), never truncated-complete; one that stopped earlier without the terminal
    empty page is ``incomplete``. A cursor page that returns rows but no id the walk had not read is where the cursor
    stopped advancing (``cursor_fixed_point``, ``unknown``): the walk ends there and later pages are not read. The same id with two fingerprints (``order_identity`` for orders, ``fingerprint`` for activities) is a
    ``conflict`` (every variant kept, with its ``record_origin``); an exact repeat counts once. ``origins`` maps each payload fingerprint to its first reading:
    ``{'receipt_sha256', 'page', 'offset'}`` (the SHA-256 is ``None`` for a page without a receipt).
    Status: ``terminated``, ``incomplete``, ``unknown`` or ``conflict``."""
    if (kind, direction) not in _WALKS:
        raise CensusError('walk_kind_invalid')
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 2:
        raise CensusError('max_pages_invalid')
    cursor_key, limit_key, allowed = _WALKS[(kind, direction)]
    other_cursors = {spec[0] for key, spec in _WALKS.items() if key[0] == kind} - {cursor_key}
    pages = list(pages)
    reasons: set[str] = set()
    ids: list[str] = []
    records, fps, seen_at, variants, origins, payloads = {}, {}, {}, {}, {}, {}
    expected, fixed, limit, prev_len = None, None, None, None
    terminated, used, receipt_bound, times, duplicates = False, 0, True, [], 0
    for i, page in enumerate(pages[:max_pages]):
        used += 1
        params = page.get('params') if isinstance(page, Mapping) else None
        rows = page.get('rows') if isinstance(page, Mapping) else None
        if not isinstance(params, Mapping) or not isinstance(rows, list):
            reasons.add('page_invalid')
            receipt_bound = False
            break
        t = _parse_ns(page.get('requested_at'))
        if t is None:
            reasons.add('page_time_missing')
        else:
            times.append(t)
        status = page.get('status')
        if status is not None and status != 200:
            reasons.add('http_status')
        sha = page.get('sha256') if _hex64(page.get('sha256')) else None
        if not (status == 200 and sha):
            receipt_bound = False
        norm = {k: _pstr(v) for k, v in params.items()}
        cursor = norm.pop(cursor_key, None)
        if other_cursors & set(norm):
            reasons.add('wrong_cursor')
        if cursor != expected:
            reasons.add('cursor_chain_broken')
        if fixed is None:
            fixed = norm
            reasons |= _check_params(kind, direction, {k: v for k, v in norm.items() if k not in other_cursors},
                                     allowed, limit_key)
            limit = _uint(fixed.get(limit_key))
        elif norm != fixed:
            reasons.add('params_changed')
        added = 0
        for offset, row in enumerate(rows):
            rid = row.get('id') if isinstance(row, Mapping) else None
            if not isinstance(rid, str) or not rid:
                reasons.add('row_without_id')
                continue
            try:
                fp = _record_fingerprint(kind, row)
            except CensusError:
                reasons.add('payload_invalid')
                continue
            origins.setdefault(fp, {'receipt_sha256': sha, 'page': i, 'offset': offset})
            payloads.setdefault(fp, row)
            if rid not in fps:
                added += 1
            if rid in fps:
                if fps[rid] == fp:
                    duplicates += 1
                else:
                    known = variants.setdefault(rid, [fps[rid]])
                    if fp not in known:
                        known.append(fp)
                    reasons.add('fingerprint_conflict')
                continue
            fps[rid], records[rid], seen_at[rid] = fp, row, t
            ids.append(rid)
        if rows and cursor is not None and not added and 'row_without_id' not in reasons:
            reasons.add('cursor_fixed_point')   # the same rows again: the cursor stopped advancing here
            break
        if rows:
            last = rows[-1]
            expected = last.get('id') if isinstance(last, Mapping) and isinstance(last.get('id'), str) else object()
        if not rows and prev_len is not None and limit is not None and prev_len < limit:
            terminated = True
            if any(isinstance(p, Mapping) and p.get('rows') for p in pages[i + 1:]):
                reasons.add('rows_after_terminal')
            break
        prev_len = len(rows)
    if not terminated and not reasons:
        reasons.add('page_bound_exhausted' if len(pages) >= max_pages else 'no_terminal_page')
    status = 'terminated' if terminated and not reasons else _status(reasons)
    return {'kind': kind, 'direction': direction, 'status': status, 'reasons': sorted(reasons), 'pages': used,
            'ids': ids, 'records': records, 'fingerprints': fps, 'duplicates': duplicates,
            'conflicts': {rid: [{'fingerprint': fp, 'record': payloads[fp], 'record_origin': origins[fp]}
                                for fp in vs] for rid, vs in sorted(variants.items())},
            'origins': origins,
            'seen_at': {rid: (_iso(t) if t is not None else None) for rid, t in seen_at.items()},
            'params': fixed, 'receipt_bound': receipt_bound and used > 0,
            'first_requested_at': _iso(min(times)) if times and len(times) == used else None}


def _both_walks(asc_pages, desc_pages, *, kind: str, max_pages: int, time_keys: tuple[str, ...]) -> dict:
    asc = walk(asc_pages, kind=kind, direction='asc', max_pages=max_pages)
    desc = walk(desc_pages, kind=kind, direction='desc', max_pages=max_pages)
    reasons = set(asc['reasons']) | set(desc['reasons'])
    same_a = {k: v for k, v in (asc['params'] or {}).items() if k != 'direction'}
    same_d = {k: v for k, v in (desc['params'] or {}).items() if k != 'direction'}
    if same_a != same_d:
        reasons.add('direction_params_differ')
    origins: dict[str, dict] = {}  # fingerprint -> first reading, the ascending walk's first
    for w in (asc, desc):
        for fp, origin in w['origins'].items():
            origins.setdefault(fp, dict(origin, direction=w['direction']))
    conflicts: dict[str, dict[str, Mapping]] = {}  # rid -> fingerprint -> payload, in the order found
    for w in (asc, desc):
        for rid, vs in w['conflicts'].items():
            for v in vs:
                conflicts.setdefault(rid, {}).setdefault(v['fingerprint'], v['record'])
    if asc['status'] == 'terminated' and desc['status'] == 'terminated':
        if set(asc['ids']) != set(desc['ids']):
            reasons.add('direction_id_mismatch')
    for rid in sorted(set(asc['ids']) & set(desc['ids'])):
        if asc['fingerprints'][rid] != desc['fingerprints'][rid]:
            known = conflicts.setdefault(rid, {})
            for w in (asc, desc):
                known.setdefault(w['fingerprints'][rid], w['records'][rid])
            reasons.add('direction_fingerprint_conflict')
    records = {}
    for rid in sorted(set(asc['records']) | set(desc['records'])):
        if rid not in conflicts:
            records[rid] = asc['records'].get(rid, desc['records'].get(rid))
    seen: dict[str, str | None] = {}
    for w in (asc, desc):
        for rid, t in w['seen_at'].items():
            current = seen.get(rid)
            if t is not None and (current is None or _ns(t) < _ns(current)):
                seen[rid] = t
            else:
                seen.setdefault(rid, None)
    firsts = [w['first_requested_at'] for w in (asc, desc)]
    first_requested = min(firsts, key=_ns) if all(firsts) else None

    def when(rid):
        rec = asc['records'].get(rid, desc['records'].get(rid))
        return next((rec.get(k) for k in time_keys if isinstance(rec, Mapping) and rec.get(k) is not None), None)

    # v1 §4C: retention is undocumented, so the earliest record each walk reached is an observed fact, not a bound.
    earliest = None
    if asc['ids'] or desc['ids']:
        first, last = (asc['ids'] or [None])[0], (desc['ids'] or [None])[-1]
        earliest = {'ascending_first_id': first, 'ascending_first_time': when(first) if first else None,
                    'descending_last_id': last, 'descending_last_time': when(last) if last else None,
                    'agree': first == last, 'observed_at': first_requested, 'retention': 'unknown'}
    return {'status': _status(reasons), 'reasons': sorted(reasons), 'proof': 'consistency_only',
            'ids': sorted(records) + sorted(conflicts), 'records': records,
            'conflicts': {rid: [{'fingerprint': fp, 'record': rec, 'record_origin': origins.get(fp)}
                                for fp, rec in vs.items()] for rid, vs in sorted(conflicts.items())},
            'origins': origins, 'earliest_reachable': earliest,
            'seen_at': dict(sorted(seen.items())), 'receipt_bound': asc['receipt_bound'] and desc['receipt_bound'],
            'first_requested_at': first_requested, 'params': asc['params'],
            'walks': {w['direction']: {'status': w['status'], 'reasons': w['reasons'], 'pages': w['pages'],
                                       'rows': len(w['ids']), 'duplicates': w['duplicates']} for w in (asc, desc)}}


def _snap(order: Mapping, t_req: str | None) -> dict:
    status = order.get('status')
    return {'t_req': t_req, 'status': status, 'filled_qty': to_decimal(order.get('filled_qty')),
            'lifecycle': 'terminal' if status in TERMINAL_ORDER_STATUSES else 'open_at_snapshot',
            'client_order_id': order.get('client_order_id'), 'submitted_at': order.get('submitted_at')}


def order_census(asc_pages: Sequence[Mapping], desc_pages: Sequence[Mapping], *, max_pages: int,
                 window_start: str, window_end: str, local_cids: Iterable[str] | None,
                 lifetime: timedelta | None = None, local_cids_empty_reason: str | None = None,
                 time_pages: Sequence[Mapping] | None = None) -> dict:
    """The order census (v1.1 §4A): an ascending ``after_order_id`` walk and an independent descending
    ``before_order_id`` walk (``status=all``, ``nested=false``, ``limit`` up to 500, no time filters), compared by id
    set and payload fingerprint.

    ``complete`` means both walks terminated and agree. That is **consistency evidence only** (``proof``): both walks
    can omit the same record. The independent check is the desk's own attempts, so the caller must state them:
    ``local_cids`` (required) are the cids of submissions that may have reached the broker, and each one absent from
    the broker orders makes the census ``incomplete`` (``local_attempt_missing``). ``jointly_missing_check`` says
    what the check rested on:

    * ``checked``: a non-empty ``local_cids``;
    * ``declared_empty``: an empty ``local_cids`` with ``local_cids_empty_reason``, the caller's statement of why the
      desk has no attempts (for example that its complete attempt log for the traversal is empty);
    * ``not_supplied``: ``None``, or an empty set with no reason. The detector is then vacuous, so the census is at
      best ``unknown`` (``local_attempts_not_supplied``), never ``complete``.

    ``selection`` applies ``[A - L, B)`` on ``submitted_at`` locally (``L`` = ``lifetime``, the declared maximum
    order lifetime; ``None`` when undocumented) and has its own ``status``: ``unknown`` without ``L``
    (``lookback_unknown``, and only ``[A, B)`` is selected); ``incomplete`` when an order's ``submitted_at`` is
    unreadable (``order_unplaced``); ``conflict`` when a conflicted order may fall in it (``order_conflict``, listed
    in ``conflicted``).

    ``snapshot`` labels each order's state with its actual request time ``t_req`` (the earliest page that returned
    it). ``/v2/orders`` returns current state, so a non-terminal order is ``open_at_snapshot``; an as-of-``B`` fact
    comes from fills, never from the order object. ``earliest_reachable`` records the first order
    each walk reached (retention ``unknown``); ``origins`` maps each payload fingerprint to its receipt and offset.

    ``time_pages``, when given, are the pages of the time-only fallback (``order_time_walk``: ``after``/``until``
    paging from the account's first order), read because an ID cursor stopped advancing (``cursor_fixed_point``) or a
    walk hit its page bound. The time walk is judged through its own ``until`` (the acquisition's ``B``, so whether it
    reaches the reconciliation's window end stays the caller's ``observed_through`` check) and reported under
    ``walks['time']``. Its records are merged in and compared by fingerprint with the ID walks' (a difference is
    ``time_walk_fingerprint_conflict``, a ``conflict``). Only a time walk that terminated with no boundary and no
    reason but the unknown lookback stands in for the ID walks' termination: it must then have returned every id
    the ID walks returned (else ``time_walk_id_mismatch``, ``incomplete``), and ``cursor_fixed_point``,
    ``page_bound_exhausted`` and ``no_terminal_page`` are dropped. Any other time walk changes nothing but the
    records and conflicts it adds; the proof stays ``consistency_only``."""
    a_ns, b_ns = _ns(window_start), _ns(window_end)
    if b_ns <= a_ns:
        raise CensusError('interval_invalid')
    l_ns = _dur_ns(lifetime, 'lifetime_invalid')
    if local_cids is not None and (isinstance(local_cids, (str, bytes, Mapping))
                                   or not isinstance(local_cids, Iterable)):
        raise CensusError('local_cids_invalid')
    cids = None if local_cids is None else list(local_cids)
    if cids is not None and not all(isinstance(c, str) and c for c in cids):
        raise CensusError('local_cids_invalid')
    if local_cids_empty_reason is not None and (not isinstance(local_cids_empty_reason, str)
                                                or not local_cids_empty_reason.strip() or cids is None or cids):
        raise CensusError('local_cids_reason_invalid')  # a reason only accompanies an explicitly empty set
    out = _both_walks(asc_pages, desc_pages, kind='orders', max_pages=max_pages, time_keys=('submitted_at',))
    reasons = set(out['reasons'])
    if time_pages:
        reasons = _merge_time_walk(out, reasons, list(time_pages), max_pages=max_pages, a_ns=a_ns, b_ns=b_ns,
                                   lifetime=lifetime)
    if cids:
        check = 'checked'
    elif cids is not None and local_cids_empty_reason is not None:
        check = 'declared_empty'
    else:
        check = 'not_supplied'
        reasons.add('local_attempts_not_supplied')
    broker_cids = {r.get('client_order_id') for r in out['records'].values()}
    broker_cids |= {v['record'].get('client_order_id') for vs in out['conflicts'].values() for v in vs}
    missing = sorted(set(cids or ()) - broker_cids)
    if missing:
        reasons.add('local_attempt_missing')
    start = a_ns - l_ns if l_ns is not None else a_ns
    selected, unplaced = [], []
    for rid, rec in out['records'].items():
        t = _parse_ns(rec.get('submitted_at'))
        if t is None:
            unplaced.append(rid)
        elif start <= t < b_ns:
            selected.append(rid)
    conflicted = []
    for rid, variants in out['conflicts'].items():
        times = [_parse_ns(v['record'].get('submitted_at')) if isinstance(v.get('record'), Mapping) else None
                 for v in variants]
        if any(t is None or start <= t < b_ns for t in times):
            conflicted.append(rid)
    sel_reasons = set()
    if l_ns is None:
        sel_reasons.add('lookback_unknown')
    if unplaced:
        sel_reasons.add('order_unplaced')
    if conflicted:
        sel_reasons.add('order_conflict')
    sel_status = ('conflict' if conflicted else 'incomplete' if unplaced else 'unknown' if l_ns is None
                  else 'complete')
    out.update(status=_status(reasons), reasons=sorted(reasons), missing_local_cids=missing,
               jointly_missing_check=check, local_cids_empty_reason=local_cids_empty_reason,
               snapshot={rid: _snap(rec, out['seen_at'].get(rid)) for rid, rec in out['records'].items()},
               selection={'status': sel_status, 'reasons': sorted(sel_reasons), 'start': _iso(start),
                          'end': _iso(b_ns), 'lookback': 'declared' if l_ns is not None else 'unknown',
                          'ids': sorted(selected), 'unplaced': sorted(unplaced), 'conflicted': sorted(conflicted)})
    return out


_ID_WALK_TERMINATION = frozenset({'cursor_fixed_point', 'page_bound_exhausted', 'no_terminal_page'})


def _merge_time_walk(out: dict, reasons: set, time_pages: list, *, max_pages: int, a_ns: int, b_ns: int,
                     lifetime) -> set:
    """Fold the time-only walk into an order census (``order_census``, ``time_pages``). Mutates ``out``; returns the
    census reasons."""
    first = time_pages[0].get('params') if isinstance(time_pages[0], Mapping) else None
    until = _parse_ns(first.get('until')) if isinstance(first, Mapping) else None
    end_ns = until if until is not None and a_ns < until < b_ns else b_ns
    tw = order_time_walk(time_pages, max_pages=max_pages, window_start=_iso(a_ns), window_end=_iso(end_ns),
                         lifetime=lifetime)
    reasons = set(reasons)
    conflicts = {rid: {v['fingerprint']: v['record'] for v in vs} for rid, vs in out['conflicts'].items()}
    for fp, origin in tw['origins'].items():
        out['origins'].setdefault(fp, dict(origin, direction='time'))
    for rid, vs in tw['conflicts'].items():
        for v in vs:
            conflicts.setdefault(rid, {}).setdefault(v['fingerprint'], v['record'])
    for rid, rec in tw['records'].items():
        fp = order_identity(rec)
        known = out['records'].get(rid)
        if known is None and rid not in conflicts:
            out['records'][rid] = rec
            out['seen_at'].setdefault(rid, None)
        elif known is not None and order_identity(known) != fp:
            conflicts.setdefault(rid, {}).setdefault(order_identity(known), known)
            conflicts[rid].setdefault(fp, rec)
            reasons.add('time_walk_fingerprint_conflict')
        elif known is None:
            conflicts[rid].setdefault(fp, rec)
    for rid in conflicts:
        out['records'].pop(rid, None)
    clean = tw['terminated'] and not tw['boundaries'] and set(tw['reasons']) <= {'lookback_unknown'}
    if clean:
        missing = set(out['ids']) - set(tw['ids'])
        if missing:
            reasons.add('time_walk_id_mismatch')
        else:
            reasons -= _ID_WALK_TERMINATION
    out['conflicts'] = {rid: [{'fingerprint': fp, 'record': rec, 'record_origin': out['origins'].get(fp)}
                              for fp, rec in vs.items()] for rid, vs in sorted(conflicts.items())}
    out['ids'] = sorted(out['records']) + sorted(conflicts)
    out['seen_at'] = dict(sorted(out['seen_at'].items()))
    out['receipt_bound'] = out['receipt_bound'] and all(
        isinstance(p, Mapping) and p.get('status') == 200 and _hex64(p.get('sha256')) for p in time_pages)
    out['walks']['time'] = {'status': tw['status'], 'reasons': tw['reasons'], 'pages': tw['pages'],
                            'rows': len(tw['ids']), 'terminated': tw['terminated'], 'boundaries': tw['boundaries'],
                            'stood_in': clean and 'time_walk_id_mismatch' not in reasons}
    return reasons


_TIME_WALK_PARAMS = frozenset({'status', 'nested', 'limit', 'direction', 'until'})  # plus the advancing `after`


def _time_walk_params(fixed: Mapping[str, str], b_ns: int) -> set[str]:
    reasons = set()
    if set(fixed) - _TIME_WALK_PARAMS:
        reasons.add('param_not_allowed')  # symbols, side, a cursor...: not a census of the account
    if fixed.get('status') != 'all':
        reasons.add('status_filter')
    if fixed.get('nested', '').lower() != 'false':
        reasons.add('nested_invalid')
    if fixed.get('direction') != 'asc':
        reasons.add('direction_invalid')  # the provider's default direction is not asc; it must be explicit
    limit = _uint(fixed.get('limit'))
    if limit is None or not 0 < limit <= ORDER_LIMIT:
        reasons.add('limit_invalid')
    until = _parse_ns(fixed.get('until'))
    if until is None or until < b_ns:
        reasons.add('until_invalid')  # exclusive: it must be at or after B for the selection [A - L, B)
    return reasons


def order_time_walk(pages: Sequence[Mapping], *, max_pages: int, window_start: str, window_end: str,
                    lifetime: timedelta | None = None) -> dict:
    """The time-only fallback (v1.1 §4A), for when a provider limitation forces ``after``/``until`` paging.

    Parameters are checked as for ``walk``: ``status=all``, ``nested=false``, an explicit ``direction=asc``,
    ``limit`` up to 500 and nothing else (no symbols or side filter); every parameter but the advancing ``after`` is
    fixed across pages, ``until`` included, and ``until`` (exclusive) is at or after ``B``. The first ``after``
    (exclusive) must be before ``A - L``, or absent (from the account's first order); without ``L`` the lookback is
    ``unknown``. A later page without ``after`` restarts the walk (``after_missing``).

    Every boundary after a full page (``len == limit``) is ``incomplete`` and is never resolved by repeating or
    advancing the interval: ``saturated_timestamp`` when the whole page shares one ``submitted_at``,
    ``tied_boundary`` when the next page repeats the last ``submitted_at``, and ``exclusive_advance`` when the next
    exclusive ``after`` starts at that time (records sharing it beyond the page would be skipped unseen). A repeated
    identical request is ``repeated_request``. Page-bound exhaustion is ``unknown``. A row that cannot be
    fingerprinted is ``payload_invalid``; the same id with two identities (``order_identity``) is a ``conflict``,
    every variant kept with its ``record_origin``.

    Termination (``terminal``): the empty page after a short one (``empty``), or, after a short page, an ``after``
    page that returns rows but no id the walk had not read (``no_new_rows``): Alpaca answers ``after=<the last row's
    submitted_at>`` with that row again (2026-10-24, rendered at microseconds where the plain page had nanoseconds,
    so advancing ``after`` to it only alternates the two renderings), and a short page followed by nothing new is the
    same evidence as a short page followed by an empty one. After a full page the repeat is a boundary, as above."""
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 2:
        raise CensusError('max_pages_invalid')
    a_ns, b_ns = _ns(window_start), _ns(window_end)
    if b_ns <= a_ns:
        raise CensusError('interval_invalid')
    l_ns = _dur_ns(lifetime, 'lifetime_invalid')
    pages = list(pages)
    reasons: set[str] = set()
    boundaries: list[dict] = []
    fps: dict[str, list[str]] = {}
    payloads, origins = {}, {}
    fixed, limit, prev_rows, prev_full, terminated, terminal, used = None, None, None, None, False, None, 0
    for i, page in enumerate(pages[:max_pages]):
        used += 1
        params = page.get('params') if isinstance(page, Mapping) else None
        rows = page.get('rows') if isinstance(page, Mapping) else None
        if not isinstance(params, Mapping) or not isinstance(rows, list):
            reasons.add('page_invalid')
            break
        status = page.get('status')
        if status is not None and status != 200:
            reasons.add('http_status')
        sha = page.get('sha256') if _hex64(page.get('sha256')) else None
        full = {k: _pstr(v) for k, v in params.items()}
        norm = {k: v for k, v in full.items() if k != 'after'}
        after_text = full.get('after')
        after = _parse_ns(after_text)
        if after_text is not None and after is None:
            reasons.add('after_invalid')
        if fixed is None:
            fixed = norm
            reasons |= _time_walk_params(fixed, b_ns)
            limit = _uint(fixed.get('limit'))
            if l_ns is None:
                reasons.add('lookback_unknown')
            elif after_text is not None and (after is None or after >= a_ns - l_ns):
                reasons.add('lookback_not_covered')
        else:
            if norm != fixed:
                reasons.add('params_changed')
            if after_text is None:
                reasons.add('after_missing')
        if prev_full is not None and full == prev_full:
            boundaries.append({'page': i, 'reason': 'repeated_request'})
        added = 0
        for offset, row in enumerate(rows):
            rid = row.get('id') if isinstance(row, Mapping) else None
            if not isinstance(rid, str) or not rid:
                reasons.add('row_without_id')
                continue
            try:
                fp = order_identity(row)
            except CensusError:
                reasons.add('payload_invalid')
                continue
            payloads.setdefault(fp, row)
            origins.setdefault(fp, {'receipt_sha256': sha, 'page': i, 'offset': offset})
            known = fps.setdefault(rid, [])
            if not known:
                added += 1
            if fp not in known:
                known.append(fp)
            if len(known) > 1:
                reasons.add('fingerprint_conflict')
        if prev_rows and limit is not None and len(prev_rows) >= limit:
            tail = prev_rows[-1]
            last = _parse_ns(tail.get('submitted_at')) if isinstance(tail, Mapping) else None
            if last is not None and any(_parse_ns(r.get('submitted_at')) == last for r in rows
                                        if isinstance(r, Mapping)):
                boundaries.append({'page': i - 1, 'reason': 'tied_boundary'})
            elif after is None or last is None or after >= last:
                boundaries.append({'page': i - 1, 'reason': 'exclusive_advance'})
        if limit is not None and len(rows) >= limit and rows:
            stamps = {_parse_ns(r.get('submitted_at')) if isinstance(r, Mapping) else None for r in rows}
            if len(stamps) == 1:
                boundaries.append({'page': i, 'reason': 'saturated_timestamp'})
        short_before = prev_rows is not None and limit is not None and len(prev_rows) < limit
        if not rows and short_before:
            terminated, terminal = True, 'empty'
            break
        if rows and short_before and after is not None and not added and 'row_without_id' not in reasons:
            terminated, terminal = True, 'no_new_rows'   # the provider re-serves the boundary row: nothing after it
            break
        prev_rows, prev_full = rows, full
    if boundaries:
        reasons.add('boundary_incomplete')
    if not terminated and not reasons:
        reasons.add('page_bound_exhausted' if len(pages) >= max_pages else 'no_terminal_page')
    status = 'terminated' if terminated and not reasons else _status(reasons)
    return {'mode': 'time_only', 'status': status, 'reasons': sorted(reasons), 'pages': used, 'terminated': terminated,
            'terminal': terminal,
            'boundaries': sorted(boundaries, key=lambda b: (b['page'], b['reason'])), 'ids': sorted(fps),
            'records': {rid: payloads[v[0]] for rid, v in sorted(fps.items()) if len(v) == 1},
            'conflicts': {rid: [{'fingerprint': fp, 'record': payloads[fp], 'record_origin': origins[fp]}
                                for fp in v] for rid, v in sorted(fps.items()) if len(v) > 1},
            'origins': origins, 'params': fixed, 'lookback': 'declared' if l_ns is not None else 'unknown'}


# --------------------------------------------------------------------------------------------------------------
# 4C: posting enumeration and coverage


def enumerate_activities(asc_pages: Sequence[Mapping], desc_pages: Sequence[Mapping], *, max_pages: int) -> dict:
    """Creation-time (posting-time) enumeration of all activities in a fixed ``(after, until)`` posting interval:
    an ascending and a descending ``page_token`` walk, compared by id set and fingerprint (v0 §4, v1 §4C).

    It proves enumeration of postings only, never event coverage or finality. ``observed_through`` is the earlier of
    ``until`` and the first page's request time: a posting made after the walk began may be missing.
    ``earliest_reachable`` records the first posting each walk reached inside the queried interval (``query_after``),
    an observed fact only: retention is ``unknown`` (v1 §4C). ``origins`` maps each payload fingerprint to its receipt
    SHA-256, page and row offset."""
    out = _both_walks(asc_pages, desc_pages, kind='activities', max_pages=max_pages,
                      time_keys=('transaction_time', 'date'))
    params = out['params'] or {}
    after, until = _parse_ns(params.get('after')), _parse_ns(params.get('until'))
    first = _parse_ns(out['first_requested_at'])
    through = min(until, first) if until is not None and first is not None else None
    if out['earliest_reachable'] is not None:
        out['earliest_reachable']['query_after'] = _iso(after) if after is not None else None
    out.update(after=_iso(after) if after is not None else None, until=_iso(until) if until is not None else None,
               observed_through=_iso(through) if through is not None else None)
    return out


def _coverage(enumeration: Mapping, start: str, end: str) -> str:
    """One enumeration's own coverage of postings in ``[start, end)``, before cross-acquisition conflicts."""
    s_ns, e_ns = _ns(start), _ns(end)
    status = enumeration.get('status') if isinstance(enumeration, Mapping) else None
    if status != 'complete':
        return status if status in ('incomplete', 'unknown', 'conflict') else 'unknown'
    after, through = _parse_ns(enumeration.get('after')), _parse_ns(enumeration.get('observed_through'))
    if after is None or through is None or not (after < s_ns and through >= e_ns):
        return 'unknown'
    return 'complete'


def _check_conflicts(conflicts) -> None:
    if conflicts is not None and not isinstance(conflicts, Mapping):
        raise CensusError('conflicts_invalid')


def activity_coverage(enumeration: Mapping, start: str, end: str, *, conflicts: Mapping | None) -> str:
    """Whether a posting enumeration covers postings in ``[start, end)``: ``complete`` only when it is complete, its
    exclusive ``after`` is before ``start``, it observed through ``end``, and ``conflicts`` is an empty mapping; its
    own status when that is not ``complete``; otherwise ``unknown``.

    ``conflicts`` (required) is the identity conflicts across every acquisition (id -> payloads), ``{}``
    when there are none; ``None`` means not supplied, and coverage is then ``unknown``. Any open identity conflict
    makes coverage ``unknown`` (v1.1 fixture 16: the coverage reverts to unknown): which payload is the posting is
    not known, and a posting time is not a field of the record, so no conflict can be ruled out of the interval."""
    _check_conflicts(conflicts)
    status = _coverage(enumeration, start, end)
    if status == 'complete' and (conflicts is None or conflicts):
        return 'unknown'
    return status
