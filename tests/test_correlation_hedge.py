"""stock-bond-correlation-hedge (queue row 38): the bond leg by the sign of the correlation, the warm-up, the monthly
check, no lookahead, and the state study. Offline: prices and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies.library import STRATEGIES
from lab.research.studies import stock_bond_correlation_state as state

RULE = STRATEGIES['correlation_hedge']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(n: int, sign: float, seed: int = 0) -> pd.DataFrame:
    """SPY and IEF whose daily returns move together (sign +1) or against each other (sign -1)."""
    rng = np.random.default_rng(seed)
    z = rng.normal(0, 0.01, n)
    index = pd.bdate_range('2010-01-01', periods=n)
    spy = 100 * np.cumprod(1 + z)
    ief = 100 * np.cumprod(1 + sign * 0.5 * z + rng.normal(0, 0.001, n))
    return pd.DataFrame({'SPY': spy, 'IEF': ief, 'BIL': 100.0}, index=index)


class Rule(unittest.TestCase):
    def test_negative_correlation_holds_the_sixty_forty(self):
        w = RULE(panel(prices(300, -1.0)), lookback=126, rebalance=21)
        self.assertTrue((w['SPY'] == 0.6).all())
        self.assertTrue((w['IEF'] == 0.4).all() and (w['BIL'] == 0).all())

    def test_positive_correlation_moves_the_bond_leg_to_bills_once_warm(self):
        w = RULE(panel(prices(300, 1.0)), lookback=126, rebalance=21)
        self.assertTrue((w.iloc[:126]['IEF'] == 0.4).all())        # not warm: the fixed 60/40
        self.assertTrue((w.iloc[126:][['BIL', 'IEF']] == [0.4, 0.0]).all().all())  # row 126 is warm and a check
        self.assertTrue(np.allclose(w.sum(axis=1), 1.0))

    def test_checked_every_rebalance_rows(self):
        close = pd.concat([prices(200, -1.0), prices(200, 1.0, seed=1)])
        close.index = pd.bdate_range('2010-01-01', periods=400)
        w = RULE(panel(close), lookback=63, rebalance=21)
        changes = np.flatnonzero(w['BIL'].diff().fillna(0) != 0)
        self.assertTrue(len(changes) > 0 and all(i % 21 == 0 for i in changes))

    def test_no_lookahead(self):
        close = prices(600, 1.0)
        close.iloc[300:, 1] = close['IEF'].iloc[300] * np.cumprod(1 - 0.5 * close['SPY'].pct_change().iloc[300:])
        full = RULE(panel(close), lookback=126)
        for cut in (200, 333, 500):
            part = RULE(panel(close.iloc[:cut]), lookback=126)
            pd.testing.assert_frame_equal(full.iloc[:cut], part)

    def test_a_missing_bond_price_is_cash(self):
        close = prices(300, -1.0)
        close.iloc[:50, 1] = np.nan
        w = RULE(panel(close), lookback=126)
        self.assertTrue((w.iloc[:50]['IEF'] == 0).all())


class State(unittest.TestCase):
    def test_share_counts_warm_checks_in_bills(self):
        close = prices(300, 1.0)
        w = RULE(panel(close), lookback=126, rebalance=21)
        out = state.state_share(close, w, 126, 21, 'BIL', '2010-01-01', '2020-01-01')
        self.assertEqual(out['checks'], len([i for i in range(300) if i % 21 == 0 and i >= 126]))
        self.assertEqual(out['share'], 1.0)
        self.assertEqual(out['switches'], 0)

    def test_stop_only_when_every_trial_is_a_fixed_mix(self):
        self.assertTrue(state.state_stop({'a': 0.05, 'b': 0.95}))
        self.assertFalse(state.state_stop({'a': 0.05, 'b': 0.30}))
        self.assertTrue(state.state_stop({'a': None, 'b': 0.0}))


if __name__ == '__main__':
    unittest.main()
