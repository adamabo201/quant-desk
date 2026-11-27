"""Offline research-boundary regressions; every registry write stays in a temp dir."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.research import registry


class RegistryGuards(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)
        for name, value in [('RESULTS', self.results), ('TRIALS', self.results / 'trials.jsonl')]:
            patcher = patch.object(registry, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.exp = registry.Experiment(
            name='synthetic', hypothesis='offline fixture', strategy='guard_fixture',
            universe=['SPY'], signal_symbols=['SIGNAL'], benchmark='BENCH',
            dev=('2020-01-03', '2020-01-06'), holdout=('2020-01-07', None),
            fixed={'window': 2}, promotion=registry.DEFAULT_PROMOTION.copy())
        index = pd.date_range('2020-01-01', periods=10)
        frame = pd.DataFrame({'SPY': range(100, 110), 'SIGNAL': range(20, 30),
                              'BENCH': range(200, 210)}, index=index, dtype=float)
        self.prices = {field: frame.copy() for field in ('open', 'high', 'low', 'close', 'volume')}
        for patcher in [patch.object(registry.Experiment, 'load', return_value=self.exp),
                        patch.object(registry.Experiment, 'prices', return_value=self.prices),
                        patch.object(registry.data, 'DATA_VERSION', 2)]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.stats = dict(sharpe=2.0, sr_per_period=0.2, t_stat=3.0, max_dd=-0.05,
                          days=500, alpha_t=3.0, beta=0.2)

    def seed(self, config=None, version=1, looks=1):
        previous = {'at': 'old-look', 'config': {'window': 2} if config is None else config,
                    'looks': looks, 'data_version': version, 'stress': self.stats.copy()}
        state = {'selected': {'window': 2}, 'holdout': previous,
                 'dev_dsr': 0.99, 'trials': 1}
        registry._save_state(self.exp.name, state)
        return copy.deepcopy(previous)

    def evaluate_holdout(self, force=False):
        result = SimpleNamespace(net=pd.Series(0.01, index=self.prices['close'].index), daily=None)
        with patch.object(registry, 'simulate', return_value=result), \
             patch.object(registry.metrics, 'summary', return_value=self.stats.copy()):
            return registry.holdout(self.exp.name, force=force)

    def test_new_holdout_records_clean_evaluation_revision_without_touching_trials(self):
        commit = 'a' * 40
        registry._save_state(self.exp.name, {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1})
        registry.TRIALS.write_text('{"existing": true}\n')
        other = self.results / 'historical.json'
        other.write_text('{"holdout": {"at": "old"}}\n')
        before = other.read_bytes(), registry.TRIALS.read_bytes()
        with patch.object(registry, '_LOADED_PROVENANCE', (commit, 'pinned')), \
             patch.object(registry, '_checkout_provenance', return_value=(commit, 'pinned')):
            state = self.evaluate_holdout()
        self.assertEqual(state['holdout']['evaluated_at_commit'], commit)
        self.assertEqual(state['holdout']['evaluation_provenance'], 'pinned')
        self.assertEqual(state['holdout']['data_version'], 2)
        self.assertEqual(state['holdout']['review'], os.environ['HOLDOUT_REVIEW'])  # #2184: the look names its review
        self.assertEqual((other.read_bytes(), registry.TRIALS.read_bytes()), before)

    def test_relook_does_not_backfill_historical_provenance(self):
        previous = self.seed()
        commit = 'b' * 40
        with patch.object(registry, '_LOADED_PROVENANCE', (commit, 'pinned')), \
             patch.object(registry, '_checkout_provenance', return_value=(commit, 'pinned')):
            state = self.evaluate_holdout()
        self.assertEqual(state['previous_holdouts'], [previous])
        self.assertNotIn('evaluated_at_commit', state['previous_holdouts'][0])
        self.assertEqual(state['holdout']['evaluated_at_commit'], commit)

    def test_dirty_unavailable_or_changed_evaluation_stays_unpinned(self):
        clean = ('a' * 40, 'pinned')
        for loaded, start, end, reason in [
            (clean, (None, 'dirty'), clean, 'dirty'),
            (clean, clean, (None, 'dirty'), 'dirty'),
            ((None, 'dirty'), clean, clean, 'dirty'),
            (clean, clean, (None, 'unavailable'), 'unavailable'),
            (clean, clean, ('b' * 40, 'pinned'), 'changed'),
            (('b' * 40, 'pinned'), clean, clean, 'changed'),
        ]:
            with self.subTest(reason=reason, loaded=loaded, start=start, end=end):
                registry._save_state(self.exp.name, {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1})
                with patch.object(registry, '_LOADED_PROVENANCE', loaded), \
                     patch.object(registry, '_checkout_provenance', side_effect=[start, end]):
                    state = self.evaluate_holdout()
                self.assertIsNone(state['holdout']['evaluated_at_commit'])
                self.assertEqual(state['holdout']['evaluation_provenance'], reason)
                self.assertEqual(state['verdict'], 'PASS')  # provenance is not a new research gate

    def test_reassess_never_backfills_an_old_holdout(self):
        self.seed(version=2)
        before = registry.load_state(self.exp.name)['holdout']
        with patch.object(registry, 'list_experiments', return_value=[self.exp.name]):
            registry.reassess()
        self.assertEqual(registry.load_state(self.exp.name)['holdout'], before)

    def test_baseline_publication_failure_still_records_look_and_blocks_relook(self):
        registry._save_state(self.exp.name, {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1})
        state = self.evaluate_holdout()
        self.assertEqual(state['holdout']['baseline']['status'], 'unavailable')
        self.assertEqual(state['holdout']['looks'], 1)
        with self.assertRaises(SystemExit):
            self.evaluate_holdout()

    def test_baseline_export_uses_exact_stress_series_and_preserves_trials(self):
        registry._save_state(self.exp.name, {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1})
        registry.TRIALS.write_text('{"historical": true}\n')
        specs = self.results / 'specs'
        specs.mkdir()
        (specs / 'synthetic.toml').write_text('fixture spec')
        result = SimpleNamespace(net=pd.Series(.012345678901234567, index=self.prices['close'].index), daily=None)

        def simulate(exp, prices, config, bps, baseline_inputs=None):
            if baseline_inputs is not None:
                baseline_inputs.update(hashes={'prices/close': 'a' * 64}, cost={'stress_bps_per_turnover': bps})
            return result

        with patch.object(registry, 'EXPERIMENTS', specs), \
             patch.object(registry, 'simulate', side_effect=simulate), \
             patch.object(registry.metrics, 'summary', return_value=self.stats.copy()):
            state = registry.holdout(self.exp.name)
        ref = state['holdout']['baseline']
        self.assertEqual(ref['status'], 'available')
        payload = registry.baselines.read(ref, self.results / 'baselines')['payload']
        self.assertEqual([row[1] for row in payload['rows']], result.net.loc['2020-01-07':].tolist())
        self.assertEqual(registry.TRIALS.read_text(), '{"historical": true}\n')
        self.assertEqual(registry.load_state(self.exp.name)['holdout']['baseline'], ref)

        # A filesystem failure occurs after the look is durably recorded.
        registry._save_state(self.exp.name, {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1})

        def fail_publish(*args):
            recorded = registry.load_state(self.exp.name)['holdout']
            self.assertEqual(recorded['looks'], 1)
            self.assertEqual(recorded['baseline']['reason'], 'publication_pending')
            raise OSError('synthetic storage failure')

        with patch.object(registry, 'EXPERIMENTS', specs), \
             patch.object(registry, 'simulate', side_effect=simulate), \
             patch.object(registry.metrics, 'summary', return_value=self.stats.copy()), \
             patch.object(registry.baselines, 'publish', side_effect=fail_publish):
            failed = registry.holdout(self.exp.name)
        self.assertEqual(failed['holdout']['baseline']['error_type'], 'OSError')
        with self.assertRaises(SystemExit):
            registry.holdout(self.exp.name)

    def test_develop_truncates_every_panel_before_strategy_and_benchmark_but_keeps_warmup(self):
        observed = []

        def check_panels(prices):
            observed.append(prices)
            for frame in prices.values():
                self.assertEqual(frame.index[0], pd.Timestamp('2020-01-01'))
                self.assertEqual(frame.index[-1], pd.Timestamp(self.exp.dev[1]))
                self.assertEqual(len(frame), 6)

        def strategy(prices, window):
            check_panels(prices)
            self.assertIn('SIGNAL', prices['close'])
            return prices['close'][['SPY']].rolling(window).mean().notna().astype(float)

        original_benchmark = self.exp.benchmark_returns

        def benchmark(prices):
            check_panels(prices)
            return original_benchmark(prices)

        with patch.dict(registry.STRATEGIES, guard_fixture=strategy), \
             patch.dict(registry.EXECUTION, guard_fixture='close'), \
             patch.object(self.exp, 'benchmark_returns', side_effect=benchmark), \
             patch.object(registry.metrics, 'summary', return_value=self.stats.copy()), \
             patch.object(registry.metrics, 'dsr', return_value=0.99), \
             patch.object(registry, 'lookahead_check', return_value={'status': 'pass'}) as look:
            state = registry.develop(self.exp.name)
        self.assertEqual(len(observed), 2)
        check_panels(look.call_args.args[1])  # #3264: the look-ahead check gets the same cut panel
        self.assertEqual(state['selected'], {'window': 2})
        self.assertEqual(len(registry.TRIALS.read_text().splitlines()), 1)
        self.assertEqual(len(self.prices['close']), 10)  # cached input is unmodified

    def test_data_fix_same_config_gets_one_clean_look_and_archives_previous(self):
        previous = self.seed()
        state = self.evaluate_holdout()
        self.assertEqual(state['holdout']['looks'], 1)
        self.assertEqual(state['holdout']['data_version'], 2)
        self.assertEqual(state['previous_holdouts'], [previous])
        self.assertEqual(state['verdict'], 'PASS')
        with self.assertRaises(SystemExit):
            registry.holdout(self.exp.name)
        self.assertFalse(registry.TRIALS.exists())

    def test_data_fix_relook_after_the_dsr_fell_below_the_bar_saves_a_fail_not_the_old_pass(self):
        """Research review of #3629: a PASS whose re-developed DSR (after a data fix) is below its bar still gets its
        one clean re-look, and ``verdict`` saves the FAIL; the develop-bar refusal (#3621) never leaves the PASS."""
        self.seed()
        state = registry.load_state(self.exp.name)
        state.update(verdict='PASS', reasons=['old look'], dev_dsr=0.5)
        registry._save_state(self.exp.name, state)
        state = self.evaluate_holdout()
        self.assertEqual((state['holdout']['looks'], state['holdout']['data_version']), (1, 2))
        self.assertEqual(state['verdict'], 'FAIL')
        self.assertEqual(state['reasons'][0], 'dev DSR 0.50 vs 0.9 (1 trials)')
        self.assertEqual(registry.load_state(self.exp.name)['verdict'], 'FAIL')

    def test_forced_same_config_data_fix_preserves_clean_relook(self):
        previous = self.seed()
        state = self.evaluate_holdout(force=True)
        self.assertEqual(state['holdout']['looks'], 1)
        self.assertEqual(state['previous_holdouts'], [previous])
        self.assertEqual(state['verdict'], 'PASS')

    def test_data_fix_changed_config_refuses_before_loading_prices_or_writing_state(self):
        self.seed(config={'window': 3})
        path = registry._state_path(self.exp.name)
        before = path.read_bytes()
        with patch.object(self.exp, 'prices', return_value=self.prices) as prices, self.assertRaises(SystemExit):
            self.evaluate_holdout()
        prices.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(registry.TRIALS.exists())

    def test_forced_data_fix_changed_config_is_contaminated_and_archives_previous(self):
        for looks in (1, 3):
            with self.subTest(looks=looks):
                previous = self.seed(config={'window': 3}, looks=looks)
                state = self.evaluate_holdout(force=True)
                self.assertEqual(state['holdout']['looks'], looks + 1)
                self.assertEqual(state['previous_holdouts'], [previous])
                self.assertEqual(state['verdict'], 'FAIL')
                self.assertTrue(any('viewed' in reason for reason in state['reasons']))

    def test_missing_previous_config_cannot_get_clean_data_fix_look(self):
        self.seed()
        state = registry.load_state(self.exp.name)
        del state['holdout']['config']
        registry._save_state(self.exp.name, state)
        with self.assertRaises(SystemExit):
            self.evaluate_holdout()
        self.assertGreater(self.evaluate_holdout(force=True)['holdout']['looks'], 1)

    def test_same_version_repeat_requires_force_and_remains_contaminated(self):
        self.seed(version=2)
        with self.assertRaises(SystemExit):
            registry.holdout(self.exp.name)
        state = self.evaluate_holdout(force=True)
        self.assertEqual(state['holdout']['looks'], 2)
        self.assertEqual(state['verdict'], 'FAIL')

    def test_first_holdout_still_gets_one_clean_look(self):
        registry._save_state(self.exp.name, {'selected': {'window': 2}, 'dev_dsr': 0.99, 'trials': 1})
        state = self.evaluate_holdout()
        self.assertEqual(state['holdout']['looks'], 1)
        self.assertEqual(state['verdict'], 'PASS')

    def test_contaminated_same_config_stays_contaminated_after_data_fix(self):
        for looks in (2, 3):
            with self.subTest(looks=looks):
                self.seed(looks=looks)
                before = registry._state_path(self.exp.name).read_bytes()
                with self.assertRaises(SystemExit):
                    self.evaluate_holdout()
                self.assertEqual(registry._state_path(self.exp.name).read_bytes(), before)
                state = self.evaluate_holdout(force=True)
                self.assertEqual(state['holdout']['looks'], looks + 1)
                self.assertEqual(state['verdict'], 'FAIL')

    def test_changed_config_force_then_data_bump_cannot_launder_contamination(self):
        self.seed(config={'window': 3}, version=2)
        forced = self.evaluate_holdout(force=True)
        self.assertEqual(forced['holdout']['looks'], 2)
        self.assertEqual(forced['verdict'], 'FAIL')
        with patch.object(registry.data, 'DATA_VERSION', 3):
            with self.assertRaises(SystemExit):
                self.evaluate_holdout()
            state = self.evaluate_holdout(force=True)
        self.assertEqual(state['holdout']['looks'], 3)
        self.assertEqual(state['verdict'], 'FAIL')


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
