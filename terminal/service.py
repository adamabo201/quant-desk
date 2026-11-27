"""Quant Desk web service: the automated bot's read-only terminal, and the process its scheduler runs in.

Production runs on GCP (``python3 terminal/service.py`` on the desk-prod VM, ADR 0031); ``main`` starts the
scheduler next to the HTTP server (``scheduler.start``). Jobs, cadences and execution switches live in
terminal/scheduler.py (#338); this file holds the HTTP handler and its read-only projections, and
``tests/test_scheduler_split.py`` fails if a job, cadence, runner or switch read comes back here. Still a money
path: it serves ``POST /api/inbox`` (``DESK_ANALYST_TOKEN``) and ``POST /api/ingest/ratings`` (``DESK_INGEST_TOKEN``), and ``main`` runs the staging boot check and the
login configuration check (terminal/auth.py ``validate_config``) before it starts the scheduler and, on staging,
the idle watch (``SERVICE_SWITCHES``).

Dashboard login is terminal/auth.py (#510, docs/operations/auth.md): ``/login``, read-only session cookies, and the owner's
explicit Basic header while ``DESK_AUTH_LEGACY_BASIC=1``. No ``WWW-Authenticate`` challenge: a page without a
login is sent to ``/login`` (303), an API call gets a bare 401. A session never opens ``POST /api/inbox``.

Everything the bot does is written to the activity log; the terminal is read-only. ``DESK_ENV=dev`` serves the UI
on 127.0.0.1 without a password or scheduler; with ``DESK_FIXTURES=<dir>`` it serves saved production API
snapshots.

Payloads are light by default: ``/api/desk`` carries summaries, totals and the first rows of each list;
``/api/list?kind=…&offset=…&limit=…`` pages a whole list; ``/api/detail?kind=plan|experiment`` returns heavy
detail; ``/api/desk?view=core`` drops ``DESK_CORE_DROPS`` for the 30 s poll. ``/api/evidence`` (dashboard login
only) answers what supports one entity, each fact with source, freshness, environment and basis (lab/desk/evidence.py).
``/api/notifications`` (dashboard login only) is the notify-1 feed (#490): ``lab.core.notifications.query`` over the
store the scheduler writes; 400 names a bad cursor, category or query, anything else is 503.
"""
if __name__ == '__main__':  # DESK_PROCESS=split: the supervisor only starts two children, so it skips the imports below
    import split as _split  # stdlib only (terminal/split.py, #1795)
    if _split.role() == 'split':
        raise SystemExit(_split.supervise())
from collections import Counter
import copy
import csv
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import hmac
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import traceback
from urllib.parse import parse_qs, parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
STATIC = ROOT / 'static'

for _p in (str(ROOT), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import auth  # the sign-in page, /auth/* and dashboard sessions: safe reads only, never the inbox (terminal/auth.py)
import marketdata  # read-only chart, quote, equity and Kalshi candle endpoints (terminal/marketdata.py)
import openapi  # GET /api/openapi.json: the API's documented, versioned contract (terminal/openapi.py)
import replay  # staging's idle lifecycle (terminal/replay.py)
import research_decisions  # checkout-local, read-only canonical proposals; no owner-event authentication (#368)
import split  # DESK_PROCESS mode and the supervisor's restart record for /api/system and /healthz (terminal/split.py)

# First, before any lab module: the scheduler reads the volume (DESK_DATA_DIR), sets the LAB_LIVE_DIR and LAB_CACHE
# defaults on it and reads DESK_ENV (terminal/scheduler.py, #338).
import scheduler  # the jobs, their cadences, the runner and the execution switches they read (terminal/scheduler.py, #338)
from scheduler import CADENCE, HISTORY, JOBS, MARKETDATA_WAIT, now_iso  # the scheduler's state, read by the views below
from scheduler import DEV  # DESK_ENV=dev: the UI on 127.0.0.1 without a login (the scheduler does not start)

from lab.trading import safety  # STAGING=1 (the staging preview): every order and transfer path is off (lab/trading/safety.py)
from view_common import (  # the split plan (#2491): bound back
    _when, SCREENERS, OPEN_STATUSES, symbol_key, _num, _utc_at,
)
from view_lists import (  # the split plan (#2491): bound back
    LIST_KINDS, LIST_LIMIT, LIST_MAX_LIMIT, LIST_MAX_OFFSET, DETAIL_KINDS, BadQuery, parse_query, FIELDS_MAX,
    FIELDS_QUERY_MAX, FIELD_PATH, take_fields, project, _pick, projected, _bounded_int, list_query, LIST_FILTERS,
    ORDER_TIME, EXCLUDE_MAX, SINCE, since_param, list_request, fill_match, fill_where, order_since,
    kalshi_orders_since, IN_LINE, quiet_activity, collapse_scans, detail_query, page,
)
from view_marks import (  # the split plan (#2491): bound back
    INDEX_FIELDS, top_positions, named_positions, STOP_NEAR, NEAR_TRIGGERS, STOP_ORDER, AI_SLEEVE,
    SLEEVE_STOP_SIDE, stop_trigger, idea_stops, position_stops, stop_state, stop_distance, MARK_REF_SOURCE,
    MARK_QUOTE_MAX_AGE, STALE_MARK, STALE_FAILED, STALE_UNREAD, CLOSE_FEEDS, QUOTE_FEEDS, REGULAR_TICK, _coin_pair,
    marks_status, stale_label, us_mark, coin_mark, position_index,
)
from view_day import (  # the split plan (#2491): bound back
    NY, _ny, DAY_BASIS, ANCHOR_NOTES, ANCHOR_TOLERANCE, CRYPTO_DAY_BASIS, UNATTRIBUTED_NOTE, REALIZED_NOTE,
    FEES_NOTE, ETF_SPLIT_NOTE, CLOSED_NOTE, CLOSED_NAMED, SPLIT_NAMED, closed_realized, closed_text,
    session_closes, prior_close, day_anchor, split_why, day_parts, CASH_NOTE, _rows_by_symbol, sleeves_out,
    cash_parts, sleeves_unfilled,
)
from view_desk import (  # the split plan (#2491): bound back
    _f, DESK_ROWS, CURVES, owner_theses, slim_sleeves, sleeve_history, scorecard_curves, desk_orders, illiquid,
    INTEL_ROWS, INTEL_UNSERVED, fraction_rows, intel_units, held_symbols, rank_news, slim_intel, EXPLAIN_KEPT,
    _slim_sleeves, _newest_bar, crypto_bar, us_bar, order_drivers, _with_drivers, slim_forecast, slim_kalshi,
    slim_ledger, RESEARCH_UNSERVED, slim_research, _filled, slim_run, RECENT_RUNS, recent_runs, RECENT_RECONCILES,
    recent_reconciles, row_freshness, with_venue, method_agreement, VETO_SOURCE, veto_record, CLOSED_IDEA_FIELDS, _veto_fields,
)
from view_hedge import (  # the split plan (#2491): bound back
    BET_COIN, PERP_COIN, PRODUCT_COIN, HEDGE_IDLE, bet_coin, _perp_coin, hedge_view, hedge_plan_input, _money,
    _coins, _short, _et, perps_venues, perps_base,
)
from view_public import (  # the split plan (#2491): bound back
    PUBLIC_RECORD_MIN_SESSIONS, PAPER_UNIT, PUBLIC_RECORD_POINTS, PUBLIC_SHARPE_WINDOW, PUBLIC_DRAWDOWNS,
    PUBLIC_CONE_BASIS, PUBLIC_CONE_MIN_WEEKS, PUBLIC_CONE_Z, PUBLIC_RECONCILED_BASIS, PUBLIC_CALIBRATION_MIN,
    PUBLIC_CALIBRATION_BINS, PUBLIC_CALIBRATION_BIN_MIN, PUBLIC_FORECASTS_BASIS, PUBLIC_IDEAS_BASIS, _fill_days,
    _record_days, _public_cash, _record_rows, _public_drawdowns, _public_sharpe, _public_reconciliation,
    _holdout_weeks, _public_holdouts, _public_cone, _public_age, _public_forecasts, _public_ideas,
    _public_calibration,
)
from view_now import (  # #3390: bound back
    KALSHI_COUNT_WINDOW, kalshi_counts, SESSION_TEXT, US_SESSION, compose_now, DESK_UNSERVED, row_marks,
    OVERNIGHT_FRESH_S, overnight_move, slim_plan, _derived, light_desk, ai_tbills, slim_ai_ideas,
)

scheduler.bind(sys.modules[__name__])  # build_market_read and kalshi_live: two jobs build on them (scheduler.VIEWS)

# The names that moved to terminal/scheduler.py (#338) and that existing code still reads as ``service.<name>``: ci.yml's
# import check (JOB_FNS) and tests/terminal/test_service.py. tests/test_scheduler_split.py pins this list.
FORWARDED = frozenset({'JOB_FNS', 'run_job', 'NotConfigured', '_JOB_ERRORS', '_HEDGE_LOGGED', '_CRYPTO_ALERTED', '_MARKET_READ',
                       '_VETO_JOB', 'crypto_session_alert', 'account', 'trader', 'market_read_job', 'hedge_job',
                       'brief_job', 'kalshi_job', 'marketdata_job', 'backup_job', 'veto_job'})


def __getattr__(name):
    """``service.<name>`` for a name in ``FORWARDED`` only (tests, ci.yml's import check). A module attribute only:
    code here cannot reach a job through it, and patching it does not change the job, so tests patch
    ``scheduler.<name>``."""
    if name in FORWARDED:
        return getattr(scheduler, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def read(path, fallback=None):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError, OSError):
        return fallback


# ------------------------------------------------------------------ the market read

MARKET_READ_PENDING = 'not read yet: the first market read since the restart is running'
MARKET_READ_OFF = 'not read: no market read runs in this process (DESK_PAUSE=1, or not serving)'


def build_market_read(offline=False):
    """The market read from the jobs' latest values and the analyst's brief; never on a restored value (``current``)."""
    from lab.analyst import documents as analyst
    from lab.scanners import engine as scanners
    from lab.desk import regime, session_summary
    try:
        cards = scanners.scorecards()
    except Exception:
        cards = {}
    read = regime.build(scheduler.current('intel'), JOBS['account']['value'], scheduler.current('preview'), kalshi_live(),
                        hedge_plan_input(JOBS['hedge']['value'], JOBS['hedge']['at'], JOBS['hedge']['error']), cards, analyst.load('brief', max_age_hours=session_summary.BRIEF_MAX_AGE_HOURS),
                        analyst.load('ideas', max_age_hours=36),
                        offline=offline)
    # Markets overhaul (2026-10-30): the curve and sentiment-driver boards' last builds, added to rates and sentiment
    from lab.desk.markets import contract
    return contract.extend(read) if isinstance(read, dict) else read


def market_read():
    """GET /api/market_read: the market read job's latest read, plus ``session_summary``. Never reads a source: the
    request serves what the job holds (#3667: a cold dev read built it inside the request, about 1 s). Before any
    read, ``{at: null, session_summary: null}`` with ``error`` and ``error_at`` (the job's last run failed) or
    ``pending`` (why there is no read yet). In dev the call starts the job's run on a daemon thread when it is due
    (``scheduler.on_demand``)."""
    coming = scheduler.on_demand('market_read')
    job = job_snapshot(JOBS['market_read'])
    read = job.get('value')
    if read is None:
        if job.get('error'):
            return {'at': None, 'error': job['error'], 'error_at': job.get('at'), 'session_summary': None}
        return {'at': None, 'pending': MARKET_READ_PENDING if coming else MARKET_READ_OFF, 'session_summary': None}
    if not isinstance(read, dict):
        return read
    try:
        summary = market_read_summary(read)
    except Exception:  # a malformed ref or metric in the read or the brief must not fail the whole read (#335 risk review)
        print('market_read: session_summary failed; served as null', flush=True)
        traceback.print_exc()
        summary = None
    return {**read, 'session_summary': summary}


def market_read_summary(read, now=None):
    """The Desk lead's ``session_summary`` (lab/desk/session_summary.py): the read's deterministic facts next to the
    analyst's retained brief (``analyst.load('brief')``, no age cut: a stale brief is served as stale with its
    acceptance time, sources and receipt) and the session the facts were observed in. Computed per request, never
    stored in the job value. One small file read; no model, no network."""
    from lab.analyst import documents as analyst
    from lab.desk import session_summary
    now = now or datetime.now(timezone.utc)
    try:
        brief = analyst.load('brief')
    except Exception:
        brief = None
    return session_summary.build(read, brief, now, 2 * CADENCE['market_read'], JOBS['market_read'].get('error'))


CROSS_TTL = 10         # seconds /api/markets/cross reuses a snapshot


# ------------------------------------------------------------------ views

def _age(stamp, now):
    try:
        return (now - datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))).total_seconds()
    except (TypeError, ValueError):
        return None


# A job is current while its last run finished within this many cadences (scheduler.CADENCE): one window for the System
# rows (``sources``, read by ops/jobs/alerts.py) and the heartbeat (``liveness``); for minute jobs it matches the UI's 180 s
# LIVE.
FRESH_CADENCES = 3
# The jobs whose good runs are the bot's heartbeat: the strategy trader and the Alpaca strategy account. No other job
# stands in for them.
LIVENESS_JOBS = {'trader': 'Strategy trader', 'account': 'Alpaca strategy account'}
# What a job does at its cadence where its label alone would contradict "every N min". Keep "every N min" first:
# ops/jobs/alerts.py ``cadence_minutes`` reads the first "N min".
CADENCE_NOTES = {'intel': 'refetched every 30 min while US stocks are closed',
                 'preview': 'and after the trader orders', 'backup': 'checks; backs up once a day from 06:30 UTC'}


def cadence_text(name):
    """``sources[].cadence``: how often the scheduler runs job ``name`` (its status is judged on it) and what it
    does."""
    note = CADENCE_NOTES.get(name)
    return f"every {max(CADENCE[name] // 60, 1)} min" + (f' ({note})' if note else '')


def job_snapshot(record):
    """One coherent copy of a job's ``JOBS`` record, taken once before anything reads it (#546): ``run_job`` and
    ``Background`` publish each outcome in one ``dict.update`` and copying a str-keyed dict runs no Python code,
    so under the GIL the copy holds the whole outcome or none of it. Callers read only this copy. Not a dict: an
    empty record."""
    return dict(record) if isinstance(record, dict) else {}


def job_status(job, cadence, now):
    """One job's currency, one rule for its System row (``sources``) and the heartbeat (``liveness``). The window is
    FRESH_CADENCES x ``cadence`` seconds. Returns ``(status, basis, stale_at)``:

    * ``error``: its latest outcome failed (a finished run, or a pass that found its run still in flight); *
      ``running``: a ``Background`` run in flight after a good outcome (counted from it, or from the run's start
      before any): current only within the window, then ``stale``, so a hung run never reads current; * ``fresh``:
      its latest run succeeded within the window, else ``stale``; ``missing``: no run yet; * ``restored``: the
      warm-restored value and no own run yet; counted from the restore, ``stale`` once the window passes.

    ``basis``: the time the window counts from (None for ``error``); ``stale_at``: when a fresh, running or
    restored job turns stale without a newer run (None otherwise). ``job`` is a ``job_snapshot``, never the live
    record."""
    if job.get('error'):
        return 'error', None, None
    restored = job.get('restored')
    if isinstance(restored, dict):
        basis = restored.get('at')
        age, window = _age(basis, now), FRESH_CADENCES * cadence
        if age is None or age > window:
            return 'stale', basis, None
        return 'restored', basis, (_when(basis) + timedelta(seconds=window)).isoformat(timespec='seconds')
    running = job.get('running')
    basis = (job.get('at') or running) if running else job.get('at')
    age = _age(basis, now)
    if age is None:
        return ('stale' if running else 'missing'), basis, None
    window = FRESH_CADENCES * cadence
    if age > window:
        return 'stale', basis, None
    return ('running' if running else 'fresh'), basis, (_when(basis) + timedelta(seconds=window)).isoformat(timespec='seconds')


def _utc(stamp, now):
    when = _when(stamp) if stamp else None
    if when is None or when.tzinfo is None:
        return 'an unknown time'
    when = when.astimezone(timezone.utc)
    return f"{when:%H:%M} UTC" if abs((now - when).total_seconds()) < 20 * 3600 else f"{when:%Y-%m-%d %H:%M} UTC"


# A failed job's error where an unauthenticated reader sees it (/healthz ``liveness``): never its text, only its class
# and kind from fixed vocabularies (``error_class``). The class: the first whole ASCII capitalised word in
# KNOWN_ERROR_CLASSES; membership is the guard, so a class-shaped word in the text ("PEPEError") is never published.
# Else ``unknown``.
_ERROR_CLASS = re.compile(r'(?<![A-Za-z0-9_])[A-Z][A-Za-z]*(?![A-Za-z0-9_])')
KNOWN_ERROR_CLASSES = frozenset((  # Python 3.12's built-in exception classes, then the venues', then this repo's
    'ArithmeticError', 'AssertionError', 'AttributeError', 'BaseException', 'BlockingIOError', 'BrokenPipeError',
    'BufferError', 'BytesWarning', 'ChildProcessError', 'ConnectionAbortedError', 'ConnectionError',
    'ConnectionRefusedError', 'ConnectionResetError', 'DeprecationWarning', 'EOFError', 'EncodingWarning',
    'EnvironmentError', 'FileExistsError', 'FileNotFoundError', 'FloatingPointError', 'FutureWarning', 'IOError',
    'ImportError', 'ImportWarning', 'IndentationError', 'IndexError', 'InterruptedError', 'IsADirectoryError',
    'KeyError', 'LookupError', 'MemoryError', 'ModuleNotFoundError', 'NameError', 'NotADirectoryError',
    'NotImplementedError', 'OSError', 'OverflowError', 'PendingDeprecationWarning', 'PermissionError',
    'ProcessLookupError', 'RecursionError', 'ReferenceError', 'ResourceWarning', 'RuntimeError', 'RuntimeWarning',
    'SyntaxError', 'SyntaxWarning', 'SystemError', 'SystemExit', 'TabError', 'TimeoutError', 'TypeError',
    'UnboundLocalError', 'UnicodeDecodeError', 'UnicodeEncodeError', 'UnicodeError', 'UnicodeTranslateError',
    'UnicodeWarning', 'UserWarning', 'ValueError', 'ZeroDivisionError',
    # the network, JSON and storage libraries'
    'URLError', 'HTTPError', 'SSLError', 'SSLCertVerificationError', 'SSLZeroReturnError', 'SSLEOFError',
    'JSONDecodeError', 'RemoteDisconnected', 'IncompleteRead', 'HTTPException', 'ContentTooShortError',
    'InvalidURL', 'BadStatusLine', 'SQLiteError', 'OperationalError', 'DatabaseError', 'IntegrityError',
    'ProgrammingError', 'TimeoutExpired', 'CalledProcessError', 'JSONError', 'ParserError', 'TOMLDecodeError',
    'ReadTimeout', 'ConnectTimeout', 'MaxRetryError', 'NewConnectionError', 'ProtocolError', 'ChunkedEncodingError',
    'ProxyError', 'RequestException',  # requests / urllib3
    'APIError',  # the Alpaca SDKs
    # this repo's own (lab/, terminal/, ops/): every exception class defined there, so a new one cannot read ``unknown``
    # unnoticed (tests/test_liveness.py RepoExceptionClasses)
    'AlertIssueOpen', 'AttemptFailed', 'AttestError', 'AuthError', 'BackupError', 'BadQuery', 'BadRequest', 'BaselineError',
    'BybitAuthError', 'BybitError', 'ChainError', 'BybitNetworkError', 'BybitRateLimitError', 'BybitRequestError', 'CallCapExceeded',
    'CensusError', 'DataError', 'ExploreNotPartitioned', 'FeedError', 'FundingUnavailable', 'GrammarError', 'InputError',
    'KalshiError', 'LabelsDropped', 'LiveTradingRefused', 'MalformedKey', 'ManifestError', 'MarketError', 'MigrationError', 'NoAccount',
    'NotConfigured', 'NotFound', 'OrderStateUnknown', 'PageFull', 'PagingIncomplete', 'RateLimited', 'ReadError', 'ReadFailed', 'RecorderDown',
    'RecorderStopped', 'RedirectRefused', 'Refused', 'RosterError',
    'SourceError', 'StagingBlocked', 'StillRunning', 'SyntheticInputError', 'Unavailable', 'UnsafePath', 'Unsupported',
    'WsError', 'Unreadable'))  # ops/figures_audit.py: a route the audit could not read
# The kind: the first pattern the text matches, else ``other``. A server status beats a timeout word ("HTTP Error 504:
# Gateway Timeout" is ``http_504``); only ASCII 3-digit statuses are taken (a str ``\d`` would match any Unicode digit).
_ERROR_KINDS = (
    ('tls_handshake_timeout', re.compile(r'(?i)handshake operation timed out')),
    ('http_{}', re.compile(r'(?i)\bHTTP(?:\s*Error)?\s+([1-5][0-9][0-9])\b')),  # "HTTP Error 403", "HTTP 429", "HTTPError 502"
    ('timeout', re.compile(r'(?i)timed out|timeout')),
    ('connection_refused', re.compile(r'(?i)connection[\s_-]?refused')),
    ('connection_reset', re.compile(r'(?i)connection[\s_-]?reset|remote end closed connection')),
    ('dns', re.compile(r'(?i)getaddrinfo|nodename nor servname|name or service not known|temporary failure in name resolution')),
)


def error_class(text):
    """A failed job's error for a public reader: ``{'class', 'kind'}``, never its text. ``class``: the first known
    exception class in it (``_ERROR_CLASS``, ``KNOWN_ERROR_CLASSES``), else ``unknown``; ``kind``:
    ``tls_handshake_timeout``, ``http_<status>``, ``timeout``, ``connection_refused``, ``connection_reset``,
    ``dns`` or ``other`` (``_ERROR_KINDS``, first match). So no symbol, size, account, order id, URL, address or
    credential reaches /healthz."""
    text = text if isinstance(text, str) else ''
    found = next((m for m in _ERROR_CLASS.finditer(text) if m.group(0) in KNOWN_ERROR_CLASSES), None)
    kind = 'other'
    for label, pattern in _ERROR_KINDS:
        if (m := pattern.search(text)):
            kind = label.format(*m.groups())
            break
    return {'class': found.group(0) if found else 'unknown', 'kind': kind}


def liveness(jobs=None, now=None):
    """Is the bot alive? Its beats are the trader's and the Alpaca account job's good runs (LIVENESS_JOBS), never any
    job's run: a failed run is no beat. Returns ``(heartbeat, view)``, served by /api/pulse, /api/desk
    (``bot.heartbeat``, ``bot.liveness``) and /healthz:

    * ``heartbeat``: the older of their latest good runs (a current run in flight counts from its basis), None until
      both have one. The UI's LIVE/STALLED (180 s) and ops/jobs/alerts.py (15 min) read its age. * ``view``: ``{status,
      reason, basis}``: ``live`` while each job is ``fresh`` or ``running`` by ``job_status``, else ``stalled`` at once
      with ``reason`` naming each job and why (None while live). ``basis`` per job: ``{job, status, last_ok_at, age_s,
      window_s}``, plus ``running_since`` or ``error``. No error text: /healthz is public. * A failed job's ``error`` is
      ``{class, kind}`` (``error_class``), also quoted in its ``reason`` as ``(error class <class>, kind <kind>)``."""
    jobs = JOBS if jobs is None else jobs
    now = now or datetime.now(timezone.utc)
    beats, basis, why = [], [], []
    for name, label in LIVENESS_JOBS.items():
        job = job_snapshot(jobs.get(name))  # once: status, last good run, age and reason all come from this copy
        status, since, _ = job_status(job, CADENCE[name], now)
        alive = status in ('fresh', 'running')
        last_ok = job.get('ok_at') or (job.get('at') if not job.get('error') else None)  # a run without an error is good
        beat = since if alive else last_ok
        age = _age(beat, now)
        beats.append(beat)
        error = error_class(job.get('error')) if status == 'error' else None  # from this copy, as the status is
        basis.append({'job': name, 'status': status, 'last_ok_at': last_ok, 'age_s': None if age is None else round(age),
                      'window_s': FRESH_CADENCES * CADENCE[name], **({'running_since': job['running']} if job.get('running') else {}),
                      **({'error': error} if error else {})})
        if alive:
            continue
        every = f"expected every {max(CADENCE[name] // 60, 1)} min"
        good = f"last good run {_utc(last_ok, now)}" if last_ok else 'no good run since the restart'
        if status == 'error':
            why.append(f"{label}: last run failed at {_utc(job.get('at'), now)}, {good} "
                       f"(error class {error['class']}, kind {error['kind']})")
        elif status == 'missing':
            why.append(f'{label}: no run yet since the restart')
        elif job.get('running'):
            why.append(f"{label}: a run in flight since {_utc(job['running'], now)} is past its window ({every}), {good}")
        else:
            why.append(f"{label}: no run since {_utc(since, now)} ({every}), {good}")
    stamps = [(_when(b) if b else None, b) for b in beats]
    heartbeat = None if any(w is None or w.tzinfo is None for w, _ in stamps) else min(stamps)[1]
    return heartbeat, {'status': 'stalled' if why else 'live', 'reason': '; '.join(why) or None, 'basis': basis}


def fred_rows(now):
    """One source row per FRED series a live sleeve reads (``lab.data.loaders``), with its last observation as ``updatedAt``
    and its age in calendar and business days: ``ok`` when fetched live or from the fresh cache, ``stale`` when that
    last observation is more business days old than the series' bound (``lab.data.loaders.fred_max_age_bdays``), and
    ``fallback`` when a failed fetch was served from an older cache or the committed snapshot, so the System page shows
    whether the sleeve's input is today's."""
    import numpy

    from lab.data import loaders as data

    def age(last):
        try:
            return (now.date() - datetime.fromisoformat(last).date()).days
        except ValueError:
            return None

    def bdays(last):
        try:
            return int(numpy.busday_count(datetime.fromisoformat(last).date(), now.date()))
        except ValueError:
            return None

    def iso(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    fallbacks, reads = data.snapshot_fallbacks(), data.fred_live_reads()
    cadence = f'live fetch, {data.MAX_AGE_HOURS} h cache, retried {data.FRED_LIVE_BACKOFF_HOURS} h after a failure'
    rows = []
    for series in sorted(set(fallbacks) | set(reads)):
        if series in fallbacks:
            last, served, fetched = fallbacks[series], 'snapshot', None
            status, error = 'fallback', 'live fetch failed; serving the committed snapshot'
        else:
            read = reads[series]
            last, served, fetched = read['last'], read['served'], read['fetched_at']
            business, bound = bdays(last), data.fred_max_age_bdays(series)
            if served == 'stale_cache':
                status, error = 'fallback', f'live fetch failed; serving the cache fetched {iso(fetched)}'
            elif business is None:
                status, error = 'stale', 'no last observation'
            elif business > bound:
                status, error = 'stale', f'last observation {business} business days old, over {bound}'
            else:
                status, error = 'ok', None
        rows.append({'name': f'FRED {series}', 'job': None, 'updatedAt': last or None, 'cadence': cadence,
                     'status': status, 'staleAt': None, 'ageDays': age(last), 'ageBusinessDays': bdays(last),
                     'servedFrom': served, 'fetchedAt': iso(fetched) if fetched else None, 'error': error})
    return rows


def sources():
    now = datetime.now(timezone.utc)
    out = []
    for name, label in scheduler.JOB_LABEL.items():  # one row per declared job (#3673)
        job = job_snapshot(JOBS[name])  # once: the row's status, times, error and counts all come from this copy
        # The alerts job off in this process (no ALERTS_GITHUB_TOKEN, staging, DESK_PAUSE=1) is 'disabled' with its
        # reason, from the environment at process start. Every other job is judged by ``job_status``: a run in flight is
        # never 'fresh'.
        off = scheduler.alerts_disabled() if name == 'alerts' else None
        status, _, stale_at = ('disabled', None, None) if off else job_status(job, CADENCE[name], now)
        out.append({'name': label, 'job': name, 'updatedAt': job['at'], 'cadence': cadence_text(name), 'status': status,
                    'staleAt': stale_at, 'error': f'disabled: {off}' if off else job['error'], 'seconds': job['seconds'],
                    'runs': job['runs'], 'restored': job.get('restored'),
                    # Read-only freshness inputs for the System table: cadence in seconds, whether it runs only in some
                    # sessions (never late on cadence alone), and the failed run's class, never its text.
                    'cadenceS': CADENCE[name], 'conditional': name in CADENCE_NOTES,
                    # Whether its failure stops, mis-sizes or blinds trading (scheduler.JOB_CLASS, #3670): a label.
                    'critical': scheduler.JOB_CLASS[name] == scheduler.CRITICAL,
                    **({'errorClass': error_class(job['error'])} if status == 'error' and job.get('error') else {})})
        if name == 'backup' and isinstance(job.get('value'), dict):  # the newest daily and its restore drill (docs/operations/ops.md)
            out[-1]['backup'] = {k: job['value'].get(k) for k in ('last_ok', 'last_drill')}
    board = read(REPO / 'lab' / 'results' / 'leaderboard.json', {})
    generated = board.get('generated_at') if isinstance(board, dict) else None  # no leaderboard: missing, not current
    out += [ratings_source(now), leaderboard_source(generated, now)]
    return out + fred_rows(now) + routine_sources(now)


# The research leaderboard is rebuilt by the PC's weekly research loop (Wednesdays, ``ops/pc/pc_loop.ps1``: its
# ``reassess``), not by the nightly idea loop, and shipped by a release; a week plus two days for the results PR and a
# release without a new board is stale, not "manual" (#3010), and an on-schedule board never is (#3068). Writing it
# nightly instead would make every parallel results PR conflict on the one generated file.
LEADERBOARD_CADENCE = 'weekly research loop (PC, Wednesdays)'
LEADERBOARD_STALE_AFTER = timedelta(days=9)


def leaderboard_source(generated, now):
    """The ``sources[]`` row of the research leaderboard: ``fresh`` until ``LEADERBOARD_STALE_AFTER`` past its
    ``generated_at``, then ``stale``; ``missing`` without a board or a readable time. ``staleAt`` while fresh."""
    at = _when(generated) if generated else None
    status, stale_at = 'missing', None
    if at is not None and at.tzinfo is not None:
        lapses = at + LEADERBOARD_STALE_AFTER
        status = 'fresh' if now <= lapses else 'stale'
        stale_at = lapses.astimezone(timezone.utc).isoformat(timespec='seconds') if status == 'fresh' else None
    return {'name': 'Research leaderboard', 'updatedAt': generated, 'cadence': LEADERBOARD_CADENCE, 'status': status,
            'staleAt': stale_at, 'staleAfterHours': LEADERBOARD_STALE_AFTER.total_seconds() / 3600, 'error': None}


# The routines are sources too, judged by what they post. The desk analyst's row is stale when the next scheduled run
# after its newest post is ``ANALYST_GRACE`` late (``lab.core.routine_schedule``), so nights and weekends are never stale.
# The forecast row reads the served copy (``lab.predmarkets.forecast_feed.provenance``) and is stale by that module's
# ``stale_deadline``. ops/jobs/alerts.py alerts on a stale row; their cadence text names no minutes, so a routine that never
# posted shows missing but is not alerted as "not run since the restart".
ANALYST_RUN_HOURS = (7, 14, 20)
ANALYST_RUN_MINUTE = 30
ANALYST_GRACE = timedelta(hours=1, minutes=30)
ANALYST_KINDS = ('brief', 'ideas', 'reviews')


def routine_row(name, routine, stamp, window, now, cadence, error=None):
    """One routine's ``sources[]`` row: ``fresh`` while its newest post (``updatedAt``, UTC) is within ``window``,
    then ``stale``; ``missing`` without one; ``error`` when unreadable. ``staleAt`` when it lapses;
    ``staleAfterHours`` the window."""
    at = _when(stamp) if stamp else None
    if error:
        status, stale_at = 'error', None
    elif at is None or at.tzinfo is None:
        status, stale_at = 'missing', None
    else:
        lapses = at + window
        status = 'fresh' if now <= lapses else 'stale'
        stale_at = lapses.astimezone(timezone.utc).isoformat(timespec='seconds') if status == 'fresh' else None
    updated = at.astimezone(timezone.utc).isoformat(timespec='seconds') if at is not None and at.tzinfo is not None else None
    return {'name': name, 'routine': routine, 'updatedAt': updated, 'cadence': cadence,
            'status': status, 'staleAt': stale_at, 'staleAfterHours': round(window.total_seconds() / 3600, 1), 'error': error}


def routine_sources(now=None):
    """``sources[]`` rows for the desk analyst routine (newest post, stale ``ANALYST_GRACE`` after the next scheduled
    run) and the forecast routine (the serving copy's review time and the feed's ``stale_at``). An unreadable
    record is ``error``."""
    from lab.predmarkets import forecast_feed
    from lab.analyst import documents as analyst
    from lab.core import routine_schedule
    now = now or datetime.now(timezone.utc)
    try:
        posts = [d.get('at') for d in (analyst.load(k) for k in ANALYST_KINDS) if isinstance(d, dict) and _when(d.get('at') or '')]
        newest, failed = max(posts, key=lambda a: _when(a).astimezone(timezone.utc), default=None), None
    except Exception as e:  # noqa: BLE001 - the row says the record could not be read
        newest, failed = None, f'read failed: {type(e).__name__}'
    at = _when(newest) if newest else None
    window = routine_schedule.stale_deadline(at, ANALYST_RUN_HOURS, ANALYST_RUN_MINUTE, ANALYST_GRACE) - at \
        if at is not None and at.tzinfo is not None else timedelta(0)
    rows = [routine_row('Desk analyst routine', 'analyst', newest, window, now,
                        'weekdays at 07:30, 14:30 and 20:30 UTC (in-service job ops/jobs/desk_brief.py, docs/routines/desk-analyst.md)', failed)]
    try:
        feed = forecast_feed.provenance(now, public=True)
        stamp, deadline = feed.get('review_at'), _when(feed.get('stale_at'))
        window = deadline - _when(stamp) if stamp and deadline else timedelta(0)
        failed = 'no valid forecast copy' if feed.get('source') == 'none' else None
    except Exception as e:  # noqa: BLE001
        stamp, window, failed = None, timedelta(hours=7), f'read failed: {type(e).__name__}'
    rows.append(routine_row('Forecast routine', 'forecasts', stamp, window, now,
                            'weekdays at 06:45, 12:45 and 18:45 UTC; 07:45, 13:45, 19:45 on US standard time (in-service job ops/jobs/forecaster.py, docs/routines/forecaster.md)', failed))
    return rows


# The owner PC pushes the Quant Desk ratings nightly (ops/pc/ratings_local.py, /api/ingest/ratings); two nights without a
# new one is stale, so the jobs alert names it (#3056: five nights of 403 pushes went unnoticed).
RATINGS_STALE_AFTER = timedelta(hours=48)


def ratings_source(now=None, db=None):
    """The ``sources[]`` row of the ratings feed: the newest stored rating's ``at`` (the desk database, read-only),
    ``fresh`` for ``RATINGS_STALE_AFTER``, then ``stale``; ``missing`` with no rating (or no database), ``error`` when
    unreadable. ``/api/ratings`` serves the same row as ``feed``."""
    now = now or datetime.now(timezone.utc)
    path = Path(db) if db else Path(os.environ.get('LAB_LIVE_DIR', '.')) / 'desk.sqlite'
    newest, failed = None, None
    if path.is_file():
        try:
            con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
            try:
                newest = con.execute('SELECT MAX(at) FROM ratings').fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error as e:
            if 'no such table' not in str(e):  # no ratings table yet is no rating, not a failure
                failed = f'read failed: {type(e).__name__}'
    return routine_row('Quant Desk ratings feed', 'ratings', newest, RATINGS_STALE_AFTER, now,
                       'nightly push from the owner PC (ops/pc/ratings_local.py)', failed)


_ORDERS_CACHE = (None, None)  # (fingerprint, every demo order newest first) for ``kalshi_counts`` (#1797 item 3)


def _all_demo_orders(con):
    """Every demo order, newest first, joined to its signal's meta; re-read only when the fingerprint moves. Rows are
    inserted, then only their ``status``/``filled`` change (``lab.predmarkets.kalshi_trader``): any such change moves a row's id
    between status groups or its fill total, so the per-status (count, id sum, fill sum) catches it in one scan
    without the join, the sort and the row copies (17 ms of a 21 ms read at 10,000 orders)."""
    global _ORDERS_CACHE
    key = (con.execute('PRAGMA database_list').fetchone()[2], tuple(tuple(r) for r in con.execute(
        'SELECT status, COUNT(*), TOTAL(id), TOTAL(filled) FROM demo_orders GROUP BY status ORDER BY status')))
    if _ORDERS_CACHE[0] == key:
        return _ORDERS_CACHE[1]
    rows = [dict(r) for r in con.execute('SELECT d.kind, d.at, d.scanner, d.ticker, d.status, d.filled, s.meta FROM '
                                         'demo_orders d LEFT JOIN signals s ON s.id = d.signal_id ORDER BY d.at DESC, d.id DESC')]
    _ORDERS_CACHE = (key, rows)
    return rows


def _kalshi_trading(limit=40, held=()):
    """The bot's Kalshi demo orders (newest ``limit``) with every count from one pass over all (``kalshi_counts``)."""
    from lab.predmarkets import kalshi_trader
    from lab.scanners import engine as scanners
    con = scanners._db()
    try:
        view = kalshi_trader.orders_view(con, limit)
        rows = _all_demo_orders(con)
        con.commit()
        return {**view, **kalshi_counts(rows, held=held)}
    finally:
        con.close()


# ------------------------------------------------------------------ presentation: the hedge, "now"

def hedge_now(kalshi):
    """``hedge_view`` of the hedge job's latest run, error included (a failed run is unknown, not its last value)."""
    job = JOBS['hedge']
    return hedge_view(job['value'], kalshi, job['at'], job['error'])


def now_text():
    """What the bot is doing right now (see ``compose_now``), from the jobs' latest values."""
    from lab.core import sessions
    kalshi = kalshi_live()
    return compose_now(JOBS['account']['value'], kalshi, JOBS['preview']['value'],
                       hedge_now(kalshi), sessions.status(), JOBS['intel']['value'])


def now_from_desk(full, now=None):
    """The same "now" from a saved full desk payload (dev review with DESK_FIXTURES)."""
    from lab.core import sessions
    acc = full.get('accounts') or {}
    account = {'account': acc.get('alpaca_strategy'), 'positions': acc.get('alpaca_positions'), 'orders': acc.get('alpaca_orders')}
    hedge = hedge_view(full.get('hedge_job'), acc.get('kalshi_demo'), full.get('hedge_at'), full.get('hedge_error'))
    return compose_now(account, acc.get('kalshi_demo'), (full.get('plan') or {}).get('value'), hedge,
                       sessions.status(now), full.get('intel'), now)


def perps_account(job):
    """``accounts.perps``: the demo perps account from the hedge job, ``{venue, env, label, mode, equity_budget,
    equity, total_equity, positions[...], at}``; ``{venue, env, error, failed_at}`` after a failed run; ``{venue,
    env, status, error?, positions: []}`` when the job did not reach the account; None before the first run."""
    job = job if isinstance(job, dict) else {}
    if job.get('error'):
        return {**perps_base(), 'error': re.sub(r'\s+', ' ', str(job['error']))[:120], 'failed_at': job.get('at'), 'positions': []}
    value = job.get('value')
    if not isinstance(value, dict):
        return None
    if value.get('venue') == 'kalshi_demo_perps':  # the Kalshi rollback (KALSHI_PERPS_TRADE=1) is not this account
        return {**perps_base(), 'status': 'off', 'error': 'hedge rolled back to Kalshi demo perps', 'positions': []}
    acct = value.get('account')
    if isinstance(acct, dict):
        return {**perps_base(), **acct}
    return {**perps_base(), **({'venue': value['venue']} if value.get('venue') else {}), 'status': value.get('status'), 'positions': [],
            **({'error': value.get('reason') or value['status']} if value.get('status') not in (None, 'ok') else {})}


def llm_spend(db=None, now=None):
    """``settings.llm_spend``: this UTC month's metered LLM spend against the owner's monthly credit
    (``ops.jobs.common.month_spend``: ``{month, usd, credit_usd, jobs}``), read-only from the desk database's
    ``job_runs``. No ``job_runs`` table yet is a month with no run; no database file or a failed read is ``{error}``
    (the Settings row then shows it unserved), never a zero."""
    from ops.jobs import common
    path = Path(db) if db else Path(os.environ.get('LAB_LIVE_DIR', '.')) / 'desk.sqlite'
    if not path.exists():
        return {'error': 'not_read: no desk.sqlite'}
    try:
        con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        try:
            return common.month_spend(con, now)
        finally:
            con.close()
    except sqlite3.Error as e:
        if 'no such table' in str(e):
            month = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime('%Y-%m')
            return {'month': month, 'usd': 0.0, 'credit_usd': common.MONTHLY_CREDIT_USD, 'jobs': []}
        return {'error': f'{type(e).__name__}: {e}'[:120]}


def settings_view():
    """``settings`` in /api/desk (the read-only Settings page): the jobs' switch values with their defaults
    (``scheduler.switch_settings``), their record (``lab.trading.switches.history``), the code lists deciding which
    scanners may trade (``earn_first``) and the month's LLM spend (``llm_spend``). Values only: no key, token or secret
    is read. A failure is served as ``{error}``, never failing /api/desk."""
    try:
        from lab.trading import switches
        from lab.predmarkets import paper_book
        return {'env': scheduler.switch_settings(), 'switches': switches.history(),
                'earn_first': list(paper_book.EARN_FIRST), 'llm_spend': llm_spend()}
    except Exception as e:  # noqa: BLE001 - one view failing must not cost the desk
        return {'error': f'{type(e).__name__}: {e}'[:120]}


def okx_perps_totals(account):
    """``totals.perps`` in /api/pulse: the demo perps account's budget, equity and open P&L, or None."""
    if not isinstance(account, dict) or (account.get('equity') is None and not account.get('error')):
        return None
    return {'venue': account.get('venue'), 'env': account.get('env'), 'label': account.get('label'), 'equity_budget': account.get('equity_budget'),
            'equity': account.get('equity'), 'open_pl': None if account.get('error') else sum(_f(p.get('pnl')) or 0 for p in account.get('positions') or []),
            **({'error': account['error']} if account.get('error') else {})}


def kalshi_live():
    """The Kalshi demo account for the pulse, the "now" line and the market read, from ``source_view``: the last good
    read, or after a failed read a view with no balance, bets, orders or perps, with ``error``, ``failed_at`` and
    ``last_ok_at``. ``at`` means "when the account was read", so a failed view has none."""
    view = source_view(JOBS['kalshi'])
    if not (isinstance(view, dict) and view.get('error')):
        return view
    return {'error': view['error'], 'failed_at': view.get('failed_at'), 'balance': None, 'positions': [], 'resting_orders': [],
            **({'last_ok_at': view['last_ok_at']} if view.get('last_ok_at') else {})}


def kalshi_totals(kalshi):
    """``totals.kalshi_demo`` in /api/pulse: ``balance`` (cash + positions) and open P&L, or ``balance: null`` with
    the error."""
    kalshi = kalshi if isinstance(kalshi, dict) else {}
    if kalshi.get('error'):
        return {'balance': None, 'open_pl': None, **{k: kalshi[k] for k in ('error', 'failed_at', 'last_ok_at') if k in kalshi}}
    b = kalshi.get('balance') or {}  # the account's value: cash + positions at the production mid (kalshi_trader.account_view)
    return {'balance': b.get('equity_usd', b.get('total_usd')), 'open_pl': sum(p.get('pnl') or 0 for p in kalshi.get('positions') or [])}


def alpaca_account(job=None):
    """``accounts.alpaca_strategy``: the account job's last read, or ``{status: 'failed', error, failed_at,
    last_good_at}`` when its latest run failed (#129: a failed read is never null, and the last good figures are never
    served as now)."""
    job = job if isinstance(job, dict) else JOBS['account']
    value = job.get('value') if isinstance(job.get('value'), dict) else {}
    a = value.get('account')
    if job.get('error') and job.get('at') and not (isinstance(a, dict) and a.get('error')):
        from lab.trading import live
        # the job failed outside the reads: the account it holds is left over from an earlier run
        return {'status': 'failed', 'error': re.sub(r'\s+', ' ', str(job['error']))[:120], 'failed_at': job['at'],
                'last_good_at': live.last_good_at(value)}
    return a


def alpaca_totals(account, positions=(), configured=None):
    """``totals.alpaca`` in /api/pulse: equity, day and open P&L of a current account read, with that read's ``as_of``
    (the account's ``asOf``: /api/desk serves its cached body, so the two routes match only at the same stamp, #3329);
    otherwise unknown: all three null with the reason (``error``, plus ``failed_at`` and ``last_good_at`` on a failed
    read), never 0 (#129)."""
    if isinstance(account, dict) and account.get('status') == 'current' and not account.get('error'):
        return {'equity': account.get('equity'), 'day_pl': account.get('dayChangeUSD'),
                'open_pl': sum(_f(p.get('unrealized_pl')) or 0 for p in positions or [] if isinstance(p, dict)),
                'as_of': account.get('asOf')}
    unknown = {'equity': None, 'day_pl': None, 'open_pl': None}
    if isinstance(account, dict) and account.get('error'):
        return unknown | {k: account.get(k) for k in ('error', 'failed_at', 'last_good_at')}
    return unknown | {'error': 'not configured' if configured is False else 'not read yet'}


# What /api/pulse no longer serves (#538 B3): no reader used them. Saved production pulses (DESK_FIXTURES) still carry them.
PULSE_UNSERVED = frozenset({'market_read', 'hedge'})
PULSE_UNSERVED_TOTALS = frozenset({'kalshi_perps'})


def pulse():
    """Small, frequent payload: heartbeat, latest events, live P&L and what the bot does next (``now.next``). The
    regime is /api/market_read's, the hedge /api/desk's ``hedge``; the "now" prose is not sent."""
    acct = JOBS['account']['value'] or {}
    kalshi = kalshi_live() or {}
    positions = [{'venue': 'alpaca', 'symbol': p['symbol'], 'name': p['name'], 'asset_class': p.get('asset_class'),
                  'day_pl': p.get('unrealized_intraday_pl'), 'open_pl': p.get('unrealized_pl')} for p in named_positions(acct.get('positions'))]
    positions += [{'venue': 'kalshi_demo', 'symbol': p['ticker'], 'name': p.get('name'), 'asset_class': 'event', 'day_pl': None,
                   'open_pl': p.get('pnl')} for p in kalshi.get('positions') or []]
    positions += [{'venue': 'kalshi_perps', 'symbol': p['ticker'], 'name': p.get('name'), 'asset_class': 'perp', 'day_pl': None,
                   'open_pl': p.get('pnl'), 'label': 'demo, not evidence'}
                  for p in ((kalshi.get('perps') or {}).get('positions') or []) if isinstance(p, dict)]
    okx = perps_account(JOBS['hedge']) or {}
    positions += [{'venue': p.get('venue') or okx.get('venue'), 'symbol': p.get('ticker'), 'name': p.get('name'), 'asset_class': 'perp', 'day_pl': None,
                   'open_pl': p.get('pnl'), 'label': p.get('label')} for p in okx.get('positions') or [] if isinstance(p, dict)]
    events = []  # 'crypto_plan': the planner's 'Crypto plan changed' rows (scheduler.CRYPTO_PLAN_KIND, #749)
    for e in activity_rows(15, {'trade', 'settlement', 'alert', 'learning', 'error', 'plan', 'crypto_plan', 'trader', 'sim'}):
        data = e.get('data') or {}
        symbols = data.get('symbols') or ([data['symbol']] if data.get('symbol') else [])
        events.append({k: e.get(k) for k in ('id', 'at', 'kind', 'message')} |
                      {'venue': data.get('venue'), 'symbols': symbols, 'symbol': symbols[0] if symbols else None})
    heartbeat, alive = liveness()  # the trader's and the account job's good runs, never any job's run (#538 C10)
    return {'at': now_iso(), 'source': (source_commit() or 'local')[:7],
            'heartbeat': heartbeat, 'liveness': alive, 'now': {'next': now_text()['next']}, 'events': events,
            'totals': {'alpaca': alpaca_totals(alpaca_account(), acct.get('positions'), acct.get('configured')),
                       'kalshi_demo': kalshi_totals(kalshi), 'perps': okx_perps_totals(okx)},
            'positions': positions}


# ------------------------------------------------------------------ light payloads and on-demand lists

def api_spec():
    """GET /api/openapi.json: ``openapi.spec`` with this module's own enums."""
    return openapi.spec(list_kinds=LIST_KINDS, detail_kinds=DETAIL_KINDS, export_kinds=EXPORT_KINDS, inbox_kinds=INBOX_KINDS,
                        desk_views=DESK_VIEWS, system_views=SYSTEM_VIEWS,
                        inbox_max_bytes=INBOX_MAX_BYTES)


def activity_rows(n, kinds=None, exclude=()):
    """The newest ``n`` activity rows (``lab.core.activity.recent``) without ``quiet_activity`` rows or ``exclude``d
    kinds, scan heartbeats folded (``collapse_scans``), reading further back while rows are filtered out."""
    from lab.core import activity
    if n <= 0:
        return []
    exclude, want = set(exclude), n
    while True:
        rows = activity.recent(want, kinds)
        kept = collapse_scans([r for r in rows if not quiet_activity(r) and r.get('kind') not in exclude])
        if len(kept) >= n or len(rows) < want:
            return kept[:n]
        want *= 2


def analyst_posts(n, block=1 << 16):
    """The analyst's newest ``n`` stored posts (``lab.analyst.documents.save``'s history.jsonl), newest first, read from the
    file's end, overlaid with desk.sqlite rows (stream 'analyst/history', read-only). A non-JSON line is skipped."""
    from lab.analyst import documents as analyst
    path = analyst.STATE / 'history.jsonl'
    file_rows = []
    if path.is_file():
        try:
            with path.open('rb') as f:
                f.seek(0, os.SEEK_END)
                end = pos = f.tell()
                tail = b''
                while pos > 0 and tail.count(b'\n') <= n:
                    pos = max(0, pos - block)
                    f.seek(pos)
                    tail = f.read(end - pos)
            lines = tail.split(b'\n')[1:] if pos > 0 else tail.split(b'\n')  # the first line of a mid-file block is partial
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    file_rows.append((line.decode('utf-8', errors='replace'), row))
        except OSError:
            pass

    db_rows = []
    db_path = analyst.STATE.parent / 'desk.sqlite'
    if not db_path.is_file() and os.environ.get('LAB_LIVE_DIR'):
        cand = Path(os.environ['LAB_LIVE_DIR']) / 'desk.sqlite'
        if cand.is_file():
            db_path = cand
    if db_path.is_file():
        try:
            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                cur = con.execute(
                    "SELECT body FROM records WHERE stream = 'analyst/history' ORDER BY id DESC LIMIT ?",
                    (n,)
                )
                for r in cur.fetchall():
                    raw = r[0].strip()
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        db_rows.append((raw, row))
            finally:
                con.close()
        except (sqlite3.OperationalError, sqlite3.DatabaseError, OSError):
            pass

    out = []
    seen = set()
    for raw, row in file_rows:
        if len(out) >= n:
            break
        if raw not in seen:
            seen.add(raw)
            out.append(row)
    for raw, row in db_rows:
        if len(out) >= n:
            break
        if raw not in seen:
            seen.add(raw)
            out.append(row)
    return out


_CURVES_CACHE = (None, None)


def _scorecard_curves(con, limit=200):
    global _CURVES_CACHE
    key = (con.execute('SELECT COUNT(*), MAX(resolved_at), ROUND(COALESCE(SUM(pnl), 0), 6) FROM signals WHERE resolved_at IS NOT NULL').fetchone(), limit)
    if _CURVES_CACHE[0] == key:
        return copy.deepcopy(_CURVES_CACHE[1])
    rows = con.execute('SELECT scanner, resolved_at, pnl FROM signals WHERE resolved_at IS NOT NULL ORDER BY resolved_at').fetchall()
    curves = scorecard_curves(rows, limit=limit)
    _CURVES_CACHE = (key, copy.deepcopy(curves))
    return curves


def _analyst_docs(scorecard=None):
    """The analyst's latest ideas and reviews, as stored, and ``learning`` (its ``scorecard``: ``slim_ai_ideas``'s,
    passed in); a failed read there is served as its error."""
    from lab.trading import live
    from lab.analyst import documents as analyst
    try:
        learned = analyst.learning(live.STATE_DIR, scorecard=scorecard)
    except Exception as e:
        learned = {'error': type(e).__name__}
    try:
        from lab.analyst import shadow_ideas
        shadow = shadow_ideas.summary()  # recorded and scored, never traded (ADR 0033)
    except Exception as e:  # noqa: BLE001 - the panel says it could not be read
        shadow = {'error': type(e).__name__}
    return {'ideas': analyst.load('ideas'), 'reviews': analyst.load('reviews'), 'learning': learned, 'runs': analyst_runs(), 'shadow': shadow}


def analyst_runs(db=None, now=None, limit=8):
    """The analyst routines' newest ``job_runs`` rows (``desk_analyst``, ``desk_brief``, ``desk_ideas``) and the next analyst slot, read-only; ``error`` names a failed read."""
    now = now or datetime.now(timezone.utc)
    out = {'runs': [], 'next_run_at': None, 'error': None}
    try:
        from ops.jobs import schedule
        nxt = schedule.next_slot('desk_analyst', now)
        out['next_run_at'] = nxt.isoformat(timespec='seconds') if nxt else None
    except Exception as e:
        out['error'] = type(e).__name__
    path = Path(db) if db else Path(os.environ.get('LAB_LIVE_DIR', '.')) / 'desk.sqlite'
    if not path.exists():
        return out
    try:
        con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
        try:
            rows = con.execute('SELECT started_at, status, triggers, model, tokens_in, tokens_out, cost_usd, job, output FROM job_runs '
                               "WHERE job IN ('desk_analyst', 'desk_brief', 'desk_ideas') ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:  # no job_runs table yet is the same as no run
        if 'no such table' not in str(e):
            out['error'] = type(e).__name__
        return out
    out['runs'] = [{'at': r[0], 'status': r[1], 'triggers': json.loads(r[2] or '[]'), 'model': r[3], 'tokens_in': r[4],
                    'tokens_out': r[5], 'cost_usd': r[6], 'job': r[7],
                    # why the job refused the model's answer (ops/jobs/desk_brief.py check); no other run's output is served
                    'detail': str(r[8] or '')[:200] if r[1] == 'rejected' else None} for r in rows]
    return out


# ``ledger_closed_since``'s last answer, ``(key, rows)``, so the FIFO replay does not run on every read. Key: ledger
# file, ``since``, ``_ledger_stamp``.
_CLOSED_CACHE = (None, None)


def _ledger_stamp(con):
    """A key over what ``ledger.match`` and fill sleeves read: newest rowid and count of ``fills``, ``fill_meta`` and
    ``fill_alloc``. lab/accounting/ledger.py only UPDATEs ``fills.tag`` inside ``attribute`` (which replaces the
    ``fill_meta`` row, new rowid) and ``fills.account`` in the v4 migration (done before the stamp is read); any
    other UPDATE would not move it."""
    return tuple(tuple(con.execute(f'SELECT max(rowid), count(*) FROM {t}').fetchone()) for t in ('fills', 'fill_meta', 'fill_alloc'))


def ledger_closed_since(since, closes=None):
    """``day_parts.closed_since``: the strategy account's fills at or after ``since`` that closed or cut a position
    by the ledger's FIFO match (``lab.accounting.ledger.match``), oldest first, as ``{symbol, side, sleeve, sleeves, tag, at,
    qty, price, usd, fees, lots, realized, realized_basis}`` (``sleeves`` from ``fill_alloc``, ``sleeve`` when exactly
    one, ``tag`` from ``fills.tag``, ``usd`` = qty × price, ``fees`` the fill's estimate; ``lots`` the lots it closed
    ``{qty, sign, entry_price, opened_at}``; ``realized`` per ``closed_realized`` on ``closes``, the account marks'
    closes, ``marketdata.marks()`` by default). None when the ledger is unreadable. The match is cached until
    ``_ledger_stamp`` or ``since`` change; ``realized`` is computed on every read."""
    global _CLOSED_CACHE
    from lab.accounting import ledger
    floor = since.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    closes = marketdata.marks().get('closes') if closes is None else closes
    try:
        con = ledger._db()
        try:
            key = (str(ledger.DB), floor, _ledger_stamp(con))
            if _CLOSED_CACHE[0] == key:
                return [closed_realized(r, since, closes) for r in copy.deepcopy(_CLOSED_CACHE[1])]
            m = ledger.match(con, ledger.STRATEGY)
            trips = [t for t in m['closed'] + m['unmatched']
                     if t.get('exit') == 'fill' and t.get('exit_fill') and str(t.get('closed_at') or '')[:19] >= floor]
            ids = sorted({t['exit_fill'] for t in trips})
            lots = {}
            for t in trips:  # an unmatched close (pre-ledger) has no entry: opened before ``since``
                lots.setdefault(t['exit_fill'], []).append({'qty': t['qty'], 'sign': -1 if t.get('direction') == 'short' else 1,
                                                            'entry_price': t.get('entry_price'), 'opened_at': t.get('opened_at')})
            marks = ','.join('?' * len(ids))
            fills = [dict(r) for r in con.execute(f'SELECT id, symbol, side, qty, price, fee, at, tag FROM fills WHERE id IN ({marks}) '
                                                  'AND substr(at, 1, 19) >= ? ORDER BY at, id', (*ids, floor))] if ids else []
            owners = {}
            for fid, name, frac in (con.execute(f'SELECT fill_id, strategy, frac FROM fill_alloc WHERE fill_id IN ({marks}) '
                                                'ORDER BY frac DESC, strategy', ids) if ids else ()):
                owners.setdefault(fid, []).append({'sleeve': name, 'frac': frac})
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - informational: an unreadable ledger is closed_since null, never []
        traceback.print_exc()
        return None
    rows = [{'symbol': f['symbol'], 'side': f['side'], 'sleeve': owners[f['id']][0]['sleeve'] if len(owners.get(f['id']) or ()) == 1 else None,
             'sleeves': owners.get(f['id']) or [], 'tag': f['tag'], 'at': f['at'], 'qty': f['qty'], 'price': f['price'],
             'usd': round((f['qty'] or 0) * (f['price'] or 0), 2), 'fees': round(f['fee'] or 0, 2),
             'lots': lots.get(f['id']) or []} for f in fills]
    _CLOSED_CACHE = (key, copy.deepcopy(rows))
    return [closed_realized(r, since, closes) for r in rows]


def ledger_fees_since(since):
    """The ledger's fees (USD) on the strategy account's fills at or after ``since``; None when the ledger is
    unreadable."""
    from lab.accounting import ledger
    try:
        con = ledger._db()
        try:
            where, args = ledger._where(con, {'alpaca': ledger.STRATEGY})
            return con.execute(f'SELECT COALESCE(SUM(f.fee), 0) FROM fills f WHERE {where} AND substr(f.at, 1, 19) >= ?',
                               (*args, since.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'))).fetchone()[0]
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - informational: an unreadable ledger is fees_today null, never 0
        traceback.print_exc()
        return None


def _veto_store():
    """``lab.desk.evidence.veto_state`` of the live state dir, or a failed source when it raises."""
    try:
        from lab.trading import live
        from lab.desk import evidence
        return evidence.veto_state(live.STATE_DIR)
    except Exception as e:  # noqa: BLE001 - served as veto_record.status 'failed', never as "no vetoes"
        return {}, {'status': 'failed', 'reason': type(e).__name__}


def _scanner_counts():
    """Totals over every stored signal and headline (the ``total`` of /api/list?kind=signals|news)."""
    from lab.scanners import engine as scanners
    con = scanners._db()
    try:
        one = lambda sql: con.execute(sql).fetchone()[0]
        return {'signals': one('SELECT COUNT(*) FROM signals'), 'news': one('SELECT COUNT(*) FROM headlines')}
    finally:
        con.close()


def source_view(job):
    """A job's value, or after a failed run ``{error, failed_at, last_ok_at?}`` (no ``at``): never old figures as
    now."""
    if job.get('error') and job.get('at'):
        value = job.get('value')
        return {'error': re.sub(r'\s+', ' ', str(job['error']))[:120], 'failed_at': job['at'],
                **({'last_ok_at': value.get('at')} if isinstance(value, dict) and value.get('at') else {})}
    return job.get('value')


def _short_costs(journal: dict) -> dict:
    """``short_costs``: each Alpaca sleeve's recorded short dividends and stressed borrow, beside its model NAV."""
    try:
        from lab.accounting import short_costs
        return short_costs.view(journal.get('short_costs'))
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'[:160]}


TOKENIZED_GAP_BOOK_FIELDS = ('status', 'reason', 'nav', 'peak', 'drawdown', 'realized_usd', 'unrealized_usd',
                             'capital', 'inception', 'unavailable_streak', 'as_of')
TOKENIZED_GAP_STOP_FIELDS = ('side', 'qty', 'stop', 'stop_basis', 'basis_price', 'status', 'set_at', 'last_trade',
                             'last_trade_at', 'trigger_price', 'triggered_at')


def _short_limit_part(report) -> dict | None:
    """One report's ADR 0019 withholds: ``{run, as_of, withheld}`` (``withheld`` {} when it withheld nothing)."""
    if not isinstance(report, dict):
        return None
    return {'run': report.get('id'), 'as_of': report.get('at'), 'withheld': report.get('short_limit') or {}}


def tokenized_gap_view(journal: dict | None, error: str | None = None) -> dict:
    """``tokenized_gap``: the tokenized-gap sleeve's own risk state from the trader's journal (#2405 AC 4), read only;
    every part carries its ``as_of``.

    ``book``: ``journal['tokenized_gap']`` as ``value_tokenized_gap_book`` left it (fill NAV, peak, drawdown, realized and
    unrealized USD, status, reason); never valued yet: ``status`` ``unavailable`` with nulls, never zeros. ``kill``: the
    ``SLEEVE_KILLS`` rule, the latched record (``journal['killed']``), and ``state`` ``armed``, ``killed``, ``paused`` or
    ``book_unavailable`` with the reason (``live._tokenized_gap_held``). ``stops``: each position's stop record
    (``check_tokenized_gap_stops``), ``as_of`` its last check, else when it was set. ``short_limit``: the ADR 0019 withholds
    (account-wide, every sleeve) of the newest Alpaca session report and of the newest stored reconcile report (one that
    sent an order, ``live.reconcile_history``, or that only withheld or flagged, ``live.reconcile_flagged``), null when
    there is none. An unreadable journal: ``{error}``."""
    if error:
        return {'error': error}
    from lab.trading import live
    journal = journal if isinstance(journal, dict) else {}
    state = journal.get('tokenized_gap') if isinstance(journal.get('tokenized_gap'), dict) else {}
    if state.get('as_of'):
        book = {k: state.get(k) for k in TOKENIZED_GAP_BOOK_FIELDS}
    else:
        book = {k: None for k in TOKENIZED_GAP_BOOK_FIELDS} | {
            'status': 'unavailable', 'reason': 'the sleeve book has not been valued yet'}
    latched = (journal.get('killed') or {}).get(live.TOKENIZED_GAP_SLEEVE)
    rule = live.SLEEVE_KILLS.get(live.TOKENIZED_GAP_SLEEVE)
    held = live._tokenized_gap_held(journal)
    kill = {'state': held['skipped'] if held else 'armed', 'reason': (held or {}).get('reason'),
            'rule': {k: rule.get(k) for k in ('kill', 'decided', 'by')} if rule else None, 'latched': latched,
            'as_of': (latched or {}).get('at') or book['as_of']}
    stops = {sym: {k: st.get(k) for k in TOKENIZED_GAP_STOP_FIELDS} | {'as_of': st.get('checked_at') or st.get('set_at')}
             for sym, st in sorted((state.get('stops') or {}).items()) if isinstance(st, dict)}
    runs = [r for r in journal.get('runs') or [] if isinstance(r, dict) and r.get('session') in ('open', 'close')]
    reconciles = [r for r in journal.get('reconcile_runs') or [] if isinstance(r, dict)]
    flagged = journal.get('reconcile_flagged')  # #2682: the newest pass that only withheld or flagged
    if isinstance(flagged, dict) and (not reconciles or str(flagged.get('at') or '') > str(reconciles[-1].get('at') or '')):
        reconciles.append(flagged)
    return {'book': book, 'kill': kill, 'stops': stops,
            'short_limit': {'session': _short_limit_part(runs[-1] if runs else None),
                            'reconcile': _short_limit_part(reconciles[-1] if reconciles else None)}}


AI_RATINGS_BOOK_FIELDS = ('status', 'reason', 'nav', 'peak', 'drawdown', 'capital', 'realized_usd', 'unrealized_usd', 'inception', 'as_of')


def ai_ratings_view(journal: dict | None) -> dict | None:
    """``alphas[]``' input for the AI-ratings sleeve (ADR 0038, #3008), read only from the trader's journal: ``book``
    (``journal['ai_ratings']`` as ``value_sleeve_book`` left it: the fill NAV, its peak and drawdown, realized and
    unrealized USD, status, reason, ``as_of``), ``budget`` (what the sleeve may hold: the last weekly rebalance's) and
    ``holdings``, one per held name with its share count, average entry fill, last mark, unrealized USD and the rating it
    came from. ``killed``: the latched record. None when the sleeve has never been valued or held anything."""
    journal = journal if isinstance(journal, dict) else {}
    state = journal.get('ai_ratings') if isinstance(journal.get('ai_ratings'), dict) else {}
    sleeve = (journal.get('sleeves') or {}).get('ai-ratings')
    sleeve = sleeve if isinstance(sleeve, dict) else {}
    if not state.get('as_of') and not sleeve:
        return None
    marks, ratings = sleeve.get('marks') or state.get('marks') or {}, sleeve.get('ratings') or {}
    holdings = []
    for sym, pos in sorted((state.get('positions') or {}).items()):
        if not isinstance(pos, dict) or not pos.get('qty'):
            continue
        qty, entry, mark = pos.get('qty'), pos.get('entry_price'), marks.get(sym)
        r = ratings.get(sym) if isinstance(ratings.get(sym), dict) else {}
        holdings.append({'symbol': sym, 'qty': qty, 'entry_price': entry, 'mark': mark,
                         'unrealized_usd': round(qty * (mark - entry), 2) if entry is not None and mark is not None else None,
                         'rating': r.get('rating'), 'conviction': r.get('conviction'), 'rated_at': r.get('at')})
    stops = {sym: {k: st.get(k) for k in TOKENIZED_GAP_STOP_FIELDS} | {'as_of': st.get('checked_at') or st.get('set_at')}
             for sym, st in sorted((state.get('stops') or {}).items()) if isinstance(st, dict)}
    return {'book': {k: state.get(k) for k in AI_RATINGS_BOOK_FIELDS}, 'budget': sleeve.get('budget'), 'holdings': holdings,
            'stops': stops, 'rebalance': _ratings_rebalance(journal),
            'killed': (journal.get('killed') or {}).get('ai-ratings')}


AI_RATINGS_REBALANCE_FIELDS = ('week', 'exits', 'chosen', 'held_back', 'unsized', 'banded', 'beyond_top', 'label')


def _ratings_rebalance(journal: dict) -> dict | None:
    """The newest Alpaca session report's ratings result that ran a weekly rebalance (``rebalance`` True): the ISO week,
    the names it ``chosen``, its ``exits`` and ``held_back`` names with their reasons, ``unsized``, ``banded`` and how many
    Overweights fell ``beyond_top``. ``as_of`` is that session's time; None when no report carries one."""
    for run in reversed([r for r in journal.get('runs') or [] if isinstance(r, dict) and r.get('session') in ('open', 'close')]):
        r = run.get('ai_ratings')
        if isinstance(r, dict) and r.get('rebalance') is True:
            return {k: r.get(k) for k in AI_RATINGS_REBALANCE_FIELDS} | {'as_of': run.get('at')}
    return None


def sleeve_dollars_view(journal: dict | None, account_value: dict | None) -> dict:
    """``sleeve_dollars`` (#3009 item 3): the Alpaca strategy sleeves' dollar lines, allocation + realized + unrealized
    - fees = NAV (``lab.accounting.sleeve_dollars.view``), from the ledger read-only and the journal's fill book, with
    the account's equity and what no sleeve holds. A failure is ``{error}``, never an empty line."""
    from lab.accounting import ledger, sleeve_dollars
    journal = journal if isinstance(journal, dict) else {}
    acct = ((account_value or {}).get('account') or {}) if isinstance(account_value, dict) else {}
    try:
        con = ledger._ro(ledger.DB)
    except sqlite3.Error as e:
        return {'error': f'ledger unreadable ({type(e).__name__})'}
    try:
        where = ledger._where(con, {'alpaca': ledger.STRATEGY}) if con is not None else None
        last = journal.get('last') if isinstance(journal.get('last'), dict) else {}
        return sleeve_dollars.view(con, where, journal.get('fill_book'), acct.get('equity') if acct.get('status') == 'current' else None,
                                   as_of=last.get('at'))  # the session that last valued the books
    except Exception as e:  # noqa: BLE001 - one view never blanks the desk
        return {'error': f'{type(e).__name__}: {e}'[:160]}
    finally:
        if con is not None:
            con.close()


def desk():
    from lab.predmarkets import forecast_feed
    from lab.accounting import ledger
    from lab.scanners import engine as scanners
    n = DESK_ROWS
    account_value = JOBS['account']['value'] or {}
    kalshi = source_view(JOBS['kalshi'])
    trading = _kalshi_trading(n['kalshi_orders'], [p.get('ticker') for p in (kalshi or {}).get('positions') or []])
    summary = ledger.summary(n['trades'])
    try:  # #861: each fill's fee basis (reported / estimated / omitted) beside ``fee``, and the fee reconciliation
        recent = ledger.fee_fields(summary.get('recent_fills'))
        summary['fees_reported'] = ledger.fee_coverage(limit=n['trades'])
    except Exception as e:
        recent = summary.get('recent_fills')
        summary['fees_reported'] = {'error': f'{type(e).__name__}: {e}'[:160]}
    summary['recent_fills'] = fill_rows(recent, max(n['fills'], n['trades']))
    try:
        from lab.trading import live
        journal, journal_error = live._journal(), None
    except Exception as e:
        journal, journal_error = {}, f'{type(e).__name__}: {e}'[:160]
    valuations_error = None
    try:  # the durable valuation records (model and fill NAV per sleeve and session), read-only
        from lab.trading import live
        from lab.accounting import fill_nav
        valuations = fill_nav.history(fill_nav.read(live.STATE_DIR), fill_nav.read_attestations(live.STATE_DIR))
    except Exception as e:  # served as forward_fill.meta.status 'failed', never as "no records yet"
        traceback.print_exc()
        valuations, valuations_error = {}, f'{type(e).__name__}: {e}'[:160]
    con = scanners._db()
    try:
        curves = _scorecard_curves(con)
    finally:
        con.close()
    forecast_copy = forecast_feed.serving()  # one copy for both rows and review, even if refresh lands during this GET
    heartbeat, alive = liveness()  # the trader's and the account job's good runs, never any job's run (#538 C10)
    ai_ideas = slim_ai_ideas(account_value.get('ai_ideas'), vetoes=_veto_store())  # its scorecard is learning's too
    full = {
        'at': now_iso(), 'source': source_commit() or None, 'env': safety.env(),
        'bot': {'heartbeat': heartbeat, 'liveness': alive,
                'execute': account_value.get('execute'), 'configured': account_value.get('configured'),
                'strategies': account_value.get('strategies', []), 'trader': JOBS['trader']},
        'accounts': {'alpaca_strategy': alpaca_account(), 'kalshi_demo': kalshi, 'perps': perps_account(JOBS['hedge']),
                     'alpaca_positions': account_value.get('positions', []), 'alpaca_orders': account_value.get('orders', []),
                     'equity_curve': account_value.get('equity'), 'sleeves': slim_sleeves(account_value.get('sleeves')),
                     'ai_ideas': account_value.get('ai_ideas'), 'options': options_view(account_value.get('options')),
                     'last_run': slim_run(account_value.get('last')),
                     'recent_runs': recent_runs(journal.get('runs')),
                     'recent_reconciles': recent_reconciles(journal.get('reconcile_runs'))},
        'sleeve_history': sleeve_history(journal.get('runs'), journal.get('killed')), 'sleeve_valuations': valuations,
        'sleeve_valuations_error': valuations_error,
        'analyst': _analyst_docs((ai_ideas or {}).get('scorecard')), 'scorecard_curves': curves,
        'plan': JOBS['preview'], 'activity': activity_rows(n['activity']),
        'scorecards': scanners.scorecards(),
        'news': scanners.headlines(n['news']), 'ledger': summary, 'probes': JOBS['probes'],
        'forecasts': scanners.forecast_view(rows=forecast_copy['rows']),
        'routine': forecast_copy['report'],
        'kalshi_trading': trading, 'intel': JOBS['intel']['value'], 'brief': JOBS['brief']['value'],
        'hedge_job': JOBS['hedge']['value'], 'hedge_at': JOBS['hedge']['at'], 'hedge_error': JOBS['hedge']['error'],
        'ai_ideas': ai_ideas,
        'cross_venue': cross_venue(), 'tokenized': tokenized_view(), 'explore': explore_view(), 'settings': settings_view(),
        'stop_levels': account_value.get('stops'),  # positions_index[].stops' input (DESK_UNSERVED)
        'short_costs': _short_costs(journal),  # ADR 0019 OD6: short dividends and borrow beside the model NAV
        'tokenized_gap': tokenized_gap_view(journal, journal_error),  # the sleeve's book, kill, stops, short limits
        'ai_ratings': ai_ratings_view(journal),  # alphas[ai-ratings]'s input (DESK_UNSERVED)
        'sleeve_dollars': sleeve_dollars_view(journal, account_value),  # #3009: each sleeve's line in dollars
    }
    full |= v2_views(full)
    derived = _derived(full)
    full['venues'], error = venues_view(derived, trading, kalshi)
    if error:
        full['venues_error'] = error
    return light_desk(full, derived, fees=ledger_fees_since, closed=ledger_closed_since, marks=marketdata.marks())


def book_risk(jobs=None):
    """``book.risk``: the scheduler's ``risk`` job from ``JOBS`` (one ``job_snapshot``), never computed on request,
    labelled by its latest outcome so a failed or restored value never reads as current:

    * ``status: 'current'``: the value's fields with ``ok_at``; * ``status: 'restored'``: warm-restored, not yet
      run here; the value's fields, ``ok_at`` = ``restored.ok_at``, and ``restored`` ``{ok_at, source, at}``; *
      ``status: 'failed'``: ``{status, error, failed_at, ok_at}`` without figures (``ok_at`` the last good one, or
      the restored one when no run replaced it).

    Null while ``JOBS`` has no ``risk`` job or it has neither run nor been restored. A non-dict value goes under
    ``value``; these keys replace the value's own."""
    job = job_snapshot((JOBS if jobs is None else jobs).get('risk'))
    if job.get('error'):
        restored = job.get('restored') if isinstance(job.get('restored'), dict) else {}
        return {'status': 'failed', 'error': re.sub(r'\s+', ' ', str(job['error']))[:120], 'failed_at': job.get('at'),
                'ok_at': job.get('ok_at') or restored.get('ok_at')}
    value = job.get('value')
    if value is None:
        return None
    body = value if isinstance(value, dict) else {'value': value}
    restored = job.get('restored')
    if isinstance(restored, dict):
        return {**body, 'status': 'restored', 'ok_at': restored.get('ok_at'), 'restored': dict(restored)}
    return {**body, 'status': 'current', 'ok_at': job.get('ok_at')}


# ``/api/desk?view=core``: the 30 s poll's body, the full body without parts no page reads (the cloud routines read the
# default body). ``analyst.learning`` is cut to ``learning_core``. Every other key is as served without a view, and the
# default body is unchanged. Each drop is a key path from the root; a path whose step is not an object is left as it is.
DESK_VIEWS = ('core',)
DESK_CORE_DROPS = (('intel', 'overview'), ('intel', 'actives'), ('intel', 'unusual'), ('accounts', 'theses'),
                   ('ledger', 'unmatched_closes'), ('ledger', 'fees_reported'),
                   ('accounts', 'ai_ideas', 'closed'), ('short_costs',), ('accounts', 'equity_curve'),
                   ('scorecards', 'asset_calibration'), ('scorecards', 'calibration'),
                   ('plan', 'value', 'crypto', 'held_buys'), ('plan', 'value', 'crypto', 'stale_quotes'), ('plan', 'value', 'crypto', 'stale_sells'),
                   ('book', 'risk', 'replay_method'), ('kalshi_trading', 'last_cycle'), ('brief', 'our_book'),
                   ('costs', 'recent'))
# Each alpha's chart series, read only by its Research detail chart (default body): the core view drops the model NAV,
# divergence and expected-curve lines and thins forward P&L to DESK_CORE_SERIES_POINTS (``forward.series_n`` the served
# length). The fill series stays whole.
DESK_CORE_ALPHA_DROPS = (('forward_fill', 'model_nav'), ('divergence', 'series'), ('backtest', 'expected'))
DESK_CORE_SERIES_POINTS = 40


def thin_series(points, n=DESK_CORE_SERIES_POINTS):
    """At most ``n`` of ``points``, evenly spaced by index, always the first and the last; a short list is unchanged."""
    if not isinstance(points, list) or len(points) <= n or n < 2:
        return points
    step = (len(points) - 1) / (n - 1)
    return [points[round(i * step)] for i in range(n)]


def alpha_core(alpha):
    """An alpha row of the core view: ``DESK_CORE_ALPHA_DROPS`` left out, ``forward.series`` thinned (a copy)."""
    if not isinstance(alpha, dict):
        return alpha
    out = dict(alpha)
    for parent, key in DESK_CORE_ALPHA_DROPS:
        if isinstance(out.get(parent), dict) and key in out[parent]:
            out[parent] = {k: v for k, v in out[parent].items() if k != key}
    forward = out.get('forward')
    if isinstance(forward, dict) and isinstance(forward.get('series'), list) and len(forward['series']) > DESK_CORE_SERIES_POINTS:
        out['forward'] = {**forward, 'series': thin_series(forward['series']), 'series_n': len(forward['series'])}
    return out


def desk_view_name(query):
    """The ``view`` of ``/api/desk?view=…``: ``core``. Anything else is a ``BadQuery`` (``bad_view`` for an unknown
    name, ``bad_query`` for another, repeated or blank-keyed parameter), never the full body in its place."""
    view = parse_query(query, {'view'}).get('view')
    if view not in DESK_VIEWS:
        raise BadQuery('bad_view')
    return view


def learning_core(learning):
    """``analyst.learning`` cut to what Desk reads (desk-model.js ``passRecord``, ``callRecord``): veto statistics,
    each recent veto's reason code and score status, and the position calls' verdict and counts. A non-object is
    served as is."""
    vetoes = learning.get('vetoes') if isinstance(learning, dict) else None
    if not isinstance(vetoes, dict):
        return learning
    recent = [{k: r.get(k) for k in ('reason_code', 'score_status')} for r in vetoes.get('recent') or [] if isinstance(r, dict)]
    calls = learning.get('position_calls') if isinstance(learning.get('position_calls'), dict) else None
    slim = lambda g: {k: g.get(k) for k in ('n', 'pending', 'held_lost', 'mean_return_pct')} if isinstance(g, dict) else None  # noqa: E731
    return {'vetoes': {'analyst': vetoes.get('analyst'), 'recent': recent},
            'position_calls': calls and {'verdict': calls.get('verdict'), 'flagged': slim(calls.get('flagged')),
                                         'keep': slim((calls.get('by_verdict') or {}).get('keep'))}}


def without_path(obj, path):
    """``obj`` without the key at ``path``: copied along the path only, ``obj`` itself when a step is missing; never
    in place."""
    if not isinstance(obj, dict) or path[0] not in obj:
        return obj
    if len(path) == 1:
        return {k: v for k, v in obj.items() if k != path[0]}
    inner = without_path(obj[path[0]], path[1:])
    return obj if inner is obj[path[0]] else {**obj, path[0]: inner}


def desk_core(body):
    """The ``core`` view of a desk body: a copy without ``DESK_CORE_DROPS``, each alpha as ``alpha_core``; body
    unchanged."""
    if not isinstance(body, dict):
        return body
    out = dict(body)
    for path in DESK_CORE_DROPS:
        out = without_path(out, path)
    if isinstance(out.get('analyst'), dict) and 'learning' in out['analyst']:
        out['analyst'] = {**out['analyst'], 'learning': learning_core(out['analyst']['learning'])}
    if isinstance(out.get('alphas'), list):
        out['alphas'] = [alpha_core(a) for a in out['alphas']]
    return out


def api_desk(query, build=None):
    """``GET /api/desk?view=core``: ``desk_core`` of the desk body (``build``: ``desk`` by default); 400 on a bad
    view."""
    try:
        desk_view_name(query)
    except BadQuery as e:
        return 400, {'error': e.code}
    return 200, desk_core((build or desk_body)())


# The desk body built ahead of the poll: a serving process (``main``) keeps one body, rebuilt every ``DESK_REBUILD_S``
# while a client read it in the last ``DESK_WATCHED_S``. A body older than ``DESK_STALE_S`` is never served (that read
# builds it). The inbox write drops it. Importers never cache (``desk_body`` is ``desk()``).
DESK_REBUILD_S, DESK_WATCHED_S, DESK_STALE_S = 15, 120, 60
_DESK_CACHE = {'on': False, 'body': None, 'built': float('-inf'), 'read': float('-inf'), 'warming': False}
_DESK_CACHE_LOCK = threading.Lock()
_DESK_BUILD_LOCK = threading.Lock()  # one build at a time; a cold read waits on the warm thread's build and reuses it


def _desk_build(clock=time.monotonic):
    with _DESK_BUILD_LOCK:
        with _DESK_CACHE_LOCK:
            if _DESK_CACHE['body'] is not None and clock() - _DESK_CACHE['built'] < DESK_REBUILD_S:
                return _DESK_CACHE['body']
        body = desk()
        with _DESK_CACHE_LOCK:
            _DESK_CACHE.update(body=body, built=clock())
        return body


def _desk_warm(stop, clock=time.monotonic):
    """Rebuild the cached body every ``DESK_REBUILD_S`` while read; exit after ``DESK_WATCHED_S`` unread or on
    ``stop``."""
    try:
        while not stop.is_set():
            with _DESK_CACHE_LOCK:
                if clock() - _DESK_CACHE['read'] > DESK_WATCHED_S:
                    return
            try:
                _desk_build(clock)
            except Exception:  # noqa: BLE001 - the next read builds it itself and answers 500 there if it fails
                traceback.print_exc()
            stop.wait(DESK_REBUILD_S)
    finally:
        with _DESK_CACHE_LOCK:
            _DESK_CACHE['warming'] = False


def desk_body(clock=time.monotonic, stop=None):
    """``/api/desk``'s body: ``desk()``, or in a serving process the cached build younger than ``DESK_STALE_S``."""
    if not _DESK_CACHE['on']:
        return desk()
    with _DESK_CACHE_LOCK:
        _DESK_CACHE['read'] = clock()
        body = _DESK_CACHE['body'] if clock() - _DESK_CACHE['built'] < DESK_STALE_S else None
        start = not _DESK_CACHE['warming']
        _DESK_CACHE['warming'] = True
    if start:
        threading.Thread(target=_desk_warm, args=(stop or _DESK_STOP, clock), daemon=True, name='desk-warm').start()
    return body if body is not None else _desk_build(clock)


def desk_drop():
    """Forget the cached body (an inbox write changed what it shows); the next read builds it."""
    with _DESK_CACHE_LOCK:
        _DESK_CACHE.update(body=None, built=float('-inf'))


_DESK_STOP = threading.Event()


def forward_benchmarks():
    # JOBS only: the request never reads a ledger, a parquet or a reference provider.
    from lab.accounting import forward_benchmark
    return forward_benchmark.view(job_snapshot(JOBS.get('forward_benchmark')), datetime.now(timezone.utc))


def drifts():
    # The drift job's log (lab/research/drift.py), re-read only when it changes; a failed read serves no drift, never /api/desk's.
    try:
        from lab.trading import live
        from lab.research import drift
        return drift.served(live.STATE_DIR)
    except Exception:
        traceback.print_exc()
        return {}


COSTS_TTL_S = 300  # seconds one cost-ledger build is reused (it reads the whole ledger)


def v2_views(full):
    """The v2 desk fields (lab.desk.book, lab.desk.alphas; docs/product/ui-spec.md):
    ``accounts.okx_demo/.binance_testnet/.bybit_demo``, ``book``, ``alphas`` (with ``cost``) and ``costs``
    (``lab.accounting.costs.build``), from held data and the jobs' latest reads (no venue call). Each part fails into null on
    its own."""
    from lab.scanners import engine as scanners
    from lab.desk import alphas, book, sleeves
    acc = full.get('accounts') or {}
    out, snaps = {'accounts': acc, 'book': None, 'alphas': None}, {}
    try:
        snaps = book.snapshots(JOBS['venue_accounts'], JOBS['hedge'])
        out['accounts'] = acc | book.account_views(snaps, (JOBS['venue_accounts']['value'] or {}).get('bases'), full.get('hedge_job'),
                                                   acc.get('sleeves'))
    except Exception:
        traceback.print_exc()
        out['accounts'] = acc | dict.fromkeys(book.ACCOUNTS)
    try:
        hedge = hedge_view(full.get('hedge_job'), acc.get('kalshi_demo'), full.get('hedge_at'), full.get('hedge_error'))
        items = book.holdings(acc.get('alpaca_positions'), acc.get('sleeves'), acc.get('kalshi_demo'),
                              (full.get('kalshi_trading') or {}).get('sources'), snaps, full.get('hedge_job'))
        out['book'] = book.book_view(items, hedge, full.get('hedge_job'), acc.get('alpaca_positions'), snaps, acc.get('kalshi_demo'))
        out['book'] = {**out['book'], 'risk': book_risk()} if isinstance(out['book'], dict) else out['book']
        account_job = JOBS['account'].get('value') if isinstance(JOBS['account'].get('value'), dict) else {}
        out['alphas'] = alphas.build(full, items, hedge, latched=scanners.latched_stops(),
                                     forward_benchmarks=forward_benchmarks(), drifts=drifts(),
                                     stops=account_job.get('stops'),  # the trader's exit-rule state: leanings[].stopped
                                     # risk.live's realized part and leanings' executed stops: the ledger's fills since
                                     # the NAV points, priced against the journal's marks
                                     fills=alphas.ledger_fills(acc.get('sleeves')), journal=account_job.get('sleeves'),
                                     listing=sleeves.cached())
    except Exception:
        traceback.print_exc()
    try:  # the cost ledger (lab/accounting/costs.py): real cost per fill and per strategy against the backtest's, read-only
        from lab.accounting import costs
        out['costs'] = alphas._cached('costs', COSTS_TTL_S, costs.build)
        if isinstance(out['costs'], dict):  # each strategy row's state from the one sleeve list (#3011), on a copy
            out['costs'] = out['costs'] | {'strategies': sleeves.with_states(out['costs'].get('strategies') or [],
                                                                             'strategy', sleeves.cached())}
        out['alphas'] = costs.attach(out['alphas'], out['costs'])
    except Exception:
        traceback.print_exc()
        out['costs'] = None
    return out


def venue_equity(venue, query):
    """GET /api/equity?venue=okx|kalshi|binance|bybit: the account values lab.desk.book records, in today's shape."""
    from lab.desk import book
    period = (parse_qs(query).get('period') or ['1D'])[0]
    if venue == 'total':
        return total_equity(period)
    try:
        return 200, book.equity_view(venue, period)
    except ValueError as e:
        return 400, {'error': 'bad_venue' if venue not in book.SERIES else 'bad_period', 'detail': str(e)}


def total_equity(period):
    """GET /api/equity?venue=total: the Alpaca paper account (its daily portfolio history) and the OKX, Bybit and Kalshi
    demo accounts (``lab.desk.book`` daily bars) added by ``book.total_view``; an account whose read fails is named in
    ``excluded``, never counted as zero. Read-only: the recorded histories and the cached Alpaca history."""
    from lab.desk import book
    parts = {}
    try:
        parts['alpaca'] = marketdata.equity('ALL')
    except Exception as e:  # noqa: BLE001 - one account never blanks the total
        print(f'total equity: alpaca history failed ({type(e).__name__})', flush=True)
        parts['alpaca'] = None
    for venue in ('okx', 'bybit', 'kalshi'):
        parts[venue] = book.bars_view(venue)
    try:
        return 200, with_range_benchmarks(book.total_view(parts, period))
    except ValueError as e:
        return 400, {'error': 'bad_period', 'detail': str(e)}


def cross_venue():
    """``cross_venue`` in /api/desk: the latest cross-venue snapshot, ages measured now; null before the first run.
    Each ``events`` row gains ``freshness`` (``row_freshness``) against ``live.STALE_QUOTE``, the limit a quote may
    age before a crypto buy is held; ``updating`` while the ``marketdata`` job runs. Never reads a venue (#3667): in
    dev the call starts the job's run on a daemon thread when it is due (``scheduler.on_demand``)."""
    from lab.marketdata import cross
    scheduler.on_demand('marketdata')
    snaps = JOBS['marketdata']['value']
    block = cross.compact(snaps)
    if block is not None:  # v2 (docs/product/ui-spec.md "v2: trader room"): reference, venues, rows, events
        try:
            from lab.marketdata import board
            block |= board.cross_venue(snaps)
        except Exception as e:
            block['v2_error'] = f'{type(e).__name__}: {e}'[:160]
        if isinstance(block.get('events'), list):  # each quote's state, so the page never computes an age (#3350)
            from lab.trading import live
            now, running = datetime.now(timezone.utc), bool(job_snapshot(JOBS.get('marketdata')).get('running'))
            block['events'] = [{**e, 'freshness': row_freshness(e.get('at'), now, live.STALE_QUOTE.total_seconds(), running)}
                               if isinstance(e, dict) else e for e in block['events']]
    return block


TOKENIZED_EVERY_S = 60.0  # a 24/7 reading whose refresh started this long ago starts the next one (``serve_tokenized``)
TOKENIZED_PENDING = 'not read yet: the first 24/7 read since the restart is running'
TOKENIZED_OFF = 'not read: the 24/7 read is off in this process (not serving, or DESK_PAUSE=1)'
# ``tokenized_view``'s cache: the last good ``gap_signals`` value, the last refresh's failure ({error, at}, None after a
# success), and the background refresh ``serve_tokenized`` turns on (``stop``; None: off).
_TOKENIZED = {'value': None, 'error': None, 'stop': None, 'thread': None, 'started': float('-inf')}
_TOKENIZED_LOCK = threading.Lock()


def tokenized_view(clock=time.monotonic):
    """``tokenized`` in /api/desk: the tokenized equities' overnight gaps (``lab.scanners.tokenized.gap_signals``,
    ``DEFAULT_SYMBOLS`` on Hyperliquid, OKX and Bybit) as the last background read left them. Never reads upstream, so
    the request never waits on Yahoo or a venue (#3507: a cold read took 37 s); while ``serve_tokenized`` is on, a read
    that finds the last refresh started ``TOKENIZED_EVERY_S`` or more ago starts one on a daemon thread. Served: the
    last good value (its own ``as_of``), with ``refresh_error`` {error, at} when the latest refresh failed; before any
    good read, ``{symbols: {}, as_of: null}`` with ``error`` and ``error_at`` (it failed) or ``pending`` (why there is no
    read yet), never an empty block that looks read."""
    with _TOKENIZED_LOCK:
        value, error = _TOKENIZED['value'], _TOKENIZED['error']
        on = _tokenized_kick(clock())
    if value is not None:
        return {**value, 'refresh_error': error} if error else value
    if error:
        return {'symbols': {}, 'as_of': None, 'error': error['error'], 'error_at': error['at']}
    return {'symbols': {}, 'as_of': None, 'pending': TOKENIZED_PENDING if on else TOKENIZED_OFF}


def serve_tokenized(stop):
    """Turn on ``tokenized_view``'s background refresh (``main``, while it serves); the first Desk read starts the first
    read, and nothing is read while nobody reads; off again once ``stop`` is set. Off in tests and scripts, and under
    ``DESK_PAUSE=1``: the read fills the bar cache on the volume, which a restore must find untouched."""
    if scheduler.paused():
        return
    with _TOKENIZED_LOCK:
        _TOKENIZED.update(stop=stop, started=float('-inf'))


def _tokenized_kick(now):
    """Start one refresh when it is on and due (under ``_TOKENIZED_LOCK``); returns whether the refresh is on."""
    t = _TOKENIZED
    if t['stop'] is None or t['stop'].is_set():
        return False
    if (t['thread'] is None or not t['thread'].is_alive()) and now - t['started'] >= TOKENIZED_EVERY_S:
        thread = threading.Thread(target=_tokenized_refresh, daemon=True, name='tokenized-gaps')
        thread.start()
        t['thread'], t['started'] = thread, now
    return True


def _tokenized_refresh():
    """One background read of ``gap_signals``, never raising: a success replaces the value and clears the error; a
    failure keeps the last value and records ``{error, at}``."""
    try:
        from lab.scanners import tokenized
        value = tokenized.gap_signals()
    except Exception as e:  # noqa: BLE001 - display data: served as the refresh's failure, retried at the next due read
        with _TOKENIZED_LOCK:
            _TOKENIZED['error'] = {'error': f'{type(e).__name__}: {e}'[:160], 'at': now_iso()}
        return
    with _TOKENIZED_LOCK:
        _TOKENIZED.update(value=value, error=None)


def options_view(options):
    """``accounts.options``: the options sleeve's legs, structures (max loss at expiry) and Greeks at the newest recorded
    chain (``lab.quant.options_book``) of the account job's ``options`` value; a failure is ``{label, error}``, never
    an empty book."""
    from lab.quant import options_book
    try:
        from lab.core import desk_db
        return options_book.read(options, desk_db.DB)
    except Exception as e:  # noqa: BLE001 - one view never blanks the desk
        traceback.print_exc()
        return {'label': options_book.LABEL, 'error': f'{type(e).__name__}: {e}'[:160]}


def explore_view():
    """The explore box: running or not and why (gate, start date), then the trader's state (explore_trader.box_status)."""
    try:
        from lab.explore import trader as explore_trader
        return explore_trader.box_status()
    except Exception as e:
        return {'status': 'error', 'error': f'{type(e).__name__}: {e}'}


PERPS_FILLS_SCAN = 5000  # perps fill-log rows read to count them (``total``) or to filter them


def fill_rows(rows, n, perps=None):
    """Fill rows for the desk and ``/api/list?kind=fills``: ledger (Alpaca, Kalshi) and demo perps fills, newest
    first, with the v2 fields of the mainnet fill record (null when unrecorded) and each fill's ``sleeve`` by the one
    rule the Journal uses (``ledger.sleeve_fields``, #3007). ``perps``: fills already read by the caller; None reads
    the newest ``n``."""
    from lab.accounting import ledger
    from lab.marketdata import execution
    try:
        perps = execution.perps_fill_rows(n) if perps is None else perps
    except Exception:
        perps = []
    merged = sorted([*(rows or []), *perps], key=lambda r: str(r.get('at') or ''), reverse=True)[:n]
    return ledger.sleeve_fields(execution.fill_fields(merged))


def venues_view(derived, trading, kalshi):
    """(``venues[]`` in /api/desk, error): the venues from lab.marketdata.execution with what the jobs know (account
    reads, orders sent); on a failure (None, the reason), which the desk serves as ``venues: null`` and
    ``venues_error``. A venue no job read has ``connected: null`` and ``connected_why``: why it was not read, so a
    page counts it apart from a failed connection (#2360)."""
    from lab.marketdata import execution
    acct, kjob, hjob = JOBS['account'], JOBS['kalshi'], JOBS['hedge']
    perps_at = scheduler.perps_venue()
    status = {'alpaca': {'connected': None if not acct['at'] else not acct['error'] and bool((acct['value'] or {}).get('account')),
                         'at': acct['at'], 'orders_24h': derived.get('alpaca_sent_24h')},
              'kalshi': {'connected': None if not kjob['at'] else isinstance(kalshi, dict) and not kalshi.get('error'),
                         'at': kjob['at'], 'orders_24h': (trading or {}).get('sent_24h')}}
    perps = perps_account(hjob) or {}
    if hjob['at'] and perps:
        status[perps_at] = {'connected': perps.get('equity') is not None and not perps.get('error'),
                            'at': perps.get('at') or hjob['at']}
    why = {'alpaca': 'not read yet: the account job has not run since the restart',
           'kalshi': 'not read yet: the Kalshi job has not run since the restart',
           perps_at: 'not read yet: the demo perps job has not run since the restart'}
    # #3064: the venue_accounts job reads the accounts the hedge job does not (Bybit demo spot, the Binance testnet)
    from lab.desk import book
    for label, acct in ((JOBS['venue_accounts']['value'] or {}).get('accounts') or {}).items():
        vid = book.VENUE_OF_LABEL.get(label)
        if vid in status or not isinstance(acct, dict):
            continue
        if acct.get('keys') is False:
            why[vid] = 'not read: no keys for its account'
            continue
        status[vid] = {'connected': not acct.get('error'), 'at': acct.get('at') or acct.get('failed_at')}
    try:
        rows = execution.venues(status)
        for v in rows:
            if v.get('connected') is None:
                v['connected_why'] = why.get(v.get('id')) or (
                    f"not read: no account job reads it (demo perps run on {str(perps_at).upper()}, PERPS_VENUE)"
                    if v.get('id') in ('okx', 'bybit') else 'not read: no account job reads it')
        return rows, None
    except Exception as e:
        traceback.print_exc()
        return None, f'{type(e).__name__}: {e}'[:160]


def markets_cross_snapshot(coin):
    """One coin's snapshot: the marketdata job's when it is at most CROSS_TTL old, else a fresh one (cached)."""
    from lab.marketdata import cached, cross, now_ms, parse_ms
    snap = (JOBS['marketdata']['value'] or {}).get(coin)
    if snap and now_ms() - (parse_ms(snap.get('at')) or 0) <= CROSS_TTL * 1000:
        return snap
    return cached(('cross', coin), CROSS_TTL, lambda: cross.snapshot(coin, deadline=MARKETDATA_WAIT))


def markets_cross(query):
    """GET /api/markets/cross?symbol=BTC: every venue's mid, spread, size, funding and basis for one coin
    (read-only)."""
    from lab.marketdata import cross
    from lab.marketdata import board
    params = dict(parse_qsl(query or '', keep_blank_values=True))
    coin = (params.get('symbol') or 'BTC').strip().upper()
    rng = (params.get('range') or '1D').strip().upper()
    if set(params) - {'symbol', 'range'} or len(query or '') > 100:
        return 400, {'error': 'bad_request', 'detail': 'the parameters are symbol and range'}
    if coin not in cross.ALLOWED:
        return 400, {'error': 'bad_symbol', 'detail': 'symbol is one of ' + ', '.join(cross.ALLOWED)}
    if rng not in board.RANGES:
        return 400, {'error': 'bad_range', 'detail': 'range is one of ' + ', '.join(board.RANGES)}
    return 200, cross.refresh(markets_cross_snapshot(coin)) | board.detail(coin, rng)


def list_source(kind, window, filters=None):
    """Rows of one list, newest (or most relevant) first: at least ``window`` of them when that many
    exist, and the total (None when counting would mean reading everything). ``filters``: ``list_request``'s."""
    from lab.accounting import ledger
    from lab.scanners import engine as scanners
    filters = filters or {}
    acct, intel = JOBS['account']['value'] or {}, JOBS['intel']['value'] or {}
    fixed = {'positions': lambda: top_positions(named_positions(acct.get('positions'))), 'orders': lambda: acct.get('orders') or [],
             'intel_news': lambda: rank_news(intel, acct.get('positions')), 'forecasts': scanners.forecast_view,
             **{k: (lambda k=k: [r for r in fraction_rows(intel.get(k)) if not illiquid(r)]) for k in SCREENERS}}
    if kind in fixed:
        rows = fixed[kind]()
        if kind == 'orders' and filters.get('since'):
            rows = order_since(kind, rows, filters['since'])
        return rows, len(rows)
    if kind == 'activity':
        return activity_rows(window + 1, exclude=filters.get('exclude', ())), None
    if kind == 'analyst_posts':
        return analyst_posts(window + 1), None
    if kind == 'kalshi_orders':
        if filters.get('since'):
            return kalshi_orders_since(window, filters['since'])
        view = _kalshi_trading(window)
        return view['orders'], view['total']
    if kind in ('signals', 'news'):
        rows = scanners.recent_signals(window) if kind == 'signals' else scanners.headlines(window)
        return rows, _scanner_counts()[kind]
    con = ledger._db()  # fills, trades
    try:
        if kind == 'fills':
            from lab.marketdata import execution
            where, args = fill_where(filters)
            keep = fill_match(filters)
            rows = [dict(r) for r in con.execute(f'SELECT * FROM fills{where} ORDER BY at DESC LIMIT ?', (*args, window))]
            perps = [r for r in execution.perps_fill_rows(PERPS_FILLS_SCAN) if keep is None or keep(r)]  # read once
            return fill_rows(rows, window, perps), con.execute(f'SELECT COUNT(*) FROM fills{where}', args).fetchone()[0] + len(perps)
        if kind == 'kalshi_fills':  # the ledger's Kalshi demo fills, all of them (``total``), shaped like ``fills``
            from lab.marketdata import execution
            rows = [dict(r) for r in con.execute("SELECT * FROM fills WHERE venue='kalshi' ORDER BY at DESC LIMIT ?", (window,))]
            return execution.fill_fields(rows), con.execute("SELECT COUNT(*) FROM fills WHERE venue='kalshi'").fetchone()[0]
        closed = list(reversed(ledger.round_trips(con)[0]))
        return closed[:window], len(closed)
    finally:
        con.close()


def fixture_source(full):
    """The same lists from a saved full desk payload (dev review with DESK_FIXTURES)."""
    acc, ledger, intel = full.get('accounts') or {}, full.get('ledger') or {}, full.get('intel') or {}
    lists = {'positions': lambda: top_positions(named_positions(acc.get('alpaca_positions'))), 'orders': lambda: acc.get('alpaca_orders'),
             'kalshi_orders': lambda: (full.get('kalshi_trading') or {}).get('orders'), 'signals': lambda: full.get('opportunities'),
             'news': lambda: full.get('news'), 'activity': lambda: full.get('activity'), 'fills': lambda: ledger.get('recent_fills'),
             'kalshi_fills': lambda: [f for f in ledger.get('recent_fills') or [] if isinstance(f, dict) and f.get('venue') == 'kalshi'],
             'trades': lambda: ledger.get('closed'),
             'forecasts': lambda: full.get('forecasts'), 'intel_news': lambda: rank_news(intel, acc.get('alpaca_positions')),
             'analyst_posts': lambda: [],  # not in a saved desk payload
             **{k: (lambda k=k: [r for r in (intel_units(intel).get(k) or []) if not illiquid(r)]) for k in SCREENERS}}

    def source(kind, window, filters=None):
        filters = filters or {}
        rows = lists[kind]() or []
        if kind == 'activity':  # saved production rows: served as the live list serves them
            rows = [r for r in rows if not quiet_activity(r) and not (isinstance(r, dict) and r.get('kind') in filters.get('exclude', ()))]
        keep = fill_match(filters) if kind == 'fills' else None
        if keep is not None:
            rows = [r for r in rows if keep(r)]
        if kind in ORDER_TIME and filters.get('since'):
            rows = order_since(kind, rows, filters['since'])
        return rows, len(rows)
    return source


def api_list(query, source=None):
    try:
        kind, offset, limit, filters = list_request(query)
    except BadQuery as e:
        return 400, {'error': e.code}
    items, total = (source or list_source)(kind, offset + limit, filters)
    body = page(kind, items, offset, limit, total)
    if kind == 'activity':  # the rows carry their venue at the top level (#538 B4), from the live log and from saved fixtures alike
        body['items'] = [with_venue(r) for r in body['items']]
    return 200, body


# The own-data studies' exports (#2259, #2260): each kind's rows, the time ``since``/``until`` compare, read-only.
STUDY_TIME = {'costs': 'at', 'review_calls': 'at', 'ai_ideas_closed': 'exited_at', 'signals': 'resolved_at'}
EXPORT_KINDS = ('fills', 'orders', 'positions', 'trades') + tuple(STUDY_TIME)
EXPORT_MAX = 5000  # rows per export: the ledger holds 655 fills after four weeks, so this covers a year at the current pace
STUDY_EXPORT_MAX = 20000  # rows per study export; a range holding more is refused with its count, never cut


def csv_bytes(rows):
    """``rows`` as one CSV (UTF-8 BOM, keys in first-appearance order, nested as JSON, None empty, numbers as
    printed)."""
    columns = list(dict.fromkeys(k for r in rows if isinstance(r, dict) for k in r))
    out = io.StringIO()
    w = csv.writer(out, lineterminator='\r\n')
    w.writerow(columns)
    for r in rows:
        if not isinstance(r, dict):
            continue
        w.writerow(['' if v is None else 'true' if v is True else 'false' if v is False else
                    json.dumps(v, default=str, separators=(',', ':')) if isinstance(v, (dict, list)) else v for v in (r.get(c) for c in columns)])
    return ('\ufeff' + out.getvalue()).encode('utf-8')


def study_costs():
    """Every ledger fill's cost row (``lab.accounting.costs.fill_costs``: fee and its basis, impact, shortfall, delay, owners as
    [strategy, fraction] pairs, notional), or the reason the ledger could not be read."""
    from lab.accounting import costs
    rows, sources = costs.fill_costs()
    if sources.get('ledger') != 'read':
        return None, f"ledger {sources.get('ledger')}"
    return [r | {'fill_record': sources.get('fill_record')} for r in rows], None


def study_review_calls():
    """The analyst's scored position calls on rule-sleeve holdings (``lab.analyst.review_calls.read_rows``)."""
    from lab.trading import live
    from lab.analyst import review_calls
    rows = review_calls.read_rows(live.STATE_DIR)
    if rows is None:
        return None, f'no per-call rows in {review_calls.FILE} yet: the hourly veto job rebuilds it'
    return rows, None


def study_ai_ideas_closed():
    """The AI-ideas sleeve's closed ideas as ``accounts.ai_ideas.closed`` (status closed, fill-priced), every one the
    journal keeps (its last 300, ``lab.trading.live._ai_close``), read from the journal file."""
    from lab.trading import live
    try:
        book = live._journal().get('ai_ideas')
    except (OSError, ValueError) as e:
        return None, f'journal unreadable: {type(e).__name__}'
    if not isinstance(book, dict):
        return [], None  # no AI idea was ever booked
    return [c for c in book.get('closed') or [] if isinstance(c, dict) and c.get('status', 'closed') == 'closed'], None


def study_signals(db=None):
    """Every stored scanner signal with ``resolved_at`` set (settled or voided), ``meta`` parsed; opened read-only."""
    from lab.accounting import costs
    from lab.scanners import engine as scanners
    try:
        con = costs._ro(scanners.DB if db is None else db)
        if con is None:
            return None, 'scanners.sqlite missing'
        try:
            rows = [dict(r) for r in con.execute('SELECT * FROM signals WHERE resolved_at IS NOT NULL')]
        finally:
            con.close()
    except sqlite3.Error as e:
        return None, f'scanners.sqlite: {type(e).__name__}'
    for r in rows:
        try:
            r['meta'] = json.loads(r.get('meta') or '{}')
        except ValueError:
            pass  # served as stored
    return rows, None


STUDY_SOURCES = {'costs': study_costs, 'review_calls': study_review_calls, 'ai_ideas_closed': study_ai_ideas_closed,
                 'signals': study_signals}


def study_window(rows, field, since, until):
    """``rows`` whose ``field`` is at or after ``since`` and before ``until`` (UTC seconds or None), newest first; a row
    whose time does not parse is kept only when the range is open."""
    def utc(row):
        at = _when(row.get(field)) if row.get(field) else None
        return None if at is None else (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    lo, hi = (datetime.fromisoformat(v).replace(tzinfo=timezone.utc) if v else None for v in (since, until))
    timed = [(utc(r), r) for r in rows if isinstance(r, dict)]
    kept = [(t, r) for t, r in timed if (t is not None and (lo is None or t >= lo) and (hi is None or t < hi))
            or (t is None and lo is None and hi is None)]
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    return [r for _, r in sorted(kept, key=lambda tr: tr[0] or epoch, reverse=True)]


def study_export(kind, query, sources=None):
    """``api_export`` for a ``STUDY_TIME`` kind: ``since``/``until`` (``since_param``; ``until`` exclusive) on the
    kind's time, newest first, all rows or a 400 ``too_many_rows`` above ``STUDY_EXPORT_MAX``; a source that cannot be
    read is a 503 with its reason, never an empty file."""
    try:
        q = parse_query(query, {'kind', 'since', 'until'})
        since, until = (since_param(q[k]) if q.get(k) else None for k in ('since', 'until'))
    except BadQuery as e:
        return 400, {'error': e.code}, None
    if since and until and until <= since:
        return 400, {'error': 'bad_range', 'detail': 'until must be after since'}, None
    rows, reason = (sources or STUDY_SOURCES)[kind]()
    if rows is None:
        return 503, {'error': 'source_unavailable', 'detail': reason}, None
    rows = study_window(rows, STUDY_TIME[kind], since, until)
    if len(rows) > STUDY_EXPORT_MAX:
        return 400, {'error': 'too_many_rows', 'detail': f'{len(rows)} rows; at most {STUDY_EXPORT_MAX}: narrow since/until'}, None
    return 200, csv_bytes(rows), f"{kind}-{datetime.now(timezone.utc):%Y-%m-%d}.csv"


def api_export(query, source=None, study_sources=None):
    """``GET /api/export?kind=fills|orders|positions|trades[&symbol=…][&since=…]``: the rows ``/api/list`` serves for
    the kind, newest first, up to ``EXPORT_MAX``, as a CSV attachment ``<kind>-<UTC date>.csv``, with the list's
    filters (``list_request``; ``offset``/``limit`` ignored). ``kind=costs|review_calls|ai_ideas_closed|signals
    [&since=…][&until=…]``: the own-data studies' rows (``study_export``). Returns ``(200, bytes, filename)`` or
    ``(400|503, {error}, None)``. Read-only, behind the dashboard login or analyst token."""
    kind = dict(parse_qsl(query or '', keep_blank_values=True)).get('kind')
    if kind in STUDY_TIME:
        return study_export(kind, query, study_sources)
    try:
        kind, _, _, filters = list_request(query)
    except BadQuery as e:
        return 400, {'error': e.code}, None
    if kind not in EXPORT_KINDS:
        return 400, {'error': 'bad_kind', 'detail': 'kind is one of ' + ', '.join(EXPORT_KINDS)}, None
    items, _total = (source or list_source)(kind, EXPORT_MAX, filters)
    rows = [r for r in (items or [])[:EXPORT_MAX] if isinstance(r, dict)]
    return 200, csv_bytes(rows), f"{kind}-{datetime.now(timezone.utc):%Y-%m-%d}.csv"


def api_records(query, db=None):
    """``GET /api/records[?stream=…][&since=…][&before=…][&limit=…]`` (ADR 0028): desk database records, read-only
    (``lab.core.desk_db.read_records``). No ``stream``: every stream with its rows and newest time. ``since`` an ISO
    time, ``before`` the previous page's ``next``, ``limit`` 1-500 (default 100). Behind the dashboard login or
    analyst token."""
    from lab.core import desk_db
    try:
        q = parse_query(query or '', {'stream', 'since', 'before', 'limit'})
        limit = _bounded_int(q.get('limit'), 100, 1, desk_db.READ_MAX, 'bad_limit')
    except BadQuery as e:
        return 400, {'error': e.code}
    before = q.get('before')
    if before is not None and not re.fullmatch(r'[1-9][0-9]{0,11}', before):
        return 400, {'error': 'bad_before'}
    stream, since = q.get('stream') or None, q.get('since') or None
    if stream is not None and not re.fullmatch(r'[a-z0-9_./-]{1,80}', stream):
        return 400, {'error': 'bad_stream'}
    if since is not None and not re.fullmatch(r'[0-9T:+.Z-]{4,40}', since):
        return 400, {'error': 'bad_since'}
    db = Path(os.environ['LAB_LIVE_DIR']) / 'desk.sqlite' if db is None else db
    return 200, desk_db.read_records(db, stream, since, None if before is None else int(before), limit)


def api_ratings(query='', db=None):
    """``GET /api/ratings`` (#2478): the Quant Desk ratings, the newest per name with its Street summary and the
    agreement with the Street (``lab.ratings.store.view``), and ``record``: the desk's and the banks' calls scored
    the same way (``lab.ratings.scorecard``, written hourly by the veto job; ``status`` pending before its first run).
    Takes no query. Behind the dashboard login or analyst token."""
    from lab.core import desk_db
    from lab.ratings import scorecard, store
    try:
        parse_query(query or '', set())
    except BadQuery as e:
        return 400, {'error': e.code}
    db = Path(os.environ['LAB_LIVE_DIR']) / 'desk.sqlite' if db is None else db
    con = desk_db.connect(db)
    try:
        body = store.view(con)
    finally:
        con.close()
    return 200, {**body, 'feed': ratings_source(db=db), 'record': scorecard.read(Path(db).parent)}


def api_lookup(query='', db=None, state_dir=None):
    """``GET /api/lookup?symbol=`` (#2941): the desk's view on one ticker, held or not (``lab.desk.lookup.view``): its
    newest rating, what the ``ai-ratings`` sleeve does about it at the next session and why (the trader's own
    selection, worded), the sleeves that hold it and its newest decision records. ``symbol`` is the only key, upper-cased,
    and must be a ticker (``lab.desk.lookup.symbol``, 400 ``bad_symbol``). No model call, no fetch. Behind the dashboard
    login or analyst token."""
    from lab.core import desk_db
    from lab.desk import lookup
    from lab.trading import live
    try:
        q = parse_query(query or '', {'symbol'})
    except BadQuery as e:
        return 400, {'error': e.code}
    symbol = lookup.symbol(q.get('symbol'))
    if symbol is None:
        return 400, {'error': 'bad_symbol'}
    db = Path(os.environ['LAB_LIVE_DIR']) / 'desk.sqlite' if db is None else db
    state_dir = live.STATE_DIR if state_dir is None else Path(state_dir)
    journal, journal_src = lookup.state(state_dir / 'state.json')
    con = desk_db.connect(db)
    try:
        return 200, lookup.view(symbol, con, journal, journal_src, state_dir)
    finally:
        con.close()


def api_forecasts(query=''):
    """``GET /api/forecasts`` (ADR 0028): the served forecast copy, both files as JSON
    (``lab.predmarkets.forecast_feed.current_copy``), for the forecaster to post back to ``/api/inbox?kind=forecasts``. Takes
    no query."""
    from lab.predmarkets import forecast_feed
    try:
        parse_query(query or '', set())
    except BadQuery as e:
        return 400, {'error': e.code}
    return 200, forecast_feed.current_copy()


def api_execution(query=''):
    """``GET /api/execution[?venue=.][&alpha=.][&limit=.]``: execution quality analytics (slippage percentiles, fill
    latency breakdown, price improvement, and venue breakdown)."""
    from lab.marketdata import execution
    try:
        q = parse_query(query or '', {'venue', 'alpha', 'limit'})
        limit = _bounded_int(q.get('limit'), 500, 1, 5000, 'bad_limit')
    except BadQuery as e:
        return 400, {'error': e.code}
    return 200, execution.metrics(venue=q.get('venue'), alpha=q.get('alpha'), limit=limit)


WIKI_DIR = REPO / 'docs' / 'wiki'
WIKI_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){0,3}')
WIKI_MAX_BYTES = 512 * 1024


def wiki_file(name):
    """The wiki page ``name`` (``Home``, ``Sessions/2026-11-09``) as a file under docs/wiki, else None.

    Allow-list: a plain name of letters, digits, ``_ . -`` in at most four ``/`` parts, no ``..``; ``.md`` is added here,
    never taken from the caller. The path must be a regular file whose fully resolved location is inside docs/wiki, so a
    symlink pointing out of it (or a symlinked part) is refused."""
    if not WIKI_NAME.fullmatch(name or '') or '..' in name:
        return None
    root = WIKI_DIR.resolve()
    path = WIKI_DIR.joinpath(*name.split('/')).with_name(name.split('/')[-1] + '.md')
    try:
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            return None
        return path if path.stat().st_size <= WIKI_MAX_BYTES else None
    except OSError:
        return None


def wiki_entry(name, path):
    text = path.read_text(encoding='utf-8', errors='replace')
    heading = next((line[2:].strip() for line in text.splitlines() if line.startswith('# ')), '')
    updated = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'name': name, 'title': heading or name.rsplit('/', 1)[-1].replace('-', ' '), 'path': f'docs/wiki/{name}.md',
            'updated': updated}, text


def api_wiki(query=''):
    """``GET /api/wiki`` lists the pages of docs/wiki (the repo's own files, read-only; ``updated`` is the file's mtime,
    UTC); ``?page=<name>`` returns one page with its ``markdown``. Same login as every /api read."""
    try:
        q = parse_query(query or '', {'page'})
    except BadQuery as e:
        return 400, {'error': e.code}
    if 'page' in q:
        path = wiki_file(q['page'])
        if path is None:
            return 404, {'error': 'not_found'}
        entry, text = wiki_entry(q['page'], path)
        return 200, {**entry, 'markdown': text}
    names = []
    if WIKI_DIR.is_dir():
        names = sorted(p.relative_to(WIKI_DIR).with_suffix('').as_posix() for p in WIKI_DIR.rglob('*.md'))
    pages = [wiki_entry(n, f)[0] for n in names if (f := wiki_file(n))]
    pages.sort(key=lambda e: (e['name'] != 'Home', e['name']))
    return 200, {'at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'pages': pages}


DIAGRAM_DIR = REPO / 'docs' / 'architecture' / 'diagrams'
DIAGRAM_ROUTE = re.compile(r'/diagrams/([a-z0-9][a-z0-9-]{0,63})\.svg')
DIAGRAM_MAX_BYTES = 1024 * 1024


def diagram_file(path):
    """The rendered diagram a wiki page embeds (``/diagrams/<name>.svg``, docs/architecture/diagrams), else None. Same
    allow-list as wiki_file: a plain lower-case name, ``.svg`` added by the route, a regular file inside the folder."""
    m = DIAGRAM_ROUTE.fullmatch(path or '')
    if not m:
        return None
    file = DIAGRAM_DIR / f'{m.group(1)}.svg'
    try:
        if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(DIAGRAM_DIR.resolve()):
            return None
        return file if file.stat().st_size <= DIAGRAM_MAX_BYTES else None
    except OSError:
        return None


def api_detail(query, plan=None, board=None):
    """``kind=plan``: the full next-session plan. ``kind=experiment&name=…``: one experiment's holdout and benchmark
    curves."""
    try:
        kind, name = detail_query(query)
    except BadQuery as e:
        return 400, {'error': e.code}
    if kind == 'plan':
        return 200, {'kind': 'plan', 'plan': JOBS['preview'] if plan is None else plan}
    if kind == 'forward_benchmark':
        from lab.accounting import forward_benchmark
        body = forward_benchmark.detail(job_snapshot(JOBS.get('forward_benchmark')), name, datetime.now(timezone.utc))
        return (200, body) if body is not None else (404, {'error': 'unknown_sleeve'})
    board = research()['leaderboard'] if board is None else board
    for e in (board or {}).get('experiments') or []:
        if e.get('experiment') == name:
            return 200, {'kind': 'experiment', 'experiment': name, **{k: e.get(k) for k in CURVES}}
    return 404, {'error': 'unknown_experiment'}


def evidence_query(query):
    """``kind=position|sleeve|order|verdict|market|decision|veto|retro&id=<id>`` (lab/desk/evidence.py ``IDS``), each once,
    nothing else."""
    from lab.desk import evidence
    q = parse_query(query, {'kind', 'id'})
    if q.get('kind') not in evidence.KINDS:
        raise BadQuery('bad_kind')
    if not evidence.valid_id(q['kind'], q.get('id')):
        raise BadQuery('bad_id')
    return q['kind'], q['id']


def _alpaca_evidence(now):
    """The Alpaca strategy account's positions and latest orders as the account job holds them, with its state."""
    from lab.trading import live
    from lab.desk import evidence
    job = JOBS['account']
    value = job.get('value') if isinstance(job.get('value'), dict) else {}
    src = evidence.job_source(job, CADENCE['account'], now, last_ok_at=live.last_good_at(value))
    if src['status'] in ('ok', 'stale') and value.get('configured') is False:
        src = evidence.source('missing', None, 'not_configured')
    ok = src['status'] in ('ok', 'stale')
    return {'src': src, 'positions': value.get('positions') or [] if ok else [], 'orders': value.get('orders') or [] if ok else []}


def api_evidence(query):
    """GET /api/evidence?kind=…&id=… (docs/product/ui-spec.md "Evidence contract"): what the desk holds about one entity,
    each fact with source, freshness, environment and basis. Bounded reads of job values, the journal and results
    files only: no venue, provider or model call."""
    from lab.desk import evidence
    try:
        kind, ident = evidence_query(query)
    except BadQuery as e:
        return 400, {'error': e.code}
    now = datetime.now(timezone.utc)
    results = REPO / 'lab' / 'results'
    board, board_src = evidence.leaderboard(results / 'leaderboard.json')
    research_dirs = {'results_dir': results, 'experiments_dir': REPO / 'lab' / 'experiments'}
    snaps = JOBS['marketdata']['value'] if isinstance(JOBS['marketdata']['value'], dict) else {}
    if kind == 'position':
        kalshi = JOBS['kalshi']
        k_src = evidence.job_source(kalshi, CADENCE['kalshi'], now)
        k_value = kalshi.get('value') if isinstance(kalshi.get('value'), dict) else {}
        return 200, evidence.position(ident, alpaca=_alpaca_evidence(now),
                                      kalshi={'src': k_src, 'positions': k_value.get('positions') or [] if k_src['status'] in ('ok', 'stale') else []},
                                      experiments=set(board['rows']), coins=set(snaps))
    if kind == 'verdict':
        from lab.desk import alphas
        return 200, evidence.verdict(ident, board=board, board_src=board_src, sleeves=set(alphas.sleeve_specs()), **research_dirs)
    from lab.trading import live
    journal_doc, journal_src = evidence.journal(live.STATE_DIR / 'state.json')
    alpaca = _alpaca_evidence(now)
    if kind == 'sleeve':
        from lab.desk import alphas
        return 200, evidence.sleeve(ident, journal_doc=journal_doc, journal_src=journal_src, specs=alphas.sleeve_specs(), board=board,
                                    board_src=board_src, positions=alpaca['positions'], now=now, **research_dirs)
    # The decision trace (lab/trading/decision_trace.py) loads lazily, only for order/decision evidence; repeated calls
    # tail-read what the file grew by.
    if kind == 'order':
        traces, trace_src = evidence.traces(live.STATE_DIR)
        return 200, evidence.order(ident, account_src=alpaca['src'], orders=alpaca['orders'], journal_doc=journal_doc, journal_src=journal_src,
                                   traces=traces, trace_src=trace_src)
    if kind == 'decision':
        traces, trace_src = evidence.traces(live.STATE_DIR)
        vals, vals_src = evidence.valuations(live.STATE_DIR)
        return 200, evidence.decision(ident, traces=traces, trace_src=trace_src, journal_doc=journal_doc, journal_src=journal_src,
                                      account_src=alpaca['src'], orders=alpaca['orders'], valuations=vals, valuations_src=vals_src)
    if kind == 'veto':  # the AI sleeve's scored vetoes (lab/analyst/vetoes.py, #122 C22): hypothetical, never P&L
        state, v_src = evidence.veto_state(live.STATE_DIR)
        return 200, evidence.veto(ident, state=state, src=v_src, now=now)
    if kind == 'retro':
        rows, r_src = evidence.retro_state(live.STATE_DIR)
        return 200, evidence.retro(ident, retros=rows, src=r_src)
    from lab.marketdata import cross  # kind == 'market': the marketdata job's last snapshot, never a fetch
    m_src = evidence.job_source(JOBS['marketdata'], CADENCE['marketdata'], now)
    snap = snaps.get(ident) if m_src['status'] in ('ok', 'stale') and isinstance(snaps.get(ident), dict) else None
    return 200, evidence.market(ident, src=m_src, snap=cross.refresh(snap) if snap else None, coins=snaps if m_src['status'] in ('ok', 'stale') else (),
                                positions=alpaca['positions'])


NOTIFY_PARAMS = frozenset({'cursor', 'limit', 'category'})
NOTIFY_QUERY_MAX = 1024  # characters: room for a cursor at lab.core.notifications.CURSOR_MAX (512) and the other two
NOTIFY_READ_WAIT = 2.0   # seconds a read waits for a refresh that holds the store's lock, then answers 503 (QA531-S3:
                         # about 5x the longest hold measured, 0.415 s, so a waiting read holds its thread briefly)


def api_notifications(query):
    """GET /api/notifications (notify-1): ``lab.core.notifications.query`` with ``cursor``, ``limit`` (clamped 1..200,
    default 50) and ``category``, each at most once and nothing else. Reads the store only and never raises: a
    malformed query is 400 ``bad_query``, the library's ``BadRequest`` is 400 with its code, any other failure (or
    a refresh holding the lock past NOTIFY_READ_WAIT) is 503 ``unavailable`` with no class or trace. Events are
    served as stored (already sanitized). On staging, staging's own store."""
    try:
        q = parse_query(query, NOTIFY_PARAMS, NOTIFY_QUERY_MAX)
    except BadQuery as e:
        return 400, {'error': e.code}
    try:
        from lab.core import notifications
        # The store's writer lock is taken with a deadline, so a stuck refresh costs a read a 503, never a server
        # thread; query() takes it again (re-entrant, pinned by tests/core/test_notifications_service.py).
        if not notifications._LOCK.acquire(timeout=NOTIFY_READ_WAIT):
            return 503, {'error': 'unavailable'}
        try:
            return 200, notifications.query(q.get('cursor'), q.get('limit'), q.get('category'))
        except notifications.BadRequest as e:
            return 400, {'error': e.code}
        finally:
            notifications._LOCK.release()
    except Exception as e:  # noqa: BLE001 - the class is logged, never served
        print(f'notifications: the read failed ({type(e).__name__}); answered 503', flush=True)
        return 503, {'error': 'unavailable'}


JOURNAL_PARAMS = frozenset({'month', 'day', 'tz', 'sleeve'})


def api_journal(query):
    """GET /api/journal (lab/desk/pnl_calendar.py): ``?month=YYYY-MM`` (default this UTC month) is the realized P&L
    calendar, ``?day=YYYY-MM-DD`` one day's trades and fills, not both; ``?sleeve=<id>[&month=…]`` one strategy's
    closed positions and fills with their totals (``pnl_calendar.sleeve_view``, Research's "Orders and fills"; not with
    ``day``); ``tz`` (UTC, Asia/Jerusalem, America/New_York; default UTC) cuts the days. Records only. A malformed
    query is 400 ``bad_query``; a failure 503 ``unavailable`` (class logged only)."""
    try:
        q = parse_query(query, JOURNAL_PARAMS)
        if 'day' in q and ('month' in q or 'sleeve' in q):
            raise BadQuery('bad_query')
        from lab.desk import pnl_calendar
        if 'sleeve' in q:
            return 200, pnl_calendar.sleeve_view(q['sleeve'], q.get('month'), tz=q.get('tz'))
        if 'day' in q:
            return 200, pnl_calendar.day_view(q['day'], tz=q.get('tz'))
        return 200, pnl_calendar.month_view(q.get('month'), tz=q.get('tz'))
    except (BadQuery, ValueError):
        return 400, {'error': 'bad_query'}
    except Exception as e:  # noqa: BLE001
        print(f'journal: the read failed ({type(e).__name__}); answered 503', flush=True)
        return 503, {'error': 'unavailable'}


import research_routes  # terminal/research_routes.py, a sibling like auth and scheduler (service runs as a script)

_RESEARCH_CACHE = research_routes._RESEARCH_CACHE
_results_key = research_routes._results_key
research_board = research_routes.research_board
research = research_routes.research
EVIDENCE_REQUIRED = research_routes.EVIDENCE_REQUIRED
EVIDENCE_CACHE_MAX = research_routes.EVIDENCE_CACHE_MAX
_EVIDENCE_CACHE = research_routes._EVIDENCE_CACHE
_ev_REVISION = research_routes._ev_REVISION
_ev_num = research_routes._ev_num
_ev_cost = research_routes._ev_cost
_ev_pinned_costs = research_routes._ev_pinned_costs
_ev_count = research_routes._ev_count
_ev_window = research_routes._ev_window
_ev_text = research_routes._ev_text
project_evidence = research_routes.project_evidence
_ev_unavailable = research_routes._ev_unavailable
research_evidence = research_routes.research_evidence
experiment_files = research_routes.experiment_files
research_view = research_routes.research_view


def fixture_response(root, path, query):
    """Dev only: replay production snapshots through the same light views and list pages."""
    load = lambda name: json.loads((root / f'{name}.json').read_bytes())
    if path == '/api/desk':  # ?view=core of the saved body, as the live route serves it
        return api_desk(query, lambda: light_desk(load('desk'))) if query else (200, light_desk(load('desk')))
    if path == '/api/research':
        saved = load('research')
        return 200, slim_research({**saved, 'leaderboard': research_decisions.unverify_snapshot(saved.get('leaderboard'))})
    if path == '/api/system' and query:  # ?view=sources of the saved body (``at`` is null in a snapshot that predates it)
        try:
            system_view_name(query)
        except BadQuery as e:
            return 400, {'error': e.code}
        saved = load('system')
        saved = saved if isinstance(saved, dict) else {}
        return 200, {'at': saved.get('at'), 'sources': saved.get('sources')}
    if path == '/api/list':
        return api_list(query, fixture_source(load('desk')))
    if path == '/api/detail':
        return api_detail(query, plan=load('desk').get('plan'), board=load('research').get('leaderboard'))
    if path == '/api/market_read':  # a saved read, else the saved desk's, else one built offline from the saved desk
        if (root / 'market_read.json').exists():
            return 200, load('market_read')
        full = load('desk')
        if isinstance(full.get('market_read'), dict):
            return 200, full['market_read']
        from lab.desk import regime
        acc = full.get('accounts') or {}
        account = {'positions': acc.get('alpaca_positions') or [], 'ai_ideas': acc.get('ai_ideas')}
        return 200, regime.build(full.get('intel'), account, (full.get('plan') or {}).get('value'), acc.get('kalshi_demo'),
                                 hedge_plan_input(full.get('hedge_job'), full.get('hedge_at'), full.get('hedge_error')),
                                 full.get('scorecards'), offline=True)
    if path == '/api/pulse':  # the saved pulse's events, with "now" recomputed from the saved desk, in today's shape
        full = load('desk')
        saved = load('pulse') if (root / 'pulse.json').exists() else {}
        totals = {k: v for k, v in (saved.get('totals') or {}).items() if k not in PULSE_UNSERVED_TOTALS}
        return 200, {**{k: v for k, v in saved.items() if k not in PULSE_UNSERVED}, 'now': {'next': now_from_desk(full)['next']},
                     'totals': {**totals, 'perps': okx_perps_totals((full.get('accounts') or {}).get('perps'))}}
    return 200, (root / (path.rsplit('/', 1)[-1] + '.json')).read_bytes()


STARTED = time.time()


STATE_TABLES_TTL = 3600.0  # seconds the per-table row counts are reused: a count over a 100 MB file is not free
STATE_TABLES_TIMEOUT = 1.0  # seconds a count waits on a locked file before the file is served as unavailable
_STATE_TABLES = {'at': float('-inf'), 'value': {}}
_STATE_TABLES_LOCK = threading.Lock()


def state_tables(live: Path, now: float | None = None) -> dict:
    """Per SQLite state file: each table's rows and ``free_mb`` (freelist pages a VACUUM would release). Read-only
    (``mode=ro``), reread at most every ``STATE_TABLES_TTL`` s; a locked or broken file is ``{'error': <type>}``
    and never delays the view past ``STATE_TABLES_TIMEOUT``."""
    now = time.monotonic() if now is None else now
    with _STATE_TABLES_LOCK:
        if now - _STATE_TABLES['at'] < STATE_TABLES_TTL:
            return _STATE_TABLES['value']
        out = {}
        for f in sorted(live.glob('*.sqlite')) if live.exists() else []:
            try:
                con = sqlite3.connect(f'file:{f}?mode=ro', uri=True, timeout=STATE_TABLES_TIMEOUT)
                try:
                    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                    rows = {n: con.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
                    pending = {}
                    for n in names:  # a resolver's backlog: rows with an outcome still to come, and the oldest close they wait on
                        cols = {r[1] for r in con.execute(f'PRAGMA table_info("{n}")')}
                        if {'outcome', 'close_at'} <= cols:
                            # pending is "not yet resolved": a table with ``resolved_at`` can resolve without an
                            # outcome, which is not pending
                            open_ = 'resolved_at IS NULL' if 'resolved_at' in cols else 'outcome IS NULL'
                            count, oldest = con.execute(f'SELECT COUNT(*), MIN(close_at) FROM "{n}" WHERE {open_}').fetchone()
                            pending[n] = {'rows': count, 'oldest_close_at': oldest}
                    page = con.execute('PRAGMA page_size').fetchone()[0]
                    free = con.execute('PRAGMA freelist_count').fetchone()[0]
                finally:
                    con.close()
                out[f.name] = {'rows': rows, 'free_mb': round(page * free / 2**20, 2), **({'pending': pending} if pending else {})}
            except Exception as e:  # noqa: BLE001 - one unreadable file never hides the others
                out[f.name] = {'error': type(e).__name__}
        _STATE_TABLES.update(at=now, value=out)
        return out


def resources():
    """What the bot costs to run: memory, CPU time and storage. Each job row carries its last run's resident set
    (``scheduler.MEMORY``: ``rss_before_mb``, ``rss_after_mb``, ``rss_delta_mb``, ``rss_max_delta_mb``; null until
    it ran here). ``state_tables``: rows per table (hourly) with each resolver table's backlog (``pending``); the
    scanners job also carries its last cycle's ``resolved`` and ``retained`` (``cycle``). ``process``: the deployment mode,
    the process answering and, in split mode, the web process's restart count (``split.process_view``)."""
    try:
        import resource
        use = resource.getrusage(resource.RUSAGE_SELF)
        peak_kb = use.ru_maxrss / (1024 if sys.platform == 'darwin' else 1)  # bytes on macOS, KB on Linux
        cpu = use.ru_utime + use.ru_stime
    except ImportError:
        use = None
        peak_kb = 0.0
        cpu = 0.0
    rss_mb = scheduler.rss_mb()
    live = Path(os.environ['LAB_LIVE_DIR'])
    files = {f.name: round(f.stat().st_size / 2**20, 2) for f in live.glob('*') if f.is_file()} if live.exists() else {}
    try:
        import shutil
        du = shutil.disk_usage(live if live.exists() else live.parent)
        disk = {'total_mb': round(du.total / 2**20, 1), 'used_mb': round(du.used / 2**20, 1),
                'free_mb': round(du.free / 2**20, 1), 'used_pct': round(du.used / du.total * 100, 1) if du.total else None}
    except Exception:
        disk = None
    uptime = time.time() - STARTED
    return {'uptime_hours': round(uptime / 3600, 2), 'cpu_seconds': round(cpu, 1), 'cpu_share': round(cpu / uptime, 4) if uptime else None,
            'rss_mb': round(rss_mb, 1) if rss_mb else None, 'peak_rss_mb': round(peak_kb / 1024, 1), 'state_files_mb': files,
            'disk': disk, 'state_tables': state_tables(live), 'process': split.process_view(),
            'jobs': {k: {'seconds': v['seconds'], 'runs': v['runs'], 'error': bool(v['error']), **scheduler.MEMORY[k],
                         **({'cycle': {c: v['value'].get(c) for c in ('resolved', 'retained')}}
                            if k == 'scanners' and isinstance(v['value'], dict) else {})}
                     for k, v in JOBS.items()}}


# /health is /healthz under a path Cloud Run's front end does not reserve: from outside it answers /healthz itself
# (Google's 404), so the staging preflight reads /health (#2371). Neither counts as staging activity.
HEALTH_PATHS = ('/healthz', '/health')
PUBLIC_RECORD = '/api/public/record'  # the signed-out intro's one figure feed (#3153): public_record's allowlist, nothing else
INTRO_FILES = {'/intro.html': ('intro.html', 'text/html; charset=utf-8'), '/intro.css': ('intro.css', 'text/css; charset=utf-8'),
               '/intro.js': ('intro.js', 'text/javascript; charset=utf-8'),
               '/intro-icon.svg': ('intro-icon.svg', 'image/svg+xml'), '/intro-theme.js': ('intro-theme.js', 'text/javascript'),
               '/theme.css': ('theme.css', 'text/css'),  # the terminal's own design tokens and the two vendored fonts: the intro is its front door
               '/vendor/fonts/inter.woff2': ('vendor/fonts/inter.woff2', 'font/woff2'),
               '/vendor/fonts/jetbrains-mono.woff2': ('vendor/fonts/jetbrains-mono.woff2', 'font/woff2'),  # served to anyone; signed-out ``/`` is /intro.html
               '/site.css': ('site.css', 'text/css; charset=utf-8'), '/site-shell.js': ('site-shell.js', 'text/javascript; charset=utf-8'),
               '/site-record.js': ('site-record.js', 'text/javascript; charset=utf-8'),
               '/site-strategies.js': ('site-strategies.js', 'text/javascript; charset=utf-8'),
               '/vendor/lightweight-charts.js': ('vendor/lightweight-charts.standalone.production.js', 'text/javascript'),  # the Record chart; its licence travels with it
               '/vendor/NOTICE-lightweight-charts': ('vendor/NOTICE-lightweight-charts', 'text/plain; charset=utf-8'),
               '/vendor/LICENSE-lightweight-charts': ('vendor/LICENSE-lightweight-charts', 'text/plain; charset=utf-8')}
# The public pages (docs/product/public-site.md): each a GET like /legal, signed out, from this one table; every other page and /api route stays gated.
PUBLIC_PAGES = {'/record': 'record.html', '/strategies': 'strategies.html', '/method': 'method.html', '/about': 'about.html'}
INTRO_FILES.update({route: (name, 'text/html; charset=utf-8') for route, name in PUBLIC_PAGES.items()})
PUBLIC_STOCKS = 'SPY'  # the "US stocks" daily series beside the public record (the forward benchmark job's reference closes); never served by name
PUBLIC_STOCKS_BASIS = 'daily paper return against a US large-cap stock index fund, price only, on the sessions both have'
# Freshness of each public figure (#3349): figure -> (limit in hours, the job that refreshes it or None). A figure is
# ``live`` while its data is at most the limit old, ``updating`` past it while that job runs, ``delayed`` past it
# otherwise, ``unavailable`` with no data. A date counts from the end of that New York day. The page never computes an age.
PUBLIC_FRESHNESS = {
    'record': (96, 'account'),            # the newest trade date with a fill return: daily, four days spans a long weekend
    'reconciliation': (120, 'account'),   # the last clean settled day: a day behind the record, checked once a day
    'vs_stocks': (96, 'forward_benchmark'),  # the last US stock session paired with a paper day
    'cash': (168, 'drift'),               # FRED DTB3's newest rate: posted a business day or two late
    'funnel': (336, None),                # the leaderboard's ``generated_at``: rebuilt when research results land
    'forecasts': (336, None),             # the newest settled AI forecast: markets settle days or weeks apart
    'ideas': (168, None),                 # the newest scored shadow idea: ideas are scored five closes after they open
}
_PUBLIC_RECORD = {'at': float('-inf'), 'value': None}  # a public, unauthenticated route reads the ledger at most once a minute
_PUBLIC_RECORD_LOCK = threading.Lock()
HEALTHZ_READ_TTL = 30.0    # seconds /healthz reuses its two volume reads: no request rate reads the volume more often
HEALTHZ_DB_TIMEOUT = 0.5   # seconds /healthz waits on a locked ledger before it says ``unavailable``
HEALTHZ_READ_WAIT = HEALTHZ_DB_TIMEOUT + 0.5  # seconds a /healthz caller waits on another caller's read, then serves the last
UNAVAILABLE = {'status': 'unavailable'}
_HEALTHZ_READS = {'at': float('-inf'), 'value': None}
_HEALTHZ_LOCK = threading.Lock()  # single flight: one caller reads the volume, concurrent callers reuse what it read


def settlements_brief(now):
    """``settlements`` in /healthz: ``settlements_health`` cut to ``status`` and ``age_s``, never text, times or
    counts. ``status``: ``ok``, ``failing`` (``age_s`` since the first failing pass), ``never`` or ``missing`` (no
    ledger file; never created here). ``age_s`` null unless failing. Read-only, short lock wait; a failed read is
    ``{status: 'unavailable'}``."""
    from lab.accounting import ledger
    try:
        if not ledger.DB.exists():
            return {'status': 'missing', 'age_s': None}
        con = sqlite3.connect(ledger.DB.resolve().as_uri() + '?mode=ro', uri=True, timeout=HEALTHZ_DB_TIMEOUT)
        try:
            h = ledger.settlements_health(con, now)
        finally:
            con.close()
        if h.get('error') is not None or 'failing_since' in h:
            age = h.get('age_s')
            return {'status': 'failing', 'age_s': age if type(age) is int else None}
        return {'status': 'ok' if h.get('ok_at') else 'never', 'age_s': None}
    except Exception:  # noqa: BLE001 - /healthz never fails on this read, and never shows why it failed
        return dict(UNAVAILABLE)


def restore_fence_brief():
    """``restore_fence`` in /healthz: ``{fenced}``, whether the post-restore entry fence stands
    (``lab.trading.live.restore_fence``, read-only; an unreadable marker counts as fenced). Nothing of the marker. A
    failed read is ``{status: 'unavailable'}``."""
    from lab.trading import live
    try:
        return {'fenced': live.restore_fence() is not None}
    except Exception:  # noqa: BLE001
        return dict(UNAVAILABLE)


def _healthz_fresh(at):
    """A copy of the cached reads while they are younger than ``HEALTHZ_READ_TTL``, else None. ``at`` is read before
    ``value`` and written after it, so a fresh time never pairs with an older value."""
    when = _HEALTHZ_READS['at']
    value = _HEALTHZ_READS['value']
    return copy.deepcopy(value) if value is not None and at - when < HEALTHZ_READ_TTL else None


def healthz_reads(now):
    """The two volume reads /healthz serves, reused for ``HEALTHZ_READ_TTL`` s. Single flight under ``_HEALTHZ_LOCK``
    (freshness rechecked inside), waited on at most ``HEALTHZ_READ_WAIT``; then the cache is served only if still
    fresh, else ``unavailable``. Never raises."""
    fresh = _healthz_fresh(time.monotonic())
    if fresh is not None:
        return fresh
    if not _HEALTHZ_LOCK.acquire(timeout=HEALTHZ_READ_WAIT):  # another caller's read outlasted the wait: never queue behind it
        # Serve the cache only while fresh: an expired read carries no stale mark here, so an expired or missing cache
        # is unavailable.
        fresh = _healthz_fresh(time.monotonic())
        return fresh if fresh is not None else {'settlements': dict(UNAVAILABLE), 'restore_fence': dict(UNAVAILABLE)}
    try:
        at = time.monotonic()
        fresh = _healthz_fresh(at)  # the caller that held the lock may have just read: reuse it
        if fresh is not None:
            return fresh
        value = {'settlements': settlements_brief(now), 'restore_fence': restore_fence_brief()}
        _HEALTHZ_READS['value'] = value
        _HEALTHZ_READS['at'] = at
        return copy.deepcopy(value)
    finally:
        _HEALTHZ_LOCK.release()


def _public_stock_closes() -> dict:
    """{date: close} of ``PUBLIC_STOCKS`` from the forward benchmark job's published value (the reference closes beside
    every sleeve that declares it: SIP, IEX fallback, split-adjusted; read by the job, never here). Empty when the job
    has failed, not run, or no sleeve declares the series."""
    job = job_snapshot(JOBS.get('forward_benchmark'))
    value = job.get('value') if not job.get('error') and isinstance(job.get('value'), dict) else {}
    closes = {}
    for name, summary in (value.get('sleeves') or {}).items():
        if not isinstance(summary, dict) or (summary.get('declared') or {}).get('symbol') != PUBLIC_STOCKS:
            continue
        detail = (value.get('details') or {}).get(name) or {}
        columns = detail.get('columns') or []
        if 'date' not in columns or 'reference_close' not in columns:
            continue
        at, close = columns.index('date'), columns.index('reference_close')
        for row in detail.get('rows') or []:
            price = row[close] if isinstance(row, list) and len(row) > max(at, close) else None
            if isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(price) and price > 0:
                closes[str(row[at])] = float(price)
    return closes


def _public_vs_stocks(days: list[tuple[str, float]]) -> dict:
    """``vs_stocks`` in the public record: beta and correlation of the paper line to "US stocks" (``PUBLIC_STOCKS``'s
    closes as the forward benchmark job published them, ``_public_stock_closes``; never its symbol). Each stock
    session's close-to-close return pairs with the paper days between it and the stock close before it, compounded (a
    weekend's crypto days ride into Monday); a pair needs a paper day. ``{status, label, basis, sessions, beta,
    correlation, as_of}``: ``ok`` from ``PUBLIC_RECORD_MIN_SESSIONS`` pairs, ``early`` under them, ``unavailable``
    when the job has no closes; ``as_of`` is the last stock session paired."""
    import bisect
    import statistics
    out = {'status': 'unavailable', 'label': 'US stocks', 'basis': PUBLIC_STOCKS_BASIS, 'sessions': 0, 'beta': None,
           'correlation': None, 'as_of': None}
    prices = _public_stock_closes()
    if not prices:
        return out
    dates = [d for d, _ in days]
    stocks = sorted(d for d in prices if d >= dates[0])
    paper, market = [], []
    for a, b in zip(stocks, stocks[1:]):
        lo, hi = bisect.bisect_right(dates, a), bisect.bisect_right(dates, b)
        if lo == hi:
            continue
        paper.append(math.prod(1 + r for _, r in days[lo:hi]) - 1)
        market.append(prices[b] / prices[a] - 1)
        out['as_of'] = b
    out['sessions'] = len(paper)
    if len(paper) < PUBLIC_RECORD_MIN_SESSIONS or statistics.variance(market) <= 0 or statistics.pvariance(paper) <= 0:
        return out | {'status': 'early'}
    return out | {'status': 'ok', 'beta': round(statistics.covariance(paper, market) / statistics.variance(market), 2),
                  'correlation': round(statistics.correlation(paper, market), 2)}


def _public_freshness(as_of: dict, now) -> dict:
    """``freshness`` in the public record: {figure: {state, as_of, age_h, limit_h}} for each figure in ``as_of``
    ({figure: ISO date or time, or None}), the limits and jobs from ``PUBLIC_FRESHNESS``. ``as_of`` is served as the
    date read; ``age_h`` to one decimal; both null when ``unavailable``."""
    out = {}
    for name, stamp in as_of.items():
        limit, job = PUBLIC_FRESHNESS[name]
        read_ = _public_age(stamp, now) if stamp else None
        if read_ is None:
            out[name] = {'state': 'unavailable', 'as_of': None, 'age_h': None, 'limit_h': limit}
            continue
        age, day = read_
        if age <= limit:
            state = 'live'
        else:
            state = 'updating' if job and job_snapshot(JOBS.get(job)).get('running') else 'delayed'
        out[name] = {'state': state, 'as_of': day, 'age_h': round(age, 1), 'limit_h': limit}
    return out


def public_record(now=None):
    """``GET /api/public/record`` (no auth, #3153): the paper strategy account's record as percentages for the intro page,
    and nothing else. Allowlist: ``status`` (``ok``, ``early`` under ``PUBLIC_RECORD_MIN_SESSIONS`` sessions, or
    ``unavailable``), ``at``, ``label``, ``basis``, ``sessions``, ``funnel`` (counts by verdict) and, for ``ok`` only,
    ``total_return_pct``, ``max_drawdown_pct``, ``up_days``, ``down_days``, ``best_day_pct``, ``worst_day_pct``,
    ``as_of``, the row lists and tables (``_record_rows``), ``vs_stocks``, ``reconciliation`` and the expected band
    (``_public_cone``: ``live_from``, ``cone``, ``cone_basis``); ``calibration`` (``_public_calibration``, any status
    but ``unavailable``); ``freshness`` (``_public_freshness``: the funnel's and the calibration blocks', and
    for ``ok`` the record's, reconciliation's, US stocks' and T-bills'). Never a symbol, sleeve name, position, order, balance or error text:
    any failure is ``{status: unavailable}``."""
    now = now or datetime.now(timezone.utc)
    at = now.isoformat(timespec='seconds')
    try:
        from lab.trading import live
        from lab.accounting import fill_nav
        valuations = fill_nav.history(fill_nav.read(live.STATE_DIR), fill_nav.read_attestations(live.STATE_DIR))
        days = _record_days(valuations)
        board = read(REPO / 'lab' / 'results' / 'leaderboard.json', {}) or {}
        verdicts = Counter(e.get('verdict') for e in board.get('experiments') or [] if isinstance(e, dict))
        funnel = {'tested': sum(verdicts[v] for v in ('FAIL', 'INCUBATE', 'PASS')), 'fail': verdicts['FAIL'],
                  'incubate': verdicts['INCUBATE'], 'pass': verdicts['PASS'], 'developed': verdicts['DEVELOPED'],
                  'not_run': verdicts['NOT_RUN']}
        out = {'status': 'ok' if len(days) >= PUBLIC_RECORD_MIN_SESSIONS else 'early', 'at': at, 'label': 'paper',
               'basis': 'equal-weighted daily fill return across every sleeve the strategy account has run, retired ones included', 'sessions': len(days),
               'funnel': funnel, 'calibration': _public_calibration()}
        if out['status'] == 'ok':
            out |= _record_rows(days) | {'vs_stocks': _public_vs_stocks(days), 'reconciliation': _public_reconciliation()}
            try:
                out |= _public_cone(valuations, days)
            except Exception:  # noqa: BLE001 - an unread holdout drops the band, never the record; no text reaches the payload
                traceback.print_exc()
                out |= {'live_from': None, 'cone': None, 'cone_basis': PUBLIC_CONE_BASIS}
        stamps = {'funnel': board.get('generated_at'), 'forecasts': out['calibration']['forecasts'].get('as_of'),
                  'ideas': out['calibration']['ideas'].get('as_of')}
        if out['status'] == 'ok':
            from lab.research import drift
            rates = drift.cached()
            stamps |= {'record': out['as_of'], 'reconciliation': out['reconciliation']['last_clean_day'],
                       'vs_stocks': out['vs_stocks']['as_of'] if out['vs_stocks']['status'] == 'ok' else None,
                       'cash': rates[-1][0] if out['cash'] is not None and rates else None}
        out['freshness'] = _public_freshness(stamps, now)
        return out
    except Exception:
        traceback.print_exc()
        return {'status': 'unavailable', 'at': at}


def public_record_cached():
    """The record, rebuilt at most every 60 s (10 s after an ``unavailable``). One caller rebuilds, outside any wait: the
    others, and anyone arriving while it runs, get the last value (or ``unavailable`` before the first)."""
    value = _PUBLIC_RECORD['value']
    ttl = 60 if value is not None and value['status'] != 'unavailable' else 10
    if value is not None and time.monotonic() - _PUBLIC_RECORD['at'] <= ttl:
        return value
    if not _PUBLIC_RECORD_LOCK.acquire(blocking=False):
        return value or {'status': 'unavailable', 'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    try:
        value = public_record()
        _PUBLIC_RECORD.update(at=time.monotonic(), value=value)
        return value
    finally:
        _PUBLIC_RECORD_LOCK.release()


def health(now=None):
    """GET /healthz (no auth): deploy source, heartbeat and ``liveness``, the crypto session (last executed UTC date,
    missed after 01:10 UTC) and the latest scan durations. ``ok`` stays true: a missed session is reported, not a
    restart reason. ``calendar.covered_through``: the NYSE calendar's last full year. ``settlements`` and
    ``restore_fence``: status flags only (``healthz_reads``). ``process``: the deployment mode only (``split.mode``): no
    counts or error text on this public route."""
    from lab.trading import live
    from lab.calendars import nyse as nyse_calendar
    now = now or datetime.now(timezone.utc)
    record = (JOBS['account']['value'] or {}).get('crypto_session')
    cycles = {kind: {'seconds': JOBS[job]['seconds'], 'at': JOBS[job]['at'], 'failed': bool(JOBS[job]['error'])}
              for kind, job in (('full', 'scanners'),) if JOBS[job]['at']}
    last = max(cycles, key=lambda k: cycles[k]['at'], default=None)
    heartbeat, alive = liveness(now=now)  # in memory only, so /healthz stays cheap; no error text (#538 C10)
    return {'ok': True, 'source': (source_commit() or 'local')[:7], 'env': safety.env(), 'process': split.mode(),
            **({'paused': True} if scheduler.paused() else {}), **({'orders': 'skipped: staging'} if safety.staging() else {}),
            **staging_health(),
            'heartbeat': heartbeat, 'liveness': alive,
            # #454: a timestamp only (the alerts job's last good run; None before it): the alerts workflow's watchdog input.
            'alerts_last_run': scheduler.alerts_last_run(),
            'crypto_session': public_crypto_session(live.crypto_session_health(record, now)) if record else None,
            'scan_cycle': {'last': {'kind': last, **cycles[last]} if last else None, **cycles},
            'calendar': {'covered_through': nyse_calendar.covered_through()},
            **healthz_reads(now)}


ANCHOR_MAX_LAG = 600  # seconds: an account read this much older than the newest history point is too old to anchor on


def anchor_equity(body, account, failed=False):
    """The 1D equity curve on the header's snapshot: baseline ``lastEquity`` (the prior close the day P&L uses)
    instead of the history's ``base_value``, ending at the account's current equity at its read time, so "vs prior
    close" equals the header's day P&L. Unchanged without a current read, after a failed account run (``failed``),
    or when the history has a point more than ANCHOR_MAX_LAG newer than the read."""
    a = account or {}
    equity, prior, at = _num(a.get('equity')), _num(a.get('lastEquity')), _when(a.get('asOf'))
    if failed or a.get('status') != 'current' or equity is None or not prior or at is None or not isinstance(body, dict):
        return body
    ts = int(at.timestamp())
    history = body.get('points') or []
    if history and max(p[0] for p in history) > ts + ANCHOR_MAX_LAG:
        return body
    points = [p for p in history if p[0] < ts] + [[ts, equity]]
    return {**body, 'points': points, 'base_value': prior, 'history_base_value': body.get('base_value'),
            'day_change': round(equity - prior, 2), 'anchor': {'source': 'account', 'at': a.get('asOf'), 'equity': equity, 'last_equity': prior}}


def market_response(path, query):
    """Market-data routes; the 1D equity curve is anchored on the account snapshot (``anchor_equity``)."""
    if path == '/api/equity':
        try:
            venue = (parse_qs(query, max_num_fields=8).get('venue') or ['alpaca'])[0]
        except ValueError:
            return 400, {'error': 'bad_request', 'detail': 'malformed query string'}
        if venue != 'alpaca':
            return venue_equity(venue, query)
    status, body = marketdata.handle(path, query)
    if path == '/api/equity' and status == 200 and isinstance(body, dict) and body.get('period') == '1D':
        body = anchor_equity(body, (JOBS['account']['value'] or {}).get('account'), failed=bool(JOBS['account']['error']))
    if path == '/api/equity' and status == 200 and isinstance(body, dict) and body.get('timeframe') == '1D':
        body = with_range_benchmarks(session_stamps(body))
    return status, body


def with_range_benchmarks(body):
    """A daily equity range with ``change_return`` and ``benchmarks`` (SPY and T-bills over its first and last days,
    ``lab.desk.book.range_benchmarks``): SPY from the forward benchmark job's published closes, T-bills from the drift
    job's DTB3 rows. In-memory reads only, never a fetch."""
    from lab.desk import book
    from lab.research import drift
    return {**body, **book.range_benchmarks(body, _public_stock_closes(), drift.cached())}


DAILY_STAMP = ("each daily point is stamped at its session's 16:00 New York close (Alpaca stamps a session's bar at "
               "20:00 New York, which is the next UTC day), so its date reads as the session's in any time zone")


def session_stamps(body):
    """A daily equity history with each point's time moved to the 16:00 New York close of the New York date Alpaca
    stamped it on (``DAILY_STAMP``), and ``stamp`` saying so; the values are unchanged."""
    ny, out = _ny(), []
    for t, v in body.get('points') or []:
        d = datetime.fromtimestamp(t, timezone.utc).astimezone(ny).date()
        out.append([int(datetime(d.year, d.month, d.day, 16, 0, tzinfo=ny).timestamp()), v])
    return {**body, 'points': out, 'stamp': DAILY_STAMP}


def marketdata_health():
    """``marketdata`` in /api/system: one health row per mainnet feed, the history writer and the fill recorder."""
    from lab.marketdata import fills, health
    try:
        rows = health.rows(JOBS['marketdata']['value'])
    except Exception as e:
        rows, err = None, f'{type(e).__name__}: {e}'[:160]
    else:
        err = None
    return {'health': rows, **({'error': err} if err else {}), 'history': dict(HISTORY),
            'fill_record': {'on': fills.recording(), **fills.STATS, 'waiting': fills._queue.qsize()}}


def decision_journal():
    """``journal`` in /api/system (lab/desk/journal.py): dated decisions, kills and releases, each with its ``meta``."""
    try:
        from lab.desk import journal
        return journal.build(REPO)
    except Exception as e:  # noqa: BLE001 - the journal failing must not cost /api/system
        return {'meta': {'as_of': now_iso(), 'source': 'lab/desk/journal.py', 'basis': 'observed', 'status': 'failed',
                         'reason': f'{type(e).__name__}: {e}'[:160]}, 'parts': {}, 'entries': []}


def venue_reads():
    """``venues`` in /api/system (#2261, ``lab.venues.stats``): per venue, reads, failures and timeouts in the last hour
    and 24 h, the last hour's p50 and p95 in ms, ``basis`` (``job``: one sample per venue job run) and ``as_of``; in the
    web process, the trader's last published counts. A failure is ``{error}``, never an empty block."""
    from lab.venues import stats as venue_stats
    try:
        return venue_stats.view()
    except Exception as e:  # noqa: BLE001 - the counts failing must not cost /api/system
        return {'error': f'{type(e).__name__}: {e}'[:160]}


def public_crypto_session(health: dict) -> dict:
    """The crypto session's health for /healthz (no auth): its ``last_failure`` as ``{at, class, kind}``
    (``error_class``), never the text, which /api/system serves (#3039)."""
    fail = health.get('last_failure')
    return {**health, 'last_failure': {'at': fail.get('at'), **error_class(fail.get('error'))} if fail else None}


def crypto_session_view():
    """``crypto_session`` in /api/system: ``live.crypto_session_health`` with the last failure's text (#3039), or
    None before the account job has run."""
    from lab.trading import live
    record = (JOBS['account']['value'] or {}).get('crypto_session')
    return live.crypto_session_health(record, datetime.now(timezone.utc)) if record else None


def system():
    """GET /api/system. ``at`` is the response build time; each ``sources[]`` row has its own ``updatedAt`` and
    ``status``."""
    return {'at': now_iso(), 'sources': sources(), 'resources': resources(), 'marketdata': marketdata_health(),
            'crypto_session': crypto_session_view(),
            'venues': venue_reads(), 'journal': decision_journal(),
            'reconciliation': reconciliation_view(), 'reconciliation_day': reconciliation_day_view(),
            'reconciliation_record': reconciliation_record_view(),
            'notes': []}


def reconciliation_view():
    """``reconciliation`` in /api/system (#372, docs/operations/reconciliation.md): the read-only reconciliation of the strategy
    account over the ledger's fills and fees and the account's current read, every unacquired source marked
    unavailable. Nothing written. A failure is ``{error}``, never an empty block."""
    from lab.accounting import reconcile
    try:
        return reconcile.view(JOBS['account']['value'])
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'[:160]}


def reconciliation_day_view():
    """``reconciliation_day`` in /api/system: the same over the last closed day, opening snapshot to opening snapshot
    (``lab.accounting.reconcile.closed_day``), the window that can reach ``complete``. Read-only; a failure is ``{error}``."""
    from lab.accounting import reconcile
    try:
        return reconcile.view_closed_day()
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'[:160]}


def reconciliation_record_view():
    """``reconciliation_record`` in /api/system: settled days' verdicts (``lab.accounting.reconcile.record_history``), their
    weeks and the clean-week streak against real-money precondition 1's four weeks. Read-only; a failure is
    ``{error}``."""
    from lab.accounting import reconcile
    try:
        return reconcile.record_history()
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'[:160]}


# While the service serves (``main``), the full /api/system body is built at most once per SYSTEM_CACHE_S (#2185): its
# journal, reconciliation and state-table reads cost more than the page's refresh needs. ``at`` stays the build time.
# Importers and tests build it every call (``system``).
SYSTEM_CACHE_S = 60
_SYSTEM_CACHE = {'on': False, 'body': None, 'built': float('-inf')}
_SYSTEM_CACHE_LOCK = threading.Lock()


def system_body(clock=time.monotonic):
    """GET /api/system: ``system()``, reused for SYSTEM_CACHE_S while the service serves."""
    if not _SYSTEM_CACHE['on']:
        return system()
    with _SYSTEM_CACHE_LOCK:
        if _SYSTEM_CACHE['body'] is not None and clock() - _SYSTEM_CACHE['built'] < SYSTEM_CACHE_S:
            return _SYSTEM_CACHE['body']
        body = system()
        _SYSTEM_CACHE.update(body=body, built=clock())
        return body


SYSTEM_VIEWS = ('sources',)


def system_view_name(query):
    """The ``view`` of ``/api/system?view=…``: only ``sources``. An unknown name is ``bad_view`` (never the full
    body); a repeated, blank-keyed or other parameter is ``bad_query`` (``BadQuery``)."""
    view = parse_query(query, {'view'}).get('view')
    if view not in SYSTEM_VIEWS:
        raise BadQuery('bad_view')
    return view


def system_sources():
    """``GET /api/system?view=sources``: ``{at, sources, reconciliation}``, the full body's ``sources`` and ``at``
    without the journal build, resource read or market-data health; ``reconciliation`` is the clean-week streak of
    ``reconciliation_record`` against its target, without the daily verdicts."""
    rec = reconciliation_record_view()
    return {'at': now_iso(), 'sources': sources(),
            'reconciliation': rec if 'error' in rec else {k: rec.get(k) for k in ('clean_weeks_in_a_row', 'target', 'recorded')}}


def api_system(query):
    try:
        system_view_name(query)
    except BadQuery as e:
        return 400, {'error': e.code}
    return 200, system_sources()


# ------------------------------------------------------------------ staging lifecycle

# Staging only (main() sets it under STAGING=1): the idle lifecycle.
LIFECYCLE: 'replay.Lifecycle | None' = None


def staging_health():
    """/healthz under STAGING=1: the lifecycle (uptime, last activity, when it exits idle)."""
    return {} if LIFECYCLE is None else {'lifecycle': LIFECYCLE.view()}


def marks_wanted(job=None):
    """``(stocks, coins)`` the account-marks refresh reads (``marketdata.serve_marks``) from the account job's
    positions (``job``; ``JOBS['account']`` by default): every held US symbol and every ``stale_quote`` coin as
    its pair. Nothing without positions."""
    rows = [p for p in ((JOBS['account']['value'] if job is None else job) or {}).get('positions') or []
            if isinstance(p, dict) and p.get('symbol')]
    stocks = sorted({str(p['symbol']).upper() for p in rows if p.get('asset_class') != 'crypto'})
    coins = sorted({_coin_pair(p['symbol']) for p in rows if p.get('asset_class') == 'crypto' and isinstance(p.get('stale_quote'), dict)})
    return stocks, coins


IDLE_CHECK_SECONDS = 30


def idle_watch(server, stop, worker=None, every=None):
    """Staging only: once ``LIFECYCLE`` is past its idle deadline, stop the scheduler (waiting for the job in hand),
    then the server; main() returns and the process exits with code 0, which ON_FAILURE leaves stopped."""
    while not stop.wait(IDLE_CHECK_SECONDS if every is None else every):
        if LIFECYCLE is None or LIFECYCLE.active():
            continue
        view = LIFECYCLE.view()
        print(f"STAGING idle: no authenticated request since {view['last_activity'] or view['started']} "
              f"(STAGING_IDLE_HOURS={view['idle_hours']:g}); stopping cleanly with exit code 0. The next request starts a new instance (Cloud Run).",
              flush=True)
        stop.set()
        if worker is not None:
            worker.join(timeout=120)
        server.shutdown()
        return True
    return False


def analyst_authorized(header):
    """The cloud desk-analyst routine: Bearer DESK_ANALYST_TOKEN (32+ chars) may read the API and write /api/inbox
    only; it never places orders. A token equal to another credential or a viewer's password hash opens nothing
    (``auth.credential_is_distinct``, cached per configuration)."""
    token = os.environ.get('DESK_ANALYST_TOKEN', '')
    return (len(token) >= 32 and isinstance(header, str) and hmac.compare_digest(header, 'Bearer ' + token)
            and auth.credential_is_distinct('DESK_ANALYST_TOKEN'))


ALERTS_READ_PATHS = ('/api/system', '/api/desk', '/api/list')  # what ops/jobs/alerts.py reads, and nothing else


def alerts_authorized(header, method, path):
    """The alerts watchdog (#106): Bearer DESK_ALERTS_TOKEN (32+ chars) may GET ``ALERTS_READ_PATHS`` only; it never
    writes /api/inbox or any other route, so unlike DESK_ANALYST_TOKEN it cannot post an AI-sleeve idea. Unset: off.
    A token equal to another credential opens nothing (``auth.credential_is_distinct``)."""
    token = os.environ.get('DESK_ALERTS_TOKEN', '')
    return (method == 'GET' and path in ALERTS_READ_PATHS and len(token) >= 32 and isinstance(header, str)
            and hmac.compare_digest(header, 'Bearer ' + token) and auth.credential_is_distinct('DESK_ALERTS_TOKEN'))


def ingest_authorized(header):
    """The owner PC's pushes: Bearer DESK_INGEST_TOKEN (32+ chars) may write ``/api/ingest/ratings`` (#2478), nothing
    else; it reads no page and places no order. A token equal to another credential opens nothing."""
    token = os.environ.get('DESK_INGEST_TOKEN', '')
    return (len(token) >= 32 and isinstance(header, str) and hmac.compare_digest(header, 'Bearer ' + token)
            and auth.credential_is_distinct('DESK_INGEST_TOKEN'))


RATINGS_MAX_BYTES = 600_000  # a push batch: at most lab.ratings.store.MAX_BATCH ratings of a few KB each


INBOX_KINDS = ('brief', 'ideas', 'reviews', 'forecasts')
INBOX_MAX_BYTES = 200_000
# kind=forecasts (ADR 0028 step 3): the forecaster's whole copy, bounded by lab/predmarkets/forecast_review.py's own file limits
INBOX_FORECASTS_MAX_BYTES = 1_200_000


def idea_market(doc):
    """``(market, assets, error)`` a validated ideas post is checked against (#2005), read as ``ops/jobs/desk_ideas.py``
    reads them: Alpaca snapshots of its Alpaca ideas' symbols, and the asset records of its shorts (a failed record
    refuses that short, never a long). ``error`` says why the snapshots could not be read; the post is then checked
    against no market data: an idea quoting a price is refused, one quoting none is stored and the sleeve holds it
    until a fresh quote confirms its price (``live.refresh_ai_sleeve``). A post with no Alpaca idea reads nothing."""
    from ops.jobs import desk_ideas
    rows = [i for k in ('items', 'vetoed', 'intraday', 'intraday_vetoed') for i in doc.get(k) or [] if i['venue'] == 'alpaca']
    if not rows:
        return None, None, None
    try:
        market, error = desk_ideas.snapshots(sorted({i['symbol'] for i in rows})), None
    except Exception as e:  # noqa: BLE001 - answered in market_error; the post is checked against no market data
        market, error = {}, f'{type(e).__name__}: {e}'[:160]
    return market, desk_ideas.asset_records(sorted({i['symbol'] for i in rows if i['side'] == 'short'})), error


def inbox_write(kind, body):
    """Store one analyst document (validated by lab.analyst.documents). Exit reviews that would close no journal AI idea are
    returned in ``rejected`` ([{index, symbol, reason}], 200) while the rest is stored; an unreadable journal
    skips that check. A brief or ideas post's ``receipt`` is validated (``analyst.evidence_exists``); without one
    it is stored with ``receipt_missing`` until ``analyst.RECEIPT_REQUIRED_FROM``, then refused
    (``analyst.require_receipt``). An ideas post with no idea gets the ``no_candidates`` warning
    (``analyst.pass_warnings``). An ideas post gets the price and borrow checks the desk_ideas job's posts get
    (``idea_market``, #2005): the refused ideas are stored in neither ``items`` nor ``vetoed`` and are answered in
    ``price_refused`` and ``borrow_refused``; a failed snapshot read is answered in ``market_error``. It also gets
    the job's 1.5R rule (``enforce_asymmetry``) and at most ``MAX_VETOED_IDEAS`` vetoed ideas (#2387): refused whole,
    400, with the reason."""
    from lab.trading import live
    from lab.analyst import documents as analyst
    book = None
    if kind == 'reviews':
        try:
            book = live._journal().get('ai_ideas')
        except Exception:
            book = None
    exists = analyst.evidence_exists(live.STATE_DIR) if kind in analyst.RECEIPT_KINDS else None
    # An ideas post meets the desk_ideas job's 1.5R rule and the playbook's veto limit (#2387): AI_IDEAS_TRADE=1 trades it
    rules = {'enforce_asymmetry': True, 'max_vetoes': analyst.MAX_VETOED_IDEAS} if kind == 'ideas' else {}
    doc = analyst.validate(kind, body, ai_book=book if isinstance(book, dict) else None, exists=exists, **rules)
    market, assets, market_error = idea_market(doc) if kind == 'ideas' else (None, None, None)
    if market is not None:  # checked again against the market, once the post is known to be well formed
        doc = analyst.validate(kind, body, exists=exists, market=market, assets=assets, **rules)
    warnings = analyst.require_receipt(kind, doc) + analyst.pass_warnings(kind, doc)
    if kind == 'reviews':
        analyst.tally_rejected(doc)
    analyst.save(kind, doc)
    from lab.core import activity
    activity.log('learning', analyst.describe(kind, doc), source='desk analyst')
    return {'ok': True, 'kind': kind, 'items': len(doc.get('items') or doc.get('points') or []),
            **({'rejected': doc['rejected'], 'rejected_total': doc['rejected_total']} if kind == 'reviews' else {}),
            **{k: doc[k] for k in ('price_refused', 'borrow_refused') if doc.get(k)},
            **({'market_error': market_error} if market_error else {}),
            **({'warnings': warnings} if warnings else {}),
            **({'receipt_required_from': analyst.RECEIPT_REQUIRED_FROM} if 'receipt_missing' in warnings else {})}


# One per process: login rate limits live in memory; sessions and their key persist in <volume>/auth/ (0600, token
# hashes only, attached by scheduler.start). Reads os.environ on each request.
AUTH = auth.AuthManager()


def staging_public() -> bool:
    """``STAGING_PUBLIC=1``, honored only under ``STAGING=1`` (``lab.trading.safety.staging()``): drops the dashboard login
    and its startup password requirement on staging (the owner, 2026-09-26), whose data holds no keys or balances.
    Ignored elsewhere."""
    return safety.staging() and os.environ.get('STAGING_PUBLIC') == '1'


# Response bodies: a JSON body over GZIP_MIN_BYTES is gzipped when Accept-Encoding takes gzip (``Vary:
# Accept-Encoding``); clients sending none get the plain body. A dashboard 200 is ``REVALIDATE`` (kept, revalidated with
# the ETag); owner-only reads (evidence, decisions, notifications), errors and pages keep ``no-store``.
GZIP_MIN_BYTES = 1024
REVALIDATE = 'private, no-cache'
# The app's own scripts and stylesheets: gzip and REVALIDATE with an ETag, so a reload after no deploy is a 304 each.
# Pages keep no-store.
ASSET_TYPES = ('text/javascript', 'text/css')
# Build stamps a live route's ETag leaves out: fields whose value is only the request's clock (``at`` of /api/desk,
# /api/pulse, /api/system, /api/list pages; /api/research's ``forecast_feed.as_of``), so an unchanged body revalidates
# (weak tag). Request-time ages and readings are content and still change the tag. A saved fixture's ``at`` is data and
# is never left out.
BUILD_STAMPS = {'/api/desk': ('at',), '/api/pulse': ('at',), '/api/system': ('at',), '/api/list': ('at',),
                '/api/research': ('forecast_feed.as_of',)}


def without_stamps(body, stamps):
    """``(body without the dotted ``stamps`` paths, whether any was there)``: the copy ``respond`` hashes for the ETag.
    The body itself is never changed; a path whose parent is not an object is skipped."""
    if not stamps or not isinstance(body, dict):
        return body, False
    out, removed = dict(body), False
    for path in stamps:
        *parents, last = path.split('.')
        node = out
        for key in parents:
            if not isinstance(node.get(key), dict):
                break
            node[key] = node = dict(node[key])
        else:
            if last in node:
                del node[last]
                removed = True
    return out, removed


def accepts_gzip(header):
    """Whether an ``Accept-Encoding`` header accepts gzip: by name (``gzip`` or ``x-gzip``), else by ``*``, at q > 0."""
    weights = {}
    for part in str(header or '').split(','):
        name, _, params = part.partition(';')
        name = name.strip().lower()
        if not name:
            continue
        weight = 1.0
        for param in params.split(';'):
            key, _, value = param.partition('=')
            if key.strip().lower() == 'q':
                try:
                    weight = float(value.strip())
                except ValueError:
                    weight = 0.0
        weights[name] = max(weight, weights.get(name, 0.0))
    named = [weights[n] for n in ('gzip', 'x-gzip') if n in weights]
    return (max(named) if named else weights.get('*', 0.0)) > 0


def body_etag(body, gzipped=False, weak=False):
    """An ETag over the uncompressed body; gzip adds ``-gzip`` (RFC 9110 8.8.3); weak (``W/``) without build stamps."""
    return f'{"W/" if weak else ""}"{hashlib.sha256(body).hexdigest()[:32]}{"-gzip" if gzipped else ""}"'


def etag_matches(header, tag):
    """``If-None-Match`` against ``tag`` by RFC 9110's weak comparison (``W/`` ignored); ``*`` matches any."""
    opaque = lambda t: t[2:] if t.startswith('W/') else t
    for part in str(header or '').split(','):
        part = part.strip()
        if part == '*' or opaque(part) == opaque(tag):
            return True
    return False


# A client that hangs up mid-response (a closed tab, a cancelled fetch): logged at debug, never an error or a 500.
CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'
    API = {'/api/desk': desk_body, '/api/pulse': pulse, '/api/research': research_view, '/api/system': system_body, '/api/market_read': market_read}
    QUERY_API = {'/api/list': api_list, '/api/detail': api_detail, '/api/records': api_records,
                 '/api/forecasts': api_forecasts, '/api/execution': api_execution,
                 '/api/wiki': api_wiki, '/api/ratings': api_ratings, '/api/lookup': api_lookup}
    VIEW_API = {'/api/system': api_system, '/api/desk': api_desk}  # served whole without a query, narrowed by ``?view=`` (same auth)
    # The trader room (docs/product/ui-spec.md) at /, and the modules it imports; v1's desk.js screens were removed (#16).
    FILES = {'/': ('index.html', 'text/html; charset=utf-8'), '/style.css': ('style.css', 'text/css'), '/v2.css': ('v2.css', 'text/css'),
             '/notifications.js': ('notifications.js', 'text/javascript'), '/notifications.css': ('notifications.css', 'text/css'),
             '/v2.js': ('v2.js', 'text/javascript'), '/v2-model.js': ('v2-model.js', 'text/javascript'),
             '/workspace.js': ('workspace.js', 'text/javascript'),
             '/v2-views.js': ('v2-views.js', 'text/javascript'), '/v2-charts.js': ('v2-charts.js', 'text/javascript'),
             '/chart-theme.js': ('chart-theme.js', 'text/javascript'),  # the one chart palette charts.js and v2-charts.js read
             # v2-views.js's page modules (ADR 0024): shared primitives, then one module per page.
             '/v2-ui.js': ('v2-ui.js', 'text/javascript'), '/v2-markets.js': ('v2-markets.js', 'text/javascript'),
             '/v2-execution.js': ('v2-execution.js', 'text/javascript'), '/v2-research.js': ('v2-research.js', 'text/javascript'),
             '/markdown.js': ('markdown.js', 'text/javascript'), '/wiki.js': ('wiki.js', 'text/javascript'),  # System -> Wiki (#2053)
             '/desk.css': ('desk.css', 'text/css'), '/desk-model.js': ('desk-model.js', 'text/javascript'),
             '/desk-view.js': ('desk-view.js', 'text/javascript'),
             '/charts.js': ('charts.js', 'text/javascript'), '/market.js': ('market.js', 'text/javascript'),
             '/ai-position.js': ('ai-position.js', 'text/javascript'),
             '/ai-strategy.js': ('ai-strategy.js', 'text/javascript'),
             '/lab-view.js': ('lab-view.js', 'text/javascript'), '/lists.js': ('lists.js', 'text/javascript'),
             '/names.js': ('names.js', 'text/javascript'), '/units.js': ('units.js', 'text/javascript'),
             '/settings.js': ('settings.js', 'text/javascript'), '/request.js': ('request.js', 'text/javascript'),
             '/mood.js': ('mood.js', 'text/javascript'), '/sources.js': ('sources.js', 'text/javascript'),
             '/subject.js': ('subject.js', 'text/javascript'), '/terms.js': ('terms.js', 'text/javascript'), '/analyst-view.js': ('analyst-view.js', 'text/javascript'),
             '/motion.js': ('motion.js', 'text/javascript'),  # shell motion, sheets, popovers, toasts, ticks, sorting
             '/agreement.js': ('agreement.js', 'text/javascript'),
             '/ai-lens.js': ('ai-lens.js', 'text/javascript'),
             '/economy.js': ('economy.js', 'text/javascript'), '/economy.css': ('economy.css', 'text/css'), '/theme.css': ('theme.css', 'text/css'), '/asset-identities.css': ('asset-identities.css', 'text/css'),
             '/journal.js': ('journal.js', 'text/javascript'), '/journal.css': ('journal.css', 'text/css'),
             '/vendor/fonts/inter.woff2': ('vendor/fonts/inter.woff2', 'font/woff2'),
             '/vendor/fonts/jetbrains-mono.woff2': ('vendor/fonts/jetbrains-mono.woff2', 'font/woff2'),
             '/session-summary.js': ('session-summary.js', 'text/javascript'),  # Astra's module (#230); 404 until it ships
             '/asset-identities.js': ('asset-identities.js', 'text/javascript'),  # Astra's asset logos/identity module (#230)
             '/vendor/asset-identities/icons.js': ('vendor/asset-identities/icons.js', 'text/javascript'),  # its inline SVG data (#1965)
             '/vendor/asset-identities/company-glyphs.js': ('vendor/asset-identities/company-glyphs.js', 'text/javascript'),  # the company marks (Simple Icons paths)
             '/guests.js': ('guests.js', 'text/javascript'),  # the owner's guest access dialog (#3256)
             '/session-access.js': ('session-access.js', 'text/javascript'),  # Astra's session-expiry recovery (#510); 404 until it ships
             '/vendor/lightweight-charts.js': ('vendor/lightweight-charts.standalone.production.js', 'text/javascript'),
             '/vendor/NOTICE-lightweight-charts': ('vendor/NOTICE-lightweight-charts', 'text/plain; charset=utf-8'),
             '/vendor/LICENSE-lightweight-charts': ('vendor/LICENSE-lightweight-charts', 'text/plain; charset=utf-8')}
    # Old links keep working: the v2 preview's URL now redirects to / (the browser keeps the #page/id fragment).
    # 302, not 301, so a rollback is not pinned in browser caches.
    REDIRECTS = {'/v2.html': '/'}
    # On every response, the base class's own errors included (#510): HTTPS only from the first visit (browsers ignore
    # it over plain HTTP, so DESK_ENV=dev is unaffected), and no Referer sent anywhere. No route sends
    # Access-Control-Allow-Origin: the dashboard and the login are same-origin only.
    SECURITY_HEADERS = {'Strict-Transport-Security': 'max-age=31536000', 'Referrer-Policy': 'no-referrer'}

    def log_message(self, *_):
        pass  # never echo headers, credentials or user-controlled paths

    def send_response(self, code, message=None):
        super().send_response(code, message)
        for name, value in self.SECURITY_HEADERS.items():
            self.send_header(name, value)

    def respond(self, code, body, content_type='application/json', cache='no-store', headers=None, stamps=()):
        """Never a ``WWW-Authenticate`` challenge (#510).

        A JSON, script or stylesheet body over ``GZIP_MIN_BYTES`` is gzipped when accepted and always carries
        ``Vary: Accept-Encoding``. A 200 with ``cache=REVALIDATE`` carries ``body_etag`` (weak over the body
        without ``BUILD_STAMPS`` when present); a matching ``If-None-Match`` gets 304 with no body. HEAD sends
        GET's headers."""
        basis, stamped = without_stamps(body, stamps)
        if not isinstance(body, bytes):
            if stamped:
                hashed = json.dumps(basis, default=str).encode()
                if stamps == ('at',) and next(iter(body), None) == 'at':
                    at_bytes = json.dumps(body['at'], default=str).encode()
                    body = b'{"at": ' + at_bytes + (b', ' + hashed[1:] if basis else b'}')
                else:
                    body = json.dumps(body, default=str).encode()
            else:
                body = hashed = json.dumps(body, default=str).encode()
        else:
            hashed = body
        request = getattr(self, 'headers', None) or {}
        kind = content_type.split(';', 1)[0].strip()
        is_json, is_asset = kind == 'application/json', kind in ASSET_TYPES
        compressible = (is_json or is_asset) and len(body) > GZIP_MIN_BYTES
        gzipped = compressible and accepts_gzip(request.get('Accept-Encoding'))
        validators = {'Vary': 'Accept-Encoding'} if compressible else {}
        if (is_json or is_asset) and code == 200 and cache == REVALIDATE:
            validators['ETag'] = body_etag(hashed, gzipped, weak=stamped)
            if etag_matches(request.get('If-None-Match'), validators['ETag']):
                code, body, gzipped = 304, b'', False
        if gzipped:
            body = gzip.compress(body, compresslevel=6, mtime=0)
            validators['Content-Encoding'] = 'gzip'
        try:
            self._send(code, body, content_type, cache, validators, headers)
        except CLIENT_GONE as e:  # the client closed the connection first: nothing to answer, not a server error
            self.close_connection = True
            logging.getLogger(__name__).debug('client disconnected during %s %s: %s', getattr(self, 'command', '?'), code,
                                              type(e).__name__)

    def _send(self, code, body, content_type, cache, validators, headers):
        self.send_response(code)
        if code != 304:  # a 304 carries the validators and caching headers only (RFC 9110 15.4.5)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        for name, value in validators.items():
            self.send_header(name, value)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'")
        for name, value in (headers or {}).items():
            if name not in self.SECURITY_HEADERS:  # sent once, by send_response (auth.handle passes the same Referrer-Policy)
                self.send_header(name, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def api(self, code, body, content_type='application/json', stamps=()):
        """A dashboard read (the analyst token reads these too): a 200 is ``REVALIDATE`` (ETag, 304), anything else
        ``no-store``. ``stamps``: the live route's ``BUILD_STAMPS``."""
        return self.respond(code, body, content_type, cache=REVALIDATE if code == 200 else 'no-store', stamps=stamps)

    def login_required(self, path):
        """No dashboard login: a page goes to the sign-in page (303 to the fixed ``/login``; the browser keeps its
        ``#page`` fragment), anything else is a bare JSON 401. Neither says whether the route exists."""
        if path in self.REDIRECTS or self.FILES.get(path, ('', ''))[1].startswith('text/html'):
            return self.respond(303, b'', 'text/plain; charset=utf-8', headers={'Location': '/login'})
        return self.respond(401, {'error': 'authentication_required'})

    def do_GET(self):
        route = urlsplit(self.path)
        if route.path in HEALTH_PATHS and not route.query:
            return self.respond(200, health())
        if route.path == PUBLIC_RECORD and not route.query:  # public, allowlisted, cached a minute (public_record_cached)
            body = public_record_cached()  # public, so Cloudflare absorbs anonymous load (an unavailable one only briefly)
            return self.respond(200, body, cache='public, max-age=60' if body['status'] != 'unavailable' else 'public, max-age=10')
        if auth.handles(route.path):  # /login, its assets and /auth/*: public, with their own origin and rate checks
            return auth.handle(self, AUTH)
        # The dashboard login: a session cookie, or the owner's explicitly sent Basic header while legacy Basic is on
        # (AUTH.authorize: safe reads only). DESK_ENV=dev and public staging need none. The analyst token reads /api/*.
        # A Basic check is a sign-in attempt: while its client is over the form's limit, every route answers the form's 429.
        try:
            dashboard = DEV or staging_public() or AUTH.authorize(self.headers, 'GET', route.path, self.client_address[0]) is not None
        except auth.AuthError as limited:  # only the rate limit escapes authorize (#522)
            result = limited.response()
            return self.respond(result.status, result.body, headers=result.headers)
        intro = INTRO_FILES.get('/intro.html' if route.path == '/' and not dashboard else route.path)
        if intro and not route.query:  # signed-out ``/`` is the public intro; its assets are public to everyone
            return self.respond(200, (STATIC / intro[0]).read_bytes(), intro[1], cache='no-store' if intro[1].startswith('text/html') else 'private, max-age=86400' if intro[0].startswith('vendor/') else REVALIDATE)
        if not dashboard and not (analyst_authorized(self.headers.get('Authorization')) and route.path.startswith('/api/')) \
                and not alerts_authorized(self.headers.get('Authorization'), 'GET', route.path):
            return self.login_required(route.path)
        if LIFECYCLE is not None:
            LIFECYCLE.touch()
        if route.path in marketdata.ROUTES:  # market data, lists and detail are the only routes that take a query string
            return self.api(*market_response(route.path, route.query))
        if route.path == '/api/markets/cross':  # mainnet public data, live even when dev replays fixtures
            try:
                return self.api(*markets_cross(route.query))
            except Exception as e:
                traceback.print_exc()
                return self.respond(502, {'error': 'upstream_error', 'detail': type(e).__name__})
        if route.path == '/api/evidence':  # the dashboard's own route: not the analyst token, not
            # the read token, public only under staging_public() (#183: this guard used to ignore it, unlike every other route)
            if not dashboard:
                return self.respond(401, {'error': 'dashboard_auth_required'})
            try:
                return self.respond(*api_evidence(route.query))
            except Exception as e:
                traceback.print_exc()
                return self.respond(500, {'error': type(e).__name__})
        if route.path == '/api/notifications':  # #490 notify-1: a dashboard read as /api/evidence (a session or the owner's
            # Basic, public only under staging_public()), never the analyst or read token: no per-event AI in this slice
            if not dashboard:
                return self.respond(401, {'error': 'dashboard_auth_required'})
            return self.respond(*api_notifications(route.query), cache='no-store')
        if route.path == '/api/journal':  # the trading journal: a dashboard read as /api/notifications, records only
            if not dashboard:
                return self.respond(401, {'error': 'dashboard_auth_required'})
            return self.respond(*api_journal(route.query), cache='no-store')
        if route.path == '/api/export':  # a CSV attachment of one list (api_export); the same login as every /api read
            code, body, name = api_export(route.query)
            if code != 200:
                return self.respond(code, body)
            return self.respond(200, body, 'text/csv; charset=utf-8', headers={'Content-Disposition': f'attachment; filename="{name}"'})
        if route.path == '/api/openapi.json' and not route.query:  # the contract of every route below (terminal/openapi.py)
            return self.api(200, api_spec())
        fields = None
        if route.path in self.API:
            try:
                query, fields = take_fields(route.query)
            except BadQuery as e:
                return self.respond(400, {'error': e.code})
            route = route._replace(query=query)
        if route.query and route.path not in self.QUERY_API and route.path not in self.VIEW_API:
            return self.respond(404, {'error': 'not_found'})
        if route.path in self.API or route.path in self.QUERY_API:
            fixtures = os.environ.get('DESK_FIXTURES') if DEV else None  # dev only: replay a production snapshot
            try:
                if fixtures:
                    return self.api(*projected(fixture_response(Path(fixtures), route.path, route.query), fields))
                stamps = BUILD_STAMPS.get(route.path, ())
                if route.path in self.QUERY_API:
                    return self.api(*self.QUERY_API[route.path](route.query), stamps=stamps)
                if route.query:  # a VIEW_API route (the guard above refused every other route's query)
                    code, body = self.VIEW_API[route.path](route.query)
                    return self.api(*projected((code, body), fields), stamps=stamps)
                return self.api(*projected((200, self.API[route.path]()), fields), stamps=stamps)
            except Exception as e:
                traceback.print_exc()
                return self.respond(500, {'error': type(e).__name__})
        if route.path.startswith('/diagrams/'):  # the wiki's images, behind the same login as the wiki (#2401)
            file = diagram_file(route.path)
            if file is None:
                return self.respond(404, {'error': 'not_found'})
            return self.respond(200, file.read_bytes(), 'image/svg+xml', cache=REVALIDATE)
        if route.path in self.REDIRECTS:
            return self.respond(302, b'', 'text/plain; charset=utf-8', headers={'Location': self.REDIRECTS[route.path]})
        if route.path not in self.FILES:
            return self.respond(404, {'error': 'not_found'})
        file, mime = self.FILES[route.path]
        if not (STATIC / file).is_file():  # a listed module not shipped yet is a 404, never a dropped connection
            return self.respond(404, {'error': 'not_found'})
        body = (STATIC / file).read_bytes()
        if mime.startswith('text/html'):
            body = staging_page(body)
        # Vendored libraries are pinned by version, so browsers may keep them for a day; the app's own scripts and
        # stylesheets revalidate on every load (ETag, 304 when unchanged); pages are never stored.
        cache = 'private, max-age=86400' if file.startswith('vendor/') else REVALIDATE if mime in ASSET_TYPES else 'no-store'
        self.respond(200, body, mime, cache=cache)

    def unsupported(self):
        if auth.handles(urlsplit(self.path).path):  # a wrong method on /login or /auth/*: auth's own 405, never the inbox
            return auth.handle(self, AUTH)
        self.respond(405, {'error': 'read_only'})

    def do_POST(self):
        """The write routes: POST /api/inbox?kind=brief|ideas|reviews|forecasts from the routines (analyst token;
        ``forecasts`` via ``lab.predmarkets.forecast_feed.post``) and POST /api/ingest/ratings from the owner PC (ingest
        token, ``ingest_ratings``). ``POST /auth/*`` is
        terminal/auth.py's; a dashboard login reaches none of them."""
        route = urlsplit(self.path)
        if auth.handles(route.path):
            return auth.handle(self, AUTH)
        if route.path == '/api/ingest/ratings' and not route.query:
            return self.ingest_ratings()
        if route.path == '/api/lookup/rate':
            return self.lookup_rate()
        if route.path != '/api/inbox':
            return self.unsupported()
        if not analyst_authorized(self.headers.get('Authorization')):  # the analyst token only, never AUTH
            return self.respond(401, {'error': 'analyst_token_required'})
        if LIFECYCLE is not None:
            LIFECYCLE.touch()
        kind = dict(x.split('=', 1) for x in route.query.split('&') if '=' in x).get('kind')
        if kind not in INBOX_KINDS:
            return self.respond(400, {'error': 'bad_kind', 'allowed': INBOX_KINDS})
        try:
            size = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            size = 0
        if not 0 < size <= (INBOX_FORECASTS_MAX_BYTES if kind == 'forecasts' else INBOX_MAX_BYTES):
            return self.respond(413, {'error': 'bad_size'})
        try:
            body = json.loads(self.rfile.read(size))
            if kind == 'forecasts':
                from lab.predmarkets import forecast_feed
                doc = forecast_feed.post(body)
            else:
                doc = inbox_write(kind, body)
            desk_drop()
        except Exception as e:  # any malformed document is the sender's error: answer 400, never drop the connection
            return self.respond(400, {'error': 'invalid', 'detail': f'{type(e).__name__}: {e}'[:200]})
        return self.respond(200, doc)

    def ingest_ratings(self, db=None):
        """POST /api/ingest/ratings (#2478): a batch of ratings from ops/pc/ratings_local.py, each checked by
        ``lab.ratings.schema.validate`` and stored in the desk database (``lab.ratings.store.ingest``). 401 without the
        ingest token, 413 on a bad size, 422 on a malformed batch or when every rating is refused, else 200."""
        if not ingest_authorized(self.headers.get('Authorization')):  # the ingest token only, never AUTH
            return self.respond(401, {'error': 'ingest_token_required'})
        try:
            size = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            size = 0
        if not 0 < size <= RATINGS_MAX_BYTES:
            return self.respond(413, {'error': 'bad_size'})
        try:
            body = json.loads(self.rfile.read(size))
        except ValueError:
            return self.respond(422, {'error': 'bad_json'})
        from lab.core import desk_db
        from lab.ratings import store
        con = desk_db.connect(Path(os.environ['LAB_LIVE_DIR']) / 'desk.sqlite' if db is None else db)
        try:
            code, doc = store.ingest(con, body)
        finally:
            con.close()
        return self.respond(code, doc)

    def lookup_rate(self, db=None, **rate):
        """POST /api/lookup/rate (#2941 step D, owner 2026-11-23): "Rate this now" on the stock lookup. The owner's
        cookie session only, same origin, its CSRF value, body exactly ``{"symbol": "<TICKER>"}`` (``auth.owner_post``);
        then ``ops.jobs.ratings_fallback.rate_now``: a stock outside the ratings book, at most
        ``RATINGS_ON_DEMAND_PER_DAY`` calls a UTC day, the desk-wide budget checked before the call. Display only: the
        rating is kept apart from the book and never traded. Refused under STAGING=1."""
        if safety.staging():
            return self.respond(503, {'error': 'staging', 'reason': 'On-demand ratings are off on staging.'})
        try:
            doc = auth.owner_post(self, AUTH, '/api/lookup/rate', {'symbol'})
        except auth.AuthError as error:
            result = error.response()
            return self.respond(result.status, result.body, headers=result.headers)
        from lab.desk import lookup
        from ops.jobs import ratings_fallback
        symbol = lookup.symbol(doc['symbol'])
        if symbol is None:
            return self.respond(400, {'error': 'bad_symbol', 'reason': 'Not a ticker.'})
        if LIFECYCLE is not None:
            LIFECYCLE.touch()
        db = Path(os.environ['LAB_LIVE_DIR']) / 'desk.sqlite' if db is None else db
        try:
            code, body = ratings_fallback.rate_now(symbol, db=db, **rate)
        except Exception as e:  # a crash is the request's visible failure, never a dropped connection
            traceback.print_exc()
            return self.respond(500, {'error': type(e).__name__, 'reason': 'The rating could not be made.'})
        return self.respond(code, body)

    do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = unsupported


STAGING_BANNER = ('<p id="staging-banner" class="staging-banner" role="alert"><b>STAGING</b> preview of {sha}: not production. '
                  'Every order and transfer path is off (STAGING=1); no trading or account credentials are loaded{data}.{public}</p>')
STAGING_DATA_NOTE = '; market data comes from a dedicated, empty Alpaca paper account (market data only)'


def source_commit() -> str:
    """This process's commit (``DESK_COMMIT_SHA``) or ``''``; imported late so only lab.trading.safety loads before the
    scheduler."""
    from lab.core import build_info
    return build_info.commit()


def staging_page(html: bytes) -> bytes:
    """Under STAGING=1 the page carries a STAGING banner above the header and a "STAGING · " title, so a preview is
    never mistaken for production. Served into the HTML (no script needed); production pages are unchanged."""
    if not safety.staging():
        return html
    sha = (source_commit() or 'local')[:7]
    text = html.decode('utf-8').replace('<title>', '<title>STAGING · ', 1)
    public = ' Public preview, no login.' if staging_public() else ''
    data = STAGING_DATA_NOTE if safety.dedicated_data_account() else ''  # after the boot check, which drops a refused key
    banner = STAGING_BANNER.format(sha=sha, public=public, data=data)
    return text.replace('<body class="v2">', '<body class="v2 staging">' + banner, 1).encode('utf-8')


def main():
    # STAGING=1 only (no-op elsewhere): exits 2 if a strategy key is set or the market-data account is not empty;
    # a failed check drops the data key and staging serves without Alpaca data (lab/trading/safety.py, docs/operations/ops.md Staging).
    safety.staging_boot_check()
    if os.environ.get('STAGING_PUBLIC') == '1' and not safety.staging():
        print('STAGING_PUBLIC=1 ignored: only honored under STAGING=1', flush=True)
    if not DEV and not staging_public():
        try:  # a 24+ character owner password distinct from every other credential, the HTTPS origin, valid viewer hashes
            AUTH.validate_config()
        except auth.AuthError as e:  # a fixed code only: never a credential or a configured value (docs/operations/auth.md)
            raise RuntimeError(f'dashboard_authentication_required: {e.code} (DESK_DASHBOARD_PASSWORD 24+ chars; '
                               'DESK_AUTH_ORIGIN; docs/operations/auth.md)') from None
    global LIFECYCLE
    stop = threading.Event()
    if safety.staging():
        print('STAGING=1: staging preview. Every order and transfer path returns "skipped: staging" (lab/trading/safety.py)', flush=True)
        LIFECYCLE = replay.Lifecycle()
        view = LIFECYCLE.view()
        print(f"STAGING lifecycle: exits cleanly (code 0) after {view['idle_hours']:g} h without an authenticated request "
              f"(no minimum lease)", flush=True)
    global _DESK_STOP
    _DESK_STOP = stop
    # DESK_ENV=dev: nothing; else the volume check, DESK_PAUSE and the thread (scheduler.py). DESK_PROCESS=trader: it
    # returns only at SIGTERM, so this process serves no page; DESK_PROCESS=web: no job, the trader's records (split.py)
    worker = scheduler.start(stop)
    # positions_index's marks (closes, stale coins' quotes): a stale cache read by /api/desk starts one background read
    # of what the account job holds (marketdata.py), until ``stop``; no thread starts here
    marketdata.serve_marks(stop, marks_wanted)
    serve_tokenized(stop)  # /api/desk's 24/7 gaps: a read starts one on a daemon thread, never waits on it (#3507)
    scheduler.serve_on_demand(stop)  # dev, no loop: a read of the market read or cross-venue snapshot starts its job (#3667)
    server = ThreadingHTTPServer(('127.0.0.1' if DEV else '0.0.0.0', int(os.environ.get('PORT', '8080'))), Handler)
    if LIFECYCLE is not None:
        threading.Thread(target=idle_watch, args=(server, stop, worker), daemon=True, name='idle-watch').start()
    _DESK_CACHE['on'] = True  # while it serves, /api/desk is answered from the warm build (desk_body)
    _SYSTEM_CACHE['on'] = True  # and /api/system from a build at most SYSTEM_CACHE_S old (system_body)
    try:
        server.serve_forever()
    finally:
        _DESK_CACHE['on'] = False
        _SYSTEM_CACHE['on'] = False
        stop.set()
        server.server_close()


if __name__ == '__main__':
    main()
