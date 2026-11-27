"""develop refuses a development window its data does not cover (#3548): the universe under ``registry.HISTORY`` of
the window's sessions, or a trial's returns under ``registry.DEV_RETURNS``, before any trial is written; and no
committed PASS or INCUBATE result would have been refused."""
import dataclasses
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import registry


class DevelopRefusesUncoveredWindows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)
        self.exp = registry.Experiment(
            name='synthetic', hypothesis='offline fixture', strategy='history_fixture',
            universe=['SPY'], signal_symbols=[], benchmark='BENCH',
            dev=('2020-01-10', '2020-06-30'), holdout=('2020-07-01', None),
            grid={'scale': [0.5, 1.0]}, promotion=registry.DEFAULT_PROMOTION.copy())
        index = pd.bdate_range('2020-01-01', periods=200)
        close = 100 * np.cumprod(1 + np.random.default_rng(4).normal(0.0005, 0.01, 200))
        self.frame = pd.DataFrame({'SPY': close, 'BENCH': close}, index=index)
        self.weights = lambda prices, scale: pd.DataFrame({'SPY': scale}, index=prices['close'].index)
        for patcher in [patch.object(registry, 'RESULTS', self.results),
                        patch.object(registry, 'TRIALS', self.results / 'trials.jsonl'),
                        patch.object(registry, 'list_experiments', return_value=['synthetic']),
                        patch.object(registry.Experiment, 'load', return_value=self.exp),
                        patch.object(registry.Experiment, 'prices', side_effect=lambda refresh=False: self.prices()),
                        patch.dict(registry.STRATEGIES, history_fixture=lambda p, scale: self.weights(p, scale)),
                        patch.dict(registry.EXECUTION, history_fixture='close'),
                        patch.object(registry, '_LOADED_PROVENANCE', ('a' * 40, 'pinned')),
                        patch.object(registry, '_checkout_provenance', return_value=('a' * 40, 'pinned'))]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def prices(self):
        return {field: self.frame.copy() for field in ('open', 'high', 'low', 'close', 'volume')}

    def test_a_covered_window_develops(self):
        state = registry.develop('synthetic')
        self.assertGreater(state['dev_stats']['days'], 100)

    def test_a_universe_listed_late_in_the_window_is_refused_before_any_trial(self):
        self.frame.loc[:'2020-06-01', 'SPY'] = np.nan   # listed in the window's last month: about a fifth of it
        with self.assertRaisesRegex(SystemExit, r'not developed \(#3548\): the universe has closes on 1\d% '):
            registry.develop('synthetic')
        self.assertFalse(registry.TRIALS.exists())
        self.assertEqual(registry.load_state('synthetic'), {})

    def test_a_trial_with_returns_on_too_little_of_the_window_is_refused_before_any_trial(self):
        # gold-real-rate-timing-replication-2: weight on a fund the panel never loaded left one day of returns
        self.weights = lambda prices, scale: pd.DataFrame({'SPY': 0.0, 'BIL': scale}, index=prices['close'].index)
        with self.assertRaisesRegex(SystemExit, r'not developed \(#3548\): configuration .* has returns on '):
            registry.develop('synthetic')
        self.assertFalse(registry.TRIALS.exists())

    def test_a_warm_up_inside_the_window_is_allowed(self):
        # crypto-trend-presample-replication (INCUBATE) spends about a third of its window warming up
        self.weights = lambda prices, scale: (prices['close'][['SPY']].rolling(40).mean().notna() * scale
                                              ).where(lambda w: w > 0)
        state = registry.develop('synthetic')
        self.assertGreater(state['dev_stats']['days'], 60)


class Coverage(unittest.TestCase):
    def test_coverage_counts_missing_days_as_absent(self):
        sessions = pd.bdate_range('2020-01-01', periods=10)
        present = pd.Series(True, index=sessions[:4])
        self.assertEqual(registry.coverage(present, sessions), 0.4)
        self.assertEqual(registry.coverage(present, sessions[:0]), 0.0)

    def test_sessions_are_the_days_any_series_has_a_close(self):
        index = pd.bdate_range('2020-01-01', periods=6)
        close = pd.DataFrame({'A': [1, np.nan, np.nan, 1, 1, 1], 'B': [np.nan, 1, np.nan, np.nan, 1, 1]},
                             index=index, dtype=float)
        self.assertEqual(list(registry.window_sessions(close, '2020-01-01', '2020-01-07')),
                         [index[0], index[1], index[3], index[4]])


class CommittedResults(unittest.TestCase):
    def test_no_pass_or_incubate_result_falls_under_the_returns_share(self):
        """The selected configuration's dev days against the most sessions its window can hold
        (``holdout_rows_bound`` on the dev window, an upper bound): every committed PASS and INCUBATE clears
        ``DEV_RETURNS``, so the refusal changes none of them. The universe check (``HISTORY``) was run on the local
        cache for every committed toml (the PR of #3548): none of these is under it."""
        checked = 0
        for name in registry.list_experiments():
            state = registry.load_state(name)
            if state.get('verdict') not in ('PASS', 'INCUBATE'):
                continue
            exp = registry.Experiment.load(name)
            bound = registry.holdout_rows_bound(dataclasses.replace(exp, holdout=tuple(exp.dev)))
            days = state['dev_stats']['days']
            with self.subTest(name=name, days=days, bound=bound):
                self.assertGreaterEqual(days, registry.DEV_RETURNS * bound)
            checked += 1
        self.assertGreater(checked, 0)


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
