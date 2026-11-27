"""US M2 timing for Bitcoin (queue row 49): the comparison, the lookback and the release date. Offline."""
from __future__ import annotations

import unittest

import pandas as pd

from lab.strategies import ls as s

MONTHS = pd.date_range('2026-01-01', periods=5, freq='MS')
DAYS = pd.date_range('2026-02-20', '2026-06-30', freq='D')


def _weights(m2, **kw):
    close = pd.DataFrame({'BTC/USD': 1.0}, index=DAYS)
    return s.us_m2({'close': close}, macro_loader=lambda _: m2, **kw)['BTC/USD']


class UsM2(unittest.TestCase):
    def test_lookback_and_release_day(self):
        # Mar > Jan (on), Apr < Feb (off), May > Mar (on); a month is usable from the 25th of the next month
        m2 = pd.Series([10, 12, 11, 11.5, 12], index=MONTHS, dtype=float)
        w = _weights(m2, lookback=2)
        self.assertEqual(w[:'2026-04-24'].sum(), 0.0)  # Jan/Feb have no prior; Mar's value lands Apr 25
        self.assertEqual(w['2026-04-25':'2026-05-24'].tolist(), [1.0] * 30)
        self.assertEqual(w['2026-05-25':'2026-06-24'].sum(), 0.0)
        self.assertEqual(w['2026-06-25':].tolist(), [1.0] * 6)

    def test_equal_is_off(self):
        m2 = pd.Series([10, 10, 10, 10, 10], index=MONTHS, dtype=float)
        self.assertEqual(_weights(m2, lookback=1).sum(), 0.0)

    def test_snapshot_loads(self):
        from lab.data import loaders as data
        m2 = data.fred('M2SL')
        self.assertGreater(len(m2), 800)
        self.assertEqual(m2.index[0], pd.Timestamp('1959-01-01'))


if __name__ == '__main__':
    unittest.main()
