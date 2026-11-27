"""Hedging pressure for queue row 41: the share, its median, the release lag and the slots. Offline, synthetic."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies import ls as s


def _pos(dates, shares):
    """Positions whose (short - long) / (short + long) equals each share, total 100."""
    sh = np.asarray(shares, float)
    return pd.DataFrame({'prod_merc_long_all': 50 * (1 - sh), 'prod_merc_short_all': 50 * (1 + sh)},
                        index=pd.DatetimeIndex(dates))


class HedgingOn(unittest.TestCase):
    def test_median_window_and_release_lag(self):
        tues = pd.date_range('2026-01-06', periods=4, freq='7D')            # Tuesdays
        pos = _pos(tues, [0.1, 0.3, 0.2, 0.4])
        days = pd.bdate_range('2026-01-05', '2026-02-06')
        on = s.hedging_on(pos, days, window=3, release_lag_days=3)
        # third report (01-20, share 0.2, median of 0.1/0.3/0.2 = 0.2) is not above: off, usable Mon 01-26
        # fourth (01-27, 0.4 vs median 0.3) is on, usable from the first session after Fri 01-30: Mon 02-02
        self.assertFalse(on[:'2026-01-30'].any())
        self.assertTrue(on['2026-02-02':].all())

    def test_zero_total_report_has_no_value(self):
        tues = pd.date_range('2026-01-06', periods=3, freq='7D')
        pos = _pos(tues, [0.1, 0.2, 0.3])
        pos.iloc[1] = 0.0
        on = s.hedging_on(pos, pd.bdate_range('2026-01-05', '2026-02-06'), window=3, release_lag_days=3)
        self.assertFalse(on.any())  # only two usable reports: never warm


class Slots(unittest.TestCase):
    def test_fifths_go_to_bil_when_off_or_unpriced(self):
        days = pd.bdate_range('2026-02-02', periods=3)
        close = pd.DataFrame({'GLD': [1.0, 1.0, 1.0], 'CPER': [np.nan, 1.0, 1.0], 'BIL': 1.0}, index=days)
        on = {'g': _pos(pd.date_range('2025-12-30', periods=2, freq='7D'), [0.1, 0.5]),
              'c': _pos(pd.date_range('2025-12-30', periods=2, freq='7D'), [0.1, 0.5])}
        w = s.cot_hedging_pressure({'close': close}, codes={'GLD': 'g', 'CPER': 'c'}, window=2, rebalance=1,
                                   loader=on.__getitem__)
        self.assertEqual(w.loc[days[0]].to_dict(), {'GLD': 0.5, 'CPER': 0.0, 'BIL': 0.5})
        self.assertEqual(w.loc[days[1]].to_dict(), {'GLD': 0.5, 'CPER': 0.5, 'BIL': 0.0})


if __name__ == '__main__':
    unittest.main()
