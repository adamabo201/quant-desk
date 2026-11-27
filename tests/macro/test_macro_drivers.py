import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

from lab.macro import board as macro, drivers as macro_drivers
from lab.strategies.ls import credit_state

FIXED = {'series': 'BAA10Y', 'window': 20, 'fall': 5, 'publication_lag_sessions': 2, 'max_stale_sessions': 10,
         'rebalance': 21, 'risky': 'SPY', 'safe': 'BIL'}


def spread(n=120, seed=0, end='2026-10-21'):
    days = pd.bdate_range(end=end, periods=n)
    return pd.Series(1.6 + np.random.default_rng(seed).normal(0, 0.05, n).cumsum(), index=days)


class Reading(unittest.TestCase):
    def test_the_state_is_the_strategys_own_on_every_session(self):
        for seed in range(25):
            s = spread(seed=seed)
            sessions = pd.bdate_range(end='2026-10-23', periods=90)
            want = credit_state(s, sessions, 20, 5, 2, 10)
            for k in (40, 60, 89):
                got = macro_drivers.reading(s, sessions[:k + 1], 20, 5, 2, 10)['state']
                expect = {1.0: 'on', 0.0: 'off'}.get(want.iloc[k], 'unknown')
                self.assertEqual(got, expect, (seed, k))

    def test_the_usable_observation_respects_the_publication_lag(self):
        s = spread(end='2026-10-22')
        sessions = pd.bdate_range(end='2026-10-23', periods=40)
        r = macro_drivers.reading(s, sessions, 20, 5, 2, 10)
        self.assertEqual(r['date'], '2026-10-21')  # the 22nd is usable from the second session after it, the 26th
        self.assertEqual(r['flip_at'], max(r['median'], r['before']))

    def test_stale_or_cold_reads_unknown(self):
        sessions = pd.bdate_range(end='2026-10-23', periods=40)
        self.assertEqual(macro_drivers.reading(spread(end='2026-09-01'), sessions, 20, 5, 2, 10)['state'], 'unknown')
        self.assertTrue(macro_drivers.reading(spread(end='2026-09-01'), sessions, 20, 5, 2, 10)['stale'])
        self.assertEqual(macro_drivers.reading(spread(n=10), sessions, 20, 5, 2, 10)['state'], 'unknown')
        self.assertEqual(macro_drivers.reading(pd.Series(dtype=float), sessions, 20, 5, 2, 10)['state'], 'unknown')


class Rows(unittest.TestCase):
    def sleeves(self):
        return [SimpleNamespace(name='credit-spread-equity-filter', strategy='credit_filter', fixed=FIXED, allocation=0.1),
                SimpleNamespace(name='etf-sma-trend', strategy='sma_trend', fixed={}, allocation=0.5)]

    def test_only_sleeves_with_an_economic_signal_get_a_row(self):
        now = datetime(2026, 10, 24, 14, tzinfo=timezone.utc)
        rows = macro_drivers.drivers(now, self.sleeves(), loader=lambda series: spread())
        self.assertEqual([r['sleeve'] for r in rows], ['credit-spread-equity-filter'])
        r = rows[0]
        self.assertIn(r['wants'], ('SPY', 'BIL'))
        self.assertEqual(r['allocation'], 0.1)
        self.assertIn('credit-spread-equity-filter wants', r['text'])
        self.assertIn('checked every 21 sessions', r['text'])
        self.assertEqual(r['reading']['lag_sessions'], 2)  # #2842: the rule's publication lag, served for the page
        three = [SimpleNamespace(name='credit-spread-equity-filter', strategy='credit_filter',
                                 fixed={**FIXED, 'publication_lag_sessions': 3}, allocation=0.1)]
        self.assertEqual(macro_drivers.drivers(now, three, loader=lambda series: spread())[0]['reading']['lag_sessions'], 3)

    def test_a_failed_read_is_left_out(self):
        def boom(series):
            raise OSError('FRED down')
        self.assertEqual(macro_drivers.drivers(datetime(2026, 10, 24, tzinfo=timezone.utc), self.sleeves(), boom), [])

    def test_unknown_says_the_safe_leg(self):
        rows = macro_drivers.drivers(datetime(2026, 10, 24, 14, tzinfo=timezone.utc), self.sleeves(),
                                     loader=lambda series: spread(end='2026-08-01'))
        self.assertEqual(rows[0]['wants'], 'BIL')
        self.assertIn('stale, so credit-spread-equity-filter holds its safe leg BIL', rows[0]['text'])

    def test_the_board_leads_with_them(self):
        row = {'text': 'Credit spread 1.46% (2026-10-19) is below 1.65% ...'}
        board = macro.read(reads={}, now=datetime(2026, 10, 24, tzinfo=timezone.utc), drivers=[row])
        self.assertEqual(list(board)[:2], ['at', 'drivers'])
        self.assertIn('Sets a live trade:\n- Credit spread 1.46%', macro.text(board))
        self.assertNotIn('drivers', macro.read(reads={}, now=datetime(2026, 10, 24, tzinfo=timezone.utc)))  # unknown, not none
        self.assertIn('Sets a live trade:\n- unavailable', macro.text(macro.read(reads={}, now=datetime(2026, 10, 24, tzinfo=timezone.utc))))


if __name__ == '__main__':
    unittest.main()
