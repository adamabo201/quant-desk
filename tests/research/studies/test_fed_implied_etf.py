"""lab/research/studies/fed_implied_etf.py on hand-built quotes and closes (no network)."""
import unittest
from datetime import timezone

import numpy as np
import pandas as pd

from lab.research.studies import fed_implied_etf as st

DAYS = list(pd.bdate_range('2025-01-06', periods=12))


def cut(day, hours_later=0):
    return int(day.replace(hour=st.CLOSE_UTC_HOUR, tzinfo=timezone.utc).timestamp()) + hours_later * 3600


class Signal(unittest.TestCase):
    def test_tickers_name_their_move_and_an_unknown_one_stops_the_reading(self):
        self.assertEqual([st.move_of(f'KXFEDDECISION-25JAN-{k}') for k in ('H0', 'C25', 'C26', 'H25', 'H26')], [0, -25, -50, 25, 50])
        self.assertEqual([st.move_of(f'FEDDECISION-23JUN-{k}') for k in ('C>25', 'H>25')], [-50, 50])
        self.assertEqual(st.meeting_of('FEDDECISION-23JUN-C>25'), 'FEDDECISION-23JUN')
        self.assertIsNone(st.move_of('KXFEDDECISION-25JAN-X9'))
        self.assertEqual(st.meeting_of('KXFEDDECISION-25JAN-H0'), 'KXFEDDECISION-25JAN')
        self.assertTrue(st.expected_moves({'KXFEDDECISION-25JAN-X9': [{'t': 1, 'last': 0.5}]}, DAYS).empty)

    def test_expected_move_uses_only_quotes_at_or_before_the_cut(self):
        got = st.expected_moves({'M-H0': [{'t': cut(DAYS[0]), 'bid': 0.74, 'ask': 0.76}], 'M-C25': [{'t': cut(DAYS[0]), 'last': 0.25}, {'t': cut(DAYS[0], 1), 'last': 0.99}]}, DAYS[:1])
        self.assertAlmostEqual(got[DAYS[0]], -6.25)  # the later 0.99 quote is after the close

    def test_a_shift_is_within_one_meeting_never_across_a_roll(self):
        first = pd.Series({DAYS[0]: 0.0, DAYS[1]: -10.0})
        second = pd.Series({DAYS[2]: -25.0, DAYS[3]: -25.0})
        ends = {'A': DAYS[2], 'B': DAYS[10]}
        sig = st.signals({'A': first, 'B': second}, 1, 5, DAYS[:4], ends)
        self.assertEqual([(s['day'], s['side'], s['meeting']) for s in sig], [(DAYS[1], 1, 'A')])


class Trades(unittest.TestCase):
    closes = pd.Series([100, 101, 102, 104, 103, 105, 106, 107, 108, 109, 110, 111], index=DAYS, dtype=float)

    def test_it_enters_at_the_close_after_the_signal(self):
        out = st.trades([{'day': DAYS[0], 'side': 1, 'meeting': 'A'}], self.closes, 1, 0.0005, 0.01)
        self.assertEqual((out[0]['entry'], out[0]['exit']), (DAYS[1], DAYS[2]))
        self.assertAlmostEqual(out[0]['net'], 102 / 101 - 1 - 0.001)

    def test_it_enters_at_decision_close_when_configured(self):
        out = st.trades([{'day': DAYS[0], 'side': 1, 'meeting': 'A'}], self.closes, 1, 0.0005, 0.01, entry='decision_close')
        self.assertEqual((out[0]['entry'], out[0]['exit']), (DAYS[0], DAYS[1]))
        self.assertAlmostEqual(out[0]['net'], 101 / 100 - 1 - 0.001)

    def test_a_short_pays_borrow_and_gains_on_a_fall(self):
        out = st.trades([{'day': DAYS[2], 'side': -1, 'meeting': 'A'}], self.closes, 1, 0.0, 0.252)
        self.assertAlmostEqual(out[0]['net'], -(103 / 104 - 1) - 0.001)

    def test_one_trade_at_a_time_and_none_without_room_to_exit(self):
        sigs = [{'day': DAYS[i], 'side': 1, 'meeting': 'A'} for i in (0, 1, 3, 10, 11)]
        out = st.trades(sigs, self.closes, 2, 0.0, 0.0)
        self.assertEqual([t['signal'] for t in out], [DAYS[0], DAYS[3]])


class Selection(unittest.TestCase):
    def test_selection_needs_enough_trades_and_meetings(self):
        grid = [{'trades': 5, 'meetings': 9, 't_meeting': 9.0}, {'trades': 30, 'meetings': 2, 't_meeting': 8.0}, {'trades': 30, 'meetings': 6, 't_meeting': 1.5, 'id': 'ok'}]
        self.assertEqual(st.select(grid, 20, 5)['id'], 'ok')
        self.assertIsNone(st.select(grid[:2], 20, 5))

    def test_a_rule_below_the_develop_bar_cannot_reach_the_holdout(self):
        res = {'rules': {'selected': {'t_meeting': 1.0}, 'cleared_develop_bar': False}}
        with self.assertRaises(SystemExit):
            st.holdout(res, {}, False)

    def test_a_second_look_is_refused(self):
        res = {'rules': {'selected': {'t_meeting': 3.0}, 'cleared_develop_bar': True}, 'holdout': {'at': 'then'}}
        with self.assertRaises(SystemExit):
            st.holdout(res, {}, False)

    def test_the_verdict_needs_t_and_a_return_above_tbills_plus_two(self):
        good = {'trades': 30, 'mean_net_bps': 10.0, 't_meeting': 2.5, 'total_net_pct': 12.0}
        self.assertEqual(st.verdict(good, 1.0, 0.04, 20)[0], 'edge')
        self.assertEqual(st.verdict({**good, 'total_net_pct': 5.0}, 1.0, 0.04, 20)[0], 'no edge')
        self.assertEqual(st.verdict({**good, 't_meeting': 1.0}, 1.0, 0.04, 20)[0], 'no edge')
        self.assertEqual(st.verdict({**good, 'trades': 5}, 1.0, 0.04, 20)[0], 'inconclusive')
        self.assertEqual(st.verdict(good, 1.0, None, 20)[0], 'no edge')

    def test_stats_cluster_by_meeting(self):
        rows = [{'net': v, 'meeting': m} for v, m in zip(np.array([0.01, 0.02, -0.01, 0.015]), 'AABB')]
        got = st.stats(rows)
        self.assertEqual((got['trades'], got['meetings'], got['hit_rate']), (4, 2, 0.75))
        self.assertEqual(st.stats([])['trades'], 0)


if __name__ == '__main__':
    unittest.main()
