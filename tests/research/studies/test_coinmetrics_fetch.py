"""The Coin Metrics fetch for queue rows 45-47 follows pages, keeps blanks as None and needs explicit pairs. Offline."""
from __future__ import annotations

import json
import unittest

from lab.research.studies import coinmetrics_fetch as fetch


class Rows(unittest.TestCase):
    def test_pages_are_followed_in_order(self):
        first = fetch.url('btc', 'CapMVRVCur')
        pages = {first: {'data': [{'time': '2010-07-18T00:00:00Z', 'CapMVRVCur': '1.5'}], 'next_page_url': 'p2'},
                 'p2': {'data': [{'time': '2010-07-19T00:00:00Z', 'CapMVRVCur': ''}]}}
        got = fetch.rows('btc', 'CapMVRVCur', lambda u: json.dumps(pages[u]).encode())
        self.assertEqual(got, [['2010-07-18', 1.5], ['2010-07-19', None]])

    def test_pairs_are_required(self):
        with self.assertRaises(SystemExit):
            fetch.main(['btc'])


if __name__ == '__main__':
    unittest.main()
