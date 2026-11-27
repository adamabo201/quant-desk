"""inflation-momentum-commodities (queue row 33): inflation momentum up, the release lag, the trend filter, a missing
print, no lookahead, and the overlap study. Offline: prices, CPI and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import inflation_up
from lab.research.studies import inflation_momentum_overlap as overlap

RULE = STRATEGIES['inflation_commodities']
MONTHS = pd.date_range('2000-01-01', '2012-12-01', freq='MS')


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def cpi(rate_by_year: dict) -> pd.Series:
    """A CPI index whose monthly growth is set per calendar year (annual rate)."""
    growth = np.array([(1 + rate_by_year.get(d.year, 0.02)) ** (1 / 12) for d in MONTHS])
    return pd.Series(100 * np.cumprod(growth), index=MONTHS)


def loader(values: pd.Series):
    return lambda series: values


def prices(dbc, index) -> pd.DataFrame:
    return pd.DataFrame({'DBC': dbc, 'BIL': 100.0}, index=index)


class InflationUp(unittest.TestCase):
    def test_rising_and_falling_inflation(self):
        up = inflation_up(cpi({2005: 0.02, 2006: 0.05, 2007: 0.01}))
        self.assertTrue(up.loc['2006-12-01'])     # 5% vs 2% a year earlier
        self.assertFalse(up.loc['2007-12-01'])    # 1% vs 5%
        self.assertFalse(up.iloc[:24].any())      # not warm: two years of history needed

    def test_a_missing_print_is_not_up(self):
        values = cpi({2005: 0.02, 2006: 0.05})
        values.loc['2006-06-01'] = np.nan
        self.assertNotIn(pd.Timestamp('2006-06-01'), inflation_up(values).index)
        self.assertFalse(inflation_up(values).loc['2007-06-01'])   # its year-ago figure cannot be formed


class Rule(unittest.TestCase):
    index = pd.bdate_range('2005-01-03', '2008-06-30')

    def test_release_lag_and_rule(self):
        values = cpi({2005: 0.02, 2006: 0.05, 2007: 0.03})   # 2006: up; by 2007-12 3% < 5%, so not up
        w = RULE(panel(prices(100.0, self.index)), macro_loader=loader(values), rebalance=1)
        self.assertEqual(w.loc['2006-02-17', 'BIL'], 1)   # the 2006-01 print (up) is usable from 2006-02-20
        self.assertEqual(w.loc['2006-02-20', 'DBC'], 1)
        self.assertEqual(w.loc['2008-02-15', 'BIL'], 1)   # the 2007-12 print, usable from 2008-01-21
        self.assertTrue((w.sum(axis=1) == 1).all())

    def test_trend_filter_needs_dbc_above_its_average(self):
        values = cpi({2005: 0.02, 2006: 0.05})
        falling = np.linspace(100, 60, len(self.index))
        w = RULE(panel(prices(falling, self.index)), filter='trend', macro_loader=loader(values), rebalance=1)
        self.assertEqual(w.loc['2006-06-30', 'BIL'], 1)
        rising = np.linspace(60, 100, len(self.index))
        w = RULE(panel(prices(rising, self.index)), filter='trend', macro_loader=loader(values), rebalance=1)
        self.assertEqual(w.loc['2006-06-30', 'DBC'], 1)

    def test_monthly_schedule_and_no_lookahead(self):
        rng = np.random.default_rng(33)
        index = pd.bdate_range('2003-01-01', '2011-12-30')
        dbc = 100 * np.exp(rng.normal(0, 0.012, len(index)).cumsum())
        values = pd.Series(100 * np.exp(rng.normal(0.002, 0.004, len(MONTHS)).cumsum()), index=MONTHS)
        for f in ('none', 'trend'):
            full = RULE(panel(prices(dbc, index)), filter=f, macro_loader=loader(values))
            self.assertLessEqual((full['DBC'].diff().abs() > 0).sum(), len(index) // 21 + 1)
            for cut in (700, 1300, 2000):
                part = RULE(panel(prices(dbc[:cut], index[:cut])), filter=f, macro_loader=loader(values))
                pd.testing.assert_frame_equal(full.iloc[:cut], part)


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('inflation-momentum-commodities')
        index = pd.bdate_range('2006-02-06', '2026-10-30')
        rng = np.random.default_rng(133)
        close = pd.DataFrame({'DBC': 25 * np.exp(rng.normal(0, 0.012, len(index)).cumsum()),
                              'BIL': 100 * np.exp(np.full(len(index), 0.0001).cumsum())}, index=index)
        months = pd.date_range('2000-01-01', '2026-09-01', freq='MS')
        values = pd.Series(100 * np.exp(rng.normal(0.002, 0.004, len(months)).cumsum()), index=months)
        out = overlap.study(exp, panel(close), loader(values), pd.Series(2.0, index=index))
        self.assertEqual(sorted(out['filter']), ['none', 'trend'])
        self.assertGreater(out['checks'], 200)
        self.assertEqual(out['dev'], ['2007-03-01', '2026-10-22'])
        self.assertIsInstance(out['all_over_limit'], bool)


if __name__ == '__main__':
    unittest.main()
