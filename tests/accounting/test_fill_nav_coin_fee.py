"""A crypto buy whose fee the venue takes in the coin is booked net of that fee (#1919). Offline: fake brokers only.

Alpaca takes its 25 bp buy fee in the coin (a CFEE activity with a negative coin ``qty``); Bybit spot takes 10 bp in
the coin (``Fill.fee_currency`` is the base). The account then holds the net quantity, and a full exit sells that net
quantity, so a fill book that booked the gross buy kept the fee coins as a ghost (0.513216337 ADA on production) that
``_overclaimed`` flagged on every later valuation."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab.accounting import fill_nav
from lab.venues.broker_shape import VenueBroker
from tests.accounting.test_fill_nav import Broker, marks, send, sleeve, sync, value
from tests.test_venue_broker import FakeSpotVenue

ADA, PX = 'ADA/USD', 0.5
COINS = 0.513216337            # the production ghost: 25 bp of the sleeve's gross ADA buys
GROSS = COINS / 25e-4          # 205.2865348 ADA bought gross
NET = GROSS - COINS            # what the account holds


def cfee_coins(aid, oid, coins, price=PX, symbol='ADAUSD'):
    """A CFEE as Alpaca reports a buy's fee: coins taken (negative ``qty``) at a price, no cash moved."""
    return {'id': aid, 'activity_type': 'CFEE', 'order_id': oid, 'symbol': symbol, 'qty': repr(-coins),
            'price': repr(price), 'net_amount': '0'}


class AlpacaCoinFee(unittest.TestCase):
    def setUp(self):
        self.c = sleeve('c', universe=(ADA,))
        self.j = {'sleeves': {}}
        value(self.j, self.c, marks(**{ADA: PX}), capital=1000, kind='crypto')  # an empty book, incepted
        self.j['sleeves']['c'] = {'kind': 'crypto', 'notional': {ADA: GROSS * PX}}

    def buy(self, activities):
        send(self.j, 'b1', ADA, 'buy', GROSS * PX, kind='crypto', price=PX)
        self.broker = Broker(activities=activities)
        self.broker.fill('b1', GROSS, PX, oid='o1')
        sync(self.broker, self.j)

    def sell(self, qty, keep=0.0):
        self.j['sleeves']['c']['notional'] = {ADA: keep * PX} if keep else {}
        send(self.j, 's1', ADA, 'sell', qty * PX, kind='crypto', price=PX)
        self.broker.fill('s1', qty, PX, oid='o2')  # a sell's fee is cash (USD): no coin leaves the holding
        sync(self.broker, self.j)

    def book(self):
        return self.j['fill_book']['sleeves']['c']['qty']

    def test_reported_coin_fee_then_full_exit_leaves_the_book_empty(self):
        self.buy([cfee_coins('a1', 'o1', COINS)])
        self.assertAlmostEqual(self.book()[ADA], NET, places=9)
        self.sell(NET)  # live sizes a crypto exit from the account's (net) quantity
        self.assertNotIn(ADA, self.book())
        self.assertEqual(fill_nav._overclaimed(self.j['fill_book'], 'crypto', {ADA: 0.0}, {}), [])
        out = value(self.j, self.c, marks(**{ADA: PX}), capital=1000, kind='crypto', run='r3', account={})
        self.assertNotEqual(out['fill_status'], 'unavailable', out.get('fill_reason'))

    def test_full_exit_then_epoch_is_not_refused(self):
        """Risk note on #2174: ``epoch`` refuses a book holding more than 1e-12 of a coin; net booking makes a full
        exit truly flat, so the switch tool runs."""
        from types import SimpleNamespace

        from lab.trading import live, switch_crypto_venue as sw
        self.buy([cfee_coins('a1', 'o1', COINS)])
        self.sell(NET)
        exp = SimpleNamespace(name='c', universe=[ADA], allocation=0.1, tier='promoted', strategy='x', fixed={})
        with mock.patch.object(live, 'passing', return_value=[exp]), mock.patch.object(live, 'is_crypto', return_value=True):
            out = sw.start_venue_epoch(self.j, 'bybit', execute=False)
        self.assertEqual((out['status'], out['epochs']), ('ok', ['c']), out.get('detail'))

    def test_partial_exit_book_matches_the_account(self):
        self.buy([cfee_coins('a1', 'o1', COINS)])
        sold = NET * 0.76  # 76%: today's code over-claimed from here (book 49.66 vs account 49.15)
        self.sell(sold, keep=NET - sold)
        self.assertAlmostEqual(self.book()[ADA], NET - sold, places=9)
        account = {ADA: NET - sold}
        self.assertEqual(fill_nav._overclaimed(self.j['fill_book'], 'crypto', self.book(), account), [])
        out = value(self.j, self.c, marks(**{ADA: PX}), capital=1000, kind='crypto', run='r3', account=account)
        self.assertNotEqual(out['fill_status'], 'unavailable', out.get('fill_reason'))

    def test_unreported_fee_nets_the_schedule_in_coin(self):
        self.buy(None)  # activities unreadable: the 25 bp schedule, labelled
        self.assertAlmostEqual(self.book()[ADA], GROSS * (1 - 25e-4), places=9)
        self.assertEqual(self.j['fill_book']['settled'][-1]['fee_basis'], 'schedule 25 bp')
        self.sell(GROSS * (1 - 25e-4))
        self.assertNotIn(ADA, self.book())

    def test_the_coin_fee_is_charged_once(self):
        """Cash paid GROSS x 0.5, coins held NET: at a 0.6 close the sleeve earned NET x 0.6 - GROSS x 0.5. Netting the
        quantity and also charging the fee's USD value on top of the net cost would count it twice."""
        self.buy([cfee_coins('a1', 'o1', COINS)])
        out = value(self.j, self.c, marks(**{ADA: 0.6}), capital=1000, kind='crypto', run='r2', account={ADA: NET})
        self.assertAlmostEqual(out['fill_nav'], 1 + (NET * 0.6 - GROSS * PX) / 1000, places=12)
        settled = self.j['fill_book']['settled'][-1]
        self.assertAlmostEqual(settled['fee'], COINS * PX, places=12)  # the fee's value at the fill, charged once
        self.assertAlmostEqual(settled['fee_coins'], COINS, places=12)  # and the coins it took, named

    def test_cash_fee_on_a_buy_takes_no_coin(self):
        self.buy([{'id': 'a1', 'activity_type': 'FEE', 'order_id': 'o1', 'net_amount': '-0.25'}])
        self.assertAlmostEqual(self.book()[ADA], GROSS, places=9)
        self.assertAlmostEqual(self.j['fill_book']['settled'][-1]['fee'], 0.25)


class BybitCoinFee(unittest.TestCase):
    """End to end through the Alpaca-shaped broker over a spot venue: Bybit's 10 bp buy fee in BTC."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {'BYBIT_SPOT_TRADE': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.venue = FakeSpotVenue()
        self.b = VenueBroker(self.venue, Path(self.tmp.name))
        self.c = sleeve('c', universe=('BTC/USD',))
        self.j = {'sleeves': {}}
        value(self.j, self.c, marks(**{'BTC/USD': 100_000}), capital=10_000, kind='crypto')
        self.j['sleeves']['c'] = {'kind': 'crypto', 'notional': {'BTC/USD': 1000.0}}

    def order(self, cid, side, **size):
        self.b.order({'symbol': 'BTC/USD', 'side': side, 'type': 'market', 'time_in_force': 'gtc', 'client_order_id': cid,
                      **{k: repr(v) for k, v in size.items()}})

    def test_coin_fee_then_full_exit_leaves_the_book_empty(self):
        send(self.j, 'b1', 'BTC/USD', 'buy', 1000.0, kind='crypto', price=100_010.0)
        self.order('b1', 'buy', notional=1000.0)
        gross = self.venue.requests[0].qty
        sync(self.b, self.j)
        book = self.j['fill_book']['sleeves']['c']['qty']
        self.assertAlmostEqual(book['BTC/USD'], gross * (1 - 0.001), places=12)  # FakeSpotVenue: 0.1% of the qty in BTC
        self.assertEqual(self.j['fill_book']['settled'][-1]['fee_basis'], 'reported')
        net = book['BTC/USD']
        self.j['sleeves']['c']['notional'] = {}
        send(self.j, 's1', 'BTC/USD', 'sell', net * 99_990.0, kind='crypto', price=99_990.0)
        self.order('s1', 'sell', qty=net)
        sync(self.b, self.j)
        self.assertNotIn('BTC/USD', self.j['fill_book']['sleeves']['c']['qty'])

    def test_unreported_fee_nets_the_venue_schedule(self):
        self.assertEqual(self.b.crypto_fee_bps, None)  # the fake venue has no fee model: the broker says so
        self.venue.fee_model = lambda symbol=None: mock.Mock(taker_bps=10.0)
        self.assertEqual(self.b.crypto_fee_bps, 10.0)
        send(self.j, 'b1', 'BTC/USD', 'buy', 1000.0, kind='crypto', price=100_010.0)
        self.order('b1', 'buy', notional=1000.0)
        self.venue.fill_rows.clear()  # the venue reports no fill row for the order
        gross = self.venue.requests[0].qty
        sync(self.b, self.j)
        self.assertAlmostEqual(self.j['fill_book']['sleeves']['c']['qty']['BTC/USD'], gross * (1 - 10e-4), places=12)
        self.assertEqual(self.j['fill_book']['settled'][-1]['fee_basis'], 'schedule 10 bp')


class BybitHashedStop(unittest.TestCase):
    """#2421: a stop id (``lab-stop-…``, 43 characters) is over Bybit's 36, so the venue holds its hash. A stop sent
    before #2263 left an order-book record with the hash and no ``seed``, so the order row reports the hash and the
    fill book (keyed by the trader's id) read it as "not in the order list" until it expired, its fill never counted."""

    STOP = 'lab-stop-20261108T2155Z-crypto-trend-ETHUSD'

    def setUp(self):
        import json
        from lab.venues import Order, make_client_id
        from lab.venues.ccxt_venue import CLIENT_ID
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.venue = FakeSpotVenue()
        self.venue.client_id = lambda seed=None: make_client_id(seed, *CLIENT_ID['bybit'])
        self.b = VenueBroker(self.venue, Path(self.tmp.name))
        self.c = sleeve('crypto-trend', universe=('ETH/USD',))
        self.j = {'sleeves': {}}
        value(self.j, self.c, marks(**{'ETH/USD': 3_000}), capital=10_000, kind='crypto')
        self.j['fill_book']['sleeves']['crypto-trend']['qty'] = {'ETH/USD': 2.8277}
        self.hashed = self.venue.client_id(self.STOP)
        self.assertNotEqual(self.hashed, self.STOP)
        at = '2026-09-24T14:00:01+00:00'  # the order book exactly as the pre-#2263 broker wrote it: no seed
        lines = [{'client_order_id': self.hashed, 'symbol': 'ETH/USDT', 'at': at},
                 {'client_order_id': self.hashed, 'symbol': 'ETH/USDT', 'at': at, 'order_id': 'o9'}]
        (Path(self.tmp.name) / 'venue_orders.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in lines))
        self.venue.orders[self.hashed] = Order(id='o9', client_id=self.hashed, symbol='ETH/USDT', side='sell', status='filled',
                                               qty=2.8225, filled_qty=2.8225, avg_price=3_100.0, type='market', ts=at)
        send(self.j, self.STOP, 'ETH/USD', 'sell', 2.8225 * 3_100.0, kind='crypto', price=3_100.0)

    def test_the_venues_fill_settles_the_stop(self):
        out = sync(self.b, self.j)
        self.assertEqual(out['unreconciled'], {})
        fb = self.j['fill_book']
        self.assertNotIn(self.STOP, fb['pending'])
        last = fb['settled'][-1]
        self.assertEqual((last['order'], last['status'], last['filled'], last['price']), (self.STOP, 'filled', 2.8225, 3_100.0))
        self.assertAlmostEqual(fb['sleeves']['crypto-trend']['qty'].get('ETH/USD', 0.0), 2.8277 - 2.8225, places=9)

    def test_an_order_the_venue_lacks_is_still_reported_missing(self):
        self.venue.orders.clear()
        out = sync(self.b, self.j)
        self.assertEqual(out['unreconciled'], {'crypto-trend': f'order {self.STOP} not in the order list'})
        self.assertIn(self.STOP, self.j['fill_book']['pending'])


if __name__ == '__main__':
    unittest.main()
