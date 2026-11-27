"""#2030: figures the terminal and jobs computed in several places are served once from the server.

* ``alphas[].vs_tbills``: each sleeve's fill return against T-bills accrued once by ``lab.research.drift`` (FRED DTB3,
  actual/365), source and basis named, instead of the UI multiplying today's 3-month yield by days/365.
* ``alphas[].name`` and ``alphas[].short`` from the one table ``lab.desk.alphas.LABELS``, which ``lab.desk.regime`` reads.
"""
from __future__ import annotations

import inspect
import unittest
from datetime import date

from lab.research import drift
from lab.desk import alphas, regime
from tests.desk.test_alphas_held_planned import NOW, ROWS, SPECS, desk

RECORD = {'date': '2026-10-08', 'sleeve': 'etf-sma-trend', 'verdict': 'in_range', 'reason': None,
          'pnl_at': '2026-10-08T14:00:00+00:00', 'fill_return': 0.0123, 'cash_return': 0.004512, 'excess': 0.007788,
          'days': 41.0, 'percentile': 44.0}


def build(drifts=None):
    full, items = desk()
    return {a['id']: a for a in alphas.build(full, items, {'coins': []}, specs=SPECS, rows=ROWS, now=NOW, drifts=drifts)}


class VsTbills(unittest.TestCase):
    def test_each_sleeve_serves_the_drift_job_s_accrued_excess_with_its_source_and_basis(self):
        out = build({'etf-sma-trend': drift.view([RECORD])['etf-sma-trend']})
        v = out['etf-sma-trend']['vs_tbills']
        self.assertEqual((v['fill_return'], v['cash_return'], v['excess'], v['days']), (0.0123, 0.004512, 0.007788, 41.0))
        self.assertEqual((v['as_of'], v['reason']), ('2026-10-08T14:00:00+00:00', None))
        self.assertEqual(v['source'], 'FRED DTB3 (3-month T-bill, secondary market)')
        self.assertIn('actual/365', v['basis'])
        self.assertIsNone(out['etf-tsmom-ls']['vs_tbills'])  # no drift record: null, never a guess
        self.assertTrue(all('vs_tbills' in a for a in out.values()))  # one contract for every row

    def test_a_record_without_an_accrual_serves_null_numbers_and_its_reason(self):
        rec = {**RECORD, 'verdict': 'unavailable', 'cash_return': None, 'excess': None,
               'reason': 'T-bill rates (DTB3) do not cover 2026-09-01..2026-10-08'}
        v = alphas.vs_tbills(drift.view([rec])['etf-sma-trend'])
        self.assertEqual((v['cash_return'], v['excess'], v['days']), (None, None, None))
        self.assertEqual(v['reason'], rec['reason'])
        self.assertEqual(v['fill_return'], 0.0123)

    def test_the_accrual_is_simple_interest_on_actual_365(self):
        day = date(2026, 1, 5).toordinal()
        cash = drift.accrual([('2026-01-05', 0.0365)])
        self.assertAlmostEqual(cash(day, day + 10), 0.001)
        self.assertEqual(drift.DAY_COUNT, 365)


class SleeveNames(unittest.TestCase):
    def test_name_and_short_come_from_the_one_table(self):
        out = build()
        for sid in ('etf-sma-trend', 'etf-tsmom-ls', 'crypto-trend', 'crypto-trend-basket'):
            name, short, _ = alphas.LABELS[sid]
            self.assertEqual((out[sid]['name'], out[sid]['short']), (name, short))
        self.assertEqual(out['etf-tsmom-ls']['short'], 'ETF momentum L/S')
        self.assertTrue(all(a['short'] for a in out.values()))  # a scanner or research row's short is its name

    def test_regime_reads_the_table_and_keeps_no_map_of_its_own(self):
        self.assertIs(regime.SLEEVE_SHORT, alphas.SHORT)
        self.assertIs(regime.ANSWER_SLEEVE, alphas.WORD)
        src = inspect.getsource(regime)
        for label in ("'ETF momentum L/S'", "'Coin basket'", "'BTC/ETH trend'"):
            self.assertNotIn(label, src)


if __name__ == '__main__':
    unittest.main()
