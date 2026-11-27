"""The April 2027 decision table (lab/research/studies/april_decision_table.py, #2799, ADR 0041).

Known answers on synthetic series: the normal model reproduces the forward plan's arithmetic (66% / 50%, a ratio of
about 1.3, about 1,900 sessions); a bootstrap of independent normal steps agrees with the normal model; drawdown limits
loosen with time; a rewritten equity series is refused. Then the pin: the tables in ADR 0041 are exactly what the
script prints from the committed results file, so the document cannot drift from the code."""
import json
import math
import re
import tempfile
import unittest
from pathlib import Path

import numpy as np

from lab.research.studies import april_decision_table as e4

VOL = 0.073


def synthetic(steps: int = 4000, seed: int = 1) -> dict:
    """A base of independent normal 5-session returns at VOL, Sharpe zero; long, so its sample autocorrelation is
    negligible and the bootstrap should match the normal model."""
    sd = VOL * math.sqrt(5 / 252)
    return {'returns': np.random.default_rng(seed).normal(0.0, sd, steps), 'step': 5, 'vol': VOL, 'sharpe': 0.97,
            'max_dd': -0.085, 'start': '2018-01-02', 'end': '2026-09-24'}


class NormalModel(unittest.TestCase):
    def test_forward_plan_arithmetic(self):
        edge, none = e4.normal_bands(0.6, VOL), e4.normal_bands(0.0, VOL)
        self.assertAlmostEqual(sum(edge), 1.0, places=12)
        positive = sum(edge[2:])
        self.assertAlmostEqual(positive, 0.664, places=3)          # Phi(0.6 / sqrt(2))
        self.assertAlmostEqual(sum(none[2:]), 0.5, places=12)
        self.assertAlmostEqual(positive / 0.5, 1.33, places=2)

    def test_sessions_needed_and_standard_error(self):
        t = e4.table(synthetic())
        self.assertAlmostEqual(t['se_sharpe'], math.sqrt(2), places=12)
        self.assertTrue(1850 < t['min_trl'] < 1950, t['min_trl'])

    def test_posterior(self):
        self.assertEqual(e4.posterior(0.5, 1.0), 0.5)
        self.assertAlmostEqual(e4.posterior(0.5, 2.0), 2 / 3)
        self.assertAlmostEqual(e4.posterior(0.25, 3.0), 0.5)


class Bootstrap(unittest.TestCase):
    def test_agrees_with_normal_on_independent_steps(self):
        base = synthetic()
        for sharpe in (0.0, 0.6):
            boot = e4.bootstrap_bands(e4.paths(base, sharpe))
            norm = e4.normal_bands(sharpe, base['returns'].std(ddof=1) * math.sqrt(252 / 5))
            self.assertAlmostEqual(sum(boot), 1.0, places=12)
            for b, n in zip(boot, norm):
                self.assertLess(abs(b - n), 0.025, (sharpe, boot, norm))

    def test_shift_hits_the_target_sharpe(self):
        base = synthetic()
        sim = e4.paths(base, 0.6)
        ann = sim.mean() / base['returns'].std(ddof=1) * math.sqrt(252 / 5)
        self.assertAlmostEqual(ann, 0.6, delta=0.05)

    def test_seeded(self):
        base = synthetic()
        np.testing.assert_array_equal(e4.paths(base, 0.6, reps=50), e4.paths(base, 0.6, reps=50))

    def test_drawdown_limits_loosen_with_time(self):
        t = e4.table(synthetic())
        l99 = [lim['l99'] for lim in t['limits']]
        self.assertEqual(l99, sorted(l99, reverse=True))
        self.assertTrue(all(lim['l99'] < lim['l95'] < 0 for lim in t['limits']))
        self.assertLess(t['crossed']['edge99'], t['crossed']['edge95'])

    def test_drawdowns_known_path(self):
        dd = e4.drawdowns(np.array([[0.1, -0.5, 0.2, 0.0]]))
        np.testing.assert_allclose(dd[0], [0.0, -0.5, -0.5, -0.5])


class Inputs(unittest.TestCase):
    def write(self, equity: list, days: int = 2194) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'r.json'
        stress = {'days': days, 'vol': VOL, 'sharpe': 0.9, 'max_dd': -0.08, 'start': 'a', 'end': 'b'}
        path.write_text(json.dumps({'holdout': {'stress': stress, 'equity': equity}}), encoding='utf-8')
        return path

    def test_refuses_another_series(self):
        eq = [['2018-01-02', 1.0], ['2018-01-09', 1.01], ['2018-01-16', 1.02]]
        path = self.write(eq)
        self.assertEqual(len(e4.load(path, pin=e4.equity_hash(eq))['returns']), 1)  # the short last step is dropped
        with self.assertRaises(SystemExit):
            e4.load(path, pin=e4.equity_hash(eq[:2]))

    def test_full_last_step_kept(self):
        eq = [['2018-01-02', 1.0], ['2018-01-09', 1.01], ['2018-01-16', 1.02]]
        self.assertEqual(len(e4.load(self.write(eq, days=2001), pin=None)['returns']), 2)


class Pinned(unittest.TestCase):
    def test_adr_carries_exactly_what_the_script_prints(self):
        text = e4.ADR.read_text(encoding='utf-8')
        block = re.search(r'<!-- e4-table:start[^\n]*-->\n(.*?)\n<!-- e4-table:end -->', text, re.S)
        self.assertIsNotNone(block, 'ADR 0041 has no table block')
        self.assertEqual(block.group(1), e4.render(e4.table(e4.load())))

    def test_actions_follow_adr_0025(self):
        for (a, b), action in zip(e4._edges(), e4.ACTIONS):
            self.assertEqual(action, 'go' if a >= 0 else 'stop', (a, b))


if __name__ == '__main__':
    unittest.main()
