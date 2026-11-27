"""Synthetic held-price outages through the existing fake-HTTP OKX demo harness; no broker evidence or network."""
from __future__ import annotations

import os
from dataclasses import replace
from unittest.mock import Mock, patch

from lab.trading import perps
from lab.venues import Position
from tests.trading.test_perps import BOOKS, INSTRUMENTS, NOW, book
from tests.trading.test_perps_qa import _Okx


class HeldPriceAlert(_Okx):
    def setUp(self):
        super().setUp()
        self.positions = [Position('ETH/USDT:USDT', -3.0, 'perp')]
        self.books = {p: b for p, b in BOOKS.items() if p != 'ETH-USD'}
        self.logged = []
        self.price_patches = [
            patch.dict(os.environ, {'STAGING': '0', 'PERPS_MIRROR': '0'}),
            patch.object(self.okx, 'instruments', return_value=INSTRUMENTS),
            patch.object(self.okx, 'positions', side_effect=lambda: self.positions),
            patch.object(self.okx, 'book', side_effect=lambda symbol: self.books.get(perps.product_of(symbol))),
        ]
        for p in self.price_patches:
            p.start()
            self.patches.append(p)  # inherited tearDown stops these before its overlapping environment patch

    def log(self, kind, text, **fields):
        if kind == 'alert':
            self.logged.append((text, fields))

    def go(self, exposure=None, logger=None):
        return perps.cycle(execute=True, now=NOW, okx=self.okx,
                           exposure_fn=lambda now: (exposure or {}, set(), None),
                           journal={'runs': [], 'sleeves': {}}, log=logger or self.log)

    def btc_orders(self):
        return [(o['side'], o['sz'], o.get('reduceOnly')) for o in self.orders() if o['instId'] == 'BTC-USDT-SWAP']

    def test_repeat_outage_alerts_once_and_quote_recovery_rearms(self):
        for _ in range(2):
            out = self.go({'BTC-USD': 0.05})
            btc = next(r for r in out['trades'] if r['product'] == 'BTC-USD')
            self.assertEqual(btc['side'], 'hold')
            self.assertIn('ETH-USD has no usable price', btc['status'])
        self.assertEqual(self.btc_orders(), [])
        self.assertEqual(len(self.logged), 1)
        self.assertIn('only reducing orders until valued', self.logged[0][0])
        self.assertEqual(self.logged[0][1], {'venue': 'okx_demo', 'symbols': ['ETH-USD']})

        self.books['ETH-USD'] = BOOKS['ETH-USD']
        self.go({'BTC-USD': 0.05})
        self.assertEqual(self.btc_orders(), [('sell', '5', None)])
        self.assertFalse(self.okx._price_alerted)
        self.assertEqual(len(self.logged), 1)

        del self.books['ETH-USD']
        self.http.sent.clear()
        self.go({'BTC-USD': 0.05})
        self.assertEqual(self.btc_orders(), [])
        self.assertEqual(len(self.logged), 2)

    def test_existing_mark_or_average_price_recovery_rearms_without_a_quote(self):
        for recovery in (replace(self.positions[0], raw={'markPx': '2700'}),
                         replace(self.positions[0], raw={'markPrice': '2700'}),
                         replace(self.positions[0], avg_price=2700.0)):
            with self.subTest(recovery=recovery):
                self.positions = [Position('ETH/USDT:USDT', -3.0, 'perp')]
                self.okx._price_alerted = False
                self.logged.clear()
                self.http.sent.clear()
                self.go({'BTC-USD': 0.05})
                self.assertEqual(len(self.logged), 1)
                self.positions = [recovery]
                self.go({'BTC-USD': 0.05})
                self.assertEqual(self.btc_orders(), [('sell', '5', None)])
                self.assertFalse(self.okx._price_alerted)
                self.assertEqual(len(self.logged), 1)
                self.positions = [Position('ETH/USDT:USDT', -3.0, 'perp')]
                self.go({'BTC-USD': 0.05})
                self.assertEqual(len(self.logged), 2)

    def test_unusable_quotes_and_fallbacks_do_not_clear_the_episode(self):
        self.go({'BTC-USD': 0.05})
        for value in (0.0, -1.0, float('nan'), float('inf')):
            with self.subTest(value=value):
                self.books['ETH-USD'] = book(value, value, 'ETH')
                self.positions = [replace(self.positions[0], raw={'markPx': str(value)})]
                self.go({'BTC-USD': 0.05})
                self.assertTrue(self.okx._price_alerted)
                self.assertEqual(len(self.logged), 1)
                self.assertEqual(self.btc_orders(), [])

    def test_partial_recovery_deduplicates_until_all_held_prices_are_known(self):
        self.positions.insert(0, Position('SOL/USDT:USDT', 2.0, 'perp'))
        del self.books['SOL-USD']
        self.go({'BTC-USD': 0.05})
        self.assertEqual(self.logged[0][1]['symbols'], ['ETH-USD', 'SOL-USD'])
        self.books['ETH-USD'] = BOOKS['ETH-USD']
        self.go({'BTC-USD': 0.05})
        self.assertTrue(self.okx._price_alerted)
        self.assertEqual(len(self.logged), 1)
        self.books['SOL-USD'] = BOOKS['SOL-USD']
        self.go({'BTC-USD': 0.05})
        self.assertFalse(self.okx._price_alerted)
        del self.books['SOL-USD']
        self.go({'BTC-USD': 0.05})
        self.assertEqual(len(self.logged), 2)
        self.assertEqual(self.logged[-1][1]['symbols'], ['SOL-USD'])

    def test_a_zero_position_clears_the_episode_and_does_not_block_new_exposure(self):
        self.go({'BTC-USD': 0.05})
        self.positions = [replace(self.positions[0], qty=0.0)]
        self.go({'BTC-USD': 0.05, 'ETH-USD': 0.1})
        self.assertFalse(self.okx._price_alerted)
        self.assertEqual(len(self.logged), 1)
        self.assertEqual(self.btc_orders(), [('sell', '5', None)])
        self.positions = [replace(self.positions[0], qty=-3.0)]
        self.go({'BTC-USD': 0.05})
        self.assertEqual(len(self.logged), 2)

    def test_logger_failure_never_blocks_quoted_reductions_and_still_deduplicates(self):
        self.positions.append(Position('BTC/USDT:USDT', -5.0, 'perp'))
        logger = Mock(side_effect=RuntimeError('synthetic logger failure'))
        for _ in range(2):
            out = self.go(logger=logger)
            btc = next(r for r in out['trades'] if r['product'] == 'BTC-USD')
            self.assertEqual((btc['side'], btc['count'], btc['reduce_only'], btc['status']),
                             ('buy', 5.0, True, 'quoted (maker, resting)'))
        self.assertEqual(self.btc_orders(), [('buy', '5', True), ('buy', '5', True)])
        self.assertEqual(logger.call_count, 1)
        self.assertTrue(self.okx._price_alerted)
        self.books['ETH-USD'] = BOOKS['ETH-USD']
        self.go(logger=logger)
        self.assertFalse(self.okx._price_alerted)
        del self.books['ETH-USD']
        self.go(logger=logger)
        self.assertEqual(logger.call_count, 2)

    def test_outside_notional_and_held_price_alerts_rearm_independently(self):
        self.positions.append(Position('ADA/USDT:USDT', 2.0, 'perp'))
        self.go({'BTC-USD': 0.05})
        self.go({'BTC-USD': 0.05})
        self.assertEqual(len(self.logged), 2)
        self.assertEqual([f['symbols'] for _, f in self.logged], [['ADA/USDT:USDT'], ['ETH-USD']])

        self.books['ETH-USD'] = BOOKS['ETH-USD']
        self.go({'BTC-USD': 0.05})
        self.assertFalse(self.okx._price_alerted)
        self.assertTrue(self.okx._outside_alerted)
        del self.books['ETH-USD']
        self.go({'BTC-USD': 0.05})
        self.assertEqual(len(self.logged), 3)
        self.assertEqual(self.logged[-1][1]['symbols'], ['ETH-USD'])

        self.positions[-1] = replace(self.positions[-1], market_value=100.0)
        self.go({'BTC-USD': 0.05})
        self.assertFalse(self.okx._outside_alerted)
        self.assertTrue(self.okx._price_alerted)
        self.positions[-1] = replace(self.positions[-1], market_value=None)
        self.go({'BTC-USD': 0.05})
        self.assertEqual(len(self.logged), 4)
        self.assertEqual(self.logged[-1][1]['symbols'], ['ADA/USDT:USDT'])
        self.assertEqual(self.btc_orders(), [])
