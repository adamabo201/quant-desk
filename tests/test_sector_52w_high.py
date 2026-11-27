"""sector-52w-high-rotation (queue row 18): the nearness ranking, ties, warm-up, no lookahead, and the overlap check.

Offline: prices and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import sector_52w_overlap as overlap

SESSIONS = pd.bdate_range('2010-01-04', periods=400)
FUNDS = ['XLB', 'XLE', 'XLF', 'XLI', 'XLK']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def run(close: pd.DataFrame, **kw) -> pd.DataFrame:
    params = {'window': 20, 'top': 2, 'rebalance': 1, **kw}
    return STRATEGIES['sector_52w_high'](panel(close), **params)


class Sector52wHigh(unittest.TestCase):
    def test_holds_the_funds_nearest_their_high(self):
        t = np.arange(400.0)
        close = pd.DataFrame({'XLB': 100 - 0.05 * t, 'XLE': 100 + 0.1 * t, 'XLF': 100 + 0.0 * t,
                              'XLI': 100 + 20 * np.sin(t / 10), 'XLK': 100 + 0.2 * t}, index=SESSIONS)
        close.loc[SESSIONS[300]:, 'XLF'] = 80.0  # falls 20% below its high and stays there
        w = run(close, window=100)
        self.assertEqual(w.iloc[350][w.iloc[350] > 0].index.tolist(), ['XLE', 'XLK'])
        self.assertAlmostEqual(w.iloc[350].sum(), 1.0)
        self.assertEqual(w.iloc[350]['XLF'], 0.0)

    def test_ties_go_to_the_alphabetically_first_and_cash_before_warm(self):
        close = pd.DataFrame(100.0, index=SESSIONS, columns=FUNDS[::-1])  # every fund at its high, reversed order
        w = run(close)
        self.assertEqual(w.iloc[:19].abs().sum().sum(), 0.0)  # fewer than 20 closes: nothing ranked
        held = w.iloc[50][w.iloc[50] > 0].index.tolist()
        self.assertEqual(sorted(held), ['XLB', 'XLE'])
        self.assertEqual(w.columns.tolist(), FUNDS[::-1])

    def test_a_fund_without_history_or_a_price_is_not_ranked(self):
        close = pd.DataFrame(100.0, index=SESSIONS, columns=FUNDS)
        close.loc[:SESSIONS[99], 'XLB'] = np.nan  # lists at row 100
        close.loc[SESSIONS[200], 'XLE'] = np.nan  # no price that day
        w = run(close)
        self.assertEqual(w['XLB'].iloc[110], 0.0)  # 11 closes < 20
        self.assertEqual(w['XLB'].iloc[130], 0.5)
        self.assertEqual(w['XLE'].iloc[200], 0.0)
        self.assertEqual(w.iloc[200][w.iloc[200] > 0].index.tolist(), ['XLB', 'XLF'])

    def test_unfilled_slots_are_cash(self):
        close = pd.DataFrame(100.0, index=SESSIONS, columns=['XLB', 'XLE'])
        close.loc[:SESSIONS[199], 'XLE'] = np.nan
        w = run(close, top=3)
        self.assertAlmostEqual(w.iloc[100].sum(), 1 / 3)
        self.assertAlmostEqual(w.iloc[300].sum(), 2 / 3)

    def test_no_lookahead(self):
        rng = np.random.default_rng(18)
        close = pd.DataFrame(np.exp(rng.normal(scale=0.01, size=(400, 5)).cumsum(axis=0)) * 100, index=SESSIONS,
                             columns=FUNDS)
        full = run(close, window=60, rebalance=21)
        for cut in (100, 237, 350):
            part = run(close.iloc[:cut], window=60, rebalance=21)
            pd.testing.assert_frame_equal(full.iloc[:cut], part.iloc[:cut])


class Overlap(unittest.TestCase):
    def test_counts_identical_sets_and_common_slots(self):
        a = [frozenset('AB'), frozenset('AB'), frozenset('AC'), frozenset('A')]
        b = [frozenset('AB'), frozenset('BA'), frozenset('BD'), frozenset('AB')]
        out = overlap.overlap(a, b, 2)
        self.assertEqual(out['checks'], 3)  # the fourth holds one fund only
        self.assertEqual(out['identical'], round(2 / 3, 4))
        self.assertEqual(out['slots_in_common'], round(4 / 6, 4))
        self.assertFalse(out['over_limit'])
        self.assertIsNone(overlap.overlap([], [], 2)['identical'])

    def test_picks_read_the_check_rows_inside_the_window(self):
        w = pd.DataFrame({'A': [1.0, 1.0, 0.0, 0.0, 1.0], 'B': [0.0, 0.0, 1.0, 1.0, 0.0]},
                         index=pd.bdate_range('2020-01-01', periods=5))
        self.assertEqual(overlap.picks(w, 2, '2020-01-02', '2020-01-07'), [frozenset('B'), frozenset('A')])

    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('sector-52w-high-rotation')
        index = pd.bdate_range('1998-12-22', '2026-10-30')
        rng = np.random.default_rng(52)
        close = pd.DataFrame(np.exp(rng.normal(0.0003, 0.01, size=(len(index), 9)).cumsum(axis=0)) * 100,
                             index=index, columns=exp.universe)
        tbill = pd.Series(2.0, index=index)
        out = overlap.study(exp, panel(close), tbill)
        self.assertEqual(sorted(out['top']), ['2', '3'])
        self.assertGreater(out['top']['2']['checks'], 300)
        self.assertIn('tbill_mean_dev', out)
        self.assertEqual(out['dev'], ['2000-01-03', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
