"""Critic round 1, slice lean-feeds-and-noise (BB-16, PPX-09, PPX-07, TV-05): the activity log on a day of production.

The fixture is the 200 rows production's ``/api/list?kind=activity`` served on 2026-10-07 (12:23-20:28 UTC): 92 scans,
58 ``Trader: in_line``, 15 analyst rows, 12 alerts, 10 "New plan", 6 deploys, 3 ledger syncs, 2 trades and 2 probes.
Each scheduler path is replayed with that day's inputs, rebuilt from its rows:

* the trader's 58 in-line reconciles log nothing (``scheduler.QUIET_STATUSES``; develop logged all 58);
* the 10 hourly previews log a plan only when the US session's orders change: 2 rows (develop: 10, one per crypto
  re-size);
* an alert reaches the log only for a held name, never a listicle (``regime.FLUFF``), and only when the story itself
  scores ``scheduler.ALERT_SCORE`` by ``regime.news_score`` without the held-name bonus and the day's move
  (``scheduler.alert_worthy``): none of the day's 12 does, "Dogecoin Down 7%: Can a Golden Cross Save DOGE?" included;
* ``/api/list?kind=activity`` never serves the old in-line rows and takes ``exclude=<kinds>``;
* ``ai_ideas.veto_n`` / ``veto_rate`` come from the veto store (8 analyst vetoes on that day's record);
* through the real Handler and builders (BB-09), a route whose only change a second later is its response-build stamp
  answers 304, while /api/desk and /api/pulse, which carry ages measured at each request, answer 200.

No network: netguard refuses it."""
import base64
from datetime import datetime, timedelta, timezone
import gzip
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py
from tests import netguard  # noqa: E402
from tests.test_api_trims import _Service  # noqa: E402  the B3 fixtures: jobs, a temporary volume, restored after each test

netguard.install()

FIXTURE = json.loads((ROOT / 'tests' / 'fixtures' / 'activity_2026-10-07.json').read_text())
ROWS = FIXTURE['rows']
IN_LINE = [r for r in ROWS if (r['kind'], r['message']) == ('trader', 'Trader: in_line')]
PLANS = [r for r in ROWS if r['kind'] == 'plan']
ALERTS = [r for r in ROWS if r['kind'] == 'alert']


class _Log(unittest.TestCase):
    """A temporary activity log (lab.core.activity.LOG) and the scheduler's job records, restored after each test."""

    def setUp(self):
        from lab.core import activity
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for p in (patch.object(activity, 'LOG', Path(self.dir.name) / 'activity.jsonl'),
                  *(patch.dict(scheduler.JOBS[name]) for name in scheduler.JOBS)):
            p.start()
            self.addCleanup(p.stop)

    def logged(self, kind=None):
        from lab.core import activity
        return [r for r in activity.recent(1000) if kind is None or r['kind'] == kind]

    def write(self, rows):
        """The fixture's rows as the log holds them (oldest first, one JSON line each)."""
        from lab.core import activity
        activity.LOG.write_text(''.join(json.dumps(r) + '\n' for r in rows))


class TheFixture(unittest.TestCase):
    def test_it_is_the_day_the_critic_counted(self):
        kinds = {}
        for r in ROWS:
            kinds[r['kind']] = kinds.get(r['kind'], 0) + 1
        self.assertEqual(len(ROWS), 200)
        self.assertEqual((kinds['scan'], len(IN_LINE), len(PLANS), len(ALERTS)), (92, 58, 10, 12))


class TraderInLine(_Log):
    def run_trader(self, result):
        from lab.trading import live
        scheduler.JOBS['account']['value'] = {}
        with patch.object(live, 'run', return_value=result):
            return scheduler.trader()

    def test_the_days_in_line_reconciles_log_nothing(self):
        for r in IN_LINE:
            self.run_trader({'status': 'in_line', 'id': r['data']['run']})
        self.assertEqual(self.logged('trader'), [])  # develop: 58 "Trader: in_line" rows

    def test_a_status_that_says_something_is_still_logged(self):
        self.run_trader({'status': 'fenced', 'id': '2026-10-07-reconcile-1533'})
        self.assertEqual([r['message'] for r in self.logged('trader')], ['Trader: fenced'])

    def test_in_line_is_one_of_the_quiet_statuses(self):
        self.assertIn('in_line', scheduler.QUIET_STATUSES)
        self.assertTrue({'idle', 'market_closed', 'already_ran', 'skipped', None} <= set(scheduler.QUIET_STATUSES))


def plan_from(row, i):
    """The preview a "New plan" row was written from: its US session and orders, and a crypto preview of the row's
    order count whose sizes differ on every run (the crypto session re-sizes with the marks every hour)."""
    text = row['message']
    session = text.split('US session ', 1)[1][:16]
    equity = text.split(': ', 1)[1].split(';', 1)[0]
    orders = [] if equity == 'no orders' else [dict(zip(('side', 'qty', 'symbol'), o.split(' '))) for o in equity.split(', ')]
    n = int(text.rsplit('crypto session: ', 1)[1].split(' ')[0])
    crypto = [{'side': 'buy', 'notional': f'{10 + i}.{j}', 'symbol': f'C{j}/USD'} for j in range(n)]
    return {'status': 'preview', 'session_at': session, 'orders': orders, 'crypto': {'orders': crypto}}


class PlanChurn(_Log):
    def test_the_days_previews_log_a_plan_only_when_the_us_orders_change(self):
        from lab.trading import live
        plans = [plan_from(r, i) for i, r in enumerate(PLANS)]
        self.assertEqual([p['orders'] for p in plans[:2]], [[{'side': 'sell', 'qty': '1', 'symbol': 'SPY'}], []])
        scheduler.JOBS['preview']['value'] = None  # the first preview after a start
        for plan in plans:
            with patch.object(live, 'preview', return_value=plan):
                scheduler.JOBS['preview']['value'] = scheduler.preview()  # what run_job stores
        us = [r['message'] for r in reversed(self.logged('plan'))]
        self.assertLessEqual(len(us), 2)  # develop: 10, one per crypto re-size
        self.assertEqual(us, ['New plan. US session 2026-10-07T10:00: sell 1 SPY; crypto session: 7 orders',
                              'New plan. US session 2026-10-07T10:00: no orders; crypto session: 8 orders'])
        # Critic round 4 (rank 13): a change of the crypto session's order set is its own event, of its own kind (every
        # 'plan' row stays a whole plan, re-review of #749); a re-size logs none. Here the set changes only where the
        # day's count did (7 -> 8 -> 9 -> 7 -> 8 -> 7): 5 events, none for the first plan after the start, the rest of
        # the 10 previews only re-sized.
        counts = [len(p['crypto']['orders']) for p in plans]
        crypto = [r['message'] for r in reversed(self.logged('crypto_plan'))]
        self.assertEqual(len(crypto), sum(a != b for a, b in zip(counts, counts[1:])))
        self.assertEqual(crypto[:2], ['Crypto plan changed for the next session: + buy C7 (8 orders)',
                                      'Crypto plan changed for the next session: + buy C8 (9 orders)'])

    def test_a_new_us_order_is_logged_with_the_crypto_count(self):
        from lab.trading import live
        scheduler.JOBS['preview']['value'] = plan_from(PLANS[-1], 0)
        nxt = plan_from(PLANS[-1], 1) | {'orders': [{'side': 'buy', 'qty': 3, 'symbol': 'TLT'}]}
        with patch.object(live, 'preview', return_value=nxt):
            scheduler.preview()
        self.assertEqual([r['message'] for r in self.logged('plan')],
                         ['New plan. US session 2026-10-08T10:00: buy 3 TLT; crypto session: 7 orders'])


def alert_of(row):
    """The intel alert an alert row was logged from (its tags: the held symbols the row names; source unknown)."""
    symbols, text = row['message'].split(': ', 1)
    return {'at': row['at'], 'symbol': symbols, 'kind': row['data']['category'], 'text': text, 'tags': row['data']['symbols'],
            'source': None}


def day_moves():
    """That day's moves as ``regime.top_news`` reads them (the snapshot is in fractions: BTC -2.4%, ETH -4.6%)."""
    return {str(r['symbol']).replace('/', ''): r['change_pct'] * 100 for g in FIXTURE['intel']['overview']['groups']
            for r in g.get('rows') or [] if isinstance(r.get('change_pct'), (int, float))}


class AlertFilter(unittest.TestCase):
    """Review of #683: every alert names a held symbol (``lab.desk.intel.run`` alerts only on a held name), so the +3 held-name
    bonus was on every one, and a held coin's move of 2% or more added a point to every headline tagged with it: at
    ``news_score`` >= 4, 9 of the day's 12 alerts passed, the golden-cross clickbait the critic cited among them. The bar
    is now on the story alone: its type, macro subject, big name and source (``news_score`` without the held-name
    bonus and the day's moves) must reach ``ALERT_SCORE``; a held name's own 5% move still alerts as a big move."""
    HELD = FIXTURE['held']
    DOGE = 'Dogecoin Down 7%: Can a Golden Cross Save DOGE?'

    def test_none_of_the_days_alerts_is_a_story_the_log_needs(self):
        from lab.desk import regime
        alerts = list(map(alert_of, ALERTS))
        self.assertTrue(all(set(a['symbol'].split(',')) & set(self.HELD) for a in alerts))  # every alert named a held symbol
        kept = [a['text'] for a in alerts if scheduler.alert_worthy(a, self.HELD)]
        self.assertEqual(kept, [])  # develop logged all 12; a95f2152 logged 9 (>= 4 with the held bonus and the moves)
        for a in alerts:  # unclassified commentary, or a routine analyst note ("Maintains"), at most a big name: < 2
            alone = regime.news_score({'headline': a['text'], 'symbols': a['tags'], 'source': None}, set(), {})[0]
            self.assertLess(alone, scheduler.ALERT_SCORE, a['text'])

    def test_the_golden_cross_clickbait_is_not_logged(self):
        from lab.desk import regime
        doge = next(a for a in map(alert_of, ALERTS) if a['text'] == self.DOGE)
        item = {'headline': doge['text'], 'symbols': doge['tags'], 'source': None}
        self.assertEqual(regime.news_score(item, set(self.HELD), day_moves())[0], 4)  # held +3, BTC -2.4% +1: passed at a95f2152
        self.assertEqual(regime.news_score(item, set(), {})[0], 0)  # the story itself: nothing
        self.assertFalse(scheduler.alert_worthy(doge, self.HELD))

    def test_a_held_names_story_is_logged_for_what_it_is(self):
        bmy = {'symbol': 'BMY', 'kind': 'management', 'tags': ['BMY'], 'source': 'Benzinga'}
        self.assertTrue(scheduler.alert_worthy(bmy | {'text': 'Bristol-Myers Squibb CEO Steps Down'}, self.HELD))  # 2 + big name
        self.assertTrue(scheduler.alert_worthy(bmy | {'text': 'Bristol-Myers Squibb Q3 Revenue Beats Estimates'}, self.HELD))
        routine = bmy | {'text': 'Morgan Stanley Maintains Underweight on Bristol-Myers Squibb, Raises Price Target to $41'}
        self.assertFalse(scheduler.alert_worthy(routine, self.HELD))  # a routine note: 0 + big name; logged at a95f2152
        btc = {'symbol': 'BTCUSD', 'kind': 'news', 'tags': ['BTCUSD'], 'source': 'Benzinga'}
        self.assertTrue(scheduler.alert_worthy(btc | {'text': 'Bitcoin Slides as Fed Signals Fewer Rate Cuts'}, self.HELD))  # macro
        self.assertFalse(scheduler.alert_worthy(btc | {'text': "Bitcoin's Rally Ran on Thin Volume: Is a Cascade to $81,000 Next?"},
                                                self.HELD))

    def test_a_name_we_do_not_hold_a_listicle_and_a_big_move(self):
        news = {'symbol': 'NVDA', 'kind': 'guidance', 'text': 'Nvidia raises full-year guidance', 'tags': ['NVDA'], 'source': 'Reuters'}
        self.assertFalse(scheduler.alert_worthy(news, self.HELD))  # not held: never logged
        self.assertTrue(scheduler.alert_worthy(news, ['NVDA']))
        fluff = news | {'text': "3 Stocks to Buy Now: Nvidia raises full-year guidance"}
        self.assertFalse(scheduler.alert_worthy(fluff, ['NVDA']))  # regime.FLUFF
        move = {'symbol': 'BMY', 'kind': 'big move', 'text': 'BMY -6.1% (regular session)'}
        self.assertTrue(scheduler.alert_worthy(move, self.HELD))
        self.assertFalse(scheduler.alert_worthy(move | {'symbol': 'AAPL'}, self.HELD))
        self.assertTrue(scheduler.alert_worthy({'symbol': 'BTCUSD', 'kind': 'big move', 'text': 'x'}, ['BTC/USD']))


class IntelLogsOnlyWorthyAlerts(_Log):
    """End to end through ``lab.desk.intel.run`` (its recorded-API stub) and ``scheduler.intel_job``."""
    NEWS = [{'id': 1, 'created_at': '2026-10-07T15:00:00Z', 'headline': 'Acme raises full-year guidance', 'symbols': ['ACME'],
             'source': 'reuters', 'url': 'https://x'},
            {'id': 2, 'created_at': '2026-10-07T15:01:00Z', 'headline': 'Acme Down 3%: What Is Going On With Acme Stock?',
             'symbols': ['ACME'], 'source': 'benzinga', 'url': 'https://x'}]

    def fake_get(self, url, headers=None, timeout=20):
        if 'movers' in url:
            return {'gainers': [], 'losers': []}
        if 'most-actives' in url:
            return {'most_actives': []}
        if 'news' in url:
            return {'news': self.NEWS}
        return {}

    def run_intel(self, **kw):
        from lab.desk import intel
        with patch.object(intel, '_get', self.fake_get), patch.object(intel, 'calendar', return_value=[]), \
                patch.dict('os.environ', {'ALPACA_STRATEGY_KEY': 'k', 'ALPACA_STRATEGY_SECRET': 's'}):
            return intel.run(['ACME'], seen=lambda key: True, **kw)

    def test_the_scheduler_filter_logs_the_story_and_keeps_both_in_the_snapshot(self):
        out = self.run_intel(log_alert=lambda alert, snap: scheduler.alert_worthy(alert, ['ACME']))
        self.assertEqual([a['text'] for a in out['alerts']], [n['headline'] for n in self.NEWS])  # the snapshot keeps both
        self.assertEqual(out['alerts'][0]['tags'], ['ACME'])
        self.assertEqual(out['alerts'][0]['source'], 'reuters')
        self.assertEqual([r['message'] for r in self.logged('alert')], ['ACME: Acme raises full-year guidance'])

    def test_without_a_filter_every_alert_is_logged_as_before(self):
        self.run_intel()
        self.assertEqual(len(self.logged('alert')), 2)

    def test_a_filter_that_raises_logs_the_alert(self):
        self.run_intel(log_alert=lambda alert, snap: 1 / 0)
        self.assertEqual(len(self.logged('alert')), 2)

    def test_a_stalled_market_read_leaves_the_tape_unknown(self):
        # #2046: the job keeps its last read when it fails or stalls; past TAPE_MAX_AGE (3 market_read cadences) since
        # that read's last success, the tape the brief and the AI-ideas prompt read is 'Unknown', not the old label.
        from lab.scanners import engine as scanners
        from lab.desk import intel
        got = {}

        def run(held, seen=None, log_alert=None, tape=None):
            got['tape'] = tape
            return {'alerts': []}
        job = scheduler.JOBS['market_read']
        self.addCleanup(job.update, **{k: job.get(k) for k in ('value', 'ok_at', 'restored')})
        scheduler.JOBS['intel']['value'] = None
        self.assertEqual(scheduler.TAPE_MAX_AGE, 3 * scheduler.CADENCE['market_read'])

        def ago(s):
            return (datetime.now(timezone.utc) - timedelta(seconds=s)).isoformat(timespec='seconds')
        cases = [(ago(scheduler.TAPE_MAX_AGE + 60), None, 'Unknown'),             # stalled: the last success is too old
                 (ago(scheduler.TAPE_MAX_AGE - 60), None, 'Risk-off'),            # one late run: still the label
                 (None, {'ok_at': ago(scheduler.TAPE_MAX_AGE + 60)}, 'Unknown'),  # a restored read, aged by its success
                 (None, {'ok_at': ago(60)}, 'Risk-off'),
                 (None, None, 'Unknown')]                                         # a value with no success time
        for ok_at, restored, want in cases:
            job.update(value={'regime': {'label': 'risk-off', 'score': -31}}, ok_at=ok_at, restored=restored)
            with patch.object(intel, 'run', side_effect=run), \
                    patch.object(scanners, 'DB', Path(self.dir.name) / 'scanners.sqlite'):
                scheduler.intel_job()
            self.assertEqual(got['tape'], want, (ok_at, restored))

    def test_the_intel_job_hands_the_filter_with_the_accounts_holdings(self):
        from lab.scanners import engine as scanners
        from lab.desk import intel
        got = {}

        def run(held, seen=None, log_alert=None, tape=None):
            got.update(held=held, log_alert=log_alert, tape=tape)
            return {'alerts': []}
        scheduler.JOBS['account']['value'] = {'positions': [{'symbol': 'BTCUSD'}]}
        scheduler.JOBS['intel']['value'] = None
        job = scheduler.JOBS['market_read']
        self.addCleanup(job.update, **{k: job.get(k) for k in ('value', 'ok_at', 'restored')})
        job.update(value={'regime': {'label': 'risk-off', 'score': -31}}, ok_at=scheduler.now_iso(), restored=None)
        with patch.object(intel, 'run', side_effect=run), patch.object(scanners, 'DB', Path(self.dir.name) / 'scanners.sqlite'):
            scheduler.intel_job()
        self.assertEqual(got['held'], ['BTCUSD'])
        self.assertEqual(got['tape'], 'Risk-off')  # #2030: the tape is the market read's regime label, the one verdict
        btc = {'symbol': 'BTCUSD', 'kind': 'legal', 'text': 'SEC Sues Exchange Over Bitcoin Custody', 'tags': ['BTCUSD'], 'source': None}
        self.assertTrue(got['log_alert'](btc, FIXTURE['intel']))  # a legal story about a held coin: 2
        self.assertFalse(got['log_alert'](btc | {'symbol': 'XRPUSD', 'tags': ['XRPUSD']}, FIXTURE['intel']))  # not held here
        self.assertFalse(got['log_alert'](btc | {'text': 'Bitcoin Plunges to $83,500'}, FIXTURE['intel']))  # no story: 0


class ActivityList(_Log):
    def setUp(self):
        super().setUp()
        self.write(ROWS)

    def page(self, query):
        code, body = service.api_list(query)
        self.assertEqual(code, 200, body)
        return body

    def test_the_list_never_serves_the_in_line_rows(self):
        body = self.page('kind=activity&limit=200')
        # 142 rows without the 58 in line; critic 2026-10-13 rank 10 then folds the day's 92 scan heartbeats into one row
        # per run between other events (``service.collapse_scans``): 39 scan rows that still stand for all 92
        scans = [r for r in body['items'] if r['kind'] == 'scan']
        self.assertEqual((len(body['items']), len(scans), sum(r['runs'] for r in scans)), (89, 39, 92))
        self.assertTrue(all(r['since'] <= r['at'] for r in scans))
        self.assertFalse(body['more'])
        self.assertNotIn('Trader: in_line', [r['message'] for r in body['items']])
        self.assertEqual(body['items'][0]['at'], ROWS[-1]['at'])  # newest first, as before

    def test_exclude_drops_kinds_and_pages_stay_exact(self):
        body = self.page('kind=activity&exclude=scan&limit=200')
        self.assertEqual(len(body['items']), 50)  # 200 - 92 scans - 58 in line
        self.assertEqual({r['kind'] for r in body['items']}, {'learning', 'alert', 'plan', 'system', 'ledger', 'trade', 'probe'})
        pages = [self.page(f'kind=activity&exclude=scan,learning&offset={o}&limit=7') for o in range(0, 35, 7)]
        rows = [r['id'] for p in pages for r in p['items']]
        whole = [r['id'] for r in self.page('kind=activity&exclude=scan,learning&limit=200')['items']]
        self.assertEqual(rows, whole)  # 35 rows, every page exact
        self.assertEqual([p['more'] for p in pages], [True, True, True, True, False])

    def test_the_desk_and_pulse_rows_skip_them_too(self):
        newest = service.activity_rows(15)
        self.assertEqual(len(newest), 15)
        self.assertNotIn('Trader: in_line', [r['message'] for r in newest])
        events = service.activity_rows(15, {'trade', 'settlement', 'alert', 'learning', 'error', 'plan', 'trader', 'sim'})
        self.assertNotIn('trader', {r['kind'] for r in events})  # pulse.events: the day's 8 of 15 were in line
        saved = service.light_desk({'activity': [dict(r, id=str(i)) for i, r in enumerate(reversed(ROWS))]})
        self.assertNotIn('Trader: in_line', [r['message'] for r in saved['activity']])

    def test_saved_fixtures_are_served_the_same_way(self):
        root = Path(self.dir.name) / 'fixtures'
        root.mkdir()
        (root / 'desk.json').write_text(json.dumps({'accounts': {}, 'activity': list(reversed(ROWS))}))
        code, body = service.fixture_response(root, '/api/list', 'kind=activity&exclude=scan&limit=200')
        self.assertEqual((code, len(body['items'])), (200, 50))

    def test_the_parameters_are_checked(self):
        for query, error in (('kind=activity&exclude=Scan', 'bad_exclude'), ('kind=activity&exclude=', 'bad_exclude'),
                             ('kind=activity&exclude=' + ','.join(['scan'] * 13), 'bad_exclude'),
                             ('kind=positions&exclude=scan', 'bad_query'), ('kind=activity&symbol=SPY', 'bad_query'),
                             ('kind=activity&exclude=scan&exclude=plan', 'bad_query')):
            self.assertEqual(service.api_list(query), (400, {'error': error}), query)


def veto_store(extra=()):
    """The day's veto store as ``lab.desk.evidence.veto_state`` reads it: the 9 records ``analyst.learning.vetoes`` listed
    (8 ``analyst_veto``, 1 ``short_refused``) after the recording-started line, plus ``extra`` lines."""
    from lab.analyst import vetoes
    rows = [{'schema': 1, 'type': 'recording_started', 'at': FIXTURE['recorded_since']}]
    rows += [{'schema': 1, 'type': 'veto', 'veto_id': v['veto_id'], 'decided_at': v['decided_at'], 'post_at': v['decided_at'],
              'idea_id': f"{v['symbol'].lower()}-idea", 'symbol': v['symbol'], 'side': v['side'], 'reason_code': v['reason_code']}
             for v in FIXTURE['vetoes']]
    return vetoes.index(rows + list(extra)), {'status': 'ok', 'as_of': None, 'reason': None}


class VetoRecord(unittest.TestCase):
    """``ai_ideas.veto_n``/``veto_rate`` from the veto store the analyst's receipt cites (critic PPX-07)."""

    def store(self, extra=()):
        return veto_store(extra)

    def test_the_days_record_is_eight_analyst_vetoes_of_ten_ideas(self):
        record = service.veto_record(self.store(), FIXTURE['ai_book'])
        self.assertEqual({k: record[k] for k in ('status', 'recorded_since', 'analyst_vetoes', 'rule_skips', 'booked', 'ideas', 'rate')},
                         {'status': 'ok', 'recorded_since': '2026-09-28T14:00:38+00:00', 'analyst_vetoes': 8, 'rule_skips': 1,
                          'booked': 1, 'ideas': 10, 'rate': 0.8})  # MSFT was posted before recording began: not counted
        ai = service.slim_ai_ideas(FIXTURE['ai_book'] | {'veto_n': 1, 'veto_rate': 1.0}, vetoes=self.store())
        self.assertEqual((ai['veto_n'], ai['veto_rate']), (8, 0.8))  # develop: 1 and 1.0, the latest post's
        self.assertEqual(ai['veto_record']['analyst_vetoes'], 8)

    def test_a_skip_a_later_run_booked_is_not_a_veto(self):
        taken = {'schema': 1, 'type': 'score', 'veto_id': next(v['veto_id'] for v in FIXTURE['vetoes'] if v['reason_code'] != 'analyst_veto'),
                 'status': 'taken_later'}
        record = service.veto_record(self.store([taken]), FIXTURE['ai_book'])
        self.assertEqual((record['rule_skips'], record['ideas'], record['rate']), (0, 9, 0.889))

    def test_no_store_serves_no_count(self):
        for src in ({'status': 'missing', 'reason': 'no_veto_record'}, {'status': 'failed', 'reason': 'source_failed'}):
            ai = service.slim_ai_ideas(FIXTURE['ai_book'] | {'veto_n': 1, 'veto_rate': 1.0}, vetoes=({}, src))
            self.assertEqual((ai['veto_n'], ai['veto_rate'], ai['veto_record']['status']), (None, None, src['status']))
        ai = service.slim_ai_ideas(FIXTURE['ai_book'] | {'veto_n': 1, 'veto_rate': 1.0})  # no store given: as before
        self.assertEqual((ai['veto_n'], ai['veto_rate']), (1, 1.0))
        self.assertNotIn('veto_record', ai)

    def test_the_desk_reads_the_live_state_dirs_store(self):
        from lab.trading import live
        from lab.desk import evidence
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name)
        index, _ = self.store()
        lines = [{'schema': 1, 'type': 'recording_started', 'at': FIXTURE['recorded_since']}, *index['vetoes'].values()]
        (state / 'vetoes.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in lines))
        with patch.object(live, 'STATE_DIR', state):
            store = service._veto_store()
        self.assertEqual(store[1]['status'], 'ok')
        self.assertEqual(len(store[0]['vetoes']), 9)
        self.assertIs(evidence.veto_state(state)[0], store[0])  # the same cached read analyst.learning makes


class DeskVetoRecord(_Service):
    """Through ``service.desk()``: the top-level ``ai_ideas`` reads the live state dir's veto store."""

    def test_the_desk_serves_the_record_next_to_the_latest_posts_share(self):
        from lab.trading import live
        index, _ = veto_store()
        lines = [{'schema': 1, 'type': 'recording_started', 'at': FIXTURE['recorded_since']}, *index['vetoes'].values()]
        (Path(live.STATE_DIR) / 'vetoes.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in lines))
        book = FIXTURE['ai_book'] | {'veto_n': 1, 'veto_rate': 1.0}  # lab.trading.live.ai_book_view: the latest post's (TLT, vetoed)
        scheduler.JOBS['account']['value'] = dict(scheduler.JOBS['account']['value'] or {}, ai_ideas=book)
        desk = service.desk()
        self.assertEqual((desk['ai_ideas']['veto_n'], desk['ai_ideas']['veto_rate']), (8, 0.8))  # develop: (1, 1.0)
        self.assertEqual(desk['ai_ideas']['veto_record']['ideas'], 10)
        self.assertEqual((desk['accounts']['ai_ideas']['veto_n'], desk['accounts']['ai_ideas']['veto_rate']), (1, 1.0))
        cited = {f"veto:{v['veto_id']}" for v in FIXTURE['vetoes'] if v['reason_code'] == 'analyst_veto'}
        self.assertEqual(len(cited & {r['id'] for r in desk['analyst']['learning']['vetoes']['recent']}), 8)  # the same store


class Revalidation(_Service):
    """Review of #683 (critic BB-09): through the real ``service.Handler`` and the real builders (``api_list``,
    ``system_sources``, ``research_view``, ``desk``, ``pulse``), not a stub. Every body stamped the request's clock
    (``at``; research's ``forecast_feed.as_of``), so at a95f2152 a second later no route but /api/market_read could
    answer 304. That stamp is now left out of the ETag (``Handler.BUILD_STAMPS``, a weak tag); ages measured at each
    request are content and still change the tag, so /api/desk and /api/pulse revalidate only while those hold."""
    PASSWORD = 'fixture-password-with-32-characters'
    STAMPED = ('/api/list?kind=activity&offset=0&limit=200', '/api/list?kind=orders&offset=0&limit=100',
               '/api/list?kind=kalshi_orders&offset=0&limit=200', '/api/list?kind=fills&offset=0&limit=100',
               '/api/system?view=sources', '/api/research')

    def setUp(self):
        super().setUp()
        from lab.core import activity
        activity.LOG.write_text(''.join(json.dumps(r) + '\n' for r in ROWS))
        for p in (patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': self.PASSWORD, 'STAGING': '', 'STAGING_PUBLIC': ''}),
                  patch.object(service, 'DEV', False), patch.object(service, 'LIFECYCLE', None)):
            self.stack.enter_context(p)
        server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        self.port = server.server_port

    def call(self, path, headers=None):
        """One GET as the browser sends it (gzip accepted): (status, headers, raw body)."""
        auth = 'Basic ' + base64.b64encode(f'desk:{self.PASSWORD}'.encode()).decode()
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=60)
        try:
            conn.request('GET', path, headers={'Authorization': auth, 'Accept-Encoding': 'gzip', **(headers or {})})
            r = conn.getresponse()
            return r.status, r.msg, r.read()
        finally:
            conn.close()

    def revalidate(self, paths):
        """Each path read, then (once the clock is in the next second) read again with the tag it carried."""
        first = {}
        for path in paths:
            status, head, _ = self.call(path)
            self.assertEqual(status, 200, path)
            first[path] = head['ETag']
        time.sleep(1.1)  # every request-time stamp (to the second) moves on
        return {p: (tag, self.call(p, {'If-None-Match': tag})) for p, tag in first.items()}

    def forecast_clock(self):
        """The forecast feed's clock, real time anchored mid-way through a ``forecast_feed.age_hours`` step (0.1 h, a
        measured age that is content): a step the test straddled would change research's tag for a reason it is not about."""
        from lab.predmarkets import forecast_feed
        start = datetime.now(timezone.utc)
        review = forecast_feed.serving(start).get('review_at')
        base = start if review is None else review + timedelta(seconds=round((start - review).total_seconds() / 360) * 360)
        return patch.object(forecast_feed, '_now', lambda: base + (datetime.now(timezone.utc) - start))

    def test_a_route_whose_only_change_is_its_build_stamp_answers_304(self):
        with self.forecast_clock():
            got = self.revalidate(self.STAMPED + ('/api/market_read',))
        for path, (tag, (status, head, raw)) in got.items():
            self.assertEqual((status, raw), (304, b''), path)  # a95f2152: 200 for each but /api/market_read
            self.assertEqual(head['ETag'], tag, path)
            self.assertEqual(tag.startswith('W/'), path != '/api/market_read', path)  # strong where nothing is left out

    def test_a_new_row_still_changes_the_tag(self):
        from lab.core import activity
        path = '/api/list?kind=activity&offset=0&limit=200'
        tag = self.call(path)[1]['ETag']
        activity.log('trade', 'open session: submitted 1 orders: buy 1 SPY', venue='alpaca', symbols=['SPY'])
        status, head, raw = self.call(path, {'If-None-Match': tag})
        self.assertEqual(status, 200)
        self.assertNotEqual(head['ETag'], tag)
        self.assertEqual(json.loads(gzip.decompress(raw))['items'][0]['message'], 'open session: submitted 1 orders: buy 1 SPY')

    def test_desk_and_pulse_revalidate_only_while_their_measured_ages_hold(self):
        with patch.dict(scheduler.JOBS['account'], {'at': None, 'ok_at': None}):  # no beat: no liveness age is measured
            held = self.revalidate(('/api/desk', '/api/pulse'))
        for path, (tag, (status, _, raw)) in held.items():
            self.assertEqual((status, raw), (304, b''), path)  # a95f2152: 200, the response's own `at` moved
            self.assertTrue(tag.startswith('W/'), path)
        for path, (tag, (status, head, raw)) in self.revalidate(('/api/desk', '/api/pulse')).items():
            self.assertEqual(status, 200, path)  # the account job's age (bot.liveness.basis[].age_s) moved a second
            self.assertNotEqual(head['ETag'], tag, path)


if __name__ == '__main__':
    unittest.main()
