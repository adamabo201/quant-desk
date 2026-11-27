"""lab.core.clock: the one wall clock (#2186), and the modules that read it keep the shape they returned before."""
from __future__ import annotations

import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from lab.core import clock, desk_db, notifications
from lab.data import companyfacts, deribit, positioning
from lab.desk import brief, markets
from lab.predmarkets import forecast_feed, poly_shadow
from lab.research.studies import pma_archive, xvenue_common
from lab.scanners import engine

SECONDS = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$')
FROZEN = datetime(2026, 11, 14, 15, 4, 5, 123456, tzinfo=timezone.utc)


class ClockTest(unittest.TestCase):
    def test_now_is_aware_utc_and_current(self):
        got = clock.now()
        self.assertEqual(got.utcoffset(), timedelta(0))
        self.assertLess(abs(got - datetime.now(timezone.utc)), timedelta(seconds=5))

    def test_now_iso_is_seconds_by_default_and_follows_timespec(self):
        self.assertRegex(clock.now_iso(), SECONDS)
        with patch.object(clock, 'now', return_value=FROZEN):
            self.assertEqual(clock.now_iso(), '2026-11-14T15:04:05+00:00')
            self.assertEqual(clock.now_iso('auto'), '2026-11-14T15:04:05.123456+00:00')
            self.assertEqual(clock.now_iso('milliseconds'), '2026-11-14T15:04:05.123+00:00')


class CallersTest(unittest.TestCase):
    """Each former copy is the clock's, with the shape it had: a datetime, or ISO to the second."""

    def test_datetime_readers(self):
        for name, fn in (('notifications.utcnow', notifications.utcnow), ('forecast_feed._now', forecast_feed._now),
                         ('engine._now', engine._now), ('brief._utcnow', brief._utcnow),
                         ('companyfacts._now', companyfacts._now), ('deribit._now', deribit._now),
                         ('positioning._now', positioning._now)):
            with self.subTest(name):
                self.assertIs(fn, clock.now)
                self.assertIsInstance(fn(), datetime)

    def test_iso_seconds_readers(self):
        for name, fn in (('desk_db.now_iso', desk_db.now_iso), ('markets._now_iso', markets._now_iso),
                         ('poly_shadow._now', poly_shadow._now), ('pma_archive._now', pma_archive._now),
                         ('xvenue_common.now', xvenue_common.now)):
            with self.subTest(name):
                self.assertIs(fn, clock.now_iso)
                self.assertRegex(fn(), SECONDS)


if __name__ == '__main__':
    unittest.main()
