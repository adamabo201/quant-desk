"""A holdout look is refused before any data loads when the row is already closed (#3621, #3608), and develop refuses
an infinite return before it writes a trial row (#3601).

``registry.holdout_refusal``: a results file with a saved ``verdict`` and no ``holdout`` (#3608), or a selected
configuration that misses its develop bar (``dev_bar_check``, #3621), refuses the look; ``--force`` lifts neither and
nothing is written. ``lab holdout all`` lists such rows as skipped. ``registry.late_dev_bar`` warns (never refuses)
when a develop-bar key sits over a looked-at holdout whose saved verdict it contradicts. The synthetic cases write only
to temp dirs; ``Golden`` reads the repo and writes nothing.
"""
import io
import json
import os
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab import __main__ as cli
from lab.research import metrics, registry
from tests.research.test_registry_dsr_hac import ar1
from tests.research.test_registry_tightening import TempLab, experiment

NEW = '2026-11-24'
GRID = {'window': [1, 2, 3, 4, 5]}
EXCESS = 'min_dev_excess_over_cash'


class Looked(Exception):
    """Raised by the patched price read: the holdout got past every refusal and started to load data."""


def state(dsr=0.95, **extra):
    return {'experiment': 'fresh', 'strategy': 'guard_fixture', 'hypothesis': 'offline fixture', 'universe': ['SPY'],
            'benchmark': 'SPY', 'trials': 5, 'selected': {'window': 1}, 'dev_dsr': dsr,
            'dev_stats': {'cagr': 0.06, 'sharpe': 0.9}, 'dev_excess': {'rf_mean': 0.04}, 'dev_benchmark': {'sharpe': 0.6},
            'dev_lookahead': {'status': 'pass'}, **extra}


class Holdout(TempLab):
    def look(self, exp, st, force=False):
        """Save ``st``, ask for the holdout; return the refusal message, or None when it reached the data."""
        registry._save_state(exp.name, st)
        with patch.object(registry.Experiment, 'load', return_value=exp), \
             patch.object(registry, '_require_gate'), \
             patch.object(registry.Experiment, 'prices', side_effect=Looked), \
             patch.dict(os.environ, HOLDOUT_REVIEW='#3621'):
            try:
                registry.holdout(exp.name, force)
            except Looked:
                return None
            except SystemExit as e:
                return str(e)
        raise AssertionError('holdout returned without loading data')

    def assert_refused(self, exp, st, pattern):
        before = json.dumps(st, indent=1, default=str) + '\n'
        for force in (False, True):
            with self.subTest(force=force):
                self.assertRegex(self.look(exp, st, force) or '', pattern)
                self.assertEqual(registry._state_path(exp.name).read_text(), before)  # nothing written
                self.assertFalse(registry.TRIALS.exists())

    def test_below_the_dsr_bar_is_refused_and_at_or_above_it_looks(self):
        exp = experiment('fresh')
        self.assert_refused(exp, state(dsr=0.89), r'fresh: holdout refused.*missed its develop bar: dev DSR 0\.89 '
                                                  r'vs 0\.9.*#3621')
        for dsr in (0.90, 0.97):
            with self.subTest(dsr=dsr):
                self.assertIsNone(self.look(exp, state(dsr=dsr)))

    def test_a_missed_report_bar_is_refused_and_a_met_one_looks(self):
        exp = experiment('fresh', registered=NEW, grid=GRID, promotion={EXCESS: 0.03})  # +2%/yr over T-bills
        self.assert_refused(exp, state(), r'missed its develop bar: dev CAGR over T-bills \+2\.00%/yr.*#3621')
        exp = experiment('fresh', registered=NEW, grid=GRID, promotion={EXCESS: 0.01})
        self.assertIsNone(self.look(exp, state()))

    def test_a_dsr_that_is_not_a_number_is_refused_never_raised(self):
        exp = experiment('fresh')
        for dsr in (None, 'high', True, float('nan')):
            with self.subTest(dsr=dsr):
                self.assertRegex(self.look(exp, state(dsr=dsr)), r'holdout refused.*#3621')
        st = state()
        del st['trials']  # dev_bar_check reads it: a state it cannot score is a miss
        self.assertRegex(self.look(exp, st), r'develop bar cannot be scored \(KeyError.*#3621')

    def test_a_saved_verdict_without_a_holdout_is_refused_even_above_the_bar(self):
        exp = experiment('fresh')
        st = state(dsr=0.99, verdict='FAIL', reasons=['dev CAGR over cash under its bar (QUEUE row 29)'])
        self.assert_refused(exp, st, r"verdict 'FAIL' \(dev CAGR over cash under its bar \(QUEUE row 29\)\) with no "
                                     r'holdout.*new pre-registered experiment \(#3608\)')

    def test_a_row_already_looked_at_is_left_to_the_second_look_rules(self):
        """Research review of #3629: a re-developed DSR below the bar must not block the data-fix re-look that saves
        its FAIL (the end-to-end case: test_registry_guards)."""
        exp = experiment('fresh')
        for saved in ('PASS', 'FAIL'):
            with self.subTest(saved=saved):
                st = state(dsr=0.5, verdict=saved, holdout={'at': 'then', 'looks': 1})
                self.assertIsNone(registry.holdout_refusal(exp, st))
                self.assertRegex(self.look(exp, st), r'holdout already evaluated at then')  # same DATA_VERSION

    def test_holdout_all_lists_refused_rows_as_skipped_and_never_asks_the_registry(self):
        states = {'looked': state(holdout={'at': 'then'}, verdict='FAIL'), 'closed': state(verdict='FAIL'),
                  'below': state(dsr=0.5), 'fresh': state(), 'undeveloped': {}}
        for name, st in states.items():
            if st:
                registry._save_state(name, st)
        asked, err = [], io.StringIO()

        def fake_holdout(name, force=False, **_):
            asked.append(name)
            raise SystemExit(f'{name}: stub')

        with patch.object(registry, 'list_experiments', return_value=list(states)), \
             patch.object(registry.Experiment, 'load', side_effect=lambda name: experiment(name)), \
             patch.object(registry, 'holdout', side_effect=fake_holdout), redirect_stderr(err):
            cli.main(['holdout', 'all'])
        self.assertEqual(asked, ['fresh', 'undeveloped'])
        out = err.getvalue()
        self.assertRegex(out, r'looked +skipped: holdout already looked at')
        self.assertRegex(out, r'closed +skipped: .*verdict .FAIL.*#3608')
        self.assertRegex(out, r'below +skipped: .*missed its develop bar.*#3621')


class LateDevBar(TempLab):
    def warnings(self, verdict, holdout=True, promotion=None):
        exp = experiment('fresh', registered=NEW, grid=GRID, promotion={EXCESS: 0.03} if promotion is None else promotion)
        extra = {'holdout': {'at': 'then', 'looks': 1}} if holdout else {}
        registry._save_state('fresh', state(verdict=verdict, **extra))
        return registry.gate_warnings(exp)

    def test_a_key_the_saved_verdict_contradicts_is_a_warning(self):
        self.assertEqual(len(w := self.warnings('PASS')), 1)
        self.assertRegex(w[0], r"min_dev_excess_over_cash missed over a holdout already looked at \(the key added, or develop re-run, after "
                             r"the look\).*saved verdict 'PASS' stands.*#3621")

    def test_no_warning_when_the_board_and_the_saved_verdict_agree(self):
        self.assertEqual(self.warnings('FAIL'), [])  # already FAIL
        self.assertEqual(self.warnings('PASS', promotion={EXCESS: 0.01}), [])  # bar met
        self.assertEqual(self.warnings('PASS', promotion={}), [])  # no key
        self.assertEqual(self.warnings(None, holdout=False), [])  # no look: the refusal's case, not this one

    def test_an_unreadable_state_gives_no_warning_never_an_error(self):
        exp = experiment('fresh', registered=NEW, grid=GRID, promotion={EXCESS: 0.03})
        with patch.object(registry, 'load_state', side_effect=ValueError('corrupt')):
            self.assertEqual(registry.gate_warnings(exp), [])


class InfiniteReturn(TempLab):
    def setUp(self):
        super().setUp()
        self.net = ar1(0.5, n=130, mean=0.002, sd=0.01, seed=8)
        self.net.index = pd.bdate_range('2020-01-01', '2020-06-30')
        self.net.iloc[60] = np.inf
        self.prices = {f: pd.DataFrame({'SPY': np.linspace(100, 120, len(self.net))}, index=self.net.index)
                       for f in ('open', 'high', 'low', 'close', 'volume')}
        self.rf = pd.Series(0.0, index=pd.date_range('2019-12-01', '2020-08-31'))

    def test_develop_refuses_it_before_any_trial_row_or_results_file(self):
        for exp in (experiment('new', registered=NEW), experiment('old')):  # the HAC path (ADR 0042 F) and before it
            with self.subTest(exp.name), \
                 patch.object(registry.Experiment, 'load', return_value=exp), \
                 patch.object(registry.Experiment, 'prices', return_value=self.prices), \
                 patch.object(registry, '_require_gate'), \
                 patch.dict(registry.EXECUTION, guard_fixture='close'), \
                 patch.object(registry, 'simulate', return_value=SimpleNamespace(net=self.net, daily=None)):
                with self.assertRaisesRegex(SystemExit, rf'{exp.name}: not developed \(#3601\).*1 infinite return'):
                    registry.develop(exp.name, rf=self.rf)
                self.assertFalse(registry.TRIALS.exists())
                self.assertFalse(registry._state_path(exp.name).exists())

    def test_effective_n_says_why_and_finite_series_are_unchanged(self):
        with self.assertRaisesRegex(ValueError, r'effective_n: 1 of 130 returns are infinite.*#3601'):
            metrics.effective_n(self.net)
        with self.assertRaisesRegex(ValueError, r'effective_n: 1 of 19 returns are infinite'):  # under 20 rows too
            metrics.effective_n(self.net.iloc[50:69])
        finite = self.net.replace(np.inf, 0.0)
        self.assertEqual(metrics.effective_n(finite)['n'], 130)
        self.assertEqual(metrics.effective_n(finite.iloc[:19])['n_eff'], 19.0)  # under 20 finite rows: as before


class Golden(TestCase):
    """Every committed backtest toml: the refusal never raises, never refuses a row the board shows awaiting its look
    (DEVELOPED), and refuses every developed row the board shows FAIL with no holdout; no committed toml gets the new
    warning. ``verdict`` and ``board_verdict`` are untouched (their golden tests: test_registry_dev_report_bars)."""

    def test_the_refusal_matches_the_board_for_every_committed_toml(self):
        refused, open_ = [], []
        for name in registry.list_experiments():
            exp = registry.Experiment.load(name)
            if exp.kind != 'backtest':
                continue
            with self.subTest(name):
                self.assertEqual(registry.late_dev_bar(exp), [])
                st = registry.load_state(name)
                if 'selected' not in st:
                    continue
                if st.get('holdout'):  # left to the second-look rules
                    self.assertIsNone(registry.holdout_refusal(exp, st))
                    continue
                why = registry.holdout_refusal(exp, st)
                shown = registry.board_verdict(exp, st)[0]
                self.assertEqual(shown, 'FAIL' if why else 'DEVELOPED')
                (refused if why else open_).append(name)
        self.assertGreaterEqual(len(refused), 60)  # 49 below the develop bar and 16 saved FAILs on 2026-11-24, 2 in both
        self.assertGreater(len(open_), 5)
