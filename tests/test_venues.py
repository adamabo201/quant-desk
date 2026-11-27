"""The venue adapter layer (lab/venues): the protocol and its guards, golden tests that the Alpaca and Kalshi
wrappers return the numbers the current code uses on the same responses, and the ccxt adapter on recorded
public responses (tests/fixtures/venues) with scripted private calls. No network."""
import copy
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

from lab import venues
from lab.trading import live
from lab.predmarkets import kalshi_account, kalshi_perps, kalshi_trader
from lab.accounting import ledger
from lab.venues import (LiveTradingRefused, Order, OrderRequest, Unsupported, Venue, ccxt_venue,
                        place_idempotent)
from lab.venues.alpaca import AlpacaVenue
from lab.venues.ccxt_venue import CcxtVenue
from lab.venues.kalshi import KalshiPerpsVenue, KalshiVenue

FIX = Path(__file__).parent / 'fixtures' / 'venues'


def fixture(name: str) -> dict:
    return json.loads((FIX / name).read_text())




# ------------------------------------------------------------------ fakes


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(responses: dict, seen: list):
    """urllib.request.urlopen serving ``responses`` by request path (exact, then without the query)."""
    def urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, 'full_url') else req
        path = '/' + url.split('://', 1)[1].split('/', 1)[1]
        seen.append((getattr(req, 'method', 'GET'), path))
        body = responses.get(path, responses.get(path.split('?')[0]))
        if body is None:
            raise urllib.error.HTTPError(url, 404, 'not found', {}, io.BytesIO(b'{"message":"not found"}'))
        return _Resp(json.dumps(body).encode())
    return urlopen


def kalshi_client(responses: dict, base: str | None = None):
    """A real ``Kalshi`` client whose signed requests are served from ``responses``."""
    with patch.dict(os.environ, {'KALSHI_DEMO_CREDENTIALS_JSON': ''}):
        k = kalshi_account.Kalshi('demo', base=base)

    def send(method, path, body=None, timeout=20):
        if method != 'GET':
            raise AssertionError(f'unexpected {method} {path}')
        hit = responses.get(path, responses.get(path.split('?')[0]))
        if hit is None:
            raise kalshi_account.KalshiError(f'kalshi demo GET {path} -> 404', 404)
        return copy.deepcopy(hit)
    k._send = send
    k._key = object()  # configured
    return k


# How each venue's ccxt client looks once pointed at its test environment (see ccxt_venue.on_test_host)
TEST_CLIENT = {'bybit': {'urls': {'api': {'public': 'https://api-demo.{hostname}', 'private': 'https://api-demo.{hostname}'}}},
               'okx': {'headers': {'x-simulated-trading': '1'}, 'urls': {'api': {'rest': 'https://{hostname}'}}},
               'binance': {'urls': {'api': {'public': 'https://testnet.binance.vision/api/v3',
                                            'private': 'https://testnet.binance.vision/api/v3'}}},
               'binanceusdm': {'urls': {'api': {'fapiPublic': 'https://testnet.binancefuture.com/fapi/v1'}}}}
MAINNET_CLIENT = {'bybit': {'urls': {'api': {'public': 'https://api.{hostname}', 'private': 'https://api.{hostname}'}}},
                  'okx': {'headers': {}, 'urls': {'api': {'rest': 'https://{hostname}'}}},
                  'binance': {'urls': {'api': {'public': 'https://api.binance.com/api/v3', 'private': 'https://api.binance.com/api/v3'}}}}
_CCXT_PUBLIC = None


def _venue_of(recorded: dict) -> str | None:
    global _CCXT_PUBLIC
    _CCXT_PUBLIC = _CCXT_PUBLIC or fixture('ccxt_public.json')
    return next((k for k, v in _CCXT_PUBLIC.items() if k != '_source' and v == recorded), None)


class FakeExchange:
    """A ccxt exchange: public methods replay recorded unified responses, private ones are scripted. It looks like
    a client pointed at the venue's test environment unless ``mainnet`` is set."""

    def __init__(self, recorded: dict, has_closed_and_canceled: bool = True, venue: str | None = None, mainnet: bool = False):
        self.rec = recorded
        self.markets = None
        self.options = {}
        venue = venue or _venue_of(recorded)
        look = copy.deepcopy((MAINNET_CLIENT if mainnet else TEST_CLIENT).get(venue, {}))
        self.urls, self.headers = look.get('urls', {}), look.get('headers', {})
        self.okx_balance = {'code': '0', 'data': [{'totalEq': '0'}]}
        self.okx_positions = {'code': '0', 'data': []}
        self.okx_config = {'code': '0', 'data': [{'acctLv': '2', 'posMode': 'net_mode'}]}
        self.tickers = {}
        self.has = {'fetchCanceledAndClosedOrders': has_closed_and_canceled}
        self.loads = self.sets = 0
        self.created, self.cancelled = [], []
        self.create_script = []   # exceptions to raise (or None to succeed), one per create_order call
        self.open_orders, self.closed_orders = [], []
        self.balance = {'total': {'USDT': 10000.0}}
        self.position_rows, self.trades = [], []

    def load_markets(self):
        self.loads += 1
        self.markets = copy.deepcopy(self.rec['markets'])
        return self.markets

    def set_markets(self, markets):
        self.sets += 1
        self.markets = {m['symbol']: m for m in markets}

    def amount_to_precision(self, symbol, amount):
        step = self.markets[symbol]['precision']['amount']
        return str(round(int(amount / step + 1e-9) * step, 10))

    def price_to_precision(self, symbol, price):
        step = self.markets[symbol]['precision']['price']
        return str(round(round(price / step) * step, 10))

    def create_order(self, symbol, type, side, amount, price=None, params=None):
        self.created.append({'symbol': symbol, 'type': type, 'side': side, 'amount': amount, 'price': price, 'params': dict(params or {})})
        step = self.create_script.pop(0) if self.create_script else None
        if isinstance(step, Exception):
            raise step
        o = {'id': f'x{len(self.created)}', 'clientOrderId': params.get('clientOrderId'), 'symbol': symbol, 'side': side,
             'type': type, 'amount': amount, 'price': price, 'filled': 0.0, 'average': None, 'status': 'open',
             'datetime': '2026-09-25T17:50:00.000Z'}
        if step == 'lost':  # accepted by the exchange, response lost on the way back
            self.open_orders.append(o)
            raise RequestTimeout('bybit POST https://api-demo.bybit.com/v5/order/create read timeout')
        return o

    def fetch_open_orders(self, symbol=None, since=None, limit=None):
        return [o for o in self.open_orders if symbol in (None, o['symbol'])]

    def fetch_closed_orders(self, symbol=None, since=None, limit=None):
        return [o for o in self.closed_orders if symbol in (None, o['symbol'])]

    fetch_canceled_and_closed_orders = fetch_closed_orders

    def cancel_order(self, order_id, symbol=None):
        self.cancelled.append((order_id, symbol))

    def fetch_balance(self):
        return self.balance

    def fetch_positions(self, symbols=None):
        return self.position_rows

    def fetch_my_trades(self, symbol=None, since=None, limit=None):
        return self.trades

    def fetch_ticker(self, symbol):
        return self.rec['fetch_ticker']

    ticker_calls: list = None

    def fetch_tickers(self, symbols=None):
        self.ticker_calls = (self.ticker_calls or []) + [list(symbols or [])]
        if symbols is not None and len(','.join(symbols)) > 2000:  # Binance: the ticker URL gets too long
            raise RuntimeError(f'binance GET /api/v3/ticker/24hr?symbols=[{len(symbols)} symbols] (URL too long)')
        return {s: self.tickers[s] for s in (symbols or self.tickers) if s in self.tickers}

    def private_get_account_balance(self, params=None):
        return self.okx_balance

    def private_get_account_positions(self, params=None):
        return self.okx_positions

    def private_get_account_config(self, params=None):
        return self.okx_config

    def fetch_balance_unavailable_in_okx_demo(self):
        raise AssertionError('okx demo refuses fetch_balance (50038)')

    def fetch_order_book(self, symbol, limit=None):
        return self.rec['fetch_order_book']

    def fetch_ohlcv(self, symbol, timeframe='1m', since=None, limit=None):
        return self.rec['fetch_ohlcv']

    def fetch_funding_rate_history(self, symbol=None, since=None, limit=None):
        return self.rec['fetch_funding_rate_history']


# Named like ccxt's classes: the adapter classifies ccxt errors by class name (no ccxt import needed).
class NetworkError(Exception):
    pass


class RequestTimeout(NetworkError):
    pass


class InvalidOrder(Exception):
    pass


class DuplicateOrderId(InvalidOrder):
    pass


class InsufficientFunds(Exception):
    pass


# ------------------------------------------------------------------ protocol and guards


class Protocol(unittest.TestCase):
    def test_order_request_needs_a_client_id_and_a_sane_shape(self):
        with self.assertRaises(ValueError):
            OrderRequest('SPY', 'buy', client_id='', qty=1)
        with self.assertRaises(ValueError):
            OrderRequest('SPY', 'long', client_id='a', qty=1)
        with self.assertRaises(ValueError):
            OrderRequest('SPY', 'buy', client_id='a', qty=1, notional=100)
        with self.assertRaises(ValueError):
            OrderRequest('SPY', 'buy', client_id='a', qty=1, type='limit')
        with self.assertRaises(ValueError):
            OrderRequest('SPY', 'buy', client_id='a', qty=-1)

    def test_every_adapter_satisfies_the_protocol(self):
        rec = fixture('ccxt_public.json')
        adapters = [AlpacaVenue(api=live.Alpaca('PK', 's')), KalshiVenue(client=kalshi_client({})),
                    KalshiPerpsVenue(perps=kalshi_perps.Perps()), CcxtVenue('bybit', exchange=FakeExchange(rec['bybit']))]
        for a in adapters:
            self.assertIsInstance(a, Venue, type(a).__name__)
            self.assertIn(a.env, venues.TEST_ENVS)

    def test_fee_models_carry_their_as_of_date(self):
        fm = venues.FeeModel('x', date(2026, 9, 25), 2.0, 5.5)
        self.assertAlmostEqual(fm.fee(80000, 0.5), 80000 * 0.5 * 5.5e-4)
        self.assertAlmostEqual(fm.fee(80000, 0.5, maker=True), 80000 * 0.5 * 2e-4)
        k = KalshiVenue(client=kalshi_client({})).fee_model()
        self.assertEqual(k.as_of, date(2026, 11, 13))
        self.assertEqual(k.fee(0.08, 40), kalshi_account.fee(0.08, 40))  # the formula the trader uses
        self.assertEqual(k.fee(0.5, 10, multiplier=0.5), kalshi_account.fee(0.5, 10, 0.5))

    def test_registry(self):
        with self.assertRaises(KeyError):
            venues.get('ftx')
        with self.assertRaises(ValueError):
            venues.get('alpaca', env='live')  # lab.trading.live.Alpaca knows only the paper endpoint
        with patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': 'PKTEST', 'ALPACA_STRATEGY_SECRET': 's'}):
            a = venues.get('alpaca')
        self.assertEqual((a.env, a.configured, a.api.key), ('paper', True, 'PKTEST'))
        with patch.dict(os.environ, {'BYBIT_DEMO_KEY': ''}, clear=False):
            self.assertIn('BYBIT_DEMO_KEY', venues.missing_credentials('bybit'))

    def test_order_methods_refuse_live(self):
        rec = fixture('ccxt_public.json')
        ex = FakeExchange(rec['bybit'])
        v = CcxtVenue('bybit', env='live', keys={'apiKey': 'k', 'secret': 's'}, exchange=ex, cache_dir=Path(tempfile.mkdtemp()))
        self.assertFalse(v.configured)  # a live instance never holds keys
        req = OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-t1', qty=0.001)
        with self.assertRaises(LiveTradingRefused):
            v.place(req)
        with self.assertRaises(LiveTradingRefused):
            v.cancel('x1', 'BTC/USDT:USDT')
        self.assertEqual((ex.created, ex.cancelled), ([], []))
        self.assertEqual(v.quote('BTC/USDT:USDT').last, rec['bybit']['fetch_ticker']['last'])  # reads still work
        k = KalshiVenue(env='live', client=kalshi_client({}))
        with self.assertRaises(LiveTradingRefused):
            k.place(OrderRequest('KXBTCD-X', 'buy', client_id='c', qty=1, type='limit', limit_price=0.5))
        with self.assertRaises(LiveTradingRefused):
            k.cancel('o1', 'KXBTCD-X')


class PlaceIdempotent(unittest.TestCase):
    def test_a_failing_lookup_raises_the_original_error_instead_of_resending(self):
        sent = []

        def send():
            sent.append(1)
            raise TimeoutError('read timed out')

        def lookup():
            raise ConnectionError('lookup failed')
        with self.assertRaises(TimeoutError):
            place_idempotent(send, lookup, lambda e: isinstance(e, TimeoutError), lambda e: False, resend=True)
        self.assertEqual(len(sent), 1)
        with self.assertRaises(venues.OrderStateUnknown) as caught:
            place_idempotent(send, lookup, lambda e: isinstance(e, TimeoutError), lambda e: False, resend=False, client_id='c9')
        self.assertEqual((len(sent), caught.exception.client_id), (2, 'c9'))

    def run_script(self, errors, found=None):
        sent, looked = [], []

        def send():
            sent.append(1)
            if errors:
                raise errors.pop(0)
            return Order('o1', 'c', 'S', 'buy', 'open')

        def lookup():
            looked.append(1)
            return found
        return send, lookup, sent, looked

    def test_a_lost_response_is_adopted_not_resent(self):
        send, lookup, sent, looked = self.run_script([TimeoutError('read timed out')], found=Order('o9', 'c', 'S', 'buy', 'open', recovered=True))
        o = place_idempotent(send, lookup, lambda e: isinstance(e, TimeoutError), lambda e: False)
        self.assertEqual((o.id, o.recovered, len(sent), len(looked)), ('o9', True, 1, 1))

    def test_resent_once_only_when_the_order_is_not_there(self):
        send, lookup, sent, looked = self.run_script([TimeoutError('t')])
        o = place_idempotent(send, lookup, lambda e: isinstance(e, TimeoutError), lambda e: False, resend=True)
        self.assertEqual((o.id, len(sent), len(looked)), ('o1', 2, 1))  # only venues that reject reused ids forever
        send, lookup, sent, looked = self.run_script([TimeoutError('t'), TimeoutError('t')])
        with self.assertRaises(TimeoutError):
            place_idempotent(send, lookup, lambda e: isinstance(e, TimeoutError), lambda e: False)
        self.assertEqual(len(sent), 2)

    def test_a_rejection_is_not_retried(self):
        send, lookup, sent, looked = self.run_script([ValueError('insufficient funds')])
        with self.assertRaises(ValueError):
            place_idempotent(send, lookup, lambda e: isinstance(e, TimeoutError), lambda e: False)
        self.assertEqual((len(sent), len(looked)), (1, 0))


# ------------------------------------------------------------------ Alpaca golden


class AlpacaGolden(unittest.TestCase):
    def setUp(self):
        self.responses = fixture('alpaca.json')['responses']
        self.seen = []
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch('urllib.request.urlopen', fake_urlopen(self.responses, self.seen)),
                        patch.object(live, 'STATE_DIR', Path(self.tmp.name)),
                        patch.object(live, 'passing', return_value=[])]
        for p in self.patches:
            p.start()
        self.v = AlpacaVenue(api=live.Alpaca('PKTEST', 'secret'))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_account_and_positions_match_what_live_reports(self):
        with patch.object(live, 'Alpaca', return_value=live.Alpaca('PKTEST', 'secret')):
            status = live.status()
        self.assertNotIn('error', status)
        self.assertEqual(self.v.equity(), status['account']['equity'])
        self.assertEqual(self.v.equity(), float(live.Alpaca('PKTEST', 's').get('/v2/account')['equity']))  # _plan_crypto's number
        mine = {p.raw['symbol']: p for p in self.v.positions()}
        self.assertEqual(len(mine), len(status['positions']))
        for row in status['positions']:
            p = mine[row['symbol']]
            self.assertEqual(p.qty, row['qty'])
            self.assertEqual((p.avg_price, p.market_value, p.unrealized_pnl),
                             (row['avg_entry_price'], row['market_value'], row['unrealized_pl']))
        self.assertEqual(mine['TLT'].qty, -20.0)
        self.assertEqual(mine['BTCUSD'].symbol, 'BTC/USD')  # the symbol live orders and data use
        self.assertEqual({p.symbol: p.qty for p in self.v.positions() if p.raw['asset_class'] == 'crypto'},
                         {live._crypto_symbol(s): q for s, q in {'BTCUSD': 0.344912803}.items()})

    def test_quotes_match_the_prices_live_trades_on(self):
        snaps = live.Alpaca('PKTEST', 's').snapshots(['SPY'])
        q = self.v.quote('SPY')
        self.assertEqual(q.last, snaps['SPY']['latestTrade']['p'])  # refresh_ai_sleeve's price
        self.assertEqual((q.bid, q.ask), (668.38, 668.42))
        trades = live.Alpaca('PKTEST', 's')._call(f'{live.DATA_API}/v1beta3/crypto/us/latest/trades?symbols=BTC/USD')['trades']
        self.assertEqual(self.v.quote('BTC/USD').last, trades['BTC/USD']['p'])  # check_intraday_stops' price
        b = self.v.book('BTC/USD')
        self.assertEqual((b.bids[0], b.asks[0]), ((83771.2, 0.4), (83812.9, 0.38)))  # best first
        self.assertEqual(self.v.book('SPY').bids, ((668.38, 3.0),))

    def test_fills_match_the_ledger(self):
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        con.executescript('''CREATE TABLE fills(id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, side TEXT, qty REAL, price REAL,
                             fee REAL, at TEXT, order_id TEXT, tag TEXT); CREATE TABLE order_tags(order_id TEXT PRIMARY KEY, tag TEXT);''')
        with patch.object(live, 'Alpaca', return_value=live.Alpaca('PKTEST', 's')), patch.object(ledger, '_probe_orders', return_value=set()):
            ledger.sync_alpaca(con)
        rows = {r['id']: r for r in con.execute('SELECT * FROM fills')}
        fills = self.v.fills()
        self.assertEqual(len(fills), len(rows))
        for f in fills:
            r = rows[f.id]
            self.assertEqual((f.symbol, f.side, f.price, ledger.utc_stamp(f.ts), f.order_id),  # the ledger stores its time form (v7)
                             (r['symbol'], r['side'], r['price'], r['at'], r['order_id']))
            if f.side == 'sell':  # buys of crypto are stored net of the in-kind fee by the ledger
                self.assertEqual(f.qty, r['qty'])

    def test_orders_are_found_by_client_id(self):
        o = self.v.order_by_client_id('lab-20260925-open-SPY')
        self.assertEqual((o.id, o.status, o.filled_qty, o.avg_price, o.recovered), ('b6f7c1e2-0000-4000-8000-000000000001', 'filled', 10.0, 667.91, True))
        self.assertIsNone(self.v.order_by_client_id('lab-never-sent'))

    def test_place_adopts_an_order_whose_response_was_lost(self):
        class Api:
            configured = True

            def __init__(self):
                self.sent = []

            def order(self, body):
                self.sent.append(body)
                raise urllib.error.URLError(TimeoutError('timed out'))

            def get(self, path):
                return live.Alpaca('PKTEST', 's').get(path)
        api = Api()
        v = AlpacaVenue(api=api)
        o = v.place(OrderRequest('SPY', 'buy', client_id='lab-20260925-open-SPY', qty=10, tif='day'))
        self.assertTrue(o.recovered)
        self.assertEqual(len(api.sent), 1)
        self.assertEqual(api.sent[0], {'symbol': 'SPY', 'side': 'buy', 'type': 'market', 'time_in_force': 'day',
                                       'client_order_id': 'lab-20260925-open-SPY', 'qty': '10'})  # live._plan's body

    def test_a_rejected_order_is_not_resent(self):
        class Api:
            configured = True
            sent = 0

            def order(self, body):
                Api.sent += 1
                raise urllib.error.HTTPError('u', 403, 'forbidden', {}, io.BytesIO(b'{"message":"insufficient buying power"}'))
        with self.assertRaises(urllib.error.HTTPError):
            AlpacaVenue(api=Api()).place(OrderRequest('BTC/USD', 'buy', client_id='c1', notional=50.0))
        self.assertEqual(Api.sent, 1)

    def test_instruments_and_fees(self):
        insts = self.v.instruments(asset_class='crypto')
        btc = next(i for i in insts if i.symbol == 'BTC/USD')
        self.assertEqual((btc.base, btc.quote, btc.tick_size, btc.min_qty), ('BTC', 'USD', 1.0, 0.000013))
        fm = self.v.fee_model('BTC/USD')
        self.assertEqual((fm.taker_bps, fm.as_of), (25.0, date(2026, 11, 13)))
        self.assertAlmostEqual(fm.fee(83790.0, 0.012), 83790.0 * 0.012 * ledger.CRYPTO_FEE)  # the ledger's crypto fee
        self.assertEqual(self.v.fee_model('SPY').taker_bps, 0.0)
        self.assertEqual(self.v.funding_history('BTC/USD'), [])


# ------------------------------------------------------------------ Kalshi golden


class KalshiGolden(unittest.TestCase):
    def setUp(self):
        self.responses = fixture('kalshi_account.json')['responses']
        pub = fixture('kalshi_public.json')
        self.market = pub['market']['market']
        self.public_responses = {f"/markets/{self.market['ticker']}": pub['market'],
                                 f"/markets/{self.market['ticker']}/orderbook": pub['orderbook']}
        self.public = lambda path: copy.deepcopy(self.public_responses[path.split('?')[0]])
        self.k = kalshi_client(self.responses)
        self.v = KalshiVenue(client=self.k, public=self.public)

    def test_equity_is_what_the_demo_trader_sizes_on(self):
        bal = self.k.balance()
        self.assertAlmostEqual(self.v.equity(), bal['total_usd'] + bal['portfolio_value_usd'])
        self.assertAlmostEqual(self.v.equity(), 812.34 + 153.20)

    def test_positions_match_the_account_view(self):
        con = sqlite3.connect(':memory:')
        view = kalshi_trader.account_view(con, self.k, lambda path: {'market': {'ticker': path.split('/')[-1], 'status': 'active'}})
        mine = {p.symbol: p for p in self.v.positions()}
        self.assertEqual(set(mine), {p['ticker'] for p in view['positions']})  # flat positions dropped by both
        for row in view['positions']:
            p = mine[row['ticker']]
            self.assertEqual(abs(p.qty), row['contracts'])
            self.assertEqual('YES' if p.qty > 0 else 'NO', row['side'])
            self.assertAlmostEqual(p.avg_price, row['avg_price'])

    def test_fills_match_the_ledger(self):
        with tempfile.TemporaryDirectory() as d, patch.object(ledger, 'DB', Path(d) / 'ledger.sqlite'), \
                patch.object(kalshi_account, 'Kalshi', return_value=self.k):
            con = ledger._db()
            ledger.sync_kalshi(con)
            rows = {r['id']: dict(r) for r in con.execute("SELECT * FROM fills WHERE venue='kalshi'")}
            con.close()
        fills = self.v.fills()
        self.assertEqual({f.id for f in fills}, set(rows))
        for f in fills:
            r = rows[f.id]
            self.assertEqual((f.symbol, f.side, f.qty, f.price, f.fee, ledger.utc_stamp(f.ts), f.order_id),  # stored form (v7)
                             (r['symbol'], r['side'], r['qty'], r['price'], r['fee'], r['at'], r['order_id']))
        self.assertEqual([f.side for f in fills], ['buy', 'sell'])  # a NO buy is a YES sell

    def test_quote_book_and_instruments_from_the_recorded_market(self):
        t = self.market['ticker']
        q = self.v.quote(t)
        self.assertEqual((q.bid, q.ask), (float(self.market['yes_bid_dollars']), float(self.market['yes_ask_dollars'])))
        b = self.v.book(t)
        book = self.public_responses[f'/markets/{t}/orderbook']['orderbook_fp']
        from lab.predmarkets import paper_book
        self.assertEqual(list(b.asks), paper_book.asks(book, 'yes'))  # what the trader takes
        self.assertEqual(list(b.bids), paper_book.bids(book, 'yes'))
        self.assertEqual(b.asks[0][0], 0.02)  # 1 - best NO bid 0.98
        self.public_responses['/markets'] = {'markets': [self.market], 'cursor': ''}
        insts = self.v.instruments(series='KXBTCD')
        self.assertEqual((insts[0].symbol, insts[0].kind, insts[0].tick_size), (t, 'binary', 0.01))
        with self.assertRaises(Unsupported):
            self.v.bars(t)

    def test_orders_go_through_the_client_unchanged(self):
        calls = []

        def order(ticker, side, price, count, exchange_index, tif='immediate_or_cancel', reduce_only=False, client_order_id=None):
            calls.append((ticker, side, price, count, exchange_index, tif, reduce_only, client_order_id))
            return {'order_id': 'o-7', 'fill_count': '3.00'}
        self.k.order = order
        t = self.market['ticker']
        o = self.v.place(OrderRequest(t, 'sell', client_id='lab-x', qty=5, type='limit', limit_price=0.02, tif='ioc'))
        self.assertEqual(calls, [(t, 'ask', 0.02, 5, 2, 'immediate_or_cancel', False, 'lab-x')])  # shard from the market
        self.assertEqual((o.id, o.client_id, o.filled_qty, o.status, o.side), ('o-7', 'lab-x', 3.0, 'canceled', 'sell'))
        with self.assertRaises(ValueError):
            self.v.place(OrderRequest(t, 'buy', client_id='lab-y', qty=5))  # market orders don't exist on Kalshi
        found = self.v.order_by_client_id('lab-sig-17', 'KXBTCD-26SEP2514-T84399.99')
        self.assertEqual((found.id, found.status, found.filled_qty, found.side, found.recovered), ('o-0001', 'filled', 40.0, 'buy', True))
        self.assertIsNone(self.v.order_by_client_id('lab-nope', 'KXBTCD-26SEP2514-T84399.99'))


class KalshiPerpsGolden(unittest.TestCase):
    def setUp(self):
        kalshi_perps._SIZES.clear()
        kalshi_perps._FUNDING.clear()
        self.perps = kalshi_perps.Perps()
        self.perps.k = kalshi_client(fixture('kalshi_account.json')['responses'], base=kalshi_perps.DEMO_HOST)
        self.v = KalshiPerpsVenue(perps=self.perps)

    def tearDown(self):
        kalshi_perps._SIZES.clear()
        kalshi_perps._FUNDING.clear()

    def test_equity_positions_and_funding_match_the_hedge_code(self):
        view = kalshi_perps.account_view(self.perps)
        self.assertEqual(self.v.equity(), view['equity'])
        self.assertEqual({p.symbol: p.qty for p in self.v.positions()}, self.perps.positions())  # subaccount 0 only
        entries = {p['ticker']: p['entry_price'] for p in view['positions']}
        for p in self.v.positions():
            self.assertEqual(p.avg_price, entries[p.symbol])
        rates = self.v.funding_history('KXBTCPERP1', limit=9)
        self.assertAlmostEqual(sum(r.rate for r in rates) / len(rates), kalshi_perps.demo_funding(self.perps, 'KXBTCPERP1'))
        self.assertEqual(rates[0].ts, '2026-09-25T16:00:00Z')

    def test_book_and_quote_use_the_touch_the_hedge_quotes_at(self):
        book = self.perps.book('KXBTCPERP1')
        q = self.v.quote('KXBTCPERP1')
        self.assertEqual(q.bid, max(float(p) for p, _ in book['bids']))  # rebalance's maker buy price
        self.assertEqual(q.ask, min(float(p) for p, _ in book['asks']))
        insts = {i.symbol: i for i in self.v.instruments()}
        self.assertEqual(insts['KXBTCPERP1'].contract_size, 0.0001)
        self.assertEqual(self.v.fee_model().taker_bps, 12.0)

    def test_place_passes_the_client_id_and_the_hedge_default_is_unchanged(self):
        sent = []

        def call(method, path, body=None, lookup=None):
            sent.append((method, path, body))
            return {'order_id': 'po-1', 'fill_count': '0'}
        self.perps.k._call = call
        o = self.v.place(OrderRequest('KXBTCPERP1', 'buy', client_id='lab-venue-1', qty=20, type='limit', limit_price=83790.1, post_only=True))
        self.assertEqual(sent[0][2]['client_order_id'], 'lab-venue-1')
        self.assertEqual((sent[0][2]['post_only'], sent[0][2]['time_in_force'], sent[0][2]['side']), (True, 'good_till_canceled', 'bid'))
        self.assertEqual((o.id, o.status), ('po-1', 'open'))
        self.perps.order('KXBTCPERP1', 'bid', 83790.1, 20)  # the hedge's own call: generated id as before
        self.assertTrue(sent[1][2]['client_order_id'].startswith('lab-hedge-'))
        with patch.object(self.perps.k, '_send', lambda m, p, body=None, timeout=20: fixture('kalshi_account.json')['responses']['/margin/orders?status=resting']):
            found = self.v.order_by_client_id('lab-hedge-0123456789abcdef')
        self.assertEqual((found.id, found.recovered, found.symbol), ('po-9', True, 'KXBTCPERP1'))
        with self.assertRaises(Unsupported):
            self.v.fills()


# ------------------------------------------------------------------ ccxt


class CcxtAdapter(unittest.TestCase):
    def setUp(self):
        self.rec = fixture('ccxt_public.json')
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.baselines = self.cache / 'venues-state'
        self.patch = patch.object(ccxt_venue, 'BASELINE_DIR', self.baselines)  # never the real data/venues
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def venue(self, name='bybit', ex=None, **kw):
        ex = ex or FakeExchange(self.rec[name])
        return CcxtVenue(name, exchange=ex, cache_dir=self.cache, keys={'apiKey': 'k', 'secret': 's', 'password': 'p'}, **kw), ex

    def test_market_metadata_is_cached_on_disk(self):
        v, ex = self.venue()
        self.assertEqual(len(v.instruments()), 2)
        self.assertEqual(ex.loads, 1)
        self.assertTrue((self.cache / 'bybit-demo-perp.json').exists())
        v2, ex2 = self.venue()  # a new process: reads the file, not the exchange
        self.assertEqual({i.symbol for i in v2.instruments()}, {'BTC/USDT:USDT', 'ETH/USDT:USDT'})
        self.assertEqual((ex2.loads, ex2.sets), (0, 1))
        old = time.time() - ccxt_venue.MARKETS_TTL - 60
        os.utime(self.cache / 'bybit-demo-perp.json', (old, old))
        v3, ex3 = self.venue()  # stale: reload
        v3.instruments()
        self.assertEqual(ex3.loads, 1)

    def test_instruments_from_recorded_markets(self):
        okx = {i.symbol: i for i in self.venue('okx')[0].instruments()}['BTC/USDT:USDT']
        self.assertEqual((okx.kind, okx.contract_size, okx.tick_size, okx.lot_size, okx.settle, okx.venue_symbol),
                         ('perp', 0.01, 0.01, 0.01, 'USDT', 'BTC-USDT-SWAP'))
        bybit = {i.symbol: i for i in self.venue('bybit')[0].instruments('perp')}['BTC/USDT:USDT']
        self.assertEqual((bybit.contract_size, bybit.tick_size, bybit.venue_symbol), (1.0, 0.1, 'BTCUSDT'))
        self.assertEqual(self.venue('bybit')[0].instruments('spot'), [])

    def test_market_data_from_recorded_responses(self):
        v, _ = self.venue()
        t = self.rec['bybit']['fetch_ticker']
        q = v.quote('BTC/USDT:USDT')
        self.assertEqual((q.bid, q.ask, q.last), (t['bid'], t['ask'], t['last']))
        b = v.book('BTC/USDT:USDT', 3)
        self.assertEqual(len(b.bids), 3)
        self.assertGreater(b.asks[0][0], b.bids[0][0])
        bars = v.bars('BTC/USDT:USDT', '1d', 3)
        self.assertEqual(bars[0].close, self.rec['bybit']['fetch_ohlcv'][0][4])
        self.assertEqual(bars[0].ts, '2026-09-23T00:00:00+00:00')
        f = v.funding_history('BTC/USDT:USDT', limit=3)
        self.assertEqual(f[0].rate, self.rec['bybit']['fetch_funding_rate_history'][0]['fundingRate'])

    def test_binance_testnet_quote_falls_back_to_the_book(self):
        v, _ = self.venue('binanceusdm')
        self.assertIsNone(self.rec['binanceusdm']['fetch_ticker']['bid'])  # the recorded 24h ticker has no touch
        q = v.quote('BTC/USDT:USDT')
        self.assertEqual((q.bid, q.ask), (self.rec['binanceusdm']['fetch_order_book']['bids'][0][0],
                                          self.rec['binanceusdm']['fetch_order_book']['asks'][0][0]))
        self.assertEqual(v.env, 'testnet')

    def test_fees_are_the_published_base_tier(self):
        for name, (maker, taker) in (('bybit', (2.0, 5.5)), ('okx', (2.0, 5.0)), ('binanceusdm', (2.0, 5.0)), ('binance', (10.0, 10.0))):
            fm = self.venue(name)[0].fee_model(next(iter(self.rec[name]['markets'])))
            self.assertEqual((fm.maker_bps, fm.taker_bps, fm.as_of), (maker, taker, date(2026, 11, 12)), name)
            self.assertTrue(fm.source)

    def test_place_sends_the_client_id_with_exchange_precision(self):
        v, ex = self.venue('okx')
        o = v.place(OrderRequest('BTC/USDT:USDT', 'sell', client_id='labokx1', qty=1.234, type='limit', limit_price=83793.004,
                                 tif='ioc', reduce_only=True))
        sent = ex.created[0]
        self.assertEqual((sent['amount'], sent['price']), (1.23, 83793.0))
        self.assertEqual(sent['params'], {'clientOrderId': 'labokx1', 'reduceOnly': True, 'timeInForce': 'IOC'})
        self.assertEqual((o.client_id, o.status, o.recovered), ('labokx1', 'open', False))

    def test_client_ids_the_exchange_would_reject_are_refused_before_sending(self):
        v, ex = self.venue('okx')
        with self.assertRaises(ValueError):
            v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-okx-1', qty=0.01))  # okx: letters and digits only
        self.assertEqual(ex.created, [])

    def test_a_lost_response_is_found_by_client_id_and_not_resent(self):
        v, ex = self.venue()
        ex.create_script = ['lost']
        o = v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-bybit-1', qty=0.01))
        self.assertEqual((len(ex.created), o.recovered, o.client_id, o.id), (1, True, 'lab-bybit-1', 'x1'))

    def test_never_resent_after_a_timeout_when_the_order_is_not_found(self):
        # Risk BLOCK 2026-09-25: a re-send after a timeout could fill twice (Binance/OKX forget closed client ids)
        for name in ('bybit', 'okx', 'binance'):
            v, ex = self.venue(name)
            symbol = next(iter(ex.rec['markets']))
            cid = v.client_id('lab-20260925-0010-BTC')
            ex.create_script = [RequestTimeout('timeout'), None]
            with self.assertRaises(venues.OrderStateUnknown) as caught:
                v.place(OrderRequest(symbol, 'buy', client_id=cid, qty=0.01))
            self.assertEqual((len(ex.created), caught.exception.client_id), (1, cid), name)
            self.assertIsInstance(caught.exception.cause, RequestTimeout)

    def test_a_failing_lookup_after_a_timeout_is_unknown_state_not_a_resend(self):
        v, ex = self.venue()
        ex.create_script = [RequestTimeout('timeout'), None]

        def down(*a, **k):
            raise RequestTimeout('lookup timed out too')
        ex.fetch_open_orders = down
        with self.assertRaises(venues.OrderStateUnknown):
            v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-bybit-2', qty=0.01))
        self.assertEqual(len(ex.created), 1)

    def test_params_cannot_override_the_client_id(self):
        for key in ('clientOrderId', 'orderLinkId', 'clOrdId', 'newClientOrderId', 'client_order_id'):
            with self.assertRaises(ValueError, msg=key):
                OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-a', qty=0.01, params={key: 'lab-b'})
        v, ex = self.venue()
        o = v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-a', qty=0.01, params={'positionIdx': 0}))
        self.assertEqual((ex.created[0]['params']['clientOrderId'], ex.created[0]['params']['positionIdx'], o.client_id),
                         ('lab-a', 0, 'lab-a'))

    def test_an_injected_client_on_a_mainnet_host_cannot_trade(self):
        for name in ('bybit', 'okx', 'binance'):
            ex = FakeExchange(self.rec[name], venue=name, mainnet=True)
            v = CcxtVenue(name, exchange=ex, cache_dir=self.cache, keys={'apiKey': 'k', 'secret': 's', 'password': 'p'})
            symbol = next(iter(self.rec[name]['markets']))
            with self.assertRaises(LiveTradingRefused, msg=name):
                v.place(OrderRequest(symbol, 'buy', client_id=v.client_id('lab-x'), qty=0.01))
            with self.assertRaises(LiveTradingRefused, msg=name):
                v.cancel('x1', symbol)
            self.assertEqual((ex.created, ex.cancelled), ([], []), name)
        mixed = FakeExchange(self.rec['bybit'], venue='bybit')
        mixed.urls['api']['private'] = 'https://api.{hostname}'  # one endpoint still on mainnet
        with self.assertRaises(LiveTradingRefused):
            CcxtVenue('bybit', exchange=mixed, cache_dir=self.cache).place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-m', qty=0.01))

    def test_a_cache_that_is_json_but_not_a_market_map_is_reloaded(self):
        for bad in ('[]', '"markets"', '{}', '{"BTC/USDT:USDT": 1}', '{"BTC/USDT:USDT": {"id": "BTCUSDT"}}', 'null'):
            v, ex = self.venue()
            v.cache_file.parent.mkdir(parents=True, exist_ok=True)
            v.cache_file.write_text(bad)
            self.assertEqual(len(v.instruments()), 2, bad)
            self.assertEqual((ex.loads, ex.sets), (1, 0), bad)

    def test_okx_ids_are_letters_and_digits_and_deterministic(self):
        okx = self.venue('okx')[0]
        cid = okx.client_id('lab-20260925-0010-BTCUSD')
        self.assertRegex(cid, r'^lab[0-9a-f]{29}$')
        self.assertEqual(cid, okx.client_id('lab-20260925-0010-BTCUSD'))  # a retried session keeps its id
        self.assertNotEqual(cid, okx.client_id('lab-20260925-0010-ETHUSD'))
        self.assertRegex(okx.client_id(), r'^lab[0-9a-f]{29}$')
        self.assertNotEqual(okx.client_id(), okx.client_id())
        o = okx.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id=cid, qty=1))
        self.assertEqual(o.client_id, cid)
        bybit = self.venue('bybit')[0]
        self.assertEqual(bybit.client_id('lab-20260925-0010-BTC'), 'lab-20260925-0010-BTC')  # valid ids pass through
        self.assertRegex(bybit.client_id('x' * 40), r'^lab-[0-9a-f]{32}$')

    def test_okx_account_uses_the_account_endpoints_not_fetch_balance(self):
        v, ex = self.venue('okx')
        ex.fetch_balance = ex.fetch_balance_unavailable_in_okx_demo
        ex.fetch_positions = ex.fetch_balance_unavailable_in_okx_demo
        ex.okx_balance = {'code': '0', 'data': [{'totalEq': '103012.55', 'details': [{'ccy': 'USDT', 'eq': '100000'}]}]}
        ex.okx_positions = {'code': '0', 'data': [
            {'instId': 'BTC-USDT-SWAP', 'instType': 'SWAP', 'pos': '-3', 'posSide': 'net', 'avgPx': '83800.1', 'upl': '-1.5',
             'notionalUsd': '2514.0'},
            {'instId': 'ETH-USDT-SWAP', 'instType': 'SWAP', 'pos': '0', 'posSide': 'net'}]}
        self.assertEqual(v.equity(), 103012.55)
        self.assertEqual([(p.symbol, p.qty, p.avg_price, p.unrealized_pnl) for p in v.positions()],
                         [('BTC/USDT:USDT', -3.0, 83800.1, -1.5)])
        ex.okx_config = {'code': '0', 'data': [{'acctLv': '1', 'posMode': 'net_mode'}]}
        self.assertEqual(v.account_info(), {'account_level': '1', 'account_mode': 'Spot', 'position_mode': 'net_mode',
                                            'perps_enabled': False})
        ex.okx_balance = {'code': '50038', 'msg': 'This feature is unavailable in demo trading', 'data': []}
        with self.assertRaises(RuntimeError):
            v.equity()

    def test_spot_equity_values_coins_at_their_last_price(self):
        ex = FakeExchange(self.rec['binance'], venue='binance')
        ex.balance = {'total': {'USDT': 10000.0}}
        ex.tickers = {'BTC/USDT': {'last': 80000.0}}
        v = CcxtVenue('binance', exchange=ex, cache_dir=self.cache, keys={'apiKey': 'k', 'secret': 'pem'})
        self.assertEqual((v.kind, v.env), ('spot', 'testnet'))
        v.register_baseline()
        ex.balance = {'total': {'USDT': 10000.0, 'BTC': 0.5, 'ETH': 0.0, 'XYZ': 7.0}}  # XYZ has no USDT market
        self.assertEqual(v.equity(), 10000.0 + 0.5 * 80000.0)

    def seeded_spot_account(self):
        """The Binance spot testnet account: 500 seeded assets (tests/fixtures/venues/binance_spot_balance.json)."""
        doc = fixture('binance_spot_balance.json')
        rec = copy.deepcopy(self.rec['binance'])
        template = rec['markets']['BTC/USDT']
        for coin in doc['last']:
            sym = f'{coin}/USDT'
            rec['markets'].setdefault(sym, {**template, 'symbol': sym, 'id': f'{coin}USDT', 'base': coin, 'baseId': coin})
        ex = FakeExchange(rec, venue='binance')
        ex.balance = {'total': doc['total']}
        ex.tickers = {f'{c}/USDT': {'symbol': f'{c}/USDT', 'last': p} for c, p in doc['last'].items()}
        v = CcxtVenue('binance', exchange=ex, cache_dir=self.cache, keys={'apiKey': 'k', 'secret': 'pem'})
        return v, ex, doc

    def test_seeded_testnet_prices_batch_ticker_requests_and_equity_never_reads_the_seed(self):
        v, ex, doc = self.seeded_spot_account()
        with self.assertRaisesRegex(ccxt_venue.BaselineError, '--register-baseline'):
            v.equity()  # #3009: never the seeded sum
        prices = v._prices(c for c, q in doc['total'].items() if q > 0)
        # USDT + BTC + ETH + BNB + SOL + 422 seeded coins at $5 + C250 at $20; USDC/FDUSD and coins without a
        # USDT market are not priced
        self.assertAlmostEqual(sum(doc['total'][c] * p for c, p in prices.items()),
                               10000 + 83800 + 2650 + 2 * 610 + 0.05 * 140 + 422 * 5 + 20)
        self.assertGreater(len(ex.ticker_calls), 1)
        self.assertTrue(all(len(c) <= ccxt_venue.TICKER_BATCH for c in ex.ticker_calls))
        self.assertEqual(sum(len(c) for c in ex.ticker_calls), len(doc['last']))
        self.assertFalse(v.baseline_file.exists())  # no read registers the seeded sum

    def test_missing_baseline_blocks_delta_reads_before_any_fetch_or_write(self):
        v, ex, _ = self.seeded_spot_account()
        with patch.object(ex, 'fetch_balance', side_effect=AssertionError('balance must not be fetched')), \
                patch.object(v, '_prices', side_effect=AssertionError('tickers must not be fetched')), \
                patch.object(v, '_write_baseline', side_effect=AssertionError('reads must not register')):
            for read in (v.positions, v.equity_vs_baseline):
                with self.assertRaisesRegex(ccxt_venue.BaselineError, '--register-baseline'):
                    read()
        self.assertFalse(self.baselines.exists())

    def test_explicit_registration_captures_all_500_seeded_assets(self):
        v, ex, doc = self.seeded_spot_account()
        self.assertEqual(len(doc['total']), 500)
        self.assertTrue(v.seeded)
        self.assertIsNone(v.baseline())
        registered = v.register_baseline()
        self.assertEqual(v.positions(), [])  # the venue's seed is not a position (was 464 on the real testnet)
        base = v.baseline()
        self.assertEqual(base, registered)
        self.assertEqual(base['registration'], 'explicit_register')
        self.assertEqual(len(base['balances']), 500)
        self.assertTrue(base['at'].startswith('20'))
        self.assertEqual(v.baseline_file, self.baselines / 'binance-testnet-baseline.json')
        self.assertEqual(v.equity_vs_baseline(), 0.0)
        self.assertTrue(all(len(c) <= ccxt_venue.TICKER_BATCH for c in ex.ticker_calls or []))

    def test_registration_is_idempotent_and_legacy_bytes_are_not_migrated(self):
        v, ex, _ = self.seeded_spot_account()
        explicit = v.register_baseline()
        for doc in (explicit, {k: val for k, val in explicit.items() if k != 'registration'}):
            original = (json.dumps(doc, indent=4) + '\n').encode()
            v.baseline_file.write_bytes(original)
            with patch.object(ex, 'fetch_balance', side_effect=AssertionError('existing baseline needs no account read')), \
                    patch.object(v, '_write_baseline', side_effect=AssertionError('existing baseline must be untouched')):
                self.assertEqual(v.register_baseline(), doc)
            self.assertEqual(v.baseline_file.read_bytes(), original)

    def test_each_delta_read_uses_one_validated_baseline_snapshot(self):
        v, ex, doc = self.seeded_spot_account()
        baseline = v.register_baseline()
        ex.balance = {'total': dict(doc['total'], BTC=doc['total']['BTC'] + 0.01)}
        for read in (v.positions, v.equity_vs_baseline):
            with patch.object(v, 'baseline', side_effect=[baseline, AssertionError('baseline was reread')]) as lookup, \
                    patch.object(v, '_write_baseline', side_effect=AssertionError('read wrote a baseline')):
                result = read()
                self.assertTrue(result)
                lookup.assert_called_once_with()

    def test_seeded_testnet_after_a_fill_shows_exactly_that_asset(self):
        v, ex, doc = self.seeded_spot_account()
        v.register_baseline()
        total = dict(doc['total'])
        total['BTC'] += 0.01            # simulated fill: bought 0.01 BTC at 83,800 plus a 0.1% fee in USDT
        total['USDT'] -= 838.0 + 0.838
        ex.balance = {'total': total}
        rows = v.positions()
        self.assertEqual([(p.symbol, round(p.qty, 8)) for p in rows], [('BTC/USDT', 0.01)])
        self.assertAlmostEqual(rows[0].market_value, 838.0)
        self.assertAlmostEqual(v.equity_vs_baseline(), -0.838)  # the fee
        ex.tickers['BTC/USDT'] = {'symbol': 'BTC/USDT', 'last': 90000.0}  # BTC rallies: seed and position both gain,
        self.assertAlmostEqual(v.equity_vs_baseline(), 0.01 * 90000 - 838.838)  # but P&L counts only the traded part
        total['ETH'] -= 0.5             # selling seeded coins shows as a negative position
        total['USDT'] += 1325.0
        rows = {p.symbol: p.qty for p in v.positions()}
        self.assertEqual(set(rows), {'BTC/USDT', 'ETH/USDT'})
        self.assertAlmostEqual(rows['ETH/USDT'], -0.5)
        total['C001'] += 1.0            # a $0.05 change is below MIN_SPOT_POSITION_USD
        self.assertNotIn('C001/USDT', {p.symbol for p in v.positions()})

    def test_invalid_baseline_never_restarts_account_history(self):
        v, ex, _ = self.seeded_spot_account()
        valid = v.reset_baseline()
        bad_docs = [[], {}, {**valid, 'venue': 'okx'}, {**valid, 'env': 'live'},
                    {**valid, 'at': 'yesterday'}, {**valid, 'at': '2026-01-01'},
                    {**valid, 'balances': []}, {**valid, 'registration': 'automatic'}]
        for qty in (None, True, '1.0', -1, float('nan'), float('inf'), 10 ** 400):
            bad_docs.append({**valid, 'balances': {'BTC': qty}})
        bad_docs.append({**valid, 'balances': {'': 1}})
        for text in ['{broken', '\udcff'] + [json.dumps(d) for d in bad_docs]:
            raw = text.encode('utf-8', errors='surrogateescape')
            v.baseline_file.write_bytes(raw)
            for read in (v.baseline, v.positions, v.equity, v.equity_vs_baseline, v.register_baseline):
                with self.subTest(text=repr(text), read=read.__name__):
                    with patch.object(ex, 'fetch_balance', side_effect=AssertionError('invalid baseline reached account')), \
                            self.assertRaises(ccxt_venue.BaselineError):
                        read()
                    self.assertEqual(v.baseline_file.read_bytes(), raw)

    def test_unreadable_baseline_is_not_missing(self):
        v, ex, _ = self.seeded_spot_account()
        v.reset_baseline()
        original = v.baseline_file.read_bytes()
        with patch.object(Path, 'read_text', side_effect=PermissionError('denied')):
            for read in (v.positions, v.equity_vs_baseline, v.equity, v.register_baseline):
                with patch.object(ex, 'fetch_balance', side_effect=AssertionError('unreadable baseline reached account')), \
                        self.assertRaises(ccxt_venue.BaselineError):
                    read()
        self.assertEqual(v.baseline_file.read_bytes(), original)
        v.baseline_file.unlink()
        try:
            v.baseline_file.symlink_to(self.baselines / 'missing-target')
        except OSError:
            return
        with self.assertRaises(ccxt_venue.BaselineError):
            v.baseline()
        self.assertTrue(v.baseline_file.is_symlink())

    def test_baseline_write_failure_preserves_record_and_cleans_unique_temp(self):
        v, ex, _ = self.seeded_spot_account()
        v.reset_baseline()
        original = v.baseline_file.read_bytes()
        unrelated = self.baselines / 'binance-testnet-baseline.tmp'
        unrelated.write_text('other writer')
        for failing_call in ('replace', 'fsync'):
            with patch.object(ccxt_venue.os, failing_call, side_effect=OSError('disk failure')):
                with self.assertRaises(OSError):
                    v._write_baseline({'BTC': 2.0})
            self.assertEqual(v.baseline_file.read_bytes(), original)
            self.assertEqual(unrelated.read_text(), 'other writer')
            self.assertEqual(list(self.baselines.glob('*.json.*.tmp')), [])
        with self.assertRaises(ccxt_venue.BaselineError):
            v._write_baseline({'BTC': float('nan')})
        self.assertEqual(v.baseline_file.read_bytes(), original)

    def test_concurrent_registration_preserves_winning_baseline(self):
        v, ex, doc = self.seeded_spot_account()
        real_link = os.link
        winner = None
        def race(source, destination):
            nonlocal winner
            winner = v._write_baseline(dict(doc['total'], BTC=2.0), registration='explicit_register')
            real_link(source, destination)  # raises FileExistsError after the other writer wins
        with patch.object(ccxt_venue.os, 'link', side_effect=race):
            result = v.register_baseline()
        self.assertEqual(result, winner)
        self.assertEqual(v.baseline(), winner)
        self.assertEqual(len(result['balances']), 500)
        self.assertEqual(result['balances']['BTC'], 2.0)
        self.assertEqual(list(self.baselines.glob('*.json.*.tmp')), [])
        # #3513 (B904): a registration that lost the race to a writer whose baseline is gone again is an error
        # chained to the FileExistsError it lost on (develop: no cause).
        with patch.object(ccxt_venue.os, 'link', side_effect=FileExistsError('taken')), \
                patch.object(v, 'baseline', return_value=None), self.assertRaises(ccxt_venue.BaselineError) as err:
            v._write_baseline({'BTC': 2.0}, replace=False)
        self.assertEqual(str(err.exception), 'baseline changed during registration')
        self.assertIsInstance(err.exception.__cause__, FileExistsError)
        # Explicit reset is still allowed, but invalid concurrent records must surface an error.
        v.baseline_file.write_text('{corrupt')
        with self.assertRaises(ccxt_venue.BaselineError):
            v._write_baseline({'BTC': 2.0}, replace=False)
        self.assertEqual(v.baseline_file.read_text(), '{corrupt')
        self.assertEqual(list(self.baselines.glob('*.json.*.tmp')), [])

    def test_reset_baseline_takes_the_current_balances(self):
        v, ex, doc = self.seeded_spot_account()
        v.register_baseline()
        total = dict(doc['total'], BTC=doc['total']['BTC'] + 0.5)
        ex.balance = {'total': total}
        self.assertEqual(len(v.positions()), 1)
        doc2 = v.reset_baseline()
        self.assertEqual(doc2['registration'], 'explicit_reset')
        self.assertEqual(doc2['balances']['BTC'], 1.5)
        self.assertEqual(v.positions(), [])
        with self.assertRaises(Unsupported):
            self.venue('bybit')[0].reset_baseline()  # perps: not a pre-seeded account

    def test_registration_and_reset_reject_unsupported_or_live_without_fetch(self):
        for name, env in (('bybit', 'demo'), ('binance', 'live'), ('binanceusdm', 'testnet')):
            v, ex = self.venue(name, env=env)
            with patch.object(ex, 'fetch_balance', side_effect=AssertionError('unsupported baseline reached account')):
                for action in (v.register_baseline, v.reset_baseline):
                    with self.assertRaises(Unsupported):
                        action()
        self.assertFalse(self.baselines.exists())

    def test_only_the_seeded_test_account_gets_a_baseline(self):
        ex = FakeExchange(self.rec['binance'], venue='binance')
        self.assertFalse(CcxtVenue('binance', env='live', exchange=ex, cache_dir=self.cache).seeded)
        v, ex = self.venue('bybit')  # perps; Bybit demo spot is seeded since #3009 (tests/test_crypto_venue_base.py)
        self.assertFalse(v.seeded)
        ex.balance = {'total': {'USDT': 100.0, 'BTC': 0.5}}
        self.assertEqual(v.equity(), 100.0)
        self.assertFalse(self.baselines.exists())
        self.assertIsNone(v.equity_vs_baseline())

    def test_check_requires_explicit_registration_and_never_calls_seeded_equity(self):
        v, ex, doc = self.seeded_spot_account()
        from lab.venues import __main__ as cli
        env = {'BINANCE_TESTNET_KEY': 'k', 'BINANCE_TESTNET_PRIVATE_KEY': 'pem'}
        with patch.object(cli, 'get', lambda vid, env=None: v), patch.dict(os.environ, env), \
                patch.object(v, 'equity', side_effect=AssertionError('seeded equity must not be read')):
            buf = io.StringIO()
            with patch.object(ex, 'fetch_balance', side_effect=AssertionError('missing baseline reached account')):
                self.assertEqual(cli.check('binance', out=buf), 1, buf.getvalue())
            self.assertIn('--register-baseline', buf.getvalue())
            self.assertIn('quote        BTC/USDT', buf.getvalue())  # public reads still work
            self.assertFalse(v.baseline_file.exists())
            buf = io.StringIO()
            self.assertEqual(cli.check('binance', out=buf, register_baseline=True), 0, buf.getvalue())
            text = buf.getvalue()
            self.assertIn('positions    0', text)
            self.assertRegex(text, r'baseline     20\S+, 500 assets')
            self.assertIn('vs baseline  +0.00', text)
            self.assertIn('explicit_register', text)
            self.assertNotIn('equity       ', text)
            ex.balance = {'total': dict(doc['total'], BTC=2.0)}
            buf = io.StringIO()
            self.assertEqual(cli.check('binance', out=buf, reset_baseline=True), 0, buf.getvalue())
            self.assertIn('baseline     reset to the current balances', buf.getvalue())
            self.assertIn('positions    0', buf.getvalue())
            self.assertIn('explicit_reset', buf.getvalue())
            legacy = v.baseline()
            del legacy['registration']
            v.baseline_file.write_text(json.dumps(legacy))
            original = v.baseline_file.read_bytes()
            buf = io.StringIO()
            self.assertEqual(cli.check('binance', out=buf), 0, buf.getvalue())
            self.assertIn('legacy provenance unknown', buf.getvalue())
            self.assertEqual(v.baseline_file.read_bytes(), original)
        self.assertEqual(v.baseline()['balances']['BTC'], 2.0)
        self.assertEqual((ex.created, ex.cancelled), ([], []))

    def test_check_rejects_unsupported_and_conflicting_baseline_flags(self):
        from lab.venues import __main__ as cli
        for name, env in (('bybit', 'demo'), ('binance', 'live'), ('binanceusdm', 'testnet')):
            v, ex = self.venue(name, env=env)
            with patch.object(cli, 'get', return_value=v), patch.object(cli, 'missing_credentials', return_value=[]), \
                    patch.object(ex, 'fetch_balance', side_effect=AssertionError('unsupported CLI account read')):
                for action in ('register_baseline', 'reset_baseline'):
                    self.assertEqual(cli.check(name, env=env, out=io.StringIO(), **{action: True}), 1)
            self.assertEqual((ex.created, ex.cancelled), ([], []))
        with patch.object(cli, 'get', side_effect=AssertionError('conflicting flags built a client')):
            self.assertEqual(cli.check('binance', out=io.StringIO(), register_baseline=True, reset_baseline=True), 1)
        with patch.object(cli, 'check', return_value=0) as check:
            self.assertEqual(cli.main(['check', 'binance', '--register-baseline']), 0)
            check.assert_called_once_with('binance', None, None, reset_baseline=False, register_baseline=True, kind=None)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            cli.main(['check', 'binance', '--register-baseline', '--reset-baseline'])
        self.assertEqual(error.exception.code, 2)

    def test_binanceusdm_testnet_is_public_data_only(self):
        v, ex = self.venue('binanceusdm')
        self.assertFalse(v.configured)
        self.assertEqual(v._keys, {})
        for call in (v.equity, v.positions, v.fills, lambda: v.cancel('x', 'BTC/USDT:USDT'),
                     lambda: v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-1', qty=0.01))):
            with self.assertRaises(Unsupported):
                call()
        self.assertEqual(ex.created, [])
        self.assertIsNotNone(v.quote('BTC/USDT:USDT').bid)  # public data still works
        self.assertEqual(venues.CREDENTIALS['binanceusdm'][1], ())

    def test_duplicate_id_adopts_a_closed_order_or_raises(self):
        v, ex = self.venue()
        ex.closed_orders = [{'id': 'x0', 'clientOrderId': 'lab-bybit-3', 'symbol': 'BTC/USDT:USDT', 'side': 'buy', 'type': 'market',
                             'amount': 0.01, 'filled': 0.01, 'average': 83790.0, 'status': 'closed'}]
        ex.create_script = [DuplicateOrderId('bybit orderLinkId is duplicate')]
        o = v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-bybit-3', qty=0.01))
        self.assertEqual((o.id, o.status, o.filled_qty, o.avg_price, o.recovered), ('x0', 'filled', 0.01, 83790.0, True))
        ex.create_script = [DuplicateOrderId('duplicate')]
        with self.assertRaises(DuplicateOrderId):
            v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-bybit-4', qty=0.01))
        self.assertEqual(len(ex.created), 2)  # never re-sent after a duplicate rejection

    def test_a_rejection_is_raised_without_a_lookup_or_resend(self):
        v, ex = self.venue()
        ex.create_script = [InsufficientFunds('not enough margin')]
        with self.assertRaises(InsufficientFunds):
            v.place(OrderRequest('BTC/USDT:USDT', 'buy', client_id='lab-bybit-5', qty=0.01))
        self.assertEqual(len(ex.created), 1)

    def test_account_views(self):
        v, ex = self.venue()
        ex.balance = {'total': {'USDT': 10012.5, 'BTC': 0.0}}
        ex.position_rows = [{'symbol': 'BTC/USDT:USDT', 'contracts': 0.02, 'side': 'short', 'entryPrice': 83800.0, 'notional': 1675.8,
                             'unrealizedPnl': -1.2}, {'symbol': 'ETH/USDT:USDT', 'contracts': 0, 'side': 'long'}]
        ex.trades = [{'id': 't1', 'order': 'x1', 'symbol': 'BTC/USDT:USDT', 'side': 'sell', 'amount': 0.02, 'price': 83800.0,
                      'fee': {'cost': 0.92, 'currency': 'USDT'}, 'takerOrMaker': 'taker', 'timestamp': 1790357000000,
                      'datetime': '2026-09-25T17:23:20.000Z', 'info': {'orderLinkId': 'lab-bybit-6'}}]
        self.assertEqual(v.equity(), 10012.5)
        self.assertEqual([(p.symbol, p.qty) for p in v.positions()], [('BTC/USDT:USDT', -0.02)])
        f = v.fills('BTC/USDT:USDT')[0]
        self.assertEqual((f.fee, f.fee_currency, f.taker, f.client_id), (0.92, 'USDT', True, 'lab-bybit-6'))
        self.assertAlmostEqual(v.fee_model().fee(f.price, f.qty), 0.92, places=2)  # the base tier explains the fee

    def test_env_is_fixed_per_venue(self):
        with self.assertRaises(ValueError):
            CcxtVenue('bybit', env='testnet', exchange=FakeExchange(self.rec['bybit']))
        with self.assertRaises(ValueError):
            CcxtVenue('binanceusdm', kind='spot', exchange=FakeExchange(self.rec['binanceusdm']))
        self.assertFalse(CcxtVenue('okx', exchange=FakeExchange(self.rec['okx']), keys={'apiKey': 'k', 'secret': 's'}).configured)  # passphrase


class RealCcxtConfig(unittest.TestCase):
    """The real ccxt classes point at the test environments and restrict market loading (no network)."""

    def test_test_environments(self):
        okx = ccxt_venue.build_exchange('okx', 'demo', 'perp', {'apiKey': 'k', 'secret': 's', 'password': 'p'})
        self.assertEqual(okx.headers.get('x-simulated-trading'), '1')
        self.assertEqual(okx.options['fetchMarkets']['types'], ['swap'])
        bybit = ccxt_venue.build_exchange('bybit', 'demo', 'perp', {'apiKey': 'k', 'secret': 's'})
        self.assertIn('api-demo', json.dumps(bybit.urls['api']))
        self.assertEqual(bybit.options['fetchMarkets']['types'], ['linear'])
        binance = ccxt_venue.build_exchange('binanceusdm', 'testnet', 'perp', {'apiKey': 'k', 'secret': 's'})
        self.assertIn('testnet.binancefuture.com', json.dumps(binance.urls['api']))

    def test_binance_spot_testnet_signs_with_an_ed25519_pem(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        import base64
        import urllib.parse
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        for secret in (pem.strip(), pem.strip().replace('\n', '\\n')):  # no trailing newline; escaped newlines
            with patch.dict(os.environ, {'BINANCE_TESTNET_KEY': 'key-id', 'BINANCE_TESTNET_PRIVATE_KEY': secret}):
                v = venues.get('binance')
            self.assertTrue(v.configured)
            self.assertTrue(ccxt_venue.on_test_host('binance', v.ex))
            self.assertIn('testnet.binance.vision', json.dumps(v.ex.urls['api']))
            signed = v.ex.sign('account', ['private'], 'GET', {'timestamp': 1790357000000})
            query = signed['url'].split('?', 1)[1]
            payload, sig = query.rsplit('&signature=', 1)
            key.public_key().verify(base64.b64decode(urllib.parse.unquote(sig)), payload.encode())  # raises if wrong
            self.assertEqual(signed['headers']['X-MBX-APIKEY'], 'key-id')

    def test_binanceusdm_testnet_client_gets_no_keys(self):
        with patch.dict(os.environ, {'BINANCE_TESTNET_KEY': 'k', 'BINANCE_TESTNET_PRIVATE_KEY': 'p'}):
            v = venues.get('binanceusdm')
        self.assertFalse(v.ex.apiKey)
        self.assertTrue(ccxt_venue.on_test_host('binanceusdm', v.ex))

    def test_built_clients_are_on_their_test_hosts(self):
        keys = {'apiKey': 'k', 'secret': 's', 'password': 'p'}
        for name, kind in (('bybit', 'perp'), ('okx', 'perp'), ('binance', 'spot'), ('binanceusdm', 'perp')):
            self.assertTrue(ccxt_venue.on_test_host(name, ccxt_venue.build_exchange(name, ccxt_venue.EXCHANGES[name]['env'], kind, keys)), name)
            self.assertFalse(ccxt_venue.on_test_host(name, ccxt_venue.build_exchange(name, 'live', kind)), name)

    def test_live_gets_mainnet_without_keys(self):
        with patch.dict(os.environ, {'BYBIT_DEMO_KEY': 'k', 'BYBIT_DEMO_SECRET': 's'}):
            v = venues.get('bybit', env='live')
        self.assertFalse(v.ex.apiKey)
        self.assertNotIn('api-demo', json.dumps(v.ex.urls['api']))
        with patch.dict(os.environ, {'BYBIT_DEMO_KEY': 'k', 'BYBIT_DEMO_SECRET': 's'}):
            demo = venues.get('bybit')
        self.assertEqual((demo.ex.apiKey, demo.configured), ('k', True))

    def test_real_ccxt_errors_are_classified(self):
        import ccxt
        self.assertTrue(ccxt_venue._transient(ccxt.RequestTimeout('t')))
        self.assertTrue(ccxt_venue._transient(ccxt.ExchangeNotAvailable('503')))
        self.assertTrue(ccxt_venue._duplicate(ccxt.DuplicateOrderId('dup')))
        self.assertFalse(ccxt_venue._transient(ccxt.InsufficientFunds('no')) or ccxt_venue._duplicate(ccxt.InsufficientFunds('no')))


class CheckCli(unittest.TestCase):
    def test_check_is_read_only_and_reports_missing_keys(self):
        rec = fixture('ccxt_public.json')
        ex = FakeExchange(rec['okx'])
        with tempfile.TemporaryDirectory() as d, \
                patch.object(venues, 'get', lambda vid, env=None: CcxtVenue('okx', exchange=ex, cache_dir=Path(d))), \
                patch.dict(os.environ, {'OKX_DEMO_KEY': '', 'OKX_DEMO_SECRET': '', 'OKX_DEMO_PASSPHRASE': ''}):
            from lab.venues import __main__ as cli
            with patch.object(cli, 'get', venues.get):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = cli.check('okx', out=buf)
        text = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('missing: OKX_DEMO_KEY, OKX_DEMO_SECRET, OKX_DEMO_PASSPHRASE', text)
        self.assertIn('instruments  2', text)
        self.assertIn('env          demo', text)
        self.assertEqual((ex.created, ex.cancelled), ([], []))

    def test_importing_the_scheduler_keeps_the_runs_lab_cache(self):
        """#2380: terminal/scheduler.py sets LAB_CACHE to the production volume at import when it is unset, so a test module
        loaded before this one moved ``ccxt_venue.CACHE_DIR`` there and the bybit check below failed on its cache write.
        tests/__init__.py pins the run's cache first."""
        before = os.environ.get('LAB_CACHE')
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminal'))
        try:
            import scheduler
        finally:
            sys.path.remove(sys.path[0])
        self.assertEqual(os.environ.get('LAB_CACHE'), before)
        self.assertFalse(Path(before).is_relative_to(scheduler.DATA), before)
        self.assertFalse(ccxt_venue.CACHE_DIR.is_relative_to(scheduler.DATA), ccxt_venue.CACHE_DIR)

    def test_alpaca_bars_limit_place_cancel_and_cli_branches(self):
        from lab.venues.alpaca import AlpacaVenue
        from lab.venues import __main__ as cli
        calls = []

        class FakeAlpacaApi:
            configured = True

            def order(self, body):
                calls.append(('order', body))
                return {'id': 'a-1', 'client_order_id': body['client_order_id'], 'symbol': body['symbol'],
                        'side': body['side'], 'type': body['type'], 'status': 'new', 'qty': body.get('qty', '1'),
                        'filled_qty': '0'}

            def cancel(self, order_id):
                calls.append(('cancel', order_id))

            def get(self, path):
                if 'by_client_order_id' in path:
                    raise urllib.error.HTTPError(path, 500, 'err', {}, io.BytesIO(b'err'))
                return []

            def _call(self, url):
                calls.append(('call', url))
                if 'crypto' in url:
                    return {'bars': {'BTC/USD': [{'t': '2026-10-28T02:00:00Z', 'o': 2, 'h': 3, 'l': 1, 'c': 2.5, 'v': 10},
                                                 {'t': '2026-10-28T01:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 5}]}}
                return {'bars': [{'t': '2026-10-28T00:00:00Z', 'o': 500, 'h': 505, 'l': 499, 'c': 502, 'v': 100}]}

        av = AlpacaVenue('paper', api=FakeAlpacaApi())
        self.assertEqual(av.client_id('seed-1'), 'seed-1')
        self.assertTrue(av.client_id().startswith('lab-'))
        with self.assertRaises(ValueError):
            OrderRequest('SPY', 'buy', client_id='c-bad-type', qty=1.0, type='stop')
        with self.assertRaises(ValueError):
            OrderRequest('SPY', 'buy', client_id='c-bad-tif', qty=1.0, tif='bad-tif')
        self.assertEqual(av.instruments(kind='perp'), [])
        c_bars = av.bars('BTC/USD', '1h', limit=2)
        self.assertEqual([b.ts for b in c_bars], ['2026-10-28T01:00:00Z', '2026-10-28T02:00:00Z'])
        s_bars = av.bars('SPY', '1d', limit=1)
        self.assertEqual(len(s_bars), 1)
        o = av.place(OrderRequest('SPY', 'buy', client_id='lab-lmt-1', qty=2.0, type='limit', limit_price=500.25))
        self.assertEqual(o.id, 'a-1')
        self.assertEqual(calls[-1][1]['limit_price'], '500.25')
        av.cancel('a-1')
        self.assertIn(('cancel', 'a-1'), calls)
        with self.assertRaises(urllib.error.HTTPError):
            av.order_by_client_id('lab-lmt-1')
        # CLI list and non-seeded account_info / kalshi branches
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['list']), 0)
        self.assertIn('bybit', out.getvalue())
        rec = fixture('ccxt_public.json')
        ex = FakeExchange(rec['bybit'], venue='bybit')
        ex.balance = {'total': {'USDT': 5000.0}}
        ex.position_rows = []
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        v = CcxtVenue('bybit', exchange=ex, keys={'apiKey': 'k', 'secret': 's'}, cache_dir=Path(cache.name))
        v.account_info = lambda: {'perps_enabled': False, 'account_mode': 'spot', 'margin_mode': 'isolated'}
        with patch.object(cli, 'get', return_value=v), patch.object(cli, 'missing_credentials', return_value=[]):
            buf = io.StringIO()
            self.assertEqual(cli.check('bybit', out=buf), 0)
            self.assertIn('unified account in cross margin', buf.getvalue())
            v.account_info = lambda: {'perps_enabled': False, 'account_level': '1', 'account_mode': 'Simple'}
            buf2 = io.StringIO()
            self.assertEqual(cli.check('okx', out=buf2), 0)
            self.assertIn('account level 2', buf2.getvalue())



class KalshiPerpsFeeTier(unittest.TestCase):
    """#2440: the perps fee model is the demo account's own tier-0 rates, as read from /margin/fee_tier_rates."""

    def test_the_model_matches_the_recorded_tier_0(self):
        import json
        from pathlib import Path
        from lab.venues import kalshi
        rec = json.loads((Path(__file__).parent / 'fixtures' / 'venues' / 'kalshi_perps_fee_tier_rates.json').read_text())
        tier0 = next(r for r in rec['reply']['fee_tier_rates'] if r['tier'] == 0)
        fm = kalshi.KalshiPerpsVenue(perps=object()).fee_model()
        self.assertEqual((round(fm.maker_bps, 6), round(fm.taker_bps, 6)), (round(tier0["maker_fee_rate"] * 1e4, 6), round(tier0["taker_fee_rate"] * 1e4, 6)))
        self.assertEqual((fm.as_of.isoformat(), tier0['fee_schedule']), ('2026-11-22', 'kalshi_prime'))
        self.assertIn('/margin/fee_tier_rates', fm.source)


if __name__ == '__main__':
    unittest.main()