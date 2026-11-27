"""Discovery statistics (lab/research/discovery/stats.py, #615): explicit-N DSR, power and MinBTL, SPA, Holm and BH on known
cases, HLZ hurdles and Clopper-Pearson intervals. Offline and seeded."""
import json
import math
import unittest
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

from lab.research import metrics
from lab.explore import roster as explore
from lab.research.discovery import stats

N = NormalDist()


def series(mean: float, n: int = 2500, seed: int = 0, sd: float = 0.01) -> pd.Series:
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(mean, sd, n), index=pd.bdate_range('2006-06-01', periods=n))


class DeflatedSharpe(unittest.TestCase):
    def setUp(self):
        self.r = series(0.0009)
        self.srs = list(np.random.default_rng(1).normal(0.0, 0.015, 20))

    def test_dsr_is_non_increasing_in_n(self):
        values = [stats.dsr(self.r, self.srs, n_trials=n) for n in (20, 50, 100, 200, 430, 1000, 10000)]
        self.assertEqual(values, sorted(values, reverse=True))
        self.assertGreater(values[0], values[-1])
        self.assertEqual(stats.dsr(self.r, self.srs, n_trials=5), stats.dsr(self.r, self.srs))  # never below len

    def test_a_variance_floor_only_lowers_it(self):
        own = float(np.var(self.srs, ddof=1))
        self.assertEqual(stats.dsr(self.r, self.srs, var_floor=own / 2), stats.dsr(self.r, self.srs))
        self.assertLess(stats.dsr(self.r, self.srs, var_floor=own * 4), stats.dsr(self.r, self.srs))
        self.assertGreater(stats.expected_max_sr([], n_trials=200, var_floor=1e-4), 0)
        self.assertEqual(stats.expected_max_sr([0.01], n_trials=1, var_floor=1e-4), 0.0)

    def test_defaults_equal_lab_metrics(self):
        self.assertEqual(stats.expected_max_sr(self.srs), metrics.expected_max_sr(self.srs))
        self.assertEqual(stats.dsr(self.r, self.srs), metrics.dsr(self.r, self.srs))

    def test_bad_arguments_are_refused(self):
        for kwargs in ({'n_trials': 0}, {'n_trials': True}, {'n_trials': 2.0}, {'var_floor': -1.0},
                       {'var_floor': math.inf}, {'var_floor': True}):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                stats.expected_max_sr(self.srs, **kwargs)

    def test_the_expected_maximum_tracks_the_exact_integral(self):
        for n in (10, 50, 200, 1000):
            self.assertAlmostEqual(stats.expected_max_z(n), explore.expected_max(n), delta=0.05)
        self.assertEqual(stats.expected_max_z(1), 0.0)

    def test_per_period_sharpes(self):
        x = np.column_stack([self.r.to_numpy(), np.zeros(len(self.r))])
        out = stats.per_period_sharpes(x)
        self.assertAlmostEqual(out[0], self.r.mean() / self.r.std(), places=12)
        self.assertEqual(out[1], 0.0)


class PowerAndMinBTL(unittest.TestCase):
    def test_min_btl_formula(self):
        # Bailey, Borwein, López de Prado & Zhu (2014): with 5 years of data, at most about 45 independent
        # configurations before the best is expected to show an annualized Sharpe of 1 by luck.
        self.assertAlmostEqual(stats.min_btl(45, 1.0), 5.0, delta=0.05)
        self.assertAlmostEqual(stats.min_btl(45, 0.5), 4 * stats.min_btl(45, 1.0), places=9)
        for n in (10, 100, 1000):
            self.assertLess(stats.min_btl(n, 1.0), 2 * math.log(n))  # the paper's upper bound
            self.assertAlmostEqual(stats.min_btl(n, 1.0), stats.expected_max_z(n) ** 2, places=12)

    def test_the_threshold_solves_the_psr_equation(self):
        for star, rows in ((0.0, 2914), (0.03, 2914), (0.05, 500)):
            s = stats.dsr_threshold(star, rows)
            self.assertAlmostEqual(N.cdf((s - star) * math.sqrt(rows - 1) / math.sqrt(1 + s * s / 2)), 0.90,
                                   places=9)

    def test_power_rises_with_sharpe_and_falls_with_n(self):
        rows, var = 2914, 1 / 2914
        by_sr = [stats.dsr_power(s, 200, rows, var) for s in (0.5, 1.0, 1.5, 2.0)]
        by_n = [stats.dsr_power(1.0, n, rows, var) for n in (10, 50, 200, 1000)]
        self.assertEqual(by_sr, sorted(by_sr))
        self.assertEqual(by_n, sorted(by_n, reverse=True))
        need = stats.dsr_threshold(math.sqrt(var) * stats.expected_max_z(200), rows) * math.sqrt(252)
        self.assertAlmostEqual(stats.dsr_power(need, 200, rows, var), 0.5, places=6)
        self.assertAlmostEqual(stats.dsr_power(0.0, 1, rows, var, dsr_min=0.5), 0.5, places=6)
        table = stats.power_table((50, 200), (1.0,), rows, var)
        self.assertEqual([r['n'] for r in table], [50, 200])
        self.assertAlmostEqual(table[1]['power']['1'], round(by_n[2], 4))


class SPA(unittest.TestCase):
    def test_the_stationary_bootstrap(self):
        rng = np.random.default_rng(3)
        idx = stats.stationary_bootstrap_indices(1000, 5000, 4, 5, rng)
        self.assertEqual(idx.shape, (4, 5000))
        self.assertTrue(((idx >= 0) & (idx < 1000)).all())
        breaks = (np.diff(idx, axis=1) != 1) & ~((idx[:, :-1] == 999) & (idx[:, 1:] == 0))
        self.assertAlmostEqual(idx.size / (breaks.sum() + 4), 5.0, delta=0.4)  # mean block length
        again = stats.stationary_bootstrap_indices(1000, 5000, 4, 5, np.random.default_rng(3))
        self.assertTrue(np.array_equal(idx, again))
        x = np.random.default_rng(4).normal(size=(50, 3))
        small = stats.stationary_bootstrap_indices(50, 50, 6, 5, np.random.default_rng(5))
        self.assertTrue(np.allclose(stats.bootstrap_means(x, small), np.stack([x[i].mean(axis=0) for i in small])))

    def test_a_strong_model_is_detected(self):
        rng = np.random.default_rng(10)
        x = rng.normal(0, 0.01, (1000, 20))
        x[:, 7] += 0.002
        out = stats.spa(x, reps=500, rng=np.random.default_rng(11))
        self.assertLess(out['p_consistent'], 0.01)
        self.assertLessEqual(out['p_lower'], out['p_consistent'])
        self.assertLessEqual(out['p_consistent'], out['p_upper'])

    def test_pure_noise_rejects_at_about_the_nominal_rate(self):
        rejections = 0
        for seed in range(40):
            rng = np.random.default_rng(100 + seed)
            x = rng.normal(0, 0.01, (300, 5))
            rejections += stats.spa(x, reps=300, rng=np.random.default_rng(seed))['p_consistent'] < 0.05
        self.assertLessEqual(rejections, 6)

    def test_poor_models_do_not_hide_a_good_one(self):
        rng = np.random.default_rng(20)
        good = rng.normal(0.0012, 0.01, (800, 1))
        poor = rng.normal(-0.004, 0.01, (800, 60))
        alone = stats.spa(good, reps=500, rng=np.random.default_rng(21))
        crowd = stats.spa(np.hstack([good, poor]), reps=500, rng=np.random.default_rng(21))
        self.assertLess(alone['p_consistent'], 0.10)
        self.assertLessEqual(crowd['p_consistent'], alone['p_consistent'] + 0.05)  # Hansen: SPA_c ignores them
        self.assertGreaterEqual(crowd['p_upper'], crowd['p_consistent'])

    def test_a_zero_statistic_never_rejects(self):
        # #3537: every model loses, so the statistic clips to 0 and every bootstrap draw ties it; counting only draws
        # above it gave p = 0 (a "significant" loser). A tie counts, so p = 1.
        x = np.random.default_rng(5).normal(-0.01, 0.002, (300, 4))
        out = stats.spa(x, reps=200, rng=np.random.default_rng(6))
        self.assertEqual(out['stat'], 0.0)
        self.assertEqual((out['p_lower'], out['p_consistent'], out['p_upper']), (1.0, 1.0, 1.0))

    def test_a_positive_statistic_keeps_its_p_values(self):  # ties have probability zero above 0: as before #3537
        rng = np.random.default_rng(20)
        x = np.hstack([rng.normal(0.0012, 0.01, (800, 1)), rng.normal(-0.004, 0.01, (800, 60))])
        out = stats.spa(x, reps=500, rng=np.random.default_rng(21))
        self.assertAlmostEqual(out['stat'], 1.58493213392847, places=12)
        self.assertEqual((out['p_lower'], out['p_consistent'], out['p_upper']), (0.048, 0.048, 0.964))

    def test_no_committed_spa_result_rests_on_a_zero_statistic(self):
        # The tie rule moves a p only at a statistic of 0; every committed one is positive or already p = 1.
        rows = []

        def walk(node):
            if isinstance(node, dict):
                if 'spa_stat' in node:
                    rows.append(node)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
        walk(json.loads((Path(__file__).resolve().parents[2] / 'lab/results/desk_reality_check.json').read_text()))
        self.assertTrue(rows)
        self.assertEqual([r for r in rows if r['spa_stat'] <= 0 and r['spa_p'] != 1.0], [])

    def test_zero_variance_models_are_left_out(self):
        x = np.zeros((200, 3))
        out = stats.spa(x, reps=50, rng=np.random.default_rng(0))
        self.assertEqual((out['used'], out['p_consistent']), (0, 1.0))


class Corrections(unittest.TestCase):
    # Benjamini & Hochberg (1995), section 4: 15 p-values; BH at q = 0.05 rejects 4, Bonferroni and Holm reject 3.
    BH95 = [0.0001, 0.0004, 0.0019, 0.0095, 0.0201, 0.0278, 0.0298, 0.0344, 0.0459, 0.3240, 0.4262, 0.5719,
            0.6528, 0.7590, 1.000]

    def test_the_benjamini_hochberg_example(self):
        p = np.array(self.BH95)[np.random.default_rng(0).permutation(15)]
        reject, _ = stats.benjamini_hochberg(p, 0.05)
        self.assertEqual(sorted(p[reject].tolist()), self.BH95[:4])
        reject, _ = stats.holm(p, 0.05)
        self.assertEqual(sorted(p[reject].tolist()), self.BH95[:3])

    def test_adjusted_p_values(self):
        p = [0.01, 0.04, 0.03, 0.005]
        self.assertTrue(np.allclose(stats.benjamini_hochberg(p)[1], [0.02, 0.04, 0.04, 0.02]))
        self.assertTrue(np.allclose(stats.holm(p)[1], [0.03, 0.06, 0.06, 0.02]))
        self.assertTrue(np.allclose(stats.holm([0.5, 0.9])[1], [1.0, 1.0]))

    def test_one_sided_p_and_hurdles(self):
        self.assertTrue(np.allclose(stats.one_sided_p([0.0, 1.6448536269514722]), [0.5, 0.05]))
        h1, h200 = stats.hlz_hurdles(1), stats.hlz_hurdles(200)
        self.assertAlmostEqual(h1['single'], 1.959964, places=5)
        self.assertAlmostEqual(h1['bonferroni'], h1['single'], places=12)
        self.assertAlmostEqual(h200['bonferroni'], N.inv_cdf(1 - 0.05 / 400), places=12)
        self.assertGreater(h200['bonferroni'], 3.6)
        self.assertEqual(h200['hlz'], 3.0)

    def test_clopper_pearson(self):
        lo, hi = stats.clopper_pearson(5, 100)
        self.assertAlmostEqual(lo, 0.01643, delta=5e-4)
        self.assertAlmostEqual(hi, 0.11284, delta=5e-4)
        self.assertEqual(stats.clopper_pearson(0, 100)[0], 0.0)
        self.assertAlmostEqual(stats.clopper_pearson(0, 100)[1], 1 - 0.025 ** (1 / 100), delta=1e-6)
        self.assertEqual(stats.clopper_pearson(100, 100)[1], 1.0)


if __name__ == '__main__':
    unittest.main()
