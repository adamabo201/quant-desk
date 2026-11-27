"""The accounting readers with an option in the Alpaca strategy paper account (ADR 0037, plan
``.claude/plans/2026-11-13-options-sleeve-order-path.md`` A1b, #2613).

Alpaca prices a contract per share and a contract is 100 shares (``lab.trading.options_fence.MULTIPLIER``). An option
fill moves the broker's cash by qty x price x 100 (``reconcile``); a closed option trip's P&L is per share x 100, and a
sell of a contract the ledger holds no long of opens a short lot, since Alpaca writes a sell to open as ``sell`` (the
fill ledger); an option fill is not measured against a stock mid (the fill record); the daily snapshot keeps a
contract's qty in contracts; and an option expiry activity keeps the cash identity unavailable (census: fails closed).
The fixture is Alpaca's documented option shape (``tests/fixtures/alpaca/option_account_2026-11-13.json``).
"""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.accounting import ledger, reconcile, snapshot
from tests.accounting import test_reconcile as recon
from tests.accounting.test_ledger import LateFillAlpaca, _Ledger

FIXTURE = json.loads((Path(__file__).parents[1] / 'fixtures' / 'alpaca' / 'option_account_2026-11-13.json').read_text())
POSITION, ORDER, FILL = FIXTURE['position'], FIXTURE['order'], FIXTURE['fill']
LONG, SHORT = FILL['symbol'], ORDER['symbol']  # the vertical's long and short legs


def with_option_buy() -> dict:
    """``test_reconcile.base`` plus the fixture's option buy (1 contract at 4.50 a share: 450 of cash) in the window,
    its broker posting and order, and the contract in the closing snapshot."""
    rec = recon.base()
    f = recon.fill('opt1', LONG, 'buy', 1, 4.5, '2026-10-01T15:00:00Z', 'oo1', 'none')
    rec['fills']['rows'].append(f)
    rec['activities']['rows'].append(recon.posting(f))
    rec['orders']['rows'].append({'id': 'oo1', 'symbol': LONG, 'side': 'buy', 'qty': 1, 'filled_qty': 1, 'status': 'filled'})
    rec['closing']['cash'] = '9289.48'  # base's 9739.48 less 450
    rec['closing']['positions'].append({'symbol': LONG, 'qty': 1})
    return rec


class Reconcile(unittest.TestCase):
    def test_an_option_fill_moves_cash_by_a_hundred_shares_a_contract(self):
        out = reconcile.reconcile(with_option_buy())
        cash = out['cash']
        self.assertEqual(cash['lines']['trades']['amount'], -1723.0)  # base's -1273 less 450; before A1b -1277.5
        self.assertEqual((cash['residual'], cash['balanced']), (0.0, True))
        self.assertTrue(out['positions']['symbols'][LONG]['balanced'])  # the position identity is in contracts
        self.assertEqual(out['status'], 'complete')

    def test_an_option_expiry_activity_keeps_the_cash_identity_unavailable(self):
        # census.CASH_TERMS names no option activity type: Alpaca's expiry, assignment and exercise rows are not yet
        # recorded from the account, so one fails closed, named by its id, until a recorded one is booked (B1)
        rec = with_option_buy()
        rec['activities']['rows'].append({'id': 'x1', 'activity_type': 'OPEXP', 'date': '2026-10-01', 'symbol': LONG,
                                          'qty': '-1', 'net_amount': '0', 'status': 'executed'})
        out = reconcile.reconcile(rec)
        self.assertEqual(out['cash']['status'], 'unavailable')
        self.assertIn('unknown_activity_type', out['cash']['reason'])
        self.assertEqual(out['activity']['unclassified'], ['x1'])


class LedgerTrips(_Ledger):
    def test_a_long_option_trip_is_worth_a_hundred_shares_a_contract(self):
        self.fill('b1', LONG, 'buy', 1, 4.5, '2026-11-13T14:45:00Z')
        self.fill('s1', LONG, 'sell', 1, 4.7, '2026-11-13T15:45:00Z')
        closed, open_lots = ledger.round_trips(self.con)
        self.assertEqual(open_lots, [])
        [trip] = closed
        self.assertAlmostEqual(trip['gross'], 20.0)  # before A1b: 0.20
        self.assertAlmostEqual(trip['pnl'], 20.0)

    def test_a_sold_contract_opens_a_short_lot_and_the_buy_closes_it(self):
        self.fill('s1', SHORT, 'sell', 1, 2.1, '2026-11-13T15:00:00Z')  # a sell to open, as Alpaca writes it
        self.assertEqual([(o['symbol'], o['qty'], o['price']) for o in ledger.round_trips(self.con)[1]], [(SHORT, -1, 2.1)])
        self.fill('b1', SHORT, 'buy', 1, 1.0, '2026-11-14T15:00:00Z')
        m = ledger.match(self.con)
        self.assertEqual((m['unmatched'], m['open']), ([], []))  # before A1b: an unmatched close, then a phantom long
        [trip] = m['closed']
        self.assertEqual(trip['direction'], 'short')
        self.assertAlmostEqual(trip['pnl'], 110.0)

    def test_an_option_fill_has_no_effect_from_its_side(self):
        self.assertIsNone(ledger._alpaca_effect({'symbol': SHORT, 'side': 'sell'}))
        self.assertEqual(ledger._alpaca_effect({'symbol': 'SPY', 'side': 'sell'}), 'close')
        self.assertEqual(ledger._alpaca_effect({'symbol': 'SPY', 'side': 'sell_short'}), 'open')
        self.assertIsNone(ledger._alpaca_effect({'symbol': 'SPY', 'side': 'buy'}))


class OptionFillAlpaca(LateFillAlpaca):
    """``LateFillAlpaca``'s FILL feed with a symbol per fill."""

    def report(self, id_, at, order_id='o-late', symbol='SPY'):
        super().report(id_, at, order_id)
        self.reported[-1].update(symbol=symbol, price='600' if symbol == 'SPY' else '4.5')


class LedgerSync(_Ledger):
    def test_an_option_fill_is_booked_but_not_measured_against_a_stock_mid(self):
        api, seen = OptionFillAlpaca(), []
        api.report('F1', '2026-11-13T14:00:00Z')
        api.report('F2', '2026-11-13T14:45:00Z', order_id='o-opt', symbol=LONG)
        with patch.object(ledger, 'observe', lambda *a, **kw: seen.append(kw['fill_id'])):
            self.assertEqual(ledger.sync_alpaca(self.con, api=api), 2)
        self.assertEqual(seen, ['F1'])  # before A1b: ['F1', 'F2'], a contract priced against a mainnet stock mid
        self.assertEqual(tuple(self.con.execute("SELECT qty, price, fee FROM fills WHERE id='F2'").fetchone()), (1.0, 4.5, 0.0))


class Snapshot(unittest.TestCase):
    def test_the_daily_snapshot_keeps_an_option_in_contracts(self):
        bodies = {'/v2/account': b'{"cash":"50000","equity":"100000"}',
                  '/v2/positions': json.dumps([{'asset_id': 'p1', 'symbol': 'SPY', 'qty': '10'}, POSITION]).encode()}

        class Api:
            def get_bytes(self, path):
                return 200, bodies[path]

        snap = snapshot.take(Api(), now=datetime(2026, 11, 13, 14, 30, tzinfo=timezone.utc))
        self.assertEqual(snap['positions'], [{'symbol': 'SPY', 'qty': '10'}, {'symbol': LONG, 'qty': '1'}])
        self.assertTrue(snapshot.verified(snap))


if __name__ == '__main__':
    unittest.main()
