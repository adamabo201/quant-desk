"""Fear and greed exit for Bitcoin (queue row 57): the hysteresis, gap carry, lag and warm-up. Offline."""
from __future__ import annotations

import unittest

import pandas as pd

from lab.strategies import ls as s

DAYS = pd.date_range('2026-01-01', periods=8, freq='D')


class Greed(unittest.TestCase):
    def test_exit_above_then_reenter_below_with_gap_carry(self):
        # 2026-01-04 missing: carries 60 (still out until a value < 50)
        v = pd.Series([40, 80, 60, 55, 45, 76], index=DAYS[[0, 1, 2, 4, 5, 6]], dtype=float)
        st = s.greed_state(v, 75, 50)
        self.assertEqual(st.tolist(), [1, 0, 0, 0, 0, 1, 0])

    def test_lag_and_warm_up(self):
        v = pd.Series([40, 80, 60, 45], index=DAYS[2:6], dtype=float)
        close = pd.DataFrame({'BTC/USD': 1.0}, index=DAYS)
        w = s.fear_greed_exit({'close': close}, lag_days=1, index_loader=lambda: v)['BTC/USD']
        # before the first usable value: BTC; states 1,0,0,1 dated 3rd-6th, used a day late
        self.assertEqual(w.tolist(), [1, 1, 1, 1, 0, 0, 1, 1])

    def test_snapshot_loads(self):
        v = s.fear_greed()
        self.assertEqual(v.index[0], pd.Timestamp('2018-02-01'))
        self.assertTrue(v.index.is_unique and v.between(0, 100).all())


if __name__ == '__main__':
    unittest.main()
