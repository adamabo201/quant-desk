"""copper-gold-duration (queue row 29): the ratio rule, stale futures closes, rows without an IEF close, no lookahead,
and the overlap study. Offline: prices and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import copper_gold_overlap as overlap

RULE = STRATEGIES['copper_gold_duration']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(copper: np.ndarray, index=None) -> pd.DataFrame:
    index = index if index is not None else pd.bdate_range('2010-01-01', periods=len(copper))
    return pd.DataFrame({'IEF': 100.0, 'BIL': 100.0, 'HG=F': copper, 'GC=F': 1000.0}, index=index)


class Rule(unittest.TestCase):
    def test_falling_ratio_holds_ief_rising_holds_bil(self):
        down = RULE(panel(prices(np.linspace(4, 3, 200))), lookback=63, rebalance=1)
        self.assertEqual(down['IEF'].iloc[-1], 1)
        self.assertEqual(down['BIL'].iloc[10], 1)   # not warm yet: cash
        up = RULE(panel(prices(np.linspace(3, 4, 200))), lookback=63, rebalance=1)
        self.assertEqual(up['BIL'].iloc[-1], 1)

    def test_stale_futures_close_is_kept_for_at_most_max_stale_rows(self):
        cu = np.linspace(4, 3, 200)
        cu[150:160] = np.nan
        w = RULE(panel(prices(cu)), lookback=63, max_stale=5, rebalance=1)
        self.assertEqual(w['IEF'].iloc[154], 1)   # within 5 rows of the last close
        self.assertEqual(w['BIL'].iloc[157], 1)   # stale beyond 5 rows: the ratio is missing, so cash

    def test_rows_without_an_ief_close_carry_the_last_target(self):
        c = prices(np.linspace(4, 3, 200))
        c.iloc[120, c.columns.get_loc('IEF')] = np.nan   # a futures-only day in the panel
        w = RULE(panel(c), lookback=63, rebalance=1)
        self.assertEqual(w['IEF'].iloc[120], w['IEF'].iloc[119])

    def test_monthly_schedule_and_no_lookahead(self):
        rng = np.random.default_rng(29)
        cu = 3 * np.exp(rng.normal(0, 0.015, 900).cumsum())
        c = prices(cu)
        full = RULE(panel(c), lookback=63)
        self.assertLessEqual((full['IEF'].diff().abs() > 0).sum(), 900 // 21 + 1)
        for cut in (300, 555, 800):
            part = RULE(panel(c.iloc[:cut]), lookback=63)
            pd.testing.assert_frame_equal(full.iloc[:cut], part)


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('copper-gold-duration')
        index = pd.bdate_range('2000-08-30', '2026-10-30')
        rng = np.random.default_rng(129)
        close = pd.DataFrame({'IEF': 100 * np.exp(rng.normal(0.0001, 0.004, len(index)).cumsum()),
                              'BIL': 100 * np.exp(np.full(len(index), 0.0001).cumsum()),
                              'HG=F': 3 * np.exp(rng.normal(0, 0.015, len(index)).cumsum()),
                              'GC=F': 1000 * np.exp(rng.normal(0, 0.01, len(index)).cumsum())}, index=index)
        always = pd.DataFrame({'IEF': 1.0, 'BIL': 0.0}, index=index)
        never = pd.DataFrame({'IEF': 0.0, 'BIL': 1.0}, index=index)
        out = overlap.study(exp, panel(close), {'a': always, 'b': never}, pd.Series(2.0, index=index))
        self.assertEqual(sorted(out['lookback']), ['126', '63'])
        self.assertGreater(out['checks'], 250)
        for v in out['lookback'].values():   # agreement with always-IEF and never-IEF sums to 1
            self.assertAlmostEqual(v['agreement']['a'] + v['agreement']['b'], 1.0, places=3)
        self.assertEqual(out['dev'], ['2001-03-01', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
