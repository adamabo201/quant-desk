"""The analyst's position calls on rule-sleeve holdings, scored after the fact (lab/analyst/review_calls.py)."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from lab.analyst import review_calls as rc

RUNS = [{'id': 'open-1', 'at': '2026-10-01T13:35:00+00:00', 'executed': True,
         'sleeves': {'etf-sma-trend': {'shares': {'SPY': 10, 'IEF': 0}}, 'etf-tsmom-ls': {'shares': {'IEF': -20, 'SPY': 5}}}},
        {'id': 'crypto-1', 'at': '2026-10-01T00:05:00+00:00', 'executed': True, 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 500}}}},
        {'id': 'open-2', 'at': '2026-10-02T13:35:00+00:00', 'executed': True,
         'sleeves': {'etf-sma-trend': {'skipped': 'stale_data'}, 'etf-tsmom-ls': {'shares': {'IEF': -20}}}},
        {'id': 'later', 'at': '2026-10-20T13:35:00+00:00', 'executed': True, 'sleeves': {'etf-tsmom-ls': {'shares': {'IEF': 20}}}},
        {'id': 'dry', 'at': '2026-10-02T14:00:00+00:00', 'executed': False, 'sleeves': {'etf-tsmom-ls': {'shares': {'IEF': 50}}}}]


def post(at, *items):
    return {'kind': 'reviews', 'at': at, 'items': list(items)}


def frame(start, closes, tz=None):
    return pd.DataFrame({'close': closes}, index=pd.bdate_range(start, periods=len(closes), tz=tz))


class HeldAt(unittest.TestCase):
    def test_nets_each_sleeves_latest_executed_targets_before_the_post(self):
        held = rc.held_at(RUNS, '2026-10-02T14:40:00+00:00')
        # SPY: trend's earlier 10 (its later run was skipped) + momentum's 5 dropped by its newer report; IEF short
        self.assertEqual(held, {'SPY': 'long', 'IEF': 'short', 'BTCUSD': 'long'})
        self.assertEqual(rc.held_at(RUNS, '2026-10-21T00:00:00+00:00')['IEF'], 'long')
        self.assertEqual(rc.held_at(RUNS, '2026-09-30T00:00:00+00:00'), {})


class Calls(unittest.TestCase):
    def test_only_alpaca_reviews_of_rule_holdings_count(self):
        posts = [post('2026-10-02T14:40:00+00:00',
                      {'venue': 'alpaca', 'symbol': 'IEF', 'verdict': 'watch', 'why': 'Split'},
                      {'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep'},
                      {'venue': 'alpaca', 'symbol': 'NFLX', 'verdict': 'exit', 'sleeve': 'ai-ideas'},
                      {'venue': 'alpaca', 'symbol': 'QQQ', 'verdict': 'exit'},
                      {'venue': 'alpaca', 'symbol': 'SHIBUSD', 'verdict': 'orphan'},
                      {'venue': 'okx', 'symbol': 'BTC', 'verdict': 'exit'}),
                 {'kind': 'ideas', 'at': '2026-10-02T14:40:00+00:00', 'items': []}]
        got = rc.calls(posts, RUNS)
        self.assertEqual([(c['symbol'], c['verdict'], c['held']) for c in got], [('IEF', 'watch', 'short'), ('SPY', 'keep', 'long')])


class Score(unittest.TestCase):
    NOW = datetime(2026, 10, 23, 21, 0, tzinfo=timezone.utc)

    def test_counts_from_the_first_close_after_the_call_never_the_move_before_it(self):
        # Thu Oct 1 .. ; a 14:40 UTC call on Fri Oct 2 is referenced to Oct 2's close (101), five closes later is Oct 9
        closes = list(zip(frame('2026-10-01', [100, 101, 99, 98, 97, 96, 95, 120]).index.date, [100, 101, 99, 98, 97, 96, 95, 120]))
        call = {'at': '2026-10-02T14:40:00+00:00', 'symbol': 'IEF', 'verdict': 'watch', 'held': 'short'}
        s = rc.score(call, closes, self.NOW)
        self.assertAlmostEqual(s['return_pct'], -(95 / 101 - 1) * 100, places=3)
        self.assertFalse(s['held_lost'])
        self.assertEqual(s['session'][0], 'nyse')
        self.assertIsNone(rc.score(call, closes[:6], self.NOW))  # pending: only four closes after the reference

    def test_an_after_close_call_starts_at_the_next_session(self):
        closes = list(zip(pd.bdate_range('2026-10-01', periods=8).date, [100, 101, 99, 98, 97, 96, 95, 90]))
        call = {'at': '2026-10-02T20:40:00+00:00', 'symbol': 'SPY', 'verdict': 'exit', 'held': 'long'}
        s = rc.score(call, closes, self.NOW)
        self.assertAlmostEqual(s['return_pct'], (90 / 99 - 1) * 100, places=3)
        self.assertTrue(s['held_lost'])


class Build(unittest.TestCase):
    def test_writes_the_record_with_flagged_and_keep_apart(self):
        now = datetime(2026, 10, 23, 21, 0, tzinfo=timezone.utc)
        posts = [post('2026-10-02T14:40:00+00:00', {'venue': 'alpaca', 'symbol': 'IEF', 'verdict': 'watch', 'why': 'Split'},
                      {'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep'}, {'venue': 'alpaca', 'symbol': 'BTCUSD', 'verdict': 'keep'})]
        series = {'IEF': [100, 101, 102, 103, 104, 105, 106, 107], 'SPY': [100] * 8}

        def bars(sym):
            if sym == 'BTC/USD':
                raise OSError('no bars')
            return frame('2026-10-01', series[sym])
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'analyst').mkdir()
            (Path(d) / 'analyst' / 'history.jsonl').write_text('\n'.join(json.dumps(p) for p in posts) + '\nnot json\n')
            out = rc.write(Path(d), RUNS, bars, now)
            self.assertEqual(rc.read(Path(d)), json.loads(json.dumps({k: v for k, v in out.items() if k != rc.ROWS})))
            rows = rc.read_rows(Path(d))
        self.assertEqual(out['calls'], 3)
        # every call for the study export (#2260), the pending BTC one too; the analyst prompt's read leaves them out
        self.assertEqual([(r['symbol'], r['verdict'], r['held'], r['held_lost'], r['session']) for r in rows],
                         [('IEF', 'watch', 'short', True, ['nyse', '2026-10-02']), ('SPY', 'keep', 'long', False, ['nyse', '2026-10-02']),
                          ('BTCUSD', 'keep', 'long', None, None)])
        self.assertEqual((out['flagged']['n'], out['flagged']['held_lost']), (1, 1))  # short IEF then rose: the watch was right
        self.assertEqual(out['by_verdict']['keep']['n'], 1)
        self.assertEqual(out['by_verdict']['keep']['pending'], 1)  # BTC: its bars failed
        self.assertEqual(out['bars_failed'], ['BTC/USD: OSError'])
        self.assertEqual(out['verdict'], 'too few to judge')
        self.assertEqual(out['recent_flagged'][0]['symbol'], 'IEF')

    def test_splits_the_calls_by_the_model_that_posted_them(self):
        now = datetime(2026, 10, 23, 21, 0, tzinfo=timezone.utc)
        posts = [post('2026-10-02T14:40:00+00:00', {'venue': 'alpaca', 'symbol': 'IEF', 'verdict': 'watch'}),
                 {**post('2026-10-02T14:41:00+00:00', {'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep'}),
                  'model': 'claude-sonnet-5-5'}]
        out = rc.build(posts, RUNS, lambda s: frame('2026-10-01', [100, 101, 102, 103, 104, 105, 106, 107]), now)
        self.assertEqual(sorted(out['by_model']), ['claude-sonnet-5-5', 'unrecorded'])  # before the model stamp: unrecorded
        self.assertEqual(out['by_model']['unrecorded']['flagged']['held_lost'], 1)
        self.assertEqual(out['by_model']['claude-sonnet-5-5']['keep']['n'], 1)
        self.assertEqual(out['by_model']['claude-sonnet-5-5']['flagged']['n'], 0)

    def test_judge_reads_only_the_nyse_clustered_interval(self):
        ok = lambda ci: {'n': 30, 'clustered_by_calendar': {'nyse': {'status': 'ok', 'mean_return_ci95': ci}}}  # noqa: E731
        self.assertEqual(rc.judge({'n': 0}), 'none scored yet')
        self.assertEqual(rc.judge({'n': 4, 'clustered_by_calendar': {'nyse': {'status': 'insufficient'}}}), 'too few to judge')
        self.assertIn('right', rc.judge(ok([-2.0, -0.1])))
        self.assertIn('not paid', rc.judge(ok([0.1, 2.0])))
        self.assertEqual(rc.judge(ok([-1.0, 1.0])), 'no clear sign either way yet')

    def test_no_history_is_an_empty_record(self):
        with tempfile.TemporaryDirectory() as d:
            out = rc.write(Path(d), RUNS, lambda s: frame('2026-10-01', [1]), datetime(2026, 10, 23, tzinfo=timezone.utc))
            self.assertEqual((out['calls'], out['verdict']), (0, 'none scored yet'))
            self.assertIsNone(rc.read(Path(d) / 'missing'))
            self.assertEqual(rc.read_rows(Path(d)), [])
            (Path(d) / rc.FILE).write_text(json.dumps({'calls': 0}))  # written before the rows were kept
            self.assertIsNone(rc.read_rows(Path(d)))


if __name__ == '__main__':
    unittest.main()
