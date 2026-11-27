"""ADR 0042 item F (#3589): for a toml registered on or after ``registry.ADR_0042_FROM`` the develop PSR and DSR use
a dependence-adjusted sample size, ``metrics.effective_n``: n over the Newey-West (Bartlett, ``metrics.hac_lags``)
variance ratio, floored at 1 so it is never above n, and the adjusted PSR is never above the nominal one. An older or undated toml keeps the nominal sqrt(n - 1).

Synthetic series only; the temp-dir cases write nothing to the repo.
"""
import json
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import metrics, registry
from tests.research.test_registry_tightening import TempLab, experiment


def ar1(phi, n=750, mean=0.0006, sd=0.01, seed=3):
    """An AR(1) daily series with the given lag-one autocorrelation, rescaled to exactly ``mean`` and ``sd``."""
    e = np.random.default_rng(seed).normal(size=n)
    x = np.empty(n)
    x[0] = e[0]
    for t in range(1, n):
        x[t] = phi * x[t - 1] + e[t]
    x = (x - x.mean()) / x.std(ddof=1)
    return pd.Series(mean + sd * x, index=pd.bdate_range('2018-01-01', periods=n))


class EffectiveN(unittest.TestCase):
    def test_positive_autocorrelation_clears_nominal_but_not_adjusted(self):
        r = ar1(0.5)
        self.assertGreaterEqual(metrics.psr(r), 0.90)
        self.assertLess(metrics.psr(r, hac=True), 0.90)
        eff = metrics.effective_n(r)
        self.assertEqual((eff['method'], eff['n']), ('newey_west_bartlett_effective_n', 750))
        x = r.to_numpy() - r.mean()
        rho = float(x[1:] @ x[:-1]) / float(x @ x)
        andrews = int(1.1447 * (4 * rho ** 2 / ((1 - rho) ** 2 * (1 + rho) ** 2) * 750) ** (1 / 3))
        self.assertEqual(eff['lags'], max(int(4 * (750 / 100) ** (2 / 9)), andrews))  # NW 1994 or Andrews 1991
        self.assertGreater(eff['lags'], metrics.nw_lags(750))  # persistence: the plug-in wins over the rule of thumb
        self.assertGreater(eff['variance_ratio'], 2.0)
        self.assertAlmostEqual(eff['n_eff'], 750 / eff['variance_ratio'])
        self.assertLess(metrics.dsr(r, [0.01, 0.03, 0.05], hac=True), metrics.dsr(r, [0.01, 0.03, 0.05]))

    def test_an_iid_series_agrees_with_the_nominal_psr(self):
        for seed in range(20):
            with self.subTest(seed):
                r = ar1(0.0, seed=seed)
                nominal, adjusted = metrics.psr(r), metrics.psr(r, hac=True)
                self.assertLessEqual(adjusted, nominal)
                self.assertAlmostEqual(adjusted, nominal, delta=0.03)

    def test_negative_autocorrelation_never_raises_confidence_above_nominal(self):
        r = ar1(-0.5)
        self.assertLess(float(metrics._bartlett_lrv(r.to_numpy() - r.mean(), metrics.nw_lags(len(r)))),
                        float(((r - r.mean()) ** 2).mean()))  # unfloored, the ratio would be below 1
        eff = metrics.effective_n(r)
        self.assertEqual((eff['variance_ratio'], eff['n_eff']), (1.0, 750.0))
        self.assertEqual(metrics.psr(r, hac=True), metrics.psr(r))
        for seed in range(20):  # and nowhere above nominal, whatever the dependence
            for phi in (-0.6, -0.2, 0.0, 0.2, 0.6):
                r = ar1(phi, seed=seed)
                self.assertLessEqual(metrics.effective_n(r)['n_eff'], len(r))
                self.assertLessEqual(metrics.psr(r, hac=True), metrics.psr(r))

    def test_below_the_benchmark_the_adjusted_psr_is_not_above_nominal(self):
        r = ar1(0.4, mean=0.00035)  # per-period Sharpe 0.035
        for star in (0.05, 0.08):
            with self.subTest(star):
                adjusted = metrics.psr(r, star, hac=True)
                self.assertLess(adjusted, 0.5)
                self.assertEqual(adjusted, metrics.psr(r, star))  # the shrunk n would have pulled it toward 0.5

    def test_the_lags_grow_with_persistence_and_stay_bounded(self):
        def lags(phi, n):
            r = ar1(phi, n=n)
            return metrics.hac_lags(r.to_numpy() - r.mean())
        self.assertEqual(lags(0.0, 1260), metrics.nw_lags(1260))
        self.assertLess(lags(0.5, 1260), lags(0.8, 1260))
        self.assertLessEqual(lags(0.99, 40), 20)

    def test_the_default_path_and_the_hac_t_are_unchanged(self):
        r = ar1(0.3)
        n = len(r)
        sr = r.mean() / r.std()
        denom = 1 - float(r.skew()) * sr + (float(r.kurt()) + 3 - 1) / 4 * sr ** 2
        self.assertEqual(metrics.psr(r), float(metrics.N.cdf(sr * math.sqrt(n - 1) / math.sqrt(max(denom, 1e-12)))))
        x = r.to_numpy() - r.mean()
        lags = int(4 * (n / 100) ** (2 / 9))
        var = x @ x / n
        for k in range(1, lags + 1):
            var += 2 * (1 - k / (lags + 1)) * (x[k:] @ x[:-k]) / n
        self.assertEqual(metrics.newey_west_t(r), float(r.mean() / math.sqrt(var / n)))

    def test_short_series_keep_the_nominal_n(self):
        r = ar1(0.5, n=19)
        self.assertEqual(metrics.effective_n(r)['n_eff'], 19.0)
        self.assertEqual(metrics.psr(r, hac=True), metrics.psr(r))  # 0.0 under 20 rows, as before


class DevelopSe(TempLab):
    def setUp(self):
        super().setUp()
        self.net = ar1(0.5, n=130, mean=0.002, sd=0.01, seed=8)
        self.net.index = pd.bdate_range('2020-01-01', '2020-06-30')
        self.prices = {f: pd.DataFrame({'SPY': np.linspace(100, 120, len(self.net))}, index=self.net.index)
                       for f in ('open', 'high', 'low', 'close', 'volume')}
        self.rf = pd.Series(0.0, index=pd.date_range('2019-12-01', '2020-08-31'))  # zero rate: only F differs

    def develop(self, exp):
        with patch.object(registry.Experiment, 'load', return_value=exp), \
             patch.object(registry.Experiment, 'prices', return_value=self.prices), \
             patch.object(registry, '_require_gate'), \
             patch.dict(registry.EXECUTION, guard_fixture='close'), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=self.net, daily=None)):
            return registry.develop(exp.name, rf=self.rf)

    def test_a_toml_from_the_date_stores_the_adjusted_dsr_and_its_standard_error(self):
        new = self.develop(experiment('new', registered='2026-11-24'))
        x = metrics.excess_returns(self.net, self.rf)
        srs = [json.loads(line)['sr_per_period_over_tbills'] for line in registry.TRIALS.read_text().splitlines()]
        self.assertEqual(new['dev_dsr'], round(metrics.dsr(x, srs, hac=True), 4))
        self.assertLess(new['dev_dsr'], round(metrics.dsr(x, srs), 4))
        self.assertEqual(new['dev_dsr_se'], metrics.effective_n(x))
        self.assertEqual(new['dev_dsr_se']['method'], 'newey_west_bartlett_effective_n')

    def test_a_toml_before_the_date_keeps_the_nominal_dsr_and_stores_no_se(self):
        for exp in (experiment('old', registered='2026-11-23'), experiment('undated')):
            with self.subTest(exp.name):
                state = self.develop(exp)
                own = registry.trial_srs(exp.name, family=[])
                self.assertEqual(state['dev_dsr'], round(metrics.dsr(self.net, own), 4))
                self.assertNotIn('dev_dsr_se', state)


if __name__ == '__main__':
    unittest.main()
