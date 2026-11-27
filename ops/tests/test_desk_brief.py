"""ops/jobs/desk_brief.py and the forecaster's every-slot review, on faked transports (no network): each job writes its
store, the budget breaker skips before any call, a malformed answer is refused, and a run makes one call at most."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ops.jobs import common, desk_brief, forecaster, schedule  # noqa: E402

NOW = datetime(2026, 10, 30, 14, 31, tzinfo=timezone.utc)
DESK = {'accounts': {'alpaca_positions': [{'symbol': 'SPY', 'qty': '10', 'current_price': '580.1',
                                           'unrealized_plpc': '0.012'}]},
        'intel': {'sentiment': 'Risk-on', 'news': [{'headline': 'CPI cooler than expected', 'url': 'https://bls.gov/x',
                                                     'at': '2026-10-30T12:30:00Z'},
                                                    {'headline': 'No link here', 'url': 'http://insecure',
                                                     'at': '2026-10-30T13:00:00Z'}],
                  'gainers': [{'symbol': 'NVDA', 'change_pct': 4.1}]}}
READ = {'at': '2026-10-30T14:00:00Z', 'regime': 'risk-on', 'session_summary': {'skip': True}}
GOOD = {'headline': 'Cooler CPI lifts the tape; SPY held', 'sentiment': 'Risk-on', 'summary': 'Risk-on after CPI.',
        'points': [{'title': 'CPI', 'detail': 'Cooler print.', 'refs': [3]},
                   {'title': 'Uncited', 'detail': 'A claim with no input.', 'refs': [99]}],
        'standouts': [{'symbol': 'NVDA', 'why': 4.1}], 'watch': [{'what': 'FOMC', 'when': '2026-11-04', 'why': 'rates'}],
        'our_book': 'SPY long, +1.2%.', 'lesson': 'Cooler prints helped the trend sleeve.'}


class Fake:
    def __init__(self, text):
        self.calls, self.text = 0, text

    def __call__(self, cfg, system, prompt):
        self.calls += 1
        return self.text, 2000, 600, 'aistudio:gemini-3.5-flash'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'desk.sqlite'

    def tearDown(self):
        self.tmp.cleanup()

    def cfg(self, **kw):
        return common.LLMConfig(provider='gemini', api_key='test', model=common.GEMINI_MODEL, usd_in=0.3, usd_out=2.5,
                                **kw)

    def rows(self, job):
        con = common.connect(self.db)
        try:
            return [dict(r) for r in con.execute('SELECT * FROM job_runs WHERE job = ? ORDER BY id', (job,))]
        finally:
            con.close()


class DeskBrief(Base):
    def inputs(self):
        return desk_brief.digest(DESK, READ, NOW)

    def test_digest_numbers_sources_and_keeps_only_https_urls(self):
        d = self.inputs()
        self.assertEqual([s['n'] for s in d['sources']], [1, 2, 3, 4])
        self.assertEqual((d['sources'][2]['url'], d['sources'][3]['url']), ('https://bls.gov/x', None))
        self.assertNotIn('session_summary', d['market_read'])
        self.assertEqual(d['positions'][0]['symbol'], 'SPY')

    def test_sentiments_match_the_brief_schema(self):
        from lab.desk.brief import MOODS, SCHEMA, TAPES, UNKNOWN
        self.assertEqual(desk_brief.SENTIMENTS, (*TAPES, *MOODS, UNKNOWN))
        self.assertEqual(list(desk_brief.SENTIMENTS), SCHEMA['properties']['sentiment']['enum'])

    def test_an_unknown_tape_is_a_valid_answer_the_prompt_names(self):
        # #2072: with a stalled read and no mood the honest word is 'Unknown'; it was refused as not a sentiment
        self.assertIn('"Unknown" when the data', desk_brief.prompt(self.inputs(), ['scheduled_brief']))
        good = desk_brief.check({**GOOD, 'sentiment': 'Unknown'}, self.inputs()['sources'], self.inputs())
        self.assertEqual(good['sentiment'], 'Unknown')

    def test_writes_the_analyst_brief_store_through_the_inbox_path(self):
        fake = Fake(json.dumps(GOOD))
        live = Path(self.tmp.name) / 'live'
        with mock.patch('lab.analyst.documents.STATE', live / 'analyst'), mock.patch('lab.trading.live.STATE_DIR', live), \
                mock.patch('lab.core.activity.log') as log:
            res = desk_brief.run(NOW, self.db, self.inputs(), apply=True, cfg=self.cfg(), llm=common.OneCall(fake))
            from lab.analyst import documents as analyst
            doc = analyst.load('brief')
        self.assertEqual((res.status, fake.calls), ('llm', 1))
        self.assertEqual(doc['headline'], GOOD['headline'])
        self.assertEqual([p['title'] for p in doc['points']], ['CPI'])          # the uncited point is dropped
        self.assertEqual((doc['model'], doc['prompt_version']), ('aistudio:gemini-3.5-flash', desk_brief.PROMPT_VERSION))
        self.assertEqual(doc['receipt']['evidence_ids'], ['position:SPY'])
        self.assertNotIn('receipt_missing', doc)
        self.assertEqual(doc['standouts'], [{'symbol': 'NVDA', 'why': '4.1'}])
        self.assertTrue(doc['at'])
        log.assert_called_once()
        self.assertEqual([r['status'] for r in self.rows('desk_brief')], ['llm', 'acted'])

    def test_the_prompt_recalls_at_most_five_lessons_in_the_one_call_and_logs_the_count(self):
        """#2763: the brief's own last lessons, read from desk.sqlite records, go into the call it already makes."""
        from lab.core import desk_db
        live = Path(self.tmp.name) / 'records'
        (live / 'analyst').mkdir(parents=True)
        briefs = [{'kind': 'brief', 'at': f'2026-10-{20 + k}T12:00:00+00:00', 'our_book': f'book {k}',
                   'receipt': {'lesson': f'lesson {k}'}} for k in range(7)]
        (live / 'analyst' / 'history.jsonl').write_text(''.join(json.dumps(b) + '\n' for b in briefs))
        desk_db.import_logs(live, self.db)
        seen = []
        fake = Fake(json.dumps(GOOD))
        once = common.OneCall(lambda c, s, p: seen.append(p) or fake(c, s, p))
        saver = mock.Mock(return_value='stored brief')
        res = desk_brief.run(NOW, self.db, self.inputs(), apply=True, cfg=self.cfg(), llm=once, saver=saver)
        self.assertEqual((res.status, fake.calls, len(seen)), ('llm', 1, 1))
        [text] = seen
        self.assertIn(desk_brief.RECALL_TITLE, text)
        self.assertLess(text.index(desk_brief.RECALL_TITLE), text.index('Answer {'))
        self.assertEqual([n for n in range(7) if f'lesson: lesson {n}' in text], [2, 3, 4, 5, 6])  # the newest five
        self.assertIn("next brief's book: book 6", text)  # lesson 5 and what followed it
        self.assertEqual(self.rows('desk_brief')[-1]['output'], 'stored brief; recalled: 5')
        self.assertIn('recalled: 5', res.output)

    def test_a_recall_that_fails_costs_nothing_and_is_named_on_the_row(self):
        """#3292: an error inside recall leaves the brief to run without it, in its one call."""
        fake = Fake(json.dumps(GOOD))
        with mock.patch('lab.analyst.recall.lessons', side_effect=TypeError('bad row')):
            res = desk_brief.run(NOW, self.db, self.inputs(), apply=True, cfg=self.cfg(), llm=common.OneCall(fake),
                                 saver=mock.Mock(return_value='stored brief'))
        self.assertEqual((res.status, fake.calls), ('llm', 1))
        self.assertEqual(self.rows('desk_brief')[-1]['output'], 'stored brief; recalled: 0 (recall failed: TypeError: bad row)')

    def test_no_lessons_add_no_block(self):
        text = desk_brief.prompt({**self.inputs(), 'recall': ''}, ['scheduled_brief'])
        self.assertNotIn(desk_brief.RECALL_TITLE, text)
        self.assertEqual(text, desk_brief.prompt(self.inputs(), ['scheduled_brief']))

    def test_budget_skip_makes_no_call_and_stores_nothing(self):
        fake, saver = Fake(json.dumps(GOOD)), mock.Mock()
        res = desk_brief.run(NOW, self.db, self.inputs(), cfg=self.cfg(budget_usd=0.0), llm=common.OneCall(fake),
                             saver=saver)
        self.assertEqual((res.status, fake.calls), ('budget_skip', 0))
        saver.assert_not_called()

    def test_malformed_answers_are_refused(self):
        for text in ('not json at all', json.dumps({**GOOD, 'sentiment': 'Bullish'}),
                     json.dumps({**GOOD, 'points': [{'title': 'x', 'detail': 'y', 'refs': [42]}]})):
            with self.subTest(text=text[:30]):
                saver = mock.Mock()
                res = desk_brief.run(NOW, self.db, self.inputs(), cfg=self.cfg(), llm=common.OneCall(Fake(text)),
                                     saver=saver)
                saver.assert_not_called()
                self.assertIn('answer refused', res.output)
                self.assertEqual(self.rows('desk_brief')[-1]['status'], 'rejected')

    def test_one_call_per_run_and_the_brief_budget(self):
        fake = Fake(json.dumps(GOOD))
        once = common.OneCall(fake)
        desk_brief.run(NOW, self.db, self.inputs(), apply=False, cfg=self.cfg(), llm=once)
        with self.assertRaises(common.CallCapExceeded):
            once(self.cfg(), 's', 'p')
        self.assertEqual(fake.calls, 1)
        seen = {}
        desk_brief.run(NOW, self.db, self.inputs(), apply=False, cfg=self.cfg(),
                       llm=common.OneCall(lambda c, s, p: seen.setdefault('max', c.max_tokens) and ('{}', 1, 1)))
        self.assertEqual(seen['max'], desk_brief.MAX_TOKENS)

    def test_nothing_to_read_is_idle(self):
        res = desk_brief.run(NOW, self.db, desk_brief.digest({}, None, NOW), cfg=self.cfg(),
                             llm=common.OneCall(Fake('{}')))
        self.assertEqual(res.status, 'idle')

    def test_scheduled_at_the_analyst_slots(self):
        self.assertEqual(schedule.slots('desk_brief', NOW.date()), schedule.slots('desk_analyst', NOW.date()))
        self.assertEqual(schedule.due_slot('desk_brief', NOW).hour, 14)

    def test_tokenized_signals_in_brief_digest(self):
        sig = {'signals': {'SPY': {'tokenized_price': 585.0, 'close': 580.0, 'overnight_gap_bp': 86.2, 'direction': 'bullish'}},
               'composite_direction': 'bullish', 'venue': 'bybit'}
        dig = desk_brief.digest({}, None, NOW, tokenized_signals=sig)
        self.assertIn('tokenized_gaps', dig)
        self.assertEqual(dig['tokenized_gaps'], sig['signals'])
        headlines = [s['headline'] for s in dig['sources']]
        self.assertTrue(any('Overnight Tokenized' in h for h in headlines))

    def test_a_market_read_body_without_a_read_is_never_cited(self):
        # #3667: before the job's first read the service answers {at: null, pending} (or error) in place of building
        # one in the request; that body is no read, so the brief cites no "Desk market read" source.
        pending = {'at': None, 'pending': 'not read yet: the first market read since the restart is running', 'session_summary': None}
        failed = {'at': None, 'error': 'RuntimeError: cboe down', 'error_at': '2026-10-30T14:30:00Z', 'session_summary': None}
        for body, cited in ((pending, False), (failed, False), (READ, True)):
            get = lambda url, body=body: body if url.endswith('/api/market_read') else DESK
            with mock.patch.object(common, 'get_json', side_effect=get), \
                    mock.patch('lab.calendars.earnings.window', return_value=None), \
                    mock.patch('lab.scanners.tokenized.is_overnight', return_value=False), \
                    mock.patch.object(desk_brief, 'load_catalysts', return_value=None):
                d = desk_brief.load('http://127.0.0.1:1', now=NOW)
            headlines = [s['headline'] for s in d['sources']]
            self.assertEqual(any(h.startswith('Desk market read') for h in headlines), cited, body)
            self.assertEqual(bool(d['market_read']), cited, body)


def fc(i):
    return {'id': f'f{i}', 'market': f'KXCPI-26NOV-T{i}', 'status': 'active', 'probability': 0.3, 'low': 0.2,
            'high': 0.4, 'review_by': '2026-11-20', 'market_at_forecast': 0.3, 'question': 'CPI?', 'thesis': 't',
            'keywords': [], 'sources': [{'title': 'Kalshi market', 'url': 'https://kalshi.com/markets/x'}],
            'updated_at': '2026-10-29T12:45:00Z', 'author': 'ops.jobs.forecaster'}


class ForecasterReview(Base):
    def test_a_quiet_slot_posts_a_no_change_review(self):
        fake = Fake('{}')
        with mock.patch('lab.predmarkets.forecast_feed.post', return_value={'id': 3}) as post:
            res = forecaster.run(NOW, self.db, {'forecasts': [fc(i) for i in range(forecaster.MIN_ACTIVE)], 'last_review': {}},
                                 cfg=self.cfg(), llm=common.OneCall(fake))
        self.assertEqual((res.status, fake.calls), ('idle', 0))
        review = post.call_args[0][0]['last_review']
        self.assertEqual((review['changes'], review['summary']), ([], 'No changes: no forecast needed a review.'))
        from lab.predmarkets.forecast_review import check_texts
        body = post.call_args[0][0]
        self.assertEqual(check_texts(json.dumps(body['forecasts']).encode(), json.dumps(review).encode()), [])

    def test_a_malformed_answer_posts_nothing(self):
        fs = [fc(i) for i in range(6)]
        fs[0]['review_by'] = '2026-10-01'
        with mock.patch('lab.predmarkets.forecast_feed.post') as post:
            forecaster.run(NOW, self.db, {'forecasts': fs, 'last_review': {}, 'universe': {'off': 'test: no scan'}}, cfg=self.cfg(),
                           llm=common.OneCall(Fake('no json')))
        post.assert_not_called()
        self.assertEqual(self.rows('forecaster')[-1]['status'], 'rejected')

    def test_budget_skip_posts_nothing(self):
        fs = [fc(i) for i in range(6)]
        fs[0]['review_by'] = '2026-10-01'
        fake = Fake('{}')
        with mock.patch('lab.predmarkets.forecast_feed.post') as post:
            res = forecaster.run(NOW, self.db, {'forecasts': fs, 'last_review': {}, 'universe': {'off': 'test: no scan'}}, cfg=self.cfg(budget_usd=0.0),
                                 llm=common.OneCall(fake))
        self.assertEqual((res.status, fake.calls), ('budget_skip', 0))
        post.assert_not_called()


class PromptAndRefs(unittest.TestCase):
    def test_a_full_desk_never_cuts_the_sources_off(self):
        inputs = {'at': 'now', 'positions': [{'symbol': 'X' * 200}] * 500, 'sources': [{'n': 7, 'headline': 'the last source'}]}
        self.assertIn('the last source', desk_brief.prompt(inputs, []))

    def test_a_ref_written_as_text_still_cites(self):
        sources = [{'n': 3}]
        for ref in (3, 3.0, '3', '[3]'):
            out = desk_brief.check({**GOOD, 'points': [{'title': 'x', 'detail': 'y', 'refs': [ref]}]}, sources)
            self.assertEqual(out['points'][0]['refs'], [3], ref)
        for ref in (True, 'three', 99):
            with self.assertRaises(ValueError):
                desk_brief.check({**GOOD, 'points': [{'title': 'x', 'detail': 'y', 'refs': [ref]}]}, sources)


class NewsUnavailable(unittest.TestCase):
    """#2027: a failed news read (``lab.desk.intel.run``'s ``news_error``/``news_watch_error``) reached both prompts as an
    empty news list, which the model reads as "no news"."""
    def prompts(self, **errors):
        from ops.jobs import desk_ideas
        desk = {**DESK, 'intel': {**DESK['intel'], **errors}}
        d = desk_brief.digest(desk, READ, NOW)
        return desk_brief.prompt(d, []), desk_ideas.prompt(d, [])

    def test_either_error_puts_a_news_unavailable_line_in_both_prompts(self):
        for errors, said in (({'news_error': 'TimeoutError'}, 'market news: TimeoutError'),
                             ({'news_watch_error': 'HTTPError'}, 'held and big-name news: HTTPError'),
                             ({'news_error': 'OSError', 'news_watch_error': 'OSError'}, 'market news: OSError; held')):
            for text in self.prompts(**errors):
                self.assertIn('NEWS UNAVAILABLE', text, errors)
                self.assertIn(said, text, errors)
                self.assertIn('never read its absence as "no news"', text)

    def test_a_good_read_says_nothing(self):
        for text in self.prompts():
            self.assertNotIn('NEWS UNAVAILABLE', text)

    def test_a_full_desk_never_cuts_the_line_off(self):
        inputs = {'at': 'now', 'positions': [{'symbol': 'X' * 200}] * 500, 'sources': [],
                  'news_unavailable': {'news_error': 'OSError'}}
        self.assertIn('NEWS UNAVAILABLE', desk_brief.prompt(inputs, []))


class LargeCapsFirst(unittest.TestCase):
    def test_held_then_big_names_then_macro_and_no_small_companies(self):
        rows = [{'headline': f's{i}', 'symbols': ['TEVA']} for i in range(5)] + [{'headline': 'macro', 'symbols': []},
                {'headline': 'apple', 'symbols': ['AAPL']}, {'headline': 'ours', 'symbols': ['MA']}]
        self.assertEqual([r['headline'] for r in desk_brief.rank_news(rows, {'MA'})], ['ours', 'apple', 'macro'])

    def test_the_earnings_list_reaches_the_prompt_and_is_a_source(self):
        earnings = {'rows': [{'symbol': 'AAPL', 'date': '2026-11-04'}], 'source': 'Nasdaq earnings calendar', 'url': 'https://x.test/e'}
        d = desk_brief.digest({}, None, datetime(2026, 11, 3, tzinfo=timezone.utc), earnings)
        self.assertIn('Nasdaq earnings calendar', [s['headline'] for s in d['sources']])
        self.assertIn('AAPL', desk_brief.prompt(d, []))

    def test_a_full_desk_never_cuts_the_earnings_off(self):
        inputs = {'at': 'now', 'positions': [{'symbol': 'X' * 200}] * 500, 'earnings': [{'symbol': 'PLTR'}], 'sources': []}
        self.assertIn('PLTR', desk_brief.prompt(inputs, []))

    def test_citation_marks_leave_the_text(self):
        out = desk_brief.check({**GOOD, 'points': [{'title': 'x', 'detail': 'FY27 revenue [6] and ARR [5, 7] rose.', 'refs': [1]}]}, [{'n': 1}])
        self.assertEqual(out['points'][0]['detail'], 'FY27 revenue and ARR rose.')

    def test_ungrounded_numbers_not_in_the_given_data_are_refused(self):
        inputs = desk_brief.digest(DESK, READ, NOW)
        with self.assertRaisesRegex(ValueError, r'ungrounded number \$2\.05'):
            desk_brief.check({**GOOD, 'points': [{'title': 'Apple Q3', 'detail': 'Apple Q3 EPS was $2.05 against $1.98.', 'refs': [1]}]},
                             inputs['sources'], inputs)
        # Numbers present in the digest (SPY $580.1, +1.2% from 0.012, NVDA +4.1%) pass.
        ok = desk_brief.check({**GOOD, 'points': [{'title': 'Tape', 'detail': 'SPY at $580.1 (+1.2%), NVDA up 4.1%.', 'refs': [1]}]},
                              inputs['sources'], inputs)
        self.assertIn('$580.1', ok['points'][0]['detail'])
        # Standouts and watch items also reject ungrounded figures when inputs are provided.
        with self.assertRaisesRegex(ValueError, r'ungrounded number \$999\.99'):
            desk_brief.check({**GOOD, 'standouts': [{'symbol': 'NVDA', 'why': 'Target raised to $999.99'}]},
                             inputs['sources'], inputs)


class SourceTimes(Base):
    """#2218: a cited story keeps its outlet and publish time, and no story older than ``NEWS_MAX_AGE_HOURS`` (or with
    no readable time) reaches the brief or the AI-ideas prompt."""
    def news(self, *rows):
        return {**DESK, 'intel': {**DESK['intel'], 'news': list(rows)}}

    def story(self, headline, hours=None, **kw):
        at = {} if hours is None else {'at': (NOW - timedelta(hours=hours)).isoformat().replace('+00:00', 'Z')}
        return {'headline': headline, 'url': f'https://x.test/{headline}', 'source': 'benzinga', **at, **kw}

    def test_a_story_older_than_the_cap_never_reaches_the_digest(self):
        d = desk_brief.digest(self.news(self.story('old', 73), self.story('recent', 71)), READ, NOW)
        headlines = [s['headline'] for s in d['sources']]
        self.assertIn('recent', headlines)
        self.assertNotIn('old', headlines)
        self.assertEqual(d['news_dropped'], {'too_old': 1, 'no_time': 0})
        self.assertNotIn('"old"', desk_brief.prompt(d, []))
        self.assertEqual(desk_brief.NEWS_MAX_AGE_HOURS, 72)

    def test_a_story_without_a_readable_time_is_dropped_and_counted(self):
        d = desk_brief.digest(self.news(self.story('undated'), self.story('garbled', at='yesterday'),
                                        self.story('fresh', 1)), READ, NOW)
        self.assertEqual([s['headline'] for s in d['sources'][2:]], ['fresh'])
        self.assertEqual(d['news_dropped'], {'too_old': 0, 'no_time': 2})

    def test_the_order_of_the_kept_stories_is_unchanged(self):
        d = desk_brief.digest(self.news(self.story('macro', 2, importance=3), self.story('old big', 80, symbols=['AAPL']),
                                        self.story('apple', 5, symbols=['AAPL']), self.story('ours', 70, symbols=['SPY']),
                                        self.story('teva', 1, symbols=['TEVA'])), READ, NOW)
        self.assertEqual([s['headline'] for s in d['sources'][2:]], ['ours', 'apple', 'macro'])

    def test_the_stored_brief_keeps_each_sources_time_and_outlet(self):
        inputs = desk_brief.digest(self.news(self.story('CPI cooler than expected', 2, source='b' * 200)), READ, NOW)
        live = Path(self.tmp.name) / 'live'
        with mock.patch('lab.analyst.documents.STATE', live / 'analyst'), mock.patch('lab.trading.live.STATE_DIR', live),                 mock.patch('lab.core.activity.log'):
            desk_brief.run(NOW, self.db, inputs, apply=True, cfg=self.cfg(), llm=common.OneCall(Fake(json.dumps(GOOD))))
            from lab.analyst import documents as analyst
            doc = analyst.load('brief')
        news = doc['sources'][2]
        self.assertEqual((news['headline'], news['at'], news['source']),
                         ('CPI cooler than expected', '2026-10-30T12:31:00Z', 'b' * 80))
        self.assertEqual((doc['sources'][0]['at'], doc['sources'][0]['source']), (None, None))   # the desk snapshot

    def test_the_prompt_version_names_the_age_cap_and_the_recall_block(self):
        import hashlib
        self.assertEqual(desk_brief.PROMPT_VERSION, hashlib.sha1(
            (desk_brief.SYSTEM + desk_brief.TEMPLATE + f'news<={desk_brief.NEWS_MAX_AGE_HOURS}h'
             + desk_brief.RECALL_TITLE).encode()).hexdigest()[:10])  # #2763: recall makes a new version


class JobReviewAndPlaybookGrounding(Base):
    def test_prompts_reference_playbooks(self):
        from ops.jobs import desk_ideas
        self.assertIn('docs/product/analyst-playbook.md', desk_brief.SYSTEM)
        self.assertIn('docs/product/analyst-playbook.md', desk_ideas.SYSTEM)
        self.assertIn('lab/forecasts/PLAYBOOK.md', forecaster.SYSTEM)

    def test_desk_ideas_rejects_ungrounded_numbers_when_inputs_provided(self):
        from ops.jobs import desk_ideas
        inputs = desk_brief.digest(DESK, READ, NOW)
        ans = {'ideas': [{'symbol': 'SPY', 'side': 'long', 'thesis': 'EPS hit $9.87 vs $8.11.',
                          'bear_case': 'Macro slows.', 'risk_check': {'verdict': 'approve', 'reason': 'ok'},
                          'invalidation': 'Below 560', 'stop_pct': 2.0, 'target_pct': 4.0,
                          'conviction': 0.7, 'refs': [1]}]}
        ideas, refused = desk_ideas.check(ans, inputs['sources'], inputs)
        self.assertEqual(len(ideas), 0)
        self.assertTrue(any('ungrounded number $9.87' in r for r in refused), refused)

    def test_job_review_scores_right_wrong_sourced_and_stale(self):
        from ops.jobs import job_review
        con = common.connect(self.db)
        try:
            common.log_run(con, 'desk_brief', NOW, 'llm', ['scheduled_brief'], 'gemini-3.5-flash',
                           1200, 400, 0.0054, json.dumps(GOOD))
            common.log_run(con, 'desk_brief', NOW, 'acted', [], None, 0, 0, 0.0, 'stored brief at 2026-10-30T14:31:00Z (1 point(s))')
            common.log_run(con, 'desk_ideas', NOW, 'llm', ['scheduled_ideas'], 'gemini-3.5-flash',
                           1500, 500, 0.0068, json.dumps({'ideas': [{'symbol': 'SPY', 'refs': [1]}, {'symbol': 'QQQ', 'refs': []}]}))
            common.log_run(con, 'desk_ideas', NOW, 'acted', [], None, 0, 0, 0.0,
                           'recorded 1 shadow idea(s), 0 already open, 1 refused: QQQ: cites no known source')
            common.log_run(con, 'forecaster', NOW, 'rejected', [], None, 0, 0, 0.0, 'answer refused: no JSON')
        finally:
            con.close()
        rep = job_review.score_jobs(db=self.db, now=NOW, days=7)
        self.assertEqual(rep['jobs']['desk_brief']['right'], 1)
        self.assertEqual(rep['jobs']['desk_brief']['sourced_items'], 2)
        self.assertFalse(rep['jobs']['desk_brief']['stale'])
        self.assertEqual(rep['jobs']['desk_ideas']['refused_items'], 1)
        self.assertEqual(rep['jobs']['desk_ideas']['sourced_ratio'], 0.5)
        self.assertEqual(rep['jobs']['forecaster']['wrong'], 1)
        self.assertTrue(rep['jobs']['forecaster']['stale'])
        md = job_review.format_table(rep)
        self.assertIn('AI Job Output Scorecard', md)
        self.assertIn('`desk_brief`', md)


class UpcomingCatalysts(unittest.TestCase):
    """#2021: on 2026-11-09 NVDA's report (Tue 2026-11-17, after the close, recorded from Nasdaq's free calendar) was
    past the 5-day earnings window, so neither the brief nor desk_ideas saw it."""
    NOW = datetime(2026, 11, 9, 15, 0, tzinfo=timezone.utc)
    NASDAQ = json.loads((ROOT / 'tests' / 'fixtures' / 'earnings' / 'nasdaq_2026-11-17.json').read_text())['data']['rows']
    CAL = [{'at': f'2026-11-{d:02d}T13:30:00Z', 'label': f'Release {d}', 'source': 'BLS', 'central': None}
           for d in (6, 12, 13, 14, 20)]
    DESKX = {'accounts': {'alpaca_positions': [{'symbol': 'SPY', 'qty': '10', 'current_price': '580.1'}]},
             'intel': {'news': [{'headline': 'Nvidia CEO scandal: board opens review', 'symbols': ['NVDA'], 'importance': 3,
                                 'url': 'https://x.test/n', 'at': '2026-11-08T18:00:00Z'}],
                       'calendar': CAL}}

    def setUp(self):
        from lab.calendars import earnings as earnings_calendar
        earnings_calendar._CACHE.clear()
        self.addCleanup(earnings_calendar._CACHE.clear)
        self.calls = []

    def fetch(self, day):
        self.calls.append(day)
        return self.NASDAQ if day == '2026-11-17' else []

    def inputs(self, fetch=None):
        cat = desk_brief.load_catalysts(self.DESKX, self.NOW, fetch=fetch or self.fetch)
        return desk_brief.digest(self.DESKX, READ, self.NOW, catalysts=cat)

    def test_nvda_next_report_reaches_the_brief_and_ideas_prompts(self):
        from ops.jobs import desk_ideas
        d = self.inputs()
        nvda = [r for r in d['upcoming_catalysts']['rows'] if r.get('symbol') == 'NVDA']
        self.assertEqual(nvda, [{'kind': 'earnings', 'symbol': 'NVDA', 'why': 'in the news',
                                 'et': 'Tue 2026-11-17 after the close (16:00 ET)',
                                 'israel': 'Tue 2026-11-17 after 23:00 Israel', 'days': 8, 'status': 'upcoming',
                                 'eps_forecast': 2.49}])
        line = json.dumps(nvda[0], separators=(',', ':'))
        self.assertIn(line, desk_brief.prompt(d, []))
        self.assertIn(line, desk_ideas.prompt(d, []))
        self.assertEqual(d['upcoming_catalysts']['no_report_within_window'], ['SPY'])
        self.assertTrue(any(s['headline'].startswith('Upcoming catalysts') for s in d['sources']))

    def test_a_report_with_an_actual_eps_reads_reported_never_due_today(self):
        """#2522: a date-only report already out (its EPS printed) read "due today" because the EPS was not passed on."""
        from lab.calendars import earnings as earnings_calendar
        row = {**self.NASDAQ[0], 'time': 'time-not-supplied', 'eps': '$2.61'}
        out = earnings_calendar.earnings('NVDA', days=5, now=self.NOW, fetch=lambda day: [row] if day == '2026-11-09' else [])
        self.assertEqual(out['reports']['NVDA']['eps'], 2.61)
        cat = desk_brief.upcoming_catalysts(out, [], self.NOW, set())
        self.assertEqual([r['status'] for r in cat['rows'] if r['kind'] == 'earnings'], ['reported'])

    def test_a_large_book_never_crowds_out_the_news_names_and_crypto_is_not_looked_up(self):
        held = [{'symbol': f'E{i:02d}', 'asset_class': 'us_equity'} for i in range(25)] + \
               [{'symbol': 'BTCUSD', 'asset_class': 'crypto'}, {'symbol': 'ETH/USD'}]
        desk = {**self.DESKX, 'accounts': {'alpaca_positions': held}}
        self.assertNotIn('BTCUSD', desk_brief.catalyst_symbols(desk))
        self.assertEqual(desk_brief.catalyst_symbols(desk)[-1], 'NVDA')
        rows = desk_brief.load_catalysts(desk, self.NOW, fetch=self.fetch)['rows']
        self.assertIn('NVDA', [r.get('symbol') for r in rows])
        self.assertEqual(len(self.calls), len(set(self.calls)))   # each date read once across the batches

    def test_next_three_macro_releases_in_et_and_israel_time(self):
        macro = [r for r in self.inputs()['upcoming_catalysts']['rows'] if r['kind'] == 'macro']
        self.assertEqual([r['what'] for r in macro], ['Release 12', 'Release 13', 'Release 14'])
        self.assertEqual((macro[0]['et'], macro[0]['israel'], macro[0]['days']),
                         ('Thu 2026-11-12 08:30 ET', 'Thu 2026-11-12 15:30 Israel', 3))

    def test_a_large_ipo_is_its_own_kind_all_its_listing_day_and_takes_no_macro_slot(self):
        """#3054: ANT listed on 2026-11-19 and no prompt named it. An ``ipo`` calendar row (lab/calendars/ipos.py) is a
        day, not a time: it stays through that day and never displaces the next three macro releases."""
        ipo = {'at': '2026-11-09T14:30:00Z', 'label': 'IPO: Anthropic, PBC (ANT)', 'source': 'Nasdaq IPO calendar (EDGAR Online)',
               'kind': 'ipo', 'central': None, 'reference': '$81.3bn expected at $83.00 a share on NASDAQ Global Select'}
        out = desk_brief.upcoming_catalysts(None, [ipo, *self.CAL], self.NOW, set())   # NOW is 10:00 ET, after 09:30
        self.assertEqual([r['what'] for r in out['rows'] if r['kind'] == 'macro'], ['Release 12', 'Release 13', 'Release 14'])
        self.assertEqual([(r['what'], r['et'], r['days'], r['reference']) for r in out['rows'] if r['kind'] == 'ipo'],
                         [('IPO: Anthropic, PBC (ANT)', 'Mon 2026-11-09, time not given', 0, ipo['reference'])])

    def test_the_prompt_grows_by_at_most_1500_characters_and_a_full_desk_never_cuts_it(self):
        d = self.inputs()
        without = {k: v for k, v in d.items() if k != 'upcoming_catalysts'}
        without['sources'] = [s for s in d['sources'] if 'Upcoming catalysts' not in s['headline']]
        self.assertLessEqual(len(desk_brief.prompt(d, [])) - len(desk_brief.prompt(without, [])), 1500)
        full = {**d, 'positions': [{'symbol': 'X' * 200}] * 500}
        self.assertIn('"symbol":"NVDA"', desk_brief.prompt(full, []))

    def test_at_most_seven_earnings_and_three_macro_rows(self):
        reports = {'reports': {s: {'symbol': s, 'date': '2026-11-12', 'when': 'before the open'}
                               for s in ('AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO JPM V MA LLY'.split())}}
        out = desk_brief.upcoming_catalysts(reports, self.CAL, self.NOW, {'MSFT'})
        kinds = [r['kind'] for r in out['rows']]
        self.assertEqual((kinds.count('earnings'), kinds.count('macro')), (7, 3))
        self.assertIn('MSFT', [r.get('symbol') for r in out['rows']])   # held names win the cut on the same day

    def test_a_failed_calendar_is_named_never_an_empty_list(self):
        def down(day):
            self.calls.append(day)
            raise OSError('nasdaq down')
        d = self.inputs(fetch=down)
        cat = d['upcoming_catalysts']
        self.assertEqual(len(self.calls), 1)   # the rest fail at once, not after a timeout each
        self.assertEqual(cat['failed'][0], '2026-11-09')
        self.assertGreater(len(cat['failed']), 10)
        self.assertNotIn('earnings', [r['kind'] for r in cat['rows']])
        self.assertIn('"failed":["2026-11-09"', desk_brief.prompt(d, []))
        no_cal = desk_brief.upcoming_catalysts(None, None, self.NOW, set(), error='OSError')
        self.assertEqual((no_cal['earnings_error'], no_cal['macro_error']), ('OSError', 'calendar not served'))

    def test_a_name_whose_report_date_failed_is_never_called_clear(self):
        """Risk review of #2032: with only 2026-11-17 failing, NVDA was listed under no_report_within_window."""
        def fails_on_nvda_day(day):
            self.calls.append(day)
            if day == '2026-11-17':
                raise OSError('nasdaq down')
            return []
        d = self.inputs(fetch=fails_on_nvda_day)
        cat = d['upcoming_catalysts']
        self.assertEqual(cat['failed'][0], '2026-11-17')
        self.assertNotIn('no_report_within_window', cat)
        self.assertNotIn('no_report_within_window', desk_brief.prompt(d, []))
        self.assertNotIn('no_report_within_window', self.inputs(fetch=lambda day: (_ for _ in ()).throw(OSError()))['upcoming_catalysts'])
        errored = desk_brief.upcoming_catalysts({'reports': {}, 'none_within_days': ['NVDA']}, self.CAL, self.NOW, set(), error='OSError')
        self.assertNotIn('no_report_within_window', errored)


if __name__ == '__main__':
    unittest.main()
