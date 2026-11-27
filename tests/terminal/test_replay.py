"""The staging lifecycle, the redaction patterns terminal/replay.py still holds, and the removal of the production
snapshot and its staging replay (2026-11-09).

Proves: staging records activity only on authenticated non-health requests and exits cleanly (code 0) after the idle
window, with no minimum lease before that can happen; STAGING_PUBLIC=1 (honored only under STAGING=1) drops the
dashboard login without touching /api/inbox; the redaction patterns lab/core/notifications.py and the scheduler use run in
linear time; /api/snapshot, /api/replay and /replay.js are gone, and the old DESK_READ_TOKEN opens nothing.
"""
import base64
import contextlib
import http.client
import io
import json
import os
import threading
import time
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'terminal'))  # the service's own modules

import replay
import scheduler  # terminal/scheduler.py: the jobs moved there (#338)
import service
from tests import netguard  # importable: service puts the repo root on sys.path

netguard.install()

PASSWORD = 'fixture-password-with-32-characters'
BASIC = 'Basic ' + base64.b64encode(('desk:' + PASSWORD).encode()).decode()
OLD_READ = 'r' * 20 + 'READTOKENVALUE' + 'q' * 10  # a value the retired DESK_READ_TOKEN could have held (44 chars)
ANALYST = 'a' * 40
ORDER_UUID = '0f8a6b1e-8a7c-4d2e-9b1a-2c3d4e5f6a7b'


class Server:
    """service.Handler on a loopback port."""

    def __init__(self, handler=None):
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler or service.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join()

    def call(self, method, path, auth=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            h = dict(headers or {}, **({'Authorization': auth} if auth else {}))
            conn.request(method, path, body=b'{}' if method == 'POST' else None, headers=h)
            r = conn.getresponse()
            raw = r.read()
            body = json.loads(raw) if r.getheader('Content-Type', '').startswith('application/json') and raw else raw
            return r.status, body, r
        finally:
            conn.close()


class Base(unittest.TestCase):
    ENV = {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'DESK_ANALYST_TOKEN': ANALYST, 'STAGING': '', 'STAGING_PUBLIC': '',
           'DESK_COMMIT_SHA': 'feedbeef00112233'}

    def setUp(self):
        self.env = patch.dict(os.environ, self.ENV)
        self.env.start()
        self.addCleanup(self.env.stop)
        once = patch.object(scheduler, '_WORKER', None)  # start() runs one loop per process (#405): none leaks in (#496)
        once.start()
        self.addCleanup(once.stop)
        self.addCleanup(setattr, service, 'LIFECYCLE', None)


class Removed(Base):
    """The production snapshot route, the staging replay and its banner script were removed on 2026-11-09 (unused:
    staging never set REPLAY). Before, GET /api/snapshot with ``Bearer <DESK_READ_TOKEN>`` answered 200 with the
    sanitized balances, positions, fills and journal."""

    def test_the_snapshot_and_replay_routes_are_unknown_and_the_old_read_token_opens_nothing(self):
        with patch.dict(os.environ, {'DESK_READ_TOKEN': OLD_READ}), Server() as s:
            for path in ('/api/snapshot', '/api/replay', '/replay.js'):
                self.assertEqual(s.call('GET', path, 'Bearer ' + OLD_READ)[0], 401, path)  # a login is still required
                self.assertEqual(s.call('GET', path, BASIC)[0], 404, path)  # and behind it the route does not exist
            self.assertEqual(s.call('GET', '/api/system', 'Bearer ' + OLD_READ)[0], 401)
        self.assertFalse(hasattr(service, 'REPLAY') or hasattr(service, 'snapshot_bundle') or hasattr(replay, 'Replay'))

    def test_the_staging_page_loads_no_replay_script(self):
        html = (service.STATIC / 'index.html').read_bytes()
        with patch.dict(os.environ, {'STAGING': '1', 'REPLAY': '1'}):
            page = service.staging_page(html).decode()
        self.assertIn('staging-banner', page)
        self.assertNotIn('replay', page.lower())


class RedactionPatterns(unittest.TestCase):
    """The patterns lab/core/notifications.py ``clean_text`` and the scheduler's job-error scrub redact with."""

    def test_ids_auth_values_and_emails_are_found(self):
        text = f'order {ORDER_UUID} acct PA3XYZ12345 Bearer abcdefghijkl123 to alice@example.com id 9876543210123456789'
        for pattern in (replay.UUID, replay.ALPACA_ACCOUNT, replay.AUTH_VALUE, replay.LONG_DIGITS):
            text = pattern.sub(replay.REDACTED, text)
        text = replay.EMAIL.sub(lambda m: replay.REDACTED if m.group('email') is not None else m.group(0), text)
        self.assertEqual(text, 'order [redacted] acct [redacted] [redacted] to [redacted] id [redacted]')
        self.assertIsNone(replay.ALPACA_ACCOUNT.search('PATH261016C00015000'))  # an OCC options symbol is not an account

    def test_env_secrets_reads_secret_named_values_longest_first(self):
        nested = json.dumps({'secret': 's' * 12})  # 26 characters
        env = {'X_API_KEY': 'k' * 10, 'DESK_ANALYST_TOKEN': 'a' * 21, 'APP_SECRET_JSON': nested, 'PORT': '80808080',
               'SHORT_TOKEN': 'abc', 'GCP_CREDENTIAL': '{"key": "' + 'c' * 9 + '"}'}
        self.assertEqual(replay.env_secrets(env), [nested, 'a' * 21, '{"key": "' + 'c' * 9 + '"}', 's' * 12, 'k' * 10, 'c' * 9])

    def test_the_id_rules_run_in_linear_time(self):
        """#424/#439 review: without word boundaries every position can start a match; the UUID rule's look-behind, the
        account rule's bounded look-ahead and the email rule's run fallback keep each rule linear. Bound: each
        40,000-character adversarial run takes under 0.5 s through each rule and through ``clean_text``."""
        from lab.core import notifications
        n = 40_000
        runs = {'hex': 'a' * n, 'HEX': 'F' * n, 'digits': '7' * n, 'PAPA': 'PA' * (n // 2) + '9', 'PA3': 'PA3' * (n // 3),
                'hex8-': 'aaaaaaaa-' * (n // 9), 'uuid without tail': 'aaaaaaaa-aaaa-aaaa-aaaa-' * (n // 24),
                'Token': 'Token ' * (n // 6), 'word': 'b' * n, 'dotted': 'a.' * (n // 2), 'word@': 'b' * n + '@',
                'dotted@': 'a.' * (n // 2) + '@x', 'domain': 'x@' + 'a.' * (n // 2), 'hyphens': 'x@' + 'a-' * (n // 2),
                '@a': '@a' * (n // 2), 'emails': 'a@b.co7' * (n // 7), 'domain PA': 'x@y.' + 'PA' * (n // 2),
                'uuids': ORDER_UUID * (n // 36), 'account uuids': ('PA3XYZ12345' + ORDER_UUID) * (n // 47), 'PA1': 'PA1' + 'A' * n,
                'options': 'PATH261016C00015000' * (n // 19), 'schemes': 'Bearer abcdefghToken ' * (n // 21),
                'PA domain': 'x@y.S' + 'PA3' * (n // 3), 'PA labels': 'x@' + 'y.SPA1234567890' * (n // 15),
                'scheme ends': 'Bearer abcdefgBearer ' * (n // 21), 'scheme spaces': 'Bearer abcdefghToken' + ' ' * n + 'x',
                'pem': '-----BEGIN ' + 'x' * n}
        rules = {'uuid': replay.UUID, 'account': replay.ALPACA_ACCOUNT, 'auth': replay.AUTH_VALUE, 'email': replay.EMAIL,
                 'long digits': replay.LONG_DIGITS, 'pem': replay.PEM, 'clean_text': lambda t: notifications.clean_text(t, [])}
        for run, text in runs.items():
            for name, rule in rules.items():
                with self.subTest(run=run, rule=name):
                    t0 = time.perf_counter()
                    rule.sub('', text) if hasattr(rule, 'sub') else rule(text)
                    self.assertLess(time.perf_counter() - t0, 0.5)


class Lifecycle(Base):
    def test_idle_hours_no_minimum_lease(self):
        t0 = 1_000_000.0
        life = replay.Lifecycle(started=t0, idle=3 * 3600, clock=lambda: t0)
        self.assertTrue(life.active(t0 + 3 * 3600 - 1))
        self.assertFalse(life.active(t0 + 3 * 3600))
        life.touch(t0 + 3600)
        self.assertTrue(life.active(t0 + 4 * 3600 - 1))
        self.assertFalse(life.active(t0 + 4 * 3600))
        # No minimum lease (removed 2026-09-26, "no arbitrary waits"): a short idle window can already be inactive
        # right after starting, not held open for 30 minutes regardless. a preview deploy then an idle stop right away
        # now works because nothing floors this deadline at `started + 1800`.
        short = replay.Lifecycle(started=t0, idle=1, clock=lambda: t0)
        self.assertTrue(short.active(t0))
        self.assertFalse(short.active(t0 + 1))
        for value, hours in (('', 3.0), ('abc', 3.0), ('0', 3.0), ('-1', 3.0), ('1.5', 1.5)):
            self.assertEqual(replay.idle_hours({'STAGING_IDLE_HOURS': value}), hours, value)
        self.assertEqual(replay.idle_hours({}), 3.0)

    def test_only_authenticated_non_health_requests_count(self):
        service.LIFECYCLE = replay.Lifecycle()
        with patch.dict(service.Handler.API, {'/api/system': lambda: {}}), Server() as s:
            for method, path, auth in (('GET', '/healthz', None), ('GET', '/health', None), ('GET', '/api/system', None),
                                       ('GET', '/api/desk', 'Bearer ' + OLD_READ), ('POST', '/api/inbox?kind=x', None)):
                with patch.object(service, 'health', return_value={'ok': True}):
                    s.call(method, path, auth)
                self.assertIsNone(service.LIFECYCLE.last_activity, path)
            s.call('GET', '/api/system', BASIC)
            self.assertIsNotNone(service.LIFECYCLE.last_activity)
            service.LIFECYCLE.last_activity = None
            s.call('GET', '/api/system', 'Bearer ' + ANALYST)
            self.assertIsNotNone(service.LIFECYCLE.last_activity)

    def test_health_is_healthz_under_a_path_cloud_run_does_not_reserve(self):
        # #2371: Cloud Run's front end answers /healthz itself (404 from outside), so the staging preflight reads /health.
        with patch.object(service, 'health', return_value={'ok': True, 'orders': 'skipped: staging'}), Server() as s:
            alias, real = s.call('GET', '/health'), s.call('GET', '/healthz')
            self.assertEqual(alias[0], 200)
            self.assertEqual(alias[:2], real[:2])
            self.assertNotEqual(s.call('GET', '/health?x=1')[0], 200)  # as /healthz: no query

    def test_healthz_reports_the_lifecycle_on_staging_only(self):
        self.assertNotIn('lifecycle', service.health())
        service.LIFECYCLE = replay.Lifecycle()
        h = service.health()
        self.assertEqual(set(h['lifecycle']), {'started', 'uptime_s', 'last_activity', 'idle_hours', 'idle_exit_at'})
        self.assertNotIn('replay', h)

    def test_idle_watch_stops_the_scheduler_then_the_server(self):
        calls = []

        class FakeServer:
            def shutdown(self):
                calls.append('server')

        class Worker:
            def join(self, timeout):
                calls.append(('scheduler', stop.is_set()))
        stop = threading.Event()
        service.LIFECYCLE = replay.Lifecycle(started=0, idle=1, clock=time.time)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertTrue(service.idle_watch(FakeServer(), stop, Worker(), every=0.01))
        self.assertEqual(calls, [('scheduler', True), 'server'])
        self.assertIn('exit code 0', out.getvalue())
        stop2 = threading.Event()
        service.LIFECYCLE = replay.Lifecycle(idle=3600)  # active: keeps watching until stopped
        threading.Timer(0.05, stop2.set).start()
        self.assertFalse(service.idle_watch(FakeServer(), stop2, None, every=0.01))
        self.assertEqual(calls, [('scheduler', True), 'server'])

    def test_main_returns_cleanly_when_staging_goes_idle(self):
        """The process exits 0 (ON_FAILURE leaves it stopped): main() returns instead of raising."""
        with patch.dict(os.environ, {'STAGING': '1', 'STAGING_IDLE_HOURS': '0.00001', 'PORT': '0'}), \
                patch.object(service, 'DEV', True), patch.object(scheduler, 'DEV', True), \
                patch.object(service, 'IDLE_CHECK_SECONDS', 0.01), contextlib.redirect_stdout(io.StringIO()) as out:
            done = threading.Event()
            t = threading.Thread(target=lambda: (service.main(), done.set()), daemon=True)
            t.start()
            t.join(10)
        self.assertTrue(done.is_set(), 'main() did not return after the idle deadline')
        self.assertIn('STAGING idle', out.getvalue())

    def test_production_has_no_lifecycle_and_never_idles_out(self):
        with patch.dict(os.environ, {'STAGING': '', 'PORT': '0'}), patch.object(service, 'DEV', True), \
                patch.object(scheduler, 'DEV', True), patch.object(service, 'ThreadingHTTPServer') as server, \
                contextlib.redirect_stdout(io.StringIO()):
            server.return_value.serve_forever.side_effect = lambda: None
            service.main()
        self.assertIsNone(service.LIFECYCLE)


class StagingPublic(Base):
    """STAGING_PUBLIC=1, honored only under STAGING=1 (lab.trading.safety.staging()): the owner's 2026-09-26 decision to drop
    the dashboard login on the staging preview, whose own data holds no account keys and no account balances.
    /api/inbox keeps the analyst token; production is unaffected (docs/operations/staging.md)."""

    def test_serves_the_dashboard_and_api_without_auth_only_under_staging(self):
        with patch.dict(service.Handler.API, {'/api/system': lambda: {'ok': 1}}):
            with patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '1'}), Server() as s:
                self.assertEqual(s.call('GET', '/')[0], 200)
                self.assertEqual(s.call('GET', '/api/system')[0], 200)  # no Authorization header at all
            with patch.dict(os.environ, {'STAGING_PUBLIC': '1', 'STAGING': ''}), Server() as s:  # production: ignored
                self.assertEqual(s.call('GET', '/v2.html')[0], 303)  # to /login (#510); signed-out / is the intro (#3153)
                self.assertEqual(s.call('GET', '/api/system')[0], 401)

    def test_inbox_keeps_its_own_token(self):
        with patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '1'}), Server() as s:
            self.assertEqual(s.call('POST', '/api/inbox?kind=ideas')[0], 401)  # no analyst token on the request

    def test_counts_any_non_health_request_as_activity(self):
        service.LIFECYCLE = replay.Lifecycle()
        with patch.dict(service.Handler.API, {'/api/system': lambda: {'ok': 1}}), \
                patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '1'}), \
                patch.object(service, 'health', return_value={'ok': True}), Server() as s:
            s.call('GET', '/healthz')
            s.call('GET', '/health')  # the alias Cloud Run's front end lets through (#2371)
            self.assertIsNone(service.LIFECYCLE.last_activity)
            s.call('GET', '/api/system')  # unauthenticated, but now counts
            self.assertIsNotNone(service.LIFECYCLE.last_activity)

    def test_password_length_requirement_is_skipped_only_under_staging(self):
        with patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': 'short', 'STAGING_PUBLIC': '1', 'STAGING': ''}), \
                patch.object(service, 'DEV', False):
            with self.assertRaisesRegex(RuntimeError, 'dashboard_authentication_required'):
                service.main()
        # STAGING=1 + STAGING_PUBLIC=1: the password gate is skipped and main() reaches the server start (mocked
        # past the persistent-volume check, which is unrelated to this flag) instead of raising.
        with patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': 'short', 'STAGING_PUBLIC': '1', 'STAGING': '1',
                                     'DESK_PAUSE': '1', 'PORT': '0'}), \
                patch.object(service, 'DEV', False), patch.object(scheduler, 'DEV', False), \
                patch('pathlib.Path.read_text', return_value=f'x {scheduler.DATA} ext4 rw 0 0\n'), \
                patch.object(service, 'ThreadingHTTPServer') as server, contextlib.redirect_stdout(io.StringIO()) as out:
            server.return_value.serve_forever.side_effect = lambda: None
            service.main()
        self.assertIn('DESK_PAUSE=1: the scheduler is not started', out.getvalue())  # not a loop another test left (#496)

    def test_logs_when_ignored_outside_staging(self):
        with patch.dict(os.environ, {'STAGING_PUBLIC': '1', 'STAGING': '', 'PORT': '0'}), \
                patch.object(service, 'DEV', True), patch.object(scheduler, 'DEV', True), \
                patch.object(service, 'ThreadingHTTPServer') as server, contextlib.redirect_stdout(io.StringIO()) as out:
            server.return_value.serve_forever.side_effect = lambda: None
            service.main()
        self.assertIn('STAGING_PUBLIC=1 ignored', out.getvalue())

    def test_banner_says_public_preview_only_when_the_flag_is_on(self):
        html = (service.STATIC / 'index.html').read_bytes()
        with patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '1', 'DESK_COMMIT_SHA': 'abcdef1234'}):
            page = service.staging_page(html).decode()
        self.assertIn('public preview, no login', page.lower())
        with patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '', 'DESK_COMMIT_SHA': 'abcdef1234'}):
            page = service.staging_page(html).decode()
        self.assertNotIn('public preview', page.lower())


if __name__ == '__main__':
    unittest.main()
