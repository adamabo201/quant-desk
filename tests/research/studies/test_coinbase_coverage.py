"""The Coinbase step 0 for queue row 51 pages the candles, counts days and gaps and records failures. Offline."""
from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timezone

from lab.research.studies import coinbase_coverage as cov


def _ts(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


class Coverage(unittest.TestCase):
    def test_pages_cover_the_span_once(self):
        got = list(cov.pages(date(2020, 1, 1), date(2021, 6, 1)))
        self.assertEqual(got[0][0], date(2020, 1, 1))
        self.assertEqual(got[-1][1], date(2021, 6, 1))
        self.assertTrue(all((b - a).days == cov.PAGE - 1 for a, b in got[:-1]))
        self.assertTrue(all((n[0] - p[1]).days == 1 for p, n in zip(got, got[1:])))

    def test_gaps_and_span(self):
        have = [date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 4)]
        body = json.dumps([[_ts(d), 1, 2, 1, 2, 10] for d in have]).encode()
        got = cov.coverage('BTC-USD', lambda u: body, date(2020, 1, 1), date(2020, 1, 4))
        self.assertEqual(got, {'ok': True, 'days': 3, 'span': ['2020-01-01', '2020-01-04'], 'missing_days': 1,
                               'starts_on_time': True, 'ends_on_time': True})

    def test_failure_is_recorded(self):
        def boom(u):
            raise TimeoutError('slow')
        self.assertEqual(cov.coverage('BTC-USD', boom), {'ok': False, 'error': 'TimeoutError: slow'})


if __name__ == '__main__':
    unittest.main()
