"""The overlap kill-check for queue row 48 compares each trial with SPY's 200-session trend. Offline, synthetic."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from lab.research.studies import net_liquidity_overlap as study


class Overlap(unittest.TestCase):
    def test_rising_everything_agrees(self):
        days = pd.bdate_range('2020-01-01', periods=500)
        close = pd.DataFrame({'SPY': np.linspace(100, 200, 500), 'BIL': 1.0}, index=days)
        wed = pd.date_range('2019-01-02', days[-1], freq='7D')
        series = {'WALCL': pd.Series(np.linspace(4e6, 8e6, len(wed)), index=wed),
                  'WTREGEN': pd.Series(0.0, index=wed), 'RRPONTSYD': pd.Series(dtype=float)}
        exp = SimpleNamespace(dev=('2021-01-01', str(days[-1].date())), universe=['SPY', 'BIL'], strategy='net_liquidity',
                              fixed={'release_lag_days': 1, 'rebalance': 5}, grid={'lookback': [13, 26]})
        out = study.study(exp, {'close': close}, macro_loader=series.__getitem__, tbill=pd.Series(0.01, index=days))
        self.assertEqual(out['lookback']['13']['agreement'], 1.0)
        self.assertTrue(out['all_over_limit'])
        self.assertAlmostEqual(out['tbill_mean_dev'], 0.01)


if __name__ == '__main__':
    unittest.main()
