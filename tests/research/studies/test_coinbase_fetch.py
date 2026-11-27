"""The Coinbase fetch for queue row 51 keeps one row per UTC day, sorted, inside the window. Offline."""
from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timezone

from lab.research.studies import coinbase_fetch as cf


def _ts(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


class Fetch(unittest.TestCase):
    def test_sorted_deduplicated_and_clipped(self):
        days = [date(2020, 1, 3), date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 5)]
        body = json.dumps([[_ts(d), 1, 3, 2, 2.5, 10] for d in days + days[:1]]).encode()
        rows = cf.candles('BTC-USD', lambda u: body, date(2020, 1, 1), date(2020, 1, 3))
        self.assertEqual([r[0] for r in rows], ['2020-01-01', '2020-01-02', '2020-01-03'])
        self.assertEqual(rows[0][1:], (2, 3, 1, 2.5, 10))  # open, high, low, close, volume
        self.assertEqual(cf.to_csv(rows[:1]), 'date,open,high,low,close,volume\n2020-01-01,2,3,1,2.5,10\n')


if __name__ == '__main__':
    unittest.main()
