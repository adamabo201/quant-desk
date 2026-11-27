"""The chart drawer's context on /api/bars (lab/desk/markets/chart.py, terminal/marketdata.bars_view; docs/product/ui-spec.md
Overhaul 2026-10-30, New payload fields 4): range, fill markers, idea levels, catalysts and the benchmark. Synthetic
bars and fills; ``bars`` is replaced, so no request leaves the process."""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.desk.markets import chart

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / 'terminal') not in sys.path:
    sys.path.insert(0, str(ROOT / 'terminal'))
import marketdata  # noqa: E402  terminal/marketdata.py


def ts(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


BARS = [{'t': ts(f'2026-10-{d:02d}T20:00:00'), 'o': 100.0, 'h': 101.0, 'l': 99.0, 'c': 100.0 + d, 'v': 1.0} for d in range(1, 30)]
FILLS = [{'id': 1, 'symbol': 'SPY', 'side': 'buy', 'qty': 2, 'price': 95.0, 'at': '2026-09-20T15:00:00+00:00', 'order_id': 'o1'},
         {'id': 2, 'symbol': 'SPY', 'side': 'buy', 'qty': 1, 'price': 105.0, 'at': '2026-10-05T15:00:00+00:00', 'order_id': 'o2'},
         {'id': 3, 'symbol': 'SPY', 'side': 'sell', 'qty': 3, 'price': 110.0, 'at': '2026-10-20T15:00:00+00:00', 'order_id': 'o3'},
         {'id': 4, 'symbol': 'QQQ', 'side': 'buy', 'qty': 1, 'price': 1.0, 'at': '2026-10-06T15:00:00+00:00'}]
IDEAS = {'at': '2026-10-10T12:00:00+00:00', 'ideas': [{'id': 'i1', 'venue': 'alpaca', 'symbol': 'SPY', 'side': 'long',
                                                       'stop_pct': 5.0, 'target_pct': 10.0}]}
SCHEDULE = [{'key': 'cpi', 'label': 'CPI', 'importance': 3, 'at': '2026-10-15T12:30:00Z', 'source_url': 'https://www.bls.gov/'},
            {'key': 'minor', 'label': 'Minor', 'importance': 1, 'at': '2026-10-16T12:30:00Z'},
            {'key': 'old', 'label': 'Old', 'importance': 3, 'at': '2026-08-01T12:30:00Z'},
            {'key': 'far', 'label': 'Far', 'importance': 3, 'at': '2026-12-30T12:30:00Z'}]


class Ranges(unittest.TestCase):
    def test_each_range_maps_to_an_alpaca_timeframe_and_count(self):
        self.assertEqual(chart.range_params('1D', True), ('5Min', 288))
        self.assertEqual(chart.range_params('1D', False), ('5Min', 78))
        self.assertEqual(chart.range_params('5Y', False), ('1Week', 261))
        self.assertEqual(chart.range_params('YTD', False, date(2026, 10, 30)), ('1Day', 209))
        self.assertEqual(chart.range_params('YTD', True, date(2026, 1, 2)), ('1Day', 10))
        with self.assertRaises(ValueError):
            chart.range_params('2W', False)
        for r in chart.RANGES:
            tf, n = chart.range_params(r, False, date(2026, 10, 30))
            self.assertIn(tf, marketdata.TIMEFRAMES)
            self.assertTrue(10 <= n <= 1000)


class Context(unittest.TestCase):
    def test_markers_class_entries_and_exits_against_the_position_before_the_window(self):
        m = chart.markers(FILLS, 'SPY', BARS[0]['t'], BARS[-1]['t'])
        self.assertEqual([(x['kind'], x['side'], x['qty'], x['order_ref']) for x in m],
                         [('entry', 'buy', 1.0, 'o2'), ('exit', 'sell', 3.0, 'o3')])  # the September buy is outside

    def test_levels_price_the_idea_off_the_last_entry_and_say_when_there_is_none(self):
        marks = chart.markers(FILLS, 'SPY', None, None)
        lv = chart.levels(IDEAS, 'SPY', BARS, marks)
        self.assertEqual((lv['stop'], lv['target'], lv['fair_value'], lv['status']), (99.75, 115.5, None, 'ok'))
        self.assertEqual(lv['reference_basis'], 'last entry fill')
        lv = chart.levels(IDEAS, 'SPY', BARS, [])  # no fill: the first bar after the idea (Oct 10 close 110)
        self.assertEqual((lv['stop'], lv['target']), (104.5, 121.0))
        self.assertEqual(chart.levels(IDEAS, 'QQQ', BARS, [])['stop'], None)
        self.assertEqual(chart.levels(None, 'SPY', BARS, [])['status'], 'not_served')

    def test_catalysts_keep_important_releases_in_the_window_and_mark_a_failed_table(self):
        rows, meta = chart.catalysts(SCHEDULE, {'status': 'ok', 'reports': {'SPY': {'date': '2026-11-05', 'timing': 'amc'}}},
                                     'SPY', BARS[0]['t'], BARS[-1]['t'], False)
        self.assertEqual([(r['kind'], r['label']) for r in rows], [('macro', 'CPI'), ('earnings', 'Earnings (amc)')])
        self.assertEqual(meta['status'], 'ok')
        rows, meta = chart.catalysts(None, {'status': 'no_key'}, 'SPY', BARS[0]['t'], BARS[-1]['t'], False)
        self.assertEqual((rows, meta['status']), ([], 'failed'))
        self.assertIn('earnings: no_key', meta['gaps'])

    def test_benchmark_symbol(self):
        self.assertEqual([chart.benchmark_symbol(s) for s in ('AAPL', 'SPY', 'ETH/USD', 'BTC/USD')],
                         ['SPY', 'QQQ', 'BTC/USD', 'ETH/USD'])


class BarsView(unittest.TestCase):
    def setUp(self):
        marketdata._cache.clear()
        self.addCleanup(marketdata._cache.clear)
        self.asked = []

        def fake_bars(symbol, tf='1Hour', limit=300):
            self.asked.append((symbol, tf, limit))
            if symbol == 'QQQ' and self.fail_bench:
                raise marketdata.MarketError(502, 'upstream_error', 'HTTPError')
            return {'symbol': symbol, 'tf': tf, 'bars': BARS, 'feed': 'SIP', 'at': '2026-10-30T12:00:00+00:00'}
        p = patch.object(marketdata, 'bars', side_effect=fake_bars)
        p.start()
        self.addCleanup(p.stop)
        self.fail_bench = False

    def test_without_range_the_response_is_unchanged(self):
        out = marketdata.bars_view('SPY', '1Day', 50)
        self.assertEqual(self.asked, [('SPY', '1Day', 50)])
        self.assertNotIn('markers', out)

    def test_range_adds_markers_levels_catalysts_and_benchmark(self):
        out = marketdata.bars_view('SPY', rng='6M', compare=True,
                                   inputs=lambda s: {'fills': FILLS, 'ideas': IDEAS, 'schedule': SCHEDULE, 'earnings': {'status': 'no_key'}})
        self.assertEqual(self.asked, [('SPY', '1Day', 126), ('QQQ', '1Day', 126)])
        self.assertEqual(out['range'], '6M')
        self.assertEqual(len(out['markers']), 2)
        self.assertEqual(out['levels']['stop'], 99.75)
        self.assertEqual([c['label'] for c in out['catalysts']], ['CPI'])
        self.assertEqual(out['benchmark']['symbol'], 'QQQ')
        self.assertEqual(out['benchmark']['bars'][0], {'t': BARS[0]['t'], 'c': BARS[0]['c']})
        self.assertEqual({k: v['status'] for k, v in out['context'].items()}, {'markers': 'ok', 'levels': 'ok', 'catalysts': 'ok'})

    def test_a_failed_ledger_or_benchmark_reads_failed_never_an_empty_ok(self):
        self.fail_bench = True
        out = marketdata.bars_view('SPY', rng='1M', compare=True,
                                   inputs=lambda s: {'fills': None, 'fills_error': 'OperationalError', 'ideas': None,
                                                     'schedule': SCHEDULE, 'earnings': None})
        self.assertEqual(out['context']['markers'], {'status': 'failed', 'error': 'OperationalError',
                                                     'source': 'desk ledger fills (lab/ledger.py)', 'as_of': out['context']['markers']['as_of']})
        self.assertEqual(out['levels']['status'], 'not_served')
        self.assertEqual((out['benchmark']['status'], out['benchmark']['bars']), ('failed', []))

    def test_a_bad_range_is_a_400(self):
        with self.assertRaises(marketdata.MarketError) as e:
            marketdata.bars_view('SPY', rng='2W')
        self.assertEqual((e.exception.status, e.exception.code), (400, 'bad_range'))


if __name__ == '__main__':
    unittest.main()
