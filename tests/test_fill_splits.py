"""The orders' split records (``fill_splits.jsonl``, ``lab.accounting.fill_nav.record_split``; #321, #372, contract in #367).

Every order ``lab.trading.live`` sends leaves one append-only record: its original split, the exact inputs ``fill_nav.split``
used (in the order it read them), and the positions snapshot the planner consumed. The split then replays bit for bit
from the record alone, and #367's exact identities (sum q_i = Q, desired = sum T_i, r_i = 0 before the 1e-9 filter,
r_b = side * size, machine replay) can be decided from it. The capture is observational: it never changes, blocks or
re-logs an order. Offline: fake brokers, pinned clocks, no network (tests/netguard.py)."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import inspect
import json
import logging
import random
import struct
import tempfile
import unittest
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from lab.trading import live_fills
from lab.accounting import fill_nav
from tests.trading.test_live import FakeAlpaca, experiment, synthetic_panel

T0 = datetime(2026, 9, 27, 0, 10, tzinfo=timezone.utc)
AT = '2026-09-24T14:30:00+00:00'


def develop_split(journal, symbol, kind, side, size, price=None):
    """``fill_nav.split`` exactly as on develop 9bd74b5, before this change: the reference the new code must match."""
    fb = fill_nav._book(journal)
    want = {name: t.get(symbol, 0.0) for name, t in fill_nav.targets(journal, kind).items()}
    req = {}
    for name in set(want) | set(fb['sleeves']):
        book = fb['sleeves'].get(name) or {}
        if book and book.get('kind', kind) != kind:
            continue
        have = float((book.get('qty') or {}).get(symbol, 0.0))
        if kind == 'crypto':
            have *= price or 0.0
        d = float(want.get(name, 0.0)) - have
        if abs(d) > 1e-9:
            req[name] = d
    total = sum(req.values())
    sign = 1 if side == 'buy' else -1
    if not size or abs(total) < 1e-9 or total * sign <= 0:
        return {}
    share = min(1.0, abs(total) / float(size))
    return {name: share * d / total for name, d in req.items()}


def bits(split: dict) -> list:
    """A split as (sleeve, binary64 bits) in its own key order: equal means equal bit for bit, order included."""
    return [(k, struct.pack('<d', v).hex()) for k, v in split.items()]


def fbits(x: float) -> str:
    return struct.pack('<d', x).hex()


def replay(inputs: dict) -> tuple[dict, float, float | None]:
    """The split recomputed from a record's ``inputs`` alone, independently of ``lab.accounting.fill_nav``: the rows in the recorded
    order, the same statements. Checks each recorded intermediate on the way."""
    kind, price, req = inputs['kind'], inputs['price'], {}
    for row in inputs['sleeves']:
        # Eligibility is decidable from the row's own provenance: split skips only a book whose kind key names another
        # kind (``book.get('kind', kind)``), so a book without the key is eligible by the default.
        assert row['eligible'] == (not row['has_book'] or not row['kind_present'] or row['book_kind'] == kind), row
        if not row['eligible']:
            assert row['request'] is None and row['have_qty'] is None, row
            continue
        have = float(row['have_qty'])
        if kind == 'crypto':
            have *= price or 0.0
        assert fbits(have) == fbits(row['have_used']), row
        d = float(row['want']) - have
        if abs(d) > 1e-9:
            req[row['name']] = d
            assert fbits(d) == fbits(row['request']), row
        else:
            assert row['request'] is None, row
    total = sum(req.values())
    sign = 1 if inputs['side'] == 'buy' else -1
    size = inputs['size']
    if not size or abs(total) < 1e-9 or total * sign <= 0:
        return {}, total, None
    share = min(1.0, abs(total) / float(size))
    return {name: share * d / total for name, d in req.items()}, total, share


PROVENANCE = ('has_book', 'kind_present', 'book_kind', 'in_targets', 'seeded', 'inception')


def provenance(journal: dict, kind: str, name: str) -> dict:
    """What a row must say about where sleeve ``name``'s book quantity came from, read from the journal ``split`` got."""
    book = journal['fill_book']['sleeves'].get(name) or {}
    return {'has_book': bool(book), 'kind_present': 'kind' in book, 'book_kind': book.get('kind'),
            'in_targets': name in fill_nav.targets(journal, kind), 'seeded': bool(book.get('seeded')),
            'inception': book.get('inception')}


def canonical_sha256(rows) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class Clock:
    """``live._capture_now`` pinned: 00:10:00, 00:10:01, ... one second per read."""

    def __init__(self):
        self.n = 0

    def __call__(self):
        at = f'2026-09-27T00:10:{self.n:02d}+00:00'
        self.n += 1
        return at


def flushed(journal: dict) -> list[dict]:
    """The journal's queued split records written by ``flush_splits`` and read back from the file."""
    with tempfile.TemporaryDirectory() as tmp:
        fill_nav.flush_splits(journal, Path(tmp))
        return [json.loads(line) for line in (Path(tmp) / fill_nav.SPLITS).read_text().splitlines()]


class SplitIsUnchanged(unittest.TestCase):
    """``split`` returns what develop's did, bit for bit and in the same key order, and ``split_with_inputs`` returns
    the same fractions with the inputs that reproduce them."""

    def cases(self):
        rng = random.Random(372)
        tag = random.Random(367)  # the books' provenance keys, on their own stream so the grid itself is unchanged
        for _ in range(400):
            kind = rng.choice(['shares', 'crypto'])
            key = 'shares' if kind == 'shares' else 'notional'
            sleeves, books = {}, {}
            for name in rng.sample(['a', 'b', 'c', 'd', 'e'], rng.randint(0, 5)):
                target = rng.choice([0, 0.0, rng.randint(-50, 50), rng.uniform(-500, 500), 1e-10, 16.0])
                sleeves[name] = {key: {'X': target}} if rng.random() < 0.85 else {key: {}}
            for name in rng.sample(['a', 'b', 'c', 'f'], rng.randint(0, 4)):
                book = {'qty': {'X': rng.choice([0.0, rng.uniform(-5, 5), 49.0, 5.0, 1e-12])}}
                other = 'crypto' if kind == 'shares' else 'shares'
                book_kind = rng.choice([kind, kind, other, None])
                if book_kind is not None:
                    book['kind'] = book_kind
                if tag.random() < 0.3:
                    book['seeded'] = True
                if tag.random() < 0.5:
                    book['inception'] = f'2026-09-{tag.randint(10, 26)}T00:10:00+00:00'
                books[name] = book
            journal = {'sleeves': sleeves, 'fill_book': {'sleeves': books, 'pending': {}, 'outbox': []}}
            side = rng.choice(['buy', 'sell'])
            size = rng.choice([0, 0.0, rng.uniform(0.1, 200), 16.0, 100.0])
            price = rng.choice([None, 0.0, rng.uniform(0.01, 100), 16 / 49])
            yield journal, kind, side, size, price

    def test_split_equals_develop_and_split_with_inputs_bit_for_bit(self):
        made = 0
        for journal, kind, side, size, price in self.cases():
            ref = develop_split(copy.deepcopy(journal), 'X', kind, side, size, price)
            new = fill_nav.split(copy.deepcopy(journal), 'X', kind, side, size, price)
            frac, inputs = fill_nav.split_with_inputs(copy.deepcopy(journal), 'X', kind, side, size, price)
            self.assertEqual(bits(new), bits(ref))
            self.assertEqual(bits(frac), bits(ref))
            for row in inputs['sleeves']:
                self.assertEqual({k: row[k] for k in PROVENANCE}, provenance(journal, kind, row['name']))
            again, total, share = replay(json.loads(json.dumps(inputs)))  # through JSON, as the file stores it
            self.assertEqual(bits(again), bits(ref))
            self.assertEqual(fbits(total), fbits(inputs['total']))
            self.assertEqual(share, inputs['share'])
            made += bool(ref)
        self.assertGreater(made, 20)  # the grid exercises real splits, not only empty ones

    def test_inputs_keep_the_loop_order_crypto_conversion_filter_and_skipped_books(self):
        journal = {'sleeves': {'a': {'notional': {'X': 100.0}}, 'b': {'notional': {'X': 30.0 + 1e-10}},
                               'c': {'notional': {'X': 7.0}}},
                   'fill_book': {'sleeves': {'a': {'kind': 'crypto', 'qty': {'X': 2.5}},
                                             'b': {'kind': 'crypto', 'qty': {'X': 1.5}},  # 1.5 * 20 = 30: filtered
                                             'c': {'kind': 'shares', 'qty': {'X': 3.0}}},  # another kind: skipped
                                 'pending': {}, 'outbox': []}}
        want = {name: t.get('X', 0.0) for name, t in fill_nav.targets(journal, 'crypto').items()}
        loop = list(set(want) | set(journal['fill_book']['sleeves']))  # the same expression, so the same order
        frac, inputs = fill_nav.split_with_inputs(copy.deepcopy(journal), 'X', 'crypto', 'buy', 60.0, 20.0)
        self.assertEqual(inputs['order'], loop)
        self.assertEqual([r['name'] for r in inputs['sleeves']], loop)
        rows = {r['name']: r for r in inputs['sleeves']}
        self.assertEqual(rows['a'], {'name': 'a', 'has_book': True, 'kind_present': True, 'book_kind': 'crypto',
                                     'in_targets': True, 'seeded': False, 'inception': None, 'eligible': True,
                                     'want': 100.0, 'have_qty': 2.5, 'have_used': 50.0, 'request': 50.0})
        self.assertEqual((rows['b']['have_used'], rows['b']['request'], rows['b']['eligible']), (30.0, None, True))
        self.assertEqual((rows['c']['eligible'], rows['c']['book_kind'], rows['c']['have_qty'], rows['c']['request']),
                         (False, 'shares', None, None))
        self.assertEqual((inputs['total'], inputs['share'], inputs['size'], inputs['price']), (50.0, 50.0 / 60.0, 60.0, 20.0))
        self.assertEqual(list(frac), ['a'])
        self.assertAlmostEqual(frac['a'], 50.0 / 60.0, places=15)
        self.assertEqual(bits(frac), bits(develop_split(copy.deepcopy(journal), 'X', 'crypto', 'buy', 60.0, 20.0)))
        self.assertEqual(bits(replay(json.loads(json.dumps(inputs)))[0]), bits(frac))

    def test_rows_say_where_each_book_quantity_came_from(self):
        # #367 contract: a seeded quantity is not broker-origin evidence (holdings_origin_unknown), a book without a kind
        # key is eligible by split's default, and a retired book is a signed contributor with target 0. Each row names
        # its case. The split itself is develop's, bit for bit.
        seeded_at = '2026-09-27T00:10:00+00:00'
        journal = {'sleeves': {'live': {'notional': {'X': 40.0}}, 'new': {'notional': {'X': 30.0}},
                               'zero': {'notional': {}}},  # a live sleeve with no target for X
                   'fill_book': {'sleeves': {
                       'live': {'kind': 'crypto', 'qty': {'X': 1.0}, 'inception': '2026-09-20T00:10:00+00:00'},
                       'zero': {'kind': 'crypto', 'qty': {'X': 0.25}, 'inception': '2026-09-18T00:10:00+00:00'},
                       'retired': {'kind': 'crypto', 'qty': {'X': 2.0}, 'inception': '2026-09-01T00:10:00+00:00'},
                       'legacy': {'qty': {'X': 0.5}},  # no kind key
                       'other': {'kind': 'shares', 'qty': {'X': 3.0}}},
                       'pending': {}, 'outbox': []}}
        # 'new' has a target and no book: seed gives it one from the account (10 coins at $10), as live._fill_sync does
        # after the planner's positions read. Its 3 coins cap at its target, so they are the account's, not fills.
        self.assertEqual(fill_nav.seed(journal, 'crypto', {'X': 10.0}, {'X': 10.0}, seeded_at), ['new'])
        self.assertEqual(journal['fill_book']['sleeves']['new']['qty'], {'X': 3.0})
        journal['sleeves']['new']['notional']['X'] = 60.0  # the session then sets its new target
        journal['sleeves']['fresh'] = {'notional': {'X': 5.0}}  # a target and no book
        journal['fill_book']['sleeves']['empty'] = {}  # split's own test reads an empty entry as no book
        frac, inputs = fill_nav.split_with_inputs(copy.deepcopy(journal), 'X', 'crypto', 'buy', 50.0, 10.0)
        rows = {r['name']: r for r in inputs['sleeves']}
        self.assertEqual(set(rows), {'live', 'new', 'zero', 'retired', 'legacy', 'other', 'fresh', 'empty'})
        got = {name: tuple(r[k] for k in PROVENANCE + ('eligible', 'want', 'have_qty', 'request')) for name, r in rows.items()}
        self.assertEqual(got, {
            # name:     has_book kind_present book_kind in_targets seeded inception                eligible want have request
            'live':    (True,  True,  'crypto', True,  False, '2026-09-20T00:10:00+00:00', True,  40.0, 1.0,  30.0),
            'new':     (True,  True,  'crypto', True,  True,  seeded_at,                   True,  60.0, 3.0,  30.0),
            'zero':    (True,  True,  'crypto', True,  False, '2026-09-18T00:10:00+00:00', True,  0.0,  0.25, -2.5),
            'retired': (True,  True,  'crypto', False, False, '2026-09-01T00:10:00+00:00', True,  0.0,  2.0,  -20.0),
            'legacy':  (True,  False, None,     False, False, None,                        True,  0.0,  0.5,  -5.0),
            'other':   (True,  True,  'shares', False, False, None,                        False, 0.0,  None, None),
            'fresh':   (False, False, None,     True,  False, None,                        True,  5.0,  0.0,  5.0),
            'empty':   (False, False, None,     False, False, None,                        True,  0.0,  0.0,  None),
        })
        for name, r in rows.items():
            self.assertEqual({k: r[k] for k in PROVENANCE}, provenance(journal, 'crypto', name))
        self.assertEqual((inputs['total'], inputs['share']), (37.5, 0.75))
        self.assertEqual(bits(frac), bits(develop_split(copy.deepcopy(journal), 'X', 'crypto', 'buy', 50.0, 10.0)))
        self.assertEqual(bits(replay(json.loads(json.dumps(inputs)))[0]), bits(frac))
        self.assertLess(frac['retired'], 0)  # the retired book's signed part, visible as not in targets
        self.assertEqual(set(frac), {'live', 'new', 'zero', 'retired', 'legacy', 'fresh'})

    def test_record_order_is_unchanged(self):
        self.assertEqual(list(inspect.signature(fill_nav.record_order).parameters),
                         ['journal', 'order', 'kind', 'at', 'frac', 'result', 'error', 'price'])


class CryptoBroker:
    """The strategy account for one crypto session: the account, one positions read (counted), the order list and fee
    activities ``sync`` reads, the latest trades, and orders accepted with an id. ``on_orders_read`` runs when ``sync``
    reads the order list: a fill that lands after the planner's positions read."""

    def __init__(self, positions, orders=None, on_orders_read=None):
        self.positions, self.listed, self.on_orders_read = positions, orders or [], on_orders_read
        self.sent, self.positions_reads = [], 0

    def get(self, path):
        if path == '/v2/account':
            return {'equity': '10000'}
        if path == '/v2/positions':
            self.positions_reads += 1
            return json.loads(json.dumps(self.positions))  # a fresh parse, as the HTTP client returns it
        if path.startswith('/v2/orders?'):
            if self.on_orders_read:
                self.on_orders_read(self)
            return self.listed
        if path.startswith('/v2/account/activities'):
            return []
        raise AssertionError(path)

    def _call(self, url, method='GET', body=None):
        assert 'latest/trades' in url, url
        return {'trades': {'BTC/USD': {'p': 10.0}}}

    def order(self, body):
        self.sent.append(dict(body))
        return {'id': f'oid-{len(self.sent)}', 'status': 'accepted'}


def basket_journal(book_qty: float, pending: dict | None = None) -> dict:
    """The basket sleeve already trading BTC/USD, with a valued fill book holding ``book_qty`` coins."""
    return {'runs': [], 'sleeves': {'basket': {'kind': 'crypto', 'notional': {'BTC/USD': 50.0}, 'capital': 1000.0,
                                               'nav': 1.0, 'peak': 1.0, 'marks': {'BTC/USD': 10.0}}},
            'fill_book': {'sleeves': {'basket': {'kind': 'crypto', 'qty': {'BTC/USD': book_qty}, 'marks': {'BTC/USD': 10.0},
                                                 'trades': [], 'capital': 1000.0, 'nav': 1.0, 'peak': 1.0,
                                                 'inception': '2026-09-20T00:10:00+00:00', 'valued': True}},
                          'pending': pending or {}, 'outbox': []}}


def run_crypto(api, journal, weight: float) -> dict:
    """The real ``_plan_crypto`` for one basket sleeve (10% of $10k) whose strategy wants ``weight`` of it in BTC/USD."""
    exp = SimpleNamespace(name='basket', universe=['BTC/USD'], allocation=0.1, tier='promoted', strategy='crypto_trend', fixed={})
    panel = {'close': pd.DataFrame({'BTC/USD': [10.0]}, index=pd.to_datetime(['2026-09-26']))}
    with patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'is_crypto', return_value=True), \
            patch.object(live, '_killed', return_value=False), patch.object(live, 'sleeve_targets', return_value={'BTC/USD': weight}), \
            patch.object(live, 'explain', return_value={}), patch.object(live.exits, 'rule_for', return_value=None), \
            patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live.data, 'panel', return_value=panel), \
            patch.object(live, '_capture_now', Clock()), patch.dict('os.environ', {'DESK_COMMIT_SHA': 'abc1234'}):
        return live._plan_crypto(api, journal, T0, '2026-09-27-crypto', True)


class CryptoSessionRecords(unittest.TestCase):
    """Records from the real crypto session, and #367's identities decided from the record alone."""

    ROW = {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': '10', 'market_value': '100'}

    def one(self, journal):
        records = journal['fill_book']['split_outbox']
        self.assertEqual(len(records), 1)
        return records[0]

    def test_codex_counterexample_is_a_true_partial_the_record_shows_book_5_against_consumed_10(self):
        # Basket target 0, book 5 coins, account 10 coins worth $100, sell $100: split {basket: 0.5}. The replay is
        # faithful, but half the order is truly unassigned; the record shows why (book 5 against the consumed Q 10).
        api = CryptoBroker([dict(self.ROW)])
        journal = basket_journal(5.0)
        report = run_crypto(api, journal, 0.0)
        self.assertEqual([(o['side'], o['qty']) for o in api.sent], [('sell', '10')])
        rec = self.one(journal)
        cid = report['orders'][0]['client_order_id']
        self.assertEqual(rec['split'], {'basket': 0.5})
        self.assertEqual(journal['fill_book']['pending'][cid]['split'], {'basket': 0.5})  # what pending stores
        self.assertEqual(rec['inputs']['sleeves'], [{'name': 'basket', 'has_book': True, 'kind_present': True,
                                                     'book_kind': 'crypto', 'in_targets': True, 'seeded': False,
                                                     'inception': '2026-09-20T00:10:00+00:00', 'eligible': True,
                                                     'want': 0.0, 'have_qty': 5.0, 'have_used': 50.0, 'request': -50.0}])
        self.assertEqual((rec['inputs']['total'], rec['inputs']['share'], rec['inputs']['size'], rec['inputs']['price']),
                         (-50.0, 0.5, 100.0, 10.0))
        self.assertEqual(rec['planner']['position'], self.ROW)
        self.assertEqual(rec['planner']['consumed'], {'Q': 10.0, 'M': 100.0, 'coin_px': 10.0, 'px': 10.0, 'size': 100.0,
                                                      'desired': 0.0, 'delta': -100.0, 'price_source': 'account'})
        self.assertEqual((rec['schema'], rec['cid'], rec['order_id'], rec['submitted_at'], rec['source_commit'], rec['path']),
                         (1, cid, 'oid-1', T0.isoformat(), 'abc1234', 'crypto_session'))
        self.assertEqual(rec['sent'], {'type': 'market', 'time_in_force': 'gtc', 'qty': '10'})
        [back] = flushed(journal)
        split, _, _ = replay(back['inputs'])
        self.assertEqual(bits(split), bits(back['split']))  # exact machine replay from the file
        q_sum = sum(Fraction(r['have_qty']) for r in back['inputs']['sleeves'] if r['eligible'])
        self.assertEqual((q_sum, Fraction(back['planner']['position']['qty'])), (5, 10))  # sum q_i != Q: a real residual

    def test_16_over_49_residue_is_decidable_as_arithmetic_only(self):
        # Account 49 coins worth $16, book 49, target 0, sell $16. p = fl(16/49) and 49 * p rounds to 16 - 2**-49, so the
        # stored fraction is 1 - 2**-53. Every #367 identity holds exactly on the record's rationals: arithmetic residue.
        row = {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': '49', 'market_value': '16'}
        api = CryptoBroker([row])
        journal = basket_journal(49.0)
        run_crypto(api, journal, 0.0)
        self.assertEqual([(o['side'], o['qty']) for o in api.sent], [('sell', '49')])
        [rec] = flushed(journal)
        f = rec['split']['basket']
        self.assertEqual(set(rec['split']), {'basket'})
        self.assertTrue(0 < f < 1)
        self.assertEqual(fbits(f), fbits(1 - 2 ** -53))
        split, total, share = replay(rec['inputs'])
        self.assertEqual(bits(split), bits(rec['split']))
        self.assertEqual(fbits(rec['inputs']['sleeves'][0]['have_used']), fbits(16 - 2 ** -49))
        # #367 "Numerical identity clarification", from the record alone (exact rationals of the archived values):
        q_raw, m_raw = rec['planner']['position']['qty'], rec['planner']['position']['market_value']
        Q, M = Fraction(q_raw), Fraction(m_raw)
        consumed = rec['planner']['consumed']
        self.assertEqual((Fraction(consumed['Q']), Fraction(consumed['M'])), (Q, M))
        self.assertEqual(consumed['price_source'], 'account')
        self.assertEqual(fbits(rec['inputs']['price']), fbits(float(m_raw) / float(q_raw)))  # the price path is fl(M/Q)
        rows = [r for r in rec['inputs']['sleeves'] if r['eligible']]
        self.assertEqual(sum(Fraction(r['have_qty']) for r in rows), Q)  # sum q_i = Q
        self.assertEqual(Fraction(consumed['desired']), sum(Fraction(float(r['want'])) for r in rows))  # desired = sum T_i
        self.assertEqual(Fraction(consumed['delta']), Fraction(consumed['desired']) - M)
        basket = rows[0]
        r_b = Fraction(float(basket['want'])) - Fraction(basket['have_qty']) * M / Q
        self.assertEqual(r_b, -1 * Fraction(consumed['size']))  # r_b = side_sign * size, exactly
        self.assertLessEqual(Fraction(consumed['size']), M)
        self.assertEqual(Fraction(consumed['size']), abs(Fraction(consumed['delta'])))

    def test_record_names_seeded_kindless_and_retired_books(self):
        # The session's own _fill_sync seeds the basket (target $100, no book) from the positions the planner read:
        # 10 coins less the 3 the other books claim, so 7. Then sum q_i = Q (7 + 2 + 1 = 10) holds by construction. The
        # record says so: basket is seeded, with its inception. The retired book is not in targets, and the legacy
        # book has no kind key and is eligible by split's default. Both are signed contributors with target 0.
        api = CryptoBroker([dict(self.ROW)])
        journal = {'runs': [], 'sleeves': {'basket': {'kind': 'crypto', 'notional': {'BTC/USD': 100.0}, 'capital': 1000.0,
                                                      'nav': 1.0, 'peak': 1.0, 'marks': {'BTC/USD': 10.0}}},
                   'fill_book': {'sleeves': {
                       'old': {'kind': 'crypto', 'qty': {'BTC/USD': 2.0}, 'marks': {'BTC/USD': 10.0}, 'trades': [],
                               'capital': 500.0, 'nav': 1.0, 'peak': 1.0, 'inception': '2026-09-01T00:10:00+00:00',
                               'valued': True},
                       'legacy': {'qty': {'BTC/USD': 1.0}}},
                       'pending': {}, 'outbox': []}}
        report = run_crypto(api, journal, 0.0)
        self.assertEqual([(o['side'], o['qty']) for o in api.sent], [('sell', '10')])
        self.assertTrue(journal['fill_book']['sleeves']['basket']['seeded'])
        [rec] = flushed(journal)
        self.assertEqual(rec['cid'], report['orders'][0]['client_order_id'])
        rows = {r['name']: r for r in rec['inputs']['sleeves']}
        self.assertEqual([r['name'] for r in rec['inputs']['sleeves']], rec['inputs']['order'])
        self.assertEqual(rows, {
            'basket': {'name': 'basket', 'has_book': True, 'kind_present': True, 'book_kind': 'crypto', 'in_targets': True,
                       'seeded': True, 'inception': T0.isoformat(), 'eligible': True, 'want': 0.0, 'have_qty': 7.0,
                       'have_used': 70.0, 'request': -70.0},
            'old': {'name': 'old', 'has_book': True, 'kind_present': True, 'book_kind': 'crypto', 'in_targets': False,
                    'seeded': False, 'inception': '2026-09-01T00:10:00+00:00', 'eligible': True, 'want': 0.0,
                    'have_qty': 2.0, 'have_used': 20.0, 'request': -20.0},
            'legacy': {'name': 'legacy', 'has_book': True, 'kind_present': False, 'book_kind': None, 'in_targets': False,
                       'seeded': False, 'inception': None, 'eligible': True, 'want': 0.0, 'have_qty': 1.0,
                       'have_used': 10.0, 'request': -10.0}})
        self.assertEqual(rec['split'], {'basket': 0.7, 'old': 0.2, 'legacy': 0.1})
        self.assertEqual(bits(replay(rec['inputs'])[0]), bits(rec['split']))
        # From the record alone: sum q_i = Q holds, but 7 of the 10 coins are the seeded basket's, assigned from this
        # same account read; only 3 are in unseeded books.
        eligible = [r for r in rec['inputs']['sleeves'] if r['eligible']]
        self.assertEqual(sum(Fraction(r['have_qty']) for r in eligible), Fraction(rec['planner']['position']['qty']))
        self.assertEqual(sum(Fraction(r['have_qty']) for r in eligible if not r['seeded']), 3)
        self.assertEqual({r['name'] for r in eligible if not r['in_targets'] and r['request']}, {'old', 'legacy'})

    def test_record_keeps_the_snapshot_the_planner_consumed_not_the_inventory_at_submission(self):
        # CENSUS53 #4 / fixture 15: the planner reads Q = 10; an earlier pending buy fills 2 before this order is sent
        # (sync sees it after the read), so the broker holds 12 at submission. The record keeps the consumed 10, its
        # response hash and read time; the split's book input shows the post-sync 12, so the gap is explicit.
        read = [dict(self.ROW)]

        def fill_two(broker):
            broker.positions = [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': '12', 'market_value': '120'}]
        pending = {'lab-old': {'symbol': 'BTC/USD', 'side': 'buy', 'kind': 'crypto', 'submitted_at': '2026-09-26T00:10:00+00:00',
                               'split': {'basket': 1.0}, 'order_id': 'old-id', 'ref_price': 10.0, 'submit_error': None}}
        api = CryptoBroker(copy.deepcopy(read), orders=[{'client_order_id': 'lab-old', 'id': 'old-id', 'status': 'filled',
                                                         'filled_qty': '2', 'filled_avg_price': '10'}], on_orders_read=fill_two)
        journal = basket_journal(10.0, pending)
        run_crypto(api, journal, 0.05)  # target $50 against the consumed $100: sell $50
        self.assertEqual(api.positions_reads, 1)  # no extra read: the planner's own
        self.assertEqual(api.positions[0]['qty'], '12')  # the inventory at submission
        self.assertEqual([(o['side'], o['qty']) for o in api.sent], [('sell', '5')])
        rec = self.one(journal)
        snap = rec['planner']['snapshot']
        self.assertEqual(rec['planner']['position'], self.ROW)
        self.assertEqual((rec['planner']['consumed']['Q'], rec['planner']['consumed']['M']), (10.0, 100.0))
        self.assertEqual(snap['sha256'], canonical_sha256(read))
        self.assertIsNone(snap['sha256_error'])
        self.assertEqual((snap['endpoint'], snap['count']), ('/v2/positions', 1))
        self.assertEqual((snap['read_started_at'], snap['read_at'], rec['sent_at'], rec['returned_at']),
                         ('2026-09-27T00:10:00+00:00', '2026-09-27T00:10:01+00:00', '2026-09-27T00:10:02+00:00',
                          '2026-09-27T00:10:03+00:00'))
        # the book after the intervening fill: its 2 BTC buy, no fee reported, is booked net of the 25 bp schedule's coins (#1919)
        self.assertAlmostEqual(rec['inputs']['sleeves'][0]['have_qty'], 10.0 + 2.0 * (1 - 25e-4), places=12)
        self.assertEqual(rec['split'], {'basket': 1.0})
        self.assertEqual(bits(replay(rec['inputs'])[0]), bits(rec['split']))


class EveryOrderPath(unittest.TestCase):
    """The equity session, the reconciler and an intraday stop each leave one record per order sent."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [patch.object(live, 'STATE_DIR', self.dir), patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(live, '_capture_now', Clock())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def records(self):
        return [json.loads(line) for line in (self.dir / fill_nav.SPLITS).read_text().splitlines()]

    def test_equity_session_writes_one_record_per_order_through_save(self):
        api = FakeAlpaca()
        exps = [experiment('ibs', 'ibs_reversion', ['SPY', 'QQQ'], {'entry': 0.2, 'exit': 0.8})]
        at = datetime(2026, 9, 24, 19, 40, tzinfo=timezone.utc)  # the close session, 15:40 New York
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=at)
        self.assertEqual(report['session'], 'close')
        self.assertTrue(api.orders)
        recs = self.records()
        self.assertEqual([r['cid'] for r in recs], [o['client_order_id'] for o in api.orders])
        state = json.loads((self.dir / 'state.json').read_text())
        self.assertEqual(state['fill_book']['split_outbox'], [])  # written, so no longer queued
        for rec, body in zip(recs, api.orders):
            self.assertEqual((rec['path'], rec['inputs']['method'], rec['kind']), ('equity_session', 'fill_nav.split', 'shares'))
            self.assertEqual(rec['sent'], {k: body[k] for k in ('type', 'time_in_force', 'qty')})
            self.assertEqual(bits(replay(rec['inputs'])[0]), bits(rec['split']))
            if rec['split']:
                self.assertEqual(state['fill_book']['pending'][rec['cid']]['split'], rec['split'])
            self.assertEqual(rec['planner']['snapshot']['sha256'], canonical_sha256([]))
            self.assertEqual((rec['planner']['position'], rec['planner']['position_matches']), (None, 0))
            self.assertEqual(rec['planner']['consumed']['size'], abs(rec['planner']['consumed']['delta']))
            self.assertEqual(rec['record_order_ok'], True)

    def test_reconcile_order_record(self):
        api = FakeAlpaca(positions={'SPY': 5})
        journal = {'runs': [], 'sleeves': {'a': {'shares': {'SPY': 10}}}}
        now = datetime(2026, 9, 24, 14, 30, tzinfo=timezone.utc)
        with patch.object(live, 'refresh_ai_sleeve', return_value={}):
            report = live.reconcile(api, journal, now, '2026-09-24', True)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['orders']], [('SPY', 'buy', '5')])
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual((rec['path'], rec['cid'], rec['split']), ('reconcile', report['orders'][0]['client_order_id'], {'a': 1.0}))
        self.assertEqual(rec['planner']['position'], {'symbol': 'SPY', 'qty': '5', 'market_value': '500', 'asset_class': 'us_equity'})
        self.assertEqual(rec['planner']['position_matches'], 1)
        self.assertEqual(rec['planner']['consumed'], {'Q': 5.0, 'desired': 10, 'want': 10, 'delta': 5.0, 'size': 5.0})
        self.assertEqual(bits(replay(rec['inputs'])[0]), bits(rec['split']))

    def test_intraday_stop_record(self):
        api = FakeAlpaca(positions={'BTCUSD': 0.5})
        api.trades = {'BTC/USD': 80.0}
        journal = {'sleeves': {'btc': {'kind': 'crypto', 'notional': {'BTC/USD': 50.0}, 'marks': {'BTC/USD': 100.0}}}, 'runs': [],
                   'exits': {'btc': {'BTC/USD': {'entry_price': 100.0, 'entry_date': '2026-09-20', 'entry_atr': 5.0,
                                                 'running_high': 100.0, 'atr': 5.0, 'blocked': False}}}}
        with patch.object(live.exits, 'rule_for', return_value=SimpleNamespace(trigger='intraday')), \
                patch.object(live.exits, 'evaluate', return_value=SimpleNamespace(exit=True, stop=90.0)):
            fired = live.check_intraday_stops(api, journal, datetime(2026, 9, 24, 15, 0, tzinfo=timezone.utc), True)
        self.assertEqual(len(fired), 1)
        [rec] = self.records()  # the stop saves at once
        self.assertEqual((rec['path'], rec['split'], rec['inputs']['method'], rec['ref_price']),
                         ('intraday_stop', {'btc': 1.0}, 'fixed', 80.0))
        self.assertEqual(rec['planner']['position'],
                         {'symbol': 'BTCUSD', 'qty': '0.5', 'market_value': '50.0', 'asset_class': 'crypto'})
        self.assertEqual(rec['planner']['consumed'], {'Q': 0.5, 'sleeve_notional': 50.0, 'sleeve_mark': 100.0, 'qty': 0.5,
                                                      'last_trade': 80.0, 'price_source': 'latest_trade'})


class DecisionPriceAndExitEvidence(unittest.TestCase):
    """#529 items 2 and 4: the record beside an equity order carries the price the planner decided at, and every
    session order's record keeps the exit evidence the journal held when it went out. Observational: the orders are
    what they were, and ``record_order``'s pending split still carries no price for shares."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [patch.object(live, 'STATE_DIR', self.dir), patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(live, '_capture_now', Clock())]
        for p in self.patches:
            p.start()
        self.now = datetime(2026, 9, 24, 14, 30, tzinfo=timezone.utc)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_equity_session_records_carry_the_mark_the_targets_were_sized_at(self):
        api = FakeAlpaca()
        exps = [experiment('ibs', 'ibs_reversion', ['SPY', 'QQQ'], {'entry': 0.2, 'exit': 0.8})]
        at = datetime(2026, 9, 24, 19, 40, tzinfo=timezone.utc)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            live.run(execute=True, now=at)
        recs = [json.loads(line) for line in (self.dir / fill_nav.SPLITS).read_text().splitlines()]
        self.assertTrue(recs)
        state = json.loads((self.dir / 'state.json').read_text())
        sleeve = state['sleeves']['ibs']
        for rec in recs:
            self.assertEqual(rec['ref_price'], sleeve['marks'][rec['symbol']])
            self.assertEqual(rec['decision'], {'price': sleeve['marks'][rec['symbol']], 'source': 'journal_mark',
                                               'sleeve': 'ibs', 'at': sleeve['updated']})
            self.assertIsNone(rec['exit'])
            if rec['split']:
                self.assertIsNone(state['fill_book']['pending'][rec['cid']]['ref_price'])  # record_order: unchanged

    def test_reconcile_record_keeps_the_kill_record_and_has_no_price_once_the_sleeves_marks_are_gone(self):
        api = FakeAlpaca(positions={'SPY': 5})
        journal = {'runs': [], 'sleeves': {},  # the killed sleeve is popped from the journal; its fill book remains
                   'killed': {'a': {'at': '2026-09-24T13:00:00+00:00', 'nav': 0.8, 'peak': 1.0, 'drawdown': -0.2}},
                   'fill_book': {'sleeves': {'a': {'kind': 'shares', 'qty': {'SPY': 5}}}}}
        with patch.object(live, 'refresh_ai_sleeve', return_value={}):
            report = live.reconcile(api, journal, self.now, '2026-09-24', True)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['orders']], [('SPY', 'sell', '5')])
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual(rec['split'], {'a': 1.0})
        self.assertEqual(rec['exit'], {'kill': {'a': {'at': '2026-09-24T13:00:00+00:00'}}})
        self.assertEqual((rec['ref_price'], rec['decision']), (None, None))

    def test_reconcile_record_carries_the_mark_and_an_exiting_ai_idea(self):
        api = FakeAlpaca(positions={'SPY': 5, 'NVDA': 10})
        idea = {'key': 'nvda-1', 'symbol': 'NVDA', 'side': 'long', 'status': 'exiting', 'shares': 10, 'exit_reason': 'stop',
                'exit_signal_at': '2026-09-24T14:20:00+00:00', 'exit_trigger_price': 100.0, 'thesis': 'never copied'}
        journal = {'runs': [], 'sleeves': {'a': {'shares': {'SPY': 10}, 'marks': {'SPY': 123.5}, 'updated': '2026-09-24T13:40:00+00:00'},
                                           'ai-ideas': {'shares': {}}},
                   'ai_ideas': {'ideas': {'nvda-1': idea}, 'closed': []},
                   'fill_book': {'sleeves': {'ai-ideas': {'kind': 'shares', 'qty': {'NVDA': 10}}}}}
        with patch.object(live, 'refresh_ai_sleeve', return_value={}):
            report = live.reconcile(api, journal, self.now, '2026-09-24', True)
        self.assertEqual(sorted((o['symbol'], o['side'], o['qty']) for o in report['orders']),
                         [('NVDA', 'sell', '10'), ('SPY', 'buy', '5')])
        by = {rec['symbol']: rec for rec in journal['fill_book']['split_outbox']}
        self.assertEqual((by['SPY']['ref_price'], by['SPY']['exit']), (123.5, None))
        self.assertEqual(by['SPY']['decision'], {'price': 123.5, 'source': 'journal_mark', 'sleeve': 'a', 'at': '2026-09-24T13:40:00+00:00'})
        self.assertEqual(by['NVDA']['ref_price'], 100.0)
        self.assertEqual(by['NVDA']['decision'], {'price': 100.0, 'source': 'ai_idea exit_trigger_price', 'idea': 'nvda-1',
                                                  'at': '2026-09-24T14:20:00+00:00'})
        self.assertEqual(by['NVDA']['exit'], {'ai_ideas': [{'key': 'nvda-1', 'exit_reason': 'stop', 'side': 'long',
                                                            'exit_signal_at': '2026-09-24T14:20:00+00:00', 'exit_trigger_price': 100.0}],
                                              'intent': {'ai-ideas': 'signal'}})  # the sleeve's target is zero (#2233 T9)
        self.assertNotIn('never copied', json.dumps(by['NVDA']))

    def test_a_crypto_session_sale_of_a_stopped_coin_keeps_the_stop_record(self):
        api = CryptoBroker([dict(CryptoSessionRecords.ROW)])
        journal = basket_journal(10.0)
        journal['exits'] = {'basket': {'BTC/USD': {'entry_price': 10.0, 'entry_date': '2026-09-20', 'entry_atr': 0.5, 'running_high': 10.0,
                                                   'atr': 0.5, 'blocked': True, 'blocked_at': '2026-09-26T00:10:00+00:00',
                                                   'reason': 'close 9.5 at or below the stop'}}}
        run_crypto(api, journal, 0.0)
        self.assertEqual([(o['side'], o['qty']) for o in api.sent], [('sell', '10')])
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual(rec['exit'], {'stop': {'basket': {'blocked_at': '2026-09-26T00:10:00+00:00'}},
                                       'intent': {'basket': 'signal'}})  # the stop took the sleeve's target to zero
        self.assertEqual((rec['ref_price'], rec['decision']), (10.0, None))  # the planner's own price, as before

    def test_a_reduction_under_the_daily_loss_breaker_records_the_fence_and_a_rebalance(self):
        api = FakeAlpaca(positions={'SPY': 15})
        api.account = {'equity': '90000', 'last_equity': '100000'}  # -10%: the breaker trips, reductions go out
        journal = {'runs': [], 'sleeves': {'a': {'shares': {'SPY': 10}, 'marks': {'SPY': 123.5}}},
                   'fill_book': {'sleeves': {'a': {'kind': 'shares', 'qty': {'SPY': 15}}}}}
        with patch.object(live, 'refresh_ai_sleeve', return_value={}):
            report = live.reconcile(api, journal, self.now, '2026-09-24', True)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('SPY', 'sell', '5')])  # as before
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual(rec['exit'], {'fence': {'kind': 'daily_loss'}, 'intent': {'a': 'rebalance'}})
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['orders']], [('SPY', 'sell', '5')])

    def test_a_sale_to_a_zero_target_is_a_signal_and_an_add_records_no_intent(self):
        api = FakeAlpaca(positions={'SPY': 5, 'QQQ': 2})
        journal = {'runs': [], 'sleeves': {'a': {'shares': {'QQQ': 4}, 'marks': {'SPY': 123.5, 'QQQ': 50.0}}}}
        journal['fill_book'] = {'sleeves': {'a': {'kind': 'shares', 'qty': {'SPY': 5, 'QQQ': 2}}}}
        with patch.object(live, 'refresh_ai_sleeve', return_value={}):
            live.reconcile(api, journal, self.now, '2026-09-24', True)
        self.assertEqual(sorted((o['symbol'], o['side'], o['qty']) for o in api.orders), [('QQQ', 'buy', '2'), ('SPY', 'sell', '5')])
        by = {rec['symbol']: rec for rec in journal['fill_book']['split_outbox']}
        self.assertEqual(by['SPY']['exit'], {'intent': {'a': 'signal'}})
        self.assertIsNone(by['QQQ']['exit'])  # an add closes nothing: no close record

    def test_the_close_record_reads_junk_without_raising_and_needs_a_reduction(self):
        junk = {'sleeves': {'a': {'shares': 'junk'}, 'b': 'junk'}, 'killed': 'x', 'exits': 5}
        self.assertEqual(live._exit_capture(junk, 'SPY', {'a': 0.5, 'b': 0.5}, 'shares', 'sell', 5, {'fenced': 'x'}),
                         {'fence': {'kind': 'restore'}, 'intent': {'a': 'signal'}})
        self.assertIsNone(live._exit_capture(junk, 'SPY', {'a': 1.0}, 'shares', 'sell', -5, {'fenced': True}))  # adds to a short
        self.assertIsNone(live._exit_capture(junk, 'SPY', {'a': 1.0}, 'shares', 'buy', None, None))  # held unknown
        self.assertEqual(live._exit_capture({'sleeves': {'a': {'shares': {'SPY': -3}}}}, 'SPY', {'a': 1.0}, 'shares', 'buy', -5),
                         {'intent': {'a': 'rebalance'}})
        self.assertIsNone(live._exit_capture({'sleeves': []}, 'SPY', {'a': 1.0}, 'shares', 'sell', 5))

    def test_a_raising_evidence_read_leaves_the_order_and_the_record(self):
        api = FakeAlpaca(positions={'SPY': 5})
        journal = {'runs': [], 'sleeves': {'a': {'shares': {'SPY': 10}, 'marks': {'SPY': 123.5}}}}
        with patch.object(live, 'refresh_ai_sleeve', return_value={}), \
                patch.object(live, '_decision_capture', side_effect=RuntimeError('boom')), \
                patch.object(live, '_exit_capture', side_effect=RuntimeError('boom')):
            report = live.reconcile(api, journal, self.now, '2026-09-24', True)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['orders']], [('SPY', 'buy', '5')])
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('SPY', 'buy', '5')])
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual((rec['split'], rec['ref_price'], rec['decision'], rec['exit']), ({'a': 1.0}, None, None, None))

    def test_a_junk_journal_reads_as_no_evidence_without_raising(self):
        journal = {'sleeves': {'a': 'junk', 'b': {'marks': 'junk'}}, 'killed': 'x', 'exits': 5, 'ai_ideas': {'ideas': [1]}}
        self.assertIsNone(live._decision_capture(journal, 'SPY'))
        self.assertIsNone(live._exit_capture(journal, 'SPY', {'a': 1.0}))
        capture = {'path': 'reconcile'}
        live._annotate(capture, journal, 'shares', 'SPY', {'a': 1.0})
        self.assertEqual(capture, {'path': 'reconcile', 'decision': None, 'exit': None})
        live._annotate(None, journal, 'shares', 'SPY', {'a': 1.0})  # no capture: nothing to annotate


class ThreeCoinBroker(CryptoBroker):
    """BTC held above its target (a partial sell, priced from the account), ETH with a target but not held (a buy by
    notional, priced from the sleeve's mark by ``live._mark_of``), and SOL held by no sleeve (sold in full)."""

    POSITIONS = [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': '0.0123', 'market_value': '789.12'},
                 {'symbol': 'SOLUSD', 'asset_class': 'crypto', 'qty': '1.5', 'market_value': '210.3'}]

    def __init__(self):
        super().__init__(copy.deepcopy(self.POSITIONS))

    def _call(self, url, method='GET', body=None):
        assert 'latest/trades' in url, url
        return {'trades': {'BTC/USD': {'p': 64156.1}, 'ETH/USD': {'p': 2345.6}, 'SOL/USD': {'p': 140.2}}}


def three_coin_journal() -> dict:
    return {'runs': [], 'sleeves': {'basket': {'kind': 'crypto', 'notional': {'BTC/USD': 700.0}, 'capital': 1000.0,
                                               'nav': 1.0, 'peak': 1.0, 'marks': {'BTC/USD': 64000.0}}},
            'fill_book': {'sleeves': {'basket': {'kind': 'crypto', 'qty': {'BTC/USD': 0.0123}, 'marks': {'BTC/USD': 64000.0},
                                                 'trades': [], 'capital': 1000.0, 'nav': 1.0, 'peak': 1.0,
                                                 'inception': '2026-09-20T00:10:00+00:00', 'valued': True}},
                          'pending': {}, 'outbox': []}}


class CryptoOrderLoopGuard(unittest.TestCase):
    """#138 item 1: nothing the fill NAV added can raise in the crypto order loop. The price lookup (``coin_px`` or
    ``live._mark_of``), the size, the planner capture, the split and the split record run in guards
    (``live._crypto_fill_inputs`` and ``live._send``): if any of them raises, the session sends the same orders, in the
    same order, with the same bodies, and the failure is logged and kept in the order's split record."""

    # develop 5c6ab69 on this fixture (pinned by running it there): the orders as sent and as reported, the pending
    # splits, and each split record's split, price, inputs error and consumed planner values.
    SENT = ('[{"symbol": "BTC/USD", "side": "sell", "type": "market", "time_in_force": "gtc", "client_order_id": '
            '"lab-2026-09-27-crypto-0010-BTCUSD", "qty": "0.007623905"}, {"symbol": "ETH/USD", "side": "buy", "type": '
            '"market", "time_in_force": "gtc", "client_order_id": "lab-2026-09-27-crypto-0010-ETHUSD", "notional": '
            '"200.00"}, {"symbol": "SOL/USD", "side": "sell", "type": "market", "time_in_force": "gtc", '
            '"client_order_id": "lab-2026-09-27-crypto-0010-SOLUSD", "qty": "1.5"}]')
    REPORTED = ('[{"symbol": "BTC/USD", "side": "sell", "type": "market", "time_in_force": "gtc", "client_order_id": '
                '"lab-2026-09-27-crypto-0010-BTCUSD", "qty": "0.007623905", "result": "accepted"}, {"symbol": "ETH/USD", '
                '"side": "buy", "type": "market", "time_in_force": "gtc", "client_order_id": '
                '"lab-2026-09-27-crypto-0010-ETHUSD", "notional": "200.00", "result": "accepted"}, {"symbol": "SOL/USD", '
                '"side": "sell", "type": "market", "time_in_force": "gtc", "client_order_id": '
                '"lab-2026-09-27-crypto-0010-SOLUSD", "qty": "1.5", "result": "accepted"}]')
    PENDING = ('{"lab-2026-09-27-crypto-0010-BTCUSD": {"symbol": "BTC/USD", "side": "sell", "split": {"basket": 1.0}, '
               '"ref_price": 64156.097560975606}, "lab-2026-09-27-crypto-0010-ETHUSD": {"symbol": "ETH/USD", "side": "buy", '
               '"split": {"basket": 1.0}, "ref_price": 2345.6}}')
    RECORDS = ('[[{"cid": "lab-2026-09-27-crypto-0010-BTCUSD", "split": {"basket": 1.0}, "ref_price": 64156.097560975606, '
               '"inputs_error": null}, {"Q": 0.0123, "M": 789.12, "coin_px": 64156.097560975606, "px": 64156.097560975606, '
               '"size": 489.12, "desired": 300.0, "delta": -489.12, "price_source": "account"}], [{"cid": '
               '"lab-2026-09-27-crypto-0010-ETHUSD", "split": {"basket": 1.0}, "ref_price": 2345.6, "inputs_error": null}, '
               '{"Q": null, "M": 0.0, "coin_px": null, "px": 2345.6, "size": 200.0, "desired": 200.0, "delta": 200.0, '
               '"price_source": "journal_mark"}], [{"cid": "lab-2026-09-27-crypto-0010-SOLUSD", "split": {}, "ref_price": '
               '140.20000000000002, "inputs_error": null}, {"Q": 1.5, "M": 210.3, "coin_px": 140.20000000000002, "px": '
               '140.20000000000002, "size": 210.3, "desired": 0.0, "delta": -210.3, "price_source": "account"}]]')

    @staticmethod
    def session_on(raising=None):
        """One executed crypto session on the fixture, with ``raising`` (a patcher, or None) active. Returns the broker,
        the journal, the report and the ``fill_nav:`` error lines logged."""
        api, journal = ThreeCoinBroker(), three_coin_journal()
        exp = SimpleNamespace(name='basket', universe=['BTC/USD', 'ETH/USD'], allocation=0.1, tier='promoted',
                              strategy='crypto_trend', fixed={})
        panel = {'close': pd.DataFrame({'BTC/USD': [64156.1], 'ETH/USD': [2345.6]}, index=pd.to_datetime(['2026-09-26']))}
        lines = []

        class Lines(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR and record.getMessage().startswith('fill_nav:'):
                    lines.append(record.getMessage())
        handler = Lines()
        live.log.addHandler(handler)
        try:
            with patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'is_crypto', return_value=True), \
                    patch.object(live, '_killed', return_value=False), \
                    patch.object(live, 'sleeve_targets', return_value={'BTC/USD': 0.3, 'ETH/USD': 0.2}), \
                    patch.object(live, 'explain', return_value={}), patch.object(live.exits, 'rule_for', return_value=None), \
                    patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live.data, 'panel', return_value=panel), \
                    patch.object(live, '_capture_now', Clock()), \
                    patch.dict('os.environ', {'DESK_COMMIT_SHA': 'abc1234'}), \
                    (raising or contextlib.nullcontext()):
                report = live._plan_crypto(api, journal, T0, '2026-09-27-crypto', True)
        finally:
            live.log.removeHandler(handler)
        return api, journal, report, lines

    @staticmethod
    def rows(report):
        """The reported rows without the receipt (``checks``, written after the request like ``result``)."""
        return [{k: v for k, v in o.items() if k != 'checks'} for o in report['orders']]

    def test_the_normal_path_sends_develops_orders_byte_for_byte(self):
        api, journal, report, lines = self.session_on(None)
        self.assertEqual(json.dumps(api.sent), self.SENT)
        self.assertEqual(json.dumps(self.rows(report)), self.REPORTED)
        pending = {cid: {k: p[k] for k in ('symbol', 'side', 'split', 'ref_price')}
                   for cid, p in journal['fill_book']['pending'].items()}
        self.assertEqual(json.dumps(pending), self.PENDING)
        records = [[{k: r[k] for k in ('cid', 'split', 'ref_price', 'inputs_error')}, r['planner']['consumed']]
                   for r in journal['fill_book']['split_outbox']]
        self.assertEqual(json.dumps(records), self.RECORDS)
        self.assertEqual(lines, [])

    # Every fill-NAV hook the crypto order loop runs, made to raise.
    RAISING = {
        'price lookup': lambda: patch.object(live, '_mark_of', side_effect=RuntimeError('marks unreadable')),
        'planner capture': lambda: patch.object(live, '_planner_capture', side_effect=RuntimeError('capture broken')),
        'split helper': lambda: patch.object(live, '_fill_split', side_effect=RuntimeError('split broken')),
        'split arithmetic': lambda: patch.object(fill_nav, '_split', side_effect=RuntimeError('split math broken')),
        'record order': lambda: patch.object(fill_nav, 'record_order', side_effect=RuntimeError('book broken')),
        'record split': lambda: patch.object(fill_nav, 'record_split', side_effect=RuntimeError('record broken')),
    }

    def test_a_raising_fill_nav_hook_still_sends_the_same_orders(self):
        base_api, base_journal, base_report, _ = self.session_on(None)
        for name, raising in self.RAISING.items():
            with self.subTest(name):
                api, journal, report, lines = self.session_on(raising())
                self.assertEqual(json.dumps(api.sent), self.SENT)  # same symbols, sides, sizes, ids and order
                self.assertEqual(json.dumps(self.rows(report)), self.REPORTED)
                self.assertEqual(journal['sleeves'], base_journal['sleeves'])  # same targets
                self.assertEqual(api.positions_reads, 1)
                self.assertTrue(lines, 'the failure is logged')

    def records(self, journal) -> dict:
        return {r['symbol']: r for r in journal['fill_book']['split_outbox']}

    def test_a_raising_price_lookup_sends_the_order_and_records_why_it_has_no_split(self):
        # ETH is not held, so its price comes from the sleeves' mark (``_mark_of``). When that raises, the ETH buy
        # still goes out as on develop; its record says why it has no split and no price, and it is not pending (the
        # split is unknown, so no sleeve is attributed a guessed share). BTC and SOL are priced from the account.
        _, base_journal, _, _ = self.session_on(None)
        api, journal, _, lines = self.session_on(self.RAISING['price lookup']())
        self.assertEqual(json.dumps(api.sent), self.SENT)
        why = 'price: RuntimeError: marks unreadable'
        eth = self.records(journal)['ETH/USD']
        self.assertEqual((eth['split'], eth['ref_price'], eth['planner'], eth['inputs'], eth['inputs_error']),
                         ({}, None, {'error': why}, None, why))
        self.assertEqual(eth['sent'], {'type': 'market', 'time_in_force': 'gtc', 'notional': '200.00'})
        self.assertNotIn('lab-2026-09-27-crypto-0010-ETHUSD', journal['fill_book']['pending'])
        base = self.records(base_journal)
        for sym in ('BTC/USD', 'SOL/USD'):
            self.assertEqual(self.records(journal)[sym], base[sym])
        self.assertEqual(lines, ['fill_nav: price not read for ETH/USD; the order is sent unchanged'])

    def test_a_raising_planner_capture_keeps_the_split(self):
        _, base_journal, _, _ = self.session_on(None)
        _, journal, _, lines = self.session_on(self.RAISING['planner capture']())
        self.assertEqual(journal['fill_book']['pending'], base_journal['fill_book']['pending'])
        base = self.records(base_journal)
        for sym, rec in self.records(journal).items():
            self.assertEqual(rec['planner'], {'error': 'planner: RuntimeError: capture broken'})
            self.assertEqual((rec['split'], rec['inputs'], rec['ref_price']),
                             (base[sym]['split'], base[sym]['inputs'], base[sym]['ref_price']))
        self.assertEqual(len(lines), 3)

    def test_a_raising_split_helper_sends_every_order_unattributed_and_says_why(self):
        _, base_journal, _, _ = self.session_on(None)
        _, journal, _, lines = self.session_on(self.RAISING['split helper']())
        self.assertEqual(journal['fill_book']['pending'], {})
        base = self.records(base_journal)
        for sym, rec in self.records(journal).items():
            self.assertEqual((rec['split'], rec['inputs'], rec['inputs_error']), ({}, None, 'split: RuntimeError: split broken'))
            self.assertEqual((rec['planner'], rec['ref_price']), (base[sym]['planner'], base[sym]['ref_price']))
        self.assertEqual(lines, [f'fill_nav: split not read for {s}; the order is sent unchanged'
                                 for s in ('BTC/USD', 'ETH/USD', 'SOL/USD')])


class Accepting:
    def __init__(self):
        self.sent = []

    def order(self, body):
        self.sent.append(copy.deepcopy(body))
        return {'id': 'oid-1', 'status': 'accepted'}


def shares_journal():
    return {'sleeves': {'a': {'shares': {'SPY': 10}}},
            'fill_book': {'sleeves': {'a': {'kind': 'shares', 'qty': {'SPY': 5.0}}}, 'pending': {}, 'outbox': []}}


def spy_order():
    return {'symbol': 'SPY', 'qty': '5', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-x-SPY'}


class CaptureNeverTouchesTheOrder(unittest.TestCase):
    """A failing capture leaves the order, its pending split and the order's own log lines exactly as without one."""

    def send(self, capture):
        journal, api, order = shares_journal(), Accepting(), spy_order()
        frac = live._fill_split(journal, 'SPY', 'shares', 'buy', 5.0, capture=capture)
        live._send(api, journal, order, 'shares', AT, frac, capture=capture)
        return journal, api, order, frac

    def baseline(self):
        return self.send(None)  # develop's path: no capture, no clock read, no split record

    def test_a_raising_record_split_changes_nothing_and_logs_its_own_line(self):
        base_journal, base_api, base_order, base_frac = self.baseline()
        with patch.object(fill_nav, 'record_split', side_effect=RuntimeError('capture exploded')), \
                patch.object(live, '_capture_now', Clock()), self.assertLogs(live.log, 'ERROR') as logs:
            journal, api, order, frac = self.send({'path': 'reconcile'})
        self.assertEqual((api.sent, order, frac), (base_api.sent, base_order, base_frac))
        self.assertEqual(frac, {'a': 1.0})
        self.assertEqual(journal['fill_book']['pending'], base_journal['fill_book']['pending'])
        self.assertEqual(journal['fill_book']['pending']['lab-x-SPY']['split'], {'a': 1.0})
        self.assertNotIn('split_outbox', journal['fill_book'])
        messages = [r.getMessage() for r in logs.records]
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0].startswith('fill_nav: split record not queued for lab-x-SPY'))
        self.assertFalse(any('could not record' in m for m in messages))

    def test_a_raising_split_with_inputs_falls_back_to_the_same_split(self):
        base_journal, base_api, base_order, base_frac = self.baseline()
        capture = {'path': 'reconcile'}
        with patch.object(fill_nav, 'split_with_inputs', side_effect=RuntimeError('inputs exploded')), \
                patch.object(live, '_capture_now', Clock()), self.assertLogs(live.log, 'ERROR'):
            journal, api, order, frac = self.send(capture)
        self.assertEqual((api.sent, order, bits(frac)), (base_api.sent, base_order, bits(base_frac)))
        self.assertEqual(journal['fill_book']['pending'], base_journal['fill_book']['pending'])
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual((rec['inputs'], rec['inputs_error'], rec['split']), (None, 'RuntimeError: inputs exploded', {'a': 1.0}))

    def test_a_raising_record_order_still_leaves_the_split_record(self):
        with patch.object(fill_nav, 'record_order', side_effect=RuntimeError('book broken')), \
                patch.object(live, '_capture_now', Clock()), self.assertLogs(live.log, 'ERROR') as logs:
            journal, api, order, frac = self.send({'path': 'reconcile'})
        self.assertEqual(len(api.sent), 1)
        self.assertEqual([r.getMessage() for r in logs.records], ['fill_nav: could not record lab-x-SPY'])
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual((rec['record_order_ok'], rec['split']), (False, {'a': 1.0}))

    def test_a_failed_submission_is_recorded_with_its_error(self):
        class Failing(Accepting):
            def order(self, body):
                raise TimeoutError('timed out')
        journal, api, order = shares_journal(), Failing(), spy_order()
        capture = {'path': 'reconcile'}
        with patch.object(live, '_capture_now', Clock()):
            frac = live._fill_split(journal, 'SPY', 'shares', 'buy', 5.0, capture=capture)
            live._send(api, journal, order, 'shares', AT, frac, capture=capture)
        [rec] = journal['fill_book']['split_outbox']
        self.assertEqual((rec['order_id'], rec['status'], rec['submit_error']), (None, None, 'TimeoutError: timed out'))
        self.assertEqual((rec['sent_at'], rec['returned_at']), ('2026-09-27T00:10:00+00:00', '2026-09-27T00:10:01+00:00'))
        self.assertEqual(order['result'], 'error: timed out')  # as before

    def test_helpers_never_raise_and_the_read_is_returned_unchanged(self):
        rows = [{'symbol': 'SPY', 'qty': '1'}]

        class One:
            reads = 0

            def get(self, path):
                assert path == '/v2/positions', path
                One.reads += 1
                return rows
        with patch.object(live, '_capture_now', Clock()):
            got, snap = live._read_positions(One())
        self.assertIs(got, rows)
        self.assertEqual(One.reads, 1)
        self.assertEqual(snap['sha256'], canonical_sha256(rows))
        broken = live._snapshot_meta([object()], 'a', 'b')
        self.assertIsNone(broken['sha256'])
        self.assertTrue(broken['sha256_error'].startswith('TypeError'))
        self.assertIn('error', live._planner_capture(None, rows=[{'qty': '1'}], match=lambda p: p['symbol'] == 'SPY'))
        with patch.object(live_fills, 'datetime') as clock:  # _capture_now reads its part's clock (split plan rule 7)
            clock.now.side_effect = RuntimeError('no clock')
            self.assertIsNone(live._capture_now())


class FlushSplits(unittest.TestCase):
    def test_append_only_across_flushes_and_a_torn_line_is_closed_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / fill_nav.SPLITS
            path.write_bytes(b'{"torn":')  # a crash mid-line in an earlier write
            journal = {'fill_book': {'split_outbox': [{'cid': 'a'}, {'cid': 'b'}]}}
            self.assertEqual(fill_nav.flush_splits(journal, Path(tmp)), 2)
            first = path.read_bytes()
            self.assertEqual(first, b'{"torn":\n{"cid":"a"}\n{"cid":"b"}\n')
            self.assertEqual(journal['fill_book']['split_outbox'], [])
            self.assertEqual(fill_nav.flush_splits(journal, Path(tmp)), 0)
            journal['fill_book']['split_outbox'] = [{'cid': 'c'}]
            self.assertEqual(fill_nav.flush_splits(journal, Path(tmp)), 1)
            self.assertEqual(path.read_bytes(), first + b'{"cid":"c"}\n')  # earlier bytes untouched

    def test_outbox_is_bounded_and_counts_what_it_drops(self):
        fb = {}
        for i in range(fill_nav.SPLIT_OUTBOX_MAX + 5):
            fill_nav._queue_split(fb, {'cid': str(i)})
        self.assertEqual(len(fb['split_outbox']), fill_nav.SPLIT_OUTBOX_MAX)
        self.assertEqual((fb['split_outbox'][0]['cid'], fb['split_dropped']), ('5', 5))

    def test_a_failed_write_keeps_the_outbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / 'not-a-dir'
            blocker.write_text('x')
            journal = {'fill_book': {'split_outbox': [{'cid': 'a'}]}}
            with self.assertRaises(OSError):
                fill_nav.flush_splits(journal, blocker)
            self.assertEqual(journal['fill_book']['split_outbox'], [{'cid': 'a'}])

    def test_save_survives_a_failed_split_write_and_keeps_the_queue(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)), \
                patch.object(fill_nav, 'flush_splits', side_effect=OSError('disk full')), self.assertLogs(live.log, 'ERROR') as logs:
            live._save({'runs': [], 'sleeves': {}, 'fill_book': {'split_outbox': [{'cid': 'a'}]}})
            state = json.loads((Path(tmp) / 'state.json').read_text())
        self.assertEqual(state['fill_book']['split_outbox'], [{'cid': 'a'}])
        self.assertIn('fill_nav: split records not written; 1 kept for the next save', [r.getMessage() for r in logs.records])

    def test_floats_round_trip_exactly(self):
        values = [0.1 + 0.2, 1 / 3, 16 / 49, 49 * (16 / 49), 1 - 2 ** -53, 5e-324, 2.2250738585072014e-308,
                  1.7976931348623157e308, -0.0, 123456789.123456789, 1e-9, -1e-10]
        journal = {'fill_book': {'split_outbox': [{'cid': 'f', 'values': values}]}}
        state = json.loads(json.dumps(journal, indent=1, default=str))  # how the queue waits in state.json
        self.assertEqual([fbits(v) for v in state['fill_book']['split_outbox'][0]['values']], [fbits(v) for v in values])
        [back] = flushed(journal)
        self.assertEqual([fbits(v) for v in back['values']], [fbits(v) for v in values])


if __name__ == '__main__':
    unittest.main()
