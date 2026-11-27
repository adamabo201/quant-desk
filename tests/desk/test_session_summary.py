"""``session_summary`` on /api/market_read (lab/desk/session_summary.py, terminal/service.market_read; #230, Astra's contract in
comment 5855853352).

Proves: the deterministic facts are never labelled AI and keep their own compute time and input statuses; the analyst
block is the retained brief with its own acceptance time and six-hour freshness (a stale brief stays stale next to a
fresh ideas post); a missing timestamp or receipt is null, never now; points keep their links to numbered sources;
lists and strings are bounded; no generated-at or next-run field exists; the response adds the projection without
changing the stored read the other consumers serve; and the playbook's
summary limit matches the validator's. Clocks are pinned; no network.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.analyst import documents as analyst
from lab.desk import regime, session_summary as ss

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 9, 24, 14, 0, tzinfo=timezone.utc)  # a Thursday, 10:00 New York: the regular session
STALE_AFTER = 600
CONTRACT = {'facts', 'analyst', 'observed_session', 'rates'}  # rates: additive (#122)
FACT_KEYS = {'source', 'headline', 'summary', 'computed_at', 'status', 'inputs', 'error'}
ANALYST_KEYS = {'source', 'model', 'headline', 'summary', 'points', 'sources', 'accepted_at', 'evidence_window', 'evidence_ids',
                'freshness', 'max_age_hours', 'applies_to_session'}
RECEIPT = {'evidence_ids': ['veto:v-1', 'forecast:analyst:0.4'], 'window': {'from': '2026-09-20', 'to': '2026-09-24'},
           'sample': {'n': 4, 'basis': 'vetoes scored'}, 'lesson': 'x', 'next': {'kind': 'no_change', 'detail': 'y'}}


def iso(t: datetime) -> str:
    return t.isoformat(timespec='seconds')


def brief(at: datetime | str | None = NOW - timedelta(hours=1), receipt=RECEIPT, **over) -> dict:
    """A stored brief as the inbox keeps it (validated, then stamped with ``at``)."""
    doc = analyst.validate('brief', {'headline': 'Analyst: credit leads the tape', 'sentiment': 'Mixed',
                                     'summary': 'Spreads widened; the trend sleeves hold.',
                                     'points': [{'title': 'Credit', 'detail': 'HYG under its average.', 'refs': [1, 2]},
                                                {'title': 'Book', 'detail': 'No new orders.', 'refs': [3]}],
                                     'sources': [{'n': 1, 'headline': 'Reuters', 'url': 'https://example.com/a'},
                                                 {'n': 2, 'headline': 'Plain', 'url': 'http://example.com/b'}]})
    doc.pop('at')
    if at is not None:
        doc['at'] = iso(at) if isinstance(at, datetime) else at
    if receipt is not None:
        doc['receipt'] = receipt
    return {**doc, **over}


def read(now: datetime = NOW, with_brief: dict | None = None) -> dict:
    """A market read built offline at ``now`` (the regime's own code), optionally with the fresh brief's prose."""
    return regime.build(inputs={}, brief=with_brief, now=now, offline=True)


def keys(x) -> set[str]:
    if isinstance(x, dict):
        return set(x) | set().union(*(keys(v) for v in x.values()))
    if isinstance(x, list):
        return set().union(*(keys(v) for v in x)) if x else set()
    return set()


class Facts(unittest.TestCase):
    def test_facts_are_the_deterministic_read_with_its_own_time_and_inputs_never_ai(self):
        r = read()
        out = ss.build(r, None, NOW + timedelta(seconds=30), STALE_AFTER)
        self.assertEqual(set(out), CONTRACT)
        f = out['facts']
        self.assertEqual(set(f), FACT_KEYS)
        self.assertEqual((f['source'], f['headline'], f['summary'], f['computed_at']),
                         ('data', r['today']['headline'], r['today']['summary'], iso(NOW)))
        self.assertEqual([i['source'] for i in f['inputs']], [s['name'] for s in r['sources']])
        # offline: nothing arrived, so nothing is ok; a source whose own read raised (CI has no data files) is an error
        self.assertTrue({i['status'] for i in f['inputs']} <= {'missing', 'error'}, f['inputs'])
        self.assertEqual(f['status'], 'missing')  # the regime score is missing
        self.assertIsNone(out['analyst'])
        self.assertNotIn('origin', out)

    def test_with_a_fresh_brief_in_the_read_the_facts_stay_the_data_text(self):
        r = read(with_brief=brief())
        self.assertEqual(r['today']['source'], 'analyst')  # the read's own today carries the analyst's prose
        f = ss.facts(r, NOW, STALE_AFTER)
        self.assertEqual((f['source'], f['headline'], f['summary']), ('data', r['today']['data_headline'], r['today']['data_summary']))
        self.assertNotIn('Analyst', f['headline'])
        self.assertNotIn('model', f)

    def test_status_is_the_worst_of_score_inputs_and_age(self):
        r = {'at': iso(NOW), 'today': {'headline': 'h', 'summary': 's', 'source': 'data'},
             'regime': {'metric': {'status': 'ok'}},
             'sources': [{'name': 'A', 'as_of': '2026-09-23', 'ok': True, 'error': None}]}
        self.assertEqual(ss.facts(r, NOW, STALE_AFTER)['status'], 'ok')
        failed = {**r, 'sources': r['sources'] + [{'name': 'CNN', 'as_of': None, 'ok': False, 'error': 'HTTPError: 418'}]}
        f = ss.facts(failed, NOW, STALE_AFTER)
        self.assertEqual((f['status'], f['inputs'][1]), ('partial', {'source': 'CNN', 'as_of': None, 'status': 'error', 'error': 'HTTPError: 418',
                                                          'freshness': None}))
        self.assertEqual(ss.facts(r, NOW + timedelta(seconds=STALE_AFTER + 1), STALE_AFTER)['status'], 'stale')  # refresh not landing
        self.assertEqual(ss.facts({**r, 'regime': {'metric': {'status': 'partial'}}}, NOW, STALE_AFTER)['status'], 'partial')
        err = ss.facts(r, NOW, STALE_AFTER, job_error='RuntimeError: ' + 'x' * 900)
        self.assertEqual((err['status'], len(err['error'])), ('ok', 300))  # the last good read, with the failed refresh beside it

    def test_no_read_is_missing_with_no_time(self):
        f = ss.facts(None, NOW, STALE_AFTER, job_error='boom')
        self.assertEqual(f, {'source': 'data', 'headline': None, 'summary': None, 'computed_at': None, 'status': 'missing',
                             'inputs': [], 'error': 'boom'})
        undated = ss.facts({'today': {'headline': 'h'}, 'sources': []}, NOW, STALE_AFTER)
        self.assertEqual((undated['computed_at'], undated['status']), (None, 'missing'))  # never now
        self.assertIsNone(ss.observed_session({'today': {}})['as_of'])

    def test_inputs_are_bounded_and_clipped(self):
        r = {'at': iso(NOW), 'today': {'headline': 'h' * 900, 'summary': 's' * 5000}, 'regime': {'metric': {'status': 'ok'}},
             'sources': [{'name': 'n' * 500, 'as_of': 'a' * 90, 'ok': True, 'error': None}] * 40}
        f = ss.facts(r, NOW, STALE_AFTER)
        self.assertEqual((len(f['inputs']), len(f['inputs'][0]['source']), len(f['inputs'][0]['as_of'])), (ss.INPUTS_MAX, 120, 40))
        self.assertEqual((len(f['headline']), len(f['summary'])), (300, 1200))


class Analyst(unittest.TestCase):
    def test_brief_block_keeps_its_own_time_receipt_and_citations(self):
        a = ss.analyst_brief(brief(), NOW)
        self.assertEqual(set(a), ANALYST_KEYS)
        self.assertEqual((a['source'], a['headline'], a['summary']), ('analyst', 'Analyst: credit leads the tape', 'Spreads widened; the trend sleeves hold.'))
        self.assertEqual((a['accepted_at'], a['freshness'], a['max_age_hours']), (iso(NOW - timedelta(hours=1)), 'fresh', 6))
        self.assertEqual(a['evidence_window'], {'from': '2026-09-20', 'to': '2026-09-24'})
        self.assertEqual(a['evidence_ids'], ['veto:v-1', 'forecast:analyst:0.4'])
        self.assertIsNone(a['applies_to_session'])  # accepted at 09:00 New York, before the open: none is inferred
        self.assertEqual(a['sources'], [{'n': 1, 'headline': 'Reuters', 'url': 'https://example.com/a', 'at': None, 'source': None},
                                        {'n': 2, 'headline': 'Plain', 'url': None, 'at': None, 'source': None}])  # https only, number kept
        self.assertEqual(a['points'], [{'title': 'Credit', 'detail': 'HYG under its average.', 'refs': [1, 2]},
                                       {'title': 'Book', 'detail': 'No new orders.', 'refs': [3]}])  # [3] has no source: kept visible
        self.assertIn(a['freshness'], ss.FRESHNESS)

    def test_each_source_serves_its_publish_time_and_outlet(self):
        # #2218: the page marks a cited story's outlet and age; the stored brief kept neither
        doc = brief(sources=[{'n': 1, 'headline': 'Fed holds', 'url': 'https://e.com/a', 'at': '2026-09-24T12:30:00Z',
                              'source': 'reuters'},
                             {'n': 2, 'headline': 'Garbled', 'url': None, 'at': 'yesterday', 'source': 's' * 300},
                             {'n': 3, 'headline': 'Desk', 'url': None}])
        a = ss.analyst_brief(doc, NOW)
        self.assertEqual([(s['at'], s['source']) for s in a['sources']],
                         [('2026-09-24T12:30:00+00:00', 'reuters'), (None, 's' * 80), (None, None)])

    def test_six_hour_policy_is_the_briefs_own(self):
        self.assertEqual(ss.analyst_brief(brief(NOW - timedelta(hours=6)), NOW)['freshness'], 'fresh')  # inclusive, as analyst.load
        self.assertEqual(ss.analyst_brief(brief(NOW - timedelta(hours=6, seconds=1)), NOW)['freshness'], 'stale')
        stale = ss.analyst_brief(brief(NOW - timedelta(days=3)), NOW)
        self.assertEqual((stale['freshness'], stale['accepted_at']), ('stale', iso(NOW - timedelta(days=3))))  # retained, labelled

    def test_a_brief_written_in_the_session_reads_pre_close_once_it_has_closed(self):
        # critic round 1, rank 20: the 2026-10-07 brief, accepted 18:43Z (14:43 New York, regular hours), was served
        # 'fresh' with applies_to_session null at 16:28 New York, beside facts whose observed_session.state was 'after'
        ny = lambda h, mi=0: datetime(2026, 10, 7, h, mi, tzinfo=regime.NY)
        doc = brief(ny(14, 43))
        during = ss.analyst_brief(doc, ny(15, 30))
        self.assertEqual((during['freshness'], during['applies_to_session']), ('fresh', '2026-10-07'))
        for now, state in ((ny(16, 28), 'after'), (ny(20, 30), 'closed')):  # 'closed' from 20:00 New York, still within six hours
            with self.subTest(state=state):
                self.assertEqual(ss.observed_session({'at': iso(now.astimezone(timezone.utc))})['state'], state)
                a = ss.analyst_brief(doc, now)
                self.assertEqual((a['freshness'], a['applies_to_session'], a['accepted_at']),
                                 ('pre_close', '2026-10-07', iso(ny(14, 43).astimezone(timezone.utc))))
                self.assertIn(a['freshness'], ss.FRESHNESS)
        self.assertEqual(ss.analyst_brief(doc, ny(20, 44))['freshness'], 'stale')  # past six hours: stale, as before
        # served beside the read's facts: the read observed after the close, the brief written before it
        out = ss.build(read(ny(16, 28).astimezone(timezone.utc)), doc, ny(16, 28), STALE_AFTER)
        self.assertEqual((out['observed_session']['state'], out['analyst']['freshness']), ('after', 'pre_close'))
        # an early close (13:00 New York on 2026-11-27) ends the session sooner
        early = lambda h, mi=0: datetime(2026, 11, 27, h, mi, tzinfo=regime.NY)
        self.assertEqual(ss.analyst_brief(brief(early(12)), early(13, 30))['freshness'], 'pre_close')
        self.assertEqual(ss.analyst_brief(brief(early(12)), early(12, 30))['freshness'], 'fresh')
        # a brief accepted outside regular hours names no session and keeps the six-hour rule alone
        late = ss.analyst_brief(brief(ny(17)), ny(20, 30))
        self.assertEqual((late['freshness'], late['applies_to_session']), ('fresh', None))

    def test_the_read_stops_serving_a_pre_close_brief_as_the_current_briefing(self):
        # review of #685: at 16:28 New York the read still put the 14:43 brief's intraday prose in today.headline
        # (source 'analyst', with analyst_at only) while session_summary said 'pre_close' for the same brief
        ny = lambda h, mi=0: datetime(2026, 10, 7, h, mi, tzinfo=regime.NY)
        doc = brief(ny(14, 43))
        during = read(ny(15, 30).astimezone(timezone.utc), doc)['today']
        self.assertEqual((during['source'], during['headline'], during['analyst_freshness'], during['analyst_applies_to_session']),
                         ('analyst', doc['headline'], 'fresh', '2026-10-07'))
        for h, mi in ((16, 28), (20, 30)):
            with self.subTest(at=f'{h}:{mi:02d}'):
                now = ny(h, mi).astimezone(timezone.utc)
                data, after = read(now)['today'], read(now, doc)['today']
                self.assertEqual((after['source'], after['headline'], after['summary']), ('data', data['headline'], data['summary']))
                self.assertNotIn('data_headline', after)
                self.assertEqual((after['analyst_at'], after['analyst_freshness'], after['analyst_applies_to_session']),
                                 (doc['at'], 'pre_close', '2026-10-07'))
                self.assertEqual(after['analyst_freshness'], ss.analyst_brief(doc, now)['freshness'])  # one judgement
                self.assertEqual(ss.facts(read(now, doc), now, STALE_AFTER)['headline'], data['headline'])
        # a stale brief, or one whose time is not trusted, does not stand in for the data either
        for at, fresh in ((ny(8), 'stale'), (iso(ny(23)), 'unknown')):
            with self.subTest(fresh=fresh):
                t = read(ny(15, 30).astimezone(timezone.utc), brief(at))['today']
                self.assertEqual((t['source'], t['analyst_freshness'], t['analyst_applies_to_session']), ('data', fresh, None))
        # an after-hours brief keeps the six-hour rule alone: still the briefing at 20:30
        late = read(ny(20, 30).astimezone(timezone.utc), brief(ny(17)))['today']
        self.assertEqual((late['source'], late['analyst_freshness'], late['analyst_applies_to_session']), ('analyst', 'fresh', None))

    def test_missing_or_bad_time_is_unknown_never_now(self):
        for at in (None, '', 'yesterday', iso(NOW + timedelta(hours=2))):
            with self.subTest(at=at):
                a = ss.analyst_brief(brief(at), NOW)
                self.assertEqual(a['freshness'], 'unknown')
                self.assertIsNone(a['applies_to_session'])  # an untrusted time names no session (12:00 New York included)
                if at != iso(NOW + timedelta(hours=2)):
                    self.assertIsNone(a['accepted_at'])

    def test_missing_receipt_is_unknown_and_an_empty_one_is_empty(self):
        a = ss.analyst_brief(brief(receipt=None, receipt_missing=True), NOW)
        self.assertEqual((a['evidence_ids'], a['evidence_window']), (None, None))
        empty = ss.analyst_brief(brief(receipt={**RECEIPT, 'evidence_ids': [], 'next': {'kind': 'unavailable', 'detail': 'none'}}), NOW)
        self.assertEqual(empty['evidence_ids'], [])

    def test_no_brief_or_not_an_analyst_brief_is_null(self):
        for doc in (None, {}, {'source': 'data', 'headline': 'x', 'at': iso(NOW)}, {'source': 'analyst', 'headline': '  '}):
            self.assertIsNone(ss.analyst_brief(doc, NOW))

    def test_bounded(self):
        doc = brief(headline='h' * 900, summary='s' * 5000,
                    points=[{'title': 't' * 900, 'detail': 'd' * 5000, 'refs': list(range(1, 40))}] * 20,
                    sources=[{'n': n, 'headline': 'x' * 900, 'url': 'https://e.com/' + 'u' * 900} for n in range(1, 60)],
                    receipt={**RECEIPT, 'evidence_ids': [f'veto:{"v" * 300}{i}' for i in range(50)]})
        a = ss.analyst_brief(doc, NOW)
        self.assertEqual((len(a['headline']), len(a['summary'])), (300, 1200))
        self.assertEqual((len(a['points']), len(a['points'][0]['refs']), len(a['points'][0]['title']), len(a['points'][0]['detail'])),
                         (ss.POINTS_MAX, ss.REFS_MAX, 300, 1200))
        self.assertEqual((len(a['sources']), len(a['sources'][0]['headline']), len(a['sources'][0]['url'])), (ss.SOURCES_MAX, 300, 500))
        self.assertEqual((len(a['evidence_ids']), len(a['evidence_ids'][0])), (ss.EVIDENCE_IDS_MAX, 128))
        self.assertLess(len(json.dumps(ss.build(read(), doc, NOW, STALE_AFTER))), 60_000)

    def test_no_generated_at_or_next_run_promise(self):
        out = ss.build(read(with_brief=brief()), brief(), NOW, STALE_AFTER)
        self.assertFalse({k for k in keys(out) if 'generated' in k or 'next' in k}, keys(out))


class ObservedSession(unittest.TestCase):
    def test_state_follows_the_facts_compute_time_and_the_nyse_calendar(self):
        cases = {datetime(2026, 9, 24, 14, 0): ('2026-09-24', 'open'),
                 datetime(2026, 9, 24, 13, 29): ('2026-09-24', 'pre'),
                 datetime(2026, 9, 24, 13, 30): ('2026-09-24', 'open'),
                 datetime(2026, 9, 24, 20, 0): ('2026-09-24', 'after'),
                 datetime(2026, 9, 25, 0, 0): ('2026-09-24', 'closed'),  # 20:00 New York
                 datetime(2026, 9, 25, 2, 0): ('2026-09-24', 'closed'),
                 datetime(2026, 9, 26, 15, 0): ('2026-09-26', 'closed'),  # Saturday
                 datetime(2026, 11, 26, 15, 0): ('2026-11-26', 'holiday'),  # Thanksgiving
                 datetime(2026, 11, 27, 17, 59): ('2026-11-27', 'open'),  # early close at 13:00 New York (EST)
                 datetime(2026, 11, 27, 18, 0): ('2026-11-27', 'after'),
                 datetime(2028, 3, 1, 15, 0): ('2028-03-01', None)}  # beyond the calendar: state unknown
        for t, (day, state) in cases.items():
            with self.subTest(t=t):
                at = iso(t.replace(tzinfo=timezone.utc))
                self.assertEqual(ss.observed_session({'at': at}), {'market': 'NYSE', 'date': day, 'state': state, 'as_of': at})

    def test_no_compute_time_is_all_null(self):
        for r in (None, {}, {'at': 'soon'}):
            self.assertEqual(ss.observed_session(r), {'market': 'NYSE', 'date': None, 'state': None, 'as_of': None})


class FrozenClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


class Service(unittest.TestCase):
    """terminal/service.market_read: the projection is added to the response only; the stored read is untouched."""

    def setUp(self):
        if str(ROOT / 'terminal') not in sys.path:
            sys.path.insert(0, str(ROOT / 'terminal'))
        import service
        import view_now
        self.service = service
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.read = read(NOW - timedelta(minutes=2))
        job = service.JOBS['market_read']
        saved = dict(job)
        self.addCleanup(lambda: (job.clear(), job.update(saved)))
        job.update(value=self.read, at=iso(NOW - timedelta(minutes=2)), error=None)
        for p in (patch.object(analyst, 'STATE', self.state), patch.object(service, 'datetime', FrozenClock),
                  patch.object(view_now, 'datetime', FrozenClock)):  # the readers moved there keep the same clock (#3390)
            p.start()
            self.addCleanup(p.stop)

    def write(self, kind, doc):
        (self.state / f'{kind}.json').write_text(json.dumps(doc))

    def test_response_adds_the_projection_and_leaves_the_stored_read_alone(self):
        before = json.dumps(self.read, sort_keys=True)
        body = self.service.market_read()
        self.assertEqual(set(body['session_summary']), CONTRACT)
        self.assertEqual({k: v for k, v in body.items() if k != 'session_summary'}, self.read)
        self.assertNotIn('session_summary', self.service.JOBS['market_read']['value'])  # /api/desk, /api/pulse, snapshot
        self.assertEqual(json.dumps(self.service.JOBS['market_read']['value'], sort_keys=True), before)
        s = body['session_summary']
        self.assertEqual((s['facts']['computed_at'], s['analyst']), (iso(NOW - timedelta(minutes=2)), None))
        self.assertEqual(s['observed_session'], {'market': 'NYSE', 'date': '2026-09-24', 'state': 'open', 'as_of': iso(NOW - timedelta(minutes=2))})

    def test_a_stale_brief_next_to_a_fresh_ideas_post_stays_stale(self):
        self.write('brief', brief(NOW - timedelta(hours=9)))
        self.write('ideas', {'at': iso(NOW - timedelta(minutes=5)), 'summary': 'fresh', 'items': [], 'vetoed': []})
        a = self.service.market_read()['session_summary']['analyst']
        self.assertEqual((a['freshness'], a['accepted_at']), ('stale', iso(NOW - timedelta(hours=9))))
        self.assertEqual(set(self.service._analyst_docs()), {'ideas', 'reviews', 'learning', 'runs', 'shadow'})  # /api/desk's analyst block, shadow ideas added by ADR 0033

    def test_the_frozen_clock_reaches_the_moved_readers(self):
        # overnight_move, handed no time, reads the clock of terminal/view_now.py: on the frozen clock a reading five
        # minutes old is fresh; on the real one it is years stale.
        block = {'as_of': iso(NOW - timedelta(minutes=5)), 'symbols': {'QQQ': {'overnight_gap_bp': 12.0}}}
        self.assertIs(self.service.overnight_move('QQQ', 'buy', block)['stale'], False)


class StaticModule(unittest.TestCase):
    """Handler.FILES lists Astra's session-summary.js and asset-identities.js: served as JavaScript when it exists, a 404 (not a dropped
    connection) until it ships. The module itself is Astra's; this test writes a stand-in in a temporary directory."""

    def setUp(self):
        if str(ROOT / 'terminal') not in sys.path:
            sys.path.insert(0, str(ROOT / 'terminal'))
        import service
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.static = Path(tmp.name)
        for p in (patch.object(service, 'STATIC', self.static), patch.object(service, 'DEV', True),
                  patch.object(service, 'LIFECYCLE', None)):
            p.start()
            self.addCleanup(p.stop)
        server = service.ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f'http://127.0.0.1:{server.server_address[1]}'

    def get(self, name='session-summary.js'):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f'{self.base}/{name}', timeout=5) as r:
                return r.status, r.headers.get('Content-Type'), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get('Content-Type'), e.read()

    def test_served_with_the_js_type_when_present_and_404_when_not(self):
        for name in ('session-summary.js', 'asset-identities.js'):
            with self.subTest(name=name):
                self.assertEqual(self.get(name)[0], 404)
                (self.static / name).write_text('export const x = 1;\n')
                self.assertEqual(self.get(name), (200, 'text/javascript', b'export const x = 1;\n'))


class Playbook(unittest.TestCase):
    def test_the_playbook_states_the_validators_summary_limit(self):
        text = (ROOT / 'docs' / 'product' / 'analyst-playbook.md').read_text()
        limits = [int(a or b) for a, b in re.findall(r"brief's `summary`[^.]*?(?:≤|<=)\s*(\d+)|`summary` (?:≤|<=)\s*(\d+)", text)]
        self.assertTrue(limits)
        self.assertEqual(set(limits), {analyst.SUMMARY_MAX})


if __name__ == '__main__':
    unittest.main()
