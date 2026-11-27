"""The automated bot's scheduler: its jobs, their cadences, the runner, and every execution switch they read.

Split out of terminal/service.py (#338) so the read-only terminal defines no job, cadence or runner and reads no
execution switch (``tests/test_scheduler_split.py`` keeps it that way). This file is a notify path
(ops/review_gates.py ``NOTIFY_PATHS``); the order code its jobs call is the order core (``MONEY_PATHS``). The
volume (``DATA``, from ``DESK_DATA_DIR``), the ``LAB_LIVE_DIR``/``LAB_CACHE`` defaults on it and ``DEV``
(``DESK_ENV=dev``) are read here: the journal in ``LAB_LIVE_DIR`` holds the latched kills, and ``DEV`` decides
whether the scheduler starts. Production runs it inside the web service (``python3 terminal/service.py`` imports
this module before any lab module and its ``main`` calls ``start``). One scheduler thread does the work on fixed
cadences (``CADENCE``):

    every minute   strategy trader (acts only inside session windows), execution probes
    every 5 min    opportunity scanners, ledger sync, Kalshi demo balance, intel and the market read (lab/desk/regime.py)
    every minute   cross-venue market-data snapshot (lab/marketdata, read-only, ``MARKETDATA_WAIT`` s per run)
    every minute   demo/testnet accounts the hedge job does not read (lab/desk/book.py, read-only) and their equity history
    hourly         next-session preview
    every 5 min    nightly volume backup check (lab/core/backup.py; from 06:30 UTC, own thread; ``LAB_BACKUP=0`` stops it)
    hourly         production alerts (ops/jobs/alerts.py, #454), own thread; ``ALERTS_GITHUB_TOKEN`` unset: disabled
    every minute   in-app notification store (lab/core/notifications.py, #490), own thread, the store's only writer
    hourly         Hyperliquid carry shadow recorder (lab/scanners/hl_carry.py, #982; public data, no key, no order)
    every 10 min   parity quote collector (lab/research/studies/parity_scorecard.py, QUEUE row 72; public quotes, no
                   order), own thread, until the experiment's window end; ``PARITY_COLLECT=0``: off
    hourly         backtest drift check (lab/research/drift.py, display only), own thread
    every minute   routine jobs (ops/jobs/schedule.py) at their UTC slots, own thread, capped by
                   ``LAB_DAILY_LLM_BUDGET_USD``; never an order (``LAB_ROUTINE_JOBS=0``: off)
    every 5 min    desk database (lab/core/desk_db.py, ADR 0028): append-only logs into ``desk.sqlite``
    hourly         the book's risk (lab/desk/risk.py, display only), own thread; also owed early after a missing account
                   read, a fill or a completed session (``OWED``)
    every minute   the liquidation-feed recorder's watch (lab/marketdata/liquidations.py, #3365; Bybit and OKX public
                   websockets, no key, no order): keeps its two threads running, shows their heartbeat
                   (``LIQ_RECORD=0`` off, ``status`` only reads the files; in production its own container desk-liq
                   holds the recorder's lock, so this starts no thread, #3374; off on staging)
    every minute   the Kalshi order-book recorder's watch (lab/marketdata/kalshi_books.py, #3498; public REST, no key,
                   no order): reads the heartbeat of the recorder in its own container desk-kbooks
                   (``KALSHI_BOOKS=status``; unset or ``0``: off)

Each pass runs the jobs in ``JOB_FNS`` order: trader, probes and account; scanners and intel; hedge,
ledger and Kalshi; the preview; then the market read (so it is built on the plan); then the brief and the book's
risk. No order job waits on the preview, the market read or the brief. The market read reruns once when the loop's
first fresh preview publishes, as soon as no read begun before it is still running.

Warm restart: the last good value of each display-only job (``WARM_JOBS``) is kept on the volume
(``<LAB_LIVE_DIR>/warm/<job>.json``) while the loop runs, and ``start`` puts it back into ``JOBS`` before the
first pass, labelled ``restored``, until the job's first fresh run replaces it. No order, account or venue job is
restored, and no job builds on a restored value (``current``): order and account state always come from a fresh
read.

Everything it does is written to the activity log. ``DESK_PAUSE=1`` starts the service without it;
``DESK_ENV=dev`` never starts it; a second ``start`` in one process starts nothing (#405). The market read and
brief jobs use the terminal's own read-only projections (``build_market_read``, ``kalshi_live``), which
terminal/service.py hands over at import (``bind``) and the jobs look up at call time.
"""
from datetime import datetime, timedelta, timezone
import faulthandler
import gc
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import traceback

DATA = Path(os.environ.get('DESK_DATA_DIR', '/app/outputs/trading-desk/data'))  # the volume mount (the VM's data disk)
# Local development: ``start`` starts nothing; terminal/service.py also serves the UI on 127.0.0.1 without a login.
DEV = os.environ.get('DESK_ENV') == 'dev'
# Set at import, before any lab module reads them (terminal/service.py imports this module first): lab/trading/live.py's
# journal, which holds the latched kills, and the lab caches live on the volume unless these are set.
os.environ.setdefault('LAB_LIVE_DIR', str(DATA / 'lab-live'))
os.environ.setdefault('LAB_CACHE', str(DATA / 'lab-cache'))

# terminal/service.py, bound at its import: ``build_market_read`` and ``kalshi_live``, read by two jobs (see above).
VIEWS = None


def bind(views):
    """terminal/service.py calls this once at import with its own module (``__main__`` in production)."""
    global VIEWS
    VIEWS = views


# Display-only jobs whose last good value survives a restart (see the module docstring). Every other job starts from a
# fresh read.
WARM_JOBS = ('preview', 'market_read', 'intel', 'brief', 'marketdata', 'risk', 'forward_benchmark')
# The one declaration of the scheduler's jobs, each with its class (#3670): ``critical`` when its failure stops,
# mis-sizes or blinds trading, ``support`` otherwise (recorders, research, AI, backup, display). ``JOBS`` is built from
# it, so a job cannot exist without a class. Served as ``sources[].critical`` on /api/system (terminal/service.py) for
# the System page; it changes no job, alert, liveness window or order path. The basis of each critical one:
CRITICAL, SUPPORT = 'critical', 'support'
JOB_CLASS = {'trader': CRITICAL,  # sends the sessions' orders (lab/trading/live.py); the heartbeat (service LIVENESS_JOBS)
             'probes': CRITICAL,  # sends the execution probes' orders (lab/trading/probe.py); in ``FIRST``
             'scanners': CRITICAL,  # sends, manages and exits the Kalshi demo entries (kalshi_trader.place, .manage, .exits)
             'intel': SUPPORT, 'market_read': SUPPORT,
             'hedge': CRITICAL,  # sends the demo perps hedge and mirror orders (lab/trading/perps.py)
             'brief': SUPPORT,
             'ledger': CRITICAL,  # confirms every Alpaca and Kalshi demo fill (lab/accounting/ledger.py; fill-record alert)
             'kalshi': SUPPORT, 'preview': SUPPORT,
             'account': CRITICAL,  # the Alpaca strategy account read and the daily reconcile; the heartbeat (LIVENESS_JOBS)
             'marketdata': SUPPORT, 'venue_accounts': SUPPORT, 'backup': SUPPORT, 'vetoes': SUPPORT, 'alerts': SUPPORT,
             'notifications': SUPPORT, 'risk': SUPPORT, 'forward_benchmark': SUPPORT, 'hl_carry': SUPPORT,
             'drift': SUPPORT, 'desk_db': SUPPORT, 'routines': SUPPORT, 'markets': SUPPORT, 'vol': SUPPORT,
             'parity_collect': SUPPORT, 'liq_record': SUPPORT, 'kbook_record': SUPPORT}
# Each job's /api/system ``sources[]`` row label, in the System table's order (#3673): every job in ``JOB_CLASS`` has
# one, so every job that runs has a row and is judged by the alerts ``jobs`` class (tests/test_scheduler_split.py).
JOB_LABEL = {'trader': 'Strategy trader (session check)', 'account': 'Alpaca strategy account', 'probes': 'Execution probes',
             'scanners': 'Opportunity scanners', 'intel': 'Market intelligence',
             'market_read': 'Market read (regime, gauges, leanings, bot plan)',
             'hedge': 'Crypto delta hedge (demo perps: OKX)', 'brief': 'Desk brief (AI only with BRIEF_AI=on and spend caps)',
             'ledger': 'Trade ledger sync',
             'kalshi': 'Kalshi demo account',
             'preview': 'Next-session preview', 'marketdata': 'Cross-venue market data (mainnet public)',
             'venue_accounts': 'Venue accounts (Binance testnet, Bybit demo) and equity history',
             'backup': 'Nightly volume backup (backup bucket, 06:30 UTC)',
             'vetoes': 'AI veto scoring and retros (hypothetical, not P&L)',
             'hl_carry': 'Hyperliquid carry shadow recorder (public mainnet data, paper shadow, no orders)',
             'desk_db': 'Desk database (append-only logs into desk.sqlite, ADR 0028)',
             'routines': 'Routine jobs (forecaster, desk analyst, coordination; ops/jobs, one capped LLM call)',
             'alerts': 'Production alerts (ops/jobs/alerts.py, GitHub issues)',
             'notifications': 'In-app notifications (order and system events, notify-1)',
             'risk': 'Book risk (vol, VaR, betas from daily bars; paper positions, display only)',
             'forward_benchmark': 'Forward sleeve benchmarks (declared reference, display only)',
             'drift': 'Backtest drift check (live sleeves against their holdout windows, display only)',
             'markets': 'Markets boards (curve, sentiment, crypto table, movers; display only, MARKETS_BOARD=0 off)',
             'vol': 'Option chain recorder (SPY, QQQ, IWM near the close; data only, no orders)',
             'parity_collect': 'Parity quote collector (Kalshi and Polymarket public quotes, a study, no orders)',
             'liq_record': 'Liquidation-feed recorder (Bybit and OKX public websockets, a study, no orders)',
             'kbook_record': 'Kalshi order-book recorder (public REST, its own container, a study, no orders)'}
# Each job's record: latest value, when it ran, its last error, and ``ok_at`` (its last run without one; the heartbeat's
# basis, terminal/service.py ``liveness``). A ``WARM_JOBS`` record also holds ``restored``: None, or ``{ok_at, source,
# at}`` while its value is the restored one (``at`` and ``ok_at`` stay None until this process runs the job).
JOBS = {name: {'value': None, 'at': None, 'error': None, 'seconds': None, 'runs': 0, 'ok_at': None,
               **({'restored': None} if name in WARM_JOBS else {})}
        for name in JOB_CLASS}
CADENCE = {'trader': 60, 'probes': 60, 'account': 60, 'scanners': 300, 'intel': 300, 'market_read': 300, 'hedge': 60,
           'brief': 300,
           'ledger': 300, 'kalshi': 300, 'marketdata': 60, 'venue_accounts': 60,
           'preview': 3600, 'backup': 300, 'vetoes': 3600, 'alerts': 3600, 'notifications': 60,
           'risk': 3600, 'forward_benchmark': 3600, 'hl_carry': 3600, 'drift': 3600, 'desk_db': 300, 'routines': 60,
           'markets': 60, 'vol': 300, 'parity_collect': 600, 'liq_record': 60,
           'kbook_record': 60}
# The tape (intel ``sentiment``) is 'Unknown' once the market read's last success is older than this (#2046): three
# market_read cadences, so one late or slow run (a read can finish after MARKET_READ_WAIT, ``Background``) never blanks
# it, and two missed runs in a row (a stall) do.
TAPE_MAX_AGE = 3 * CADENCE['market_read']


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def rss_mb():
    """This process's resident set in MB (``/proc/self/statm``), or None where unreadable; as service ``rss_mb``."""
    try:
        return int(Path('/proc/self/statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE') / 2 ** 20
    except (OSError, ValueError, IndexError):
        return None


# Each job's resident-set readings around its last run (MB): before, after, their difference and the largest difference
# seen, for /api/system ``resources.jobs[<job>]``. A ``Background`` run is measured on its own thread around ``work()``.
# Kept apart from the job's record, whose shape is pinned.
MEMORY = {name: {'rss_before_mb': None, 'rss_after_mb': None, 'rss_delta_mb': None, 'rss_max_delta_mb': None}
          for name in JOBS}


def note_memory(name, before, after):
    """Record one run's readings in ``MEMORY[name]``; nothing when a reading is missing or ``name`` is no job."""
    rec = MEMORY.get(name)
    if rec is None or before is None or after is None:
        return
    delta = round(after - before, 1)
    rec.update(rss_before_mb=round(before, 1), rss_after_mb=round(after, 1), rss_delta_mb=delta,
               rss_max_delta_mb=delta if rec['rss_max_delta_mb'] is None else max(rec['rss_max_delta_mb'], delta))


def _trim_memory() -> bool:
    """One full collection, then glibc's ``malloc_trim(0)`` on Linux (freed arenas back to the OS); True when the trim
    ran, False off Linux or without glibc, never raises."""
    gc.collect()
    if not sys.platform.startswith('linux'):
        return False
    try:
        import ctypes
        ctypes.CDLL('libc.so.6').malloc_trim(0)
        return True
    except (OSError, AttributeError):
        return False


def release_memory() -> bool:
    """Hand freed heap back to the OS after a job, once: ``_trim_memory`` and, only when pyarrow is already imported,
    its pool's ``release_unused`` (never an import here). True when something ran. ``measured`` is its one caller per
    run: until #2166 a run collected twice and trimmed three times (a second trim here and a third in ``run_job``'s
    finally), about twenty full collections a minute across the one-minute jobs on the shared-core VM."""
    done = _trim_memory()
    pa = sys.modules.get('pyarrow')
    if pa is not None:
        try:
            pa.default_memory_pool().release_unused()
            done = True
        except Exception:  # noqa: BLE001 - a pool without the call, or a broken import: the trim above still counts
            pass
    return done


def measured(name, fn):
    """``fn()`` with its RSS readings recorded, heap trimmed before the after reading (``rss_delta_mb``: what it
    keeps)."""
    before = rss_mb()
    try:
        return fn()
    finally:
        release_memory()
        note_memory(name, before, rss_mb())


_JOB_ERRORS: dict = {}  # (job, error without its numbers) -> [last logged, repeats since, seconds until the next report]
# A demo venue's scheduled maintenance (#1908): OKX answers code 50001 (``okx 50001: ...``, lab/venues/ccxt_venue.py),
# ccxt raises ``OnMaintenance``, and a venue's HTML page says "Service temporarily unavailable" (Kalshi demo's 503 page:
# "Service Temporarily Unavailable", any case, #2220). Matched as the venue's own error code or class, never as a bare
# substring: a balance, an id or a price with 50001 in it is a real failure. The job still shows failing (``jobs`` alert).
MAINTENANCE = re.compile(r'\b(?:okx|bybit) 50001:|\bOnMaintenance\b|(?i:Service temporarily unavailable)')
# A failed request that sends, changes or cancels an order (``kalshi demo POST /portfolio/orders -> 503: ...``,
# lab/predmarkets/kalshi_account.py) is never maintenance, whatever its page says: it reaches the activity log (#2226). Reads stay.
ORDER_REQUEST = re.compile(r'\b(?:POST|PUT|PATCH|DELETE) /')


def venue_maintenance(error):
    """Is ``error`` a demo venue's scheduled maintenance on a read (``MAINTENANCE``, never an ``ORDER_REQUEST``)?"""
    return bool(MAINTENANCE.search(error)) and not ORDER_REQUEST.search(error)


# A venue down or unavailable on a read (#2350): ``venue_maintenance``'s text, ccxt's ``ExchangeNotAvailable`` (its
# subclass ``OnMaintenance`` too) or an HTTP 503 (``KalshiError.status``, a ``requests`` response), on the exception or
# one it was raised from. Its traceback tells nothing new and mails the production-error alert, so the job wrappers
# print one warning line in its place. Only the traceback goes: what reaches the activity log is ``venue_maintenance``'s
# rule alone, and a failed order request (``ORDER_REQUEST``) keeps its traceback.
UNAVAILABLE_CLASSES = ('OnMaintenance', 'ExchangeNotAvailable')
VENUE_NAME = re.compile(r'\b(kalshi|okx|bybit|alpaca|coinbase|kraken|binance|hyperliquid|polymarket)\b', re.I)
STATUS_TEXT = re.compile(r'-> (\d{3})\b|\b(?:okx|bybit) (50001):')


def _http_status(e):
    """The HTTP status ``e`` carries (``KalshiError.status``, ``requests``' ``response.status_code``), else None."""
    for status in (getattr(e, 'status', None), getattr(getattr(e, 'response', None), 'status_code', None)):
        if isinstance(status, int):
            return status
    return None


def venue_unavailable(name, exc, error):
    """``(venue, status)`` when job ``name``'s failure (``exc``, its text ``error``) is a venue down or unavailable on
    a read, else None. ``exc`` may be None (a failed read's text only). Never raises."""
    try:
        if ORDER_REQUEST.search(error):
            return None
        status, chain, e = None, [], exc
        while e is not None and len(chain) < 5:  # the exception and the ones it was raised from
            chain.append(e)
            e = e.__cause__ or e.__context__
        for e in chain:
            if ORDER_REQUEST.search(safe_str(e)):
                return None
            classes = {c.__name__ for c in type(e).__mro__}
            status = status or (503 if _http_status(e) == 503 else next((c for c in UNAVAILABLE_CLASSES if c in classes), None))
        if status is None and venue_maintenance(error):
            m = STATUS_TEXT.search(error)
            status = (m.group(1) or m.group(2)) if m else 'maintenance'
        if status is None:
            return None
        m = VENUE_NAME.search(' '.join([error] + [safe_str(e) for e in chain]))
        url = next((u for u in (str(getattr(getattr(e, 'response', None), 'url', '') or '') for e in chain) if u), '')
        venue = m.group(1).lower() if m else (url.split('/')[2] if url.count('/') >= 2 else VENUE_JOBS.get(name, 'unknown'))
        return venue, status
    except Exception:  # noqa: BLE001 - a classification that fails is no classification: the traceback prints
        return None


def warn_unavailable(name, down, error):
    """The one warning line that stands for a venue-unavailable failure's traceback (``venue_unavailable``)."""
    venue, status = down
    what = 'maintenance' if venue_maintenance(error) else 'unavailable'
    print(f"WARNING job {name} venue {what}: venue={venue} status={status} {' '.join(error.split())[:200]}", flush=True)


REPORT_FIRST, REPORT_CAP = 1800, 6 * 3600  # a repeating failure is re-reported after 30 min, then 1 h, 2 h, 4 h, every 6 h


class ReadFailed(Exception):
    """A job whose source read failed (a timeout, a 5xx): ``run_job`` serves ``value`` (an error view such as
    ``{error, failed_at, ...}``, never the last good figures as current), marks the job failed (not "fresh") and
    logs one line instead of a traceback. The job runs again next cycle."""

    def __init__(self, message, value=None):
        super().__init__(message)
        self.value = value


class NotConfigured(RuntimeError):
    """A job without credentials here (e.g. staging): marked ``not_configured``, one throttled line, nothing served."""


class StillRunning(ReadFailed):
    """A pass of a ``Background`` job with ``still_running`` that found its previous run in flight: a failure its runner
    has already published, so ``run_job`` counts and logs it and never publishes it again."""


def safe_str(e):
    """``str(e)``, never raising (``<unprintable>``), so recording a failure never stops the scheduler loop."""
    try:
        return str(e)
    except Exception:  # noqa: BLE001
        return '<unprintable>'


_HTML_PAGE = re.compile(r'<(?:!doctype\s+)?html\b.*', re.I | re.S)
_HTML_TITLE = re.compile(r'<(title|h1)>\s*(.*?)\s*</\1>', re.I | re.S)


def html_reason(text: str) -> str:
    """``text`` with an HTML error page a venue returned (a proxy's 503 page, say) cut to its title, so the error
    log and the System page show one line ("... -> 503: 503 Service Temporarily Unavailable (HTML page)"), never the
    markup (#2360). Text without a page is returned unchanged."""
    page = _HTML_PAGE.search(text)
    if not page:
        return text
    title = _HTML_TITLE.search(page.group(0))
    reason = ' '.join(re.sub(r'<[^>]*>', ' ', title.group(2)).split()) if title else ''
    return f"{text[:page.start()].rstrip()} {reason or 'error page'} (HTML page)".strip()


def failure_text(e):
    """A job's failure as ``JOBS`` shows it, never raising: a failed read's own text, ``not_configured: ...``, else
    ``Type: message``; an HTML error page in the message is cut to its title (``html_reason``). ``Background`` runs
    read the same, so raising ``ReadFailed`` is the way to publish a sanitized message."""
    return html_reason(safe_str(e) if isinstance(e, ReadFailed) else f'not_configured: {safe_str(e)}' if isinstance(e, NotConfigured)
                       else f'{type(e).__name__}: {safe_str(e)}')[:300]


def run_job(name, fn):
    """One scheduler pass of job ``name``: publishes what ``fn`` returns (or its failure) in ``JOBS[name]``. A
    ``Background`` job's runner publishes its own record (``fn`` returns ``Shown`` or raises ``StillRunning``) and
    this pass only counts it. No Exception or SystemExit leaves this function, so the next job always runs."""
    started = time.time()
    try:
        value = fn() if 'running' in JOBS[name] else measured(name, fn)  # a Background job's runner measures its run
        shown = isinstance(value, Shown)
        at = None if shown else now_iso()  # a Background job's runner published its own record (and ok_at)
        duration_s = round(time.time() - started, 2)
        JOBS[name].update(**({} if shown else {'value': value, 'at': at, 'error': None, 'ok_at': at, **replaces_restored(name)}),
                          seconds=duration_s, runs=JOBS[name]['runs'] + 1)
        if not shown or value.ok:
            forget_failures(name)
        if not shown and not (isinstance(value, dict) and 'disabled' in value):
            keep_warm(name, value, at)  # never raises: a volume that cannot be written never fails the job
            log_job_end(name, 'ok', duration_s)
        elif not shown:
            keep_warm(name, value, at)
    except (Exception, SystemExit) as e:  # #2117: a job's SystemExit (probe without keys) is its error, never the loop's end
        recorded = False
        duration_s = round(time.time() - started, 2)
        try:
            failed_read, missing, published = isinstance(e, ReadFailed), isinstance(e, NotConfigured), isinstance(e, StillRunning)
            error = failure_text(e)
            JOBS[name].update(**({} if published else {'at': now_iso(), 'error': error}),
                              seconds=duration_s, runs=JOBS[name]['runs'] + 1,
                              **({'value': e.value, **replaces_restored(name)} if failed_read and not published and e.value is not None
                                 else {}))
            recorded = True
            log_failure(name, error, None if failed_read or missing else e)  # this pass's own text, never a re-read of JOBS
            if not published:
                log_job_end(name, 'error', duration_s, error=error)
        except Exception:  # noqa: BLE001 - the failure's record or report failed (e.g. the activity log's disk)
            try:
                if not recorded and not isinstance(e, StillRunning):  # the job still reads failed, never fresh
                    JOBS[name].update(at=now_iso(), error=f'{type(e).__name__}: the failure could not be recorded')
                print(f'run_job: {name} failed and its report failed; the loop goes on', flush=True)
                traceback.print_exc()
            except Exception:  # noqa: BLE001 - stdout itself is gone: nothing more to do, and the loop goes on
                pass


def forget_failures(name):
    """Forget job ``name``'s throttled errors on a published success, so a new failure is reported at once."""
    for key in [k for k in list(_JOB_ERRORS) if k[0] == name]:
        _JOB_ERRORS.pop(key, None)


def log_failure(name, error, exc=None):
    """One failure of job ``name`` to the activity log (``<name> failed: <error>``), with ``exc``'s traceback on
    stderr for an unexpected exception. A repeating failure is re-reported with its repeat count at growing
    intervals (``REPORT_FIRST`` doubling up to ``REPORT_CAP``: 30 min, 1 h, 2 h, 4 h, then every 6 h); a success
    (``forget_failures``) resets it. The current error is always in JOBS. Called by ``run_job`` and by a
    ``Background`` run's thread when a failed run ends."""
    key = (name, re.sub(r'\d+', '#', error)[:160])
    last = _JOB_ERRORS.get(key)
    wait = last[2] if last and len(last) > 2 else REPORT_FIRST
    if last and time.time() - last[0] < wait:
        last[1] += 1
        return
    _JOB_ERRORS[key] = [time.time(), 0, min(wait * 2, REPORT_CAP) if last else REPORT_FIRST]
    # ``exc`` None: a failed read or missing credentials is expected, one line and no traceback. A venue down or
    # unavailable on a read: one warning line in place of the traceback (#2350).
    down = venue_unavailable(name, exc, error)
    if down:
        warn_unavailable(name, down, error)
    elif exc is not None and exc is sys.exc_info()[1]:  # run_job's except branch: the exception it is handling
        traceback.print_exc()
    elif exc is not None:  # a Background run's failure, reported after the run's except block
        traceback.print_exception(exc)
    handling = exc if exc is not None else sys.exc_info()[1]
    cls = type(handling).__name__ if handling is not None else None  # the class only; `error` is the already-sanitized text
    # Demo venue maintenance on a read goes to stdout only: no activity error, so no activity-errors alert.
    if venue_maintenance(error):
        return
    if not down:
        print(f'job {name} failed: {cls or "ReadFailed"}: {error}', flush=True)
    from lab.core import activity
    activity.log('error', f'{name} failed: {error}' + (f' (repeated {last[1]}× since last reported)' if last and last[1] else ''),
                 **({'exc_class': cls} if cls else {}))


# The venue each venue job reads, as the System page maps them (v2-views.js VENUE_JOB): one ``lab.venues.stats`` sample
# per run, ``basis: job`` (#2261), until a venue's wire records its own requests.
VENUE_JOBS = {'account': 'alpaca', 'kalshi': 'kalshi', 'hedge': 'okx', 'venue_accounts': 'bybit'}


def note_venue_run(name, duration_s, error=None):
    """One ``lab.venues.stats`` sample for venue job ``name``'s run; nothing for any other job. Never raises."""
    venue = VENUE_JOBS.get(name)
    if venue is None:
        return
    from lab.venues import stats as venue_stats
    venue_stats.note(venue, duration_s, venue_stats.error_class_of(error), error or '', basis='job')


def log_job_end(name, status, duration_s, error=None):
    """Print one structured JSON log line for job completion (issue #1768) with the resident set its run ended on
    (``rss_mb``: ``MEMORY[name]['rss_after_mb']``, the reading ``measured`` just took; #2185), and count a venue job's
    run (``note_venue_run``)."""
    note_venue_run(name, duration_s, error)
    payload = {
        'event': 'job_end',
        'job': name,
        'status': status,
        'duration_s': duration_s,
        'rss_mb': (MEMORY.get(name) or {}).get('rss_after_mb'),
    }
    if error:
        payload['error'] = error
    try:
        print(json.dumps(payload), flush=True)
    except Exception:
        pass


class Shown:
    """What a ``Background`` job's pass returns to ``run_job``: its runner has already published the job's record.
    ``ok``: the run this pass waited for finished and succeeded (a recovery); ``value``: the job's value."""
    __slots__ = ('ok', 'value')

    def __init__(self, ok, value):
        self.ok, self.value = ok, value


class Background:
    """A job whose work runs on its own thread, one run at a time, so a slow source never holds up the trader: the
    scheduler waits at most ``wait`` seconds, and a run that ends later is published when it ends. The runner is
    the only writer of the job's record in ``JOBS`` (``value``, ``at``, ``error``, ``running``), always under its
    ``lock``: the run's thread (``_finish``) and the scheduler's pass (``call``) both publish under it, so neither
    overwrites the other with an older state (#531/#514).

    * A finished run is published once, when it finishes: ``at`` its end, ``error`` its failure or None, ``value`` its
      result (a failure keeps the last), ``ok_at`` ``at`` on a success, ``running`` None. A failure is logged then
      (``log_failure``), within the wait or after it. * A pass that leaves a run in flight publishes only
      ``running`` (its start); the last outcome stays and ``at`` does not move, so /api/system shows ``running``
      then ``stale``, never ``fresh``. * With ``still_running`` (a message with ``{started}``), a pass that finds
      a run in flight is a failure (``StillRunning``) and starts none; it is published only while that run is in
      flight, so the run's own outcome replaces it, never the reverse. Without it, the pass waits for that run.

    A run that ends by a BaseException is published as a failure too."""

    def __init__(self, name, still_running=None):
        self.name, self.still_running = name, still_running
        self.lock = threading.Lock()
        self.gen = self.done = 0  # the runs started, and the latest one that finished (its outcome is in JOBS)
        self.thread = self.started = self.ok_at = None
        JOBS[name].setdefault('running', None)

    def call(self, work, wait):
        """The job's pass: start ``work()`` on a new thread unless a run is in flight, wait at most ``wait`` seconds
        for the run and return ``Shown`` for ``run_job`` (or raise ``StillRunning``)."""
        with self.lock:
            if self.done == self.gen:  # none in flight: the next run starts
                thread = threading.Thread(target=self._run, args=(self.gen + 1, work), daemon=True, name=self.name)
                thread.start()  # before the count: a thread that cannot start leaves no run counted as in flight
                self.gen, self.thread, self.started = self.gen + 1, thread, now_iso()
            elif self.still_running:
                error = self.still_running.format(started=self.started)
                JOBS[self.name].update(at=now_iso(), error=error)  # ``running`` is already set: the run outlived a pass
                raise StillRunning(error)
            gen, thread = self.gen, self.thread
        thread.join(wait)
        with self.lock:
            if self.done < gen:  # still in flight: its outcome is published when it ends
                JOBS[self.name]['running'] = self.started
            return Shown(self.done >= gen and JOBS[self.name]['error'] is None, JOBS[self.name]['value'])

    def progress(self):
        """``(started, in_flight)``: how many runs have started, and whether the latest one is still in flight. The
        scheduler's market read rerun tells by it a read begun after the plan landed from one already running."""
        with self.lock:
            return self.gen, self.done != self.gen

    def _run(self, gen, work):
        started = time.time()
        value, error, exc = None, 'BaseException: the run ended without an outcome', None
        try:
            value, error = measured(self.name, work), None
        except Exception as e:  # noqa: BLE001 - published as the job's error
            error, exc = failure_text(e), e
        finally:
            duration_s = round(time.time() - started, 2)
            self._finish(gen, value, error, exc, duration_s=duration_s)

    def _finish(self, gen, value, error, exc, duration_s=None):
        with self.lock:
            at = now_iso()
            JOBS[self.name].update(at=at, error=error, running=None,
                                   **({} if error else {'value': value, 'ok_at': at, **replaces_restored(self.name)}),
                                   **({'seconds': duration_s} if duration_s is not None else {}))
            if error is None:
                self.ok_at = at  # after the record, so a reader of ok_at never sees a success the record does not show
                forget_failures(self.name)  # a late recovery resets the throttle too, as run_job's does
            self.done = gen
        if error:  # after the lock: the log's I/O never holds up a pass
            log_failure(self.name, error, None if isinstance(exc, (ReadFailed, NotConfigured)) else exc)
            if duration_s is not None:
                log_job_end(self.name, 'error', duration_s, error=error)
        else:  # after the lock too; runs are serial, so their files are written in order. Never raises.
            keep_warm(self.name, value, at)
            if duration_s is not None:
                log_job_end(self.name, 'ok', duration_s)


# ------------------------------------------------------------------ warm restart (critic round 2 rank 5)

WARM_MAX_BYTES = 2_000_000  # a warm file larger than this is neither written nor restored
WARM_MAX_AGE = timedelta(hours=6)  # a value last good longer ago is not restored: that is an outage, not a deploy
WARM_SKEW = 60  # seconds a warm file's ok_at may lie ahead of this clock and still be restored
_WARM_NOTED: set = set()  # (job, what went wrong) already printed by this process


def source_sha():
    """This build as 'Bot started (source ...)' names it: ``DESK_COMMIT_SHA``'s first 7 characters, or ``local``."""
    from lab.core import build_info
    return (build_info.commit() or 'local')[:7]


def warm_dir():
    """``<LAB_LIVE_DIR>/warm`` (lab/trading/live.py ``STATE_DIR``, on the volume), as a string path."""
    return os.path.join(os.environ.get('LAB_LIVE_DIR') or str(DATA / 'lab-live'), 'warm')


def replaces_restored(name):
    """What a fresh outcome of ``name`` publishes with: the restored label goes with the restored value it replaces."""
    return {'restored': None} if name in WARM_JOBS else {}


def current(name):
    """Job ``name``'s value as another job's input: None while it is the restored one, so nothing fresh builds on it."""
    job = dict(JOBS[name])  # one coherent copy (terminal/service.py ``job_snapshot``)
    return None if job.get('restored') else job['value']


def looping():
    """Is this process's scheduler loop running? Only then are warm values written to the volume."""
    worker = _WORKER
    return worker is not None and bool(worker.is_alive())


def _warm_note(name, what):
    """One stdout line per job and kind of problem per process: the warm files are a display convenience."""
    if (name, what) not in _WARM_NOTED:
        _WARM_NOTED.add((name, what))
        print(f'warm restart: {name}: {what}', flush=True)


def keep_warm(name, value, ok_at):
    """Keep job ``name``'s good value as ``<warm_dir>/<name>.json`` (``{job, ok_at, source, value}``, ``source`` the
    build): temporary file, sync, rename, so a crash or full disk leaves the last whole file. Only for
    ``WARM_JOBS`` and while ``looping``. A value over ``WARM_MAX_BYTES`` is not kept and removes the last file, so
    a restart never restores an older value. Never raises: a failure is printed once per job and kind; the job's
    record is unaffected."""
    if name not in WARM_JOBS or not looping():
        return
    try:
        folder = warm_dir()
        path = os.path.join(folder, f'{name}.json')
        doc = json.dumps({'job': name, 'ok_at': ok_at, 'source': source_sha(), 'value': value},
                         default=str, separators=(',', ':')).encode()
        if len(doc) > WARM_MAX_BYTES:
            if os.path.exists(path):
                os.unlink(path)
            _warm_note(name, f'not kept: a value over {WARM_MAX_BYTES} bytes')
            return
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f'.{name}.', suffix='.tmp', dir=folder)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(doc)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception as e:  # noqa: BLE001 - never the job's failure
        _warm_note(name, f'not kept ({type(e).__name__})')


def _stamp(text):
    """An ISO time with its offset as an aware datetime, else None."""
    try:
        when = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def restorable_plan(plan, now):
    """``(plan, dropped)``: the restored preview as it may be shown, or ``(None, [])`` unless it is a plan
    (``status`` 'preview') for a session still ahead (``session_at`` after ``now``). A crypto part whose own
    ``session_at`` is not ahead is dropped alone (``dropped``: ['crypto'])."""
    session = _stamp(plan.get('session_at'))
    if plan.get('status') != 'preview' or session is None or session <= now:
        return None, []
    crypto = plan.get('crypto')
    if crypto is None:
        return plan, []
    ahead = _stamp(crypto.get('session_at')) if isinstance(crypto, dict) else None
    if ahead is None or ahead <= now:
        return {k: v for k, v in plan.items() if k != 'crypto'}, ['crypto']
    return plan, []


def _labelled(name, value, label):
    """The restored value with its ``restored`` label: on the value, or on each coin's snapshot for the market data."""
    if name == 'marketdata':
        return {coin: ({**snap, 'restored': label} if isinstance(snap, dict) else snap) for coin, snap in value.items()}
    return {**value, 'restored': label}


def _restore(name, now):
    """One job's warm file into its record (``restore_warm``); True when restored."""
    job = JOBS[name]
    if job['value'] is not None or job['runs']:
        return False  # this process already has the job's own value: it is never replaced by an older one
    path = os.path.join(warm_dir(), f'{name}.json')
    try:
        with open(path, 'rb') as f:
            raw = f.read(WARM_MAX_BYTES + 1)
    except FileNotFoundError:
        return False
    if len(raw) > WARM_MAX_BYTES:
        _warm_note(name, f'not restored: a file over {WARM_MAX_BYTES} bytes')
        return False
    doc = json.loads(raw)
    doc = doc if isinstance(doc, dict) else {}
    value, ok_at, source = doc.get('value'), doc.get('ok_at'), doc.get('source')
    when = _stamp(ok_at)
    if doc.get('job') != name or not isinstance(value, dict) or when is None or not isinstance(source, str):
        _warm_note(name, 'not restored: a malformed file')
        return False
    age = (now - when).total_seconds()
    if not -WARM_SKEW <= age <= WARM_MAX_AGE.total_seconds():
        _warm_note(name, f'not restored: last good {ok_at}, more than {WARM_MAX_AGE} ago or ahead of this clock')
        return False
    label = {'ok_at': ok_at, 'source': source[:40]}
    if name == 'preview':
        value, dropped = restorable_plan(value, now)
        if value is None:
            _warm_note(name, 'not restored: a plan whose session has begun')
            return False
        label = {**label, 'dropped': dropped} if dropped else label
    job.update(value=_labelled(name, value, label),
               restored={'ok_at': ok_at, 'source': label['source'], 'at': now.astimezone(timezone.utc).isoformat(timespec='seconds')})
    return True


def restore_warm(now=None):
    """``start``'s warm restart, before the first pass: each ``WARM_JOBS`` file put back into its record when this
    process has not run that job yet. The value gets ``restored: {ok_at, source}`` (on each coin's snapshot for
    the market data) and the record ``restored: {ok_at, source, at}``; ``at``, ``ok_at`` and ``error`` stay None
    (restoring is no run). Not restored: a missing, unreadable, malformed or oversize file, a value last good more
    than ``WARM_MAX_AGE`` ago (or ahead of this clock), or a preview whose session has begun
    (``restorable_plan``). Only ``WARM_JOBS`` file names are opened. Returns the restored jobs; never raises."""
    now = now or datetime.now(timezone.utc)
    out = []
    for name in WARM_JOBS:
        try:
            if _restore(name, now):
                out.append(name)
        except Exception as e:  # noqa: BLE001 - a bad file costs only its own job's warm value
            _warm_note(name, f'not restored ({type(e).__name__})')
    return out


# ------------------------------------------------------------------ jobs

# Trader outcomes that are not logged: ``skipped`` (STAGING=1) and ``in_line`` (every sleeve at target, no order). The
# run is still in the journal and ``JOBS['trader']``.
QUIET_STATUSES = ('idle', 'market_closed', 'already_ran', 'skipped', 'in_line', None)


def trader():
    from lab.trading import live, switches
    from lab.core import activity
    switches.observe(switch_settings())  # the kill switches' record (lab.trading.switches): values read where the jobs read them
    try:
        result = live.run()
    except Exception as e:
        # A timeout or 5xx from Alpaca: served as the job's error and retried next cycle; what live.run did before it
        # stands, and the next run re-plans from the journal.
        if not live.transient_error(e):
            raise
        error = live.failure_text(e)
        raise ReadFailed(f'Alpaca request failed ({error}); retrying next cycle',
                         {'status': 'read_failed', 'error': error, 'failed_at': now_iso(), 'retry': 'next cycle'}) from e
    if result.get('orders'):
        errors = live.submission_errors(result['orders'])  # the orders whose submission raised, with the broker's message
        split = {s: [{k: v for k, v in r.items() if k != 'client_order_id'} for r in errors if r['status'] == s]
                 for s in ('rejected', 'unknown')}
        short = [o for o in result['orders'] if isinstance(o.get('checks'), dict) and o['checks'].get('passed') != o['checks'].get('of')]
        activity.log('trade', f"{result['session']} session: submitted {len(result['orders'])} orders: {_order_text(result['orders'])}"
                     + submission_text(errors)
                     + (f"; {len(short)} with a check not passed (see the rows' checks)" if short else ''), run=result.get('id'),
                     venue='alpaca', symbols=[o['symbol'].replace('/', '') for o in result['orders']],
                     **{s: rows for s, rows in split.items() if rows})
    elif result.get('status') not in QUIET_STATUSES:
        activity.log('trader', f"Trader: {result.get('status')}", run=result.get('id'))
    loss = result.get('daily_loss') or {}
    if loss.get('tripped') and result.get('session') != 'reconcile':  # once per session; the reconcile passes repeat it
        held = (result.get('restore_fence') or {}).get('withheld') or []
        reason = str(loss.get('reason') or 'daily loss limit')
        activity.log('error', f"{reason[:1].upper()}{reason[1:]}; {len(held)} order(s) withheld this {result.get('session')} session"
                              ' (DAILY_LOSS_LIMIT_PCT; docs/operations/ops.md "Daily-loss circuit breaker")',
                     run=result.get('id'), venue='alpaca', symbols=[o['symbol'].replace('/', '') for o in held if o.get('symbol')])
    for stop in result.get('stops') or []:
        activity.log('trade', f"Stop-loss: {stop['sleeve']} sold {stop['qty']:.6g} {stop['symbol']} at ~{stop['price']:.6g} "
                              f"(stop {stop['stop']:.6g}); re-entry waits for a fresh signal" if 'symbol' in stop
                     else f"Stop check failed: {stop.get('error')}", venue='alpaca',
                     symbols=[stop['symbol'].replace('/', '')] if 'symbol' in stop else [])
    if result.get('cancelled'):
        activity.log('trader', f"Cancelled {len(result['cancelled'])} orders unfilled after 15 min: {', '.join(result['cancelled'])}; "
                               'the next session re-plans from actual positions', venue='alpaca')
    if result.get('crypto_error'):  # #3032: the crypto session failed closed for crypto only; the equity sessions ran
        activity.log('error', f"Crypto session failed ({result['crypto_error']}); retried after {live.CRYPTO_RETRY}, "
                              'the equity sessions went on', venue=live.CRYPTO_VENUE)
    if result.get('crypto_cancel_error'):
        activity.log('error', f"Crypto venue stale-order cancel failed ({result['crypto_cancel_error']}); the next minute retries",
                     venue=live.CRYPTO_VENUE)
    try:
        from lab.explore import trader as explore_trader
        if os.environ.get('ALPACA_EXPLORE_KEY') and os.environ.get('ALPACA_EXPLORE_SECRET'):
            exp_res = explore_trader.execute_session(dry_run=False)
            if exp_res.get('orders'):
                activity.log('trade', f"Explore session: submitted {len(exp_res['orders'])} orders across explore cohort: {_order_text(exp_res['orders'])}",
                             venue='alpaca', symbols=[o['symbol'].replace('/', '') for o in exp_res['orders']])
    except Exception as e:
        activity.log('error', f"Explore trader pass failed: {type(e).__name__}: {e}")
    crypto_session_alert((JOBS['account']['value'] or {}).get('crypto_session'))
    ai_marks_alert(result.get('ai_ideas'))
    return ({k: result.get(k) for k in ('status', 'id', 'session')} | {'orders': len(result.get('orders', []))}
            | {k: result[k] for k in ('crypto_error', 'crypto_cancel_error') if result.get(k)})


_CRYPTO_ALERTED: set = set()  # UTC dates whose missed crypto session was already alerted (once per day and process)
_AI_MARKS_ALERTED: dict = {}  # symbol -> when its AI-ideas mark more than one session old was last logged (this process)
AI_MARKS_EVERY = timedelta(hours=1)  # one error event an hour while it lasts: the alerts job's activity-errors class
# counts a fold seen ACTIVITY_PERSIST (50 min) apart, so the second hourly event opens its issue (ops/jobs/alerts.py)


def ai_marks_alert(ai, now=None):
    """An error event, at most once an hour per symbol, while a held AI idea's last mark is more than one session old
    (``ai_ideas.marks_behind``, lab/trading/live_ai.py ``marks_behind``): its stop and the sleeve's kill rest on that
    mark (#3482). The activity-errors alert reads it; nothing is decided on it. Returns the symbols logged."""
    from lab.core import activity
    behind = (ai or {}).get('marks_behind') if isinstance(ai, dict) else None
    now = now or datetime.now(timezone.utc)
    for sym in [s for s in _AI_MARKS_ALERTED if s not in (behind or {})]:
        _AI_MARKS_ALERTED.pop(sym)  # priced again: the next lapse is logged at once
    due = sorted(s for s in behind or {} if now - _AI_MARKS_ALERTED.get(s, datetime.min.replace(tzinfo=timezone.utc)) >= AI_MARKS_EVERY)
    if due:
        activity.log('error', 'AI-ideas marks older than one session, so their stops and the kill rule rest on old prices: '
                              + ', '.join(f"{s} {behind[s]['mark']:.6g} at {behind[s].get('mark_at') or 'unknown'} ({behind[s]['basis']})"
                                          for s in due), venue='alpaca', symbols=due)
        _AI_MARKS_ALERTED.update({s: now for s in due})
    return due


def crypto_session_alert(record, now=None):
    """Alert once per UTC day when the crypto session has not run by CRYPTO_MISSED_AFTER; returns the health view."""
    from lab.trading import live
    from lab.core import activity
    if not record:
        return None
    health = live.crypto_session_health(record, now or datetime.now(timezone.utc))
    if health['missed'] and health['today'] not in _CRYPTO_ALERTED:
        _CRYPTO_ALERTED.add(health['today'])
        activity.log('alert', f"Crypto session for {health['today']} has not executed by {health['due_by']} "
                              f"(last executed: {health['last'] or 'never'}"
                              + (f"; last failure: {health['last_failure']['error']}" if health.get('last_failure') else '')
                              + f"); the trader retries every {health['retry_minutes']} minutes", venue='alpaca')
    return health


def probes():
    from lab.trading import probe
    from lab.core import activity
    for r in probe.run_due():
        if r.get('status') == 'ok':
            cost = r.get('actual_cost_bps_round_trip')
            detail = (f"{cost:.1f} bp round trip vs {r.get('model_cost_bps_round_trip')} bp model" if cost is not None else
                      f"fees ${r.get('fees_reported')} (formula match: {r.get('fee_model_matches')}), "
                      f"cash reconciles: {r.get('cash_reconciles')}")
            activity.log('probe', f"{r['kind']} execution probe on {r.get('symbol') or r.get('ticker')}: {detail}")
        else:
            activity.log('probe', f"{r['kind']} execution probe: {r.get('status')} {r.get('error', '')}".strip())
    return probe.summary()


def account():
    """The Alpaca strategy account (``lab.trading.live.status``). A failed read is served as ``account: {status: 'failed',
    error, failed_at, last_good_at}`` and fails the job (#129), so it is never "fresh". Once a day a current read
    also takes the opening snapshot (``lab.accounting.snapshot``), the activity stream (``lab.accounting.activities``),
    the broker's cashflow (``lab.accounting.cashflow``), the order census (``lab.accounting.orders_census``) and the
    crypto venue's order census (``lab.accounting.venue_census``), all receipted, then records the last settled day's reconciliation verdict
    (``lab.accounting.reconcile.record_settled_day``)."""
    from lab.trading import live
    from lab.accounting import activities, cashflow, orders_census, reconcile, snapshot, venue_census
    value = live.status(JOBS['account']['value'])
    failed = value.get('account') if isinstance(value.get('account'), dict) and value['account'].get('error') else None
    if failed:
        raise ReadFailed(f"Alpaca account read failed: {failed['error']}", value)
    api = live.Alpaca()
    opening = snapshot.daily(api)  # the day's receipted opening snapshot (#372), once per UTC day; never raises
    activities.daily(api, opening=opening)  # then the day's receipted activity stream; never raises
    cashflow.daily(api)  # then the broker's daily cashflow (#2437), evidence beside the cash residual; never raises
    orders_census.daily(api, opening=opening)  # then the day's receipted order census; never raises
    venue_census.daily()  # then the crypto venue's own order record (Bybit demo, #2839), read-only; never raises
    reconcile.record_settled_day()  # then the settled day's verdict into the record (once a day); never raises
    reconcile.settle_kept_days()  # then a kept day that fee rows published late now balance (#3560); never raises
    return value


def _order_text(orders):
    return ', '.join(f"{o['side']} {o.get('qty') or '$' + str(o.get('notional'))} {o['symbol']}" for o in orders or [])


SUBMISSION_ERRORS_SHOWN = 3  # failed submissions a session's activity row spells out; the rest are counted
STATUS_WORDS = {'rejected': 'rejected', 'unknown': 'outcome unknown, may exist'}  # never a refusal, never a fill


def submission_text(rows):
    """A session's failed submissions (``lab.trading.live.submission_errors``) for its activity row, '' when none: ' (1
    rejected · 1 outcome unknown: <order>: rejected, HTTP 403: <message>; ...)'. Refusals (no order exists) and
    unknown outcomes (the order may exist) are counted apart, refusals first; at most SUBMISSION_ERRORS_SHOWN
    spelled out, then '+N more'."""
    if not rows:
        return ''
    rows = [r for r in rows if r['status'] == 'rejected'] + [r for r in rows if r['status'] != 'rejected']
    counts = ' · '.join(f'{n} {label}' for n, label in ((sum(r['status'] == 'rejected' for r in rows), 'rejected'),
                                                         (sum(r['status'] != 'rejected' for r in rows), 'outcome unknown')) if n)
    shown = [f"{r.get('symbol')} {r.get('side')} {r.get('qty') or '$' + str(r.get('notional'))}: "
             f"{STATUS_WORDS.get(r['status'], STATUS_WORDS['unknown'])}, {r.get('error')}" for r in rows[:SUBMISSION_ERRORS_SHOWN]]
    more = len(rows) - SUBMISSION_ERRORS_SHOWN
    return f" ({counts}: {'; '.join(shown)}{f'; +{more} more' if more > 0 else ''})"


# The activity kind of a 'Crypto plan changed' row; not 'plan', which the Desk's timeline diffs as a whole plan.
CRYPTO_PLAN_KIND = 'crypto_plan'


def preview():
    """Hourly plan; logged only when the US session's planned orders change (the crypto preview re-sizes with every
    mark). A logged row carries the crypto order count, and the plan is served whole as ``/api/desk`` ``plan``. A
    change of the crypto session's order set (side and coin) is its own event (``crypto_plan_change``) under
    ``CRYPTO_PLAN_KIND``, so every ``plan`` row stays a whole plan ('New plan. …') for ``desk-model.js`` and
    ``lab.desk.regime.plan_changes``."""
    from lab.trading import live
    from lab.core import activity
    plan = live.preview()
    if plan.get('status') == 'preview':
        previous = current('preview') or {}  # a restored plan is no previous plan of this process: its orders are logged
        equity = _order_text(plan.get('orders'))
        if equity != _order_text(previous.get('orders')):
            activity.log('plan', f"New plan. US session {plan['session_at'][:16]}: {equity or 'no orders'}"
                                 + _crypto_count(plan))
        change = crypto_plan_change(previous, plan)
        if change:
            activity.log(CRYPTO_PLAN_KIND, change)
    return plan


def _crypto_count(plan):
    """The 'New plan' row's crypto part: '; crypto session: 14 orders', '; crypto session: plan unavailable' for a
    block without a plan (``lab.desk.regime.crypto_unavailable``; #3049), '' without a crypto block."""
    from lab.desk.regime import crypto_unavailable
    if not plan.get('crypto'):
        return ''
    return '; crypto session: plan unavailable' if crypto_unavailable(plan) else f"; crypto session: {len(plan['crypto']['orders'])} orders"


def _crypto_orders(block):
    """The crypto session's order set: ``(side, coin)`` per order, in the plan's order (``BTC/USD`` reads ``BTC``)."""
    out = []
    for o in (block or {}).get('orders') or []:
        if isinstance(o, dict) and o.get('symbol'):
            key = (str(o.get('side')), str(o['symbol']).split('/')[0])
            if key not in out:
                out.append(key)
    return out


def crypto_plan_change(previous, plan):
    """The planner event for a change of the crypto session's order set, or None: 'Crypto plan changed for
    2026-10-09T00:10Z: + buy DOT; − sell ADA (14 orders)', the (side, coin) pairs added and removed against this
    process's previous plan, then the new count. Only the same session is compared (a later session lists all its
    orders as added). None without a previous plan of this process (first or restored), without a crypto block on
    either side, or when only sizes moved. Its wording never matches ``lab.desk.regime.PLAN_EVENT``. A block without a
    plan (``lab.desk.regime.crypto_unavailable``, #3049) has no order set: the plan going unavailable is its own event
    ('Crypto plan unavailable for 2026-10-09T00:10Z: <why>'), once; a plan after it lists all its orders as added."""
    from lab.desk.regime import crypto_unavailable
    old, new = (previous or {}).get('crypto'), (plan or {}).get('crypto')
    if (previous or {}).get('status') != 'preview' or not isinstance(old, dict) or not isinstance(new, dict):
        return None
    session = _stamp(new.get('session_at'))
    stamp = session.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%MZ') if session else 'the next session'
    why, was_down = crypto_unavailable(plan), crypto_unavailable(previous)
    if why:
        return None if was_down else f"Crypto plan unavailable for {stamp}: {why}"
    before = _crypto_orders(old) if not was_down and old.get('session_at') == new.get('session_at') else []
    after = _crypto_orders(new)
    changes = [f'+ {side} {coin}' for side, coin in after if (side, coin) not in before]
    changes += [f'− {side} {coin}' for side, coin in before if (side, coin) not in after]
    if not changes:
        return None
    return f"Crypto plan changed for {stamp}: {'; '.join(changes)} ({len(new['orders'])} orders)"


def scanners_job():
    from lab.scanners import engine as scanners
    result = scanners.run_all()
    return {k: result.get(k) for k in ('ai_forecast', 'range_arb', 'paper', 'demo', 'resolved', 'retained')}


_INTEL_LAST = [0.0]
# What a headline about a held name must score on its own (``lab.desk.regime.news_score`` without the held-name bonus and the
# day's moves) to reach the activity log as an alert.
ALERT_SCORE = 2


def alert_worthy(alert, held):
    """Does an intel alert reach the activity log (``lab.desk.intel.run``'s ``log_alert``)? Only for a held symbol
    (``held``: Alpaca symbols, ``/`` ignored): a big move (5%+, ``kind: 'big move'``) always; a headline when it
    is not fluff (``lab.desk.regime.FLUFF``) and the story alone scores ``ALERT_SCORE`` (``lab.desk.regime.news_score`` with
    neither the held-name bonus nor today's moves). The alert stays in ``/api/desk`` ``intel.alerts`` either way."""
    from lab.desk import regime
    held = {str(h).replace('/', '') for h in held or ()}
    named = {s for s in str(alert.get('symbol') or '').replace('/', '').split(',') if s}
    if not named & held:
        return False
    if alert.get('kind') == 'big move':
        return True
    text = str(alert.get('text') or '')
    if regime.FLUFF.search(text):
        return False
    tags = alert.get('tags') if isinstance(alert.get('tags'), list) else sorted(named)
    item = {'headline': text, 'symbols': [str(t) for t in tags], 'source': alert.get('source')}
    return regime.news_score(item, set(), {})[0] >= ALERT_SCORE


def intel_job():
    """Movers, actives, unusual volume, news: every 5 min 4:00-20:00 ET, else 30; alerts logged only if
    ``alert_worthy``. ``sentiment`` (the tape) is the latest market read's regime label (``lab.desk.regime.tape``), 'Unknown'
    once that read's last success is older than ``TAPE_MAX_AGE`` (``lab.desk.regime.fresh_tape``)."""
    from lab.scanners import engine as scanners
    from lab.desk import intel, regime
    if intel.session() == 'closed' and time.time() - _INTEL_LAST[0] < 1800 and current('intel'):
        return current('intel')  # this process's own snapshot, never the restored one republished as fresh
    _INTEL_LAST[0] = time.time()
    held = [p['symbol'] for p in (JOBS['account']['value'] or {}).get('positions') or []]
    read = dict(JOBS['market_read'])  # one coherent copy: the value and the success it came from
    ok_at = read['ok_at'] or (read.get('restored') or {}).get('ok_at')  # a restored read is aged by its own success
    con = scanners._db()
    try:
        out = intel.run(held, seen=lambda key: scanners._once(con, key), log_alert=lambda alert, _snapshot: alert_worthy(alert, held),
                        tape=regime.fresh_tape(read['value'], ok_at, TAPE_MAX_AGE))  # the regime label, the one market verdict
        con.commit()
        return out
    finally:
        con.close()


MARKET_READ_WAIT = 20  # seconds the scheduler waits for a market read before moving on (it finishes in the background)
_MARKET_READ = Background('market_read')


def market_read_job():
    """Every intel cycle: regime, gauges, leanings and the bot's plan (lab.desk.regime), on its own thread so a slow
    endpoint never delays the trader; waits at most MARKET_READ_WAIT seconds, a later result is published when it
    ends (``Background``)."""
    return _MARKET_READ.call(lambda: VIEWS.build_market_read(), MARKET_READ_WAIT)


_HEDGE_LOGGED: dict = {}


def hedge_job():
    """Every minute: demo perps (OKX; ``PERPS_VENUE``) = the crypto trend sleeves' coins minus the coin exposure of
    the bot's Kalshi crypto bets, netted into one order per coin (``lab.trading.perps``; sends only with
    OKX_PERPS_TRADE=1). Retired Kalshi demo perps are flattened alongside until flat
    (``kalshi_perps.unwind_cycle``; KALSHI_PERPS_UNWIND=0 stops it); KALSHI_PERPS_TRADE=1 rolls back to the old
    Kalshi hedge. KALSHI_HEDGE=0 stops hedge and mirror (``status: 'off'``), not the flatten.

    A ``perps.cycle`` that raises keeps the unwind's rows: they are logged and the job ends with ``ReadFailed``
    carrying this minute's view (``status: 'error'``, ``reason``, ``kalshi_unwind``), so the job reads failed and
    never shows the last good perps positions. The traceback goes to stderr at most every 30 minutes per exception
    type."""
    from lab.predmarkets import kalshi_perps
    from lab.core import activity
    from lab.trading import perps as perps_mod
    execute = os.environ.get('LAB_LIVE_EXECUTE') == '1'
    hedge_on = os.environ.get('KALSHI_HEDGE', '1') == '1'
    failed = None
    if hedge_on and kalshi_perps.trading_enabled():
        result, unwind = kalshi_perps.hedge_cycle(execute=execute), None
    else:
        try:
            unwind = kalshi_perps.unwind_cycle(execute=execute)
        except Exception as e:
            unwind = {'status': 'error', 'venue': kalshi_perps.VENUE, 'error': f'{type(e).__name__}: {str(e)[:120]}', 'trades': []}
        try:
            result = perps_mod.cycle(execute=execute, log=activity.log) if hedge_on else {'status': 'off'}
        except Exception as e:  # the unwind above may have sent orders: its rows are still logged and served below
            failed = f'perps cycle failed: {type(e).__name__}: {safe_str(e)[:120]}'
            result = {'status': 'error', 'reason': failed, 'trades': []}
            key = ('perps cycle traceback', type(e).__name__)
            if _HEDGE_LOGGED.get(key, 0) <= time.time() - 1800:
                _HEDGE_LOGGED[key] = time.time()
                down = venue_unavailable('hedge', e, failed)
                if down:  # a venue down on a read: one warning line, no traceback (#2350)
                    warn_unavailable('hedge', down, failed)
                else:
                    traceback.print_exc()
    rows = [(t, result.get('venue') or kalshi_perps.VENUE) for t in result.get('trades') or []]
    rows += [(t, kalshi_perps.VENUE) for t in (unwind or {}).get('trades') or []]
    for t, venue in rows:
        key = (venue, t.get('ticker'), t.get('side'), str(t.get('status'))[:40])
        if _HEDGE_LOGGED.get(key, 0) > time.time() - 1800:
            continue  # the same outcome (e.g. a repeated error) is logged at most every 30 minutes
        _HEDGE_LOGGED[key] = time.time()
        if t.get('status') != 'planned':
            why = []
            if t.get('mirror_coins'):
                why.append(f"crypto trend sleeves want {t['mirror_coins']:+.4f}")
            if t.get('exposure_coins'):
                why.append(f"Kalshi bets carry {t['exposure_coins']:+.4f}")
            where = ('Kalshi demo perps (retired, demo, not evidence)' if venue == kalshi_perps.VENUE
                     else f"Perps ({perps_mod.display(venue)})")
            activity.log('trade', f"{where}: {t.get('side')} {t.get('count', 0):g} {t.get('name', t.get('ticker'))} "
                                  f"({'; '.join(why) or 'unwind'}; {t['status']})",
                         venue=venue, symbols=[t.get('ticker')])
    out = {k: result.get(k) for k in ('status', 'venue', 'mode', 'switches', 'reason', 'note', 'exposure', 'mirror', 'mirror_skipped',
                                      'equity_budget', 'trades', 'held_back', 'account', 'restore_fence', 'cancels') if k in result}
    if unwind is not None:
        out['kalshi_unwind'] = {k: unwind.get(k) for k in ('status', 'venue', 'label', 'held', 'trades', 'error', 'reason') if k in unwind}
    if failed:
        raise ReadFailed(failed, value=out)
    return out


BRIEF_WAIT = 2.0  # seconds the scheduler waits for a paid brief attempt before moving on (it finishes on its own thread)


def brief_job():
    """The desk brief: the desk analyst routine's brief while fresh; else lab/desk/brief.py's, data-only (labelled) unless
    its paid path is configured (``lab.desk.brief.config``). A paid attempt runs on its own thread, waited on at most
    BRIEF_WAIT seconds; lab/desk/brief.py keeps its throttle, caps and receipts. Its intel and market read are this
    process's own (``current``): a restored one is never an input."""
    from lab.analyst import documents as analyst
    from lab.scanners import engine as scanners
    from lab.desk import brief, intel, session_summary
    from lab.core import activity
    written = analyst.load('brief', max_age_hours=session_summary.BRIEF_MAX_AGE_HOURS)  # the desk analyst routine's brief, when fresh
    if written:
        return written
    return brief.refresh(current('intel'), JOBS['account']['value'], VIEWS.kalshi_live(),
                         activity.recent(40, {'trade', 'settlement', 'alert'}), scanners.forecast_view(),
                         market_open=intel.session() != 'closed', market_read=current('market_read'), wait=BRIEF_WAIT)


def backup_job():
    """The nightly volume backup and hourly decision-record backup (lab/core/backup.py): today's full backup on its own
    thread when due (06:30-13:00 UTC, outside every trading window), decision records hourly. Never blocks the
    scheduler; reads the volume, writes only the bucket. A failed attempt is logged and retried (at most 3 a day).
    An error (``backup.stale``) when the bucket variables are half set, or no backup succeeded within 26 h of the
    last success (or of the first attempt)."""
    from lab.core import activity, backup
    status = backup.nightly(log=activity.log)
    status['hourly'] = backup.hourly(log=activity.log)
    alarm = backup.stale(status)
    if alarm:
        raise RuntimeError(alarm)
    return status


def ledger_job():
    from lab.accounting import ledger
    from lab.core import activity
    added = ledger.sync()
    new = sum(v for v in added.values() if isinstance(v, int))
    if new:
        activity.log('ledger', f'Recorded {new} new fills', **added)
    return {'sync': added}


def kalshi_job():
    """The real Kalshi demo account: balance, positions (named and marked), resting orders, fills."""
    from lab.predmarkets import kalshi_trader
    from lab.scanners import engine as scanners
    from lab.predmarkets.kalshi_account import Kalshi, public
    k = Kalshi('demo')
    if not k.configured:
        raise NotConfigured('Kalshi demo credentials are not configured')
    con = scanners._db()
    try:
        view = kalshi_trader.account_view(con, k, public, prod=lambda path: public(path, 'prod'))  # marks: production mid
        con.commit()
        try:  # the perps side of the same demo account: retired, read for display until flat
            from lab.predmarkets import kalshi_perps
            if kalshi_perps.retired():
                view['perps'] = {'venue': kalshi_perps.VENUE, 'label': kalshi_perps.EVIDENCE_LABEL, 'status': 'retired', 'positions': []}
            else:
                perps = kalshi_perps.Perps()
                view['perps'] = kalshi_perps.account_view(perps) if perps.enabled() else {'enabled': False}
        except Exception as e:
            view['perps'] = {'error': f'{type(e).__name__}'}
        return view
    finally:
        con.close()


MARKETDATA_WAIT = 6.0  # seconds the scheduler gives one cross-venue snapshot (slow venues show their last values, stale)


def marketdata_job():
    """Every minute: BTC, ETH, SOL cross-venue snapshot (lab.marketdata.cross), bounded by MARKETDATA_WAIT."""
    from lab.marketdata import board, cross
    snaps = cross.snapshot_many(cross.COINS, deadline=MARKETDATA_WAIT)
    if all(s.get('index') is None for s in snaps.values()):
        raise RuntimeError('no spot venue answered: ' + '; '.join(
            sorted({r['error'] for s in snaps.values() for r in s['rows'] if r.get('error')}))[:200])
    try:  # the v2 history (lab.marketdata.board); a failure here never costs the snapshot
        board.record(snaps)
        HISTORY.update(error=None, at=now_iso())
    except Exception as e:
        HISTORY.update(error=f'{type(e).__name__}: {e}'[:160], at=now_iso())
    return snaps


HISTORY = {'error': None, 'at': None}  # the marketdata job's last history write

VETO_JOB_WAIT = 2.0  # seconds the scheduler waits for the veto job before moving on (it finishes in the background)
_VETO_JOB = Background('vetoes')


def veto_job():
    """Hourly, measurement only: score the AI sleeve's vetoes whose horizon has passed (``lab.analyst.vetoes.score_due``,
    after ``lab.analyst.vetoes.backfill``), write the last week's retro (``lab.analyst.retros.write_due``) and rebuild the scored
    position calls (``lab.analyst.review_calls.write``) and the ratings record (``lab.ratings.scorecard.refresh``). Writes
    only veto_scores.jsonl, retros.jsonl, review_calls.json and ratings_record.json: never the journal, a P&L, a NAV or an order. Its own thread (``Background``)."""
    return _VETO_JOB.call(_score_vetoes, VETO_JOB_WAIT)


def _score_vetoes():
    from lab.trading import live
    from lab.analyst import retros, review_calls, vetoes
    from lab.data import loaders as data
    try:
        journal = live._journal()
    except Exception:
        journal = {}  # unreadable journal: nothing is marked taken later this run; the next run retries
    book = journal.get('ai_ideas')
    try:  # first the analyst vetoes of posts the sleeve never read (replaced or expired before a regular-hours run)
        backfilled = vetoes.backfill(live.STATE_DIR, review_calls._posts(live.STATE_DIR, 'ideas'), data.bars)
    except Exception as e:
        backfilled = f'{type(e).__name__}: {e}'[:160]
    value = vetoes.score_due(live.STATE_DIR, book, data.bars)
    value['backfilled'] = backfilled
    written = retros.write_due(live.STATE_DIR, book)
    value['retro'] = written['retro_id'] if written else None
    try:  # the analyst's position calls on rule holdings (lab.analyst.review_calls): derived, rebuilt whole each run
        value['review_calls'] = review_calls.write(live.STATE_DIR, journal.get('runs') or [], data.bars)['calls'] if journal else None
    except Exception as e:
        value['review_calls'] = f'{type(e).__name__}: {e}'[:160]
    try:  # the ratings record (lab.ratings.scorecard): ours and the banks' calls scored alike, rebuilt whole each run
        from lab.ratings import scorecard
        value['ratings_record'] = scorecard.refresh(live.STATE_DIR)  # its own capped, time-limited price reads
    except Exception as e:
        value['ratings_record'] = f'{type(e).__name__}: {e}'[:160]
    return value


HL_CARRY_WAIT = 2.0  # seconds the scheduler waits for the recorder before moving on (it finishes on its own thread)
_HL_CARRY = Background('hl_carry', still_running='StillRunning: the Hyperliquid carry recorder started {started} has '
                                                 'not finished; no second one starts')


def hl_carry_job():
    """Hourly, read-only public data (#982): ``lab.scanners.hl_carry.refresh`` appends Hyperliquid funding prints, daily opens
    and top-of-book to ``<LAB_LIVE_DIR>/hl_carry/`` and replays the carry rule on them (a paper shadow, display
    only). No key, account, order or allocation. Its own thread; a pass that finds a run in flight starts none."""
    def read():
        from lab.scanners import hl_carry
        return hl_carry.refresh()
    return _HL_CARRY.call(read, HL_CARRY_WAIT)


DRIFT_WAIT = 2.0  # seconds the scheduler waits for the drift check before moving on (it finishes on its own thread)
_DRIFT = Background('drift', still_running='StillRunning: the drift check started {started} has not finished; no second '
                                           'one starts')


def drift_job():
    """Hourly, display only (lab/research/drift.py): each live sleeve's fill NAV above T-bills against its holdout's windows,
    one record per sleeve and UTC day in ``<LAB_LIVE_DIR>/drift.jsonl``. Behind ``alphas[].drift``; no order reads
    it."""
    def read():
        from lab.research import drift
        return drift.refresh()
    return _DRIFT.call(read, DRIFT_WAIT)


def desk_db_job():
    """Every 5 minutes (lab/core/desk_db.py, ADR 0028): new lines of every append-only log under ``LAB_LIVE_DIR`` into
    ``desk.sqlite``. Writes only that file, no order, account or venue call. An unreadable log is an error; the
    rest are imported."""
    from lab.core import desk_db
    out = desk_db.import_logs(Path(os.environ['LAB_LIVE_DIR']))
    if out['errors']:
        raise RuntimeError(f"desk database import: {len(out['errors'])} log(s) failed: {out['errors']}"[:300])
    return out



ROUTINES_WAIT = 2.0  # seconds the scheduler waits for the routine jobs before moving on (an LLM call takes longer)
_ROUTINES = Background('routines', still_running='StillRunning: the routine jobs started {started} have not finished; '
                                                 'no second run starts')


def routines_job():
    """Every minute, own thread: the routine jobs whose UTC slot is due (ops/jobs/schedule.py), each logged in
    ``job_runs``. The forecaster may post through ``lab.predmarkets.forecast_feed.post``; the others write activity rows. No
    order, account or venue write."""
    def work():
        from ops.jobs import schedule
        return schedule.run_due()
    return _ROUTINES.call(work, ROUTINES_WAIT)


VOL_WAIT = 2.0  # seconds the scheduler waits for the chain recorder (about 30 requests) before moving on
_VOL = Background('vol', still_running='StillRunning: the option chain recording started {started} has not finished; '
                                       'no second one starts')


def vol_job():
    """Every 5 minutes, own thread: from 5 minutes before an NYSE session's close, the SPY, QQQ and IWM option chains
    into the desk database (``lab/data/options_chain.py``), once per underlying per session; a failed underlying
    is retried on the next pass. The chains only: ``vol_metrics`` and ``option_shadow`` are built from them on demand
    (``python -m lab.quant.shadow``, lab/quant/README.md "Who reads vol_metrics and option_shadow", #3648). Market data
    reads only, no order, account or venue write. ``VOL_RECORDER=0`` or staging (``STAGING=1``): off."""
    if os.environ.get('VOL_RECORDER', '1') == '0' or os.environ.get('STAGING') == '1':
        return {'off': 'VOL_RECORDER=0 or staging'}

    def work():
        from lab.core import desk_db
        from lab.data import options_chain
        con = desk_db.connect()
        try:
            return options_chain.record(con, datetime.now(timezone.utc))
        finally:
            con.close()
    return _VOL.call(work, VOL_WAIT)


PARITY_WAIT = 2.0  # seconds the scheduler waits for the parity collector (nine leagues on two venues) before moving on
_PARITY = Background('parity_collect', still_running='StillRunning: the parity quote collector started {started} has '
                                                     'not finished; no second one starts')
# A venue's 429 (urllib's "HTTP Error 429: Too Many Requests"): the run sends that venue no further request, and the
# job sends none at all for PARITY_BACKOFF_FIRST, doubling on each limited run up to PARITY_BACKOFF_CAP; a run with no
# 429 resets it. Kalshi is also read by the scanners here and by research downloads from the owner's PC.
RATE_LIMITED = re.compile(r'\b429\b|Too Many Requests', re.I)
PARITY_BACKOFF_FIRST, PARITY_BACKOFF_CAP = 1200, 7200
PARITY_BACKOFF = {'until': None, 'wait': 0, 'venue': None}


class RateLimited(ReadFailed):
    """A venue answered 429 (``RATE_LIMITED``): the parity collector backs off (``PARITY_BACKOFF``) and its job reads
    failed with this text, never a traceback."""


def _limited_sources(src, limited):
    """``src`` (``parity_scorecard.Sources``) with each reader stopped for the rest of the run once its venue answered
    429: the venue goes into ``limited`` and every later call to it raises ``RateLimited`` without a request."""
    import dataclasses

    def guard(venue, fn):
        def call(*args):
            if venue in limited:
                raise RateLimited(f'{venue} answered 429 earlier in this run; no further request')
            try:
                return fn(*args)
            except Exception as e:
                if RATE_LIMITED.search(safe_str(e)):
                    limited.add(venue)
                raise
        return call
    return dataclasses.replace(src, kalshi_events=guard('kalshi', src.kalshi_events),
                               poly_games=guard('polymarket', src.poly_games),
                               poly_asks=guard('polymarket', src.poly_asks), poly_book=guard('polymarket', src.poly_book))


def parity_collect(now=None, desk=None, sources=None):
    """One ``parity_scorecard`` snapshot (``--collect``'s ``collect``) into ``<desk>/parity_scorecard.sqlite``, with
    the job's rules around it: off after the experiment's pre-registered window end (the toml's ``holdout[1]``, UTC
    date) and while backing off a 429; a run in which any league failed raises (``ReadFailed``, or ``RateLimited``
    when a venue limited it), after its pairs and run rows are committed."""
    from lab.research.studies import parity_scorecard as study
    now = now or datetime.now(timezone.utc)
    cfg = study.spec()
    end = cfg['holdout'][1]
    if now.date().isoformat() > end:
        return {'off': f'the forward window ended {end} ({study.EXPERIMENT}); nothing is collected after it'}
    until = PARITY_BACKOFF['until']
    if until is not None and now < until:
        raise RateLimited(f"RateLimited: {PARITY_BACKOFF['venue']} answered 429; backing off until "
                          f"{until.isoformat(timespec='seconds')}, no request sent")
    if desk is None:
        from lab.scanners import engine
        desk = engine.DB.parent  # the study's own default: the store sits beside scanners.sqlite
    limited = set()
    src = _limited_sources(sources or study.live_sources(), limited)
    Path(desk).mkdir(parents=True, exist_ok=True)
    con = study._con(Path(desk) / study.STORE)
    try:
        out = study.collect(con, cfg, src)
    finally:
        con.close()
    if limited:
        wait = min(max(2 * PARITY_BACKOFF['wait'], PARITY_BACKOFF_FIRST), PARITY_BACKOFF_CAP)
        PARITY_BACKOFF.update(until=now + timedelta(seconds=wait), wait=wait, venue=', '.join(sorted(limited)))
        raise RateLimited(f"RateLimited: {PARITY_BACKOFF['venue']} answered 429; {len(out['errors'])} of "
                          f"{len(study.em.LEAGUES)} leagues not read, backing off {wait // 60} min", value=out)
    PARITY_BACKOFF.update(until=None, wait=0, venue=None)
    if out['errors']:
        raise ReadFailed(f"parity collect: {len(out['errors'])} of {len(study.em.LEAGUES)} leagues failed: "
                         + '; '.join(f'{k}: {v}' for k, v in sorted(out['errors'].items()))[:240], value=out)
    return out


def parity_collect_job():
    """Every 10 minutes, own thread: the forward quote collector of ``kalshi-polymarket-parity-scorecard`` (QUEUE.md
    row 72, ``lab/research/studies/parity_scorecard.py``): public Kalshi and Polymarket quotes of the matched games, each
    event's first qualifying pair and the counts, into ``parity_scorecard.sqlite`` beside ``scanners.sqlite``. No key,
    account, signing or order (Polymarket is data only, ADR 0026). Off after the window end (``parity_collect``),
    with ``PARITY_COLLECT=0`` and on staging (``STAGING=1``)."""
    if os.environ.get('PARITY_COLLECT', '1') == '0' or os.environ.get('STAGING') == '1':
        return {'off': 'PARITY_COLLECT=0 or staging'}
    return _PARITY.call(parity_collect, PARITY_WAIT)


class RecorderDown(ReadFailed):
    """A recorder has had no healthy heartbeat for its grace (a liquidation-feed venue, ``liquidations.DOWN_GRACE_S``;
    the Kalshi book recorder, ``kalshi_books.DOWN_GRACE_S``) or passed a disk bound: its job (``liq_record``,
    ``kbook_record``) reads failed with the reason and serves the recorder's status as its value."""


def liq_record_job():
    """Every minute, on the loop's thread (file reads only, no request): the keyless liquidation-feed recorder of
    ``perp-liquidation-reversion`` (``lab/marketdata/liquidations.py``, #3365). It starts the Bybit and OKX recorder
    threads unless they are alive (each reconnects by itself; one that ended is started again here) and serves their
    heartbeat: state, session start, messages today, last message, the last 24 hours' coverage. Counts and coverage
    only; no key, account or order. Files under ``<DESK_DATA_DIR>/liquidations``. ``LIQ_RECORD=0`` (and staging,
    ``STAGING=1``): off; ``LIQ_RECORD=status``: no thread here, the status of a recorder run
    elsewhere on the volume (``python -m lab.marketdata.liquidations run``). With the default, no thread starts either
    while another process holds the recorder's lock (``liquidations.claim``): production's ``desk-liq`` container, #3374."""
    mode = os.environ.get('LIQ_RECORD', '1')
    if mode == '0' or os.environ.get('STAGING') == '1':
        return {'off': 'LIQ_RECORD=0 or staging'}
    from lab.marketdata import liquidations
    root = DATA / 'liquidations'
    since = None if mode == 'status' else liquidations.ensure_running(root)['since']
    out = liquidations.status(root, started=since)
    if out['down']:
        raise RecorderDown('RecorderDown: ' + '; '.join(
            f"{name} not connected (last heartbeat {out['venues'][name]['last_beat_at'] or 'never'}): "
            f"{out['venues'][name]['reason']}" for name in out['down'])[:280], value=out)
    return out


def kbook_record_job():
    """Every minute, on the loop's thread (file reads only, no request): the heartbeat of the keyless Kalshi order-book
    recorder of ``kalshi-maker-queue-forward`` (``lab/marketdata/kalshi_books.py``, #3498), which runs in its own
    container ``desk-kbooks`` (``terraform/prod_vm.cloud-init.yaml``), never in this process. Serves its state, last
    sweep, the universe's age, rows today, 24-hour coverage and disk; fails (``RecorderDown``) when it has no healthy
    sweep for ``kalshi_books.DOWN_GRACE_S``, its universe is older than ``kalshi_books.STALE_UNIVERSE_S`` (re-lists
    failing, #3511) or a disk bound is passed. ``KALSHI_BOOKS=status`` reads it (production); unset or
    ``0``, and on staging, off. Counts only; no key, account or order."""
    if os.environ.get('KALSHI_BOOKS', '0') != 'status' or os.environ.get('STAGING') == '1':
        return {'off': 'KALSHI_BOOKS is not status, or staging'}
    from lab.marketdata import kalshi_books
    out = kalshi_books.status(DATA / 'kalshi_books')
    problems = ([f"not recording (last heartbeat {out['last_beat_at'] or 'never'}): {out['reason']}"]
                if out['state'] != 'connected' else []) + (
        [f"universe {out['universe_age_s']} s old (re-listed {out['relisted_at']}): {out['relist_error']}"]
        if out['stale'] else []) + out['disk']['warn']
    if problems:
        raise RecorderDown(('RecorderDown: Kalshi books ' + '; '.join(problems))[:280], value=out)
    return out


NOTIFY_WAIT = 2.0  # seconds the scheduler waits for a notifications refresh before moving on (it finishes on its own thread)
# The job's one publisher (#536): 'notifications' is in JOBS above, so the runner can add ``running`` to its record.
_NOTIFY = Background('notifications', still_running='StillRunning: the notifications refresh started {started} '
                                                    'has not finished; no second one starts')


def notifications_job():
    """Every minute (#490): ``lab.core.notifications.refresh`` normalizes what the desk recorded and a copy of ``JOBS``
    into the notify-1 store at ``<LAB_LIVE_DIR>/notifications``, which ``GET /api/notifications`` only reads.
    Local files only, nothing else written. The store's only writer: the library's lock holds within one process,
    ``start`` runs one loop per process and nothing else calls ``refresh``. Runs through ``Background`` (waits at
    most NOTIFY_WAIT; a pass that finds a refresh in flight is a StillRunning failure the refresh's own outcome
    replaces). On staging (``STAGING=1``) every event is labelled ``service_env: staging``."""
    jobs = {name: dict(job) for name, job in JOBS.items()}  # this pass's job states, copied on the scheduler thread
    return _NOTIFY.call(lambda: _notifications_refresh(jobs), NOTIFY_WAIT)


def _notifications_refresh(jobs):
    """The notifications job's run: one refresh. It raises on failure; ``Background`` records and publishes it."""
    from lab.core import notifications
    return notifications.refresh(jobs)


FORWARD_BENCHMARK_WAIT = 2.0  # display-only read; a slow provider never blocks the order jobs
_FORWARD_BENCHMARK = Background('forward_benchmark', still_running='StillRunning: the forward benchmark read started '
                                '{started} has not finished; no second one starts')
_FORWARD_BENCHMARK_SEEN = {'key': None}


def forward_benchmark_key():
    from lab.desk import risk
    path = Path(os.environ['LAB_LIVE_DIR']) / 'valuations.jsonl'
    stat = path.stat() if path.exists() else None
    return (risk.sessions_through(datetime.now(timezone.utc)),
            (stat.st_mtime_ns, stat.st_size) if stat else None)


def forward_benchmark_job():
    """Hourly display-only reference read, also owed after a valuation append or completed session."""
    def read():
        from lab.accounting import forward_benchmark
        _FORWARD_BENCHMARK_SEEN['key'] = forward_benchmark_key()
        return forward_benchmark.refresh()
    return _FORWARD_BENCHMARK.call(read, FORWARD_BENCHMARK_WAIT)


def forward_benchmark_owed():
    return (not _FORWARD_BENCHMARK.progress()[1] and _FORWARD_BENCHMARK_SEEN['key'] is not None
            and _FORWARD_BENCHMARK_SEEN['key'] != forward_benchmark_key())


RISK_WAIT = 5.0  # seconds the scheduler waits for a risk read before moving on (it finishes on its own thread)
_RISK = Background('risk', still_running='StillRunning: the risk read started {started} has not finished; no second one starts')
# Set by a risk run that found no current account read (lab.desk.risk.NoAccount), cleared when a run starts: ``risk_owed``.
_RISK_AWAITS = {'account': False}
# Positions (symbol -> qty, ``lab.desk.risk.held_qty``) and completed sessions (``through``, ``lab.desk.risk.sessions_through``)
# the last risk run started from, for ``risk_fill`` and ``risk_session``. None before the first run (positions also
# after a run without a current account read).
_RISK_BOOK = {'positions': None, 'through': None}
# The last whole bar read of the risk job (``lab.desk.risk.refresh``'s ``cache``): a run owed to a fill reuses it while it
# reaches the same completed sessions and holds every symbol (``lab.desk.risk.reusable``). Written only by the job's runs.
_RISK_BARS: dict = {}
# The crisis replays' day returns (``lab.desk.risk.replay_returns``), kept for the process's life, so a run reads only
# symbols new to the book.
_RISK_REPLAYS: dict = {}


def risk_job():
    """Hourly, display only: the book's risk (``lab.desk.risk.refresh``): per position 60-day vol and ATR; per sleeve and
    book the 1-day dollar vol and 95% VaR, betas to SPY and BTC; top-5 concentration, risk share by class,
    scenarios, the post-plan book and the overnight horizon, for /api/desk ``book.risk``. Paper Alpaca positions
    only, from this pass's account value and this process's plan (``current``), plus Alpaca daily bars. It places,
    sizes, stops and cancels nothing, and no order job reads it. Own thread (``Background``). Without a current
    account read, or with no bars, it is a failed read. Owed early (``OWED``): ``risk_owed``, ``risk_fill``
    (reusing that day's bars, ``_RISK_BARS``) and ``risk_session``."""
    account = JOBS['account']['value']  # taken on the scheduler thread: the run builds on this pass's account read
    plan, reuse = current('preview'), risk_fill()
    return _RISK.call(lambda: _risk_read(account, plan, reuse), RISK_WAIT)


def _risk_read(account, plan=None, reuse=False):
    """The risk job's run: one ``lab.desk.risk.refresh``; ``lab.desk.risk.Unavailable`` is a failed read,
    ``lab.desk.risk.NoAccount`` marks the job owed to the account read (``risk_owed``). Keeps the positions and
    completed sessions (``_RISK_BOOK``) for ``risk_fill`` and ``risk_session``."""
    from lab.desk import risk
    _RISK_AWAITS['account'] = False
    _RISK_BOOK['positions'] = risk.held_qty(account)
    _RISK_BOOK['through'] = risk.sessions_through(datetime.now(timezone.utc))
    try:
        replays = _RISK_REPLAYS if os.environ.get('RISK_REPLAYS') != '0' else None  # '0': the test run (tests/__init__.py)
        result = risk.refresh(account, plan=plan, cache=_RISK_BARS, reuse=reuse, replays=replays)
        if replays is not None:
            active = set(risk.held_qty(account) or {})
            for day_dict in _RISK_REPLAYS.values():
                if isinstance(day_dict, dict):
                    for sym in list(day_dict.keys()):
                        if sym not in active:
                            day_dict.pop(sym, None)
        return result
    except risk.Unavailable as e:
        _RISK_AWAITS['account'] = isinstance(e, risk.NoAccount)
        raise ReadFailed(safe_str(e)) from None


def risk_fill():
    """Whether the account's current read holds other positions than the last risk run used (a fill; marks are none)."""
    from lab.desk import risk
    used, now = _RISK_BOOK['positions'], risk.held_qty(JOBS['account']['value'])
    return used is not None and now is not None and now != used


def risk_session():
    """Whether a class completed a session since the last risk run started (``lab.desk.risk.sessions_through``): the NYSE
    bar settled (``lab.desk.regime.BAR_SETTLE['nyse']``) or a coin's UTC day ended (15 minutes after midnight UTC), so
    the shares are valued at the close, not an after-hours print. At most one run per class per session. False
    before the first run and while the account read is not current."""
    from lab.desk import risk
    used = _RISK_BOOK['through']
    return (used is not None and risk.account_current(JOBS['account']['value'])
            and risk.sessions_through(datetime.now(timezone.utc)) != used)


def risk_owed():
    """Whether the risk job is due before its hourly cadence: its last run found no current account read, none is in
    flight, and the account read is current now; or the read shows a fill (``risk_fill``); or a class completed a
    session (``risk_session``). Never while the account still fails, nor after a failure of its own bar read."""
    if _RISK.progress()[1]:
        return False
    from lab.desk import risk
    if _RISK_AWAITS['account']:
        return risk.account_current(JOBS['account']['value'])
    return risk_fill() or risk_session()


def venue_accounts_job():
    """Every minute, read-only: the accounts the hedge job does not read (lab.desk.book) and every account's equity
    history."""
    from lab.desk import book
    return book.job(JOBS['venue_accounts']['value'], JOBS['hedge'], JOBS['kalshi'])


ALERTS_WAIT = 2.0  # seconds the scheduler waits for the alerts check before moving on (it finishes on its own thread)
# The check's runner (#536's shared publisher): the only writer of JOBS['alerts'] for a run, one run at a time; a pass
# that finds the last run in flight is StillRunning and starts none. The run state lives there, not in _ALERTS.
_ALERTS_RUN = Background('alerts', still_running='StillRunning: the alerts check started {started} has not finished; '
                                                 'no second one starts')
_ALERTS = {'off': None, 'identity': None}  # the last disabled reason logged, and the token's account (GET /user)
_ALERTS_MODULE: list = []  # ops/jobs/alerts.py, loaded by the first enabled run


def alerts_disabled():
    """Why the in-service alerts check does not run in this process, or None. Environment reads only, so /api/system
    shows it from the process start (before the first pass, under DESK_PAUSE=1) and the alerts workflow runs the
    full check."""
    from lab.trading import safety
    if safety.staging():
        return 'staging preview (production alerts only)'
    if paused():
        return 'DESK_PAUSE=1: the scheduler is not running'
    if not os.environ.get('ALERTS_GITHUB_TOKEN', '').strip():
        return 'ALERTS_GITHUB_TOKEN not set'
    if len(os.environ.get('DESK_ANALYST_TOKEN', '')) < 32:  # what the service's own API requires (analyst_authorized)
        return 'DESK_ANALYST_TOKEN not set'
    return None


def alerts_module():
    """ops/jobs/alerts.py (stdlib only), loaded by path once; the image copies it with the rest of ops/jobs/."""
    if not _ALERTS_MODULE:
        import importlib.util
        spec = importlib.util.spec_from_file_location('desk_alerts', Path(__file__).resolve().parent.parent / 'ops' / 'jobs' / 'alerts.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _ALERTS_MODULE.append(module)
    return _ALERTS_MODULE[0]


def alerts_last_run():
    """When the in-service alerts check last completed without failure (UTC ISO), or None: /healthz
    ``alerts_last_run`` (ops/jobs/alerts.py ``in_service``). Written under the runner's lock after the run's JOBS
    record, so no reader sees a success the job's row does not show. In memory: None after a restart until the
    first good run."""
    return _ALERTS_RUN.ok_at


def alerts_job():
    """Hourly (#454): ops/jobs/alerts.py's check inside the service, the only writer of the ``alerts.IN_SERVICE`` classes'
    issues; the alerts workflow watches /healthz and this job's freshness. It reads the service's own API over
    loopback (``http://127.0.0.1:$PORT``, GET only, no redirects) with DESK_ANALYST_TOKEN and writes issues with
    ALERTS_GITHUB_TOKEN (fine-grained, this repo, Issues read/write). Neither token is logged, served or kept
    outside the environment. Without that variable, on staging or under DESK_PAUSE=1 the job is ``disabled``
    (``alerts_disabled``): one log line, nothing read or written, a plain value. The check runs on its own thread
    (``_ALERTS_RUN``, ``Background``), waited on at most ALERTS_WAIT; each socket operation is bounded by
    alerts.TIMEOUT, and a run still in flight at the next call is a StillRunning failure that starts none. The run
    is published once when it ends and its failure logged as ``alerts failed: ...``."""
    off = alerts_disabled()
    if off:
        if _ALERTS['off'] != off:
            _ALERTS['off'] = off
            print(f'alerts: disabled: {off}; the alerts workflow runs the full check', flush=True)
        return {'disabled': off}
    return _ALERTS_RUN.call(_alerts_check, ALERTS_WAIT)


def _alerts_check():
    """The alerts job's thread: one ops/jobs/alerts.py run as writer of the per-class issues (``alerts.OWNED``). A failure
    is recorded as its class only (alerts.failure), never a message that could carry a URL or a token:
    ``ReadFailed(...) from None``, published exactly with no traceback. A partial GitHub failure is a failed run
    (classes named) and the job keeps its last value. Runs are serial, so each run reads the last run's writes."""
    alerts = None
    try:
        alerts = alerts_module()
        token, redact = os.environ.get('ALERTS_GITHUB_TOKEN', '').strip(), _alerts_redact()
        result = alerts.run(f"http://127.0.0.1:{os.environ.get('PORT', '8080')}", alerts.REPO,
                            os.environ.get('DESK_ANALYST_TOKEN'), token, writer='service',
                            log=lambda line: print(f'alerts: {redact(line)}', flush=True), redact=redact,
                            mention=_alerts_mention(alerts, token))
    except Exception as e:  # noqa: BLE001 - the class only, never a message (it could carry a URL or a token)
        raise ReadFailed(f"{alerts.failure(e) if alerts else type(e).__name__}: the alerts check failed") from None
    if result['code']:
        raise ReadFailed(f"GitHubError: GitHub calls failed for {', '.join(result['failed']) or 'the issues'}")
    return {'changes': len(result['done']), 'failed': result['failed']}


def _alerts_redact():
    """Text with every secret-named environment variable's value (``env_secrets``) replaced by ``[redacted]``."""
    import replay
    secrets = replay.env_secrets()  # longest first, so the alternation takes a whole value before a part of it
    pattern = re.compile('|'.join(map(re.escape, secrets))) if secrets else None
    return (lambda text: pattern.sub(replay.REDACTED, text)) if pattern else (lambda text: text)


def _alerts_mention(alerts, token):
    """The login the job's new and reopened issues @-mention (``alerts.mention_for``): ALERTS_NOTIFY (default
    example-user), unless ALERTS_GITHUB_TOKEN is that account's own (GitHub notifies nobody of their own activity).
    The token's account is read once per process (GET /user; retried next run on failure)."""
    notify = os.environ.get('ALERTS_NOTIFY', alerts.NOTIFY).strip()
    if not alerts.LOGIN.fullmatch(notify):
        print('alerts: ALERTS_NOTIFY is not a GitHub login: the issues mention nobody', flush=True)
        return None
    if _ALERTS['identity'] is None:
        try:
            login = alerts.GitHub(alerts.REPO, token).login()
            _ALERTS['identity'] = login if isinstance(login, str) and alerts.LOGIN.fullmatch(login) else None
        except Exception as e:  # noqa: BLE001 - the class only; the issues still mention (a self-mention is silent)
            print(f"alerts: the token's account is unknown ({alerts.failure(e)})", flush=True)
        if _ALERTS['identity']:
            mention = alerts.mention_for(notify, _ALERTS['identity'])
            print(f"alerts: issues are written as {_ALERTS['identity']}; "
                  + (f'new and reopened ones mention @{mention}' if mention else
                     'no mention (the same account: GitHub notifies nobody of their own activity)'), flush=True)
    return alerts.mention_for(notify, _ALERTS['identity'])


# The order of every pass. The order jobs keep their relative order (trader, probes, account first; hedge, ledger and
# Kalshi after the scanners and intel); none waits on the market read, brief or preview. The preview runs
# just before the market read, so the read is built on the plan from the first pass; the book's risk runs after the
# brief, waiting at most RISK_WAIT.
def markets_job():
    """The Markets boards (lab.desk.markets): starts a background build of each board past its TTL (curve 1 h, sentiment
    15 min, crypto table and movers 5 min) and returns their statuses at once. Display only. ``MARKETS_BOARD=0``:
    off."""
    from lab.desk import markets
    if not markets.enabled():
        return {'off': 'MARKETS_BOARD=0'}
    markets.HELD['symbols'] = markets.held_from(JOBS['account']['value'], JOBS['venue_accounts']['value'])
    return markets.tick()


JOB_FNS = {'trader': trader, 'probes': probes, 'account': account, 'scanners': scanners_job, 'intel': intel_job,
           'hedge': hedge_job, 'ledger': ledger_job, 'kalshi': kalshi_job,
           'preview': preview, 'market_read': market_read_job, 'brief': brief_job, 'risk': risk_job, 'marketdata': marketdata_job,
           'venue_accounts': venue_accounts_job, 'forward_benchmark': forward_benchmark_job, 'backup': backup_job, 'vetoes': veto_job,
           'hl_carry': hl_carry_job, 'drift': drift_job, 'desk_db': desk_db_job, 'routines': routines_job, 'alerts': alerts_job, 'notifications': notifications_job,
           'markets': markets_job, 'vol': vol_job, 'parity_collect': parity_collect_job, 'liq_record': liq_record_job,
           'kbook_record': kbook_record_job}
# Jobs also due before their cadence when their predicate says so (checked each pass, in ``JOB_FNS`` order): the risk
# job via ``risk_owed``, ``risk_fill`` and ``risk_session``.
OWED = {'risk': risk_owed, 'forward_benchmark': forward_benchmark_owed}


def owed(name):
    """``OWED[name]()``, never raising: a predicate that fails owes nothing, and the loop goes on."""
    try:
        return name in OWED and bool(OWED[name]())
    except Exception:  # noqa: BLE001 - the job then runs at its cadence, as without a predicate
        return False


# The loop says which job it is in, and a watchdog thread restarts the service (systemd Restart=always) when one job
# holds it too long or the scheduler thread dies outside a job (#1792), logging every thread's stack (incident
# 2026-11-03).
LOOP_STALL_SECONDS = 600
LOOP = {'job': None, 'since': None}
JOB_TIMES: dict = {}  # job -> its largest pass in seconds since the last ``job times`` line (Cloud Logging, docs/operations/ops.md)
JOB_TIMES_EVERY = 60  # watchdog wakes between lines: one line an hour


def stalled_job(now, limit=LOOP_STALL_SECONDS):
    """The job holding the loop past ``limit`` seconds, or None."""
    job, since = LOOP['job'], LOOP['since']
    return job if job is not None and since is not None and now - since > limit else None


def job_times_line() -> str | None:
    """One line for Cloud Logging, slowest first, and a fresh count; None when no pass ran."""
    if not JOB_TIMES:
        return None
    times = dict(JOB_TIMES)
    JOB_TIMES.clear()
    return 'job times: ' + json.dumps(dict(sorted(times.items(), key=lambda kv: -kv[1])))


def loop_watchdog(stop, die=os._exit):
    wakes = 0
    while not stop.wait(60):
        wakes += 1
        try:
            if wakes % JOB_TIMES_EVERY == 0 and (line := job_times_line()):
                print(line, flush=True)
        except Exception:  # noqa: BLE001 - a line that cannot be written never stops the watchdog
            pass
        job = stalled_job(time.time())
        dead = _WORKER is not None and not _WORKER.is_alive() and not stop.is_set()
        if job is not None or dead:
            why = f'{job} has held the loop past {LOOP_STALL_SECONDS}s' if job is not None else 'scheduler thread died'
            try:
                print(f'scheduler stalled: {why}; restarting', flush=True)
                faulthandler.dump_traceback(all_threads=True, file=sys.stderr)
            finally:
                die(1)


# Jobs that run ahead of any other due job at every step of a pass (#2018): the heartbeat (``LIVENESS_JOBS`` in
# terminal/service.py) and the probes. A pass at the hourly mark runs the preview, scanners, intel and the desk
# database inline for over three minutes; without this the trader and account waited for all of it and /healthz read
# ``stalled``. Now one slow job delays them by its own run only.
FIRST = ('trader', 'probes', 'account')
# #2624: the other one-minute jobs too, once each has run: the hourly pass (preview, scanners, intel, desk_db; 205 s on
# 2026-11-13) left `routines` and `notifications` 3.5 min old when the hourly alerts check read them, past their 180 s
# window, so they read stale and alert #2610 fired though every run had succeeded.
MINUTE = 60


def scheduler(stop):
    """The loop: every 15 s a pass over ``JOB_FNS`` in order, running each job whose cadence has elapsed (all on the
    first pass); before each job a pass also runs any job in ``FIRST`` whose cadence has elapsed, and, once the pass
    itself has run a ``MINUTE``, any other one-minute job that has run once and whose cadence has elapsed. So a slow
    job never holds the trader, the account or another one-minute job past about two minutes plus its own run, and a
    pass shorter than a minute keeps ``JOB_FNS`` order. The preview also runs right after a trader run
    that sent orders. The market read also runs once per loop when the loop's first fresh preview has published and
    no read begun before it is in flight (``Background.progress``); the rerun stays owed until such a read begins. A
    job in ``OWED`` also runs when its predicate says so."""
    from lab.core import activity
    activity.log('system', f"Bot started (source {source_sha()})")
    last = {name: 0.0 for name in JOB_FNS}
    plan = {'landed': False, 'reread': False}  # the loop's first fresh preview has published; the read owes a rerun

    def step(name, fn):
        traded = name == 'preview' and (JOBS['trader']['value'] or {}).get('orders')
        began, busy = _MARKET_READ.progress() if name == 'market_read' else (0, False)
        reread = name == 'market_read' and plan['reread'] and not busy  # never waits on a read begun before the plan
        if time.time() - last[name] >= CADENCE[name] or traded or reread or owed(name):
            runs = JOBS[name]['runs']
            LOOP.update(job=name, since=time.time())
            run_job(name, fn)
            JOB_TIMES[name] = max(JOB_TIMES.get(name, 0.0), round(time.time() - LOOP['since'], 1))
            LOOP.update(job=None, since=None)
            last[name] = time.time()
            if name == 'market_read':
                if not busy or _MARKET_READ.progress()[0] != began:  # this pass began a read, after the plan landed
                    plan['reread'] = False
            elif name == 'preview' and not plan['landed'] and JOBS[name]['runs'] != runs and JOBS[name]['error'] is None:
                plan['landed'] = plan['reread'] = True

    minute = tuple(name for name in JOB_FNS if name not in FIRST and CADENCE[name] <= MINUTE)
    while not stop.is_set():
        began_pass = time.time()
        for name, fn in JOB_FNS.items():
            # the FIRST jobs themselves keep their JOB_FNS order; a one-minute job keeps its place until its first run
            # and in any pass shorter than a minute so far
            late = time.time() - began_pass >= MINUTE
            ahead = () if name in FIRST else FIRST + tuple(m for m in minute if late and m != name and last[m])
            for first in ahead:
                if first in JOB_FNS and not stop.is_set():
                    step(first, JOB_FNS[first])
            if stop.is_set():
                break
            step(name, fn)
        stop.wait(15)


# ------------------------------------------------------------------ start-up and the switches

def paused() -> bool:
    """``DESK_PAUSE=1``: no scheduler, so no job, order or volume write (docs/operations/ops.md restore); /healthz says
    ``paused``."""
    return os.environ.get('DESK_PAUSE') == '1'


def sigterm_handler(stop, worker):
    """The scheduler process's SIGTERM handler (``_start``; under ``DESK_PROCESS=split`` the trader's: the web process
    keeps the default, the supervisor has its own): sets ``stop``, waits up to 25 s for ``worker``, then exits 0 by
    ``SystemExit(0)``. A SIGTERM that lands once the process is already exiting (a second one: tini -g and the split
    supervisor each send one; or one inside ``threading._shutdown``, after main returned) only sets ``stop`` and
    returns: a ``SystemExit`` raised there prints a traceback, which mails the production-error alert (#2350)."""
    raised = []

    def handler(_signum, frame):
        stop.set()
        if worker is not None and worker.is_alive() and threading.current_thread() is not worker:
            worker.join(timeout=25)
        if raised or sys.is_finalizing() or _exiting(frame):
            return
        raised.append(True)
        raise SystemExit(0)
    return handler


def _exiting(frame):
    """Is ``frame`` (a signal handler's) inside ``threading._shutdown``: main returned, the remaining threads joining?"""
    shutdown = getattr(getattr(threading, '_shutdown', None), '__code__', None)
    while frame is not None:
        if frame.f_code is shutdown:
            return True
        frame = frame.f_back
    return False


_WORKER = None  # the scheduler thread ``start`` last started: at most one alive per process (#405)
_START_LOCK = threading.Lock()
_READER = None  # ``attach_web``'s reader of the trader's records (``DESK_PROCESS=web``), or None

# The display jobs a page read may start (#3667). A request never reads upstream: it serves what ``JOBS`` holds. With
# ``DESK_ENV=dev`` no loop runs (``_start``), so while the terminal serves (``serve_on_demand``) a read of one of these
# starts one run as the loop would (``run_job``) on a daemon thread, at most one in flight and one start per cadence.
ON_DEMAND_JOBS = ('market_read', 'marketdata')
_ON_DEMAND = {'stop': None, 'threads': {}, 'started': {}}
_ON_DEMAND_LOCK = threading.Lock()


def serve_on_demand(stop):
    """``main``'s: turn ``on_demand``'s runs on in a serving ``DESK_ENV=dev`` process until ``stop`` is set. Off
    everywhere else: there the loop runs the jobs, or the trader's records bring them (``DESK_PROCESS=web``)."""
    if DEV:
        with _ON_DEMAND_LOCK:
            _ON_DEMAND.update(stop=stop, threads={}, started={})


def on_demand(name, clock=time.monotonic):
    """Will display job ``name`` (``ON_DEMAND_JOBS``) be read without the request reading it? True while this
    process's loop runs or the trader's records load (``DESK_PROCESS=web``), and while ``serve_on_demand`` is on,
    where a call finding no run in flight and none started within ``CADENCE[name]`` starts one on a daemon thread
    and never waits on it. False when nothing reads it here (``DESK_PAUSE=1``, a script, a test)."""
    if name not in ON_DEMAND_JOBS:
        raise ValueError(f'not an on-demand job: {name}')
    reader = _READER
    if looping() or (reader is not None and reader.is_alive()):
        return True
    with _ON_DEMAND_LOCK:
        stop = _ON_DEMAND['stop']
        if stop is None or stop.is_set():
            return False
        thread, now = _ON_DEMAND['threads'].get(name), clock()
        if (thread is None or not thread.is_alive()) and now - _ON_DEMAND['started'].get(name, float('-inf')) >= CADENCE[name]:
            thread = threading.Thread(target=run_job, args=(name, JOB_FNS[name]), daemon=True, name=f'{name}-on-demand')
            thread.start()
            _ON_DEMAND['threads'][name], _ON_DEMAND['started'][name] = thread, now
        return True


def start(stop):
    """``main``'s start of the scheduler, by ``DESK_PROCESS`` (terminal/split.py, #1795): unset, ``_start`` (jobs in
    the web process); ``web``, ``attach_web`` (no job; the trader process's records load into ``JOBS``);
    ``trader``, ``_start`` plus the records' publisher, returning only when ``stop`` is set (SIGTERM)."""
    import split
    mode = split.role()
    if mode == 'web':
        return attach_web(stop)
    worker = _start(stop)
    if mode == 'trader':
        split.start_publisher(stop, sys.modules[__name__])
        while not stop.wait(3600):
            pass
    return worker


def _start(stop):
    """The scheduler's start: with ``DESK_ENV=dev`` (``DEV``) nothing starts or is checked; the persistent volume
    must be mounted at ``DATA`` (else ``RuntimeError('persistent_volume_required')``, before the server serves);
    with ``DESK_PAUSE=1`` no scheduler starts; otherwise ``restore_warm`` runs and the scheduler thread starts.
    Returns it, or None. While it is alive a later call starts nothing and returns it (one loop per process,
    #405); after it ended a later call starts again, while a ``Background`` run it left in flight still starts no
    second run."""
    global _WORKER
    if DEV:
        return None
    with _START_LOCK:  # two concurrent starts cannot both see no loop
        if _WORKER is not None and _WORKER.is_alive():  # a dead loop is not "already running" (lab/desk/brief.py's check)
            print('The scheduler is already running: this start starts nothing (one loop, so no job runs twice)', flush=True)
            return _WORKER
        if not any(line.split()[1] == str(DATA) for line in Path('/proc/mounts').read_text().splitlines()):
            raise RuntimeError('persistent_volume_required')
        if paused():  # docs/operations/ops.md restore: nothing writes the volume while restored files are uploaded
            print('DESK_PAUSE=1: the scheduler is not started (no jobs, no orders, no writes); the terminal serves read-only',
                  flush=True)
            return None
        login_sessions = getattr(VIEWS, 'AUTH', None)  # the terminal's login store (terminal/auth.py)
        if login_sessions is not None:  # after the DESK_PAUSE check: a paused restore writes nothing to the volume
            login_sessions.attach(DATA / 'auth')  # sessions and their key persist here across restarts
        restored = restore_warm()  # before the first pass: the display jobs' last good values, labelled restored
        if restored:
            print(f"warm restart: restored {', '.join(restored)}; each reads 'restored' until its first run", flush=True)
        worker = threading.Thread(target=scheduler, args=(stop,), daemon=True, name='scheduler')
        worker.start()
        threading.Thread(target=loop_watchdog, args=(stop,), daemon=True, name='loop-watchdog').start()
        _WORKER = worker
        if threading.current_thread() is threading.main_thread():
            import signal
            if hasattr(signal, 'SIGTERM') and signal.getsignal(signal.SIGTERM) in (signal.SIG_DFL, None):
                signal.signal(signal.SIGTERM, sigterm_handler(stop, worker))
        return worker


def attach_web(stop):
    """``DESK_PROCESS=web``'s start in place of ``start`` (terminal/split.py): no scheduler, no job. The same volume
    check; the login store attached as ``start`` does (not under ``DESK_PAUSE=1``); then the reader that loads the
    trader process's records into ``JOBS``. Returns the reader thread, or None with ``DESK_ENV=dev``."""
    if DEV:
        return None
    if not any(line.split()[1] == str(DATA) for line in Path('/proc/mounts').read_text().splitlines()):
        raise RuntimeError('persistent_volume_required')
    login_sessions = getattr(VIEWS, 'AUTH', None)
    if login_sessions is not None and not paused():
        login_sessions.attach(DATA / 'auth')
    import split
    global _READER
    _READER = split.start_reader(stop, sys.modules[__name__])
    return _READER


def perps_venue():
    """``PERPS_VENUE``: the hedge job's demo perps venue (``lab.trading.perps.venue_id``: okx or bybit), for the venue rows."""
    from lab.trading import perps as perps_mod
    return perps_mod.venue_id()


def switch_settings():
    """``settings.env`` in /api/desk: the jobs' switch values and defaults, via their helpers; no key, token or
    secret. The AI sleeves' switches (#3064) are read by the helpers their jobs use (``live_sleeves.ratings_trade_on``,
    ``desk_ideas.trading``)."""
    from lab.trading import live, live_sleeves, perps as perps_mod
    from lab.predmarkets import kalshi_perps
    from ops.jobs import desk_ideas
    env = os.environ.get
    return {
        'LAB_LIVE_EXECUTE': {'value': env('LAB_LIVE_EXECUTE') == '1', 'default': False},
        'KALSHI_DEMO_TRADING': {'value': env('KALSHI_DEMO_TRADING', '1') == '1', 'default': True},
        'OKX_PERPS_TRADE': {'value': perps_mod.trading_enabled('okx'), 'default': False},
        'BYBIT_PERPS_TRADE': {'value': perps_mod.trading_enabled('bybit'), 'default': False},
        'BYBIT_SPOT_TRADE': {'value': env('BYBIT_SPOT_TRADE') == '1', 'default': False},
        'CRYPTO_VENUE': {'value': live.CRYPTO_VENUE, 'default': 'alpaca'},
        'KALSHI_PERPS_TRADE': {'value': kalshi_perps.trading_enabled(), 'default': False},
        'KALSHI_PERPS_UNWIND': {'value': kalshi_perps.unwind_enabled(), 'default': True},
        'PERPS_VENUE': {'value': perps_mod.venue_id(), 'default': perps_mod.DEFAULT_VENUE},
        'PERPS_MIRROR': {'value': perps_mod.mirror_enabled(), 'default': True},
        'PERPS_BUDGET_USD': {'value': perps_mod.budget_setting(), 'default': perps_mod.BUDGET_DEFAULT},
        'PERPS_LEVERAGE': {'value': perps_mod.leverage_setting(), 'default': perps_mod.LEVERAGE_DEFAULT},
        'DAILY_LOSS_LIMIT_PCT': {'value': round(live.daily_loss_limit() * 100, 4), 'default': round(live.DAILY_LOSS_LIMIT * 100, 4)},
        'MAX_ORDER_NOTIONAL_USD': {'value': live.order_ceiling(), 'default': live.ORDER_CEILING_DEFAULT},
        'AI_IDEAS_TRADE': {'value': desk_ideas.trading(), 'default': False},
        'AI_RATINGS_TRADE': {'value': live_sleeves.ratings_trade_on(), 'default': False},
    }
