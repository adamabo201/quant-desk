"""Statistical drift tests (``lab.research.drift_stats``) on seeded synthetic returns: a record drawn like its backtest stays
``ok``/``watch``, a shifted or wider one is flagged ``drift``; known answers for CUSUM, KS and drawdown; and
``lab.research.drift.stats`` carries them into the daily record without ever raising."""
from __future__ import annotations

import random
import unittest

from hypothesis import HealthCheck, given, settings, strategies as st

from lab.research import drift, drift_stats as D

BOUNDED = settings(derandomize=True, max_examples=100, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])


def draws(n, mu=0.0005, sd=0.01, seed=1):
    rng = random.Random(seed)
    return [rng.gauss(mu, sd) for _ in range(n)]


class KnownAnswers(unittest.TestCase):
    def test_drawdown(self):
        self.assertAlmostEqual(D.max_drawdown([0.1, -0.5, 0.2]), 0.5)
        self.assertEqual(D.max_drawdown([0.01, 0.02]), 0.0)

    def test_returns_from_series_and_curve(self):
        self.assertEqual([round(x, 6) for x in D.returns_from_cumulative([['a', 0.0], ['b', 0.1], ['c', None], ['d', 0.21]])],
                         [0.1, 0.1])
        self.assertEqual([round(x, 6) for x in D.returns_from_curve([(1, 100), (2, 110), (3, 99)])], [0.1, -0.1])

    def test_cusum_alarms_on_a_one_sigma_drop(self):
        c = D.cusum([-0.01] * 30, 0.0, 0.01)  # each step z = -1, + k 0.5: -0.5 a step, -5 after 10
        self.assertTrue(c['alarm'])
        self.assertEqual(c['alarm_at'], 9)
        self.assertFalse(D.cusum([0.0] * 100, 0.0, 0.01)['alarm'])
        self.assertIsNone(D.cusum([0.0], 0.0, 0.0)['alarm'])

    def test_ks(self):
        same = D.ks_2samp([1, 2, 3, 4], [1, 2, 3, 4])
        self.assertEqual(same['d'], 0.0)
        self.assertEqual(same['p'], 1.0)
        apart = D.ks_2samp(list(range(50)), list(range(100, 150)))
        self.assertEqual(apart['d'], 1.0)
        self.assertLess(apart['p'], 1e-6)
        self.assertEqual(D.ks_2samp([], [1]), {'d': None, 'p': None})

    def test_ks_pvalue_is_kolmogorovs_series(self):
        # Q_KS(1.5) = 2 (e^-4.5 - e^-18 + ...) = 0.02222; with n = m = 20000, sqrt(ne) d = 1.5 and Stephens'
        # small-sample correction is negligible
        self.assertAlmostEqual(D.ks_pvalue(0.015, 20000, 20000), 0.02222, delta=0.0005)
        self.assertLess(D.ks_pvalue(0.3, 50, 50), 0.02222)  # the correction is stricter at small n
        self.assertEqual(D.ks_pvalue(0.0, 10, 10), 1.0)


class Compare(unittest.TestCase):
    def test_too_few(self):
        out = D.compare([0.01] * 5, draws(300))
        self.assertEqual(out['verdict'], 'too_few')
        self.assertIn('needs', out['reason'])

    def test_like_the_backtest_is_not_drift(self):
        bad = 0
        for seed in range(20):
            out = D.compare(draws(60, seed=100 + seed), draws(500, seed=seed))
            bad += out['verdict'] == 'drift'
        self.assertLessEqual(bad, 1)  # at most one false alarm in twenty healthy sleeves

    def test_a_shifted_mean_is_drift(self):
        out = D.compare(draws(80, mu=-0.006, seed=7), draws(500, seed=3))
        self.assertEqual(out['verdict'], 'drift')
        self.assertIn('cusum', out['flags'])
        self.assertIn('mean_z', out['flags'])

    def test_a_wider_distribution_is_flagged(self):
        out = D.compare(draws(120, sd=0.03, mu=0.0005, seed=9), draws(500, seed=4))
        self.assertIn('volatility', out['flags'])
        self.assertIn('ks', out['flags'])

    def test_turnover_and_drawdown_flags(self):
        out = D.compare(draws(60, seed=11), draws(500, seed=5), live_turnover=4.0, backtest_turnover=2.0,
                        backtest_max_dd=0.001)
        self.assertIn('turnover', out['flags'])
        self.assertIn('drawdown', out['flags'])

    @BOUNDED
    @given(st.lists(st.floats(-0.2, 0.2), min_size=0, max_size=80), st.lists(st.floats(-0.2, 0.2), min_size=0, max_size=80))
    def test_never_raises(self, live, bt):
        out = D.compare(live + [float('nan'), 'x', True], bt)
        self.assertIn(out['verdict'], ('ok', 'watch', 'drift', 'too_few'))


class DriftRecord(unittest.TestCase):
    def test_stats_block(self):
        series = [[f'd{i}', x] for i, x in enumerate([0.0] + [sum(draws(i, seed=2)) for i in range(1, 40)])]
        curve = [(i, 100 * (1.0005 ** i)) for i in range(300)]
        s = drift.stats(series, curve)
        self.assertIn(s['verdict'], ('ok', 'watch', 'drift'))
        self.assertEqual(s['n'], 39)
        self.assertEqual(set(s), {'verdict', 'flags', 'n', 'reason', 'spacing', 'basis', 'cusum', 'ks_p', 'mean_z',
                                  'hit_rate_z', 'vol_ratio', 'dd_ratio'})
        self.assertEqual(drift.stats(None, None)['verdict'], 'too_few')
        self.assertEqual(drift.stats(object(), 5)['verdict'], 'unavailable')


    def test_a_weekly_sampled_curve_is_compared_on_the_live_frequency(self):
        """#3124: etf-sma-trend's holdout curve has a point every 5 sessions; its weekly returns against daily live
        returns read a volatility ratio of 0.38 and a KS flag. Live and backtest from one process now read ok."""
        from datetime import date, timedelta
        days, d = [], date(2018, 1, 2)
        while len(days) < 2200:
            if d.weekday() < 5:
                days.append(d)
            d += timedelta(days=1)
        rng = random.Random(7)
        r = [rng.gauss(0.0003, 0.0045) for _ in days]
        level, levels = 1.0, []
        for x in r:
            level *= 1 + x
            levels.append(level)
        curve = [(days[i].toordinal(), levels[i]) for i in range(0, len(days), 5)]
        live_days, cum, total = days[-60:-20], [], 1.0
        for x in [rng.gauss(0.0003, 0.0045) for _ in live_days]:
            total *= 1 + x
            cum.append(total - 1)
        series = [[f'{day.isoformat()}T14:00:00+00:00', v] for day, v in zip(live_days, cum)]
        s = drift.stats(series, curve)
        self.assertAlmostEqual(s['spacing'], 5.0, delta=0.3)
        self.assertNotIn('volatility', s['flags'])
        self.assertNotIn('ks', s['flags'])
        self.assertIsNone(s['ks_p'])
        self.assertGreater(s['vol_ratio'], 1 / D.VOL_FLAG)
        self.assertIn('rescaled', s['basis'])


if __name__ == '__main__':
    unittest.main()
