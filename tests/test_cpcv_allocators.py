import importlib.util
import itertools
import unittest

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import allocators, cpcv_gate

HAS_SKFOLIO = importlib.util.find_spec('skfolio') is not None


def toy_splits(n_rows: int, n_folds: int = 4, n_test: int = 2):
    """Plain combinatorial splits (no purge) with the path ids CPCV uses: fold f's k-th appearance -> path k."""
    folds = np.array_split(np.arange(n_rows), n_folds)
    combos = list(itertools.combinations(range(n_folds), n_test))
    seen = [0] * n_folds
    splits, path_ids = [], []
    for combo in combos:
        train = np.concatenate([folds[f] for f in range(n_folds) if f not in combo])
        splits.append((train, [folds[f] for f in combo]))
        path_ids.append([seen[f] for f in combo])
        for f in combo:
            seen[f] += 1
    return splits, np.asarray(path_ids), seen[0]


def frame(values: dict, n: int, seed: int = 0) -> pd.DataFrame:
    idx = pd.bdate_range('2010-01-01', periods=n)
    return pd.DataFrame(values, index=idx)


class CpcvScores(unittest.TestCase):
    def test_a_dominant_configuration_has_zero_pbo_and_positive_paths(self):
        rng = np.random.default_rng(1)
        n = 400
        R = frame({0: rng.normal(0.002, 0.01, n), 1: rng.normal(-0.001, 0.01, n), 2: rng.normal(0.0, 0.01, n)}, n)
        splits, path_ids, n_paths = toy_splits(n)
        s = cpcv_gate.cpcv_scores(R, splits, path_ids, n_paths)
        self.assertEqual((s['splits'], s['paths']), (6, 3))
        self.assertEqual(s['pbo'], 0.0)
        self.assertEqual(s['paths_positive'], 3)
        self.assertEqual(s['selected_counts'], {0: 6})
        self.assertEqual(s['rows_per_path'], [n])  # every path covers every dev row exactly once
        self.assertTrue(cpcv_gate.agrees(s, 3)[0])

    def test_pure_noise_grid_overfits_about_half_the_time(self):
        rng = np.random.default_rng(7)
        n, m = 600, 40
        R = frame({i: rng.normal(0, 0.01, n) for i in range(m)}, n)
        splits, path_ids, n_paths = toy_splits(n, 6, 3)
        s = cpcv_gate.cpcv_scores(R, splits, path_ids, n_paths)
        self.assertGreater(s['pbo'], 0.2)
        self.assertLess(s['pbo'], 0.8)

    def test_a_single_configuration_has_no_pbo_and_identical_paths(self):
        rng = np.random.default_rng(3)
        n = 300
        R = frame({0: rng.normal(0.001, 0.01, n)}, n)
        splits, path_ids, n_paths = toy_splits(n)
        s = cpcv_gate.cpcv_scores(R, splits, path_ids, n_paths)
        self.assertIsNone(s['pbo'])
        self.assertEqual(len(set(s['path_sharpes'])), 1)
        ok, why = cpcv_gate.agrees(s, n_paths)
        self.assertIn('n/a', why)

    def test_the_selection_uses_training_rows_only(self):
        # config 1 is great on fold 0 only; a split testing on fold 0 must not pick it from its test rows
        n = 400
        base = np.tile([0.001, -0.0005], n // 2)
        spike = base.copy()
        spike[:100] = 0.02
        spike[100:] = -0.002
        R = frame({0: base, 1: spike}, n)
        splits, path_ids, n_paths = toy_splits(n)
        for s_i, (train, tests) in enumerate(splits):
            if 0 in np.concatenate(tests):
                sub = cpcv_gate.cpcv_scores(R, [splits[s_i]], np.array([[0, 0]]), 1)
                self.assertEqual(sub['selected_counts'], {0: 1})

    def test_agreement_rule_is_the_preregistered_one(self):
        spec = registry.Experiment.load('cpcv-gate-check').fixed
        self.assertEqual((spec['n_folds'], spec['n_test_folds'], spec['purged_size'], spec['embargo_size']),
                         (10, 2, 5, 21))
        self.assertFalse(cpcv_gate.agrees({'pbo': 0.5, 'paths_positive': 9, 'path_sharpe_median': 1.0}, 9)[0])
        self.assertFalse(cpcv_gate.agrees({'pbo': 0.1, 'paths_positive': 7, 'path_sharpe_median': 1.0}, 9)[0])
        self.assertTrue(cpcv_gate.agrees({'pbo': 0.49, 'paths_positive': 8, 'path_sharpe_median': 1.0}, 9)[0])

    @unittest.skipUnless(HAS_SKFOLIO, 'skfolio is a research-only dependency (requirements-research.txt)')
    def test_skfolio_splits_purge_embargo_and_cover_every_row_per_path(self):
        splits, path_ids, n_paths = cpcv_gate.make_splits(1000, 10, 2, 5, 21)
        self.assertEqual((len(splits), n_paths, path_ids.shape), (45, 9, (45, 2)))
        train, tests = splits[0]  # test folds 0 and 1 = rows 0..199
        self.assertEqual(train.min(), 200 + 5 + 21)
        for p in range(n_paths):
            rows = np.concatenate([tests[j] for (_, tests), ids in zip(splits, path_ids) for j in range(2)
                                   if ids[j] == p])
            self.assertEqual(sorted(rows.tolist()), list(range(1000)))


class Allocators(unittest.TestCase):
    def test_weights_are_long_only_and_fully_invested(self):
        rng = np.random.default_rng(5)
        hist = frame({'a': rng.normal(0.001, 0.01, 200), 'b': rng.normal(0.0, 0.02, 200),
                      'c': rng.normal(-0.001, 0.01, 200)}, 200)
        fns = [allocators.w_equal, allocators.w_inverse_vol, allocators.w_sharpe_rule]
        if HAS_SKFOLIO:
            fns.append(allocators.w_hrp)
        for fn in fns:
            w = fn(hist)
            self.assertAlmostEqual(float(w.sum()), 1.0, places=9, msg=fn.__name__)
            self.assertTrue((w >= -1e-12).all(), fn.__name__)
        iv = allocators.w_inverse_vol(hist)
        self.assertGreater(iv[0], iv[1])  # the calmer sleeve gets more

    def test_sharpe_rule_is_the_live_rule(self):
        from lab.trading.live import promoted_weights

        rng = np.random.default_rng(9)
        hist = frame({'a': rng.normal(0.002, 0.01, 300), 'b': rng.normal(0.0005, 0.01, 300)}, 300)
        ppy = 252
        sh = [float(hist[c].mean() / hist[c].std() * np.sqrt(ppy)) for c in hist]
        np.testing.assert_allclose(allocators.w_sharpe_rule(hist), promoted_weights(sh))

    def test_walk_forward_uses_only_past_rows_and_charges_rebalance_costs(self):
        n = 120
        R = frame({'a': np.full(n, 0.001), 'b': np.full(n, 0.002)}, n)
        seen = []

        def spy(hist):
            seen.append(hist.index[-1])
            return np.array([0.5, 0.5])

        out = allocators.run_allocator(R, spy, lookback=20, rebalance=10, cost_bps=pd.Series({'a': 10.0, 'b': 40.0}))
        rebalance_rows = [R.index[t] for t in range(20, n, 10)]
        for last, row in zip(seen, rebalance_rows):
            self.assertLess(last, row)  # the weights for row t come from rows before t
        self.assertEqual(out['net'].index[0], R.index[20])
        # first rebalance from cash: |0.5| x 10bp + |0.5| x 40bp = 25bp
        self.assertAlmostEqual(out['cost'].iloc[0], 0.0025, places=12)
        self.assertAlmostEqual(out['net'].iloc[0], 0.5 * 0.001 + 0.5 * 0.002 - 0.0025, places=12)
        self.assertGreater(out['cost'].iloc[10], 0)  # drift back to 50/50 costs something
        self.assertEqual(out['cost'].iloc[1], 0.0)

    def test_evaluate_scores_every_allocator_on_the_same_rows(self):
        rng = np.random.default_rng(11)
        n = 400
        R = frame({'a': rng.normal(0.001, 0.01, n), 'b': rng.normal(0.0005, 0.01, n)}, n)
        saved = dict(allocators.ALLOCATORS)
        if not HAS_SKFOLIO:
            allocators.ALLOCATORS['hrp'] = allocators.w_inverse_vol
        try:
            res = allocators.evaluate(R, pd.Series({'a': 8.0, 'b': 8.0}), [50, 100], 21)
        finally:
            allocators.ALLOCATORS.clear()
            allocators.ALLOCATORS.update(saved)
        self.assertEqual(len(res['table']), 8)
        self.assertEqual({r['start'] for r in res['table'].values()}, {str(R.index[100].date())})
        self.assertIn(res['selected_lookback'], (50, 100))

    def test_experiment_windows_sit_inside_every_member_dev_window(self):
        spec = registry.Experiment.load('hrp-allocator').fixed
        for key, members in spec['sets'].items():
            lo, hi = spec['windows'][key]
            for m in members:
                dev = registry.Experiment.load(m).dev
                self.assertGreaterEqual(lo, dev[0], m)
                self.assertLessEqual(hi, dev[1], m)
                self.assertLess(hi, registry.Experiment.load(m).holdout[0], m)

    def test_experiment_dev_windows_end_before_their_holdouts(self):
        exp = registry.Experiment.load('hrp-allocator')
        self.assertLess(exp.dev[1], exp.holdout[0])  # top-level (leaderboard) windows do not overlap
        for key, (lo, hi) in exp.fixed['windows'].items():
            self.assertLess(lo, hi)
            self.assertLess(hi, exp.fixed['holdout_windows'][key][0], key)


if __name__ == '__main__':
    unittest.main()
