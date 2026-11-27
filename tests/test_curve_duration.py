"""treasury-curve-duration (#1042): the publication lag, the trailing median, staleness and no lookahead.

Offline: the spread is synthetic or the committed snapshot; no prices are read."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import usable_spread

SESSIONS = pd.bdate_range('2010-01-04', periods=400)


def panel(index=SESSIONS) -> dict:
    close = pd.DataFrame({'IEF': 100.0, 'BIL': 50.0}, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def run(spread: pd.Series, **kw) -> pd.DataFrame:
    params = {'window': 5, 'rebalance': 1, **kw}
    return STRATEGIES['curve_duration'](panel(), spread_loader=lambda _s: spread, **params)


class UsableSpread(unittest.TestCase):
    def test_an_observation_is_used_from_the_second_session_after_its_date(self):
        spread = pd.Series(1.0, index=SESSIONS[:50])
        spread.iloc[49] = 9.0  # the one value above its median
        state = usable_spread(spread, SESSIONS, window=5, lag=2, max_stale=10)
        self.assertEqual(state.iloc[50], 0.0)   # first session after: not yet
        self.assertEqual(state.iloc[51], 1.0)   # second session after: used

    def test_the_median_needs_a_full_window(self):
        spread = pd.Series(np.arange(10.0), index=SESSIONS[:10])
        state = usable_spread(spread, SESSIONS, window=5, lag=1, max_stale=100)
        self.assertTrue(state.iloc[:5].isna().all())  # observation 4 is the first with 5 values, used on session 5
        self.assertEqual(state.iloc[5], 1.0)

    def test_strictly_above_the_median(self):
        spread = pd.Series(2.0, index=SESSIONS[:20])
        state = usable_spread(spread, SESSIONS, window=5, lag=1, max_stale=100)
        self.assertEqual(state.iloc[10], 0.0)  # equal to the median is not above it

    def test_a_stale_observation_gives_no_signal(self):
        spread = pd.Series(np.arange(30.0), index=SESSIONS[:30])
        state = usable_spread(spread, SESSIONS, window=5, lag=2, max_stale=10)
        self.assertEqual(state.iloc[31], 1.0)
        self.assertEqual(state.iloc[29 + 10], 1.0)
        self.assertTrue(np.isnan(state.iloc[29 + 11]))

    def test_holiday_rows_are_dropped_before_the_median(self):
        spread = pd.Series([1.0, np.nan, 1.0, 1.0, 1.0, 5.0], index=SESSIONS[:6])
        state = usable_spread(spread, SESSIONS, window=5, lag=1, max_stale=10)
        self.assertEqual(state.iloc[6], 1.0)


class CurveDuration(unittest.TestCase):
    def test_holds_ief_above_the_median_and_bil_otherwise(self):
        spread = pd.Series(np.r_[np.zeros(100), np.ones(100), np.zeros(200)], index=SESSIONS)
        w = run(spread)
        self.assertEqual(w['BIL'].iloc[90], 1.0)
        self.assertEqual(w['IEF'].iloc[102], 1.0)  # observation 100 used from session 102
        self.assertEqual(w['BIL'].iloc[101], 1.0)
        self.assertTrue((w.sum(axis=1) == 1.0).all())

    def test_bil_when_not_warm_and_cash_before_a_fund_lists(self):
        spread = pd.Series(np.arange(400.0), index=SESSIONS)
        p = panel()
        p['close'].loc[SESSIONS[:3], 'BIL'] = np.nan
        w = STRATEGIES['curve_duration'](p, window=50, rebalance=1, spread_loader=lambda _s: spread)
        self.assertEqual(w.iloc[0].sum(), 0.0)
        self.assertEqual(w['BIL'].iloc[10], 1.0)
        self.assertEqual(w['IEF'].iloc[60], 1.0)

    def test_no_lookahead(self):
        rng = np.random.default_rng(7)
        spread = pd.Series(rng.normal(size=400).cumsum(), index=SESSIONS)
        full = run(spread, window=20, rebalance=21)
        for cut in (100, 237, 350):
            part = run(spread.iloc[:cut], window=20, rebalance=21)
            pd.testing.assert_frame_equal(full.iloc[:cut + 1], part.iloc[:cut + 1])

    def test_monthly_check(self):
        spread = pd.Series(np.r_[np.zeros(100), np.arange(1.0, 301.0)], index=SESSIONS)
        w = run(spread, rebalance=21)
        self.assertEqual(w['IEF'].iloc[102:105].tolist(), [0.0, 0.0, 0.0])  # held until row 105 = 5 x 21
        self.assertEqual(w['IEF'].iloc[105], 1.0)


class Spec(unittest.TestCase):
    def test_the_experiment_loads_with_three_trials(self):
        exp = registry.Experiment.load('treasury-curve-duration')
        self.assertFalse(getattr(exp, 'refused', None))
        self.assertFalse(exp.live)
        self.assertEqual([c['window'] for c in exp.configs()], [252, 756, 1260])
        self.assertIn(exp.strategy, STRATEGIES)

    def test_the_committed_snapshot_covers_the_dev_window(self):
        spread = data.fred('T10Y3M')
        self.assertLessEqual(spread.index[0], pd.Timestamp('1982-01-04'))
        self.assertGreaterEqual(spread.index[-1], pd.Timestamp('2026-09-30'))
        self.assertGreater(len(spread.loc[:'2007-05-31']), 1260)


if __name__ == '__main__':
    unittest.main()
