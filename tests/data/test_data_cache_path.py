"""data.bars's cache files: a Yahoo ticker never shares a crypto pair's file. Before this, BTC/USD and Yahoo's BTC-USD
both cached to BTC-USD.parquet, so on a fresh runner the proxy served Binance's bars and an experiment splicing
BTC-USD in before Binance's 2017 listing had no earlier history. Offline: both providers are stubbed."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.data import loaders as data


def frame(start: str, n: int, level: float) -> pd.DataFrame:
    idx = pd.date_range(start, periods=n, freq='D')
    return pd.DataFrame({'open': level, 'high': level, 'low': level, 'close': level, 'volume': 1.0}, index=idx)


class CachePath(unittest.TestCase):
    def test_a_yahoo_ticker_that_collides_with_a_crypto_pair_gets_its_own_file(self):
        self.assertNotEqual(data.cache_path('BTC/USD'), data.cache_path('BTC-USD'))
        self.assertEqual(data.cache_path('BTC/USD').name, 'BTC-USD.parquet')    # crypto files keep their names
        self.assertEqual(data.cache_path('BTC-USD').name, 'yahoo-BTC-USD.parquet')

    def test_other_names_are_unchanged(self):
        self.assertEqual(data.cache_path('SPY').name, 'SPY.parquet')
        self.assertEqual(data.cache_path('^VIX').name, '^VIX.parquet')
        self.assertEqual(data.cache_path('cboe:VIX9D').name, 'cboe-VIX9D.parquet')

    def test_bars_serves_each_provider_its_own_history(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(data, 'CACHE', Path(tmp)), \
                mock.patch.object(data, '_binance', return_value=frame('2017-08-17', 30, 4000.0)), \
                mock.patch.object(data, '_yahoo', return_value=frame('2014-09-17', 30, 450.0)):
            crypto = data.bars('BTC/USD')
            proxy = data.bars('BTC-USD')
        self.assertEqual(str(crypto.index[0].date()), '2017-08-17')
        self.assertEqual(str(proxy.index[0].date()), '2014-09-17')
        self.assertEqual(float(proxy['close'].iloc[0]), 450.0)


if __name__ == '__main__':
    unittest.main()
