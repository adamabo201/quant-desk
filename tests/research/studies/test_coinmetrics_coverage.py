"""The Coin Metrics step 0 for queue rows 45-47 counts days and gaps, follows pages and records failures. Offline."""
from __future__ import annotations

import json
import unittest

from lab.research.studies import coinmetrics_coverage as cov


class Coverage(unittest.TestCase):
    def test_pages_gaps_and_blanks(self):
        pages = {cov.url('btc', 'AdrActCnt'): {'data': [{'time': '2020-01-01T00:00:00Z', 'AdrActCnt': '5'},
                                                        {'time': '2020-01-02T00:00:00Z', 'AdrActCnt': ''}],
                                               'next_page_url': 'p2'},
                 'p2': {'data': [{'time': '2020-01-04T00:00:00Z', 'AdrActCnt': '7'}]}}
        got = cov.coverage('btc', 'AdrActCnt', lambda u: json.dumps(pages[u]).encode())
        self.assertEqual(got, {'ok': True, 'days': 2, 'span': ['2020-01-01', '2020-01-04'], 'missing_days': 2})

    def test_failure_is_recorded(self):
        def boom(u):
            raise TimeoutError('slow')
        self.assertEqual(cov.coverage('usdt', 'SplyCur', boom), {'ok': False, 'error': 'TimeoutError: slow'})


if __name__ == '__main__':
    unittest.main()
