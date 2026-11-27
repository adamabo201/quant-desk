"""One home per figure (#2360): the registry of the terminal's figures
(`terminal/figures.json`) names real functions, the served experiment count equals the experiment files, and the
served fields behind the 2026-11-12 review's contradictions (paused sleeves counted as live, the analyst's frozen
score beside the live one, an unread venue counted as down, an HTML error page in the error log) exist."""
from __future__ import annotations

import importlib
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests import netguard  # install filesystem/network guards before importing the service

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = ROOT / 'terminal'
sys.path.insert(0, str(TERMINAL))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py

from lab.research import registry  # noqa: E402
from lab.desk import alphas, regime

FIGURES = json.loads((TERMINAL / 'figures.json').read_text(encoding='utf-8'))
T0 = datetime(2026, 11, 11, 20, 30, tzinfo=timezone.utc)
BOOKS = {'realized_pnl', 'fill_count', 'slippage_vs_mid', 'day_pnl', 'account_change'}  # #3010


def resolve(path: str):
    module, _, name = path.partition(':')
    if module.startswith('terminal.'):
        module = module.split('.', 1)[1]  # terminal/ is on sys.path, not a package
    return getattr(importlib.import_module(module), name)


class Registry(unittest.TestCase):
    def test_every_figure_names_a_callable_and_a_served_field(self):
        self.assertGreaterEqual(len(FIGURES), 12)  # the registry grows (#3010); every row keeps the same shape
        self.assertEqual(len({f['id'] for f in FIGURES}), len(FIGURES))
        for f in FIGURES:
            with self.subTest(f['id']):
                self.assertTrue(callable(resolve(f['computed_in'])), f['computed_in'])
                route, _, key = f['served_at'].partition(' ')
                self.assertTrue(route.startswith('/api/') and key, f['served_at'])
                self.assertTrue(f['shown_by'] and all(':' in s for s in f['shown_by']))
                # a window or count is served by the same route as the figure, so one read carries all three
                for extra in [f.get('window'), f.get('count'), *f.get('also_at', [])]:
                    if extra:
                        self.assertTrue(extra.startswith('/api/') and ' ' in extra, extra)
                for extra in (f.get('window'), f.get('count')):
                    if extra:
                        self.assertEqual(extra.split(' ')[0], route, extra)
                if f.get('also_at'):  # copies are compared at one snapshot: every route names its as_of (#3329)
                    routes = {route, *(s.split(' ')[0] for s in f['also_at'])}
                    self.assertEqual({s.split(' ')[0] for s in f.get('as_of', [])}, routes, f['id'])

    def test_the_shared_books_figures_are_registered(self):
        # #3010: realized P&L, fill count, slippage, day P&L and equity change each have one serving function.
        ids = {f['id'] for f in FIGURES}
        self.assertLessEqual(BOOKS, ids)
        totals = [f for f in FIGURES if f['id'] in ('realized_pnl', 'fill_count', 'slippage_vs_mid')]
        self.assertTrue(all(f.get('window') and f.get('count') for f in totals), 'a total names its window and count')

    def test_every_figure_names_real_page_functions(self):
        # Each row names the function that renders its figure; a rename that forgets the registry fails here (#3026).
        for f in FIGURES:
            for ref in f['shown_by']:
                module, _, name = ref.partition(':')
                with self.subTest(ref):
                    text = (TERMINAL / 'static' / module).read_text(encoding='utf-8')
                    self.assertRegex(text, rf'(function\s+{name}\b|const\s+{name}\s*=)', ref)

    def test_no_two_figures_share_a_label(self):
        labels = [f['label'] for f in FIGURES]
        self.assertEqual(len(labels), len(set(labels)))

    def test_the_served_experiments_are_the_experiment_files(self):
        # On develop the board held 132 rows for 137 files: "132 saved" on one view, "117" (rows with a verdict) on another.
        board = json.loads((ROOT / 'lab' / 'results' / 'leaderboard.json').read_text(encoding='utf-8'))
        files = registry.list_experiments()
        served = alphas.annotate_leaderboard(board, trading=set(), files=service.experiment_files(ROOT / 'lab' / 'results'))
        self.assertEqual(sorted(e['experiment'] for e in served['experiments']), files)
        pending = [e for e in served['experiments'] if e.get('board') == 'pending']
        self.assertEqual(len(pending), len(files) - len(board['experiments']))
        self.assertTrue(all(e['verdict'] == 'NOT_RUN' and e['stage'] == 'idea' for e in pending))
        kept = {e['experiment']: e['verdict'] for e in served['experiments'] if e.get('board') != 'pending'}
        self.assertEqual(kept, {e['experiment']: e['verdict'] for e in board['experiments']})  # no verdict changes


    def test_the_file_list_comes_from_the_boards_own_checkout(self):
        # #2361 ci: a board read from elsewhere (a fixture's results folder) never gains this checkout's files.
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            results = Path(d) / 'lab' / 'results'
            results.mkdir(parents=True)
            (results / 'leaderboard.json').write_text(json.dumps({'experiments': [{'experiment': 'x', 'verdict': 'PASS'}]}))
            self.assertEqual(service.experiment_files(results), [])
            (Path(d) / 'lab' / 'experiments').mkdir()
            for name in ('x', 'y'):
                (Path(d) / 'lab' / 'experiments' / f'{name}.toml').write_text('')
            self.assertEqual(service.experiment_files(results), ['x', 'y'])
            with patch('lab.desk.alphas.sleeve_specs', return_value={}), patch('lab.desk.alphas.killed_sleeves', return_value={}):
                rows = service.research(results)['leaderboard']['experiments']
        self.assertEqual([(e['experiment'], e.get('board')) for e in rows], [('x', None), ('y', 'pending')])


class AnalystRegime(unittest.TestCase):
    def test_the_score_then_and_now_are_served_even_below_the_supersede_line(self):
        # The page said "has not moved 3 points" with no numbers while the brief said +5 and the tile +3.
        history = [(T0 - timedelta(minutes=5), 5), (T0 + timedelta(hours=12), 3)]
        now = T0 + timedelta(hours=13)
        self.assertIsNone(regime.analyst_superseded(T0.isoformat(), None, [], 3, history))  # 2 points: not superseded
        self.assertEqual(regime.analyst_regime(T0.isoformat(), 3, history, now),
                         {'then': 5, 'then_at': regime._iso(T0 - timedelta(minutes=5)), 'now': 3, 'now_at': regime._iso(now), 'moved': -2})

    def test_an_unrecorded_score_then_is_null_never_the_score_now(self):
        out = regime.analyst_regime(T0.isoformat(), 3, [], T0 + timedelta(hours=1))
        self.assertEqual((out['then'], out['then_at'], out['now'], out['moved']), (None, None, 3, None))
        self.assertIsNone(regime.analyst_regime('not a time', 3, [], T0))


class PausedSleeves(unittest.TestCase):
    def setUp(self):
        alphas._CACHE.clear()
        self.addCleanup(alphas._CACHE.clear)

    def test_a_paused_sleeve_carries_its_pause_on_its_spec_and_row(self):
        from lab.trading import live
        exps = [SimpleNamespace(name='crypto-trend', tier='incubation', allocation=0.1, universe=['BTC/USD']),
                SimpleNamespace(name='etf-sma-trend', tier='incubation', allocation=0.35, universe=['SPY'])]
        pause = {'decided': '2026-10-24', 'by': 'user', 'reason': 'ADR 0025'}
        with patch.object(live, 'passing', return_value=exps), patch.object(live, 'kill_rule', return_value={'kill_drawdown': -0.25}), \
                patch.object(live, 'SLEEVE_PAUSES', {'crypto-trend': pause}):
            specs = alphas.sleeve_specs()
        self.assertEqual(specs['crypto-trend']['paused'], pause)
        self.assertNotIn('paused', specs['etf-sma-trend'])
        row = alphas.sleeve_alpha('crypto-trend', spec=specs['crypto-trend'], killed=None, sleeve=None, history=None, row=None,
                                  items=[], plan=None, hedge_value=None, now=T0)
        self.assertEqual(row['paused'], pause)
        self.assertIsNone(alphas.sleeve_alpha('etf-sma-trend', spec=specs['etf-sma-trend'], killed=None, sleeve=None, history=None,
                                              row=None, items=[], plan=None, hedge_value=None, now=T0)['paused'])


    def test_a_pause_held_only_on_alpaca_is_not_served_while_the_sleeve_trades_on_bybit(self):
        from lab.trading import live
        exps = [SimpleNamespace(name='crypto-trend', tier='incubation', allocation=0.1, universe=['BTC/USD'])]
        pause = {'decided': '2026-10-24', 'by': 'user', 'reason': 'ADR 0025', 'venue': 'alpaca'}
        for venue, served in (('bybit', None), ('alpaca', {'decided': '2026-10-24', 'by': 'user', 'reason': 'ADR 0025'})):
            alphas._CACHE.clear()
            with patch.object(live, 'passing', return_value=exps), patch.object(live, 'kill_rule', return_value=None), \
                    patch.object(live, 'SLEEVE_PAUSES', {'crypto-trend': pause}), patch.object(live, 'CRYPTO_VENUE', venue):
                self.assertEqual(alphas.sleeve_specs()['crypto-trend'].get('paused'), served, venue)

class VenueAndErrorText(unittest.TestCase):
    PAGE = ('KalshiError: kalshi demo GET /portfolio/balance -> 503: <html> <head><title>503 Service Temporarily Unavailable'
            '</title></head> <body> <center><h1>503 Service Temporarily Unavailable</h1></center> </body> </html>')

    def test_an_html_error_page_is_one_line(self):
        self.assertEqual(scheduler.html_reason(self.PAGE),
                         'KalshiError: kalshi demo GET /portfolio/balance -> 503: 503 Service Temporarily Unavailable (HTML page)')
        self.assertEqual(scheduler.html_reason('x -> 502: <!DOCTYPE html><html><body><h1>Bad gateway</h1>'), 'x -> 502: Bad gateway (HTML page)')
        self.assertEqual(scheduler.html_reason('x -> 502: <html><body>cut at 300 chars'), 'x -> 502: error page (HTML page)')
        self.assertEqual(scheduler.html_reason('plain: a < b'), 'plain: a < b')

        class KalshiError(Exception):
            pass
        self.assertNotIn('<', scheduler.failure_text(KalshiError(self.PAGE.split(': ', 1)[1])))

    def test_a_venue_no_job_reads_says_why_and_is_not_a_failed_connection(self):
        # System counted "3 / 4 connected" over four names: Bybit is not read at all while the perps run on OKX.
        jobs = {'account': {'at': T0.isoformat(), 'error': None, 'value': {'account': {'equity': 1}}},
                'kalshi': {'at': T0.isoformat(), 'error': None, 'value': {}}, 'hedge': {'at': T0.isoformat(), 'error': None, 'value': {}}}

        def venues(status):
            return [{'id': v, 'connected': (status.get(v) or {}).get('connected')} for v in ('alpaca', 'kalshi', 'okx', 'bybit')]
        from lab.marketdata import execution
        with patch.dict(service.JOBS, jobs), patch.object(service.scheduler, 'perps_venue', return_value='okx'), \
                patch.object(service, 'perps_account', return_value={'equity': 5000, 'at': T0.isoformat()}), \
                patch.object(execution, 'venues', side_effect=venues):
            rows, error = service.venues_view({}, {}, {'balance': 1})
        self.assertIsNone(error)
        by = {r['id']: r for r in rows}
        self.assertEqual([by[v]['connected'] for v in ('alpaca', 'kalshi', 'okx')], [True, True, True])
        self.assertIsNone(by['bybit']['connected'])
        self.assertIn('OKX', by['bybit']['connected_why'])
        self.assertTrue(all('connected_why' not in by[v] for v in ('alpaca', 'kalshi', 'okx')))

    def test_the_venue_accounts_job_connects_bybit_spot(self):
        # #3064 item 1: System read "Bybit: not read: no account job reads it" while the venue_accounts job read the
        # Bybit demo spot account every minute (accounts.bybit_demo, 2026-11-19 18:01). A failed read is not connected,
        # a venue without keys says so, and the hedge job's own read of its venue wins.
        def venues(status):
            return [{'id': v, 'connected': (status.get(v) or {}).get('connected'), 'at': (status.get(v) or {}).get('at')}
                    for v in ('okx', 'bybit', 'binance')]
        from lab.marketdata import execution
        for accounts, want in (({'bybit_demo': {'env': 'demo', 'at': T0.isoformat(), 'equity': 100000.4, 'error': None, 'keys': True},
                                 'okx_demo': {'env': 'demo', 'at': T0.isoformat(), 'equity': 1, 'error': 'x', 'keys': True}},
                                {'bybit': (True, T0.isoformat()), 'okx': (True, 'hedge')}),
                               ({'bybit_demo': {'env': 'demo', 'keys': True, 'error': 'timeout', 'failed_at': T0.isoformat()},
                                 'binance_testnet': {'env': 'testnet', 'at': None, 'error': 'no keys', 'keys': False}},
                                {'bybit': (False, T0.isoformat()), 'binance': (None, None)})):
            jobs = {'account': {'at': None, 'error': None, 'value': None}, 'kalshi': {'at': None, 'error': None, 'value': None},
                    'hedge': {'at': T0.isoformat(), 'error': None, 'value': {}},
                    'venue_accounts': {'at': T0.isoformat(), 'error': None, 'value': {'accounts': accounts}}}
            with patch.dict(service.JOBS, jobs), patch.object(service.scheduler, 'perps_venue', return_value='okx'), \
                    patch.object(service, 'perps_account', return_value={'equity': 5000, 'at': 'hedge'}), \
                    patch.object(execution, 'venues', side_effect=venues):
                rows, error = service.venues_view({}, {}, None)
            self.assertIsNone(error)
            by = {r['id']: r for r in rows}
            for vid, (connected, at) in want.items():
                self.assertEqual((by[vid]['connected'], by[vid]['at']), (connected, at), vid)
            self.assertNotIn('connected_why', by['bybit'])
            if 'binance' in want:
                self.assertEqual(by['binance']['connected_why'], 'not read: no keys for its account')


if __name__ == '__main__':
    unittest.main()
