"""#454: the service's hourly ``alerts`` job (terminal/scheduler.py ``alerts_job``) runs ops/jobs/alerts.py in-process.

No network: urllib is mocked at ``OpenerDirector.open``, which both the loopback reads (alerts.PRODUCTION) and the
GitHub calls (urllib.request.urlopen) go through, and tests/netguard.py refuses anything else. The tests pin that the
job is a logged no-op without ALERTS_GITHUB_TOKEN; that it reads only its own API over loopback, GET only, with its own
token, and reconciles only the in-service classes; that a slow check never holds up ``run_job``; and that neither token
reaches a log line, an error, job health or /healthz.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402
import service  # noqa: E402
from lab.core import activity  # noqa: E402
from tests import fsguard  # noqa: E402

# Every lab module that keeps LAB_LIVE_DIR from its import, imported now: the position tests patch LAB_LIVE_DIR to their
# own store, and /healthz and the routine sources (service.health, service.sources) would import them inside that patch.
fsguard.pin_live_paths()

ANALYST = 'analyst-SECRET-' + 'a' * 32
GITHUB = 'github_pat_SECRET_0123456789'
PORT = '18454'
LOOPBACK = f'http://127.0.0.1:{PORT}'
ISSUES = f'https://api.github.com/repos/{scheduler.alerts_module().REPO}'
USER = 'https://api.github.com/user'
MACHINE = 'desk-alerts-machine'  # an invented machine-user login: the token's account in these tests


def fresh_runner():
    """A new ``_ALERTS_RUN`` for one test: the same runner as the scheduler's, with no run in flight."""
    return scheduler.Background('alerts', still_running=scheduler._ALERTS_RUN.still_running)


class Response:
    def __init__(self, status, body):
        self.status, self._raw = status, json.dumps(body).encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def payloads():
    """The service's own API, minimal: one failing job (a ``jobs`` alert), /healthz not ok (a ``healthz`` alert, which is
    the workflow's class), everything else clear."""
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    return {
        '/healthz': {'ok': False, 'heartbeat': now, 'alerts_last_run': None, 'crypto_session': None},
        '/api/system': {'sources': [
            {'name': 'Trade ledger sync', 'job': 'ledger', 'status': 'error', 'error': 'HTTPError: 500', 'updatedAt': now,
             'cadence': 'every 5 min'},
            {'name': 'Production alerts (ops/jobs/alerts.py, GitHub issues)', 'job': 'alerts', 'status': 'error',
             'error': 'HTTPError HTTP 502: the alerts check failed', 'updatedAt': now, 'cadence': 'every 60 min'}],
            'resources': {'uptime_hours': 5.0}, 'marketdata': {'health': [], 'fill_record': {'on': True}}},
        '/api/desk': {'alphas': [], 'venues': [], 'accounts': {}},
        '/api/list': {'items': [], 'more': False},
    }


class AlertsJob(unittest.TestCase):
    def setUp(self):
        for p in (patch.dict(scheduler._ALERTS, off=None, identity=None),
                  patch.dict(scheduler.JOBS['alerts'], value=None, at=None, error=None, seconds=None, runs=0, running=None),
                  patch.object(scheduler, '_ALERTS_RUN', fresh_runner()),
                  patch.dict(scheduler._JOB_ERRORS, clear=True),
                  patch.dict(os.environ, {'ALERTS_GITHUB_TOKEN': GITHUB, 'DESK_ANALYST_TOKEN': ANALYST, 'PORT': PORT,
                                          'STAGING': ''}),
                  patch.object(scheduler, 'ALERTS_WAIT', 10.0)):
            p.start()
            self.addCleanup(p.stop)
        for name in ('ALERTS_NOTIFY', 'DESK_PAUSE'):  # restored by the environment patch above
            os.environ.pop(name, None)
        self.activity = []
        log = patch('lab.core.activity.log', side_effect=lambda *a, **k: self.activity.append(a))
        log.start()
        self.addCleanup(log.stop)
        self.requests, self.pages, self.broken = [], payloads(), None
        self.login, self.created, self.other_events = MACHINE, [], []

    def open(self, opener, req, data=None, timeout=None):
        """urllib, mocked: the service's API on loopback and GitHub's issues API; nothing else is reachable.
        ``self.broken`` (method, url prefix, exception) makes the matching request raise. The activity list is what
        this test's jobs logged (``self.activity``) plus ``self.other_events``; GET /user answers ``self.login``."""
        url, method = req.full_url, req.get_method()
        self.requests.append((method, url, req.get_header('Authorization'), timeout))
        if self.broken and method == self.broken[0] and url.startswith(self.broken[1]):
            raise self.broken[2]
        if url.startswith(LOOPBACK + '/api/list'):
            now = datetime.now(timezone.utc).isoformat(timespec='seconds')
            logged = [{'id': f'logged-{i}', 'at': now, 'kind': a[0], 'message': a[1]} for i, a in enumerate(self.activity)]
            return Response(200, {'items': logged + self.other_events, 'more': False})
        if url.startswith(LOOPBACK):
            return Response(200, self.pages[url[len(LOOPBACK):].split('?')[0]])
        if url == USER:
            if isinstance(self.login, Exception):
                raise self.login
            return Response(200, {'login': self.login})
        if url.startswith(ISSUES + '/issues?'):  # the alert issues, and the open issues a create checks first
            return Response(200, [])
        if url == ISSUES + '/labels':
            return Response(201, {})
        if url == ISSUES + '/issues' and method == 'POST':
            body = json.loads(req.data)
            self.created.append(body)
            return Response(201, {'number': 900, 'state': 'open', 'title': body['title'], 'body': body['body'],
                                  'labels': [{'name': n} for n in body['labels']]})
        raise AssertionError(f'unexpected request {method} {url}')

    def run_job(self):
        out = io.StringIO()
        with patch('urllib.request.OpenerDirector.open', autospec=True, side_effect=self.open), redirect_stdout(out):
            scheduler.run_job('alerts', scheduler.alerts_job)
            thread = scheduler._ALERTS_RUN.thread
            if thread is not None:
                thread.join(10)
        return out.getvalue()

    def row(self):
        return next(s for s in service.sources() if s.get('job') == 'alerts')

    def assertNoToken(self, *texts):
        blob = '\n'.join(texts) + json.dumps([scheduler.JOBS['alerts'], self.row(), service.health(), self.activity],
                                             default=str)
        for token in (ANALYST, GITHUB, 'SECRET'):
            self.assertNotIn(token, blob)

    # ------------------------------------------------------------------ disabled

    def test_without_the_token_the_job_is_disabled_and_does_nothing_else(self):
        with patch.dict(os.environ, {'ALERTS_GITHUB_TOKEN': '  '}), \
                patch.object(scheduler, 'alerts_module', side_effect=AssertionError('not even loaded')):
            first = self.run_job()
            second = self.run_job()
            # the row reads the environment (scheduler.alerts_disabled), as the process does all its life
            self.assertEqual((self.row()['status'], self.row()['error']), ('disabled', 'disabled: ALERTS_GITHUB_TOKEN not set'))
        self.assertEqual(self.requests, [], 'no read, no GitHub call')
        self.assertIsNone(scheduler._ALERTS_RUN.thread, 'no thread started')
        self.assertEqual(scheduler.JOBS['alerts']['value'], {'disabled': 'ALERTS_GITHUB_TOKEN not set'})
        self.assertIsNone(scheduler.JOBS['alerts']['error'])
        self.assertIsNone(service.health()['alerts_last_run'])
        self.assertEqual(first, 'alerts: disabled: ALERTS_GITHUB_TOKEN not set; the alerts workflow runs the full check\n')
        self.assertEqual(second, '', 'logged once per process, not every hour')
        self.assertEqual(self.activity, [], 'no error event: disabled is not a failure')

    def test_staging_and_a_missing_analyst_token_disable_it_too(self):
        for env, why in (({'STAGING': '1'}, 'staging preview (production alerts only)'),
                         ({'DESK_ANALYST_TOKEN': 'short'}, 'DESK_ANALYST_TOKEN not set')):
            with self.subTest(why=why), patch.dict(os.environ, env), patch.dict(scheduler._ALERTS, off=None):
                self.run_job()
                self.assertEqual(scheduler.JOBS['alerts']['value'], {'disabled': why})
        self.assertEqual(self.requests, [])

    # ------------------------------------------------------------------ enabled

    def test_it_reads_its_own_api_over_loopback_and_reconciles_only_the_in_service_classes(self):
        stdout = self.run_job()
        reads = [r for r in self.requests if r[1].startswith(LOOPBACK)]
        self.assertEqual([r[1][len(LOOPBACK):].split('?')[0] for r in reads], ['/healthz', '/api/system', '/api/desk', '/api/list'])
        self.assertEqual({(m, auth) for m, url, auth, _ in reads if url != LOOPBACK + '/healthz'}, {('GET', 'Bearer ' + ANALYST)})
        self.assertIsNone(reads[0][2], '/healthz is read without the token')
        github = [r for r in self.requests if not r[1].startswith(LOOPBACK)]
        self.assertTrue(github and all(r[1].startswith((ISSUES + '/', USER)) and r[2] == 'Bearer ' + GITHUB for r in github),
                        github)
        self.assertEqual([r[1] for r in github].count(USER), 1, "the token's account, asked once")
        self.assertTrue(all(timeout and timeout <= 25 for *_, timeout in self.requests), 'every request has a socket timeout')
        self.assertIn('alerts: jobs: create: Trade ledger sync: failing (HTTPError HTTP 500), last run', stdout)
        self.assertNotIn('healthz: create', stdout, "/healthz is the workflow's class, never the service's")
        self.assertNotIn('Production alerts', stdout.split('jobs: create')[1].split('\n')[0], 'judged by alerts-stale only')
        self.assertEqual([r[0] for r in github].count('POST'), 3, 'two labels and one issue')
        job = scheduler.JOBS['alerts']
        self.assertEqual((job['error'], job['value']), (None, {'changes': 1, 'failed': []}))
        self.assertTrue(scheduler.alerts_last_run())
        self.assertEqual(service.health()['alerts_last_run'], scheduler.alerts_last_run())
        self.assertEqual(self.row()['status'], 'fresh')
        self.assertNoToken(stdout)

    def test_a_failure_is_recorded_by_class_and_never_carries_a_token(self):
        leaks = [  # (request, its failure, the recorded error): messages a real failure can carry, the token included
            (('GET', ISSUES + '/issues?'), ValueError(f"Invalid header value b'Bearer {GITHUB}\\n'"),  # http.client's
             'ValueError: the alerts check failed'),
            (('GET', ISSUES + '/issues?'), urllib.error.HTTPError(ISSUES, 401, f'Bad credentials {GITHUB}', {}, None),
             'HTTPError HTTP 401: the alerts check failed'),
            (('GET', LOOPBACK + '/api/system'), urllib.error.HTTPError(LOOPBACK, 401, f'no: Bearer {ANALYST}', {}, None),
             None),  # its own API refused: the api class fires, and the run itself succeeds
        ]
        for (method, prefix), exc, error in leaks:
            with self.subTest(error or 'loopback 401'), patch.object(scheduler, '_ALERTS_RUN', fresh_runner()):
                self.broken = (method, prefix, exc)
                stdout = self.run_job()
                self.assertEqual(scheduler.JOBS['alerts']['error'], error)
                if error:
                    self.assertIsNone(scheduler.alerts_last_run(), 'a failed run is not a good run')
                    self.assertEqual(self.row()['status'], 'error')
                else:
                    self.assertIn('alerts: api: create: /api/system unreadable (HTTP 401)', stdout)
                self.assertNoToken(stdout)
        self.assertTrue(any('alerts failed: ValueError' in a[1] for a in self.activity), self.activity)

    def test_a_github_write_failure_is_a_failed_run(self):
        self.broken = ('POST', ISSUES + '/issues', urllib.error.HTTPError(ISSUES, 502, f'Bad gateway {GITHUB}', {}, None))
        stdout = self.run_job()
        self.assertIn('::error::jobs: GitHub call failed (HTTPError HTTP 502)', stdout)
        self.assertEqual(scheduler.JOBS['alerts']['error'], 'GitHubError: GitHub calls failed for jobs')
        self.assertIsNone(scheduler.alerts_last_run())
        self.assertNoToken(stdout)

    # ------------------------------------------------------------------ the thread

    def test_a_slow_check_never_blocks_run_job_and_never_runs_twice(self):
        release, calls = threading.Event(), []

        def slow(*args, **kw):
            calls.append(args[1:4])
            release.wait(10)
            return {'code': 0, 'done': [], 'failed': []}
        with patch.object(scheduler.alerts_module(), 'run', side_effect=slow), patch.object(scheduler, 'ALERTS_WAIT', 0.05), \
                patch('urllib.request.OpenerDirector.open', autospec=True, side_effect=self.open), redirect_stdout(io.StringIO()):
            started = time.monotonic()
            scheduler.run_job('alerts', scheduler.alerts_job)
            self.assertLess(time.monotonic() - started, 1.0, 'the scheduler moved on after ALERTS_WAIT')
            job = scheduler.JOBS['alerts']
            self.assertEqual((job['value'], job['error'], self.row()['status']), (None, None, 'running'))
            self.assertTrue(job['running'], 'the run in flight, and when it started')
            thread = scheduler._ALERTS_RUN.thread
            self.assertEqual((thread.name, thread.daemon, thread.is_alive()), ('alerts', True, True))
            scheduler.run_job('alerts', scheduler.alerts_job)  # the next call while it still runs: a failure, no 2nd run
            self.assertIn('StillRunning: the alerts check started', scheduler.JOBS['alerts']['error'])
            self.assertEqual(len(calls), 1)
            self.assertIsNone(scheduler.alerts_last_run())
            release.set()
            thread.join(5)
        self.assertEqual(calls[0], (scheduler.alerts_module().REPO, ANALYST, GITHUB))
        self.assertEqual((scheduler.JOBS['alerts']['error'], scheduler.JOBS['alerts']['value']), (None, {'changes': 0, 'failed': []}))
        self.assertTrue(scheduler.alerts_last_run(), 'the thread records its own good run')

    def test_a_slow_failure_is_the_jobs_error_only_and_the_next_good_run_opens_nothing_for_it(self):
        """QA #514 M2: a failure after ALERTS_WAIT is published when it ends (the job's error and one activity line, as
        for a quick one, #536); the next good run opens no activity-errors issue for it."""
        release = threading.Event()

        def slow(*args, **kw):
            release.wait(10)
            raise urllib.error.HTTPError(ISSUES, 502, f'Bad gateway {GITHUB}', {}, None)
        with patch.object(scheduler.alerts_module(), 'run', side_effect=slow), patch.object(scheduler, 'ALERTS_WAIT', 0.05), \
                patch('urllib.request.OpenerDirector.open', autospec=True, side_effect=self.open), redirect_stdout(io.StringIO()):
            scheduler.run_job('alerts', scheduler.alerts_job)
            release.set()
            scheduler._ALERTS_RUN.thread.join(5)
        self.assertEqual((scheduler.JOBS['alerts']['error'], self.row()['status']),
                         ('HTTPError HTTP 502: the alerts check failed', 'error'))
        self.assertEqual([a[:2] for a in self.activity], [('error', 'alerts failed: HTTPError HTTP 502: the alerts check failed')],
                         'logged when it ends, like a quick failure')
        stdout = self.run_job()
        self.assertIn('alerts:   activity-errors: 0 error events in the last 150 min', stdout)
        self.assertNotIn('activity-errors: create', stdout)
        self.assertEqual(self.row()['status'], 'fresh')

    def test_a_quick_failure_then_a_good_run_opens_no_activity_errors_issue(self):
        """QA #514 M2: a failure within ALERTS_WAIT reaches run_job's activity line ('alerts failed: ...'). The next good
        run reads it back, and it must not open activity-errors about the job itself: alerts-stale judges the job, as
        for a slow failure. At 3ae88e5 it did (a quick failure opened an issue, a slow one none)."""
        self.broken = ('GET', ISSUES + '/issues?', urllib.error.HTTPError(ISSUES, 502, 'Bad gateway', {}, None))
        self.run_job()
        self.assertEqual(self.row()['status'], 'error')
        self.assertEqual([a[:2] for a in self.activity], [('error', 'alerts failed: HTTPError HTTP 502: the alerts check failed')])
        self.broken = None
        self.other_events = [{'id': 'other', 'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'kind': 'error',
                              'message': 'hedge failed: HTTPError: 500 (repeated 2× since last reported)'}]  # another job's error counts
        stdout = self.run_job()
        self.assertIn('alerts:   activity-errors: 1 error events in the last 150 min\n    - hedge: HTTPError HTTP 500: 3×\n',
                      stdout)
        activity_issue = next(c for c in self.created if c['title'] == '[alert] Error events in the activity log')
        self.assertIn('\n- hedge: HTTPError HTTP 500: 3×', activity_issue['body'])
        self.assertNotIn('- alerts:', activity_issue['body'])
        self.assertEqual(self.row()['status'], 'fresh')

    # ------------------------------------------------------------------ the /api/system row and the watchdog

    def watchdog(self, uptime_hours):
        """The alerts workflow's --watchdog run (a dry run) against this process's own /healthz and /api/system."""
        lines, alerts = [], scheduler.alerts_module()
        self.pages['/healthz'] = json.loads(json.dumps(service.health(), default=str))
        self.pages['/api/system'] = {'sources': service.sources(), 'resources': {'uptime_hours': uptime_hours},
                                     'marketdata': {'health': [], 'fill_record': {'on': True}}}
        self.requests = []
        with patch('urllib.request.OpenerDirector.open', autospec=True, side_effect=self.open):
            alerts.run(LOOPBACK, alerts.REPO, ANALYST, None, dry_run=True, watchdog=True, log=lines.append)
        return lines, [r[1][len(LOOPBACK):].split('?')[0] for r in self.requests]

    def test_the_row_is_disabled_from_the_start_so_the_watchdog_runs_the_full_check(self):
        """QA #514 M3: before the scheduler's first pass reaches the job, and all along under DESK_PAUSE=1, the row was
        'missing'. The watchdog read that as a deploy's first run pending: it left the service's classes unchecked,
        then opened a false alerts-stale ("no good run since the restart") at 90 min. The row is 'disabled' from the
        process start now, read from the environment."""
        for env, why in (({'ALERTS_GITHUB_TOKEN': ''}, 'ALERTS_GITHUB_TOKEN not set'),
                         ({'DESK_PAUSE': '1'}, 'DESK_PAUSE=1: the scheduler is not running')):
            with self.subTest(why), patch.dict(os.environ, env):
                self.assertIsNone(scheduler.JOBS['alerts']['at'], 'the job has not run')
                self.assertEqual((self.row()['status'], self.row()['error']), ('disabled', f'disabled: {why}'))
                for hours in (0.1, 3.0):  # just after the start, and long after it (no alerts-stale)
                    lines, reads = self.watchdog(hours)
                    self.assertEqual(lines[0], f"in-service alerts job: disabled: {why}: full check, reported in the "
                                               "workflow's watchdog issue")
                    self.assertEqual(reads, ['/healthz', '/api/system', '/api/desk', '/api/list'])
                    self.assertIn('  alerts-stale: clear', lines)
        # With the token set, a process whose job has not run yet is a deploy: the service owns its classes (intended).
        self.assertEqual(self.row()['status'], 'missing')
        lines, reads = self.watchdog(0.1)
        self.assertTrue(lines[0].endswith('first run pending: the service owns its classes; the workflow checks only healthz, '
                                          'alerts-stale'), lines[0])
        self.assertEqual(reads, ['/healthz', '/api/system'])

    # ------------------------------------------------------------------ issue text and delivery

    def test_secret_environment_values_never_reach_an_issue_or_a_log_line(self):
        """QA #514 SEC-4: issue text only masks digits, so a secret in an activity message or a strategy name reached
        GitHub and the logs, split by the mask. The service's path redacts every secret-named environment value
        (terminal/replay.py env_secrets) in the read itself, before anything is masked or folded."""
        secret = 'kid7INVENTED4value'
        self.pages['/api/desk']['alphas'] = [{'id': 'a1', 'name': f'alpha {secret}', 'state': 'FAILING'}]
        self.other_events = [{'id': 'k1', 'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'kind': 'error',
                              'message': f'Kalshi demo key {secret} rejected (repeated 2× since last reported)'}]
        with patch.dict(os.environ, {'KALSHI_DEMO_KEY_ID': secret}):
            stdout = self.run_job()
        text = stdout + json.dumps(self.created)
        self.assertIn('alpha [redacted]: kill rule latched', text)
        self.assertIn('Kalshi demo key [redacted] rejected', text)
        self.assertEqual(len(self.created), 3, 'jobs, activity-errors and kill-rule')
        for part in (secret, 'INVENTED'):
            self.assertNotIn(part, text)
        self.assertNoToken(stdout)

    def test_new_issues_mention_alerts_notify_unless_the_token_is_that_account(self):
        """QA #514 SEC-1: GitHub notifies nobody of their own activity, a mention of themselves included. The job asks
        GitHub for its token's account (GET /user) and @-mentions ALERTS_NOTIFY (default example-user) in a new issue
        only when they differ; an unknown account still mentions (harmless), an invalid login mentions nobody."""
        denied = urllib.error.HTTPError(USER, 403, f'Resource not accessible {GITHUB}', {}, None)
        cases = [({}, MACHINE, 'example-user', 1), ({'ALERTS_NOTIFY': ' someone-else '}, MACHINE, 'someone-else', 1),
                 ({}, 'Example-User', None, 1),  # the owner's own token: no mention
                 ({}, denied, 'example-user', 1), ({'ALERTS_NOTIFY': 'not a login'}, MACHINE, None, 0)]
        outs = []
        for env, login, mention, asked in cases:
            with self.subTest(env=env, login=str(login)), patch.dict(os.environ, env), \
                    patch.dict(scheduler._ALERTS, identity=None):
                self.login, self.created, self.requests = login, [], []
                stdout = self.run_job()
                outs.append(stdout)
                body = self.created[0]['body']
                if mention:
                    self.assertIn(f'\ncc @{mention}\n', body)
                else:
                    self.assertNotIn('cc @', body)
                self.assertEqual([r[1] for r in self.requests].count(USER), asked)
                self.assertNoToken(stdout)
        self.assertIn(f'alerts: issues are written as {MACHINE}; new and reopened ones mention @example-user\n', outs[0])
        self.assertIn('alerts: issues are written as Example-User; no mention (the same account: GitHub notifies nobody of '
                      'their own activity)\n', outs[2])
        self.assertIn('alerts: ALERTS_NOTIFY is not a GitHub login: the issues mention nobody\n', outs[4])

    def test_the_tokens_account_is_asked_once_per_process_and_again_only_after_a_failure(self):
        self.login = urllib.error.HTTPError(USER, 502, 'Bad gateway', {}, None)
        first = self.run_job()
        self.assertIn("alerts: the token's account is unknown (HTTPError HTTP 502)", first)
        self.login = MACHINE
        second, third = self.run_job(), self.run_job()
        self.assertEqual([r[1] for r in self.requests].count(USER), 2)
        self.assertIn(f'alerts: issues are written as {MACHINE}', second)
        self.assertNotIn('issues are written as', third)

    # ------------------------------------------------------------------ critical position incidents (critic round 3)

    def position_store(self):
        """A notification store in its own LAB_LIVE_DIR holding one critical position incident (crypto-trend's ETH/USD
        mark through its minute stop for STOP_UNFIRED: the stop did not fire, #2214) and two actionable ones (through on
        two reads; crypto-trend-basket's model-NAV drawdown past 50% and 80% of its kill), written by
        lab.core.notifications.refresh from JOBS copies, as the service's notifications job writes it."""
        from lab.accounting import ledger
        from lab.core import notifications
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        live, now = Path(tmp.name), datetime.now(timezone.utc).replace(microsecond=0)
        sleeves = {'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'nav': 0.79, 'peak': 1.0,
                                           'updated': now.isoformat(), 'notional': {}},
                   'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'notional': {'ETH/USD': 4859.51}}}
        stops = {'crypto-trend': {'ETH/USD': {'stop': 2490.64, 'blocked': False,
                                              'rule': '2×ATR stop, checked every minute'}}}
        eth = {'symbol': 'ETHUSD', 'asset_class': 'crypto', 'qty': 2.0, 'side': 'long', 'current_price': 2466.0,
               'unrealized_intraday_pl': 0.0}
        kills = ({'crypto-trend': {'tier': 'incubation', 'kill': -0.25},
                  'crypto-trend-basket': {'tier': 'incubation', 'kill': -0.25}}, -0.25)
        # Whole reads: the kill estimate's fill ledger reads no fill since the NAV point (an unread ledger leaves the
        # estimate unjudged, which the issue's item would then name; review of #726, #735).
        with patch.object(ledger, 'sleeve_fills', create=True, return_value=[]):
            for minutes in (16, 15, 0):  # two reads through the stop, then still through 15 minutes on
                at = now - timedelta(minutes=minutes)
                jobs = {'account': {'value': {'configured': True, 'account': {'status': 'current'}, 'positions': [eth],
                                              'sleeves': sleeves, 'stops': stops}, 'at': at.isoformat(), 'error': None}}
                notifications.refresh(jobs, live_dir=live, store_dir=live / 'notifications', now=at,
                                      service_env='production', fence_reader=lambda _: None, kill_rules=lambda: kills)
        env = patch.dict(os.environ, {'LAB_LIVE_DIR': str(live)})  # where the job's process reads its store
        env.start()
        self.addCleanup(env.stop)

    def test_without_the_token_a_critical_position_incident_sends_nothing(self):
        self.position_store()
        [incident] = scheduler.alerts_module().local_positions()
        self.assertEqual((incident['type'], incident['key']), ('stop_through', 'pos:stop_through:unfired:ETHUSD:crypto-trend'))
        with patch.dict(os.environ, {'ALERTS_GITHUB_TOKEN': ''}):
            self.run_job()
            self.assertEqual((self.row()['status'], self.row()['error']), ('disabled', 'disabled: ALERTS_GITHUB_TOKEN not set'))
        self.assertEqual(self.requests, [], 'nothing read, nothing sent')
        self.assertEqual(scheduler.JOBS['alerts']['value'], {'disabled': 'ALERTS_GITHUB_TOKEN not set'})

    def test_a_critical_position_incident_opens_the_position_issue(self):
        self.position_store()
        stdout = self.run_job()
        [issue] = [c for c in self.created if 'alert:position' in c['labels']]
        self.assertEqual(issue['labels'], ['alert', 'alert:position'])
        self.assertEqual(issue['title'], '[alert] Critical position condition: a minute stop that has not fired for 15 minutes')
        items = [line for line in issue['body'].split('\n') if line.startswith('- ')]
        self.assertEqual(len(items), 1, 'the critical incident only: the heads-ups are in the bell alone')
        self.assertIn("- stop_through: ETH/USD: mark 2,466.00 at or through crypto-trend's minute-checked stop 2,490.64 "
                      'since', items[0])
        self.assertIn('alerts: position: create', stdout)
        self.assertNoToken(stdout)



class FakeGitHub:
    """The issue calls ops/jobs/alerts.py makes (``GitHub``), in memory."""

    def __init__(self):
        self.issues, self.calls, self.comments = [], [], []

    def alert_issues(self):
        return json.loads(json.dumps(self.issues))

    def ensure_label(self, name, color, description):
        self.calls.append(('label', name))

    def create(self, title, body, labels):
        issue = {'number': 100 + len(self.issues), 'title': title, 'body': body, 'state': 'open',
                 'labels': [{'name': n} for n in labels]}
        self.issues.append(issue)
        self.calls.append(('create', issue['number']))
        return json.loads(json.dumps(issue))

    def update(self, number, **fields):
        next(i for i in self.issues if i['number'] == number).update(fields)
        self.calls.append(('update', number))

    def comment(self, number, body):
        self.comments.append(body)
        self.calls.append(('comment', number))


class PositionIssue(unittest.TestCase):
    """ops/jobs/alerts.py's ``position`` class (critic round 3, rank 3) against a fake GitHub client: the critical position
    incidents (lab/core/notifications.py ``position_alerts``) are items of one issue, one per incident key, so a repeat is
    never a second issue or a second notice; a new incident notifies at once, then at most once per 6 h; unknown changes
    nothing; it closes once clear, by the class rules. Only the service's job writes it."""
    NOW = datetime(2026, 10, 8, 15, tzinfo=timezone.utc)
    BTC = {'key': 'pos:stop_through:unfired:BTCUSD:crypto-trend', 'type': 'stop_through',
           'since': '2026-10-08T14:00:00+00:00',
           'text': "BTC/USD: mark 60,100.00 at or through crypto-trend's minute-checked stop 61,000.00 since 13:45 UTC, "
                   'and the stop has not fired in 15 min'}
    STOP = {'key': 'pos:stop_through:minute:ETHUSD:crypto-trend', 'type': 'stop_through', 'since': '2026-10-08T16:58:00+00:00',
            'text': "ETH/USD: mark 2,468.00 at or through crypto-trend's minute-checked stop 2,490.64 on 2 account reads, "
                    'and the stop has not fired'}

    def setUp(self):
        self.alerts, self.gh = scheduler.alerts_module(), FakeGitHub()

    def check(self, hours, incidents, writer='service'):
        a = self.alerts
        results = {c: a.UNKNOWN for c in a.CLASSES} | {'position': a.eval_position(incidents)}
        done, failed = a.reconcile(results, self.gh.alert_issues(), self.gh, self.NOW + timedelta(hours=hours),
                                   log=[].append, owned=a.OWNED[writer])
        self.assertEqual(failed, [])
        return [action for _, action in done]

    def test_one_issue_one_item_per_incident_and_one_notice_per_new_incident(self):
        self.assertEqual(self.check(0, [self.BTC]), ['create'])
        [issue] = self.gh.issues
        self.assertEqual([l['name'] for l in issue['labels']], ['alert', 'alert:position'])
        self.assertIn("- stop_through: BTC/USD: mark 60,100.00 at or through crypto-trend's minute-checked stop "
                      '61,000.00 since 13:45 UTC, and the stop has not fired in 15 min\n', issue['body'])
        self.assertEqual(self.check(1, [self.BTC]), ['update'], 'seen again: the body only, no notice')
        self.assertEqual(self.check(2, [self.BTC, self.STOP]), ['comment', 'update'], 'a new critical incident notifies')
        self.assertEqual(len(self.gh.comments), 1)
        self.assertIn('stop_through: ETH/USD: mark 2,468.00', self.gh.comments[0])
        self.assertNotIn('BTC/USD', self.gh.comments[0], 'only the new item')
        self.assertEqual(self.check(3, None), [], 'unknown (store unread or not fresh): nothing changes')
        self.assertEqual(self.check(4, [self.BTC, self.STOP]), ['update'])
        self.assertEqual(self.check(6, [self.BTC, self.STOP]), ['comment', 'update'], 'the first item, 6 h on')
        self.assertIn('BTC/USD', self.gh.comments[1])
        self.assertNotIn('ETH/USD', self.gh.comments[1])
        self.assertEqual(self.check(7, []), ['update'], 'clear: it closes only 6 h after its last notice')
        self.assertEqual(self.check(12, []), ['comment', 'close'])
        self.assertEqual([c for c in self.gh.calls if c[0] == 'create'], [('create', 100)], 'one issue throughout')

    def test_a_part_not_judged_is_named_on_each_item_and_is_no_new_notice(self):
        """Review of #726 (#735): an item served with the parts its read could not judge (``unjudged``) names them, so
        the issue never reads as the whole story while a critical incident is open; the body follows silently."""
        self.assertEqual(self.check(0, [self.STOP]), ['create'])
        self.assertEqual(self.check(1, [{**self.STOP, 'unjudged': ['marks', 'stops']}]), ['update'], 'no notice')
        [issue] = self.gh.issues
        self.assertIn("and the stop has not fired (the latest read could not judge a held coin's mark under a minute stop "
                      'and the stops in force, so another unfired stop would not be listed) (since 16:58 UTC)', issue['body'])
        self.assertEqual(self.check(2, [{**self.STOP, 'unjudged': []}]), ['update'])
        self.assertNotIn('could not judge', self.gh.issues[0]['body'])

    def test_the_item_note_names_only_parts_that_can_hide_an_unfired_stop(self):
        """#2342: since #2214 only an unfired minute stop opens this class, so its item note names the stop parts only
        (``UNJUDGED_PARTS`` equals lab/core/notifications.py ``STOP_PARTS``) and never says a kill there would be hidden."""
        from lab.core import notifications
        self.assertEqual(sorted(self.alerts.UNJUDGED_PARTS), sorted(notifications.STOP_PARTS))
        r = self.alerts.eval_position([{**self.STOP, 'unjudged': ['stops']}])
        [item] = r.items.values()
        self.assertIn('could not judge the stops in force, so another unfired stop would not be listed', item['text'])
        self.assertNotIn('critical condition', item['text'])

    def test_only_the_services_job_judges_or_writes_it(self):
        a = self.alerts
        self.assertIn('position', a.OWNED['service'])
        self.assertEqual(self.check(0, [self.BTC], writer='workflow'), [])
        self.assertEqual(self.gh.issues, [])
        watchdog = a.watchdog_result({c: a.FIRING({}) for c in a.IN_SERVICE} | {'position': a.eval_position([self.BTC])})
        self.assertEqual((watchdog.status, watchdog.carry), ('clear', ()), 'the workflow cannot read the store: no carry')
        asked = []

        def positions():
            asked.append(1)
            return [self.BTC]
        down = {'status': None, 'body': None, 'error': 'URLError'}
        snap = {'now': None, 'healthz': down, 'system': down, 'desk': down, 'activity': down}
        with patch.object(a, 'read_production', lambda *args, **kw: dict(snap)), patch.object(a, 'GitHub', lambda *_: self.gh):
            a.run('http://127.0.0.1:1', a.REPO, 'x' * 40, 'token', writer='workflow', log=[].append, now=self.NOW,
                  positions=positions)
            self.assertEqual(asked, [], 'the workflow never reads it')
            a.run('http://127.0.0.1:1', a.REPO, 'x' * 40, 'token', writer='service', log=[].append, now=self.NOW,
                  positions=positions)
        self.assertEqual(asked, [1])
        labelled = [i for i in self.gh.issues if {'name': 'alert:position'} in i['labels']]
        self.assertEqual([i['title'] for i in labelled],
                         ['[alert] Critical position condition: a minute stop that has not fired for 15 minutes'],
                         "one issue, written by the service's run only")

    def test_the_title_and_hint_name_the_unfired_stop_window_the_store_uses(self):  # #2338
        """ops/jobs/alerts.py imports nothing from lab at load (the workflow runs it bare), so its '15 minutes' is a copy of
        lab/core/notifications.py ``STOP_UNFIRED``: this keeps the two equal."""
        from lab.core import notifications
        minutes = f"{round(notifications.STOP_UNFIRED.total_seconds() / 60)} minutes"
        self.assertIn(minutes, self.alerts.CLASSES['position'])
        self.assertIn(minutes, self.alerts.HINTS['position'])

    def test_unreadable_or_malformed_incidents_are_unknown_never_clear(self):
        a = self.alerts
        self.assertEqual(a.eval_position(None).status, 'unknown')
        self.assertEqual(a.read_positions(lambda: None), {'status': None, 'body': None, 'error': 'not refreshed'})
        self.assertEqual(a.read_positions(lambda: 1 / 0)['error'], 'ZeroDivisionError')
        r = a.eval_position([{'key': 'k', 'type': 'Bad Type!', 'text': ' a   b ', 'since': 'nope'}, {'key': 1}, 'x'])
        self.assertEqual((r.status, r.items), ('firing', {'k': {'text': 'position: a b'}}))


TIMEOUT = 10  # a safety bound on every Event wait; no interleaving depends on it


class AlertsRace(unittest.TestCase):
    """#514 RISK175 (the audit's probes: scratchpad alerts-race-probes/, run against 1987ed7): ``alerts_job`` on #536's
    ``Background``, the one publisher of a run's record. Each interleaving is forced with Events and hooks, never a
    sleep: a run's ``alerts.run`` blocks on its gate until the test opens it, and the test finishes the run inside the
    window under test (after the job's pass returned or raised, before ``run_job`` publishes). Each asserts JOBS, the
    /api/system row, /healthz ``alerts_last_run`` and what the alerts workflow's handover rule (ops/jobs/alerts.py
    ``in_service``) would decide from them. The previous hourly run was good, 60 min ago."""

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.log = Path(tempfile.mkdtemp()) / 'activity.jsonl'
        self.prev = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(timespec='seconds')
        runner = fresh_runner()
        runner.ok_at = self.prev
        stack.enter_context(patch.object(activity, 'LOG', self.log))
        stack.enter_context(patch.dict(os.environ, {'ALERTS_GITHUB_TOKEN': GITHUB, 'DESK_ANALYST_TOKEN': ANALYST,
                                                    'PORT': PORT, 'STAGING': '', 'DESK_PAUSE': ''}))
        stack.enter_context(patch.dict(scheduler.JOBS['alerts'], value={'changes': 0, 'failed': []}, at=self.prev,
                                       error=None, seconds=1.2, runs=5, running=None))
        stack.enter_context(patch.object(scheduler, '_ALERTS_RUN', runner))
        stack.enter_context(patch.dict(scheduler._ALERTS, off=None, identity='desk-alerts-machine'))  # no GET /user
        stack.enter_context(patch.object(scheduler.alerts_module(), 'run', side_effect=self.work))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        self.err = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.gates = []
        self.addCleanup(self.release_all)

    # -- scripted runs

    def gate(self, outcome, open_=False):
        """One scripted ``alerts.run``: 'ok' (3 changes), 'partial' (a GitHub call failed for jobs) or an exception."""
        gate = {'outcome': outcome, 'go': threading.Event(), 'started': threading.Event(), 'thread': None}
        if open_:
            gate['go'].set()
        self.gates.append(gate)
        return gate

    def work(self, *args, **kw):
        gate = next(g for g in self.gates if not g['started'].is_set())
        gate['thread'] = threading.current_thread()
        gate['started'].set()
        assert gate['go'].wait(TIMEOUT), 'the gate was never opened'
        if isinstance(gate['outcome'], BaseException):
            raise gate['outcome']
        if gate['outcome'] == 'partial':
            return {'code': 1, 'done': [('kill-rule', 'update')], 'failed': ['jobs']}
        return {'code': 0, 'done': [('jobs', 'create')] * 3, 'failed': []}

    def finish(self, gate):
        """Open the gate and wait until the run's thread has ended (its outcome is then published)."""
        gate['go'].set()
        assert gate['started'].wait(TIMEOUT), 'the run never started'
        gate['thread'].join(TIMEOUT)
        assert not gate['thread'].is_alive(), 'the run did not end'

    def release_all(self):
        for gate in self.gates:
            gate['go'].set()
            if gate['thread'] is not None:
                gate['thread'].join(TIMEOUT)

    def run_pass(self, wait=0.01, after=None):
        """One real ``run_job`` pass; ``after`` runs once the job's pass has returned (or raised), before run_job
        publishes anything."""
        def fn():
            try:
                return scheduler.alerts_job()
            finally:
                if after:
                    after()
        with patch.object(scheduler, 'ALERTS_WAIT', wait):
            scheduler.run_job('alerts', fn)

    # -- what the workflow would decide

    def row(self):
        return next(s for s in service.sources() if s.get('job') == 'alerts')

    def decide(self, minutes=25):
        """The workflow's --watchdog decision from this process's /healthz and /api/system, ``minutes`` from now:
        (covered, why, what it does with an open ``watchdog`` issue last notified 7 h ago)."""
        alerts = scheduler.alerts_module()
        now = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        health = json.loads(json.dumps(service.health(), default=str))
        system = {'sources': json.loads(json.dumps(service.sources(), default=str)), 'resources': {'uptime_hours': 10.0}}
        covered, _, why = alerts.in_service({'status': 200, 'body': health, 'error': None}, system, now)
        state = {'class': 'watchdog', 'items': {'jobs: j': {'text': 'jobs: j'}}, 'opened': alerts.iso(now - timedelta(hours=9)),
                 'last_seen': alerts.iso(now - timedelta(hours=8)), 'last_notified': alerts.iso(now - timedelta(hours=7)),
                 'notified': {'jobs': alerts.iso(now - timedelta(hours=7))}}
        issue = {'number': 77, 'state': 'open', 'labels': [{'name': 'alert:watchdog'}], 'body': alerts.render('watchdog', state, now)}
        plan = [a for a, _ in alerts.plan_class('watchdog', alerts.COVERED, issue, now)[0]] if covered else None
        return covered, why, plan

    def activity(self):
        return [json.loads(x)['message'] for x in self.log.read_text().splitlines()] if self.log.exists() else []

    FAILED = 'HTTPError HTTP 502: the alerts check failed'

    def http502(self):
        return urllib.error.HTTPError(f'https://api.github.com/repos/x/issues?token={GITHUB}', 502, f'Bad gateway {GITHUB}', {}, None)

    def assertLostFailureIsKept(self):
        job = scheduler.JOBS['alerts']
        self.assertEqual((job['error'], job['running'], self.row()['status'], scheduler.alerts_last_run()),
                         (self.FAILED, None, 'error', self.prev), 'the failure is published; the last good run stays')
        self.assertEqual(job['value'], {'changes': 0, 'failed': []}, 'a failure keeps the last value')
        covered, why, plan = self.decide()
        self.assertEqual((covered, why, plan), (False, 'failing (HTTPError HTTP 502)', None),
                         'the workflow takes the full check back: no false covered, no handback of its watchdog issue')
        self.assertEqual(self.activity(), ['alerts failed: ' + self.FAILED])

    # -- gap 1: a failure the pass did not see

    def test_gap1_a_failure_between_the_pass_and_its_publication_is_published(self):
        """At 1987ed7 (probes gap1a/gap1b): run_job published the placeholder over it, error None, row 'fresh', and the
        workflow read the job as covered and handed its watchdog issue back (comment, close)."""
        gate = self.gate(self.http502())
        self.run_pass(after=lambda: self.finish(gate))
        self.assertLostFailureIsKept()

    def test_gap1_a_failure_after_the_pass_is_published_when_it_ends(self):
        gate = self.gate(self.http502())
        self.run_pass()
        self.assertEqual((scheduler.JOBS['alerts']['error'], self.row()['status']), (None, 'running'), 'in flight: never fresh')
        self.finish(gate)
        self.assertLostFailureIsKept()

    def test_a_partial_github_failure_is_a_failed_run_that_keeps_the_last_value(self):
        gate = self.gate('partial')
        self.run_pass(after=lambda: self.finish(gate))
        job = scheduler.JOBS['alerts']
        self.assertEqual((job['error'], job['value'], scheduler.alerts_last_run()),
                         ('GitHubError: GitHub calls failed for jobs', {'changes': 0, 'failed': []}, self.prev))
        self.assertEqual(self.decide()[:2], (False, 'failing (GitHubError)'))

    # -- gap 2: a success the pass did not see

    def test_gap2_a_success_between_the_pass_and_its_publication_is_kept(self):
        """At 1987ed7 (probes gap2a/gap2b): the placeholder replaced the run's value."""
        gate = self.gate('ok')
        self.run_pass(after=lambda: self.finish(gate))
        job = scheduler.JOBS['alerts']
        self.assertEqual((job['error'], job['value'], job['running'], self.row()['status']),
                         (None, {'changes': 3, 'failed': []}, None, 'fresh'))
        self.assertEqual(scheduler.alerts_last_run(), job['at'])
        self.assertNotEqual(scheduler.alerts_last_run(), self.prev)

    # -- gap 3: a stale StillRunning

    def test_gap3_a_stale_still_running_never_replaces_a_finished_success(self):
        """At 1987ed7 (probe gap3b): the run succeeded after the pass raised StillRunning and before run_job
        published it, so StillRunning replaced the success, and the workflow took the full check back (a false
        handover) while the job had just succeeded."""
        gate = self.gate('ok')
        self.run_pass()  # hour N: in flight
        first = scheduler._ALERTS_RUN.thread
        self.run_pass(after=lambda: self.finish(gate))  # hour N+1: StillRunning, and the run ends before run_job
        job = scheduler.JOBS['alerts']
        self.assertEqual((job['error'], job['value'], job['running']), (None, {'changes': 3, 'failed': []}, None))
        self.assertIs(scheduler._ALERTS_RUN.thread, first, 'no second run started')
        self.assertEqual(scheduler.alerts_last_run(), job['at'])
        covered, why, _ = self.decide()
        self.assertTrue(covered, why)
        self.assertTrue(why.startswith('last good run '), why)

    def test_still_running_is_shown_while_the_run_is_in_flight_and_the_runs_outcome_replaces_it(self):
        gate = self.gate('ok')
        self.run_pass()
        self.run_pass()
        self.assertTrue(scheduler.JOBS['alerts']['error'].startswith('StillRunning: the alerts check started '))
        self.assertEqual(self.decide()[:2], (False, 'failing (StillRunning)'), 'while it runs past the hour: a handover')
        self.finish(gate)
        self.assertEqual(scheduler.JOBS['alerts']['error'], None)
        self.assertTrue(self.decide()[0], 'its success replaces StillRunning: covered again')

    # -- the torn read

    def test_the_torn_read_is_closed(self):
        """At 1987ed7 (probe other_torn_read): the run wrote /healthz's alerts_last_run before its JOBS row, so a reader
        in between saw a new good run with the StillRunning row and handed over. Now ``ok_at`` moves after the record,
        under the runner's lock: a reader never sees a newer good run than the row shows."""
        seen = []
        prev = self.prev

        class Record(dict):  # JOBS['alerts']: a reader right before and right after each of the run's writes
            def read(self):
                if threading.current_thread().name == 'alerts':
                    last = scheduler.alerts_last_run()
                    seen.append((last, self.get('error'), last != prev))

            def update(self, *a, **kw):
                self.read()
                super().update(*a, **kw)
                self.read()

        gate = self.gate('ok')
        with patch.dict(scheduler.JOBS, {'alerts': Record(scheduler.JOBS['alerts'])}):
            self.run_pass()
            self.run_pass()  # StillRunning shown
            self.finish(gate)
            self.assertTrue(seen)
            for last, error, newer in seen:
                self.assertFalse(newer and error is not None, (last, error))  # never a new good run with an old error row
            self.assertEqual((scheduler.alerts_last_run(), scheduler.JOBS['alerts']['error']),
                             (scheduler.JOBS['alerts']['at'], None))

    # -- the loop

    def test_the_loop_survives_a_run_publishing_between_still_running_and_its_report(self):
        """At 1987ed7 (scratchpad al514r6-probes/typeerror_probe.py): run_job re-read JOBS['alerts']['error'] after
        publishing StillRunning; the run's thread wrote error=None in between, re.sub(None) raised TypeError out of
        run_job, and the scheduler loop died before the next job. Now the runner publishes, run_job reports from its own
        text, and the next job runs. Real ``scheduler.scheduler()`` pass; the run ends inside the window."""
        gate = self.gate('ok')
        self.run_pass()  # hour N: in flight
        ran = []

        class Stop:
            passes = 0

            def is_set(self):
                return self.passes >= 1

            def wait(self, seconds):
                self.passes += 1

        def alerts_pass():
            try:
                return scheduler.alerts_job()
            finally:
                self.finish(gate)  # the run ends after StillRunning was raised, before run_job reports it

        with patch.object(scheduler, 'JOB_FNS', {'alerts': alerts_pass, 'vetoes': lambda: ran.append('vetoes') or {'ok': 1}}), \
                patch.dict(scheduler.JOBS['vetoes'], value=None, at=None, error=None, seconds=None, runs=0), \
                patch.object(scheduler, 'ALERTS_WAIT', 0.01):
            scheduler.scheduler(Stop())
        self.assertEqual(ran, ['vetoes'], 'the next job ran')
        job = scheduler.JOBS['alerts']
        self.assertEqual((job['error'], job['value'], job['runs']), (None, {'changes': 3, 'failed': []}, 7))
        self.assertIn('alerts failed: StillRunning: the alerts check started ', '\n'.join(self.activity()))

    # -- secrets

    def test_no_secret_reaches_jobs_activity_or_stderr_on_any_failure(self):
        """A failure is published as its class only (``ReadFailed(...) from None``): no token or URL in JOBS, the
        activity log, stderr (no traceback) or stdout, whether it ended within the wait or after it."""
        leaks = [ValueError(f"Invalid header value b'Bearer {GITHUB}\\n'"), self.http502(), 'partial',
                 OSError(f'connect to {LOOPBACK}/api/system?token={ANALYST} failed')]
        for outcome in leaks:
            for late in (False, True):
                with self.subTest(outcome=repr(outcome)[:40], late=late):
                    gate = self.gate(outcome)
                    self.run_pass(after=None if late else (lambda g=gate: self.finish(g)))
                    if late:
                        self.finish(gate)
        gate = self.gate('ok')
        self.run_pass()
        self.run_pass()  # StillRunning
        self.finish(gate)
        blob = '\n'.join([json.dumps(scheduler.JOBS['alerts'], default=str), json.dumps(self.row(), default=str),
                          json.dumps(service.health(), default=str), *self.activity(), self.err.getvalue(), self.out.getvalue()])
        for secret in (GITHUB, ANALYST, 'SECRET', 'token='):
            self.assertNotIn(secret, blob)
        self.assertNotIn('Traceback', self.err.getvalue(), 'no traceback: its message could carry a token')
        self.assertIn('alerts failed: ValueError: the alerts check failed', self.activity())
        self.assertIn('alerts failed: OSError: the alerts check failed', self.activity())


class NavDivergenceFromTheProducer(unittest.TestCase):
    """#592 RISK: the nav-divergence class read from what lab/desk/alphas.py ``fill_forward`` actually serves over
    lab/accounting/fill_nav.py ``history``. A ledger that is gone or unreadable, or one valuation, is unknown and carried, never
    clear; each item names the fill NAV's basis as the producer labels it (``modelled`` with its ``basis_reason``)."""
    NOW = datetime(2026, 9, 26, 21, tzinfo=timezone.utc)

    @staticmethod
    def rec(day, model, fill, **kw):
        return {'id': f'r{day}:crypto-trend', 'at': f'2026-09-{day}T20:05:00+00:00', 'sleeve': 'crypto-trend',
                'model_nav': model, 'fill_nav': fill, 'status': 'reconciled', **kw}

    def alert(self, records, error=None):
        from lab.accounting import fill_nav
        from lab.desk import alphas
        valuation = fill_nav.history(records).get('crypto-trend') if records is not None else None
        sleeve = {'id': 'crypto-trend', 'name': 'Crypto trend', 'state': 'INCUBATE', 'risk': {'kill': -0.25},
                  'forward': {'basis': 'model'}, 'forward_fill': alphas.fill_forward(valuation, error=error, now=self.NOW)}
        return scheduler.alerts_module().eval_nav_divergence({'alphas': [sleeve]})

    def test_the_item_names_the_producers_basis(self):
        start = self.rec(24, 1.0, 1.0, status='inception', reason='new sleeve, starts flat', inception='t24')
        apart = self.rec(25, 1.05, 1.0, fee_basis=['reported', 'reported-activity'])
        modelled = 'fill NAV modelled, not broker-confirmed: '
        broker = 'fill NAV broker-confirmed (broker fills with their reported fees)'
        for why, records, basis in (
                ('broker fills, reported fees', [start, apart], broker),
                ('pro-rata seed', [dict(start, reason='seeded from account positions pro rata by targets'), apart],
                 modelled + 'inception holdings allocated pro rata from account positions, not filled'),
                ('scheduled fee', [start, dict(apart, fee_basis=['reported', 'schedule 25 bp'])],
                 modelled + 'fees estimated (schedule 25 bp) on 1 valuation: the account reported none')):
            with self.subTest(why):
                r = self.alert(records)
                self.assertEqual((r.status, r.carry), ('firing', ()))
                self.assertTrue(r.items['diverge:crypto-trend']['text'].endswith('kill reads the model NAV; ' + basis),
                                r.items['diverge:crypto-trend']['text'])

    def test_a_ledger_gone_unreadable_or_one_valuation_is_unknown_never_clear(self):
        start = self.rec(24, 1.0, 1.0, status='inception', inception='t24')
        for why, records, error in (('gone: no records', [], None), ('no valuation at all', None, None),
                                    ('unreadable', None, 'OSError: disk gone'), ('one valuation', [start], None),
                                    ('a second valuation without a fill NAV',
                                     [start, self.rec(25, 1.05, None, status='unavailable')], None)):
            with self.subTest(why):
                r = self.alert(records, error)
                self.assertEqual((r.status, r.items, r.carry), ('unknown', {}, ('diverge:crypto-trend',)))


    def test_eval_kill_ignores_shadow_scanners_without_sleeve_kill_rules(self):
        """#568, #535: Shadow scanners (asset_fair, crypto_fair, weather_fair, news_drift) whose
        scorecard failed do not have live sleeve kill rules and must not trigger kill-rule alerts."""
        alerts = scheduler.alerts_module()
        desk = {'alphas': [
            {'id': 'crypto_fair', 'name': 'Kalshi crypto fair value', 'state': 'FAILING'},
            {'id': 'asset_fair', 'name': 'Kalshi index fair value', 'state': 'FAILING'},
            {'id': 'weather_fair', 'name': 'Kalshi weather', 'state': 'FAILING'},
            {'id': 'news_drift', 'name': 'News drift', 'state': 'FAILING'},
        ]}
        r = alerts.eval_kill(desk)
        self.assertEqual(r.status, 'clear')
        self.assertEqual(r.items, {})

        # Live trading sleeve with FAILING state still triggers kill-rule alert
        desk_with_live = {'alphas': [
            {'id': 'crypto_fair', 'name': 'Kalshi crypto fair value', 'state': 'FAILING'},
            {'id': 'etf-sma-trend', 'name': 'ETF SMA trend', 'state': 'FAILING', 'risk': {'kill': -0.20}},
        ]}
        r_live = alerts.eval_kill(desk_with_live)
        self.assertEqual(r_live.status, 'firing')
        self.assertIn('kill:etf-sma-trend', r_live.items)


if __name__ == '__main__':
    unittest.main()
