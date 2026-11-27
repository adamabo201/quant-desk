"""#360: an experiment stopped at the develop bar shows FAIL, not DEVELOPED; nothing else changes.

The synthetic cases write only to a temp dir. The repo-data case reads the real lab/results and proves it wrote
nothing there, and that only develop-bar rows changed (so the PASS/INCUBATE sets lab.trading.live trades are the same).
"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.research import registry
from lab.desk import alphas

BAR = registry.DEFAULT_PROMOTION['min_dsr']
PASSING_HOLDOUT = {'looks': 1, 'stress': {'sharpe': 1.0, 't_stat': 3.0, 'max_dd': -0.1, 'days': 500,
                                          'alpha_t': 3.0, 'beta': 0.1}}


def _digest(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*')) if p.is_file()}


def _saved(exp, state):
    """The leaderboard's verdict before #360: the saved one, else DEVELOPED."""
    return state.get('verdict', 'DEVELOPED'), state.get('reasons', []), {}


class Synthetic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.results = Path(tmp.name)
        for name, value in [('RESULTS', self.results), ('TRIALS', self.results / 'trials.jsonl')]:
            patcher = patch.object(registry, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.exp = self.experiment()
        for patcher in [patch.object(registry, 'list_experiments', return_value=['synthetic']),
                        patch.object(registry.Experiment, 'load', side_effect=lambda name: self.exp)]:
            patcher.start()
            self.addCleanup(patcher.stop)
        registry.TRIALS.write_text('{"experiment": "synthetic", "sr_per_period": 0.01}\n')

    @staticmethod
    def experiment(**promotion):
        return registry.Experiment(
            name='synthetic', hypothesis='offline fixture', strategy='guard_fixture', universe=['SPY'],
            benchmark='SPY', dev=('2020-01-01', '2020-12-31'), holdout=('2021-01-01', None),
            promotion={**registry.DEFAULT_PROMOTION, **promotion})

    def state(self, dev_dsr, **extra):
        return {'experiment': 'synthetic', 'strategy': 'guard_fixture', 'hypothesis': 'offline fixture',
                'universe': ['SPY'], 'benchmark': 'SPY', 'holdout_window': ['2021-01-01', None],
                'trials': 4, 'selected': {'z': 0.0}, 'dev_dsr': dev_dsr,
                'dev_stats': {'sharpe': -0.15, 'cagr': -0.28}, **extra}

    def row(self, state):
        registry._save_state('synthetic', state)
        before = _digest(self.results)
        board = registry.leaderboard(write=False)
        self.assertEqual(_digest(self.results), before)  # derived only: no results file is written
        # Compared as canonical JSON, so a NaN DSR (NaN != NaN) compares equal to itself.
        self.assertEqual(json.dumps(registry.load_state('synthetic'), sort_keys=True),
                         json.dumps(json.loads(json.dumps(state, default=str)), sort_keys=True))
        [row] = board['experiments']
        return row

    def test_below_the_bar_without_a_holdout_is_fail_develop_bar(self):
        row = self.row(self.state(0.1608))
        self.assertEqual(row['verdict'], 'FAIL')
        self.assertEqual(row['verdict_reason'], registry.DEVELOP_BAR)
        self.assertEqual(row['verdict_reason'], 'develop bar')
        self.assertEqual((row['dev_dsr'], row['dev_bar']), (0.1608, BAR))
        self.assertEqual(row['reasons'][0], f'dev DSR 0.16 vs {BAR} (4 trials)')
        self.assertTrue(row['reasons'][1].startswith('develop bar: '), row['reasons'])
        self.assertIn('holdout not run', row['reasons'][1])
        self.assertIsNone(row['holdout_sharpe'])
        self.assertEqual(alphas.stage(row, set()), 'fail')  # the terminal's stage: failed, not awaiting a holdout

    def test_at_or_above_the_bar_without_a_holdout_stays_developed(self):
        for dsr in (BAR, 0.95):
            with self.subTest(dev_dsr=dsr):
                row = self.row(self.state(dsr))
                self.assertEqual((row['verdict'], row['reasons']), ('DEVELOPED', []))
                self.assertNotIn('verdict_reason', row)
                self.assertNotIn('dev_bar', row)
                self.assertEqual(alphas.stage(row, set()), 'holdout')

    def test_a_holdout_keeps_its_verdict_logic(self):
        holdout = {'looks': 1, 'stress': {'sharpe': 0.5, 't_stat': 1.2, 'max_dd': -0.1, 'days': 300}}
        cases = [('FAIL', ['dev DSR 0.16 vs 0.9 (4 trials)']), ('PASS', ['all checks']),
                 ('INCUBATE', ['holdout alpha t 0.7 vs 1.0']), (None, None)]
        for dsr in (0.1608, 0.95):
            for saved, reasons in cases:
                with self.subTest(dev_dsr=dsr, saved=saved):
                    extra = {'holdout': holdout} | ({'verdict': saved, 'reasons': reasons} if saved else {})
                    state = self.state(dsr, **extra)
                    row = self.row(state)
                    self.assertEqual((row['verdict'], row['reasons']), _saved(self.exp, state)[:2])
                    self.assertNotIn('verdict_reason', row)
                    self.assertEqual(row['holdout_sharpe'], 0.5)

    def test_a_saved_verdict_without_a_holdout_is_left_alone(self):
        state = self.state(0.1, verdict='PASS', reasons=['saved'])
        self.assertEqual(registry.board_verdict(self.exp, state), ('PASS', ['saved'], {}))

    def test_a_dsr_that_is_not_a_number_is_left_as_saved(self):
        for dsr in (None, '0.1', True):
            with self.subTest(dev_dsr=dsr):
                self.assertEqual(self.row(self.state(dsr))['verdict'], 'DEVELOPED')

    def test_a_nan_dsr_shows_fail_as_the_gate_would(self):
        """NaN is a float, not a missing value: it fails the gate's >= comparison, so the board shows FAIL, and the
        gate itself FAILs it on the same reason line even with a holdout that clears every other check."""
        nan = float('nan')
        row = self.row(self.state(nan))
        self.assertEqual((row['verdict'], row.get('verdict_reason'), row.get('dev_bar')), ('FAIL', 'develop bar', BAR))
        self.assertEqual(row['reasons'][0], f'dev DSR nan vs {BAR} (4 trials)')
        self.assertEqual(alphas.stage(row, set()), 'fail')
        self.assertEqual(registry.verdict(self.exp, self.state(nan, holdout=PASSING_HOLDOUT)),
                         ('FAIL', [row['reasons'][0]]))
        # Infinite DSRs follow the same comparison: +inf clears the bar, -inf does not.
        self.assertEqual(self.row(self.state(float('inf')))['verdict'], 'DEVELOPED')
        self.assertEqual(self.row(self.state(float('-inf')))['verdict'], 'FAIL')

    def test_the_bar_is_the_experiments_own_gate_bar(self):
        # A toml may only raise its bar (#623, #516), so the experiment's own bar here is above the default 0.90:
        # a DSR of 0.93 clears the default but not this experiment's bar.
        self.exp = self.experiment(min_dsr=0.95)
        self.assertEqual(self.row(self.state(0.96))['verdict'], 'DEVELOPED')
        row = self.row(self.state(0.93))
        self.assertEqual((row['verdict'], row['dev_bar']), ('FAIL', 0.95))
        # The same check, and the same reason line, as the holdout gate's first check.
        gate, gate_reasons = registry.verdict(self.exp, self.state(0.93, holdout=PASSING_HOLDOUT))
        self.assertEqual((gate, gate_reasons), ('FAIL', [row['reasons'][0]]))
        self.assertEqual(registry.verdict(self.exp, self.state(0.96, holdout=PASSING_HOLDOUT))[0], 'PASS')
        # A bar below the default is refused, not used: the board shows ERROR (tests/research/test_registry_tightening.py).
        self.exp = self.experiment(min_dsr=0.5)
        self.assertEqual(self.row(self.state(0.6))['verdict'], 'ERROR')

    def test_leaderboard_still_writes_by_default(self):
        registry._save_state('synthetic', self.state(0.1608))
        board = registry.leaderboard()
        saved = json.loads((self.results / 'leaderboard.json').read_text())
        self.assertEqual(saved['experiments'], json.loads(json.dumps(board['experiments'], default=str)))


class RepoData(unittest.TestCase):
    """The registry on the repo's own lab/results: only develop-bar experiments change, and only to FAIL."""

    def test_only_develop_bar_experiments_change_and_trading_sets_are_identical(self):
        before = _digest(registry.RESULTS)
        with patch.object(registry, 'board_verdict', _saved):
            old = registry.leaderboard(write=False)
        new = registry.leaderboard(write=False)
        self.assertEqual(_digest(registry.RESULTS), before)  # no results file written, trials.jsonl included

        old_rows = {r['experiment']: r for r in old['experiments']}
        new_rows = {r['experiment']: r for r in new['experiments']}
        self.assertEqual(old_rows.keys(), new_rows.keys())
        self.assertEqual(old['total_trials'], new['total_trials'])

        expected = set()  # computed independently of board_verdict
        for name in registry.list_experiments():
            try:
                exp = registry.Experiment.load(name)
            except Exception:
                continue
            state = registry.load_state(name) if exp.kind == 'backtest' else {}
            dsr = state.get('dev_dsr')
            if (state and not state.get('holdout') and 'verdict' not in state
                    and type(dsr) in (int, float) and not dsr >= exp.promotion['min_dsr']):  # NaN fails too
                expected.add(name)
        changed = {name for name in new_rows if new_rows[name] != old_rows[name]}
        self.assertEqual(changed, expected)
        for name in changed:
            o, n = old_rows[name], new_rows[name]
            self.assertEqual((o['verdict'], n['verdict'], n['verdict_reason']), ('DEVELOPED', 'FAIL', 'develop bar'))
            drop = ('verdict', 'reasons', 'verdict_reason', 'dev_bar')
            self.assertEqual({k: v for k, v in n.items() if k not in drop}, {k: v for k, v in o.items() if k not in drop})

        tradeable = lambda rows: {n: r['verdict'] for n, r in rows.items() if r.get('verdict') in ('PASS', 'INCUBATE')}
        self.assertEqual(tradeable(new_rows), tradeable(old_rows))
        # lab.trading.live.passing reads the saved state files, which are untouched; they agree with the board.
        saved = {n: registry.load_state(n).get('verdict') for n in registry.list_experiments()}
        backtests = {n for n, r in new_rows.items() if 'kind' not in r}
        self.assertEqual({n: v for n, v in saved.items() if n in backtests and v in ('PASS', 'INCUBATE')},
                         {n: v for n, v in tradeable(new_rows).items() if n in backtests})

        # #360's case: crypto-weekend-reversal failed the develop bar (DSR 0.16 < 0.90); its holdout was never run.
        cwr = registry.load_state('crypto-weekend-reversal')
        if cwr and not cwr.get('holdout'):
            self.assertIn('crypto-weekend-reversal', changed)


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
