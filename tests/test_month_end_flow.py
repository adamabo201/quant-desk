"""month-end-rebalancing-flow (queue row 28): the session count to month end (including a cut-off last month), the
window, the threshold, the unconditional variants, no lookahead, and the calendar check study. Offline: prices and the
T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import sessions_from_end
from lab.research.studies import month_end_flow_check as check

FLOW = STRATEGIES['month_end_flow']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(spy_step: float, index=None) -> pd.DataFrame:
    index = index if index is not None else pd.bdate_range('2020-01-01', '2020-03-31')
    n = np.arange(len(index))
    return pd.DataFrame({'SPY': 100 * (1 + spy_step) ** n, 'IEF': 100.0, 'BIL': 100.0}, index=index)


class SessionsFromEnd(unittest.TestCase):
    def test_counts_down_to_the_last_session(self):
        left = sessions_from_end(pd.bdate_range('2020-02-01', '2020-03-31'))
        self.assertEqual(left.loc['2020-02-28'], 0)
        self.assertEqual(left.loc['2020-02-21'], 5)
        self.assertEqual(left.loc['2020-03-31'], 0)

    def test_a_cut_off_last_month_counts_the_sessions_still_to_come(self):
        left = sessions_from_end(pd.bdate_range('2026-10-01', '2026-10-22'))
        self.assertEqual(left.iloc[-1], 6)   # Oct 23, 26-30
        left = sessions_from_end(pd.bdate_range('2026-11-02', '2026-11-20'))
        self.assertEqual(left.iloc[-1], 5)   # Nov 23-25, 27, 30: Thanksgiving (11-26) is not a session


class Rule(unittest.TestCase):
    def test_stocks_ahead_holds_bonds_in_the_last_five_sessions_only(self):
        w = FLOW(panel(prices(0.002)), threshold=0.0, window=5)
        held = w.loc['2020-02-19':'2020-03-02']
        self.assertEqual(list(held['IEF']), [0, 0, 1, 1, 1, 1, 1, 0, 0])
        self.assertTrue((held.sum(axis=1) == 1).all())
        self.assertEqual(w.loc['2020-01-24', 'BIL'], 1)   # no prior month-end close yet: cash

    def test_stocks_behind_holds_stocks(self):
        w = FLOW(panel(prices(-0.002)), threshold=0.0, window=5)
        self.assertEqual(w.loc['2020-02-24', 'SPY'], 1)

    def test_threshold_keeps_cash_on_small_gaps(self):
        w = FLOW(panel(prices(0.0005)), threshold=0.02, window=5)   # about +0.7% by the decision day
        self.assertEqual(w.loc['2020-02-24', 'BIL'], 1)
        w = FLOW(panel(prices(0.002)), threshold=0.02, window=5)    # about +3%
        self.assertEqual(w.loc['2020-02-24', 'IEF'], 1)

    def test_unconditional_variants(self):
        w = FLOW(panel(prices(0.002)), mode='always_equity', window=5)
        self.assertEqual(w.loc['2020-02-24', 'SPY'], 1)
        self.assertEqual(w.loc['2020-01-24', 'SPY'], 1)   # needs no gap
        w = FLOW(panel(prices(0.002)), mode='always_bond', window=5)
        self.assertEqual(w.loc['2020-02-24', 'IEF'], 1)

    def test_no_lookahead(self):
        rng = np.random.default_rng(28)
        idx = pd.bdate_range('2019-01-01', '2021-12-31')
        c = pd.DataFrame({'SPY': 100 * np.exp(rng.normal(0, 0.01, len(idx)).cumsum()),
                          'IEF': 100 * np.exp(rng.normal(0, 0.004, len(idx)).cumsum()), 'BIL': 100.0}, index=idx)
        full = FLOW(panel(c), threshold=0.0)
        for cut in (300, 451, 600):
            part = FLOW(panel(c.iloc[:cut]), threshold=0.0)
            # every finished month matches; the cut-off month's end is estimated from the calendar
            done = idx[:cut][idx[:cut].to_period('M') < idx[cut - 1].to_period('M')]
            pd.testing.assert_frame_equal(full.loc[done], part.loc[done])


class CalendarCheck(unittest.TestCase):
    def test_stop_rule(self):
        self.assertTrue(check.calendar_stop({'a': 0.01}, {'x': 0.006, 'y': 0.0})[0])
        self.assertFalse(check.calendar_stop({'a': 0.01, 'b': -0.01}, {'x': 0.004, 'y': -0.002})[0])
        self.assertTrue(check.calendar_stop({'a': -0.001}, {'x': -0.01})[0])

    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('month-end-rebalancing-flow')
        index = pd.bdate_range('1991-10-28', '2026-10-30')
        rng = np.random.default_rng(128)
        close = pd.DataFrame({'SPY': 100 * np.exp(rng.normal(0.0003, 0.011, len(index)).cumsum()),
                              'IEF': 100 * np.exp(rng.normal(0.0001, 0.004, len(index)).cumsum()),
                              'BIL': 100 * np.exp(np.full(len(index), 0.0001).cumsum())}, index=index)
        out = check.study(exp, panel(close), pd.Series(2.0, index=index))
        self.assertEqual(sorted(out['trials_dev']), ['threshold=0.0', 'threshold=0.02'])
        self.assertEqual(sorted(out['unconditional_dev']), ['always_bond', 'always_equity'])
        self.assertIn('sharpe', out['sixty_forty_dev'])
        self.assertIsInstance(out['stop'], bool)
        self.assertEqual(out['dev'], ['1992-01-02', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
