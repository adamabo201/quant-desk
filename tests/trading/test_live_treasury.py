import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from lab.trading import live
from tests.trading.test_live import FakeAlpaca, experiment, synthetic_panel


class TwoDayAlpaca(FakeAlpaca):
    def get(self, path):
        if path.startswith('/v2/calendar'):
            return [{'date': d, 'open': '09:30', 'close': '16:00'} for d in ('2026-09-23', '2026-09-24', '2026-09-25')
                    if d <= parse_qs(urlparse(path).query)['end'][0]]
        return super().get(path)


class TreasurySweep(unittest.TestCase):
    """Idle cash in BIL behind TREASURY_SWEEP=1 (owner decision 2026-10-24)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)),
                        patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(live, 'crypto_buy_holds', return_value={})]
        for p in self.patches:
            p.start()
        self.exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50}, 0.5),
                     experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28}, 0.1, 'incubation')]

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_at(self, api, hh, mm, switch='1', ceiling='off', day=24):
        session = 'open' if hh < 12 else 'close'
        now = datetime(2026, 9, day, hh + 4, mm, tzinfo=timezone.utc)  # New York, UTC-4
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=self.exps), \
                patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': switch, 'MAX_ORDER_NOTIONAL_USD': ceiling}):
            return live.run(execute=True, session=session, now=now)

    def test_legacy_treasury_sweep_env_is_ignored_and_winds_down(self):
        api = FakeAlpaca()
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=self.exps), \
                patch.dict(os.environ, {'TREASURY_SWEEP': '1', 'TREASURY_SWEEP_FORCE': '0', 'MAX_ORDER_NOTIONAL_USD': 'off'}):
            self.assertFalse(live.treasury_on())
            report = live.run(execute=True, session='open', now=datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc))
            self.assertNotIn('treasury', report)
            self.assertNotIn('BIL', [o['symbol'] for o in api.orders])

    def test_off_by_default_holds_no_bil(self):
        api = FakeAlpaca()
        report = self.run_at(api, 10, 5, switch='0')
        self.assertNotIn('treasury', report)
        self.assertNotIn('BIL', [o['symbol'] for o in api.orders])
        self.assertNotIn(live.TREASURY, live._journal()['sleeves'])

    def test_open_session_buys_bil_with_what_the_sleeves_leave_idle(self):
        api = FakeAlpaca()
        report = self.run_at(api, 10, 5)
        t = report['treasury']
        trend = report['sleeves']['trend']
        marks = live._journal()['sleeves']['trend']['marks']
        long_usd = sum(q * marks[s] for s, q in trend['shares'].items() if q > 0)
        reserve = 100000 * (live.TREASURY_BUFFER + 0.1 + live.AI_ALLOCATION)
        self.assertAlmostEqual(t['reserve'], reserve)
        self.assertAlmostEqual(t['long_usd'], long_usd)
        self.assertEqual(t['target'], int((100000 - reserve - long_usd) // t['price']))
        bil = [o for o in api.orders if o['symbol'] == 'BIL']
        self.assertEqual([(o['side'], o['qty']) for o in bil], [('buy', str(t['target']))])
        self.assertEqual(live._journal()['sleeves'][live.TREASURY]['shares'], {'BIL': t['target']})

    def test_under_the_order_ceiling_it_builds_in_steps(self):
        api = FakeAlpaca()
        t = self.run_at(api, 10, 5, ceiling='25000')['treasury']
        step = int(25000 * live.TREASURY_STEP // t['price'])
        self.assertGreater(t['target'], step)
        self.assertEqual(t['step'], step)
        self.assertEqual([o['qty'] for o in api.orders if o['symbol'] == 'BIL'], [str(step)])
        journal = live._journal()
        self.assertEqual(journal['sleeves'][live.TREASURY]['goal'], t['target'])
        self.assertEqual(live._sleeve_why(live.TREASURY, 'BIL', step, journal, None),
                         f"treasury: idle cash into T-bills, {step} of {t['target']} shares")
        journal['sleeves'][live.TREASURY]['goal'] = step  # reached: no progress count
        self.assertEqual(live._sleeve_why(live.TREASURY, 'BIL', step, journal, None), 'treasury: idle cash into T-bills')

    def test_close_and_crypto_sessions_keep_the_target(self):
        api = FakeAlpaca()
        self.run_at(api, 10, 5)
        api.positions = {o['symbol']: int(o['qty']) for o in api.orders if o['side'] == 'buy'}
        api.orders.clear()
        self.run_at(api, 15, 40)  # the close session plans no BIL change
        self.assertNotIn('BIL', [o['symbol'] for o in api.orders])
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=self.exps), \
                patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': '1'}):
            live.run(execute=True, session='crypto', now=datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc))
        self.assertIn(live.TREASURY, live._journal()['sleeves'])

    def test_switching_off_sells_the_bil(self):
        api = TwoDayAlpaca()
        self.run_at(api, 10, 5)
        held = int(next(o['qty'] for o in api.orders if o['symbol'] == 'BIL'))
        api.positions = {o['symbol']: int(o['qty']) for o in api.orders if o['side'] == 'buy'}
        api.orders.clear()
        self.run_at(api, 15, 40, switch='0')
        self.assertNotIn('BIL', [o['symbol'] for o in api.orders])  # the close session leaves it
        self.run_at(api, 10, 5, switch='0', day=25)  # the next open winds it down and the sleeve leaves
        self.assertIn({'symbol': 'BIL', 'side': 'sell', 'qty': str(held)},
                      [{k: o[k] for k in ('symbol', 'side', 'qty')} for o in api.orders])
        self.assertNotIn(live.TREASURY, live._journal()['sleeves'])

    @patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': '1', 'MAX_ORDER_NOTIONAL_USD': 'off'})
    def test_a_small_change_keeps_the_previous_target(self):
        journal = {'sleeves': {live.TREASURY: {'shares': {'BIL': 400}},
                               'trend': {'shares': {'SPY': 100}, 'marks': {'SPY': 500.0}}}}
        shares, why = live.treasury_shares(journal, [], 100000, 100.0)
        self.assertEqual((why['target'], shares, why['kept']), (400, 400, 400))  # 100k - 10k reserve - 50k long = 40k
        journal['sleeves']['trend']['shares']['SPY'] = 110
        self.assertEqual(live.treasury_shares(journal, [], 100000, 100.0)[0], 350)  # $5k move clears 0.5% of equity
        journal['sleeves']['trend']['shares']['SPY'] = -50  # shorts free no cash
        self.assertEqual(live.treasury_shares(journal, [], 100000, 100.0)[0], 900)


    @patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': '1', 'MAX_ORDER_NOTIONAL_USD': 'off'})
    def test_free_cash_caps_the_sweep(self):
        journal = {'sleeves': {'trend': {'shares': {'SPY': 100}, 'marks': {'SPY': 500.0}}}}
        shares, why = live.treasury_shares(journal, [], 100000, 100.0, cash=20000.0)  # model idle 40k, free 20k - 5k buffer
        self.assertEqual((shares, why['free_cash']), (150, 15000.0))
        rows = [{'symbol': 'XYZ', 'market_value': '-3000', 'asset_class': 'us_equity'}]
        self.assertEqual(live._free_cash({'cash': '20000'}, rows), 17000.0)  # short proceeds are not free cash
        self.assertIsNone(live._free_cash({}, rows))

    @patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': '1', 'MAX_ORDER_NOTIONAL_USD': '25000'})
    def test_the_netted_bil_order_stays_under_the_ceiling(self):
        step = int(25000 * live.TREASURY_STEP // 100.0)
        journal = {'sleeves': {'credit': {'shares': {'BIL': 100}, 'marks': {'BIL': 100.0}}}}  # flips 100 BIL in this session
        shares, why = live.treasury_shares(journal, [], 100000, 100.0, held=0)
        self.assertEqual((shares, why['step']), (step - 100, step))  # credit's 100 + treasury = one order of `step`
        journal['sleeves'][live.TREASURY] = {'shares': {'BIL': 800}}
        with patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': '0'}):  # winding down sells up to a full step per session
            self.assertEqual(live.treasury_shares(journal, [], 100000, 100.0, held=800)[0], max(0, 800 - 100 - step))  # (100 + 475) - 800 = -step


    @patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': '1', 'MAX_ORDER_NOTIONAL_USD': 'off'})
    def test_crypto_on_another_venue_reserves_no_alpaca_cash(self):
        crypto = [self.exps[1]]
        self.assertEqual(live.treasury_shares({'sleeves': {}}, crypto, 100000, 100.0)[1]['crypto_reserve'], 10000.0)
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'):
            self.assertEqual(live.treasury_shares({'sleeves': {}}, crypto, 100000, 100.0)[1]['crypto_reserve'], 0.0)

    def test_reconcile_winds_down_bil_at_most_once_per_session_day(self):
        api = TwoDayAlpaca()
        t = self.run_at(api, 10, 5, ceiling='25000', day=23)['treasury']
        step = t['step']
        api.positions = {'BIL': step * 2}
        journal = live._journal()
        journal['sleeves'][live.TREASURY]['shares'] = {'BIL': step * 2}
        api.orders.clear()
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=self.exps), \
                patch.dict(os.environ, {'TREASURY_SWEEP_FORCE': '0', 'MAX_ORDER_NOTIONAL_USD': '25000'}):
            live.reconcile(api, journal, datetime(2026, 9, 24, 15, 0, tzinfo=timezone.utc), '2026-09-24', execute=True)
            first_target = journal['sleeves'][live.TREASURY]['shares']['BIL']
            self.assertGreater(first_target, 0)
            self.assertLess(first_target, step * 2)
            # Once the first step order fills during the same session day, a second reconcile pass does not step again.
            api.positions['BIL'] = first_target
            live.reconcile(api, journal, datetime(2026, 9, 24, 15, 5, tzinfo=timezone.utc), '2026-09-24', execute=True)
            self.assertEqual(journal['sleeves'][live.TREASURY]['shares']['BIL'], first_target)


if __name__ == '__main__':
    unittest.main()
