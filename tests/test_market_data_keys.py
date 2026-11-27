"""Staging's market-data-only Alpaca key (user decision 2026-09-26, docs/operations/ops.md Staging).

``lab.trading.safety.market_data_keys()`` prefers ``ALPACA_DATA_KEY``/``SECRET`` over the strategy keys for market-data reads
only; ``lab.trading.safety.staging_boot_check()`` refuses a staging boot with strategy keys or a non-empty data account and
drops the data key when its check fails. No test here touches the network: ``urlopen`` raises if called.
All key values are test fixtures, never real keys.
"""
import contextlib
import io
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from lab import venues
from lab.trading import live, safety
from lab.scanners import engine as scanners
from lab.data import loaders as data
from lab.desk import intel
from lab.venues.alpaca import AlpacaVenue

ROOT = Path(__file__).resolve().parents[1]
NO_KEYS = {'ALPACA_DATA_KEY': '', 'ALPACA_DATA_SECRET': '', 'ALPACA_STRATEGY_KEY': '', 'ALPACA_STRATEGY_SECRET': '',
           'STAGING': ''}
DATA = {'ALPACA_DATA_KEY': 'PKTESTDATA', 'ALPACA_DATA_SECRET': 'data-secret'}  # test values
STRATEGY = {'ALPACA_STRATEGY_KEY': 'PKTESTSTRAT', 'ALPACA_STRATEGY_SECRET': 'strat-secret'}  # test values


def refuse_network(*a, **k):
    raise AssertionError('a test request left the process')


class Env(unittest.TestCase):
    def setUp(self):
        self.patches = [patch.dict(os.environ, NO_KEYS), patch('urllib.request.urlopen', side_effect=refuse_network)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()


class Precedence(Env):
    def test_data_keys_win_when_both_are_set(self):
        with patch.dict(os.environ, {**DATA, **STRATEGY}):
            self.assertEqual(safety.market_data_keys(), ('PKTESTDATA', 'data-secret'))

    def test_strategy_keys_are_the_fallback_so_production_is_unchanged(self):
        with patch.dict(os.environ, STRATEGY):
            self.assertEqual(safety.market_data_keys(), ('PKTESTSTRAT', 'strat-secret'))

    def test_a_half_set_data_pair_is_ignored(self):
        with patch.dict(os.environ, {**STRATEGY, 'ALPACA_DATA_KEY': 'PKTESTDATA'}):
            self.assertEqual(safety.market_data_keys(), ('PKTESTSTRAT', 'strat-secret'))
        with patch.dict(os.environ, {'ALPACA_DATA_SECRET': 'data-secret'}):
            self.assertIsNone(safety.market_data_keys())

    def test_none_without_keys(self):
        self.assertIsNone(safety.market_data_keys())
        self.assertIsNone(safety.market_data_headers())

    def test_every_market_data_site_reads_the_data_key(self):
        want = {'APCA-API-KEY-ID': 'PKTESTDATA', 'APCA-API-SECRET-KEY': 'data-secret'}
        with patch.dict(os.environ, {**DATA, **STRATEGY}):
            self.assertEqual(intel._alpaca_headers(), want)
            self.assertEqual(scanners._alpaca_headers(), want)
            seen = {}

            def fake_urlopen(req, timeout=None):
                seen.update(req.headers)
                raise OSError('stop here')
            with patch('urllib.request.urlopen', side_effect=fake_urlopen), self.assertRaises(OSError):
                data._alpaca('SPY')
            self.assertEqual((seen['Apca-api-key-id'], seen['Apca-api-secret-key']), ('PKTESTDATA', 'data-secret'))

    def test_without_any_keys_the_sites_report_not_configured(self):
        self.assertIsNone(intel._alpaca_headers())
        self.assertIsNone(scanners._alpaca_headers())
        with self.assertRaisesRegex(RuntimeError, 'no Alpaca credentials'):
            data._alpaca('SPY')


class OrderAndAccountPathsNeverSeeTheDataKey(Env):
    # Files that may name the data variables or call the market-data helper, and nothing else. An order or account
    # client (lab/trading/live.py, lab/venues/*, lab/kalshi_*, lab/trading/perps.py, terminal/marketdata.py's account reads, ...) is
    # not on this list, so the data key cannot reach one without this test failing.
    ALLOWED = {'lab/trading/safety.py', 'lab/desk/intel.py', 'lab/data/loaders.py', 'lab/scanners/engine.py',
               'lab/desk/risk.py',  # GET only: Alpaca daily bars for the book's risk (critique round 3, rank 8; tests/desk/test_risk.py)
               'lab/accounting/forward_benchmark.py',  # GET only, through risk._pages/_get: SPY split-only daily bars for the forward benchmark reference (#775; tests/accounting/test_forward_benchmark.py)
               'lab/data/options_chain.py',  # GET only: option chain snapshots, contracts and stock snapshots (tests/data/test_options_chain.py)
               'terminal/marketdata.py'}  # its bars/quotes only; equity() is checked below
    ORDER_PATHS = ('lab/trading/live.py', 'lab/venues', 'lab/predmarkets/kalshi_trader.py', 'lab/predmarkets/kalshi_account.py', 'lab/trading/perps.py',
                   'lab/predmarkets/kalshi_perps.py', 'lab/trading/probe.py', 'lab/marketdata')
    MARKET_DATA = re.compile(r'ALPACA_DATA_(KEY|SECRET)|market_data_(keys|headers)|DATA_KEYS|_market_data_headers')

    def test_only_market_data_sites_name_the_data_key_or_its_helper(self):
        pattern = self.MARKET_DATA
        hits = set()
        for folder in ('lab', 'terminal'):
            for path in (ROOT / folder).rglob('*.py'):
                rel = path.relative_to(ROOT).as_posix()
                if '/test' in rel or rel.startswith('lab/research/studies/'):
                    continue
                if pattern.search(path.read_text()):
                    hits.add(rel)
        self.assertLessEqual(hits, self.ALLOWED)
        self.assertEqual(hits, self.ALLOWED)  # every routed site still goes through the helper
        self.assertFalse([h for h in hits if h.startswith(self.ORDER_PATHS)])

    def test_terminal_equity_reads_only_the_account_helper(self):
        import ast
        source = (ROOT / 'terminal' / 'marketdata.py').read_text()
        funcs = {n.name: ast.get_source_segment(source, n) for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        for name in ('equity', '_account_headers'):
            self.assertNotRegex(funcs[name], self.MARKET_DATA, name)
        self.assertIn('_account_headers()', funcs['equity'])
        self.assertNotIn('sparks', funcs)  # /api/sparks was retired (#538 B3)
        for name in ('bars', 'quotes'):
            self.assertIn('_market_data_headers()', funcs[name], name)
            self.assertNotIn('_account_headers', funcs[name], name)

    def test_order_clients_ignore_the_data_key(self):
        with patch.dict(os.environ, DATA):
            client = live.Alpaca()
            self.assertEqual((client.key, client.secret, client.configured), ('', '', False))
            self.assertFalse(AlpacaVenue().configured)
            self.assertEqual(venues.CREDENTIALS['alpaca'][1], ('ALPACA_STRATEGY_KEY', 'ALPACA_STRATEGY_SECRET'))

    def test_staging_still_blocks_alpaca_writes_with_a_data_key(self):
        with patch.dict(os.environ, {**DATA, 'STAGING': '1'}):
            with self.assertRaises(safety.StagingBlocked):
                live.Alpaca('PKTESTDATA', 'data-secret')._call(live.PAPER + '/v2/orders', 'POST', {'symbol': 'SPY'})



class ProductionDataAccount(Env):
    """#2987 step 1: production reads the dedicated, empty data account's pair. What changes is which free-plan paper
    account answers a market-data read, never a price: every such read names its feed, and the trader's own order-path
    snapshots stay on the strategy pair."""
    TFVARS = (ROOT / 'terraform' / 'production.tfvars').read_text()
    PROD_VM = (ROOT / 'terraform' / 'prod_vm.tf').read_text()

    def test_production_binds_the_data_pair_and_adopts_the_owner_made_secrets(self):
        listed = re.search(r'prod_secret_env\s*=\s*\[(.*?)\]', self.TFVARS, re.S).group(1)
        names = re.findall(r'"([A-Z0-9_]+)"', listed)
        self.assertIn('ALPACA_DATA_KEY', names)
        self.assertIn('ALPACA_DATA_SECRET', names)
        adopted = re.search(r'import \{\s*for_each\s*=\s*toset\(\[([^\]]*)\]\)\s*to\s*=\s*google_secret_manager_secret'
                            r'\.prod_env\[each\.value\]', self.PROD_VM)
        self.assertIsNotNone(adopted, 'the hand-made secrets must be imported, else the apply fails on 409')
        self.assertEqual(set(re.findall(r'"([A-Z_]+)"', adopted.group(1))), set(safety.DATA_KEYS))

    def test_trader_snapshots_keep_the_strategy_pair_and_the_iex_feed(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen.update(url=req.full_url, headers=dict(req.headers))
            raise OSError('stop here')
        with patch.dict(os.environ, {**DATA, **STRATEGY}), patch('urllib.request.urlopen', side_effect=fake_urlopen):
            with self.assertRaises(OSError):
                live.Alpaca().snapshots(['SPY'])
        self.assertEqual((seen['headers']['Apca-api-key-id'], seen['headers']['Apca-api-secret-key']),
                         ('PKTESTSTRAT', 'strat-secret'))
        self.assertIn('feed=iex', seen['url'])

    def test_the_signal_fallback_pins_sip_ending_sip_delay_back_on_the_data_pair(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen.update(url=req.full_url, key=req.headers['Apca-api-key-id'])
            raise OSError('stop here')
        with patch.dict(os.environ, {**DATA, **STRATEGY}), patch('urllib.request.urlopen', side_effect=fake_urlopen):
            with self.assertRaises(OSError):
                data._alpaca('SPY')
        self.assertEqual(seen['key'], 'PKTESTDATA')
        self.assertIn('feed=sip', seen['url'])
        self.assertIn('end=', seen['url'])  # the free plan's SIP_DELAY: the same answer on either paper account

    def test_every_stock_or_option_data_read_on_the_data_pair_names_its_feed(self):
        import ast
        read = re.compile(r'v2/stocks/(bars|snapshots|\{|\w+/trades)|v1beta1/options/snapshots')
        files = sorted(OrderAndAccountPathsNeverSeeTheDataKey.ALLOWED | {'lab/desk/regime.py', 'ops/jobs/desk_ideas.py'})
        bare = []
        for rel in files:
            source = (ROOT / rel).read_text()
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, ast.FunctionDef):
                    continue
                body = node.body[1:] if ast.get_docstring(node) else node.body
                code = '\n'.join(ast.get_source_segment(source, n) or '' for n in body)
                if read.search(code) and 'feed' not in code:
                    bare.append(f'{rel}:{node.lineno} {node.name}')
        self.assertEqual(bare, [], 'a read without a feed answers with the account plan\'s default feed')


class TerminalMarketData(Env):
    """terminal/marketdata.py: bars and quotes read the market-data keys; equity reads the strategy account only."""

    def setUp(self):
        super().setUp()
        import sys
        if str(ROOT / 'terminal') not in sys.path:
            sys.path.insert(0, str(ROOT / 'terminal'))
        import marketdata
        self.md = marketdata
        self.seen = []
        clear = patch.dict(marketdata._cache, clear=True)
        clear.start()
        self.addCleanup(clear.stop)

    def fake_fetch(self, url, headers=None, timeout=10):
        self.seen.append((url.split('?')[0], headers['APCA-API-KEY-ID']))
        if '/portfolio/history' in url:
            return {'timestamp': [], 'equity': [], 'base_value': 100000}
        if url.split('?')[0].endswith('/v2/account'):
            return {'last_equity': '100000', 'equity': '100000'}
        return {'bars': {}, 'snapshots': {}} if 'crypto' in url or 'bars' in url else {}

    def call_all(self):
        with patch.object(self.md, 'fetch_json', side_effect=self.fake_fetch):
            self.md.bars('SPY', '1Day', 50)
            self.md.quotes('SPY,BTC/USD')
            try:
                self.md.equity('1M')
            except self.md.MarketError as e:
                return e
        return None

    def test_staging_data_key_serves_charts_and_never_equity(self):
        with patch.dict(os.environ, DATA):
            error = self.call_all()
        self.assertEqual((error.status, error.code), (503, 'not_configured'))
        self.assertTrue(self.seen)
        self.assertEqual({key for _, key in self.seen}, {'PKTESTDATA'})
        self.assertFalse([url for url, _ in self.seen if 'paper-api' in url])  # no account read at all

    def test_production_strategy_keys_serve_all_three_as_before(self):
        with patch.dict(os.environ, STRATEGY):
            error = self.call_all()
        self.assertIsNone(error)
        self.assertEqual({key for _, key in self.seen}, {'PKTESTSTRAT'})
        self.assertIn(('https://paper-api.alpaca.markets/v2/account/portfolio/history', 'PKTESTSTRAT'), self.seen)
        self.assertTrue([url for url, _ in self.seen if url.startswith('https://data.alpaca.markets')])

    def test_both_sets_charts_use_the_data_key_equity_the_strategy_key(self):
        with patch.dict(os.environ, {**DATA, **STRATEGY}):
            self.assertIsNone(self.call_all())
        by_host = {('paper' if 'paper-api' in url else 'data'): key for url, key in self.seen}
        self.assertEqual(by_host, {'data': 'PKTESTDATA', 'paper': 'PKTESTSTRAT'})

    def test_no_keys_all_three_answer_not_configured(self):
        for call in (lambda: self.md.bars('SPY'), lambda: self.md.quotes('SPY'), lambda: self.md.equity('1D')):
            with self.assertRaises(self.md.MarketError) as e:
                call()
            self.assertEqual(e.exception.code, 'not_configured')


class StagingBootCheck(Env):
    def boot(self, get=None, **env):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {'STAGING': '1', **env}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                result = safety.staging_boot_check(get)
            except SystemExit as e:
                result = ('exit', e.code)
            keys = safety.market_data_keys()
        text = out.getvalue() + err.getvalue()
        for value in (*DATA.values(), *STRATEGY.values()):
            self.assertNotIn(value, text)  # log lines name variables, never values
        return result, keys, text

    @staticmethod
    def account(positions=(), orders=(), seen=None):
        def get(path, headers):
            if seen is not None:
                seen.append((path, headers['APCA-API-KEY-ID']))
            return list(positions) if path.startswith('/v2/positions') else list(orders)
        return get

    def test_off_outside_staging(self):
        with patch.dict(os.environ, {**STRATEGY, **DATA}):
            self.assertEqual(safety.staging_boot_check(get=refuse_network), 'off')

    def test_refuses_to_boot_with_a_strategy_key(self):
        for name in STRATEGY:
            result, _, text = self.boot(self.account(), **DATA, **{name: STRATEGY[name]})
            self.assertEqual(result, ('exit', 2), name)
            self.assertIn(f'{name} is set', text)

    def test_refuses_when_the_data_account_holds_a_position(self):
        result, _, text = self.boot(self.account(positions=[{'symbol': 'SPY', 'qty': '1'}]), **DATA)
        self.assertEqual(result, ('exit', 2))
        self.assertIn('1 position(s)', text)
        self.assertNotIn('SPY', text)

    def test_refuses_when_the_data_account_has_an_open_order(self):
        result, _, text = self.boot(self.account(orders=[{'id': 'o1', 'symbol': 'SPY'}]), **DATA)
        self.assertEqual(result, ('exit', 2))
        self.assertIn('an open order', text)

    def test_boots_with_an_empty_account_and_uses_the_data_key(self):
        seen = []
        result, keys, text = self.boot(self.account(seen=seen), **DATA)
        self.assertEqual(result, 'data_key_ok')
        self.assertEqual(keys, ('PKTESTDATA', 'data-secret'))
        self.assertEqual(seen, [('/v2/positions', 'PKTESTDATA'), ('/v2/orders?status=open&limit=1', 'PKTESTDATA')])
        self.assertIn('ALPACA_DATA_KEY checked', text)

    def test_the_real_check_is_two_gets_on_the_paper_api(self):
        seen = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            seen.append((req.get_method(), req.full_url))
            return Resp(b'[]')
        with patch('urllib.request.urlopen', side_effect=fake_urlopen):
            result, _, _ = self.boot(None, **DATA)
        self.assertEqual(result, 'data_key_ok')
        self.assertEqual(seen, [('GET', 'https://paper-api.alpaca.markets/v2/positions'),
                                ('GET', 'https://paper-api.alpaca.markets/v2/orders?status=open&limit=1')])

    def test_a_failed_check_boots_without_alpaca_data(self):
        def down(path, headers):
            raise OSError('network unreachable')
        for get in (down, lambda path, headers: {'message': 'forbidden'}):
            result, keys, text = self.boot(get, **DATA)
            self.assertEqual(result, 'no_alpaca_data')
            self.assertIsNone(keys)  # the data key is gone from this process
            self.assertIn('serving without Alpaca market data', text)
            with patch.dict(os.environ, {'STAGING': '1'}):  # and every market-data site then reports no keys
                self.assertIsNone(intel._alpaca_headers())

    def test_the_real_check_failing_on_the_network_boots_without_data(self):
        result, keys, _ = self.boot(None, **DATA)  # urlopen raises (refuse_network): the check fails closed
        self.assertEqual((result, keys), ('no_alpaca_data', None))

    def test_a_non_paper_or_half_set_data_key_is_dropped_unchecked(self):
        result, keys, text = self.boot(refuse_network, ALPACA_DATA_KEY='AKTESTLIVE', ALPACA_DATA_SECRET='x')
        self.assertEqual((result, keys), ('no_alpaca_data', None))
        self.assertIn('not an Alpaca paper key', text)
        result, keys, text = self.boot(refuse_network, ALPACA_DATA_KEY='PKTESTDATA')
        self.assertEqual((result, keys), ('no_alpaca_data', None))
        self.assertIn('ALPACA_DATA_SECRET is not set', text)

    def test_no_data_key_boots_without_a_check(self):
        result, keys, _ = self.boot(refuse_network)
        self.assertEqual((result, keys), ('no_data_key', None))


class ServiceStartup(Env):
    def test_main_runs_the_boot_check_first(self):
        import sys
        sys.path.insert(0, str(ROOT / 'terminal'))
        import service
        with patch.dict(os.environ, {'STAGING': '1', **STRATEGY}), contextlib.redirect_stderr(io.StringIO()), \
                patch.object(service, 'ThreadingHTTPServer', side_effect=AssertionError('served')):
            with self.assertRaises(SystemExit) as e:
                service.main()
        self.assertEqual(e.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
