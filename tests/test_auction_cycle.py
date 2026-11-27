"""treasury-auction-cycle (queue row 36): the window, its timing, overlapping windows, no lookahead, the snapshot, and
the costs study. Offline: prices, auction days and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import json
import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import treasury_auction_costs as costs

RULE = STRATEGIES['auction_cycle']
INDEX = pd.bdate_range('2020-01-01', periods=60)


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(index=INDEX) -> pd.DataFrame:
    return pd.DataFrame({'IEF': 100.0, 'BIL': 100.0}, index=index)


class Rule(unittest.TestCase):
    def test_bil_over_the_window_set_at_the_prior_close(self):
        w = RULE(panel(prices()), window=3, auctions=[INDEX[20]])
        held_bil = w['BIL'].shift(1).fillna(0)                    # the sessions whose return it holds in BIL
        self.assertEqual(list(held_bil.iloc[17:22]), [0, 1, 1, 1, 0])
        self.assertTrue((w.sum(axis=1) == 1).all())

    def test_overlapping_windows_merge_and_off_panel_days_are_skipped(self):
        w = RULE(panel(prices()), window=5, auctions=[INDEX[20], INDEX[22], '2019-12-01'])
        held_bil = w['BIL'].shift(1).fillna(0)
        self.assertEqual(int(held_bil.sum()), 7)                  # sessions 16..22

    def test_no_lookahead(self):
        index = pd.bdate_range('2015-01-01', periods=600)
        auctions = list(index[10::21])
        full = RULE(panel(prices(index)), auctions=auctions)
        for cut in (100, 333, 500):
            part = RULE(panel(prices(index[:cut])), auctions=auctions)
            pd.testing.assert_frame_equal(full.iloc[:cut - 1], part.iloc[:-1])

    def test_the_snapshot_is_nominal_ten_year_notes_in_order(self):
        snap = json.loads(costs.SNAPSHOT.read_text())
        days = [a['auction_date'] for a in snap['auctions']]
        self.assertEqual(days, sorted(days))
        self.assertIn('inflation_index_security:eq:No', snap['filter'])
        per_year = pd.Series(pd.to_datetime(days).year).value_counts()
        self.assertTrue((per_year.loc[2009:2025] >= 12).all())


class Costs(unittest.TestCase):
    def test_window_gain_is_bil_minus_ief_over_the_window(self):
        index = pd.bdate_range('2020-01-01', periods=30)
        ief = pd.Series(100.0, index=index)
        ief.iloc[10:13] = [99.0, 98.0, 97.0]                      # IEF falls into the auction on session 12
        close = pd.DataFrame({'IEF': ief, 'BIL': 100.0})
        g = costs.window_gains(close, [index[12]], 3, '2020-01-01', '2020-12-31')
        self.assertAlmostEqual(g.iloc[0], 0.03, places=6)

    def test_stop_rule(self):
        self.assertTrue(costs.costs_stop({'5': 0.001, '3': 0.002}, 0.0032))
        self.assertFalse(costs.costs_stop({'5': 0.004, '3': 0.001}, 0.0032))

    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('treasury-auction-cycle')
        index = pd.bdate_range('1991-10-28', '2026-10-30')
        rng = np.random.default_rng(136)
        close = pd.DataFrame({'IEF': 100 * np.exp(rng.normal(0.0001, 0.004, len(index)).cumsum()),
                              'BIL': 100 * np.exp(np.full(len(index), 0.0001).cumsum())}, index=index)
        auctions = [d.strftime('%Y-%m-%d') for d in index[15::21]]
        out = costs.study(exp, panel(close), auctions, pd.Series(2.0, index=index))
        self.assertEqual(sorted(out['window']), ['3', '5'])
        self.assertAlmostEqual(out['stressed_round_trip'], 0.0032)
        self.assertGreater(out['window']['5']['auctions'], 300)
        self.assertEqual(out['dev'], ['1992-01-02', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
