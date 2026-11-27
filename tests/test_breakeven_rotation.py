"""breakeven-tips-rotation (queue row 31): the breakeven rule, the publication lag, a stale series, no lookahead, and
the overlap study. Offline: prices, the breakeven and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import breakeven_tips_overlap as overlap

RULE = STRATEGIES['breakeven_rotation']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(index) -> pd.DataFrame:
    return pd.DataFrame({'TIP': 100.0, 'IEF': 100.0}, index=index)


def loader(values: pd.Series):
    return lambda series: values


class Rule(unittest.TestCase):
    index = pd.bdate_range('2010-01-01', periods=300)

    def run_rule(self, breakeven, **kw):
        return RULE(panel(prices(self.index)), series_loader=loader(breakeven), rebalance=1, **kw)

    def test_rising_breakeven_holds_tip_falling_holds_ief(self):
        up = self.run_rule(pd.Series(np.linspace(1.5, 2.5, 300), index=self.index), lookback=63)
        self.assertEqual(up['TIP'].iloc[-1], 1)
        self.assertEqual(up['IEF'].iloc[10], 1)   # not warm yet: IEF
        down = self.run_rule(pd.Series(np.linspace(2.5, 1.5, 300), index=self.index), lookback=63)
        self.assertEqual(down['IEF'].iloc[-1], 1)
        self.assertTrue((up.sum(axis=1) == 1).all())

    def test_an_observation_is_used_from_the_second_session_after_its_date(self):
        values = pd.Series(2.0, index=self.index)
        values.iloc[200:] = 3.0                    # the jump is dated session 200
        w = self.run_rule(values, lookback=63)
        self.assertEqual(w['TIP'].iloc[201], 0)
        self.assertEqual(w['TIP'].iloc[202], 1)

    def test_a_stale_series_falls_back_to_ief(self):
        values = pd.Series(np.linspace(1.5, 2.5, 300), index=self.index).iloc[:250]   # FRED stops at session 249
        w = self.run_rule(values, lookback=63, max_stale_sessions=10)
        self.assertEqual(w['TIP'].iloc[258], 1)    # 9 sessions old
        self.assertEqual(w['IEF'].iloc[260], 1)    # 11 sessions old: stale

    def test_monthly_schedule_and_no_lookahead(self):
        rng = np.random.default_rng(31)
        index = pd.bdate_range('2010-01-01', periods=900)
        values = pd.Series(2 + rng.normal(0, 0.03, 900).cumsum(), index=index)
        full = RULE(panel(prices(index)), series_loader=loader(values), lookback=63)
        self.assertLessEqual((full['TIP'].diff().abs() > 0).sum(), 900 // 21 + 1)
        for cut in (300, 555, 800):
            part = RULE(panel(prices(index[:cut])), series_loader=loader(values.iloc[:cut]), lookback=63)
            pd.testing.assert_frame_equal(full.iloc[:cut], part)


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('breakeven-tips-rotation')
        index = pd.bdate_range('2003-01-02', '2026-10-30')
        rng = np.random.default_rng(131)
        close = pd.DataFrame({'TIP': 100 * np.exp(rng.normal(0.0001, 0.004, len(index)).cumsum()),
                              'IEF': 100 * np.exp(rng.normal(0.0001, 0.004, len(index)).cumsum())}, index=index)
        values = pd.Series(2 + rng.normal(0, 0.03, len(index)).cumsum(), index=index)
        out = overlap.study(exp, panel(close), loader(values), pd.Series(2.0, index=index))
        self.assertEqual(sorted(out['lookback']), ['126', '63'])
        self.assertGreater(out['checks'], 250)
        for v in out['lookback'].values():   # an unrelated random walk agrees about half the time
            self.assertLess(abs(v['agreement'] - 0.5), 0.15)
        self.assertFalse(out['all_over_limit'])
        self.assertEqual(out['dev'], ['2004-01-02', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
