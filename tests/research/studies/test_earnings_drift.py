"""lab/research/studies/earnings_drift.py on hand-built closes and events (no network)."""
import unittest

import numpy as np
import pandas as pd

from lab.research.studies import earnings_drift as st

DAYS = pd.bdate_range('2025-01-06', periods=12)
SPY = pd.Series(np.full(12, 100.0), index=DAYS)


class Timing(unittest.TestCase):
    def test_a_release_before_the_close_reacts_that_day_after_it_the_next(self):
        self.assertEqual(st.reaction_index(pd.Timestamp('2025-01-07 08:00'), DAYS), 1)
        self.assertEqual(st.reaction_index(pd.Timestamp('2025-01-07 16:05'), DAYS), 2)
        self.assertEqual(st.reaction_index(pd.Timestamp('2025-01-10 17:00'), DAYS), 5)   # a Friday evening: Monday
        self.assertIsNone(st.reaction_index(pd.Timestamp('2030-01-01 08:00'), DAYS))

    def test_a_reaction_is_against_spy_and_needs_membership_and_prices(self):
        closes = pd.Series([100.0, 110.0, 110.0], index=DAYS[:3])
        spy = SPY.copy()
        spy.iloc[1] = 102.0
        got = st.reactions([pd.Timestamp('2025-01-07 08:00')], closes, spy, lambda d: True)
        self.assertAlmostEqual(got[0]['reaction'], 0.08)
        self.assertEqual(st.reactions([pd.Timestamp('2025-01-07 08:00')], closes, spy, lambda d: False), [])
        self.assertEqual(st.reactions([pd.Timestamp('2025-01-06 08:00')], closes, spy, lambda d: True), [])  # no prior close
        self.assertEqual(st.reactions([pd.Timestamp('2025-01-14 08:00')], closes, spy, lambda d: True), [])  # not trading


class Positions(unittest.TestCase):
    closes = np.array([100, 110, 110, 121, 121, 121, 121, 121, 121, 121, 121, 121], float)
    spy = np.full(12, 100.0)

    def test_it_enters_at_the_close_after_the_reaction_so_the_reaction_earns_nothing(self):
        start, net = st.position_path(self.closes, self.spy, 1, 2, 1, 0.0, 0.0)
        self.assertEqual(start, 3)
        self.assertAlmostEqual(net[0], 0.10)          # 110 to 121, the session after entry
        self.assertAlmostEqual(net[1], 0.0)
        self.assertEqual(len(net), 2)

    def test_reaction_close_entry_timing_enters_at_reaction_close(self):
        start, net = st.position_path(self.closes, self.spy, 1, 2, 1, 0.0, 0.0, entry_at='reaction_close')
        self.assertEqual(start, 2)
        self.assertAlmostEqual(net[0], 0.0)           # 110 to 110 on index 2
        self.assertAlmostEqual(net[1], 0.10)          # 110 to 121 on index 3
        self.assertEqual(len(net), 2)

    def test_costs_fall_on_entry_and_exit_and_a_short_pays_borrow(self):
        _, net = st.position_path(self.closes, self.spy, 1, 2, -1, 0.001, 0.252)
        self.assertAlmostEqual(net[0], -0.10 - 0.001 - 0.001)
        self.assertAlmostEqual(net[1], -0.001 - 0.001)

    def test_a_name_that_stops_trading_exits_at_its_last_close(self):
        closes = self.closes.copy()
        closes[4:] = np.nan
        start, net = st.position_path(closes, self.spy, 1, 5, 1, 0.0, 0.0)
        self.assertEqual((start, len(net)), (3, 1))
        self.assertIsNone(st.position_path(np.full(12, np.nan), self.spy, 1, 5, 1, 0.0, 0.0))

    def test_the_portfolio_filters_by_threshold_and_side_and_averages_open_positions(self):
        paths = {'A': self.closes, 'B': np.linspace(100, 111, 12)}
        events = [{'ticker': 'A', 'i': 1, 'reaction': 0.10}, {'ticker': 'B', 'i': 1, 'reaction': 0.01}, {'ticker': 'B', 'i': 1, 'reaction': -0.10}]
        daily, n = st.portfolio(events, paths, self.spy, 0.05, 2, 'long', 0.0, 0.0)
        self.assertEqual(n, 1)
        self.assertAlmostEqual(daily[3], 0.10)
        _, both = st.portfolio(events, paths, self.spy, 0.05, 2, 'long_short', 0.0, 0.0)
        self.assertEqual(both, 2)


class Bars(unittest.TestCase):
    def test_selection_and_the_develop_bar(self):
        grid = [{'events': 50, 'sharpe': 9.0, 't_monthly': 9.0}, {'events': 300, 'sharpe': 0.7, 't_monthly': 3.0, 'id': 'ok'}]
        sel = st.select(grid, 200)
        self.assertEqual(sel['id'], 'ok')
        self.assertTrue(st.clears_develop(sel))
        self.assertFalse(st.clears_develop({**sel, 't_monthly': 2.0}))
        self.assertFalse(st.clears_develop({**sel, 'sharpe': 0.4}))
        self.assertFalse(st.clears_develop(None))

    def test_the_holdout_is_guarded(self):
        with self.assertRaises(SystemExit):
            st.holdout({'rules': {'selected': {}, 'cleared_develop_bar': False}}, {}, False)
        with self.assertRaises(SystemExit):
            st.holdout({'rules': {'selected': {'x': 1}, 'cleared_develop_bar': True}, 'holdout': {'at': 'then'}}, {}, False)

    def test_the_verdict_needs_every_part_of_the_bar(self):
        good = {'events': 300, 'sharpe': 0.8, 't_monthly': 2.5, 'max_drawdown': -0.1}
        self.assertEqual(st.verdict(good, 200)[0], 'edge')
        self.assertEqual(st.verdict({**good, 'sharpe': 0.5}, 200)[0], 'no edge')
        self.assertEqual(st.verdict({**good, 't_monthly': 1.5}, 200)[0], 'no edge')
        self.assertEqual(st.verdict({**good, 'max_drawdown': -0.4}, 200)[0], 'no edge')
        self.assertEqual(st.verdict({**good, 'events': 10}, 200)[0], 'inconclusive')

    def test_stats_on_a_known_series(self):
        idx = pd.bdate_range('2024-01-01', periods=252)
        got = st.stats(pd.Series(np.where(np.arange(252) % 2, 0.002, -0.001), index=idx), 300)
        self.assertEqual(got['events'], 300)
        self.assertGreater(got['sharpe'], 0)
        self.assertGreater(got['annual_pct'], 0)
        self.assertLess(got['max_drawdown'], 0)
        self.assertIsNone(st.stats(pd.Series(dtype=float), 0)['sharpe'])


if __name__ == '__main__':
    unittest.main()
