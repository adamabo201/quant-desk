"""Fed net-liquidity timing for queue row 48: the arithmetic, the lookback, the release lag and the weights. Offline."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies import ls as s

WED = pd.date_range('2026-01-07', periods=4, freq='7D')


class NetLiquidity(unittest.TestCase):
    def test_units_and_missing(self):
        walcl = pd.Series([7000_000.0, 7100_000.0, 7200_000.0, 7300_000.0], index=WED)
        tga = pd.Series([800.0, 800.0, np.nan, 800.0], index=WED)
        rrp = pd.Series([100.0], index=WED[:1])
        net = s.net_liquidity(walcl, tga, rrp)
        self.assertEqual(net.tolist(), [6100.0, 6300.0, 6500.0])  # no TGA on the third Wednesday: no value
        self.assertEqual(list(net.index), [WED[0], WED[1], WED[3]])

    def test_lookback_and_release_lag(self):
        net = pd.Series([10.0, 12.0, 11.0, 9.0], index=WED)
        days = pd.bdate_range('2026-01-05', '2026-02-13')
        on = s.liquidity_up(net, days, lookback=1, release_lag_days=1)
        # 01-14 (12 > 10) usable from Fri 01-16; 01-21 (11 < 12) off from Fri 01-23
        self.assertFalse(on[:'2026-01-15'].any())
        self.assertTrue(on['2026-01-16':'2026-01-22'].all())
        self.assertFalse(on['2026-01-23':].any())

    def test_weights(self):
        days = pd.bdate_range('2026-01-16', periods=2)
        close = pd.DataFrame({'SPY': [1.0, 1.0], 'BIL': [1.0, np.nan]}, index=days)
        series = {'WALCL': pd.Series([1000.0, 3000.0], index=WED[:2]), 'WTREGEN': pd.Series(0.0, index=WED[:2]),
                  'RRPONTSYD': pd.Series(dtype=float)}
        w = s.net_liquidity_timing({'close': close}, lookback=1, rebalance=1, macro_loader=series.__getitem__)
        self.assertEqual(w.loc[days[0]].to_dict(), {'SPY': 1.0, 'BIL': 0.0})


if __name__ == '__main__':
    unittest.main()
