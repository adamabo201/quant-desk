"""The broker census library (``lab.accounting.census``, CENSUS52 v1.1 for #372/#321) on synthetic recorded responses only.

No network, no account, no files: every page, order, activity and split record below is invented, and every time is
pinned. Each design fixture has its own test, named ``test_fNN_...``:

* v0 §8 fixtures 1-11 (fixture 11 as revised by v1 §6B: the census never promotes ownership);
* v1 §8 fixtures 12, 14, 15 (v1's fixture 13 is superseded by v1.1's 13', ``test_f13p_...``);
* v1.1 §8 fixtures 13', 16, 17, 18.

Only the fixtures over the functions the desk still uses are here: the merge, L1 row, fill-link, 4B and
finality/population fixtures went with those functions on 2026-11-24 (git history restores them).

The remaining tests cover the L0 receipts, canonical JSON, order identity, walk validation and the module's purity
(no I/O imports, no mutable module state). ``ReviewFindings`` holds one counterexample per minor finding of the first
review (``test_mN_...``) and per follow-up (``test_follow_up_...``)."""
from __future__ import annotations

import ast
import hashlib
import json
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from lab.accounting import census as C

A = '2026-10-01T00:00:00Z'  # window start
B = '2026-10-02T00:00:00Z'  # window end (exclusive)
BEFORE_A = '2026-09-30T23:59:59Z'  # an exclusive `after` just before A
LATER = '2026-10-05T00:00:00Z'  # when the recorded pages were requested
SHA = 'ab' * 32
WEEK = timedelta(days=7)


def fill(fid, t, order_id, qty, cum, leaves, side='buy', price='100', symbol='BTC/USD'):
    return {'id': fid, 'activity_type': 'FILL', 'transaction_time': t, 'type': 'fill' if leaves == '0' else
            'partial_fill', 'price': price, 'qty': qty, 'side': side, 'symbol': symbol, 'leaves_qty': leaves,
            'cum_qty': cum, 'order_id': order_id, 'order_status': 'filled' if leaves == '0' else 'partially_filled'}


def order(oid, submitted, filled_qty='1', status='filled', cid=None, symbol='BTC/USD'):
    return {'id': oid, 'client_order_id': cid or f'cid-{oid}', 'submitted_at': submitted, 'status': status,
            'filled_qty': filled_qty, 'qty': '1', 'symbol': symbol}


def _chunks(seq, limit):
    chunks = [seq[i:i + limit] for i in range(0, len(seq), limit)]
    if not chunks or len(chunks[-1]) == limit:
        chunks.append([])  # the short page
    chunks.append([])  # one more cursor request that returns empty
    return chunks


def order_pages(rows, direction, *, limit=500, at='2026-10-03T00:00:00Z'):
    """A recorded cursor walk over ``rows`` (given in ascending order), ending with the terminal empty page."""
    seq = list(rows) if direction == 'asc' else list(reversed(rows))
    key = 'after_order_id' if direction == 'asc' else 'before_order_id'
    pages, cursor = [], None
    for chunk in _chunks(seq, limit):
        params = {'status': 'all', 'nested': 'false', 'limit': str(limit), 'direction': direction}
        if cursor is not None:
            params[key] = cursor
        pages.append({'params': params, 'requested_at': at, 'rows': chunk})
        if chunk:
            cursor = chunk[-1]['id']
    return pages


def activity_pages(rows, direction, *, after=BEFORE_A, until=B, page_size=100, at=LATER):
    seq = list(rows) if direction == 'asc' else list(reversed(rows))
    pages, cursor = [], None
    for chunk in _chunks(seq, page_size):
        params = {'after': after, 'until': until, 'direction': direction, 'page_size': str(page_size)}
        if cursor is not None:
            params['page_token'] = cursor
        pages.append({'params': params, 'requested_at': at, 'rows': chunk})
        if chunk:
            cursor = chunk[-1]['id']
    return pages


def bound(pages, endpoint='/v2/account/activities'):
    """The same pages recorded as L0 receipts plus bytes, then read back (receipt-bound)."""
    out = []
    for p in pages:
        body = json.dumps(p['rows'], separators=(',', ':')).encode()
        out.append(C.page_from_receipt(C.receipt(endpoint, p['params'], p['requested_at'], 200, body), body))
    return out


def enumerate_rows(rows, *, until=B, at=LATER, receipts=False, desc_rows=None):
    asc = activity_pages(rows, 'asc', until=until, at=at)
    desc = activity_pages(rows if desc_rows is None else desc_rows, 'desc', until=until, at=at)
    if receipts:
        asc, desc = bound(asc), bound(desc)
    return C.enumerate_activities(asc, desc, max_pages=20)


EVERY = 'every'  # census_of: the desk recorded an attempt for every listed order (its cid is a local attempt)


def census_of(orders, *, lifetime=WEEK, local_cids=EVERY, empty_reason=None, max_pages=10, desc_orders=None,
              at='2026-10-03T00:00:00Z', receipts=False, limit=500):
    asc = order_pages(orders, 'asc', limit=limit, at=at)
    desc = order_pages(orders if desc_orders is None else desc_orders, 'desc', limit=limit, at=at)
    if receipts:
        asc, desc = bound(asc, '/v2/orders'), bound(desc, '/v2/orders')
    cids = [o['client_order_id'] for o in orders] if local_cids == EVERY else local_cids
    return C.order_census(asc, desc, max_pages=max_pages, window_start=A, window_end=B, lifetime=lifetime,
                          local_cids=cids, local_cids_empty_reason=empty_reason)


def time_page(after, rows, *, until=B, **extra):
    """One page of the time-only order fallback (``after``/``until`` paging)."""
    params = {'status': 'all', 'nested': 'false', 'limit': '500', 'direction': 'asc', 'until': until, **extra}
    if after is not None:
        params['after'] = after
    return {'params': params, 'requested_at': LATER, 'rows': rows}


BEFORE_LOOKBACK = '2026-09-23T23:59:59Z'  # an exclusive `after` before A - L (L = WEEK)


class DesignFixtures(unittest.TestCase):
    """Design §8 fixtures 1-18."""

    def test_f01_activity_tie_across_page_boundary(self):
        t = '2026-10-01T12:00:00.123456789Z'
        rows = [fill(f'A-{i}', t, 'o1', '0.1', '0.1', '0') for i in (1, 2, 3)]
        asc = activity_pages(rows, 'asc', page_size=2)
        self.assertEqual([len(p['rows']) for p in asc], [2, 1, 0])  # the tie spans the page boundary
        enum = C.enumerate_activities(asc, activity_pages(rows, 'desc', page_size=2), max_pages=10)
        self.assertEqual(enum['status'], 'complete')
        self.assertEqual(enum['ids'], ['A-1', 'A-2', 'A-3'])
        # The old ledger's resume from MAX(at) of the stored rows (exclusive) loses the third tied fill.
        first = asc[0]['rows']
        resumed = [r for r in rows if r['transaction_time'] > max(x['transaction_time'] for x in first)]
        self.assertEqual(len(first) + len(resumed), 2)

    def test_f18_more_orders_than_the_limit_at_one_timestamp(self):
        t = '2026-10-01T12:00:00Z'
        orders = [order(f'o{i:04d}', t) for i in range(1200)]
        asc = order_pages(orders, 'asc')
        self.assertEqual([len(p['rows']) for p in asc], [500, 500, 200, 0])
        census = census_of(orders)
        self.assertEqual((census['status'], len(census['ids']), len(census['selection']['ids'])),
                         ('complete', 1200, 1200))
        omitted = census_of(orders, desc_orders=orders[:600] + orders[601:])
        self.assertEqual(omitted['status'], 'incomplete')
        self.assertIn('direction_id_mismatch', omitted['reasons'])
        changed = list(orders)
        changed[700] = dict(orders[700], status='canceled')
        self.assertEqual(census_of(orders, desc_orders=changed)['status'], 'conflict')
        exhausted = census_of(orders, max_pages=3)
        self.assertEqual((exhausted['status'], exhausted['reasons']), ('unknown', ['page_bound_exhausted']))

        kw = dict(max_pages=10, window_start=A, window_end=B, lifetime=WEEK)
        looped = C.order_time_walk([time_page(BEFORE_LOOKBACK, orders[:500])] * 3, **kw)
        advanced = C.order_time_walk([time_page(BEFORE_LOOKBACK, orders[:500]), time_page(t, []), time_page(t, [])],
                                     **kw)
        for walked in (looped, advanced):
            self.assertEqual(walked['status'], 'incomplete')
            self.assertIn({'page': 0, 'reason': 'saturated_timestamp'}, walked['boundaries'])
        self.assertIn({'page': 0, 'reason': 'tied_boundary'}, looped['boundaries'])
        self.assertIn({'page': 1, 'reason': 'repeated_request'}, looped['boundaries'])
        self.assertIn({'page': 0, 'reason': 'exclusive_advance'}, advanced['boundaries'])


class OrderIdentity(unittest.TestCase):
    """Alpaca, 2026-10-23/24: one order's timestamps rendered at nanoseconds on the plain page and microseconds on
    a cursor or ``after`` page, and ``after=<the last row's submitted_at>`` answered with that row again."""

    NS, US = '2026-10-23T15:30:45.882601451Z', '2026-10-23T15:30:45.882601Z'

    def test_two_renderings_of_a_timestamp_are_one_identity_and_a_moved_field_is_not(self):
        a, b = order('x1', self.NS), order('x1', self.US)
        self.assertNotEqual(C.fingerprint(a), C.fingerprint(b))   # the bytes differ, and the receipts keep them
        self.assertEqual(C.order_identity(a), C.order_identity(b))
        zeros = order('x1', '2026-10-23T15:30:45.882601000Z')
        self.assertEqual(C.order_identity(zeros), C.order_identity(b))
        self.assertEqual(C._order_canonical({'t': '2026-10-23T15:30:45.000Z', 'u': '2026-10-23T15:30:45+00:00', 'n': ['2026-10-23T15:30:45.1234567Z']}),
                         {'t': '2026-10-23T15:30:45Z', 'u': '2026-10-23T15:30:45+00:00', 'n': ['2026-10-23T15:30:45.123457Z']})
        self.assertEqual(C._order_canonical('not a time'), 'not a time')
        self.assertNotEqual(C.order_identity(a), C.order_identity(order('x1', self.NS, filled_qty='0.5')))
        self.assertNotEqual(C.order_identity(a), C.order_identity(order('x1', '2026-10-23T15:30:45.882602Z')))

    def test_alpacas_rounded_rendering_with_its_source_is_one_identity(self):
        # #2791, production census 2026-10-23 (order 8ef9f9b8): the plain page served microseconds rounded, not cut,
        # with source "access_key"; the cursor page served nanoseconds with source null. Every day since 2026-10-21
        # read this as fingerprint_conflict.
        micro = dict(order('8ef9f9b8', '2026-10-22T14:00:51.936283Z'), source='access_key',
                     created_at='2026-10-22T14:00:44.764456Z', filled_at='2026-10-22T14:00:54.404856Z',
                     updated_at='2026-10-22T14:00:54.406518Z')
        nano = dict(order('8ef9f9b8', '2026-10-22T14:00:51.936283394Z'), source=None,
                    created_at='2026-10-22T14:00:44.764456348Z', filled_at='2026-10-22T14:00:54.404856283Z',
                    updated_at='2026-10-22T14:00:54.406518452Z')
        self.assertEqual(C.order_identity(micro), C.order_identity(nano))
        self.assertEqual(C._order_canonical('2026-10-22T14:00:54.658913949Z'), '2026-10-22T14:00:54.658914Z')
        self.assertEqual(C._order_canonical('2026-10-31T23:59:59.9999996Z'), '2026-11-01T00:00:00Z')  # the carry
        self.assertEqual(C._order_canonical('2026-10-22T14:00:54.0000004Z'), '2026-10-22T14:00:54Z')
        # a lifecycle change between the renderings is still a conflict, and so is a time more than half a microsecond apart
        self.assertNotEqual(C.order_identity(micro), C.order_identity(dict(nano, status='canceled')))
        self.assertNotEqual(C.order_identity(micro), C.order_identity(dict(nano, filled_at='2026-10-22T14:00:54.404857283Z')))
        rows = [dict(micro, id=f'o{i}', client_order_id=f'cid-o{i}') for i in range(3)]
        restated = [dict(nano, id=f'o{i}', client_order_id=f'cid-o{i}') for i in range(3)]
        self.assertEqual((census_of(rows, desc_orders=restated)['status'], census_of(rows, desc_orders=restated)['conflicts']),
                         ('complete', {}))

    def test_the_id_walks_agree_across_the_renderings(self):
        rows = [order(f'o{i}', f'2026-10-01T12:00:0{i}.882601451Z') for i in range(5)]
        micro = [dict(r, submitted_at=r['submitted_at'][:-4] + 'Z') for r in rows]
        self.assertEqual(census_of(rows, desc_orders=micro)['status'], 'complete')
        self.assertEqual(census_of(rows, desc_orders=micro)['conflicts'], {})
        moved = micro[:2] + [dict(micro[2], status='canceled')] + micro[3:]
        self.assertEqual(census_of(rows, desc_orders=moved)['status'], 'conflict')

    def test_the_boundary_row_again_after_a_short_page_is_terminal_and_after_a_full_page_a_boundary(self):
        kw = dict(max_pages=10, window_start=A, window_end=B, lifetime=WEEK)
        rows = [order(f'o{i}', f'2026-10-01T12:00:0{i}.882601451Z') for i in range(3)]
        again = dict(rows[-1], submitted_at=rows[-1]['submitted_at'][:-4] + 'Z')
        walked = C.order_time_walk([time_page(BEFORE_LOOKBACK, rows), time_page(rows[-1]['submitted_at'], [again])], **kw)
        self.assertEqual((walked['status'], walked['terminated'], walked['terminal'], walked['boundaries'], walked['pages']),
                         ('terminated', True, 'no_new_rows', [], 2))
        self.assertEqual((len(walked['records']), walked['conflicts']), (3, {}))
        empty = C.order_time_walk([time_page(BEFORE_LOOKBACK, rows), time_page(rows[-1]['submitted_at'], [])], **kw)
        self.assertEqual((empty['status'], empty['terminal']), ('terminated', 'empty'))
        # the boundary row again plus a new one: the walk goes on
        more = C.order_time_walk([time_page(BEFORE_LOOKBACK, rows), time_page(rows[-1]['submitted_at'], [again, order('o9', '2026-10-01T12:00:09Z')])], **kw)
        self.assertEqual((more['terminated'], more['terminal'], more['reasons']), (False, None, ['no_terminal_page']))
        # after a full page the repeat is an exclusive_advance boundary, as before, never terminal
        full = [order(f'o{i:04d}', f'2026-10-01T12:00:{i % 60:02d}.{i:09d}Z') for i in range(500)]
        last = dict(full[-1], submitted_at=full[-1]['submitted_at'][:-4] + 'Z')
        bounded = C.order_time_walk([time_page(BEFORE_LOOKBACK, full), time_page(full[-1]['submitted_at'], [last])], **kw)
        self.assertEqual((bounded['terminated'], bounded['status']), (False, 'incomplete'))
        self.assertIn({'page': 0, 'reason': 'exclusive_advance'}, bounded['boundaries'])
        # an `after` page with no id the walk had read, but on the first page, is not terminal
        first = C.order_time_walk([time_page(BEFORE_LOOKBACK, rows)], **kw)
        self.assertEqual((first['terminated'], first['reasons']), (False, ['no_terminal_page']))


class Receipts(unittest.TestCase):
    """L0 receipts, the manifest and canonical JSON."""

    def test_receipt_hashes_the_exact_bytes(self):
        body = b'[{"id":"a1","qty":"1"},{"id":"a2","qty":"2"}]'
        r = C.receipt('/v2/account/activities', {'direction': 'asc', 'page_size': 100}, LATER, 200, body)
        self.assertEqual((r['sha256'], r['size']), (hashlib.sha256(body).hexdigest(), len(body)))
        self.assertEqual((r['parse'], r['row_count'], r['first_id'], r['last_id']), ('list', 2, 'a1', 'a2'))
        junk = C.receipt('/v2/orders', {}, LATER, 502, b'<html>bad gateway</html>')
        self.assertEqual((junk['parse'], junk['row_count'], junk['status']), ('invalid', None, 502))
        m = C.manifest([r, junk], cutoff='2026-10-02T23:30:00Z')
        self.assertTrue(C.verify_manifest(m))
        self.assertEqual(m['sha256'], C.manifest([r, junk], cutoff='2026-10-02T23:30:00Z')['sha256'])
        self.assertNotEqual(m['sha256'], C.manifest([junk, r], cutoff='2026-10-02T23:30:00Z')['sha256'])
        m['receipts'][0]['sha256'] = '0' * 64
        self.assertFalse(C.verify_manifest(m))
        with self.assertRaises(C.CensusError) as cm:
            C.page_from_receipt(r, body + b' ')
        self.assertEqual(cm.exception.code, 'receipt_mismatch')
        with self.assertRaises(C.CensusError):
            C.receipt('/v2/orders?status=all', {}, LATER, 200, b'[]')

    def test_canonical_json_and_strict_parsing(self):
        obj = {'b': [1, 'é', None, True], 'a': {'y': 'x', 'x': -3}}
        self.assertEqual(C.canonical_json(obj), json.dumps(obj, sort_keys=True, separators=(',', ':'),
                                                           ensure_ascii=False))
        parsed = C.parse_body(b'{"p":1.10,"q":"0.5"}')
        self.assertEqual(parsed, {'p': Decimal('1.10'), 'q': '0.5'})
        self.assertEqual(C.canonical_json(parsed), '{"p":1.10,"q":"0.5"}')
        self.assertEqual(C.fingerprint(parsed), hashlib.sha256(b'{"p":1.10,"q":"0.5"}').hexdigest())
        for body, code in ((b'{"a":1,"a":2}', 'duplicate_key'), (b'[NaN]', 'nonfinite_number'),
                           (b'\xff', 'encoding_invalid'), (b'{', 'json_invalid')):
            with self.assertRaises(C.CensusError) as cm:
                C.parse_body(body)
            self.assertEqual(cm.exception.code, code)
        with self.assertRaises(C.CensusError):
            C.canonical_json({'qty': 1.5})
        self.assertEqual([C.to_decimal(v) for v in ('1.5', 7, 1.5, True, 'NaN', ' 1', '1_0')],
                         [Decimal('1.5'), Decimal(7), None, None, None, None, None])


class Semantics(unittest.TestCase):
    """Walk validation and module purity."""

    def test_walk_refuses_time_filters_broken_chains_and_short_pages(self):
        orders = [order(f'w{i}', '2026-10-01T01:00:00Z') for i in range(3)]
        timed = order_pages(orders, 'asc', limit=2)
        timed[0]['params']['after'] = A
        self.assertIn('time_filter_with_cursor', C.walk(timed, kind='orders', direction='asc', max_pages=10)['reasons'])
        broken = order_pages(orders, 'asc', limit=2)
        broken[1]['params']['after_order_id'] = 'w9'
        self.assertIn('cursor_chain_broken', C.walk(broken, kind='orders', direction='asc', max_pages=10)['reasons'])
        short = order_pages(orders, 'asc', limit=5)[:1]  # a short page alone is not proof
        walked = C.walk(short, kind='orders', direction='asc', max_pages=10)
        self.assertEqual((walked['status'], walked['reasons']), ('incomplete', ['no_terminal_page']))
        self.assertEqual(C.walk(order_pages(orders, 'asc', limit=5), kind='orders', direction='asc',
                                max_pages=10)['status'], 'terminated')
        # An empty account: [] then one more empty request, with the desk's statement that it made no attempts.
        empty = census_of([], local_cids=[], empty_reason='attempt log for the traversal is empty')
        self.assertEqual((empty['status'], empty['jointly_missing_check']), ('complete', 'declared_empty'))

    def test_module_is_pure(self):
        tree = ast.parse(Path(C.__file__).read_text(encoding='utf-8'))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules |= {a.name.split('.')[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                modules.add((node.module or '').split('.')[0])
        self.assertLessEqual(modules, {'__future__', 'collections', 'datetime', 'decimal', 'hashlib', 'json', 're',
                                       'types'})
        calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertFalse(calls & {'open', 'print', 'exec', 'eval', '__import__'})
        mutable = [k for k, v in vars(C).items() if not k.startswith('__') and isinstance(v, (dict, list, set))]
        self.assertEqual(mutable, [])


class ReviewFindings(unittest.TestCase):
    """The first review's minor findings on 945a9fd (PR #382), and two follow-ups: each test is the counterexample,
    which failed on 10c0a54 and passes now."""

    def test_m2_selection_status(self):
        oa = order('oa', '2026-10-01T01:00:00Z')
        declared = census_of([oa])
        self.assertEqual((declared['selection']['status'], declared['selection']['reasons']), ('complete', []))
        # No declared L: the selection is unknown.
        no_l = census_of([oa], lifetime=None)
        self.assertEqual((no_l['selection']['status'], no_l['selection']['reasons']), ('unknown', ['lookback_unknown']))
        # An order whose submitted_at is unreadable leaves the selection silently: now `incomplete`.
        odd = dict(order('oq', '2026-10-01T01:00:00Z'), submitted_at='yesterday')
        unplaced = census_of([oa, odd])
        self.assertEqual((unplaced['selection']['status'], unplaced['selection']['unplaced']), ('incomplete', ['oq']))
        # A conflicted order that may fall in the selection.
        changed = census_of([oa, order('ob', '2026-10-01T03:00:00Z')],
                            desc_orders=[oa, order('ob', '2026-10-01T03:00:00Z', status='canceled')])
        self.assertEqual((changed['selection']['status'], changed['selection']['conflicted']), ('conflict', ['ob']))
        # An old GTC order (submitted before A - L) is outside the selection.
        old = order('oo', '2026-09-20T00:00:00Z')
        census = census_of([old, oa])
        self.assertEqual((census['status'], census['selection']['status'], census['selection']['ids']),
                         ('complete', 'complete', ['oa']))

    def test_m6_time_walk_checks_its_parameters(self):
        rows = [order(f't{i}', f'2026-10-01T0{i}:00:00Z') for i in range(1, 4)]
        kw = dict(max_pages=10, window_start=A, window_end=B, lifetime=WEEK)

        def walk(first=BEFORE_LOOKBACK, second=None, rows=rows, **extra):
            return C.order_time_walk([time_page(first, rows, **extra),
                                      second or time_page(rows[-1]['submitted_at'], [], **extra)], **kw)

        good = walk()
        self.assertEqual((good['status'], good['reasons'], good['ids']), ('terminated', [], ['t1', 't2', 't3']))
        cases = {
            'param_not_allowed': walk(symbols='BTC/USD'),  # a filtered traversal is no census of the account
            'params_changed': walk(second=time_page(rows[-1]['submitted_at'], [], until='2026-10-01T12:00:00Z')),
            'nested_invalid': C.order_time_walk([{**time_page(BEFORE_LOOKBACK, rows), 'params': {
                k: v for k, v in time_page(BEFORE_LOOKBACK, rows)['params'].items() if k != 'nested'}},
                time_page(rows[-1]['submitted_at'], [])], **kw),
            'lookback_not_covered': walk(first='2026-09-30T00:00:00Z'),  # after A - L
            'until_invalid': walk(until='2026-10-01T12:00:00Z'),  # before B
            'payload_invalid': walk(rows=rows + [dict(order('tf', '2026-10-01T04:00:00Z'), qty=1.5)]),
        }
        for reason, result in cases.items():
            self.assertIn(reason, result['reasons'], reason)
            self.assertNotEqual(result['status'], 'terminated', reason)
        no_l = C.order_time_walk([time_page(BEFORE_LOOKBACK, rows), time_page(rows[-1]['submitted_at'], [])],
                                 **dict(kw, lifetime=None))
        self.assertEqual((no_l['status'], no_l['reasons']), ('unknown', ['lookback_unknown']))
        changed = dict(rows[2], status='canceled')
        clash = C.order_time_walk([time_page(BEFORE_LOOKBACK, rows), time_page(rows[1]['submitted_at'], [changed]),
                                   time_page(rows[-1]['submitted_at'], [])], **kw)
        self.assertEqual(clash['status'], 'conflict')
        self.assertEqual([v['record']['status'] for v in clash['conflicts']['t3']], ['filled', 'canceled'])
        self.assertEqual([v['record_origin']['page'] for v in clash['conflicts']['t3']], [0, 1])

    def test_follow_up_a_local_attempts_must_be_stated(self):
        orders = [order('o1', '2026-10-01T01:00:00Z', cid='lab-1')]
        pages = order_pages(orders, 'asc'), order_pages(orders, 'desc')
        with self.assertRaises(TypeError):  # no default: the caller must state the local attempts
            C.order_census(*pages, max_pages=10, window_start=A, window_end=B, lifetime=WEEK)
        for cids in (None, [], ()):
            census = census_of(orders, local_cids=cids)  # the jointly-missing detector would be vacuous
            self.assertEqual((census['status'], census['jointly_missing_check']), ('unknown', 'not_supplied'))
            self.assertIn('local_attempts_not_supplied', census['reasons'])
        declared = census_of(orders, local_cids=[], empty_reason='no attempts: attempt log complete and empty')
        self.assertEqual((declared['status'], declared['jointly_missing_check']), ('complete', 'declared_empty'))
        checked = census_of(orders, local_cids=['lab-1'])
        self.assertEqual((checked['status'], checked['jointly_missing_check']), ('complete', 'checked'))
        for cids, reason in ((['lab-1'], 'x'), (None, 'x'), ([], ' '), ([], 3)):
            with self.assertRaises(C.CensusError) as cm:
                census_of(orders, local_cids=cids, empty_reason=reason)
            self.assertEqual(cm.exception.code, 'local_cids_reason_invalid')
        with self.assertRaises(C.CensusError) as cm:
            census_of(orders, local_cids='lab-1')  # a bare string is not a set of cids
        self.assertEqual(cm.exception.code, 'local_cids_invalid')

    def test_m9_earliest_reachable_order_and_activity_are_observed_facts(self):
        orders = [order('o-a', '2026-01-05T00:00:00Z'), order('o-b', '2026-10-01T01:00:00Z')]
        census = census_of(orders)
        self.assertEqual(census['earliest_reachable'], {
            'ascending_first_id': 'o-a', 'ascending_first_time': '2026-01-05T00:00:00Z',
            'descending_last_id': 'o-a', 'descending_last_time': '2026-01-05T00:00:00Z', 'agree': True,
            'observed_at': '2026-10-03T00:00:00Z', 'retention': 'unknown'})
        enum = enumerate_rows([fill('F-1', '2026-10-01T01:00:00Z', 'o-b', '1', '1', '0')])
        seen = enum['earliest_reachable']
        self.assertEqual((seen['ascending_first_id'], seen['ascending_first_time'], seen['query_after'],
                          seen['retention']), ('F-1', '2026-10-01T01:00:00Z', BEFORE_A, 'unknown'))
        self.assertIsNone(census_of([], local_cids=[], empty_reason='empty account')['earliest_reachable'])


if __name__ == '__main__':
    unittest.main()
