import unittest
from datetime import datetime, timezone

from lab.core import sessions


def at(*args):
    return datetime(*args, tzinfo=timezone.utc)


class Sessions(unittest.TestCase):
    def test_peak_windows_follow_local_clocks(self):
        # 2026-09-25 is a Friday; New York is UTC-4 and London UTC+1 (summer time).
        self.assertEqual(sessions.status(at(2026, 9, 25, 13, 40))['label'], 'ny_open')  # 09:40 New York
        self.assertEqual(sessions.status(at(2026, 9, 25, 14, 30))['label'], 'london_ny_overlap')  # London open until 16:30 local
        self.assertEqual(sessions.status(at(2026, 9, 25, 17, 0))['label'], 'new_york')
        self.assertEqual(sessions.status(at(2026, 9, 25, 9, 0))['label'], 'london')
        self.assertEqual(sessions.status(at(2026, 9, 25, 2, 0))['label'], 'tokyo')
        self.assertEqual(sessions.status(at(2026, 9, 26, 14, 0))['label'], 'off_hours')  # Saturday

    def test_scan_interval_and_next_peak(self):
        self.assertEqual(sessions.scan_interval(at(2026, 9, 25, 14, 0)), sessions.PEAK_INTERVAL)
        quiet = sessions.status(at(2026, 9, 26, 14, 0))
        self.assertEqual(quiet['scan_interval'], sessions.NORMAL_INTERVAL)
        self.assertEqual(quiet['next_peak'], '2026-09-28T13:30:00+00:00')  # Monday's New York open

    def test_next_peak_is_the_exact_ny_open_and_does_not_drift(self):
        # /api/pulse served 13:31, 13:32, 13:33 on consecutive minutes: the old scan stepped 5 minutes from `now`.
        for a, b, want in ((at(2026, 9, 26, 13, 31, 17), at(2026, 9, 26, 13, 33, 42), '2026-09-28T13:30:00+00:00'),  # Sat -> Mon
                           (at(2026, 9, 24, 17, 2), at(2026, 9, 24, 17, 7), '2026-09-25T13:30:00+00:00'),  # Thu after London close -> Fri
                           (at(2026, 9, 25, 11, 58), at(2026, 9, 25, 13, 29, 59), '2026-09-25T13:30:00+00:00'),  # same morning
                           (at(2026, 12, 1, 16, 47), at(2026, 12, 1, 16, 51), '2026-12-02T14:30:00+00:00')):  # winter: 14:30 UTC
            self.assertEqual(sessions._next_peak(a), sessions._next_peak(b))
            self.assertEqual(sessions._next_peak(a), want)
        self.assertEqual(sessions.status(at(2026, 9, 26, 13, 32, 5))['next_peak'], '2026-09-28T13:30:00+00:00')

    def test_winter_time_shifts_the_utc_window(self):
        # 2026-12-01: New York UTC-5, London UTC+0, so the NY open is 14:30 UTC.
        self.assertEqual(sessions.status(at(2026, 12, 1, 14, 40))['label'], 'ny_open')
        self.assertEqual(sessions.status(at(2026, 12, 1, 13, 40))['label'], 'london')


if __name__ == '__main__':
    unittest.main()
