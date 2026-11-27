"""The evidence read model behind ``GET /api/evidence?kind=…&id=…`` (docs/product/ui-spec.md "Evidence contract", #160).

For one position, sleeve, order, decision, research verdict or market it answers: what does the desk hold about it, where does
each fact come from, how fresh is it, and where does it lead next. Everything here is read-only and bounded. It reads the
service's in-memory job values, the journal (the lab/live state file, at most 200 runs, re-parsed only when the file
changes), the decision trace and valuation ledger in the same state dir (``lab.trading.decision_trace``, ``lab.accounting.fill_nav``;
the trace is loaded lazily, only for ``kind=order``/``kind=decision``, and tail-read: a repeated call re-reads only
what its file grew by, not the whole file, #177) and the research results files of experiments on the leaderboard.
It never calls a venue, a data provider or a model, never runs a backtest, and never writes.

Every fact carries ``meta``:
- ``as_of`` and ``source``;
- ``status``: ok | stale | failed | missing;
- ``env``: the account environment, paper | demo | testnet | production-data;
- ``basis``: the evidence basis, observed | broker-confirmed | modelled | simulated;
- ``reason``, ``failed_at`` and ``last_ok_at``, when known.

A broker-confirmed demo fill is still ``env: demo``: demo money is not evidence of an edge. Reasons come from the fixed
``REASONS`` vocabulary, never from an upstream error's text. Text from the sources (theses, notes, verdict reasons) is
data: it is served as bounded JSON strings, never as markup and never as a link. The only links are GitHub links to
this repository and the app's own ``#page/id`` routes (``safe_link``).

Research provenance: a verdict is pinned only to the revision its results file records (``holdout.evaluated_at_commit``,
written by the research runner at holdout time, #165). When none is recorded it is ``unpinned``, and its file links point at main with
``pinned: false``. Nothing here derives a revision from the running commit or from HEAD, and nothing reruns a study.
"""
from __future__ import annotations

from datetime import datetime, timezone
import sqlite3
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import quote, urlsplit

from lab.paths import RESULTS as RESULTS_DIR


KINDS = ('position', 'sleeve', 'order', 'verdict', 'market', 'decision', 'veto', 'retro')
STATUSES = ('ok', 'stale', 'empty', 'missing', 'failed')  # the answer's top-level status
META_STATUSES = ('ok', 'stale', 'failed', 'missing')      # one fact's source
ENVS = ('paper', 'demo', 'testnet', 'production-data')
BASES = ('observed', 'broker-confirmed', 'modelled', 'simulated')

REPO_URL = 'https://github.com/example-owner/polymarket-research-desk'
# The seven destinations of the terminal's router (terminal/static/v2-model.js PAGES), and the pages whose router opens
# an entity id today. A page not in ENTITY_PAGES gets its bare route: an entity deep link the UI cannot open yet is
# never emitted (Astra's amended contract on #122). ``#desk/<symbol>`` is the Desk's position route (C12, #162).
PAGES = ('desk', 'alpha', 'markets', 'execution', 'research', 'system', 'settings')
ENTITY_PAGES = frozenset({'desk', 'alpha', 'markets', 'execution', 'research'})

# The ids each kind accepts (SYNC-20260926-C11 on #122).
IDS = {'position': re.compile(r'[A-Za-z0-9][A-Za-z0-9._/:-]{0,63}'),   # the venue's own symbol: SPY, BTCUSD, a Kalshi ticker
       'sleeve': re.compile(r'[a-z0-9][a-z0-9_-]{0,63}'),              # alphas[].id: etf-sma-trend, ai-ideas
       'order': re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}'),         # alpaca_orders[].ref (``order_ref``)
       'verdict': re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}'),       # the leaderboard's experiment name
       'market': re.compile(r'[A-Z0-9]{1,12}'),                         # a coin of the cross-venue snapshot: BTC
       'decision': re.compile(r'dt-[A-Za-z0-9._-]{1,90}'),              # a decision trace's trace_id (SYNC-20260926-C20)
       'veto': re.compile(r'summary|vt-[0-9]{8}-[0-9a-f]{10}'),         # a scored veto's veto_id, or the record (C22)
       'retro': re.compile(r'latest|rt-[a-z_]{1,40}-[0-9]{4}-W[0-9]{2}')}  # a retro's retro_id, or the newest one (C22)
ORDER_REF = IDS['order']

MAX_FACTS, MAX_RECORDS, MAX_RELATED, MAX_LIST, MAX_TEXT = 30, 20, 12, 12, 280

REASONS = {
    'not_read_yet': 'the source has not been read since the service started',
    'not_configured': 'the account is not configured',
    'source_failed': 'the latest read of the source failed',
    'source_stale': 'the latest good read is older than three of its cycles',
    'restored_value': 'the last good value from before the restart; the source has not been read since the service started',
    'source_missing': 'the source file does not exist',
    'unknown_id': 'not found in the sources searched',
    'no_rows': 'the sources searched hold no rows of this kind',
    'result_stale': 'the leaderboard marks this result stale or contaminated',
    'not_recorded': 'no decision trace was recorded for this order: it was sent before the trace shipped, or by a path the trace does not cover yet',
    'aged_out': 'the decision trace for this order has aged out: the trace keeps only its most recent records (it rotates '
                'past 16 MB and the index holds the last 20,000), and this order is older than the oldest one kept',
    'no_trace': 'no decision trace has been written yet',
    'fill_not_found': "the order is in neither the fill ledger's nor the account's recent orders",
    'fill_pending': 'the order is sent; the fill ledger has not settled it yet',
    'outcome_pending': 'no valuation of the sleeve after this decision yet',
    'trace_build_failed': 'the decision trace for this order could not be built when it was sent',
    'trace_write_failed': 'the decision trace for this order is queued: writing it failed, and the next save retries',
    'not_a_sleeve_decision': 'an account-level order: no single sleeve owns its outcome',
    'unpinned': 'the results file records no evaluation revision',
    'venue_error': 'this venue did not answer in the snapshot',
    'not_a_sleeve': 'not a sleeve of the strategy account',
    'record_stale': "the record's own timestamp is older than its update cycle",
    'no_timestamp': 'the record carries no timestamp of its own',
    'no_veto_record': 'no veto has been recorded yet: vetoes before recording began are not recorded',
    'veto_not_recorded': 'vetoes before recording began are not recorded; nothing is reconstructed for them',
    'score_pending': 'awaiting supported completed closes, a required reference timestamp, or calendar availability',
    'rule_window_open': "a rule skip is scored only after its post's 36-hour read window closes: a later run may still book it",
    'no_reference': 'no reference price was recorded at decision time, so it is not scored',
    'taken_later': 'a later run booked the idea from the same post: not a veto, not scored',
    'no_retro': 'no retro has been written yet',
    'insufficient_sample': 'too few scored vetoes for a verdict: no improvement is inferred',
    'no_plan': 'the next-session preview holds no plan: no upcoming session',
}

GITHUB_PATH = re.compile(r'/example-owner/polymarket-research-desk/(?:blob|tree|commit|issues|pull)/[A-Za-z0-9._/-]{1,200}')
APP_ROUTE = re.compile(r'#(?:desk|alpha|markets|execution|research|system|settings)(?:/[A-Za-z0-9%._~-]{1,200})?')
REVISION = re.compile(r'[0-9a-f]{7,40}')
CONTROL = re.compile(r'[\x00-\x1f\x7f  ]+')


# ------------------------------------------------------------------ primitives

def valid_id(kind: str, ident) -> bool:
    return kind in IDS and isinstance(ident, str) and bool(IDS[kind].fullmatch(ident))


def order_ref(client_order_id) -> str | None:
    """The served id of an Alpaca order: its ``client_order_id`` when that is a plain token (the bot's are
    ``lab-<run>-<symbol>``), else ``o-`` and 16 hex characters of its SHA-256; None without one."""
    if not isinstance(client_order_id, str) or not client_order_id:
        return None
    if ORDER_REF.fullmatch(client_order_id):
        return client_order_id
    return 'o-' + hashlib.sha256(client_order_id.encode()).hexdigest()[:16]


def _text(v) -> str | None:
    if v is None:
        return None
    s = re.sub(r'\s+', ' ', CONTROL.sub(' ', str(v))).strip()
    return s[:MAX_TEXT - 1] + '…' if len(s) > MAX_TEXT else s


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v if math.isfinite(v) else None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _value(v):
    """A fact's value: a number, a bounded string, a bool, null, or a short list of those. Anything else is null."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return _num(v)
    if isinstance(v, str):
        return _text(v)
    if isinstance(v, (list, tuple)):
        return [_value(x) for x in list(v)[:MAX_LIST] if x is None or isinstance(x, (bool, int, float, str))]
    return None


def _stamp(v) -> str | None:
    """An ISO timestamp as given, when it parses; else None."""
    if not isinstance(v, str) or len(v) > 40:
        return None
    try:
        datetime.fromisoformat(v.replace('Z', '+00:00'))
    except ValueError:
        return None
    return v


def iso(t: float | None) -> str | None:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds') if t else None


def _age(stamp, now: datetime) -> float | None:
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (now - t).total_seconds()


def safe_link(url) -> str | None:
    """``url`` when it is a GitHub link into this repository (https, github.com, no query, no ``..``) or one of the app's
    own ``#page/id`` routes; else None. Every link and route in an answer passes through here."""
    if not isinstance(url, str) or len(url) > 300:
        return None
    if APP_ROUTE.fullmatch(url):
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (parts.scheme == 'https' and parts.netloc == 'github.com' and not parts.query and not parts.fragment
            and GITHUB_PATH.fullmatch(parts.path) and '..' not in parts.path.split('/')):
        return url
    return None


def route(page: str, ident=None) -> str | None:
    """The terminal route of a page, with the entity id only where the router opens one (``ENTITY_PAGES``)."""
    if page not in PAGES:
        return None
    if ident is None or page not in ENTITY_PAGES:
        return f'#{page}'
    return f'#{page}/{quote(str(ident), safe="")}'


def blob(revision: str | None, path: str) -> str | None:
    return safe_link(f'{REPO_URL}/blob/{revision or "main"}/{path}')


# ------------------------------------------------------------------ sources and meta

def source(status='ok', as_of=None, reason=None, failed_at=None, last_ok_at=None) -> dict:
    """One source's state: what every fact read from it carries in ``meta``."""
    assert status in META_STATUSES and (reason is None or reason in REASONS)
    return {'status': status, 'as_of': as_of, 'reason': reason, 'failed_at': failed_at, 'last_ok_at': last_ok_at}


def job_source(job, cadence: float, now: datetime, last_ok_at=None) -> dict:
    """A scheduler job's state (terminal/scheduler.py ``JOBS``): failed when its latest run failed (its value is then not
    served as current), missing before its first run, stale when its last run is older than three cycles. A value
    restored at the start (the warm restart's ``restored: {ok_at, source, at}``, before the job's first run) is stale
    as of when it was last good, never current."""
    job = job if isinstance(job, dict) else {}
    if job.get('error') and job.get('at'):
        value = job.get('value')
        last = last_ok_at or (value.get('at') if isinstance(value, dict) else None)
        return source('failed', None, 'source_failed', job['at'], last)
    restored = job.get('restored')
    if isinstance(restored, dict) and job.get('value') is not None:
        return source('stale', restored.get('ok_at'), 'restored_value', None, restored.get('ok_at'))
    if not job.get('at') or job.get('value') is None:
        return source('missing', None, 'not_read_yet')
    age = _age(job['at'], now)
    if age is None or age > 3 * cadence:
        return source('stale', job['at'], 'source_stale')
    return source('ok', job['at'])


def meta(src: dict, name: str, env: str, basis: str, as_of=None, status=None, reason=None, hypothetical=False) -> dict:
    """``hypothetical=True`` marks a modelled figure of a trade that was never made (a scored veto, C22): it is never
    part of a P&L, a NAV or an account balance."""
    assert env in ENVS and basis in BASES and (not hypothetical or basis == 'modelled')
    status = status or src['status']
    reason = reason if status != src['status'] or reason else src.get('reason')
    out = {'as_of': _stamp(as_of) or _stamp(src.get('as_of')), 'source': _text(name)[:80], 'status': status, 'env': env, 'basis': basis}
    if reason:
        out['reason'] = REASONS[reason]
    for k in ('failed_at', 'last_ok_at'):
        if _stamp(src.get(k)):
            out[k] = src[k]
    if hypothetical:
        out['hypothetical'] = True
    return out


def fact(label: str, value, m: dict) -> dict:
    return {'label': _text(label)[:60], 'value': _value(value), 'meta': m}


def facts_of(pairs, m: dict) -> list[dict]:
    """Facts for the pairs whose value is present: a source's absent field is left out, never shown as zero."""
    return [fact(label, value, m) for label, value in pairs if value is not None and value != [] and value != '']


def gap(label: str, src: dict, name: str, env: str, basis: str, status=None, reason=None) -> dict:
    """A placeholder fact for a source that failed or holds nothing yet: value null, the reason in ``meta``."""
    return fact(label, None, meta(src, name, env, basis, status=status or src['status'], reason=reason or src.get('reason')))


def record(kind: str, ident, at=None, link=None, **extra) -> dict:
    return {'type': kind, 'id': _text(ident), 'at': _stamp(at), 'link': safe_link(link) if link else None, **extra}


def related(kind: str, ident, label, page: str, route_id=None) -> dict | None:
    """A link to another entity: its evidence ``kind``/``id`` and the terminal ``route`` that shows it (``route_id``
    when the page's id is not the entity's, e.g. an order's venue)."""
    r = route(page, ident if route_id is None else route_id)
    if kind not in KINDS or not valid_id(kind, ident) or not safe_link(r):
        return None
    return {'kind': kind, 'id': ident, 'label': _text(label), 'route': r}


def answer(kind: str, ident: str, status: str, *, claim=None, facts=(), records=(), links=(), reason=None, src=None,
           searched=(), page_route=None, **extra) -> dict:
    """The response. ``claim`` is served only for ok/stale; a failed, missing or empty answer carries its reason (and
    ``failed_at``/``last_ok_at`` for a failure) and no claim. Lists are bounded; links and routes are re-validated."""
    assert status in STATUSES
    shown = status in ('ok', 'stale')
    out = {'kind': kind, 'id': ident, 'status': status, 'claim': _text(claim) if shown and claim else None,
           'route': safe_link(page_route) if page_route else None,
           'facts': list(facts)[:MAX_FACTS] if status not in ('missing', 'empty') else [],
           'records': [r for r in records if r][:MAX_RECORDS],
           'related': list({(r['kind'], r['id']): r for r in links if r}.values())[:MAX_RELATED]}
    if reason:
        out['reason'] = REASONS[reason]
    if searched:
        out['searched'] = [_text(s) for s in searched]
    for k in ('failed_at', 'last_ok_at'):
        if src and _stamp(src.get(k)):
            out[k] = src[k]
    return out | extra


def _top(sources: list[dict]) -> str:
    return 'stale' if any(s['status'] == 'stale' for s in sources) else 'ok'


def _fmt(v) -> str:
    n = _num(v)
    return f'{n:,.6g}' if n is not None else str(v)


# ------------------------------------------------------------------ files: journal, leaderboard, results (cached)

_FILES: dict = {}  # path(s) -> (stamp, parsed value, last hit)
_EVIDENCE_CACHE = _FILES
_FILES_LOCK = threading.Lock()
# An entry of ``_FILES`` or ``_TAIL_CACHE`` not read for this long is dropped (``_expire``, checked on every access and
# before every insert), so what the evidence API holds in memory goes back between the owner's visits: with the
# decision trace files full (16 MiB current plus 16 MiB rotated) the two caches held about 200 MB for the life of the
# process (#911). The cost is one re-parse on the first request after a quiet spell; the incremental tail parsing
# (#177, #190) is unchanged.
IDLE_SECONDS = 600
_clock = time.monotonic  # the idle clock (a test fakes it)


def _hit(entry) -> float:
    """An entry's last-hit stamp: ``hit`` of a ``_TAIL_CACHE`` record, the third item of a ``_FILES`` tuple."""
    return entry['hit'] if isinstance(entry, dict) else entry[2]


def _expire(cache: dict, now: float) -> None:
    """Drop the entries of ``cache`` not hit within ``IDLE_SECONDS`` of ``now``. Under the caller's lock."""
    for key in [k for k, v in cache.items() if now - _hit(v) > IDLE_SECONDS]:
        del cache[key]


def _load(path: Path, parse):
    """``parse(json)`` of a file, re-read only when its mtime or size changes (or its entry expired idle,
    ``IDLE_SECONDS``). Returns (value, error): error is 'source_missing' or 'source_failed'."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None, 'source_missing'
    except OSError:
        return None, 'source_failed'
    key, stamp = str(path), (st.st_mtime_ns, st.st_size)
    with _FILES_LOCK:
        now = _clock()
        _expire(_FILES, now)
        hit = _FILES.get(key)
        if hit and hit[0] == stamp:
            _FILES[key] = (hit[0], hit[1], now)
            return hit[1], None
    try:
        value = parse(json.loads(path.read_text()))
    except (OSError, ValueError, TypeError, AttributeError):
        return None, 'source_failed'
    with _FILES_LOCK:
        now = _clock()
        _expire(_FILES, now)
        if len(_FILES) > 64:
            _FILES.clear()
        _FILES[key] = (stamp, value, now)
    return value, None


def journal(path: Path) -> tuple[dict, dict]:
    """(journal, source) of the lab/live state file: ``sleeves``, ``killed``, ``ai_ideas`` and the ``runs`` (at most
    200, as the trader keeps them), without the runs' signal inputs."""
    def parse(doc):
        runs = [{k: r.get(k) for k in ('id', 'at', 'session', 'executed', 'status')}
                | {'orders': [{k: o.get(k) for k in ('client_order_id', 'symbol', 'side', 'note')}
                              for o in r.get('orders') or [] if isinstance(o, dict)]}
                for r in (doc.get('runs') or [])[-200:] if isinstance(r, dict)]
        fb = doc.get('fill_book') if isinstance(doc.get('fill_book'), dict) else {}
        fills = {'settled': {x['order']: {k: x.get(k) for k in ('status', 'filled', 'price', 'fee', 'fee_basis')}
                             for x in (fb.get('settled') or [])[-200:] if isinstance(x, dict) and isinstance(x.get('order'), str)},
                 'pending': {cid: {'submitted_at': x.get('submitted_at'), 'split': x.get('split')}
                             for cid, x in (fb.get('pending') or {}).items() if isinstance(x, dict)}}
        box = doc.get('decision_trace') if isinstance(doc.get('decision_trace'), dict) else {}
        trace_failed = {}  # {client_order_id: {stage, at}}: the trace write/build failures the trader kept (amendment 4)
        for f in (box.get('failures') or [])[-20:]:
            if isinstance(f, dict):
                for cid in (f.get('orders') or [])[:50]:
                    if isinstance(cid, str):
                        trace_failed[cid] = {'stage': f.get('stage'), 'at': f.get('at')}
        return {'sleeves': doc.get('sleeves') or {}, 'killed': doc.get('killed') or {}, 'ai_ideas': doc.get('ai_ideas'),
                'runs': runs, 'fills': fills, 'trace_failed': trace_failed}
    value, error = _load(path, parse)
    if error:
        return {}, source('missing' if error == 'source_missing' else 'failed', None,
                          'not_read_yet' if error == 'source_missing' else 'source_failed')
    try:
        at = iso(path.stat().st_mtime)
    except OSError:
        at = None
    return value, source('ok', at)


def _find_desk_db(p: Path) -> Path | None:
    """Find desk.sqlite for a path: in p.parent, p.parent.parent (e.g. analyst/),
    LAB_LIVE_DIR, or RESULTS_DIR / 'desk.sqlite' when path is inside RESULTS_DIR."""
    cand = p.parent / 'desk.sqlite'
    if cand.is_file():
        return cand
    cand2 = p.parent.parent / 'desk.sqlite'
    if cand2.is_file():
        return cand2
    live_dir = os.environ.get('LAB_LIVE_DIR')
    if live_dir:
        cand3 = Path(live_dir) / 'desk.sqlite'
        if cand3.is_file():
            return cand3
    try:
        p.resolve().relative_to(RESULTS_DIR.resolve())
        cand4 = RESULTS_DIR / 'desk.sqlite'
        if cand4.is_file():
            return cand4
    except (ValueError, RuntimeError):
        pass
    return None


def _stream_for_path(p: Path, db_path: Path | None) -> str:
    """Compute stream name for a path: e.g. 'valuations.jsonl' -> 'valuations',
    'analyst/history.jsonl' -> 'analyst/history', 'decision_trace.1.jsonl' -> 'decision_trace'."""
    if db_path is not None:
        try:
            rel = p.resolve().relative_to(db_path.parent.resolve())
            s = rel.as_posix()
        except (ValueError, RuntimeError):
            s = p.name
    else:
        s = p.name
    if s.endswith('.jsonl'):
        s = s[:-6]
    s = re.sub(r'\.\d+$', '', s)
    return s


def _read_desk_db_stream(db_path: Path, stream: str, max_lines: int) -> list[str]:
    """Read up to max_lines newest rows for stream from desk.sqlite, returned oldest-first."""
    if not db_path.is_file():
        return []
    uri = db_path.resolve().as_uri() + '?mode=ro'
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5)
    except (sqlite3.OperationalError, sqlite3.DatabaseError, OSError):
        return []
    try:
        cur = con.execute(
            "SELECT body FROM records WHERE stream = ? ORDER BY id DESC LIMIT ?",
            (stream, max_lines)
        )
        rows = [r[0] for r in cur.fetchall()]
        rows.reverse()
        return rows
    except (sqlite3.OperationalError, sqlite3.DatabaseError):
        return []
    finally:
        con.close()


def _load_lines(paths: list[Path] | Path, parse=None, max_lines: int = 400):
    """``parse([record, ...])`` of JSON-lines files and/or desk.sqlite records read in order,
    re-read only when files or desk.sqlite change.
    Returns (value, error): 'source_missing' when none exists, 'source_failed' when a read fails."""
    if isinstance(parse, int):
        max_lines = parse
        parse = None
    if parse is None:
        parse = lambda rows: rows
    if isinstance(paths, (str, Path)):
        paths = [Path(paths)]
    else:
        paths = [Path(p) for p in paths]

    stamps = []
    has_source = False
    for p in paths:
        file_stamp = (0, 0)
        file_exists = False
        try:
            st = p.stat()
            file_stamp = (st.st_mtime_ns, st.st_size)
            file_exists = True
        except FileNotFoundError:
            pass
        except OSError:
            return None, 'source_failed'

        db_path = _find_desk_db(p)
        db_stamp = (0, 0)
        wal_stamp = (0, 0)
        if db_path and db_path.is_file():
            try:
                dst = db_path.stat()
                db_stamp = (dst.st_mtime_ns, dst.st_size)
                wal = db_path.with_name(db_path.name + '-wal')
                if wal.is_file():
                    wst = wal.stat()
                    wal_stamp = (wst.st_mtime_ns, wst.st_size)
            except OSError:
                pass

        if file_exists or db_stamp != (0, 0):
            has_source = True
        stamps.append((str(p), file_stamp, str(db_path or ''), db_stamp, wal_stamp))

    if not has_source:
        return None, 'source_missing'

    key, stamp = '|'.join(str(p) for p in paths) + f'|max={max_lines}', tuple(stamps)
    with _FILES_LOCK:
        now = _clock()
        _expire(_FILES, now)
        hit = _FILES.get(key)
        if hit and hit[0] == stamp:
            _FILES[key] = (hit[0], hit[1], now)
            return hit[1], None

    rows = []
    any_file_existed = False
    any_db_records = False
    try:
        for p in paths:
            file_raw_lines = []
            if p.is_file():
                any_file_existed = True
                try:
                    text = p.read_text(encoding='utf-8', errors='replace')
                    file_raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
                    if max_lines and len(file_raw_lines) > max_lines:
                        file_raw_lines = file_raw_lines[-max_lines:]
                except OSError:
                    return None, 'source_failed'

            db_path = _find_desk_db(p)
            db_raw_rows = []
            if db_path and db_path.is_file():
                stream = _stream_for_path(p, db_path)
                db_raw_rows = _read_desk_db_stream(db_path, stream, max_lines)
                if db_raw_rows:
                    any_db_records = True

            # Merge: DB rows (oldest first) overlaid with flat file lines (deduplicating raw JSON lines)
            seen = set(db_raw_rows)
            merged_raw = list(db_raw_rows)
            for line in file_raw_lines:
                if line not in seen:
                    seen.add(line)
                    merged_raw.append(line)

            if max_lines and len(merged_raw) > max_lines:
                merged_raw = merged_raw[-max_lines:]

            for raw_line in merged_raw:
                try:
                    r = json.loads(raw_line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)

        if not any_file_existed and not any_db_records:
            return None, 'source_missing'

        value = parse(rows)
    except (OSError, TypeError, AttributeError, ValueError):
        return None, 'source_failed'

    with _FILES_LOCK:
        now = _clock()
        _expire(_FILES, now)
        if len(_FILES) > 64:
            _FILES.clear()
        _FILES[key] = (stamp, value, now)
    return value, None


MAX_TRACES = 20000  # records indexed from the decision trace (its files are bounded by rotation too)
# The release that shipped the decision trace to production (#175 in release #179). An order sent before it has no
# trace because none existed (``not_recorded``); only a later one can have aged out of the trace (``aged_out``).
TRACE_SHIPPED = '2026-09-26T17:40:16+00:00'

_TAIL_CACHE: dict = {}
_TAIL_LOCK = threading.Lock()
_TAIL_PROBE = 256  # bytes fingerprinted regardless of file size: enough to tell two files' contents apart


def _identity(f, st) -> tuple:
    """A cheap fingerprint of an open file's identity: device+inode from its ``os.fstat`` result ``st`` (a rotation
    that renames the file away and starts a fresh one gets a new inode) and a hash of its first ``_TAIL_PROBE``
    bytes (an in-place rewrite that truncates and rewrites the same inode with a different start: #185, Astra's P1
    on the tail cache). Reads a bounded prefix of the same descriptor only (#190), so checking this costs nothing
    like a full reparse would. Covers append and rename writers; a rewrite in place that keeps the first
    ``_TAIL_PROBE`` bytes is not detected (``lab.trading.decision_trace`` only appends and renames)."""
    f.seek(0)
    return (st.st_dev, st.st_ino, hashlib.sha1(f.read(_TAIL_PROBE)).hexdigest())


def _tail_traces(path: Path) -> tuple[dict, str | None]:
    """{trace_id: record} of one decision-trace file's own rows (schema 1, ``lab.trading.decision_trace.fold``ed), read
    incrementally: only the bytes appended since the last call (cached by this path's identity, mtime and size) are
    parsed and folded onto the cached index, so a 16 MB file is never re-read whole just because it grew (#177).

    A cached offset is trusted only when the file's identity (``_identity``) still matches: a rotation (renamed
    away, a fresh file started) or a replacement that changes the file's start — by a same-size or a larger file
    alike — is reparsed from the start instead of seeking into unrelated bytes (#185: seeking on size alone dropped
    new decisions, kept stale ones, and could double their attempts against the rotated file's own copy). The
    file is opened once and its size, identity and bytes all come from that one descriptor, up to the size
    ``fstat`` gave, so a rotation or append racing the call cannot mix two files into one answer (#190). A
    trailing line with no ``\\n`` yet is left for the next call. Returns (by_id, error): error is
    'source_missing' or 'source_failed'."""
    from lab.trading import decision_trace as dt
    key = str(path)
    try:
        f = open(path, 'rb')
    except FileNotFoundError:
        with _TAIL_LOCK:
            _TAIL_CACHE.pop(key, None)
        return {}, 'source_missing'
    except OSError:
        return {}, 'source_failed'
    with f:
        try:
            st = os.fstat(f.fileno())
            stamp = (st.st_mtime_ns, st.st_size)
            identity = _identity(f, st)
            with _TAIL_LOCK:
                _expire(_TAIL_CACHE, _clock())
                cached = _TAIL_CACHE.get(key)
                if cached:
                    cached['hit'] = _clock()
            if cached and cached['identity'] == identity and cached['stamp'] == stamp:
                return cached['by_id'], None
            reuse = bool(cached) and cached['identity'] == identity and stamp[1] >= cached['stamp'][1]  # appended to
            offset = cached['offset'] if reuse else 0
            by_id = dict(cached['by_id']) if reuse else {}
            f.seek(offset)
            chunk = f.read(max(0, st.st_size - offset))
        except OSError:
            return {}, 'source_failed'
    parts = chunk.split(b'\n')
    complete, tail = parts[:-1], parts[-1]
    for raw in complete:
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get('schema') == dt.SCHEMA and isinstance(r.get('trace_id'), str):
            by_id[r['trace_id']] = dt.fold(by_id.pop(r['trace_id'], None), r)
    with _TAIL_LOCK:
        now = _clock()
        _expire(_TAIL_CACHE, now)
        if len(_TAIL_CACHE) > 16:
            _TAIL_CACHE.clear()
        _TAIL_CACHE[key] = {'identity': identity, 'stamp': stamp, 'offset': offset + len(chunk) - len(tail), 'by_id': by_id,
                            'hit': now}
    return by_id, None


def traces(state_dir: Path) -> tuple[dict, dict]:
    """({'by_id': {trace_id: record}, 'by_order': {client_order_id: [trace_id]}}, source) of the decision trace
    (``lab.trading.decision_trace``: the rotated file, then the current one; the last record per id; schema 1 only).

    Loaded lazily by callers, only for ``kind=order``/``kind=decision`` evidence (#177): a market or sleeve lookup
    never touches it. The rotated file rarely changes and is cached whole (``_load_lines``); the current file is
    tailed incrementally (``_tail_traces``) so a repeated call after a trader write re-reads only what it appended,
    not the whole file."""
    from lab.trading import decision_trace as dt
    state_dir = Path(state_dir)
    rotated, rot_error = _load_lines([state_dir / dt.ROTATED], dt.merge)
    file_by_id, file_error = _tail_traces(state_dir / dt.FILE)
    if rot_error == 'source_failed' or file_error == 'source_failed':
        return {'by_id': {}, 'by_order': {}, 'oldest': None, 'dropped': False}, source('failed', None, 'source_failed')
    if (rot_error == 'source_missing') and (file_error == 'source_missing'):
        return {'by_id': {}, 'by_order': {}, 'oldest': None, 'dropped': False}, source('missing', None, 'no_trace')
    combined = dict(rotated or {})
    for tid, r in file_by_id.items():
        combined[tid] = dt.fold(combined.pop(tid, None), r)
    by_id = dict(list(combined.items())[-MAX_TRACES:])
    # Records can have been dropped only once the file has rotated (a second rotation drops the older file) or the
    # index is cut at MAX_TRACES; ``oldest`` is the earliest decision still indexed (``aged_out``).
    dropped = rot_error is None or len(combined) > MAX_TRACES
    times = [t for t in (_when(r.get('first_decided_at') or r.get('decided_at')) for r in by_id.values()) if t]
    by_order: dict = {}
    for tid, r in by_id.items():
        for cid in r.get('orders') or []:
            if isinstance(cid, str):
                by_order.setdefault(cid, []).append(tid)
    last = list(by_id.values())[-1:] if by_id else []
    return ({'by_id': by_id, 'by_order': by_order, 'oldest': min(times).isoformat() if times else None, 'dropped': dropped},
            source('ok', last[0].get('decided_at') if last else None))


def _when(v) -> datetime | None:
    """An ISO timestamp as an aware datetime (naive ones read as UTC), or None when it does not parse."""
    if not _stamp(v):
        return None
    t = datetime.fromisoformat(v.replace('Z', '+00:00'))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def aged_out(traces: dict, sent_at) -> bool:
    """True when an order sent at ``sent_at`` is older than the oldest indexed decision trace, the trace has dropped
    records, and the order was sent after the trace shipped: its record, if it had one, has rotated out."""
    sent, oldest = _when(sent_at), _when((traces or {}).get('oldest'))
    return bool((traces or {}).get('dropped') and sent and oldest and _when(TRACE_SHIPPED) <= sent < oldest)


def valuations(state_dir: Path) -> tuple[dict, dict]:
    """({sleeve: [valuation, ...] oldest first}, source) of the fill-NAV ledger (``lab.accounting.fill_nav.LEDGER``), the last
    record per id and at most 400 per sleeve, with the fields an outcome needs."""
    def parse(rows):
        by_id = {}
        for r in rows:
            if isinstance(r.get('id'), str) and isinstance(r.get('sleeve'), str):
                by_id.pop(r['id'], None)
                by_id[r['id']] = {k: r.get(k) for k in ('id', 'at', 'sleeve', 'session', 'status', 'reason', 'fill_nav',
                                                        'model_nav', 'divergence', 'fees')}
        out: dict = {}
        for r in by_id.values():
            out.setdefault(r['sleeve'], []).append(r)
        return {k: sorted(v, key=lambda r: str(r.get('at')))[-400:] for k, v in out.items()}
    value, error = _load_lines([Path(state_dir) / 'valuations.jsonl'], parse)
    if error:
        return {}, source('missing' if error == 'source_missing' else 'failed', None,
                          'not_read_yet' if error == 'source_missing' else 'source_failed')
    return value, source('ok')


def leaderboard(path: Path) -> tuple[dict, dict]:
    """({generated_at, rows: {experiment: row without curves}}, source) of lab/results/leaderboard.json."""
    def parse(doc):
        rows = {}
        for e in doc.get('experiments') or []:
            if isinstance(e, dict) and isinstance(e.get('experiment'), str):
                rows[e['experiment']] = {k: v for k, v in e.items() if k not in ('equity', 'benchmark_equity')}
        return {'generated_at': doc.get('generated_at'), 'rows': rows}
    value, error = _load(path, parse)
    if error:
        return {'rows': {}}, source('missing' if error == 'source_missing' else 'failed', None, error)
    return value, source('ok', value.get('generated_at'))


def result_file(path: Path) -> tuple[dict | None, str | None]:
    """The provenance fields of one lab/results/<name>.json, or (None, error)."""
    def parse(doc):
        h = doc.get('holdout') if isinstance(doc.get('holdout'), dict) else {}
        rev = h.get('evaluated_at_commit') if isinstance(h.get('evaluated_at_commit'), str) and REVISION.fullmatch(h['evaluated_at_commit']) else None
        prev = [{'at': p.get('at'), 'looks': p.get('looks')} for p in doc.get('previous_holdouts') or [] if isinstance(p, dict)]
        return {'holdout_at': h.get('at'), 'looks': h.get('looks'), 'data_version': h.get('data_version', doc.get('data_version')),
                'developed_at': doc.get('developed_at'), 'contaminated': doc.get('contaminated'), 'revision': rev, 'previous': prev[-10:]}
    return _load(path, parse)


# ------------------------------------------------------------------ research: verdicts and their provenance

RESEARCH_FIELDS = (('Verdict', 'verdict'), ('Verdict reasons', 'reasons'), ('Trials', 'trials'), ('Dev DSR', 'dev_dsr'),
                   ('Dev Sharpe', 'dev_sharpe'), ('Holdout Sharpe', 'holdout_sharpe'), ('Holdout t', 'holdout_t'),
                   ('Holdout CAGR', 'holdout_cagr'), ('Holdout max drawdown', 'holdout_max_dd'), ('Holdout start', 'holdout_start'),
                   ('Holdout end', 'holdout_end'), ('Benchmark', 'benchmark'), ('Benchmark Sharpe', 'benchmark_sharpe'))


def research_parts(name: str, row: dict, board_src: dict, results_dir: Path, experiments_dir: Path):
    """(facts, records, provenance) of one leaderboard row and its results file."""
    board_m = meta(board_src, 'lab/results/leaderboard.json', 'production-data', 'simulated',
                   **({'status': 'stale', 'reason': 'result_stale'} if row.get('stale') else {}))
    facts = facts_of([(label, row.get(k)) for label, k in RESEARCH_FIELDS], board_m)
    stem = row.get('study') if row.get('kind') in ('kalshi_study', 'crypto_study') and isinstance(row.get('study'), str) else name
    stem = stem if IDS['verdict'].fullmatch(stem or '') else None
    doc, error = result_file(results_dir / f'{stem}.json') if stem else (None, 'source_missing')
    rel = f'lab/results/{stem}.json'
    if doc:
        m = meta(source('ok', doc.get('holdout_at')), rel, 'production-data', 'observed')
        facts += facts_of([('Holdout evaluated at', doc.get('holdout_at')), ('Holdout looks', doc.get('looks')),
                           ('Data version', doc.get('data_version')), ('Developed at', doc.get('developed_at')),
                           ('Previous holdouts', len(doc['previous']) or None)], m)
    elif error == 'source_failed':
        facts.append(gap('Results file', source('failed', None, 'source_failed'), rel, 'production-data', 'observed'))
    revision = (doc or {}).get('revision')
    provenance = ({'status': 'pinned', 'revision': revision, 'source': rel} if revision else
                  {'status': 'unpinned', 'revision': None, 'source': rel if doc else None, 'reason': REASONS['unpinned']})
    pin = {'pinned': bool(revision), 'revision': revision}
    records = []
    if (experiments_dir / f'{name}.toml').is_file():
        records.append(record('experiment_spec', name, None, blob(revision, f'lab/experiments/{name}.toml'), **pin))
    if doc:
        records.append(record('result_file', stem, doc.get('holdout_at'), blob(revision, rel), **pin))
        records += [record('previous_holdout', f'{stem}:{i + 1}', p.get('at')) for i, p in enumerate(doc['previous'])]
    return facts, records, provenance


def verdict(name: str, *, board: dict, board_src: dict, results_dir: Path, experiments_dir: Path, sleeves=()) -> dict:
    page = route('research', name)
    if board_src['status'] in ('failed', 'missing'):
        status = 'failed' if board_src['status'] == 'failed' else 'missing'
        return answer('verdict', name, status, reason=board_src['reason'], src=board_src, page_route=page,
                      searched=['lab/results/leaderboard.json'])
    row = board['rows'].get(name)
    if row is None:
        return answer('verdict', name, 'missing' if board['rows'] else 'empty', reason='unknown_id' if board['rows'] else 'no_rows',
                      searched=['lab/results/leaderboard.json'], page_route=page)
    facts, records, provenance = research_parts(name, row, board_src, results_dir, experiments_dir)
    at = next((f['value'] for f in facts if f['label'] == 'Holdout evaluated at'), None)
    claim = f"{name}: {row.get('verdict') or 'no verdict'}" + (f', holdout evaluated {str(at)[:10]}' if at else '')
    links = [related('sleeve', name, f'{name} sleeve', 'alpha') if name in sleeves else None]
    return answer('verdict', name, 'stale' if row.get('stale') else _top([board_src]), claim=claim, facts=facts,
                  records=records, links=links, page_route=page, provenance=provenance)


# ------------------------------------------------------------------ positions

def _crypto_coin(symbol: str, asset_class) -> str | None:
    s = symbol.replace('/', '')
    return s[:-3] if asset_class == 'crypto' and s.endswith('USD') and len(s) > 3 else None


def _order_links(orders, symbol: str, n=5):
    mine = [o for o in orders or [] if isinstance(o, dict) and o.get('ref') and str(o.get('symbol') or '').replace('/', '') == symbol.replace('/', '')]
    mine = mine[:n]
    records = [record('order', o['ref'], o.get('submitted_at')) for o in mine]
    links = [related('order', o['ref'], f"{o.get('side')} {_fmt(o.get('qty') or o.get('notional'))} {symbol} · {o.get('status')}",
                     'execution', 'alpaca') for o in mine]  # an order's home: its venue's execution panel
    return records, links


def _alpaca_position(p: dict, src: dict, orders, experiments, coins) -> tuple:
    broker = meta(src, 'Alpaca paper account', 'paper', 'broker-confirmed')
    model = meta(src, 'journal: sleeve targets', 'paper', 'modelled')
    rules = meta(src, 'journal: stops and theses', 'paper', 'observed')
    symbol = p['symbol']
    owners = [o for o in p.get('owners') or [] if isinstance(o, str)]
    facts = (facts_of([('Quantity', p.get('qty')), ('Side', p.get('side')), ('Average entry', p.get('avg_entry_price')),
                       ('Mark', p.get('current_price')), ('Market value', p.get('market_value')), ('Cost basis', p.get('cost_basis')),
                       ('Open P&L', p.get('unrealized_pl')), ('Open P&L today', p.get('unrealized_intraday_pl'))], broker)
             + facts_of([('Owners', owners), ('Target', p.get('target')), ('Review', p.get('review'))], model)
             + facts_of([('Stop', p.get('sl')), ('Exit rule', p.get('exit_rule')), ('Thesis', p.get('thesis'))], rules))
    claim = f"{_fmt(p.get('qty'))} {symbol} held {p.get('side') or ''} in the Alpaca paper account".replace('  ', ' ') + (
        f"; owners: {', '.join(owners)}" if owners else '')
    links = []
    for o in owners:
        if o not in ('unassigned', 'probe'):
            links.append(related('sleeve', o, o, 'alpha'))
            if o in experiments:
                links.append(related('verdict', o, f'{o} research verdict', 'research'))
    records, order_links = _order_links(orders, symbol)
    coin = _crypto_coin(symbol, p.get('asset_class'))
    links += order_links + ([related('market', coin, f'{coin} across venues', 'markets')] if coin in coins else [])
    return facts, claim, records, links


def _kalshi_position(p: dict, src: dict) -> tuple:
    """The demo account's contracts, side and average price are the broker's. The mark is the production market's mid
    (``kalshi_trader.account_view``: the demo book is too thin to price), so it is observed, and value and open P&L are
    calculated from it, so they are modelled. Every figure stays ``env: demo`` (Astra on #164)."""
    broker = meta(src, 'Kalshi demo account', 'demo', 'broker-confirmed')
    quote = meta(src, 'Kalshi production market mid', 'demo', 'observed')
    model = meta(src, 'desk calculation from the production mid', 'demo', 'modelled')
    facts = (facts_of([('Contracts', p.get('contracts')), ('Side', p.get('side')), ('Average price', p.get('avg_price'))], broker)
             + facts_of([('Mark', p.get('mark'))], quote) + facts_of([('Value', p.get('value')), ('Open P&L', p.get('pnl'))], model))
    claim = f"{_fmt(p.get('contracts'))} {p.get('side') or ''} contracts of {p.get('ticker')} in the Kalshi demo account".replace('  ', ' ')
    return facts, claim, [], []


def position(symbol: str, *, alpaca: dict, kalshi: dict, experiments=(), coins=()) -> dict:
    """``alpaca``/``kalshi``: {src, positions, orders?}. The first account holding ``symbol`` answers. When it is held
    nowhere, a failed source makes the answer failed (it may be held there), then not-read-yet, empty and unknown."""
    page = route('desk', symbol)
    accounts = (('Alpaca paper account', alpaca, 'symbol', _alpaca_position), ('Kalshi demo account', kalshi, 'ticker', _kalshi_position))
    for _, acct, key, _build in accounts:
        if acct['src']['status'] in ('failed', 'missing'):
            continue
        row = next((p for p in acct.get('positions') or [] if isinstance(p, dict) and p.get(key) == symbol), None)
        if row is None:
            continue
        if _build is _alpaca_position:
            facts, claim, records, links = _build(row, acct['src'], alpaca.get('orders'), experiments, coins)
        else:
            facts, claim, records, links = _build(row, acct['src'])
        return answer('position', symbol, _top([acct['src']]), claim=claim, facts=facts, records=records, links=links, page_route=page)
    return _not_found('position', symbol, [(name, acct['src'], acct.get('positions')) for name, acct, _, _ in accounts], page)


def _not_found(kind: str, ident: str, searched: list[tuple], page: str | None) -> dict:
    """The answer when no source holds ``ident``: failed if any source failed, missing if none was read yet, empty
    when every source read holds no rows of this kind, else missing (unknown id)."""
    names = [name for name, _, _ in searched]
    failed = next((src for _, src, _ in searched if src['status'] == 'failed'), None)
    if failed:
        return answer(kind, ident, 'failed', reason='source_failed', src=failed, searched=names, page_route=page)
    read = [(src, rows) for _, src, rows in searched if src['status'] in ('ok', 'stale')]
    if not read:
        reason = next((src['reason'] for _, src, _ in searched if src.get('reason')), 'not_read_yet')
        return answer(kind, ident, 'missing', reason=reason, searched=names, page_route=page)
    if not any(rows for _, rows in read):
        return answer(kind, ident, 'empty', reason='no_rows', searched=names, page_route=page)
    return answer(kind, ident, 'missing', reason='unknown_id', searched=names, page_route=page)


# ------------------------------------------------------------------ sleeves

AI_SLEEVE = 'ai-ideas'


SLEEVE_MAX_AGE_DAYS = 4  # a sleeve's NAV is marked each session it trades: four days spans a weekend and a holiday


def sleeve_source(updated, journal_src: dict, now: datetime) -> dict:
    """A sleeve record's state from its own ``updated`` time: stale without one or when it is older than
    ``SLEEVE_MAX_AGE_DAYS``; ``as_of`` is that time, never the journal file's."""
    at = _stamp(updated)
    age = _age(at, now) if at else None
    if age is None:
        return source('stale', None, 'no_timestamp')
    if age > SLEEVE_MAX_AGE_DAYS * 86400:
        return source('stale', at, 'record_stale')
    return source(journal_src['status'], at, journal_src.get('reason'))


def sleeve(name: str, *, journal_doc: dict, journal_src: dict, specs: dict, board: dict, board_src: dict, positions=(),
           results_dir: Path, experiments_dir: Path, now: datetime | None = None) -> dict:
    """One sleeve of the strategy account: its configuration (``live.passing``: tier, allocation, cap, kill), its forward
    model NAV and kill from the journal, the AI book for ``ai-ideas``, and its research verdict."""
    page = route('alpha', name)
    sleeves, killed = journal_doc.get('sleeves') or {}, journal_doc.get('killed') or {}
    known = name in specs or name in sleeves or name in killed or (name == AI_SLEEVE and journal_doc.get('ai_ideas'))
    if not known:
        if journal_src['status'] in ('failed', 'missing') and not specs:
            return _not_found('sleeve', name, [('journal', journal_src, None)], page)
        return answer('sleeve', name, 'missing', reason='not_a_sleeve', searched=['live sleeve list', 'journal'], page_route=page)
    spec, s, k = specs.get(name) or {}, sleeves.get(name) or {}, killed.get(name)
    config = meta(source('ok'), 'lab/live.py: sleeve list, caps and kills', 'paper', 'observed')
    cap = spec.get('cap') if isinstance(spec.get('cap'), dict) else {}
    tier, allocation = spec.get('tier') or s.get('tier'), spec.get('allocation')
    facts = facts_of([('Tier', tier), ('Allocation', allocation), ('Allocation cap', cap.get('max')), ('Cap decided', cap.get('decided')),
                      ('Cap reason', cap.get('reason')), ('Kill drawdown', spec.get('kill'))], config)
    record_src = journal_src
    if journal_src['status'] in ('ok', 'stale'):
        nav, peak = _num(s.get('nav')), _num(s.get('peak'))
        if s:  # the sleeve's own update time decides, not the journal file's (Astra on #164)
            record_src = sleeve_source(s.get('updated'), journal_src, now or datetime.now(timezone.utc))
        model = meta(record_src, 'journal: forward model NAV (targets marked on closes, before fees)', 'paper', 'modelled',
                     as_of=s.get('updated'))
        facts += facts_of([('Forward model NAV', nav), ('Peak model NAV', peak),
                           ('Drawdown from peak', round(nav / peak - 1, 6) if nav and peak else None),
                           ('Capital', s.get('capital')), ('Last update', s.get('updated'))], model)
        if isinstance(k, dict):
            facts += facts_of([('Killed at', k.get('at')), ('Drawdown at kill', k.get('drawdown'))],
                              meta(journal_src, 'journal: kills', 'paper', 'observed', as_of=k.get('at')))
        book = journal_doc.get('ai_ideas') if name == AI_SLEEVE else None
        if isinstance(book, dict):
            closed = [c for c in book.get('closed') or [] if isinstance(c, dict) and c.get('status', 'closed') == 'closed']
            realized = (_num(book.get('realized_before')) or 0) + sum(_num(c.get('pnl')) or 0 for c in closed)
            facts += facts_of([('Open ideas', len(book.get('ideas') or {})), ('Closed ideas', len(closed)),
                               ('Realized P&L (net of stressed costs)', round(realized, 2)), ('Killed', book.get('killed'))],
                              meta(journal_src, 'journal: AI ideas book (fill-priced)', 'paper', 'modelled'))
    else:
        facts.append(gap('Forward model NAV', journal_src, 'journal', 'paper', 'modelled'))
    records, provenance, links = [], None, []
    row = board.get('rows', {}).get(name)
    if row:
        research, records, provenance = research_parts(name, row, board_src, results_dir, experiments_dir)
        facts += [f for f in research if f['label'] in ('Verdict', 'Holdout Sharpe', 'Holdout t', 'Dev DSR', 'Holdout evaluated at')]
        links.append(related('verdict', name, f'{name} research verdict', 'research'))
    links += [related('position', p.get('symbol'), p.get('symbol'), 'desk') for p in positions
              if isinstance(p, dict) and name in (p.get('owners') or [])][:8]
    claim = (f"{name}: {tier} sleeve" + (f" at {allocation:.1%} of the strategy account" if _num(allocation) is not None else '')
             + (f"; killed {str(k.get('at') or '')[:10]}" if isinstance(k, dict) else '')) if tier else f'{name}: sleeve of the strategy account'
    status = 'failed' if journal_src['status'] == 'failed' else _top([record_src] if record_src['status'] != 'missing' else [])
    return answer('sleeve', name, status, claim=claim, facts=facts, records=records, links=links, page_route=page,
                  reason='source_failed' if status == 'failed' else None, src=journal_src, provenance=provenance)


# ------------------------------------------------------------------ orders

RUN_OF = re.compile(r'lab-(\d{4}-\d{2}-\d{2}-[a-z]+)-.+')


def _order_trace(ref: str, traces: dict, journal_doc: dict) -> tuple[list[dict], dict | None]:
    """(the decision trace records that sent order ``ref``, at most MAX_LIST; else the trader's own marker of a trace it
    failed to build or write for it, or None)."""
    decisions = [traces['by_id'][t] for t in (traces.get('by_order') or {}).get(ref, []) if t in traces['by_id']][:MAX_LIST]
    return decisions, None if decisions else (journal_doc.get('trace_failed') or {}).get(ref)


def _trace_state(decisions, failed, gone: bool, traces: dict, trace_src) -> dict:
    """An order's ``trace``: recorded (with its decisions), missing (the trader's build/write failure, with its time),
    failed (the trace file unreadable), aged_out (older than the oldest record kept) or not_recorded."""
    return ({'status': 'recorded', 'decisions': [d.get('trace_id') for d in decisions]} if decisions else
            {'status': 'missing', 'reason': REASONS['trace_write_failed' if failed.get('stage') == 'write' else 'trace_build_failed'],
             'failed_at': _stamp(failed.get('at'))} if failed else
            {'status': 'failed', 'reason': REASONS['source_failed']} if (trace_src or {}).get('status') == 'failed' else
            {'status': 'aged_out', 'reason': REASONS['aged_out'], 'oldest_trace': traces.get('oldest')} if gone else
            {'status': 'not_recorded', 'reason': REASONS['not_recorded']})


def order(ref: str, *, account_src: dict, orders, journal_doc: dict, journal_src: dict, traces=None, trace_src=None) -> dict:
    """One Alpaca strategy-account order among the account job's latest 100: the broker's record, the journal's
    session run and note when the order came from one, and the decision trace records that sent it (``traces``). An
    order without one keeps the explicit ``Rationale`` gap (``not recorded``): nothing is reconstructed."""
    page = route('execution', 'alpaca')
    o = next((x for x in orders or [] if isinstance(x, dict) and x.get('ref') == ref), None) if account_src['status'] in ('ok', 'stale') else None
    if o is None:
        return _not_found('order', ref, [("Alpaca paper account: latest 100 orders", account_src, orders)], page)
    broker = meta(account_src, 'Alpaca paper account: orders', 'paper', 'broker-confirmed')
    facts = facts_of([('Symbol', o.get('symbol')), ('Side', o.get('side')), ('Quantity', o.get('qty')), ('Notional', o.get('notional')),
                      ('Type', o.get('type')), ('Time in force', o.get('time_in_force')), ('Status', o.get('status')),
                      ('Submitted at', o.get('submitted_at')), ('Filled at', o.get('filled_at')), ('Filled quantity', o.get('filled_qty')),
                      ('Filled average price', o.get('filled_avg_price')), ('Origin', o.get('tag')),
                      ('Position intent', o.get('position_intent'))], broker)
    records, note = [record('order', ref, o.get('submitted_at'))], None
    m = RUN_OF.fullmatch(ref)
    if m and journal_src['status'] in ('ok', 'stale'):
        run = next((r for r in journal_doc.get('runs') or [] if r.get('id') == m.group(1)), None)
        if run:
            jm = meta(journal_src, 'journal: session runs', 'paper', 'observed', as_of=run.get('at'))
            facts += facts_of([('Session run', run.get('id')), ('Session', run.get('session')), ('Session run at', run.get('at'))], jm)
            records.append(record('session_run', run.get('id'), run.get('at')))
            note = next((x.get('note') for x in run.get('orders') or [] if x.get('client_order_id') == ref and x.get('note')), None)
            if note:
                facts.append(fact('Order note', note, jm))
    elif m:
        facts.append(gap('Session run', journal_src, 'journal: session runs', 'paper', 'observed'))
    decisions, failed = [], None
    # ``read_failed`` (the trace file itself unreadable) and ``not_recorded`` (a working trace with no record for
    # this order: sent before the trace shipped, or by a path it does not cover) are different facts about
    # different things and must stay distinct here, not only in ``trace`` below (#177, Astra on #177's thread):
    # before, a failed read fell through to the final gate too (its own ``decisions``/``failed`` locals never set),
    # so it carried both a failed ``Decision trace`` fact and a stale historical ``Rationale: not recorded`` one.
    read_failed = traces is not None and (trace_src or {}).get('status') == 'failed'
    if read_failed:
        facts.append(gap('Decision trace', trace_src, 'decision trace', 'paper', 'modelled'))
    elif traces is not None:
        decisions, failed = _order_trace(ref, traces, journal_doc)
        for d in decisions:
            dm = meta(source('ok', d.get('decided_at')), 'decision trace: lab/live.py', 'paper', 'modelled', as_of=d.get('decided_at'))
            dd = d.get('decision') or {}
            facts.append(fact(f"Decision: {d.get('sleeve')}", f"{dd.get('reason_code')}: target {_fmt(dd.get('target_qty'))} "
                              f"{dd.get('unit')} from {_fmt(dd.get('prior_qty'))} ({d.get('status')})", dm))
            records.append(record('decision', d.get('trace_id'), d.get('decided_at')))
        if failed:  # the trader tried and failed: missing evidence with its time, never "not recorded"
            stage = 'trace_write_failed' if failed.get('stage') == 'write' else 'trace_build_failed'
            facts.append(gap('Decision trace', source('missing', None, stage, failed_at=_stamp(failed.get('at'))), 'decision trace',
                             'paper', 'modelled'))
    gone = not decisions and not failed and not read_failed and traces is not None and aged_out(traces, o.get('submitted_at'))
    if not note and not decisions and not failed and not read_failed:
        facts.append(gap('Rationale', source('missing'), 'decision trace', 'paper', 'observed', status='missing',
                         reason='aged_out' if gone else 'not_recorded'))
    symbol = str(o.get('symbol') or '')
    filled = _num(o.get('filled_qty'))
    claim = (f"{o.get('side')} {_fmt(o.get('qty')) if o.get('qty') is not None else '$' + _fmt(o.get('notional'))} {symbol}: {o.get('status')}"
             + (f", {_fmt(filled)} filled at {_fmt(o.get('filled_avg_price'))}" if filled else ''))
    pos = symbol.replace('/', '')
    links = [related('position', pos, pos, 'desk')] if valid_id('position', pos) else []
    links += [related('decision', d.get('trace_id'), f"{d.get('sleeve')}: {(d.get('decision') or {}).get('reason_code')}",
                      'execution', 'alpaca') for d in decisions]
    extra = {}
    if traces is not None:
        extra['trace'] = _trace_state(decisions, failed, gone, traces, trace_src)
    return answer('order', ref, _top([account_src]), claim=claim, facts=facts, records=records, links=links, page_route=page, **extra)


# ------------------------------------------------------------------ decisions (lab.trading.decision_trace)

TRACE_KEYS = ('schema', 'trace_id', 'decided_at', 'first_decided_at', 'attempts', 'code_commit', 'config', 'session', 'run_id',
              'sleeve', 'status', 'decision', 'account', 'inputs', 'constraints', 'orders', 'submissions')


def _plain(v, depth=0):
    """A bounded JSON copy of a trace record: strings bounded, numbers finite, lists at most MAX_FACTS long."""
    if isinstance(v, dict) and depth < 4:
        return {str(k)[:40]: _plain(x, depth + 1) for k, x in list(v.items())[:MAX_FACTS]}
    if isinstance(v, (list, tuple)) and depth < 4:
        return [_plain(x, depth + 1) for x in list(v)[:MAX_FACTS * 2]]
    return _value(v) if not isinstance(v, (list, tuple, dict)) else None


def _fill_of(cid: str, fills: dict, orders, journal_src: dict, account_src: dict) -> tuple[dict, dict]:
    """(fill, meta) of one order: the fill ledger's settlement (lab.accounting.fill_nav), else its pending entry, else the broker's
    order row from the account job, else a gap. Fills are broker-confirmed; nothing is estimated."""
    settled = (fills.get('settled') or {}).get(cid)
    if settled:
        return ({'client_order_id': cid, 'status': settled.get('status'), 'filled_qty': _num(settled.get('filled')),
                 'avg_price': _num(settled.get('price')), 'fee_usd': _num(settled.get('fee')), 'fee_basis': _value(settled.get('fee_basis')),
                 'source': 'fill ledger'},
                meta(journal_src, 'journal: fill ledger (lab.fill_nav settlements)', 'paper', 'broker-confirmed'))
    ref = order_ref(cid)
    row = next((o for o in orders or [] if isinstance(o, dict) and o.get('ref') == ref), None) if account_src['status'] in ('ok', 'stale') else None
    if row:
        return ({'client_order_id': cid, 'status': row.get('status'), 'filled_qty': _num(row.get('filled_qty')),
                 'avg_price': _num(row.get('filled_avg_price')), 'fee_usd': None, 'fee_basis': None, 'source': 'account orders'},
                meta(account_src, 'Alpaca paper account: orders', 'paper', 'broker-confirmed', as_of=row.get('filled_at') or row.get('submitted_at')))
    if cid in (fills.get('pending') or {}):
        return ({'client_order_id': cid, 'status': 'pending', 'filled_qty': None, 'avg_price': None, 'fee_usd': None, 'fee_basis': None,
                 'source': 'fill ledger'},
                meta(journal_src, 'journal: fill ledger (pending)', 'paper', 'broker-confirmed', status='missing', reason='fill_pending'))
    return ({'client_order_id': cid, 'status': None, 'filled_qty': None, 'avg_price': None, 'fee_usd': None, 'fee_basis': None, 'source': None},
            meta(source('missing'), 'fill ledger and account orders', 'paper', 'broker-confirmed', status='missing', reason='fill_not_found'))


def decision(trace: str, *, traces: dict, trace_src: dict, journal_doc: dict, journal_src: dict, account_src: dict, orders,
             valuations=None, valuations_src=None) -> dict:
    """One decision trace record (``lab.trading.decision_trace``, schema 1): what was decided, its inputs and constraints, the
    orders that carried it, their fills joined by client_order_id from the fill ledger or the account's orders, and the
    sleeve's first valuation after it (the outcome), each with its own basis. The record itself is served as ``trace``."""
    page = route('execution', 'alpaca')
    if trace_src['status'] in ('failed', 'missing'):
        return answer('decision', trace, trace_src['status'], reason=trace_src['reason'], src=trace_src, page_route=page,
                      searched=['decision trace'])
    r = (traces.get('by_id') or {}).get(trace)
    if r is None:
        return answer('decision', trace, 'missing' if traces.get('by_id') else 'empty',
                      reason='unknown_id' if traces.get('by_id') else 'no_rows', searched=['decision trace'], page_route=page)
    at, d = r.get('decided_at'), r.get('decision') if isinstance(r.get('decision'), dict) else {}
    rec_src = source('ok', _stamp(at))
    model = meta(rec_src, 'decision trace: lab/live.py (targets)', 'paper', 'modelled')
    obs = meta(rec_src, 'decision trace: lab/live.py (rules applied)', 'paper', 'observed')
    from lab.trading.decision_trace import REASON_CODES
    facts = facts_of([('Sleeve', r.get('sleeve')), ('Symbol', d.get('symbol')), ('Unit', d.get('unit')),
                      ('Target quantity', d.get('target_qty')), ('Target weight of sleeve capital', d.get('target_weight')),
                      ('Prior quantity', d.get('prior_qty')), ('Change', d.get('delta')), ('Reason code', d.get('reason_code')),
                      ('Reason', REASON_CODES.get(d.get('reason_code'))), ('Status', r.get('status'))], model)
    run_facts = facts_of([('Session', r.get('session')), ('Session run', r.get('run_id')), ('Decided at', at),
                       ('Attempts', r.get('attempts')), ('Code commit', r.get('code_commit')),
                       ('Configuration hash', (r.get('config') or {}).get('hash') if isinstance(r.get('config'), dict) else None)], obs)
    inputs = []  # served last: when the facts are bounded (MAX_FACTS) the full list stays in ``trace``
    for i in (r.get('inputs') or [])[:MAX_FACTS]:
        if isinstance(i, dict):
            label = f"Input: {i.get('name')}" + (f" ({i.get('unit')})" if i.get('unit') else '')
            inputs.append(fact(label, i.get('value'), meta(source('ok' if _stamp(i.get('as_of')) else 'stale', _stamp(i.get('as_of')),
                                                                 None if _stamp(i.get('as_of')) else 'no_timestamp'),
                                                          f"{i.get('source')}", 'paper', 'observed')))
    for c in (r.get('constraints') or [])[:MAX_FACTS]:
        if isinstance(c, dict):
            v = c.get('value')
            text = f"{c.get('effect')}" + (f" (value {_fmt(v)}" + (f", limit {_fmt(c.get('limit'))}" if c.get('limit') is not None else '') + ')'
                                            if v is not None and not isinstance(v, (list, dict)) else '')
            facts.append(fact(f"Constraint: {c.get('rule')}", text, obs))
    records = [record('decision', trace, at)]
    if isinstance(r.get('run_id'), str):
        records.append(record('session_run', r['run_id'], at))
    fills, links = [], []
    for cid in [c for c in r.get('orders') or [] if isinstance(c, str)][:MAX_LIST]:
        f, fm = _fill_of(cid, journal_doc.get('fills') or {}, orders, journal_src, account_src)
        fills.append(f | {'meta': fm})
        ref = order_ref(cid)
        records.append(record('order', ref, at))
        facts.append(fact(f'Fill: {ref}', None if f['filled_qty'] is None else f"{f['status']}: {_fmt(f['filled_qty'])} at {_fmt(f['avg_price'])}", fm))
        links.append(related('order', ref, f"order {ref}", 'execution', 'alpaca'))
    outcome = None
    sleeve_name = r.get('sleeve')
    if sleeve_name and sleeve_name != 'account':
        rows = (valuations or {}).get(sleeve_name) or []
        nxt = next((v for v in rows if str(v.get('at') or '') > str(at or '')), None)
        vsrc = valuations_src or source('missing', None, 'not_read_yet')
        if nxt:
            om = meta(source('ok', _stamp(nxt.get('at'))), 'valuations.jsonl (lab.fill_nav)', 'paper', 'modelled')
            outcome = {'valuation_id': _text(nxt.get('id')), 'at': _stamp(nxt.get('at')), 'status': _value(nxt.get('status')),
                       'fill_nav': _num(nxt.get('fill_nav')), 'model_nav': _num(nxt.get('model_nav')),
                       'divergence': _num(nxt.get('divergence')), 'meta': om}
            records.append(record('valuation', nxt.get('id'), nxt.get('at')))
            facts += facts_of([('Outcome: next valuation', nxt.get('id')), ('Outcome: fill NAV', nxt.get('fill_nav')),
                               ('Outcome: model NAV', nxt.get('model_nav')), ('Outcome: valuation status', nxt.get('status'))], om)
        else:
            reason = 'source_failed' if vsrc['status'] == 'failed' else 'outcome_pending'
            outcome = {'valuation_id': None, 'status': None, 'meta': meta(vsrc, 'valuations.jsonl (lab.fill_nav)', 'paper', 'modelled',
                                                                          status='failed' if vsrc['status'] == 'failed' else 'missing', reason=reason)}
            facts.append(gap('Outcome: next valuation', vsrc, 'valuations.jsonl (lab.fill_nav)', 'paper', 'modelled',
                             status=outcome['meta']['status'], reason=reason))
        links.append(related('sleeve', sleeve_name, sleeve_name, 'alpha'))
    else:
        outcome = {'valuation_id': None, 'status': None, 'meta': meta(source('missing'), 'valuations.jsonl (lab.fill_nav)', 'paper',
                                                                      'modelled', status='missing', reason='not_a_sleeve_decision')}
    sym = str(d.get('symbol') or '').replace('/', '')
    if sym and valid_id('position', sym):
        links.append(related('position', sym, sym, 'desk'))
    claim = (f"{sleeve_name}: {d.get('reason_code')}" + (f" {d.get('symbol')}" if d.get('symbol') else '')
             + (f", target {_fmt(d.get('target_qty'))} {d.get('unit')} from {_fmt(d.get('prior_qty'))}" if d.get('target_qty') is not None else '')
             + f" ({r.get('status')}, {str(at or '')[:16]})")
    facts += run_facts + inputs
    return answer('decision', trace, 'ok', claim=claim, facts=facts, records=records, links=links, page_route=page,
                  trace={k: _plain(r.get(k)) for k in TRACE_KEYS if k in r}, fills=fills, outcome=outcome)


# ------------------------------------------------------------------ markets

def market(coin: str, *, src: dict, snap: dict | None, coins=(), positions=()) -> dict:
    """One coin of the cross-venue snapshot the marketdata job keeps (mainnet public data, never fetched here):
    the spot index, the spreads across venues and every venue's mid, each with its own staleness or failure."""
    page = route('markets', coin)
    if snap is None:
        return _not_found('market', coin, [('cross-venue snapshot (marketdata job)', src, list(coins))], page)
    stale = bool(snap.get('stale'))
    top = source('stale' if stale else src['status'] if src['status'] == 'stale' else 'ok', snap.get('at'),
                 'source_stale' if stale or src['status'] == 'stale' else None)
    base = meta(top, 'cross-venue snapshot: mainnet public data', 'production-data', 'observed')
    facts = facts_of([('Spot index', snap.get('index')), ('USDT/USD', snap.get('usdt_usd')),
                      ('Spot range across venues (bp)', snap.get('spot_range_bp')),
                      ('Funding range, 8 h (bp)', snap.get('funding_range_8h_bp'))], base)
    quoted = 0
    for r in (snap.get('rows') or [])[:MAX_LIST]:
        if not isinstance(r, dict):
            continue
        label = f"{r.get('venue')} {r.get('kind') or ''} mid".replace('  ', ' ')
        if r.get('error'):
            facts.append(fact(label, None, meta(top, f"{r.get('venue')} (mainnet public)", 'production-data', 'observed',
                                                status='failed', reason='venue_error')))
            continue
        quoted += 1
        rm = meta(top, f"{r.get('venue')} (mainnet public)", 'production-data', 'observed',
                  **({'status': 'stale', 'reason': 'source_stale'} if r.get('stale') else {}))
        facts.append(fact(label, r.get('mid'), rm))
    claim = f"{coin} spot index {_fmt(snap.get('index'))} across {quoted} venue quotes" if snap.get('index') is not None else None
    links = [related('position', p.get('symbol'), p.get('symbol'), 'desk') for p in positions
             if isinstance(p, dict) and _crypto_coin(str(p.get('symbol') or ''), p.get('asset_class')) == coin]
    return answer('market', coin, top['status'], claim=claim, facts=facts, records=[record('marketdata_snapshot', coin, snap.get('at'))],
                  links=links, page_route=page)


# ------------------------------------------------------------------ scored vetoes and retros (lab.analyst.vetoes, lab.analyst.retros; C22)

VETO_ROUTE = ('alpha', 'ai-ideas')  # the AI-ideas sleeve's home: a veto is an idea that sleeve did not take


def veto_state(state_dir: Path) -> tuple[dict, dict]:
    """(``lab.analyst.vetoes.index`` of the veto record and its scores, source). Bounded by the files' own size; re-read only
    when one changes."""
    from lab.analyst import vetoes as vt
    value, error = _load_lines([Path(state_dir) / vt.FILE, Path(state_dir) / vt.SCORES], vt.index)
    if error == 'source_missing':
        return {'started': None, 'vetoes': {}, 'scores': {}}, source('missing', None, 'no_veto_record')
    if error:
        return {'started': None, 'vetoes': {}, 'scores': {}}, source('failed', None, 'source_failed')
    last = max((r.get('recorded_at') or '' for r in value['vetoes'].values()), default='') or value.get('started')
    return value, source('ok', _stamp(last))


def retro_state(state_dir: Path) -> tuple[list[dict], dict]:
    """([retro, ...] in file order, the first line per id; source)."""
    from lab.analyst import retros as rt

    def parse(rows):
        out: dict = {}
        for r in rows:
            if r.get('schema') == rt.SCHEMA and isinstance(r.get('retro_id'), str):
                out.setdefault(r['retro_id'], r)
        return list(out.values())
    value, error = _load_lines([Path(state_dir) / rt.FILE], parse)
    if error == 'source_missing':
        return [], source('missing', None, 'no_retro')
    if error:
        return [], source('failed', None, 'source_failed')
    return value, source('ok', _stamp(value[-1].get('created_at')) if value else None)


def _or_na(v) -> str:
    return 'n/a' if v is None else str(v)


def _stat_facts(prefix: str, st: dict, m: dict, clustered: bool = False) -> list[dict]:
    """The per-idea (descriptive, iid) figures under their old labels; with ``clustered``, then the date-clustered,
    overlap-aware ones (#249): the counts that bound them and the mean's interval, the one to infer from (the full
    block, hit rate included, is in ``summary``; the facts stay within MAX_FACTS)."""
    ci = st.get('hit_rate_ci95') or [None, None]
    rci = st.get('mean_return_ci95') or [None, None]
    cl = st.get('clustered') if isinstance(st.get('clustered'), dict) and clustered else {}
    crci = cl.get('mean_return_ci95') or [None, None]
    return facts_of([(f'{prefix}: scored (N)', st.get('n')), (f'{prefix}: would have lost', st.get('lost')),
                     (f'{prefix}: hit rate', st.get('hit_rate')), (f'{prefix}: hit rate 95% low', ci[0]),
                     (f'{prefix}: hit rate 95% high', ci[1]), (f'{prefix}: mean net return %', st.get('mean_return_pct')),
                     (f'{prefix}: mean return 95% low %', rci[0]), (f'{prefix}: mean return 95% high %', rci[1]),
                     (f'{prefix}: intervals above', (st.get('inference') or 'descriptive_iid') if cl else None),
                     (f'{prefix}: decision dates', cl.get('n_dates')),
                     (f'{prefix}: non-overlapping windows', cl.get('non_overlapping_windows')),
                     (f'{prefix}: clustered status', cl.get('status') if cl.get('status') != 'ok' else None),
                     (f'{prefix}: per-date mean %', cl.get('mean_return_pct')),
                     (f'{prefix}: clustered 95% low %', crci[0]), (f'{prefix}: clustered 95% high %', crci[1])], m)


def veto(ident: str, *, state: dict, src: dict, now: datetime | None = None) -> dict:
    """``id=summary``: the veto record's aggregates (hit rate with N and its Wilson interval, mean hypothetical net
    return with its interval, per reason); ``id=<veto_id>``: one veto, what was known when it was decided and its
    score. Every score is ``modelled`` and ``hypothetical``: it is never a P&L."""
    from lab.analyst import vetoes as vt
    page = route(*VETO_ROUTE)
    searched = ['vetoes.jsonl', 'veto_scores.jsonl']
    if src['status'] in ('failed', 'missing'):
        return answer('veto', ident, src['status'], reason=src['reason'], src=src, page_route=page, searched=searched)
    since = state.get('started')
    not_recorded = gap('Vetoes before recording began', source('missing', None, 'veto_not_recorded'), 'veto record',
                       'paper', 'observed', status='missing', reason='veto_not_recorded')
    if since:
        not_recorded['label'] = _text(f'Vetoes before {since}')[:60]
    hyp = meta(src, 'lab.vetoes: daily closes, stressed costs', 'production-data', 'modelled', hypothetical=True)
    if ident == 'summary':
        if not state['vetoes']:
            return answer('veto', ident, 'empty', reason='no_rows', searched=searched, page_route=page, recorded_since=since)
        sm = vt.summary(state, now)
        obs = meta(src, 'lab.vetoes: veto record', 'paper', 'observed')
        facts = facts_of([('Recorded since', since), ('Vetoes recorded', sm['recorded']), ('Scored', sm['scored']),
                          ('Pending (awaiting supported closes)', sm['pending']), ('Unscorable (no reference)', sm['unscorable']),
                          ('Taken later (not vetoes)', sm['taken_later']), ('Horizon (sessions)', sm['horizon_sessions'])], obs)
        facts += _stat_facts('Analyst vetoes', sm['analyst'], hyp, clustered=True) + _stat_facts('Rule skips', sm['rules'], hyp)
        facts.append(not_recorded)
        recent = sorted(state['vetoes'].values(), key=lambda r: str(r.get('decided_at')))[-MAX_RECORDS:][::-1]
        records = [record('veto', r.get('veto_id'), r.get('decided_at')) for r in recent]
        links = [related('sleeve', 'ai-ideas', 'AI-ideas sleeve', 'alpha')] + [
            related('veto', r.get('veto_id'), f"{r.get('side')} {r.get('symbol')} · {r.get('reason_code')}", *VETO_ROUTE)
            for r in recent[:MAX_RELATED - 1]]
        a = sm['analyst']
        claim = (f"{a['n']} analyst vetoes scored: {a['lost']} would have lost net of costs"
                 + (f" (hit rate {a['hit_rate']:.0%}, per-idea 95% {a['hit_rate_ci95'][0]:.0%}-{a['hit_rate_ci95'][1]:.0%}, descriptive;"
                    f" {_or_na(a['clustered'].get('n_dates'))} effective sessions,"
                    f" {_or_na(a['clustered'].get('non_overlapping_windows'))} non-overlapping windows)"
                    if a['n'] else '')
                 + '; hypothetical, not P&L')
        return answer('veto', ident, 'ok', claim=claim, facts=facts, records=records, links=links, page_route=page,
                      summary=_plain(sm), recorded_since=since, hypothetical=True)
    r = state['vetoes'].get(ident)
    if r is None:
        return answer('veto', ident, 'missing', reason='unknown_id', searched=searched, page_route=page, recorded_since=since)
    at = r.get('decided_at')
    obs = meta(source('ok', _stamp(at)), 'lab.vetoes: veto record (lab/live.py, AI-ideas sleeve)', 'paper', 'observed')
    facts = facts_of([('Idea id', r.get('idea_id')), ('Symbol', r.get('symbol')), ('Side', r.get('side')),
                      ('Reason code', r.get('reason_code')), ('Decided by', r.get('decided_by')), ('Reason', r.get('reason')),
                      ('Decided at', at), ('Post at', r.get('post_at')), ('Recorded at', r.get('recorded_at')),
                      ('Stop %', r.get('stop_pct')), ('Target %', r.get('target_pct')), ('Idea horizon (days)', r.get('idea_horizon_days')),
                      ('Conviction', r.get('conviction')), ('Scoring horizon (sessions)', r.get('horizon_sessions')),
                      ('Code commit', r.get('code_commit'))], obs)
    ref = r.get('reference') if isinstance(r.get('reference'), dict) else {}
    ref_as_of = _stamp(ref.get('as_of'))
    ref_src = source('ok', ref_as_of) if ref_as_of else source('stale', None, 'no_timestamp')
    if ref.get('price') is not None:
        facts.append(fact('Reference price', ref.get('price'), meta(ref_src, ref.get('source') or 'snapshot', 'production-data', 'observed')))
    else:
        facts.append(gap('Reference price', ref_src, 'snapshot', 'production-data', 'observed', status='missing', reason='no_reference'))
    cm = r.get('cost_model') if isinstance(r.get('cost_model'), dict) else {}
    facts += facts_of([('Cost per side (bp, stressed)', cm.get('per_side_bps')), ('Borrow, annual (short)', cm.get('borrow_annual'))], obs)
    sc = state['scores'].get(ident)
    status = (sc or {}).get('status') or 'pending'
    provenance = vt.score_provenance(r, sc)
    legacy = provenance['status'] == 'legacy'
    window_open = status == 'pending' and vt.in_rule_window(r, now or datetime.now(timezone.utc))  # #260
    opens = vt.rule_window_closes(r)
    if status == 'scored':
        sm = meta(source('ok', _stamp(sc.get('scored_at'))), 'lab.vetoes: daily closes, stressed costs', 'production-data', 'modelled',
                  hypothetical=True)
        ex = sc.get('exit') if isinstance(sc.get('exit'), dict) else {}
        facts += facts_of([('Hypothetical exit', ex.get('reason')), ('Hypothetical exit date', ex.get('date')),
                           ('Hypothetical exit price', ex.get('price')), ('Sessions held', ex.get('sessions')),
                           ('Hypothetical gross return %', sc.get('gross_return_pct')), ('Hypothetical costs %', sc.get('costs_pct')),
                           ('Hypothetical net return %', sc.get('return_pct')), ('Would have lost', sc.get('would_have_lost')),
                           ('Scored at', sc.get('scored_at')), ('Exit bar completed at', ex.get('closed_at')),
                           ('Scorer version', sc.get('scorer_version') or ('legacy: unverified clock, excluded'
                                                                           if legacy else provenance['carried_from'])),
                           ('Score provenance', provenance['status']), ('Carried from', provenance['carried_from'])], sm)
        outcome = (f"hypothetical {sc.get('return_pct'):+.2f}% net, {ex.get('reason')} after {ex.get('sessions')} sessions"
                   if _num(sc.get('return_pct')) is not None else 'scored') + (
                       ' (legacy score, excluded)' if legacy else ' (carried: clock-equivalent)' if provenance['status'] == 'carried' else '')
    else:
        reason = {'pending': 'rule_window_open' if window_open else 'score_pending', 'unscorable': 'no_reference',
                  'taken_later': 'taken_later'}[status]
        facts.append(gap('Hypothetical net return %', source('missing', None, reason), 'lab.vetoes: daily closes, stressed costs',
                         'production-data', 'modelled', status='missing', reason=reason))
        outcome = {'pending': 'score pending: awaiting completed supported closes or the rule window',
                   'unscorable': 'not scored (no reference)', 'taken_later': 'taken later, not a veto'}[status]
    records = [record('veto', ident, at)] + ([record('veto_score', ident, sc.get('scored_at'))] if sc else [])
    links = [related('sleeve', 'ai-ideas', 'AI-ideas sleeve', 'alpha'), related('veto', 'summary', 'veto record', *VETO_ROUTE)]
    sym = str(r.get('symbol') or '')
    claim = f"{r.get('side')} {sym} not taken ({r.get('reason_code')}, {str(at or '')[:10]}): {outcome}; hypothetical, not P&L"
    return answer('veto', ident, 'ok', claim=claim, facts=facts, records=records, links=links, page_route=page,
                  veto=_plain({k: v for k, v in r.items()}), score=_plain(sc) if sc else None, score_status=status,
                  score_legacy=legacy, scorer_version=(sc or {}).get('scorer_version'),
                  score_provenance=_plain(provenance), carried_from=provenance['carried_from'],
                  scoring_opens_at=opens.isoformat(timespec='seconds') if opens and window_open else None, hypothetical=True)


RETRO_KEYS = ('schema', 'retro_id', 'subject', 'period', 'observation', 'sample', 'statistics', 'comparison', 'proposal', 'gate',
              'expected_improvement', 'verdict', 'evidence', 'evidence_total', 'min_n', 'min_windows', 'inference', 'created_at',
              'code_commit', 'basis')


def retro(ident: str, *, retros: list, src: dict) -> dict:
    """``id=latest`` or ``id=<retro_id>``: one structured retro as recorded (``lab.analyst.retros``), its verdict, sample and
    the evidence it links to. A retro records a proposal; it never changes a rule."""
    page = route(*VETO_ROUTE)
    searched = ['retros.jsonl']
    if src['status'] in ('failed', 'missing'):
        return answer('retro', ident, src['status'], reason=src['reason'], src=src, page_route=page, searched=searched)
    if not retros:
        return answer('retro', ident, 'empty', reason='no_rows', searched=searched, page_route=page)
    r = retros[-1] if ident == 'latest' else next((x for x in retros if x.get('retro_id') == ident), None)
    if r is None:
        return answer('retro', ident, 'missing', reason='unknown_id', searched=searched, page_route=page)
    m = meta(source('ok', _stamp(r.get('created_at'))), 'lab.retros: retros.jsonl (from recorded vetoes and fills)', 'paper', 'modelled',
             hypothetical=True)
    sample = r.get('sample') if isinstance(r.get('sample'), dict) else {}
    window = sample.get('window') if isinstance(sample.get('window'), dict) else {}
    imp = r.get('expected_improvement') if isinstance(r.get('expected_improvement'), dict) else {}
    comp = r.get('comparison') if isinstance(r.get('comparison'), dict) else {}
    # #260: taken ideas at fills, vetoed ideas close to close. A retro from before the label compared the same two.
    measured = ('different: fills vs close to close, not used for the verdict'
                if comp and comp.get('measurement', 'different') == 'different' else comp.get('measurement'))
    facts = facts_of([('Subject', r.get('subject')), ('Period', r.get('period')), ('Verdict', r.get('verdict')),
                      ('Observation', r.get('observation')), ('Sample (N scored)', sample.get('n')), ('Window start', window.get('start')),
                      ('Window end', window.get('end')), ('Minimum N for a verdict', r.get('min_n')),
                      ('Decision dates', sample.get('n_dates')),
                      ('Non-overlapping 5-session windows', sample.get('non_overlapping_windows', sample.get('n_independent_windows'))),
                      ('Minimum windows for a verdict', r.get('min_windows')),
                      # a retro written before #249 read the per-idea interval: descriptive, as recorded (never rewritten)
                      ('Verdict interval', r.get('inference') or 'descriptive_iid'), ('Proposal', r.get('proposal')),
                      ('Gate', r.get('gate')), ('Taken vs vetoed measurement', measured),
                      ('Legacy scores excluded', sample.get('legacy_excluded') or None),
                      ('Current-clock scores', sample.get('current')), ('Clock-equivalent scores carried', sample.get('carried')),
                      ('Expected improvement % per vetoed idea', imp.get('saved_per_vetoed_idea_pct')),
                      ('Created at', r.get('created_at')), ('Code commit', r.get('code_commit'))], m)
    if not imp:
        facts.append(fact('Expected improvement % per vetoed idea', None, meta(source('missing'), 'lab.retros', 'paper', 'modelled',
                                                                               status='missing', reason='insufficient_sample',
                                                                               hypothetical=True)))
    ev = [e for e in r.get('evidence') or [] if isinstance(e, dict)]
    links = [related('veto', e.get('id'), f"veto {e.get('id')}", *VETO_ROUTE) for e in ev if e.get('kind') == 'veto'][:MAX_RELATED - 1]
    links.append(related('veto', 'summary', 'veto record', *VETO_ROUTE))
    records = [record('retro', r.get('retro_id'), r.get('created_at'))] + [record(e.get('kind'), e.get('id')) for e in ev[:MAX_RECORDS - 1]]
    claim = f"{r.get('subject')} {r.get('period')}: {r.get('verdict')} (N {sample.get('n')})"
    return answer('retro', r.get('retro_id') if ident != 'latest' else ident, 'ok', claim=claim, facts=facts, records=records,
                  links=links, page_route=page, retro=_plain({k: r.get(k) for k in RETRO_KEYS if k in r}), hypothetical=True)
