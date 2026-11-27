"""gold-real-rate-timing (queue row 13): the publication lag, the below-its-mean rule, staleness and no lookahead.

Offline: the real yield is synthetic or the committed snapshot; no prices are read."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import real_rate_state

SESSIONS = pd.bdate_range('2010-01-04', periods=400)


def panel(index=SESSIONS) -> dict:
    close = pd.DataFrame({'GLD': 100.0, 'BIL': 50.0}, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def run(rate: pd.Series, p=None, **kw) -> pd.DataFrame:
    params = {'window': 5, 'rebalance': 1, **kw}
    return STRATEGIES['gold_real_rate'](p or panel(), rate_loader=lambda _s: rate, **params)


class RealRateState(unittest.TestCase):
    def test_an_observation_is_used_from_the_second_session_after_its_date(self):
        rate = pd.Series(2.0, index=SESSIONS[:50])
        rate.iloc[49] = 1.0  # below its mean: risk-on
        state = real_rate_state(rate, SESSIONS, window=5, lag=2, max_stale=10)
        self.assertEqual(state.iloc[50], 0.0)   # first session after: not yet
        self.assertEqual(state.iloc[51], 1.0)   # second session after: used

    def test_strictly_below_the_mean_is_risk_on(self):
        def last(values):  # the state of the last observation, window 5, used from the next session
            rate = pd.Series(values, index=SESSIONS[:len(values)], dtype=float)
            return real_rate_state(rate, SESSIONS, window=5, lag=1, max_stale=100).iloc[len(values)]
        self.assertEqual(last([2.0] * 10), 0.0)                 # equal to the mean
        self.assertEqual(last(np.arange(10.0)), 0.0)            # rising: above the mean
        self.assertEqual(last(np.arange(10.0, 0.0, -1.0)), 1.0)  # falling: below the mean
        self.assertEqual(last([0, 0, 0, 0, 10, 10, 0, 0, 4]), 1.0)    # below the mean 4.8, equal to the median 4
        self.assertEqual(last([0, 0, 0, 0, 10, 10, 10, 0, 9]), 0.0)   # mean 7.8: 9 is above it, below the median

    def test_the_mean_needs_to_be_warm(self):
        rate = pd.Series(np.arange(10.0, 0.0, -1.0), index=SESSIONS[:10])
        state = real_rate_state(rate, SESSIONS, window=5, lag=1, max_stale=100)
        self.assertTrue(state.iloc[:5].isna().all())  # observation 4 is the first with 5 valid ones
        self.assertEqual(state.iloc[5], 1.0)

    def test_a_stale_observation_gives_no_signal(self):
        rate = pd.Series(np.arange(30.0, 0.0, -1.0), index=SESSIONS[:30])
        state = real_rate_state(rate, SESSIONS, window=5, lag=2, max_stale=10)
        self.assertEqual(state.iloc[31], 1.0)
        self.assertEqual(state.iloc[29 + 10], 1.0)
        self.assertTrue(np.isnan(state.iloc[29 + 11]))

    def test_holiday_rows_are_dropped(self):
        rate = pd.Series([5.0, np.nan, 5.0, 5.0, 5.0, 5.0, 1.0], index=SESSIONS[:7])
        state = real_rate_state(rate, SESSIONS, window=5, lag=1, max_stale=10)
        self.assertEqual(state.iloc[7], 1.0)  # five valid rows by observation 6: warm


class GoldRealRate(unittest.TestCase):
    def test_holds_gld_when_risk_on_and_bil_otherwise(self):
        rate = pd.Series(np.r_[np.full(100, 2.0), np.full(100, 3.0), np.full(200, 1.0)], index=SESSIONS)
        w = run(rate)
        self.assertEqual(w['BIL'].iloc[150], 1.0)  # high and flat: not below its mean
        self.assertEqual(w['GLD'].iloc[202], 1.0)  # observation 200 (lower) used from session 202
        self.assertEqual(w['BIL'].iloc[201], 1.0)
        self.assertTrue((w.sum(axis=1) == 1.0).all())

    def test_bil_when_not_warm_and_cash_before_a_fund_lists(self):
        rate = pd.Series(np.arange(400.0, 0.0, -1.0), index=SESSIONS)
        p = panel()
        p['close'].loc[SESSIONS[:3], 'BIL'] = np.nan
        w = run(rate, p, window=50)
        self.assertEqual(w.iloc[0].sum(), 0.0)
        self.assertEqual(w['BIL'].iloc[10], 1.0)
        self.assertEqual(w['GLD'].iloc[60], 1.0)

    def test_no_lookahead(self):
        rng = np.random.default_rng(13)
        rate = pd.Series(rng.normal(scale=0.05, size=400).cumsum() + 1, index=SESSIONS)
        full = run(rate, window=63, rebalance=21)
        for cut in (100, 237, 350):
            part = run(rate.iloc[:cut], window=63, rebalance=21)
            pd.testing.assert_frame_equal(full.iloc[:cut + 1], part.iloc[:cut + 1])

    def test_monthly_check(self):
        rate = pd.Series(np.r_[np.full(100, 5.0), np.full(300, 1.0)], index=SESSIONS)  # usable from row 102
        w = run(rate, rebalance=21)
        self.assertEqual(w['GLD'].iloc[102:105].tolist(), [0.0, 0.0, 0.0])  # held until row 105 = 5 x 21
        self.assertEqual(w['GLD'].iloc[105], 1.0)


class Spec(unittest.TestCase):
    def test_the_experiment_loads_with_one_frozen_trial(self):
        exp = registry.Experiment.load('gold-real-rate-timing')
        self.assertFalse(getattr(exp, 'refused', None))
        self.assertFalse(exp.live)
        self.assertEqual(len(exp.configs()), 1)
        self.assertEqual(exp.configs()[0]['window'], 63)
        self.assertEqual(exp.configs()[0]['series'], 'DFII10')
        self.assertIn(exp.strategy, STRATEGIES)

    def test_the_committed_snapshot_covers_the_dev_window(self):
        rate = data.fred('DFII10')
        self.assertLessEqual(rate.index[0], pd.Timestamp('2003-01-02'))
        self.assertGreaterEqual(rate.index[-1], pd.Timestamp('2026-10-20'))
        self.assertGreater(len(rate.loc[:'2004-12-31'].dropna()), 63)


if __name__ == '__main__':
    unittest.main()
