"""AI ideas (ADR 0033, ADR 0035): always recorded and scored in shadow; they reach the paper sleeve only with AI_IDEAS_TRADE=1."""
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.analyst import shadow_ideas as si
from ops.jobs import common, desk_ideas

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 3, 14, 45, tzinfo=timezone.utc)   # a Tuesday, during the session
SOURCES = [{'n': 1, 'headline': 'desk', 'url': None}, {'n': 2, 'headline': 'wire', 'url': 'https://x.test/a'}]
IDEA = {'symbol': 'AAPL', 'side': 'long', 'thesis': 'Catalyst in the data and not yet in the price.',
        'bear_case': 'The market may already expect this and the report could still disappoint.',
        'risk_check': {'verdict': 'approve', 'reason': 'fine'}, 'invalidation': 'A miss on the report.', 'stop_pct': 4, 'target_pct': 8, 'conviction': 0.5, 'refs': [2]}


def bars(closes):
    return pd.DataFrame({'close': list(closes.values())}, index=pd.to_datetime(list(closes)))


def cleaned(**over):
    return {'symbol': 'AAPL', 'side': 'long', 'thesis': 't', 'bear_case': 'b', 'risk_check': {'verdict': 'approve', 'reason': 'r'},
            'stop_pct': 4.0, 'target_pct': 8.0, 'conviction': 0.5, 'sources': [], **over}


class Record(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def test_one_open_idea_per_symbol_and_side(self):
        self.assertEqual(si.record([cleaned(), cleaned()], 'm', NOW, self.dir), 1)
        self.assertEqual(si.record([cleaned()], 'm', NOW, self.dir), 0)
        self.assertEqual(si.record([cleaned(side='short')], 'm', NOW, self.dir), 1)
        self.assertEqual(si.summary(self.dir)['open'], 2)

    def test_each_idea_names_the_call_that_wrote_it(self):
        # #2483: the journal joins a scored idea to its answer (job_runs) and its inputs (llm_prompts).
        call = {'run_id': 'r1', 'prompt_version': 'v1', 'prompt_hash': 'h1'}
        si.record([cleaned()], 'm', NOW, self.dir, call=call)
        ideas, _ = si.read(self.dir)
        self.assertEqual({k: ideas[0][k] for k in si.CALL_KEYS}, call)

    def test_the_record_names_its_population_apart_from_the_booked_scorecard(self):
        # #2031: the shadow record scores every idea at the next close; the AI-ideas scorecard covers booked ideas only
        got = si.summary(self.dir)['population']
        self.assertIn('every idea', got)
        self.assertIn('booked ideas only', got)

    def test_it_enters_at_the_first_close_after_the_idea_never_the_price_before_it(self):
        si.record([cleaned(stop_pct=25.0, target_pct=10.0)], 'm', NOW, self.dir)
        closes = {'2026-11-02': 50.0, '2026-11-03': 100.0, '2026-11-04': 105.0, '2026-11-05': 111.0}
        spy = {'2026-11-02': 500.0, '2026-11-03': 500.0, '2026-11-04': 505.0, '2026-11-05': 510.0}
        fake = lambda s: bars(spy if s == 'SPY' else closes)
        self.assertEqual(si.score_due(fake, datetime(2026, 11, 3, 18, tzinfo=timezone.utc), self.dir)['scored'], 0)  # today's bar is open
        out = si.score_due(fake, datetime(2026, 11, 6, 12, tzinfo=timezone.utc), self.dir)
        self.assertEqual(out['scored'], 1)
        _, scores = si.read(self.dir)
        s = next(iter(scores.values()))
        self.assertEqual((s['entry']['price'], s['exit']['reason'], s['exit']['price']), (100.0, 'target', 111.0))
        self.assertEqual(s['benchmark_pct'], 2.0)
        self.assertEqual(s['excess_pct'], round(s['return_pct'] - 2.0, 3))
        got = si.summary(self.dir)
        self.assertEqual((got['scored'], got['wins'], got['open']), (1, 1, 0))
        self.assertEqual(si.score_due(fake, datetime(2026, 11, 7, tzinfo=timezone.utc), self.dir)['scored'], 0)  # scored once

    def test_a_short_gains_when_the_price_falls_and_is_held_against_spy_the_other_way(self):
        si.record([cleaned(side='short', stop_pct=25.0, target_pct=5.0)], 'm', NOW, self.dir)
        closes = {'2026-11-03': 100.0, '2026-11-04': 94.0}
        spy = {'2026-11-03': 500.0, '2026-11-04': 495.0}
        si.score_due(lambda s: bars(spy if s == 'SPY' else closes), datetime(2026, 11, 5, tzinfo=timezone.utc), self.dir)
        s = next(iter(si.read(self.dir)[1].values()))
        self.assertGreater(s['return_pct'], 0)
        self.assertEqual(s['excess_pct'], round(s['return_pct'] + s['benchmark_pct'], 3))

    def test_vetoed_ideas_are_counted_apart(self):
        si.record([cleaned(stop_pct=25.0, target_pct=5.0, risk_check={'verdict': 'veto', 'reason': 'r'})], 'm', NOW, self.dir)
        closes = {'2026-11-03': 100.0, '2026-11-04': 106.0}
        si.score_due(lambda s: bars(closes), datetime(2026, 11, 5, tzinfo=timezone.utc), self.dir)
        got = si.summary(self.dir)
        self.assertEqual((got['scored'], got['vetoed_scored']), (0, 1))

    def test_a_symbol_whose_bars_fail_stays_pending(self):
        si.record([cleaned()], 'm', NOW, self.dir)
        def fake(_):
            raise OSError('down')
        out = si.score_due(fake, datetime(2026, 11, 20, tzinfo=timezone.utc), self.dir)
        self.assertEqual((out['scored'], out['pending']), (0, 1))
        self.assertTrue(out['bars_failed'])


def nasdaq(reports, down=()):
    """A fake Nasdaq day fetch: ``reports`` {date: [(symbol, time, eps)]}; a date in ``down`` fails."""
    def fetch(day):
        if day in down:
            raise OSError('calendar down')
        return [{'symbol': sym, 'name': sym, 'time': t, 'marketCap': '$300,000,000,000', 'epsForecast': '$1.00', 'eps': eps}
                for sym, t, eps in reports.get(day, [])]
    return fetch


NO_REPORTS = nasdaq({})  # a calendar with no report on any day


class EarningsTag(unittest.TestCase):
    """#2521: an idea whose horizon spans an earnings report is an earnings bet, tagged at record time and scored apart."""
    def setUp(self):
        from lab.calendars import earnings
        patcher = mock.patch.dict(earnings._CACHE, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def test_the_horizon_ends_at_the_fifth_close_after_the_entry_close(self):
        # written Tuesday 09:45 ET: entry at Tuesday's close, then Wed, Thu, Fri, Mon, Tue
        self.assertEqual(si.horizon_close(NOW).isoformat(), '2026-11-10T16:00:00-05:00')

    def test_an_idea_written_before_a_report_inside_its_horizon_is_tagged_and_one_with_none_is_not(self):
        tags = si.earnings_tags(['AAPL', 'MSFT'], NOW, fetch=nasdaq({'2026-11-05': [('AAPL', 'time-after-hours', None)]}))
        si.record([cleaned(), cleaned(symbol='MSFT')], 'm', NOW, self.dir, tags=tags)
        rows = {i['symbol']: i for i in si.read(self.dir)[0]}
        self.assertIs(rows['AAPL']['spans_earnings'], True)
        self.assertEqual(rows['AAPL']['earnings_report']['date'], '2026-11-05')
        self.assertIs(rows['MSFT']['spans_earnings'], False)

    def test_a_report_already_out_or_after_the_last_close_is_outside_the_horizon(self):
        fetch = nasdaq({'2026-11-03': [('AAPL', 'time-pre-market', None), ('NVDA', 'time-after-hours', '$1.10')],
                        '2026-11-10': [('MSFT', 'time-after-hours', None), ('AMZN', 'time-not-supplied', None)]})
        tags = si.earnings_tags(['AAPL', 'NVDA', 'MSFT', 'AMZN'], NOW, fetch=fetch)
        self.assertEqual({s: t['spans_earnings'] for s, t in tags.items()},
                         {'AAPL': False, 'NVDA': False, 'MSFT': False, 'AMZN': True})  # no stated time counts as inside

    def test_a_report_out_this_morning_does_not_hide_a_later_one_inside_the_horizon(self):
        # #2599: the calendar gives a symbol's first report; one already out today hid the one the idea would hold through
        fetch = nasdaq({'2026-11-03': [('AAPL', 'time-pre-market', '$1.10'), ('NVDA', 'time-pre-market', '$2.00')],
                        '2026-11-06': [('AAPL', 'time-after-hours', None)]})
        tags = si.earnings_tags(['AAPL', 'NVDA'], NOW, fetch=fetch)
        self.assertIs(tags['AAPL']['spans_earnings'], True)
        self.assertEqual(tags['AAPL']['earnings_report']['date'], '2026-11-06')
        self.assertIs(tags['NVDA']['spans_earnings'], False)   # out this morning and nothing after it

    def test_every_symbol_is_looked_up_and_one_that_cannot_be_is_unknown(self):
        # #2599: the calendar takes 20 symbols a call; the rest read as "no report" without ever being asked
        names = [f'S{n:02d}' for n in range(25)]
        tags = si.earnings_tags([*names, ' '], NOW, fetch=nasdaq({'2026-11-05': [('S22', 'time-after-hours', None)]}))
        self.assertIs(tags['S22']['spans_earnings'], True)
        self.assertIs(tags['S24']['spans_earnings'], False)
        self.assertIsNone(tags[' ']['spans_earnings'])   # nothing to look up: unknown with its reason, never "no report"
        self.assertIn('not looked up', tags[' ']['earnings_report']['error'])

    def test_a_failed_calendar_day_is_unknown_never_no_report(self):
        tags = si.earnings_tags(['AAPL', 'MSFT'], NOW, fetch=nasdaq({'2026-11-04': [('AAPL', 'time-after-hours', None)]},
                                                                     down={'2026-11-06'}))
        self.assertIs(tags['AAPL']['spans_earnings'], True)
        self.assertIsNone(tags['MSFT']['spans_earnings'])
        self.assertIn('2026-11-06', tags['MSFT']['earnings_report']['error'])
        si.record([cleaned(symbol='MSFT')], 'm', NOW, self.dir)  # no tags at all: unknown
        self.assertIsNone(si.read(self.dir)[0][0]['spans_earnings'])

    def test_the_summary_scores_spanning_and_other_ideas_apart_and_an_untagged_old_idea_is_unknown(self):
        tags = {'AAPL': {'spans_earnings': True}, 'MSFT': {'spans_earnings': False}}
        si.record([cleaned(stop_pct=25.0, target_pct=50.0), cleaned(symbol='MSFT', stop_pct=25.0, target_pct=50.0)], 'm', NOW,
                  self.dir, tags=tags)
        old = {'schema': 1, 'type': 'shadow_idea', 'id': 'sh-old-NVDA', 'decided_at': NOW.isoformat(), 'symbol': 'NVDA',
               'side': 'long', 'verdict': 'approve', 'stop_pct': 25.0, 'target_pct': 50.0, 'horizon_sessions': 5}
        si._append(Path(self.dir) / si.FILE, [old])  # written before the tag existed
        up = {'2026-11-03': 100.0, '2026-11-04': 101, '2026-11-05': 102, '2026-11-06': 103, '2026-11-09': 104, '2026-11-10': 110.0}
        down = {d: 200 - v for d, v in up.items()}
        flat = {d: 100.0 for d in up}
        series = {'AAPL': up, 'MSFT': down, 'NVDA': flat, 'SPY': flat}
        si.score_due(lambda s: bars(series[s]), datetime(2026, 11, 12, tzinfo=timezone.utc), self.dir)
        got = si.summary(self.dir)['by_earnings']
        self.assertEqual((got['spanning']['scored'], got['spanning']['wins']), (1, 1))
        self.assertEqual((got['not_spanning']['scored'], got['not_spanning']['wins']), (1, 0))
        self.assertEqual(got['unknown']['scored'], 1)
        self.assertGreater(got['spanning']['mean_return_pct'], 0)
        self.assertLess(got['not_spanning']['mean_return_pct'], 0)
        rows = {r['symbol']: r['spans_earnings'] for r in si.summary(self.dir)['rows']}
        self.assertEqual(rows, {'AAPL': True, 'MSFT': False, 'NVDA': None})
        record = desk_ideas.track(si.summary(self.dir))
        self.assertEqual(record['by_earnings']['spanning']['scored'], 1)
        self.assertNotIn('basis', record['by_earnings'])
        self.assertIn('"not_spanning"', desk_ideas.prompt({'at': 'now', 'sources': SOURCES, 'track': record}, ['scheduled_ideas']))


class Job(unittest.TestCase):
    def test_the_analysts_rules_apply_and_a_source_is_required(self):
        ideas, refused = desk_ideas.check({'ideas': [IDEA, {**IDEA, 'symbol': 'TEVA'}, {**IDEA, 'refs': [99]}, {**IDEA, 'target_pct': 4}]}, SOURCES)
        self.assertEqual([i['symbol'] for i in ideas], ['AAPL'])
        self.assertEqual(ideas[0]['sources'], ['https://x.test/a'])
        self.assertEqual(len(refused), 3)
        with self.assertRaises(ValueError):
            desk_ideas.check({'no': 'ideas'}, SOURCES)

    def _run(self, tmp, answer, trade=None, quotes=lambda symbols: {},
             borrow=lambda symbols: {s: {'shortable': True, 'easy_to_borrow': True} for s in symbols}, inputs=None,
             calendar=NO_REPORTS):
        from lab.trading import live
        from lab.calendars import earnings
        from lab.analyst import documents as analyst
        env = {'GEMINI_API_KEY': 'x', **({desk_ideas.TRADE_ENV: trade} if trade is not None else {})}
        with mock.patch.object(live, 'STATE_DIR', Path(tmp)), mock.patch.object(analyst, 'STATE', Path(tmp) / 'analyst'), \
                mock.patch.dict(os.environ, env), mock.patch.dict(earnings._CACHE, clear=True):
            if trade is None:
                os.environ.pop(desk_ideas.TRADE_ENV, None)
            db = Path(tmp) / 'desk.sqlite'
            cfg = common.LLMConfig(model='gemini-x', budget_usd=1.0, api_key='x', base_url='https://x.test') \
                if 'base_url' in common.LLMConfig.__dataclass_fields__ else common.LLMConfig.from_env()
            inputs = inputs or {'at': 'now', 'positions': [{'symbol': 'MA'}], 'sources': SOURCES}
            text = json.dumps(answer)
            res = desk_ideas.run(NOW, db, inputs, True, cfg, common.OneCall(lambda *a, **k: (text, 10, 10)), bars=lambda s: bars({}),
                                 quotes=quotes, borrow=borrow, calendar=calendar)
            return res, analyst.load('ideas')

    def test_without_the_switch_a_run_records_shadow_ideas_and_leaves_the_sleeves_file_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': [IDEA]})
            self.assertEqual(si.summary(tmp)['n'], 1, res.output)
            row = si.read(tmp)[0][0]   # #2483: the idea names its call, and that call's prompt is kept
            self.assertEqual((row['run_id'], row['prompt_version']), (res.run_id, desk_ideas.PROMPT_VERSION))
            self.assertIs(row['spans_earnings'], False)  # #2521: the job tags each idea from the calendar at record time
            con = common.connect(Path(tmp) / 'desk.sqlite')
            try:
                self.assertEqual(con.execute('SELECT job FROM llm_prompts WHERE prompt_hash = ?', (row['prompt_hash'],)).fetchone()[0],
                                 'desk_ideas')
            finally:
                con.close()
            self.assertFalse((Path(tmp) / 'analyst' / 'ideas.json').exists())
            self.assertIsNone(doc)
        for value in ('0', '', 'true'):
            self.assertFalse(desk_ideas.trading({desk_ideas.TRADE_ENV: value}))
        self.assertTrue(desk_ideas.trading({desk_ideas.TRADE_ENV: ' 1 '}))

    def test_past_ideas_like_todays_are_recalled_in_the_one_call_and_the_new_idea_keeps_its_context(self):
        """#2763: a scored past idea in a held name reaches the prompt with its outcome; the new idea stores the regime
        and triggers it was made under, and the run logs the count."""
        from lab.core import desk_db
        with tempfile.TemporaryDirectory() as tmp:
            past = Path(tmp) / 'records'
            past.mkdir()
            old = {'schema': 1, 'type': 'shadow_idea', 'id': 'sh-2026-10-01-MA-long', 'decided_at': '2026-10-01T21:00:00+00:00',
                   'symbol': 'MA', 'side': 'long', 'verdict': 'approve', 'thesis': 'card volumes'}
            (past / 'shadow_ideas.jsonl').write_text(json.dumps(old) + '\n')
            (past / 'shadow_idea_scores.jsonl').write_text(json.dumps(
                {'idea_id': old['id'], 'scored_at': '2026-10-08T21:10:00+00:00', 'return_pct': -2.5, 'excess_pct': -3.0,
                 'exit': {'reason': 'stop'}}) + '\n')
            desk_db.import_logs(past, Path(tmp) / 'desk.sqlite')
            prompts = []
            real = common.OneCall.__call__
            with mock.patch.object(common.OneCall, '__call__', lambda self, cfg, system, prompt, **kw: prompts.append(prompt) or real(self, cfg, system, prompt, **kw)):
                res, _ = self._run(tmp, {'ideas': [IDEA]}, inputs={'at': 'now', 'positions': [{'symbol': 'MA'}], 'sources': SOURCES,
                                                                   'market_read': {'regime': {'label': 'Risk-on', 'score': 60}}})
            [text] = prompts
            self.assertIn(desk_ideas.RECALL_TITLE, text)
            self.assertIn('2026-10-01 MA long (approve): -2.50% after costs, -3.00% vs SPY, exit stop', text)
            self.assertLess(text.index(desk_ideas.RECALL_TITLE), text.index('Answer {'))
            self.assertIn('recalled: 1', res.output)
            row = si.read(tmp)[0][-1]
            self.assertEqual((row['symbol'], row['regime'], row['triggers']), ('AAPL', 'Risk-on', ['scheduled_ideas']))

    def test_a_recall_that_fails_costs_no_idea_and_is_named_on_the_row(self):
        """#3292: inputs of the wrong shape and an error inside recall leave the run to go on without it."""
        self.assertEqual(desk_ideas.recall_symbols({'positions': [{'symbol': 'ma'}, 'x'], 'upcoming_catalysts': [1]}), ['MA'])
        from lab.analyst import recall
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recall, 'cases', side_effect=TypeError('bad row')):
            res, _ = self._run(tmp, {'ideas': [IDEA]})
            self.assertEqual(si.summary(tmp)['n'], 1, res.output)
            self.assertIn('recalled: 0 (recall failed: TypeError: bad row)', res.output)

    def test_without_past_cases_the_prompt_has_no_recall_block(self):
        inputs = {'at': 'now', 'sources': SOURCES}
        self.assertEqual(desk_ideas.prompt({**inputs, 'recall_cases': ''}, ['scheduled_ideas']),
                         desk_ideas.prompt(inputs, ['scheduled_ideas']))
        self.assertNotIn('recall_cases', desk_ideas.prompt({**inputs, 'recall_cases': 'x'}, ['scheduled_ideas']))

    def test_the_prompt_version_changes_with_the_shared_brief_wording(self):
        """#2577: each call starts with desk_brief.prompt, so its static wording is part of the ideas version."""
        from ops.jobs import desk_brief
        self.assertEqual(desk_ideas.prompt_version(), desk_ideas.PROMPT_VERSION)
        real = desk_brief.prompt
        for line in ('Numbered sources', 'Large companies reporting', 'Upcoming catalysts', 'NEWS UNAVAILABLE', 'Desk data at'):
            with self.subTest(line=line), mock.patch.object(desk_brief, 'prompt',
                                                            lambda i, f, line=line: real(i, f).replace(line, line + ' (edited)')):
                self.assertNotEqual(desk_ideas.prompt_version(), desk_ideas.PROMPT_VERSION)
        with mock.patch.object(desk_brief, 'TEMPLATE', desk_brief.TEMPLATE + ' edited'):   # the brief's answer line is never sent
            self.assertEqual(desk_ideas.prompt_version(), desk_ideas.PROMPT_VERSION)

    def test_with_the_switch_the_ideas_reach_the_sleeves_file_with_their_model_and_stable_ids(self):
        veto = {**IDEA, 'symbol': 'MSFT', 'side': 'short', 'risk_check': {'verdict': 'veto', 'reason': 'priced in'}}
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': [IDEA, {**IDEA, 'conviction': 0.9}, veto]}, trade='1')
            self.assertIn('posted 1 approved and 1 vetoed', res.output)
            self.assertEqual([i['id'] for i in doc['items']], ['ai-aapl-long'])  # the repeat is posted once
            self.assertEqual(doc['prompt_version'], desk_ideas.PROMPT_VERSION)  # #2387: served, not only in summary
            self.assertEqual([i['id'] for i in doc['vetoed']], ['ai-msft-short'])
            self.assertEqual(doc['items'][0]['venue'], 'alpaca')  # what lab.trading.live.refresh_ai_sleeve books
            self.assertEqual(doc['items'][0]['sources'], ['https://x.test/a'])
            self.assertEqual(doc['source'], 'desk_ideas')
            self.assertTrue(doc['model'])
            self.assertEqual(si.summary(tmp)['n'], 2)  # the shadow record is kept beside it

    @staticmethod
    def _snap(trade, bid, ask, low, high):  # one Alpaca IEX snapshot, quote and daily bar in NOW's session
        at = '2026-11-03T14:44:00Z'
        return {'latestTrade': {'p': trade, 't': at}, 'latestQuote': {'bp': bid, 'ap': ask, 't': at},
                'dailyBar': {'t': '2026-11-03T05:00:00Z', 'l': low, 'h': high, 'c': trade}, 'prevDailyBar': {'c': trade}}

    def test_a_price_outside_the_quote_or_the_daily_bar_is_never_sized_at_any_tier(self):
        # DA-NOW-PRICE: NOW printed 130.00 against bid 143.46 / ask 156.45 (2026-10-28); a vetoed idea would still be
        # booked at the quarter-size tier (lab.trading.live.AI_VETO_SIZE), so it must leave ``vetoed`` too.
        market = {'NOW': self._snap(130.0, 143.46, 156.45, 128.0, 158.0),
                  'MSFT': self._snap(141.0, 140.0, 160.0, 145.0, 150.0),  # inside a wide quote, outside the day's range
                  'AAPL': self._snap(150.0, 149.9, 150.1, 148.0, 151.0)}
        now_idea = {**IDEA, 'symbol': 'NOW'}
        veto = {**IDEA, 'symbol': 'MSFT', 'side': 'short', 'risk_check': {'verdict': 'veto', 'reason': 'priced in'}}
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': [now_idea, veto, IDEA]}, trade='1', quotes=lambda symbols: market)
            self.assertEqual([i['symbol'] for i in doc['items']], ['AAPL'])
            self.assertEqual(doc['vetoed'], [])
            self.assertEqual([(r['symbol'], r['verdict']) for r in doc['price_refused']], [('NOW', 'approve'), ('MSFT', 'veto')])
            self.assertIn('outside the quote 143.46 / 156.45', doc['price_refused'][0]['reason'])
            self.assertIn('outside the daily bar 145 - 150', doc['price_refused'][1]['reason'])
            self.assertIn('posted 1 approved and 0 vetoed', res.output)
            self.assertIn('NOW long: price check: reference 130 is outside the quote', res.output)

    def test_a_short_the_account_cannot_borrow_is_never_sized_at_any_tier(self):
        # DA-SHORT-RESTRICTED (#1994): a vetoed short is still booked at the quarter-size tier (lab.trading.live.AI_VETO_SIZE),
        # so a short on a name not shortable, hard to borrow or with no readable asset record leaves ``vetoed`` too.
        assets = {'NOW': {'shortable': True, 'easy_to_borrow': False}, 'MSFT': {'shortable': False, 'easy_to_borrow': False},
                  'TSLA': {'error': 'HTTPError: 404'}, 'AMD': {'shortable': True, 'easy_to_borrow': True}}
        asked = []

        def borrow(symbols):
            asked.append(symbols)
            return {s: assets[s] for s in symbols}
        veto = {'risk_check': {'verdict': 'veto', 'reason': 'crowded'}}
        ideas = [{**IDEA, 'symbol': 'NOW', 'side': 'short', **veto}, {**IDEA, 'symbol': 'MSFT', 'side': 'short'},
                 {**IDEA, 'symbol': 'TSLA', 'side': 'short', **veto}, {**IDEA, 'symbol': 'AMD', 'side': 'short', **veto},
                 IDEA]
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': ideas}, trade='1', borrow=borrow)
            self.assertEqual(asked, [['AMD', 'MSFT', 'NOW', 'TSLA']])  # shorts only: a long needs no borrow
            self.assertEqual([i['symbol'] for i in doc['items']], ['AAPL'])
            self.assertEqual([i['symbol'] for i in doc['vetoed']], ['AMD'])  # the quarter-size tier keeps a borrowable short
            self.assertEqual([(r['symbol'], r['verdict'], r['reason']) for r in doc['borrow_refused']],
                             [('NOW', 'veto', 'borrow check: hard to borrow at Alpaca'),
                              ('MSFT', 'approve', 'borrow check: not shortable at Alpaca'),
                              ('TSLA', 'veto', 'borrow check: asset record unavailable (HTTPError: 404)')])
            self.assertIn('posted 1 approved and 1 vetoed', res.output)
            self.assertIn('NOW short: borrow check: hard to borrow at Alpaca', res.output)
        from lab.analyst import documents as analyst
        short = {**IDEA, 'venue': 'alpaca', 'id': 's', 'side': 'short', **veto}
        self.assertEqual(analyst.validate('ideas', {'items': [short]}, now=NOW, assets={})['borrow_refused'][0]['reason'],
                         'borrow check: no asset record')
        self.assertEqual(len(analyst.validate('ideas', {'items': [{**short, 'side': 'long'}]}, now=NOW, assets={})['vetoed']), 1)
        self.assertNotIn('borrow_refused', analyst.validate('ideas', {'items': [short]}, now=NOW))  # no assets: unchecked

    def test_asset_records_never_raise_a_failed_read_is_the_symbols_error(self):
        from lab.desk import intel
        with mock.patch.object(intel, '_alpaca_headers', lambda: {'k': 'v'}), \
                mock.patch.object(intel, '_get', side_effect=[{'symbol': 'NOW', 'easy_to_borrow': False}, OSError('down')]) as get:
            out = desk_ideas.asset_records(['NOW', 'BRK.B'])
        self.assertEqual(out, {'NOW': {'symbol': 'NOW', 'easy_to_borrow': False}, 'BRK.B': {'error': 'OSError: down'}})
        self.assertTrue(get.call_args_list[1].args[0].endswith('/v2/assets/BRK.B'))
        with mock.patch.object(intel, '_alpaca_headers', lambda: None):
            self.assertEqual(desk_ideas.asset_records(['NOW']), {'NOW': {'error': 'ValueError: no Alpaca key'}})

    def test_no_quotes_to_check_against_posts_nothing_to_the_sleeve(self):
        def down(symbols):
            raise OSError('market data down')
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': [IDEA]}, trade='1', quotes=down)
            self.assertIsNone(doc)
            self.assertIn('sleeve post refused: market data down', res.output)
            self.assertEqual(si.summary(tmp)['n'], 1)  # the shadow record stands

    def test_a_quoted_price_is_checked_and_one_nothing_confirms_is_refused(self):
        from lab.analyst import documents as analyst
        idea = {**IDEA, 'venue': 'alpaca', 'id': 'a', 'price': 130.0}
        market = {'AAPL': self._snap(150.0, 149.9, 150.1, 148.0, 151.0)}
        doc = analyst.validate('ideas', {'items': [idea]}, now=NOW, market=market)
        self.assertEqual((doc['items'], doc['price_refused'][0]['symbol']), ([], 'AAPL'))
        self.assertEqual(analyst.validate('ideas', {'items': [{**idea, 'price': 150.02}]}, now=NOW, market=market)
                         ['items'][0]['quoted_price'], 150.02)
        self.assertIn('no valid two-sided quote',
                      analyst.validate('ideas', {'items': [idea]}, now=NOW, market={})['price_refused'][0]['reason'])
        self.assertEqual(len(analyst.validate('ideas', {'items': [{**idea, 'price': None}]}, now=NOW, market={})['items']), 1)
        self.assertNotIn('price_refused', analyst.validate('ideas', {'items': [idea]}, now=NOW))  # no market: unchecked
        with self.assertRaises(ValueError):
            analyst.validate('ideas', {'items': [{**idea, 'price': -1}]}, now=NOW)

    def test_a_post_keeps_one_side_per_symbol_and_names_the_refused_one(self):
        # #1974: a long and a short in the same name in one post would both have been booked.
        short = {**IDEA, 'side': 'short', 'conviction': 0.9}
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': [IDEA, short, {**IDEA, 'symbol': 'MSFT', 'side': 'short'}]}, trade='1')
            self.assertEqual([i['id'] for i in doc['items']], ['ai-aapl-long', 'ai-msft-short'], res.output)
            self.assertEqual(doc['refused'], ['AAPL short: opposite side of the long posted first'])
            self.assertIn('refused AAPL short', res.output)

    def test_a_posted_idea_is_booked_by_the_ai_sleeve_end_to_end(self):
        from lab.trading import live
        from lab.analyst import documents as analyst
        from tests.analyst.test_analyst import Broker, analyst_clock
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': [IDEA]}, trade='1')
            self.assertEqual(doc['items'][0]['id'], 'ai-aapl-long', res.output)
            journal, api, at = {'sleeves': {}}, Broker(200.0), NOW + timedelta(minutes=5)
            with mock.patch.object(analyst, 'STATE', Path(tmp) / 'analyst'), analyst_clock(self, at), \
                    mock.patch.dict(os.environ, {'STAGING': ''}):
                first = live.refresh_ai_sleeve(api, journal, 100_000, at)
                want = int(100_000 * live.AI_ALLOCATION * live.AI_MAX_IDEA_SHARE // 200)  # one idea: the per-idea cap
                self.assertEqual((first['pending'], journal['sleeves']['ai-ideas']['shares']), (1, {'AAPL': want}))
                api.trade(journal, at)
                out = live.refresh_ai_sleeve(api, journal, 100_000, at + timedelta(minutes=5))
            idea = journal['ai_ideas']['ideas']['ai-aapl-long']
            self.assertEqual((out['confirmed'], idea['status'], idea['shares'], idea['stop_pct']), (['ai-aapl-long'], 'open', want, 4))
            self.assertEqual(idea['sources'], ['https://x.test/a'])

    def test_a_thesis_on_an_earnings_report_already_out_is_refused(self):
        """#2522: a report whose status is ``reported`` is no coming catalyst; a post-report drift idea still passes."""
        coming = {**IDEA, 'thesis': 'Long into the upcoming earnings report: guidance not in the price.'}
        drift = {**IDEA, 'thesis': 'Beat and raised; the drift after the report is not yet in the price.'}
        for where in ({'upcoming_catalysts': {'rows': [{'kind': 'earnings', 'symbol': 'AAPL', 'status': 'reported'}]}},
                      {'earnings': [{'symbol': 'AAPL', 'status': 'reported'}]}):
            ideas, refused = desk_ideas.check({'ideas': [coming]}, SOURCES, {'sources': SOURCES, **where}, NOW)
            self.assertEqual((ideas, refused), ([], ['AAPL: catalyst passed: AAPL earnings already reported']))
            self.assertEqual(len(desk_ideas.check({'ideas': [drift]}, SOURCES, {'sources': SOURCES, **where}, NOW)[0]), 1)
        upcoming = {'upcoming_catalysts': {'rows': [{'kind': 'earnings', 'symbol': 'AAPL', 'status': 'upcoming'}]}}
        self.assertEqual(len(desk_ideas.check({'ideas': [coming]}, SOURCES, {'sources': SOURCES, **upcoming}, NOW)[0]), 1)

    def test_an_idea_citing_only_stale_news_is_refused_and_fresh_news_passes(self):
        """#2522: every cited source older than desk_brief.NEWS_MAX_AGE_HOURS refuses the idea; one fresh one keeps it."""
        old = (NOW - timedelta(hours=73)).isoformat().replace('+00:00', 'Z')
        fresh = (NOW - timedelta(hours=2)).isoformat().replace('+00:00', 'Z')
        sources = [{'n': 1, 'headline': 'desk', 'url': None}, {'n': 2, 'headline': 'old wire', 'url': 'https://x.test/a', 'at': old},
                   {'n': 3, 'headline': 'new wire', 'url': 'https://x.test/b', 'at': fresh},
                   {'n': 4, 'headline': 'undated wire', 'url': 'https://x.test/c', 'at': 'yesterday'}]
        ideas, refused = desk_ideas.check({'ideas': [IDEA, {**IDEA, 'symbol': 'MSFT', 'refs': [2, 4]}]}, sources, None, NOW)
        self.assertEqual(ideas, [])
        self.assertEqual(refused, ['AAPL: cited news stale: every source older than 72h',
                                   'MSFT: cited news stale: every source older than 72h'])
        for refs in ([3], [2, 3], [1], [1, 2]):   # a fresh story, or the desk's own data read this run, keeps it
            self.assertEqual(len(desk_ideas.check({'ideas': [{**IDEA, 'refs': refs}]}, sources, None, NOW)[0]), 1, refs)
        with tempfile.TemporaryDirectory() as tmp:   # the reason lands in the acted note
            res, _ = self._run(tmp, {'ideas': [IDEA]}, inputs={'at': 'now', 'positions': [{'symbol': 'MA'}], 'sources': sources})
            self.assertIn('0 already open, 1 refused: AAPL: cited news stale', res.output)
            self.assertEqual(si.summary(tmp)['n'], 0)

    def test_an_answer_with_no_valid_idea_posts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            res, doc = self._run(tmp, {'ideas': [{**IDEA, 'refs': [9]}]}, trade='1')  # cites no known source
            self.assertIsNone(doc, res.output)

    def test_the_model_sees_its_own_scored_record(self):
        summary = {'scored': 3, 'wins': 1, 'mean_return_pct': -0.4, 'mean_excess_pct': -0.9, 'vetoed_scored': 0,
                   'vetoed_mean_return_pct': None,
                   'rows': [{'symbol': 'NVDA', 'side': 'long', 'verdict': 'approve', 'status': 'scored', 'return_pct': -2.1,
                             'excess_pct': -2.5, 'exit': 'stop', 'thesis': 'long text'}]}
        record = desk_ideas.track(summary)
        self.assertEqual(record['mean_excess_pct'], -0.9)
        self.assertEqual(record['newest'][0]['exit'], 'stop')
        self.assertNotIn('thesis', record['newest'][0])
        text = desk_ideas.prompt({'at': 'now', 'sources': SOURCES, 'track': record}, ['scheduled_ideas'])
        self.assertIn('"mean_excess_pct": -0.9', text)

    def test_no_ideas_code_can_reach_a_broker_and_only_post_writes_the_sleeves_file(self):
        for path in ('lab/analyst/shadow_ideas.py', 'ops/jobs/desk_ideas.py'):
            code = re.sub(r'""".*?"""', '', (ROOT / path).read_text(encoding='utf-8'), flags=re.S)
            self.assertNotRegex(code, r'submit|place_order|Alpaca\(|/v2/orders', path)
        shadow = re.sub(r'""".*?"""', '', (ROOT / 'lab/analyst/shadow_ideas.py').read_text(encoding='utf-8'), flags=re.S)
        self.assertNotRegex(shadow, r'analyst\.save|\bideas\.json')
        job = (ROOT / 'ops/jobs/desk_ideas.py').read_text(encoding='utf-8')
        self.assertEqual(job.count("analyst.save('ideas'"), 1)
        self.assertIn('if trading() and ideas:', job)
        for path in [ROOT / 'lab/trading/live.py', *sorted((ROOT / 'lab/trading').glob('live_*.py'))]:  # parts: #2491
            self.assertNotIn('shadow_ideas', path.read_text(encoding='utf-8'), path.name)

if __name__ == '__main__':
    unittest.main()
