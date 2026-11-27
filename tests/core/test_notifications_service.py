"""#490 step 2: lab/core/notifications.py (notify-1) wired into the service.

The scheduler's ``notifications`` job (terminal/scheduler.py) refreshes the store every minute on its own thread, and
``GET /api/notifications`` (terminal/service.py) serves ``notifications.query`` behind the dashboard login. These tests
run the real job and a real HTTP server on loopback over a live dir written by the library's own fixture writers
(tests/core/test_notifications.py ``Desk``). They pin: the route's gate per credential (no challenge, no analyst or read
token); the contract's shape and cursor paging over HTTP; 400 with the library's code for a bad cursor or category, and
503 ``unavailable`` with nothing else for any other failure; ``Cache-Control: no-store``; that the job is bounded, runs
one refresh at a time, records its outcome in JOBS and never holds up or breaks another job; that its record has one
publisher (#536's ``Background``: ``Publication`` forces the three interleavings of Astra's RISK BLOCK at fa2ab8c and
the loop's TypeError, and checks JOBS, /api/system and the job's incidents); that on staging it writes only staging's own events; its /api/system row; that the scheduler is the store's only
writer; and that no raw id or token reaches a response. Test-only credentials.
"""
import base64
import http.client
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py

from lab.core import activity, notifications as n  # noqa: E402
from tests.core.test_notifications import RAW, T0, Desk, needles  # noqa: E402  the library's fixture writers and raw ids
from tests.test_scheduler_split import lab_calls, lab_refs  # noqa: E402  name resolution, aliases included
from tests import fsguard  # noqa: E402

# Every lab module that keeps LAB_LIVE_DIR from its import, imported now: Env patches LAB_LIVE_DIR around every test, and
# the job and the service would import them inside that patch.
fsguard.pin_live_paths()

PASSWORD = 'fixture-password-with-32-characters'
BASIC = 'Basic ' + base64.b64encode(('desk:' + PASSWORD).encode()).decode()
WRONG = 'Basic ' + base64.b64encode(b'desk:wrong-password-with-32-characters!').decode()
ANALYST = 'fixture-analyst-token-with-32-characters!'
READ = 'fixture-read-token-with-at-least-32-chars'
VIEWER = 'fixture-codex-viewer-password-with-32-chars'
ROUTE = '/api/notifications'
ROW = 'In-app notifications (order and system events, notify-1)'
TOP = {'contract', 'generated_at', 'items', 'next_cursor', 'sources', 'coverage'}
REAL_REFRESH = n.refresh  # the library's own refresh, for the incident checks while the job's refresh is scripted


def fixtures(desk: Desk) -> None:
    """A few days of desk records with raw ids in them: session submissions, a fill (its order sent by the bot), a
    rejected and an uncertain order, a Kalshi demo entry, a perps fill and the service's start."""
    desk.activity(T0, 'system', 'Bot started (source abc1234)')
    for i in range(6):
        desk.activity(T0 + timedelta(minutes=i), 'trade', f'open session: submitted 1 order: buy {i + 1} SPY',
                      venue='alpaca', symbols=['SPY'], run='lab-2026-09-28-open-SPY-7f3a')
    desk.split('lab-2026-09-28-open-MSFT-1a2b', 'MSFT', 'buy', qty=3)
    desk.ledger_fill('8f14e45f-ceea-467a-9a31-3c1d6e0b5a77', 'alpaca', 'MSFT', 'buy', 3, 412.35, T0 + timedelta(minutes=7),
                     'broker-lab-2026-09-28-open-MSFT-1a2b')
    desk.split('lab-2026-09-28-open-QQQ-3c4d', 'QQQ', 'buy', qty=2, error=RuntimeError(
        'HTTP Error 403: forbidden for account PA3XYZ12345 api_key=hunter2hunter2'))
    desk.split('lab-2026-09-28-open-IWM-5e6f', 'IWM', 'sell', qty=1, error=TimeoutError('timed out'))
    desk.demo_order(signal_id='s1', order_id='kalshi-order-778899001122', reason='order: timed out')
    desk.perps_fill(fill_id='pf-deadbeefdeadbeefdeadbeef', order_id='okx-order-12345678901234', client_id='labp1')


def fresh_runner():
    """A new publisher for the notifications job, as the scheduler builds it (terminal/scheduler.py ``_NOTIFY``)."""
    return scheduler.Background('notifications', still_running=scheduler._NOTIFY.still_running)


class Env(unittest.TestCase):
    """A live dir with the fixtures, pointed at by LAB_LIVE_DIR; the job's state and the runner's throttle restored."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.desk = Desk(Path(tmp.name))
        n._FILE_CACHE.clear()
        self.env = {'LAB_LIVE_DIR': str(self.desk.live), 'STAGING': '', 'STAGING_PUBLIC': '', 'DESK_ENV': ''}
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, self.env))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        for job in scheduler.JOBS.values():
            stack.enter_context(patch.dict(job))
        scheduler.JOBS['notifications'].update(value=None, at=None, error=None, seconds=None, runs=0, running=None)
        stack.enter_context(patch.object(scheduler, '_NOTIFY', fresh_runner()))
        self.logged = []
        stack.enter_context(patch('lab.core.activity.log', side_effect=lambda *a, **k: self.logged.append(a)))

    def run_job(self):
        scheduler.run_job('notifications', scheduler.notifications_job)
        return scheduler.JOBS['notifications']


class JobTests(Env):
    def test_the_job_refreshes_the_store_and_records_its_outcome(self):
        fixtures(self.desk)
        state = self.run_job()
        self.assertIsNone(state['error'])
        self.assertEqual((state['runs'], state['value']['added'] > 5), (1, True))
        self.assertEqual(state['value']['sources']['activity'], 'ok')
        types = {e['type'] for e in n.query(limit=200)['items']}
        self.assertLessEqual({'service_started', 'order_submitted', 'fill', 'order_rejected', 'order_uncertain'}, types)
        self.assertEqual({e['service_env'] for e in n.query(limit=200)['items']}, {'production'})
        self.assertTrue((self.desk.live / 'notifications' / 'events.jsonl').is_file())
        self.assertEqual(self.run_job()['value']['added'], 0)  # a re-run adds nothing

    def test_the_refresh_gets_a_copy_of_every_jobs_state(self):
        seen = {}
        scheduler.JOBS['ledger'].update(at='2026-09-28T14:00:00+00:00', error='HTTPError: 500')
        with patch.object(n, 'refresh', side_effect=lambda jobs: seen.update(jobs=jobs) or {'added': 0}):
            self.run_job()
        self.assertEqual(set(seen['jobs']), set(scheduler.JOBS))
        self.assertEqual(seen['jobs']['ledger']['error'], 'HTTPError: 500')
        self.assertIsNot(seen['jobs']['ledger'], scheduler.JOBS['ledger'])  # a copy: later updates cannot tear the read

    def test_a_failing_refresh_is_contained_and_recorded(self):
        with patch.object(n, 'refresh', side_effect=OSError('No space left on device')), \
                patch.object(scheduler.traceback, 'print_exception') as printed:
            state = self.run_job()  # run_job itself never raises
        self.assertIsInstance(printed.call_args.args[0], OSError)  # the refresh's own traceback, once, throttled
        self.assertEqual(printed.call_count, 1)
        self.assertEqual((state['error'], state['runs']), ('OSError: No space left on device', 1))
        self.assertEqual(self.logged, [('error', 'notifications failed: OSError: No space left on device')])
        with patch.object(n, 'refresh', return_value={'added': 0}):
            self.assertIsNone(self.run_job()['error'])  # the next call refreshes again and recovers

    def test_a_slow_refresh_is_bounded_runs_once_and_holds_up_no_other_job(self):
        release, calls = threading.Event(), []

        def slow(jobs):
            calls.append(1)
            release.wait(10)
            return {'added': 2}

        self.addCleanup(release.set)
        with patch.object(n, 'refresh', side_effect=slow), patch.object(scheduler, 'NOTIFY_WAIT', 0.2):
            started = time.monotonic()
            state = self.run_job()
            self.assertLess(time.monotonic() - started, 8.0)  # a hang is the 10 s wait; slack for a loaded runner
            self.assertEqual((bool(state['running']), state['error'], state['value'], state['at']), (True, None, None, None))
            state = self.run_job()  # still running: a failure, and no second refresh
            self.assertTrue(state['error'].startswith('StillRunning: the notifications refresh started '), state['error'])
            self.assertEqual(len(calls), 1)
            release.set()
            scheduler._NOTIFY.thread.join(5)
        state = scheduler.JOBS['notifications']
        self.assertEqual((state['error'], state['value'], state['running']), (None, {'added': 2}, None))  # published late

    def test_the_loop_runs_every_other_job_whatever_the_refresh_does(self):
        """One scheduler pass with every other job stubbed: a refresh that raises, then one that hangs, costs the pass
        at most NOTIFY_WAIT and never an exception, and every job still runs in its order."""
        release = threading.Event()
        self.addCleanup(release.set)

        class OnePass:
            def is_set(self):
                return self.done

            def wait(self, _):
                self.done = True

            done = False

        order = list(scheduler.JOB_FNS)
        others = [name for name in order if name != 'notifications']
        # after the jobs whose state or files it reads, so it sees what this pass left
        self.assertGreater(order.index('notifications'), max(map(order.index, ('trader', 'account', 'hedge', 'ledger',
                                                                                 'kalshi', 'venue_accounts', 'vetoes'))))
        for refresh, recorded in ((lambda jobs: 1 / 0, lambda job: job['error'].startswith('ZeroDivisionError')),
                                  # a run in flight keeps the last error: never a false recovery (#536)
                                  (lambda jobs: release.wait(10),
                                   lambda job: bool(job['running']) and job['error'].startswith('ZeroDivisionError'))):
            ran = []
            stubs = {name: (lambda name=name: ran.append(name) or {}) for name in others}
            with patch.dict(scheduler.JOB_FNS, stubs), patch.object(n, 'refresh', side_effect=refresh), \
                    patch.object(scheduler, 'NOTIFY_WAIT', 0.2), patch.object(scheduler.traceback, 'print_exception'):
                started = time.monotonic()
                scheduler.scheduler(OnePass())  # never raises
                self.assertLess(time.monotonic() - started, 8.0)  # a hang is the 10 s wait; slack for a loaded runner
            self.assertEqual(ran, others)
            self.assertTrue(recorded(scheduler.JOBS['notifications']), scheduler.JOBS['notifications'])
        release.set()
        scheduler._NOTIFY.thread.join(5)

    def test_staging_writes_only_staging_events(self):
        """Not disabled on staging: notify-1 has ``service_env: staging``; the job reads staging's own files and jobs."""
        fixtures(self.desk)
        before = sorted(p.name for p in self.desk.live.iterdir())
        with patch.dict(os.environ, {'STAGING': '1'}):
            state = self.run_job()
        self.assertIsNone(state['error'])
        self.assertEqual(sorted(p.name for p in self.desk.live.iterdir()), sorted(before + ['notifications']))
        items = n.query(limit=200)['items']
        self.assertGreater(len(items), 5)
        self.assertEqual({e['service_env'] for e in items}, {'staging'})
        stored = ''.join(p.read_text() for p in (self.desk.live / 'notifications').iterdir() if p.name != 'salt')
        self.assertNotIn('PRODONLY', stored)

    def test_the_system_sources_row(self):
        def row():
            [r] = [r for r in service.sources() if r['name'] == ROW]
            return r

        self.assertEqual((row()['status'], row()['cadence']), ('missing', 'every 1 min'))
        with patch.object(n, 'refresh', return_value={'added': 0}):
            self.run_job()
        self.assertEqual((row()['status'], row()['error'], row()['runs']), ('fresh', None, 1))
        with patch.object(n, 'refresh', side_effect=OSError('disk')), patch.object(scheduler.traceback, 'print_exception'):
            self.run_job()
        self.assertEqual((row()['status'], row()['error']), ('error', 'OSError: disk'))

    def test_the_scheduler_is_the_stores_only_writer(self):
        """#515 N8: the library's lock holds within one process, so one process writes. service.py only queries;
        nothing else in the service, the lab or ops calls ``refresh``."""
        service_src = ''.join(p.read_text() for p in [ROOT / 'terminal' / 'service.py',  # with its parts (#2491)
                                                      *sorted((ROOT / 'terminal').glob('view_*.py'))])
        scheduler_src = (ROOT / 'terminal' / 'scheduler.py').read_text()
        self.assertIn('core.notifications.query', lab_calls(service_src))
        self.assertNotIn('core.notifications.refresh', lab_refs(service_src))
        self.assertIn('core.notifications.refresh', lab_calls(scheduler_src))
        callers = sorted(str(p.relative_to(ROOT)) for d in ('terminal', 'lab', 'ops') for p in (ROOT / d).rglob('*.py')
                         if not p.name.startswith('test_') and p.name != 'notifications.py'
                         and re.search(r'\bnotifications\.refresh\b|from lab\.core\.notifications import', p.read_text()))
        self.assertEqual(callers, ['terminal/scheduler.py'])


FAIL_TEXT = 'OSError: [Errno 28] No space left on device'
TIMEOUT = 10  # a safety bound on every Event wait; no interleaving depends on it


class Clock:
    """``scheduler.now_iso``: one second per call from ``ago`` seconds before now, from any thread (#536's clock)."""

    def __init__(self, ago=100):
        self.t, self.lock = datetime.now(timezone.utc) - timedelta(seconds=ago), threading.Lock()

    def __call__(self):
        with self.lock:
            self.t += timedelta(seconds=1)
            return self.t.isoformat(timespec='seconds')


class Gate:
    """One scripted refresh: it blocks until ``go`` is set, then returns ``outcome`` or, for 'fail', raises."""

    def __init__(self, outcome):
        self.outcome, self.go, self.started, self.thread = outcome, threading.Event(), threading.Event(), None

    def finish(self):
        """Open the gate and wait until the refresh's thread has ended (its outcome is then published)."""
        self.go.set()
        assert self.started.wait(TIMEOUT), 'the refresh never started'
        self.thread.join(TIMEOUT)
        assert not self.thread.is_alive(), 'the refresh did not end'


class Publication(unittest.TestCase):
    """Astra's RISK BLOCK at fa2ab8c: the notifications job's refresh and the scheduler's pass wrote the job's record
    with no shared lock, so a finished outcome could be overwritten by an older decision. Every interleaving is forced
    with Events and hooks (#536's pattern), never a sleep: a refresh blocks on its Gate until the test finishes it
    inside the window under test, after the job's pass returned and before ``run_job`` publishes (gaps 1 and 2), or
    after the pass decided StillRunning and before ``run_job`` reports it (gap 3). Each test asserts ``JOBS``,
    /api/system (``service.sources()``) and, where it applies, the activity log and the job's incidents in the real
    ``lab.core.notifications.refresh`` over the published record. All of them fail at fa2ab8c."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.live, self.store, self.gates, self.clock = base / 'live', base / 'store', [], Clock()
        self.live.mkdir()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(scheduler, 'now_iso', lambda: self.clock()))
        stack.enter_context(patch.object(activity, 'LOG', base / 'activity.jsonl'))
        stack.enter_context(patch.dict(scheduler.JOBS['notifications'], value=None, at=None, error=None, seconds=None,
                                       runs=0, running=None))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(patch.object(scheduler, '_NOTIFY', fresh_runner()))
        stack.enter_context(patch.object(n, 'refresh', side_effect=self.work))
        stack.enter_context(redirect_stderr(io.StringIO()))  # the failures' tracebacks
        stack.enter_context(redirect_stdout(io.StringIO()))
        self.addCleanup(self.release_all)

    def release_all(self):
        for gate in self.gates:
            gate.go.set()
            if gate.thread not in (None, threading.current_thread()):
                gate.thread.join(TIMEOUT)

    def work(self, jobs):
        gate = next(g for g in self.gates if not g.started.is_set())
        gate.thread = threading.current_thread()
        gate.started.set()
        assert gate.go.wait(TIMEOUT), 'the gate was never opened'
        if gate.outcome == 'fail':
            raise OSError(28, 'No space left on device')
        return dict(gate.outcome)

    def script(self, outcome, open_=False):
        gate = Gate(outcome)
        if open_:
            gate.go.set()
        self.gates.append(gate)
        return gate

    def run_pass(self, wait=0.01, after=None):
        """One real ``run_job`` pass of the job; ``after`` runs after the job's pass returned (or raised), before
        run_job publishes or reports. ``wait``: the scheduler's bounded wait (a closed gate outlives it)."""
        def fn():
            try:
                return scheduler.notifications_job()
            finally:
                if after:
                    after()
        with patch.object(scheduler, 'NOTIFY_WAIT', wait):
            scheduler.run_job('notifications', fn)

    def succeed(self, v):
        self.script({'v': v}, open_=True)
        self.run_pass(wait=TIMEOUT)

    def fail_now(self):
        self.script('fail', open_=True)
        self.run_pass(wait=TIMEOUT)

    def record(self):
        return scheduler.JOBS['notifications']

    def value(self):
        return (self.record()['value'] or {}).get('v')

    def status(self):
        return next(r for r in service.sources() if r['name'] == ROW)['status']

    def activity(self):
        return [json.loads(x)['message'] for x in activity.LOG.read_text().splitlines()] if activity.LOG.exists() else []

    def incidents(self):
        """The real lab.core.notifications.refresh on the published record (what the next pass's refresh observes): the
        job's incident log."""
        REAL_REFRESH({'notifications': dict(self.record())}, live_dir=self.live, store_dir=self.store,
                     now=datetime.now(timezone.utc) + timedelta(minutes=1), service_env='dev')
        state = n.Store(self.store).load_state() or {}
        return [x['action'] for x in state.get('incident_log') or [] if x.get('key') == 'job:notifications']

    def job_events(self):
        return [e['type'] for e in reversed(n.query(limit=200, store_dir=self.store)['items'])
                if e['type'] in ('job_failing', 'job_recovered')]

    # -- gap 1: a late failure

    def test_gap1_a_failure_between_the_pass_and_its_publication_is_published(self):
        self.succeed('r1')
        gate = self.script('fail')
        self.run_pass(after=gate.finish)  # the refresh fails after the pass decided, before run_job publishes
        self.assertEqual((self.record()['error'], self.value(), self.status()), (FAIL_TEXT, 'r1', 'error'))
        self.assertIsNone(self.record().get('running'))
        self.assertIn(f'notifications failed: {FAIL_TEXT}', self.activity())

    def test_gap1_a_failure_after_the_wait_is_published_when_it_ends_and_logged(self):
        # QA531-S1 too: the late failure gets its activity line, and a later pass never flips the row back to fresh
        self.succeed('r1')
        gate = self.script('fail')
        self.run_pass()  # the refresh outlives the scheduler's wait
        self.assertEqual((self.record()['error'], self.value(), self.status()), (None, 'r1', 'running'))
        gate.finish()
        self.assertEqual((self.record()['error'], self.value(), self.status()), (FAIL_TEXT, 'r1', 'error'))
        self.assertEqual(self.activity(), [f'notifications failed: {FAIL_TEXT}'])
        gate = self.script({'v': 'r3'})
        self.run_pass()
        self.assertEqual((self.record()['error'], self.status()), (FAIL_TEXT, 'error'))  # kept while r3 is in flight
        gate.finish()
        self.assertEqual((self.value(), self.record()['error'], self.status()), ('r3', None, 'fresh'))

    # -- gap 2: a late success

    def test_gap2_a_success_between_the_pass_and_its_publication_is_kept(self):
        self.succeed('r1')
        gate = self.script({'v': 'r2'})
        self.run_pass(after=gate.finish)
        self.assertEqual((self.value(), self.record()['error'], self.record().get('running'), self.status()),
                         ('r2', None, None, 'fresh'))

    # -- gap 3: a stale StillRunning never replaces a finished outcome

    def test_gap3_a_success_between_the_still_running_check_and_its_publication_is_kept(self):
        self.succeed('r1')
        gate = self.script({'v': 'r2'})
        self.run_pass()  # r2 in flight
        self.run_pass(after=gate.finish)  # StillRunning decided while r2 ran; r2 succeeds before run_job reports
        self.assertEqual((self.value(), self.record()['error'], self.record().get('running'), self.status()),
                         ('r2', None, None, 'fresh'))
        self.assertEqual((sum(g.started.is_set() for g in self.gates), self.record()['runs']), (2, 3))  # no second run
        self.assertTrue(any(m.startswith('notifications failed: StillRunning: the notifications refresh started ')
                            for m in self.activity()))  # the pass itself is reported as it was decided

    def test_gap3_a_failure_in_that_window_shows_its_own_class(self):
        gate = self.script('fail')
        self.run_pass()
        self.run_pass(after=gate.finish)
        self.assertEqual((self.record()['error'], self.status()), (FAIL_TEXT, 'error'))

    # -- the incidents the next refresh observes

    def test_a_failure_in_gap1_never_resolves_an_open_incident(self):
        self.fail_now()
        self.assertEqual(self.incidents(), [])  # one failed observation: pending
        self.fail_now()
        self.assertEqual(self.incidents(), ['open'])  # two: notified
        gate = self.script('fail')
        self.run_pass(after=gate.finish)  # the third failure lands in gap 1
        self.assertEqual(self.incidents(), ['open'])  # no false recovery
        self.assertEqual(self.job_events(), ['job_failing'])

    def test_a_refresh_in_flight_never_closes_a_pending_incident_as_a_blip(self):
        self.fail_now()
        self.assertEqual(self.incidents(), [])
        gate = self.script('fail')
        self.run_pass()  # in flight: the record keeps the failure and its time
        self.assertEqual(self.status(), 'error')
        self.assertEqual(self.incidents(), [])  # nothing closed
        gate.finish()  # a second failure, published when it ends
        self.assertEqual(self.incidents(), ['open'])

    def test_every_refresh_succeeding_never_opens_a_job_failing_incident(self):
        for v in ('r1', 'r2'):  # gap 3 twice: a stale StillRunning must not count as a failed observation
            gate = self.script({'v': v})
            self.run_pass()
            self.run_pass(after=gate.finish)
            self.assertEqual(self.incidents(), [])
        self.assertEqual((self.job_events(), self.value(), self.status()), ([], 'r2', 'fresh'))

    # -- /api/system

    def test_the_row_reads_running_stale_or_error_never_fresh_while_a_refresh_is_in_flight(self):
        self.succeed('r1')
        gate = self.script({'v': 'r2'})
        self.run_pass()
        self.assertEqual(self.status(), 'running')  # a recent result and a refresh in flight
        gate.finish()
        self.assertEqual(self.status(), 'fresh')
        self.clock.t = datetime.now(timezone.utc) - timedelta(seconds=3 * scheduler.CADENCE['notifications'] + 120)
        self.succeed('r3')  # a result older than three cadences by the time the next refresh hangs
        self.clock.t = datetime.now(timezone.utc) - timedelta(seconds=30)
        gate = self.script({'v': 'r4'})
        self.run_pass()
        self.assertEqual((self.status(), self.value()), ('stale', 'r3'))
        self.run_pass()  # the next pass finds it still running
        self.assertEqual(self.status(), 'error')
        gate.finish()
        self.assertEqual((self.status(), self.value()), ('fresh', 'r4'))

    # -- the scheduler loop

    def test_the_loop_survives_still_running_while_the_refresh_publishes_in_between(self):
        """fa2ab8c's run_job re-read the job's error after publishing StillRunning; a refresh that published error None
        in between made ``re.sub(None)`` raise TypeError out of run_job, and the scheduler thread died
        (bgaudit_531_runjob_crash_probe). The refresh publishes in that window here; the next job still runs."""
        loop, fired, sentinel = threading.current_thread(), [], []
        gate = self.script({'v': 'r1'})

        class Racing(dict):
            def update(self, *a, **k):
                super().update(*a, **k)
                lock = getattr(scheduler._NOTIFY, 'lock', None)  # the pass's own StillRunning publication holds it
                if (not fired and threading.current_thread() is loop and str(self.get('error')).startswith('StillRunning')
                        and not (lock is not None and lock.locked())):
                    fired.append(1)
                    gate.finish()  # run_job is handling StillRunning: the refresh ends and publishes now

        class TwoPasses:
            passes = 0

            def is_set(self):
                return self.passes >= 2

            def wait(self, _):
                self.passes += 1

        jobs = {'notifications': scheduler.notifications_job, 'sentinel': lambda: sentinel.append(1) or len(sentinel)}
        with patch.dict(scheduler.JOBS, {'notifications': Racing(scheduler.JOBS['notifications']),
                                         'sentinel': {'value': None, 'at': None, 'error': None, 'seconds': None, 'runs': 0}}), \
                patch.dict(scheduler.CADENCE, {'notifications': 0, 'sentinel': 0}), patch.object(scheduler, 'JOB_FNS', jobs), \
                patch.object(scheduler, 'NOTIFY_WAIT', 0.01):
            scheduler.scheduler(TwoPasses())  # never raises
            record = dict(scheduler.JOBS['notifications'])
        self.assertEqual((fired, len(sentinel)), ([1], 2))  # the race happened, and the next job ran in both passes
        self.assertEqual((record['value'], record['error'], record.get('running')), ({'v': 'r1'}, None, None))
        self.assertTrue(any(m.startswith('notifications failed: StillRunning: ') for m in self.activity()))


class EndpointTests(Env):
    """A real server on loopback over the job's store: the gate, the contract, paging and the error mapping."""

    def setUp(self):
        super().setUp()
        fixtures(self.desk)
        self.assertIsNone(self.run_job()['error'])
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        env = {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'DESK_ANALYST_TOKEN': ANALYST, 'DESK_READ_TOKEN': READ,
               'DESK_AUTH_ORIGIN': self.origin, 'DESK_AUTH_LEGACY_BASIC': '1', 'DESK_CODEX_PASSWORD_HASH': '',
               'DESK_CLAUDE_PASSWORD_HASH': '', 'DESK_OWNER_TOKEN': ''}
        stack = ExitStack()
        self.addCleanup(stack.close)
        for p in (patch.dict(os.environ, env), patch.object(service, 'DEV', False),
                  # the loopback origin is test-only (terminal/auth.py); production requires HTTPS
                  patch.object(service, 'AUTH', service.auth.AuthManager(allow_loopback_http=True)),
                  patch.object(service, 'LIFECYCLE', None)):
            stack.enter_context(p)
        thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join()))

    def call(self, path, headers=None, method='GET', body=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, r.msg, r.read()
        finally:
            conn.close()

    def get(self, query='', headers=None):
        status, head, body = self.call(ROUTE + (f'?{query}' if query else ''), {'Authorization': BASIC} if headers is None else headers)
        self.assertEqual(head['Cache-Control'], 'no-store', (query, status))
        self.assertEqual(head['Content-Type'], 'application/json')
        self.assertIsNone(head['WWW-Authenticate'])
        return status, json.loads(body)

    def login(self, name='desk', password=PASSWORD):
        body = json.dumps({'username': name, 'password': password}).encode()
        status, head, _ = self.call('/auth/login', {'Origin': self.origin, 'X-Desk-Login': '1',
                                                    'Content-Type': 'application/json'}, 'POST', body)
        self.assertEqual(status, 200)
        return head['Set-Cookie'].split(';', 1)[0]

    def pages(self, limit, category='all'):
        out, cursor = [], None
        while True:
            status, body = self.get(f'limit={limit}&category={category}' + (f'&cursor={quote(cursor)}' if cursor else ''))
            self.assertEqual(status, 200)
            self.assertLessEqual(len(body['items']), limit)
            out.append(body['items'])
            cursor = body['next_cursor']
            if cursor is None:
                return out

    def test_the_gate_per_credential(self):
        with patch.dict(os.environ, {'DESK_CODEX_PASSWORD_HASH': service.auth.password_hash(VIEWER, b'0123456789abcdef')}):
            owner, viewer = self.login(), self.login('codex', VIEWER)
            cases = {'none': ({}, 401, 'authentication_required'),
                     'wrong Basic': ({'Authorization': WRONG}, 401, 'authentication_required'),
                     'owner Basic': ({'Authorization': BASIC}, 200, None),
                     'owner session': ({'Cookie': owner}, 200, None),
                     'viewer session': ({'Cookie': viewer}, 200, None),
                     'analyst token': ({'Authorization': 'Bearer ' + ANALYST}, 401, 'dashboard_auth_required'),
                     'read token': ({'Authorization': 'Bearer ' + READ}, 401, 'authentication_required'),
                     'session and analyst token': ({'Cookie': owner, 'Authorization': 'Bearer ' + ANALYST}, 401,
                                                   'dashboard_auth_required')}
            for label, (headers, code, error) in cases.items():
                for query in ('', 'limit=50&category=all'):
                    status, head, raw = self.call(ROUTE + (f'?{query}' if query else ''), headers)
                    body = json.loads(raw)
                    self.assertEqual(status, code, label)
                    self.assertIsNone(head['WWW-Authenticate'], label)  # never a browser prompt (#510)
                    self.assertIsNone(head['Location'], label)
                    self.assertEqual(head['Cache-Control'], 'no-store', label)
                    if error:
                        self.assertEqual(body, {'error': error}, label)
                    else:
                        self.assertEqual(body['contract'], 'notify-1', label)
                    text = raw.decode() + str(head)
                    for secret in (PASSWORD, ANALYST, READ, VIEWER, owner.split('=', 1)[1], viewer.split('=', 1)[1]):
                        self.assertNotIn(secret, text, label)

    def test_public_staging_is_open(self):
        with patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '1'}):
            self.assertEqual(self.get(headers={})[0], 200)

    def test_the_contract_shape(self):
        with patch.object(n, 'refresh', side_effect=AssertionError('a read never refreshes')):
            status, body = self.get()
        self.assertEqual(status, 200)
        self.assertEqual(set(body), TOP)
        self.assertEqual(body['contract'], 'notify-1')
        self.assertEqual([s['id'] for s in body['sources']], list(n.SOURCES))
        self.assertEqual(set(body['coverage']), {'since', 'truncated'})
        self.assertGreater(len(body['items']), 5)
        self.assertLessEqual(len(body['items']), 50)  # the default limit
        keys = [(e['observed_at'], e['id']) for e in body['items']]
        self.assertEqual(keys, sorted(keys, reverse=True))
        for e in body['items']:
            self.assertEqual(tuple(e), n.EVENT_FIELDS)
            self.assertEqual(e['service_env'], 'production')
        fill = next(e for e in body['items'] if e['type'] == 'fill' and e['venue'] == 'alpaca')
        self.assertEqual((fill['symbol'], fill['qty'], fill['side'], fill['account_key']), ('MSFT', '3', 'buy', 'alpaca:strategy'))
        self.assertIn('@ 412.35', fill['message'])  # the execution price its source records

    def test_cursor_paging(self):
        status, everything = self.get('limit=200')
        ids = [e['id'] for e in everything['items']]
        self.assertIsNone(everything['next_cursor'])
        pages = self.pages(2)
        self.assertGreater(len(pages), 3)
        self.assertEqual([e['id'] for p in pages for e in p], ids, 'no gap, no repeat, same order')
        orders = [e for p in self.pages(3, 'orders') for e in p]
        self.assertEqual([e['id'] for e in orders], [e['id'] for e in everything['items'] if e['category'] == 'orders'])
        self.assertEqual({e['category'] for p in self.pages(1, 'system') for e in p}, {'system'})
        # The limit is clamped by the library (1..200), never an error.
        for limit, want in (('0', 1), ('500', min(200, len(ids))), ('x', min(50, len(ids)))):
            self.assertEqual(len(self.get(f'limit={limit}')[1]['items']), want, limit)

    def test_bad_requests_are_a_400_with_their_code(self):
        cursor = self.get('limit=1')[1]['next_cursor']
        self.assertTrue(cursor)
        for query, code in (('cursor=garbage', 'bad_cursor'), ('cursor=n1.bm90IGpzb24', 'bad_cursor'),
                            ('cursor=n1.' + 'A' * 600, 'bad_cursor'), ('category=fills', 'bad_category'),
                            ('category=orders&cursor=nope', 'bad_cursor'),
                            ('verbose=1', 'bad_query'), ('limit=1&limit=2', 'bad_query'), (f'cursor={cursor}&cursor={cursor}', 'bad_query'),
                            ('limit=1&category=all&cursor=' + cursor + '&x=1', 'bad_query'), ('cursor=' + 'A' * 1100, 'bad_query')):
            self.assertEqual(self.get(query), (400, {'error': code}), query)
        self.assertEqual(self.get(f'cursor={cursor}')[0], 200)

    def test_any_other_failure_is_a_503_with_nothing_else(self):
        for failure in (RuntimeError('boom at /app/outputs/trading-desk/data token=abc123'), OSError('disk'), KeyError('id')):
            log = io.StringIO()
            with patch.object(n, 'query', side_effect=failure), redirect_stdout(log):
                status, head, raw = self.call(ROUTE, {'Authorization': BASIC})
            self.assertEqual((status, json.loads(raw), head['Cache-Control']), (503, {'error': 'unavailable'}, 'no-store'))
            for leak in ('Error', 'boom', 'token', 'Traceback', 'disk', 'trading-desk'):
                self.assertNotIn(leak, raw.decode(), failure)
            # the class only is logged, never the message
            self.assertEqual(log.getvalue(), f'notifications: the read failed ({type(failure).__name__}); answered 503\n')
        with patch.object(n.Store, 'events', side_effect=ValueError('corrupt')), redirect_stdout(io.StringIO()):
            self.assertEqual(self.get(), (503, {'error': 'unavailable'}))

    def test_a_refresh_holding_the_store_answers_503_after_a_bounded_wait(self):
        held, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hold():
            with n._LOCK:
                held.set()
                release.wait(10)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        held.wait(5)
        with patch.object(service, 'NOTIFY_READ_WAIT', 0.3):
            started = time.monotonic()
            self.assertEqual(self.get(), (503, {'error': 'unavailable'}))
            self.assertLess(time.monotonic() - started, 8.0)  # a hang is the 10 s wait; slack for a loaded runner
        release.set()
        holder.join(5)
        self.assertEqual(self.get()[0], 200)
        self.assertTrue(n._LOCK.acquire(timeout=1))  # every read released the lock
        n._LOCK.release()

    def test_the_store_lock_a_read_takes_twice_is_re_entrant(self):
        """QA531-S2: api_notifications takes the library's lock with a deadline, and query() takes it again in the same
        thread. A lock that is not re-entrant would hang every read."""
        self.assertTrue(n._LOCK.acquire(timeout=1))
        try:
            self.assertTrue(n._LOCK.acquire(timeout=0))
            n._LOCK.release()
        finally:
            n._LOCK.release()
        self.assertEqual(service.NOTIFY_READ_WAIT, 2.0)  # QA531-S3: a waiting read holds its thread at most 2 s

    def test_no_raw_id_or_token_reaches_a_response(self):
        """The library pseudonymizes order refs and sweeps messages when it stores; the response carries them as
        stored. Every raw id and token of the library's own leak list, in every source, then through HTTP."""
        with patch.dict(os.environ, {'TEST_VENUE_API_SECRET': 'ENVSECRETVALUE-123456'}):
            for i, raw in enumerate(RAW):
                at = T0 + timedelta(hours=1, seconds=i)
                self.desk.activity(at, 'trade', f'open session: submitted 1 order: buy 3 SPY ({raw})', venue='alpaca', symbols=[raw])
                self.desk.split(f'lab-{i}-{raw}', 'SPY', 'buy', qty=1, error=RuntimeError(f'HTTP Error 400: {raw}'))
                self.desk.ledger_fill(f'fill-{raw}', 'alpaca', 'SPY', 'buy', 1, 500.0, at, f'broker-lab-{i}-{raw}')
                self.desk.perps_fill(fill_id=f'pf-{raw}', order_id=raw, client_id=raw)
            scheduler.JOBS['ledger'].update(at=T0.isoformat(), error=f'HTTPError: {RAW[0]} {RAW[5]}')
            self.assertIsNone(self.run_job()['error'])
            bodies = [self.call(ROUTE + f'?limit=200&category={c}', {'Authorization': BASIC})[2].decode()
                      for c in ('all', 'orders', 'system')]
        text, items = ''.join(bodies), json.loads(bodies[0])['items']
        self.assertGreater(len([e for e in items if e['type'] == 'fill']), len(RAW) // 2)
        for raw in RAW + ['8f14e45f-ceea-467a-9a31-3c1d6e0b5a77', 'lab-2026-09-28-open-MSFT-1a2b', 'kalshi-order-778899001122',
                          'deadbeefdeadbeefdeadbeef', 'okx-order-12345678901234', 'PA3XYZ12345', 'hunter2hunter2']:
            for needle in needles(raw):
                self.assertNotIn(needle, text, f'{raw!r} reached a response')
        refs = [e['order_ref'] for e in items if e['order_ref'] is not None]
        self.assertTrue(refs)
        self.assertTrue(all(n.PSEUDONYM.match(r) for r in refs), refs)


if __name__ == '__main__':
    unittest.main()
