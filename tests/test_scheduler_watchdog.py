"""A job that holds the scheduler loop restarts the service with every stack in the log (incident 2026-11-03)."""
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'terminal'))


class Watchdog(unittest.TestCase):
    def setUp(self):
        import scheduler
        self.s = scheduler
        self.addCleanup(scheduler.LOOP.update, job=None, since=None)

    def test_only_a_job_past_the_limit_is_stalled(self):
        self.s.LOOP.update(job=None, since=None)
        self.assertIsNone(self.s.stalled_job(1e9))
        self.s.LOOP.update(job='trader', since=1000.0)
        self.assertIsNone(self.s.stalled_job(1000.0 + self.s.LOOP_STALL_SECONDS))
        self.assertEqual(self.s.stalled_job(1001.0 + self.s.LOOP_STALL_SECONDS), 'trader')

    def test_a_stall_dumps_the_stacks_and_exits(self):
        self.s.LOOP.update(job='trader', since=time.time() - self.s.LOOP_STALL_SECONDS - 5)
        stop = threading.Event()
        codes = []
        def die(code):
            codes.append(code)
            stop.set()
        waits = iter([False, True])
        with mock.patch.object(stop, 'wait', side_effect=lambda _: next(waits)), \
                mock.patch.object(self.s.faulthandler, 'dump_traceback') as dump:
            self.s.loop_watchdog(stop, die=die)
        self.assertEqual(codes, [1])
        self.assertTrue(dump.call_args.kwargs['all_threads'])

    def test_job_times_are_one_line_slowest_first_then_reset(self):
        self.s.JOB_TIMES.clear()
        self.assertIsNone(self.s.job_times_line())
        self.s.JOB_TIMES.update(trader=2.5, ledger=40.0)
        self.assertEqual(self.s.job_times_line(), 'job times: {"ledger": 40.0, "trader": 2.5}')
        self.assertEqual(self.s.JOB_TIMES, {})

    def test_a_quiet_loop_never_exits(self):
        self.s.LOOP.update(job='trader', since=time.time())
        stop = threading.Event()
        waits = iter([False, False, True])
        with mock.patch.object(stop, 'wait', side_effect=lambda _: next(waits)):
            self.s.loop_watchdog(stop, die=lambda code: self.fail('exited'))

    def test_a_dead_scheduler_thread_outside_a_job_trips_the_watchdog(self):
        self.assertEqual(self.s.LOOP_STALL_SECONDS, 600)
        self.s.LOOP.update(job=None, since=None)
        dead_worker = mock.Mock()
        dead_worker.is_alive.return_value = False
        stop = threading.Event()
        codes = []

        def die(code):
            codes.append(code)
            stop.set()

        waits = iter([False, True])
        with mock.patch.object(self.s, '_WORKER', dead_worker), \
                mock.patch.object(stop, 'wait', side_effect=lambda _: next(waits)), \
                mock.patch.object(self.s.faulthandler, 'dump_traceback') as dump:
            self.s.loop_watchdog(stop, die=die)
        self.assertEqual(codes, [1])
        self.assertTrue(dump.call_args.kwargs['all_threads'])

    def test_uptime_check_matcher_passes_live_paused_and_staging_and_fails_stalled_production(self):
        import json
        import re
        tf = (Path(__file__).resolve().parent.parent / 'terraform' / 'global' / 'monitoring.tf').read_text(encoding='utf-8')
        self.assertIn('matcher = "MATCHES_REGEX"', tf)
        m = re.search(r'content_matchers\s*\{\s*content\s*=\s*"((?:[^"\\]|\\.)*)"', tf)
        self.assertIsNotNone(m)
        pattern = re.compile(m.group(1).encode('utf-8').decode('unicode_escape'))
        live_body = json.dumps({'ok': True, 'liveness': {'status': 'live', 'reason': None, 'basis': []}})
        stalled_body = json.dumps({'ok': True, 'liveness': {'status': 'stalled', 'reason': 'trader failed', 'basis': []}})
        paused_body = json.dumps({'ok': True, 'paused': True, 'liveness': {'status': 'stalled', 'reason': 'paused', 'basis': []}})
        staging_body = json.dumps({'ok': True, 'orders': 'skipped: staging', 'liveness': {'status': 'stalled', 'reason': 'staging', 'basis': []}})
        self.assertIsNotNone(pattern.search(live_body))
        self.assertIsNone(pattern.search(stalled_body))
        self.assertIsNotNone(pattern.search(paused_body))
        self.assertIsNotNone(pattern.search(staging_body))

    def test_log_job_end_prints_structured_json(self):
        import io
        from contextlib import redirect_stdout
        import json

        out = io.StringIO()
        with redirect_stdout(out):
            self.s.log_job_end('trader', 'ok', 0.15)
            self.s.log_job_end('brief', 'error', 2.34, error='rate limit')

        lines = [line for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        r1 = json.loads(lines[0])
        rss = self.s.MEMORY['trader']['rss_after_mb']  # #2185: the reading the run ended on (None before any run)
        self.assertEqual(r1, {'event': 'job_end', 'job': 'trader', 'status': 'ok', 'duration_s': 0.15, 'rss_mb': rss})
        r2 = json.loads(lines[1])
        self.assertEqual(r2, {'event': 'job_end', 'job': 'brief', 'status': 'error', 'duration_s': 2.34, 'error': 'rate limit',
                              'rss_mb': self.s.MEMORY['brief']['rss_after_mb']})

    def test_dashboard_and_log_metrics_configured_in_terraform(self):
        tf = (Path(__file__).resolve().parent.parent / 'terraform' / 'global' / 'monitoring.tf').read_text(encoding='utf-8')
        self.assertIn('resource "google_logging_metric" "job_duration"', tf)
        self.assertIn('resource "google_logging_metric" "job_executions"', tf)
        self.assertIn('resource "google_monitoring_dashboard" "desk_health"', tf)
        self.assertIn('displayName = "Desk Production - Jobs and Health"', tf)
        self.assertIn('Trader Job Execution', tf)
        self.assertIn('Brief Job Execution', tf)


if __name__ == '__main__':
    unittest.main()
