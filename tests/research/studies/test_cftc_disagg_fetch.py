"""The CFTC fetch for queue row 41 keeps only the pre-registered codes and counts coverage. Offline."""
from __future__ import annotations

import io
import unittest
import zipfile

from lab.research.studies import cftc_disagg_fetch as fetch

HEADER = ('Market_and_Exchange_Names,As_of_Date_In_Form_YYMMDD,Report_Date_as_YYYY-MM-DD,CFTC_Contract_Market_Code,'
          'Open_Interest_All,Prod_Merc_Positions_Long_All,Prod_Merc_Positions_Short_All\n')


def _zip(rows: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('f_year.txt', HEADER + rows)
    return buf.getvalue()


class Fetch(unittest.TestCase):
    def test_keeps_wanted_codes_and_dedupes_dates(self):
        a = _zip('"GOLD - COMMODITY EXCHANGE INC.",260106,2026-01-06,088691,500,10,40\n'
                 '"CORN - CHICAGO BOARD OF TRADE",260106,2026-01-06,002602,900,1,2\n')
        b = _zip('"GOLD - COMMODITY EXCHANGE INC.",260106,2026-01-06,088691,500,11,41\n'
                 '"GOLD - COMMODITY EXCHANGE INC.",251230,2025-12-30,088691,480,9,38\n')
        got = fetch.collect(lambda u: {'a': a, 'b': b}[u], ['a', 'b'])
        self.assertEqual(got['088691'], [['2025-12-30', 9.0, 38.0, 480.0, 'GOLD - COMMODITY EXCHANGE INC.'],
                                         ['2026-01-06', 11.0, 41.0, 500.0, 'GOLD - COMMODITY EXCHANGE INC.']])
        self.assertNotIn('002602', got)
        self.assertEqual(got['067651'], [])

    def test_coverage_stop(self):
        span = ('2026-01-06', '2026-01-27')  # four Tuesdays
        self.assertEqual(fetch.tuesdays(span), 4)
        series = {c: [] for c in fetch.CODES.values()}
        series['088691'] = [[d, 1, 2, 3, 'g'] for d in ('2026-01-06', '2026-01-13', '2026-01-20', '2026-01-27')]
        cov = fetch.coverage(series, span)
        self.assertTrue(cov['GLD']['ok'])
        self.assertFalse(cov['USO']['ok'])

    def test_file_without_the_columns_is_skipped(self):
        blob = _zip('')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('readme.txt', 'nothing here\n')
        self.assertEqual(fetch.parse(buf.getvalue(), {'088691'}), [])
        self.assertEqual(fetch.parse(blob, {'088691'}), [])


if __name__ == '__main__':
    unittest.main()
