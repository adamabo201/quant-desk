"""The daily census of the crypto venue's own order record, against the desk's attempts (#2839,
docs/operations/reconciliation.md "The crypto venue's order census").

Since 2026-10-28 the crypto sleeves trade on Bybit demo spot (``CRYPTO_VENUE=bybit``, ADR 0010) and
``lab.trading.live._send`` records each of those orders in the attempt record (``fill_splits.jsonl``) with
``venue: bybit`` (``lab.accounting.fill_nav.record_split``). The Alpaca order census leaves them out
(``lab.accounting.reconcile._other_venue``); this module checks them against the venue that answered them.

Acquisition (``daily``, from the account job right after the Alpaca order census, so after the day's opening snapshot):
once per UTC day, while ``CRYPTO_VENUE`` is ``bybit`` and its demo keys are set, two cursor walks through the venue
adapter (``lab.venues.ccxt_venue.CcxtVenue.order_record_page``; GETs only): ``GET /v5/order/realtime`` (open orders)
and ``GET /v5/order/history`` with ``startTime`` ``SPAN`` before the first request and ``endTime`` at it (closed
orders), ``category=spot``, ``limit`` 50, each to a reply with no ``nextPageCursor`` or no rows within ``MAX_PAGES``
pages (else ``page_bound_exhausted``; a cursor seen twice is ``cursor_fixed_point``). Every page's exact bytes are
stored with a ``lab.accounting.census.receipt`` and the manifest over all, under
``<LAB_LIVE_DIR>/venue_orders/bybit/<day>.json``, ``KEEP`` days kept, written once. The first stored read also writes
``since.json`` (never pruned): the census begins there. A failed read writes nothing, is logged once a day, is retried
at most every ``RETRY`` and never raises into the account job.

Bybit's retention (docs/v5/order/order-list and docs/v5/demo, read 2026-11-25): demo orders are kept 7 days; an order
cancelled, rejected or deactivated with no fill can be queried for 24 hours only; one with a fill for 7 days. So an
attempt is provably missing only when a complete read started within ``UNFILLED_KEPT`` (24 hours) of it; an older one
the read lacks may have been a cancelled order that aged out: ``beyond_retention``, never ``missing`` and never found.

Judgement (``judge``, called by ``lab.accounting.reconcile.record_settled_day`` for the settled day's window): the
Bybit attempts submitted in ``[start, end)`` (``attempts``), against every stored read whose first request is at or
after ``end``. An attempt is found when the venue holds an order with its client id (``orderLinkId``, the adapter's
``client_id`` of the desk's cid) or its recorded order id. Its status:

- ``complete``: every attempt with an order id was found, and no request that raised (no order id) is at the venue;
- ``partial``: ``attempt_missing:<n>`` (an accepted attempt absent from a complete read taken within 24 hours of it:
  a break, named under ``missing``), ``beyond_retention:<n>``, ``read_incomplete:<n>`` (no complete read covers it),
  ``raised_but_at_venue:<n>`` (the desk recorded a raise, the venue holds the order);
- ``unavailable``: the attempt record is absent or unreadable, or attempts exist and no read after ``end`` is stored
  (or none matches its receipts).

A request that raised and is absent agrees with the venue (counted as ``raised_absent``). Orders the venue holds that
no attempt names (``unrecorded``, e.g. execution probes, which are sent apart) are counted, never a status. Days whose
window starts before ``since.json`` are not judged (``None``): the census never rewrites or blesses a day it did not see.
While ``GATES_CLEAN`` is False (now) the source is report-only: shown on the verdict, never in its ``status`` or ``clean``.

Read-only: nothing here places, cancels, amends or sizes an order, or writes a ledger, journal or fill record."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.accounting import census, ledger, snapshot

log = logging.getLogger(__name__)

VENUE = 'bybit'
CATEGORY = 'spot'
HISTORY, REALTIME = '/v5/order/history', '/v5/order/realtime'
ENDPOINTS = (REALTIME, HISTORY)
LIMIT = 50  # Bybit's largest page
MAX_PAGES = 40  # per endpoint: 2,000 orders in SPAN, far beyond the crypto sleeves' few a day
SPAN = timedelta(hours=72)  # the history read's startTime before its first request (Bybit allows 7 days)
UNFILLED_KEPT = timedelta(hours=24)  # Bybit: a cancelled, rejected or deactivated order with no fill, queryable 24 hours
KEPT = timedelta(days=7)  # Bybit demo: orders are kept 7 days
KEEP = 35  # read files retained, as the Alpaca order census
RETRY = timedelta(minutes=15)  # a failed read is retried at most this often (the account job runs every minute)
NAMED = 25  # missing attempts the source names; the rest are counted
SINCE_FILE = 'since.json'
SOURCE = ('daily Bybit demo order census (lab.accounting.venue_census: receipted cursor walks of GET /v5/order/realtime '
          'and /v5/order/history, category=spot)')
KEY = f'{VENUE}_orders'  # the source's name in a settled day's ``sources``
# Report-only (risk review of #3641): the kept verdict shows the source but its ``status`` and ``clean`` ignore it. Turning
# this on is its own risk-reviewed PR, once #3643 has a recorded Bybit reply and 14 settled days in a row are complete.
GATES_CLEAN = False
_WARNED: dict = {}
_LAST_TRY: dict = {}


def directory(venue: str = VENUE) -> Path:
    from lab.trading import live
    return live.STATE_DIR / 'venue_orders' / venue


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def _from_ms(v) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(str(v)) / 1000, timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _walk(venue, endpoint: str, first: datetime, start: datetime, stamp: bool) -> tuple[list, dict]:
    """One cursor walk: ``([(receipt, body bytes), ...], {status, pages})``. Raises on a failed GET or a reply that
    is not the documented shape (the day then has no file)."""
    out, cursor, seen, status = [], None, set(), 'page_bound_exhausted'
    for i in range(MAX_PAGES):
        params: dict = {'category': CATEGORY, 'limit': LIMIT}
        if endpoint == HISTORY:
            params.update(startTime=_ms(start), endTime=_ms(first))
        if cursor:
            params['cursor'] = cursor
        requested_at = _iso(first) if stamp and i == 0 else _iso(datetime.now(timezone.utc))
        reply, body = venue.order_record_page(endpoint, params)
        out.append((census.receipt(endpoint, params, requested_at, 200, body), body))
        result = reply.get('result') if isinstance(reply.get('result'), dict) else None
        if result is None or not isinstance(result.get('list'), list):
            raise ValueError(f'{endpoint}: page {i + 1} has no result.list')
        nxt = result.get('nextPageCursor') or ''
        if not result['list'] or not nxt:
            status = 'terminated'
            break
        if nxt in seen:
            status = 'cursor_fixed_point'
            break
        seen.add(nxt)
        cursor = nxt
    return out, {'status': status, 'pages': len(out)}


def take(venue, now: datetime | None = None) -> dict:
    """One read of the venue's order record, now: ``{venue, category, day, as_of, read_start, read_end, walks, receipts,
    manifest, bodies}``. ``as_of`` is the first request's time; ``read_start`` the history walk's ``startTime``."""
    first = now or datetime.now(timezone.utc)
    start = first - SPAN
    read, walks = [], {}
    for i, ep in enumerate(ENDPOINTS):
        pages, walks[ep] = _walk(venue, ep, first, start, stamp=i == 0)
        read += pages
    receipts = [rec for rec, _ in read]
    return {'venue': VENUE, 'category': CATEGORY, 'day': first.date().isoformat(), 'as_of': receipts[0]['requested_at'],
            'read_start': _iso(start), 'read_end': _iso(first), 'walks': walks, 'receipts': receipts,
            'manifest': census.manifest(receipts),
            'bodies': {rec['sha256']: body.decode('utf-8', 'replace') for rec, body in read}}


def _files(root: Path) -> list[Path]:
    try:
        return sorted(p for p in root.glob('????-??-??.json') if p.is_file())
    except OSError:
        return []


def _write_once(target: Path, doc: dict) -> None:
    tmp = target.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(doc, separators=(',', ':')))
    try:
        os.link(tmp, target)  # another process wrote it first: theirs stands
    except FileExistsError:
        pass
    finally:
        tmp.unlink(missing_ok=True)


def daily(now: datetime | None = None, root: Path | None = None, venue=None) -> dict | None:
    """The day's read: the stored one when the UTC day has a file, else one taken now and written once (and
    ``since.json`` on the first). Only while ``CRYPTO_VENUE`` is ``bybit`` (or a ``venue`` is given) and the venue is
    configured. Never raises: None when there is no read, logged once a day; a failed read is retried after ``RETRY``."""
    now = now or datetime.now(timezone.utc)
    root = root or directory()
    target = root / f'{now.date().isoformat()}.json'
    try:
        if target.exists():
            return json.loads(target.read_text())
        if venue is None:
            from lab.trading import live
            if live.CRYPTO_VENUE != VENUE:
                return None
        last = _LAST_TRY.get(str(root))
        if last is not None and timedelta(0) <= now - last < RETRY:
            return None
        _LAST_TRY[str(root)] = now
        if venue is None:
            from lab.venues import get as get_venue, missing_credentials
            if missing_credentials(VENUE):
                raise RuntimeError(f'{VENUE} demo keys are not set')
            venue = get_venue(VENUE, kind=CATEGORY)
        if not getattr(venue, 'configured', False):
            raise RuntimeError(f'{VENUE} venue not configured')
        acq = take(venue, now)
        root.mkdir(parents=True, exist_ok=True)
        _write_once(target, acq)
        if not (root / SINCE_FILE).exists():
            _write_once(root / SINCE_FILE, {'venue': VENUE, 'since': acq['as_of']})
        for p in _files(root)[:-KEEP]:
            p.unlink(missing_ok=True)
        return json.loads(target.read_text())
    except Exception as e:  # noqa: BLE001 - the account job must not fail on the venue census
        day = now.date().isoformat()
        if _WARNED.get('day') != day:
            _WARNED['day'] = day
            log.warning('venue census: no %s order census for %s: %s: %s', VENUE, day, type(e).__name__, str(e)[:120])
        return None


def since(root: Path | None = None) -> datetime | None:
    """When the census began (``since.json``), or None before its first read."""
    try:
        d = json.loads(((root or directory()) / SINCE_FILE).read_text())
    except (OSError, ValueError):
        return None
    return snapshot._instant(d.get('since')) if isinstance(d, dict) else None


def _rows(d: dict) -> list[dict] | None:
    """The order rows of a stored read, from its bodies checked against their receipts and the manifest; None when
    anything does not match."""
    receipts = [r for r in d.get('receipts') or [] if isinstance(r, dict)]
    m = d.get('manifest') if isinstance(d.get('manifest'), dict) else {}
    if not receipts or not census.verify_manifest(m) or m.get('receipts') != receipts:
        return None
    bodies, rows = d.get('bodies') or {}, []
    for rec in receipts:
        text = bodies.get(rec.get('sha256'))
        if not isinstance(text, str):
            return None
        try:
            census.page_from_receipt(rec, text.encode())
        except census.CensusError as e:
            if str(e) != 'page_not_list':  # Bybit's body is an object: only the hash is checked here
                return None
        reply = json.loads(text)
        rows += [r for r in ((reply.get('result') or {}).get('list') or []) if isinstance(r, dict)]
    return rows


def attempts(start: str, end: str, splits: Path | None = None, venue: str = VENUE) -> list[dict] | None:
    """The desk's attempts on ``venue`` submitted in ``[start, end)`` (an unreadable time is kept), one per cid (the
    first), from ``fill_splits.jsonl`` read-only: only lines that name ``venue`` (``fill_nav.record_split``, since
    #2839). None when the window does not parse or the record is absent or unreadable (absent is not empty)."""
    s, e = snapshot._instant(start), snapshot._instant(end)
    if s is None or e is None:
        return None
    splits = Path(splits) if splits is not None else ledger.DB.parent / 'fill_splits.jsonl'
    try:
        if not splits.exists():
            return None
        records = ledger.split_records(splits)
    except Exception:  # noqa: BLE001
        log.exception('venue census: the order attempt record could not be read')
        return None
    out, seen = [], set()
    for r in records:
        cid = r.get('cid')
        if r.get('venue') != venue or not isinstance(cid, str) or not cid or cid in seen:
            continue
        t = snapshot._instant(r.get('submitted_at'))
        if t is None or s <= t < e:
            seen.add(cid)
            out.append(r)
    return out


def _venue_cid(cid: str) -> str:
    from lab.venues import make_client_id
    from lab.venues.ccxt_venue import CLIENT_ID
    return make_client_id(cid, *CLIENT_ID[VENUE])


def judge(start: str, end: str, splits: Path | None = None, root: Path | None = None) -> dict | None:
    """The census for a settled day's window ``[start, end)`` as a reconciliation source (module doc), or None when
    the window starts before the census began (``since``): that day is judged as it was before. Pure over the stored
    files; raises nothing a stored file can cause."""
    root = root or directory()
    began = since(root)
    s, e = snapshot._instant(start), snapshot._instant(end)
    if began is None or s is None or e is None or s < began:
        return None
    out = {'source': SOURCE, 'venue': VENUE, 'as_of': None, 'status': 'unavailable', 'reason': None, 'file': None,
           'attempts': 0, 'found': 0, 'missing': [], 'missing_n': 0, 'beyond_retention': 0, 'read_incomplete': 0,
           'raised_absent': 0, 'raised_but_at_venue': [], 'unrecorded': None}
    att = attempts(start, end, splits)
    if att is None:
        out['reason'] = 'attempts_not_supplied: the attempt record (fill_splits.jsonl) is absent or unreadable'
        return out
    out['attempts'] = len(att)
    reads, bad = [], 0
    for p in _files(root):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            bad += 1
            continue
        at = snapshot._instant(d.get('as_of')) if isinstance(d, dict) else None
        if at is None or at < e:
            continue
        rows = _rows(d)
        if rows is None:
            bad += 1
            continue
        walks = d.get('walks') or {}
        reads.append({'file': p.name, 'as_of': at, 'start': snapshot._instant(d.get('read_start')), 'rows': rows,
                      'complete': all((walks.get(ep) or {}).get('status') == 'terminated' for ep in ENDPOINTS)})
    if not reads:
        if not att:
            out.update(status='complete', reason=f'no {VENUE} order attempt in the window; no read needed')
            return out
        out['reason'] = (f'no {VENUE} order census read at or after the window end {end} is stored'
                         + (f'; {bad} stored read(s) do not match their receipts' if bad else ''))
        return out
    reads.sort(key=lambda r: r['as_of'])
    out.update(as_of=_iso(reads[0]['as_of']), file=reads[0]['file'])
    links = {str(r.get('orderLinkId')) for rd in reads for r in rd['rows'] if r.get('orderLinkId')}
    oids = {str(r.get('orderId')) for rd in reads for r in rd['rows'] if r.get('orderId')}
    missing, raised_at, ours = [], [], set()
    for a in att:
        vcid, oid = _venue_cid(a['cid']), a.get('order_id')
        ours.add(vcid)
        hit = vcid in links or (oid not in (None, '') and str(oid) in oids)
        if hit:
            out['found'] += 1
            if oid in (None, ''):
                raised_at.append(a['cid'])
            continue
        if oid in (None, ''):  # the request raised and the venue holds no order: the two agree
            out['raised_absent'] += 1
            continue
        t = snapshot._instant(a.get('submitted_at'))
        covering = [rd for rd in reads if rd['complete'] and t is not None and rd['start'] is not None and rd['start'] <= t]
        if any(rd['as_of'] - t <= UNFILLED_KEPT for rd in covering):
            missing.append({k: a.get(k) for k in ('cid', 'order_id', 'submitted_at', 'symbol', 'side', 'status')})
        elif covering:
            out['beyond_retention'] += 1
        else:
            out['read_incomplete'] += 1
    first = reads[0]
    out['unrecorded'] = sum(1 for r in first['rows'] if (t := _from_ms(r.get('createdTime'))) is not None and s <= t < e
                            and str(r.get('orderLinkId') or '') not in ours)
    out['missing'], out['missing_n'] = missing[:NAMED], len(missing)
    out['raised_but_at_venue'] = raised_at[:NAMED]
    why = [f'{k}:{n}' for k, n in (('attempt_missing', len(missing)), ('beyond_retention', out['beyond_retention']),
                                    ('read_incomplete', out['read_incomplete']), ('raised_but_at_venue', len(raised_at))) if n]
    out['status'] = 'partial' if why else 'complete'
    out['reason'] = '; '.join(why) or None
    return out
