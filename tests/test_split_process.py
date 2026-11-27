"""#1795: the trader and the web service as two processes (terminal/split.py), off unless DESK_PROCESS says so.

The trader process publishes each changed JOBS record and the module state the views read besides JOBS; the web
process loads them into the same objects, so a view reads what it reads in one process. The supervisor restarts the
web process alone and ends with the trader. No network, no credentials; the supervisor test runs two tiny Python
children."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import split  # noqa: E402  terminal/split.py


def record(**kw):
    base = {'value': None, 'at': None, 'error': None, 'seconds': None, 'runs': 0, 'ok_at': None}
    return {**base, **kw}


class Role(unittest.TestCase):
    def test_unset_or_unknown_is_one_process(self):
        for value in (None, '', 'both', 'TRADERS'):
            env = {} if value is None else {'DESK_PROCESS': value}
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(split.role(), '')

    def test_the_three_modes_ignore_case_and_spaces(self):
        for value, want in ((' Trader ', 'trader'), ('WEB', 'web'), ('split', 'split')):
            with mock.patch.dict(os.environ, {'DESK_PROCESS': value}):
                self.assertEqual(split.role(), want)


class PublishAndLoad(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_a_record_crosses_whole_with_its_types(self):
        at = datetime(2026, 11, 8, 20, 0, tzinfo=timezone.utc)
        trader = {'trader': record(value={'plan': ('SPY', 20), 'at': at}, at='2026-11-08T20:00:00+00:00', runs=3,
                                   ok_at='2026-11-08T20:00:00+00:00')}
        self.assertEqual(split.publish_once(trader, None, {}, self.dir), ['trader'])
        web = {'trader': record()}
        self.assertEqual(split.load_once(web, lambda p: None, {}, self.dir), ['trader'])
        self.assertEqual(web['trader'], trader['trader'])
        self.assertEqual(web['trader']['value']['plan'], ('SPY', 20))  # a tuple stays a tuple, a datetime a datetime
        self.assertIs(type(web['trader']['value']['at']), datetime)

    def test_only_what_changed_is_written_and_read_again(self):
        jobs = {'trader': record(runs=1, at='a'), 'account': record(runs=1, at='a')}
        seen_pub, seen_load, web = {}, {}, {'trader': record(), 'account': record()}
        self.assertEqual(sorted(split.publish_once(jobs, None, seen_pub, self.dir)), ['account', 'trader'])
        split.load_once(web, lambda p: None, seen_load, self.dir)
        self.assertEqual(split.publish_once(jobs, None, seen_pub, self.dir), [])
        jobs['account'] = record(runs=2, at='b')
        self.assertEqual(split.publish_once(jobs, None, seen_pub, self.dir), ['account'])
        os.utime(os.path.join(self.dir, 'account.pkl'), ns=(1, 10**18))  # a filesystem with coarse mtimes still moves
        self.assertEqual(split.load_once(web, lambda p: None, seen_load, self.dir), ['account'])
        self.assertEqual(web['account']['runs'], 2)

    def test_a_record_that_does_not_pickle_is_skipped_and_the_others_still_cross(self):
        jobs = {'bad': record(value=threading.Lock(), runs=1), 'good': record(runs=1)}
        with mock.patch('builtins.print'):
            self.assertEqual(split.publish_once(jobs, None, {}, self.dir), ['good'])

    def test_an_unknown_job_file_is_ignored(self):
        split.publish_once({'gone': record(runs=1)}, None, {}, self.dir)
        web = {'trader': record()}
        self.assertEqual(split.load_once(web, lambda p: None, {}, self.dir), [])
        self.assertNotIn('gone', web)

    def test_no_folder_yet_loads_nothing(self):
        self.assertEqual(split.load_once({}, lambda p: None, {}, os.path.join(self.dir, 'none')), [])


class Extras(unittest.TestCase):
    def test_the_module_state_crosses_into_the_same_objects(self):
        trader = mock.Mock(HISTORY={'error': None, 'at': 'x'}, MEMORY={'trader': {'rss_after_mb': 300.0}},
                           LOOP={'job': 'account', 'since': 'y'})
        trader._ALERTS_RUN.ok_at = '2026-11-08T19:31:13+00:00'
        payload = split.extras(trader)
        history, memory_row = {'error': 'old', 'at': None}, {'rss_after_mb': None}
        web = mock.Mock(HISTORY=history, MEMORY={'trader': memory_row}, LOOP={})
        split.apply_extras(web, payload)
        self.assertIs(web.HISTORY, history)  # terminal/service.py imported HISTORY by name: the same dict is updated
        self.assertEqual(history, {'error': None, 'at': 'x'})
        self.assertEqual(memory_row['rss_after_mb'], 300.0)
        self.assertEqual(web.LOOP, {'job': 'account', 'since': 'y'})
        self.assertEqual(web._ALERTS_RUN.ok_at, '2026-11-08T19:31:13+00:00')  # /healthz alerts_last_run in the web process

    def test_the_fill_record_counters_cross_into_the_same_dict(self):
        # #2148: the trader records fills, the web process serves /api/system marketdata.fill_record
        from lab.marketdata import fills
        trader = mock.Mock(HISTORY={}, MEMORY={}, LOOP={})
        with mock.patch.dict(fills.STATS, recorded=3, last_recorded_at='2026-11-10T16:33:00Z'):
            stats = fills.STATS
            payload = split.extras(trader)
            stats.update(recorded=0, last_recorded_at=None)  # the web process's own counters never move
            split.apply_extras(mock.Mock(HISTORY={}, MEMORY={}, LOOP={}), payload)
            self.assertIs(fills.STATS, stats)  # terminal/service.py reads fills.STATS: the same dict is updated
            self.assertEqual(stats['recorded'], 3)
            self.assertEqual(stats['last_recorded_at'], '2026-11-10T16:33:00Z')

    def test_the_venue_read_counts_cross_to_the_web_process(self):
        # #2261: the trader's venue jobs record the samples, the web process serves /api/system venues
        from lab.venues import stats as venue_stats
        self.addCleanup(venue_stats._PUBLISHED.clear)
        with mock.patch.dict(venue_stats.SAMPLES, clear=True), mock.patch.dict(venue_stats.BASIS, clear=True):
            venue_stats.note('kalshi', 4.0, 'TimeoutError', basis='job')
            payload = split.extras(mock.Mock(HISTORY={}, MEMORY={}, LOOP={}))
            venue_stats.SAMPLES.clear()  # the web process records nothing itself
            split.apply_extras(mock.Mock(HISTORY={}, MEMORY={}, LOOP={}), payload)
            self.assertEqual(venue_stats.view()['kalshi']['timeouts_1h'], 1)

    def test_the_real_scheduler_extras_pickle(self):
        d = tempfile.mkdtemp()
        self.assertIn(split.EXTRAS, split.publish_once({}, split.extras(scheduler), {}, d))

    def test_extras_are_written_again_only_when_they_change(self):
        d, seen = tempfile.mkdtemp(), {}
        state = {'HISTORY': {'at': 'a'}}
        self.assertEqual(split.publish_once({}, state, seen, d), [split.EXTRAS])
        self.assertEqual(split.publish_once({}, state, seen, d), [])
        self.assertEqual(split.publish_once({}, {'HISTORY': {'at': 'b'}}, seen, d), [split.EXTRAS])


class TraderStateReadByWeb(unittest.TestCase):
    """#2185: every module state a web view reads but only the trader fills crosses in ``extras`` and lands in the
    same object in the web process; ``TRADER_STATE_READ_BY_WEB`` names each one."""
    # each listed name -> the extras key that carries it
    CARRIER = {'scheduler.HISTORY': 'HISTORY', 'scheduler.MEMORY': 'MEMORY', 'scheduler.LOOP': 'LOOP',
               'scheduler._ALERTS_RUN.ok_at': 'alerts_ok_at', 'lab.marketdata.fills.STATS': 'FILL_STATS',
               'lab.venues.stats': 'VENUE_STATS', 'lab.data.loaders._FRED_LIVE_READ': 'FRED_LIVE_READ',
               'lab.data.loaders._SNAPSHOT_FALLBACK': 'SNAPSHOT_FALLBACK', 'lab.marketdata._host_stats': 'HOST_STATS',
               'lab.desk.markets._STATE': 'MARKETS'}

    def test_every_listed_state_has_a_carrier_in_extras(self):
        self.assertEqual(set(split.TRADER_STATE_READ_BY_WEB), set(self.CARRIER))
        self.assertLessEqual(set(self.CARRIER.values()), set(split.extras(scheduler)))

    def test_fred_reads_host_stats_boards_and_trader_memory_cross_into_the_same_objects(self):
        from lab import marketdata
        from lab.data import loaders as data
        from lab.desk import markets
        read = {'BAA10Y': {'served': 'live', 'last': '2026-11-10', 'fetched_at': 1.0}}
        board = {'value': {'rows': [1]}, 'built_at': 'b', 'built_ts': 2.0, 'tried_at': 't', 'tried_ts': 2.0, 'error': None,
                 'running': False}
        host = {'requests_1m': 3, 'errors_1h': 1, 'ok_at': 5.0, 'error': 'HTTP 503', 'error_at': 4.0, 'blocked': None}
        fred, fallback, state = data._FRED_LIVE_READ, data._SNAPSHOT_FALLBACK, markets._STATE['curve']
        self.addCleanup(marketdata._published_hosts.clear)
        self.addCleanup(split.TRADER_MEMORY.clear)
        with mock.patch.dict(data._FRED_LIVE_READ, read, clear=True), \
                mock.patch.dict(data._SNAPSHOT_FALLBACK, {'DTWEXBGS': '2026-10-30'}, clear=True), \
                mock.patch.dict(markets._STATE['curve'], board), \
                mock.patch.object(marketdata, 'host_stats', return_value={'api.exchange.coinbase.com': host}), \
                mock.patch.object(scheduler, 'rss_mb', return_value=412.34):
            payload = split.extras(mock.Mock(HISTORY={}, MEMORY={}, LOOP={}, rss_mb=scheduler.rss_mb))
            data._FRED_LIVE_READ.clear()  # the web process: nothing read here
            data._SNAPSHOT_FALLBACK.clear()
            markets._STATE['curve'].update(value=None, tried_ts=None)
            split.apply_extras(mock.Mock(HISTORY={}, MEMORY={}, LOOP={}), payload)
            self.assertIs(data._FRED_LIVE_READ, fred)
            self.assertEqual(data.fred_live_reads(), read)
            self.assertIs(data._SNAPSHOT_FALLBACK, fallback)
            self.assertEqual(data.snapshot_fallbacks(), {'DTWEXBGS': '2026-10-30'})
            self.assertIs(markets._STATE['curve'], state)
            self.assertEqual(markets.serve('curve', kick=False)['rows'], [1])  # the trader's board, no build here
        self.assertEqual(marketdata.host_stats()['api.exchange.coinbase.com'], host)
        self.assertEqual(split.TRADER_MEMORY['rss_mb'], 412.3)
        with mock.patch.dict(os.environ, {'DESK_PROCESS': 'web', split.SUPERVISED: '1', 'DESK_SNAPSHOT_DIR': tempfile.mkdtemp()}):
            self.assertEqual(split.process_view()['trader']['rss_mb'], 412.3)


class EveryJobRecordCrosses(unittest.TestCase):
    def test_each_scheduler_record_as_it_starts_pickles(self):
        d = tempfile.mkdtemp()
        written = split.publish_once({k: {**v, 'runs': 1} for k, v in scheduler.JOBS.items()}, None, {}, d)
        self.assertEqual(sorted(written), sorted(scheduler.JOBS))


CHILD = '''
import os, sys, time
log = sys.argv[1]
which = os.environ['DESK_PROCESS']
with open(log, 'a') as f:
    f.write(which + '\\n')
if which == 'web':
    time.sleep(0.2)
    sys.exit(0)
while open(log).read().count('web') < 3:
    time.sleep(0.05)
sys.exit(7)
'''

# The trader is SIGKILLed, as the kernel's OOM killer does, once the web process has started; the web would run 60 s.
OOM_CHILD = '''
import os, signal, sys, time
log = sys.argv[1]
which = os.environ['DESK_PROCESS']
with open(log, 'a') as f:
    f.write(which + '\\n')
if which == 'web':
    time.sleep(60)
    sys.exit(0)
while 'web' not in open(log).read():
    time.sleep(0.05)
os.kill(os.getpid(), signal.SIGKILL)
'''


@unittest.skipUnless(os.name == 'posix', 'the supervisor runs on the Linux VM')
class Supervisor(unittest.TestCase):
    def test_the_web_process_restarts_alone_and_the_supervisor_ends_with_the_trader(self):
        d = tempfile.mkdtemp()
        script, log = os.path.join(d, 'child.py'), os.path.join(d, 'log')
        Path(script).write_text(CHILD)
        with mock.patch('builtins.print'):
            code = split.supervise([sys.executable, script, log], poll=0.05, restart_wait=0.01)
        lines = Path(log).read_text().split()
        self.assertEqual(code, 7)  # the trader's exit code: the container's restart policy restarts both
        self.assertEqual(lines.count('trader'), 1)  # the trader was never restarted
        self.assertGreaterEqual(lines.count('web'), 3)

    def test_a_trader_killed_like_an_oom_ends_the_supervisor_with_a_failure(self):
        # #3449: under the container's memory limit the kernel SIGKILLs a child. A dead trader must never sit silent
        # behind a live web process: the supervisor stops the web and fails, so the container exits and systemd
        # restarts both.
        d = tempfile.mkdtemp()
        script, log = os.path.join(d, 'child.py'), os.path.join(d, 'log')
        Path(script).write_text(OOM_CHILD)
        started = time.monotonic()
        with mock.patch('builtins.print'), mock.patch.dict(os.environ, {'DESK_SNAPSHOT_DIR': d}):
            code = split.supervise([sys.executable, script, log], poll=0.05, restart_wait=0.01)
        self.assertEqual(code, -signal.SIGKILL)  # service.py raises SystemExit(-9): exit status 247, a failure
        self.assertLess(time.monotonic() - started, 20)  # the web child was stopped, not waited out
        self.assertEqual(sorted(Path(log).read_text().split()), ['trader', 'web'])  # neither was restarted

    def test_each_web_restart_is_counted_with_its_exit_code(self):
        d = tempfile.mkdtemp()
        script, log = os.path.join(d, 'child.py'), os.path.join(d, 'log')
        Path(script).write_text(CHILD.replace('sys.exit(0)', 'sys.exit(3)'))
        with mock.patch('builtins.print'), mock.patch.dict(os.environ, {'DESK_SNAPSHOT_DIR': d}):
            split.supervise([sys.executable, script, log], poll=0.05, restart_wait=0.01)
            state = split.supervisor_state()
        webs = Path(log).read_text().split().count('web')
        self.assertGreaterEqual(state['restarts'], 2)
        self.assertEqual(state['restarts'], webs - 1)  # every start after the first was a counted restart
        self.assertEqual((state['last_exit_code'], state['error']), (3, None))
        self.assertIsNotNone(state['last_restart_at'])

    def test_a_crash_loop_backs_off_doubling_to_the_cap(self):
        # #2185: a web process that keeps exiting waits longer before each restart, never past RESTART_WAIT_MAX
        d = tempfile.mkdtemp()
        script, log = os.path.join(d, 'child.py'), os.path.join(d, 'log')
        Path(script).write_text(CHILD.replace("count('web') < 3", "count('web') < 5"))
        waits = []
        with mock.patch('builtins.print'), mock.patch.dict(os.environ, {'DESK_SNAPSHOT_DIR': d}), \
                mock.patch.object(split, 'RESTART_WAIT_MAX', 0.04), mock.patch.object(split.time, 'sleep', waits.append):
            split.supervise([sys.executable, script, log], poll=0.05, restart_wait=0.01)
            state = split.supervisor_state()
        self.assertGreaterEqual(len(waits), 4)
        self.assertEqual(waits[:4], [0.01, 0.02, 0.04, 0.04])
        self.assertEqual(state['next_wait_s'], 0.04)


class VenueJobRuns(unittest.TestCase):
    """#2261: each venue job's run is one ``lab.venues.stats`` sample (``basis: job``); other jobs record none."""

    def setUp(self):
        from lab.venues import stats as venue_stats
        self.vs = venue_stats
        patcher = mock.patch.dict(venue_stats.SAMPLES, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_venue_job_timeout_counts_as_a_timeout_and_a_success_as_a_read(self):
        def timed_out():
            raise TimeoutError('The read operation timed out')
        saved = dict(scheduler.JOBS['kalshi'])
        self.addCleanup(lambda: scheduler.JOBS.__setitem__('kalshi', saved))
        with mock.patch.object(scheduler, 'log_failure'), mock.patch.object(scheduler, 'keep_warm'),                 mock.patch('builtins.print'):
            scheduler.run_job('kalshi', timed_out)
            scheduler.run_job('kalshi', lambda: {'positions': []})
        row = self.vs.snapshot()['kalshi']
        self.assertEqual((row['requests_1h'], row['errors_1h'], row['timeouts_1h'], row['basis']), (2, 1, 1, 'job'))
        self.assertEqual(row['last_error_class'], 'TimeoutError')
        self.assertIsNotNone(row['last_ok_at'])

    def test_the_job_end_line_carries_this_process_memory(self):
        printed = []
        with mock.patch('builtins.print', lambda line, **k: printed.append(line)), \
                mock.patch.dict(scheduler.MEMORY['scanners'], rss_after_mb=301.3):
            scheduler.log_job_end('scanners', 'ok', 1.0)
        self.assertEqual(json.loads(printed[-1])['rss_mb'], 301.3)

    def test_other_jobs_record_nothing(self):
        with mock.patch('builtins.print'):
            scheduler.log_job_end('scanners', 'ok', 1.0)
        self.assertEqual(self.vs.snapshot(), {})
        self.assertEqual(set(scheduler.VENUE_JOBS.values()), {'alpaca', 'kalshi', 'okx', 'bybit'})


class SupervisorRecord(unittest.TestCase):
    def test_a_missing_or_torn_record_is_unknown_never_zero(self):
        d = tempfile.mkdtemp()
        state = split.supervisor_state(d)
        self.assertEqual((state['restarts'], state['error']), (None, 'no supervisor record'))
        Path(d, split.SUPERVISOR).write_text('{"restarts": 2, "last_')
        state = split.supervisor_state(d)
        self.assertIsNone(state['restarts'])
        self.assertIn('unreadable', state['error'])

    def test_a_written_record_reads_back(self):
        d = tempfile.mkdtemp()
        split._write_supervisor(d, {'restarts': 2, 'last_exit_code': -9, 'last_restart_at': 'x', 'started_at': 'y'})
        self.assertEqual(split.supervisor_state(d), {'restarts': 2, 'last_exit_code': -9, 'last_restart_at': 'x',
                                                     'started_at': 'y', 'next_wait_s': None, 'error': None})

    def test_the_mode_names_the_deployment_and_answering_the_process(self):
        for env, want in (({}, ('single', 'single')), ({'DESK_PROCESS': 'web'}, ('web', 'web')),
                          ({'DESK_PROCESS': 'web', split.SUPERVISED: '1'}, ('split', 'web')),
                          ({'DESK_PROCESS': 'trader', split.SUPERVISED: '1'}, ('split', 'trader'))):
            d = tempfile.mkdtemp()
            with mock.patch.dict(os.environ, {**env, 'DESK_SNAPSHOT_DIR': d}, clear=True):
                view = split.process_view()
            self.assertEqual((view['mode'], view['answering']), want, env)
            self.assertIsNone(view['restarts'])  # no record yet in split mode; none to read outside it
            self.assertEqual(view['error'], 'no supervisor record' if want[0] == 'split' else None)
            self.assertTrue(view['as_of'])

    def test_the_supervisor_marks_its_children(self):
        with mock.patch.object(split.subprocess, 'Popen') as popen, mock.patch('builtins.print'):
            split._child('trader', ['x'])
        self.assertEqual(popen.call_args.kwargs['env'][split.SUPERVISED], '1')


class Wiring(unittest.TestCase):
    def test_attach_web_starts_no_job_in_dev(self):
        with mock.patch.object(scheduler, 'DEV', True):
            self.assertIsNone(scheduler.attach_web(threading.Event()))

    def test_one_process_starts_exactly_as_before(self):
        with mock.patch.dict(os.environ, {'DESK_PROCESS': ''}), mock.patch.object(scheduler, '_start', return_value='w') as s, \
                mock.patch.object(split, 'start_publisher') as pub, mock.patch.object(scheduler, 'attach_web') as web:
            self.assertEqual(scheduler.start(threading.Event()), 'w')
        s.assert_called_once()
        pub.assert_not_called()
        web.assert_not_called()

    def test_the_web_process_starts_no_job(self):
        with mock.patch.dict(os.environ, {'DESK_PROCESS': 'web'}), mock.patch.object(scheduler, '_start') as s, \
                mock.patch.object(scheduler, 'attach_web', return_value='reader') as web:
            self.assertEqual(scheduler.start(threading.Event()), 'reader')
        s.assert_not_called()
        web.assert_called_once()

    def test_the_trader_process_publishes_and_returns_only_at_stop(self):
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        with mock.patch.dict(os.environ, {'DESK_PROCESS': 'trader'}), \
                mock.patch.object(scheduler, '_start', return_value='w'), \
                mock.patch.object(split, 'start_publisher') as pub:
            self.assertEqual(scheduler.start(stop), 'w')
        self.assertTrue(stop.is_set())  # it returned only after stop: main() never reaches the HTTP server
        pub.assert_called_once()

    def test_the_split_supervisor_is_chosen_before_the_heavy_imports(self):
        text = (ROOT / 'terminal' / 'service.py').read_text(encoding='utf-8')
        early = text.index("if __name__ == '__main__':  # DESK_PROCESS=split")
        self.assertLess(early, text.index('\nimport scheduler'))
        self.assertLess(early, text.index('\nfrom collections import Counter'))


if __name__ == '__main__':
    unittest.main()
