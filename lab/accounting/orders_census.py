"""The daily order census of the strategy account, with receipts (#372, docs/operations/reconciliation.md).

The reconciliation's ``orders`` source (question 1, the order lifecycle) was the account job's single newest-100
page: no ID cursor, no terminal page, bounds unproven (``partial``, CENSUS52 v1.1 §4A). This module makes the account
job acquire the sanctioned order lifecycle read once per UTC day, right after the day's activity stream
(``lab.accounting.activities``), as v1.1 §4A describes: ``GET /v2/orders`` with ``status=all``, ``nested=false``, ``limit`` 500
and no time filter, walked by the documented ID cursor ascending (``after_order_id``) and then, independently,
descending (``before_order_id``), each walk to a page shorter than the limit followed by one more cursor request that
returns empty, within ``MAX_PAGES`` pages per direction, or until a cursor page returns no order the walk has not read
(Alpaca's cursor on the paper account returned the cursor order's own page again on 2026-10-21, twenty times per
direction, and the descending walk cycled between two pages: a fixed point, ``cursor_fixed_point``, is where the
documented cursor stops advancing, and census calls it ``unknown``). When either ID walk did not terminate, the
time-only fallback follows (v1.1 §4A, ``census.order_time_walk``): the same endpoint walked by ``after``/``until``
(``direction=asc``, ``until`` the acquisition's first request time, ``after`` the last row's ``submitted_at``) from the
account's first order to a page shorter than the limit followed by an empty one, or by a page with no order the walk
had not read (Alpaca re-serves the boundary row, 2026-10-24), within ``MAX_PAGES`` pages; census
merges it in and lets it stand for the ID walks' termination only when it terminated cleanly and returned every id
they did. Every page is read as its exact response bytes through
``lab.trading.live.Alpaca.get_bytes`` (the account client's own wire and guards) with a ``lab.accounting.census.receipt``, the bytes are
stored next to the receipts, and the manifest (``census.manifest``) covers every receipt in request order. The checks
are census's own (``order_census``: both walks compared by id set and identity, ``census.order_identity``, which reads
a timestamp rendered at nanoseconds and at microseconds, rounded, as one instant and leaves out the order's ``source``, the local ``[A - L, B)``
selection on ``submitted_at``), never reimplemented here.

What census can and cannot prove about orders. ``census.order_census`` is ``complete`` only when both walks terminated
and agree **and** the caller states the desk's own attempts (``local_cids``: every cid absent from the broker is
``local_attempt_missing``); its ``proof`` stays ``consistency_only`` even then, because both walks can omit the same
record. The attempts are the desk's own order attempt record, ``fill_splits.jsonl`` (one line per order ``lab.trading.live``
sends, ``lab.accounting.fill_nav.record_split``), which ``lab.accounting.reconcile.local_attempts`` reads for the window and ``from_ledger``
passes to ``latest`` as ``{cid: submitted_at}``: an attempt submitted at or after the read's first request cannot be
in the read and is left out of the check, so only attempts the walks could have observed count (docs/operations/reconciliation.md,
"Order attempts", lists the record's gaps). Without a stated attempt set the stored census is at best ``unknown``
(``local_attempts_not_supplied``) and the reconciliation serves it ``partial`` with that reason; no proof is invented
here. The maximum order lifetime ``L`` is undocumented, so the selection is ``lookback_unknown`` and only ``[A, B)``
is selected; the served rows are every record the walks returned (the lifecycle question is over an order's whole
life), the selection is reported in the enumeration summary.

The window: ``A`` is ``activities.after_from(opening)`` (``activities.LOOKBACK``, three days, before the stored opening snapshot's ``as_of``,
``lab.accounting.ledger.START`` when there is none), ``B`` the request time of the first page, which is also what the read
observed through: an order submitted after it is not in the file, so at serving time the census is re-run against
the reconciliation's own window and is never ``complete`` for a window that ends after the read.

Storage: ``<LAB_LIVE_DIR>/orders/<YYYY-MM-DD>.json``, one file per UTC day, written once (a later read of the same day
never replaces it), the newest ``KEEP`` days retained. ``latest(start, end)`` serves the newest stored day read after
``start`` in the reconciliation's source shape with the rows under Alpaca's own field names (``id``, ``client_order_id``,
``symbol``, ``side``, ``qty``, ``filled_qty``, ``status``, ``submitted_at`` ...: ``lab.accounting.reconcile.ORDER_COLS`` among
them), which ``lab.accounting.reconcile.reconcile`` consumes.

Reads only: GETs through ``Alpaca.get_bytes``, and nothing is placed, cancelled or sized. ``daily`` never raises: a
failed read or write leaves the day without a file (the reconciliation then falls back to the account job's page and
says so), logged once per day, and the account job unaffected."""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from lab.accounting import activities, census, ledger, snapshot

log = logging.getLogger(__name__)

KEEP = 35  # order files retained: five weeks, the same as the opening snapshots and activity streams
ENDPOINT = '/v2/orders'
LIMIT = census.ORDER_LIMIT
MAX_PAGES = 20  # per direction: 10,000 orders, far beyond a paper account's whole history
CURSORS = {'asc': 'after_order_id', 'desc': 'before_order_id'}  # the documented ID cursors (census._WALKS)
SOURCE = 'daily order census (lab.orders_census, receipted after_order_id/before_order_id walks, time walk fallback)'
_WARNED: dict = {}  # the UTC day whose failed read was logged


def directory() -> Path:
    from lab.trading import live
    return live.STATE_DIR / 'orders'


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _instant(s) -> datetime | None:
    return snapshot._instant(s)


def _walk(api, direction: str, first_at: str | None = None) -> list[tuple[dict, bytes]]:
    """One ID-cursor walk in ``direction``: ``[(receipt, body bytes), ...]`` in request order. Every page is a receipted
    GET through ``Alpaca.get_bytes``, stamped with its request time (the first page with ``first_at`` when given: the
    acquisition's ``B``, so the window is observed through it). The walk ends at an empty page after a short one
    (census's terminal page), at ``MAX_PAGES`` (census then says ``page_bound_exhausted``: unknown, never complete),
    or on a body that is not what the endpoint documents (raised: the day then has no file)."""
    out, cursor, prev_len, seen = [], None, None, set()
    for i in range(MAX_PAGES):
        params = {'status': 'all', 'nested': 'false', 'limit': LIMIT, 'direction': direction}
        if cursor is not None:
            params[CURSORS[direction]] = cursor
        requested_at = first_at if i == 0 and first_at else _iso(datetime.now(timezone.utc))
        status, body = api.get_bytes(ENDPOINT + '?' + urlencode(params))
        rec = census.receipt(ENDPOINT, params, requested_at, status, body)
        out.append((rec, body))
        if status != 200 or rec['parse'] != 'list':
            raise ValueError(f'orders: page {len(out)} {direction} is HTTP {status}, parse {rec["parse"]}')
        rows = census.parse_body(body)
        if not rows and prev_len is not None and prev_len < LIMIT:
            break
        prev_len = len(rows)
        if rows:
            ids = {r.get('id') for r in rows if isinstance(r, dict)}
            if cursor is not None and ids <= seen:   # the cursor did not advance: the same rows again (2026-10-21)
                log.warning('orders census: the %s cursor page after %s returned no new order; stopping at page %d',
                            direction, cursor, len(out))
                break
            seen |= ids
            cursor = rec['last_id']
            if cursor is None:
                raise ValueError('orders: a row lacks its id; the cursor cannot advance')
    return out


def _time_walk(api, until: str) -> list[tuple[dict, bytes]]:
    """The time-only fallback walk (``census.order_time_walk``): ``[(receipt, body bytes), ...]`` in request order.
    ``status=all``, ``nested=false``, ``limit``, ``direction=asc`` and ``until`` (exclusive, the acquisition's ``B``)
    fixed on every page, no ``after`` on the first (the account's first order: the lookback is undocumented, so the
    walk starts at the beginning), then ``after`` the last row's ``submitted_at``. Ends like the ID walks: an empty
    page after a short one, a page that returns no order the walk has not read (Alpaca answers ``after=<the last
    row's submitted_at>`` with that row again, rendered at microseconds where the plain page had nanoseconds, so
    advancing ``after`` to it only alternates the two renderings: twenty pages on 2026-10-24; census reads a short
    page followed by nothing new as terminal, ``order_time_walk``), ``MAX_PAGES``, or an ``after`` that would not
    advance (census then reports the boundary). Raises on a body that is not what the endpoint documents."""
    out, after, prev_len, seen = [], None, None, set()
    for _ in range(MAX_PAGES):
        params = {'status': 'all', 'nested': 'false', 'limit': LIMIT, 'direction': 'asc', 'until': until}
        if after is not None:
            params['after'] = after
        requested_at = _iso(datetime.now(timezone.utc))
        status, body = api.get_bytes(ENDPOINT + '?' + urlencode(params))
        rec = census.receipt(ENDPOINT, params, requested_at, status, body)
        out.append((rec, body))
        if status != 200 or rec['parse'] != 'list':
            raise ValueError(f'orders: time page {len(out)} is HTTP {status}, parse {rec["parse"]}')
        rows = census.parse_body(body)
        if not rows and prev_len is not None and prev_len < LIMIT:
            break
        if rows:
            ids = {r.get('id') for r in rows if isinstance(r, dict)}
            if after is not None and ids <= seen:   # the boundary row again (Alpaca, 2026-10-24): nothing after it
                log.warning('orders census: the time walk after %s returned no new order; stopping at page %d',
                            after, len(out))
                break
            seen |= ids
        prev_len = len(rows)
        if rows:
            last = rows[-1].get('submitted_at') if isinstance(rows[-1], dict) else None
            if not isinstance(last, str) or not last:
                raise ValueError('orders: a row lacks its submitted_at; the time walk cannot advance')
            if last == after:   # a page of orders sharing the `after` instant: advancing would skip them unseen
                log.warning('orders census: the time walk after %s returned no later order; stopping at page %d',
                            after, len(out))
                break
            after = last
    return out


def _pages(receipts: list[dict], bodies: dict[str, str]) -> tuple[list[dict], list[dict], list[dict]]:
    """The ascending and descending ID walk pages and the time walk pages (those with ``until``) from stored receipts
    and bodies (``census.page_from_receipt`` checks each body against its receipt's SHA-256; raises ``CensusError``
    on a mismatch or a missing body)."""
    asc, desc, time = [], [], []
    for rec in receipts:
        body = bodies.get(rec.get('sha256')) if isinstance(rec, dict) else None
        if body is None:
            raise census.CensusError('receipt_mismatch')
        page = census.page_from_receipt(rec, body.encode('utf-8'))
        params = rec.get('params') or {}
        (time if 'until' in params else desc if params.get('direction') == 'desc' else asc).append(page)
    return asc, desc, time


def _census(asc: list[dict], desc: list[dict], start: str, end: str, local_cids=None,
            local_cids_empty_reason: str | None = None, time: list[dict] | None = None) -> dict:
    """``census.order_census`` over the stored walks: the window ``[start, end)``, no declared lifetime (undocumented),
    the caller's attempts when stated, the time walk pages when the acquisition read them."""
    return census.order_census(asc, desc, max_pages=MAX_PAGES, window_start=start, window_end=end,
                               local_cids=local_cids, lifetime=None, local_cids_empty_reason=local_cids_empty_reason,
                               time_pages=time or None)


CONFLICTS_NAMED = 25  # conflicting ids the served source names (the rest are counted in the reason)


def conflict_fields(conflicts: Mapping) -> dict:
    """Per conflicting id, the fields whose values differ between its variants (census ``conflicts``:
    ``{id: [{record, ...}, ...]}``), sorted; the first ``CONFLICTS_NAMED`` ids, so the served source says what
    disagreed (a ``filled_qty`` that moved between the two walks, a payload the broker restated) without the
    payloads."""
    out = {}
    for rid in sorted(conflicts)[:CONFLICTS_NAMED]:
        records = [v.get('record') or {} for v in conflicts[rid] if isinstance(v, Mapping)]
        keys = set().union(*(r.keys() for r in records if isinstance(r, Mapping))) if records else set()
        out[str(rid)] = sorted(k for k in keys if len({json.dumps(r.get(k), sort_keys=True, default=str) for r in records}) > 1)
    return out


CONFLICT_VALUE_CHARS = 64


def conflict_values(conflicts: Mapping) -> dict:
    """Per conflicting id (the first ``CONFLICTS_NAMED``), each differing field with the distinct values its variants
    carry, in the order acquired, as text cut to ``CONFLICT_VALUE_CHARS``: what disagreed, so a reader of the served
    source can tell a restated timestamp from a moved fill without the stored bodies (2026-10-24: the field names
    alone could not say what ``source`` or ``created_at`` differed by)."""
    out = {}
    for rid, fields in conflict_fields(conflicts).items():
        records = [v.get('record') or {} for v in conflicts[rid] if isinstance(v, Mapping)]
        values = {}
        for field in fields:
            seen: list[str] = []
            for r in records:
                text = json.dumps(r.get(field), sort_keys=True, default=str)[:CONFLICT_VALUE_CHARS] if isinstance(r, Mapping) else 'null'
                if text not in seen:
                    seen.append(text)
            values[field] = seen
        out[rid] = values
    return out


def _summary(enum: dict) -> dict:
    sel = enum['selection']
    return {'status': enum['status'], 'reasons': enum['reasons'], 'proof': enum['proof'],
            'receipt_bound': enum['receipt_bound'], 'first_requested_at': enum['first_requested_at'],
            'jointly_missing_check': enum['jointly_missing_check'], 'missing_local_cids': enum['missing_local_cids'],
            'selection': {k: sel[k] for k in ('status', 'reasons', 'start', 'end', 'lookback', 'ids', 'unplaced', 'conflicted')},
            'earliest_reachable': enum['earliest_reachable'], 'walks': enum['walks']}


def take(api, window_start: str, now: datetime | None = None) -> dict:
    """One acquisition, read now: ``{day, as_of, account, window_start, window_end, rows, receipts, manifest, bodies,
    enumeration}``. ``as_of`` and ``window_end`` are ``now``, the first page's request time (an order submitted after
    it is not observed; every later page carries its own clock time). ``rows`` are the census's records (and every
    variant of a conflicting id, so the reconciliation sees the conflict), in id order. Raises on a failed read or a
    body that is not what the endpoint documents."""
    now = now or datetime.now(timezone.utc)
    end = _iso(now)
    read = _walk(api, 'asc', first_at=end)
    read += _walk(api, 'desc')
    receipts = [rec for rec, _ in read]
    bodies = {rec['sha256']: body.decode('utf-8', 'replace') for rec, body in read}
    asc, desc, _ = _pages(receipts, bodies)
    enum = _census(asc, desc, window_start, end)
    if any(enum['walks'][d]['status'] != 'terminated' for d in ('asc', 'desc')):
        read += _time_walk(api, end)   # the cursor stopped, or the page bound was hit: the time-only fallback
        receipts = [rec for rec, _ in read]
        bodies = {rec['sha256']: body.decode('utf-8', 'replace') for rec, body in read}
        asc, desc, time = _pages(receipts, bodies)
        enum = _census(asc, desc, window_start, end, time=time)
    rows = [enum['records'][rid] for rid in sorted(enum['records'])]
    rows += [v['record'] for rid in sorted(enum['conflicts']) for v in enum['conflicts'][rid]]
    return {'day': now.date().isoformat(), 'as_of': receipts[0]['requested_at'], 'account': ledger.STRATEGY,
            'window_start': window_start, 'window_end': end, 'rows': rows, 'receipts': receipts,
            'manifest': census.manifest(receipts), 'bodies': bodies, 'enumeration': _summary(enum)}


def path_for(day: str, root: Path | None = None) -> Path:
    return (root or directory()) / f'{day}.json'


def _files(root: Path) -> list[Path]:
    try:
        return sorted(p for p in root.glob('????-??-??.json') if p.is_file())
    except OSError:
        return []


def prune(root: Path | None = None, keep: int = KEEP) -> int:
    """Delete the oldest order files past ``keep``; the number deleted."""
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
    """The day's order census: the stored one when the UTC day already has a file, else one taken now and written
    (atomically, never over an existing file). ``opening`` is the day's opening snapshot (``snapshot.daily``'s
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
        acq = take(api, activities.after_from(opening or snapshot.opening(root=snapshots)), now)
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
    except Exception as e:  # noqa: BLE001 - the account job must not fail on its order census
        day = now.date().isoformat()
        if _WARNED.get('day') != day:  # once a day, not once per account read (every minute) until the file exists
            _WARNED['day'] = day
            log.warning('orders: no order census for %s: %s: %s', day, type(e).__name__, str(e)[:120])
        return None


def _load(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get('as_of') and isinstance(d.get('rows'), list) else None


RECEIPT_KEYS = activities.RECEIPT_KEYS


def _observable(attempts: Mapping, receipts: list[dict]) -> list[str]:
    """The attempts a stored read could have observed: those submitted before its first request (the earliest
    ``requested_at`` among its receipts), plus any whose time does not parse. Sorted cids."""
    times = [_instant(r.get('requested_at')) for r in receipts]
    first = min((t for t in times if t is not None), default=None)
    return sorted(c for c, at in attempts.items()
                  if isinstance(c, str) and c and (first is None or _instant(at) is None or _instant(at) < first))


def latest(start: str | None, end: str | None, root: Path | None = None, *, local_cids=None,
           local_cids_empty_reason: str | None = None) -> dict | None:
    """The newest stored acquisition read after ``start`` (a walk read before the window began observed none of its
    orders), in the reconciliation's ``orders`` source shape: ``{source, as_of, status, reason, rows, receipts,
    window_start, window_end, observed_through, file}``. ``status`` is ``complete`` only when the stored bodies match
    their receipts, the manifest its receipts, and ``census.order_census`` over ``[start, end)`` with the caller's
    ``local_cids`` is ``complete``; ``conflicts`` names each conflicting id's differing fields (``conflict_fields``)
    and ``conflict_values`` the distinct values they carry (``conflict_values``);
    the status is ``complete`` (both walks terminated and agree, every local attempt found, no conflict) and the
    read observed through ``end``; ``partial`` with census's reason otherwise (``local_attempts_not_supplied`` when
    no attempts are stated); ``unavailable`` when a body does not match its receipt or the manifest does not verify.
    None when nothing qualifies.

    ``local_cids`` is an iterable of cids (passed to census as given) or a mapping ``{cid: submitted_at}``
    (``lab.accounting.reconcile.local_attempts``): then an attempt submitted at or after the read's first request is left out,
    since the walks could not have observed it (its absence says nothing about them; the window's end past the read
    is already ``unknown``), an attempt whose time does not parse is kept (it may have reached the broker), and
    ``local_cids_empty_reason`` (the caller's statement that its attempt record covers the window) is handed to
    census only when the attempts left are none."""
    root = root or directory()
    since = _instant(start)
    for p in reversed(_files(root)):
        d = _load(p)
        if d is None:
            continue
        at = _instant(d['as_of'])
        if at is None or (since is not None and at <= since):
            continue
        receipts = [r for r in d.get('receipts') or [] if isinstance(r, dict)]
        out = {'source': SOURCE, 'as_of': d['as_of'], 'status': 'unavailable', 'reason': None, 'rows': d['rows'],
               'receipts': [{k: r.get(k) for k in RECEIPT_KEYS} for r in receipts],
               'window_start': d.get('window_start'), 'window_end': d.get('window_end'), 'observed_through': None,
               'file': p.name}
        m = d.get('manifest') if isinstance(d.get('manifest'), dict) else {}
        if not receipts or not census.verify_manifest(m) or m.get('receipts') != receipts:
            out['reason'] = 'orders_manifest_mismatch: the stored manifest does not match the stored receipts'
            return out
        try:
            asc, desc, time = _pages(receipts, d.get('bodies') or {})
        except census.CensusError as e:
            out['reason'] = f'orders_{e}: a stored body does not match its receipt'
            return out
        s, e = _instant(start), _instant(end)
        window = (_iso(s), _iso(e)) if s and e and e > s else (d.get('window_start'), d.get('window_end'))
        cids, why = local_cids, local_cids_empty_reason
        if isinstance(local_cids, Mapping):
            cids = _observable(local_cids, receipts)
            why = local_cids_empty_reason if not cids else None
        try:
            enum = _census(asc, desc, window[0], window[1], cids, why, time)
        except census.CensusError as err:
            out['status'], out['reason'] = 'partial', f'order_census:unknown: {err}'
            return out
        out['observed_through'] = enum['first_requested_at']
        out['conflicts'] = conflict_fields(enum['conflicts'])
        out['conflict_values'] = conflict_values(enum['conflicts'])
        through = _instant(enum['first_requested_at'])
        coverage, why = enum['status'], list(enum['reasons'])
        if coverage == 'complete' and not (s and e and through and through >= e):
            coverage = 'unknown'
            why.append(f"observed through {enum['first_requested_at']}; window {start} to {end}")
        if coverage == 'complete':
            out['status'] = 'complete'
        else:
            out['status'], out['reason'] = 'partial', f"order_census:{coverage}: {'; '.join(why)}"
        return out
    return None
