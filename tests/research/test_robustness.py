"""#2700: parameter-neighbour statistics and a seeded block-bootstrap drawdown distribution, reported only.

Every write goes to a temp dir; the checkout identity is patched, never read from git.
"""
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab import __main__ as cli
from lab.research import metrics, registry, robustness

key = robustness._key


class Neighbours(unittest.TestCase):
    def test_one_axis_moves_one_step_each_way(self):
        grid = {'window': [30, 10, 20]}  # numeric axes are ordered by value, not as listed
        sharpes = {key({'window': w}): s for w, s in [(10, 0.5), (20, 1.0), (30, -0.2)]}
        mid = robustness.neighbours(grid, sharpes, {'window': 20})
        self.assertEqual(mid, {'axes': ['window'], 'n': 2, 'share_positive': 0.5, 'median_sharpe': 0.15,
                               'sharpe': 1.0})
        edge = robustness.neighbours(grid, sharpes, {'window': 10})
        self.assertEqual((edge['n'], edge['median_sharpe']), (1, 1.0))

    def test_an_isolated_spike_shows(self):
        grid = {'window': [10, 20, 30]}
        sharpes = {key({'window': w}): s for w, s in [(10, -0.4), (20, 2.0), (30, -0.6)]}
        out = robustness.neighbours(grid, sharpes, {'window': 20})
        self.assertEqual((out['share_positive'], out['median_sharpe'], out['sharpe']), (0.0, -0.5, 2.0))

    def test_several_axes_move_one_axis_at_a_time(self):
        grid = {'a': [1, 2, 3], 'b': ['x', 'y'], 'flag': [True, False]}
        configs = [{'a': a, 'b': b, 'flag': f, 'fixed': 9} for a in grid['a'] for b in grid['b'] for f in grid['flag']]
        sharpes = {key(c): c['a'] - 2 + (c['b'] == 'y') for c in configs}
        out = robustness.neighbours(grid, sharpes, {'a': 2, 'b': 'x', 'flag': True, 'fixed': 9})
        # a=1, a=3 (b x, flag True); b=y; flag=False: four neighbours, no diagonal
        self.assertEqual(out['n'], 4)
        self.assertEqual(out['axes'], ['a', 'b', 'flag'])
        self.assertEqual(out['share_positive'], 0.5)  # -1, 1, 1, 0
        self.assertEqual(out['median_sharpe'], 0.5)

    def test_one_configuration_has_no_neighbours(self):
        out = robustness.neighbours({}, {key({'w': 1}): 0.8}, {'w': 1})
        self.assertEqual(out, {'axes': [], 'n': 0, 'share_positive': None, 'median_sharpe': None, 'sharpe': 0.8})

    def test_grid_neighbours_keys_every_row_and_the_last_row_wins(self):
        rows = [{'config': {'w': 1}, 'sharpe': 9.0}, {'config': {'w': 1}, 'sharpe': 1.0},
                {'config': {'w': 2}, 'sharpe': -1.0}]
        out = robustness.grid_neighbours({'w': [1, 2]}, rows)
        self.assertEqual(out[key({'w': 2})]['median_sharpe'], 1.0)
        self.assertEqual(out[key({'w': 1})]['sharpe'], 1.0)


class Drawdowns(unittest.TestCase):
    def test_a_steady_loss_has_one_known_drawdown(self):
        r = pd.Series(-0.01, index=pd.bdate_range('2020-01-01', periods=50))
        known = 0.99 ** 49 - 1  # the peak is the first day's equity, as metrics.max_drawdown
        out = robustness.drawdown_distribution(r)
        self.assertAlmostEqual(metrics.max_drawdown(r), known, places=9)
        for k in ('historical', 'median', 'p95'):
            self.assertAlmostEqual(out[k], known, places=6)
        self.assertEqual(out['share_deeper'], 0.0)
        self.assertEqual((out['returns'], out['mean_block'], out['reps'], out['seed']),
                         (50, robustness.MEAN_BLOCK, robustness.REPS, robustness.SEED))

    def test_a_steady_gain_never_draws_down(self):
        out = robustness.drawdown_distribution(pd.Series(0.01, index=pd.bdate_range('2020-01-01', periods=40)))
        self.assertEqual((out['historical'], out['median'], out['p95']), (0.0, 0.0, 0.0))

    def test_one_crash_day_bounds_every_path(self):
        r = pd.Series(0.0, index=pd.bdate_range('2020-01-01', periods=300))
        r.iloc[150] = -0.3
        out = robustness.drawdown_distribution(r)
        self.assertAlmostEqual(out['historical'], -0.3)
        lattice = [1 - 0.7 ** k for k in range(6)]  # a path holds the crash day k times: drawdown 1 - 0.7^k
        for q in ('median', 'p95'):
            self.assertTrue(any(abs(-out[q] - v) < 1e-6 for v in lattice), (q, out[q]))
        self.assertLessEqual(out['p95'], -0.3)  # some paths hold it twice

    def test_seeded_and_deterministic(self):
        r = pd.Series(np.random.default_rng(1).normal(0.0005, 0.01, 500), index=pd.bdate_range('2020-01-01', periods=500))
        a, b = robustness.drawdown_distribution(r), robustness.drawdown_distribution(r)
        self.assertEqual(a, b)
        self.assertNotEqual(a['median'], robustness.drawdown_distribution(r, seed=1)['median'])
        self.assertLessEqual(a['p95'], a['median'])
        self.assertLess(a['median'], 0)

    def test_path_drawdowns_match_metrics(self):
        x = np.random.default_rng(2).normal(0, 0.02, (5, 120))
        got = robustness.path_drawdowns(x)
        for row, dd in zip(x, got):
            self.assertAlmostEqual(dd, metrics.max_drawdown(pd.Series(row)), places=12)

    def test_too_short_is_none(self):
        self.assertIsNone(robustness.drawdown_distribution(pd.Series([0.01])))


class HoldoutSeries(unittest.TestCase):
    def setUp(self):
        self.r = pd.Series(np.random.default_rng(3).normal(0, 0.01, 900), index=pd.bdate_range('2021-01-01', periods=900))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)

    def test_full_resolution_curve_gives_back_the_returns(self):
        short = self.r.iloc[:300]
        hold = {'equity': metrics.equity_curve(short), 'stress': {'days': 300}}
        got, source, step = robustness.holdout_returns(hold, self.results)
        self.assertEqual((source, step, len(got)), ('equity_curve', 1, 300))
        self.assertLess((got - short).abs().max(), 1e-4)  # the curve keeps 5 decimals

    def test_downsampled_curve_scales_the_block(self):
        hold = {'equity': metrics.equity_curve(self.r), 'stress': {'days': 900}}
        out = robustness.holdout_drawdown(hold, self.results)
        self.assertEqual((out['source'], out['sessions_per_return']), ('equity_curve', 2))
        self.assertEqual(out['mean_block'], robustness.MEAN_BLOCK / 2)
        self.assertGreaterEqual(out['historical'], metrics.max_drawdown(self.r) - 1e-9)  # never deeper than daily

    def test_a_long_downsampled_holdout_keeps_the_block_at_one_session(self):
        # #2715: past ~8,400 sessions a stored curve spans more than MEAN_BLOCK sessions per point, so the scaled
        # block fell below 1 and the bootstrap raised, breaking the whole leaderboard rebuild
        hold = {'equity': metrics.equity_curve(self.r.iloc[:400]), 'stress': {'days': 10_000}}
        out = robustness.holdout_drawdown(hold, self.results)
        self.assertEqual((out['source'], out['sessions_per_return'], out['mean_block']), ('equity_curve', 25, 1.0))
        self.assertTrue(math.isfinite(out['p95']))

    def test_baseline_artifact_wins(self):
        rows = [[str(d.date()), float(v)] for d, v in self.r.items()]
        with patch.object(robustness.baselines, 'read', return_value={'status': 'available',
                                                                         'payload': {'rows': rows}}):
            out = robustness.holdout_drawdown({'baseline': {'status': 'available'}, 'equity': [[0, 1]] * 3,
                                               'stress': {'days': 900}}, self.results)
        self.assertEqual((out['source'], out['returns']), ('baseline', 900))
        self.assertAlmostEqual(out['historical'], metrics.max_drawdown(self.r), places=6)

    def test_nothing_stored(self):
        self.assertEqual(robustness.holdout_drawdown({}, self.results), {'source': None, 'reason': 'no holdout'})


class GridEdge(unittest.TestCase):
    def test_min_and_max_are_flagged_and_a_label_axis_never(self):
        grid = {'window': [10, 20, 30], 'scale': [0.5, 1.0, 2.0], 'kind': ['a', 'b', 'c'], 'one': [7]}
        self.assertEqual(robustness.grid_edge(grid, {'window': 10, 'scale': 1.0, 'kind': 'a', 'one': 7}), ['window'])
        self.assertEqual(robustness.grid_edge(grid, {'window': 20, 'scale': 2.0, 'kind': 'c', 'one': 7}), ['scale'])
        self.assertEqual(robustness.grid_edge(grid, {'window': 20, 'scale': 1.0, 'kind': 'c', 'one': 7}), [])

    def test_bools_and_list_values_are_labels(self):
        grid = {'flag': [True, False], 'symbols': [['SPY'], ['QQQ']]}
        self.assertEqual(robustness.grid_edge(grid, {'flag': True, 'symbols': ['SPY']}), [])


class RandomEntry(unittest.TestCase):
    """The random-entry null: timing that knows tomorrow beats it; timing that knows nothing does not."""

    def setUp(self):
        index = pd.bdate_range('2020-01-01', periods=600)
        rng = np.random.default_rng(11)
        self.r = pd.DataFrame({'A': rng.normal(0.0004, 0.01, 600), 'B': rng.normal(0.0002, 0.012, 600)},
                              index=index)

    def sharpe_of(self, target):
        net = (target * self.r).sum(axis=1) - 0.0003 * target.diff().abs().sum(axis=1).fillna(0)
        return metrics.sharpe(net.loc['2020-02-01':])

    def test_a_planted_edge_scores_above_the_95th_percentile(self):
        foresight = (self.r > 0).astype(float)  # long only on the days that go up
        out = robustness.random_entry(foresight, self.sharpe_of, '2020-02-01', None, reps=100)
        self.assertGreater(out['percentile'], 0.95)
        self.assertGreater(out['sharpe'], out['null_p95'])

    def test_timing_with_no_information_scores_near_the_median(self):
        spells = pd.DataFrame(np.repeat(np.random.default_rng(5).integers(0, 2, (30, 2)), 20, axis=0)[:600],
                              index=self.r.index, columns=['A', 'B']).astype(float)
        out = robustness.random_entry(spells, self.sharpe_of, '2020-02-01', None, reps=100)
        self.assertTrue(0.05 < out['percentile'] < 0.95, out)

    def test_seeded_and_exposure_kept(self):
        spells = (self.r.rolling(5).mean() > 0).astype(float)
        seen = []

        def record(target):
            seen.append(target)
            return self.sharpe_of(target)
        first = robustness.random_entry(spells, record, '2020-02-01', None, reps=20)
        self.assertEqual(first, robustness.random_entry(spells, self.sharpe_of, '2020-02-01', None, reps=20))
        inside = spells.loc['2020-02-01':]
        for moved in seen[1:]:
            pd.testing.assert_frame_equal(moved.loc[:'2020-01-31'], spells.loc[:'2020-01-31'])
            self.assertEqual(moved.loc['2020-02-01':].sum().tolist(), inside.sum().tolist())

    def test_a_constant_book_rotates_onto_itself(self):
        out = robustness.random_entry(pd.DataFrame(1.0, index=self.r.index, columns=['A']),
                                      lambda t: self.sharpe_of(t.reindex(columns=['A', 'B']).fillna(0)),
                                      '2020-02-01', None, reps=10)
        self.assertEqual(out['percentile'], 0.5)

    def test_too_short_a_window_is_none(self):
        self.assertIsNone(robustness.random_entry(self.r, self.sharpe_of, '2030-01-01', None))


class DevelopAndBoard(unittest.TestCase):
    """develop writes the neighbours on every trial row and the state; the board shows both diagnostics; the
    verdict and the promotion bars are untouched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)
        self.bars = dict(registry.DEFAULT_PROMOTION)
        self.exp = registry.Experiment(
            name='synthetic', hypothesis='offline fixture', strategy='robustness_fixture',
            universe=['SPY'], signal_symbols=[], benchmark='BENCH',
            dev=('2020-01-10', '2020-06-30'), holdout=('2020-07-01', None),
            grid={'window': [2, 3, 5], 'scale': [0.5, 1.0]}, promotion=registry.DEFAULT_PROMOTION.copy())
        index = pd.bdate_range('2020-01-01', periods=200)
        close = 100 * np.cumprod(1 + np.random.default_rng(4).normal(0.0005, 0.01, 200))
        frame = pd.DataFrame({'SPY': close, 'BENCH': close}, index=index)
        self.prices = {field: frame.copy() for field in ('open', 'high', 'low', 'close', 'volume')}

        def strategy(prices, window, scale):
            return prices['close'][['SPY']].rolling(window).mean().notna().astype(float) * scale

        for patcher in [patch.object(registry, 'RESULTS', self.results),
                        patch.object(registry, 'TRIALS', self.results / 'trials.jsonl'),
                        patch.object(registry, 'list_experiments', return_value=['synthetic']),
                        patch.object(registry.Experiment, 'load', return_value=self.exp),
                        patch.object(registry.Experiment, 'prices', side_effect=lambda refresh=False: self.prices),
                        patch.dict(registry.STRATEGIES, robustness_fixture=strategy),
                        patch.dict(registry.EXECUTION, robustness_fixture='close'),
                        patch.object(registry, '_LOADED_PROVENANCE', ('a' * 40, 'pinned')),
                        patch.object(registry, '_checkout_provenance', return_value=('a' * 40, 'pinned'))]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_develop_reports_neighbours_and_dev_drawdown(self):
        state = registry.develop('synthetic')
        rows = [json.loads(line) for line in registry.TRIALS.read_text().splitlines()]
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertIn(row['neighbours']['n'], (2, 3))  # corners 2, the middle window 3
        self.assertEqual(state['dev_neighbours'], next(r['neighbours'] for r in rows
                                                       if r['config'] == state['selected']))
        self.assertNotIn('neighbours', state['dev_stats'])
        dd = state['dev_drawdown']
        self.assertAlmostEqual(dd['historical'], state['dev_stats']['max_dd'], places=5)
        self.assertLessEqual(dd['p95'], dd['median'])
        line = cli.robustness_line(state)
        self.assertIn(f"neighbours={state['dev_neighbours']['n']}", line)
        self.assertIn(f"block {robustness.MEAN_BLOCK}", line)
        self.assertEqual(registry.DEFAULT_PROMOTION, self.bars)
        # #3092: the random-entry null of the selected configuration and the grid axes it sits on the edge of
        null = state['dev_random_entry']
        self.assertEqual((null['reps'], null['seed']), (robustness.NULL_REPS, robustness.NULL_SEED))
        self.assertAlmostEqual(null['sharpe'], state['dev_stats']['sharpe'], places=3)
        self.assertEqual(state['dev_grid_edge'], robustness.grid_edge(self.exp.grid, state['selected']))
        self.assertIn('random entry pct=', line)

    def test_board_backfills_neighbours_from_trials_and_keeps_the_verdict(self):
        registry.develop('synthetic')
        state = registry.load_state('synthetic')
        expected = state.pop('dev_neighbours')
        state.pop('dev_drawdown')
        state.pop('dev_grid_edge')  # an experiment developed before #3092: the board derives it
        r = self.prices['close']['SPY'].pct_change().dropna().loc['2020-07-01':]
        state.update({'verdict': 'INCUBATE', 'reasons': ['fixture'],
                      'holdout': {'looks': 1, 'stress': {'days': len(r), 'max_dd': metrics.max_drawdown(r)},
                                  'equity': metrics.equity_curve(r)}})
        registry._save_state('synthetic', state)
        row = registry.leaderboard(write=False)['experiments'][0]
        self.assertEqual(row['verdict'], 'INCUBATE')
        self.assertEqual(row['dev_neighbours'], expected)
        held = row['drawdown_bootstrap']['holdout']
        self.assertEqual(held['source'], 'equity_curve')
        self.assertAlmostEqual(held['historical'], row['holdout_max_dd'], places=4)
        self.assertIsNone(row['drawdown_bootstrap']['dev'])
        self.assertTrue(math.isfinite(held['p95']))
        self.assertEqual(row['dev_grid_edge'], robustness.grid_edge(self.exp.grid, state['selected']))

    def test_a_diagnostic_that_raises_is_recorded_on_its_row_not_the_board(self):
        registry.develop('synthetic')
        state = registry.load_state('synthetic')
        state.pop('dev_neighbours')  # so the board backfills them from the trial rows
        state.update({'verdict': 'INCUBATE', 'reasons': ['fixture'],
                      'holdout': {'looks': 1, 'stress': {'days': 10, 'max_dd': -0.1}, 'equity': []}})
        registry._save_state('synthetic', state)
        with patch.object(registry.robustness, 'holdout_drawdown', side_effect=ValueError('bad block')),                 patch.object(registry.robustness, 'grid_neighbours', side_effect=KeyError('window')):
            row = registry.leaderboard(write=False)['experiments'][0]
        self.assertEqual((row['verdict'], row['reasons']), ('INCUBATE', ['fixture']))
        self.assertEqual(row['drawdown_bootstrap']['holdout'], {'source': None, 'reason': 'ValueError: bad block'})
        self.assertIsNone(row['dev_neighbours'])


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
