"""Bitcoin MVRV valuation for queue row 45: exit above the quantile, re-entry below the median, the lag. Offline."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies import ls as s


class Mvrv(unittest.TestCase):
    def run_rule(self, values, lag_days=0, window=4):
        days = pd.date_range('2026-01-01', periods=len(values), freq='D')
        close = pd.DataFrame({'BTC/USD': 1.0}, index=days)
        m = pd.Series(values, index=days, dtype=float)
        w = s.mvrv_valuation({'close': close}, exit_quantile=0.75, window=window, lag_days=lag_days,
                             mvrv_loader=lambda: m)
        return w['BTC/USD'].tolist()

    def test_exit_and_reentry(self):
        # window 4: day 3 (value 9) is above the 0.75 quantile of [1, 2, 3, 9] = 4.5 -> cash; day 4 (5) is not below
        # the median of [2, 3, 9, 5] = 4 -> still cash; day 5 (1) is below the median of [3, 9, 5, 1] = 4 -> back in
        self.assertEqual(self.run_rule([1, 2, 3, 9, 5, 1]), [1, 1, 1, 0, 0, 1])

    def test_lag_shifts_the_signal(self):
        self.assertEqual(self.run_rule([1, 2, 3, 9, 5, 1, 1, 1], lag_days=2), [1, 1, 1, 1, 1, 0, 0, 1])

    def test_holds_before_warm(self):
        self.assertEqual(self.run_rule([5, 9, 9], window=4), [1, 1, 1])

    def test_snapshot_loader_drops_blanks(self):
        m = s.coinmetrics('btc', 'CapMVRVCur')
        self.assertFalse(m.isna().any())
        self.assertTrue(np.all(np.diff(m.index.values).astype('timedelta64[D]').astype(int) > 0))


if __name__ == '__main__':
    unittest.main()
