"""dollar-cycle-em-equity (queue row 15): the dollar rule, its lag, no lookahead, and the overlap kill-check.

Offline: the dollar index, prices and T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import dollar_em_overlap as overlap

SESSIONS = pd.bdate_range('2010-01-04', periods=400)


def panel(index=SESSIONS, eem=100.0) -> dict:
    close = pd.DataFrame({'EEM': eem, 'BIL': 50.0}, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def run(dollar: pd.Series, p=None, **kw) -> pd.DataFrame:
    params = {'window': 5, 'rebalance': 1, **kw}
    return STRATEGIES['dollar_em'](p or panel(), dollar_loader=lambda _s: dollar, **params)


class DollarEm(unittest.TestCase):
    def test_holds_eem_when_the_dollar_is_below_its_mean_and_bil_otherwise(self):
        dollar = pd.Series(np.r_[np.full(100, 90.0), np.full(100, 95.0), np.full(200, 85.0)], index=SESSIONS)
        w = run(dollar)
        self.assertEqual(w['BIL'].iloc[150], 1.0)  # high and flat: not below its mean
        self.assertEqual(w['BIL'].iloc[201], 1.0)  # observation 200 (lower) not usable yet
        self.assertEqual(w['EEM'].iloc[202], 1.0)  # used from the second session after its date
        self.assertTrue((w.sum(axis=1) == 1.0).all())

    def test_bil_when_not_warm_or_stale_and_cash_before_a_fund_lists(self):
        dollar = pd.Series(np.arange(400.0, 0.0, -1.0), index=SESSIONS).iloc[:300]  # falling, ends at row 299
        p = panel()
        p['close'].loc[SESSIONS[:3], 'BIL'] = np.nan
        w = run(dollar, p, window=50)
        self.assertEqual(w.iloc[0].sum(), 0.0)
        self.assertEqual(w['BIL'].iloc[10], 1.0)
        self.assertEqual(w['EEM'].iloc[60], 1.0)
        self.assertEqual(w['EEM'].iloc[299 + 10], 1.0)
        self.assertEqual(w['BIL'].iloc[299 + 11], 1.0)  # more than 10 sessions old: BIL, never EEM

    def test_dollar_only_days_never_enter_the_panel(self):
        days = pd.bdate_range('2010-01-04', periods=420)  # a calendar with days the panel does not have
        dollar = pd.Series(np.arange(420.0, 0.0, -1.0), index=days)
        w = run(dollar)
        self.assertTrue(w.index.equals(SESSIONS))

    def test_no_lookahead(self):
        rng = np.random.default_rng(15)
        dollar = pd.Series(rng.normal(scale=0.5, size=400).cumsum() + 90, index=SESSIONS)
        full = run(dollar, window=126, rebalance=21)
        for cut in (150, 237, 350):
            part = run(dollar.iloc[:cut], window=126, rebalance=21)
            pd.testing.assert_frame_equal(full.iloc[:cut + 1], part.iloc[:cut + 1])
            short = run(dollar, panel(SESSIONS[:cut]), window=126, rebalance=21)  # develop's truncated panel
            pd.testing.assert_frame_equal(full.iloc[:cut], short)

    def test_monthly_check(self):
        dollar = pd.Series(np.r_[np.full(100, 95.0), np.full(300, 85.0)], index=SESSIONS)  # usable from row 102
        w = run(dollar, rebalance=21)
        self.assertEqual(w['EEM'].iloc[102:105].tolist(), [0.0] * 3)  # held until row 105 = 5 x 21
        self.assertEqual(w['EEM'].iloc[105], 1.0)


class Overlap(unittest.TestCase):
    def test_trend_state_is_strictly_above_the_trailing_mean(self):
        close = pd.Series([1.0, 1, 1, 2, 1, 1], index=SESSIONS[:6])
        state = overlap.trend_state(close, 3)
        self.assertTrue(state.iloc[:2].isna().all())
        self.assertEqual(state.iloc[2:].tolist(), [0.0, 1.0, 0.0, 0.0])

    def test_agreement_counts_only_sessions_where_both_are_defined(self):
        a = pd.Series([1.0, 0.0, np.nan, 1.0, 0.0], index=SESSIONS[:5])
        b = pd.Series([1.0, 1.0, 1.0, np.nan, 0.0], index=SESSIONS[:5])
        self.assertEqual(overlap.agreement(a, b), (round(2 / 3, 4), 3))
        self.assertEqual(overlap.agreement(a * np.nan, b), (None, 0))

    def test_study_on_synthetic_inputs_reports_both_windows_and_the_bill_rate(self):
        exp = registry.Experiment.load('dollar-cycle-em-equity')
        days = pd.bdate_range('1993-01-04', '2026-12-31')
        rng = np.random.default_rng(1)
        eem = pd.Series(np.exp(rng.normal(0, 0.01, len(days)).cumsum()) * 100, index=days)
        p = panel(days, eem=eem)
        dollar = 1000 / eem  # the dollar mirrors EEM: high agreement with its trend
        out = overlap.study(exp, dollar=dollar, prices=p, tbill=pd.Series(0.03, index=days))
        self.assertEqual(set(out['windows']), {'126', '252'})
        self.assertEqual(out['tbill_mean_dev'], 0.03)
        for w in out['windows'].values():
            self.assertGreater(w['sessions'], 7000)
            self.assertGreater(w['agreement'], 0.5)
        self.assertEqual(out['dev'], ['1995-01-03', '2026-10-22'])


class Spec(unittest.TestCase):
    def test_the_experiment_loads_with_two_trials_and_a_pinned_forward_holdout(self):
        exp = registry.Experiment.load('dollar-cycle-em-equity')
        self.assertFalse(getattr(exp, 'refused', None))
        self.assertFalse(exp.live)
        self.assertEqual(sorted(c['window'] for c in exp.configs()), [126, 252])
        self.assertEqual({c['series'] for c in exp.configs()}, {'DX-Y.NYB'})
        self.assertEqual(exp.proxies, {'EEM': 'VEIEX', 'BIL': 'VFISX'})
        self.assertEqual(tuple(exp.holdout), ('2026-10-26', '2027-10-29'))
        self.assertIn(exp.strategy, STRATEGIES)


if __name__ == '__main__':
    unittest.main()
