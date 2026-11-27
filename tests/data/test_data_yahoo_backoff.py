"""data._yahoo's backoff: after Yahoo times out or fails server-side, later symbols skip it for YAHOO_BACKOFF_HOURS
and go straight to the Alpaca fallback. On 2026-10-26 a hanging Yahoo cost each stale symbol about four minutes of
retries inside the live preview, which held the scheduler loop (trader and account) for over ten minutes. A 404 is
the symbol's own problem and backs nothing off. Offline: the fetch is stubbed."""
from __future__ import annotations

import io
import unittest
import urllib.error
from unittest import mock

from lab.data import loaders as data


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError('https://query1.finance.yahoo.com/x', code, 'x', {}, io.BytesIO(b''))


class YahooBackoff(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(data, '_YAHOO_DOWN', [0.0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_timeout_skips_yahoo_for_the_next_symbol(self):
        fetch = mock.Mock(side_effect=TimeoutError('timed out'))
        with mock.patch.object(data, '_get_json', fetch):
            with self.assertRaises(TimeoutError):
                data._yahoo('SPY')
            with self.assertRaises(ConnectionError):
                data._yahoo('QQQ')
        self.assertEqual(fetch.call_count, 1)  # the second symbol never reached Yahoo

    def test_a_server_error_or_rate_limit_backs_off(self):
        for code in (429, 503):
            data._YAHOO_DOWN[0] = 0.0
            with mock.patch.object(data, '_get_json', side_effect=http_error(code)), self.assertRaises(urllib.error.HTTPError):
                data._yahoo('SPY')
            self.assertGreater(data._YAHOO_DOWN[0], 0.0, code)

    def test_a_404_is_the_symbols_own_and_backs_nothing_off(self):
        with mock.patch.object(data, '_get_json', side_effect=http_error(404)), self.assertRaises(urllib.error.HTTPError):
            data._yahoo('NOPE')
        self.assertEqual(data._YAHOO_DOWN[0], 0.0)

    def test_bars_falls_back_to_alpaca_while_yahoo_is_backed_off(self):
        import tempfile
        from pathlib import Path

        import pandas as pd
        idx = pd.date_range('2026-01-01', periods=5, freq='D')
        alpaca = pd.DataFrame({'open': 1.0, 'high': 1.0, 'low': 1.0, 'close': 1.0, 'volume': 1.0}, index=idx)
        data._YAHOO_DOWN[0] = 1e18
        fetch = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(data, 'CACHE', Path(tmp)), \
                mock.patch.object(data, '_get_json', fetch), mock.patch.object(data, '_alpaca', return_value=alpaca):
            out = data.bars('SPY')
        fetch.assert_not_called()
        self.assertEqual(len(out), 5)


if __name__ == '__main__':
    unittest.main()
