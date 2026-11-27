"""#538 slice B1: the bot's heartbeat (C10) and the System jobs' currency (C22).

C10: the header's LIVE/STALLED was ``max(JOBS[*].at)``, failed runs included, so the minute's market-data job kept it
LIVE while the trader failed. The heartbeat is now the trader's and the Alpaca account job's good runs
(terminal/service.py ``liveness``, on the ``ok_at`` that ``run_job`` and ``Background`` publish in ``JOBS``), served
with its basis by /api/pulse, /api/desk and /healthz, and read by ops/jobs/alerts.py.
C22: a job's System row (``sources``) and the heartbeat judge it by one rule (``job_status``) on its own cadence, with
#536's ``running``; the cadence text says what the job does, so it no longer contradicts the job's label.
Deploy review 2026-10-09-1406 (next change 2): a failed job's basis row and its part of the reason carry its error class
and kind from a fixed vocabulary (``service.error_class``), never its text, so a failure right after a restart says why.

No network, no sleep: records are set directly, or published by real ``run_job``/``Background`` passes."""
import ast
import builtins
import contextlib
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py

NOW = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
LEGACY_LIVE = 180  # terminal/static/v2.js renderHeader: LIVE while the heartbeat is at most 180 s old, else STALLED


def ago(seconds, now=NOW):
    return (now - timedelta(seconds=seconds)).isoformat(timespec='seconds')


def rec(at=None, error=None, ok_at=None, running=None):
    """A ``JOBS`` record as the scheduler publishes it (no value: the views render a job that has none)."""
    return {'value': None, 'at': at, 'error': error, 'seconds': 0.1, 'runs': 1, 'ok_at': ok_at, 'running': running}


def good(seconds, now=NOW):
    return rec(at=ago(seconds, now), ok_at=ago(seconds, now))


def legacy_header(heartbeat, now=NOW):
    """What the shipped header shows for a heartbeat (v2.js: LIVE when at most 180 s old, NO BEAT without one)."""
    if heartbeat is None:
        return 'NO BEAT'
    return 'LIVE' if (now - datetime.fromisoformat(heartbeat)).total_seconds() <= LEGACY_LIVE else 'STALLED'


class LivenessRule(unittest.TestCase):
    """``service.liveness(jobs, now)``: the trader's and the account job's good runs, never any job's run."""

    def test_a_failing_trader_stalls_the_heartbeat_while_market_data_is_fresh(self):
        jobs = {'trader': rec(at=ago(20), error='Alpaca request failed (HTTPError 502); retrying next cycle', ok_at=ago(400)),
                'account': good(30), 'marketdata': good(5), 'notifications': good(2)}
        heartbeat, view = service.liveness(jobs, NOW)
        self.assertEqual(view['status'], 'stalled')
        self.assertEqual(view['reason'], 'Strategy trader: last run failed at 11:59 UTC, last good run 11:53 UTC '
                                         '(error class HTTPError, kind http_502)')  # no error text: its home is System
        self.assertEqual(heartbeat, ago(400))  # the trader's last good run, never the market data's 5 s old run
        self.assertEqual(legacy_header(heartbeat), 'STALLED')
        trader = next(b for b in view['basis'] if b['job'] == 'trader')
        self.assertEqual(trader, {'job': 'trader', 'status': 'error', 'last_ok_at': ago(400), 'age_s': 400, 'window_s': 180,
                                  'error': {'class': 'HTTPError', 'kind': 'http_502'}})
        self.assertEqual(next(b for b in view['basis'] if b['job'] == 'account'),  # a good row is unchanged: no error key
                         {'job': 'account', 'status': 'fresh', 'last_ok_at': ago(30), 'age_s': 30, 'window_s': 180})

    def test_a_failure_stalls_at_once_and_the_heartbeat_keeps_the_last_good_run(self):
        jobs = {'trader': rec(at=ago(10), error='TimeoutError: read timed out', ok_at=ago(70)), 'account': good(20)}
        heartbeat, view = service.liveness(jobs, NOW)
        self.assertEqual((view['status'], heartbeat), ('stalled', ago(70)))  # the time is honest: its last good run
        self.assertTrue(view['reason'].startswith('Strategy trader: last run failed'), view['reason'])
        jobs['trader'] = good(5)  # recovered: the next good run makes it live again
        self.assertEqual(service.liveness(jobs, NOW)[1]['status'], 'live')

    def test_a_trader_that_never_succeeded_has_no_heartbeat(self):
        jobs = {'trader': rec(at=ago(10), error='KeyError: equity'), 'account': good(20), 'marketdata': good(1)}
        heartbeat, view = service.liveness(jobs, NOW)
        self.assertEqual((heartbeat, view['status'], legacy_header(heartbeat)), (None, 'stalled', 'NO BEAT'))
        self.assertIn('Strategy trader: last run failed at 11:59 UTC, no good run since the restart', view['reason'])

    def test_trader_and_account_ok_is_live_whatever_the_other_jobs_do(self):
        jobs = {'trader': good(50), 'account': good(20), 'marketdata': rec(at=ago(5), error='RuntimeError: no spot venue'),
                'hedge': rec(at=ago(9000)), 'notifications': rec(running=ago(30))}
        heartbeat, view = service.liveness(jobs, NOW)
        self.assertEqual((view['status'], view['reason']), ('live', None))
        self.assertEqual(heartbeat, ago(50))  # the older of the two good runs
        self.assertEqual(legacy_header(heartbeat), 'LIVE')
        self.assertEqual([(b['job'], b['status'], b['age_s'], b['window_s']) for b in view['basis']],
                         [('trader', 'fresh', 50, 180), ('account', 'fresh', 20, 180)])

    def test_a_healthy_market_data_job_alone_is_not_live(self):
        heartbeat, view = service.liveness({'marketdata': good(1), 'notifications': good(1), 'hedge': good(1)}, NOW)
        self.assertEqual((heartbeat, view['status']), (None, 'stalled'))
        self.assertEqual(view['reason'], 'Strategy trader: no run yet since the restart; '
                                         'Alpaca strategy account: no run yet since the restart')

    def test_a_stale_account_job_stalls_it(self):
        jobs = {'trader': good(30), 'account': good(600)}
        heartbeat, view = service.liveness(jobs, NOW)
        self.assertEqual((view['status'], heartbeat, legacy_header(heartbeat)), ('stalled', ago(600), 'STALLED'))
        self.assertEqual(view['reason'], 'Alpaca strategy account: no run since 11:50 UTC (expected every 1 min), '
                                         'last good run 11:50 UTC')

    def test_the_window_is_three_cadences_inclusive(self):
        window = 3 * scheduler.CADENCE['trader']
        self.assertEqual(service.liveness({'trader': good(window), 'account': good(1)}, NOW)[1]['status'], 'live')
        self.assertEqual(service.liveness({'trader': good(window + 1), 'account': good(1)}, NOW)[1]['status'], 'stalled')

    def test_running_counts_as_alive_only_within_its_window(self):
        # #536: a run in flight after a good run is alive while that good run is within the window
        within = {'trader': rec(at=ago(100), ok_at=ago(100), running=ago(40)), 'account': good(10)}
        heartbeat, view = service.liveness(within, NOW)
        self.assertEqual((view['status'], heartbeat), ('live', ago(100)))
        self.assertEqual(view['basis'][0], {'job': 'trader', 'status': 'running', 'last_ok_at': ago(100), 'age_s': 100,
                                            'window_s': 180, 'running_since': ago(40)})
        # the same run, hung past the window: stalled, with the reason
        past = {'trader': rec(at=ago(400), ok_at=ago(400), running=ago(390)), 'account': good(10)}
        heartbeat, view = service.liveness(past, NOW)
        self.assertEqual((view['status'], heartbeat, legacy_header(heartbeat)), ('stalled', ago(400), 'STALLED'))
        self.assertEqual(view['reason'], 'Strategy trader: a run in flight since 11:53 UTC is past its window (expected '
                                         'every 1 min), last good run 11:53 UTC')
        # a first run in flight counts from its start, within the window only
        first = {'trader': rec(running=ago(30)), 'account': good(10)}
        self.assertEqual(service.liveness(first, NOW), (ago(30), {'status': 'live', 'reason': None, 'basis': [
            {'job': 'trader', 'status': 'running', 'last_ok_at': None, 'age_s': 30, 'window_s': 180, 'running_since': ago(30)},
            {'job': 'account', 'status': 'fresh', 'last_ok_at': ago(10), 'age_s': 10, 'window_s': 180}]}))
        self.assertEqual(service.liveness({'trader': rec(running=ago(181)), 'account': good(10)}, NOW)[1]['status'], 'stalled')
        # a run in flight after a failure is not alive: the failure stands until a run succeeds
        failed = {'trader': rec(at=ago(20), error='ValueError: x', ok_at=ago(90), running=ago(10)), 'account': good(10)}
        self.assertEqual(service.liveness(failed, NOW)[1]['basis'][0]['status'], 'error')
        self.assertEqual(service.liveness(failed, NOW)[1]['status'], 'stalled')

    def test_the_rule_is_the_system_rows_rule(self):
        # The header can never say LIVE while System shows the trader or the account job as anything but fresh/running.
        cases = [good(10), good(179), good(181), rec(at=ago(5), error='E: x', ok_at=ago(60)), rec(),
                 rec(at=ago(50), ok_at=ago(50), running=ago(20)), rec(at=ago(500), ok_at=ago(500), running=ago(20))]
        for case in cases:
            for name in ('trader', 'account'):
                jobs = {'trader': good(1), 'account': good(1), name: case}
                status = service.job_status(case, scheduler.CADENCE[name], NOW)[0]
                _, view = service.liveness(jobs, NOW)
                self.assertEqual(view['status'] == 'live', status in ('fresh', 'running'), (name, case))
                self.assertEqual(next(b for b in view['basis'] if b['job'] == name)['status'], status)


class JobsPublishTheLastGoodRun(unittest.TestCase):
    """``ok_at`` in ``JOBS``: ``at`` moves on every outcome, ``ok_at`` only on a good one."""

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        lock, ticks = threading.Lock(), iter(ago(s) for s in range(600, 0, -10))

        def clock():  # 10 s per call, from any thread (a Background run publishes from its own)
            with lock:
                return next(ticks)
        stack.enter_context(patch.object(scheduler, 'now_iso', clock))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(patch('lab.core.activity.log'))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        stack.enter_context(patch.dict(scheduler.JOBS, {'probe_job': dict(scheduler.JOBS['trader'], value=None, at=None,
                                                                          error=None, runs=0, ok_at=None)}))

    def test_run_job_publishes_ok_at_on_a_good_run_only(self):
        scheduler.run_job('probe_job', lambda: {'status': 'idle'})
        first = dict(scheduler.JOBS['probe_job'])
        self.assertEqual(first['ok_at'], first['at'])
        def fail():
            raise scheduler.ReadFailed('Alpaca request failed')
        scheduler.run_job('probe_job', fail)
        failed = scheduler.JOBS['probe_job']
        self.assertEqual((failed['error'], failed['ok_at']), ('Alpaca request failed', first['at']))
        self.assertNotEqual(failed['at'], first['at'])  # ``at`` moved: the old heartbeat counted this failure as a beat

    def test_a_background_run_publishes_ok_at_when_it_succeeds(self):
        runner = scheduler.Background('probe_job')
        outcome = [{'v': 1}]

        def work():
            if isinstance(outcome[0], Exception):
                raise outcome[0]
            return outcome[0]
        scheduler.run_job('probe_job', lambda: runner.call(work, 10))
        ok = dict(scheduler.JOBS['probe_job'])
        self.assertEqual((ok['error'], ok['ok_at']), (None, ok['at']))
        self.assertEqual(runner.ok_at, ok['ok_at'])
        outcome[0] = ValueError('upstream 503')
        scheduler.run_job('probe_job', lambda: runner.call(work, 10))
        self.assertEqual((scheduler.JOBS['probe_job']['error'], scheduler.JOBS['probe_job']['ok_at']),
                         ('ValueError: upstream 503', ok['at']))


class _Service(unittest.TestCase):
    """The terminal's projections over a temporary volume (as tests/terminal/test_service.py sets it up)."""

    def setUp(self):
        from lab.trading import perps
        from lab.predmarkets import kalshi_names
        from lab.accounting import ledger
        from lab.scanners import engine as scanners
        from lab.core import activity
        from lab.marketdata import board, fills
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        live = Path(self.dir.name)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for p in (patch.object(activity, 'LOG', live / 'activity.jsonl'), patch.object(ledger, 'DB', live / 'ledger.sqlite'),
                  patch.object(scanners, 'DB', live / 'scanners.sqlite'), patch.object(fills, 'DB', live / 'fill_quality.sqlite'),
                  patch.object(board, 'DB', live / 'cross_history.sqlite'), patch.object(perps, 'LIVE_DIR', live),
                  patch.object(kalshi_names, 'fetch_market', side_effect=OSError('offline in tests'))):
            stack.enter_context(p)
        self.stack = stack

    def jobs(self, **records):
        """Every job's record as given (default: never ran), restored after the test."""
        for name in scheduler.JOBS:
            self.stack.enter_context(patch.dict(scheduler.JOBS[name], records.get(name) or rec()))

    @staticmethod
    def real(seconds):
        return ago(seconds, datetime.now(timezone.utc))


class Consumers(_Service):
    """/api/pulse, /api/desk and /healthz serve the heartbeat with its basis; ops/jobs/alerts.py reads /healthz's."""
    SECRET = 'HTTPError 502 at https://paper-api.alpaca.markets/v2/calendar?token=abc'

    def failing_trader(self):
        now = self.real
        self.jobs(trader=rec(at=now(15), error=f'Alpaca request failed ({self.SECRET})', ok_at=now(1200)),
                  account=rec(at=now(20), ok_at=now(20)), marketdata=rec(at=now(3), ok_at=now(3)),
                  notifications=rec(at=now(2), ok_at=now(2)))

    def test_pulse_heartbeat_ignores_a_fresh_market_data_job_while_the_trader_fails(self):
        self.failing_trader()
        body = service.pulse()
        self.assertEqual(body['heartbeat'], scheduler.JOBS['trader']['ok_at'])  # develop: the market data's run
        self.assertEqual(legacy_header(body['heartbeat'], datetime.now(timezone.utc)), 'STALLED')
        self.assertEqual((body.get('liveness') or {}).get('status'), 'stalled')
        self.assertIn('Strategy trader: last run failed', body['liveness']['reason'])

    def test_desk_bot_heartbeat_and_liveness(self):
        self.failing_trader()
        bot = service.desk()['bot']
        self.assertEqual(bot['heartbeat'], scheduler.JOBS['trader']['ok_at'])
        self.assertEqual((bot.get('liveness') or {}).get('status'), 'stalled')
        self.assertEqual(bot['trader']['error'], scheduler.JOBS['trader']['error'])  # System's home for the error stays
        self.jobs(trader=rec(at=self.real(30), ok_at=self.real(30)), account=rec(at=self.real(40), ok_at=self.real(40)))
        bot = service.desk()['bot']
        self.assertEqual((bot['heartbeat'], bot['liveness']['status']), (scheduler.JOBS['account']['at'], 'live'))

    def test_healthz_stays_cheap_keeps_its_fields_and_adds_no_error_text(self):
        self.failing_trader()
        body = service.health()
        kept = {'ok', 'source', 'env', 'heartbeat', 'crypto_session', 'scan_cycle', 'calendar', 'alerts_last_run'}  # #514's too
        self.assertLessEqual(kept, set(body))
        self.assertEqual(set(body) - kept, {'liveness', 'settlements', 'restore_fence', 'process'})  # #524: status flags only; #2261: the mode word
        self.assertTrue(body['ok'])  # a stalled bot is reported, never a failed health check (no restart loop)
        self.assertEqual(body['heartbeat'], scheduler.JOBS['trader']['ok_at'])
        self.assertEqual(body['liveness']['status'], 'stalled')
        text = json.dumps(body)
        for leak in ('Alpaca request failed', 'paper-api.alpaca.markets', '/v2/calendar', 'token=abc'):
            self.assertNotIn(leak, text)
        self.assertEqual(set(body['liveness']), {'status', 'reason', 'basis'})
        for b in body['liveness']['basis']:
            self.assertLessEqual(set(b), {'job', 'status', 'last_ok_at', 'age_s', 'window_s', 'running_since', 'error'})
        trader = next(b for b in body['liveness']['basis'] if b['job'] == 'trader')
        self.assertEqual(trader['error'], {'class': 'HTTPError', 'kind': 'http_502'})
        self.assertIn('(error class HTTPError, kind http_502)', body['liveness']['reason'])
        self.assertNotIn('error', next(b for b in body['liveness']['basis'] if b['job'] == 'account'))

    def test_healthz_publishes_no_account_order_or_credential_text_from_an_error(self):
        # #122 REVIEW337: public health diagnostics exclude private account and order data as well as secrets. A
        # denylist cannot promise that (a refused sell names its symbol and size), so only the class and kind are served.
        secret = 'Zx9QwErTy7UiOpAsDfGhJkL3' + 'mNbVcXz5'
        trader = ('Alpaca request failed (APIError: HTTP 403: insufficient balance for PEPE (requested: 61034510.946698166, '
                  'available: 61034510.94669817) account PA3XK29QZ7L1 client_order_id desk-etf-tsmom-20261009-pepe-7f3a9c at '
                  'https://paper-api.alpaca.markets/v2/orders/9b1c4e2a?symbols=PEPE,DOGE by ops.trader@desk-mail.example '
                  f'with APCA-API-SECRET-KEY={secret}); retrying next cycle')
        account = ('Alpaca account read failed: ValueError: equity 98765.43 on account PA3XK29QZ7L1 for '
                   f'ops.trader@desk-mail.example, Authorization: Bearer {secret}')
        self.jobs(trader=rec(at=self.real(15), error=trader, ok_at=self.real(1200)),
                  account=rec(at=self.real(20), error=account, ok_at=self.real(900)))
        body = service.health()
        text = json.dumps(body).lower()
        for leak in ('PEPE', 'DOGE', '61034510', '946698166', '94669817', 'PA3XK29QZ7L1', 'client_order_id', 'desk-etf-tsmom',
                     '7f3a9c', '/v2/orders', '9b1c4e2a', 'symbols=', 'paper-api.alpaca.markets', 'https://', 'ops.trader',
                     'desk-mail.example', '@', secret, 'APCA-API-SECRET-KEY', 'Bearer', '98765.43', 'insufficient balance',
                     'Alpaca request failed', 'Alpaca account read failed'):
            self.assertNotIn(leak.lower(), text, leak)
        self.assertEqual({b['job']: b.get('error') for b in body['liveness']['basis']},
                         {'trader': {'class': 'APIError', 'kind': 'http_403'}, 'account': {'class': 'ValueError', 'kind': 'other'}})
        self.assertIn('(error class APIError, kind http_403)', body['liveness']['reason'])
        self.assertEqual(service.desk()['bot']['trader']['error'], trader)  # the whole error keeps its home on System

    def test_the_heartbeat_is_one_value_on_every_route(self):
        self.failing_trader()
        self.assertEqual({service.pulse()['heartbeat'], service.desk()['bot']['heartbeat'], service.health()['heartbeat']},
                         {scheduler.JOBS['trader']['ok_at']})

    def test_ops_alerts_reads_the_new_heartbeat_and_quotes_the_reason(self):
        alerts = _load_alerts()
        now = datetime.now(timezone.utc)
        self.failing_trader()
        body = service.health(now)
        r = alerts.eval_healthz({'status': 200, 'body': body, 'error': None}, now)
        self.assertEqual((r.status, sorted(r.items)), ('firing', ['heartbeat']))  # 15 min without a good trader run
        text = r.items['heartbeat']['text']
        self.assertTrue(text.startswith('the trader and the account job have not both run cleanly since'), text)
        self.assertIn('Strategy trader: last run failed', text)
        self.assertIn('(error class HTTPError, kind http_502)', text)
        for leak in ('Alpaca request failed', 'paper-api.alpaca.markets', '/v2/calendar', 'token=abc'):
            self.assertNotIn(leak, text)
        # a /healthz without liveness (an older deploy) still alerts on its heartbeat alone
        old = {'ok': True, 'heartbeat': (now - timedelta(minutes=40)).isoformat()}
        self.assertIn('(heartbeat)', alerts.eval_healthz({'status': 200, 'body': old, 'error': None}, now).items['heartbeat']['text'])
        none = alerts.eval_healthz({'status': 200, 'body': {'ok': True, 'heartbeat': None}, 'error': None}, now)
        self.assertEqual(none.items['heartbeat']['text'], 'no heartbeat: the trader and the account job have no clean run yet')
        # live: no heartbeat item
        self.jobs(trader=rec(at=self.real(30), ok_at=self.real(30)), account=rec(at=self.real(40), ok_at=self.real(40)))
        self.assertEqual(alerts.eval_healthz({'status': 200, 'body': service.health(now), 'error': None}, now).status, 'clear')


class PublicationRace(_Service):
    """#546 RISK196: the scheduler publishes a job's outcome while ``liveness`` or ``sources`` reads it. Each reader takes
    one ``job_snapshot`` per job and classifies only that copy, so no response pairs the last good state with a failure's
    time. Astra's interleaving, made exhaustive and deterministic: ``run_job``'s failure publication (one ``dict.update``)
    is injected at every line boundary the readers pass (``sys.settrace``), and every response must be the whole old
    state (trader stale) or the whole new one (trader failed): stalled, with the alert firing, either way."""
    READERS = {'liveness', 'job_status', 'job_snapshot', 'sources'}
    FAILURE = 'ReadFailed: Alpaca request failed (TimeoutError); retrying next cycle'

    def interleave(self, call, publish):
        """``call()`` once per line boundary of the readers, with ``publish()`` injected at the k-th: [(result, published)]."""
        out, k = [], 0
        home = service.job_status.__code__.co_filename
        while k < 2000:
            seen, done = [0], [False]

            def local(frame, event, arg):
                if event == 'line' and not done[0]:
                    if seen[0] == k:
                        publish()
                        done[0] = True
                    seen[0] += 1
                return local

            def tracer(frame, event, arg):
                code = frame.f_code
                return local if code.co_filename == home and code.co_name in self.READERS else None
            sys.settrace(tracer)
            try:
                result = call()
            finally:
                sys.settrace(None)
            if not done[0]:
                return out
            out.append(result)
            k += 1
        self.fail('the readers never finished')

    def test_liveness_never_mixes_a_record_with_a_publication(self):
        alerts, jobs = _load_alerts(), {}

        def reset():
            jobs.clear()
            jobs.update(trader=rec(at=ago(1200), ok_at=ago(1200)), account=good(10))

        def call():
            beat, view = service.liveness(jobs, NOW)
            alert = alerts.eval_healthz({'status': 200, 'error': None, 'body': {'ok': True, 'heartbeat': beat, 'liveness': view}}, NOW)
            reset()  # the next boundary starts from the same state
            return beat, view, alert
        reset()
        runs = self.interleave(call, lambda: jobs['trader'].update(at=ago(0), error=self.FAILURE))  # run_job's failure
        self.assertGreater(len(runs), 10)
        states = set()
        for beat, view, alert in runs:
            trader = view['basis'][0]
            states.add(trader['status'])
            self.assertEqual((view['status'], beat), ('stalled', ago(1200)))  # never live, never the account's 10 s run
            self.assertEqual((trader['last_ok_at'], trader['age_s']), (ago(1200), 1200))
            self.assertIn(trader['status'], ('stale', 'error'))
            self.assertIn({'stale': 'Strategy trader: no run since 11:40 UTC', 'error': 'Strategy trader: last run failed at 12:00 UTC'}
                          [trader['status']], view['reason'])
            self.assertEqual((alert.status, sorted(alert.items)), ('firing', ['heartbeat']))
        self.assertEqual(states, {'stale', 'error'})  # the publication landed both before and after the trader's copy

    def test_sources_rows_never_mix_a_record_with_a_publication(self):
        old = self.real(1200)
        base = rec(at=old, ok_at=old)
        self.jobs(trader=base)

        def call():
            row = next(s for s in service.sources() if s.get('job') == 'trader')
            scheduler.JOBS['trader'].update(base)
            return row
        new = self.real(0)
        runs = self.interleave(call, lambda: scheduler.JOBS['trader'].update(at=new, error=self.FAILURE))
        self.assertGreater(len(runs), 10)
        rows = {(r['status'], r['updatedAt'], r['error'], r['staleAt']) for r in runs}
        self.assertEqual(rows, {('stale', old, None, None), ('error', new, self.FAILURE, None)})

    def test_each_outcome_is_published_in_one_update(self):
        # The snapshot is coherent because each outcome is one write: pin it for run_job and Background.
        class Record(dict):
            writes = []

            def update(self, *a, **kw):
                Record.writes.append(set(dict(*a, **kw)))
                super().update(*a, **kw)

            def __setitem__(self, key, value):
                Record.writes.append({key})
                super().__setitem__(key, value)
        record = Record(value=None, at=None, error=None, seconds=None, runs=0, ok_at=None)
        with patch.dict(scheduler.JOBS, {'probe_job': record}), patch.dict(scheduler._JOB_ERRORS, clear=True), \
                patch('lab.core.activity.log'), contextlib.redirect_stderr(io.StringIO()):
            scheduler.run_job('probe_job', lambda: {'ok': 1})
            self.assertEqual(Record.writes.pop(), {'value', 'at', 'error', 'ok_at', 'seconds', 'runs'})
            self.assertEqual(Record.writes, [])

            def fail():
                raise scheduler.ReadFailed('Alpaca request failed')
            scheduler.run_job('probe_job', fail)
            self.assertEqual(Record.writes, [{'at', 'error', 'seconds', 'runs'}])
            Record.writes.clear()
            runner = scheduler.Background('probe_job')
            Record.writes.clear()  # setdefault('running') at construction is not an outcome
            runner._finish(1, {'ok': 2}, None, None)
            runner._finish(2, None, 'ValueError: upstream 503', ValueError('upstream 503'))
            self.assertEqual(Record.writes, [{'at', 'error', 'running', 'value', 'ok_at'}, {'at', 'error', 'running'}])


class FailedJobError(unittest.TestCase):
    """Deploy review 2026-10-09-1406, next change 2: at 13:51Z the trader failed twice and the account job once right
    after the restart, and /healthz said only "last run failed". A failed basis job now says why by an allowlist
    (``service.error_class``): its error class and kind from a fixed vocabulary, never its text, since /healthz is public
    (#538 C10; #122 REVIEW337: no account or order data and no secret on public diagnostics)."""
    TRADER = 'Alpaca request failed (URLError: <urlopen error _ssl.c:993: The handshake operation timed out>); retrying next cycle'
    ACCOUNT = 'Alpaca account read failed: TimeoutError: The read operation timed out'

    def test_the_1351_restart_failures_name_their_class_and_kind_in_the_basis_and_the_reason(self):
        jobs = {'trader': rec(at=ago(20), error=self.TRADER), 'account': rec(at=ago(15), error=self.ACCOUNT, ok_at=ago(400))}
        heartbeat, view = service.liveness(jobs, NOW)
        self.assertEqual((heartbeat, view['status']), (None, 'stalled'))
        self.assertEqual([(b['job'], b['status'], b.get('error')) for b in view['basis']],
                         [('trader', 'error', {'class': 'URLError', 'kind': 'tls_handshake_timeout'}),
                          ('account', 'error', {'class': 'TimeoutError', 'kind': 'timeout'})])
        self.assertEqual(view['reason'], 'Strategy trader: last run failed at 11:59 UTC, no good run since the restart '
                                         '(error class URLError, kind tls_handshake_timeout); Alpaca strategy account: '
                                         'last run failed at 11:59 UTC, last good run 11:53 UTC '
                                         '(error class TimeoutError, kind timeout)')
        for text in ('Alpaca request', 'Alpaca account read', 'urlopen', '_ssl.c', '993', 'handshake operation', 'read operation'):
            self.assertNotIn(text, json.dumps(view), text)

    def test_an_http_error_names_its_status(self):
        # urllib's HTTPError reads "HTTP Error 403: Forbidden", stored as the scheduler or the trader's read keeps it
        e = urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/orders?symbols=PEPE', 403, 'Forbidden', None, None)
        for stored in (scheduler.failure_text(e), f'Alpaca request failed (HTTPError: {e}); retrying next cycle'):
            self.assertIn('HTTP Error 403: Forbidden', stored)
            self.assertEqual(service.error_class(stored), {'class': 'HTTPError', 'kind': 'http_403'}, stored)
        for stored, kind in (('Alpaca request failed (HTTPError 502); retrying next cycle', 'http_502'),
                             ('HTTPError: HTTP 429 Too Many Requests', 'http_429'),
                             ('HTTPError: HTTP Error 504: Gateway Timeout', 'http_504')):  # a status beats a timeout word
            self.assertEqual(service.error_class(stored), {'class': 'HTTPError', 'kind': kind}, stored)
        # the class is only ever a name found in the text: the bare message alone names none
        self.assertEqual(service.error_class('HTTP Error 403: Forbidden'), {'class': 'unknown', 'kind': 'http_403'})

    def test_a_job_s_system_exit_names_its_class(self):
        # #2131 records a job's SystemExit as its error (lab/trading/probe.py round_trip without strategy keys); #2137
        stored = scheduler.failure_text(SystemExit('strategy account not configured'))
        self.assertEqual(service.error_class(stored), {'class': 'SystemExit', 'kind': 'other'}, stored)

    def test_a_status_is_ascii_digits_only(self):
        # review of #808: a str pattern's \d matches any Unicode decimal digit, so "HTTP 5٠٤" served kind "http_5٠٤", two
        # bytes of error text on public /healthz outside the fixed vocabulary; only 0-9 make a status
        for stored in ('HTTPError: HTTP 5٠٤ from venue', 'HTTP 4０３', 'HTTP 1१२', 'http 5\U0001D7D8\U0001D7D8', 'HTTP Error ５０２: Bad Gateway'):
            self.assertEqual(service.error_class(stored)['kind'], 'other', stored)
        vocabulary = re.compile(r'http_[1-5][0-9]{2}|tls_handshake_timeout|timeout|connection_refused|connection_reset|dns|other',
                                re.ASCII)
        for stored in ('HTTPError: HTTP 5٠٤', 'HTTP 4０３ then HTTP 503', 'HTTP 502', 'HTTP 5004', 'HTTP 600', 'HTTP 099'):
            self.assertTrue(vocabulary.fullmatch(service.error_class(stored)['kind']), stored)
        self.assertEqual(service.error_class('HTTP 4０３ then HTTP 503')['kind'], 'http_503')
        account = 'Alpaca account read failed: equity 98765.43 HTTP 5٠٤ on PA3XK29QZ7L1'
        _, view = service.liveness({'trader': good(1), 'account': rec(at=ago(20), error=account, ok_at=ago(400))}, NOW)
        self.assertEqual(view['basis'][1]['error'], {'class': 'unknown', 'kind': 'other'})
        self.assertTrue(view['reason'].endswith('(error class unknown, kind other)'), view['reason'])
        self.assertTrue(json.dumps(view, ensure_ascii=False).isascii())

    def test_each_kind_comes_from_its_pattern(self):
        cases = {
            'URLError: <urlopen error [Errno 61] Connection refused>': ('URLError', 'connection_refused'),
            'ConnectionRefusedError: [Errno 111] refused': ('ConnectionRefusedError', 'connection_refused'),
            'ConnectionResetError: [Errno 54] Connection reset by peer': ('ConnectionResetError', 'connection_reset'),
            'URLError: <urlopen error [Errno 8] nodename nor servname provided, or not known>': ('URLError', 'dns'),
            'URLError: <urlopen error [Errno -3] Temporary failure in name resolution>': ('URLError', 'dns'),
            'gaierror: [Errno -2] Name or service not known': ('unknown', 'dns'),  # lower-case: not a class name here
            'OSError: getaddrinfo failed': ('OSError', 'dns'),
            'ReadTimeout: HTTPSConnectionPool read timeout=10': ('ReadTimeout', 'timeout'),
            'Timeout waiting for the venue': ('unknown', 'timeout'),  # a bare word is not a class name
            'SSLError: [SSL] The handshake operation timed out': ('SSLError', 'tls_handshake_timeout'),
            # http.client's own (lab/trading/live.py transient_error treats HTTPException as transient): no Error suffix needed
            'Alpaca request failed (RemoteDisconnected: Remote end closed connection without response); retrying next cycle':
                ('RemoteDisconnected', 'connection_reset'),
            'IncompleteRead: IncompleteRead(512 bytes read, 88 more expected)': ('IncompleteRead', 'other'),
            "KeyError: 'qty'": ('KeyError', 'other'),
            'JSONDecodeError: Expecting value: line 1 column 1 (char 0)': ('JSONDecodeError', 'other'),
            'RuntimeWarning: overflow': ('RuntimeWarning', 'other'),
            'ClientException: refused by venue': ('unknown', 'other'),  # class-shaped but not a known exception class
        }
        for stored, (cls, kind) in cases.items():
            self.assertEqual(service.error_class(stored), {'class': cls, 'kind': kind}, stored)

    def test_unknown_shapes_name_no_class_and_kind_other(self):
        for stored in ('something broke', 'Error: bare word', 'Warning: bare word', 'not_configured: no keys',
                       'Order12345Error: digits never pass', 'A' * 36 + 'Error: longer than 40', '', None, True, {'error': 'x'}):
            self.assertEqual(service.error_class(stored), {'class': 'unknown', 'kind': 'other'}, stored)
        self.assertEqual(service.error_class('A' * 35 + 'Error: 40 characters')['class'], 'unknown')  # not a known class
        # a class found after other words still names the class only
        self.assertEqual(service.error_class('options read failed: SPY ValueError'), {'class': 'ValueError', 'kind': 'other'})

    def test_a_class_shaped_word_from_the_text_is_never_published(self):
        # only KNOWN_ERROR_CLASSES are names: a symbol or other private word that happens to end in Error/Exception/Timeout
        # is not published; the first known class in the text still is
        for stored in ('PEPEError: insufficient balance', 'insufficient balance for PEPEError (requested: 61034510.9)',
                       'PA3XK29Exception', 'BmyTimeout while selling', 'SellPepeWarning'):
            self.assertEqual(service.error_class(stored)['class'], 'unknown', stored)
        self.assertEqual(service.error_class('PEPEError then URLError: <urlopen error timed out>'),
                         {'class': 'URLError', 'kind': 'timeout'})
        for name in ('URLError', 'HTTPError', 'TimeoutError', 'KeyError', 'JSONDecodeError', 'SSLError', 'ReadTimeout',
                     'KalshiError', 'ConnectionResetError'):
            self.assertIn(name, service.KNOWN_ERROR_CLASSES)
        self.assertTrue(all(re.fullmatch(r'[A-Z][A-Za-z]*', n, re.ASCII) for n in service.KNOWN_ERROR_CLASSES))

    def test_only_a_failed_row_carries_an_error(self):
        # fresh, running, stale and missing rows keep their shape; a run in flight after a failure is still 'error'
        for case in (good(10), rec(at=ago(50), ok_at=ago(50), running=ago(20)), good(500), rec()):
            _, view = service.liveness({'trader': case, 'account': good(1)}, NOW)
            self.assertNotIn('error', view['basis'][0], case)
            self.assertNotIn('(error class', view['reason'] or '', case)
        _, view = service.liveness({'trader': rec(at=ago(20), error='ValueError: x', ok_at=ago(90), running=ago(10)),
                                    'account': good(1)}, NOW)
        self.assertEqual((view['basis'][0]['status'], view['basis'][0]['error']), ('error', {'class': 'ValueError', 'kind': 'other'}))

    def test_the_deploy_review_playbook_and_the_spec_name_the_field(self):
        # AGENTS.md: a change to a field a playbook names updates that playbook in the same commit
        for doc, said in (('process/deploy-review-playbook.md', "A failed job's `liveness.basis[]` row carries `error`: `{class, kind}`"),
                          ('product/ui-contract.md', '`{job, status, last_ok_at, age_s, window_s, running_since?, error?}`')):
            text = ' '.join((ROOT / 'docs' / doc).read_text().split())
            self.assertIn(said, text, doc)
            self.assertIn('the error class and category from a fixed vocabulary, never error text', text, doc)
            self.assertIn('`(error class <class>, kind <kind>)`', text, doc)
            self.assertIn('`tls_handshake_timeout`, `http_<status>`, `timeout`, `connection_refused`, `connection_reset`, '
                          '`dns`, `other`', text, doc)
            self.assertNotIn('redacted for a public reader', text, doc)


# Deploy review 2026-10-09-1720 (risk 3, next change 2): KNOWN_ERROR_CLASSES is a static, hand-kept list (service.py
# may not compute it: tests/test_scheduler_split refuses a computed getattr or vars() there), so a new exception class
# in lab/, terminal/ or ops/ would read `unknown` on /healthz with no warning. This scan is the warning.
SCANNED = ('lab', 'terminal', 'ops')
EXCEPTION_SUFFIXES = ('Error', 'Exception')
CAPITALISED = re.compile(r'[A-Z][A-Za-z0-9_]*', re.ASCII)  # a public class name; `_Private` ones never reach a job text


def repo_exception_classes(root=ROOT, known=service.KNOWN_ERROR_CLASSES):
    """Every capitalised exception class defined in ``root``'s lab/, terminal/ and ops/ source, as
    {name: ['path:line']}. A class counts when its name ends in Error or Exception, or when a base does, or a base is a
    built-in exception, one of ``known`` (the libraries' classes: ``RemoteDisconnected``, ``TimeoutExpired``) or a class
    this scan already counted (``class NoAccount(Unavailable)``), to a fixed point. A base is read by its last name
    (``urllib.error.URLError`` is ``URLError``). Classes in functions and class bodies count; test modules
    (``test_*.py``) do not: they never run in a production job."""
    defined = []
    for top in SCANNED:
        for path in sorted((root / top).rglob('*.py')):
            if path.name.startswith('test_'):
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    bases = {b.id if isinstance(b, ast.Name) else b.attr if isinstance(b, ast.Attribute) else ''
                             for b in node.bases}
                    defined.append((node.name, bases, f'{path.relative_to(root).as_posix()}:{node.lineno}'))
    exceptional = {n for n, v in vars(builtins).items() if isinstance(v, type) and issubclass(v, BaseException)}
    exceptional |= set(known)
    found, grew = {}, True
    while grew:
        grew = False
        for name, bases, where in defined:
            if where in found.get(name, ()):
                continue
            if name.endswith(EXCEPTION_SUFFIXES) or any(b in exceptional or b.endswith(EXCEPTION_SUFFIXES)
                                                        for b in bases):
                exceptional.add(name)
                found.setdefault(name, []).append(where)
                grew = True
    return {name: wheres for name, wheres in found.items() if CAPITALISED.fullmatch(name)}


class RepoExceptionClasses(unittest.TestCase):
    """Deploy review 2026-10-09-1720, next change 2: every exception class this repo defines is in the /healthz class
    allowlist (``service.KNOWN_ERROR_CLASSES``), so a new ``class FooError(Exception)`` fails here, by name, instead of
    reading ``unknown`` on /healthz with no warning. The list stays static: a class name is code, not data."""

    def test_every_exception_class_in_lab_terminal_and_ops_is_a_known_error_class(self):
        found = repo_exception_classes()
        missing = {name: wheres for name, wheres in found.items() if name not in service.KNOWN_ERROR_CLASSES}
        self.assertEqual(missing, {}, 'add each to terminal/service.py KNOWN_ERROR_CLASSES (a static list; a name '
                                      'outside [A-Z][A-Za-z]* cannot be published by error_class, so rename it): '
                                      + ', '.join(f'{n} ({", ".join(w)})' for n, w in sorted(missing.items())))

    def test_the_scan_sees_the_repo_s_own_classes_however_they_are_named(self):
        found = repo_exception_classes()
        for name, home in (('KalshiError', 'lab/predmarkets/kalshi_account.py'), ('ReadFailed', 'terminal/scheduler.py'),
                           ('StillRunning', 'terminal/scheduler.py'),  # subclasses ReadFailed: no suffix on either
                           ('NoAccount', 'lab/desk/risk.py'), ('OrderStateUnknown', 'lab/venues/__init__.py'),
                           ('AlertIssueOpen', 'ops/jobs/alerts.py')):
            self.assertIn(name, found)
            self.assertTrue(any(w.startswith(home + ':') for w in found[name]), (name, found[name]))
        self.assertGreaterEqual(len(found), 30)
        self.assertNotIn('_Unavailable', found)  # private (lab/trips.py): _ERROR_CLASS never reads a name after `_`

    def test_a_new_class_is_found_by_name_by_base_or_by_ancestry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for top in SCANNED:
                (root / top).mkdir()
            (root / 'lab' / 'venue.py').write_text(
                'import urllib.error\n'
                'class FooError(Exception):\n    pass\n'
                'class Refused(FooError):\n    pass\n'           # ancestry: no suffix, base defined just above
                'class Gone(Refused):\n    pass\n'               # two levels down
                'class Blocked(PermissionError):\n    pass\n'    # a built-in base
                'class Wrapped(urllib.error.HTTPError):\n    pass\n'  # an attribute base
                'class Dropped(RemoteDisconnected):\n    pass\n'  # a library class from the allowlist
                'class StrayError:\n    pass\n'                  # the suffix alone counts
                'class _Hidden(Exception):\n    pass\n'          # private: never a published name
                'class Plain:\n    pass\n'
                'class Row(dict):\n    pass\n'
                'def f():\n    class Inner(ValueError):\n        pass\n')
            (root / 'ops' / 'test_venue.py').write_text('class Boom(Exception):\n    pass\n')  # a test module: skipped
            (root / 'terminal' / 'gate.py').write_text('class Late(Refused):\n    pass\n')  # ancestry across files
            found = repo_exception_classes(root)
        self.assertEqual(sorted(found), ['Blocked', 'Dropped', 'FooError', 'Gone', 'Inner', 'Late', 'Refused',
                                         'StrayError', 'Wrapped'])
        self.assertEqual(found['FooError'], ['lab/venue.py:2'])
        self.assertNotIn('FooError', service.KNOWN_ERROR_CLASSES)  # so the test above would name it


def _load_alerts():
    spec = importlib.util.spec_from_file_location('alerts_538', ROOT / 'ops' / 'jobs' / 'alerts.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SourcesCurrency(_Service):
    """/api/system ``sources``: each job judged on its own cadence by ``job_status``; the cadence says what it does."""

    def row(self, name):
        label = {'trader': 'Strategy trader', 'brief': 'Desk brief', 'preview': 'Next-session preview',
                 'backup': 'Nightly volume backup', 'market_read': 'Market read', 'intel': 'Market intelligence'}[name]
        return next(s for s in service.sources() if s['name'].startswith(label))

    def test_thresholds_per_cadence(self):
        for name in ('trader', 'brief', 'preview'):  # 60 s, 300 s and 3600 s
            window = 3 * scheduler.CADENCE[name]
            with self.subTest(name):
                self.jobs(**{name: rec(at=self.real(window - 5), ok_at=self.real(window - 5))})
                row = self.row(name)
                self.assertEqual(row['status'], 'fresh')
                self.assertEqual(datetime.fromisoformat(row['staleAt']) - datetime.fromisoformat(row['updatedAt']),
                                 timedelta(seconds=window))  # when the badge lapses, for a page left open (C22)
                self.jobs(**{name: rec(at=self.real(window + 5), ok_at=self.real(window + 5))})
                self.assertEqual((self.row(name)['status'], self.row(name)['staleAt']), ('stale', None))
                self.jobs(**{name: rec(at=self.real(5), error='ValueError: x', ok_at=self.real(window * 2))})
                self.assertEqual((self.row(name)['status'], self.row(name)['staleAt']), ('error', None))
                self.jobs()
                self.assertEqual((self.row(name)['status'], self.row(name)['staleAt']), ('missing', None))

    def test_running_rows_follow_536(self):
        window = 3 * scheduler.CADENCE['market_read']
        self.jobs(market_read=rec(at=self.real(window - 60), ok_at=self.real(window - 60), running=self.real(30)))
        row = self.row('market_read')
        self.assertEqual(row['status'], 'running')  # never 'fresh' while a run is in flight
        self.assertEqual(datetime.fromisoformat(row['staleAt']) - datetime.fromisoformat(row['updatedAt']), timedelta(seconds=window))
        self.jobs(market_read=rec(at=self.real(window + 60), ok_at=self.real(window + 60), running=self.real(30)))
        self.assertEqual(self.row('market_read')['status'], 'stale')  # a hung run never reads current
        self.jobs(market_read=rec(at=self.real(30), error='ValueError: x', ok_at=self.real(400), running=self.real(10)))
        self.assertEqual(self.row('market_read')['status'], 'error')  # the last outcome's failure stands while one runs

    def test_background_job_rows_follow_the_shared_rule(self):
        # #531's notifications job and #514's alerts job are Background jobs (#536): their rows use the same rule.
        def job(name):
            return next(s for s in service.sources() if s.get('job') == name)
        window = 3 * scheduler.CADENCE['notifications']
        self.jobs(notifications=rec(at=self.real(20), ok_at=self.real(20)))
        self.assertEqual(job('notifications')['status'], 'fresh')
        self.jobs(notifications=rec(at=self.real(30), ok_at=self.real(30), running=self.real(10)))
        self.assertEqual(job('notifications')['status'], 'running')
        self.jobs(notifications=rec(at=self.real(window + 30), ok_at=self.real(window + 30), running=self.real(window + 10)))
        self.assertEqual((job('notifications')['status'], job('notifications')['staleAt']), ('stale', None))  # hung
        still = 'StillRunning: the notifications refresh started x has not finished; no second one starts'
        self.jobs(notifications=rec(at=self.real(5), error=still, ok_at=self.real(90), running=self.real(100)))
        self.assertEqual(job('notifications')['status'], 'error')
        # the alerts job: 'disabled' while off in this process (#514), else the shared rule on its hourly cadence
        self.jobs(alerts=rec(at=self.real(60), ok_at=self.real(60)))
        off = job('alerts')
        self.assertEqual((off['status'], off['staleAt'], off['error'].startswith('disabled: ')), ('disabled', None, True))
        with patch.object(scheduler, 'alerts_disabled', return_value=None):
            on = job('alerts')
            self.assertEqual((on['status'], on['cadence']), ('fresh', 'every 60 min'))
            self.assertEqual(datetime.fromisoformat(on['staleAt']) - datetime.fromisoformat(on['updatedAt']), timedelta(hours=3))
            self.jobs(alerts=rec(at=self.real(3 * 3600 + 60), ok_at=self.real(3 * 3600 + 60)))
            self.assertEqual(job('alerts')['status'], 'stale')

    def test_the_heartbeat_and_the_trader_row_agree(self):
        for record in (rec(at=self.real(10), ok_at=self.real(10)), rec(at=self.real(10), error='E: x', ok_at=self.real(70)),
                       rec(at=self.real(400), ok_at=self.real(400)), rec()):
            self.jobs(trader=record, account=rec(at=self.real(5), ok_at=self.real(5)))
            status = self.row('trader')['status']
            self.assertEqual(service.pulse()['liveness']['status'] == 'live', status == 'fresh', (record, status))

    def test_cadence_text_matches_what_each_job_does(self):
        self.jobs()
        backup = self.row('backup')
        self.assertTrue(backup['cadence'].startswith('every 5 min'), backup['cadence'])
        self.assertIn('once a day from 06:30 UTC', backup['cadence'])  # develop: 'every 5 min' under a nightly label
        self.assertIn('30 min while US stocks are closed', self.row('intel')['cadence'])
        self.assertEqual(self.row('preview')['cadence'], 'every 60 min (and after the trader orders)')
        self.assertEqual(self.row('trader')['cadence'], 'every 1 min')
        # ops/jobs/alerts.py reads the scheduler's cadence from the text's first "N min": unchanged for every job
        alerts = _load_alerts()
        for name, cadence in scheduler.CADENCE.items():
            self.assertEqual(alerts.cadence_minutes(service.cadence_text(name)), max(cadence // 60, 1), name)
        jobs = [s for s in service.sources() if s.get('job')]  # the routine and leaderboard rows carry no job
        self.assertLessEqual({s['cadence'] for s in jobs}, {service.cadence_text(n) for n in scheduler.CADENCE})

    def test_the_research_leaderboard_is_missing_without_a_leaderboard(self):
        self.jobs()
        leaderboard = lambda: next(s for s in service.sources() if s['name'] == 'Research leaderboard')
        with patch.object(service, 'read', return_value={}):
            board = leaderboard()
        self.assertEqual((board['name'], board['status'], board['updatedAt']), ('Research leaderboard', 'missing', None))
        with patch.object(service, 'read', return_value={'generated_at': '2026-10-04T10:00:00+00:00'}):
            board = leaderboard()
        # #3010: a board weeks old is stale with its limit, never "manual"
        self.assertEqual((board['status'], board['updatedAt'], board['staleAt'], board['staleAfterHours']),
                         ('stale', '2026-10-04T10:00:00+00:00', None, 216.0))
        now = datetime(2026, 10, 5, 10, tzinfo=timezone.utc)
        self.assertEqual(service.leaderboard_source('2026-10-04T10:00:00+00:00', now)['staleAt'], '2026-10-13T10:00:00+00:00')
        self.assertEqual(service.leaderboard_source('2026-10-04T10:00:00+00:00', now + timedelta(days=8, hours=1))['status'], 'stale')
        self.assertEqual(service.leaderboard_source('not a time', now)['status'], 'missing')

    def test_the_ratings_feed_goes_stale_two_nights_after_its_newest_rating_and_the_jobs_alert_names_it(self):
        # #3056: five nights of failed pushes left /api/ratings "ok" and no source row for the alert to fire on
        import sqlite3
        from ops.jobs import alerts
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'desk.sqlite'
            now = datetime(2026, 11, 19, 12, tzinfo=timezone.utc)
            self.assertEqual(service.ratings_source(now, db)['status'], 'missing')  # no database yet
            con = sqlite3.connect(db)
            con.execute('CREATE TABLE other (x)')
            con.commit()
            self.assertEqual(service.ratings_source(now, db)['status'], 'missing')  # no ratings table yet
            con.execute('CREATE TABLE ratings (symbol TEXT, at TEXT)')
            con.commit()
            self.assertEqual(service.ratings_source(now, db)['status'], 'missing')  # no rating yet
            con.executemany('INSERT INTO ratings VALUES (?, ?)', [('AAPL', '2026-11-13T02:00:00Z'), ('MSFT', '2026-11-14T02:00:00Z')])
            con.commit()
            con.close()
            fresh = service.ratings_source(datetime(2026, 11, 15, 12, tzinfo=timezone.utc), db)
            self.assertEqual((fresh['status'], fresh['updatedAt'], fresh['staleAt'], fresh['staleAfterHours']),
                             ('fresh', '2026-11-14T02:00:00+00:00', '2026-11-16T02:00:00+00:00', 48.0))
            stale = service.ratings_source(now, db)
            self.assertEqual((stale['name'], stale['status']), ('Quant Desk ratings feed', 'stale'))
        items = alerts.eval_jobs({'sources': [stale]}, now)
        self.assertIn('job:Quant Desk ratings feed', json.dumps(items, default=str))
        with patch.object(service, 'ratings_source', return_value=stale):
            self.assertIn(stale, service.sources())

    def test_an_on_schedule_weekly_board_is_never_stale(self):
        """#3068: only the Wednesday reassess writes the board; a board written one Wednesday stays fresh until the
        next Wednesday's board ships (results PR and release inside two days), and the label names that writer."""
        wednesday = datetime(2026, 11, 18, 8, tzinfo=timezone.utc)
        row = service.leaderboard_source(wednesday.isoformat(), wednesday + timedelta(days=7 + 1, hours=23))
        self.assertEqual(row['status'], 'fresh')
        self.assertEqual(row['cadence'], 'weekly research loop (PC, Wednesdays)')
        self.assertEqual(service.leaderboard_source(wednesday.isoformat(), wednesday + timedelta(days=9, hours=1))['status'],
                         'stale')


if __name__ == '__main__':
    unittest.main()
