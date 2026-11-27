"""Stablecoin supply (queue row 46) and network growth (row 47): the arithmetic, the windows and the lag. Offline."""
from __future__ import annotations

import unittest

import pandas as pd

from lab.strategies import ls as s

DAYS = pd.date_range('2026-01-01', periods=8, freq='D')


def _close():
    return pd.DataFrame({'BTC/USD': 1.0}, index=DAYS)


class Stablecoins(unittest.TestCase):
    def test_usdc_zero_before_start_and_carried(self):
        usdt = pd.Series([10.0, 10.0, 10.0], index=DAYS[:3])
        usdc = pd.Series([5.0], index=DAYS[1:2])
        self.assertEqual(s.combined_stablecoin_supply(usdt, usdc).tolist(), [10.0, 15.0, 15.0])

    def test_window_and_lag(self):
        usdt = pd.Series([1, 1, 2, 2, 1, 1, 1, 1], index=DAYS, dtype=float)
        usdc = pd.Series(dtype=float)
        w = s.stablecoin_supply({'close': _close()}, window=2, lag_days=1, supply_loader=lambda: (usdt, usdc))
        # up on day 2 (2 > 1) and day 3 (2 > 1); seen one day later
        self.assertEqual(w['BTC/USD'].tolist(), [0, 0, 0, 1, 1, 0, 0, 0])


class Network(unittest.TestCase):
    def test_fast_over_slow_and_lag(self):
        a = pd.Series([1, 1, 1, 5, 5, 1, 1, 1], index=DAYS, dtype=float)
        w = s.network_growth({'close': _close()}, slow=3, fast=1, lag_days=0, address_loader=lambda: a)
        # slow mean warm from day 2; day 3: 5 > 7/3, day 4: 5 > 11/3, day 5: 1 < 11/3
        self.assertEqual(w['BTC/USD'].tolist(), [0, 0, 0, 1, 1, 0, 0, 0])
        lagged = s.network_growth({'close': _close()}, slow=3, fast=1, lag_days=2, address_loader=lambda: a)
        self.assertEqual(lagged['BTC/USD'].tolist(), [0, 0, 0, 0, 0, 1, 1, 0])

    def test_snapshots_load(self):
        for asset, metric in (('usdt', 'SplyCur'), ('usdc', 'SplyCur'), ('btc', 'AdrActCnt')):
            self.assertFalse(s.coinmetrics(asset, metric).isna().any())


if __name__ == '__main__':
    unittest.main()
