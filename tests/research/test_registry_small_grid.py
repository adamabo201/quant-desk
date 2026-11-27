"""ADR 0042 item C (#3588) and #3598: a backtest toml registered on or after ``registry.ADR_0042_FROM`` whose own grid
has fewer than ``registry.SMALL_GRID`` configurations takes its idea family's N and variance, or is refused; and every
backtest or discovery toml outside the spent-window baseline carries a valid ``registered``, holdout or not, so ADR
0042 keys on it. No committed toml changes.

The synthetic cases write only to temp dirs (``TempLab``); ``Golden`` reads the repo's own tomls and writes nothing.
"""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from lab.research import metrics, registry, spent_windows
from tests.research.test_registry_dsr_over_tbills import long_biased, tbill
from tests.research.test_registry_tightening import TempLab, experiment, trial

SPREAD = (0.01, 0.03, 0.05, 0.02, 0.04)  # five per-period Sharpes: variance 2.5e-4
NEW = '2026-11-24'  # registry.ADR_0042_FROM


def small_grid_problems(exp):
    return [p for p in registry.gate_problems(exp) if 'ADR 0042 C' in p]


class Deflation(TempLab):
    """The fixture's family members carry no ``registered``: the spent-window rule and #3598 are off here, as
    tests/spent_rule.py does for a module (``Registration`` below tests #3598 with them on)."""

    OVER = dict(sr_basis=registry.OVER_TBILLS)

    def setUp(self):
        super().setUp()
        patcher = patch.object(registry, 'SPENT_WINDOW_RULE_FROM', None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def over(self, name, sr):
        return trial(name, sr, sr_per_period_over_tbills=sr, **self.OVER)

    @staticmethod
    def hurdle(d):
        return metrics.expected_max_sr(d['srs'], **d['args'])


class SmallGrid(Deflation):
    def test_a_new_one_trial_toml_without_a_family_or_deflation_is_refused(self):
        exp = experiment('new', strategy='lone', registered=NEW)
        self.assertEqual(len(exp.configs()), 1)
        self.assertTrue(registry.small_grid(exp))
        problems = small_grid_problems(exp)
        self.assertEqual(len(problems), 1)
        self.assertIn('the grid has 1 configuration(s), under 5', problems[0])

    def test_old_tomls_full_grids_and_studies_are_untouched(self):
        for exp in (experiment('old', strategy='lone'),  # no registered: the spent-window baseline
                    experiment('old', strategy='lone', registered='2026-11-23'),
                    experiment('full', strategy='lone', registered=NEW, grid={'window': [1, 2, 3, 4, 5]}),
                    experiment('study', strategy='lone', registered=NEW, kind='kalshi_study')):
            with self.subTest(exp.name):
                self.assertFalse(registry.small_grid(exp))
                self.assertEqual(small_grid_problems(exp), [])
        with patch.object(registry, 'ADR_0042_FROM', None):
            self.assertEqual(small_grid_problems(experiment('new', strategy='lone', registered=NEW)), [])

    def test_each_family_route_admits_it_and_a_thin_one_does_not(self):
        self.toml('fam', strategy='other')
        self.toml('sib')  # the fixture's strategy: the default strategy family
        new = dict(registered=NEW, live=False)
        self.rows(*(trial('fam', sr) for sr in SPREAD[:4]))
        self.assertTrue(small_grid_problems(experiment('new', trial_family=['fam'], **new)))  # 4 trials
        self.assertTrue(small_grid_problems(experiment('new', **new)))  # 'sib' has no trials yet
        self.rows(*(trial('fam', sr) for sr in SPREAD), *(trial('sib', sr) for sr in SPREAD))
        self.assertEqual(small_grid_problems(experiment('new', trial_family=['fam'], **new)), [])
        self.assertEqual(small_grid_problems(experiment('new', **new)), [])  # strategy family, 5 trials
        lone = dict(strategy='lone', **new)
        # five besides its own: the same count as the family routes (n_trials includes its own configuration)
        self.assertEqual(small_grid_problems(experiment('new', deflation={'n_trials': 6, 'var_floor': 1e-4}, **lone)),
                         [])
        for deflation in ({'n_trials': 40}, {'n_trials': 40, 'var_floor': 0.0}, {'n_trials': 5, 'var_floor': 1e-4},
                          {'var_floor': 1e-4}):
            with self.subTest(deflation):
                self.assertTrue(small_grid_problems(experiment('new', deflation=deflation, **lone)))

    def test_a_toml_the_rule_cannot_evaluate_is_refused_not_raised(self):
        exp = experiment('new', strategy='lone', registered=NEW, grid={'window': 3})  # not a list
        self.assertIn('could not be evaluated', ' '.join(small_grid_problems(exp)))

    def test_a_frozen_replication_is_deflated_at_least_as_its_parent_was(self):
        """One own trial at the parent's mean Sharpe: with the parent's rows alone giving its variance the replication
        would be deflated less than its parent; the members' variance floor (``member_variance``) prevents it."""
        self.toml('parent')
        mean = float(np.mean(SPREAD))
        over = dict(sr_basis=registry.OVER_TBILLS)
        self.rows(*(trial('parent', sr, sr_per_period_over_tbills=sr, **over) for sr in SPREAD),
                  trial('rep', mean, sr_per_period_over_tbills=mean, **over))
        rep = experiment('rep', trial_family=['parent'], registered=NEW, live=False)
        d = registry.dev_deflation(rep, {})
        self.assertEqual(d['args'], {'var_floor': float(np.var(SPREAD, ddof=1)), 'n_trials': 6})  # the parent's 5 + 1
        self.assertLess(float(np.var([*SPREAD, mean], ddof=1)), d['args']['var_floor'])
        self.assertGreaterEqual(metrics.expected_max_sr(d['srs'], **d['args']), metrics.expected_max_sr(list(SPREAD)))
        # a toml registered before ADR 0042 keeps the floor it had: none from one own trial
        self.assertEqual(registry.deflation_args(experiment('rep', trial_family=['parent'], live=False), [mean]), {})


class ThinGridFloors(Deflation):
    """The research review of #3609: what a thin grid's DSR is floored at (``thin_grid_floors``)."""

    def test_a_replication_of_a_parent_deflated_by_its_own_family_is_deflated_at_least_as_much(self):
        """The review's probe: the parent's two trials and its family's five; the replication, one trial at their
        mean, names both. Each member's own variance is small; the variance across the parent's family is not."""
        self.toml('fam', strategy='other')
        self.toml('parent', 'trial_family = ["fam"]\n', live=False, strategy='other2')
        parent_srs, fam_srs = [0.010, 0.011], [0.080, 0.081, 0.082, 0.083, 0.084]
        mean = float(np.mean(parent_srs + fam_srs))
        self.rows(*(self.over('fam', sr) for sr in fam_srs), *(self.over('parent', sr) for sr in parent_srs),
                  self.over('rep', mean))
        parent = experiment('parent', trial_family=['fam'], registered=NEW, live=False,
                            grid={'window': [1, 2]}, strategy='other2')
        rep = experiment('rep', trial_family=['parent', 'fam'], registered=NEW, live=False, strategy='lone')
        self.assertEqual(small_grid_problems(rep), [])
        theirs, ours = registry.dev_deflation(parent, {}), registry.dev_deflation(rep, {})
        self.assertEqual(ours['trials'], 8)
        self.assertGreaterEqual(self.hurdle(ours), self.hurdle(theirs))
        self.assertEqual(ours['args']['var_floor'], float(np.var(parent_srs + fam_srs, ddof=1)))

    def test_a_members_declared_deflation_passes_on(self):
        self.toml('parent', '[deflation]\nn_trials = 50\nvar_floor = 0.01\n', strategy='other')
        self.rows(*(self.over('parent', sr) for sr in SPREAD), self.over('rep', 0.03))
        rep = experiment('rep', trial_family=['parent'], registered=NEW, live=False, strategy='lone')
        self.assertEqual(registry.dev_deflation(rep, {})['args'], {'var_floor': 0.01, 'n_trials': 51})


class ParentOnly(Deflation):
    """The risk verdict on #3609: a frozen replication naming only its parent is deflated at least as the parent
    was, whatever the parent was deflated by; a family that cannot be resolved refuses it."""

    SIBLINGS = [0.01 + 0.004 * i for i in range(20)]

    def replicate(self, parent, *parent_rows):
        mean = float(np.mean([r['sr_per_period_over_tbills'] for r in parent_rows]))
        self.rows(*parent_rows, self.over('rep', mean))
        rep = experiment('rep', trial_family=['parent'], registered=NEW, live=False, strategy='lone')
        self.assertEqual(small_grid_problems(rep), [])
        return registry.dev_deflation(parent, {}), registry.dev_deflation(rep, {})

    def test_a_parent_deflated_by_a_declared_family(self):
        self.toml('fam', strategy='other')
        self.toml('parent', 'trial_family = ["fam"]\n', live=False, strategy='other2')
        parent = experiment('parent', trial_family=['fam'], live=False, strategy='other2',
                            grid={'k': [1, 2, 3, 4, 5]})
        theirs, ours = self.replicate(parent, *(self.over('fam', sr) for sr in self.SIBLINGS),
                                      *(self.over('parent', sr) for sr in (0.040, 0.041, 0.042, 0.043, 0.044)))
        self.assertEqual(theirs['trials'], 25)
        self.assertEqual(ours['trials'], 26)
        self.assertGreaterEqual(self.hurdle(ours), self.hurdle(theirs))

    def test_a_parent_deflated_by_its_default_strategy_family(self):
        for i in range(20):
            self.toml(f'sib{i}', strategy='shared')
        self.toml('parent', strategy='shared')
        parent = experiment('parent', strategy='shared', grid={'k': [1, 2, 3, 4, 5]})
        theirs, ours = self.replicate(parent, *(self.over(f'sib{i}', sr) for i, sr in enumerate(self.SIBLINGS)),
                                      *(self.over('parent', sr) for sr in (0.040, 0.041, 0.042, 0.043, 0.044)))
        self.assertEqual(theirs['trials'], 25)
        self.assertGreaterEqual(ours['trials'], 26)
        self.assertGreaterEqual(self.hurdle(ours), self.hurdle(theirs))

    def test_a_cycle_refuses_it(self):
        self.toml('a', 'trial_family = ["b"]\nregistered = "2026-11-24"\n', live=False, strategy='x')
        self.toml('b', 'trial_family = ["a"]\nregistered = "2026-11-24"\n', live=False, strategy='y')
        self.toml('back', 'trial_family = ["rep"]\nregistered = "2026-11-24"\n', live=False, strategy='z')
        self.toml('rep', 'trial_family = ["back"]\nregistered = "2026-11-24"\n', live=False, strategy='lone')
        self.rows(*(self.over('a', sr) for sr in SPREAD), *(self.over('b', sr) for sr in SPREAD),
                  *(self.over('back', sr) for sr in SPREAD))
        for family in (['a'], ['back']):
            with self.subTest(family):
                rep = experiment('rep', trial_family=family, registered=NEW, live=False, strategy='lone')
                self.assertIn('cycle', ' '.join(small_grid_problems(rep)))
                with self.assertRaisesRegex(ValueError, 'cycle'):
                    registry.dev_deflation(rep, {})
        self.assertEqual(registry._RESOLVING.get(), frozenset())

    def test_a_resolve_in_another_thread_is_not_a_cycle(self):
        """The risk review of #3609: the trader, scheduler jobs and HTTP threads load tomls at once. While one thread
        is mid-resolve on the parent, another loads the same valid replication clean."""
        self.toml('parent', strategy='other')
        self.toml('rep', 'trial_family = ["parent"]\nregistered = "2026-11-24"\n', live=False, strategy='lone')
        self.rows(*(self.over('parent', sr) for sr in SPREAD))
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)  # never leave the other thread blocked, even when an assertion fails
        load_state, held = registry.load_state, {}

        def blocking(name):
            if name == 'parent' and threading.current_thread().name == 'held':
                inside.set()
                go.wait(10)
            return load_state(name)

        with patch.object(registry, 'load_state', side_effect=blocking):
            thread = threading.Thread(target=lambda: held.update(rep=registry.Experiment.load('rep')), name='held')
            thread.start()
            self.assertTrue(inside.wait(10))  # the other thread is now resolving 'parent'
            self.assertFalse(hasattr(registry.Experiment.load('rep'), 'refused'))
            go.set()
            thread.join(10)
        self.assertFalse(hasattr(held['rep'], 'refused'))
        self.assertEqual(registry._RESOLVING.get(), frozenset())

    def test_a_member_that_cannot_be_loaded_or_is_refused_refuses_it(self):
        self.toml('broken', 'trial_family = "not a list"\n', strategy='x')
        self.toml('loose', '[promotion]\nmin_dsr = 0.5\n', strategy='y')
        self.rows(*(self.over('broken', sr) for sr in SPREAD), *(self.over('loose', sr) for sr in SPREAD))
        for member in ('broken', 'loose'):
            with self.subTest(member):
                rep = experiment('rep', trial_family=[member], registered=NEW, live=False, strategy='lone')
                self.assertIn('could not be evaluated', ' '.join(small_grid_problems(rep)))
                with self.assertRaises(ValueError):
                    registry.dev_deflation(rep, {})
        gone = experiment('rep', strategy='lone', registered=NEW, deflation={'n_trials': 6, 'var_floor': 1e-4})
        with patch.object(registry, 'strategy_family', return_value=['missing']):
            self.assertIn('could not be evaluated', ' '.join(small_grid_problems(gone)))

    def test_a_tiny_copied_floor_takes_the_no_skill_variance(self):
        self.rows(self.over('new', 0.03))
        exp = experiment('new', strategy='lone', registered=NEW, deflation={'n_trials': 6, 'var_floor': 1e-12})
        self.assertEqual(small_grid_problems(exp), [])  # admitted by the gate
        self.assertEqual(registry.dev_deflation(exp, {}, n_obs=250)['args'], {'var_floor': 1 / 250, 'n_trials': 6})

    def test_a_grid_padded_with_a_parameter_that_changes_nothing_takes_the_no_skill_variance(self):
        grid = {'noop': [1, 2, 3, 4, 5]}
        self.rows(*(self.over('pad', 0.03) for _ in range(5)))
        pad = experiment('pad', strategy='lone', registered=NEW, grid=grid)
        self.assertEqual(registry.gate_problems(pad), [])  # five configurations: the gate admits it
        self.assertTrue(registry.thin_grid(pad, [0.03] * 5))
        d = registry.dev_deflation(pad, {}, n_obs=250)
        self.assertEqual(d['args'], {'var_floor': 1 / 250})
        self.assertGreater(self.hurdle(d), 0)
        # a real grid of five distinct Sharpes keeps its own variance, unfloored, and an old toml is untouched
        self.assertFalse(registry.thin_grid(pad, list(SPREAD)))
        self.assertFalse(registry.thin_grid(experiment('pad', strategy='lone', grid=grid), [0.03] * 5))

    def test_a_later_member_trial_does_not_move_the_reproduced_dsr(self):
        self.toml('parent', strategy='other')
        rows = [*(self.over('parent', sr) for sr in SPREAD), self.over('rep', 0.03)]
        self.rows(*rows)
        rep = experiment('rep', trial_family=['parent'], registered=NEW, live=False, strategy='lone')
        state = {'deflation': {'trial_family': ['parent']}, 'dev_dsr_basis': registry.OVER_TBILLS,
                 'dev_dsr_se': {'n': 100_000}}  # a no-skill floor (1e-5) below the family's
        before = registry.dev_deflation(rep, state, recorded=True)
        self.rows(*rows, self.over('parent', 0.9), self.over('parent', -0.9))  # written after its develop
        after = registry.dev_deflation(rep, state, recorded=True)
        self.assertEqual((after['args'], after['srs']), (before['args'], before['srs']))
        self.assertEqual(before['args']['var_floor'], float(np.var(SPREAD, ddof=1)))


class SmallGridDevelop(Deflation):
    """With a family, the develop DSR of a one-trial new toml is below its plain probabilistic Sharpe."""

    def setUp(self):
        super().setUp()
        self.net = long_biased(mean=0.0012, sd=0.004)
        self.prices = {f: self.net.to_frame('SPY') for f in ('open', 'high', 'low', 'close', 'volume')}

    def develop(self, exp):
        load = registry.Experiment.load  # family members load from the temp lab; only the developed toml is ``exp``
        with patch.object(registry.Experiment, 'load', side_effect=lambda n: exp if n == exp.name else load(n)), \
             patch.object(registry.Experiment, 'prices', return_value=self.prices), \
             patch.object(registry, '_tbill', side_effect=OSError('no T-bill cache')), \
             patch.dict(registry.EXECUTION, guard_fixture='close'), \
             patch.object(registry, 'simulate', return_value=SimpleNamespace(net=self.net, daily=None)):
            return registry.develop(exp.name, rf=tbill())

    def test_its_dsr_differs_from_its_plain_psr(self):
        self.toml('fam', strategy='other')
        self.rows(*(trial('fam', sr) for sr in SPREAD))
        x = metrics.excess_returns(self.net, tbill()).dropna()
        plain = round(metrics.psr(x, hac=True), 4)
        for name, kw, trials in (('fam-new', {'trial_family': ['fam'], 'live': False}, 6),
                                 ('copied', {'strategy': 'lone', 'deflation': {'n_trials': 6, 'var_floor': 2.5e-4}}, 6)):
            with self.subTest(name):
                exp = experiment(name, registered=NEW, **kw)
                self.assertEqual(small_grid_problems(exp), [])
                state = self.develop(exp)
                self.assertEqual(state['trials'], trials)
                self.assertLess(state['dev_dsr'], plain)

    def test_a_padded_grid_records_the_floor_it_was_deflated_by(self):
        """The risk verdict's note: a thin grid with no family and no [deflation] says in its results file that its
        variance was floored, and the recorded deflation reproduces its DSR."""
        exp = experiment('pad', strategy='lone', registered=NEW, grid={'noop': [1, 2, 3, 4, 5]})
        state = self.develop(exp)
        n = state['dev_dsr_se']['n']
        self.assertEqual(state['deflation'], {'trial_family': [], 'experiment_trials': 5, 'family_trials': 5,
                                              'n_trials': 5, 'var_floor': 1 / n})
        then = registry.dev_deflation(exp, state, recorded=True)
        x = metrics.excess_returns(self.net, tbill()).dropna()
        self.assertEqual(round(metrics.dsr(x, then['srs'], **then['args'], hac=then['hac']), 4), state['dev_dsr'])


class Registration(TempLab):
    """#3598: ``registered`` is required outside the spent-window baseline even with no holdout."""

    def setUp(self):
        super().setUp()
        baseline = self.results / 'baseline.txt'
        baseline.write_text('# header\nkept\tnone..open\n', encoding='utf-8')
        patcher = patch.object(spent_windows, 'BASELINE', baseline)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def problems(exp):
        return [p for p in registry.gate_problems(exp) if '#3598' in p]

    def test_a_new_backtest_or_discovery_toml_with_no_holdout_and_no_registered_is_refused(self):
        grid = {'window': [1, 2, 3, 4, 5]}
        for kind in ('backtest', 'discovery'):
            for registered in ('', 'not a date', '2026-11-23', '2999-01-01'):
                with self.subTest(kind=kind, registered=registered):
                    exp = experiment('new', kind=kind, holdout=('none', None), registered=registered, live=False,
                                     grid=grid)
                    self.assertEqual(spent_windows.check(exp), [])  # the spent-window check skips no holdout
                    self.assertEqual(len(self.problems(exp)), 1)
            ok = experiment('new', kind=kind, holdout=('none', None), registered=NEW, live=False, grid=grid)
            self.assertEqual(registry.gate_problems(ok), [])
            self.assertTrue(registry.adr_0042_applies(ok))

    def test_the_baseline_studies_and_the_rule_switched_off_are_untouched(self):
        self.assertEqual(self.problems(experiment('kept', holdout=('none', None))), [])
        self.assertTrue(self.problems(experiment('kept', holdout=('2020-07-01', None))))  # its holdout changed
        self.assertEqual(self.problems(experiment('new', kind='kalshi_study', holdout=('none', None))), [])
        with patch.object(registry, 'SPENT_WINDOW_RULE_FROM', None):
            self.assertEqual(self.problems(experiment('new', holdout=('none', None))), [])


class Golden(unittest.TestCase):
    """No committed toml meets either new rule, so each loads and scores as before (the verdicts and DSRs are
    test_registry_tightening.Golden's and test_spent_windows.Golden's)."""

    def test_no_committed_toml_meets_either_new_rule(self):
        names = registry.list_experiments()
        self.assertGreaterEqual(len(names), 177)
        for name in names:
            exp = registry.Experiment.load(name)
            with self.subTest(name):
                self.assertEqual(registry.registration_problems(exp), [])
                self.assertFalse(registry.small_grid(exp))
                self.assertEqual(registry.small_grid_problems(exp), [])


if __name__ == '__main__':
    unittest.main()
