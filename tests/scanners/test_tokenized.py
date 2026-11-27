"""Unit tests for tokenized stock overnight price discovery (lab.scanners.tokenized).

Mock fixtures only, zero network access.
"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from lab.scanners import tokenized

NY = ZoneInfo('America/New_York')


def mock_bybit_spot_payload():
    return {
        'retCode': 0,
        'result': {
            'category': 'spot',
            'list': [
                {
                    'symbol': 'SPYXUSDT',
                    'bid1Price': '582.40',
                    'ask1Price': '582.60',
                    'lastPrice': '582.50',
                    'volume24h': '15200.5',
                },
                {
                    'symbol': 'QQQXUSDT',
                    'bid1Price': '494.80',
                    'ask1Price': '495.20',
                    'lastPrice': '495.00',
                    'volume24h': '8400.0',
                },
                {
                    'symbol': 'AAPLXUSDT',
                    'bid1Price': '231.10',
                    'ask1Price': '231.30',
                    'lastPrice': '231.20',
                    'volume24h': '4200.0',
                },
                {
                    'symbol': 'TSLAXUSDT',
                    'bid1Price': '218.00',
                    'ask1Price': '218.40',
                    'lastPrice': '218.20',
                    'volume24h': '12500.0',
                },
                {
                    'symbol': 'NVDAXUSDT',
                    'bid1Price': '141.80',
                    'ask1Price': '142.20',
                    'lastPrice': '142.00',
                    'volume24h': '31000.0',
                },
            ],
        },
    }


def mock_okx_payload():
    return {
        'code': '0',
        'data': [
            {
                'instId': 'XSPY-USDT',
                'bidPx': '582.40',
                'askPx': '582.60',
                'last': '582.50',
            },
            {
                'instId': 'XQQQ-USDT',
                'bidPx': '494.80',
                'askPx': '495.20',
                'last': '495.00',
            },
        ],
    }


class TestTokenizedTiming(unittest.TestCase):
    def test_session_state_and_overnight_detection(self):
        # Pre-market: 08:00 ET Wednesday (2026-10-21)
        t_pre = datetime(2026, 10, 21, 12, 0, tzinfo=timezone.utc)  # 08:00 ET
        day, state = tokenized.session_state(t_pre)
        self.assertEqual(day, '2026-10-21')
        self.assertEqual(state, 'pre')
        self.assertTrue(tokenized.is_overnight(t_pre))

        # Regular session: 11:00 ET Wednesday
        t_open = datetime(2026, 10, 21, 15, 0, tzinfo=timezone.utc)  # 11:00 ET
        day, state = tokenized.session_state(t_open)
        self.assertEqual(state, 'open')
        self.assertFalse(tokenized.is_overnight(t_open))

        # After hours: 17:00 ET Wednesday
        t_after = datetime(2026, 10, 21, 21, 0, tzinfo=timezone.utc)  # 17:00 ET
        day, state = tokenized.session_state(t_after)
        self.assertEqual(state, 'after')
        self.assertTrue(tokenized.is_overnight(t_after))

        # Weekend: Saturday 12:00 ET (2026-10-24)
        t_weekend = datetime(2026, 10, 24, 16, 0, tzinfo=timezone.utc)
        day, state = tokenized.session_state(t_weekend)
        self.assertEqual(state, 'closed')
        self.assertTrue(tokenized.is_overnight(t_weekend))

        # NYSE Holiday: Independence Day observance 2026-07-03 (Friday)
        t_holiday = datetime(2026, 7, 3, 15, 0, tzinfo=timezone.utc)
        day, state = tokenized.session_state(t_holiday)
        self.assertEqual(state, 'holiday')
        self.assertTrue(tokenized.is_overnight(t_holiday))

    def test_reference_session_date(self):
        # 1. During Wednesday pre-market (2026-10-21 08:00 ET) -> previous session is Tuesday 2026-10-20
        t1 = datetime(2026, 10, 21, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(tokenized.reference_session_date(t1), date(2026, 10, 20))

        # 2. After Wednesday close (2026-10-21 17:00 ET) -> reference session is Wednesday 2026-10-21
        t2 = datetime(2026, 10, 21, 21, 0, tzinfo=timezone.utc)
        self.assertEqual(tokenized.reference_session_date(t2), date(2026, 10, 21))

        # 3. Weekend Sunday morning (2026-10-25 10:00 ET) -> reference session is Friday 2026-10-23
        t3 = datetime(2026, 10, 25, 14, 0, tzinfo=timezone.utc)
        self.assertEqual(tokenized.reference_session_date(t3), date(2026, 10, 23))

        # 4. Monday pre-market (2026-10-26 07:00 ET) -> reference session is Friday 2026-10-23
        t4 = datetime(2026, 10, 26, 11, 0, tzinfo=timezone.utc)
        self.assertEqual(tokenized.reference_session_date(t4), date(2026, 10, 23))


class TestTokenizedParsers(unittest.TestCase):
    def test_parse_bybit_spot(self):
        parsed = tokenized.parse_bybit_tickers(mock_bybit_spot_payload())
        self.assertIn('SPYXUSDT', parsed)
        spy = parsed['SPYXUSDT']
        self.assertEqual(spy['bid'], 582.40)
        self.assertEqual(spy['ask'], 582.60)
        self.assertEqual(spy['price'], 582.50)  # mid of 582.40 and 582.60
        self.assertEqual(spy['volume24h'], 15200.5)

    def test_parse_okx(self):
        parsed = tokenized.parse_okx_tickers(mock_okx_payload())
        self.assertIn('XSPY-USDT', parsed)
        self.assertEqual(parsed['XSPY-USDT']['price'], 582.50)


class TestTokenizedGapCalculations(unittest.TestCase):
    def test_gap_computation_and_dispersion(self):
        tokenized_quotes = {
            'SPY': {'symbol': 'SPY', 'price': 582.50, 'bid': 582.4, 'ask': 582.6, 'token_symbol': 'SPYUSDT'},
            'QQQ': {'symbol': 'QQQ', 'price': 495.00, 'bid': 494.8, 'ask': 495.2, 'token_symbol': 'QQQUSDT'},
            'NVDA': {'symbol': 'NVDA', 'price': 142.00, 'bid': 141.8, 'ask': 142.2, 'token_symbol': 'NVDAUSDT'},
        }
        # Official previous closes
        prev_closes = {
            'SPY': 580.00,   # +2.50 on 580 -> +43.1 bp (bullish)
            'QQQ': 494.00,   # +1.00 on 494 -> +20.2 bp (bullish)
            'NVDA': 142.20,  # -0.20 on 142.20 -> -14.1 bp (neutral under 15 bp threshold)
        }

        gaps = tokenized.compute_overnight_gaps(tokenized_quotes, prev_closes, threshold_bp=15.0)

        self.assertEqual(gaps['symbols']['SPY']['direction'], 'bullish')
        self.assertEqual(gaps['symbols']['SPY']['overnight_gap_bp'], 43.1)

        self.assertEqual(gaps['symbols']['QQQ']['direction'], 'bullish')
        self.assertEqual(gaps['symbols']['QQQ']['overnight_gap_bp'], 20.2)

        self.assertEqual(gaps['symbols']['NVDA']['direction'], 'neutral')
        self.assertEqual(gaps['symbols']['NVDA']['overnight_gap_bp'], -14.1)

        # Average gap: (43.1 + 20.2 - 14.1) / 3 = 16.4 bp
        self.assertEqual(gaps['mean_gap_bp'], 16.4)
        self.assertEqual(gaps['composite_direction'], 'bullish')
        self.assertTrue(gaps['gap_dispersion'] > 0.0)

    def test_bearish_basket_and_empty_handling(self):
        tokenized_quotes = {
            'SPY': {'symbol': 'SPY', 'price': 570.0, 'token_symbol': 'SPYUSDT'},
        }
        prev_closes = {'SPY': 580.0}  # -1.72% -> -172.4 bp
        gaps = tokenized.compute_overnight_gaps(tokenized_quotes, prev_closes, threshold_bp=15.0)
        self.assertEqual(gaps['symbols']['SPY']['direction'], 'bearish')
        self.assertEqual(gaps['composite_direction'], 'bearish')
        self.assertEqual(gaps['gap_dispersion'], 0.0)

        # Empty closes
        empty = tokenized.compute_overnight_gaps({}, {})
        self.assertEqual(empty['composite_direction'], 'neutral')
        self.assertEqual(empty['mean_gap_bp'], 0.0)


class TestTokenizedSignalsWorkflow(unittest.TestCase):
    def test_gap_signals_end_to_end(self):
        def mock_get(url):
            return mock_bybit_spot_payload()

        prev_closes = {
            'SPY': 580.00,
            'QQQ': 493.00,
            'AAPL': 231.00,
            'TSLA': 220.00,
            'NVDA': 140.00,
        }
        fixed_now = datetime(2026, 10, 21, 12, 0, tzinfo=timezone.utc)  # Wednesday pre-market

        sig = tokenized.gap_signals(
            symbols=('SPY', 'QQQ', 'AAPL', 'TSLA', 'NVDA'),
            venue='bybit',
            now=fixed_now,
            get=mock_get,
            prev_closes=prev_closes,
            threshold_bp=15.0,
        )

        self.assertEqual(sig['venue'], 'bybit')
        self.assertEqual(sig['session_state'], 'pre')
        self.assertTrue(sig['is_overnight'])
        self.assertEqual(sig['ref_session_date'], '2026-10-20')
        self.assertIn('SPY', sig['symbols'])
        self.assertIn('NVDA', sig['symbols'])

        # Formatted previews
        preview = sig['formatted_preview']
        self.assertIn('Overnight Tokenized', preview)
        self.assertIn('SPY', preview)

        bullet = tokenized.format_brief_bullet(sig)
        self.assertIn('- Overnight Tokenized Gap:', bullet)

    def test_plan_overnight_orders(self):
        signals = {
            'symbols': {
                'SPY': {'tokenized_mark': 585.0, 'overnight_gap_bp': 120.0, 'ticker': 'SPYXUSDT', 'venue': 'bybit', 'corroborated': True},
                'TSLA': {'tokenized_mark': 210.0, 'overnight_gap_bp': -180.0, 'ticker': 'TSLAXUSDT', 'venue': 'bybit', 'corroborated': True},
                'AAPL': {'tokenized_mark': 230.0, 'overnight_gap_bp': 30.0, 'ticker': 'AAPLXUSDT', 'venue': 'bybit', 'corroborated': True},  # below threshold
            }
        }
        orders = tokenized.plan_overnight_orders(signals, max_order_usd=3000.0, min_gap_bp=100.0)
        self.assertEqual(len(orders), 2)  # AAPL excluded
        by_sym = {o['symbol']: o for o in orders}

        self.assertEqual(by_sym['SPY']['side'], 'buy')
        self.assertEqual(by_sym['SPY']['qty'], 5)  # floor(3000 / 585)
        self.assertTrue(by_sym['SPY']['client_order_id'].startswith('tokenized-spy-buy-'))

        self.assertEqual(by_sym['TSLA']['side'], 'sell')
        self.assertEqual(by_sym['TSLA']['qty'], 14)  # floor(3000 / 210)
        self.assertTrue(by_sym['TSLA']['client_order_id'].startswith('tokenized-tsla-sell-'))


if __name__ == '__main__':
    unittest.main()
