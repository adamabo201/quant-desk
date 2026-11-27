"""lab/marketdata/health.py: ``marketdata.health[]`` rows say whether each feed is expected to quote (critic round 3,
rank 25: "KAL not quoting" was a permanent false alarm in the System answer, since no cross-venue snapshot prices
Kalshi; the Kalshi scanners do, through their own client). Offline: the host counters are stubbed."""
import unittest
from unittest.mock import patch

from lab.marketdata import VENUES, health

NOTE = 'priced by the Kalshi scanners, not the cross-venue snapshot'


def snapshot(*rows):
    return {'BTC': {'rows': list(rows)}}


class HealthRows(unittest.TestCase):
    def rows(self, snaps=None):
        with patch.object(health, 'host_stats', return_value={}):  # no request made by this process
            return {r['venue']: r for r in health.rows(snaps, now=1_791_470_000.0)}

    def test_kalshi_is_not_expected_to_quote_without_a_snapshot_row(self):
        rows = self.rows(snapshot({'venue': 'okx', 'ts': 1_791_469_990_000, 'mid': 82500.0}))
        self.assertEqual(set(rows), set(VENUES))
        k = rows['kalshi']
        self.assertEqual((k['expected'], k['note'], k['last_quote_at'], k['error']), (False, NOTE, None, None))
        self.assertEqual(rows['okx']['last_quote_at'], '2026-10-08T14:33:10.000Z')
        for venue, row in rows.items():
            if venue != 'kalshi':  # every other feed: expected, no note, its fields as before
                self.assertEqual((row['expected'], row['note']), (True, None), venue)
        self.assertEqual({k: v for k, v in rows['binance'].items() if k not in ('expected', 'note')},
                         {'venue': 'binance', 'last_quote_at': None, 'rate_headroom': 1.0, 'errors_1h': 0,
                          'requests_1m': 0, 'rate_limit_per_min': 1200, 'error': None, 'blocked': None})
        self.assertEqual(self.rows()['kalshi']['expected'], False, 'no snapshot at all (before the first run)')

    def test_a_snapshot_that_quotes_kalshi_makes_it_expected(self):
        k = self.rows(snapshot({'venue': 'kalshi', 'ts': 1_791_469_990_000, 'mid': 0.42}))['kalshi']
        self.assertEqual((k['expected'], k['note'], k['last_quote_at']), (True, None, '2026-10-08T14:33:10.000Z'))

    def test_a_snapshot_kalshi_read_that_failed_stays_expected_and_shows_its_error(self):
        k = self.rows(snapshot({'venue': 'kalshi', 'error': 'HTTPError 503'}))['kalshi']
        self.assertEqual((k['expected'], k['note'], k['error'], k['last_quote_at']), (True, None, 'HTTPError 503', None))


if __name__ == '__main__':
    unittest.main()
