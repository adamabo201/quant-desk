"""Proofs of lab/quant/realized.py on simulated price paths with a known volatility.

Each simulated session walks ``STEPS`` log-normal steps between the open and the close, so the high and low are the
path's extremes sampled ``STEPS`` times. Discrete sampling understates the true range by about 0.58 / sqrt(STEPS)
of a session's sigma per side (Broadie, Glasserman & Kou 1997), about 2% here, which is why the range estimators get
a tolerance a little wider than their sampling error alone.
"""
import math
import unittest

import numpy as np
import pandas as pd

from lab.quant import realized

STEPS = 1000
SIGMA = 0.20


def simulate(days, sigma=SIGMA, mu=0.0, gap_sigma=0.0, seed=7):
    """Daily OHLC from a GBM with annual ``sigma`` and drift ``mu`` between open and close, and an independent normal
    overnight log gap with annual ``gap_sigma``."""
    rng = np.random.default_rng(seed)
    dt = 1 / (realized.YEAR * STEPS)
    steps = rng.normal((mu - sigma ** 2 / 2) * dt, sigma * math.sqrt(dt), size=(days, STEPS))
    gaps = rng.normal(0, gap_sigma / math.sqrt(realized.YEAR), size=days) if gap_sigma else np.zeros(days)
    rows, close = [], 100.0
    for d in range(days):
        o = close * math.exp(gaps[d])
        path = o * np.exp(np.concatenate(([0.0], np.cumsum(steps[d]))))
        close = float(path[-1])
        rows.append((o, float(path.max()), float(path.min()), close))
    return pd.DataFrame(rows, columns=['open', 'high', 'low', 'close'])


class Unbiased(unittest.TestCase):
    """Over 4,000 sessions each estimator recovers the true volatility: close-to-close within 4% (about 3.5 standard
    errors), the range estimators within 5% (sampling error plus the discrete-range bias above)."""

    @classmethod
    def setUpClass(cls):
        cls.df = simulate(4000)

    def test_every_method_recovers_sigma(self):
        for method in realized.METHODS:
            with self.subTest(method=method):
                tol = 0.04 if method == 'close' else 0.05
                self.assertAlmostEqual(realized.realized_vol(self.df, method) / SIGMA, 1.0, delta=tol)

    def test_rolling_ends_on_the_whole_sample_value(self):
        tail = self.df.tail(64).reset_index(drop=True)
        for method in realized.METHODS:
            with self.subTest(method=method):
                n = 63 if method in ('close', 'yang_zhang') else 64
                self.assertAlmostEqual(realized.rolling_vol(self.df, n, method).iloc[-1],
                                       realized.realized_vol(tail, method), delta=1e-12)


class GapsAndDrift(unittest.TestCase):
    def test_yang_zhang_includes_the_overnight_gap_the_range_estimators_miss(self):
        gap = SIGMA / math.sqrt(2)  # overnight variance = half the open-to-close variance: total = sigma * sqrt(1.5)
        df = simulate(4000, gap_sigma=gap, seed=11)
        total = math.sqrt(SIGMA ** 2 + gap ** 2)
        self.assertAlmostEqual(realized.realized_vol(df, 'yang_zhang') / total, 1.0, delta=0.05)
        self.assertAlmostEqual(realized.realized_vol(df, 'close') / total, 1.0, delta=0.04)
        for method in ('parkinson', 'garman_klass', 'rogers_satchell'):
            self.assertLess(realized.realized_vol(df, method), 0.9 * total, method)

    def test_rogers_satchell_and_yang_zhang_ignore_a_strong_drift(self):
        df = simulate(4000, mu=3.0, seed=13)  # 300%/yr: a daily drift of about 0.9 session sigmas
        for method in ('rogers_satchell', 'yang_zhang'):
            self.assertAlmostEqual(realized.realized_vol(df, method) / SIGMA, 1.0, delta=0.05, msg=method)
        self.assertGreater(realized.realized_vol(df, 'parkinson') / SIGMA, 1.05)  # the range widens with drift


class Efficiency(unittest.TestCase):
    def test_range_based_estimators_scatter_less_than_close_to_close(self):
        df = simulate(300 * 21, seed=17)
        spread = {m: np.std([realized.realized_vol(df.iloc[i * 21:(i + 1) * 21].reset_index(drop=True), m)
                             for i in range(300)]) for m in realized.METHODS}
        for method in ('parkinson', 'garman_klass', 'rogers_satchell', 'yang_zhang'):
            self.assertLess(spread[method], spread['close'], method)
        self.assertLess(spread['garman_klass'], spread['parkinson'])


class Edges(unittest.TestCase):
    def test_constant_prices_have_zero_vol(self):
        flat = pd.DataFrame({'open': [10.0] * 30, 'high': [10.0] * 30, 'low': [10.0] * 30, 'close': [10.0] * 30})
        for method in realized.METHODS:
            self.assertEqual(realized.realized_vol(flat, method), 0.0, method)

    def test_bad_inputs_are_refused(self):
        df = simulate(10)
        with self.assertRaises(ValueError):
            realized.rolling_vol(df, 5, 'garch')
        with self.assertRaises(ValueError):
            realized.rolling_vol(df, 1)
        bad = df.copy()
        bad.loc[3, 'high'] = bad.loc[3, 'low'] - 1
        with self.assertRaises(ValueError):
            realized.rolling_vol(bad, 5)

    def test_yang_zhang_weight(self):
        self.assertAlmostEqual(realized.yz_k(21), 0.34 / (1.34 + 22 / 20), delta=1e-15)


if __name__ == '__main__':
    unittest.main()
