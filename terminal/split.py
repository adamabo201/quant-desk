"""The trader and the web service as two processes (#1795), off unless ``DESK_PROCESS`` says otherwise.

``DESK_PROCESS`` (unset: today's single process, where the scheduler's threads run inside the web service):

* ``trader``: the scheduler and its jobs, no HTTP server. A publisher thread copies every ``JOBS`` record that changed
  to ``<snapshot_dir>/<job>.pkl`` every ``EVERY`` seconds, and the module state the views read besides ``JOBS``
  (``extras``: every name in ``TRADER_STATE_READ_BY_WEB``, and the trader's own memory) to ``_extras.pkl``.
* ``web``: the HTTP server, no scheduler. A reader thread loads the files that changed back into ``JOBS`` and the
  extras back into the same module objects, so every view reads what it reads in one process.
* ``split``: ``supervise`` starts one of each and restarts the web process alone when it exits; when the trader exits
  it stops the web process and exits with the trader's code, so the container's restart policy restarts both, as with
  one process today. A restart of the web process (a bloated page, an OOM kill) then leaves the trader running. The
  supervisor counts those restarts in ``<snapshot_dir>/_supervisor.json``, which the web process reads for
  ``/api/system.resources.process`` (``process_view``).

The snapshot directory is container-local tmpfs (``/dev/shm``), never the FUSE volume: both processes run in one
container from one image, so pickle carries the records exactly (datetimes, tuples) and nothing outside the container
writes there. A record that does not pickle is skipped and noted once; its page shows the job as of its last copy.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import pickle
import signal
import subprocess
import sys
import tempfile
import threading
import time

EVERY = 2.0  # seconds between publisher and reader passes
EXTRAS = '_extras'  # the file holding the scheduler's module state besides JOBS (``extras``)
WEB_OOM_SCORE_ADJ = 800  # the kernel picks the web process first under memory pressure, never the trader
SUPERVISOR = '_supervisor.json'  # the supervisor's restart record (``supervise``), read by ``supervisor_state``
SUPERVISED = 'DESK_SUPERVISED'  # set to 1 in the supervisor's children, so each knows the deployment is ``split``
_NOTED: set = set()
RESTART_WAIT_MAX = 60.0  # seconds: the longest pause before a web restart in a crash loop (doubling from restart_wait)
HEALTHY_RUN = 300.0  # seconds: a web process that ran this long resets the backoff to restart_wait
# The module state only the trader's jobs fill and a view in the web process reads (#2185): ``extras`` copies each out,
# ``apply_extras`` puts it back in the same objects. A new trader-only read by a view joins this list and both functions;
# tests/test_split_process.py round-trips every name.
TRADER_STATE_READ_BY_WEB = (
    'scheduler.HISTORY', 'scheduler.MEMORY', 'scheduler.LOOP', 'scheduler._ALERTS_RUN.ok_at',
    'lab.marketdata.fills.STATS',  # #2148
    'lab.venues.stats',  # #2261: the venue read counts (its computed snapshot)
    'lab.data.loaders._FRED_LIVE_READ', 'lab.data.loaders._SNAPSHOT_FALLBACK',  # the FRED source rows on System
    'lab.marketdata._host_stats',  # the mainnet feeds' request and error counts (its computed ``host_stats``)
    'lab.desk.markets._STATE',  # the Markets boards the trader's ``markets`` job builds
)
TRADER_MEMORY: dict = {}  # the web process: the trader's resident set, as published (``process_view``)


def role() -> str:
    """``trader``, ``web``, ``split`` or ``''`` (one process, the default)."""
    value = os.environ.get('DESK_PROCESS', '').strip().lower()
    return value if value in ('trader', 'web', 'split') else ''


def mode() -> str:
    """The deployment: ``split`` (the supervisor and its two children), ``trader`` or ``web`` run alone, or ``single``
    (one process, ``DESK_PROCESS`` unset)."""
    return 'split' if os.environ.get(SUPERVISED) == '1' else role() or 'single'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def snapshot_dir() -> str:
    """``DESK_SNAPSHOT_DIR``, else ``/dev/shm/desk-jobs`` (else the temp folder where there is no ``/dev/shm``)."""
    base = '/dev/shm' if os.path.isdir('/dev/shm') else tempfile.gettempdir()
    return os.environ.get('DESK_SNAPSHOT_DIR') or os.path.join(base, 'desk-jobs')


def _note(what: str) -> None:
    if what not in _NOTED:
        _NOTED.add(what)
        print(f'split: {what}', flush=True)


def _write(folder: str, name: str, payload) -> bool:
    """Pickle ``payload`` to ``<folder>/<name>.pkl``: a temporary file beside it, renamed over it, so a reader sees
    the last whole file. False (noted once) when it does not pickle or cannot be written; never raises."""
    try:
        data = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as e:  # noqa: BLE001 - one record that does not pickle never stops the others
        _note(f'{name} not published ({type(e).__name__})')
        return False
    try:
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f'.{name}.', suffix='.tmp', dir=folder)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.replace(tmp, os.path.join(folder, f'{name}.pkl'))
        return True
    except Exception as e:  # noqa: BLE001
        _note(f'{name} not written ({type(e).__name__})')
        return False


def _write_supervisor(folder: str, record: dict) -> None:
    """``record`` as ``<folder>/_supervisor.json``, renamed over the last one so a reader sees a whole file. Never
    raises: a record that cannot be written is noted once and the web process reads it as unknown."""
    try:
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.supervisor.', suffix='.tmp', dir=folder)
        with os.fdopen(fd, 'w') as f:
            json.dump(record, f)
        os.replace(tmp, os.path.join(folder, SUPERVISOR))
    except Exception as e:  # noqa: BLE001 - the count is a reading, never a reason to stop supervising
        _note(f'supervisor record not written ({type(e).__name__})')


def supervisor_state(folder: str | None = None) -> dict:
    """The supervisor's record: ``restarts`` (web restarts since the supervisor started), ``last_exit_code``,
    ``last_restart_at``, ``started_at`` and ``next_wait_s`` (the pause before the next restart). A missing or unreadable record is ``restarts: None`` with ``error``, never
    a count of 0."""
    path = os.path.join(folder or snapshot_dir(), SUPERVISOR)
    keys = ('restarts', 'last_exit_code', 'last_restart_at', 'started_at', 'next_wait_s')
    try:
        with open(path) as f:
            record = json.load(f)
        if not isinstance(record, dict) or not isinstance(record.get('restarts'), int):
            raise ValueError('no restart count')
    except FileNotFoundError:
        return {**dict.fromkeys(keys), 'error': 'no supervisor record'}
    except Exception as e:  # noqa: BLE001 - a torn or foreign file reads as unknown
        return {**dict.fromkeys(keys), 'error': f'supervisor record unreadable ({type(e).__name__})'}
    return {**{k: record.get(k) for k in keys}, 'error': None}


def process_view() -> dict:
    """``/api/system.resources.process``: the deployment ``mode``, the process that ``answering`` this request, and
    in ``split`` mode the supervisor's restart record (``supervisor_state``) and the trader's memory as it last
    published it (``trader``: ``rss_mb``, ``peak_rss_mb``, ``as_of``; null before its first copy); outside split mode
    these are null with no error, since no supervisor runs. ``as_of``: when this was read."""
    current = mode()
    state = supervisor_state() if current == 'split' else {
        'restarts': None, 'last_exit_code': None, 'last_restart_at': None, 'started_at': None, 'next_wait_s': None,
        'error': None}
    trader = dict(TRADER_MEMORY) if current == 'split' and TRADER_MEMORY else None
    return {'mode': current, 'answering': role() or 'single', **state, 'trader': trader, 'as_of': _now()}


def _memory(scheduler) -> dict:
    """This process's resident set now and its peak, in MB, with the time read."""
    try:
        import resource
        peak = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == 'darwin' else 1024), 1)
    except ImportError:
        peak = None
    rss = scheduler.rss_mb()
    return {'rss_mb': round(rss, 1) if isinstance(rss, (int, float)) else None, 'peak_rss_mb': peak, 'as_of': _now()}


def _fingerprint(record: dict):
    """What changes whenever a job publishes: its times, counters, error and run marker (``value`` changes only with
    them, so it is not compared)."""
    return tuple(str(record.get(k)) for k in ('at', 'ok_at', 'runs', 'seconds', 'error', 'running', 'restored'))


def extras(scheduler) -> dict:
    """The trader's module state the web process's views read (``TRADER_STATE_READ_BY_WEB``): copies, taken now,
    and the trader's own memory (``TRADER_MEMORY``)."""
    from lab import marketdata  # here, not at the top: the supervisor needs none of lab
    from lab.venues import stats as venue_stats
    from lab.data import loaders as data
    from lab.desk import markets
    from lab.marketdata import fills
    return {'HISTORY': dict(scheduler.HISTORY), 'MEMORY': {k: dict(v) for k, v in scheduler.MEMORY.items()},
            'LOOP': dict(scheduler.LOOP), 'alerts_ok_at': scheduler._ALERTS_RUN.ok_at, 'FILL_STATS': dict(fills.STATS),
            'VENUE_STATS': venue_stats.export(), 'FRED_LIVE_READ': data.fred_live_reads(),
            'SNAPSHOT_FALLBACK': data.snapshot_fallbacks(), 'HOST_STATS': marketdata.host_stats(),
            'MARKETS': markets.export_state(), 'TRADER_MEMORY': _memory(scheduler)}


def apply_extras(scheduler, payload: dict) -> None:
    """Put a published ``extras`` back into the web process's module objects, in place (terminal/service.py imported
    ``HISTORY`` by name, so the dict itself must stay the same object)."""
    for name in ('HISTORY', 'LOOP'):
        target = getattr(scheduler, name)
        target.clear()
        target.update(payload.get(name) or {})
    for k, v in (payload.get('MEMORY') or {}).items():
        if k in scheduler.MEMORY:
            scheduler.MEMORY[k].update(v)
    scheduler._ALERTS_RUN.ok_at = payload.get('alerts_ok_at')
    if isinstance(payload.get('FILL_STATS'), dict):
        from lab.marketdata import fills
        fills.STATS.update(payload['FILL_STATS'])  # in place: terminal/service.py reads the module's dict
    if isinstance(payload.get('VENUE_STATS'), dict):
        from lab.venues import stats as venue_stats
        venue_stats.load(payload['VENUE_STATS'])
    from lab import marketdata
    from lab.data import loaders as data
    from lab.desk import markets
    for name, target in (('FRED_LIVE_READ', data._FRED_LIVE_READ), ('SNAPSHOT_FALLBACK', data._SNAPSHOT_FALLBACK)):
        if isinstance(payload.get(name), dict):
            target.clear()  # in place: lab.data.loaders's readers hold the module's dicts
            target.update(payload[name])
    if isinstance(payload.get('HOST_STATS'), dict):
        marketdata.load_host_stats(payload['HOST_STATS'])
    if isinstance(payload.get('MARKETS'), dict):
        markets.load_state(payload['MARKETS'])
    if isinstance(payload.get('TRADER_MEMORY'), dict):
        TRADER_MEMORY.clear()
        TRADER_MEMORY.update(payload['TRADER_MEMORY'])


def publish_once(jobs: dict, state: dict | None, seen: dict, folder: str | None = None) -> list[str]:
    """One publisher pass: write each record whose fingerprint moved since ``seen`` (updated in place), and ``state``
    (``extras``) when its pickle changed. Returns the names written."""
    folder = folder or snapshot_dir()
    written = []
    for name in list(jobs):
        record = dict(jobs[name])  # one coherent copy, as terminal/service.py job_snapshot takes
        mark = _fingerprint(record)
        if seen.get(name) != mark and _write(folder, name, record):
            seen[name] = mark
            written.append(name)
    if state is not None:
        try:
            mark = hash(pickle.dumps(state, protocol=pickle.HIGHEST_PROTOCOL))
        except Exception:  # noqa: BLE001 - _write notes it
            mark = None
        if (mark is None or seen.get(EXTRAS) != mark) and _write(folder, EXTRAS, state):
            seen[EXTRAS] = mark
            written.append(EXTRAS)
    return written


def load_once(jobs: dict, apply, seen: dict, folder: str | None = None) -> list[str]:
    """One reader pass: load each file whose modification time moved since ``seen`` into ``jobs`` (the record replaced
    whole, so a view never sees half of an update), and the extras through ``apply``. Returns the names loaded."""
    folder = folder or snapshot_dir()
    loaded = []
    try:
        entries = [e for e in os.scandir(folder) if e.name.endswith('.pkl')]
    except FileNotFoundError:
        return loaded
    for entry in entries:
        name = entry.name[:-4]
        try:
            mtime = entry.stat().st_mtime_ns
            if seen.get(name) == mtime:
                continue
            with open(entry.path, 'rb') as f:
                payload = pickle.load(f)
        except Exception as e:  # noqa: BLE001 - a file replaced mid-read is read whole on the next pass
            _note(f'{name} not loaded ({type(e).__name__})')
            continue
        if name == EXTRAS:
            apply(payload)
        elif name in jobs and isinstance(payload, dict):
            jobs[name] = payload
        else:
            continue
        seen[name] = mtime
        loaded.append(name)
    return loaded


def _loop(stop: threading.Event, step) -> None:
    seen: dict = {}
    while not stop.is_set():
        try:
            step(seen)
        except Exception as e:  # noqa: BLE001 - the next pass tries again
            _note(f'pass failed ({type(e).__name__})')
        stop.wait(EVERY)


def start_publisher(stop: threading.Event, scheduler) -> threading.Thread:
    """``DESK_PROCESS=trader``: copy the scheduler's records out until ``stop``."""
    t = threading.Thread(target=_loop, name='split-publisher', daemon=True,
                         args=(stop, lambda seen: publish_once(scheduler.JOBS, extras(scheduler), seen)))
    t.start()
    return t


def start_reader(stop: threading.Event, scheduler) -> threading.Thread:
    """``DESK_PROCESS=web``: load the trader's records in until ``stop``."""
    t = threading.Thread(target=_loop, name='split-reader', daemon=True,
                         args=(stop, lambda seen: load_once(scheduler.JOBS, lambda p: apply_extras(scheduler, p), seen)))
    t.start()
    return t


def _child(which: str, argv: list[str]) -> subprocess.Popen:
    env = {**os.environ, 'DESK_PROCESS': which, SUPERVISED: '1'}
    proc = subprocess.Popen(argv, env=env)
    if which == 'web':
        try:
            with open(f'/proc/{proc.pid}/oom_score_adj', 'w') as f:
                f.write(str(WEB_OOM_SCORE_ADJ))
        except OSError:
            _note('web oom_score_adj not set')
    print(f'split: {which} started (pid {proc.pid})', flush=True)
    return proc


def supervise(argv: list[str] | None = None, poll: float = 1.0, restart_wait: float = 2.0) -> int:
    """``DESK_PROCESS=split``: run the trader and the web process from the same command line. Restarts the web process
    alone when it exits, after ``restart_wait`` doubling to ``RESTART_WAIT_MAX`` while it keeps exiting within
    ``HEALTHY_RUN`` (a crash loop); stops the web process and returns the trader's exit code when the
    trader exits. SIGTERM or SIGINT stops both (the trader gets its own SIGTERM, so it finishes its pass)."""
    argv = argv or [sys.executable, os.path.abspath(sys.argv[0])]
    stopping = threading.Event()
    folder = snapshot_dir()
    record = {'restarts': 0, 'last_exit_code': None, 'last_restart_at': None, 'started_at': _now(),
              'next_wait_s': restart_wait}
    _write_supervisor(folder, record)
    wait = restart_wait

    def _stop(_signum, _frame):
        stopping.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _stop)
        except ValueError:  # not the main thread (tests)
            pass
    trader = _child('trader', argv)
    web, web_started = _child('web', argv), time.monotonic()
    try:
        while not stopping.is_set():
            code = trader.poll()
            if code is not None:
                print(f'split: trader exited ({code}); stopping the web process', flush=True)
                return code
            web_code = web.poll()
            if web_code is not None:
                if time.monotonic() - web_started >= HEALTHY_RUN:
                    wait = restart_wait  # it ran a healthy while: not a crash loop
                print(f'split: web exited ({web_code}); restarting it in {wait:g} s, the trader keeps running', flush=True)
                time.sleep(wait)
                web, web_started = _child('web', argv), time.monotonic()
                wait = min(wait * 2, RESTART_WAIT_MAX)
                record = {**record, 'restarts': record['restarts'] + 1, 'last_exit_code': web_code,
                          'last_restart_at': _now(), 'next_wait_s': wait}
                _write_supervisor(folder, record)
            stopping.wait(poll)
        return 0
    finally:
        for proc in (web, trader):
            if proc.poll() is None:
                proc.terminate()
        for proc in (web, trader):
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
