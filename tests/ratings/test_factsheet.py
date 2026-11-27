"""The rater's fact sheet (lab.ratings.factsheet, #2478): known numbers on synthetic bars, no look-ahead, and the same
inputs giving the same bytes."""
import math
import unittest
from datetime import date

import pandas as pd

from lab.ratings import factsheet


def frame(closes, end='2026-11-13'):
    index = pd.bdate_range(end=end, periods=len(closes))
    return pd.DataFrame({'close': closes, 'volume': [1e6] * len(closes)}, index=index)


def value(sheet, fact_id):
    return next(f['value'] for f in sheet['facts'] if f['id'] == fact_id)


class Sheet(unittest.TestCase):
    def setUp(self):
        # 300 bars: up 0.1% a day, then the last day +5%. SPY flat, the sector ETF up 0.05% a day.
        closes = [100 * 1.001 ** i for i in range(299)]
        closes.append(closes[-1] * 1.05)
        self.bars = frame(closes)
        self.spy = frame([400.0] * 300)
        self.sector = frame([50 * 1.0005 ** i for i in range(300)])
        self.headlines = [
            {'id': 'n1', 'at': '2026-11-12T13:00:00Z', 'headline': 'Acme beats', 'symbols': ['ACME']},
            {'id': 'n2', 'at': '2026-11-14T13:00:00Z', 'headline': 'From the future', 'symbols': ['ACME']},
            {'id': 'n3', 'at': '2026-11-10T13:00:00Z', 'headline': 'Other name', 'symbols': '["ZZZ"]'},
            {'id': 'n4', 'at': '2026-11-01T13:00:00Z', 'headline': 'UBS Upgrades Acme to Buy', 'symbols': '["ACME"]'}]
        self.calls = [{'symbol': 'ACME', 'firm': 'UBS', 'action': 'upgrade', 'from': None, 'to': 'buy',
                       'bucket': 'Buy', 'at': '2026-11-01T13:00:00Z', 'source_id': 'n4'},
                      {'symbol': 'ACME', 'firm': 'Mizuho', 'action': 'downgrade', 'from': None, 'to': 'sell',
                       'bucket': 'Sell', 'at': '2026-11-20T13:00:00Z', 'source_id': 'n9'}]

    def sheet(self, asof=date(2026, 11, 13), **kw):
        return factsheet.build('ACME', self.bars, self.spy, asof, sector_bars=self.sector, name='Acme',
                               sector='Technology', headlines=self.headlines, calls=self.calls,
                               next_earnings='2026-12-02', **kw)

    def test_known_numbers(self):
        sheet = self.sheet()
        self.assertAlmostEqual(value(sheet, 'px.ret_1m'), round(1.001 ** 20 * 1.05 - 1, 4))
        self.assertAlmostEqual(value(sheet, 'px.rel_spy_1m'), round(1.001 ** 20 * 1.05 - 1, 4))
        self.assertAlmostEqual(value(sheet, 'px.rel_sector_3m'),
                               round((1.001 ** 62 * 1.05 - 1) - (1.0005 ** 63 - 1), 4))
        self.assertEqual(value(sheet, 'px.range_52w'), 1.0)
        self.assertEqual(value(sheet, 'px.dd_12m'), 0.0)
        self.assertGreater(value(sheet, 'px.move_1d_sigma'), 2)  # the +5% day is an event
        self.assertEqual(value(sheet, 'cal.next_earnings'), '2026-12-02')
        self.assertEqual(value(sheet, 'street.consensus'), {'Buy': 1, 'Hold': 0, 'Sell': 0})
        self.assertEqual(value(sheet, 'street.n4'), 'buy')

    def test_nothing_after_asof(self):
        sheet = self.sheet(asof=date(2026, 11, 12))
        self.assertNotIn('news.n2', factsheet.ids(sheet))
        self.assertIn('news.n1', factsheet.ids(sheet))  # 2026-11-12 13:00 is on asof: in
        self.assertEqual(value(self.sheet(asof=date(2026, 11, 12)), 'px.close'),
                         round(100 * 1.001 ** 298, 4))  # the +5% bar on the 13th is not seen
        ids = factsheet.ids(self.sheet())
        self.assertTrue({'news.n1', 'news.n4', 'street.n4'} <= ids)
        self.assertFalse({'news.n2', 'news.n3', 'street.n9'} & ids)

    def test_byte_identical(self):
        self.assertEqual(factsheet.render(self.sheet()), factsheet.render(self.sheet()))
        shuffled = list(reversed(self.headlines))
        other = factsheet.build('ACME', self.bars, self.spy, date(2026, 11, 13), sector_bars=self.sector,
                                name='Acme', sector='Technology', headlines=shuffled, calls=self.calls[::-1],
                                next_earnings='2026-12-02')
        self.assertEqual(factsheet.render(other), factsheet.render(self.sheet()))

    def test_coin_has_no_sector_and_uses_its_benchmark(self):
        sheet = factsheet.build('ETH/USD', self.bars, self.spy, date(2026, 11, 13), bench_name='btc', periods=365)
        ids = factsheet.ids(sheet)
        self.assertIn('px.rel_btc_12m', ids)
        self.assertFalse([i for i in ids if 'sector' in i])
        daily = self.bars['close'].pct_change().dropna().tail(60).std()
        self.assertAlmostEqual(value(sheet, 'px.vol_60d'), round(daily * math.sqrt(365), 4))

    def test_flat_prices_have_no_sigma_move(self):
        sheet = factsheet.build('FLAT', frame([10.0] * 100), self.spy, date(2026, 11, 13))
        self.assertIsNone(value(sheet, 'px.move_1d_sigma'))  # zero volatility: no move counts as an event

    def test_short_history_gives_none_not_a_guess(self):
        sheet = factsheet.build('NEW', frame([10.0, 11.0]), self.spy, date(2026, 11, 13))
        self.assertIsNone(value(sheet, 'px.ret_12m'))
        self.assertIsNone(value(sheet, 'px.vol_60d'))


if __name__ == '__main__':
    unittest.main()
