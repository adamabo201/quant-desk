"""ADR 0027: the research gate scores holdout Sharpe, t and alpha on returns above the 13-week T-bill."""
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import metrics, registry

DAYS = pd.bdate_range('2020-01-01', periods=520)


def rate(value, start='2019-01-01', end='2023-12-31'):
    return pd.Series(value, index=pd.date_range(start, end, freq='D'))


class ExcessMetrics(unittest.TestCase):
    def test_excess_subtracts_the_daily_bill_rate(self):
        r = pd.Series(0.001, index=DAYS)
        x = metrics.excess_returns(r, rate(0.0504))
        self.assertTrue(np.allclose(x, 0.001 - 0.0504 / 252))

    def test_a_rule_sitting_in_bills_has_a_huge_raw_sharpe_and_none_over_bills(self):
        noise = np.random.default_rng(0).normal(0, 1e-5, len(DAYS))
        r = pd.Series(0.04 / 252 + noise, index=DAYS)
        self.assertGreater(metrics.sharpe(r), 5)
        x = metrics.excess_summary(r, rate(0.04), r * 0 + 0.0004)
        self.assertLess(abs(x['sharpe']), 2.5)
        self.assertAlmostEqual(x['rf_mean'], 0.04)
        self.assertEqual(x['rf_days'], len(DAYS))

    def test_alpha_is_measured_on_both_excess_series(self):
        rng = np.random.default_rng(1)
        b = pd.Series(rng.normal(0.0004, 0.01, len(DAYS)), index=DAYS)
        r = 0.5 * b + 0.5 * 0.04 / 252  # half benchmark, half bills: no skill
        self.assertGreater(metrics.alpha_beta(r, b)['alpha_ann'], 0.015)
        self.assertAlmostEqual(metrics.excess_summary(r, rate(0.04), b)['alpha_ann'], 0.0, places=6)


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in [('RESULTS', Path(tmp.name)), ('TRIALS', Path(tmp.name) / 'trials.jsonl')]:
            p = patch.object(registry, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.exp = registry.Experiment(
            name='synthetic', hypothesis='offline fixture', strategy='guard_fixture', universe=['SPY'],
            benchmark='SPY', dev=('2019-01-01', '2019-12-31'), holdout=('2020-01-01', None), fixed={'window': 2},
            promotion=registry.DEFAULT_PROMOTION.copy())
        self.raw = dict(sharpe=2.0, t_stat=3.0, max_dd=-0.05, days=500, alpha_t=3.0, beta=0.2, end='2021-12-31')

    def state(self, excess=None):
        stress = self.raw | ({'excess': excess} if excess else {})
        return {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1,
                'holdout': {'looks': 1, 'config': {'window': 2}, 'data_version': registry.data.DATA_VERSION,
                            'stress': stress}}

    def test_a_look_scored_over_bills_is_judged_on_the_excess(self):
        verdict, reasons = registry.verdict(self.exp, self.state({'sharpe': 0.1, 't_stat': 0.2, 'alpha_t': 0.3}))
        self.assertEqual(verdict, 'FAIL')
        self.assertIn('holdout Sharpe over T-bills 0.10 vs 0.4', reasons)

    def test_a_look_recorded_before_adr_0027_keeps_its_raw_verdict_until_rescored(self):
        self.assertEqual(registry.verdict(self.exp, self.state())[0], 'PASS')

    def test_a_beta_above_one_never_raises_alpha_t_over_the_raw_value(self):
        self.raw['alpha_t'] = 0.8
        state = self.state({'sharpe': 1.0, 't_stat': 2.0, 'alpha_t': 1.5, 'beta': 1.6})
        verdict, reasons = registry.verdict(self.exp, state)
        self.assertEqual(verdict, 'INCUBATE')
        self.assertIn('holdout alpha t over T-bills 0.80 vs 1.0 (beta 1.60)', reasons)
        self.raw['alpha_t'] = 0.4
        self.assertEqual(registry.verdict(self.exp, self.state({'sharpe': 1.0, 't_stat': 2.0, 'alpha_t': 1.5}))[0],
                         'FAIL')

    def test_incubation_uses_the_excess_sharpe(self):
        state = self.state({'sharpe': 0.45, 't_stat': 1.5, 'alpha_t': 0.6})
        self.assertEqual(registry.verdict(self.exp, state)[0], 'FAIL')
        state = self.state({'sharpe': 0.6, 't_stat': 1.5, 'alpha_t': 0.6})
        self.assertEqual(registry.verdict(self.exp, state)[0], 'INCUBATE')

    def test_a_bill_series_that_misses_the_window_refuses_before_anything_is_saved(self):
        r = pd.Series(0.001, index=DAYS)
        with self.assertRaises(SystemExit):
            registry._excess('synthetic', r, r, rate(0.02, end='2020-06-30'))

    def test_an_unavailable_bill_series_refuses_the_holdout(self):
        with patch.object(registry, '_tbill', side_effect=RuntimeError('offline')), self.assertRaises(SystemExit):
            registry._tbill_or_exit('synthetic')

    def test_rescore_dry_run_writes_nothing_and_apply_records_the_change(self):
        registry._save_state('synthetic', self.state() | {'verdict': 'PASS'})
        r = pd.Series(0.04 / 252, index=DAYS) + np.random.default_rng(2).normal(0, 1e-5, len(DAYS))
        saved = registry.load_state('synthetic')
        window = r.loc['2020-01-01':'2021-12-31']
        saved['holdout']['stress'] |= {'sharpe': metrics.sharpe(window), 'days': len(window)}
        registry._save_state('synthetic', saved)
        before = copy.deepcopy(registry.load_state('synthetic'))
        prices = {'close': pd.DataFrame({'SPY': 100.0}, index=DAYS)}
        with patch.object(registry.Experiment, 'load', return_value=self.exp), \
             patch.object(registry.Experiment, 'prices', return_value=prices), \
             patch.object(registry.Experiment, 'benchmark_returns', return_value=r * 0 + 0.0004), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=r, daily=None)), \
             patch.object(registry, '_tbill', return_value=rate(0.04)), \
             patch.object(registry, '_require_gate'), patch.object(registry, '_backtest_only'):
            dry = registry.rescore_excess('synthetic')
            self.assertEqual(registry.load_state('synthetic'), before)
            self.assertEqual((dry['status'], dry['old_verdict'], dry['new_verdict']), ('dry run', 'PASS', 'FAIL'))
            done = registry.rescore_excess('synthetic', apply=True)
            again = registry.rescore_excess('synthetic')['status']
        after = registry.load_state('synthetic')
        self.assertEqual((done['status'], after['verdict']), ('applied', 'FAIL'))
        self.assertEqual(after['holdout']['looks'], 1)
        self.assertEqual(after['holdout']['rescored'][0]['old_verdict'], 'PASS')
        self.assertEqual(again, 'already scored')

    def test_rescore_refuses_when_the_saved_days_do_not_reproduce(self):
        registry._save_state('synthetic', self.state() | {'verdict': 'PASS'})
        r = pd.Series(0.001, index=DAYS)
        with patch.object(registry.Experiment, 'load', return_value=self.exp), \
             patch.object(registry.Experiment, 'prices', return_value={}), \
             patch.object(registry.Experiment, 'benchmark_returns', return_value=r), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=r, daily=None)), \
             patch.object(registry, '_tbill', return_value=rate(0.04)), \
             patch.object(registry, '_require_gate'), patch.object(registry, '_backtest_only'):
            out = registry.rescore_excess('synthetic', apply=True)
        self.assertIn('holdout days re-simulated, saved 500', out['status'])

    def test_rescore_refuses_a_toml_the_registry_gate_rejects(self):
        with patch.object(registry.Experiment, 'load', return_value=self.exp), \
             patch.object(registry, '_require_gate', side_effect=SystemExit('gate')), self.assertRaises(SystemExit):
            registry.rescore_excess('synthetic', apply=True)

    def test_rescore_refuses_when_the_saved_sharpe_does_not_reproduce(self):
        self.raw['days'] = len(DAYS.intersection(pd.bdate_range('2020-01-01', '2021-12-31')))
        registry._save_state('synthetic', self.state() | {'verdict': 'PASS'})
        r = pd.Series(np.random.default_rng(3).normal(0, 0.01, len(DAYS)), index=DAYS)
        with patch.object(registry.Experiment, 'load', return_value=self.exp), \
             patch.object(registry.Experiment, 'prices', return_value={}), \
             patch.object(registry.Experiment, 'benchmark_returns', return_value=r), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=r, daily=None)), \
             patch.object(registry, '_tbill', return_value=rate(0.04)), \
             patch.object(registry, '_require_gate'), patch.object(registry, '_backtest_only'):
            out = registry.rescore_excess('synthetic', apply=True)
        self.assertTrue(out['status'].startswith('not rescored: stress Sharpe re-simulates'))
        self.assertNotIn('excess', registry.load_state('synthetic')['holdout']['stress'])

    def test_develop_records_excess_over_tbills_when_available(self):
        dev_days = pd.bdate_range('2019-01-01', '2019-12-31')
        r = pd.Series(0.04 / 252, index=dev_days) + np.random.default_rng(0).normal(0, 1e-5, len(dev_days))
        prices = {f: pd.DataFrame({'SPY': 100.0}, index=dev_days) for f in ('open', 'high', 'low', 'close', 'volume')}
        with patch.object(registry.Experiment, 'load', return_value=self.exp), \
             patch.object(registry.Experiment, 'prices', return_value=prices), \
             patch.object(registry.Experiment, 'benchmark_returns', return_value=r * 0 + 0.0004), \
             patch.dict(registry.EXECUTION, guard_fixture='close'), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=r, daily=None)), \
             patch.object(registry, '_tbill', return_value=rate(0.04)):
            state = registry.develop('synthetic', rf=rate(0.04))
        self.assertGreater(state['dev_stats']['sharpe'], 5.0)
        self.assertLess(abs(state['dev_excess']['sharpe']), 2.5)

    def test_ex_ante_vol_scale_floors_flat_cash_windows(self):
        from lab.strategies import library as strategies
        idx = pd.bdate_range('2020-01-01', periods=100)
        rng = np.random.default_rng(11)
        close = pd.DataFrame({'SPY': 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, len(idx))))}, index=idx)
        w = pd.DataFrame({'SPY': 0.0}, index=idx)
        w.iloc[80:] = 0.25  # flat for 80 days, then 25% weight turns on
        ex_post = strategies._vol_scale(close, w, target_vol=0.10, window=63, max_gross=1.0, ex_ante=False)
        ex_ante = strategies._vol_scale(close, w, target_vol=0.10, window=63, max_gross=1.0, ex_ante=True)
        self.assertEqual(ex_post.iloc[81]['SPY'], 1.0)  # ex-post spikes to max_gross on the second active day
        self.assertLess(ex_ante.iloc[80]['SPY'], 0.40)  # ex-ante scales by SPY's ~32% annual vol from day 1


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
