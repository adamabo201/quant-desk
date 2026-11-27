"""The daily opening snapshot (lab/accounting/snapshot.py): receipted reads, one file per UTC day, pruning, and the
reconciliation's ``opening`` shape (docs/operations/reconciliation.md)."""
import hashlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.accounting import census, reconcile, snapshot

ACCOUNT = (b'{"id":"a1","cash":"4000.25","equity":"9000","last_equity":"8990","long_market_value":"4999.75",'
           b'"short_market_value":"0","accrued_fees":"1.5","pending_transfer_in":"","status":"ACTIVE"}')
POSITIONS = (b'[{"asset_id":"p1","symbol":"SPY","qty":"2","side":"long"},'
             b'{"asset_id":"p2","symbol":"BTCUSD","qty":"0.0995","side":"long"}]')


class Api:
    """The account client as the snapshot uses it: ``get_bytes`` only (lab.trading.live.Alpaca)."""
    key, secret, configured = 'PKTEST', 'secret', True

    def __init__(self, bodies=None, fail=None):
        self.bodies, self.fail, self.calls = bodies or {'/v2/account': ACCOUNT, '/v2/positions': POSITIONS}, fail, []

    def get_bytes(self, path):
        self.calls.append(path)
        if self.fail:
            raise self.fail
        return 200, self.bodies[path]


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Take(unittest.TestCase):
    def test_two_receipted_gets_and_nothing_else(self):
        api = Api()
        snap = snapshot.take(api, datetime(2026, 10, 14, 0, 1, tzinfo=timezone.utc))
        self.assertEqual(api.calls, ['/v2/account', '/v2/positions'])
        self.assertEqual((snap['as_of'], snap['cash'], snap['account']), ('2026-10-14T00:01:00.000Z', '4000.25', 'alpaca:strategy'))
        self.assertEqual(snap['positions'], [{'symbol': 'SPY', 'qty': '2'}, {'symbol': 'BTCUSD', 'qty': '0.0995'}])
        a, p = snap['receipts']
        self.assertEqual((a['endpoint'], a['status'], a['parse'], a['sha256']), ('/v2/account', 200, 'object', hashlib.sha256(ACCOUNT).hexdigest()))
        self.assertEqual((p['endpoint'], p['parse'], p['row_count'], p['first_id'], p['last_id']), ('/v2/positions', 'list', 2, 'p1', 'p2'))
        self.assertTrue(census.verify_manifest(snap['manifest']))
        self.assertEqual(snap['bodies'][p['sha256']], POSITIONS.decode())
        self.assertTrue(snapshot.verified(snap))
        self.assertTrue(snapshot.verified(json.loads(json.dumps(snap))))  # survives the file round trip
        # the page re-reads from its receipt and the stored bytes
        self.assertEqual(census.page_from_receipt(p, snap['bodies'][p['sha256']].encode())['rows'][0]['symbol'], 'SPY')

    def test_a_body_that_is_not_the_endpoints_is_refused(self):
        with self.assertRaises(ValueError):
            snapshot.take(Api({'/v2/account': b'{"id":"a1"}', '/v2/positions': POSITIONS}))
        with self.assertRaises(ValueError):
            snapshot.take(Api({'/v2/account': ACCOUNT, '/v2/positions': b'[{"symbol":"SPY"}]'}))


class Wire(unittest.TestCase):
    def test_get_bytes_is_the_clients_own_wire(self):
        from lab.trading import live
        seen = []

        def fake(req, timeout=None):
            seen.append((req.full_url, req.get_method(), req.get_header('Apca-api-key-id')))
            return Response(ACCOUNT)
        with patch('urllib.request.urlopen', fake):
            self.assertEqual(live.Alpaca('PKTEST', 's').get_bytes('/v2/account'), (200, ACCOUNT))
        self.assertEqual(seen, [('https://paper-api.alpaca.markets/v2/account', 'GET', 'PKTEST')])

    def test_a_client_whose_call_is_stubbed_without_raw_takes_no_snapshot(self):
        # the service and scheduler tests stub Alpaca._call(url, method, body): the snapshot then fails closed, off the network
        from lab.trading import live
        snapshot._WARNED.clear()
        with tempfile.TemporaryDirectory() as d, patch.object(live.Alpaca, '_call', lambda self, url, method='GET', body=None: {}), \
                self.assertLogs('lab.accounting.snapshot', 'WARNING'):
            self.assertIsNone(snapshot.daily(live.Alpaca('PKTEST', 's'), root=Path(d) / 'snapshots'))
            self.assertEqual(list(Path(d).iterdir()), [])


class Daily(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / 'snapshots'

    def test_one_file_per_utc_day_written_once(self):
        api = Api()
        t0 = datetime(2026, 10, 14, 0, 1, tzinfo=timezone.utc)
        first = snapshot.daily(api, t0, self.root)
        again = snapshot.daily(api, t0.replace(hour=15), self.root)
        self.assertEqual(first['as_of'], '2026-10-14T00:01:00.000Z')
        self.assertEqual(again, first)  # the later read of the day never replaces the opening
        self.assertEqual(len(api.calls), 2)
        self.assertEqual([p.name for p in self.root.iterdir()], ['2026-10-14.json'])  # no tmp file left behind

    def test_a_failed_read_leaves_the_day_without_a_snapshot_and_never_raises(self):
        snapshot._WARNED.clear()
        with self.assertLogs('lab.accounting.snapshot', 'WARNING') as logs:
            self.assertIsNone(snapshot.daily(Api(fail=OSError('down')), datetime(2026, 10, 14, tzinfo=timezone.utc), self.root))
            self.assertIsNone(snapshot.daily(Api(fail=OSError('down')), datetime(2026, 10, 14, 0, 1, tzinfo=timezone.utc), self.root))
            self.assertIsNone(snapshot.daily(Api(fail=OSError('down')), datetime(2026, 10, 15, tzinfo=timezone.utc), self.root))
        self.assertEqual(len(logs.output), 2)  # once per UTC day, not once per account read
        self.assertIn('no opening snapshot for 2026-10-14', logs.output[0])
        self.assertIn('no opening snapshot for 2026-10-15', logs.output[1])
        self.assertFalse(self.root.exists())
        unconfigured = Api()
        unconfigured.configured = False
        self.assertIsNone(snapshot.daily(unconfigured, datetime(2026, 10, 14, tzinfo=timezone.utc), self.root))

    def test_prune_keeps_the_newest_days(self):
        self.root.mkdir()
        for d in range(1, 40):
            (self.root / f'2026-09-{d:02d}.json').write_text('{}') if d <= 30 else (self.root / f'2026-10-{d - 30:02d}.json').write_text('{}')
        self.assertEqual(snapshot.prune(self.root, keep=35), 4)
        names = sorted(p.name for p in self.root.iterdir())
        self.assertEqual((len(names), names[0], names[-1]), (35, '2026-09-05.json', '2026-10-09.json'))


class Opening(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        for day in (12, 13, 14):
            snapshot.daily(Api(), datetime(2026, 10, day, 0, 1, tzinfo=timezone.utc), self.root)

    def test_the_newest_snapshot_before_the_closing_read(self):
        o = snapshot.opening(before='2026-10-14T10:00:00+00:00', root=self.root)
        self.assertEqual((o['status'], o['as_of'], o['cash'], o['file']), ('complete', '2026-10-14T00:01:00.000Z', '4000.25', '2026-10-14.json'))
        self.assertEqual(o['positions'], [{'symbol': 'SPY', 'qty': '2'}, {'symbol': 'BTCUSD', 'qty': '0.0995'}])
        self.assertEqual([r['endpoint'] for r in o['receipts']], ['/v2/account', '/v2/positions'])
        self.assertEqual(set(o['receipts'][1]), {'endpoint', 'requested_at', 'status', 'sha256', 'row_count'})
        self.assertEqual(o['account'], {'equity': '9000', 'last_equity': '8990', 'long_market_value': '4999.75', 'short_market_value': '0',
                                        'accrued_fees': '1.5', 'pending_transfer_in': None, 'pending_transfer_out': None,
                                        'buying_power': None, 'non_marginable_buying_power': None})  # the body's other balances, as text
        self.assertEqual(snapshot.opening(before='2026-10-14T00:01:00.000Z', root=self.root)['file'], '2026-10-13.json')
        # compared as instants, whatever the text: the account job stamps +00:00 with microseconds, an offset is an offset
        self.assertEqual(snapshot.opening(before='2026-10-14T00:01:00.000001+00:00', root=self.root)['file'], '2026-10-14.json')
        self.assertEqual(snapshot.opening(before='2026-10-14T02:00:59+02:00', root=self.root)['file'], '2026-10-13.json')
        self.assertEqual(snapshot.opening(before='2026-10-14T00:01:00', root=self.root)['file'], '2026-10-13.json')  # naive: UTC
        self.assertEqual(snapshot.opening(before='not a time', root=self.root)['file'], '2026-10-14.json')  # no limit
        self.assertEqual(snapshot.opening(root=self.root)['file'], '2026-10-14.json')
        self.assertIsNone(snapshot.opening(before='2026-10-11T00:00:00Z', root=self.root))
        self.assertIsNone(snapshot.opening(root=self.root / 'none'))

    def test_a_tampered_body_is_unavailable_not_trusted(self):
        p = self.root / '2026-10-14.json'
        d = json.loads(p.read_text())
        sha = d['receipts'][0]['sha256']
        d['bodies'][sha] = d['bodies'][sha].replace('4000.25', '9999')
        p.write_text(json.dumps(d))
        o = snapshot.opening(root=self.root)
        self.assertEqual(o['status'], 'unavailable')
        self.assertIn('snapshot_receipt_mismatch', o['reason'])
        self.assertIsNone(o['account'])  # a body that fails its receipt serves no balance
        (self.root / '2026-10-15.json').write_text('not json')  # an unreadable file is skipped
        self.assertEqual(snapshot.opening(root=self.root)['file'], '2026-10-14.json')

    def test_served_in_the_reconciliation(self):
        value = {'account': {'status': 'current', 'asOf': '2026-10-14T10:00:00+00:00', 'cash': 4000.25, 'equity': 9100.0,
                             'lastEquity': 9000.0, 'positionMarketValue': 5099.75, 'shortMarketValue': 0.0},
                 'positions': [{'symbol': 'SPY', 'qty': 2.0}, {'symbol': 'BTCUSD', 'qty': 0.0995}]}
        rec = reconcile.from_ledger(value, path=self.root / 'no-ledger.sqlite', snapshots=self.root)
        self.assertEqual((rec['opening']['status'], rec['opening']['as_of']), ('complete', '2026-10-14T00:01:00.000Z'))
        out = reconcile.reconcile(rec)
        self.assertEqual(out['window'], {'start': '2026-10-14T00:01:00Z', 'end': '2026-10-14T10:00:00Z'})
        self.assertEqual(out['sources']['opening']['status'], 'complete')
        self.assertEqual([r['endpoint'] for r in out['sources']['opening']['receipts']], ['/v2/account', '/v2/positions'])
        self.assertEqual(out['cash']['opening'], 4000.25)
        acct = out['cash']['account']  # the snapshots' other balances and their moves, read beside a residual
        self.assertEqual((acct['opening']['equity'], acct['closing']['equity'], acct['moved']['equity']), (9000.0, 9100.0, 100.0))
        self.assertEqual((acct['opening']['accrued_fees'], acct['closing']['accrued_fees'], acct['moved']['accrued_fees']), (1.5, None, None))
        self.assertEqual(acct['moved']['long_market_value'], 100.0)
        spy = out['positions']['symbols']['SPY']
        self.assertEqual((spy['opening'], spy['closing'], spy['status']), (2.0, 2.0, 'unavailable'))  # fills: ledger_not_found
        self.assertIn('fills:unavailable', spy['reason'])
        none = reconcile.from_ledger(value, path=self.root / 'no-ledger.sqlite', snapshots=self.root / 'none')
        self.assertEqual((none['opening']['status'], none['opening']['reason']), ('unavailable', reconcile.NO_OPENING))


if __name__ == '__main__':
    unittest.main()
