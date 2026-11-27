"""The overlap kill-check for queue row 41 pools ETF-weeks and stops above 80%. Offline, synthetic."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from lab.research.studies import cot_hedging_overlap as study


class Overlap(unittest.TestCase):
    def test_agreement_and_stop(self):
        days = pd.bdate_range('2020-01-01', periods=400)
        up = pd.Series(np.linspace(1, 2, 400), index=days)
        close = pd.DataFrame({'GLD': up, 'BIL': 1.0}, index=days)
        tues = pd.date_range('2019-12-31', days[-1], freq='7D')
        share = np.linspace(0.1, 0.5, len(tues))  # rising: always above its trailing median once warm
        pos = pd.DataFrame({'prod_merc_long_all': 50 * (1 - share), 'prod_merc_short_all': 50 * (1 + share)},
                           index=tues)
        exp = SimpleNamespace(dev=('2020-01-01', str(days[-1].date())), universe=['GLD', 'BIL'],
                              fixed={'codes': {'GLD': 'g'}, 'window': 4, 'release_lag_days': 3, 'rebalance': 5})
        out = study.study(exp, {'close': close}, loader=lambda c: pos,
                          tbill=pd.Series(0.02, index=days))
        self.assertGreater(out['checks'], 0)
        self.assertEqual(out['agreement'], 1.0)  # rising price beats flat BIL; the rule is on throughout
        self.assertTrue(out['over_limit'])
        self.assertAlmostEqual(out['tbill_mean_dev'], 0.02)


if __name__ == '__main__':
    unittest.main()
