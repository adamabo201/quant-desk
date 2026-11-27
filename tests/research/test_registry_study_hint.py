"""``develop`` on a study experiment names the module that runs it (#2903), never a results-file stem."""
import unittest

from lab.research import registry


class StudyRunHint(unittest.TestCase):
    def hint(self, name: str) -> str:
        with self.assertRaises(SystemExit) as caught:
            registry._backtest_only(registry.Experiment.load(name))
        return str(caught.exception)

    def test_a_dated_configuration_names_its_module_and_itself(self):
        # study = "cpcv_gate_2026-11" names the results file; the module is cpcv_gate
        self.assertIn('run python -m lab.research.studies.cpcv_gate --experiment cpcv-gate-check-2026-11', self.hint(
            'cpcv-gate-check-2026-11'))

    def test_a_study_named_after_its_module_keeps_the_plain_command(self):
        hint = self.hint('cpcv-gate-check')
        self.assertIn('run python -m lab.research.studies.cpcv_gate (see', hint)

    def test_every_committed_study_hint_names_a_module_that_exists_or_points_to_its_notes(self):
        for path in sorted(registry.EXPERIMENTS.glob('*.toml')):
            exp = registry.Experiment.load(path.stem)
            if exp.kind == 'backtest' or getattr(exp, 'refused', None):
                continue
            module = registry.study_module(exp)
            if module:
                self.assertTrue((registry.LAB.parent / (module.replace('.', '/') + '.py')).is_file(), path.stem)
            else:
                self.assertIn('its notes give the command', self.hint(path.stem))
