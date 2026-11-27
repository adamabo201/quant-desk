"""The analyst scorecard (``lab.analyst.scorecard``) on invented closed ideas: hit rate, alpha, excess over T-bills,
horizon decay, pillars, approved versus vetoed, and Brier on probability calls. Nothing is read from the desk."""
from __future__ import annotations

import json
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from lab.research import drift
from lab.analyst import scorecard as S


def idea(ret, alpha=None, days=5, vetoed=False, thesis='', status='closed', **kw):
    return {'symbol': 'X', 'side': 'long', 'status': status, 'return_pct': ret, 'alpha_pct': alpha, 'vetoed': vetoed,
            'thesis': thesis, 'entered_at': '2026-10-01T14:00:00Z', 'exited_at': f'2026-10-{1 + days:02d}T14:00:00Z', **kw}


class Scorecard(unittest.TestCase):
    def test_summary_numbers(self):
        ideas = [idea(2.0, 1.0, thesis='Pillar 4: drift'), idea(-1.0, -0.5, thesis='pillar 4'), idea(3.0, 2.0, vetoed=True),
                 idea(None), idea(5.0, status='exit unpriced')]
        out = S.build(ideas, drift.accrual([('2026-09-30', 0.036)]), {'rate': 0.036, 'as_of': '2026-09-30'})
        a = out['all']
        self.assertEqual((a['n'], a['hit_rate']), (3, round(2 / 3, 4)))
        self.assertEqual(a['status'], 'insufficient')
        self.assertAlmostEqual(a['return']['mean'], round(4 / 3, 4))
        cash = 0.036 * 100 * 5 / 365  # #2031: actual/365, lab.research.drift's accrual (alphas[].vs_tbills); was /360
        self.assertAlmostEqual(a['excess_tbill']['mean'], round(4 / 3 - cash, 4))
        self.assertEqual((out['tbill_rate'], out['tbill']['as_of']), (0.036, '2026-09-30'))
        self.assertIn('booked ideas only', out['population'])
        self.assertEqual((out['approved']['n'], out['vetoed']['n']), (2, 1))
        self.assertEqual(set(out['by_thesis']), {'pillar 4', 'unlabelled'})
        self.assertEqual(out['by_thesis']['pillar 4']['n'], 2)

    def test_horizon_decay(self):
        ideas = [idea(1, a, days=d) for d, a in ((1, 3.0), (2, 2.0), (6, 1.0), (12, 0.0), (20, -1.0))]
        out = S.build(ideas)['horizon_decay']
        self.assertEqual([b['bucket'] for b in out['buckets']], ['1-5d', '5-10d', '10-30d'])
        self.assertLess(out['alpha_slope_per_day'], 0)
        self.assertIsNone(S.build(ideas[:2])['horizon_decay']['alpha_slope_per_day'])

    def test_brier_on_probability_calls(self):
        ideas = [idea(1, probability=0.8, outcome=1), idea(-1, probability=0.3, outcome=1), idea(0.5, probability=0.5, outcome=0)]
        b = S.build(ideas)['brier']
        self.assertEqual(b['n'], 3)
        self.assertAlmostEqual(b['brier'], round((0.04 + 0.49 + 0.25) / 3, 5))
        self.assertEqual(b['directional'], 0.5)  # 0.5 calls no direction
        self.assertEqual(S.build([idea(1)])['brier']['n'], 0)

    def test_pillar_labels(self):
        self.assertEqual(S.pillar({'pillar': 'Pillar 2'}), 'pillar 2')
        self.assertEqual(S.pillar({'pillar': 3}), 'pillar 3')
        self.assertEqual(S.pillar({'thesis': 'Post-earnings drift. PILLAR 4'}), 'pillar 4')
        self.assertEqual(S.pillar({}), 'unlabelled')

    def test_bad_rows_never_raise(self):
        out = S.build([None, 'x', {'status': 'closed', 'return_pct': 'nan?'}, {'status': 'closed', 'return_pct': True}])
        self.assertEqual(out['all']['n'], 0)
        self.assertIsNone(out['all']['hit_rate'])

    def test_cli_reads_a_journal(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'journal.json'
            p.write_text(json.dumps({'ai': {'closed': [idea(1.0, 0.5)]}}))
            with patch('sys.stdout', new=StringIO()) as out:
                S.main([str(p), '0.04'])
            self.assertEqual(json.loads(out.getvalue())['all']['n'], 1)
        with self.assertRaises(SystemExit):
            S.main([])


if __name__ == '__main__':
    unittest.main()
