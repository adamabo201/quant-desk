"""The production ratings fallback (ops/jobs/ratings_fallback.py, #2478): no call while the PC keeps the book fresh,
one Gemini call for the stalest name when it does not, and its own daily cap."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from lab.ratings import store
from ops.jobs import common, ratings_fallback

NOW = datetime.now(timezone.utc).replace(microsecond=0)  # the contract refuses a rating stamped in the future


def ago(days):
    return (NOW - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')


def bars(symbol):
    closes = [100.0]
    for i in range(1, 300):
        closes.append(closes[-1] * (1.0005 + 0.01 * (-1) ** i))
    return pd.DataFrame({'close': closes, 'volume': [1e6] * 300}, index=pd.bdate_range(end=NOW.date() - timedelta(days=1), periods=300))


def stored(symbol, at):
    return {'symbol': symbol, 'asset': 'stock', 'asof': at[:10], 'at': at, 'model': 'qwen3:14b',
            'prompt_version': 'a1b2c3d4e5', 'sheet_sha': 'ab' * 32,
            'street': {'counts': {'Buy': 0, 'Hold': 0, 'Sell': 0}, 'newest': None}, 'rating': 'N', 'conviction': 0.3,
            'target_pct': 1, 'thesis': 'Flat.', 'bear_case': 'None.', 'catalysts': [], 'street_stance': 'no-coverage',
            'street_reason': '', 'refs': ['px.ret_12m']}


class Fake:
    def __init__(self, text):
        self.text, self.calls = text, 0

    def __call__(self, cfg, system, prompt, response_format=None):
        self.calls += 1
        self.format = response_format
        return self.text, 900, 300


ANSWER = json.dumps({'rating': 'UW', 'conviction': 0.4, 'target_pct': -8, 'thesis': 'Lagging its sector (px.ret_3m).',
                     'bear_case': 'A rebound.', 'catalysts': [], 'street_stance': 'no-coverage', 'street_reason': '',
                     'refs': ['px.ret_3m']})


class Fallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'desk.sqlite'
        self.cfg = common.LLMConfig(api_key='test', usd_in=0.75, usd_out=3.75)

    def tearDown(self):
        self.tmp.cleanup()

    def seed(self, *rows):
        con = common.connect(self.db)
        try:
            store.ingest(con, {'ratings': list(rows)}, NOW)
        finally:
            con.close()

    def run_job(self, text=ANSWER, env=None):
        fake = Fake(text)
        res = ratings_fallback.run(now=NOW, db=self.db, cfg=self.cfg, llm=common.OneCall(fake), bars=bars,
                                   env=env or {})
        return res, fake

    def test_fresh_book_makes_no_call(self):
        self.seed(stored('MSFT', ago(6)))
        res, fake = self.run_job()
        self.assertEqual((res.status, fake.calls), ('idle', 0))
        con = common.connect(self.db)
        try:
            self.assertEqual(len(store.newest(con)), 1)  # the seed was stored: the book is fresh, not empty
        finally:
            con.close()

    def test_stalest_name_is_rerated_and_stored(self):
        self.seed(stored('MSFT', ago(12)), stored('XOM', ago(20)), stored('AAPL', ago(1)))
        res, fake = self.run_job()
        self.assertEqual((res.status, res.fired, fake.calls), ('llm', ['stale:XOM'], 1))
        self.assertEqual(fake.format['json_schema']['schema']['required'][0], 'rating')
        con = common.connect(self.db)
        try:
            xom = next(r for r in store.newest(con) if r['symbol'] == 'XOM')
        finally:
            con.close()
        self.assertEqual((xom['rating'], xom['at'], xom['model']), ('UW', NOW.strftime('%Y-%m-%dT%H:%M:%SZ'), self.cfg.model))

    def test_refused_answer_is_logged_not_stored(self):
        self.seed(stored('XOM', ago(20)))
        res, _ = self.run_job(json.dumps({**json.loads(ANSWER), 'refs': ['news.made_up']}))
        self.assertIn('answer refused', res.output)
        con = common.connect(self.db)
        try:
            self.assertEqual(store.newest(con)[0]['at'], ago(20))
        finally:
            con.close()

    def test_own_cap_skips_the_call(self):
        self.seed(stored('XOM', ago(20)))
        con = common.connect(self.db)
        try:
            common.log_run(con, 'ratings_fallback', NOW, 'llm', ['stale:MSFT'], cost=0.31)
        finally:
            con.close()
        res, fake = self.run_job(env={'RATINGS_FALLBACK_USD': '0.30'})
        self.assertEqual((res.status, fake.calls), ('budget_skip', 0))
        self.assertIn('RATINGS_FALLBACK_USD', res.output)


ROWS = [{'symbol': s, 'asset': 'stock', 'name': s, 'sector': 'Energy', 'sector_etf': 'XLE'}
        for s in ('AAPL', 'MSFT', 'XOM', 'ZZZ')]


def answer(custom_id, text=ANSWER, stop='end_turn', tokens=(800, 600)):
    from anthropic.types.messages import MessageBatchIndividualResponse
    message = {'id': f'msg_{custom_id}', 'type': 'message', 'role': 'assistant', 'model': 'claude-sonnet-5-5',
               'content': [{'type': 'text', 'text': text}], 'stop_reason': stop, 'stop_sequence': None,
               'usage': {'input_tokens': tokens[0], 'output_tokens': tokens[1]}}
    return MessageBatchIndividualResponse.model_validate(
        {'custom_id': custom_id, 'result': {'type': 'succeeded', 'message': message}})


def unanswered(custom_id, kind):
    from anthropic.types.messages import MessageBatchIndividualResponse
    result = {'type': kind}
    if kind == 'errored':
        result['error'] = {'type': 'error', 'error': {'type': 'api_error', 'message': 'overloaded'}}
    return MessageBatchIndividualResponse.model_validate({'custom_id': custom_id, 'result': result})


class FakeBatches:
    """The three Batches API calls the job makes, recorded; no network."""
    def __init__(self):
        self.created, self.status, self.results_for, self.retrieve_error = [], 'in_progress', [], None

    def create(self, requests):
        self.created.append(list(requests))
        return SimpleNamespace(id=f'msgbatch_{len(self.created)}', processing_status='in_progress')

    def retrieve(self, batch_id):
        if self.retrieve_error:
            raise self.retrieve_error
        counts = SimpleNamespace(processing=0 if self.status == 'ended' else 2, succeeded=0, errored=0)
        return SimpleNamespace(id=batch_id, processing_status=self.status, request_counts=counts)

    def results(self, batch_id):
        return iter(self.results_for)


class Batch(unittest.TestCase):
    """Batch mode (RATINGS_BATCH=1, #3163 step 2): submit, collect on a later pass, the same check, one costed row."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'desk.sqlite'
        self.cfg = common.LLMConfig.from_env({'ANTHROPIC_API_KEY': 'test', 'LAB_DAILY_LLM_BUDGET_USD': '6.50'},
                                             job='ratings_fallback')
        self.batches = FakeBatches()
        self.client = SimpleNamespace(messages=SimpleNamespace(batches=self.batches))
        self.env = {'RATINGS_BATCH': '1', 'RATINGS_FALLBACK_USD': '3'}

    def tearDown(self):
        self.tmp.cleanup()

    def seed(self, *rows):
        con = common.connect(self.db)
        try:
            store.ingest(con, {'ratings': list(rows)}, NOW)
        finally:
            con.close()

    def pass_(self, now=NOW, env=None, apply=True):
        return ratings_fallback.run_batch(now=now, db=self.db, apply=apply, cfg=self.cfg, client=self.client,
                                          bars=bars, env=self.env if env is None else env, rows=ROWS)

    def runs(self):
        con = common.connect(self.db)
        try:
            return [dict(zip(('status', 'tokens_in', 'tokens_out', 'cost_usd', 'output'), r)) for r in con.execute(
                "SELECT status, tokens_in, tokens_out, cost_usd, output FROM job_runs WHERE job = 'ratings_fallback' "
                'ORDER BY id')]
        finally:
            con.close()

    def sheets(self):
        con = common.connect(self.db)
        try:
            con.execute(ratings_fallback.SHEETS)
            return con.execute('SELECT COUNT(*) FROM rating_batch_sheets').fetchone()[0]
        finally:
            con.close()

    def test_submit_takes_every_due_name_never_rated_first(self):
        self.seed(stored('AAPL', ago(0.5)), stored('MSFT', ago(3)), stored('XOM', ago(12)))
        res = self.pass_()
        self.assertEqual((res.status, len(self.batches.created)), ('batch_open', 1))
        requests = self.batches.created[0]
        symbols = [r['params']['messages'][0]['content'].split(' ')[0] for r in requests]
        self.assertEqual(symbols, ['ZZZ', 'XOM', 'MSFT'])  # AAPL rated 12 hours ago is not due
        params = requests[0]['params']
        from lab.ratings import rater
        self.assertEqual((params['model'], params['system'], params['max_tokens'], params['output_config']['effort']),
                         ('claude-sonnet-5-5', rater.SYSTEM, ratings_fallback.BATCH_MAX_TOKENS, 'low'))
        self.assertEqual(params['output_config']['format']['type'], 'json_schema')
        self.assertIn('px.ret_3m', params['output_config']['format']['schema']['properties']['refs']['items']['enum'])
        [row] = self.runs()
        self.assertEqual(row['status'], 'batch_open')
        self.assertAlmostEqual(row['cost_usd'], res.cost)  # the worst case is booked at submit
        self.assertGreater(row['cost_usd'], 0)
        self.assertEqual(self.sheets(), 3)

    def test_pending_batch_logs_and_submits_nothing(self):
        self.pass_()
        res = self.pass_(NOW + timedelta(hours=4))
        self.assertEqual((res.status, len(self.batches.created)), ('batch_pending', 1))
        self.assertEqual([r['status'] for r in self.runs()], ['batch_open', 'batch_pending'])

    def test_collect_stores_checked_answers_and_costs_the_batch_once(self):
        self.seed(stored('AAPL', ago(0.5)), stored('MSFT', ago(3)), stored('XOM', ago(12)))
        self.pass_()
        bad = json.dumps({**json.loads(ANSWER), 'refs': ['news.made_up']})
        self.batches.status = 'ended'
        self.batches.results_for = [answer('r1'), answer('r0', bad), answer('r2', stop='refusal', tokens=(800, 10))]
        later = NOW + timedelta(minutes=1)
        res = self.pass_(later, env={**self.env, 'RATINGS_FALLBACK_USD': '0'})  # no room: collect only
        self.assertEqual(res.status, 'budget_skip')
        runs = self.runs()
        self.assertEqual([r['status'] for r in runs], ['llm', 'budget_skip'])
        t_in, t_out = 2400, 1210
        self.assertEqual((runs[0]['tokens_in'], runs[0]['tokens_out']), (t_in, t_out))
        self.assertAlmostEqual(runs[0]['cost_usd'], (t_in * 2.0 + t_out * 10.0) / 1e6 * 0.5)  # half the Sonnet rate
        doc = json.loads(runs[0]['output'])
        self.assertEqual((doc['stored'], doc['refused']), (1, 2))
        con = common.connect(self.db)
        try:
            newest = {r['symbol']: r for r in store.newest(con)}
        finally:
            con.close()
        self.assertEqual((newest['XOM']['rating'], newest['XOM']['model']), ('UW', 'claude-sonnet-5-5'))
        self.assertEqual(newest['MSFT']['at'], ago(3))  # refused by the model: nothing new stored
        self.assertNotIn('ZZZ', newest)  # refused by the check: nothing stored
        self.assertEqual(self.sheets(), 0)

    def test_errored_and_expired_store_nothing_and_cost_nothing(self):
        self.pass_()
        self.batches.status = 'ended'
        self.batches.results_for = [unanswered('r0', 'errored'), unanswered('r1', 'expired'),
                                    unanswered('r2', 'canceled'), unanswered('r3', 'expired')]
        self.pass_(NOW + timedelta(minutes=1), env={**self.env, 'RATINGS_FALLBACK_USD': '0'})
        first = self.runs()[0]
        self.assertEqual((first['status'], first['cost_usd']), ('batch_failed', 0))
        self.assertEqual(json.loads(first['output'])['unanswered'], {'errored': 1, 'expired': 2, 'canceled': 1})
        con = common.connect(self.db)
        try:
            self.assertEqual(store.newest(con), [])
        finally:
            con.close()

    def test_collect_then_submit_the_names_still_due(self):
        self.pass_()
        self.batches.status = 'ended'
        self.batches.results_for = [answer('r0')]  # AAPL rated; the other three expired silently
        res = self.pass_(NOW + timedelta(minutes=1))
        self.assertEqual((res.status, len(self.batches.created)), ('batch_open', 2))
        self.assertEqual(len(self.batches.created[1]), 3)
        self.assertEqual([r['status'] for r in self.runs()], ['llm', 'batch_open'])

    def test_cap_bounds_the_batch_at_its_worst_case(self):
        self.seed(stored('XOM', ago(20)))
        con = common.connect(self.db)
        try:
            common.log_run(con, 'ratings_fallback', NOW, 'llm', [], cost=0.31)
        finally:
            con.close()
        res = self.pass_(env={**self.env, 'RATINGS_FALLBACK_USD': '0.30'})
        self.assertEqual((res.status, self.batches.created), ('budget_skip', []))
        self.assertIn('RATINGS_FALLBACK_USD', res.output)
        one = ratings_fallback.worst_case(self.batches_request(), self.cfg)
        res = self.pass_(env={**self.env, 'RATINGS_FALLBACK_USD': str(0.31 + one * 1.5)})
        self.assertEqual((res.status, len(self.batches.created[0])), ('batch_open', 1))

    def batches_request(self):
        from lab.ratings import rater
        sheet = rater.sheet_for(ROWS[0], (NOW - timedelta(hours=12)).date(), bars, [], [], {})
        return ratings_fallback.request_for('r0', sheet, self.cfg)

    def test_batch_is_priced_at_half_the_model_rate(self):
        self.assertAlmostEqual(ratings_fallback.batch_cost('claude-sonnet-5-5', self.cfg, 1_000_000, 1_000_000), 6.0)
        self.assertAlmostEqual(ratings_fallback.batch_cost('claude-haiku-5-5', self.cfg, 1_000_000, 1_000_000), 0.30)

    def test_failed_submit_books_nothing(self):
        def boom(requests):
            raise ConnectionError('no route')
        self.batches.create = boom
        res = self.pass_()
        self.assertEqual(res.status, 'llm_error')
        self.assertEqual([(r['status'], r['cost_usd']) for r in self.runs()], [('llm_error', 0)])
        self.assertEqual(self.sheets(), 0)

    def test_unreachable_api_keeps_the_batch_open(self):
        self.pass_()
        self.batches.retrieve_error = ConnectionError('timeout')
        res = self.pass_(NOW + timedelta(hours=1))
        self.assertEqual((res.status, len(self.batches.created)), ('batch_error', 1))
        self.assertEqual(self.runs()[0]['status'], 'batch_open')

    def test_lost_batch_keeps_its_booking_and_frees_the_slot(self):
        import anthropic
        import httpx2
        self.pass_()
        booked = self.runs()[0]['cost_usd']
        self.batches.retrieve_error = anthropic.NotFoundError(
            'not found', response=httpx2.Response(404, request=httpx2.Request('GET', 'https://api.anthropic.com')),
            body=None)
        self.pass_(NOW + timedelta(hours=1), env={**self.env, 'RATINGS_FALLBACK_USD': '0'})
        first = self.runs()[0]
        self.assertEqual((first['status'], first['cost_usd']), ('batch_lost', booked))
        self.assertEqual(self.sheets(), 0)

    def test_dry_run_and_no_key_submit_nothing(self):
        res = self.pass_(apply=False)
        self.assertEqual((res.status, self.batches.created), ('checked', []))
        self.cfg = common.LLMConfig.from_env({}, job='ratings_fallback')
        self.assertEqual((self.pass_().status, self.batches.created), ('no_llm', []))

    def test_scheduler_entry_point_switches_on_the_env(self):
        res = ratings_fallback.run(now=NOW, db=self.db, cfg=self.cfg, client=self.client, bars=bars,
                                   env={'RATINGS_BATCH': '0'}, llm=common.OneCall(Fake(ANSWER)))
        self.assertEqual((res.status, self.batches.created), ('idle', []))  # single-name mode: nothing stale
        with mock.patch.object(ratings_fallback, 'book', return_value=ROWS[:1]):
            res = ratings_fallback.run(now=NOW, db=self.db, cfg=self.cfg, client=self.client, bars=bars, env=self.env)
        self.assertEqual((res.status, len(self.batches.created)), ('batch_open', 1))


if __name__ == '__main__':
    unittest.main()
