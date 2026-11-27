"""A trial whose per-period Sharpe is None or nonfinite still counts in the Deflated Sharpe's N; only the variance
skips it, so the change can only raise the benchmark and lower a DSR (#2113). Offline and seeded."""
import math
import unittest
from statistics import NormalDist
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from lab.research.discovery import stats
from lab.research.studies import xvenue_common as xc

N = NormalDist()
EULER = 0.5772156649015329


def bench(var: float, n: int) -> float:
    return math.sqrt(var) * ((1 - EULER) * N.inv_cdf(1 - 1 / n) + EULER * N.inv_cdf(1 - 1 / (n * math.e)))


def returns(seed: int = 0) -> pd.Series:
    r = np.random.default_rng(seed).normal(0.0008, 0.01, 1500)
    return pd.Series(r, index=pd.bdate_range('2012-01-02', periods=1500))


class ExpectedMaxSr(unittest.TestCase):
    def test_a_none_or_nonfinite_sharpe_counts_in_n_not_the_variance(self):
        srs = [0.01, 0.03, None, math.nan, 0.02, math.inf]
        want = bench(float(np.var([0.01, 0.03, 0.02], ddof=1)), 6)
        self.assertAlmostEqual(metrics.expected_max_sr(srs), want, places=12)
        self.assertAlmostEqual(stats.expected_max_sr(srs), want, places=12)
        self.assertGreater(want, metrics.expected_max_sr([0.01, 0.03, 0.02]))  # N 6, not 3

    def test_counting_bad_trials_never_raises_a_dsr(self):
        rng = np.random.default_rng(7)
        for case in range(200):
            finite = list(rng.normal(0.0, 0.02, int(rng.integers(0, 6))))
            bad = [None, math.nan, -math.inf][:int(rng.integers(1, 4))]
            floor = None if case % 2 else float(rng.uniform(0, 4e-4))
            r = returns(case)
            with_bad = metrics.dsr(r, finite + bad, var_floor=floor)
            self.assertLessEqual(with_bad, metrics.dsr(r, finite, var_floor=floor) + 1e-15, case)
            self.assertTrue(math.isfinite(with_bad), case)

    def test_the_floor_holds_when_fewer_than_two_sharpes_are_finite(self):
        self.assertAlmostEqual(metrics.expected_max_sr([0.02, None, None], var_floor=1e-4), bench(1e-4, 3), places=12)
        self.assertEqual(metrics.expected_max_sr([0.02, None, None]), 0.0)  # no variance, no floor: as before
        self.assertEqual(metrics.finite_srs([1, None, math.nan, 2.5]), [1.0, 2.5])


class Readers(unittest.TestCase):
    def test_xvenue_trial_srs_keeps_every_trial(self):
        with mock.patch.object(registry, 'trial_srs', return_value=[0.01, None, math.nan]):
            self.assertEqual(len(xc.trial_srs('x')), 3)

    def test_deflation_args_floor_uses_the_finite_own_sharpes(self):
        exp = SimpleNamespace(trial_family=['other'], deflation={})
        out = registry.deflation_args(exp, [0.01, None, 0.03, math.nan])
        self.assertAlmostEqual(out['var_floor'], float(np.var([0.01, 0.03], ddof=1)), places=15)

    def test_recorded_null_sharpe_rows_count_in_n(self):
        """The 31 recorded rows with sr_per_period null (#2113) all reach the DSR's N."""
        for name in ('cross-venue-dislocation', 'cpcv-gate-check', 'discovery-null-calibration'):
            rows = registry.trial_rows(name)
            self.assertTrue(rows and all(row['sr_per_period'] is None for row in rows), name)
            self.assertEqual(len(xc.trial_srs(name)), len(rows), name)
            self.assertEqual(len(registry.trial_srs(name)), len(rows), name)


if __name__ == '__main__':
    unittest.main()
