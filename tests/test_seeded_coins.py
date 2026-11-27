"""A seeded demo venue's coins nobody bought are not sold (Bybit demo credits BTC and others).

Only the SELL decision of ``_plan_crypto`` changes: a held coin with no sleeve target that the journal never held, on a
seeded venue, is skipped, logged and reported. Positions, buys and sizing keep today's inputs, so these tests run the
real planner over several sessions (the risk review's findings): entry, settle, next session buys once; a lost fill
book never re-buys; an exit sells what the bot holds; an unreadable journal fails closed.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from tests.test_session_rejections import Clock

T0 = pd.Timestamp('2026-11-03T00:10:00+00:00').to_pydatetime()
PX = 76_500.0


class Account:
    """One Bybit-shaped account: ``coins`` held (BTC includes a 0.871 seed), a settled buy adds to it."""

    def __init__(self, coins):
        self.coins, self.sent = dict(coins), []

    def get(self, path):
        if path == '/v2/account':
            return {'equity': '100000'}
        if path == '/v2/positions':
            return [{'symbol': f'{c}USD', 'asset_class': 'crypto', 'qty': repr(q), 'qty_available': repr(q),
                     'market_value': repr(q * PX)} for c, q in self.coins.items() if q]
        if path.startswith('/v2/orders?') or path.startswith('/v2/account/activities'):
            return []
        raise AssertionError(path)

    def _call(self, url, method='GET', body=None):
        return {'trades': {}}

    def order(self, body):
        self.sent.append(body)
        coin = body['symbol'].split('/')[0]
        if body['side'] == 'buy':
            self.coins[coin] = self.coins.get(coin, 0.0) + float(body['notional']) / PX
        else:
            self.coins[coin] -= float(body['qty'])
        return {'id': f'oid-{len(self.sent)}', 'status': 'accepted'}


def session(api, journal, weight, day, venue='bybit'):
    exp = SimpleNamespace(name='basket', universe=['ETH/USD'], allocation=0.1, tier='promoted', strategy='x', fixed={})
    panel = {'close': pd.DataFrame({'ETH/USD': [PX]}, index=pd.to_datetime(['2026-11-02']))}
    with patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'is_crypto', return_value=True), \
            patch.object(live, '_killed', return_value=False), patch.object(live, 'CRYPTO_VENUE', venue), \
            patch.object(live, 'sleeve_targets', return_value={'ETH/USD': weight}), patch.object(live, 'explain', return_value={}), \
            patch.object(live.exits, 'rule_for', return_value=None), patch.object(live, 'crypto_buy_holds', return_value={}), \
            patch.object(live.data, 'panel', return_value=panel), patch.object(live, 'coinbase_mid', side_effect=OSError('offline')), \
            patch.object(live, '_capture_now', Clock()), patch.object(live, '_fill_sync', return_value=None), \
            patch.object(live, 'stale_quotes', return_value={}), patch.object(live, 'latest_crypto_trades', return_value={}):
        return live._plan_crypto(api, journal, T0 + pd.Timedelta(days=day).to_pytimedelta(), f'2026-11-0{3 + day}-crypto', True)


def journal(**kw):
    return {'runs': [], 'sleeves': {}, 'fill_book': {'sleeves': {}, 'pending': {}, 'outbox': []}, **kw}


class SeedSaleSkipped(unittest.TestCase):
    def test_a_seeded_coin_no_sleeve_targets_and_the_journal_never_held_is_not_sold(self):
        api, j = Account({'BTC': 0.871}), journal()
        report = session(api, j, 0.0, 0)
        self.assertEqual(api.sent, [])
        self.assertEqual(report['orders'], [])
        self.assertEqual(report['seed_sales_skipped']['BTC/USD']['qty'], 0.871)
        self.assertIn('never held', report['seed_sales_skipped']['BTC/USD']['reason'])

    def test_the_skip_repeats_every_session_and_a_skip_note_is_not_ownership(self):
        api, j = Account({'BTC': 0.871}), journal()
        for day in range(3):
            report = session(api, j, 0.0, day)
            j['runs'].append(report)  # the session stores its report: the skip note must not make the coin "held"
            self.assertEqual((api.sent, list(report['seed_sales_skipped'])), ([], ['BTC/USD']))

    def test_other_venues_and_alpaca_keep_selling_it(self):
        for venue in ('alpaca', 'binance'):
            report = session(Account({'BTC': 0.871}), journal(), 0.0, 0, venue)
            self.assertEqual([o['symbol'] for o in report['orders']], ['BTC/USD'], venue)

    def test_a_journal_coin_sells_normally_including_one_a_paused_sleeve_left(self):
        j = journal(fill_book={'sleeves': {'basket': {'kind': 'crypto', 'qty': {'BTC/USD': 0.1}, 'trades': []}}, 'pending': {}, 'outbox': []})
        api = Account({'BTC': 0.971})
        report = session(api, j, 0.0, 0)
        self.assertEqual([(o['symbol'], o['side']) for o in report['orders']], [('BTC/USD', 'sell')])
        self.assertNotIn('seed_sales_skipped', report)

    def test_an_order_in_a_past_session_counts_as_held_even_with_no_fill_book(self):
        j = journal(runs=[{'orders': [{'symbol': 'BTC/USD', 'side': 'buy', 'result': 'accepted'}]}])  # the book was lost, the run record was not
        report = session(Account({'BTC': 0.2}), j, 0.0, 0)
        self.assertEqual([o['side'] for o in report['orders']], ['sell'])

    def test_a_ceiling_withheld_sale_row_in_runs_is_not_ownership(self):
        withheld = {'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'qty': '0.871',
                    'result': 'withheld: $66,700 (qty x last) is over the $25,000 per-order ceiling (MAX_ORDER_NOTIONAL_USD)',
                    'ceiling': {'checked': True, 'withheld': True, 'limit': 25000.0}}
        planned_buy = {'symbol': 'BTC/USD', 'side': 'buy', 'notional': '500.00'}  # a plan's order: no result
        failed_buy = {'symbol': 'BTC/USD', 'side': 'buy', 'notional': '500.00', 'result': 'error: HTTP Error 403'}
        j = journal(runs=[{'orders': [withheld]}, {'orders': [planned_buy, failed_buy]}])
        api = Account({'BTC': 0.871})
        report = session(api, j, 0.0, 0)
        self.assertEqual((api.sent, report['orders']), ([], []))  # still skipped: the production journal's rows
        sent_buy = {**planned_buy, 'result': 'accepted'}
        report = session(Account({'BTC': 0.871}), journal(runs=[{'orders': [withheld, sent_buy]}]), 0.0, 0)
        self.assertEqual([o['side'] for o in report['orders']], ['sell'])  # a buy that went out is ownership

    def test_pre_switch_alpaca_records_and_stopped_model_exit_do_not_make_bybit_seed_owned(self):
        # Production state.json after the 2026-10-28 switch (#1758): Alpaca crypto buys (session=='crypto', venue None),
        # Alpaca dust (< QTY_TOL) and marks in fill_book, a stopped model exit entry and its stop sell in pending.
        j = journal(
            runs=[{'id': '2026-10-23-crypto', 'session': 'crypto',
                   'orders': [{'symbol': 'BTC/USD', 'side': 'buy', 'notional': '1200.00', 'result': 'pending_new'}]},
                  {'id': '2026-11-04-crypto', 'session': 'crypto', 'venue': 'bybit',
                   'orders': [{'symbol': 'BTC/USD', 'side': 'sell', 'qty': '0.87121534',
                               'result': 'withheld: $67,536 (qty x price) is over the $25,000 per-order ceiling'}]}],
            exits={'crypto-trend': {'BTC/USD': {'entry_price': 80909.77, 'entry_date': '2026-10-27',
                                                'entry_atr': 2019.39, 'running_high': 81343.5, 'atr': 2041.08,
                                                'blocked': True, 'blocked_at': '2026-10-30T00:23:19+00:00'}}},
            fill_book={'sleeves': {'crypto-trend': {'kind': 'crypto', 'qty': {'BTC/USD': 3.597e-06},
                                                    'marks': {'BTC/USD': 77991.89}, 'trades': [], 'seeded': True},
                                   'basket': {'kind': 'crypto', 'qty': {}, 'marks': {'BTC/USD': 81754.45},
                                              'trades': [{'symbol': 'BTC/USD', 'qty': -0.00799, 'price': 81726.18,
                                                          'fee': 1.35, 'fee_basis': 'schedule 25 bp',
                                                          'order': 'lab-2026-10-09-crypto-0011-BTCUSD'}]}},
                       'pending': {'lab-stop-20261030T0023Z-crypto-trend-BTCUSD': {
                           'symbol': 'BTC/USD', 'side': 'sell', 'kind': 'crypto',
                           'submitted_at': '2026-10-30T00:23:19+00:00', 'split': {'crypto-trend': 1.0}}},
                       'settled': [{'order': 'lab-2026-10-23-crypto-0011-BTCUSD', 'symbol': 'BTC/USD',
                                    'status': 'filled', 'filled': 0.015, 'price': 80100.0,
                                    'fee': 3.0, 'fee_basis': 'schedule 25 bp'}],
                       'outbox': []},
        )
        api = Account({'BTC': 0.87121534})
        report = session(api, j, 0.0, 0)
        self.assertEqual((api.sent, report['orders']), ([], []))
        self.assertAlmostEqual(report['seed_sales_skipped']['BTC/USD']['qty'], 0.87121534)

    def test_an_unreadable_journal_fails_closed(self):
        j = journal(runs=[None])  # not a mapping: the check cannot read it
        api = Account({'BTC': 0.871})
        report = session(api, j, 0.0, 0)
        self.assertEqual(api.sent, [])
        self.assertIn('unreadable', report['seed_sales_skipped']['BTC/USD']['reason'])


class MultiSession(unittest.TestCase):
    """Buys, sizing and positions are today's: the entry buys once, the next sessions do not buy again, an exit sells."""

    def test_entry_then_settle_then_next_session_buys_once(self):
        api, j = Account({'BTC': 0.871}), journal()
        buys = []
        for day in range(4):
            report = session(api, j, 1.0, day)
            j['runs'].append(report)
            buys += [o for o in report['orders'] if o['side'] == 'buy']
        self.assertEqual(len(buys), 1)  # day 0 only: the account row (balance of ETH) satisfies the target afterwards
        self.assertAlmostEqual(api.coins['ETH'] * PX, 10_000.0, delta=1.0)
        self.assertEqual(api.coins['BTC'], 0.871)  # the seed untouched

    def test_a_lost_fill_book_does_not_rebuy_a_target_the_account_holds(self):
        api, j = Account({'BTC': 0.871, 'ETH': 10_000.0 / PX}), journal()  # fill book empty, coin already held
        for day in range(3):
            report = session(api, j, 1.0, day)
            self.assertEqual(report['orders'], [])
        self.assertEqual(api.sent, [])

    def test_an_exit_sells_what_the_bot_holds_and_not_the_seed(self):
        api, j = Account({'BTC': 0.871}), journal()
        j['runs'].append(session(api, j, 1.0, 0))  # entry
        self.assertGreater(api.coins['ETH'], 0)
        j['fill_book']['sleeves']['basket'] = {'kind': 'crypto', 'qty': {'ETH/USD': api.coins['ETH']}, 'trades': []}
        j['sleeves'] = {}
        report = session(api, j, 0.0, 1)  # the target is gone (a kill, pause or stop-out)
        self.assertEqual([(o['symbol'], o['side']) for o in report['orders']], [('ETH/USD', 'sell')])
        self.assertAlmostEqual(api.coins['ETH'], 0.0, places=6)
        self.assertEqual(api.coins['BTC'], 0.871)
        self.assertEqual(session(api, j, 0.0, 2)['orders'], [])


if __name__ == '__main__':
    unittest.main()
