"""The daily account activity stream (lab/accounting/activities.py): receipted ``page_token`` walks through ``Alpaca.get_bytes``,
ID-cursor termination, one file per UTC day, pruning, and the reconciliation's ``activities`` source
(docs/operations/reconciliation.md). Every row is invented; nothing touches the network."""
import json
import logging
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl

from lab.accounting import activities, census, reconcile, snapshot

T0 = datetime(2026, 10, 14, 0, 2, tzinfo=timezone.utc)  # when the day's acquisition is read
AFTER = '2026-10-11T00:01:00.000Z'  # three days before the opening snapshot's as_of (a day before the settled day's start)


def row(i, **kw):
    """One activity in Alpaca's own shape; ids sort by time, as Alpaca's do."""
    base = {'id': f'20261014000{i:03d}::a{i}', 'activity_type': 'JNLC', 'transaction_time': f'2026-10-14T00:01:{i % 60:02d}Z',
            'net_amount': '100', 'status': 'executed', 'symbol': '', 'qty': ''}
    return {**base, **kw}


class Api:
    """The account client as the acquisition uses it: ``get_bytes`` only (lab.trading.live.Alpaca), serving a fixed list of
    activities by the documented ID cursor (``page_token``: the id the page continues after, in ``direction``)."""
    key, secret, configured = 'PKTEST', 'secret', True

    def __init__(self, rows=(), fail=None, body=None):
        self.rows, self.fail, self.body, self.calls = list(rows), fail, body, []

    def get_bytes(self, path):
        self.calls.append(path)
        if self.fail:
            raise self.fail
        if self.body is not None:
            return 200, self.body
        endpoint, _, qs = path.partition('?')
        assert endpoint == activities.ENDPOINT, path
        q = dict(parse_qsl(qs))
        seq = self.rows if q['direction'] == 'asc' else list(reversed(self.rows))
        if 'page_token' in q:
            seq = seq[[r['id'] for r in seq].index(q['page_token']) + 1:]
        return 200, json.dumps(seq[:int(q['page_size'])], separators=(',', ':')).encode()


def params(api):
    return [dict(parse_qsl(p.partition('?')[2])) for p in api.calls]


class Take(unittest.TestCase):
    def test_both_walks_by_id_cursor_to_the_terminal_empty_page_with_receipts(self):
        api = Api(row(i) for i in range(150))
        acq = activities.take(api, AFTER, T0)
        asc, desc = params(api)[:3], params(api)[3:]
        self.assertEqual(len(api.calls), 6)  # 100, 50, then the empty page that proves the end; both directions
        self.assertEqual([p.get('page_token') for p in asc], [None, row(99)['id'], row(149)['id']])
        self.assertEqual([p.get('page_token') for p in desc], [None, row(50)['id'], row(0)['id']])
        self.assertEqual({(p['after'], p['until'], p['page_size'], p['direction']) for p in asc},
                         {(AFTER, '2026-10-14T00:02:00.000Z', '100', 'asc')})
        self.assertEqual((acq['day'], acq['as_of'], acq['after'], acq['until'], acq['account']),
                         ('2026-10-14', acq['receipts'][0]['requested_at'], AFTER, '2026-10-14T00:02:00.000Z', 'alpaca:strategy'))
        self.assertEqual([r['id'] for r in acq['rows']], [row(i)['id'] for i in range(150)])  # Alpaca's own fields, in id order
        self.assertEqual(acq['rows'][7], row(7))
        self.assertEqual([r['row_count'] for r in acq['receipts']], [100, 50, 0, 100, 50, 0])
        self.assertEqual([r['params']['direction'] for r in acq['receipts']], ['asc'] * 3 + ['desc'] * 3)
        self.assertEqual((acq['receipts'][1]['endpoint'], acq['receipts'][1]['params']['page_token'], acq['receipts'][1]['status']),
                         (activities.ENDPOINT, row(99)['id'], 200))
        self.assertTrue(census.verify_manifest(acq['manifest']))
        self.assertEqual(set(acq['bodies']), {r['sha256'] for r in acq['receipts']})
        self.assertEqual((acq['enumeration']['status'], acq['enumeration']['receipt_bound'], acq['enumeration']['observed_through']),
                         ('complete', True, '2026-10-14T00:02:00Z'))
        # the pages re-read from their receipts and stored bytes
        page = census.page_from_receipt(acq['receipts'][1], acq['bodies'][acq['receipts'][1]['sha256']].encode())
        self.assertEqual(page['rows'][0]['id'], row(100)['id'])

    def test_an_empty_stream_is_two_requests_per_direction(self):
        api = Api()
        acq = activities.take(api, AFTER, T0)
        self.assertEqual(len(api.calls), 4)  # an empty first page, then one more cursor request that returns empty
        self.assertEqual((acq['rows'], acq['enumeration']['status']), ([], 'complete'))

    def test_the_page_bound_is_never_truncated_complete(self):
        api = Api(row(i) for i in range(250))
        with patch.object(activities, 'MAX_PAGES', 2):
            acq = activities.take(api, AFTER, T0)
        self.assertEqual(len(api.calls), 4)
        self.assertEqual((acq['enumeration']['status'], acq['enumeration']['reasons']), ('unknown', ['page_bound_exhausted']))
        self.assertEqual(len({r['id'] for r in acq['rows']}), 250)  # the asc walk's first 200 and the desc walk's last 200, once each

    def test_a_body_that_is_not_the_endpoints_is_refused(self):
        with self.assertRaises(ValueError):
            activities.take(Api(body=b'{"message":"forbidden"}'), AFTER, T0)
        with self.assertRaises(ValueError):
            activities.take(Api(body=b'[{"activity_type":"CSD"}]'), AFTER, T0)  # a row without its id: no cursor

    def test_the_interval_starts_three_days_before_the_opening(self):
        self.assertEqual(activities.after_from({'as_of': '2026-10-14T00:01:00.000Z'}), AFTER)
        self.assertEqual(activities.after_from(None), '2026-09-22T00:00:00.000Z')  # ledger.START less three days


class Wire(unittest.TestCase):
    def test_a_client_whose_call_is_stubbed_without_raw_takes_nothing(self):
        # the service and scheduler tests stub Alpaca._call(url, method, body): the read then fails closed, off the network
        from lab.trading import live
        activities._WARNED.clear()
        with tempfile.TemporaryDirectory() as d, patch.object(live.Alpaca, '_call', lambda self, url, method='GET', body=None: []), \
                self.assertLogs('lab.accounting.activities', 'WARNING') as logs:
            self.assertIsNone(activities.daily(live.Alpaca('PKTEST', 's'), root=Path(d) / 'activities', snapshots=Path(d) / 'none'))
            self.assertEqual(list(Path(d).iterdir()), [])
        self.assertIn('TypeError', logs.output[0])


class Daily(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / 'activities'
        activities._WARNED.clear()

    def test_one_file_per_utc_day_written_once(self):
        api = Api([row(1)])
        opening = {'as_of': '2026-10-14T00:01:00.000Z'}
        first = activities.daily(api, T0, self.root, opening=opening)
        again = activities.daily(api, T0.replace(hour=15), self.root, opening=opening)
        self.assertEqual((first['after'], first['until']), (AFTER, '2026-10-14T00:02:00.000Z'))
        self.assertEqual(again, first)  # the later read of the day never replaces the first
        self.assertEqual(len(api.calls), 4)
        self.assertEqual([p.name for p in self.root.iterdir()], ['2026-10-14.json'])  # no tmp file left behind

    def test_the_opening_is_read_from_the_snapshot_store_when_not_given(self):
        snaps = Path(self.dir.name) / 'snapshots'
        snaps.mkdir()
        (snaps / '2026-10-14.json').write_text(json.dumps({'as_of': '2026-10-14T00:01:00.000Z', 'positions': [], 'cash': '1'}))
        acq = activities.daily(Api(), T0, self.root, snapshots=snaps)
        self.assertEqual(acq['after'], AFTER)
        self.assertEqual(activities.daily(Api(), T0.replace(day=15), self.root, snapshots=snaps / 'none')['after'],
                         '2026-09-22T00:00:00.000Z')

    def test_a_failed_read_leaves_the_day_without_a_file_and_warns_once_a_day(self):
        with self.assertLogs('lab.accounting.activities', 'WARNING') as logs:
            self.assertIsNone(activities.daily(Api(fail=OSError('down')), T0, self.root))
            self.assertIsNone(activities.daily(Api(fail=OSError('down')), T0.replace(minute=3), self.root))
            self.assertIsNone(activities.daily(Api(fail=OSError('down')), T0.replace(day=15), self.root))
        self.assertEqual(len(logs.output), 2)  # once per UTC day, not once per account read
        self.assertIn('no activity stream for 2026-10-14', logs.output[0])
        self.assertIn('no activity stream for 2026-10-15', logs.output[1])
        self.assertFalse(self.root.exists())
        unconfigured = Api()
        unconfigured.configured = False
        with self.assertNoLogs('lab.accounting.activities', logging.WARNING):
            self.assertIsNone(activities.daily(unconfigured, T0, self.root))

    def test_prune_keeps_the_newest_days(self):
        self.root.mkdir()
        for d in range(1, 40):
            (self.root / (f'2026-09-{d:02d}.json' if d <= 30 else f'2026-10-{d - 30:02d}.json')).write_text('{}')
        self.assertEqual(activities.prune(self.root, keep=35), 4)
        names = sorted(p.name for p in self.root.iterdir())
        self.assertEqual((len(names), names[0], names[-1]), (35, '2026-09-05.json', '2026-10-09.json'))


class Latest(unittest.TestCase):
    ROWS = [row(1, activity_type='FILL', symbol='SPY', qty='2', price='400', side='buy', net_amount='-800'),
            row(2, net_amount='250.5'), row(3, activity_type='DIV', symbol='SPY', net_amount='1.25')]

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / 'activities'
        self.snaps = Path(self.dir.name) / 'snapshots'
        activities._WARNED.clear()
        for day in (13, 14):
            activities.daily(Api(self.ROWS if day == 14 else []), T0.replace(day=day), self.root, opening={'as_of': f'2026-10-{day}T00:01:00.000Z'})

    def test_complete_only_for_a_window_the_read_observed_through(self):
        src = activities.latest('2026-10-14T00:01:00.000Z', '2026-10-14T00:01:30+00:00', self.root)
        self.assertEqual((src['status'], src['reason'], src['file'], src['as_of']), ('complete', None, '2026-10-14.json', '2026-10-14T00:02:00.000Z'))
        self.assertEqual([r['id'] for r in src['rows']], [r['id'] for r in self.ROWS])
        self.assertEqual((src['after'], src['until'], src['observed_through']), (AFTER, '2026-10-14T00:02:00.000Z', '2026-10-14T00:02:00Z'))
        self.assertEqual(set(src['receipts'][0]), set(activities.RECEIPT_KEYS))
        self.assertEqual([r['params']['direction'] for r in src['receipts']], ['asc', 'asc', 'desc', 'desc'])
        # a closing read after the acquisition: the postings between are not observed, so partial, never assumed
        later = activities.latest('2026-10-14T00:01:00.000Z', '2026-10-14T09:00:00+00:00', self.root)
        self.assertEqual(later['status'], 'partial')
        self.assertIn('activity_coverage:unknown', later['reason'])
        self.assertIn('observed through 2026-10-14T00:02:00Z', later['reason'])
        # a window that starts before the interval's exclusive after
        self.assertEqual(activities.latest('2026-10-11T00:00:00Z', '2026-10-14T00:01:30Z', self.root)['status'], 'partial')
        # two openings back to the previous one: the settled day the read was taken for
        day = activities.latest('2026-10-12T00:01:00.000Z', '2026-10-13T00:01:00.000Z', self.root)
        self.assertEqual((day['status'], day['file']), ('complete', '2026-10-14.json'))
        self.assertEqual(activities.latest(None, None, self.root)['status'], 'partial')
        self.assertIsNone(activities.latest(None, None, self.root / 'none'))

    def test_an_exhausted_page_bound_is_partial_with_censuss_reason(self):
        with patch.object(activities, 'MAX_PAGES', 2):
            activities.daily(Api(row(i) for i in range(250)), T0.replace(day=15), self.root, opening={'as_of': '2026-10-15T00:01:00.000Z'})
            src = activities.latest('2026-10-15T00:01:00Z', '2026-10-15T00:01:30Z', self.root)
        self.assertEqual((src['status'], src['reason'], src['file']), ('partial', 'activity_coverage:unknown: page_bound_exhausted', '2026-10-15.json'))

    def test_a_tampered_body_or_manifest_is_unavailable_not_trusted(self):
        p = self.root / '2026-10-14.json'
        stored = p.read_text()
        d = json.loads(stored)
        sha = d['receipts'][0]['sha256']
        d['bodies'][sha] = d['bodies'][sha].replace('250.5', '9999')
        p.write_text(json.dumps(d))
        src = activities.latest('2026-10-14T00:01:00Z', '2026-10-14T00:01:30Z', self.root)
        self.assertEqual(src['status'], 'unavailable')
        self.assertIn('activities_receipt_mismatch', src['reason'])
        d = json.loads(stored)
        d['receipts'][0]['requested_at'] = '2026-10-14T00:00:00.000Z'  # the receipt changed under the manifest
        p.write_text(json.dumps(d))
        self.assertIn('activities_manifest_mismatch', activities.latest(None, None, self.root)['reason'])
        (self.root / '2026-10-15.json').write_text('not json')  # an unreadable file is skipped
        self.assertEqual(activities.latest(None, None, self.root)['file'], '2026-10-14.json')

    def test_served_in_the_reconciliation(self):
        snapshot.daily(Api_snapshot(), T0.replace(minute=1), self.snaps)
        value = {'account': {'status': 'current', 'asOf': '2026-10-14T00:01:30+00:00', 'cash': 4251.75},
                 'positions': [{'symbol': 'SPY', 'qty': 2.0}]}
        rec = reconcile.from_ledger(value, path=self.root / 'no-ledger.sqlite', snapshots=self.snaps, activity_dir=self.root)
        self.assertEqual((rec['activities']['status'], rec['activities']['as_of']), ('complete', '2026-10-14T00:02:00.000Z'))
        out = reconcile.view(value, path=self.root / 'no-ledger.sqlite', snapshots=self.snaps, activity_dir=self.root)
        acts = out['sources']['activities']
        self.assertEqual((acts['status'], acts['reason'], acts['rows'], len(acts['receipts'])), ('complete', None, 3, 4))
        self.assertEqual(acts['receipts'][0]['endpoint'], activities.ENDPOINT)
        self.assertEqual(out['activity']['counted'], 2)  # the FILL row is evidence for the fills source, not an activity line
        self.assertEqual((out['cash']['lines']['external_flows']['amount'], out['cash']['lines']['dividends_interest']['amount']), (250.5, 1.25))
        self.assertEqual(out['cash']['status'], 'unavailable')  # fills: ledger_not_found; never balanced by assumption
        self.assertIn('fills:unavailable', out['cash']['reason'])
        none = reconcile.from_ledger(value, path=self.root / 'no-ledger.sqlite', snapshots=self.snaps, activity_dir=self.root / 'none')
        self.assertEqual((none['activities']['status'], none['activities']['reason']), ('unavailable', reconcile.ACTIVITIES_UNAVAILABLE))


class Api_snapshot:
    """An account client for the opening snapshot (lab.accounting.snapshot) of the served test."""
    configured = True

    def get_bytes(self, path):
        return 200, {'/v2/account': b'{"id":"a1","cash":"4000.00"}',
                     '/v2/positions': b'[{"asset_id":"p1","symbol":"SPY","qty":"2"}]'}[path]


if __name__ == '__main__':
    unittest.main()
