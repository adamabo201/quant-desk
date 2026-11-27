"""The fear-and-greed step 0 for queue row 52 counts days, gaps and repeats and records failures. Offline."""
from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timezone

from lab.research.studies import fear_greed_coverage as cov


def _ts(d):
    return str(int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()))


class Coverage(unittest.TestCase):
    def test_gaps_repeats_blanks_and_end(self):
        days = [date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 2), date(2020, 1, 4), date(2020, 1, 9)]
        rows = [{'value': '40', 'timestamp': _ts(d)} for d in days] + [{'value': '', 'timestamp': _ts(date(2020, 1, 3))}]
        got = cov.coverage(lambda u: json.dumps({'data': rows}).encode(), date(2020, 1, 5))
        self.assertEqual(got, {'ok': True, 'days': 3, 'span': ['2020-01-01', '2020-01-04'], 'missing_days': 1,
                               'repeated_days': 1})

    def test_failure_is_recorded(self):
        def boom(u):
            raise TimeoutError('slow')
        self.assertEqual(cov.coverage(boom), {'ok': False, 'error': 'TimeoutError: slow'})


if __name__ == '__main__':
    unittest.main()
