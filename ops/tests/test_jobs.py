"""ops/jobs: the deterministic triggers, the daily LLM budget breaker, the one-call-per-run cap, the schedule, the
apply paths (forecasts post, anomaly and activity rows) and the Live Control Tower."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ops.jobs import common, control_tower, coordination, desk_analyst, forecaster, schedule  # noqa: E402

NOW = datetime(2026, 10, 29, 15, 0, tzinfo=timezone.utc)


class Fake:
    """A transport that counts calls and answers with fixed text and usage."""
    def __init__(self, text='draft', tokens_in=1000, tokens_out=200):
        self.calls, self.text, self.usage = 0, text, (tokens_in, tokens_out)

    def __call__(self, cfg, system, prompt):
        self.calls += 1
        return self.text, *self.usage


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'desk.sqlite'

    def tearDown(self):
        self.tmp.cleanup()

    def cfg(self, **kw):
        return common.LLMConfig(api_key='test', **kw)

    def run_fired(self, cfg=None, fake=None, job='j'):
        fake = fake or Fake()
        res = common.run_job(job, {}, lambda i: ['x'], lambda i, f: 'p' * 300, 'sys', db=self.db,
                             cfg=cfg or self.cfg(), llm=common.OneCall(fake), now=NOW)
        return res, fake

    def query(self, sql, *args):
        con = common.connect(self.db)
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()

    def rows(self):
        return self.query('SELECT * FROM job_runs ORDER BY id')


class RunLoop(Base):
    def test_nothing_fired_logs_a_zero_token_run_and_makes_no_call(self):
        fake = Fake()
        res = common.run_job('j', {}, lambda i: [], lambda i, f: 'p', 'sys', db=self.db, cfg=self.cfg(),
                             llm=common.OneCall(fake), now=NOW)
        self.assertEqual((res.status, fake.calls), ('idle', 0))
        [row] = self.rows()
        self.assertEqual((row['status'], row['tokens_in'], row['tokens_out'], row['cost_usd']), ('idle', 0, 0, 0.0))
        self.assertEqual(common.report('j', res), 0)

    def test_fired_makes_one_call_and_logs_its_cost(self):
        res, fake = self.run_fired()
        self.assertEqual((res.status, fake.calls), ('llm', 1))
        [row] = self.rows()
        self.assertAlmostEqual(row['cost_usd'], (1000 * 3 + 200 * 15) / 1e6)
        self.assertEqual(row['day'], '2026-10-29')

    def test_checks_that_need_no_judgment_cost_nothing(self):
        fake = Fake()
        res = common.run_job('j', {}, lambda i: ['x'], lambda i, f: 'p', 's', db=self.db, cfg=self.cfg(),
                             llm=common.OneCall(fake), now=NOW, needs_llm=lambda fired: False)
        self.assertEqual((res.status, res.fired, fake.calls), ('checked', ['x'], 0))
        self.assertEqual(self.rows()[0]['tokens_in'], 0)

    def test_a_second_call_in_one_run_is_refused(self):
        one = common.OneCall(Fake())
        one(self.cfg(), 's', 'p')
        with self.assertRaises(common.CallCapExceeded):
            one(self.cfg(), 's', 'p')

    def test_a_job_that_calls_twice_fails_loudly(self):
        def greedy(cfg, system, prompt):
            return llm(cfg, system, prompt)   # a transport that tries a nested second call
        llm = common.OneCall(greedy)
        with self.assertRaises(common.CallCapExceeded):
            common.run_job('j', {}, lambda i: ['x'], lambda i, f: 'p', 's', db=self.db, cfg=self.cfg(), llm=llm,
                           now=NOW)

    def test_budget_breaker_trips_before_any_spend(self):
        res, fake = self.run_fired(cfg=self.cfg(budget_usd=0.01))   # worst case ~0.0155 with 1024 max tokens
        self.assertEqual((res.status, fake.calls), ('budget_skip', 0))
        self.assertEqual(self.rows()[0]['cost_usd'], 0.0)

    def test_budget_sums_the_day_and_resets_the_next(self):
        cfg = self.cfg(budget_usd=0.03, max_tokens=500)   # worst case ~0.0076, actual 0.006 per call
        statuses = [self.run_fired(cfg=cfg)[0].status for _ in range(5)]
        self.assertEqual(statuses[:3], ['llm'] * 3)
        self.assertEqual(statuses[-1], 'budget_skip')
        con = common.connect(self.db)
        try:
            self.assertLessEqual(common.spent_today(con, '2026-10-29'), 0.03)
            self.assertEqual(common.spent_today(con, '2026-10-30'), 0.0)
            self.assertEqual(common.spend(con, '2026-10-29')[0]['calls'], 4)
        finally:
            con.close()

    def test_no_key_records_the_prompt_without_a_call(self):
        fake = Fake()
        res = common.run_job('j', {}, lambda i: ['x'], lambda i, f: 'p', 's', db=self.db,
                             cfg=common.LLMConfig(api_key=''), llm=common.OneCall(fake), now=NOW)
        self.assertEqual((res.status, fake.calls, res.output), ('no_llm', 0, 'p'))

    def test_a_failed_call_is_logged_and_not_retried(self):
        calls = []

        def boom(cfg, system, prompt):
            calls.append(1)
            raise OSError('down')
        res = common.run_job('j', {}, lambda i: ['x'], lambda i, f: 'p', 's', db=self.db, cfg=self.cfg(),
                             llm=common.OneCall(boom), now=NOW)
        self.assertEqual((res.status, len(calls)), ('llm_error', 1))

    def test_env_caps_max_tokens_and_reads_the_budget(self):
        cfg = common.LLMConfig.from_env({'LAB_LLM_MAX_TOKENS': '99999', 'LAB_DAILY_LLM_BUDGET_USD': '0.25',
                                         'LAB_LLM_PROVIDER': 'openai', 'OPENAI_API_KEY': 'k'})
        self.assertEqual((cfg.max_tokens, cfg.budget_usd, cfg.provider, cfg.api_key),
                         (common.HARD_MAX_TOKENS, 0.25, 'openai', 'k'))
        self.assertEqual(common.LLMConfig.from_env({}).model, 'claude-sonnet-5-5')
        self.assertEqual(common.LLMConfig.from_env({}).budget_usd, 1.0)

    def test_extract_json_finds_the_object_in_prose_or_a_fence(self):
        self.assertEqual(common.extract_json('Sure:\n```json\n{"a": {"b": 1}}\n```'), {'a': {'b': 1}})
        self.assertIsNone(common.extract_json('no json {here'))
        self.assertIsNone(common.extract_json(None))

    def test_anomalies_are_recorded_and_seen_for_a_day(self):
        common.record_anomalies('j', ['price_mismatch:NOW', 'develop_red'], {'NOW': {'price': 130}}, NOW, self.db)
        rows = self.query('SELECT check_name, subject, detail FROM anomalies ORDER BY id')
        self.assertEqual([(r['check_name'], r['subject']) for r in rows], [('price_mismatch', 'NOW'), ('develop_red', '-')])
        self.assertEqual(common.seen_recently('j', ['price_mismatch:NOW', 'develop_red', 'bar_lag:X'], NOW, self.db),
                         {'price_mismatch:NOW', 'develop_red'})
        self.assertEqual(common.seen_recently('j', ['develop_red'], NOW + timedelta(hours=25), self.db), set())


class GoogleFallback(Base):
    """AI Studio failing in any way goes once to Vertex, inside the same call."""
    OK = {'choices': [{'message': {'content': 'hi'}}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}

    def post(self, err, urls):
        def fn(url, headers, body):
            urls.append(url)
            if len(urls) == 1 and err is not None:
                raise err
            return self.OK
        return fn

    def http_error(self, code):
        import io
        import urllib.error
        return urllib.error.HTTPError('https://x', code, 'm', {}, io.BytesIO(b''))

    def cfg_g(self, project='p'):
        return common.LLMConfig(provider='gemini', api_key='aistudio-secret', vertex_project=project)

    def test_http_and_network_errors_fall_back_to_vertex_once(self):
        import urllib.error
        for err in (self.http_error(400), self.http_error(403), self.http_error(429), self.http_error(500),
                    TimeoutError('timed out'), urllib.error.URLError('no route')):
            urls = []
            text, t_in, t_out, backend, reason = common.google_call(self.cfg_g(), 's', 'p', post=self.post(err, urls),
                                                                    token=lambda: 'tok')
            self.assertEqual((text, t_in, t_out), ('hi', 10, 5), err)
            self.assertEqual(len(urls), 2, err)
            self.assertTrue(backend.startswith('vertex:'), err)
            self.assertTrue(reason.startswith('aistudio '), err)

    def test_no_fallback_without_a_vertex_project(self):
        import urllib.error
        for err in (self.http_error(500), TimeoutError('timed out')):
            urls = []
            with self.assertRaises((urllib.error.HTTPError, TimeoutError)):
                common.google_call(self.cfg_g(project=''), 's', 'p', post=self.post(err, urls), token=lambda: 't')
            self.assertEqual(len(urls), 1)

    def test_a_fallback_is_one_capped_call_costed_once_and_leaks_no_key(self):
        urls = []
        transport = lambda cfg, system, prompt: common.google_call(  # noqa: E731
            cfg, system, prompt, post=self.post(self.http_error(500), urls), token=lambda: 'tok')
        res = common.run_job('j', {}, lambda i: ['x'], lambda i, f: 'p' * 300, 's', db=self.db, cfg=self.cfg_g(),
                             llm=common.OneCall(transport), now=NOW)
        self.assertEqual((res.status, len(urls)), ('llm', 2))
        rows = self.rows()
        self.assertEqual([r['status'] for r in rows], ['llm'])
        self.assertTrue(rows[0]['model'].startswith('vertex:'))
        self.assertAlmostEqual(rows[0]['cost_usd'] if 'cost_usd' in rows[0] else res.cost, res.cost)
        self.assertNotIn('aistudio-secret', repr(rows))


class Schedule(Base):
    def test_us_daylight_time_and_the_forecaster_shift(self):
        self.assertTrue(schedule.us_dst(date(2026, 10, 31)))
        self.assertFalse(schedule.us_dst(date(2026, 11, 1)))       # first Sunday of November 2026
        self.assertTrue(schedule.us_dst(date(2027, 3, 14)))        # second Sunday of March 2027
        self.assertEqual(schedule.slots('forecaster', date(2026, 10, 30)), ((6, 45), (12, 45), (18, 45)))
        self.assertEqual(schedule.slots('forecaster', date(2026, 11, 2)), ((7, 45), (13, 45), (19, 45)))

    def test_due_slot_window_and_weekends(self):
        at = datetime(2026, 11, 2, 13, 50, tzinfo=timezone.utc)
        self.assertEqual(schedule.due_slot('forecaster', at), at.replace(minute=45))
        self.assertIsNone(schedule.due_slot('forecaster', at.replace(hour=12)))
        self.assertIsNone(schedule.due_slot('desk_analyst', datetime(2026, 10, 31, 7, 35, tzinfo=timezone.utc)))
        self.assertEqual(schedule.due_slot('coordination', datetime(2026, 10, 29, 11, 20, tzinfo=timezone.utc)).hour, 11)

    def test_a_slot_runs_once_across_passes(self):
        calls = []

        def runner(now, db, apply):
            calls.append(apply)
            return common.log_event('desk_analyst', 'idle', 'x', db, now)
        at = datetime(2026, 10, 29, 14, 31, tzinfo=timezone.utc)   # the desk analyst's slot only
        def brief(now, db, apply):
            return common.log_event('desk_brief', 'idle', 'x', db, now)
        runners = {'forecaster': runner, 'desk_analyst': runner, 'desk_brief': brief, 'coordination': runner}
        self.assertEqual(schedule.run_due(at, self.db, runners), {'desk_analyst': 'idle', 'desk_brief': 'idle'})
        self.assertEqual(schedule.run_due(at + timedelta(minutes=1), self.db, runners), {})
        self.assertEqual(calls, [True])
        def crash(now, db, apply):
            raise RuntimeError('boom')
        later = datetime(2026, 10, 29, 20, 31, tzinfo=timezone.utc)
        crashing = {**runners, 'desk_analyst': crash}
        self.assertEqual(schedule.run_due(later, self.db, crashing), {'desk_analyst': 'crash', 'desk_brief': 'idle'})
        self.assertEqual(schedule.run_due(later + timedelta(minutes=1), self.db, crashing), {})   # slot taken
        with mock.patch.dict(os.environ, {'LAB_ROUTINE_JOBS': '0'}):
            self.assertEqual(schedule.run_due(at, self.db, runners), {'off': True})


def fc(**kw):
    return {'id': 'a', 'market': 'KXCPI-26OCT-T0.3', 'status': 'active', 'probability': 0.3, 'low': 0.2, 'high': 0.4,
            'review_by': '2026-11-15', 'market_at_forecast': 0.3, 'sources': [{'url': 'https://x'}], **kw}


def offer(market, category='Sports', event=None, series=None):
    """One universe shortlist row (lab.predmarkets.universe.candidate's shape)."""
    event = event or market.rsplit('-', 1)[0]
    return {'market': market, 'event': event, 'series': series or event.split('-')[0], 'category': category,
            'title': market, 'outcome': '', 'mid': 0.5, 'spread': 0.02, 'close': '2026-12-01', 'volume_24h': 1000}


def universe(*rows):
    return {'as_of': '2026-10-29T15:00:00Z', 'events': 21659, 'markets': 205000, 'passed': 1279, 'pages': 109,
            'complete': True, 'shortlisted': len(rows), 'screen': 'spread <= 4c', 'source': 'test',
            'categories': {'Sports': {'events': 8666, 'passed': 1064, 'shortlisted': len(rows)}}, 'shortlist': list(rows)}


OFF = {'off': 'test: no scan'}


class Forecaster(Base):
    def test_quiet_when_in_band_not_due_not_moved_and_enough_active(self):
        fs = [fc(id=str(i), _mid=0.32) for i in range(forecaster.MIN_ACTIVE)]
        self.assertEqual(forecaster.triggers({'forecasts': fs, 'today': '2026-10-29', 'now': NOW}), [])

    def test_every_trigger(self):
        fs = [fc(id='due', review_by='2026-10-29'), fc(id='out', _mid=0.55), fc(id='moved', low=0.1, high=0.6, _mid=0.4),
              fc(id='closing', _close=NOW + timedelta(hours=3)), fc(id='gone', status='retired', review_by='2026-01-01')]
        self.assertEqual(forecaster.triggers({'forecasts': fs, 'today': '2026-10-29', 'now': NOW}),
                         ['review_due:due', 'outside_band:out', 'moved:moved', 'closing:closing', 'few_active:4'])

    def test_settlement_scores_brier_without_a_call(self):
        fs = [fc(id='s', probability=0.8, low=0.7, high=0.9, market_at_forecast=0.6, _result='yes')] + \
             [fc(id=str(i), market=f'KXCPI-26OCT-T{i}') for i in range(6)]
        fake = Fake('{}')
        with mock.patch('lab.predmarkets.forecast_feed.post', return_value={'id': 7}) as post:
            res = forecaster.run(NOW, self.db, {'forecasts': fs, 'last_review': {'at': 'x'}}, apply=True,
                                 cfg=self.cfg(), llm=common.OneCall(fake), universe_fn=lambda *a, **k: 1 / 0)
        self.assertEqual(fake.calls, 1)   # 6 active < MIN_ACTIVE: the seed call (the scan failed, so it offers nothing)
        body = post.call_args[0][0]
        s = next(f for f in body['forecasts'] if f['id'] == 's')
        self.assertEqual((s['status'], s['outcome'], s['brier_ai'], s['brier_market']), ('settled', 1.0, 0.04, 0.16))
        self.assertIn('Track record: 1 settled', body['last_review']['notes'][0])
        self.assertIn('Universe: no scan this run (Kalshi universe scan failed: ZeroDivisionError', body['last_review']['notes'][1])
        self.assertNotIn('_result', s)
        self.assertIn('posted forecasts copy 7', res.output)

    def test_settled_forecasts_like_the_active_ones_are_recalled_in_the_one_call(self):
        """#2763: a settled forecast in the same Kalshi series reaches the prompt with its outcome and Brier scores."""
        past = [fc(id='old', market='KXCPI-26SEP-T0.3', status='settled', outcome=0.0, brier_ai=0.09, brier_market=0.04,
                   settled_at='2026-10-15T00:00:00+00:00')]
        con = common.connect(self.db)
        con.execute("INSERT INTO forecast_posts(posted_at, review_at, blob, forecasts, last_review) VALUES (?, ?, ?, ?, '{}')",
                    ('2026-10-20', '2026-10-20', '0' * 40, json.dumps(past)))
        con.commit()
        con.close()
        fs = [fc(id='due', review_by='2026-10-29')] + [fc(id=str(i), market=f'KXCPI-26OCT-T{i}', _mid=0.3) for i in range(6)]
        seen = []
        with mock.patch('lab.predmarkets.forecast_feed.post', return_value={'id': 8}):
            res = forecaster.run(NOW, self.db, {'forecasts': fs, 'last_review': {}, 'universe': {'off': 'test'}}, apply=True,
                                 cfg=self.cfg(), llm=common.OneCall(lambda c, s, p: seen.append(p) or ('{}', 1, 1)))
        [text] = seen
        self.assertIn(forecaster.RECALL_TITLE, text)
        self.assertIn('KXCPI-26SEP-T0.3: forecast 0.3, settled no, Brier AI 0.09 vs market 0.04', text)
        self.assertLess(text.index(forecaster.RECALL_TITLE), text.index('Answer one JSON object'))
        self.assertIn('recalled: 1', res.output)

    def test_a_recall_that_fails_is_named_and_the_review_still_posts(self):
        fs = [fc(id='due', review_by='2026-10-29')] + [fc(id=str(i), market=f'KXCPI-26OCT-T{i}', _mid=0.3) for i in range(6)]
        fake = Fake('{}')
        with mock.patch('lab.predmarkets.forecast_feed.post', return_value={'id': 9}), \
                mock.patch('lab.analyst.recall.cases', side_effect=TypeError('bad row')):
            res = forecaster.run(NOW, self.db, {'forecasts': fs, 'last_review': {}, 'universe': {'off': 'test'}}, apply=True,
                                 cfg=self.cfg(), llm=common.OneCall(fake))
        self.assertEqual(fake.calls, 1)
        self.assertIn('recalled: 0 (recall failed: TypeError: bad row)', res.output)

    def test_every_set_move_and_retire_is_a_history_pair(self):
        """E8 (#2801): the scored pairs cannot be chosen after the market moves. A move appends, never overwrites; a
        retire is logged; a new event opens with its set pair; an existing forecast is seeded once."""
        a, b = fc(id='a', _mid=0.36), fc(id='b', _mid=0.5)
        self.assertEqual(forecaster.start_history([a, b, fc(id='nomid')], NOW), ['history started for 2 forecast(s) (E8, #2801)'])
        self.assertEqual(forecaster.start_history([a], NOW), [])          # once
        answer = {'changes': [{'id': 'a', 'action': 'move', 'probability': 0.4, 'low': 0.3, 'high': 0.5},
                              {'id': 'b', 'action': 'retire'}],
                  'new_events': [{'market': 'KXGDP-26Q4-T2', 'probability': 0.55, 'low': 0.45, 'high': 0.65,
                                  'review_by': '2026-12-01'}]}
        live = {'status': 'open', 'mid': 0.5, 'spread': 0.02}
        out, _ = forecaster.apply_changes([a, b], answer, NOW, 'm', market_fn=lambda t: live,
                                          universe=universe(offer('KXGDP-26Q4-T2', 'Economics')))
        at = common.iso_z(NOW)
        hist = {f['id']: [(h['action'], h['p'], h['mid']) for h in f['history']] for f in out}
        self.assertEqual(hist['a'], [('seed', 0.3, 0.36), ('move', 0.4, 0.36)])
        self.assertEqual(hist['b'], [('seed', 0.3, 0.5), ('retire', 0.3, 0.5)])
        self.assertEqual(hist['kxgdp-26q4-t2'], [('set', 0.55, 0.5)])
        self.assertEqual({h['at'] for f in out for h in f['history']}, {at})

    def test_a_retired_market_is_tracked_until_it_settles(self):
        gone = fc(id='g', status='retired', history=[{'at': 'x', 'action': 'set', 'p': 0.3, 'mid': 0.4}], _result='yes')
        plain = fc(id='p', status='retired', _result='yes')                 # no history: not tracked
        self.assertEqual([f['id'] for f in forecaster.tracked([gone, plain, fc(id='a')])], ['a', 'g'])
        lines = forecaster.settle([gone, plain], NOW)
        self.assertEqual((gone['status'], gone['outcome'], gone.get('brier_ai')), ('retired', 1.0, None))
        self.assertEqual(lines, ["g: retired, market settled yes (scored by E8 from its history)"])
        self.assertNotIn('outcome', plain)
        self.assertEqual(forecaster.tracked([gone]), [])                   # settled: no more market reads

    def test_apply_keeps_only_guarded_changes(self):
        fs = [fc(id='a', _mid=0.36), fc(id='b'), fc(id='c')]
        answer = {'changes': [{'id': 'a', 'action': 'move', 'probability': 0.36, 'low': 0.25, 'high': 0.45},
                              {'id': 'b', 'action': 'move', 'probability': 0.7, 'low': 0.6, 'high': 0.8},   # > MAX_MOVE
                              {'id': 'c', 'action': 'move', 'probability': 0.3, 'low': 0.35, 'high': 0.4},  # bad band
                              {'id': 'zz', 'action': 'retire'}]}
        out, lines = forecaster.apply_changes(fs, answer, NOW, 'm')
        a = out[0]
        self.assertEqual((a['probability'], a['market_at_forecast'], a['model']), (0.36, 0.36, 'm'))
        self.assertEqual((out[1]['probability'], out[2]['probability']), (0.3, 0.3))
        self.assertEqual(lines[0], 'a: 0.3 -> 0.36 (band 0.25-0.45; )')
        self.assertEqual(lines[1:], ['b: move to 0.7 refused (no live Kalshi mid to anchor it)',
                                     'c: move to 0.3 refused (band 0.35-0.4 must hold it within 0.01-0.99)'])

    def test_a_move_must_stay_near_the_live_mid(self):
        fs = [fc(id='a', probability=0.3, low=0.2, high=0.5, _mid=0.2)]
        answer = {'changes': [{'id': 'a', 'action': 'move', 'probability': 0.4, 'low': 0.3, 'high': 0.5}]}
        out, lines = forecaster.apply_changes(fs, answer, NOW, 'm')   # +0.10 is allowed, but 0.20 from the mid is not
        self.assertEqual((out[0]['probability'], lines), (0.3, ['a: move to 0.4 refused (0.200 from the Kalshi mid 0.2; at most 0.15)']))

    def fed_dec(self, **kw):
        """fed-dec-2026-hike25 as production stored it before the 13 Nov 13:46Z run (forecast_posts copy 40, #2849)."""
        return fc(**{'id': 'fed-dec-2026-hike25', 'market': 'KXFEDDECISION-26DEC-H25', 'probability': 0.35, 'low': 0.2,
                     'high': 0.5, 'review_by': '2026-11-03T18:00:00Z', 'market_at_forecast': 0.795,
                     'thesis': 'Moved to the market (0.74 -> 0.79). The Oct 28 FOMC statement held rates in a split vote.', **kw})

    def test_no_mid_no_move_and_a_stale_review_is_flagged(self):
        # #2849: with no live mid (market_full read the gone cent fields) each step of <= 0.15 passed, so 0.79 walked to 0.25.
        now = datetime(2026, 11, 13, 13, 46, tzinfo=timezone.utc)
        answer = {'changes': [{'id': 'fed-dec-2026-hike25', 'action': 'move', 'probability': 0.25, 'low': 0.12, 'high': 0.4}]}
        out, lines = forecaster.apply_changes([self.fed_dec()], answer, now, 'm')
        f = out[0]
        self.assertEqual((f['probability'], f['review_by']), (0.35, '2026-11-03T18:00:00Z'))
        self.assertEqual(f['review_flags'], ['review_by 2026-11-03 has passed', 'thesis says 0.79, stored 0.35'])
        self.assertEqual(lines, ['fed-dec-2026-hike25: move to 0.25 refused (no live Kalshi mid to anchor it)',
                                 'fed-dec-2026-hike25: flagged (review_by 2026-11-03 has passed; thesis says 0.79, stored 0.35)'])

    def test_a_keep_moves_review_by_after_today(self):
        now = datetime(2026, 11, 13, 13, 46, tzinfo=timezone.utc)
        keep = lambda **kw: {'changes': [{'id': 'fed-dec-2026-hike25', 'action': 'keep', **kw}]}  # noqa: E731
        f = self.fed_dec(probability=0.79, low=0.62, high=0.9, _mid=0.8)
        out, lines = forecaster.apply_changes([f], keep(), now, 'm')
        self.assertEqual((out[0]['review_by'], 'review_flags' in out[0]), ('2026-11-20', False))
        self.assertEqual(lines, ['fed-dec-2026-hike25: kept at 0.79; next review 2026-11-20'])
        for asked, got in (('2026-11-25', '2026-11-25'), ('2026-11-01', '2026-11-20'), ('2027-06-01', '2026-11-20')):
            self.assertEqual(forecaster.apply_changes([f], keep(review_by=asked), now, 'm')[0][0]['review_by'], got)
        closes = {**f, '_close': datetime(2026, 11, 16, 19, 0, tzinfo=timezone.utc)}
        self.assertEqual(forecaster.apply_changes([closes], keep(), now, 'm')[0][0]['review_by'], '2026-11-16')

    def test_a_forecast_far_from_the_mid_may_move_back_to_it(self):
        now = datetime(2026, 11, 16, 7, 45, tzinfo=timezone.utc)
        f = self.fed_dec(probability=0.25, low=0.12, high=0.4, _mid=0.885)
        back = {'changes': [{'id': 'fed-dec-2026-hike25', 'action': 'move', 'probability': 0.8, 'low': 0.7, 'high': 0.9,
                             'reason': 'to the market'}]}
        out, lines = forecaster.apply_changes([f], back, now, 'm')
        g = out[0]
        self.assertEqual((g['probability'], g['market_at_forecast'], g['review_by']), (0.8, 0.885, '2026-11-23'))
        self.assertTrue(g['thesis'].startswith('2026-11-16: 0.25 -> 0.8 (Kalshi mid 0.885): to the market. Moved to'))
        self.assertNotIn('review_flags', g)
        self.assertEqual(lines, ['fed-dec-2026-hike25: 0.25 -> 0.8 (band 0.7-0.9; to the market)'])
        half = {'changes': [{'id': 'fed-dec-2026-hike25', 'action': 'move', 'probability': 0.4, 'low': 0.3, 'high': 0.5}]}
        out, lines = forecaster.apply_changes([f], half, now, 'm')     # a step toward it that stays far is still refused
        self.assertEqual(out[0]['probability'], 0.25)
        self.assertEqual(lines[0], 'fed-dec-2026-hike25: move to 0.4 refused (0.485 from the Kalshi mid 0.885; at most 0.15)')

    def test_a_new_event_due_today_is_refused_and_the_prompt_names_today(self):
        live = {'status': 'open', 'mid': 0.5, 'spread': 0.02}
        ev = {'market': 'KXNBAGAME-A-X', 'probability': 0.5, 'low': 0.4, 'high': 0.6, 'review_by': '2026-10-29'}
        out, lines = forecaster.apply_changes([fc()], {'new_events': [ev]}, NOW, 'm', market_fn=lambda t: live,
                                              universe=universe(offer('KXNBAGAME-A-X')))
        self.assertEqual((len(out), lines), (1, []))
        self.assertTrue(forecaster.prompt({'forecasts': [fc()], 'today': '2026-10-29'}, ['review_due:a']).startswith('Today: 2026-10-29\n'))

    def test_new_events_must_be_open_tight_and_near_the_market(self):
        good = {'status': 'open', 'mid': 0.5, 'spread': 0.02}
        markets = {'KXGDP-26Q4-T2': good, 'KXWIDE-26NOV': {**good, 'spread': 0.08}, 'KXFAR-26NOV': good}
        u = universe(offer('KXGDP-26Q4-T2', 'Economics'), offer('KXWIDE-26NOV'), offer('KXFAR-26NOV'), offer('not-a-ticker'))
        answer = {'new_events': [
            {'market': 'KXGDP-26Q4-T2', 'question': 'GDP > 2%?', 'probability': 0.55, 'low': 0.45, 'high': 0.65,
             'review_by': '2026-12-01', 'sources': ['https://bea.gov', 'http://insecure']},
            {'market': 'KXWIDE-26NOV', 'probability': 0.5, 'low': 0.4, 'high': 0.6, 'review_by': '2026-12-01'},
            {'market': 'KXFAR-26NOV', 'probability': 0.9, 'low': 0.8, 'high': 0.95, 'review_by': '2026-12-01'},
            {'market': 'not-a-ticker', 'probability': 0.5, 'low': 0.4, 'high': 0.6, 'review_by': '2026-12-01'}]}
        out, lines = forecaster.apply_changes([fc()], answer, NOW, 'm', market_fn=markets.get, universe=u)
        new = [f for f in out if f['id'] == 'kxgdp-26q4-t2']
        self.assertEqual(len(new), 1)
        self.assertEqual((new[0]['category'], new[0]['event']), ('Economics', 'KXGDP-26Q4'))
        self.assertEqual(len(lines), 1)
        self.assertEqual([s['url'] for s in new[0]['sources']], ['https://kalshi.com/markets/kxgdp-26q4-t2', 'https://bea.gov'])
        from lab.predmarkets.forecast_review import validate
        self.assertEqual(validate(new), [])

    def test_a_dry_run_posts_nothing(self):
        fs = [fc(id='a', review_by='2026-10-01')] + [fc(id=str(i)) for i in range(6)]
        fake = Fake('{"changes": [{"id": "a", "action": "retire", "reason": "stale"}]}')
        with mock.patch('lab.predmarkets.forecast_feed.post') as post:
            res = forecaster.run(NOW, self.db, {'forecasts': fs, 'universe': OFF}, apply=False, cfg=self.cfg(), llm=common.OneCall(fake))
        post.assert_not_called()
        self.assertEqual(fake.calls, 1)
        self.assertIn('a: retired (stale)', res.output)

    def test_a_refused_post_is_logged(self):
        fs = [fc(id='a', review_by='2026-10-01')] + [fc(id=str(i)) for i in range(6)]
        fake = Fake('{"changes": [{"id": "a", "action": "retire"}]}')
        with mock.patch('lab.predmarkets.forecast_feed.post', side_effect=ValueError('not newer')):
            forecaster.run(NOW, self.db, {'forecasts': fs, 'universe': OFF}, apply=True, cfg=self.cfg(),
                           llm=common.OneCall(fake))
        self.assertIn('post refused', self.rows()[-1]['output'])

    def test_new_events_only_from_the_shortlist_one_per_event_capped_per_category(self):
        live = {'status': 'open', 'mid': 0.5, 'spread': 0.02}
        held = [fc(id=f'h{i}', market=f'KXNFLGAME-H{i}-X', category='Sports') for i in range(forecaster.MAX_PER_CATEGORY - 1)]
        u = universe(offer('KXNBAGAME-A-X'), offer('KXNHLGAME-B-X'), offer('KXNHLGAME-B-Y', event='KXNHLGAME-B'),
                     offer('KXPRES-26-Y', 'Politics'), offer('KXCPI-26OCT-T0.4', 'Economics', event='KXCPI-26OCT'))
        ev = lambda m: {'market': m, 'probability': 0.5, 'low': 0.4, 'high': 0.6, 'review_by': '2026-12-01'}  # noqa: E731
        answer = {'new_events': [ev('KXOFFLIST-26-X'),    # not offered: the model cannot invent a ticker
                                 ev('KXNBAGAME-A-X'),      # 8th Sports forecast: allowed
                                 ev('KXNHLGAME-B-X'),      # 9th Sports: over MAX_PER_CATEGORY
                                 ev('KXPRES-26-Y'),        # Politics: allowed
                                 ev('KXCPI-26OCT-T0.4')]}  # the held KXCPI-26OCT event: one forecast per event
        out, lines = forecaster.apply_changes([fc()] + held, answer, NOW, 'm', market_fn=lambda t: live, universe=u)
        added = [f['market'] for f in out if f['id'] not in {'a'} | {h['id'] for h in held}]
        self.assertEqual(added, ['KXNBAGAME-A-X', 'KXPRES-26-Y'])
        self.assertEqual(forecaster.apply_changes([fc()], answer, NOW, 'm', market_fn=lambda t: live)[1], [])  # no scan, no new

    def test_market_full_reads_kalshis_dollar_quotes(self):
        # Recorded from GET /trade-api/v2/markets/KXELONMARS-99 (2026-11-14): no integer-cent yes_bid/yes_ask any more.
        payload = {'market': {'ticker': 'KXELONMARS-99', 'status': 'active', 'result': '', 'yes_bid_dollars': '0.1000',
                              'yes_ask_dollars': '0.1200', 'close_time': '2099-08-01T04:59:00Z'}}
        with mock.patch.object(common, 'get_json', return_value=payload):
            m = forecaster.market_full('KXELONMARS-99')
        self.assertEqual((round(m['mid'], 4), m['spread'], m['status'], m['result']), (0.11, 0.02, 'active', None))

    def test_seeding_scans_the_universe_and_shows_it_in_the_review(self):
        fs = [fc(id=str(i), market=f'KXCPI-26OCT-T{i}', _mid=0.3) for i in range(5)]
        scans = []

        def scan(now, exclude_events=()):
            scans.append(set(exclude_events))
            return universe(offer('KXNBAGAME-A-X'))
        fake = Fake('{"summary": "seeded", "new_events": [{"market": "KXNBAGAME-A-X", "question": "A wins?", '
                    '"probability": 0.5, "low": 0.4, "high": 0.6, "review_by": "2026-11-20", "thesis": "base rate"}]}')
        with mock.patch('lab.predmarkets.forecast_feed.post', return_value={'id': 9}) as post:
            forecaster.run(NOW, self.db, {'forecasts': fs, 'last_review': {}}, cfg=self.cfg(), llm=common.OneCall(fake),
                           market_fn=lambda t: {'status': 'open', 'mid': 0.5, 'spread': 0.02}, universe_fn=scan)
        self.assertEqual(scans, [{'KXCPI-26OCT'}])          # held events are not offered again
        review = post.call_args[0][0]['last_review']
        self.assertEqual(review['universe']['events'], 21659)
        self.assertNotIn('shortlist', review['universe'])   # counts only; the shortlist lives in the prompt
        self.assertIn('Universe 2026-10-29T15:00:00Z: 21,659 open Kalshi events', review['notes'][1])
        self.assertIn('kxnbagame-a-x: new at 0.5', '; '.join(review['changes']))

    def test_the_prompt_offers_the_shortlist_only_when_seeding(self):
        inputs = {'forecasts': [fc()], 'universe': universe(offer('KXNBAGAME-A-X'))}
        self.assertIn('"KXNBAGAME-A-X"', forecaster.prompt(inputs, ['few_active:1']))
        self.assertNotIn('KXNBAGAME', forecaster.prompt(inputs, ['review_due:a']))
        self.assertIn('No universe shortlist this run (test: no scan)', forecaster.prompt({**inputs, 'universe': OFF}, ['few_active:1']))

    def test_the_switch_skips_the_scan(self):
        with mock.patch.dict(os.environ, {'FORECAST_UNIVERSE': '0'}):
            self.assertEqual(forecaster.scan_universe([fc()], NOW, scan_fn=lambda *a, **k: 1 / 0), {'off': 'FORECAST_UNIVERSE=0'})


class DeskAnalyst(Base):
    GOOD = {'price': 100.0, 'bid': 99.9, 'ask': 100.1, 'quote_at': '2026-10-29T15:00:00Z',
            'bar': {'date': '2026-10-29T04:00:00Z', 'low': 98.0, 'high': 101.0}, 'shortable': True,
            'easy_to_borrow': True}
    NOW_BUG = {**GOOD, 'price': 130.0, 'bid': 118.2, 'ask': 118.5, 'bar': {**GOOD['bar'], 'low': 116.0, 'high': 119.4}}

    def test_quiet_on_clean_data(self):
        self.assertEqual(desk_analyst.triggers({'symbols': {'GOOGL': self.GOOD},
                                                'ideas': [{'symbol': 'GOOGL', 'side': 'short'}]}), [])

    def test_now_130_mismatch_against_quote_and_bar(self):
        self.assertEqual(desk_analyst.triggers({'symbols': {'NOW': self.NOW_BUG}}), ['price_mismatch:NOW'])
        no_quote = {**self.NOW_BUG, 'bid': None, 'ask': None}
        self.assertEqual(desk_analyst.triggers({'symbols': {'NOW': no_quote}}), ['price_mismatch:NOW'])

    def test_bar_lag_only_after_the_open(self):
        lag = {**self.GOOD, 'bar': {**self.GOOD['bar'], 'date': '2026-10-28T04:00:00Z'}}
        self.assertEqual(desk_analyst.triggers({'symbols': {'X': lag}}), ['bar_lag:X'])
        self.assertEqual(desk_analyst.triggers({'symbols': {'X': {**lag, 'quote_at': '2026-10-29T12:00:00Z'}}}), [])

    def test_short_restricted_at_any_size_and_when_unknown(self):
        htb = {**self.GOOD, 'easy_to_borrow': False}
        ideas = [{'symbol': 'NOW', 'side': 'short', 'size': 0.25}, {'symbol': 'NOW', 'side': 'short', 'size': 1},
                 {'symbol': 'ZZZ', 'side': 'short'}, {'symbol': 'NOW', 'side': 'long'}]
        self.assertEqual(desk_analyst.triggers({'symbols': {'NOW': htb}, 'ideas': ideas}),
                         ['short_restricted:NOW', 'short_restricted:ZZZ'])

    def test_from_desk_reads_positions_and_open_ideas(self):
        desk = {'accounts': {'alpaca_positions': [{'symbol': 'now', 'current_price': '130.00'}, {'symbol': 'X'}]},
                'ai_ideas': {'open': [{'symbol': 'NOW', 'side': 'Short', 'size': 0.25}]}}
        self.assertEqual(desk_analyst.from_desk(desk), ({'NOW': 130.0}, [{'symbol': 'NOW', 'side': 'short', 'size': 0.25}]))

    def test_a_breach_files_an_anomaly_and_activity_once_and_calls_once(self):
        inputs = {'symbols': {'NOW': self.NOW_BUG}, 'ideas': []}
        fake = Fake('{"notes": [{"check": "price_mismatch:NOW", "note": "stale last trade"}]}')
        with mock.patch('lab.core.activity.log') as log, mock.patch.object(control_tower, 'update', return_value='updated'):
            desk_analyst.run(NOW, self.db, inputs, apply=True, cfg=self.cfg(), llm=common.OneCall(fake))
            res = desk_analyst.run(NOW + timedelta(hours=7), self.db, inputs, apply=True, cfg=self.cfg(),
                                   llm=common.OneCall(fake))
        self.assertEqual((fake.calls, res.status), (1, 'checked'))
        self.assertEqual(log.call_count, 1)
        self.assertIn('stale last trade', log.call_args[0][1])
        [row] = self.query('SELECT check_name, subject, detail FROM anomalies')
        self.assertEqual((row['check_name'], row['subject']), ('price_mismatch', 'NOW'))
        self.assertIn('"price": 130.0', row['detail'])

    def test_a_refused_tower_rewrite_keeps_the_rows_and_says_why(self):
        # #2272: 8 analyst runs logged only "act_error HTTP Error 403" though their anomaly rows had been written.
        inputs = {'symbols': {'NOW': self.NOW_BUG}, 'ideas': []}
        refused = RuntimeError('PATCH repos/x/issues/1220: Resource not accessible (token needs issues=write)')
        with mock.patch('lab.core.activity.log'), mock.patch.object(control_tower, 'update', side_effect=refused):
            desk_analyst.run(NOW, self.db, inputs, apply=True, cfg=self.cfg(), llm=common.OneCall(Fake('{}')))
        [row] = self.query("SELECT output FROM job_runs WHERE status = 'act_error'")
        self.assertEqual(row['output'], '1 new anomaly row(s); #1220 not updated (RuntimeError: PATCH repos/x/issues/1220: '
                                        'Resource not accessible (token needs issues=write))')
        self.assertEqual(len(self.query('SELECT * FROM anomalies')), 1)

    def test_without_apply_nothing_is_written(self):
        with mock.patch('lab.core.activity.log') as log:
            desk_analyst.run(NOW, self.db, {'symbols': {'NOW': self.NOW_BUG}}, apply=False,
                             cfg=common.LLMConfig(api_key=''))
        log.assert_not_called()
        self.assertEqual(self.query('SELECT * FROM anomalies'), [])


class Coordination(Base):
    def state(self, **kw):
        base = {'open_prs': [{'number': 1, 'head': 'agy/x', 'files': ['terminal/static/v2.js'], 'closes': [10]},
                             {'number': 2, 'head': 'claude/y', 'files': ['lab/accounting/reconcile.py'], 'closes': [11]}],
                'comments': [{'created_at': '2026-10-28T00:00:00Z', 'body': '### Session update\n...'}],
                'develop_behind_main': 0}
        return {**base, **kw}

    def test_quiet_when_nothing_overlaps_or_changed(self):
        self.assertEqual(coordination.triggers(self.state()), [])

    def test_every_check_across_any_prs_and_none_board_py_owns(self):
        # simplify step 10: overlap, ci_red, develop_red and orphan_pr are board.py and triage's, not the tower's.
        s = self.state(open_prs=[{'number': 1, 'head': 'feat/a', 'files': ['lab/accounting/reconcile.py', 'lab/trading/live.py'],
                                  'closes': [10], 'ci': 'failure'},
                                 {'number': 2, 'head': 'agy/b', 'files': ['lab/accounting/reconcile.py'], 'closes': []},
                                 {'number': 3, 'head': 'dependabot/pip/x', 'files': ['requirements.txt'], 'closes': []}],
                       develop_ci='failure', develop_behind_main=2)
        s['comments'].append({'created_at': '2026-10-29T01:00:00Z', 'body': 'taking step 5'})
        self.assertEqual(coordination.triggers(s), ['money_path:#1', 'develop_behind_main', 'new_comment'])

    def test_checks_cost_nothing_and_a_new_comment_feeds_the_tower(self):
        fake = Fake('Antigravity asks who takes step 5.')
        s = self.state(develop_behind_main=1)
        with mock.patch.object(control_tower, 'update', return_value='updated') as tower:
            res = coordination.run(NOW, self.db, s, apply=True, cfg=self.cfg(), llm=common.OneCall(fake))
            self.assertEqual((res.status, fake.calls), ('checked', 0))
            self.assertIsNone(tower.call_args.kwargs['notes'])
            s['comments'].append({'created_at': '2026-10-29T01:00:00Z', 'body': 'who takes step 5?'})
            coordination.run(NOW, self.db, s, apply=True, cfg=self.cfg(), llm=common.OneCall(fake))
        self.assertEqual(fake.calls, 1)
        self.assertEqual(tower.call_args.kwargs['notes'], 'Antigravity asks who takes step 5.')
        self.assertEqual(len(self.query('SELECT * FROM anomalies')), 1)   # develop_behind_main once, not per run


class ControlTower(Base):
    STATE = {'now': NOW, 'develop_ci': 'success', 'develop_sha': 'abcd1234', 'budget': 1.0, 'open_issues': 9,
             'alerts': 2, 'spend': [{'job': 'forecaster', 'runs': 3, 'calls': 1, 'tokens': 900, 'usd': 0.012}],
             'last_runs': [{'job': 'forecaster', 'status': 'llm', 'started_at': '2026-10-29T12:45:00+00:00'}],
             'anomalies': [{'check_name': 'price_mismatch', 'subject': 'NOW', 'n': 2, 'last': 'x'}],
             'open_prs': [{'number': 5, 'title': 'feat(jobs): x', 'head': 'feat/x', 'closes': [4], 'ci': 'pending',
                           'gate': None, 'labels': [], 'role': 'backend-engineer', 'money': []}],
             'issues': [{'number': 4, 'title': 'Jobs x', 'labels': ['in-progress'], 'created_at': None,
                         'updated_at': None},
                        {'number': 9, 'title': '[alert] healthz down', 'labels': ['alert', 'alert:healthz'],
                         'created_at': '2026-10-27T15:00:00Z', 'updated_at': None},
                        {'number': 1220, 'title': 'Live Control Tower', 'labels': [], 'created_at': None,
                         'updated_at': None}],
             'main_sha': 'feed0001', 'main_ci': 'success',
             'releases': [{'number': 7, 'title': 'Release 2026-10-29 09:00', 'merged_at': '2026-10-29T09:30:00Z',
                           'prs': [3, 6]}],
             'money': {'tsmom': {'fill_return': 0.031, 'cash_return': 0.012, 'excess': 0.019, 'verdict': 'in_range',
                                 'pnl_at': '2026-10-28T20:00:00Z'}},
             'in_progress': [4], 'overdue': [('2026-10-01', 'kill-switch re-drill.')],
             'merged': [{'number': 3, 'title': 'ops(jobs): y', 'merged_at': '2026-10-29T10:00:00Z', 'tests': 12,
                         'closes': [2]}],
             'waiting': '1. Confirm margin.'}

    def test_render_is_the_ceo_view_top_down(self):
        body = control_tower.render(self.STATE, notes='All quiet.')
        order = ['## Headline', '## Waiting on you (the owner)', '## Workstreams', '## Health & alerts', '## Shipped recently',
                 '## Notes']
        self.assertEqual([body.index(h) for h in order], sorted(body.index(h) for h in order))
        for part in ('`main` at `feed0001`, CI **success**; last release #7 (2026-10-29); **1 health alert(s) open**',
                     '**Alerts open:** 1; open issues 9', 'tsmom +3.10% vs T-bills +1.20% = **+1.90%** (in_range, '
                     'as of 2026-10-28)', '$0.0120 of $1.00', '1. Confirm margin.',
                     '**Overdue since 2026-10-01:** kill-switch re-drill.',
                     '| **backend-engineer** | #4 Jobs x | #5 CI pending, gates — | — | CI running |',
                     '- `alert:healthz` #9 [alert] healthz down, open 2 d', '`price_mismatch` NOW ×2',
                     '- Release #7 Release 2026-10-29 09:00 (merged 2026-10-29): #3, #6', '| 12 | #2 |', 'All quiet.'):
            self.assertIn(part, body)
        self.assertNotIn('#1220 Live', body)  # the tower is never its own workstream
        wiki = 'https://github.com/example-owner/polymarket-research-desk/blob/main/docs/wiki'
        self.assertIn(f'[wiki Changes]({wiki}/Changes.md)', body)   # #2047: the tower points at the wiki, never copies it
        self.assertIn(f'[session reports]({wiki}/Sessions)', body)
        self.assertLess(body.index('## Shipped recently'), body.index('[wiki Changes]'))

    def test_owner_role_resolution_order(self):
        issue = {'number': 4, 'labels': ['role:quant-researcher']}
        pr = {'labels': ['role:frontend-engineer'], 'role': 'backend-engineer'}
        self.assertEqual(control_tower.owner_role(issue, [pr]), 'quant-researcher')
        self.assertEqual(control_tower.owner_role({'labels': []}, [pr]), 'frontend-engineer')
        self.assertEqual(control_tower.owner_role({'labels': []}, [{'labels': [], 'role': 'backend-engineer'}]),
                         'backend-engineer')
        self.assertEqual(control_tower.owner_role({'labels': [{'name': 'bug'}]}, []), 'unassigned')

    def test_a_github_http_error_names_the_call_and_the_missing_permission(self):
        # #2272: coordination and the analyst's #1220 rewrite logged only "HTTP Error 403: Forbidden" for 12 days.
        import email.message
        import io
        import urllib.error
        from ops.jobs import github
        headers = email.message.Message()
        headers['X-Accepted-GitHub-Permissions'] = 'contents=read'
        body = b'{"message": "Resource not accessible by personal access token"}'
        refused = urllib.error.HTTPError('https://api.github.com/x', 403, 'Forbidden', headers, io.BytesIO(body))
        with mock.patch.dict(os.environ, {'GH_TOKEN': 'ghp-secret-value'}), \
                mock.patch('urllib.request.urlopen', side_effect=refused):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                github.call('repos/{repo}/branches/develop?x=1')
        text = f'{type(caught.exception).__name__}: {caught.exception}'
        self.assertEqual(caught.exception.code, 403)
        self.assertIn(f'GET repos/{github.REPO}/branches/develop: Resource not accessible by personal access token '
                      '(token needs contents=read)', text)
        self.assertNotIn('ghp-secret-value', text)
        bare = urllib.error.HTTPError('https://api.github.com/x', 500, 'Server Error', None, None)
        with mock.patch.dict(os.environ, {'GH_TOKEN': 't'}), mock.patch('urllib.request.urlopen', side_effect=bare):
            with self.assertRaisesRegex(urllib.error.HTTPError, 'HTTP Error 500: PATCH repos/.*/issues/1220: Server Error'):
                github.call('repos/{repo}/issues/1220', 'PATCH', {'body': 'x'})

    def test_role_comes_from_a_body_line_or_the_newest_commit_trailer(self):
        from ops.jobs import github
        self.assertEqual(github.role_of('x\n\n**Role:** quant-researcher\n'), 'quant-researcher')
        self.assertEqual(github.role_of('fix\n\nRole: data-engineer\nCo-Authored-By: C <c@x>'), 'data-engineer')
        self.assertIsNone(github.role_of('A role in this: none'))
        commits = [{'commit': {'message': 'a\n\nRole: frontend-engineer'}}, {'commit': {'message': 'b'}},
                   {'commit': {'message': 'c\n\nRole: backend-engineer\nCo-Authored-By: C'}}]
        with mock.patch.object(github, 'call', return_value=commits) as call:
            self.assertEqual(github.commit_role(12), 'backend-engineer')
        self.assertIn('pulls/12/commits', call.call_args[0][0])

    def test_next_step_derivation(self):
        ns = control_tower.next_step
        ok = {'ci': 'success', 'gate': 'success', 'labels': [], 'money': []}
        self.assertEqual(ns({'labels': ['status:needs-user']}, [ok]), 'waiting on owner')
        self.assertEqual(ns({'labels': []}, []), 'no PR yet')
        self.assertEqual(ns({'labels': []}, [ok, {**ok, 'ci': 'failure'}]), 'CI red')
        self.assertEqual(ns(None, [{**ok, 'gate': 'pending', 'money': ['lab/trading/live.py']}]), 'needs risk verdict')
        self.assertEqual(ns(None, [{**ok, 'draft': True, 'ci': None}]), 'draft: finish, then mark ready')
        self.assertEqual(ns(None, [{**ok, 'ci': 'pending'}]), 'CI running')
        self.assertEqual(ns(None, [{**ok, 'gate': 'failure'}]), 'gates red')
        self.assertEqual(ns(None, [{**ok, 'gate': None}]), 'needs review')
        self.assertEqual(ns(None, [ok, {**ok, 'draft': True, 'ci': None}]), 'ready to merge')
        self.assertEqual(ns(None, [{**ok, 'money': ['lab/trading/live.py'], 'labels': ['risk:approve']}]), 'ready to merge')

    def test_waiting_on_owner_items(self):
        s = {**self.STATE, 'overdue': [('2026-10-20', 'Bybit probe check.')],
             'issues': [{'number': 421, 'title': 'Rotate FORECAST_FEED_TOKEN', 'labels': ['status:needs-user']}],
             'open_prs': [{'number': 8, 'title': 'fix(live): x', 'labels': [], 'gate': 'pending', 'draft': False,
                           'money': ['lab/trading/live.py', 'lab/trading/exits.py', 'lab/trading/probe.py']},
                          {'number': 9, 'title': 'draft', 'labels': [], 'gate': None, 'draft': True,
                           'money': ['lab/trading/live.py']},
                          {'number': 10, 'title': 'approved', 'labels': ['risk:approve'], 'gate': 'pending',
                           'money': ['lab/trading/live.py']},
                          {'number': 11, 'title': 'Release x', 'labels': ['release'], 'gate': None,
                           'head': 'release/candidate', 'money': ['.github/workflows/ci.yml']}]}
        s['issues'].append({'number': 422, 'title': 'Pick a venue', 'labels': ['owner']})
        items = control_tower.owner_items(s)
        self.assertEqual(len(items), 3)   # #421 is a decision, listed only in owner_decisions
        self.assertIn('**Risk verdict on #8** (fix(live): x): touches lab/trading/live.py, lab/trading/exits.py and more', items[0])
        self.assertIn('**#422** Pick a venue: labelled for the owner. Action: answer on #422.', items[1])
        self.assertIn('**Overdue since 2026-10-20:** Bybit probe check.', items[2])
        self.assertNotIn('#421', ' '.join(items))

    def test_recommendation_is_the_first_recommend_line_of_the_body(self):
        rec = control_tower.recommendation
        self.assertEqual(rec('Context.\n\nRecommendation: keep the cap at 10%.\nRecommend: other'), 'keep the cap at 10%.')
        self.assertEqual(rec('**Recommendation:** rotate the token'), 'rotate the token')
        self.assertEqual(rec('- recommend: yes'), 'yes')
        self.assertEqual(rec('> **Recommend**: no'), 'no')
        for body in (None, '', 'We recommend nothing here.', 'Recommendation:   '):
            self.assertIsNone(rec(body))

    def test_owner_decisions_block_lists_every_needs_user_issue_answer_first(self):
        # #2921: owner questions sat scattered across issues; one block lists them, recommended answer first.
        s = {**self.STATE, 'issues': [
            {'number': 30, 'title': 'Lift the cap?', 'labels': ['status:needs-user'],
             'created_at': '2026-10-27T09:00:00Z', 'recommendation': 'No: wait for 126 sessions.'},
            {'number': 31, 'title': 'Rotate token', 'labels': ['status:needs-user', 'in-progress'],
             'created_at': '2026-10-01T09:00:00Z', 'recommendation': None},
            {'number': 32, 'title': 'Not a question', 'labels': ['in-progress'], 'created_at': '2026-10-01T09:00:00Z'}]}
        self.assertEqual(control_tower.owner_decisions(s), [
            '_no recommendation written_ — #31 Rotate token, asked 28 d ago (2026-10-01). Answer on #31.',
            '**No: wait for 126 sessions.** — #30 Lift the cap?, asked 2 d ago (2026-10-27). Answer on #30.'])
        body = control_tower.render(s)
        head = '### Owner decisions (week of 2026-10-26; `status:needs-user` issues, recommended answer first)'
        self.assertLess(body.index('## Waiting on you (the owner)'), body.index(head))
        self.assertLess(body.index(head), body.index('### Waiting on the owner'))
        self.assertEqual(body.count('#31 Rotate token'), 2)   # the decision line and its workstream row, nothing else
        self.assertIn('_No open question._', control_tower.render(self.STATE))

    def test_overdue_milestones_from_state_md(self):
        text = '## Dated milestones\n- ~2026-10-01: drill.\n- 2026-11-02: probe.\n- 2027-04: decision.\n\n## Next\n- x\n'
        self.assertEqual(control_tower.overdue(text, date(2026, 10, 30)), [('2026-10-01', 'drill.')])
        self.assertEqual(control_tower.overdue(None, date(2026, 10, 30)), [])

    def test_ledger_reviews_past_their_date(self):
        text = ('# Ledger\n\nUser decision (2026-10-01): old line, no fields.\n\n'
                'User decision (2026-11-22, #7, relayed): park the tier. Reading: no orders. Expected: none. '
                'Review: 2027-01-15.\n\n'
                'User decision (2026-11-23): keep the cap. Reading: 10%. Expected: same. Review: 2026-12-06.\n')
        self.assertEqual(control_tower.ledger_reviews(text, date(2026, 12, 6)), [])   # due on the day, not overdue
        self.assertEqual(control_tower.ledger_reviews(text, date(2027, 1, 16)), [
            ('2026-12-06', '2026-11-23', 'keep the cap. Reading: 10%. Expected: same. Review: 2026-12-06.'),
            ('2027-01-15', '2026-11-22', 'park the tier. Reading: no orders. Expected: none. Review: 2027-01-15.')])
        self.assertEqual(control_tower.ledger_reviews(None, date(2027, 1, 16)), [])
        items = control_tower.owner_items({**self.STATE, 'overdue': [], 'open_prs': [], 'issues': [],
                                           'ledger_reviews': [('2026-12-06', '2026-11-23', 'keep the cap.')]})
        self.assertEqual(items, ['**Decision review due since 2026-12-06:** your 2026-11-23 decision "keep the cap.". '
                                 'Action: say whether it worked, then re-date its `Review:` in '
                                 '`docs/decisions/LEDGER.md`.'])

    def test_the_real_ledger_parses(self):
        text = control_tower.LEDGER.read_text(encoding='utf-8')
        self.assertEqual(control_tower.ledger_reviews(text, date(2026, 11, 23)), [])
        self.assertTrue(control_tower.ledger_reviews(text, date(2099, 1, 1)))

    def test_workstreams_group_by_role_and_keep_orphan_prs(self):
        s = {**self.STATE, 'open_prs': [
            {'number': 5, 'title': 'a', 'closes': [4], 'ci': 'success', 'gate': 'success', 'labels': [],
             'role': None, 'money': [], 'updated_at': (NOW - timedelta(days=5)).isoformat()},
            {'number': 6, 'title': 'deps: bump', 'closes': [], 'ci': 'failure', 'labels': ['role:data-engineer'],
             'money': []}],
            'issues': [{'number': 4, 'title': 'Work', 'labels': ['role:quant-researcher'],
                        'updated_at': (NOW - timedelta(days=1)).isoformat()},
                       {'number': 2, 'title': 'Idea', 'labels': []}]}
        rows = control_tower.workstreams(s)
        self.assertEqual([(r['role'], r['next']) for r in rows],
                         [('data-engineer', 'CI red'), ('quant-researcher', 'ready to merge'), ('unassigned', 'no PR yet')])
        self.assertEqual(rows[1]['idle'], 1)  # the freshest of the issue and its PRs

    def test_money_line_is_sourced_or_not_wired(self):
        self.assertIn('not wired', control_tower.money_line(control_tower._money({})))
        self.assertEqual(control_tower.money_line({'x': {'excess': None, 'reason': 'no holdout curve'}}),
                         'not wired: no sleeve has a fill record priced against T-bills yet (no holdout curve)')

    def test_releases_and_gate_state_from_github(self):
        from ops.jobs import github
        pulls = [{'number': 7, 'title': 'Release a', 'merged_at': '2026-10-29T09:30:00Z',
                  'body': 'x\n\n## Pull requests in this release\n\n- #3 fix (`b`; backend)\n- #6 y\n\n## Open\n- #99 z'},
                 {'number': 8, 'title': 'closed unmerged', 'merged_at': None, 'body': ''}]
        with mock.patch.object(github, 'call', return_value=pulls):
            self.assertEqual(github.releases(), [{'number': 7, 'title': 'Release a', 'merged_at': '2026-10-29T09:30:00Z',
                                                  'prs': [3, 6]}])
        statuses = {'statuses': [{'context': 'ci', 'state': 'success'}, {'context': 'review-gates', 'state': 'pending'}]}
        with mock.patch.object(github, 'call', return_value=statuses):
            self.assertEqual(github.gate_state('abc'), 'pending')
        with mock.patch.object(github, 'call', return_value={'statuses': []}):
            self.assertIsNone(github.gate_state('abc'))

    def test_hanging_names_idle_prs_and_in_progress_issues_without_a_pr(self):
        prs = [{'number': 5, 'title': 'a', 'head': 'feat/a', 'closes': [4], 'ci': 'success',
                'updated_at': (NOW - timedelta(days=4)).isoformat()},
               {'number': 6, 'title': 'b', 'head': 'feat/b', 'closes': [7], 'ci': 'success',
                'updated_at': (NOW - timedelta(days=1)).isoformat()}]
        s = {**self.STATE, 'open_prs': prs, 'in_progress': [4, 7, 8]}
        self.assertEqual(control_tower.hanging(s), ['#5 idle 4 d', '#8 in-progress, no open PR'])
        body = control_tower.render(s)
        self.assertIn('| #5 CI success, gates — | **4** | needs review |', body)
        self.assertIn('#5 idle 4 d; #8 in-progress, no open PR', body)

    def test_roadmap_now_items_with_nothing_open_are_named(self):
        # The one check kept from the retired weekly digest (ADR 0014, simplify step 9).
        text = ('# R\n## Now (this week)\n- Books close (#372;\n  #2808 waits).\n- Shipped: board (#2803), #2768.\n'
                '- No issue named.\n\n## Next\n- Later (#1).\n')
        self.assertEqual(control_tower.roadmap_done(text, {2808, 5}), ['Shipped: board (#2803), #2768.'])
        self.assertEqual(control_tower.roadmap_done(text, {372, 2803}), [])
        self.assertIn('(move them out of Now): "Shipped', control_tower.render(
            {**self.STATE, 'roadmap_done': ['Shipped: board (#2803), #2768.']}))
        self.assertIn('ROADMAP.md unreadable.', control_tower.render({**self.STATE, 'roadmap_done': None}))
        with mock.patch.object(control_tower, 'ROADMAP', Path(self.db).with_name('absent.md')), \
                mock.patch.object(control_tower.github, 'call', return_value={'content': 'IyBSCg=='}):
            self.assertEqual(control_tower._roadmap(), '# R\n')

    def test_waiting_comes_from_state_md_or_the_current_body(self):
        text = '# x\n## Waiting on the owner\n1. A\n2. B\n\n## Dated milestones\n- y\n'
        self.assertEqual(control_tower.waiting_from(text), '1. A\n2. B')
        self.assertIsNone(control_tower.waiting_from('no section'))

    def test_update_edits_the_body_only_with_apply_and_when_changed(self):
        calls = []

        def fake_call(path, method='GET', body=None):
            calls.append((method, path))
            return {'body': current[0]} if path.endswith('/1220') else None
        current = ['old']
        with mock.patch.object(control_tower, 'collect', return_value=self.STATE), \
                mock.patch.object(control_tower.github, 'call', side_effect=fake_call):
            self.assertIn('Live Control Tower', control_tower.update(self.db, apply=False))
            self.assertEqual(control_tower.update(self.db, apply=True), 'updated')
            current[0] = control_tower.render(self.STATE)
            self.assertEqual(control_tower.update(self.db, apply=True), 'unchanged')
        self.assertEqual([m for m, _ in calls].count('PATCH'), 1)

    def test_ci_state_reads_the_ci_check_and_only_each_checks_latest_run(self):
        from ops.jobs import github

        def runs(*rows):
            return {'check_runs': [dict(zip(('id', 'name', 'status', 'conclusion'), r)) for r in rows]}
        cases = [
            (runs((1, 'ci', 'completed', 'success'), (2, 'gates-eval', 'completed', 'failure')), 'success'),
            (runs((1, 'ci', 'completed', 'failure'), (2, 'ci', 'completed', 'success')), 'success'),  # a green re-run
            (runs((1, 'ci', 'in_progress', None)), 'pending'),
            (runs((1, 'suites', 'completed', 'failure')), 'failure'),  # no ci check yet: any latest failure
            (runs(), None),
        ]
        for payload, want in cases:
            with mock.patch.object(github, 'call', return_value=payload):
                self.assertEqual(github.ci_state('abc'), want, payload)

    def test_closes_and_tests_are_read_from_pr_bodies(self):
        from ops.jobs import github
        self.assertEqual(github.closes('Closes #12\nfixes #3, resolves #12'), [3, 12])
        self.assertEqual(github.tests_added('Verification: 41 new tests pass'), 41)
        self.assertIsNone(github.tests_added('no count'))

    def test_job_review_rejected_llm_run_does_not_mask_staleness(self):
        from ops.jobs import job_review
        recent = NOW - timedelta(hours=1)
        con = common.connect(self.db)
        try:
            common.log_run(con, 'forecaster', recent, 'llm', ['scheduled'])
            common.log_run(con, 'forecaster', recent, 'rejected', ['scheduled'])
        finally:
            con.close()
        score = job_review.score_jobs(self.db, now=NOW)
        self.assertTrue(score['jobs']['forecaster']['stale'])
        self.assertIsNone(score['jobs']['forecaster']['last_healthy_at'])

    def test_job_review_prints_the_e8_calibration_section(self):
        """#2801: between looks counts only; on or after a look its result with that look's cutoff; outcomes before
        the window are counted, never scored."""
        from ops.jobs import job_review

        def row(i, day, status='settled'):
            return {'id': f'f{i}', 'market': f'KXS{i % 3}-26-{i}', 'status': status, 'probability': 0.7, 'outcome': 1,
                    'settled_at': f'{day}T19:00:00',
                    'history': [{'at': '2026-11-16T12:45:00Z', 'action': 'seed', 'p': 0.7, 'mid': 0.6}]}
        rows = [row(i, f'2026-12-0{1 + i}') for i in range(3)] + [row(3, '2027-01-20', 'retired'),
                                                                  row(4, '2026-11-10')]
        rows.append({'id': 'live', 'market': 'KXLIVE-1', 'status': 'active', 'probability': 0.5})
        path = Path(self.tmp.name) / 'copy.json'
        path.write_text(json.dumps({'forecasts': rows, 'last_review': {}}))
        with mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            job_review.main(['--db', str(self.db), '--forecasts', str(path)])
        text = out.getvalue()
        self.assertIn('Window from 2026-11-20, counts only between looks: 4 tickers settled in 3 families', text)
        self.assertIn('Events needed for 80% power at the planning bounds (SD 0.12): 0.02: 283 (279 to go)', text)
        self.assertIn('outcomes outside the window, never scored: 1', text)
        self.assertNotIn('Brier AI minus market', text)                  # no difference between looks
        c = job_review.calibration(rows, '2027-01-22')
        self.assertEqual((c['look']['date'], c['look']['n'], c['next_look']), ('2027-01-15', 3, '2027-02-16'))
        self.assertAlmostEqual(c['look']['mean'], 0.09 - 0.16)
        self.assertEqual((c['running']['n'], c['look']['verdict']), (4, 'insufficient'))
        self.assertIn('Look 2027-01-15 (settled before it): 3 tickers', job_review.format_calibration(c))

if __name__ == '__main__':
    unittest.main()
