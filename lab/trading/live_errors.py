"""broker_error, _submitted, _raised, submission_errors and more: moved out of lab/trading/live.py (the split plan,
#2491). lab/trading/live.py binds every name here back."""
from __future__ import annotations

from lab.trading import decision_trace
import json
import logging
import re
import urllib.request

log = logging.getLogger('lab.trading.live')


RECONCILE_HISTORY = 50  # journal['reconcile_runs']: the newest reconcile reports that sent an order (display only)


def broker_error(e: BaseException) -> str:
    """A failed submission as one line: ``HTTP <code>: <message>`` for an HTTP answer, with the broker's own message
    (Alpaca's JSON ``message``, else a plain-text body, else the reason phrase), or ``<Error>: <text>`` for any other
    failure. ``str(HTTPError)`` is only the status line ('HTTP Error 403: Forbidden'), so without this the broker's
    reason was lost. The request's URL and headers are never included. At most ERROR_MAX characters; never raises."""
    try:
        if isinstance(e, urllib.error.HTTPError):
            try:
                raw = e.read(4096)
                body = raw.decode('utf-8', 'replace').strip() if isinstance(raw, bytes) else ''
            except Exception:
                body = ''
            try:
                doc = json.loads(body) if body else None
                text = str(doc.get('message') or '') if isinstance(doc, dict) else ''
            except ValueError:
                text = body if '<' not in body else ''  # a plain-text answer; an HTML error page is not a message
            out = f'HTTP {e.code}: {text or e.reason or ""}'
        else:
            out = f'{type(e).__name__}: {e}'
        return re.sub(r'\s+', ' ', out).strip()[:live.ERROR_MAX]
    except Exception:
        return f'{type(e).__name__}: error text unavailable'[:live.ERROR_MAX]


def _submitted(order) -> bool:
    """Whether a session report's order went to the broker (a ``result`` came back or the request raised); a plan's order
    and a restore-fence hold did not."""
    return isinstance(order, dict) and bool(order.get('result')) and not str(order['result']).startswith('withheld')


def _raised(order) -> bool:
    """Whether a submitted order's request raised (``result`` 'error: …'): no broker status came back."""
    return _submitted(order) and str(order['result']).startswith('error')


def submission_errors(orders) -> list[dict]:
    """The orders of a session report whose submission raised, in order, each ``{symbol, side, qty, notional,
    client_order_id, http, status, error}``. ``status`` is ``rejected`` when the broker answered HTTP 4xx (other than
    "this client id exists"): it refused the order, so none exists. It is ``unknown`` when no such answer came back (a
    timeout, a dropped connection, a 5xx, any other exception) or the broker reported the client id exists: the
    order may or may not exist, and the fill book settles it from the broker's order list. An unknown outcome is never a
    rejection and never a success. ``http`` is the HTTP status that came back (null: none did); ``error`` the broker's
    message (``broker_error``; a report written before #795 has only the exception's text, e.g. 'HTTP Error 403:
    Forbidden'). Never raises."""
    out = []
    for o in orders if isinstance(orders, list) else []:
        try:
            if not _raised(o):
                continue
            sub = decision_trace.submission(o)
            own = o.get('error')
            text = own if isinstance(own, str) and own else str(o['result']).partition(': ')[2] or str(o['result'])
            text = re.sub(r'\s+', ' ', text).strip()[:live.ERROR_MAX]
            low = text.lower()
            exists = 'must be unique' in low or 'duplicate' in low or 'already exist' in low
            out.append({'symbol': o.get('symbol'), 'side': o.get('side'), 'qty': o.get('qty'), 'notional': o.get('notional'),
                        'client_order_id': o.get('client_order_id'), 'http': sub['http_status'],
                        'status': 'rejected' if sub['result'] == 'refused' and not exists else 'unknown', 'error': text})
        except Exception:
            log.exception('submission_errors: an order not read; the report is unchanged')
    return out


def run_summary(run) -> dict:
    """What a session report's submissions came to: ``attempted`` (orders sent to the broker), ``accepted`` (a broker
    status came back; not a fill: fills are only in the broker's order list), and ``rejected`` and ``unknown``
    (``submission_errors`` by ``status``). ``attempted`` = ``accepted`` + len(``rejected``) + len(``unknown``). A plan that
    sent nothing attempted 0. Never raises."""
    try:
        sent = [o for o in (run.get('orders') or []) if _submitted(o)] if isinstance(run, dict) else []
        errors = submission_errors(sent)
        return {'attempted': len(sent), 'accepted': sum(not _raised(o) for o in sent),
                'rejected': [r for r in errors if r['status'] == 'rejected'],
                'unknown': [r for r in errors if r['status'] == 'unknown']}
    except Exception:
        log.exception('run_summary: report not read')
        return {'attempted': None, 'accepted': None, 'rejected': None, 'unknown': None}


def last_submit_error(runs, symbol: str, side: str | None) -> dict | None:
    """The newest submission of a ``side`` order in ``symbol`` among the journal's session reports (``journal['runs']``),
    when it raised: its ``submission_errors`` row (``status`` rejected or unknown) with the report's ``run`` id and
    ``at``. None when that newest submission was accepted, or none was made. Never raises."""
    try:
        for run in reversed(runs if isinstance(runs, list) else []):
            orders = run.get('orders') if isinstance(run, dict) else None
            for o in reversed(orders if isinstance(orders, list) else []):
                if _submitted(o) and o.get('symbol') == symbol and o.get('side') == side:
                    rows = submission_errors([o])
                    return {**rows[0], 'run': run.get('id'), 'at': run.get('at')} if rows else None
    except Exception:
        log.exception('last_submit_error: runs not read for %s', symbol)
    return None


def reconcile_history(kept, report, cap: int = RECONCILE_HISTORY) -> list | None:
    """``journal['reconcile_runs']`` with a reconcile ``report`` added: the newest ``cap`` reconcile reports that sent at
    least one order to the broker (``_submitted``), oldest first, each a plain-JSON copy without ``ai_ideas``. None when
    ``report`` sent none or cannot be copied: then nothing is stored. Display only (``/api/desk``
    ``accounts.recent_reconciles``): a refused reconcile order never reaches the broker's order list, and the reconciler's
    reports never go into ``journal['runs']`` or ``journal['last']``, which the sessions, the fence's order census, the
    crypto session check, the sleeve history, the evidence and ``last_submit_error`` read. ``_run`` stores it only where
    it already saves the journal (an executed reconcile), after every order went out. Pure: no I/O, and ``kept`` and
    ``report`` are not changed. Never raises."""
    try:
        if not isinstance(report, dict) or not any(_submitted(o) for o in report.get('orders') or []):
            return None
        entry = json.loads(json.dumps({k: v for k, v in report.items() if k != 'ai_ideas'}, default=str))
        prior = list(kept) if isinstance(kept, list) else []  # an unreadable history starts again
        return (prior + [entry])[-max(int(cap), 1):]
    except Exception:
        return None


def reconcile_flagged(report) -> dict | None:
    """A plain-JSON copy (without ``ai_ideas``) of a reconcile ``report`` that withheld a short under ADR 0019
    (``short_limit``) or found a tokenized-gap position without a stop (``tokenized_gap_stops.unprotected``), else
    None (#2682). ``reconcile_history`` keeps only passes that sent an order, so a pass whose only outcome is one of
    these left no report; ``_run`` stores the newest as ``journal['reconcile_flagged']``. Display only, never
    ``runs`` or ``last``. Pure; never raises."""
    try:
        if not isinstance(report, dict):
            return None
        stops = report.get('tokenized_gap_stops')
        if not report.get('short_limit') and not (isinstance(stops, dict) and stops.get('unprotected')):
            return None
        return json.loads(json.dumps({k: v for k, v in report.items() if k != 'ai_ideas'}, default=str))
    except Exception:
        return None


from lab.trading import live  # noqa: E402 - bottom import, see the split plan
