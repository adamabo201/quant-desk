"""The CBOE volatility indices behind spy-vol-regime and the Vol panel (#2454) load through the existing ``cboe:`` path.

Fixtures are the first rows of CBOE's own ``<NAME>_History.csv`` files, recorded 2026-11-13 from
cdn.cboe.com/api/global/us_indices/daily_prices/ (VVIX: its sparse 2006 prints, then the start of its daily record).
No test reaches the network: ``urlopen`` is replaced.
"""
import io
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.data import loaders as data

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'cboe'


def _fixture(name: str) -> bytes:
    return (FIXTURES / f'{name}_History.csv').read_bytes()


class CboeVolIndices(unittest.TestCase):
    def _load(self, name: str) -> tuple[pd.DataFrame, str]:
        seen = []

        def urlopen(request, timeout):
            seen.append(request.full_url)
            return io.BytesIO(_fixture(name))

        with mock.patch.object(data.urllib.request, 'urlopen', urlopen):
            return data._cboe(name), seen[0]

    def test_ohlc_files_load_as_close_only_bars(self):
        for name, first, close in (('VIX9D', '2011-01-04', 16.06), ('VIX3M', '2009-09-18', 26.54),
                                   ('VIX6M', '2008-01-02', 24.36)):
            df, url = self._load(name)
            self.assertEqual(url, data.CBOE_HISTORY.format(name), name)
            self.assertEqual(len(df), 25, name)
            self.assertEqual(df.index[0], pd.Timestamp(first), name)
            self.assertAlmostEqual(df['close'].iloc[0], close, msg=name)
            self.assertTrue(df[['open', 'high', 'low']].eq(df['close'], axis=0).all().all(), name)
            self.assertTrue(df.index.is_monotonic_increasing, name)

    def test_vvix_drops_its_sparse_early_prints(self):
        df, _ = self._load('VVIX')
        self.assertEqual(df.index[0], pd.Timestamp('2006-05-22'))  # the 2006-03-15 print of 15.71 is not kept
        self.assertEqual(len(df), 25)
        self.assertAlmostEqual(df['close'].iloc[0], 91.76)
        self.assertGreater(df['close'].min(), 50)


if __name__ == '__main__':
    unittest.main()
