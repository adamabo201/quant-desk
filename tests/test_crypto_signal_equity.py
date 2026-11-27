"""Bitcoin as a signal for QQQ (queue row 54): the signal, the window, missing prices and the comparator. Offline."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from lab.strategies import ls as s

DAYS = pd.date_range('2026-01-05', periods=6, freq='B')


def _run(btc, qqq=1.0, **kw):
    close = pd.DataFrame({'QQQ': qqq, 'BIL': 1.0, 'BTC/USD': btc}, index=DAYS)
    return s.crypto_signal_equity({'close': close}, **kw)


class Signal(unittest.TestCase):
    def test_btc_above_its_mean_holds_qqq_else_bil(self):
        # BTC 1, 1, 2, 2, 1, 3; 2-session means from day 1: 1, 1.5, 2, 1.5, 2
        w = _run([1, 1, 2, 2, 1, 3], window=2)
        self.assertEqual(w['QQQ'].tolist(), [0, 0, 1, 0, 0, 1])
        self.assertEqual(w['BIL'].tolist(), [1, 1, 0, 1, 1, 0])
        self.assertEqual(w['BTC/USD'].tolist(), [0] * 6)  # a signal, never traded

    def test_missing_signal_is_bil_and_own_trend_comparator(self):
        w = _run([1, 1, 2, np.nan, 3, 4], window=2)
        self.assertEqual(w['QQQ'].tolist(), [0, 0, 1, 0, 0, 1])
        own = _run(1.0, qqq=[1, 1, 2, 2, 1, 3], window=2, signal='QQQ')
        self.assertEqual(own['QQQ'].tolist(), [0, 0, 1, 0, 0, 1])


class Comparator(unittest.TestCase):
    def test_books_dev_rows_only(self):
        from lab.research import registry
        from lab.research.studies import qqq_own_trend as q
        exp = registry.Experiment.load(q.EXPERIMENT)
        days = pd.date_range('2017-08-17', '2026-12-31', freq='B')
        close = pd.DataFrame({'QQQ': 100.0, 'BIL': 50.0, 'BTC/USD': 1.0}, index=days)
        close.loc['2026-10-24':, 'QQQ'] = 1e6  # a holdout row would show up as a huge return
        prices = {f: close.copy() for f in ('open', 'high', 'low', 'close')}
        prices['volume'] = close * 0 + 1
        out = q.study(exp, prices)['qqq_own_trend_dev']
        self.assertEqual(out['end'], '2026-10-23')
        self.assertLessEqual(out['cagr'], 0.0)


class LoadedSignal(unittest.TestCase):
    def test_yahoo_signal_aligned_to_sessions(self):
        # BTC daily incl. a weekend: Fri 2026-01-09 = 2, weekend 5, 5, Mon 2026-01-12 = 3
        btc = pd.Series([1, 1, 1, 1, 2, 5, 5, 3], index=pd.date_range('2026-01-05', periods=8, freq='D'), dtype=float)
        close = pd.DataFrame({'QQQ': 1.0, 'BIL': 1.0}, index=DAYS)
        w = s.crypto_signal_equity_yahoo({'close': close}, window=2, signal_loader=lambda _: btc)
        self.assertEqual(list(w.columns), ['QQQ', 'BIL'])
        # sessions Mon-Mon: 1, 1, 1, 1, 2, 3; 2-session means from day 1: 1, 1, 1, 1.5, 2.5
        self.assertEqual(w['QQQ'].tolist(), [0, 0, 0, 0, 1, 1])
        self.assertEqual(len(w), len(DAYS))

    def test_panel_signal_used_as_is(self):
        close = pd.DataFrame({'QQQ': [1, 1, 2, 2, 1, 3], 'BIL': 1.0}, index=DAYS, dtype=float)
        w = s.crypto_signal_equity_yahoo({'close': close}, window=2, signal='QQQ',
                                         signal_loader=lambda _: self.fail('no load'))
        self.assertEqual(w['QQQ'].tolist(), [0, 0, 1, 0, 0, 1])


if __name__ == '__main__':
    unittest.main()
