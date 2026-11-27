"""U.S. fuel prices (lab.macro.fuel): EIA series through FRED's CSV, each read on its own. No network."""
import json
import unittest
from datetime import datetime, timedelta, timezone

from lab.macro import fuel

WEEKLY = 'observation_date,GASREGW\n2026-09-14,4.319\n2026-09-21,4.40\n2026-09-28,4.465\n2026-10-05,4.354\n2026-10-12,4.331\n'
DAILY = 'observation_date,DGASNYH\n' + ''.join(f'2026-09-{d:02d},{3.2 + d / 100:.3f}\n' for d in range(1, 29)) + '2026-09-29,.\n'


def fetch(sid):
    if sid in ('GASREGW', 'GASDESW'):
        return WEEKLY
    if sid == 'DGASNYH':
        return DAILY
    raise OSError('down')


class Fuel(unittest.TestCase):
    def test_parse_skips_the_header_and_missing_values(self):
        rows = fuel.parse(DAILY)
        self.assertEqual(rows[0], ('2026-09-01', 3.21))
        self.assertEqual(rows[-1][0], '2026-09-28')  # '.' is a missing value, not a zero
        self.assertEqual(fuel.parse(''), [])

    def test_each_series_reads_on_its_own_with_its_changes_and_source(self):
        out = fuel.read(fetch)
        json.dumps(out)
        r = out['series']['retail_regular']
        self.assertEqual((r['status'], r['value'], r['date'], r['tier']), ('ok', 4.331, '2026-10-12', 1))
        self.assertEqual((r['change_1w'], r['change_4w']), (-0.023, 0.012))
        self.assertEqual(r['url'], 'https://fred.stlouisfed.org/series/GASREGW')
        s = out['series']['spot_nyh']
        self.assertEqual((s['value'], s['change_1w'], s['change_4w']), (3.48, 0.05, 0.2))
        self.assertEqual(out['series']['spot_gulf']['status'], 'error')  # one failed series does not sink the rest
        self.assertNotIn('value', out['series']['spot_gulf'])

    def test_the_route_serves_it(self):
        from unittest.mock import patch
        from terminal import marketdata
        with patch.object(fuel, 'read', return_value={'series': {}}):
            self.assertEqual(marketdata.handle('/api/fuel', ''), (200, {'series': {}}))


def chart(price=3.13, change=0.04, closes=None, symbol='RBOB Gasoline Dec 26'):
    # sessions stamp at 04:00 UTC (midnight New York); the quote is Fri Oct 23 2026 18:41 UTC (14:41 EDT)
    closes = closes if closes is not None else [3.0 + i / 100 for i in range(23)] + [None, 3.13]  # Sep 21 to Oct 23
    days = [datetime(2026, 9, 21, 4, tzinfo=timezone.utc) + timedelta(days=i + 2 * (i // 5)) for i in range(len(closes))]
    return {'chart': {'result': [{'meta': {'regularMarketPrice': price, 'regularMarketTime': 1792780872, 'gmtoffset': -14400,
                                           'fulldayChange': change, 'shortName': symbol},
                                  'timestamp': [int(d.timestamp()) for d in days],
                                  'indicators': {'quote': [{'close': closes}]}}]}}


class Futures(unittest.TestCase):
    def test_the_front_month_is_dated_and_timed_with_its_contract_and_changes(self):
        f = fuel.front(chart())
        self.assertEqual((f['value'], f['contract'], f['date'], f['as_of']),
                         (3.13, 'RBOB Gasoline Dec 26', '2026-10-23', '2026-10-23T18:41:12Z'))
        self.assertEqual(f['change_1d'], 0.04)  # the exchange's change on the contract's own prior settle
        self.assertEqual(f['previous'][0], {'date': '2026-10-21', 'value': 3.22})  # the empty Oct 22 bar is skipped
        self.assertEqual((f['change_1w'], f['change_4w']), (-0.05, 0.1))  # on Oct 15 (3.18) and Sep 24 (3.03)
        self.assertEqual(len(f['previous']), 20)
        no_day = fuel.front(chart(change=None))
        self.assertEqual(no_day['change_1d'], -0.09)  # else on the last settled session
        self.assertIsNone(fuel.front({'chart': {'result': []}}))
        self.assertIsNone(fuel.front(chart(price=None)))

    def test_the_read_carries_both_fronts_beside_eia_each_on_its_own(self):
        def quote(symbol):
            if symbol == 'CL=F':
                raise OSError('429')
            return chart()
        out = fuel.read(fetch, quote=quote)
        r = out['series']['rbob_front']
        self.assertEqual((r['status'], r['unit'], r['tier'], r['source']), ('ok', '$/gal', 2, 'NYMEX via Yahoo Finance'))
        self.assertEqual(r['url'], 'https://finance.yahoo.com/quote/RB%3DF')
        self.assertEqual(out['series']['wti_front']['status'], 'error')
        self.assertEqual(out['series']['wti_front']['unit'], '$/bbl')
        self.assertEqual(out['series']['retail_regular']['status'], 'ok')
        self.assertNotIn('wti_front', fuel.read(fetch)['series'])  # an injected EIA fetch never reaches Yahoo


class History(unittest.TestCase):
    def test_a_sparkline_is_the_past_year_thinned_or_the_last_rows(self):
        from datetime import date, timedelta
        daily = [((date(2025, 1, 1) + timedelta(i)).isoformat(), float(i)) for i in range(600)]
        h = fuel.history(daily)
        self.assertEqual((len(h), h[-1]), (26, ['2026-08-23', 599.0]))  # ends on the latest row
        self.assertGreaterEqual(h[0][0], '2025-08-23')  # within the past year
        self.assertEqual([d for d, _ in h], sorted(d for d, _ in h))  # oldest first
        monthly = [(f'{2020 + i // 12}-{i % 12 + 1:02d}-01', float(i)) for i in range(40)]
        self.assertEqual(fuel.history(monthly), [[d, v] for d, v in monthly[-26:]])  # a year holds 12: the last 26 rows
        self.assertEqual(fuel.history([]), [])


if __name__ == '__main__':
    unittest.main()
