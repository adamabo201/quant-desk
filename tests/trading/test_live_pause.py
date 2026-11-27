import ast
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from lab.trading import live
from tests.trading.test_live import FakeAlpaca, crypto_panel, experiment, synthetic_panel

PAUSE = {'decided': '2026-10-24', 'by': 'user', 'reason': 'test'}


class SleevePause(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)),
                        patch.object(live, 'crypto_buy_holds', return_value={})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_the_owner_paused_both_crypto_sleeves(self):
        tree = ast.parse(Path(live.__file__).read_text())  # as committed: tests/__init__.py clears the run's pauses
        node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'SLEEVE_PAUSES')
        pauses = ast.literal_eval(node.value)
        crypto = {n: p for n, p in pauses.items() if n != live.TOKENIZED_GAP_SLEEVE}  # that one: #2915, its own test
        self.assertEqual(set(crypto), {'crypto-trend', 'crypto-trend-basket'})
        self.assertTrue(all(p['by'] == 'user' and p['decided'] == '2026-10-24' for p in crypto.values()))

    def test_a_paused_crypto_sleeve_sells_what_it_held_and_buys_nothing(self):
        api = FakeAlpaca(positions={'BTCUSD': 0.5})
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        live._save({**live._journal(), 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 50.0}}}})
        at = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', crypto_panel), patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': PAUSE}):
            report = live.run(execute=True, now=at)
        self.assertEqual(report['sleeves']['crypto-trend']['skipped'], 'paused')
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('BTC/USD', 'sell', '0.5')])
        self.assertNotIn('crypto-trend', live._journal()['sleeves'])

    def test_a_pause_reads_no_data_and_clears_stale_stop_records(self):
        api = FakeAlpaca(positions={'BTCUSD': 0.5})
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        limit = {'blocked': True, 'exit_order': {'type': 'limit', 'id': 'x'}}
        stop = {'entry_price': 60000.0, 'entry_date': '2026-09-01', 'entry_atr': 900.0, 'running_high': 65000.0}
        live._save({**live._journal(), 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 50.0}}},
                    'exits': {'crypto-trend': {'BTC/USD': stop, 'ETH/USD': limit}, 'other': {'SOL/USD': stop}}})
        panel = MagicMock(side_effect=crypto_panel)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', panel), patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': PAUSE}):
            live.run(execute=True, now=datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc))
        panel.assert_not_called()
        self.assertEqual(live._journal()['exits'], {'crypto-trend': {'ETH/USD': limit}, 'other': {'SOL/USD': stop}})

    def test_the_plan_limits_serve_the_pauses(self):
        with patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': PAUSE}):
            self.assertEqual(live.plan_limits()['sleeve_pauses'], {'crypto-trend': PAUSE})

    def test_a_paused_equity_sleeve_plans_no_target(self):
        api = FakeAlpaca(positions={'SPY': 10})
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50}, 0.5)]
        now = datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', synthetic_panel), patch.dict(live.SLEEVE_PAUSES, {'trend': PAUSE}):
            report = live.run(execute=True, session='open', now=now)
        self.assertEqual(report['sleeves']['trend']['skipped'], 'paused')
        self.assertEqual([(o['symbol'], o['side']) for o in api.orders], [('SPY', 'sell')])

    def test_paused_crypto_reserves_no_alpaca_cash_for_the_sweep(self):
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28}, 0.1, 'incubation')]
        with patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': PAUSE}), patch.dict('os.environ', {'TREASURY_SWEEP_FORCE': '1'}):
            self.assertEqual(live.treasury_shares({'sleeves': {}}, exps, 100000, 100.0)[1]['crypto_reserve'], 0.0)


    def test_the_crypto_pauses_hold_only_on_alpaca(self):  # owner 2026-11-14: resumed on Bybit demo spot (ADR 0025)
        tree = ast.parse(Path(live.__file__).read_text())
        node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'SLEEVE_PAUSES')
        self.assertEqual({n: p.get('venue') for n, p in ast.literal_eval(node.value).items()},
                         {'crypto-trend': 'alpaca', 'crypto-trend-basket': 'alpaca', live.TOKENIZED_GAP_SLEEVE: None})

    def test_every_committed_pause_venue_is_a_known_lowercase_venue(self):  # #2750
        tree = ast.parse(Path(live.__file__).read_text())
        node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'SLEEVE_PAUSES')
        bad = {n: p['venue'] for n, p in ast.literal_eval(node.value).items() if 'venue' in p and p['venue'] not in live.PAUSE_VENUES}
        self.assertEqual(bad, {})
        self.assertEqual(live.PAUSE_VENUES, ('alpaca', 'bybit'))

    def test_a_pause_whose_venue_is_a_typo_holds_on_every_venue(self):  # #2750: 'Alpaca' used to hold nowhere
        exp = experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28}, 0.1, 'incubation')
        with patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': {**PAUSE, 'venue': 'Alpaca'}}):
            for venue in ('alpaca', 'bybit'):
                with patch.object(live, 'CRYPTO_VENUE', venue):
                    self.assertTrue(live._paused({'sleeves': {'crypto-trend': {'kind': 'crypto'}}}, exp, {'sleeves': {}}))
                self.assertIsNotNone(live.sleeve_pause('crypto-trend', venue))

    def test_an_alpaca_only_pause_lets_a_crypto_sleeve_trade_on_bybit_demo(self):
        exp = experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28}, 0.1, 'incubation')
        report = {'sleeves': {}}
        with patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': {**PAUSE, 'venue': 'alpaca'}}):
            with patch.object(live, 'CRYPTO_VENUE', 'bybit'):
                self.assertFalse(live._paused({'sleeves': {'crypto-trend': {'kind': 'crypto'}}}, exp, report))
            self.assertEqual(report['sleeves'], {})
            with patch.object(live, 'CRYPTO_VENUE', 'alpaca'):
                self.assertTrue(live._paused({'sleeves': {'crypto-trend': {'kind': 'crypto'}}}, exp, report))
        self.assertEqual((report['sleeves']['crypto-trend']['skipped'], report['sleeves']['crypto-trend']['venue']),
                         ('paused', 'alpaca'))

    def test_a_pause_naming_no_venue_holds_a_crypto_sleeve_on_bybit_too(self):
        # regression: the session used to drop every crypto pause off Alpaca, so none could stop a demo-venue sleeve
        exp = experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28}, 0.1, 'incubation')
        journal = {'sleeves': {'crypto-trend': {'kind': 'crypto'}}}
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': PAUSE}):
            self.assertTrue(live._paused(journal, exp, {'sleeves': {}}))
        self.assertNotIn('crypto-trend', journal['sleeves'])

    def test_an_equity_sleeve_pause_on_alpaca_holds_whatever_the_crypto_venue(self):
        exp = experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50}, 0.5)
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.dict(live.SLEEVE_PAUSES, {'trend': {**PAUSE, 'venue': 'alpaca'}}):
            self.assertTrue(live._paused({'sleeves': {}}, exp, {'sleeves': {}}))

if __name__ == '__main__':
    unittest.main()
