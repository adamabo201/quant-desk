"""fed-policy-stance-equity (queue row 40): the splice, the state after cuts and hikes, the publication lag, no
lookahead, and the state study. Offline: prices and the target are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import pandas as pd

from lab.strategies.library import STRATEGIES
from lab.strategies.ls import fed_target, policy_state
from lab.research.studies import fed_policy_state as study

RULE = STRATEGIES['fed_stance']
INDEX = pd.bdate_range('2008-12-01', periods=40)


def series(values: dict) -> pd.Series:
    return pd.Series(values, dtype=float).rename(index=pd.Timestamp).sort_index()


def loader(old: dict, new: dict):
    return lambda name: {'DFEDTAR': series(old), 'DFEDTARU': series(new)}[name]


def panel(index: pd.DatetimeIndex) -> dict:
    close = pd.DataFrame({'SPY': 100.0, 'IEF': 100.0, 'BIL': 100.0}, index=index)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


class Target(unittest.TestCase):
    def test_splice_takes_the_old_series_before_and_the_upper_bound_from_the_switch_day(self):
        t = fed_target(loader({'2008-12-12': 1.0, '2008-12-15': 1.0, '2008-12-16': 9.0},
                              {'2008-12-15': 9.0, '2008-12-16': 0.25}))
        self.assertEqual(list(t.index.strftime('%Y-%m-%d')), ['2008-12-12', '2008-12-15', '2008-12-16'])
        self.assertEqual(list(t), [1.0, 1.0, 0.25])


class State(unittest.TestCase):
    def test_cut_means_easing_hike_means_tightening_from_the_lag_th_session_after(self):
        target = series({'2008-12-01': 2.0, '2008-12-03': 2.0, '2008-12-05': 1.5, '2008-12-12': 1.75})
        s = policy_state(target, INDEX, lag=2)
        self.assertTrue(s.loc[:'2008-12-08'].isna().all())        # the cut of the 5th is usable on the 9th
        self.assertEqual(s.loc['2008-12-09'], 1.0)
        self.assertEqual(s.loc['2008-12-15'], 1.0)
        self.assertEqual(s.loc['2008-12-16'], 0.0)                 # the hike of Friday the 12th, two sessions on
        self.assertEqual(s.iloc[-1], 0.0)                          # never stale

    def test_a_repeated_value_is_not_a_change(self):
        s = policy_state(series({'2008-12-01': 2.0, '2008-12-02': 2.0, '2008-12-03': 2.0}), INDEX, lag=1)
        self.assertTrue(s.isna().all())


class Rule(unittest.TestCase):
    def test_spy_while_easing_safe_otherwise_and_before_the_first_change(self):
        load = loader({'2008-12-01': 2.0, '2008-12-05': 1.5}, {'2008-12-16': 1.75})
        for safe in ('IEF', 'BIL'):
            w = RULE(panel(INDEX), safe=safe, lag_sessions=2, target_loader=load)
            self.assertEqual(w.loc['2008-12-08', safe], 1.0)
            self.assertEqual(w.loc['2008-12-09', 'SPY'], 1.0)
            self.assertEqual(w.loc['2008-12-17', 'SPY'], 1.0)     # the splice hike is usable on the 18th
            self.assertEqual(w.loc['2008-12-18', safe], 1.0)
            self.assertTrue((w.sum(axis=1) == 1.0).all())
            other = {'IEF', 'BIL'} - {safe}
            self.assertTrue((w[list(other)] == 0).all().all())

    def test_no_lookahead_a_later_change_never_moves_an_earlier_weight(self):
        old = {'2008-12-01': 2.0, '2008-12-05': 1.5}
        a = RULE(panel(INDEX), target_loader=loader(old, {'2008-12-16': 1.0}))
        b = RULE(panel(INDEX), target_loader=loader(old, {'2008-12-16': 1.0, '2009-01-02': 3.0}))
        pd.testing.assert_frame_equal(a.loc[:'2009-01-02'], b.loc[:'2009-01-02'])

    def test_a_fund_without_a_price_gets_zero(self):
        p = panel(INDEX)
        p['close'] = p['close'].copy()
        p['close'].loc[:'2008-12-10', 'SPY'] = float('nan')
        w = RULE(p, target_loader=loader({'2008-12-01': 2.0, '2008-12-03': 1.5}, {}))
        self.assertEqual(w.loc['2008-12-08', 'SPY'], 0.0)


class Study(unittest.TestCase):
    def test_stats_and_stop(self):
        s = pd.Series([float('nan'), 1, 1, 0, 0, 1, 0, 1, 0, 1, 0], index=pd.bdate_range('2020-01-01', periods=11))
        stats = study.state_stats(s, '2020-01-01', '2020-01-15')
        self.assertEqual((stats['sessions'], stats['easing'], stats['changes']), (10, 5, 7))
        self.assertFalse(study.state_stop(stats))
        self.assertTrue(study.state_stop({**stats, 'changes': 5}))
        self.assertTrue(study.state_stop({**stats, 'share': 0.95}))
        self.assertTrue(study.state_stop({'share': None, 'changes': 0}))


if __name__ == '__main__':
    unittest.main()
