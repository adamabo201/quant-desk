"""In-app notifications: order and system events normalized into the frozen contract ``notify-1`` (#490).

A pure library: it reads existing files and cached state and writes only its own store. It places, sizes and cancels
nothing and never calls a broker, a venue or the network. The scheduler's ``notifications`` job (every minute, the
store's only writer) calls ``refresh`` with a copy of ``JOBS``; ``GET /api/notifications`` (dashboard login) calls
``query``.

Contract ``notify-1`` (the field set is frozen)
    ``query`` returns ``{contract, generated_at, items, next_cursor, sources, coverage}``. ``items``: events, newest
    first by ``observed_at`` then ``id``, at most ``limit`` (1..200, default 50). ``next_cursor``: opaque token for the
    next, older page, or null. ``sources``: every source with its status (``ok``, ``stale``, ``error``,
    ``unavailable``), ``as_of`` and an ``error_code`` from a fixed vocabulary. ``coverage``: ``{since, truncated}``.
    Every event carries exactly ``EVENT_FIELDS``. A source's status is whether the source itself could be read, never
    the health of the venue or job it describes. ``category`` (additive): ``all`` (default) the ``orders`` and
    ``system`` events only, as frozen; ``positions`` the position incidents (``POSITION_TYPES``); ``any`` all.

Semantics
    * **A submission is not a fill.** Activity ``kind='trade'`` lines give ``order_submitted``. A ``fill`` needs a venue
      fill id; each partial is its own event with its own ``qty`` and recorded price (never an estimate). ``filled_qty``
      is set only from a broker order record, never summed. Order events carry the requested ``qty``.

    * **Uncertain is not a confirmation.** A timeout, 5xx, statusless error or duplicate client id is
      ``order_uncertain``; only 4xx evidence or an exchange refusal (``PERPS_REFUSALS``) is ``order_rejected``;
      ``order_failed`` is confirmed not placed or expired. Only a broker's terminal status gives ``cancel_confirmed``.

    * **Kills and stops say what the source proves**: a kill's flatten is pending, never a completed sale.

    * **Incidents** (``Incidents``) group repeated failures; only a fresh, confirmed recovery resolves; an unreadable
      input changes nothing. Job, venue and source incidents open after ``PERSIST_AFTER`` failures or ``PERSIST_AGE``;
      kill, fence and reconciliation incidents open at once.

    * **Position incidents** (``_Run.positions``, ``_Run.plan``): ``stop_near``, ``stop_through``, ``kill_near``,
      ``plan_change_held``, ``stale_market_order``, ``target_unfilled``, from ``lab.trading.live.status`` and
      ``lab.trading.live.preview`` in the JOBS copy only. Edge-triggered (one event when first seen, resolved silently when a
      newer read no longer shows it); a part whose input is unreadable judges and resolves nothing. Each condition's
      rule is in its ``_Run`` method. ``position_alerts`` feeds ops/jobs/alerts.py's ``position`` class.

    * **Coverage.** A missing file is ``unavailable`` (``error_code: 'missing'``), never an empty list; sources without
      a structured record are ``unavailable`` (``UNSTRUCTURED``). Simulated and shadow rows are never normalized.
      ``coverage.truncated`` turns (and stays) true whenever history may be incomplete. Each source is read on its own:
      one that raises is ``error`` and the rest still refresh.

    * **Sanitized.** Messages are built from typed fields, swept for secrets and ids and cut to MESSAGE_MAX (280).
      Errors become their class only. ``order_ref`` is a salted, restart-stable pseudonym (``~`` + 12 hex), one per
      order. Account, order, client order and fill ids appear in no field. Known residue: a secret with none of the
      swept shapes is not recognised.

Sources (``SOURCES``; ``<live>`` is ``LAB_LIVE_DIR``)
    ``activity``                    activity.jsonl: submissions, perps outcomes, cancels, ``service_started``
    ``ledger:<account>``            ledger.sqlite ``fills`` (alpaca, kalshi) and <venue>_perps_fills.jsonl (okx, bybit)
    ``orders:alpaca-strategy``      fill_splits.jsonl: rejected / uncertain submissions, stop sells
    ``settlements:alpaca-strategy`` state.json ``fill_book.settled``: cancels, rejections, failures (baseline first)
    ``orders:kalshi-demo``          scanners.sqlite ``demo_orders``: order errors, exits, cancels
    ``protection``, ``kill``        state.json ``exits``, ``killed``, ``ai_ideas``: stops and kill latches
    ``kill:kalshi-demo``            scanners.sqlite ``stops``: latched scanner stops
    ``fence``, ``reconciliation``   restore-fence.json / .jsonl
    ``jobs``, ``venue:<account>``   the ``JOBS`` dict and its cached account reads (the desk's read, not an outage)
    ``positions:``, ``plan:alpaca-strategy``  ``JOBS['account']`` and ``JOBS['preview']``: the position incidents
    Every source that turns ``error`` also gets ``source_failing`` / ``source_recovered`` (``source:<id>``).

Store (``Store``; ``<live>/notifications`` unless ``store_dir`` is given)
    ``events.jsonl`` is append-only and rotates to ``events.1.jsonl`` before ``MAX_BYTES`` (bounded at 2 x).
    ``seen.txt`` (also rotated) keeps every appended id, so ids stay idempotent after rotation. ``state.json`` holds
    watermarks, statuses, incidents, resolutions and coverage (wrong-typed fields dropped, ``STATE_FIELDS``); ``salt``
    the pseudonym key (0600). ``observed_at`` is the save time in microseconds, strictly later than every earlier save,
    so a poll never misses a later save; ``occurred_at`` is the source's time. Ids are ``<source_id>:<source
    time>-<hash>``, so re-normalizing the same rows adds nothing.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import logging
import math
import os
import re
import sqlite3
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from lab.paths import DATA_LIVE
from lab.core.clock import now as utcnow

log = logging.getLogger(__name__)

CONTRACT = 'notify-1'
STORE_SCHEMA = 'notify-store/1'
ORDER_TYPES = ('order_submitted', 'order_uncertain', 'order_rejected', 'order_failed', 'cancel_requested',
               'cancel_confirmed', 'fill', 'protection_stopped')
SYSTEM_TYPES = ('job_failing', 'job_recovered', 'source_failing', 'source_recovered', 'venue_failing', 'venue_recovered',
                'kill_latched', 'fence_active', 'fence_cleared', 'reconciliation_blocked', 'reconciliation_cleared',
                'service_started')
# Position incidents: conditions on what the strategy account holds and plans, from the JOBS copy only.
POSITION_TYPES = ('stop_near', 'stop_through', 'kill_near', 'plan_change_held', 'stale_market_order', 'target_unfilled')
# The parts of a positions read (its checkpoint's ``unjudged``) that can hide the one critical position incident, a minute
# stop unfired for STOP_UNFIRED: the stops in force and a held coin's mark under one. A kill part (``kill_rules``,
# ``kill_est``, ``ai_kill``) cannot (#2214, #2342): a kill crossing is a heads-up, and ops/jobs/alerts.py's ``kill-rule``
# class reads the served kill and goes unknown on its own when it cannot be read.
STOP_PARTS = ('marks', 'stops')
CATEGORIES = ('orders', 'system', 'positions')
# Query ``category`` -> event categories. 'all' stays notify-1's orders and system events (notifications.js rejects a
# page with any other kind); 'positions' the position kinds; 'any' every category.
QUERY_CATEGORIES = {'orders': ('orders',), 'system': ('system',), 'all': ('orders', 'system'),
                    'positions': ('positions',), 'any': CATEGORIES}
SEVERITIES = ('info', 'actionable', 'critical')
EXECUTION_ENVS = ('paper', 'demo', 'simulated', 'shadow')
SERVICE_ENVS = ('production', 'staging', 'dev')
SOURCE_STATUSES = ('ok', 'stale', 'error', 'unavailable')
TIME_BASES = ('source', 'observed')
TABS = ('execution', 'system', 'desk', 'research')
SIDES = ('buy', 'sell')
EVENT_FIELDS = ('id', 'category', 'type', 'severity', 'occurred_at', 'observed_at', 'time_basis', 'source_id',
                'service_env', 'execution_env', 'account_key', 'venue', 'symbol', 'side', 'strategy', 'message',
                'order_ref', 'status', 'qty', 'filled_qty', 'incident_id', 'incident_state', 'target')
# Grades (#2214): 'critical' = only the owner can clear it (the UI's "Needs you"; ops/jobs/alerts.py's position issue);
# 'actionable' = the bot is handling it, worth a look ("Heads-up"); 'info' = record only. Every event is sent whatever
# its grade. A type's default is here; a branch raises it to 'critical' only where OWNER_ACTION names it, and the
# event writer refuses a 'critical' of any other type.
SEVERITY = {
    'order_submitted': 'info', 'order_uncertain': 'actionable', 'order_rejected': 'actionable',
    'order_failed': 'actionable', 'cancel_requested': 'info', 'cancel_confirmed': 'info', 'fill': 'info',
    'protection_stopped': 'actionable',
    'job_failing': 'actionable', 'job_recovered': 'info', 'source_failing': 'actionable', 'source_recovered': 'info',
    'venue_failing': 'actionable', 'venue_recovered': 'info', 'kill_latched': 'critical', 'fence_active': 'actionable',
    'fence_cleared': 'info', 'reconciliation_blocked': 'actionable', 'reconciliation_cleared': 'info',
    'service_started': 'info',
    'stop_near': 'actionable', 'stop_through': 'actionable', 'kill_near': 'actionable', 'plan_change_held': 'actionable',
    'stale_market_order': 'actionable', 'target_unfilled': 'actionable'}
OWNER_ACTION = {  # type -> when it is 'critical', and why only the owner clears it
    'kill_latched': 'always: the bot has stopped the sleeve or scanner, and only a person clears a latch',
    'fence_active': 'only with an unreadable marker: reconciliation cannot clear it, only the owner can',
    'stop_through': 'only a minute stop still through STOP_UNFIRED after its first sighting: it did not fire'}
RESOLVING = ('job_recovered', 'source_recovered', 'venue_recovered', 'fence_cleared', 'reconciliation_cleared')

LIMIT_DEFAULT, LIMIT_MAX = 50, 200
MESSAGE_MAX = 280
CURSOR_MAX = 512
MAX_BYTES = 4_000_000            # per events file; two files are kept, so at most 2 x MAX_BYTES of events
SEEN_MAX_BYTES = 2_000_000       # per seen-id file (about 50k ids); two kept: ids outlive their rotated events
BACKFILL_ROWS = 500              # rows a source contributes on its first read (older history is marked truncated)
BACKFILL_BYTES = 1_000_000       # bytes of an append-only log read on its first read
READ_MAX_BYTES = 4_000_000       # bytes of an append-only log read per refresh (the rest waits for the next one)
READ_MAX_ROWS = 5_000            # SQLite rows read per source per refresh
ACTIVITY_READ_MAX = 5_000        # new activity lines normalized per refresh (the rest waits for the next one)
ACTIVITY_LOOKBACK = timedelta(minutes=15)  # activity re-read behind its watermark (a clock step back); seen ids dedupe
KALSHI_LOOKBACK = timedelta(days=2)   # demo orders placed or closed this recently are re-read for status changes
SETTLED_CAP = 200                # lab.accounting.fill_nav keeps the newest 200 settlements in state.json fill_book.settled
TORN_WINDOW = 65_536             # bytes searched back for the last line end when a store file ends in a torn line
HOLD_UNCONFIRMED = timedelta(minutes=30)  # an Alpaca fill with a provisional 'other' tag waits this long for the
                                          # ledger's own lookup (its 5-minute job) before it is stored as it stands
STALE_AFTER = timedelta(minutes=15)   # a source not refreshed for this long is served ``stale``
PERSIST_AFTER = 2                # failed observations before a job, venue or source incident is notified
PERSIST_AGE = timedelta(minutes=15)   # ... or this long since its first failure, whichever comes first
RESOLVED_KEPT = 2_000            # recorded incident resolutions kept for the query's overlay
INCIDENT_LOG_MAX = 500
CRYPTO_FEE = 0.0025              # lab.accounting.ledger.CRYPTO_FEE: Alpaca's buy fee taken in coins (the ledger stores the net)
# Position incidents (``_Run.positions``, ``_Run.plan``).
STOP_NEAR = 0.01                 # a mark within 1% of a minute-checked stop is near it (terminal/service.py STOP_NEAR)
STOP_NEAR_CLEAR = 0.015          # ... and stays near until it is more than 1.5% away, so a mark at 1% does not flap
CLOSE_WINDOW = timedelta(minutes=60)  # a mark through a daily-close stop in the hour before 00:00 UTC is near the close
MINUTE_THROUGH_READS = 2         # account reads with a mark through a minute stop that has not fired before it is told
STOP_UNFIRED = timedelta(minutes=15)  # ... and still through this long after its first sighting: the stop did not fire
KILL_LEVELS = ((0.5, 'actionable'), (0.8, 'actionable'))  # shares of a sleeve's kill drawdown that are crossings; the
#                                  latch itself is the critical event (kill_latched)
KILL_EST_CLEAR = 0.05            # a kill_near on the estimate stays open until the estimate is 5 points of the kill under
#                                  its level (45%, 75%), so an estimate that moves every minute does not flap at the level
KILL_EST_HELD = 'held: its realized part since the NAV point not told yet'  # #747's null on the realized part alone
RULE_PRICE_AGE = timedelta(hours=2)  # a preview computed longer before the account read gives no rule price (its close)
NAMES_SHOWN = 5                  # coins a grouped close-stop message names before '+n more'
STALE_TRADE = timedelta(minutes=60)   # a planned market order on a coin with no Alpaca trade for longer is stale
UNFILLED_GRACE = timedelta(minutes=60)  # a sleeve's session's orders have had this long to fill before a gap counts
FIRED_KEPT = timedelta(days=3)   # how long a once-per-scope report is remembered

# account key -> (execution env, venue, label). A safe label, never an account id.
ACCOUNTS = {
    'alpaca:strategy': ('paper', 'alpaca', 'Alpaca paper (strategy account)'),
    'kalshi:demo': ('demo', 'kalshi', 'Kalshi demo'),
    'kalshi:demo-perps': ('demo', 'kalshi', 'Kalshi demo perps (retired, demo, not evidence)'),
    'okx:demo': ('demo', 'okx', 'OKX demo'),
    'bybit:demo': ('demo', 'bybit', 'Bybit demo'),
    'binance:testnet': ('demo', 'binance', 'Binance spot testnet'),
}
# activity ``data.venue`` -> account key. A line without one gets no account and no execution env (never inferred).
ACTIVITY_VENUES = {'alpaca': 'alpaca:strategy', 'kalshi_demo': 'kalshi:demo', 'kalshi_demo_perps': 'kalshi:demo-perps',
                   'okx_demo': 'okx:demo', 'bybit_demo': 'bybit:demo'}
PERPS_FILLS = {'okx': ('ledger:okx-demo', 'okx:demo'), 'bybit': ('ledger:bybit-demo', 'bybit:demo')}
VENUE_SOURCES = {'venue:alpaca-strategy': 'alpaca:strategy', 'venue:kalshi-demo': 'kalshi:demo',
                 'venue:okx-demo': 'okx:demo', 'venue:bybit-demo': 'bybit:demo', 'venue:binance-testnet': 'binance:testnet'}
VENUE_ACCOUNT_KEYS = {'okx_demo': 'venue:okx-demo', 'bybit_demo': 'venue:bybit-demo',
                      'binance_testnet': 'venue:binance-testnet'}
# Sources with no structured record: declared, never implied complete.
UNSTRUCTURED = {'ledger:kalshi-demo-perps': 'no_structured_source',   # retired; only flattened, no fill log with ids
                'orders:binance-testnet': 'no_order_path'}             # read-only account: nothing sends orders there
POSITIONS_SOURCE, PLAN_SOURCE = 'positions:alpaca-strategy', 'plan:alpaca-strategy'
AI_SLEEVE = 'ai-ideas'  # lab.trading.live.AI_SLEEVE: its kill reads the plan's ``ai_ideas`` record, not a model NAV
SOURCES = ('activity', 'ledger:alpaca-strategy', 'ledger:kalshi-demo', 'ledger:okx-demo', 'ledger:bybit-demo',
           'orders:alpaca-strategy', 'settlements:alpaca-strategy', 'orders:kalshi-demo', 'protection', 'kill',
           'kill:kalshi-demo', 'fence', 'reconciliation', 'jobs', *VENUE_SOURCES, POSITIONS_SOURCE, PLAN_SOURCE,
           *UNSTRUCTURED)
ERROR_CODES = ('missing', 'unreadable', 'schema', 'bad_shape', 'not_provided', 'not_configured', 'not_read_yet',
               'not_refreshed', 'no_structured_source', 'no_order_path')
TARGETS = {'orders': ('execution', 'orders'), 'fills': ('execution', 'fills'), 'stops': ('execution', 'stops'),
           'jobs': ('system', 'sources'), 'venues': ('system', 'venues'), 'fence': ('system', 'fence'),
           'kill': ('desk', 'alphas'), 'service': ('system', None), 'positions': ('desk', 'positions'),
           'plan': ('desk', 'plan')}

# The store's state.json fields and their types: a field of another type is dropped when the state is loaded.
STATE_FIELDS = {'created_at': str, 'checkpoints': dict, 'sources': dict, 'incidents': dict, 'incident_log': list,
                'resolved': list, 'order_index': dict, 'broker_index': dict, 'coverage': dict, 'refreshed_at': str,
                'service_env': str}

_LOCK = threading.RLock()


class BadRequest(ValueError):
    """A query parameter the endpoint should answer with 400: ``code`` is ``bad_cursor`` or ``bad_category``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------ times and numbers

def iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).isoformat(timespec='seconds') if t else None


def iso_us(t: datetime | None) -> str | None:
    """``observed_at`` and the store's ``created_at``: microseconds, fixed width, so string order is time order."""
    return t.astimezone(timezone.utc).isoformat(timespec='microseconds') if t else None


def when(v) -> datetime | None:
    """An aware UTC datetime from an ISO string (Z or offset; naive means UTC), epoch seconds or epoch milliseconds."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, datetime):
        t = v
    elif isinstance(v, (int, float)):
        if not math.isfinite(v) or v <= 0:
            return None
        try:
            t = datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(v, str) and v.strip():
        try:
            t = datetime.fromisoformat(v.strip().replace('Z', '+00:00'))
        except ValueError:
            return None
    else:
        return None
    try:
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None  # an offset time at the datetime bounds ('0001-01-01T00:00:00+01:00'): not a time (#515 S1)


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _stamp(t: datetime | None) -> str:
    return t.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ') if t else ''


def _hhmm(t: datetime | None, now: datetime) -> str:
    if t is None:
        return 'an unknown time'
    t = t.astimezone(timezone.utc)
    return t.strftime('%H:%M UTC') if t.date() == now.date() else t.strftime('%Y-%m-%d %H:%M UTC')


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def decimal_str(v, sig: int = 12) -> str | None:
    """A quantity as a plain decimal string ('0.1', '3', '0.00000001'), or None. Floats are read at ``sig``
    significant digits, so float noise (0.30000000000000004) does not leak into the contract."""
    x = _num(v)
    if x is None:
        return None
    try:
        d = Decimal(f'{x:.{sig}g}')
    except InvalidOperation:
        return None
    text = format(d.normalize(), 'f')
    return '0' if text in ('-0', '') else text


def _fmt(v, sig: int = 8) -> str:
    """A number for a message: at most ``sig`` significant digits, never scientific."""
    return decimal_str(v, sig) or '?'


def _verb(side: str | None) -> str:
    return {'buy': 'bought', 'sell': 'sold'}.get(side, 'filled')


# ------------------------------------------------------------------ sanitization

REDACTED = '[redacted]'
# Beyond replay.py's patterns: client order ids, API key ids, JWTs, long hex runs, opaque tokens (24+ letters and
# digits), ``name=value`` secrets and a URL's query string.
CLIENT_ID = re.compile(r'(?:lab|probe)-[A-Za-z0-9._:-]{4,}')  # no boundary: an id joined to a word is still one (#424)
# Broker API key ids (Alpaca's PK/AK/CK + capitals and digits, at least one digit), joined to anything (#424).
KEY_ID = re.compile(r'(?:PK|AK|CK)(?=[A-Z0-9]*\d)[A-Z0-9]{14,}')
JWT = re.compile(r'eyJ[A-Za-z0-9_-]{6,}(?:\.[A-Za-z0-9_-]{4,}){0,2}')  # a whole token, or its header alone
# A UUID cut short (its first 8 hex digits and at least one more group), e.g. by a symbol that stops at 24 characters.
UUID_HEAD = re.compile(r'(?i)(?<![0-9a-f])[0-9a-f]{8,}(?:-[0-9a-f]{4}){1,3}(?![0-9a-f])')
HEX_RUN = re.compile(r'(?<![0-9A-Fa-f])[0-9A-Fa-f]{16,}(?![0-9A-Fa-f])')
OPAQUE = re.compile(r'(?<![A-Za-z0-9_+/=])(?=[A-Za-z0-9_+/=]*\d)(?=[A-Za-z0-9_+/=]*[A-Za-z])[A-Za-z0-9_+/=]{24,}')
# A shorter key id (16+ characters mixing lowercase, capitals and digits), with its joined run. Desk names never mix all
# three.
MIXED_KEY = re.compile(r'(?<![A-Za-z0-9_+/=])(?=[A-Za-z0-9_+/=]*\d)(?=[A-Za-z0-9_+/=]*[a-z])(?=[A-Za-z0-9_+/=]*[A-Z])'
                       r'[A-Za-z0-9_+/=]{16,}')
# ``sk-`` API keys: a 20+ character body with a digit, so a sleeve name containing "risk-" or "desk-" is not one.
SK_KEY = re.compile(r'sk-(?=[A-Za-z0-9_-]{0,200}\d)[A-Za-z0-9_-]{20,}')
SECRET_ASSIGN = re.compile(r'(?i)(?:api[_-]?key|secret|token|password|passphrase|signature|authorization|cookie)'
                           r'\s*[:=]\s*[^\s,;)]+')
URL_QUERY = re.compile(r'(https?://[^\s?#]+)\?[^\s)]*')
SYMBOL = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/:-]{0,47}$')
STRATEGY = re.compile(r'^[a-z0-9][a-z0-9_+-]{0,63}$')
JOB_NAME = re.compile(r'^[a-z][a-z_]{0,31}$')
PSEUDONYM = re.compile(r'^~[0-9a-f]{12}$')
# An exception class: letters only (no digit run, so no glued id or key), at most 40 characters.
EXCEPTION_NAME = re.compile(r'\b([A-Z][A-Za-z]{0,30}(?:Error|Exception|Timeout|Blocked|Refused|Unknown|Failed))\b')
# ``<Type>: <message>`` with a letters-only CamelCase type (e.g. InsufficientFunds); digits or a single word are
# refused.
LEADING_TYPE = re.compile(r'^\s*(?:error:\s*)?([A-Z][a-z]+(?:[A-Z][a-z]+)+):')
HTTP_STATUS = re.compile(r'(?:HTTP(?: Error)?\s*|->\s*|status(?:_code)?[\s=:]+)([1-5]\d\d)\b')


def _replay():
    """terminal/replay.py: stdlib only, no side effect at import but its per-process salt, which is not used here."""
    try:
        from terminal import replay
    except ImportError:  # the service runs with terminal/ as sys.path[0]
        import replay
    return replay


def clean_text(text: str, secrets=None) -> str:
    """Remove secrets and identifiers from ``text``. Everything that looks like one becomes ``[redacted]``: ids are
    dropped, not pseudonymized, since a message never needs one."""
    rp = _replay()
    s = str(text)
    for secret in (rp.env_secrets() if secrets is None else secrets):
        if secret and secret in s:
            s = s.replace(secret, REDACTED)
    s = URL_QUERY.sub(r'\1?' + REDACTED, s)
    for pattern in (rp.PEM, rp.AUTH_VALUE, SECRET_ASSIGN):
        s = pattern.sub(REDACTED, s)
    # replay.EMAIL also matches local-part runs with no email (to stay linear): only the ``email`` group is replaced.
    s = rp.EMAIL.sub(lambda m: REDACTED if m.group('email') is not None else m.group(0), s)
    for pattern in (JWT, SK_KEY, rp.UUID, UUID_HEAD, rp.ALPACA_ACCOUNT, CLIENT_ID, KEY_ID, rp.LONG_DIGITS, HEX_RUN, OPAQUE,
                    MIXED_KEY):
        s = pattern.sub(REDACTED, s)
    return s


def clean_message(text: str, secrets=None) -> str:
    """A message for the contract: sanitized, whitespace collapsed, at most MESSAGE_MAX characters."""
    s = ' '.join(clean_text(text, secrets).split())
    return s if len(s) <= MESSAGE_MAX else s[:MESSAGE_MAX - 1].rstrip() + '…'


def safe_symbol(v, secrets=None) -> str | None:
    """A ticker-shaped symbol that survives sanitization unchanged, else None."""
    if not isinstance(v, str):
        return None
    s = v.strip()
    return s if SYMBOL.match(s) and clean_text(s, secrets) == s else None


def safe_strategy(v, secrets=None) -> str | None:
    """A sleeve, scanner or alpha id (lowercase, digits, ``_``, ``-``, ``+``) that survives sanitization, else None."""
    if not isinstance(v, str):
        return None
    s = v.strip()
    return s if STRATEGY.match(s) and re.search('[a-z]', s) and clean_text(s, secrets) == s else None


def error_class(text) -> str:
    """The class of an error, never its text: the first exception name in it (else ``timeout`` or ``error``), plus
    an HTTP status when one is given. Always matches ``[A-Za-z][A-Za-z0-9_]*( HTTP \\d{3})?``."""
    if not isinstance(text, str) or not text.strip():
        return 'error'
    m = EXCEPTION_NAME.search(text) or LEADING_TYPE.match(text)
    name = m.group(1)[:40] if m else 'timeout' if re.search(r'(?i)timed? ?out', text) else 'error'
    if clean_text(name) != name:
        name = 'error'  # never a class that the sweep would redact (an environment secret spelled as a word)
    status = HTTP_STATUS.search(text)
    return name + (f' HTTP {status.group(1)}' if status else '')


def http_status(text) -> int | None:
    """The HTTP status an error text gives (``HTTP Error 503``, ``-> 409:``, ``status 400``), or None."""
    m = HTTP_STATUS.search(text) if isinstance(text, str) else None
    return int(m.group(1)) if m else None


def _duplicate_id(text: str) -> bool:
    """A duplicate-client-id answer: the order reached the exchange on an earlier attempt (Kalshi._call,
    place_idempotent)."""
    low = text.lower()
    return http_status(text) == 409 or 'duplicate' in low or 'already exist' in low or 'must be unique' in low


def pseudonym(salt: bytes, value) -> str | None:
    """A salted, stable stand-in for an order or client order id: ``~`` and 12 hex digits. It cannot be reversed."""
    if value is None or value == '':
        return None
    return '~' + hmac.new(salt, str(value).encode(), hashlib.sha256).hexdigest()[:12]


def _h(*parts, n: int = 16) -> str:
    return hashlib.sha256('|'.join(str(p) for p in parts).encode()).hexdigest()[:n]


# ------------------------------------------------------------------ incidents (shared with #454's in-service alerts)

def _incident_record(key, rec) -> bool:
    """An incident record ``Incidents`` can use: its own key, a str id, a readable first and last time, int failures."""
    return (isinstance(rec, dict) and isinstance(key, str) and rec.get('key') == key and isinstance(rec.get('id'), str)
            and when(rec.get('first_at')) is not None and when(rec.get('last_at')) is not None
            and isinstance(rec.get('failures'), int) and not isinstance(rec.get('failures'), bool))


class Incidents:
    """Incident grouping over plain dicts; the caller persists it (``to_state``).

    ``observe(key, status, at, now)``: ``failing`` (``at``: the attempt's time, or None to date it when seen), ``ok``
    (``at``: the success's time) or ``unknown`` (nothing changes). A failure opens a *pending* incident; newer failures
    group under it; it is *notified* (``{'action': 'open'}``) at ``persist_after`` failures or ``persist_age``. An
    ``ok`` resolves only when fresh (``at`` newer than the last failure): ``{'action': 'resolve'}`` if notified,
    silently if a blip. Opens and resolves go to ``log`` (bounded), resolved ids to ``resolved``."""

    def __init__(self, records: dict | None = None, log: list | None = None, resolved: list | None = None):
        self.records = {k: dict(v) for k, v in (records or {}).items() if _incident_record(k, v)}
        self.log = [x for x in (log or []) if isinstance(x, dict)][-INCIDENT_LOG_MAX:]
        self.resolved = [x for x in (resolved or []) if isinstance(x, str)][-RESOLVED_KEPT:]

    @staticmethod
    def incident_id(key: str, first_at: datetime) -> str:
        return 'inc-' + _h(key, iso(first_at))

    def observe(self, key: str, status: str, at: datetime | None, now: datetime, *, detail: str | None = None,
                persist_after: int = PERSIST_AFTER, persist_age: timedelta = PERSIST_AGE) -> dict | None:
        if status == 'failing':
            at = at or now
            rec = self.records.get(key)
            if rec is None:
                rec = {'id': self.incident_id(key, at), 'key': key, 'first_at': iso(at), 'last_at': iso(at),
                       'failures': 1, 'notified': False, 'opened_at': None, 'detail': detail}
                self.records[key] = rec
            elif at > (when(rec.get('last_at')) or _EPOCH):
                rec.update(failures=int(rec.get('failures') or 0) + 1, last_at=iso(at), detail=detail or rec.get('detail'))
            first = when(rec.get('first_at')) or at
            if not rec.get('notified') and (rec['failures'] >= persist_after or now - first >= persist_age):
                rec.update(notified=True, opened_at=iso(now))
                self._log(rec, 'open', now)
                return {'action': 'open', 'incident': dict(rec)}
            return None
        if status == 'ok':
            rec = self.records.get(key)
            if rec is None or at is None or at <= (when(rec.get('last_at')) or _EPOCH):
                return None  # nothing open, or not a fresh confirmation (an older or undated success)
            del self.records[key]
            if not rec.get('notified'):
                self._log(rec, 'blip', now)
                return None
            self._log(rec, 'resolve', now)
            self.resolved = (self.resolved + [rec['id']])[-RESOLVED_KEPT:]
            return {'action': 'resolve', 'incident': rec, 'at': iso(at)}
        return None

    def open_keys(self, prefix: str = '') -> list[str]:
        return [k for k, r in self.records.items() if k.startswith(prefix) and r.get('notified')]

    def current(self, key: str) -> dict | None:
        rec = self.records.get(key)
        return dict(rec) if rec and rec.get('notified') else None

    def _log(self, rec: dict, action: str, now: datetime) -> None:
        self.log = (self.log + [{'id': rec['id'], 'key': rec['key'], 'action': action, 'at': iso(now),
                                 'failures': rec.get('failures')}])[-INCIDENT_LOG_MAX:]

    def to_state(self) -> dict:
        return {'incidents': self.records, 'incident_log': self.log, 'resolved': self.resolved}


# ------------------------------------------------------------------ the store

_FILE_CACHE: dict[str, tuple] = {}


def _stat_key(path: Path):
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


_STORED_ID = re.compile(rb'^\{"id":"([^"\\]{1,300})"')


def _parse_events(path: Path) -> tuple[list[dict], list[str | None]]:
    """The events in one store file (cached by file identity and size) and its bad lines: complete lines that are not an
    event, as the id each still shows (or None). A torn last line is not a bad line: the next refresh saves it again."""
    key = _stat_key(path)
    if key is None:
        return [], []
    hit = _FILE_CACHE.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    out, bad = [], []
    try:
        data = path.read_bytes()
    except OSError:
        return [], []
    lines = data.split(b'\n')
    for i, line in enumerate(lines):
        complete = i < len(lines) - 1
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except ValueError:
            e = None
        if isinstance(e, dict) and isinstance(e.get('id'), str) and isinstance(e.get('observed_at'), str):
            out.append(e)
        elif complete:
            m = _STORED_ID.match(line)
            bad.append(m.group(1).decode('utf-8', 'replace') if m else None)
    _FILE_CACHE[str(path)] = (key, (out, bad))
    return out, bad


def _parse_ids(path: Path) -> set[str]:
    key = _stat_key(path)
    if key is None:
        return set()
    hit = _FILE_CACHE.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    try:
        ids = {line.strip() for line in path.read_text(errors='replace').splitlines() if line.strip()}
    except OSError:
        return set()
    _FILE_CACHE[str(path)] = (key, ids)
    return ids


class Store:
    """The notification store in one directory (see the module doc). Writers hold ``_LOCK``, an in-process lock: one
    writer process (the scheduler). A second writer needs a file lock around ``refresh`` first (#515). Temporary files
    carry the process id."""

    def __init__(self, directory: Path | str):
        self.dir = Path(directory)
        self.events_path = self.dir / 'events.jsonl'
        self.rotated_path = self.dir / 'events.1.jsonl'
        self.seen_path = self.dir / 'seen.txt'
        self.seen_rotated = self.dir / 'seen.1.txt'
        self.state_path = self.dir / 'state.json'
        self.salt_path = self.dir / 'salt'
        self.lost = 0

    def load_state(self) -> dict | None:
        """The store's state, or None when there is none (an unreadable state counts as none: every source re-reads from
        its backfill point, and seen ids prevent duplicates). A field of the wrong type is dropped."""
        try:
            doc = json.loads(self.state_path.read_text())
        except (OSError, ValueError, RecursionError):
            return None
        if not (isinstance(doc, dict) and doc.get('schema') == STORE_SCHEMA):
            return None
        for field, kind in STATE_FIELDS.items():
            if field in doc and not isinstance(doc[field], kind):
                del doc[field]
        if isinstance(doc.get('checkpoints'), dict):
            doc['checkpoints'] = {k: v for k, v in doc['checkpoints'].items() if isinstance(v, dict)}
        if isinstance(doc.get('sources'), dict):
            doc['sources'] = {k: v for k, v in doc['sources'].items() if isinstance(v, dict)}
        if isinstance(doc.get('incidents'), dict):  # #515 N2: an incident record the core cannot use is dropped
            doc['incidents'] = {k: v for k, v in doc['incidents'].items() if _incident_record(k, v)}
        return doc

    def save_state(self, state: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f'state.json.{os.getpid()}.tmp'
        with open(tmp, 'w') as f:
            json.dump(state, f, separators=(',', ':'), sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state_path)

    def salt(self) -> bytes:
        """The pseudonym key: 32 random bytes, created once (mode 0600) and then read."""
        try:
            raw = self.salt_path.read_text().strip()
            if re.fullmatch(r'[0-9a-f]{64}', raw):
                return bytes.fromhex(raw)
        except OSError:
            pass
        self.dir.mkdir(parents=True, exist_ok=True)
        value = os.urandom(32).hex()
        tmp = self.dir / f'salt.{os.getpid()}.tmp'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(value)
        os.replace(tmp, self.salt_path)
        return bytes.fromhex(value)

    def events(self) -> list[dict]:
        """Every stored event (rotated file, then current), first copy of each id. Sets ``lost``: stored lines that no
        longer parse and whose event is not stored elsewhere, so ``query`` reports the history truncated."""
        out, seen, bad = [], set(), []
        for path in (self.rotated_path, self.events_path):
            events, broken = _parse_events(path)
            bad += broken
            for e in events:
                if e['id'] not in seen:
                    seen.add(e['id'])
                    out.append(e)
        self.lost = sum(1 for i in bad if i is None or i not in seen)
        return out

    def seen_ids(self) -> set[str]:
        ids = set()
        for path in (self.seen_rotated, self.seen_path):
            ids |= _parse_ids(path)
        for path in (self.rotated_path, self.events_path):
            ids |= {e['id'] for e in _parse_events(path)[0]}
        return ids

    @staticmethod
    def _append_bounded(path: Path, rotated: Path, lines: list[bytes], limit: int) -> bool:
        """Append ``lines``, rotating to ``rotated`` before the file would pass ``limit`` bytes. Returns True when a
        rotation dropped the previous rotated file (older content is gone)."""
        dropped = False
        size = path.stat().st_size if path.exists() else 0
        batch: list[bytes] = []
        pending = 0

        def flush():
            nonlocal size, pending
            if not batch:
                return
            with open(path, 'r+b' if size else 'a+b') as f:
                if size:  # a torn last line (a crash during a save) is cut off: its event was not recorded as seen,
                    f.seek(size - 1)  # so the refresh that saves now has normalized it again
                    if f.read(1) != b'\n':
                        start = max(0, size - TORN_WINDOW)
                        f.seek(start)
                        cut = f.read(size - start).rfind(b'\n')
                        if cut >= 0 or start == 0:
                            size = start + cut + 1
                            f.truncate(size)
                        else:  # no line end near the end: keep it, and never glue the next record onto it
                            f.seek(size)
                            f.write(b'\n')
                            size += 1
                    f.seek(size)
                blob = b''.join(batch)
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
                size += len(blob)
            batch.clear()
            pending = 0

        for line in lines:
            if size + pending + len(line) > limit and (size or pending):
                flush()
                dropped = dropped or rotated.exists()
                os.replace(path, rotated)
                size = 0
            batch.append(line)
            pending += len(line)
        flush()
        return dropped

    def last_observed(self) -> datetime | None:
        return max((t for t in (when(e.get('observed_at')) for e in self.events()) if t), default=None)

    def append(self, events: list[dict], clock=None) -> tuple[bool, str | None]:
        """Stamp and append new events (seen ids already removed), then their ids to the seen index.

        ``observed_at`` is ``clock()`` read here, under the writer's lock, after every source was read, and at least 1
        us after the newest stored ``observed_at``: strictly increasing even if the clock steps back, so a poll that saw
        up to P never misses a later save and no new event sorts below a cursor. One save shares one stamp. Returns
        ``(dropped, stamp)``: dropped is True when rotation removed stored events."""
        if not events:
            return False, None
        saved = (clock or utcnow)().astimezone(timezone.utc)
        last = self.last_observed()
        if last is not None and saved <= last:
            saved = last + timedelta(microseconds=1)
        stamp = iso_us(saved)
        for e in events:
            e['observed_at'] = stamp
        self.dir.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(e, separators=(',', ':'), ensure_ascii=False).encode() + b'\n' for e in events]
        dropped = self._append_bounded(self.events_path, self.rotated_path, lines, MAX_BYTES)
        self._append_bounded(self.seen_path, self.seen_rotated, [e['id'].encode() + b'\n' for e in events], SEEN_MAX_BYTES)
        return dropped, stamp


def default_live_dir() -> Path:
    """``LAB_LIVE_DIR`` as every lab module reads it (read at call time), else the repo's data/live."""
    return Path(os.environ.get('LAB_LIVE_DIR', DATA_LIVE))


def default_store_dir(live_dir: Path | None = None) -> Path:
    return Path(live_dir or default_live_dir()) / 'notifications'


# ------------------------------------------------------------------ reading the sources

def _ro(path: Path) -> sqlite3.Connection:
    """A read-only connection: nothing here can create, migrate or lock a writer out of a lab database."""
    con = sqlite3.connect(f'file:{urllib.parse.quote(str(path))}?mode=ro', uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _table(con, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _line_at(line: str) -> datetime | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return when(row.get('at')) if isinstance(row, dict) else None


def _activity_lines(path: Path, since: datetime | None, backfill: int) -> tuple[list[str], bool]:
    """Lines of activity.jsonl (trimmed by lab/core/activity.py to 5000) at or after ``since``, read from the end, including
    lines with no readable time (the caller counts them). A first read (``since`` None) takes the newest ``backfill``
    lines. Returns (lines, truncated)."""
    size = path.stat().st_size
    chunk = 262_144
    while True:
        with path.open('rb') as f:
            f.seek(max(0, size - chunk))
            data = f.read().decode('utf-8', 'replace')
        whole = chunk >= size
        lines = data.splitlines()
        if not whole:
            lines = lines[1:]  # the first line may be cut
        lines = [line for line in lines if line.strip()]
        if since is None:
            if len(lines) >= backfill or whole:
                return lines[-backfill:], len(lines) > backfill or not whole
        else:
            first = next((t for t in map(_line_at, lines) if t is not None), None)
            if whole or (first is not None and first < since):
                out, started = [], False
                for line in lines:
                    t = _line_at(line)
                    started = started or (t is not None and t >= since)
                    if (t is None and started) or (t is not None and t >= since):
                        out.append(line)
                return out, False
        chunk *= 4


def _jsonl_from(path: Path, cp: dict) -> tuple[list[tuple[str, dict]], dict, bool]:
    """New complete lines of an append-only JSONL log after checkpoint ``{ident, offset}``. A first read takes the last
    BACKFILL_BYTES (truncated when older lines exist); a replaced or shrunk file is re-read from the start. At most
    READ_MAX_BYTES per call. Returns (rows, checkpoint, truncated)."""
    st = path.stat()
    ident = [st.st_dev, st.st_ino]
    truncated = False
    if cp.get('ident') == ident and isinstance(cp.get('offset'), int) and 0 <= cp['offset'] <= st.st_size:
        offset, align = cp['offset'], False
    elif cp.get('ident') is not None:
        offset, align = 0, False
    else:
        offset = max(0, st.st_size - BACKFILL_BYTES)
        align, truncated = offset > 0, offset > 0
    with open(path, 'rb') as f:
        if align:
            f.seek(offset - 1)
            if f.read(1) != b'\n':
                f.readline()  # start at the next whole line
            offset = f.tell()
        f.seek(offset)
        data = f.read(READ_MAX_BYTES)
    end = data.rfind(b'\n') + 1
    if end == 0 and len(data) >= READ_MAX_BYTES:
        end = len(data)  # one line longer than a read: skipped, never re-read forever
    rows = []
    for raw in data[:end].splitlines():
        text = raw.decode('utf-8', 'replace')
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        if isinstance(doc, dict):
            rows.append((text, doc))
    return rows, {'ident': ident, 'offset': offset + end}, truncated


def _default_fence_reader(live_dir: Path):
    from lab.trading.live import restore_fence  # imported on use: lab.trading.live is heavy, and only its reader is needed
    return restore_fence(live_dir)


# ------------------------------------------------------------------ one refresh

# Activity lines as terminal/scheduler.py, lab/predmarkets/kalshi_trader.py and lab/trading/perps.py write them. Since #795 a session line
# spells out rejected and unknown-outcome counts (' (1 rejected · 1 outcome unknown: ...)'); older rows read ' (N
# rejected)'. That text is never read for order items; ``session_errors`` adds the counts.
SESSION_LINE = re.compile(r'^(?P<session>[a-z_]{1,20}) session: submitted (?P<n>\d+) orders?: (?P<orders>.*?)'
                          r'(?: \((?:(?P<errors>\d+) rejected(?: · (?P<unknown>\d+) outcome unknown)?'
                          r'|(?P<unknown_only>\d+) outcome unknown)(?:: .*)?\))?$', re.S)


def session_errors(m) -> int:
    """The failed submissions a ``SESSION_LINE`` match counts: refusals and unknown outcomes together (a submission
    error either way; the per-order outcomes come from ``orders:alpaca-strategy``)."""
    return sum(int(m[g] or 0) for g in ('errors', 'unknown', 'unknown_only'))


ORDER_ITEM = re.compile(r'(?<![A-Za-z])(buy|sell) (\$?\d[\d.eE+-]*) ([A-Za-z0-9][A-Za-z0-9./-]{0,23})(?![A-Za-z0-9])')
STOP_LINE = re.compile(r'^Stop-loss: (?P<sleeve>[A-Za-z0-9_+-]{1,64}) sold (?P<qty>\d[\d.eE+-]*) '
                       r'(?P<sym>[A-Za-z0-9./-]{1,24}) at ~(?P<px>\d[\d.eE+-]*) \(stop (?P<stop>\d[\d.eE+-]*)\)')
PERPS_LINE = re.compile(r'^(?:Perps \((?P<where>[^)]{1,40})\)|Kalshi demo perps \(retired, demo, not evidence\)): '
                        r'(?P<rest>.*)$', re.S)
PERPS_ORDER = re.compile(r'^(?P<side>buy|sell) (?P<count>\d[\d.eE+-]*) (?P<name>.+?) \((?P<detail>.*)\)$', re.S)
CANCEL_LINE = re.compile(r'^Cancelled (?P<n>\d+) orders? unfilled after (?P<min>\d+) min: (?P<syms>[^;]*);')
BOT_STARTED = re.compile(r'^Bot started \(source (?P<src>[0-9a-f]{7}|local)\)')
KALSHI_REJECT = re.compile(r'->\s*(4\d\d)\b')
KALSHI_ORDER_POST = 'POST /portfolio/events/orders'  # the order call's own error text (lab.predmarkets.kalshi_account.Kalshi._send)
# A timeout or lost connection (urllib / socket wording): it may have reached the other end.
CONNECTION_LOST = re.compile(r'(?i)timed? ?out|connection (?:reset|refused|aborted|closed)|reset by peer|broken pipe'
                             r'|remote end closed|RemoteDisconnected|EOF occurred|IncompleteRead|urlopen error')
STOP_REASON = re.compile(r'^(?:last trade|close) \d[\d.eE+-]* at or below (?:the )?stop(?: \d[\d.eE+-]*)?$')
SCANNER_STOP_REASON = re.compile(r'^early stop: mean [+-]?\d+(?:\.\d+)? per contract after \d+ settled events$')
NOT_BROKER_KINDS = ('sim',)  # paper_book's simulation: never broker activity, never normalized
# ccxt classes that are the exchange refusing the order (lab/trading/perps.py writes ``error: <Class>: <text>``; transient
# classes become ``state unknown`` in lab.venues.place_idempotent).
PERPS_REFUSALS = frozenset({
    'InsufficientFunds', 'InvalidOrder', 'OrderNotFillable', 'OrderImmediatelyFillable', 'BadRequest', 'BadSymbol',
    'ArgumentsRequired', 'PermissionDenied', 'AccountSuspended', 'AccountNotEnabled', 'AuthenticationError',
    'NotSupported', 'MarketClosed', 'ContractUnavailable', 'MarginModeAlreadySet', 'NoChange'})
# ccxt refusal classes on the lab/trading/perps.py path. Never plain ExchangeError (ccxt's catch-all, also raised for venue
# server failures) nor BadResponse/NullResponse: those stay uncertain.
CCXT_ANSWERS = frozenset({'OperationRejected', 'OrderNotFound', 'CancelPending'})
# The lab's own refusals before sending (lab.venues LiveTradingRefused, Unsupported; ccxt_venue's request ValueError).
PERPS_NOT_SENT = frozenset({'ValueError', 'Unsupported', 'LiveTradingRefused', 'NotImplementedError', 'PermissionError'})
# The kalshi job's errors that are its venue read (a venue incident); any other error is the job's.
VENUE_READ_ERRORS = frozenset({
    'KalshiError', 'HTTPError', 'URLError', 'TimeoutError', 'timeout', 'OSError', 'ConnectionError',
    'ConnectionResetError', 'ConnectionRefusedError', 'ConnectionAbortedError', 'BrokenPipeError', 'RemoteDisconnected',
    'IncompleteRead', 'SSLError', 'SSLEOFError', 'gaierror', 'ReadFailed'})


def _venue_read_error(err) -> bool:
    """Whether a job's error text (``<Class>: <text>``, terminal/scheduler.py run_job) is a failed venue read."""
    if not isinstance(err, str):
        return False
    head = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_.]*):', err)
    name = head.group(1).rsplit('.', 1)[-1] if head else ''
    return name in VENUE_READ_ERRORS or http_status(err) is not None or bool(re.search(r'(?i)timed? ?out', err))


class _Run:
    """One refresh: reads every source once, collects candidate events, updates checkpoints and incidents."""

    def __init__(self, live: Path, now: datetime, env: str, salt: bytes, state: dict, seen: set[str] | None = None):
        self.live, self.now, self.env, self.salt = live, now, env, salt
        self.obs = iso(now)
        self.state = state
        self.checkpoints = state.setdefault('checkpoints', {})
        self.previous = state.get('sources') or {}
        self.sources: dict[str, dict] = {}
        self.events: list[dict] = []
        self.truncated = False
        self.skipped: dict[str, int] = {}  # source rows skipped because they could not be read (count only)
        self.seen = seen or set()  # ids already stored: re-read rows are skipped cheaply
        self.secrets = _replay().env_secrets()
        self.incidents = Incidents(state.get('incidents'), state.get('incident_log'), state.get('resolved'))
        # pseudonym(cid) -> {qty, side, notional, sleeve}
        self.order_index = {k: v for k, v in (state.get('order_index') or {}).items() if isinstance(v, dict)}
        # pseudonym(broker order id) -> pseudonym(cid): one order_ref per order, whichever id a source records (F9)
        self.broker_index = {k: v for k, v in (state.get('broker_index') or {}).items()
                             if isinstance(v, str) and PSEUDONYM.match(v)}
        self._journal = None

    def guarded(self, step, sids) -> None:
        """Run one source's normalizer so nothing it raises reaches the others: on an exception its checkpoints,
        incidents, indexes and events from this run are restored (rows are re-read next time) and its sources serve
        ``error`` / ``unreadable``."""
        before = (copy.deepcopy(self.checkpoints), copy.deepcopy(self.incidents.to_state()), dict(self.order_index),
                  dict(self.broker_index), len(self.events), self.truncated, dict(self.sources))
        try:
            step()
        except Exception:
            checkpoints, incidents, orders, brokers, n, truncated, sources = before
            self.checkpoints.clear()
            self.checkpoints.update(checkpoints)
            self.incidents = Incidents(incidents['incidents'], incidents['incident_log'], incidents['resolved'])
            self.order_index, self.broker_index, self.truncated, self.sources = orders, brokers, truncated, sources
            del self.events[n:]
            for sid in sids:
                self.error(sid, 'unreadable')

    def skip(self, sid: str, n: int = 1) -> None:
        """A source row that could not be read (no usable time): counted, and the history is marked truncated."""
        self.skipped[sid] = self.skipped.get(sid, 0) + n
        self.truncated = True

    # -- source statuses

    def _status(self, sid: str, status: str, code: str | None = None) -> None:
        prev = self.previous.get(sid) if isinstance(self.previous.get(sid), dict) else {}
        as_of = self.obs if status == 'ok' else prev.get('as_of')
        self.sources[sid] = {'status': status, 'as_of': as_of, 'error_code': code}

    def ok(self, sid):
        self._status(sid, 'ok')

    def unavailable(self, sid, code):
        self._status(sid, 'unavailable', code)

    def error(self, sid, code):
        self._status(sid, 'error', code)

    def stale(self, sid, code):
        self._status(sid, 'stale', code)

    def cp(self, sid: str) -> dict:
        return self.checkpoints.setdefault(sid, {})

    # -- events

    def ref(self, value) -> str | None:
        return pseudonym(self.salt, value)

    def event(self, source_id: str, key: str, type_: str, message: str, *, occurred: datetime | None = None,
              account: str | None = None, symbol=None, side=None, strategy=None, order_ref=None, status=None,
              qty=None, filled_qty=None, incident: dict | None = None, incident_state: str | None = None,
              target: str | None = None, key_hash: str | None = None, venue: str | None = None,
              severity: str | None = None) -> dict:
        category = 'orders' if type_ in ORDER_TYPES else 'positions' if type_ in POSITION_TYPES else 'system'
        assert type_ in ORDER_TYPES + SYSTEM_TYPES + POSITION_TYPES and (severity is None or severity in SEVERITIES)
        assert (severity or SEVERITY[type_]) != 'critical' or type_ in OWNER_ACTION, type_
        env, account_venue, _ = ACCOUNTS.get(account, (None, None, None))
        stamp = _stamp(occurred)
        stable = f'{stamp}-{key_hash or _h(source_id, key)}' if stamp else (key_hash or _h(source_id, key))
        tab, anchor = TARGETS.get(target, (None, None)) if target else (None, None)
        e = {
            'id': f'{source_id}:{stable}', 'category': category, 'type': type_, 'severity': severity or SEVERITY[type_],
            'occurred_at': iso(occurred), 'observed_at': self.obs,  # replaced by the save time (Store.append)
            'time_basis': 'source' if occurred else 'observed',
            'source_id': source_id, 'service_env': self.env, 'execution_env': env, 'account_key': account,
            'venue': venue or account_venue, 'symbol': safe_symbol(symbol, self.secrets),
            'side': side if side in SIDES else None, 'strategy': safe_strategy(strategy, self.secrets),
            'message': clean_message(message, self.secrets), 'order_ref': order_ref if order_ref and
            PSEUDONYM.match(order_ref) else None, 'status': status, 'qty': decimal_str(qty) if qty is not None else None,
            'filled_qty': decimal_str(filled_qty) if filled_qty is not None else None,
            'incident_id': (incident or {}).get('id'), 'incident_state': incident_state if incident else None,
            'target': {'tab': tab, 'anchor': anchor} if tab else None}
        self.events.append(e)
        return e

    def label(self, account: str | None) -> str:
        return ACCOUNTS.get(account, (None, None, 'Unknown account'))[2]

    def journal(self) -> tuple[dict | None, str | None]:
        """state.json (lab.trading.live's journal), read once per refresh: (doc, None), (None, 'missing'|'unreadable')."""
        if self._journal is None:
            path = self.live / 'state.json'
            if not path.exists():
                self._journal = (None, 'missing')
            else:
                try:
                    doc = json.loads(path.read_text())
                    self._journal = (doc, None) if isinstance(doc, dict) else (None, 'bad_shape')
                except (OSError, ValueError):
                    self._journal = (None, 'unreadable')
        return self._journal

    # -- activity

    def activity(self) -> None:
        sid = 'activity'
        path = self.live / 'activity.jsonl'
        if not path.exists():
            return self.unavailable(sid, 'missing')
        cp = self.cp(sid)
        since = when(cp.get('at'))
        try:
            lines, truncated = _activity_lines(path, since - ACTIVITY_LOOKBACK if since else None, BACKFILL_ROWS)
        except OSError:
            return self.error(sid, 'unreadable')
        # The watermark is the newest line read (never later than now); each refresh re-reads ACTIVITY_LOOKBACK behind
        # it, so a line logged under a clock step is still read. Lines read in that window are remembered (``recent``:
        # hash -> time) and stored ones skipped by id. At most ACTIVITY_READ_MAX new lines per refresh; the rest waits.
        recent = {k: v for k, v in (cp.get('recent') or {}).items() if isinstance(v, str)} \
            if isinstance(cp.get('recent'), dict) else {}
        newest, count = since, 0
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            at = when(row.get('at')) if isinstance(row, dict) else None
            if at is None:
                self.skip(sid)  # no readable time: it cannot be placed, so the history is marked truncated
                continue
            aid = hashlib.sha1(line.encode()).hexdigest()[:12]
            if aid in recent or f'{sid}:{_stamp(at)}-{aid}' in self.seen:
                continue
            if since is None or at >= since:
                if count >= ACTIVITY_READ_MAX:
                    break
                count += 1
            newest = max(newest, at) if newest else at
            recent[aid] = _stamp(at)
            self._activity_row(row, at, aid)
        if newest:
            cp['at'] = iso(min(newest, self.now))
            floor = _stamp(when(cp['at']) - ACTIVITY_LOOKBACK)
            cp['recent'] = dict(sorted(((k, v) for k, v in recent.items() if v >= floor),
                                       key=lambda kv: kv[1])[-2 * ACTIVITY_READ_MAX:])
        self.truncated |= truncated
        self.ok(sid)

    def _activity_row(self, row: dict, at: datetime, aid: str) -> None:
        kind, msg = row.get('kind'), row.get('message')
        data = row.get('data') if isinstance(row.get('data'), dict) else {}
        if kind in NOT_BROKER_KINDS or not isinstance(msg, str):
            return
        account = ACTIVITY_VENUES.get(data.get('venue')) if isinstance(data.get('venue'), str) else None
        symbols = [s for s in (data.get('symbols') or []) if isinstance(s, str)] if isinstance(data.get('symbols'), list) else []
        common = {'occurred': at, 'account': account, 'key_hash': aid}
        if kind == 'trade':
            self._activity_trade(msg, symbols, common)
        elif kind == 'trader' and account == 'alpaca:strategy' and (m := CANCEL_LINE.match(msg)):
            syms = [s.strip() for s in m['syms'].split(',') if safe_symbol(s.strip(), self.secrets)]
            n = int(m['n'])
            self.event('activity', aid, 'cancel_requested',
                       f"{self.label(account)}: cancel requested for {n} order{'s' if n != 1 else ''} unfilled after "
                       f"{m['min']} min" + (f" ({', '.join(syms[:6])})" if syms else '') + '; not yet confirmed by the broker',
                       symbol=syms[0] if len(syms) == 1 else None, status='cancel_requested', target='orders', **common)
        elif kind == 'system' and (m := BOT_STARTED.match(msg)):
            self.event('activity', aid, 'service_started', f"Service started (source {m['src']})", target='service',
                       occurred=at, key_hash=aid)

    def _activity_trade(self, msg: str, symbols: list[str], common: dict) -> None:
        account, aid = common['account'], common['key_hash']
        if msg.startswith(('Kalshi demo fill:', 'Kalshi demo exit:', 'Stop check failed')) or STOP_LINE.match(msg):
            # A fill report, a per-order exit, not an order, or a fired stop (logged whether or not a sell went out):
            # nothing. A stop's sell comes from its split record.
            return
        if m := PERPS_LINE.match(msg):
            return self._perps_line(m, symbols, common)
        if m := SESSION_LINE.match(msg):
            items = ORDER_ITEM.findall(m['orders'])
            n, errors = int(m['n']), session_errors(m)
            shown = ', '.join(f'{s} {q} {sym}' for s, q, sym in items[:5]) + (f' (+{len(items) - 5} more)' if len(items) > 5 else '')
            one = items[0] if n == 1 and len(items) == 1 else None
            self.event('activity', aid, 'order_submitted',
                       f"{self.label(account)}: {m['session']} session submitted {n} order{'s' if n != 1 else ''}"
                       + (f': {shown}' if shown else '')
                       + (f'; {errors} reported a submission error (per-order outcomes follow)' if errors else ''),
                       symbol=one[2] if one else None, side=one[0] if one else None,
                       qty=None if not one or one[1].startswith('$') else one[1], status='submitted', target='orders',
                       **common)
            return
        if msg.startswith('Kalshi demo orders: '):
            tickers = [s for s in symbols if safe_symbol(s, self.secrets)]
            n = len(symbols) or msg.count('; ') + 1
            self.event('activity', aid, 'order_submitted',
                       f"{self.label(account)}: {n} entry order{'s' if n != 1 else ''} submitted"
                       + (f" ({', '.join(tickers[:3])}{', …' if len(tickers) > 3 else ''})" if tickers else ''),
                       symbol=tickers[0] if len(tickers) == 1 else None, side='buy', status='submitted', target='orders',
                       **common)
        # Any other trade line is not a recognised order shape: nothing is claimed for it.

    def _perps_line(self, m, symbols: list[str], common: dict) -> None:
        rest = m['rest']
        if rest.startswith('filled '):
            return  # a fill report: fills come from the perps fills log, with their fill ids
        o = PERPS_ORDER.match(rest)
        if not o:
            return  # a held, unlisted or unquoted coin: no order was sent
        detail = o['detail']
        account, aid = common['account'], common['key_hash']
        symbol = next((s for s in symbols if safe_symbol(s, self.secrets)), None) or o['name']
        where = self.label(account) + ('' if account == 'kalshi:demo-perps' else ' perps')
        head = f"{where}: {o['side']} {_fmt(o['count'])} contracts {safe_symbol(symbol, self.secrets) or ''}".rstrip()
        if re.search(r'(?:^|; )state unknown', detail):
            type_, status = 'order_uncertain', 'unknown'
            text = f"{head}: state unknown after sending; the coin is held until the order is found by its client id"
        elif em := re.search(r'(?:^|; )error: (.*)$', detail, re.S):
            type_, status, text = self._perps_error(head, em.group(1), ccxt=account in ('okx:demo', 'bybit:demo'))
        elif re.search(r'(?:^|; )(?:filled \d|quoted \(maker, resting\))', detail):
            type_, status = 'order_submitted', 'submitted'
            text = f"{head}: submitted ({'resting as maker' if 'quoted (maker' in detail else 'filled at once, fills follow'})"
        else:
            return
        self.event('activity', aid, type_, text, symbol=symbol, side=o['side'], qty=o['count'], status=status,
                   target='orders', **common)

    @staticmethod
    def _perps_error(head: str, error: str, ccxt: bool = False) -> tuple[str, str, str]:
        """A perps order's ``error:`` status by what it proves. ``leverage not set``: ``order_failed`` (before any
        order). The venue's refusal (HTTP 4xx, or an exchange-answer ccxt class such as InsufficientFunds):
        ``order_rejected``. A duplicate client id, a timeout, a 5xx or no status may have placed it:
        ``order_uncertain``.

        On OKX and Bybit (ccxt, lab/trading/perps.py) a transient failure never reaches this line (it is ``state unknown``): a
        ccxt exchange class is ``order_rejected``, ``PERPS_NOT_SENT`` is ``order_failed``, and a class that can follow
        an accepted order (malformed response, a Python error reading it) stays ``order_uncertain``."""
        if error.startswith('leverage not set'):
            return 'order_failed', 'failed', f'{head}: not placed (leverage not set)'
        why, code = error_class(error), http_status(error)
        head_class = re.match(r'^\s*([A-Z][A-Za-z]{1,40}):', error)
        name = head_class.group(1) if head_class else None
        if _duplicate_id(error):
            return 'order_uncertain', 'unknown', (f'{head}: submission outcome unknown ({why}): the venue reports its '
                                                  'client id already exists, so an earlier attempt reached it')
        if (code is not None and 400 <= code < 500) or name in PERPS_REFUSALS or (ccxt and name in CCXT_ANSWERS):
            return 'order_rejected', 'rejected', f'{head}: refused by the venue ({why})'
        if ccxt and name in PERPS_NOT_SENT:
            return 'order_failed', 'failed', f'{head}: not sent ({why}: the lab refused it before sending)'
        return 'order_uncertain', 'unknown', f'{head}: submission outcome unknown ({why}); the order may exist'

    # -- fills

    def ledger(self) -> None:
        path = self.live / 'ledger.sqlite'
        ids = {'alpaca': ('ledger:alpaca-strategy', 'alpaca:strategy'), 'kalshi': ('ledger:kalshi-demo', 'kalshi:demo')}
        if not path.exists():
            for sid, _ in ids.values():
                self.unavailable(sid, 'missing')
            return
        try:
            con = _ro(path)
        except sqlite3.Error:
            for sid, _ in ids.values():
                self.error(sid, 'unreadable')
            return
        try:
            # Ledger v3 records the client order id behind an Alpaca fill, so the fill shares its order's order_ref.
            v3 = _table(con, 'order_meta') and _table(con, 'fill_meta')
            cid = ("COALESCE(NULLIF(fm.client_order_id, ''), NULLIF(om.client_order_id, '')) AS cid" if v3 else 'NULL AS cid')
            joins = ('LEFT JOIN fill_meta fm ON fm.fill_id = f.id LEFT JOIN order_meta om ON om.order_id = f.order_id'
                     if v3 else '')
            # ``order_tags`` holds only confirmed tags; ``fills.tag`` 'other' without one is provisional (a failed
            # lookup).
            tags = _table(con, 'order_tags')
            otag = 'ot.tag AS otag' if tags else 'NULL AS otag'
            joins += ' LEFT JOIN order_tags ot ON ot.order_id = f.order_id' if tags else ''
            for venue, (sid, account) in ids.items():
                cp = self.cp(sid)
                try:
                    if not _table(con, 'fills'):
                        self.unavailable(sid, 'missing')
                        continue
                    cols = f'f.rowid AS rid, f.id, f.symbol, f.side, f.qty, f.price, f.at, f.order_id, f.tag, {cid}, {otag}'
                    if not isinstance(cp.get('rowid'), int):
                        rows = con.execute(f'SELECT {cols} FROM fills f {joins} WHERE f.venue=? ORDER BY f.rowid DESC '
                                           'LIMIT ?', (venue, BACKFILL_ROWS + 1)).fetchall()
                        self.truncated |= len(rows) > BACKFILL_ROWS
                        rows = list(reversed(rows[:BACKFILL_ROWS]))
                    else:
                        rows = con.execute(f'SELECT {cols} FROM fills f {joins} WHERE f.venue=? AND f.rowid > ? '
                                           'ORDER BY f.rowid LIMIT ?', (venue, cp['rowid'], READ_MAX_ROWS)).fetchall()
                except sqlite3.Error:
                    self.error(sid, 'unreadable')
                    continue
                orders = self._kalshi_orders_of([r['order_id'] for r in rows]) if venue == 'kalshi' else {}
                if orders is None:  # the join cannot be read now: read these fills again next time (#515 N7)
                    self.error(sid, 'unreadable')
                    continue
                # A provisionally owned fill waits up to HOLD_UNCONFIRMED for the ledger's lookup; the checkpoint stays
                # behind it while later fills are stored now and re-read (seen ids drop them). Fills more than
                # READ_MAX_ROWS behind it wait too.
                held = cp.get('held') if isinstance(cp.get('held'), dict) else {}
                holding, hold_from = {}, None
                for r in rows:
                    if venue == 'alpaca' and self._unconfirmed(r):
                        k = _h('held', r['id'])
                        first = when(held.get(k)) or self.now
                        if self.now - first < HOLD_UNCONFIRMED:
                            holding[k] = iso(first)
                            hold_from = int(r['rid']) if hold_from is None else min(hold_from, int(r['rid']))
                            continue
                    self._ledger_fill(sid, account, venue, r, orders)
                cp['rowid'] = max([int(r['rid']) for r in rows] + [int(cp.get('rowid') or 0)])
                if hold_from is not None:
                    cp['rowid'] = min(cp['rowid'], hold_from - 1)
                cp['held'] = holding
                self.ok(sid)
        finally:
            con.close()

    def _kalshi_orders_of(self, order_ids: list) -> dict[str, dict] | None:
        """The bot's demo order behind each Kalshi fill (``demo_orders`` by order id): kind, contract side (YES/NO),
        signal. Empty when there is no such table (the fill is reported on its YES book, no side); None when unreadable
        now."""
        wanted = sorted({str(o) for o in order_ids if o})
        path = self.live / 'scanners.sqlite'
        if not wanted or not path.exists():
            return {}
        out: dict[str, dict] = {}
        try:
            con = _ro(path)
            try:
                if not _table(con, 'demo_orders'):
                    return {}
                for i in range(0, len(wanted), 500):
                    chunk = wanted[i:i + 500]
                    for r in con.execute(f"SELECT order_id, kind, side, signal_id FROM demo_orders WHERE order_id IN "
                                         f"({','.join('?' * len(chunk))})", chunk):
                        out[str(r['order_id'])] = dict(r)
            finally:
                con.close()
        except sqlite3.Error:
            return None
        return out

    def _unconfirmed(self, r) -> bool:
        """An Alpaca fill the ledger tagged 'other' although nothing confirms it: no ``order_tags`` row, no client id
        recorded for its order, and no split record of the bot's that names it."""
        return (r['tag'] == 'other' and r['otag'] is None and not r['cid']
                and self.ref(r['order_id']) not in self.broker_index)

    def _alpaca_ref(self, broker_id, cid) -> str | None:
        """One order_ref per Alpaca order: its client id's pseudonym, found from the ledger (``cid``) or from the
        order's split record (``broker_index``); else, for an order the bot has no record of, its broker id's."""
        if cid:
            return self.ref(cid)
        ref = self.ref(broker_id)
        return self.broker_index.get(ref, ref) if ref else None

    def _ledger_fill(self, sid: str, account: str, venue: str, r, orders: dict) -> None:
        if not r['id']:
            return
        side_raw = str(r['side'] or '').lower()
        side = 'buy' if side_raw.startswith('buy') else 'sell' if side_raw.startswith('sell') else None
        symbol, qty, price = str(r['symbol'] or ''), _num(r['qty']), _num(r['price'])
        shown = safe_symbol(symbol, self.secrets) or 'an unrecognised symbol'  # never the raw value (#515 S3)
        tag = r['tag']
        if venue == 'kalshi':
            # The ledger stores a Kalshi fill's YES book side (NO entry = YES ask, NO exit = YES bid), so the side comes
            # from the bot's own order record, else none is claimed.
            order = orders.get(str(r['order_id'])) or {}
            contract = str(order.get('side') or '').upper()
            yes = f'${_fmt(price, 4)}' if price is not None and 0 < price < 1 else None
            if order.get('kind') in ('entry', 'exit') and contract in ('YES', 'NO'):
                side = 'buy' if order['kind'] == 'entry' else 'sell'
                paid = (f' @ ${_fmt(price if contract == "YES" else 1 - price, 4)} ({contract} price'
                        + (f'; YES price {yes})' if contract == 'NO' else ')') if yes else '')
                text = f"{self.label(account)}: {_verb(side)} {_fmt(qty)} {contract} contracts {shown}{paid}; one execution of its order"
                ref = self.ref(f"lab-{str(order['signal_id'])[:18]}") if order.get('signal_id') else self.ref(r['order_id'])
            else:
                book = {'buy': 'bid (bought YES or sold NO)', 'sell': 'ask (sold YES or bought NO)'}.get(side)
                side = None
                text = (f"{self.label(account)}: {_fmt(qty)} contracts {shown} filled"
                        + (f' on the YES {book}' if book else '') + (f' at a YES price of {yes}' if yes else '')
                        + '; one execution of its order')
                ref = self.ref(r['order_id'])
        else:
            if side == 'buy' and qty is not None and (
                    '/' in symbol or (symbol.endswith('USD') and len(symbol) > 5)):  # lab.accounting.ledger.sync_alpaca's crypto rule
                qty = qty / (1 - CRYPTO_FEE)  # the execution's size: the ledger stores the coins received after the fee
            # Ownership only when confirmed (``order_tags``, client id or split record); a provisional 'other' says so.
            if r['otag'] is not None:
                tag = r['otag']
            elif r['cid']:
                tag = _cid_tag(r['cid'])
            elif self.ref(r['order_id']) in self.broker_index:
                tag = 'strategy'
            note = {'probe': ', execution probe', 'other': ', an order the bot did not place'}.get(tag, '')
            if tag == 'other' and self._unconfirmed(r):
                note = ', ownership not yet confirmed'
            text = (f"{self.label(account)}: {_verb(side)} {_fmt(qty)} {shown}" + (f' @ {_fmt(price)}' if price and price > 0 else '')
                    + f' (one execution of its order{note})')
            ref = self._alpaca_ref(r['order_id'], r['cid'])
        self.event(sid, f"fill:{r['id']}", 'fill', text, occurred=when(r['at']), account=account, symbol=symbol,
                   side=side, strategy='probe' if tag == 'probe' and venue == 'alpaca' else None,
                   order_ref=ref, qty=qty, filled_qty=None, target='fills')

    def perps_fills(self) -> None:
        for vid, (sid, account) in PERPS_FILLS.items():
            path = self.live / f'{vid}_perps_fills.jsonl'
            if not path.exists():
                self.unavailable(sid, 'missing')
                continue
            try:
                rows, cp, truncated = _jsonl_from(path, self.cp(sid))
            except OSError:
                self.error(sid, 'unreadable')
                continue
            for _, r in rows:
                fill_id = r.get('fill_id')
                if not fill_id:
                    continue
                side = r.get('side') if r.get('side') in SIDES else None
                ticker = r.get('ticker') or r.get('symbol')
                price = _num(r.get('price'))
                self.event(sid, f'fill:{fill_id}', 'fill',
                           f"{self.label(account)} perps: {_verb(side)} {_fmt(r.get('contracts'))} contracts "
                           f"{safe_symbol(ticker, self.secrets) or ''}" + (f' @ {_fmt(price)}' if price and price > 0 else '')
                           + ' (one execution; demo fill, not evidence of an edge)',
                           occurred=when(r.get('ts')) or when(r.get('at')), account=account, symbol=ticker, side=side,
                           strategy=r.get('alpha'), order_ref=self.ref(r.get('order_id')), qty=r.get('contracts'),
                           filled_qty=None, target='fills')
            self.checkpoints[sid] = cp
            self.truncated |= truncated
            self.ok(sid)

    # -- per-order outcomes

    def alpaca_orders(self) -> None:
        sid, account = 'orders:alpaca-strategy', 'alpaca:strategy'
        path = self.live / 'fill_splits.jsonl'
        if not path.exists():
            return self.unavailable(sid, 'missing')
        try:
            rows, cp, truncated = _jsonl_from(path, self.cp(sid))
        except OSError:
            return self.error(sid, 'unreadable')
        for raw, r in rows:
            if r.get('schema') != 1 or not r.get('cid'):
                continue
            sent = r.get('sent') if isinstance(r.get('sent'), dict) else {}
            ref = self.ref(r['cid'])
            split = r.get('split') if isinstance(r.get('split'), dict) else {}
            info = {'qty': decimal_str(sent.get('qty')), 'notional': decimal_str(sent.get('notional')),
                    'side': r.get('side') if r.get('side') in SIDES else None,
                    'sleeve': safe_strategy(next(iter(split)), self.secrets) if len(split) == 1 else None}
            self.order_index[ref] = info
            if r.get('order_id'):
                self.broker_index[self.ref(r['order_id'])] = ref
            error = r.get('submit_error')
            stop = r.get('path') == 'intraday_stop'
            size = f"{info['qty']}" if info['qty'] else f"${info['notional']} notional" if info['notional'] else ''
            symbol = safe_symbol(r.get('symbol'), self.secrets)
            if not isinstance(error, str) or not error:
                if stop and info['qty'] and _num(info['qty']):
                    # A stop's sell exists only when its split record shows one was sent, never from the scheduler's
                    # stop line.
                    ref_price = _num(r.get('ref_price'))
                    self.event(sid, f'split:{hashlib.sha1(raw.encode()).hexdigest()}', 'order_submitted',
                               f"{self.label(account)}: stop-loss sell submitted"
                               + (f" for {info['sleeve']}" if info['sleeve'] else '')
                               + f": {size} {symbol or 'an unrecognised symbol'}"
                               + (f' (last trade ~{_fmt(ref_price)})' if ref_price and ref_price > 0 else ''),
                               occurred=when(r.get('submitted_at')) or when(r.get('returned_at')), account=account,
                               symbol=r.get('symbol'), side=info['side'], strategy=info['sleeve'], order_ref=ref,
                               status='submitted', qty=info['qty'], target='orders')
                continue  # other orders accepted at submission: the activity aggregate reports the submission
            http = http_status(error)
            what = 'stop-loss order' if stop else 'order'
            head = f"{self.label(account)}: {what} {info['side'] or ''} {size} {symbol or ''}"
            if _duplicate_id(error):  # the broker holds this client id: an earlier attempt reached it
                type_, status = 'order_uncertain', 'unknown'
                text = (f'{head}: submission outcome unknown ({error_class(error)}): the broker reports its client id '
                        "already exists; the fill book settles it from the broker's order list")
            elif http and 400 <= http < 500:
                type_, status = 'order_rejected', 'rejected'
                text = f'{head} refused at submission (HTTP {http})'
            else:
                type_, status = 'order_uncertain', 'unknown'
                text = (f'{head}: submission outcome unknown ({error_class(error)}); the order may exist, and the fill '
                        "book settles it from the broker's order list")
            self.event(sid, f'split:{hashlib.sha1(raw.encode()).hexdigest()}', type_, ' '.join(text.split()),
                       occurred=when(r.get('submitted_at')) or when(r.get('returned_at')), account=account,
                       symbol=r.get('symbol'), side=info['side'], strategy=info['sleeve'], order_ref=ref,
                       status=status, qty=info['qty'], target='orders')
        if len(self.order_index) > 4000:  # bounded: the newest orders only
            self.order_index = dict(list(self.order_index.items())[-4000:])
        if len(self.broker_index) > 4000:
            self.broker_index = dict(list(self.broker_index.items())[-4000:])
        self.checkpoints[sid] = cp
        self.truncated |= truncated
        self.ok(sid)

    def alpaca_settled(self) -> None:
        sid, account = 'settlements:alpaca-strategy', 'alpaca:strategy'
        doc, problem = self.journal()
        if problem:
            if problem == 'missing' and not isinstance(self.cp(sid).get('keys'), list):
                self.cp(sid)['keys'] = []  # no journal yet: no settlement exists, so every later one is new
            return self.unavailable(sid, 'missing') if problem == 'missing' else self.error(sid, problem)
        fb = doc.get('fill_book') if isinstance(doc.get('fill_book'), dict) else {}
        settled = [s for s in (fb.get('settled') if isinstance(fb.get('settled'), list) else [])
                   if isinstance(s, dict) and s.get('order')]
        # ``settled`` is the newest SETTLED_CAP settlements, with no times. The first read is a baseline (no events);
        # later reads report new entries. A full list with nothing known may have missed entries: history is marked
        # truncated.
        cp = self.cp(sid)
        keys = [_h('settled', s['order'], s.get('status')) for s in settled]
        known = cp.get('keys') if isinstance(cp.get('keys'), list) else None
        if known is None:
            cp['keys'] = keys
            self.truncated |= len(settled) >= SETTLED_CAP
            return self.ok(sid)
        # The memory never shrinks (an empty or absent list keeps it, so entries are not replayed); bounded to 2 x the
        # cap.
        cp['keys'] = ([k for k in known if isinstance(k, str) and k not in set(keys)] + keys)[-2 * SETTLED_CAP:]
        known = set(known)
        if len(settled) >= SETTLED_CAP and not known & set(keys):
            self.truncated = True
        for s, key in zip(settled, keys):
            if key in known:
                continue
            status, ref = s.get('status'), self.ref(s.get('order'))
            info = self.order_index.get(ref) or {}
            symbol = safe_symbol(s.get('symbol'), self.secrets)
            head = f"{self.label(account)}: {info.get('side') or 'order'} {info.get('qty') or ''} {symbol or ''}"
            filled = decimal_str(s.get('filled'))
            if status == 'canceled':
                type_, st, text = 'cancel_confirmed', 'canceled', f'{head}: cancel confirmed by the broker, filled {filled or "?"}'
            elif status == 'rejected' and s.get('fee_basis') != 'refused':  # refused at submission: orders:alpaca-strategy
                type_, st, text = 'order_rejected', 'rejected', f'{head}: rejected by the broker after submission'
            elif status == 'expired':
                type_, st, text = 'order_failed', 'expired', f'{head}: expired, filled {filled or "?"}'
            elif status == 'not placed':
                type_, st, text = 'order_failed', 'not_placed', (f"{head}: never placed (its submission failed and the "
                                                                 "broker's complete order list has no such order)")
            else:
                continue  # filled: the fills come from the ledger; other terminal statuses are not reported
            self.event(sid, f"settled:{s['order']}:{status}", type_, ' '.join(text.split()), account=account,
                       symbol=symbol, side=info.get('side'), strategy=info.get('sleeve'), order_ref=ref, status=st,
                       qty=info.get('qty'), filled_qty=s.get('filled') if type_ != 'order_rejected' else None,
                       target='orders')
        self.ok(sid)

    def kalshi_orders(self) -> None:
        sid, account = 'orders:kalshi-demo', 'kalshi:demo'
        path = self.live / 'scanners.sqlite'
        if not path.exists():
            return self.unavailable(sid, 'missing')
        cp = self.cp(sid)
        try:
            con = _ro(path)
        except sqlite3.Error:
            return self.error(sid, 'unreadable')
        try:
            if not _table(con, 'demo_orders'):
                return self.unavailable(sid, 'missing')
            if not isinstance(cp.get('id'), int):
                rows = con.execute('SELECT * FROM demo_orders ORDER BY id DESC LIMIT ?', (BACKFILL_ROWS + 1,)).fetchall()
                self.truncated |= len(rows) > BACKFILL_ROWS
                rows = list(reversed(rows[:BACKFILL_ROWS]))
            else:
                # New rows (by id, oldest first) are read on their own so status re-reads never hold them back; the
                # re-read covers the lookback's changeable orders, newest first.
                since = iso(self.now - KALSHI_LOOKBACK)
                fresh = con.execute('SELECT * FROM demo_orders WHERE id > ? ORDER BY id LIMIT ?',
                                    (cp['id'], READ_MAX_ROWS)).fetchall()
                again = con.execute("SELECT * FROM demo_orders WHERE id <= ? AND status IS NOT 'skipped' AND "
                                    "(at >= ? OR closed_at >= ? OR (order_id IS NOT NULL AND closed_at IS NULL)) "
                                    'ORDER BY id DESC LIMIT ?', (cp['id'], since, since, READ_MAX_ROWS)).fetchall()
                rows = list(reversed(again)) + list(fresh)
                cp_id = max([int(r['id']) for r in fresh] + [cp['id']])
        except sqlite3.Error:
            return self.error(sid, 'unreadable')
        finally:
            con.close()
        for r in rows:
            self._kalshi_row(sid, account, dict(r))
        cp['id'] = cp_id if isinstance(cp.get('id'), int) else max([int(r['id']) for r in rows] + [0])
        self.ok(sid)

    def _kalshi_row(self, sid: str, account: str, r: dict) -> None:
        status, reason, kind = str(r.get('status') or ''), str(r.get('reason') or ''), r.get('kind')
        if status == 'skipped' or kind not in ('entry', 'exit'):
            return
        contract = str(r.get('side') or '').upper()
        contract = contract if contract in ('YES', 'NO') else ''
        side = 'buy' if kind == 'entry' else 'sell'
        ticker = safe_symbol(r.get('ticker'), self.secrets)
        # One order_ref per order: an entry's deterministic client id, else the exchange's order id.
        order_ref = self.ref(f"lab-{str(r['signal_id'])[:18]}") if r.get('signal_id') else self.ref(r.get('order_id'))
        head = f"{self.label(account)}: {'entry' if kind == 'entry' else 'exit'} {side} {_fmt(r.get('contracts'))} {contract} {ticker or ''}"
        base = {'account': account, 'symbol': ticker, 'side': side, 'strategy': (r.get('scanner') or '').split(',')[0],
                'order_ref': order_ref, 'qty': r.get('contracts'), 'target': 'orders'}
        placed, closed = when(r.get('at')), when(r.get('closed_at'))

        def key(type_):
            return f"row:{r.get('id')}:{type_}"

        # Entry error: ``reason 'order: <error>'``. Exit errors name their step (#520): ``error: read:`` sent no order
        # (nothing); ``error: order:`` is reported like an entry. Pre-#520 exit rows (``error: <error>``): an HTTP error
        # without the order POST's text is a read's (nothing); a timeout or lost connection is a hedged
        # ``order_uncertain``. Only a 4xx (``-> 400:``) is a refusal; a 409 or duplicate client id means an earlier
        # attempt arrived.
        if kind == 'entry':
            error = reason[len('order:'):] if status == 'error' and reason.startswith('order:') else None
        else:
            error = reason.split('error:', 1)[1] if 'error:' in reason else None
            step = re.match(r'\s*(read|order):', error) if error is not None else None
            if step and step.group(1) == 'read':
                return  # the read failed before any order was sent
            if step:
                error = error[step.end():]  # the order call's own error
            elif error is not None and KALSHI_ORDER_POST not in error:  # a row from before #520: the step is unknown
                if not r.get('order_id') and http_status(error) is None and CONNECTION_LOST.search(error):
                    self.event(sid, key('order_uncertain'), 'order_uncertain',
                               f'{head}: exit attempt failed ({error_class(error)}) before or during its order call; '
                               'the exit order may or may not have reached the exchange (immediate or cancel: any '
                               'execution shows as a fill)', occurred=placed, status='unknown', **base)
                return
        if not r.get('order_id') and error is not None:
            code = KALSHI_REJECT.search(error)
            if _duplicate_id(error):
                self.event(sid, key('order_uncertain'), 'order_uncertain',
                           f'{head}: submission outcome unknown ({error_class(error)}): the exchange reports its client '
                           'id already exists, so an earlier attempt reached it'
                           + ('; the trader looks it up by its client id' if kind == 'entry' else ''),
                           occurred=placed, status='unknown', **base)
            elif code:
                self.event(sid, key('order_rejected'), 'order_rejected', f'{head}: refused by the exchange (HTTP {code.group(1)})',
                           occurred=placed, status='rejected', **base)
            else:
                self.event(sid, key('order_uncertain'), 'order_uncertain',
                           f'{head}: submission outcome unknown ({error_class(error)})'
                           + ('; the trader looks it up by its client id for a day' if kind == 'entry' else ''),
                           occurred=placed, status='unknown', **base)
            return
        if r.get('order_id') and status.startswith('recovered'):
            self.event(sid, key('order_submitted'), 'order_submitted', f'{head}: found on the exchange by its client id after '
                       'the response was lost', occurred=placed, status='submitted', **base)
        if kind == 'exit':
            if r.get('order_id'):  # immediate or cancel: the order's answer is final, so its fill count is confirmed
                self.event(sid, key('order_submitted'), 'order_submitted',
                           f"{head}: exit submitted (immediate or cancel), filled {_fmt(r.get('filled'))}", occurred=placed,
                           status='submitted', filled_qty=r.get('filled') if closed else None, **base)
            return
        if status.startswith('cancelled'):
            final = closed is not None and 'so far' not in status
            self.event(sid, key('cancel_requested'), 'cancel_requested',
                       f"{head}: cancel requested ({'after its rest time' if 'after' in status.split(',')[0] else 'its scanner may not trade now'}); "
                       + (f"filled {_fmt(r.get('filled'))} when read after the cancel" if final else 'final count not read yet'),
                       occurred=closed, status='cancel_requested', filled_qty=r.get('filled') if final else None, **base)
        elif m := re.match(r'^([a-z_]+), nothing filled$', status):
            if m.group(1) in ('canceled', 'cancelled'):
                self.event(sid, key('cancel_confirmed'), 'cancel_confirmed',
                           f'{head}: canceled on the exchange, nothing filled', occurred=closed, status='canceled',
                           filled_qty=0, **base)
        elif status.startswith('cancel failed'):
            self.event(sid, key('order_uncertain'), 'order_uncertain',
                       f'{head}: cancel request failed ({error_class(status)}); the order may still rest', status='unknown',
                       **base)

    # -- protection and kills

    def protection(self) -> None:
        sid, account = 'protection', 'alpaca:strategy'
        doc, problem = self.journal()
        if problem:
            return self.unavailable(sid, 'missing') if problem == 'missing' else self.error(sid, problem)
        exits = doc.get('exits') if isinstance(doc.get('exits'), dict) else {}
        for sleeve, coins in exits.items():
            if not isinstance(coins, dict):
                continue
            for sym, st in coins.items():
                if not (isinstance(st, dict) and st.get('blocked') and when(st.get('blocked_at'))):
                    continue
                reason = st.get('reason') if isinstance(st.get('reason'), str) and STOP_REASON.match(st['reason']) else None
                # The stop takes the coin's share out of the target; any sell is its own event (orders:alpaca-strategy).
                self.event(sid, f"stop:{sleeve}:{sym}:{st['blocked_at']}", 'protection_stopped',
                           f"Stop fired: {safe_strategy(sleeve, self.secrets) or 'a sleeve'} {safe_symbol(sym, self.secrets) or ''}"
                           + (f' ({reason})' if reason else '') + "; its share leaves the sleeve's target and re-entry waits "
                           'for a fresh signal', occurred=when(st['blocked_at']), account=account, symbol=sym, side='sell',
                           strategy=sleeve, status='stopped', target='stops')
        self._ai_stops(sid, account, doc)
        self.ok(sid)

    def _ai_stops(self, sid: str, account: str, doc: dict) -> None:
        """The AI-ideas sleeve's stops: ideas in ``state.json ai_ideas`` with ``exit_reason 'stop'`` and
        ``exit_signal_at`` (open and ``exiting``, or closed). The idea leaves the target; the exit order and fills are
        separate events."""
        ai = doc.get('ai_ideas') if isinstance(doc.get('ai_ideas'), dict) else {}
        ideas = ai.get('ideas') if isinstance(ai.get('ideas'), dict) else {}
        closed = ai.get('closed') if isinstance(ai.get('closed'), list) else []
        for key, idea in [*ideas.items(), *((False, c) for c in closed)]:
            if not (isinstance(idea, dict) and idea.get('exit_reason') == 'stop'):
                continue
            at = when(idea.get('exit_signal_at'))
            if at is None:
                continue
            name = idea.get('key') or key or idea.get('id') or idea.get('symbol')
            # An idea still in ``ideas`` is exiting (sale unconfirmed); one in ``closed`` has left, priced from fills.
            outcome = ("the idea is set to exit and leaves the sleeve's target; its sale is not confirmed yet"
                       if key is not False else 'the idea was closed by its stop' if idea.get('status') == 'closed'
                       else 'the idea has left the sleeve after its stop')
            short = idea.get('side') == 'short'
            move, stop = _num(idea.get('exit_trigger_move_pct')), _num(idea.get('stop_pct'))
            sym = safe_symbol(idea.get('symbol'), self.secrets)
            self.event(sid, f"ai-stop:{name}:{idea.get('exit_signal_at')}", 'protection_stopped',
                       f"Stop fired: ai-ideas {'short' if short else 'long'} idea {sym or 'in an unrecognised symbol'}"
                       + (f' (moved {move:+.2f}% against a {stop:g}% stop)' if move is not None and stop is not None else '')
                       + f'; {outcome}',
                       occurred=at, account=account, symbol=idea.get('symbol'), side='buy' if short else 'sell',
                       strategy='ai-ideas', status='stopped', target='stops')

    def kill(self) -> None:
        sid, account = 'kill', 'alpaca:strategy'
        doc, problem = self.journal()
        if problem:
            return self.unavailable(sid, 'missing') if problem == 'missing' else self.error(sid, problem)
        # (name, record, what the latch does): a sleeve kill zeroes its targets and the next session sells (flatten
        # pending until reconciled flat); the AI-ideas kill only stops new ideas, open ones exit by their own rules.
        latched = []
        killed = doc.get('killed') if isinstance(doc.get('killed'), dict) else {}
        for sleeve, rec in killed.items():
            if isinstance(rec, dict):
                latched.append((sleeve, rec, 'targets set to zero, flatten pending (the sale is not confirmed yet)'))
        ai = doc.get('ai_ideas') if isinstance(doc.get('ai_ideas'), dict) else {}
        if ai.get('killed'):
            latched.append(('ai-ideas', {'at': ai['killed']}, 'no new ideas are opened; open ideas run to their own exits'))
        keys = set()  # incident key per sleeve: the name when it is a safe id, else a hash (the store holds no raw text)
        for sleeve, rec, effect in latched:
            key = f"kill:{safe_strategy(sleeve, self.secrets) or 'h-' + _h('kill', sleeve)}"
            keys.add(key)
            at = when(rec.get('at'))
            tr = self.incidents.observe(key, 'failing', at, self.now, persist_after=1)
            if tr and tr['action'] == 'open':
                dd, rule = _num(rec.get('drawdown')), _num(rec.get('kill_drawdown'))
                self.event(sid, f"{tr['incident']['id']}:kill_latched", 'kill_latched',
                           f"Kill rule latched: {safe_strategy(sleeve, self.secrets) or 'a sleeve'}"
                           + (f' at {dd:.1%} drawdown' if dd is not None else '') + (f' (rule {rule:.0%})' if rule is not None else '')
                           + f'; {effect}; only a person clears it',
                           occurred=at, account=account, strategy=sleeve, incident=tr['incident'], incident_state='open',
                           target='kill')
        for key in self.incidents.open_keys('kill:'):
            if key not in keys:
                self.incidents.observe(key, 'ok', self.now, self.now)  # the latch was cleared by hand: resolved, no event type
        self.ok(sid)

    def scanner_stops(self) -> None:
        """Latched scanner early stops (scanners.sqlite ``stops``; lab.scanners.engine.latch_stops), counted as kills by
        lab/desk/journal.py. A latched gate reads ``failing`` (no new demo entries); only a person clears it by deleting the
        row, which resolves its incident with no event."""
        sid, account = 'kill:kalshi-demo', 'kalshi:demo'
        path = self.live / 'scanners.sqlite'
        if not path.exists():
            return self.unavailable(sid, 'missing')
        try:
            con = _ro(path)
            try:
                if not _table(con, 'stops'):
                    return self.unavailable(sid, 'missing')
                rows = con.execute('SELECT gate, at, reason FROM stops ORDER BY rowid LIMIT ?', (READ_MAX_ROWS,)).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            return self.error(sid, 'unreadable')
        keys = set()
        for r in rows:
            gate = str(r['gate'] or '')
            if not gate:
                continue
            scanner, _, series = gate.partition(':')
            key = f"scannerstop:{_h('scannerstop', gate)}"
            keys.add(key)
            at = when(r['at'])
            tr = self.incidents.observe(key, 'failing', at, self.now, persist_after=1)
            if tr and tr['action'] == 'open':
                name = safe_strategy(scanner, self.secrets)
                shown = safe_symbol(series, self.secrets) if series else None
                reason = r['reason'] if isinstance(r['reason'], str) and SCANNER_STOP_REASON.match(r['reason']) else None
                self.event(sid, f"{tr['incident']['id']}:kill_latched", 'kill_latched',
                           f"Kalshi demo: early stop latched for {name or 'a scanner'}" + (f' series {shown}' if shown else '')
                           + (f' ({reason})' if reason else '') + '; its gate reads failing, so the trader sends no new '
                           'demo entries for it; only a person clears it', occurred=at, account=account, strategy=name,
                           incident=tr['incident'], incident_state='open', target='kill')
        for key in self.incidents.open_keys('scannerstop:'):
            if key not in keys:
                self.incidents.observe(key, 'ok', self.now, self.now)  # cleared by hand: resolved, no event type
        self.ok(sid)

    # -- restore fence and reconciliation

    def reconciliation(self) -> None:
        sid = 'reconciliation'
        path = self.live / 'restore-fence.jsonl'
        if not path.exists():
            return self.unavailable(sid, 'missing')
        try:
            rows, cp, truncated = _jsonl_from(path, self.cp(sid))
        except OSError:
            return self.error(sid, 'unreadable')
        last_clear = (self.checkpoints.get(sid) or {}).get('last_clear')  # the newest clear seen so far
        for raw, r in rows:
            status, at = r.get('status'), when(r.get('at'))
            key = f'log:{hashlib.sha1(raw.encode()).hexdigest()}'
            if status == 'fenced':
                self.incidents.observe('reconciliation', 'failing', at, self.now, persist_after=1)
                inc = self.incidents.current('reconciliation')
                n = r.get('problem_count') if isinstance(r.get('problem_count'), int) else None
                self.event(sid, key, 'reconciliation_blocked',
                           'Post-restore reconciliation blocked' + (f': {n} problem{"s" if n != 1 else ""}' if n is not None else '')
                           + '; entries stay fenced (details: python3 -m lab fence)', occurred=at, account='alpaca:strategy',
                           incident=inc, incident_state='open', target='fence')
            elif status in ('cleared', 'owner_cleared'):
                tr = self.incidents.observe('reconciliation', 'ok', at, self.now)
                last_clear = {'at': iso(at), 'by': 'reconciliation' if status == 'cleared' else 'owner'}
                if status == 'cleared':
                    self.event(sid, key, 'reconciliation_cleared',
                               "Post-restore reconciliation passed: the broker's positions and orders match the restored journal",
                               occurred=at, account='alpaca:strategy', incident=tr['incident'] if tr else None,
                               incident_state='resolved', target='fence')
        cp['last_clear'] = last_clear
        self.checkpoints[sid] = cp
        self.truncated |= truncated
        self.ok(sid)

    def fence(self, reader) -> None:
        sid = 'fence'
        if not self.live.is_dir():
            return self.unavailable(sid, 'missing')
        try:
            fence = (reader or _default_fence_reader)(self.live)
        except Exception:
            return self.error(sid, 'unreadable')
        if fence:
            at = when(fence.get('fenced_at')) or when(fence.get('restored_at')) if isinstance(fence, dict) else None
            tr = self.incidents.observe('fence', 'failing', at, self.now, persist_after=1)
            if tr and tr['action'] == 'open':
                unreadable = isinstance(fence, dict) and fence.get('error')
                self.event(sid, f"{tr['incident']['id']}:fence_active", 'fence_active',
                           'Post-restore entry fence active' + (' (its marker is unreadable: only the owner can clear it)'
                                                                if unreadable else '')
                           + ': orders that open or add to a position are withheld until reconciliation passes or the owner '
                           'clears it; exits, stops and kills still run', occurred=when(tr['incident']['first_at']),
                           account='alpaca:strategy', incident=tr['incident'], incident_state='open', target='fence',
                           severity='critical' if unreadable else None)
        else:
            clear = (self.checkpoints.get('reconciliation') or {}).get('last_clear') or {}
            tr = self.incidents.observe('fence', 'ok', self.now, self.now)
            if tr and tr['action'] == 'resolve':
                at = when(clear.get('at'))
                at = at if at and at >= when(tr['incident']['first_at']) else None
                by = {'reconciliation': 'by reconciliation', 'owner': 'by the owner'}.get(clear.get('by')) if at else None
                self.event(sid, f"{tr['incident']['id']}:fence_cleared", 'fence_cleared',
                           f"Post-restore entry fence cleared{' ' + by if by else ''}: entries may trade again",
                           occurred=at, account='alpaca:strategy', incident=tr['incident'], incident_state='resolved',
                           target='fence')
        self.ok(sid)

    # -- jobs and venues (cached state passed in)

    def jobs(self, jobs) -> None:
        sid = 'jobs'
        if jobs is None:
            return self.unavailable(sid, 'not_provided')
        if not isinstance(jobs, dict):
            return self.error(sid, 'bad_shape')
        for name, j in sorted(jobs.items()):
            if not (isinstance(name, str) and JOB_NAME.match(name) and isinstance(j, dict)):
                continue
            at, err = when(j.get('at')), j.get('error')
            if at is None or (isinstance(err, str) and err.startswith('not_configured')):
                continue  # not run since the restart, or no credentials here: nothing is known
            if (name == 'kalshi' and _venue_read_error(err)) or (name == 'account' and _failed_account(j)):
                continue  # the job's failed venue read reports as that venue (venue:*); its own errors report here
            status = 'ok' if err is None else 'failing'
            tr = self.incidents.observe(f'job:{name}', status, at, self.now, detail=error_class(err) if err else None)
            self._incident_event(sid, tr, 'job_failing', 'job_recovered', f'Job {name}', 'jobs', None)
        self.ok(sid)

    def venues(self, jobs) -> None:
        if jobs is None or not isinstance(jobs, dict):
            for sid in VENUE_SOURCES:
                if jobs is None:
                    self.unavailable(sid, 'not_provided')
                else:
                    self.error(sid, 'bad_shape')
            return
        # Alpaca strategy account: the account job's read (a failed read is served as {error, failed_at}).
        j = jobs.get('account') if isinstance(jobs.get('account'), dict) else {}
        self._venue_from_job('venue:alpaca-strategy', j, failed=_failed_account(j))
        # Kalshi demo: only the kalshi job's failed venue read (venue, HTTP or network error) is the venue's; code or DB
        # errors are the job's.
        k = jobs.get('kalshi') if isinstance(jobs.get('kalshi'), dict) else {}
        self._venue_from_job('venue:kalshi-demo', k, failed=_venue_read_error(k.get('error')))
        # OKX, Bybit, Binance: the venue_accounts job's reads, and the hedge job's read of its own venue.
        va = jobs.get('venue_accounts') if isinstance(jobs.get('venue_accounts'), dict) else {}
        accounts = ((va.get('value') or {}).get('accounts') if isinstance(va.get('value'), dict) else None) or {}
        hedge = jobs.get('hedge') if isinstance(jobs.get('hedge'), dict) else {}
        hv = hedge.get('value') if isinstance(hedge.get('value'), dict) else {}
        hacct = hv.get('account') if isinstance(hv.get('account'), dict) else None
        for key, sid in VENUE_ACCOUNT_KEYS.items():
            a = accounts.get(key) if isinstance(accounts, dict) else None
            if isinstance(a, dict):
                if a.get('keys') is False:
                    self.unavailable(sid, 'not_configured')
                elif a.get('error'):
                    self._venue_obs(sid, 'failing', when(a.get('failed_at')) or when(va.get('at')), error_class(a.get('error')))
                else:
                    self._venue_obs(sid, 'ok', when(a.get('at')) or when(va.get('at')), None)
            elif hv.get('venue') == key and (hacct is not None or hv.get('status') == 'skipped'):
                # The hedge job's read of its own venue: an account view, or ``status: 'skipped'`` with the read's error
                # in ``reason``.
                if hv.get('status') == 'skipped' or (hacct or {}).get('error'):
                    self._venue_obs(sid, 'failing', when(hedge.get('at')),
                                    error_class((hacct or {}).get('error') or hv.get('reason')))
                else:
                    self._venue_obs(sid, 'ok', when(hacct.get('at')) or when(hedge.get('at')), None)
            elif va.get('at') is None and hedge.get('at') is None:
                self.stale(sid, 'not_read_yet')
            else:
                self.unavailable(sid, 'not_configured')  # no job reads this account here (no keys, or the hedge is off)

    def _venue_from_job(self, sid: str, j: dict, failed: bool) -> None:
        err = j.get('error')
        if j.get('at') is None:
            return self.stale(sid, 'not_read_yet')
        if isinstance(err, str) and err.startswith('not_configured'):
            return self.unavailable(sid, 'not_configured')
        if failed:
            view = (j.get('value') or {}).get('account') if isinstance(j.get('value'), dict) else None
            at = when((view or {}).get('failed_at')) if isinstance(view, dict) else None
            return self._venue_obs(sid, 'failing', at or when(j.get('at')), error_class((view or {}).get('error') or err))
        if err is None:
            return self._venue_obs(sid, 'ok', when(j.get('at')), None)
        self.ok(sid)  # the job failed for another reason: the jobs source reports it; nothing is known of the venue

    def _venue_obs(self, sid: str, status: str, at: datetime | None, detail: str | None) -> None:
        tr = self.incidents.observe(sid, status, at, self.now, detail=detail)
        account = VENUE_SOURCES[sid]
        self._incident_event(sid, tr, 'venue_failing', 'venue_recovered', f'{self.label(account)} account read', 'venues',
                             account)
        self.ok(sid)

    def _incident_event(self, sid: str, tr: dict | None, failing: str, recovered: str, what: str, target: str,
                        account: str | None) -> None:
        if not tr:
            return
        inc = tr['incident']
        if tr['action'] == 'open':
            detail = inc.get('detail') or 'error'
            n = int(inc.get('failures') or 1)
            self.event(sid, f"{inc['id']}:{failing}", failing,
                       f"{what} failing since {_hhmm(when(inc['first_at']), self.now)} ({detail}; {n} failed "
                       f"observation{'s' if n != 1 else ''})"
                       + ('. This is the desk\'s read of the venue, not a confirmed venue outage' if failing == 'venue_failing' else ''),
                       occurred=when(inc['first_at']), account=account, incident=inc, incident_state='open', target=target)
        elif tr['action'] == 'resolve':
            at = when(tr['at'])
            self.event(sid, f"{inc['id']}:{recovered}", recovered,
                       f"{what} recovered at {_hhmm(at, self.now)} (failing since {_hhmm(when(inc['first_at']), self.now)})",
                       occurred=at, account=account, incident=inc, incident_state='resolved', target=target)

    # -- declared gaps and the sources' own health

    def unstructured(self) -> None:
        for sid, code in UNSTRUCTURED.items():
            self.unavailable(sid, code)

    def source_incidents(self) -> None:
        """A source that turned ``error`` is itself an incident (``source:<id>``): its events may be missing."""
        for sid, s in sorted(self.sources.items()):
            status = {'error': 'failing', 'ok': 'ok'}.get(s['status'])
            if status is None:
                continue
            tr = self.incidents.observe(f'source:{sid}', status, self.now, self.now, detail=s.get('error_code'))
            self._incident_event(sid, tr, 'source_failing', 'source_recovered', f'Notification source {sid}', 'jobs', None)

    # -- position incidents (critic round 3, rank 3): the account and preview values in the JOBS copy, nothing else

    def positions(self, jobs, kill_rules=None) -> None:
        """``positions:alpaca-strategy``: ``stop_near``, ``stop_through``, ``kill_near`` and ``target_unfilled`` from
        the account job's value (``lab.trading.live.status``) and the next session's plan. Judged at the account read's own
        time, so a refresh on the same read changes nothing.

        A part whose input cannot be read is not judged (its incidents neither resolve nor reopen). The parts that can
        raise a stop incident or a kill crossing and were not judged go to the checkpoint's ``unjudged`` (``stops``,
        ``marks``, ``kill_rules``, ``ai_kill``, ``kill_est``); ``position_alerts`` serves unknown, never an all-clear,
        while one of STOP_PARTS is among them and nothing critical is open. A null estimate (no current Alpaca read, a
        position without its day P&L) is only not judged."""
        sid = POSITIONS_SOURCE
        acct, at, problem = _account_input(jobs)
        if problem:
            return self._status(sid, *problem)
        live = {k: v for k, v in acct['sleeves'].items() if isinstance(v, dict)} \
            if isinstance(acct.get('sleeves'), dict) else {}
        rows = [r for r in acct['positions'] if isinstance(r, dict)]
        active: dict[str, dict] = {}
        unjudged: set[str] = set()
        plan, plan_at, plan_problem = _preview_input(jobs)
        plan_state = 'ok' if not plan_problem else 'none' if plan_problem[0] == 'unavailable' else 'unknown'
        stops_read, unpriced, close_unknown = isinstance(acct.get('stops'), dict), set(), set()
        if stops_read:
            unpriced, blind, close_unknown = self._stop_conditions(rows, acct['stops'], live, at, active,
                                                                   plan if plan_state == 'ok' else None, plan_at)
            if blind:
                unjudged.add('marks')  # a held coin under a minute stop has no usable mark: through or not is unknown
        elif rows:
            unjudged.add('stops')  # the stops in force could not be read: their incidents stay as they are
        rules, est_unknown = None, set()
        if any(_num(s.get('nav')) and _num(s.get('peak')) for s in live.values()) or AI_SLEEVE in live:
            try:
                rules = (kill_rules or _default_kill_rules)()
            except Exception:  # noqa: BLE001 - an unreadable rule list is unknown, never "no kill"
                rules = None
            if rules is None:
                unjudged.add('kill_rules')  # the kill_near incidents stay as they are
            else:
                used = self._kill_conditions(live, rules, at, active)
                est_unknown, est_failed = self._kill_estimates(acct, live, rules, used, active)
                if est_failed:
                    unjudged.add('kill_est')  # the estimate raised, its ledger unread or held: unknown, never "not near"
        kill_judged = rules is not None or 'kill_rules' not in unjudged  # no sleeve has a kill measure: nothing is near
        book = acct.get('ai_ideas') if isinstance(acct.get('ai_ideas'), dict) else {}  # lab.trading.live.ai_book_view
        ai_judged = self._ai_kill_conditions(live.get(AI_SLEEVE), book.get('killed'), plan if plan_state == 'ok' else None,
                                             rules, at, active)
        if not ai_judged and rules is not None:
            unjudged.add('ai_kill')
        unfilled_skip = self._unfilled_conditions(rows, live, at, plan if plan_state == 'ok' else None, plan_state, active)

        def judged_now(cid: str) -> bool:
            parts = cid.split(':')
            if len(parts) < 3 or parts[0] != 'pos':
                return False
            if parts[1] in ('stop_near', 'stop_through') and parts[2] == 'daily':  # a sleeve's daily-close stops
                return stops_read and len(parts) > 3 and parts[3] not in close_unknown
            if parts[1] in ('stop_near', 'stop_through'):  # a minute stop; or a coin's close stop, from before grouping
                return stops_read and not (len(parts) > 3 and parts[3] in unpriced)
            if parts[1] == 'kill_near':
                return ai_judged and kill_judged if parts[2] == _keypart(AI_SLEEVE) else kill_judged
            if parts[1] == 'kill_est':  # pos:kill_est:<sleeve>:<level>:<the session NAV's time>
                return kill_judged and len(parts) > 4 and (parts[2], parts[4]) not in est_unknown
            if parts[1] == 'unfilled':
                return parts[2] not in unfilled_skip
            return False
        self._settle(sid, active, judged_now, at)
        self.cp(sid)['unjudged'] = sorted(unjudged)
        self.ok(sid)

    def plan(self, jobs) -> None:
        """``plan:alpaca-strategy``: ``plan_change_held`` and ``stale_market_order`` from the preview plan, the account
        job's journal sleeves and its positions' stale flags. Judged at the later of the two reads' times."""
        sid = PLAN_SOURCE
        acct, a_at, problem = _account_input(jobs)
        if problem:
            return self._status(sid, *problem)
        plan, p_at, problem = _preview_input(jobs)
        if problem:
            return self._status(sid, *problem)
        live = {k: v for k, v in acct['sleeves'].items() if isinstance(v, dict)} \
            if isinstance(acct.get('sleeves'), dict) else {}
        active: dict[str, dict] = {}
        self._plan_changes(live, plan, active)
        self._stale_orders(acct['positions'], plan, a_at, active)
        self._settle(sid, active, lambda cid: cid.startswith('plan:'), max(a_at, p_at))
        self.ok(sid)

    def _settle(self, sid: str, active: dict, judged, at: datetime) -> None:
        """Edge-triggered incidents for one source's conditions: a condition seen now opens its incident (after
        ``persist`` reads) with one event; while it holds nothing is added; one judged and gone resolves (only a read
        newer than the last sighting resolves). A ``once`` scope (a coin's UTC day, a plan's session) reports at most
        once per scope; a tuple ``once`` (one scope per member) reports again only when a member not yet reported in its
        scope joins. A part not read (``judged``) keeps its incidents.

        An open incident's ``summary`` (served by ``position_alerts``) is rewritten on every read that still shows it;
        the event is immutable. ``basis``: ``'estimate'`` for a kill_near on ``alphas[].risk.live``."""
        cp = self.cp(sid)
        fired = cp.get('fired') if isinstance(cp.get('fired'), dict) else {}
        floor = self.now - FIRED_KEPT
        fired = {k: v for k, v in fired.items() if isinstance(v, str) and (when(v) or _EPOCH) >= floor}
        for cid, c in sorted(active.items()):
            once = c.get('once')
            scopes = (once,) if isinstance(once, str) else tuple(once or ())  # a grouped condition: one per member
            if scopes and all(o in fired for o in scopes) and cid not in self.incidents.records:
                continue  # reported already in its scope (every member of a grouped one)
            tr = self.incidents.observe(cid, 'failing', at, self.now, detail=c['type'], persist_after=c.get('persist', 1))
            if not (tr and tr['action'] == 'open'):
                rec = self.incidents.records.get(cid)
                if rec is not None and rec.get('notified'):  # held: its summary follows the condition, in place
                    rec['summary'] = clean_message(c['summary'], self.secrets)
                continue
            inc = tr['incident']
            self.incidents.records[cid].update(kind=c['type'], severity=c['severity'],
                                               summary=clean_message(c['summary'], self.secrets),
                                               symbol=safe_symbol(c.get('symbol'), self.secrets),
                                               strategy=safe_strategy(c.get('strategy'), self.secrets),
                                               **({'basis': c['basis']} if c.get('basis') else {}))
            for o in scopes:
                fired[o] = inc['first_at']
            self.event(sid, f"{inc['id']}:{c['type']}", c['type'], c['message'], occurred=when(inc['first_at']),
                       account='alpaca:strategy', symbol=c.get('symbol'), side=c.get('side'), strategy=c.get('strategy'),
                       incident=inc, incident_state='open', target=c['target'], severity=c['severity'],
                       status=c.get('basis'))
        for cid in [k for k in self.incidents.records if judged(k) and k not in active]:
            self.incidents.observe(cid, 'ok', at, self.now)  # cleared: resolved (no event type), or a blip dropped
        cp['fired'] = fired

    def _stop_conditions(self, rows: list, stops: dict, live: dict, at: datetime, active: dict, plan: dict | None = None,
                         plan_at: datetime | None = None) -> tuple[set, set, set]:
        """``stop_near`` and ``stop_through`` from each position row's mark (``current_price``) and the non-blocked
        stops of live sleeves on its symbol (a killed or retired sleeve's leftover exit is not live, as service
        ``position_stops``).

        Minute-checked stops are judged per coin and sleeve on the mark; a sleeve's daily-close stops are told together
        (``_close_groups``), each on its rule price (mark, or for a ``stale_quote`` row ``_rule_close``, else the stale
        mark, labelled). ``plan``: the next plan when it reads whole (else None), ``plan_at`` its job's time.

        Returns ``(unpriced, blind, close_unknown)``: symbols with no usable mark (their per-coin incidents are not
        judged), those under a live, non-blocked minute stop (critical stop_through unknown), and the sleeves
        (``_keypart``) with a daily-close stop on such a row (grouped incidents not judged)."""
        unpriced, blind, close_unknown = set(), set(), set()
        groups: dict[str, dict] = {}
        for row in rows:
            key = _symkey(row.get('symbol'))
            if not key:
                continue
            price = _num(row.get('current_price'))
            if not price or price <= 0:
                unpriced.add(key)
                if any(sleeve in live and isinstance(coins, dict) and isinstance(v, dict) and _symkey(coin) == key
                       and not v.get('blocked') and 'every minute' in str(v.get('rule') or '')
                       for sleeve, coins in stops.items() for coin, v in (coins.items() if isinstance(coins, dict) else ())):
                    blind.add(key)
                close_unknown |= {_keypart(sleeve) for sleeve, coins in stops.items() if sleeve in live
                                  and isinstance(coins, dict) for coin, v in coins.items()
                                  if isinstance(v, dict) and _symkey(coin) == key and not v.get('blocked')
                                  and 'every minute' not in str(v.get('rule') or '')}
                continue
            short = str(row.get('side') or '').lower() == 'short'
            minute, close = [], []
            for sleeve, coins in sorted(stops.items()):
                if sleeve not in live or not isinstance(coins, dict):
                    continue
                for coin, v in coins.items():
                    level = _num(v.get('stop')) if isinstance(v, dict) else None
                    if _symkey(coin) != key or not level or level <= 0 or v.get('blocked'):
                        continue
                    if 'every minute' in str(v.get('rule') or ''):
                        gap = (level - price) / price if short else (price - level) / price  # > 0: on the safe side
                        minute.append((sleeve, level, gap, coin))
                    else:
                        close.append((sleeve, level, coin))
            for sleeve, level, gap, coin in minute:
                shown = safe_symbol(coin, self.secrets) or safe_symbol(row.get('symbol'), self.secrets) or key
                name = safe_strategy(sleeve, self.secrets) or 'a sleeve'
                base = {'symbol': shown, 'strategy': sleeve, 'side': 'buy' if short else 'sell', 'target': 'positions'}
                if gap <= 0:
                    cid = f'pos:stop_through:minute:{key}:{_keypart(sleeve)}'
                    text = (f"{shown}: mark {_px(price)} at or through {name}'s minute-checked stop {_px(level)} on "
                            f"{MINUTE_THROUGH_READS} account reads, and the stop has not fired")
                    active[cid] = {
                        **base, 'type': 'stop_through', 'severity': 'actionable', 'persist': MINUTE_THROUGH_READS,
                        'summary': text, 'message': text + "; the minute check sells that sleeve's share when it fires"}
                    first = when((self.incidents.records.get(cid) or {}).get('first_at'))
                    if first and at - first >= STOP_UNFIRED:  # OWNER_ACTION['stop_through']
                        late = (f"{shown}: mark {_px(price)} at or through {name}'s minute-checked stop {_px(level)} "
                                f"since {_hhmm(first, at)}, and the stop has not fired in "
                                f"{round(STOP_UNFIRED.total_seconds() / 60)} min")
                        active[f'pos:stop_through:unfired:{key}:{_keypart(sleeve)}'] = {
                            **base, 'type': 'stop_through', 'severity': 'critical', 'summary': late,
                            'message': late + '; the bot has not sold it: check the stop job and the account'}
                    continue
                cid = f'pos:stop_near:minute:{key}:{_keypart(sleeve)}'
                if gap <= (STOP_NEAR_CLEAR if cid in self.incidents.records else STOP_NEAR):
                    text = (f"{shown}: mark {_px(price)} is {gap:.2%} {'below' if short else 'above'} {name}'s "
                            f"minute-checked stop {_px(level)}")
                    active[cid] = {**base, 'type': 'stop_near', 'severity': 'actionable', 'summary': text,
                                   'message': text + "; the minute check sells that sleeve's share at the stop"}
            stale = row.get('stale_quote') if isinstance(row.get('stale_quote'), dict) else None
            for sleeve, level, coin in close:
                rule_px, basis = price, 'mark'
                if stale is not None:
                    px = _rule_close(plan, plan_at, at, sleeve, key)
                    rule_px, basis = (px, 'preview') if px else (price, 'stale')
                g = groups.setdefault(sleeve, {'coins': 0, 'through': []})
                g['coins'] += 1
                if ((level - rule_px) / rule_px if short else (rule_px - level) / rule_px) > 0:
                    continue
                last = when(stale.get('last_trade_at')) if stale is not None else None
                g['through'].append({
                    'key': key, 'short': short, 'price': rule_px, 'basis': basis,
                    'name': _short_name(safe_symbol(coin, self.secrets) or safe_symbol(row.get('symbol'), self.secrets) or key),
                    'stale': (f'stale mark, last trade {_trade_age(at - last)} ago' if last and at >= last
                              else 'stale mark, no Alpaca trade on record' if stale is not None and
                              stale.get('last_trade_at') is None else 'stale mark')})
        self._close_groups(groups, live, at, active, plan)
        return unpriced, blind, close_unknown

    def _close_groups(self, groups: dict, live: dict, at: datetime, active: dict, plan: dict | None) -> None:
        """One ``stop_through`` per sleeve for the coins whose rule price is at or through its daily-close stop and, in
        the CLOSE_WINDOW before 00:00 UTC, one ``stop_near`` for them. Actionable: the next session sells a coin's share
        only if the close is through. The message gives how many judged coins are through, the sleeve's targets in them,
        how many the next plan exits and which not, and which were judged on a stale mark; it always fits MESSAGE_MAX
        (``_fit_close_story``: names give way to counts before a basis label is cut). The summary follows the coins
        (``_settle``); the incident clears when none is through.

        Each coin is told once per UTC day (``once``): after resolving, the incident is told again that day only when a
        coin not yet told crosses. ``symbol`` is null, ``strategy`` the sleeve."""
        day = at.date().isoformat()
        to_close = (datetime.combine(at.date(), datetime.min.time(), timezone.utc) + timedelta(days=1)) - at
        for sleeve, g in sorted(groups.items()):
            through = g['through']
            if not through:
                continue
            s = live.get(sleeve) if isinstance(live.get(sleeve), dict) else {}
            crypto = bool(s.get('notional')) or s.get('kind') == 'crypto'
            book = (s.get('notional') if crypto else s.get('shares')) or {}
            targets = {_symkey(k): _num(v) for k, v in book.items()} if isinstance(book, dict) else {}
            usd = sum(abs(targets[c['key']]) * (1.0 if crypto else c['price']) for c in through if targets.get(c['key']))
            name = safe_strategy(sleeve, self.secrets) or 'a sleeve'
            head = f"{name}: {len(through)} of {g['coins']} {'coins' if crypto else 'names'} through daily-close stops" \
                   + (f' (${usd:,.0f})' if usd else '')
            sides = {c['short'] for c in through}
            base = {'type': 'stop_through', 'severity': 'actionable', 'symbol': None, 'strategy': sleeve,
                    'side': None if len(sides) > 1 else 'buy' if True in sides else 'sell', 'target': 'positions'}
            rule = "; the next session's check sells a coin's share only if the day's close is through its stop"
            leads = [('stop_through', head)]
            if to_close <= CLOSE_WINDOW:
                minutes = int(to_close.total_seconds() // 60)
                leads.append(('stop_near', f'{head} with the close at 00:00 UTC {minutes} min away'))
            for kind, lead in leads:
                text = _fit_close_story(lead, through, plan, sleeve)
                cid = f'pos:{kind}:daily:{_keypart(sleeve)}'
                active[cid] = {**base, 'type': kind, 'once': tuple(f"{cid}:{c['key']}@{day}" for c in through),
                               'summary': text, 'message': _with(text, rule)}

    @staticmethod
    def _sleeve_kill(name: str, s: dict, rules: tuple) -> float | None:
        """A live sleeve's kill drawdown as ``alphas[].risk.kill`` reads it (``rules``: ``_default_kill_rules``)."""
        specs, incubation = rules
        spec = specs.get(name) if isinstance(specs, dict) and isinstance(specs.get(name), dict) else {}
        tier = spec.get('tier') or s.get('tier')
        return _num(spec['kill']) if 'kill' in spec else (_num(incubation) if tier == 'incubation' else None)

    def _kill_conditions(self, live: dict, rules: tuple, at: datetime, active: dict) -> dict[str, float]:
        """``kill_near``: a sleeve's model-NAV drawdown (journal ``nav``/``peak``) past 50% and 80% (both heads-ups) of
        its kill drawdown, read as ``alphas[].risk.kill`` reads it. No kill rule, NAV or drawdown: none; a killed sleeve has
        left the live sleeves. Returns each judged sleeve's share of its kill used (``risk.used``), which
        ``_kill_estimates`` skips."""
        used_by: dict[str, float] = {}
        for name, s in sorted(live.items()):
            nav, peak = _num(s.get('nav')), _num(s.get('peak'))
            if name == AI_SLEEVE or not nav or not peak or nav <= 0 or peak <= 0:
                continue  # the AI-ideas kill reads its own measure (``_ai_kill_conditions``)
            kill = self._sleeve_kill(name, s, rules)
            drawdown = round(nav / peak - 1, 6)
            if kill is None or kill >= 0 or drawdown >= 0:
                continue
            used = used_by[name] = drawdown / kill
            shown = safe_strategy(name, self.secrets) or 'a sleeve'
            when_ = when(s.get('updated'))
            for level, severity in KILL_LEVELS:
                if used < level:
                    continue
                text = f'{shown}: model NAV drawdown {drawdown:.1%} has used {used:.0%} of its {kill:.0%} kill (past {level:.0%})'
                active[f'pos:kill_near:{_keypart(name)}:{round(level * 100)}'] = {
                    'type': 'kill_near', 'severity': severity, 'strategy': name, 'target': 'kill', 'summary': text,
                    'message': text + (f'; NAV as of {_hhmm(when_, self.now)}' if when_ else '')
                               + f'; at {kill:.0%} the kill latches and flattens the sleeve'}
        return used_by

    def _kill_estimates(self, acct: dict, live: dict, rules: tuple, used_by: dict, active: dict) -> tuple[set, bool]:
        """``kill_near`` on the estimate: between sessions the journal NAV does not move (crypto: daily at 00:10 UTC),
        so this computes ``alphas[].risk.live`` with the same lab.desk.alphas function and inputs as ``alphas.sleeve_alpha``
        (``_estimate``). Past 50% and past 80% actionable; a level the rule's own reading passes is not told
        again. Keyed by the session NAV it moves (``pos:kill_est:<sleeve>:<level>:<NAV time>``); resolves on a newer
        session NAV or once more than KILL_EST_CLEAR of the kill under its level. Labelled ``basis``/``status``
        ``'estimate'``; the message says 'estimated' with its time and basis (paper day P&L, plus ``realized_since_usd``
        when it rounds to $1+). The kill rule itself never reads it.

        Returns ``(unknown, failed)``. ``unknown``: ``(sleeve keypart, NAV stamp)`` pairs not computable (a legitimate
        null, not judged). ``failed``: computing raised, the fill ledger could not be read (read directly, since
        ``alphas.ledger_fills`` would turn an error into a null and an all-clear), or the estimate is held
        (KILL_EST_HELD: ``alphas.live_risk`` null while ``_open_legs`` gives one, i.e. the realized part since the NAV
        point is unknown). Failed is logged and recorded as ``kill_est`` in ``unjudged``, so the alert reads unknown,
        never clear; an open estimate incident stays open."""
        unknown: set = set()
        setup_error, failed = None, {}  # sleeve -> the exception class (or the unread ledger, or held) keeping it out
        todo = []  # (name, journal sleeve, kill, NAV point) of the sleeves with an estimate
        for name, s in sorted(live.items()):
            kill, nav_at = self._sleeve_kill(name, s, rules), when(s.get('updated'))
            if name == AI_SLEEVE or kill is None or kill >= 0 or nav_at is None:
                continue  # the AI-ideas sleeve serves no estimate (risk.live null), and a sleeve with no kill has none
            todo.append((name, s, kill, nav_at))
        try:
            from lab.desk import alphas, book  # read-only: the estimate's own functions
            targets = {n: {'targets': (s.get('notional') if bool(s.get('notional')) or s.get('kind') == 'crypto'
                                       else s.get('shares')) or {}} for n, s in live.items()}  # service slim_sleeves
            items = book.holdings(acct.get('positions'), targets, None, None, None, None)
            shared = getattr(alphas, 'live_risk', None)  # #747: the one entry point the desk and the bell share
            fills = self._estimate_fills(todo) if shared and todo else None
        except Exception as exc:  # noqa: BLE001 - no estimate: nothing near on it, nothing cleared, and unknown
            alphas = items = shared = fills = None
            setup_error = exc
        for name, s, kill, nav_at in todo:
            stamp = _stamp(nav_at)
            est = None
            if setup_error is not None:
                failed[name] = type(setup_error).__name__
            elif shared and fills is None:
                failed[name] = 'the fill ledger not read'  # its realized part cannot be told: unknown, never null
            else:
                try:
                    est = self._estimate(alphas, shared, name, s, kill, items, acct.get('account'), fills)
                    if est is None and shared and self._open_legs(alphas, name, s, kill, items, acct.get('account')):
                        failed[name] = KILL_EST_HELD  # null on its realized part alone: unknown, never a null estimate
                except Exception as exc:  # noqa: BLE001 - an error, not a null estimate: unknown to the alert class
                    failed[name] = type(exc).__name__
            used, drawdown = (_num(est.get('used_est')), _num(est.get('drawdown_est'))) if isinstance(est, dict) \
                else (None, None)
            if used is None or drawdown is None:
                unknown.add((_keypart(name), stamp))
                continue
            shown = safe_strategy(name, self.secrets) or 'a sleeve'
            est_at, realized = when(est.get('at')), _num(est.get('realized_since_usd'))
            moved = "the sleeve's paper day P&L" + (
                f" and {'-' if realized < 0 else ''}${abs(realized):,.0f} realized since" if realized and round(realized)
                else '')
            for level, severity in KILL_LEVELS:
                cid = f'pos:kill_est:{_keypart(name)}:{round(level * 100)}:{stamp}'
                if used_by.get(name, 0.0) >= level or \
                        used < (level - KILL_EST_CLEAR if cid in self.incidents.records else level):
                    continue
                text = (f'{shown}: estimated drawdown {drawdown:.1%} has used {used:.0%} of its {kill:.0%} kill (past '
                        f'{level:.0%}); estimate at {_hhmm(est_at, self.now)}')
                active[cid] = {
                    'type': 'kill_near', 'severity': severity, 'strategy': name, 'target': 'kill', 'basis': 'estimate',
                    'summary': text,
                    'message': text + f', from the model NAV of {_hhmm(nav_at, self.now)} moved by {moved}; the kill '
                                      'rule checks only at the session, on closes'}
        if failed:
            log.warning('notifications: the kill estimate could not be computed for %s; their kill_near on it is not '
                        'judged', ', '.join(f"{safe_strategy(k, self.secrets) or 'a sleeve'} ({v})"
                                            for k, v in sorted(failed.items())))
        return unknown, bool(failed)

    @staticmethod
    def _estimate_fills(todo: list) -> list | None:
        """The fill ledger the estimate's realized part reads: ``lab.accounting.ledger.sleeve_fills`` since the earliest NAV point
        of the sleeves in ``todo``. Read directly, not via ``alphas.ledger_fills`` (which turns errors into None): an
        error raises and None (no or unreadable ledger) is unread, both unknown to the caller."""
        from lab.accounting import ledger
        return ledger.sleeve_fills(min(todo, key=lambda x: x[3])[1].get('updated'))

    @staticmethod
    def _estimate(alphas, shared, name: str, s: dict, kill: float, items, account, fills) -> dict | None:
        """``alphas[].risk.live`` of sleeve ``name`` as ``alphas.sleeve_alpha`` computes it, on journal record ``s``.
        With ``shared`` (``alphas.live_risk``, #747): open legs' paper day P&L plus what the sleeve realized since its
        NAV point, from ``fills``; otherwise ``alphas.risk_live`` on the open legs' day P&L."""
        if shared:
            return shared(name, s, kill, items, account, fills=fills, journal=s)
        return alphas.risk_live(s.get('nav'), s.get('peak'), kill, alphas.money(items, name)['today_pl'],
                                s.get('capital'), account)

    @staticmethod
    def _open_legs(alphas, name: str, s: dict, kill: float, items, account) -> dict | None:
        """With #747 only: the estimate on the rule's inputs with nothing realized since the NAV point, so a null from
        ``alphas.live_risk`` can be told apart. Null here is a legitimate null; a value here means the realized part
        could not be told, so the estimate is held (unknown, never clear)."""
        return alphas.risk_live(s.get('nav'), s.get('peak'), kill, alphas.money(items, name)['today_pl'],
                                s.get('capital'), account, realized=0.0)

    def _ai_kill_conditions(self, sleeve, latch, plan: dict | None, rules, at: datetime, active: dict) -> bool:
        """``kill_near`` for the AI-ideas sleeve: ``(realized + unrealized) / budget`` from the plan's ``ai_ideas``
        (lab/trading/live_ai.py ``refresh_ai_sleeve``) against ``rules`` (lab.trading.live.ai_limits' ``kill_drawdown``). Past 50% and
        past 80% actionable. Returns whether it was judged (not without the sleeve's numbers or the rules). No
        AI sleeve, or a latched one, has nothing near a kill.

        The latch is the account value's ``ai_ideas.killed`` (``latch``), never the plan's: the hourly preview runs on a
        journal copy and can read killed hours before the journal latches; until then the measure is judged as
        before."""
        if not isinstance(sleeve, dict) or latch:
            return True
        if plan is None or rules is None:
            return False
        ai = plan.get('ai_ideas') if isinstance(plan.get('ai_ideas'), dict) else None
        if ai is None:
            return False
        budget, realized, unrealized = _num(ai.get('budget')), _num(ai.get('realized')), _num(ai.get('unrealized'))
        if not budget or budget <= 0 or realized is None or unrealized is None:
            return False
        spec = rules[0].get(AI_SLEEVE) if isinstance(rules[0], dict) and isinstance(rules[0].get(AI_SLEEVE), dict) else {}
        kill = _num(spec.get('kill'))
        drawdown = round((realized + unrealized) / budget, 6)
        if kill is None or kill >= 0 or drawdown >= 0:
            return True
        used = drawdown / kill
        computed = when(plan.get('computed_at'))
        for level, severity in KILL_LEVELS:
            if used < level:
                continue
            text = (f'{AI_SLEEVE}: net P&L of its closed and open ideas is {drawdown:.1%} of its budget, {used:.0%} of its '
                    f'{kill:.0%} kill (past {level:.0%})')
            active[f'pos:kill_near:{_keypart(AI_SLEEVE)}:{round(level * 100)}'] = {
                'type': 'kill_near', 'severity': severity, 'strategy': AI_SLEEVE, 'target': 'kill', 'summary': text,
                'message': text + (f'; plan as of {_hhmm(computed, self.now)}' if computed else '')
                           + f'; at {kill:.0%} the kill latches and no new ideas are opened'}
        return True

    def _unfilled_conditions(self, rows: list, live: dict, at: datetime, plan: dict | None, plan_state: str,
                             active: dict) -> set:
        """``target_unfilled``: a symbol the live sleeves target (net ``shares``, or ``notional`` for crypto) that the
        broker does not hold in that direction for more than one session: unheld after two of those sleeves' sessions
        (``updated``), or unheld UNFILLED_GRACE after the last one while the next plan still targets it but sends no
        order.

        Returns the symbol keys not judged (incidents neither resolve nor reopen): a target inside UNFILLED_GRACE (or
        with no session time), whose unheld-session memory is carried; and one unheld after one session while
        ``plan_state`` is 'unknown' (failed, restored, not run, or pre-session plan). ``plan_state`` 'none' (no preview
        job): two-session rule only."""
        cp = self.cp(POSITIONS_SOURCE)
        before = cp.get('unheld') if isinstance(cp.get('unheld'), dict) else {}
        held: dict[str, float] = {}
        for r in rows:
            q = _num(r.get('qty'))
            if q and _symkey(r.get('symbol')):
                held[_symkey(r['symbol'])] = held.get(_symkey(r['symbol']), 0.0) + q
        targets: dict[str, dict] = {}
        for name, s in sorted(live.items()):
            crypto = bool(s.get('notional')) or s.get('kind') == 'crypto'
            book = (s.get('notional') if crypto else s.get('shares')) or {}
            for sym, v in (book.items() if isinstance(book, dict) else ()):
                x, key = _num(v), _symkey(sym)
                if not x or not key:
                    continue
                t = targets.setdefault(key, {'symbol': sym, 'crypto': crypto, 'sleeves': {}, 'session': None})
                t['sleeves'][name] = t['sleeves'].get(name, 0.0) + x
                updated = when(s.get('updated'))
                if updated and (t['session'] is None or updated > t['session']):
                    t['session'] = updated
        planned = _plan_targets(plan) if plan is not None else None
        unheld, skip = {}, set()
        for key, t in sorted(targets.items()):
            total = sum(t['sleeves'].values())
            q = held.get(key, 0.0)
            if abs(total) < 1e-9 or (q and (q > 0) == (total > 0)):
                continue  # no net target, or held in its direction: judged, nothing to tell
            seen = [x for x in (before.get(key) or []) if isinstance(x, str)]
            if t['session'] is None or at - t['session'] < UNFILLED_GRACE:
                skip.add(key)  # its session's orders may still be filling: not judged, and what it remembers is kept
                if seen:
                    unheld[key] = seen
                continue
            unheld[key] = sorted(set(seen) | {iso(t['session'])})[-3:]
            side = 'buy' if total > 0 else 'sell'
            if len(unheld[key]) < 2:  # one session: only the next session's plan can say it will not fill there either
                computed = when(plan.get('computed_at')) if planned is not None else None
                if plan_state == 'unknown' or (planned is not None and (
                        plan.get('status') != 'preview' or computed is None or computed <= t['session'])):
                    skip.add(key)  # the plan cannot be read, or does not speak for the next session: unknown
                    continue
                aim, orders, _ = planned.get(key, (0.0, set(), None)) if planned is not None else (0.0, set(), None)
                if not (aim and (aim > 0) == (total > 0) and side not in orders):
                    continue
            shown = safe_symbol(t['symbol'], self.secrets) or key
            owners = [safe_strategy(n_, self.secrets) or 'a sleeve' for n_ in t['sleeves']]
            amount = f'${_fmt(abs(total), 8)}' if t['crypto'] else f'{_fmt(total, 8)} shares'
            text = f"{shown}: the target of {' and '.join(owners)} ({amount}) is not held by the broker"
            if len(unheld[key]) >= 2:
                text += f" after {len(unheld[key])} of its sessions (since {_hhmm(when(unheld[key][0]), self.now)})"
            else:
                text += (f" after its session at {_hhmm(t['session'], self.now)}, and the plan for the "
                         f"{_session_label(planned[key][2])} session sends no {side} for it")
            active[f'pos:unfilled:{key}'] = {
                'type': 'target_unfilled', 'severity': 'actionable', 'symbol': shown, 'side': side, 'target': 'positions',
                'strategy': next(iter(t['sleeves'])) if len(t['sleeves']) == 1 else None, 'summary': text,
                'message': text}
        cp['unheld'] = unheld
        return skip

    def _plan_changes(self, live: dict, plan: dict, active: dict) -> None:
        """``plan_change_held``: the next session's plan flips or exits what a sleeve holds (by sign), per sleeve and
        symbol, once per session. A sleeve the plan does not size is not judged; a crypto plan on the unfinished daily
        bar says it is provisional."""
        crypto_part = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
        provisional = _bar_open(crypto_part.get('sleeves'), when(plan.get('computed_at')))
        for sleeves, session_at, field, crypto in ((plan.get('sleeves'), plan.get('session_at'), 'shares', False),
                                                   (crypto_part.get('sleeves'), crypto_part.get('session_at'), 'notional',
                                                    True)):
            session = when(session_at)
            if not isinstance(sleeves, dict) or session is None:
                continue
            for name, ps in sorted(sleeves.items()):
                s = live.get(name)
                if not isinstance(ps, dict) or not isinstance(s, dict) or not isinstance(ps.get(field), dict):
                    continue
                held_crypto = bool(s.get('notional')) or s.get('kind') == 'crypto'
                book = (s.get('notional') if held_crypto else s.get('shares')) or {}
                new_by = {_symkey(k): _num(v) or 0.0 for k, v in ps[field].items()}
                stopped = {_symkey(x) for x in ps.get('stopped') or [] if isinstance(x, str)}
                for sym, v in sorted(book.items() if isinstance(book, dict) else ()):
                    old, key = _num(v), _symkey(sym)
                    if not old or not key:
                        continue
                    new = new_by.get(key, 0.0)
                    if new and (new > 0) == (old > 0):
                        continue
                    kind = 'flips' if new else 'exits'
                    shown = safe_symbol(sym, self.secrets) or key
                    sleeve = safe_strategy(name, self.secrets) or 'a sleeve'
                    unit = (lambda x: f'${x:,.2f}') if crypto else (lambda x: f'{x:+g} shares')
                    change = f'from {unit(old)} to {unit(new)}' if new else f'(held: {unit(old)})'
                    text = (f'{sleeve}: the plan {kind} {shown} {change} at the {_session_label(session_at)} session'
                            + (' (stopped out)' if key in stopped else ''))
                    if crypto and provisional:
                        text += '; provisional: priced on the unfinished daily bar, decided at the session on the closed bar'
                    cid = f'plan:{kind}:{_keypart(name)}:{key}:{_stamp(session)}'
                    active[cid] = {'type': 'plan_change_held', 'severity': 'actionable', 'symbol': shown, 'strategy': name,
                                   'side': 'sell' if new < old else 'buy', 'target': 'plan', 'once': cid,
                                   'summary': text, 'message': text}

    def _stale_orders(self, rows: list, plan: dict, at: datetime, active: dict) -> None:
        """``stale_market_order``: a planned market order on a coin flagged ``stale_quote`` (no Alpaca trade for more
        than STALE_TRADE at the account read, or ``last_trade_at`` null). The flag fails open, so an unflagged coin is
        not claimed fresh. Only held coins carry the flag; orders on unheld coins or ETFs are not judged."""
        last_trade: dict[str, datetime | None] = {}
        for r in rows:
            if isinstance(r, dict) and r.get('asset_class') == 'crypto' and isinstance(r.get('stale_quote'), dict):
                raw, key = r['stale_quote'].get('last_trade_at'), _symkey(r.get('symbol'))
                t = when(raw)
                if key and (t or raw is None):  # an unreadable time is unknown; null is "no Alpaca trade"
                    last_trade[key] = t
        crypto_part = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
        for orders, session_at in ((plan.get('orders'), plan.get('session_at')),
                                   (crypto_part.get('orders'), crypto_part.get('session_at'))):
            session = when(session_at)
            for o in orders if isinstance(orders, list) and session else ():
                if not isinstance(o, dict) or o.get('type') != 'market':
                    continue
                key = _symkey(o.get('symbol'))
                if key not in last_trade:
                    continue  # not flagged, or not held: not judged
                last = last_trade[key]
                if last is not None and at - last <= STALE_TRADE:
                    continue
                shown = safe_symbol(o.get('symbol'), self.secrets) or key
                side = o.get('side') if o.get('side') in SIDES else None
                size = _fmt(o['qty'], 6) if _num(o.get('qty')) else f"${_fmt(o.get('notional'), 8)}" \
                    if _num(o.get('notional')) else ''
                text = (f"Planned market {side or 'order'} {size} {shown} at the {_session_label(session_at)} session "
                        + (f'goes into a book with no Alpaca trade for {_age(at - last)} (last trade '
                           f'{_hhmm(last, self.now)})' if last else 'goes into a book with no Alpaca trade on record'))
                cid = f'plan:stale:{key}:{_stamp(session)}'
                active[cid] = {'type': 'stale_market_order', 'severity': 'actionable', 'symbol': shown, 'side': side,
                               'target': 'plan', 'once': cid, 'summary': ' '.join(text.split()),
                               'message': ' '.join(text.split())}


def _cid_tag(cid) -> str:
    """lab.accounting.ledger._alpaca_tag's rule: the bot's orders carry ``lab-`` client ids, execution probes ``probe-``."""
    cid = str(cid or '')
    return 'strategy' if cid.startswith('lab-') else 'probe' if cid.startswith('probe-') else 'other'


def _failed_account(j: dict) -> bool:
    """Whether the account job's failure is its Alpaca read (a served ``{error, failed_at}`` view, #129)."""
    value = j.get('value') if isinstance(j, dict) else None
    view = value.get('account') if isinstance(value, dict) else None
    return j.get('error') is not None and isinstance(view, dict) and bool(view.get('error'))


# ------------------------------------------------------------------ position incidents: inputs and wording

def _symkey(symbol) -> str:
    """A symbol as one key across the journal ('ETH/USD'), the broker ('ETHUSD') and the plan: no '/', upper case. A
    value of another shape becomes a hash, so an incident key in the store never holds raw text."""
    key = str(symbol or '').replace('/', '').strip().upper()
    return key if not key or re.fullmatch(r'[A-Z0-9._-]{1,48}', key) else 'H-' + _h('symbol', key, n=12)


def _keypart(name) -> str:
    """A sleeve's name in an incident key: the name when it is a safe id, else a hash (as ``_Run.kill`` keys a
    latch)."""
    return safe_strategy(name) or 'h-' + _h('sleeve', name, n=12)


def _job_input(jobs, name: str) -> tuple[dict | None, datetime | None, tuple | None]:
    """(value, at, problem) of one job in the JOBS copy: its value and run time, or the positions sources' (status,
    error_code) when it cannot be judged: not handed over, not run in this process (a restored value is not a run), not
    configured, or failed."""
    if jobs is None:
        return None, None, ('unavailable', 'not_provided')
    if not isinstance(jobs, dict):
        return None, None, ('error', 'bad_shape')
    j = jobs.get(name)
    if not isinstance(j, dict):
        return None, None, ('unavailable', 'not_provided')
    err = j.get('error')
    if isinstance(err, str) and err.startswith('not_configured'):
        return None, None, ('unavailable', 'not_configured')
    at = when(j.get('at'))
    if at is None or j.get('restored'):
        return None, None, ('stale', 'not_read_yet')
    if err is not None or not isinstance(j.get('value'), dict):
        return None, at, ('stale', 'not_refreshed')  # a failed run: the jobs and venue sources report it
    return j['value'], at, None


def _account_input(jobs) -> tuple[dict | None, datetime | None, tuple | None]:
    """The account job's value (``lab.trading.live.status``) when it is a whole, current read: positions and sleeves."""
    value, at, problem = _job_input(jobs, 'account')
    if problem:
        return value, at, problem
    if value.get('configured') is False:
        return None, None, ('unavailable', 'not_configured')
    account = value.get('account')
    if (isinstance(account, dict) and account.get('status') == 'failed') or value.get('error') \
            or not isinstance(value.get('positions'), list):
        return None, at, ('stale', 'not_refreshed')  # a failed Alpaca read: venue:alpaca-strategy reports it
    return value, at, None


def _preview_input(jobs) -> tuple[dict | None, datetime | None, tuple | None]:
    """The preview job's plan (``lab.trading.live.preview``). A plan that is not a preview (``no_upcoming_session``) plans
    nothing; one without credentials is not configured."""
    value, at, problem = _job_input(jobs, 'preview')
    if problem:
        return value, at, problem
    if value.get('status') == 'not_configured':
        return None, None, ('unavailable', 'not_configured')
    return value, at, None


def _default_kill_rules():
    """``(specs, incubation kill)``: each live sleeve's kill as ``alphas[].risk.kill`` reads it (lab/desk/alphas.py
    ``sleeve_specs``, with the incubation kill as fallback) and the AI-ideas sleeve's (``lab.trading.live.ai_limits``). None
    when the list cannot be read, so no kill_near incident changes."""
    from lab.trading import live  # imported on use, read-only: the kill thresholds only
    from lab.research import registry
    from lab.desk import alphas
    specs = alphas.sleeve_specs()
    if not specs and ('failed', 'specs') in alphas._CACHE:
        return None
    return ({**specs, AI_SLEEVE: {'tier': 'ai', 'kill': live.ai_limits()['kill_drawdown']}},
            registry.INCUBATION['kill_drawdown'])


def _plan_targets(plan: dict) -> dict[str, tuple]:
    """``{symbol key: (the plan's net target, {order sides planned}, session_at)}`` over the next session's sleeves:
    the US session's ``shares`` and the crypto session's ``notional``."""
    out: dict[str, list] = {}
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    for sleeves, orders, session_at, field in ((plan.get('sleeves'), plan.get('orders'), plan.get('session_at'), 'shares'),
                                               (crypto.get('sleeves'), crypto.get('orders'), crypto.get('session_at'),
                                                'notional')):
        for s in (sleeves.values() if isinstance(sleeves, dict) else ()):
            book = s.get(field) if isinstance(s, dict) else None
            for sym, v in (book.items() if isinstance(book, dict) else ()):
                entry = out.setdefault(_symkey(sym), [0.0, set(), session_at])
                entry[0] += _num(v) or 0.0
        for o in (orders if isinstance(orders, list) else ()):
            if isinstance(o, dict) and o.get('side') in SIDES:
                out.setdefault(_symkey(o.get('symbol')), [0.0, set(), session_at])[1].add(o['side'])
    return {k: tuple(v) for k, v in out.items()}


def _bar_open(sleeves, computed_at: datetime | None) -> bool:
    """Whether a crypto plan was priced on an unfinished daily bar: its sleeves' newest ``data_through`` (a UTC date)
    had not closed (the next 00:00 UTC) when the plan was computed (terminal/service.py ``crypto_bar``)."""
    days = []
    for s in (sleeves.values() if isinstance(sleeves, dict) else ()):
        try:
            days.append(datetime.strptime(str((s or {}).get('data_through'))[:10], '%Y-%m-%d'))
        except (AttributeError, ValueError):
            continue
    if not days or computed_at is None:
        return False
    return computed_at < max(days).replace(tzinfo=timezone.utc) + timedelta(days=1)


def _session_label(session_at) -> str:
    """'Fri 10:00 ET' for a US session (an Eastern offset), 'Fri 00:10 UTC' otherwise."""
    if not isinstance(session_at, str):
        return 'next'
    try:
        t = datetime.fromisoformat(session_at.strip().replace('Z', '+00:00'))
    except ValueError:
        return 'next'
    offset = t.utcoffset()
    if offset in (timedelta(hours=-4), timedelta(hours=-5)):
        return t.strftime('%a %H:%M ET')
    t = t.astimezone(timezone.utc) if t.tzinfo else t
    return t.strftime('%a %H:%M UTC')


def _px(v) -> str:
    """A price for a message: thousands separated from 1,000 up, else at most 6 significant digits."""
    x = _num(v)
    if x is None:
        return '?'
    return f'{x:,.2f}' if abs(x) >= 1000 else _fmt(x, 6)


def _age(d: timedelta) -> str:
    minutes = int(d.total_seconds() // 60)
    return f'{minutes // 60} h' if minutes >= 120 else f'{minutes} min'


def _trade_age(d: timedelta) -> str:
    """How long ago a coin last traded, rounded as lab.trading.live's stale flag words it (``_age_text``: '3 h', '95 min'), so
    the bell and the flag's ``reason`` give one age."""
    return f'{d.total_seconds() / 3600:.0f} h' if d >= timedelta(hours=2) else f'{d.total_seconds() / 60:.0f} min'


def _short_name(symbol: str) -> str:
    """A coin as a grouped message names it: 'ADA/USD' -> 'ADA'."""
    return symbol[:-4] if symbol.endswith('/USD') and len(symbol) > 4 else symbol


def _names(names: list[str], shown: int = NAMES_SHOWN) -> str:
    """'ADA, BONK', or the first ``shown`` and '+n more'."""
    return ', '.join(names[:shown]) + (f' +{len(names) - shown} more' if len(names) > shown else '')


# Grouped close-stop detail levels, fullest first: (unexited coins named, stale marks named with age, preview-close
# coins named). ``_fit_close_story`` takes the first that fits MESSAGE_MAX, so a basis label is never cut; unexited
# coins are named longest.
CLOSE_STORY_LEVELS = ((NAMES_SHOWN, 3, NAMES_SHOWN), (NAMES_SHOWN, 3, 3), (NAMES_SHOWN, 3, 2), (NAMES_SHOWN, 3, 1),
                      (NAMES_SHOWN, 3, 0), (NAMES_SHOWN, 2, 0), (NAMES_SHOWN, 1, 0), (NAMES_SHOWN, 0, 0), (3, 0, 0),
                      (2, 0, 0), (1, 0, 0), (0, 0, 0))


def _close_story_tail(through: list[dict], plan, sleeve: str, shown: int, stale_shown: int, closes_shown: int) -> str:
    """The tail of a grouped close-stop message: the next plan's exits of the coins through, coins judged on a stale
    mark and coins on the preview's close, naming up to ``shown``, ``stale_shown`` (with last-trade age) and
    ``closes_shown`` coins (0: counts only)."""
    ps, field, session_at = _plan_sleeve(plan, sleeve)
    if ps is not None:
        planned = {_symkey(k): _num(v) or 0.0 for k, v in ps[field].items()}
        kept = [c for c in through if planned.get(c['key']) and (planned[c['key']] > 0) != c['short']]
        label = _session_label(session_at)
        left = f" ({_names([c['name'] for c in kept], shown)})" if shown else ''
        tail = (f': all in the {label} plan' if not kept else f': none in the {label} plan{left}'
                if len(kept) == len(through) else f': {len(through) - len(kept)} in the {label} plan, {len(kept)} not in '
                                                  f'it{left}')
    else:
        tail = "; the next session's plan " + ('could not be read' if plan is None else 'does not size this sleeve')
    marks = [c for c in through if c['basis'] == 'stale']
    if marks and stale_shown:
        tail += '; ' + ', '.join(f"{c['name']} ({c['stale']})" for c in marks[:stale_shown]) \
                + (f' and {len(marks) - stale_shown} more on stale marks' if len(marks) > stale_shown else '')
    elif marks:
        tail += f"; {len(marks)} on {'stale marks' if len(marks) > 1 else 'a stale mark'}"
    closes = [c['name'] for c in through if c['basis'] == 'preview']
    if closes:
        tail += f"; {_names(closes, closes_shown) if closes_shown else len(closes)} on the preview's close " \
                f"(stale mark{'s' if len(closes) > 1 else ''})"
    return tail


def _fit_close_story(lead: str, through: list[dict], plan, sleeve: str) -> str:
    """``lead`` and its tail at the fullest ``CLOSE_STORY_LEVELS`` level that fits MESSAGE_MAX whole (review of #745,
    F3: the close window's lead is longer, and cutting the text cut the stale-mark labels first)."""
    text = lead
    for shown, stale_shown, closes_shown in CLOSE_STORY_LEVELS:
        text = lead + _close_story_tail(through, plan, sleeve, shown, stale_shown, closes_shown)
        if len(' '.join(text.split())) <= MESSAGE_MAX:
            break
    return text


def _with(text: str, extra: str) -> str:
    """``text`` and ``extra`` when both fit in a message, else ``text`` alone (never ``text`` cut short)."""
    return text + extra if len(' '.join((text + extra).split())) <= MESSAGE_MAX else text


def _plan_sleeve(plan, sleeve) -> tuple[dict | None, str | None, str | None]:
    """The next session's plan for ``sleeve``: ``(its sizing, the field that holds it, the session's time)``, the crypto
    session's ``notional`` or the US session's ``shares``; Nones when no plan was read or it does not size the
    sleeve."""
    if not isinstance(plan, dict):
        return None, None, None
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    for part, field in ((crypto, 'notional'), (plan, 'shares')):
        ps = (part.get('sleeves') if isinstance(part.get('sleeves'), dict) else {}).get(sleeve)
        if isinstance(ps, dict) and isinstance(ps.get(field), dict) and when(part.get('session_at')):
            return ps, field, part.get('session_at')
    return None, None, None


def _rule_close(plan, plan_at: datetime | None, at: datetime, sleeve: str, key: str) -> float | None:
    """The price a daily-close stop's rule reads for symbol ``key``: an ``explain[coin].close`` of the next plan, when
    finite, above 0 and computed (``computed_at``, else ``plan_at``) at most RULE_PRICE_AGE before the account read
    ``at``. None otherwise (the mark is then the price, labelled stale where it is).

    Order, first usable wins: ``sleeve``'s entry in the crypto plan (``crypto.sleeves[sleeve]``), then the US plan
    (``sleeves[sleeve]``), then every other sleeve's, crypto first, by name. Every ``explain`` close is the same last
    completed daily close, so another sleeve's close is valid for a coin outside this sleeve's entry."""
    if not isinstance(plan, dict):
        return None
    computed = when(plan.get('computed_at')) or plan_at
    if computed is None or at - computed > RULE_PRICE_AGE:
        return None
    crypto = plan.get('crypto') if isinstance(plan.get('crypto'), dict) else {}
    parts = [p['sleeves'] for p in (crypto, plan) if isinstance(p.get('sleeves'), dict)]
    ordered = [ps[sleeve] for ps in parts if isinstance(ps.get(sleeve), dict)] + \
              [v for ps in parts for n, v in sorted(ps.items()) if n != sleeve and isinstance(v, dict)]
    for ps in ordered:
        explain = ps.get('explain')
        for coin, e in (explain.items() if isinstance(explain, dict) else ()):
            close = _num(e.get('close')) if isinstance(e, dict) and _symkey(coin) == key else None
            if close and close > 0:
                return close
    return None


def refresh(jobs: dict | None = None, *, live_dir: Path | str | None = None, store_dir: Path | str | None = None,
            now: datetime | None = None, service_env: str | None = None, fence_reader=None, kill_rules=None) -> dict:
    """Read every source once, append new events and save the store's state. Reads local files and ``jobs`` only; no
    network, no broker. ``now`` pins the clock (tests); otherwise sources are read at run start and events stamped at
    save (``Store.append``). A source that raises (``_Run.guarded``) serves ``error`` / ``unreadable`` with its
    checkpoint unchanged; the others save as usual. ``kill_rules`` (tests) replaces ``_default_kill_rules``. Returns
    ``{added, observed_at, sources: {id: status}, open_incidents, skipped}`` (``skipped``: unreadable rows per
    source)."""
    clock = (lambda: now) if now is not None else utcnow
    now = (now or utcnow()).astimezone(timezone.utc)
    live = Path(live_dir) if live_dir else default_live_dir()
    store = Store(store_dir or default_store_dir(live))
    if service_env is None:
        from lab.trading import safety
        service_env = safety.env()
    if service_env not in SERVICE_ENVS:
        raise ValueError(f'service_env is one of {SERVICE_ENVS}')
    with _LOCK:
        state = store.load_state() or {'schema': STORE_SCHEMA, 'created_at': iso_us(now)}
        state.setdefault('created_at', iso_us(now))
        seen = store.seen_ids()
        run = _Run(live, now, service_env, store.salt(), state, seen)
        # The split records go before the fills, so a fill in this refresh finds its order's client id (F9).
        steps = (
            (run.activity, ('activity',)),
            (run.alpaca_orders, ('orders:alpaca-strategy',)),
            (run.ledger, ('ledger:alpaca-strategy', 'ledger:kalshi-demo')),
            (run.perps_fills, tuple(sid for sid, _ in PERPS_FILLS.values())),
            (run.alpaca_settled, ('settlements:alpaca-strategy',)),
            (run.kalshi_orders, ('orders:kalshi-demo',)),
            (run.protection, ('protection',)),
            (run.kill, ('kill',)),
            (run.scanner_stops, ('kill:kalshi-demo',)),
            (run.reconciliation, ('reconciliation',)),
            (lambda: run.fence(fence_reader), ('fence',)),
            (lambda: run.jobs(jobs), ('jobs',)),
            (lambda: run.venues(jobs), tuple(VENUE_SOURCES)),
            (lambda: run.positions(jobs, kill_rules), (POSITIONS_SOURCE,)),
            (lambda: run.plan(jobs), (PLAN_SOURCE,)),
            (run.unstructured, tuple(UNSTRUCTURED)),
        )
        for step, sids in steps:
            run.guarded(step, sids)
        run.guarded(run.source_incidents, ())
        new, ids = [], set()
        for e in sorted(run.events, key=lambda e: (e['occurred_at'] or e['observed_at'], e['id'])):
            if e['id'] not in seen and e['id'] not in ids:
                ids.add(e['id'])
                new.append(e)
        dropped, stamp = store.append(new, clock)  # stamped here: observed_at is the time of the save
        coverage = state.get('coverage') if isinstance(state.get('coverage'), dict) else {}
        state.update(run.incidents.to_state(), sources=run.sources, checkpoints=run.checkpoints, refreshed_at=iso(now),
                     service_env=service_env, order_index=run.order_index, broker_index=run.broker_index,
                     coverage={'truncated': bool(coverage.get('truncated')) or dropped or run.truncated})
        store.save_state(state)
    return {'added': len(new), 'observed_at': stamp, 'sources': {k: v['status'] for k, v in sorted(run.sources.items())},
            'open_incidents': len(run.incidents.open_keys()), 'skipped': dict(run.skipped)}


# ------------------------------------------------------------------ the query (GET /api/notifications, step 2)

def _encode_cursor(e: dict) -> str:
    raw = json.dumps([e['observed_at'], e['id']], separators=(',', ':')).encode()
    return 'n1.' + base64.urlsafe_b64encode(raw).decode().rstrip('=')


def _decode_cursor(cursor) -> tuple[str, str]:
    if not isinstance(cursor, str) or not cursor.startswith('n1.') or len(cursor) > CURSOR_MAX:
        raise BadRequest('bad_cursor')
    body = cursor[3:]
    try:
        doc = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
    except (ValueError, TypeError):
        raise BadRequest('bad_cursor') from None
    if not (isinstance(doc, list) and len(doc) == 2 and all(isinstance(x, str) for x in doc) and when(doc[0])):
        raise BadRequest('bad_cursor')
    return doc[0], doc[1]


def clamp_limit(limit) -> int:
    """``limit`` clamped to 1..LIMIT_MAX; anything that is not a whole number is the default."""
    try:
        n = int(str(limit).strip()) if limit is not None else LIMIT_DEFAULT
    except ValueError:
        return LIMIT_DEFAULT
    return max(1, min(LIMIT_MAX, n))


def _public(e: dict, resolved: set[str]) -> dict:
    out = {k: e.get(k) for k in EVENT_FIELDS}
    if out['incident_id'] and out['incident_id'] in resolved:
        out['incident_state'] = 'resolved'
    return out


def _sources_view(state: dict | None, now: datetime) -> list[dict]:
    known = (state or {}).get('sources') if isinstance((state or {}).get('sources'), dict) else {}
    out = []
    for sid in SOURCES:
        s = known.get(sid) if isinstance(known.get(sid), dict) else None
        if s is None:
            out.append({'id': sid, 'status': 'unavailable', 'as_of': None, 'error_code': 'not_refreshed'})
            continue
        status, as_of, code = s.get('status'), s.get('as_of'), s.get('error_code')
        if status == 'ok' and (when(as_of) is None or now - when(as_of) > STALE_AFTER):
            status, code = 'stale', 'not_refreshed'
        out.append({'id': sid, 'status': status if status in SOURCE_STATUSES else 'error', 'as_of': as_of,
                    'error_code': code if code in ERROR_CODES else None})
    return out


def query(cursor: str | None = None, limit=LIMIT_DEFAULT, category: str | None = 'all', *,
          store_dir: Path | str | None = None, live_dir: Path | str | None = None, now: datetime | None = None) -> dict:
    """The ``notify-1`` response, from the store only (no broker, venue or network). ``category`` is one of
    ``QUERY_CATEGORIES``: ``all`` (orders and system, as frozen), ``positions``, ``any``. Raises ``BadRequest`` for an
    invalid cursor or category (400); ``limit`` is clamped. ``generated_at`` is taken before the store is read, so a
    poller can use it as its poll time."""
    now = (now or utcnow()).astimezone(timezone.utc)
    category = category or 'all'
    if category not in QUERY_CATEGORIES:
        raise BadRequest('bad_category')
    wanted = QUERY_CATEGORIES[category]
    after = _decode_cursor(cursor) if cursor else None
    limit = clamp_limit(limit)
    store = Store(store_dir or default_store_dir(Path(live_dir) if live_dir else None))
    with _LOCK:
        state = store.load_state()
        events = store.events()  # an unreadable state hides no history
    resolved = {x for x in ((state or {}).get('resolved') or []) if isinstance(x, str)} | {
        e['incident_id'] for e in events if e.get('type') in RESOLVING and isinstance(e.get('incident_id'), str)}
    rows = [e for e in events if e.get('category') in wanted]
    rows.sort(key=lambda e: (e['observed_at'], e['id']), reverse=True)
    if after:
        rows = [e for e in rows if (e['observed_at'], e['id']) < after]
    page = rows[:limit]
    # A stored line that no longer parses is an event lost from the history (store.lost, #515 S5).
    truncated = bool(((state or {}).get('coverage') or {}).get('truncated')) or store.lost > 0
    since = None
    if state is not None:
        since = state.get('created_at')
        if truncated and events:
            since = min(e['observed_at'] for e in events)
    return {'contract': CONTRACT, 'generated_at': iso(now), 'items': [_public(e, resolved) for e in page],
            'next_cursor': _encode_cursor(page[-1]) if len(rows) > limit and page else None,
            'sources': _sources_view(state, now), 'coverage': {'since': since, 'truncated': truncated}}


def position_alerts(*, store_dir: Path | str | None = None, live_dir: Path | str | None = None,
                    now: datetime | None = None) -> list[dict] | None:
    """The open critical position incidents for ops/jobs/alerts.py's ``position`` class: ``[{key, type, since, text, symbol,
    strategy, basis, unjudged}]``, oldest key first. ``text``: the summary as of the latest read, from typed fields
    (never a balance). ``basis``: ``'estimate'`` for a kill_near on ``alphas[].risk.live``, else null. ``unjudged``: the
    STOP_PARTS the latest read could not judge (``[]`` when none), the same on every item.

    None (unknown, never a clear) when the store has no state, the positions source was not refreshed within
    STALE_AFTER, or its last read left one of STOP_PARTS unjudged (the checkpoint's ``unjudged``) while none is open. An
    unjudged kill part alone is no unknown here: it cannot hide a critical position incident (#2342). An open one is
    always served. Reads the state file only (written whole by replace), so it never waits on a refresh."""
    now = (now or utcnow()).astimezone(timezone.utc)
    state = Store(store_dir or default_store_dir(Path(live_dir) if live_dir else None)).load_state()
    if state is None:
        return None
    src = (state.get('sources') or {}).get(POSITIONS_SOURCE)
    as_of = when(src.get('as_of')) if isinstance(src, dict) else None
    if not isinstance(src, dict) or src.get('status') != 'ok' or as_of is None or now - as_of > STALE_AFTER:
        return None
    cp = (state.get('checkpoints') or {}).get(POSITIONS_SOURCE)
    unjudged = cp.get('unjudged') if isinstance(cp, dict) else None
    parts = sorted({p for p in unjudged if p in STOP_PARTS}) if isinstance(unjudged, list) else \
        [] if unjudged is None else ['unreadable']  # a checkpoint field of another type: not known to be judged
    out = []
    for key, rec in sorted((state.get('incidents') or {}).items()):
        if (key.startswith('pos:') and rec.get('notified') and rec.get('severity') == 'critical'
                and rec.get('kind') in POSITION_TYPES and isinstance(rec.get('summary'), str)):
            out.append({'key': key, 'type': rec['kind'], 'since': rec.get('first_at'), 'text': rec['summary'],
                        'symbol': rec.get('symbol'), 'strategy': rec.get('strategy'),
                        'basis': 'estimate' if rec.get('basis') == 'estimate' else None, 'unjudged': list(parts)})
    if not out and parts:
        return None  # a stop part was not judged, or the checkpoint field is unreadable: unknown, never an all-clear
    return out
