"""ADR 0010: the Bybit demo spot account's fills in the ledger (``bybit:demo``), beside Alpaca's and Kalshi's."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.accounting import ledger
from lab.venues import Fill
from tests import fsguard
from tests.test_venue_broker import FakeSpotVenue

fsguard.pin_live_paths()  # the fill record (lab.marketdata.fills) keeps the LAB_LIVE_DIR of its first import


def fill(fid, side, qty, price, ts, cid, oid, fee, ccy):
    return Fill(id=fid, order_id=oid, symbol='BTC/USDT', side=side, qty=qty, price=price, fee=fee, fee_currency=ccy, ts=ts, client_id=cid)


class BybitLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'LAB_LIVE_DIR': self.tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        patch.object(ledger, 'DB', Path(self.tmp.name) / 'ledger.sqlite').start()
        self.addCleanup(patch.stopall)
        self.venue = FakeSpotVenue()
        self.venue.fill_rows = [
            fill('f1', 'buy', 0.001, 100_010.0, '2026-10-24T12:15:01+00:00', 'probe-bybit_spot-1-buy', 'o1', 0.000001, 'BTC'),
            fill('f2', 'sell', 0.000999, 99_990.0, '2026-10-24T12:15:04+00:00', 'probe-bybit_spot-1-sell', 'o2', 0.0999, 'USDT'),
            fill('f3', 'buy', 0.05, 100_000.0, '2026-10-25T00:10:30+00:00', 'lab-2026-10-25-crypto-0010-BTCUSD', 'o3', 0.00005, 'BTC'),
            fill('f4', 'buy', 0.01, 100_000.0, '2026-10-25T00:11:00+00:00', None, 'o9', 0.0, None),
            fill('f0', 'buy', 0.01, 100_000.0, '2026-09-01T00:00:00+00:00', 'lab-old', 'o0', 0.0, None),  # before START
        ]
        self.get = patch('lab.venues.get', return_value=self.venue).start()
        self.observe = patch.object(ledger, 'observe').start()  # the mainnet fill record: observed, never reached here

    def test_fills_are_written_once_with_tags_and_usd_fees(self):
        con = ledger._db()
        self.assertEqual(ledger.sync_bybit_spot(con), 4)
        con.commit()
        self.assertEqual(ledger.sync_bybit_spot(con), 0)  # the venue's bounded history is re-read, nothing twice
        rows = con.execute("SELECT id, tag, fee, account, order_id, qty FROM fills WHERE venue='bybit' ORDER BY at").fetchall()
        self.assertEqual([tuple(r) for r in rows], [
            ('bybit:demo/f1', 'probe', 0.000001 * 100_010.0, 'bybit:demo', 'bybit:demo/o1', 0.001 - 0.000001),  # net of the coin fee
            ('bybit:demo/f2', 'probe', 0.0999, 'bybit:demo', 'bybit:demo/o2', 0.000999),
            ('bybit:demo/f3', 'strategy', 0.00005 * 100_000.0, 'bybit:demo', 'bybit:demo/o3', 0.05 - 0.00005),
            ('bybit:demo/f4', 'other', 0.0, 'bybit:demo', 'bybit:demo/o9', 0.01)])
        self.assertEqual(self.get.call_args.args, ('bybit',))

    def test_each_new_fill_is_handed_to_the_fill_record_gross_with_its_usd_fee(self):
        # the venue's execution quality (#321) is measured like Alpaca's: the broker's gross quantity, the venue's own fee in USD
        con = ledger._db()
        self.assertEqual(ledger.sync_bybit_spot(con), 4)
        con.commit()
        self.assertEqual(ledger.sync_bybit_spot(con), 0)
        self.assertEqual([(c.args, c.kwargs) for c in self.observe.call_args_list], [
            (('bybit', 'demo', 'BTC/USDT', 'buy', 100_010.0, 0.001, '2026-10-24T12:15:01+00:00'), {'fill_id': 'f1', 'fee': 0.000001 * 100_010.0}),
            (('bybit', 'demo', 'BTC/USDT', 'sell', 99_990.0, 0.000999, '2026-10-24T12:15:04+00:00'), {'fill_id': 'f2', 'fee': 0.0999}),
            (('bybit', 'demo', 'BTC/USDT', 'buy', 100_000.0, 0.05, '2026-10-25T00:10:30+00:00'), {'fill_id': 'f3', 'fee': 0.00005 * 100_000.0}),
            (('bybit', 'demo', 'BTC/USDT', 'buy', 100_000.0, 0.01, '2026-10-25T00:11:00+00:00'), {'fill_id': 'f4', 'fee': 0.0})])  # once each

    def test_symbols_come_from_the_brokers_order_book_too(self):
        (Path(self.tmp.name) / 'venue_orders.jsonl').write_text(json.dumps({'client_order_id': 'lab-x', 'symbol': 'ETH/USDT', 'at': 't'}) + '\n')
        asked = []
        self.venue.fills = lambda symbol=None, limit=50: asked.append(symbol) or []
        ledger.sync_bybit_spot(ledger._db())
        self.assertEqual(asked, ['BTC/USDT', 'ETH/USDT'])

    def test_no_keys_reads_nothing(self):
        self.venue.configured = False
        self.assertEqual(ledger.sync_bybit_spot(ledger._db()), 0)

    def test_the_account_is_named_and_the_default_view_is_unchanged(self):
        con = ledger._db()
        ledger.sync_bybit_spot(con)
        con.commit()
        self.assertNotIn('bybit', ledger.summary().get('by_venue', {}))  # the default view shows the LEGACY accounts only
        named = ledger.summary(account=ledger.BYBIT_DEMO)
        self.assertIn('bybit', json.dumps(named))
        self.assertEqual([r[0] for r in con.execute(f"SELECT {ledger._account_sql(None)} FROM fills f WHERE venue='bybit'")], ['bybit:demo'] * 4)
        out = ledger.sync()
        self.assertEqual(out['bybit'], 0)

    def test_a_fee_the_venue_did_not_report_is_stored_unknown_never_a_zero(self):
        # the ccxt adapter passes fee=None when Bybit reports none (#3547): no zero fee, no netting, labelled omitted
        self.venue.fill_rows = [
            fill('f5', 'buy', 0.01, 100_000.0, '2026-10-26T00:00:00+00:00', 'lab-a', 'o5', None, None),
            fill('f6', 'sell', 0.01, 101_000.0, '2026-10-26T01:00:00+00:00', 'lab-b', 'o6', None, None),
            fill('f7', 'buy', 0.01, 100_000.0, '2026-10-26T02:00:00+00:00', 'lab-c', 'o7', 0.00001, 'BTC'),
            fill('f8', 'sell', 0.00999, 102_000.0, '2026-10-26T03:00:00+00:00', 'lab-d', 'o8', 1.0, 'USDT')]
        con = ledger._db()
        self.assertEqual(ledger.sync_bybit_spot(con), 4)
        con.commit()
        rows = [tuple(r) for r in con.execute("SELECT id, fee, qty FROM fills WHERE venue='bybit' ORDER BY at")]
        self.assertEqual(rows[:2], [('bybit:demo/f5', None, 0.01), ('bybit:demo/f6', None, 0.01)])
        self.assertEqual(rows[2][1:], (0.00001 * 100_000.0, 0.01 - 0.00001))  # a reported coin fee: valued and netted
        self.assertEqual([c.kwargs['fee'] for c in self.observe.call_args_list][:2], [None, None])
        served = ledger.fee_fields([dict(r) for r in con.execute("SELECT * FROM fills WHERE venue='bybit' ORDER BY at")], con)
        self.assertEqual([r['fee_basis'] for r in served], ['omitted', 'omitted', 'reported', 'reported'])
        trips = ledger.match(con, ledger.BYBIT_DEMO)['closed']
        self.assertEqual([(t['entry_fill'], round(t['fees'], 9), t.get('fee_omitted')) for t in trips],
                         [('bybit:demo/f5', 0.0, True), ('bybit:demo/f7', 2.0, None)])  # the flag only where a fee is unknown
        self.assertEqual(ledger.summary(account=ledger.BYBIT_DEMO)['fees_omitted'], 1)


if __name__ == '__main__':
    unittest.main()
