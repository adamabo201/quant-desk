"""The repo's NYSE calendar (lab/calendars/nyse.py, #259): static coverage checks and the 2027 dates regime and the
veto inference use. Every date is pinned; nothing here reads the clock."""
import unittest
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from lab.analyst import vetoes
from lab.scanners import engine as scanners
from lab.calendars import nyse as cal
from lab.desk import regime


def et(y, m, d, h, mi=0):  # New York wall time (EST in November and January) as UTC
    return datetime(y, m, d, h + 5, mi, tzinfo=timezone.utc)


class Coverage(unittest.TestCase):
    def test_the_list_covers_2027_in_full(self):
        self.assertGreaterEqual(cal.covered_through(), 2027)
        for y in range(cal.FIRST_YEAR, cal.covered_through() + 1):
            listed = [h for h in cal.HOLIDAYS if h.startswith(f'{y}-')]
            self.assertGreaterEqual(len(listed), 9, y)  # NYSE closes 9 or 10 scheduled days a year
            self.assertTrue(any(e.startswith(f'{y}-11-') for e in cal.EARLY_CLOSES), y)  # the day after Thanksgiving
        self.assertFalse([h for h in cal.HOLIDAYS | set(cal.EARLY_CLOSES) if not cal.covers(date.fromisoformat(h))])

    def test_closures_and_early_closes_are_weekdays_and_disjoint(self):
        for h in cal.HOLIDAYS:
            self.assertLess(date.fromisoformat(h).weekday(), 5, h)
        for d, close in cal.EARLY_CLOSES.items():
            self.assertLess(date.fromisoformat(d).weekday(), 5, d)
            self.assertNotIn(d, cal.HOLIDAYS)
            self.assertEqual(close, '13:00')

    def test_scanners_keeps_the_old_name(self):
        self.assertIs(scanners.US_HOLIDAYS, cal.HOLIDAYS)


class Dates2027(unittest.TestCase):
    def test_mlk_day_2027_is_closed(self):
        self.assertFalse(scanners.trading_day(date(2027, 1, 18)))
        self.assertEqual(regime.previous_sessions('2027-01-19', 1), ['2027-01-15'])
        fri = regime.datum('SPY:bar', 'session', session='2027-01-15')
        self.assertEqual(regime.datum_status(fri, et(2027, 1, 19, 8)), 'ok')  # Tuesday: Monday was no session

    def test_2027_observed_holidays(self):
        for d in (date(2027, 6, 18), date(2027, 7, 5), date(2027, 12, 24)):  # Jun 19, Jul 4, Dec 25 fall on weekends
            self.assertFalse(scanners.trading_day(d), d)
        for d in (date(2027, 7, 2), date(2027, 12, 23)):  # regular full sessions around them
            self.assertTrue(scanners.trading_day(d), d)
            self.assertEqual(regime.session_close(d), (16, 0))
            self.assertFalse(regime.maybe_early_close(d))
        self.assertEqual(regime.previous_sessions('2027-07-06', 1), ['2027-07-02'])
        self.assertEqual(vetoes.nyse_years()[-1], cal.covered_through())
        self.assertIsNotNone(vetoes.session_index('nyse', date(2027, 12, 31)))

    def test_black_friday_2027_closes_at_13(self):
        bf = date(2027, 11, 26)
        self.assertEqual(regime.session_close(bf), (13, 0))
        self.assertTrue(regime.in_session(et(2027, 11, 26, 12, 45)))
        self.assertFalse(regime.in_session(et(2027, 11, 26, 13, 30)))  # no 16:00 assumption
        self.assertEqual(regime.last_closed_session(et(2027, 11, 26, 13, 30)), '2027-11-26')
        quote = regime.datum('VIX:quote', 'quote', at=et(2027, 11, 26, 12, 45))
        self.assertEqual(regime.datum_status(quote, et(2027, 11, 26, 12, 50)), 'ok')  # in the session
        self.assertEqual(regime.datum_status(quote, et(2027, 11, 26, 13, 30)), 'ok')  # the closing context
        self.assertEqual(regime.datum_status(quote, et(2027, 11, 27, 12)), 'ok')  # Saturday
        early = regime.datum('VIX:quote', 'quote', at=et(2027, 11, 26, 12, 15))  # 45 minutes before the close
        self.assertEqual(regime.datum_status(early, et(2027, 11, 26, 13, 30)), 'stale')


class CloseTime(unittest.TestCase):
    """#541: ``close_time`` looks the early closes up by ``d.isoformat()``. A ``datetime`` (so a pandas ``Timestamp``) is
    a ``date`` subclass whose ``isoformat()`` carries the time: it matched nothing and read 16:00 on a 13:00 early
    close. A session date is a plain ``datetime.date``; anything else is a TypeError, never a silent 16:00."""

    def test_a_plain_date_gives_the_regular_or_early_close(self):
        self.assertEqual(cal.close_time(date(2026, 11, 27)), (13, 0))  # the day after Thanksgiving
        self.assertEqual(cal.close_time(date(2026, 12, 24)), (13, 0))
        self.assertEqual(cal.close_time(date(2026, 10, 5)), (16, 0))
        self.assertEqual(cal.close_time(date(2026, 11, 26)), (16, 0))  # a holiday is not an early close: callers check HOLIDAYS

    def test_a_datetime_a_timestamp_or_a_string_is_refused(self):
        ny = ZoneInfo('America/New_York')
        for bad in (datetime(2026, 11, 27), datetime(2026, 11, 27, 9, 30, tzinfo=ny), pd.Timestamp('2026-11-27'),
                    pd.Timestamp('2026-11-27 09:30', tz=ny), '2026-11-27', None, pd.NaT):
            with self.subTest(bad=repr(bad)):
                with self.assertRaisesRegex(TypeError, 'plain datetime.date'):
                    cal.close_time(bad)

    def test_the_dates_callers_derive_from_a_timestamp_are_plain(self):
        # the way every caller in lab/ gets its date, and how lab.analyst.vetoes normalises a bar's Timestamp label
        self.assertEqual(cal.close_time(pd.Timestamp('2026-11-27 09:30', tz='America/New_York').date()), (13, 0))
        self.assertEqual(cal.close_time(pd.Timestamp('2026-11-27').date()), (13, 0))
        self.assertEqual(vetoes.bar_close_time('nyse', pd.Timestamp('2026-11-27')), datetime(2026, 11, 27, 18, tzinfo=timezone.utc))
        self.assertEqual(vetoes.bar_close_time('nyse', datetime(2026, 11, 27, 9, 30)), datetime(2026, 11, 27, 18, tzinfo=timezone.utc))


class Beyond(unittest.TestCase):
    def test_2028_degrades_conservatively_or_is_unavailable(self):
        self.assertFalse(cal.covers(date(2028, 1, 17)))
        # MLK 2028 is unlisted, so it counts as a session: Friday's bar reads stale on Tuesday, never falsely fresh
        fri = regime.datum('SPY:bar', 'session', session='2028-01-14')
        self.assertEqual(regime.datum_status(fri, et(2028, 1, 18, 8)), 'stale')
        # the day after Thanksgiving 2028 may close early: its closing quote cannot be verified, so it is never ok
        self.assertTrue(regime.maybe_early_close(date(2028, 11, 24)))
        quote = regime.datum('VIX:quote', 'quote', at=et(2028, 11, 24, 12, 45))
        self.assertEqual(regime.datum_status(quote, et(2028, 11, 25, 12)), 'stale')
        self.assertIsNone(vetoes.session_index('nyse', date(2028, 3, 1)))  # veto inference: unavailable


if __name__ == '__main__':
    unittest.main()
