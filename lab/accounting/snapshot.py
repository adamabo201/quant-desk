"""The daily opening snapshot of the strategy account, with receipts (#372, docs/operations/reconciliation.md).

The account job reads the strategy account every minute and keeps only its latest read, so the reconciliation had
no opening snapshot: every position identity (closing qty = opening qty + fills + journals + splits) was
``unavailable``. This module stores one snapshot per UTC day, taken at the first current account read of the day:
cash from ``GET /v2/account`` and every position's signed qty from ``GET /v2/positions``, each read as its exact
response bytes with a ``lab.accounting.census.receipt`` (endpoint, params, request time, HTTP status, SHA-256 of the bytes), the
bytes themselves next to the receipts so ``census.page_from_receipt`` can check them later, and the acquisition
manifest over the two receipts (``census.manifest``).

Storage: ``<LAB_LIVE_DIR>/snapshots/<YYYY-MM-DD>.json``, one file per UTC day, written once (a later read of the same
day never replaces it), the newest ``KEEP`` days retained. ``opening(before)`` serves the newest snapshot whose
``as_of`` is before the closing read, in the reconciliation's ``opening`` shape, and ``None`` when there is none.

Reads only: two GETs through ``lab.trading.live.Alpaca.get_bytes`` (the account client's own wire and guards), and nothing
is placed, cancelled or sized. ``daily`` never raises: a failed read or write leaves the
day without a snapshot (the reconciliation then says so) and the account job unaffected."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from lab.accounting import census, ledger

log = logging.getLogger(__name__)

KEEP = 35  # snapshot files retained: five weeks of daily openings
ACCOUNT = '/v2/account'
POSITIONS = '/v2/positions'
SOURCE = 'daily opening snapshot (lab.snapshot, receipted)'
# The account body's other balances, served beside ``cash`` so a cash residual can be read against what else moved
# between the two snapshots (Alpaca's own field names; a field the body lacks is None).
ACCOUNT_FIELDS = ('equity', 'last_equity', 'long_market_value', 'short_market_value', 'accrued_fees',
                  'pending_transfer_in', 'pending_transfer_out', 'buying_power', 'non_marginable_buying_power')
_WARNED: dict = {}  # the UTC day whose failed read was logged


def directory() -> Path:
    from lab.trading import live
    return live.STATE_DIR / 'snapshots'


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _read(api, endpoint: str, now: datetime) -> tuple[dict, bytes]:
    """One receipted GET through the account client's own wire (``Alpaca.get_bytes``: the same headers and guards
    as every other read): ``(receipt, body bytes)``. The receipt is over the exact bytes the broker returned."""
    requested_at = _iso(now)
    status, body = api.get_bytes(endpoint)
    return census.receipt(endpoint, {}, requested_at, status, body, id_key='asset_id'), body


def take(api, now: datetime | None = None) -> dict:
    """One snapshot, read now: ``{as_of, cash, positions: [{symbol, qty}], receipts, manifest, bodies}``. ``as_of``
    is the account read's request time (a snapshot reflects an unknown instant between request and response:
    lab.accounting.census). Raises on a failed read or a body that is not what the endpoint documents."""
    now = now or datetime.now(timezone.utc)
    account_receipt, account_body = _read(api, ACCOUNT, now)
    positions_receipt, positions_body = _read(api, POSITIONS, datetime.now(timezone.utc))
    account = census.parse_body(account_body)
    positions = census.parse_body(positions_body)
    if not isinstance(account, dict) or account.get('cash') in (None, '') or not isinstance(positions, list):
        raise ValueError('snapshot: the account or positions body is not what the endpoint documents')
    rows = []
    for p in positions:
        if not isinstance(p, dict) or not p.get('symbol') or p.get('qty') in (None, ''):
            raise ValueError('snapshot: a position row lacks its symbol or qty')
        rows.append({'symbol': str(p['symbol']), 'qty': str(p['qty'])})
    receipts = [account_receipt, positions_receipt]
    return {'as_of': account_receipt['requested_at'], 'account': ledger.STRATEGY, 'cash': str(account['cash']),
            'positions': rows, 'receipts': receipts, 'manifest': census.manifest(receipts),
            'bodies': {account_receipt['sha256']: account_body.decode('utf-8', 'replace'),
                       positions_receipt['sha256']: positions_body.decode('utf-8', 'replace')}}


def path_for(day: str, root: Path | None = None) -> Path:
    return (root or directory()) / f'{day}.json'


def _files(root: Path) -> list[Path]:
    try:
        return sorted(p for p in root.glob('????-??-??.json') if p.is_file())
    except OSError:
        return []


def prune(root: Path | None = None, keep: int = KEEP) -> int:
    """Delete the oldest snapshot files past ``keep``; the number deleted."""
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


def daily(api, now: datetime | None = None, root: Path | None = None) -> dict | None:
    """The day's opening snapshot: the stored one when the UTC day already has a file, else one taken now and written
    (atomically, never over an existing file). Never raises; None when the day has none and the read or write
    failed, which is logged."""
    now = now or datetime.now(timezone.utc)
    root = root or directory()
    target = path_for(now.date().isoformat(), root)
    try:
        if target.exists():
            return json.loads(target.read_text())
        if not getattr(api, 'configured', False):
            return None
        snap = take(api, now)
        root.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(snap, separators=(',', ':')))
        try:
            os.link(tmp, target)  # fails when another process wrote the day first: theirs stands
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
        prune(root)
        return json.loads(target.read_text())
    except Exception as e:  # noqa: BLE001 - the account job must not fail on its snapshot
        day = now.date().isoformat()
        if _WARNED.get('day') != day:  # once a day, not once per account read (every minute) until the file exists
            _WARNED['day'] = day
            log.warning('snapshot: no opening snapshot for %s: %s: %s', day, type(e).__name__, str(e)[:120])
        return None


def _instant(s) -> datetime | None:
    """An ISO time as an aware instant (``Z`` or an offset; a naive time is UTC), None when it does not parse: the
    snapshot stamps ``Z`` with milliseconds and the account job's ``asOf`` ``+00:00`` with microseconds, so the
    "before the closing read" test compares instants, never text."""
    if not isinstance(s, str):
        return None
    try:
        t = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _load(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get('as_of') and isinstance(d.get('positions'), list) else None


def verified(snap: dict) -> bool:
    """True when every stored body matches its receipt's SHA-256 and the manifest matches its receipts."""
    receipts = snap.get('receipts') or []
    bodies = snap.get('bodies') or {}
    for rec in receipts:
        body = bodies.get(rec.get('sha256')) if isinstance(rec, dict) else None
        if body is None or hashlib.sha256(body.encode('utf-8')).hexdigest() != rec.get('sha256'):
            return False
    return bool(receipts) and census.verify_manifest(snap.get('manifest') or {})


def account_fields(snap: dict) -> dict | None:
    """``ACCOUNT_FIELDS`` of the snapshot's stored account body as decimal text (None each when the body lacks the
    field); None when the body is missing, does not match its receipt's hash or is not the account object."""
    bodies = snap.get('bodies') or {}
    rec = next((r for r in snap.get('receipts') or [] if isinstance(r, dict) and r.get('endpoint') == ACCOUNT), None)
    body = bodies.get(rec.get('sha256')) if rec else None
    if not isinstance(body, str) or hashlib.sha256(body.encode('utf-8')).hexdigest() != rec.get('sha256'):
        return None
    try:
        account = census.parse_body(body.encode('utf-8'))
    except census.CensusError:
        return None
    if not isinstance(account, dict):
        return None
    return {k: (str(account[k]) if account.get(k) not in (None, '') else None) for k in ACCOUNT_FIELDS}


def opening(before: str | None = None, root: Path | None = None) -> dict | None:
    """The newest stored snapshot whose ``as_of`` is before ``before`` (an ISO time, compared as an instant; None: the
    newest of all), in the
    reconciliation's ``opening`` shape: ``{source, as_of, status, reason, cash, positions, account, rows, receipts}``.
    ``status`` is ``complete`` when the bodies match their receipts, else ``unavailable`` with the reason. None when
    no snapshot qualifies."""
    root = root or directory()
    limit = _instant(before) if before else None
    for p in reversed(_files(root)):
        snap = _load(p)
        if snap is None:
            continue
        at = _instant(snap['as_of'])
        if at is None or (limit is not None and at >= limit):
            continue
        ok = verified(snap)
        return {'source': SOURCE, 'as_of': snap['as_of'], 'status': 'complete' if ok else 'unavailable',
                'reason': None if ok else 'snapshot_receipt_mismatch: a stored body does not match its receipt',
                'cash': snap.get('cash'), 'positions': snap['positions'], 'account': account_fields(snap), 'rows': [],
                'receipts': [{k: r.get(k) for k in ('endpoint', 'requested_at', 'status', 'sha256', 'row_count')}
                             for r in snap.get('receipts') or []], 'file': p.name}
    return None
