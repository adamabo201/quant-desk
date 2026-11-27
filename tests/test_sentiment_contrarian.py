"""consumer-sentiment-contrarian (queue row 44): gloomy below the trailing median, released the month after, all SPY
while gloomy and 60/40 otherwise, monthly, no lookahead, and the state study. Offline: synthetic data only."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies.library import STRATEGIES
from lab.strategies.ls import gloomy
from lab.research.studies import consumer_sentiment_state as study

RULE = STRATEGIES['sentiment_contrarian']
INDEX = pd.bdate_range('2020-01-01', '2020-12-31')


def monthly(values) -> pd.Series:
    return pd.Series(values, index=pd.date_range('2019-09-01', periods=len(values), freq='MS'), dtype=float)


def panel(index: pd.DatetimeIndex = INDEX) -> dict:
    close = pd.DataFrame({'SPY': 100.0, 'IEF': 100.0}, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


class Gloomy(unittest.TestCase):
    def test_below_the_trailing_median_and_not_warm_before_the_window(self):
        g = gloomy(monthly([80, 90, 70, np.nan, 100, 60]), window=3)
        self.assertEqual(list(g), [False, False, True, False, True])   # the blank row is dropped


class Rule(unittest.TestCase):
    def test_spy_while_gloomy_from_day_two_of_the_next_month_else_6040(self):
        # Sep..Dec 2019 warm the 3-value median; Jan 2020 (60) is gloomy, Feb 2020 (100) is not.
        s = monthly([80, 90, 70, 75, 60, 100])
        w = RULE(panel(), window=3, rebalance=1, macro_loader=lambda name: s)
        self.assertAlmostEqual(w.loc['2020-01-01', 'SPY'], 1.0)        # Nov (70 vs median 80), released 2019-12-02
        self.assertAlmostEqual(w.loc['2020-01-31', 'SPY'], 0.6)        # Dec (75 vs median 75) is not gloomy
        self.assertAlmostEqual(w.loc['2020-02-03', 'SPY'], 1.0)        # Jan's 60, released on 2020-02-02 (Sunday)
        self.assertAlmostEqual(w.loc['2020-03-02', 'SPY'], 0.6)        # Feb's 100, released 2020-03-02
        self.assertAlmostEqual(w.loc['2020-03-02', 'IEF'], 0.4)
        self.assertTrue(np.allclose(w.sum(axis=1), 1.0))

    def test_no_lookahead_and_monthly_hold(self):
        s = monthly([80, 90, 70, 75, 60, 100])
        a = RULE(panel(), window=3, rebalance=21, macro_loader=lambda name: s)
        b = RULE(panel(), window=3, rebalance=21, macro_loader=lambda name: pd.concat(
            [s, pd.Series([10.0], index=[pd.Timestamp('2020-03-01')])]))
        pd.testing.assert_frame_equal(a.loc[:'2020-04-01'], b.loc[:'2020-04-01'])
        self.assertTrue((a.iloc[1:21] == a.iloc[0]).all().all())


class Study(unittest.TestCase):
    def test_share_changes_and_stop(self):
        idx = pd.bdate_range('2020-01-01', periods=10)
        w = pd.DataFrame({'SPY': [1, 1, .6, .6, 1, .6, 1, .6, 1, .6], 'IEF': 0.0}, index=idx)
        stats = study.state_share(w, 1, 'SPY', '2020-01-01', '2020-01-31')
        self.assertEqual((stats['checks'], stats['gloomy'], stats['changes']), (10, 5, 7))
        self.assertFalse(study.state_stop({'a': stats}))
        self.assertTrue(study.state_stop({'a': {**stats, 'changes': 5}, 'b': {'share': 0.95, 'changes': 9}}))


if __name__ == '__main__':
    unittest.main()
