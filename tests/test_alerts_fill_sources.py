"""The fill-record alert counts only the sources the fill record observes (risk review of #1411)."""
import unittest
from datetime import datetime, timezone

from ops.jobs import alerts


class FillSources(unittest.TestCase):
    def test_bybit_counts_are_not_fills_the_record_missed(self):
        at = datetime(2026, 10, 24, 12, 0, tzinfo=timezone.utc).isoformat()
        events = [{'kind': 'ledger', 'at': at, 'data': {'alpaca': 2, 'kalshi': 1, 'bybit': 5}},
                  {'kind': 'ledger', 'at': at, 'data': {'bybit': 3}}]
        self.assertEqual(alerts.ledger_fill_events(events, None), [(alerts.when(at), 3)])
