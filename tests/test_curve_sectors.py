"""curve-slope-sector-tilt (queue row 17): the sector rule, its lag, no lookahead, and the spec.

Offline: the spread and prices are synthetic, except the committed T10Y3M snapshot; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES

SESSIONS = pd.bdate_range('2010-01-04', periods=400)
NINE = ['XLB', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLU', 'XLV', 'XLY']
CYC = ['XLY', 'XLI', 'XLB', 'XLF', 'XLK']
DEF = ['XLP', 'XLU', 'XLV']


def panel(index=SESSIONS) -> dict:
    close = pd.DataFrame(100.0, index=index, columns=NINE)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def run(spread: pd.Series, p=None, **kw) -> pd.DataFrame:
    params = {'window': 5, 'rebalance': 1, **kw}
    return STRATEGIES['curve_sectors'](p or panel(), spread_loader=lambda _s: spread, **params)


class CurveSectors(unittest.TestCase):
    def test_cyclicals_when_the_slope_is_above_its_median_and_defensives_otherwise(self):
        spread = pd.Series(np.r_[np.full(100, 1.0), np.full(100, 0.5), np.full(200, 2.0)], index=SESSIONS)
        w = run(spread)
        self.assertTrue((w.loc[:, DEF].iloc[150] == 1 / 3).all())  # flat: not above its median
        self.assertTrue((w.loc[:, DEF].iloc[201] == 1 / 3).all())  # observation 200 (higher) not usable yet
        self.assertTrue((w.loc[:, CYC].iloc[202] == 0.2).all())    # used from the second session after its date
        self.assertTrue((w.loc[:, DEF].iloc[202] == 0.0).all())
        self.assertTrue((w['XLE'] == 0.0).all())
        np.testing.assert_allclose(w.sum(axis=1), 1.0)

    def test_defensives_when_not_warm_or_stale_and_cash_before_a_fund_lists(self):
        spread = pd.Series(np.arange(1.0, 401.0), index=SESSIONS).iloc[:300]  # rising, ends at row 299
        p = panel()
        p['close'].loc[SESSIONS[:3], 'XLP'] = np.nan
        w = run(spread, p, window=50)
        self.assertEqual(w['XLP'].iloc[0], 0.0)
        self.assertAlmostEqual(w['XLU'].iloc[0], 1 / 3)
        self.assertAlmostEqual(w['XLP'].iloc[10], 1 / 3)
        self.assertEqual(w['XLK'].iloc[60], 0.2)
        self.assertEqual(w['XLK'].iloc[299 + 10], 0.2)
        self.assertEqual(w['XLK'].iloc[299 + 11], 0.0)  # more than 10 sessions old: defensives, never cyclicals
        self.assertAlmostEqual(w['XLV'].iloc[299 + 11], 1 / 3)

    def test_no_lookahead(self):
        rng = np.random.default_rng(17)
        spread = pd.Series(rng.normal(scale=0.05, size=400).cumsum() + 1, index=SESSIONS)
        full = run(spread, window=126, rebalance=21)
        for cut in (150, 237, 350):
            part = run(spread.iloc[:cut], window=126, rebalance=21)
            pd.testing.assert_frame_equal(full.iloc[:cut + 1], part.iloc[:cut + 1])
            short = run(spread, panel(SESSIONS[:cut]), window=126, rebalance=21)  # develop's truncated panel
            pd.testing.assert_frame_equal(full.iloc[:cut], short)

    def test_monthly_check(self):
        spread = pd.Series(np.r_[np.full(100, 0.5), np.linspace(2.0, 5.0, 300)], index=SESSIONS)  # on, usable from row 102
        w = run(spread, rebalance=21)
        self.assertEqual(w['XLF'].iloc[102:105].tolist(), [0.0] * 3)  # held until row 105 = 5 x 21
        self.assertEqual(w['XLF'].iloc[105], 0.2)


class Spec(unittest.TestCase):
    def test_the_experiment_loads_with_one_trial_a_family_and_a_pinned_forward_holdout(self):
        exp = registry.Experiment.load('curve-slope-sector-tilt')
        self.assertFalse(getattr(exp, 'refused', None))
        self.assertFalse(exp.live)
        self.assertEqual(len(exp.configs()), 1)
        self.assertEqual(exp.configs()[0]['window'], 252)
        self.assertEqual(exp.trial_family, ['treasury-curve-duration'])
        self.assertEqual(sorted(exp.universe), sorted(NINE))
        self.assertEqual(exp.benchmark, registry.EQUAL_WEIGHT)
        self.assertEqual(tuple(exp.holdout), ('2026-10-26', '2027-10-29'))
        self.assertIn(exp.strategy, STRATEGIES)

    def test_the_committed_snapshot_covers_the_dev_window(self):
        spread = data.fred('T10Y3M')
        self.assertGreaterEqual(spread.index[-1], pd.Timestamp('2026-10-20'))  # usable for the 2026-10-22 decision
        self.assertGreater(len(spread.dropna().loc[:'1998-12-31']), 252)


if __name__ == '__main__':
    unittest.main()
