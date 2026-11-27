"""Warm restart (critic round 2 rank 5: R2-BB-04, R2-PPX-06, TV2-05): a deploy no longer blanks the plan and the market
read for 2-5 minutes.

Before: ``JOBS`` lived in memory only, so after every restart the Desk showed 'Next: Unknown', 'Execution preview
unavailable' and '8 jobs not fresh', and ``JOB_FNS`` ran the market read (7th) before the preview (12th), so the first
read after the 2026-10-08 06:39 UTC restart (source 8f4a752) had leanings for the 9 tracked assets only, not the sleeve
ETFs, for at least one 5-minute cycle.

Now (terminal/scheduler.py): the display-only jobs (``WARM_JOBS``) keep their last good value on the volume while the
loop runs, ``start`` restores it labelled ``restored`` before the first pass, the job reads ``restored`` (not
``fresh``) until its first fresh run, and the first pass runs the account, the preview, then the market read, which
reruns once when the first fresh preview lands. Order and account state are never restored and no job builds on a
restored value. ``tests/fixtures/preview_2026-10-08.json`` is the production plan of that restart (/api/desk
``plan.value`` at 06:44 UTC, trimmed to the plan's own fields). No network, no credentials, no sleep."""
import ast
import contextlib
from datetime import datetime, timedelta, timezone
import functools
import inspect
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py
from lab.desk import evidence, regime  # noqa: E402
from lab.core import activity
from tests import fsguard  # noqa: E402

# Every lab module that keeps LAB_LIVE_DIR from its import, imported now: WarmCase patches LAB_LIVE_DIR around every
# test, and the jobs it runs would import them inside that patch.
fsguard.pin_live_paths()

FIXTURE = ROOT / 'tests' / 'fixtures' / 'preview_2026-10-08.json'
WARM = ('preview', 'market_read', 'intel', 'brief', 'marketdata', 'risk', 'forward_benchmark')  # the book's risk since critic round 3, rank 8
NEVER_RESTORED = ('trader', 'probes', 'account', 'hedge', 'kalshi', 'ledger', 'backup', 'alerts', 'vetoes', 'notifications')
SLEEVE_ETFS = {'VNQ', 'EFA', 'DBC', 'EEM', 'LQD', 'IEF'}
TRACKED = {asset for asset, _, _ in regime.ASSETS}  # the 9 tracked assets
SHA = 'abcdef1234567890'
NOW = datetime(2026, 10, 8, 6, 45, tzinfo=timezone.utc)  # the fixture's restart: after its computed_at, before its session
LABELS = {'preview': 'Next-session preview', 'market_read': 'Market read (regime, gauges, leanings, bot plan)',
          'intel': 'Market intelligence', 'brief': 'Desk brief (AI only with BRIEF_AI=on and spend caps)',
          'marketdata': 'Cross-venue market data (mainnet public)',
          'risk': 'Book risk (vol, VaR, betas from daily bars; paper positions, display only)',
          'forward_benchmark': 'Forward sleeve benchmarks (declared reference, display only)'}


def fixture_plan(now=None):
    """The 2026-10-08 plan; with ``now``, its sessions moved to 3 h (US) and 5 h (crypto) after ``now``."""
    plan = json.loads(FIXTURE.read_text())
    if now is not None:
        plan['session_at'] = (now + timedelta(hours=3)).isoformat()
        plan['crypto']['session_at'] = (now + timedelta(hours=5)).isoformat()
    return plan


def iso(when):
    return when.astimezone(timezone.utc).isoformat(timespec='seconds')


class Alive:
    """The running scheduler thread, as ``scheduler.looping`` sees it."""

    def is_alive(self):
        return True


class OnePass:
    """A ``stop`` for ``scheduler.scheduler``: one pass, then the loop ends."""
    passes = 0

    def is_set(self):
        return self.passes >= 1

    def wait(self, seconds):
        self.passes += 1


class WarmCase(unittest.TestCase):
    """Every job record fresh (a new process), the volume a temporary directory, this build ``SHA``, the loop running."""

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.dir = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.warm = self.dir / 'warm'
        stack.enter_context(patch.dict(os.environ, {'LAB_LIVE_DIR': str(self.dir), 'DESK_COMMIT_SHA': SHA}))
        stack.enter_context(patch.object(scheduler, '_WORKER', Alive()))
        stack.enter_context(patch.object(scheduler, '_WARM_NOTED', set()))
        stack.enter_context(patch.dict(scheduler._JOB_ERRORS, clear=True))
        stack.enter_context(patch.dict(scheduler._RISK_AWAITS, account=False))
        stack.enter_context(patch.dict(scheduler._RISK_BOOK, positions=None, through=None))  # the last risk run (round 4)
        stack.enter_context(patch.dict(scheduler._RISK_BARS, clear=True))
        stack.enter_context(patch.dict(scheduler._FORWARD_BENCHMARK_SEEN, key=None))
        stack.enter_context(patch.object(activity, 'LOG', self.dir / 'activity.jsonl'))
        for name, job in scheduler.JOBS.items():
            stack.enter_context(patch.dict(job, {**{k: None for k in job}, 'runs': 0}))
        for runner in ('_MARKET_READ', '_VETO_JOB', '_NOTIFY', '_ALERTS_RUN', '_RISK', '_FORWARD_BENCHMARK'):
            stack.enter_context(patch.object(scheduler, runner, scheduler.Background(getattr(scheduler, runner).name,
                                                                                      getattr(scheduler, runner).still_running)))
        self.out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def plant(self, name, value, ok_at, source=SHA[:7], job=None):
        """A warm file as ``keep_warm`` writes it (``job``: a different name inside the file)."""
        self.warm.mkdir(exist_ok=True)
        (self.warm / f'{name}.json').write_text(json.dumps({'job': job or name, 'ok_at': ok_at, 'source': source, 'value': value}))

    def kept(self, name):
        path = self.warm / f'{name}.json'
        return json.loads(path.read_text()) if path.exists() else None

    def values(self, now):
        """A plausible good value of each warm job."""
        return {'preview': fixture_plan(now), 'market_read': {'at': iso(now), 'today': {'leanings': []}},
                'intel': {'at': iso(now), 'news': [{'headline': 'x'}]}, 'brief': {'at': iso(now), 'text': 'brief'},
                'marketdata': {'BTC': {'at': 1, 'index': 82000.0, 'rows': []}, 'ETH': {'at': 1, 'index': 2500.0, 'rows': []}},
                'risk': {'as_of': iso(now), 'coverage': {'positions': 33, 'with_bars': 33, 'uncovered': []},
                         'book': {'vol_1d_usd': 381.81, 'var95_1d_usd': 628.02, 'top5_pct_equity': 0.4494,
                                  'top5': ['DBC', 'VNQ', 'EFA', 'SPY', 'BTCUSD']}, 'scope': 'Paper Alpaca positions only.'},
                'forward_benchmark': {'schema': 1, 'as_of': iso(now), 'through': {'stocks': '2026-10-07', 'crypto': '2026-10-07'},
                                      'sleeves': {}, 'details': {}}}

    def plant_all(self, now, ago=timedelta(minutes=2)):
        for name, value in self.values(now).items():
            self.plant(name, value, iso(now - ago))

    def row(self, name):
        return next(s for s in service.sources() if s.get('job') == name)


# ------------------------------------------------------------------ keeping the last good value

class KeepWarm(WarmCase):
    def test_each_warm_job_keeps_its_last_good_value_with_its_time_and_build(self):
        now = datetime.now(timezone.utc)
        for name, value in self.values(now).items():
            if name == 'market_read':
                with patch.object(service, 'build_market_read', return_value=value):
                    scheduler.run_job(name, scheduler.market_read_job)
                scheduler._MARKET_READ.thread.join(10)
            else:
                scheduler.run_job(name, lambda value=value: value)
            self.assertIsNone(scheduler.JOBS[name]['error'], name)
            self.assertEqual(self.kept(name), {'job': name, 'ok_at': scheduler.JOBS[name]['ok_at'], 'source': SHA[:7],
                                               'value': value}, name)
        self.assertEqual(sorted(os.listdir(self.warm)), sorted(f'{n}.json' for n in WARM))  # renamed into place: no temp file

    def test_a_failed_run_keeps_the_last_good_file(self):
        scheduler.run_job('intel', lambda: {'news': ['good']})
        good = self.kept('intel')

        def failed_read():
            raise scheduler.ReadFailed('Alpaca timeout', {'error': 'timeout'})
        for fail in (lambda: 1 / 0, failed_read):
            scheduler.run_job('intel', fail)
            self.assertTrue(scheduler.JOBS['intel']['error'])
            self.assertEqual(self.kept('intel'), good)

    def test_no_other_job_is_kept(self):
        for name in scheduler.JOBS:
            if name not in WARM:
                scheduler.run_job(name, lambda name=name: {'value_of': name})
                self.assertIsNone(scheduler.JOBS[name]['error'], name)
        self.assertFalse(self.warm.exists())
        self.assertEqual(set(scheduler.WARM_JOBS), set(WARM))
        self.assertFalse(set(scheduler.WARM_JOBS) & set(NEVER_RESTORED))

    def test_nothing_is_kept_unless_the_scheduler_loop_runs(self):
        with patch.object(scheduler, '_WORKER', None):  # a test, the dev server, a one-off run_job
            scheduler.run_job('preview', lambda: {'status': 'preview'})
        self.assertFalse(self.warm.exists())

    def test_a_value_over_the_cap_is_not_kept_and_removes_the_older_file(self):
        with patch.object(scheduler, 'WARM_MAX_BYTES', 400):
            scheduler.run_job('brief', lambda: {'text': 'short'})
            self.assertEqual(self.kept('brief')['value'], {'text': 'short'})
            scheduler.run_job('brief', lambda: {'text': 'x' * 1000})
        self.assertIsNone(self.kept('brief'))  # a restart restores nothing older than the last good value
        self.assertEqual(scheduler.JOBS['brief']['value'], {'text': 'x' * 1000})  # the job itself is unaffected
        self.assertIn('warm restart: brief: not kept: a value over 400 bytes', self.out.getvalue())

    def test_an_unwritable_volume_never_fails_the_job(self):
        self.warm.write_text('a file where the directory should be')
        scheduler.run_job('intel', lambda: {'news': []})
        self.assertEqual((scheduler.JOBS['intel']['error'], scheduler.JOBS['intel']['value']), (None, {'news': []}))
        self.assertIn('warm restart: intel: not kept (FileExistsError)', self.out.getvalue())


# ------------------------------------------------------------------ restoring at start

class Restore(WarmCase):
    def start(self):
        """``scheduler.start`` as production runs it (volume mounted, not paused); returns every job's record as the
        scheduler thread would first see it."""
        seen = {}
        data = Path('/app/outputs/trading-desk/data')

        class Thread:
            def __init__(self, **kw):
                seen.update({n: dict(j) for n, j in scheduler.JOBS.items()})

            def start(self):
                pass

            def is_alive(self):
                return False
        with patch.object(scheduler, '_WORKER', None), patch.object(scheduler, 'DEV', False), \
                patch.object(scheduler, 'DATA', data), patch('pathlib.Path.read_text', return_value=f'/dev/vol {data} ext4 rw 0 0\n'), \
                patch.object(scheduler.threading, 'Thread', Thread), patch.dict(os.environ, {'DESK_PAUSE': ''}):
            scheduler.start(object())
        return seen

    def test_start_restores_the_warm_jobs_before_the_first_pass_labelled_restored(self):
        now = datetime.now(timezone.utc)
        ok_at = iso(now - timedelta(minutes=2))
        self.plant_all(now)
        seen = self.start()
        for name in WARM:
            job = seen[name]
            self.assertEqual((job['at'], job['ok_at'], job['error'], job['runs']), (None, None, None, 0), name)  # no run
            self.assertEqual({k: job['restored'][k] for k in ('ok_at', 'source')}, {'ok_at': ok_at, 'source': SHA[:7]}, name)
            label = {'ok_at': ok_at, 'source': SHA[:7]}
            if name == 'marketdata':  # a map of coin to snapshot: each snapshot carries the label
                self.assertEqual({c: s['restored'] for c, s in job['value'].items()}, {'BTC': label, 'ETH': label})
            else:
                self.assertEqual(job['value']['restored'], label, name)
        self.assertIn('warm restart: restored preview, market_read, intel, brief, marketdata, risk', self.out.getvalue())

    def test_a_restored_job_reads_restored_not_fresh_until_its_first_fresh_run(self):
        now = datetime.now(timezone.utc)
        self.plant_all(now)
        self.assertEqual(scheduler.restore_warm(), list(WARM))
        for name in WARM:
            row = self.row(name)
            self.assertEqual((row['status'], row['updatedAt']), ('restored', None), name)
            self.assertTrue(row['staleAt'], name)
            self.assertEqual(row['restored']['source'], SHA[:7], name)
            # past the window with no run of its own (a hung run included): stale, as a late job would be
            later = datetime.now(timezone.utc) + timedelta(seconds=3 * scheduler.CADENCE[name] + 5)
            self.assertEqual(service.job_status(service.job_snapshot(scheduler.JOBS[name]), scheduler.CADENCE[name], later)[0],
                             'stale', name)
        src = evidence.job_source(scheduler.JOBS['preview'], scheduler.CADENCE['preview'], now)
        self.assertEqual((src['status'], src['as_of'], src['reason']), ('stale', iso(now - timedelta(minutes=2)), 'restored_value'))
        with patch.object(service, 'build_market_read', side_effect=AssertionError('the restored read is served')):
            self.assertEqual(service.market_read()['restored']['source'], SHA[:7])
        for name in WARM:  # the first fresh run replaces value and label in one update
            scheduler.run_job(name, lambda name=name: {'fresh': name})
            row = self.row(name)
            self.assertEqual((row['status'], row['restored']), ('fresh', None), name)
            self.assertEqual(scheduler.JOBS[name]['value'], {'fresh': name})
        self.assertEqual(evidence.job_source(scheduler.JOBS['preview'], 3600, datetime.now(timezone.utc))['status'], 'ok')

    def test_a_failed_first_run_keeps_the_label_and_reads_failed(self):
        now = datetime.now(timezone.utc)
        self.plant_all(now)
        scheduler.restore_warm()
        scheduler.run_job('intel', lambda: 1 / 0)
        self.assertEqual(self.row('intel')['status'], 'error')
        self.assertEqual(scheduler.JOBS['intel']['value']['restored']['source'], SHA[:7])  # still labelled, never fresh

        def failed_read():
            raise scheduler.ReadFailed('Alpaca timeout', {'status': 'read_failed'})
        scheduler.run_job('preview', failed_read)  # the failure's own view replaces the restored plan, and its label
        self.assertEqual((scheduler.JOBS['preview']['value'], scheduler.JOBS['preview']['restored']), ({'status': 'read_failed'}, None))

    def test_a_restored_preview_whose_session_has_begun_is_dropped(self):
        plan = fixture_plan()  # 10:00 ET (14:00 UTC) on 2026-10-08, crypto 00:10 UTC on 10-09
        self.plant('preview', plan, '2026-10-08T06:41:23+00:00')
        self.assertEqual(scheduler.restore_warm(NOW), ['preview'])  # restarted at 06:45: still ahead, shown as restored
        self.assertEqual(scheduler.JOBS['preview']['value']['session_at'], plan['session_at'])
        for when in (datetime(2026, 10, 8, 14, 0, tzinfo=timezone.utc), datetime(2026, 10, 8, 14, 5, tzinfo=timezone.utc)):
            self.plant('preview', plan, iso(when - timedelta(minutes=2)))  # last good 2 minutes before the restart
            with patch.dict(scheduler.JOBS['preview'], value=None, restored=None):
                self.assertEqual(scheduler.restore_warm(when), [], when)  # at or after the session: never shown as next
                self.assertIsNone(scheduler.JOBS['preview']['value'])
        self.assertIn('warm restart: preview: not restored: a plan whose session has begun', self.out.getvalue())

    def test_a_crypto_part_whose_session_has_begun_is_dropped_alone(self):
        plan = fixture_plan()
        plan['crypto']['session_at'] = '2026-10-08T00:10:00+00:00'  # due before the restart
        self.plant('preview', plan, '2026-10-08T06:41:23+00:00')
        self.assertEqual(scheduler.restore_warm(NOW), ['preview'])
        value = scheduler.JOBS['preview']['value']
        self.assertNotIn('crypto', value)
        self.assertEqual(value['restored'], {'ok_at': '2026-10-08T06:41:23+00:00', 'source': SHA[:7], 'dropped': ['crypto']})
        self.assertEqual(value['sleeves'], plan['sleeves'])

    def test_other_plans_are_not_restored(self):
        for plan in ({'status': 'not_configured'}, {'status': 'no_upcoming_session'}, {**fixture_plan(), 'session_at': None}):
            self.plant('preview', plan, '2026-10-08T06:41:23+00:00')
            self.assertEqual(scheduler.restore_warm(NOW), [], plan)

    def test_bad_files_cost_only_their_own_job(self):
        self.plant_all(NOW)
        (self.warm / 'intel.json').write_text('{not json')
        self.plant('brief', {'text': 'b'}, iso(NOW), job='market_read')  # a file under another job's name
        self.plant('marketdata', {'BTC': {}}, iso(NOW - scheduler.WARM_MAX_AGE - timedelta(minutes=1)))  # an outage ago
        self.plant('market_read', {'at': 'x'}, iso(NOW + timedelta(minutes=5)))  # ahead of this clock
        self.plant('risk', self.values(NOW)['risk'], iso(NOW), source=7)  # no build named
        with patch.object(scheduler, 'WARM_MAX_BYTES', 200):
            self.assertEqual(scheduler.restore_warm(NOW), [])  # the preview file is over 200 bytes
        self.plant('preview', fixture_plan(), iso(NOW - timedelta(minutes=4)))
        self.assertEqual(scheduler.restore_warm(NOW), ['preview', 'forward_benchmark'])
        for name in ('market_read', 'intel', 'brief', 'marketdata', 'risk'):
            self.assertEqual((scheduler.JOBS[name]['value'], scheduler.JOBS[name]['restored']), (None, None), name)
        for name, text in (('intel', 'not restored (JSONDecodeError)'), ('brief', 'not restored: a malformed file'),
                           ('risk', 'not restored: a malformed file'),
                           ('marketdata', 'not restored: last good'), ('market_read', 'not restored: last good'),
                           ('preview', 'not restored: a file over 200 bytes')):
            self.assertIn(f'warm restart: {name}: {text}', self.out.getvalue())
        for value in ([1, 2], 'text', None):
            self.plant('brief', value, iso(NOW))
            self.assertEqual(scheduler.restore_warm(NOW), [], value)

    def test_a_value_this_process_has_is_never_replaced(self):
        self.plant_all(NOW)
        scheduler.JOBS['intel'].update(value={'own': 1}, runs=1, at=iso(NOW), ok_at=iso(NOW))
        scheduler.JOBS['brief'].update(runs=1, at=iso(NOW), error='ValueError: x')  # a run that failed: no value, but ran
        self.assertEqual(scheduler.restore_warm(NOW), ['preview', 'market_read', 'marketdata', 'risk', 'forward_benchmark'])
        self.assertEqual((scheduler.JOBS['intel']['value'], scheduler.JOBS['brief']['value']), ({'own': 1}, None))

    def test_no_fresh_value_is_built_on_a_restored_one(self):
        """The market read, the brief and the preview's change log take this process's values only (``current``)."""
        now = datetime.now(timezone.utc)
        self.plant_all(now)
        scheduler.restore_warm()
        built = {}
        with patch.object(regime, 'build', side_effect=lambda *a, **k: built.update(intel=a[0], plan=a[2]) or {}), \
                patch('lab.scanners.engine.scorecards', return_value={}), patch('lab.analyst.documents.load', return_value=None):
            service.build_market_read(offline=True)
        self.assertEqual(built, {'intel': None, 'plan': None})
        seen = {}
        with patch('lab.analyst.documents.load', return_value=None), patch.object(service, 'kalshi_live', return_value=None), \
                patch('lab.desk.brief.refresh', side_effect=lambda *a, **k: seen.update(intel=a[0], read=k['market_read']) or {}), \
                patch('lab.core.activity.recent', return_value=[]), patch('lab.scanners.engine.forecast_view', return_value={}):
            scheduler.brief_job()
        self.assertEqual(seen, {'intel': None, 'read': None})
        plan = fixture_plan(now)
        plan['orders'] = [{'side': 'buy', 'qty': 3, 'symbol': 'VNQ'}]
        self.plant('preview', plan, iso(now))
        with patch.dict(scheduler.JOBS['preview'], value=None, restored=None):
            scheduler.restore_warm()
            with patch('lab.trading.live.preview', return_value=plan):
                scheduler.run_job('preview', scheduler.preview)  # the same orders as the restored plan: still this
        self.assertIn('New plan. US session', activity.LOG.read_text())  # process's first plan, so it is logged

    def test_dev_and_desk_pause_restore_nothing(self):
        self.plant_all(datetime.now(timezone.utc))
        with patch.object(scheduler, '_WORKER', None), patch.object(scheduler, 'DEV', True):
            self.assertIsNone(scheduler.start(object()))
        data = Path('/app/outputs/trading-desk/data')
        with patch.object(scheduler, '_WORKER', None), patch.object(scheduler, 'DEV', False), patch.object(scheduler, 'DATA', data), \
                patch('pathlib.Path.read_text', return_value=f'/dev/vol {data} ext4 rw 0 0\n'), \
                patch.dict(os.environ, {'DESK_PAUSE': '1'}):
            self.assertIsNone(scheduler.start(object()))
        self.assertTrue(all(scheduler.JOBS[n]['value'] is None for n in WARM))


# ------------------------------------------------------------------ order and account state: never restored

ORDER_PATH = ('trader', 'crypto_session_alert', 'probes', 'account', 'hedge_job', 'kalshi_job', 'ledger_job')
MONEY_FILES = ['lab/predmarkets/kalshi_trader.py', 'lab/predmarkets/kalshi_perps.py', 'lab/predmarkets/paper_book.py',
               'lab/predmarkets/kalshi_account.py', 'lab/accounting/ledger.py',
               *sorted(str(p.relative_to(ROOT)) for d in ('trading', 'venues') for p in (ROOT / 'lab' / d).glob('*.py'))]


class Spy(dict):
    """A job record that notes every read made while an order-path job runs (``Spy.active``)."""
    active: list = []
    reads: list = []

    def __init__(self, name, record):
        super().__init__(record)
        self.name = name

    def _note(self, key):
        if Spy.active:
            Spy.reads.append((Spy.active[-1], self.name, key))

    def __getitem__(self, key):
        self._note(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        self._note(key)
        return super().get(key, default)

    def __iter__(self):
        self._note('*')
        return super().__iter__()

    def items(self):
        self._note('*')
        return super().items()

    def values(self):
        self._note('*')
        return super().values()

    def keys(self):
        self._note('*')
        return super().keys()


class TraderReadsNoRestoredValue(WarmCase):
    def test_grep_the_order_path_names_no_warm_job_and_no_warm_file(self):
        for fn in ORDER_PATH:
            src = inspect.getsource(getattr(scheduler, fn))
            named = set(re.findall(r"JOBS\[['\"](\w+)['\"]\]", src))
            self.assertLessEqual(named, set(NEVER_RESTORED), fn)
            self.assertNotRegex(src, r'\bcurrent\(|warm', fn)
        loop = inspect.getsource(scheduler.scheduler)
        self.assertEqual(set(re.findall(r"JOBS\[['\"](\w+)['\"]\]\['value'\]", loop)), {'trader'})  # the preview rerun
        for path in MONEY_FILES:
            text = (ROOT / path).read_text()
            self.assertNotRegex(text, r"\bJOBS\b|\bimport scheduler\b|from scheduler\b|['\"/]warm['\"/]", path)

    def test_one_pass_after_a_warm_restart_runs_every_order_job_on_fresh_state_only(self):
        now = datetime.now(timezone.utc)
        self.plant_all(now)
        for name in NEVER_RESTORED:  # files planted under the never-restored names are never opened
            self.plant(name, {'planted': name, 'orders': 9}, iso(now))
        self.assertEqual(scheduler.restore_warm(), list(WARM))
        Spy.reads.clear()
        spies = {name: Spy(name, scheduler.JOBS[name]) for name in WARM}

        def order_job(name, fn):
            @functools.wraps(fn)
            def run():
                Spy.active.append(name)
                try:
                    return fn()
                finally:
                    Spy.active.pop()
            return run

        def warm_fails():  # the warm jobs' first runs fail, so their restored values stay in JOBS the whole pass
            raise RuntimeError('upstream down')
        traded = []
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update({name: warm_fails for name in WARM})
        jobs.update({'trader': order_job('trader', scheduler.trader), 'probes': order_job('probes', scheduler.probes),
                     'account': order_job('account', scheduler.account), 'hedge': order_job('hedge', scheduler.hedge_job),
                     'kalshi': order_job('kalshi', scheduler.kalshi_job), 'ledger': order_job('ledger', scheduler.ledger_job)})

        class NoKalshi:
            configured = False

            def __init__(self, env):
                pass
        with patch.dict(scheduler.JOBS, spies), patch.dict(scheduler.JOB_FNS, jobs), \
                patch('lab.trading.live.run', side_effect=lambda: traded.append(1) or {'status': 'idle', 'id': 'r1', 'session': 'open'}), \
                patch('lab.trading.live.status', return_value={'account': {'equity': 100.0}, 'positions': []}), \
                patch('lab.trading.probe.run_due', return_value=[]), patch('lab.trading.probe.summary', return_value={'runs': 0}), \
                patch('lab.predmarkets.kalshi_perps.unwind_cycle', return_value={'status': 'flat', 'trades': []}), \
                patch('lab.predmarkets.kalshi_account.Kalshi', NoKalshi), patch('lab.accounting.ledger.sync', return_value={}), \
                patch.dict(os.environ, {'KALSHI_HEDGE': '0'}):
            scheduler.scheduler(OnePass())
            self.assertEqual(traded, [1])
            self.assertEqual(Spy.reads, [])  # no order-path job read any warm job's record
            for name in NEVER_RESTORED:
                self.assertNotIn('restored', scheduler.JOBS[name], name)
            self.assertEqual(scheduler.JOBS['trader']['value'], {'status': 'idle', 'id': 'r1', 'session': 'open', 'orders': 0})
            self.assertEqual(scheduler.JOBS['account']['value'], {'account': {'equity': 100.0}, 'positions': []})
            self.assertEqual(scheduler.JOBS['hedge']['value']['status'], 'off')
            self.assertTrue(scheduler.JOBS['kalshi']['error'].startswith('not_configured'))
            for name in WARM:  # failed and still labelled: shown as restored, never as current
                self.assertTrue(scheduler.JOBS[name]['error'] and scheduler.JOBS[name]['restored'], name)
        self.assertTrue(Spy.reads == [] and not Spy.active)


# ------------------------------------------------------------------ the first pass

class FirstPass(WarmCase):
    def loop(self, jobs, passes=1, clock=None, step=60, between=None):
        """``passes`` real ``scheduler.scheduler`` passes over ``jobs``; ``clock`` moves ``step`` seconds between passes
        and ``between(n)`` runs after pass ``n``."""
        class Stop:
            n = 0

            def is_set(self):
                return self.n >= passes

            def wait(self, seconds):
                self.n += 1
                if clock:
                    clock.now += step
                if between:
                    between(self.n)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(scheduler.JOB_FNS, jobs))
            if clock:
                stack.enter_context(patch.object(scheduler, 'time', clock))
            scheduler.scheduler(Stop())

    def test_the_first_pass_runs_the_account_then_the_preview_then_the_market_read(self):
        ran = []
        self.loop({name: (lambda name=name: ran.append(name) or {}) for name in scheduler.JOB_FNS})
        self.assertEqual(ran, list(scheduler.JOB_FNS))
        self.assertLess(ran.index('account'), ran.index('preview'))
        self.assertEqual(ran.index('market_read'), ran.index('preview') + 1)
        self.assertEqual(ran[0], 'trader')  # the trader still runs first: no order runs later than before
        self.assertLess(ran.index('intel'), ran.index('market_read'))  # the read is built on this pass's intel

    def test_the_market_read_reruns_once_when_the_first_fresh_preview_lands(self):
        class Clock:
            now = 1_790_000_000.0

            @classmethod
            def time(cls):
                return cls.now
        outcomes, ran = [ZeroDivisionError('first preview fails'), {'plan': 2}, {'plan': 3}], []

        def preview():
            ran.append('preview')
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(trader=lambda: {'orders': 1},  # each pass's trader sent orders: the preview reruns every pass
                    preview=preview, market_read=lambda: ran.append('market_read') or {'read': len(ran)})
        self.loop(jobs, passes=3, clock=Clock)
        # pass 1: the preview fails, the read runs (due); pass 2, a minute later: the first fresh preview lands and the
        # read reruns in that pass, 4 minutes before its cycle; pass 3: a later fresh preview, no rerun
        self.assertEqual(ran, ['preview', 'market_read', 'preview', 'market_read', 'preview'])

    def test_no_order_job_waits_on_the_preview_the_market_read_or_the_brief_in_any_pass(self):
        """The order jobs run before the preview, the market read and the brief in every pass: the first pass after a
        start, and a pass where the trader sent orders (the preview reruns). Before (develop before #705), the hedge ran
        after the market read (up to MARKET_READ_WAIT), and the ledger and Kalshi jobs after the read and the brief; the
        hedge never waited on the brief, and none of the three ran after the preview (about 53 s in production), which
        only #705's first commit, dad6967, did. They still run after the scanners and intel (the fast scan went on 2026-11-22), as on
        develop: only those two and the trader, probes and account come before the hedge."""
        class Clock:
            now = 1_790_000_000.0

            @classmethod
            def time(cls):
                return cls.now
        ran, passes = [], []
        jobs = {name: (lambda name=name: ran.append((len(passes), name)) or {}) for name in scheduler.JOB_FNS}
        jobs['trader'] = lambda: ran.append((len(passes), 'trader')) or {'orders': 1}
        # 2 passes 5 minutes apart: every job is due in the first, the 60 s and 300 s jobs and the preview in the second
        self.loop(jobs, passes=2, clock=Clock, step=300, between=passes.append)
        order_jobs, display = ('trader', 'probes', 'account', 'hedge', 'ledger', 'kalshi'), ('preview', 'market_read', 'brief')
        for n in (0, 1):
            names = [name for p, name in ran if p == n]
            self.assertTrue(set(order_jobs) | set(display) <= set(names), (n, names))
            self.assertLess(max(names.index(j) for j in order_jobs), min(names.index(j) for j in display), (n, names))
            self.assertEqual(names[:names.index('hedge')], ['trader', 'probes', 'account', 'scanners', 'intel'])

    def test_a_read_still_running_when_the_plan_lands_is_followed_by_one_read_on_the_plan(self):
        """The real market read job (``Background``): pass 1's preview fails and its read begins with no plan and is
        still running in pass 2, where the trader sent orders, so the preview reruns and lands. That pass neither waits
        for the read in flight nor counts it as the rerun; once it ends, the next pass begins one read, built on the
        plan, 3 minutes before the read's cycle, and no further one. Before, pass 2 joined the read in flight and
        dropped the rerun, so no read was built on the plan until the read's next cycle."""
        class Clock:
            now = 1_790_000_000.0

            @classmethod
            def time(cls):
                return cls.now
        gate, seen, calls, passes = threading.Event(), [], [], []

        def build():
            seen.append(scheduler.current('preview'))
            if len(seen) == 1:
                gate.wait(10)  # the first read is slow: still in flight in pass 2
            return {'at': 'x', 'built_on': (seen[-1] or {}).get('n')}
        outcomes = [ZeroDivisionError('first preview fails'), {'status': 'preview', 'n': 2}, {'status': 'preview', 'n': 3},
                    {'status': 'preview', 'n': 4}]

        def preview():
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

        def after(n):
            passes.append(n)
            if n == 2:  # the slow read ends between passes 2 and 3
                gate.set()
                scheduler._MARKET_READ.thread.join(10)
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(trader=lambda: {'orders': 1}, preview=preview,
                    market_read=lambda: calls.append(len(passes) + 1) or scheduler.market_read_job())
        with patch.object(service, 'build_market_read', side_effect=build), patch.object(scheduler, 'MARKET_READ_WAIT', 0.05):
            self.loop(jobs, passes=4, clock=Clock, between=after)
            scheduler._MARKET_READ.thread.join(10)
        self.assertEqual(calls, [1, 3])  # pass 1 (due) and pass 3 (the rerun); pass 2 did not wait on the read in flight
        self.assertEqual(seen, [None, {'status': 'preview', 'n': 3}])  # the rerun is built on the plan; once
        self.assertEqual(scheduler.JOBS['market_read']['value'], {'at': 'x', 'built_on': 3})
        self.assertIsNone(scheduler.JOBS['market_read']['error'])

    def test_a_cadence_pass_that_joins_the_earlier_read_keeps_the_rerun_owed(self):
        """As above, but pass 2 comes 5 minutes after pass 1, so the read is also due by its cadence while the read
        begun before the plan is still in flight: that pass's call joins the read in flight (``Background.call``, up to
        MARKET_READ_WAIT) and begins none, so it does not count as the rerun. The next pass, 15 s later and not due by
        cadence, begins the one read built on the plan; the pass after it begins none. A loop that cleared the rerun
        whenever the read job ran would leave the plan without a read until the read's next cycle."""
        class Clock:
            now = 1_790_000_000.0

            @classmethod
            def time(cls):
                return cls.now
        gate, seen, calls, passes = threading.Event(), [], [], []

        def build():
            seen.append(scheduler.current('preview'))
            if len(seen) == 1:
                gate.wait(10)  # the first read is slow: still in flight through pass 2
            return {'at': 'x', 'built_on': (seen[-1] or {}).get('n')}
        outcomes = [ZeroDivisionError('first preview fails'), {'status': 'preview', 'n': 2}, {'status': 'preview', 'n': 3},
                    {'status': 'preview', 'n': 4}]

        def preview():
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

        def after(n):
            passes.append(n)
            Clock.now += 300 if n == 1 else 15  # pass 2: the read is due by cadence; passes 3 and 4: it is not
            if n == 2:  # the slow read ends after pass 2
                gate.set()
                scheduler._MARKET_READ.thread.join(10)
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(trader=lambda: {'orders': 1}, preview=preview,  # orders each pass: the preview lands in pass 2
                    market_read=lambda: calls.append(len(passes) + 1) or scheduler.market_read_job())
        with patch.object(service, 'build_market_read', side_effect=build), patch.object(scheduler, 'MARKET_READ_WAIT', 0.05):
            self.loop(jobs, passes=4, clock=Clock, step=0, between=after)
            scheduler._MARKET_READ.thread.join(10)
        self.assertEqual(calls, [1, 2, 3])  # pass 1 and 2 by cadence (2 joins the read in flight), pass 3 the rerun
        self.assertEqual(seen, [None, {'status': 'preview', 'n': 3}])  # pass 2 began no read; the rerun is on the plan
        self.assertEqual(scheduler.JOBS['market_read']['value'], {'at': 'x', 'built_on': 3})
        self.assertIsNone(scheduler.JOBS['market_read']['error'])

    def test_a_cadence_pass_whose_joined_read_ends_within_the_wait_keeps_the_rerun_owed(self):
        """#716 (#705 item): the sibling of the test above in which the read pass 2 joins (begun in pass 1, before the
        plan landed) ends within MARKET_READ_WAIT, 0.2 s into the join. That read finished, so no read is in flight
        after the call, yet it was not built on the plan: the rerun stays owed, and pass 3 begins the one read on the
        plan. A loop that cleared the rerun once no read was in flight after the call (the surviving mutant: ``not
        _MARKET_READ.progress()[1]`` for ``progress()[0] != began``) would leave the plan without a read until the
        read's next cycle."""
        class Clock:
            now = 1_790_000_000.0

            @classmethod
            def time(cls):
                return cls.now
        gate, seen, calls, passes = threading.Event(), [], [], []

        def build():
            seen.append(scheduler.current('preview'))
            if len(seen) == 1:
                gate.wait(10)  # the first read is slow: in flight until 0.2 s into pass 2's join
            return {'at': 'x', 'built_on': (seen[-1] or {}).get('n')}
        outcomes = [ZeroDivisionError('first preview fails'), {'status': 'preview', 'n': 2}, {'status': 'preview', 'n': 3},
                    {'status': 'preview', 'n': 4}]

        def preview():
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

        def read():
            calls.append(len(passes) + 1)
            if len(passes) == 1:  # pass 2: the loop has read progress() already; the earlier read ends 0.2 s into the join
                threading.Timer(0.2, gate.set).start()
            return scheduler.market_read_job()

        def after(n):
            passes.append(n)
            Clock.now += 300 if n == 1 else 15  # pass 2: the read is due by cadence; passes 3 and 4: it is not
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(trader=lambda: {'orders': 1}, preview=preview, market_read=read)  # the preview lands in pass 2
        with patch.object(service, 'build_market_read', side_effect=build), patch.object(scheduler, 'MARKET_READ_WAIT', 5):
            self.loop(jobs, passes=4, clock=Clock, step=0, between=after)
            scheduler._MARKET_READ.thread.join(10)
        self.assertEqual(calls, [1, 2, 3])  # pass 1 and 2 by cadence (2 joins the read, which ends), pass 3 the rerun
        self.assertEqual(seen, [None, {'status': 'preview', 'n': 3}])  # pass 2 began no read; the rerun is on the plan
        self.assertEqual(scheduler.JOBS['market_read']['value'], {'at': 'x', 'built_on': 3})
        self.assertIsNone(scheduler.JOBS['market_read']['error'])

    def test_the_10_08_fixture_read_covers_the_sleeve_etfs_after_the_first_pass(self):
        """The 06:39 UTC restart of 2026-10-08, cold (no warm files): the first pass builds the market read on the
        fresh plan, so its leanings cover the plan's ETFs, not only the 9 tracked assets."""
        plan = fixture_plan(datetime.now(timezone.utc))
        build = service.build_market_read
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(account=lambda: {'positions': []}, preview=scheduler.preview, market_read=scheduler.market_read_job)
        with patch('lab.trading.live.preview', return_value=plan), \
                patch.object(service, 'build_market_read', side_effect=lambda: build(offline=True)), \
                patch('lab.scanners.engine.scorecards', return_value={}), patch('lab.analyst.documents.load', return_value=None), \
                patch.object(service, 'kalshi_live', return_value=None):
            self.loop(jobs)
            scheduler._MARKET_READ.thread.join(30)
        read = scheduler.JOBS['market_read']
        self.assertIsNone(read['error'])
        rows = read['value']['today']['leanings']
        self.assertEqual({r['asset'] for r in rows if r['universe'] == 'tracked'}, TRACKED)
        self.assertEqual({r['asset'] for r in rows if r['universe'] == 'sleeve'}, SLEEVE_ETFS)



# ------------------------------------------------------------------ the book's risk (critic round 3, rank 8)

ACCOUNT = {'account': {'status': 'current', 'equity': 98906.55}, 'sleeves': {'etf-sma-trend': {'shares': {'SPY': 11}}},
           'positions': [{'symbol': 'SPY', 'asset_class': 'us_equity', 'market_value': 9311.28, 'owners': ['etf-sma-trend']}]}
FAILED = object()  # an account pass whose read fails
# lab.trading.live.status's value on a failed read (account: {status: 'failed', ...}); the scheduler's account job publishes it
FAILED_ACCOUNT = {'account': {'status': 'failed', 'error': 'ReadTimeout: timed out', 'failed_at': '2026-10-08T14:44:00+00:00',
                              'last_good_at': None}, 'sleeves': {}, 'error': 'ReadTimeout'}


def reads_lab_risk(source: str) -> list[int]:
    """The lines of ``source`` that import lab.desk.risk, in any absolute spelling (module level or inside a function)."""
    out = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Import):
            hit = any(a.name == 'lab.desk.risk' or a.name.startswith('lab.desk.risk.') for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            module = n.module or ''
            hit = module == 'lab.desk.risk' or module.startswith('lab.desk.risk.') or (
                module == 'lab.desk' and any(a.name == 'risk' for a in n.names))
        else:
            hit = False
        if hit:
            out.append(n.lineno)
    return out


class BookRiskJob(WarmCase):
    """``risk``: an hourly display job (lab/desk/risk.py) whose first pass comes after the account and the preview, restorable
    on a warm restart like the market read, never read by an order job, and whose failure fails only itself."""
    loop = FirstPass.loop

    def test_registered_hourly_after_the_account_the_preview_and_every_order_job(self):
        order = list(scheduler.JOB_FNS)
        self.assertEqual((scheduler.CADENCE['risk'], scheduler.JOB_FNS['risk']), (3600, scheduler.risk_job))
        self.assertIn('risk', scheduler.WARM_JOBS)
        for name in ('trader', 'probes', 'account', 'hedge', 'ledger', 'kalshi', 'preview', 'market_read'):
            self.assertLess(order.index(name), order.index('risk'), name)
        ran = []
        self.loop({name: (lambda name=name: ran.append(name) or {}) for name in scheduler.JOB_FNS})
        self.assertLess(max(ran.index('account'), ran.index('preview')), ran.index('risk'))  # the first pass
        self.assertEqual(self.row('risk')['cadence'], 'every 60 min')

    def test_the_first_pass_builds_the_risk_on_that_pass_account_read(self):
        seen = []
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(account=lambda: ACCOUNT, risk=scheduler.risk_job)
        with patch('lab.desk.risk.refresh', side_effect=lambda account, **_: seen.append(account) or {'book': {'vol_1d_usd': 1.0}}):
            self.loop(jobs)
            scheduler._RISK.thread.join(10)
        self.assertEqual(seen, [ACCOUNT])
        job = scheduler.JOBS['risk']
        self.assertEqual((job['value'], job['error'], job['runs']), ({'book': {'vol_1d_usd': 1.0}}, None, 1))
        self.assertEqual(self.kept('risk')['value'], {'book': {'vol_1d_usd': 1.0}})  # kept warm for the next restart

    def test_a_failure_fails_only_the_risk_job(self):
        from lab.desk import risk
        for fail, text in ((risk.Unavailable('no current Alpaca account read'), 'no current Alpaca account read'),
                           (ZeroDivisionError('bad bars'), 'ZeroDivisionError: bad bars')):
            with self.subTest(text=text), patch.dict(scheduler.JOBS['risk'], value={'last': 'good'}, error=None), \
                    patch.object(scheduler, '_RISK', scheduler.Background('risk', scheduler._RISK.still_running)):
                ran = []
                jobs = {name: (lambda name=name: ran.append(name) or {'ok': name}) for name in scheduler.JOB_FNS}
                jobs['risk'] = scheduler.risk_job
                with patch('lab.desk.risk.refresh', side_effect=fail):
                    self.loop(jobs)
                    scheduler._RISK.thread.join(10)
                self.assertEqual(ran, [n for n in scheduler.JOB_FNS if n != 'risk'])  # every other job ran, after it too
                self.assertEqual(scheduler.JOBS['risk']['error'], text)
                self.assertEqual(self.row('risk')['status'], 'error')
                for name in ('trader', 'account', 'marketdata', 'notifications'):
                    self.assertIsNone(scheduler.JOBS[name]['error'], name)
                self.assertEqual(scheduler.JOBS['risk']['value'], {'last': 'good'})  # a failure publishes no value

    def test_without_an_account_read_the_job_fails_and_serves_nothing_current(self):
        from lab.desk import risk
        for account in (None, {'account': {'status': 'failed', 'error': 'timeout'}, 'sleeves': {}}):
            with self.assertRaises(risk.NoAccount):
                risk.refresh(account, headers={'k': 'v'}, fetch=lambda url, headers: self.fail('read bars without an account'))

    def outage(self, outcomes, bars=None, passes=3):
        """``passes`` real passes a minute apart, the real risk job and an account job whose outcome per pass is
        ``outcomes`` (``ACCOUNT``, or ``FAILED``: the failed read lab.trading.live.status serves, published as a failed read).
        The bar read (``lab.desk.risk.fetch_bars``) is counted; ``bars`` is what it returns (default: one bar per symbol)."""
        class Clock:
            now = 1_790_000_000.0

            @classmethod
            def time(cls):
                return cls.now
        outcomes, reads, passes_seen = list(outcomes), [], []

        def account():
            out = outcomes.pop(0)
            if out is FAILED:
                raise scheduler.ReadFailed('Alpaca account read failed: ReadTimeout: timed out', FAILED_ACCOUNT)
            return out

        def fetch_bars(symbols, now, headers, fetch=None):
            reads.append((len(passes_seen), [s for s, _ in symbols]))
            return bars if bars is not None else ({s: [{'t': '2026-10-07T04:00:00Z', 'c': 1.0}] for s, _ in symbols}, {})
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(account=account, risk=scheduler.risk_job)
        with patch('lab.trading.safety.market_data_headers', return_value={'APCA-API-KEY-ID': 'PKTEST'}), \
                patch('lab.desk.risk.fetch_bars', side_effect=fetch_bars), \
                patch('lab.desk.risk.build', side_effect=lambda account, bars, now, **_: {'book': {'vol_1d_usd': 1.0}, 'n': len(bars)}):
            self.loop(jobs, passes=passes, clock=Clock, step=60, between=passes_seen.append)
            if scheduler._RISK.thread:
                scheduler._RISK.thread.join(10)
        return reads

    def test_an_account_outage_costs_the_risk_one_pass_not_its_hour(self):
        """Review of #731: pass 1's account read fails, so the risk run fails without reading a bar; the account
        recovers a minute later (pass 2) and the risk job runs in that pass, 59 minutes before its cadence, and not
        again in pass 3. Before, it waited the hour, failing (an ops/jobs/alerts.py ``job:`` item) while the account row was
        fresh again."""
        reads = self.outage([FAILED, ACCOUNT, ACCOUNT])
        self.assertEqual(reads, [(1, ['BTCUSD', 'SPY', 'TLT'])])  # one bar read, in pass 2, on pass 2's account read
        job = scheduler.JOBS['risk']
        self.assertEqual((job['value'], job['error'], job['runs']), ({'book': {'vol_1d_usd': 1.0}, 'n': 3, 'sources': {}}, None, 2))
        self.assertEqual(self.row('risk')['status'], 'fresh')
        self.assertFalse(scheduler._RISK_AWAITS['account'])

    def test_no_early_rerun_while_the_account_fails_or_after_the_bar_read_fails(self):
        """The early rerun waits for a current account read (a run while it still fails would fail the same way), and
        a failure of the job's own bar read waits for the cadence, as every hourly display job's does: no bar request
        every minute through a market-data outage."""
        reads = self.outage([FAILED, FAILED, ACCOUNT])
        self.assertEqual(reads, [(2, ['BTCUSD', 'SPY', 'TLT'])])  # not in pass 2 (the account still failed), in pass 3
        self.assertEqual(scheduler.JOBS['risk']['runs'], 2)
        self.assertIsNone(scheduler.JOBS['risk']['error'])
        with patch.dict(scheduler.JOBS['risk'], value=None, at=None, error=None, runs=0), \
                patch.object(scheduler, '_RISK', scheduler.Background('risk', scheduler._RISK.still_running)):
            reads = self.outage([ACCOUNT, ACCOUNT, ACCOUNT], bars=({}, {'stocks': {'error': 'HTTP 500'}, 'crypto': {'error': 'HTTP 500'}}))
            self.assertEqual(reads, [(0, ['BTCUSD', 'SPY', 'TLT'])])  # pass 1 only
            self.assertEqual(scheduler.JOBS['risk']['runs'], 1)
            self.assertEqual(scheduler.JOBS['risk']['error'], 'no daily bars: stocks: HTTP 500; crypto: HTTP 500')
            self.assertFalse(scheduler._RISK_AWAITS['account'])

    def test_a_run_in_flight_or_a_failing_predicate_owes_nothing(self):
        with patch.dict(scheduler.JOBS['account'], value=ACCOUNT), patch.dict(scheduler._RISK_AWAITS, account=True):
            self.assertTrue(scheduler.risk_owed())
            with patch.object(scheduler._RISK, 'progress', return_value=(2, True)):
                self.assertFalse(scheduler.risk_owed())  # the run in flight publishes its own outcome
            with patch.dict(scheduler.JOBS['account'], value=FAILED_ACCOUNT):
                self.assertFalse(scheduler.risk_owed())
        with patch.dict(scheduler.OWED, risk=lambda: 1 / 0):
            self.assertFalse(scheduler.owed('risk'))  # never raises: the loop goes on, the job runs at its cadence
        self.assertFalse(scheduler.owed('trader'))

    def test_no_order_path_reads_the_risk(self):
        # lab imports are absolute (ruff TID252, #2231): ``from lab.desk import book, risk``, ``from lab.desk.risk import x``
        # and ``import lab.desk.risk``; reads_lab_risk also sees a parenthesised multi-line import the pattern cannot
        pattern = r"JOBS\[['\"]risk|lab\.desk\.risk|import risk\b|from lab\.desk import [^\n]*\brisk\b|risk_job|_RISK\b"
        for fn in ORDER_PATH:
            self.assertNotRegex(inspect.getsource(getattr(scheduler, fn)), pattern, fn)
        for path in MONEY_FILES:
            source = (ROOT / path).read_text()
            self.assertNotRegex(source, pattern, path)
            self.assertEqual(reads_lab_risk(source), [], path)
        # lab/desk/risk.py imports no order code: lab.desk.book (the legs' split), lab.desk.regime (the NYSE calendar and, since #760,
        # its bar-settle rule; since #3049 its crypto-plan predicate) and lab.trading.safety (the market-data headers) are its only lab modules
        tree = ast.parse((ROOT / 'lab' / 'desk' / 'risk.py').read_text())
        froms = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        self.assertFalse(any(n.level for n in froms))  # relative imports are banned, so none can hide here
        lab_imports = {f'{n.module}:{a.name}' for n in froms if n.module == 'lab' or (n.module or '').startswith('lab.')
                       for a in n.names}
        self.assertEqual(lab_imports, {'lab.desk:book','lab.desk.regime:last_closed_session', 'lab.desk.regime:bars_through',
                                       'lab.desk.regime:usable_session', 'lab.desk.regime:crypto_unavailable',
                                       'lab.trading:safety'})

    def test_the_risk_guard_sees_every_spelling_of_an_import(self):
        for src in ('from lab.desk import book, risk', 'from lab.desk import (\n    book,\n    risk,\n)', 'from lab.desk.risk import x',
                    'import lab.desk.risk', 'import lab.desk.risk as r', 'from lab.desk import risk as r',
                    'def f():\n    from lab.desk import risk'):
            self.assertTrue(reads_lab_risk(src), src)
        for src in ('from lab.desk import book, risk_parity', 'from lab.desk.book import risk', 'import lab.desk.riskless'):
            self.assertFalse(reads_lab_risk(src), src)


class ForwardBenchmarkJob(unittest.TestCase):
    """A display read runs behind Background, not on HTTP or an order job's call stack."""

    def test_job_uses_bounded_background_publication(self):
        from lab.accounting import forward_benchmark
        key = ({'stocks': '2026-10-08', 'crypto': '2026-10-08'}, (42, 400))
        with patch.object(scheduler, 'forward_benchmark_key', return_value=key), \
             patch.dict(scheduler._FORWARD_BENCHMARK_SEEN, key=None), \
             patch.object(forward_benchmark, 'refresh', return_value={'fixture': True}) as refresh, \
             patch.object(scheduler._FORWARD_BENCHMARK, 'call', side_effect=lambda fn, wait: fn()) as background:
            self.assertEqual(scheduler.forward_benchmark_job(), {'fixture': True})
            self.assertEqual(background.call_args.args[1], scheduler.FORWARD_BENCHMARK_WAIT)
            self.assertEqual(scheduler._FORWARD_BENCHMARK_SEEN['key'], key)
            refresh.assert_called_once_with()

    def test_new_valuation_or_completed_session_owes_one_run_not_a_duplicate(self):
        prior = ({'stocks': '2026-10-07', 'crypto': '2026-10-08'}, (42, 400))
        with patch.dict(scheduler._FORWARD_BENCHMARK_SEEN, key=prior), \
             patch.object(scheduler, 'forward_benchmark_key', return_value=prior) as key, \
             patch.object(scheduler._FORWARD_BENCHMARK, 'progress', return_value=(1, False)) as progress:
            self.assertFalse(scheduler.forward_benchmark_owed())
            key.return_value = (prior[0], (43, 500))
            self.assertTrue(scheduler.forward_benchmark_owed())
            progress.return_value = (2, True)
            self.assertFalse(scheduler.forward_benchmark_owed())
            progress.return_value = (2, False)
            key.return_value = ({'stocks': '2026-10-08', 'crypto': '2026-10-08'}, prior[1])
            self.assertTrue(scheduler.forward_benchmark_owed())

    def test_no_order_path_reads_the_benchmark(self):
        for fn in ORDER_PATH:
            self.assertNotIn('forward_benchmark', inspect.getsource(getattr(scheduler, fn)), fn)
        for path in MONEY_FILES:
            self.assertNotIn('forward_benchmark', (ROOT / path).read_text(), path)


class DeployReviewPlaybook(unittest.TestCase):
    """docs/process/deploy-review-playbook.md tells the deploy-review routine which /api/system rows read ``restored`` right
    after a deploy and are not a finding. It names every ``WARM_JOBS`` job (review of #731: the book's risk joined
    ``WARM_JOBS`` and the list did not, so the next review could report its restored row as a finding)."""
    NAMES = {'preview': 'preview', 'market_read': 'market read', 'intel': 'intel', 'brief': 'brief',
             'marketdata': 'market data', 'risk': 'book risk', 'forward_benchmark': 'forward benchmarks'}  # each warm job as the playbook names it

    def test_the_restored_rows_it_names_are_the_warm_jobs(self):
        text = ' '.join((ROOT / 'docs' / 'process' / 'deploy-review-playbook.md').read_text().split())
        listed = re.search(r"`status` `restored` \((.+?) showing their last good value", text).group(1)
        self.assertEqual(set(self.NAMES), set(scheduler.WARM_JOBS))  # a new warm job is named here and in the playbook
        for job, name in self.NAMES.items():
            self.assertIn(name, listed, job)


if __name__ == '__main__':
    unittest.main()
