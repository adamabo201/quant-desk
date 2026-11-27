"""factor-etf-momentum (queue row 43): each slot holds its factor fund only while it beats BIL over the lookback, SPY
otherwise and before the fund is warm, monthly, with no lookahead. Offline: prices are synthetic."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies.library import STRATEGIES

RULE = STRATEGIES['factor_momentum']
FACTORS = ['MTUM', 'QUAL', 'USMV', 'VLUE', 'SIZE']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(n: int = 120) -> pd.DataFrame:
    index = pd.bdate_range('2015-01-01', periods=n)
    up, down = 100 * 1.002 ** np.arange(n), 100 * 0.999 ** np.arange(n)
    return pd.DataFrame({'MTUM': up, 'QUAL': up, 'USMV': down, 'VLUE': down, 'SIZE': up,
                         'SPY': up, 'BIL': 100 * 1.0001 ** np.arange(n)}, index=index)


class Rule(unittest.TestCase):
    def test_winners_hold_their_slot_losers_and_cold_funds_hold_spy(self):
        close = prices()
        close.loc[:close.index[69], 'SIZE'] = np.nan          # SIZE lists late: SPY until it is warm
        w = RULE(panel(close), lookback=20, factors=FACTORS, rebalance=1)
        row = w.iloc[40]
        self.assertEqual((row['MTUM'], row['QUAL'], row['USMV'], row['VLUE'], row['SIZE']), (0.2, 0.2, 0, 0, 0))
        self.assertAlmostEqual(row['SPY'], 0.6)
        self.assertAlmostEqual(w.iloc[-1]['SIZE'], 0.2)
        self.assertTrue((w['BIL'] == 0).all())
        self.assertTrue(np.allclose(w.iloc[5:].sum(axis=1), 1.0))
        self.assertAlmostEqual(w.iloc[0]['SPY'], 1.0)            # nothing warm: all SPY

    def test_monthly_hold_and_no_lookahead(self):
        close = prices()
        a = RULE(panel(close), lookback=20, factors=FACTORS, rebalance=21)
        self.assertTrue((a.iloc[1:21] == a.iloc[0]).all().all())
        later = close.copy()
        later.iloc[100:, :] *= 3.0
        b = RULE(panel(later), lookback=20, factors=FACTORS, rebalance=21)
        pd.testing.assert_frame_equal(a.iloc[:100], b.iloc[:100])


if __name__ == '__main__':
    unittest.main()
