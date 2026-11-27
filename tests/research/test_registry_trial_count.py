"""Trial counting: re-runs on identical inputs don't count (user decision 2026-09-27, #122); everything else does.

Every write goes to a temp dir. Only RealTrialsFile reads the real ledger/receipt;
run Fingerprinted and Legacy explicitly for synthetic-only grouping coverage.
"""
import hashlib
from itertools import permutations
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import registry

CFG = {'window': 150, 'band': 0.02}
STATS = {'days': 2917, 'cagr': 0.041, 'sharpe': 0.7185, 'max_dd': -0.16, 't_stat': 2.65, 'psr': 0.99,
         'sortino': None, 'sr_per_period': 0.0453}
FP = {'data_fingerprint': 'sha256:aaaa', 'code_commit': '0f757ae'}
CONTROL = {'run': 'numpy_control', 'numpy': '2.4.6', 'python': '3.12.3', 'pandas': '3.0.6', 'note': 'control'}
PROV = ('at', 'run', 'numpy', 'python', 'pandas', 'note')


def row(experiment='exp-a', config=CFG, start='2006-06-01', end='2017-12-29', at='2026-09-25T06:59:15+00:00',
        fingerprints=True, **changes):
    return {'experiment': experiment, 'at': at, 'config': dict(config), 'start': start, 'end': end,
            **STATS, **(FP if fingerprints else {}), **changes}


def sha(rows):
    return hashlib.sha256(json.dumps([{k: v for k, v in r.items() if k not in PROV} for r in rows],
                                     sort_keys=True).encode()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)
        self.trials = self.results / 'trials.jsonl'
        for name, value in [('RESULTS', self.results), ('TRIALS', self.trials)]:
            patcher = patch.object(registry, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, *rows):
        self.trials.write_text(''.join(json.dumps(r) + '\n' for r in rows))


class Fingerprinted(Base):
    """Prospective rule: skipped only when config, window, every input fingerprint and the statistics match."""

    def test_identical_inputs_and_stats_are_not_counted(self):
        self.write(row(), row(at='2026-09-28T19:48:00+00:00'))
        self.assertEqual(registry.trial_count('exp-a'), 1)
        self.assertEqual(registry.trial_srs('exp-a'), [STATS['sr_per_period']])
        self.assertEqual(len(self.trials.read_text().splitlines()), 2)  # nothing is removed from the file

    def test_float_noise_counts_as_a_distinct_recorded_result(self):
        self.write(row(), row(sharpe=STATS['sharpe'] + 1e-12))
        self.assertEqual(registry.trial_count('exp-a'), 2)

    def test_every_tolerance_chain_permutation_retains_all_exact_values(self):
        values = [0.0, .75e-9, 1.5e-9]
        for ordered in permutations(values):
            with self.subTest(ordered=ordered):
                rows = [row(sr_per_period=value) for value in ordered]
                self.write(*rows, *[dict(r, at='later') for r in rows])
                self.assertEqual(registry.trial_rows('exp-a'), rows)
                self.assertEqual(registry.trial_count('exp-a'), 3)
                self.assertCountEqual(registry.trial_srs('exp-a'), values)

    def test_exact_statistic_type_and_key_boundaries(self):
        cases = [
            ({'s': 1}, {'s': 1.0}, 1),
            ({'s': -0.0}, {'s': 0}, 1),
            ({'s': 2 ** 53 + 1}, {'s': float(2 ** 53 + 1)}, 2),
            ({'s': 10 ** 400}, {'s': 10 ** 400}, 1),
            ({'s': 10 ** 400}, {'s': 10 ** 400 + 1}, 2),
            ({'s': True}, {'s': True}, 1),
            ({'s': False}, {'s': False}, 1),
            ({'s': True}, {'s': 1}, 2),
            ({'s': False}, {'s': 0.0}, 2),
            ({'s': None}, {'s': None}, 1),
            ({'s': None}, {'s': 0}, 2),
            ({'s': 1}, {'s': 1, 'nullable': None}, 2),
            ({'s': 1, 't': None}, {'t': None, 's': 1.0}, 1),
            ({}, {}, 2),
            ({'s': '1', 't': 0}, {'s': '1', 't': 0}, 1),
            ({'s': '1', 't': 0}, {'s': '1.0', 't': 0}, 2),
            ({'s': '1', 't': 0}, {'s': 1, 't': 0}, 2),
        ]
        for first, second, count in cases:
            with self.subTest(first=first, second=second):
                inputs = {key: value for key, value in row().items() if key not in STATS}
                self.write(dict(inputs, **first), dict(inputs, **second, at='later'))
                self.assertEqual(registry.trial_count('exp-a'), count)
                self.write(dict(inputs, **second), dict(inputs, **first, at='later'))
                self.assertEqual(registry.trial_count('exp-a'), count)

    def test_nonfinite_statistics_never_deduplicate(self):
        for value in (float('nan'), float('inf'), float('-inf')):
            with self.subTest(value=value):
                self.write(row(sharpe=value), row(sharpe=value, at='later'))
                self.assertEqual(registry.trial_count('exp-a'), 2)

    def test_equal_stats_different_data_fingerprint_counts(self):
        self.write(row(), row(data_fingerprint='sha256:bbbb'))
        self.assertEqual(registry.trial_count('exp-a'), 2)

    def test_equal_stats_different_code_commit_counts(self):
        self.write(row(), row(code_commit='1234567'))
        self.assertEqual(registry.trial_count('exp-a'), 2)

    def test_missing_fingerprint_counts(self):
        partial = row()
        del partial['code_commit']
        self.write(row(), partial)
        self.assertEqual(registry.trial_count('exp-a'), 2)

    def test_other_differing_or_missing_provenance_counts(self):
        self.write(row(), row(data_source='yahoo'), row(data_source='alpaca'))
        self.assertEqual(registry.trial_count('exp-a'), 3)

    def test_changed_statistics_counts(self):
        self.write(row(), row(sharpe=0.718536), row(t_stat=2.650001), row(calmar=0.37))
        self.assertEqual(registry.trial_count('exp-a'), 4)

    def test_same_config_different_window_counts(self):
        self.write(row(), row(end='2018-12-31'), row(start='2007-01-02'))
        self.assertEqual(registry.trial_count('exp-a'), 3)

    def test_different_config_counts_and_key_order_does_not(self):
        self.write(row(), row(config={'window': 200, 'band': 0.02}), row(config={'band': 0.02, 'window': 150}))
        self.assertEqual(registry.trial_count('exp-a'), 2)

    def test_other_experiment_is_counted_separately(self):
        self.write(row(), row(experiment='exp-b'))
        self.assertEqual((registry.trial_count('exp-a'), registry.trial_count('exp-b')), (1, 1))

    def test_rows_without_statistics_never_collapse(self):
        bare = {'experiment': 'exp-a', 'at': 'x', 'config': CFG, 'start': 's', 'end': 'e', **FP}
        self.write(bare, bare)
        self.assertEqual(registry.trial_count('exp-a'), 2)

    def test_study_row_uses_distinct_count(self):
        self.write(row(experiment='study-a'), row(experiment='study-a', at='later'),
                   row(experiment='study-a', t_stat=1.0))
        exp = SimpleNamespace(name='study-a', study='no-such-study', strategy='s', hypothesis='h', universe=[],
                              holdout=('2025-01-01', None), benchmark=None, live=False, notes='', kind='kalshi_study')
        self.assertEqual(registry.study_row(exp)['trials'], 2)


class Legacy(Base):
    """Rows without fingerprints always count, unless they are an evidenced historical reproduction."""

    def test_identical_legacy_rows_count(self):
        self.write(row(fingerprints=False), row(fingerprints=False, at='later'))
        self.assertEqual(registry.trial_count('exp-a'), 2)

    def numpy_control(self, receipt=True, **entry_changes):
        original = row(fingerprints=False)
        refreshed = [row(fingerprints=False, at='2026-09-26T19:48:10+00:00', sharpe=0.718536),
                     row(fingerprints=False, config={'window': 200}, at='2026-09-26T19:48:10+00:00')]
        controls = [dict(r, at='2026-09-26T19:46:09+00:00', **CONTROL) for r in refreshed]
        self.write(original, *refreshed, *controls)
        if receipt:
            entry = {'configs': 2, 'rows_sha256_numpy246': sha(controls), 'rows_sha256_numpy253': sha(refreshed)}
            entry.update(entry_changes)
            (self.results / 'dev_rerun_numpy25.receipt.json').write_text(json.dumps({'etf_rows': {'exp-a': entry}}))
        return original, refreshed, controls

    def test_numpy_controls_with_receipt_are_skipped(self):
        original, refreshed, _ = self.numpy_control()
        self.assertEqual(registry.trial_rows('exp-a'), [original, *refreshed])

    def test_numpy_controls_without_receipt_count(self):
        self.numpy_control(receipt=False)
        self.assertEqual(registry.trial_count('exp-a'), 5)

    def test_numpy_controls_with_mismatched_receipt_count(self):
        self.numpy_control(rows_sha256_numpy246='0' * 64)
        self.assertEqual(registry.trial_count('exp-a'), 5)
        self.numpy_control(rows_sha256_numpy253='0' * 64)
        self.assertEqual(registry.trial_count('exp-a'), 5)
        self.numpy_control(configs=3)
        self.assertEqual(registry.trial_count('exp-a'), 5)

    def test_numpy_control_without_exact_twin_counts(self):
        original, refreshed, controls = self.numpy_control()
        changed = [dict(controls[0], sharpe=0.7), controls[1]]
        self.write(original, *refreshed, *changed)
        (self.results / 'dev_rerun_numpy25.receipt.json').write_text(json.dumps({'etf_rows': {'exp-a': {
            'configs': 2, 'rows_sha256_numpy246': sha(changed), 'rows_sha256_numpy253': sha(refreshed)}}}))
        self.assertEqual(registry.trial_count('exp-a'), 5)

    def test_unlisted_run_label_counts(self):
        self.write(row(fingerprints=False), row(fingerprints=False, run='other_control'))
        self.assertEqual(registry.trial_count('exp-a'), 2)


class RealTrialsFile(unittest.TestCase):
    """The first 718 lines of the append-only file are fixed (#214's re-runs and numpy controls end there)."""

    def test_counts_on_recorded_rows(self):
        lines = registry.TRIALS.read_text().splitlines()[:718]
        recorded = [json.loads(line) for line in lines if line.strip()]
        rows = registry.distinct_trials(recorded)
        count = lambda name: sum(1 for r in rows if r['experiment'] == name)
        names = ('ibs-reversion', 'etf-sma-trend', 'etf-sma-trend-volmanaged', 'etf-tsmom-ls',
                 'sma-trend-broad-replication', 'kalshi-long-horizon-favourite')
        self.assertEqual({name: count(name) for name in names},
                         {'ibs-reversion': 48, 'etf-sma-trend': 36, 'etf-sma-trend-volmanaged': 12,
                          'etf-tsmom-ls': 8, 'sma-trend-broad-replication': 2, 'kalshi-long-horizon-favourite': 18})
        controls = [r for r in recorded if r.get('run') == 'numpy_control']
        self.assertEqual(len(controls), 53)
        self.assertFalse(any(c in rows for c in controls))  # skipped only through the receipt
        self.assertEqual(len(rows), len(recorded) - 53)


class DevelopTwice(unittest.TestCase):
    """registry.develop rows carry no fingerprints yet, so every develop run counts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        results = Path(tmp.name)
        for name, value in [('RESULTS', results), ('TRIALS', results / 'trials.jsonl')]:
            patcher = patch.object(registry, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.exp = registry.Experiment(
            name='synthetic', hypothesis='offline fixture', strategy='guard_fixture', universe=['SPY'],
            signal_symbols=[], benchmark='SPY', dev=('2020-01-01', '2020-06-30'), holdout=('2020-07-01', None),
            fixed={'window': 2}, promotion=registry.DEFAULT_PROMOTION.copy())
        index = pd.bdate_range('2020-01-01', periods=160)
        frame = pd.DataFrame({'SPY': np.linspace(100, 120, len(index))}, index=index)
        prices = {field: frame.copy() for field in ('open', 'high', 'low', 'close', 'volume')}
        for patcher in [patch.object(registry.Experiment, 'load', return_value=self.exp),
                        patch.object(registry.Experiment, 'prices', return_value=prices),
                        patch.dict(registry.EXECUTION, guard_fixture='close')]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.index = index

    def develop(self, seed):
        net = pd.Series(np.random.default_rng(seed).normal(0.001, 0.01, len(self.index)), index=self.index)
        with patch.object(registry, 'simulate', return_value=SimpleNamespace(net=net, daily=None)):
            return registry.develop(self.exp.name)

    def test_rerun_without_fingerprints_counts(self):
        # A dirty checkout records a null code_commit (#1939), so even an identical re-run counts.
        dirty = (None, 'dirty')
        for patcher in [patch.object(registry, '_LOADED_PROVENANCE', dirty),
                        patch.object(registry, '_checkout_provenance', return_value=dirty)]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(self.develop(1)['trials'], 1)
        self.assertEqual(self.develop(1)['trials'], 2)
        self.assertEqual(self.develop(2)['trials'], 3)
        self.assertEqual(len(registry.TRIALS.read_text().splitlines()), 3)


class MissingSharpe(Base):
    """#2110: a row without sr_per_period (a study row) is refused by name, never a KeyError or a smaller N."""

    STUDY = {'experiment': 'study-x', 'at': '2026-11-01T00:00:00+00:00', 'kind': 'kalshi_study', 'config': {'k': 1},
             'start': '2024-01-01', 'end': '2025-01-01', 'trades': 40, 't_stat': 1.2}

    def test_study_rows_are_refused_by_name_and_still_counted(self):
        self.write(self.STUDY, dict(self.STUDY, config={'k': 2}))
        with self.assertRaisesRegex(ValueError, r'study-x: 2 of 2 trial rows have no sr_per_period.*kalshi_study'):
            registry.trial_srs('study-x')
        self.assertEqual(registry.trial_count('study-x'), 2)

    def test_one_missing_row_in_a_family_refuses_the_family_not_a_smaller_n(self):
        self.write(row(), self.STUDY)
        self.assertEqual(registry.trial_srs('exp-a', family=[]), [STATS['sr_per_period']])
        with self.assertRaisesRegex(ValueError, r'exp-a: 1 of 2 trial rows .*study-x \(kalshi_study'):
            registry.trial_srs('exp-a', family=['study-x'])

    def test_a_null_value_is_returned_for_the_caller(self):
        self.write(row(sr_per_period=None))
        self.assertEqual(registry.trial_srs('exp-a'), [None])


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
