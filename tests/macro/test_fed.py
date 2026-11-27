"""Fed speak and the FOMC clock (lab.macro.fed): the Board's calendar and the blackout. No network."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.macro import fed

NOW = datetime(2026, 10, 14, 20, 0, tzinfo=timezone.utc)
EVENTS = {'events': [
    {'title': 'Speech - Governor Christopher J. Waller', 'description': 'Economic Outlook', 'month': '2026-10',
     'days': '8', 'time': '4:30 a.m.', 'type': 'Speeches', 'location': 'At the Istanbul Economic Forum'},
    {'title': 'Discussion - Chairman Kevin Warsh', 'description': 'Conversation with the IMF', 'month': '2026-10',
     'days': '15', 'time': '11:30 p.m.', 'type': 'Speeches', 'location': 'At a Fireside Chat, Bangkok', 'live': 'https://v'},
    {'title': 'Speech - Vice Chair for Supervision Michelle W. Bowman', 'description': 'Supervision and Regulation',
     'month': '2026-10', 'days': '16', 'time': '10:00 a.m.', 'type': 'Speeches', 'location': 'At a summit'},
    {'title': 'Testimony - Chairman Kevin Warsh', 'description': 'Semiannual report', 'month': '2026-12', 'days': '2',
     'time': '10:00 a.m.', 'type': 'Testimony'},  # beyond the window
    {'title': 'Retail sales', 'month': '2026-10', 'days': '15', 'time': '8:30 a.m.', 'type': 'Stat'},
]}


class Fed(unittest.TestCase):
    def test_speakers_in_the_window_with_utc_times(self):
        r = fed.read(lambda url: json.dumps(EVENTS), now=NOW)
        json.dumps(r)
        sp = r['speakers']
        self.assertEqual(sp['status'], 'ok')
        self.assertEqual([x['who'] for x in sp['recent']], ['Governor Christopher J. Waller'])
        self.assertEqual(sp['recent'][0]['at'], '2026-10-08T08:30+00:00')  # 4:30 a.m. ET in October
        self.assertEqual([x['at'] for x in sp['upcoming']], ['2026-10-16T03:30+00:00', '2026-10-16T14:00+00:00'])
        self.assertEqual([x['policy'] for x in sp['upcoming']], [True, False])  # the Chair on any topic; supervision is not
        self.assertEqual(sp['upcoming'][0]['where'], 'a Fireside Chat, Bangkok')

    def test_the_fomc_clock_and_its_blackout(self):
        f = fed.fomc(NOW)
        self.assertEqual((f['meeting_starts'], f['blackout_from'], f['blackout_through']), ('2026-10-27', '2026-10-17', '2026-10-29'))
        self.assertEqual((f['statement_at'], f['in_blackout'], f['days_to_statement']), ('2026-10-28T18:00+00:00', False, 14))
        self.assertTrue(fed.fomc(datetime(2026, 10, 29, 15, tzinfo=timezone.utc))['in_blackout'])  # the day after
        self.assertEqual(fed.fomc(datetime(2026, 10, 30, 15, tzinfo=timezone.utc))['meeting'], 'Meeting of December 8-9')

    def test_a_failed_calendar_keeps_the_clock_and_the_brief_reads_it(self):
        def down(url):
            raise OSError('down')
        r = fed.read(down, now=NOW)
        self.assertEqual(r['speakers']['status'], 'error')
        self.assertEqual(fed.brief_text(r), ['FOMC Meeting of October 27-28: statement 2026-10-28 14:00 ET, blackout from 2026-10-17'])
        ok = fed.read(lambda url: json.dumps(EVENTS), now=NOW)
        self.assertEqual(fed.brief_text(ok)[1], 'Chairman Kevin Warsh: discussion on Conversation with the IMF at 2026-10-16 03:30 UTC')
        from lab.desk import brief
        self.assertEqual(brief.facts({}, {}, {}, [], [], fed_read=ok)['fed'], fed.brief_text(ok))
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(fed, 'read', side_effect=AssertionError('read')):
            self.assertEqual(brief.facts({}, {}, {}, [], [])['fed'], [])

    def test_the_market_implied_path_nearest_meeting_first(self):
        def market(event, suffix, title, bid, ask):
            return {'ticker': f'{event}-{suffix}', 'yes_sub_title': title, 'yes_bid_dollars': bid,
                    'yes_ask_dollars': ask, 'close_time': CLOSE[event]}
        CLOSE = {'KXFEDDECISION-26DEC': '2026-12-09T18:59:00Z', 'KXFEDDECISION-26OCT': '2026-10-28T17:59:00Z'}
        books = {'KXFEDDECISION-26DEC': [market('KXFEDDECISION-26DEC', 'H0', 'Fed maintains rate', '0.25', '0.26'),
                                         market('KXFEDDECISION-26DEC', 'H25', 'Hike 25bps', '0.71', '0.72'),
                                         market('KXFEDDECISION-26DEC', 'C25', 'Cut 25bps', '0.01', '0.02'),
                                         market('KXFEDDECISION-26DEC', 'X9', 'Unknown', '0.5', '0.6')],  # not a side
                 'KXFEDDECISION-26OCT': [market('KXFEDDECISION-26OCT', 'H0', 'Fed maintains rate', '0.93', '0.94'),
                                         market('KXFEDDECISION-26OCT', 'H25', 'Hike 25bps', '0.05', '0.06'),
                                         market('KXFEDDECISION-26OCT', 'C26', 'Cut >25bps', '0', '0.01')]}
        urls = []

        def get(url):
            urls.append(url)
            if '/events?' in url:
                return {'events': [{'event_ticker': e, 'title': f'Fed decision in {m} 2026?'}
                                   for e, m in (('KXFEDDECISION-26DEC', 'Dec'), ('KXFEDDECISION-26OCT', 'Oct'))]}
            return {'markets': books[url.split('event_ticker=')[1].split('&')[0]]}
        r = fed.read(lambda url: json.dumps(EVENTS), now=NOW, kalshi=get)
        json.dumps(r)
        self.assertIn('series_ticker=KXFEDDECISION&status=open', urls[0])
        self.assertEqual([m['event'] for m in r['implied_path']], ['KXFEDDECISION-26OCT', 'KXFEDDECISION-26DEC'])
        oct_ = r['implied']
        self.assertEqual((oct_['hold'], oct_['cut'], oct_['hike']), (0.94, 0.005, 0.055))  # mids over their sum (0.995)
        self.assertEqual((oct_['meeting'], oct_['close_at'], oct_['as_of']),
                         ('Fed decision in Oct 2026?', '2026-10-28T17:59:00Z', '2026-10-14T20:00:00Z'))
        self.assertTrue(oct_['source'].startswith('Kalshi KXFEDDECISION'))
        dec = r['implied_path'][1]
        self.assertEqual([o['side'] for o in dec['outcomes']], ['hold', 'hike', 'cut'])
        self.assertAlmostEqual(dec['hold'] + dec['cut'] + dec['hike'], 1.0, places=2)
        self.assertEqual(fed.brief_text(r)[1:3], [
            'Kalshi prices the Oct 2026 meeting: hold 94%, cut <1%, hike 6% (as of 2026-10-14 20:00 UTC)',
            'Kalshi prices the Dec 2026 meeting: hold 26%, cut 2%, hike 73% (as of 2026-10-14 20:00 UTC)'])

    def test_no_kalshi_read_without_the_served_process_and_a_failed_one_is_null(self):
        r = fed.read(lambda url: json.dumps(EVENTS), now=NOW)  # tests and CI never touch Kalshi
        self.assertEqual((r['implied'], r['implied_path']), (None, []))

        def limited(url):
            raise OSError('429')
        r = fed.read(lambda url: json.dumps(EVENTS), now=NOW, kalshi=limited)
        self.assertEqual((r['implied'], r['implied_path']), (None, []))
        self.assertEqual(len(fed.brief_text(r)), 2)  # the clock and the Chair's remark, no odds line
        self.assertIsNone(fed.meeting_odds({'title': 't'}, [{'ticker': 'E-H0'}], 'now'))  # an empty book

    def test_a_warm_cache_read_in_the_served_process_returns(self):
        # 2026-10-23: the warm-cache return held _LOCK while path() took it again, and every served read after the
        # first within TTL hung for good; a stub Kalshi stands in for the served process's reader
        import threading
        calls = []

        def kalshi(url):
            calls.append(url)
            return {'events': []}
        with patch.dict(fed._CACHE, clear=True), patch.object(fed, 'enabled', return_value=True), \
                patch.object(fed, '_kalshi_get', kalshi), patch.object(fed, '_get', lambda url: json.dumps(EVENTS)):
            first = fed.read(now=NOW)
            self.assertEqual((first['speakers']['status'], first['implied_path'], len(calls)), ('ok', [], 1))
            done = []
            t = threading.Thread(target=lambda: done.append(fed.read(now=NOW)), daemon=True)
            t.start()
            t.join(5)
            self.assertTrue(done, 'the second read (warm fed cache, warm implied cache) hung on _LOCK')
            self.assertEqual((done[0]['speakers'], done[0]['implied_path'], len(calls)), (first['speakers'], [], 1))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(fed, 'read', return_value={'fomc': None}):
            self.assertEqual(marketdata.handle('/api/fed', ''), (200, {'fomc': None}))


if __name__ == '__main__':
    unittest.main()
