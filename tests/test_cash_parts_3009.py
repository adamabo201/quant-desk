"""#3009: the Desk's cash and day P&L parts name what they can compute, so what is left is only what is unknown.

``cash_parts`` on the production read of 2026-11-18 (tests/fixtures/cash_parts_2026-11-18.json, CRYPTO_VENUE=bybit)
served a residual of -$14,482.35: it counted the two Bybit crypto sleeves' capital as Alpaca cash, and the
unbudgeted share and the AI sleeve's cash were not parts. ``day_parts`` left a position closed since the prior close
in ``unattributed``, and the daily curve put each session on the next UTC day.
"""
import json
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from terminal import service

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / 'tests' / 'fixtures' / 'cash_parts_2026-11-18.json').read_text())
SINCE = datetime(2026, 11, 17, 21, 0, tzinfo=timezone.utc)  # the 16:00 ET close of 2026-11-17
TOLERANCE_BP = 1  # the cash split's residual bound (#3009 AC 3), as recon-break's total tolerance


def parts(venue='bybit', positions=None, account=None):
    plan = {**FIXTURE['plan'], 'crypto': {**FIXTURE['plan']['crypto'], 'venue': venue}}
    return service.cash_parts(account or FIXTURE['account'], FIXTURE['positions'] if positions is None else positions,
                              FIXTURE['sleeves'], plan)


def within_tolerance(p, equity) -> bool:
    return abs(p['residual']) <= TOLERANCE_BP * 1e-4 * equity


class CashPartsByAccount(unittest.TestCase):
    def test_the_residual_is_within_one_bp_of_equity_on_the_production_read(self):
        p = parts()
        self.assertTrue(within_tolerance(p, FIXTURE['account']['equity']), p)  # was -14,482.35
        self.assertEqual(sorted(r['sleeve'] for r in p['sleeves_out']), ['credit-spread-equity-filter', 'etf-sma-trend'])
        self.assertEqual(p['sleeves_account'], ['ai-ideas', 'credit-spread-equity-filter', 'etf-sma-trend'])
        self.assertAlmostEqual(p['ai_cash_usd'], round(4876.082 - 3 * 115.22, 2))  # CRM -10 is short: not a long target
        self.assertAlmostEqual(p['unbudgeted_usd'], round(97487.11 - 34154.58 - 9758.45 - 4876.08 - p['caps_usd'], 2), places=2)
        exact = (Decimal(repr(p['short_proceeds'])) + sum(Decimal(repr(r['usd'])) for r in p['sleeves_out'])
                 + Decimal(repr(p['caps_usd'])) + Decimal(repr(p['ai_cash_usd'])) + Decimal(repr(p['unbudgeted_usd']))
                 + Decimal(repr(p['residual'])))
        self.assertEqual(exact, Decimal(repr(FIXTURE['account']['cash'])))

    def test_an_unexplained_100_dollars_of_cash_breaks_the_tolerance(self):
        account = {**FIXTURE['account'], 'cash': round(FIXTURE['account']['cash'] + 100, 2)}  # cash no part explains
        p = parts(account=account)
        self.assertFalse(within_tolerance(p, account['equity']), p)
        self.assertAlmostEqual(p['residual'], parts()['residual'] + 100, places=2)

    def test_crypto_sleeves_count_on_alpaca_only_while_they_trade_there(self):
        self.assertEqual(FIXTURE['plan']['crypto']['venue'], 'bybit')
        on_alpaca = parts(None)  # the preview names no other venue while the crypto session runs on Alpaca
        self.assertIn('crypto-trend', on_alpaca['sleeves_account'])
        self.assertIn('crypto-trend', [r['sleeve'] for r in on_alpaca['sleeves_out']])

    def test_an_unknown_ai_mark_leaves_its_cash_in_the_residual(self):
        p = parts(positions=[r for r in FIXTURE['positions'] if r['symbol'] != 'ORCL'])
        self.assertIsNone(p['ai_cash_usd'])
        self.assertGreater(p['residual'], 4000)


class ClosedRealized(unittest.TestCase):
    CLOSES = {'AVGO': {'price': 341.72, 'session': '2026-11-17', 'basis': 'sip'}}

    def row(self, symbol, side, qty, price, lots, fees=0.0):
        return {'symbol': symbol, 'side': side, 'qty': qty, 'price': price, 'usd': round(qty * price, 2), 'fees': fees,
                'at': '2026-11-18T15:12:00Z', 'tag': 'strategy', 'sleeves': [], 'sleeve': None, 'lots': lots}

    def test_a_short_held_through_the_close_is_measured_from_that_close(self):
        r = service.closed_realized(self.row('AVGO', 'buy', 5, 351.11, [{'qty': 5, 'sign': -1, 'entry_price': 330.0,
                                                                          'opened_at': '2026-11-12T15:00:00'}]), SINCE, self.CLOSES)
        self.assertEqual((r['realized'], r['realized_basis']), (-46.95, 'close'))

    def test_a_lot_opened_since_the_close_is_measured_from_its_entry_net_of_the_fee(self):
        r = service.closed_realized(self.row('BTC/USD', 'sell', 0.001528064, 63948.897,
                                             [{'qty': 0.001528064, 'sign': 1, 'entry_price': 64000.0,
                                               'opened_at': '2026-11-18T13:00:01'}], fees=0.24), SINCE, {})
        self.assertEqual((r['realized'], r['realized_basis']), (round((63948.897 - 64000.0) * 0.001528064 - 0.24, 2), 'entry'))

    def test_an_unknown_basis_is_null_not_zero(self):
        lot = [{'qty': 5, 'sign': -1, 'entry_price': 330.0, 'opened_at': '2026-11-12T15:00:00'}]
        stale = {'AVGO': {**self.CLOSES['AVGO'], 'session': '2026-11-16'}}
        for closes in ({}, stale):
            self.assertIsNone(service.closed_realized(self.row('AVGO', 'buy', 5, 351.11, lot), SINCE, closes)['realized'])
        self.assertIsNone(service.closed_realized(self.row('AVGO', 'buy', 5, 351.11, []), SINCE, self.CLOSES)['realized'])

    def test_day_parts_moves_the_realized_out_of_unattributed(self):
        a = FIXTURE['account']
        avgo = service.closed_realized(self.row('AVGO', 'buy', 5, 351.11, [{'qty': 5, 'sign': -1, 'entry_price': 330.0,
                                                                             'opened_at': '2026-11-12T15:00:00'}]), SINCE, self.CLOSES)
        csco = service.closed_realized(self.row('CSCO', 'sell', 4, 95.29, [{'qty': 4, 'sign': 1, 'entry_price': 95.0,
                                                                            'opened_at': '2026-11-10T15:00:00'}]), SINCE, {})
        rows = [{'symbol': 'SPY', 'asset_class': 'us_equity', 'unrealized_intraday_pl': -152.95}]
        d = service.day_parts(a, rows, closed=lambda since: [avgo, csco])
        self.assertEqual(d['closed_realized'], -46.95)
        self.assertEqual(d['unattributed'], round(round(a['dayChangeUSD'] * 100) / 100 + 152.95 + 46.95, 2))
        self.assertIn('CSCO sell 4', d['unattributed_note'])  # the fill without a figure is named
        self.assertNotIn('AVGO buy 5', d['unattributed_note'])


class DailyStamps(unittest.TestCase):
    def test_a_daily_bar_reads_as_its_new_york_session_in_every_zone(self):
        at = lambda iso: int(datetime.fromisoformat(iso).timestamp())
        body = {'period': '1M', 'timeframe': '1D', 'points': [[at('2026-11-17T01:00:00+00:00'), 97970.12],  # Alpaca's stamps
                                                               [at('2026-11-18T01:00:00+00:00'), 97688.24],
                                                               [at('2026-10-20T00:00:00+00:00'), 101000.0]]}  # summer time
        out = service.session_stamps(body)
        stamps = [datetime.fromtimestamp(t, timezone.utc).isoformat() for t, _ in out['points']]
        self.assertEqual(stamps, ['2026-11-16T21:00:00+00:00', '2026-11-17T21:00:00+00:00', '2026-10-19T20:00:00+00:00'])
        self.assertEqual([v for _, v in out['points']], [97970.12, 97688.24, 101000.0])
        self.assertIn('16:00 New York close', out['stamp'])

    def test_only_daily_histories_are_restamped(self):
        intraday = {'period': '1D', 'timeframe': '5Min', 'points': [[1795028400, 97512.64]]}
        with patch.object(service.marketdata, 'handle', return_value=(200, intraday)), \
                patch.object(service, 'anchor_equity', side_effect=lambda body, *a, **k: body):
            self.assertEqual(service.market_response('/api/equity', 'period=1D')[1]['points'], [[1795028400, 97512.64]])
        daily = {'period': '1M', 'timeframe': '1D', 'points': [[int(SINCE.timestamp()) + 4 * 3600, 97688.24]]}  # 11-18 01:00Z
        with patch.object(service.marketdata, 'handle', return_value=(200, daily)):
            self.assertEqual(service.market_response('/api/equity', 'period=1M')[1]['points'], [[int(SINCE.timestamp()), 97688.24]])


if __name__ == '__main__':
    unittest.main()
