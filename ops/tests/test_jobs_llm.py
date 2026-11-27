"""ops/jobs/common.py's endpoint choice: Google AI Studio's OpenAI-compatible layer as a provider and as the fallback
when no Anthropic key is set, and the chat URL of each base. No request leaves the process: the transport is faked."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ops.jobs import common  # noqa: E402

GOOGLE = 'https://generativelanguage.googleapis.com/v1beta/openai'


class Choice(unittest.TestCase):
    def test_gemini_provider(self):
        cfg = common.LLMConfig.from_env({'LAB_LLM_PROVIDER': 'gemini', 'GEMINI_API_KEY': 'g'})
        self.assertEqual((cfg.provider, cfg.base_url, cfg.api_key, cfg.model), ('gemini', GOOGLE, 'g', 'gemini-3.6-flash'))
        self.assertIn((cfg.usd_in, cfg.usd_out), (common.PRICES['gemini'], common.GEMINI_PRICE_STEP[1]))
        own = common.LLMConfig.from_env({'LAB_LLM_PROVIDER': 'gemini', 'OPENAI_API_KEY': 'o', 'LAB_LLM_MODEL': 'gemini-x',
                                         'GEMINI_BASE_URL': 'https://proxy.example/v1beta/openai/'})
        self.assertEqual((own.api_key, own.model, own.base_url), ('o', 'gemini-x', 'https://proxy.example/v1beta/openai'))

    def test_current_gemini_model_and_list_price(self):
        # #2271: gemini-3.5-flash left AI Studio; 3.6 Flash lists $0.75/$3.75 through 2026-12-31, then $1.50/$7.50.
        # Vertex retires 3.6 Flash on 2026-11-19, so its fallback defaults to 3.8 Flash at the same list price.
        env = {'GEMINI_API_KEY': 'g', 'LAB_LLM_VERTEX_PROJECT': 'p'}
        cfg = common.LLMConfig.from_env(env, today=date(2026, 12, 31))
        self.assertEqual((cfg.model, cfg.vertex_model, cfg.usd_in, cfg.usd_out),
                         ('gemini-3.6-flash', 'google/gemini-3.8-flash', 0.75, 3.75))
        later = common.LLMConfig.from_env(env, today=date(2027, 1, 1))
        self.assertEqual((later.usd_in, later.usd_out), (1.50, 7.50))
        pinned = common.LLMConfig.from_env({**env, 'LAB_LLM_MODEL': 'gemini-x', 'LAB_LLM_USD_PER_MTOK_OUT': '9'},
                                           today=date(2027, 1, 1))
        self.assertEqual((pinned.model, pinned.vertex_model, pinned.usd_out), ('gemini-x', 'google/gemini-x', 9.0))
        own = common.LLMConfig.from_env({**env, 'LAB_LLM_VERTEX_MODEL': 'google/gemini-y'})
        self.assertEqual(own.vertex_model, 'google/gemini-y')
        self.assertEqual(common.LLMConfig.from_env({'ANTHROPIC_API_KEY': 'a'}, today=date(2027, 1, 1)).usd_out, 10.0)

    def test_fallback_when_no_anthropic_key(self):
        cfg = common.LLMConfig.from_env({'GEMINI_API_KEY': 'g'})
        self.assertEqual((cfg.provider, cfg.api_key, cfg.model), ('gemini', 'g', 'gemini-3.6-flash'))
        primary = common.LLMConfig.from_env({'GEMINI_API_KEY': 'g', 'ANTHROPIC_API_KEY': 'a'})
        self.assertEqual((primary.provider, primary.api_key, primary.model), ('anthropic', 'a', 'claude-sonnet-5-5'))
        none = common.LLMConfig.from_env({})
        self.assertEqual((none.provider, none.api_key), ('anthropic', ''))
        pinned = common.LLMConfig.from_env({'GEMINI_API_KEY': 'g', 'LAB_LLM_BASE_URL': 'https://api.anthropic.com'})
        self.assertEqual(pinned.provider, 'anthropic')  # an explicit base never falls over to another vendor

    def test_openai_base_url_env(self):
        cfg = common.LLMConfig.from_env({'LAB_LLM_PROVIDER': 'openai', 'OPENAI_API_KEY': 'k', 'OPENAI_BASE_URL': GOOGLE + '/'})
        self.assertEqual(cfg.base_url, GOOGLE)
        self.assertEqual(common.LLMConfig.from_env({'LAB_LLM_PROVIDER': 'openai'}).base_url, 'https://api.openai.com')

    def test_chat_url(self):
        self.assertEqual(common.chat_url(GOOGLE), GOOGLE + '/chat/completions')
        self.assertEqual(common.chat_url(GOOGLE + '/'), GOOGLE + '/chat/completions')
        self.assertEqual(common.chat_url('https://api.openai.com'), 'https://api.openai.com/v1/chat/completions')
        self.assertEqual(common.chat_url('https://x.example/v1'), 'https://x.example/v1/chat/completions')


class Transport(unittest.TestCase):
    def test_gemini_request_shape(self):
        seen = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, *a):
                return json.dumps({'choices': [{'message': {'content': 'ok'}}],
                                   'usage': {'prompt_tokens': 12, 'completion_tokens': 3}}).encode()

        def urlopen(req, timeout):
            seen.update(url=req.full_url, auth=req.get_header('Authorization'), body=json.loads(req.data))
            return Resp()

        cfg = common.LLMConfig.from_env({'GEMINI_API_KEY': 'g'})
        with mock.patch.object(common.urllib.request, 'urlopen', urlopen):
            out = common.http_call(cfg, 'sys', 'hello')
        self.assertEqual(out, ('ok', 12, 3, 'aistudio:gemini-3.6-flash', None))
        self.assertEqual(seen['url'], GOOGLE + '/chat/completions')
        self.assertEqual(seen['auth'], 'Bearer g')
        self.assertEqual(seen['body']['model'], 'gemini-3.6-flash')
        self.assertEqual([m['role'] for m in seen['body']['messages']], ['system', 'user'])

    def test_anthropic_call_sets_low_effort_and_skips_thinking(self):
        seen = {}

        def post(url, headers, body):
            seen.update(url=url, key=headers['x-api-key'], body=body)
            return {'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': '{"ok": 1}'}],
                    'usage': {'input_tokens': 20, 'output_tokens': 7}}

        cfg = common.LLMConfig.from_env({'ANTHROPIC_API_KEY': 'a'})
        with mock.patch.object(common, '_post', post):
            out = common.http_call(cfg, 'sys', 'hello')
        self.assertEqual(out, ('{"ok": 1}', 20, 7))
        self.assertEqual((seen['url'], seen['key']), ('https://api.anthropic.com/v1/messages', 'a'))
        self.assertEqual(seen['body']['output_config'], {'effort': 'low'})

    def test_one_call_cap_holds_on_the_fallback(self):
        calls = []
        llm = common.OneCall(lambda cfg, s, p: calls.append(cfg.provider) or ('x', 1, 1))
        cfg = common.LLMConfig.from_env({'GEMINI_API_KEY': 'g'})
        llm(cfg, 's', 'p')
        with self.assertRaises(common.CallCapExceeded):
            llm(cfg, 's', 'p')
        self.assertEqual(calls, ['gemini'])


class Vertex(unittest.TestCase):
    """``gemini``: AI Studio first, Vertex AI once on AI Studio's 429, inside the one call; ``vertex``: Vertex alone."""
    ENV = {'LAB_LLM_PROVIDER': 'gemini', 'GEMINI_API_KEY': 'g', 'LAB_LLM_VERTEX_PROJECT': 'desk-prod'}
    VERTEX = 'https://aiplatform.googleapis.com/v1/projects/desk-prod/locations/global/endpoints/openapi/chat/completions'

    def setUp(self):
        super().setUp()
        self._err_patch = mock.patch('sys.stderr', new_callable=io.StringIO)
        self.stderr_mock = self._err_patch.start()

    def tearDown(self):
        self._err_patch.stop()
        super().tearDown()

    def poster(self, *statuses):
        """A ``post`` that answers each call with the next status: 200 is a chat answer, anything else an HTTPError."""
        calls, queue = [], list(statuses)

        def post(url, headers, body):
            calls.append((url, headers['Authorization'], body['model']))
            code = queue.pop(0)
            if code != 200:
                raise urllib.error.HTTPError(url, code, 'refused', {}, None)
            return {'choices': [{'message': {'content': 'draft'}}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}
        return post, calls

    def test_routing(self):
        cfg = common.LLMConfig.from_env(self.ENV)
        self.assertEqual((cfg.base_url, cfg.vertex_model, cfg.vertex_url), (GOOGLE, 'google/gemini-3.8-flash', self.VERTEX))
        regional = common.LLMConfig.from_env({**self.ENV, 'LAB_LLM_VERTEX_REGION': 'europe-west4'})
        self.assertTrue(regional.vertex_url.startswith(
            'https://europe-west4-aiplatform.googleapis.com/v1/projects/desk-prod/locations/europe-west4/'))
        own = common.LLMConfig.from_env({**self.ENV, 'LAB_LLM_VERTEX_MODEL': 'google/gemini-x'})
        self.assertEqual(own.vertex_model, 'google/gemini-x')
        self.assertEqual(common.LLMConfig.from_env({'ANTHROPIC_API_KEY': 'a', 'LAB_LLM_VERTEX_PROJECT': 'p'}).vertex_project, '')

    def test_ai_studio_answers_and_vertex_is_not_called(self):
        post, calls = self.poster(200)
        out = common.google_call(common.LLMConfig.from_env(self.ENV), 's', 'p', post=post, token=lambda: 't')
        self.assertEqual(out, ('draft', 10, 5, 'aistudio:gemini-3.6-flash', None))
        self.assertEqual(calls, [(GOOGLE + '/chat/completions', 'Bearer g', 'gemini-3.6-flash')])

    def test_response_format_is_included_in_body(self):
        bodies = []
        post = self.poster(200)[0]

        def spy(url, headers, body):
            bodies.append(body)
            return post(url, headers, body)

        schema = {'type': 'json_schema', 'json_schema': {'name': 'test', 'strict': True}}
        common.google_call(common.LLMConfig.from_env(self.ENV), 's', 'p', post=spy, token=lambda: 't',
                           response_format=schema)
        self.assertEqual(bodies[0].get('response_format'), schema)

    def test_every_gemini_call_asks_for_low_reasoning(self):
        # Gemini counts its reasoning in max_tokens: at the default a desk brief was cut off mid-JSON and refused (#1648).
        bodies = []
        post = self.poster(429, 200)[0]

        def spy(url, headers, body):
            bodies.append(body)
            return post(url, headers, body)
        common.google_call(common.LLMConfig.from_env(self.ENV), 's', 'p', post=spy, token=lambda: 't')
        self.assertEqual([b['reasoning_effort'] for b in bodies], ['low', 'low'])

    def test_a_429_falls_back_to_vertex_once_with_the_service_token(self):
        post, calls = self.poster(429, 200)
        out = common.google_call(common.LLMConfig.from_env(self.ENV), 's', 'p', post=post, token=lambda: 't')
        self.assertIn('aistudio HTTPError 429: falling back to vertex', self.stderr_mock.getvalue())
        self.assertEqual(out[3], 'vertex:google/gemini-3.8-flash')
        self.assertEqual(calls[1], (self.VERTEX, 'Bearer t', 'google/gemini-3.8-flash'))
        self.assertEqual([c[1] for c in calls], ['Bearer g', 'Bearer t'])

    def test_any_ai_studio_error_falls_back_once_and_none_without_a_project(self):
        # #1648 A2: any AI Studio error (4xx, 5xx), not only a 429, goes once to Vertex when a project is set.
        for code in (500, 400):
            post, calls = self.poster(code, 200)
            out = common.google_call(common.LLMConfig.from_env(self.ENV), 's', 'p', post=post, token=lambda: 't')
            self.assertEqual((out[3], len(calls)), ('vertex:google/gemini-3.8-flash', 2), code)
        post, calls = self.poster(429, 200)
        with self.assertRaises(urllib.error.HTTPError):
            common.google_call(common.LLMConfig.from_env({**self.ENV, 'LAB_LLM_VERTEX_PROJECT': ''}), 's', 'p',
                               post=post, token=lambda: 't')
        self.assertEqual(len(calls), 1)

    def test_a_429_fallback_is_one_call_and_logs_vertex(self):
        post, calls = self.poster(429, 200)
        res, model = self.run_once(common.LLMConfig.from_env(self.ENV), post)
        self.assertEqual((res.status, len(calls), model), ('llm', 2, 'vertex:google/gemini-3.8-flash'))

    def test_a_vertex_error_is_logged_not_retried(self):
        post, calls = self.poster(429, 503)
        res, model = self.run_once(common.LLMConfig.from_env(self.ENV), post)
        self.assertEqual((res.status, len(calls), model), ('llm_error', 2, 'gemini-3.6-flash'))

    def test_vertex_alone_needs_no_key_and_the_run_logs_its_backend(self):
        cfg = common.LLMConfig.from_env({'LAB_LLM_PROVIDER': 'vertex', 'GEMINI_API_KEY': 'ignored',
                                         'LAB_LLM_VERTEX_PROJECT': 'desk-prod'})
        self.assertEqual((cfg.api_key, cfg.ready), ('', True))
        post, calls = self.poster(200)
        res, model = self.run_once(cfg, post)
        self.assertEqual((res.status, [c[0] for c in calls], model), ('llm', [self.VERTEX], 'vertex:google/gemini-3.8-flash'))
        self.assertFalse(common.LLMConfig.from_env({'LAB_LLM_PROVIDER': 'vertex'}).ready)

    def test_vertex_token_prefers_the_env_override(self):
        self.assertEqual(common.vertex_token({'LAB_LLM_VERTEX_TOKEN': 'local'}), 'local')

    def run_once(self, cfg, post):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'desk.sqlite'
            res = common.run_job('j', {}, lambda i: ['x'], lambda i, f: 'p', 's', db=db, cfg=cfg,
                                 now=datetime(2026, 10, 30, 12, tzinfo=timezone.utc),
                                 llm=common.OneCall(lambda c, s, p: common.google_call(c, s, p, post=post, token=lambda: 't')))
            con = common.connect(db)
            try:
                return res, con.execute('SELECT model FROM job_runs').fetchone()[0]
            finally:
                con.close()



class RunRecord(unittest.TestCase):
    """What a run records (#2270): why AI Studio fell over, latency, the prompt kept under its hash, a run id the
    acted row shares, and 0 USD for an AI Studio (free-tier) answer."""
    ENV = Vertex.ENV
    NOW = datetime(2026, 11, 11, 14, 30, tzinfo=timezone.utc)

    def setUp(self):
        self._err = mock.patch('sys.stderr', new_callable=io.StringIO)
        self._err.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'desk.sqlite'

    def tearDown(self):
        self._err.stop()
        self.tmp.cleanup()

    def post(self, *answers):
        queue = list(answers)

        def post(url, headers, body):
            a = queue.pop(0)
            if isinstance(a, BaseException):
                raise a
            return {'choices': [{'message': {'content': 'draft'}}], 'usage': {'prompt_tokens': 1000, 'completion_tokens': 500}}
        return post

    def run_once(self, post, env=None, system='s', prompt='p'):
        cfg = common.LLMConfig.from_env(env or self.ENV)
        llm = common.OneCall(lambda c, s, p, **kw: common.google_call(c, s, p, post=post, token=lambda: 't', **kw))
        res = common.run_job('desk_brief', {}, lambda i: ['x'], lambda i, f: prompt, system, db=self.db, cfg=cfg,
                             now=self.NOW, llm=llm)
        return res, self.rows()

    def rows(self, table='job_runs'):
        con = common.connect(self.db)
        try:
            return [dict(r) for r in con.execute(f'SELECT * FROM {table} ORDER BY rowid')]
        finally:
            con.close()

    @staticmethod
    def http(code, status=None):
        body = json.dumps({'error': {'code': code, 'message': 'key AIza-secret quota', 'status': status}}).encode()
        return urllib.error.HTTPError('https://x/chat', code, 'refused', {}, io.BytesIO(body) if status else None)

    def test_the_fallback_reason_is_recorded_without_the_message(self):
        res, rows = self.run_once(self.post(self.http(429, 'RESOURCE_EXHAUSTED'), None))
        self.assertEqual((res.status, rows[0]['model']), ('llm', 'vertex:' + common.LLMConfig.from_env(self.ENV).vertex_model))
        self.assertEqual(rows[0]['fallback'], 'aistudio HTTPError 429 RESOURCE_EXHAUSTED')
        self.assertNotIn('secret', rows[0]['fallback'])

    def test_each_fallback_kind_has_a_reason(self):
        self.assertEqual(common.fallback_reason(self.http(404)), 'aistudio HTTPError 404')
        self.assertEqual(common.fallback_reason(urllib.error.URLError(ConnectionRefusedError(111, 'x'))),
                         'aistudio URLError ConnectionRefusedError')
        self.assertEqual(common.fallback_reason(TimeoutError('read')), 'aistudio TimeoutError')
        _, rows = self.run_once(self.post(None), env={'LAB_LLM_PROVIDER': 'gemini', 'LAB_LLM_VERTEX_PROJECT': 'p'})
        self.assertEqual(rows[0]['fallback'], 'aistudio skipped: no GEMINI_API_KEY')

    def test_a_vertex_error_keeps_the_ai_studio_reason(self):
        res, rows = self.run_once(self.post(self.http(404, 'NOT_FOUND'), self.http(503)))
        self.assertEqual((res.status, rows[0]['fallback']), ('llm_error', 'aistudio HTTPError 404 NOT_FOUND'))
        self.assertIsNotNone(rows[0]['latency_ms'])

    def test_ai_studio_answers_cost_nothing_and_vertex_answers_are_priced(self):
        res, rows = self.run_once(self.post(None))
        self.assertEqual((res.cost, rows[0]['cost_usd'], rows[0]['fallback']), (0.0, 0.0, None))
        self.assertEqual((rows[0]['tokens_in'], rows[0]['tokens_out']), (1000, 500))
        paid = common.LLMConfig.from_env({**self.ENV, 'LAB_LLM_AISTUDIO_FREE': '0'})
        self.assertFalse(paid.aistudio_free)

    def test_a_vertex_answer_is_priced(self):
        _, rows = self.run_once(self.post(self.http(429), None))
        self.assertEqual(rows[0]['cost_usd'], common.LLMConfig.from_env(self.ENV).cost(1000, 500))

    def test_latency_and_prompt_hash_are_recorded_and_the_prompt_is_kept_redacted(self):
        env = {**self.ENV, 'ALPACA_STRATEGY_SECRET': 'sk-very-secret-value'}
        with mock.patch.dict('os.environ', env):
            _, rows = self.run_once(self.post(None), system='sys', prompt='ctx sk-very-secret-value from a@b.example')
        self.assertIsInstance(rows[0]['latency_ms'], int)
        kept = self.rows('llm_prompts')
        self.assertEqual([k['prompt_hash'] for k in kept], [rows[0]['prompt_hash']])
        self.assertEqual(kept[0]['prompt'], 'ctx [redacted:ALPACA_STRATEGY_SECRET] from [email]')
        self.assertEqual(kept[0]['system'], 'sys')

    def test_the_prompt_store_is_bounded(self):
        con = common.connect(self.db)
        try:
            old = self.NOW - timedelta(days=common.PROMPT_KEEP_DAYS + 1)
            common.save_prompt(con, 'j', old, 's', 'old', env={})
            with mock.patch.object(common, 'PROMPT_KEEP_ROWS', 2):
                for n in range(3):
                    common.save_prompt(con, 'j', self.NOW + timedelta(minutes=n), 's', f'p{n}', env={})
            kept = [r[0] for r in con.execute('SELECT prompt FROM llm_prompts ORDER BY last_at')]
            again = common.save_prompt(con, 'j', self.NOW + timedelta(minutes=9), 's', 'p2', env={})
            self.assertEqual(con.execute('SELECT COUNT(*) FROM llm_prompts WHERE prompt_hash = ?', (again,)).fetchone()[0], 1)
        finally:
            con.close()
        self.assertEqual(kept, ['p1', 'p2'])

    def test_the_ideas_prompts_outlive_the_prune_for_their_journal(self):
        # #2483: a scored idea is joined to the prompt it was written from, weeks later; other jobs' prompts still go.
        con = common.connect(self.db)
        try:
            old = self.NOW - timedelta(days=common.PROMPT_KEEP_DAYS + 30)
            common.save_prompt(con, 'desk_ideas', old, 's', 'ideas then', env={})
            common.save_prompt(con, 'desk_brief', old, 's', 'brief then', env={})
            with mock.patch.object(common, 'PROMPT_KEEP_ROWS', 1):
                common.save_prompt(con, 'desk_brief', self.NOW, 's', 'brief now', env={})
            kept = {r[0] for r in con.execute('SELECT prompt FROM llm_prompts')}
            gone = self.NOW + timedelta(days=common.PROMPT_KEEP_LONG['desk_ideas'] + 1)
            common.save_prompt(con, 'desk_brief', gone, 's', 'brief later', env={})
            later = {r[0] for r in con.execute('SELECT prompt FROM llm_prompts')}
        finally:
            con.close()
        self.assertEqual(kept, {'ideas then', 'brief now'})
        self.assertNotIn('ideas then', later)

    def test_the_acted_row_shares_the_run_id_of_the_answer(self):
        res, _ = self.run_once(self.post(None))
        common.log_event('desk_brief', 'acted', 'stored brief', self.db, self.NOW)
        common.log_event('desk_brief', 'load_error', 'later', self.db, self.NOW + timedelta(hours=1))
        rows = self.rows()
        self.assertTrue(res.run_id)
        self.assertEqual([r['run_id'] == res.run_id for r in rows], [True, True, False])

    def test_an_old_job_runs_table_gains_the_new_columns(self):
        import sqlite3
        con = sqlite3.connect(self.db)
        con.execute(common.SCHEMA.split(',' + chr(10) + '    run_id')[0] + ') STRICT')
        con.execute("INSERT INTO job_runs(job, started_at, day, status, triggers) VALUES ('j', 't', 'd', 'idle', '[]')")
        con.commit()
        con.close()
        res, rows = self.run_once(self.post(None))
        self.assertEqual((rows[0]['run_id'], rows[1]['run_id']), (None, res.run_id))


class PerJob(unittest.TestCase):
    """#3163 step 1: a job's own model, effort and price (``LAB_LLM_MODEL_<JOB>``, ``LAB_LLM_EFFORT_<JOB>``,
    ``PRICES_BY_MODEL``), and the month's spend for Settings."""
    ENV = {'ANTHROPIC_API_KEY': 'a', 'LAB_LLM_MODEL_FORECASTER': 'claude-opus-5-5', 'LAB_LLM_EFFORT_FORECASTER': 'medium'}

    def test_a_job_takes_its_own_model_effort_and_price(self):
        cfg = common.LLMConfig.from_env(self.ENV, job='forecaster')
        self.assertEqual((cfg.model, cfg.effort, cfg.usd_in, cfg.usd_out), ('claude-opus-5-5', 'medium', 4.0, 20.0))
        other = common.LLMConfig.from_env(self.ENV, job='desk_brief')
        self.assertEqual((other.model, other.effort, other.usd_in, other.usd_out), ('claude-sonnet-5-5', 'low', 2.0, 10.0))
        self.assertEqual(common.LLMConfig.from_env(self.ENV).model, 'claude-sonnet-5-5')  # no job: the desk-wide model

    def test_a_known_model_wins_over_env_prices_and_an_unknown_one_keeps_them(self):
        env = {**self.ENV, 'LAB_LLM_USD_PER_MTOK_IN': '1', 'LAB_LLM_USD_PER_MTOK_OUT': '5'}
        self.assertEqual(common.LLMConfig.from_env(env, job='forecaster').usd_out, 20.0)
        unknown = common.LLMConfig.from_env({**env, 'LAB_LLM_MODEL_FORECASTER': 'claude-next'}, job='forecaster')
        self.assertEqual((unknown.usd_in, unknown.usd_out), (1.0, 5.0))
        bare = common.LLMConfig.from_env({'ANTHROPIC_API_KEY': 'a', 'LAB_LLM_MODEL': 'claude-next'})
        self.assertEqual((bare.usd_in, bare.usd_out), common.PRICES['anthropic'])
        haiku = common.LLMConfig.from_env({'ANTHROPIC_API_KEY': 'a', 'LAB_LLM_MODEL': 'claude-haiku-5-5'})
        self.assertEqual((haiku.usd_in, haiku.usd_out), (0.10, 0.50))

    def test_an_unknown_effort_falls_back_to_low(self):
        cfg = common.LLMConfig.from_env({**self.ENV, 'LAB_LLM_EFFORT_FORECASTER': 'ultra'}, job='forecaster')
        self.assertEqual(cfg.effort, 'low')
        self.assertEqual(common.LLMConfig.from_env({'LAB_LLM_EFFORT': 'HIGH'}).effort, 'high')

    def test_run_job_sends_the_jobs_model_and_effort_and_prices_its_answer(self):
        seen = {}

        def post(url, headers, body):
            seen.update(body)
            return {'content': [{'type': 'text', 'text': 'ok'}], 'usage': {'input_tokens': 1_000_000, 'output_tokens': 100_000}}

        with tempfile.TemporaryDirectory() as d, mock.patch.dict('os.environ', self.ENV, clear=True), \
                mock.patch.object(common, '_post', post):
            db = Path(d) / 'desk.sqlite'
            res = common.run_job('forecaster', {}, lambda i: ['x'], lambda i, f: 'p', 's', db=db,
                                 now=datetime(2026, 11, 22, 6, tzinfo=timezone.utc))
        self.assertEqual((seen['model'], seen['output_config']), ('claude-opus-5-5', {'effort': 'medium'}))
        self.assertAlmostEqual(res.cost, 4.0 + 2.0)

    def test_the_month_sums_only_the_current_utc_month(self):
        with tempfile.TemporaryDirectory() as d:
            con = common.connect(Path(d) / 'desk.sqlite')
            try:
                for at, job, usd in (('2026-10-31T23:59:00+00:00', 'forecaster', 9.0),
                                     ('2026-11-01T00:00:00+00:00', 'forecaster', 0.25),
                                     ('2026-11-21T06:00:00+00:00', 'desk_ideas', 0.5),
                                     ('2026-11-22T06:00:00+00:00', 'forecaster', 0.25),
                                     ('2026-12-01T00:00:00+00:00', 'forecaster', 7.0)):
                    common.log_run(con, job, datetime.fromisoformat(at), 'llm', ['x'], model='m', cost=usd)
                view = common.month_spend(con, datetime(2026, 11, 22, 12, tzinfo=timezone.utc))
            finally:
                con.close()
        self.assertEqual((view['month'], view['usd'], view['credit_usd']), ('2026-11', 1.0, common.MONTHLY_CREDIT_USD))
        self.assertEqual([(r['job'], r['calls'], r['usd']) for r in view['jobs']], [('desk_ideas', 1, 0.5), ('forecaster', 2, 0.5)])


if __name__ == '__main__':
    unittest.main()
