"""The consensus study (#613): counted references, the dev-only guard, the dev report and its conditions, the family
DSR and the CPCV splits. Synthetic prices and a temporary results directory (no network, no real trials file)."""
import ast
import hashlib
import json
import math
import os
import pickle
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.strategies import consensus as sc
from lab.research import metrics, registry
from lab.research.studies import consensus as study, family
from tests.strategies.test_strategies_consensus import synthetic_panel

LO, LS = 'consensus-etf-vote', 'consensus-etf-vote-ls'


# A function-free package __init__ that rebinds a gate helper when lab.research.studies is imported (the review of 011f8e15):
# CPCV then scores the mean return, not the Sharpe, and nothing in the old nine-file pin changes.
REBINDING_INIT = (b'import functools\n\nimport numpy as np\n\nfrom lab.research.studies import cpcv_gate\n\n'
                  b'cpcv_gate._sharpes = functools.partial(np.mean, axis=0)\n')


class TempResults(unittest.TestCase):
    def setUp(self):
        self.fresh_results()

    def fresh_results(self):
        """Point the registry at a new, empty temporary results directory (for the rest of the test)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)
        # DEV_RETURNS 0: the synthetic panels list cboe:VIX3M late, so the strategy's warm-up takes most of the dev
        # window; this file tests the study, and develop's coverage refusal (#3548) has its own tests.
        for target, value in (('RESULTS', self.results), ('TRIALS', self.results / 'trials.jsonl'),
                              ('DEV_RETURNS', 0.0)):
            p = patch.object(registry, target, value)
            p.start()
            self.addCleanup(p.stop)

    def files(self):
        return {p.name: p.read_bytes() for p in sorted(self.results.iterdir())}

    def rows(self):
        path = self.results / 'trials.jsonl'
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class Specs(unittest.TestCase):
    def test_references_are_never_in_the_grid_and_n_matches_the_tomls(self):
        for name, n in ((LO, 8), (LS, 3)):
            exp = registry.Experiment.load(name)
            self.assertFalse(any('reference' in c for c in exp.configs()), name)
            self.assertEqual(len(exp.configs()) + len(study.REFERENCES[name]), n, name)
            self.assertIn(f'N = {len(exp.configs())} + {len(study.REFERENCES[name])} = {n}.', exp.notes)
            self.assertFalse(exp.live, name)
            self.assertEqual(exp.signal_symbols, ['cboe:VIX', 'cboe:VIX3M', 'HYG', 'RSP', 'UUP'])

    def test_the_family_named_in_both_tomls_is_the_one_family_py_deflates_by(self):
        self.assertEqual(len(family.ETF_TREND), 15)
        for name in (LO, LS):
            notes = registry.Experiment.load(name).notes
            self.assertEqual(family.family_of(name), family.ETF_TREND + family.CONSENSUS)
            for member in family.family_of(name):
                self.assertIn(member, notes, (name, member))
        with self.assertRaises(SystemExit):
            family.family_of('halloween')

    def test_both_tomls_pin_the_tercile_tie_order_to_the_universe_order(self):
        for name in (LO, LS):
            exp = registry.Experiment.load(name)
            self.assertEqual(exp.fixed['assets'], exp.universe, name)  # the votes' column order is the universe order
            notes = ' '.join(exp.notes.split())
            self.assertIn('TERCILE TIES (V2 and V4; amended before any run or trial row', notes)
            self.assertIn('ties broken by the universe order ' + ', '.join(exp.universe), notes)
            self.assertIn('the first floor(n/3) of that order vote +1 and the last floor(n/3) vote -1', notes)


    def test_both_tomls_pre_register_the_report_order_and_one_recorded_decision(self):
        self.assertEqual(study.EXPERIMENTS, family.CONSENSUS)  # the siblings the report waits for
        for name in (LO, LS):
            notes = ' '.join(registry.Experiment.load(name).notes.split())
            self.assertIn('DEV REPORT (amended before any run or trial row, after the review of PR #644;', notes)
            self.assertIn("both consensus experiments' counted references and grids complete before either dev "
                          'report', notes)
            self.assertIn('the dev decision is recorded once, by the first saved dev report; a later report on '
                          'different evaluated inputs', notes)
            self.assertIn('is refused, never written over the first, and is reviewed separately', notes)


class DevOnly(TempResults):
    def test_the_study_refuses_any_date_after_the_dev_end(self):
        exp = registry.Experiment.load(LO)
        late = synthetic_panel('2016-01-01', '2018-01-05')
        with self.assertRaises(SystemExit):
            study.check_dev_only(exp, late)
        with self.assertRaises(SystemExit):
            study.append_references(LO, prices=late)
        with self.assertRaises(SystemExit):
            study.dev_net(exp, late, exp.configs()[0])
        self.assertEqual(self.rows(), [])  # nothing appended
        study.check_dev_only(exp, synthetic_panel('2016-01-01', '2017-12-29'))  # the dev end itself is fine

    def test_dev_prices_cut_at_the_dev_end(self):
        exp = registry.Experiment.load(LO)
        with patch.object(registry.Experiment, 'prices', return_value=synthetic_panel('2016-01-01', '2018-03-30')):
            prices = study.dev_prices(exp)
        self.assertEqual(prices['close'].index.max(), pd.Timestamp('2017-12-29'))

    def test_report_refuses_after_a_holdout_look(self):
        registry._save_state(LO, {'selected': {'rule': '3of4'}, 'holdout': {'looks': 1}})
        with self.assertRaises(SystemExit):
            study.report(LO, prices=synthetic_panel('2016-01-01', '2017-12-29'))


class ReferencesAndReport(TempResults):
    """References first, then develop, then the report, end to end on one synthetic panel."""

    @classmethod
    def setUpClass(cls):
        cls.panel = synthetic_panel('2003-01-01', '2017-12-29', seed=21, late={'DBC': 800, 'HYG': 1100,
                                                                                'UUP': 1050, 'cboe:VIX3M': 1600})

    def develop(self, name):
        with patch.object(registry.Experiment, 'prices', return_value=self.panel):
            return registry.develop(name)

    def test_references_are_counted_by_trial_srs_and_never_selected(self):
        counted = 0  # the default strategy family (#2244): LS, developed second, also deflates by LO's 8 trials
        for name, refs, grid in ((LO, 5, 3), (LS, 1, 2)):
            rows = study.append_references(name, prices=self.panel)
            self.assertEqual(len(rows), refs)
            self.assertTrue(all(r['kind'] == 'reference' and r['config']['reference'] for r in rows))
            # Through registry.append_trials (#2181): stamped like a develop row, so an identical re-run of the
            # references is not counted twice; the fingerprint is the panel's, cut at the dev window's last day.
            fp = registry.input_fingerprint(self.panel, through=registry.Experiment.load(name).dev[1])
            for r in registry.trial_rows(name):
                self.assertEqual((r['data_fingerprint'], set(registry.TRIAL_STAMP) <= set(r)), (fp, True), r.get('config'))
                self.assertIn(r['input_provenance'], ('pinned', 'dirty', 'changed', 'unavailable'))
            self.assertEqual(len(registry.trial_srs(name)), refs)
            with self.assertRaises(SystemExit):
                study.append_references(name, prices=self.panel)  # once only
            state = self.develop(name)
            counted += refs + grid
            self.assertEqual(state['trials'], counted)  # the DSR deflates by N = 8, then N = 8 + 3
            self.assertEqual(len(registry.trial_srs(name)), refs + grid)
            self.assertNotIn('reference', state['selected'])
            self.assertIn(state['selected'], registry.Experiment.load(name).configs())
            best = max(registry.trial_rows(name), key=lambda r: r['sharpe'])
            if 'reference' in best['config']:  # a reference may beat the grid; it is still never selected
                self.assertNotEqual(state['selected'], best['config'])
        ls_short = [r for r in self.rows() if r['experiment'] == LS and r['config'].get('reference') == 'short_leg']
        self.assertEqual(ls_short[0]['config']['short_rule'], '4of4')
        self.assertLessEqual(ls_short[0]['avg_long'], 0.0)

    def test_references_refused_after_develop(self):
        self.develop(LO)
        with self.assertRaises(SystemExit):
            study.append_references(LO, prices=self.panel)

    def test_dev_report_conditions_and_recorded_fail(self):
        for name in (LO, LS):
            study.append_references(name, prices=self.panel)
            self.develop(name)
        for name, n_conditions in ((LO, 4), (LS, 5)):
            res = study.report(name, prices=self.panel)
            self.assertEqual(len(res['conditions']), n_conditions)
            self.assertEqual(res['trials'], {LO: 8, LS: 3}[name])
            self.assertAlmostEqual(res['dev_sharpe_recomputed'], res['dev_sharpe_recorded'], places=5)
            self.assertEqual(res['frozen_inputs']['develop_rows_verified'], {LO: 3, LS: 2}[name])
            self.assertEqual(res['frozen_inputs']['identity_sha256'],
                             json.loads(study.manifest_path(name).read_text())['identity_sha256'])
            self.assertEqual(res['family']['trials'], 11)  # only the two consensus experiments have rows here
            self.assertEqual(res['cpcv']['splits'], 45)
            self.assertEqual(res['cpcv']['paths'], 9)
            self.assertEqual(set(res['diversity']['pairs']), {'V1-V2', 'V1-V3', 'V1-V4', 'V2-V3', 'V2-V4', 'V3-V4'})
            self.assertIn('consensus', res['hit_rate_ic'])
            self.assertIn('cmp:mean vote', res['stats'])
            self.assertEqual(res['holdout_eligible'], all(c['ok'] for c in res['conditions']))
            state = registry.load_state(name)
            self.assertEqual(state['dev_conditions'], res['conditions'])
            self.assertNotIn('holdout', state)
            if res['holdout_eligible']:
                self.assertNotIn('verdict', state)
            else:
                self.assertEqual(state['verdict'], 'FAIL')
                self.assertIn('holdout not run', state['reasons'][-1])
            self.assertTrue((self.results / f'{name}.dev-report.md').read_text().startswith(f'## {name}: dev report'))
        ls = study.report(LS, prices=self.panel, save=False)
        self.assertIn('cmp:long side', ls['stats'])
        self.assertIsNotNone(ls['short_leg_contribution'])

    def test_the_report_identity_names_the_family_ledger_it_evaluated(self):
        """RISK review of #644: both siblings' references and grids first; each report's identity names the family
        rows its DSR read (ordered, hashed, N) with the code and runtime, and a later family trial gives a new
        identity: never frozen out, never the prior identity."""
        for name in (LO, LS):
            study.append_references(name, prices=self.panel)
        for name in (LO, LS):
            self.develop(name)
        trials = self.results / 'trials.jsonl'
        positions = {LO: [], LS: []}
        for i, row in enumerate(json.loads(x) for x in trials.read_text().splitlines()):
            positions[row['experiment']].append(i)
        res = study.report(LO, prices=self.panel)
        ident, m = res['report_identity'], json.loads(study.manifest_path(LO).read_text())
        ledger = ident['family_ledger']
        self.assertEqual([e[0] for e in ledger['rows']], positions[LO] + positions[LS])  # both siblings, in order
        self.assertEqual([e[1] for e in ledger['rows']], [LO] * 8 + [LS] * 3)
        self.assertEqual((ledger['n'], ledger['distinct_rows']), (11, 11))
        self.assertEqual(ledger['n'], res['family']['trials'])  # the N the family DSR used
        exact = [json.loads(x) for x in trials.read_text().splitlines()]
        self.assertEqual(ledger['sha256'], family._sha256([[i, exact[i]] for i in positions[LO] + positions[LS]]))
        self.assertEqual([e[2] for e in ledger['rows']], [exact[i]['sr_per_period'] for i in positions[LO] + positions[LS]])
        self.assertEqual((ident['code'], ident['runtime'], ident['manifest_identity_sha256']),
                         (m['code'], m['runtime'], m['identity_sha256']))
        self.assertEqual(set(ident['returns_sha256']), set(res['stats']))  # grid, references and comparators
        self.assertEqual(ident['sha256'], study.identity_sha256({k: v for k, v in ident.items() if k != 'sha256'}))
        self.assertEqual(registry.load_state(LO)['dev_report_identity'], ident['sha256'])
        self.assertIn(f"Report identity `{ident['sha256'][:16]}`", (self.results / f'{LO}.dev-report.md').read_text())
        # a legitimate later trial of a family member: counted, and the evaluation is a new identity (computed without
        # writing: the saved decision is recorded once, see test_a_changed_evaluation_never_replaces_the_saved_one)
        with trials.open('a') as f:
            f.write(json.dumps({'experiment': 'etf-tsmom', 'at': '2026-10-08T00:00:00+00:00', 'config': {'lookback': 99},
                                'sharpe': 0.4, 'sr_per_period': 0.025}) + '\n')
        again = study.report(LO, prices=self.panel, save=False)
        later = again['report_identity']
        self.assertNotEqual(later['sha256'], ident['sha256'])
        self.assertNotEqual(later['family_ledger']['sha256'], ledger['sha256'])
        self.assertEqual(later['family_ledger']['n'], 12)
        self.assertEqual(later['family_ledger']['rows'][0][:3], [11, 'etf-tsmom', 0.025])  # family order: etf-tsmom first
        self.assertEqual(again['family']['trials_by_experiment']['etf-tsmom'], 1)
        self.assertEqual({k: v for k, v in later.items() if k not in ('sha256', 'family_ledger')},
                         {k: v for k, v in ident.items() if k not in ('sha256', 'family_ledger')})
        self.assertEqual(registry.load_state(LO)['dev_report_identity'], ident['sha256'])  # the saved one stays

    def test_a_changed_evaluation_never_replaces_the_saved_one(self):
        """Review of 011f8e15 (P2): a first report saved a dev FAIL; after a family row the re-run was eligible and
        overwrote the report while the state kept the first FAIL's verdict beside the second's conditions. The dev
        decision is recorded once (pre-registered): a save under another identity is refused before any write."""
        for name in (LO, LS):
            study.append_references(name, prices=self.panel)
        for name in (LO, LS):
            self.develop(name)
        never = {'dev_dsr': 2.0, 'family_dsr': 2.0, 'paired_t': 99.0, 'max_pbo': -1.0, 'short_leg_t': 99.0}
        always = {'dev_dsr': -1.0, 'family_dsr': -1.0, 'paired_t': -99.0, 'max_pbo': 2.0, 'short_leg_t': -99.0}
        with patch.dict(study.BARS, never):
            first = study.report(LO, prices=self.panel)
            self.assertFalse(first['holdout_eligible'])
            self.assertEqual(study.report(LO, prices=self.panel)['report_identity'], first['report_identity'])  # same
        saved = registry.load_state(LO)
        self.assertEqual((saved['verdict'], saved['dev_report_identity']), ('FAIL', first['report_identity']['sha256']))
        with (self.results / 'trials.jsonl').open('a') as f:  # a legitimate later family trial
            f.write(json.dumps({'experiment': 'etf-tsmom', 'at': '2026-10-08T00:00:00+00:00',
                                'config': {'lookback': 99}, 'sharpe': 0.4, 'sr_per_period': 0.025}) + '\n')
        before = self.files()
        with patch.dict(study.BARS, always):
            with self.assertRaises(SystemExit) as cm:
                study.report(LO, prices=self.panel)
            message = str(cm.exception)
            self.assertIn('the dev decision is recorded once', message)
            self.assertIn(f"the saved report {first['report_identity']['sha256'][:16]}", message)
            self.assertIn('the family ledger (N 11 then, 12 now)', message)
            self.assertIn('Nothing was written', message)
            self.assertEqual(self.files(), before)  # report, markdown and state as the first report left them
            preview = study.report(LO, prices=self.panel, save=False)  # the changed evaluation, for a separate review
        self.assertTrue(preview['holdout_eligible'])
        self.assertNotEqual(preview['report_identity']['sha256'], first['report_identity']['sha256'])
        self.assertEqual(self.files(), before)
        state = registry.load_state(LO)
        self.assertEqual((state['verdict'], state['reasons'], state['dev_conditions'], state['dev_report_identity']),
                         (saved['verdict'], saved['reasons'], first['conditions'], first['report_identity']['sha256']))
        on_disk = json.loads((self.results / f'{LO}.dev-report.json').read_text())
        self.assertEqual((on_disk['report_identity'], on_disk['holdout_eligible']), (first['report_identity'], False))
        # either record alone still holds the decision: a state without the identity (the report file names it), or
        # the state alone (its identity, or dev conditions without one, a saved report of unknown inputs)
        registry._save_state(LO, {k: v for k, v in state.items() if k != 'dev_report_identity'})
        with patch.dict(study.BARS, always), self.assertRaises(SystemExit):
            study.report(LO, prices=self.panel)
        (self.results / f'{LO}.dev-report.json').unlink()  # a temporary copy
        for kept in (state, {k: v for k, v in state.items() if k != 'dev_report_identity'}):
            registry._save_state(LO, kept)
            with patch.dict(study.BARS, always), self.assertRaises(SystemExit) as cm:
                study.report(LO, prices=self.panel)
            self.assertIn('the dev decision is recorded once', str(cm.exception))
        self.assertFalse((self.results / f'{LO}.dev-report.json').exists())

    def test_the_report_waits_for_both_siblings(self):
        """Review of 011f8e15 (P1): a report ran with only its own experiment's rows in the family. Both siblings'
        references and grids complete before either report (pre-registered); until then it is refused unwritten."""
        def refused(needle):
            before = self.files()
            for save in (True, False):
                with self.assertRaises(SystemExit) as cm:
                    study.report(LO, prices=self.panel, save=save)
                self.assertIn(needle, str(cm.exception))
                self.assertIn('Nothing was written', str(cm.exception))
            self.assertEqual(self.files(), before)
        study.append_references(LO, prices=self.panel)
        self.develop(LO)
        refused(f'{LS} has no dev manifest {LS}.dev-manifest.json')
        study.append_references(LS, prices=self.panel)
        refused(f'{LS} has no develop rows after its references')
        self.develop(LS)
        res = study.report(LO, prices=self.panel)
        self.assertEqual(res['report_identity']['family_ledger']['n'], 11)
        self.assertEqual(res['family']['trials_by_experiment'], {**dict.fromkeys(family.ETF_TREND, 0), LO: 8, LS: 3})


class FrozenInputs(TempResults):
    """Red team of #644: --references freezes the warmup + development panel (index included), the code and spec bytes
    and its reference rows; the report refuses any change, or develop rows made on other inputs, before any write.
    Both siblings run references and develop first (the report waits for both)."""

    @classmethod
    def setUpClass(cls):
        cls.panel = synthetic_panel('2004-01-01', '2017-12-29', seed=33, late={'DBC': 600})
        cls.nudged = {k: v.copy() for k, v in cls.panel.items()}
        cls.nudged['close'].iloc[2500, 0] *= 1.0001  # one close, in the dev window
        cls.refreshed = synthetic_panel('2004-01-01', '2017-12-29', seed=34, late={'DBC': 600})  # another download
        # References and develop on the frozen panel run once (about 10 s); each test starts from a byte copy of the
        # files that run wrote, as the same run in its own results directory would have left them (#1797).
        probe = cls('freeze')
        probe.fresh_results()
        probe.freeze()
        cls.frozen = probe.files()
        probe.doCleanups()

    def develop(self, name, panel):
        with patch.object(registry.Experiment, 'prices', return_value=panel):
            return registry.develop(name)

    def setUp(self):
        self.fresh_results()
        for name, data in self.frozen.items():
            (self.results / name).write_bytes(data)

    def freeze(self, ls_develop_panel=None):
        for name in (LO, LS):
            study.append_references(name, prices=self.panel)
        self.develop(LO, self.panel)
        self.develop(LS, self.panel if ls_develop_panel is None else ls_develop_panel)

    def assert_refused_without_writes(self, name, prices, *needles):
        before = self.files()
        for save in (True, False):
            with self.assertRaises(SystemExit) as cm:
                study.report(name, prices=prices, save=save)
            for needle in needles:
                self.assertIn(needle, str(cm.exception))
            self.assertIn('Nothing was written', str(cm.exception))
        self.assertEqual(self.files(), before)  # no report, no state, no trial row, no manifest change
        self.assertFalse(any('dev-report' in f for f in before))
        return str(cm.exception)

    def temp_root(self):
        """A copy of PINNED_FILES that ``study.ROOT`` points at for the test, each closure module's ``__file__``
        pointing at its copy (as if Python had loaded the copy)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for rel in study.PINNED_FILES:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes((study.ROOT / rel).read_bytes())
        closure = {study.module_name(rel): rel for rel in study.CODE_CLOSURE}
        patches = [patch.object(study, 'ROOT', root)]
        for key, module in list(sys.modules.items()):
            name = getattr(getattr(module, '__spec__', None), 'name', None) or key
            if name in closure:
                patches.append(patch.object(module, '__file__', str(root / closure[name])))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return root

    def manifest_code(self):
        return json.loads(study.manifest_path(LO).read_text())['code']

    def test_references_write_the_manifest_and_the_report_accepts_the_same_inputs(self):
        m = json.loads(study.manifest_path(LO).read_text())
        self.assertEqual(m['panel']['sha256'], study.panel_sha256(self.panel))
        closure = {study.module_name(rel) for rel in study.CODE_CLOSURE}
        outside = {name for name, files in study.loaded_lab_modules().items()
                   if name not in closure and None not in files}
        self.assertIn('lab.desk.regime', outside)  # this test process imported it (tests/strategies/test_strategies_consensus.py)
        self.assertLessEqual(set(study.PINNED_FILES), set(m['code']))
        self.assertEqual(len(set(m['code']) - set(study.PINNED_FILES)), len(outside))  # one entry per loaded module
        self.assertEqual(m['code']['lab/desk/regime.py'],
                         hashlib.sha256((study.ROOT / 'lab/desk/regime.py').read_bytes()).hexdigest())
        rows = study.experiment_rows(LO)
        self.assertEqual(len(rows), 5 + 3)
        exp = registry.Experiment.load(LO)
        returns = {study.label(c): study.series_sha256(study.dev_net(exp, self.panel, c)[0])
                   for c in study.reference_configs(LO)}
        self.assertEqual(m['trials'], {'rows_before': 0, 'reference_rows': 5, 'sha256': study.rows_sha256(rows[:5]),
                                       'returns_sha256': returns})
        runtime = m['runtime']  # the effective runtime: as imported, not package metadata
        self.assertEqual(runtime, study.runtime_identity())
        self.assertEqual(runtime['python'], f'{platform.python_implementation()} {platform.python_version()}')
        self.assertEqual((runtime['modules']['numpy'], runtime['modules']['pandas']), (np.__version__, pd.__version__))
        self.assertIn('blas', runtime['numpy_build'])
        self.assertEqual(m['identity_sha256'], study.identity_sha256(study.manifest_parts(
            m['panel']['sha256'], m['code'], runtime, m['trials']['sha256'], returns)))
        res = study.report(LO, prices={k: v.copy() for k, v in self.panel.items()}, save=False)  # equal, not the same
        self.assertEqual(res['frozen_inputs']['identity_sha256'], m['identity_sha256'])
        self.assertEqual((res['frozen_inputs']['reference_rows_verified'], res['frozen_inputs']['develop_rows_verified']),
                         (5, 3))
        self.assertEqual((res['frozen_inputs']['code'], res['frozen_inputs']['runtime']), (m['code'], runtime))

    def test_a_changed_panel_is_refused_before_any_write(self):
        same_values_shifted_index = {k: v.set_axis(v.index.shift(-1, freq='B')) for k, v in self.panel.items()}
        one_row_dropped = {k: v.iloc[1:] for k, v in self.panel.items()}  # moves _every's rebalance phase
        for prices in (self.nudged, same_values_shifted_index, one_row_dropped):
            self.assertNotEqual(study.panel_sha256(prices), study.panel_sha256(self.panel))
            self.assert_refused_without_writes(LO, prices, 'price panel')

    def test_changed_code_or_spec_bytes_are_refused(self):
        root = self.temp_root()
        self.assertEqual(study.code_sha256(), (self.manifest_code(), []))
        for rel in ('lab/experiments/consensus-etf-vote-ls.toml', 'lab/strategies/consensus.py'):
            original = (root / rel).read_bytes()
            (root / rel).write_bytes(original + b'\n')
            self.assert_refused_without_writes(LO, self.panel, rel)
            (root / rel).write_bytes(original)

    # RISK review of #644: the pin omitted code the path runs; each of these can change a recorded number or a gate.
    HELPERS = ('lab/strategies/library.py', 'lab/research/registry.py', 'lab/research/backtest.py', 'lab/trading/exits.py', 'lab/research/metrics.py',
               'lab/research/studies/family.py', 'lab/research/studies/cpcv_gate.py')
    # Review of 011f8e15: the module bodies an import runs (package __init__ files, lab.data.loaders and its receipts,
    # lab.research.baselines, the strategy modules lab.strategies.library registers) and lab.data.loaders's lazy imports were outside the pin.
    IMPORTED = ('lab/__init__.py', 'lab/research/studies/__init__.py', 'lab/data/__init__.py', 'lab/data/loaders.py', 'lab/data/receipts.py',
                'lab/research/baselines.py', 'lab/strategies/crypto.py', 'lab/strategies/factor.py', 'lab/strategies/ls.py',
                'lab/strategies/news.py', 'lab/calendars/__init__.py', 'lab/calendars/nyse.py', 'lab/trading/safety.py',
                'lab/paths.py',  # #2231: lab.data.loaders and the strategy modules take their paths from lab.paths
                'lab/research/__init__.py',  # #2231 C10: the package the registry and its helpers now live in
                'lab/strategies/__init__.py',  # #2231 C12: the package the strategy library and its families now live in
                'lab/trading/__init__.py',  # #2231 C13: the package lab.trading.exits and lab.trading.safety now live in
                'lab/research/lookahead.py')  # #3264: the look-ahead check lab.research.registry imports
    BEFORE = ('lab/strategies/consensus.py', 'lab/research/studies/consensus.py', 'lab/experiments/consensus-etf-vote.toml',
              'lab/experiments/consensus-etf-vote-ls.toml')  # the four files the manifest pinned before the review
    # RISK269 on #644: the develop merge's strategy modules, which lab.strategies.library now imports (their bodies run in
    # every study process), and lab.data.putcall, which lab.data.loaders's CBOE fetch now imports inside a function.
    MERGED = ('lab/strategies/breakout.py', 'lab/strategies/divergence.py', 'lab/strategies/funding.py',
              'lab/strategies/lowvol.py', 'lab/strategies/optidx.py', 'lab/strategies/optsent.py',
              'lab/strategies/pairs.py', 'lab/strategies/signals.py', 'lab/strategies/vrp.py', 'lab/data/putcall.py',
              'lab/strategies/ml.py', 'lab/research/ml.py',
              # #2454: lab.strategies.library imports volregime, which imports the quant package's realized vol
              'lab/strategies/volregime.py', 'lab/quant/__init__.py', 'lab/quant/realized.py',
              # #2700: the registry imports the robustness diagnostics and their stationary bootstrap
              'lab/research/robustness.py', 'lab/research/discovery/__init__.py', 'lab/research/discovery/stats.py',
              # #2933: ADR 0040 accepted, the gate runs the spent-window rule on every toml load
              'lab/research/spent_windows.py')

    def test_a_changed_gate_or_helper_dependency_is_refused(self):
        root = self.temp_root()
        for rel in self.HELPERS + self.IMPORTED + self.MERGED:
            original = (root / rel).read_bytes()
            (root / rel).write_bytes(original + b'\n# changed\n')
            self.assert_refused_without_writes(LO, self.panel, rel)
            (root / rel).write_bytes(original)
        self.assertEqual(set(self.BEFORE + self.HELPERS + self.IMPORTED + self.MERGED), set(study.PINNED_FILES))

    def test_a_lazy_price_path_module_loaded_or_not_gives_the_same_identity(self):
        """RISK269 on #644: --references that downloads the CBOE VIX/VIX3M loads lab.data.putcall, a report served
        from the cache does not (and the other way round after 12 h). Outside the pin, that difference alone refused
        the report after the counted trials were appended; pinned, the identity is the same either way, and an edit to
        the module is still refused (test_a_changed_gate_or_helper_dependency_is_refused)."""
        import lab.data.putcall
        frozen = self.manifest_code()
        for loaded in (True, False):
            with patch.dict(sys.modules):
                if loaded:
                    sys.modules['lab.data.putcall'] = lab.data.putcall
                else:
                    sys.modules.pop('lab.data.putcall', None)
                self.assertEqual(study.code_sha256(), (frozen, []))
                self.assertEqual(study.report(LO, prices=self.panel, save=False)['frozen_inputs']['code'], frozen)
        root = self.temp_root()
        shadow = root / 'lab/data/putcall/__init__.py'  # a byte-identical package shadows it: refused, as before
        shadow.parent.mkdir()
        shadow.write_bytes((root / 'lab/data/putcall.py').read_bytes())
        module = types.ModuleType('lab.data.putcall')
        module.__file__ = str(shadow)
        with patch.dict(sys.modules, {'lab.data.putcall': module}):
            self.assert_refused_without_writes(LO, self.panel, 'lab.data.putcall is loaded from',
                                               'not the pinned lab/data/putcall.py')

    def test_a_function_free_edit_to_a_package_init_is_refused(self):
        """Review of 011f8e15 (mut3): a package __init__ with no function rebinds cpcv_gate._sharpes on import; CPCV
        PBO moved 0.4667 -> 0.1556 with the manifest and report identities unchanged."""
        root = self.temp_root()
        for rel in ('lab/research/studies/__init__.py', 'lab/__init__.py'):
            original = (root / rel).read_bytes()
            (root / rel).write_bytes(REBINDING_INIT)
            self.assert_refused_without_writes(LO, self.panel, rel)
            (root / rel).write_bytes(original)

    def test_a_closure_module_loaded_from_another_file_is_refused(self):
        """Review of 011f8e15 (mut4): a package lab/research/studies/cpcv_gate/ shadows the byte-identical pinned
        cpcv_gate.py; the hash of the pinned path cannot see it, the loaded module's file can."""
        root = self.temp_root()
        shadow = root / 'lab/research/studies/cpcv_gate/__init__.py'
        shadow.parent.mkdir()
        shadow.write_bytes((root / 'lab/research/studies/cpcv_gate.py').read_bytes() + b'\n# shadow\n')
        with patch.object(sys.modules['lab.research.studies.cpcv_gate'], '__file__', str(shadow)):
            code, problems = study.code_sha256()
            self.assertEqual(code, self.manifest_code())  # every pinned file is byte-identical
            self.assertEqual(len(problems), 1)
            self.assert_refused_without_writes(LO, self.panel, 'lab.research.studies.cpcv_gate is loaded from',
                                               'not the pinned lab/research/studies/cpcv_gate.py')
            self.fresh_results()
            with self.assertRaises(SystemExit) as cm:
                study.append_references(LO, prices=self.panel)
            self.assertIn('nothing appended', str(cm.exception))
            self.assertEqual(self.files(), {})

    def test_every_other_lab_module_loaded_is_in_the_code_identity(self):
        """Code a process loads outside the closure ran its module body: the identity names it by the file Python
        loaded, and the report refuses one loaded since the freeze, one changed, or one loaded during the report."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        extra = Path(tmp.name) / 'extra.py'
        extra.write_text('X = 1\n')
        module = types.ModuleType('lab.consensus_test_extra')
        module.__file__ = str(extra)
        with patch.dict(sys.modules, {'lab.consensus_test_extra': module}):  # loaded after the freeze
            self.assert_refused_without_writes(LO, self.panel, 'lab/consensus_test_extra.py (loaded now, not frozen)')
        changed = Path(tmp.name) / 'regime.py'
        changed.write_bytes((study.ROOT / 'lab/desk/regime.py').read_bytes() + b'\nX = 1\n')
        with patch.object(sys.modules['lab.desk.regime'], '__file__', str(changed)):  # frozen, then its file changed
            self.assert_refused_without_writes(LO, self.panel, 'lab/desk/regime.py')
        original = study.pbo

        def loads_a_module(grid):
            sys.modules['lab.consensus_test_late'] = module
            return original(grid)
        before = self.files()
        for save in (True, False):
            try:
                with patch.object(study, 'pbo', loads_a_module), self.assertRaises(SystemExit) as cm:
                    study.report(LO, prices=self.panel, save=save)
            finally:
                sys.modules.pop('lab.consensus_test_late', None)
            self.assertIn('during the report: lab/consensus_test_late.py (loaded now, not frozen)', str(cm.exception))
            self.assertIn('Nothing was written', str(cm.exception))
        self.assertEqual(self.files(), before)
        self.assertEqual(study.report(LO, prices=self.panel, save=False)['frozen_inputs']['code'], self.manifest_code())

    def test_a_strategy_dispatched_outside_the_closure_is_refused(self):
        def elsewhere(p, **kw):  # the same numbers, from code the closure does not pin
            return sc.consensus_vote(p, **kw)
        with patch.dict(registry.STRATEGIES, {'consensus_vote': elsewhere}):
            self.assert_refused_without_writes(LO, self.panel, 'outside the pinned closure')
            self.fresh_results()
            with self.assertRaises(SystemExit) as cm:
                study.append_references(LS, prices=self.panel)
            self.assertIn('outside the pinned closure', str(cm.exception))
            self.assertEqual(self.files(), {})  # no LS reference row, no LS manifest

    def test_a_changed_runtime_is_refused(self):
        with patch('platform.python_version', return_value='3.13.0'):
            self.assert_refused_without_writes(LO, self.panel, 'the runtime python')
        with patch.object(np, '__version__', '2.0.0'):
            self.assert_refused_without_writes(LO, self.panel, 'the runtime modules.numpy')
        with patch.object(pd, '__version__', '2.2.0'):
            self.assert_refused_without_writes(LO, self.panel, 'the runtime modules.pandas')
        with patch.dict(sys.modules, {'bottleneck': types.SimpleNamespace(__version__='1.4.2')}):  # now installed
            self.assert_refused_without_writes(LO, self.panel, 'the runtime modules.bottleneck')
        with patch('platform.platform', return_value='macOS-28.0-arm64-arm-64bit'):  # another OS (its Accelerate)
            self.assert_refused_without_writes(LO, self.panel, 'the runtime platform')

    def test_a_changed_reference_is_refused(self):
        """report recomputes the counted references: each must equal its saved row and, unrounded, its frozen
        returns (summaries round to 6 decimals, so a row can match while the returns differ)."""
        original = sc.reference_conviction

        def mean_spy(scale):
            def changed(vs, reference, short_rule=sc.SHORT_NONE):
                out = original(vs, reference, short_rule)
                return out.assign(SPY=out['SPY'] * scale) if reference == 'mean' else out
            return changed
        with patch.object(sc, 'reference_conviction', mean_spy(0.0)):  # the mean vote never holds SPY
            self.assert_refused_without_writes(LO, self.panel, 'the reference row ref:mean',
                                               'the full daily returns of ref:mean')
        with patch.object(sc, 'reference_conviction', mean_spy(1 + 1e-9)):  # the same rounded row, other returns
            message = self.assert_refused_without_writes(LO, self.panel, 'the full daily returns of ref:mean')
            self.assertNotIn('the reference row', message)
            self.assertNotIn('the develop row', message)

    def test_develop_rows_made_on_other_inputs_are_refused(self):
        # LO: develop re-run after a cache change; the report reads the restored panel (rows stay: append-only)
        self.develop(LO, self.refreshed)
        self.assertEqual(len(study.experiment_rows(LO)), 5 + 3 + 3)
        self.assert_refused_without_writes(LO, self.panel, 'the develop row', "the state's dev_stats")
        # LS: references on the frozen panel, its only develop on a changed one (a new results directory)
        self.fresh_results()
        self.freeze(ls_develop_panel=self.refreshed)
        self.assert_refused_without_writes(LS, self.panel, 'the develop row')

    def test_a_missing_manifest_or_changed_reference_rows_are_refused(self):
        trials = self.results / 'trials.jsonl'
        rows = [json.loads(x) for x in trials.read_text().splitlines()]
        rows[0]['sharpe'] = rows[0]['sharpe'] + 0.01  # a changed reference row (only ever in a temp copy)
        trials.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        self.assert_refused_without_writes(LO, self.panel, 'the reference trial rows')
        study.manifest_path(LO).unlink()
        self.assert_refused_without_writes(LO, self.panel, 'no dev manifest')


# A fresh interpreter, as `python -m lab.research.studies.consensus` starts one: mode 'trace' turns sys.monitoring on before
# `import lab`, runs references -> develop -> report (save=False) for both experiments and reports the lab files that
# ran and the lab modules loaded; 'dry' and 'save' run one report on the inputs the trace froze.
FRESH_PROCESS = r'''
import json
import sys
mode, results, panel_path = sys.argv[1:4]
if mode == 'trace':
    mon = sys.monitoring
    tool = next(i for i in range(6) if mon.get_tool(i) is None)
    ran = set()

    def started(code, offset):
        ran.add(code.co_filename)
        return mon.DISABLE
    mon.use_tool_id(tool, 'consensus-closure')
    mon.register_callback(tool, mon.events.PY_START, started)
    mon.set_events(tool, mon.events.PY_START)
import lab.research.studies.consensus as study  # the module bodies `python -m lab.research.studies.consensus` runs
from lab.research import registry
import pickle
from pathlib import Path
from unittest.mock import patch
panel = pickle.loads(Path(panel_path).read_bytes())
patch.object(registry, 'RESULTS', Path(results)).start()
patch.object(registry, 'TRIALS', Path(results) / 'trials.jsonl').start()
patch.object(registry, 'DEV_RETURNS', 0.0).start()  # as TempResults: the late VIX3M (#3548)
patch.object(registry.Experiment, 'prices', return_value=panel).start()
out = {}
try:
    if mode == 'trace':
        for name in study.EXPERIMENTS:
            study.append_references(name)
        for name in study.EXPERIMENTS:
            registry.develop(name)
        out['identity'] = {n: study.report(n, save=False)['report_identity']['sha256'] for n in study.EXPERIMENTS}
        mon.set_events(tool, 0)
        out['ran'] = sorted(ran)
        out['root'] = str(study.ROOT)
    else:
        out['identity'] = study.report(study.EXPERIMENTS[0], save=mode == 'save')['report_identity']['sha256']
except SystemExit as error:
    out['refused'] = str(error)
out['loaded'] = {name: sorted(map(str, files)) for name, files in study.loaded_lab_modules().items()}
print(json.dumps(out))
'''

# The real price path in a fresh interpreter, offline (RISK269 on #644): Experiment.prices is not patched, LAB_CACHE
# names a cache holding every non-CBOE symbol, and urlopen serves only the CBOE histories (any other URL raises).
# sys.monitoring is on before `import lab`. 'download' runs references -> develop for both experiments, fetching the
# CBOE VIX and VIX3M once, then the report (save=False); 'cached' runs the report alone, every symbol from the cache.
FRESH_PRICE_PATH = r'''
import io
import json
import sys
import urllib.error
from pathlib import Path
from unittest.mock import patch
mode, results, histories = sys.argv[1:4]
served = json.loads(Path(histories).read_text())
mon = sys.monitoring
tool = next(i for i in range(6) if mon.get_tool(i) is None)
ran = set()


def started(code, offset):
    ran.add(code.co_filename)
    return mon.DISABLE
mon.use_tool_id(tool, 'consensus-price-path')
mon.register_callback(tool, mon.events.PY_START, started)
mon.set_events(tool, mon.events.PY_START)


def offline(request, *args, **kwargs):
    url = getattr(request, 'full_url', request)
    if url not in served:
        raise urllib.error.URLError(f'offline test: {url}')
    return io.BytesIO(served[url].encode())
patch('urllib.request.urlopen', offline).start()
import lab.research.studies.consensus as study
from lab.research import registry
patch.object(registry, 'RESULTS', Path(results)).start()
patch.object(registry, 'TRIALS', Path(results) / 'trials.jsonl').start()
patch.object(registry, 'DEV_RETURNS', 0.0).start()  # as TempResults: the late VIX3M (#3548)
out = {}
try:
    if mode == 'download':
        for name in study.EXPERIMENTS:
            study.append_references(name)
        for name in study.EXPERIMENTS:
            registry.develop(name)
    out['identity'] = study.report(study.EXPERIMENTS[0], save=False)['report_identity']['sha256']
except SystemExit as error:
    out['refused'] = str(error)
mon.set_events(tool, 0)
out['ran'] = sorted(ran)
out['loaded'] = {name: sorted(map(str, files)) for name, files in study.loaded_lab_modules().items()}
print(json.dumps(out))
'''


def lab_imports(rel: str, root: Path, module_level: bool) -> set[str]:
    """The lab files ``rel`` imports (parent packages included): at module level (what an import runs), or only
    inside functions (``module_level=False``)."""
    def file_of(name):
        base = root / Path(*name.split('.'))
        return next((p.relative_to(root).as_posix() for p in (base / '__init__.py', base.with_suffix('.py'))
                     if p.exists()), None)

    package = study.module_name(rel) if rel.endswith('__init__.py') else study.module_name(rel).rpartition('.')[0]
    found = set()

    def add(name):
        parts = name.split('.')
        if parts[0] == 'lab':
            found.update(f for f in (file_of('.'.join(parts[:i])) for i in range(1, len(parts) + 1)) if f)

    def visit(node, in_function):
        for child in ast.iter_child_nodes(node):
            inside = in_function or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            if isinstance(child, ast.Import) and inside != module_level:
                for alias in child.names:
                    add(alias.name)
            elif isinstance(child, ast.ImportFrom) and inside != module_level:
                base = (package.split('.')[:len(package.split('.')) - child.level + 1] if child.level else [])
                module = '.'.join(base + ([child.module] if child.module else []))
                add(module)
                for alias in child.names:
                    add(f'{module}.{alias.name}')
            visit(child, inside)
    visit(ast.parse((root / rel).read_text()), False)
    return found


class CodeClosure(unittest.TestCase):
    """RISK review of #644 and the review of 011f8e15: the identity names all lab code a study process runs, module
    bodies included. A fresh interpreter (sys.monitoring on before ``import lab``) runs exactly CODE_CLOSURE less
    lab.data.loaders's lazy imports and loads exactly those modules from their pinned files; the closure is the module-level
    import closure of the study plus GATE_LAZY and DATA_LAZY; and in a fresh process an edit outside the old pin is refused. On the
    real price path (offline), the lab files that run are in CODE_CLOSURE, lab.data.loaders's lazy CBOE import included, and a
    report served from the cache has the identity of the run that downloaded (RISK269 on #644)."""

    def run_fresh(self, root, mode, results, panel, script=FRESH_PROCESS, env=()):
        done = subprocess.run([sys.executable, '-c', script, mode, str(results), str(panel)], cwd=root,
                              capture_output=True, text=True, timeout=600,
                              env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', **dict(env)})
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        return json.loads(done.stdout.splitlines()[-1])

    def test_the_closure_is_the_import_closure_of_the_study_plus_the_price_paths_lazy_imports(self):
        closure, todo = set(), ['lab/research/studies/consensus.py', *study.GATE_LAZY, *study.DATA_LAZY]
        while todo:
            rel = todo.pop()
            if rel not in closure:
                closure.add(rel)
                todo += lab_imports(rel, study.ROOT, module_level=True)
        self.assertEqual(closure, set(study.CODE_CLOSURE))
        # the gate's lazy import on every toml load: the spent-window rule, on since ADR 0040's acceptance (#2933)
        self.assertLessEqual(set(study.GATE_LAZY), lab_imports('lab/research/registry.py', study.ROOT, False))
        lazy = lab_imports('lab/data/loaders.py', study.ROOT, False) | lab_imports('lab/data/receipts.py', study.ROOT, False)
        # the parent packages run with lab.data.loaders itself, at module level, and lab/trading/__init__.py with
        # lab.trading.exits (C13)
        self.assertEqual(lazy - {'lab/__init__.py', 'lab/data/__init__.py', 'lab/trading/__init__.py'}, set(study.DATA_LAZY))

    def test_a_fresh_process_runs_the_closure_and_refuses_code_outside_the_old_pin(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp = Path(tmp.name).resolve()
        root, results, panel = tmp / 'repo', tmp / 'results', tmp / 'panel.pickle'
        shutil.copytree(study.ROOT / 'lab', root / 'lab', ignore=shutil.ignore_patterns('results', '__pycache__'))
        results.mkdir()
        panel.write_bytes(pickle.dumps(synthetic_panel('2003-01-01', '2017-12-29', seed=21, late={
            'DBC': 800, 'HYG': 1100, 'UUP': 1050, 'cboe:VIX3M': 1600})))
        traced = self.run_fresh(root, 'trace', results, panel)
        self.assertNotIn('refused', traced)
        self.assertEqual(Path(traced['root']).resolve(), root)
        files = {Path(f).resolve() for f in traced['ran'] if Path(f).is_absolute()}
        ran = {f.relative_to(root).as_posix() for f in files if f.is_relative_to(root / 'lab')}
        expected = set(study.CODE_CLOSURE) - set(study.DATA_LAZY)  # the loader is patched: no download, no fallback
        self.assertEqual(ran, expected)
        self.assertEqual({k: [Path(f).resolve() for f in v] for k, v in traced['loaded'].items()},
                         {study.module_name(rel): [root / rel] for rel in expected})
        sites = {Path(sysconfig.get_paths()[k]).resolve() for k in ('purelib', 'platlib')}
        packages = {f.relative_to(site).parts[0].removesuffix('.py') for f in files for site in sites
                    if f.is_relative_to(site)}
        # pyarrow.lib imports cloudpickle whenever it is installed (the research requirements bring it in; CI's venv has
        # none). It only pickles pyarrow objects and computes no number here, so it is allowed without entering
        # RUNTIME_MODULES: that tuple is hashed into every frozen dev manifest, and so is consensus.py itself (#2061).
        self.assertLessEqual(packages, set(study.RUNTIME_MODULES) | {'cloudpickle'})
        self.assertLessEqual({'numpy', 'pandas'}, packages)
        manifest = json.loads((results / f'{LO}.dev-manifest.json').read_text())
        self.assertEqual(set(manifest['code']), set(study.PINNED_FILES))  # nothing else loaded in a study process
        # another fresh process: the same inputs give the same report identity, nothing refused
        self.assertEqual(self.run_fresh(root, 'dry', results, panel)['identity'], traced['identity'][LO])
        snapshot = {p.name: p.read_bytes() for p in results.iterdir()}
        init = root / 'lab/research/studies/__init__.py'
        original = init.read_bytes()
        init.write_bytes(REBINDING_INIT)  # mut3: no function, rebinds cpcv_gate._sharpes when lab.research.studies loads
        out = self.run_fresh(root, 'save', results, panel)
        self.assertIn('refusing the dev report', out.get('refused', ''))
        self.assertIn('lab/research/studies/__init__.py', out['refused'])
        init.write_bytes(original)
        shadow = root / 'lab/research/studies/cpcv_gate/__init__.py'  # mut4: a package shadows the byte-identical module
        shadow.parent.mkdir()
        shadow.write_bytes((root / 'lab/research/studies/cpcv_gate.py').read_bytes().replace(b'np.argmax', b'np.argmin'))
        out = self.run_fresh(root, 'save', results, panel)
        self.assertIn('lab.research.studies.cpcv_gate is loaded from', out.get('refused', ''))
        self.assertEqual(out['loaded']['lab.research.studies.cpcv_gate'], [str(shadow)])
        self.assertEqual({p.name: p.read_bytes() for p in results.iterdir()}, snapshot)  # nothing written

    def test_the_price_path_runs_inside_the_closure_and_a_cached_report_matches_a_download(self):
        """RISK269 on #644: since the develop merge every CBOE fetch imports lab.data.putcall inside lab.data.loaders._cboe.
        The run order's first --references downloads the VIX and VIX3M and loads it; a report served from the cache
        does not. Unpinned, the cached report refused ('frozen, not loaded now') after the references and develop rows
        were appended; pinned in DATA_LAZY, the report from the cache has the download's identity. On the real price
        path (offline), every lab file that runs is in CODE_CLOSURE."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp = Path(tmp.name).resolve()
        root, results, cache, histories = tmp / 'repo', tmp / 'results', tmp / 'cache', tmp / 'cboe.json'
        shutil.copytree(study.ROOT / 'lab', root / 'lab', ignore=shutil.ignore_patterns('results', '__pycache__'))
        results.mkdir()
        cache.mkdir()
        panel = synthetic_panel('2003-01-01', '2017-12-29', seed=21, late={
            'DBC': 800, 'HYG': 1100, 'UUP': 1050, 'cboe:VIX3M': 1600})
        served = {}
        for symbol in panel['close']:
            bars = pd.DataFrame({f: panel[f][symbol] for f in ('open', 'high', 'low', 'close', 'volume')}).dropna()
            bars.index.name = 'date'
            if symbol.startswith('cboe:'):
                url = 'https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv'.format(symbol[5:])
                served[url] = 'DATE,CLOSE\n' + ''.join(f'{d:%m/%d/%Y},{c!r}\n' for d, c in bars['close'].items())
            else:
                bars.to_parquet(cache / f'{symbol}.parquet')
        histories.write_text(json.dumps(served))
        env = {'LAB_CACHE': str(cache)}
        downloaded = self.run_fresh(root, 'download', results, histories, FRESH_PRICE_PATH, env)
        self.assertNotIn('refused', downloaded)
        self.assertTrue(all((cache / f'cboe-{s}.parquet').exists() for s in ('VIX', 'VIX3M')))  # fetched, cached
        self.assertIn('lab.data.putcall', downloaded['loaded'])
        cached = self.run_fresh(root, 'cached', results, histories, FRESH_PRICE_PATH, env)
        self.assertNotIn('lab.data.putcall', cached['loaded'])  # served from the cache: not loaded
        self.assertNotIn('refused', cached)
        self.assertEqual(cached['identity'], downloaded['identity'])
        files = {Path(f).resolve() for f in downloaded['ran'] if Path(f).is_absolute()}
        ran = {f.relative_to(root).as_posix() for f in files if f.is_relative_to(root / 'lab')}
        self.assertIn('lab/data/putcall.py', ran)  # the CBOE fetch ran it
        self.assertLessEqual(ran, set(study.CODE_CLOSURE))
        # Everything else runs. Not here: the Alpaca fallback (lab.trading.safety) and the receipts' NYSE calendar check, which
        # reads rows from 2025 on (this panel ends in 2017), with its package; all stay pinned in DATA_LAZY.
        self.assertEqual(set(study.CODE_CLOSURE) - ran,
                         {'lab/trading/safety.py', 'lab/calendars/__init__.py', 'lab/calendars/nyse.py'})
        for out in (downloaded, cached):
            self.assertLessEqual(set(out['loaded']), {study.module_name(rel) for rel in study.CODE_CLOSURE})
            for name, loaded in out['loaded'].items():
                self.assertEqual([Path(f).resolve() for f in loaded],
                                 [root / rel for rel in study.CODE_CLOSURE if study.module_name(rel) == name])
        manifest = json.loads((results / f'{LO}.dev-manifest.json').read_text())
        self.assertEqual(set(manifest['code']), set(study.PINNED_FILES))  # nothing outside the pin was loaded


class Family(TempResults):
    def test_family_dsr_pools_the_named_experiments_distinct_trials(self):
        rows = [{'experiment': 'etf-sma-trend', 'config': {'w': 1}, 'sr_per_period': 0.01},
                {'experiment': 'etf-sma-trend', 'config': {'w': 2}, 'sr_per_period': 0.02},
                {'experiment': 'etf-tsmom', 'config': {'l': 1}, 'sr_per_period': None},  # a study diagnostic row
                {'experiment': 'etf-tsmom', 'config': {'l': 2}, 'sr_per_period': 0.03},
                {'experiment': 'halloween', 'config': {}, 'sr_per_period': 0.5}]  # not in the family
        (self.results / 'trials.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        r = pd.Series(np.random.default_rng(0).normal(0.0005, 0.01, 1500), index=pd.bdate_range('2010-01-01', periods=1500))
        out = family.family_dsr(r, ('etf-sma-trend', 'etf-tsmom'))
        self.assertEqual(out['trials'], 4)  # the None diagnostic row still counts in N (#2113)
        self.assertEqual(out['trials_by_experiment'], {'etf-sma-trend': 2, 'etf-tsmom': 2})
        self.assertAlmostEqual(out['dsr'], round(metrics.dsr(r, [0.01, 0.02, None, 0.03]), 4))
        self.assertAlmostEqual(out['expected_max_sr_per_period'],
                               round(metrics.expected_max_sr([0.01, 0.02, None, 0.03]), 6))
        self.assertLess(out['dsr'], metrics.dsr(r, [0.01, 0.02, 0.03]))  # N 4, not 3: a lower DSR
        self.assertLess(out['dsr'], family.family_dsr(r, ('etf-sma-trend',))['dsr'] + 1e-12)

    def test_the_ledger_snapshot_is_the_rows_the_family_dsr_read(self):
        rows = [{'experiment': 'etf-tsmom', 'config': {'l': 1}, 'sr_per_period': 0.03},
                {'experiment': 'etf-sma-trend', 'config': {'w': 1}, 'sr_per_period': 0.01},
                {'experiment': 'halloween', 'config': {}, 'sr_per_period': 0.5},
                {'experiment': 'etf-tsmom', 'config': {'l': 2}, 'sr_per_period': None},
                {'experiment': 'etf-sma-trend', 'config': {'w': 2}, 'sr_per_period': 0.02}]
        (self.results / 'trials.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        r = pd.Series(np.random.default_rng(1).normal(0.0004, 0.01, 1500), index=pd.bdate_range('2010-01-01', periods=1500))
        names = ('etf-sma-trend', 'etf-tsmom')
        ledger = family.family_dsr(r, names)['ledger']
        self.assertEqual([e[:3] for e in ledger['rows']], [[1, 'etf-sma-trend', 0.01], [4, 'etf-sma-trend', 0.02],
                                                            [0, 'etf-tsmom', 0.03], [3, 'etf-tsmom', None]])
        self.assertEqual((ledger['distinct_rows'], ledger['n']), (4, 4))
        self.assertEqual(ledger['sha256'], family._sha256([[i, rows[i]] for i in (1, 4, 0, 3)]))
        for name in names:  # each experiment's rows are exactly what registry.trial_rows counts
            self.assertEqual([rows[e[0]] for e in ledger['rows'] if e[1] == name], registry.trial_rows(name))
        self.assertEqual(family.family_srs(names), {'etf-sma-trend': [0.01, 0.02], 'etf-tsmom': [0.03, None]})


class Cpcv(unittest.TestCase):
    def test_splits_paths_purge_and_embargo(self):
        n = 1000
        splits, path_ids, n_paths = study.cpcv_splits(n, 10, 2, 5, 21)
        self.assertEqual((len(splits), n_paths, path_ids.shape), (45, 9, (45, 2)))
        for f in range(10):  # each fold is tested once on each of the 9 paths
            ids = sorted(path_ids[s, j] for s in range(45) for j in range(2) if splits[s][1][j][0] == f * 100)
            self.assertEqual(ids, list(range(9)))
        train, tests = splits[0]  # folds 0 and 1 tested: one block [0, 200)
        self.assertEqual(train[0], 200 + 5 + 21)
        train, tests = splits[math.comb(10, 2) - 1]  # folds 8 and 9: block [800, 1000)
        self.assertEqual(train[-1], 800 - 5 - 1)
        train, tests = next(sp for sp in splits if sp[1][0][0] == 300 and sp[1][1][0] == 600)  # folds 3 and 6
        held = set(train)
        self.assertTrue({294, 426, 594, 726} <= held and not {295, 299, 400, 425, 595, 599, 700, 725} & held)
        for train, tests in splits:
            self.assertFalse(set(train) & set(np.concatenate(tests)))
        with self.assertRaises(ValueError):
            study.cpcv_splits(200, 10, 2, 5, 21)  # folds of 20 rows cannot hold the purge and embargo

    def test_pbo_reads_the_grid_only(self):
        idx = pd.bdate_range('2010-01-01', periods=1200)
        rng = np.random.default_rng(4)
        grid = {k: pd.Series(rng.normal(mu, 0.01, len(idx)), index=idx) for k, mu in (('a', 0.001), ('b', 0.0), ('c', -0.001))}
        out = study.pbo(grid)
        self.assertEqual(out['configs'], 3)
        self.assertLess(out['pbo'], 0.5)  # a dominant config is rarely below the median out of sample
        self.assertEqual(sum(out['selected_counts'].values()), 45)
        self.assertTrue(math.isfinite(out['path_sharpe_median']))


if __name__ == '__main__':
    unittest.main()
