"""The daily order census (lab/accounting/orders_census.py): receipted ``after_order_id``/``before_order_id`` walks through
``Alpaca.get_bytes``, ID-cursor termination, one file per UTC day, pruning, and the reconciliation's ``orders`` source
(docs/operations/reconciliation.md). Every row is invented; nothing touches the network."""
import json
import logging
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl

from lab.accounting import census, orders_census, reconcile, snapshot

T0 = datetime(2026, 10, 14, 0, 3, tzinfo=timezone.utc)  # when the day's census is read (after the activity stream)
AFTER = '2026-10-11T00:01:00.000Z'  # three days before the opening snapshot's as_of (activities.LOOKBACK): the window's A
OPENING = {'as_of': '2026-10-14T00:01:00.000Z'}


def order(i, **kw):
    """One order in Alpaca's own shape; ids sort by submission, as Alpaca's do."""
    base = {'id': f'o{i:04d}', 'client_order_id': f'lab-{i}', 'symbol': 'SPY', 'side': 'buy', 'qty': '2',
            'filled_qty': '2', 'status': 'filled', 'submitted_at': f'2026-10-14T00:01:{i % 60:02d}Z', 'type': 'market'}
    return {**base, **kw}


class Api:
    """The account client as the acquisition uses it: ``get_bytes`` only (lab.trading.live.Alpaca), serving a fixed list of
    orders by the documented ID cursors (``after_order_id`` ascending, ``before_order_id`` descending)."""
    key, secret, configured = 'PKTEST', 'secret', True

    def __init__(self, rows=(), fail=None, body=None, desc_rows=None, inclusive=False, time_rows=None, precision=False):
        self.rows, self.fail, self.body, self.calls = list(rows), fail, body, []
        self.desc_rows = list(desc_rows) if desc_rows is not None else self.rows  # what the descending walk sees
        self.inclusive = inclusive   # the cursor order comes back on its own page (Alpaca, 2026-10-21)
        self.time_rows = list(time_rows) if time_rows is not None else self.rows  # what the time walk sees
        # Alpaca, 2026-10-24: the plain page (no cursor, no `after`) renders timestamps at nanoseconds, a cursor or
        # `after` page at microseconds, and `after` is met at microseconds inclusively (the boundary row again)
        self.precision = precision

    @staticmethod
    def _micro(ts):
        return re.sub(r'\.(\d{6})\d+Z$', r'.\1Z', ts)

    def _render(self, rows, plain):
        if not self.precision or plain:
            return rows
        return [{**r, 'submitted_at': self._micro(r['submitted_at'])} for r in rows]

    def get_bytes(self, path):
        self.calls.append(path)
        if self.fail:
            raise self.fail
        if self.body is not None:
            return 200, self.body
        endpoint, _, qs = path.partition('?')
        assert endpoint == orders_census.ENDPOINT, path
        q = dict(parse_qsl(qs))
        assert (q['status'], q['nested']) == ('all', 'false'), q
        if 'until' in q:   # the time-only fallback: after (exclusive) < submitted_at < until (exclusive), by time
            assert q['direction'] == 'asc' and not ({'after_order_id', 'before_order_id'} & set(q)), q
            after = q.get('after')
            if self.precision and after is not None:
                seq = [r for r in sorted(self.time_rows, key=lambda r: r['submitted_at'])
                       if self._micro(r['submitted_at']) >= self._micro(after) and r['submitted_at'] < q['until']]
            else:
                seq = [r for r in sorted(self.time_rows, key=lambda r: r['submitted_at'])
                       if (after is None or r['submitted_at'] > after) and r['submitted_at'] < q['until']]
            return 200, json.dumps(self._render(seq[:int(q['limit'])], after is None), separators=(',', ':')).encode()
        seq = self.rows if q['direction'] == 'asc' else list(reversed(self.desc_rows))
        cursor = q.get(orders_census.CURSORS[q['direction']])
        if cursor is not None:
            seq = seq[[r['id'] for r in seq].index(cursor) + (0 if self.inclusive else 1):]
        return 200, json.dumps(self._render(seq[:int(q['limit'])], cursor is None), separators=(',', ':')).encode()


def params(api):
    return [dict(parse_qsl(p.partition('?')[2])) for p in api.calls]


class Take(unittest.TestCase):
    def test_both_walks_by_id_cursor_to_the_terminal_empty_page_with_receipts(self):
        api = Api(order(i) for i in range(650))
        acq = orders_census.take(api, AFTER, T0)
        asc, desc = params(api)[:3], params(api)[3:]
        self.assertEqual(len(api.calls), 6)  # 500, 150, then the empty page that proves the end; both directions
        self.assertEqual([p.get('after_order_id') for p in asc], [None, 'o0499', 'o0649'])
        self.assertEqual([p.get('before_order_id') for p in desc], [None, 'o0150', 'o0000'])
        self.assertEqual({(p['status'], p['nested'], p['limit'], p['direction']) for p in asc}, {('all', 'false', '500', 'asc')})
        self.assertFalse({'after', 'until'} & set(asc[0]))  # no time filter: a census of the account, not a window read
        self.assertEqual((acq['day'], acq['as_of'], acq['window_start'], acq['window_end'], acq['account']),
                         ('2026-10-14', acq['receipts'][0]['requested_at'], AFTER, '2026-10-14T00:03:00.000Z', 'alpaca:strategy'))
        self.assertEqual([r['id'] for r in acq['rows']], [order(i)['id'] for i in range(650)])  # Alpaca's own fields, in id order
        self.assertEqual(acq['rows'][7], order(7))
        self.assertEqual([r['row_count'] for r in acq['receipts']], [500, 150, 0, 500, 150, 0])
        self.assertEqual([r['params']['direction'] for r in acq['receipts']], ['asc'] * 3 + ['desc'] * 3)
        self.assertEqual((acq['receipts'][1]['endpoint'], acq['receipts'][1]['params']['after_order_id'], acq['receipts'][1]['status']),
                         (orders_census.ENDPOINT, 'o0499', 200))
        self.assertTrue(census.verify_manifest(acq['manifest']))
        self.assertEqual(set(acq['bodies']), {r['sha256'] for r in acq['receipts']})
        enum = acq['enumeration']
        # both walks terminated and agree, but no attempt cids are stated, so census is unknown and its proof consistency only
        self.assertEqual((enum['status'], enum['reasons'], enum['proof'], enum['receipt_bound'], enum['first_requested_at']),
                         ('unknown', ['local_attempts_not_supplied'], 'consistency_only', True, '2026-10-14T00:03:00Z'))
        self.assertEqual((enum['walks']['asc']['status'], enum['walks']['desc']['status']), ('terminated', 'terminated'))
        self.assertEqual((enum['selection']['status'], enum['selection']['reasons'], len(enum['selection']['ids'])),
                         ('unknown', ['lookback_unknown'], 650))
        page = census.page_from_receipt(acq['receipts'][1], acq['bodies'][acq['receipts'][1]['sha256']].encode())
        self.assertEqual(page['rows'][0]['id'], 'o0500')

    def test_an_empty_account_is_two_requests_per_direction(self):
        api = Api()
        acq = orders_census.take(api, AFTER, T0)
        self.assertEqual(len(api.calls), 4)  # an empty first page, then one more cursor request that returns empty
        self.assertEqual((acq['rows'], acq['enumeration']['walks']['asc']['status']), ([], 'terminated'))

    def test_a_cursor_that_stops_advancing_ends_the_walk_and_the_time_walk_stands_in(self):
        # 2026-10-21: after_order_id returned the cursor order's own page twenty times; before_order_id cycled.
        api = Api((order(i) for i in range(247)), inclusive=True)
        acq = orders_census.take(api, AFTER, T0)
        # the short page, then the cursor page that added nothing, per direction; then the time walk: 247, empty
        self.assertEqual(len(api.calls), 6)
        self.assertEqual([r['row_count'] for r in acq['receipts']], [247, 1, 247, 1, 247, 0])
        tw = params(api)[4:]
        self.assertEqual([(p['direction'], p['until'], p.get('after')) for p in tw],
                         [('asc', '2026-10-14T00:03:00.000Z', None), ('asc', '2026-10-14T00:03:00.000Z', '2026-10-14T00:01:59Z')])
        self.assertEqual(len(acq['rows']), 247)
        walks = acq['enumeration']['walks']
        self.assertEqual((walks['asc']['status'], walks['asc']['reasons']), ('unknown', ['cursor_fixed_point']))
        self.assertEqual((walks['desc']['status'], walks['desc']['reasons']), ('unknown', ['cursor_fixed_point']))
        self.assertEqual((walks['time']['terminated'], walks['time']['reasons'], walks['time']['pages'], walks['time']['rows'],
                          walks['time']['boundaries'], walks['time']['stood_in']), (True, ['lookback_unknown'], 2, 247, [], True))
        # the time walk terminated and returned every id the ID walks did: only the missing attempt set keeps it unknown
        self.assertEqual((acq['enumeration']['status'], acq['enumeration']['reasons']),
                         ('unknown', ['local_attempts_not_supplied']))
        self.assertTrue(acq['enumeration']['receipt_bound'])
        self.assertTrue(census.verify_manifest(acq['manifest']))

    def test_two_renderings_of_one_timestamp_are_one_order_and_the_boundary_row_again_ends_the_time_walk(self):
        # 2026-10-24, production: the plain page rendered submitted_at at nanoseconds and every cursor or `after` page
        # at microseconds, so the cursor page's rows were fingerprint conflicts and the time walk alternated the two
        # renderings of the last row's submitted_at for twenty pages (after=...451Z answered with ...601Z and back)
        rows = [order(i, submitted_at=f'2026-10-14T00:01:{i:02d}.882601451Z') for i in range(5)]
        api = Api(rows, inclusive=True, precision=True)
        acq = orders_census.take(api, AFTER, T0)
        self.assertEqual([r['row_count'] for r in acq['receipts']], [5, 1, 5, 1, 5, 1])   # two pages per walk, then stop
        tw = params(api)[4:]
        self.assertEqual([p.get('after') for p in tw], [None, '2026-10-14T00:01:04.882601451Z'])
        enum = acq['enumeration']
        self.assertEqual((enum['status'], enum['reasons']), ('unknown', ['local_attempts_not_supplied']))
        self.assertEqual((enum['walks']['asc']['reasons'], enum['walks']['desc']['reasons']),
                         (['cursor_fixed_point'], ['cursor_fixed_point']))
        self.assertEqual((enum['walks']['time']['terminated'], enum['walks']['time']['pages'], enum['walks']['time']['stood_in'],
                          enum['walks']['time']['boundaries']), (True, 2, True, []))
        self.assertEqual(len(acq['rows']), 5)   # one record per order, the plain page's rendering
        self.assertEqual([r['submitted_at'] for r in acq['rows']][-1], '2026-10-14T00:01:04.882601451Z')
        # a field that really moved is still a conflict, under either rendering
        moved = [dict(order(i, submitted_at=f'2026-10-14T00:01:{i:02d}.882601451Z'), filled_qty='1' if i == 2 else '2')
                 for i in range(5)]
        differs = orders_census.take(Api(rows, inclusive=True, precision=True, time_rows=moved), AFTER, T0)
        self.assertEqual(differs['enumeration']['status'], 'conflict')
        self.assertEqual(list(differs['enumeration']['walks']['time'].items())[:0], [])
        self.assertEqual(orders_census.conflict_fields(
            {rid: [{'record': r} for r in [rows[2], moved[2]]] for rid in ['o0002']}), {'o0002': ['filled_qty']})

    def test_the_time_walk_is_not_read_when_both_id_walks_terminate(self):
        api = Api(order(i) for i in range(3))
        acq = orders_census.take(api, AFTER, T0)
        self.assertEqual(len(api.calls), 4)
        self.assertNotIn('time', acq['enumeration']['walks'])

    def test_a_time_walk_that_misses_an_id_or_differs_in_payload_does_not_stand_in(self):
        rows = [order(i) for i in range(5)]
        short = orders_census.take(Api(rows, inclusive=True, time_rows=rows[:4]), AFTER, T0)
        self.assertEqual((short['enumeration']['status'], short['enumeration']['reasons']),
                         ('incomplete', ['cursor_fixed_point', 'local_attempts_not_supplied', 'time_walk_id_mismatch']))
        self.assertFalse(short['enumeration']['walks']['time']['stood_in'])
        self.assertEqual(len(short['rows']), 5)
        twin = dict(order(2), status='canceled', filled_qty='0')
        differs = orders_census.take(Api(rows, inclusive=True, time_rows=rows[:2] + [twin] + rows[3:]), AFTER, T0)
        self.assertEqual(differs['enumeration']['status'], 'conflict')
        self.assertIn('time_walk_fingerprint_conflict', differs['enumeration']['reasons'])
        self.assertEqual([r['id'] for r in differs['rows']], ['o0000', 'o0001', 'o0003', 'o0004', 'o0002', 'o0002'])
        extra = orders_census.take(Api(rows, inclusive=True, time_rows=rows + [order(9)]), AFTER, T0)
        self.assertEqual(extra['enumeration']['reasons'], ['local_attempts_not_supplied'])  # a record only the time walk saw is served
        self.assertEqual([r['id'] for r in extra['rows']][-1], 'o0009')

    def test_a_time_walk_boundary_leaves_the_id_walks_verdict(self):
        rows = [order(i, submitted_at='2026-10-14T00:01:00Z') for i in range(250)]   # one instant: saturated pages
        with patch.object(orders_census, 'LIMIT', 100):
            acq = orders_census.take(Api(rows, inclusive=True), AFTER, T0)
        tw = acq['enumeration']['walks']['time']
        self.assertEqual((tw['stood_in'], tw['pages'], tw['status']), (False, 3, 'incomplete'))
        self.assertIn({'page': 0, 'reason': 'saturated_timestamp'}, tw['boundaries'])
        self.assertIn({'page': 0, 'reason': 'exclusive_advance'}, tw['boundaries'])
        self.assertIn('cursor_fixed_point', acq['enumeration']['reasons'])

    def test_the_page_bound_is_never_truncated_complete(self):
        api = Api(order(i) for i in range(250))
        with patch.object(orders_census, 'MAX_PAGES', 2), patch.object(orders_census, 'LIMIT', 100):
            acq = orders_census.take(api, AFTER, T0)
        self.assertEqual(len(api.calls), 6)  # two pages per ID walk, then the time walk's two: all at the bound
        self.assertEqual((acq['enumeration']['status'], acq['enumeration']['reasons']),
                         ('unknown', ['local_attempts_not_supplied', 'page_bound_exhausted']))
        tw = acq['enumeration']['walks']['time']
        self.assertEqual((tw['stood_in'], tw['terminated'], tw['pages']), (False, False, 2))
        self.assertEqual(len(acq['rows']), 250)  # the rows read are kept; the status says they are not all of them

    def test_a_conflicting_payload_is_kept_in_every_variant(self):
        twin = dict(order(1), filled_qty='1')  # the same id with another payload on the descending walk
        acq = orders_census.take(Api([order(i) for i in range(3)], desc_rows=[order(0), twin, order(2)]), AFTER, T0)
        self.assertEqual(acq['enumeration']['status'], 'conflict')
        self.assertEqual([r['id'] for r in acq['rows']], ['o0000', 'o0002', 'o0001', 'o0001'])

    def test_a_body_that_is_not_a_list_or_a_row_without_its_id_raises(self):
        with self.assertRaises(ValueError):
            orders_census.take(Api(body=b'{"message":"forbidden"}'), AFTER, T0)
        with self.assertRaises(ValueError):
            orders_census.take(Api(body=b'[{"symbol":"SPY"}]'), AFTER, T0)  # a row without its id: no cursor


class Wire(unittest.TestCase):
    def test_a_client_whose_call_is_stubbed_without_raw_takes_nothing(self):
        # the service and scheduler tests stub Alpaca._call(url, method, body): the read then fails closed, off the network
        from lab.trading import live
        orders_census._WARNED.clear()
        with tempfile.TemporaryDirectory() as d, patch.object(live.Alpaca, '_call', lambda self, url, method='GET', body=None: []), \
                self.assertLogs('lab.accounting.orders_census', 'WARNING') as logs:
            self.assertIsNone(orders_census.daily(live.Alpaca('PKTEST', 's'), root=Path(d) / 'orders', snapshots=Path(d) / 'none'))
            self.assertEqual(list(Path(d).iterdir()), [])
        self.assertIn('TypeError', logs.output[0])


class Daily(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / 'orders'
        orders_census._WARNED.clear()

    def test_one_file_per_utc_day_written_once(self):
        api = Api([order(1)])
        first = orders_census.daily(api, T0, self.root, opening=OPENING)
        again = orders_census.daily(api, T0.replace(hour=15), self.root, opening=OPENING)
        self.assertEqual((first['window_start'], first['window_end']), (AFTER, '2026-10-14T00:03:00.000Z'))
        self.assertEqual(again, first)  # the later read of the day never replaces the first
        self.assertEqual(len(api.calls), 4)
        self.assertEqual([p.name for p in self.root.iterdir()], ['2026-10-14.json'])  # no tmp file left behind

    def test_the_opening_is_read_from_the_snapshot_store_when_not_given(self):
        snaps = Path(self.dir.name) / 'snapshots'
        snaps.mkdir()
        (snaps / '2026-10-14.json').write_text(json.dumps({'as_of': '2026-10-14T00:01:00.000Z', 'positions': [], 'cash': '1'}))
        self.assertEqual(orders_census.daily(Api(), T0, self.root, snapshots=snaps)['window_start'], AFTER)
        self.assertEqual(orders_census.daily(Api(), T0.replace(day=15), self.root, snapshots=snaps / 'none')['window_start'],
                         '2026-09-22T00:00:00.000Z')  # ledger.START less three days

    def test_a_failed_read_leaves_the_day_without_a_file_and_warns_once_a_day(self):
        with self.assertLogs('lab.accounting.orders_census', 'WARNING') as logs:
            self.assertIsNone(orders_census.daily(Api(fail=OSError('down')), T0, self.root))
            self.assertIsNone(orders_census.daily(Api(fail=OSError('down')), T0.replace(minute=4), self.root))
            self.assertIsNone(orders_census.daily(Api(fail=OSError('down')), T0.replace(day=15), self.root))
        self.assertEqual(len(logs.output), 2)  # once per UTC day, not once per account read
        self.assertIn('no order census for 2026-10-14', logs.output[0])
        self.assertIn('no order census for 2026-10-15', logs.output[1])
        self.assertFalse(self.root.exists())
        unconfigured = Api()
        unconfigured.configured = False
        with self.assertNoLogs('lab.accounting.orders_census', logging.WARNING):
            self.assertIsNone(orders_census.daily(unconfigured, T0, self.root))

    def test_prune_keeps_the_newest_days(self):
        self.root.mkdir()
        for d in range(1, 40):
            (self.root / (f'2026-09-{d:02d}.json' if d <= 30 else f'2026-10-{d - 30:02d}.json')).write_text('{}')
        self.assertEqual(orders_census.prune(self.root, keep=35), 4)
        names = sorted(p.name for p in self.root.iterdir())
        self.assertEqual((len(names), names[0], names[-1]), (35, '2026-09-05.json', '2026-10-09.json'))


class Latest(unittest.TestCase):
    ROWS = [order(1), order(2, status='canceled', filled_qty='0'), order(3, status='new', filled_qty='0')]
    START, END = '2026-10-14T00:01:00.000Z', '2026-10-14T00:01:30+00:00'

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / 'orders'
        self.snaps = Path(self.dir.name) / 'snapshots'
        orders_census._WARNED.clear()
        for day in (13, 14):
            orders_census.daily(Api(self.ROWS if day == 14 else []), T0.replace(day=day), self.root,
                                opening={'as_of': f'2026-10-{day}T00:01:00.000Z'})

    def test_partial_with_censuss_reason_while_no_attempts_are_stated(self):
        src = orders_census.latest(self.START, self.END, self.root)
        self.assertEqual((src['status'], src['reason'], src['file'], src['as_of']),
                         ('partial', 'order_census:unknown: local_attempts_not_supplied', '2026-10-14.json', '2026-10-14T00:03:00.000Z'))
        self.assertEqual([r['id'] for r in src['rows']], [r['id'] for r in self.ROWS])
        self.assertEqual((src['window_start'], src['window_end'], src['observed_through']),
                         (AFTER, '2026-10-14T00:03:00.000Z', '2026-10-14T00:03:00Z'))
        self.assertEqual(set(src['receipts'][0]), set(orders_census.RECEIPT_KEYS))
        self.assertEqual([r['params']['direction'] for r in src['receipts']], ['asc', 'asc', 'desc', 'desc'])
        self.assertEqual(orders_census.latest(None, None, self.root)['status'], 'partial')
        self.assertIsNone(orders_census.latest(None, None, self.root / 'none'))

    def test_complete_only_with_the_desks_attempts_and_a_window_the_read_observed_through(self):
        cids = [o['client_order_id'] for o in self.ROWS]
        src = orders_census.latest(self.START, self.END, self.root, local_cids=cids)
        self.assertEqual((src['status'], src['reason']), ('complete', None))
        # a closing read after the census: orders submitted between are not observed, so partial, never assumed
        later = orders_census.latest(self.START, '2026-10-14T09:00:00+00:00', self.root, local_cids=cids)
        self.assertEqual(later['status'], 'partial')
        self.assertIn('order_census:unknown: observed through 2026-10-14T00:03:00Z', later['reason'])
        # an attempt the broker does not return: incomplete
        missing = orders_census.latest(self.START, self.END, self.root, local_cids=cids + ['lab-lost'])
        self.assertEqual((missing['status'], missing['reason']), ('partial', 'order_census:incomplete: local_attempt_missing'))
        # a walk read before the window started observed none of its orders: not served
        self.assertIsNone(orders_census.latest('2026-10-14T00:03:00Z', '2026-10-14T09:00:00Z', self.root))

    def test_the_served_source_names_its_conflicts_by_field(self):
        twin = dict(order(1), filled_qty='1', status='partially_filled')  # the order moved between the two walks
        root = Path(self.dir.name) / 'orders2'
        orders_census.daily(Api(self.ROWS, desc_rows=[self.ROWS[0] if False else twin] + self.ROWS[1:]), T0, root, opening=OPENING)
        src = orders_census.latest(self.START, self.END, root)
        self.assertEqual(src['status'], 'partial')
        self.assertIn('order_census:conflict', src['reason'])
        self.assertEqual(src['conflicts'], {'o0001': ['filled_qty', 'status']})
        self.assertEqual(src['conflict_values'], {'o0001': {'filled_qty': ['"2"', '"1"'], 'status': ['"filled"', '"partially_filled"']}})
        self.assertEqual(orders_census.latest(self.START, self.END, self.root)['conflicts'], {})
        self.assertEqual(orders_census.conflict_fields({}), {})
        self.assertEqual(orders_census.conflict_values({}), {})
        rec = reconcile.reconcile(reconcile.from_ledger(None, path=root / 'none.sqlite', order_dir=root))
        self.assertEqual(rec['sources']['orders']['conflicts'], {'o0001': ['filled_qty', 'status']})

    def test_an_exhausted_page_bound_is_partial_with_censuss_reason(self):
        with patch.object(orders_census, 'MAX_PAGES', 2), patch.object(orders_census, 'LIMIT', 100):
            orders_census.daily(Api(order(i) for i in range(250)), T0.replace(day=15), self.root, opening={'as_of': '2026-10-15T00:01:00.000Z'})
            src = orders_census.latest('2026-10-15T00:01:00Z', '2026-10-15T00:01:30Z', self.root,
                                       local_cids=[f'lab-{i}' for i in range(250)])
        self.assertEqual((src['status'], src['reason'], src['file']), ('partial', 'order_census:unknown: page_bound_exhausted', '2026-10-15.json'))

    def test_a_tampered_body_or_manifest_is_unavailable_not_trusted(self):
        p = self.root / '2026-10-14.json'
        stored = p.read_text()
        d = json.loads(stored)
        sha = d['receipts'][0]['sha256']
        d['bodies'][sha] = d['bodies'][sha].replace('"filled_qty":"2"', '"filled_qty":"9"')
        p.write_text(json.dumps(d))
        src = orders_census.latest(self.START, self.END, self.root)
        self.assertEqual(src['status'], 'unavailable')
        self.assertIn('orders_receipt_mismatch', src['reason'])
        d = json.loads(stored)
        d['receipts'][0]['requested_at'] = '2026-10-14T00:00:00.000Z'  # the receipt changed under the manifest
        p.write_text(json.dumps(d))
        self.assertIn('orders_manifest_mismatch', orders_census.latest(None, None, self.root)['reason'])
        (self.root / '2026-10-15.json').write_text('not json')  # an unreadable file is skipped
        self.assertEqual(orders_census.latest(None, None, self.root)['file'], '2026-10-14.json')

    def test_served_in_the_reconciliation_and_the_page_only_while_nothing_is_stored(self):
        snapshot.daily(Api_snapshot(), T0.replace(minute=1), self.snaps)
        page = [{'id': 'o0001', 'symbol': 'SPY', 'side': 'buy', 'qty': 2.0, 'filled_qty': 2.0, 'status': 'filled', 'submitted_at': '2026-10-14T00:01:01Z'}]
        value = {'account': {'status': 'current', 'asOf': self.END, 'cash': 4251.75},
                 'positions': [{'symbol': 'SPY', 'qty': 2.0}], 'orders': page}
        kw = {'path': self.root / 'no-ledger.sqlite', 'snapshots': self.snaps, 'activity_dir': self.root / 'none'}
        rec = reconcile.from_ledger(value, order_dir=self.root, **kw)
        self.assertEqual((rec['orders']['source'], rec['orders']['status'], rec['orders']['as_of'], len(rec['orders']['rows'])),
                         (orders_census.SOURCE, 'partial', '2026-10-14T00:03:00.000Z', 3))
        out = reconcile.view(value, order_dir=self.root, **kw)
        src = out['sources']['orders']
        self.assertEqual((src['status'], src['reason'], src['rows'], len(src['receipts'])),
                         ('partial', 'order_census:unknown: local_attempts_not_supplied', 3, 4))
        self.assertEqual(src['receipts'][0]['endpoint'], orders_census.ENDPOINT)
        self.assertEqual((out['orders']['total'], out['orders']['open_at_snapshot'], out['orders']['status']), (3, 1, 'unavailable'))
        self.assertIn('fills:unavailable', out['orders']['reason'])  # the ledger is not there; never balanced by assumption
        none = reconcile.from_ledger(value, order_dir=self.root / 'none', **kw)
        self.assertEqual((none['orders']['status'], none['orders']['reason'], len(none['orders']['rows'])),
                         ('partial', reconcile.ORDERS_PARTIAL, 1))  # the account job's page, unchanged

    def test_the_desks_attempts_come_from_the_split_records_beside_the_ledger(self):
        snapshot.daily(Api_snapshot(), T0.replace(minute=1), self.snaps)
        value = {'account': {'status': 'current', 'asOf': self.END, 'cash': 4251.75}, 'positions': [{'symbol': 'SPY', 'qty': 2.0}]}
        kw = {'path': self.root / 'no-ledger.sqlite', 'snapshots': self.snaps, 'activity_dir': self.root / 'none', 'order_dir': self.root}
        splits = self.root / reconcile.ATTEMPTS_FILE
        rec = lambda cid, at, **extra: json.dumps({'schema': 1, 'cid': cid, 'submitted_at': at, 'order_id': 'x', **extra})
        # every attempt the read could have observed is at the broker: complete
        splits.write_text('\n'.join([rec('lab-1', '2026-10-14T00:01:01Z'), rec('lab-2', '2026-10-14T00:01:02Z'),
                                      rec('lab-late', '2026-10-14T00:03:00.000Z')]) + '\n')  # at the read: not observable
        src = reconcile.from_ledger(value, **kw)['orders']
        self.assertEqual((src['status'], src['reason']), ('complete', None))
        # an attempt before the read that the broker does not return: incomplete, never balanced by assumption
        with open(splits, 'a') as f:
            f.write(rec('lab-lost', '2026-10-14T00:01:05Z') + '\n')
        src = reconcile.from_ledger(value, **kw)['orders']
        self.assertEqual((src['status'], src['reason']), ('partial', 'order_census:incomplete: local_attempt_missing'))
        # a closing read after the census: the attempts between are not checked, and the window is not observed through
        later = reconcile.from_ledger({**value, 'account': {**value['account'], 'asOf': '2026-10-14T09:00:00+00:00'}}, **kw)['orders']
        self.assertIn('local_attempt_missing', later['reason'])
        # an empty record for a window the record covers: declared empty, complete through the read
        splits.write_bytes(b'')
        src = reconcile.from_ledger(value, **kw)['orders']
        self.assertEqual((src['status'], src['reason']), ('complete', None))
        later = reconcile.from_ledger({**value, 'account': {**value['account'], 'asOf': '2026-10-14T09:00:00+00:00'}}, **kw)['orders']
        self.assertEqual(later['status'], 'partial')
        self.assertIn('order_census:unknown: observed through 2026-10-14T00:03:00Z', later['reason'])
        # only attempts after the read: nothing observable, the same declared-empty check
        splits.write_text(rec('lab-late', '2026-10-14T00:03:00.000Z') + '\n')
        self.assertEqual(reconcile.from_ledger(value, **kw)['orders']['status'], 'complete')
        # no record file at all: absent is not empty, so the attempts are not supplied
        splits.unlink()
        src = reconcile.from_ledger(value, **kw)['orders']
        self.assertEqual((src['status'], src['reason']), ('partial', 'order_census:unknown: local_attempts_not_supplied'))
        # the record named apart from the ledger
        other = self.root / 'attempts.jsonl'
        other.write_text(rec('lab-1', '2026-10-14T00:01:01Z') + '\n')
        self.assertEqual(reconcile.view(value, splits=other, **kw)['sources']['orders']['status'], 'complete')

    def test_a_bybit_demo_order_in_the_attempt_record_is_not_an_alpaca_attempt(self):
        """#2827: the crypto sleeves' Bybit demo orders share fill_splits.jsonl; Alpaca never sees them, so the census
        must not expect them. An Alpaca attempt (UUID or no order id) absent from the census is still missing."""
        snapshot.daily(Api_snapshot(), T0.replace(minute=1), self.snaps)
        value = {'account': {'status': 'current', 'asOf': self.END, 'cash': 4251.75}, 'positions': [{'symbol': 'SPY', 'qty': 2.0}]}
        kw = {'path': self.root / 'no-ledger.sqlite', 'snapshots': self.snaps, 'activity_dir': self.root / 'none', 'order_dir': self.root}
        splits = self.root / reconcile.ATTEMPTS_FILE
        rec = lambda cid, at, oid, **extra: json.dumps({'schema': 1, 'cid': cid, 'submitted_at': at, 'order_id': oid, **extra})
        uuid = '0a000000-0000-4000-8000-000000000001'
        bybit = rec('lab-2026-11-06-crypto-0010-BATUSD', '2026-10-14T00:01:03Z', '2341997688452812032', kind='crypto')
        splits.write_text('\n'.join([rec('lab-1', '2026-10-14T00:01:01Z', uuid), rec('lab-2', '2026-10-14T00:01:02Z', uuid),
                                      bybit]) + '\n')
        src = reconcile.from_ledger(value, **kw)['orders']
        self.assertEqual((src['status'], src['reason']), ('complete', None))  # the Bybit order is not expected at Alpaca
        for lost in (rec('lab-lost', '2026-10-14T00:01:05Z', 'ffffffff-0000-4000-8000-000000000001'),
                     rec('lab-raised', '2026-10-14T00:01:05Z', None, submit_error='TimeoutError: timed out')):
            splits.write_text('\n'.join([rec('lab-1', '2026-10-14T00:01:01Z', uuid), bybit, lost]) + '\n')
            src = reconcile.from_ledger(value, **kw)['orders']
            self.assertEqual((src['status'], src['reason']), ('partial', 'order_census:incomplete: local_attempt_missing'))


class Api_snapshot:
    """An account client for the opening snapshot (lab.accounting.snapshot) of the served test."""
    configured = True

    def get_bytes(self, path):
        return 200, {'/v2/account': b'{"id":"a1","cash":"4000.00"}',
                     '/v2/positions': b'[{"asset_id":"p1","symbol":"SPY","qty":"2"}]'}[path]


if __name__ == '__main__':
    unittest.main()
