"""Scored vetoes of the AI-ideas sleeve: what an idea the desk did not take would have done (#122 plan step 3,
SYNC-20260926-C22; contract on #160). Measurement only: nothing here sizes, books or blocks an idea.

A veto is an Alpaca idea from the desk analyst's post that the sleeve (``lab.trading.live.refresh_ai_sleeve``) did not book:
the analyst's own risk check vetoed it (``analyst_veto``), or a rule passed it over (``sleeve_killed``,
``short_refused``, ``size_zero``, ``no_price``, ``price_check``, ``no_history``, ``short_restricted``,
``opposite_side_open``). Kalshi ideas are out of scope (no new Kalshi work, AGENTS.md).

Record, ``schema: 1``, ``type: 'veto'`` (``vetoes.jsonl`` in the live state dir, append-only), written when the sleeve
first reads the post that carries it::

    {schema, type, veto_id, decided_at, post_at, recorded_at, code_commit, idea_id, symbol, side, reason_code,
     decided_by, reason, stop_pct, target_pct, idea_horizon_days, conviction,
     reference: {price, as_of, source}, horizon_sessions, cost_model: {class, per_side_bps, borrow_annual}, basis}

* ``decided_at`` is the analyst's post time for an analyst veto, the sleeve's run time for a rule's; ``recorded_at`` is
  when the sleeve read it. ``reference`` is the last trade of the snapshot the sleeve priced that run from, with the
  trade's own time as ``as_of`` (null when the feed gave none).
* ``veto_id`` is ``vt-<post date>-<10 hex of post time|idea id>``: one veto per idea per post. A rule that passes the
  same idea over again every reconcile adds nothing; the first record is the decision-time one and ``index`` keeps it.
* Lines are queued in ``journal['vetoes']`` and appended by ``lab.trading.live._save`` (guarded, like the decision trace), so a
  dry run (execute off) writes none.
* Recording starts at the first run of this code: a ``{type: 'recording_started', at}`` line marks it, and a post made
  before it is never recorded. Nothing is reconstructed for earlier vetoes: readers say ``not recorded``.

Scores, ``type: 'score'`` (``veto_scores.jsonl``, append-only, written by the service's hourly veto job, never by the
trader), once the horizon has passed::

    {schema, type, veto_id, scored_at, code_commit, status, exit: {reason, date, price, sessions},
     gross_return_pct, costs_pct, return_pct, would_have_lost, path_source, basis}

  and ``scorer_version``, ``bar_clock`` and ``exit.closed_at`` (the instant the exit bar completed): crypto keeps
  ``SCORER_VERSION`` / ``CRYPTO_BAR_CLOCK``; NYSE uses ``NYSE_SCORER_VERSION`` / ``NYSE_BAR_CLOCK`` (#436).

* The hypothetical trade enters at the reference price and is marked on the daily closes after it (close-to-close):
  it exits at the first close whose move reaches the idea's ``stop_pct`` against it (``stop``) or its ``target_pct``
  (``target``), else at the ``HORIZON_SESSIONS``-th close (``horizon``). The stop is checked on closes only: an
  intraday touch that recovers by the close does not fire it, and a gap through it exits at that close.
* A close counts only once its bar has completed (``bar_close_time``), after the reference and not after the scoring
  time, so a forming or future bar never scores an outcome. US listings: the shared covered NYSE calendar sets
  16:00 New York or 13:00 on a listed early close. Unknown needed dates stay pending. Crypto (#270): both of
  ``lab.data.loaders``'s sources stamp a daily bar at 00:00:00Z of its UTC date,
  the bar's open (Binance 1d klines: open time, close time 23:59:59.999Z; Alpaca v1beta3 crypto 1Day: ``t``, checked
  on winter and summer dates), and both return today's bar while it forms; ``lab.data.loaders`` indexes them by that UTC date.
  So the crypto bar dated D completes at 00:00Z on D+1, whatever the New York clock or daylight saving says. Crypto
  scores written before ``SCORER_VERSION`` marked the bar at 16:00 New York on D (20:00 or 21:00 UTC, when the bar was
  still forming): they stay as written and read as legacy (``is_legacy``), excluded from every aggregate. Old NYSE
  scores are carried only when recorded metadata proves clock equivalence over a covered interval without early
  closes; this does not validate their supplied paths. Other unverified clocks remain legacy, never rewritten.
* A rule skip (any ``reason_code`` but ``analyst_veto``) is scored only after its post's read window
  (``RULE_WINDOW_HOURS``, the 36 hours ``lab.trading.live.refresh_ai_sleeve`` reads a post for) has closed, since a later run
  may still book it (``taken_later``). Until then it reads pending (#260).
* Costs are the sleeve's own stressed model, recorded with the veto (``lab.trading.live.AI_COST_BPS`` per side on notional,
  plus ``registry.BORROW`` for the days a short is held), the same formula as ``lab.trading.live.ai_idea_pnl``.
* ``status`` is ``scored``, ``taken_later`` (a rule passed the idea over but a later run of the same post booked it: not
  a veto, not scored) or ``unscorable`` (no reference price was recorded). A veto still inside its horizon (or a rule
  skip inside its read window) has no score line; readers call it pending.
* ``basis`` is always ``modelled, hypothetical``. Scores are never added to a P&L, a NAV, the AI book or its kill rule:
  taken ideas keep their fill-priced record (#137).

Aggregates (``stats``, ``summary``; #249): the per-idea intervals (``hit_rate_ci95`` Wilson, ``mean_return_ci95``
normal) are kept at their fields but labelled ``inference: 'descriptive_iid'``: vetoed ideas share dates and overlapping
5-session horizons, so they overstate confidence. ``clustered`` (``date_clustered_hac``) is the inference: ``n_ideas``,
``n_dates``, ``non_overlapping_windows`` (5-session windows on the exchange calendar that share no close; alias
``n_independent_windows``), the per-session means and their HAC intervals, or ``unavailable`` with the reason when
the calendar does not cover the sessions, a contributor's effective session is unknown, the group mixes calendars,
or it holds only legacy scores whose clocks cannot be verified.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA = 1
FILE = 'vetoes.jsonl'
SCORES = 'veto_scores.jsonl'
HORIZON_SESSIONS = 5         # trading sessions after the reference; a constant, never the idea's own horizon
BASIS = 'modelled, hypothetical'
SEEN_KEPT = 200          # ids kept to skip a repeat: a post is read for 36 hours, at most 18 Alpaca ideas each
OUTBOX_MAX = 500
NY = ZoneInfo('America/New_York')
CLOSE = dtime(16, 0)
REFERENCE_SOURCE = 'Alpaca IEX snapshot: latest trade (the one the AI sleeve priced this run from)'
BACKFILL_SOURCE = 'lab.data daily bars: the first close after the post (backfilled: the sleeve never read the post)'
UNRECORDED = 'unrecorded'  # a veto recorded before the record kept the post's model (2026-10-25)
PATH_SOURCE = 'lab.data daily bars: closes after the reference'
# #270: the scorer that marks a crypto bar at its 00:00 UTC completion. Crypto scores without it are legacy.
SCORER_VERSION = 'veto-score-2'
COMPATIBLE_VERSIONS = frozenset({SCORER_VERSION})  # crypto scores the corrected inference may pool
NYSE_SCORER_VERSION = 'veto-score-nyse-1'
NYSE_BAR_CLOCK = {'calendar': 'nyse', 'stamp': 'NYSE session date',
                  'completes_at': 'covered lab.nyse_calendar close: 16:00 ET, or 13:00 ET on listed early closes',
                  'uncovered': 'pending, calendar completion unknown'}
NYSE_CARRIED_FROM = 'unversioned-fixed-16:00-ET'
CRYPTO_BAR_CLOCK = {'calendar': 'utc', 'stamp': "bar open, 00:00:00Z of the bar's UTC date",
                    'completes_at': 'the next 00:00:00Z', 'forming_bar': 'never scored',
                    'sources': 'Binance 1d klines (open time), Alpaca v1beta3 crypto 1Day (t); lab.data indexes by that date'}
RULE_WINDOW_HOURS = 36  # lab.trading.live.refresh_ai_sleeve reads a post while it is at most 36 hours old (analyst.load)
REASON_CODES = {
    'analyst_veto': "the analyst's own risk check vetoed the idea",
    'sleeve_killed': "the AI-ideas sleeve's kill rule has fired: it books no new idea",
    'short_refused': 'the short failed the borrow check, so it was not booked',
    'size_zero': 'the idea sized below one share in the budget the open ideas left',
    'no_price': 'the snapshot had no price for the symbol when the idea was read',
    'price_check': ("the snapshot's price disagreed with its own quote or daily bar, or no fresh quote confirmed it for "
                    'an idea that quotes no price (lab/pretrade.py), so it was held'),
    'no_history': 'the snapshot had no prior-session close for the name (a first-day listing), so it was not booked',
    'short_restricted': ('SEC Rule 201 restricted shorts in the name (down 10% or more from the prior close), or its '
                         'Rule 201 state could not be read'),
    'opposite_side_open': 'an earlier idea on the other side of the name was still live, so it was not booked',
}
STATUSES = ('scored', 'taken_later', 'unscorable')
EXIT_REASONS = ('stop', 'target', 'horizon')


def veto_id(post_at: str, idea_id: str) -> str:
    h = hashlib.sha256(f'{post_at}|{idea_id}'.encode()).hexdigest()[:10]
    return f"vt-{re.sub(r'[^0-9]', '', str(post_at)[:10])[:8] or '00000000'}-{h}"


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _when(stamp) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _stamp(v) -> str | None:
    return v if isinstance(v, str) and _when(v) is not None else None


def cost_model(symbol: str) -> dict:
    """The AI sleeve's stressed costs for ``symbol``, as recorded with a veto."""
    from lab.trading import live
    from lab.research import registry
    kind = live._ai_class(symbol)
    return {'class': kind, 'per_side_bps': live.AI_COST_BPS[kind], 'borrow_annual': registry.BORROW[kind]}


# ------------------------------------------------------------------ decision time (called by lab.trading.live, guarded)

def note(journal: dict, doc: dict, passed: dict, snaps: dict, now: datetime, fetch=None) -> list[dict]:
    """Queue the vetoes of one ``refresh_ai_sleeve`` run. ``doc`` is the analyst's ideas post the sleeve read,
    ``passed`` ``{idea key: reason_code}`` the fresh ideas a rule passed over this run, ``snaps`` the snapshots that
    run priced from. A post made before recording started is skipped. Read-only over the sleeve's own state.

    When the run priced nothing (every Alpaca idea of the post vetoed, none open), ``fetch(symbols)`` (the account's
    snapshot call) prices the new analyst vetoes, once per post: a veto already recorded is never fetched again. A
    failed fetch records the veto without a reference (``unscorable``) rather than retrying later at another price."""
    box = journal.setdefault('vetoes', {})
    at = now.isoformat(timespec='seconds')
    if not box.get('since'):
        box['since'] = at
        _queue(box, [{'schema': SCHEMA, 'type': 'recording_started', 'at': at}])
    post_at = doc.get('at')
    since = _when(box['since'])
    if not _stamp(post_at) or since is None or _when(post_at) < since:
        return []
    items = {i['id']: i for i in doc.get('items') or [] if isinstance(i, dict) and i.get('venue') == 'alpaca'}
    vetoed = [(i, 'analyst_veto') for i in doc.get('vetoed') or [] if isinstance(i, dict) and i.get('venue') == 'alpaca']
    ruled = [(items[k], code) for k, code in passed.items() if k in items and code in REASON_CODES]
    seen = list(box.get('seen') or [])
    new, ids = [], set(seen)
    for idea, code in vetoed + ruled:
        vid = veto_id(post_at, str(idea.get('id')))
        if vid not in ids:
            ids.add(vid)
            new.append((idea, code, vid))
    snaps = dict(snaps or {})
    missing = sorted({i.get('symbol') for i, code, _ in new if code == 'analyst_veto' and i.get('symbol') not in snaps})
    if missing and fetch is not None:
        try:
            snaps.update(fetch(missing) or {})
        except Exception:
            pass
    out = []
    for idea, code, vid in new:
        trade = (snaps.get(idea.get('symbol')) or {}).get('latestTrade') or {}
        price = _num(trade.get('p'))
        check = idea.get('risk_check') if isinstance(idea.get('risk_check'), dict) else {}
        out.append({'schema': SCHEMA, 'type': 'veto', 'veto_id': vid,
                    'decided_at': post_at if code == 'analyst_veto' else at, 'post_at': post_at, 'recorded_at': at,
                    'code_commit': _commit(), 'idea_id': idea.get('id'), 'symbol': idea.get('symbol'), 'side': idea.get('side'),
                    'reason_code': code, 'decided_by': 'analyst' if code == 'analyst_veto' else 'rules',
                    'model': doc.get('model') if code == 'analyst_veto' else None,
                    'reason': str(check.get('reason') or '')[:400] if code == 'analyst_veto' else REASON_CODES[code],
                    'stop_pct': _num(idea.get('stop_pct')), 'target_pct': _num(idea.get('target_pct')),
                    'idea_horizon_days': idea.get('horizon_days'), 'conviction': _num(idea.get('conviction')),
                    'reference': {'price': price if price and price > 0 else None,
                                  'as_of': _stamp(trade.get('t')) if price else None, 'source': REFERENCE_SOURCE},
                    'horizon_sessions': HORIZON_SESSIONS, 'cost_model': cost_model(idea.get('symbol')), 'basis': BASIS})
    if out:
        box['seen'] = (seen + [r['veto_id'] for r in out])[-SEEN_KEPT:]
        _queue(box, out)
    return out


def unread_posts(posts: list[dict], now: datetime) -> list[dict]:
    """The ideas posts the sleeve can no longer read: every post but the newest, and the newest once it is older than
    ``RULE_WINDOW_HOURS``. The sleeve reads only the newest post (``lab.analyst.documents.load``), so a post replaced before
    the next regular-hours run (the 20:30 UTC one, replaced at 07:30 before the open, or Friday's last, expired by
    Monday) never reaches ``note``."""
    ideas = sorted((d for d in posts if d.get('kind') == 'ideas' and _when(d.get('at'))), key=lambda d: d['at'])
    if ideas and now - _when(ideas[-1]['at']) <= timedelta(hours=RULE_WINDOW_HOURS):
        ideas = ideas[:-1]
    return ideas


def backfill(state_dir: Path, posts: list[dict], bars, now: datetime | None = None) -> dict:
    """Record the analyst vetoes of the posts the sleeve never read (``unread_posts``), so a pass counts whichever run
    posted it. Measurement only, like ``note``; the service's hourly veto job calls it and appends to ``FILE``.

    No snapshot was taken at decision time, so the reference is the first daily close after the post (``score`` then
    marks the closes after it): an overnight move the analyst may already have seen is never credited to the veto.
    A post made before recording started, a veto already recorded (by the sleeve or an earlier run) and one whose
    first close has not completed yet are skipped; the next run retries the last. Returns the counts."""
    now = now or datetime.now(timezone.utc)
    state = read(state_dir)
    since = _when(state.get('started'))
    if since is None:
        return {'recorded': 0, 'waiting': 0, 'bars_failed': []}
    rows, waiting, failed, cache = [], 0, [], {}
    for doc in unread_posts(posts, now):
        post_at = doc['at']
        if _when(post_at) < since:
            continue
        for idea in doc.get('vetoed') or []:
            if not isinstance(idea, dict) or idea.get('venue') != 'alpaca' or not idea.get('symbol'):
                continue
            vid = veto_id(post_at, str(idea.get('id')))
            if vid in state['vetoes']:
                continue
            sym = idea['symbol']
            if sym not in cache:
                try:
                    df = bars(sym)
                    cache[sym] = list(zip(df.index, df['close']))
                except Exception as e:
                    cache[sym] = None
                    failed.append(f'{sym}: {type(e).__name__}')
            cal = calendar_of({'symbol': sym})
            first = next(((end, float(v)) for day, v in cache[sym] or []
                          if _num(v) and (end := bar_close_time(cal, day)) is not None and _when(post_at) < end <= now), None)
            if first is None:
                waiting += 1
                continue
            check = idea.get('risk_check') if isinstance(idea.get('risk_check'), dict) else {}
            rows.append({'schema': SCHEMA, 'type': 'veto', 'veto_id': vid, 'decided_at': post_at, 'post_at': post_at,
                         'recorded_at': now.isoformat(timespec='seconds'), 'code_commit': _commit(),
                         'idea_id': idea.get('id'), 'symbol': sym, 'side': idea.get('side'),
                         'reason_code': 'analyst_veto', 'decided_by': 'analyst', 'model': doc.get('model'),
                         'reason': str(check.get('reason') or '')[:400],
                         'stop_pct': _num(idea.get('stop_pct')), 'target_pct': _num(idea.get('target_pct')),
                         'idea_horizon_days': idea.get('horizon_days'), 'conviction': _num(idea.get('conviction')),
                         'reference': {'price': first[1], 'as_of': first[0].astimezone(timezone.utc).isoformat(timespec='seconds'),
                                       'source': BACKFILL_SOURCE},
                         'horizon_sessions': HORIZON_SESSIONS, 'cost_model': cost_model(sym), 'basis': BASIS})
            state['vetoes'][vid] = rows[-1]
    if rows:
        _append(Path(state_dir) / FILE, rows)
    return {'recorded': len(rows), 'waiting': waiting, 'bars_failed': failed[:10]}


def _commit() -> str:
    from lab.trading.decision_trace import code_commit
    return code_commit()


def _queue(box: dict, rows: list[dict]) -> None:
    rows = (box.get('outbox') or []) + rows
    if len(rows) > OUTBOX_MAX:
        box['dropped'] = int(box.get('dropped') or 0) + len(rows) - OUTBOX_MAX
        rows = rows[-OUTBOX_MAX:]
    box['outbox'] = rows


def _append(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ''.join(json.dumps(r, default=str, separators=(',', ':')) + '\n' for r in rows)
    size = path.stat().st_size if path.exists() else 0
    with open(path, 'a+b') as f:
        if size:  # a crash mid-line must not glue the next record onto a broken one
            f.seek(size - 1)
            if f.read(1) != b'\n':
                f.write(b'\n')
        f.write(lines.encode())


def flush(journal: dict, state_dir: Path) -> int:
    """Append the queued records (``lab.trading.live._save``, before ``state.json``). Raises on a failure and keeps the
    queue; the caller catches it."""
    box = journal.get('vetoes') or {}
    rows = box.get('outbox') or []
    if not rows:
        return 0
    _append(Path(state_dir) / FILE, rows)
    box['outbox'] = []
    return len(rows)


# ------------------------------------------------------------------ reading

def index(rows) -> dict:
    """{started, vetoes: {veto_id: record}, scores: {veto_id: score}} of the rows of both files. The first record and
    the first score per id win (the decision-time one; a repeated line never rewrites it)."""
    started, vetoes, scores = None, {}, {}
    for r in rows:
        if not isinstance(r, dict) or r.get('schema') != SCHEMA:
            continue
        if r.get('type') == 'recording_started' and _stamp(r.get('at')):
            started = started or r['at']
        elif r.get('type') == 'veto' and isinstance(r.get('veto_id'), str):
            vetoes.setdefault(r['veto_id'], r)
        elif r.get('type') == 'score' and isinstance(r.get('veto_id'), str) and r.get('status') in STATUSES:
            scores.setdefault(r['veto_id'], r)
    return {'started': started, 'vetoes': vetoes, 'scores': scores}


def _lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _read_rows(state_dir: Path, filename: str = FILE, stream: str = 'vetoes') -> list[dict]:
    """Read records from desk.sqlite (stream = 'vetoes' ORDER BY id ASC), overlaid with any unimported lines from
    vetoes.jsonl, deduplicating so identical lines in both the file and desk.sqlite are not double-counted while
    preserving order."""
    rows: list[dict] = []
    seen: set[str] = set()

    state_dir = Path(state_dir)
    dir_path = state_dir.parent if (state_dir.is_file() or state_dir.name.endswith('.jsonl')) else state_dir
    file_path = state_dir if (state_dir.is_file() or state_dir.name.endswith('.jsonl')) else dir_path / filename
    db_path = dir_path / 'desk.sqlite'
    if db_path.exists():
        try:
            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                cur = con.execute("SELECT body FROM records WHERE stream = ? ORDER BY id ASC", (stream,))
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

    if file_path.exists():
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


def read_scores(state_dir: Path) -> list[dict]:
    """Read veto_scores records from desk.sqlite (stream = 'veto_scores'), overlaid with veto_scores.jsonl."""
    return _read_rows(Path(state_dir), SCORES, 'veto_scores')


def read(state_dir: Path) -> dict:
    state_dir = Path(state_dir)
    return index(_read_rows(state_dir, FILE, 'vetoes') + _read_rows(state_dir, SCORES, 'veto_scores'))


# ------------------------------------------------------------------ scoring (the service's veto job)

def _close_time(day) -> datetime | None:
    from lab.calendars.nyse import close_time, covers
    d = day.date() if hasattr(day, 'date') else day
    return datetime.combine(d, dtime(*close_time(d)), NY) if covers(d) else None


def bar_close_time(cal: str, day) -> datetime | None:
    """The covered NYSE calendar close, or crypto's next UTC midnight. Unknown NYSE coverage is not a close.
    This changes the clock only: as before, supplied closed-day bars are not independently rejected here."""
    if cal != 'utc':
        return _close_time(day)
    d = day.date() if hasattr(day, 'date') else day
    return datetime.combine(d + timedelta(days=1), dtime(0, 0), timezone.utc)


def _versioned(rec: dict) -> dict:
    """Separate clock identities: crypto's existing v2 output remains unchanged."""
    if calendar_of(rec) == 'utc':
        return {'scorer_version': SCORER_VERSION, 'bar_clock': dict(CRYPTO_BAR_CLOCK)}
    return {'scorer_version': NYSE_SCORER_VERSION, 'bar_clock': dict(NYSE_BAR_CLOCK)}


def score_provenance(rec: dict | None, sc: dict | None) -> dict:
    """Derived clock compatibility, never a rewrite or rescore of a historical row.

    An unversioned NYSE result may be carried only when its recorded interval proves that the old and current
    clocks agree at every supplied bar date. This certifies clock equivalence, not the old path or its prices.
    Unknown versions, incomplete provenance and intervals touching an early close remain excluded.
    """
    rec, sc = rec or {}, sc or {}
    out = {'status': 'pending' if not sc else 'not_scored', 'included': False,
           'scorer_version': sc.get('scorer_version'), 'carried_from': None, 'carry': None, 'reason': None}
    if sc.get('status') != 'scored':
        return out
    if not rec.get('symbol'):
        return {**out, 'status': 'legacy', 'reason': 'score calendar unknown: no recorded symbol'}
    cal = calendar_of(rec)
    version = sc.get('scorer_version')
    if (cal == 'utc' and version in COMPATIBLE_VERSIONS) or (cal == 'nyse' and version == NYSE_SCORER_VERSION):
        return {**out, 'status': 'current', 'included': True}
    if cal == 'utc':
        return {**out, 'status': 'legacy', 'reason': CRYPTO_LEGACY}
    if 'scorer_version' in sc:
        return {**out, 'status': 'legacy', 'reason': NYSE_LEGACY}
    from lab.calendars.nyse import EARLY_CLOSES, covers
    ref = rec.get('reference') if isinstance(rec.get('reference'), dict) else {}
    ex = sc.get('exit') if isinstance(sc.get('exit'), dict) else {}
    # Exactly score's actual timestamp fallback, never decided_at.
    start = _when(ref.get('as_of')) or _when(rec.get('recorded_at'))
    scored_at = _when(sc.get('scored_at'))
    entry, exit_price = _num(ref.get('price')), _num(ex.get('price'))
    sessions, horizon = ex.get('sessions'), rec.get('horizon_sessions', HORIZON_SESSIONS)
    valid = (rec.get('side') in ('long', 'short') and entry is not None and entry > 0
             and exit_price is not None and exit_price > 0 and ex.get('reason') in EXIT_REASONS
             and type(sessions) is int and type(horizon) is int and 0 < sessions <= horizon
             and (ex.get('reason') != 'horizon' or sessions == horizon)
             and rec.get('veto_id') is not None and rec.get('veto_id') == sc.get('veto_id'))
    try:
        end_day = date.fromisoformat(ex.get('date'))
    except (TypeError, ValueError):
        end_day = None
    if valid and start is not None and end_day is not None and scored_at is not None:
        first = start.astimezone(NY).date()
        if first <= end_day and covers(first) and covers(end_day):
            days = (first + timedelta(days=k) for k in range((end_day - first).days + 1))
            if not any(d.isoformat() in EARLY_CLOSES for d in days):
                end = _close_time(end_day)
                if end is not None and start < end <= scored_at and effective_session(rec) is not None:
                    return {**out, 'status': 'carried', 'included': True, 'carried_from': NYSE_CARRIED_FROM,
                            'reason': NYSE_CARRY_REASON,
                            'carry': {'method': 'covered_interval_without_early_closes',
                                      'reference_at': start.isoformat(), 'exit_date': end_day.isoformat(),
                                      'compatible_scorer_version': NYSE_SCORER_VERSION}}
    return {**out, 'status': 'legacy', 'reason': NYSE_LEGACY}


def is_legacy(rec: dict | None, sc: dict | None) -> bool:
    """A scored row whose clock compatibility cannot be established; retained but excluded."""
    return score_provenance(rec, sc)['status'] == 'legacy'


def score(rec: dict, closes, now: datetime) -> dict | None:
    """The score of one veto from ``closes`` ([(bar date, close)] in date order), or None while it is pending
    (fewer than ``HORIZON_SESSIONS`` completed closes after the reference and no stop or target yet). Only bars that
    completed (``bar_close_time`` on the veto's calendar) after the reference and not after ``now`` count, so a bar
    still forming, or one from the future, is never used."""
    ref = rec.get('reference') or {}
    entry = _num(ref.get('price'))
    cal = calendar_of(rec)
    base = {'schema': SCHEMA, 'type': 'score', 'veto_id': rec.get('veto_id'), 'scored_at': now.isoformat(timespec='seconds'),
            'code_commit': _commit(), 'basis': BASIS, **_versioned(rec)}
    if not entry:
        return {**base, 'status': 'unscorable', 'reason': 'no reference price was recorded at decision time'}
    start = _when(ref.get('as_of')) or _when(rec.get('recorded_at'))
    if start is None or (cal == 'nyse' and _close_time(start.astimezone(NY).date()) is None):
        return None
    sign = 1 if rec.get('side') == 'long' else -1
    stop, target = _num(rec.get('stop_pct')), _num(rec.get('target_pct'))
    horizon = int(rec.get('horizon_sessions') or HORIZON_SESSIONS)
    exit_ = None
    n = 0
    for day, value in closes:
        if not _num(value):
            continue
        end = bar_close_time(cal, day)
        if end is None:
            d = day.date() if hasattr(day, 'date') else day
            if d < start.astimezone(NY).date():
                continue  # unrelated historical input before the reference
            if d > now.astimezone(NY).date():
                break  # not yet due; no completed outcome can require this future bar
            return None  # needed completion is unknown; leave pending, without appending a terminal score
        if not start < end <= now:
            continue
        close = float(value)
        n += 1
        move = sign * (close / entry - 1) * 100
        if stop is not None and move <= -stop:
            exit_ = ('stop', day, close, n)
        elif target is not None and move >= target:
            exit_ = ('target', day, close, n)
        elif n == horizon:
            exit_ = ('horizon', day, close, n)
        if exit_:
            break
    if exit_ is None:
        return None
    reason, day, price, n = exit_
    ex = {'reason': reason, 'date': str(getattr(day, 'date', lambda: day)()), 'price': round(price, 4), 'sessions': n}
    ex['closed_at'] = end.isoformat()
    return {**base, 'status': 'scored', 'exit': ex, **hypothetical_return(rec, entry, price, start, end),
            'path_source': PATH_SOURCE}


def hypothetical_return(rec: dict, entry: float, exit_price: float, start: datetime, end: datetime) -> dict:
    """Gross, costs and net return (percent of the entry notional) of the vetoed idea, on the cost model recorded
    with it: both sides at ``per_side_bps`` of their notional, and a short's borrow for the days held."""
    sign = 1 if rec.get('side') == 'long' else -1
    cm = rec.get('cost_model') or {}
    gross = sign * (exit_price / entry - 1)
    costs = (entry + exit_price) * float(cm.get('per_side_bps') or 0) / 1e4 / entry
    if sign < 0:
        costs += float(cm.get('borrow_annual') or 0) * max(0.0, (end - start).total_seconds() / 86400) / 365
    net = gross - costs
    return {'gross_return_pct': round(gross * 100, 3), 'costs_pct': round(costs * 100, 3), 'return_pct': round(net * 100, 3),
            'would_have_lost': net < 0}


def taken_later(rec: dict, book: dict | None) -> bool:
    """A rule passed the idea over, but a later run booked it from the same post (the AI book holds it, open or
    closed, with that post's time)."""
    if rec.get('reason_code') == 'analyst_veto' or not isinstance(book, dict):
        return False
    ideas = [i for i in (book.get('ideas') or {}).values() if isinstance(i, dict)] if isinstance(book.get('ideas'), dict) else []
    ideas += [c for c in book.get('closed') or [] if isinstance(c, dict)]
    return any(i.get('id') == rec.get('idea_id') and i.get('doc_at') == rec.get('post_at') for i in ideas)


def rule_window_closes(rec: dict) -> datetime | None:
    """When a rule skip's post stops being read (``RULE_WINDOW_HOURS`` after the post; the decision time, else the
    record time, when the post time does not parse). None for an analyst veto, or a rule skip with no time at all."""
    if rec.get('reason_code') == 'analyst_veto':
        return None
    t = _when(rec.get('post_at')) or _when(rec.get('decided_at')) or _when(rec.get('recorded_at'))
    return t + timedelta(hours=RULE_WINDOW_HOURS) if t else None


def in_rule_window(rec: dict, now: datetime) -> bool:
    """A rule skip whose post may still be read (and booked) by the sleeve: it is not scored yet (#260). At exactly
    36 hours the post is still read (``analyst.load`` drops it only when older)."""
    if rec.get('reason_code') == 'analyst_veto':
        return False
    closes_at = rule_window_closes(rec)
    return closes_at is None or now <= closes_at


def due(state: dict, now: datetime) -> list[dict]:
    """The recorded vetoes without a score whose horizon may have passed (the reference is at least
    ``HORIZON_SESSIONS`` weekdays old, or a stop or target could already have fired: every unscored one past a day).
    A rule skip is due only once its post's read window has closed (``in_rule_window``)."""
    out = []
    for vid, rec in state['vetoes'].items():
        if vid in state['scores'] or in_rule_window(rec, now):
            continue
        start = _when((rec.get('reference') or {}).get('as_of')) or _when(rec.get('recorded_at'))
        if start is None or now - start >= timedelta(hours=20):
            out.append(rec)
    return out


def score_due(state_dir: Path, book: dict | None, bars, now: datetime | None = None) -> dict:
    """Score every due veto and append the scores (``SCORES``). ``bars(symbol)`` returns daily bars with a ``close``
    column (``lab.data.loaders.bars``); a symbol whose bars fail stays pending and is counted. Returns the counts."""
    now = now or datetime.now(timezone.utc)
    state = read(state_dir)
    rows, pending, failed, cache = [], 0, [], {}
    for rec in due(state, now):
        if taken_later(rec, book):
            rows.append({'schema': SCHEMA, 'type': 'score', 'veto_id': rec['veto_id'], 'scored_at': now.isoformat(timespec='seconds'),
                         'code_commit': _commit(), 'status': 'taken_later', 'basis': BASIS,
                         'reason': 'a later run booked the idea from the same post: not a veto', **_versioned(rec)})
            continue
        sym = rec.get('symbol')
        if sym not in cache:
            try:
                df = bars(sym)
                cache[sym] = list(zip(df.index, df['close']))
            except Exception as e:
                cache[sym] = None
                failed.append(f'{sym}: {type(e).__name__}')
        if cache[sym] is None and (rec.get('reference') or {}).get('price'):
            pending += 1
            continue
        s = score(rec, cache[sym] or [], now)
        if s is None:
            pending += 1
        else:
            rows.append(s)
    if rows:
        _append(Path(state_dir) / SCORES, rows)
    return {'scored': len(rows), 'pending': pending, 'bars_failed': failed[:10], 'at': now.isoformat(timespec='seconds')}


# ------------------------------------------------------------------ aggregates

def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    """The Wilson 95% interval of a proportion k/n; None without a sample."""
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4)]


def mean_ci(xs: list[float], z: float = 1.96) -> dict:
    """Mean with a normal 95% interval (from two values on). Descriptive: it treats every value as an independent
    draw (``DESCRIPTIVE``), which scored vetoes are not; ``clustered`` is the interval to infer from."""
    if not xs:
        return {'mean': None, 'ci95': None}
    m = sum(xs) / len(xs)
    if len(xs) < 2:
        return {'mean': round(m, 3), 'ci95': None}
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    half = z * sd / math.sqrt(len(xs))
    return {'mean': round(m, 3), 'ci95': [round(m - half, 3), round(m + half, 3)]}


# ------------------------------------------------------------------ date-clustered, overlap-aware inference (#249)
#
# Vetoed ideas are not independent draws: ideas that take effect on one session share that session's market move
# (several assets, same-sector names), and two 5-session horizons that start fewer than 5 sessions apart share closes.
# Treating each idea as its own sample (``mean_ci``, ``wilson``) overstates confidence, so those intervals are labelled
# ``DESCRIPTIVE`` and kept for compatibility. ``clustered`` aggregates to one mean per effective session
# (``effective_session``) and takes a Newey-West HAC standard error over those means, with Bartlett weights on the
# sessions between two of them, ``max(0, 1 - apart / HORIZON_SESSIONS)``: on consecutive sessions that is Newey-West
# with lag ``HORIZON_SESSIONS - 1`` (the classic overlapping-returns correction), and it stays correct when sessions
# are skipped. The weight function is a triangle, so the variance is never negative. A ``n/(n-1)`` factor makes it
# equal the usual ``s^2/n`` when no two sessions overlap; the interval uses a Student t with
# ``non_overlapping_windows - 1`` degrees of freedom. Deterministic: no resampling.
#
# Sessions are counted on the calendar ``score`` marks the idea on (Astra's review of #252): the NYSE sessions of the
# repo's holiday list (``lab.calendars.nyse.HOLIDAYS``, the calendar ``lab.desk.regime`` uses) for US listings. Weekdays
# alone are wrong: Fri 2026-01-16 to Fri 2026-01-23 is 4 sessions across MLK Day, not 5. The holiday list covers
# whole years only (``nyse_years``: its first year through ``covered_through()``); an idea that takes effect outside
# them gets ``status: 'unavailable'`` with the reason and no interval or window count, never a weekday guess.
#
# Crypto (#270; Astra on #257 and #266): ``score`` marks a crypto bar at its completion, 00:00 UTC after its date
# (``bar_close_time``, ``CRYPTO_BAR_CLOCK``), so the session a crypto idea takes effect on is the UTC day whose bar is
# forming at the reference, and that bar's close is its first scored close: the scorer and the grouping agree (a BTC
# reference at 22:00 UTC on Jan 16 takes the Jan 16 bar; one at 01:00 UTC on Jan 17 the Jan 17 bar). Every UTC day is
# a session. Only crypto scores from a compatible scorer (``COMPATIBLE_VERSIONS``) enter: earlier ones marked the bar
# at 16:00 New York, before it completed, and are legacy (``is_legacy``): ``stats`` keeps them out of every aggregate,
# counts them in ``legacy`` and ``clustered.legacy_excluded``, and a group of legacy scores alone is ``unavailable``
# (``CRYPTO_LEGACY``). A group that mixes NYSE sessions and UTC days has no common session count: ``clustered`` is
# ``unavailable`` (``MIXED_CALENDARS``) and ``clustered_by_calendar`` holds each calendar's own inference.
#
# Effective session: the hypothetical trade enters at the reference (``score``'s start: ``reference.as_of``, else
# ``recorded_at``). For NYSE, a reference at or after the covered calendar close (including 13:00 early closes), or
# on a weekend or holiday, takes effect on the next session: its first scored close is that session's. For crypto it
# is the reference's UTC date (a reference at exactly 00:00Z takes the bar that opens then: the previous bar completed
# at that instant, and ``score`` counts only closes after the reference).
#
# Non-overlap is not independence: ``non_overlapping_windows`` counts 5-session windows that share no close; ideas in
# two such windows can still be correlated (one regime), which is why it only bounds the degrees of freedom.

DESCRIPTIVE = 'descriptive_iid'
CLUSTERED = 'date_clustered_hac'
CLUSTERED_METHOD = (f'one mean per effective session (NYSE: at/after the covered calendar close, the next session; crypto: the UTC '
                    f'day, {SCORER_VERSION} scores only); Newey-West HAC over those means with Bartlett weights 1 - sessions apart / '
                    f'{HORIZON_SESSIONS} (lag {HORIZON_SESSIONS - 1} on consecutive sessions), n/(n-1) corrected; '
                    f'Student t on non_overlapping_windows - 1 df')
CRYPTO_LEGACY = (f'crypto scores without scorer_version {SCORER_VERSION} marked each bar at the 16:00 New York close, before '
                 'its 00:00 UTC completion: legacy, excluded from inference')
CRYPTO_UNAVAILABLE = CRYPTO_LEGACY  # #266's name, kept
NYSE_LEGACY = ('NYSE score clock unverified: unknown version, incomplete recorded interval, uncovered dates or an '
               'early close in the reference-to-exit interval; legacy, excluded from inference')
NYSE_CARRY_REASON = ('derived clock equivalence on the covered reference-to-exit interval without early closes; '
                     'same supplied path only, not a validation or recomputation of historical prices or outcomes')
SCORE_LEGACY = 'score clock compatibility unverified: legacy scores retained as written, excluded from inference'
MIXED_CALENDARS = ('NYSE-session and UTC-day (crypto) ideas share no session count: no pooled interval; '
                   'see clustered_by_calendar')
EFFECTIVE_RULE = ('the reference time (reference.as_of, else recorded_at); for NYSE, at or after the '
                  'covered calendar close (16:00 ET, 13:00 on listed early closes) or on a closed day it takes effect '
                  'on the next covered session; unknown coverage stays unavailable; for crypto, its UTC date '
                  '(the bar that completes at the next 00:00 UTC)')
# Two-sided 95% Student t critical values by degrees of freedom; above 30, 1.96 + 2.4/df (within 0.003).
_T975 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
         2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)


def t975(df: int) -> float | None:
    if df < 1:
        return None
    return _T975[df - 1] if df <= len(_T975) else round(1.96 + 2.4 / df, 3)


def _holidays() -> frozenset:
    from lab.calendars.nyse import HOLIDAYS
    return HOLIDAYS


def nyse_years() -> tuple[int, ...]:
    """The years whose NYSE closures the calendar lists in full: ``FIRST_YEAR`` through ``covered_through()``."""
    from lab.calendars.nyse import FIRST_YEAR, covered_through
    return tuple(range(FIRST_YEAR, covered_through() + 1))


def _nyse_open(d) -> bool:
    return d.weekday() < 5 and d.isoformat() not in _holidays()


def calendar_of(rec: dict) -> str:
    """``utc`` for a crypto symbol (``lab.data.loaders`` bars it on UTC days), else ``nyse``."""
    sym = str(rec.get('symbol') or '')
    if '/' in sym:
        return 'utc'
    try:
        from lab.data.loaders import CRYPTO
    except Exception:
        return 'nyse'
    return 'utc' if sym in CRYPTO else 'nyse'


def effective_session(rec: dict) -> tuple[str, object] | None:
    """(calendar, session date) a veto's hypothetical trade takes effect on (``EFFECTIVE_RULE``): the date of the first
    bar ``score`` can mark it on. None without a time or a covered NYSE calendar; never guess an unknown close."""
    t = _when((rec.get('reference') or {}).get('as_of')) or _when(rec.get('recorded_at'))
    if t is None:
        return None
    cal = calendar_of(rec)
    if cal == 'utc':
        return cal, t.astimezone(timezone.utc).date()
    local = t.astimezone(NY)
    d = local.date()
    for _ in range(15):  # never more than a few closed days in a row
        close = _close_time(d)
        if close is None:
            return None
        if _nyse_open(d) and t < close:
            return cal, d
        d += timedelta(days=1)
    return None


def session_index(cal: str, d) -> int | None:
    """A session's position on its calendar (the difference of two is the sessions between them), or None when the
    NYSE calendar does not cover the date or the date is not a session."""
    if cal == 'utc':
        return d.toordinal()
    years = nyse_years()
    if not years or not years[0] <= d.year <= years[-1] or not _nyse_open(d):
        return None
    first = datetime(years[0], 1, 1).date()
    return sum(_nyse_open(first + timedelta(days=k)) for k in range((d - first).days))


def non_overlapping_windows(indexes, horizon: int = HORIZON_SESSIONS) -> int:
    """How many ``horizon``-session windows that share no close the session indexes start: the first opens a window
    and the next one opens only ``horizon`` sessions after it (the greedy count, which is the maximum). Windows that
    do not overlap are not thereby independent."""
    count, last = 0, None
    for s in sorted(set(indexes)):
        if last is None or s - last >= horizon:
            count, last = count + 1, s
    return count


def hac_mean(points: list[tuple[int, float]], horizon: int = HORIZON_SESSIONS) -> tuple[float, float] | None:
    """(mean, standard error) of values at session indexes, with Bartlett weights on their distance in sessions.
    None below two points."""
    n = len(points)
    if n < 2:
        return None
    m = sum(v for _, v in points) / n
    e = [(s, v - m) for s, v in points]
    var = sum(max(0.0, 1 - abs(si - sj) / horizon) * ei * ej for si, ei in e for sj, ej in e) / (n * n)
    return m, math.sqrt(max(0.0, var * n / (n - 1)))


def clustered(rows: list[tuple[object, float, bool]], horizon: int = HORIZON_SESSIONS, legacy: int = 0,
              legacy_reason: str = CRYPTO_LEGACY, legacy_calendar: str | None = 'utc') -> dict:
    """The date-clustered, overlap-aware inference of ``rows`` ([((calendar, effective session) or None, net return
    %, would have lost)]): counts, the equal-weight-per-session mean net return and hit rate, their standard errors
    and 95% intervals. ``status``: ``ok``; ``insufficient`` (intervals null) below two sessions or two
    non-overlapping windows; ``unavailable`` (no window count, no interval) when the session count is unknown, the
    calendars mix (``MIXED_CALENDARS``), an effective session is unknown or only ``legacy`` scores (left out by the
    caller) exist. The legacy reason identifies the affected calendar or unknown clock provenance.
    ``n_independent_windows`` is a kept alias of ``non_overlapping_windows`` (#252's name)."""
    by_date: dict = {}
    for key, x, lost in rows:
        if key is not None:
            by_date.setdefault(key, []).append((x, lost))
    cals = sorted({c for c, _ in by_date})
    out = {'inference': CLUSTERED, 'method': CLUSTERED_METHOD, 'effective_date_rule': EFFECTIVE_RULE,
           'horizon_sessions': horizon, 'calendar': cals[0] if len(cals) == 1 else ('mixed' if cals else None),
           'n_ideas': len(rows), 'n_dates': len(by_date),
           'non_overlapping_windows': None, 'n_independent_windows': None,
           'mean_return_pct': None, 'mean_return_se': None, 'mean_return_ci95': None,
           'hit_rate': None, 'hit_rate_se': None, 'hit_rate_ci95': None, 't_crit': None,
           'weighting': 'equal weight per effective session', 'status': 'insufficient', 'reason': None,
           'crypto_scorer_version': SCORER_VERSION if 'utc' in cals else None,
           'nyse_scorer_version': NYSE_SCORER_VERSION if 'nyse' in cals else None, 'legacy_excluded': legacy}
    unknown = sum(key is None for key, _, _ in rows)
    if unknown:
        years = nyse_years()
        cover = f'{years[0]}-{years[-1]}' if years else 'none'
        out.update(status='unavailable', n_dates=None,
                   reason=(f'{unknown} effective sessions unknown: missing reference time or outside the NYSE '
                           f'holiday calendar ({cover}); no known-subset inference'))
        return out
    if by_date:
        vals = [sum(x for x, _ in v) / len(v) for v in by_date.values()]
        out['mean_return_pct'] = round(sum(vals) / len(vals), 3)
        out['hit_rate'] = round(sum(sum(bool(l) for _, l in v) / len(v) for v in by_date.values()) / len(by_date), 4)
    if not by_date and legacy:  # only unverified clocks: nothing the corrected inference may use
        out.update(status='unavailable', reason=legacy_reason, n_dates=None, calendar=legacy_calendar)
        return out
    if len(cals) > 1:  # NYSE sessions and UTC days: no common session count (per calendar: clustered_by_calendar)
        out.update(status='unavailable', reason=MIXED_CALENDARS, n_dates=None, mean_return_pct=None, hit_rate=None)
        return out
    idx = {key: session_index(*key) for key in by_date}
    outside = sorted(str(d) for (c, d), i in idx.items() if i is None)
    if outside:
        years = nyse_years()
        cover = f'{years[0]}-{years[-1]}' if years else 'none'
        out.update(status='unavailable', reason=(f'{len(outside)} effective sessions ({outside[0]}...) are outside the NYSE '
                                                 f'holiday calendar\'s covered years ({cover}): session counts unknown'))
        return out
    windows = non_overlapping_windows(idx.values(), horizon)
    out['non_overlapping_windows'] = out['n_independent_windows'] = windows
    ret = hac_mean([(idx[k], sum(x for x, _ in v) / len(v)) for k, v in by_date.items()], horizon)
    hit = hac_mean([(idx[k], sum(bool(l) for _, l in v) / len(v)) for k, v in by_date.items()], horizon)
    t = t975(windows - 1)
    if ret is None or t is None:
        out['reason'] = (f'{len(by_date)} effective sessions and {windows} non-overlapping {horizon}-session windows: '
                         'an interval needs at least two of each')
        return out
    (m, se), (h, hse) = ret, hit
    out.update({'mean_return_se': round(se, 4), 'mean_return_ci95': [round(m - t * se, 3), round(m + t * se, 3)],
                'hit_rate_se': round(hse, 4), 'hit_rate_ci95': [round(max(0.0, h - t * hse), 4), round(min(1.0, h + t * hse), 4)],
                't_crit': t, 'status': 'ok'})
    return out


INTERVALS = ('hit_rate_ci95 and mean_return_ci95 are descriptive (inference descriptive_iid: each idea as an independent '
             'draw); clustered is date-clustered and overlap-aware (date_clustered_hac): infer from it')


def stats(scores: list[dict], records: dict | None = None) -> dict:
    """Veto hit rate (the share of scored vetoes that would have lost net of costs) with N and its Wilson interval,
    and the mean hypothetical net return with its interval. Only ``scored`` rows count, and never a legacy
    score (``is_legacy``): those are counted apart in ``legacy``, never pooled. NYSE clock-equivalent old rows are
    explicitly counted as ``carried`` without modifying their raw score. The intervals treat each idea as
    independent (``inference: descriptive_iid``); ``clustered`` holds the date-clustered, overlap-aware inference,
    from the effective sessions of ``records`` ({veto_id: veto record}; without them it has no dates), and
    ``clustered_by_calendar`` the same per calendar (``nyse``, ``utc``)."""
    recs = records or {}
    scored = [s for s in scores if s.get('status') == 'scored' and _num(s.get('return_pct')) is not None]
    provenance = [score_provenance(recs.get(s.get('veto_id')), s) for s in scored]
    old = [s for s, p in zip(scored, provenance) if not p['included']]
    rows = [s for s, p in zip(scored, provenance) if p['included']]
    carried = sum(p['status'] == 'carried' for p in provenance)
    lost = sum(bool(s.get('would_have_lost')) for s in rows)
    r = mean_ci([float(s['return_pct']) for s in rows])
    dated = [(effective_session(recs.get(s.get('veto_id')) or {}), float(s['return_pct']), bool(s.get('would_have_lost')))
             for s in rows]
    row_cals = [calendar_of(recs[s['veto_id']]) for s in rows]
    cals = sorted(set(row_cals))
    old_cals = {calendar_of(recs[s['veto_id']]) for s in old if (recs.get(s.get('veto_id')) or {}).get('symbol')}
    legacy_cal = next(iter(old_cals)) if len(old_cals) == 1 else ('mixed' if old_cals else None)
    legacy_reason = CRYPTO_LEGACY if legacy_cal == 'utc' else NYSE_LEGACY if legacy_cal == 'nyse' else SCORE_LEGACY
    old_lost = sum(bool(s.get('would_have_lost')) for s in old)
    return {'n': len(rows), 'lost': lost, 'hit_rate': round(lost / len(rows), 4) if rows else None,
            'hit_rate_ci95': wilson(lost, len(rows)), 'mean_return_pct': r['mean'], 'mean_return_ci95': r['ci95'],
            'inference': DESCRIPTIVE,
            'clustered': clustered(dated, legacy=len(old), legacy_reason=legacy_reason, legacy_calendar=legacy_cal),
            'clustered_by_calendar': {c: clustered([d for d, cal in zip(dated, row_cals) if cal == c]) for c in cals},
            'current': {'n': len(rows) - carried},
            'carried': {'n': carried, 'carried_from': NYSE_CARRIED_FROM if carried else None,
                        'included': True, 'reason': NYSE_CARRY_REASON if carried else None},
            'legacy': {'n': len(old), 'lost': old_lost, 'mean_return_pct': mean_ci([float(s['return_pct']) for s in old])['mean'],
                       'scorer': 'clock compatibility unverified', 'included': False,
                       'reason': legacy_reason if old else None}}


def scored_in_window(rec: dict, sc: dict | None) -> bool:
    """A rule skip scored before its post's read window closed (written before #260): kept as written, counted."""
    closes_at, at = rule_window_closes(rec), _when((sc or {}).get('scored_at'))
    return (rec.get('reason_code') != 'analyst_veto' and (sc or {}).get('status') == 'scored' and closes_at is not None
            and at is not None and at <= closes_at)


def by_model(vetoes: dict, scores: dict, status: dict) -> dict:
    """The analyst's vetoes per model that posted them (ADR 0012's comparison), slim: recorded, pending, scored n,
    how many would have lost, the mean net return and the NYSE clustered interval. A veto recorded before the record
    kept the model reads ``unrecorded``."""
    out = {}
    for model in sorted({r.get('model') or UNRECORDED for r in vetoes.values() if r.get('reason_code') == 'analyst_veto'}):
        ids = [v for v, r in vetoes.items() if r.get('reason_code') == 'analyst_veto' and (r.get('model') or UNRECORDED) == model]
        st = stats([scores[v] for v in ids if v in scores], vetoes)
        nyse = st['clustered_by_calendar'].get('nyse') or {}
        out[model] = {'recorded': len(ids), 'pending': sum(status[v] == 'pending' for v in ids), 'n': st['n'],
                      'lost': st['lost'], 'mean_return_pct': st['mean_return_pct'],
                      'nyse_mean_return_ci95': nyse.get('mean_return_ci95') if nyse.get('status') == 'ok' else None}
    return out


def summary(state: dict, now: datetime | None = None) -> dict:
    """The veto record at stable keys: counts, ``analyst`` (the analyst's own vetoes), ``rules`` and ``by_reason``;
    ``legacy_scored`` (unverified clocks, in no aggregate), ``carried_scored`` (derived NYSE clock equivalence),
    ``pending_rule_window`` (rule
    skips whose post may still be booked, not scored yet) and ``rules_scored_early`` (rule skips scored inside that
    window before #260, kept as written)."""
    now = now or datetime.now(timezone.utc)
    vetoes, scores = state['vetoes'], state['scores']
    status = {vid: (scores.get(vid) or {}).get('status') or 'pending' for vid in vetoes}
    counts = {k: sum(v == k for v in status.values()) for k in ('scored', 'pending', 'unscorable', 'taken_later')}
    group = lambda pred: stats([scores[v] for v, r in vetoes.items() if v in scores and pred(r)], vetoes)
    analyst = group(lambda r: r.get('reason_code') == 'analyst_veto')
    analyst['by_model'] = by_model(vetoes, scores, status)
    return {'recorded_since': state.get('started'), 'recorded': len(vetoes), **counts, 'horizon_sessions': HORIZON_SESSIONS,
            'scorer_version': SCORER_VERSION, 'crypto_bar_clock': dict(CRYPTO_BAR_CLOCK),
            'nyse_scorer_version': NYSE_SCORER_VERSION, 'nyse_bar_clock': dict(NYSE_BAR_CLOCK),
            'legacy_scored': sum(status[v] == 'scored' and is_legacy(r, scores.get(v)) for v, r in vetoes.items()),
            'carried_scored': sum(score_provenance(r, scores.get(v))['status'] == 'carried' for v, r in vetoes.items()),
            'rule_window_hours': RULE_WINDOW_HOURS,
            'pending_rule_window': sum(v not in scores and in_rule_window(r, now) for v, r in vetoes.items()),
            'rules_scored_early': sum(scored_in_window(r, scores.get(v)) for v, r in vetoes.items()),
            'analyst': analyst,
            'rules': group(lambda r: r.get('reason_code') != 'analyst_veto'),
            'by_reason': {c: group(lambda r, c=c: r.get('reason_code') == c) for c in REASON_CODES
                          if any(r.get('reason_code') == c for r in vetoes.values())},
            'basis': BASIS, 'hit_rate_means': 'share of scored vetoes that would have lost money net of stressed costs',
            'intervals': INTERVALS}
