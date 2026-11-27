"""sector-residual-momentum (queue row 30): the residual score against a brute-force regression, the ranking, SPY
never held, no lookahead, and the overlap study. Offline: prices and the T-bill are synthetic; nothing is downloaded."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.strategies.library import STRATEGIES
from lab.strategies.ls import residual_momentum
from lab.research.studies import sector_residual_overlap as overlap

RULE = STRATEGIES['sector_residual_momentum']
SECTORS = ['XLB', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLU', 'XLV', 'XLY']


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def prices(n: int, seed: int = 30, drift: dict | None = None) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2000-01-03', periods=n)
    m = rng.normal(0.0003, 0.01, n)
    cols = {'SPY': 100 * np.cumprod(1 + m)}
    for i, s in enumerate(SECTORS):
        late = np.arange(n) >= n - 250   # a drift only in the last year, so the 36-month intercept does not absorb it
        r = (0.6 + 0.1 * i) * m + rng.normal(0, 0.006, n) + late * (drift or {}).get(s, 0.0)
        cols[s] = 50 * np.cumprod(1 + r)
    return pd.DataFrame(cols, index=idx)


class Score(unittest.TestCase):
    def test_matches_a_brute_force_regression(self):
        c = prices(400)
        got = residual_momentum(c, regression=200, lookback=60, skip=5)
        r, m = c.pct_change(), c['SPY'].pct_change()
        t = 350
        for s in ('XLB', 'XLK'):
            y, x = r[s].iloc[t - 199:t + 1], m.iloc[t - 199:t + 1]
            beta, alpha = np.polyfit(x, y, 1)
            e = r[s].iloc[t - 59:t - 4] - alpha - beta * m.iloc[t - 59:t - 4]
            self.assertAlmostEqual(got[s].iloc[t], e.sum() / e.std(ddof=1), places=6)

    def test_not_warm_is_nan(self):
        got = residual_momentum(prices(400), regression=200, lookback=60, skip=5)
        self.assertTrue(got.iloc[199].isna().all())
        self.assertTrue(got.iloc[200].notna().all())


class Rule(unittest.TestCase):
    def test_holds_the_top_k_by_residual_and_never_spy(self):
        c = prices(1100, drift={'XLU': 0.003, 'XLP': 0.0025, 'XLV': 0.002})
        w = RULE(panel(c), top=3)
        last = w.iloc[-1]
        self.assertEqual(last['SPY'], 0.0)
        self.assertEqual(sorted(last[last > 0].index), ['XLP', 'XLU', 'XLV'])
        self.assertAlmostEqual(last.sum(), 1.0)
        self.assertEqual(w.iloc[700].sum(), 0.0)   # not warm: cash

    def test_no_lookahead(self):
        c = prices(1100, seed=31)
        full = RULE(panel(c), top=4)
        for cut in (900, 1001):
            pd.testing.assert_frame_equal(full.iloc[:cut], RULE(panel(c.iloc[:cut]), top=4))


class Overlap(unittest.TestCase):
    def test_study_on_the_committed_spec(self):
        exp = registry.Experiment.load('sector-residual-momentum')
        c = prices(7000, seed=130)
        out = overlap.study(exp, panel(c), {'lookback': 126, 'skip': 21}, pd.Series(2.0, index=c.index))
        self.assertEqual(sorted(out['top']), ['3', '4'])
        self.assertGreater(out['top']['3']['checks'], 100)
        self.assertIsInstance(out['all_over_limit'], bool)
        self.assertEqual(out['dev'], ['2002-01-02', '2026-10-22'])


if __name__ == '__main__':
    unittest.main()
