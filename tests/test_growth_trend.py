"""growth-trend-equity-timing (queue row 25): the release lag, both growth gates, the trend gate, no lookahead, and the
overlap study. Offline: prices, the unemployment rate and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import growth_weak
from lab.research.studies import growth_trend_overlap as overlap

MONTHS = pd.date_range('2000-01-01', periods=60, freq='MS')


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


class GrowthWeak(unittest.TestCase):
    def test_used_only_from_the_release_day_of_the_next_month(self):
        u = pd.Series(np.r_[np.full(24, 4.0), np.full(36, 6.0)], index=MONTHS)  # jumps in 2002-01
        idx = pd.bdate_range('2002-01-01', '2002-03-31')
        g = growth_weak(u, idx, release_day=12, months=12)
        self.assertFalse(g.loc['2002-02-11'])  # the January number is out on 2002-02-12
        self.assertTrue(g.loc['2002-02-12'])

    def test_change_gate_and_blank_months(self):
        rise = np.r_[np.full(24, 5.0), np.linspace(5.0, 4.0, 12), np.full(24, 4.0)]
        u = pd.Series(rise, index=MONTHS)
        u.iloc[40] = 4.6  # 2003-05: a spike above its 12-month mean, out on 2003-06-12
        idx = pd.bdate_range('2003-06-01', '2003-07-31')
        self.assertTrue(growth_weak(u, idx).loc['2003-06-12'])
        u.iloc[28] = 4.7  # a year before the spike the rate was higher: the change gate says not weak
        self.assertFalse(growth_weak(u, idx, change=True).loc['2003-06-12'])
        u2 = u.copy()
        u2.iloc[28] = np.nan  # that month blank: not weak under the change gate
        self.assertFalse(growth_weak(u2, idx, change=True).loc['2003-06-12'])

    def test_not_weak_before_warm(self):
        u = pd.Series(np.arange(60.0), index=MONTHS)
        idx = pd.bdate_range('2000-01-03', '2001-03-30')
        g = growth_weak(u, idx)
        self.assertFalse(g.loc[:'2000-12-29'].any())
        self.assertTrue(g.loc['2001-01-12':].all())


class GrowthTrend(unittest.TestCase):
    def setUp(self):
        self.idx = pd.bdate_range('2000-01-03', '2004-12-31')
        n = len(self.idx)
        spy = np.r_[np.linspace(100, 150, n // 2), np.linspace(150, 90, n - n // 2)]
        self.close = pd.DataFrame({'SPY': spy, 'BIL': np.linspace(100, 110, n)}, index=self.idx)

    def run_(self, unemp, **kw):
        return STRATEGIES['growth_trend'](panel(self.close), unemp_loader=lambda _s: unemp,
                                          **{'sma': 50, 'rebalance': 1, **kw})

    def test_bil_only_when_trend_and_growth_are_both_weak(self):
        calm = pd.Series(4.0, index=MONTHS)
        w = self.run_(calm)
        self.assertTrue((w['SPY'] == 1.0).all())  # falling prices alone never leave SPY
        bad = pd.Series(np.r_[np.full(36, 4.0), np.linspace(4.5, 8.0, 24)], index=MONTHS)
        w = self.run_(bad)
        self.assertEqual(w.loc['2004-06-01', 'BIL'], 1.0)  # both weak
        self.assertEqual(w.loc['2001-06-01', 'SPY'], 1.0)  # trend up
        self.assertTrue(np.allclose(w.sum(axis=1), 1.0))

    def test_no_lookahead(self):
        rng = np.random.default_rng(25)
        self.close['SPY'] = 100 * np.exp(rng.normal(0, 0.012, len(self.idx)).cumsum())
        u = pd.Series(5 + rng.normal(0, 0.3, 60).cumsum() * 0.2, index=MONTHS)
        full = self.run_(u, rebalance=21, growth='level_and_change')
        for cut in (300, 700, 1100):
            p = panel(self.close.iloc[:cut])
            part = STRATEGIES['growth_trend'](p, unemp_loader=lambda _s: u.loc[:self.idx[cut - 1]], sma=50,
                                              rebalance=21, growth='level_and_change')
            pd.testing.assert_frame_equal(full.iloc[:cut], part)


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('growth-trend-equity-timing')
        index = pd.bdate_range('1990-01-02', '2026-10-30')
        rng = np.random.default_rng(125)
        close = pd.DataFrame({'SPY': 100 * np.exp(rng.normal(0.0003, 0.011, len(index)).cumsum()),
                              'BIL': 100 * np.exp(np.full(len(index), 0.0001).cumsum())}, index=index)
        months = pd.date_range('1988-01-01', '2026-09-01', freq='MS')
        unemp = pd.Series(5 + np.sin(np.arange(len(months)) / 15), index=months)
        out = overlap.study(exp, panel(close), unemp, pd.Series(2.0, index=index))
        self.assertGreater(out['checks'], 400)
        self.assertEqual(sorted(out['growth']), ['level', 'level_and_change'])
        self.assertIn('sharpe', out['sma_rule_dev'])
        self.assertEqual(out['dev'], ['1991-11-01', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
