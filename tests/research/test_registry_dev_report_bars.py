"""ADR 0042 item B, part 1 (#3586): two optional ``[promotion]`` develop bars, ``min_dev_excess_over_cash`` and
``min_dev_sharpe_vs_benchmark``, for backtest tomls registered on or after ``registry.ADR_0042_FROM``.

``registry.dev_bar_check`` reads them from the saved ``dev_stats``, ``dev_excess`` and ``dev_benchmark`` blocks, so
``verdict`` and ``board_verdict`` apply the same rule; ``registry.gate_problems`` accepts them and refuses anything
else. They only tighten: a toml that sets one can FAIL where it would have passed, never the other way, and a missing
block or a NaN is a miss, never a pass and never an exception. No committed toml sets either, so every one scores as
before (``Golden``). The synthetic cases write only to temp dirs; ``Golden`` reads the repo and writes nothing.
"""
import copy
import itertools
import math
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import registry
from tests.research import test_registry_dsr_over_tbills as over_tbills
from tests.research.test_registry_tightening import TempLab, experiment

NEW, OLD = '2026-11-24', '2026-11-23'
GRID = {'window': [1, 2, 3, 4, 5]}  # five configurations: outside ADR 0042 C's small-grid rule
EXCESS, MARGIN = 'min_dev_excess_over_cash', 'min_dev_sharpe_vs_benchmark'
PASSING_HOLDOUT = {'looks': 1, 'stress': {'sharpe': 1.0, 't_stat': 3.0, 'max_dd': -0.1, 'days': 500,
                                          'alpha_t': 3.0, 'beta': 0.1}}
ALPHA_ONLY_HOLDOUT = {'looks': 1, 'stress': {'sharpe': 1.0, 't_stat': 3.0, 'max_dd': -0.1, 'days': 500,
                                             'alpha_t': 0.7, 'beta': 0.1}}  # INCUBATE on the default bars


def new(**promotion):
    return experiment('fresh', registered=NEW, grid=GRID, promotion=promotion)


def state(dsr=0.95, cagr=0.06, rf=0.04, sharpe=0.9, bench=0.6, **extra):
    """A developed state: by default the DSR clears 0.90, CAGR over T-bills is +2%/yr, the Sharpe margin is 0.3."""
    return {'experiment': 'fresh', 'strategy': 'guard_fixture', 'hypothesis': 'offline fixture',
            'universe': ['SPY'], 'benchmark': 'SPY', 'holdout_window': ['2020-07-01', None], 'trials': 5,
            'selected': {'window': 1}, 'dev_dsr': dsr, 'dev_dsr_basis': registry.OVER_TBILLS,
            'dev_stats': {'cagr': cagr, 'sharpe': sharpe},
            'dev_excess': {'rf_mean': rf, 'sharpe': -5.0},  # the over-T-bills Sharpe is not the margin's basis
            'dev_benchmark': {'sharpe': bench}, **extra}


def promotion_problems(exp):
    return [p for p in registry.gate_problems(exp) if p.startswith('[promotion]')]


class Gate(TempLab):
    def test_the_two_keys_are_accepted_and_a_non_number_is_refused(self):
        self.assertEqual(registry.DEV_REPORT_BARS, (EXCESS, MARGIN))
        for promotion in ({EXCESS: 0.01}, {MARGIN: 0.0}, {EXCESS: 0, MARGIN: 0.25}):
            with self.subTest(promotion):
                self.assertEqual(promotion_problems(new(**promotion)), [])
        for key in (EXCESS, MARGIN):
            for value in ('0.01', True, None, [0.01], float('nan')):
                with self.subTest(key=key, value=value):
                    [problem] = promotion_problems(new(**{key: value}))
                    self.assertIn('is not a number', problem)
            for value in (-0.01, -1, float('inf'), float('-inf')):
                with self.subTest(key=key, value=value):
                    [problem] = promotion_problems(new(**{key: value}))
                    self.assertIn('must be a finite number >= 0', problem)

    def test_an_older_undated_or_non_backtest_toml_that_sets_one_is_refused(self):
        for key in (EXCESS, MARGIN):
            for exp in (experiment('old', registered=OLD, grid=GRID, promotion={key: 0.01}),
                        experiment('undated', grid=GRID, promotion={key: 0.01}),
                        experiment('bad-date', registered='soon', grid=GRID, promotion={key: 0.01}),
                        experiment('study', registered=NEW, kind='kalshi_study', grid=GRID, promotion={key: 0.01}),
                        experiment('disc', registered=NEW, kind='discovery', live=False, grid=GRID,
                                   promotion={key: 0.01})):
                with self.subTest(key=key, name=exp.name):
                    [problem] = promotion_problems(exp)
                    self.assertIn(f'applies only to a backtest toml registered on or after {NEW}', problem)

    def test_a_refused_toml_loads_never_live_and_shows_error(self):
        self.toml('old', f'registered = "{OLD}"\n[promotion]\n{EXCESS} = 0.01\n', holdout='["2020-07-01"]')
        exp = registry.Experiment.load('old')
        self.assertIs(exp.live, False)
        self.assertTrue(any(EXCESS in p for p in exp.refused))
        with patch.object(registry, 'list_experiments', return_value=['old']):
            [row] = registry.leaderboard(write=False)['experiments']
        self.assertEqual(row['verdict'], 'ERROR')

    def test_an_unknown_key_is_still_refused_and_names_the_new_ones(self):
        [problem] = promotion_problems(new(min_dev_cagr=0.01))
        self.assertIn('is not a gate bar', problem)
        self.assertIn(EXCESS, problem)
        self.assertIn(MARGIN, problem)


class DevelopBar(unittest.TestCase):
    def assertAgree(self, exp, st, expected):
        """``board_verdict`` without a holdout, and ``verdict`` with a holdout that clears every other bar, give the
        same answer; a miss is never DEVELOPED."""
        board, reasons, extra = registry.board_verdict(exp, st)
        gate, gate_reasons = registry.verdict(exp, {**st, 'holdout': PASSING_HOLDOUT})
        if expected == 'FAIL':
            self.assertEqual((board, extra['verdict_reason'], gate), ('FAIL', registry.DEVELOP_BAR, 'FAIL'))
            self.assertEqual(gate_reasons, [reasons[0]])  # the same reason line, the gate's 'dsr' check
        else:
            self.assertEqual((board, reasons, extra, gate), ('DEVELOPED', [], {}, 'PASS'))
        return reasons

    def test_a_new_toml_that_misses_either_bar_is_a_develop_fail_and_one_that_meets_it_is_unchanged(self):
        plain = new()
        self.assertAgree(plain, state(), 'DEVELOPED')
        cases = [  # (promotion, state, expected)
            ({EXCESS: 0.01}, state(cagr=0.06, rf=0.04), 'DEVELOPED'),     # +2%/yr over T-bills vs +1%
            ({EXCESS: 0.03}, state(cagr=0.06, rf=0.04), 'FAIL'),          # +2%/yr vs +3%
            ({EXCESS: 0.0}, state(cagr=0.03, rf=0.04), 'FAIL'),           # below cash
            ({MARGIN: 0.0}, state(sharpe=0.9, bench=0.6), 'DEVELOPED'),
            ({MARGIN: 0.25}, state(sharpe=0.9, bench=0.6), 'DEVELOPED'),
            ({MARGIN: 0.4}, state(sharpe=0.9, bench=0.6), 'FAIL'),
            ({MARGIN: 0.0}, state(sharpe=0.5, bench=0.6), 'FAIL'),        # below the benchmark's Sharpe
            ({EXCESS: 0.01, MARGIN: 0.25}, state(), 'DEVELOPED'),
            ({EXCESS: 0.01, MARGIN: 0.4}, state(), 'FAIL'),
            ({EXCESS: 0.03, MARGIN: 0.25}, state(), 'FAIL'),
        ]
        for promotion, st, expected in cases:
            with self.subTest(promotion=promotion, expected=expected):
                exp = new(**promotion)
                self.assertEqual(promotion_problems(exp), [])
                reasons = self.assertAgree(exp, st, expected)
                if expected == 'DEVELOPED':  # the same answer as the toml without the field
                    self.assertEqual(registry.board_verdict(exp, st), registry.board_verdict(plain, st))
                    self.assertEqual(registry.verdict(exp, {**st, 'holdout': PASSING_HOLDOUT})[0],
                                     registry.verdict(plain, {**st, 'holdout': PASSING_HOLDOUT})[0])
                else:
                    self.assertNotIn('dev DSR', reasons[0])  # only the missed bar is named; the DSR cleared

    def test_units_cagr_less_the_mean_tbill_and_the_raw_sharpe_less_the_benchmarks(self):
        ok, line = registry.dev_bar_check(new(**{EXCESS: 0.015}), state(cagr=0.07, rf=0.05))
        self.assertTrue(ok)
        self.assertIn('dev CAGR over T-bills +2.00%/yr vs +1.50%', line)
        # The margin reads dev_stats.sharpe against dev_benchmark.sharpe (both raw); dev_excess.sharpe is -5 here.
        ok, line = registry.dev_bar_check(new(**{MARGIN: 0.2}), state(sharpe=0.9, bench=0.6))
        self.assertTrue(ok)
        self.assertIn('dev Sharpe 0.90 vs SPY 0.60 + 0.2', line)

    def test_a_missing_block_a_nan_or_a_bad_dsr_is_a_fail_never_a_pass_or_an_error(self):
        nan, inf = float('nan'), float('inf')
        broken = {
            EXCESS: [state(dev_excess=None), {k: v for k, v in state().items() if k != 'dev_excess'},
                     state(rf=None), state(rf=nan), state(cagr=nan), state(cagr=inf), state(cagr='0.06'),
                     state(dev_stats=[]), {k: v for k, v in state().items() if k != 'dev_stats'}],
            MARGIN: [{k: v for k, v in state().items() if k != 'dev_benchmark'}, state(dev_benchmark={}),
                     state(bench=None), state(bench=nan), state(sharpe=nan), state(sharpe=True),
                     state(dev_benchmark='SPY')],
        }
        for key, states in broken.items():
            for st in states:
                with self.subTest(key=key, state={k: st.get(k) for k in ('dev_stats', 'dev_excess', 'dev_benchmark')}):
                    exp = new(**{key: 0.0})
                    ok, line = registry.dev_bar_check(exp, st)
                    self.assertFalse(ok)
                    self.assertIn('not scored', line)
                    self.assertAgree(exp, st, 'FAIL')
        for dsr in (None, '0.95', True):  # a DSR that is not a number: a FAIL with the bars set
            with self.subTest(dev_dsr=dsr):
                exp, st = new(**{EXCESS: 0.0}), state(dsr=dsr)
                board, reasons, _ = registry.board_verdict(exp, st)
                self.assertEqual(board, 'FAIL')
                self.assertIn('is not a number', reasons[0])
                self.assertEqual(registry.verdict(exp, {**st, 'holdout': PASSING_HOLDOUT})[0], 'FAIL')
        bare = {k: v for k, v in state().items() if k != 'dev_dsr'}
        self.assertEqual(registry.board_verdict(new(**{MARGIN: 0.0}), bare)[0], 'FAIL')

    def test_a_missed_bar_beats_any_saved_verdict_and_a_saved_fail_keeps_its_reasons(self):
        """Precedence: the develop bar first. ``verdict`` FAILs a missed bar on its 'dsr' check, so INCUBATE and PASS
        are out of reach; the board shows FAIL 'develop bar' over any saved verdict or holdout that is not FAIL."""
        exp, miss = new(**{EXCESS: 0.05}), state()
        for holdout in (PASSING_HOLDOUT, ALPHA_ONLY_HOLDOUT):
            with self.subTest(holdout=holdout['stress']['alpha_t']):
                self.assertEqual(registry.verdict(exp, {**miss, 'holdout': holdout})[0], 'FAIL')
                self.assertEqual(registry.verdict(new(), {**miss, 'holdout': holdout})[0],
                                 'PASS' if holdout is PASSING_HOLDOUT else 'INCUBATE')
        for saved in ('PASS', 'INCUBATE', 'DEVELOPED', None):
            for holdout in (PASSING_HOLDOUT, None):
                if saved is None and holdout is None:
                    continue
                with self.subTest(saved=saved, holdout=bool(holdout)):
                    st = {**miss, **({'holdout': holdout} if holdout else {}),
                          **({'verdict': saved, 'reasons': ['saved']} if saved else {})}
                    board, reasons, extra = registry.board_verdict(exp, st)
                    self.assertEqual((board, extra['verdict_reason'], extra[EXCESS]), ('FAIL', registry.DEVELOP_BAR, 0.05))
                    self.assertIn('does not stand', reasons[1])
                    self.assertEqual(registry.board_verdict(new(), st)[0], saved or 'DEVELOPED')  # as before
        kept = {**miss, 'holdout': PASSING_HOLDOUT, 'verdict': 'FAIL', 'reasons': ['saved reason']}
        self.assertEqual(registry.board_verdict(exp, kept), ('FAIL', ['saved reason'], {}))
        met = {**state(), 'holdout': PASSING_HOLDOUT, 'verdict': 'PASS', 'reasons': ['saved']}
        self.assertEqual(registry.board_verdict(new(**{EXCESS: 0.01}), met), ('PASS', ['saved'], {}))

    def test_tighten_only_over_a_grid_of_states(self):
        """For every state and bar: with the field, the verdict and the board are never better than without it."""
        rank = {'PASS': 0, 'INCUBATE': 1, 'DEVELOPED': 1, 'FAIL': 2}
        values = [0.0, 0.01, 0.3, float('nan'), None]
        checked = 0
        for dsr, cagr, rf, sharpe, bench in itertools.product([0.5, 0.95, float('nan')], values, values, values, values):
            st = state(dsr=dsr, cagr=cagr, rf=rf, sharpe=sharpe, bench=bench)
            for promotion in ({EXCESS: 0.0}, {EXCESS: 0.02}, {MARGIN: 0.0}, {MARGIN: 0.1}, {EXCESS: 0.0, MARGIN: 0.0}):
                exp = new(**promotion)
                before = copy.deepcopy(st)
                for holdout in (PASSING_HOLDOUT, ALPHA_ONLY_HOLDOUT):
                    with_field = registry.verdict(exp, {**st, 'holdout': holdout})[0]
                    without = registry.verdict(new(), {**st, 'holdout': holdout})[0]
                    self.assertGreaterEqual(rank[with_field], rank[without], (promotion, st))
                if isinstance(dsr, float):
                    self.assertGreaterEqual(rank[registry.board_verdict(exp, st)[0]],
                                            rank[registry.board_verdict(new(), st)[0]])
                self.assertEqual(repr(st), repr(before))  # the state is read, never written (repr: NaN-safe)
                checked += 1
        self.assertGreater(checked, 3000)


class Develop(TempLab):
    """The blocks the bars read are the ones ``develop`` saves, on the units the bars state (the develop fixture of
    tests/research/test_registry_dsr_over_tbills.py, without re-running its tests)."""

    def setUp(self):
        super().setUp()
        self.net = over_tbills.long_biased()
        self.prices = {f: pd.DataFrame({'SPY': np.linspace(100, 120, len(self.net))}, index=self.net.index)
                       for f in ('open', 'high', 'low', 'close', 'volume')}

    develop = over_tbills.DevelopBasis.develop

    def test_develop_saves_the_blocks_and_the_bars_read_them(self):
        exp = experiment('fresh', registered=NEW, promotion={EXCESS: 0.0})
        st = self.develop(exp, rf=over_tbills.tbill())
        cagr, rf = st['dev_stats']['cagr'], st['dev_excess']['rf_mean']
        self.assertAlmostEqual(rf, 0.05, places=6)  # the mean yearly T-bill yield over the dev days
        self.assertTrue(0.02 < cagr - rf < 0.04)  # a mean of 3 bp a day: about +7.8%/yr, +2.8%/yr over 5% bills
        self.assertTrue(math.isfinite(st['dev_benchmark']['sharpe']))
        for promotion, ok in (({EXCESS: 0.02}, True), ({EXCESS: 0.04}, False),
                              ({MARGIN: 0.0}, st['dev_stats']['sharpe'] >= st['dev_benchmark']['sharpe'])):
            with self.subTest(promotion):
                report = registry.dev_report_bars(experiment('fresh', registered=NEW, promotion=promotion), st)
                self.assertEqual([cleared for cleared, _ in report], [ok])


class Golden(unittest.TestCase):
    """Every committed toml loads and passes the gate; each registered before ``ADR_0042_FROM`` (or undated) cannot
    set either key and scores exactly as before. A toml registered from that day may set them (their first real use),
    so the comparison leaves it out."""

    @staticmethod
    def old_dev_bar_check(exp, st):  # registry.dev_bar_check before #3586
        bar = exp.promotion['min_dsr']
        over = ' over T-bills' if st.get('dev_dsr_basis') == registry.OVER_TBILLS else ''
        return st['dev_dsr'] >= bar, f"dev DSR{over} {st['dev_dsr']:.2f} vs {bar} ({st['trials']} trials)"

    @classmethod
    def old_board_verdict(cls, exp, st):  # registry.board_verdict before #3586
        saved = st.get('verdict', 'DEVELOPED'), st.get('reasons', []), {}
        dsr = st.get('dev_dsr')
        if st.get('holdout') or 'verdict' in st or isinstance(dsr, bool) or not isinstance(dsr, (int, float)):
            return saved
        ok, reason = cls.old_dev_bar_check(exp, st)
        if ok:
            return saved
        return 'FAIL', [reason, f'{registry.DEVELOP_BAR}: stopped at development, holdout not run (pre-registered)'], {
            'verdict_reason': registry.DEVELOP_BAR, 'dev_bar': exp.promotion['min_dsr']}

    def test_every_committed_toml_loads_and_scores_as_before(self):
        names = registry.list_experiments()
        self.assertGreaterEqual(len(names), 177)
        scored = 0
        for name in names:
            exp = registry.Experiment.load(name)
            with self.subTest(name):
                self.assertEqual(registry.gate_problems(exp), [])
                if registry.adr_0042_applies(exp):
                    continue
                self.assertFalse(set(registry.DEV_REPORT_BARS) & set(exp.promotion))
                st = registry.load_state(name) if exp.kind == 'backtest' else {}
                if not st or 'dev_dsr' not in st:
                    continue
                self.assertEqual(registry.dev_report_bars(exp, st), [])
                self.assertEqual(registry.board_verdict(exp, st), self.old_board_verdict(exp, st))
                dsr = st['dev_dsr']
                if isinstance(dsr, (int, float)) and not isinstance(dsr, bool):
                    self.assertEqual(registry.dev_bar_check(exp, st), self.old_dev_bar_check(exp, st))
                if st.get('holdout'):
                    self.assertEqual(registry.verdict(exp, st), (st['verdict'], st['reasons']))
                scored += 1
        self.assertGreater(scored, 50)


if __name__ == '__main__':
    unittest.main()
