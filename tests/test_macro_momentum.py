"""macro-momentum-duration (queue row 26): both momentum signals, release lags, the either/both rule, no lookahead,
and the overlap study. Offline: prices, macro series, the spread and the T-bill are synthetic."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import growth_down, inflation_down, released
from lab.research.studies import macro_momentum_overlap as overlap

MONTHS = pd.date_range('2000-01-01', periods=72, freq='MS')


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


class Signals(unittest.TestCase):
    def test_growth_down_when_the_unemployment_average_rises_on_the_year(self):
        u = pd.Series(np.r_[np.full(36, 4.0), np.linspace(4.0, 7.0, 36)], index=MONTHS)
        g = growth_down(u)
        self.assertFalse(g.loc['2002-06-01'])
        self.assertTrue(g.loc['2004-06-01'])

    def test_inflation_down_when_yoy_falls_and_missing_months_are_not_down(self):
        rate = np.r_[np.full(36, 0.004), np.full(36, 0.001)]  # 4.9%/yr, then 1.2%/yr
        cpi = pd.Series(100 * np.exp(np.cumsum(rate)), index=MONTHS)
        i = inflation_down(cpi)
        self.assertFalse(i.loc['2002-06-01'])
        self.assertTrue(i.loc['2003-06-01'])
        cpi.loc['2003-06-01'] = np.nan
        self.assertNotIn(pd.Timestamp('2003-06-01'), inflation_down(cpi).index)
        self.assertFalse(inflation_down(cpi).loc['2004-06-01'])  # its year-ago figure is missing

    def test_released_from_the_release_day_of_the_next_month(self):
        flags = pd.Series([False, True], index=pd.to_datetime(['2003-01-01', '2003-02-01']))
        idx = pd.bdate_range('2003-03-01', '2003-03-31')
        r = released(flags, idx, 20)
        self.assertFalse(r.loc['2003-03-19'])
        self.assertTrue(r.loc['2003-03-20'])
        self.assertFalse(released(flags, pd.bdate_range('2003-01-01', '2003-02-10'), 12).any())


class Rule(unittest.TestCase):
    def setUp(self):
        self.idx = pd.bdate_range('2003-01-01', '2005-12-30')
        self.close = pd.DataFrame({'IEF': np.linspace(100, 120, len(self.idx)), 'BIL': 100.0}, index=self.idx)
        self.u = pd.Series(np.r_[np.full(36, 4.0), np.linspace(4.0, 7.0, 36)], index=MONTHS)  # growth down from ~2003-07
        self.cpi = pd.Series(100 * np.exp(np.cumsum(np.linspace(0.001, 0.006, 72))), index=MONTHS)  # rising: never down

    def run_(self, need, **kw):
        macro = {'UNRATENSA': self.u, 'CPIAUCNS': self.cpi}
        return STRATEGIES['macro_momentum_duration'](panel(self.close), need=need, macro_loader=macro.__getitem__,
                                                     **{'rebalance': 1, **kw})

    def test_either_and_both(self):
        e, b = self.run_('either'), self.run_('both')
        self.assertEqual(e.loc['2003-02-03', 'BIL'], 1.0)
        self.assertEqual(e.loc['2004-06-01', 'IEF'], 1.0)
        self.assertEqual(b.loc['2004-06-01', 'BIL'], 1.0)  # inflation never down
        self.assertTrue(np.allclose(e.sum(axis=1), 1.0))

    def test_no_lookahead(self):
        full = self.run_('either', rebalance=21)
        for cut in (100, 380, 700):
            end = self.idx[cut - 1]
            macro = {'UNRATENSA': self.u.loc[:end], 'CPIAUCNS': self.cpi.loc[:end]}
            part = STRATEGIES['macro_momentum_duration'](panel(self.close.iloc[:cut]), need='either', rebalance=21,
                                                         macro_loader=macro.__getitem__)
            pd.testing.assert_frame_equal(full.iloc[:cut], part)


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('macro-momentum-duration')
        index = pd.bdate_range('1990-01-02', '2026-10-30')
        close = pd.DataFrame({'IEF': np.linspace(50, 120, len(index)), 'BIL': np.linspace(80, 100, len(index))},
                             index=index)
        months = pd.date_range('1985-01-01', '2026-09-01', freq='MS')
        rng = np.random.default_rng(126)
        macro = {'UNRATENSA': pd.Series(5 + np.sin(np.arange(len(months)) / 12), index=months),
                 'CPIAUCNS': pd.Series(100 * np.exp(np.cumsum(rng.normal(0.002, 0.002, len(months)))), index=months)}
        spread = pd.Series(1 + np.sin(np.arange(len(index)) / 300), index=index)
        out = overlap.study(exp, panel(close), macro, spread, {'window': 252, 'rebalance': 21},
                            pd.Series(2.0, index=index))
        self.assertGreater(out['checks'], 400)
        self.assertEqual(sorted(out['need']), ['both', 'either'])
        self.assertEqual(out['dev'], ['1992-01-02', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
