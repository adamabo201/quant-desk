"""Tests for Issue #1877: KAMA adaptive trend strategy, Alpaca connection retry resilience, and preview gap candidate wiring."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock
import urllib.error
import urllib.request
import io
import json
import numpy as np
import pandas as pd

from lab.trading import live
from lab.strategies import library as strategies


class KamaTrendTests(unittest.TestCase):
    def test_kama_trend_registered(self):
        self.assertIn('kama_trend', strategies.STRATEGIES)

    def test_kama_trend_weights(self):
        dates = pd.date_range('2024-01-01', periods=40, freq='D')
        close = pd.DataFrame({'SPY': np.linspace(100, 150, 40), 'QQQ': np.linspace(200, 250, 40)}, index=dates)
        p = {'close': close}
        weights = strategies.STRATEGIES['kama_trend'](p, er_window=5, fast=2, slow=10, rebalance=1)
        self.assertEqual(list(weights.columns), ['SPY', 'QQQ'])
        self.assertGreater(weights['SPY'].iloc[-1], 0.0)
        self.assertGreater(weights['QQQ'].iloc[-1], 0.0)
        self.assertAlmostEqual(weights.iloc[-1].sum(), 1.0, places=4)


class AlpacaResilienceTests(unittest.TestCase):
    def test_call_retries_transient_error_and_succeeds(self):
        api = live.Alpaca('PKTEST', 'secret')
        e503 = urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/account', 503, 'Service Unavailable', {}, None)
        success_response = io.BytesIO(b'{"status": "ok"}')
        success_response.status = 200

        with patch.object(urllib.request, 'urlopen', side_effect=[e503, success_response]):
            res = api._call('https://paper-api.alpaca.markets/v2/account')
            self.assertEqual(res, {'status': 'ok'})

    def test_preview_wires_tokenized_gap(self):
        from lab.scanners.tokenized import gap_signals
        with patch('lab.scanners.tokenized.fetch_tokenized_prices', return_value={'SPY': {'price': 590.0, 'quotes': {'okx': {'venue': 'okx', 'price': 590.0},
                                                                                          'bybit': {'venue': 'bybit', 'price': 590.2}}}}):
            # pre-market: since #2400 a gap is no order candidate while the NYSE session is open
            sig = gap_signals(symbols=['SPY'], prev_closes={'SPY': 585.0}, now=datetime(2026, 11, 12, 13, 0, tzinfo=timezone.utc))
            self.assertIn('execution_candidates', sig)
            self.assertIn('summary_line', sig)
            self.assertGreater(len(sig['execution_candidates']), 0)
            cand = sig['execution_candidates'][0]
            self.assertEqual(cand['symbol'], 'SPY')
            self.assertEqual(cand['side'], 'buy')



if __name__ == '__main__':
    unittest.main()
