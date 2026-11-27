"""QA for the venue adapter layer (lab/venues): the safety paths tests/test_venues.py leaves open.

Every adapter refuses order methods on a live env before touching its client; the registry never hands a live
ccxt instance keys (checked without ccxt installed); production import paths never load ccxt or lab.venues;
Alpaca's duplicate-client-id path adopts instead of re-sending; ccxt order lookup, market cache and spot
positions on their less common branches; the read-only CLI. No network."""
import io
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from lab import venues
from lab.trading import live
from lab.predmarkets import kalshi_perps
from lab.venues import LiveTradingRefused, Order, OrderRequest, ccxt_venue, place_idempotent
from lab.venues.alpaca import AlpacaVenue
from lab.venues.ccxt_venue import CcxtVenue
from lab.venues.kalshi import KalshiPerpsVenue, KalshiVenue
from tests.test_venues import DuplicateOrderId, FakeExchange, fixture, kalshi_client

ROOT = Path(__file__).resolve().parents[1]
REQ = OrderRequest('BTC/USDT:USDT', 'buy', client_id='labqa1', qty=0.01, type='limit', limit_price=80000.0, post_only=True)


class Recorder:
    """Any attribute is a callable that records its call and fails the test if it is reached."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*a, **k):
            self.calls.append(name)
            raise AssertionError(f'client.{name} reached on a live venue')
        return call


class LiveIsRefusedEverywhere(unittest.TestCase):
    """Order methods check ``env`` before anything else, on every adapter, even if an instance were flipped to live."""

    def adapters(self):
        rec = fixture('ccxt_public.json')
        api, kal, perps, ex = Recorder(), Recorder(), Recorder(), FakeExchange(rec['bybit'])
        out = [(AlpacaVenue(api=api), api), (KalshiVenue(client=kal, public=lambda p: {}), kal),
               (KalshiPerpsVenue(perps=perps), perps), (CcxtVenue('bybit', exchange=ex, cache_dir=Path(tempfile.mkdtemp())), ex)]
        for v, _ in out:
            v.env = 'live'
        return out

    def test_place_and_cancel_refuse_live_before_any_client_call(self):
        for v, client in self.adapters():
            with self.subTest(venue=v.id):
                with self.assertRaises(LiveTradingRefused):
                    v.place(REQ)
                with self.assertRaises(LiveTradingRefused):
                    v.cancel('o1', REQ.symbol)
                if isinstance(client, FakeExchange):
                    self.assertEqual((client.created, client.cancelled, client.loads), ([], [], 0))
                else:
                    self.assertEqual(client.calls, [])

    def test_the_registry_cannot_build_a_live_trading_instance(self):
        with self.assertRaises(ValueError):
            venues.get('kalshi-perps', env='live')
        with self.assertRaises(ValueError):
            venues.get('alpaca', env='live')
        with self.assertRaises(ValueError):
            venues.get('bybit', env='mainnet')

    def test_live_kalshi_uses_the_read_only_production_client(self):
        k = venues.get('kalshi', env='live')
        self.assertEqual((k.env, k.k.env), ('live', 'prod'))
        with self.assertRaises(PermissionError):  # second lock: the client itself refuses writes on prod
            k.k._send('POST', '/portfolio/events/orders', {})

    def test_every_order_needs_a_client_id(self):
        for cid in ('', None):
            with self.assertRaises(ValueError):
                OrderRequest('SPY', 'buy', client_id=cid, qty=1)


class RegistryKeys(unittest.TestCase):
    """Runs without ccxt: the exchange is injected through ``get``'s kwargs."""
    ENV = {'OKX_DEMO_KEY': 'k', 'OKX_DEMO_SECRET': 's', 'OKX_DEMO_PASSPHRASE': 'p'}

    def test_live_ccxt_never_gets_keys_and_demo_does(self):
        rec = fixture('ccxt_public.json')
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, self.ENV):
            live_v = venues.get('okx', env='live', exchange=FakeExchange(rec['okx']), cache_dir=Path(d))
            demo_v = venues.get('okx', exchange=FakeExchange(rec['okx']), cache_dir=Path(d))
        self.assertEqual((live_v.env, live_v._keys, live_v.configured), ('live', {}, False))
        self.assertEqual((demo_v.env, demo_v._keys, demo_v.configured),
                         ('demo', {'apiKey': 'k', 'secret': 's', 'password': 'p'}, True))

    def test_live_ccxt_is_built_keyless_even_if_keys_are_passed(self):
        rec = fixture('ccxt_public.json')
        v = CcxtVenue('okx', env='live', keys=self.ENV, exchange=FakeExchange(rec['okx']))
        self.assertEqual(v._keys, {})


class ImportSafety(unittest.TestCase):
    """ccxt is pinned in requirements.txt for the OKX demo perps job but imported lazily: nothing production loads
    may import it (or lab.venues) at import time, only the perps job when it builds its OKX client."""

    def run_py(self, code: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True, timeout=120,
                              env={**os.environ, 'PYTHONPATH': f'{ROOT}{os.pathsep}{ROOT / "terminal"}'})

    def test_venues_import_and_non_ccxt_venues_work_without_ccxt(self):
        r = self.run_py("""
import sys
sys.modules['ccxt'] = None  # import ccxt -> ImportError, as in the production image
import lab.venues, lab.venues.alpaca, lab.venues.kalshi, lab.venues.ccxt_venue, lab.venues.__main__
from lab import venues
venues.get('alpaca'); venues.get('kalshi'); venues.get('kalshi-perps')
try:
    venues.get('okx')
except ImportError as e:
    assert 'pip install ccxt' in str(e), e
    print('OK')
""")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), 'OK')

    def test_production_import_paths_load_neither_ccxt_nor_venues(self):
        r = self.run_py("""
import sys
import service  # terminal/service.py, the image's CMD
from lab.trading import live, perps, probe
from lab.predmarkets import kalshi_perps, kalshi_trader
from lab.analyst import documents as analyst
from lab.accounting import ledger
from lab.scanners import engine as scanners
from lab.desk import brief, intel, regime
from lab.core import activity, sessions
service.hedge_view(None, None)  # the hedge view imports lab.trading.perps: still no ccxt
print(sorted(m for m in sys.modules if m == 'ccxt' or m.startswith(('ccxt.', 'lab.venues'))))
""")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), '[]')

    def test_requirements_pin_the_ccxt_the_adapter_was_verified_with(self):
        lines = [l.split('#')[0].strip() for l in (ROOT / 'requirements.txt').read_text().splitlines()]
        self.assertIn(f'ccxt=={ccxt_venue.CCXT_VERSION}', lines)


class AlpacaDuplicateId(unittest.TestCase):
    class Api:
        configured = True

        def __init__(self, reply: bytes, found: dict | None):
            self.reply, self.found, self.sent, self.looked = reply, found, [], []

        def order(self, body):
            self.sent.append(body)
            raise urllib.error.HTTPError('u', 422, 'unprocessable', {}, io.BytesIO(self.reply))

        def get(self, path):
            self.looked.append(path)
            if self.found is None:
                raise urllib.error.HTTPError('u', 404, 'not found', {}, io.BytesIO(b'{}'))
            return self.found

    FOUND = {'id': 'a1', 'client_order_id': 'lab-dup-1', 'symbol': 'SPY', 'side': 'buy', 'qty': '5', 'filled_qty': '5',
             'filled_avg_price': '668.1', 'status': 'filled', 'type': 'market'}

    def test_a_duplicate_client_id_adopts_the_existing_order(self):
        api = self.Api(b'{"code":40010001,"message":"client_order_id must be unique"}', self.FOUND)
        o = AlpacaVenue(api=api).place(OrderRequest('SPY', 'buy', client_id='lab-dup-1', qty=5, tif='day'))
        self.assertEqual((o.id, o.status, o.recovered, len(api.sent)), ('a1', 'filled', True, 1))
        self.assertIn('client_order_id=lab-dup-1', api.looked[0])

    def test_a_duplicate_with_nothing_found_is_raised_not_resent(self):
        api = self.Api(b'{"message":"client_order_id must be unique"}', None)
        with self.assertRaises(urllib.error.HTTPError):
            AlpacaVenue(api=api).place(OrderRequest('SPY', 'buy', client_id='lab-dup-2', qty=5, tif='day'))
        self.assertEqual(len(api.sent), 1)

    def test_other_422s_are_rejections_without_lookup(self):
        api = self.Api(b'{"message":"qty must be > 0"}', self.FOUND)
        with self.assertRaises(urllib.error.HTTPError):
            AlpacaVenue(api=api).place(OrderRequest('SPY', 'buy', client_id='lab-dup-3', qty=5, tif='day'))
        self.assertEqual((len(api.sent), api.looked), (1, []))


class IdempotencyEdges(unittest.TestCase):
    def test_a_duplicate_whose_lookup_fails_is_raised_and_not_resent(self):
        sent = []

        def send():
            sent.append(1)
            raise DuplicateOrderId('duplicate clientOrderId')

        def lookup():
            raise TimeoutError('lookup timed out')
        with self.assertRaises(DuplicateOrderId) as err:
            place_idempotent(send, lookup, lambda e: False, lambda e: isinstance(e, DuplicateOrderId))
        self.assertEqual(len(sent), 1)
        # #3513 (B904): the send's own error is raised, chained to the failed lookup as its cause (develop: no cause)
        self.assertIsInstance(err.exception.__cause__, TimeoutError)

    def test_attempts_bound_the_resends(self):
        sent = []

        def send():
            sent.append(1)
            raise TimeoutError('t')
        with self.assertRaises(TimeoutError):
            place_idempotent(send, lambda: None, lambda e: True, lambda e: False, attempts=3)
        self.assertEqual(len(sent), 3)
        ok = place_idempotent(lambda: Order('o', 'c', 'S', 'buy', 'open'), lambda: None, lambda e: True, lambda e: False)
        self.assertEqual(ok.id, 'o')


class CcxtBranches(unittest.TestCase):
    def setUp(self):
        self.rec = fixture('ccxt_public.json')
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lookup_falls_back_to_closed_orders_when_the_combined_call_is_missing(self):
        class Ex(FakeExchange):
            def fetch_canceled_and_closed_orders(self, *a, **k):
                raise AssertionError('not supported on this exchange')
        ex = Ex(self.rec['binanceusdm'], has_closed_and_canceled=False)
        ex.closed_orders = [{'id': 'b7', 'clientOrderId': 'lab-bn-1', 'symbol': 'BTC/USDT:USDT', 'side': 'sell', 'type': 'limit',
                             'amount': 0.01, 'filled': 0.0, 'price': 83000.0, 'status': 'canceled'}]
        v = CcxtVenue('binanceusdm', exchange=ex, cache_dir=self.cache)
        o = v.order_by_client_id('lab-bn-1', 'BTC/USDT:USDT')
        self.assertEqual((o.id, o.status, o.limit_price, o.recovered), ('b7', 'canceled', 83000.0, True))
        self.assertIsNone(v.order_by_client_id('lab-bn-2', 'BTC/USDT:USDT'))

    def test_an_unreadable_market_cache_is_reloaded_and_rewritten(self):
        v = CcxtVenue('bybit', exchange=FakeExchange(self.rec['bybit']), cache_dir=self.cache)
        v.cache_file.parent.mkdir(parents=True, exist_ok=True)
        v.cache_file.write_text('{"BTC/USDT:USDT": ')  # truncated
        self.assertEqual(len(v.instruments()), 2)
        self.assertEqual(v.ex.loads, 1)
        v2 = CcxtVenue('bybit', exchange=FakeExchange(self.rec['bybit']), cache_dir=self.cache)
        self.assertEqual((len(v2.instruments()), v2.ex.loads, v2.ex.sets), (2, 0, 1))

    def test_spot_positions_are_non_quote_balances(self):
        ex = FakeExchange(self.rec['bybit'])
        ex.rec = {**ex.rec, 'markets': {**ex.rec['markets'], 'BTC/USDT': {**ex.rec['markets']['BTC/USDT:USDT'], 'symbol': 'BTC/USDT'}}}
        ex.balance = {'total': {'USDT': 9000.0}}
        ex.tickers = {'BTC/USDT': {'last': 83800.0}}  # valued since the >= $10 position rule
        v = CcxtVenue('bybit', kind='spot', exchange=ex, cache_dir=self.cache, baseline_dir=self.cache / 'venues')
        v.register_baseline()  # seeded since #3009: positions are the balances beyond the baseline
        ex.balance = {'total': {'USDT': 9000.0, 'BTC': 0.5, 'ETH': 0.0}}
        self.assertEqual([(p.symbol, p.qty, p.kind) for p in v.positions()], [('BTC/USDT', 0.5, 'spot')])
        self.assertEqual(v.funding_history('BTC/USDT'), [])
        self.assertEqual(v.fee_model().taker_bps, 10.0)
        self.assertEqual(v.cache_file.name, 'bybit-demo-spot.json')

    def test_notional_orders_and_bad_client_ids_are_refused_before_sending(self):
        ex = FakeExchange(self.rec['bybit'])  # binanceusdm is public data only since the risk review
        v = CcxtVenue('bybit', exchange=ex, cache_dir=self.cache)
        with self.assertRaises(ValueError):
            v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-1', notional=100.0))
        with self.assertRaises(ValueError):
            v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='x' * 37, qty=0.01))
        with self.assertRaises(ValueError):
            v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab 1', qty=0.01))
        self.assertEqual(ex.created, [])


class KalshiShapeGuards(unittest.TestCase):
    def test_unsupported_shapes_are_refused_before_the_client(self):
        kal, perps = Recorder(), Recorder()
        k = KalshiVenue(client=kal, public=lambda p: {'market': {'exchange_index': 0}})
        with self.assertRaises(ValueError):
            k.place(OrderRequest('KX-1', 'buy', client_id='c', qty=1, type='limit', limit_price=0.4, tif='day'))
        with self.assertRaises(ValueError):
            k.cancel('o1')  # needs the ticker for its shard
        with self.assertRaises(ValueError):
            k.order_by_client_id('c')
        p = KalshiPerpsVenue(perps=perps)
        with self.assertRaises(ValueError):  # neither maker (post_only) nor taker (ioc)
            p.place(OrderRequest('KXBTCPERP1', 'buy', client_id='c', qty=1, type='limit', limit_price=80000.0))
        with self.assertRaises(ValueError):
            p.place(OrderRequest('KXBTCPERP1', 'buy', client_id='c', qty=1))
        self.assertEqual((kal.calls, perps.calls), ([], []))

    def test_perps_taker_order_is_ioc_and_the_default_hedge_id_is_kept(self):
        perps = kalshi_perps.Perps()
        sent = []
        perps.k = kalshi_client({}, base=kalshi_perps.DEMO_HOST)
        perps.k._call = lambda method, path, body=None, lookup=None: sent.append(body) or {'order_id': 'p2', 'fill_count': '20'}
        o = KalshiPerpsVenue(perps=perps).place(OrderRequest('KXBTCPERP1', 'sell', client_id='lab-v-2', qty=20, type='limit',
                                                             limit_price=83000.0, tif='ioc', reduce_only=True))
        self.assertEqual((sent[0]['time_in_force'], sent[0]['post_only'], sent[0]['side'], sent[0]['reduce_only']),
                         ('immediate_or_cancel', False, 'ask', True))
        self.assertEqual((o.status, o.filled_qty), ('filled', 20.0))
        perps.order('KXBTCPERP1', 'ask', 83000.0, 5, client_order_id=None)  # explicit None still means the hedge default
        self.assertRegex(sent[1]['client_order_id'], r'^lab-hedge-[0-9a-f]{16}$')


class CliReadOnly(unittest.TestCase):
    def test_list_names_every_venue_and_its_variables(self):
        from lab.venues import __main__ as cli
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli.main(['list']), 0)
        text = buf.getvalue()
        for vid, (env, names) in venues.CREDENTIALS.items():
            self.assertIn(vid, text)
            for n in names:
                self.assertIn(n, text)

    def test_check_live_reads_public_data_only(self):
        from lab.venues import __main__ as cli
        ex = FakeExchange(fixture('ccxt_public.json')['bybit'])
        with tempfile.TemporaryDirectory() as d, \
                patch.object(cli, 'get', lambda vid, env=None: CcxtVenue('bybit', env=env, exchange=ex, cache_dir=Path(d))), \
                patch.dict(os.environ, {'BYBIT_DEMO_KEY': 'k', 'BYBIT_DEMO_SECRET': 's'}):
            buf = io.StringIO()
            code = cli.check('bybit', env='live', out=buf)
        text = buf.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn('not used (live = public data only)', text)
        self.assertNotIn('equity', text)
        self.assertEqual((ex.created, ex.cancelled), ([], []))

    def test_check_without_keys_on_a_private_only_venue_stops_before_data(self):
        from lab.venues import __main__ as cli
        api = Recorder()
        with patch.object(cli, 'get', lambda vid, env=None: AlpacaVenue(api=api)), \
                patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': '', 'ALPACA_STRATEGY_SECRET': ''}):
            buf = io.StringIO()
            code = cli.check('alpaca', out=buf)
        self.assertEqual(code, 0)
        self.assertIn('skipped (this venue needs keys for it too)', buf.getvalue())
        self.assertEqual(api.calls, [])


if __name__ == '__main__':
    unittest.main()
