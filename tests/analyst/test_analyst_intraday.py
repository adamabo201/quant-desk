"""W6b: the desk analyst's same-day ideas (``horizon: 'intraday'``; AGENTS.md, user decision 2026-09-28). Validation only:
each idea is bound to its post's New York session from lab/calendars/nyse.py and refused on a weekend, a holiday, an
uncovered year or at/after the entry cutoff (the close less 90 minutes, so 13:00 early closes cut off at 11:30 ET); the
stop is 0.5-5%, at most 3 per post, long or short; and the multi-day ideas and lab.trading.live's AI sleeve are unchanged."""
import math
import os
import re
import tempfile
import time
import tomllib
import unittest
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from lab.analyst import documents as analyst
from lab.data.loaders import ROOT
from tests.analyst.test_analyst import IDEA, KALSHI, Broker, analyst_clock

SAME_DAY = {'venue': 'alpaca', 'horizon': 'intraday', 'id': 'tsla-d1', 'symbol': 'TSLA', 'side': 'short', 'stop_pct': 1.5,
            'target_pct': 3, 'conviction': 0.6, 'thesis': 'Recall of 400k vehicles announced at 08:00 ET, not yet in the price',
            'bear_case': 'Recalls are often software fixes and the stock has shrugged off the last three within a day',
            'risk_check': {'verdict': 'approve', 'reason': 'stop over half a daily ATR; no release before the flatten'},
            'invalidation': 'reclaims the opening print', 'sources': ['https://example.com/recall']}
UNAVAILABLE = {'evidence_ids': [], 'window': {'from': '2026-09-28', 'to': '2026-10-02'},
               'sample': {'n': 0, 'basis': 'none'}, 'lesson': 'no new evidence since the last receipt',
               'next': {'kind': 'unavailable', 'detail': 'no veto, retro or version record since the last receipt'}}


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def same_day(n=1, **change):
    symbols = ('TSLA', 'NVDA', 'AAPL', 'MSFT', 'AMD')
    return [{**SAME_DAY, 'id': f'd{k}', 'symbol': symbols[k], **change} for k in range(n)]


def post(items, at):
    return analyst.validate('ideas', {'items': items}, now=at)


class Session(unittest.TestCase):
    def test_a_normal_day_binds_the_idea_to_its_new_york_session(self):
        doc = post(same_day(), utc(2026, 10, 5, 15, 0))  # Monday 11:00 EDT
        idea = doc['intraday'][0]
        self.assertEqual((idea['horizon'], idea['session_date'], idea['session_close'], idea['entry_cutoff'], idea['flatten_by']),
                         ('intraday', '2026-10-05', '2026-10-05T16:00:00-04:00', '2026-10-05T14:30:00-04:00',
                          '2026-10-05T15:50:00-04:00'))
        self.assertNotIn('horizon_days', idea)
        self.assertEqual((doc['items'], doc['vetoed'], doc['intraday_vetoed']), ([], [], []))
        self.assertEqual(doc['at'], '2026-10-05T15:00:00+00:00')  # UTC like every other stamp

    def test_cutoff_edges_on_a_normal_day(self):
        for at, ok in ((utc(2026, 10, 5, 8, 0), True),        # 04:00 EDT, pre-market: booked from the open
                       (utc(2026, 10, 5, 18, 29, 59), True),  # 14:29:59 EDT
                       (utc(2026, 10, 5, 18, 30), False),     # 14:30:00 EDT: at the cutoff
                       (utc(2026, 10, 5, 18, 30, 1), False),
                       (utc(2026, 10, 5, 20, 30), False),     # 16:30 EDT, after the close
                       (utc(2026, 10, 6, 2, 0), False)):      # 22:00 EDT on the 5th: never bound to the 6th
            with self.subTest(at=at):
                if ok:
                    self.assertEqual(post(same_day(), at)['intraday'][0]['session_date'], '2026-10-05')
                else:
                    with self.assertRaisesRegex(ValueError, r'at or after the entry cutoff 14:30 ET \(the 16:00 close less 90'):
                        post(same_day(), at)

    def test_after_new_york_midnight_the_idea_belongs_to_the_new_day(self):
        self.assertEqual(post(same_day(), utc(2026, 10, 6, 4, 30))['intraday'][0]['session_date'], '2026-10-06')  # 00:30 EDT

    def test_an_early_close_gives_an_earlier_cutoff_and_flatten(self):
        for day, offset, utc_hour in ((utc(2026, 11, 27), '-05:00', 16), (utc(2026, 12, 24), '-05:00', 16),
                                      (utc(2025, 7, 3), '-04:00', 15)):  # 13:00 closes, winter and summer
            with self.subTest(day=day.date()):
                cutoff = day.replace(hour=utc_hour, minute=30)  # 11:30 New York
                idea = post(same_day(), cutoff - timedelta(seconds=1))['intraday'][0]
                d = day.date().isoformat()
                self.assertEqual((idea['session_close'], idea['entry_cutoff'], idea['flatten_by']),
                                 (f'{d}T13:00:00{offset}', f'{d}T11:30:00{offset}', f'{d}T12:50:00{offset}'))
                with self.assertRaisesRegex(ValueError, r'entry cutoff 11:30 ET \(the 13:00 close'):
                    post(same_day(), cutoff)
        # 12:00 ET on a normal day is fine; on the early close it is past the cutoff.
        post(same_day(), utc(2026, 11, 30, 17, 0))
        with self.assertRaises(ValueError):
            post(same_day(), utc(2026, 11, 27, 17, 0))

    def test_the_cutoff_follows_new_york_across_the_dst_change(self):
        post(same_day(), utc(2026, 11, 2, 18, 30))  # 13:30 EST: the 18:30 UTC run is open again in winter
        post(same_day(), utc(2026, 11, 2, 19, 29, 59))
        with self.assertRaisesRegex(ValueError, 'entry cutoff 14:30 ET'):
            post(same_day(), utc(2026, 11, 2, 19, 30))

    def test_no_entry_on_a_holiday_a_weekend_or_an_unknown_session(self):
        for at, why in ((utc(2026, 11, 26, 15), r'no NYSE session on 2026-11-26.*holiday'),
                        (utc(2026, 7, 3, 15), r'no NYSE session on 2026-07-03.*holiday'),  # Independence Day observed
                        (utc(2026, 10, 3, 15), r'no NYSE session on 2026-10-03.*weekend'),
                        (utc(2026, 10, 4, 15), 'weekend'),
                        (utc(2028, 3, 1, 15), r'does not cover 2028.*unknown'),
                        (utc(2024, 12, 2, 15), r'does not cover 2024.*unknown')):
            with self.subTest(at=at):
                with self.assertRaisesRegex(ValueError, why):
                    post(same_day(), at)
                # the multi-day ideas of the same post would have been fine: only the same-day one is bound to a session
                self.assertEqual([i['id'] for i in post([IDEA, KALSHI], at)['items']], ['nvda-1', 'cpi'])

    def test_a_calendar_that_stops_short_refuses_the_uncovered_year(self):
        with patch.object(analyst.nyse_calendar, 'LAST_YEAR', 2026):
            with self.assertRaisesRegex(ValueError, 'does not cover 2027'):
                post(same_day(), utc(2027, 3, 2, 15))
            post(same_day(), utc(2026, 12, 1, 15))


class PlainDateDeadlines(unittest.TestCase):
    """#541 (W6c prerequisite): ``intraday_deadlines`` takes a New York session date. A ``datetime`` or a pandas
    ``Timestamp`` is a ``date`` subclass whose ``isoformat()`` carries the time, so the holiday and early-close lookups
    missed it: Thanksgiving got a 16:00 session and the 13:00 early close of 2026-11-27 a 15:50 flatten, after the close.
    Anything but a plain date is a TypeError instead."""

    def test_a_plain_date_gives_the_documented_deadlines(self):
        for d, want in ((date(2026, 10, 5), ('16:00', '14:30', '15:50')),   # a normal day: flatten capped at 15:50
                        (date(2026, 11, 27), ('13:00', '11:30', '12:50')),  # early close: close less 90 and less 10 minutes
                        (date(2026, 12, 24), ('13:00', '11:30', '12:50'))):
            with self.subTest(d=d):
                close, cutoff, flatten = analyst.intraday_deadlines(d)
                self.assertEqual(tuple(f'{t:%H:%M}' for t in (close, cutoff, flatten)), want)
                self.assertTrue(all(t.date() == d and t.tzinfo is analyst.NY for t in (close, cutoff, flatten)))

    def test_thanksgiving_has_no_session_for_a_plain_date(self):
        with self.assertRaisesRegex(ValueError, r'no NYSE session on 2026-11-26.*holiday'):
            analyst.intraday_deadlines(date(2026, 11, 26))

    def test_a_datetime_a_timestamp_or_anything_else_is_refused(self):
        ny = analyst.NY
        for bad in (datetime(2026, 11, 26, 12, 0), datetime(2026, 11, 27, 9, 30, tzinfo=ny),  # Thanksgiving; the early close
                    datetime(2026, 11, 27), datetime(2026, 10, 5, 9, 30, tzinfo=timezone.utc),
                    pd.Timestamp('2026-11-26'), pd.Timestamp('2026-11-27'), pd.Timestamp('2026-11-27 09:30', tz=ny),
                    '2026-11-27', None, 20261127, pd.NaT):
            with self.subTest(bad=repr(bad)):
                with self.assertRaisesRegex(TypeError, 'plain datetime.date'):
                    analyst.intraday_deadlines(bad)

    def test_the_post_path_hands_it_a_plain_date(self):
        # ``intraday_session`` derives the date from the aware post time (``.date()``), so the inbox is unchanged.
        session = analyst.intraday_session(utc(2026, 11, 27, 16, 29, 59))  # 11:29:59 EST on the early close
        self.assertEqual((session['close'], session['entry_cutoff'], session['flatten_by']),
                         ('2026-11-27T13:00:00-05:00', '2026-11-27T11:30:00-05:00', '2026-11-27T12:50:00-05:00'))
        with self.assertRaisesRegex(ValueError, 'entry cutoff 11:30 ET'):
            analyst.intraday_session(utc(2026, 11, 27, 16, 30))

class AwareNow(unittest.TestCase):
    """#541 (W6c prerequisite): a naive ``now`` was read in the host's time zone, so on a UTC+3 Mac 15:00 meant as New
    York time (after the 14:30 cutoff) became 12:00 UTC, 08:00 EDT, and was accepted."""

    @staticmethod
    def host_zone(name):
        class Zone:
            def __enter__(self):
                self.old = os.environ.get('TZ')
                os.environ['TZ'] = name
                time.tzset()

            def __exit__(self, *exc):
                if self.old is None:
                    os.environ.pop('TZ', None)
                else:
                    os.environ['TZ'] = self.old
                time.tzset()
        return Zone()

    def test_a_naive_now_is_refused_whatever_the_host_zone(self):
        naive = datetime(2026, 10, 5, 15, 0)  # meant as New York time: after the 14:30 ET cutoff
        for zone in ('UTC', 'Europe/Moscow', 'America/New_York'):  # Moscow is UTC+3 all year
            with self.subTest(zone=zone), self.host_zone(zone):
                with self.assertRaisesRegex(ValueError, 'now must be a timezone-aware datetime'):
                    post(same_day(), naive)

    def test_a_naive_now_is_refused_for_every_kind_and_a_receipted_post(self):
        naive = datetime(2026, 10, 5, 11, 0)
        for kind, body in (('ideas', {'items': [IDEA]}), ('ideas', {'items': [IDEA], 'receipt': UNAVAILABLE}),
                           ('reviews', {'items': []}), ('brief', {'headline': 'h', 'sentiment': 'Mixed', 'points': []})):
            with self.subTest(kind=kind, receipt='receipt' in body):
                with self.assertRaisesRegex(ValueError, 'now must be a timezone-aware datetime'):
                    analyst.validate(kind, body, now=naive)

    def test_anything_but_a_datetime_is_refused_too(self):
        for bad in ('2026-10-05T15:00:00+00:00', 1790000000, date(2026, 10, 5)):
            with self.subTest(bad=repr(bad)):
                with self.assertRaisesRegex(ValueError, 'now must be a timezone-aware datetime'):
                    post(same_day(), bad)

    def test_the_guard_holds_while_the_analyst_clock_is_frozen(self):
        # ``analyst_clock`` swaps lab.analyst.documents's ``datetime`` for a subclass: real datetimes are not its instances, so the
        # check must not be an isinstance test (the aware ones below are accepted, the naive one still refused).
        clock = analyst_clock(self, utc(2026, 10, 5, 15, 0))
        with clock:
            self.assertEqual(post(same_day(), utc(2026, 10, 5, 15, 0))['intraday'][0]['session_date'], '2026-10-05')
            with self.assertRaisesRegex(ValueError, 'now must be a timezone-aware datetime'):
                post(same_day(), datetime.combine(date(2026, 10, 5), dtime(11, 0)))

    def test_an_aware_now_in_any_zone_is_unchanged(self):
        ny = analyst.NY
        for at in (utc(2026, 10, 5, 15, 0), datetime(2026, 10, 5, 11, 0, tzinfo=ny),
                   datetime(2026, 10, 5, 18, 0, tzinfo=timezone(timedelta(hours=3))), pd.Timestamp('2026-10-05 15:00', tz='UTC')):
            with self.subTest(at=repr(at)):
                doc = post(same_day(), at)
                self.assertEqual((doc['at'], doc['intraday'][0]['session_date']), ('2026-10-05T15:00:00+00:00', '2026-10-05'))
        with self.assertRaisesRegex(ValueError, 'entry cutoff 14:30 ET'):
            post(same_day(), datetime(2026, 10, 5, 15, 0, tzinfo=ny))  # the same 15:00, said to be New York: refused


class Contract(unittest.TestCase):
    AT = utc(2026, 10, 5, 15, 0)

    def test_stop_bounds(self):
        for stop in (0.5, 5, 2.25, 1):
            with self.subTest(stop=stop):
                self.assertEqual(post(same_day(stop_pct=stop), self.AT)['intraday'][0]['stop_pct'], float(stop))
        for stop in (0.49, 5.01, 0, -1, None, '2', True, math.nan, math.inf, 25):
            with self.subTest(stop=stop):
                with self.assertRaisesRegex(ValueError, 'intraday stop_pct must be a number from 0.5 to 5'):
                    post(same_day(stop_pct=stop), self.AT)
        missing = dict(SAME_DAY)
        del missing['stop_pct']
        with self.assertRaisesRegex(ValueError, 'stop_pct'):  # the stop is mandatory
            post([missing], self.AT)

    def test_at_most_three_per_post_vetoed_ones_included_and_apart_from_the_multi_day_cap(self):
        three = same_day(2) + same_day(1, id='d9', symbol='AMD', risk_check={'verdict': 'veto', 'reason': 'CPI before the flatten'})
        doc = post(three, self.AT)
        self.assertEqual(([i['id'] for i in doc['intraday']], [i['id'] for i in doc['intraday_vetoed']]), (['d0', 'd1'], ['d9']))
        with self.assertRaisesRegex(ValueError, r'at most 3 intraday ideas per post, vetoed ones included \(4 posted\)'):
            post(same_day(4), self.AT)
        multi = [{**IDEA, 'id': f'm{k}'} for k in range(analyst.MAX_ALPACA_IDEAS)]
        doc = post(multi + same_day(3), self.AT)  # six multi-day ideas and three same-day ones: separate caps
        self.assertEqual((len(doc['items']), len(doc['intraday'])), (6, 3))
        with self.assertRaisesRegex(ValueError, 'too many ideas'):
            post(multi + [{**IDEA, 'id': 'm6'}], self.AT)

    def test_short_and_long_ideas(self):
        doc = post(same_day(1) + same_day(2, side='long')[1:], self.AT)
        self.assertEqual([(i['symbol'], i['side']) for i in doc['intraday']], [('TSLA', 'short'), ('NVDA', 'long')])
        with self.assertRaisesRegex(ValueError, 'side must be long or short'):
            post(same_day(side='flat'), self.AT)

    def test_the_contract_is_strict(self):
        for change, why in (({'horizon': 'days'}, "horizon must be 'intraday' or left out"),
                            ({'horizon': 'Intraday'}, "horizon must be 'intraday'"),
                            ({'horizon_days': 1}, 'takes no horizon_days'),
                            ({'symbol': 'GME'}, 'not in the liquid universe'),
                            ({'bear_case': SAME_DAY['thesis']}, 'bear_case'),
                            ({'invalidation': ''}, 'missing text')):
            with self.subTest(change=change):
                with self.assertRaisesRegex(ValueError, why):
                    post(same_day(**change), self.AT)
        with self.assertRaisesRegex(ValueError, "horizon 'intraday' is for Alpaca ideas only"):
            post([{**KALSHI, 'horizon': 'intraday'}], self.AT)
        with self.assertRaisesRegex(ValueError, 'one intraday idea per symbol per post'):
            post(same_day(1) + same_day(1, id='d1', side='long'), self.AT)
        with self.assertRaisesRegex(ValueError, 'idea ids must be unique'):
            post([{**IDEA, 'id': 'd0'}] + same_day(1), self.AT)
        # a multi-day idea and a same-day idea may share a symbol: they trade on different accounts
        doc = post([{**IDEA, 'symbol': 'TSLA'}] + same_day(1), self.AT)
        self.assertEqual((doc['items'][0]['symbol'], doc['intraday'][0]['symbol']), ('TSLA', 'TSLA'))

    def test_a_receipted_post_binds_its_same_day_ideas_to_the_same_time(self):
        doc = analyst.validate('ideas', {'items': same_day(), 'receipt': UNAVAILABLE}, now=self.AT)
        self.assertEqual((doc['intraday'][0]['session_date'], doc['receipt']['next']['kind']), ('2026-10-05', 'unavailable'))
        with self.assertRaisesRegex(ValueError, 'entry cutoff'):
            analyst.validate('ideas', {'items': same_day(), 'receipt': UNAVAILABLE}, now=utc(2026, 10, 5, 19))

    def test_describe_names_the_same_day_ideas(self):
        doc = post([IDEA] + same_day(1), self.AT)
        self.assertEqual(analyst.describe('ideas', doc), 'Desk analyst posted 2 ideas; Alpaca: long NVDA; '
                                                         'same-day for 2026-10-05: short TSLA')


class ExistingHorizonsUnaffected(unittest.TestCase):
    def test_multi_day_and_kalshi_ideas_validate_exactly_as_before(self):
        doc = post([IDEA, KALSHI], utc(2026, 10, 3, 15))  # a Saturday: no session needed without a same-day idea
        # No intraday key on a post without same-day ideas; model and prompt_version are every document's (#889).
        self.assertEqual(set(doc), {'at', 'model', 'prompt_version', 'summary', 'items', 'vetoed'})
        alpaca, kalshi = doc['items']
        self.assertEqual(alpaca, {'id': 'nvda-1', 'thesis': IDEA['thesis'], 'bear_case': IDEA['bear_case'],
                                  'risk_check': IDEA['risk_check'], 'sources': IDEA['sources'], 'horizon_days': 5,
                                  'conviction': 0.8, 'venue': 'alpaca', 'symbol': 'NVDA', 'side': 'long', 'stop_pct': 5.0,
                                  'target_pct': 10.0, 'invalidation': IDEA['invalidation']})
        self.assertEqual(list(alpaca)[:7], ['id', 'thesis', 'bear_case', 'risk_check', 'sources', 'horizon_days', 'conviction'])
        self.assertNotIn('horizon', kalshi)
        for stop, ok in ((1, True), (25, True), (0.5, False), (26, False)):  # the multi-day stop rule is unchanged
            with self.subTest(stop=stop):
                if ok:
                    post([{**IDEA, 'stop_pct': stop}], utc(2026, 10, 5, 15))
                else:
                    with self.assertRaisesRegex(ValueError, 'stop_pct must be 1-25'):
                        post([{**IDEA, 'stop_pct': stop}], utc(2026, 10, 5, 15))

    def test_without_a_time_the_clock_stamps_the_post(self):
        before = datetime.now(timezone.utc).replace(microsecond=0)
        at = datetime.fromisoformat(analyst.validate('ideas', {'items': [IDEA]})['at'])
        self.assertTrue(before <= at <= datetime.now(timezone.utc))

    def test_the_inbox_path_binds_same_day_ideas_to_the_posts_own_stamp(self):
        # The inbox passes no time: the stamp (``_now``) is the instant the session and the cutoff are judged at.
        with patch.object(analyst, '_now', return_value='2026-10-05T18:29:59+00:00'):
            doc = analyst.validate('ideas', {'items': same_day()})
        self.assertEqual((doc['at'], doc['intraday'][0]['session_date']), ('2026-10-05T18:29:59+00:00', '2026-10-05'))
        with patch.object(analyst, '_now', return_value='2026-10-05T18:30:00+00:00'):
            with self.assertRaisesRegex(ValueError, 'entry cutoff'):
                analyst.validate('ideas', {'items': same_day()})


class NotBookedBeforeW6c(unittest.TestCase):
    """The multi-day AI sleeve on the strategy account reads only ``items``: a same-day idea is never booked there."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(analyst, 'STATE', Path(self.tmp.name))
        self.p.start()
        self.now = utc(2026, 10, 5, 15, 0)
        self.clock = analyst_clock(self, self.now)
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        self.p.stop()
        self.tmp.cleanup()

    def test_the_strategy_accounts_ai_sleeve_books_only_the_multi_day_idea(self):
        analyst.save('ideas', post([IDEA] + same_day(2), self.now))
        journal = {'sleeves': {}}
        out = live.refresh_ai_sleeve(Broker(200.0), journal, 100_000, self.now)
        self.assertEqual(out['pending'], 1)
        self.assertEqual(set(journal['ai_ideas']['ideas']), {'nvda-1'})
        self.assertEqual(set(journal['sleeves']['ai-ideas']['shares']), {'NVDA'})

    def test_a_same_day_only_post_books_nothing(self):
        analyst.save('ideas', post(same_day(3), self.now))
        journal = {'sleeves': {}}
        out = live.refresh_ai_sleeve(Broker(200.0), journal, 100_000, self.now)
        self.assertEqual((out['pending'], out['open'], journal['ai_ideas']['ideas']), (0, 0, {}))


class Playbook(unittest.TestCase):
    TEXT = (ROOT / 'docs' / 'product' / 'analyst-playbook.md').read_text()

    def test_the_playbook_states_the_contracts_numbers(self):
        lo, hi = analyst.INTRADAY_STOP_PCT
        text = re.sub(r'\s+', ' ', self.TEXT)
        self.assertIn(f'stop_pct ({lo:g}-{hi:g})', text)
        self.assertIn(f'Same-day (max {analyst.MAX_INTRADAY_IDEAS} per post, vetoed ones included', text)
        minutes = int(analyst.INTRADAY_ENTRY_BEFORE_CLOSE.total_seconds() // 60)
        self.assertIn(f"entry cutoff: the session's close less {minutes} minutes", text)
        self.assertIn('14:30 ET on a normal day and 11:30 ET on a 13:00 early close', text)
        self.assertIn(f'never after {analyst.INTRADAY_LATEST_FLATTEN:%H:%M} ET', text)
        self.assertIn('`horizon: "intraday"`', text)
        for veto in ('the news is not today', 'chase-the-tape baseline', 'SEC Rule 201', 'half a daily ATR'):
            self.assertIn(veto, text)

    def test_the_playbooks_18_30_utc_run_claim_follows_new_york_across_both_dst_changes(self):
        # #541: "until 2026-11-01" read as if daylight time never came back; it returns 2027-03-14.
        text = re.sub(r'\s+', ' ', self.TEXT)
        self.assertIn('the 18:30 UTC run while New York is on daylight time (14:30 EDT: until 2026-11-01, and again from '
                      '2027-03-14; on standard time between them it is 13:30 EST, before the cutoff)', text)
        for day, open_ in ((utc(2026, 10, 30, 18, 30), False), (utc(2026, 11, 2, 18, 30), True),  # Fri before, Mon after
                           (utc(2027, 3, 12, 18, 30), True), (utc(2027, 3, 15, 18, 30), False)):  # Fri before, Mon after
            with self.subTest(at=day):
                if open_:
                    post(same_day(), day)
                else:
                    with self.assertRaisesRegex(ValueError, 'entry cutoff 14:30 ET'):
                        post(same_day(), day)
        for run in ('07:30', '12:30', '14:30', '16:30'):  # the earlier ideas runs are open on a normal day, summer and winter
            for d in ((2026, 10, 30), (2026, 11, 2), (2027, 3, 12), (2027, 3, 15)):
                post(same_day(), utc(*d, int(run[:2]), int(run[3:])))
        for d in ((2026, 10, 30), (2026, 11, 2), (2027, 3, 12), (2027, 3, 15)):
            with self.assertRaisesRegex(ValueError, 'entry cutoff 14:30 ET'):  # 20:30 UTC: 16:30 EDT or 15:30 EST
                post(same_day(), utc(*d, 20, 30))
        for run in ((2026, 11, 27, 16, 30), (2026, 12, 24, 16, 30), (2027, 11, 26, 16, 30)):  # 11:30 EST on an early close
            with self.assertRaisesRegex(ValueError, 'entry cutoff 11:30 ET'):
                post(same_day(), utc(*run))

    @unittest.skipUnless((ROOT / 'lab' / 'experiments' / 'ai-intraday-news.toml').exists(),
                         'the W6a pre-registration is not on this branch yet')
    def test_the_contract_matches_the_pre_registration(self):
        f = tomllib.loads((ROOT / 'lab' / 'experiments' / 'ai-intraday-news.toml').read_text())['fixed']
        self.assertEqual((f['entry_cutoff_before_close_min'], f['flatten_before_close_min'], f['latest_flatten_et']),
                         (analyst.INTRADAY_ENTRY_BEFORE_CLOSE.total_seconds() / 60,
                          analyst.INTRADAY_FLATTEN_BEFORE_CLOSE.total_seconds() / 60,
                          f'{analyst.INTRADAY_LATEST_FLATTEN:%H:%M}'))
        self.assertIn('0.5-5%', f['contract'])
        self.assertIn(f'at most {analyst.MAX_INTRADAY_IDEAS} per post', f['contract'])


if __name__ == '__main__':
    unittest.main()
