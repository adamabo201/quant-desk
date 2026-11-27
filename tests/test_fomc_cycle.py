"""fomc-cycle-even-weeks (queue row 34): cycle weeks, day -1, long gaps, the rule's timing, no lookahead, the snapshot,
and the overlap study. Offline: prices, statement days and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import json
import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import FOMC_SNAPSHOT, fomc_cycle_week
from lab.research.studies import fomc_cycle_overlap as overlap

RULE = STRATEGIES['fomc_cycle']
INDEX = pd.bdate_range('2020-01-01', periods=120)


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(index=INDEX) -> pd.DataFrame:
    return pd.DataFrame({'SPY': 100.0, 'BIL': 100.0}, index=index)


class CycleWeek(unittest.TestCase):
    statements = [INDEX[10], INDEX[60]]

    def test_weeks_count_from_the_statement_with_day_minus_one_in_week_zero(self):
        week = fomc_cycle_week(INDEX, self.statements)
        self.assertTrue(week.iloc[:9].isna().all())          # before day -1 of the first statement
        self.assertEqual(list(week.iloc[9:15]), [0, 0, 0, 0, 0, 1])   # days -1..3, then day 4 opens week 1
        self.assertEqual(week.iloc[10 + 9], 2)               # day 9
        self.assertEqual(week.iloc[59], 0)                   # day -1 of the next statement
        self.assertEqual(week.iloc[58], 9)                   # day 48: a long cycle runs past week 6

    def test_statement_days_outside_the_index_are_skipped(self):
        week = fomc_cycle_week(INDEX, ['2019-06-01', INDEX[10]])
        self.assertTrue(week.iloc[:9].isna().all())


class Rule(unittest.TestCase):
    statements = [INDEX[10], INDEX[60]]

    def test_target_is_set_at_the_prior_close(self):
        w = RULE(panel(prices()), weeks=[0, 2], statements=self.statements)
        self.assertEqual(w['SPY'].iloc[8], 1)    # set at close of day -2: held over day -1
        self.assertEqual(w['BIL'].iloc[7], 1)
        self.assertEqual(w['SPY'].iloc[13], 0)   # held over day 4 (week 1): BIL
        self.assertEqual(w['SPY'].iloc[18], 1)   # held over day 9 (week 2)
        self.assertTrue((w.sum(axis=1) == 1).all())

    def test_all_even_weeks_include_week_four_and_six(self):
        w = RULE(panel(prices()), weeks=[0, 2, 4, 6], statements=self.statements)
        self.assertEqual(w['SPY'].iloc[10 + 19 - 1], 1)    # day 19 is week 4
        self.assertEqual(w['SPY'].iloc[10 + 29 - 1], 1)    # day 29 is week 6
        self.assertEqual(w['SPY'].iloc[10 + 34 - 1], 0)    # day 34 is week 7

    def test_no_lookahead(self):
        index = pd.bdate_range('2015-01-01', periods=800)
        statements = list(index[::33][1:])
        full = RULE(panel(prices(index)), statements=statements)
        for cut in (200, 451, 700):
            part = RULE(panel(prices(index[:cut])), statements=statements)
            # the last row's target is for a session not in the panel yet
            pd.testing.assert_frame_equal(full.iloc[:cut - 1], part.iloc[:-1])

    def test_the_snapshot_has_eight_statements_a_year(self):
        days = json.loads(FOMC_SNAPSHOT.read_text())
        years = pd.Series(pd.to_datetime(days).year).value_counts()
        self.assertTrue((years == 8).all())
        self.assertEqual(days, sorted(days))


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('fomc-cycle-even-weeks')
        index = pd.bdate_range('1999-06-01', '2026-10-30')
        rng = np.random.default_rng(134)
        close = pd.DataFrame({'SPY': 100 * np.exp(rng.normal(0.0003, 0.011, len(index)).cumsum()),
                              'BIL': 100 * np.exp(np.full(len(index), 0.0001).cumsum())}, index=index)
        statements = [d.strftime('%Y-%m-%d') for d in index[30::33]]
        out = overlap.study(exp, panel(close), statements, pd.Series(2.0, index=index))
        self.assertEqual(sorted(out['weeks']), ['0,2', '0,2,4,6'])
        self.assertGreater(out['weeks']['0,2,4,6']['in_market_share'], out['weeks']['0,2']['in_market_share'])
        self.assertLess(out['weeks']['0,2,4,6']['calendar_share'], 0.6)
        self.assertFalse(out['all_over_limit'])
        self.assertEqual(out['dev'], ['2000-01-03', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
