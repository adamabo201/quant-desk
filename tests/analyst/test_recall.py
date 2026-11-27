"""lab/analyst/recall.py (#2763): past cases like today's and desk_brief's own lessons, read from desk.sqlite records."""
import json
import tempfile
import unittest
from pathlib import Path

from lab.analyst import recall
from lab.core import desk_db


def idea(day, symbol, side='long', **extra):
    return {'schema': 1, 'type': 'shadow_idea', 'id': f'sh-{day}-{symbol}-{side}', 'decided_at': f'{day}T21:00:00+00:00',
            'symbol': symbol, 'side': side, 'verdict': 'ok', 'thesis': f'{symbol} drift', **extra}


def score(day, symbol, ret, scored_at, side='long'):
    return {'schema': 1, 'type': 'shadow_score', 'idea_id': f'sh-{day}-{symbol}-{side}', 'scored_at': scored_at,
            'return_pct': ret, 'excess_pct': ret - 1, 'exit': {'reason': 'horizon'}}


def brief(at, lesson, our_book):
    return {'kind': 'brief', 'at': at, 'headline': 'h', 'our_book': our_book, 'receipt': {'lesson': lesson}}


IDEAS = [idea('2026-11-02', 'nvda'), idea('2026-11-03', 'AMD', regime='risk-on'), idea('2026-11-04', 'NVDA'),
         idea('2026-11-05', 'TSLA', triggers=['scheduled_ideas']), idea('2026-11-06', 'MSFT')]  # MSFT never scored
SCORES = [score('2026-11-02', 'nvda', 2.0, '2026-11-09T21:10:00+00:00'),
          score('2026-11-02', 'nvda', 9.0, '2026-11-10T21:10:00+00:00'),  # a second score: not the outcome
          score('2026-11-03', 'AMD', -1.5, '2026-11-10T21:10:00+00:00'),
          score('2026-11-04', 'NVDA', 0.5, '2026-11-11T21:10:00+00:00'),
          score('2026-11-05', 'TSLA', 3.0, '2026-11-12T21:10:00+00:00')]
BRIEFS = [brief('2026-11-10T12:00:00+00:00', 'Do not chase gaps.', 'flat'),
          brief('2026-11-11T12:00:00+00:00', 'Breadth matters.', 'long SPY')]


def write_db(root: Path, ideas=IDEAS, scores=SCORES, briefs=BRIEFS):
    live = root / 'live'
    (live / 'analyst').mkdir(parents=True)
    for name, rows in (('shadow_ideas.jsonl', ideas), ('shadow_idea_scores.jsonl', scores),
                       ('analyst/history.jsonl', briefs)):
        (live / name).write_text(''.join(json.dumps(r) + '\n' for r in rows))
    desk_db.import_logs(live, live / 'desk.sqlite')
    return desk_db.connect(live / 'desk.sqlite')


class Recall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = write_db(Path(self.tmp.name))

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_the_fixture_holds_twelve_records(self):
        self.assertEqual(self.con.execute('SELECT count(*) FROM records').fetchone()[0], 12)

    def test_symbol_beats_trigger_beats_regime_newest_first_within_a_tier(self):
        got = recall.cases(self.con, 'desk_ideas', symbols=['NVDA'], triggers=['scheduled_ideas'], regime='risk-on')
        self.assertEqual([(c['id'], c['tier']) for c in got],
                         [('sh-2026-11-04-NVDA-long', 0), ('sh-2026-11-02-nvda-long', 0),
                          ('sh-2026-11-05-TSLA-long', 1), ('sh-2026-11-03-AMD-long', 2)])

    def test_rows_without_a_regime_or_trigger_match_on_symbol_and_nothing_else_matches(self):
        self.assertEqual([c['symbol'] for c in recall.cases(self.con, 'desk_ideas', symbols=['nvda'])], ['NVDA', 'NVDA'])
        self.assertEqual(recall.cases(self.con, 'desk_ideas', symbols=['GOOG'], regime='risk-off'), [])

    def test_the_outcome_is_the_first_score_and_an_unscored_idea_is_no_case(self):
        [old, *_] = [c for c in recall.cases(self.con, 'desk_ideas', symbols=['NVDA', 'MSFT']) if c['at'].startswith('2026-11-02')]
        self.assertEqual(old['outcome'], {'return_pct': 2.0, 'excess_pct': 1.0, 'exit': 'horizon'})
        self.assertIn('+2.00% after costs', old['text'])
        self.assertNotIn('MSFT', [c['symbol'] for c in recall.cases(self.con, 'desk_ideas', symbols=['MSFT'])])

    def test_n_and_the_character_caps(self):
        self.assertEqual(len(recall.cases(self.con, 'desk_ideas', symbols=['NVDA', 'AMD', 'TSLA'], n=2)), 2)
        long = [{'text': 'x' * 1000}] * 9
        b = recall.block(long)
        self.assertLessEqual(len(b), recall.BLOCK_CHARS)
        self.assertTrue(all(len(line) <= recall.CASE_CHARS + 2 for line in b.splitlines()[2:]))
        self.assertLessEqual(b.count('\n- '), recall.N)

    def test_lessons_newest_first_with_what_followed(self):
        got = recall.lessons(self.con)
        self.assertEqual([x['lesson'] for x in got], ['Breadth matters.', 'Do not chase gaps.'])
        self.assertIsNone(got[0]['followed'])  # nothing followed the newest brief yet
        # between the 11-10 and 11-11 briefs: the 11-10 scores (a nvda second score and AMD), not 11-09 or 11-11 noon+
        self.assertEqual(got[1]['followed'], {'our_book': 'long SPY', 'scores': 2, 'mean_return_pct': 3.75})
        self.assertIn("next brief's book: long SPY", got[1]['text'])
        self.assertEqual(len(recall.lessons(self.con, n=1)), 1)

    def test_forecaster_cases_by_series_then_category(self):
        rows = [{'id': 'a', 'market': 'KXFED-26DEC-H25', 'category': 'economics', 'probability': 0.3, 'outcome': 0.0,
                 'brier_ai': 0.09, 'brier_market': 0.04, 'settled_at': '2026-11-01T00:00:00+00:00', 'question': 'Hike?'},
                {'id': 'b', 'market': 'KXCPI-26NOV', 'category': 'economics', 'probability': 0.6, 'outcome': 1.0,
                 'settled_at': '2026-11-05T00:00:00+00:00'},
                {'id': 'c', 'market': 'KXFED-27JAN-H25', 'category': 'economics', 'probability': 0.5}]  # not settled
        self.con.execute("INSERT INTO forecast_posts(posted_at, review_at, blob, forecasts, last_review) "
                         "VALUES ('2026-11-06', '2026-11-06', ?, ?, '{}')", ('0' * 40, json.dumps(rows)))
        got = recall.cases(self.con, 'forecaster', symbols=['KXFED-27JAN-H25'], triggers=['economics'])
        self.assertEqual([(c['id'], c['tier']) for c in got], [('a', 0), ('b', 1)])
        self.assertIn('Brier AI 0.09 vs market 0.04', got[0]['text'])

    def test_empty_or_missing_gives_an_empty_block(self):
        with tempfile.TemporaryDirectory() as d:
            con = write_db(Path(d), [], [], [])
            self.assertEqual((recall.cases(con, 'desk_ideas', symbols=['NVDA']), recall.lessons(con)), ([], []))
            self.assertEqual(recall.cases(con, 'forecaster', symbols=['KXFED']), [])
            con.close()
        self.assertEqual((recall.cases(None, 'desk_ideas'), recall.lessons(None), recall.block([])), ([], [], ''))
        self.assertEqual(recall.cases(self.con, 'desk_brief', symbols=['NVDA']), [])  # not a job with cases


class Helpers(unittest.TestCase):
    def test_read_never_raises_and_names_what_failed(self):
        with tempfile.TemporaryDirectory() as d:
            write_db(Path(d)).close()
            db = Path(d) / 'live' / 'desk.sqlite'
            got, error = recall.read(db, lambda con: recall.cases(con, 'desk_ideas', ['NVDA']))
            self.assertEqual((len(got), error), (2, None))
            self.assertEqual(recall.read(db, lambda con: con.execute('SELECT * FROM nope').fetchall()),
                             ([], 'OperationalError: no such table: nope'))
            self.assertEqual(recall.read(db, lambda con: 1 / 0), ([], 'ZeroDivisionError: division by zero'))
            self.assertEqual(recall.read(Path(d), lambda con: [1])[0], [])  # a directory is no database
        self.assertEqual(recall.note([1, 2], None), 'recalled: 2')
        self.assertEqual(recall.note([], 'TypeError: x'), 'recalled: 0 (recall failed: TypeError: x)')

    def test_a_stored_idea_with_triggers_of_the_wrong_shape_still_matches_on_symbol(self):
        with tempfile.TemporaryDirectory() as d:
            con = write_db(Path(d), [idea('2026-11-02', 'NVDA', triggers='scheduled_ideas')], [score('2026-11-02', 'NVDA', 1.0, 'x')], [])
            [c] = recall.cases(con, 'desk_ideas', ['NVDA'], ['scheduled_ideas'])
            self.assertEqual((c['triggers'], c['tier']), ([], 0))
            con.close()

    def test_the_regime_label_of_a_market_read(self):
        self.assertEqual([recall.regime_of(x) for x in ({'regime': {'label': 'Risk-on', 'score': 60}}, {'regime': 'risk-on'},
                                                         {'regime': {'label': 'unknown'}}, {}, None)],
                         ['Risk-on', 'risk-on', None, None, None])


if __name__ == '__main__':
    unittest.main()
