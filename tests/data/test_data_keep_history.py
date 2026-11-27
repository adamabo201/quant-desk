"""The loader never loses history to a shorter fallback, and fills only short holes flat (#3548)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.data import loaders as data, receipts as rx


def frame(days, close):
    close = np.asarray(close, dtype=float)
    out = pd.DataFrame({'open': close, 'high': close + 1, 'low': close - 1, 'close': close, 'volume': 10.0},
                       index=pd.DatetimeIndex(days))
    out.index.name = 'date'
    return out


class FallbackKeepsTheLongerCache(unittest.TestCase):
    """Yahoo down, the Alpaca fallback (history from 2016) answers: the older cached rows stay."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        days = pd.bdate_range('2010-01-04', '2016-01-29')
        self.old = frame(days, np.linspace(50, 100, len(days)))
        for patcher in [patch.object(data, 'CACHE', self.cache),
                        patch.object(data, '_yahoo', side_effect=RuntimeError('yahoo down'))]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.old.to_parquet(data.cache_path('SPY'))

    def load(self, fallback):
        with patch.object(data, '_alpaca', return_value=fallback):
            return data.bars('SPY', refresh=True)

    def test_the_cached_rows_before_the_fallback_are_kept_and_scaled_to_meet_it(self):
        days = pd.bdate_range('2016-01-04', '2016-03-31')
        new = frame(days, np.linspace(101, 110, len(days)))   # its first close 101 against the cache's that day
        got = self.load(new)
        self.assertEqual(got.index[0], self.old.index[0])
        self.assertEqual(got.index[-1], new.index[-1])
        self.assertFalse(got.index.duplicated().any())
        scale = 101.0 / self.old.loc['2016-01-04', 'close']
        np.testing.assert_allclose(got.loc[:'2015-12-31', 'close'], self.old.loc[:'2015-12-31', 'close'] * scale)
        np.testing.assert_allclose(got.loc[:'2015-12-31', 'volume'], self.old.loc[:'2015-12-31', 'volume'])
        pd.testing.assert_frame_equal(got.loc['2016-01-04':], new, check_freq=False)
        pd.testing.assert_frame_equal(pd.read_parquet(data.cache_path('SPY')), got, check_freq=False)

    def test_a_fallback_with_no_cached_day_to_join_on_leaves_the_cache_alone(self):
        days = pd.bdate_range('2016-03-01', '2016-03-31')   # starts after the cache ends: nothing to join on
        got = self.load(frame(days, np.linspace(101, 110, len(days))))
        pd.testing.assert_frame_equal(got, self.old, check_freq=False)
        pd.testing.assert_frame_equal(pd.read_parquet(data.cache_path('SPY')), self.old, check_freq=False)

    def test_a_fallback_that_starts_no_later_replaces_the_cache_as_before(self):
        days = pd.bdate_range('2009-01-02', '2016-03-31')
        new = frame(days, np.linspace(40, 110, len(days)))
        pd.testing.assert_frame_equal(self.load(new), new, check_freq=False)

    def test_the_receipt_notes_the_join(self):
        days = pd.bdate_range('2016-01-04', '2016-01-29')
        with patch.dict(os.environ, LAB_DATA_RECEIPTS='1'):
            self.load(frame(days, 100.0))
        [receipt] = rx.read(self.cache / 'receipts', 'SPY', kind='bars')
        self.assertEqual(receipt['outcome'], 'fetched')
        [note] = receipt['notes']
        self.assertTrue(note.startswith('fallback starts 2016-01-04: 1565 cached rows from 2010-01-04 kept before it'))


class FlatFillIsCapped(unittest.TestCase):
    def panel(self, hole):
        days = pd.bdate_range('2020-01-01', periods=60)
        a = frame(days, np.arange(60) + 100.0)
        b = a.drop(hole)
        return data._clean({f: pd.DataFrame({'A': a[f], 'B': b[f]}) for f in ('open', 'high', 'low', 'close',
                                                                               'volume')})

    def test_a_short_hole_is_a_flat_day(self):
        days = pd.bdate_range('2020-01-01', periods=60)
        out = self.panel(days[10:13])   # three sessions: the real bars around it five calendar days apart
        self.assertEqual(list(out['close']['B'].iloc[10:13]), [109.0] * 3)
        self.assertEqual(list(out['volume']['B'].iloc[10:13]), [0.0] * 3)

    def test_a_hole_longer_than_the_cap_stays_missing(self):
        days = pd.bdate_range('2020-01-01', periods=60)
        out = self.panel(days[10:30])   # four weeks: no invented flat stretch
        self.assertTrue(out['close']['B'].iloc[10:30].isna().all())
        self.assertTrue(out['open']['B'].iloc[10:30].isna().all())
        self.assertTrue(out['volume']['B'].iloc[10:30].isna().all())
        self.assertEqual(out['close']['B'].iloc[30], 130.0)


if __name__ == '__main__':
    unittest.main()
