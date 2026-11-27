"""An option in the Alpaca strategy paper account is fenced out of the equity readers (ADR 0037, plan
``.claude/plans/2026-11-13-options-sleeve-order-path.md`` A1, #2613).

The account below holds one long SPY call and a working sell order on another SPY call (the fixture is Alpaca's
documented shape, ``tests/fixtures/alpaca/option_account_2026-11-13.json``). The equity sessions and the reconciler send
no order for either contract and sell no option as an orphan; the account job serves the option apart from the equity
positions, labelled as the options sleeve, so the desk's readers of ``positions`` (book, risk, alerts) never see it; and
the accounting reconciliation still counts it in the closing snapshot, since the broker's cash and equity include it.
"""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.accounting import reconcile as accounting
from lab.analyst import documents as analyst
from lab.desk import risk
from lab.trading import live, options_fence
from tests.trading.test_live import FakeAlpaca, experiment, synthetic_panel

FIXTURE = json.loads((Path(__file__).parents[1] / 'fixtures' / 'alpaca' / 'option_account_2026-11-13.json').read_text())
POSITION, ORDER, FILL = FIXTURE['position'], FIXTURE['order'], FIXTURE['fill']
CONTRACTS = {POSITION['symbol'], ORDER['symbol']}


class OptionAlpaca(FakeAlpaca):
    """FakeAlpaca's equity account plus the fixture's option position and working option order."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.open_orders = [copy.deepcopy(ORDER)]

    def get(self, path):
        if path == '/v2/positions':
            return super().get(path) + [copy.deepcopy(POSITION)]
        if path.startswith('/v2/account/portfolio/history'):
            return {'timestamp': [], 'equity': []}
        if path.startswith('/v2/orders?status=all'):
            return [copy.deepcopy(ORDER)]
        if path == '/v2/account':
            return {'equity': '100000', 'cash': '50000', 'last_equity': '100000', 'long_market_value': '50470'}
        return super().get(path)


class Fence(unittest.TestCase):
    def test_option_rows_and_symbols(self):
        self.assertTrue(options_fence.is_option(POSITION))
        self.assertTrue(options_fence.is_option({'symbol': POSITION['symbol']}))  # no class: the OCC symbol fences it
        self.assertTrue(options_fence.is_option(FILL))
        for row in ({'symbol': 'SPY', 'asset_class': 'us_equity'}, {'symbol': 'BTCUSD', 'asset_class': 'crypto'}, 'BTC/USD', None, {}):
            self.assertFalse(options_fence.is_option(row), row)
        self.assertEqual(options_fence.occ('SPY261218C00600000'),
                         {'underlying': 'SPY', 'expiry': '2026-12-18', 'right': 'call', 'strike': 600.0})
        self.assertEqual(options_fence.occ('QQQ270115P00412500')['strike'], 412.5)
        self.assertIsNone(options_fence.occ('SPY261318C00600000'))  # month 13: not a contract
        self.assertEqual((options_fence.multiplier('SPY261218C00600000'), options_fence.multiplier('SPY')), (100, 1))
        stock = {'symbol': 'SPY', 'asset_class': 'us_equity'}
        self.assertEqual(options_fence.split([stock, POSITION]), ([stock], [POSITION]))
        self.assertEqual(options_fence.split(None), ([], []))


class Venue(unittest.TestCase):
    def test_alpaca_venue_names_an_option_position_an_option(self):
        from lab.venues.alpaca import AlpacaVenue
        kinds = {p.symbol: p.kind for p in AlpacaVenue(api=OptionAlpaca(positions={'SPY': 10})).positions()}
        self.assertEqual(kinds, {'SPY': 'spot', POSITION['symbol']: 'option'})  # before the fence: 'spot'


class Sessions(unittest.TestCase):
    """The equity order paths with an option in the account: proof they already partition by ``asset_class``."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(live, 'crypto_buy_holds', return_value={}),
                        patch.object(analyst, 'load', lambda kind, max_age_hours=None: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def at(self, hh, mm):  # 2026-09-24 in New York (UTC-4)
        return datetime(2026, 9, 24, hh + 4, mm, tzinfo=timezone.utc)

    def test_sessions_and_reconciler_send_nothing_for_an_option(self):
        api = OptionAlpaca(positions={'XYZ': 5})  # an equity orphan: proof the session does send orders
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50}, 0.5)]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            opened = live.run(execute=True, now=self.at(10, 5))
            journal = live._journal()
            recon = live.reconcile(api, journal, self.at(14, 0), '2026-09-24', execute=True)
            stale = live.cancel_stale(api, self.at(15, 0))
        self.assertIn('XYZ', [o['symbol'] for o in api.orders])
        self.assertFalse(CONTRACTS & {o['symbol'] for o in api.orders}, api.orders)
        self.assertFalse(CONTRACTS & {o['symbol'] for o in opened['orders'] + recon['orders']})
        self.assertEqual((api.cancelled, stale), ([], []))  # a manual option order is not the bot's to cancel
        self.assertNotIn(POSITION['symbol'], live.net_shares(journal))  # no sleeve sized or booked the contract


class AccountJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live, 'passing', return_value=[])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def status(self):
        api = OptionAlpaca(positions={'SPY': 10})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'crypto_api', return_value=api):
            return live.status()

    def test_option_is_served_apart_from_the_equity_positions(self):
        out = self.status()
        self.assertEqual(out['account']['status'], 'current')
        self.assertEqual([p['symbol'] for p in out['positions']], ['SPY'])  # before the fence: the call, "orphan ... sold"
        opts = out['options']
        self.assertEqual(opts['label'], options_fence.LABEL)
        [row] = opts['positions']
        self.assertEqual((row['symbol'], row['asset_class'], row['qty'], row['market_value'], row['sleeve']),
                         (POSITION['symbol'], 'us_option', 1.0, 470.0, 'options'))
        self.assertEqual((row['underlying'], row['expiry'], row['right'], row['strike'], row['multiplier']),
                         ('SPY', '2026-12-18', 'call', 600.0, 100))
        self.assertNotIn('review', row)  # no equity verdict ("orphan: ... sold at the next session") on a contract

    def test_desk_readers_of_positions_see_no_option(self):
        out = self.status()
        self.assertEqual([p['symbol'] for p in risk.positions_of(out)], ['SPY'])
        self.assertEqual(set(risk.held_qty(out)), {'SPY'})  # the scheduler's fill detector

    def test_accounting_closing_snapshot_keeps_the_option(self):
        out = self.status()
        rec = accounting.from_ledger(out, path=Path(self.tmp.name) / 'none.sqlite', snapshots=Path(self.tmp.name) / 'none',
                                     activity_dir=Path(self.tmp.name) / 'none', order_dir=Path(self.tmp.name) / 'none')
        self.assertEqual(rec['closing']['status'], 'complete')
        self.assertEqual(rec['closing']['positions'], [{'symbol': 'SPY', 'qty': 10.0}, {'symbol': POSITION['symbol'], 'qty': 1.0}])


if __name__ == '__main__':
    unittest.main()
