import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.research import cash_hurdle as ch


def tbill(start='2018-01-01', end='2026-09-30', rate=0.02):
    idx = pd.bdate_range(start, end)
    return pd.Series(rate, index=idx)


def row(**kw):
    return {'experiment': 'x-trend', 'verdict': 'PASS', 'holdout_cagr': 0.027, 'holdout_start': '2018-01-01',
            'holdout_end': '2026-09-24', 'selected': {'n': 1}, 'holdout_sharpe': 0.5, **kw}


class CashHurdleTests(unittest.TestCase):
    def test_excess_is_cagr_minus_the_mean_yield_over_the_same_window(self):
        s = pd.concat([tbill('2017-01-01', '2017-12-31', 0.10), tbill('2018-01-01', '2026-09-30', 0.02)])
        h = ch.row_hurdle(row(), s)
        self.assertEqual((h['cash_rate'], h['holdout_excess_cash'], h['cash_reason']), (0.02, 0.007, None))
        self.assertEqual(h['cash_window'], ['2018-01-01', '2026-09-24'])
        self.assertEqual(ch.row_hurdle(row(holdout_cagr=0.01), s)['holdout_excess_cash'], -0.01)

    def test_missing_inputs_are_null_with_a_reason_never_a_guess(self):
        s = tbill()
        for r, reason in [(row(verdict='NOT_RUN'), 'no holdout'), (row(holdout_cagr=None), 'no holdout CAGR'),
                          (row(holdout_end=None), 'no holdout window'),
                          (row(holdout_start='2002-01-02', holdout_end='2006-05-31'), 'no data in'),
                          (row(holdout_start='2010-01-01'), 'covers 2018-01-01')]:
            h = ch.row_hurdle(r, s)
            self.assertIsNone(h['holdout_excess_cash'], r)
            self.assertIn(reason, h['cash_reason'])
        h = ch.row_hurdle(row(), None, 'URLError: offline')
        self.assertEqual((h['cash_rate'], h['holdout_excess_cash']), (None, None))
        self.assertIn('URLError: offline', h['cash_reason'])

    def test_study_rows_read_their_study_holdout(self):
        with tempfile.TemporaryDirectory() as d:
            results = Path(d)
            (results / 'carry.json').write_text(json.dumps(
                {'holdout': {'selected': {'cagr': 0.078, 'start': '2024-01-01', 'end': '2026-09-24'}}}))
            h = ch.row_hurdle({'experiment': 'c', 'verdict': 'PASS', 'kind': 'crypto_study', 'study': 'carry'},
                              tbill(rate=0.043), results=results)
            self.assertEqual((h['holdout_ann_return'], h['holdout_excess_cash']), (0.078, 0.035))
            h = ch.row_hurdle({'experiment': 'm', 'verdict': 'FAIL', 'study': 'missing'}, tbill(), results=results)
            self.assertIn('unreadable', h['cash_reason'])

    def test_write_touches_only_its_own_file_and_is_deterministic(self):
        with tempfile.TemporaryDirectory() as d:
            results = Path(d)
            board = {'generated_at': 'now', 'experiments': [row(), row(experiment='y', verdict='NOT_RUN')]}
            (results / 'leaderboard.json').write_text(json.dumps(board))
            (results / 'x-trend.json').write_text(json.dumps({'verdict': 'PASS', 'holdout': {'looks': 1}}))
            before = {p.name: p.read_bytes() for p in results.iterdir()}
            with mock.patch.object(ch, 'tbill', return_value=tbill()):
                ch.write(results)
                first = (results / ch.FILE).read_bytes()
                ch.write(results)
            self.assertEqual((results / ch.FILE).read_bytes(), first)
            self.assertEqual({p.name: p.read_bytes() for p in results.iterdir() if p.name != ch.FILE}, before)
            saved = json.loads(first)
            self.assertNotIn('verdict', saved)  # never a results file the gate could read as PASS
            self.assertEqual(saved['experiments']['x-trend']['holdout_excess_cash'], 0.007)

    def test_annotate_adds_fields_and_leaves_money_fields_alone(self):
        board = {'experiments': [row(), row(experiment='new'), row(experiment='moved', holdout_cagr=0.05)]}
        hurdle = ch.build({'experiments': [row(), row(experiment='moved')]}, tbill())
        snapshot = copy.deepcopy(board)
        out = ch.annotate(board, hurdle)
        self.assertEqual(board, snapshot)
        by = {e['experiment']: e for e in out['experiments']}
        self.assertEqual(by['x-trend']['holdout_excess_cash'], 0.007)
        self.assertIn('not computed', by['new']['cash_reason'])
        self.assertIsNone(by['moved']['holdout_excess_cash'])
        self.assertIn('stale', by['moved']['cash_reason'])
        for e, before in zip(out['experiments'], snapshot['experiments']):
            for k in ('verdict', 'selected', 'holdout_sharpe', 'holdout_cagr'):
                self.assertEqual(e[k], before[k])
        self.assertIn('not computed', ch.annotate({'experiments': [row()]}, None)['experiments'][0]['cash_reason'])


if __name__ == '__main__':
    unittest.main()
