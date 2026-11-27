"""ETH/BTC rotation (queue row 53): the ratio, the window, the warm-up and missing prices. Offline."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies import ls as s

DAYS = pd.date_range('2026-01-01', periods=6, freq='D')


def _run(eth, btc, **kw):
    close = pd.DataFrame({'BTC/USD': btc, 'ETH/USD': eth}, index=DAYS)
    return s.eth_btc_rotation({'close': close}, **kw)


class Rotation(unittest.TestCase):
    def test_ratio_above_its_mean_holds_eth_else_btc(self):
        # ratios 1, 1, 2, 2, 1, 3; 2-day means from day 1: 1, 1.5, 2, 1.5, 2
        w = _run([1, 1, 2, 2, 1, 3], 1.0, window=2)
        self.assertEqual(w['ETH/USD'].tolist(), [0, 0, 1, 0, 0, 1])
        self.assertEqual(w['BTC/USD'].tolist(), [1, 1, 0, 1, 1, 0])

    def test_missing_price_is_cash(self):
        w = _run([1, 1, 2, np.nan, 2, 2], 1.0, window=2)
        self.assertEqual(w['ETH/USD'].tolist(), [0, 0, 1, 0, 0, 0])
        self.assertEqual(w['BTC/USD'].tolist(), [1, 1, 0, 1, 1, 1])
        self.assertTrue(((w.sum(axis=1)) <= 1.0).all())


class FiftyFifty(unittest.TestCase):
    def test_books_dev_rows_only(self):
        from lab.research import registry
        from lab.research.studies import eth_btc_fifty_fifty as ff
        exp = registry.Experiment.load(ff.EXPERIMENT)
        days = pd.date_range('2017-08-17', '2026-12-31', freq='D')
        close = pd.DataFrame({'BTC/USD': 100.0, 'ETH/USD': 10.0}, index=days)
        close.loc['2026-10-24':] = 1e6  # anything after dev would show up as a huge return
        prices = {f: close.copy() for f in ('open', 'high', 'low', 'close')}
        prices['volume'] = close * 0 + 1
        out = ff.study(exp, prices)['fifty_fifty_dev']
        self.assertEqual(out['end'], '2026-10-23')
        self.assertLessEqual(out['cagr'], 0.0)  # flat prices: no gain; a holdout row would show a huge one


if __name__ == '__main__':
    unittest.main()
