"""lab.accounting.short_costs: short dividends and stressed borrow recorded beside the model NAV (ADR 0019 OD6)."""
import unittest
from unittest import mock

from lab.trading import live
from lab.accounting import short_costs


def _sleeve(shares, marks, capital=10_000.0, nav=1.0):
    return {'shares': shares, 'marks': marks, 'capital': capital, 'nav': nav}


class Record(unittest.TestCase):
    def test_first_session_sets_the_baseline_only(self):
        j = {}
        out = short_costs.record(j, 'ls', _sleeve({'XLU': -10}, {'XLU': 80.0}), 1.0, '2026-10-13', '2026-10-14T14:00:00+00:00',
                                 dividends=self.fail)
        self.assertEqual(out['borrow_usd'], 0.0)
        self.assertEqual(out['nav'], 1.0)
        self.assertEqual(out['review_at'], '2026-11-11')
        self.assertEqual(j['short_costs']['ls']['through'], '2026-10-13')

    def test_borrow_and_dividends_are_charged_beside_the_model_nav(self):
        j = {}
        prev = _sleeve({'XLU': -10, 'SPY': 5, 'AAPL': -2}, {'XLU': 80.0, 'SPY': 600.0, 'AAPL': 250.0})
        short_costs.record(j, 'ls', prev, 1.0, '2026-10-09', '2026-10-14T14:00:00+00:00', dividends=self.fail)
        calls = []

        def divs(symbol, after, through):
            calls.append((symbol, str(after), str(through)))
            return [('2026-10-12', 0.5)] if symbol == 'XLU' else []
        out = short_costs.record(j, 'ls', prev, 1.01, '2026-10-12', '2026-10-15T14:00:00+00:00', dividends=divs)
        self.assertEqual(calls, [('AAPL', '2026-10-09', '2026-10-12'), ('XLU', '2026-10-09', '2026-10-12')])  # shorts only
        borrow = 10 * 80 * 0.01 * 3 / 365 + 2 * 250 * 0.03 * 3 / 365  # ETF and stock rates, 3 calendar days
        self.assertAlmostEqual(out['borrow_usd'], borrow, places=4)
        self.assertAlmostEqual(out['dividends_usd'], 5.0)
        self.assertAlmostEqual(out['nav'], 1.01 - (borrow + 5.0) / 10_000, places=8)
        self.assertEqual(out['model_nav'], 1.01)
        self.assertEqual(out['sessions'], 1)
        rec = j['short_costs']['ls']['records'][-1]
        self.assertEqual([s['symbol'] for s in rec['shorts']], ['AAPL', 'XLU'])

    def test_compounds_on_the_model_step(self):
        j = {}
        prev = _sleeve({'XLU': -10}, {'XLU': 100.0})
        short_costs.record(j, 'ls', prev, 1.0, '2026-10-01', '2026-10-14T14:00:00+00:00')
        short_costs.record(j, 'ls', prev, 1.1, '2026-10-02', '2026-10-15T14:00:00+00:00', dividends=lambda *a: [])
        out = short_costs.record(j, 'ls', prev, 0.99, '2026-10-03', '2026-10-16T14:00:00+00:00', dividends=lambda *a: [])
        b = 10 * 100 * 0.01 / 365 / 10_000
        self.assertAlmostEqual(out['nav'], (1.1 - b) * (0.99 / 1.1 - b), places=10)
        self.assertAlmostEqual(out['peak'], 1.1 - b, places=10)
        self.assertLess(out['drawdown'], 0)

    def test_a_rerun_on_the_same_closes_books_nothing(self):
        j = {}
        prev = _sleeve({'XLU': -10}, {'XLU': 100.0})
        short_costs.record(j, 'ls', prev, 1.0, '2026-10-01', '2026-10-14T14:00:00+00:00')
        short_costs.record(j, 'ls', prev, 1.0, '2026-10-02', '2026-10-15T14:00:00+00:00', dividends=lambda *a: [])
        before = j['short_costs']['ls']['borrow_usd']
        short_costs.record(j, 'ls', prev, 1.0, '2026-10-02', '2026-10-16T14:00:00+00:00', dividends=self.fail)
        self.assertEqual(j['short_costs']['ls']['borrow_usd'], before)

    def test_a_failed_read_is_unavailable_never_zero_and_skips_the_rest(self):
        j = {}
        prev = _sleeve({'XLU': -10, 'XLP': -10}, {'XLU': 100.0, 'XLP': 80.0})
        short_costs.record(j, 'ls', prev, 1.0, '2026-10-01', '2026-10-14T14:00:00+00:00')
        calls = []

        def down(symbol, *a):
            calls.append(symbol)
            raise TimeoutError
        out = short_costs.record(j, 'ls', prev, 1.0, '2026-10-02', '2026-10-15T14:00:00+00:00', dividends=down)
        self.assertEqual(calls, ['XLP'])  # the second read is skipped
        self.assertEqual(out['dividends_unavailable'], 2)
        shorts = j['short_costs']['ls']['records'][-1]['shorts']
        self.assertEqual({s['dividends'] for s in shorts}, {'unavailable'})
        self.assertGreater(out['borrow_usd'], 0)  # borrow needs no read

    def test_a_new_or_revived_sleeve_rebaselines(self):
        j = {}
        short_costs.record(j, 'ls', _sleeve({'XLU': -10}, {'XLU': 100.0}), 0.9, '2026-10-01', '2026-10-14T14:00:00+00:00')
        out = short_costs.record(j, 'ls', None, 1.0, '2026-10-05', '2026-10-15T14:00:00+00:00', dividends=self.fail)
        self.assertEqual(out['nav'], 1.0)
        self.assertEqual(out['model_nav'], 1.0)
        self.assertEqual(out['through'], '2026-10-05')

    def test_view_serves_summaries_without_records(self):
        j = {}
        short_costs.record(j, 'ls', _sleeve({}, {}), 1.0, '2026-10-01', '2026-10-14T14:00:00+00:00')
        v = short_costs.view(j['short_costs'])
        self.assertIn('basis', v)
        self.assertNotIn('records', v['sleeves']['ls'])
        self.assertEqual(short_costs.view(None)['sleeves'], {})


class Yahoo(unittest.TestCase):
    def test_reads_ex_dates_inside_the_window(self):
        body = (b'{"chart":{"result":[{"events":{"dividends":{"1":{"amount":0.37,"date":1758547800},'
                b'"2":{"amount":0.4,"date":1750685400}}}}]}}')
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = body
        from datetime import date
        with mock.patch('urllib.request.urlopen', return_value=resp):
            out = short_costs.yahoo_dividends('XLE', date(2025, 9, 19), date(2025, 9, 22))
        self.assertEqual(out, [('2025-09-22', 0.37)])


class TraderHook(unittest.TestCase):
    def test_a_failure_never_reaches_the_session(self):
        with mock.patch.object(short_costs, 'record', side_effect=RuntimeError('boom')):
            live._short_costs({}, 'ls', {}, 1.0, '2026-10-01', '2026-10-14T14:00:00+00:00')  # logged, not raised


if __name__ == '__main__':
    unittest.main()
