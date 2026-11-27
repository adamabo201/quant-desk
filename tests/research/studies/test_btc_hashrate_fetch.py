"""The hash-rate fetch for queue row 42 follows Coin Metrics' pages and keeps blanks as None. Offline."""
from __future__ import annotations

import json
import unittest

from lab.research.studies import btc_hashrate_fetch as fetch


class Rows(unittest.TestCase):
    def test_pages_are_followed_in_order(self):
        pages = {'p1': {'data': [{'time': '2009-01-03T00:00:00.000000000Z', 'HashRate': '1.5'}], 'next_page_url': 'p2'},
                 'p2': {'data': [{'time': '2009-01-04T00:00:00.000000000Z', 'HashRate': ''}]}}
        got = fetch.rows(lambda url: json.dumps(pages[url]).encode(), 'p1')
        self.assertEqual(got, [['2009-01-03', 1.5], ['2009-01-04', None]])


if __name__ == '__main__':
    unittest.main()
