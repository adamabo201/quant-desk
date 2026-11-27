"""Unknown listed demo-perps exposure must not authorize new exposure on another coin.

Pure plans plus the existing recorded-HTTP OKX harness; no account or network access.
Known reserves retain the existing hedge sizing. Unknown ones retain reductions and
settlement unwinds, but cannot open, grow or cross zero into a new position.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from lab.trading import perps
from tests.trading.test_perps import BOOKS, INSTRUMENTS, book
from tests.trading.test_perps_minors import _Minors, held


class UnknownHeldExposure(unittest.TestCase):
    def rows(self, exposure=None, mirror=None, holdings=None, **kwargs):
        positions = {'ETH-USD': -3.0, **(holdings or {})}
        books = {p: b for p, b in BOOKS.items() if p != 'ETH-USD'}
        return {r['product']: r for r in perps.plan(
            exposure or {}, mirror or {}, positions, INSTRUMENTS, books,
            5000, whole=True, **kwargs)}

    def assert_reduction(self, row, side, count):
        self.assertEqual((row['side'], row['count'], row['reduce_only'], row['status']),
                         (side, count, True, 'planned'))

    def test_missing_price_blocks_new_hedge_and_hedge_growth(self):
        for have in (0.0, -2.0):
            with self.subTest(held=have):
                rows = self.rows({'BTC-USD': 0.05}, holdings={'BTC-USD': have})
                self.assertEqual(rows['BTC-USD']['side'], 'hold')
                self.assertIn('ETH-USD has no usable price', rows['BTC-USD']['status'])
                self.assertNotIn('count', rows['BTC-USD'])
                self.assertEqual(rows['ETH-USD']['status'], 'no OKX demo quote')
                self.assertNotIn('count', rows['ETH-USD'])

    def test_invalid_fallback_prices_are_unknown_not_zero_or_infinite_reserves(self):
        for price in (None, 0.0, -2700.0, float('nan'), float('inf'), 'unavailable'):
            with self.subTest(mark=price):
                row = self.rows({'BTC-USD': 0.05}, marks={'ETH-USD': price})['BTC-USD']
                self.assertEqual(row['side'], 'hold')
                self.assertIn('ETH-USD has no usable price', row['status'])

    def test_nonpositive_or_nonfinite_book_mid_uses_the_same_guard(self):
        for price in (0.0, -1.0, float('nan'), float('inf')):
            with self.subTest(mid=price):
                books = {**BOOKS, 'ETH-USD': book(price, price, 'ETH')}
                rows = perps.plan({'BTC-USD': 0.05}, {}, {'ETH-USD': -3.0},
                                  INSTRUMENTS, books, 5000, whole=True)
                btc = next(r for r in rows if r['product'] == 'BTC-USD')
                self.assertEqual(btc['side'], 'hold')

    def test_quoted_hedge_reductions_settlement_unwinds_and_sleeve_cuts_continue(self):
        partial = self.rows({'BTC-USD': 0.05}, holdings={'BTC-USD': -8.0})
        self.assert_reduction(partial['BTC-USD'], 'buy', 3.0)
        settled = self.rows(holdings={'BTC-USD': -3.37})
        self.assert_reduction(settled['BTC-USD'], 'buy', 3.37)
        # The full-cap reserve already squeezes the mirror to zero; keep that cut.
        sleeve = self.rows(mirror={'BTC-USD': 0.04}, holdings={'BTC-USD': 4.0})
        self.assert_reduction(sleeve['BTC-USD'], 'sell', 4.0)

    def test_flip_closes_only_the_existing_position_including_its_remainder(self):
        for have, exposure, side in ((2.0, 0.05, 'sell'), (0.37, 0.05, 'sell'),
                                     (-2.0, -0.05, 'buy'), (-0.37, -0.05, 'buy')):
            with self.subTest(held=have):
                row = self.rows({'BTC-USD': exposure}, holdings={'BTC-USD': have})['BTC-USD']
                self.assert_reduction(row, side, abs(have))
                self.assertNotEqual(row['target'], 0)  # the intended flip exists, but only its close is sent

    def test_caller_unknown_notional_reason_is_preserved_with_the_price_reason(self):
        why = 'DOGE reports no notional: only reducing orders until it does'
        rows = self.rows({'BTC-USD': 0.05}, no_increase=why)
        self.assertEqual(rows['BTC-USD']['status'],
                         f'held: {why}; ETH-USD has no usable price: only reducing orders until valued')
        # Recovery of the listed price must not clear the separate caller guard.
        recovered = self.rows({'BTC-USD': 0.05}, no_increase=why, marks={'ETH-USD': 2700.0})
        self.assertEqual(recovered['BTC-USD']['status'], f'held: {why}')

    def test_zero_held_quantity_does_not_block_other_coins(self):
        for zero in (0.0, -0.0):
            rows = self.rows({'BTC-USD': 0.05}, holdings={'ETH-USD': zero})
            self.assertNotIn('ETH-USD', rows)
            self.assertEqual((rows['BTC-USD']['side'], rows['BTC-USD']['count']), ('sell', 5.0))

    def test_a_restored_mark_or_book_permits_the_unchanged_hedge_size(self):
        for mark in (2700.0, '2700'):
            row = self.rows({'BTC-USD': 0.05}, marks={'ETH-USD': mark})['BTC-USD']
            self.assertEqual((row['side'], row['count'], row['reduce_only']), ('sell', 5.0, False))
        rows = perps.plan({'BTC-USD': 0.05}, {}, {'ETH-USD': -3.0},
                          INSTRUMENTS, BOOKS, 5000, whole=True)
        btc = next(r for r in rows if r['product'] == 'BTC-USD')
        self.assertEqual((btc['side'], btc['count'], btc['reduce_only']), ('sell', 5.0, False))


class UnknownHeldExposureCycle(unittest.TestCase):
    def setUp(self):
        # Composition reuses the recorded HTTP harness without collecting its suites again.
        self.harness = _Minors()
        self.harness.setUp()
        self.addCleanup(self.harness.tearDown)
        original_book = self.harness.okx.book

        def without_eth(symbol):
            if symbol == 'ETH/USDT:USDT':
                raise RuntimeError('synthetic held-coin quote outage')
            return original_book(symbol)

        self.book_patch = patch.object(self.harness.okx, 'book', side_effect=without_eth)
        self.book_patch.start()
        self.addCleanup(self.book_patch.stop)

    def positions(self, btc=None):
        coins = {'ETH': (-3, '0')}
        if btc is not None:
            coins['BTC'] = (btc, str(abs(btc) * 839.7725))
        self.harness.http.positions = held(**coins)
        eth = self.harness.http.positions['data'][0]
        eth.update(markPx='', avgPx='')
        return eth

    def test_unknown_held_coin_sends_neither_new_hedge_nor_leverage(self):
        self.positions()
        out = self.harness.run_cycle({'BTC-USD': 0.05})
        btc = self.harness.trades(out)['BTC-USD']
        self.assertEqual(out['mode'], 'trading')
        self.assertEqual(btc['side'], 'hold')
        self.assertIn('ETH-USD has no usable price', btc['status'])
        self.assertEqual(self.harness.http.sent, [])

    def test_quoted_settlement_unwind_remains_reduce_only_during_the_outage(self):
        self.positions(btc=-3.37)
        out = self.harness.run_cycle()
        btc = self.harness.trades(out)['BTC-USD']
        self.assertEqual((btc['side'], btc['count'], btc['reduce_only']), ('buy', 3.37, True))
        self.assertEqual([(o['instId'], o['side'], o['sz'], o.get('reduceOnly'))
                          for o in self.harness.orders()], [('BTC-USDT-SWAP', 'buy', '3.37', True)])
        self.assertEqual([b['instId'] for p, b in self.harness.http.sent
                          if p == '/api/v5/account/set-leverage'], ['BTC-USDT-SWAP'])

    def test_mark_or_average_price_recovery_reenables_the_existing_hedge_plan(self):
        eth = self.positions()
        self.harness.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(self.harness.orders(), [])
        for field in ('markPx', 'avgPx'):
            with self.subTest(fallback=field):
                eth.update(markPx='', avgPx='')
                eth[field] = '2700'
                self.harness.http.sent.clear()
                self.harness.run_cycle({'BTC-USD': 0.05})
                self.assertEqual([(o['instId'], o['side'], o['sz']) for o in self.harness.orders()],
                                 [('BTC-USDT-SWAP', 'sell', '5')])


if __name__ == '__main__':
    unittest.main()
