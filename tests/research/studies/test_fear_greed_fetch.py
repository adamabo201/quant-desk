"""The fear-and-greed fetch for queue row 57 keeps one sorted row per UTC day up to the end date. Offline."""
from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timezone

from lab.research.studies import fear_greed_fetch as ff


def _ts(d):
    return str(int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()))


class Fetch(unittest.TestCase):
    def test_sorted_first_kept_blank_dropped_and_clipped(self):
        data = [{'value': '30', 'timestamp': _ts(date(2020, 1, 2))}, {'value': '20', 'timestamp': _ts(date(2020, 1, 1))},
                {'value': '99', 'timestamp': _ts(date(2020, 1, 2))}, {'value': '', 'timestamp': _ts(date(2020, 1, 3))},
                {'value': '50', 'timestamp': _ts(date(2020, 1, 9))}]
        rs = ff.rows(lambda u: json.dumps({'data': data}).encode(), date(2020, 1, 5))
        self.assertEqual(rs, [('2020-01-01', 20), ('2020-01-02', 30)])
        self.assertEqual(ff.to_csv(rs), 'date,value\n2020-01-01,20\n2020-01-02,30\n')


if __name__ == '__main__':
    unittest.main()
