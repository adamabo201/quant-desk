"""Scored AI-analyst vetoes and structured retros (lab/analyst/vetoes.py, lab/analyst/retros.py; #122 plan step 3, SYNC-20260926-C22).

Proves: vetoes are recorded at decision time with a reference price and its as_of, and nothing is reconstructed for a
post made before recording began; hypothetical returns never reach the AI book, a sleeve, a P&L or a NAV; horizon
scoring with the stop, the target and the stressed costs (the same formula as the taken ideas'); pending, unscorable
and taken-later vetoes; the hit rate with N and its interval; retros that say ``insufficient`` below the minimum sample
and are never rewritten; the hooks never cost the sleeve its run; the evidence API's veto and retro answers.
"""
import copy
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from lab.analyst import documents as analyst, retros, vetoes
from lab.desk import evidence as ev
from tests.analyst.test_analyst import IDEA, Broker, analyst_clock
from tests.trading.test_live import history

T0 = datetime(2026, 9, 28, 14, 0, tzinfo=timezone.utc)  # a Monday, 10:00 New York
VETOED = {**IDEA, 'id': 'aapl-1', 'symbol': 'AAPL', 'side': 'short', 'stop_pct': 4, 'target_pct': 8,
          'risk_check': {'verdict': 'veto', 'reason': 'earnings inside the horizon; the short squeezes'}}


class TimedBroker(Broker):
    """Snapshots whose latest trade carries its own time, as Alpaca's do, with a two-sided quote at the print
    (``quoted = False`` serves the trade alone: no market data to confirm it, #2005)."""
    trade_at = '2026-09-28T14:00:59Z'
    quoted = True

    def snapshots(self, symbols):
        self.asked = getattr(self, 'asked', []) + [list(symbols)]
        quote = {'latestQuote': {'bp': self.p, 'ap': self.p}} if self.quoted else {}
        return {s: {'latestTrade': {'p': self.p, 't': self.trade_at}, **quote, **history(self.p)} for s in symbols}


def rec(side='long', stop=5.0, target=None, price=100.0, as_of='2026-09-28T15:00:00+00:00', kind='stock', code='analyst_veto'):
    return {'schema': 1, 'type': 'veto', 'veto_id': vetoes.veto_id(as_of, f'x-{side}-{stop}-{target}-{price}-{code}'),
            'decided_at': as_of, 'post_at': as_of, 'recorded_at': as_of, 'idea_id': f'x-{side}', 'symbol': 'AAPL', 'side': side,
            'reason_code': code, 'stop_pct': stop, 'target_pct': target, 'horizon_sessions': vetoes.HORIZON_SESSIONS,
            'reference': {'price': price, 'as_of': as_of, 'source': vetoes.REFERENCE_SOURCE},
            'cost_model': {'class': kind, 'per_side_bps': live.AI_COST_BPS[kind], 'borrow_annual': 0.03 if kind == 'stock' else 0.01},
            'basis': vetoes.BASIS}


def closes(values, first=date(2026, 9, 28)):
    days = pd.bdate_range(first, periods=len(values))
    return list(zip(days, values))


LATER = datetime(2026, 10, 30, tzinfo=timezone.utc)


class Recording(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / 'analyst').mkdir()
        for p in (patch.object(analyst, 'STATE', self.dir / 'analyst'), patch.object(live, 'STATE_DIR', self.dir / 'live'),
                  analyst_clock(self, T0)):
            p.start()
            self.addCleanup(p.stop)

    def post(self, items, at):
        self.analyst_now = at
        analyst.save('ideas', analyst.validate('ideas', {'items': items}))

    def test_recorded_at_decision_time_and_nothing_reconstructed_before_recording(self):
        self.post([IDEA, VETOED], T0)
        journal, api = {'sleeves': {}}, TimedBroker(200.0)
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=1))
        box = journal['vetoes']
        self.assertEqual(box['since'], (T0 + timedelta(minutes=1)).isoformat())
        self.assertEqual([r['type'] for r in box['outbox']], ['recording_started'])  # the post before recording: not recorded
        t1 = T0 + timedelta(hours=1)
        self.post([IDEA, VETOED], t1)
        live.refresh_ai_sleeve(api, journal, 100_000, t1 + timedelta(minutes=1))
        live.refresh_ai_sleeve(api, journal, 100_000, t1 + timedelta(minutes=6))  # the next reconcile adds nothing
        self.assertIn('AAPL', api.asked[-1])  # the vetoed idea rides the sleeve's own snapshot
        vetoes.flush(journal, self.dir / 'live')
        state = vetoes.read(self.dir / 'live')
        self.assertEqual(len(state['vetoes']), 1)
        v = next(iter(state['vetoes'].values()))
        self.assertEqual((v['symbol'], v['side'], v['reason_code'], v['decided_by'], v['decided_at']),
                         ('AAPL', 'short', 'analyst_veto', 'analyst', t1.isoformat(timespec='seconds')))
        self.assertEqual(v['reference'], {'price': 200.0, 'as_of': TimedBroker.trade_at, 'source': vetoes.REFERENCE_SOURCE})
        self.assertEqual((v['horizon_sessions'], v['basis'], v['stop_pct'], v['reason']),
                         (5, 'modelled, hypothetical', 4.0, 'earnings inside the horizon; the short squeezes'))
        self.assertEqual(v['cost_model'], {'class': 'stock', 'per_side_bps': 10.0, 'borrow_annual': 0.03})
        self.assertEqual(state['started'], box['since'])
        # evidence: the veto is served; one never recorded is missing, never rebuilt from the analyst's history
        state, src = ev.veto_state(self.dir / 'live')
        self.assertEqual(ev.veto(v['veto_id'], state=state, src=src)['score_status'], 'pending')
        before = vetoes.veto_id(T0.isoformat(timespec='seconds'), 'aapl-1')
        self.assertEqual(ev.veto(before, state=state, src=src)['status'], 'missing')

    def test_an_all_vetoed_post_is_priced_by_the_sleeve_snapshot_and_trades_small(self):
        # Owner 2026-10-25 (ADR 0029): a vetoed idea still trades at AI_VETO_SIZE, so it rides the sleeve's own snapshot.
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, TimedBroker(50.0)
        self.post([{**VETOED, 'side': 'long'}], T0 + timedelta(minutes=5))  # the test broker lists no shortable asset
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual(api.asked, [['AAPL', 'SPY']])
        self.assertEqual(journal['vetoes']['outbox'][0]['reference']['price'], 50.0)
        idea = journal['ai_ideas']['ideas']['aapl-1']
        cap = 100_000 * live.AI_ALLOCATION * live.AI_MAX_IDEA_SHARE * live.AI_VETO_SIZE
        self.assertEqual((idea['vetoed'], idea['shares']), (True, int(cap // 50.0)))
        self.assertEqual(journal['sleeves'][live.AI_SLEEVE]['shares'], {'AAPL': int(cap // 50.0)})

    def test_a_vetoed_repost_does_not_extend_an_approved_idea(self):
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, TimedBroker(50.0)
        self.post([IDEA], T0 + timedelta(minutes=5))
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        before = dict(journal['ai_ideas']['ideas'][IDEA['id']])
        self.post([{**IDEA, 'risk_check': VETOED['risk_check'], 'horizon_days': 20}], T0 + timedelta(hours=1))
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(hours=1, minutes=1))
        after = journal['ai_ideas']['ideas'][IDEA['id']]
        self.assertEqual((after['shares'], after['horizon_days'], after.get('horizon_from'), after.get('vetoed')),
                         (before['shares'], before['horizon_days'], before.get('horizon_from'), None))
        # The vetoed post is used up: once the idea closes, it does not book it again.
        book = journal['ai_ideas']
        book['closed'].append({**book['ideas'].pop(IDEA['id']), 'status': 'closed', 'pnl': -10.0})
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(hours=2))
        self.assertEqual(book['ideas'], {})

    def test_a_veto_beside_an_approved_idea_gets_a_quarter_of_its_weight(self):
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, TimedBroker(1.0)
        self.post([{**IDEA, 'conviction': 0.5}, {**VETOED, 'side': 'long', 'conviction': 0.5}], T0 + timedelta(minutes=5))
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        ideas = journal['ai_ideas']['ideas']
        budget = 100_000 * live.AI_ALLOCATION
        self.assertEqual(ideas[IDEA['id']]['shares'], int(budget * live.AI_MAX_IDEA_SHARE))  # capped at 40% of the sleeve
        self.assertEqual(ideas['aapl-1']['shares'], int(budget * live.AI_MAX_IDEA_SHARE * live.AI_VETO_SIZE))
        self.assertNotIn('vetoed', ideas[IDEA['id']])

    def test_rule_skips_are_vetoes_and_a_later_booking_is_not(self):
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, TimedBroker(1e7)  # one share is over budget
        self.post([IDEA], T0 + timedelta(minutes=5))
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual([r['reason_code'] for r in journal['vetoes']['outbox']], ['size_zero'])
        api.p = 200.0
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=11))  # booked from the same post
        self.assertEqual(len(journal['vetoes']['outbox']), 1)
        vetoes.flush(journal, self.dir / 'live')
        out = vetoes.score_due(self.dir / 'live', journal['ai_ideas'], lambda s: pd.DataFrame(), LATER)
        self.assertEqual(out['scored'], 1)
        self.assertEqual(next(iter(vetoes.read(self.dir / 'live')['scores'].values()))['status'], 'taken_later')
        killed = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}, 'ai_ideas': {'ideas': {}, 'closed': [], 'killed': T0.isoformat()}}
        live.refresh_ai_sleeve(TimedBroker(200.0), killed, 100_000, T0 + timedelta(minutes=12))
        self.assertEqual([r['reason_code'] for r in killed['vetoes']['outbox']], ['sleeve_killed'])

    def test_hypothetical_returns_never_reach_the_book_the_sleeve_or_pnl(self):
        """The same run with and without the veto hook: every target, fill, close, P&L and the kill rule's inputs are
        identical, and after scoring the book view carries no hypothetical figure."""
        self.post([IDEA, VETOED], T0)
        runs = {}
        for name in ('with', 'without'):
            journal, api = {'sleeves': {}, 'vetoes': {'since': (T0 - timedelta(hours=1)).isoformat()}}, TimedBroker(200.0)
            hook = patch.object(vetoes, 'note') if name == 'without' else patch.object(vetoes, 'SEEN_KEPT', vetoes.SEEN_KEPT)
            with hook:
                reports = [live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=1))]
                api.trade(journal, T0 + timedelta(minutes=1))
                reports.append(live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6)))
                api.p = 185.0  # through the long's 5% stop
                reports.append(live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=11)))
                api.trade(journal, T0 + timedelta(minutes=11))
                reports.append(live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=16)))
            runs[name] = (reports, journal)
        (rw, jw), (ro, jo) = runs['with'], runs['without']
        self.assertEqual(rw, ro)
        self.assertEqual({k: v for k, v in jw.items() if k != 'vetoes'}, {k: v for k, v in jo.items() if k != 'vetoes'})
        self.assertEqual(rw[-1]['trades'], 1)
        self.assertEqual(len(jw['vetoes']['outbox']), 1)
        vetoes.flush(jw, self.dir / 'live')
        bars = pd.DataFrame({'close': [150.0] * 6}, index=pd.bdate_range('2026-09-28', periods=6))  # the short would have won
        vetoes.score_due(self.dir / 'live', jw['ai_ideas'], lambda s: bars, LATER)
        score = next(iter(vetoes.read(self.dir / 'live')['scores'].values()))
        self.assertGreater(score['return_pct'], 0)
        book = copy.deepcopy(jw['ai_ideas'])
        self.assertEqual(live.ai_book_view(jw['ai_ideas']), live.ai_book_view(book))
        self.assertEqual(jw['ai_ideas'], jo['ai_ideas'])
        text = json.dumps({k: v for k, v in jw.items() if k != 'vetoes'})
        self.assertNotIn(score['veto_id'], text)
        self.assertNotIn('hypothetical', text)
        answer = ev.sleeve('ai-ideas', journal_doc=jw, journal_src=ev.source('ok'), specs={}, board={}, board_src=ev.source('ok'),
                           results_dir=self.dir, experiments_dir=self.dir, now=T0)
        realized = next(f['value'] for f in answer['facts'] if f['label'].startswith('Realized P&L'))
        self.assertEqual(realized, round(sum(c['pnl'] for c in jo['ai_ideas']['closed'] if c.get('status') == 'closed'), 2))

    def test_the_hooks_never_cost_the_sleeve_its_run_or_the_state_file(self):
        self.post([IDEA, VETOED], T0)
        a, b = {'sleeves': {}}, {'sleeves': {}}
        with patch.object(vetoes, 'note', side_effect=RuntimeError('boom')):
            broken = live.refresh_ai_sleeve(TimedBroker(200.0), a, 100_000, T0 + timedelta(minutes=1))
        ok = live.refresh_ai_sleeve(TimedBroker(200.0), b, 100_000, T0 + timedelta(minutes=1))
        self.assertEqual(broken, ok)
        self.assertEqual(a['sleeves'], b['sleeves'])
        journal = {'sleeves': {}, 'runs': [], 'vetoes': {'outbox': [{'schema': 1, 'type': 'recording_started', 'at': T0.isoformat()}]}}
        with patch.object(vetoes, 'flush', side_effect=OSError('disk')):
            live._save(journal)
        saved = json.loads((self.dir / 'live' / 'state.json').read_text())
        self.assertEqual(len(saved['vetoes']['outbox']), 1)  # kept for the next save
        live._save(saved)
        self.assertEqual(vetoes.read(self.dir / 'live')['started'], T0.isoformat())


class Scoring(unittest.TestCase):
    NOW = datetime(2026, 10, 9, tzinfo=timezone.utc)

    def test_horizon_close_net_of_the_same_costs_as_taken_ideas(self):
        r = rec(side='short', stop=10, price=100.0)
        s = vetoes.score(r, closes([99, 98, 97, 96, 95, 90, 80]), self.NOW)
        self.assertEqual((s['status'], s['exit']['reason'], s['exit']['sessions'], s['exit']['price'], s['exit']['date']),
                         ('scored', 'horizon', 5, 95.0, '2026-10-02'))
        idea = {'side': 'short', 'shares': 1, 'entry_price': 100.0, 'symbol': 'AAPL', 'entered_at': r['reference']['as_of']}
        taken = live.ai_idea_pnl(idea, 95.0, vetoes._close_time(pd.Timestamp('2026-10-02')).isoformat())
        self.assertEqual((s['gross_return_pct'], s['return_pct']), (taken['gross_return_pct'], taken['return_pct']))
        self.assertLess(s['return_pct'], s['gross_return_pct'])
        self.assertEqual((s['would_have_lost'], s['basis']), (False, 'modelled, hypothetical'))

    def test_the_stop_and_the_target_on_closes(self):
        stopped = vetoes.score(rec(stop=5, target=20), closes([98, 94.9, 120, 130, 140]), self.NOW)
        self.assertEqual((stopped['exit']['reason'], stopped['exit']['sessions'], stopped['exit']['price']), ('stop', 2, 94.9))
        self.assertTrue(stopped['would_have_lost'])
        hit = vetoes.score(rec(stop=5, target=3), closes([101, 103.5, 90]), self.NOW)
        self.assertEqual((hit['exit']['reason'], hit['exit']['sessions']), ('target', 2))
        # an intraday dip is not in the closes: close-to-close, the stop only sees closes
        self.assertEqual(vetoes.score(rec(stop=5), closes([96, 96, 96, 96, 96]), self.NOW)['exit']['reason'], 'horizon')

    def test_only_completed_closes_after_the_reference(self):
        r = rec(as_of='2026-09-28T21:00:00+00:00')  # after that day's close: its own bar is before the reference
        self.assertEqual(vetoes.score(r, closes([50, 100, 100, 100, 100, 101]), self.NOW)['exit']['date'], '2026-10-05')
        self.assertIsNone(vetoes.score(rec(), closes([100, 100, 100, 100]), self.NOW))  # four sessions: pending
        early = datetime(2026, 10, 2, 18, tzinfo=timezone.utc)  # the fifth bar is still forming
        self.assertIsNone(vetoes.score(rec(), closes([100, 100, 100, 100, 100]), early))

    def test_unscorable_without_a_reference_and_score_due_is_append_only(self):
        with tempfile.TemporaryDirectory() as d:
            no_ref = {**rec(), 'veto_id': 'vt-20260928-00000000aa',
                      'reference': {'price': None, 'as_of': None, 'source': vetoes.REFERENCE_SOURCE}}
            young = rec(as_of='2026-10-07T15:00:00+00:00', price=101.0)  # two closes by NOW: pending
            vetoes._append(Path(d) / vetoes.FILE, [rec(), no_ref, young])
            bars = pd.DataFrame({'close': [100.0] * 12}, index=pd.bdate_range('2026-09-28', periods=12))
            out = vetoes.score_due(Path(d), None, lambda s: bars, self.NOW)
            self.assertEqual((out['scored'], out['pending']), (2, 1))
            first = (Path(d) / vetoes.SCORES).read_bytes()
            self.assertEqual(vetoes.score_due(Path(d), None, lambda s: bars, self.NOW)['scored'], 0)
            statuses = {v: s['status'] for v, s in vetoes.read(Path(d))['scores'].items()}
            self.assertEqual(statuses, {rec()['veto_id']: 'scored', no_ref['veto_id']: 'unscorable'})
            later = vetoes.score_due(Path(d), None, lambda s: bars, datetime(2026, 10, 16, tzinfo=timezone.utc))
            self.assertEqual(later['scored'], 1)
            self.assertTrue((Path(d) / vetoes.SCORES).read_bytes().startswith(first))  # appended, never rewritten
            vetoes._append(Path(d) / 'x' / vetoes.FILE, [rec()])
            failing = vetoes.score_due(Path(d) / 'x', None, lambda s: 1 / 0, self.NOW)  # bars fail: pending, counted
            self.assertEqual((failing['scored'], failing['pending'], failing['bars_failed']), (0, 1, ['AAPL: ZeroDivisionError']))

    def test_hit_rate_with_n_and_interval(self):
        self.assertEqual(vetoes.wilson(0, 0), None)
        lo, hi = vetoes.wilson(15, 20)
        self.assertAlmostEqual(lo, 0.5313, places=3)
        self.assertAlmostEqual(hi, 0.8881, places=3)
        scores = [{'status': 'scored', 'return_pct': -1.0, 'would_have_lost': True}] * 3 + [
            {'status': 'scored', 'return_pct': 2.0, 'would_have_lost': False}, {'status': 'pending'}, {'status': 'taken_later'}]
        # Synthetic current-clock inputs, with explicit records; absence of provenance is no longer current.
        scores = [{**s, 'veto_id': f'synthetic-{i}', 'scorer_version': vetoes.NYSE_SCORER_VERSION}
                  for i, s in enumerate(scores)]
        records = {s['veto_id']: {**rec(), 'veto_id': s['veto_id']} for s in scores}
        st = vetoes.stats(scores, records)
        self.assertEqual((st['n'], st['lost'], st['hit_rate'], st['mean_return_pct']), (4, 3, 0.75, -0.25))
        self.assertEqual(st['hit_rate_ci95'], vetoes.wilson(3, 4))


def scored_state(returns, started='2026-09-01T00:00:00+00:00', dates=None):
    """Scored analyst vetoes at 11:00 New York, one every 6 NYSE sessions from 2026-03-02 unless ``dates`` (one per
    return) says otherwise: each opens its own non-overlapping 5-session window (a week apart would not be: a holiday
    in between makes it 4 sessions)."""
    state = {'started': started, 'vetoes': {}, 'scores': {}}
    dates = dates or spaced_sessions(len(returns))
    for n, x in enumerate(returns):
        r = rec(as_of=f'{dates[n]:%Y-%m-%d}T15:00:00+00:00', price=100.0 + n)
        state['vetoes'][r['veto_id']] = r
        state['scores'][r['veto_id']] = {'status': 'scored', 'veto_id': r['veto_id'], 'return_pct': x, 'would_have_lost': x < 0,
                                         'scored_at': '2026-09-27T00:00:00+00:00',
                                         'scorer_version': vetoes.NYSE_SCORER_VERSION}  # synthetic current-clock evidence
    return state


def spaced_sessions(n, every=6, first=date(2026, 3, 2)):
    return nyse_sessions(first, every * n)[::every]


def nyse_sessions(first, n):
    """``n`` consecutive NYSE sessions from ``first`` on the repo's holiday calendar."""
    out, d = [], first
    while len(out) < n:
        if vetoes._nyse_open(d):
            out.append(d)
        d += timedelta(days=1)
    return out


class Backfill(unittest.TestCase):
    """Posts the sleeve never read (the 20:30 UTC one is replaced at 07:30, before the open; Friday's last expires by
    Monday): their analyst vetoes are recorded by the service's veto job, priced from the first close after the post."""
    STARTED = {'schema': 1, 'type': 'recording_started', 'at': '2026-09-28T13:00:00+00:00'}
    BARS = pd.DataFrame({'close': [100.0 + i for i in range(12)]}, index=pd.bdate_range('2026-09-28', periods=12))

    def ideas(self, at, *vetoed, model=None):
        return {'kind': 'ideas', 'at': at, 'items': [], 'vetoed': list(vetoed), **({'model': model} if model else {})}

    def test_records_replaced_and_expired_posts_once_from_the_next_close(self):
        evening = self.ideas('2026-09-28T20:40:00+00:00', VETOED, model='claude-sonnet-5-5')
        morning = self.ideas('2026-09-29T07:40:00+00:00', {**VETOED, 'id': 'msft-1', 'symbol': 'MSFT'})
        now = datetime(2026, 9, 29, 21, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            vetoes._append(Path(d) / vetoes.FILE, [self.STARTED])
            out = vetoes.backfill(Path(d), [morning, evening], lambda s: self.BARS, now)
            self.assertEqual(out['recorded'], 1)  # the morning post is the newest and still readable: the sleeve's
            r = next(iter(vetoes.read(Path(d))['vetoes'].values()))
            self.assertEqual((r['symbol'], r['model'], r['decided_at'], r['reason_code']),
                             ('AAPL', 'claude-sonnet-5-5', evening['at'], 'analyst_veto'))
            # the reference is Sep 29's close (101), the first one after a post made after Sep 28's close
            self.assertEqual((r['reference']['price'], r['reference']['as_of']), (101.0, '2026-09-29T20:00:00+00:00'))
            self.assertEqual(r['veto_id'], vetoes.veto_id(evening['at'], 'aapl-1'))
            self.assertEqual(vetoes.backfill(Path(d), [morning, evening], lambda s: self.BARS, now)['recorded'], 0)
            later = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)  # the morning post is past its 36 hours
            self.assertEqual(vetoes.backfill(Path(d), [morning, evening], lambda s: self.BARS, later)['recorded'], 1)
            s = vetoes.score(r, list(zip(self.BARS.index, self.BARS['close'])), LATER)
            self.assertEqual(s['exit']['date'], '2026-10-06')  # five closes after the reference close, never before

    def test_skips_what_the_sleeve_recorded_posts_before_recording_and_unclosed_sessions(self):
        old = self.ideas('2026-09-28T12:40:00+00:00', VETOED)  # before recording started
        read = self.ideas('2026-09-29T14:40:00+00:00', VETOED)
        fresh = self.ideas('2026-10-01T20:40:00+00:00', VETOED)
        newest = self.ideas('2026-10-02T07:40:00+00:00')
        now = datetime(2026, 10, 2, 8, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            vetoes._append(Path(d) / vetoes.FILE, [self.STARTED, {**rec(as_of=read['at']), 'veto_id': vetoes.veto_id(read['at'], 'aapl-1')}])
            out = vetoes.backfill(Path(d), [old, read, fresh, newest], lambda s: self.BARS, now)
            self.assertEqual((out['recorded'], out['waiting']), (0, 1))  # Oct 2's close has not completed yet
            self.assertEqual(vetoes.backfill(Path(d) / 'none', [fresh, newest], lambda s: self.BARS, now)['recorded'], 0)

    def test_by_model_splits_the_analyst_record(self):
        with tempfile.TemporaryDirectory() as d:
            a = {**rec(), 'model': 'claude-sonnet-5-5'}
            b = {**rec(side='short'), 'model': None}
            vetoes._append(Path(d) / vetoes.FILE, [self.STARTED, a, b])
            bars = pd.DataFrame({'close': [100.0] * 12}, index=pd.bdate_range('2026-09-28', periods=12))
            vetoes.score_due(Path(d), None, lambda s: bars, LATER)
            split = vetoes.summary(vetoes.read(Path(d)), LATER)['analyst']['by_model']
        self.assertEqual(sorted(split), ['claude-sonnet-5-5', 'unrecorded'])
        self.assertEqual((split['claude-sonnet-5-5']['recorded'], split['claude-sonnet-5-5']['n']), (1, 1))


class Retros(unittest.TestCase):
    NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)

    def build(self, returns):
        period, start, end = retros.period_of(self.NOW - timedelta(days=7))
        return retros.build(scored_state(returns), None, period, start, end, self.NOW)

    def test_too_few_samples_is_insufficient_never_inferred(self):
        r = self.build([-3.0] * (retros.MIN_N - 1))  # every one would have lost, but the sample is too small
        self.assertEqual((r['verdict'], r['expected_improvement'], r['sample']['n']), ('insufficient', None, retros.MIN_N - 1))
        self.assertEqual((r['period'], r['retro_id']), ('2026-W39', 'rt-analyst_veto-2026-W39'))

    def test_keep_revert_and_an_interval_through_zero(self):
        keep = self.build([-2.0, -3.0] * 10)
        self.assertEqual((keep['verdict'], keep['inference'], keep['statistics']['inference']),
                         ('keep', 'date_clustered_hac', 'descriptive_iid'))
        self.assertEqual((keep['sample']['n_dates'], keep['sample']['non_overlapping_windows'], keep['min_windows']), (20, 20, 8))
        self.assertEqual(keep['expected_improvement']['saved_per_vetoed_idea_pct'], 2.5)
        self.assertEqual(keep['expected_improvement']['inference'], 'descriptive_iid')
        self.assertLess(keep['expected_improvement']['ci95_clustered'][0], keep['expected_improvement']['ci95'][0])
        self.assertEqual(self.build([2.0, 3.0] * 10)['verdict'], 'revert')
        self.assertEqual(self.build([-5.0, 5.0] * 10)['verdict'], 'insufficient')
        state = scored_state([-2.0, -3.0] * 10)
        bad = next(iter(state['scores'].values()))
        bad['scored_at'], later = 'not a time', next(iter(list(state['scores'].values())[1:]))
        later['scored_at'] = (self.NOW + timedelta(days=1)).isoformat()  # scored after the retro: not known to it
        period, start, end = retros.period_of(self.NOW - timedelta(days=7))
        self.assertEqual(retros.build(state, None, period, start, end, self.NOW)['sample']['n'], 18)
        self.assertEqual({e['kind'] for e in keep['evidence']}, {'veto'})
        self.assertEqual((keep['evidence_total'], keep['sample']['window']['end']), (20, '2026-09-28T00:00:00+00:00'))
        for key in ('retro_id', 'period', 'observation', 'sample', 'proposal', 'expected_improvement', 'verdict', 'evidence',
                    'created_at', 'code_commit'):
            self.assertIn(key, keep)
        self.assertIn('lab/experiments', keep['gate'])

    def test_written_once_per_week_append_only_and_not_before_recording(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(retros.write_due(Path(d), None, self.NOW))  # nothing recorded yet
            vetoes._append(Path(d) / vetoes.FILE, [{'schema': 1, 'type': 'recording_started', 'at': '2026-09-27T09:00:00+00:00'}])
            first = retros.write_due(Path(d), None, self.NOW)
            self.assertEqual((first['verdict'], first['sample']['n']), ('insufficient', 0))
            data = (Path(d) / retros.FILE).read_bytes()
            self.assertIsNone(retros.write_due(Path(d), None, self.NOW + timedelta(hours=5)))
            self.assertEqual((Path(d) / retros.FILE).read_bytes(), data)
            nxt = retros.write_due(Path(d), None, self.NOW + timedelta(days=7))
            self.assertEqual(nxt['period'], '2026-W40')
            self.assertTrue((Path(d) / retros.FILE).read_bytes().startswith(data))
            rows, src = ev.retro_state(Path(d))
            latest = ev.retro('latest', retros=rows, src=src)
            self.assertEqual((latest['status'], latest['retro']['verdict'], latest['retro']['period']), ('ok', 'insufficient', '2026-W40'))
            gap = next(f for f in latest['facts'] if f['label'].startswith('Expected improvement'))
            self.assertEqual((gap['value'], gap['meta']['status'], gap['meta']['hypothetical']), (None, 'missing', True))
            self.assertEqual(ev.retro('rt-analyst_veto-2026-W39', retros=rows, src=src)['retro']['period'], '2026-W39')
            self.assertEqual(ev.retro('rt-analyst_veto-2025-W01', retros=rows, src=src)['status'], 'missing')


class ClusteredInference(unittest.TestCase):
    """#249: ideas on one date and overlapping 5-session horizons are not independent draws."""

    def test_correlated_same_date_ideas_widen_the_interval_versus_iid(self):
        days = spaced_sessions(10)
        per_date = [-3.0, 1.0, -2.0, 2.5, -1.0, 0.5, -4.0, 1.5, -2.5, 0.0]
        state = scored_state([x for x in per_date for _ in range(4)], dates=[d for d in days for _ in range(4)])
        st = vetoes.stats(list(state['scores'].values()), state['vetoes'])
        cl = st['clustered']
        self.assertEqual((st['n'], st['inference'], cl['inference'], cl['status']), (40, 'descriptive_iid', 'date_clustered_hac', 'ok'))
        self.assertEqual((cl['n_ideas'], cl['n_dates'], cl['non_overlapping_windows'], cl['n_independent_windows']), (40, 10, 10, 10))
        self.assertEqual((cl['calendar'], cl['status']), ('nyse', 'ok'))
        self.assertEqual(cl['mean_return_pct'], st['mean_return_pct'])  # equal ideas per date: the same centre
        iid, wide = st['mean_return_ci95'], cl['mean_return_ci95']
        self.assertGreater(wide[1] - wide[0], 1.9 * (iid[1] - iid[0]))  # four copies of each date's draw: about 2x, and a t
        self.assertGreater(cl['hit_rate_ci95'][1] - cl['hit_rate_ci95'][0], st['hit_rate_ci95'][1] - st['hit_rate_ci95'][0])

    def test_one_idea_per_non_overlapping_date_matches_the_iid_standard_error(self):
        xs = [-3.0, 1.0, -2.0, 2.5, -1.0, 0.5, -4.0, 1.5, -2.5, 0.0]
        state = scored_state(xs)
        st = vetoes.stats(list(state['scores'].values()), state['vetoes'])
        m = sum(xs) / len(xs)
        sd = (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5
        self.assertAlmostEqual(st['clustered']['mean_return_se'], sd / len(xs) ** 0.5, places=4)
        self.assertEqual(st['clustered']['t_crit'], 2.262)  # 10 windows: 9 degrees of freedom

    def test_overlapping_horizons_widen_the_interval_and_windows_are_counted_by_sessions(self):
        # a persistent move: five consecutive sessions share most of their closes, then five more
        xs = [-3.0] * 5 + [1.0] * 5 + [-2.0] * 5 + [2.0] * 5
        spaced = scored_state(xs)  # the same values 6 sessions apart: no overlap
        daily = scored_state(xs, dates=nyse_sessions(date(2026, 6, 1), 20))  # crosses Juneteenth (Fri 6/19)
        s1 = vetoes.stats(list(spaced['scores'].values()), spaced['vetoes'])['clustered']
        s2 = vetoes.stats(list(daily['scores'].values()), daily['vetoes'])['clustered']
        self.assertEqual((s1['n_dates'], s1['non_overlapping_windows'], s2['n_dates'], s2['non_overlapping_windows']), (20, 20, 20, 4))
        self.assertGreater(s2['mean_return_se'], 1.5 * s1['mean_return_se'])
        idx = lambda *a: vetoes.session_index('nyse', date(2026, *a))
        # Mon 9/28 opens a window; Tue 9/29 and Fri 10/2 overlap it; Mon 10/5 is 5 sessions on; Fri 10/9 is 4 after it
        self.assertEqual(vetoes.non_overlapping_windows([idx(9, 28), idx(9, 29), idx(10, 2)]), 1)
        self.assertEqual(vetoes.non_overlapping_windows([idx(9, 28), idx(9, 29), idx(10, 2), idx(10, 5)]), 2)
        self.assertEqual(vetoes.non_overlapping_windows([idx(9, 28), idx(10, 5), idx(10, 9)]), 2)
        self.assertEqual(vetoes.non_overlapping_windows([]), 0)
        self.assertIsNone(idx(9, 7))  # Labor Day is not a session

    def test_holiday_boundary_mlk_day_is_not_a_session(self):
        """Astra on #252: Fri 2026-01-16 to Fri 2026-01-23 is 4 NYSE sessions (MLK Day, Mon 1/19, is closed), not 5:
        the two windows overlap, count once and carry HAC weight."""
        self.assertEqual(vetoes.session_index('nyse', date(2026, 1, 23)) - vetoes.session_index('nyse', date(2026, 1, 16)), 4)
        mlk = scored_state([-3.0, 1.0], dates=[date(2026, 1, 16), date(2026, 1, 23)])
        cl = vetoes.stats(list(mlk['scores'].values()), mlk['vetoes'])['clustered']
        self.assertEqual((cl['n_dates'], cl['non_overlapping_windows'], cl['status']), (2, 1, 'insufficient'))
        self.assertIn('1 non-overlapping 5-session windows', cl['reason'])
        # the same weekday gap without a holiday (2/27 to 3/6) is 5 sessions: two windows, no shared close
        plain = scored_state([-3.0, 1.0], dates=[date(2026, 2, 27), date(2026, 3, 6)])
        self.assertEqual(vetoes.stats(list(plain['scores'].values()), plain['vetoes'])['clustered']['non_overlapping_windows'], 2)
        # and the HAC weight across the holiday is 1 - 4/5, not 0: a covariance the weekday count dropped
        a, b = vetoes.session_index('nyse', date(2026, 1, 16)), vetoes.session_index('nyse', date(2026, 1, 23))
        m, se = vetoes.hac_mean([(a, -1.0), (b, 1.0)])
        self.assertAlmostEqual(se, 0.8 ** 0.5, places=6)  # (1 + 1 - 2 * 0.2) / 4 * 2; the weekday count's weight 0 gave 1.0

    def test_after_the_close_takes_effect_on_the_next_session(self):
        eff = lambda at, sym='AAPL': vetoes.effective_session({**rec(as_of=at), 'symbol': sym})
        self.assertEqual(eff('2026-09-28T19:59:00+00:00'), ('nyse', date(2026, 9, 28)))  # Mon 15:59 New York
        self.assertEqual(eff('2026-09-28T20:00:00+00:00'), ('nyse', date(2026, 9, 29)))  # Mon 16:00: the close has passed
        self.assertEqual(eff('2026-09-29T01:00:00+00:00'), ('nyse', date(2026, 9, 29)))  # Mon 21:00 New York
        self.assertEqual(eff('2026-01-16T21:30:00+00:00'), ('nyse', date(2026, 1, 20)))  # Fri after close: MLK Monday skipped
        self.assertEqual(eff('2026-10-10T15:00:00+00:00'), ('nyse', date(2026, 10, 12)))  # Saturday: Monday
        self.assertEqual(eff('2026-10-10T23:00:00+00:00', 'BTC/USD'), ('utc', date(2026, 10, 10)))  # crypto: its UTC day
        # the reference time rules (score's start), not the post time
        late = {**rec(as_of='2026-09-28T20:05:00+00:00'), 'decided_at': '2026-09-28T15:00:00+00:00'}
        self.assertEqual(vetoes.effective_session(late), ('nyse', date(2026, 9, 29)))
        # one idea before the close and one after, on the same calendar day, are two sessions
        two = scored_state([-1.0, 1.0], dates=[date(2026, 9, 28)] * 2)
        after = list(two['vetoes'].values())[1]
        after['reference'] = {**after['reference'], 'as_of': '2026-09-28T20:30:00+00:00'}
        self.assertEqual(vetoes.stats(list(two['scores'].values()), two['vetoes'])['clustered']['n_dates'], 2)

    def test_uncovered_years_and_mixed_calendars_are_unavailable(self):
        self.assertEqual(vetoes.nyse_years(), (2025, 2026, 2027))  # lab.calendars.nyse through covered_through()
        self.assertIsNone(vetoes.session_index('nyse', date(2028, 3, 1)))
        # The next covered close cannot be established after the last covered year's final close.
        self.assertIsNone(vetoes.effective_session(rec(as_of='2027-12-31T22:00:00+00:00')))
        later = scored_state([-3.0] * 25, dates=[date(2028, 1, 5) + timedelta(weeks=n) for n in range(25)])
        cl = vetoes.stats(list(later['scores'].values()), later['vetoes'])['clustered']
        self.assertEqual((cl['status'], cl['non_overlapping_windows'], cl['n_independent_windows'], cl['mean_return_ci95']),
                         ('unavailable', None, None, None))
        self.assertIn('outside the NYSE holiday calendar', cl['reason'])
        self.assertIn('(2025-2027)', cl['reason'])
        now = datetime(2028, 9, 1, tzinfo=timezone.utc)
        period, start, end = retros.period_of(now - timedelta(days=7))
        r = retros.build(later, None, period, start, end, now)
        self.assertEqual((r['verdict'], r['sample']['non_overlapping_windows'], r['expected_improvement']), ('insufficient', None, None))
        self.assertIn('unavailable', r['observation'])
        mixed = scored_state([-1.0, 1.0, -2.0])
        btc = list(mixed['vetoes'].values())[0]
        btc['symbol'] = 'BTC/USD'
        mixed['scores'][btc['veto_id']]['scorer_version'] = vetoes.SCORER_VERSION  # a corrected crypto score
        st = vetoes.stats(list(mixed['scores'].values()), mixed['vetoes'])
        cl = st['clustered']
        self.assertEqual((cl['status'], cl['calendar'], cl['non_overlapping_windows']), ('unavailable', 'mixed', None))
        self.assertEqual(cl['reason'], vetoes.MIXED_CALENDARS)
        self.assertEqual(sorted(st['clustered_by_calendar']), ['nyse', 'utc'])  # each calendar's own inference
        self.assertEqual((st['clustered_by_calendar']['utc']['n_ideas'], st['clustered_by_calendar']['nyse']['n_ideas']), (1, 2))

    def test_too_few_non_overlapping_windows_is_insufficient_whatever_the_ideas_show(self):
        now = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
        period, start, end = retros.period_of(now - timedelta(days=7))
        # 30 ideas, every one would have lost, on 30 consecutive sessions: 6 non-overlapping windows
        state = scored_state([-3.0, -2.0] * 15, dates=nyse_sessions(date(2026, 7, 6), 30))
        r = retros.build(state, None, period, start, end, now)
        self.assertEqual((r['sample']['n'], r['sample']['n_dates'], r['sample']['non_overlapping_windows'],
                          r['sample']['n_independent_windows']), (30, 30, 6, 6))
        self.assertEqual((r['verdict'], r['expected_improvement']), ('insufficient', None))
        self.assertIn('6 non-overlapping 5-session windows', r['observation'])
        self.assertLess(r['statistics']['mean_return_ci95'][1], 0)  # the iid interval alone would have said keep
        # the same 30 ideas all on one date: one draw of the market, no interval at all
        one = scored_state([-3.0, -2.0] * 15, dates=[date(2026, 9, 1)] * 30)
        st = vetoes.stats(list(one['scores'].values()), one['vetoes'])['clustered']
        self.assertEqual((st['n_ideas'], st['n_dates'], st['non_overlapping_windows'], st['status'], st['mean_return_ci95']),
                         (30, 1, 1, 'insufficient', None))
        self.assertEqual(retros.build(one, None, period, start, end, now)['verdict'], 'insufficient')
        # eight windows and the interval below zero: keep
        eight = scored_state([-3.0, -2.0] * 12, dates=[spaced_sessions(8)[n // 3] for n in range(24)])
        r8 = retros.build(eight, None, period, start, end, now)
        self.assertEqual((r8['sample']['non_overlapping_windows'], r8['verdict']), (8, 'keep'))

    def test_existing_records_are_read_as_written(self):
        with tempfile.TemporaryDirectory() as d:
            old = {'schema': 1, 'retro_id': 'rt-analyst_veto-2026-W39', 'subject': 'analyst_veto', 'period': '2026-W39',
                   'verdict': 'insufficient', 'sample': {'n': 0, 'window': {}}, 'min_n': 20, 'created_at': '2026-09-28T00:00:00+00:00'}
            vetoes._append(Path(d) / retros.FILE, [old])
            data = (Path(d) / retros.FILE).read_bytes()
            rows, src = ev.retro_state(Path(d))
            body = ev.retro('latest', retros=rows, src=src)
            basis = next(f for f in body['facts'] if f['label'] == 'Verdict interval')
            self.assertEqual(basis['value'], 'descriptive_iid')  # written before #249: the per-idea interval
            self.assertNotIn('inference', body['retro'])
            self.assertEqual((Path(d) / retros.FILE).read_bytes(), data)


def btc(as_of, price=100.0, **kw):
    return {**rec(as_of=as_of, price=price, **kw), 'symbol': 'BTC/USD'}


def utc_days(values, first):
    """Crypto daily bars as ``lab.data.loaders`` indexes them: one per UTC calendar day, weekends included."""
    return list(zip(pd.date_range(first, periods=len(values), freq='D'), values))


def crypto_state(returns, version=vetoes.SCORER_VERSION, every=6, first=date(2026, 3, 2)):
    """Scored BTC analyst vetoes at 15:00 UTC, one every ``every`` UTC days; ``version`` None writes legacy scores."""
    state = {'started': '2026-02-01T00:00:00+00:00', 'vetoes': {}, 'scores': {}}
    for n, x in enumerate(returns):
        r = btc(f'{first + timedelta(days=every * n):%Y-%m-%d}T15:00:00+00:00', price=100.0 + n)
        state['vetoes'][r['veto_id']] = r
        state['scores'][r['veto_id']] = {'status': 'scored', 'veto_id': r['veto_id'], 'return_pct': x, 'would_have_lost': x < 0,
                                         'scored_at': '2026-09-27T00:00:00+00:00',
                                         **({'scorer_version': version} if version else {})}
    return state


class CryptoBarClock(unittest.TestCase):
    """#270: a crypto daily bar is stamped at 00:00 UTC of its date (its open) and completes at the next 00:00 UTC.
    The scorer and effective-session grouping use that boundary; equities use the covered NYSE calendar."""

    def test_the_providers_stamp_the_bar_open_at_utc_midnight_and_lab_data_keeps_that_date(self):
        from lab.data import loaders as data
        # Alpaca v1beta3 crypto 1Day (checked live on 2026-01-16 and 2026-07-16: t is 00:00:00Z in winter and summer)
        body = {'bars': {'BTC/USD': [{'t': '2026-01-16T00:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 95510.0, 'v': 1},
                                     {'t': '2026-07-16T00:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 63783.0, 'v': 1}]},
                'next_page_token': None}
        with patch.object(data, '_get_json', return_value=body):
            df = data._alpaca_crypto('BTC/USD')
        self.assertEqual([str(d.date()) for d in df.index], ['2026-01-16', '2026-07-16'])
        # Binance 1d klines: open time 00:00:00Z, close time 23:59:59.999Z of the same UTC date
        kline = [1768521600000, '1', '1', '1', '95510.0', '1', 1768607999999]
        self.assertEqual(datetime.fromtimestamp(kline[0] / 1000, timezone.utc), datetime(2026, 1, 16, tzinfo=timezone.utc))
        with patch.object(data, '_get_json', return_value=[kline]):
            df = data._binance('BTCUSDT')
        self.assertEqual(str(df.index[0].date()), '2026-01-16')
        self.assertEqual(vetoes.bar_close_time('utc', df.index[0]),
                         datetime.fromtimestamp((kline[6] + 1) / 1000, timezone.utc))  # completes at the kline's close time
        self.assertEqual(vetoes.bar_close_time('utc', date(2026, 1, 16)), datetime(2026, 1, 17, tzinfo=timezone.utc))
        self.assertEqual(vetoes.CRYPTO_BAR_CLOCK['completes_at'], 'the next 00:00:00Z')

    def test_jan16_2200_utc_and_jan17_0100_utc_take_their_own_utc_bars(self):
        """Astra on #257: both references once shared their first scored close (Jan 17 at 16:00 New York). Now each
        is marked from the bar forming at its reference, and that bar's date is its effective session."""
        a, b = btc('2026-01-16T22:00:00+00:00', stop=0.5), btc('2026-01-17T01:00:00+00:00', stop=0.5)
        path = utc_days([100.0, 100.0, 90.0, 90.0, 90.0, 90.0, 90.0, 90.0], date(2026, 1, 15))  # falls on the Jan 17 bar
        now = datetime(2026, 2, 1, tzinfo=timezone.utc)
        sa, sb = vetoes.score(a, path, now), vetoes.score(b, path, now)
        self.assertEqual((sa['exit']['date'], sa['exit']['sessions'], sa['exit']['closed_at']),
                         ('2026-01-17', 2, '2026-01-18T00:00:00+00:00'))  # Jan 16 bar (100), then the Jan 17 bar
        self.assertEqual((sb['exit']['date'], sb['exit']['sessions']), ('2026-01-17', 1))  # its first bar is Jan 17's
        self.assertEqual(vetoes.effective_session(a), ('utc', date(2026, 1, 16)))
        self.assertEqual(vetoes.effective_session(b), ('utc', date(2026, 1, 17)))
        for r in (a, b):  # the effective session is the date of the first bar the scorer marks
            first = vetoes.score({**r, 'stop_pct': None, 'horizon_sessions': 1}, path, now)['exit']['date']
            self.assertEqual(first, str(vetoes.effective_session(r)[1]))
        self.assertEqual((sa['scorer_version'], sa['bar_clock']), (vetoes.SCORER_VERSION, vetoes.CRYPTO_BAR_CLOCK))

    def test_utc_midnight_exactly(self):
        r = btc('2026-01-17T00:00:00+00:00', target=5.0)  # the Jan 16 bar completes at this very instant
        path = utc_days([200.0, 100.0, 100.0, 100.0, 100.0, 100.0, 100.0], date(2026, 1, 16))
        self.assertEqual(vetoes.effective_session(r), ('utc', date(2026, 1, 17)))
        s = vetoes.score({**r, 'horizon_sessions': 1}, path, datetime(2026, 2, 1, tzinfo=timezone.utc))
        self.assertEqual((s['exit']['date'], s['exit']['reason']), ('2026-01-17', 'horizon'))  # not the Jan 16 bar at 200
        one = {**r, 'horizon_sessions': 1}
        self.assertIsNone(vetoes.score(one, path, datetime(2026, 1, 17, 23, 59, 59, tzinfo=timezone.utc)))  # still forming
        done = vetoes.score(one, path, datetime(2026, 1, 18, tzinfo=timezone.utc))  # completed at exactly 00:00Z
        self.assertEqual((done['exit']['date'], done['exit']['closed_at']), ('2026-01-17', '2026-01-18T00:00:00+00:00'))

    def test_a_forming_or_future_bar_never_scores(self):
        r = btc('2026-01-16T10:00:00+00:00', target=5.0)
        path = utc_days([110.0, 110.0, 110.0], date(2026, 1, 16))  # the target is hit on the Jan 16 bar
        # 22:00 UTC is after 16:00 New York (21:00 UTC in January): the old scorer took the forming bar's last price
        self.assertIsNone(vetoes.score(r, path, datetime(2026, 1, 16, 22, tzinfo=timezone.utc)))
        self.assertIsNone(vetoes.score(r, path, datetime(2026, 1, 16, 23, 59, 59, tzinfo=timezone.utc)))
        s = vetoes.score(r, path, datetime(2026, 1, 17, tzinfo=timezone.utc))
        self.assertEqual((s['exit']['reason'], s['exit']['date'], s['exit']['sessions']), ('target', '2026-01-16', 1))
        # bars dated after the scoring time (a feed ahead of the clock) are never read either
        late = btc('2026-01-16T10:00:00+00:00', stop=5.0)
        self.assertIsNone(vetoes.score(late, utc_days([100.0, 50.0, 50.0, 50.0, 50.0], date(2026, 1, 17)),
                                       datetime(2026, 1, 17, 12, tzinfo=timezone.utc)))

    def test_a_us_daylight_saving_change_moves_the_equity_close_not_the_crypto_bar(self):
        # DST starts Sun 2026-03-08: 16:00 New York is 21:00 UTC on Fri 3/6 and 20:00 UTC on Mon 3/9
        self.assertEqual(vetoes.bar_close_time('nyse', date(2026, 3, 6)), datetime(2026, 3, 6, 21, tzinfo=timezone.utc))
        self.assertEqual(vetoes.bar_close_time('nyse', date(2026, 3, 9)), datetime(2026, 3, 9, 20, tzinfo=timezone.utc))
        for d in (date(2026, 3, 6), date(2026, 3, 7), date(2026, 3, 8), date(2026, 3, 9), date(2026, 11, 1)):
            self.assertEqual(vetoes.bar_close_time('utc', d), datetime.combine(d + timedelta(days=1), datetime.min.time(), timezone.utc))
        # 20:30 UTC: before the equity close on 3/6, after it on 3/9; crypto takes its own UTC day both times
        eq = lambda at: vetoes.effective_session(rec(as_of=at))
        self.assertEqual((eq('2026-03-06T20:30:00+00:00'), eq('2026-03-09T20:30:00+00:00')),
                         (('nyse', date(2026, 3, 6)), ('nyse', date(2026, 3, 10))))
        self.assertEqual((vetoes.effective_session(btc('2026-03-06T20:30:00+00:00')),
                          vetoes.effective_session(btc('2026-03-09T20:30:00+00:00'))),
                         (('utc', date(2026, 3, 6)), ('utc', date(2026, 3, 9))))
        path = utc_days([100.0, 101.0, 102.0, 103.0, 104.0], date(2026, 3, 7))  # the bars across the change
        s = vetoes.score({**btc('2026-03-07T23:30:00+00:00'), 'horizon_sessions': 3}, path, datetime(2026, 4, 1, tzinfo=timezone.utc))
        self.assertEqual((s['exit']['date'], s['exit']['closed_at']), ('2026-03-09', '2026-03-10T00:00:00+00:00'))
        # and the ends of those days, whichever the season (no 16:00 New York mark)
        self.assertIsNone(vetoes.score({**btc('2026-03-09T20:30:00+00:00'), 'horizon_sessions': 1}, path,
                                       datetime(2026, 3, 9, 23, tzinfo=timezone.utc)))

    def test_equity_scores_add_distinct_calendar_provenance(self):
        s = vetoes.score(rec(side='short', stop=10, price=100.0), closes([99, 98, 97, 96, 95]), datetime(2026, 10, 9, tzinfo=timezone.utc))
        self.assertEqual(set(s), {'schema', 'type', 'veto_id', 'scored_at', 'code_commit', 'basis', 'status', 'exit',
                                  'gross_return_pct', 'costs_pct', 'return_pct', 'would_have_lost', 'path_source',
                                  'scorer_version', 'bar_clock'})
        self.assertEqual(set(s['exit']), {'reason', 'date', 'price', 'sessions', 'closed_at'})
        self.assertEqual(s['scorer_version'], vetoes.NYSE_SCORER_VERSION)
        for d in (date(2026, 1, 16), date(2026, 7, 16)):
            self.assertEqual(vetoes.bar_close_time('nyse', d), vetoes._close_time(d))
        self.assertTrue(vetoes.is_legacy(rec(), {'status': 'scored'}))  # incomplete old provenance is excluded

    def test_score_due_versions_crypto_scores_and_keeps_legacy_ones_as_written(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = btc('2026-01-05T15:00:00+00:00'), btc('2026-01-12T15:00:00+00:00', price=101.0)
            vetoes._append(Path(d) / vetoes.FILE, [old, new])
            legacy = {'schema': 1, 'type': 'score', 'veto_id': old['veto_id'], 'status': 'scored', 'scored_at': '2026-01-12T00:00:00+00:00',
                      'return_pct': -1.0, 'would_have_lost': True, 'exit': {'reason': 'horizon', 'date': '2026-01-09', 'price': 99.0, 'sessions': 5}}
            vetoes._append(Path(d) / vetoes.SCORES, [legacy])
            before = (Path(d) / vetoes.SCORES).read_bytes()
            bars = pd.DataFrame({'close': [101.0] * 40}, index=pd.date_range('2026-01-01', periods=40, freq='D'))
            out = vetoes.score_due(Path(d), None, lambda s: bars, datetime(2026, 1, 20, tzinfo=timezone.utc))
            self.assertEqual(out['scored'], 1)  # only the unscored one: the legacy score is never rewritten or rescored
            self.assertTrue((Path(d) / vetoes.SCORES).read_bytes().startswith(before))
            state = vetoes.read(Path(d))
            self.assertEqual(state['scores'][old['veto_id']], legacy)
            fresh = state['scores'][new['veto_id']]
            self.assertEqual((fresh['scorer_version'], fresh['exit']['date'], fresh['exit']['closed_at']),
                             (vetoes.SCORER_VERSION, '2026-01-16', '2026-01-17T00:00:00+00:00'))
            sm = vetoes.summary(state, datetime(2026, 1, 20, tzinfo=timezone.utc))
            self.assertEqual((sm['scored'], sm['legacy_scored'], sm['scorer_version']), (2, 1, 'veto-score-2'))
            self.assertEqual((sm['analyst']['n'], sm['analyst']['legacy']['n'], sm['analyst']['clustered']['legacy_excluded']), (1, 1, 1))
            src = ev.source('ok', None)
            one = ev.veto(old['veto_id'], state=state, src=src)
            label = {f['label']: f['value'] for f in one['facts']}
            self.assertTrue(one['score_legacy'])
            self.assertIn('legacy', label['Scorer version'])
            cur = ev.veto(new['veto_id'], state=state, src=src)
            self.assertEqual((cur['score_legacy'], cur['scorer_version']), (False, 'veto-score-2'))

    def test_crypto_inference_only_over_versioned_scores(self):
        xs = [-3.0, -2.0] * 15  # 30 losing BTC vetoes 6 UTC days apart
        cur = crypto_state(xs)
        st = vetoes.stats(list(cur['scores'].values()), cur['vetoes'])
        cl = st['clustered']
        self.assertEqual((cl['status'], cl['calendar'], cl['crypto_scorer_version'], cl['n_dates'], cl['non_overlapping_windows']),
                         ('ok', 'utc', 'veto-score-2', 30, 30))
        self.assertLess(cl['mean_return_ci95'][1], 0)
        self.assertEqual(vetoes.session_index('utc', date(2026, 3, 8)) - vetoes.session_index('utc', date(2026, 3, 2)), 6)
        # the same sample scored by the old scorer: legacy, in no aggregate, unavailable with the reason
        legacy = crypto_state(xs, version=None)
        st = vetoes.stats(list(legacy['scores'].values()), legacy['vetoes'])
        cl = st['clustered']
        self.assertEqual((st['n'], st['mean_return_ci95'], st['legacy']['n'], st['legacy']['included']), (0, None, 30, False))
        self.assertEqual((cl['status'], cl['reason'], cl['n_dates'], cl['non_overlapping_windows'], cl['mean_return_ci95'],
                          cl['legacy_excluded']), ('unavailable', vetoes.CRYPTO_LEGACY, None, None, None, 30))
        now = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
        period, start, end = retros.period_of(now - timedelta(days=7))
        r = retros.build(legacy, None, period, start, end, now)
        self.assertEqual((r['verdict'], r['sample']['n'], r['sample']['legacy_excluded'], r['evidence']), ('insufficient', 0, 30, []))
        self.assertIn('30 legacy scores excluded', r['observation'])
        self.assertEqual(retros.build(crypto_state(xs), None, period, start, end, now)['verdict'], 'keep')
        # legacy and corrected together: never pooled; the inference reads the corrected ones only
        both = crypto_state(xs)
        old = crypto_state([5.0] * 10, version=None, first=date(2026, 1, 1), every=3)
        both['vetoes'].update(old['vetoes'])
        both['scores'].update(old['scores'])
        st = vetoes.stats(list(both['scores'].values()), both['vetoes'])
        self.assertEqual((st['n'], st['legacy']['n'], st['legacy']['mean_return_pct'], st['clustered']['n_ideas'],
                          st['clustered']['legacy_excluded'], st['clustered']['status']), (30, 10, 5.0, 30, 10, 'ok'))
        self.assertEqual(st['mean_return_pct'], -2.5)


class RuleSkipWindow(unittest.TestCase):
    """#260 (b): a rule skip is scored only after its post's 36-hour read window closes; until then it is pending."""
    POST = datetime(2026, 9, 28, 14, tzinfo=timezone.utc)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.skip = {**rec(as_of=self.POST.isoformat(), code='size_zero', target=10.0), 'decided_by': 'rules',
                     'decided_at': (self.POST + timedelta(minutes=1)).isoformat()}
        self.veto = rec(as_of=self.POST.isoformat(), price=99.0, target=10.0)  # the analyst's own veto: no read window
        vetoes._append(self.dir / vetoes.FILE, [{'schema': 1, 'type': 'recording_started', 'at': '2026-09-27T00:00:00+00:00'},
                                                self.skip, self.veto])
        self.bars = pd.DataFrame({'close': [120.0] * 15}, index=pd.bdate_range('2026-09-28', periods=15))

    def run_at(self, now, book=None):
        return vetoes.score_due(self.dir, book, lambda s: self.bars, now)

    def test_pending_inside_the_window_scored_after_it(self):
        self.assertEqual(vetoes.RULE_WINDOW_HOURS, 36)
        family = [Path(live.__file__), *sorted(Path(live.__file__).parent.glob('live_*.py'))]  # parts: #2491
        self.assertIn(f'max_age_hours={vetoes.RULE_WINDOW_HOURS}', ''.join(p.read_text() for p in family))  # the read window
        first = self.run_at(self.POST + timedelta(hours=30))  # a 20% gain hits the target: the analyst veto scores
        self.assertEqual(first['scored'], 1)
        state = vetoes.read(self.dir)
        self.assertEqual(set(state['scores']), {self.veto['veto_id']})
        sm = vetoes.summary(state, self.POST + timedelta(hours=30))
        self.assertEqual((sm['pending'], sm['pending_rule_window'], sm['rule_window_hours']), (1, 1, 36))
        body = ev.veto(self.skip['veto_id'], state=state, src=ev.source('ok', None), now=self.POST + timedelta(hours=30))
        gap = next(f for f in body['facts'] if f['label'] == 'Hypothetical net return %')
        self.assertEqual((body['score_status'], gap['meta']['reason'], body['scoring_opens_at']),
                         ('pending', ev.REASONS['rule_window_open'], '2026-09-30T02:00:00+00:00'))
        self.assertEqual(self.run_at(self.POST + timedelta(hours=36))['scored'], 0)  # still read at exactly 36 h
        self.assertEqual(self.run_at(self.POST + timedelta(hours=36, seconds=1))['scored'], 1)
        self.assertEqual(vetoes.read(self.dir)['scores'][self.skip['veto_id']]['status'], 'scored')

    def test_a_skip_booked_later_in_the_window_is_taken_later_not_scored(self):
        self.run_at(self.POST + timedelta(hours=21))  # the old scorer took the skip here, before the booking
        book = {'ideas': {}, 'closed': [{'id': self.skip['idea_id'], 'doc_at': self.skip['post_at'], 'status': 'closed'}]}
        self.run_at(self.POST + timedelta(hours=37), book)
        self.assertEqual(vetoes.read(self.dir)['scores'][self.skip['veto_id']]['status'], 'taken_later')

    def test_skips_scored_early_before_260_are_kept_and_counted(self):
        early = {'schema': 1, 'type': 'score', 'veto_id': self.skip['veto_id'], 'status': 'scored', 'return_pct': 1.0,
                 'would_have_lost': False, 'scored_at': (self.POST + timedelta(hours=21)).isoformat()}
        vetoes._append(self.dir / vetoes.SCORES, [early])
        state = vetoes.read(self.dir)
        self.assertEqual(state['scores'][self.skip['veto_id']], early)
        self.assertEqual(vetoes.summary(state, self.POST + timedelta(days=9))['rules_scored_early'], 1)


class RetroComparison(unittest.TestCase):
    """#260 (a): taken ideas at fills and vetoed ideas close to close are different measurements: labelled, and never
    part of keep/revert."""

    def test_labelled_different_and_never_drives_the_verdict(self):
        now = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
        period, start, end = retros.period_of(now - timedelta(days=7))
        state = scored_state([-2.0, -3.0] * 10)
        plain = retros.build(state, None, period, start, end, now)
        for taken in (-50.0, 50.0):  # taken ideas far better or far worse than the vetoed ones
            book = {'closed': [{'id': f'i{n}', 'status': 'closed', 'return_pct': taken, 'exited_at': '2026-09-20T15:00:00+00:00'}
                               for n in range(25)]}
            r = retros.build(state, book, period, start, end, now)
            self.assertEqual((r['verdict'], r['expected_improvement']), (plain['verdict'], plain['expected_improvement']))
            c = r['comparison']
            self.assertEqual((c['measurement'], c['drives_verdict'], c['taken']['measurement'], c['vetoed']['measurement']),
                             ('different', False, 'fills', 'close_to_close'))
            self.assertEqual(c['taken']['mean_return_pct'], taken)
            self.assertIn('different measurement, not used for the verdict', r['observation'])
        with tempfile.TemporaryDirectory() as d:
            old = {k: v for k, v in plain.items()}
            old['retro_id'], old['comparison'] = 'rt-analyst_veto-2026-W38', {'taken': {}, 'vetoed': {}}  # written before #260
            vetoes._append(Path(d) / retros.FILE, [old, plain])
            rows, src = ev.retro_state(Path(d))
            for rid in ('rt-analyst_veto-2026-W38', plain['retro_id']):
                facts = {f['label']: f['value'] for f in ev.retro(rid, retros=rows, src=src)['facts']}
                self.assertEqual(facts['Taken vs vetoed measurement'], 'different: fills vs close to close, not used for the verdict')


class Evidence(unittest.TestCase):
    def test_missing_before_the_first_record_and_the_summary(self):
        with tempfile.TemporaryDirectory() as d:
            state, src = ev.veto_state(Path(d))
            body = ev.veto('summary', state=state, src=src)
            self.assertEqual((body['status'], body['reason']), ('missing', ev.REASONS['no_veto_record']))
            rows, rsrc = ev.retro_state(Path(d))
            self.assertEqual(ev.retro('latest', retros=rows, src=rsrc)['reason'], ev.REASONS['no_retro'])
            r1, r2 = rec(), rec(side='short', price=90.0)
            vetoes._append(Path(d) / vetoes.FILE, [{'schema': 1, 'type': 'recording_started', 'at': '2026-09-27T00:00:00+00:00'}, r1, r2])
            vetoes._append(Path(d) / vetoes.SCORES, [{'schema': 1, 'type': 'score', 'veto_id': r1['veto_id'], 'status': 'scored',
                                                      'scored_at': '2026-10-06T00:00:00+00:00', 'return_pct': -2.1, 'gross_return_pct': -1.9,
                                                      'costs_pct': 0.2, 'would_have_lost': True,
                                                      'exit': {'reason': 'horizon', 'date': '2026-10-05', 'price': 98.1, 'sessions': 5}}])
            state, src = ev.veto_state(Path(d))
            body = ev.veto('summary', state=state, src=src)
            self.assertEqual((body['status'], body['summary']['scored'], body['summary']['pending'], body['recorded_since']),
                             ('ok', 1, 1, '2026-09-27T00:00:00+00:00'))
            self.assertEqual(body['summary']['analyst']['hit_rate_ci95'], vetoes.wilson(1, 1))
            self.assertEqual((body['summary']['analyst']['inference'], body['summary']['analyst']['clustered']['n_dates']),
                             ('descriptive_iid', 1))
            label = {f['label']: f['value'] for f in body['facts']}
            self.assertEqual((label['Analyst vetoes: intervals above'], label['Analyst vetoes: non-overlapping windows']),
                             ('descriptive_iid', 1))
            self.assertIn('1 non-overlapping windows', body['claim'])
            self.assertIn('hypothetical, not P&L', body['claim'])
            hyp = [f for f in body['facts'] if f['meta'].get('hypothetical')]
            self.assertTrue(hyp and all(f['meta']['basis'] == 'modelled' for f in hyp))
            self.assertTrue(any(f['label'].startswith('Vetoes before') and f['meta']['status'] == 'missing' for f in body['facts']))
            one = ev.veto(r1['veto_id'], state=state, src=src)
            self.assertEqual((one['score_status'], one['score']['return_pct'], one['route']), ('scored', -2.1, '#alpha/ai-ideas'))
            net = next(f for f in one['facts'] if f['label'] == 'Hypothetical net return %')
            self.assertEqual((net['value'], net['meta']['basis'], net['meta']['hypothetical']), (-2.1, 'modelled', True))
            ref = next(f for f in one['facts'] if f['label'] == 'Reference price')
            self.assertEqual((ref['value'], ref['meta']['as_of'], ref['meta']['basis']), (100.0, r1['reference']['as_of'], 'observed'))
            pending = ev.veto(r2['veto_id'], state=state, src=src)
            gap = next(f for f in pending['facts'] if f['label'] == 'Hypothetical net return %')
            self.assertEqual((gap['value'], gap['meta']['reason']), (None, ev.REASONS['score_pending']))
            self.assertTrue(ev.valid_id('veto', r1['veto_id']) and ev.valid_id('veto', 'summary') and ev.valid_id('retro', 'latest'))
            self.assertFalse(ev.valid_id('veto', 'vt-../x') or ev.valid_id('retro', 'rt-x-2026-39'))


if __name__ == '__main__':
    unittest.main()


class QuotedBroker(TimedBroker):
    """Snapshots with a quote and daily bars, for the pre-trade checks (lab/trading/pretrade.py) at booking."""
    quote = (199.9, 200.1)
    low, prev = 198.0, 201.0

    def snapshots(self, symbols):
        self.asked = getattr(self, 'asked', []) + [list(symbols)]
        bp, ap = self.quote
        return {s: {'latestTrade': {'p': self.p, 't': self.trade_at},
                    'latestQuote': {'bp': bp, 'ap': ap, 't': self.trade_at},
                    'dailyBar': {'l': self.low, 'c': self.p, 't': '2026-09-28T04:00:00Z'},
                    'prevDailyBar': {'c': self.prev, 't': '2026-09-25T04:00:00Z'}} for s in symbols}


class PretradeAtBooking(unittest.TestCase):
    """The NOW defects of 2026-10-28/29 at the AI sleeve's booking: a print the snapshot's own quote contradicts is
    held as ``price_check``, a short under Rule 201 as ``short_restricted``; a clean quote books as before."""
    setUp, post = Recording.setUp, Recording.post

    def test_a_print_outside_its_quote_is_held_and_books_once_it_agrees(self):
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, QuotedBroker(130.0)
        api.quote = (143.46, 156.45)
        self.post([IDEA], T0 + timedelta(minutes=5))
        out = live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual(journal['ai_ideas']['ideas'], {})
        self.assertEqual([r['reason_code'] for r in journal['vetoes']['outbox']], ['price_check'])
        self.assertIn('outside the quote', out['skipped'][IDEA['id']])
        api.quote = (129.9, 130.1)
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=11))  # the same post, read again
        self.assertIn(IDEA['id'], journal['ai_ideas']['ideas'])

    def test_a_short_under_rule_201_is_not_booked(self):
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, QuotedBroker(200.0)
        api.low, api.prev = 175.0, 200.0  # 12.5% under the prior close
        self.post([{**IDEA, 'id': 'nvda-s', 'side': 'short'}], T0 + timedelta(minutes=5))
        out = live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual(journal['ai_ideas']['ideas'], {})
        self.assertEqual([r['reason_code'] for r in journal['vetoes']['outbox']], ['short_restricted'])
        self.assertIn('Rule 201', out['skipped']['nvda-s'])

    def test_a_long_after_a_ten_percent_drop_and_a_clean_quote_book(self):
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, QuotedBroker(200.0)
        api.low, api.prev = 175.0, 200.0  # Rule 201 restricts shorts only
        self.post([IDEA], T0 + timedelta(minutes=5))
        live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertIn(IDEA['id'], journal['ai_ideas']['ideas'])

    def test_no_quote_holds_every_idea_whether_it_quotes_a_price_or_not(self):
        # #2005: an unknown no longer books an idea that quotes no price; #3540: nor one that does (its quote was checked
        # when posted, but nothing confirms the price it would be sized on now).
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, TimedBroker(200.0)
        api.quoted = False  # the trade print alone
        self.post([IDEA], T0 + timedelta(minutes=5))
        out = live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual((journal['ai_ideas']['ideas'], out['skipped']), ({}, {IDEA['id']: 'price check: no valid two-sided quote'}))
        self.assertEqual([r['reason_code'] for r in journal['vetoes']['outbox']], ['price_check'])
        journal = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}
        self.post([{**IDEA, 'price': 200.0}], T0 + timedelta(minutes=5))  # checked against its quote when posted
        out = live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual((journal['ai_ideas']['ideas'], out['skipped']), ({}, {IDEA['id']: 'price check: no valid two-sided quote'}))

    def test_a_first_day_listing_is_not_booked_on_either_side(self):
        # #3062: a first-day snapshot (no prevDailyBar) passed the price check and booked on day one.
        class FirstDay(QuotedBroker):
            def snapshots(self, symbols):
                return {s: {k: v for k, v in snap.items() if k != 'prevDailyBar'} for s, snap in super().snapshots(symbols).items()}
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, FirstDay(200.0)
        self.post([IDEA, {**IDEA, 'id': 'amd-s', 'symbol': 'AMD', 'side': 'short'}], T0 + timedelta(minutes=5))
        out = live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual(journal['ai_ideas']['ideas'], {})
        self.assertEqual(sorted(r['reason_code'] for r in journal['vetoes']['outbox']), ['no_history', 'no_history'])
        self.assertIn('no price history', out['skipped'][IDEA['id']])

    def test_a_short_whose_rule_201_state_is_unknown_is_held_and_a_long_books(self):
        # #3062: ``ssr is None`` (no daily bar to read it from) let a short through as if unrestricted.
        class NoBar(QuotedBroker):
            def snapshots(self, symbols):
                return {s: {k: v for k, v in snap.items() if k != 'dailyBar'} for s, snap in super().snapshots(symbols).items()}
        journal, api = {'sleeves': {}, 'vetoes': {'since': T0.isoformat()}}, NoBar(200.0)
        self.post([IDEA, {**IDEA, 'id': 'amd-s', 'symbol': 'AMD', 'side': 'short'}], T0 + timedelta(minutes=5))
        out = live.refresh_ai_sleeve(api, journal, 100_000, T0 + timedelta(minutes=6))
        self.assertEqual(list(journal['ai_ideas']['ideas']), [IDEA['id']])
        self.assertEqual([r['reason_code'] for r in journal['vetoes']['outbox']], ['short_restricted'])
        self.assertIn('Rule 201 state unknown', out['skipped']['amd-s'])

    def test_reason_codes_are_listed(self):
        self.assertIn('no_history', vetoes.REASON_CODES)
        self.assertIn('price_check', vetoes.REASON_CODES)
        self.assertIn('short_restricted', vetoes.REASON_CODES)
