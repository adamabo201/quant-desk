"""bond-equity-cross-momentum (queue row 24): both legs, the warm-up, no lookahead, and the overlap check.

Offline: prices and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.research.studies import bond_equity_overlap as overlap

SESSIONS = pd.bdate_range('2010-01-04', periods=300)


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def path(*rates) -> np.ndarray:
    """A price path that grows at each (rows, daily rate) segment in turn."""
    return 100 * np.exp(np.concatenate([np.full(n, r) for n, r in rates]).cumsum())


def run(spy, ief, bil=None, **kw) -> pd.DataFrame:
    close = pd.DataFrame({'SPY': spy, 'IEF': ief, 'BIL': path((300, 0.0001)) if bil is None else bil},
                         index=SESSIONS)
    return STRATEGIES['bond_equity_xmom'](panel(close), **{'lookback': 20, 'rebalance': 1, **kw})


class BondEquityXmom(unittest.TestCase):
    def test_equity_leg_needs_both_spy_and_ief_above_bills(self):
        w = run(path((300, 0.001)), path((150, 0.001), (150, -0.001)))
        self.assertEqual(w['SPY'].iloc[100], 1.0)  # both rising
        self.assertEqual(w['BIL'].iloc[250], 1.0)  # IEF falling: out of SPY
        self.assertEqual(w['IEF'].abs().sum(), 0.0)  # the equity arm never holds IEF

    def test_both_arm_adds_the_bond_leg_when_stocks_fall(self):
        w = run(path((150, 0.001), (150, -0.002)), path((300, 0.0005)), arm='both')
        self.assertEqual((w['SPY'].iloc[100], w['IEF'].iloc[100], w['BIL'].iloc[100]), (0.5, 0.0, 0.5))
        self.assertEqual((w['SPY'].iloc[250], w['IEF'].iloc[250], w['BIL'].iloc[250]), (0.0, 0.5, 0.5))
        self.assertTrue(np.allclose(w.iloc[20:].sum(axis=1), 1.0))

    def test_all_bills_before_warm_and_cash_without_a_price(self):
        spy = path((300, 0.001))
        spy[200] = np.nan
        w = run(spy, path((300, 0.001)))
        self.assertEqual(w['BIL'].iloc[5], 1.0)
        self.assertEqual(w['SPY'].iloc[5], 0.0)
        self.assertEqual(w.iloc[200].sum(), 1.0)  # SPY missing: not ready, all BIL
        self.assertEqual(w['BIL'].iloc[200], 1.0)

    def test_no_lookahead(self):
        rng = np.random.default_rng(24)
        spy, ief = (100 * np.exp(rng.normal(0.0003, 0.01, 300).cumsum()) for _ in range(2))
        full = run(spy, ief, lookback=60, rebalance=21, arm='both')
        for cut in (90, 177, 260):
            close = pd.DataFrame({'SPY': spy, 'IEF': ief, 'BIL': path((300, 0.0001))}, index=SESSIONS).iloc[:cut]
            part = STRATEGIES['bond_equity_xmom'](panel(close), lookback=60, rebalance=21, arm='both')
            pd.testing.assert_frame_equal(full.iloc[:cut], part)


class Overlap(unittest.TestCase):
    def test_own_trend_state(self):
        close = pd.DataFrame({'SPY': path((300, 0.001)), 'BIL': path((300, 0.0001))}, index=SESSIONS)
        t = overlap.own_trend(close, 20)
        self.assertTrue(t.iloc[:20].isna().all())
        self.assertEqual(t.iloc[50], 1.0)

    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('bond-equity-cross-momentum')
        index = pd.bdate_range('1991-10-28', '2026-10-30')
        rng = np.random.default_rng(124)
        close = pd.DataFrame({'SPY': 100 * np.exp(rng.normal(0.0004, 0.01, len(index)).cumsum()),
                              'IEF': 100 * np.exp(rng.normal(0.0002, 0.004, len(index)).cumsum()),
                              'BIL': 100 * np.exp(np.full(len(index), 0.0001).cumsum())}, index=index)
        out = overlap.study(exp, panel(close), pd.Series(2.0, index=index))
        self.assertGreater(out['checks'], 400)
        self.assertGreaterEqual(out['agreement'], 0.0)
        self.assertEqual(out['dev'], ['1992-11-02', '2026-10-22'])
        self.assertEqual(out['tbill_mean_dev'], 2.0)


if __name__ == '__main__':
    unittest.main()
