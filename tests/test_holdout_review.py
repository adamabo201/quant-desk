"""Every path that computes a holdout result needs its research-review, and a batch never re-looks (#2184).

AGENTS.md: a holdout is looked at once, after the research-review; ``--force`` records a contaminated second look.
The guard lives in one place, ``registry.holdout_review`` (HOLDOUT_REVIEW, a ``#n`` or GitHub issue/PR URL). Before
#2184 ``registry.holdout`` never checked it, ``python -m lab holdout all`` looked at every unlooked experiment (and
re-looked every one with ``--force``), and five studies looked at their holdout in their default run.
"""
import ast
import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab import __main__ as cli
from lab.research import registry
from lab.paths import STUDIES  # #2231: one home for the studies folder (lab/research/studies since C11)

# Studies that report the holdout half on every run: every run is a look.
ALWAYS_LOOK = ('kalshi_weather', 'kalshi_longshot')


def _without_review():
    env = {k: v for k, v in os.environ.items() if k != 'HOLDOUT_REVIEW'}
    return patch.dict(os.environ, env, clear=True)


def _look_flags() -> dict[str, str]:
    """Every study whose argparse declares --holdout or --look, read from the source (no import)."""
    out = {}
    for path in sorted(STUDIES.glob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if (isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'add_argument' and node.args
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value in ('--holdout', '--look')):
                out[path.stem] = node.args[0].value
    return out


class ReviewReference(unittest.TestCase):
    def test_accepts_an_issue_number_or_a_github_url(self):
        for ref in ('#2184', 'https://github.com/o/r/pull/12', 'https://github.com/o/r/pull/12#issuecomment-9',
                    'https://github.com/o/r/issues/7'):
            with self.subTest(ref=ref), patch.dict(os.environ, {'HOLDOUT_REVIEW': ref}):
                self.assertEqual(registry.holdout_review('x'), ref)

    def test_refuses_missing_or_free_form(self):
        for ref in (None, '', 'yes', 'reviewed', '2184', 'https://example.com/pull/1', '#12 and more'):
            with self.subTest(ref=ref), _without_review():
                if ref is not None:
                    os.environ['HOLDOUT_REVIEW'] = ref
                with self.assertRaisesRegex(SystemExit, 'HOLDOUT_REVIEW'):
                    registry.holdout_review('x')


class RegistryHoldout(unittest.TestCase):
    def test_refused_without_review_before_anything_loads_even_forced(self):
        for force in (False, True):
            with self.subTest(force=force), _without_review(), \
                 patch.object(registry.Experiment, 'load', side_effect=AssertionError('loaded')) as load:
                with self.assertRaisesRegex(SystemExit, 'HOLDOUT_REVIEW'):
                    registry.holdout('any-experiment', force)
                load.assert_not_called()


class HoldoutAll(unittest.TestCase):
    def run_cli(self, *argv):
        states = {'looked': {'selected': {}, 'holdout': {'at': 'then'}}, 'fresh': {'selected': {}}}
        looked_at = []

        def fake_holdout(name, force=False, **_):
            looked_at.append((name, force))
            raise SystemExit(f'{name}: stub')

        with patch.object(registry, 'list_experiments', return_value=['looked', 'fresh']), \
             patch.object(registry, 'load_state', side_effect=lambda n: states[n]), \
             patch.object(registry, 'holdout', side_effect=fake_holdout):
            cli.main(list(argv))
        return looked_at

    def test_all_skips_every_experiment_already_looked_at(self):
        self.assertEqual(self.run_cli('holdout', 'all'), [('fresh', False)])

    def test_all_refuses_force(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli('holdout', 'all', '--force')
        self.assertEqual(ctx.exception.code, 2)

    def test_by_name_still_reaches_the_registry(self):
        self.assertEqual(self.run_cli('holdout', 'looked', '--force'), [('looked', True)])


class StudyLooks(unittest.TestCase):
    def test_every_study_look_flag_is_refused_without_review(self):
        flags = _look_flags()
        self.assertGreaterEqual(len(flags), 20)
        for study, flag in flags.items():
            with self.subTest(study=study), _without_review():
                module = importlib.import_module(f'lab.research.studies.{study}')
                with self.assertRaisesRegex(SystemExit, 'HOLDOUT_REVIEW'):
                    module.main([flag])

    def test_studies_that_always_look_are_refused_without_review(self):
        for study in ALWAYS_LOOK:
            with self.subTest(study=study), _without_review():
                module = importlib.import_module(f'lab.research.studies.{study}')
                with self.assertRaisesRegex(SystemExit, 'HOLDOUT_REVIEW'):
                    module.main([])


def _looked(*_, **__):
    raise AssertionError('the holdout was computed')


class DefaultRunsDevelopOnly(unittest.TestCase):
    """The five studies that looked in their default run now stop at the dev selection without --holdout."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.days = pd.date_range('2019-01-01', '2026-10-01', freq='D')

    def returns(self):
        return pd.Series(0.001, index=self.days).where(self.days.day % 3 != 0, -0.0005)

    def xc_stubs(self, module):
        return [patch.object(module.xc, 'guard_one_look', return_value=None),
                patch.object(module.xc, 'check_taker_table'),
                patch.object(module.xc, 'append_trials'),
                patch.object(module.xc, 'trial_srs', return_value=[0.05, 0.04]),
                patch.object(module.registry, 'provenance_start', return_value=(None, 'test'))]

    def run_dev(self, module, stubs, argv=()):
        for p in stubs:
            p.start()
            self.addCleanup(p.stop)
        with _without_review():
            module.main(list(argv))

    def test_funding_carry(self):
        from lab.research.studies import funding_carry as m
        data = {v: {'start': self.days[40]} for v in m.VENUES}
        self.run_dev(m, self.xc_stubs(m) + [
            patch.object(m, 'load', return_value=data),
            patch.object(m.xd, 'daily_close', return_value=pd.Series(1.0, index=self.days)),
            patch.object(m, 'run_config', side_effect=lambda *_: {'returns': self.returns()}),
            patch.object(m, 'describe', side_effect=_looked)])

    def test_funding_spread(self):
        from lab.research.studies import funding_spread as m
        self.run_dev(m, self.xc_stubs(m) + [
            patch.object(m, 'load', return_value={}),
            patch.object(m.xd, 'daily_close', return_value=pd.Series(1.0, index=self.days)),
            patch.object(m, 'run_config', side_effect=lambda *_: {'returns': self.returns()}),
            patch.object(m, 'describe', side_effect=_looked)])

    def test_xvenue_dislocation(self):
        from lab.research.studies import xvenue_dislocation as m
        minutes = pd.date_range(m.WINDOW[0], periods=10, freq='min')

        def market(coin, mkt):
            frame = pd.DataFrame({v: 1.0 for v in m.VENUES[mkt]}, index=minutes)
            return frame, frame
        self.run_dev(m, self.xc_stubs(m) + [
            patch.object(m, 'load_market', side_effect=market),
            patch.object(m, 'simulate_pair', return_value=[]),
            patch.object(m, 'census', return_value={}),
            patch.object(m, 'round_trip', return_value=0.001),
            patch.object(m, 'verdict', side_effect=_looked)])

    def test_kalshi_crypto_vol(self):
        from lab.research.studies import kalshi_crypto_vol as m
        obs = pd.DataFrame({'date': [f'2026-08-{d:02d}' for d in range(1, 21)], 'event': range(20)})
        self.run_dev(m, self.xc_stubs(m) + [
            patch.object(m.ka, 'settled', return_value=[]),
            patch.object(m.ka, 'CACHE', self.tmp),
            patch.object(m.xd, 'minutes', return_value=pd.DataFrame({'close': [1.0]})),
            patch.object(m.xd, 'dvol', return_value=None),
            patch.object(m, 'Tape'),
            patch.object(m, 'decisions', return_value=([], {})),
            patch.object(m, 'observations', return_value=(obs, {})),
            patch.object(m, 'add_model', side_effect=lambda df: df),
            patch.object(m, 'trades', return_value=obs),
            patch.object(m, 'rule_stats', return_value={'trades': 500, 'events': 100, 't_event': 2.0}),
            patch.object(m, 'verdict', side_effect=_looked)])

    def test_kalshi_weather_nws(self):
        from lab.research.studies import kalshi_weather_nws as m
        obs = pd.DataFrame({'half': ['discovery', 'holdout']})
        self.run_dev(m, [
            patch.object(m, 'RESULTS', self.tmp),
            patch.object(m, 'CACHE', self.tmp),
            patch.object(m.registry, 'provenance_start', return_value=(None, 'test')),
            patch.object(m, 'pfm_forecasts', return_value={}),
            patch.object(m.kw, 'load_universe', return_value=[{'series': m.SERIES[0], 'date': '2025-01-01'}]),
            patch.object(m, 'forecast_frame'),
            patch.object(m, 'fit_errors', return_value={}),
            patch.object(m, 'observations', return_value=(obs, {})),
            patch.object(m, 'append_trials'),
            patch.object(m, 'rule_stats', return_value={'trades': 500, 't_event': 2.0, 'theta': 0.05, 'sides': 'both'}),
            patch.object(m, 'verdict', side_effect=_looked)])


if __name__ == '__main__':
    unittest.main()
