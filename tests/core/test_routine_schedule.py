"""``lab.core.routine_schedule``: the next scheduled run of a weekday routine and the deadline after which a post is stale."""
import unittest
from datetime import datetime, timedelta, timezone

from lab.core import routine_schedule as rs

UTC = timezone.utc


def at(*args):
    return datetime(*args, tzinfo=UTC)


class NextRun(unittest.TestCase):
    def test_the_next_slot_of_the_day_then_the_next_weekday_then_monday(self):
        hours, minute = (7, 14, 20), 30
        self.assertEqual(rs.next_run(at(2026, 10, 7, 12, 0), hours, minute), at(2026, 10, 7, 14, 30))
        self.assertEqual(rs.next_run(at(2026, 10, 7, 14, 30), hours, minute), at(2026, 10, 7, 20, 30))  # strictly after
        self.assertEqual(rs.next_run(at(2026, 10, 7, 20, 31), hours, minute), at(2026, 10, 8, 7, 30))
        self.assertEqual(rs.next_run(at(2026, 10, 9, 20, 31), hours, minute), at(2026, 10, 12, 7, 30))  # Friday to Monday
        self.assertEqual(rs.next_run(at(2026, 10, 10, 3, 0), hours, minute), at(2026, 10, 12, 7, 30))  # Saturday

    def test_hours_may_depend_on_the_day_and_other_weekdays_may_be_chosen(self):
        hours = lambda day: (6,) if day.month < 11 else (7,)  # noqa: E731
        self.assertEqual(rs.next_run(at(2026, 10, 30, 7, 0), hours, 45), at(2026, 11, 2, 7, 45))
        self.assertEqual(rs.next_run(at(2026, 10, 10, 0, 0), (5,), 10, weekdays=(0, 1, 2, 3, 4, 5, 6)), at(2026, 10, 10, 5, 10))
        self.assertEqual(rs.next_run(at(2026, 10, 10, 0, 0), (5,), 10, weekdays=(0,)), at(2026, 10, 12, 5, 10))
        with self.assertRaises(ValueError):
            rs.next_run(at(2026, 10, 10, 0, 0), (5,), 10, weekdays=())

    def test_a_naive_or_offset_time_is_read_in_utc(self):
        local = datetime(2026, 10, 7, 16, 0, tzinfo=timezone(timedelta(hours=2)))  # 14:00 UTC
        self.assertEqual(rs.next_run(local, (7, 14, 20), 30), at(2026, 10, 7, 14, 30))


class StaleDeadline(unittest.TestCase):
    def test_grace_after_the_next_run(self):
        self.assertEqual(rs.stale_deadline(at(2026, 10, 7, 18, 30), (7, 14, 20), 30), at(2026, 10, 7, 22, 0))
        self.assertEqual(rs.stale_deadline(at(2026, 10, 7, 20, 40), (7, 14, 20), 30, grace=timedelta(hours=1)),
                         at(2026, 10, 8, 8, 30))


if __name__ == '__main__':
    unittest.main()
