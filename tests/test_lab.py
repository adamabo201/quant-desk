import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, metrics
from lab.strategies.library import turn_of_month, sma_trend


def prices(opens, closes, cols=('A',)):
    idx = pd.bdate_range('2020-01-01', periods=len(closes))
    o = pd.DataFrame(np.array(opens, float).reshape(len(opens), -1), idx, list(cols))
    c = pd.DataFrame(np.array(closes, float).reshape(len(closes), -1), idx, list(cols))
    return {'open': o, 'close': c, 'high': c, 'low': c}


class BacktestTiming(unittest.TestCase):
    def test_next_open_execution_skips_the_overnight_gap(self):
        # Signal fires at close of day 0; we buy at open of day 1 (101), sell never.
        p = prices([100, 101, 110], [100, 105, 110])
        target = pd.DataFrame({'A': [1.0, 1.0, 1.0]}, index=p['close'].index)
        r = backtest.run(p, target, 'next_open', 0).daily['gross']
        self.assertAlmostEqual(r.iloc[0], 105 / 101 - 1)          # day 1: intraday only
        self.assertAlmostEqual(r.iloc[1], 110 / 105 - 1)          # day 2: full close-to-close

    def test_close_execution_captures_next_close_to_close(self):
        p = prices([100, 101, 110], [100, 105, 110])
        target = pd.DataFrame({'A': [1.0, 0.0, 0.0]}, index=p['close'].index)
        d = backtest.run(p, target, 'close', 0).daily
        self.assertEqual(d['gross'].iloc[0], 0)                   # entry day: trade at the close
        self.assertAlmostEqual(d['gross'].iloc[1], 105 / 100 - 1)
        self.assertEqual(len(d), 3)

    def test_no_lookahead_signal_on_same_bar(self):
        # A strategy that "knows" today's return must earn nothing from it.
        rng = np.random.default_rng(0)
        c = 100 * np.cumprod(1 + rng.normal(0, 0.01, 500))
        p = prices(c, c)
        today_up = (p['close'].pct_change() > 0).astype(float)
        r = backtest.run(p, today_up, 'next_open', 0).net
        self.assertLess(abs(metrics.newey_west_t(r)), 3)

    def test_costs_scale_with_turnover(self):
        p = prices([100] * 6, [100] * 6)
        flip = pd.DataFrame({'A': [1, 0, 1, 0, 1, 0]}, index=p['close'].index, dtype=float)
        d = backtest.run(p, flip, 'close', 10).daily
        self.assertAlmostEqual(d['cost'].sum(), d['turnover'].sum() * 10 / 1e4)
        self.assertEqual(d['turnover'].sum(), 5)  # includes the first entry

    def test_overnight_legs_pay_two_crossings_per_day(self):
        p = prices([100, 102, 104], [101, 103, 105])
        on = pd.DataFrame({'A': [1.0, 1.0, 1.0]}, index=p['close'].index)
        d = backtest.run(p, backtest.Legs(on, on * 0), cost_bps=1).daily
        self.assertAlmostEqual(d['gross'].iloc[1], 102 / 101 - 1)
        self.assertAlmostEqual(d['turnover'].iloc[1], 2.0)


class Strategies(unittest.TestCase):
    def test_turn_of_month_holds_last_and_first_days(self):
        idx = pd.bdate_range('2024-01-01', '2024-03-29')
        p = {'close': pd.DataFrame({'SPY': 1.0}, index=idx)}
        held = backtest.to_legs(turn_of_month(p, before=1, after=3), 'close').intraday['SPY']
        feb = held.loc['2024-01-31':'2024-02-06']
        self.assertEqual(feb.tolist(), [1, 1, 1, 1, 0])  # Jan 31, Feb 1-3 (bdays), then out

    def test_sma_trend_uses_only_past_prices(self):
        c = pd.DataFrame({'A': np.r_[np.linspace(100, 50, 50), np.linspace(50, 150, 50)]},
                         index=pd.bdate_range('2020-01-01', periods=100))
        w1 = sma_trend({'close': c}, window=10)
        w2 = sma_trend({'close': c.iloc[:60]}, window=10)
        pd.testing.assert_frame_equal(w1.iloc[:60], w2)


class DataCleaning(unittest.TestCase):
    def test_index_holiday_rows_dropped_and_gaps_filled(self):
        from lab.data.loaders import _clean
        idx = pd.to_datetime(['2026-05-22', '2026-05-25', '2026-05-26', '2026-05-27'])
        close = pd.DataFrame({'SPY': [1.0, np.nan, 1.1, 1.2], 'EFA': [2.0, np.nan, np.nan, 2.2],
                              '^VIX': [15.0, 16.0, 17.0, 18.0]}, idx)
        out = _clean({f: close.copy() for f in ('open', 'high', 'low', 'close', 'volume')})
        self.assertNotIn(pd.Timestamp('2026-05-25'), out['close'].index)       # ^VIX-only holiday row
        self.assertEqual(out['close'].loc['2026-05-26', 'EFA'], 2.0)            # interior gap -> flat day
        self.assertEqual(out['volume'].loc['2026-05-26', 'EFA'], 0.0)

    def test_no_backfill_before_listing(self):
        from lab.data.loaders import _clean
        idx = pd.bdate_range('2020-01-01', periods=3)
        close = pd.DataFrame({'SPY': [1.0, 1.1, 1.2], 'NEW': [np.nan, np.nan, 5.0]}, idx)
        out = _clean({f: close.copy() for f in ('open', 'high', 'low', 'close', 'volume')})
        self.assertTrue(out['close']['NEW'].iloc[:2].isna().all())


class BlockedHosts(unittest.TestCase):
    def test_http_451_is_remembered_and_never_retried(self):
        import io, urllib.error
        from unittest.mock import patch
        from lab.data import loaders as data
        calls = []

        def refuse(req, timeout=30):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 451, 'blocked', {}, io.BytesIO())
        with patch('urllib.request.urlopen', refuse), patch.object(data, '_BLOCKED', set()):
            for _ in range(3):
                with self.assertRaises(OSError):  # the HTTPError, then PermissionError once remembered
                    data._get_json('https://blocked.example/x')
        self.assertEqual(len(calls), 1)


class Metrics(unittest.TestCase):
    def test_dsr_penalizes_many_trials(self):
        rng = np.random.default_rng(1)
        r = pd.Series(rng.normal(0.0005, 0.01, 2000), index=pd.bdate_range('2010-01-01', periods=2000))
        few = metrics.dsr(r, list(rng.normal(0, 0.02, 3)))
        many = metrics.dsr(r, list(rng.normal(0, 0.02, 300)))
        self.assertGreater(few, many)
        self.assertAlmostEqual(metrics.psr(r), metrics.dsr(r, [0.03]), places=6)

    def test_crypto_annualization(self):
        idx = pd.date_range('2020-01-01', periods=100, freq='D')
        self.assertEqual(metrics.periods_per_year(idx), 365)
        self.assertEqual(metrics.periods_per_year(pd.bdate_range('2020-01-01', periods=100)), 252)


if __name__ == '__main__':
    unittest.main()
