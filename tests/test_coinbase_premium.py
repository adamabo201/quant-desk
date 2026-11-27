"""Coinbase premium timing for Bitcoin (queue row 51): the premium, the window, gaps and the lag. Offline."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies import ls as s

DAYS = pd.date_range('2026-01-01', periods=6, freq='D')


def _run(cb, binance, **kw):
    close = pd.DataFrame({'BTC/USD': binance}, index=DAYS)
    return s.coinbase_premium({'close': close}, coinbase_loader=lambda: pd.Series(cb, index=DAYS), **kw)['BTC/USD']


class Premium(unittest.TestCase):
    def test_window_mean_above_zero(self):
        # premiums: +1%, -3%, +1%, +1%, +1%, -1%; 2-day means from day 1: -1%, -1%, +1%, +1%, 0
        cb = [101, 97, 101, 101, 101, 99]
        self.assertEqual(_run(cb, 100.0, window=2).tolist(), [0, 0, 0, 1, 1, 0])

    def test_missing_day_breaks_the_window_and_lag_delays(self):
        cb = [101, np.nan, 101, 101, 101, 101]
        self.assertEqual(_run(cb, 100.0, window=2).tolist(), [0, 0, 0, 1, 1, 1])
        self.assertEqual(_run(cb, 100.0, window=2, lag_days=1).tolist(), [0, 0, 0, 0, 1, 1])

    def test_snapshot_loads(self):
        c = s.coinbase_close()
        self.assertEqual(c.index[0], pd.Timestamp('2017-08-17'))
        self.assertTrue(c.index.is_unique and c.index.is_monotonic_increasing)


if __name__ == '__main__':
    unittest.main()
