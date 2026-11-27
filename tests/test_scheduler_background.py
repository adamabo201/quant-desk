"""The background jobs' one publisher (terminal/scheduler.py ``Background``): the shared fix for the completion
publication race of #531's RISK BLOCK and #514's RISK175, audited on develop 28aaf3a for ``market_read`` and ``vetoes``.

Every interleaving is forced with Events and hooks, never a sleep: a run's work blocks on its gate until the test opens
it, and the test finishes the run inside the window under test (after the job's pass returned and before ``run_job``
publishes, or inside the pass). Each test asserts ``JOBS``, ``service.sources()`` and, where it applies, the activity
log and the notification incidents (lab.core.notifications.refresh on the published record). ``Loop`` drives real
``scheduler.scheduler()`` passes: nothing a job raises, and no failure of its record or report, stops the next job."""
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py (sources, market_read)
from lab.core import activity, notifications  # noqa: E402

LABELS = {'market_read': 'Market read (regime, gauges, leanings, bot plan)',
          'vetoes': 'AI veto scoring and retros (hypothetical, not P&L)'}
FAIL = ValueError('upstream 503')
TIMEOUT = 10  # a safety bound on every Event wait; no interleaving depends on it


class Clock:
    """``scheduler.now_iso``: one second per call from ``ago`` seconds before now, from any thread."""

    def __init__(self, ago=300):
        self.t, self.lock = datetime.now(timezone.utc) - timedelta(seconds=ago), threading.Lock()

    def __call__(self):
        with self.lock:
            self.t += timedelta(seconds=1)
            return self.t.isoformat(timespec='seconds')


class Gate:
    """One scripted run: its work blocks until ``go`` is set, then returns ``outcome`` or raises it."""

    def __init__(self, outcome):
        self.outcome, self.go, self.started, self.thread = outcome, threading.Event(), threading.Event(), None

    def finish(self):
        """Open the gate and wait until the run's thread has ended (its outcome is then published)."""
        self.go.set()
        assert self.started.wait(TIMEOUT), 'the run never started'
        self.thread.join(TIMEOUT)
        assert not self.thread.is_alive(), 'the run did not end'


class HookThread(threading.Thread):
    """A thread whose first ``is_alive()`` after a ``join`` runs ``HookThread.armed`` (develop's market read job read
    its retained error, then asked ``is_alive``: the window of the audit's gap 3)."""
    armed = None
    joined = False

    def join(self, timeout=None):
        super().join(timeout)
        HookThread.joined = True

    def is_alive(self):
        hook = HookThread.armed if HookThread.joined else None
        if hook:
            HookThread.armed = None
            hook()
        return super().is_alive()


class Harness:
    """One migrated job (``job``) with its work scripted by ``Gate``s."""
    job = None

    def setUp(self):
        self.gates, self.dir = [], tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        base = Path(self.dir.name)
        self.clock = Clock()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(scheduler, 'now_iso', lambda: self.clock()))
        stack.enter_context(patch.object(activity, 'LOG', base / 'activity.jsonl'))
        stack.enter_context(patch.dict(scheduler.JOBS[self.job], value=None, at=None, error=None, seconds=None, runs=0,
                                       running=None))
        stack.enter_context(patch.object(scheduler, self.runner_name, scheduler.Background(self.job)))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))  # the failures' tracebacks
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        if self.job == 'market_read':
            stack.enter_context(patch.object(service, 'build_market_read', side_effect=self.work))
        else:
            stack.enter_context(patch('lab.analyst.vetoes.score_due', side_effect=lambda *a: self.work()))
            stack.enter_context(patch('lab.analyst.retros.write_due', return_value=None))
            stack.enter_context(patch('lab.trading.live._journal', return_value={}))
        self.store, self.live = base / 'store', base / 'live'
        self.live.mkdir()
        self.addCleanup(self.release_all)

    runner_name = property(lambda self: {'market_read': '_MARKET_READ', 'vetoes': '_VETO_JOB'}[self.job])
    fn = property(lambda self: {'market_read': scheduler.market_read_job, 'vetoes': scheduler.veto_job}[self.job])
    wait_name = property(lambda self: {'market_read': 'MARKET_READ_WAIT', 'vetoes': 'VETO_JOB_WAIT'}[self.job])

    def release_all(self):
        for gate in self.gates:
            gate.go.set()
            if gate.thread not in (None, threading.current_thread()):
                gate.thread.join(TIMEOUT)

    def work(self):
        gate = next(g for g in self.gates if not g.started.is_set())
        gate.thread = threading.current_thread()
        gate.started.set()
        assert gate.go.wait(TIMEOUT), 'the gate was never opened'
        if isinstance(gate.outcome, BaseException):
            raise gate.outcome
        return dict(gate.outcome)

    def script(self, outcome, open_=False):
        gate = Gate(outcome)
        if open_:
            gate.go.set()
        self.gates.append(gate)
        return gate

    def run_pass(self, wait=0.01, after=None):
        """One real ``run_job`` pass; ``after`` runs after the job's pass returned (or raised), before run_job
        publishes. ``wait``: the scheduler's bounded wait (a closed gate outlives it)."""
        def fn():
            try:
                return self.fn()
            finally:
                if after:
                    after()
        with patch.object(scheduler, self.wait_name, wait):
            scheduler.run_job(self.job, fn)

    def succeed(self, v):
        """A pass whose run succeeds within the wait."""
        self.script({'v': v}, open_=True)
        self.run_pass(wait=TIMEOUT)

    def record(self):
        return scheduler.JOBS[self.job]

    def status(self):
        return next(s for s in service.sources() if s['name'] == LABELS[self.job])['status']

    def value(self):
        return (self.record()['value'] or {}).get('v')

    def activity(self):
        path = activity.LOG
        return [json.loads(x)['message'] for x in path.read_text().splitlines()] if path.exists() else []

    def incidents(self):
        """lab.core.notifications' incident log for this job after one refresh on the published record."""
        notifications.refresh({self.job: dict(self.record())}, live_dir=self.live, store_dir=self.store,
                              now=datetime.now(timezone.utc) + timedelta(minutes=1), service_env='dev')
        state = notifications.Store(self.store).load_state() or {}
        return [x['action'] for x in state.get('incident_log') or [] if x.get('key') == f'job:{self.job}']

    # -- gap 1: a late failure

    def test_gap1_a_failure_between_the_pass_and_its_publication_is_published(self):
        self.succeed('read-1')
        gate = self.script(FAIL)
        self.run_pass(after=gate.finish)  # the run fails after the pass decided, before run_job publishes
        self.assertEqual((self.record()['error'], self.value(), self.status()), ('ValueError: upstream 503', 'read-1', 'error'))
        self.assertIn(f'{self.job} failed: ValueError: upstream 503', self.activity())
        self.assertIsNone(self.record()['running'])

    def test_gap1_a_failure_after_the_pass_is_published_when_it_ends(self):
        self.succeed('read-1')
        gate = self.script(FAIL)
        self.run_pass()  # the run outlives the scheduler's wait
        self.assertEqual((self.record()['error'], self.status()), (None, 'running'))
        gate.finish()
        self.assertEqual((self.record()['error'], self.value(), self.status()), ('ValueError: upstream 503', 'read-1', 'error'))
        self.assertEqual(self.activity(), [f'{self.job} failed: ValueError: upstream 503'])

    def test_a_late_recovery_resets_the_failure_throttle(self):
        # Astra's #536 caveat: fail, recover, fail again, each ending after its pass. The second failure is logged.
        for outcome in (FAIL, {'v': 'read-2'}, FAIL):
            gate = self.script(outcome)
            self.run_pass()
            gate.finish()
        self.assertEqual(self.activity(), [f'{self.job} failed: ValueError: upstream 503'] * 2)

    # -- gap 2: a late success

    def test_gap2_a_success_between_the_pass_and_its_publication_is_kept(self):
        self.succeed('read-1')
        gate = self.script({'v': 'read-2'})
        self.run_pass(after=gate.finish)
        self.assertEqual((self.value(), self.record()['error'], self.record()['running'], self.status()),
                         ('read-2', None, None, 'fresh'))
        at = self.record()['at']
        self.succeed('read-3')
        self.assertGreater(self.record()['at'], at)  # ``at`` is when each run finished

    # -- gap 3: a stale failure never replaces a finished success

    def test_gap3_a_retained_failure_never_replaces_a_later_success(self):
        self.script(FAIL, open_=True)
        self.run_pass(wait=TIMEOUT)  # run 1 fails within the wait
        late = self.script(FAIL)
        self.run_pass()
        late.finish()  # run 2 fails after its pass
        gate = self.script({'v': 'read-3'})
        HookThread.armed, HookThread.joined = gate.finish, False  # run 3 succeeds inside the next pass's check
        with patch.object(scheduler.threading, 'Thread', HookThread):
            self.run_pass()
        HookThread.armed = None
        if not gate.go.is_set():  # this runner asks no thread whether it is alive: the run ends after the pass
            gate.finish()
        self.assertEqual((self.value(), self.record()['error'], self.status()), ('read-3', None, 'fresh'))
        self.assertNotIn(f'{self.job} failed: RuntimeError: None', self.activity())

    # -- the placeholder

    def test_a_run_in_flight_never_reads_fresh_and_never_clears_the_last_error(self):
        self.script(FAIL, open_=True)
        self.run_pass(wait=TIMEOUT)
        self.assertEqual(self.incidents(), [])  # one failed observation: pending
        self.script(FAIL, open_=True)
        self.run_pass(wait=TIMEOUT)
        self.assertEqual(self.incidents(), ['open'])  # two failed observations: notified
        failed = dict(self.record())
        gate = self.script({'v': 'read-3'})
        self.run_pass()
        self.assertEqual((self.record()['error'], self.record()['at'], self.status()), (failed['error'], failed['at'], 'error'))
        self.assertTrue(self.record()['running'])
        self.assertEqual(self.incidents(), ['open'])  # no false recovery while the run is in flight
        gate.finish()
        self.assertEqual((self.value(), self.record()['error'], self.status()), ('read-3', None, 'fresh'))
        self.assertEqual(self.incidents(), ['open', 'resolve'])

    def test_a_pending_incident_is_not_closed_as_a_blip_by_a_run_in_flight(self):
        self.script(FAIL, open_=True)
        self.run_pass(wait=TIMEOUT)
        self.incidents()
        gate = self.script({'v': 'read-2'})
        self.run_pass()
        self.assertEqual(self.incidents(), [])  # still pending: nothing closed
        gate.finish()
        self.assertEqual(self.incidents(), ['blip'])

    def test_a_hung_run_reads_running_then_stale_and_starts_no_second_run(self):
        self.clock = Clock(ago=3 * scheduler.CADENCE[self.job] + 600)
        self.succeed('read-1')  # the last read, older than three cadences by the time the run hangs
        self.clock.t = datetime.now(timezone.utc) - timedelta(seconds=60)
        gate = self.script({'v': 'read-2'})
        self.run_pass()
        self.run_pass()  # the next pass finds the run in flight: it waits for it and starts none
        self.assertEqual(sum(g.started.is_set() for g in self.gates), 2)
        self.assertEqual((self.value(), self.record()['error'], self.status()), ('read-1', None, 'stale'))
        gate.finish()
        self.assertEqual((self.value(), self.status()), ('read-2', 'fresh'))
        gate = self.script({'v': 'read-3'})
        self.run_pass()
        self.assertEqual(self.status(), 'running')  # a recent last read and a run in flight: running, not fresh
        gate.finish()

    def test_a_run_whose_exception_cannot_be_printed_is_published(self):
        class Unprintable(Exception):
            def __str__(self):
                raise ValueError('__str__ failed')
        self.succeed('read-1')
        self.script(Unprintable(), open_=True)
        self.run_pass(wait=TIMEOUT)
        self.assertEqual((self.record()['error'], self.status()), ('Unprintable: <unprintable>', 'error'))
        self.assertEqual(self.activity(), [f'{self.job} failed: Unprintable: <unprintable>'])

    def test_a_run_ended_by_a_base_exception_is_published_as_a_failure(self):
        self.succeed('read-1')
        self.script(SystemExit(3), open_=True)
        self.run_pass(wait=TIMEOUT)
        self.assertEqual((self.record()['error'], self.status()), ('BaseException: the run ended without an outcome', 'error'))


class MarketRead(Harness, unittest.TestCase):
    job = 'market_read'

    def test_the_endpoint_never_builds_or_stores_a_read(self):
        # #3667: GET /api/market_read built a read inside the request while the job had none, and stored it. It now
        # only serves the job's record: pending before the first read, the job's read once the scheduler published it.
        self.script({'v': 'never-built-by-the-request'}, open_=True)
        self.assertEqual(service.market_read(), {'at': None, 'pending': service.MARKET_READ_OFF, 'session_summary': None})
        self.assertFalse(self.gates[0].started.is_set())
        self.assertEqual((self.value(), self.record()['at']), (None, None))
        self.gates.clear()
        self.succeed('scheduled')
        self.assertEqual(service.market_read()['v'], 'scheduled')


class Vetoes(Harness, unittest.TestCase):
    job = 'vetoes'


class StillRunningJob(unittest.TestCase):
    """The ``still_running`` form #531's notifications job and #514's alerts job adopt: a pass that finds the previous
    run in flight fails (StillRunning) and starts none, and that failure never replaces the run's outcome."""

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(scheduler.JOBS, {'probe_job': {'value': None, 'at': None, 'error': None,
                                                                      'seconds': None, 'runs': 0}}))
        stack.enter_context(patch.object(scheduler, 'now_iso', Clock()))
        stack.enter_context(patch.object(activity, 'LOG', Path(tempfile.mkdtemp()) / 'activity.jsonl'))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.runner = scheduler.Background('probe_job', still_running='StillRunning: the probe started {started}')
        self.go, self.outcome = threading.Event(), {'v': 'done'}
        self.addCleanup(self.go.set)

    def work(self):
        assert self.go.wait(TIMEOUT)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def run_pass(self, after=None):
        def fn():
            try:
                return self.runner.call(self.work, 0.01)
            finally:
                if after:
                    after()
        scheduler.run_job('probe_job', fn)

    def finish(self):
        self.go.set()
        self.runner.thread.join(TIMEOUT)

    def test_a_success_between_the_check_and_the_publication_is_not_replaced_by_still_running(self):
        self.run_pass()  # run 1 in flight
        first = self.runner.thread
        self.run_pass(after=self.finish)  # StillRunning decided while run 1 was in flight; it ends before run_job
        job = scheduler.JOBS['probe_job']
        self.assertEqual((job['error'], job['value'], job['running'], self.runner.ok_at), (None, {'v': 'done'}, None, job['at']))
        self.assertIs(self.runner.thread, first)  # no second run started
        self.assertEqual(job['runs'], 2)

    def test_a_failure_in_that_window_shows_its_own_class_not_still_running(self):
        self.outcome = OSError(28, 'No space left on device')
        self.run_pass()
        self.run_pass(after=self.finish)
        self.assertEqual(scheduler.JOBS['probe_job']['error'], 'OSError: [Errno 28] No space left on device')
        self.assertIsNone(self.runner.ok_at)

    def test_a_read_failed_from_the_work_publishes_its_own_text_and_no_traceback(self):
        # #514's alerts check publishes its failure class only, never a message that could carry a URL or a token
        self.outcome = scheduler.ReadFailed('HTTPError: the alerts check failed')
        self.go.set()
        with patch.object(scheduler.traceback, 'print_exception') as tb:
            self.runner.call(self.work, TIMEOUT)
        self.assertEqual(scheduler.JOBS['probe_job']['error'], 'HTTPError: the alerts check failed')
        tb.assert_not_called()

    def test_still_running_is_published_while_the_run_is_in_flight_and_its_outcome_replaces_it(self):
        self.run_pass()
        self.run_pass()
        job = scheduler.JOBS['probe_job']
        self.assertTrue(job['error'].startswith('StillRunning: the probe started '))
        self.assertEqual(job['running'], self.runner.started)
        self.finish()
        self.assertEqual((job['error'], job['value'], job['running']), (None, {'v': 'done'}, None))


class Loop(unittest.TestCase):
    """Real ``scheduler.scheduler()`` passes over two stubbed jobs: job A (market_read) fails in a way its record or
    report cannot handle, and job B (vetoes) must still run while A reads as failed."""

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.log = Path(tempfile.mkdtemp()) / 'activity.jsonl'
        stack.enter_context(patch.object(activity, 'LOG', self.log))
        for name in ('market_read', 'vetoes'):
            stack.enter_context(patch.dict(scheduler.JOBS[name], value=None, at=None, error=None, seconds=None, runs=0,
                                           running=None))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        self.out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.ran = []

    def loop(self, job_a):
        class Stop:
            passes = 0

            def is_set(self):
                return self.passes >= 1

            def wait(self, seconds):
                self.passes += 1
        jobs = {'market_read': job_a, 'vetoes': lambda: self.ran.append('vetoes') or {'ok': 1}}
        with patch.object(scheduler, 'JOB_FNS', jobs):
            scheduler.scheduler(Stop())

    def row(self, name):
        return next(s for s in service.sources() if s['name'] == LABELS[name])

    def messages(self):
        return [json.loads(x)['message'] for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_an_exception_whose_str_raises(self):
        class Unprintable(Exception):
            def __str__(self):
                raise ValueError('__str__ failed')

        def job_a():
            raise Unprintable()
        self.loop(job_a)
        self.assertEqual(self.ran, ['vetoes'])
        self.assertEqual((scheduler.JOBS['market_read']['error'], self.row('market_read')['status']),
                         ('Unprintable: <unprintable>', 'error'))
        self.assertIn('market_read failed: Unprintable: <unprintable>', self.messages())

    def test_a_job_raising_system_exit(self):
        # #2117: probe.round_trip raises SystemExit without the strategy keys; it ended the scheduler thread.
        def job_a():
            raise SystemExit('strategy account not configured')
        self.loop(job_a)
        self.assertEqual(self.ran, ['vetoes'])
        self.assertEqual((scheduler.JOBS['market_read']['error'], self.row('market_read')['status']),
                         ('SystemExit: strategy account not configured', 'error'))
        self.assertIn('market_read failed: SystemExit: strategy account not configured', self.messages())

    def test_still_running_while_a_worker_publishes_in_between(self):
        # #531 fa2ab8c's pattern (and #514's): the job raises StillRunning while its worker is alive, and the worker
        # writes error=None right after run_job published StillRunning; run_job used to re-read that None and die.
        class Racing(dict):
            def update(self, *a, **k):
                super().update(*a, **k)
                if str(k.get('error', '')).startswith('StillRunning'):
                    super().update(error=None, value={'refresh': 'done'})

        def job_a():
            raise scheduler.ReadFailed('StillRunning: the refresh started earlier has not finished')
        with patch.dict(scheduler.JOBS, {'market_read': Racing(scheduler.JOBS['market_read'])}):
            self.loop(job_a)
        self.assertEqual(self.ran, ['vetoes'])
        self.assertIn('market_read failed: StillRunning: the refresh started earlier has not finished', self.messages())

    def test_a_failing_activity_log(self):
        real = activity.log

        def log(kind, message, **data):
            if kind == 'error':
                raise OSError(28, 'No space left on device')
            return real(kind, message, **data)

        def job_a():
            raise ValueError('upstream 503')
        with patch.object(activity, 'log', log):
            self.loop(job_a)
        self.assertEqual(self.ran, ['vetoes'])
        self.assertEqual((scheduler.JOBS['market_read']['error'], self.row('market_read')['status']),
                         ('ValueError: upstream 503', 'error'))
        self.assertIn('run_job: market_read failed and its report failed; the loop goes on', self.out.getvalue())



class HeartbeatFirst(unittest.TestCase):
    """#2018: production's hourly pass held the one loop thread for 210 s (preview 59 s, scanners, intel, desk_db
    inline), so the trader and the account went unrun past the 180 s liveness window. A slow job in a pass now delays
    the ``FIRST`` jobs by its own run only: they run again before the next job once their cadence has elapsed."""

    def test_a_slow_job_does_not_hold_the_trader_and_account_for_the_rest_of_the_pass(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(activity, 'LOG', Path(tempfile.mkdtemp()) / 'activity.jsonl'))
        names = ('trader', 'probes', 'account', 'preview', 'markets')
        for name in names:
            stack.enter_context(patch.dict(scheduler.JOBS[name], value=None, at=None, error=None, seconds=None, runs=0))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        clock, ran = [1_000_000.0], []
        stack.enter_context(patch.object(scheduler.time, 'time', lambda: clock[0]))

        def job(name, hold=0.0):
            def run():
                ran.append(name)
                clock[0] += hold  # a slow inline job: the loop thread is held this long
                return {'ok': 1}
            return run

        class Stop:
            passes = 0

            def is_set(self):
                return self.passes >= 1

            def wait(self, seconds):
                self.passes += 1
        jobs = {'trader': job('trader'), 'probes': job('probes'), 'account': job('account'),
                'preview': job('preview', hold=200.0), 'markets': job('markets')}
        with patch.object(scheduler, 'JOB_FNS', jobs):
            scheduler.scheduler(Stop())
        self.assertEqual(ran, ['trader', 'probes', 'account', 'preview', 'trader', 'probes', 'account', 'markets'])


class MinuteJobsKeptCurrent(unittest.TestCase):
    """#2624 (alert #2610): on 2026-11-13 the hourly pass held the loop 205 s (preview 63 s, scanners, intel, desk_db
    inline) and the hourly alerts check, which runs after ``routines`` and before ``notifications``, found both
    one-minute jobs past their 180 s window: ``stale`` though every run had succeeded. Once a pass has run a minute, a
    one-minute job that has run once now runs before the next job when its minute has passed, as the ``FIRST`` jobs do."""

    def test_the_hourly_pass_never_leaves_a_one_minute_job_stale_when_the_alerts_check_reads_it(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(activity, 'LOG', Path(tempfile.mkdtemp()) / 'activity.jsonl'))
        names = ('trader', 'probes', 'account', 'preview', 'routines', 'alerts', 'notifications')
        for name in names:
            stack.enter_context(patch.dict(scheduler.JOBS[name], value=None, at=None, error=None, seconds=None, runs=0))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        clock, ran_at, ages = [1_000_000.0], {}, []
        stack.enter_context(patch.object(scheduler.time, 'time', lambda: clock[0]))
        window = service.FRESH_CADENCES * scheduler.CADENCE['routines']

        def job(name):
            def run():
                ran_at[name] = clock[0]
                return {'ok': 1}
            return run

        def preview():
            slow = 'preview' in ran_at  # the second (hourly) pass is the slow one, as in production
            ran_at['preview'] = clock[0]
            clock[0] += 205.0 if slow else 0
            return {'ok': 1}

        def alerts():
            ran_at['alerts'] = clock[0]
            ages.append({n: clock[0] - ran_at[n] for n in ('routines', 'notifications') if n in ran_at})
            return {'ok': 1}

        class Stop:
            passes = 0

            def is_set(self):
                return self.passes >= 2

            def wait(self, seconds):
                self.passes += 1
                clock[0] += 3600.0  # the next pass is the hourly one: preview and alerts due again
        jobs = {'trader': job('trader'), 'probes': job('probes'), 'account': job('account'), 'preview': preview,
                'routines': job('routines'), 'alerts': alerts, 'notifications': job('notifications')}
        with patch.object(scheduler, 'JOB_FNS', jobs):
            scheduler.scheduler(Stop())
        self.assertEqual(len(ages), 2)
        self.assertEqual(set(ages[1]), {'routines', 'notifications'})
        self.assertTrue(all(age <= window for age in ages[1].values()), ages[1])


if __name__ == '__main__':
    unittest.main()
