"""high-yield-credit-trend (queue row 32): the spread rule, the publication lag, a stale series, no lookahead, and the
overlap study. Offline: prices, the spread and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import high_yield_credit_overlap as overlap

RULE = STRATEGIES['credit_trend']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(index) -> pd.DataFrame:
    return pd.DataFrame({'HYG': 100.0, 'IEF': 100.0}, index=index)


def loader(values: pd.Series):
    return lambda series: values


class Rule(unittest.TestCase):
    index = pd.bdate_range('2010-01-01', periods=300)

    def run_rule(self, spread, **kw):
        return RULE(panel(prices(self.index)), series_loader=loader(spread), rebalance=1, **kw)

    def test_narrowing_spread_holds_hyg_widening_holds_ief(self):
        calm = self.run_rule(pd.Series(np.linspace(3, 2, 300), index=self.index), mean=63)
        self.assertEqual(calm['HYG'].iloc[-1], 1)
        self.assertEqual(calm['IEF'].iloc[10], 1)   # not warm yet: IEF
        wide = self.run_rule(pd.Series(np.linspace(2, 3, 300), index=self.index), mean=63)
        self.assertEqual(wide['IEF'].iloc[-1], 1)
        self.assertTrue((calm.sum(axis=1) == 1).all())

    def test_at_the_mean_counts_as_calm(self):
        w = self.run_rule(pd.Series(2.0, index=self.index), mean=63)
        self.assertEqual(w['HYG'].iloc[-1], 1)

    def test_an_observation_is_used_from_the_second_session_after_its_date(self):
        values = pd.Series(3.0, index=self.index)
        values.iloc[200:] = 2.0                    # the drop is dated session 200
        w = self.run_rule(values, mean=63)
        values.iloc[200:] = 4.0
        wide = self.run_rule(values, mean=63)
        self.assertEqual(wide['HYG'].iloc[201], 1)  # session 199's value (at its mean) still rules
        self.assertEqual(wide['HYG'].iloc[202], 0)
        self.assertEqual(w['HYG'].iloc[202], 1)

    def test_a_stale_series_falls_back_to_ief(self):
        values = pd.Series(np.linspace(3, 2, 300), index=self.index).iloc[:250]   # FRED stops at session 249
        w = self.run_rule(values, mean=63, max_stale_sessions=10)
        self.assertEqual(w['HYG'].iloc[258], 1)    # 9 sessions old
        self.assertEqual(w['IEF'].iloc[260], 1)    # 11 sessions old: stale

    def test_monthly_schedule_and_no_lookahead(self):
        rng = np.random.default_rng(32)
        index = pd.bdate_range('2010-01-01', periods=900)
        values = pd.Series(2.5 + rng.normal(0, 0.03, 900).cumsum(), index=index)
        full = RULE(panel(prices(index)), series_loader=loader(values), mean=63)
        self.assertLessEqual((full['HYG'].diff().abs() > 0).sum(), 900 // 21 + 1)
        for cut in (300, 555, 800):
            part = RULE(panel(prices(index[:cut])), series_loader=loader(values.iloc[:cut]), mean=63)
            pd.testing.assert_frame_equal(full.iloc[:cut], part)


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('high-yield-credit-trend')
        index = pd.bdate_range('1991-10-28', '2026-10-30')
        rng = np.random.default_rng(132)
        close = pd.DataFrame({'HYG': 100 * np.exp(rng.normal(0.0002, 0.004, len(index)).cumsum()),
                              'IEF': 100 * np.exp(rng.normal(0.0001, 0.004, len(index)).cumsum())}, index=index)
        values = pd.Series(2.5 + rng.normal(0, 0.03, len(index)).cumsum(), index=index)
        out = overlap.study(exp, panel(close), loader(values), pd.Series(2.0, index=index))
        self.assertEqual(sorted(out['mean']), ['126', '63'])
        self.assertGreater(out['checks'], 250)
        for v in out['mean'].values():   # an unrelated random walk agrees about half the time
            self.assertLess(abs(v['agreement'] - 0.5), 0.2)
        self.assertFalse(out['all_over_limit'])
        self.assertEqual(out['dev'], ['1992-11-02', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
