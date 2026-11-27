"""Read-only terminal: auth, routes and resilient API views."""
import base64
import contextlib
import copy
from datetime import datetime, timedelta, timezone
import gzip
import http.client
import io
import json
import os
import math
import re
import sqlite3
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'terminal'))  # the service's own modules
import scheduler  # terminal/scheduler.py: the jobs moved there (#338); a test that changes a job patches it there
import service
from tests import fsguard, netguard

netguard.install()  # no test here may reach a venue
fsguard.pin_live_paths()  # tests/__init__.py set the run's LAB_LIVE_DIR before service; tests here patch it

# docs/ is not in the Docker build context (.dockerignore), so tests that read it run in CI from the full checkout.
SPEC = Path(__file__).resolve().parents[2] / 'docs' / 'product' / 'ui-contract.md'
PASSWORD = 'fixture-password-with-32-characters'
AUTH = 'Basic ' + base64.b64encode(('desk:' + PASSWORD).encode()).decode()


SYSTEM_BUDGET_BYTES = 86_000  # /api/system on the test fixtures with the journal at its cap (budget_journal_root): 81.9 kB measured 2026-11-21 plus 5% (#2261, #2765; #2822 cut it from about 108 kB)
SYSTEM_BUDGET_MS = 250  # /api/system build time on the test fixtures, median of five (#2261)


def budget_journal_root(d: Path, extra_ledger: str = '') -> Path:
    """A fixed docs tree for the /api/system budget (#2765): the journal at its cap, so neither a new LEDGER.md line nor a
    new release note moves the measured body. ENTRIES_MAX - RELEASES_SHOWN decisions and RELEASES_SHOWN releases, all
    dated after any real record, each long enough to fill TEXT_MAX and DETAIL_MAX; ``extra_ledger`` is appended to it."""
    from lab.desk import journal
    words = ' '.join(f'word{i:03d}' for i in range(120))  # about 960 characters: past DETAIL_MAX once clipped
    n = journal.ENTRIES_MAX - journal.RELEASES_SHOWN
    ledger = d / journal.LEDGER
    ledger.parent.mkdir(parents=True)
    ledger.write_text(''.join(f'- User decision (2099-01-{1 + i % 28:02d}): sleeve-{i:02d} {words}\n' for i in range(n)) + extra_ledger)
    notes = d / 'docs' / 'releases'
    notes.mkdir(parents=True)
    for i in range(journal.RELEASES_SHOWN):
        prs = ''.join(f'- #{9000 + i * 30 + k} feat(x): a release note line long enough to fill the detail (`claude/x-{k}`; backend-engineer)\n'
                      for k in range(25))
        # a title long enough to fill TEXT_MAX, as a decision's does, so a decision taking a release's place moves nothing
        title = f'Release 2099-02-{1 + i:02d} 12:00 ' + words[:200]
        (notes / f'2099-02-{1 + i:02d}-1200.md').write_text(f'# {title}\n\n## Pull requests in this release\n\n{prs}')
    return d


@contextlib.contextmanager
def budget_journal(extra_ledger: str = ''):
    """/api/system builds its journal from budget_journal_root instead of the checkout's docs (#2765)."""
    from lab.desk import journal
    build = journal.build
    with tempfile.TemporaryDirectory() as d:
        root = budget_journal_root(Path(d), extra_ledger)
        with patch.object(journal, 'build', lambda _root, now=None: build(root, now)):
            yield


def system_body() -> bytes:
    return json.dumps(service.system(), default=str).encode()


class ServiceTests(unittest.TestCase):
    def setUp(self):
        once = patch.object(scheduler, '_WORKER', None)  # start() runs one loop per process (#405): none leaks (#496)
        once.start()
        self.addCleanup(once.stop)
        self.dir = tempfile.TemporaryDirectory()
        live = Path(self.dir.name)
        from lab.trading import perps
        from lab.predmarkets import kalshi_names
        from lab.accounting import ledger
        from lab.scanners import engine as scanners, tokenized
        from lab.data import loaders as data
        from lab.core import activity
        from lab.marketdata import board, fills
        self.patches = [patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD,
                                                'LAB_LIVE_DIR': self.dir.name,
                                                'BACKUP_DIR': self.dir.name}),
                        patch.dict(data._SNAPSHOT_FALLBACK, {}, clear=True),
                        patch.object(activity, 'LOG', live / 'activity.jsonl'),
                        patch.object(ledger, 'DB', live / 'ledger.sqlite'),
                        patch.object(scanners, 'DB', live / 'scanners.sqlite'),
                        patch.object(fills, 'DB', live / 'fill_quality.sqlite'),
                        patch.object(board, 'DB', live / 'cross_history.sqlite'),
                        patch.object(perps, 'LIVE_DIR', live),
                        # /api/desk names Kalshi tickers; offline, a name falls back to its ticker
                        patch.object(kalshi_names, 'fetch_market', side_effect=OSError('offline in tests')),
                        patch.object(tokenized, 'gap_signals', side_effect=OSError('offline in tests'))]
        for p in self.patches:
            p.start()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()
        for p in self.patches:
            p.stop()
        try:
            self.dir.cleanup()
        except OSError:
            pass

    def status(self, path, data=None, headers=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, data=data, headers=headers or {})) as r:
                return r.status, json.loads(r.read() or b'null') if r.headers.get_content_type() == 'application/json' else None
        except urllib.error.HTTPError as e:
            return e.code, None

    def raw(self, path, headers=None):
        """One GET, redirects not followed: (status, Location)."""
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            conn.request('GET', path, headers=headers or {})
            r = conn.getresponse()
            r.read()
            return r.status, r.getheader('Location')
        finally:
            conn.close()

    def test_the_service_suite_is_offline_and_the_desk_cold_start_reads_no_venue(self):
        """The Docker build runs this suite: a venue call fails the test instead of reaching the venue."""
        import socket
        for host in ('api.binance.com', 'api.bybit.com', 'api.exchange.coinbase.com', 'api.elections.kalshi.com'):
            with self.assertRaises(OSError):
                socket.create_connection((host, 443), timeout=1)
        self.assertEqual(len(netguard.attempts()), 4)
        netguard.reset()
        # cold start, as in the image: no job has run yet and there is no scheduler
        cold = {name: dict(job, value=None, at=None, error=None) for name, job in service.JOBS.items()}
        with patch.dict(service.JOBS, cold), patch.object(service, 'DEV', False):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertIsNone(desk['cross_venue'])  # production (not dev) never snapshots on a request
        self.assertEqual(netguard.attempts(), [])
        self.assertEqual(desk['env'], 'production')
        with patch.dict(service.JOBS, cold), patch.object(service, 'DEV', False), patch.dict(os.environ, {'STAGING': '1'}):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual((code, desk['env']), (200, 'staging'))  # the staging preview says so in every payload

    def test_the_latest_session_report_carries_its_daily_loss_block(self):
        # #1196's breaker: the Desk and Execution say "Daily loss limit: adds held" from accounts.last_run.daily_loss
        loss = {'limit': 0.03, 'equity': 96.0, 'last_equity': 100.0, 'change': -4.0, 'change_pct': -0.04, 'tripped': True, 'reason': None}
        run = {'id': 'run-2026-10-23-open', 'at': '2026-10-23T13:35:00+00:00', 'session': 'open', 'orders': [], 'daily_loss': loss}
        self.assertEqual(service.slim_run(run)['daily_loss'], loss)
        self.assertNotIn('daily_loss', service.slim_run({k: v for k, v in run.items() if k != 'daily_loss'}))

    def test_a_serving_process_answers_the_desk_from_its_warm_build(self):
        # product critic 2026-10-23: /api/desk took 1.5 to 1.8 s a poll. Off (tests, scripts): every read builds.
        builds, t = [], [1000.0]
        clock = lambda: t[0]
        def fake():
            builds.append(t[0])
            return {'at': len(builds)}
        stop = threading.Event()
        stop.set()  # the warm thread exits at once; the reads below drive every build
        with patch.object(service, 'desk', fake), patch.dict(service._DESK_CACHE, {'on': False}):
            self.assertEqual([service.desk_body(clock, stop), service.desk_body(clock, stop)], [{'at': 1}, {'at': 2}])
        builds.clear()
        with patch.object(service, 'desk', fake), patch.dict(service._DESK_CACHE, {'on': True, 'body': None, 'built': float('-inf'),
                                                                                 'read': float('-inf'), 'warming': True}):
            self.assertEqual(service.desk_body(clock, stop), {'at': 1})  # cold: this read builds
            t[0] += service.DESK_STALE_S - 1
            self.assertEqual(service.desk_body(clock, stop), {'at': 1})  # inside the stale bound: from memory
            t[0] += 2
            self.assertEqual(service.desk_body(clock, stop), {'at': 2})  # too old to serve: built again
            service.desk_drop()
            self.assertEqual(service.desk_body(clock, stop), {'at': 3})  # an inbox write dropped it
            service._DESK_CACHE['warming'] = False
            stop.clear()
            ticking = lambda: t.__setitem__(0, t[0] + 1) or t[0]  # one clock for every read: a second per call
            with patch.object(service, 'DESK_REBUILD_S', 0.01), patch.object(service, 'DESK_WATCHED_S', 10 ** 6):
                service.desk_body(ticking, stop)  # starts the warm thread, which rebuilds while the body is read
                for _ in range(200):
                    if len(builds) >= 5:
                        break
                    time.sleep(0.01)
                stop.set()
                for _ in range(500):  # the thread is done before the patches go, so it never builds a real desk
                    if not service._DESK_CACHE['warming']:
                        break
                    time.sleep(0.01)
            self.assertFalse(service._DESK_CACHE['warming'])
            self.assertGreaterEqual(len(builds), 5)

    def test_the_desk_core_view_leaves_out_what_no_page_reads_and_the_default_keeps_it(self):
        # critique round 3, R3-BB-15: the 30 s poll reads ?view=core; the routines' default body is unchanged
        body = {'at': '2026-10-08T14:44:49+00:00', 'intel': {'standouts': [{'symbol': 'AAPL'}] * 5, 'overview': {'x': 1}, 'actives': [], 'unusual': [], 'counts': {'news': 1}},
                'plan': {'value': {'crypto': {'held_buys': [1], 'stale_quotes': [], 'orders': [2]}, 'orders': []}}, 'short_costs': {'x': 1},
                'accounts': {'theses': [1], 'sleeves': {}, 'ai_ideas': {'ideas': {'a': {}}, 'closed': [1, 2]}, 'equity_curve': [3]},
                'book': {'risk': None}, 'kalshi_trading': 'off', 'scorecards': {'calibration': {}, 'crypto_fair': {'n': 1}},
                'analyst': {'learning': ['x'] * 9, 'reviews': {'n': 1}}, 'ledger': {'unmatched_closes': [1], 'fees_reported': {}, 'open': []}}
        fake = lambda: copy.deepcopy(body)
        with patch.object(service, 'DEV', False), patch.object(service, 'desk', fake), \
                patch.dict(service.Handler.API, {'/api/desk': fake}):
            code, default = self.status('/api/desk', headers={'Authorization': AUTH})
            core_code, core = self.status('/api/desk?view=core', headers={'Authorization': AUTH})
            bad = self.status('/api/desk?view=full', headers={'Authorization': AUTH})[0]
        self.assertEqual((code, default), (200, body))
        self.assertEqual((core_code, core), (200, {
            'at': body['at'], 'intel': {'standouts': [{'symbol': 'AAPL'}] * 5, 'counts': {'news': 1}},
            'plan': {'value': {'crypto': {'orders': [2]}, 'orders': []}},  # nested drops copy along their path only
            'accounts': {'sleeves': {}, 'ai_ideas': {'ideas': {'a': {}}}}, 'book': {'risk': None}, 'kalshi_trading': 'off',
            'scorecards': {'crypto_fair': {'n': 1}}, 'analyst': {'learning': ['x'] * 9, 'reviews': {'n': 1}}, 'ledger': {'open': []}}))
        self.assertEqual(bad, 400)
        self.assertEqual(body['accounts']['ai_ideas']['closed'], [1, 2])  # the body is never changed in place
        self.assertIs(service.without_path(body, ('book', 'risk', 'replay_method')), body)  # a non-object step: as it is

    def test_fields_serve_only_the_asked_paths_of_a_whole_body(self):
        # a routine reads three keys of /api/desk, not ~450 KB of it (each full read costs it ~100k tokens)
        body = {'at': 't', 'agreement': {'rows': [1], 'counts': {'n': 2}}, 'analyst': {'learning': {'x': 1}, 'ideas': [1]},
                'alphas': [{'id': 'a', 'state': 'PASS', 'risk': {'kill': -0.25}}, {'id': 'b', 'state': 'FAIL'}, 'odd'],
                'intel': {'standouts': [1], 'overview': {'x': 1}}}
        fake = lambda: copy.deepcopy(body)
        auth = {'Authorization': AUTH}
        with patch.object(service, 'DEV', False), patch.object(service, 'desk', fake), \
                patch.dict(service.Handler.API, {'/api/desk': fake}):
            code, picked = self.status('/api/desk?fields=at,analyst.learning,agreement.counts.n,alphas.state,alphas.id,nope.x', headers=auth)
            self.assertEqual((code, picked), (200, {
                'at': 't', 'analyst': {'learning': {'x': 1}}, 'agreement': {'counts': {'n': 2}},
                'alphas': [{'id': 'a', 'state': 'PASS'}, {'id': 'b', 'state': 'FAIL'}, 'odd'], '_missing': ['nope.x']}))
            code, core = self.status('/api/desk?view=core&fields=intel', headers=auth)  # with a view: the view's body, cut
            self.assertEqual((code, core), (200, {'intel': {'standouts': [1]}}))
            self.assertEqual(self.status('/api/desk?fields=agreement,agreement.rows', headers=auth)[1], {'agreement': body['agreement']})
            for bad in ('fields=', 'fields=a,,b', 'fields=a&fields=b', 'fields=a..b', 'fields=a;b', 'fields=' + ','.join('k%d' % i for i in range(41))):
                self.assertEqual(self.status('/api/desk?' + bad, headers=auth)[0], 400, bad)
            self.assertEqual(self.status('/api/desk?fields=at&view=full', headers=auth)[0], 400)
        self.assertEqual(self.status('/api/pulse?fields=at', headers=auth)[0], 200)
        self.assertEqual(self.status('/api/pulse?fields=at&kind=x', headers=auth)[0], 404)  # pulse takes no other query
        self.assertEqual(self.status('/api/list?kind=signals&fields=at', headers=auth)[0], 400)  # lists: their own params only
        self.assertEqual(body['alphas'][0]['risk'], {'kill': -0.25})  # the body is never changed in place

    def test_analyst_posts_list_the_stored_history_newest_first_from_the_files_end(self):
        # the analyst learns from the service's store, not from copies committed to git
        from lab.analyst import documents as analyst
        with tempfile.TemporaryDirectory() as tmp, patch.object(analyst, 'STATE', Path(tmp)):
            self.assertEqual(service.analyst_posts(3), [])  # no history yet
            lines = [json.dumps({'kind': 'brief', 'at': f'2026-10-{d:02d}', 'pad': 'x' * 50}) for d in range(1, 21)]
            (Path(tmp) / 'history.jsonl').write_text('\n'.join(lines[:10]) + '\nnot json\n' + '\n'.join(lines[10:]) + '\n')
            for block in (64, 1 << 16):  # a block shorter than one line still reads whole rows
                self.assertEqual([r['at'] for r in service.analyst_posts(3, block)], ['2026-10-20', '2026-10-19', '2026-10-18'])
                self.assertEqual(len(service.analyst_posts(50, block)), 20)
            code, body = self.status('/api/list?kind=analyst_posts&limit=2', headers={'Authorization': AUTH})
        self.assertEqual((code, [r['at'] for r in body['items']], body['more']), (200, ['2026-10-20', '2026-10-19'], True))

    def test_analyst_posts_resolves_from_desk_sqlite_when_file_removed(self):
        from lab.analyst import documents as analyst
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'analyst'
            state.mkdir(parents=True)
            db_path = Path(tmp) / 'desk.sqlite'
            con = sqlite3.connect(db_path)
            con.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, stream TEXT, at TEXT, body TEXT)")
            for d in range(1, 4):
                con.execute(
                    "INSERT INTO records (id, stream, at, body) VALUES (?, 'analyst/history', ?, ?)",
                    (d, f'2026-10-{d:02d}', json.dumps({'kind': 'brief', 'at': f'2026-10-{d:02d}', 'day': d}))
                )
            con.commit()
            con.close()

            with patch.object(analyst, 'STATE', state), patch.dict('os.environ', {'LAB_LIVE_DIR': tmp}):
                posts = service.analyst_posts(10)
                self.assertEqual(len(posts), 3)
                self.assertEqual([p['at'] for p in posts], ['2026-10-03', '2026-10-02', '2026-10-01'])

    def test_analyst_posts_overlays_live_file_with_sqlite_deduplicated(self):
        from lab.analyst import documents as analyst
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'analyst'
            state.mkdir(parents=True)
            db_path = Path(tmp) / 'desk.sqlite'
            con = sqlite3.connect(db_path)
            con.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, stream TEXT, at TEXT, body TEXT)")
            # 2 historical records in DB
            r1 = {'kind': 'brief', 'at': '2026-10-01', 'text': 'post 1'}
            r2 = {'kind': 'brief', 'at': '2026-10-02', 'text': 'post 2'}
            con.execute("INSERT INTO records (id, stream, at, body) VALUES (1, 'analyst/history', '2026-10-01', ?)", (json.dumps(r1),))
            con.execute("INSERT INTO records (id, stream, at, body) VALUES (2, 'analyst/history', '2026-10-02', ?)", (json.dumps(r2),))
            con.commit()
            con.close()

            # Flat file has overlapping post 2 and un-synced post 3
            r3 = {'kind': 'brief', 'at': '2026-10-03', 'text': 'post 3'}
            history_file = state / 'history.jsonl'
            history_file.write_text(json.dumps(r2) + '\n' + json.dumps(r3) + '\n', encoding='utf-8')

            with patch.object(analyst, 'STATE', state), patch.dict('os.environ', {'LAB_LIVE_DIR': tmp}):
                posts = service.analyst_posts(10)
                self.assertEqual(len(posts), 3)
                self.assertEqual([p['at'] for p in posts], ['2026-10-03', '2026-10-02', '2026-10-01'])

    def test_the_openapi_document_covers_every_route_the_service_serves(self):
        code, spec = self.status('/api/openapi.json', headers={'Authorization': AUTH})
        self.assertEqual((code, spec['openapi'], spec['info']['version']), (200, '3.1.0', service.openapi.VERSION))
        import inspect
        source = inspect.getsource(service.Handler)
        served = (set(re.findall(r"route\.path [!=]= '(/[a-z_/.]+)'", source)) | set(service.Handler.API)
                  | set(service.Handler.QUERY_API) | set(service.marketdata.ROUTES) | set(service.HEALTH_PATHS))
        self.assertEqual(set(spec['paths']), served)
        listed = spec['paths']['/api/list']['get']['parameters'][0]['schema']['enum']
        self.assertEqual(listed, list(service.LIST_KINDS))  # enums come from the code's constants
        for route in service.Handler.API:
            self.assertIn('fields', [p['name'] for p in spec['paths'][route]['get']['parameters']], route)
        self.assertEqual(self.status('/api/openapi.json')[0], 401)  # behind the same login as every /api read

    def test_the_desk_core_view_keeps_the_analysts_pass_record_and_nothing_else_of_learning(self):
        # Desk's decisions panel reads the pass record from the 30 s poll's body (desk-model.js passRecord)
        stats = {'n': 9, 'lost': 2, 'mean_return_pct': 1.9, 'clustered': {'status': 'insufficient'}}
        learning = {'vetoes': {'status': 'ok', 'analyst': stats, 'basis': 'modelled, hypothetical',
                               'recent': [{'id': 'veto:a', 'symbol': 'AMD', 'reason_code': 'analyst_veto', 'score_status': 'pending', 'score_provenance': {}}]},
                    'retros': {'recent': [{'id': 'retro:x'}]}, 'last_receipt': None}
        core = service.desk_core({'analyst': {'learning': learning, 'ideas': None}})
        self.assertEqual(core['analyst'], {'ideas': None, 'learning': {'vetoes': {'analyst': stats, 'recent': [{'reason_code': 'analyst_veto', 'score_status': 'pending'}]},
                                                                  'position_calls': None}})
        calls = {'verdict': 'too few to judge', 'recent_flagged': [{'symbol': 'IEF'}], 'flagged': {'n': 3, 'pending': 1, 'held_lost': 2, 'mean_return_pct': -0.4, 'clustered_by_calendar': {}},
                 'by_verdict': {'keep': {'n': 20, 'pending': 4, 'held_lost': 9, 'mean_return_pct': 0.2, 'clustered_by_calendar': {}}}}
        self.assertEqual(service.desk_core({'analyst': {'learning': {**learning, 'position_calls': calls}}})['analyst']['learning']['position_calls'],
                         {'verdict': 'too few to judge', 'flagged': {'n': 3, 'pending': 1, 'held_lost': 2, 'mean_return_pct': -0.4},
                          'keep': {'n': 20, 'pending': 4, 'held_lost': 9, 'mean_return_pct': 0.2}})
        self.assertEqual(service.desk_core({'analyst': {'learning': {'error': 'OSError'}}})['analyst']['learning'], {'error': 'OSError'})

    def test_the_desk_core_view_thins_each_alphas_chart_lines_and_keeps_its_numbers(self):
        series = [[f'2026-10-{d:02d}T00:00:00+00:00', d * 0.5] for d in range(1, 101)]
        alpha = {'id': 'crypto_fair', 'forward': {'pnl': 50.0, 'n': 100, 'series': series},
                 'forward_fill': {'status': 'reconciled', 'series': series[:5], 'model_nav': series},
                 'divergence': {'latest': 0.1, 'series': series}, 'backtest': {'sharpe': 1.2, 'expected': series}}
        body = {'alphas': [alpha, {'id': 'short', 'forward': {'series': series[:3]}}, None]}
        core = service.desk_core(body)
        a = core['alphas'][0]
        self.assertEqual(len(a['forward']['series']), service.DESK_CORE_SERIES_POINTS)
        self.assertEqual((a['forward']['series'][0], a['forward']['series'][-1], a['forward']['series_n']), (series[0], series[-1], 100))
        self.assertEqual((a['forward']['pnl'], a['forward']['n'], a['divergence'], a['backtest']), (50.0, 100, {'latest': 0.1}, {'sharpe': 1.2}))
        self.assertEqual(a['forward_fill'], {'status': 'reconciled', 'series': series[:5]})
        self.assertEqual(core['alphas'][1], {'id': 'short', 'forward': {'series': series[:3]}})  # short lines stay whole
        self.assertIsNone(core['alphas'][2])
        self.assertEqual(len(body['alphas'][0]['forward']['series']), 100)  # the default body is unchanged
        self.assertIn('model_nav', body['alphas'][0]['forward_fill'])

    def test_settings_serve_each_switch_with_its_code_default_and_no_secret(self):
        # The read-only Settings page (#110 batch 1, audit #4): the switch values the jobs read, through the jobs' own
        # helpers, with their defaults; the earn-first scanners; never a key, token or password.
        from lab.trading import perps
        from lab.predmarkets import paper_book
        clean = {k: v for k, v in os.environ.items() if k not in ('LAB_LIVE_EXECUTE', 'KALSHI_DEMO_TRADING', 'OKX_PERPS_TRADE', 'BYBIT_PERPS_TRADE',
                                                                 'KALSHI_PERPS_TRADE', 'PERPS_VENUE', 'PERPS_MIRROR', 'KALSHI_PERPS_MIRROR',
                                                                 'PERPS_BUDGET_USD', 'PERPS_LEVERAGE', 'MAX_ORDER_NOTIONAL_USD')}
        with patch.dict(os.environ, clean, clear=True):
            s = service.settings_view()
        env = s['env']
        self.assertEqual({k: v['value'] for k, v in env.items()} , {k: v['default'] for k, v in env.items()})  # unset: every value is its default
        self.assertEqual((env['LAB_LIVE_EXECUTE']['default'], env['KALSHI_DEMO_TRADING']['default'], env['OKX_PERPS_TRADE']['default'],
                          env['KALSHI_PERPS_TRADE']['default'], env['PERPS_MIRROR']['default'], env['PERPS_VENUE']['default'],
                          env['PERPS_BUDGET_USD']['default']), (False, True, False, False, True, 'okx', perps.BUDGET_DEFAULT))
        self.assertEqual(s['earn_first'], list(paper_book.EARN_FIRST))
        with patch.dict(os.environ, {'LAB_LIVE_EXECUTE': '1', 'OKX_PERPS_TRADE': '1', 'KALSHI_DEMO_TRADING': '0', 'PERPS_BUDGET_USD': '5000',
                                     'PERPS_MIRROR': '0', 'PERPS_VENUE': 'bybit', 'OKX_DEMO_SECRET': 'never-served', 'DESK_ANALYST_TOKEN': 'never-served'}):
            s = service.settings_view()
            with patch.dict(service.JOBS, {name: dict(job, value=None, at=None, error=None) for name, job in service.JOBS.items()}), patch.object(service, 'DEV', False):
                code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual(desk['settings'], s)
        env = s['env']
        self.assertEqual((env['LAB_LIVE_EXECUTE']['value'], env['OKX_PERPS_TRADE']['value'], env['KALSHI_DEMO_TRADING']['value'],
                          env['PERPS_BUDGET_USD']['value'], env['PERPS_MIRROR']['value'], env['PERPS_VENUE']['value']), (True, True, False, 5000.0, False, 'bybit'))
        self.assertNotIn('never-served', json.dumps(desk['settings']))
        self.assertFalse(any(re.search(r'KEY|SECRET|TOKEN|PASSWORD', k) for k in env))
        with patch.object(perps, 'venue_id', side_effect=RuntimeError('boom')):
            self.assertEqual(service.settings_view(), {'error': 'RuntimeError: boom'})  # served as an error, never failing the desk

    def test_settings_serve_the_months_llm_spend_from_the_desk_database(self):
        # #3513: ops/jobs/common.month_spend was written for the Settings row, which showed "not served" (credit plan step 1).
        from ops.jobs import common
        now = datetime(2026, 11, 22, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'desk.sqlite'
            self.assertEqual(service.llm_spend(db, now), {'error': 'not_read: no desk.sqlite'})  # never a zero
            con = common.connect(db)
            con.close()
            empty = service.llm_spend(db, now)
            con = common.connect(db)
            common.log_run(con, 'forecaster', datetime(2026, 11, 21, 6, tzinfo=timezone.utc), 'llm', ['x'], model='m', cost=0.5)
            con.close()
            spend = service.llm_spend(db, now)
            with patch.dict(os.environ, {'LAB_LIVE_DIR': d}):
                served = service.settings_view()['llm_spend']
        self.assertEqual((empty['month'], empty['usd'], empty['jobs']), ('2026-11', 0, []))
        self.assertEqual((spend['month'], spend['usd'], spend['credit_usd']), ('2026-11', 0.5, common.MONTHLY_CREDIT_USD))
        self.assertEqual([(r['job'], r['calls']) for r in spend['jobs']], [('forecaster', 1)])
        self.assertEqual(served['usd'], 0.5)

    def test_qa_the_desk_never_waits_on_the_equity_curve_reads(self):
        # #70: /api/equity now makes up to three Alpaca reads (1D history, /v2/account, 1W history); /api/desk makes none.
        import marketdata
        reads = []

        def read(url, headers=None, timeout=10):
            reads.append(url)
            raise AssertionError('/api/desk read ' + url)
        cold = {name: dict(job, value=None, at=None, error=None) for name, job in service.JOBS.items()}
        with patch.dict(service.JOBS, cold), patch.object(service, 'DEV', False), patch.object(marketdata, 'fetch_json', read):
            code, _ = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual((code, reads), (200, []))

    def test_analyst_token_reads_the_api_and_writes_only_the_inbox(self):
        from lab.analyst import documents as analyst
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        idea = {'items': [{'venue': 'alpaca', 'symbol': 'NVDA', 'side': 'long', 'stop_pct': 5, 'horizon_days': 3,
                           'conviction': 0.6, 'thesis': 'standout with news', 'invalidation': 'closes below the gap',
                           'bear_case': 'the move is already priced after a 4% gap on guidance',
                           'risk_check': {'verdict': 'approve', 'reason': 'no event inside the horizon'}}],
                'receipt': self.RECEIPT}
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'),                 patch.object(service, 'idea_market', return_value=({}, {}, None)):  # #2005's reads: stubbed, never the network
            self.assertEqual(self.status('/api/pulse', headers=bearer)[0], 200)  # read
            self.assertEqual(self.raw('/v2.html', bearer), (303, '/login'))  # the token is not a dashboard login (#510: no 401 prompt)
            code, body = self.status('/api/inbox?kind=ideas', json.dumps(idea).encode(), bearer)
            self.assertEqual((code, body['items']), (200, 1))
            self.assertEqual(analyst.load('ideas')['items'][0]['symbol'], 'NVDA')
            bad = {'items': [{**idea['items'][0], 'symbol': 'GLND'}]}
            self.assertEqual(self.status('/api/inbox?kind=ideas', json.dumps(bad).encode(), bearer)[0], 400)  # junk refused
            self.assertEqual(self.status('/api/inbox?kind=orders', b'{}', bearer)[0], 400)
            self.assertEqual(self.status('/api/inbox?kind=ideas', json.dumps(idea).encode(), {'Authorization': AUTH})[0], 401)
            self.assertEqual(self.status('/api/desk', b'{}', bearer)[0], 405)  # nothing else is writable
        self.assertEqual(self.status('/api/inbox?kind=ideas', json.dumps(idea).encode(), bearer)[0], 401)  # no token configured

    def test_the_alerts_token_reads_only_what_the_alerts_job_reads_and_writes_nothing(self):
        """#106: the alerts workflow read production with DESK_ANALYST_TOKEN, which can also POST AI-sleeve ideas.
        DESK_ALERTS_TOKEN may GET /api/system, /api/desk and /api/list only."""
        token = 'alerts-token-with-at-least-32-characters!!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        with patch.dict(os.environ, {'DESK_ALERTS_TOKEN': token}), patch.object(service, 'inbox_write') as write:
            for path in ('/api/system', '/api/desk', '/api/list?kind=activity&limit=200&offset=0'):
                self.assertEqual(self.raw(path, bearer)[0], 200, path)
            for path in ('/api/pulse', '/api/research'):
                self.assertEqual(self.raw(path, bearer)[0], 401, path)  # no other read
            self.assertEqual(self.raw('/v2.html', bearer), (303, '/login'))  # not a dashboard login
            self.assertEqual(self.status('/api/inbox?kind=ideas', b'{}', bearer)[0], 401)  # never a write
            write.assert_not_called()
            self.assertFalse(service.alerts_authorized(bearer['Authorization'], 'POST', '/api/system'))
            self.assertFalse(service.alerts_authorized('Bearer ' + token[:-1], 'GET', '/api/system'))
        with patch.dict(os.environ, {'DESK_ALERTS_TOKEN': token, 'DESK_ANALYST_TOKEN': token}):  # a collision opens nothing
            self.assertFalse(service.alerts_authorized(bearer['Authorization'], 'GET', '/api/system'))
        with patch.dict(os.environ, {'DESK_ALERTS_TOKEN': 'short'}):
            self.assertFalse(service.alerts_authorized('Bearer short', 'GET', '/api/system'))
        self.assertEqual(self.raw('/api/system', bearer)[0], 401)  # unset: off

    def test_ingest_token_writes_only_ratings(self):
        """#2478: the PC pushes ratings with DESK_INGEST_TOKEN; the route validates each one (lab.ratings.schema) and
        stores it in the desk database; /api/ratings serves the newest per name."""
        token = 'ingest-token-with-at-least-32-characters!!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        rating = {'symbol': 'MSFT', 'asset': 'stock', 'asof': '2026-11-12', 'at': '2026-11-13T01:30:00Z',
                  'model': 'qwen3:14b', 'prompt_version': 'a1b2c3d4e5', 'sheet_sha': 'ab' * 32,
                  'street': {'counts': {'Buy': 2, 'Hold': 0, 'Sell': 0}, 'newest': None},
                  'rating': 'OW', 'conviction': 0.6, 'target_pct': 15, 'thesis': 'Ahead of SPY (px.rel_spy_12m).',
                  'bear_case': 'Cloud slows.', 'catalysts': [], 'street_stance': 'agree',
                  'street_reason': 'The banks are Buy too.', 'refs': ['px.rel_spy_12m']}
        post = lambda doc, headers=bearer: self.status('/api/ingest/ratings', json.dumps(doc).encode(), headers)  # noqa: E731
        with patch.dict(os.environ, {'DESK_INGEST_TOKEN': token}):
            self.assertEqual(post({'ratings': [rating]}, {'Authorization': AUTH})[0], 401)  # the dashboard login: no
            self.assertEqual(self.raw('/api/pulse', bearer)[0], 401)  # it reads nothing
            self.assertEqual(self.status('/api/inbox?kind=ideas', b'{}', bearer)[0], 401)  # nor writes the inbox
            self.assertEqual(self.status('/api/ingest/llm', b'{}', bearer)[0], 405)  # the PC local model's route is gone
            self.assertEqual(post({'ratings': []})[0], 422)
            self.assertEqual(post({'ratings': [dict(rating, target_pct=2)]})[0], 422)  # an OW under +5%: all refused
            code, body = post({'ratings': [rating, dict(rating, symbol='junk')]})
            self.assertEqual((code, body['stored'], len(body['refused'])), (200, 1, 1))
            self.assertEqual(post({'ratings': [rating]})[1]['already_held'], 1)  # kept once
            code, view = self.status('/api/ratings', headers={'Authorization': AUTH})
            self.assertEqual((code, view['count'], view['by_rating']['OW']), (200, 1, 1))
            self.assertEqual(view['ratings'][0]['thesis'], rating['thesis'])
            self.assertEqual(view['street']['agreement'], 1.0)
            self.assertEqual(view['record']['status'], 'pending')  # the veto job has not scored it yet: not a zero
        self.assertEqual(post({'ratings': [rating]})[0], 401)  # no token configured

    def test_inbox_ideas_get_the_1_5r_rule_and_the_veto_limit(self):
        """#2387: the 1.5R rule and 'at most 3 vetoes per post' held only on the desk_ideas job's posts, while an
        /api/inbox ideas post (traded with AI_IDEAS_TRADE=1) was stored with a 1:1 target or six vetoes."""
        from lab.analyst import documents as analyst
        from ops.jobs import desk_ideas
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        base = {'venue': 'alpaca', 'side': 'long', 'stop_pct': 4, 'target_pct': 8, 'horizon_days': 3, 'conviction': 0.6,
                'thesis': 'standout with news', 'invalidation': 'closes below the gap',
                'bear_case': 'the move is already priced after a 4% gap on guidance',
                'risk_check': {'verdict': 'approve', 'reason': 'no event inside the horizon'}}
        veto = {**base, 'risk_check': {'verdict': 'veto', 'reason': 'earnings inside the horizon'}}
        snap = {'latestTrade': {'p': 150.0}, 'latestQuote': {'bp': 149.9, 'ap': 150.1}}
        send = lambda items: self.status('/api/inbox?kind=ideas', json.dumps({'items': items, 'receipt': self.RECEIPT}).encode(), bearer)
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'), \
                patch.object(desk_ideas, 'snapshots', lambda symbols: {s: snap for s in symbols}), \
                patch.object(desk_ideas, 'asset_records', lambda symbols: {}):
            low = [{**base, 'id': 'aapl-1', 'symbol': 'AAPL', 'target_pct': 5}]  # 5 < 1.5 x 4
            self.assertEqual(send(low)[0], 400)
            with self.assertRaisesRegex(ValueError, r'AAPL: target_pct \(5%\) must be at least 1.5x stop_pct \(4%\)'):
                service.inbox_write('ideas', {'items': low, 'receipt': self.RECEIPT})  # the reason desk_ideas gets
            four = [{**veto, 'id': f'v{n}', 'symbol': s} for n, s in enumerate(('AAPL', 'MSFT', 'NVDA', 'AMZN'))]
            self.assertEqual(send(four)[0], 400)
            with self.assertRaisesRegex(ValueError, r'^at most 3 vetoed ideas per post \(4 posted\)$'):
                service.inbox_write('ideas', {'items': four, 'receipt': self.RECEIPT})
            self.assertIsNone(analyst.load('ideas'))  # neither post was stored
            code, body = send([{**veto, 'id': f'v{n}', 'symbol': s} for n, s in enumerate(('AAPL', 'MSFT', 'NVDA'))]
                              + [{**base, 'id': 'amzn-1', 'symbol': 'AMZN', 'target_pct': 6}])  # 6 = 1.5 x 4: allowed
            self.assertEqual((code, body['items']), (200, 1))

    def test_inbox_ideas_get_the_desk_ideas_jobs_price_and_borrow_checks(self):
        """#2005: an /api/inbox ideas post reached analyst.validate without ``market`` or ``assets``, so a price the quote
        contradicts or a short Alpaca will not lend was stored and left to the booking. Now the post is checked as the
        desk_ideas job's are: the refused ideas are answered and never stored; a failed snapshot read is answered too,
        and then a quoted idea is refused while an unquoted one is stored (the sleeve holds it until a quote confirms it)."""
        from lab.analyst import documents as analyst
        from ops.jobs import desk_ideas
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        base = {'venue': 'alpaca', 'side': 'long', 'stop_pct': 5, 'target_pct': 10, 'horizon_days': 3, 'conviction': 0.6,
                'thesis': 'standout with news', 'invalidation': 'closes below the gap',
                'bear_case': 'the move is already priced after a 4% gap on guidance',
                'risk_check': {'verdict': 'approve', 'reason': 'no event inside the horizon'}}
        post = {'items': [{**base, 'id': 'nvda-1', 'symbol': 'NVDA', 'price': 130.0},  # the NOW case: outside the quote
                          {**base, 'id': 'tsla-1', 'symbol': 'TSLA', 'side': 'short'},  # not marginable
                          {**base, 'id': 'aapl-1', 'symbol': 'AAPL'}], 'receipt': self.RECEIPT}
        snap = {'latestTrade': {'p': 150.0}, 'latestQuote': {'bp': 143.46, 'ap': 156.45}}
        reads = []
        market = lambda symbols: reads.append(symbols) or {s: snap for s in symbols}
        assets = lambda symbols: {s: {'shortable': True, 'easy_to_borrow': True, 'marginable': False} for s in symbols}
        send = lambda doc: self.status('/api/inbox?kind=ideas', json.dumps(doc).encode(), bearer)
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'):
            with patch.object(desk_ideas, 'snapshots', market), patch.object(desk_ideas, 'asset_records', assets):
                code, body = send(post)
            self.assertEqual((code, body['items'], reads), (200, 1, [['AAPL', 'NVDA', 'TSLA']]))
            self.assertEqual([(r['symbol'], r['reason']) for r in body['price_refused']],
                             [('NVDA', 'price check: reference 130 is outside the quote 143.46 / 156.45')])
            self.assertEqual([(r['symbol'], r['reason']) for r in body['borrow_refused']], [('TSLA', 'borrow check: not marginable at Alpaca')])
            self.assertEqual([i['id'] for i in analyst.load('ideas')['items']], ['aapl-1'])
            down = patch.object(desk_ideas, 'snapshots', side_effect=OSError('IEX down'))
            with down, patch.object(desk_ideas, 'asset_records', assets):
                code, body = send({**post, 'items': post['items'][::2]})
            self.assertEqual((code, body['items'], body['market_error']), (200, 1, 'OSError: IEX down'))
            self.assertEqual([r['symbol'] for r in body['price_refused']], ['NVDA'])  # its quoted price cannot be confirmed
            self.assertEqual([i['id'] for i in analyst.load('ideas')['items']], ['aapl-1'])
            with patch.object(desk_ideas, 'snapshots', side_effect=AssertionError('read for a post with no Alpaca idea')):
                self.assertEqual(send({'items': [], 'receipt': self.RECEIPT})[0], 200)

    RECEIPT = {'evidence_ids': ['forecast:v1::analyst'], 'window': {'from': '2026-09-21', 'to': '2026-09-25'},
               'sample': {'n': 4, 'basis': 'settled analyst forecasts, event-grouped'}, 'lesson': 'too few events to change the band',
               'next': {'kind': 'no_change', 'detail': 're-read at 10 events'}}

    def test_inbox_receipt_rules_over_http_and_the_desk_serves_what_to_cite(self):
        """The analyst review receipt (#122 learning audit): a brief or ideas post with a valid receipt is stored with it
        and served unchanged in /api/desk; one citing an unrecorded veto is a 400; without one it is a 200 with the
        receipt_missing warning until analyst.RECEIPT_REQUIRED_FROM and a 400 from then on, the stored post untouched;
        /api/desk's analyst.learning serves the recorded vetoes and retros to cite and the last receipt."""
        from lab.trading import live
        from lab.analyst import documents as analyst, vetoes
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        state = Path(self.dir.name) / 'live'
        state.mkdir()
        at = '2026-09-24T14:00:00+00:00'
        vid = vetoes.veto_id(at, 'aapl-1')
        vetoes._append(state / vetoes.FILE, [{'schema': 1, 'type': 'recording_started', 'at': '2026-09-20T00:00:00+00:00'},
                                              {'schema': 1, 'type': 'veto', 'veto_id': vid, 'decided_at': at, 'idea_id': 'aapl-1',
                                               'symbol': 'AAPL', 'side': 'long', 'reason_code': 'analyst_veto'}])
        receipt = {**self.RECEIPT, 'evidence_ids': [f'veto:{vid}', 'forecast:v1::analyst']}
        brief = {'headline': 'Oil falls', 'sentiment': 'Mixed', 'points': []}
        post = lambda kind, doc: self.status(f'/api/inbox?kind={kind}', json.dumps(doc).encode(), bearer)
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'), \
                patch.object(live, 'STATE_DIR', state):
            with patch.object(analyst, 'RECEIPT_REQUIRED_FROM', '2100-01-01T00:00:00+00:00'):  # the grace period
                code, body = post('brief', {**brief, 'receipt': receipt})
                self.assertEqual((code, body.get('warnings')), (200, None))
                self.assertEqual(analyst.load('brief')['receipt'], receipt)
                code, body = post('ideas', {'items': []})
                self.assertEqual((code, body['warnings'], body['receipt_required_from']), (200, ['receipt_missing', 'no_candidates'], '2100-01-01T00:00:00+00:00'))
                self.assertIs(analyst.load('ideas')['receipt_missing'], True)
            stored = analyst.load('ideas')
            with patch.object(analyst, 'RECEIPT_REQUIRED_FROM', '2000-01-01T00:00:00+00:00'):  # required
                self.assertEqual(post('ideas', {'items': []})[0], 400)
                self.assertEqual(post('ideas', {'items': [], 'receipt': {**receipt, 'evidence_ids': ['veto:vt-20260924-0123456789']}})[0], 400)
                self.assertEqual(post('brief', {**brief, 'receipt': {**receipt, 'window': {'from': '2026-09-25', 'to': '2026-09-21'}}})[0], 400)
                self.assertEqual(analyst.load('ideas'), stored)  # a refused post stores nothing
                self.assertEqual(post('reviews', {'items': []})[0], 200)  # reviews carry no receipt
                code, body = post('ideas', {'items': [], 'receipt': receipt})
                self.assertEqual((code, body['warnings']), (200, ['no_candidates']))  # a pass in prose is not scored
                self.assertNotIn('receipt_required_from', body)
            code, desk = self.status('/api/desk', headers=bearer)  # the analyst's own token reads it
        self.assertEqual(code, 200)
        self.assertEqual(desk['analyst']['ideas']['receipt'], receipt)
        learning = desk['analyst']['learning']
        self.assertEqual(([r['id'] for r in learning['vetoes']['recent']], learning['retros']['status']), ([f'veto:{vid}'], 'missing'))
        self.assertEqual(learning['last_receipt']['receipt'], receipt)

    def test_the_desk_serves_each_analyst_documents_model_and_prompt_version(self):
        """ADR 0014 rule 3 (#889): the inbox accepts optional ``model`` and ``prompt_version`` on every kind and /api/desk
        serves them on ``brief`` (the brief job's value), ``analyst.ideas`` and ``analyst.reviews`` under exactly those
        names; a malformed ``prompt_version`` is served as null, not refused; a post without them serves the brief's
        label and null elsewhere."""
        from lab.analyst import documents as analyst
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        brief = {'headline': 'Oil falls', 'sentiment': 'Mixed', 'points': [], 'receipt': self.RECEIPT}
        stamp = {'model': 'claude-sonnet-5-5', 'prompt_version': 'abc1234'}
        post = lambda kind, doc: self.status(f'/api/inbox?kind={kind}', json.dumps(doc).encode(), bearer)
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'):
            self.assertEqual(post('brief', {**brief, **stamp})[0], 200)
            self.assertEqual(post('ideas', {'items': [], 'receipt': self.RECEIPT, **stamp, 'prompt_version': 'not-a-commit'})[0], 200)
            self.assertEqual(post('reviews', {'items': [], **stamp})[0], 200)
            with patch.dict(service.JOBS, {'brief': dict(service.JOBS['brief'], value=analyst.load('brief'))}):
                code, desk = self.status('/api/desk', headers=bearer)
            self.assertEqual(code, 200)
            self.assertEqual({k: desk['brief'][k] for k in ('model', 'prompt_version', 'source')},
                             {'model': 'claude-sonnet-5-5', 'prompt_version': 'abc1234', 'source': 'analyst'})
            self.assertEqual((desk['analyst']['ideas']['model'], desk['analyst']['ideas']['prompt_version']), ('claude-sonnet-5-5', None))
            self.assertEqual((desk['analyst']['reviews']['model'], desk['analyst']['reviews']['prompt_version']), ('claude-sonnet-5-5', 'abc1234'))
            self.assertTrue(desk['brief']['at'] and desk['analyst']['ideas']['at'] and desk['analyst']['reviews']['at'])
            for kind, doc in (('brief', brief), ('ideas', {'items': [], 'receipt': self.RECEIPT}), ('reviews', {'items': []})):
                self.assertEqual(post(kind, doc)[0], 200)  # today's routine, which sends neither field
            with patch.dict(service.JOBS, {'brief': dict(service.JOBS['brief'], value=analyst.load('brief'))}):
                desk = self.status('/api/desk', headers=bearer)[1]
            self.assertEqual((desk['brief']['model'], desk['brief']['prompt_version']), (analyst.BRIEF_MODEL_LABEL, None))
            for kind in ('ideas', 'reviews'):
                self.assertEqual((desk['analyst'][kind]['model'], desk['analyst'][kind]['prompt_version']), (None, None), kind)

    READ = {'at': '2026-09-25T16:30:00+00:00', 'regime': {'label': 'risk-off', 'score': -31, 'components': []},
            'gauges': {'vix': None, 'fear_greed': {'stocks': None, 'crypto': None}},
            'today': {'headline': 'Risk-off (-31), VIX 24.0', 'summary': 's', 'source': 'data', 'leanings': [], 'bot_plan': [],
                      'catalysts': [], 'top_news': []}, 'sources': []}

    def test_market_read_endpoint_is_the_reads_one_home(self):
        auth = {'Authorization': AUTH}
        with patch.dict(service.JOBS['market_read'], value=None, at=None, error=None), \
                patch.object(service, 'build_market_read', return_value=self.READ) as build:
            self.assertEqual(self.status('/api/market_read')[0], 401)  # behind the same login
            code, body = self.status('/api/market_read', headers=auth)  # before the first read: none is built here
            self.assertEqual((code, body, build.call_count), (200, {'at': None, 'pending': service.MARKET_READ_OFF,
                                                                     'session_summary': None}, 0))
            service.JOBS['market_read'].update(error='RuntimeError: cboe down', at='2026-09-25T16:25:00+00:00')
            self.assertEqual(self.status('/api/market_read', headers=auth)[1],
                             {'at': None, 'error': 'RuntimeError: cboe down', 'error_at': '2026-09-25T16:25:00+00:00', 'session_summary': None})
            service.JOBS['market_read'].update(value=self.READ, error=None)
            self.assertEqual(self.status('/api/market_read', headers=auth)[1]['today']['headline'], 'Risk-off (-31), VIX 24.0')
            self.assertEqual(build.call_count, 0)
            self.assertEqual(self.status('/api/market_read?x=1', headers=auth)[0], 404)
            _, desk = self.status('/api/desk', headers=auth)
            _, pulse = self.status('/api/pulse', headers=auth)
            self.assertNotIn('market_read', desk)  # #538 B3: no reader used the desk's or the pulse's copy
            self.assertNotIn('market_read', pulse)

    def test_a_failing_session_summary_serves_null_not_a_500(self):
        # #335 risk review: a malformed ref or metric in the read or the brief raised out of market_read_summary and
        # failed the whole /api/market_read. The read is served; only session_summary is null, and the failure is logged.
        auth = {'Authorization': AUTH}
        with patch.dict(service.JOBS['market_read'], value=self.READ, at=None), \
                patch.object(service, 'market_read_summary', side_effect=KeyError('refs')), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code, body = self.status('/api/market_read', headers=auth)
        self.assertEqual((code, body['session_summary'], body['regime']['score']), (200, None, -31))
        self.assertIn('session_summary failed', out.getvalue())
        self.assertIn("KeyError: 'refs'", err.getvalue())
        with patch.dict(service.JOBS['market_read'], value=self.READ, at=None), \
                patch.object(service, 'market_read_summary', return_value={'facts': {}}):
            self.assertEqual(service.market_read()['session_summary'], {'facts': {}})  # the working path is unchanged

    def test_the_new_york_zone_is_one_object_made_at_import(self):
        # #2491: ``_ny`` used to rebind the module global ``NY`` on first use; a function moved to a view part would
        # then have kept its own copy. Made once at import, the day code that reads it can move.
        self.assertEqual(str(service.NY), 'America/New_York')
        self.assertIs(service._ny(), service.NY)
        self.assertNotIn('global NY', Path(service.__file__).read_text(encoding='utf-8'))

    def test_market_read_job_never_holds_the_scheduler_longer_than_its_wait(self):
        # No wall clock (#2438: on a loaded runner 0.3 s read as 2.96 s): the build is held open on an event, so the
        # pass can only return by giving up its wait, and the run is joined before the patches end.
        release, building = threading.Event(), threading.Event()
        slow = lambda: building.set() or release.wait(60) and {**self.READ, 'at': 'late'}
        with patch.dict(service.JOBS['market_read'], value=self.READ, at=None, error=None), \
                patch.object(scheduler, '_MARKET_READ', scheduler.Background('market_read')), patch.object(scheduler, 'MARKET_READ_WAIT', 0.05), \
                patch.object(service, 'build_market_read', side_effect=slow):
            try:
                shown = service.market_read_job()  # returns while the build is still held open
                self.assertIs(shown.value, self.READ)  # the previous read while the new one is still building
                self.assertFalse(shown.ok)
                self.assertTrue(service._MARKET_READ.thread.is_alive())
                self.assertIsNotNone(service.JOBS['market_read']['running'])
            finally:
                release.set()
                service._MARKET_READ.thread.join()
            self.assertTrue(building.is_set())
            self.assertEqual(service.JOBS['market_read']['value']['at'], 'late')  # stored when it finished
        with patch.dict(service.JOBS['market_read'], value=None, error=None), \
                patch.object(scheduler, '_MARKET_READ', scheduler.Background('market_read')), \
                patch.object(service, 'build_market_read', side_effect=RuntimeError('cboe down')), \
                patch.object(scheduler, 'log_failure') as logged:
            self.assertFalse(service.market_read_job().ok)  # its runner published the failure as the job's error
            self.assertEqual(service.JOBS['market_read']['error'], 'RuntimeError: cboe down')
        self.assertEqual(logged.call_args.args[:2], ('market_read', 'RuntimeError: cboe down'))

    def test_malformed_inbox_documents_get_a_400_not_a_dropped_connection(self):
        # Audit 2026-09-25: a non-object idea (AttributeError), an infinite horizon (OverflowError) or a brief
        # whose points are a string (it would break the Markets page) escaped the handler's except clause.
        from lab.analyst import documents as analyst
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        idea = {'venue': 'alpaca', 'symbol': 'NVDA', 'side': 'long', 'stop_pct': 5, 'thesis': 'x'}
        brief = {'headline': 'h', 'sentiment': 'Mixed', 'points': 'not a list', 'standouts': [], 'our_book': 'b', 'watch': []}
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'):
            for kind, doc in (('ideas', b'{"items": ["NVDA"]}'), ('ideas', b'{"items": [{"venue": "alpaca", "symbol": "NVDA", "side": "long", '
                                                                             b'"stop_pct": 5, "thesis": "x", "horizon_days": Infinity}]}'),
                              ('ideas', json.dumps({'items': [{**idea, 'id': 'x'}, {**idea, 'id': 'x', 'symbol': 'MSFT'}]}).encode()),  # duplicate ids
                              ('brief', json.dumps(brief).encode()), ('reviews', b'{"items": [1]}')):
                self.assertEqual(self.status(f'/api/inbox?kind={kind}', doc, bearer)[0], 400, doc)
            self.assertIsNone(analyst.load('ideas'))  # nothing half-valid was stored

    def test_inbox_rejects_only_the_exit_reviews_that_would_close_no_ai_idea(self):
        # #33 and the #77 risk review: the inbox checks reviews against the journal's AI ideas, leaves out only the
        # offending items (200 with ``rejected``) so a correct exit in the same post still reaches the bot, and totals
        # the rejected items; an unreadable journal skips only that check.
        from lab.trading import live
        from lab.analyst import documents as analyst
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        ideas = {'nvda-1': {'id': 'nvda-1', 'symbol': 'NVDA', 'status': 'open'}, 'btc-1': {'id': 'btc-1', 'symbol': 'BTC/USD', 'status': 'open'}}
        journal = {'sleeves': {}, 'runs': [], 'ai_ideas': {'ideas': ideas, 'closed': []}}
        row = lambda symbol, **kw: {'venue': 'alpaca', 'symbol': symbol, 'verdict': 'exit', 'why': 'broken', **kw}
        post = lambda *items: json.dumps({'items': list(items)}).encode()
        good = row('NVDA', sleeve='ai-ideas', idea_id='nvda-1')
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'):
            with patch.object(live, '_journal', return_value=journal):
                # a malformed AI exit (no idea_id) next to a good one, and an untagged strategy exit on an AI-held symbol
                code, body = self.status('/api/inbox?kind=reviews', post(good, row('BTC/USD', sleeve='ai-ideas'), row('BTC/USD')), bearer)
                self.assertEqual((code, body['items'], [(r['index'], r['symbol']) for r in body['rejected']], body['rejected_total']),
                                 (200, 2, [(1, 'BTC/USD')], 1))
                self.assertIn("without idea_id: the playbook requires idea_id", body['rejected'][0]['reason'])
                self.assertEqual(analyst.load('reviews')['items'][0]['idea_id'], 'nvda-1')  # the good exit is stored for the bot
                _, again = self.status('/api/inbox?kind=reviews', post(good, row('NVDA', sleeve='ai-ideas', idea_id='nvda-9')), bearer)
                self.assertEqual((again['rejected'][0]['index'], again['rejected_total']), (1, 2))
                _, clean = self.status('/api/inbox?kind=reviews', post(good), bearer)
                self.assertEqual((clean['rejected'], clean['rejected_total']), ([], 2))
            with patch.object(live, '_journal', side_effect=OSError('volume busy')):
                code, body = self.status('/api/inbox?kind=reviews', post(row('NVDA')), bearer)
                self.assertEqual((code, body['items'], body['rejected']), (200, 1, []))

    def test_qa_inbox_reviews_pass_without_an_ai_book_and_keeps_are_never_checked(self):
        # QA #77: a journal without an AI book (fresh volume) or with a malformed one skips the exit check; keep/watch
        # reviews of a symbol an AI idea holds are never rejected, and a rejected item is left out of the stored post.
        from lab.trading import live
        from lab.analyst import documents as analyst
        token = 'analyst-token-with-at-least-32-characters!'
        bearer = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        post = lambda verdict, **kw: json.dumps({'items': [{'venue': 'alpaca', 'symbol': 'NVDA', 'verdict': verdict, 'why': 'x', **kw}]}).encode()
        book = {'ideas': {'nvda-1': {'id': 'nvda-1', 'symbol': 'NVDA', 'status': 'open'}}, 'closed': []}
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'):
            for journal in ({'sleeves': {}, 'runs': []}, {'sleeves': {}, 'runs': [], 'ai_ideas': None},
                            {'sleeves': {}, 'runs': [], 'ai_ideas': {'ideas': [{'id': 'nvda-1', 'symbol': 'NVDA'}], 'closed': []}}):
                with self.subTest(journal=journal), patch.object(live, '_journal', return_value=journal):  # skipped, never a 400
                    code, body = self.status('/api/inbox?kind=reviews', post('exit', sleeve='ai-ideas'), bearer)
                    self.assertEqual((code, body['rejected']), (200, []))
            with patch.object(live, '_journal', return_value={'sleeves': {}, 'runs': [], 'ai_ideas': book}):
                for verdict in ('keep', 'watch', 'orphan'):
                    self.assertEqual(self.status('/api/inbox?kind=reviews', post(verdict, sleeve='ai-ideas'), bearer)[1]['rejected'], [], verdict)
                # Reworked after the per-item change: an untagged exit is a strategy review (accepted); an AI-addressed
                # one without idea_id is left out with a reason naming the open idea, and the rest of the post is stored.
                self.assertEqual(self.status('/api/inbox?kind=reviews', post('exit'), bearer)[1]['rejected'], [])
                code, body = self.status('/api/inbox?kind=reviews', post('exit', sleeve='ai-ideas'), bearer)
                self.assertEqual((code, body['items'], body['rejected'][0]['index']), (200, 0, 0))
                self.assertIn('nvda-1', body['rejected'][0]['reason'])  # names the open idea, so the routine can fix it
                self.assertEqual((analyst.load('reviews')['items'], len(analyst.load('reviews')['rejected'])), ([], 1))

    def test_desk_carries_the_ai_sleeve_record_for_the_analyst(self):
        book = {'ideas': {'a': {'id': 'a', 'symbol': 'MSFT'}}, 'closed': [{'id': f'c{n}', 'pnl': 1.0} for n in range(30)],
                'realized_before': -5.0}
        with patch.dict(service.JOBS['account'], {'value': {'ai_ideas': book}}):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        ai = desk['ai_ideas']
        # #3008: every closed idea is served (the strategy detail lists them and its total is the row's realized figure)
        self.assertEqual((len(ai['open']), len(ai['closed']), ai['closed_total'], ai['realized']), (1, 30, 30, 25.0))
        self.assertEqual(ai['closed'][0]['id'], 'c29')  # newest first
        self.assertEqual(ai['realized_before'], -5.0)
        self.assertAlmostEqual(ai['realized_before'] + sum(c['pnl'] for c in ai['closed']), ai['realized'])

    def test_ai_record_counts_only_fill_priced_ideas(self):
        book = {'ideas': {'p': {'id': 'p', 'status': 'pending'}, 'o': {'id': 'o', 'status': 'open'}},
                'closed': [{'id': 'a', 'status': 'closed', 'pnl': -3.0, 'gross_pnl': -2.0}, {'id': 'b', 'status': 'not filled'},
                           {'id': 'c', 'status': 'snapshot-priced (before fills; not in the record)', 'pnl': 50.0}]}
        ai = service.slim_ai_ideas(book)
        self.assertEqual(([i['id'] for i in ai['open']], [i['id'] for i in ai['pending']], ai['closed_total'], ai['not_filled']),
                         (['o'], ['p'], 1, 1))
        self.assertEqual((ai['realized'], ai['gross_realized'], ai['wins']), (-3.0, -2.0, 0))
        self.assertIn('fills', ai['priced_from'])

    def test_the_ai_scorecard_is_built_once_with_t_bills_and_learning_serves_it(self):
        # #2031: slim_ai_ideas built the scorecard without T-bills (vs T-bills always null) and analyst.learning built a
        # second one from journal.json. Now one build, on the drift job's DTB3 rows (actual/365), served in both places.
        from lab.research import drift
        from lab.analyst import documents as analyst
        closed = [{'id': 'a', 'status': 'closed', 'pnl': 10.0, 'return_pct': 2.0, 'alpha_pct': 1.0,
                   'entered_at': '2026-10-01T14:00:00Z', 'exited_at': '2026-10-11T14:00:00Z'}]
        with patch.dict(drift._RF, {'day': '2026-10-12', 'rows': [('2026-09-30', 0.0365), ('2026-10-09', 0.0365)]}):
            ai = service.slim_ai_ideas({'ideas': {}, 'closed': closed})
        sc = ai['scorecard']
        self.assertAlmostEqual(sc['all']['excess_tbill']['mean'], round(2.0 - 0.0365 * 100 * 10 / 365, 4))
        self.assertEqual((sc['tbill']['rate'], sc['tbill']['as_of'], sc['tbill']['reason']), (0.0365, '2026-10-09', None))
        self.assertIn('DTB3', sc['tbill']['source'])
        with patch.dict(drift._RF, {'rows': []}):  # before the drift job's first read: null, and it says why
            cold = service.slim_ai_ideas({'ideas': {}, 'closed': closed})['scorecard']
        self.assertIsNone(cold['all']['excess_tbill']['mean'])
        self.assertIn('DTB3', cold['tbill']['reason'])
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'journal.json').write_text(json.dumps({'ai_ideas': {'closed': closed * 3}}))
            self.assertIs(analyst.learning(Path(d), scorecard=sc)['scorecard'], sc)
            self.assertIsNone(analyst.learning(Path(d))['scorecard'])  # never a second build from the journal

    def test_auth_and_read_only(self):
        self.assertEqual(self.status('/healthz')[0], 200)
        for path in ('/api/desk', '/api/research', '/api/system'):
            self.assertEqual(self.status(path)[0], 401)
        self.assertEqual(self.raw('/v2.html'), (303, '/login'))  # #510: the page goes to the sign-in page (signed-out / is the intro, #3153)
        self.assertEqual(self.status('/api/desk', b'{}', {'Authorization': AUTH})[0], 405)
        self.assertEqual(self.status('/../service.py', headers={'Authorization': AUTH})[0], 404)
        self.assertEqual(self.status('/api/interventions', headers={'Authorization': AUTH})[0], 404)

    def test_state_tables_count_rows_per_sqlite_file_hourly(self):
        live = Path(self.dir.name)
        with sqlite3.connect(live / 'scanners.sqlite') as con:
            con.execute('CREATE TABLE headlines(id TEXT)')
            con.execute('CREATE TABLE seen(key TEXT)')
            con.execute('CREATE TABLE calibration(ticker TEXT, close_at TEXT, outcome REAL)')
            con.execute('CREATE TABLE signals(id TEXT, close_at TEXT, resolved_at TEXT, outcome REAL)')
            con.executemany('INSERT INTO headlines VALUES (?)', [(str(i),) for i in range(7)])
            con.executemany('INSERT INTO calibration VALUES (?,?,?)', [('A', '2026-10-12T10:00:00Z', None), ('B', '2026-10-13T10:00:00Z', None),
                                                                      ('C', '2026-10-11T10:00:00Z', 1.0)])
            # a voided signal (resolved, no outcome) is not pending; an unresolved one is
            con.executemany('INSERT INTO signals VALUES (?,?,?,?)', [('v', '2026-10-10T10:00:00Z', '2026-10-14T00:00:00Z', None),
                                                                     ('p', '2026-10-14T10:00:00Z', None, None)])
        (live / 'notes.jsonl').write_text('{}\n')  # not a SQLite file: not counted
        (live / 'broken.sqlite').write_bytes(b'not a database')
        with patch.dict(service._STATE_TABLES, at=float('-inf')):
            out = service.state_tables(live, now=100.0)
            self.assertEqual(out['scanners.sqlite'], {'rows': {'calibration': 3, 'headlines': 7, 'seen': 0, 'signals': 2}, 'free_mb': 0.0,
                                                      'pending': {'calibration': {'rows': 2, 'oldest_close_at': '2026-10-12T10:00:00Z'},
                                                                  'signals': {'rows': 1, 'oldest_close_at': '2026-10-14T10:00:00Z'}}})
            self.assertEqual(out['broken.sqlite'], {'error': 'DatabaseError'})
            self.assertNotIn('notes.jsonl', out)
            with sqlite3.connect(live / 'scanners.sqlite') as con:
                con.execute('DELETE FROM headlines')
            self.assertIs(service.state_tables(live, now=100.0 + service.STATE_TABLES_TTL - 1), out)  # served from the last read
            later = service.state_tables(live, now=100.0 + service.STATE_TABLES_TTL)
            self.assertEqual(later['scanners.sqlite']['rows']['headlines'], 0)
        with patch.dict(os.environ, {'LAB_LIVE_DIR': self.dir.name}), patch.dict(service._STATE_TABLES, at=float('-inf')), \
                patch.dict(service.JOBS['scanners'], value={'resolved': 4, 'retained': {'calibration': 300, 'vacuumed': False}, 'paper': {}}):
            got = service.resources()
            self.assertIn('scanners.sqlite', got['state_tables'])
            self.assertEqual(got['jobs']['scanners']['cycle'], {'resolved': 4, 'retained': {'calibration': 300, 'vacuumed': False}})
            self.assertNotIn('cycle', got['jobs']['trader'])

    def test_views_render_before_any_job_ran(self):
        code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual(desk['ledger']['fills'], 0)
        self.assertEqual(desk['scorecards']['crypto_fair']['status'], 'incubating')
        code, system = self.status('/api/system', headers={'Authorization': AUTH})
        # no job has run; the routine rows (critic 2026-10-07 BB-12) are judged by their own posts, not by a job's run
        # the research leaderboard is judged by its own generated_at (#3010), as the routines are by their posts
        self.assertTrue(all(s['status'] in ('missing', 'manual') for s in system['sources']
                            if s.get('job') != 'alerts' and not s.get('routine') and s['name'] != 'Research leaderboard'))
        # #454, QA #514 M3: without ALERTS_GITHUB_TOKEN the alerts job is 'disabled' from the process start, not 'missing'
        self.assertEqual([s['status'] for s in system['sources'] if s.get('job') == 'alerts'], ['disabled'])
        self.assertIsInstance(system['journal']['entries'], list)
        self.assertTrue(set(system['journal']['meta']) >= {'as_of', 'source', 'basis', 'status'})
        code, research = self.status('/api/research', headers={'Authorization': AUTH})
        self.assertIn('experiments', research['leaderboard'])
        self.assertIn('scanners', system['resources']['jobs'])
        self.assertNotIn('fast', system['resources']['jobs'])  # the fast scan stopped on 2026-11-22
        self.assertFalse({'sessions', 'paper'} & set(desk))  # #538 B3: unread; the simulated book is never an account
        self.assertEqual(desk['kalshi_trading']['orders'], [])
        code, pulse = self.status('/api/pulse', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertIsInstance(pulse['now']['next'], list)
        self.assertIsInstance(pulse['events'], list)

    def test_system_serves_venue_read_counts_within_its_size_and_time_budget(self):
        """#2261: /api/system ``venues`` carries each venue's reads, failures, timeouts and latency with ``as_of`` and
        ``basis``, and the whole body stays within SYSTEM_BUDGET_BYTES and builds in under SYSTEM_BUDGET_MS (median of
        five) on the test fixtures: the endpoint's first budget."""
        from lab.venues import stats as venue_stats
        with patch.dict(venue_stats.SAMPLES, clear=True), patch.dict(venue_stats.BASIS, clear=True):
            for venue in ('alpaca', 'kalshi', 'okx', 'bybit'):
                for i in range(60):
                    venue_stats.note(venue, 0.2 + i / 100, 'TimeoutError' if i % 20 == 0 else None, basis='job')
            code, system = self.status('/api/system', headers={'Authorization': AUTH})
            self.assertEqual(code, 200)
            row = system['venues']['kalshi']
            self.assertEqual((row['requests_1h'], row['errors_1h'], row['timeouts_1h'], row['basis']), (60, 3, 3, 'job'))
            self.assertEqual((row['p50_ms'], row['p95_ms']), (490, 760))
            self.assertTrue(row['as_of'])
            times = []
            with budget_journal():
                for _ in range(5):
                    started = time.perf_counter()
                    body = system_body()
                    times.append((time.perf_counter() - started) * 1000)
        self.assertLessEqual(len(body), SYSTEM_BUDGET_BYTES)
        self.assertLess(sorted(times)[2], SYSTEM_BUDGET_MS)

    def test_system_budget_ignores_ledger_growth_and_catches_code_growth(self):
        """#2765: the budget measures the journal at its cap, so 200 more long LEDGER.md paragraphs leave the body within
        SYSTEM_BUDGET_BYTES (the real ledger grows the journal only up to that cap); code that grows the payload, here a
        journal entry's detail allowed three times as long, still fails it."""
        from lab.desk import journal
        words = ' '.join(f'extra{i:03d}' for i in range(150))
        extra = ''.join(f'\n- User decision (2099-03-{1 + i % 28:02d}): sleeve-x{i} {words}\n' for i in range(200))
        with budget_journal():
            capped = len(system_body())
        with budget_journal(extra):
            grown = system_body()
        self.assertEqual(len(json.loads(grown)['journal']['entries']), journal.ENTRIES_MAX)
        self.assertLessEqual(len(grown), SYSTEM_BUDGET_BYTES)
        self.assertLess(abs(len(grown) - capped), 500)  # only the line numbers and dates of the newest entries differ
        with budget_journal(), patch.object(journal, 'DETAIL_MAX', journal.DETAIL_MAX * 3):
            self.assertGreater(len(system_body()), SYSTEM_BUDGET_BYTES)

    def test_system_serves_the_reconciliation_as_evidence(self):
        """/api/system `reconciliation` (#372 items 1 and 2, docs/operations/reconciliation.md): the read-only reconciliation over
        the ledger's stored rows and the account job's current read, every source not acquired marked unavailable, so
        the totals are partial or unavailable on real state; `?view=sources` does not carry it."""
        from lab.accounting import ledger, reconcile
        code, system = self.status('/api/system', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        rec = system['reconciliation']
        self.assertEqual((rec['contract'], rec['account'], rec['status']), (reconcile.CONTRACT, ledger.STRATEGY, 'unavailable'))
        self.assertEqual(set(rec['sources']), set(reconcile.SOURCES))
        self.assertEqual(rec['sources']['closing']['status'], 'unavailable')  # no account read yet
        self.assertEqual(rec['sources']['fills']['reason'], 'ledger_not_found')  # the ledger is never created by a read
        self.assertFalse((Path(self.dir.name) / 'ledger.sqlite').exists())
        with patch.dict(scheduler.JOBS['account'], {'value': {
                'account': {'status': 'current', 'asOf': '2026-10-02T00:00:00+00:00', 'cash': 4000.0},
                'positions': [{'symbol': 'SPY', 'qty': 2.0}]}}):
            code, system = self.status('/api/system', headers={'Authorization': AUTH})
        rec = system['reconciliation']
        self.assertEqual({k: v['status'] for k, v in rec['sources'].items()},
                         {'opening': 'unavailable', 'closing': 'complete', 'fills': 'unavailable', 'fees': 'unavailable',
                          'orders': 'unavailable', 'activities': 'unavailable', 'allocations': 'unavailable'})
        self.assertEqual(rec['cash']['status'], 'unavailable')
        self.assertIsNone(rec['cash']['residual'])
        self.assertEqual(rec['positions']['symbols']['SPY']['closing'], 2.0)
        self.assertEqual(rec['positions']['symbols']['SPY']['status'], 'unavailable')
        self.assertEqual(rec['allocation']['note'], reconcile.ALLOCATION_NOTE)
        code, sources = self.status('/api/system?view=sources', headers={'Authorization': AUTH})
        self.assertEqual(set(sources), {'at', 'sources', 'reconciliation'})
        self.assertEqual(sources['reconciliation'], {'clean_weeks_in_a_row': 0, 'target': reconcile.CLEAN_WEEKS_TARGET, 'recorded': 0})
        with patch.object(reconcile, 'view', side_effect=RuntimeError('boom')):
            code, system = self.status('/api/system', headers={'Authorization': AUTH})
        self.assertEqual((code, system['reconciliation']), (200, {'error': 'RuntimeError: boom'}))
        # the last closed day, from one opening snapshot to the next: the same block; no snapshot stored yet here
        day = system['reconciliation_day']
        self.assertEqual((day['contract'], day['status'], set(day['sources'])), (reconcile.CONTRACT, 'unavailable', set(reconcile.SOURCES)))
        self.assertEqual(day['sources']['closing']['reason'], reconcile.NO_CLOSED_DAY)
        with patch.object(reconcile, 'view_closed_day', side_effect=RuntimeError('boom')):
            code, system = self.status('/api/system', headers={'Authorization': AUTH})
        self.assertEqual(system['reconciliation_day'], {'error': 'RuntimeError: boom'})
        # the record of settled days: empty here, with the four-week target
        record = system['reconciliation_record']
        self.assertEqual((record['days'], record['weeks'], record['clean_weeks_in_a_row'], record['target'], record['recorded']),
                         ([], [], 0, reconcile.CLEAN_WEEKS_TARGET, 0))
        with patch.object(reconcile, 'record_history', side_effect=RuntimeError('boom')):
            code, system = self.status('/api/system', headers={'Authorization': AUTH})
        self.assertEqual(system['reconciliation_record'], {'error': 'RuntimeError: boom'})

    def test_list_endpoint_validates_and_bounds_its_query(self):
        auth = {'Authorization': AUTH}
        self.assertEqual(self.status('/api/list?kind=signals')[0], 401)  # behind the same auth
        for query in ('', 'kind=nope', 'kind=../desk', 'kind=signals&limit=0', 'kind=signals&limit=201', 'kind=signals&limit=-1',
                      'kind=signals&limit=1e3', 'kind=signals&offset=5001', 'kind=signals&offset=x', 'kind=signals&kind=news',
                      'kind=signals&extra=1', 'kind=signals&limit=%EF%BC%95', 'kind=' + 'a' * 300):
            self.assertEqual(self.status('/api/list?' + query, headers=auth)[0], 400, query)
        code, body = self.status('/api/list?kind=signals', headers=auth)
        self.assertEqual((code, body['offset'], body['limit'], body['total'], body['items'], body['more']), (200, 0, 50, 0, [], False))
        for kind in service.LIST_KINDS:  # every list answers before any job ran
            code, body = self.status(f'/api/list?kind={kind}&offset=0&limit=200', headers=auth)
            self.assertEqual((code, body['kind']), (200, kind), kind)
        self.assertEqual(self.status('/api/pulse?kind=signals', headers=auth)[0], 404)  # only list and detail take a query
        self.assertEqual(self.status('/api/desk?kind=signals', headers=auth)[0], 400)  # /api/desk takes ?view=core only (R3-BB-15)

    def test_analyst_forecasts_get_their_own_scorecard_and_order_counts(self):
        from lab.predmarkets import kalshi_trader
        from lab.scanners import engine as scanners
        con = scanners._db()
        kalshi_trader.schema(con)
        rows = [('c1', 'KXCPI-26SEP-T0.5', 'cpi-sep', 0.10), ('c2', 'KXGDP-26Q3-T2', 'gdp-q3', -0.05),
                ('a1', 'KXU3-26SEP-T4.3', 'analyst-u3', 0.20), ('a2', 'KXFED-26OCT-T4.0', 'analyst-fed', None)]
        for sid, market, fid, pnl in rows:
            con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,meta,resolved_at,pnl) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                        (sid, 'ai_forecast', '2026-09-25T10:00:00+00:00', market, '2026-10-01T00:00:00Z', 'yes', 0.5, 0.02,
                         json.dumps({'forecast_id': fid}), '2026-10-01T01:00:00Z' if pnl is not None else None, pnl))
            con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,status) VALUES('entry',?,?,?,?,?,?,?)",
                        (sid, '2026-09-25T10:00:00+00:00', 'ai_forecast', market, 'yes', 3, 'filled 3/3' if sid != 'a2' else 'resting'))
        con.execute("INSERT INTO forecast_outcomes(forecast_id,market,resolved_at,outcome,ai_p,market_p) VALUES('analyst-u3','KXU3-26SEP-T4.3','x',1,0.7,0.6)")
        con.commit()
        con.close()
        _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        cards = desk['scorecards']
        self.assertEqual((cards['ai_forecast']['resolved'], cards['ai_forecast']['pending']), (3, 1))  # the trading gate: every AI forecast
        self.assertEqual((cards['ai_forecast_curated']['resolved'], cards['ai_forecast_curated']['pending']), (2, 0))
        self.assertAlmostEqual(cards['ai_forecast_curated']['total_pnl'], 0.05)
        self.assertEqual((cards['ai_forecast_analyst']['resolved'], cards['ai_forecast_analyst']['pending'],
                          cards['ai_forecast_analyst']['total_pnl'], cards['ai_forecast_analyst']['gate']), (1, 1, 0.2, 'ai_forecast'))
        self.assertEqual(cards['ai_vs_market']['by_author']['analyst']['n'], 1)
        by = desk['kalshi_trading']['by_scanner']
        self.assertEqual((by['ai_forecast'], by['ai_forecast_curated'], by['ai_forecast_analyst']),
                         ({'sent': 4, 'filled': 3}, {'sent': 2, 'filled': 2, 'part_of': 'ai_forecast'},
                          {'sent': 2, 'filled': 1, 'part_of': 'ai_forecast'}))

    def test_kalshi_counts_come_from_one_pass_over_one_window(self):
        # critic 2026-10-13 section 2 item 6 (third review): sent 298 / with_fills 75, by_scanner sums 433 / 43 and a
        # list total of 426 were three counts for one thing. One pass over every demo order now gives the headline
        # counts, the per-scanner counts (whose sums equal them), the list's total (every row it pages) and the 24 h
        # counts, and names the window.
        from lab.predmarkets import kalshi_trader
        from lab.scanners import engine as scanners
        con = scanners._db()
        kalshi_trader.schema(con)
        now = datetime.now(timezone.utc)
        t = lambda hours: (now - timedelta(hours=hours)).isoformat(timespec='seconds')
        rows = [('entry', t(1), 'crypto_fair', 'KXBTCD-A', 'filled 3/3', 3), ('entry', t(2), 'crypto_fair', 'KXBTCD-B', 'resting, filled 0/2', 0),
                ('entry', t(3), 'crypto_fair', 'KXBTCD-C', 'skipped', 0), ('entry', t(30), 'range_arb', 'KXRANGE-A', 'cancelled after 20 min, filled 1/3', 1),
                ('entry', t(40), 'range_arb', 'KXRANGE-B', 'filled 2/2', 2), ('exit', t(0.5), 'crypto_fair', 'KXBTCD-A', 'filled 3/3', 3)]
        for kind, at, scanner, ticker, status, filled in rows:
            con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,status,filled) VALUES(?,?,?,?,?,?,?,?,?)",
                        (kind, f'{ticker}-{kind}', at, scanner, ticker, 'yes', 3, status, filled))
        con.commit()
        con.close()
        view = service._kalshi_trading(40, held=['KXBTCD-A', 'KXNONE'])
        by = view['by_scanner']
        self.assertEqual(by, {'crypto_fair': {'sent': 2, 'filled': 1}, 'range_arb': {'sent': 2, 'filled': 2}})
        self.assertEqual((view['sent'], view['with_fills']), (sum(b['sent'] for b in by.values()), sum(b['filled'] for b in by.values())))
        self.assertEqual((view['sent'], view['with_fills'], view['total'], len(view['orders'])), (4, 3, 6, 6))
        self.assertEqual((view['sent_24h'], view['filled_24h']), (2, 1))
        c = view['counts']
        self.assertEqual((c['rows'], c['entries'], c['exits'], c['skipped'], c['sent'], c['with_fills']), (6, 5, 1, 1, 4, 3))
        self.assertEqual((c['window'], 'since_24h' in c), (service.KALSHI_COUNT_WINDOW, False))  # no moving stamp: the desk revalidates
        self.assertEqual(view['sources'], {'KXBTCD-A': 'crypto_fair'})
        # the list pages the same rows its total counts
        _, body = self.status('/api/list?kind=kalshi_orders&limit=4', headers={'Authorization': AUTH})
        self.assertEqual((body['total'], len(body['items']), body['more']), (6, 4, True))
        # the Desk's block carries the same numbers, and the light view's fallback counts the same way from the list
        _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        k = desk['kalshi_trading']
        self.assertEqual((k['sent'], k['with_fills'], k['total'], k['by_scanner'], k['counts']['window']), (4, 3, 6, by, service.KALSHI_COUNT_WINDOW))
        self.assertEqual(k['fill_rate_label'], 'demo book, not evidence')  # the demo fill rate measures the synthetic book
        self.assertEqual(service.kalshi_counts(view['orders'])['by_scanner'], by)

    def test_kalshi_counts_reuse_the_full_read_until_an_order_changes(self):
        # #1797 item 3: each desk build read and joined every demo order; the read is reused while the per-status
        # fingerprint holds, and a status or fill change (the only updates the trader makes) re-reads it.
        from lab.predmarkets import kalshi_trader
        from lab.scanners import engine as scanners
        con = scanners._db()
        kalshi_trader.schema(con)
        at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        for i, (status, filled) in enumerate([('resting, filled 0/2', 0), ('filled 1/1', 1)]):
            con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,status,filled) VALUES(?,?,?,?,?,?,?,?,?)",
                        ('entry', f's{i}', at, 'crypto_fair', f'KXBTCD-{i}', 'yes', 2, status, filled))
        con.commit()
        con.close()
        first = service._kalshi_trading(40)
        rows = service._ORDERS_CACHE[1]
        self.assertEqual(service._kalshi_trading(40)['by_scanner'], first['by_scanner'])
        self.assertIs(service._ORDERS_CACHE[1], rows)  # unchanged orders: the same read, not a new one
        self.assertEqual(first['by_scanner'], {'crypto_fair': {'sent': 2, 'filled': 1}})
        con = scanners._db()
        con.execute("UPDATE demo_orders SET status='filled 2/2', filled=2 WHERE signal_id='s0'")
        con.commit()
        con.close()
        self.assertEqual(service._kalshi_trading(40)['by_scanner'], {'crypto_fair': {'sent': 2, 'filled': 2}})

    def test_scan_heartbeats_fold_into_one_row_per_run(self):
        # critic 2026-10-13 rank 10: 159 of 200 activity rows were scan heartbeats. Consecutive scans are served as one
        # row (the newest, with runs and since); any other row ends the run; the log file keeps every scan.
        from lab.core import activity
        for i, (kind, msg) in enumerate([('scan', 'scan 0'), ('scan', 'scan 1'), ('scan', 'scan 2'), ('trade', 'bought'),
                                         ('error', 'scanners failed: boom'), ('scan', 'scan 3'), ('scan', 'scan 4')]):
            activity.log(kind, msg, n=i)
        _, body = self.status('/api/list?kind=activity&limit=10', headers={'Authorization': AUTH})
        rows = body['items']
        self.assertEqual([(r['kind'], r['message'], r.get('runs')) for r in rows],
                         [('scan', 'scan 4', 2), ('error', 'scanners failed: boom', None), ('trade', 'bought', None), ('scan', 'scan 2', 3)])
        self.assertEqual((rows[0]['since'], rows[3]['since']), (activity.recent(2)[1]['at'], activity.recent(7)[-1]['at']))
        self.assertEqual((rows[0]['data'], rows[3]['data']), ({'n': 6}, {'n': 2}))  # the newest scan's own data
        self.assertEqual(body['more'], False)
        self.assertEqual(len(activity.recent(10)), 7)  # the log is untouched
        _, body = self.status('/api/list?kind=activity&exclude=scan&limit=10', headers={'Authorization': AUTH})
        self.assertEqual([r['message'] for r in body['items']], ['scanners failed: boom', 'bought'])
        _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual([(r['kind'], r.get('runs')) for r in desk['activity']], [('scan', 2), ('error', None), ('trade', None), ('scan', 3)])
        _, pulse = self.status('/api/pulse', headers={'Authorization': AUTH})
        self.assertNotIn('scan', {e['kind'] for e in pulse['events']})

    def test_list_pages_real_rows(self):
        from lab.core import activity
        for i in range(7):
            activity.log('trade', f'event {i}')
        _, body = self.status('/api/list?kind=activity&offset=2&limit=3', headers={'Authorization': AUTH})
        self.assertEqual([e['message'] for e in body['items']], ['event 4', 'event 3', 'event 2'])
        self.assertEqual((body['total'], body['more']), (None, True))  # the log is not counted; one extra row says there is more
        _, body = self.status('/api/list?kind=activity&offset=5&limit=3', headers={'Authorization': AUTH})
        self.assertEqual(([e['message'] for e in body['items']], body['more']), (['event 1', 'event 0'], False))
        positions = [{'symbol': s, 'unrealized_pl': pl} for s, pl in (('A', 1.0), ('B', -9.0), ('C', None), ('D', 3.0))]
        with patch.dict(service.JOBS['account'], value={'positions': positions}):
            _, body = self.status('/api/list?kind=positions&limit=2', headers={'Authorization': AUTH})
        self.assertEqual(([p['symbol'] for p in body['items']], body['total'], body['more']), (['B', 'D'], 4, True))

    def test_detail_endpoint(self):
        auth = {'Authorization': AUTH}
        for query in ('kind=nope', 'kind=plan&name=x', 'kind=experiment', 'kind=experiment&name=../x', 'kind=experiment&name=' + 'a' * 81):
            self.assertEqual(self.status('/api/detail?' + query, headers=auth)[0], 400, query)
        code, body = self.status('/api/detail?kind=plan', headers=auth)
        self.assertEqual((code, body['kind']), (200, 'plan'))
        board = {'experiments': [{'experiment': 'x', 'equity': [['2024-01-01', 1.0]], 'benchmark_equity': None}]}
        with patch.object(service, 'research', return_value={'leaderboard': board}):
            code, body = self.status('/api/detail?kind=experiment&name=x', headers=auth)
            self.assertEqual((code, body['equity']), (200, [['2024-01-01', 1.0]]))
            self.assertEqual(self.status('/api/detail?kind=experiment&name=y', headers=auth)[0], 404)

    def test_forward_benchmark_detail_reads_only_the_job_and_validates_sleeve(self):
        from lab.accounting import forward_benchmark
        auth = {'Authorization': AUTH}
        summary = {'meta': {'status': 'ok'}, 'fill': {'basis': 'modelled'}, 'model': {'basis': 'modelled'}}
        value = {'sleeves': {'fixture-sleeve': summary}, 'details': {'fixture-sleeve': {'columns': ['date'], 'rows': [['2026-10-08']]}}}
        with patch.dict(service.JOBS['forward_benchmark'], value=value, error=None, restored=None, ok_at=service.now_iso()), \
             patch.object(service, 'research', side_effect=AssertionError('no outcomes read')), \
             patch.object(forward_benchmark, 'refresh', side_effect=AssertionError('no request-time producer')):
            code, body = self.status('/api/detail?kind=forward_benchmark&name=fixture-sleeve', headers=auth)
            self.assertEqual((code, body['kind'], body['series']['rows']), (200, 'forward_benchmark', [['2026-10-08']]))
            for name in ('../private', 'Uppercase', 'a' * 65, ''):
                self.assertEqual(self.status('/api/detail?kind=forward_benchmark&name=' + name, headers=auth)[0], 400)
            self.assertEqual(self.status('/api/detail?kind=forward_benchmark&name=unknown', headers=auth)[0], 404)

    def test_forward_benchmark_survives_core_and_is_not_a_raw_desk_input(self):
        from lab.desk import alphas
        marker = {'meta': {'status': 'missing'}, 'label': 'fixture benchmark'}
        with patch.object(alphas, 'sleeve_alpha', return_value={'id': 'fixture', 'forward': {}, 'forward_benchmark': marker}) as sleeve, \
             patch.object(alphas, 'hedge_alpha', return_value=None):
            rows = alphas.build({}, [], None, specs={'fixture': {}}, rows=[], forward_benchmarks={'fixture': marker})
        self.assertEqual(sleeve.call_args.kwargs['forward_benchmark'], marker)
        self.assertEqual(service.desk_core({'alphas': rows})['alphas'][0]['forward_benchmark'], marker)
        self.assertNotIn('forward_benchmark', service.DESK_UNSERVED)

    def test_desk_is_light_with_totals(self):
        positions = [{'symbol': f'S{i}', 'asset_class': 'us_equity', 'side': 'long', 'qty': 1.0, 'market_value': 10.0, 'unrealized_pl': float(i),
                      'exit_rule': 'x' * 80} for i in range(20)]
        orders = [{'symbol': 'S1', 'side': 'buy', 'status': 'filled' if i else 'new'} for i in range(30)][::-1]  # the one working order is the oldest
        with patch.dict(service.JOBS['account'], value={'positions': positions, 'orders': orders}):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        acc = desk['accounts']
        self.assertEqual([p['symbol'] for p in acc['alpaca_positions']], [f'S{i}' for i in range(19, 11, -1)])  # the 8 largest P&Ls in full
        self.assertEqual(len(acc['positions_index']), 20)
        self.assertEqual(acc['positions_index'][0]['exit_rule'], 'x' * 80)  # critique round 2 (rank 1): the index serves the rule
        self.assertEqual(len(acc['alpaca_orders']), service.DESK_ROWS['orders'] + 1)  # the newest plus every working order
        self.assertEqual(acc['alpaca_orders'][-1]['status'], 'new')
        self.assertFalse({'counts', 'rows'} & set(desk))  # #538 B3: the list pages carry their own `total`

    @staticmethod
    def cross_snapshot(at_ms):
        """A BTC cross-venue snapshot built by lab.marketdata.cross from two quotes (no network)."""
        from lab.marketdata import Funding, Ticker, cross
        fx = {'USD': 1.0, 'USDT': 0.9998, 'USDC': 1.0}
        rows = [cross._row('coinbase', 'spot', 'BTC/USD', {'ticker': Ticker('coinbase', 'BTC/USD', 100.0, 100.02, ts=at_ms)}, None, fx, at_ms),
                cross._row('okx', 'perp', 'BTC/USDT:USDT', {'ticker': Ticker('okx', 'BTC/USDT:USDT', 99.9, 99.92, ts=at_ms),
                                                            'funding': Funding('okx', 'BTC/USDT:USDT', 0.0001, 8.0)}, None, fx, at_ms)]
        return cross._summary('BTC', rows, 0.9998, at_ms)

    def test_markets_cross_endpoint_and_the_desk_cross_venue_block(self):
        from lab import marketdata as md
        from lab.marketdata import cross
        md.clear_cache()
        auth = {'Authorization': AUTH}
        snap = self.cross_snapshot(md.now_ms())
        with patch.dict(service.JOBS['marketdata'], value={'BTC': snap}, error=None), \
                patch.object(cross, 'snapshot', side_effect=AssertionError('no network while the job snapshot is fresh')):
            code, body = self.status('/api/markets/cross?symbol=btc', headers=auth)
            self.assertEqual(code, 200)
            self.assertEqual((body['symbol'], body['index'], body['index_n'], body['stale']), ('BTC', 100.01, 1, False))
            okx = body['rows'][1]
            self.assertEqual((okx['venue'], okx['kind'], okx['funding_8h_bp'], okx['stale']), ('okx', 'perp', 1.0, False))
            self.assertAlmostEqual(okx['basis_bp'], round(((99.91 * 0.9998) / 100.01 - 1) * 1e4, 2))
            for field in ('bid', 'ask', 'mid', 'mid_usd', 'spread_bp', 'bid_size', 'ask_size', 'funding_apr', 'next_funding', 'ts', 'age_s', 'error'):
                self.assertIn(field, okx)
            self.assertEqual(self.status('/api/markets/cross?symbol=FOO', headers=auth)[0], 400)
            self.assertEqual(self.status('/api/markets/cross?symbol=BTC&x=1', headers=auth)[0], 400)
            self.assertEqual(self.status('/api/markets/cross?symbol=BTC')[0], 401)
            code, desk = self.status('/api/desk', headers=auth)
        self.assertEqual(code, 200)
        block = desk['cross_venue']
        # v1 names are stable (docs/product/ui-spec.md); v2 adds reference, venues, rows and events next to them
        self.assertEqual(set(block), {'at', 'stale_after_s', 'coins', 'reference', 'venues', 'rows', 'events'})
        btc = block['coins']['BTC']
        self.assertEqual(set(btc), {'index', 'usdt_usd', 'spot_range_bp', 'funding_range_8h_bp', 'funding_high', 'funding_low', 'age_s',
                                    'stale', 'rows'})
        self.assertEqual(btc['rows'][1], {k: body['rows'][1][k] for k in cross.COMPACT_ROW} | {'age_s': btc['rows'][1]['age_s']})
        with patch.dict(service.JOBS['marketdata'], value=None):
            self.assertIsNone(self.status('/api/desk', headers=auth)[1]['cross_venue'])  # before the first run
        # an old job snapshot is not served: the endpoint reads a fresh one, once per CROSS_TTL
        old = self.cross_snapshot(md.now_ms() - 600_000)
        with patch.dict(service.JOBS['marketdata'], value={'BTC': old}), patch.object(cross, 'snapshot', return_value=snap) as fresh:
            self.assertEqual(self.status('/api/markets/cross?symbol=BTC', headers=auth)[0], 200)
            self.assertEqual(self.status('/api/markets/cross?symbol=BTC', headers=auth)[0], 200)
        self.assertEqual(fresh.call_count, 1)
        self.assertEqual(fresh.call_args.kwargs['deadline'], service.MARKETDATA_WAIT)
        md.clear_cache()

    def on_demand(self):
        """A serving ``DESK_ENV=dev`` process (``scheduler.serve_on_demand``): no loop, the jobs run on demand."""
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(service, 'DEV', True))
        stack.enter_context(patch.object(scheduler, 'DEV', True))
        stack.enter_context(patch.object(scheduler, '_ON_DEMAND', {'stop': None, 'threads': {}, 'started': {}}))
        stack.enter_context(patch.object(scheduler, 'log_job_end'))
        stop = threading.Event()
        self.addCleanup(stop.set)
        scheduler.serve_on_demand(stop)
        return stack

    def cold_get(self, path, release, timeout=5):
        """GET ``path`` on its own thread, the slow source still held open: (finished in time, the body)."""
        got = []
        client = threading.Thread(target=lambda: got.append(self.status(path, headers={'Authorization': AUTH})), daemon=True)
        client.start()
        client.join(timeout)
        done = not client.is_alive()
        release.set()
        client.join(30)
        return done, got[0][1] if got else None

    def test_a_cold_dev_desk_serves_no_cross_venue_and_reads_it_off_the_request(self):
        # #3667: with no marketdata value a dev /api/desk ran cross.snapshot_many inside the request (up to
        # MARKETDATA_WAIT). Now the request serves null (no snapshot yet) and the job runs on its own thread.
        from lab import marketdata as md
        from lab.marketdata import board, cross
        md.clear_cache()
        snaps = {'BTC': self.cross_snapshot(md.now_ms())}
        release, threads = threading.Event(), []
        slow = lambda *a, **k: threads.append(threading.current_thread().name) or release.wait(60) and snaps
        self.on_demand()
        with patch.dict(service.JOBS['marketdata'], value=None, at=None, error=None), \
                patch.object(cross, 'snapshot_many', side_effect=slow), patch.object(board, 'record'), \
                patch.object(cross, 'snapshot', side_effect=AssertionError('one coin at a time')):
            done, desk = self.cold_get('/api/desk', release)
            self.assertTrue(done, 'the request waited on the venues')
            self.assertIsNone(desk['cross_venue'])  # ui-contract: null before the first run of the marketdata job
            scheduler._ON_DEMAND['threads']['marketdata'].join(30)
            self.assertEqual(threads, ['marketdata-on-demand'])
            self.assertEqual(set(service.cross_venue()['coins']), {'BTC'})  # the job's value, served
            service.cross_venue()  # not due again within CADENCE['marketdata']: no second run
            self.assertEqual(len(threads), 1)
        md.clear_cache()

    def test_a_cold_market_read_is_pending_and_built_off_the_request(self):
        # #3667: before the job's first read (always in dev) GET /api/market_read built the read with live sources
        # inside the request (about 1 s). Now it answers pending at once and the job builds it on its own thread.
        release, threads = threading.Event(), []
        slow = lambda: threads.append(threading.current_thread().name) or release.wait(60) and self.READ
        self.on_demand()
        with patch.dict(service.JOBS['market_read'], value=None, at=None, error=None, running=None), \
                patch.object(scheduler, '_MARKET_READ', scheduler.Background('market_read')), \
                patch.object(service, 'build_market_read', side_effect=slow):
            done, body = self.cold_get('/api/market_read', release)
            self.assertTrue(done, 'the request waited on the market read')
            self.assertEqual(body, {'at': None, 'pending': service.MARKET_READ_PENDING, 'session_summary': None})
            scheduler._ON_DEMAND['threads']['market_read'].join(30)
            self.assertEqual(threads, ['market_read'])  # the job's own Background thread, never the request's
            code, read = self.status('/api/market_read', headers={'Authorization': AUTH})
            self.assertEqual((code, read['regime']['score']), (200, -31))
            self.assertEqual(len(threads), 1)  # not due again within CADENCE['market_read']

    def test_each_cross_venue_event_is_served_with_its_freshness_state(self):
        # #3350: the page shows a quote as current only when the service says ``live``; it computes no age itself.
        from lab.marketdata import board
        from lab.trading import live
        now = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)
        ago = lambda minutes: (now - timedelta(minutes=minutes)).isoformat()
        limit = live.STALE_QUOTE.total_seconds()
        self.assertEqual(limit, 1800)
        fresh = lambda at, running=False: service.row_freshness(at, now, limit, running)
        self.assertEqual(fresh(ago(30)), {'state': 'live', 'as_of': ago(30), 'age_min': 30.0, 'limit_min': 30.0})
        self.assertEqual(fresh(ago(31)), {'state': 'delayed', 'as_of': ago(31), 'age_min': 31.0, 'limit_min': 30.0})
        self.assertEqual(fresh(ago(31), running=True)['state'], 'updating')
        self.assertEqual(fresh(ago(5), running=True)['state'], 'live')  # a run in progress does not age a live quote
        for at in (None, '', 'soon', ago(-5)):  # no stamp, an unreadable one, one from the future
            self.assertEqual(fresh(at), {'state': 'unavailable', 'as_of': None, 'age_min': None, 'limit_min': 30.0}, at)
        self.assertEqual(fresh(ago(-0.5))['state'], 'live')  # a clock a few seconds apart is not a fault
        real = datetime.now(timezone.utc)
        events = [{'question': 'now', 'at': real.isoformat()}, {'question': 'old', 'at': (real - timedelta(hours=2)).isoformat()},
                  {'question': 'undated'}]
        snap = self.cross_snapshot(int(real.timestamp() * 1000))
        for running, late in ((False, 'delayed'), (True, 'updating')):
            with patch.dict(service.JOBS['marketdata'], value={'BTC': snap}, error=None, running=running), \
                    patch.object(board, 'cross_venue', return_value={'events': events}):
                served = service.cross_venue()['events']
            self.assertEqual([e['freshness']['state'] for e in served], ['live', late, 'unavailable'])
            self.assertEqual([e['question'] for e in served], ['now', 'old', 'undated'])
        self.assertNotIn('freshness', events[0])  # the job's rows are not changed in place

    def test_marketdata_job_is_time_bounded_and_fails_when_no_spot_venue_answers(self):
        from lab.marketdata import cross
        dead = {c: {'index': None, 'rows': [{'error': 'timeout'}]} for c in cross.COINS}
        with patch.object(cross, 'snapshot_many', return_value=dead) as snap:
            with self.assertRaises(RuntimeError):
                service.marketdata_job()
        self.assertEqual(snap.call_args.kwargs['deadline'], service.MARKETDATA_WAIT)
        self.assertEqual(snap.call_args.args[0], ('BTC', 'ETH', 'SOL'))
        good = {'BTC': {'index': 84000.0, 'rows': []}}
        with patch.object(cross, 'snapshot_many', return_value=good):
            self.assertEqual(service.marketdata_job(), good)
        self.assertLessEqual(service.MARKETDATA_WAIT, 10)
        self.assertEqual((service.CADENCE['marketdata'], service.JOB_FNS['marketdata']), (60, service.marketdata_job))
        self.assertIn('Cross-venue market data (mainnet public)', [s['name'] for s in service.sources()])

    def test_desk_pause_starts_the_service_without_its_scheduler(self):
        """The volume restore (docs/operations/ops.md): with DESK_PAUSE=1 no job runs, so nothing writes the volume while restored
        files are uploaded; /healthz stays up and says so."""
        class Server:
            def __init__(self, *a):
                pass

            def serve_forever(self):
                pass

            def server_close(self):
                pass

        class Mounts:
            def __init__(self, *a):
                pass

            def read_text(self):
                return f'/dev/vol {scheduler.DATA} ext4 rw 0 0\n'
        for pause, started in (('1', []), ('0', [scheduler.scheduler, scheduler.loop_watchdog])):
            threads = []
            with patch.dict(os.environ, {'DESK_PAUSE': pause, 'DESK_AUTH_ORIGIN': 'https://desk.example.test'}), patch.object(service, 'DEV', False), \
                    patch.object(scheduler, 'DEV', False), patch.object(scheduler, 'Path', Mounts), patch.object(service, 'ThreadingHTTPServer', Server), \
                    patch.object(service.threading, 'Thread', side_effect=lambda target, **kw: threads.append(target) or unittest.mock.Mock()):
                service.main()
                self.assertEqual(threads, started, pause)
                self.assertEqual(service.health().get('paused'), True if pause == '1' else None)

    def test_the_nightly_backup_is_a_scheduled_job_that_turns_red_when_stale(self):
        from lab.core import backup
        self.assertEqual((service.CADENCE['backup'], service.JOB_FNS['backup']), (300, service.backup_job))
        self.assertIn('Nightly volume backup (backup bucket, 06:30 UTC)', [s['name'] for s in service.sources()])
        with patch.dict(os.environ, {'LAB_LIVE_DIR': self.dir.name}):
            for k in ('BACKUP_BUCKET', 'BACKUP_DIR'):
                os.environ.pop(k, None)
            self.assertEqual(service.backup_job()['status'], 'not_configured')  # no bucket variables: no error, no thread
            with patch.dict(os.environ, {'BACKUP_DIR': self.dir.name, 'LAB_LIVE_DIR': self.dir.name}):
                old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(timespec='seconds')
                backup._save_state({'last_ok': {'day': old[:10], 'at': old}, 'last_error': {'error': 'HTTP 503'}})
                with patch.object(backup, 'due', return_value=False), patch.object(backup, 'hourly_due', return_value=False), \
                        self.assertRaisesRegex(RuntimeError, 'no volume backup since'):
                    service.backup_job()
                fresh = datetime.now(timezone.utc).isoformat(timespec='seconds')
                backup._save_state({'last_ok': {'day': fresh[:10], 'at': fresh}})
                with patch.object(backup, 'due', return_value=False), patch.object(backup, 'hourly_due', return_value=False):
                    self.assertEqual(service.backup_job()['status'], 'idle')
                    service.run_job('backup', service.backup_job)
                row = next(s for s in service.sources() if s.get('job') == 'backup')
                self.assertEqual(row['backup'], {'last_ok': {'day': fresh[:10], 'at': fresh}, 'last_drill': None})
                service.JOBS['backup'].update(value=None, at=None, error=None)

    def test_a_backup_that_has_never_succeeded_turns_red(self):
        """QA #111: the first production backup has not run. If every attempt fails (a wrong variable reference, a
        403), or the bucket variables are half set, the Sources row must not stay green because no success exists."""
        from lab.core import backup
        with patch.dict(os.environ, {'LAB_LIVE_DIR': self.dir.name, 'BACKUP_DIR': self.dir.name}):
            os.environ.pop('BACKUP_BUCKET', None)
            backup._save_state({'attempts': {'day': '2026-09-20', 'n': 3, 'at': '2026-09-20T07:30:00+00:00'},
                                'last_error': {'at': '2026-09-20T07:30:00+00:00', 'error': 'BackupError: HTTP 403 AccessDenied'}})
            with patch.object(backup, 'due', return_value=False), self.assertRaises(RuntimeError):
                service.backup_job()
        with patch.dict(os.environ, {'LAB_LIVE_DIR': self.dir.name, 'BACKUP_BUCKET': 'desk-backups'}):
            os.environ.pop('BACKUP_ENDPOINT', None)
            with self.assertRaises(RuntimeError):  # 'misconfigured' is a configuration error, not a quiet status
                service.backup_job()

    def _blocked_urlopen(self, calls, delay=0.0):
        """Every venue refuses or hangs, as production may see it: Binance 451, Bybit 403 (region blocks), the rest time out."""
        import time

        def urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, 'full_url') else str(req)
            calls.append(url)
            self.assertIsNotNone(timeout)  # every mainnet request is time-bounded
            if 'binance' in url:
                raise urllib.error.HTTPError(url, 451, 'unavailable for legal reasons', {}, None)
            if 'bybit' in url:
                raise urllib.error.HTTPError(url, 403, 'forbidden', {}, None)
            time.sleep(delay)
            raise TimeoutError('timed out')
        return urlopen

    def test_marketdata_job_survives_region_blocks_and_timeouts_and_keeps_the_last_snapshot(self):
        """QA: with every venue 403/451/timeout the job records an error, keeps its last value, and the service still
        serves /api/desk and /api/markets/cross; blocked hosts are backed off and not asked again on the next run."""
        import time
        from lab import marketdata as md
        from lab.marketdata import cross
        md.clear_cache(); md.reset_backoff(); md.reset_sources(); cross.reset()
        auth = {'Authorization': AUTH}
        previous = {'BTC': self.cross_snapshot(md.now_ms() - 30_000)}
        calls = []
        try:
            with patch.dict(service.JOBS['marketdata'], value=previous, error=None, at=None, runs=0):
                with patch('urllib.request.urlopen', self._blocked_urlopen(calls)):
                    started = time.monotonic()
                    service.run_job('marketdata', service.marketdata_job)  # must not raise
                    elapsed = time.monotonic() - started
                job = dict(service.JOBS['marketdata'])
                self.assertLess(elapsed, service.MARKETDATA_WAIT + 1)
                self.assertIs(job['value'], previous)  # the last good snapshot survives a failed run
                self.assertIn('no spot venue answered', job['error'])
                self.assertEqual(job['runs'], 1)
                self.assertIn('451', md.blocked('api.binance.com') or '')
                self.assertIn('403', md.blocked('api.bybit.com') or '')
                self.assertTrue(any('binance' in u for u in calls) and any('bybit' in u for u in calls))
                # the service keeps answering while the venues are down
                code, desk = self.status('/api/desk', headers=auth)
                self.assertEqual(code, 200)
                self.assertEqual(set(desk['cross_venue']['coins']), {'BTC'})
                # the job snapshot is older than CROSS_TTL, so the endpoint rebuilds one; with every venue down it is
                # still a 200 whose rows are all stale with an error (sources stubbed here: no network in tests)
                with patch.object(cross, 'source', side_effect=md.SourceError('down')):
                    code, fresh = self.status('/api/markets/cross?symbol=BTC', headers=auth)
                self.assertEqual(code, 200)
                self.assertTrue(fresh['stale'])
                self.assertIsNone(fresh['index'])
                self.assertTrue(all(r['stale'] and r['error'] for r in fresh['rows']))
                # second run: region-blocked hosts are in backoff, so no request reaches them
                calls.clear()
                with patch('urllib.request.urlopen', self._blocked_urlopen(calls)):
                    service.run_job('marketdata', service.marketdata_job)
                self.assertFalse([u for u in calls if 'binance' in u or 'bybit' in u], calls)
                self.assertEqual(service.JOBS['marketdata']['runs'], 2)
        finally:
            md.clear_cache(); md.reset_backoff(); md.reset_sources(); cross.reset()

    def test_marketdata_job_returns_within_its_wait_when_venues_hang(self):
        """QA: hanging venues cannot hold the scheduler past MARKETDATA_WAIT (the real snapshot path, not a stub)."""
        import time
        from lab import marketdata as md
        from lab.marketdata import cross
        md.clear_cache(); md.reset_backoff(); md.reset_sources(); cross.reset()
        calls = []
        try:
            with patch.object(scheduler, 'MARKETDATA_WAIT', 0.5), patch.dict(service.JOBS['marketdata'], value=None, error=None), \
                    patch('urllib.request.urlopen', self._blocked_urlopen(calls, delay=2.0)):
                started = time.monotonic()
                try:
                    service.run_job('marketdata', service.marketdata_job)
                    elapsed = time.monotonic() - started
                    error = service.JOBS['marketdata']['error']
                finally:
                    time.sleep(2.2)  # let the hung workers finish inside the patch (no real request afterwards)
            self.assertLess(elapsed, 1.5)
            # more legs than workers: the ones cancelled in the queue must be timeout rows, not a CancelledError
            self.assertIn('no spot venue answered', error)
        finally:
            md.clear_cache(); md.reset_backoff(); md.reset_sources(); cross.reset()

    def test_markets_cross_upstream_failure_is_a_502_and_the_service_keeps_serving(self):
        auth = {'Authorization': AUTH}
        with patch.object(service, 'markets_cross', side_effect=RuntimeError('venue exploded')), patch('traceback.print_exc'):
            code, body = self._json('/api/markets/cross?symbol=ETH', auth)
        self.assertEqual((code, body), (502, {'error': 'upstream_error', 'detail': 'RuntimeError'}))
        self.assertEqual(self.status('/api/desk', headers=auth)[0], 200)

    def test_desk_ledger_serves_each_fills_fee_basis_and_the_fee_reconciliation(self):
        """#861: ``ledger.recent_fills[]`` carry the fee fields beside ``fee`` (the estimate), ``ledger.fees_reported``
        is the join's coverage with the unmatched activities, and Alpaca's ``quality.fee_actual_bps`` reads the
        reported fee the ledger wrote into the fill record, with ``fee_basis`` counts next to it."""
        from lab.accounting import ledger
        from lab.marketdata import fills
        auth = {'Authorization': AUTH}
        con = ledger._db()
        con.execute(ledger.INSERT_FILL, ('a1', 'alpaca', 'BTC/USD', 'buy', 0.1, 80000.0, 20.0, '2026-09-26T13:00:00Z', 'o1', 'strategy', 'alpaca:strategy'))
        con.execute(ledger.INSERT_FILL, ('a2', 'alpaca', 'SPY', 'sell', 2, 600.0, 0.0, '2026-09-26T14:00:00Z', 'o2', 'strategy', 'alpaca:strategy'))
        con.execute(ledger.INSERT_FILL, ('k1', 'kalshi', 'KXFED-X', 'buy', 10, 0.53, 0.18, '2026-09-26T12:00:03Z', 'ko1', 'probe', 'kalshi:demo'))
        con.execute(ledger.INSERT_FEE, ('alpaca:strategy', 'cf1', 'CFEE', 'o1', 'BTCUSD', -0.0001, 80000.0, 0.0, 8.0, 'coins',
                                        '2026-09-26', '2026-09-26T13:05:00Z', '{}'))
        con.execute(ledger.INSERT_FEE, ('alpaca:strategy', 'fe9', 'FEE', 'o-gone', 'SPY', None, None, -0.02, 0.02, 'cash',
                                        '2026-09-26', '2026-09-26T14:05:00Z', '{}'))
        con.commit()
        fills.record_fill('alpaca', 'paper', 'BTC/USD', 'buy', 80000.0, 0.1, '2026-09-26T13:00:00Z', fill_id='a1', mid=79990.0,
                          fee_model=20.0)
        out = ledger.attach_fees(con, now=datetime(2026, 9, 26, 13, 10, tzinfo=timezone.utc))
        con.commit()
        con.close()
        self.assertEqual((out['reported'], out['none'], out['omitted'], out['unmatched'], out['record']), (1, 1, 0, 1, 1))
        code, desk = self.status('/api/desk', headers=auth)
        self.assertEqual(code, 200)
        recent = {f['id']: f for f in desk['ledger']['recent_fills']}
        self.assertEqual({k: recent['a1'][k] for k in ('fee', *ledger.FEE_FIELDS)},
                         {'fee': 20.0, 'fee_estimated': 20.0, 'fee_reported': 8.0, 'fee_basis': 'reported', 'fee_matched_by': 'order',
                          'fee_late': False, 'fee_observed_at': '2026-09-26T13:05:00Z'})
        self.assertEqual((recent['a2']['fee_basis'], recent['a2']['fee_reported']), ('none', None))  # a commission-free equity
        self.assertEqual((recent['k1']['fee_basis'], recent['k1']['fee_reported'], recent['k1']['fee_matched_by']), ('reported', 0.18, 'exchange'))
        cov = desk['ledger']['fees_reported']
        self.assertEqual({k: cov[k] for k in ('fills', 'activities', 'matched', 'unmatched', 'unvalued', 'fee_replacement')},
                         {'fills': {'reported': 1, 'estimated': 0, 'none': 1, 'omitted': 0, 'late': 0}, 'activities': 2, 'matched': 1,
                          'unmatched': 1, 'unvalued': 0, 'fee_replacement': -12.0})
        self.assertEqual([(r['id'], r['why']) for r in cov['unmatched_rows']], [('fe9', 'no fill of its order o-gone in the ledger (yet)')])
        q = {v['id']: v['quality'] for v in desk['venues']}['alpaca']
        self.assertEqual((q['fee_actual_bps'], q['fee_model_bps'], q['fee_basis']), (10.0, 25.0, {'reported': 1, 'estimated': 0, 'omitted': 0}))

    def test_v2_venues_fill_fields_cross_range_and_marketdata_health(self):
        """#60: venues[] and ledger.recent_fills in /api/desk, the fill fields in /api/list?kind=fills (ledger and perps
        fills), /api/markets/cross?range=, the marketdata job's history, and marketdata.health in /api/system."""
        from lab.trading import perps
        from lab.accounting import ledger
        from lab import marketdata as md
        from lab.marketdata import board, cross, fills
        auth = {'Authorization': AUTH}
        con = ledger._db()
        con.execute(ledger.INSERT_FILL, ('k1', 'kalshi', 'KXFED-X', 'buy', 10, 0.53, 0.18, '2026-09-26T12:00:03Z', 'ko1', 'probe', 'kalshi:demo'))
        con.execute(ledger.INSERT_FILL, ('a1', 'alpaca', 'SPY', 'buy', 1, 600.0, 0.0, '2026-09-26T13:00:00Z', 'o1', 'strategy', 'alpaca:strategy'))
        con.commit()
        con.close()
        fills.record_fill('kalshi', 'demo', 'KXFED-X', 'buy', 0.53, 10, '2026-09-26T12:00:03Z', fill_id='k1', mid=0.52, alpha='cross_venue')
        fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'sell', 84000.0, 0.01, '2026-09-26T14:00:00Z', fill_id='p1', mid=84042.0,
                          alpha='kalshi-hedge', order_ts='2026-09-26T13:59:59Z')
        log = perps.fills_log('okx')
        log.write_text(json.dumps({'at': '2026-09-26T14:00:30+00:00', 'fill_id': 'p1', 'ticker': 'BTC-USDT-SWAP', 'side': 'sell',
                                   'contracts': 1.0, 'coins': 0.01, 'price': 84000.0, 'ts': '2026-09-26T14:00:00.000Z'}) + '\n')
        code, desk = self.status('/api/desk', headers=auth)
        self.assertEqual(code, 200)
        venues = {v['id']: v for v in desk['venues']}
        self.assertEqual(list(venues), ['alpaca', 'kalshi', 'okx', 'bybit', 'binance'])
        self.assertEqual((venues['okx']['fills_n'], venues['okx']['quality']['median_slip_bps']), (1, 5.0))
        self.assertEqual((venues['kalshi']['quality']['median_slip_c'], venues['kalshi']['quality']['unit']), (1.0, 'c'))
        self.assertTrue(all(v['readiness']['stage'] != 'live' and not v['readiness']['checks'][-1]['ok'] for v in venues.values()))
        recent = desk['ledger']['recent_fills']
        self.assertEqual([(f['id'], f['venue']) for f in recent], [('p1', 'okx'), ('a1', 'alpaca'), ('k1', 'kalshi')])
        p1, a1, k1 = recent
        self.assertEqual((p1['slip_bps'], p1['mainnet_mid'], p1['mainnet_venue'], p1['alpha'], p1['latency_ms'], p1['qty']),
                         (5.0, 84042.0, 'okx', 'kalshi-hedge', 1000.0, 0.01))
        self.assertEqual((k1['slip_c'], k1['slip_bps'], k1['alpha']), (1.0, None, 'cross_venue'))
        self.assertEqual({k: a1[k] for k in ('alpha', 'mainnet_mid', 'mainnet_venue', 'mid_at', 'slip_bps', 'slip_c', 'fee_model', 'latency_ms')},
                         dict.fromkeys(('alpha', 'mainnet_mid', 'mainnet_venue', 'mid_at', 'slip_bps', 'slip_c', 'fee_model', 'latency_ms')))
        self.assertNotIn('venues_error', desk)
        from lab.marketdata import execution
        with patch.object(execution, 'venues', side_effect=RuntimeError('fill record unreadable')), patch('traceback.print_exc'):
            code, broken = self.status('/api/desk', headers=auth)
        self.assertEqual((code, broken['venues'], broken['venues_error']), (200, None, 'RuntimeError: fill record unreadable'))
        code, page = self.status('/api/list?kind=fills&limit=2', headers=auth)
        self.assertEqual((code, page['total'], [f['id'] for f in page['items']], page['more']), (200, 3, ['p1', 'a1'], True))
        self.assertEqual(page['items'][0]['slip_bps'], 5.0)
        # /api/markets/cross?range=: the v2 series next to the snapshot; the job's minute points are the history
        snap = self.cross_snapshot(md.now_ms())
        with patch.object(cross, 'snapshot_many', return_value={'BTC': snap}):
            service.marketdata_job()
        self.assertEqual(service.HISTORY['error'], None)
        with patch.dict(service.JOBS['marketdata'], value={'BTC': snap}, error=None):
            code, body = self.status('/api/markets/cross?symbol=BTC&range=7D', headers=auth)
            self.assertEqual(code, 200)
            self.assertEqual((body['range'], body['index'], body['brackets']), ('7D', 100.01, None))
            self.assertEqual(body['series']['ref'][0][1], 100.01)
            self.assertIn('okx', body['series']['funding_ann'])
            self.assertEqual(self.status('/api/markets/cross?symbol=BTC', headers=auth)[1]['range'], '1D')
            self.assertEqual(self._json('/api/markets/cross?symbol=BTC&range=2W', auth), (400, {'error': 'bad_range', 'detail': 'range is one of 1D, 7D'}))
            code, system = self.status('/api/system', headers=auth)
        self.assertEqual(code, 200)
        rows = {r['venue']: r for r in system['marketdata']['health']}
        self.assertEqual(set(rows), set(md.VENUES))
        self.assertEqual(rows['coinbase']['last_quote_at'], snap['rows'][0]['ts'])
        self.assertEqual(system['marketdata']['fill_record']['on'], False)  # off in tests (tests/__init__.py)
        self.assertIn('waiting', system['marketdata']['fill_record'])

    def _json(self, path, headers):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, headers=headers)) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'null')


    def test_execution_endpoint_serves_metrics_and_validates_query(self):
        """Batch 4 (#1536): GET /api/execution serves execution slippage and latency metrics."""
        auth = {'Authorization': AUTH}
        from lab.marketdata import execution
        self.assertEqual(self.status('/api/execution')[0], 401)

        with patch.object(execution, 'metrics', wraps=execution.metrics) as mock_m:
            code, body = self.status('/api/execution', headers=auth)
            self.assertEqual(code, 200)
            self.assertEqual(body['status'], 'ok')
            self.assertIn('slippage', body)
            self.assertIn('latency', body)
            self.assertIn('venues', body)
            self.assertIn('price_improvement', body)

            # Query with venue
            code, body = self.status('/api/execution?venue=alpaca', headers=auth)
            self.assertEqual(code, 200)
            mock_m.assert_called_with(venue='alpaca', alpha=None, limit=500)

            # Query with limit
            code, body = self.status('/api/execution?limit=50', headers=auth)
            self.assertEqual(code, 200)
            mock_m.assert_called_with(venue=None, alpha=None, limit=50)

            # Query with alpha
            code, body = self.status('/api/execution?alpha=etf-sma-trend', headers=auth)
            self.assertEqual(code, 200)
            mock_m.assert_called_with(venue=None, alpha='etf-sma-trend', limit=500)

        self.assertEqual(self.status('/api/execution?bad=1', headers=auth)[0], 400)
        self.assertEqual(self.status('/api/execution?limit=invalid', headers=auth)[0], 400)
        self.assertEqual(self.status('/api/execution?limit=999999', headers=auth)[0], 400)

    def test_the_routes_no_page_read_are_gone_with_a_plain_404(self):
        """#3630: /api/vol, /api/tokenized and /api/predmarkets/poly-shadow lost their only reader with the Markets cuts
        (#3612); each is now the 404 of any unknown path, not in the contract, with no handler left behind."""
        auth = {'Authorization': AUTH}
        for path in ('/api/vol', '/api/tokenized', '/api/predmarkets/poly-shadow', '/api/tokenized?venue=bybit',
                     '/api/predmarkets/poly-shadow?limit=5'):
            self.assertEqual(self._json(path, auth), (404, {'error': 'not_found'}), path)
            self.assertNotIn(path.partition('?')[0], service.openapi.spec()['paths'])
        for name in ('vol_view', 'api_tokenized', 'api_poly_shadow'):
            self.assertFalse(hasattr(service, name), name)

    def test_wiki_lists_and_serves_only_markdown_under_docs_wiki(self):
        """GET /api/wiki: the login, the list, one page, and no way out of docs/wiki (#2053)."""
        auth = {'Authorization': AUTH}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'docs' / 'wiki'
            (root / 'Sessions').mkdir(parents=True)
            files = {root / 'Home.md': '# Wiki home\n\nHello\n', root / 'Zeta.md': 'no heading\n', root / 'Sessions' / '2026-11-09.md': '# Day\n',
                     root / 'notes.txt': '# not markdown\n', Path(tmp) / 'secret.md': '# secret\n', Path(tmp) / 'docs' / 'other.md': '# other\n'}
            for path, text in files.items():
                path.write_text(text, encoding='utf-8', newline='\n')
            escaped = False
            try:
                (root / 'Link.md').symlink_to(Path(tmp) / 'secret.md')
                escaped = True
            except OSError:  # no symlink right (Windows without developer mode): the other cases still run
                pass
            with patch.object(service, 'WIKI_DIR', root):
                self.assertEqual(self.status('/api/wiki')[0], 401)
                code, body = self.status('/api/wiki', headers=auth)
                self.assertEqual(code, 200)
                names = [p['name'] for p in body['pages']]
                self.assertEqual(names[0], 'Home')
                self.assertEqual(set(names), {'Home', 'Zeta', 'Sessions/2026-11-09'})
                titles = {p['name']: p['title'] for p in body['pages']}
                self.assertEqual((titles['Home'], titles['Zeta']), ('Wiki home', 'Zeta'))
                self.assertEqual(body['pages'][0]['path'], 'docs/wiki/Home.md')
                self.assertRegex(body['pages'][0]['updated'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
                code, body = self.status('/api/wiki?page=Sessions/2026-11-09', headers=auth)
                self.assertEqual((code, body['markdown']), (200, '# Day\n'))
                self.assertEqual(self.status('/api/wiki?page=Home', headers=auth)[1]['title'], 'Wiki home')
                attempts = ['../secret', '..%2Fsecret', '../../secret', 'Sessions/../../secret', '/etc/passwd', 'C:/Windows/win',
                            '%2e%2e/secret', '..%5Csecret', 'Home.md', 'notes', 'notes.txt', 'Home%00', 'Sessions/', '', '.',
                            '..', '../other', 'Sessions/..', 'a/b/c/d/e/f', 'Home/../Home']
                if escaped:
                    attempts.append('Link')
                for attempt in attempts:
                    code, _ = self.status(f'/api/wiki?page={attempt}', headers=auth)
                    self.assertIn(code, (400, 404), attempt)
                    self.assertIn(service.api_wiki('page=' + attempt)[0], (400, 404), attempt)
                self.assertEqual(self.status('/api/wiki?bad=1', headers=auth)[0], 400)
                self.assertEqual(self.status('/api/wiki?page=Home&page=Zeta', headers=auth)[0], 400)
                self.assertNotIn('Link', [p['name'] for p in service.api_wiki()[1]['pages']])

    def test_diagrams_serve_only_the_rendered_svgs_behind_the_login(self):
        """GET /diagrams/<name>.svg: the wiki's images, the same login as the wiki, nothing outside the folder (#2401)."""
        auth = {'Authorization': AUTH}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'diagrams'
            root.mkdir()
            (root / 'runtime.svg').write_bytes(b'<svg/>\n')
            (root / 'README.md').write_text('# legend\n', encoding='utf-8')
            (root / 'Big.svg').write_text('<svg/>\n', encoding='utf-8')
            (Path(tmp) / 'secret.svg').write_text('<svg/>\n', encoding='utf-8')
            with patch.object(service, 'DIAGRAM_DIR', root):
                self.assertEqual(self.status('/diagrams/runtime.svg')[0], 401)
                with urllib.request.urlopen(urllib.request.Request(self.base + '/diagrams/runtime.svg', headers=auth)) as r:
                    self.assertEqual((r.status, r.headers.get_content_type(), r.read()), (200, 'image/svg+xml', b'<svg/>\n'))
                for attempt in ('/diagrams/README.md', '/diagrams/Big.svg', '/diagrams/../secret.svg', '/diagrams/%2e%2e/secret.svg',
                                '/diagrams/none.svg', '/diagrams/', '/diagrams/runtime.svg?x=1', '/diagrams/a/runtime.svg'):
                    self.assertEqual(self.status(attempt, headers=auth)[0], 404, attempt)
        for name in ('architecture', 'runtime', 'delivery', 'pc-loop', 'decision-layers', 'order-chain', 'ai-lane',
                     'job-graph'):  # the real renders ship and are served
            self.assertIsNotNone(service.diagram_file(f'/diagrams/{name}.svg'), name)

    def test_wiki_serves_the_repo_pages(self):
        """The real docs/wiki ships: Home is listed first and every listed page reads back."""
        code, body = service.api_wiki()
        self.assertEqual(code, 200)
        self.assertEqual(body['pages'][0]['name'], 'Home')
        for page in body['pages']:
            code, got = service.api_wiki('page=' + page['name'])
            self.assertEqual((code, got['path']), (200, page['path']))
            self.assertTrue(got['markdown'].strip())

    def test_the_desk_on_an_empty_cache_never_reads_the_24_7_marks_in_the_request(self):
        """#3507: a cold /api/desk read Yahoo and three venues inside the request (37 s). Now the request serves what
        the cache holds, so a slow read never holds it, and the read happens on no request thread."""
        from lab.scanners import tokenized
        callers, release = [], threading.Event()

        def slow_read(*_a, **_k):  # a read that takes as long as the slow upstream would
            callers.append(threading.current_thread())
            release.wait(5)
            return {'as_of': '2026-11-25T08:00:00Z', 'symbols': {}}
        try:
            with patch.object(tokenized, 'gap_signals', side_effect=slow_read):
                began = time.monotonic()
                code, body = service.api_desk('view=core')
                took = time.monotonic() - began
        finally:
            release.set()
        self.assertEqual(code, 200)
        self.assertNotIn(threading.current_thread(), callers)
        self.assertLess(took, 2.0)  # a cold desk builds in about 0.5 s here; the read alone takes 5
        self.assertEqual((body['tokenized']['symbols'], body['tokenized']['as_of']), ({}, None))
        self.assertTrue(body['tokenized']['pending'])

    def tokenized_state(self, **state):
        return patch.dict(service._TOKENIZED, {'value': None, 'error': None, 'stop': None, 'thread': None,
                                               'started': float('-inf'), **state})

    def test_the_24_7_marks_refresh_in_the_background_and_a_failure_is_served_never_hidden(self):
        from lab.scanners import tokenized
        good = {'as_of': '2026-11-25T08:00:00Z', 'symbols': {'QQQ': {'overnight_gap_bp': 12.0}}}
        stop, clock = threading.Event(), [1000.0]
        with self.tokenized_state(), patch.object(tokenized, 'gap_signals', return_value=good) as read:
            service.serve_tokenized(stop)
            self.assertEqual(service.tokenized_view(clock=lambda: clock[0])['pending'], service.TOKENIZED_PENDING)
            service._TOKENIZED['thread'].join(5)  # the first read, started by the first Desk read
            self.assertEqual(service.tokenized_view(clock=lambda: clock[0]), good)
            self.assertEqual(read.call_count, 1)  # not due yet: served from the cache, no second read
            with patch.object(tokenized, 'gap_signals', side_effect=RuntimeError('venue down')):
                clock[0] += service.TOKENIZED_EVERY_S
                self.assertEqual(service.tokenized_view(clock=lambda: clock[0]), good)  # the read it starts is not awaited
                service._TOKENIZED['thread'].join(5)
                served = service.tokenized_view(clock=lambda: clock[0])
            self.assertEqual(served['symbols'], good['symbols'])  # the last good value, with its own as_of
            self.assertEqual(served['refresh_error']['error'], 'RuntimeError: venue down')
            stop.set()

    def test_the_24_7_block_before_any_good_read_says_why(self):
        from lab.scanners import tokenized
        with self.tokenized_state(), patch.object(tokenized, 'gap_signals') as read:
            self.assertEqual(service.tokenized_view(), {'symbols': {}, 'as_of': None, 'pending': service.TOKENIZED_OFF})
            with patch.dict(os.environ, {'DESK_PAUSE': '1'}):
                service.serve_tokenized(threading.Event())  # a restore in progress: the bar cache stays untouched
                self.assertEqual(service.tokenized_view()['pending'], service.TOKENIZED_OFF)
            read.assert_not_called()  # off (tests, scripts, DESK_PAUSE=1): never read
        with self.tokenized_state(error={'error': 'RuntimeError: fail', 'at': '2026-11-25T08:00:00+00:00'}):
            self.assertEqual(service.tokenized_view(), {'symbols': {}, 'as_of': None, 'error': 'RuntimeError: fail',
                                                        'error_at': '2026-11-25T08:00:00+00:00'})
        stop = threading.Event()
        release = threading.Event()
        with self.tokenized_state(stop=stop), patch.object(tokenized, 'gap_signals', side_effect=lambda: release.wait(5)):
            self.assertEqual(service.tokenized_view()['pending'], service.TOKENIZED_PENDING)
            release.set()
            service._TOKENIZED['thread'].join(5)
            stop.set()


    def test_job_rows_carry_the_freshness_inputs_the_system_table_needs(self):
        """C8 of #1648: cadence in seconds, whether it is conditional, and a failed run's class (never its text)."""
        rows = {s['job']: s for s in service.sources() if s.get('job')}
        self.assertEqual(rows['trader']['cadenceS'], service.CADENCE['trader'])
        self.assertIs(rows['trader']['conditional'], False)
        self.assertIs(rows['intel']['conditional'], True)
        self.assertNotIn('errorClass', rows['trader'])
        old = dict(service.JOBS['trader'])
        try:
            service.JOBS['trader'].update(error='TimeoutError: HTTP Error 504 for AAPL acct 123', at='2026-11-01T10:00:00+00:00')
            row = next(s for s in service.sources() if s.get('job') == 'trader')
        finally:
            service.JOBS['trader'].clear(); service.JOBS['trader'].update(old)
        self.assertEqual(row['status'], 'error')
        self.assertEqual(row['errorClass'], {'class': 'TimeoutError', 'kind': 'http_504'})
        self.assertNotIn('AAPL', str(row['errorClass']))

    def test_job_rows_say_whether_the_job_is_trading_critical(self):
        """#3670: every job row of /api/system ``sources[]`` carries ``critical`` from scheduler.JOB_CLASS, the System
        page's split of the jobs that can stop, mis-size or blind trading from the rest; a non-job row carries none."""
        rows = service.sources()
        jobs = {s['job']: s for s in rows if s.get('job')}
        self.assertTrue(jobs)
        for name, row in jobs.items():
            self.assertIs(row['critical'], service.scheduler.JOB_CLASS[name] == 'critical', name)
        self.assertEqual({n for n, r in jobs.items() if r['critical']},
                         {'trader', 'account', 'probes', 'hedge', 'scanners', 'ledger'})
        self.assertFalse([s['name'] for s in rows if not s.get('job') and 'critical' in s])

    def test_every_declared_job_has_a_system_row(self):
        """#3673: one /api/system ``sources[]`` row per job in scheduler.JOB_CLASS, labelled from scheduler.JOB_LABEL;
        drift and markets ran without one, out of the System page and the alerts ``jobs`` class."""
        jobs = [s['job'] for s in service.sources() if s.get('job')]
        self.assertEqual(sorted(jobs), sorted(service.scheduler.JOB_CLASS))
        self.assertIn('drift', jobs)
        self.assertIn('markets', jobs)
        self.assertEqual({s['job']: s['name'] for s in service.sources() if s.get('job')}, service.scheduler.JOB_LABEL)

    # #3673: the jobs alert on the newly visible drift and markets rows exactly as on a peer of the same cadence and kind:
    # hl_carry (hourly, its own thread, like drift) and kbook_record (every minute, ``{'off': ...}`` when off, like markets).
    PEERS = ('drift', 'hl_carry', 'markets', 'kbook_record')

    @contextlib.contextmanager
    def peer_records(self):
        saved = {n: copy.deepcopy(scheduler.JOBS[n]) for n in self.PEERS}
        try:
            for name in self.PEERS:  # a fresh process: no run yet
                scheduler.JOBS[name].update(value=None, at=None, error=None, seconds=None, runs=0, ok_at=None,
                                            **({'running': None} if 'running' in scheduler.JOBS[name] else {}))
            yield scheduler.JOBS
        finally:
            for name, rec in saved.items():
                scheduler.JOBS[name].clear()
                scheduler.JOBS[name].update(rec)

    def job_alerts(self, uptime_hours):
        """The alerts ``jobs`` class on this process's rows of PEERS: the jobs it raises an item for."""
        from ops.jobs import alerts
        rows = [r for r in service.sources() if r.get('job') in self.PEERS]
        items = alerts.eval_jobs({'sources': rows, 'resources': {'uptime_hours': uptime_hours}},
                                 datetime.now(timezone.utc)).items
        by_label = {f"job:{label}": job for job, label in scheduler.JOB_LABEL.items()}
        return {by_label[k] for k in items}

    def test_markets_off_is_a_good_run_and_raises_no_alert_as_an_off_recorder(self):
        with self.peer_records(), patch.dict(os.environ, {'MARKETS_BOARD': '0', 'KALSHI_BOOKS': '0'}):
            scheduler.run_job('markets', scheduler.markets_job)
            scheduler.run_job('kbook_record', scheduler.kbook_record_job)
            self.assertEqual(scheduler.JOBS['markets']['value'], {'off': 'MARKETS_BOARD=0'})
            rows = {r['job']: r for r in service.sources() if r.get('job') in ('markets', 'kbook_record')}
            self.assertEqual([(r['status'], r['error']) for r in rows.values()], [('fresh', None)] * 2)
            self.assertEqual(self.job_alerts(48) & {'markets', 'kbook_record'}, set())
            # off and no longer running: stale and alerted, as the off recorder is
            gone = (datetime.now(timezone.utc) - timedelta(seconds=200)).isoformat(timespec='seconds')
            for name in ('markets', 'kbook_record'):
                scheduler.JOBS[name].update(at=gone, ok_at=gone)
            self.assertEqual(self.job_alerts(48) & {'markets', 'kbook_record'}, {'markets', 'kbook_record'})

    def test_drift_and_markets_after_a_restart_alert_only_when_their_peers_do(self):
        from lab.research import drift
        release = threading.Event()
        with self.peer_records(), patch.object(drift, 'refresh', side_effect=lambda: release.wait(5) and {'sleeves': []}), \
                patch.object(scheduler, 'DRIFT_WAIT', 0.01):
            # Never run since the restart: no alert within max(3 cadences, 30 min) of the start, then one for each.
            self.assertEqual(self.job_alerts(0.4), set())
            self.assertEqual(self.job_alerts(0.6), {'markets', 'kbook_record'})
            self.assertEqual(self.job_alerts(2.9), {'markets', 'kbook_record'})
            self.assertEqual(self.job_alerts(3.1), set(self.PEERS))
            # The first pass's drift check still in flight on its own thread reads ``running``, not missing: no alert.
            scheduler.run_job('drift', scheduler.drift_job)
            row = next(r for r in service.sources() if r.get('job') == 'drift')
            self.assertEqual((row['status'], row['updatedAt']), ('running', None))
            self.assertNotIn('drift', self.job_alerts(3.1))
            release.set()
            scheduler._DRIFT.thread.join(5)
            self.assertEqual(next(r for r in service.sources() if r.get('job') == 'drift')['status'], 'fresh')
            self.assertNotIn('drift', self.job_alerts(3.1))

    def test_a_failed_or_stale_drift_or_markets_alerts_as_its_peers_do(self):
        now = datetime.now(timezone.utc)
        with self.peer_records() as jobs:
            for name in self.PEERS:
                jobs[name].update(at=now.isoformat(timespec='seconds'), error=f'RuntimeError: {name} failed')
            self.assertEqual(self.job_alerts(48), set(self.PEERS))
            hourly = (now - timedelta(hours=3, minutes=1)).isoformat(timespec='seconds')
            minute = (now - timedelta(minutes=3, seconds=10)).isoformat(timespec='seconds')
            for name, at in (('drift', hourly), ('hl_carry', hourly), ('markets', minute), ('kbook_record', minute)):
                jobs[name].update(at=at, ok_at=at, error=None, value={})
            self.assertEqual({r['job']: r['status'] for r in service.sources() if r.get('job') in self.PEERS},
                             dict.fromkeys(self.PEERS, 'stale'))
            self.assertEqual(self.job_alerts(48), set(self.PEERS))
            fresh = (now - timedelta(minutes=2)).isoformat(timespec='seconds')
            for name in self.PEERS:
                jobs[name].update(at=fresh, ok_at=fresh)
            self.assertEqual(self.job_alerts(48), set())

    def test_the_ui_spec_contract_test_only_skips_outside_a_checkout(self):
        """QA: the skip below is for the Docker image (no docs/, no .git). In a git checkout the spec must be found,
        so a moved spec or a wrong SPEC path fails here instead of silently skipping the contract test."""
        if (Path(__file__).resolve().parents[2] / '.git').exists():  # a checkout (worktrees have a .git file)
            self.assertTrue(SPEC.is_file(), f'{SPEC} missing in a checkout: the UI_SPEC contract test would skip')

    @unittest.skipUnless(SPEC.exists(), 'docs/ is not in the image; CI runs it')
    def test_cross_payload_fields_match_ui_spec_exactly_and_rows_keep_their_order(self):
        """QA: the /api/markets/cross and /api/desk cross_venue field names are the ones docs/product/ui-spec.md lists."""
        import re
        from lab import marketdata as md
        from lab.marketdata import cross
        spec = SPEC.read_text(encoding='utf-8')
        section = spec[spec.index('**Cross-venue market data**'):]

        def fields(marker):
            body = section[section.index(marker):]
            body = body[body.index('{') + 1:body.index('}')]
            return {f.strip() for f in re.sub(r'\s+', ' ', body.replace('`', '')).split(',')}
        snap = cross.snapshot_many(('BTC',), get=lambda v: (_ for _ in ()).throw(md.SourceError('down')), now=md.now_ms())['BTC']
        self.assertEqual(set(snap), fields('returns one coin in full'))
        full_row = fields('Each row is `{venue, kind, symbol')
        self.assertEqual(set(snap['rows'][0]), full_row)
        self.assertEqual([(r['venue'], r['kind']) for r in snap['rows']],
                         [(v, 'spot') for v in ('coinbase', 'kraken', 'binance', 'okx', 'bybit', 'alpaca')] +
                         [(v, 'perp') for v in ('okx', 'binance', 'bybit', 'kraken', 'hyperliquid')])
        self.assertTrue(all(r['stale'] and r['error'] for r in snap['rows']))
        block = cross.compact({'BTC': snap})
        self.assertEqual(set(block), {'at', 'stale_after_s', 'coins'})
        self.assertEqual(set(block['coins']['BTC']), fields('`coin` is'))
        self.assertEqual(set(block['coins']['BTC']['rows'][0]), fields('Each row is `{venue, kind, mid'))
        self.assertEqual(set(cross.ALLOWED), set(re.findall(r'[A-Z]{3,4}', section[section.index('?symbol=BTC'):section.index('anything else')])))

    def test_desk_carries_sleeves_ai_ideas_analyst_docs_and_alphas_from_the_history(self):
        from lab.trading import live
        from lab.analyst import documents as analyst
        journal = {'sleeves': {}, 'runs': [
            {'id': 'd1-open', 'at': '2026-09-24T13:31:00+00:00', 'session': 'open', 'executed': True, 'orders': [{'symbol': 'SPY'}, {'symbol': 'BTC/USD'}],
             'sleeves': {'etf-sma-trend': {'nav': 1.0, 'shares': {'SPY': 10}, 'tier': 'promoted'}}},
            {'id': 'preview', 'at': '2026-09-24T14:00:00+00:00', 'executed': False, 'sleeves': {'etf-sma-trend': {'nav': 9}}},
            {'id': 'd2-open', 'at': '2026-09-25T13:31:00+00:00', 'session': 'open', 'executed': True, 'orders': [],
             'sleeves': {'etf-sma-trend': {'nav': 1.004, 'shares': {'SPY': 10}}}}], 'killed': {'crypto-trend': {'drawdown': -0.26}},
            # RECON339: the reconciler's kept reports (lab.trading.live.reconcile_history), never session runs
            'reconcile_runs': [{'id': '2026-10-05-reconcile-1049', 'at': '2026-10-05T14:49:02+00:00', 'session': 'reconcile',
                                'executed': True, 'skipped': {}, 'orders': [
                                    {'symbol': 'BMY', 'qty': '34', 'side': 'sell', 'type': 'market', 'time_in_force': 'day',
                                     'client_order_id': 'lab-rec-2026-10-05-1049-BMY', 'result': 'error: HTTP Error 403: Forbidden',
                                     'error': 'HTTP 403: refused in this test'},
                                    {'symbol': 'MSFT', 'qty': '3', 'side': 'sell', 'type': 'market', 'time_in_force': 'day',
                                     'client_order_id': 'lab-rec-2026-10-05-1049-MSFT', 'result': 'accepted'}]}]}
        account = {'positions': [{'symbol': 'SPY', 'owners': ['etf-sma-trend'], 'thesis': ['etf-sma-trend: Faber trend.'], 'review': 'on target', 'target': 10}],
                   'sleeves': {'etf-sma-trend': {'shares': {'SPY': 10}, 'capital': 55900.0, 'nav': 1.004, 'marks': {'SPY': 1}, 'weights': {'SPY': 0.1}},
                               'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 5000.0}, 'capital': 10000.0, 'tier': 'incubation'}},
                   'ai_ideas': {'ideas': {}, 'closed': []}, 'last': {'id': 'd2-open', 'session': 'open', 'executed': True, 'orders': [1, 2], 'sleeves': {'x': {'explain': 1}}}}
        state = Path(self.dir.name) / 'live'
        state.mkdir()
        (state / 'valuations.jsonl').write_text('\n'.join(json.dumps(r) for r in [
            {'id': 'd1-open:etf-sma-trend', 'at': '2026-09-24T13:31:00+00:00', 'sleeve': 'etf-sma-trend', 'model_nav': 1.0,
             'fill_nav': 1.0, 'divergence': 0.0, 'status': 'inception', 'inception': '2026-09-24T13:31:00+00:00'},
            {'id': 'd2-open:etf-sma-trend', 'at': '2026-09-25T13:31:00+00:00', 'sleeve': 'etf-sma-trend', 'model_nav': 1.004,
             'fill_nav': None, 'divergence': None, 'status': 'unavailable', 'reason': 'order x still new',
             'inception': '2026-09-24T13:31:00+00:00'}]) + '\n')
        with patch.dict(service.JOBS['account'], value=account), patch.object(live, '_journal', return_value=journal), \
                patch.object(live, 'STATE_DIR', state), patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'):
            analyst.save('reviews', {'at': '2026-09-25T14:00:00+00:00', 'summary': '', 'items': [{'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep', 'why': 'ok'}]})
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        acc = desk['accounts']
        sma = acc['sleeves']['etf-sma-trend']
        self.assertEqual({k: v for k, v in sma.items() if k not in ('state', 'state_reason')},
                         {'capital': 55900.0, 'nav': 1.004, 'targets': {'SPY': 10}, 'unit': 'shares', 'nav_basis': 'model'})
        self.assertIn(sma['state'], ('trading', 'explore', 'unknown', 'unavailable'))  # the list's own test pins the value
        # The fill-attributed NAV rides on alphas[] (from the durable valuation records), not as a second desk field.
        self.assertNotIn('sleeve_valuations', desk)
        etf = next(a for a in desk['alphas'] if a['id'] == 'etf-sma-trend')
        self.assertEqual(etf['forward']['basis'], 'model')
        self.assertEqual((etf['forward_fill']['series'], etf['forward_fill']['status']),
                         ([['2026-09-24T13:31:00+00:00', 0.0], ['2026-09-25T13:31:00+00:00', None]], 'unavailable'))
        self.assertEqual(etf['divergence']['series'][-1], ['2026-09-25T13:31:00+00:00', None])
        # #160 meta: the latest valuation is unavailable, so the fill NAV is 'missing' with its reason (never 0), and the
        # last available P&L carries its own time (#138 item 3). The model NAV is modelled; the fill NAV observed.
        ff = etf['forward_fill']
        self.assertEqual((ff['pnl'], ff['pnl_at']), (0.0, '2026-09-24T13:31:00+00:00'))
        self.assertEqual({k: ff['meta'][k] for k in ('as_of', 'env', 'basis', 'status', 'reason')},
                         {'as_of': '2026-09-25T13:31:00+00:00', 'env': 'paper', 'basis': 'broker-confirmed', 'status': 'missing',
                          'reason': 'order x still new'})
        self.assertEqual(ff['model_nav'], [['2026-09-24T13:31:00+00:00', 1.0], ['2026-09-25T13:31:00+00:00', 1.004]])
        self.assertEqual((etf['divergence']['meta']['basis'], etf['forward']['meta']['basis']), ('modelled', 'modelled'))
        self.assertNotIn('sleeve_valuations_error', desk)
        self.assertEqual(acc['sleeves']['crypto-trend']['unit'], 'usd')
        self.assertEqual(acc['ai_ideas'], {'ideas': {}, 'closed': []})
        self.assertEqual(acc['last_run'], {'id': 'd2-open', 'session': 'open', 'executed': True, 'orders': 2, 'ai_ideas': None,
                                           'attempted': 0, 'accepted': 0, 'rejected': [], 'unknown': []})  # #795: none sent
        self.assertEqual(acc['recent_runs'], [])  # no run of this journal sent an order to the broker
        # RECON339: the reconciler's refusal is served with its exact id, time and client ids; last_run is the session's
        self.assertEqual(acc['recent_reconciles'], [{
            'id': '2026-10-05-reconcile-1049', 'at': '2026-10-05T14:49:02+00:00', 'session': 'reconcile', 'executed': True,
            'orders': 2, 'attempted': 2, 'accepted': 1,
            'rejected': [{'symbol': 'BMY', 'side': 'sell', 'qty': '34', 'notional': None, 'client_order_id': 'lab-rec-2026-10-05-1049-BMY',
                          'http': 403, 'status': 'rejected', 'error': 'HTTP 403: refused in this test'}],
            'unknown': []}])
        self.assertEqual((acc['positions_index'][0]['review'], acc['positions_index'][0]['target']), ('on target', 10))
        self.assertEqual(acc['theses'], {'etf-sma-trend': 'Faber trend.'})
        # #538 B3: the sleeve history and the scorecard curves are alphas[]'s inputs, no longer served as desk fields
        self.assertEqual((etf['forward']['since'], etf['forward']['series']),
                         ('2026-09-24T13:31:00+00:00', [['2026-09-24T13:31:00+00:00', 0.0], ['2026-09-25T13:31:00+00:00', 0.004]]))
        crypto = next(a for a in desk['alphas'] if a['id'] == 'crypto-trend')
        self.assertEqual((crypto['state'], crypto['risk']['drawdown']), ('FAILING', -0.26))  # the history's kill
        self.assertFalse({'sleeve_history', 'scorecard_curves'} & set(desk))
        self.assertEqual(desk['analyst']['reviews']['items'][0]['verdict'], 'keep')
        self.assertIsNone(desk['analyst']['ideas'])

    def test_system_serves_a_dated_decision_journal_with_meta(self):
        """/api/system `journal` (lab/desk/journal.py, #160): the user's decisions from docs/decisions/LEDGER.md (the TSMOM cap folded into
        its decision), kills the bot fired, scanner stops and releases, newest first, each with meta and evidence."""
        import sqlite3
        from lab.trading import live
        from lab.scanners import engine as scanners
        con = sqlite3.connect(scanners.DB)
        con.execute('CREATE TABLE IF NOT EXISTS stops(gate TEXT PRIMARY KEY, at TEXT, reason TEXT)')
        con.execute("INSERT INTO stops VALUES('asset_fair:KXWTI', '2026-09-26T10:00:00+00:00', 'lost over 20 events')")
        con.commit(); con.close()
        journal = {'killed': {'crypto-trend': {'at': '2026-09-26T00:10:00+00:00', 'drawdown': -0.26, 'kill_drawdown': -0.25}},
                   'ai_ideas': {'killed': '2026-09-26T09:00:00+00:00'}}
        state = Path(self.dir.name) / 'journal-state'
        state.mkdir()
        (state / 'valuations.jsonl').write_text(json.dumps({'id': 'k1:crypto-trend', 'at': '2026-09-26T00:10:30+00:00', 'sleeve': 'crypto-trend',
                                                            'holdings': {'BTC/USD': 0.04}, 'status': 'reconciled', 'killed': True}) + '\n')
        from lab.desk import journal as desk_journal
        # The real LEDGER grows; uncap the newest-first window so the 2026-09-26 fixtures are not pushed out by new lines (#3113).
        with patch.object(live, '_journal', return_value=journal), patch.object(live, 'STATE_DIR', state), \
                patch.object(desk_journal, 'ENTRIES_MAX', 10_000):
            code, system = self.status('/api/system', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        j = system['journal']
        self.assertEqual({k: p['status'] for k, p in j['parts'].items()}, {'decisions': 'ok', 'kills': 'ok', 'releases': 'ok'})
        kinds = {e['kind'] for e in j['entries']}
        self.assertTrue({'decision', 'kill', 'release'} <= kinds, kinds)
        for e in j['entries']:
            self.assertTrue({'as_of', 'source', 'basis', 'status'} <= set(e['meta']), e)
            self.assertTrue(e['meta'].get('link') or e.get('related'), e)
        ats = [str(e['meta']['as_of']) for e in j['entries']]
        self.assertEqual(ats, sorted(ats, reverse=True))
        capped = 'credit-spread-equity-filter'
        cap = next(e for e in j['entries'] if e['kind'] == 'decision' and (e.get('related') or {}).get('id') == capped)
        self.assertIn(f'Applied in lab/trading/live.py: {capped} capped at 10% of equity', cap['detail'])
        self.assertRegex(cap['meta']['link'], r'/blob/main/docs/decisions/LEDGER\.md#L\d+$')
        self.assertFalse(any(e['kind'] == 'rule' and e['related']['id'] == capped for e in j['entries']))
        kill = next(e for e in j['entries'] if e['kind'] == 'kill' and e['related']['id'] == 'crypto-trend')
        # A latch is not a flat book: the served fill-attributed holdings still hold BTC after the kill (#162 review).
        self.assertEqual((kill['meta']['as_of'], kill['flat'], kill['text']), ('2026-09-26T00:10:00+00:00', 'pending',
                         'crypto-trend kill latched: model NAV -26% from peak (rule -25%); flatten pending: still holds BTC/USD at 2026-09-26T00:10:30+00:00'))
        self.assertTrue(any(e['related'] == {'kind': 'alpha', 'id': 'asset_fair'} for e in j['entries'] if e['kind'] == 'kill'))
        self.assertTrue(any(e['related'] == {'kind': 'alpha', 'id': 'ai-ideas'} for e in j['entries'] if e['kind'] == 'kill'))

    def test_journal_failure_is_served_not_raised(self):
        from lab.desk import journal
        with patch.object(journal, 'build', side_effect=RuntimeError('boom')):
            code, system = self.status('/api/system', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual((system['journal']['meta']['status'], system['journal']['entries']), ('failed', []))
        self.assertIn('boom', system['journal']['meta']['reason'])

    def test_an_unreadable_valuation_ledger_is_failed_not_no_records(self):
        from lab.trading import live
        from lab.accounting import fill_nav
        journal = {'sleeves': {}, 'runs': [{'id': 'd1-open', 'at': '2026-09-24T13:31:00+00:00', 'session': 'open', 'executed': True, 'orders': [],
                                            'sleeves': {'etf-sma-trend': {'nav': 1.0, 'tier': 'promoted'}}}]}
        account = {'sleeves': {'etf-sma-trend': {'shares': {}, 'capital': 1.0, 'nav': 1.0}}}
        with patch.dict(service.JOBS['account'], value=account), patch.object(live, '_journal', return_value=journal), \
                patch.object(fill_nav, 'read', side_effect=OSError('disk gone')):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        etf = next(a for a in desk['alphas'] if a['id'] == 'etf-sma-trend')
        self.assertEqual((etf['forward_fill']['meta']['status'], etf['divergence']['meta']['status']), ('failed', 'failed'))
        self.assertIn('disk gone', etf['forward_fill']['meta']['reason'])
        self.assertIsNone(etf['forward_fill']['pnl'])

    def test_desk_serves_the_tokenized_gap_book_kill_stops_and_short_limits_with_as_of(self):
        """#2405 AC 4: /api/desk ``tokenized_gap`` serves the sleeve's fill NAV, peak and drawdown, its latched kill, each
        stop level and the ADR 0019 withholds, each part with its as_of; the core view keeps it whole."""
        from lab.trading import live
        t_book, t_kill, t_stop = '2026-11-13T15:00:00+00:00', '2026-11-13T15:00:01+00:00', '2026-11-13T16:10:00+00:00'
        withheld = {'QQQ': {'limit': 'name_equity', 'reason': 'QQQ short would be 12% of equity (limit 10%)'}}
        journal = {'sleeves': {}, 'runs': [
            {'id': '2026-11-13-open', 'at': t_book, 'session': 'open', 'executed': True, 'orders': [], 'short_limit': withheld},
            {'id': '2026-11-13-crypto', 'at': '2026-11-14T00:10:00+00:00', 'session': 'crypto', 'executed': True, 'orders': []}],
            'reconcile_runs': [{'id': '2026-11-13-reconcile-1110', 'at': t_stop, 'session': 'reconcile', 'executed': True, 'orders': []}],
            'killed': {'tokenized-gap': {'at': t_kill, 'nav': 0.79, 'peak': 1.0, 'drawdown': -0.21, 'kill_drawdown': -0.2}},
            'tokenized_gap': {'status': 'reconciled', 'reason': None, 'nav': 0.79, 'peak': 1.0, 'drawdown': -0.21,
                              'realized_usd': -1500.0, 'unrealized_usd': -600.0, 'capital': 15000.0, 'inception': t_book,
                              'unavailable_streak': 0, 'as_of': t_book, 'positions': {'QQQ': {'qty': -7, 'entry_price': 500.0}},
                              'marks': {'QQQ': 510.0},
                              'stops': {'QQQ': {'side': 'short', 'qty': -7, 'basis_price': 500.0, 'stop_basis': 'entry_fill',
                                                'stop': 515.0, 'since': t_book, 'set_at': t_book, 'status': 'armed',
                                                'last_trade': 510.0, 'last_trade_at': t_stop, 'checked_at': t_stop}}}}
        with patch.object(live, '_journal', return_value=journal):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
            core_code, core = self.status('/api/desk?view=core', headers={'Authorization': AUTH})
        self.assertEqual((code, core_code), (200, 200))
        tg = desk['tokenized_gap']
        self.assertEqual(core['tokenized_gap'], tg)
        self.assertEqual({k: tg['book'][k] for k in ('status', 'nav', 'peak', 'drawdown', 'realized_usd', 'unrealized_usd', 'as_of')},
                         {'status': 'reconciled', 'nav': 0.79, 'peak': 1.0, 'drawdown': -0.21, 'realized_usd': -1500.0,
                          'unrealized_usd': -600.0, 'as_of': t_book})
        self.assertNotIn('positions', tg['book'])  # the stop levels are served, the journal's positions and marks are not
        self.assertEqual((tg['kill']['state'], tg['kill']['latched']['drawdown'], tg['kill']['as_of']), ('killed', -0.21, t_kill))
        self.assertEqual(tg['kill']['rule'], {k: live.SLEEVE_KILLS['tokenized-gap'][k] for k in ('kill', 'decided', 'by')})
        self.assertEqual({k: tg['stops']['QQQ'][k] for k in ('side', 'stop', 'stop_basis', 'status', 'last_trade', 'as_of')},
                         {'side': 'short', 'stop': 515.0, 'stop_basis': 'entry_fill', 'status': 'armed', 'last_trade': 510.0,
                          'as_of': t_stop})
        self.assertEqual(tg['short_limit'], {  # the newest Alpaca session, not the crypto run after it
            'session': {'run': '2026-11-13-open', 'as_of': t_book, 'withheld': withheld},
            'reconcile': {'run': '2026-11-13-reconcile-1110', 'as_of': t_stop, 'withheld': {}}})

    def test_desk_serves_each_sleeves_dollar_line(self):
        """#3009 item 3: /api/desk ``sleeve_dollars`` carries each Alpaca sleeve's allocation + realized + unrealized
        - fees = NAV in dollars, the account's equity and what no sleeve holds."""
        from lab.trading import live
        journal = {'sleeves': {}, 'runs': [], 'last': {'at': '2026-11-21T15:05:00+00:00'},
                   'fill_book': {'sleeves': {'trend': {'kind': 'shares', 'capital': 5_000.0, 'nav': 1.0, 'marks': {},
                                                       'inception': '2026-11-01T14:05:00+00:00'}}}}
        with patch.object(live, '_journal', return_value=journal), \
                patch.dict(service.JOBS['account'], value={'account': {'status': 'current', 'equity': '96000'}}):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        sd = desk['sleeve_dollars']
        self.assertEqual((sd['as_of'], sd['equity'], sd['sleeves']['trend']['nav_usd'], sd['not_in_sleeves']),
                         ('2026-11-21T15:05:00+00:00', 96_000.0, 5_000.0, 91_000.0))

    def test_desk_tokenized_gap_without_a_book_is_unavailable_and_a_failed_journal_read_an_error(self):
        """#2405 AC 4: a sleeve never valued is ``unavailable`` with nulls, never a zero NAV or P&L; an unreadable journal
        is served as the error, never as an empty book."""
        from lab.trading import live
        with patch.object(live, '_journal', return_value={'sleeves': {}, 'runs': []}):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        tg = desk['tokenized_gap']
        self.assertEqual((tg['book']['status'], tg['book']['nav'], tg['book']['drawdown'], tg['book']['realized_usd'], tg['book']['as_of']),
                         ('unavailable', None, None, None, None))
        self.assertEqual((tg['kill']['state'], tg['kill']['latched'], tg['kill']['as_of']), ('armed', None, None))
        self.assertEqual((tg['stops'], tg['short_limit']), ({}, {'session': None, 'reconcile': None}))
        with patch.object(live, '_journal', side_effect=OSError('volume busy')):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual((code, desk['tokenized_gap']), (200, {'error': 'OSError: volume busy'}))

    def test_fixture_mode_serves_light_views_and_pages(self):
        fixtures = Path(self.dir.name) / 'fixtures'
        fixtures.mkdir()
        full = {'accounts': {'alpaca_positions': [{'symbol': f'S{i}', 'unrealized_pl': float(i)} for i in range(12)]},
                'opportunities': [{'scanner': 'crypto_fair', 'created_at': '2026-09-25T00:00:00+00:00'}] * 30,
                'intel': {'gainers': [{'symbol': 'ZZ', 'illiquid': True}, {'symbol': 'OK'}], 'news': []}}
        (fixtures / 'desk.json').write_text(json.dumps(full))
        (fixtures / 'research.json').write_text(json.dumps({'leaderboard': {'experiments': [{'experiment': 'x', 'equity': [[1, 1]]}]}, 'kalshi': {'verdict': 'v', 'rows': [1] * 99},
                                                            'kalshiWeather': {'verdict': 'w'}, 'studies': {'exit_overlay': {}}, 'forecast_feed': {'source': 'runtime'}}))
        with patch.object(service, 'DEV', True), patch.dict(os.environ, {'DESK_FIXTURES': str(fixtures)}):
            _, desk = self.status('/api/desk')
            _, page = self.status('/api/list?kind=signals&offset=10&limit=5')
            _, gainers = self.status('/api/list?kind=gainers')
            _, research = self.status('/api/research')
            _, curve = self.status('/api/detail?kind=experiment&name=x')
        self.assertEqual(len(desk['accounts']['alpaca_positions']), 8)
        self.assertEqual(desk['accounts']['alpaca_positions_total'], 12)  # the 8 are a top list, never the whole book
        self.assertEqual(len(desk['accounts']['positions_index']), 12)
        self.assertFalse({'opportunities', 'counts'} & set(desk))  # #538 B3: the signals list page serves them, with its total
        self.assertEqual([r['symbol'] for r in desk['intel']['gainers']], ['OK'])
        self.assertEqual((len(page['items']), page['total'], page['more']), (5, 30, True))
        self.assertEqual([r['symbol'] for r in gainers['items']], ['OK'])
        self.assertEqual((research['leaderboard']['experiments'][0].get('equity'), research['leaderboard']['experiments'][0]['curves']), (None, True))
        self.assertEqual(set(research), {'leaderboard', 'forecast_feed'})  # #538 B4: a saved snapshot's studies and Kalshi files are not served
        self.assertEqual(curve['equity'], [[1, 1]])

    def test_healthz_reports_the_crypto_session_and_scan_cycle_durations(self):
        record = {'last': '2026-09-24', 'expected': True}
        with patch.dict(service.JOBS['account'], value={'crypto_session': record}), \
                patch.dict(service.JOBS['scanners'], seconds=31.4, at='2026-09-25T01:55:00+00:00', error=None):
            h = service.health(datetime(2026, 9, 25, 2, 0, tzinfo=timezone.utc))
            early = service.health(datetime(2026, 9, 25, 1, 0, tzinfo=timezone.utc))
            code, body = self.status('/healthz')
        self.assertEqual((h['ok'], h['crypto_session']['missed'], h['crypto_session']['last']), (True, True, '2026-09-24'))
        self.assertEqual(h['scan_cycle']['last'], {'kind': 'full', 'seconds': 31.4, 'at': '2026-09-25T01:55:00+00:00', 'failed': False})
        self.assertEqual(set(h['scan_cycle']), {'last', 'full'})  # one kind of cycle since the fast scan stopped (2026-11-22)
        self.assertEqual(h['scan_cycle']['full']['seconds'], 31.4)
        self.assertEqual(code, 200)
        self.assertEqual((body['crypto_session']['last'], body['scan_cycle']['full']['seconds']), ('2026-09-24', 31.4))
        from lab.calendars import nyse as nyse_calendar  # #259: the NYSE calendar's coverage is visible, so a lapse shows
        self.assertEqual(body['calendar'], {'covered_through': nyse_calendar.covered_through()})
        self.assertFalse(early['crypto_session']['missed'])  # due by 01:10 UTC
        self.assertIsNone(body['crypto_session']['venue_mismatch'])  # #2179: served, so the crypto-venue alert reads clear
        mismatch = {**record, 'venue_mismatch': {'journal': 'alpaca', 'env': 'bybit'}}
        with patch.dict(service.JOBS['account'], value={'crypto_session': mismatch}):
            code, body = self.status('/healthz')
        self.assertEqual((code, body['crypto_session']['venue_mismatch']), (200, {'journal': 'alpaca', 'env': 'bybit'}))
        with patch.dict(service.JOBS['account'], value=None), patch.dict(service.JOBS['scanners'], at=None):
            empty = service.health()
        self.assertEqual((empty['crypto_session'], empty['scan_cycle']), (None, {'last': None}))

    def test_healthz_stays_ok_and_200_while_the_crypto_session_is_missed_or_scans_fail(self):
        # QA (backend/plan-fields): the deploy's health check reads /healthz; a missed session or a failing scan cycle is
        # reported in the body, never as a non-200 or ok=false that would fail a deploy or look like a dead service.
        with patch.dict(service.JOBS['account'], value={'crypto_session': {'last': '2020-01-01', 'expected': True}}), \
                patch.dict(service.JOBS['scanners'], seconds=None, at='2026-09-25T01:55:00+00:00', error='Boom: x'):
            code, body = self.status('/healthz')
            query_code, _ = self.status('/healthz?verbose=1')
        self.assertEqual((code, body['ok']), (200, True))
        from lab.trading import live
        self.assertEqual(body['crypto_session']['missed'], datetime.now(timezone.utc).time() >= live.CRYPTO_MISSED_AFTER)
        self.assertEqual(body['scan_cycle']['last'], {'kind': 'full', 'seconds': None, 'at': '2026-09-25T01:55:00+00:00', 'failed': True})
        self.assertNotIn('fast', body['scan_cycle'])
        self.assertEqual(query_code, 401)  # only the bare path is public
        self.assertEqual(set(body), {'ok', 'source', 'env', 'heartbeat', 'liveness', 'crypto_session', 'scan_cycle', 'calendar', 'alerts_last_run', 'settlements', 'restore_fence', 'process'})  # nothing sensitive added (env: production|staging|dev; process: the mode word only, #2261; calendar: covered_through only, #259; alerts_last_run: a timestamp or None, #454; liveness: statuses, times and ages, no error text, #538, and a failed job's error class and category from a fixed vocabulary, deploy review 2026-10-09-1406; settlements {status, age_s} and restore_fence {fenced}: flags only, #524)

    def test_source_view_edges(self):
        # QA (backend/plan-fields): a source that never read successfully has no last_ok_at; a good read is served as is.
        # #4: the failure time is failed_at, never at (at means when the account was read).
        self.assertEqual(service.source_view({'value': None, 'at': 't1', 'error': 'KalshiError:\n  503\tdown'}),
                         {'error': 'KalshiError: 503 down', 'failed_at': 't1'})
        self.assertEqual(service.source_view({'value': {'balance': 1}, 'at': 't1', 'error': 'E: x'}), {'error': 'E: x', 'failed_at': 't1'})
        self.assertEqual(service.source_view({'value': {'at': 't0', 'balance': 1}, 'at': 't2', 'error': 'E'}),
                         {'error': 'E', 'failed_at': 't2', 'last_ok_at': 't0'})
        self.assertEqual(service.source_view({'value': {'at': 't0', 'balance': 1}, 'at': 't2', 'error': None}), {'at': 't0', 'balance': 1})
        self.assertIsNone(service.source_view({'value': None, 'at': None, 'error': None}))
        self.assertNotIn('balance', service.source_view({'value': {'at': 't0', 'balance': {'total_usd': 5}}, 'at': 't2', 'error': 'E'}))

    def test_crypto_session_alert_without_a_record_is_silent(self):
        from lab.core import activity
        service._CRYPTO_ALERTED.clear()
        with patch.object(activity, 'log') as log:
            self.assertIsNone(service.crypto_session_alert(None, datetime(2026, 9, 25, 2, tzinfo=timezone.utc)))
            quiet = service.crypto_session_alert({'last': None, 'expected': False}, datetime(2026, 9, 25, 2, tzinfo=timezone.utc))
        self.assertEqual((log.call_count, quiet['missed']), (0, False))  # no crypto sleeve: nothing to miss, nothing to alert
        service._CRYPTO_ALERTED.clear()

    def test_the_crypto_sessions_last_failure_is_served_class_on_healthz_text_on_system(self):  # #3039
        error = 'BaselineError: bybit spot has no baseline and the desk is not provably flat there (the basket fill book holds 0.5 ETH/USD)'
        record = {'last': '2026-09-24', 'expected': True, 'last_failure': {'at': '2026-09-25T01:00:00+00:00', 'error': error}}
        with patch.dict(service.JOBS['account'], value={'crypto_session': record}):
            code, body = self.status('/healthz')
            system = service.crypto_session_view()
        self.assertEqual((code, body['crypto_session']['last_failure']),
                         (200, {'at': '2026-09-25T01:00:00+00:00', 'class': 'BaselineError', 'kind': 'other'}))
        self.assertNotIn('ETH', json.dumps(body))  # /healthz is public: never the text
        self.assertEqual(system['last_failure']['error'], error)
        with patch.dict(service.JOBS['account'], value={'crypto_session': {'last': '2026-09-24', 'expected': True}}):
            self.assertIsNone(self.status('/healthz')[1]['crypto_session']['last_failure'])
        from lab.core import activity
        service._CRYPTO_ALERTED.clear()
        with patch.object(activity, 'log') as log:
            service.crypto_session_alert(record, datetime(2026, 9, 25, 1, 20, tzinfo=timezone.utc))
        text = log.call_args[0][1]
        self.assertIn(f'last failure: {error}', text)
        self.assertTrue(text.endswith('the trader retries every 15 minutes'), text)  # #3034: not every minute
        service._CRYPTO_ALERTED.clear()

    def test_slim_ai_ideas_carries_the_record_keys_only_when_the_book_has_them(self):
        stats = {'alpha': {'n': 1, 'mean_pct': 0.4, 't': None}, 'veto_rate': 0.5, 'veto_n': 2,
                 'limits': {'allocation': 0.05, 'max_idea_share': 0.4, 'kill_drawdown': -0.15}}
        slim = service.slim_ai_ideas({'ideas': {}, 'closed': [], **stats})
        self.assertEqual({k: slim[k] for k in stats}, stats)
        self.assertFalse(set(stats) & set(service.slim_ai_ideas({'ideas': {}, 'closed': []})))

    def test_an_ai_ideas_mark_older_than_one_session_is_an_error_event_once_an_hour(self):
        # #3482: a held AI idea's mark that missed a session reached no alert; an hourly error event opens activity-errors.
        from lab.core import activity
        t0 = datetime(2026, 9, 29, 14, 5, tzinfo=timezone.utc)
        ai = {'marks_behind': {'NVDA': {'mark': 97.0, 'mark_at': '2026-09-25T14:10:00+00:00', 'basis': 'last mark'}}}
        scheduler._AI_MARKS_ALERTED.clear()
        with patch.object(activity, 'log') as log:
            self.assertEqual(scheduler.ai_marks_alert({'exits_now': []}, t0), [])
            self.assertEqual(scheduler.ai_marks_alert(ai, t0), ['NVDA'])
            self.assertEqual(scheduler.ai_marks_alert(ai, t0 + timedelta(minutes=55)), [])  # once an hour, not every pass
            self.assertEqual(scheduler.ai_marks_alert(ai, t0 + timedelta(minutes=60)), ['NVDA'])
            scheduler.ai_marks_alert({'error': 'HTTPError'}, t0 + timedelta(minutes=65))  # priced again or unread: forgotten
            self.assertEqual(scheduler.ai_marks_alert(ai, t0 + timedelta(minutes=70)), ['NVDA'])
        self.assertEqual(log.call_count, 3)
        self.assertEqual(log.call_args[0][0], 'error')
        self.assertIn('NVDA 97 at 2026-09-25T14:10:00+00:00 (last mark)', log.call_args[0][1])
        self.assertEqual(log.call_args[1]['symbols'], ['NVDA'])
        scheduler._AI_MARKS_ALERTED.clear()

    def test_a_missed_crypto_session_is_alerted_once_a_day(self):
        from lab.core import activity
        record = {'last': '2026-09-24', 'expected': True}
        service._CRYPTO_ALERTED.clear()
        with patch.object(activity, 'log') as log:
            service.crypto_session_alert(record, datetime(2026, 9, 25, 1, 5, tzinfo=timezone.utc))
            self.assertEqual(log.call_count, 0)
            for minute in (11, 12, 40):
                service.crypto_session_alert(record, datetime(2026, 9, 25, 1, minute, tzinfo=timezone.utc))
            service.crypto_session_alert({'last': '2026-09-25', 'expected': True}, datetime(2026, 9, 25, 2, 0, tzinfo=timezone.utc))
        self.assertEqual(log.call_count, 1)
        self.assertEqual(log.call_args[0][0], 'alert')
        self.assertIn('2026-09-25', log.call_args[0][1])
        service._CRYPTO_ALERTED.clear()

    def test_desk_says_when_the_kalshi_demo_account_could_not_be_read(self):
        old = {'env': 'demo', 'at': '2026-09-25T12:00:00Z', 'balance': {'total_usd': 900.0}, 'positions': [{'ticker': 'KXBTCD-X', 'pnl': 1.0}]}
        with patch.dict(service.JOBS['kalshi'], value=old, at='2026-09-25T12:05:00+00:00',
                        error='KalshiError: kalshi demo GET /portfolio/balance -> 503: ' + 'x' * 400):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        k = desk['accounts']['kalshi_demo']
        # #4: {error, failed_at, last_ok_at} and no figures; the failure time is never served as the read time "at"
        self.assertEqual((k['failed_at'], k['last_ok_at']), ('2026-09-25T12:05:00+00:00', '2026-09-25T12:00:00Z'))
        self.assertEqual(set(k), {'error', 'failed_at', 'last_ok_at'})  # not even a fills count of 0
        self.assertTrue(k['error'].startswith('KalshiError: kalshi demo GET /portfolio/balance -> 503'))
        self.assertLessEqual(len(k['error']), 120)
        self.assertNotIn('positions', k)  # never last hour's positions presented as the account now
        with patch.dict(service.JOBS['kalshi'], value=old, at='2026-09-25T12:10:00+00:00', error=None):
            _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(desk['accounts']['kalshi_demo']['balance'], {'total_usd': 900.0})
        with patch('lab.predmarkets.kalshi_account.Kalshi') as k:  # without credentials the job fails with a clear reason
            k.return_value.configured = False
            with self.assertRaisesRegex(RuntimeError, 'not configured'):
                service.kalshi_job()

    def test_a_failed_kalshi_read_never_shows_the_last_balance_anywhere(self):
        # QA/risk repro: a $900 balance read at 12:00 was shown in the pulse as read at 13:05, the failure time.
        from lab.desk import regime
        old = {'env': 'demo', 'at': '2026-09-25T12:00:00Z', 'balance': {'total_usd': 900.0}, 'resting_orders': [{'order_id': 'o'}],
               'positions': [{'ticker': 'KXBTCD-26SEP2517-T1', 'pnl': 1.0, 'name': 'BTC bet'}],
               'perps': {'equity': 50.0, 'margin_used': 5.0, 'positions': [{'ticker': 'KXBTCPERP1', 'pnl': 2.0, 'contracts': 3, 'side': 'SHORT'}]}}
        seen = {}
        hedge = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {'BTC-USD': 0.03}, 'mirror': {},
                 'account': {'venue': 'okx_demo', 'positions': [{'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'SHORT', 'contracts': 2.0,
                                                                 'coins': -0.02, 'pnl': 0.5}]}}
        with patch.dict(service.JOBS['kalshi'], value=old, at='2026-09-25T13:05:00+00:00', error='KalshiError: kalshi demo GET /portfolio/balance -> 503'), \
                patch.dict(service.JOBS['hedge'], value=hedge, at='2026-09-25T13:04:00+00:00', error=None):
            code, pulse = self.status('/api/pulse', headers={'Authorization': AUTH})
            _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
            with patch.object(regime, 'build', side_effect=lambda intel, account, plan, kalshi, *a, **kw: seen.update(kalshi=kalshi) or {}):
                service.build_market_read(offline=True)
            now = service.now_text()
        self.assertEqual(code, 200)
        k = pulse['totals']['kalshi_demo']
        self.assertEqual((k['balance'], k['open_pl'], k['failed_at'], k['last_ok_at']), (None, None, '2026-09-25T13:05:00+00:00', '2026-09-25T12:00:00Z'))
        self.assertIn('503', k['error'])
        self.assertNotIn('at', k)  # "at" means when the account was read; the failure time is failed_at
        self.assertNotIn('kalshi_perps', pulse['totals'])  # #538 B3: not served at all (develop: null on a failed read)
        self.assertEqual([p for p in pulse['positions'] if p['venue'] in ('kalshi_demo', 'kalshi_perps')], [])
        self.assertEqual((seen['kalshi']['balance'], seen['kalshi']['resting_orders'], seen['kalshi']['positions']), (None, [], []))
        self.assertNotIn('at', seen['kalshi'])
        self.assertNotIn('900', json.dumps(now))
        self.assertIn('Kalshi demo: account read failed', json.dumps(now))
        # #5: the bets are unknown, so the hedge is unknown (never "partly hedged" or "unwinding" against no bets); since
        # #538 B3 the desk is the hedge's one home
        self.assertNotIn('hedge', pulse)
        h = desk['hedge']
        self.assertEqual((h['state'], h['failed_source'], h['failed_at']), ('unknown', 'kalshi', '2026-09-25T13:05:00+00:00'))
        self.assertEqual([(c['coin'], c['state'], c['bet_coins'], c['net_coins'], c['pnl']) for c in h['coins']], [('BTC', 'unknown', None, None, None)])
        self.assertEqual(h['coins'][0]['perp_contracts'], -2.0)  # the perps are the hedge job's own (good) read
        with patch.dict(service.JOBS['kalshi'], value=old, at='2026-09-25T13:10:00+00:00', error=None):
            _, pulse = self.status('/api/pulse', headers={'Authorization': AUTH})
        self.assertEqual(pulse['totals']['kalshi_demo'], {'balance': 900.0, 'open_pl': 1.0})  # a good read is served as before

    def test_a_failed_hedge_job_is_unknown_in_the_desk_and_now(self):
        # #31: run_job keeps the last good value and stamps it with the failure time; nothing from it is shown as now.
        stale = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {'BTC-USD': 0.03}, 'mirror': {},
                 'trades': [{'venue': 'okx_demo', 'ticker': 'BTC-USDT-SWAP', 'side': 'sell', 'target': -2.0, 'exposure_coins': 0.03, 'status': 'filled'}],
                 'account': {'venue': 'okx_demo', 'equity': 900.0, 'positions': [{'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'SHORT',
                                                                                  'contracts': 2.0, 'coins': -0.02, 'pnl': 0.5}]}}
        kalshi = {'at': '2026-09-25T13:00:00Z', 'balance': {'total_usd': 900.0},
                  'positions': [{'ticker': 'KXBTCD-26SEP2517-T84999.99', 'pnl': 1.0, 'close_time': '2026-09-25T21:00:00Z'}]}
        with patch.dict(service.JOBS['hedge'], value=stale, at='2026-09-25T13:05:00+00:00', error='NetworkError: okx\n 502'), \
                patch.dict(service.JOBS['kalshi'], value=kalshi, at='2026-09-25T13:00:01+00:00', error=None):
            _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
            text = service.now_text()['headline']  # the "now" line (#538 B3: computed for now.next, its prose no longer sent)
        h = desk['hedge']
        self.assertEqual((h['state'], h['failed_source'], h['failed_at'], h['at'], h['error'], h['coins'], h['trades']),
                         ('unknown', 'hedge', '2026-09-25T13:05:00+00:00', None, 'NetworkError: okx 502', [], []))
        self.assertIn('Kalshi: 1 BTC 5pm ET bet; perps hedge unknown (hedge job failed', text)
        self.assertNotIn('BTC-perp', text)  # the old run's "hedged with -2 BTC-perp" is not shown as now
        self.assertNotIn('hedge_error', desk)
        # the market read's bot plan gets the unknown hedge, never the last good run's exposure
        from lab.desk import regime
        seen = {}
        with patch.dict(service.JOBS['hedge'], value=stale, at='2026-09-25T13:05:00+00:00', error='NetworkError: okx 502'), \
                patch.object(regime, 'build', side_effect=lambda intel, account, plan, kalshi, hedge, *a, **kw: seen.update(hedge=hedge) or {}):
            service.build_market_read(offline=True)
        self.assertEqual((seen['hedge']['state'], seen['hedge']['failed_at'], seen['hedge']['status']), ('unknown', '2026-09-25T13:05:00+00:00', 'error'))
        self.assertNotIn('exposure', seen['hedge'])
        with patch.dict(service.JOBS['hedge'], value=stale, at='2026-09-25T13:06:00+00:00', error=None), \
                patch.object(regime, 'build', side_effect=lambda intel, account, plan, kalshi, hedge, *a, **kw: seen.update(hedge=hedge) or {}):
            service.build_market_read(offline=True)
        self.assertIs(seen['hedge'], stale)  # a good run is passed as is
        if desk.get('book'):  # the bets count as an unknown leg, never at the failed run's delta
            btc = {e['underlying']: e for e in desk['book']['exposure']}.get('BTC')
            self.assertIsNone((btc or {}).get('net_usd'))

    def test_kalshi_account_value_and_fill_counts_have_one_definition(self):
        # docs/state/2026-09-26.md (in git history) section 7: counts.kalshi_fills was 20 (the account's latest-20 window) while the
        # ledger listed 166 Kalshi fills; the chip showed cash while the series and the position said otherwise.
        from lab.accounting import ledger
        from lab.desk import brief
        con = ledger._db()
        for i in range(3):
            con.execute(ledger.INSERT_FILL, (f'k{i}', 'kalshi', 'KXFED-X', 'buy', 1, 0.5, 0.01,
                                             f'2026-09-26T0{i}:00:00Z', f'ko{i}', 'probe', 'kalshi:demo'))
        con.execute(ledger.INSERT_FILL, ('a1', 'alpaca', 'SPY', 'buy', 1, 600.0, 0.0, '2026-09-26T13:00:00Z', 'o1', 'strategy', 'alpaca:strategy'))
        con.commit()
        con.close()
        kalshi = {'env': 'demo', 'at': '2026-09-26T12:00:00Z', 'resting_orders': [],
                  'balance': {'total_usd': 861.928, 'cash_usd': 861.928, 'positions_value_usd': 18.675, 'equity_usd': 880.603, 'confirmed': True},
                  'positions': [{'ticker': 'KXPAYROLLS-26SEP-T100000', 'mark': 0.415, 'value': 18.675, 'cost': 17.55, 'pnl': 1.125}],
                  'recent_fills': [{'ticker': 'KXFED-X', 'count': 1.0}]}  # the account's window: one fill
        auth = {'Authorization': AUTH}
        with patch.dict(service.JOBS['kalshi'], value=kalshi, at='2026-09-26T12:00:01+00:00', error=None):
            _, pulse = self.status('/api/pulse', headers=auth)
            _, desk = self.status('/api/desk', headers=auth)
            _, page = self.status('/api/list?kind=kalshi_fills&limit=2', headers=auth)
        self.assertEqual(pulse['totals']['kalshi_demo'], {'balance': 880.603, 'open_pl': 1.125})  # cash + positions
        self.assertNotIn('counts', desk)  # #538 B3: the list page's total is the count
        # every Kalshi fill in the ledger, not the account's window of 1
        self.assertEqual((page['total'], [f['id'] for f in page['items']], page['more']), (3, ['k2', 'k1'], True))
        self.assertEqual({f['venue'] for f in page['items']}, {'kalshi'})
        self.assertEqual(brief.facts({}, {}, kalshi, [], [])['our_book']['kalshi_demo']['balance'], 880.603)

    def test_the_brief_says_a_failed_kalshi_read_failed(self):
        from lab.desk import brief
        failed = {'error': 'KalshiError: 503', 'failed_at': 't', 'balance': None, 'positions': [], 'resting_orders': []}
        f = brief.facts({}, {}, failed, [], [])
        self.assertEqual((f['our_book']['kalshi_demo']['balance'], f['our_book']['kalshi_demo']['error']), (None, 'KalshiError: 503'))
        # #5: unknown, not an empty account: the counts and the P&L are null, never 0
        k = f['our_book']['kalshi_demo']
        self.assertEqual((k['positions'], k['open_pl'], k['resting_orders'], k['failed_at']), (None, None, None, 't'))
        good = brief.facts({}, {}, {'balance': {'total_usd': 5.0}, 'positions': [], 'resting_orders': []}, [], [])['our_book']['kalshi_demo']
        self.assertEqual((good['positions'], good['open_pl'], good['resting_orders']), (0, 0, 0))  # a good empty account is 0

    def test_the_equity_anchor_skips_a_stale_account_read(self):
        as_of = datetime(2026, 9, 25, 14, 0, 30, tzinfo=timezone.utc)
        ts = int(as_of.timestamp())
        history = {'period': '1D', 'points': [[ts - 300, 99870.0], [ts + 3600, 99500.0]], 'base_value': 99999.58}
        account = {'status': 'current', 'asOf': as_of.isoformat(), 'equity': 99792.0, 'lastEquity': 100000.0}
        self.assertIs(service.anchor_equity(history, account), history)  # an hour of newer history is never dropped for it
        near = {**history, 'points': [[ts - 300, 99870.0], [ts + 240, 99860.0]]}
        self.assertEqual(service.anchor_equity(near, account)['points'][-1], [ts, 99792.0])  # a bucket inside the lag is replaced
        self.assertIs(service.anchor_equity(near, account, failed=True), near)  # the account job's latest run failed

    def test_qa_brief_job_gets_the_failed_kalshi_view_and_says_so(self):
        # QA re-verify (backend/plan-fields): brief_job must build on kalshi_live(), never the last good JOBS['kalshi'] value.
        from lab.analyst import documents as analyst
        from lab.desk import brief
        old = {'at': '2026-09-25T12:00:00Z', 'balance': {'total_usd': 900.0}, 'positions': [{'ticker': 'KXA-1', 'pnl': 2.0}],
               'resting_orders': [{'order_id': 'o'}], 'perps': {'equity': 50.0}}
        seen = {}
        with patch.dict(service.JOBS['kalshi'], value=old, at='2026-09-25T13:05:00+00:00', error='KalshiError: 503'), \
                patch.object(analyst, 'load', return_value=None), \
                patch.object(brief, 'refresh', side_effect=lambda intel, account, kalshi, *a, **kw: seen.update(kalshi=kalshi) or {}):
            service.brief_job()
        k = seen['kalshi']
        self.assertEqual((k['balance'], k['positions'], k['resting_orders'], k['failed_at'], k['last_ok_at']),
                         (None, [], [], '2026-09-25T13:05:00+00:00', '2026-09-25T12:00:00Z'))
        self.assertNotIn('perps', k)
        self.assertNotIn('at', k)
        text = brief.compose(brief.facts({}, {}, k, [], []))['our_book']
        self.assertIn('Kalshi demo: account read failed; positions unknown.', text)
        self.assertNotIn('0 positions, open P&L +0.00, 0 resting', text)  # a failed read is not an empty account

    def test_qa_kalshi_live_passes_a_good_read_through_and_a_first_failure_has_no_last_ok(self):
        good = {'at': '2026-09-25T12:00:00Z', 'balance': {'total_usd': 900.0}, 'positions': []}
        with patch.dict(service.JOBS['kalshi'], value=good, at='2026-09-25T12:00:01+00:00', error=None):
            self.assertIs(service.kalshi_live(), good)
        with patch.dict(service.JOBS['kalshi'], value=None, at='2026-09-25T13:05:00+00:00', error='KalshiError: 503'):
            first = service.kalshi_live()
            self.assertEqual(service.kalshi_totals(first), {'balance': None, 'open_pl': None, 'error': 'KalshiError: 503',
                                                             'failed_at': '2026-09-25T13:05:00+00:00'})
        self.assertNotIn('last_ok_at', first)
        with patch.dict(service.JOBS['kalshi'], value=None, at=None, error=None):  # never run: nothing, not an error
            self.assertIsNone(service.kalshi_live())
            self.assertEqual(service.kalshi_totals(service.kalshi_live()), {'balance': None, 'open_pl': 0})

    def test_crypto_session_is_expected_only_while_a_crypto_sleeve_is_live(self):
        from lab.trading import live
        journal = {'sleeves': {}, 'runs': [{'id': '2026-09-20-crypto', 'session': 'crypto', 'executed': True}]}
        crypto = type('E', (), {'name': 'crypto-trend', 'tier': 'incubation', 'allocation': 0.1, 'universe': ['BTC/USD']})()
        etf = type('E', (), {'name': 'etf-sma-trend', 'tier': 'promoted', 'allocation': 0.9, 'universe': ['SPY']})()
        with patch.object(live, '_journal', return_value=journal), patch.object(live, 'Alpaca', type('A', (), {'configured': False})):
            with patch.object(live, 'passing', return_value=[etf]):
                retired = live.status()['crypto_session']
            with patch.object(live, 'passing', return_value=[etf, crypto]):
                running = live.status()['crypto_session']
        self.assertEqual((retired, running), ({'last': '2026-09-20', 'expected': False, 'venue_mismatch': None, 'last_failure': None},
                                              {'last': '2026-09-20', 'expected': True, 'venue_mismatch': None, 'last_failure': None}))

    def test_desk_serves_the_options_sleeve_with_max_loss_and_greeks(self):
        # ADR 0037, plan 2026-11-13-options-sleeve-order-path A2: the account job's option legs (live.options_view)
        # as structures with their max loss at expiry and Greeks at the newest recorded chain
        from lab.core import desk_db
        from lab.data import options_chain
        from lab.trading import live, options_fence
        from tests.quant import test_options_book as book
        db = Path(self.dir.name) / 'desk.sqlite'
        con = desk_db.connect(db)
        options_chain.store(con, [book.quote(book.LONG, 4.6, 4.8), book.quote(book.SHORT, 1.9, 2.1)])
        con.close()
        with patch.object(desk_db, 'DB', db), patch.object(live, 'STATE_DIR', Path(self.dir.name)), \
                patch.object(live, '_journal', return_value={'sleeves': {}, 'runs': []}), \
                patch.dict(service.JOBS['account'], value={'positions': [], 'options': book.VERTICAL}):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
            _, core = self.status('/api/desk?view=core', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        opts = desk['accounts']['options']  # before A2: absent, the option legs reached no page
        self.assertEqual(opts['label'], options_fence.LABEL)
        [s] = opts['structures']
        self.assertEqual((s['legs'], s['max_loss'], s['defined_risk'], s['expiry']), ([book.LONG, book.SHORT], 240.0, True, book.EXPIRY))
        self.assertEqual([p['greeks_basis']['day'] for p in opts['positions']], [book.DAY, book.DAY])
        self.assertGreater(opts['totals']['delta'], 0)
        self.assertEqual(core['accounts']['options'], opts)  # the 30 s poll serves it too
        self.assertEqual(desk['accounts']['alpaca_positions'], [])  # no contract among the equity rows

    def test_a_failed_options_view_is_an_error_never_an_empty_book(self):
        from lab.quant import options_book
        from lab.trading import options_fence
        with patch.object(options_book, 'read', side_effect=OSError('disk')):
            self.assertEqual(service.options_view({'positions': [{}]}), {'label': options_fence.LABEL, 'error': 'OSError: disk'})

    def test_desk_serves_the_ai_sleeve_alpha_veto_rate_and_every_limit(self):
        from lab.trading import live
        from lab.predmarkets import kalshi_perps
        from lab.analyst import documents as analyst
        bar = {'entry': 'fill-minute bar', 'exit': 'fill-minute bar'}  # #3: the headline alpha uses fill-minute ideas only
        book = {'ideas': {}, 'closed': [{'id': 'a', 'status': 'closed', 'pnl': 5.0, 'alpha_pct': 1.5, 'bench_basis': bar},
                                        {'id': 'b', 'status': 'closed', 'pnl': -1.0, 'alpha_pct': -0.5, 'bench_basis': bar},
                                        {'id': 'c', 'status': 'closed', 'pnl': 9.0, 'alpha_pct': 7.0, 'bench_basis': {'entry': 'latest trade'}}]}
        not_configured = type('A', (), {'configured': False})
        post_at = datetime(2026, 9, 25, 13, tzinfo=timezone.utc)

        class Clock(datetime):  # the desk reads the post via analyst.load(max_age_hours=36): pin its clock an hour later
            @classmethod
            def now(cls, tz=None):
                at = post_at + timedelta(hours=1)
                return at.astimezone(tz) if tz else at.replace(tzinfo=None)
        with patch.object(analyst, 'STATE', Path(self.dir.name) / 'analyst'), patch.object(analyst, 'datetime', Clock), \
                patch.object(live, 'STATE_DIR', Path(self.dir.name)), \
                patch.object(live, '_journal', return_value={'sleeves': {}, 'runs': [], 'ai_ideas': book}), \
                patch.object(live, 'Alpaca', not_configured), patch.object(live, 'passing', return_value=[]):
            analyst.save('ideas', {'at': post_at.isoformat(), 'items': [{'venue': 'alpaca'}] * 3, 'vetoed': [{'symbol': 'AAPL'}]})
            with patch.dict(service.JOBS['account'], value=live.status()), \
                    patch.dict(service.JOBS['preview'], value={'status': 'preview', 'orders': [], 'limits': live.plan_limits()}):
                code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
                _, pulse = self.status('/api/pulse', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        ai = desk['accounts']['ai_ideas']
        self.assertEqual({k: ai['alpha'][k] for k in ('n', 'mean_pct', 't', 'n_all', 'fallback_share')},
                         {'n': 2, 'mean_pct': 0.5, 't': None, 'n_all': 3, 'fallback_share': 0.333})
        self.assertEqual(ai['alpha']['by_basis']['latest trade'], {'n': 1, 'mean_pct': 7.0, 't': None})
        self.assertEqual(desk['ai_ideas']['exit_reviews_ignored'], {'n': 0, 'recent': []})  # #33: served to the terminal
        self.assertEqual((ai['veto_rate'], ai['veto_n']), (0.25, 4))  # accounts.ai_ideas: the latest post's share
        self.assertEqual(ai['limits'], {'allocation': 0.05, 'max_idea_share': 0.40, 'kill_drawdown': -0.15})
        self.assertEqual(desk['ai_ideas']['alpha'], ai['alpha'])
        # the top level is the veto record's (critic 2026-10-07 PPX-07): no store in this state dir, so no count
        self.assertEqual((desk['ai_ideas']['veto_rate'], desk['ai_ideas']['veto_n'], desk['ai_ideas']['veto_record']['status']),
                         (None, None, 'missing'))
        limits = desk['plan']['value']['limits']
        self.assertEqual({k: limits[k] for k in ('incubation', 'max_sleeve_share')},
                         {'incubation': {'allocation': 0.10, 'kill_drawdown': -0.25}, 'max_sleeve_share': 0.70})
        cap = limits['allocation_caps']['credit-spread-equity-filter']  # user decision 2026-10-23, served with its reason
        self.assertEqual((cap['max'], cap['decided'], cap['by']), (0.10, '2026-10-23', 'user'))
        self.assertIn('ADR 0019 OD1', cap['reason'])
        hedge = {'band': kalshi_perps.BAND, 'min_notional': kalshi_perps.MIN_NOTIONAL, 'stop_before_settle_min': 15, 'equity_cap': 1.0}
        self.assertEqual(desk['hedge']['limits'], hedge)
        self.assertNotIn('hedge', pulse)  # #538 B3: the desk's hedge is its one home

    def test_the_fast_scan_job_is_gone(self):
        # 2026-11-22, owner (simplify step 13): the one-minute fast scan served only the stopped crypto_fair and asset_fair.
        self.assertNotIn('fast', service.JOB_FNS)
        self.assertNotIn('fast', service.CADENCE)
        self.assertNotIn('fast', service.JOBS)
        self.assertFalse(hasattr(service, 'fast_job'))

    def test_failing_job_is_recorded_and_logged(self):
        service.run_job('kalshi', lambda: (_ for _ in ()).throw(RuntimeError('boom')))
        self.assertIn('boom', service.JOBS['kalshi']['error'])
        from lab.core import activity
        self.assertEqual(activity.recent(1)[0]['kind'], 'error')
        service.JOBS['kalshi'].update(value=None, at=None, error=None)

    def test_a_repeated_job_error_is_logged_at_most_every_thirty_minutes(self):
        from lab.core import activity
        logged, clock = [], [1_000_000.0]
        fail = lambda: (_ for _ in ()).throw(RuntimeError('kalshi demo GET /margin/positions -> 500: {"request_id": "abc123"}'))
        service._JOB_ERRORS.clear()
        with patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append(text)), \
                patch.object(service.time, 'time', lambda: clock[0]), patch.object(service.traceback, 'print_exc', lambda: None):
            for _ in range(5):  # a failure every minute
                service.run_job('hedge', fail)
                clock[0] += 60
            clock[0] += 1800
            service.run_job('hedge', fail)
        self.assertEqual(len(logged), 2)
        self.assertIn('repeated 4× since last reported', logged[1])
        self.assertIn('500', service.JOBS['hedge']['error'])  # the job's current error is always shown
        service.JOBS['hedge'].update(value=None, at=None, error=None)
        service._JOB_ERRORS.clear()

    def test_a_failure_that_keeps_repeating_is_reported_less_and_less_often_until_it_recovers(self):
        from lab.core import activity
        logged, clock = [], [1_000_000.0]
        fail = lambda: (_ for _ in ()).throw(RuntimeError('backup failed: no volume backup since 2026-10-21T06:34:40'))
        service._JOB_ERRORS.clear()
        with patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append((clock[0], text))), \
                patch.object(service.time, 'time', lambda: clock[0]), patch.object(service.traceback, 'print_exc', lambda: None):
            for _ in range(24 * 60 // 30):  # a failed attempt every 30 minutes for a day (the backup job's cadence)
                service.run_job('backup', fail)
                clock[0] += 1800
            service.run_job('backup', lambda: {'ok': True})  # recovered
            service.run_job('backup', fail)  # and failing again: reported at once, on the 30-minute schedule again
        gaps = [round((b - a) / 3600, 1) for (a, _), (b, _) in zip(logged, logged[1:])]
        self.assertEqual(gaps[:5], [0.5, 1.0, 2.0, 4.0, 6.0])  # 30 min, 1 h, 2 h, 4 h, then every 6 h
        self.assertEqual(len(logged), 8)  # a day of failures is seven rows (42 on 2026-10-22), then the new outage
        self.assertIn('repeated 1× since last reported', logged[2][1])
        self.assertIn('repeated 11× since last reported', logged[5][1])
        self.assertNotIn('repeated', logged[7][1])  # the new outage after a success starts afresh
        self.assertEqual([v[2] for k, v in service._JOB_ERRORS.items() if k[0] == 'backup'], [scheduler.REPORT_FIRST])
        service.JOBS['backup'].update(value=None, at=None, error=None)
        service._JOB_ERRORS.clear()

    def test_a_job_that_recovers_reports_its_next_failure_at_once(self):
        from lab.core import activity
        logged, clock = [], [1_000_000.0]
        fail = lambda: (_ for _ in ()).throw(RuntimeError('kalshi demo GET /margin/positions -> 500'))
        service._JOB_ERRORS.clear()
        service._JOB_ERRORS[('kalshi', 'other job error')] = [clock[0], 3]  # another job's throttle is left alone
        with patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append(text)), \
                patch.object(service.time, 'time', lambda: clock[0]), patch.object(service.traceback, 'print_exc', lambda: None):
            service.run_job('hedge', fail)
            clock[0] += 60
            service.run_job('hedge', fail)  # throttled
            clock[0] += 60
            service.run_job('hedge', lambda: {'ok': True})  # recovered
            self.assertNotIn('hedge', {k[0] for k in service._JOB_ERRORS})
            clock[0] += 60
            service.run_job('hedge', fail)  # a new outage, minutes later: reported, not folded into the old one
        self.assertEqual(len(logged), 2)
        self.assertNotIn('repeated', logged[1])
        self.assertIn(('kalshi', 'other job error'), service._JOB_ERRORS)
        service.JOBS['hedge'].update(value=None, at=None, error=None)
        service._JOB_ERRORS.clear()


class FredRowTests(unittest.TestCase):
    NOW = datetime(2026, 11, 9, 17, tzinfo=timezone.utc)

    def rows(self, fallbacks=None, reads=None):
        from lab.data import loaders as data
        with patch.dict(data._SNAPSHOT_FALLBACK, fallbacks or {}, clear=True), \
                patch.dict(data._FRED_LIVE_READ, reads or {}, clear=True):
            return service.fred_rows(self.NOW)

    def test_a_series_served_from_its_snapshot_is_a_fallback_row_with_its_age(self):
        rows = self.rows(fallbacks={'BAA10Y': '2026-10-19'})
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['status'], rows[0]['updatedAt'], rows[0]['ageDays'], rows[0]['servedFrom']),
                         ('fallback', '2026-10-19', 21, 'snapshot'))
        self.assertIn('BAA10Y', rows[0]['name'])
        self.assertEqual(self.rows(), [])

    def test_a_live_read_is_an_ok_row_with_its_last_observation_and_fetch_time(self):
        fetched = self.NOW.timestamp() - 600
        row, = self.rows(reads={'BAA10Y': {'served': 'live', 'last': '2026-11-05', 'fetched_at': fetched}})
        self.assertEqual((row['status'], row['updatedAt'], row['ageDays'], row['servedFrom'], row['error']),
                         ('ok', '2026-11-05', 4, 'live', None))
        self.assertEqual(row['fetchedAt'], '2026-11-09T16:50:00Z')

    def test_an_old_observation_is_stale_and_a_failed_fetch_on_the_cache_is_a_fallback(self):
        row, = self.rows(reads={'BAA10Y': {'served': 'live', 'last': '2026-10-30', 'fetched_at': self.NOW.timestamp()}})
        self.assertEqual(row['status'], 'stale')
        row, = self.rows(reads={'BAA10Y': {'served': 'stale_cache', 'last': '2026-11-05', 'fetched_at': 0.0}})
        self.assertEqual((row['status'], row['servedFrom']), ('fallback', 'stale_cache'))

    def test_the_snapshot_fallback_wins_over_an_older_live_read(self):
        row, = self.rows(fallbacks={'BAA10Y': '2026-10-19'},
                         reads={'BAA10Y': {'served': 'live', 'last': '2026-11-05', 'fetched_at': 0.0}})
        self.assertEqual(row['status'], 'fallback')

    def test_the_weekly_dollar_index_is_ok_ten_calendar_days_after_its_last_friday(self):
        # #2202: H.10 posts Monday with observations through the prior Friday, so just before the release DTWEXBGS is
        # 10 calendar days (6 business days) old on a healthy feed.
        row, = self.rows(reads={'DTWEXBGS': {'served': 'cache', 'last': '2026-10-30', 'fetched_at': self.NOW.timestamp()}})
        self.assertEqual((row['status'], row['ageDays'], row['ageBusinessDays'], row['error']), ('ok', 10, 6, None))

    def test_a_daily_series_four_business_days_old_is_stale_and_names_its_bound(self):
        row, = self.rows(reads={'BAA10Y': {'served': 'live', 'last': '2026-11-03', 'fetched_at': self.NOW.timestamp()}})
        self.assertEqual((row['status'], row['ageBusinessDays']), ('stale', 4))
        self.assertIn('over 3', row['error'])

    def test_the_cadence_names_the_cache_the_desk_uses(self):
        from lab.data import loaders as data
        row, = self.rows(reads={'BAA10Y': {'served': 'live', 'last': '2026-11-05', 'fetched_at': self.NOW.timestamp()}})
        self.assertIn(f'{data.MAX_AGE_HOURS} h cache', row['cadence'])
        self.assertNotIn('6 h cache', row['cadence'])


class ProcessFieldTests(unittest.TestCase):
    """System page wiring (#2261): ``/api/system.resources.process`` carries the deployment mode, the answering process
    and the split supervisor's restart record; ``/healthz.process`` the mode only."""

    def test_resources_and_healthz_name_the_mode_in_each_deployment(self):
        for env, mode, answering in (({}, 'single', 'single'), ({'DESK_PROCESS': 'web'}, 'web', 'web'),
                                     ({'DESK_PROCESS': 'web', 'DESK_SUPERVISED': '1'}, 'split', 'web')):
            with tempfile.TemporaryDirectory() as d,                     patch.dict(os.environ, {'DESK_PROCESS': '', 'DESK_SUPERVISED': '', 'DESK_SNAPSHOT_DIR': d, **env}):
                if mode == 'split':
                    Path(d, '_supervisor.json').write_text(json.dumps(
                        {'restarts': 2, 'last_exit_code': -9, 'last_restart_at': '2026-11-11T10:00:00+00:00',
                         'started_at': '2026-11-10T00:00:00+00:00'}))
                process, health = service.resources()['process'], service.health()
            self.assertEqual((process['mode'], process['answering'], health['process']), (mode, answering, mode))
            self.assertTrue(process['as_of'])
            self.assertEqual((process['restarts'], process['last_exit_code']), (2, -9) if mode == 'split' else (None, None))
            self.assertNotIn('restarts', json.dumps(health))  # public route: the mode only


class SystemCacheTests(unittest.TestCase):
    """#2185: while the service serves, the full /api/system body is built at most once per SYSTEM_CACHE_S; outside
    it (importers, tests) every call builds."""

    def test_two_requests_within_the_window_build_once(self):
        clock = [100.0]
        built = []
        with patch.object(service, 'system', lambda: built.append(1) or {'at': len(built)}), \
                patch.dict(service._SYSTEM_CACHE, {'on': True, 'body': None, 'built': float('-inf')}):
            first = service.system_body(clock=lambda: clock[0])
            clock[0] += service.SYSTEM_CACHE_S - 1
            self.assertIs(service.system_body(clock=lambda: clock[0]), first)
            clock[0] += 2
            self.assertEqual(service.system_body(clock=lambda: clock[0]), {'at': 2})
        self.assertEqual(len(built), 2)
        with patch.object(service, 'system', lambda: built.append(1) or {}):
            service.system_body()
            service.system_body()
        self.assertEqual(len(built), 4)  # not serving: no cache


class V2PayloadTests(unittest.TestCase):
    """The v2 trader room's desk fields (docs/product/ui-spec.md "New payload fields"): accounts per venue, book.exposure,
    alphas[], /api/equity?venue= and the leaderboard's venues/family/stage, served from the jobs (no venue call)."""
    setUp, tearDown, status = ServiceTests.setUp, ServiceTests.tearDown, ServiceTests.status
    ENV = {'KALSHI_HEDGE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_VENUE': 'okx'}
    OKX = {'venue': 'okx_demo', 'env': 'demo', 'at': '2026-09-26T11:59:00+00:00', 'equity': 5000.14, 'total_equity': 103861.8,
           'positions': [{'venue': 'okx_demo', 'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'LONG', 'contracts': 0.35, 'coins': 0.0035,
                          'entry_price': 83919.9, 'mark': 84000.0, 'notional': 294.0, 'pnl': 0.16}]}
    HEDGE = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {}, 'mirror': {'BTC-USD': 0.0035}, 'spots': {'BTC-USD': 84000.0}, 'account': OKX,
             'trades': []}
    VENUES = {'at': '2026-09-26T12:00:00+00:00', 'bases': {'okx': {'at': '2026-09-25T23:58:00+00:00', 'value': 4990.0}},
              'accounts': {'binance_testnet': {'env': 'testnet', 'at': '2026-09-26T12:00:00+00:00', 'equity': None, 'open_pl': None, 'baseline_pl': 8.24,
                                               'error': None, 'keys': True,
                                               'positions': [{'symbol': 'ETH/USDT', 'coin': 'ETH', 'kind': 'spot', 'side': 'long', 'qty': 0.05,
                                                              'avg': None, 'mark': 2690.0, 'value': 134.5, 'pnl': None}]},
                           'bybit_demo': {'env': 'demo', 'at': None, 'equity': None, 'day_pl': None, 'open_pl': None, 'baseline_pl': None,
                                          'error': 'no keys', 'keys': False, 'positions': []}}}
    ACCOUNT = {'account': {'status': 'current', 'equity': 100000.0}, 'sleeves': {
        'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 5000.0}, 'weights': {'BTC/USD': 0.5}, 'capital': 10000.0,
                         'nav': 0.99, 'peak': 1.0, 'updated': '2026-10-08T00:10:24+00:00',
                         'marks': {'BTC/USD': 84000.0, 'ETH/USD': 2500.0}}},
        'positions': [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'market_value': 5000.0, 'unrealized_pl': 50.0, 'unrealized_intraday_pl': -5.0,
                       'current_price': 84000.0, 'owners': ['crypto-trend']}]}

    def history_dir(self):
        from lab.desk import book
        return patch.object(book, 'HISTORY_DIR', Path(self.dir.name) / 'venue_equity')

    def test_desk_carries_accounts_per_venue_book_exposure_and_alphas(self):
        from lab.desk import alphas
        now = datetime.now(timezone.utc)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        read_at = max(now - timedelta(seconds=30), midnight).isoformat(timespec='seconds')  # a read from today, whatever the clock
        hedge = {**self.HEDGE, 'account': {**self.OKX, 'at': read_at}}
        venues = {**self.VENUES, 'bases': {'okx': {'at': (midnight - timedelta(minutes=2)).isoformat(), 'value': 4990.0}}}
        with patch.dict(os.environ, self.ENV), self.history_dir(), \
                patch.dict(service.JOBS['hedge'], value=hedge, at=read_at, error=None), \
                patch.dict(service.JOBS['venue_accounts'], value=venues, at=read_at, error=None), \
                patch.dict(service.JOBS['kalshi'], value={'at': read_at, 'positions': []}, at=read_at, error=None), \
                patch.dict(service.JOBS['account'], value=self.ACCOUNT), \
                patch.object(alphas, 'sleeve_specs', return_value={'crypto-trend': {'tier': 'incubation', 'allocation': 0.1}}):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        acc = desk['accounts']
        okx = acc['okx_demo']
        self.assertEqual((okx['env'], okx['equity'], okx['day_pl'], okx['open_pl'], okx['keys'], okx['error']), ('demo', 5000.14, 10.14, 0.16, True, None))
        self.assertEqual(okx['positions'], [{'symbol': 'BTC-USDT-SWAP', 'side': 'long', 'qty': 0.0035, 'avg': 83919.9, 'mark': 84000.0, 'value': 294.0,
                                             'pnl': 0.16, 'alpha': 'crypto-trend', 'owners': ['crypto-trend']}])
        # the Binance testnet has no order path: reference-only, its balance change since the baseline is seed drift
        b = acc['binance_testnet']
        self.assertEqual((b['status'], b['equity'], b['baseline_pl'], b['day_pl'], b['positions']), ('reference_only', None, None, None, []))
        self.assertEqual((b['seed_drift']['usd'], b['seed_drift']['coins']), (8.24, 1))
        self.assertEqual((acc['bybit_demo']['keys'], acc['bybit_demo']['error'], acc['bybit_demo']['equity']), (False, 'no keys', None))
        self.assertEqual(acc['perps']['equity'], 5000.14)  # the existing hedge-account field is unchanged
        rows = {e['underlying']: e for e in desk['book']['exposure']}
        self.assertEqual(rows['BTC']['net_usd'], 5294.0)
        self.assertEqual(rows['BTC']['legs'], [{'venue': 'alpaca', 'alpha': 'crypto-trend', 'instrument': 'spot', 'usd': 5000.0, 'symbol': 'BTCUSD'},
                                               {'venue': 'okx', 'alpha': 'crypto-trend', 'instrument': 'perp', 'usd': 294.0, 'symbol': 'BTC-USDT-SWAP'}])
        self.assertNotIn('ETH', rows)  # the testnet's balance change is no leg
        # rank 11 (round 2): the OKX demo perp is demo money, never in the paper figure; crypto rolls up into one class
        self.assertEqual((rows['BTC']['asset_class'], rows['BTC']['paper_usd'], rows['BTC']['demo_usd']), ('Crypto', 5000.0, 294.0))
        self.assertEqual(desk['book']['classes'], [{'asset_class': 'Crypto', 'paper_usd': 5000.0, 'demo_usd': 294.0, 'gross_usd': 5000.0, 'lines_n': 1,
                                                    'children': [{'underlying': 'BTC', 'paper_usd': 5000.0, 'demo_usd': 294.0, 'lines_n': 1,
                                                                  'underlyings': ['BTC']}]}])
        self.assertEqual((desk['book']['missing'], desk['book']['pending'], desk['book']['demo_usd']), ([], [], 294.0))
        ct = {a['id']: a for a in desk['alphas']}['crypto-trend']
        # critic round 3, rank 10: the sleeve's money is the paper account's; its OKX demo perp is apart, never summed in
        self.assertEqual((ct['state'], ct['exposure_usd'], ct['positions_n'], ct['open_pl'], ct['today_pl']), ('INCUBATE', 5000.0, 2, 50.0, -5.0))
        self.assertEqual((ct['demo_usd'], ct['demo_open_pl']), (294.0, 0.16))
        self.assertEqual({k: ct['risk'][k] for k in ('drawdown', 'kill', 'kill_basis', 'used')}, {'drawdown': -0.01, 'kill': -0.25, 'kill_basis': 'rule', 'used': 0.04})
        # rank 12: the drawdown now, estimated from the paper day P&L (0.99 x (1 - 5/10000) against the 1.0 peak)
        self.assertEqual({k: ct['risk']['live'][k] for k in ('drawdown_est', 'used_est')}, {'drawdown_est': -0.010495, 'used_est': 0.042})

    def test_a_cold_desk_has_the_keys_empty_and_reads_no_venue(self):
        netguard.reset()
        cold = {name: dict(job, value=None, at=None, error=None) for name, job in service.JOBS.items()}
        with patch.dict(os.environ, self.ENV), self.history_dir(), patch.dict(service.JOBS, cold), patch.object(service, 'DEV', False):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual({k: desk['accounts'][k] for k in ('okx_demo', 'binance_testnet', 'bybit_demo')},
                         {'okx_demo': None, 'binance_testnet': None, 'bybit_demo': None})
        # no demo venue read yet: the demo total is unknown, never a known $0.00, and book.pending names them
        self.assertEqual(desk['book'], {'exposure': [], 'classes': [], 'demo_usd': None, 'missing': [], 'pending': ['bybit', 'okx', 'kalshi'],
                                        'risk': None})  # no risk job value: null, never computed here
        self.assertIsInstance(desk['alphas'], list)
        self.assertEqual(netguard.attempts(), [])

    def test_the_desk_passes_the_traders_stop_state_to_the_alphas(self):
        from lab.desk import alphas
        stops = {'crypto-trend': {'BTC/USD': {'stop': 80000.0, 'blocked': True}}}  # live.status 'stops' (live.stop_levels)
        with patch.dict(os.environ, self.ENV), self.history_dir(), patch.dict(service.JOBS['account'], value={**self.ACCOUNT, 'stops': stops}), \
                patch.object(alphas, 'build', wraps=alphas.build) as build:
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual(build.call_args.kwargs['stops'], stops)  # leanings[].stopped reads a coin still blocked from an earlier stop
        # critique round 4: the ledger's fills since the NAV point (none here) and the journal with its marks
        self.assertEqual((build.call_args.kwargs['fills'], build.call_args.kwargs['journal']), ([], self.ACCOUNT['sleeves']))
        self.assertIsInstance(desk['alphas'], list)

    def test_the_live_estimate_counts_the_sleeves_own_fills_since_its_nav_point(self):
        """Critique round 4, ranks 2 and 23: a minute stop sold a leg after the NAV point; the desk reads that fill from
        the ledger (its split record names the sleeve) and prices it against the journal's mark. Review of #747,
        finding 1: until the ledger has the fill, the trader's own booking of the stop (the journal's realized_pnl)
        stands in, labelled, never the open legs alone."""
        from lab.accounting import fill_nav, ledger
        from lab.desk import alphas
        cid, at = 'lab-stop-202610081521-crypto-trend-ETHUSD', '2026-10-08T15:21:24.893992Z'
        # the trader dropped ETH from the journal's notional when the stop fired, and booked its move from the mark
        stopped = {**self.ACCOUNT, 'sleeves': {'crypto-trend': {**self.ACCOUNT['sleeves']['crypto-trend'], 'realized_pnl': -190.0,
                                                                'weights': {'BTC/USD': 0.5, 'ETH/USD': 0.5}}}}

        def served():
            with patch.dict(os.environ, self.ENV), self.history_dir(), patch.dict(service.JOBS['account'], value=stopped), \
                    patch.object(alphas, 'sleeve_specs', return_value={'crypto-trend': {'tier': 'incubation', 'allocation': 0.1}}):
                code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
            self.assertEqual(code, 200)
            return {a['id']: a for a in desk['alphas']}['crypto-trend']['risk']['live']

        ledger._db().close()  # the ledger read, the stop's fill not synced yet (it syncs every 5 minutes)
        live = served()
        self.assertEqual((live['realized_since_usd'], live['basis']), (-190.0, alphas.LIVE_BASIS_BOOKED))
        self.assertEqual(live['drawdown_est'], round(0.99 * (1 + (-5.0 - 190.0) / 10000.0) - 1, 6))
        journal = {}
        fill_nav.record_split(journal, {'client_order_id': cid, 'symbol': 'ETH/USD', 'side': 'sell', 'type': 'market',
                                        'time_in_force': 'gtc', 'qty': '2'}, 'crypto', '2026-10-08T15:21:00+00:00', {'crypto-trend': 1.0},
                              result={'id': 'o-stop', 'status': 'accepted'}, capture={'path': 'intraday_stop'})
        fill_nav.flush_splits(journal, ledger.DB.parent)
        con = ledger._db()
        con.execute(ledger.INSERT_FILL, ('s1', 'alpaca', 'ETH/USD', 'sell', 2.0, 2400.0, 12.0, at, 'o-stop', 'strategy', ledger.STRATEGY))
        con.commit()
        self.assertIsNone(served())  # synced, its order not looked up yet: whose it is cannot be told
        ledger._remember_order(con, 'o-stop', {'client_order_id': cid, 'submitted_at': at})  # the sync's order lookup
        con.commit()
        self.assertEqual(served()['realized_since_usd'], -190.0)  # a stop of a coin the journal stopped: still the booking
        ledger.attribute(con)
        con.commit()
        con.close()
        live = served()
        self.assertEqual(live['realized_since_usd'], -212.0)  # 2 ETH sold at 2,400 against the 2,500 mark, less the $12 fee
        self.assertEqual(live['basis'], alphas.LIVE_BASIS)
        self.assertEqual(live['drawdown_est'], round(0.99 * (1 + (-5.0 - 212.0) / 10000.0) - 1, 6))  # with the -$5 open BTC leg
        self.assertEqual(live['pp_left'], round(live['drawdown_est'] + 0.25, 6))

    def test_a_failure_in_the_v2_views_never_fails_the_desk(self):
        from lab.desk import alphas, book
        with patch.object(alphas, 'build', side_effect=RuntimeError('boom')), patch.object(book, 'account_views', side_effect=KeyError('x')):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertIsNone(desk['alphas'])
        self.assertIsNone(desk['accounts']['okx_demo'])

    def test_the_cost_table_rows_carry_their_sleeve_state(self):
        from lab.accounting import costs
        from lab.desk import alphas, sleeves
        report = {'strategies': [{'strategy': 'tokenized-gap', 'venues': ['alpaca']}, {'strategy': 'probe', 'venues': ['alpaca']},
                                 {'strategy': 'old-sleeve', 'venues': ['alpaca']}]}
        listing = {'rows': [{'name': 'tokenized-gap', 'kind': 'owner', 'state': 'paused'}]}
        with patch.object(costs, 'build', return_value=report), patch.object(sleeves, 'cached', return_value=listing), \
                patch.dict(alphas._CACHE, clear=True):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual([(r['strategy'], r['state'], r['kind']) for r in desk['costs']['strategies']],
                         [('tokenized-gap', 'paused', 'owner'), ('probe', 'non_sleeve', 'non_sleeve'),
                          ('old-sleeve', 'unknown', 'strategy')])
        self.assertNotIn('state', report['strategies'][0])  # the cached report is never written to

    def test_equity_by_venue(self):
        from lab.desk import book
        now = datetime.now(timezone.utc)
        auth = {'Authorization': AUTH}
        with patch.dict(os.environ, self.ENV), self.history_dir(), patch.object(book, 'HISTORY_STEP', 0):  # any time of day
            book.record_history('kalshi', now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(minutes=1), 900.0, now)
            book.record_history('kalshi', now, 861.93, now)
            code, body = self.status('/api/equity?venue=kalshi&period=1D', headers=auth)
            self.assertEqual(code, 200)
            self.assertEqual((body['venue'], body['series'], body['period'], body['base_value'], body['day_change'], len(body['points'])),
                             ('kalshi', 'equity', '1D', 900.0, -38.07, 2))  # cash + positions since 2026-09-26
            self.assertEqual(self.status('/api/equity?venue=okx', headers=auth)[1]['points'], [])  # nothing recorded yet
            self.assertEqual(self.status('/api/equity?venue=ftx', headers=auth), (400, None))
            self.assertEqual(service.market_response('/api/equity', 'venue=ftx')[1]['error'], 'bad_venue')
            self.assertEqual(service.market_response('/api/equity', 'venue=okx&period=5Y')[1]['error'], 'bad_period')
            self.assertEqual(service.market_response('/api/equity', 'venue=okx&period=1M')[0], 200)  # the daily bars (#2982)
            self.assertEqual(service.market_response('/api/equity', 'venue=total&period=1D')[1]['error'], 'bad_period')  # daily only
            with patch.object(service.marketdata, 'equity', side_effect=RuntimeError('down')):
                code, total = service.market_response('/api/equity', 'venue=total&period=ALL')
            self.assertEqual(code, 200)
            self.assertEqual((total['venue'], total['points']), ('total', []))
            self.assertIn({'venue': 'alpaca', 'reason': 'the read failed'}, total['excluded'])  # never counted as zero
            self.assertEqual(self.status('/api/equity?venue=okx', headers={})[0], 401)  # behind the same login
            with patch.object(service.marketdata, 'equity', return_value={'period': '1W', 'points': [], 'base_value': 1.0}) as alpaca:
                self.assertEqual(service.market_response('/api/equity', 'venue=alpaca&period=1W')[1]['period'], '1W')  # Alpaca stays the default
                self.assertEqual(service.market_response('/api/equity', 'period=1W')[1]['period'], '1W')
            self.assertEqual(alpaca.call_count, 2)

    def test_equity_by_venue_reads_no_venue(self):
        """QA (#61): /api/equity?venue= answers from the recorded history only, never from a venue."""
        netguard.reset()
        with patch.dict(os.environ, self.ENV), self.history_dir():
            for venue in ('okx', 'kalshi', 'binance', 'bybit'):
                for period in ('1D', '1W'):
                    code, body = self.status(f'/api/equity?venue={venue}&period={period}', headers={'Authorization': AUTH})
                    self.assertEqual(code, 200, venue)
                    self.assertEqual((body['venue'], body['points'], body['base_value'], body['day_change']), (venue, [], None, None))
        self.assertEqual(netguard.attempts(), [])

    def test_research_leaderboard_carries_venues_family_and_stage(self):
        from lab.desk import alphas
        with patch.object(alphas, 'sleeve_specs', return_value={'etf-sma-trend': {'tier': 'promoted', 'allocation': 0.6}}), \
                patch.object(alphas, 'killed_sleeves', return_value={}):
            code, research = self.status('/api/research', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        by = {e['experiment']: e for e in research['leaderboard']['experiments']}
        self.assertTrue(by)
        for e in by.values():
            self.assertTrue({'venues', 'family', 'stage'} <= set(e), e['experiment'])
        self.assertEqual((by['etf-sma-trend']['stage'], by['etf-sma-trend']['family'], by['etf-sma-trend']['venues']), ('live', 'trend', ['alpaca']))
        self.assertEqual(by['kalshi-crypto-vol-fair']['venues'], ['kalshi'])

    def test_a_malformed_leaderboard_never_fails_the_research_page(self):
        from lab.desk import alphas
        board = {'experiments': [{'experiment': 'etf-sma-trend', 'verdict': 'NOT_RUN', 'trials': '3'}]}
        with patch.object(service, 'read', side_effect=lambda path, fallback=None: board if path.name == 'leaderboard.json' else fallback), \
                patch.object(alphas, 'sleeve_specs', return_value={}), patch.object(alphas, 'killed_sleeves', return_value={}):
            code, research = self.status('/api/research', headers={'Authorization': AUTH})
            self.assertEqual((code, research['leaderboard']['experiments'][0]['stage']), (200, 'develop'))
            with patch.object(alphas, 'annotate_leaderboard', side_effect=TypeError("'>' not supported between 'str' and 'int'")):
                code, research = self.status('/api/research', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)  # served without the v2 fields, as before
        self.assertEqual(research['leaderboard']['experiments'][0]['experiment'], 'etf-sma-trend')
        self.assertNotIn('stage', research['leaderboard']['experiments'][0])

    def test_the_venue_accounts_job_is_a_listed_source(self):
        with patch.dict(service.JOBS['venue_accounts'], at=None, error='OSError: disk full'):
            row = next(r for r in service.sources() if r['name'].startswith('Venue accounts'))
        self.assertEqual((row['status'], row['error'], row['cadence']), ('error', 'OSError: disk full', 'every 1 min'))

    def test_the_venue_accounts_job_reads_from_the_hedge_and_kalshi_jobs(self):
        from lab.desk import book
        seen = {}
        with patch.object(book, 'job', side_effect=lambda prev, hedge, kalshi: seen.update(prev=prev, hedge=hedge, kalshi=kalshi) or {'accounts': {}}), \
                patch.dict(service.JOBS['venue_accounts'], value={'accounts': {'x': 1}}):
            service.run_job('venue_accounts', service.JOB_FNS['venue_accounts'])
        self.assertEqual((seen['prev'], seen['hedge'], seen['kalshi']), ({'accounts': {'x': 1}}, service.JOBS['hedge'], service.JOBS['kalshi']))
        self.assertEqual(service.CADENCE['venue_accounts'], 60)


class ForecastFeedTests(unittest.TestCase):
    """#432: runtime feed evidence stays behind the existing API login; all state is synthetic."""
    tearDown, status = ServiceTests.tearDown, ServiceTests.status

    def setUp(self):
        ServiceTests.setUp(self)
        from lab.predmarkets import forecast_feed
        from lab.scanners import engine as scanners
        from tests.predmarkets.test_forecast_feed import NOW, pair
        self.feed, self.now = forecast_feed, NOW
        self.baked = Path(self.dir.name) / 'baked' / 'forecasts.json'
        self.baked.parent.mkdir()
        forecasts, report = pair(NOW - timedelta(hours=5))
        self.baked.write_bytes(forecasts)
        (self.baked.parent / 'last_review.json').write_bytes(report)
        extra = [patch.object(forecast_feed, 'STATE', Path(self.dir.name) / 'feed'),
                 patch.object(forecast_feed, '_now', return_value=NOW),
                 patch.object(scanners, 'FORECASTS', self.baked), patch.object(service, 'DEV', False),
                 patch.dict(os.environ, {'STAGING': '0', 'FORECAST_FEED_TOKEN': 'ghp_feed_fixture_only'})]
        for p in extra:
            p.start()
        self.patches.extend(extra)

    def test_existing_routine_uses_runtime_review_and_no_valid_copy_is_null(self):
        from tests.predmarkets.test_forecast_feed import FakeMain, pair, iso
        self.feed.refresh(self.now, fetch=FakeMain('b' * 40, pair(self.now - timedelta(minutes=10))))
        code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual(desk['routine']['at'], iso(self.now - timedelta(minutes=10)))
        self.baked.write_text('invalid')
        (self.feed.STATE / 'copy.json').write_text('invalid')
        self.assertIsNone(self.status('/api/desk', headers={'Authorization': AUTH})[1]['routine'])

    def test_desk_rows_and_review_share_one_copy_when_a_refresh_lands_between_them(self):
        from lab.scanners import engine as scanners
        from tests.predmarkets.test_forecast_feed import FakeMain, pair, iso, row
        first_at, next_at = self.now - timedelta(minutes=10), self.now - timedelta(minutes=5)
        self.feed.refresh(self.now, fetch=FakeMain('b' * 40, pair(first_at, [row(p=0.6)])))
        next_main = FakeMain('c' * 40, pair(next_at, [row(p=0.7)]))
        forecast_view = scanners.forecast_view

        def publish_after_rows(*args, **kwargs):
            rows = forecast_view(*args, **kwargs)
            self.feed.refresh(self.now, fetch=next_main)
            return rows

        with patch.object(scanners, 'forecast_view', side_effect=publish_after_rows):
            code, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual((desk['forecasts'][0]['probability'], desk['routine']['at']), (0.6, iso(first_at)))
        code, next_desk = self.status('/api/desk', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        self.assertEqual((next_desk['forecasts'][0]['probability'], next_desk['routine']['at']), (0.7, iso(next_at)))

    def test_research_provenance_requires_auth_and_health_does_not_disclose_it(self):
        from tests.predmarkets.test_forecast_feed import FakeMain, pair
        self.feed.refresh(self.now, fetch=FakeMain('b' * 40, pair(self.now - timedelta(minutes=10))))
        analyst = 'a' * 32
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': analyst, 'DESK_READ_TOKEN': 'r' * 32}), \
                patch.object(self.feed, 'provenance', wraps=self.feed.provenance) as provenance:
            for headers in ({}, {'Authorization': 'Bearer wrong'}, {'Authorization': 'Bearer ' + 'r' * 32}):
                self.assertEqual(self.status('/api/research', headers=headers)[0], 401)
            provenance.assert_not_called()
            for authorization in (AUTH, 'Bearer ' + analyst):
                code, body = self.status('/api/research', headers={'Authorization': authorization})
                self.assertEqual(code, 200)
                self.assertEqual((body['forecast_feed']['source'], body['forecast_feed']['commit']), ('runtime', 'b' * 40))
            self.assertEqual(provenance.call_count, 2)
            provenance.assert_called_with(public=True)
            code, health = self.status('/healthz')
            self.assertEqual(code, 200)
            self.assertNotIn('forecast_feed', health)
            self.assertEqual(provenance.call_count, 2)

    def test_http_provenance_never_includes_raw_errors_or_nested_extra_keys(self):
        from tests.predmarkets.test_forecast_feed import iso
        self.feed._write('feed.json', {'last_error': 'PRIVATE_RESPONSE_BODY ghp_feed_fixture_only',
                                     'last_http_status': 401, 'auth_failed': True,
                                     'rejected': {'commit': 'c' * 40, 'at': iso(self.now), 'retry': False,
                                                  'problems': ['PRIVATE_RESPONSE_BODY'], 'token': 'ghp_feed_fixture_only'}})
        code, body = self.status('/api/research', headers={'Authorization': AUTH})
        self.assertEqual(code, 200)
        view = body['forecast_feed']
        self.assertEqual((view['source'], view['feed']['last_error']), ('baked', 'authentication_failed'))
        self.assertNotIn('PRIVATE_RESPONSE_BODY', json.dumps(view))
        self.assertNotIn('ghp_feed_fixture_only', json.dumps(view))
        self.assertEqual(set(view['feed']['rejected']), {'commit', 'at', 'retry'})


class ResearchEvidenceTests(unittest.TestCase):
    """#230 (ASTRA-RESEARCH-18): ``leaderboard.experiments[].evidence`` is projected from the saved results file only."""
    FULL = {'experiment': 'x-trend', 'dev': ['2006-06-01', '2017-12-31'], 'holdout_window': ['2018-01-01', None],
            'cost_bps': 3, 'stress_cost_bps': 8, 'developed_at': '2026-09-26T19:48:57+00:00', 'dev_stats': {'days': 2917},
            'holdout': {'at': '2026-09-25T07:18:52+00:00', 'looks': 1, 'data_version': 2, 'evaluated_at_commit': 'abc1234',
                        'evaluation_provenance': 'pinned',
                        'base': {'days': 2194, 'cost_drag_per_year': 0.00054, 'turnover_per_year': 1.8},
                        'stress': {'days': 2194, 'cost_drag_per_year': 0.00144, 'turnover_per_year': 1.8}},
            'previous_holdouts': [{'at': '2026-09-24T00:00:00+00:00', 'looks': 1}]}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.results = Path(self.dir.name)
        service._EVIDENCE_CACHE.clear()

    def tearDown(self):
        try:
            self.dir.cleanup()
        except OSError:
            pass
        service._EVIDENCE_CACHE.clear()

    def evidence(self, doc, row=None):
        (self.results / 'x-trend.json').write_text(json.dumps(doc))
        return service.research_evidence(row or {'experiment': 'x-trend'}, self.results)

    def test_a_full_result_is_ok_with_its_saved_numbers(self):
        ev = self.evidence(self.FULL)
        self.assertEqual((ev['status'], ev['missing']), ('ok', []))
        self.assertNotIn('reason', ev)
        self.assertEqual(ev['sample'], {'unit': 'daily return observations', 'dev': {'window': ['2006-06-01', '2017-12-31'], 'days': 2917},
                                        'holdout': {'window': ['2018-01-01', None], 'days': 2194}})
        self.assertEqual(ev['costs'], {'unit': 'bp per side', 'basis': 'saved development assumption', 'holdout_verified': False,
                                       'base': 3, 'stress': 8,
                                       'holdout_cost_drag_per_year': {'basis': 'realized in the saved holdout', 'unit': 'fraction per year',
                                                                      'base': 0.00054, 'stress': 0.00144},
                                       'turnover_per_year': 1.8})
        self.assertEqual(ev['provenance'], {'data_version': 2, 'holdout_at': '2026-09-25T07:18:52+00:00', 'looks': 1,
                                            'developed_at': '2026-09-26T19:48:57+00:00', 'evaluation_revision': 'abc1234',
                                            'previous_holdouts': 1})

    def test_costs_rewritten_by_a_later_develop_are_never_called_holdout_costs(self):
        # ASTRA-RESEARCH-19: develop() overwrote cost_bps/stress_cost_bps with the same selected config; the old
        # holdout (which records no costs of its own) stays, so the served costs are the saved development assumption
        ev = self.evidence(self.FULL | {'cost_bps': 5, 'stress_cost_bps': 12})
        self.assertEqual((ev['costs']['basis'], ev['costs']['holdout_verified'], ev['costs']['base'], ev['costs']['stress']),
                         ('saved development assumption', False, 5, 12))
        self.assertEqual(ev['costs']['holdout_cost_drag_per_year']['stress'], 0.00144)  # realized, labelled apart

    def test_costs_the_holdout_block_records_are_served_as_verified(self):
        for h in ({'cost_bps': 3, 'stress_cost_bps': 8}, {'config': {'window': 150, 'cost_bps': 3, 'stress_cost_bps': 8}}):
            ev = self.evidence(self.FULL | {'cost_bps': 5, 'stress_cost_bps': 12, 'holdout': self.FULL['holdout'] | h})
            self.assertEqual((ev['costs']['basis'], ev['costs']['holdout_verified'], ev['costs']['base'], ev['costs']['stress']),
                             ('holdout record', True, 3, 8), h)
        legs = {'base': self.FULL['holdout']['base'] | {'cost_bps': 3}, 'stress': self.FULL['holdout']['stress'] | {'cost_bps': 8}}
        ev = self.evidence(self.FULL | {'cost_bps': 5, 'holdout': self.FULL['holdout'] | legs})
        self.assertEqual((ev['costs']['holdout_verified'], ev['costs']['base'], ev['costs']['stress']), (True, 3, 8))
        half = self.evidence(self.FULL | {'holdout': self.FULL['holdout'] | {'cost_bps': 3}})  # only one cost pinned
        self.assertFalse(half['costs']['holdout_verified'])

    def test_non_finite_or_negative_numbers_are_missing_never_served(self):
        h = self.FULL['holdout']
        doc = self.FULL | {'cost_bps': float('nan'), 'stress_cost_bps': -1,
                           'holdout': h | {'stress': h['stress'] | {'cost_drag_per_year': float('inf'), 'turnover_per_year': float('-inf')}}}
        ev = self.evidence(doc)
        self.assertEqual(ev['status'], 'partial')
        self.assertEqual(ev['missing'], ['costs.base', 'costs.stress', 'costs.holdout_cost_drag_per_year.stress', 'costs.turnover_per_year'])
        json.dumps(ev, allow_nan=False)  # strict JSON: no NaN/Infinity reaches the page
        (self.results / 'x-trend.json').write_text('{"experiment": "x-trend", "cost_bps": NaN, "stress_cost_bps": Infinity}')
        service._EVIDENCE_CACHE.clear()
        raw = service.research_evidence({'experiment': 'x-trend'}, self.results)
        self.assertEqual((raw['status'], raw['costs']['base'], raw['costs']['stress']), ('unavailable', None, None))

    def test_a_holdout_without_evaluated_at_commit_is_partial_with_a_null_revision(self):
        h = {k: v for k, v in self.FULL['holdout'].items() if k != 'evaluated_at_commit'} | {'evaluation_provenance': 'dirty'}
        doc = {k: v for k, v in self.FULL.items() if k != 'previous_holdouts'} | {'holdout': h}
        ev = self.evidence(doc)
        self.assertEqual((ev['status'], ev['missing']), ('partial', ['provenance.evaluation_revision']))
        # registry.holdout writes previous_holdouts only on a re-run: a saved holdout without it has none
        self.assertEqual((ev['provenance']['evaluation_revision'], ev['provenance']['previous_holdouts']), (None, 0))

    def test_a_legacy_result_without_data_version_is_partial_never_inferred(self):
        doc = self.FULL | {'holdout': {k: v for k, v in self.FULL['holdout'].items() if k != 'data_version'}}
        ev = self.evidence(doc)
        self.assertEqual((ev['status'], ev['missing'], ev['provenance']['data_version']), ('partial', ['provenance.data_version'], None))

    def test_a_result_without_a_holdout_is_partial_and_names_every_holdout_field(self):
        doc = {k: v for k, v in self.FULL.items() if k not in ('holdout', 'previous_holdouts')}
        ev = self.evidence(doc)
        self.assertEqual((ev['status'], ev['reason']), ('partial', 'no_holdout'))
        self.assertEqual(ev['missing'], ['sample.holdout.days', 'costs.holdout_cost_drag_per_year.base',
                                         'costs.holdout_cost_drag_per_year.stress', 'costs.turnover_per_year',
                                         'provenance.data_version', 'provenance.holdout_at', 'provenance.looks',
                                         'provenance.evaluation_revision', 'provenance.previous_holdouts'])
        self.assertEqual((ev['sample']['dev']['days'], ev['costs']['stress']), (2917, 8))

    def test_a_result_with_no_evidence_fields_is_unavailable(self):
        ev = self.evidence({'experiment': 'x-trend', 'verdict': 'NOT_RUN'})
        self.assertEqual((ev['status'], ev['reason'], ev['missing']), ('unavailable', 'result_has_no_evidence_fields', list(service.EVIDENCE_REQUIRED)))

    def test_study_rows_and_missing_or_unreadable_files_are_unavailable(self):
        ev = self.evidence(self.FULL, row={'experiment': 'x-trend', 'kind': 'kalshi_study', 'study': 'x-trend'})
        self.assertEqual((ev['status'], ev['reason'], ev['sample'], ev['costs'], ev['provenance']), ('unavailable', 'study_row', None, None, None))
        self.assertEqual(service.research_evidence({'experiment': 'nope'}, self.results)['reason'], 'result_missing')
        self.assertEqual(service.research_evidence({'experiment': '../x-trend'}, self.results)['reason'], 'result_missing')
        (self.results / 'x-trend.json').write_text('{not json')
        self.assertEqual(service.research_evidence({'experiment': 'x-trend'}, self.results)['reason'], 'result_unreadable')

    def test_a_result_is_parsed_once_per_mtime(self):
        self.evidence(self.FULL)
        with patch.object(service, 'read', side_effect=AssertionError('re-read an unchanged file')):
            again = service.research_evidence({'experiment': 'x-trend'}, self.results)
        self.assertEqual(again['status'], 'ok')
        again['costs']['base'] = 99  # a served copy, never the cached value
        doc = self.FULL | {'holdout': {k: v for k, v in self.FULL['holdout'].items() if k != 'data_version'}}
        path = self.results / 'x-trend.json'
        path.write_text(json.dumps(doc))
        os.utime(path, ns=(path.stat().st_mtime_ns + 10**9,) * 2)
        ev = service.research_evidence({'experiment': 'x-trend'}, self.results)
        self.assertEqual((ev['status'], ev['costs']['base']), ('partial', 3))

    def test_research_serves_evidence_on_every_row_offline(self):
        netguard.reset()
        with patch('lab.desk.alphas.sleeve_specs', return_value={}), patch('lab.desk.alphas.killed_sleeves', return_value={}):
            by = {e['experiment']: e for e in service.research_view()['leaderboard']['experiments']}
        self.assertTrue(all('evidence' in e for e in by.values()))
        self.assertEqual(by['spy-putwrite-vrp']['evidence']['status'], 'ok')  # the pinned holdout (#165)
        sma = by['etf-sma-trend']['evidence']  # evaluated before #165 recorded the revision
        self.assertEqual((sma['status'], sma['missing'], sma['sample']['holdout']['days']), ('partial', ['provenance.evaluation_revision'], 2194))
        self.assertEqual((sma['sample']['unit'], sma['costs']['basis'], sma['costs']['holdout_verified']),
                         ('daily return observations', 'saved development assumption', False))
        self.assertEqual((by['kalshi-crypto-vol-fair']['evidence']['status'], by['kalshi-crypto-vol-fair']['evidence']['reason']),
                         ('unavailable', 'study_row'))
        self.assertEqual(netguard.attempts(), [])

    def test_research_rows_carry_the_saved_cash_hurdle_and_keep_their_verdict(self):
        from lab.research import cash_hurdle
        from lab.desk import alphas
        service._RESEARCH_CACHE.clear()
        self.addCleanup(service._RESEARCH_CACHE.clear)
        rows = [{'experiment': 'x-trend', 'verdict': 'PASS', 'holdout_cagr': 0.027, 'holdout_start': '2018-01-01',
                 'holdout_end': '2026-09-24'}, {'experiment': 'y-new', 'verdict': 'INCUBATE'}]
        (self.results / 'leaderboard.json').write_text(json.dumps({'experiments': rows}))
        (self.results / cash_hurdle.FILE).write_text(json.dumps({'experiments': {'x-trend': {
            'holdout_ann_return': 0.027, 'cash_rate': 0.0213, 'holdout_excess_cash': 0.0057,
            'cash_window': ['2018-01-01', '2026-09-24'], 'cash_reason': None}}}))
        with patch.object(alphas, 'sleeve_specs', return_value={}), patch.object(alphas, 'killed_sleeves', return_value={}):
            by = {e['experiment']: e for e in service.research(self.results)['leaderboard']['experiments']}
        self.assertEqual((by['x-trend']['holdout_excess_cash'], by['x-trend']['cash_rate'], by['x-trend']['verdict']),
                         (0.0057, 0.0213, 'PASS'))
        self.assertEqual((by['y-new']['holdout_excess_cash'], by['y-new']['verdict']), (None, 'INCUBATE'))
        self.assertIn('not computed', by['y-new']['cash_reason'])

    def test_a_failing_projection_never_costs_the_research_page(self):
        with patch.object(service, 'research_evidence', side_effect=TypeError('bad row')):
            board = service.research()['leaderboard']
        self.assertTrue(board['experiments'])
        self.assertNotIn('evidence', board['experiments'][0])

    def test_research_parses_the_results_once_per_file_state(self):
        # critic 2026-10-13 rank 7: leaderboard.json was parsed on every /api/research. Two reads of unchanged files
        # build once; a touch of the leaderboard (mtime) or of a row's results file, or a rewrite (size), rebuilds.
        import os
        from lab.desk import alphas
        service._RESEARCH_CACHE.clear()
        self.addCleanup(service._RESEARCH_CACHE.clear)
        board_path, result_path = self.results / 'leaderboard.json', self.results / 'x-trend.json'
        board_path.write_text(json.dumps({'experiments': [{'experiment': 'x-trend', 'verdict': 'PASS'}]}))
        result_path.write_text(json.dumps(self.FULL))
        reads = []
        real = service.read
        with patch.object(service, 'read', side_effect=lambda path, fallback=None: reads.append(path.name) or real(path, fallback)), \
                patch.object(alphas, 'sleeve_specs', return_value={}), patch.object(alphas, 'killed_sleeves', return_value={}):
            first = service.research(self.results)['leaderboard']
            second = service.research(self.results)['leaderboard']
            self.assertEqual(reads, ['leaderboard.json', 'cash_hurdle.json', 'x-trend.json'])  # one build across two reads
            self.assertEqual((first['experiments'][0]['evidence']['status'], first['experiments'][0]['stage']), ('ok', 'pass'))
            self.assertEqual(first, second)
            st = board_path.stat()
            os.utime(board_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # a touch: same bytes, a new mtime
            service.research(self.results)
            self.assertEqual(reads.count('leaderboard.json'), 2)
            result_path.write_text(json.dumps({**self.FULL, 'holdout': {**self.FULL['holdout'], 'looks': 2}}))  # a results file changed
            third = service.research(self.results)['leaderboard']
            self.assertEqual((reads.count('leaderboard.json'), third['experiments'][0]['evidence']['provenance']['looks']), (3, 2))
            service.research(self.results)
            self.assertEqual(reads.count('leaderboard.json'), 3)  # unchanged again: no rebuild
        with patch.object(alphas, 'sleeve_specs', return_value={'x-trend': {'tier': 'promoted', 'allocation': 0.5}}), \
                patch.object(alphas, 'killed_sleeves', return_value={}):
            self.assertEqual(service.research(self.results)['leaderboard']['experiments'][0]['stage'], 'live')  # layered per request


    def test_evidence_cache_is_capped_at_maximum(self):
        """RAM bound: _EVIDENCE_CACHE is capped at EVIDENCE_CACHE_MAX (64) so it never grows unbounded across 178+ files."""
        service._EVIDENCE_CACHE.clear()
        for i in range(70):
            exp_name = f'exp-{i}'
            (self.results / f'{exp_name}.json').write_text(json.dumps({'experiment': exp_name, 'dev_stats': {'days': 100}}))
            service.research_evidence({'experiment': exp_name}, self.results)
        self.assertLessEqual(len(service._EVIDENCE_CACHE), service.EVIDENCE_CACHE_MAX)
        self.assertEqual(len(service._EVIDENCE_CACHE), service.EVIDENCE_CACHE_MAX)
        self.assertNotIn(self.results / 'exp-0.json', service._EVIDENCE_CACHE)
        self.assertIn(self.results / 'exp-69.json', service._EVIDENCE_CACHE)


class HedgeJobTests(unittest.TestCase):
    def test_rows_without_a_side_are_logged_not_raised(self):
        from lab.predmarkets import kalshi_perps
        from lab.core import activity
        trades = [{'ticker': 'KXETHPERP1', 'status': 'no demo liquidity', 'gap': 3.0},
                  {'ticker': 'KXSOLPERP1', 'name': 'SOL perpetual', 'side': 'buy', 'count': 4.0, 'status': 'quoted (maker, resting)',
                   'mirror_coins': 1.2, 'exposure_coins': 0.0}]
        logged = []
        # KALSHI_PERPS_TRADE=1: the rollback to the old Kalshi demo perps hedge
        with patch.object(kalshi_perps, 'hedge_cycle', return_value={'status': 'ok', 'trades': trades}), \
                patch.dict(os.environ, {'KALSHI_PERPS_TRADE': '1'}), \
                patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append(text)):
            service._HEDGE_LOGGED.clear()
            out = service.hedge_job()
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(len(logged), 2)
        self.assertIn('crypto trend sleeves want +1.2000', logged[1])

    def test_with_both_switches_unset_the_hedge_goes_to_okx_and_a_failed_unwind_does_not_stop_it(self):
        # QA: KALSHI_PERPS_TRADE unset (the production default) means OKX plans and the Kalshi leftovers unwind; the old
        # Kalshi hedge never runs; an unwind error is reported next to the OKX result instead of hiding it.
        from lab.trading import perps
        from lab.predmarkets import kalshi_perps
        from lab.core import activity
        seen = {}
        with patch.object(perps, 'cycle', side_effect=lambda execute, log=None: seen.update(okx=execute) or
                          {'status': 'ok', 'venue': 'okx_demo', 'mode': 'dry-run', 'trades': []}), \
                patch.object(kalshi_perps, 'unwind_cycle', side_effect=RuntimeError('kalshi demo down')), \
                patch.object(kalshi_perps, 'hedge_cycle', side_effect=AssertionError('the Kalshi hedge is retired')), \
                patch.dict(os.environ, {'KALSHI_HEDGE': '1'}), patch.object(activity, 'log'):
            os.environ.pop('KALSHI_PERPS_TRADE', None)
            os.environ.pop('LAB_LIVE_EXECUTE', None)
            service._HEDGE_LOGGED.clear()
            out = service.hedge_job()
        self.assertEqual(seen, {'okx': False})  # LAB_LIVE_EXECUTE unset: not even asked to execute
        self.assertEqual((out['venue'], out['mode']), ('okx_demo', 'dry-run'))
        self.assertEqual((out['kalshi_unwind']['status'], out['kalshi_unwind']['venue']), ('error', 'kalshi_demo_perps'))
        self.assertIn('kalshi demo down', out['kalshi_unwind']['error'])
        with patch.dict(os.environ, {'KALSHI_HEDGE': '0'}), \
                patch.object(perps, 'cycle', side_effect=AssertionError('hedge off')), \
                patch.object(kalshi_perps, 'unwind_cycle', return_value={'status': 'retired', 'venue': 'kalshi_demo_perps'}):
            out = service.hedge_job()
        self.assertEqual((out['status'], out['kalshi_unwind']['status']), ('off', 'retired'))  # hedge off; the flatten still asked

    def test_the_retired_hyperliquid_testnet_mirror_has_no_leg_route_or_switch(self):
        """#3024: the mirror of the paused tokenized-gap sleeve is retired; nothing reads, serves or switches it."""
        from lab.trading import switches
        self.assertFalse(hasattr(scheduler, 'hl_testnet_leg'))
        self.assertFalse(hasattr(service, 'api_hl_testnet'))
        self.assertFalse([k for k in scheduler.switch_settings() if k.startswith('HL_TESTNET')])
        self.assertNotIn('HL_TESTNET_TRADE', switches.KILLS)
        self.assertNotIn('/api/execution/hl-testnet', service.openapi.spec()['paths'])

    def test_a_failed_perps_cycle_still_logs_and_serves_that_minutes_unwind(self):
        # #467: perps.cycle raising after the Kalshi unwind sent its orders dropped the unwind's rows (not logged, not
        # served). Now hedge_job logs them and the scheduler serves them as the failed job's value; the job still reads
        # failed, so the Desk shows the hedge as unknown, never the last good OKX positions as current.
        from lab.trading import perps
        from lab.predmarkets import kalshi_perps
        from lab.core import activity
        unwind = {'status': 'unwinding', 'venue': 'kalshi_demo_perps', 'label': 'demo, not evidence', 'held': {'KXBTCPERP1': 120.0},
                  'trades': [{'ticker': 'KXBTCPERP1', 'name': 'Bitcoin perpetual', 'side': 'buy', 'count': 120.0,
                              'status': 'quoted (maker, resting)'}]}
        logged = []
        with patch.object(perps, 'cycle', side_effect=RuntimeError('okx cycle broke')), \
                patch.object(kalshi_perps, 'unwind_cycle', return_value=unwind), \
                patch.object(kalshi_perps, 'hedge_cycle', side_effect=AssertionError('the Kalshi hedge is retired')), \
                patch.dict(os.environ, {'KALSHI_HEDGE': '1', 'KALSHI_PERPS_TRADE': '0', 'LAB_LIVE_EXECUTE': '1'}), \
                patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append((kind, text))), \
                patch.dict(scheduler.JOBS['hedge']), patch.dict(scheduler._JOB_ERRORS, clear=True), \
                contextlib.redirect_stderr(io.StringIO()):
            service._HEDGE_LOGGED.clear()
            with self.assertRaises(scheduler.ReadFailed) as caught:
                service.hedge_job()
            self.assertEqual(caught.exception.value['kalshi_unwind']['trades'], unwind['trades'])
            self.assertEqual([k for k, t in logged if 'demo, not evidence' in t], ['trade'])
            service._HEDGE_LOGGED.clear()
            logged.clear()
            scheduler.run_job('hedge', service.hedge_job)  # recorded, never raised into the loop
            job = dict(scheduler.JOBS['hedge'])
        self.assertIn('perps cycle failed: RuntimeError: okx cycle broke', job['error'])
        self.assertEqual((job['value']['status'], job['value']['kalshi_unwind']['status']), ('error', 'unwinding'))
        self.assertEqual(job['value']['kalshi_unwind']['trades'], unwind['trades'])
        self.assertEqual(len([t for k, t in logged if k == 'trade' and 'Bitcoin perpetual' in t]), 1)
        view = service.hedge_view(job['value'], {}, job['at'], job['error'])
        self.assertEqual((view['state'], view['failed_source'], view['coins']), ('unknown', 'hedge', []))

    def test_hedge_off_still_flattens_the_retired_kalshi_perps(self):
        # Issue (desk analyst, 2026-09-25): hedge "off", LONG 19 KXETHPERP1 left over and never flattened, because
        # KALSHI_HEDGE=0 returned before unwind_cycle. The hedge and mirror stay off; the flatten runs.
        from lab.trading import perps
        from lab.predmarkets import kalshi_perps
        from lab.core import activity
        unwind = {'status': 'unwinding', 'venue': 'kalshi_demo_perps', 'label': 'demo, not evidence', 'held': {'KXETHPERP1': 19.0},
                  'trades': [{'ticker': 'KXETHPERP1', 'name': 'Ether perpetual', 'side': 'sell', 'count': 19.0, 'status': 'quoted (maker, resting)'}]}
        seen = {}
        with patch.dict(os.environ, {'KALSHI_HEDGE': '0', 'KALSHI_PERPS_TRADE': '0', 'LAB_LIVE_EXECUTE': '1'}), \
                patch.object(perps, 'cycle', side_effect=AssertionError('the hedge is off')), \
                patch.object(kalshi_perps, 'hedge_cycle', side_effect=AssertionError('the hedge is off')), \
                patch.object(kalshi_perps, 'unwind_cycle', side_effect=lambda execute: seen.update(unwind=execute) or unwind), \
                patch.object(activity, 'log'):
            service._HEDGE_LOGGED.clear()
            out = service.hedge_job()
        self.assertEqual(seen, {'unwind': True})
        self.assertEqual((out['status'], out['kalshi_unwind']['status'], out['kalshi_unwind']['held']), ('off', 'unwinding', {'KXETHPERP1': 19.0}))
        with patch.dict(os.environ, {'KALSHI_HEDGE': '0', 'KALSHI_PERPS_TRADE': '1'}), \
                patch.object(kalshi_perps, 'hedge_cycle', side_effect=AssertionError('KALSHI_HEDGE=0 stops the rollback hedge')):
            self.assertEqual(service.hedge_job()['kalshi_unwind']['status'], 'off')  # the rollback's own unwind answer

    def test_the_hedge_trades_on_okx_demo_and_unwinds_kalshi_demo_perps(self):
        from lab.trading import perps
        from lab.predmarkets import kalshi_perps
        from lab.core import activity
        okx_rows = [{'venue': 'okx_demo', 'ticker': 'BTC-USDT-SWAP', 'name': 'BTC perpetual (OKX demo)', 'side': 'sell', 'count': 1.0,
                     'exposure_coins': 0.07, 'mirror_coins': 0.0007, 'status': 'quoted (maker, resting)'},
                    {'venue': 'okx_demo', 'ticker': 'ETH-USDT-SWAP', 'side': 'buy', 'count': 2.0, 'status': 'planned'}]
        unwind = {'status': 'unwinding', 'venue': 'kalshi_demo_perps', 'label': 'demo, not evidence',
                  'trades': [{'ticker': 'KXBTCPERP1', 'name': 'Bitcoin perpetual', 'side': 'buy', 'count': 120.0, 'status': 'quoted (maker, resting)'}]}
        logged, seen = [], {}
        with patch.object(perps, 'cycle', side_effect=lambda execute, log=None: seen.update(okx=execute) or
                          {'status': 'ok', 'venue': 'okx_demo', 'mode': 'dry-run', 'trades': okx_rows, 'account': {'venue': 'okx_demo'}}), \
                patch.object(kalshi_perps, 'unwind_cycle', side_effect=lambda execute: seen.update(unwind=execute) or unwind), \
                patch.object(kalshi_perps, 'hedge_cycle', side_effect=AssertionError('the Kalshi hedge is retired')), \
                patch.dict(os.environ, {'KALSHI_PERPS_TRADE': '0', 'LAB_LIVE_EXECUTE': '1'}), \
                patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append((text, kw['venue']))):
            service._HEDGE_LOGGED.clear()
            out = service.hedge_job()
        self.assertEqual(seen, {'okx': True, 'unwind': True})
        self.assertEqual((out['venue'], out['mode'], out['kalshi_unwind']['status']), ('okx_demo', 'dry-run', 'unwinding'))
        self.assertEqual([v for _, v in logged], ['okx_demo', 'kalshi_demo_perps'])  # planned rows are not logged
        self.assertIn('Perps (OKX demo): sell 1', logged[0][0])
        self.assertIn('demo, not evidence', logged[1][0])

    def test_perps_account_payload(self):
        acct = {'venue': 'okx_demo', 'env': 'demo', 'equity_budget': 1000.0, 'equity': 5000.0,
                'positions': [{'venue': 'okx_demo', 'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'SHORT', 'contracts': 1.0, 'coins': -0.01, 'pnl': 0.4}]}
        self.assertIsNone(service.perps_account({'value': None}))
        self.assertEqual(service.perps_account({'value': {'status': 'ok', 'venue': 'okx_demo', 'account': acct}}), acct)
        failed = service.perps_account({'value': {'account': acct}, 'at': '2026-09-25T20:00:00+00:00', 'error': 'RequestTimeout: okx'})
        self.assertEqual((failed['venue'], failed['env'], failed['failed_at'], failed['positions']), ('okx_demo', 'demo', '2026-09-25T20:00:00+00:00', []))
        self.assertNotIn('at', failed)
        self.assertNotIn('equity', failed)  # a failed read never serves the last equity
        undated = service.perps_account({'value': {'account': acct}, 'error': 'timeout'})
        self.assertIsNone(undated['failed_at'])
        self.assertNotIn('equity', undated)  # a missing failure timestamp cannot revive stale data
        off = service.perps_account({'value': {'status': 'not_configured', 'reason': 'OKX keys not set'}})
        self.assertEqual((off['status'], off['error']), ('not_configured', 'OKX keys not set'))
        totals = service.okx_perps_totals(acct)
        self.assertEqual((totals['venue'], totals['equity_budget'], totals['equity'], totals['open_pl']), ('okx_demo', 1000.0, 5000.0, 0.4))
        with patch.dict(service.JOBS['hedge'], value={'status': 'ok', 'venue': 'okx_demo', 'account': acct}, at='2026-09-25T20:00:00+00:00', error=None):
            code, pulse = self.status_pulse()
            hedge = service.hedge_now(service.kalshi_live())  # the desk's `hedge` (#538 B3: no longer in the pulse)
        self.assertEqual(code, 200)
        self.assertEqual(pulse['totals']['perps']['venue'], 'okx_demo')
        self.assertIn({'venue': 'okx_demo', 'symbol': 'BTC-USDT-SWAP', 'name': None, 'asset_class': 'perp', 'day_pl': None, 'open_pl': 0.4,
                       'label': None}, pulse['positions'])
        self.assertEqual((hedge['venue'], 'hedge' in pulse), ('okx_demo', False))

    def status_pulse(self):
        return 200, service.pulse()

    def test_hedge_view_reads_okx_positions_and_counts_kalshi_leftovers(self):
        raw = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {'BTC-USD': 0.03}, 'mirror': {'ETH-USD': 0.3},
               'trades': [{'venue': 'okx_demo', 'ticker': 'BTC-USDT-SWAP', 'target': -3.0, 'exposure_coins': 0.03}],
               'account': {'venue': 'okx_demo', 'positions': [
                   {'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'SHORT', 'contracts': 2.0, 'coins': -0.02, 'pnl': 0.5},
                   {'ticker': 'ETH-USDT-SWAP', 'coin': 'ETH', 'side': 'LONG', 'contracts': 3.0, 'coins': 0.3, 'pnl': 0.1}]}}
        kalshi = {'positions': [{'ticker': 'KXBTCD-26SEP2517-T84999.99', 'pnl': 1.0}],
                  'perps': {'positions': [{'ticker': 'KXBTCPERP1', 'side': 'SHORT', 'contracts': 100, 'pnl': 0.2}]}}
        v = service.hedge_view(raw, kalshi)
        self.assertEqual(v['venue'], 'okx_demo')
        by = {c['coin']: c for c in v['coins']}
        btc = by['BTC']
        self.assertEqual((btc['perp_ticker'], btc['perp_contracts'], btc['kalshi_perp_contracts']), ('BTC-USDT-SWAP', -2.0, -100.0))
        self.assertAlmostEqual(btc['perp_coins'], -0.02 - 100 * 0.0001)  # OKX coins + the Kalshi leftover (0.0001 BTC per contract)
        self.assertAlmostEqual(btc['net_coins'], 0.03 - 0.03)
        self.assertEqual(btc['state'], 'hedged')
        self.assertAlmostEqual(btc['perp_pnl'], 0.7)
        self.assertEqual((by['ETH']['strategy_coins'], by['ETH']['perp_coins'], by['ETH']['state']), (0.3, 0.3, 'strategy position'))

    def test_hedge_view_separates_the_strategy_coins_from_the_hedge(self):
        raw = {'status': 'ok', 'exposure': {'ETH-USD': -0.02}, 'mirror': {'ETH-USD': 0.1, 'SOL-USD': 2.0},
               'trades': [{'ticker': 'KXETHPERP1', 'target': 120.0, 'exposure_coins': -0.02, 'mirror_coins': 0.1}]}
        kalshi = {'positions': [{'ticker': 'KXETHD-26SEP2512-T2679.99', 'pnl': 1.0}],
                  'perps': {'positions': [{'ticker': 'KXETHPERP1', 'contracts': 120, 'side': 'LONG', 'pnl': 0.5},
                                          {'ticker': 'KXSOLPERP1', 'contracts': 20, 'side': 'LONG', 'pnl': 0.2}]}}
        by = {c['coin']: c for c in service.hedge_view(raw, kalshi)['coins']}
        self.assertAlmostEqual(by['ETH']['perp_coins'], 0.12)
        self.assertAlmostEqual(by['ETH']['net_coins'], 0.0)  # bets -0.02 + perps 0.12 - strategy 0.10
        self.assertEqual(by['ETH']['state'], 'hedged')
        self.assertEqual((by['SOL']['strategy_coins'], by['SOL']['state']), (2.0, 'strategy position'))

    def test_under_perps_venue_bybit_the_desk_labels_bybit_not_okx(self):
        # QA (PERPS_VENUE): the account payload, the hedge view's default ticker and the activity line follow the
        # configured venue; an unknown venue's refusal is shown under its own name, never as OKX.
        from lab.trading import perps
        from lab.predmarkets import kalshi_perps
        from lab.core import activity
        with patch.dict(os.environ, {'PERPS_VENUE': 'bybit'}):
            failed = service.perps_account({'value': None, 'at': '2026-09-25T20:00:00+00:00', 'error': 'RequestTimeout: bybit'})
            off = service.perps_account({'value': {'status': 'not_configured', 'venue': 'bybit_demo', 'reason': 'BYBIT_DEMO_KEY not set'}})
        self.assertEqual((failed['venue'], failed['env'], failed['positions']), ('bybit_demo', 'demo', []))
        self.assertEqual((off['venue'], off['status'], off['error']), ('bybit_demo', 'not_configured', 'BYBIT_DEMO_KEY not set'))
        with patch.dict(os.environ, {'PERPS_VENUE': 'binance'}):
            refused = service.perps_account({'value': {'status': 'refused', 'venue': 'binance_demo', 'reason': "perps venue 'binance' is not one of okx, bybit (PERPS_VENUE)"}})
        self.assertEqual((refused['venue'], refused['status']), ('binance_demo', 'refused'))
        self.assertIn('PERPS_VENUE', refused['error'])
        raw = {'status': 'ok', 'venue': 'bybit_demo', 'exposure': {'BTC-USD': 0.03}, 'mirror': {},
               'trades': [{'venue': 'bybit_demo', 'ticker': 'BTCUSDT', 'target': -0.03, 'exposure_coins': 0.03}],
               'account': {'venue': 'bybit_demo', 'positions': []}}
        btc = service.hedge_view(raw, {'positions': [{'ticker': 'KXBTCD-26SEP2517-T84999.99', 'pnl': 1.0}]})['coins'][0]
        self.assertEqual((btc['coin'], btc['perp_ticker'], btc['state']), ('BTC', 'BTCUSDT', 'unhedged'))
        rows = [{'venue': 'bybit_demo', 'ticker': 'BTCUSDT', 'name': 'BTC perpetual (Bybit demo)', 'side': 'sell', 'count': 0.005,
                 'exposure_coins': 0.0053, 'status': 'quoted (maker, resting)'}]
        logged = []
        with patch.object(perps, 'cycle', lambda execute, log=None: {'status': 'ok', 'venue': 'bybit_demo', 'mode': 'trading', 'trades': rows}), \
                patch.object(kalshi_perps, 'unwind_cycle', lambda execute: {'status': 'flat', 'venue': 'kalshi_demo_perps', 'trades': []}), \
                patch.dict(os.environ, {'KALSHI_PERPS_TRADE': '0', 'KALSHI_HEDGE': '1', 'PERPS_VENUE': 'bybit'}), \
                patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append((text, kw['venue']))):
            service._HEDGE_LOGGED.clear()
            service.hedge_job()
        self.assertEqual(len(logged), 1)
        self.assertTrue(logged[0][0].startswith('Perps (Bybit demo): sell 0.005 BTC perpetual (Bybit demo)'), logged[0][0])
        self.assertEqual(logged[0][1], 'bybit_demo')


class LightViewTests(unittest.TestCase):
    """The pure helpers behind the light desk payload and the list pages."""

    def test_list_query(self):
        self.assertEqual(service.list_query('kind=news'), ('news', 0, 50))
        self.assertEqual(service.list_query('kind=fills&offset=5000&limit=200'), ('fills', 5000, 200))
        for query, code in (('', 'bad_kind'), ('kind=x', 'bad_kind'), ('kind=news&limit=201', 'bad_limit'), ('kind=news&offset=-1', 'bad_offset'),
                            ('kind=news&limit=+5', 'bad_limit'), ('kind=news&limit= 5', 'bad_limit'), ('kind=news&x=1', 'bad_query'), ('kind', 'bad_query')):
            with self.assertRaises(service.BadQuery) as e:
                service.list_query(query)
            self.assertEqual(e.exception.code, code, query)

    def test_page(self):
        self.assertEqual({k: v for k, v in service.page('k', list(range(10)), 8, 5, 10).items() if k != 'at'},
                         {'kind': 'k', 'offset': 8, 'limit': 5, 'total': 10, 'more': False, 'items': [8, 9]})
        self.assertTrue(service.page('k', list(range(6)), 0, 5)['more'])  # unknown total: the extra row
        self.assertFalse(service.page('k', list(range(5)), 0, 5)['more'])
        self.assertEqual(service.page('k', None, 100, 5, 0)['items'], [])

    def test_positions_rank_by_size_of_pnl_and_index_is_compact(self):
        ranked = service.top_positions([{'symbol': 'A', 'unrealized_pl': 2}, {'symbol': 'B', 'unrealized_pl': -5}, {'symbol': 'C'}], 2)
        self.assertEqual([p['symbol'] for p in ranked], ['B', 'A'])
        short = {'symbol': 'TSLA', 'side': 'short', 'qty': -10.0, 'market_value': -2450.0, 'unrealized_pl': 50.0, 'exit_rule': 'long text', 'sl': None}
        self.assertEqual(service.position_index([short]), [{'symbol': 'TSLA', 'side': 'short', 'qty': -10.0, 'market_value': -2450.0, 'unrealized_pl': 50.0,
                                                            'exit_rule': 'long text', 'name': None}])  # served since critique round 2 (rank 1); name null when unknown

    def test_screeners_drop_illiquid_names_and_count(self):
        intel = {'at': 'x', 'gainers': [{'symbol': 'Z', 'illiquid': True}, {'symbol': 'Y', 'liquidity': {'illiquid': True}},
                                       *({'symbol': f'S{i}', 'liquidity': {'dollar_volume': 1e6}} for i in range(10))],
                 'news': [{'headline': 'Acme opens a store', 'at': '2026-11-09T14:00:00Z', 'symbols': ['ACME']},
                          {'headline': 'Bolt ships a part', 'at': '2026-11-09T13:00:00Z', 'held': True, 'importance': 3, 'symbols': ['BOLT']},
                          {'headline': 'Powell says inflation is easing', 'at': '2026-11-09T12:00:00Z', 'symbols': []}, {'x': 1}]}
        slim = service.slim_intel(intel, 8, 2, [{'symbol': 'ACME'}])
        self.assertEqual(([r['symbol'] for r in slim['gainers']][:2], len(slim['gainers']), slim['counts']['gainers']), (['S0', 'S1'], 8, 10))
        self.assertEqual(([n['headline'] for n in slim['news']], slim['counts']['news']),
                         (['Powell says inflation is easing', 'Acme opens a store'], 3))
        self.assertEqual(slim['losers'], [])
        self.assertIsNone(service.slim_intel(None, 8, 2))

    def test_each_account_sleeve_carries_its_state_and_a_paused_one_its_reason(self):
        # #3011: accounts.sleeves and alphas[] read the one sleeve list (lab/desk/sleeves.py); tokenized-gap is paused
        from lab.desk import alphas, sleeves
        from lab.trading import live
        pause = {'decided': '2026-11-15', 'by': 'user', 'reason': 'not owner-mandated'}
        fixture = json.loads((Path(__file__).resolve().parents[2] / 'tests' / 'fixtures' / 'desk_2026-10-08_2132.json').read_text())
        fixture['accounts']['sleeves'][live.TOKENIZED_GAP_SLEEVE] = {'capital': 1000.0, 'nav': 1.0}
        with patch.object(live, 'passing', return_value=[]), patch.dict(live.SLEEVE_PAUSES, {live.TOKENIZED_GAP_SLEEVE: pause}), \
                patch('lab.desk.alphas.killed_sleeves', return_value={}), patch.dict(alphas._CACHE, clear=True):
            listing = sleeves.sleeves(Path(self.id()) / 'no-ledger.sqlite', board_path=Path(self.id()) / 'no-board.json')
            with patch.object(sleeves, 'cached', return_value=listing):
                desk = service.light_desk(fixture)
            rows = {a['id']: a for a in alphas.build(fixture, [], {}, specs={}, rows=[], listing=listing)}
        gap = desk['accounts']['sleeves'][live.TOKENIZED_GAP_SLEEVE]
        self.assertEqual((gap['state'], gap['state_reason'], gap['capital']), ('paused', 'not owner-mandated', 1000.0))
        self.assertEqual(rows[live.TOKENIZED_GAP_SLEEVE]['sleeve_state'], 'paused')
        self.assertEqual(desk['accounts']['sleeves']['etf-sma-trend']['state'], 'unknown')  # in no source here: never 'trading'
        with patch.object(sleeves, 'cached', return_value=None):  # the list could not be read: said, never guessed
            self.assertEqual(service.light_desk(fixture)['accounts']['sleeves'][live.TOKENIZED_GAP_SLEEVE]['state'], 'unavailable')

    def test_the_two_position_lists_agree_on_pnl_and_mark_for_the_same_symbol(self):
        # #2030: /api/desk serves the positions twice; positions_index is canonical for P&L and mark (docs/product/ui-contract.md)
        # and alpaca_positions (the largest 8 by open P&L) must say the same for every symbol it lists
        fixture = json.loads((Path(__file__).resolve().parents[2] / 'tests' / 'fixtures' / 'desk_2026-10-08_1444.json').read_text())
        rows = fixture['accounts']['alpaca_positions']  # every position of the 14:44 capture
        desk = service.light_desk({'accounts': {'alpaca_positions': rows}})
        index = {p['symbol']: p for p in desk['accounts']['positions_index']}
        top = desk['accounts']['alpaca_positions']
        self.assertTrue(top and len(index) == len(rows) >= len(top))
        keys = ('qty', 'current_price', 'market_value', 'cost_basis', 'unrealized_pl', 'unrealized_intraday_pl')
        for p in top:
            self.assertEqual({k: p.get(k) for k in keys}, {k: index[p['symbol']].get(k) for k in keys}, p['symbol'])

    def test_news_is_ranked_by_the_served_news_score_not_a_held_flag(self):
        # #2030: one news rule (lab.desk.regime.news_score). The old service rule put any row flagged held first, then
        # importance; a macro story now outranks a held name's routine one, and each row serves its score and why.
        intel = {'at': '2026-11-09T15:00:00Z',
                 'news': [{'headline': 'Bolt ships a part', 'at': '2026-11-09T14:00:00Z', 'held': True, 'importance': 3, 'symbols': ['BOLT']},
                          {'headline': 'Fed holds interest rates', 'at': '2026-11-09T12:00:00Z', 'importance': 2, 'symbols': []},
                          {'headline': 'Acme opens a store', 'at': '2026-11-09T13:00:00Z', 'symbols': ['ACME']}]}
        ranked = service.rank_news(intel, [{'symbol': 'ACME', 'qty': 1}])
        self.assertEqual([n['headline'] for n in ranked], ['Fed holds interest rates', 'Acme opens a store', 'Bolt ships a part'])
        self.assertEqual([n['score'] for n in ranked], sorted((n['score'] for n in ranked), reverse=True))
        self.assertIn('we hold ACME', ranked[1]['why'])
        self.assertNotIn('score', intel['news'][0])  # the job's rows are not mutated

    def test_scorecard_curves(self):
        rows = [('crypto_fair', '2026-09-24T01:00:00Z', 0.4), ('crypto_fair', '2026-09-24T02:00:00Z', -0.6), ('news_drift', '2026-09-24T03:00:00Z', 0.01),
                ('crypto_fair', None, 1.0), ('crypto_fair', '2026-09-24T04:00:00Z', None)]
        self.assertEqual(service.scorecard_curves(rows), {'crypto_fair': [['2026-09-24T01:00:00Z', 0.4], ['2026-09-24T02:00:00Z', -0.2]],
                                                          'news_drift': [['2026-09-24T03:00:00Z', 0.01]]})
        many = service.scorecard_curves([('s', f't{i:04d}', 1.0) for i in range(1001)], limit=200)['s']
        self.assertLessEqual(len(many), 201)
        self.assertEqual(many[-1], ['t1000', 1001.0])  # the last point is always kept

    def test_slim_plan_forecast_ledger_research_leave_the_originals_alone(self):
        preview = {'at': 't', 'value': {'status': 'preview',
                                        'sleeves': {'s': {'weights': {'A': 1}, 'explain': {'A': {'close': 5, 'sma': 4, 'signal': 'in'}}}},
                                        'crypto': {'sleeves': {'c': {'explain': {'B/USD': {'close': 2, 'momentum': 0.1, 'pending': None}}}}}}}
        slim = service.slim_plan(preview)
        # the close and the rule levels stay (R3-TV-08: the chart's SMA and exit lines); the rest is /api/detail?kind=plan
        self.assertEqual((slim['value']['sleeves']['s']['explain'], slim['value']['crypto']['sleeves']['c']['explain'], slim['slim']),
                         ({'A': {'close': 5, 'sma': 4}}, {'B/USD': {'close': 2, 'momentum': 0.1}}, True))
        self.assertEqual(preview['value']['sleeves']['s']['explain']['A']['sma'], 4)  # the job's value is not mutated
        self.assertEqual(service.slim_plan({'value': None, 'error': 'x'}), {'value': None, 'error': 'x'})
        f = service.slim_forecast({'id': 'f', 'marks': [1, 2, 3], 'news': [1], 'sources': [1]})
        self.assertEqual((f['marks'], f['marks_n'], f['news_n'], 'sources' in f), ([3], 3, 1, False))
        ledger = service.slim_ledger({'closed': list(range(12)), 'recent_fills': [1], 'by': {'a': {'trades': 30}}, 'fills': 4}, 10)
        self.assertEqual((len(ledger['closed']), ledger['closed_total'], ledger['recent_fills']), (10, 30, [1]))  # v2: the newest fills stay
        r = service.slim_research({'leaderboard': {'experiments': [{'experiment': 'x', 'equity': [[1, 1]]}, {'experiment': 'y'}]}, 'kalshi': None})
        self.assertEqual([(e.get('equity'), e['curves']) for e in r['leaderboard']['experiments']], [(None, True), (None, False)])


class PreviewStopEvalServed(unittest.TestCase):
    """Critique round 3, rank 7: ``plan.value.crypto.sleeves.<sleeve>.stop_eval`` (lab/trading/live_stops.py ``stop_eval``) is served
    as the preview wrote it wherever the plan is: /api/desk (``light_desk``'s ``slim_plan``), its ``core`` view and
    /api/detail?kind=plan."""
    EVAL = {'SOL/USD': {'level': 112.47, 'close': 112.39, 'atr': 2.19, 'running_high': 116.85, 'data_through': '2026-10-08',
                        'complete': False}}

    def plan(self):
        sleeve = {'weights': {}, 'notional': {}, 'stopped': ['SOL/USD'], 'stop_eval': copy.deepcopy(self.EVAL),
                  'explain': {'SOL/USD': {'close': 112.39, 'momentum': 0.05, 'lookback': 28, 'signal': 'in'}},
                  'data_through': '2026-10-08'}
        return {'at': '2026-10-08T14:44:30Z', 'value': {
            'status': 'preview', 'computed_at': '2026-10-08T14:44:00+00:00', 'sleeves': {}, 'orders': [],
            'crypto': {'session_at': '2026-10-09T00:10:00+00:00', 'orders': [], 'sleeves': {'crypto-trend-basket': sleeve}}}}

    def test_stop_eval_is_served_unchanged(self):
        preview = self.plan()
        desk = service.light_desk({'plan': preview})
        served = {'/api/desk': desk['plan'], '/api/desk?view=core': service.desk_core(desk)['plan'],
                  '/api/detail?kind=plan': service.api_detail('kind=plan', plan=preview)[1]['plan']}
        for route, plan in served.items():
            with self.subTest(route):
                self.assertEqual(plan['value']['crypto']['sleeves']['crypto-trend-basket']['stop_eval'], self.EVAL)
        # Its own `complete` agrees with the crypto bar the desk measures for the same plan.
        self.assertEqual(desk['plan']['value']['crypto']['bar'],
                         {'data_through': '2026-10-08', 'closes_at': '2026-10-09T00:00:00Z', 'complete': False})
        self.assertEqual(preview, self.plan())  # the job's value is not mutated

    def test_desk_serves_method_agreement_and_a_failure_as_its_error(self):
        preview = self.plan()
        preview['value']['sleeves'] = {'etf-sma-trend': {'shares': {'SPY': 10}, 'explain': {'SPY': {'close': 1}}},
                                       'etf-tsmom-ls': {'shares': {'SPY': -3}, 'explain': {'SPY': {'close': 1}}}}
        desk = service.light_desk({'plan': preview})
        spy = next(r for r in desk['agreement']['rows'] if r['symbol'] == 'SPY')
        self.assertEqual(spy['status'], 'opposed')
        self.assertIn('agreement', service.desk_core(desk))
        with patch('lab.desk.agreement.build', side_effect=KeyError('plan')):
            self.assertEqual(service.light_desk({'plan': preview})['agreement'], {'error': "KeyError: 'plan'"})


class PresentationTests(unittest.TestCase):
    """The hedge view, the specific "now" line and intel units: pure functions over job values."""
    NOW = datetime(2026, 9, 25, 17, 42, tzinfo=timezone.utc)  # 13:42 ET, London closed, New York session
    KALSHI = {'positions': [{'ticker': 'KXBTCD-26SEP2517-T84999.99', 'side': 'YES', 'contracts': 12, 'pnl': 0.57, 'close_time': '2026-09-25T21:00:00Z'},
                            {'ticker': 'KXBTCD-26SEP2517-T85499.99', 'side': 'NO', 'contracts': 5, 'pnl': -0.1, 'close_time': '2026-09-25T21:00:00Z'},
                            {'ticker': 'KXBTCD-26SEP2517-T84499.99', 'side': 'YES', 'contracts': 3, 'pnl': 0.02, 'close_time': '2026-09-25T21:00:00Z'},
                            {'ticker': 'KXPAYROLLS-26SEP-T100000', 'side': 'NO', 'contracts': 4, 'pnl': 0.0, 'close_time': '2026-10-02T12:30:00Z'}],
              'resting_orders': [{'ticker': 'KXBTC-26SEP2513-B85250'}],
              'perps': {'equity': 991.2, 'margin_used': 178.8, 'positions': [{'ticker': 'KXBTCPERP1', 'side': 'SHORT', 'contracts': 166.78, 'pnl': 0.06}]}}
    HEDGE = {'status': 'ok', 'exposure': {'BTC-USD': 0.016981}, 'trades': [{'ticker': 'KXBTCPERP1', 'side': 'sell', 'target': -169.81, 'exposure_coins': 0.016981, 'status': 'filled 3/3'}]}

    def test_hedge_view_pairs_bets_with_perps_and_nets_the_coins(self):
        v = service.hedge_view(self.HEDGE, self.KALSHI, 'at')
        btc = v['coins'][0]
        self.assertEqual((btc['coin'], len(btc['bets']), btc['perp_contracts'], btc['state']), ('BTC', 3, -166.78, 'hedged'))
        self.assertAlmostEqual(btc['perp_coins'], -166.78 * 0.0001, places=6)  # the trade implies 0.0001 BTC per contract
        self.assertAlmostEqual(btc['net_coins'], 0.016981 - 0.016678, places=6)
        self.assertAlmostEqual(btc['pnl'], 0.57 - 0.1 + 0.02 + 0.06, places=6)
        self.assertEqual(service.hedge_view(None, {'positions': self.KALSHI['positions'][:1]})['coins'][0]['state'], 'unhedged')
        unwinding = service.hedge_view({'exposure': {}}, {'perps': self.KALSHI['perps']})['coins'][0]
        self.assertEqual((unwinding['state'], unwinding['net_coins']), ('unwinding', None))
        from lab.predmarkets import kalshi_perps
        self.assertEqual(service.hedge_view(None, None), {'status': None, 'venue': None, 'at': None, 'coins': [], 'trades': [],
                                                          'limits': kalshi_perps.limits()})

    def test_with_the_hedge_off_bets_are_unhedged_not_hedged_with_unknown_exposure(self):
        # Issue (desk analyst, 2026-09-25): hedge "off", BTC row "hedged (exposure unknown)" with bet_coins null. The
        # hedge job computed no exposure because it was off; the leftover Kalshi perps hedge nothing.
        kalshi = {**self.KALSHI, 'perps': {'positions': [{'ticker': 'KXBTCPERP1', 'side': 'SHORT', 'contracts': 166.78},
                                                         {'ticker': 'KXETHPERP1', 'side': 'LONG', 'contracts': 19.0}]}}
        off = {'status': 'off', 'kalshi_unwind': {'status': 'unwinding'}}
        by = {c['coin']: c for c in service.hedge_view(off, kalshi)['coins']}
        self.assertEqual((by['BTC']['state'], by['BTC']['bet_coins']), ('unhedged (hedge off)', None))
        self.assertEqual((by['ETH']['state'], by['ETH']['bets'], by['ETH']['kalshi_perp_contracts']), ('unwinding', [], 19.0))
        line = {p['k']: p['text'] for p in service.compose_now(None, kalshi, None, service.hedge_view(off, kalshi), now=self.NOW)['parts']}
        self.assertIn('3 BTC 5pm ET bets, unhedged', line['kalshi'])
        self.assertNotIn('hedged with', line['kalshi'])
        # A run that held BTC back this cycle is still "exposure unknown"; bets inside the settle window read 0, not unknown
        held = service.hedge_view({'status': 'ok', 'exposure': {}, 'held_back': ['BTC-USD']}, self.KALSHI)['coins'][0]
        self.assertEqual(held['state'], 'hedged (exposure unknown)')
        settling = service.hedge_view({'status': 'ok', 'exposure': {'BTC-USD': 0.0}}, self.KALSHI)['coins'][0]
        self.assertEqual((settling['bet_coins'], settling['state']), (0.0, 'partly hedged'))

    def test_a_failed_hedge_run_or_kalshi_read_makes_the_hedge_unknown(self):
        # #31: a failed hedge run is unknown, with no coin rows from its last good value
        v = service.hedge_view(self.HEDGE, self.KALSHI, 'failed-at', 'OKXError: 500')
        self.assertEqual((v['state'], v['failed_source'], v['failed_at'], v['at'], v['coins'], v['trades']),
                         ('unknown', 'hedge', 'failed-at', None, [], []))
        # #5: a failed Kalshi read: every row unknown, never "partly hedged" from perps against no known bets
        failed = {'error': 'KalshiError: 503', 'failed_at': 'k-at', 'balance': None, 'positions': [], 'resting_orders': []}
        v = service.hedge_view(self.HEDGE, failed, 'h-at')
        self.assertEqual((v['state'], v['failed_source'], v['failed_at'], v['at']), ('unknown', 'kalshi', 'k-at', 'h-at'))
        btc = v['coins'][0]
        self.assertEqual((btc['state'], btc['bets'], btc['bet_coins'], btc['net_coins'], btc['bets_pnl'], btc['pnl']),
                         ('unknown', [], None, None, None, None))
        self.assertNotIn('state', service.hedge_view(self.HEDGE, self.KALSHI))  # a good read has no unknown state

    def test_bets_and_perps_are_matched_per_coin(self):
        # #31: a BTC bet is never described as hedged with the ETH perps (the trend sleeves' mirror)
        btc_bet = self.KALSHI['positions'][0]
        raw = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {'BTC-USD': 0.01}, 'mirror': {'ETH-USD': 0.3},
               'account': {'venue': 'okx_demo', 'positions': [{'ticker': 'ETH-USDT-SWAP', 'coin': 'ETH', 'side': 'LONG', 'contracts': 3.0,
                                                               'coins': 0.3, 'pnl': 0.1}]}}
        kalshi, mirror_only = {'positions': [btc_bet]}, dict(raw, exposure={})
        text = lambda raw, kalshi: {p['k']: p['text'] for p in service.compose_now(None, kalshi, None, service.hedge_view(raw, kalshi),
                                                                                    {'label': 'new_york'}, now=self.NOW)['parts']}.get('kalshi')
        self.assertEqual(text(raw, kalshi), 'Kalshi: 1 BTC 5pm ET bet, unhedged (+0.01 BTC exposure)')
        # two coins: each bet with its own coin's perp and net
        eth_bet = {'ticker': 'KXETHD-26SEP2517-T2699.99', 'pnl': 0.1, 'close_time': '2026-09-25T21:00:00Z'}
        raw = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {'BTC-USD': 0.01, 'ETH-USD': -0.02}, 'mirror': {},
               'account': {'venue': 'okx_demo', 'positions': [{'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'SHORT', 'contracts': 1.0,
                                                               'coins': -0.01, 'pnl': 0.0}]}}
        self.assertEqual(text(raw, {'positions': [btc_bet, eth_bet]}),
                         'Kalshi: 1 BTC 5pm ET bet hedged with −1 BTC-perp (net 0 BTC); 1 ETH 5pm ET bet, unhedged (−0.02 ETH exposure)')
        # no bets left: perps still unwinding are named as such, not as a hedge
        self.assertEqual(text({'exposure': {}}, {'perps': self.KALSHI['perps']}), 'Kalshi: no crypto bets open; −167 BTC-perp left unwinding')
        # a trend-sleeve mirror alone is not a Kalshi line at all
        self.assertIsNone(text(mirror_only, {}))

    def test_now_is_specific(self):
        account = {'account': {'equity': 100000.0, 'cash': 20000.0},
                   'positions': [{'symbol': 'ETHUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': 2.0, 'market_value': 5400.0, 'unrealized_intraday_pl': 12.1,
                                  'current_price': 2700.0, 'sl': 2600.0, 'owners': ['crypto-trend']},
                                 {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': 0.05, 'market_value': 4230.0, 'unrealized_intraday_pl': 4.0},
                                 {'symbol': 'TLT', 'asset_class': 'us_equity', 'side': 'short', 'qty': -48.0, 'market_value': -4268.0, 'unrealized_intraday_pl': -3.0,
                                  'current_price': 88.9, 'sl': 91.0, 'owners': ['etf-tsmom-ls']},
                                 {'symbol': 'SPY', 'asset_class': 'us_equity', 'side': 'long', 'qty': 12.0, 'market_value': 9134.0, 'unrealized_intraday_pl': 18.0, 'owners': ['etf-sma-trend']}],
                   'orders': [{'symbol': 'TLT', 'status': 'accepted'}, {'symbol': 'SPY', 'status': 'filled'}]}
        plan = {'session': 'close', 'session_at': '2026-09-25T20:00:00Z', 'orders': [{'side': 'sell', 'symbol': 'TLT'}],
                'crypto': {'session_at': '2026-09-26T00:10:00Z', 'orders': [{'side': 'buy', 'symbol': 'BTC/USD'}] * 5}}
        intel = {'session': 'regular', 'sentiment': 'Risk-off', 'calendar': [{'label': 'Nonfarm payrolls', 'at': '2026-10-02T12:30:00Z', 'central': 'Above 100,000'},
                                                                              {'label': 'Old', 'at': '2026-09-20T12:30:00Z'}]}
        state = {'label': 'new_york', 'peak': False, 'next_peak': '2026-09-26T13:30:00Z'}
        n = service.compose_now(account, self.KALSHI, plan, service.hedge_view(self.HEDGE, self.KALSHI), state, intel, self.NOW)
        text = {p['k']: p['text'] for p in n['parts']}
        self.assertEqual(text['session'], 'New York session')
        self.assertEqual(text['book'], 'Holding 2 coins and 2 ETFs (1 short): +$31.10 today, led by SPY +$18.00')
        self.assertEqual(text['kalshi'], 'Kalshi: 3 BTC 5pm ET bets hedged with −167 BTC-perp (net +0.0003 BTC); 1 other bet')
        self.assertEqual(text['orders'], '2 orders working (1 Kalshi, 1 Alpaca)')
        self.assertEqual(text['next'], 'Next: US close session 4pm ET, 3 Kalshi BTC bets settle 5pm ET')
        self.assertTrue(n['headline'].endswith('.') and ' · ' in n['headline'])
        self.assertEqual(n['focus'][0], 'Nearest stop: TLT 2.4% away (stop 91.00)')  # a short's stop is above the price
        self.assertEqual(n['focus'][1], 'Largest: SPY $9,134 (9% of equity)')
        self.assertIn('Tape: Risk-off', n['focus'])
        whats = [x['what'] for x in n['next']]
        self.assertEqual(whats[:3], ['US close session: 1 order (sell TLT)', '3 Kalshi BTC bets settle', 'Crypto rebalance: 5 orders (buy BTC, buy BTC, buy BTC, buy BTC, …)'])
        self.assertIn('Nonfarm payrolls (Kalshi expects Above 100,000)', whats)
        self.assertNotIn('Old', ' '.join(whats))  # past releases never show
        # #856 / desk analyst 2026-10-23: a buy the price guard holds is not an order, but "no orders needed" would
        # contradict the market read's 'held unless fresh' row, so the next line names it
        held = {'session_at': '2026-09-26T00:10:00Z', 'orders': [],
                'held_buys': {'XTZ/USD': {'buy_usd': 41.2, 'reason': 'stale_price', 'status': 'held unless fresh'}}}
        n2 = service.compose_now(account, self.KALSHI, {**plan, 'crypto': held}, service.hedge_view(self.HEDGE, self.KALSHI), state, intel, self.NOW)
        self.assertIn('Crypto rebalance: no orders sent; 1 buy held unless fresh (XTZ)', [x['what'] for x in n2['next']])
        both = {**held, 'orders': [{'side': 'sell', 'symbol': 'ETH/USD'}]}
        n3 = service.compose_now(account, self.KALSHI, {**plan, 'crypto': both}, service.hedge_view(self.HEDGE, self.KALSHI), state, intel, self.NOW)
        self.assertIn('Crypto rebalance: 1 order (sell ETH); 1 buy held unless fresh (XTZ)', [x['what'] for x in n3['next']])
        seed = {'session_at': '2026-09-26T00:10:00Z', 'orders': [],
                'seed_sales_skipped': {'BTC/USD': {'qty': 0.871, 'value_usd': 66700.0, 'reason': 'bybit demo seed'}}}
        n4 = service.compose_now(account, self.KALSHI, {**plan, 'crypto': seed}, service.hedge_view(self.HEDGE, self.KALSHI), state, intel, self.NOW)
        self.assertIn('Crypto rebalance: no orders needed; 1 sale skipped, demo seed (BTC)', [x['what'] for x in n4['next']])
        # #3049: waiting for the Bybit baseline the block has ``error`` and ``orders: []``: no plan, not 'no orders needed'
        waiting = {'session_at': '2026-09-26T00:10:00Z', 'orders': [], 'sleeves': {}, 'status': 'waiting_baseline',
                   'error': 'waiting for the bybit baseline'}
        n5 = service.compose_now(account, self.KALSHI, {**plan, 'crypto': waiting}, service.hedge_view(self.HEDGE, self.KALSHI), state, intel, self.NOW)
        self.assertIn('Crypto rebalance: plan unavailable', [x['what'] for x in n5['next']])
        self.assertNotIn('Crypto rebalance: no orders needed', [x['what'] for x in n5['next']])
        # Nothing known: still a sentence, never an exception.
        empty = service.compose_now(now=self.NOW)
        self.assertEqual(empty['headline'], 'Session unknown · Alpaca book flat.')
        unhedged = service.compose_now(None, {'positions': self.KALSHI['positions'][:1]}, None, {'exposure': {'BTC-USD': 0.0168}}, {'label': 'london_ny_overlap', 'peak': True}, now=self.NOW)
        self.assertIn('Kalshi: 1 BTC 5pm ET bet, unhedged (+0.0168 BTC exposure)', unhedged['headline'])
        self.assertIn('(peak: Kalshi crypto re-priced every minute)', unhedged['headline'])

    def test_intel_changes_become_fractions_once_and_held_names_are_never_filtered(self):
        intel = {'gainers': [{'symbol': 'MU', 'change_pct': 6.4}, {'symbol': 'THIN', 'change_pct': 11000.0, 'illiquid': True},
                             {'symbol': 'VNQ', 'change_pct': -0.45, 'illiquid': True, 'held': True}],
                 'standouts': [{'symbol': 'NVDA', 'change_pct': -3.4}],
                 'overview': {'groups': [{'name': 'US indices', 'rows': [{'symbol': 'SPY', 'change_pct': -0.62, 'premarket_change': 0.3}, {'symbol': 'QQQ', 'change_pct': None}]}]}}
        out = service.intel_units(intel)
        self.assertEqual(out['units'], 'fraction')
        self.assertAlmostEqual(out['gainers'][0]['change_pct'], 0.064)
        self.assertAlmostEqual(out['standouts'][0]['change_pct'], -0.034)
        self.assertAlmostEqual(out['overview']['groups'][0]['rows'][0]['change_pct'], -0.0062)
        self.assertAlmostEqual(out['overview']['groups'][0]['rows'][0]['premarket_change'], 0.003)  # #500: same units
        self.assertIsNone(out['overview']['groups'][0]['rows'][1]['change_pct'])
        self.assertIs(service.intel_units(out), out)  # never converted twice
        self.assertEqual(intel['gainers'][0]['change_pct'], 6.4)  # the job's value is not mutated
        slim = service.slim_intel(intel, 8, 8)
        self.assertEqual([r['symbol'] for r in slim['gainers']], ['MU', 'VNQ'])  # the held name stays, however thin

    def test_the_major_stocks_table_stays_in_the_job_and_out_of_every_desk_body(self):
        # 2026-10-24 (owner: serve only what is used): nothing reads the 100-row table; its standouts are served
        rows = [{'symbol': f'S{i}', 'price': 10.0 + i, 'change_pct': 1.5, 'volume_pace': 0.8, 'as_of': '2026-09-25T16:29:58Z'}
                for i in range(100)]
        intel = {'gainers': [{'symbol': 'MU', 'change_pct': 6.4, 'exchange': 'NASDAQ', 'listing': 'listed'}], 'big_names': rows,
                 'big_names_error': 'Timeout', 'standouts': rows[:1],
                 'listing': {'status': 'verified', 'as_of': '2026-09-25T13:00:00+00:00', 'dropped': 2, 'source': 'Alpaca /v2/assets'}}
        slim = service.slim_intel(intel, 8, 8)
        self.assertNotIn('big_names', slim)
        self.assertNotIn('big_names_error', slim)
        self.assertEqual(slim['standouts'], [rows[0] | {'change_pct': 0.015}])
        self.assertEqual((slim['gainers'][0]['exchange'], slim['gainers'][0]['listing'], slim['listing']['dropped']), ('NASDAQ', 'listed', 2))
        self.assertEqual((rows[0]['change_pct'], len(intel['big_names'])), (1.5, 100))  # the job's value is not mutated
        desk = service.light_desk({'intel': intel})  # /api/desk's projection
        self.assertNotIn('big_names', desk['intel'])
        self.assertEqual(service.intel_units(intel).get('big_names'), rows)  # the job's own view keeps the table as built

    def test_every_mover_projection_keeps_the_change_pair_fields(self):
        """#230: lab.desk.intel's change-pair fields reach /api/desk and /api/list rows as served; only change_pct is scaled."""
        from lab.desk import intel as intel_mod
        now = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)  # Monday 08:00 ET, pre-market
        stale = intel_mod.change_pair({'latestTrade': {'p': 212.0, 't': '2026-09-28T11:50:00Z'},
                                       'prevDailyBar': {'c': 200.0, 't': '2026-09-24T04:00:00Z'}}, now)
        self.assertEqual(stale['pair_status'], 'stale_reference')
        row = {'symbol': 'AAPL', 'price': 212.0, 'change_pct': 6.0, **stale}
        intel = {'standouts': [row], 'actives': [row], 'unusual': [row],
                 'gainers': [{'symbol': 'MU', 'change_pct': 6.4, **intel_mod.unverified_pair(now)}]}
        slim = service.light_desk({'intel': intel})['intel']
        for kind in ('standouts', 'actives', 'unusual'):
            self.assertEqual(slim[kind][0], row | {'change_pct': 0.06}, kind)
        self.assertEqual({k: slim['gainers'][0][k] for k in intel_mod.CHANGE_PAIR_FIELDS},
                         intel_mod.unverified_pair(now))
        listed = service.fraction_rows(intel['actives'])  # /api/list?kind=actives
        self.assertEqual({k: listed[0][k] for k in intel_mod.CHANGE_PAIR_FIELDS}, stale)

    def test_fixture_pulse_and_desk_recompute_now_and_the_hedge_from_the_saved_desk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            full = {'accounts': {'kalshi_demo': self.KALSHI, 'alpaca_positions': [], 'alpaca_strategy': {'cash': 5.0}}, 'hedge_job': self.HEDGE, 'plan': {'value': {}}}
            (root / 'desk.json').write_text(json.dumps(full))
            (root / 'pulse.json').write_text(json.dumps({'events': [{'id': 1}], 'totals': {'alpaca': {'equity': 1}}}))
            code, pulse = service.fixture_response(root, '/api/pulse', '')
            self.assertEqual(code, 200)
            self.assertEqual(pulse['events'], [{'id': 1}])
            # #538 B3: the pulse serves the "now" line's next actions only, and no hedge or Kalshi demo perps total
            self.assertEqual(set(pulse['now']), {'next'})
            self.assertFalse({'hedge', 'market_read'} & set(pulse))
            self.assertEqual(set(pulse['totals']), {'alpaca', 'perps'})
            self.assertIn('hedged with −167 BTC-perp', service.now_from_desk(full)['headline'])
            code, desk = service.fixture_response(root, '/api/desk', '')
            self.assertEqual((desk['hedge']['coins'][0]['coin'], desk['hedge']['coins'][0]['state']), ('BTC', 'hedged'))
            self.assertNotIn('hedge_job', desk)
            code, read = service.fixture_response(root, '/api/market_read', '')  # built offline from the saved desk
            # no score offline: the label is 'unknown', never a computed 'neutral' (#503 QA)
            self.assertEqual((code, read['regime']['label'], read['gauges']['vix']), (200, 'unknown', None))
            self.assertEqual(len(read['today']['leanings']), 9)


class MarketDataTests(unittest.TestCase):
    """Chart, quote and sparkline endpoints: strict inputs, JSON errors, caching, network mocked."""

    def setUp(self):
        import marketdata
        self.md = marketdata
        marketdata.clear_cache()
        self.calls = []
        self.responses = {'/v2/account': {'equity': '100000', 'last_equity': '100000'}}  # the snapshot /api/equity checks points against
        self.fail = None

        def fake(url, headers=None, timeout=10):
            self.calls.append((url, headers))
            if self.fail:
                raise self.fail
            for prefix in sorted(self.responses, key=len, reverse=True):  # the longest match: '/v2/account/portfolio/history' before '/v2/account'
                if prefix in url:
                    body = self.responses[prefix]
                    if isinstance(body, Exception):
                        raise body
                    return body
            raise AssertionError('unexpected url ' + url)
        self.patches = [patch.object(marketdata, 'fetch_json', fake),
                        patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': 'PKTEST', 'ALPACA_STRATEGY_SECRET': 'secret'})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.md.clear_cache()

    def test_rejects_bad_inputs_without_calling_upstream(self):
        for path, query, code in [('/api/bars', 'symbol=../etc&tf=1Hour', 'bad_symbol'), ('/api/bars', 'symbol=SPY&tf=2Hour', 'bad_timeframe'),
                                  ('/api/bars', 'symbol=SPY&limit=5', 'bad_limit'), ('/api/bars', 'symbol=SPY&limit=x', 'bad_limit'),
                                  ('/api/quotes', 'symbols=' + ','.join(['SPY'] * 61), 'bad_symbols'), ('/api/quotes', 'symbols=<b>', 'bad_symbol'),
                                  ('/api/kalshi/candles', 'ticker=KX FED', 'bad_ticker'), ('/api/kalshi/candles', 'ticker=KXFED-26OCT-H25&interval=5', 'bad_interval'),
                                  ('/api/kalshi/candles', 'ticker=KXFED-26OCT-H25&days=nan', 'bad_days'), ('/api/equity', 'period=10Y', 'bad_period')]:
            status, body = self.md.handle(path, query)
            self.assertEqual((status, body['error']), (400, code), (path, query))
        self.assertEqual(self.md.handle('/api/bars', 'a=1&' * 20)[0], 400)
        self.assertEqual(self.calls, [])

    def test_not_configured_without_alpaca_keys(self):
        with patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': '', 'ALPACA_STRATEGY_SECRET': ''}):
            status, body = self.md.handle('/api/quotes', 'symbols=BTC/USD')
        self.assertEqual((status, body['error']), (503, 'not_configured'))
        self.assertEqual(self.calls, [])

    def test_daily_bars_serve_the_average_true_range(self):
        rows = [{'t': f'2026-09-{d:02d}T04:00:00Z', 'o': 100, 'h': 102, 'l': 98, 'c': 100, 'v': 1} for d in range(1, 23)]
        rows[-1] = {**rows[-1], 'h': 110, 'l': 100, 'c': 108}  # the last true range: 110 - 100 = 10
        self.responses['/v2/stocks/bars'] = {'bars': {'AMAT': rows}}
        _, body = self.md.handle('/api/bars', 'symbol=AMAT&tf=1Day&limit=30')
        self.assertEqual(body['atr']['n'], 20)
        self.assertAlmostEqual(body['atr']['value'], (19 * 4 + 10) / 20)
        self.assertAlmostEqual(body['atr']['pct'], round((19 * 4 + 10) / 20 / 108, 5))
        self.assertIsNone(self.md.atr(rows[:5]))
        _, hourly = self.md.handle('/api/bars', 'symbol=AMAT&tf=1Hour&limit=30')
        self.assertNotIn('atr', hourly)

    def test_bars_sorted_ascending_and_cached(self):
        self.responses['/v1beta3/crypto/us/bars'] = {'bars': {'BTC/USD': [
            {'t': '2026-09-25T10:00:00Z', 'o': 2, 'h': 3, 'l': 1, 'c': 2.5, 'v': 7},
            {'t': '2026-09-25T09:00:00Z', 'o': 1, 'h': 2, 'l': 1, 'c': 2, 'v': 5}, {'t': 'bad'}]}}
        status, body = self.md.handle('/api/bars', 'symbol=btc/usd&tf=1Hour&limit=20')
        self.assertEqual(status, 200)
        self.assertEqual([b['c'] for b in body['bars']], [2, 2.5])
        self.assertIn('sort=desc', self.calls[0][0])
        self.assertEqual(self.calls[0][1]['APCA-API-KEY-ID'], 'PKTEST')
        self.md.handle('/api/bars', 'symbol=BTC/USD&tf=1Hour&limit=20')
        self.assertEqual(len(self.calls), 1)  # served from cache
        self.assertEqual((body['adjustment'], body['basis']), (None, 'price'))  # crypto: nothing to adjust
        self.responses['/v2/stocks/bars'] = {'bars': {'SPY': []}}
        _, spy = self.md.handle('/api/bars', 'symbol=SPY&tf=1Hour&limit=30')
        self.assertIn('feed=iex', self.calls[-1][0])
        # the served label matches the request: split-adjusted prices, dividends not added (Astra, #251)
        self.assertIn('adjustment=split', self.calls[-1][0])
        self.assertEqual((spy['adjustment'], spy['basis']), ('split', 'price'))
        # daily bars are the signals' (critique round 3, rank 18): SIP, split and dividend adjusted, ending 15 min back
        _, daily = self.md.handle('/api/bars', 'symbol=SPY&tf=1Day&limit=30')
        self.assertIn('feed=sip', self.calls[-1][0])
        self.assertIn('adjustment=all', self.calls[-1][0])
        self.assertIn('end=', self.calls[-1][0])
        self.assertEqual((daily['feed_id'], daily['adjustment'], daily['basis']), ('sip', 'all', 'total'))

    def test_quotes_use_crypto_mid_and_stock_last_trade(self):
        self.responses['/v1beta3/crypto/us/snapshots'] = {'snapshots': {'BTC/USD': {'latestQuote': {'bp': 99, 'ap': 101, 't': 'x'}, 'latestTrade': {'p': 90},
                                                                                     'prevDailyBar': {'c': 80}, 'dailyBar': {'h': 102, 'l': 79}}}}
        self.responses['/v2/stocks/snapshots'] = {'SPY': {'latestTrade': {'p': 110, 't': 'y'}, 'prevDailyBar': {'c': 100, 't': '2026-11-10T05:00:00Z'},
                                                         'dailyBar': {'c': 105, 't': '2026-11-11T05:00:00Z'}}}
        with patch.object(self.md, 'nyse_session', return_value={'state': 'closed', 'session': '2026-11-11'}):
            status, body = self.md.handle('/api/quotes', 'symbols=SPY,BTC/USD')
        self.assertEqual(status, 200)
        self.assertEqual(body['quotes']['BTC/USD']['price'], 100)
        self.assertAlmostEqual(body['quotes']['BTC/USD']['change_pct'], 0.25)
        self.assertAlmostEqual(body['quotes']['SPY']['change_pct'], 110 / 105 - 1)

    def test_stock_quote_moves_from_the_last_finished_session_not_the_one_before(self):
        # 2026-11-12 pre-market: prevDailyBar is Nov 10, two sessions back; the move is against the Nov 11 close (#2355)
        snap = {'latestTrade': {'p': 760.13, 't': '2026-11-11T21:13:05Z'}, 'prevDailyBar': {'c': 749.93, 't': '2026-11-10T05:00:00Z'},
                'dailyBar': {'c': 759.81, 't': '2026-11-11T05:00:00Z'}}
        with patch.object(self.md, 'nyse_session', return_value={'state': 'closed', 'session': '2026-11-11'}):
            q = self.md._quote(snap, False)
        self.assertEqual((q['prev_close'], q['prev_close_session'], q['market_open']), (759.81, '2026-11-11', False))
        self.assertAlmostEqual(q['change_pct'], 760.13 / 759.81 - 1)
        # while NYSE trades, today's dailyBar is the session being measured and prevDailyBar is the reference
        today = {**snap, 'dailyBar': {'c': 762.0, 't': '2026-11-12T05:00:00Z'}, 'prevDailyBar': {'c': 759.81, 't': '2026-11-11T05:00:00Z'}}
        with patch.object(self.md, 'nyse_session', return_value={'state': 'regular', 'session': '2026-11-12'}):
            q = self.md._quote(today, False)
        self.assertEqual((q['prev_close'], q['prev_close_session'], q['market_open']), (759.81, '2026-11-11', True))
        # no trade yet today: the snapshot's dailyBar is still yesterday's, and that is the reference
        with patch.object(self.md, 'nyse_session', return_value={'state': 'regular', 'session': '2026-11-12'}):
            self.assertEqual(self.md._quote(snap, False)['prev_close'], 759.81)
        # a calendar gap or bars that match no session leave the change unknown rather than wrong
        with patch.object(self.md, 'nyse_session', return_value=None):
            q = self.md._quote(snap, False)
        self.assertEqual((q['prev_close'], q['change_pct'], q['market_open']), (None, None, None))

    def test_upstream_failure_serves_stale_value_then_json_error(self):
        self.responses['/v2/stocks/snapshots'] = {'SPY': {'latestTrade': {'p': 1}}}
        self.assertEqual(self.md.handle('/api/quotes', 'symbols=SPY')[0], 200)
        key = ('quotes', ('SPY',))
        self.md._cache[key]['at'] -= 60  # expire it
        self.fail = urllib.error.URLError('down')
        status, body = self.md.handle('/api/quotes', 'symbols=SPY')
        self.assertEqual(status, 200)
        self.assertTrue(body['stale'])
        status, body = self.md.handle('/api/quotes', 'symbols=QQQ')
        self.assertEqual((status, body['error']), (502, 'upstream_error'))
        self.assertNotIn('secret', json.dumps(body))

    def test_kalshi_candles_parse_the_real_shape(self):
        self.responses['/markets/KXFED-26OCT-H25/candlesticks'] = {'candlesticks': [
            {'end_period_ts': 1790251200, 'price': {'close_dollars': '0.6800', 'open_dollars': '0.6600', 'high_dollars': '0.6900', 'low_dollars': '0.6600'},
             'yes_bid': {'close_dollars': '0.6700'}, 'yes_ask': {'close_dollars': '0.6800'}, 'volume_fp': '15468.92'},
            {'end_period_ts': 1790254800, 'price': {'close_dollars': None}, 'yes_bid': {'close_dollars': '0.6400'}, 'yes_ask': {'close_dollars': '0.6600'}, 'volume_fp': '0'},
            {'end_period_ts': 1790258400, 'price': {}, 'yes_bid': {'close_dollars': '0.0000'}, 'yes_ask': {'close_dollars': '1.0000'}}]}
        self.responses['/markets/KXFED-26OCT-H25'] = {'market': {'event_ticker': 'KXFED-26OCT', 'title': 'Fed <b>', 'status': 'active',
                                                                 'open_time': '2026-09-01T00:00:00Z', 'close_time': '2027-01-01T00:00:00Z'}}
        status, body = self.md.handle('/api/kalshi/candles', 'ticker=kxfed-26oct-h25')
        self.assertEqual(status, 200)
        self.assertEqual(body['series'], 'KXFED')
        self.assertEqual(body['interval'], 60)
        self.assertEqual([c['c'] for c in body['candles']], [0.68, 0.65])  # no trade: quote mid; empty book dropped
        self.assertFalse(body['candles'][1]['traded'])
        self.assertIn('/series/KXFED/markets/KXFED-26OCT-H25/candlesticks?', self.calls[-1][0])
        self.assertTrue(all('APCA' not in str(h) for _, h in self.calls))  # Kalshi calls carry no credentials

    def test_cache_is_bounded_by_entries_and_rows(self):
        with patch.object(self.md, 'MAX_ENTRIES', 3), patch.object(self.md, 'MAX_ROWS', 10):
            for i in range(5):
                self.md.cached(('k', i), 60, lambda: {'bars': [1, 2]})
            self.assertEqual(list(self.md._cache), [('k', 2), ('k', 3), ('k', 4)])  # oldest evicted first
            self.md.cached(('big',), 60, lambda: {'bars': list(range(9))})
            self.assertEqual(list(self.md._cache), [('big',)])  # rows cap: 9 rows leave no room for the others
            self.assertLessEqual(sum(e['rows'] for e in self.md._cache.values()), 10)

    def test_unknown_kalshi_ticker_is_404(self):
        self.fail = urllib.error.HTTPError('u', 404, 'nf', {}, None)
        status, body = self.md.handle('/api/kalshi/candles', 'ticker=KXNOPE-1')
        self.assertEqual((status, body['error']), (404, 'unknown_ticker'))

    def test_month_equity_requests_daily_bars_and_preserves_provider_points(self):
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [1, 2], 'equity': [100000, 100210], 'base_value': 100000}
        status, body = self.md.handle('/api/equity', 'period=1M')
        self.assertEqual(status, 200)
        self.assertEqual((body['period'], body['timeframe'], body['points']), ('1M', '1D', [[1, 100000.0], [2, 100210.0]]))
        history_url = next(url for url, _ in self.calls if '/portfolio/history?' in url)
        self.assertIn('period=1M&timeframe=1D&', history_url)

    def test_all_equity_reads_the_year_with_cashflow_and_marks_deposits_not_fees(self):
        stamps = [1791849600, 1791936000, 1792022400]
        self.responses['/v2/account/portfolio/history'] = {
            'timestamp': stamps, 'equity': [0, 100000, 102500], 'base_value': 100000,
            'cashflow': {'JNLC': [0, 0, 2000], 'FEE': [0, -1, -2], 'CSD': [0, 0, 0]}}
        status, body = self.md.handle('/api/equity', 'period=ALL')
        self.assertEqual(status, 200)
        history_url = next(url for url, _ in self.calls if '/portfolio/history?' in url)
        self.assertIn('period=1A&timeframe=1D&', history_url)
        self.assertIn('cashflow_types=ALL', history_url)
        self.assertEqual(body['period'], 'ALL')
        self.assertEqual(body['first_at'], '2026-10-14T00:00:00Z')  # the zero before funding is no bar
        self.assertEqual(body['markers'], [{'at': stamps[2], 'kind': 'cashflow', 'amount': 2000.0}])  # the fee is performance
        self.assertEqual(body['change'], 500.0)  # 102500 - 100000 - 2000

    def test_intraday_equity_asks_for_no_cashflow(self):
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [1, 2], 'equity': [100000, 100210], 'base_value': 100000}
        self.md.handle('/api/equity', 'period=1D')
        history_url = next(url for url, _ in self.calls if '/portfolio/history?' in url)
        self.assertNotIn('cashflow_types', history_url)

    def test_equity_drops_unfunded_and_bogus_points(self):
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [1, 2, 3, 4], 'equity': [0, 100000, 28.9, 100210], 'base_value': 100000}
        status, body = self.md.handle('/api/equity', '')
        self.assertEqual(body['points'], [[2, 100000.0], [4, 100210.0]])
        self.assertEqual(body['dropped_n'], 1)  # the P&L-sized 28.9 is a dropped value; the unfunded zero is just no data

    ALPACA_2X = Path(__file__).resolve().parents[2] / 'tests' / 'fixtures' / 'alpaca' / 'portfolio_history_2x.json'

    H1D, H1W = '/v2/account/portfolio/history?period=1D', '/v2/account/portfolio/history?period=1W'

    def test_equity_serves_the_1w_history_when_the_recorded_1d_is_2x(self):
        # Issue #69: since 2026-09-25 07:35 UTC Alpaca's 1D portfolio history booked the paper account's funding as
        # +$100,000 profit, so 285 of 289 points read ~$200k against a real ~$100k (recorded response, as sent). The
        # 1W history recorded at the same minute has the same timestamps at the real equity: the 1D curve comes from it.
        rec = json.loads(self.ALPACA_2X.read_text())
        bad, good, account = rec['history_1d_continuous'], rec['history_1w_continuous'], rec['account']
        self.responses.update({self.H1D: bad, self.H1W: good, '/v2/account': account})
        status, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual(status, 200)
        inflated = [t for t, v in zip(bad['timestamp'], bad['equity']) if v > 150_000]
        self.assertEqual((len(inflated), body['dropped_n']), (285, 285))  # the rejected 1D points are still counted
        self.assertEqual((body['source'], body['timeframe'], body['fallback']), ('1W-fallback', '15Min', {'source': '1W', 'dropped_n': 0}))
        week = dict(zip(good['timestamp'], good['equity']))
        start = bad['timestamp'][0]
        self.assertEqual(body['points'], [[t, v] for t, v in zip(good['timestamp'], good['equity']) if v and t >= start])
        self.assertTrue(all(week[t] == v for t, v in body['points']))  # the 1W values as sent, never rescaled
        self.assertTrue(start <= body['points'][0][0] and body['points'][-1][0] - body['points'][0][0] <= 86400)  # the 1D window's 24 h
        self.assertEqual(body['points'][-1], [bad['timestamp'][-1], 100035.2])
        self.assertEqual(body['guard'], {'reference': 100000.0, 'source': 'account_last_equity', 'band': [0.5, 1.5]})
        self.assertEqual([u.split('/v2/')[1].split('&')[0] for u, _ in self.calls],
                         ['account/portfolio/history?period=1D', 'account', 'account/portfolio/history?period=1W'])  # GETs only
        # Through the service the curve is anchored on the header's account read.
        as_of = datetime(2026, 9, 26, 7, 17, tzinfo=timezone.utc)
        snap = {'status': 'current', 'asOf': as_of.isoformat(), 'equity': 99989.74, 'lastEquity': 100000.0}
        with patch.dict(service.JOBS['account'], value={'account': snap}, error=None):
            _, served = service.market_response('/api/equity', 'period=1D')
        self.assertEqual(served['points'][-1], [int(as_of.timestamp()), 99989.74])
        self.assertEqual(len(served['points']), len(body['points']) + 1)
        self.assertTrue(all(50_000 <= v <= 150_000 for _, v in served['points']))
        self.assertEqual((served['source'], served['dropped_n']), ('1W-fallback', 285))

    def test_equity_serves_what_survives_when_the_1w_fallback_is_bad_too_or_fails(self):
        rec = json.loads(self.ALPACA_2X.read_text())
        bad, good = rec['history_1d_continuous'], rec['history_1w_continuous']
        before = [[t, 100000.0] for t in bad['timestamp'][:4]]  # 07:15-07:30 on 09-25, before the jump
        week_2x = {**good, 'equity': [v + 100000.0 if v else v for v in good['equity']]}  # a 1W history as wrong as the 1D one
        self.responses.update({self.H1D: bad, self.H1W: week_2x, '/v2/account': rec['account']})
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['source'], body['points'], body['dropped_n'], body['timeframe']), ('history', before, 285, '5Min'))
        in_window = [v for t, v in zip(good['timestamp'], good['equity']) if v and t >= bad['timestamp'][0]]
        self.assertEqual(body['fallback'], {'source': '1W', 'dropped_n': len(in_window), 'rejected': True})
        self.md.clear_cache()
        self.responses[self.H1W] = urllib.error.URLError('down')  # the fallback read fails: the guarded 1D history is served
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['source'], body['points'], body['dropped_n'], body['fallback']),
                         ('history', before, 285, {'source': '1W', 'error': 'URLError'}))
        self.md.clear_cache()
        self.responses[self.H1D] = good  # a good 1D history never reads the 1W one
        self.calls.clear()
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['source'], body['dropped_n'], 'fallback' in body), ('history', 0, False))
        self.assertEqual(len(self.calls), 2)

    def test_equity_keeps_a_good_recorded_history_whole(self):
        # The 1W history recorded at the same minute carries the same timestamps at the real equity: nothing is dropped.
        rec = json.loads(self.ALPACA_2X.read_text())
        good = rec['history_1w_continuous']
        self.responses.update({self.H1W: good, '/v2/account': rec['account']})
        _, body = self.md.handle('/api/equity', 'period=1W')
        self.assertEqual(body['dropped_n'], 0)
        self.assertEqual(body['points'], [[t, v] for t, v in zip(good['timestamp'], good['equity']) if v])
        self.assertEqual(body['points'][-1], [good['timestamp'][-1], 100035.2])
        self.assertEqual((body['source'], 'fallback' in body), ('history', False))

    def test_equity_guard_falls_back_to_the_history_base_then_to_nothing(self):
        rec = json.loads(self.ALPACA_2X.read_text())
        self.responses['/v2/account/portfolio/history'] = rec['history_1d_continuous']
        self.responses['/v2/account'] = urllib.error.URLError('down')  # the snapshot read fails: the chart does not
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['dropped_n'], body['guard']['source'], len(body['points'])), (285, 'history_base_value', 4))
        self.md.clear_cache()
        self.responses['/v2/account'] = {'equity': '101000', 'last_equity': '0'}  # before the first close: current equity
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['guard']['reference'], body['guard']['source'], body['dropped_n']), (101000.0, 'account_equity', 285))
        self.md.clear_cache()
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [1, 2, 3], 'equity': [0, 100000, 250000], 'base_value': None}
        self.responses['/v2/account'] = urllib.error.URLError('down')
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['points'], body['dropped_n'], body['guard']['reference']), ([[2, 100000.0], [3, 250000.0]], 0, None))  # no reference: nothing judged

    # QA (#70): the edges of the account-snapshot guard and its 1W fallback.

    def test_qa_equity_guard_keeps_real_moves_inside_the_band_and_counts_only_what_is_outside(self):
        # A big but real move inside 0.5-1.5x last_equity is drawn as sent, both band edges included. Just outside and
        # negative values are dropped and counted; zero, None, NaN, junk and non-numeric timestamps are "no data".
        ts = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 'x']
        eq = [0, None, 'nan', 'junk', 100000, 60000, 145000, 50000, 150000, 49999.99, 150000.01, -100000, 100000, 100000]
        self.responses[self.H1W] = {'timestamp': ts, 'equity': eq, 'base_value': 100000}
        _, body = self.md.handle('/api/equity', 'period=1W')
        self.assertEqual(body['points'], [[5, 100000.0], [6, 60000.0], [7, 145000.0], [8, 50000.0], [9, 150000.0], [13, 100000.0]])
        self.assertEqual(body['dropped_n'], 3)
        self.assertEqual((body['source'], 'fallback' in body, len(self.calls)), ('history', False, 2))  # no fallback outside 1D

    def test_qa_equity_a_real_crash_is_a_counted_gap_and_the_curve_still_ends_at_the_account(self):
        # A judgement call pinned as a test: a real -60% day is outside the band, so its points are dropped (never
        # rescaled), the 1W history shows the same crash and is rejected too, and through the service the curve still
        # ends at the header's real equity, so the loss is on the chart and the gap is counted.
        t0 = 1790320500
        self.responses.update({
            self.H1D: {'timestamp': [t0 + 300 * i for i in range(10)], 'base_value': 100000,
                       'equity': [100000, 99000, 98000, 60000, 45000, 40000, 40000, 40000, 40000, 40000]},
            self.H1W: {'timestamp': [t0 - 900] + [t0 + 900 * i for i in range(4)], 'base_value': 100000,
                       'equity': [10000, 100000, 45000, 40000, 40000]},
            '/v2/account': {'equity': '40000', 'last_equity': '100000'}})
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual(body['points'], [[t0, 100000.0], [t0 + 300, 99000.0], [t0 + 600, 98000.0], [t0 + 900, 60000.0]])
        self.assertEqual((body['source'], body['dropped_n']), ('history', 6))
        self.assertEqual(body['fallback'], {'source': '1W', 'dropped_n': 3, 'rejected': True})  # the point before the 1D window is not judged
        as_of = datetime.fromtimestamp(t0 + 3000, timezone.utc)
        snap = {'status': 'current', 'asOf': as_of.isoformat(), 'equity': 40000.0, 'lastEquity': 100000.0}
        with patch.dict(service.JOBS['account'], value={'account': snap}, error=None):
            _, served = service.market_response('/api/equity', 'period=1D')
        self.assertEqual(served['points'][-1], [t0 + 3000, 40000.0])
        self.assertEqual((served['day_change'], served['dropped_n']), (-60000.0, 6))

    def test_qa_equity_reference_without_last_equity_or_with_a_junk_or_failing_account(self):
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [1, 2, 3], 'equity': [100000, 100500, 300000], 'base_value': 100000}
        forbidden = urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/account', 403, 'Forbidden', {}, None)
        for account, ref, source in [({'equity': '100400'}, 100400.0, 'account_equity'),  # no last_equity key at all
                                     ({'equity': None, 'last_equity': None}, 100000.0, 'history_base_value'),
                                     ({'equity': '-5', 'last_equity': 'nan'}, 100000.0, 'history_base_value'),
                                     (['not', 'a', 'dict'], 100000.0, 'history_base_value'),
                                     (forbidden, 100000.0, 'history_base_value'),
                                     (TimeoutError('slow'), 100000.0, 'history_base_value')]:
            self.md.clear_cache()
            self.responses['/v2/account'] = account
            status, body = self.md.handle('/api/equity', 'period=1W')
            self.assertEqual(status, 200, account)
            self.assertEqual((body['guard']['reference'], body['guard']['source']), (ref, source), account)
            self.assertEqual((body['points'], body['dropped_n']), ([[1, 100000.0], [2, 100500.0]], 1), account)

    def test_qa_equity_1d_fallback_thresholds(self):
        t0 = 1790320500
        day = [t0 + 300 * i for i in range(4)]
        # Exactly half of the 1D points dropped: a counted gap, no 1W read.
        self.responses[self.H1D] = {'timestamp': day, 'equity': [100000, 100100, 200000, 200100], 'base_value': 100000}
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['dropped_n'], len(body['points']), 'fallback' in body, len(self.calls)), (2, 2, False, 2))
        # More than half dropped, and exactly half of the 1W points in the window dropped: the 1W points are served
        # (the check is "at most half"), and fallback.dropped_n says the 1W curve has its own gap.
        self.md.clear_cache()
        self.responses[self.H1D] = {'timestamp': day, 'equity': [100000, 200000, 200000, 200100], 'base_value': 100000}
        self.responses[self.H1W] = {'timestamp': [t0 - 900, t0, t0 + 900, t0 + 1800, t0 + 2700], 'base_value': 100000,
                                    'equity': [300000, 100000, 200000, 100100, 200100]}
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['source'], body['points'], body['dropped_n']), ('1W-fallback', [[t0, 100000.0], [t0 + 1800, 100100.0]], 3))
        self.assertEqual(body['fallback'], {'source': '1W', 'dropped_n': 2})
        # A 1W history with nothing inside the 1D window is rejected, not served empty.
        self.md.clear_cache()
        self.responses[self.H1W] = {'timestamp': [t0 - 1800, t0 - 900], 'equity': [100000, 100000], 'base_value': 100000}
        _, body = self.md.handle('/api/equity', 'period=1D')
        self.assertEqual((body['source'], body['points'], body['fallback']), ('history', [[t0, 100000.0]], {'source': '1W', 'dropped_n': 0, 'rejected': True}))
        # Other periods never read a fallback, however much is dropped.
        self.md.clear_cache()
        self.calls.clear()
        self.responses[self.H1W] = {'timestamp': day, 'equity': [100000, 200000, 200000, 200100], 'base_value': 100000}
        _, body = self.md.handle('/api/equity', 'period=1W')
        self.assertEqual((body['source'], body['dropped_n'], 'fallback' in body, len(self.calls)), ('history', 3, False, 2))

    def test_qa_equity_account_and_1w_reads_are_cached_with_the_curve(self):
        # The extra /v2/account and 1W reads happen once per 1-minute cache miss of the period, not per request.
        rec = json.loads(self.ALPACA_2X.read_text())
        self.responses.update({self.H1D: rec['history_1d_continuous'], self.H1W: rec['history_1w_continuous'], '/v2/account': rec['account']})
        first = self.md.handle('/api/equity', 'period=1D')[1]
        self.assertEqual((first['source'], len(self.calls)), ('1W-fallback', 3))
        for _ in range(5):
            self.assertEqual(self.md.handle('/api/equity', 'period=1D')[1], first)
        self.assertEqual(len(self.calls), 3)
        now = self.md.time.time()
        with patch.object(self.md.time, 'time', return_value=now + 61):
            self.md.handle('/api/equity', 'period=1D')
        self.assertEqual(len(self.calls), 6)  # past the minute: one refresh of all three
        # A failing 1D history costs one call, not the account or 1W reads, and is remembered for ERROR_TTL.
        self.md.clear_cache()
        self.calls.clear()
        self.responses[self.H1D] = urllib.error.URLError('down')
        for _ in range(3):
            self.assertEqual(self.md.handle('/api/equity', 'period=1D')[0], 502)
        self.assertEqual(len(self.calls), 1)

    def test_today_equity_is_anchored_on_the_account_the_header_shows(self):
        # 2026-09-25: the 1D chart ended at $99,870 (a lagging 5-minute bucket) against a history base of $99,999.58, so it
        # read -$129.58 while the header read -$208 (account equity $99,792 vs last_equity $100,000) at the same minute.
        as_of = datetime(2026, 9, 25, 14, 0, 30, tzinfo=timezone.utc)
        ts = int(as_of.timestamp())
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [ts - 600, ts - 300, ts + 30], 'equity': [99950.0, 99870.0, 99860.0],
                                                           'base_value': 99999.58}
        account = {'status': 'current', 'asOf': as_of.isoformat(), 'equity': 99792.0, 'lastEquity': 100000.0, 'dayChangeUSD': -208.0}
        with patch.dict(service.JOBS['account'], value={'account': account}):
            status, body = service.market_response('/api/equity', 'period=1D')
            _, week = service.market_response('/api/equity', 'period=1W')
        self.assertEqual(status, 200)
        self.assertEqual(body['points'], [[ts - 600, 99950.0], [ts - 300, 99870.0], [ts, 99792.0]])  # ends where the header is
        self.assertEqual((body['base_value'], body['history_base_value']), (100000.0, 99999.58))
        self.assertEqual(body['points'][-1][1] - body['base_value'], account['dayChangeUSD'])
        self.assertEqual(body['day_change'], account['dayChangeUSD'])
        self.assertEqual(self.md.handle('/api/equity', 'period=1D')[1]['base_value'], 99999.58)  # the cached history is untouched
        self.assertNotIn('anchor', week)  # only "today" is re-based
        with patch.dict(service.JOBS['account'], value=None):
            self.assertEqual(service.market_response('/api/equity', '')[1]['base_value'], 99999.58)  # no account read: as served

    def test_qa_today_equity_is_not_anchored_after_a_failed_account_run_or_past_the_lag(self):
        # QA re-verify (backend/plan-fields): market_response passes the account job's error to anchor_equity, and the
        # 10-minute lag is inclusive (a point exactly ANCHOR_MAX_LAG newer is replaced; one second more keeps the history).
        as_of = datetime(2026, 9, 25, 14, 0, 30, tzinfo=timezone.utc)
        ts = int(as_of.timestamp())
        good = {'status': 'current', 'asOf': as_of.isoformat(), 'equity': 99792.0, 'lastEquity': 100000.0}
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [ts - 300], 'equity': [99870.0], 'base_value': 99999.58}
        with patch.dict(service.JOBS['account'], value={'account': good}, error='AlpacaError: 500'):
            _, failed = service.market_response('/api/equity', 'period=1D')
        with patch.dict(service.JOBS['account'], value={'account': good}, error=None):
            _, ok = service.market_response('/api/equity', 'period=1D')
        self.assertNotIn('anchor', failed)
        self.assertEqual((failed['base_value'], failed['points']), (99999.58, [[ts - 300, 99870.0]]))
        self.assertEqual((ok['base_value'], ok['points'][-1]), (100000.0, [ts, 99792.0]))
        for lag, anchored in ((service.ANCHOR_MAX_LAG, True), (service.ANCHOR_MAX_LAG + 1, False)):
            body = {'period': '1D', 'points': [[ts - 300, 99870.0], [ts + lag, 99500.0]], 'base_value': 99999.58}
            out = service.anchor_equity(body, good)
            self.assertEqual('anchor' in out, anchored, lag)
            self.assertEqual(out['points'][-1], [ts, 99792.0] if anchored else [ts + lag, 99500.0])

    def test_today_equity_is_anchored_only_on_a_current_real_account_read(self):
        # QA (backend/plan-fields): the anchor may only ever be the Alpaca strategy paper account's own read. A stale or
        # errored read, a read without the prior close, or any other number in the account job (a simulation) never
        # re-bases the curve.
        as_of = datetime(2026, 9, 25, 14, 0, 30, tzinfo=timezone.utc)
        ts = int(as_of.timestamp())
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [ts - 300], 'equity': [99870.0], 'base_value': 99999.58}
        good = {'status': 'current', 'asOf': as_of.isoformat(), 'equity': 99792.0, 'lastEquity': 100000.0, 'paper': True}
        for value in ({'account': {**good, 'status': 'stale'}}, {'account': {**good, 'lastEquity': None}},
                      {'account': {**good, 'lastEquity': 0}}, {'account': {**good, 'equity': None}}, {'account': {**good, 'asOf': None}},
                      {'account': None}, {'paper_book': {'equity': 1_000_000.0, 'last_equity': 900_000.0}}, {}):
            with patch.dict(service.JOBS['account'], value=value):
                status, body = service.market_response('/api/equity', 'period=1D')
            self.assertEqual((status, body['base_value'], body['points']), (200, 99999.58, [[ts - 300, 99870.0]]), value)
            self.assertNotIn('anchor', body)
        self.md.clear_cache()
        self.responses['/v2/account/portfolio/history'] = {'timestamp': [], 'equity': [], 'base_value': None}
        with patch.dict(service.JOBS['account'], value={'account': good}):
            _, first = service.market_response('/api/equity', 'period=1D')  # before the history has a bucket
        self.assertEqual((first['points'], first['base_value'], first['day_change']), ([[ts, 99792.0]], 100000.0, -208.0))
        self.assertEqual(first['anchor']['equity'], good['equity'])
        with patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': '', 'ALPACA_STRATEGY_SECRET': ''}), \
                patch.dict(service.JOBS['account'], value={'account': good}):
            status, body = service.market_response('/api/equity', 'period=1D')
        self.assertEqual((status, body['error']), (503, 'not_configured'))  # an error is passed through untouched
        self.assertNotIn('points', body)

    def test_routes_through_the_http_handler(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            with patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD}):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(base + '/api/bars?symbol=SPY')
                self.assertEqual(e.exception.code, 401)  # market data sits behind the same auth
                req = urllib.request.Request(base + '/api/bars?symbol=..%2F', headers={'Authorization': AUTH})
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(req)
                self.assertEqual((e.exception.code, json.loads(e.exception.read())['error']), (400, 'bad_symbol'))
                # #16: the trader room is the terminal at /, with every module it imports; v1's screens are gone.
                for path in ('/vendor/lightweight-charts.js', '/style.css', '/v2.css', '/v2.js', '/v2-model.js', '/v2-views.js', '/v2-charts.js',
                             '/v2-ui.js', '/v2-markets.js', '/v2-execution.js', '/v2-research.js', '/markdown.js', '/wiki.js',
                             '/desk.css', '/desk-model.js', '/desk-view.js', '/charts.js', '/market.js', '/lab-view.js', '/lists.js', '/names.js', '/units.js',
                             '/settings.js', '/request.js', '/motion.js', '/terms.js'):
                    with urllib.request.urlopen(urllib.request.Request(base + path, headers={'Authorization': AUTH})) as r:
                        self.assertEqual(r.status, 200, path)
                        self.assertEqual(r.read(), (service.STATIC / service.Handler.FILES[path][0]).read_bytes())
                with urllib.request.urlopen(urllib.request.Request(base + '/', headers={'Authorization': AUTH})) as r:
                    page = r.read().decode()
                self.assertIn('<script src="/v2.js" type="module">', page)
                self.assertNotIn('desk.js', page)
                for f in re.findall(r'(?:src|href)="(/[^"#]+)"', page):  # the Account link is auth's /login page (#510)
                    self.assertTrue(f in service.Handler.FILES or f in service.auth.PUBLIC_FILES or f in service.INTRO_FILES,
                                    f'/ loads {f}, which the service does not serve')
                    if f in service.INTRO_FILES:  # the icon is the intro's file, served to anyone (#3615): fetch it as the page does
                        with urllib.request.urlopen(urllib.request.Request(base + f, headers={'Authorization': AUTH})) as r:
                            self.assertEqual(r.status, 200, f)
                for gone in ('/desk.js', '/book.js', '/brief.js', '/intel.js', '/live.js', '/stream.js', '/strategies-view.js', '/svgchart.js',
                             '/research-map.js'):
                    with self.assertRaises(urllib.error.HTTPError) as e:
                        urllib.request.urlopen(urllib.request.Request(base + gone, headers={'Authorization': AUTH}))
                    self.assertEqual(e.exception.code, 404, gone)
                # Old links survive: /v2.html redirects to / (302, so a rollback is not cached), after the same auth;
                # without it, to the sign-in page (#510).
                def raw(path, headers):
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
                    try:
                        conn.request('GET', path, headers=headers)
                        resp = conn.getresponse(); resp.read()
                        return resp.status, resp.getheader('Location')
                    finally:
                        conn.close()
                self.assertEqual(raw('/v2.html', {'Authorization': AUTH}), (302, '/'))
                self.assertEqual(raw('/v2.html', {}), (303, '/login'))
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_terminal_pages_leak_nothing_without_the_dashboard_password(self):
        """QA (#16): / is now the whole trader room and /v2.html a redirect. Without the dashboard login, both
        answer the same empty 303 to the fixed /login (#510; before, a bare 401 with a Basic challenge), a module or
        an unknown path a bare 401 (no page, no module list), never a WWW-Authenticate challenge, and the analyst's
        API token does not open them either: it reads /api/* only. The redirect itself carries no body and is never
        cached."""
        server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        token = 't' * 40
        wrong = 'Basic ' + base64.b64encode(b'desk:not-the-password').decode()

        def get(path, headers):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                conn.request('GET', path, headers=headers)
                resp = conn.getresponse()
                return resp.status, dict((k.lower(), v) for k, v in resp.getheaders()), resp.read()
            finally:
                conn.close()
        try:
            with patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'DESK_ANALYST_TOKEN': token}), \
                    patch.object(service, 'DEV', False):
                for path in ('/v2.html', '/v2.js', '/index.html'):
                    for label, headers in (('no credentials', {}), ('wrong password', {'Authorization': wrong}),
                                           ('analyst token', {'Authorization': 'Bearer ' + token})):
                        status, head, body = get(path, headers)
                        if path == '/v2.html':
                            self.assertEqual((status, head.get('location'), body), (303, '/login', b''), f'{path} with {label}')
                        else:
                            self.assertEqual(status, 401, f'{path} with {label}')
                            self.assertEqual(json.loads(body), {'error': 'authentication_required'}, f'{path} with {label}')
                            self.assertNotIn('location', head, f'{path} with {label}')
                        self.assertNotIn('www-authenticate', head, f'{path} with {label}')
                        self.assertEqual(head.get('cache-control'), 'no-store')
                        for leak in (b'<html', b'<script', b'.js', b'Trader room'):
                            self.assertNotIn(leak, body, f'{path} with {label}')
                # The analyst token still reads the API it is meant for (the playbook's routes), and nothing else changed.
                status, _, _ = get('/api/nope', {'Authorization': 'Bearer ' + token})
                self.assertEqual(status, 404)
                status, head, body = get('/v2.html', {'Authorization': AUTH})
                self.assertEqual((status, head.get('location'), body), (302, '/', b''))
                self.assertEqual(head.get('cache-control'), 'no-store')
                # The fragment is the browser's; the server only ever sends '/', so no path or query is reflected.
                status, head, _ = get('/v2.html#alpha', {'Authorization': AUTH})
                self.assertEqual((status, head.get('location')), (302, '/'))
        finally:
            server.shutdown(); server.server_close(); thread.join()


class PerpsUiContractTests(unittest.TestCase):
    """QA (frontend/perps-okx-ui): the field names the terminal reads from the perps payloads, pinned against what the
    backend emits. ``lab.trading.perps.cycle`` runs through the recorded-OKX harness of ``tests/trading/test_perps.py`` (real ccxt
    parsing), and its result goes through ``hedge_job``, ``perps_account``, ``okx_perps_totals`` and ``pulse`` as in
    production. The terminal reads these shapes in ``terminal/static/v2-model.js`` (``okxToday`` for the OKX demo chip,
    ``allPositions`` for its positions). The field sets below are the ones the v1 screens read; v1 was removed in #16
    and the fields stay pinned until a later cleanup decides which the backend may drop."""
    UI_ACCOUNT = {'venue', 'env', 'label', 'mode', 'equity_budget', 'budget_setting', 'equity', 'total_equity', 'available',
                  'margin_used', 'leverage', 'at', 'positions'}
    UI_POSITION = {'venue', 'ticker', 'coin', 'name', 'side', 'contracts', 'coins', 'entry_price', 'mark', 'notional', 'pnl',
                   'margin', 'leverage', 'label'}
    UI_TOTALS = {'venue', 'env', 'label', 'equity_budget', 'equity', 'open_pl'}

    def cycle(self, env, balance=None):
        from tests.trading import test_perps as tp
        h = tp.OkxCycle('test_refusals')  # its recorded-OKX fixture, driven by hand (not collected here)
        h.setUp()
        try:
            with patch.dict(os.environ, env):
                h.http.positions = tp.REC['synthetic']['positions_held']
                if balance:
                    h.http.balance = balance
                return h.run_cycle({'BTC-USD': 0.021})
        finally:
            h.tearDown()

    def job(self, result):
        from lab.trading import perps
        from lab.predmarkets import kalshi_perps
        from lab.core import activity
        with patch.object(perps, 'cycle', lambda execute, log=None: result), \
                patch.object(kalshi_perps, 'unwind_cycle', lambda execute: {'status': 'flat', 'venue': kalshi_perps.VENUE, 'trades': []}), \
                patch.object(kalshi_perps, 'trading_enabled', lambda: False), \
                patch.object(activity, 'log', lambda *a, **k: None), patch.dict(os.environ, {'KALSHI_HEDGE': '1'}):
            service._HEDGE_LOGGED.clear()
            return service.hedge_job()

    def test_account_totals_and_pulse_rows_carry_the_fields_the_terminal_reads(self):
        for env, mode in (({'OKX_PERPS_TRADE': '1'}, 'trading'), ({'OKX_PERPS_TRADE': '0'}, 'dry-run')):
            value = self.job(self.cycle(env))
            jobs = {'value': value, 'at': '2026-09-25T20:00:00+00:00', 'error': None}
            acct = service.perps_account(jobs)
            self.assertLessEqual(self.UI_ACCOUNT, set(acct), mode)
            self.assertEqual((acct['venue'], acct['env'], acct['mode']), ('okx_demo', 'demo', mode))
            self.assertNotIn('status', acct)  # the UI reads a present `status` other than 'ok' as "did not reach the account"
            self.assertEqual(len(acct['positions']), 2)
            for p in acct['positions']:
                self.assertLessEqual(self.UI_POSITION, set(p))
                self.assertIn(p['side'], ('LONG', 'SHORT'))
                self.assertIn('not evidence', p['label'])
            totals = service.okx_perps_totals(acct)
            self.assertLessEqual(self.UI_TOTALS, set(totals))
            self.assertNotIn('error', totals)
            from lab.core import activity
            with patch.dict(service.JOBS['hedge'], jobs), patch.dict(service.JOBS['kalshi'], value=None, at=None, error=None), \
                    patch.object(activity, 'recent', lambda *a, **k: []):
                pulse = service.pulse()
            rows = [r for r in pulse['positions'] if r['venue'] == 'okx_demo']
            # The pulse's perp rows carry the account position's `ticker` as their `symbol`.
            self.assertEqual(sorted(r['symbol'] for r in rows), sorted(p['ticker'] for p in acct['positions']))
            self.assertTrue(all(r['asset_class'] == 'perp' and 'open_pl' in r for r in rows))
            self.assertEqual(pulse['totals']['perps']['venue'], 'okx_demo')
            self.assertEqual(service.hedge_view(jobs['value'], None)['venue'], 'okx_demo')  # the desk's hedge (#538 B3)

    def test_accounts_perps_shapes_when_the_job_does_not_read_the_account(self):
        # Pins the failure shapes. Keys not set and an unreadable USDT balance come back as the cycle's own `account`
        # ({error}, no `at`, no `status`): the OKX chip (v2-model.js okxToday) then shows no figures and "source failed".
        import types
        from lab.trading import perps
        notcfg = perps.cycle(execute=True, okx=types.SimpleNamespace(id='okx', configured=False), exposure_fn=lambda now: ({}, set(), None))
        acct = service.perps_account({'value': self.job(notcfg), 'at': '2026-09-25T20:00:00+00:00', 'error': None})
        self.assertEqual(acct, {'venue': 'okx_demo', 'env': 'demo', 'error': 'OKX demo keys not set', 'positions': []})
        skipped = self.cycle({'OKX_PERPS_TRADE': '1'}, balance={'code': '0', 'msg': '', 'data': [{'totalEq': '103000', 'details': []}]})
        acct = service.perps_account({'value': self.job(skipped), 'at': '2026-09-25T20:00:00+00:00', 'error': None})
        self.assertEqual(acct, {'venue': 'okx_demo', 'env': 'demo', 'error': 'USDT equity unavailable', 'positions': []})
        self.assertEqual(service.okx_perps_totals(acct)['error'], 'USDT equity unavailable')
        # A raised hedge run: `error` + `at` (the failure time), the UI's "source failed".
        failed = service.perps_account({'value': {'account': {'equity': 5000.0}}, 'at': '2026-09-25T20:00:00+00:00', 'error': 'RequestTimeout: okx'})
        self.assertEqual(set(failed), {'venue', 'env', 'error', 'failed_at', 'positions'})
        # The Kalshi rollback: `status: 'off'` with the reason.
        off = service.perps_account({'value': {'status': 'ok', 'venue': 'kalshi_demo_perps', 'trades': []}, 'at': None, 'error': None})
        self.assertEqual((off['status'], off['error']), ('off', 'hedge rolled back to Kalshi demo perps'))


class FailedReadQATests(unittest.TestCase):
    """QA (PR #79, #31/#4/#5, AGENTS.md): after a failed read nothing shows stale figures as current, end to end
    through /api/desk (v2 accounts, book, alphas, hedge), /api/pulse (totals, positions), the "now" line, the brief and the
    fixture routes; and after the next good read everything returns. (#538 B3: the pulse no longer carries the hedge or
    the "now" line's prose; ``read`` computes that line under the same jobs as ``self.now``.)"""
    setUp, tearDown, status = ServiceTests.setUp, ServiceTests.tearDown, ServiceTests.status
    ENV = {'KALSHI_HEDGE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_VENUE': 'okx'}
    T_OK, T_FAIL, T_BACK = '2026-09-26T13:00:00+00:00', '2026-09-26T13:05:00+00:00', '2026-09-26T13:06:00+00:00'
    OKX = {'venue': 'okx_demo', 'env': 'demo', 'at': T_OK, 'equity': 1000.0, 'equity_budget': 1000.0, 'label': 'OKX demo: demo fills, not evidence of an edge',
           'positions': [{'venue': 'okx_demo', 'ticker': 'BTC-USDT-SWAP', 'coin': 'BTC', 'side': 'SHORT', 'contracts': 2.0, 'coins': -0.02,
                          'entry_price': 84000.0, 'mark': 84000.0, 'notional': 1680.0, 'pnl': 0.5}]}
    HEDGE = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {'BTC-USD': 0.02}, 'mirror': {}, 'spots': {'BTC-USD': 84000.0}, 'account': OKX,
             'trades': [{'venue': 'okx_demo', 'ticker': 'BTC-USDT-SWAP', 'side': 'sell', 'target': -2.0, 'exposure_coins': 0.02, 'status': 'filled'}]}
    KALSHI = {'at': T_OK, 'balance': {'total_usd': 900.0}, 'resting_orders': [{'ticker': 'KXBTCD-26SEP2617-T85999.99'}],
              'recent_fills': [{'ticker': 'KXBTCD-26SEP2617-T84999.99', 'at': T_OK}],
              'positions': [{'ticker': 'KXBTCD-26SEP2617-T84999.99', 'name': 'BTC bet', 'pnl': 1.25, 'close_time': '2026-09-26T21:00:00Z'}]}

    def jobs(self, hedge_error=None, hedge_at=None, kalshi_error=None, kalshi_at=None, venues=None, venues_error=None, venues_at=None):
        from lab.desk import alphas, book
        return [patch.dict(os.environ, self.ENV), patch.object(book, 'HISTORY_DIR', Path(self.dir.name) / 'venue_equity'),
                patch.dict(service.JOBS['hedge'], value=self.HEDGE, at=hedge_at or self.T_OK, error=hedge_error),
                patch.dict(service.JOBS['kalshi'], value=self.KALSHI, at=kalshi_at or self.T_OK, error=kalshi_error),
                patch.dict(service.JOBS['venue_accounts'], value=venues, at=venues_at or (self.T_OK if venues else None), error=venues_error),
                patch.dict(service.JOBS['account'], value=None, at=None, error=None),
                patch.object(alphas, 'sleeve_specs', return_value={})]

    def read(self, **kw):
        from contextlib import ExitStack
        # Narrative day labels belong to these fixed records, not the wall-clock test date.
        compose = service.compose_now
        def at_fixture_time(*args, **kwargs):
            return compose(*args[:6], **{**kwargs, 'now': datetime.fromisoformat(self.T_BACK)})
        with ExitStack() as stack:
            stack.enter_context(patch.object(service, 'compose_now', side_effect=at_fixture_time))
            for p in self.jobs(**kw):
                stack.enter_context(p)
            code_d, desk = self.status('/api/desk', headers={'Authorization': AUTH})
            code_p, pulse = self.status('/api/pulse', headers={'Authorization': AUTH})
            self.now = service.now_text()
        self.assertEqual((code_d, code_p), (200, 200))
        self.assertFalse({'hedge', 'market_read'} & set(pulse))
        self.assertEqual(pulse['now'], {'next': self.now['next']})
        return desk, pulse

    @staticmethod
    def overlay(desk):
        return {a['id']: a for a in desk['alphas'] or []}.get('kalshi-hedge')

    def test_a_failed_hedge_run_shows_nothing_from_the_last_good_run_and_the_next_good_run_restores_it(self):
        desk, pulse = self.read(hedge_error='NetworkError: okx GET /api/v5/account/positions -> 502', hedge_at=self.T_FAIL)
        for h in (desk['hedge'],):
            self.assertEqual((h['state'], h['failed_source'], h['failed_at'], h['at'], h['coins'], h['trades'], h['venue']),
                             ('unknown', 'hedge', self.T_FAIL, None, [], [], 'okx_demo'))
        # the hedge venue's account: {failed_at, last_ok_at}, no read time, no equity, no positions (v2 header chip, Book)
        okx = desk['accounts']['okx_demo']
        self.assertEqual(set(okx), {'env', 'keys', 'error', 'failed_at', 'last_ok_at'})
        self.assertEqual((okx['failed_at'], okx['last_ok_at']), (self.T_FAIL, self.T_OK))
        self.assertEqual((desk['accounts']['perps']['positions'], desk['accounts']['perps'].get('equity')), ([], None))
        # Book: the bets are an unknown leg; the failed venue's perps are not netted; the venue is named missing
        btc = {e['underlying']: e for e in desk['book']['exposure']}['BTC']
        self.assertEqual([(l['venue'], l['instrument'], l['usd']) for l in btc['legs']], [('kalshi', 'bets', None)])
        self.assertIsNone(btc['net_usd'])
        self.assertIn('okx', desk['book']['missing'])
        # the overlay alpha says unknown, not "N hedge orders this minute" from the last good run
        ov = self.overlay(desk)
        self.assertEqual((ov['hedge_state'], ov['failed_at'], ov['next']['text']), ('unknown', self.T_FAIL, 'hedge state unknown: the hedge job failed'))
        # pulse: no perps figures or rows from the last good run; "now" names the failure, never the old perp
        self.assertEqual((pulse['totals']['perps']['equity'], pulse['totals']['perps']['open_pl']), (None, None))
        self.assertFalse([p for p in pulse['positions'] if p['asset_class'] == 'perp'])
        self.assertIn('Kalshi: 1 BTC 5pm ET bet; perps hedge unknown (hedge job failed 9:05am ET)', self.now['headline'])
        self.assertNotIn('BTC-perp', self.now['headline'])
        self.assertNotIn('hedge_error', desk)
        # recovery: the next good run is served in full again
        desk, pulse = self.read(hedge_at=self.T_BACK)
        for h in (desk['hedge'],):
            self.assertNotIn('state', h)
            self.assertEqual(h['at'], self.T_BACK)
            self.assertEqual([(c['coin'], c['perp_contracts'], c['bet_coins'], c['state']) for c in h['coins']], [('BTC', -2.0, 0.02, 'hedged')])
            self.assertEqual(len(h['trades']), 1)
        okx = desk['accounts']['okx_demo']
        self.assertEqual((okx['equity'], okx['error'], okx['at']), (1000.0, None, self.T_OK))
        self.assertNotIn('failed_at', okx)
        btc = {e['underlying']: e for e in desk['book']['exposure']}['BTC']
        self.assertEqual({(l['venue'], l['instrument']): l['usd'] for l in btc['legs']}, {('kalshi', 'bets'): 1680.0, ('okx', 'perp'): -1680.0})
        self.assertEqual(desk['book']['missing'], [])
        ov = self.overlay(desk)
        self.assertNotIn('hedge_state', ov)
        self.assertEqual(ov['next']['text'], '1 coin with Kalshi bets; 1 hedge order this minute')
        self.assertEqual(pulse['totals']['perps']['equity'], 1000.0)
        self.assertEqual([p['symbol'] for p in pulse['positions'] if p['asset_class'] == 'perp'], ['BTC-USDT-SWAP'])
        self.assertIn('1 BTC 5pm ET bet hedged with −2 BTC-perp', self.now['headline'])
        self.assertNotIn('unknown', self.now['headline'])

    def test_a_failed_kalshi_read_shows_no_bet_figures_anywhere_and_the_next_good_read_restores_them(self):
        desk, pulse = self.read(kalshi_error='KalshiError: kalshi demo GET /portfolio/balance -> 503', kalshi_at=self.T_FAIL)
        k = desk['accounts']['kalshi_demo']
        self.assertEqual(k, {'error': 'KalshiError: kalshi demo GET /portfolio/balance -> 503', 'failed_at': self.T_FAIL, 'last_ok_at': self.T_OK})
        for h in (desk['hedge'],):
            self.assertEqual((h['state'], h['failed_source'], h['failed_at']), ('unknown', 'kalshi', self.T_FAIL))
            self.assertEqual([(c['coin'], c['bets'], c['bet_coins'], c['net_coins'], c['bets_pnl'], c['pnl'], c['state']) for c in h['coins']],
                             [('BTC', [], None, None, None, None, 'unknown')])
            self.assertEqual((h['coins'][0]['perp_contracts'], h['coins'][0]['perp_pnl']), (-2.0, 0.5))  # the hedge job's own good read
        self.assertIn('kalshi', desk['book']['missing'])
        btc = {e['underlying']: e for e in desk['book']['exposure']}.get('BTC') or {'legs': []}
        self.assertFalse([l for l in btc['legs'] if l['venue'] == 'kalshi' and l['usd'] is not None])
        self.assertEqual(self.overlay(desk)['next']['text'], 'hedge state unknown: the Kalshi read failed')
        self.assertEqual(pulse['totals']['kalshi_demo'], {'balance': None, 'open_pl': None, 'error': k['error'], 'failed_at': self.T_FAIL,
                                                          'last_ok_at': self.T_OK})
        self.assertFalse([p for p in pulse['positions'] if p['venue'] == 'kalshi_demo'])
        self.assertIn('Kalshi demo: account read failed', self.now['headline'])
        for payload in (desk['hedge'], pulse['totals'], k):
            self.assertNotIn('900', json.dumps(payload))
            self.assertNotIn('1.25', json.dumps(payload))
        # the brief (data-only writer) gets the failed read and sends nulls, never 0 or last hour's figures
        from lab.analyst import documents as analyst
        from lab.desk import brief
        seen = {}
        with patch.dict(service.JOBS['kalshi'], value=self.KALSHI, at=self.T_FAIL, error='KalshiError: 503'), \
                patch.object(analyst, 'load', return_value=None), \
                patch.object(brief, 'refresh', side_effect=lambda intel, account, kalshi, *a, **kw: seen.update(kalshi=kalshi) or {}):
            service.brief_job()
        facts = brief.facts({}, {}, seen['kalshi'], [], [])['our_book']['kalshi_demo']
        self.assertEqual((facts['balance'], facts['positions'], facts['open_pl'], facts['resting_orders'], facts['failed_at']),
                         (None, None, None, None, self.T_FAIL))
        # recovery
        desk, pulse = self.read(kalshi_at=self.T_BACK)
        self.assertEqual((desk['accounts']['kalshi_demo']['balance']['total_usd'], desk['accounts']['kalshi_demo']['recent_fills_total']), (900.0, 1))
        for h in (desk['hedge'],):
            self.assertNotIn('state', h)
            self.assertEqual([(c['coin'], c['bet_coins'], c['state']) for c in h['coins']], [('BTC', 0.02, 'hedged')])
        self.assertEqual(desk['book']['missing'], [])
        self.assertNotIn('hedge_state', self.overlay(desk))
        self.assertEqual(pulse['totals']['kalshi_demo'], {'balance': 900.0, 'open_pl': 1.25})
        self.assertEqual([p['symbol'] for p in pulse['positions'] if p['venue'] == 'kalshi_demo'], ['KXBTCD-26SEP2617-T84999.99'])

    def test_failed_venue_account_reads_have_no_figures_and_no_read_time_until_the_next_good_read(self):
        from lab.desk import book
        binance_ok = {'env': 'testnet', 'at': self.T_OK, 'equity': None, 'open_pl': None, 'baseline_pl': 8.24, 'error': None, 'keys': True,
                      'positions': [{'symbol': 'ETH/USDT', 'coin': 'ETH', 'kind': 'spot', 'side': 'long', 'qty': 0.05, 'avg': None, 'mark': 2690.0,
                                     'value': 134.5, 'pnl': None}]}
        bybit_ok = {'env': 'demo', 'at': self.T_OK, 'equity': 2000.0, 'day_pl': None, 'open_pl': 0.0, 'baseline_pl': None, 'error': None, 'keys': True, 'positions': []}
        good = {'at': self.T_OK, 'bases': {}, 'accounts': {'binance_testnet': binance_ok, 'bybit_demo': bybit_ok}}
        # one venue's read failed inside a good run (book.job keeps its last_ok_at)
        one = {**good, 'accounts': {'binance_testnet': book.failed_view('testnet', 'TimeoutError: read timed out', self.T_FAIL, self.T_OK),
                                    'bybit_demo': bybit_ok}}
        desk, _ = self.read(venues=one, venues_at=self.T_FAIL)
        b = desk['accounts']['binance_testnet']
        self.assertEqual(b, {'env': 'testnet', 'keys': True, 'error': 'TimeoutError: read timed out', 'failed_at': self.T_FAIL, 'last_ok_at': self.T_OK})
        self.assertEqual(desk['accounts']['bybit_demo']['equity'], 2000.0)
        self.assertEqual(desk['book']['missing'], [])  # reference-only: no Binance leg is ever netted, so none is missing
        self.assertNotIn('ETH', {e['underlying'] for e in desk['book']['exposure']})
        # the whole venue_accounts run failed: every keyed account is failed at the run's time, with its own last read
        desk, _ = self.read(venues=good, venues_error='OSError: disk full', venues_at=self.T_FAIL)
        for key in ('binance_testnet', 'bybit_demo'):
            a = desk['accounts'][key]
            self.assertEqual(set(a), {'env', 'keys', 'error', 'failed_at', 'last_ok_at'}, key)
            self.assertEqual((a['failed_at'], a['last_ok_at']), (self.T_FAIL, self.T_OK), key)
        self.assertEqual(desk['book']['missing'], ['bybit'])
        # recovery
        desk, _ = self.read(venues=good, venues_at=self.T_BACK)
        self.assertEqual((desk['accounts']['binance_testnet']['seed_drift']['usd'], desk['accounts']['bybit_demo']['equity']), (8.24, 2000.0))
        self.assertNotIn('failed_at', desk['accounts']['binance_testnet'])
        self.assertEqual(desk['book']['missing'], [])
        self.assertNotIn('ETH', {e['underlying'] for e in desk['book']['exposure']})  # reference-only: never a leg

    def test_a_failed_hedge_run_on_bybit_is_unknown_too(self):
        with patch.dict(os.environ, {'PERPS_VENUE': 'bybit'}):
            v = service.hedge_view(self.HEDGE, self.KALSHI, self.T_FAIL, 'NetworkError: bybit 502')
        self.assertEqual((v['state'], v['failed_source'], v['failed_at'], v['coins'], v['venue']), ('unknown', 'hedge', self.T_FAIL, [], 'bybit_demo'))

    def test_the_plan_input_passes_a_good_run_and_hides_a_failed_one(self):
        self.assertIs(service.hedge_plan_input(self.HEDGE, self.T_OK, None), self.HEDGE)
        failed = service.hedge_plan_input(self.HEDGE, self.T_FAIL, 'NetworkError: okx 502')
        self.assertEqual((failed['status'], failed['state'], failed['failed_at'], failed['at']), ('error', 'unknown', self.T_FAIL, None))
        for stale in ('exposure', 'mirror', 'account', 'spots'):
            self.assertNotIn(stale, failed)
        self.assertIsNone(service.hedge_plan_input(None))

    def test_now_says_the_hedge_is_unknown_with_no_bets_and_the_kalshi_failure_wins_when_both_failed(self):
        now = datetime(2026, 9, 26, 13, 6, tzinfo=timezone.utc)
        text = lambda kalshi, hedge: {p['k']: p['text'] for p in service.compose_now(None, kalshi, None, hedge, {'label': 'new_york'}, now=now)['parts']}.get('kalshi')
        unknown = service.hedge_view(self.HEDGE, {}, self.T_FAIL, 'NetworkError: okx 502')
        self.assertEqual(text({'positions': []}, unknown), 'Kalshi: no crypto bets open; perps hedge unknown (hedge job failed 9:05am ET)')
        failed_k = {'error': 'KalshiError: 503', 'failed_at': self.T_FAIL, 'balance': None, 'positions': [], 'resting_orders': []}
        both = text(failed_k, service.hedge_view(self.HEDGE, failed_k, self.T_FAIL, 'NetworkError: okx 502'))
        self.assertEqual(both, 'Kalshi demo: account read failed; balance and bets unknown')

    def test_the_fixture_routes_honour_a_saved_hedge_failure(self):
        from lab.desk import regime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            full = {'accounts': {'kalshi_demo': self.KALSHI, 'alpaca_positions': [], 'alpaca_strategy': {'cash': 5.0}}, 'hedge_job': self.HEDGE,
                    'hedge_at': self.T_FAIL, 'hedge_error': 'NetworkError: okx 502', 'plan': {'value': {}}}
            (root / 'desk.json').write_text(json.dumps(full))
            code, pulse = service.fixture_response(root, '/api/pulse', '')
            self.assertEqual(code, 200)
            self.assertNotIn('hedge', pulse)  # #538 B3: the desk's hedge is its one home
            _, desk = service.fixture_response(root, '/api/desk', '')
            self.assertEqual((desk['hedge']['state'], desk['hedge']['coins']), ('unknown', []))
            line = service.now_from_desk(full)['headline']
            self.assertIn('perps hedge unknown', line)
            self.assertNotIn('BTC-perp', line)
            seen = {}
            with patch.object(regime, 'build', side_effect=lambda intel, account, plan, kalshi, hedge, *a, **kw: seen.update(hedge=hedge) or {}):
                service.fixture_response(root, '/api/market_read', '')
            self.assertEqual((seen['hedge']['state'], seen['hedge']['failed_at']), ('unknown', self.T_FAIL))
            self.assertNotIn('exposure', seen['hedge'])


class StagingPreview(unittest.TestCase):
    """STAGING=1 (the staging preview, lab/trading/safety.py): /healthz and /api/desk say env 'staging', the page
    carries a STAGING banner, and the order jobs report ``skipped: staging`` with every trade switch on."""
    ON = {'STAGING': '1', 'LAB_LIVE_EXECUTE': '1', 'OKX_PERPS_TRADE': '1', 'BYBIT_PERPS_TRADE': '1', 'KALSHI_PERPS_TRADE': '1',
          'KALSHI_HEDGE': '1', 'ALPACA_STRATEGY_KEY': 'PKTESTSTAGING', 'ALPACA_STRATEGY_SECRET': 'x', 'DESK_COMMIT_SHA': 'abcdef1234'}

    def test_healthz_names_the_env(self):
        with patch.dict(os.environ, self.ON):
            h = service.health()
            self.assertEqual((h['env'], h['orders'], h['source']), ('staging', 'skipped: staging', 'abcdef1'))
        with patch.dict(os.environ, {'STAGING': '0'}):
            h = service.health()
            self.assertEqual(h['env'], 'dev' if service.DEV else 'production')
            self.assertNotIn('orders', h)

    def test_the_page_carries_a_staging_banner_only_on_staging(self):
        html = (service.STATIC / 'index.html').read_bytes()
        self.assertIn(b'<body class="v2">', html)  # the anchor the banner is served into
        with patch.dict(os.environ, self.ON):
            page = service.staging_page(html).decode()
        self.assertIn('<title>STAGING · ', page)
        self.assertIn('<body class="v2 staging"><p id="staging-banner" class="staging-banner" role="alert"><b>STAGING</b> preview of abcdef1', page)
        with patch.dict(os.environ, {'STAGING': ''}):
            self.assertEqual(service.staging_page(html), html)

    def test_the_banner_says_which_credentials_staging_holds(self):
        # #244 / Astra: "no account keys are loaded" was wrong once the dedicated market-data key was added
        html = (service.STATIC / 'index.html').read_bytes()
        env = {k: '' for k in ('ALPACA_DATA_KEY', 'ALPACA_DATA_SECRET')}
        with patch.dict(os.environ, {**self.ON, **env}):
            page = service.staging_page(html).decode()
        self.assertIn('no trading or account credentials are loaded.', page)
        self.assertNotIn('no account keys are loaded', page)
        self.assertNotIn('ALPACA_DATA_KEY', page)
        with patch.dict(os.environ, {**self.ON, 'ALPACA_DATA_KEY': 'KEYVALUE-xyz', 'ALPACA_DATA_SECRET': 'SECRETVALUE-xyz'}):
            page = service.staging_page(html).decode()
        self.assertIn('no trading or account credentials are loaded; market data comes from a dedicated, empty Alpaca '
                      'paper account (market data only).', page)
        self.assertNotIn('KEYVALUE-xyz', page)
        self.assertNotIn('SECRETVALUE-xyz', page)

    def test_a_job_without_credentials_is_not_configured_without_a_traceback(self):
        name = 'kalshi'
        before = dict(service.JOBS[name])
        service._JOB_ERRORS.clear()

        def job():
            raise service.NotConfigured('Kalshi demo credentials are not configured')
        try:
            with patch.object(service.traceback, 'print_exc') as tb, patch('lab.core.activity.log'):
                service.run_job(name, job)
            tb.assert_not_called()
            self.assertEqual(service.JOBS[name]['error'], 'not_configured: Kalshi demo credentials are not configured')
        finally:
            service.JOBS[name].clear()
            service.JOBS[name].update(before)
            service._JOB_ERRORS.clear()

    def test_the_trader_job_logs_one_error_row_when_the_daily_loss_limit_trips(self):
        from lab.trading import live, switches
        reason = 'daily loss limit: equity 96,000.00 is 4.00% below the prior close 100,000.00 (limit 3.00%): adds held, reductions go out'
        tripped = {'id': '2026-10-23-open', 'session': 'open', 'orders': [], 'daily_loss': {'tripped': True, 'reason': reason},
                   'restore_fence': {'kind': 'daily_loss', 'withheld': [{'symbol': 'GLD', 'side': 'buy'}, {'symbol': 'BTC/USD', 'side': 'buy'}]}}
        calm = {**tripped, 'daily_loss': {'tripped': False, 'reason': 'equity 100,000.00 is +0.50% on the prior close'}}
        pas = {**tripped, 'id': '2026-10-23-reconcile-1030', 'session': 'reconcile', 'status': 'fenced'}
        with patch.object(switches, 'observe', return_value=[]), patch('lab.core.activity.log') as log:
            with patch.object(live, 'run', return_value=tripped):
                service.trader()
            rows = [c for c in log.call_args_list if c.args[0] == 'error']
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].args[1], 'Daily loss limit: equity 96,000.00 is 4.00% below the prior close 100,000.00 (limit 3.00%): '
                                              'adds held, reductions go out; 2 order(s) withheld this open session '
                                              '(DAILY_LOSS_LIMIT_PCT; docs/operations/ops.md "Daily-loss circuit breaker")')
            self.assertEqual((rows[0].kwargs['run'], rows[0].kwargs['venue'], rows[0].kwargs['symbols']), ('2026-10-23-open', 'alpaca', ['GLD', 'BTCUSD']))
            log.reset_mock()
            with patch.object(live, 'run', return_value=calm):
                service.trader()
            with patch.object(live, 'run', return_value=pas):  # the reconcile passes repeat the session's state: no row
                service.trader()
            self.assertEqual([c for c in log.call_args_list if c.args[0] == 'error'], [])

    def test_the_order_jobs_report_skipped(self):
        from lab.trading import live, perps
        from lab.predmarkets import kalshi_perps
        with patch.dict(os.environ, self.ON), \
                patch.object(live, 'Alpaca', side_effect=AssertionError('the trader built a client')), \
                patch.object(kalshi_perps, 'Perps', side_effect=AssertionError('built a perps client')), \
                patch.object(kalshi_perps, 'Kalshi', side_effect=AssertionError('built a Kalshi client')), \
                patch.object(perps, 'client', side_effect=AssertionError('built a perps client')):
            self.assertEqual(service.trader()['status'], 'skipped')
            out = service.hedge_job()
        self.assertEqual((out['status'], out['trades']), ('skipped', []))


class FailedAlpacaReadTests(unittest.TestCase):
    """#129 (2026-09-26 12:54 UTC): a trader read timeout and an account read that failed served ``alpaca_strategy: null``,
    a "fresh" account job and ``totals.alpaca.open_pl: 0``. A failed Alpaca read (timeout, 5xx) is now served as
    ``{status: failed, error, failed_at, last_good_at}``, the job is not fresh, the totals are unknown (null with the
    reason, never 0), and a trader timeout is a served error retried next cycle, without a traceback."""
    setUp, tearDown, status = ServiceTests.setUp, ServiceTests.tearDown, ServiceTests.status
    ENV = {'ALPACA_STRATEGY_KEY': 'PKTESTFIXTURE', 'ALPACA_STRATEGY_SECRET': 'fixture-secret'}  # test values, never sent
    POSITION = {'symbol': 'SPY', 'asset_class': 'us_equity', 'side': 'long', 'qty': '10', 'market_value': '6600',
                'current_price': '660', 'cost_basis': '6500', 'unrealized_pl': '100', 'unrealized_intraday_pl': '12'}

    def good_call(self, url, method='GET', body=None, **kwargs):
        if 'portfolio/history' in url:
            return {'timestamp': [1790380800], 'equity': [100000.0]}
        if url.endswith('/v2/positions'):
            return [self.POSITION]
        if '/v2/orders' in url:
            return []
        if url.endswith('/v2/account'):
            return {'equity': '100100', 'cash': '93500', 'buying_power': '190000', 'long_market_value': '6600',
                    'short_market_value': '0', 'last_equity': '100000'}
        raise AssertionError(url)

    def run_account(self, call):
        from lab.trading import live
        with patch.dict(os.environ, self.ENV), patch.object(live, '_journal', return_value={'sleeves': {}, 'runs': []}), \
                patch.object(live, 'passing', return_value=[]), patch.object(live.Alpaca, '_call', call), \
                patch.object(service.traceback, 'print_exc') as tb:
            service.run_job('account', service.account)
        return tb

    def read_all(self):
        _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
        _, pulse = self.status('/api/pulse', headers={'Authorization': AUTH})
        return desk, pulse, service.sources()

    def check_failed(self, error, last_good_at):
        desk, pulse, sources = self.read_all()
        # 1. served as an error object, not null, with no figures
        a = desk['accounts']['alpaca_strategy']
        self.assertIsInstance(a, dict)
        self.assertEqual((a['status'], a['error'], a['last_good_at']), ('failed', error, last_good_at))
        self.assertTrue(a['failed_at'])
        self.assertNotIn('equity', a)
        # 2. the account job is not fresh
        row = next(s for s in sources if s['name'] == 'Alpaca strategy account')
        self.assertEqual(row['status'], 'error')
        self.assertIn(error, row['error'])
        # 3. the pulse totals are unknown, never 0
        t = pulse['totals']['alpaca']
        self.assertEqual((t['equity'], t['day_pl'], t['open_pl']), (None, None, None))
        self.assertEqual((t['error'], t['last_good_at']), (error, last_good_at))
        line = service.now_text()['headline']  # the "now" line (#538 B3: its prose is no longer in the pulse)
        self.assertIn('Alpaca book unknown', line)
        self.assertNotIn('Alpaca book flat', line)
        return desk, pulse

    def test_an_account_read_timeout_after_a_good_read_is_served_as_a_failure_and_recovers(self):
        cold = dict(value=None, at=None, error=None, seconds=None, runs=0)
        with patch.dict(service.JOBS['account'], cold):
            self.run_account(self.good_call)
            desk, pulse, sources = self.read_all()
            good = desk['accounts']['alpaca_strategy']
            self.assertEqual((good['status'], good['equity']), ('current', 100100.0))
            self.assertEqual(pulse['totals']['alpaca'], {'equity': 100100.0, 'day_pl': 100.0, 'open_pl': 100.0, 'as_of': good['asOf']})
            self.assertEqual(next(s for s in sources if s['name'] == 'Alpaca strategy account')['status'], 'fresh')

            tb = self.run_account(lambda *a, **k: (_ for _ in ()).throw(TimeoutError('The read operation timed out')))
            self.check_failed('TimeoutError: The read operation timed out', good['asOf'])
            tb.assert_not_called()  # one activity line, no traceback
            from lab.core import activity
            self.assertIn('account failed: Alpaca account read failed: TimeoutError', activity.recent(1)[0]['message'])

            self.run_account(self.good_call)  # the next cycle reads again
            desk, pulse, sources = self.read_all()
            self.assertEqual(desk['accounts']['alpaca_strategy']['status'], 'current')
            self.assertEqual(pulse['totals']['alpaca']['open_pl'], 100.0)
            self.assertEqual(next(s for s in sources if s['name'] == 'Alpaca strategy account')['status'], 'fresh')
        service._JOB_ERRORS.clear()

    def test_an_account_read_5xx_with_no_good_read_yet_is_unknown(self):
        e503 = urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/positions', 503, 'Service Unavailable', {}, None)
        with patch.dict(service.JOBS['account'], dict(value=None, at=None, error=None, seconds=None, runs=0)):
            self.run_account(lambda *a, **k: (_ for _ in ()).throw(e503))
            desk, _ = self.check_failed('HTTPError: HTTP Error 503: Service Unavailable', None)
            self.assertEqual(desk['accounts']['alpaca_positions'], [])
        service._JOB_ERRORS.clear()

    def test_an_account_job_that_fails_outside_the_reads_serves_no_stale_account(self):
        # the job's value is left over from an earlier good read; its figures are not served as now
        stale = {'account': {'status': 'current', 'asOf': '2026-09-26T12:50:00+00:00', 'equity': 100100.0, 'dayChangeUSD': 100.0},
                 'positions': [{'symbol': 'SPY', 'unrealized_pl': 100.0}]}
        with patch.dict(service.JOBS['account'], value=stale, at='2026-09-26T12:54:29+00:00', error='OSError: disk full'):
            a = service.alpaca_account()
            self.assertEqual(a, {'status': 'failed', 'error': 'OSError: disk full', 'failed_at': '2026-09-26T12:54:29+00:00',
                                 'last_good_at': '2026-09-26T12:50:00+00:00'})
            self.assertEqual(service.alpaca_totals(a, stale['positions'])['open_pl'], None)

    def test_totals_are_never_zero_without_a_current_read(self):
        self.assertEqual(service.alpaca_totals(None, [], configured=False),
                         {'equity': None, 'day_pl': None, 'open_pl': None, 'error': 'not configured'})
        self.assertEqual(service.alpaca_totals(None), {'equity': None, 'day_pl': None, 'open_pl': None, 'error': 'not read yet'})
        flat = {'status': 'current', 'equity': 100000.0, 'dayChangeUSD': 0.0}
        self.assertEqual(service.alpaca_totals(flat, [])['open_pl'], 0)  # a good read of a flat book is a real 0

    def test_the_brief_says_a_failed_alpaca_read_failed(self):
        from lab.desk import brief
        failed = {'account': {'status': 'failed', 'error': 'TimeoutError: timed out', 'failed_at': 't1', 'last_good_at': 't0'}}
        f = brief.facts({}, failed, {}, [], [])['our_book']['alpaca']
        self.assertEqual((f['equity'], f['positions'], f['open_pl'], f['error'], f['last_good_at']),
                         (None, None, None, 'TimeoutError: timed out', 't0'))

    def test_a_trader_read_timeout_is_a_served_error_retried_next_cycle(self):
        from lab.trading import live
        calls = []

        def timeout(*a, **kw):
            calls.append((a, kw))
            raise TimeoutError('The read operation timed out')
        with patch.dict(service.JOBS['trader'], value={'status': 'idle', 'orders': 0}, at=None, error=None), \
                patch.dict(service.JOBS['account'], value=None, at=None, error=None), \
                patch.object(service.traceback, 'print_exc') as tb, patch.object(live, 'run', timeout):
            service.run_job('trader', service.trader)
            job = dict(service.JOBS['trader'])
            tb.assert_not_called()  # not an unhandled traceback
            self.assertEqual(job['error'], 'Alpaca request failed (TimeoutError: The read operation timed out); retrying next cycle')
            self.assertEqual((job['value']['status'], job['value']['error'], job['value']['retry']),
                             ('read_failed', 'TimeoutError: The read operation timed out', 'next cycle'))
            self.assertTrue(job['value']['failed_at'])
            _, desk = self.status('/api/desk', headers={'Authorization': AUTH})
            self.assertEqual(desk['bot']['trader']['value']['status'], 'read_failed')
            self.assertEqual(next(s for s in service.sources() if s['name'].startswith('Strategy trader'))['status'], 'error')
            # a 5xx is the same; the order logic is untouched: live.run is called as before, once per cycle
            e502 = urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/calendar', 502, 'Bad Gateway', {}, None)
            with patch.object(live, 'run', side_effect=e502):
                service.run_job('trader', service.trader)
            self.assertEqual(service.JOBS['trader']['value']['error'], 'HTTPError: HTTP Error 502: Bad Gateway')
            with patch.object(live, 'run', return_value={'status': 'market_closed'}):
                service.run_job('trader', service.trader)  # next cycle: retried and recovered
            self.assertEqual((service.JOBS['trader']['error'], service.JOBS['trader']['value']['status']), (None, 'market_closed'))
            self.assertEqual(calls, [((), {})])
            # a bug is not a read failure: it keeps its traceback and the job keeps its last value
            with patch.object(live, 'run', side_effect=KeyError('equity')):
                service.run_job('trader', service.trader)
            tb.assert_called_once()
            self.assertEqual((service.JOBS['trader']['error'], service.JOBS['trader']['value']['status']), ("KeyError: 'equity'", 'market_closed'))
        service._JOB_ERRORS.clear()


class EvidenceRouteTests(unittest.TestCase):
    """GET /api/evidence (#160, the amended contract on #122): the dashboard login only; bounded reads of the jobs'
    values, the journal and the results files; no venue call; failures served as failed, never as last-good figures."""
    ANALYST = 'a' * 40
    READ = 'r' * 40

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        from lab.trading import live
        env = patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'DESK_ANALYST_TOKEN': self.ANALYST, 'DESK_READ_TOKEN': self.READ})
        for p in (env, patch.object(service, 'DEV', False), patch.object(live, 'STATE_DIR', Path(self.dir.name)),
                  patch.object(service, 'desk', side_effect=AssertionError('evidence built the desk')),
                  patch.dict(service.JOBS, {n: dict(j, value=None, at=None, error=None) for n, j in service.JOBS.items()})):
            p.start()
            self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), self.thread.join()))
        netguard.reset()

    def get(self, path, auth=AUTH):
        req = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}{path}', headers={'Authorization': auth} if auth else {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'null')

    def test_dashboard_login_only(self):
        path = '/api/evidence?kind=verdict&id=etf-sma-trend'
        self.assertEqual(self.get(path)[0], 200)
        self.assertEqual(self.get(path, auth=None)[0], 401)
        self.assertEqual(self.get(path, auth='Bearer ' + self.READ)[0], 401)  # the retired DESK_READ_TOKEN opens nothing
        code, body = self.get(path, auth='Bearer ' + self.ANALYST)
        self.assertEqual((code, body), (401, {'error': 'dashboard_auth_required'}))
        self.assertEqual(self.get(path, auth='Basic ' + base64.b64encode(b'desk:wrong-password-with-32-characters!').decode())[0], 401)

    def test_public_staging_serves_evidence_without_login(self):
        """STAGING=1 STAGING_PUBLIC=1 (#183): the evidence route follows the same public-staging rule as every
        other dashboard route (service.staging_public()), no dashboard login needed. A private staging preview
        (STAGING=1 without STAGING_PUBLIC=1) still requires the dashboard login, same as production."""
        path = '/api/evidence?kind=verdict&id=etf-sma-trend'
        with patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '1'}):
            self.assertEqual(self.get(path, auth=None)[0], 200)
            self.assertEqual(self.get(path)[0], 200)  # a dashboard login still works when offered
        with patch.dict(os.environ, {'STAGING': '1'}):
            self.assertEqual(self.get(path, auth=None)[0], 401)  # private staging: login still required

    def test_bad_queries(self):
        for query, error in (('', 'bad_kind'), ('kind=book&id=SPY', 'bad_kind'), ('kind=position', 'bad_id'), ('kind=position&id=', 'bad_id'),
                             ('kind=position&id=..%2Fetc', 'bad_id'), ('kind=verdict&id=%2E%2E%2Fleaderboard', 'bad_id'),
                             ('kind=position&id=SPY&x=1', 'bad_query'), ('kind=position&kind=order&id=SPY', 'bad_query'),
                             ('kind=market&id=btc', 'bad_id'), ('kind=position&id=' + 'A' * 300, 'bad_query')):
            self.assertEqual(self.get('/api/evidence?' + query), (400, {'error': error}), query)

    def test_cold_start_every_kind_answers_missing_without_a_venue_call(self):
        for kind, ident in (('position', 'SPY'), ('sleeve', 'etf-sma-trend'), ('order', 'lab-2026-09-26-open-SPY'), ('market', 'BTC')):
            code, body = self.get(f'/api/evidence?kind={kind}&id={ident}')
            self.assertEqual(code, 200, kind)
            self.assertIn(body['status'], ('missing', 'ok'), kind)
            if kind != 'sleeve':  # a sleeve's configuration is code: known before the first account read
                self.assertEqual((body['status'], body['claim'], body['facts']), ('missing', None, []), kind)
        self.assertEqual(netguard.attempts(), [])

    def test_the_real_research_results_are_unpinned_not_pinned_to_head(self):
        """Every results file on develop records no evaluation revision: the verdict says unpinned, and no link names the
        running commit (DESK_COMMIT_SHA) as the evaluated revision."""
        with patch.dict(os.environ, {'DESK_COMMIT_SHA': 'feedbeef00112233'}):
            code, body = self.get('/api/evidence?kind=verdict&id=etf-sma-trend')
        self.assertEqual((code, body['status'], body['kind'], body['route']), (200, 'ok', 'verdict', '#research/etf-sma-trend'))
        self.assertEqual(body['provenance']['status'], 'unpinned')
        self.assertNotIn('feedbeef', json.dumps(body))
        self.assertTrue(all('/blob/main/' in r['link'] for r in body['records'] if r['link']))
        self.assertEqual({f['meta']['env'] for f in body['facts']}, {'production-data'})
        self.assertEqual(self.get('/api/evidence?kind=verdict&id=no-such-experiment')[1]['status'], 'missing')

    def test_a_position_from_the_account_job_and_a_failed_read(self):
        now = service.now_iso()
        value = {'configured': True, 'positions': [{'symbol': 'SPY', 'side': 'long', 'qty': 3.0, 'owners': ['etf-sma-trend'], 'market_value': 1713.6}],
                 'orders': [{'ref': 'lab-2026-09-26-open-SPY', 'symbol': 'SPY', 'side': 'buy', 'qty': 3.0, 'status': 'filled', 'submitted_at': now}],
                 'account': {'status': 'current', 'asOf': now}}
        service.JOBS['account'].update(value=value, at=now, error=None)
        code, body = self.get('/api/evidence?kind=position&id=SPY')
        self.assertEqual((code, body['status'], body['claim']), (200, 'ok', '3 SPY held long in the Alpaca paper account; owners: etf-sma-trend'))
        self.assertEqual(self.get('/api/evidence?kind=order&id=lab-2026-09-26-open-SPY')[1]['status'], 'ok')
        # the latest read failed: the job still holds the old positions, which are never served as current
        service.JOBS['account'].update(error='Alpaca request failed (HTTPError 503: upstream detail PA3XYZ12345)', at=now)
        code, body = self.get('/api/evidence?kind=position&id=SPY')
        self.assertEqual((code, body['status'], body['facts'], body['failed_at']), (200, 'failed', [], now))
        self.assertNotIn('PA3XYZ', json.dumps(body))
        self.assertNotIn('503', json.dumps(body))

    def test_a_decision_and_its_order_from_the_trace_file_only(self):
        """kind=decision (#122 C20): read from decision_trace.jsonl in the live state dir; before the first record it is
        missing (no trace yet); an order the trace carries links its decision; no venue call."""
        from lab.trading import decision_trace
        code, body = self.get('/api/evidence?kind=decision&id=dt-2026-09-26-open-0123456789')
        self.assertEqual((code, body['status'], body['reason']), (200, 'missing', 'no decision trace has been written yet'))
        rec = decision_trace.make(run_id='2026-09-26-open', session='open', sleeve='etf-sma-trend', at='2026-09-26T14:05:00+00:00',
                                  decision={'symbol': 'SPY', 'unit': 'shares', 'target_qty': 3, 'prior_qty': 0, 'delta': 3,
                                            'reason_code': 'enter'},
                                  orders=[{'client_order_id': 'lab-2026-09-26-open-SPY', 'result': 'accepted'}])
        journal = {}
        decision_trace.queue(journal, [rec])
        decision_trace.flush(journal, Path(self.dir.name))
        code, body = self.get(f"/api/evidence?kind=decision&id={rec['trace_id']}")
        self.assertEqual((code, body['status'], body['kind'], body['trace']['schema']), (200, 'ok', 'decision', 1))
        self.assertEqual(body['fills'][0]['client_order_id'], 'lab-2026-09-26-open-SPY')
        now = service.now_iso()
        service.JOBS['account'].update(value={'configured': True, 'positions': [], 'orders': [
            {'ref': 'lab-2026-09-26-open-SPY', 'symbol': 'SPY', 'side': 'buy', 'qty': 3.0, 'status': 'filled', 'submitted_at': now}]}, at=now, error=None)
        body = self.get('/api/evidence?kind=order&id=lab-2026-09-26-open-SPY')[1]
        self.assertEqual((body['status'], body['trace']['status'], body['trace']['decisions']), ('ok', 'recorded', [rec['trace_id']]))
        self.assertEqual(netguard.attempts(), [])

    def test_vetoes_and_retros_from_the_state_files_only(self):
        """kind=veto / kind=retro (#122 C22): read from vetoes.jsonl, veto_scores.jsonl and retros.jsonl in the live state
        dir; before the first record they are missing; the veto job scores in its own thread and writes no journal."""
        import pandas as pd
        from lab.analyst import vetoes
        from lab.data import loaders as data
        from lab.desk import evidence
        state = Path(self.dir.name)
        code, body = self.get('/api/evidence?kind=veto&id=summary')
        self.assertEqual((code, body['status'], body['reason']), (200, 'missing', evidence.REASONS['no_veto_record']))
        self.assertEqual(self.get('/api/evidence?kind=retro&id=latest')[1]['status'], 'missing')
        for query in ('kind=veto&id=vt-1', 'kind=veto&id=all', 'kind=retro&id=rt-x'):
            self.assertEqual(self.get('/api/evidence?' + query), (400, {'error': 'bad_id'}), query)
        at = '2026-08-03T15:00:00+00:00'  # in the past: the job scores on the real clock
        rec = {'schema': 1, 'type': 'veto', 'veto_id': vetoes.veto_id(at, 'aapl-1'), 'decided_at': at, 'post_at': at, 'recorded_at': at,
               'idea_id': 'aapl-1', 'symbol': 'AAPL', 'side': 'long', 'reason_code': 'analyst_veto', 'stop_pct': 5.0, 'target_pct': None,
               'horizon_sessions': 5, 'reference': {'price': 100.0, 'as_of': at, 'source': vetoes.REFERENCE_SOURCE},
               'cost_model': {'class': 'stock', 'per_side_bps': 10.0, 'borrow_annual': 0.03}, 'basis': vetoes.BASIS}
        vetoes._append(state / vetoes.FILE, [{'schema': 1, 'type': 'recording_started', 'at': '2026-08-01T00:00:00+00:00'}, rec])
        body = self.get(f"/api/evidence?kind=veto&id={rec['veto_id']}")[1]
        self.assertEqual((body['status'], body['score_status'], body['hypothetical']), ('ok', 'pending', True))
        bars = pd.DataFrame({'close': [97.0] * 5}, index=pd.bdate_range('2026-08-03', periods=5))
        with patch.object(data, 'bars', return_value=bars), patch.object(scheduler, 'VETO_JOB_WAIT', 10), \
                patch.object(scheduler, '_VETO_JOB', scheduler.Background('vetoes')):
            value = service.veto_job().value
        self.assertEqual(value['scored'], 1)
        self.assertEqual(value['ratings_record'], {'ours': 0, 'street': 0, 'bars_failed': 0, 'downloaded': 0, 'failed': 0,
                                                   'stale_served': 0, 'capped': 0, 'timed_out': 0})  # #2478: no rating yet
        with patch.dict(os.environ, {'LAB_LIVE_DIR': str(state)}):  # production: live.STATE_DIR is LAB_LIVE_DIR
            self.assertEqual(self.get('/api/ratings')[1]['record']['status'], 'ok')  # written next to the desk database
        self.assertFalse((state / 'state.json').exists())  # the job writes scores and retros, never the journal
        body = self.get(f"/api/evidence?kind=veto&id={rec['veto_id']}")[1]
        self.assertEqual((body['score_status'], body['score']['exit']['reason'], body['score']['would_have_lost']), ('scored', 'horizon', True))
        self.assertEqual(self.get('/api/evidence?kind=veto&id=summary')[1]['summary']['analyst']['n'], 1)
        self.assertEqual(self.get('/api/evidence?kind=retro&id=latest')[1]['status'], 'ok')  # recording began before last week's end
        self.assertIn('AI veto scoring and retros (hypothetical, not P&L)', [s['name'] for s in service.sources()])
        self.assertEqual(netguard.attempts(), [])

    @unittest.skipUnless(SPEC.exists(), 'docs/ is not in the image; CI runs it')
    def test_the_spec_names_the_contract(self):
        from lab.desk import evidence
        spec = SPEC.read_text(encoding='utf-8')
        self.assertIn('/api/evidence?kind=position|sleeve|order|verdict|market', spec)
        for word in evidence.STATUSES + evidence.ENVS + evidence.BASES:
            self.assertIn(f'`{word}`', spec, word)
        for text in ("'unpinned'", "'pinned'"):
            self.assertIn(text, spec, text)

    def test_a_market_from_the_marketdata_job_only(self):
        from lab.marketdata import cross
        now = service.now_iso()
        service.JOBS['marketdata'].update(value={'BTC': {'at': now, 'index': 65000.0, 'rows': [{'venue': 'coinbase', 'kind': 'spot', 'mid': 65001.0}]}},
                                          at=now, error=None)
        with patch.object(cross, 'snapshot', side_effect=AssertionError('fetched')), patch.object(cross, 'snapshot_many', side_effect=AssertionError('fetched')):
            code, body = self.get('/api/evidence?kind=market&id=BTC')
            self.assertEqual((code, body['status'], body['route']), (200, 'ok', '#markets/BTC'))
            self.assertEqual(self.get('/api/evidence?kind=market&id=ETH')[1]['reason'], 'not found in the sources searched')
        self.assertEqual(netguard.attempts(), [])


class PublicIntroTests(unittest.TestCase):
    """#3153: a signed-out ``/`` is the public intro and /api/public/record its one public feed, an allowlisted dict of
    percentages and counts. Every other page and API route stays behind the sign-in."""
    KEYS = {'status', 'at', 'label', 'basis', 'sessions', 'funnel', 'total_return_pct', 'max_drawdown_pct', 'up_days', 'down_days',
            'as_of', 'series', 'curve', 'drawdown', 'months', 'best_day_pct', 'worst_day_pct', 'cash', 'per10k', 'cash_per10k',
            'drawdowns', 'rolling_sharpe', 'vs_stocks', 'reconciliation', 'live_from', 'cone', 'cone_basis', 'freshness', 'calibration'}
    CALIBRATION = {'min', 'forecasts', 'ideas'}
    FORECASTS = {'status', 'basis', 'n', 'calls', 'hits', 'hit_pct', 'brier', 'bins', 'as_of'}
    IDEAS = {'status', 'basis', 'n', 'hits', 'hit_pct', 'as_of'}
    FRESH = {'state', 'as_of', 'age_h', 'limit_h'}  # one entry of ``freshness``
    FIGURES = {'record', 'reconciliation', 'vs_stocks', 'cash', 'funnel', 'forecasts', 'ideas'}  # what ``freshness`` dates, for ``ok``
    FUNNEL = {'tested', 'fail', 'incubate', 'pass', 'developed', 'not_run'}
    DRAWDOWN = {'peak', 'trough', 'recovery', 'depth_pct', 'sessions'}  # one row of ``drawdowns``
    SHARPE = {'status', 'window', 'sessions', 'per_year', 'latest', 'series'}
    STOCKS = {'status', 'label', 'basis', 'sessions', 'beta', 'correlation', 'as_of'}
    RECONCILED = {'status', 'last_clean_day', 'basis'}
    RATES = [('2026-08-03', 0.0365), ('2026-11-20', 0.036)]  # FRED DTB3 rows as the drift job caches them

    def setUp(self):
        from lab.trading import live
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for p in (patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD}), patch.object(service, 'DEV', False),
                  patch.object(live, 'STATE_DIR', Path(self.dir.name)),
                  patch.object(live, 'passing', return_value=[]),  # no live sleeve unless a test names one (``live_sleeves``)
                  patch.dict(service._PUBLIC_RECORD, {'at': float('-inf'), 'value': None})):
            p.start()
            self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), self.thread.join()))
        netguard.reset()

    def get(self, path, auth=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            conn.request('GET', path, headers={'Authorization': auth} if auth else {})
            r = conn.getresponse()
            return r.status, r.getheader('Location'), r.read()
        finally:
            conn.close()

    @staticmethod
    def history(days=30, sleeves=('SPY-momentum-secret', 'ETH-carry-secret')):
        base = datetime(2026, 9, 1, 20, tzinfo=timezone.utc)
        out = {}
        for i, name in enumerate(sleeves):
            nav, fill = 1.0, []
            for d in range(days):
                nav *= 1 + (0.004 if (d + i) % 3 else -0.006)
                fill.append([(base + timedelta(days=d)).isoformat(), nav])
            out[name] = {'fill': fill, 'model': fill, 'status': 'ok', 'config': {'strategy': 'x'}}
        return out

    @staticmethod
    def holdout(sr=0.05, vol=0.16, per_year=252, weeks=None):
        """A results file's state with the holdout at base cost as ``lab.research.registry`` keeps it: ``sharpe`` is
        ``sr`` times the root of ``per_year``; ``weeks`` [(date, equity)] is its thinned equity curve."""
        return {'verdict': 'PASS', 'holdout': {'base': {'sr_per_period': sr, 'vol': vol, 'sharpe': sr * math.sqrt(per_year)},
                                               'equity': [[d, v] for d, v in weeks or []]}}

    def live_sleeves(self, states):
        """Patch ``live.passing`` to the sleeves named in ``states`` and the registry to their holdouts."""
        from lab.trading import live
        from lab.research import registry
        for p in (patch.object(live, 'passing', return_value=[type('Exp', (), {'name': n})() for n in states]),
                  patch.object(registry, 'load_state', side_effect=lambda n: states[n])):
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def stocks(history, beta=0.5, noise=0.0):
        """US-stocks closes per weekday of ``history``'s first sleeve, moving ``1/beta`` times its day return (plus
        ``noise`` on alternate days), as the forward benchmark job publishes them beside a sleeve declaring SPY."""
        fill = next(iter(history.values()))['fill']
        prices, close = {}, 400.0
        for (_, prev), (at, nav) in zip(fill, fill[1:]):
            day = datetime.fromisoformat(at).astimezone(timezone(timedelta(hours=-4))).date()
            close *= 1 + (nav / prev - 1) / beta + (noise if day.toordinal() % 2 else -noise)
            if day.weekday() < 5:
                prices[day.isoformat()] = close
        return prices

    @staticmethod
    def benchmark_job(prices, error=None):
        """The forward benchmark job's JOBS record: one sleeve declaring SPY with ``prices`` as its reference closes,
        one declaring another series whose closes must never count."""
        columns = ['date', 'session', 'fill_nav', 'model_nav', 'reference_close', 'status', 'capital_flow']
        rows = lambda ps: [[d, 'stocks', 1.0, 1.0, p, 'ok', 0] for d, p in sorted(ps.items())]
        value = {'sleeves': {'etf-x': {'declared': {'symbol': 'SPY'}}, 'gold-x': {'declared': {'symbol': 'GLD'}}},
                 'details': {'etf-x': {'columns': columns, 'rows': rows(prices)},
                             'gold-x': {'columns': columns, 'rows': rows({d: 1.0 + i for i, d in enumerate(prices)})}}}
        return {'value': value, 'error': error, 'ok_at': '2026-11-20T21:00:00+00:00'}

    def record(self, history, rates=RATES, stocks=None):
        from lab.accounting import fill_nav
        from lab.research import drift
        job = self.benchmark_job(self.stocks(history)) if stocks is None else stocks
        with patch.object(fill_nav, 'history', return_value=history), patch.object(fill_nav, 'read', return_value=[]), \
                patch.object(fill_nav, 'read_attestations', return_value=[]), patch.object(drift, 'cached', return_value=list(rates)), \
                patch.dict(service.JOBS, {'forward_benchmark': job}):
            return service.public_record()

    @staticmethod
    def forecasts(probs_outcomes, settled='2026-11-18T06:00:00+00:00'):
        """Settled AI forecasts as the feed serves them, each with a secret-looking market, question and thesis."""
        return [{'id': f'f-secret-{i}', 'market': f'KXSECRET-{i}', 'question': 'Will secret thing happen?', 'thesis': 'secret',
                 'probability': p, 'outcome': o, 'status': 'settled', 'settled_at': settled}
                for i, (p, o) in enumerate(probs_outcomes)]

    def ideas(self, returns, verdict='approve', scored='2026-11-19T21:30:00+00:00'):
        """Shadow ideas and their scores in the state dir, as ``lab.analyst.shadow_ideas`` appends them."""
        ideas, scores = [], []
        for i, r in enumerate(returns):
            ideas.append({'type': 'shadow_idea', 'id': f'sh-{i}-SECRETCO-long', 'symbol': 'SECRETCO', 'side': 'long',
                          'thesis': 'secret thesis', 'verdict': verdict, 'conviction': 0.7})
            scores.append({'type': 'shadow_score', 'idea_id': f'sh-{i}-SECRETCO-long', 'scored_at': scored, 'return_pct': r})
        with (Path(self.dir.name) / 'shadow_ideas.jsonl').open('a') as f:
            f.writelines(json.dumps(r) + '\n' for r in ideas)
        with (Path(self.dir.name) / 'shadow_idea_scores.jsonl').open('a') as f:
            f.writelines(json.dumps(r) + '\n' for r in scores)

    def calibrated(self, forecasts):
        from lab.predmarkets import forecast_feed
        p = patch.object(forecast_feed, 'serving', return_value={'source': 'baked', 'rows': forecasts})
        p.start()
        self.addCleanup(p.stop)

    def test_signed_out_slash_is_the_intro_and_everything_else_is_still_gated(self):
        code, _, body = self.get('/')
        self.assertEqual((code, body), (200, (service.STATIC / 'intro.html').read_bytes()))
        for path in ('/intro.css', '/intro.js', '/site.css', '/site-shell.js', '/intro.html', '/intro-icon.svg', '/intro-theme.js', '/theme.css', '/vendor/fonts/inter.woff2', '/vendor/fonts/jetbrains-mono.woff2'):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertEqual(self.get('/?next=https://example.test/')[:2], (303, '/login'))
        self.assertEqual(self.get('/v2.html')[:2], (303, '/login'))
        for path in ('/api/desk', '/api/research', '/style.css', '/v2.js', '/api/public/record?x=1'):
            self.assertEqual(self.get(path)[0], 401, path)

    def test_the_public_pages_open_signed_out_and_nothing_else_does(self):
        for path, name in service.PUBLIC_PAGES.items():
            code, _, body = self.get(path)
            self.assertEqual((code, body), (200, (service.STATIC / name).read_bytes()), path)
            self.assertNotIn(b'$', body, path)  # percent only: no dollar sign on a public page
            self.assertEqual(self.get(path + '?x=1')[0], 401, path)  # a query is never a public page
        for path in ('/site.css', '/site-shell.js', '/site-record.js', '/site-strategies.js', '/vendor/lightweight-charts.js', '/vendor/NOTICE-lightweight-charts', '/vendor/LICENSE-lightweight-charts'):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertEqual(self.get('/v2.html')[:2], (303, '/login'))  # the terminal's own page
        for path in ('/desk', '/method.html', '/about.html', '/settings', '/api/desk', '/api/system', '/api/public'):
            self.assertEqual(self.get(path)[0], 401, path)

    def test_signed_in_slash_is_still_the_terminal(self):
        code, _, body = self.get('/', AUTH)
        self.assertEqual((code, body), (200, (service.STATIC / 'index.html').read_bytes()))

    def test_the_public_record_answers_signed_out_with_exactly_the_allowlist_and_no_names(self):
        from lab.accounting import fill_nav
        from lab.research import drift
        history = self.history()
        for sleeve in history.values():  # dollar-sized NAVs: the account's size must not reach the public payload
            sleeve['fill'] = [[at, nav * 48_731.29] for at, nav in sleeve['fill']]
        job = self.benchmark_job(self.stocks(self.history()))
        rec = Path(self.dir.name) / 'reconciliation'  # the account job's kept verdicts: a clean day, then a newer unclean one
        rec.mkdir()
        (rec / '2026-09-20.json').write_text(json.dumps({'day': '2026-09-20', 'status': 'complete', 'clean': True}))
        (rec / '2026-09-21.json').write_text(json.dumps({'day': '2026-09-21', 'status': 'partial', 'clean': False,
                                                         'cash': {'residual': 48_731.29}, 'positions': {'unbalanced': ['SPY']}}))
        self.live_sleeves({name: self.holdout() for name in history})
        self.calibrated(self.forecasts([(0.8, 1), (0.3, 0), (0.6, 0)] * 12))
        self.ideas([1.2, -0.4, 0.3] * 12)
        with patch.object(fill_nav, 'history', return_value=history), patch.object(fill_nav, 'read', return_value=[]), \
                patch.object(fill_nav, 'read_attestations', return_value=[]), patch.object(drift, 'cached', return_value=self.RATES), \
                patch.dict(service.JOBS, {'forward_benchmark': job}):
            code, _, raw = self.get('/api/public/record')
        self.assertEqual(code, 200)
        body, text = json.loads(raw), raw.decode()
        self.assertEqual(set(body), self.KEYS)
        self.assertEqual(set(body['funnel']), self.FUNNEL)
        self.assertTrue(body['drawdowns'])
        for row in body['drawdowns']:
            self.assertEqual(set(row), self.DRAWDOWN)
        self.assertEqual(set(body['rolling_sharpe']), self.SHARPE)
        self.assertEqual(set(body['vs_stocks']), self.STOCKS)
        self.assertEqual((body['vs_stocks']['status'], body['vs_stocks']['label']), ('ok', 'US stocks'))
        self.assertNotIn('SPY', text.replace('SPY-momentum-secret', ''))  # the series' symbol never reaches the payload
        self.assertEqual(set(body['reconciliation']), self.RECONCILED)
        self.assertEqual((body['reconciliation']['status'], body['reconciliation']['last_clean_day']), ('ok', '2026-09-20'))
        self.assertEqual(set(body['calibration']), self.CALIBRATION)
        self.assertEqual(set(body['calibration']['forecasts']), self.FORECASTS)
        self.assertEqual(set(body['calibration']['ideas']), self.IDEAS)
        self.assertEqual((body['calibration']['forecasts']['status'], body['calibration']['ideas']['status']), ('ok', 'ok'))
        self.assertTrue(all(len(b) == 5 and all(x is None or isinstance(x, (int, float)) for x in b) for b in body['calibration']['forecasts']['bins']))
        self.assertEqual(set(body['freshness']), self.FIGURES)
        for name, entry in body['freshness'].items():
            self.assertEqual(set(entry), self.FRESH, name)
            self.assertIn(entry['state'], ('live', 'delayed', 'updating', 'unavailable'), name)
            self.assertEqual(entry['limit_h'], service.PUBLIC_FRESHNESS[name][0], name)
        self.assertEqual((body['freshness']['record']['as_of'], body['freshness']['reconciliation']['as_of']), (body['as_of'], '2026-09-20'))
        self.assertEqual((body['status'], body['label'], body['sessions']), ('ok', 'paper', 29))
        self.assertEqual(body['live_from'], '2026-09-01')
        self.assertEqual(len(body['cone']), 30)  # live_from (the inception, no return yet) and the 29 sessions after
        for row in body['cone']:  # [date, lo2, lo1, hi1, hi2], ordered
            self.assertTrue(len(row) == 5 and re.fullmatch(r'\d{4}-\d\d-\d\d', row[0]) and row[1] <= row[2] <= row[3] <= row[4], row)
        day, num = r'\d{4}-\d\d-\d\d', (int, float)
        for key in ('series', 'curve', 'drawdown', 'cash', 'per10k', 'cash_per10k'):  # [date, number] rows, nothing else
            self.assertEqual(len(body[key]), 29, key)
            self.assertTrue(all(len(r) == 2 and re.fullmatch(day, r[0]) and isinstance(r[1], num) for r in body[key]), key)
        self.assertTrue(all(len(r) == 3 and re.fullmatch(r'\d{4}-\d\d', r[0]) and isinstance(r[1], num) and type(r[2]) is int
                            for r in body['months']))
        words = self.KEYS | self.FUNNEL | self.DRAWDOWN | self.SHARPE | self.STOCKS | self.RECONCILED | self.FRESH | self.FIGURES \
            | self.CALIBRATION | self.FORECASTS | self.IDEAS | {
            'ok', 'early', 'paper', 'US stocks', 'live', 'delayed', 'updating', 'unavailable', body['basis'],
            service.PUBLIC_FORECASTS_BASIS, service.PUBLIC_IDEAS_BASIS, body['vs_stocks']['basis'], body['reconciliation']['basis'], body['cone_basis'],
            body['at'], body['as_of']}
        for word in re.findall(r'"([^"]*)"', text):  # no sleeve, symbol or other name: only keys, labels, dates, months, the bases
            self.assertTrue(word in words
                            or re.fullmatch(r'\d{4}-\d\d(-\d\d)?', word), word)
        for (_, pct), (_, paper) in zip(body['curve'], body['per10k']):  # "per $10,000 of paper": the same curve, a fixed illustration
            self.assertEqual(paper, round(10_000 * (1 + pct / 100)))
        for (_, pct), (_, paper) in zip(body['cash'], body['cash_per10k']):
            self.assertEqual(paper, round(10_000 * (1 + pct / 100)))
        # the funnel's counts may pass 1,000 one day, and a figure's age in hours (``freshness``) too
        for entry in body['freshness'].values():  # ages are hours (they may pass 1,000): a number or null, nothing else
            self.assertTrue(all(v is None or type(v) in (int, float) for v in (entry['age_h'], entry['limit_h'])), entry)
        figures = json.dumps({k: v for k, v in body.items() if k not in ('funnel', 'per10k', 'cash_per10k', 'freshness')})
        numbers = [float(n) for n in re.findall(r'(?<![\w".:-])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\w".:-])', figures)]
        self.assertTrue(numbers)
        self.assertLess(max(map(abs, numbers)), 1000)  # percents and counts only: no NAV, balance or dollar amount
        self.assertNotIn('48731', text.replace('.', ''))
        self.assertNotIn('$', text)
        self.assertNotIn('secret', text.lower())
        self.assertNotIn('KX', text)

    def test_under_twenty_sessions_is_early_with_no_return_or_curve(self):
        body = self.record(self.history(days=8))
        self.assertEqual(body['status'], 'early')
        self.assertEqual(set(body), {'status', 'at', 'label', 'basis', 'sessions', 'funnel', 'calibration', 'freshness'})  # no curve, months or cash
        self.assertEqual(set(body['funnel']), self.FUNNEL)
        self.assertEqual(set(body['freshness']), {'funnel', 'forecasts', 'ideas'})  # only the figures an early record shows

    def test_calibration_is_too_few_to_judge_under_the_minimum_with_its_count_only(self):
        """#3355: under ``PUBLIC_CALIBRATION_MIN`` scored calls a block says how many and nothing else; vetoed ideas,
        unscored ones and forecasts with no 0/1 outcome are not counted."""
        short = service.PUBLIC_CALIBRATION_MIN - 1
        self.calibrated(self.forecasts([(0.7, 1)] * short) + self.forecasts([(0.7, None), ('x', 1), (True, 1)]))
        self.ideas([0.5] * short)
        self.ideas([0.5] * 5, verdict='veto')
        cal = self.record(self.history())['calibration']
        self.assertEqual(cal['min'], service.PUBLIC_CALIBRATION_MIN)
        self.assertEqual(cal['forecasts'], {'status': 'early', 'basis': service.PUBLIC_FORECASTS_BASIS, 'n': short, 'calls': None,
                                            'hits': None, 'hit_pct': None, 'brier': None, 'bins': None, 'as_of': '2026-11-18'})
        self.assertEqual(cal['ideas'], {'status': 'early', 'basis': service.PUBLIC_IDEAS_BASIS, 'n': short, 'hits': None,
                                        'hit_pct': None, 'as_of': '2026-11-19'})
        self.calibrated([])
        empty = self.record(self.history(days=8))  # independent of the record's own gate, and none at all is 0
        self.assertEqual((empty['status'], empty['calibration']['forecasts']['n'], empty['calibration']['forecasts']['as_of']), ('early', 0, None))

    def test_calibration_serves_hit_rates_brier_and_the_curve_from_the_scored_calls(self):
        """#3355: a hit is the forecast's side of 50% settling that way (50% is no call), or a positive idea return;
        the curve is 5 bins of [lo %, hi %, n, mean stated %, settled-yes %], empty bins left out."""
        pairs = [(0.9, 1)] * 10 + [(0.9, 0)] * 2 + [(0.1, 0)] * 15 + [(0.5, 1)] * 3 + [(0.65, 1)] * 2 + [(0.65, 0)] * 2
        self.calibrated(self.forecasts(pairs))
        self.ideas([1.0] * 20 + [-1.0] * 10 + [0.0] * 2)
        cal = self.record(self.history())['calibration']
        f = cal['forecasts']
        self.assertEqual((f['status'], f['n'], f['calls'], f['hits']), ('ok', 34, 31, 10 + 15 + 2))
        self.assertEqual(f['hit_pct'], round(27 / 31 * 100, 1))
        self.assertEqual(f['brier'], round(sum((p - o) ** 2 for p, o in pairs) / 34, 4))
        # a bin under PUBLIC_CALIBRATION_BIN_MIN (5) serves its count only, never a few calls' probability and outcome
        self.assertEqual(f['bins'], [[0, 20, 15, 10.0, 0.0], [40, 60, 3, None, None], [60, 80, 4, None, None], [80, 100, 12, 90.0, 83.3]])
        self.assertEqual((cal['ideas']['status'], cal['ideas']['n'], cal['ideas']['hits'], cal['ideas']['hit_pct']), ('ok', 32, 20, 62.5))

    def test_a_calibration_block_that_cannot_be_read_is_unavailable_and_the_record_still_answers(self):
        from lab.predmarkets import forecast_feed
        with patch.object(forecast_feed, 'serving', side_effect=OSError('/secret/path')), contextlib.redirect_stderr(io.StringIO()):
            body = self.record(self.history())
        self.assertEqual((body['status'], body['calibration']['forecasts']), ('ok', {'status': 'unavailable'}))
        self.assertEqual(body['calibration']['ideas']['status'], 'early')
        self.assertEqual(body['freshness']['forecasts']['state'], 'unavailable')
        self.assertNotIn('secret', json.dumps(body))

    def test_each_public_figure_is_live_within_its_limit_then_delayed_or_updating_and_unavailable_without_data(self):
        """#3349: the state from the data's age against ``PUBLIC_FRESHNESS``: at the limit is still live, past it is
        delayed with its age, or updating while the refreshing job runs; no data is unavailable with no age."""
        limit, job = service.PUBLIC_FRESHNESS['vs_stocks']
        at = datetime(2026, 11, 20, 21, tzinfo=timezone.utc)
        fresh = lambda stamp, now, jobs=None: service._public_freshness({'vs_stocks': stamp}, now)['vs_stocks'] if jobs is None else \
            self._with_jobs(jobs, lambda: service._public_freshness({'vs_stocks': stamp}, now)['vs_stocks'])
        self.assertEqual(fresh(at.isoformat(), at + timedelta(hours=limit - 1)),
                         {'state': 'live', 'as_of': '2026-11-20', 'age_h': float(limit - 1), 'limit_h': limit})
        self.assertEqual(fresh(at.isoformat(), at + timedelta(hours=limit))['state'], 'live')
        late = fresh(at.isoformat(), at + timedelta(hours=limit, minutes=6))
        self.assertEqual((late['state'], late['age_h']), ('delayed', limit + 0.1))
        running = {job: {'value': None, 'running': (at + timedelta(hours=limit)).isoformat()}}
        self.assertEqual(fresh(at.isoformat(), at + timedelta(hours=limit + 1), running)['state'], 'updating')
        self.assertEqual(fresh(at.isoformat(), at + timedelta(hours=1), running)['state'], 'live')  # a run inside the limit stays live
        # none, unreadable, a time with no zone, out of range or from the future: never a guessed age (#3354 review)
        for stamp in (None, '', 'soon', '2026-11-20T21:00:00', '9999-12-31', '2026-11-23', (at + timedelta(days=2)).isoformat()):
            self.assertEqual(fresh(stamp, at), {'state': 'unavailable', 'as_of': None, 'age_h': None, 'limit_h': limit}, stamp)
        # a date counts from the end of that New York day (05:00 UTC the next morning in November), never below 0
        self.assertEqual(fresh('2026-11-20', datetime(2026, 11, 21, 7, tzinfo=timezone.utc))['age_h'], 2.0)
        self.assertEqual(fresh('2026-11-20', datetime(2026, 11, 20, 22, tzinfo=timezone.utc))['age_h'], 0.0)
        self.assertEqual(fresh('20261120T2100+0000', at)['as_of'], '2026-11-20')  # the date read, never the text cut
        self.assertEqual(service._public_freshness({'funnel': at.isoformat()}, at + timedelta(days=30))['funnel']['state'],
                         'delayed')  # the funnel has no job: never updating

    @staticmethod
    def _with_jobs(jobs, fn):
        with patch.dict(service.JOBS, jobs):
            return fn()

    def test_the_record_serves_each_figures_freshness_from_its_own_date(self):
        """#3349: the record's state from ``as_of``, the T-bills' from the newest DTB3 row, US stocks' from the last
        paired session, the funnel's from the leaderboard; a figure the record has no data for is unavailable."""
        body = self.record(self.history())
        f = body['freshness']
        self.assertEqual((f['record']['state'], f['record']['as_of']), ('delayed', body['as_of']))  # a September record read today
        self.assertGreater(f['record']['age_h'], f['record']['limit_h'])
        self.assertEqual(f['cash']['as_of'], self.RATES[-1][0])
        self.assertEqual(f['vs_stocks']['as_of'], body['vs_stocks']['as_of'])
        self.assertEqual(f['reconciliation'], {'state': 'unavailable', 'as_of': None, 'age_h': None, 'limit_h': 120})
        no_rates = self.record(self.history(), rates=[])['freshness']['cash']
        self.assertEqual((no_rates['state'], no_rates['as_of']), ('unavailable', None))

    def test_the_reconciliation_line_is_none_before_a_clean_day_and_unavailable_on_a_failed_read(self):
        """#3263: no kept clean verdict is ``none``; a record that cannot be read is ``unavailable`` with no text, and
        the rest of the record still answers."""
        body = self.record(self.history())
        self.assertEqual((body['status'], body['reconciliation']['status'], body['reconciliation']['last_clean_day']), ('ok', 'none', None))
        rec = Path(self.dir.name) / 'reconciliation'
        rec.mkdir()
        (rec / '2026-09-20.json').write_text(json.dumps({'day': '2026-09-20', 'status': 'complete', 'clean': True}))
        rec.chmod(0)  # the disk refuses the kept verdicts: unavailable, never "none clean"
        self.addCleanup(rec.chmod, 0o755)
        if os.access(rec, os.R_OK):
            self.skipTest('running as a user that reads mode-0 directories')
        with contextlib.redirect_stderr(io.StringIO()):
            body = self.record(self.history())
        self.assertEqual((body['status'], body['reconciliation']['status'], body['reconciliation']['last_clean_day']), ('ok', 'unavailable', None))
        self.assertNotIn('secret', json.dumps(body))

    def test_the_cone_compounds_the_holdout_mean_and_spreads_by_the_root_of_sessions_from_live_from(self):
        """#3262, one live sleeve: on the k-th session after ``live_from`` the band is the curve's level at
        ``live_from`` times exp(k (ln(1 + mu) - sd^2 / 2) + z sd root k), mu and sd the holdout's daily mean and sd."""
        history = self.history(days=40, sleeves=('old', 'new'))
        history['new']['fill'] = history['new']['fill'][9:]  # the live sleeve's current series starts on day 9
        self.live_sleeves({'new': self.holdout(sr=0.06, vol=0.0732, per_year=252)})
        body = self.record(history)
        self.assertEqual(body['live_from'], '2026-09-10')
        level = 1 + dict(body['curve'])['2026-09-10'] / 100
        self.assertEqual(body['cone'][0], ['2026-09-10', *[round((level - 1) * 100, 3)] * 4])  # the band opens on the curve
        sd = 0.0732 / math.sqrt(252)
        mu = 0.06 * sd
        k = 5
        want = [round((level * math.exp(k * (math.log1p(mu) - sd ** 2 / 2) + z * sd * math.sqrt(k)) - 1) * 100, 3) for z in (-2, -1, 1, 2)]
        self.assertEqual(body['cone'][k][0], '2026-09-15')
        for got, exp in zip(body['cone'][k][1:], want):
            self.assertAlmostEqual(got, exp, places=2)
        self.assertEqual(body['cone'][-1][0], body['as_of'])

    def test_the_cone_mixes_the_sleeves_that_traded_each_day_with_their_measured_correlation(self):
        """Two live sleeves with the same holdout: moving together (holdouts too short to measure, counted as 1) the
        band is one sleeve's; moving exactly against each other over 30 shared weeks it closes to a line; from the day
        only one sleeve has a return, that sleeve's sd alone widens it."""
        from datetime import date
        history = self.history(days=30, sleeves=('a', 'b'))
        self.live_sleeves({'a': self.holdout(), 'b': self.holdout()})
        together = self.record(history)['cone']
        self.live_sleeves({'a': self.holdout()})
        self.assertEqual(together, self.record(history)['cone'])
        up, down, va, vb = [], [], 1.0, 1.0
        for i in range(31):  # weekly holdout points, exactly opposite moves
            m = 0.01 if i % 2 else -0.01
            va, vb = va * (1 + m), vb * (1 - m)
            up.append(((date(2025, 1, 6) + timedelta(weeks=i)).isoformat(), va))
            down.append(((date(2025, 1, 6) + timedelta(weeks=i)).isoformat(), vb))
        self.live_sleeves({'a': self.holdout(weeks=up), 'b': self.holdout(weeks=down)})
        hedged = self.record(history)['cone']
        self.assertAlmostEqual(hedged[-1][1], hedged[-1][4], places=6)  # correlation -1: no spread
        self.assertGreater(together[-1][4] - together[-1][1], 1)
        history['b']['fill'] = history['b']['fill'][:20]  # b stops after its 20th day
        tail = self.record(history)['cone']
        self.assertAlmostEqual(tail[19][1], tail[19][4], places=6)
        self.assertLess(tail[25][1], tail[25][4])

    def test_a_sleeve_whose_kill_latched_leaves_the_band_from_the_next_session(self):
        """#3339: b's kill latches on its 20th day and it stays flat. From the next session the band is a alone's, as if
        b's series had stopped there; before it, both sleeves; the flat days never widen it."""
        from lab.trading import live
        history = self.history(days=30, sleeves=('a', 'b'))
        kill_at = history['b']['fill'][19][0]
        for i in range(20, 30):  # flat after the kill
            history['b']['fill'][i][1] = history['b']['fill'][19][1]
        self.live_sleeves({'a': self.holdout(), 'b': self.holdout(sr=0.01, vol=0.9)})
        wide = self.record(history)['cone']
        with patch.object(live, '_journal', return_value={'killed': {'b': {'at': kill_at, 'nav': 0.8, 'peak': 1.0}}}):
            killed = self.record(history)['cone']
        stopped = {k: dict(v) for k, v in history.items()}
        stopped['b']['fill'] = history['b']['fill'][:20]
        self.assertEqual(killed, self.record(stopped)['cone'])  # read from the latch, as if b's series ended there
        kill_day = datetime.fromisoformat(kill_at).astimezone(timezone(timedelta(hours=-4))).date().isoformat()
        cut = next(i for i, row in enumerate(killed) if row[0] > kill_day)
        self.assertEqual(killed[:cut], wide[:cut])  # unchanged up to the kill
        for k, w in zip(killed[cut:], wide[cut:]):  # narrower from the session after
            self.assertLess(k[4] - k[1], w[4] - w[1])
        self.assertNotIn('"b"', json.dumps(killed))

    def test_correlations_measured_over_different_weeks_never_give_a_negative_variance(self):
        """Three sleeves each moving against the others, every pair over its own weeks: the measured correlations (all
        -1) form no valid matrix and the mix's day variance would be negative; it counts as none, and the record answers."""
        from datetime import date

        def weeks(span, sign):
            out, v = [], 1.0
            for i in span:
                v *= 1 + sign * (0.01 if i % 2 else -0.01)
                out.append(((date(2025, 1, 6) + timedelta(weeks=i)).isoformat(), v))
            return out
        a = weeks(range(0, 61), 1)
        b = weeks(range(0, 31), -1) + weeks(range(62, 93), 1)
        c = weeks(range(31, 61), -1) + weeks(range(62, 93), -1)
        history = self.history(days=30, sleeves=('a', 'b', 'c'))
        self.live_sleeves({'a': self.holdout(weeks=a), 'b': self.holdout(weeks=b), 'c': self.holdout(weeks=c)})
        body = self.record(history)
        self.assertEqual(body['status'], 'ok')
        self.assertTrue(all(r[1] == r[4] for r in body['cone']))

    def test_no_cone_without_a_live_sleeve_in_the_curve_or_a_readable_holdout(self):
        history = self.history()
        body = self.record(history)
        self.assertEqual((body['live_from'], body['cone']), (None, None))  # passing() lists none
        self.live_sleeves({'never-filled': self.holdout()})
        self.assertEqual((self.record(history)['live_from'], self.record(history)['cone']), (None, None))
        self.live_sleeves({'SPY-momentum-secret': self.holdout()})
        alone = self.record(history)['cone']
        self.live_sleeves({'SPY-momentum-secret': self.holdout(), 'never-filled': self.holdout(sr=0.2, vol=0.9)})
        self.assertEqual(self.record(history)['cone'], alone)
        from lab.trading import live
        with patch.object(live, 'passing', side_effect=OSError('/secret/results')), contextlib.redirect_stderr(io.StringIO()):
            body = self.record(history)  # the results files cannot be read: the band drops, the record still answers
        self.assertEqual((body['status'], body['live_from'], body['cone']), ('ok', None, None))
        self.assertNotIn('secret', json.dumps(body))
        for bad in ({'verdict': 'PASS'}, self.holdout(vol=0.0), self.holdout(per_year=52)):
            self.live_sleeves({'SPY-momentum-secret': bad})
            body = self.record(history)
            self.assertEqual((body['live_from'], body['cone']), (None, None), bad)
            self.assertEqual(body['status'], 'ok')

    def test_a_read_failure_is_unavailable_and_never_its_text(self):
        from lab.accounting import fill_nav
        with patch.object(fill_nav, 'history', side_effect=RuntimeError('boom /secret/path SPY')), \
                patch.object(service.traceback, 'print_exc'):
            body = service.public_record()
        self.assertEqual(set(body), {'status', 'at'})
        self.assertEqual(body['status'], 'unavailable')

    def test_a_retired_sleeves_days_and_earlier_epochs_still_count(self):
        base = datetime(2026, 9, 1, 20, tzinfo=timezone.utc)
        series = lambda navs: [[(base + timedelta(days=d)).isoformat(), n] for d, n in enumerate(navs)]
        live = {'fill': series([1.0 + 0.001 * d for d in range(30)])}
        retired = {'fill': series([1.0, 0.9, 0.81]), 'status': 'killed'}  # killed after two -10% days
        reborn = {'fill': series([1.0, 1.0]), 'epochs': [{'fill': series([1.0, 0.95, 0.9025])}]}
        alone = self.record({'live': live})
        both = self.record({'live': live, 'retired': retired, 'reborn': reborn})
        self.assertLess(both['total_return_pct'], alone['total_return_pct'])  # leaving them out would flatter the record
        self.assertLess(both['max_drawdown_pct'], alone['max_drawdown_pct'])
        self.assertIn('retired ones included', both['basis'])

    def test_the_public_record_is_cached_publicly_and_not_cached_when_unavailable(self):
        from lab.accounting import fill_nav
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        with patch.object(fill_nav, 'history', return_value=self.history()), patch.object(fill_nav, 'read', return_value=[]), \
                patch.object(fill_nav, 'read_attestations', return_value=[]):
            conn.request('GET', '/api/public/record')
            r = conn.getresponse(); r.read()
        self.assertEqual(r.getheader('Cache-Control'), 'public, max-age=60')
        conn.request('GET', '/')
        r = conn.getresponse(); r.read()
        self.assertEqual(r.getheader('Cache-Control'), 'no-store')
        conn.close()
        service._PUBLIC_RECORD.update(at=float('-inf'), value=None)
        with patch.object(service, 'public_record', return_value={'status': 'unavailable', 'at': 'x'}) as built:
            self.assertEqual(service.public_record_cached()['status'], 'unavailable')
            service.public_record_cached()
            self.assertEqual(built.call_count, 1)  # held for the short unavailable window
            service._PUBLIC_RECORD['at'] -= 11
            service.public_record_cached()
            self.assertEqual(built.call_count, 2)  # then retried, not held for a minute

    def test_a_caller_during_a_rebuild_does_not_wait_for_it(self):
        service._PUBLIC_RECORD.update(at=float('-inf'), value={'status': 'ok', 'at': 'old'})
        self.assertTrue(service._PUBLIC_RECORD_LOCK.acquire(blocking=False))
        try:
            self.assertEqual(service.public_record_cached(), {'status': 'ok', 'at': 'old'})
        finally:
            service._PUBLIC_RECORD_LOCK.release()

    def test_the_curve_drawdown_months_and_days_are_served_computed(self):
        base = datetime(2026, 9, 28, 20, tzinfo=timezone.utc)
        navs = [1.0, 1.1, 0.99] + [0.99 * 1.01 ** k for k in range(1, 28)]  # +10%, then -10%, then 27 days of +1%
        body = self.record({'a': {'fill': [[(base + timedelta(days=d)).isoformat(), n] for d, n in enumerate(navs)]}})
        self.assertEqual(body['curve'][0], ['2026-09-29', 10.0])
        self.assertEqual(body['curve'][-1][1], round((0.99 * 1.01 ** 27 - 1) * 100, 3))
        self.assertEqual(round(body['curve'][-1][1], 2), body['total_return_pct'])
        self.assertEqual(body['drawdown'][:2], [['2026-09-29', 0.0], ['2026-09-30', -10.0]])
        self.assertEqual(min(v for _, v in body['drawdown']), body['max_drawdown_pct'])
        self.assertTrue(all(v <= 0 for _, v in body['drawdown']))
        self.assertEqual((body['best_day_pct'], body['worst_day_pct']), (10.0, -10.0))
        self.assertEqual(body['months'], [['2026-09', round((1.1 * 0.9 - 1) * 100, 2), 2],
                                          ['2026-10', round((1.01 ** 27 - 1) * 100, 2), 27]])

    def test_cash_is_t_bills_since_the_first_session_or_null_without_rates(self):
        history = self.history()
        body = self.record(history)
        self.assertEqual([d for d, _ in body['cash']], [d for d, _ in body['curve']])
        self.assertEqual(body['cash'][0][1], 0.0)
        days = (datetime.fromisoformat(body['cash'][-1][0]) - datetime.fromisoformat(body['cash'][0][0])).days
        self.assertAlmostEqual(body['cash'][-1][1], 3.65 * days / 365, places=3)
        empty = self.record(history, rates=[])  # the drift job has not read FRED yet
        self.assertEqual((empty['status'], empty['cash'], empty['cash_per10k']), ('ok', None, None))
        self.assertIsNone(self.record(history, rates=[('2026-07-01', 0.04)])['cash'])  # rates stop short: no partial line

    def test_the_funnel_counts_developed_and_not_run_from_the_leaderboard(self):
        board = json.loads((service.REPO / 'lab' / 'results' / 'leaderboard.json').read_text())['experiments']
        verdicts = [e.get('verdict') for e in board]
        funnel = self.record(self.history(days=3))['funnel']
        self.assertEqual((funnel['developed'], funnel['not_run']), (verdicts.count('DEVELOPED'), verdicts.count('NOT_RUN')))
        self.assertEqual(funnel['tested'], funnel['fail'] + funnel['incubate'] + funnel['pass'])

    def test_a_long_record_keeps_the_newest_points_inside_the_payload_budget(self):
        base = datetime(2023, 1, 2, 20, tzinfo=timezone.utc)
        n = service.PUBLIC_RECORD_POINTS + 100
        fill = [[(base + timedelta(days=d)).isoformat(), 1.0 + 0.0001 * d + 0.003 * (d % 2)] for d in range(n)]
        self.live_sleeves({'a': self.holdout()})  # live from the first session: the band spans the whole window
        body = self.record({'a': {'fill': fill}}, rates=[('2022-12-01', 0.04), ('2025-12-31', 0.04)])
        self.assertEqual((len(body['cone']), body['cone'][-1][0]), (service.PUBLIC_RECORD_POINTS, body['as_of']))
        self.assertEqual(service.PUBLIC_RECORD_POINTS, 750)
        for key in ('series', 'curve', 'drawdown', 'cash'):
            self.assertEqual(len(body[key]), service.PUBLIC_RECORD_POINTS, key)
            self.assertEqual(body[key][-1][0], body['as_of'], key)
        self.assertEqual(sum(s for _, _, s in body['months']), body['sessions'])  # months cover the whole record
        self.assertGreater(body['cash'][0][1], 0)  # still counted from the first session, not the window's start
        self.assertEqual(len(body['rolling_sharpe']['series']), body['sessions'] - 125)  # every full window, inside the cap
        self.assertLess(len(json.dumps(body, separators=(',', ':'))), 160_000)  # payload budget: 160 KB at the cap (125 KB before the cone, #3262)

    def test_the_worst_five_drawdowns_are_served_deepest_first_with_recovery_or_not_yet(self):
        base = datetime(2026, 9, 1, 20, tzinfo=timezone.utc)
        moves = [-0.02, 0.03] + [0.0] * 3 + [-0.10, 0.05, 0.06] + [0.0] * 3 + [-0.05, 0.06] + [-0.01, 0.02] + [-0.03, 0.04] \
            + [-0.04, 0.05] + [0.001] * 8 + [-0.08, 0.01]  # seven dips: six recover, the last (-8%) is still open
        navs = [1.0]
        for m in moves:
            navs.append(navs[-1] * (1 + m))
        dates = [(base + timedelta(days=d)).date().isoformat() for d in range(len(navs))]
        body = self.record({'a': {'fill': [[(base + timedelta(days=d)).isoformat(), n] for d, n in enumerate(navs)]}})
        rows = body['drawdowns']
        self.assertEqual([r['depth_pct'] for r in rows], [-10.0, -8.0, -5.0, -4.0, -3.0])  # the -2% and -1% dips drop out
        self.assertEqual(rows[0], {'peak': dates[5], 'trough': dates[6], 'recovery': dates[8], 'depth_pct': -10.0, 'sessions': 3})
        self.assertEqual(rows[1], {'peak': dates[len(moves) - 2], 'trough': dates[len(moves) - 1], 'recovery': None,
                                   'depth_pct': -8.0, 'sessions': 2})  # "not yet": counted to the newest session
        self.assertEqual(min(r['depth_pct'] for r in rows), body['max_drawdown_pct'])  # the same peak-to-trough as the headline

    def test_a_record_that_opens_below_its_start_dates_the_peak_at_the_first_session(self):
        base = datetime(2026, 9, 1, 20, tzinfo=timezone.utc)
        navs = [1.0, 0.95, 0.97, 1.01] + [1.01 + 0.001 * k for k in range(1, 25)]
        body = self.record({'a': {'fill': [[(base + timedelta(days=d)).isoformat(), n] for d, n in enumerate(navs)]}})
        self.assertEqual(body['drawdowns'], [{'peak': '2026-09-02', 'trough': '2026-09-02', 'recovery': '2026-09-04',
                                              'depth_pct': -5.0, 'sessions': 3}])

    def test_the_rolling_sharpe_is_too_early_under_126_sessions(self):
        body = self.record(self.history(days=60))
        self.assertEqual(body['rolling_sharpe'], {'status': 'early', 'window': 126, 'sessions': 59, 'per_year': None,
                                                  'latest': None, 'series': None})

    def test_the_rolling_sharpe_from_126_sessions_is_the_metrics_sharpe_of_each_window(self):
        import pandas as pd
        from lab.research import metrics
        body = self.record(self.history(days=200))
        sharpe = body['rolling_sharpe']
        self.assertEqual((sharpe['status'], sharpe['window'], sharpe['sessions']), ('ok', 126, 199))
        self.assertEqual(len(sharpe['series']), 199 - 126 + 1)
        self.assertEqual(sharpe['series'][-1], [body['as_of'], sharpe['latest']])
        days = service._record_days(self.history(days=200))
        tail = pd.Series([r for _, r in days[-126:]], index=pd.DatetimeIndex([d for d, _ in days[-126:]]))
        self.assertEqual(sharpe['per_year'], 365)  # calendar-day record: every day of the week has a fill
        self.assertEqual(sharpe['latest'], round(metrics.sharpe(tail, 365), 2))

    def test_beta_and_correlation_to_us_stocks_are_served_under_a_generic_label(self):
        history = self.history(days=60, sleeves=('a',))
        body = self.record(history, stocks=self.benchmark_job(self.stocks(history, beta=0.5)))
        vs = body['vs_stocks']  # the GLD sleeve's closes (a straight line) would break the perfect fit if they counted
        self.assertEqual((vs['status'], vs['label'], vs['beta'], vs['correlation']), ('ok', 'US stocks', 0.5, 1.0))
        self.assertEqual(vs['as_of'], max(self.stocks(history)))
        noisy = self.record(history, stocks=self.benchmark_job(self.stocks(history, beta=0.5, noise=0.01)))['vs_stocks']
        self.assertLess(noisy['correlation'], 1.0)
        self.assertGreater(noisy['correlation'], 0.0)

    def test_beta_is_early_under_twenty_paired_sessions_and_unavailable_without_the_job(self):
        history = self.history(days=60, sleeves=('a',))
        short = dict(sorted(self.stocks(history).items())[-12:])
        vs = self.record(history, stocks=self.benchmark_job(short))['vs_stocks']
        self.assertEqual((vs['status'], vs['sessions'], vs['beta'], vs['correlation']), ('early', 11, None, None))
        for job in ({}, self.benchmark_job(self.stocks(history), error='Timeout: reference read failed'), self.benchmark_job({})):
            missing = self.record(history, stocks=job)
            self.assertEqual(missing['status'], 'ok')  # the record still serves; only the stocks block says so
            self.assertEqual((missing['vs_stocks']['status'], missing['vs_stocks']['beta']), ('unavailable', None))
            self.assertNotIn('Timeout', json.dumps(missing))  # never the reason text

    def test_a_weekend_of_paper_days_rides_into_the_next_stock_session(self):
        history = self.history(days=60, sleeves=('a',))
        days = dict(service._record_days(history))
        dates = sorted(self.stocks(history))
        prices = {d: 100.0 * (1 + 0.001 * i) for i, d in enumerate(dates)}
        import statistics
        with patch('statistics.covariance', wraps=statistics.covariance) as cov:
            self.record(history, stocks=self.benchmark_job(prices))
        paper = cov.call_args.args[0]
        monday = next(i for i, d in enumerate(dates[1:]) if datetime.fromisoformat(d).weekday() == 0)
        friday, mon = dates[monday], dates[monday + 1]
        between = [r for d, r in sorted(days.items()) if friday < d <= mon]
        self.assertEqual(len(between), 3)  # Saturday, Sunday and Monday compound into one pair
        self.assertAlmostEqual(paper[monday], __import__('math').prod(1 + r for r in between) - 1)

    def test_the_record_is_the_compounded_mean_of_daily_fill_returns(self):
        base = datetime(2026, 9, 1, 20, tzinfo=timezone.utc)
        navs = [1.0, 1.1, 0.99] + [0.99 * 1.01 ** k for k in range(1, 28)]  # +10%, then -10%, then 27 days of +1%
        fill = [[(base + timedelta(days=d)).isoformat(), n] for d, n in enumerate(navs)]
        body = self.record({'a': {'fill': fill}})
        self.assertEqual(body['sessions'], 29)
        self.assertEqual(body['max_drawdown_pct'], -10.0)
        self.assertEqual((body['up_days'], body['down_days']), (28, 1))
        self.assertAlmostEqual(body['total_return_pct'], round((0.99 * 1.01 ** 27 - 1) * 100, 2), places=2)


class SessionLoginGateTests(unittest.TestCase):
    """#510: the dashboard login is terminal/auth.py. ``GATES`` and ``WRITES`` pin every route's gate per credential.

    Before (340260f), the same except for three things. A session cookie opened nothing: every protected route answered
    it as ``none``. A refused page (``/``, ``/v2.html``) answered a JSON 401 where it now answers 303 to ``/login``. Every
    refused dashboard route carried ``WWW-Authenticate: Basic`` (the browser prompt embedded browsers lose); none does
    now. HEAD and OPTIONS answered the base class's 501 and now answer 405 like PUT. Unchanged: /healthz is public,
    the analyst token reads /api/* but not evidence or decisions, only the
    analyst token writes the inbox, the owner's explicitly sent Basic header still works (``DESK_AUTH_LEGACY_BASIC=1``,
    the default). /api/snapshot and its read token were removed (2026-11-09): the route is unknown (404 behind a
    login) and the old token, still set here as ``read``, opens nothing. The views are stubbed: these tests measure
    gates, not payloads. Test-only credentials."""
    ANALYST = 'fixture-analyst-token-with-32-characters!'
    READ = 'fixture-read-token-with-at-least-32-chars'
    WRONG = 'Basic ' + base64.b64encode(b'desk:wrong-password-with-32-characters!').decode()
    COLUMNS = ('none', 'wrong', 'basic', 'session', 'analyst', 'read')
    LOGIN = '303 /login'
    SHIPPED = '200' if (service.STATIC / 'session-access.js').is_file() else '404'
    #                                               none        wrong       basic     session   analyst     read
    GATES = {'/healthz':                           ('200',      '200',      '200',    '200',    '200',      '200'),
             '/healthz?verbose=1':                 ('401',      '401',      '404',    '404',    '401',      '401'),
             '/api/snapshot':                      ('401',      '401',      '404',    '404',    '404',      '401'),
             '/':                                  ('200',      '200',      '200',    '200',    '200',      '200'),  # signed out: the intro (#3153)
             '/v2.html':                           (LOGIN,      LOGIN,      '302 /',  '302 /',  LOGIN,      LOGIN),
             '/v2.js':                             ('401',      '401',      '200',    '200',    '401',      '401'),
             '/style.css':                         ('401',      '401',      '200',    '200',    '401',      '401'),
             # Astra's session-expiry module (#510) is a page module like /v2.js: a bare 401 without a login, never served or
             # redirected; with one, 200 once it ships, 404 until then (test_the_session_access_module_is_gated_like_every_module)
             '/session-access.js':                 ('401',      '401',      SHIPPED,  SHIPPED,  '401',      '401'),
             '/index.html':                        ('401',      '401',      '404',    '404',    '401',      '401'),
             '/api/desk':                          ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/pulse':                         ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/research':                      ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/system':                        ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/system?view=sources':           ('401',      '401',      '200',    '200',    '200',      '401'),  # #538 B4: the same gate
             '/api/desk?view=core':                ('401',      '401',      '200',    '200',    '200',      '401'),  # R3-BB-15: as /api/desk
             '/api/market_read':                   ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/desk?fields=at':                ('401',      '401',      '200',    '200',    '200',      '401'),  # as /api/desk
             '/api/openapi.json':                  ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/list?kind=positions':           ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/detail?kind=plan':              ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/bars?symbol=SPY':               ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/markets/cross?coin=BTC':        ('401',      '401',      '200',    '200',    '200',      '401'),
             '/api/evidence?kind=verdict&id=x':    ('401',      '401',      '200',    '200',    '401',      '401'),
             # #490 notify-1: a dashboard read like /api/evidence; the analyst and read tokens open neither
             '/api/notifications':                 ('401',      '401',      '200',    '200',    '401',      '401'),
             '/api/notifications?limit=50&category=all': ('401', '401',    '200',    '200',    '401',      '401'),
             # the trading journal (lab/desk/pnl_calendar.py): a dashboard read as /api/notifications
             '/api/journal':                       ('401',      '401',      '200',    '200',    '401',      '401'),
             '/api/journal?month=2026-10':         ('401',      '401',      '200',    '200',    '401',      '401'),
             '/api/nope':                          ('401',      '401',      '404',    '404',    '404',      '401')}
    WRITES = {('POST', '/api/inbox?kind=brief'):   ('401',      '401',      '401',    '401',    '200',      '401'),
              ('POST', '/api/desk'):               ('405',      '405',      '405',    '405',    '405',      '405'),
              ('POST', '/api/snapshot'):           ('405',      '405',      '405',    '405',    '405',      '405'),
              ('PUT', '/api/inbox?kind=brief'):    ('405',      '405',      '405',    '405',    '405',      '405'),
              ('DELETE', '/api/desk'):             ('405',      '405',      '405',    '405',    '405',      '405'),
              ('HEAD', '/'):                       ('405',      '405',      '405',    '405',    '405',      '405'),
              ('OPTIONS', '/api/inbox'):           ('405',      '405',      '405',    '405',    '405',      '405')}

    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.now = 1000.0
        self.written = []
        env = {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'DESK_ANALYST_TOKEN': self.ANALYST, 'DESK_READ_TOKEN': self.READ,
               'DESK_AUTH_ORIGIN': self.origin, 'DESK_AUTH_LEGACY_BASIC': '1', 'DESK_CODEX_PASSWORD_HASH': '',
               'DESK_CLAUDE_PASSWORD_HASH': '', 'DESK_OWNER_TOKEN': '', 'STAGING': '', 'STAGING_PUBLIC': ''}
        ok = lambda *_: (200, {'ok': 1})
        for p in (patch.dict(os.environ, env), patch.object(service, 'DEV', False),
                  # the loopback origin is test-only (terminal/auth.py); production requires HTTPS
                  patch.object(service, 'AUTH', service.auth.AuthManager(clock=lambda: self.now, allow_loopback_http=True)),
                  patch.object(service, 'LIFECYCLE', None),
                  patch.dict(service.Handler.API, {path: (lambda: {'ok': 1}) for path in service.Handler.API}),
                  patch.dict(service.Handler.QUERY_API, {path: ok for path in service.Handler.QUERY_API}),
                  patch.dict(service.Handler.VIEW_API, {path: (lambda q: (200, {'ok': 1})) for path in service.Handler.VIEW_API}),
                  patch.object(service, 'market_response', ok), patch.object(service, 'markets_cross', ok),
                  patch.object(service, 'api_evidence', ok),
                  patch.object(service, 'api_notifications', ok), patch.object(service, 'api_journal', ok),
                  patch.object(service, 'health', return_value={'ok': 1}),
                  patch.object(service, 'inbox_write', side_effect=lambda kind, body: self.written.append(kind) or {'ok': True})):
            p.start()
            self.addCleanup(p.stop)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), self.thread.join()))

    def call(self, method, path, headers=None, body=None):
        """One request, redirects not followed: (status, headers, body)."""
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            if body is not None:
                headers = {'Content-Type': 'application/json', **(headers or {})}
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, r.msg, r.read()
        finally:
            conn.close()

    def gate(self, method, path, headers=None):
        status, head, _ = self.call(method, path, headers, b'{}' if method == 'POST' else None)
        return f"{status} {head['Location']}" if head['Location'] else str(status)

    def login(self, name='desk', password=PASSWORD):
        body = json.dumps({'username': name, 'password': password}).encode()
        status, head, _ = self.call('POST', '/auth/login', {'Origin': self.origin, 'X-Desk-Login': '1'}, body)
        self.assertEqual(status, 200)
        return head['Set-Cookie'].split(';', 1)[0]

    def credentials(self, cookie):
        return dict(zip(self.COLUMNS, ({}, {'Authorization': self.WRONG}, {'Authorization': AUTH}, {'Cookie': cookie},
                                       {'Authorization': 'Bearer ' + self.ANALYST}, {'Authorization': 'Bearer ' + self.READ})))

    def assert_clean(self, head, body, secrets, where):
        """No challenge, no cross-origin grant, no cookie, the security headers once, no secret or session id."""
        for name in ('WWW-Authenticate', 'Access-Control-Allow-Origin', 'Set-Cookie'):
            self.assertIsNone(head[name], f'{where}: {name}')
        self.assertEqual(head.get_all('Strict-Transport-Security'), ['max-age=31536000'], where)
        self.assertEqual(head.get_all('Referrer-Policy'), ['no-referrer'], where)
        text = body.decode('latin-1') + str(head)
        for secret in secrets:
            self.assertNotIn(secret, text, where)

    def test_every_route_gate_per_credential(self):
        cookie = self.login()
        secrets = (PASSWORD, self.ANALYST, self.READ, cookie.split('=', 1)[1])
        creds = self.credentials(cookie)
        for (method, path), row in [(('GET', path), row) for path, row in self.GATES.items()] + list(self.WRITES.items()):
            # Rows a minute apart: each row's wrong Basic is one sign-in failure, and a right Basic no longer clears them
            # (#522), so twenty rows in one minute would reach the limit. The session's 30-minute idle timer never lapses.
            self.now += service.auth.RATE_WINDOW
            for column, expected in zip(self.COLUMNS, row):
                where = f'{method} {path} with {column}'
                status, head, body = self.call(method, path, creds[column], b'{}' if method == 'POST' else None)
                self.assertEqual(f"{status} {head['Location']}" if head['Location'] else str(status), expected, where)
                self.assert_clean(head, body, secrets, where)
                if status == 401:
                    self.assertIn(json.loads(body)['error'], ('authentication_required', 'dashboard_auth_required',
                                                              'read_token_required', 'analyst_token_required'), where)
                if status == 303:
                    self.assertEqual(body, b'', where)  # no page, no module list
        self.assertEqual(self.written, ['brief'])  # the analyst token's post, and nothing else reached the inbox

    def test_every_page_goes_to_login_and_every_other_file_is_a_bare_401(self):
        for path, (_, mime) in service.Handler.FILES.items():
            if path == '/' or path in service.INTRO_FILES:  # signed out '/' and the intro's own files are public (#3153, PublicIntroTests)
                continue
            self.assertEqual(self.gate('GET', path), self.LOGIN if mime.startswith('text/html') else '401', path)
        self.assertEqual(self.gate('GET', '/v2.html#alpha'), self.LOGIN)  # fixed Location: nothing requested is reflected
        self.assertEqual(self.gate('GET', '/?next=https://example.test/'), self.LOGIN)

    def test_the_session_access_module_is_gated_like_every_module(self):
        """Handler.FILES lists Astra's /session-access.js (#510): without a login a bare 401 (not served, not sent to
        /login, no challenge), as /v2.js; with one, a 404 until the module ships, then the module as JavaScript."""
        self.assertEqual(service.Handler.FILES['/session-access.js'], ('session-access.js', 'text/javascript'))
        with tempfile.TemporaryDirectory() as d, patch.object(service, 'STATIC', Path(d)):
            cookie = {'Cookie': self.login()}
            for headers in ({}, {'Authorization': self.WRONG}, {'Authorization': 'Bearer ' + self.ANALYST}):
                status, head, body = self.call('GET', '/session-access.js', headers)
                self.assertEqual((status, json.loads(body), head['Location'], head['WWW-Authenticate']),
                                 (401, {'error': 'authentication_required'}, None, None), headers)
            self.assertEqual((self.gate('GET', '/session-access.js', cookie), self.gate('GET', '/session-access.js', {'Authorization': AUTH})),
                             ('404', '404'))
            (Path(d) / 'session-access.js').write_text('export const x = 1;\n', newline='\n')
            status, head, body = self.call('GET', '/session-access.js', cookie)
            self.assertEqual((status, head['Content-Type'], body), (200, 'text/javascript', b'export const x = 1;\n'))
            self.assertEqual(self.gate('GET', '/session-access.js'), '401')

    def test_a_session_reads_the_dashboard_and_never_the_inbox(self):
        codex = 'fixture-codex-viewer-password-with-32-chars'
        with patch.dict(os.environ, {'DESK_CODEX_PASSWORD_HASH': service.auth.password_hash(codex, b'0123456789abcdef')}):
            for name, password in (('desk', PASSWORD), ('codex', codex)):
                cookie = {'Cookie': self.login(name, password)}
                for path in ('/', '/api/desk', '/api/evidence?kind=verdict&id=x'):
                    self.assertEqual(self.gate('GET', path, cookie), '200', (name, path))
                self.assertEqual(self.gate('GET', '/api/snapshot', cookie), '404', name)  # removed 2026-11-09
                status, _, body = self.call('POST', '/api/inbox?kind=ideas', cookie, b'{}')
                self.assertEqual((status, json.loads(body)), (401, {'error': 'analyst_token_required'}), name)
                # a cookie alongside the analyst token is ambiguous to the login, and adds nothing to the token
                both = {**cookie, 'Authorization': 'Bearer ' + self.ANALYST}
                self.assertEqual(self.gate('GET', '/api/evidence?kind=verdict&id=x', both), '401', name)
                self.assertEqual(self.gate('GET', '/api/desk', both), '200', name)
        self.assertEqual(self.written, [])

    def test_an_owner_made_guest_reads_the_dashboard_until_revoked(self):
        """#3256 over real HTTP: the owner creates a guest on the account page's routes (no-store), the guest reads the
        dashboard and never the inbox, and a revoke ends its session on the next request."""
        owner = {'Cookie': self.login()}
        csrf = json.loads(self.call('GET', '/auth/session', owner)[2])['csrf']
        post = {**owner, 'Origin': self.origin, 'X-CSRF-Token': csrf}
        status, head, body = self.call('POST', '/auth/guests', post, json.dumps({'label': 'Visitor'}).encode())
        made = json.loads(body)
        self.assertEqual((status, head['Cache-Control']), (200, 'no-store'))
        guest = {'Cookie': self.login(made['username'], made['password'])}
        for path in ('/', '/api/desk'):
            self.assertEqual(self.gate('GET', path, guest), '200', path)
        self.assertEqual(self.call('POST', '/api/inbox?kind=ideas', guest, b'{}')[0], 401)
        self.assertEqual(self.call('GET', '/auth/guests', guest)[0], 403)
        listed = self.call('GET', '/auth/guests', owner)[2]
        self.assertNotIn(made['password'].encode(), listed)
        revoke = json.dumps({'username': made['username']}).encode()
        self.assertEqual(json.loads(self.call('POST', '/auth/guests/revoke', post, revoke)[2])['sessions_ended'], 1)
        self.assertEqual(self.gate('GET', '/api/desk', guest), '401')
        self.assertEqual(self.written, [])

    def test_owner_basic_is_proactive_only_and_off_when_the_migration_flag_is_0(self):
        """``curl -u`` and ops scripts send Basic up front; with no challenge, only they keep working (#510 review)."""
        basic = {'Authorization': AUTH}
        without = {k: v for k, v in os.environ.items() if k != 'DESK_AUTH_LEGACY_BASIC'}
        with patch.dict(os.environ, without, clear=True):  # unset means on
            self.assertEqual((self.gate('GET', '/', basic), self.gate('GET', '/api/desk', basic)), ('200', '200'))
        with patch.dict(os.environ, {'DESK_AUTH_LEGACY_BASIC': '0'}):
            self.assertEqual(self.gate('GET', '/v2.html', basic), self.LOGIN)
            status, head, body = self.call('GET', '/api/desk', basic)
            self.assertEqual((status, json.loads(body), head['WWW-Authenticate']), (401, {'error': 'authentication_required'}, None))
            self.assertEqual(self.gate('GET', '/api/evidence?kind=verdict&id=x', basic), '401')
            self.assertEqual(self.gate('GET', '/api/desk', {'Cookie': self.login()}), '200')  # sessions are unaffected

    def test_legacy_basic_guesses_share_the_form_login_limit_on_every_route(self):
        """#522 step 2 (SEC155 AUTH-1). Before, a client the form had locked out could keep guessing the owner password
        with Basic on any route: 401 or 303 when wrong, 200 when right, never a 429. Now every explicit Basic check counts
        in the form's (client, desk) bucket. After ten failures from one client, however they are spread over pages, API
        reads, /auth/session, a login's carried header and the form, the next check answers 429 rate_limited with
        Retry-After on every route, pages included, the right password too, with no challenge. A session cookie, the
        analyst token and another client are unaffected. A right Basic read clears nothing; the window's end does."""
        basic, wrong = {'Authorization': AUTH}, {'Authorization': self.WRONG}
        cookie = {'Cookie': self.login()}
        form = {'Origin': self.origin, 'X-Desk-Login': '1'}
        owner = json.dumps({'username': 'desk', 'password': PASSWORD}).encode()
        guess = json.dumps({'username': 'desk', 'password': 'wrong-guess'}).encode()
        for path in ('/api/desk', '/v2.html', '/v2.js', '/api/evidence?kind=verdict&id=x', '/healthz?verbose=1'):
            self.assertIn(self.gate('GET', path, wrong), ('401', self.LOGIN), path)
        self.assertEqual(self.call('GET', '/auth/session', wrong)[0], 400)
        self.assertEqual(self.call('POST', '/auth/login', {**form, **wrong}, owner)[0], 400)
        for _ in range(3):
            self.assertEqual(self.call('POST', '/auth/login', form, guess)[0], 401)
        for method, path, headers, body in (('GET', '/api/desk', basic, None), ('GET', '/', basic, None),
                                            ('GET', '/v2.html', basic, None), ('GET', '/style.css', basic, None),
                                            ('GET', '/api/desk', wrong, None), ('GET', '/auth/session', basic, None),
                                            ('POST', '/auth/login', {**form, **basic}, owner), ('POST', '/auth/login', form, owner)):
            where = f"{method} {path} with {({AUTH: 'the right Basic', self.WRONG: 'a wrong Basic'}).get(headers.get('Authorization'), 'the form')}"
            status, head, raw = self.call(method, path, headers, body)
            self.assertEqual((status, json.loads(raw)), (429, {'error': 'rate_limited'}), where)
            self.assertTrue(0 < int(head['Retry-After']) <= service.auth.RATE_WINDOW + 1, where)
            self.assertIsNone(head['Location'], where)
            self.assert_clean(head, raw, (PASSWORD, cookie['Cookie'].split('=', 1)[1]), where)
        self.assertEqual(self.gate('GET', '/api/desk', cookie), '200')  # no Basic header, no Basic check
        self.assertEqual(self.gate('GET', '/api/desk', {'Authorization': 'Bearer ' + self.ANALYST}), '200')
        with patch.dict(os.environ, {'DESK_TRUST_REAL_IP': '1'}):
            self.assertEqual(self.gate('GET', '/api/desk', {**basic, 'X-Real-IP': '203.0.113.8'}), '200')  # another client
            self.assertEqual(self.gate('GET', '/api/desk', {**basic, 'X-Real-IP': '127.0.0.1'}), '429')  # the same one
        self.now += service.auth.RATE_WINDOW
        self.assertEqual((self.gate('GET', '/api/desk', basic), self.gate('GET', '/', basic)), ('200', '200'))

    def test_background_polling_keeps_a_session_until_its_absolute_limit_and_idling_ends_it(self):
        """The terminal polls every 30 s; each authenticated read refreshes the idle timer, never the owner's
        absolute 30 days (docs/operations/auth.md). An expired session gets the same answer as none."""
        cookie = {'Cookie': self.login()}
        for _ in range(service.auth.OWNER_SESSION_SECONDS // (29 * 60) - 1):  # a read every 29 minutes
            self.now += 29 * 60
            self.assertEqual(self.gate('GET', '/api/desk', cookie), '200')
        self.now = 1000.0 + service.auth.OWNER_SESSION_SECONDS
        self.assertEqual((self.gate('GET', '/api/desk', cookie), self.gate('GET', '/v2.html', cookie)), ('401', self.LOGIN))
        cookie = {'Cookie': self.login()}
        self.now += service.auth.OWNER_IDLE_SECONDS  # the owner's idle limit without a request
        self.assertEqual((self.gate('GET', '/api/desk', cookie), self.gate('GET', '/v2.html', cookie)), ('401', self.LOGIN))

    def test_login_routes_belong_to_auth_for_every_method_and_never_reach_the_inbox(self):
        status, head, body = self.call('GET', '/login')
        self.assertEqual((status, head.get_content_type()), (200, 'text/html'))
        self.assert_clean(head, body, (PASSWORD,), 'GET /login')
        self.assertEqual(json.loads(self.call('GET', '/auth/session')[2]), {'authenticated': False, 'legacy_basic_active': False})
        wrong = json.dumps({'username': 'desk', 'password': 'wrong'}).encode()
        for method, path, body, expected in (('POST', '/auth/login', wrong, '401'), ('PUT', '/auth/login', None, '405'),
                                             ('HEAD', '/login', None, '405'), ('OPTIONS', '/auth/login', None, '405'),
                                             ('DELETE', '/auth/logout', None, '405'), ('POST', '/auth/nope', b'{}', '404'),
                                             ('GET', '/auth', None, '404'), ('POST', '/login', b'{}', '405')):
            status, head, _ = self.call(method, path, {'Origin': self.origin, 'X-Desk-Login': '1'}, body)
            self.assertEqual(str(status), expected, (method, path))
            self.assertIsNone(head['WWW-Authenticate'], (method, path))
            self.assertIsNone(head['Access-Control-Allow-Origin'], (method, path))
        self.assertEqual(self.written, [])

    def test_public_staging_is_unchanged(self):
        cookie = {'Cookie': self.login()}
        with patch.dict(os.environ, {'STAGING': '1', 'STAGING_PUBLIC': '1'}):
            for path in ('/', '/v2.js', '/api/desk', '/api/evidence?kind=verdict&id=x', '/api/nope'):
                self.assertEqual(self.gate('GET', path), '200' if path != '/api/nope' else '404', path)
            self.assertEqual(self.gate('GET', '/v2.html'), '302 /')
            self.assertEqual((self.gate('GET', '/api/snapshot'), self.gate('GET', '/api/snapshot', {'Authorization': 'Bearer ' + self.READ})),
                             ('404', '404'))  # removed 2026-11-09: unknown even with the old read token
            self.assertEqual(self.gate('POST', '/api/inbox?kind=brief'), '401')
            self.assertEqual(self.gate('POST', '/api/inbox?kind=brief', cookie), '401')
            self.assertEqual(self.gate('POST', '/api/inbox?kind=brief', {'Authorization': 'Bearer ' + self.ANALYST}), '200')
        self.assertEqual(self.written, ['brief'])

    def test_an_analyst_token_that_collides_with_another_credential_opens_nothing(self):
        """Equal to the dashboard password or the owner token, or matching a viewer's password hash, the analyst token
        neither reads nor writes. Before (340260f) it was checked
        against nothing. A collision also withdraws the credential it collides with (auth.credential_is_distinct)."""
        viewer = service.auth.password_hash(self.ANALYST, b'0123456789abcdef')
        bearer = {'Authorization': 'Bearer ' + self.ANALYST}
        for env in ({'DESK_DASHBOARD_PASSWORD': self.ANALYST}, {'DESK_OWNER_TOKEN': self.ANALYST},
                    {'DESK_CODEX_PASSWORD_HASH': viewer}, {'DESK_CLAUDE_PASSWORD_HASH': viewer}):
            with patch.dict(os.environ, env):
                self.assertFalse(service.analyst_authorized(bearer['Authorization']), env)
                self.assertEqual((self.gate('GET', '/api/desk', bearer), self.gate('POST', '/api/inbox?kind=brief', bearer)),
                                 ('401', '401'), env)
        self.assertEqual(self.written, [])
        self.assertEqual(self.gate('POST', '/api/inbox?kind=brief', bearer), '200')  # distinct again: unchanged
        with patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': self.ANALYST}):
            self.assertEqual(self.gate('GET', '/api/desk', {'Authorization': 'Basic ' + base64.b64encode(
                ('desk:' + self.ANALYST).encode()).decode()}), '401')  # the owner login is withdrawn too


class StartupLoginConfigTests(unittest.TestCase):
    """#510: main() validates the login (terminal/auth.py ``validate_config``) before the scheduler starts, only when a
    login is required: never under DESK_ENV=dev or public staging. A refusal names a fixed code, never a value."""
    OWNER = 'fixture-owner-password-with-32-characters'

    def setUp(self):
        once = patch.object(scheduler, '_WORKER', None)  # each boot reaches DESK_PAUSE, not a leaked loop (#496)
        once.start()
        self.addCleanup(once.stop)

    def boot(self, env):
        with patch.dict(os.environ, {'STAGING': '', 'STAGING_PUBLIC': '', 'DESK_PAUSE': '1', 'PORT': '0',
                                     'DESK_AUTH_ORIGIN': '', 'DESK_ANALYST_TOKEN': '',
                                     'DESK_OWNER_TOKEN': '', 'DESK_CODEX_PASSWORD_HASH': '',
                                     'DESK_CLAUDE_PASSWORD_HASH': '', 'ALPACA_STRATEGY_KEY': '', 'ALPACA_STRATEGY_SECRET': '',
                                     'ALPACA_DATA_KEY': '', 'ALPACA_DATA_SECRET': '', **env}), \
                patch.object(service, 'DEV', False), patch.object(scheduler, 'DEV', False), \
                patch.object(service, 'LIFECYCLE', None), \
                patch('pathlib.Path.read_text', return_value=f'x {scheduler.DATA} ext4 rw 0 0\n'), \
                patch.object(service, 'ThreadingHTTPServer') as server, \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            server.return_value.serve_forever.side_effect = lambda: None
            try:
                service.main()
                return 'served', out.getvalue() + err.getvalue()
            except RuntimeError as e:
                return str(e), out.getvalue() + err.getvalue()

    def test_a_login_that_cannot_work_stops_the_start_and_names_no_secret(self):
        good = {'DESK_DASHBOARD_PASSWORD': self.OWNER, 'DESK_AUTH_ORIGIN': 'https://desk.example.test'}
        self.assertEqual(self.boot(good)[0], 'served')
        # #1605: DESK_AUTH_ORIGIN is the only origin; a platform domain alone no longer starts the login.
        self.assertIn('authentication_not_configured',
                      self.boot({'DESK_DASHBOARD_PASSWORD': self.OWNER, 'PUBLIC_DOMAIN': 'desk.example.test'})[0])
        for env, code in (({'DESK_DASHBOARD_PASSWORD': self.OWNER}, 'authentication_not_configured'),
                          ({**good, 'DESK_AUTH_ORIGIN': 'http://desk.example.test'}, 'authentication_not_configured'),
                          ({**good, 'DESK_DASHBOARD_PASSWORD': 'fixture-short-pw'}, 'dashboard_authentication_required'),
                          ({**good, 'DESK_ANALYST_TOKEN': self.OWNER}, 'dashboard_authentication_required'),
                          ({**good, 'DESK_CODEX_PASSWORD_HASH': 'scrypt-v1$not-a-hash'}, 'invalid_dashboard_credentials')):
            message, printed = self.boot(env)
            self.assertIn('dashboard_authentication_required: ' + code, message, env)
            for value in env.values():
                if value not in ('https://desk.example.test', 'http://desk.example.test'):
                    self.assertNotIn(value, message + printed, env)

    def test_public_staging_and_dev_never_validate_the_login(self):
        refuse = patch.object(service.AUTH, 'validate_config', side_effect=AssertionError('validated'))
        with refuse:
            self.assertEqual(self.boot({'STAGING': '1', 'STAGING_PUBLIC': '1', 'DESK_DASHBOARD_PASSWORD': ''})[0], 'served')
        with refuse, patch.dict(os.environ, {'STAGING': '', 'PORT': '0'}), patch.object(service, 'DEV', True), \
                patch.object(scheduler, 'DEV', True), patch.object(service, 'ThreadingHTTPServer') as server, \
                contextlib.redirect_stdout(io.StringIO()):
            server.return_value.serve_forever.side_effect = lambda: None
            service.main()
        # private staging validates like production
        self.assertIn('authentication_not_configured', self.boot({'STAGING': '1', 'DESK_DASHBOARD_PASSWORD': self.OWNER})[0])


class LeanFeedTransferTests(unittest.TestCase):
    """Critic 2026-10-07 BB-09 (slice lean-feeds-and-noise): /api/desk was 444 KB, sent uncompressed with no-store every
    30 s. A JSON body over 1 KB is gzipped for a client that accepts it (``Vary: Accept-Encoding``); a dashboard read
    that answers 200 is ``private, no-cache`` with a strong ETag over the uncompressed body and answers a matching
    ``If-None-Match`` with 304 and no body; owner-only reads, errors and pages keep no-store; a client that sends no
    ``Accept-Encoding`` (the routines' urllib, ops/jobs/alerts.py, the dev proxy) gets the plain body as before. Views are
    stubbed: these tests measure the transfer, not the payloads."""
    BIG = {'rows': [{'symbol': f'S{i:03d}', 'note': 'x' * 40} for i in range(60)]}  # about 4 KB of JSON
    SMALL = {'ok': 1}
    TOKEN = 'fixture-analyst-token-with-32-characters!'

    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        big = lambda *_: (200, self.BIG)
        for p in (patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'DESK_ANALYST_TOKEN': self.TOKEN, 'STAGING': '',
                                          'STAGING_PUBLIC': ''}),
                  patch.object(service, 'DEV', False), patch.object(service, 'LIFECYCLE', None),
                  patch.dict(service.Handler.API, {'/api/research': lambda: self.BIG, '/api/pulse': lambda: self.SMALL}),
                  patch.object(service, 'api_evidence', big),
                  patch.object(service, 'api_notifications', big), patch.object(service, 'api_journal', big)):
            p.start()
            self.addCleanup(p.stop)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), self.thread.join()))
        self.plain = json.dumps(self.BIG, default=str).encode()

    def call(self, path, headers=None, method='GET', auth=AUTH):
        """One request with exactly these headers (``Accept-Encoding: identity`` unless given): (status, headers, raw body)."""
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            conn.request(method, path, headers={'Accept-Encoding': 'identity', **({'Authorization': auth} if auth else {}), **(headers or {})})
            r = conn.getresponse()
            return r.status, r.msg, r.read()
        finally:
            conn.close()

    def test_forward_benchmark_detail_revalidates_without_new_request_stamp(self):
        summary = {'meta': {'status': 'ok'}, 'fill': {'basis': 'modelled'}, 'model': {'basis': 'modelled'}}
        value = {'sleeves': {'fixture': summary}, 'details': {'fixture': {'columns': ['date'], 'rows': [['2026-10-08']]}}}
        with patch.dict(service.JOBS['forward_benchmark'], value=value, error=None, restored=None, ok_at=service.now_iso()):
            path = '/api/detail?kind=forward_benchmark&name=fixture'
            code, head, raw = self.call(path)
            self.assertEqual(code, 200)
            self.assertNotIn('at', json.loads(raw))
            code, _, raw = self.call(path, {'If-None-Match': head['ETag']})
            self.assertEqual((code, raw), (304, b''))
            with patch.dict(service.JOBS['forward_benchmark'], error='fixture provider failure'):
                code, changed, raw = self.call(path, {'If-None-Match': head['ETag']})
                self.assertEqual(code, 200)
                self.assertNotEqual(changed['ETag'], head['ETag'])
                self.assertFalse(json.loads(raw)['series']['rows'])

    def test_a_large_body_is_gzipped_with_its_validators(self):
        import gzip
        status, head, raw = self.call('/api/research', {'Accept-Encoding': 'gzip, deflate, br'})
        self.assertEqual((status, head['Content-Encoding'], head['Vary'], head['Cache-Control']),
                         (200, 'gzip', 'Accept-Encoding', 'private, no-cache'))  # develop: no Content-Encoding, no-store
        self.assertEqual(gzip.decompress(raw), self.plain)
        self.assertEqual(int(head['Content-Length']), len(raw))
        self.assertLess(len(raw), len(self.plain) / 4)
        self.assertEqual(head['ETag'], service.body_etag(self.plain, gzipped=True))
        self.assertRegex(head['ETag'], r'^"[0-9a-f]{32}-gzip"$')  # strong: no W/ prefix

    def test_a_client_without_accept_encoding_gets_the_plain_body(self):
        for headers in ({}, {'Accept-Encoding': 'identity'}, {'Accept-Encoding': 'gzip;q=0, br'}):
            status, head, raw = self.call('/api/research', headers)
            self.assertEqual((status, head['Content-Encoding'], raw), (200, None, self.plain), headers)
            self.assertEqual((head['ETag'], head['Vary']), (service.body_etag(self.plain), 'Accept-Encoding'))
        # the routines: urllib sends no Accept-Encoding and reads the JSON as before, with the analyst token too
        for auth in (AUTH, 'Bearer ' + self.TOKEN):
            req = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}/api/research', headers={'Authorization': auth})
            with urllib.request.urlopen(req) as r:
                self.assertIsNone(r.headers.get('Content-Encoding'))
                self.assertEqual(json.loads(r.read()), self.BIG)

    def test_a_matching_if_none_match_is_answered_304_without_a_body(self):
        _, head, _ = self.call('/api/research')
        tag = head['ETag']
        for match in (tag, 'W/' + tag, f'"other", {tag}', '*'):
            status, head304, raw = self.call('/api/research', {'If-None-Match': match})
            self.assertEqual((status, raw), (304, b''), match)
            self.assertEqual((head304['ETag'], head304['Cache-Control'], head304['Vary']), (tag, 'private, no-cache', 'Accept-Encoding'))
            self.assertIsNone(head304['Content-Length'])
            self.assertIsNone(head304['Content-Type'])
        status, _, raw = self.call('/api/research', {'If-None-Match': '"stale"'})
        self.assertEqual((status, raw), (200, self.plain))
        # the gzip coding is its own representation: its tag revalidates it, the plain tag does not
        _, gz, _ = self.call('/api/research', {'Accept-Encoding': 'gzip'})
        self.assertEqual(self.call('/api/research', {'Accept-Encoding': 'gzip', 'If-None-Match': gz['ETag']})[0], 304)
        status, head, raw = self.call('/api/research', {'Accept-Encoding': 'gzip', 'If-None-Match': tag})
        self.assertEqual((status, head['Content-Encoding']), (200, 'gzip'))
        # the tag follows the body
        self.BIG = {'rows': self.BIG['rows'][1:]}
        status, head, _ = self.call('/api/research', {'If-None-Match': tag})
        self.assertEqual(status, 200)
        self.assertNotEqual(head['ETag'], tag)

    def test_a_small_body_is_not_compressed_but_revalidates(self):
        status, head, raw = self.call('/api/pulse', {'Accept-Encoding': 'gzip'})
        self.assertEqual((status, raw, head['Content-Encoding'], head['Vary']), (200, b'{"ok": 1}', None, None))
        self.assertEqual((head['ETag'], head['Cache-Control']), (service.body_etag(raw), 'private, no-cache'))
        self.assertEqual(self.call('/api/pulse', {'If-None-Match': head['ETag']})[0], 304)

    def test_the_response_build_stamp_is_left_out_of_a_weak_tag(self):
        """Review of #683: every live body stamped the request's clock, so no polled route but the market read could
        answer 304. ``BUILD_STAMPS`` are left out of the hash (the tag is then weak); anything else still changes it."""
        stamp = iter(range(10 ** 6))
        rows = [1]
        built = lambda: {'at': f'2026-10-07T20:30:{next(stamp) % 60:02d}+00:00', 'rows': list(rows)}
        with patch.dict(service.Handler.API, {'/api/pulse': built}):
            _, head, raw = self.call('/api/pulse')
            tag = head['ETag']
            self.assertRegex(tag, r'^W/"[0-9a-f]{32}"$')
            self.assertEqual(json.loads(raw)['at'], '2026-10-07T20:30:00+00:00')  # the body is served whole
            status, head304, raw = self.call('/api/pulse', {'If-None-Match': tag})  # built again: a new `at`
            self.assertEqual((status, raw, head304['ETag']), (304, b'', tag))  # a95f2152: 200, the tag followed `at`
            self.assertEqual(self.call('/api/pulse', {'If-None-Match': tag[2:]})[0], 304)  # weak comparison both ways
            rows.append(2)
            self.assertEqual(self.call('/api/pulse', {'If-None-Match': tag})[0], 200)
        body = {'at': 'x', 'forecast_feed': {'as_of': 'y', 'age_hours': 1.0}, 'rows': [1]}
        self.assertEqual(service.without_stamps(body, ('at', 'forecast_feed.as_of')),
                         ({'forecast_feed': {'age_hours': 1.0}, 'rows': [1]}, True))
        self.assertEqual(body, {'at': 'x', 'forecast_feed': {'as_of': 'y', 'age_hours': 1.0}, 'rows': [1]})  # untouched
        for other, stamps in (({'rows': []}, ('at',)), ({'forecast_feed': None}, ('forecast_feed.as_of',)), ([1], ('at',)),
                              (body, ())):
            self.assertEqual(service.without_stamps(other, stamps), (other, False))
        self.assertFalse(service.etag_matches(service.body_etag(b'{}', gzipped=True, weak=True), service.body_etag(b'{}', weak=True)))

    def test_owner_only_reads_errors_and_pages_keep_no_store(self):
        for path in ('/api/evidence?kind=verdict&id=x', '/api/notifications', '/api/journal'):
            status, head, raw = self.call(path, {'Accept-Encoding': 'gzip'})
            self.assertEqual((status, head['Cache-Control'], head['ETag']), (200, 'no-store', None), path)
            self.assertEqual(head['Content-Encoding'], 'gzip', path)  # compressed all the same
            self.assertEqual(self.call(path, {'If-None-Match': '*'})[0], 200, path)  # never a 304
        for path, code in (('/api/nope', 404), ('/api/list?kind=nope', 400), ('/api/research', 401)):
            status, head, _ = self.call(path, auth=None if code == 401 else AUTH)
            self.assertEqual((status, head['Cache-Control'], head['ETag']), (code, 'no-store', None), path)
        status, head, _ = self.call('/v2.html')
        self.assertEqual((status, head['Cache-Control']), (302, 'no-store'))

    def test_app_scripts_and_styles_are_gzipped_and_revalidate(self):
        """The app's own JS and CSS (1.3 MB with no-store until 2026-10-14) are gzipped and answer 304 when unchanged;
        vendored files keep their day of max-age, and the page itself is never stored."""
        for path in ('/v2-views.js', '/v2.css'):
            status, head, raw = self.call(path, {'Accept-Encoding': 'gzip'})
            self.assertEqual((status, head['Content-Encoding'], head['Cache-Control']), (200, 'gzip', service.REVALIDATE), path)
            self.assertEqual(gzip.decompress(raw), (service.STATIC / path[1:]).read_bytes(), path)
            self.assertEqual(self.call(path, {'If-None-Match': head['ETag']})[0], 200, path)  # the gzip tag is not the plain one
            status, plain, body = self.call(path)
            self.assertEqual((status, plain['Content-Encoding'], body), (200, None, (service.STATIC / path[1:]).read_bytes()), path)
            status, _, body = self.call(path, {'If-None-Match': plain['ETag']})
            self.assertEqual((status, body), (304, b''), path)
        self.assertEqual(self.call('/vendor/lightweight-charts.js')[1]['Cache-Control'], 'private, max-age=86400')
        self.assertEqual(self.call('/')[1]['Cache-Control'], 'no-store')

    def test_head_sends_the_headers_get_would_and_no_body(self):
        import gzip

        class Probe(service.Handler):
            def __init__(self, method, headers):  # no socket: respond() writes to a buffer
                self.command, self.headers, self.wfile = method, headers, io.BytesIO()
                self.request_version, self.requestline, self.client_address = 'HTTP/1.0', f'{method} / HTTP/1.0', ('127.0.0.1', 0)
        for method in ('GET', 'HEAD'):
            probe = Probe(method, {'Accept-Encoding': 'gzip'})
            probe.respond(200, self.BIG, cache=service.REVALIDATE)
            head, _, body = probe.wfile.getvalue().partition(b'\r\n\r\n')
            lines = dict(line.split(': ', 1) for line in head.decode().split('\r\n')[1:])
            self.assertEqual((lines['Content-Encoding'], lines['ETag']), ('gzip', service.body_etag(self.plain, gzipped=True)))
            self.assertEqual(int(lines['Content-Length']), len(gzip.compress(self.plain, compresslevel=6, mtime=0)))
            self.assertEqual(body, b'' if method == 'HEAD' else gzip.compress(self.plain, compresslevel=6, mtime=0), method)
        # HEAD itself is still refused on every route (#510's gate is unchanged), with no body
        status, _, raw = self.call('/api/research', method='HEAD')
        self.assertEqual((status, raw), (405, b''))

    def test_accept_encoding_and_if_none_match_parsing(self):
        accepts = {'gzip': True, 'GZIP': True, 'x-gzip': True, 'deflate, gzip;q=0.5': True, 'br;q=1.0, gzip;q=0.0': False,
                   'gzip;q=0': False, '*': True, '*;q=0': False, 'identity': False, '': False, None: False,
                   'gzip;q=bad': False, 'br, *;q=0.1': True, 'gzip;q=0, *': False}
        self.assertEqual({h: service.accepts_gzip(h) for h in accepts}, accepts)
        self.assertTrue(service.etag_matches(' W/"a" , "b"', '"b"'))
        self.assertFalse(service.etag_matches('"a"', '"b"'))
        self.assertFalse(service.etag_matches(None, '"b"'))


class FillListFilterTests(unittest.TestCase):
    """Critic 2026-10-07 TV-05 (slice lean-feeds-and-noise): /api/list?kind=fills takes symbol= and since=, so the chart
    drawer can ask for one symbol's fills; the ledger's are filtered in SQL, the perps fill log's in Python, ``total``
    counts what matches, and a call without either is served as before."""

    def setUp(self):
        from lab.trading import perps
        from lab.accounting import ledger
        from lab.marketdata import fills
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        live = Path(self.dir.name)
        for p in (patch.object(ledger, 'DB', live / 'ledger.sqlite'), patch.object(perps, 'LIVE_DIR', live),
                  patch.object(fills, 'DB', live / 'fill_quality.sqlite')):
            p.start()
            self.addCleanup(p.stop)
        con = ledger._db()
        for row in (('b2', 'alpaca', 'BTC/USD', 'buy', 0.01, 83000.0, 0.0, '2026-10-06T12:00:40.4Z', 'o0', 'crypto-trend', 'alpaca:strategy'),
                    ('b1', 'alpaca', 'BTC/USD', 'buy', 0.02, 83500.0, 0.0, '2026-10-07T12:00:40.468973Z', 'o1', 'crypto-trend', 'alpaca:strategy'),
                    ('a1', 'alpaca', 'SPY', 'sell', 1, 670.0, 0.0, '2026-10-07T14:00:56.469289Z', 'o2', 'etf-sma-trend', 'alpaca:strategy'),
                    ('k1', 'kalshi', 'KXCPI-26SEP-T0.5', 'sell', 1, 0.5, 0.02, '2026-10-07T16:57:12.253441Z', 'k', 'kalshi', 'kalshi:demo')):
            con.execute(ledger.INSERT_FILL, row)
        con.commit()
        con.close()
        perps.fills_log('okx').write_text(json.dumps({'at': '2026-10-07T13:00:30+00:00', 'fill_id': 'p1', 'ticker': 'BTC-USDT-SWAP',
                                                      'side': 'sell', 'contracts': 1.0, 'coins': 0.01, 'price': 83400.0,
                                                      'ts': '2026-10-07T13:00:00.000Z'}) + '\n')

    def ids(self, query):
        code, body = service.api_list(query)
        self.assertEqual(code, 200, (query, body))
        return [f['id'] for f in body['items']], body['total'], body['more']

    def test_without_a_filter_the_list_is_unchanged(self):
        self.assertEqual(self.ids('kind=fills'), (['k1', 'a1', 'p1', 'b1', 'b2'], 5, False))
        self.assertEqual(service.list_query('kind=fills&offset=5000&limit=200'), ('fills', 5000, 200))

    def test_symbol_matches_with_or_without_the_slash(self):
        for sym in ('BTCUSD', 'btc/usd', 'BTC%2FUSD'):
            self.assertEqual(self.ids(f'kind=fills&symbol={sym}'), (['b1', 'b2'], 2, False), sym)
        self.assertEqual(self.ids('kind=fills&symbol=BTCUSD&limit=1'), (['b1'], 2, True))
        self.assertEqual(self.ids('kind=fills&symbol=BTC-USDT-SWAP'), (['p1'], 1, False))  # a perps fill by its own ticker
        self.assertEqual(self.ids('kind=fills&symbol=KXCPI-26SEP-T0.5'), (['k1'], 1, False))
        self.assertEqual(self.ids('kind=fills&symbol=AAPL'), ([], 0, False))

    def test_since_keeps_the_fills_at_or_after_it(self):
        self.assertEqual(self.ids('kind=fills&since=2026-10-07'), (['k1', 'a1', 'p1', 'b1'], 4, False))
        self.assertEqual(self.ids('kind=fills&since=2026-10-07T13:00:00Z'), (['k1', 'a1', 'p1'], 3, False))  # p1 at 13:00:00
        self.assertEqual(self.ids('kind=fills&since=2026-10-07T16:00:00%2B03:00'), (['k1', 'a1', 'p1'], 3, False))  # 13:00 UTC
        self.assertEqual(self.ids('kind=fills&since=2026-10-07T16:00:00+03:00'), (['k1', 'a1', 'p1'], 3, False))  # '+' as a space
        self.assertEqual(self.ids('kind=fills&symbol=BTCUSD&since=2026-10-07T12:00:40Z'), (['b1'], 1, False))

    def test_bad_values_and_other_lists_are_refused(self):
        for query, error in (('kind=fills&symbol=a%20b', 'bad_symbol'), ('kind=fills&symbol=' + 'A' * 41, 'bad_symbol'),
                             ('kind=fills&since=yesterday', 'bad_since'), ('kind=fills&since=2026-13-01', 'bad_since'),
                             ('kind=positions&symbol=SPY', 'bad_query'), ('kind=kalshi_fills&since=2026-10-07', 'bad_query'),
                             ('kind=fills&exclude=scan', 'bad_query'), ('kind=fills&symbol=SPY&symbol=QQQ', 'bad_query')):
            self.assertEqual(service.api_list(query), (400, {'error': error}), query)

    def test_saved_fixtures_filter_the_same_way(self):
        root = Path(self.dir.name) / 'fixtures'
        root.mkdir()
        recent = [{'id': 'b1', 'symbol': 'BTC/USD', 'at': '2026-10-07T12:00:40Z'}, {'id': 'a1', 'symbol': 'SPY', 'at': '2026-10-07T14:00:56Z'},
                  {'id': 'b2', 'symbol': 'BTC/USD', 'at': '2026-10-06T12:00:40Z'}]
        (root / 'desk.json').write_text(json.dumps({'accounts': {}, 'ledger': {'recent_fills': recent}}))
        code, body = service.fixture_response(root, '/api/list', 'kind=fills&symbol=BTCUSD&since=2026-10-07')
        self.assertEqual((code, [f['id'] for f in body['items']], body['total']), (200, ['b1'], 1))


class JournalQueryTests(unittest.TestCase):
    """GET /api/journal's query: ``month`` or ``day``, once, never both; anything else is 400 ``bad_query``."""

    def test_queries(self):
        from lab.desk import pnl_calendar
        with patch.object(pnl_calendar, 'month_view', side_effect=lambda m=None, tz=None: {'month': m, 'tz': tz}), \
                patch.object(pnl_calendar, 'day_view', side_effect=lambda d, tz=None: {'day': d, 'tz': tz}):
            self.assertEqual(service.api_journal(''), (200, {'month': None, 'tz': None}))
            self.assertEqual(service.api_journal('month=2026-10'), (200, {'month': '2026-10', 'tz': None}))
            self.assertEqual(service.api_journal('day=2026-10-22&tz=Asia/Jerusalem'), (200, {'day': '2026-10-22', 'tz': 'Asia/Jerusalem'}))
            for bad in ('month=1&day=2', 'kind=x', 'month=1&month=2'):
                self.assertEqual(service.api_journal(bad), (400, {'error': 'bad_query'}), bad)
        self.assertEqual(service.api_journal('month=nope'), (400, {'error': 'bad_query'}))
        self.assertEqual(service.api_journal('tz=Mars/Base'), (400, {'error': 'bad_query'}))
        with patch.object(pnl_calendar, 'records', side_effect=RuntimeError('boom')):
            self.assertEqual(service.api_journal(''), (503, {'error': 'unavailable'}))


class RoutineSourceTests(unittest.TestCase):
    """Critic 2026-10-07 BB-12 (slice lean-feeds-and-noise): the desk analyst and forecast routines are ``sources[]``
    rows with their stale windows: the next scheduled weekday run plus 90 minutes after the analyst's newest post
    (``lab.core.routine_schedule``) and after the serving forecast copy's review (``forecast_feed.stale_deadline``)."""
    NOW = datetime(2026, 10, 7, 20, 30, tzinfo=timezone.utc)

    def setUp(self):
        from lab.analyst import documents as analyst
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name) / 'analyst'
        self.state.mkdir()
        p = patch.object(analyst, 'STATE', self.state)
        p.start()
        self.addCleanup(p.stop)

    def post(self, kind, at):
        (self.state / f'{kind}.json').write_text(json.dumps({'at': at.isoformat(timespec='seconds')}))

    def rows(self, copy=None, error=None):
        from lab.predmarkets import forecast_feed
        serving = patch.object(forecast_feed, 'serving', side_effect=error) if error else \
            patch.object(forecast_feed, 'serving', return_value={'invalid': [], **(copy or {'source': 'none', 'review_at': None})})
        with serving:
            return {r['routine']: r for r in service.routine_sources(self.NOW)}

    def test_the_analyst_row_reads_its_newest_post_and_goes_stale_by_the_routines_schedule(self):
        # NOW is Wednesday 2026-10-07 20:30 UTC; the routine runs weekdays at 07:30, 14:30 and 20:30.
        self.assertEqual({k: self.rows()['analyst'][k] for k in ('name', 'status', 'updatedAt', 'staleAt', 'staleAfterHours', 'error')},
                         {'name': 'Desk analyst routine', 'status': 'missing', 'updatedAt': None, 'staleAt': None,
                          'staleAfterHours': 0.0, 'error': None})
        self.post('brief', self.NOW - timedelta(hours=4))
        self.post('ideas', self.NOW - timedelta(hours=2))  # the newest post of any kind, 18:30: next run 20:30
        self.post('reviews', self.NOW - timedelta(hours=3))
        row = self.rows()['analyst']
        self.assertEqual((row['status'], row['updatedAt'], row['staleAt'], row['staleAfterHours']),
                         ('fresh', '2026-10-07T18:30:00+00:00', '2026-10-07T22:00:00+00:00', 3.5))
        for kind in ('brief', 'ideas', 'reviews'):
            self.post(kind, self.NOW - timedelta(hours=6, minutes=1))  # 14:29: the 14:30 run never posted
        self.assertEqual((self.rows()['analyst']['status'], self.rows()['analyst']['staleAt']), ('stale', None))
        # A post from the 20:30 run is fresh all night and, on a Friday, all weekend: no run is scheduled.
        self.post('brief', self.NOW + timedelta(minutes=10))
        self.assertEqual(self.rows()['analyst']['staleAt'], '2026-10-08T09:00:00+00:00')
        self.post('brief', datetime(2026, 10, 9, 20, 40, tzinfo=timezone.utc))  # Friday
        self.assertEqual(self.rows()['analyst']['staleAt'], '2026-10-12T09:00:00+00:00')

    def test_the_forecast_row_uses_the_feeds_own_stale_rule(self):
        # NOW is Wednesday 20:30 UTC: a review from the 18:45 run is fresh until Thursday's 06:45 run is 90 min late,
        # so the night is never stale; a review from the 12:45 run was due a refresh at 18:45 and is stale.
        row = self.rows({'source': 'runtime', 'review_at': self.NOW - timedelta(hours=1, minutes=40)})['forecasts']
        self.assertEqual((row['name'], row['status'], row['updatedAt'], row['staleAt'], row['staleAfterHours']),
                         ('Forecast routine', 'fresh', '2026-10-07T18:50:00+00:00', '2026-10-08T08:15:00+00:00', 13.4))
        self.assertEqual(self.rows({'source': 'baked', 'review_at': self.NOW - timedelta(hours=7, minutes=40)})['forecasts']['status'], 'stale')
        none = self.rows()['forecasts']
        self.assertEqual((none['status'], none['error']), ('error', 'no valid forecast copy'))
        broken = self.rows(error=RuntimeError('unreadable'))['forecasts']
        self.assertEqual((broken['status'], broken['error']), ('error', 'read failed: RuntimeError'))

    def test_sources_end_with_them_and_alerts_judge_them_as_jobs(self):
        from lab.predmarkets import forecast_feed
        from ops.jobs import alerts
        with patch.object(forecast_feed, 'serving', return_value={'source': 'runtime', 'review_at': None, 'invalid': []}):
            rows = service.sources()
        self.assertEqual([r['name'] for r in rows[-3:]], ['Research leaderboard', 'Desk analyst routine', 'Forecast routine'])
        self.assertEqual([r.get('job') for r in rows[-2:]], [None, None])  # not jobs: they carry ``routine``
        self.post('brief', self.NOW - timedelta(hours=14))
        routines = list(self.rows({'source': 'runtime', 'review_at': self.NOW - timedelta(hours=1)}).values())
        self.assertEqual([alerts.cadence_minutes(r['cadence']) for r in routines], [None, None])  # never "not run since the restart"
        fired = alerts.eval_jobs({'sources': routines}, self.NOW)
        self.assertEqual(list(fired.items), ['job:Desk analyst routine'])  # stale: an alert, as a stale job's row is
        missing = [dict(routines[0], status='missing', updatedAt=None)]
        self.assertEqual(alerts.eval_jobs({'sources': missing, 'resources': {'uptime_hours': 48}}, self.NOW).items, {})


if __name__ == '__main__':
    unittest.main()


class OrderCeilingSettingTests(unittest.TestCase):
    def test_settings_env_serves_the_per_order_ceiling_with_its_default(self):
        from lab.trading import live
        with patch.dict(os.environ, {live.ORDER_CEILING_VAR: '12000'}):
            env = scheduler.switch_settings()
        self.assertEqual(env['MAX_ORDER_NOTIONAL_USD'], {'value': 12000.0, 'default': live.ORDER_CEILING_DEFAULT})
        with patch.dict(os.environ, {live.ORDER_CEILING_VAR: 'off'}):
            self.assertEqual(scheduler.switch_settings()['MAX_ORDER_NOTIONAL_USD']['value'], None)


class ExportTests(unittest.TestCase):
    """GET /api/export (product review 2026-10-23 rank 5): the list's rows as a CSV attachment, nothing else."""

    def test_the_csv_has_every_key_in_first_seen_order_with_nested_values_as_json(self):
        rows = [{'id': 'f1', 'symbol': 'BTC/USD', 'qty': 0.5, 'fee': None, 'mid_stale': False, 'split': {'crypto-trend': 1.0}},
                {'id': 'f2', 'symbol': 'SPY', 'qty': 3, 'fee': 0.02, 'mid_stale': True, 'note': 'a, "quoted" note'}]
        code, body, name = service.api_export('kind=fills', source=lambda kind, window, filters=None: (rows, len(rows)))
        self.assertEqual((code, name), (200, f'fills-{datetime.now(timezone.utc):%Y-%m-%d}.csv'))
        text = body.decode('utf-8')
        self.assertTrue(text.startswith('\ufeffid,symbol,qty,fee,mid_stale,split,note\r\n'))
        import csv
        parsed = list(csv.reader(io.StringIO(text.lstrip('\ufeff'))))
        self.assertEqual(parsed[1], ['f1', 'BTC/USD', '0.5', '', 'false', '{"crypto-trend":1.0}', ''])
        self.assertEqual(parsed[2], ['f2', 'SPY', '3', '0.02', 'true', '', 'a, "quoted" note'])

    def test_only_the_four_blotter_kinds_and_the_lists_own_filters(self):
        self.assertEqual(service.api_export('kind=activity')[:2], (400, {'error': 'bad_kind', 'detail': 'kind is one of fills, orders, positions, '
                                                                                  'trades, costs, review_calls, ai_ideas_closed, signals'}))
        self.assertEqual(service.api_export('kind=fills&until=2026-10-01')[:2], (400, {'error': 'bad_query'}))  # until is the study kinds'
        self.assertEqual(service.api_export('kind=nope')[:2], (400, {'error': 'bad_kind'}))
        self.assertEqual(service.api_export('kind=positions&since=2026-10-01')[:2], (400, {'error': 'bad_query'}))  # since is a fills/orders filter
        seen = {}

        def source(kind, window, filters=None):
            seen.update(kind=kind, window=window, filters=filters)
            return [{'id': i} for i in range(window + 5)], window + 5
        code, body, _ = service.api_export('kind=fills&symbol=BTC/USD', source=source)
        self.assertEqual((code, seen['kind'], seen['window'], seen['filters']), (200, 'fills', service.EXPORT_MAX, {'symbol': 'BTCUSD'}))
        self.assertEqual(body.count(b'\r\n'), service.EXPORT_MAX + 1)  # the header and EXPORT_MAX rows, never more

    def test_the_route_needs_the_login_and_answers_a_csv_attachment(self):
        once = patch.object(scheduler, '_WORKER', None)
        once.start(); self.addCleanup(once.stop)
        env = patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD})
        env.start(); self.addCleanup(env.stop)
        server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True); thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        base = f'http://127.0.0.1:{server.server_port}'

        def get(path, headers=None):
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers or {})) as r:
                    return r.status, dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                return e.code, dict(e.headers), e.read()
        self.assertEqual(get('/api/export?kind=fills')[0], 401)
        with patch.object(service, 'list_source', lambda kind, window, filters=None: ([{'id': 'f1', 'symbol': 'SPY'}], 1)):
            code, headers, body = get('/api/export?kind=fills', {'Authorization': AUTH})
        self.assertEqual((code, headers.get('Content-Type'), headers.get('Content-Disposition')[:33]),
                         (200, 'text/csv; charset=utf-8', 'attachment; filename="fills-2026-'))
        self.assertEqual(body.decode('utf-8'), '\ufeffid,symbol\r\nf1,SPY\r\n')
        self.assertEqual(get('/api/export?kind=activity', {'Authorization': AUTH})[0], 400)
        token = 'fixture-analyst-token-with-32-characters!'
        with patch.dict(os.environ, {'DESK_ANALYST_TOKEN': token}), \
                patch.dict(service.STUDY_SOURCES, {'costs': lambda: ([{'id': 'f1', 'at': '2026-11-20T15:00:00+00:00'}], None)}):
            code, headers, body = get('/api/export?kind=costs&since=2026-11-16&until=2027-02-13', {'Authorization': 'Bearer ' + token})
            self.assertEqual((code, headers.get('Content-Disposition')[:33]), (200, 'attachment; filename="costs-2026-'))
            self.assertEqual(body.decode('utf-8'), '\ufeffid,at\r\nf1,2026-11-20T15:00:00+00:00\r\n')  # the analyst token reads it
            with patch.dict(service.STUDY_SOURCES, {'costs': lambda: (None, 'ledger missing')}):
                code, _, body = get('/api/export?kind=costs', {'Authorization': 'Bearer ' + token})
            self.assertEqual((code, json.loads(body)), (503, {'error': 'source_unavailable', 'detail': 'ledger missing'}))


class StudyExportTests(unittest.TestCase):
    """GET /api/export's own-data study kinds (#2260, for #2259): every row in a since/until range, read-only."""

    def rows(self, kind, query='', **sources):
        code, body, name = service.api_export(f'kind={kind}{query}', study_sources={**service.STUDY_SOURCES, **sources})
        self.assertEqual(code, 200, body)
        self.assertTrue(name.startswith(kind + '-'))
        import csv
        return list(csv.DictReader(io.StringIO(body.decode('utf-8').lstrip('\ufeff'))))

    def test_costs_serve_every_fill_cost_row_in_the_range_newest_first(self):
        fills = [{'id': f'f{i}', 'venue': 'alpaca', 'account': 'strategy', 'symbol': 'SPY', 'side': 'buy',
                  'at': (datetime(2026, 11, 1, 15, tzinfo=timezone.utc) + timedelta(days=i)).isoformat(), 'tag': None,
                  'qty': 1.0, 'notional': 500.0, 'owners': [('etf-sma-trend', 1.0)], 'fee': 0.0, 'fee_basis': 'estimated',
                  'fee_model': None, 'impact': 0.01, 'shortfall': 0.02, 'shortfall_status': 'computed', 'delay': 0.01}
                 for i in range(60)]
        with patch('lab.accounting.costs.fill_costs', lambda: (fills, {'ledger': 'read', 'fill_record': 'read'})):
            rows = self.rows('costs', '&since=2026-11-16&until=2026-12-01')
            everything = self.rows('costs')
        self.assertEqual([r['id'] for r in rows], [f'f{i}' for i in range(29, 14, -1)])  # 11-16 .. 11-30, until exclusive
        self.assertEqual(len(everything), 60)  # beyond /api/desk costs.recent's 50
        self.assertEqual((rows[0]['owners'], rows[0]['fee_basis'], rows[0]['shortfall'], rows[0]['fill_record']),
                         ('[["etf-sma-trend",1.0]]', 'estimated', '0.02', 'read'))
        with patch('lab.accounting.costs.fill_costs', lambda: ([], {'ledger': 'missing'})):
            self.assertEqual(service.api_export('kind=costs'), (503, {'error': 'source_unavailable', 'detail': 'ledger missing'}, None))

    def test_review_calls_serve_the_per_call_rows_the_analyst_prompt_never_sees(self):
        from lab.trading import live
        from lab.analyst import review_calls
        calls = [{'at': f'2026-11-{d:02d}T14:40:00+00:00', 'symbol': 'IEF', 'verdict': v, 'held': 'short', 'model': 'unrecorded',
                  'why': 'Split', 'return_pct': r, 'held_lost': None if r is None else r < 0,
                  'session': None if r is None else ['nyse', f'2026-11-{d:02d}']}
                 for d, v, r in ((17, 'watch', -1.5), (18, 'keep', 0.4), (25, 'exit', None))]
        with tempfile.TemporaryDirectory() as d, patch.object(live, 'STATE_DIR', Path(d)):
            self.assertEqual(service.api_export('kind=review_calls')[:2], (503, {
                'error': 'source_unavailable', 'detail': 'no per-call rows in review_calls.json yet: the hourly veto job rebuilds it'}))
            (Path(d) / review_calls.FILE).write_text(json.dumps({'calls': 3, 'verdict': 'too few to judge', review_calls.ROWS: calls}))
            rows = self.rows('review_calls', '&since=2026-11-18')
            self.assertNotIn(review_calls.ROWS, review_calls.read(Path(d)))  # the analyst prompt's position_calls: unchanged
        self.assertEqual([(r['at'][:10], r['verdict'], r['held'], r['return_pct']) for r in rows],
                         [('2026-11-25', 'exit', 'short', ''), ('2026-11-18', 'keep', 'short', '0.4')])

    def test_ai_ideas_closed_serve_every_closed_idea_the_journal_keeps(self):
        from lab.trading import live
        closed = [{'id': f'i{n}', 'symbol': 'NVDA', 'status': 'closed', 'exited_at': f'2026-11-{1 + n:02d}T20:00:00+00:00',
                   'pnl': n - 10.0} for n in range(25)] + [{'id': 'nf', 'status': 'not filled', 'exited_at': '2026-11-20T20:00:00+00:00'}]
        with patch.object(live, '_journal', lambda: {'ai_ideas': {'ideas': {}, 'closed': closed}}):
            rows = self.rows('ai_ideas_closed')
            window = self.rows('ai_ideas_closed', '&since=2026-11-20&until=2026-11-22T20:00:00Z')
        self.assertEqual(len(rows), 25)  # beyond accounts.ai_ideas.closed's 20; 'not filled' is not a closed idea
        self.assertEqual(rows[0]['id'], 'i24')
        self.assertEqual([r['id'] for r in window], ['i20', 'i19'])
        with patch.object(live, '_journal', lambda: {'sleeves': {}, 'runs': []}):
            self.assertEqual(self.rows('ai_ideas_closed'), [])  # no book yet: no rows, not an error
        with patch.object(live, '_journal', lambda: json.loads('{')):
            self.assertEqual(service.api_export('kind=ai_ideas_closed')[:2],
                             (503, {'error': 'source_unavailable', 'detail': 'journal unreadable: JSONDecodeError'}))

    def test_signals_serve_the_settled_and_voided_rows_by_resolved_at_from_a_read_only_open(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'scanners.sqlite'
            con = sqlite3.connect(db)
            con.execute('CREATE TABLE signals(id TEXT PRIMARY KEY, scanner TEXT, created_at TEXT, market TEXT, close_at TEXT, side TEXT, '
                        'price REAL, fee REAL, model_p REAL, market_p REAL, edge REAL, meta TEXT, resolved_at TEXT, outcome REAL, pnl REAL)')
            con.executemany('INSERT INTO signals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', [
                ('s1', 'crypto_fair', '2026-11-15T10:00:00+00:00', 'KXBTCD-A', None, 'yes', 0.4, 0.02, 0.5, 0.4, 0.1, '{"z": 1}',
                 '2026-11-15T23:00:00+00:00', 1.0, 0.58),
                ('s2', 'crypto_fair', '2026-11-16T10:00:00+00:00', 'KXBTCD-B', None, 'no', 0.3, 0.02, 0.2, 0.3, 0.1, None,
                 '2026-11-16T23:00:00+00:00', None, None),  # voided: resolved, no outcome
                ('s3', 'asset_fair', '2026-11-17T10:00:00+00:00', 'KXINX-C', None, 'yes', 0.5, 0.02, 0.6, 0.5, 0.1, '{}',
                 None, None, None)])
            con.commit()
            con.close()
            source = lambda: service.study_signals(db)  # noqa: E731
            rows = self.rows('signals', '&since=2026-11-16', signals=source)
            every = self.rows('signals', signals=source)
            self.assertEqual(service.study_signals(Path(d) / 'missing.sqlite'), (None, 'scanners.sqlite missing'))
            self.assertFalse((Path(d) / 'missing.sqlite').exists())  # read-only: nothing created
        self.assertEqual([(r['id'], r['outcome'], r['pnl']) for r in rows], [('s2', '', '')])
        self.assertEqual([(r['id'], r['meta']) for r in every], [('s2', '{}'), ('s1', '{"z":1}')])  # unresolved s3 is not served

    def test_the_range_is_checked_and_a_range_too_large_is_refused_never_cut(self):
        many = lambda: ([{'id': i, 'at': '2026-11-20T00:00:00Z'} for i in range(5)], None)  # noqa: E731
        export = lambda q: service.api_export(q, study_sources={**service.STUDY_SOURCES, 'costs': many})[:2]  # noqa: E731
        self.assertEqual(export('kind=costs&since=yesterday'), (400, {'error': 'bad_since'}))
        self.assertEqual(export('kind=costs&until=2026-13-01'), (400, {'error': 'bad_since'}))
        self.assertEqual(export('kind=costs&since=2026-11-20&until=2026-11-20'),
                         (400, {'error': 'bad_range', 'detail': 'until must be after since'}))
        self.assertEqual(export('kind=costs&symbol=SPY'), (400, {'error': 'bad_query'}))
        with patch.object(service, 'STUDY_EXPORT_MAX', 4):
            self.assertEqual(export('kind=costs'), (400, {'error': 'too_many_rows', 'detail': '5 rows; at most 4: narrow since/until'}))
            self.assertEqual(export('kind=costs&since=2026-11-21')[0], 200)


class BackendPerformanceAndRamTests(unittest.TestCase):
    """Product Review Rank 7 & Finding 2: Backend Performance & RAM Reduction."""

    def test_trim_memory_safety(self):
        """_trim_memory runs gc.collect and calls malloc_trim on Linux without raising."""
        scheduler._trim_memory()
        with patch('sys.platform', 'linux'):
            with patch('ctypes.CDLL', side_effect=OSError('no libc')):
                scheduler._trim_memory()

    def test_risk_replays_prunes_inactive_symbols(self):
        """_RISK_REPLAYS drops keys for symbols no longer in active positions."""
        scheduler._RISK_REPLAYS.clear()
        scheduler._RISK_REPLAYS['2020-03-16'] = {'AAPL': 0.05, 'OLD_EXITED': -0.02}
        scheduler._RISK_REPLAYS['2022-09-13'] = {'AAPL': -0.01, 'OLD_EXITED': 0.03}
        from lab.desk import risk
        with patch.dict(os.environ, {'RISK_REPLAYS': '1'}), \
                patch.object(risk, 'refresh', return_value={'risk': 'ok'}), \
                patch.object(risk, 'held_qty', return_value={'AAPL': 10}), \
                patch.object(risk, 'sessions_through', return_value={'nyse': '2026-10-24'}):
            account = {'positions': [{'symbol': 'AAPL', 'qty': 10}]}
            scheduler._risk_read(account)
        for day in ('2020-03-16', '2022-09-13'):
            self.assertIn('AAPL', scheduler._RISK_REPLAYS[day])
            self.assertNotIn('OLD_EXITED', scheduler._RISK_REPLAYS[day])

    def test_scanners_cache_pruning_and_bounding(self):
        """scanners._prune_cache bounds caches to max_size <= 128 and evicts expired TTL items."""
        from lab.scanners import engine as scanners
        cache = {}
        now = time.time()
        for i in range(10):
            cache[f'old_{i}'] = (now - 300, {'val': i})
        for i in range(125):
            cache[f'fresh_{i}'] = (now - 10, {'val': i})
        scanners._prune_cache(cache, ttl=240, max_size=128, now=now)
        self.assertLessEqual(len(cache), 128)
        for i in range(10):
            self.assertNotIn(f'old_{i}', cache)


class LogNoiseTests(unittest.TestCase):
    """#1648 B2/B5: a client that hangs up is not a server error; a job failure names its exception class."""

    def test_client_disconnect_is_swallowed_not_a_500(self):
        class Gone(io.BytesIO):
            def write(self, b):
                raise BrokenPipeError(32, 'Broken pipe')

        class Probe(service.Handler):
            def __init__(self):
                self.command, self.headers, self.wfile = 'GET', {}, Gone()
                self.request_version, self.requestline, self.client_address = 'HTTP/1.0', 'GET / HTTP/1.0', ('127.0.0.1', 0)
        probe = Probe()
        with self.assertLogs('service', level='DEBUG') as logs:
            probe.respond(200, {'ok': True})  # does not raise
        self.assertTrue(probe.close_connection)
        self.assertEqual([r.levelname for r in logs.records], ['DEBUG'])

    def test_job_failure_log_carries_the_exception_class(self):
        scheduler._JOB_ERRORS.clear()
        out = io.StringIO()
        with patch('lab.core.activity.log') as logged, contextlib.redirect_stdout(out):
            try:
                raise TimeoutError('account read timed out')
            except TimeoutError as e:
                scheduler.log_failure('account', scheduler.failure_text(e), e)
        self.assertIn('job account failed: TimeoutError:', out.getvalue())
        self.assertEqual(logged.call_args.kwargs['exc_class'], 'TimeoutError')
        scheduler._JOB_ERRORS.clear()


class AiRatingsViewTests(unittest.TestCase):
    """#3008: the AI-ratings sleeve's book as ``alphas[]`` reads it, from the trader's journal only."""

    def test_the_view_joins_the_book_the_holdings_and_the_ratings_they_came_from(self):
        journal = {'ai_ratings': {'as_of': '2026-11-18T15:00:00+00:00', 'status': 'ok', 'nav': 0.97, 'peak': 1.02, 'realized_usd': 5.0,
                                  'unrealized_usd': -30.0, 'secret': 'x',
                                  'positions': {'NVDA': {'qty': 10, 'entry_price': 180.0}, 'GONE': {'qty': 0, 'entry_price': 1.0},
                                                'AMD': {'qty': 4, 'entry_price': None}}},
                   'sleeves': {'ai-ratings': {'budget': 5000.0, 'marks': {'NVDA': 177.0, 'AMD': 100.0},
                                              'ratings': {'NVDA': {'rating': 'OW', 'conviction': 0.8, 'at': '2026-11-16T00:00:00+00:00'}}}},
                   'killed': {}}
        v = service.ai_ratings_view(journal)
        self.assertEqual((v['budget'], v['killed']), (5000.0, None))
        self.assertEqual(v['book']['nav'], 0.97)
        self.assertNotIn('secret', v['book'])
        self.assertEqual([(h['symbol'], h['unrealized_usd'], h['rating']) for h in v['holdings']], [('AMD', None, None), ('NVDA', -30.0, 'OW')])

    def test_the_view_carries_the_stops_and_the_newest_weekly_rebalance(self):
        rebalance = {'rebalance': True, 'week': '2026-W47', 'exits': {'AMD': 'cut to UW'}, 'chosen': ['NVDA'], 'held_back': {'TSLA': 'its stop sold it'},
                     'unsized': {}, 'banded': [], 'beyond_top': 2, 'label': 'model view, not advice; paper only', 'secret': 'x'}
        journal = {'ai_ratings': {'as_of': '2026-11-18T15:00:00+00:00', 'positions': {},
                                  'stops': {'NVDA': {'side': 'long', 'qty': 10, 'stop': 160.0, 'status': 'armed', 'set_at': '2026-11-17T15:00:00+00:00', 'checked_at': '2026-11-18T15:00:00+00:00'}}},
                   'runs': [{'session': 'open', 'at': '2026-11-16T15:00:00+00:00', 'ai_ratings': rebalance},
                            {'session': 'close', 'at': '2026-11-17T21:00:00+00:00', 'ai_ratings': {'rebalance': False, 'week': '2026-W47'}},
                            {'session': 'reconcile', 'at': '2026-11-18T15:00:00+00:00', 'ai_ratings': rebalance | {'week': 'ignored'}}]}
        v = service.ai_ratings_view(journal)
        self.assertEqual(v['stops']['NVDA']['stop'], 160.0)
        self.assertEqual(v['stops']['NVDA']['as_of'], '2026-11-18T15:00:00+00:00')
        self.assertEqual((v['rebalance']['week'], v['rebalance']['as_of'], v['rebalance']['chosen']), ('2026-W47', '2026-11-16T15:00:00+00:00', ['NVDA']))
        self.assertEqual(v['rebalance']['held_back'], {'TSLA': 'its stop sold it'})
        self.assertNotIn('secret', v['rebalance'])
        self.assertIsNone(service.ai_ratings_view({'ai_ratings': {'as_of': 'x'}})['rebalance'])

    def test_a_sleeve_never_valued_or_held_has_no_view_and_a_kill_is_carried(self):
        self.assertIsNone(service.ai_ratings_view({}))
        self.assertIsNone(service.ai_ratings_view(None))
        latched = {'at': '2026-11-19T14:30:00+00:00', 'drawdown': -0.16}
        self.assertEqual(service.ai_ratings_view({'ai_ratings': {'as_of': 'x'}, 'killed': {'ai-ratings': latched}})['killed'], latched)

    def test_the_view_is_an_input_of_alphas_and_never_served_on_its_own(self):
        self.assertIn('ai_ratings', service.DESK_UNSERVED)


class AnalystRunsTests(unittest.TestCase):
    """C9 of #1648: the analyst's own job_runs record, read-only, with the next scheduled slot."""

    def test_no_run_yet_says_so_and_names_the_next_slot(self):
        now = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)  # a Sunday: next slot is Monday 07:30 UTC
        with tempfile.TemporaryDirectory() as tmp:
            out = service.analyst_runs(Path(tmp) / 'desk.sqlite', now)
        self.assertEqual((out['runs'], out['error']), ([], None))
        self.assertEqual(out['next_run_at'], '2026-11-02T07:30:00+00:00')

    def test_runs_are_newest_first_with_the_model_that_answered(self):
        from ops.jobs import common
        now = datetime(2026, 11, 2, 8, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'desk.sqlite'
            con = common.connect(db)
            common.log_run(con, 'desk_analyst', datetime(2026, 11, 2, 7, 30, tzinfo=timezone.utc), 'ok', ['news'], 'gemini-2.5-pro', 900, 300, 0.01)
            common.log_run(con, 'forecaster', datetime(2026, 11, 2, 7, 45, tzinfo=timezone.utc), 'ok', [], 'x')
            common.log_run(con, 'desk_brief', datetime(2026, 11, 2, 7, 31, tzinfo=timezone.utc), 'load_error', [], output='secret-looking text')
            common.log_run(con, 'desk_brief', datetime(2026, 11, 2, 7, 32, tzinfo=timezone.utc), 'rejected', [], output='answer refused: no JSON object in the answer')
            common.log_run(con, 'desk_ideas', datetime(2026, 11, 2, 7, 33, tzinfo=timezone.utc), 'ok', [], 'claude-opus', 500, 200, 0.02)  # #3008: the ideas job is the analyst's work too
            con.close()
            out = service.analyst_runs(db, now)
        self.assertEqual([(r['job'], r['status']) for r in out['runs']],
                         [('desk_ideas', 'ok'), ('desk_brief', 'rejected'), ('desk_brief', 'load_error'), ('desk_analyst', 'ok')])
        self.assertEqual([r['detail'] for r in out['runs']], [None, 'answer refused: no JSON object in the answer', None, None])
        self.assertEqual((out['runs'][3]['model'], out['runs'][3]['triggers']), ('gemini-2.5-pro', ['news']))
        self.assertEqual(out['next_run_at'], '2026-11-02T14:30:00+00:00')


class ExploreViewTests(unittest.TestCase):
    def test_the_explore_view_says_the_box_has_not_started_and_why(self):
        # #2322: with the entry gate shut and no roster start, /api/desk's explore says so; the no-op passes' runs and
        # updated_at sit under prior_passes, never as a running box's counters.
        from lab.explore import trader as explore_trader
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'explore_state.json'
            state.write_text(json.dumps({'runs': 4, 'updated_at': '2026-11-10T14:31:00+00:00'}), encoding='utf-8')
            with patch.object(explore_trader, 'STATE_FILE', state):
                view = service.explore_view()
        self.assertEqual((view['status'], view['started']), ('not started', False))
        self.assertIn('entry gate is shut', view['reason'])
        self.assertIn('no start date', view['reason'])
        self.assertNotIn('runs', view)
        self.assertEqual(view['prior_passes']['runs'], 4)


class JournalSleeveTests(unittest.TestCase):
    """#3007: ``/api/journal?sleeve=`` is one strategy's Journal rows; a label is not a strategy."""
    def test_the_sleeve_query(self):
        from lab.desk import pnl_calendar
        with patch.object(pnl_calendar, 'sleeve_view', return_value={'sleeve': 'etf-sma-trend'}) as sv:
            self.assertEqual(service.api_journal('sleeve=etf-sma-trend&month=2026-11'), (200, {'sleeve': 'etf-sma-trend'}))
        sv.assert_called_once_with('etf-sma-trend', '2026-11', tz=None)
        self.assertEqual(service.api_journal('sleeve=etf-sma-trend&day=2026-11-03'), (400, {'error': 'bad_query'}))
        for label in ('unattributed', 'reconcile'):
            self.assertEqual(service.api_journal(f'sleeve={label}'), (400, {'error': 'bad_query'}))

    def test_trades_rows_carry_the_rule(self):
        """The Trades column's fills are named by ledger.sleeve_fields, the Journal's rule, never by the record's alpha."""
        from lab.accounting import ledger
        rows = [{'id': 'f1', 'venue': 'alpaca', 'at': '2026-11-03T14:30:00Z', 'alpha': 'reconcile'}]
        with patch.object(ledger, 'fill_sleeves', return_value={'f1': {'sleeve': None, 'attribution': 'reconcile', 'share': None}}), \
                patch.object(ledger, '_ro', return_value=sqlite3.connect(':memory:')):
            row, = service.fill_rows(rows, 5, perps=[])
        self.assertEqual((row['sleeve'], row['attribution']), (None, 'reconcile'))
