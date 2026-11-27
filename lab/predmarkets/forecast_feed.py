"""Forecast updates reach the running bot without a deploy (#44).

The forecast routine commits ``lab/forecasts/forecasts.json`` and ``last_review.json`` to the ``data`` branch
(``BRANCH``) four times a day (``lab/forecasts/PLAYBOOK.md``). Those commits never reach main, so they neither deploy
nor run ``ci`` (push runs are main only; the copy on main is the one baked into the image at the last release). The
bot reads the pair itself:

* ``refresh`` runs once per full scanner cycle, at its start (``scanners.run_all``, under the scanners' lock), so a
  new copy takes effect only at a cycle boundary: every forecast read inside one cycle sees the same copy. It asks
  GitHub for ``BRANCH``'s head commit (conditional on the last ETag) and, only when it has moved, reads both files at that
  one commit, so the pair is always consistent. The whole poll (DNS, connects, reads) gets ``DEADLINE`` seconds on a
  thread of its own: the scheduler thread the trader shares never waits longer, and a poll still hung is abandoned.
  The repository is private, so this needs ``FORECAST_FEED_TOKEN`` (a read-only token for this repository, a service
  variable in Secret Manager). Without it, or with a malformed one (anything but letters, digits and ``_`` once surrounding whitespace is
  stripped), the feed is off and the copy baked into the image at the last release serves. No part of the token is
  ever recorded, returned or logged: every error and refusal text is scrubbed of it first (``scrub``).
* It does not fetch inside the trading windows (``hold``: the US open, early close and close sessions on weekdays and
  the daily crypto session, each with its lead). The table was ``ops/release.sh`` ``in_window``'s until releases
  stopped waiting for windows (user decision 2026-10-07); the hold itself is unchanged. The copy serving when a window
  opens keeps serving until it closes.
* Every copy, fetched, stored or baked, passes ``forecast_review.check_texts`` (the image build's ``--check`` rules
  plus size and row bounds) and has a ``last_review.at`` no more than ``forecast_review.FUTURE_SKEW`` ahead. A copy
  that fails, or whose ``at`` is older than the copy serving, never replaces it; the fetch error or rejection is
  recorded. A refused commit is not read again, except one refused only for an ``at`` too far ahead: that one is read
  again every cycle and applies once the clock is within the skew. The build refuses such an ``at`` against its own
  clock, so the baked copy cannot carry one.
* ``serving`` picks the valid copy with the newest ``last_review.at`` from the last good runtime copy (on the
  volume, ``STATE``) and the baked one, the runtime copy on a tie. When neither is valid there are no curated
  forecasts at all (fail closed).
* A copy is stale once the routine's next scheduled run after its review (``next_run``: weekdays at 06:45, 12:45
  and 18:45 UTC, docs/routines/forecaster.md) is ``GRACE`` overdue (``stale_deadline``): the scanner keeps marking
  and scoring its forecasts but opens no new ``ai_forecast`` signal from them until a fresh review arrives
  (``curated_signals_ok``), so a missed routine run or a broken feed never trades superseded forecasts, while the
  night and the weekend, when no run is scheduled, never pause them.
* ``provenance`` and ``last_review`` are the read-only record for the terminal: which copy serves, from which commit
  and blob, its review time and staleness, and the feed's last check, error and rejection.

A rollback is a new commit on ``BRANCH`` that restores the earlier ``forecasts.json`` with a fresh ``last_review.json`` whose
``at`` is later than the serving copy's (the routine rounds ``at`` up, so that can be ahead of the clock; the refusal
names it, and the playbook says how); a plain ``git revert`` also restores the older ``at`` and is refused as older.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.core import build_info, fsio, routine_schedule
from lab.core.clock import now as _now
from lab.paths import REPO as ROOT

STATE = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live')) / 'forecast_feed'
REPO = 'example-owner/polymarket-research-desk'  # lab/desk/journal.py REPO_URL
# The routines' output branch (docs/routines/README.md): their commits ran the full `ci` on every push to main for
# nothing deployable, 41 of 48 runs in five days (the 2026-10-13 cost review, rank 1; ADR 0018). Was 'main' until
# 2026-10-14; the branch was created from main that day, so it carries main's history plus the routines' commits.
BRANCH = 'data'
API = 'https://api.github.com'
TOKEN_ENV = 'FORECAST_FEED_TOKEN'
TOKEN_SHAPE = re.compile(r'[A-Za-z0-9_]+')  # GitHub tokens (ghp_..., github_pat_...); nothing else is sent in a header
REDACTED = '[token redacted]'
TIMEOUT = 8                          # seconds per socket operation; at most three requests per cycle
DEADLINE = 20                        # seconds for a whole poll, DNS included (#44 review: TIMEOUT does not cover DNS)
RUN_HOURS = (6, 12, 18)             # the routine's weekday runs, minute RUN_MINUTE UTC (docs/routines/forecaster.md);
RUN_HOURS_STANDARD_TIME = (7, 13, 19)  # while New York is on standard time the slots follow the 08:30 ET releases
RUN_MINUTE = 45
GRACE = routine_schedule.GRACE          # a run this late past its slot is a missed run: the copy is then stale
AUTH_ALERT_EVERY = timedelta(hours=1)  # keep the existing hourly activity-errors alert informed without cycle noise
SHA = re.compile(r'[0-9a-f]{40}')
ET = ZoneInfo('America/New_York')
# The trading windows, inclusive HHMM (formerly ops/release.sh in_window(), removed 2026-10-07): no fetch here.
ET_WINDOWS = ((940, 1020, 'US open'), (1215, 1305, 'early close'), (1515, 1605, 'US close'))  # Monday-Friday ET
CRYPTO_WINDOW = (2350, 25)                                                                     # every day, UTC


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z') if t else None


def _token() -> tuple[str | None, str | None]:
    """``(token, None)``, or ``(None, why the feed is off)``. Surrounding whitespace (a paste artefact) is stripped
    once; a value with anything but letters, digits and ``_`` left is malformed, reported without any part of it."""
    token = os.environ.get(TOKEN_ENV, '').strip()
    if not token:
        return None, f'{TOKEN_ENV} is not set'
    if not TOKEN_SHAPE.fullmatch(token):
        return None, f'{TOKEN_ENV} is malformed'
    return token, None


def _secret_forms() -> list[str]:
    """The token as it could appear in an error text, longest first: raw and stripped, escaped as Python and
    http.client print them (``\\n``, ``\\xe9``), and each run of token characters in it of 4 or more (the parts a
    line break or a stray character would split it into). Empty when the variable holds nothing token-like."""
    raw = os.environ.get(TOKEN_ENV, '')
    parts = {p for p in re.split(r'[^A-Za-z0-9_]+', raw) if len(p) >= 4}
    if not parts:
        return []
    forms = set(parts)
    for s in (raw, raw.strip()):
        forms |= {s, repr(s)[1:-1], s.encode('unicode_escape').decode('ascii'),
                  repr(s.encode('utf-8', 'backslashreplace'))[2:-1],
                  repr(s.encode('latin-1', 'backslashreplace'))[2:-1]}
    return sorted((f for f in forms if len(f) >= 4), key=len, reverse=True)


def scrub(text: str) -> str:
    """``text`` with every form of ``FORECAST_FEED_TOKEN`` in it replaced (``_secret_forms``). Applied to every error
    and refusal before it is stored, returned or logged, and before any truncation, so no prefix survives either."""
    for form in _secret_forms():
        text = text.replace(form, REDACTED)
    return text


def _scrub(value):
    """``scrub`` over every string in a JSON-like value (dict values, list items)."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    return value


def _err(e: BaseException, prefix: str = '', limit: int = 200) -> str:
    """An exception as recorded here: scrubbed of the token, then cut to ``limit``."""
    return scrub(f'{prefix}{type(e).__name__}: {e}')[:limit]


def baked_path() -> Path:
    """The copy baked into the image (``scanners.FORECASTS``, read at call time so tests can point it elsewhere)."""
    from lab.scanners import engine as scanners
    return scanners.FORECASTS


def hold(now: datetime) -> str | None:
    """The trading window ``now`` falls in (``ET_WINDOWS`` on weekdays, ``CRYPTO_WINDOW`` every day), else None."""
    et, utc = now.astimezone(ET), now.astimezone(timezone.utc)
    hm = et.hour * 100 + et.minute
    if et.weekday() < 5:
        for lo, hi, name in ET_WINDOWS:
            if lo <= hm <= hi:
                return f'{name} window ({lo // 100:02d}:{lo % 100:02d}-{hi // 100:02d}:{hi % 100:02d} ET)'
    if utc.hour * 100 + utc.minute >= CRYPTO_WINDOW[0] or utc.hour * 100 + utc.minute <= CRYPTO_WINDOW[1]:
        return 'crypto window (23:50-00:25 UTC)'
    return None


def blob_id(data: bytes) -> str:
    """git's object id for this content (``git hash-object``), so a copy can be matched to the commit it came from."""
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def _rules(forecasts: bytes, report: bytes) -> tuple[list[str], datetime | None]:
    """``forecast_review.check_texts``' problems, else ``([], review time)``. A check that raises is a problem too."""
    from lab.predmarkets.forecast_review import check_texts, review_time
    try:
        problems = check_texts(forecasts, report)
        return (problems, None) if problems else ([], review_time(json.loads(report)))
    except Exception as e:  # check_texts turns parse errors into problems; this is the backstop
        return [_err(e, 'check failed: ')], None


def check(forecasts: bytes, report: bytes, now: datetime) -> tuple[list[str], datetime | None]:
    """The image build's rules (``forecast_review.check_texts``) plus an ``at`` at most
    ``forecast_review.FUTURE_SKEW`` after ``now``."""
    from lab.predmarkets.forecast_review import future_problem
    problems, at = _rules(forecasts, report)
    early = None if problems else future_problem(at, now)
    return ([early], None) if early else (problems, at)


def _with_provenance(doc: dict) -> dict:
    """``doc`` with its ``model`` and ``prompt_version`` as served (ADR 0014 rule 3, #889): passed through from the
    routine's own fields when they are well formed (``analyst.provenance``), null otherwise. Additive: ``check`` never
    refuses a feed for them, and a copy without them serves null, never a guess."""
    from lab.analyst.documents import provenance
    return {**doc, **provenance(doc)}


def _candidate(source: str, forecasts: bytes, report: bytes, now: datetime, **meta) -> dict:
    problems, at = check(forecasts, report, now)
    return {'source': source, 'problems': problems, 'review_at': at, 'blob': blob_id(forecasts),
            'rows': [_with_provenance(f) for f in json.loads(forecasts)] if not problems else None,
            'report': _with_provenance(json.loads(report)) if not problems else None, **meta}


def _runtime(now: datetime) -> dict | None:
    """The last good copy the feed stored on the volume, re-checked on every read (None when there is none)."""
    path = STATE / 'copy.json'
    try:
        doc = json.loads(path.read_text())
        forecasts, report = doc['forecasts'].encode(), doc['last_review'].encode()
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return {'source': 'runtime', 'problems': [_err(e, f'{path.name}: ')], 'review_at': None}
    c = _candidate('runtime', forecasts, report, now, commit=doc.get('commit'), fetched_at=doc.get('fetched_at'))
    if doc.get('blob') != c['blob']:
        c.update(problems=c['problems'] + [f'{path.name}: content does not match its recorded blob id'], review_at=None)
    return c


def _baked(now: datetime) -> dict:
    path = baked_path()
    try:
        forecasts, report = path.read_bytes(), (path.parent / 'last_review.json').read_bytes()
    except OSError as e:
        return {'source': 'baked', 'problems': [_err(e)], 'review_at': None}
    return _candidate('baked', forecasts, report, now, commit=build_info.commit() or None)


def serving(now: datetime | None = None) -> dict:
    """The copy the bot uses now: the valid copy with the newest review (runtime before baked on a tie), or
    ``source: 'none'`` with no rows when neither is valid. ``invalid`` names the copies passed over and why."""
    now = now or _now()
    copies = [c for c in (_runtime(now), _baked(now)) if c]
    good = [c for c in copies if not c['problems']]
    invalid = [{'source': c['source'], 'problems': c['problems'][:5]} for c in copies if c['problems']]
    if not good:
        return {'source': 'none', 'rows': [], 'report': None, 'review_at': None, 'blob': None, 'commit': None,
                'invalid': invalid}
    return {**max(good, key=lambda c: c['review_at']), 'invalid': invalid}


def rows(now: datetime | None = None) -> list[dict]:
    """Every row (active, retired, settled) of the serving copy; [] when no copy is valid."""
    return serving(now)['rows']


def last_review(now: datetime | None = None) -> dict | None:
    """The serving copy's ``last_review.json`` (the terminal shows this, not the image's copy)."""
    return serving(now)['report']


def run_hours(day) -> tuple:
    """The routine's run hours (UTC) on ``day``: ``RUN_HOURS_STANDARD_TIME`` while New York is on standard time at noon
    that day (from the first Sunday of November to the second Sunday of March), else ``RUN_HOURS``. Read from the tz
    database, not fixed dates: 2027's daylight time runs Mar 14 to Nov 7, so "Nov 1 to Mar 7" missed a week each end."""
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=ET)
    return RUN_HOURS_STANDARD_TIME if noon.utcoffset() == timedelta(hours=-5) else RUN_HOURS


def next_run(after: datetime) -> datetime:
    """The routine's first scheduled run strictly after ``after`` (UTC): minute ``RUN_MINUTE`` of ``run_hours`` on a
    weekday (``lab.core.routine_schedule``); a Friday evening review's next run is Monday morning's."""
    return routine_schedule.next_run(after, run_hours, RUN_MINUTE)


def stale_deadline(review_at: datetime) -> datetime:
    """When a copy reviewed at ``review_at`` turns stale: ``GRACE`` after the next scheduled run."""
    return routine_schedule.stale_deadline(review_at, run_hours, RUN_MINUTE, GRACE)


def is_stale(copy: dict, now: datetime) -> bool:
    return copy.get('review_at') is None or now > stale_deadline(copy['review_at'])


def curated_signals_ok(now: datetime | None = None) -> bool:
    """May the research routine's forecasts open new signals now? Only from a valid copy whose next scheduled
    review is not ``GRACE`` overdue (``stale_deadline``); marks and scoring go on either way."""
    now = now or _now()
    return not is_stale(serving(now), now)


# ------------------------------------------------------------------ fetching

class FeedError(Exception):
    def __init__(self, message: str, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirect is an error, so the token is never sent elsewhere
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _get(url: str, token: str, accept: str, limit: int, etag: str | None = None, opener=None,
         deadline: float | None = None):
    """(body, etag), or (None, etag) when GitHub answers 304 Not Modified. Reads at most ``limit + 1`` bytes, so an
    oversized file arrives cut and ``check`` refuses it by size. Past ``deadline`` (``time.monotonic``) it raises
    TimeoutError between reads, so a server that drips bytes cannot hold it: ``TIMEOUT`` is per socket operation."""
    timeout = TIMEOUT
    if deadline is not None:
        timeout = min(TIMEOUT, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError(f'poll deadline passed before {url.split("/repos/", 1)[-1].split("?", 1)[0]}')
    headers = {'Accept': accept, 'Authorization': f'Bearer {token}', 'User-Agent': 'research-desk forecast feed',
               'X-GitHub-Api-Version': '2022-11-28'}
    if etag:
        headers['If-None-Match'] = etag
    try:
        with (opener or _OPENER).open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            body = b''
            while len(body) <= limit:
                if deadline is not None and time.monotonic() > deadline:
                    raise TimeoutError('poll deadline passed while reading')
                chunk = r.read1(limit + 1 - len(body))  # one socket read at most, so the deadline is checked
                if not chunk:
                    break
                body += chunk
            return body, r.headers.get('ETag')
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, etag
        raise FeedError(f'HTTP {e.code} from GitHub', http_status=e.code) from None


def fetch_github(token: str, etag: str | None = None, known: str | None = None, opener=None,
                 deadline: float | None = None) -> dict | None:
    """One poll of ``BRANCH``. None: it has not moved since ``etag``. ``{'commit', 'etag'}``: it is at ``known``
    already. Otherwise ``{'commit', 'etag', 'forecasts', 'last_review'}`` with both files read at that commit.
    ``deadline`` (``time.monotonic``) bounds the reads; ``refresh`` also bounds the whole call, DNS included."""
    from lab.predmarkets.forecast_review import MAX_FORECAST_BYTES, MAX_REVIEW_BYTES
    base = f'{API}/repos/{REPO}'
    head, new_etag = _get(f'{base}/commits/{BRANCH}', token, 'application/vnd.github.sha', 100, etag, opener,
                          deadline)
    if head is None:
        return None
    sha = head.decode('ascii', 'replace').strip()
    if not SHA.fullmatch(sha):
        raise FeedError(f'{BRANCH} did not resolve to a commit id')
    if sha == known:
        return {'commit': sha, 'etag': new_etag}
    raw = 'application/vnd.github.raw+json'
    forecasts, _ = _get(f'{base}/contents/lab/forecasts/forecasts.json?ref={sha}', token, raw, MAX_FORECAST_BYTES,
                        opener=opener, deadline=deadline)
    report, _ = _get(f'{base}/contents/lab/forecasts/last_review.json?ref={sha}', token, raw, MAX_REVIEW_BYTES,
                     opener=opener, deadline=deadline)
    return {'commit': sha, 'etag': new_etag, 'forecasts': forecasts, 'last_review': report}


_poll: threading.Thread | None = None  # the last poll's thread; alive only if it was abandoned at its deadline


def _within(seconds: float, fn, *args):
    """``fn(*args)`` on a daemon thread, waiting at most ``seconds`` for it: the scheduler thread the trader shares
    is never held longer, whatever blocks (a DNS lookup has no socket timeout). A poll still running then is abandoned:
    it holds no lock and writes no state, and its late answer is dropped. No new poll starts while it runs."""
    global _poll
    if _poll is not None and _poll.is_alive():
        raise TimeoutError('the poll abandoned at its deadline is still running')
    box = {}

    def run():
        try:
            box['value'] = fn(*args)
        except BaseException as e:  # handed to the caller below
            box['error'] = e

    _poll = threading.Thread(target=run, name='forecast-feed-poll', daemon=True)
    _poll.start()
    _poll.join(seconds)
    if _poll.is_alive():
        raise TimeoutError(f'no answer within the {seconds:g} s poll deadline (DNS, connect or read); abandoned')
    if 'error' in box:
        raise box['error']
    return box.get('value')


# ------------------------------------------------------------------ the cycle-boundary refresh

def _state() -> dict:
    try:
        doc = json.loads((STATE / 'feed.json').read_text())
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(name: str, doc: dict) -> None:
    fsio.write_json_atomic(STATE / name, doc, fsync=False)


def _save(state: dict) -> None:
    """feed.json, scrubbed of the token (errors and refusals are in it)."""
    _write('feed.json', _scrub(state))


def _log(message: str, *, kind: str = 'system', **data) -> bool:
    from lab.core import activity
    try:
        activity.log(kind, scrub(message), **_scrub(data))
        return True
    except Exception:  # an observation must not interrupt the scanner's refresh or change the serving copy
        return False


def _time(value) -> datetime | None:
    """Only an aware ISO timestamp from persisted metadata; never pass arbitrary text into an HTTP response."""
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def _auth_failure(state: dict, status: int, now: datetime) -> None:
    """One error immediately, then at most hourly while 401/403 continue. State survives service restarts.
    A timeout, an off feed or a trading-window hold cannot prove recovery. Failed logging is retried next cycle."""
    last = _time(state.get('auth_alert_at')) if state.get('auth_failed') else None
    state['auth_failed'] = True
    if last is None or now - last >= AUTH_ALERT_EVERY:
        if _log('Forecast feed failed: authentication rejected by GitHub', kind='error',
                forecast_feed={'status': 'authentication_failed', 'http_status': status}):
            state['auth_alert_at'] = _iso(now)


def refresh(now: datetime | None = None, fetch=None) -> dict:
    """Once per full scanner cycle, before any scanner reads a forecast (``scanners.run_all``). ``fetch(etag, known)``
    defaults to ``fetch_github`` with ``FORECAST_FEED_TOKEN``; tests pass their own. Returns what happened, scrubbed
    of the token (``scanners.run_all`` puts it in the activity log)."""
    return _scrub(_refresh(now, fetch))


def _desk_db() -> Path:
    """The desk database (lab/core/desk_db.py), next to this feed's state directory under ``LAB_LIVE_DIR``."""
    return STATE.parent / 'desk.sqlite'


def post(body, now: datetime | None = None) -> dict:
    """``POST /api/inbox?kind=forecasts`` (ADR 0028 step 3): the forecaster's copy, ``{forecasts: [...], last_review:
    {...}}``, stored in the desk database (``forecast_posts``, append-only) instead of a commit to ``BRANCH``. Refused
    (``ValueError``, the inbox's 400) when it breaks the image build's rules (``check_texts``) or is not newer than
    the serving copy; an ``at`` ahead of the clock is stored and applies once the clock is within the skew, as a
    commit would. The bot applies it at the next scanner cycle outside the trading windows (``refresh``)."""
    now = now or _now()
    if not isinstance(body, dict) or set(body) != {'forecasts', 'last_review'}:
        raise ValueError('a forecasts post is {"forecasts": [...], "last_review": {...}} and nothing else')
    forecasts = (json.dumps(body['forecasts'], indent=1, ensure_ascii=False) + '\n').encode()
    report = (json.dumps(body['last_review'], indent=1, ensure_ascii=False) + '\n').encode()
    problems, at = _rules(forecasts, report)
    current = serving(now)
    if not problems and current['review_at'] is not None and at <= current['review_at']:
        problems = [f"last_review.json: at {_iso(at)} is not newer than the serving copy ({_iso(current['review_at'])})"]
    if problems:
        raise ValueError('; '.join(scrub(p) for p in problems[:5])[:600])
    from lab.core import desk_db
    con = desk_db.connect(_desk_db())
    try:
        with con:
            post_id = con.execute('INSERT INTO forecast_posts(posted_at, review_at, blob, forecasts, last_review) '
                                  'VALUES (?, ?, ?, ?, ?)', (_iso(now), _iso(at), blob_id(forecasts),
                                                             forecasts.decode(), report.decode())).lastrowid
    finally:
        con.close()
    active = sum(1 for f in body['forecasts'] if isinstance(f, dict) and f.get('status') == 'active')
    return {'ok': True, 'kind': 'forecasts', 'id': post_id, 'blob': blob_id(forecasts), 'review_at': _iso(at),
            'items': len(body['forecasts']), 'active': active,
            'applies': 'at the next scanner cycle outside a trading window'}


def current_copy(now: datetime | None = None) -> dict:
    """``GET /api/forecasts``: the serving copy's two files as JSON, exactly as stored, so the forecaster starts from
    what the bot trades instead of a checkout of ``BRANCH``. ``source`` ``none`` (no valid copy) has neither."""
    c = serving(now)
    meta = {'source': c['source'], 'commit': c.get('commit'), 'blob': c.get('blob'), 'review_at': _iso(c['review_at'])}
    try:
        if c['source'] == 'runtime':
            doc = json.loads((STATE / 'copy.json').read_text())
            forecasts, report = doc['forecasts'], doc['last_review']
        elif c['source'] == 'baked':
            forecasts, report = baked_path().read_text(), (baked_path().parent / 'last_review.json').read_text()
        else:
            return {**meta, 'forecasts': None, 'last_review': None}
    except (OSError, ValueError, KeyError) as e:
        return {**meta, 'forecasts': None, 'last_review': None, 'error': _err(e)}
    if blob_id(forecasts.encode()) != c.get('blob'):  # the file moved between the two reads: say so, never mix copies
        return {**meta, 'forecasts': None, 'last_review': None, 'error': 'the copy changed during the read; retry'}
    return {**meta, 'forecasts': json.loads(forecasts), 'last_review': json.loads(report)}


def _posted(state: dict) -> dict | None:
    """The newest forecast post not yet applied or refused (``state['posted_id']``), in the shape a fetch returns
    (``commit`` is ``post:<id>``), else None (no database, no table, nothing new)."""
    path = _desk_db()
    if not path.exists():
        return None
    import sqlite3
    try:
        con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        try:
            row = con.execute('SELECT id, forecasts, last_review FROM forecast_posts WHERE id > ? ORDER BY id DESC LIMIT 1',
                              (int(state.get('posted_id') or 0),)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:  # before the migration ran, or a locked file: the data branch serves as before
        return None
    return {'commit': f'post:{row[0]}', 'post_id': row[0], 'forecasts': row[1].encode(), 'last_review': row[2].encode()} if row else None


def _refresh(now: datetime | None, fetch) -> dict:
    now = now or _now()
    posted = _posted(_state()) if fetch is None else None
    if posted:  # a post comes first: the data branch is read on the next cycle with nothing new posted
        fetch = lambda etag, known: posted  # noqa: E731
    elif fetch is None:
        token, off = _token()
        if off:
            return {'off': off}
        fetch = lambda etag, known: fetch_github(token, etag, known, deadline=time.monotonic() + DEADLINE)  # noqa: E731
    held = hold(now)
    if held:
        return {'held': held}
    state = _state()
    state['checked_at'] = _iso(now)
    current = serving(now)
    known, etag = state.get('checked_commit'), state.get('etag')
    if current['source'] != 'runtime' and known != (state.get('rejected') or {}).get('commit'):
        known = etag = None  # the stored copy is gone or no longer valid: read the branch's files again
    try:
        got = _within(DEADLINE, fetch, etag, known)
    except Exception as e:  # deadline, timeout, HTTP error, bad answer: the serving copy stays, the error is recorded
        status = e.http_status if isinstance(e, FeedError) else None
        auth_error = status in (401, 403)
        state.update(last_error=f'FeedError: HTTP {status} from GitHub' if auth_error else _err(e),
                     last_error_at=_iso(now), last_http_status=status)
        if auth_error:
            _auth_failure(state, status, now)
        _save(state)
        return {'error': state['last_error']}
    if state.get('auth_failed'):
        _log('Forecast feed authentication recovered; forecast validation is separate',
             forecast_feed={'status': 'authentication_recovered'})
    state.update(last_error=None, last_http_status=None, auth_failed=False, auth_alert_at=None)
    if got is None or 'forecasts' not in got:
        _save(state)
        return {'unchanged': True}
    commit = got['commit']
    if 'post_id' in got:  # a post: the data branch's checkpoint (commit, ETag) is left as it was
        state['posted_id'] = got['post_id']
    else:
        state.update(checked_commit=commit, etag=got.get('etag'))
    from lab.predmarkets.forecast_review import future_problem
    problems, at = _rules(got['forecasts'], got['last_review'])
    early = None if problems else future_problem(at, now)
    if early:
        # Only the clock stands in the way. Forget the commit, so the next cycle reads it again and applies it once
        # `at` is within the skew; pinned, it was lost until main moved (#44 review: b948c6d, 18:08 with at 19:30).
        problems = [early]
        if 'post_id' in got:
            state['posted_id'] = got['post_id'] - 1  # read again next cycle, as a commit refused for its `at` is
        else:
            state.update(checked_commit=None, etag=None)
    elif not problems and current['review_at'] is not None and at < current['review_at']:
        serving_at = _iso(current['review_at'])  # may be ahead of the clock: the routine rounds `at` up
        problems = [f'last_review.json: at {_iso(at)} is older than the serving copy (serving at {serving_at}; '
                    f'a rollback needs at > {serving_at})']
    problems = [scrub(p) for p in problems]
    if problems:
        repeat = (state.get('rejected') or {}).get('commit') == commit
        state['rejected'] = {'commit': commit, 'at': _iso(now), 'problems': problems[:5], 'retry': bool(early)}
        _save(state)
        if not repeat:  # a commit refused only for its `at` is read again every cycle: logged once
            _log(f"Forecast update {commit[:7]} refused, still serving the {current['source']} copy: "
                 f"{problems[0]}"[:300], forecast_feed={'commit': commit, 'problems': problems[:5]})
        return {'rejected': commit, 'problems': problems[:5], 'retry': bool(early)}
    blob = blob_id(got['forecasts'])
    _write('copy.json', {'forecasts': got['forecasts'].decode(), 'last_review': got['last_review'].decode(),
                         'commit': commit, 'blob': blob, 'fetched_at': _iso(now)})
    state.update(applied={'commit': commit, 'at': _iso(now)}, rejected=None)
    _save(state)
    changed = blob != current.get('blob')
    if changed:
        active = sum(1 for f in json.loads(got['forecasts']) if f.get('status') == 'active')
        _log(f'Forecasts updated without a restart: {active} active from {commit[:7]}, reviewed {_iso(at)}',
             forecast_feed={'commit': commit, 'blob': blob, 'review_at': _iso(at)})
    return {'applied': commit, 'changed': changed}


def provenance(now: datetime | None = None, *, public: bool = False) -> dict:
    """Which copy serves and what the feed last did. ``public=True`` is the closed, diagnostic-free projection
    for the authenticated research API (not /healthz); the default retains local token-scrubbed diagnostics."""
    now = now or _now()
    c = serving(now)
    state = _state()
    stale = is_stale(c, now)
    _, off = _token()
    record = {
        'as_of': _iso(now),
        'source': c['source'],  # runtime (fetched from BRANCH) | baked (the image's, from the last release) | none
        'commit': c.get('commit'), 'blob': c.get('blob'), 'fetched_at': c.get('fetched_at'),
        'review_at': _iso(c['review_at']),
        'age_hours': round((now - c['review_at']).total_seconds() / 3600, 1) if c['review_at'] else None,
        'stale': stale,
        'stale_at': _iso(stale_deadline(c['review_at'])) if c['review_at'] else None,  # GRACE after the next scheduled run
        'stale_after_hours': (round((stale_deadline(c['review_at']) - c['review_at']).total_seconds() / 3600, 1)
                              if c['review_at'] else None),
        'curated_signals': ('paused: no valid forecast copy' if c['source'] == 'none' else
                            f"paused: the {next_run(c['review_at']):%a %H:%M} UTC run has not posted" if stale else 'on'),
        'invalid': c['invalid'],
        'feed': {'status': f'off: {off}' if off else 'on', 'held': hold(now),
                 **{k: state.get(k) for k in ('checked_at', 'checked_commit', 'applied', 'last_error', 'last_error_at',
                                              'last_http_status', 'auth_failed', 'rejected')}},
    }
    return _scrub(_public_provenance(record) if public else record)


def _public_provenance(record: dict) -> dict:
    """Allowlist both keys and metadata values. No errors, rejection text, URLs, ETags or arbitrary nested fields.
    Serving metadata is separate from the last attempted check/rejection; a good old copy does not mean a good feed."""
    def sha(value):
        return value if isinstance(value, str) and SHA.fullmatch(value) else None

    def attempt(value, rejected=False):
        if not isinstance(value, dict):
            return None
        return {'commit': sha(value.get('commit')), 'at': _iso(_time(value.get('at'))),
                **({'retry': value.get('retry') is True} if rejected else {})}

    feed = record['feed']
    status = feed.get('last_http_status')
    status = status if type(status) is int and 100 <= status <= 599 else None
    return {
        **{k: record[k] for k in ('as_of', 'source', 'review_at', 'age_hours', 'stale', 'stale_at', 'stale_after_hours', 'curated_signals')},
        'commit': sha(record.get('commit')), 'blob': sha(record.get('blob')),
        'fetched_at': _iso(_time(record.get('fetched_at'))),
        'validation': 'invalid' if record['source'] == 'none' else 'valid', 'paused': record['stale'],
        'invalid': [{'source': row['source']} for row in record['invalid'] if row.get('source') in ('runtime', 'baked')],
        'feed': {
            'status': feed['status'], 'held': feed['held'],
            'checked_at': _iso(_time(feed.get('checked_at'))), 'checked_commit': sha(feed.get('checked_commit')),
            'applied': attempt(feed.get('applied')), 'rejected': attempt(feed.get('rejected'), rejected=True),
            'last_error': ('authentication_failed' if status in (401, 403) else 'fetch_failed') if feed.get('last_error') else None,
            'last_error_at': _iso(_time(feed.get('last_error_at'))), 'last_http_status': status,
            'auth_failed': feed.get('auth_failed') is True,
        },
    }
