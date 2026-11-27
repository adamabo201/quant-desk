"""The broker's own daily cashflow of the strategy account, with a receipt (#2437, docs/operations/reconciliation.md).

Alpaca paper posts some cash journals (JNLC) that ``GET /v2/account/activities`` never serves, by type or unfiltered,
but that ``GET /v2/account/portfolio/history`` serves under ``cashflow.<type>``, one amount per daily bar (the
2026-10-22 residual on #372: a -2,067.46 JNLC reversing a +2,067.46 JNLC on the 2026-10-14 bar). This module makes
the account job read that series once per UTC day, after the activity stream: one GET (``timeframe=1D``,
``period=1M``, ``cashflow_types=ALL``) through ``lab.trading.live.Alpaca.get_bytes`` with a
``lab.accounting.census.receipt`` over the exact response bytes, stored beside the receipt.

It is evidence, never a source: ``lab.accounting.reconcile`` serves it beside the cash residual
(``cash.broker_cashflow``) and names a cashflow type the window's stream lacks, but it never enters an identity and
never changes a status or a verdict, because a residual is shown and never smoothed.

Bars: in the recorded response (tests/fixtures/alpaca_portfolio_history_cashflow_2026-10.json) every 1D bar is
stamped 00:00 UTC, Tuesday to Saturday: each closes the previous US trading day. The bar's day is the UTC date of its
stamp, and the reconciliation reads the bar of the day its window opens on: the JNLC of the bar stamped 2026-10-22
(20:00Z on the 21st in the 1H series) reached the broker's cash after that day's 00:00:57Z opening snapshot (#372).
There is no bar stamped on a Sunday or a Monday. These are observed provider facts, not documented ones.

Storage: ``<LAB_LIVE_DIR>/cashflow/<YYYY-MM-DD>.json``, one file per UTC day, written once, the newest ``KEEP`` kept.
Reads only: nothing is placed, cancelled or sized. ``daily`` never raises: a failed or malformed read leaves the day
without a file (the reconciliation then serves the evidence ``unavailable``, never zero), logged once per day."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from lab.accounting import census, ledger

log = logging.getLogger(__name__)

KEEP = 35  # files retained: five weeks, as the snapshots and the activity stream
ENDPOINT = '/v2/account/portfolio/history'
PARAMS = {'cashflow_types': 'ALL', 'period': '1M', 'timeframe': '1D'}
SOURCE = 'daily portfolio-history cashflow (lab.accounting.cashflow, one receipted GET)'
RECEIPT_KEYS = ('endpoint', 'params', 'requested_at', 'status', 'sha256', 'size')
_WARNED: dict = {}  # the UTC day whose failed read was logged


def directory() -> Path:
    from lab.trading import live
    return live.STATE_DIR / 'cashflow'


def _iso(t: datetime) -> str:
    return t.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def bars(doc) -> dict[str, dict[str, Decimal]]:
    """``{bar day: {cashflow type: amount}}`` from a parsed portfolio-history body (``census.parse_body``), every
    amount kept, zeros included. Raises ``ValueError`` (``cashflow_malformed:<code>``) when the body is not an
    object with a ``timestamp`` list of epoch seconds and a ``cashflow`` object whose every series is a list of
    numbers as long as ``timestamp``: a missing series is never read as zero."""
    if not isinstance(doc, dict):
        raise ValueError('cashflow_malformed:body_not_object')
    stamps, flows = doc.get('timestamp'), doc.get('cashflow')
    if not isinstance(stamps, list) or not all(isinstance(t, int) and not isinstance(t, bool) for t in stamps):
        raise ValueError('cashflow_malformed:timestamp_invalid')
    if not isinstance(flows, dict):
        raise ValueError('cashflow_malformed:cashflow_missing')
    days = [datetime.fromtimestamp(t, timezone.utc).date().isoformat() for t in stamps]
    if len(set(days)) != len(days):
        raise ValueError('cashflow_malformed:bar_day_repeated')
    out: dict[str, dict[str, Decimal]] = {d: {} for d in days}
    for typ, series in flows.items():
        if not isinstance(series, list) or len(series) != len(days):
            raise ValueError('cashflow_malformed:cashflow_series_length')
        for d, v in zip(days, series):
            if isinstance(v, bool) or not isinstance(v, (int, Decimal)):
                raise ValueError('cashflow_malformed:cashflow_amount_invalid')
            out[d][typ] = Decimal(v)
    return out


def take(api, now: datetime | None = None) -> dict:
    """One read, now: ``{day, as_of, account, receipt, body}``. Raises on a failed read or a malformed body."""
    now = now or datetime.now(timezone.utc)
    requested_at = _iso(now)
    status, body = api.get_bytes(ENDPOINT + '?' + urlencode(PARAMS))
    rec = census.receipt(ENDPOINT, PARAMS, requested_at, status, body)
    if status != 200 or rec['parse'] != 'object':
        raise ValueError(f'cashflow: HTTP {status}, parse {rec["parse"]}')
    bars(census.parse_body(body))
    return {'day': now.date().isoformat(), 'as_of': requested_at, 'account': ledger.STRATEGY, 'receipt': rec,
            'body': body.decode('utf-8')}


def path_for(day: str, root: Path | None = None) -> Path:
    return (root or directory()) / f'{day}.json'


def _files(root: Path) -> list[Path]:
    try:
        return sorted(p for p in root.glob('????-??-??.json') if p.is_file())
    except OSError:
        return []


def prune(root: Path | None = None, keep: int = KEEP) -> int:
    """Delete the oldest files past ``keep``; the number deleted."""
    files = _files(root or directory())
    n = 0
    for p in files[:max(0, len(files) - keep)]:
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def daily(api, now: datetime | None = None, root: Path | None = None) -> dict | None:
    """The day's read: the stored one when the UTC day already has a file, else one taken now and written
    (atomically, never over an existing file). Never raises; None when the day has none and the read or write failed,
    which is logged once per day."""
    now = now or datetime.now(timezone.utc)
    root = root or directory()
    target = path_for(now.date().isoformat(), root)
    try:
        if target.exists():
            return json.loads(target.read_text())
        if not getattr(api, 'configured', False):
            return None
        acq = take(api, now)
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
    except Exception as e:  # noqa: BLE001 - the account job must not fail on its cashflow read
        day = now.date().isoformat()
        if _WARNED.get('day') != day:
            _WARNED['day'] = day
            log.warning('cashflow: no portfolio-history cashflow for %s: %s: %s', day, type(e).__name__, str(e)[:120])
        return None


def latest(root: Path | None = None) -> dict | None:
    """The newest stored read as the reconciliation's ``cashflow`` evidence: ``{source, as_of, status, reason,
    receipt, bars, file}``, ``bars`` as ``bars()`` gives them. ``complete`` when the stored body matches its receipt
    (SHA-256, HTTP 200) and is the documented shape; ``unavailable`` with the reason otherwise (never an empty series).
    None when nothing is stored."""
    root = root or directory()
    for p in reversed(_files(root)):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not isinstance(d.get('receipt'), dict) or not isinstance(d.get('body'), str):
            continue
        rec = d['receipt']
        out = {'source': SOURCE, 'as_of': d.get('as_of'), 'status': 'unavailable', 'reason': None,
               'receipt': {k: rec.get(k) for k in RECEIPT_KEYS}, 'bars': {}, 'file': p.name}
        body = d['body'].encode('utf-8')
        if rec.get('status') != 200 or hashlib.sha256(body).hexdigest() != rec.get('sha256'):
            out['reason'] = 'cashflow_receipt_mismatch: the stored body does not match its receipt'
            return out
        try:
            out['bars'] = bars(census.parse_body(body))
        except ValueError as e:  # census.CensusError is one
            out['reason'] = str(e) if str(e).startswith('cashflow_malformed') else f'cashflow_malformed:{e}'
            return out
        out['status'] = 'complete'
        return out
    return None
