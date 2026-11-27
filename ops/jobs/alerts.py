#!/usr/bin/env python3
"""Production alerts as GitHub issues. User decision 2026-09-26: alerts go to GitHub issues only, no new service.
Since #454 (the owner's decision 2026-09-28, option a) two callers run this check, and each issue has exactly ONE writer
(``OWNED``, enforced in ``reconcile``; #514 RISK), so neither caller's observation can overwrite or close the other's:
* the service's own ``alerts`` job (terminal/scheduler.py), hourly: ``run(..., writer='service')`` reads the service
  over loopback (``http://127.0.0.1:$PORT``) with its own DESK_ANALYST_TOKEN and writes the per-class issues
  (IN_SERVICE) with the service variable ``ALERTS_GITHUB_TOKEN`` (Secret Manager; fine-grained, this repo, Issues
  read/write). Without it the job is disabled. Its runs are serial: one thread at a time, in one process (one desk
  container on the production VM, ADR 0031);
* the ``alerts`` workflow (.github/workflows/alerts.yml, cron hourly, in practice 3-9 h apart: #454; its runs are
  serial: concurrency group ``alerts``, which never cancels a run in progress), run with ``--watchdog``: the service cannot report its own death. It writes
  only WORKFLOW: ``healthz``, ``alerts-stale``, and ``watchdog``, where it reports its own full check of the
  service's classes while the service's job does not cover them (``in_service``: the handover rule). It never
  touches the service's per-class issues, which may meanwhile show the service's last observation.
The token's ACCOUNT decides who is notified (QA #514 SEC-1): GitHub never notifies an account of its own activity (no
web or mobile notification; email only with "Include your own updates"). A token from the owner's own account therefore
writes the service's issues silently for him, except by email with that setting on (free). A dedicated machine-user
account's token notifies him, but a new account and its paid seat need the owner's explicit approval. Both callers
@-mention ALERTS_NOTIFY on create and reopen (``mention``; the service leaves it out when its token is that account).
Test delivery once with a test issue before relying on it (docs/process/process.md, Production alerts).

Each run reads production read-only (GET only, redirects refused so the token is never forwarded, no proxy):
* ``/healthz`` (public);
* ``/api/system``, ``/api/desk`` and ``/api/list?kind=activity`` with the analyst token (``DESK_ANALYST_TOKEN``).
The token itself is NOT read-only: it can also POST /api/inbox (brief, ideas, reviews), which feeds the AI-ideas paper
sleeve. So this script must never grow a write to production (a money path until 2026-10-07, now a notify path in
ops/review_gates.py NOTIFY_PATHS: a change prints a risk notice, no verdict).
A GET-only token is to replace it (a separate backend change).
Two reads on the service's path are not the desk API: the container's own root file system (the VM's boot disk, the
``jobs`` item ``disk:boot``) and, for the ``gcp`` class, the Pub/Sub subscription the Cloud Monitoring policies notify
(``desk-alerts-prod``, terraform/global/monitoring.tf), pulled and acknowledged with the VM's own identity from the metadata
server, only where ``ALERTS_GCP_SUBSCRIPTION`` names it (production). Acknowledging only removes delivered messages
from that subscription; the open incidents are kept in ``gcp_incidents.json`` under ``LAB_LIVE_DIR``, written before
the acknowledgement, so a restart loses none.

It evaluates one condition per alert class (CLASSES) and reconciles each class with ONE issue labelled ``alert`` and
``alert:<class>``:
* firing, no open issue: open one (or reopen the class's last issue if this workflow closed it < 6 h ago);
* firing, issue open: the body is refreshed silently (an edit sends no notification); a comment is added at most
  once per class per 6 h (RATE_LIMIT);
* clear: the issue closes, with a comment, only once it is past BOTH CLEAR_AFTER since the last sighting (90 min,
  i.e. two clean hourly runs; 3 h after the last event for activity errors) AND RATE_LIMIT since its last
  notification. A flapping condition therefore stays open and quiet instead of closing and reopening, since each
  close, reopen and comment is a notification (close_time; the body says when it can close). An issue reopened
  within 6 h of our close is marked flapping and must then stay clear for the full 6 h before it closes again;
* a latched kill (``kill:<id>``, "latched, stopped until revived by hand"; the watchdog's ``kill-rule: kill:<id>``) is
  a steady state, not a new sighting (#860): the class notifies once when the set of latched kills changes (one newly
  latched, or revived) and is otherwise quiet, with no "Still firing" repeat from it. The body keeps listing every
  latched kill; a ``near:`` item keeps the 6 h repeat. The acknowledged set lives in the state marker, so a restart
  does not re-notify;
* a nav-divergence item (``NOTED``) is noted once and comments again only when its gap moved by 1 pp or it turned
  stale or fresh, still at most once per 6 h (#2236; ``noted_change``);
* unknown (its inputs could not be read): nothing changes. A failed read is its own class (``api``), never a clear.
  A class judged only in part names what it could not judge (``Result.carry``: the watchdog's classes, the
  nav-divergence sleeves it could not compare, the kill-rule sleeves whose kill it could not read): the open issue
  keeps its earlier items for those, marked "not checked this run", so an item is never cleared unseen.
An issue closed by a person is muted for 6 h from its last notification; after that, a still-firing condition opens
a new issue.

The workflow's state lives in the issues themselves: a hidden ``<!-- alerts-state {...} -->`` block in each body keeps
when each item started, when the class last notified, which activity events it has counted and, once clear, ``fixed_at``
(the first clear run's time; a re-fire before the close drops it), which ops/dora.py reads. Nothing else is kept.

Issue text names jobs, venues, strategies, error classes and times, never raw error messages, payloads, balances or
tokens: "job X failing since HH:MM UTC (error class)". On the service's path the text also passes ``redact`` (the
service's secret environment values, QA #514 SEC-4). GitHub calls follow a redirect only to the same origin
(``SameOrigin``: a renamed repository's 301), and a new issue must keep its labels (``GitHub.create``).

Usage: ops/jobs/alerts.py [--dry-run] [--watchdog] [--base URL] [--repo owner/name]
  env DESK_ANALYST_TOKEN (the production API), GITHUB_TOKEN (issues; optional with --dry-run), RUN_URL (optional).
  --dry-run reads production (and the issues, when GITHUB_TOKEN is set) and prints what it would do; it writes nothing.
  --watchdog is the workflow's mode (see ``in_service``); without it the CLI always runs the full check (FULL) and
  only prints it. It writes WORKFLOW's issues only as --watchdog inside a run of this repository's alerts workflow
  (``in_alerts_workflow``: serial runs). Every local run is a dry run, with no write flag. A live run by hand is
  `gh workflow run alerts.yml -f dry_run=false`, which queues with the others.
Stdlib only, so the workflow needs no setup step and the service imports it as is (the image copies this one file).
Tests: ops/tests/test_alerts.py with payloads in ops/tests/fixtures/alerts/; the service's job: tests/test_alerts_job.py.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = 'https://example.com'
REPO = 'example-owner/polymarket-research-desk'
TIMEOUT = 15                                    # seconds per socket operation (connect, each read), not per request
                                                # (a peer that trickles bytes holds a call longer); ~5 production reads
RETRY_WAIT = 10                                 # seconds before the one retry of a failed read
RATE_LIMIT = timedelta(hours=6)                 # at most one notification per class per 6 h while it fires
REOPEN_WITHIN = timedelta(hours=6)              # a class that fires again this soon after we closed it reopens its issue
# The workflow runs hourly (cron 7 * * * *; orchestrator decision 2026-09-26, Actions budget). The next three follow
# from that cadence:
CLEAR_AFTER = timedelta(minutes=90)             # clear this long before closing: the 2nd clean hourly run, not the 1st
ACTIVITY_WINDOW = timedelta(minutes=150)        # error events looked at per run: one hour plus a late or dropped run
ACTIVITY_CLEAR = timedelta(hours=3)             # activity errors close 3 h after the last one (must exceed the window)
ACTIVITY_PAGES = 3                              # /api/list pages of 200 events at most
# An error fold counts only when it persists (#2236: 0 of 7 activity-errors issues were real, all single venue blips):
# at least ACTIVITY_MIN_EVENTS events in the window, or events ACTIVITY_PERSIST apart (two hourly runs saw it).
ACTIVITY_MIN_EVENTS = 3
ACTIVITY_PERSIST = timedelta(minutes=50)
MISSING_GRACE = timedelta(minutes=30)           # a job with no run since the restart is late only past max(3 cadences, this)
HEARTBEAT_STALE = timedelta(minutes=15)         # /healthz heartbeat (trader and account good runs) older than this: stalled
KILL_SHARE = 0.8                                # a drawdown at >= 80% of its kill rule alerts
NAV_DIVERGENCE = 0.03                           # model and fill NAV more than 3 pp apart on a killable sleeve alerts (#468)
NAV_RENOTIFY = 0.01                             # an open nav-divergence item comments again only when its gap moved 1 pp
NAV_STALE = timedelta(days=3)                   # a comparison whose latest valuation is this old is marked stale (#2236)
FILL_GRACE = timedelta(minutes=10)              # fills this recent may still be on the recorder's queue
FILL_LAG = timedelta(minutes=2)                 # the recorder records a synced fill within seconds; allow 2 min
VENUE_FAILING = timedelta(hours=1)              # a venue read failing for longer than this alerts
QUOTE_STALE = timedelta(minutes=15)             # a mainnet feed with no quote for this long counts as failing
ENTRIES_BLOCKED = timedelta(hours=2)            # Kalshi demo entries closed (positions untrusted) this long alerts (#465)
IN_SERVICE_FRESH = timedelta(minutes=90)        # the workflow hands over while the service's job last succeeded this recently
ALERTS_STALE = timedelta(minutes=150)           # alerts-stale fires only past this: two hourly runs missed or failed,
                                                # so one failed run (good runs 120 min apart) never opens it (QA #514 M1)
DISK_HIGH_PCT = 85.0                            # volume or boot disk usage at or above this percent alerts (#1794)
METADATA = 'http://metadata.google.internal/computeMetadata/v1/'  # the VM's (or Cloud Run's) metadata server
GCP_SUBSCRIPTION = 'ALERTS_GCP_SUBSCRIPTION'    # env: the subscription to pull (production: desk-alerts-prod,
                                                # terraform/production.tfvars prod_env); unset, the class is unknown
GCP_STATE = 'gcp_incidents.json'                # under LAB_LIVE_DIR: the open incidents, written before each ack
GCP_PULL_MAX = 50                               # messages per run; the rest arrive on the next run
GCP_FORGET = timedelta(days=8)                  # a closed incident id is kept this long (> the 7-day retention), so
                                                # a late redelivery of its 'open' message cannot reopen it
NOTIFY = 'example-user'                           # ALERTS_NOTIFY's default: who the service's new issues @-mention
LOGIN = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}')  # a GitHub login (fullmatch)
MARKER = re.compile(r'<!-- alerts-state (\{.*?\}) -->', re.S)

CLASSES = {  # class -> issue title
    'healthz': 'Production /healthz down or not ok',
    'api': 'Production API unreadable by the alerts check',
    'jobs': 'Jobs failing or stale',
    'activity-errors': 'Error events in the activity log',
    'kill-rule': 'Strategy near or at its kill rule',
    'nav-divergence': 'Model and fill NAV diverge on a sleeve with a kill rule',
    'crypto-session': 'Crypto session missed',
    'fill-record': 'Fill record not recording fills',
    'venue-read': 'Venue read failing for more than an hour',
    'kalshi-entries': 'Kalshi demo entries blocked for more than 2 h',
    'crypto-venue': 'Crypto venue changed but the fill records keep the old epoch',
    'position': 'Critical position condition: a minute stop that has not fired for 15 minutes',
    'gcp': 'Cloud Monitoring policy firing on the production VM',
    'alerts-stale': "The service's alerts job is stale or failing",
    'watchdog': "The watchdog's full check, while the service's alerts job does not cover it",
}
# Classes judged from the service's own records, never over its API: only the service's job reads them (``run`` with
# ``writer='service'``), so the workflow neither judges nor carries them. ``position`` is the critical position incidents
# of the in-app notification store (lab/core/notifications.py ``position_alerts``, critic round 3, rank 3).
LOCAL = ('position', 'gcp')
FULL = tuple(c for c in CLASSES if c not in ('alerts-stale', 'watchdog') + LOCAL)  # what ``evaluate`` judges from one read
# One writer per issue (#514 RISK): each class's issue is written by exactly one caller, so no caller's observation can
# overwrite another's. The service's job owns the per-class issues; the alerts workflow owns its own three, and reports
# its full check of the service's classes in its ``watchdog`` issue, never in theirs. ``reconcile(owned=...)`` enforces it.
WORKFLOW = ('healthz', 'alerts-stale', 'watchdog')        # the workflow's issues (and the CLI's), in every mode
REMOTE = tuple(c for c in FULL if c not in WORKFLOW)      # the service's classes judged over its API (the watchdog's too)
IN_SERVICE = REMOTE + LOCAL                               # the service's hourly job: every other class
PER_ITEM = ('position', 'gcp')  # each item notifies on its own (a new incident at once, then at most once per 6 h)
OWNED = {'service': IN_SERVICE, 'workflow': WORKFLOW}
HINTS = {
    'healthz': 'A heartbeat item while `/healthz` answers means the trader or the Alpaca account job is failing or stale '
               '(an Alpaca outage, for one): read `/healthz` `liveness.reason`, then the `jobs` issue and `/api/system` '
               '`sources`. Down or not ok: check the desk-prod VM (gcloud compute ssh desk-prod --zone europe-west4-a '
               '--tunnel-through-iap; Cloud Logging).',
    'api': 'The alerts check could not read the production API: the service\'s own hourly job over loopback, or the '
           'workflow with the `DESK_ANALYST_TOKEN` repo secret (it must match production\'s, in Secret Manager). Check the service and the '
           'token. Other classes are not evaluated while this fires.',
    'jobs': 'Details: `/api/system` `sources`, and the terminal\'s Errors panel.',
    'activity-errors': 'Details: the activity log (`/api/list?kind=activity`), kind `error`.',
    'kill-rule': 'A latched kill stays stopped until it is revived by hand (lab/trading/live.py). It is noted once: this issue '
                 'comments again only when a kill latches or is revived; a sleeve near its kill repeats at most once per '
                 '6 h. Details: `/api/desk` `alphas[].risk`.',
    'nav-divergence': 'The sleeve kills read the model NAV (target holdings marked on closes, before fees), which can gain while '
                      'every order is rejected (#137). The fill NAV is built from the account\'s fills, net of fees; it is '
                      'broker-confirmed only when its basis says so, and a pro-rata inception seed or a fee taken from the '
                      'schedule makes it modelled (each item names its basis). Both are rebased to the first valuation '
                      'where both are known (the served `divergence` is the raw level gap). A sleeve whose two NAVs cannot '
                      'be compared (records unreadable, missing, or fewer than two valuations with both) is unknown, never '
                      'clear: its item stays, marked not checked this run. This alert changes no kill: the kill basis is '
                      'The owner\'s decision (#468). Details: `/api/desk` `alphas[].forward_fill` (`series`, `model_nav`, `meta`).',
    'crypto-session': ('The trader retries every 15 minutes (`live.CRYPTO_RETRY`). Details: `/healthz` `crypto_session` '
                       '(`last_failure.class`), the reason in `/api/system` `crypto_session.last_failure.error`.'),
    'fill-record': 'Details: `/api/system` `marketdata.fill_record` and the ledger events in the activity log.',
    'venue-read': 'Details: `/api/system` `marketdata.health`, `/api/desk` `venues` and `accounts`.',
    'position': 'Each item is one critical position incident of the in-app notifications (lab/core/notifications.py): a '
                'mark at or through a minute-checked stop that is still through 15 minutes after its first sighting '
                '(`STOP_UNFIRED`), so the stop has not fired and the bot has not sold it (`stop_through`, key '
                '`pos:stop_through:unfired:*`): check the stop job and the account. A sleeve near its kill is not this '
                'class: it is a heads-up in the bell and opens the `kill-rule` issue at 80% (`KILL_SHARE`). Each item '
                'resolves there when its stop is no longer through. Details: the notification bell (category '
                '`positions`) and `/api/desk` `accounts.positions_index[].stops`. Only the service\'s job judges this '
                'class: it reads its own notification store, which the workflow cannot.',
    'gcp': 'Each item is one Cloud Monitoring alert policy with an open incident (terraform/global/monitoring.tf; today the VM '
           'memory policy: 90% or more of the RAM for 15 minutes). It clears when the policy closes its incident. '
           'Triage: the incident-triage skill; for memory, `/api/system` `resources` (`rss_mb`, `jobs[].rss_max_delta_mb`) '
           'names the job. Only the service\'s job judges this class: it pulls the Pub/Sub subscription '
           '`desk-alerts-prod` with the VM\'s identity, which the workflow does not have.',
    'kalshi-entries': 'lab/predmarkets/kalshi_trader.py sizes no entry, AI forecasts included, while the demo reads are untrusted. '
                      'An unaccounted bet (a demo reset, an exit the bot did not record) keeps them closed until its '
                      'market closes: check that ticker on the demo account. Details: `/api/desk` '
                      '`accounts.kalshi_demo.entry_gate` and the skip reasons in `kalshi_trading.orders`.',
    'crypto-venue': 'A crypto session found `CRYPTO_VENUE` different from the venue the journal records '
                    '(lab/trading/live_crypto.py `_plan_crypto`, `venue_mismatch`): the fill NAV keeps the old venue\'s epoch until the switch tool '
                    'runs; the kill basis carries either way. Run the command the item names after the flatten. '
                    'Details: `/healthz` `crypto_session.venue_mismatch`.',
    'alerts-stale': 'The workflow runs the full check while the service\'s job does not cover it. Details: `/api/system` '
                    '`sources` (job `alerts`) and `/healthz` `alerts_last_run`; check the service variable '
                    '`ALERTS_GITHUB_TOKEN` (expired or revoked?).',
    'watchdog': 'The service\'s alerts job owns one issue per class and is their only writer. While it is disabled, '
                'late, failing or stale, the alerts workflow reports its own full check here and never touches those '
                'issues, so they may show the service\'s last observation. Details: `/api/system` `sources` (job `alerts`).',
}
CLEAR_AFTER_BY_CLASS = {'activity-errors': ACTIVITY_CLEAR}
ACCOUNT_VENUE = {'alpaca': 'Alpaca', 'kalshi': 'Kalshi', 'okx': 'OKX', 'bybit': 'Bybit', 'binance': 'Binance'}


# ------------------------------------------------------------------ small helpers

def when(value):
    """An ISO time (with Z or an offset) as an aware UTC datetime; None when absent or malformed."""
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def iso(t):
    return t.astimezone(timezone.utc).isoformat(timespec='seconds') if t else None


def hhmm(t, now):
    """'14:05 UTC', with the date when it is not today's."""
    if t is None:
        return 'unknown time'
    t = t.astimezone(timezone.utc)
    return t.strftime('%H:%M UTC') if t.date() == now.date() else t.strftime('%Y-%m-%d %H:%M UTC')


def error_class(text):
    """The class of an error message, never the message: the leading exception name, plus an HTTP status if any."""
    if not isinstance(text, str) or not text.strip():
        return 'error'
    m = re.match(r'\s*([A-Za-z_][\w.]{0,60})', text)
    name = m.group(1) if m else 'error'
    status = re.search(r'(?<![\d.])([45]\d\d)(?![\d.])', text)
    return name + (f' HTTP {status.group(1)}' if status else '')


def failure(e):
    """An exception as its class and HTTP status only ('HTTPError HTTP 401'), never its message: a message can carry a
    URL, a payload or, for an invalid header value, the token itself."""
    code = getattr(e, 'code', None)
    return type(e).__name__ + (f' HTTP {code}' if isinstance(code, int) and not isinstance(code, bool) else '')


def cadence_minutes(text):
    m = re.search(r'(\d+)\s*min', text or '')
    return int(m.group(1)) if m else None


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def finite(v):
    v = num(v)
    return v if v is not None and math.isfinite(v) else None


class Result:
    """One class's evaluation: ``status`` 'firing' | 'clear' | 'unknown'; ``items`` {key: {'text', 'since'}} where
    ``since`` is when the item started if the data says so (else the first run that saw it); for activity errors,
    ``events`` [{id, at, fold}] are the error events in the window. ``carry``: what this run could not judge, whose
    earlier items an open issue keeps (``held``): for the workflow's ``watchdog`` issue the classes it could not judge,
    and '<class>: <key>' for a class judged in part; for nav-divergence the keys of the sleeves it could not compare.
    ``note`` 'covered' when the service's job covers the watchdog's classes again."""

    def __init__(self, status, items=None, events=None, last_seen=None, carry=(), note=None):
        self.status, self.items, self.events, self.last_seen = status, items or {}, events, last_seen
        self.carry, self.note = tuple(carry), note

    def __repr__(self):
        return f'Result({self.status}, {sorted(self.items)})'


FIRING = lambda items, **kw: Result('firing' if items else 'clear', items, **kw)  # noqa: E731
UNKNOWN = Result('unknown')


# ------------------------------------------------------------------ reading production

def fetch(url, token=None, timeout=TIMEOUT, retry_wait=RETRY_WAIT):
    """GET JSON: {'status', 'body', 'error'}; the error is a class ('TimeoutError', 'HTTP 502'), never a payload.
    A network error or 5xx is retried once after ``retry_wait`` seconds: a deploy's switchover answers 502 for a
    moment (seen on the first dry run, 2026-09-26 12:12 UTC, while ee06495 went live)."""
    r = fetch_once(url, token, timeout)
    if r['error'] and (r['status'] is None or r['status'] >= 500) and retry_wait:
        time.sleep(retry_wait)
        r = fetch_once(url, token, timeout)
    return r


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: urllib would follow it with the same headers, Authorization included, so a redirect
    (to another host, or to a path that is not the one we asked for) would hand the analyst token to it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'redirect refused', headers, fp)


# The only opener that carries DESK_ANALYST_TOKEN. No proxy: the service's reads are plain http to 127.0.0.1, which an
# http_proxy variable would otherwise receive, token and all (QA #514 SEC-3).
PRODUCTION = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))


class SameOrigin(urllib.request.HTTPRedirectHandler):
    """GitHub's redirects, followed only to the origin that was asked (scheme, host and port): its 301 after a
    repository rename or transfer stays on https://api.github.com and is followed. Any other target (another host, or
    https to http) is refused: urllib would send it the same headers, the token included (QA #514 SEC-2)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        asked, target = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (target.scheme, target.hostname, target.port) != (asked.scheme, asked.hostname, asked.port):
            raise urllib.error.HTTPError(req.full_url, code, 'redirect refused (another origin)', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


GITHUB_OPENER = urllib.request.build_opener(SameOrigin)  # the only opener that carries a GitHub token


def fetch_once(url, token=None, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'desk-alerts',
                                               **({'Authorization': 'Bearer ' + token} if token else {})})
    try:
        with PRODUCTION.open(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        refused = 300 <= e.code < 400
        return {'status': e.code, 'body': None, 'error': f'redirect refused (HTTP {e.code})' if refused else f'HTTP {e.code}'}
    except Exception as e:  # URLError, timeouts, TLS
        reason = getattr(e, 'reason', None)
        return {'status': None, 'body': None, 'error': type(reason if isinstance(reason, BaseException) else e).__name__}
    try:
        return {'status': status, 'body': json.loads(raw), 'error': None}
    except ValueError:
        return {'status': status, 'body': None, 'error': 'not JSON'}


def read_activity(base, token, now):
    """Activity events newest first, paging /api/list until older than the window (at most ACTIVITY_PAGES pages)."""
    events, oldest = [], now
    for page in range(ACTIVITY_PAGES):
        r = fetch(f'{base}/api/list?kind=activity&limit=200&offset={page * 200}', token)
        if r['error'] or not isinstance(r['body'], dict):
            return {'status': r['status'], 'body': None, 'error': r['error'] or 'bad shape'} if not events else \
                {'status': 200, 'body': events, 'error': None}
        items = [e for e in r['body'].get('items') or [] if isinstance(e, dict)]
        events += items
        oldest = min([when(e.get('at')) for e in items if when(e.get('at'))] or [oldest])
        if not r['body'].get('more') or oldest < now - ACTIVITY_WINDOW:
            break
    return {'status': 200, 'body': events, 'error': None}


def read_token(environ=None) -> str | None:
    """The workflow's production read token (#106): DESK_ALERTS_TOKEN, GET-only on the three routes this script reads
    (``terminal/service.py`` ``alerts_authorized``), when set; else DESK_ANALYST_TOKEN, until the owner has set the new
    secret in the main-only ``alerts`` environment and removed the old one."""
    environ = os.environ if environ is None else environ
    return environ.get('DESK_ALERTS_TOKEN') or environ.get('DESK_ANALYST_TOKEN') or None


NOT_READ = {'status': None, 'body': None, 'error': 'not read'}  # a part this run did not need (the watchdog's)
API_PARTS = ('system', 'desk', 'activity')


def read_api(base, token, now, parts=API_PARTS):
    if not token:
        return {p: {'status': None, 'body': None, 'error': 'DESK_ALERTS_TOKEN / DESK_ANALYST_TOKEN not set'} for p in parts}
    read = {'system': lambda: fetch(f'{base}/api/system', token), 'desk': lambda: fetch(f'{base}/api/desk', token, timeout=25),
            'activity': lambda: read_activity(base, token, now)}
    return {p: read[p]() for p in parts}


def read_production(base, token, now, parts=API_PARTS):
    snap = {'now': iso(now), 'healthz': fetch(f'{base}/healthz')} | dict.fromkeys(API_PARTS, NOT_READ)
    return snap | read_api(base, token, now, parts)


# ------------------------------------------------------------------ conditions (pure: payloads in, Result out)

def eval_healthz(h, now):
    if h['error']:
        return FIRING({'down': {'text': f"/healthz unreachable or failing ({h['error']})"}})
    body = h['body'] if isinstance(h['body'], dict) else {}
    items = {}
    if body.get('ok') is not True:
        items['not-ok'] = {'text': '/healthz answers but `ok` is not true'}
    # The heartbeat is the trader's and the Alpaca account job's good runs, not any job's run (#538): a stale one means
    # the bot is not trading, even while other jobs run. ``liveness.reason`` says which job and why: a failed job's error
    # class and category from a fixed vocabulary, never error text (#538; terminal/service.py ``error_class``).
    beat = when(body.get('heartbeat'))
    if beat is None or now - beat > HEARTBEAT_STALE:
        why = body['liveness'].get('reason') if isinstance(body.get('liveness'), dict) else None
        text = (f"the trader and the account job have not both run cleanly since {hhmm(beat, now)} (heartbeat)" if beat
                else 'no heartbeat: the trader and the account job have no clean run yet')
        items['heartbeat'] = {'text': text + (f": {str(why)[:300]}" if why else ''), 'since': iso(beat)}
    return FIRING(items)


def eval_api(snap):
    items = {}
    for key, path in (('system', '/api/system'), ('desk', '/api/desk'), ('activity', '/api/list?kind=activity')):
        r = snap[key]
        if r['error'] or r['body'] is None:
            items[key] = {'text': f"{path} unreadable ({r['error'] or 'empty'})"}
    return FIRING(items)


def process_start(system, now):
    hours = num(((system or {}).get('resources') or {}).get('uptime_hours'))
    return now - timedelta(hours=hours) if hours is not None else None


def disk_item(disk, name):
    """'<name> disk 91.2% used (850 MB free) (limit 85%)' when ``disk`` ({used_pct, free_mb}) is at DISK_HIGH_PCT or
    more, else None."""
    if not isinstance(disk, dict):
        return None
    used_pct, free_mb = finite(disk.get('used_pct')), finite(disk.get('free_mb'))
    if used_pct is None or used_pct < DISK_HIGH_PCT:
        return None
    free_note = f' ({free_mb:,.0f} MB free)' if free_mb is not None else ''
    return {'text': f'{name} disk {used_pct:.1f}% used{free_note} (limit {DISK_HIGH_PCT:.0f}%)'}


def eval_jobs(system, now, boot=None):
    """Failing, stale and missing jobs, and a full disk: the volume (``/api/system`` ``resources.disk``) and, on the
    service's path, the VM's boot disk (``boot``, ``read_boot``: the container's root is an overlay on it, and a full
    boot disk stops image pulls and Docker's own writes; it filled once)."""
    sources = (system or {}).get('sources')
    if not isinstance(sources, list):
        return UNKNOWN
    started = process_start(system, now)
    items = {}
    for s in sources:
        if not isinstance(s, dict) or s.get('status') in ('fresh', 'manual', None) or s.get('job') == 'alerts':
            continue  # the alerts job itself is judged by alerts-stale (in_service), not by the job it is part of
        name, status, at = s.get('name') or '?', s.get('status'), when(s.get('updatedAt'))
        cadence = cadence_minutes(s.get('cadence'))
        if status == 'error':
            items[f'job:{name}'] = {'text': f"{name}: failing ({error_class(s.get('error'))}), last run {hhmm(at, now)}"}
        elif status == 'stale':
            items[f'job:{name}'] = {'text': f"{name}: stale, last run {hhmm(at, now)} (cadence {s.get('cadence')})",
                                    'since': iso(at)}
        elif status == 'fallback':  # a FRED read a live sleeve uses failed live and is served stale (terminal fred_rows)
            items[f'job:{name}'] = {'text': f"{name}: live fetch failed, serving {s.get('servedFrom') or 'a fallback'} "
                                            f"(last observation {s.get('updatedAt') or 'unknown'})"}
        elif status == 'missing':  # never ran since the restart: late only past max(3 cadences, 30 min) (#2147); a
            # slot-scheduled routine (cadence text without minutes) is never judged missing
            if started and cadence and now - started > max(timedelta(minutes=3 * cadence), MISSING_GRACE):
                items[f'job:{name}'] = {'text': f"{name}: has not run since the restart at {hhmm(started, now)}", 'since': iso(started)}
    for key, name, disk in (('disk:volume', 'Volume', ((system or {}).get('resources') or {}).get('disk')),
                            ('disk:boot', 'Boot', boot)):
        item = disk_item(disk, name)
        if item:
            items[key] = item
    return FIRING(items)


def mask(text):
    """Numbers and amounts out of a message head ('transfer $399.91 from shard 0' -> 'transfer # from shard #')."""
    return re.sub(r'\$?\d[\d,.]*', '#', ' '.join(text.split()))


def fold_key(message):
    """Error events folded by class: what failed, numbers masked, and the error's class, e.g. 'hedge: HTTPError'
    (service.run_job's '<job> failed: <error>') or 'Kalshi demo: transfer # from shard # to #: kalshi HTTP 400'.
    Without ' failed: ', the message's first words, masked."""
    m = re.match(r'\s*(.{1,80}?) failed: (.*)', message or '', re.S)
    if m:
        return f'{mask(m.group(1))}: {error_class(m.group(2))}'[:120]
    return mask(' '.join((message or 'error').split()[:5]))[:60]


def repeats(message):
    m = re.search(r'\(repeated (\d+)× since last reported\)', message or '')
    return 1 + int(m.group(1)) if m else 1


OWN_FAILURE = re.compile(r'\s*alerts failed: ')  # the alerts job's own failure, as run_job logs it
# Error rows that report a guard doing its job, not a failure (#1560): the per-order ceiling withholding an order
# (lab/trading/live.py ``_ceiling_check``, logged as kind ``error``); the order's row and its checks ladder show it.
GUARD_EVENTS = re.compile(r'\s*Order withheld by the per-order ceiling')


def persists(events):
    """Do one fold's events show a lasting error, not a blip: ACTIVITY_MIN_EVENTS or more in the window (repeats
    counted), or seen ACTIVITY_PERSIST apart (two hourly runs)?"""
    times = [when(e['at']) for e in events]
    return sum(e['n'] for e in events) >= ACTIVITY_MIN_EVENTS or max(times) - min(times) >= ACTIVITY_PERSIST


def covered(fold, terms):
    """Is ``fold`` already reported by ``jobs`` or ``venue-read`` (``terms``: lower-case job ids and names under
    'jobs', venue ids and names under 'venues')? Its job (the text before the first ':') is a listed job, or it names a
    venue whose read is failing (#1850, #1893: Alpaca errors repeating #1822 and #1854)."""
    low = fold.lower()
    return low.split(':', 1)[0].strip() in terms.get('jobs', ()) or any(v in low for v in terms.get('venues', ()))


def coverage(system, jobs, venues):
    """``covered``'s terms from this run's ``jobs`` and ``venue-read`` Results: each job item's name and job id (from
    ``/api/system`` ``sources``) and each venue item's venue."""
    names = {k[4:] for k in jobs.items if k.startswith('job:')}
    rows = (system or {}).get('sources')
    ids = {str(s['job']) for s in rows if isinstance(s, dict) and s.get('name') in names and s.get('job')} \
        if isinstance(rows, list) else set()
    vs = {k.split(':', 1)[1] for k in venues.items if ':' in k}
    return {'jobs': {x.lower() for x in names | ids},
            'venues': {x.lower() for x in vs | {ACCOUNT_VENUE[v] for v in vs if v in ACCOUNT_VENUE}}}


def eval_activity(activity, now, terms=None):
    """The error events in the window that make an alert (#2236), leaving out: the alerts job's own failures (judged by
    alerts-stale, as its row is in jobs; only the ones that ended within the scheduler's wait reach the activity log,
    QA #514 M2); a guard working (``GUARD_EVENTS``); a fold that does not persist (``persists``); and a fold another
    class already reports (``covered``, with ``terms`` from ``coverage``)."""
    if not isinstance(activity, list):
        return UNKNOWN
    events = []
    for e in activity:
        at = when(e.get('at')) if isinstance(e, dict) else None
        msg = e.get('message') if isinstance(e, dict) and isinstance(e.get('message'), str) else ''
        if e.get('kind') == 'error' and at and at >= now - ACTIVITY_WINDOW and e.get('id') \
                and not OWN_FAILURE.match(msg) and not GUARD_EVENTS.match(msg):
            events.append({'id': e['id'], 'at': iso(at), 'fold': fold_key(e.get('message')), 'n': repeats(e.get('message'))})
    folds = {}
    for e in events:
        folds.setdefault(e['fold'], []).append(e)
    keep = {f for f, es in folds.items() if persists(es) and not covered(f, terms or {})}
    # Firing/clear is decided in reconcile(), against the events the open issue has already counted.
    return Result('events', events=[e for e in events if e['fold'] in keep])


SCANNERS = {'ai_forecast', 'cross_venue', 'event_consensus', 'crypto_fair', 'asset_fair', 'weather_fair', 'range_arb', 'news_drift'}


TRADED = ('PASS', 'INCUBATE', 'AI')  # alphas[].state of a sleeve the trader runs (lab/desk/alphas.py)


def eval_kill(desk):
    """A latched kill (``kill:<id>``) or a sleeve whose drawdown is at KILL_SHARE of its kill rule (``near:<id>``), from
    ``/api/desk`` ``alphas[].risk``. A traded sleeve (TRADED, not a scanner) whose kill cannot be judged is ``carry``,
    never clear, so an open issue keeps its item (``plan_class``; #2342, like eval_nav_divergence): its kill rule could
    not be read (``kill_basis`` 'unavailable'), or it holds positions under a kill rule with no drawdown served. Unknown
    when ``alphas`` is not a list."""
    alphas = (desk or {}).get('alphas')
    if not isinstance(alphas, list):
        return UNKNOWN
    items, unknown = {}, []
    for a in alphas:
        if not isinstance(a, dict):
            continue
        if a.get('id') in SCANNERS:
            continue  # shadow/demo scanners have no sleeve kill rule (#568, #535)
        name = a.get('name') or a.get('id') or '?'
        risk = a.get('risk') or {}
        dd, kill = num(risk.get('drawdown')), num(risk.get('kill'))
        if a.get('state') == 'FAILING':
            items[f"kill:{a.get('id')}"] = {'text': f'{name}: kill rule latched, stopped until revived by hand'}
        elif dd is not None and kill is not None and kill < 0 and dd <= KILL_SHARE * kill:
            items[f"near:{a.get('id')}"] = {'text': f'{name}: drawdown {dd:.1%} is {dd / kill:.0%} of its {kill:.0%} kill rule'}
        elif a.get('state') in TRADED and (risk.get('kill_basis') == 'unavailable' or (
                dd is None and kill is not None and kill < 0 and (num(a.get('positions_n')) or 0) > 0)):
            unknown.append(f"near:{a.get('id')}")  # its kill or drawdown unreadable: not judged this run, never clear
    return Result('unknown', carry=unknown) if unknown and not items else FIRING(items, carry=unknown)


def nav_gap(fill):
    """(model return, fill return, since, as of) of one sleeve's ``alphas[].forward_fill``: both NAVs rebased to the
    first valuation where both are known, read at the latest such valuation; None with fewer than two. A valuation
    whose fill (or model) NAV is null, an unavailable day, is skipped, never read as zero. Rebased because the fill NAV
    starts each epoch at 1.0 while the model NAV keeps the level it had reached (``lab.accounting.fill_nav.value``), so the served
    ``divergence`` (model minus fill level) of a sleeve seeded mid-life carries that offset on every day."""
    fills, models = fill.get('series'), fill.get('model_nav')
    if not isinstance(fills, list) or not isinstance(models, list):
        return None
    model_at = {m[0]: finite(m[1]) for m in models if isinstance(m, list) and len(m) == 2}
    pairs = []
    for f in fills:
        if not (isinstance(f, list) and len(f) == 2):
            continue
        ret, nav = finite(f[1]), model_at.get(f[0])
        if ret is not None and nav is not None and ret > -1 and nav > 0:
            pairs.append((str(f[0]), 1 + ret, nav))  # the served fill point is a return: fill NAV - 1
    if len(pairs) < 2:
        return None
    (since, f0, m0), (at, f1, m1) = pairs[0], pairs[-1]
    return m1 / m0 - 1, f1 / f0 - 1, since, at


def fill_basis(meta):
    """What a sleeve's fill NAV rests on, from ``forward_fill.meta`` (lab/desk/alphas.py ``fill_forward``; #592 RISK): it is
    broker-confirmed only when the producer says so (every input a broker fill with its reported fee); ``modelled``
    names the producer's ``basis_reason`` (a pro-rata inception seed, fees taken from the schedule); anything else is
    not stated, and never shown as broker-confirmed."""
    basis = meta.get('basis') if isinstance(meta, dict) else None
    if basis == 'broker-confirmed':
        return 'fill NAV broker-confirmed (broker fills with their reported fees)'
    if basis == 'modelled':
        why = meta.get('basis_reason')
        why = ' '.join(why.split())[:240] if isinstance(why, str) and why.strip() else 'no reason served'
        return f'fill NAV modelled, not broker-confirmed: {why}'
    return 'fill NAV basis not stated, not broker-confirmed'


def eval_nav_divergence(desk, now=None):
    """#468, until the owner decides the kill basis: the sleeve kills (lab/trading/live.py ``_killed``) read the model NAV, which
    can gain while every order is rejected (#137); the fill NAV (lab/accounting/fill_nav.py) is built from the account's fills,
    net of fees, and is broker-confirmed only when its ``meta.basis`` says so (each item names it: ``fill_basis``).
    Fires for a sleeve whose kill reads the model NAV and that is not killed when the two, on the same base
    (``nav_gap``), are more than NAV_DIVERGENCE apart either way. It changes no kill.
    Each sleeve is one of four (#592 RISK):
    * excluded on purpose: no kill rule; killed (latched and flattened, which kill-rule reports); or no fill NAV served
      and a kill that does not read the model NAV (``forward.basis`` is not 'model': the AI sleeve's kill reads its
      own fill-priced record);
    * firing: a valid comparison over the bar;
    * clear: a valid comparison within it;
    * unknown: it has a kill that reads the model NAV but no valid comparison: its valuation records could not be read
      (``meta.status`` 'failed'), no fill NAV is served, or fewer than two valuations have both NAVs (no records, an
      empty or missing history, a new epoch's first valuation). Never clear: its key is ``carry``, so an open issue
      keeps its earlier item for it (``plan_class``), and the issue closes only once every sleeve it lists has a valid
      comparison within the bar. A sleeve the issue does not list has nothing for it to resolve.
    The class is firing when a sleeve fires (with ``carry``), else unknown when a sleeve is unknown, else clear."""
    alphas = (desk or {}).get('alphas')
    if not isinstance(alphas, list):
        return UNKNOWN
    items, unknown = {}, []
    for a in alphas:
        if not isinstance(a, dict) or a.get('state') == 'FAILING':
            continue  # killed: latched and flattened, the kill-rule class reports it
        kill, fill = finite((a.get('risk') or {}).get('kill')), a.get('forward_fill')
        if kill is None or kill >= 0:
            continue  # no kill rule
        if fill is None and (a.get('forward') or {}).get('basis') != 'model':
            continue  # no fill NAV, and its kill does not read the model NAV (the AI sleeve's reads its fill-priced record)
        key = f"diverge:{a.get('id')}"
        meta = fill.get('meta') if isinstance(fill, dict) and isinstance(fill.get('meta'), dict) else {}
        gap = nav_gap(fill) if isinstance(fill, dict) and meta.get('status') != 'failed' else None
        if gap is None:
            unknown.append(key)  # unreadable, not served, missing or too short: not compared this run, never clear
            continue
        model, filled, since, at = gap
        if abs(model - filled) > NAV_DIVERGENCE:
            name, asof = a.get('name') or a.get('id') or '?', when(at)
            stale = bool(now and asof and now - asof >= NAV_STALE)  # #2236: a value from days ago says how old it is
            age = f', stale: {(now - asof).days} days old' if stale else ''
            items[key] = {'text': f"{name}: model NAV {model:+.1%} vs fill NAV {filled:+.1%} since {since[:10]} "
                                  f"({(model - filled) * 100:+.1f} pp, as of {at[:10]}{age}); its {kill:.0%} kill reads "
                                  f"the model NAV; {fill_basis(meta)}", 'gap': round(model - filled, 6), 'stale': stale}
    return Result('unknown', carry=unknown) if unknown and not items else FIRING(items, carry=unknown)


def _failure_class(session: dict) -> str:
    """``; last failure: <class>`` from /healthz ``crypto_session.last_failure`` (#3039), else empty."""
    fail = session.get('last_failure')
    cls = fail.get('class') if isinstance(fail, dict) else None
    return f'; last failure: {cls}' if isinstance(cls, str) and re.fullmatch(r'[A-Za-z_]{1,40}', cls) else ''


def eval_crypto_session(h):
    body = h['body'] if not h['error'] and isinstance(h['body'], dict) else None
    session = (body or {}).get('crypto_session')
    if not isinstance(session, dict):
        return UNKNOWN  # not reported (e.g. just after a restart, before the account job ran)
    if session.get('missed'):
        return FIRING({f"missed:{session.get('today')}": {
            'text': f"crypto session for {session.get('today')} not executed by {session.get('due_by')} "
                    f"(last executed: {session.get('last') or 'never'}{_failure_class(session)})"}})
    return FIRING({})


VENUE_ID = re.compile(r'[a-z][a-z0-9_-]{0,31}')  # a venue id (fullmatch); anything else is not printed


def eval_crypto_venue(h):
    """#2179: the last crypto session's ``venue_mismatch`` (lab/trading/live_crypto.py ``_plan_crypto``: ``CRYPTO_VENUE`` differs from
    the journal's ``crypto_venue``, so the fill records keep the old epoch), served in ``/healthz``
    ``crypto_session.venue_mismatch``. Null is clear; a release that does not serve the key is unknown, never clear.
    The text is built from the two venue ids, never the served detail."""
    body = h['body'] if not h['error'] and isinstance(h['body'], dict) else None
    session = (body or {}).get('crypto_session')
    if not isinstance(session, dict) or 'venue_mismatch' not in session:
        return UNKNOWN
    m = session['venue_mismatch']
    if m is None:
        return FIRING({})
    journal, env = (m.get(k) if isinstance(m, dict) else None for k in ('journal', 'env'))
    if not all(isinstance(v, str) and VENUE_ID.fullmatch(v) for v in (journal, env)):
        return FIRING({'mismatch': {'text': 'a crypto session reports a venue mismatch (venues not shown); run '
                                            '`python -m lab.trading.switch_crypto_venue epoch --to <CRYPTO_VENUE>` after the flatten'}})
    return FIRING({f'mismatch:{journal}:{env}': {
        'text': f'CRYPTO_VENUE is {env} but the journal records {journal}: the fill records are still the {journal} '
                f'epoch; run `python -m lab.trading.switch_crypto_venue epoch --to {env}` after the flatten'}})


RECORDED_SOURCES = ('alpaca', 'kalshi')  # ledger.sync keys whose fills the fill record observes


def ledger_fill_events(activity, since):
    """(time, count) of the activity log's ledger events that recorded new fills, at or after ``since``."""
    out = []
    for e in activity:
        at = when(e.get('at')) if isinstance(e, dict) else None
        if e.get('kind') == 'ledger' and at and (since is None or at >= since):
            # Only the sources the fill record observes (Alpaca, Kalshi): a Bybit count (ledger.sync_bybit_spot, ADR 0010)
            # would read as fills the record missed.
            n = sum(v for k, v in ((e.get('data') or {}).items()) if k in RECORDED_SOURCES and num(v))
            if n:
                out.append((at, n))
    return out


def eval_fill_record(system, activity, now):
    record = (((system or {}).get('marketdata') or {}).get('fill_record'))
    if not isinstance(record, dict) or not isinstance(activity, list):
        return UNKNOWN
    started = process_start(system, now)
    fills = [(at, n) for at, n in ledger_fill_events(activity, started) if at <= now - FILL_GRACE]
    if not fills:
        return FIRING({})
    newest, total = max(at for at, _ in fills), sum(n for _, n in fills)
    last = when(record.get('last_recorded_at'))
    if record.get('on') is not False and 'queued' in record and \
            not any(num(record.get(k)) for k in ('queued', 'recorded', 'errors', 'dropped')):
        # #2148: fills synced but no fill ever reached the recorder in the process whose counters these are: they are
        # not the writing process's (a split web process before #2159), so nothing can be judged from them.
        return UNKNOWN
    if record.get('on') is False:
        return FIRING({'off': {'text': f'the fill recorder is off (LAB_FILL_RECORD=0) while {total} fills synced since the restart',
                               'since': iso(newest)}})
    if last is None or last < newest - FILL_LAG:
        detail = f"recorded {record.get('recorded', 0)}, errors {record.get('errors', 0)}, dropped {record.get('dropped', 0)}"
        if record.get('last_error'):
            detail += f", last error {error_class(record.get('last_error'))}"
        return FIRING({'stalled': {'text': f"{total} fills synced since the restart (newest {hhmm(newest, now)}) but the record's "
                                           f"last entry is {hhmm(last, now) if last else 'none'} ({detail})", 'since': iso(newest)}})
    return FIRING({})


def eval_venue_read(system, desk, now):
    health = ((system or {}).get('marketdata') or {}).get('health')
    venues, accounts = (desk or {}).get('venues'), (desk or {}).get('accounts')
    if not isinstance(health, list) or not isinstance(accounts, dict):
        return UNKNOWN  # half the inputs is not a clear
    started = process_start(system, now) or now
    items = {}

    def add(key, label, since, cls):
        if now - since > VENUE_FAILING:
            items[key] = {'text': f'{label} failing since {hhmm(since, now)} ({cls})', 'since': iso(since)}

    for row in health if isinstance(health, list) else []:
        if not isinstance(row, dict) or not row.get('venue'):
            continue
        last = when(row.get('last_quote_at'))
        failing = row.get('error') or row.get('blocked') or (last is not None and now - last > QUOTE_STALE)
        if failing:
            cls = error_class(row.get('error')) if row.get('error') else 'blocked' if row.get('blocked') else 'no quotes'
            add(f"feed:{row['venue']}", f"{row['venue']} mainnet market data", last or started, cls)
    ok_at = {}
    for name, acct in (accounts or {}).items() if isinstance(accounts, dict) else ():
        venue = name.split('_')[0]
        if venue not in ACCOUNT_VENUE or not isinstance(acct, dict):
            continue
        if acct.get('error'):
            since = when(acct.get('last_ok_at')) or started
            ok_at[venue] = since
            add(f'account:{venue}', f'{ACCOUNT_VENUE[venue]} account read', since, error_class(acct.get('error')))
        else:
            ok_at.setdefault(venue, None)
    for v in venues if isinstance(venues, list) else []:
        if isinstance(v, dict) and v.get('connected') is False and f"account:{v.get('id')}" not in items:
            since = ok_at.get(v.get('id')) or started
            add(f"account:{v.get('id')}", f"{v.get('name') or v.get('id')} account read", since, 'not connected')
    return FIRING(items)


TICKER = re.compile(r'[A-Z0-9][A-Z0-9._-]{0,63}')  # a Kalshi market ticker (fullmatch); anything else is not printed


def eval_kalshi_entries(desk, now):
    """Kalshi demo entries closed for more than ENTRIES_BLOCKED (#465): the account job's ``entry_gate``
    (lab/predmarkets/kalshi_trader.py ``entry_gate``/``track_gate``, the rule ``place`` applies), judged at that read's own time
    (``at``), not now, so a stopped job never lengthens it (``jobs`` reports the job). One item per unaccounted bet,
    naming its ticker and close time, or one for reads that disagreed; built from the fields, never the served reason.
    A failed account read (``venue-read`` reports it), a service from before the field, or a gate without a start
    is unknown, never a clear."""
    accounts = desk.get('accounts') if isinstance(desk, dict) else None
    acct = accounts.get('kalshi_demo') if isinstance(accounts, dict) else None
    if not isinstance(acct, dict) or acct.get('error') or not isinstance(acct.get('entry_gate'), dict):
        return UNKNOWN
    gate = acct['entry_gate']
    if gate.get('blocked') is False:
        return FIRING({})
    since, seen = when(gate.get('since')), when(acct.get('at')) or now
    if gate.get('blocked') is not True or since is None:
        return UNKNOWN
    if seen - since <= ENTRIES_BLOCKED:
        return FIRING({})  # closed, but not for 2 h yet: a stale read clears on the next cycle
    head, at = f'Kalshi demo entries blocked since {hhmm(since, now)}', iso(since)
    if gate.get('cause') == 'reads':
        return FIRING({'reads': {'text': f"{head}: the demo account's balance or positions reads disagree (stale "
                                         "snapshots)", 'since': at}})
    if gate.get('cause') != 'unaccounted_bets':
        return FIRING({'blocked': {'text': f'{head} (cause not named)', 'since': at}})
    bets = [b for b in gate.get('bets') or [] if isinstance(b, dict)]
    shown = [b for b in bets if isinstance(b.get('ticker'), str) and TICKER.fullmatch(b['ticker'])]
    items = {f"bet:{b['ticker']}": {
        'text': f"{head}: the positions read does not account for the bot's bet on {b['ticker']} (market closes "
                f"{hhmm(when(b.get('close_time')), now) if when(b.get('close_time')) else 'at an unknown time'})",
        'since': at} for b in shown}
    if len(shown) < len(bets) or not bets:
        items['bets'] = {'text': f"{head}: the positions read does not account for "
                                 f"{len(bets) - len(shown) or 'some'} of the bot's bets (ticker not shown)", 'since': at}
    return FIRING(items)


# The parts of a positions read that can hide the critical unfired stop (lab/core/notifications.py ``STOP_PARTS``, the
# checkpoint's ``unjudged`` that ``position_alerts`` serves), as an item of the ``position`` issue names them when the
# latest read could not judge them. A kill part is not one (#2342): the ``kill-rule`` class judges the kill (eval_kill).
UNJUDGED_PARTS = {'marks': "a held coin's mark under a minute stop", 'stops': 'the stops in force'}


def eval_position(alerts):
    """The open critical position incidents (lab/core/notifications.py ``position_alerts``: ``[{key, type, since, text,
    basis, unjudged}]``), one item each, keyed by the incident's own key, so each is one deduplicated item of one issue
    however often it is seen; its text is the incident's latest summary, so the body follows it without a new notice.
    Since #2214 the only critical one is a minute stop still through 15 minutes after its first sighting
    (``stop_through``). Parts the latest read could not judge (``unjudged``) are named on each item, so a firing issue
    never reads as the whole story (review of #726, #735).
    Unknown, never clear, when the store could not be read, its positions source is not fresh, or its last read could
    not judge the stops or a mark under one while none is open (``position_alerts`` gives None)."""
    if not isinstance(alerts, list):
        return UNKNOWN
    parts = sorted({p for a in alerts if isinstance(a, dict) and isinstance(a.get('unjudged'), list)
                    for p in a['unjudged'] if isinstance(p, str)})
    names = list(dict.fromkeys(UNJUDGED_PARTS.get(p, 'another part') for p in parts))
    listed = ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else ''.join(names)
    note = f' (the latest read could not judge {listed}, so another unfired stop would not be listed)' if names else ''
    items = {}
    for a in alerts:
        if isinstance(a, dict) and isinstance(a.get('key'), str) and isinstance(a.get('text'), str):
            kind = a['type'] if isinstance(a.get('type'), str) and re.fullmatch(r'[a-z_]{1,40}', a['type']) else 'position'
            items[a['key'][:160]] = {'text': f"{kind}: {' '.join(a['text'].split())[:300]}{note}",
                                     **({'since': iso(when(a['since']))} if when(a.get('since')) else {})}
    return FIRING(items)


def local_positions():
    """The service's own open critical position incidents (lab/core/notifications.py ``position_alerts`` over the store
    its notifications job writes in this process's ``LAB_LIVE_DIR``), or None. Service only: imported on use, so the
    workflow, which has no store, stays stdlib only."""
    from lab.core import notifications
    return notifications.position_alerts()


def read_positions(reader=None):
    """``reader()`` (default ``local_positions``) as a read: {'status', 'body', 'error'}, the error a class only."""
    try:
        body = (reader or local_positions)()
    except Exception as e:  # noqa: BLE001 - the class only, never a message
        return {'status': None, 'body': None, 'error': failure(e)}
    if not isinstance(body, list):
        return {'status': None, 'body': None, 'error': 'not refreshed'}
    return {'status': 200, 'body': body, 'error': None}


def local_boot():
    """The container's root file system ({total_mb, free_mb, used_pct}): on the production VM an overlay on the boot
    disk, which ``resources.disk`` (the volume) does not see."""
    import shutil
    du = shutil.disk_usage('/')
    return {'total_mb': round(du.total / 2**20, 1), 'free_mb': round(du.free / 2**20, 1),
            'used_pct': round(du.used / du.total * 100, 1) if du.total else None}


def read_boot(reader=None):
    """``reader()`` (default ``local_boot``) as a read: {'status', 'body', 'error'}, the error a class only."""
    try:
        body = (reader or local_boot)()
    except Exception as e:  # noqa: BLE001 - the class only, never a message
        return {'status': None, 'body': None, 'error': failure(e)}
    return {'status': 200, 'body': body, 'error': None} if isinstance(body, dict) else \
        {'status': None, 'body': None, 'error': 'bad shape'}


class PubSub:
    """The ``gcp`` class's subscription, with a token from the metadata server (the VM's own identity; no token is
    kept). ``pull`` returns [(ack_id, data bytes)]; ``ack`` acknowledges ack ids. Calls go through PRODUCTION (no
    proxy, no redirect), so the token reaches only Google."""

    def __init__(self, project, token, subscription):
        self.url = f'https://pubsub.googleapis.com/v1/projects/{project}/subscriptions/{subscription}'
        self.token = token

    @classmethod
    def from_metadata(cls, subscription):
        def md(path):
            req = urllib.request.Request(METADATA + path, headers={'Metadata-Flavor': 'Google'})
            with PRODUCTION.open(req, timeout=5) as r:
                return r.read().decode()
        return cls(md('project/project-id').strip(), json.loads(md('instance/service-accounts/default/token'))['access_token'],
                   subscription)

    def call(self, verb, body):
        req = urllib.request.Request(f'{self.url}:{verb}', method='POST', data=json.dumps(body).encode(),
                                     headers={'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json',
                                              'User-Agent': 'desk-alerts'})
        with PRODUCTION.open(req, timeout=TIMEOUT) as r:
            raw = r.read()
        return json.loads(raw) if raw else {}

    def pull(self):
        import base64
        got = self.call('pull', {'maxMessages': GCP_PULL_MAX, 'returnImmediately': True}).get('receivedMessages') or []
        return [(m['ackId'], base64.b64decode((m.get('message') or {}).get('data') or '')) for m in got
                if isinstance(m, dict) and isinstance(m.get('ackId'), str)]

    def ack(self, ack_ids):
        if ack_ids:
            self.call('acknowledge', {'ackIds': list(ack_ids)})


def incident_of(data):
    """A Cloud Monitoring notification (schema 1.2) as {id, policy, state, started_at, ended_at}, or None. Only the
    policy name and the times are kept: never the summary, the resource or any other payload field."""
    try:
        inc = json.loads(data).get('incident')
    except (ValueError, AttributeError):
        return None
    if not isinstance(inc, dict) or inc.get('state') not in ('open', 'closed') or not isinstance(inc.get('incident_id'), str):
        return None
    policy = ' '.join(str(inc.get('policy_name') or 'unnamed policy').split())[:120]
    at = lambda v: iso(datetime.fromtimestamp(v, timezone.utc)) if isinstance(v, (int, float)) and v > 0 else None  # noqa: E731
    return {'id': inc['incident_id'][:200], 'policy': policy, 'state': inc['state'],
            'started_at': at(inc.get('started_at')), 'ended_at': at(inc.get('ended_at'))}


def gcp_state_path():
    return os.path.join(os.environ['LAB_LIVE_DIR'], GCP_STATE)


def read_gcp(pubsub=None, path=None, now=None):
    """The open Cloud Monitoring incidents as a read: {'status', 'body': [{id, policy, started_at}], 'error'}. Pulls the
    subscription (``pubsub``; default the one ``ALERTS_GCP_SUBSCRIPTION`` names, ``PubSub.from_metadata``), folds each
    incident into the state file (``path``, default ``gcp_state_path()``: 'open' adds it, 'closed' removes it and remembers its id for GCP_FORGET, so a late or
    repeated 'open' cannot bring it back), writes the file, and only then acknowledges the messages, so a crash between
    the two redelivers them and the fold repeats harmlessly. Unreadable messages are acknowledged and dropped. No token
    (no metadata server: the PC, a test), a refused pull or an unreadable state file: an error, so the class is unknown
    and its issue is untouched, never cleared. Without ``ALERTS_GCP_SUBSCRIPTION`` (staging, the PC, CI) nothing is
    read at all."""
    now = now or datetime.now(timezone.utc)
    subscription = os.environ.get(GCP_SUBSCRIPTION, '').strip()
    if pubsub is None and not re.fullmatch(r'[A-Za-z][\w.~+%-]{2,254}', subscription):
        return {'status': None, 'body': None, 'error': f'{GCP_SUBSCRIPTION} not set'}
    try:
        path = path or gcp_state_path()
        try:
            with open(path, encoding='utf-8') as f:
                state = json.load(f)
        except FileNotFoundError:
            state = {}
        opened, closed = dict(state.get('open') or {}), dict(state.get('closed') or {})
        pubsub = pubsub or PubSub.from_metadata(subscription)
        messages = pubsub.pull()
        for _, data in messages:
            inc = incident_of(data)
            if not inc:
                continue
            if inc['state'] == 'closed':
                opened.pop(inc['id'], None)
                closed[inc['id']] = iso(now)
            elif inc['id'] not in closed:
                opened[inc['id']] = {'policy': inc['policy'], 'started_at': inc['started_at']}
        closed = {k: v for k, v in closed.items() if when(v) and now - when(v) < GCP_FORGET}
        tmp = f'{path}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'open': opened, 'closed': closed}, f, sort_keys=True)
        os.replace(tmp, path)
        pubsub.ack([ack for ack, _ in messages])
    except Exception as e:  # noqa: BLE001 - the class only, never a message (it could carry a URL)
        return {'status': None, 'body': None, 'error': failure(e)}
    return {'status': 200, 'body': [{'id': k, **v} for k, v in sorted(opened.items())], 'error': None}


def eval_gcp(incidents):
    """One item per alert policy with an open incident (several incidents of one policy are one item, since its
    earliest start), keyed by the policy's name. Unknown when the subscription or the state could not be read."""
    if not isinstance(incidents, list):
        return UNKNOWN
    items = {}
    for inc in incidents:
        if not isinstance(inc, dict) or not isinstance(inc.get('policy'), str):
            continue
        key, since = f"policy:{inc['policy']}", inc.get('started_at')
        old = items.get(key, {}).get('since')
        if old and (not since or old < since):
            since = old
        items[key] = {'text': f"{inc['policy']}: open" + (f' since {since}' if since else ''),
                      **({'since': since} if since else {})}
    return FIRING(items)


def evaluate(snap, now):
    """Every class's Result from one production read. A class whose inputs were not read is 'unknown'. A ``LOCAL``
    class is judged only when the read carries it (the service's own job)."""
    h = snap['healthz']
    body = lambda key: snap[key]['body'] if not snap[key]['error'] else None  # noqa: E731
    system, desk, activity = body('system'), body('desk'), body('activity')
    local = ({'position': eval_position(body('position'))} if 'position' in snap else {}) | \
        ({'gcp': eval_gcp(body('gcp'))} if 'gcp' in snap else {})
    boot = body('boot') if 'boot' in snap else None
    jobs, venues = eval_jobs(system, now, boot), eval_venue_read(system, desk, now)
    return local | {
        'healthz': eval_healthz(h, now),
        'api': eval_api(snap),
        'jobs': jobs,
        'activity-errors': eval_activity(activity, now, coverage(system, jobs, venues)),
        'kill-rule': eval_kill(desk),
        'nav-divergence': eval_nav_divergence(desk, now),
        'crypto-session': eval_crypto_session(h),
        'fill-record': eval_fill_record(system, activity, now),
        'venue-read': venues,
        'kalshi-entries': eval_kalshi_entries(desk, now),
        'crypto-venue': eval_crypto_venue(h),
    }


def in_service(h, system, now):
    """The handover rule (#454): does the service's own hourly alerts job cover IN_SERVICE this hour? Returns
    (covered, the alerts-stale Result, why). Judged from /healthz ``alerts_last_run`` (public: when the job last
    completed a run without a failure, in this process) and, when readable, /api/system: the job's row in ``sources``
    (``job: alerts``) and the process start (``resources.uptime_hours``).
    * Covered: the job is neither disabled nor failing, and its last good run is at most IN_SERVICE_FRESH (90 min) old;
      a process that has not finished its first run counts from its start, so a deploy does not hand over (the first
      run comes in the scheduler's first pass). The workflow then checks only ``healthz`` and ``alerts-stale``, and
      its ``watchdog`` issue is handed back (``COVERED``).
    * Otherwise (disabled, including DESK_PAUSE=1; failing, late, stale, or not reported: unreachable or a release
      without the job) the workflow runs FULL, as before #454, plus alerts-stale. It reports the service's classes
      in its own ``watchdog`` issue (``watchdog_result``), never in theirs.
    alerts-stale fires only once an enabled job has had no good run for ALERTS_STALE (150 min, since the restart if it
    had none): two hourly runs missed or failed. A single failed run hands over at once (its good runs either side
    are about 120 min apart) but never opens an issue.
    No race between the two callers (#514 RISK): whatever this rule decides, and however the service's job changes
    while a workflow run is in flight, they never write the same issue (``OWNED``). A decision made on stale data
    only moves the service's findings between the service's issues and the workflow's ``watchdog`` issue; it never
    lets a clear observation of one caller overwrite, or close, the other's firing observation.
    Coverage gap: a job that stops leaves IN_SERVICE unwatched until the first workflow run after its last good run +
    90 min, i.e. 90 min plus the gap between scheduled workflow runs, which GitHub does not keep hourly (3-9 h observed,
    #454); alerts-stale opens at the first workflow run after 150 min."""
    body = h['body'] if not h['error'] and isinstance(h['body'], dict) else {}
    if 'alerts_last_run' not in body:
        return False, UNKNOWN, '/healthz does not report the alerts job (unreachable, or an older release)'
    last = when(body['alerts_last_run'])
    rows = (system or {}).get('sources')
    row = next((s for s in rows if isinstance(s, dict) and s.get('job') == 'alerts'), {}) if isinstance(rows, list) else {}
    status, started = row.get('status'), process_start(system, now)
    if status == 'disabled':
        return False, FIRING({}), str(row.get('error') or 'disabled')
    since = last or started
    if since is None:  # no good run and no uptime (/api/system unreadable): disabled or restarting, it cannot tell
        return False, UNKNOWN, 'no run reported'
    failing = f"failing ({error_class(row.get('error'))})" if status == 'error' else ''
    if now - since > ALERTS_STALE:
        text = "the service's alerts job has had no good run since " + (
            hhmm(last, now) if last else f'the restart at {hhmm(started, now)}') + (f'; {failing}' if failing else '')
        return False, FIRING({'stale': {'text': text, 'since': iso(since)}}), 'stale' + (f', {failing}' if failing else '')
    late = 'late' if now - since > IN_SERVICE_FRESH else ''
    if late or failing:  # handed over, but no alerts-stale yet: one failed or late run is not an alert
        return False, FIRING({}), ', '.join(filter(None, (late, failing)))
    return True, FIRING({}), f'last good run {hhmm(last, now)}' if last else f'restarted at {hhmm(started, now)}, first run pending'


COVERED = Result('clear', note='covered')  # the watchdog issue while the service's job covers its classes again


def classes_in(items):
    """The classes a ``watchdog`` issue's items belong to (keys are '<class>: <key>')."""
    return sorted({key.split(': ', 1)[0] for key in items})


def watchdog_result(results):
    """The workflow's one issue for the service's classes while the service's job does not cover them: every firing
    item of IN_SERVICE from this run's full check, keyed '<class>: <key>' (activity errors: each fold with its count
    in the window). A class this run could not judge is ``carry``: its earlier items stay, as unknown never clears. A
    class judged in part (its own ``carry``, e.g. a nav-divergence sleeve it could not compare) reports what it judged
    and carries the rest as '<class>: <key>' (#592 RISK)."""
    items, carry = {}, []
    for cls in REMOTE:  # a LOCAL class is the service's own record: the workflow cannot judge it, so it never carries it
        r = results.get(cls, UNKNOWN)
        if r.status == 'unknown' and not r.carry:
            carry.append(cls)
        elif cls == 'activity-errors':
            folds = {}
            for e in r.events or []:
                folds[e['fold']] = folds.get(e['fold'], 0) + e['n']
            for fold, n in folds.items():
                items[f'{cls}: {fold}'] = {'text': f'{cls}: {fold}: {n}× in the last {ACTIVITY_WINDOW.seconds // 60} min'}
        else:
            for key, item in r.items.items():
                items[f'{cls}: {key}'] = {'text': f"{cls}: {item['text']}",
                                          **({'since': item['since']} if item.get('since') else {})}
            carry += [f'{cls}: {key}' for key in r.carry]
    return Result('firing' if items else 'clear', items, carry=carry)


# ------------------------------------------------------------------ GitHub issues

class AlertIssueOpen(Exception):
    """A create refused: an open issue already has this title (one whose labels GitHub dropped, or the other
    writer's)."""


class LabelsDropped(Exception):
    """A created issue came back without its labels: GitHub drops them silently for an account without push access."""


class GitHub:
    """The issue calls the workflow and the service need, with the workflow token or ALERTS_GITHUB_TOKEN (issues:
    write), through GITHUB_OPENER (same-origin redirects only)."""

    def __init__(self, repo, token):
        self.repo, self.token = repo, token

    def request(self, method, url, body=None):
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Authorization': 'Bearer ' + self.token, 'Accept': 'application/vnd.github+json',
                                              'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'desk-alerts'})
        with GITHUB_OPENER.open(req, timeout=TIMEOUT) as r:
            raw = r.read()
        return json.loads(raw) if raw else None

    def call(self, method, path, body=None):
        return self.request(method, f'https://api.github.com/repos/{self.repo}{path}', body)

    def login(self):
        """The token's own account (GET /user, which needs no permission), or None."""
        me = self.request('GET', 'https://api.github.com/user')
        return me.get('login') if isinstance(me, dict) else None

    def alert_issues(self):
        """Issues labelled ``alert`` (open and closed), most recently updated first."""
        items = self.call('GET', '/issues?labels=alert&state=all&sort=updated&direction=desc&per_page=100') or []
        return [i for i in items if 'pull_request' not in i]

    def ensure_label(self, name, color, description):
        try:
            self.call('POST', '/labels', {'name': name, 'color': color, 'description': description})
        except urllib.error.HTTPError as e:
            if e.code != 422:  # 422: it exists
                raise

    def create(self, title, body, labels):
        """A new issue, capped (QA #514 SEC-5). The next run finds an issue only by its labels, so an unlabelled one
        would be opened again every hour. A create is refused while an open issue has the same title (the 100 newest
        open issues), and a created issue must come back with every label. Either way the class fails, visibly."""
        recent = self.call('GET', '/issues?state=open&sort=created&direction=desc&per_page=100') or []
        if any(isinstance(i, dict) and i.get('title') == title and 'pull_request' not in i for i in recent):
            raise AlertIssueOpen()
        issue = self.call('POST', '/issues', {'title': title, 'body': body, 'labels': labels})
        kept = {l.get('name') if isinstance(l, dict) else l
                for l in (issue.get('labels') if isinstance(issue, dict) else None) or []}
        if not set(labels) <= kept:
            raise LabelsDropped()
        return issue

    def update(self, number, **fields):
        return self.call('PATCH', f'/issues/{number}', fields)

    def comment(self, number, body):
        return self.call('POST', f'/issues/{number}/comments', {'body': body})


def state_of(issue):
    m = MARKER.search((issue or {}).get('body') or '')
    try:
        return json.loads(m.group(1)) if m else {}
    except ValueError:
        return {}


def class_of(issue):
    for label in issue.get('labels') or []:
        name = label.get('name') if isinstance(label, dict) else label
        if isinstance(name, str) and name.startswith('alert:') and name[6:] in CLASSES:
            return name[6:]
    return None


def writer_of(cls):
    """The one caller that writes this class's issue (``OWNED``), as the issue's footer names it."""
    return 'the `alerts` workflow' if cls in WORKFLOW else "the service's hourly `alerts` job"


def render(cls, state, now, run_url=None, mention=None):
    items = state.get('items') or {}
    head = f"**{CLASSES[cls]}**: firing since {hhmm(when(state.get('opened')), now)}; last seen {hhmm(when(state.get('last_seen')), now)}"
    if cls == 'activity-errors':  # events: when the first counted one happened, and the newest
        first = min((f.get('first') for f in (state.get('folds') or {}).values() if f.get('first')), default=None)
        head = f"**{CLASSES[cls]}**: first at {hhmm(when(first), now)}, newest at {hhmm(when(state.get('last_seen')), now)}"
    if state.get('resolved'):
        head += f"; {'handed back' if state.get('handback') else 'cleared'} at {hhmm(when(state['resolved']), now)}"
    elif state.get('clear_since') and state.get('handback'):  # the watchdog's items are its last report, not a clear
        head += (f"; handed back since {hhmm(when(state['clear_since']), now)} to the service's own issues, which carry "
                 f"these classes now; the items below are the watchdog's last report; closes at "
                 f"{hhmm(close_time(cls, state), now)}")
    elif state.get('clear_since'):
        head += f"; clear since {hhmm(when(state['clear_since']), now)}, closes at {hhmm(close_time(cls, state), now)} if it stays clear"
    lines = [head + '.', '']
    if cls == 'activity-errors':
        folds = state.get('folds') or {}
        for key, f in sorted(folds.items(), key=lambda kv: kv[1].get('last') or '', reverse=True):
            lines.append(f"- {key}: {f['n']}× (first {hhmm(when(f.get('first')), now)}, last {hhmm(when(f.get('last')), now)})")
    else:
        for key, item in sorted(items.items()):
            since = f" (since {hhmm(when(item.get('since')), now)})" if item.get('since') and 'since' not in item['text'] else ''
            item_cls, carried = key.split(': ', 1)[0], state.get('carried') or ()
            if cls == 'watchdog' and item_cls in carried:  # a class not judged this run: kept, not seen
                checked = when((state.get('checked') or {}).get(item_cls))
                since += f" (not checked this run; last checked {hhmm(checked, now)})" if checked else ' (not checked this run)'
            elif key in carried:  # an item its class could not judge this run (#592: a sleeve not compared): kept
                since += ' (not checked this run)'
            lines.append(f"- {item['text']}{since}")
    lines += ['', HINTS[cls], '',
              f"_Kept by ops/jobs/alerts.py, {writer_of(cls)} (its only writer)"
              f"{f', [latest run]({run_url})' if run_url else ''}. " + (
                  "It comments when a class first appears here and then at most once per class per 6 h (a latched kill "
                  "only when the set of latched kills changes), and closes the issue once its full check is clear, or "
                  "the service's job covers these classes again (a handback), and 6 h have passed since its last "
                  "notification._" if cls == 'watchdog' else
                  "It comments at most once per 6 h (a latched kill only when the set of latched kills changes), and "
                  "closes the issue once the condition has cleared and 6 h have passed since its last notification._"),
              ''] + ([f'cc @{mention}', ''] if mention else []) + [
              f"<!-- alerts-state {json.dumps(state, sort_keys=True, separators=(',', ':'))} -->"]
    return '\n'.join(lines)


def summary(cls, state, now, keys=None):
    """The items in one line (``keys``: only those)."""
    if cls == 'activity-errors':
        folds = state.get('folds') or {}
        return '; '.join(f"{k} {f['n']}×" for k, f in sorted(folds.items())) or 'no events'
    carried = state.get('carried') or ()
    return '; '.join(i['text'] + (' (not checked this run)' if held(cls, k, carried) else '')
                     for k, i in sorted((state.get('items') or {}).items()) if keys is None or k in keys) or 'no items'


def latched(key):
    """Is item ``key`` a latched kill: ``kill:<id>`` (eval_kill), or the watchdog's ``kill-rule: kill:<id>``? A steady
    state until someone revives it by hand, so never a new sighting (#860)."""
    parts = key.split(': ', 1)
    return parts[-1].startswith('kill:') and (len(parts) == 1 or parts[0] == 'kill-rule')


def latched_change(state, fresh):
    """Record in ``fresh`` the latched kills it lists (``acknowledged``) and return what changed against the open issue's
    ``state``: (newly latched keys, revived keys). An item only carried this run stays listed, so it is no change. An
    open issue written before this rule (no ``acknowledged`` key) has already announced the latched kills it lists."""
    before = set(state['acknowledged'] if 'acknowledged' in state else [k for k in state.get('items') or {} if latched(k)])
    after = {k for k in fresh['items'] if latched(k)}
    if before or after:
        fresh['acknowledged'] = sorted(after)
    return sorted(after - before), sorted(before - after)


def kill_name(text):
    """The sleeve a latched kill's item text names ('News drift: kill rule latched, …' -> 'News drift')."""
    text = text.split(': ', 1)[1] if text.startswith('kill-rule: ') else text
    return text.split(': kill rule latched', 1)[0]


def change_notice(state, fresh, new, gone, now):
    """The one comment a change of the latched set makes, naming it: the new items as listed, the revived by sleeve."""
    parts = ([f"newly latched: {'; '.join(fresh['items'][k]['text'] for k in new)}"] if new else []) + \
            ([f"revived: {', '.join(kill_name((state.get('items') or {}).get(k, {}).get('text') or k) for k in gone)}"]
             if gone else [])
    return f"Latched kills changed at {hhmm(now, now)}: {'; '.join(parts)}"


def held(cls, key, carry):
    """Is the earlier item ``key`` one this run could not judge (``Result.carry``, or a state's ``carried``)? Those
    name item keys and, for the watchdog, whole classes."""
    return key in carry or (cls == 'watchdog' and key.split(': ', 1)[0] in carry)


NOTED = ('nav-divergence',)  # classes whose open issue comments again only when an item moved (``noted_change``)
NOTED_FIELDS = ('gap', 'stale')


def noted(items):
    return {k: {f: i.get(f) for f in NOTED_FIELDS} for k, i in items.items()}


def noted_change(state, fresh):
    """#2236 (#1561: 58 comments in 14 days for one finding): the items of a ``NOTED`` class that are news against the
    open issue's ``noted`` record: new, their gap moved by NAV_RENOTIFY or more, or their staleness flipped. Records in
    ``fresh`` what stays noted. An item only carried this run is never news. An open issue written before this rule
    (no ``noted``) has announced what it lists, at this run's values."""
    before = state.get('noted') if isinstance(state.get('noted'), dict) else noted(fresh['items'])
    fresh['noted'] = {k: v for k, v in before.items() if k in fresh['items']}
    out = []
    for k, i in fresh['items'].items():
        prev = before.get(k)
        if k in (fresh.get('carried') or ()) or num(i.get('gap')) is None:
            continue
        if not isinstance(prev, dict) or num(prev.get('gap')) is None or abs(i['gap'] - prev['gap']) >= NAV_RENOTIFY \
                or bool(i.get('stale')) != bool(prev.get('stale')):
            out.append(k)
    return out


def merge_items(old, new, now):
    """Current items, keeping each one's start from earlier runs (else the data's, else now), and what a ``NOTED``
    class compares (``NOTED_FIELDS``)."""
    out = {}
    for key, item in new.items():
        prev = old.get(key) or {}
        out[key] = {'text': item['text'], 'since': prev.get('since') or item.get('since') or iso(now),
                    **{f: item[f] for f in NOTED_FIELDS if f in item}}
    return out


def plan_class(cls, result, issue, now):
    """What to do for one class: ([(action, fields)], new state), action in create|reopen|update|comment|close|muted.
    Pure, so the tests can drive the open, repeat, rate-limit, clear, reopen and mute paths. Unknown changes nothing.
    A result judged in part (``carry``) keeps the open issue's earlier items for what it could not judge, marked
    ``carried`` (shown "not checked this run"); a run that only carries is not a sighting and never notifies. So an
    item clears only when a run has judged it: a firing sleeve whose NAVs can no longer be compared keeps the issue
    open (#592 RISK)."""
    if result.status == 'unknown' and not result.carry:
        return [], None
    state = state_of(issue) if issue else {}
    is_open = bool(issue) and issue.get('state') == 'open'
    last_notified = when(state.get('last_notified'))
    firing, items = result.status == 'firing', result.items
    carried = []
    if is_open and result.carry:  # what this run could not judge keeps its earlier items: unknown never clears
        kept = {k: v for k, v in (state.get('items') or {}).items() if k not in items and held(cls, k, result.carry)}
        carried = sorted({k if k in result.carry else k.split(': ', 1)[0] for k in kept})  # an item, or the watchdog's class
        items = {**kept, **items}
        firing = bool(items)

    if cls == 'activity-errors':  # firing = error events that no issue of this class has counted yet
        seen = dict(state.get('seen') or {})
        new = sorted((e for e in result.events if e['id'] not in seen), key=lambda e: e['at'])
        folds = {k: dict(v) for k, v in (state.get('folds') or {}).items()} if is_open else {}
        for e in new:
            f = folds.setdefault(e['fold'], {'n': 0, 'first': e['at'], 'last': e['at']})
            f['n'] += e['n']
            f['last'] = max(f['last'], e['at'])
            seen[e['id']] = e['at']
        cutoff = iso(now - ACTIVITY_CLEAR - ACTIVITY_WINDOW)
        state = {**state, 'folds': folds, 'seen': {k: v for k, v in seen.items() if v >= cutoff}}
        if new:
            state['last_seen'] = new[-1]['at']
        firing, items = bool(new), {k: {'text': k} for k in folds}

    if firing:
        fresh = {'class': cls, 'items': merge_items((state.get('items') or {}) if is_open else {}, items, now),
                 'last_seen': state['last_seen'] if cls == 'activity-errors' else iso(now)}
        if cls == 'activity-errors':
            fresh.update(folds=state['folds'], seen=state['seen'])
        if cls == 'watchdog' or carried:  # what this run saw, and what it only carried (shown as such, RISK168)
            fresh['carried'] = carried
        if cls == 'watchdog':
            fresh['checked'] = {**(state.get('checked') or {}), **dict.fromkeys(classes_in(result.items), iso(now))}
        if carried and not result.items:  # nothing seen this run, only carried: not a new sighting
            fresh['last_seen'] = state.get('last_seen') or fresh['last_seen']
        new, gone = latched_change(state if is_open else {}, fresh)  # #860: a latched kill is noted once
        if is_open:
            fresh.update(opened=state.get('opened') or iso(now), last_notified=state.get('last_notified'))
            if state.get('flapping'):
                fresh['flapping'] = True
            if cls == 'watchdog':  # one issue for several classes: each class notifies at most once per 6 h
                return watchdog_notice(state, fresh, now, result.carry, new, gone)
            if cls in PER_ITEM:  # one issue for several incidents: each notifies at once, then at most once per 6 h
                return item_notice(state, fresh, now)
            if new or gone:  # the latched set changed: one comment naming it, at once (a new kill is news)
                fresh['last_notified'] = iso(now)
                return [('comment', {'text': change_notice(state, fresh, new, gone, now)}), ('update', {})], fresh
            if cls in NOTED:  # noted once; again only when an item moved, and at most once per 6 h (#2236)
                moved = noted_change(state, fresh)
                if not moved or (last_notified and now - last_notified < RATE_LIMIT):
                    return [('update', {})], fresh
                fresh['last_notified'] = iso(now)
                fresh['noted'].update(noted({k: fresh['items'][k] for k in moved}))
                return [('comment', {'text': f"Changed at {hhmm(now, now)}: {summary(cls, fresh, now, moved)}"}),
                        ('update', {})], fresh
            live =[k for k in fresh['items'] if not latched(k)]  # what a repeat is about: never a latched kill
            if not live or (last_notified and now - last_notified < RATE_LIMIT) or (carried and not result.items):
                return [('update', {})], fresh  # a repeat inside the rate limit, or only carried: refresh the body only
            fresh['last_notified'] = iso(now)  # the comment first: a stop between the two repeats it, never drops it
            n = len(fresh['items']) - len(live)
            quiet = f" ({n} latched kill{'s' if n > 1 else ''} unchanged, listed in the body)" if n else ''
            return [('comment', {'text': f"Still firing at {hhmm(now, now)}: {summary(cls, fresh, now, live)}{quiet}"}),
                    ('update', {})], fresh
        fresh.update(opened=iso(now), last_notified=iso(now))
        if cls == 'watchdog':
            fresh['notified'] = dict.fromkeys(classes_in(fresh['items']), iso(now))
        if cls in PER_ITEM:
            fresh['notified'] = dict.fromkeys(fresh['items'], iso(now))
        if cls in NOTED:
            fresh['noted'] = noted(fresh['items'])
        resolved = when(state.get('resolved'))
        if issue and not resolved and last_notified and now - last_notified < RATE_LIMIT:
            return [('muted', {})], None  # closed by a person: muted for 6 h from its last notification
        if issue and resolved and now - resolved < REOPEN_WITHIN:
            fresh['flapping'] = True  # back within 6 h of our close: from now on it closes only after 6 h clear
            return [('reopen', {}),('comment', {'text': f"Firing again at {hhmm(now, now)}: {summary(cls, fresh, now)}"})], fresh
        return [('create', {})], fresh

    if not is_open:
        return [], None
    # Clear. The issue closes only when it is past BOTH the clear time and the 6 h rate limit since its last
    # notification. Otherwise a condition that fires one run in three would close and reopen all day, and the close
    # and reopen comments (plus GitHub's own state-change notifications) would bypass the rate limit (QA, #105).
    # Until then it stays open and quiet, and the body says when it can close.
    last_seen = when(state.get('last_seen'))
    closes_at = close_time(cls, state)
    if cls != 'watchdog':  # every item it listed was judged this run: none is carried any more
        state = {k: v for k, v in state.items() if k != 'carried'}
    if cls == 'watchdog':  # handed back: the service's job covers the classes again (its body says so, not "clear")
        state = {**state, 'handback': result.note == 'covered'}
    # fixed_at: the first clear run's time, what ops/dora.py measures time to restore by. It survives the close; a
    # re-fire before the close drops it (the firing path builds its state afresh).
    fixed_at = state.get('fixed_at') or state.get('clear_since') or iso(now)
    if closes_at and now < closes_at:
        return [('update', {})], {**state, 'clear_since': state.get('clear_since') or iso(now), 'fixed_at': fixed_at}
    state = {**state, 'resolved': iso(now), 'last_notified': iso(now), 'fixed_at': fixed_at}
    state.pop('clear_since', None)
    state.pop('acknowledged', None)  # a reopen or a new issue acknowledges its latched kills afresh
    cleared = f"condition cleared at {hhmm(when(fixed_at), now)}"
    text = f"Cleared: not seen since {hhmm(last_seen, now)}; {cleared}. Closing."
    if cls == 'watchdog':  # its scope is the workflow's own full check: it never announces a class's recovery
        text = ("The service's alerts job covers these classes again, and its own issues carry them from here. Closing."
                if result.note == 'covered' else
                f"Cleared: the watchdog's full check has found nothing since {hhmm(last_seen, now)}; {cleared}. Closing.")
    return [('comment', {'text': text}), ('close', {})], state


def watchdog_notice(state, fresh, now, carry=(), new=(), gone=()):
    """The open ``watchdog`` issue while it fires: a comment naming the classes not notified within RATE_LIMIT (a
    class newly firing notifies at once, as its own issue would), else a silent body refresh. A class this run could
    not judge (``carry``), or an item of a class it judged in part, keeps its items but is never announced again from
    them. A latched kill counts only while its class first appears; after that it never makes its class due, and a
    change of the latched set (``new``, ``gone``: #860) is its own comment, at once."""
    notified = dict(state.get('notified') or {})
    seen = {k: i for k, i in fresh['items'].items() if not held('watchdog', k, carry)
            and (not latched(k) or k.split(': ', 1)[0] not in notified)}
    due = [c for c in classes_in(seen) if not when(notified.get(c)) or now - when(notified[c]) >= RATE_LIMIT]
    fresh['notified'] = {**notified, **dict.fromkeys(due, iso(now))}
    if (new or gone) and 'kill-rule' not in due:
        fresh['notified']['kill-rule'] = iso(now)
        fresh['last_notified'] = iso(now)
        return [('comment', {'text': change_notice(state, fresh, new, gone, now)}), ('update', {})], fresh
    if not due:
        return [('update', {})], fresh
    fresh['last_notified'] = iso(now)
    texts = '; '.join(i['text'] for k, i in sorted(seen.items()) if k.split(': ', 1)[0] in due)
    return [('comment', {'text': f"Firing at {hhmm(now, now)}: {texts}"}), ('update', {})], fresh


def item_notice(state, fresh, now):
    """The open issue of a ``PER_ITEM`` class while it fires: a comment naming the items not notified within RATE_LIMIT
    (a new critical incident notifies at once, as a new issue would), else a silent body refresh. An item that cleared
    keeps its notification time for RATE_LIMIT, so one that comes back within 6 h does not notify again."""
    notified = {k: v for k, v in (state.get('notified') or {}).items()
                if isinstance(v, str) and when(v) and (k in fresh['items'] or now - when(v) < RATE_LIMIT)}
    due = [k for k in sorted(fresh['items']) if not when(notified.get(k)) or now - when(notified[k]) >= RATE_LIMIT]
    fresh['notified'] = {**notified, **dict.fromkeys(due, iso(now))}
    if not due:
        return [('update', {})], fresh
    fresh['last_notified'] = iso(now)
    return [('comment', {'text': f"Firing at {hhmm(now, now)}: " + '; '.join(fresh['items'][k]['text'] for k in due)}),
            ('update', {})], fresh


def close_time(cls, state):
    """The earliest time an open, clear issue may close: its clear time after the last sighting, and the rate limit
    after its last notification, whichever is later. None when neither is known (it closes at once)."""
    last_seen, last_notified = when(state.get('last_seen')), when(state.get('last_notified'))
    clear_for = CLEAR_AFTER_BY_CLASS.get(cls, CLEAR_AFTER)
    if state.get('flapping'):  # reopened once already: it must stay clear for the whole rate limit before closing again
        clear_for = max(clear_for, RATE_LIMIT)
    times = ([last_seen + clear_for] if last_seen else []) + \
            ([last_notified + RATE_LIMIT] if last_notified else [])
    return max(times) if times else None


def latest_by_class(issues):
    """Per class, its open issue, else its most recently updated closed one."""
    out = {}
    for issue in issues:
        cls = class_of(issue)
        if not cls:
            continue
        cur = out.get(cls)
        if cur is None or (issue.get('state') == 'open' and cur.get('state') != 'open'):
            out[cls] = issue
    return out


def reconcile(results, issues, gh, now, dry_run=False, run_url=None, log=print, mention=None, owned=None):
    """Apply each class's plan to GitHub (or only print it with ``dry_run``). Returns ([(class, action)], failed
    classes); a GitHub error on one class is reported and the other classes still run. ``mention`` (a login, see
    ``mention_for``) is @-mentioned in every body and in a reopen's comment, so a new or reopened issue notifies it.
    ``owned`` (``run`` always passes its caller's ``OWNED``) limits it to that caller's classes: another caller's issue
    is never planned from, nor written, whatever ``results`` holds (one writer per issue, #514 RISK)."""
    by_class = latest_by_class(issues)
    done, failed = [], []
    for cls in CLASSES:
        if owned is not None and cls not in owned:
            continue
        issue = by_class.get(cls)
        actions, state = plan_class(cls, results.get(cls, UNKNOWN), issue, now)  # a class not evaluated: unchanged
        try:
            for action, fields in actions:
                done.append((cls, action))
                number = issue.get('number') if issue else None
                text = fields.get('text')
                log(f"{'[dry-run] ' if dry_run else ''}{cls}: {action}" + (f' #{number}' if number and action != 'create' else '')
                    + (f': {text}' if text else f': {summary(cls, state, now)}' if state and action in ('create', 'reopen') else ''))
                if dry_run or action == 'muted':
                    continue
                if action == 'create':
                    gh.ensure_label('alert', 'b60205', 'Production alert (ops/jobs/alerts.py)')
                    gh.ensure_label(f'alert:{cls}', 'd93f0b', f'Alert class: {CLASSES[cls]}')
                    issue = gh.create(f'[alert] {CLASSES[cls]}', render(cls, state, now, run_url, mention), ['alert', f'alert:{cls}'])
                elif action == 'reopen':
                    gh.update(issue['number'], state='open', body=render(cls, state, now, run_url, mention))
                elif action == 'update':
                    body = render(cls, state, now, run_url, mention)
                    if body != issue.get('body'):
                        gh.update(issue['number'], body=body)
                elif action == 'comment':  # a mention in the reopen's comment: a body edit may notify nobody
                    reopened = mention and any(a == 'reopen' for a, _ in actions)
                    gh.comment(issue['number'], text + (f' cc @{mention}' if reopened else ''))
                elif action == 'close':
                    gh.update(issue['number'], body=render(cls, state, now, run_url, mention), state='closed', state_reason='completed')
        except Exception as e:  # never a payload: the class of the failure only
            failed.append(cls)
            log(f'::error::{cls}: GitHub call failed ({failure(e)})')
    return done, failed


def report(results, now, log=print):
    for cls, r in results.items():
        if cls == 'activity-errors':
            folds = {}
            for e in r.events or []:
                folds[e['fold']] = folds.get(e['fold'], 0) + e['n']
            log(f"  {cls}: {'unknown' if r.status == 'unknown' else f'{len(r.events)} error events in the last {ACTIVITY_WINDOW.seconds // 60} min'}"
                + ''.join(f'\n    - {k}: {n}×' for k, n in sorted(folds.items())))
            continue
        log(f'  {cls}: {r.status}' + ''.join(f"\n    - {i['text']}" for _, i in sorted(r.items.items()))
            + ''.join(f'\n    - not judged this run: {k}' for k in (r.carry if cls != 'watchdog' else ())))


def mention_for(notify, identity):
    """Who the service's new and reopened issues @-mention: ``notify`` (ALERTS_NOTIFY) when it is a GitHub login and
    not the token's own account ``identity``, else None. GitHub notifies nobody of their own activity, a mention of
    themselves included, so a token of that very account mentions nobody. An unknown identity (GET /user failed)
    mentions: a mention of oneself is merely silent."""
    if not isinstance(notify, str) or not LOGIN.fullmatch(notify):
        return None
    return None if isinstance(identity, str) and identity.lower() == notify.lower() else notify


def redacted(value, redact):
    """A production read with ``redact`` applied to every string in it, keys included, before anything is evaluated:
    every issue text and log line derives from it, and masking digits first (``mask``) would split a secret that
    contains any (the service's secret environment values, QA #514 SEC-4)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redacted(k, redact): redacted(v, redact) for k, v in value.items()}
    if isinstance(value, list):
        return [redacted(v, redact) for v in value]
    return value


def run(base, repo, analyst_token, github_token, dry_run=False, writer='workflow', watchdog=False, run_url=None,
        log=print, now=None, redact=None, mention=None, positions=None, gcp=None, boot=None):
    """One check: read production at ``base``, evaluate, and reconcile the issues ``writer`` owns (``OWNED``), never
    another caller's. ``writer='service'`` is the service's hourly job (terminal/scheduler.py ``alerts_job``): the
    per-class issues of IN_SERVICE, with ``redact`` (text -> text, applied to the whole read first: ``redacted``) and
    ``mention`` (``mention_for``). ``writer='workflow'`` (the CLI, and the alerts workflow with ``watchdog``):
    ``healthz``, ``alerts-stale`` and ``watchdog``; its full check of IN_SERVICE is reported in the ``watchdog``
    issue (``watchdog_result``). With ``watchdog`` the handover rule (``in_service``) decides whether that full check
    runs at all. The service's writer also judges the ``LOCAL`` classes from its own records: ``positions`` (a callable,
    default ``local_positions``) gives the open critical position incidents, ``gcp`` (a ``read_gcp`` stand-in, default
    ``read_gcp``) the open Cloud Monitoring incidents; ``boot`` (default ``local_boot``) reads the boot disk for
    ``jobs``. Returns {'code': 0 or 1 (a GitHub call
    failed, or no GitHub token to write with), 'done': [(class, action)], 'failed': [class]}. Nothing it logs or
    returns carries a token."""
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    root, results, full = base.rstrip('/'), {}, True
    if watchdog:  # /healthz and /api/system first; the rest only when the workflow runs the full check
        snap = read_production(root, analyst_token, now, parts=('system',))
        system = snap['system']['body'] if not snap['system']['error'] and isinstance(snap['system']['body'], dict) else None
        covered, results['alerts-stale'], why = in_service(snap['healthz'], system, now)
        full = not covered
        log(f"in-service alerts job: {why}: " + ("full check, reported in the workflow's watchdog issue" if full else
                                                 'the service owns its classes; the workflow checks only healthz, alerts-stale'))
        if full:
            snap |= read_api(root, analyst_token, now, ('desk', 'activity'))
    else:
        snap = read_production(root, analyst_token, now)
    if writer == 'service':
        snap['position'] = read_positions(positions)
        snap['gcp'] = (gcp or read_gcp)()
        snap['boot'] = read_boot(boot)
    if redact:
        snap = redacted(snap, redact)
    evaluated = evaluate(snap, now)
    if writer == 'service':
        results = {cls: evaluated.get(cls, UNKNOWN) for cls in IN_SERVICE}
    else:
        results = {'healthz': evaluated['healthz'], **results,
                   'watchdog': watchdog_result(evaluated) if full else COVERED}
    log(f'alerts {iso(now)} against {base}')
    report(results, now, log)
    if not github_token:
        if not dry_run:
            log('::error::GITHUB_TOKEN is not set')
            return {'code': 1, 'done': [], 'failed': []}
        log('(no GITHUB_TOKEN: planning as if no alert issue exists)')
    gh = GitHub(repo, github_token) if github_token else None
    issues = gh.alert_issues() if gh else []
    done, failed = reconcile(results, issues, gh, now, dry_run=dry_run, run_url=run_url, log=log, mention=mention,
                             owned=OWNED[writer])
    if not done:
        log('no issue changes')
    return {'code': 1 if failed else 0, 'done': done, 'failed': failed}


WORKFLOW_FILE = '.github/workflows/alerts.yml'


def in_alerts_workflow(repo, environ=None):
    """True only inside a GitHub Actions run of ``repo``'s own alerts workflow: GITHUB_ACTIONS=true, a numeric
    GITHUB_RUN_ID, and GITHUB_WORKFLOW_REF naming <repo>/.github/workflows/alerts.yml. The runner sets all three for
    every step. That workflow's runs are serial (concurrency group ``alerts``), so this is the only context allowed to
    write. It is not a security boundary against someone who sets the three by hand, but no accident does: a shell,
    ``act`` without the ref, or ci.yml's test runs (which name their own workflow) all stay dry runs."""
    env = os.environ if environ is None else environ
    return (env.get('GITHUB_ACTIONS') == 'true' and env.get('GITHUB_RUN_ID', '').isdigit()
            and env.get('GITHUB_WORKFLOW_REF', '').startswith(f'{repo}/{WORKFLOW_FILE}@'))


def main(argv=None):
    """The CLI. It writes only as ``--watchdog`` inside a run of this repository's alerts workflow
    (``in_alerts_workflow``), whose runs are serial. Everything else is a dry run: there is no local write mode, since a
    local process cannot join that serialization. A read-then-write check before writing would still let a workflow
    run that starts afterwards interleave, and have its newer firing state closed over (#514 RISK168/RISK170). A
    deliberate live run by hand goes through the workflow: ``gh workflow run alerts.yml -f dry_run=false``."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--dry-run', action='store_true', help='read production and the issues; print the plan; write nothing')
    ap.add_argument('--watchdog', action='store_true',
                    help="the workflow's mode: leave the in-service classes to the service's hourly job while it runs")
    ap.add_argument('--base', default=os.environ.get('DESK_BASE_URL', BASE))
    ap.add_argument('--repo', default=os.environ.get('GITHUB_REPOSITORY', REPO))
    args = ap.parse_args(argv)
    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    writes = args.watchdog and not args.dry_run and in_alerts_workflow(args.repo)
    if not writes and not args.dry_run:
        print("(dry run: only the alerts workflow's --watchdog run writes; for a live run by hand: "
              "gh workflow run alerts.yml -f dry_run=false)")
    # The workflow writes as github-actions[bot], never the owner's own account, so its mention always notifies.
    mention = mention_for(os.environ.get('ALERTS_NOTIFY', NOTIFY).strip(), None)
    return run(args.base, args.repo, read_token(), token, dry_run=not writes,
               watchdog=args.watchdog, run_url=os.environ.get('RUN_URL'), mention=mention)['code']


if __name__ == '__main__':
    sys.exit(main())
