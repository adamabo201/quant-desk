"""The daily account activity stream of the strategy account, with receipts (#372, docs/operations/reconciliation.md).

The reconciliation's ``activities`` source (external flows, dividends and interest, corporate actions, reported fees:
every non-trade posting the cash and position identities need) was ``unavailable``: nothing acquired it. This module
makes the account job acquire it once per UTC day, right after the day's opening snapshot (``lab.accounting.snapshot``), as
CENSUS52 v1.1 §4C describes: ``GET /v2/account/activities`` over a fixed posting interval ``(after, until)``, walked
with the documented ID cursor (``page_token``, ``page_size`` 100) ascending and then descending, each walk to a page
shorter than the limit followed by one more cursor request that returns empty, within ``MAX_PAGES`` pages per
direction. Every page is read as its exact response bytes through ``lab.trading.live.Alpaca.get_bytes`` (the account client's
own wire and guards) with a ``lab.accounting.census.receipt``, the bytes are stored next to the receipts, and the manifest
(``census.manifest``) covers every receipt in request order. The checks are census's own (``enumerate_activities``:
both walks compared by id set and fingerprint; ``activity_coverage``), never reimplemented here.

All activity types are read, FILL included, although the ledger already stores the fills: ``lab.accounting.census`` refuses a
type filter (``activity_types`` is not an allowed walk parameter: a filtered walk is not a census of the account), and
the reconciliation uses the FILL and fee rows of the stream as evidence (a FILL the ledger has no fill of downgrades
the ``fills`` source), so leaving them out would weaken the proof to save a few rows.

The interval: ``after`` is ``LOOKBACK`` (three days) before the stored opening snapshot's ``as_of`` (``lab.accounting.ledger.START``
when no snapshot is stored): an activity posts at or after its effect and a date-only row may lie anywhere in its
day, so proving the postings of ``(t0, t]`` needs the postings from a day before ``t0`` (lab.accounting.census, unverified
provider facts), and the last settled day (``lab.accounting.reconcile.closed_day``) starts two openings before this read, about
two days earlier, so its ``t0`` is two days earlier still; ``until`` is the request time of the first page. Postings after that first request are not in the
file, so the source is ``complete`` only for a window the stored read observed through, which census decides at
serving time (``activity_coverage``) against the reconciliation's own window.

Storage: ``<LAB_LIVE_DIR>/activities/<YYYY-MM-DD>.json``, one file per UTC day, written once (a later read of the same
day never replaces it), the newest ``KEEP`` days retained. ``latest(start, end)`` serves the newest stored day in the
reconciliation's source shape with the rows under Alpaca's own field names (``id``, ``activity_type``, ``date``,
``transaction_time``, ``net_amount``, ``qty``, ``symbol``, ``status`` ...), which ``lab.accounting.reconcile.reconcile`` consumes.

Reads only: GETs through ``Alpaca.get_bytes``, and nothing is placed, cancelled or sized. ``daily`` never raises: a
failed read or write leaves the day without a file (the reconciliation then says so), logged once per day, and the
account job unaffected."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from lab.accounting import census, ledger, snapshot

log = logging.getLogger(__name__)

KEEP = 35  # activity files retained: five weeks, the same as the opening snapshots
ENDPOINT = '/v2/account/activities'
PAGE_SIZE = census.ACTIVITY_PAGE_SIZE
MAX_PAGES = 50  # per direction: 5,000 postings for a window of about a day, far beyond a paper account's
LOOKBACK = timedelta(days=3)  # postings read from a day before the settled day's start: date-only rows and posting
# lag need a day before the window start, and the last settled day (lab.accounting.reconcile.closed_day) starts two openings
# before this read, about two days earlier; three days covers both
SOURCE = 'daily account activity stream (lab.activities, receipted page_token walks)'
_WARNED: dict = {}  # the UTC day whose failed read was logged


def directory() -> Path:
    from lab.trading import live
    return live.STATE_DIR / 'activities'


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _instant(s) -> datetime | None:
    return snapshot._instant(s)


def _walk(api, fixed: dict, direction: str, first_at: str | None = None) -> list[tuple[dict, bytes]]:
    """One ``page_token`` walk in ``direction``: ``[(receipt, body bytes), ...]`` in request order. Every page is a
    receipted GET through ``Alpaca.get_bytes``, stamped with its request time (the first page with ``first_at`` when
    given: the acquisition's ``until``, so the interval is observed through it). The walk ends at an empty page after a short one (census's terminal
    page), at ``max_pages`` (census then says ``page_bound_exhausted``: unknown, never complete), or on a body that is
    not what the endpoint documents (raised: the day then has no file)."""
    out, cursor, prev_len = [], None, None
    for i in range(MAX_PAGES):
        params = dict(fixed, direction=direction)
        if cursor is not None:
            params['page_token'] = cursor
        requested_at = first_at if i == 0 and first_at else _iso(datetime.now(timezone.utc))
        status, body = api.get_bytes(ENDPOINT + '?' + urlencode(params))
        rec = census.receipt(ENDPOINT, params, requested_at, status, body)
        out.append((rec, body))
        if status != 200 or rec['parse'] != 'list':
            raise ValueError(f'activities: page {len(out)} {direction} is HTTP {status}, parse {rec["parse"]}')
        rows = census.parse_body(body)
        if not rows and prev_len is not None and prev_len < PAGE_SIZE:
            break
        prev_len = len(rows)
        if rows:
            cursor = rec['last_id']
            if cursor is None:
                raise ValueError('activities: a row lacks its id; the cursor cannot advance')
    return out


def _pages(receipts: list[dict], bodies: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """The ascending and descending walk pages from stored receipts and bodies (``census.page_from_receipt`` checks
    each body against its receipt's SHA-256; raises ``CensusError`` on a mismatch or a missing body)."""
    asc, desc = [], []
    for rec in receipts:
        body = bodies.get(rec.get('sha256')) if isinstance(rec, dict) else None
        if body is None:
            raise census.CensusError('receipt_mismatch')
        page = census.page_from_receipt(rec, body.encode('utf-8'))
        (desc if (rec.get('params') or {}).get('direction') == 'desc' else asc).append(page)
    return asc, desc


def after_from(opening: dict | None) -> str:
    """The interval's exclusive ``after``: ``LOOKBACK`` before the opening snapshot's ``as_of`` (``ledger.START`` when
    there is none)."""
    at = _instant(opening.get('as_of')) if isinstance(opening, dict) else None
    return _iso((at or _instant(ledger.START)) - LOOKBACK)


def take(api, after: str, now: datetime | None = None) -> dict:
    """One acquisition, read now: ``{day, as_of, account, after, until, rows, receipts, manifest, bodies,
    enumeration}``. ``as_of`` and ``until`` are ``now``, the first page's request time (postings after it are not
    observed; every later page carries its own clock time). ``rows`` are the enumeration's records (and every variant of a conflicting id, so the reconciliation
    sees the conflict), in id order. Raises on a failed read or a body that is not what the endpoint documents."""
    now = now or datetime.now(timezone.utc)
    until = _iso(now)
    fixed = {'after': after, 'until': until, 'page_size': PAGE_SIZE}
    read = _walk(api, fixed, 'asc', first_at=until)
    read += _walk(api, fixed, 'desc')
    receipts = [rec for rec, _ in read]
    bodies = {rec['sha256']: body.decode('utf-8', 'replace') for rec, body in read}
    asc, desc = _pages(receipts, bodies)
    enum = census.enumerate_activities(asc, desc, max_pages=MAX_PAGES)
    rows = [enum['records'][rid] for rid in sorted(enum['records'])]
    rows += [v['record'] for rid in sorted(enum['conflicts']) for v in enum['conflicts'][rid]]
    return {'day': now.date().isoformat(), 'as_of': receipts[0]['requested_at'], 'account': ledger.STRATEGY,
            'after': after, 'until': until, 'rows': rows, 'receipts': receipts,
            'manifest': census.manifest(receipts), 'bodies': bodies, 'enumeration': _summary(enum)}


def _summary(enum: dict) -> dict:
    return {'status': enum['status'], 'reasons': enum['reasons'], 'receipt_bound': enum['receipt_bound'],
            'observed_through': enum['observed_through'], 'walks': enum['walks']}


def path_for(day: str, root: Path | None = None) -> Path:
    return (root or directory()) / f'{day}.json'


def _files(root: Path) -> list[Path]:
    try:
        return sorted(p for p in root.glob('????-??-??.json') if p.is_file())
    except OSError:
        return []


def prune(root: Path | None = None, keep: int = KEEP) -> int:
    """Delete the oldest activity files past ``keep``; the number deleted."""
    root = root or directory()
    files = _files(root)
    n = 0
    for p in files[:max(0, len(files) - keep)]:
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def daily(api, now: datetime | None = None, root: Path | None = None, opening: dict | None = None,
          snapshots: Path | None = None) -> dict | None:
    """The day's activity acquisition: the stored one when the UTC day already has a file, else one taken now and
    written (atomically, never over an existing file). ``opening`` is the day's opening snapshot (``snapshot.daily``'s
    result); None reads the newest stored one. Never raises; None when the day has none and the read or write
    failed, which is logged once per day."""
    now = now or datetime.now(timezone.utc)
    root = root or directory()
    target = path_for(now.date().isoformat(), root)
    try:
        if target.exists():
            return json.loads(target.read_text())
        if not getattr(api, 'configured', False):
            return None
        acq = take(api, after_from(opening or snapshot.opening(root=snapshots)), now)
        root.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(acq, separators=(',', ':')))
        try:
            os.link(tmp, target)  # fails when another process wrote the day first: theirs stands
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
        prune(root)
        return json.loads(target.read_text())
    except Exception as e:  # noqa: BLE001 - the account job must not fail on its activity read
        day = now.date().isoformat()
        if _WARNED.get('day') != day:  # once a day, not once per account read (every minute) until the file exists
            _WARNED['day'] = day
            log.warning('activities: no activity stream for %s: %s: %s', day, type(e).__name__, str(e)[:120])
        return None


def _load(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get('as_of') and isinstance(d.get('rows'), list) else None


RECEIPT_KEYS = ('endpoint', 'params', 'requested_at', 'status', 'sha256', 'row_count')


def latest(start: str | None, end: str | None, root: Path | None = None) -> dict | None:
    """The newest stored acquisition in the reconciliation's ``activities`` source shape: ``{source, as_of, status,
    reason, rows, receipts, after, until, observed_through, file}``. ``status`` is ``complete`` only when the stored
    bodies match their receipts, the manifest its receipts, and census proves the enumeration covers the postings of
    ``[start, end]`` (``activity_coverage``: both walks terminated and agree, ``after`` before ``start``, observed
    through ``end``, no conflict); ``partial`` with census's reason otherwise; ``unavailable`` when a body does not
    match its receipt or the manifest does not verify. None when nothing is stored."""
    root = root or directory()
    for p in reversed(_files(root)):
        d = _load(p)
        if d is None:
            continue
        receipts = [r for r in d.get('receipts') or [] if isinstance(r, dict)]
        out = {'source': SOURCE, 'as_of': d['as_of'], 'status': 'unavailable', 'reason': None, 'rows': d['rows'],
               'receipts': [{k: r.get(k) for k in RECEIPT_KEYS} for r in receipts],
               'after': d.get('after'), 'until': d.get('until'), 'observed_through': None, 'file': p.name}
        m = d.get('manifest') if isinstance(d.get('manifest'), dict) else {}
        if not receipts or not census.verify_manifest(m) or m.get('receipts') != receipts:
            out['reason'] = 'activities_manifest_mismatch: the stored manifest does not match the stored receipts'
            return out
        try:
            asc, desc = _pages(receipts, d.get('bodies') or {})
        except census.CensusError as e:
            out['reason'] = f'activities_{e}: a stored body does not match its receipt'
            return out
        enum = census.enumerate_activities(asc, desc, max_pages=MAX_PAGES)
        out['observed_through'] = enum['observed_through']
        coverage = 'unknown'
        if _instant(start) and _instant(end):
            coverage = census.activity_coverage(enum, _iso(_instant(start)), _iso(_instant(end)),
                                               conflicts=enum['conflicts'])
        if coverage == 'complete':
            out['status'] = 'complete'
        else:
            why = list(enum['reasons'])
            if enum['status'] == 'complete' and coverage != 'complete':
                why.append(f"observed through {enum['observed_through']}, after {enum['after']}; "
                           f'window {start} to {end}')
            out['status'], out['reason'] = 'partial', f"activity_coverage:{coverage}: {'; '.join(why)}"
        return out
    return None
