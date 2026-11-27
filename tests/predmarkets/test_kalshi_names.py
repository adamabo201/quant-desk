"""#2093: a failed Kalshi name lookup is cached for ``MISS_TTL_S``, so a down endpoint costs one fetch per ticker
per TTL, not one on every /api/desk build. Successful names stay cached for good."""
import sqlite3
import unittest
from unittest.mock import patch

from lab.predmarkets import kalshi_names


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class NegativeCache(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.clock = FakeClock()

    def test_a_failed_lookup_is_fetched_once_per_ttl_and_logged_once(self):
        with patch.object(kalshi_names, 'fetch_market', side_effect=OSError('endpoint down')) as fetch:
            with self.assertLogs(kalshi_names.log, 'WARNING') as logs:
                for _ in range(2):  # two desk builds inside the TTL
                    self.assertEqual(kalshi_names.name(self.con, 'KXDOWN-1', clock=self.clock), 'KXDOWN-1')
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(len(logs.records), 1)
            self.assertIn('KXDOWN-1', logs.output[0])
            self.clock.t += kalshi_names.MISS_TTL_S - 1
            kalshi_names.name(self.con, 'KXDOWN-1', clock=self.clock)
            self.assertEqual(fetch.call_count, 1)  # still inside the TTL
            self.clock.t += 1
            with self.assertLogs(kalshi_names.log, 'WARNING'):
                kalshi_names.name(self.con, 'KXDOWN-1', clock=self.clock)
            self.assertEqual(fetch.call_count, 2)  # the TTL passed: one retry
            kalshi_names.name(self.con, 'KXDOWN-1', clock=self.clock)
            self.assertEqual(fetch.call_count, 2)  # and that failure is cached again

    def test_a_retry_that_succeeds_is_cached_like_any_name(self):
        market = {'ticker': 'KXOK-1', 'title': 'Will it rain?'}
        with patch.object(kalshi_names, 'fetch_market', side_effect=OSError('down')), self.assertLogs(kalshi_names.log):
            kalshi_names.name(self.con, 'KXOK-1', clock=self.clock)
        self.clock.t += kalshi_names.MISS_TTL_S
        with patch.object(kalshi_names, 'fetch_market', return_value=market) as fetch:
            for _ in range(3):
                self.assertEqual(kalshi_names.name(self.con, 'KXOK-1', clock=self.clock), 'Will it rain?')
        fetch.assert_called_once_with('KXOK-1')
        self.assertIsNone(self.con.execute("SELECT 1 FROM market_name_misses WHERE ticker='KXOK-1'").fetchone())

    def test_a_payload_in_hand_is_never_blocked_by_a_cached_miss(self):
        with patch.object(kalshi_names, 'fetch_market', side_effect=OSError('down')), self.assertLogs(kalshi_names.log):
            kalshi_names.name(self.con, 'KXP-1', clock=self.clock)
        with patch.object(kalshi_names, 'fetch_market') as fetch:
            self.assertEqual(kalshi_names.name(self.con, 'KXP-1', {'ticker': 'KXP-1', 'title': 'T'}, clock=self.clock), 'T')
        fetch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
