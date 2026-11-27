"""#538 slice B3: conservative API trims.

/api/desk and /api/pulse stop sending what no reader uses: the regime read (/api/market_read is its one home), the dev
flag, the session clock, the simulated paper book, the newest signals, the row counts and per-list sizes, each scanner's
newest signal time, the projections' inputs (hedge job value and time, sleeve history, scorecard curves), the pulse's
hedge, its retired Kalshi demo perps total and the "now" line's prose. /api/sparks is retired (404). /api/system gains
a top-level ``at``. Every field a cloud routine's playbook names is still served to the analyst token.

The readers were checked across terminal/static, ops/, lab/, qa/staging, .github/workflows, docs/ and the playbooks;
``StaticReaders`` keeps that true for the browser code and the qa/staging scripts. No network: netguard refuses it."""
import contextlib
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py
from tests import netguard  # noqa: E402

netguard.install()

# Fields /api/desk served until B3 that no reader used (the projections' inputs among them).
DESK_GONE = ('market_read', 'dev', 'sessions', 'paper', 'opportunities', 'counts', 'last_signal', 'rows',
             'hedge_at', 'hedge_job', 'sleeve_history', 'scorecard_curves')
PULSE_GONE = ('market_read', 'hedge')
# What a cloud routine's playbook names in /api/desk (docs/product/analyst-playbook.md "Every run" step 1 and "Review receipt";
# lab/forecasts/PLAYBOOK.md names ``/api/desk.routine``), each with the playbook text that names it.
PLAYBOOK_DESK = {'accounts': '`accounts`', 'ai_ideas': '`ai_ideas`', 'kalshi_trading': '`kalshi_trading`',
                 'scorecards': 'scorecards.ai_vs_market', 'forecasts': '`forecasts`', 'intel': '`intel`',
                 'analyst': 'analyst.learning', 'routine': '/api/desk.routine'}
PLAYBOOK_ROUTES = ('/api/market_read', '/api/pulse', '/api/list?kind=news&limit=100', '/api/list?kind=positions&limit=100',
                   '/api/list?kind=orders&limit=100', '/api/list?kind=kalshi_orders&limit=100',
                   '/api/list?kind=signals&limit=100', '/api/detail?kind=plan', '/api/research')

T0 = '2026-10-05T12:00:00+00:00'
READ = {'at': T0, 'regime': {'label': 'risk-off', 'score': -31, 'components': []},
        'gauges': {'vix': None, 'fear_greed': {'stocks': None, 'crypto': None}},
        'today': {'headline': 'Risk-off (-31), VIX 24.0', 'summary': 's', 'source': 'data', 'leanings': [], 'bot_plan': [],
                  'catalysts': [], 'top_news': []}, 'sources': []}
ACCOUNT = {'positions': [{'symbol': 'SPY', 'asset_class': 'us_equity', 'side': 'long', 'qty': 10.0, 'market_value': 6000.0,
                          'unrealized_pl': 12.0, 'unrealized_intraday_pl': 3.0, 'current_price': 600.0, 'owners': ['etf-sma-trend'],
                          'thesis': ['etf-sma-trend: Faber trend.'], 'target': 10, 'review': 'on target'}],
           'orders': [], 'sleeves': {},
           'ai_ideas': {'ideas': {}, 'closed': [], 'alpha': {'n': 0, 'mean_pct': None, 't': None}, 'veto_rate': 0.25,
                        'exit_reviews_ignored': {'n': 0, 'recent': []}}}
KALSHI = {'env': 'demo', 'at': T0, 'balance': {'equity_usd': 900.0, 'total_usd': 900.0}, 'resting_orders': [],
          'positions': [{'ticker': 'KXBTCD-26OCT0517-T84999.99', 'side': 'YES', 'contracts': 12, 'pnl': 0.57,
                         'close_time': '2026-10-05T21:00:00Z'}],
          'perps': {'venue': 'kalshi_demo_perps', 'label': 'demo, not evidence', 'equity': 180.0, 'margin_used': 178.8,
                    'positions': [{'ticker': 'KXBTCPERP1', 'side': 'SHORT', 'contracts': 167, 'pnl': -0.5}]}}
HEDGE = {'status': 'ok', 'exposure': {'BTC-USD': 0.016981},
         'trades': [{'ticker': 'KXBTCPERP1', 'side': 'sell', 'target': -169.81, 'exposure_coins': 0.016981, 'status': 'filled 3/3'}]}
INTEL = {'at': T0, 'session': 'regular', 'gainers': [], 'losers': [], 'actives': [], 'unusual': [], 'listing': 'verified',
         'standouts': [], 'news': []}


class _Service(unittest.TestCase):
    """The terminal's projections over a temporary volume (as tests/terminal/test_service.py sets it up), with every job's
    record restored after the test."""
    TOKEN = 'analyst-token-with-at-least-32-characters!'

    def setUp(self):
        from lab.trading import perps
        from lab.predmarkets import kalshi_names
        from lab.analyst import documents as analyst
        from lab.accounting import ledger
        from lab.scanners import engine as scanners
        from lab.core import activity
        from lab.trading import live as trader
        from lab.marketdata import board, fills
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        live = Path(self.dir.name)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for p in (patch.object(activity, 'LOG', live / 'activity.jsonl'), patch.object(ledger, 'DB', live / 'ledger.sqlite'),
                  patch.object(scanners, 'DB', live / 'scanners.sqlite'), patch.object(fills, 'DB', live / 'fill_quality.sqlite'),
                  patch.object(board, 'DB', live / 'cross_history.sqlite'), patch.object(perps, 'LIVE_DIR', live),
                  patch.object(analyst, 'STATE', live / 'analyst'), patch.object(trader, 'STATE_DIR', live),
                  patch.object(kalshi_names, 'fetch_market', side_effect=OSError('offline in tests'))):
            stack.enter_context(p)
        for name in scheduler.JOBS:
            stack.enter_context(patch.dict(scheduler.JOBS[name]))
        jobs = {'account': ACCOUNT, 'kalshi': KALSHI, 'hedge': HEDGE, 'market_read': READ, 'intel': INTEL}
        for name, value in jobs.items():
            scheduler.JOBS[name].update(value=value, at=T0, error=None)
        self.stack = stack


class DeskTrims(_Service):
    def test_desk_serves_none_of_the_unread_fields(self):
        desk = service.desk()
        self.assertEqual([k for k in DESK_GONE if k in desk], [])  # develop: all twelve were served
        self.assertFalse({'hedge_error', 'sleeve_valuations', 'sleeve_valuations_error'} & set(desk))  # never served

    def test_the_fields_readers_use_stay(self):
        desk = service.desk()
        kept = {'at', 'source', 'env', 'bot', 'accounts', 'analyst', 'plan', 'activity', 'scorecards', 'news', 'ledger', 'probes',
                'forecasts', 'routine', 'kalshi_trading', 'intel', 'brief', 'ai_ideas', 'cross_venue', 'settings', 'hedge',
                'book', 'alphas', 'venues'}
        self.assertLessEqual(kept, set(desk))
        self.assertEqual(desk['env'], 'production')  # the staging check reads it (docs/operations/staging.md)
        self.assertEqual(desk['hedge']['coins'][0]['coin'], 'BTC')  # the hedge view is still built from the hedge job's value
        self.assertEqual([p['symbol'] for p in desk['accounts']['alpaca_positions']], ['SPY'])

    def test_alphas_are_still_built_from_the_sleeve_history(self):
        from lab.trading import live
        journal = {'runs': [{'id': 'd1', 'at': '2026-10-01T13:31:00+00:00', 'session': 'open', 'executed': True, 'orders': [],
                             'sleeves': {'etf-sma-trend': {'nav': 1.0, 'shares': {'SPY': 10}, 'tier': 'promoted'}}},
                            {'id': 'd2', 'at': '2026-10-02T13:31:00+00:00', 'session': 'open', 'executed': True, 'orders': [],
                             'sleeves': {'etf-sma-trend': {'nav': 1.01, 'shares': {'SPY': 10}}}}],
                   'killed': {'crypto-trend': {'drawdown': -0.26}}}
        with patch.object(live, '_journal', return_value=journal):
            desk = service.desk()
        self.assertNotIn('sleeve_history', desk)
        alphas = {a['id']: a for a in desk['alphas']}
        self.assertEqual(alphas['etf-sma-trend']['forward']['series'],
                         [['2026-10-01T13:31:00+00:00', 0.0], ['2026-10-02T13:31:00+00:00', 0.01]])
        self.assertEqual((alphas['crypto-trend']['state'], alphas['crypto-trend']['risk']['drawdown']), ('FAILING', -0.26))

    def test_a_saved_production_desk_is_served_in_todays_shape(self):
        saved = {'at': T0, 'source': 'abc1234', 'env': 'production', 'news': [{'headline': 'h'}], 'market_read': READ, 'dev': False,
                 'sessions': {'label': 'new_york'}, 'paper': {'bankroll': 1000, 'simulated': True}, 'opportunities': [{'scanner': 's'}],
                 'counts': {'signals': 1}, 'last_signal': {'s': T0}, 'rows': service.DESK_ROWS, 'hedge_at': T0, 'hedge_job': None,
                 'sleeve_history': {}, 'scorecard_curves': {}}
        light = service.light_desk(saved)
        self.assertEqual([k for k in DESK_GONE if k in light], [])
        self.assertEqual((light['env'], light['source'], light['news']), ('production', 'abc1234', [{'headline': 'h'}]))


class PulseTrims(_Service):
    def test_pulse_serves_none_of_the_unread_fields(self):
        pulse = service.pulse()
        self.assertEqual([k for k in PULSE_GONE if k in pulse], [])  # develop: the read's slice and the full hedge view
        self.assertNotIn('kalshi_perps', pulse['totals'])  # develop: {equity, margin, label, open_pl}
        self.assertEqual(set(pulse['now']), {'next'})  # develop: headline, parts and focus as well

    def test_what_the_readers_use_stays(self):
        pulse = service.pulse()
        self.assertLessEqual({'at', 'source', 'heartbeat', 'liveness', 'now', 'events', 'totals', 'positions'}, set(pulse))
        self.assertEqual(set(pulse['totals']), {'alpaca', 'kalshi_demo', 'perps'})
        self.assertEqual(pulse['totals']['kalshi_demo'], {'balance': 900.0, 'open_pl': 0.57})
        self.assertEqual(pulse['now']['next'], service.now_text()['next'])  # desk-model.js nextActions reads it
        perp = [p for p in pulse['positions'] if p['venue'] == 'kalshi_perps']  # the retired perps' rows keep their label
        self.assertEqual([(p['symbol'], p['label']) for p in perp], [('KXBTCPERP1', 'demo, not evidence')])

    def test_a_saved_production_pulse_is_served_in_todays_shape(self):
        root = Path(self.dir.name) / 'fixtures'
        root.mkdir()
        (root / 'desk.json').write_text(json.dumps({'accounts': {'kalshi_demo': KALSHI}, 'intel': INTEL}))
        (root / 'pulse.json').write_text(json.dumps({
            'at': T0, 'source': 'abc1234', 'heartbeat': T0, 'events': [{'id': 1}], 'market_read': {'headline': 'x'}, 'hedge': {'coins': []},
            'now': {'headline': 'Holding 1 ETF', 'parts': [], 'focus': [], 'next': []},
            'totals': {'alpaca': {'equity': 1.0}, 'kalshi_perps': {'margin': 178.8}}}))
        code, body = service.fixture_response(root, '/api/pulse', '')
        self.assertEqual(code, 200)
        self.assertEqual([k for k in PULSE_GONE if k in body], [])
        self.assertEqual((set(body['now']), set(body['totals'])), ({'next'}, {'alpaca', 'perps'}))
        self.assertEqual((body['events'], body['heartbeat']), ([{'id': 1}], T0))


class SystemAt(_Service):
    def test_system_says_when_it_was_built(self):
        body = service.system()
        self.assertRegex(body.get('at') or '', r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}')  # develop: no `at`
        self.assertLessEqual({'sources', 'resources', 'marketdata', 'journal', 'notes'}, set(body))  # ops/jobs/alerts.py reads these


class Http(_Service):
    """The routes over HTTP: /api/sparks is gone, and the analyst token still reads every playbook-named field."""

    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': 'fixture-password-with-32-characters',
                                                         'DESK_ANALYST_TOKEN': self.TOKEN}))
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path):
        request = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}{path}',
                                         headers={'Authorization': 'Bearer ' + self.TOKEN})
        try:
            with urllib.request.urlopen(request, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'null')

    def test_sparks_is_retired(self):
        import marketdata
        self.assertNotIn('/api/sparks', marketdata.ROUTES)
        self.assertFalse(hasattr(marketdata, 'sparks'))
        for path in ('/api/sparks?symbols=SPY,BTC/USD', '/api/sparks'):
            self.assertEqual(self.get(path), (404, {'error': 'not_found'}), path)  # develop: 503 not_configured (no keys)
        self.assertLessEqual({'/api/bars', '/api/quotes', '/api/equity', '/api/kalshi/candles'}, set(marketdata.ROUTES))

    def test_the_analyst_token_reads_every_playbook_named_field(self):
        text = {name: (ROOT / name).read_text() for name in ('docs/product/analyst-playbook.md', 'lab/forecasts/PLAYBOOK.md')}
        for field, named in PLAYBOOK_DESK.items():  # the list follows the playbooks: each entry is named there
            self.assertTrue(any(named in t for t in text.values()), (field, named))
        self.assertFalse(set(PLAYBOOK_DESK) & service.DESK_UNSERVED)
        code, desk = self.get('/api/desk')
        self.assertEqual(code, 200)
        self.assertLessEqual(set(PLAYBOOK_DESK), set(desk))
        self.assertLessEqual({'ideas', 'reviews', 'learning'}, set(desk['analyst']))
        self.assertLessEqual({'alpaca_positions', 'perps', 'ai_ideas'}, set(desk['accounts']))
        self.assertEqual({k: desk['accounts']['alpaca_positions'][0][k] for k in ('thesis', 'target', 'review')},
                         {'thesis': ['etf-sma-trend: Faber trend.'], 'target': 10, 'review': 'on target'})
        self.assertLessEqual({'alpha', 'veto_rate', 'exit_reviews_ignored'}, set(desk['accounts']['ai_ideas']))
        self.assertLessEqual({'gainers', 'losers', 'actives', 'unusual', 'listing', 'standouts'}, set(desk['intel']))
        self.assertNotIn('big_names', desk['intel'])
        self.assertIn('ai_vs_market', desk['scorecards'])
        for path in PLAYBOOK_ROUTES:
            self.assertEqual(self.get(path)[0], 200, path)
        code, research = self.get('/api/research')
        self.assertIn('forecast_feed', research)  # both playbooks verify the forecast pickup there
        code, read = self.get('/api/market_read')
        self.assertEqual(read['regime']['label'], 'risk-off')  # the read's one home


class StaticReaders(unittest.TestCase):
    """No browser module and no browser QA script reads a field /api/desk or /api/pulse stopped serving."""
    DESK = re.compile(r'\b(?:desk|data\.desk|d)\??\.(' + '|'.join(DESK_GONE) + r')\b')
    PULSE = re.compile(r'\b(?:pulse|data\.pulse)\??\.(' + '|'.join(PULSE_GONE) + r')\b|totals\??\.kalshi_perps\b'
                       r'|\bnow\??\.(?:headline|parts|focus)\b')

    def sources(self):
        files = [p for p in (ROOT / 'terminal' / 'static').glob('*.js')] + list((ROOT / 'qa' / 'staging').glob('*.js'))
        return {p.relative_to(ROOT).as_posix(): p.read_text() for p in files}

    def test_no_live_reader_of_a_removed_field(self):
        hits = []
        for name, text in self.sources().items():
            for i, line in enumerate(text.splitlines(), 1):
                if self.DESK.search(line) or self.PULSE.search(line):
                    hits.append((name, i, line.strip()[:120]))
        self.assertEqual(hits, [])


if __name__ == '__main__':
    unittest.main()
