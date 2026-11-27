"""The evidence read model behind GET /api/evidence (lab/desk/evidence.py; #160, the amended contract on #122).

Proves the contract's shape, every top-level and fact status, env vs basis, link and route validation, bounded answers
from the sources given (nothing fabricated for a missing source), and research provenance: pinned only to a revision the
results file records, else unpinned with main links marked ``pinned: false``.
"""
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest

from lab.desk import evidence as ev

NOW = datetime(2026, 9, 26, 16, 0, tzinfo=timezone.utc)
AT = (NOW - timedelta(seconds=30)).isoformat(timespec='seconds')
TOP_KEYS = {'kind', 'id', 'status', 'claim', 'route', 'facts', 'records', 'related'}
META_KEYS = {'as_of', 'source', 'status', 'env', 'basis'}

SPY = {'symbol': 'SPY', 'asset_class': 'us_equity', 'side': 'long', 'qty': 12.0, 'avg_entry_price': 560.1, 'current_price': 571.2,
       'market_value': 6854.4, 'cost_basis': 6721.2, 'unrealized_pl': 133.2, 'unrealized_intraday_pl': 4.0,
       'owners': ['etf-sma-trend'], 'target': 12, 'review': 'on target', 'sl': None, 'exit_rule': None,
       'thesis': ['etf-sma-trend: ETFs above their long moving average, else cash']}
BTC = {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': 0.01, 'current_price': 65000.0, 'owners': ['crypto-trend']}
ORDERS = [{'ref': 'lab-2026-09-26-open-SPY', 'symbol': 'SPY', 'side': 'buy', 'qty': 2.0, 'notional': None, 'status': 'filled',
           'type': 'market', 'time_in_force': 'opg', 'submitted_at': '2026-09-26T13:25:00+00:00', 'filled_at': '2026-09-26T13:30:01+00:00',
           'filled_qty': 2.0, 'filled_avg_price': 571.0, 'tag': 'strategy', 'position_intent': 'buy_to_open'},
          {'ref': 'probe-x', 'symbol': 'BTC/USD', 'side': 'buy', 'qty': None, 'notional': 5.0, 'status': 'canceled', 'tag': 'probe',
           'submitted_at': '2026-09-26T12:00:00+00:00'}]
JOURNAL = {'sleeves': {'etf-sma-trend': {'tier': 'promoted', 'nav': 1.05, 'peak': 1.10, 'capital': 25000, 'updated': '2026-09-25T20:05:00+00:00',
                                         'marks': {'SPY': 571}}},
           'killed': {'crypto-trend': {'at': '2026-09-20T01:00:00+00:00', 'drawdown': -0.26}},
           'ai_ideas': {'ideas': {'a': {'symbol': 'NVDA'}}, 'closed': [{'status': 'closed', 'pnl': 12.5}, {'status': 'not filled', 'pnl': 0}],
                        'realized_before': 1.5},
           'runs': [{'id': '2026-09-26-open', 'at': '2026-09-26T13:25:00+00:00', 'session': 'open', 'executed': True,
                     'signals': {'huge': 'inputs'}, 'orders': [{'client_order_id': 'lab-2026-09-26-open-SPY', 'symbol': 'SPY', 'side': 'buy',
                                                                'note': 'closes the short first; the long opens at the next session'}]}]}
SPECS = {'etf-sma-trend': {'tier': 'promoted', 'allocation': 0.25, 'kill': -0.2},
         'etf-tsmom-ls': {'tier': 'promoted', 'allocation': 0.1, 'cap': {'max': 0.1, 'decided': '2026-09-26', 'by': 'user', 'reason': 'PBO 0.89'}}}
ROWS = {'etf-sma-trend': {'experiment': 'etf-sma-trend', 'verdict': 'PASS', 'reasons': ['passed'], 'trials': 8, 'dev_dsr': 0.95,
                          'holdout_sharpe': 0.97, 'holdout_t': 2.1, 'holdout_start': '2018-01-01', 'holdout_end': '2026-09-25', 'stale': False},
        'old-idea': {'experiment': 'old-idea', 'verdict': 'FAIL', 'reasons': ['dev DSR 0.2 vs 0.9'], 'stale': True},
        'kalshi-study': {'experiment': 'kalshi-study', 'verdict': 'FAIL', 'kind': 'kalshi_study', 'study': 'kalshi_x', 'stale': False}}


def ok(at=AT):
    return ev.source('ok', at)


def walk_links(body):
    return [r['link'] for r in body['records'] if r.get('link')] + [r['route'] for r in body['related']] + ([body['route']] if body['route'] else [])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.results, self.experiments = root / 'results', root / 'experiments'
        self.results.mkdir()
        self.experiments.mkdir()
        (self.experiments / 'etf-sma-trend.toml').write_text('hypothesis = "x"\n')
        self.write_result('etf-sma-trend', {'holdout': {'at': '2026-09-25T07:18:52+00:00', 'looks': 1, 'data_version': 2, 'equity': [[1, 2]] * 5},
                                            'developed_at': '2026-09-24T10:00:00+00:00', 'previous_holdouts': [{'at': '2026-09-25T07:00:03+00:00', 'looks': 1}]})
        self.board = {'generated_at': '2026-09-25T21:32:38+00:00', 'rows': dict(ROWS)}
        self.board_src = ev.source('ok', '2026-09-25T21:32:38+00:00')

    def write_result(self, name, doc):
        (self.results / f'{name}.json').write_text(json.dumps(doc))

    def dirs(self):
        return {'results_dir': self.results, 'experiments_dir': self.experiments}

    def assertContract(self, body):
        self.assertTrue(TOP_KEYS <= set(body), set(body))
        self.assertIn(body['status'], ev.STATUSES)
        for f in body['facts']:
            self.assertEqual(set(f), {'label', 'value', 'meta'})
            self.assertTrue(META_KEYS <= set(f['meta']), f)
            self.assertIn(f['meta']['status'], ev.META_STATUSES)
            self.assertIn(f['meta']['env'], ev.ENVS)
            self.assertIn(f['meta']['basis'], ev.BASES)
            self.assertNotIn('replay', f['meta']['status'])
        for r in body['records']:
            self.assertTrue({'type', 'id', 'at', 'link'} <= set(r))
        for r in body['related']:
            self.assertEqual(set(r), {'kind', 'id', 'label', 'route'})
            self.assertIn(r['kind'], ev.KINDS)
            self.assertTrue(ev.valid_id(r['kind'], r['id']))
        for link in walk_links(body):
            self.assertEqual(ev.safe_link(link), link)
        if body['status'] not in ('ok', 'stale'):
            self.assertIsNone(body['claim'])
            self.assertIn('reason', body)
        json.dumps(body)  # serialisable as is


class Primitives(Base):
    def test_ids_per_kind(self):
        for kind, good in (('position', 'SPY'), ('position', 'BTCUSD'), ('position', 'KXBTCD-25SEP26-T109999.99'), ('position', 'BTC/USD'),
                           ('sleeve', 'etf-sma-trend'), ('sleeve', 'ai-ideas'), ('order', 'lab-2026-09-26-open-SPY'), ('order', 'o-0123456789abcdef'),
                           ('verdict', 'etf-sma-trend'), ('market', 'BTC')):
            self.assertTrue(ev.valid_id(kind, good), (kind, good))
        for kind, bad in (('position', ''), ('position', '../x'), ('position', 'SPY<script>'), ('sleeve', 'ETF'), ('sleeve', '../../etc'),
                          ('order', 'a b'), ('verdict', '../leaderboard'), ('verdict', '.hidden'), ('market', 'btc'), ('market', 'X' * 13),
                          ('nope', 'SPY'), ('position', None), ('position', 'x' * 65)):
            self.assertFalse(ev.valid_id(kind, bad), (kind, bad))

    def test_order_ref_is_the_client_order_id_or_its_hash(self):
        self.assertEqual(ev.order_ref('lab-2026-09-26-open-SPY'), 'lab-2026-09-26-open-SPY')
        hashed = ev.order_ref('manual order #1 / weird')
        self.assertRegex(hashed, r'^o-[0-9a-f]{16}$')
        self.assertEqual(hashed, ev.order_ref('manual order #1 / weird'))  # stable
        self.assertTrue(ev.valid_id('order', hashed))
        self.assertIsNone(ev.order_ref(None))
        self.assertIsNone(ev.order_ref(''))

    def test_alpaca_orders_serve_their_ref(self):
        from lab.trading import live
        row = live.order_row({'symbol': 'SPY', 'side': 'buy', 'status': 'filled', 'client_order_id': 'lab-2026-09-26-open-SPY',
                              'id': 'e0b1c2d3-uuid-never-needed'})
        self.assertEqual(row['ref'], 'lab-2026-09-26-open-SPY')
        self.assertNotIn('client_order_id', row)
        self.assertIsNone(live.order_row({'symbol': 'SPY', 'side': 'buy', 'status': 'new'})['ref'])

    def test_order_rows_serve_the_brokers_limit_and_stop_prices_and_never_infer_them(self):
        # #692: the chart drawer draws LMT/STOP lines only from prices the broker reported
        from lab.trading import live
        stop = live.order_row({'symbol': 'SKY', 'side': 'sell', 'status': 'new', 'type': 'stop_limit',
                               'limit_price': '0.0815', 'stop_price': '0.0820'})
        self.assertEqual((stop['limit_price'], stop['stop_price']), (0.0815, 0.082))
        market = live.order_row({'symbol': 'SPY', 'side': 'buy', 'status': 'filled', 'type': 'market',
                                 'limit_price': None, 'stop_price': ''})
        self.assertEqual((market['limit_price'], market['stop_price']), (None, None))
        self.assertEqual((live.order_row({'symbol': 'SPY', 'side': 'buy', 'status': 'new'})['limit_price']), None)

    def test_only_repo_links_and_app_routes_pass(self):
        good = ('https://github.com/example-owner/polymarket-research-desk/blob/main/lab/experiments/x.toml',
                'https://github.com/example-owner/polymarket-research-desk/blob/abc1234/lab/results/x.json',
                'https://github.com/example-owner/polymarket-research-desk/issues/160', '#research/etf-sma-trend', '#desk', '#alpha/ai-ideas',
                '#desk/BTC%2FUSD')
        for url in good:
            self.assertEqual(ev.safe_link(url), url, url)
        bad = ('javascript:alert(1)', 'http://github.com/example-owner/polymarket-research-desk/blob/main/x',
               'https://github.com/someone/else/blob/main/x', 'https://github.com.evil.com/example-owner/polymarket-research-desk/blob/main/x',
               'https://github.com@evil.com/example-owner/polymarket-research-desk/blob/main/x',
               'https://github.com:8443/example-owner/polymarket-research-desk/blob/main/x',
               'https://github.com/example-owner/polymarket-research-desk/blob/main/../../../other/repo',
               'https://github.com/example-owner/polymarket-research-desk/blob/main/x?token=1',
               'https://github.com/example-owner/polymarket-research-desk/blob/main/x#frag', '//evil.com/x', '/api/desk', '#admin',
               '#desk/<img>', 'data:text/html,x', 'https://raw.githubusercontent.com/example-owner/polymarket-research-desk/main/x',
               '#research/' + 'x' * 400, None, 42)
        for url in bad:
            self.assertIsNone(ev.safe_link(url), url)

    def test_routes_use_the_current_router_only(self):
        self.assertEqual(ev.route('alpha', 'etf-sma-trend'), '#alpha/etf-sma-trend')
        self.assertEqual(ev.route('research', 'etf-sma-trend'), '#research/etf-sma-trend')
        self.assertEqual(ev.route('markets', 'BTC'), '#markets/BTC')
        self.assertEqual(ev.route('execution', 'alpaca'), '#execution/alpaca')
        # the Desk opens a position by its symbol (C12, #162): encoded as encodeURIComponent does
        self.assertEqual(ev.route('desk', 'SPY'), '#desk/SPY')
        self.assertEqual(ev.route('desk', 'BTC/USD'), '#desk/BTC%2FUSD')
        self.assertEqual(ev.route('system', 'journal'), '#system')  # System opens no entity id from here
        self.assertIsNone(ev.route('overview'))
        self.assertIsNone(ev.route('book', 'SPY'))
        self.assertEqual(set(ev.PAGES), {'desk', 'alpha', 'markets', 'execution', 'research', 'system', 'settings'})

    def test_job_sources(self):
        self.assertEqual(ev.job_source({'value': {}, 'at': AT, 'error': None}, 60, NOW)['status'], 'ok')
        self.assertEqual(ev.job_source({'value': {}, 'at': (NOW - timedelta(minutes=10)).isoformat(), 'error': None}, 60, NOW)['status'], 'stale')
        self.assertEqual(ev.job_source({'value': None, 'at': None, 'error': None}, 60, NOW)['reason'], 'not_read_yet')
        failed = ev.job_source({'value': {'at': '2026-09-26T15:00:00+00:00'}, 'at': AT, 'error': 'HTTPError 503: secret-bearing text'}, 60, NOW)
        self.assertEqual((failed['status'], failed['failed_at'], failed['last_ok_at']), ('failed', AT, '2026-09-26T15:00:00+00:00'))
        self.assertNotIn('secret', json.dumps(failed))

    def test_values_are_bounded_data(self):
        f = ev.fact('Thesis', ['x' * 1000, {'nested': 1}, 3, float('nan')] + ['y'] * 30, ev.meta(ok(), 's', 'paper', 'observed'))
        self.assertLessEqual(len(f['value']), ev.MAX_LIST)
        self.assertLessEqual(len(f['value'][0]), ev.MAX_TEXT)
        self.assertNotIn({'nested': 1}, f['value'])
        self.assertIsNone(f['value'][2])  # NaN is not a number the page can show
        self.assertEqual(ev.fact('x', '<b> hi\x00</b>', ev.meta(ok(), 's', 'paper', 'observed'))['value'], '<b> hi </b>')  # data, not markup
        self.assertIsNone(ev.fact('x', {'a': 1}, ev.meta(ok(), 's', 'paper', 'observed'))['value'])
        with self.assertRaises(AssertionError):
            ev.meta(ok(), 's', 'mainnet', 'observed')
        with self.assertRaises(AssertionError):
            ev.meta(ok(), 's', 'paper', 'replay')


class Positions(Base):
    def call(self, symbol, alpaca_src=None, kalshi_src=None, positions=(SPY, BTC), kalshi_positions=()):
        return ev.position(symbol, alpaca={'src': alpaca_src or ok(), 'positions': list(positions), 'orders': ORDERS},
                           kalshi={'src': kalshi_src or ok(), 'positions': list(kalshi_positions)},
                           experiments={'etf-sma-trend'}, coins={'BTC', 'ETH'})

    def test_an_alpaca_position_with_its_owner_orders_and_research(self):
        body = self.call('SPY')
        self.assertContract(body)
        self.assertEqual((body['status'], body['route']), ('ok', '#desk/SPY'))
        self.assertEqual(body['claim'], '12 SPY held long in the Alpaca paper account; owners: etf-sma-trend')
        by = {f['label']: f for f in body['facts']}
        self.assertEqual(by['Quantity']['value'], 12.0)
        self.assertEqual((by['Quantity']['meta']['env'], by['Quantity']['meta']['basis']), ('paper', 'broker-confirmed'))
        self.assertEqual(by['Owners']['meta']['basis'], 'modelled')
        self.assertEqual(by['Thesis']['meta']['basis'], 'observed')
        self.assertNotIn('Stop', by)  # absent in the source: left out, never shown as 0
        self.assertEqual({(r['kind'], r['id'], r['route']) for r in body['related']},
                         {('sleeve', 'etf-sma-trend', '#alpha/etf-sma-trend'), ('verdict', 'etf-sma-trend', '#research/etf-sma-trend'),
                          ('order', 'lab-2026-09-26-open-SPY', '#execution/alpaca')})
        self.assertEqual([r['id'] for r in body['records']], ['lab-2026-09-26-open-SPY'])

    def test_a_crypto_position_links_its_market_and_its_probe_order(self):
        body = self.call('BTCUSD')
        self.assertIn(('market', 'BTC', '#markets/BTC'), {(r['kind'], r['id'], r['route']) for r in body['related']})
        self.assertIn('probe-x', [r['id'] for r in body['related'] if r['kind'] == 'order'])

    def test_a_kalshi_demo_position_is_env_demo_even_though_broker_confirmed(self):
        body = self.call('KXFED-26OCT-H25', kalshi_positions=[{'ticker': 'KXFED-26OCT-H25', 'side': 'YES', 'contracts': 10, 'avg_price': .53,
                                                               'mark': .55, 'value': 5.5, 'pnl': .2, 'name': 'Fed hikes'}])
        self.assertContract(body)
        self.assertEqual(body['status'], 'ok')
        self.assertEqual({f['meta']['env'] for f in body['facts']}, {'demo'})  # every figure stays demo
        # Astra on #164: only the broker's own records are broker-confirmed; the mark is the production mid (observed)
        # and value and P&L are calculated from it (modelled)
        self.assertEqual({f['label']: f['meta']['basis'] for f in body['facts']},
                         {'Contracts': 'broker-confirmed', 'Side': 'broker-confirmed', 'Average price': 'broker-confirmed',
                          'Mark': 'observed', 'Value': 'modelled', 'Open P&L': 'modelled'})
        self.assertIn('Kalshi demo account', body['claim'])

    def test_stale_source_marks_every_fact_stale(self):
        body = self.call('SPY', alpaca_src=ev.source('stale', AT, 'source_stale'))
        self.assertContract(body)
        self.assertEqual(body['status'], 'stale')
        self.assertTrue(all(f['meta']['status'] == 'stale' and f['meta']['reason'] for f in body['facts']))

    def test_failed_source_serves_no_figures(self):
        failed = ev.source('failed', None, 'source_failed', AT, '2026-09-26T15:00:00+00:00')
        body = self.call('SPY', alpaca_src=failed, positions=[])
        self.assertContract(body)
        self.assertEqual((body['status'], body['facts'], body['failed_at'], body['last_ok_at']),
                         ('failed', [], AT, '2026-09-26T15:00:00+00:00'))
        self.assertEqual(body['reason'], ev.REASONS['source_failed'])
        # found in a healthy account while the other failed: the healthy one answers
        found = self.call('KXFED', alpaca_src=failed, positions=[], kalshi_positions=[{'ticker': 'KXFED', 'contracts': 1}])
        self.assertEqual(found['status'], 'ok')

    def test_missing_unknown_empty_and_not_read_yet(self):
        body = self.call('QQQ')
        self.assertContract(body)
        self.assertEqual((body['status'], body['reason'], body['facts']), ('missing', ev.REASONS['unknown_id'], []))
        self.assertEqual(body['searched'], ['Alpaca paper account', 'Kalshi demo account'])
        empty = self.call('QQQ', positions=[])
        self.assertEqual((empty['status'], empty['reason']), ('empty', ev.REASONS['no_rows']))
        cold = self.call('SPY', alpaca_src=ev.source('missing', None, 'not_read_yet'), kalshi_src=ev.source('missing', None, 'not_read_yet'), positions=[])
        self.assertEqual((cold['status'], cold['reason']), ('missing', ev.REASONS['not_read_yet']))
        self.assertContract(cold)

    def test_source_text_stays_data_and_bad_owner_ids_are_not_linked(self):
        evil = dict(SPY, owners=['<script>alert(1)</script>', 'javascript:x'], thesis=['<img src=x onerror=alert(1)>'])
        body = self.call('SPY', positions=[evil])
        self.assertContract(body)
        self.assertEqual(body['related'], [{'kind': 'order', 'id': 'lab-2026-09-26-open-SPY', 'label': 'buy 2 SPY · filled', 'route': '#execution/alpaca'}])
        self.assertEqual({f['label']: f['value'] for f in body['facts']}['Thesis'], ['<img src=x onerror=alert(1)>'])  # JSON string only

    def test_bounded(self):
        orders = [dict(ORDERS[0], ref=f'lab-2026-09-{i:02d}-open-SPY') for i in range(1, 29)]
        body = ev.position('SPY', alpaca={'src': ok(), 'positions': [dict(SPY, owners=[f'sleeve-{i}' for i in range(40)])], 'orders': orders},
                           kalshi={'src': ok(), 'positions': []})
        self.assertLessEqual(len(body['related']), ev.MAX_RELATED)
        self.assertLessEqual(len(body['records']), 5)
        self.assertLessEqual(len(body['facts']), ev.MAX_FACTS)


class Research(Base):
    def call(self, name, board=None, src=None):
        return ev.verdict(name, board=board or self.board, board_src=src or self.board_src, sleeves={'etf-sma-trend'}, **self.dirs())

    def test_unpinned_verdict_links_main_and_says_so(self):
        body = self.call('etf-sma-trend')
        self.assertContract(body)
        self.assertEqual((body['status'], body['route']), ('ok', '#research/etf-sma-trend'))
        self.assertEqual(body['claim'], 'etf-sma-trend: PASS, holdout evaluated 2026-09-25')
        self.assertEqual(body['provenance'], {'status': 'unpinned', 'revision': None, 'source': 'lab/results/etf-sma-trend.json',
                                              'reason': ev.REASONS['unpinned']})
        spec, result = body['records'][0], body['records'][1]
        self.assertEqual((spec['type'], spec['pinned'], spec['revision']), ('experiment_spec', False, None))
        self.assertTrue(spec['link'].endswith('/blob/main/lab/experiments/etf-sma-trend.toml'))
        self.assertEqual((result['type'], result['at'], result['pinned']), ('result_file', '2026-09-25T07:18:52+00:00', False))
        self.assertEqual(body['records'][2]['type'], 'previous_holdout')
        by = {f['label']: f for f in body['facts']}
        self.assertEqual((by['Holdout Sharpe']['meta']['env'], by['Holdout Sharpe']['meta']['basis']), ('production-data', 'simulated'))
        self.assertEqual(by['Holdout looks']['value'], 1)
        self.assertEqual(body['related'], [{'kind': 'sleeve', 'id': 'etf-sma-trend', 'label': 'etf-sma-trend sleeve', 'route': '#alpha/etf-sma-trend'}])

    def test_pinned_only_to_the_recorded_revision(self):
        self.write_result('etf-sma-trend', {'holdout': {'at': '2026-09-25T07:18:52+00:00', 'looks': 1, 'evaluated_at_commit': 'abc1234def'}})
        body = self.call('etf-sma-trend')
        self.assertEqual(body['provenance'], {'status': 'pinned', 'revision': 'abc1234def', 'source': 'lab/results/etf-sma-trend.json'})
        self.assertTrue(all(r['link'] is None or '/blob/abc1234def/' in r['link'] for r in body['records']))
        self.assertTrue(all(r.get('pinned') for r in body['records'] if r['type'] != 'previous_holdout'))
        # a malformed revision is not a revision, and a top-level commit is not the evaluation's: unpinned, never guessed
        for doc in ({'holdout': {'at': '2026-09-25T07:18:52+00:00', 'evaluated_at_commit': 'HEAD; rm -rf'}},
                    {'holdout': {'at': '2026-09-25T07:18:52+00:00'}, 'source_commit': 'abc1234def'}):
            self.write_result('etf-sma-trend', doc)
            self.assertEqual(self.call('etf-sma-trend')['provenance']['status'], 'unpinned')

    def test_no_result_file_no_spec_no_links_and_no_invented_evaluation(self):
        body = self.call('old-idea')
        self.assertContract(body)
        self.assertEqual(body['status'], 'stale')  # the leaderboard marks it stale or contaminated
        self.assertEqual(body['records'], [])
        self.assertEqual(body['provenance']['source'], None)
        self.assertEqual(body['claim'], 'old-idea: FAIL')
        self.assertNotIn('Holdout evaluated at', {f['label'] for f in body['facts']})
        self.assertTrue(all(f['meta']['status'] == 'stale' for f in body['facts']))
        self.assertEqual(body['related'], [])

    def test_a_study_reads_its_study_file(self):
        self.write_result('kalshi_x', {'holdout': {'at': '2026-09-20T00:00:00+00:00'}})
        body = self.call('kalshi-study')
        self.assertEqual([r['id'] for r in body['records']], ['kalshi_x'])

    def test_unreadable_result_file_is_a_failed_fact(self):
        (self.results / 'etf-sma-trend.json').write_text('{not json')
        body = self.call('etf-sma-trend')
        gaps = [f for f in body['facts'] if f['label'] == 'Results file']
        self.assertEqual((gaps[0]['value'], gaps[0]['meta']['status']), (None, 'failed'))

    def test_board_statuses(self):
        self.assertEqual(self.call('nope')['status'], 'missing')
        self.assertEqual(self.call('nope', board={'rows': {}})['status'], 'empty')
        failed = self.call('etf-sma-trend', src=ev.source('failed', None, 'source_failed'))
        self.assertContract(failed)
        self.assertEqual(failed['status'], 'failed')
        board, src = ev.leaderboard(self.results / 'leaderboard.json')  # absent
        self.assertEqual((src['status'], src['reason']), ('missing', 'source_missing'))
        (self.results / 'leaderboard.json').write_text(json.dumps({'generated_at': 'g', 'experiments': [{'experiment': 'a', 'equity': [1] * 9}]}))
        board, src = ev.leaderboard(self.results / 'leaderboard.json')
        self.assertEqual((src['status'], board['rows']), ('ok', {'a': {'experiment': 'a'}}))  # curves are never kept


class Sleeves(Base):
    def call(self, name, journal=JOURNAL, jsrc=None, specs=SPECS):
        return ev.sleeve(name, journal_doc=journal, journal_src=jsrc or ok(), specs=specs, board=self.board, board_src=self.board_src,
                         positions=[SPY, BTC], now=NOW, **self.dirs())

    def test_a_sleeve_with_config_model_nav_and_research(self):
        body = self.call('etf-sma-trend')
        self.assertContract(body)
        self.assertEqual(body['claim'], 'etf-sma-trend: promoted sleeve at 25.0% of the strategy account')
        by = {f['label']: f for f in body['facts']}
        self.assertEqual((by['Allocation']['value'], by['Allocation']['meta']['basis']), (0.25, 'observed'))
        self.assertEqual((by['Forward model NAV']['meta']['basis'], by['Forward model NAV']['meta']['env']), ('modelled', 'paper'))
        self.assertEqual(by['Drawdown from peak']['value'], round(1.05 / 1.10 - 1, 6))
        self.assertEqual(by['Verdict']['meta']['basis'], 'simulated')
        self.assertEqual(body['provenance']['status'], 'unpinned')
        self.assertEqual({(r['kind'], r['id']) for r in body['related']}, {('verdict', 'etf-sma-trend'), ('position', 'SPY')})

    def test_an_old_sleeve_record_is_stale_in_a_fresh_journal(self):
        """Astra on #164 (P2 1): the journal file is current, but this sleeve's NAV was last updated a week ago."""
        old = dict(JOURNAL, sleeves={'etf-sma-trend': dict(JOURNAL['sleeves']['etf-sma-trend'], updated='2026-09-19T20:05:00+00:00')})
        body = self.call('etf-sma-trend', journal=old)
        self.assertContract(body)
        self.assertEqual(body['status'], 'stale')
        nav = {f['label']: f for f in body['facts']}['Forward model NAV']
        self.assertEqual((nav['meta']['status'], nav['meta']['as_of'], nav['meta']['reason']),
                         ('stale', '2026-09-19T20:05:00+00:00', ev.REASONS['record_stale']))
        self.assertEqual({f['label']: f for f in body['facts']}['Allocation']['meta']['status'], 'ok')  # config is not the record
        undated = dict(JOURNAL, sleeves={'etf-sma-trend': {'nav': 1.0, 'peak': 1.0}})
        self.assertEqual(self.call('etf-sma-trend', journal=undated)['status'], 'stale')
        fresh = {f['label']: f for f in self.call('etf-sma-trend')['facts']}['Forward model NAV']
        self.assertEqual((fresh['meta']['status'], fresh['meta']['as_of']), ('ok', '2026-09-25T20:05:00+00:00'))

    def test_cap_kill_and_ai_book(self):
        capped = {f['label']: f['value'] for f in self.call('etf-tsmom-ls')['facts']}
        self.assertEqual((capped['Allocation cap'], capped['Cap reason']), (0.1, 'PBO 0.89'))
        killed = self.call('crypto-trend')
        self.assertEqual({f['label']: f['value'] for f in killed['facts']}['Drawdown at kill'], -0.26)
        ai = {f['label']: f['value'] for f in self.call('ai-ideas')['facts']}
        self.assertEqual((ai['Open ideas'], ai['Closed ideas'], ai['Realized P&L (net of stressed costs)']), (1, 1, 14.0))

    def test_failed_and_missing_journal(self):
        failed = self.call('etf-sma-trend', journal={}, jsrc=ev.source('failed', None, 'source_failed', AT))
        self.assertContract(failed)
        self.assertEqual(failed['status'], 'failed')
        self.assertNotIn('Forward model NAV', {f['label'] for f in failed['facts'] if f['value'] is not None})
        self.assertIn(('Forward model NAV', None, 'failed'), [(f['label'], f['value'], f['meta']['status']) for f in failed['facts']])
        unknown = self.call('crypto_fair')
        self.assertEqual((unknown['status'], unknown['reason']), ('missing', ev.REASONS['not_a_sleeve']))
        cold = self.call('etf-x', journal={}, jsrc=ev.source('missing', None, 'not_read_yet'), specs={})
        self.assertEqual((cold['status'], cold['reason']), ('missing', ev.REASONS['not_read_yet']))

    def test_journal_file_is_read_bounded_and_cached(self):
        path = Path(self.tmp.name) / 'state.json'
        doc, src = ev.journal(path)
        self.assertEqual((doc, src['status']), ({}, 'missing'))
        path.write_text(json.dumps(dict(JOURNAL, runs=[dict(JOURNAL['runs'][0], id=f'r{i}') for i in range(250)])))
        doc, src = ev.journal(path)
        self.assertEqual((src['status'], len(doc['runs'])), ('ok', 200))
        self.assertNotIn('signals', doc['runs'][0])  # the runs' signal inputs are dropped
        self.assertIs(ev.journal(path)[0], doc)  # unchanged file: not parsed again
        path.write_text('{broken')
        self.assertEqual(ev.journal(path)[1]['status'], 'failed')


class Orders(Base):
    def call(self, ref, src=None, orders=ORDERS, journal=JOURNAL, jsrc=None):
        return ev.order(ref, account_src=src or ok(), orders=orders, journal_doc=journal, journal_src=jsrc or ok())

    def test_a_strategy_order_with_its_session_run_and_note(self):
        body = self.call('lab-2026-09-26-open-SPY')
        self.assertContract(body)
        self.assertEqual((body['status'], body['route']), ('ok', '#execution/alpaca'))
        self.assertEqual(body['claim'], 'buy 2 SPY: filled, 2 filled at 571')
        by = {f['label']: f for f in body['facts']}
        self.assertEqual((by['Status']['meta']['basis'], by['Status']['meta']['env']), ('broker-confirmed', 'paper'))
        self.assertEqual(by['Session run']['value'], '2026-09-26-open')
        self.assertEqual(by['Order note']['value'], 'closes the short first; the long opens at the next session')
        self.assertNotIn('Rationale', by)
        self.assertEqual([r['type'] for r in body['records']], ['order', 'session_run'])
        self.assertEqual(body['related'], [{'kind': 'position', 'id': 'SPY', 'label': 'SPY', 'route': '#desk/SPY'}])

    def test_rationale_is_an_explicit_gap_when_not_recorded(self):
        body = self.call('probe-x')
        by = {f['label']: f for f in body['facts']}
        self.assertEqual((by['Rationale']['value'], by['Rationale']['meta']['status'], by['Rationale']['meta']['reason']),
                         (None, 'missing', ev.REASONS['not_recorded']))
        self.assertEqual(body['claim'], 'buy $5 BTC/USD: canceled')
        self.assertEqual(body['related'][0]['id'], 'BTCUSD')

    def test_statuses(self):
        self.assertEqual(self.call('lab-nope')['status'], 'missing')
        self.assertEqual(self.call('lab-nope', orders=[])['status'], 'empty')
        failed = self.call('lab-2026-09-26-open-SPY', src=ev.source('failed', None, 'source_failed', AT))
        self.assertContract(failed)
        self.assertEqual((failed['status'], failed['facts']), ('failed', []))
        stale = self.call('lab-2026-09-26-open-SPY', src=ev.source('stale', AT, 'source_stale'))
        self.assertEqual(stale['status'], 'stale')
        nojournal = self.call('lab-2026-09-26-open-SPY', journal={}, jsrc=ev.source('failed', None, 'source_failed', AT))
        self.assertEqual(nojournal['status'], 'ok')
        self.assertIn(('Session run', None, 'failed'), [(f['label'], f['value'], f['meta']['status']) for f in nojournal['facts']])


class Markets(Base):
    SNAP = {'at': AT, 'index': 65000.0, 'usdt_usd': 1.0, 'spot_range_bp': 4.2, 'funding_range_8h_bp': 1.1, 'stale': False,
            'rows': [{'venue': 'coinbase', 'kind': 'spot', 'mid': 65001.0, 'stale': False},
                     {'venue': 'binance', 'kind': 'perp', 'mid': 64990.0, 'stale': True},
                     {'venue': 'bybit', 'kind': 'perp', 'mid': None, 'error': 'HTTP 403 Forbidden: CloudFront geo-block id=XYZ'}]}

    def test_a_market_from_the_snapshot_with_per_venue_state(self):
        body = ev.market('BTC', src=ok(), snap=self.SNAP, coins={'BTC': {}}, positions=[SPY, BTC])
        self.assertContract(body)
        self.assertEqual((body['status'], body['route'], body['claim']), ('ok', '#markets/BTC', 'BTC spot index 65,000 across 2 venue quotes'))
        by = {f['label']: f for f in body['facts']}
        self.assertEqual((by['Spot index']['meta']['env'], by['Spot index']['meta']['basis']), ('production-data', 'observed'))
        self.assertEqual(by['binance perp mid']['meta']['status'], 'stale')
        self.assertEqual((by['bybit perp mid']['value'], by['bybit perp mid']['meta']['status']), (None, 'failed'))
        self.assertNotIn('CloudFront', json.dumps(body))  # no raw upstream error text
        self.assertEqual(body['related'], [{'kind': 'position', 'id': 'BTCUSD', 'label': 'BTCUSD', 'route': '#desk/BTCUSD'}])

    def test_statuses(self):
        self.assertEqual(ev.market('BTC', src=ok(), snap=dict(self.SNAP, stale=True))['status'], 'stale')
        failed = ev.market('BTC', src=ev.source('failed', None, 'source_failed', AT), snap=None)
        self.assertContract(failed)
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(ev.market('BTC', src=ev.source('missing', None, 'not_read_yet'), snap=None)['status'], 'missing')
        self.assertEqual(ev.market('XRP', src=ok(), snap=None, coins={'BTC': {}})['reason'], ev.REASONS['unknown_id'])




class DeskSqliteEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.db_path = self.state_dir / 'desk.sqlite'
        con = sqlite3.connect(self.db_path)
        con.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, stream TEXT, at TEXT, body TEXT)")
        con.commit()
        con.close()
        ev._FILES.clear()

    def tearDown(self):
        ev._FILES.clear()
        self.tmp.cleanup()

    def test_load_lines_resolves_from_desk_sqlite_when_flat_file_removed(self):
        con = sqlite3.connect(self.db_path)
        con.execute(
            "INSERT INTO records (id, stream, at, body) VALUES (1, 'valuations', '2026-10-25T10:00:00Z', ?)",
            (json.dumps({'id': 'v-1', 'sleeve': 'etf-sma-trend', 'fill_nav': 1.05}),)
        )
        con.execute(
            "INSERT INTO records (id, stream, at, body) VALUES (2, 'valuations', '2026-10-25T11:00:00Z', ?)",
            (json.dumps({'id': 'v-2', 'sleeve': 'etf-sma-trend', 'fill_nav': 1.06}),)
        )
        con.commit()
        con.close()

        val_file = self.state_dir / 'valuations.jsonl'
        self.assertFalse(val_file.exists())

        value, error = ev._load_lines([val_file], lambda rows: rows)
        self.assertIsNone(error)
        self.assertEqual(len(value), 2)
        self.assertEqual([r['id'] for r in value], ['v-1', 'v-2'])

    def test_load_lines_overlays_flat_file_with_desk_sqlite_deduplicated(self):
        row1 = {'id': 'v-1', 'sleeve': 'etf-sma-trend', 'fill_nav': 1.05}
        row2 = {'id': 'v-2', 'sleeve': 'etf-sma-trend', 'fill_nav': 1.06}
        row3 = {'id': 'v-3', 'sleeve': 'etf-sma-trend', 'fill_nav': 1.07}

        con = sqlite3.connect(self.db_path)
        con.execute(
            "INSERT INTO records (id, stream, at, body) VALUES (1, 'valuations', '2026-10-25T10:00:00Z', ?)",
            (json.dumps(row1),)
        )
        con.execute(
            "INSERT INTO records (id, stream, at, body) VALUES (2, 'valuations', '2026-10-25T11:00:00Z', ?)",
            (json.dumps(row2),)
        )
        con.commit()
        con.close()

        val_file = self.state_dir / 'valuations.jsonl'
        val_file.write_text(json.dumps(row2) + '\n' + json.dumps(row3) + '\n', encoding='utf-8')

        value, error = ev._load_lines([val_file], lambda rows: rows)
        self.assertIsNone(error)
        self.assertEqual(len(value), 3)
        self.assertEqual([r['id'] for r in value], ['v-1', 'v-2', 'v-3'])

    def test_load_lines_cache_invalidation_when_desk_sqlite_updated(self):
        row1 = {'id': 'v-1', 'sleeve': 'etf-sma-trend'}
        con = sqlite3.connect(self.db_path)
        con.execute("INSERT INTO records (id, stream, at, body) VALUES (1, 'valuations', '2026-10-25T10:00:00Z', ?)", (json.dumps(row1),))
        con.commit()
        con.close()

        val_file = self.state_dir / 'valuations.jsonl'
        val1, err1 = ev._load_lines(val_file)
        self.assertIsNone(err1)
        self.assertEqual(len(val1), 1)

        row2 = {'id': 'v-2', 'sleeve': 'etf-sma-trend'}
        con = sqlite3.connect(self.db_path)
        con.execute("INSERT INTO records (id, stream, at, body) VALUES (2, 'valuations', '2026-10-25T11:00:00Z', ?)", (json.dumps(row2),))
        con.commit()
        con.close()

        # Touch desk.sqlite to update mtime
        new_mtime = self.db_path.stat().st_mtime_ns + 1_000_000_000
        import os
        os.utime(self.db_path, ns=(new_mtime, new_mtime))

        val2, err2 = ev._load_lines(val_file)
        self.assertIsNone(err2)
        self.assertEqual(len(val2), 2)
        self.assertEqual([r['id'] for r in val2], ['v-1', 'v-2'])

    def test_valuations_from_desk_sqlite_alone(self):
        row = {'id': 'v-100', 'at': '2026-10-25T12:00:00Z', 'sleeve': 'etf-sma-trend', 'session': 'close',
               'status': 'ok', 'reason': None, 'fill_nav': 1.10, 'model_nav': 1.10, 'divergence': 0.0, 'fees': 0.0}
        con = sqlite3.connect(self.db_path)
        con.execute("INSERT INTO records (id, stream, at, body) VALUES (1, 'valuations', '2026-10-25T12:00:00Z', ?)", (json.dumps(row),))
        con.commit()
        con.close()

        val, src = ev.valuations(self.state_dir)
        self.assertEqual(src['status'], 'ok')
        self.assertIn('etf-sma-trend', val)
        self.assertEqual(val['etf-sma-trend'][0]['id'], 'v-100')


if __name__ == '__main__':
    unittest.main()
