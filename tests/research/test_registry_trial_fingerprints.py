"""#1939: develop stamps each new trial row with its input fingerprints, so an identical re-run counts once.

Every write goes to a temp dir; the checkout identity is patched, never read from git.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.research import registry

COMMIT = 'a' * 40
PINNED = (COMMIT, 'pinned')


class TrialFingerprints(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)
        self.exp = registry.Experiment(
            name='synthetic', hypothesis='offline fixture', strategy='fingerprint_fixture',
            universe=['SPY'], signal_symbols=[], benchmark='BENCH',
            dev=('2020-01-03', '2020-01-08'), holdout=('2020-01-09', None),
            grid={'window': [2, 3]}, promotion=registry.DEFAULT_PROMOTION.copy())
        index = pd.date_range('2020-01-01', periods=12)
        frame = pd.DataFrame({'SPY': range(100, 112), 'BENCH': range(200, 212)}, index=index, dtype=float)
        self.prices = {field: frame.copy() for field in ('open', 'high', 'low', 'close', 'volume')}

        def strategy(prices, window):
            return prices['close'][['SPY']].rolling(window).mean().notna().astype(float)

        for patcher in [patch.object(registry, 'RESULTS', self.results),
                        patch.object(registry, 'TRIALS', self.results / 'trials.jsonl'),
                        patch.object(registry.Experiment, 'load', return_value=self.exp),
                        patch.object(registry.Experiment, 'prices', side_effect=lambda refresh=False: self.prices),
                        patch.dict(registry.STRATEGIES, fingerprint_fixture=strategy),
                        patch.dict(registry.EXECUTION, fingerprint_fixture='close'),
                        patch.object(registry.metrics, 'dsr', return_value=0.5)]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def develop(self, checkout=PINNED):
        stats = dict(sharpe=2.0, sr_per_period=0.2, t_stat=3.0, max_dd=-0.05, days=500, alpha_t=3.0, beta=0.2)
        with patch.object(registry, '_LOADED_PROVENANCE', checkout), \
             patch.object(registry, '_checkout_provenance', return_value=checkout), \
             patch.object(registry.metrics, 'summary', side_effect=lambda *a, **k: stats.copy()):
            registry.develop(self.exp.name)
        return [json.loads(line) for line in registry.TRIALS.read_text().splitlines()]

    def test_new_rows_carry_data_fingerprint_and_code_commit(self):
        rows = self.develop()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertRegex(row['data_fingerprint'], r'^sha256:[0-9a-f]{64}$')
            self.assertEqual(row['code_commit'], COMMIT)
            self.assertEqual(row['input_provenance'], 'pinned')
        expected = registry.data_fingerprint({**{f: p.loc[:'2020-01-08'] for f, p in self.prices.items()},
                                              'funding': None})
        self.assertEqual(rows[0]['data_fingerprint'], expected)

    def test_identical_rerun_counts_once_and_changed_data_counts_again(self):
        self.develop()
        self.develop()
        self.assertEqual(len(registry._trial_rows()), 4)  # append-only: both runs stay in the file
        self.assertEqual(registry.trial_count(self.exp.name), 2)
        self.prices['close'].iloc[3, 0] += 0.5  # one changed cell inside the development window
        self.develop()
        self.assertEqual(len(registry._trial_rows()), 6)
        self.assertEqual(registry.trial_count(self.exp.name), 4)

    def test_dirty_checkout_records_null_commit_with_reason_and_always_counts(self):
        for status in ('dirty', 'changed', 'unavailable'):
            with self.subTest(status=status):
                rows = self.develop(checkout=(None, status))[-2:]
                self.assertTrue(all(r['code_commit'] is None and r['input_provenance'] == status for r in rows))
        self.assertEqual(registry.trial_count(self.exp.name), 6)

    def test_existing_rows_are_never_rewritten(self):
        legacy = '{"experiment": "synthetic", "at": "old", "config": {"window": 2}, "sharpe": 1.0, "sr_per_period": 0.1}\n'
        registry.TRIALS.write_text(legacy)
        self.develop()
        self.assertTrue(registry.TRIALS.read_text().startswith(legacy))


class DataFingerprint(unittest.TestCase):
    def test_same_frames_same_hash_any_change_differs(self):
        frame = pd.DataFrame({'A': [1.0, float('nan')]}, index=pd.date_range('2020-01-01', periods=2))
        base = registry.data_fingerprint({'close': frame, 'funding': None})
        self.assertEqual(base, registry.data_fingerprint({'close': frame.copy(), 'funding': None}))
        changed = frame.copy()
        changed.iloc[1, 0] = 2.0
        self.assertNotEqual(base, registry.data_fingerprint({'close': changed, 'funding': None}))
        self.assertNotEqual(base, registry.data_fingerprint({'close': frame.rename(columns={'A': 'B'}),
                                                            'funding': None}))
        with patch.object(registry.data, 'DATA_VERSION', registry.data.DATA_VERSION + 1):
            self.assertNotEqual(base, registry.data_fingerprint({'close': frame, 'funding': None}))

    def test_missing_data_fingerprint_is_null_with_reason(self):
        with patch.object(registry, '_LOADED_PROVENANCE', PINNED), \
             patch.object(registry, '_checkout_provenance', return_value=PINNED):
            self.assertEqual(registry.trial_fingerprints(None),
                             {'data_fingerprint': None, 'code_commit': COMMIT,
                              'input_provenance': 'no data fingerprint'})


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
