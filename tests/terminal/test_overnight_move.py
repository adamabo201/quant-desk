"""#2916 step 1: each planned stock or ETF order shows its 24/7 move since the prior close (display only)."""
import unittest
from datetime import datetime, timezone

from terminal import service

AT = datetime(2026, 11, 20, 13, 0, tzinfo=timezone.utc)  # 08:00 New York
BLOCK = {'as_of': '2026-11-20T12:55:00Z', 'reference_skipped': {'MU': 'no_reference: no bar for 2026-11-19'},
         'symbols': {'QQQ': {'overnight_gap_bp': 85.2, 'venue': 'bybit', 'token_symbol': 'QQQXUSDT',
                             'prev_close_date': '2026-11-19'}}}


class OvernightMove(unittest.TestCase):
    def test_a_buy_after_a_rise_moved_against_the_plan_and_a_sell_for_it(self):
        buy = service.overnight_move('QQQ', 'buy', BLOCK, AT)
        self.assertEqual((buy['gap_bp'], buy['bp'], buy['venue'], buy['token'], buy['close_date'], buy['stale']),
                         (85.2, -85.2, 'bybit', 'QQQXUSDT', '2026-11-19', False))
        self.assertEqual(service.overnight_move('qqq', 'sell', BLOCK, AT)['bp'], 85.2)

    def test_an_old_reading_is_stale_and_a_missing_one_is_never_zero(self):
        self.assertTrue(service.overnight_move('QQQ', 'buy', BLOCK, datetime(2026, 11, 20, 13, 30, tzinfo=timezone.utc))['stale'])
        self.assertEqual(service.overnight_move('MU', 'buy', BLOCK, AT),
                         {'bp': None, 'reason': 'no 24/7 move: no_reference: no bar for 2026-11-19'})
        self.assertEqual(service.overnight_move('GLD', 'buy', BLOCK, AT), {'bp': None, 'reason': 'not tokenized'})
        self.assertEqual(service.overnight_move('NVDA', 'buy', BLOCK, AT), {'bp': None, 'reason': 'no 24/7 mark'})
        self.assertIn('unreadable', service.overnight_move('QQQ', 'buy', {'error': 'OSError: down'}, AT)['reason'])

    def test_no_read_yet_says_so_on_a_tokenized_symbol_only(self):
        block = {'symbols': {}, 'as_of': None, 'pending': service.TOKENIZED_PENDING}
        self.assertEqual(service.overnight_move('QQQ', 'buy', block, AT),
                         {'bp': None, 'reason': f'24/7 marks {service.TOKENIZED_PENDING}'})
        self.assertEqual(service.overnight_move('GLD', 'buy', block, AT), {'bp': None, 'reason': 'not tokenized'})

    def test_the_plan_carries_it_on_each_stock_order(self):
        preview = {'at': '2026-11-20T12:58:00Z', 'value': {'computed_at': '2026-11-20T12:58:00Z', 'sleeves': {},
                                                           'orders': [{'symbol': 'QQQ', 'side': 'buy', 'qty': 3}]}}
        plan = service.slim_plan(preview, at=AT.isoformat(), tokenized=BLOCK)
        self.assertEqual(plan['value']['orders'][0]['overnight']['bp'], -85.2)
        self.assertNotIn('overnight', service.slim_plan(preview, at=AT.isoformat())['value']['orders'][0])


if __name__ == '__main__':
    unittest.main()
