"""The order-path modules read lab.core.clock (#2186) and keep the shape each returned before.

``lab/analyst/documents._now`` keeps its own: the analyst tests freeze it through ``documents.datetime``."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.core import clock
from lab.predmarkets import kalshi_trader
from lab.trading import probe
from lab.venues import broker_shape


class OrderPathClockTest(unittest.TestCase):
    def test_kalshi_trader_is_an_aware_datetime(self):
        self.assertIs(kalshi_trader._now, clock.now)
        self.assertEqual(kalshi_trader._now().tzinfo, timezone.utc)

    def test_probe_and_broker_shape_keep_isoformats_default(self):
        """Before #2186 both returned ``datetime.now(timezone.utc).isoformat()``: microseconds unless they are 0."""
        for at in (datetime(2026, 11, 14, 15, 4, 5, 123456, tzinfo=timezone.utc),
                   datetime(2026, 11, 14, 15, 4, 5, tzinfo=timezone.utc)):
            with patch.object(clock, 'now', return_value=at):
                for name, fn in (('probe', probe._now), ('broker_shape', broker_shape._now)):
                    with self.subTest(name, at=at):
                        self.assertEqual(fn(), at.isoformat())


if __name__ == '__main__':
    unittest.main()
