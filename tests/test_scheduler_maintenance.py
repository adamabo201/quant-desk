"""``log_failure`` (terminal/scheduler.py) keeps a demo venue's scheduled maintenance out of the activity log (#1908) by
the venue's own error code or class (``MAINTENANCE``), never by a bare substring: a hedge that failed on a balance, an
id or a price with 50001 in it is a real failure and must reach the activity log, which is the activity-errors alert's
input (#2168)."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402
from lab.core import activity  # noqa: E402


class Maintenance(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        self.log = Path(tmp) / 'activity.jsonl'
        stack.enter_context(patch.object(activity, 'LOG', self.log))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        self.out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def logged(self):
        return [json.loads(line)['message'] for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_the_venues_maintenance_code_or_class_stays_out_of_the_activity_log(self):
        for text in ('okx 50001: System maintenance, please try again later', 'OnMaintenance: okx is under maintenance',
                     'HTTP 503: Service temporarily unavailable'):
            scheduler.log_failure('hedge', text)
        self.assertEqual(self.logged(), [])
        self.assertEqual(self.out.getvalue().count('venue maintenance'), 3)

    def test_a_real_failure_with_50001_in_it_reaches_the_activity_log(self):
        scheduler.log_failure('hedge', 'okx 51008: insufficient balance, 50001.5 USDT required')
        scheduler.log_failure('perps', 'order 2941500010001 rejected: 50001 contracts over the limit')
        self.assertEqual(self.logged(), ['hedge failed: okx 51008: insufficient balance, 50001.5 USDT required',
                                         'perps failed: order 2941500010001 rejected: 50001 contracts over the limit'])

    def test_kalshis_503_page_is_maintenance_and_its_500_a_failure(self):
        """#2220: Kalshi demo's 503 page capitalises the phrase; as logged in production on 2026-11-11 16:54 it opened
        activity-errors alert #2210. A 500 (no such page) is still a failure that reaches the activity log."""
        scheduler.log_failure('kalshi', 'KalshiError: kalshi demo GET /portfolio/balance -> 503: <html>\n'
                                        '<head><title>503 Service Temporarily Unavailable</title></head>')
        self.assertEqual(self.logged(), [])
        self.assertIn('job kalshi venue maintenance', self.out.getvalue())
        scheduler.log_failure('kalshi', 'KalshiError: kalshi demo GET /portfolio/balance -> 500: <html>\n'
                                        '<head><title>500 Internal Server Error</title></head>')
        self.assertEqual(len(self.logged()), 1)

    def test_an_order_request_503_page_reaches_the_activity_log_and_a_read_does_not(self):
        """#2226: the same 503 page on a Kalshi order (POST, or a DELETE cancel) is a failed order, never maintenance:
        it reaches the activity log, the activity-errors alert's input. The balance read's page stays out of it."""
        page = '503: <html>\n<head><title>503 Service Temporarily Unavailable</title></head>'
        scheduler.log_failure('kalshi', f'KalshiError: kalshi demo GET /portfolio/balance -> {page}')
        self.assertEqual(self.logged(), [])
        scheduler.log_failure('scanners', f'KalshiError: kalshi demo POST /portfolio/orders -> {page}')
        scheduler.log_failure('scanners', f'KalshiError: kalshi demo DELETE /portfolio/orders/abc-1 -> {page}')
        self.assertEqual(self.logged(), [f'scanners failed: KalshiError: kalshi demo POST /portfolio/orders -> {page}',
                                         f'scanners failed: KalshiError: kalshi demo DELETE /portfolio/orders/abc-1 -> {page}'])
        self.assertFalse(scheduler.venue_maintenance('kalshi demo PUT /portfolio/orders/abc-1 -> 503: '
                                                     'Service temporarily unavailable'))

    def test_maintenance_is_the_venues_code_never_a_substring(self):
        self.assertTrue(scheduler.MAINTENANCE.search('okx 50001: maintenance'))
        self.assertTrue(scheduler.MAINTENANCE.search('bybit 50001: maintenance'))
        self.assertFalse(scheduler.MAINTENANCE.search('okx 50001234: not a maintenance code'))
        self.assertFalse(scheduler.MAINTENANCE.search('price 50001'))
        self.assertFalse(scheduler.MAINTENANCE.search('NotOnMaintenanceList'))


class ExchangeNotAvailable(Exception):
    """ccxt's class by name (``venue_unavailable`` reads the class names, never imports ccxt)."""


class OnMaintenance(ExchangeNotAvailable):
    pass


class Response:
    status_code, url = 503, 'https://paper-api.alpaca.markets/v2/account'


class HTTPError(OSError):
    """``requests.HTTPError``'s shape: the status on ``response``."""
    response = Response()


MAINTENANCE_PAGE = ('kalshi demo GET /portfolio/balance -> 503: <html>\n'
                    '<head><title>503 Service Temporarily Unavailable</title></head>')


class Tracebacks(unittest.TestCase):
    """#2350: a venue down or unavailable on a read prints one warning line (job, venue, status) in place of its
    traceback, which mailed the production-error alert (``prod_errors`` matches any Traceback). What reaches the
    activity log is unchanged; a failed order request and every other exception keep the traceback."""

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        self.log = Path(tmp) / 'activity.jsonl'
        stack.enter_context(patch.object(activity, 'LOG', self.log))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(patch.dict(scheduler.JOBS, {k: dict(v) for k, v in scheduler.JOBS.items()}))
        stack.enter_context(patch.object(scheduler, 'log_job_end', lambda *a, **k: None))
        self.out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.err = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def run_failing(self, name, error):
        def fn():
            raise error
        scheduler.run_job(name, fn)
        return [json.loads(line)['message'] for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def warnings(self):
        return [line for line in self.out.getvalue().splitlines() if line.startswith('WARNING job')]

    def test_venue_down_on_a_read_is_one_warning_line_and_no_traceback(self):
        from lab.predmarkets.kalshi_account import KalshiError
        cases = [('kalshi', KalshiError(MAINTENANCE_PAGE, status=503), 'venue=kalshi status=503', False),
                 ('hedge', OnMaintenance('okx {"code":"50001","msg":"System maintenance"}'), 'venue=okx status=OnMaintenance', False),
                 ('venue_accounts', ExchangeNotAvailable('bybit GET https://api-demo.bybit.com 503'),
                  'venue=bybit status=ExchangeNotAvailable', True),
                 ('account', HTTPError('503 Server Error: Service Unavailable'), 'venue=paper-api.alpaca.markets status=503', True),
                 ('kalshi', KalshiError('kalshi demo GET /portfolio/balance -> 503: {"error": {"code": "unavailable"}}',
                                        status=503), 'venue=kalshi status=503', True)]
        for name, error, expect, logged in cases:
            with self.subTest(error=type(error).__name__):
                before = len(self.log.read_text().splitlines()) if self.log.exists() else 0
                after = self.run_failing(name, error)
                self.assertNotIn('Traceback', self.err.getvalue())
                self.assertIn(expect, self.warnings()[-1])
                self.assertTrue(self.warnings()[-1].startswith(f'WARNING job {name} venue '))
                self.assertEqual(len(after) - before, 1 if logged else 0)  # the activity log as before #2350
                self.assertEqual(scheduler.JOBS[name]['error'][:20], scheduler.failure_text(error)[:20])  # the job reads failed
                scheduler._JOB_ERRORS.clear()

    def test_the_maintenance_page_on_an_order_request_keeps_its_traceback(self):
        from lab.predmarkets.kalshi_account import KalshiError
        logged = self.run_failing('scanners', KalshiError(MAINTENANCE_PAGE.replace('GET /portfolio/balance', 'POST /portfolio/orders'),
                                                          status=503))
        self.assertIn('Traceback', self.err.getvalue())
        self.assertEqual(self.warnings(), [])
        self.assertEqual(len(logged), 1)

    def test_any_other_failure_keeps_its_traceback(self):
        for error in (ValueError('bad price'), RuntimeError('kalshi demo GET /portfolio/balance -> 500: oops'),
                      OSError('connection reset')):
            with self.subTest(error=repr(error)):
                self.run_failing('kalshi', error)
                self.assertIn(f'{type(error).__name__}: ', self.err.getvalue())
                self.assertIn('Traceback', self.err.getvalue())
                self.assertEqual(self.warnings(), [])
                scheduler._JOB_ERRORS.clear()

    def test_a_maintenance_raised_through_another_exception_is_still_recognised(self):
        try:
            try:
                raise OnMaintenance('okx {"code":"50001"}')
            except OnMaintenance as e:
                raise RuntimeError('account config read failed') from e
        except RuntimeError as e:
            self.assertEqual(scheduler.venue_unavailable('hedge', e, scheduler.failure_text(e)), ('okx', 'OnMaintenance'))

    def test_the_hedge_jobs_perps_cycle_on_maintenance_prints_no_traceback(self):
        from lab.predmarkets import kalshi_perps
        from lab.trading import perps as perps_mod

        def cycle(**_):
            raise OnMaintenance('okx GET /api/v5/account/config 503 {"code":"50001","msg":"Service temporarily unavailable"}')
        with patch.dict(scheduler._HEDGE_LOGGED, clear=True), \
                patch.object(kalshi_perps, 'trading_enabled', lambda: False), \
                patch.object(kalshi_perps, 'unwind_cycle', lambda **_: {'status': 'flat', 'trades': []}), \
                patch.object(perps_mod, 'cycle', cycle):
            with self.assertRaises(scheduler.ReadFailed):
                scheduler.hedge_job()
        self.assertNotIn('Traceback', self.err.getvalue())
        self.assertEqual(len(self.warnings()), 1)
        self.assertIn('venue=okx status=OnMaintenance', self.warnings()[0])
