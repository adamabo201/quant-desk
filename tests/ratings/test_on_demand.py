""""Rate this now" (#2941 step D, ops/jobs/ratings_fallback.rate_now, lab/ratings/on_demand.py): one stock outside the
book, the batch rater's prompt and check, at most five calls a UTC day, the desk-wide budget checked before the call,
and a rating that never reaches the book, the sleeve or any order path. The model is stubbed: no paid call."""
import json
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from lab.core import desk_db
from lab.ratings import on_demand, rater, store
from lab.trading import live_sleeves
from ops.jobs import common, ratings_fallback
from tests.ratings.test_ratings_fallback import ANSWER, NOW, Fake, bars, stored

OW = json.dumps({**json.loads(ANSWER), 'rating': 'OW', 'conviction': 0.9, 'target_pct': 30})


class RateNow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'desk.sqlite'
        self.cfg = common.LLMConfig(api_key='test', usd_in=2.0, usd_out=10.0, budget_usd=6.5)
        self.fakes = []

    def rate(self, symbol='ZZZT', text=OW, env=None, bars=bars):
        fake = Fake(text)
        self.fakes.append(fake)
        return ratings_fallback.rate_now(symbol, now=NOW, db=self.db, cfg=self.cfg, llm=common.OneCall(fake),
                                         bars=bars, env=env or {})

    def calls(self):
        return sum(f.calls for f in self.fakes)

    def rows(self, sql, *args):
        con = common.connect(self.db)
        try:
            return [tuple(r) for r in con.execute(sql, args)]
        finally:
            con.close()

    def test_a_name_outside_the_book_is_rated_with_the_batch_raters_prompt_and_kept_apart(self):
        code, body = self.rate()
        self.assertEqual((code, body['rating']['symbol'], body['rating']['rating'], body['used'], body['left']),
                         (200, 'ZZZT', 'OW', 1, 4))
        self.assertEqual(body['rating']['prompt_version'], rater.PROMPT_VERSION)  # the same prompt and contract
        fake = self.fakes[0]
        self.assertEqual(fake.format['json_schema']['schema'], rater.grammar_for(
            rater.sheet_for({'symbol': 'ZZZT', 'asset': 'stock'}, (NOW - timedelta(hours=12)).date(), bars, [], [], {})))
        self.assertEqual(self.rows("SELECT job, status FROM job_runs WHERE status = 'llm'"), [(on_demand.JOB, 'llm')])
        con = common.connect(self.db)
        try:
            self.assertEqual(on_demand.newest(con, 'ZZZT')['rating'], 'OW')
            self.assertEqual(store.newest(con), [])  # never in the book's table
        finally:
            con.close()

    def test_the_sixth_call_of_the_day_is_refused_before_any_call(self):
        for _ in range(5):
            self.assertEqual(self.rate()[0], 200)
        code, body = self.rate()
        self.assertEqual((code, body['error'], body['used'], body['left']), (429, 'daily_cap', 5, 0))
        self.assertIn('All 5 on-demand ratings of today (UTC) are used', body['reason'])
        self.assertEqual(self.calls(), 5)

    def test_a_failed_call_counts_and_a_refusal_before_the_call_does_not(self):
        self.assertEqual(self.rate('MSFT')[0], 409)  # in the book: no call, not counted
        self.assertEqual(self.rate(bars=lambda s: (_ for _ in ()).throw(KeyError(s)))[0], 422)  # no bars: no call
        self.assertEqual(self.calls(), 0)

        def boom(*a, **k):
            raise TimeoutError('slow')
        code, body = ratings_fallback.rate_now('ZZZT', now=NOW, db=self.db, cfg=self.cfg, llm=common.OneCall(boom),
                                               bars=bars, env={})
        self.assertEqual((code, body['error'], body['used']), (502, 'llm_error', 1))

    def test_the_desk_wide_budget_is_checked_before_the_call(self):
        con = common.connect(self.db)
        try:
            common.log_run(con, 'desk_ideas', NOW, 'llm', [], cost=6.49)
        finally:
            con.close()
        code, body = self.rate()
        self.assertEqual((code, body['error'], self.calls(), body['used']), (429, 'budget', 0, 0))
        self.assertIn('daily LLM budget', body['reason'])

    def test_off_a_book_name_a_coin_or_a_pair_is_refused_without_a_call(self):
        self.assertEqual(self.rate(env={'RATINGS_ON_DEMAND_PER_DAY': '0'})[1]['error'], 'off')
        self.assertEqual(self.rate('MSFT')[1]['error'], 'in_book')
        self.assertEqual(self.rate('ETH/USD')[1]['error'], 'bad_symbol')
        self.assertEqual(self.rate('ABC/USD')[1]['error'], 'bad_symbol')
        self.assertEqual(self.calls(), 0)

    def test_an_answer_that_breaks_the_contract_is_stored_nowhere(self):
        code, body = self.rate(text=json.dumps({**json.loads(OW), 'refs': ['news.made_up']}))
        self.assertEqual((code, body['error']), (422, 'refused'))
        con = common.connect(self.db)
        try:
            self.assertIsNone(on_demand.newest(con, 'ZZZT'))
        finally:
            con.close()

    def test_two_requests_at_once_cannot_both_pass_the_cap(self):
        with mock.patch.object(ratings_fallback, 'ON_DEMAND_LOCK', threading.Lock()) as lock:
            lock.acquire()  # a call in flight
            code, body = self.rate()
            lock.release()
        self.assertEqual((code, body['error'], self.calls()), (409, 'busy', 0))

    def test_an_on_demand_rating_never_reaches_the_sleeve_or_the_book(self):
        """The money-path guard: an Overweight made on demand, even for a name the sleeve's universe held, is in no
        list the ai-ratings sleeve, the scorecard, /api/ratings or the batch rater's due list reads."""
        con = common.connect(self.db)
        try:
            store.ingest(con, {'ratings': [stored('MSFT', NOW.strftime('%Y-%m-%dT%H:%M:%SZ'))]}, NOW)
        finally:
            con.close()
        self.assertEqual(self.rate()[0], 200)
        con = common.connect(self.db)
        try:
            on_demand.add(con, {**json.loads(OW), 'symbol': 'AAPL', 'at': NOW.strftime('%Y-%m-%dT%H:%M:%SZ'),
                                'model': 'm'}, None)  # even a book name's row stays out of the book
            self.assertEqual([r['symbol'] for r in store.newest(con)], ['MSFT'])
            self.assertEqual([r['symbol'] for r in store.view(con, NOW)['ratings']], ['MSFT'])
            due = ratings_fallback.due(con, NOW, [{'symbol': 'AAPL'}, {'symbol': 'ZZZT'}], 20)
            self.assertEqual([r['symbol'] for r in due], ['AAPL', 'ZZZT'])  # the book's age ignores on-demand rows
        finally:
            con.close()
        with mock.patch.object(desk_db, 'DB', self.db):
            newest = {r['symbol']: r for r in live_sleeves._stored_ratings()}
        self.assertEqual(set(newest), {'MSFT'})
        pick = live_sleeves.ratings_selection(newest, {'MSFT', 'AAPL', 'ZZZT'}, {}, {}, NOW)
        self.assertNotIn('ZZZT', pick['ranked'])
        self.assertNotIn('AAPL', pick['ranked'])


if __name__ == '__main__':
    unittest.main()
