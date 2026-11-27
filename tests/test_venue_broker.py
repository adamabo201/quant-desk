"""The Alpaca-shaped broker over a spot venue (ADR 0010): what lab.trading.live reads and sends, answered from the venue."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab.trading import live
from lab.venues import Fill, Order, OrderRequest, Position, Quote
from lab.venues import broker_shape
from lab.venues.broker_shape import VenueBroker


class FakeSpotVenue:
    id, env, kind = 'bybit', 'demo', 'spot'
    configured = True

    def __init__(self):
        self.requests, self.orders, self.cancelled = [], {}, []
        self.bid, self.ask = 99_990.0, 100_010.0
        self.held = {'BTC/USDT': 0.1}
        self.equity_value = 50_000.0
        self.fill_rows = []

    def client_id(self, seed=None):
        return seed

    def equity(self):
        return self.equity_value

    def positions(self):
        return [Position(s, q, 'spot', market_value=q * 100_000.0) for s, q in self.held.items() if q]

    def quote(self, symbol):
        return Quote(symbol, self.bid, self.ask, (self.bid + self.ask) / 2, '2026-10-24T08:00:00+00:00')

    def place(self, req: OrderRequest):
        self.requests.append(req)
        o = Order(id=f'o{len(self.requests)}', client_id=req.client_id, symbol=req.symbol, side=req.side, status='filled',
                  qty=req.qty, filled_qty=req.qty, avg_price=self.ask if req.side == 'buy' else self.bid, type=req.type,
                  ts='2026-10-24T08:00:01+00:00')
        self.orders[req.client_id] = o
        self.fill_rows.append(Fill(id=f'f{len(self.requests)}', order_id=o.id, symbol=req.symbol, side=req.side, qty=req.qty,
                                   price=o.avg_price, fee=req.qty * 0.001 if req.side == 'buy' else req.qty * o.avg_price * 0.001,
                                   fee_currency='BTC' if req.side == 'buy' else 'USDT', ts='2026-10-24T08:00:01+00:00',
                                   client_id=req.client_id))
        return o

    def order_by_client_id(self, client_id, symbol=None):
        return self.orders.get(client_id)

    def open_orders(self, symbol=None, limit=100):
        return [o for o in self.orders.values() if o.status == 'open']

    def fills(self, symbol=None, limit=50):
        return [f for f in self.fill_rows if symbol is None or f.symbol == symbol]

    def cancel(self, order_id, symbol=None):
        self.cancelled.append((order_id, symbol))


class Broker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.venue = FakeSpotVenue()
        self.b = VenueBroker(self.venue, Path(self.tmp.name))
        self.env = mock.patch.dict(os.environ, {'BYBIT_SPOT_TRADE': '1'})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_account_and_prior_close(self):
        a = self.b.get('/v2/account')
        self.assertEqual(float(a['equity']), 50_000.0)
        self.assertIsNone(a['last_equity'])  # one day recorded: no prior close, the breaker never trips
        self.assertFalse(live.daily_loss(a)['tripped'])
        book = self.b._equity_book()
        book['2026-01-01'] = 51_000.0
        self.b._write_json(broker_shape.EQUITY_FILE, book)
        self.venue.equity_value = 48_000.0
        a = self.b.get('/v2/account')
        self.assertEqual(float(a['last_equity']), 51_000.0)
        self.assertTrue(live.daily_loss(a, limit=0.05)['tripped'])

    def test_positions_report_the_free_balance_as_available(self):
        self.venue.free = {'BTC': 0.04}
        self.venue.free_balance = lambda coin: self.venue.free.get(coin)
        rows = self.b.get('/v2/positions')
        self.assertEqual((rows[0]['qty'], rows[0]['qty_available']), ('0.1', '0.04'))  # a resting stop limit locks coins

    def test_latest_trades_prefer_the_venues_last_trade_time(self):
        self.venue.last_trade = lambda symbol: (99_999.0, '2026-10-24T07:59:30+00:00')
        t = self.b._call(f"{live.DATA_API}/v1beta3/crypto/us/latest/trades?symbols=BTC/USD")['trades']
        self.assertEqual(t['BTC/USD'], {'p': 99_999.0, 't': '2026-10-24T07:59:30+00:00'})

    def test_positions_in_alpaca_shape(self):
        rows = self.b.get('/v2/positions')
        self.assertEqual(rows[0]['symbol'], 'BTCUSD')
        self.assertEqual(rows[0]['asset_class'], 'crypto')
        self.assertEqual(live._crypto_symbol(rows[0]['symbol']), 'BTC/USD')
        self.assertEqual(float(rows[0]['market_value']), 10_000.0)
        self.assertEqual(live.sell_qty(0.1, rows[0]), '0.1')

    def test_latest_trades_from_the_venue(self):
        t = self.b._call(f"{live.DATA_API}/v1beta3/crypto/us/latest/trades?symbols=BTC/USD,ETH/USD")['trades']
        self.assertEqual(t['BTC/USD']['p'], 100_000.0)
        self.assertEqual(sorted(t), ['BTC/USD', 'ETH/USD'])

    def test_notional_buy_is_sized_at_the_ask_and_listed_for_the_fill_book(self):
        r = self.b.order({'symbol': 'BTC/USD', 'side': 'buy', 'type': 'market', 'time_in_force': 'gtc',
                          'client_order_id': 'lab-2026-10-24-crypto-0010-BTCUSD', 'notional': '1000.10'})
        req = self.venue.requests[0]
        self.assertEqual(req.symbol, 'BTC/USDT')
        self.assertAlmostEqual(req.qty, 1000.10 / 100_010.0)
        self.assertEqual(r['status'], 'filled')
        self.assertEqual(r['symbol'], 'BTC/USD')
        listed = self.b.get('/v2/orders?status=all&after=2026-10-24T07:00:00%2B00:00&direction=asc&limit=500&nested=false')
        self.assertEqual([o['client_order_id'] for o in listed], ['lab-2026-10-24-crypto-0010-BTCUSD'])
        self.assertEqual(listed[0]['filled_avg_price'], repr(100_010.0))
        # The book stamps an order with the wall clock it was placed at, so only a time after any test run excludes it.
        self.assertEqual(self.b.get('/v2/orders?status=all&after=2100-01-01T00:00:00%2B00:00'), [])
        one = self.b.get('/v2/orders:by_client_order_id?client_order_id=lab-2026-10-24-crypto-0010-BTCUSD')
        self.assertEqual(one['id'], 'o1')
        fees = self.b.get('/v2/account/activities?activity_types=CFEE,FEE&after=2026-10-24T07:00:00%2B00:00')
        self.assertEqual(fees[0]['order_id'], 'o1')
        self.assertAlmostEqual(-float(fees[0]['net_amount']), req.qty * 0.001 * 100_010.0)  # the coin fee at the fill

    def test_sell_sends_qty_and_cancel_knows_the_symbol(self):
        self.b.order({'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc',
                      'client_order_id': 'lab-x-sell', 'qty': '0.05'})
        self.assertEqual(self.venue.requests[0].qty, 0.05)
        self.b.cancel('o1')
        self.assertEqual(self.venue.cancelled, [('o1', 'BTC/USDT')])

    def test_orders_are_refused_without_the_switch(self):
        with mock.patch.dict(os.environ, {'BYBIT_SPOT_TRADE': '0'}):
            with self.assertRaises(PermissionError):
                self.b.order({'symbol': 'BTC/USD', 'side': 'buy', 'type': 'market', 'client_order_id': 'lab-y', 'notional': '10'})
        self.assertEqual(self.venue.requests, [])

    def test_unknown_paths_raise(self):
        with self.assertRaises(NotImplementedError):
            self.b.get('/v2/calendar?start=2026-01-01')


class Seam(unittest.TestCase):
    def test_alpaca_by_default(self):
        api = object()
        self.assertIs(live.crypto_api(api, 'alpaca'), api)

    def test_bybit_wraps_the_demo_spot_venue(self):
        fake = FakeSpotVenue()
        with mock.patch('lab.venues.get', return_value=fake) as get:
            b = live.crypto_api(object(), 'bybit')
        self.assertIsInstance(b, VenueBroker)
        self.assertIs(b.venue, fake)
        self.assertEqual(get.call_args.args, ('bybit',))
        self.assertEqual(get.call_args.kwargs, {'kind': 'spot'})
        self.assertEqual(b.state_dir, live.STATE_DIR)

    def test_a_trade_without_a_time_carries_no_stamp_of_our_own(self):
        v = FakeSpotVenue()
        v.last_trade = lambda symbol: (100_000.0, None)
        b = VenueBroker(v, Path(tempfile.mkdtemp()))
        self.assertEqual(b._call('https://data/v1beta3/crypto/us/latest/trades?symbols=BTC/USD')['trades'], {'BTC/USD': {'p': 100_000.0}})
        v.last_trade = lambda symbol: (100_000.0, '2026-10-24T08:00:00+00:00')
        self.assertEqual(b._call('https://data/v1beta3/crypto/us/latest/trades?symbols=BTC/USD')['trades']['BTC/USD']['t'], '2026-10-24T08:00:00+00:00')

    def test_an_unreadable_alpaca_account_is_flagged_not_a_number(self):
        from datetime import datetime, timezone
        api = mock.Mock()
        api.get.side_effect = RuntimeError('down')
        journal = {'runs': [], 'sleeves': {}}
        with mock.patch.object(live, 'crypto_api', return_value=mock.Mock(configured=True)), mock.patch.object(live, '_plan_crypto') as plan:
            out = live._run(api, journal, datetime(2026, 10, 25, 0, 20, tzinfo=timezone.utc), False, 'crypto')
        self.assertEqual((out['status'], out['held_usd'], out['unreadable']), ('alpaca_crypto_held', None, True))
        plan.assert_not_called()

    def test_the_alpaca_session_refuses_while_the_demo_venue_still_holds_crypto(self):
        from datetime import datetime, timezone
        api = mock.Mock()
        journal = {'runs': [{'id': '2026-10-24-crypto', 'session': 'crypto', 'venue': 'bybit', 'equity': 50_000}], 'sleeves': {}}  # a session ran there
        v = FakeSpotVenue()  # holds 0.1 BTC
        with mock.patch.object(live, 'CRYPTO_VENUE', 'alpaca'), mock.patch('lab.venues.get', return_value=v), \
                mock.patch('lab.venues.missing_credentials', return_value=[]), mock.patch.object(live, '_plan_crypto') as plan:
            out = live._run(api, journal, datetime(2026, 10, 25, 0, 20, tzinfo=timezone.utc), False, 'crypto')
            self.assertEqual((out['status'], out['held_usd']), ('venue_crypto_held', 10_000.0))
            plan.assert_not_called()
            self.assertEqual(out['venue_check'], {'bybit': {'status': 'held', 'usd': 10_000.0, 'last_run': None}})
            v.held = {'BTC/USDT': 0.00005}  # dust under the tolerance: the session runs
            self.assertEqual(live.venue_crypto_held(journal), 0.0)
            v.held = {'BTC/USDT': 0.1}
            self.assertEqual(live.venue_crypto_held({'runs': [{'session': 'crypto', 'equity': 1}]}), 0.0)  # never switched: not read
            v.positions = mock.Mock(side_effect=RuntimeError('down'))  # an outage with no dated run fails open
            self.assertEqual(live.venue_crypto_held(journal), 0.0)
            self.assertEqual(live.venue_crypto_check(journal)['bybit']['status'], 'unreadable')
        with mock.patch('lab.venues.missing_credentials', return_value=['BYBIT_DEMO_KEY']):
            self.assertEqual(live.venue_crypto_held(journal), 0.0)  # no keys: nothing to read
            self.assertEqual(live.venue_crypto_check(journal)['bybit']['status'], 'skipped')

    def test_an_unreadable_venue_counts_as_held_for_two_days_after_its_last_session(self):
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 10, 25, 0, 20, tzinfo=timezone.utc)
        v = FakeSpotVenue()
        v.positions = mock.Mock(side_effect=RuntimeError('down'))
        api = mock.Mock()

        def journal(age):
            return {'runs': [{'id': 'x', 'session': 'crypto', 'venue': 'bybit', 'equity': 1, 'at': (now - age).isoformat()}], 'sleeves': {}}
        with mock.patch.object(live, 'CRYPTO_VENUE', 'alpaca'), mock.patch('lab.venues.get', return_value=v), \
                mock.patch('lab.venues.missing_credentials', return_value=[]), mock.patch.object(live, '_plan_crypto') as plan:
            self.assertEqual(live.venue_crypto_held(journal(timedelta(hours=20)), now), float('inf'))  # rollback day: closed
            self.assertEqual(live.venue_crypto_held(journal(timedelta(hours=50)), now), 0.0)  # later: open, with a warning
            out = live._run(api, journal(timedelta(hours=20)), now, False, 'crypto')
            self.assertEqual((out['status'], out['held_usd'], out['unreadable'], out['venue_check']['bybit']['status']),
                             ('venue_crypto_held', None, True, 'unreadable'))
            plan.assert_not_called()
            plan.return_value = {'status': 'ok', 'id': 'r', 'sleeves': {}, 'orders': []}
            out = live._run(api, journal(timedelta(hours=50)), now, False, 'crypto')  # runs, and says what it read
            self.assertEqual(out['venue_check']['bybit']['status'], 'unreadable')

    def test_status_serves_the_venues_positions_when_crypto_runs_elsewhere(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        broker = VenueBroker(FakeSpotVenue(), Path(tmp.name))
        with mock.patch.object(live, 'Alpaca') as alpaca, mock.patch.object(live, 'crypto_api', return_value=broker), \
                mock.patch.object(live, '_journal', return_value={'sleeves': {}, 'runs': []}), \
                mock.patch.object(live, 'passing', return_value=[]), mock.patch.object(live, 'restore_fence', return_value=None), \
                mock.patch.object(live, 'STATE_DIR', Path(tmp.name)):
            alpaca.return_value.configured = False
            out = live.status()
        vp = out['venue_positions']
        self.assertEqual((vp['venue'], vp['status'], vp['equity'], vp['lastEquity']), (live.CRYPTO_VENUE, 'current', 50_000.0, None))
        self.assertEqual([(p['symbol'], p['qty'], p['market_value']) for p in vp['positions']], [('BTCUSD', 0.1, 10_000.0)])

    def test_alpaca_crypto_held_counts_crypto_above_the_tolerance(self):
        class Api:
            def __init__(self, rows):
                self.rows = rows

            def get(self, path):
                if isinstance(self.rows, Exception):
                    raise self.rows
                return self.rows

        crypto = [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'market_value': '850.5'}, {'symbol': 'SPY', 'asset_class': 'us_equity', 'market_value': '5000'}]
        self.assertEqual(live.alpaca_crypto_held(Api(crypto)), 850.5)
        self.assertEqual(live.alpaca_crypto_held(Api([{'symbol': 'SHIBUSD', 'asset_class': 'crypto', 'market_value': '3'}])), 0.0)  # dust
        self.assertEqual(live.alpaca_crypto_held(Api([])), 0.0)
        self.assertEqual(live.alpaca_crypto_held(Api(RuntimeError('down'))), float('inf'))  # unreadable: held

    def test_the_crypto_session_refuses_while_alpaca_still_holds_crypto(self):
        from datetime import datetime, timezone
        api = mock.Mock()
        api.get.return_value = [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'market_value': '850.5'}]
        broker = mock.Mock(configured=True)
        journal = {'runs': [], 'sleeves': {}}
        with mock.patch.object(live, 'crypto_api', return_value=broker), mock.patch.object(live, '_plan_crypto') as plan:
            out = live._run(api, journal, datetime(2026, 10, 25, 0, 20, tzinfo=timezone.utc), False, 'crypto')
        self.assertEqual((out['status'], out['held_usd'], out['unreadable']), ('alpaca_crypto_held', 850.5, False))
        plan.assert_not_called()
        self.assertEqual(journal['crypto_attempt'], '2026-10-25T00:20:00+00:00')

    def test_detail_names_the_missing_keys(self):
        with mock.patch('lab.venues.missing_credentials', return_value=['BYBIT_DEMO_KEY', 'BYBIT_DEMO_SECRET']):
            self.assertEqual(live.crypto_api_detail('bybit'), 'set BYBIT_DEMO_KEY / BYBIT_DEMO_SECRET')
        self.assertIn('ALPACA_STRATEGY_KEY', live.crypto_api_detail('alpaca'))

    def test_broker_edge_cases_open_orders_cancel_and_equity_pruning(self):
        import json
        from lab.venues import Order, Quote
        from lab.venues.broker_shape import EQUITY_FILE, ORDERS_FILE, _ts
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        v = FakeSpotVenue()
        v.open_orders = lambda: [Order('oid-open-1', 'cid-open-1', 'BTC/USDT', 'sell', 'open', qty=0.05, type='limit')]
        b = VenueBroker(v, Path(tmp.name))
        self.assertTrue(b.configured)
        self.assertIsNone(_ts('not-an-iso-timestamp'))
        self.assertEqual(len(b.get('/v2/orders?status=open')), 1)
        with self.assertRaises(NotImplementedError):
            b.get('/v2/unknown')
        with self.assertRaises(NotImplementedError):
            b._call('https://data/v2/unknown')
        # Cancel looks up symbol from venue.open_orders() when not in ORDERS_FILE
        cancelled = []
        v.cancel = lambda oid, sym=None: cancelled.append((oid, sym))
        b.cancel('oid-open-1')
        self.assertEqual(cancelled, [('oid-open-1', 'BTC/USDT')])
        # Notional order with missing ask raises ValueError
        v.quote = lambda sym: Quote(sym, bid=100.0, ask=None, last=100.0, ts=None)
        with mock.patch.dict(os.environ, {'BYBIT_SPOT_TRADE': '1'}):
            with self.assertRaisesRegex(ValueError, 'no ask'):
                b.order({'symbol': 'BTC/USD', 'side': 'buy', 'notional': 100.0, 'client_order_id': 'c-no-ask'})
        # _account prunes equity history beyond 60 days, and _orders_book skips corrupt JSON lines
        (Path(tmp.name) / EQUITY_FILE).write_text(json.dumps({f'2026-01-{d:02d}': 1000.0 + d for d in range(1, 32)}
                                                             | {f'2026-02-{d:02d}': 2000.0 + d for d in range(1, 30)}
                                                             | {'2026-03-01': 3001.0, '2026-03-02': 3002.0}))
        b.get('/v2/account')
        self.assertEqual(len(b._equity_book()), 60)
        (Path(tmp.name) / ORDERS_FILE).write_text('not-json\n' + json.dumps({'client_order_id': 'c1', 'symbol': 'BTC/USDT'}) + '\n')
        self.assertEqual(len(b._orders_book()), 1)


class HashedClientIds(unittest.TestCase):
    """#2263: a venue that hashes the trader's ``lab-…`` ids (OKX: letters and digits only; Bybit: a stop's id is over 36
    characters) answers lookups and order lists in the trader's own ids, and a lost stop limit is re-sent as market."""

    STOP = 'lab-stop-20261024T0800Z-crypto-trend-BTCUSD'

    def setUp(self):
        from lab.venues import make_client_id
        from lab.venues.ccxt_venue import CLIENT_ID
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.venue = FakeSpotVenue()
        self.venue.id = 'okx'
        self.venue.client_id = lambda seed=None: make_client_id(seed, *CLIENT_ID['okx'])
        place = self.venue.place

        def resting(req):  # a limit rests on the book
            o = place(req)
            if req.type == 'limit':
                o = Order(id=o.id, client_id=o.client_id, symbol=o.symbol, side=o.side, status='open', qty=o.qty,
                          filled_qty=0.0, type='limit', ts=o.ts)
                self.venue.orders[req.client_id] = o
            return o
        self.venue.place = resting
        self.b = VenueBroker(self.venue, Path(self.tmp.name))
        for p in (mock.patch.dict(os.environ, {'OKX_SPOT_TRADE': '1'}), mock.patch.object(live, 'STATE_DIR', Path(self.tmp.name))):
            p.start()
            self.addCleanup(p.stop)

    def test_lookups_and_open_orders_read_the_traders_own_ids(self):
        sent = self.b.order({'symbol': 'BTC/USD', 'side': 'buy', 'type': 'limit', 'time_in_force': 'gtc', 'qty': '0.01',
                             'limit_price': '99000', 'client_order_id': 'lab-2026-10-24-crypto-0010-BTCUSD'})
        venue_id = self.venue.requests[0].client_id
        self.assertTrue(venue_id.startswith('lab') and '-' not in venue_id)  # the venue holds a hash
        self.assertEqual(sent['client_order_id'], 'lab-2026-10-24-crypto-0010-BTCUSD')
        found = self.b.get('/v2/orders:by_client_order_id?client_order_id=lab-2026-10-24-crypto-0010-BTCUSD')
        self.assertEqual((found['id'], found['status']), ('o1', 'open'))
        listed = self.b.get('/v2/orders?status=open&limit=200')
        self.assertEqual([o['client_order_id'] for o in listed], ['lab-2026-10-24-crypto-0010-BTCUSD'])
        # the crypto retry's open-order read (#2183 (a)) sees the earlier attempt's order on this venue too
        still_open, error = live._session_open_orders(self.b, '2026-10-24-crypto')
        self.assertEqual((sorted(still_open), error), (['BTC/USD'], None))

    def _journal(self, at):
        return {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 10_000.0}, 'marks': {'BTC/USD': 100_000.0}}},
                'exits': {'crypto-trend': {'BTC/USD': {
                    'entry_price': 110_000.0, 'entry_date': '2026-10-20', 'entry_atr': 2500.0, 'running_high': 112_000.0,
                    'atr': 2500.0, 'blocked': True,
                    'exit_order': {'client_order_id': self.STOP, 'type': 'limit', 'at': at.isoformat(), 'qty': '0.1'}}}}}

    def _resting_stop(self):
        from datetime import datetime, timezone
        at = datetime(2026, 10, 24, 8, 0, tzinfo=timezone.utc)
        self.b.order({'symbol': 'BTC/USD', 'side': 'sell', 'type': 'limit', 'time_in_force': 'gtc', 'qty': '0.1',
                      'limit_price': '98500', 'client_order_id': self.STOP})
        return at, self._journal(at)

    def _state(self):
        import json
        return json.loads((Path(self.tmp.name) / 'state.json').read_text())['exits']['crypto-trend']['BTC/USD']['exit_order']

    def test_a_resting_stop_limit_under_its_hashed_id_is_waited_on(self):
        from datetime import timedelta
        at, j = self._resting_stop()
        self.assertEqual(live.check_intraday_stops(self.b, j, at + timedelta(minutes=1), execute=True), [])
        self.assertEqual(len(self.venue.requests), 1)  # found under the venue's hash: never sold twice
        self.assertNotIn('missing_since', j['exits']['crypto-trend']['BTC/USD']['exit_order'])

    def test_a_first_miss_waits_and_sends_nothing(self):
        """(a) one lookup that finds nothing proves nothing on a ccxt venue (a fill can lag its lists): no sell, and the
        first miss is kept in state.json so a restart does not reset the wait."""
        from datetime import timedelta
        at, j = self._resting_stop()
        self.venue.orders.clear()
        self.assertEqual(live.check_intraday_stops(self.b, j, at + timedelta(minutes=2), execute=True), [])
        self.assertEqual(live.check_intraday_stops(self.b, j, at + timedelta(minutes=16), execute=True), [])  # 14 min
        self.assertEqual(len(self.venue.requests), 1)
        self.assertEqual(self._state()['missing_since'], (at + timedelta(minutes=2)).isoformat())

    def test_a_miss_that_lasts_past_stale_order_sends_the_rest_once(self):
        """(b) still missing STALE_ORDER after the first miss: the rest goes out as market, once."""
        from datetime import timedelta
        at, j = self._resting_stop()
        self.venue.orders.clear()
        live.check_intraday_stops(self.b, j, at + timedelta(minutes=2), execute=True)
        missed = at + timedelta(minutes=2) + live.STALE_ORDER
        resent = live.check_intraday_stops(self.b, j, missed, execute=True)
        self.assertEqual(len(resent), 1)
        self.assertIn(f'{self.STOP} not_found: market for the rest', resent[0]['fallback'])
        req = self.venue.requests[-1]
        self.assertEqual((len(self.venue.requests), req.side, req.type, req.qty), (2, 'sell', 'market', 0.1))
        self.assertEqual(self._state()['after_status'], 'not_found')
        self.assertEqual(live.check_intraday_stops(self.b, j, missed + timedelta(minutes=1), execute=True), [])
        self.assertEqual(len(self.venue.requests), 2)  # the market re-send is found: followed no further

    def _minute(self, at):
        """One minute of ``live.run``: the journal reloaded from state.json, as every run does."""
        return live.check_intraday_stops(self.b, live._journal(), at, execute=True)

    def _saved_stop(self):
        at, j = self._resting_stop()
        live._save(j)
        return at

    def test_a_miss_then_filled_drops_the_stop_without_a_sell(self):
        """(c) missing once, then listed as filled (the venue's lists caught up): the record is dropped and saved, so
        after a reload nothing is sold, even once the filled order has left the venue's recent lists."""
        from datetime import timedelta
        at = self._saved_stop()
        kept = dict(self.venue.orders)
        self.venue.orders.clear()
        self.assertEqual(self._minute(at + timedelta(minutes=2)), [])
        (cid, o), = kept.items()
        self.venue.orders[cid] = Order(id=o.id, client_id=o.client_id, symbol=o.symbol, side=o.side, status='filled',
                                       qty=o.qty, filled_qty=o.qty, avg_price=98_500.0, type='limit', ts=o.ts)
        self.assertEqual(self._minute(at + timedelta(minutes=30)), [])
        self.assertNotIn('exit_order', live._journal()['exits']['crypto-trend']['BTC/USD'])
        self.venue.orders.clear()  # the fill ages out of the venue's last 50 closed orders
        self.assertEqual(self._minute(at + timedelta(minutes=31)), [])
        self.assertEqual(self._minute(at + timedelta(minutes=60)), [])
        self.assertEqual(len(self.venue.requests), 1)

    def test_a_miss_cleared_by_a_found_order_is_saved_and_the_wait_restarts(self):
        """Risk review of debfdb51: a found order cleared ``missing_since`` only in memory, so after a reload one later
        miss counted from the first and sold at once. Miss, found open, miss: no sell, and a fresh first miss."""
        from datetime import timedelta
        at = self._saved_stop()
        kept = dict(self.venue.orders)
        self.venue.orders.clear()
        self.assertEqual(self._minute(at + timedelta(minutes=2)), [])
        self.venue.orders.update(kept)  # found again, still open
        self.assertEqual(self._minute(at + timedelta(minutes=3)), [])
        self.assertNotIn('missing_since', self._state())
        self.venue.orders.clear()
        again = at + timedelta(minutes=2) + live.STALE_ORDER + timedelta(minutes=1)
        self.assertEqual(self._minute(again), [])
        self.assertEqual(len(self.venue.requests), 1)
        self.assertEqual(self._state()['missing_since'], again.isoformat())

    def test_a_missing_stop_with_nothing_left_to_sell_is_dropped_and_saved(self):
        """Audit (#2263): a record dropped because the account holds none of the coin is saved, so a reload does not
        bring it back to sell a later position."""
        from datetime import timedelta
        at = self._saved_stop()
        self.venue.orders.clear()
        self._minute(at + timedelta(minutes=2))
        self.venue.held = {}
        self.assertEqual(self._minute(at + timedelta(minutes=2) + live.STALE_ORDER), [])
        self.assertNotIn('exit_order', live._journal()['exits']['crypto-trend']['BTC/USD'])
        self.venue.held = {'BTC/USDT': 0.5}  # a later buy
        self.assertEqual(self._minute(at + timedelta(minutes=40)), [])
        self.assertEqual(len(self.venue.requests), 1)

    def test_a_raise_on_a_later_stop_still_saves_the_records_followed_before_it(self):
        """#2330: crypto-trend's limit is filled (its record is dropped); crypto-trend-basket's was cancelled and its
        market re-send raises in the ceiling guard. The drop is saved anyway, so a reload does not bring it back."""
        from datetime import timedelta
        at, j = self._resting_stop()
        other = 'lab-stop-20261024T0800Z-crypto-trend-basket-BTCUSD'
        self.b.order({'symbol': 'BTC/USD', 'side': 'sell', 'type': 'limit', 'time_in_force': 'gtc', 'qty': '0.05',
                      'limit_price': '98500', 'client_order_id': other})
        for vid, o in list(self.venue.orders.items()):
            self.venue.orders[vid] = Order(id=o.id, client_id=o.client_id, symbol=o.symbol, side=o.side, type='limit',
                                           status='filled' if o.qty == 0.1 else 'canceled', qty=o.qty,
                                           filled_qty=o.qty if o.qty == 0.1 else 0.0, ts=o.ts)
        j['exits']['crypto-trend-basket'] = {'BTC/USD': {**j['exits']['crypto-trend']['BTC/USD'], 'exit_order': {
            'client_order_id': other, 'type': 'limit', 'at': at.isoformat(), 'qty': '0.05'}}}
        live._save(j)
        with mock.patch.object(live, '_ceiling_check', side_effect=RuntimeError('guard failed')), \
                self.assertRaises(RuntimeError):
            self._minute(at + timedelta(minutes=1))
        exits = live._journal()['exits']
        self.assertNotIn('exit_order', exits['crypto-trend']['BTC/USD'])
        self.assertEqual(exits['crypto-trend-basket']['BTC/USD']['exit_order']['client_order_id'], other)  # retried next minute
        self.assertEqual(len(self.venue.requests), 2)

    def test_a_raise_on_a_later_stop_still_saves_a_market_re_send_before_it(self):
        """#2330: crypto-trend's cancelled limit is re-sent as market; the next record's re-send raises in the ceiling
        guard. The first re-send is saved, so the next minute follows it instead of selling the rest a second time."""
        from datetime import timedelta
        at, j = self._resting_stop()
        other = 'lab-stop-20261024T0800Z-crypto-trend-basket-BTCUSD'
        self.b.order({'symbol': 'BTC/USD', 'side': 'sell', 'type': 'limit', 'time_in_force': 'gtc', 'qty': '0.05',
                      'limit_price': '98500', 'client_order_id': other})
        for vid, o in list(self.venue.orders.items()):
            self.venue.orders[vid] = Order(id=o.id, client_id=o.client_id, symbol=o.symbol, side=o.side, type='limit',
                                           status='canceled', qty=o.qty, filled_qty=0.0, ts=o.ts)
        j['exits']['crypto-trend-basket'] = {'BTC/USD': {**j['exits']['crypto-trend']['BTC/USD'], 'exit_order': {
            'client_order_id': other, 'type': 'limit', 'at': at.isoformat(), 'qty': '0.05'}}}
        live._save(j)
        ceiling = live._ceiling_check
        calls = []

        def guard(*a, **kw):
            calls.append(a)
            if len(calls) > 1:
                raise RuntimeError('guard failed')
            return ceiling(*a, **kw)
        with mock.patch.object(live, '_ceiling_check', guard), self.assertRaises(RuntimeError):
            self._minute(at + timedelta(minutes=1))
        self.assertEqual(len(self.venue.requests), 3)  # the two limits, then crypto-trend's market re-send
        self.assertEqual(self._state()['after'], self.STOP)
        resent = self._minute(at + timedelta(minutes=2))  # crypto-trend's re-send is followed, not repeated
        self.assertEqual([r['sleeve'] for r in resent], ['crypto-trend-basket'])
        self.assertEqual(len(self.venue.requests), 4)

if __name__ == '__main__':
    unittest.main()
