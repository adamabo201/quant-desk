"""cpcv_gate re-scores every pinned target, one that has failed since included (#2060)."""
import json
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from lab.research.studies import cpcv_gate

VERDICTS = {'a-pass': 'PASS', 'b-fail': 'FAIL', 'c-incubate': 'INCUBATE'}


def _row(name: str, verdicts: dict) -> dict:
    return {'experiment': name, 'gate_verdict': verdicts[name], 'gate_trials': 3, 'grid_configs': 2,
            'gate_dev_dsr': 0.95, 'pbo': 0.2, 'logit_median': 1.0, 'paths_positive': 9, 'path_sharpe_median': 0.8,
            'path_sharpe_min': 0.1, 'cpcv_agrees': True, 'gate_dev_sharpe_recorded': 0.8,
            'gate_dev_sharpe_recomputed': 0.8, 'selected_counts': {'{}': 45}, 'configs': 2}


def _run(verdicts: dict, out: Path, argv=(), results='cpcv_gate'):
    """main() on stubbed targets; returns the append_trials mock."""
    with ExitStack() as st:
        st.enter_context(patch.dict(sys.modules, {'skfolio': types.SimpleNamespace(__version__='stub')}))
        st.enter_context(patch.object(cpcv_gate, 'spec', lambda e: {
            'experiment': e, 'results': results, 'targets_rule': 'pinned', 'targets': list(verdicts),
            'n_folds': 10, 'n_test_folds': 2, 'purged_size': 5, 'embargo_size': 21}))
        st.enter_context(patch.object(cpcv_gate.registry, 'load_state',
                                      lambda n: {} if verdicts[n] is None else {'verdict': verdicts[n]}))
        st.enter_context(patch.object(cpcv_gate.registry, 'provenance_start', lambda: (None, 'test')))
        st.enter_context(patch.object(cpcv_gate, 'rescore', lambda n, cfg, loaded: _row(n, verdicts)))
        trials = st.enter_context(patch.object(cpcv_gate, 'append_trials'))
        st.enter_context(patch.object(cpcv_gate, 'RESULTS', out))
        cpcv_gate.main(list(argv))
    return trials


class PinnedTargets(unittest.TestCase):
    def test_a_target_that_failed_since_is_still_rescored(self):
        """The 2026-11-09 PC run stopped with exit 1 at etf-tsmom-ls (FAIL) and committed nothing."""
        with tempfile.TemporaryDirectory() as d:
            trials = _run(VERDICTS, Path(d))
            res = json.loads((Path(d) / 'cpcv_gate.json').read_text())
            md = (Path(d) / 'cpcv_gate.md').read_text()
        self.assertEqual([r['experiment'] for r in trials.call_args.args[0]], list(VERDICTS))
        self.assertEqual([(r['experiment'], r['gate_verdict']) for r in res['targets']], list(VERDICTS.items()))
        self.assertIn('| b-fail | FAIL |', md)

    def test_a_target_with_no_results_file_stops(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(SystemExit):
            _run({**VERDICTS, 'd-missing': None}, Path(d))


class DatedConfiguration(unittest.TestCase):
    """A later dated toml re-scores its own pinned targets into its own results file (#2886)."""

    def test_the_2026_11_toml_pins_three_targets_with_the_original_settings(self):
        old, new = cpcv_gate.spec(), cpcv_gate.spec('cpcv-gate-check-2026-11')
        self.assertEqual(new['targets'], ['credit-spread-equity-filter', 'crypto-trend-presample-replication',
                                          'etf-sma-trend-presample-replication'])
        self.assertFalse(set(new['targets']) & set(old['targets']))
        cv = ('n_folds', 'n_test_folds', 'purged_size', 'embargo_size')
        self.assertEqual({k: new[k] for k in cv}, {k: old[k] for k in cv})
        self.assertEqual((old['results'], new['results']), ('cpcv_gate', 'cpcv_gate_2026-11'))

    def test_it_writes_its_own_file_and_trials_and_leaves_cpcv_gate_json_alone(self):
        with tempfile.TemporaryDirectory() as d:
            trials = _run(VERDICTS, Path(d), ['--experiment', 'cpcv-gate-check-2026-11'], 'cpcv_gate_2026-11')
            res = json.loads((Path(d) / 'cpcv_gate_2026-11.json').read_text())
            self.assertFalse((Path(d) / 'cpcv_gate.json').exists())
            self.assertTrue((Path(d) / 'cpcv_gate_2026-11.md').exists())
        self.assertEqual(res['experiment'], 'cpcv-gate-check-2026-11')
        self.assertEqual(trials.call_args.args[1]['experiment'], 'cpcv-gate-check-2026-11')

    def test_the_board_row_reads_the_dated_file_not_cpcv_gate_json(self):
        """registry.study_row reads RESULTS/<study>.json: the old run must never show on the new row (review #2886)."""
        exp = cpcv_gate.registry.Experiment.load('cpcv-gate-check-2026-11')
        with tempfile.TemporaryDirectory() as d:
            for stem, reason in (('cpcv_gate', 'OLD RUN'), ('cpcv_gate_2026-11', 'NEW RUN')):
                (Path(d) / f'{stem}.json').write_text(json.dumps({'summary': {'verdict_reason': reason}}))
            with patch.object(cpcv_gate.registry, 'RESULTS', Path(d)):
                row = json.dumps(cpcv_gate.registry.study_row(exp))
        self.assertIn('NEW RUN', row)
        self.assertNotIn('OLD RUN', row)

    def test_a_toml_that_is_not_a_cpcv_gate_study_is_refused(self):
        with self.assertRaises(SystemExit):
            cpcv_gate.spec('etf-sma-trend')


if __name__ == '__main__':
    unittest.main()
