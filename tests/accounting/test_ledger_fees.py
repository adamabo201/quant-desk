"""Ledger v5 (#529 item 3): the fees the Alpaca strategy account reports (CFEE/FEE activities) are stored in
``alpaca_fees``, one row per (account, activity id), beside the 25 bp estimate that ``fills.fee`` keeps; trips label
each fee ``reported`` or ``estimated``.

Every ledger here is synthetic, in a temp dir, written by the real writers against fake APIs (``build_desk`` from
``tests/accounting/test_ledger_accounts.py``). No network, no production data. The default readers' outputs are pinned to
``tests/fixtures/ledger/default_outputs_v3.json`` (develop's v3 code, byte for byte).
"""
import json
import sqlite3
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.accounting import ledger
from tests.accounting.test_ledger_accounts import GOLDEN, NEW2, FakeAlpaca, act, build_desk, golden_v7, outputs, stamped, strategy_account

NOW = '2026-10-02T00:00:00Z'
SYNCED = '2026-10-01T00:00:00Z'  # the sync's clock in these tests: the fees are stored (observed) before NOW
FEE_PATH = '/v2/account/activities'


def when(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace('Z', '+00:00'))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def cfee(aid, oid, symbol, coins, price, date, **extra):
    """A crypto fee taken in coins: no cash moves; the activity carries the coin quantity and price."""
    return {'id': aid, 'activity_type': 'CFEE', 'date': date, 'net_amount': '0', 'symbol': symbol, 'qty': str(-coins),
            'price': str(price), 'order_id': oid, 'status': 'executed', **extra}


def cash_fee(aid, oid, usd, date, **extra):
    return {'id': aid, 'activity_type': 'FEE', 'date': date, 'net_amount': str(-usd), 'symbol': 'SPY', 'order_id': oid,
            'status': 'executed', **extra}


class FeeAlpaca(FakeAlpaca):
    """``FakeAlpaca`` plus ``GET /v2/account/activities?activity_types=CFEE,FEE``: the fee rows after ``after`` (by their
    time, date-only rows at midnight UTC), oldest first, 100 a page from ``page_token``. ``fail_pages``: page numbers
    (1-based, over the whole fake's life) that raise; ``bad_pages``: page number -> what that page returns instead (a
    malformed body). A row without a time is returned by every read."""

    def __init__(self, activities=(), orders=None, fees=(), fail_pages=(), bad_pages=None):
        super().__init__(activities, orders)
        self.fees, self.fail_pages, self.fee_pages = list(fees), set(fail_pages), 0
        self.bad_pages = dict(bad_pages or {})

    def get(self, path):
        base, _, query = path.partition('?')
        if base != FEE_PATH:
            return super().get(path)
        self.paths.append(path)
        q = urllib.parse.parse_qs(query)
        assert q['activity_types'] == ['CFEE,FEE'] and q['direction'] == ['asc'] and q['page_size'] == ['100'], q
        self.fee_pages += 1
        if self.fee_pages in self.fail_pages:
            raise OSError('alpaca activities unreachable')
        if self.fee_pages in self.bad_pages:
            return self.bad_pages[self.fee_pages]
        after = when(q['after'][0])
        t = lambda a: a.get('transaction_time') or a.get('date')
        rows = [dict(a) for a in self.fees if t(a) is None or when(t(a)) > after]
        if 'page_token' in q:
            rows = rows[[a['id'] for a in rows].index(q['page_token'][0]) + 1:]
        return rows[:100]

    def fee_afters(self):
        return [urllib.parse.parse_qs(p.partition('?')[2])['after'][0] for p in self.paths if p.startswith(FEE_PATH + '?')]


# the strategy account's reported fees for build_desk's orders: the BTC buy and sale (in coins), a cash fee on the SPY
# sale, and one that names no order
FEES = [cfee('cf1', 'o-btc1', 'BTCUSD', 0.000625, 84000, '2026-09-26'),
        cfee('cf2', 'o-btc2', 'BTCUSD', 0.00045, 85000, '2026-09-28'),
        cash_fee('fe1', 'o-spy2', 0.03, '2026-09-29'),
        cash_fee('fe2', None, 0.01, '2026-09-29')]


def fee_account(fees=FEES, **kw) -> FeeAlpaca:
    base = strategy_account()
    return FeeAlpaca(base.activities, base.orders, fees, **kw)


def dump(con) -> dict:
    """Every table but v5's, with rowids, and the schema of every other object: what v5 must leave as it found it."""
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'alpaca_fees%' "
                                       "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    out = {n: sorted(tuple(r) for r in con.execute(f'SELECT rowid, * FROM {n}')) for n in names}
    out['schema'] = sorted(tuple(r) for r in con.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE tbl_name NOT LIKE 'alpaca_fees%'"))
    return out


def fee_rows(con) -> list[tuple]:
    return [tuple(r) for r in con.execute('SELECT account, id, activity_type, order_id, symbol, qty, price, net_amount, '
                                          'cost_usd, valuation, at, observed_at FROM alpaca_fees ORDER BY account, id')]


def sync_fees(con, now=SYNCED) -> dict:
    """``sync_alpaca_fees`` with its clock at ``now``: the time the rows it stores are observed."""
    return ledger.sync_alpaca_fees(con, now=when(now))


class _FeeDesk(unittest.TestCase):
    """``build_desk``'s ledger (written by v5 code) with ``fee_account`` as the strategy account."""
    alpaca = staticmethod(fee_account)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.con, self.patches, (self.strategy, self.kalshi) = build_desk(self.dir, self.alpaca())

    def tearDown(self):
        self.con.close()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def to_v4(self):
        """The file as v4 code leaves it: no ``alpaca_fees``, version 4, no fee checkpoint."""
        self.con.executescript("DROP TABLE IF EXISTS alpaca_fees; UPDATE meta SET value='4' WHERE key='version'; "
                               f"DELETE FROM meta WHERE key LIKE '{ledger.FEES_AFTER}:%';")


class MigrationV5(_FeeDesk):
    """v5 on a populated v4 file: one new table, every other value, rowid and schema object kept, idempotent, atomic."""

    def setUp(self):
        super().setUp()
        self.to_v4()
        self.before = dump(self.con)
        self.con.close()

    def test_a_v4_ledger_upgrades_in_place_twice_without_changing_a_value_or_a_rowid(self):
        self.assertEqual(self.before['meta'][0][1:], ('version', '4'))  # sorted by rowid: the version row is v1's first
        for _ in range(2):  # the upgrade, then a plain reopen: idempotent
            self.con = ledger._db()
            after = dump(self.con)
            self.assertEqual({k: v for k, v in after.items() if k != 'meta'}, {k: v for k, v in self.before.items() if k != 'meta'})
            self.assertEqual([r for r in after['meta'] if r[1] != 'version'], [r for r in self.before['meta'] if r[1] != 'version'])
            self.assertEqual((ledger._version(self.con), ledger._complete(self.con), fee_rows(self.con)), (ledger.SCHEMA, True, []))
            self.con.close()
        self.con = ledger._db()

    def test_an_interrupted_v5_step_leaves_v4_and_the_next_open_completes_it(self):
        def half(con):
            for statement in ledger.V5_TABLES:
                con.execute(statement)
            raise OSError('killed mid-upgrade')
        with patch.object(ledger, '_v5_fees', half), self.assertRaises(OSError):
            ledger._db()
        con = sqlite3.connect(ledger.DB)
        self.assertEqual(dump(con), self.before)  # the table and the version were rolled back together
        self.assertFalse(ledger._table(con, 'alpaca_fees'))
        con.close()
        self.con = ledger._db()
        self.assertEqual((ledger._version(self.con), ledger._table(self.con, 'alpaca_fees')), (ledger.SCHEMA, True))

    def test_a_v5_version_without_its_table_is_completed(self):
        con = sqlite3.connect(ledger.DB)
        con.execute("UPDATE meta SET value='5' WHERE key='version'")
        con.commit()
        self.assertFalse(ledger._complete(con))
        con.close()
        self.con = ledger._db()
        self.assertEqual((ledger._version(self.con), ledger._complete(self.con)), (ledger.SCHEMA, True))

    def test_a_connection_a_caller_built_gets_the_table_when_it_syncs_fees_all_or_nothing_with_its_work(self):
        con = sqlite3.connect(ledger.DB)
        con.execute("INSERT INTO meta VALUES('caller', 'pending')")  # the caller's open transaction
        self.assertEqual(ledger.sync_alpaca_fees(con, api=fee_account())['new'], 4)
        con.rollback()  # the caller's rollback undoes its work, the upgrade and the fees together
        self.assertEqual(dump(con), self.before)
        self.assertFalse(ledger._table(con, 'alpaca_fees'))
        self.assertEqual(ledger.sync_alpaca_fees(con, api=fee_account())['new'], 4)  # idle: its own transactions
        con.close()
        self.con = ledger._db()
        self.assertEqual(len(fee_rows(self.con)), 4)


class ReportedFees(_FeeDesk):
    """The strategy account's CFEE/FEE activities, stored once each, with their own checkpoint."""

    def test_each_fee_is_stored_once_with_its_amount_order_symbol_time_and_raw_type(self):
        out = sync_fees(self.con, '2026-09-30T00:30:00+00:00')
        self.assertEqual(out, {'read': 4, 'new': 4, 'ignored': 0, 'pages': 1})
        s, seen = ledger.STRATEGY, '2026-09-30T00:30:00Z'  # observed: the sync's clock, apart from the activity's date
        self.assertEqual(fee_rows(self.con), [
            (s, 'cf1', 'CFEE', 'o-btc1', 'BTCUSD', -0.000625, 84000.0, 0.0, 0.000625 * 84000, 'coins', '2026-09-26', seen),
            (s, 'cf2', 'CFEE', 'o-btc2', 'BTCUSD', -0.00045, 85000.0, 0.0, 0.00045 * 85000, 'coins', '2026-09-28', seen),
            (s, 'fe1', 'FEE', 'o-spy2', 'SPY', None, None, -0.03, 0.03, 'cash', '2026-09-29', seen),
            (s, 'fe2', 'FEE', None, 'SPY', None, None, -0.01, 0.01, 'cash', '2026-09-29', seen)])
        raw = self.con.execute("SELECT raw FROM alpaca_fees WHERE id='cf1'").fetchone()[0]
        self.assertEqual(json.loads(raw), FEES[0])
        self.assertEqual(ledger.reported_fees(self.con), {'o-btc1': 52.5, 'o-btc2': 38.25, 'o-spy2': 0.03})
        # fills.fee is untouched: still the 25 bp estimate
        self.assertEqual(self.con.execute("SELECT fee FROM fills WHERE id='a4'").fetchone()[0], 0.5 * 84000 * ledger.CRYPTO_FEE)

    def test_a_resync_is_a_no_op(self):
        sync_fees(self.con, '2026-09-30T00:30:00Z')
        self.con.commit()
        rows, changes = fee_rows(self.con), self.con.total_changes
        checkpoint = ledger._meta(self.con, f'{ledger.FEES_AFTER}:{ledger.STRATEGY}')
        self.assertEqual(checkpoint, '2026-09-29T00:00:00Z')
        out = sync_fees(self.con, '2026-10-01T09:00:00Z')  # a later clock: a re-read row keeps its first observed_at
        self.assertEqual(out, {'read': 3, 'new': 0, 'ignored': 0, 'pages': 1})  # the whole day before (cf2) and the checkpoint day, re-read and ignored
        self.assertEqual((fee_rows(self.con), self.con.total_changes), (rows, changes))  # not one row written
        self.assertEqual(self.strategy.fee_afters(), [ledger.START, '2026-09-27T23:59:59Z'])

    def test_a_later_fee_moves_the_checkpoint_forward_only(self):
        ledger.sync_alpaca_fees(self.con)
        self.strategy.fees.append(cash_fee('fe3', 'o-man', 0.02, '2026-09-30T15:00:00Z'))
        self.assertEqual(ledger.sync_alpaca_fees(self.con)['new'], 1)
        self.assertEqual(ledger._meta(self.con, f'{ledger.FEES_AFTER}:{ledger.STRATEGY}'), '2026-09-30T15:00:00Z')
        self.strategy.fees.append(cash_fee('fe0', 'o-man', 0.02, '2026-09-30T01:00:00Z'))  # late, inside the overlap
        self.assertEqual(ledger.sync_alpaca_fees(self.con)['new'], 1)
        self.assertEqual(ledger._meta(self.con, f'{ledger.FEES_AFTER}:{ledger.STRATEGY}'), '2026-09-30T15:00:00Z')

    def test_another_type_or_a_row_without_an_id_is_ignored_and_an_unreadable_amount_is_kept_unvalued(self):
        self.strategy.fees += [dict(FEES[2], id='x1', activity_type='DIV'), dict(FEES[2], id='x2', activity_type='FILL'),
                               dict(FEES[2], id='', activity_type='FEE'), dict(FEES[2], id='x3', activity_type=None),
                               dict(FEES[2], id='x4', net_amount='nan', qty=None, price=None)]
        out = ledger.sync_alpaca_fees(self.con)
        self.assertEqual(out, {'read': 9, 'new': 5, 'ignored': 4, 'pages': 1})
        self.assertEqual([r[1] for r in fee_rows(self.con)], ['cf1', 'cf2', 'fe1', 'fe2', 'x4'])
        # RISK #570 (e3d65eb): a recognised fee whose amount is unknown is kept, unvalued, and its order (o-spy2, also
        # fe1's) has no reported total: never dropped, never a zero or a partial sum
        self.assertEqual(fee_rows(self.con)[-1][8:10], (None, 'unvalued'))
        self.assertNotIn('o-spy2', ledger.reported_fees(self.con))

    def test_a_long_history_is_read_page_by_page(self):
        self.strategy.fees = [cash_fee(f'p{i:03}', 'o-spy2', 0.01, f'2026-09-27T12:{i // 60:02}:{i % 60:02}Z') for i in range(150)]
        self.assertEqual(ledger.sync_alpaca_fees(self.con), {'read': 150, 'new': 150, 'ignored': 0, 'pages': 2})
        self.assertEqual([urllib.parse.parse_qs(p.partition('?')[2]).get('page_token') for p in self.strategy.paths
                          if p.startswith(FEE_PATH + '?')], [None, ['p099']])
        self.assertAlmostEqual(ledger.reported_fees(self.con)['o-spy2'], 1.5)

    def test_a_failed_read_stores_nothing_and_the_next_pass_reads_it_again(self):
        self.strategy.fees = [cash_fee(f'p{i:03}', 'o-spy2', 0.01, f'2026-09-27T12:{i // 60:02}:{i % 60:02}Z') for i in range(150)]
        self.strategy.fail_pages = {2}
        with self.assertRaises(OSError):
            ledger.sync_alpaca_fees(self.con)
        self.assertEqual((fee_rows(self.con), ledger._meta(self.con, f'{ledger.FEES_AFTER}:{ledger.STRATEGY}')), ([], None))
        self.assertEqual(ledger.sync_alpaca_fees(self.con)['new'], 150)

    def test_only_the_strategy_account_is_read_and_each_account_has_its_own_key_and_checkpoint(self):
        explore = FeeAlpaca(fees=FEES)
        changes = self.con.total_changes
        for label in (ledger.EXPLORE, 'alpaca:other', 'acct-raw-id'):
            with self.assertRaises(ValueError):
                ledger.sync_alpaca_fees(self.con, label, explore)
        self.assertEqual((explore.paths, self.con.total_changes), ([], changes))  # refused before any read or write
        # another account's row with the same activity id, and its checkpoint, never block or move the strategy's
        self.con.execute("INSERT INTO alpaca_fees(account, id, activity_type, cost_usd, valuation, at, observed_at) "
                         "VALUES(?, 'cf1', 'CFEE', 9.0, 'cash', ?, ?)", (ledger.EXPLORE, '2026-09-26', SYNCED))
        self.con.execute('INSERT INTO meta VALUES(?, ?)', (f'{ledger.FEES_AFTER}:{ledger.EXPLORE}', '2026-12-31T00:00:00Z'))
        self.assertEqual(ledger.sync_alpaca_fees(self.con)['new'], 4)
        self.assertEqual(self.strategy.fee_afters(), [ledger.START])
        self.assertEqual(ledger.reported_fees(self.con, ledger.EXPLORE), {})  # it names no order
        self.assertEqual(ledger.reported_fees(self.con)['o-btc1'], 52.5)

    def test_sync_reads_the_fees_after_the_fills_and_reports_them_as_a_dict(self):
        ledger.sync_alpaca_fees(self.con)  # already read: the scheduled pass finds nothing new
        self.strategy.fees.append(cash_fee('fe3', 'o-man', 0.02, '2026-09-30T15:00:00Z'))
        self.strategy.activities.append(dict(self.strategy.activities[-2], id='a12', transaction_time='2026-09-30T14:00:00Z'))
        self.strategy.paths.clear()
        out = ledger.sync()
        self.assertEqual(out['fees'], {'read': 4, 'new': 1, 'ignored': 0, 'pages': 1})  # from the start of the day before the checkpoint's day
        self.assertEqual(sum(v for v in out.values() if isinstance(v, int)), 1)  # the one fill, never the fee
        bases = [p.partition('?')[0] for p in self.strategy.paths if p.startswith('/v2/account/')]
        self.assertEqual(bases, ['/v2/account/activities/FILL', FEE_PATH])

    def test_a_failed_fee_read_in_sync_is_reported_and_never_stops_the_fills(self):
        self.strategy.fail_pages = {1}
        self.strategy.activities.append(dict(self.strategy.activities[-2], id='a12', transaction_time='2026-09-30T14:00:00Z'))
        out = ledger.sync()
        self.assertEqual((out['alpaca'], out['fees']), (1, {'error': 'OSError: alpaca activities unreachable'}))
        self.assertEqual(fee_rows(self.con), [])


class DefaultOutputs(_FeeDesk):
    """``fills.fee`` stays the estimate, so the default readers are v3's byte for byte with reported fees stored."""

    def test_the_default_outputs_are_byte_for_byte_v3s_with_reported_fees_in_the_file(self):
        self.assertEqual(ledger.sync_alpaca_fees(self.con)['new'], 4)
        self.con.commit()
        self.assertEqual(outputs(self.con), golden_v7())


def closed_btc() -> FeeAlpaca:
    """``fee_account`` plus the sale that makes the BTC book flat (a closed trip), with its own reported fee."""
    a = fee_account(FEES + [cfee('cf3', 'o-btc3', 'BTCUSD', 0.0003, 86000, '2026-09-29')])
    a.activities.append(act('a12', 'BTCUSD', 'sell', 0.5 * (1 - ledger.CRYPTO_FEE) - 0.3, 86000, NEW2, 'o-btc3'))
    a.orders['o-btc3'] = {'client_order_id': 'lab-r2-0000-BTCUSD', 'submitted_at': NEW2}
    return a





class SignedFees(_FeeDesk):
    """RISK #570 (2): a fee cost stays signed through ingestion and the per-order sum: positive a charge, negative a
    credit (Alpaca's ``net_amount`` negated), so a $5 charge and a $5 credit on one order net to 0, never $10."""
    AT = '2026-09-29T20:00:00Z'

    def sync_with(self, *fees):
        self.strategy.fees = list(fees)
        sync_fees(self.con)
        self.con.commit()

    def test_a_charge_and_an_equal_credit_on_one_order_net_to_zero(self):
        self.sync_with(cash_fee('d1', 'o-spy2', 5, self.AT), cash_fee('c1', 'o-spy2', -5, self.AT))
        self.assertEqual(ledger.reported_fees(self.con), {'o-spy2': 0.0})
        self.assertEqual([r[1:2] + r[7:10] for r in fee_rows(self.con)], [('c1', 5.0, -5.0, 'cash'), ('d1', -5.0, 5.0, 'cash')])

    def test_a_charge_alone(self):
        self.sync_with(cash_fee('d1', 'o-spy2', 5, self.AT))
        self.assertEqual(ledger.reported_fees(self.con), {'o-spy2': 5.0})

    def test_a_credit_alone(self):
        self.sync_with(cash_fee('c1', 'o-spy2', -5, self.AT))
        self.assertEqual(ledger.reported_fees(self.con), {'o-spy2': -5.0})


class FeeBoundary(_FeeDesk):
    """QA #570: a fee activity dated the day before the checkpoint, posted after the checkpoint moved, is still read."""

    def test_a_fee_dated_the_day_before_the_checkpoint_posted_late_is_read(self):
        self.strategy.fees = [cfee('cf2', 'o-btc2', 'BTCUSD', 0.00045, 85000, '2026-09-29')]  # checkpoint: 09-29
        ledger.sync_alpaca_fees(self.con)
        self.strategy.fees.append(cash_fee('fe1', 'o-spy2', 0.03, '2026-09-28'))  # dated the day before, posted after
        self.assertEqual(ledger.sync_alpaca_fees(self.con)['new'], 1)
        self.assertEqual(self.strategy.fee_afters()[-1], '2026-09-27T23:59:59Z')

    def test_a_checkpoint_inside_a_day_reads_from_the_start_of_the_day_before(self):
        self.assertEqual(ledger._fees_after('2026-09-29T15:30:00Z'), '2026-09-27T23:59:59Z')
        self.assertEqual(ledger._fees_after('2026-09-29T00:00:00+02:00'), '2026-09-26T23:59:59Z')  # 09-28 22:00 UTC
        self.assertEqual(ledger._fees_after('not a time'), ledger.START)








class UnpricedCoinFee(_FeeDesk):
    """RISK #570 (3): a coin fee without a usable price is stored unvalued with its raw activity, and its order keeps
    the labelled estimate: never a reported zero. A real $0 cash fee and a fee of 0 coins are reported zeros."""
    alpaca = staticmethod(closed_btc)

    def test_an_unpriced_coin_fee_keeps_the_estimate_and_is_counted(self):
        bad = cfee('cf1', 'o-btc1', 'BTCUSD', 0.001, 'unreadable', '2026-09-26')  # net_amount 0, qty -0.001, no price
        self.strategy.fees = [bad] + [f for f in self.strategy.fees if f['id'] != 'cf1']
        self.assertEqual(sync_fees(self.con), {'read': 5, 'new': 5, 'ignored': 0, 'pages': 1})
        self.con.commit()
        self.assertNotIn('o-btc1', ledger.reported_fees(self.con))
        row = self.con.execute("SELECT cost_usd, valuation, raw FROM alpaca_fees WHERE id='cf1'").fetchone()
        self.assertEqual((row[0], row[1], json.loads(row[2])), (None, 'unvalued', bad))

    def sync_with(self, *rows) -> dict:
        """A fresh fee table, then one pass over ``rows`` (o-btc1's fees, replacing cf1) and ``closed_btc``'s others."""
        self.con.execute('DELETE FROM alpaca_fees')
        self.con.execute(f"DELETE FROM meta WHERE key LIKE '{ledger.FEES_AFTER}:%'")
        self.strategy.fees = list(rows) + [f for f in closed_btc().fees if f['id'] != 'cf1']
        out = sync_fees(self.con)
        self.con.commit()
        return out

    def assert_estimate_kept(self, bad):
        """``bad`` is stored unvalued with its raw payload, and o-btc1 keeps its whole $105 estimate, counted."""
        row = self.con.execute('SELECT cost_usd, valuation, raw FROM alpaca_fees WHERE id = ?', (bad['id'],)).fetchone()
        self.assertEqual((row[0], row[1], json.loads(row[2])), (None, 'unvalued', bad))
        self.assertNotIn('o-btc1', ledger.reported_fees(self.con))

    def test_a_coin_fee_whose_quantity_or_price_is_unknown_is_unvalued_never_a_zero(self):
        """RISK #570 (e3d65eb): a CFEE carries net_amount 0 by nature, so it proves nothing; only a finite quantity
        times a finite price values it, and a quantity of 0 is the only zero."""
        base = cfee('cf1', 'o-btc1', 'BTCUSD', 0.001, 84000, '2026-09-26')  # net_amount '0'
        drop = lambda d, *keys: {k: v for k, v in d.items() if k not in keys}
        variants = {'qty missing': drop(base, 'qty'), 'qty None': dict(base, qty=None), "qty 'x'": dict(base, qty='x'),
                    "qty 'unreadable'": dict(base, qty='unreadable'), "qty 'nan'": dict(base, qty='nan'),
                    "qty 'NaN'": dict(base, qty='NaN'), "qty 'inf'": dict(base, qty='inf'),
                    'qty and price missing': drop(base, 'qty', 'price'), "qty and price 'nan'": dict(base, qty='nan', price='nan'),
                    'price missing': drop(base, 'price'), "price 'x'": dict(base, price='x'), "price 'nan'": dict(base, price='nan'),
                    "price '0'": dict(base, price='0'),
                    'net_amount and qty unreadable': dict(base, net_amount='unreadable', qty='unreadable'),
                    'net_amount and qty missing': drop(base, 'net_amount', 'qty')}
        for name, bad in variants.items():
            with self.subTest(name):
                self.assertEqual(self.sync_with(bad), {'read': 5, 'new': 5, 'ignored': 0, 'pages': 1})
                self.assert_estimate_kept(bad)

    def test_an_unknown_fee_beside_a_valued_one_on_the_same_order_keeps_the_whole_estimate(self):
        """RISK #570 (e3d65eb): the valued $8.40 is not o-btc1's complete fee while another of its fees is unknown."""
        valid = cfee('cf0', 'o-btc1', 'BTCUSD', 0.0001, 84000, '2026-09-26')
        unknown = dict(cfee('cf1', 'o-btc1', 'BTCUSD', 0.001, 84000, '2026-09-26'), net_amount='unreadable', qty='unreadable')
        self.assertEqual(self.sync_with(valid, unknown), {'read': 6, 'new': 6, 'ignored': 0, 'pages': 1})
        cost, valuation = self.con.execute("SELECT cost_usd, valuation FROM alpaca_fees WHERE id = 'cf0'").fetchone()
        self.assertEqual(valuation, 'coins')
        self.assertAlmostEqual(cost, 8.4)
        self.assert_estimate_kept(unknown)

    def test_a_zero_cash_fee_and_a_fee_of_zero_coins_are_reported_zeros(self):
        self.strategy.fees = [cash_fee('z1', 'o-spy2', 0, '2026-09-29T20:00:00Z'),
                              cfee('z2', 'o-btc1', 'BTCUSD', 0, 'unreadable', '2026-09-26')]  # 0 coins: worth 0 at any price
        sync_fees(self.con)
        self.con.commit()
        self.assertEqual(ledger.reported_fees(self.con), {'o-btc1': 0.0, 'o-spy2': 0.0})
        self.assertEqual([r[8:10] for r in fee_rows(self.con)], [(0.0, 'cash'), (0.0, 'coins')])


class MalformedPages(_FeeDesk):
    """RISK #570: a page that is not a list, or a full page that cannot be paged past, fails the whole read (all or
    nothing); it is never taken as the end of the history."""

    def assert_nothing_stored(self):
        self.assertEqual((fee_rows(self.con), ledger._meta(self.con, f'{ledger.FEES_AFTER}:{ledger.STRATEGY}')), ([], None))

    @staticmethod
    def history():
        return [cash_fee(f'p{i:03}', 'o-spy2', 0.01, f'2026-09-27T12:{i // 60:02}:{i % 60:02}Z') for i in range(150)]

    def test_a_first_page_that_is_not_a_list_fails_the_read(self):
        self.strategy.bad_pages = {1: {'message': 'rate limit exceeded'}}
        with self.assertRaises(ValueError):
            sync_fees(self.con)
        self.assert_nothing_stored()

    def test_a_later_page_that_is_not_a_list_stores_nothing_and_the_next_pass_reads_it_all(self):
        self.strategy.fees, self.strategy.bad_pages = self.history(), {2: None}
        with self.assertRaises(ValueError):
            sync_fees(self.con)
        self.assert_nothing_stored()
        self.assertEqual(sync_fees(self.con)['new'], 150)

    def test_a_full_page_whose_last_row_has_no_id_fails_the_read(self):
        fees = self.history()
        fees[99]['id'] = ''
        self.strategy.fees = fees
        with self.assertRaises(ValueError):
            sync_fees(self.con)
        self.assert_nothing_stored()

    def test_a_cursor_that_stops_advancing_fails_the_read_and_stores_nothing(self):
        """#3492: before, a ``page_token`` that served the same full page forever kept the read paging without end."""
        self.strategy.fees, real = self.history(), self.strategy.get
        self.strategy.get = lambda path: real(path.split('&page_token')[0])  # the token is ignored: page 1 every time
        with patch('lab.core.activity.log'), self.assertRaises(ledger.PagingIncomplete) as err:
            sync_fees(self.con)
        self.assertEqual((err.exception.reason, self.strategy.fee_pages), ('cursor_fixed_point', 2))
        self.assert_nothing_stored()

    def test_a_read_still_paging_at_the_page_bound_fails_and_stores_nothing(self):
        self.strategy.fees = self.history()
        with patch.object(ledger, 'SYNC_MAX_PAGES', 1), patch('lab.core.activity.log'), \
                self.assertRaises(ledger.PagingIncomplete) as err:
            sync_fees(self.con)
        self.assertEqual(err.exception.reason, 'page_bound_exhausted')
        self.assert_nothing_stored()




class PreV5Readers(_FeeDesk):
    """Pre-v5 code on a v5 file: its open path finds its schema complete and changes nothing, and its readers never
    read ``alpaca_fees``. v4's ``_complete`` (develop 89b2b8f) is replayed here: v4 code is not importable beside v5."""

    @staticmethod
    def v4_complete(con) -> bool:
        return (ledger._has_account(con) and ledger._version(con) >= 4 and con.execute(
            "SELECT 1 FROM fills WHERE account IS NULL AND venue IN ('alpaca', 'kalshi') LIMIT 1").fetchone() is None)

    def test_v4_code_opens_reads_and_writes_a_v5_file_and_leaves_the_fees_alone(self):
        ledger.sync_alpaca_fees(self.con)
        self.con.commit()
        fees, before = fee_rows(self.con), dump(self.con)
        v3 = stamped(json.loads(GOLDEN.read_text()))
        with patch.object(ledger, 'SCHEMA', 4), patch.object(ledger, '_complete', self.v4_complete), \
                patch.object(ledger, '_v5_fees', lambda con: self.fail('v4 code has no v5 step')):
            con = ledger._db()
            self.assertEqual(json.dumps({'summary': ledger.summary(), 'match': ledger.match(con),
                                         'round_trips': ledger.round_trips(con)}),
                             json.dumps({k: v3[k] for k in ('summary', 'match', 'round_trips')}))
            self.strategy.activities.append(dict(self.strategy.activities[-2], id='a12', transaction_time='2026-09-30T14:00:00Z'))
            self.assertEqual(ledger.sync_alpaca(con), 1)  # v4's fill write fits a v5 file
            con.commit()
            con.close()
        self.assertEqual((fee_rows(self.con), ledger._version(self.con)), (fees, ledger.SCHEMA))
        after = dump(self.con)
        self.assertEqual({k: v for k, v in after.items() if k != 'fills'}, {k: v for k, v in before.items() if k != 'fills'})


# ------------------------------------------------------------------ v6 (#861): the reported fees joined to the fills

T1, T2 = '2026-10-01T00:00:00Z', '2026-10-01T00:05:00Z'
# build_desk's strategy fills and the activities the account reports for them: by order (cf1 -> a4; fe_spy1 -> a1 and
# a2, one order; fe1 -> a3), by symbol and date (fe2: SPY on 2026-09-28, where a1/a2 carry their order's fee and the
# probe fills a8/a9 do not), and five that attach to nothing: feX (SPY on 2026-09-29: a3 already has fe1), ghost (an
# order with no fill yet), nofill (no fill of QQQ that day), unval (an unpriced coin fee), blank (no order, no symbol).
# cf1 is read twice (a duplicate page row): stored once, charged once. a5 (the BTC sale) keeps its estimate.
JOIN_FEES = [cfee('cf1', 'o-btc1', 'BTCUSD', 0.000625, 84000, '2026-09-26'),
             cash_fee('fe_spy1', 'o-spy1', 0.05, '2026-09-28'),
             cash_fee('fe1', 'o-spy2', 0.03, '2026-09-29'),
             cash_fee('feX', None, 0.04, '2026-09-29'),
             cash_fee('fe2', None, 0.01, '2026-09-28'),
             cash_fee('ghost', 'o-ghost', 0.02, '2026-09-29'),
             dict(cash_fee('nofill', None, 0.02, '2026-09-27'), symbol='QQQ'),
             {'id': 'unval', 'activity_type': 'CFEE', 'date': '2026-09-28', 'net_amount': '0', 'symbol': 'BTCUSD',
              'qty': '-0.0001', 'order_id': 'o-btc2', 'status': 'executed'},
             dict(cash_fee('blank', None, 0.01, '2026-09-29'), symbol=None),
             cfee('cf1', 'o-btc1', 'BTCUSD', 0.000625, 84000, '2026-09-26')]


def join_account() -> FeeAlpaca:
    return fee_account(JOIN_FEES)


def fill_fee_rows(con) -> dict:
    return {r['fill_id']: dict(r) for r in con.execute('SELECT * FROM fill_fees ORDER BY fill_id')}


def link_rows(con) -> dict:
    out = {}
    for r in con.execute('SELECT fee_id, fill_id, usd, matched_by, why FROM fee_links ORDER BY fee_id, fill_id'):
        out.setdefault(r['fee_id'], {})[r['fill_id']] = (r['usd'], r['matched_by'], r['why'])
    return out


V6_OBJECTS = ('fill_fees', 'fee_links', 'fee_links_fill')


def dump6(con) -> dict:
    """``dump`` without v6's tables and their schema objects: what v6 must leave as it found it."""
    out = {k: v for k, v in dump(con).items() if k not in V6_OBJECTS}
    out['schema'] = [r for r in out['schema'] if not any(o in r[1] for o in V6_OBJECTS[:2])]  # tables, indexes, autoindexes
    return out


class _JoinDesk(_FeeDesk):
    alpaca = staticmethod(join_account)

    def attach(self, now=T1) -> dict:
        out = ledger.attach_fees(self.con, now=when(now))
        self.con.commit()
        return out

    def record_fee(self, fill_id):
        from lab.marketdata import fills as record
        con = record.connect(self.dir / 'fill_quality.sqlite')
        try:
            return con.execute("SELECT fee FROM fills WHERE venue='alpaca' AND fill_id=?", (fill_id,)).fetchone()[0]
        finally:
            con.close()


class MigrationV6(_JoinDesk):
    """v6 on a populated v5 file: two new tables, every other value, rowid and schema object kept, idempotent, atomic."""

    def to_v5(self):
        self.con.executescript("DROP TABLE IF EXISTS fill_fees; DROP TABLE IF EXISTS fee_links; "
                               "UPDATE meta SET value='5' WHERE key='version';")

    def setUp(self):
        super().setUp()
        self.to_v5()
        self.before = dump(self.con)
        self.con.close()

    def test_a_v5_ledger_upgrades_in_place_twice_without_changing_a_value_or_a_rowid(self):
        self.assertNotIn('fill_fees', self.before)
        for _ in range(2):
            self.con = ledger._db()
            after = dump(self.con)
            self.assertEqual({k: v for k, v in dump6(self.con).items() if k != 'meta'},
                             {k: v for k, v in self.before.items() if k != 'meta'})
            self.assertEqual([r for r in after['meta'] if r[1] != 'version'], [r for r in self.before['meta'] if r[1] != 'version'])
            self.assertEqual((ledger._version(self.con), ledger._complete(self.con), after['fill_fees'], after['fee_links']),
                             (ledger.SCHEMA, True, [], []))
            self.con.close()
        self.con = ledger._db()

    def test_an_interrupted_v6_step_leaves_v5_and_the_next_open_completes_it(self):
        def half(con):
            con.execute(ledger.V6_TABLES[0])
            raise OSError('killed mid-upgrade')
        with patch.object(ledger, '_v6_fill_fees', half), self.assertRaises(OSError):
            ledger._db()
        con = sqlite3.connect(ledger.DB)
        self.assertEqual(dump(con), self.before)
        self.assertFalse(ledger._table(con, 'fill_fees'))
        con.close()
        self.con = ledger._db()
        self.assertEqual((ledger._version(self.con), ledger._table(self.con, 'fill_fees'), ledger._table(self.con, 'fee_links')),
                         (ledger.SCHEMA, True, True))

    def test_a_v6_version_without_its_tables_is_completed(self):
        con = sqlite3.connect(ledger.DB)
        con.execute("UPDATE meta SET value='6' WHERE key='version'")
        con.commit()
        self.assertFalse(ledger._complete(con))
        con.close()
        self.con = ledger._db()
        self.assertEqual((ledger._version(self.con), ledger._complete(self.con)), (ledger.SCHEMA, True))

    def test_v5_code_opens_reads_and_writes_a_v6_file_and_leaves_the_join_alone(self):
        self.con = ledger._db()
        sync_fees(self.con)
        self.con.commit()
        self.attach()
        joined, before = (fill_fee_rows(self.con), link_rows(self.con)), dump6(self.con)
        v3 = stamped(json.loads(GOLDEN.read_text()))

        def v5_complete(con):  # v5's ``_complete`` (develop a4b9be9e), replayed: v5 code is not importable beside v6
            return (ledger._has_account(con) and ledger._table(con, 'alpaca_fees') and ledger._version(con) >= 5 and con.execute(
                "SELECT 1 FROM fills WHERE account IS NULL AND venue IN ('alpaca', 'kalshi') LIMIT 1").fetchone() is None)
        with patch.object(ledger, 'SCHEMA', 5), patch.object(ledger, '_complete', v5_complete), \
                patch.object(ledger, '_v6_fill_fees', lambda con: self.fail('v5 code has no v6 step')):
            con = ledger._db()
            self.assertEqual(json.dumps({'summary': ledger.summary(), 'match': ledger.match(con)}),
                             json.dumps({k: v3[k] for k in ('summary', 'match')}))
            self.strategy.activities.append(dict(self.strategy.activities[-2], id='a12', transaction_time='2026-09-30T14:00:00Z'))
            self.assertEqual(ledger.sync_alpaca(con), 1)
            con.commit()
            con.close()
        self.assertEqual(((fill_fee_rows(self.con), link_rows(self.con)), ledger._version(self.con)), (joined, ledger.SCHEMA))
        after = dump6(self.con)
        self.assertEqual({k: v for k, v in after.items() if k != 'fills'}, {k: v for k, v in before.items() if k != 'fills'})


class FeeJoin(_JoinDesk):
    """``attach_fees``: by order, else by symbol and date; every unmatched activity kept with its reason; nothing in
    ``fills`` or ``alpaca_fees`` changes; a settled pass writes nothing."""

    def setUp(self):
        super().setUp()
        self.assertEqual(sync_fees(self.con)['new'], 9)  # cf1's duplicate row is stored once
        self.con.commit()
        self.sources = dump6(self.con)

    def test_each_fill_names_its_fee_its_basis_and_how_it_matched(self):
        out = self.attach()
        self.assertEqual({k: out[k] for k in ('fills', 'reported', 'estimated', 'none', 'omitted', 'late', 'activities', 'matched',
                                              'unmatched', 'unvalued', 'links', 'record')},
                         {'fills': 11, 'reported': 6, 'estimated': 1, 'none': 4, 'omitted': 0, 'late': 0, 'activities': 9, 'matched': 4,
                          'unmatched': 5, 'unvalued': 1, 'links': 6, 'record': 1})
        rows = fill_fee_rows(self.con)
        view = {i: (r['fee_basis'], r['matched_by'], r['fee_reported'] and round(r['fee_reported'], 6), r['fee_estimated'],
                    r['fee_ids'], r['shared_n'], r['late'], r['attached_at'], r['observed_at']) for i, r in rows.items()}
        spy1 = 0.05 * 6000 / 8404, 0.05 * 2404 / 8404
        probe = 0.01 * 600.5 / 1201.2, 0.01 * 600.7 / 1201.2
        self.assertEqual(view, {
            'a4': ('reported', 'order', 52.5, 0.5 * 84000 * 0.0025, '["cf1"]', 1, 0, T1, SYNCED),
            'a1': ('reported', 'order', round(spy1[0], 6), 0.0, '["fe_spy1"]', 2, 0, T1, SYNCED),
            'a2': ('reported', 'order', round(spy1[1], 6), 0.0, '["fe_spy1"]', 2, 0, T1, SYNCED),
            'a3': ('reported', 'order', 0.03, 0.0, '["fe1"]', 1, 0, T1, SYNCED),
            'a8': ('reported', 'symbol_time', round(probe[0], 6), 0.0, '["fe2"]', 2, 0, T1, SYNCED),
            'a9': ('reported', 'symbol_time', round(probe[1], 6), 0.0, '["fe2"]', 2, 0, T1, SYNCED),
            'a5': ('estimated', None, None, 0.3 * 85000 * 0.0025, None, None, 0, None, None),
            'a6': ('none', None, None, 0.0, None, None, 0, None, None),  # US equities: zero is the fee, not a missing report
            'a7': ('none', None, None, 0.0, None, None, 0, None, None),
            'a10': ('none', None, None, 0.0, None, None, 0, None, None),
            'a11': ('none', None, None, 0.0, None, None, 0, None, None)})
        links = link_rows(self.con)
        self.assertEqual({k: v for k, v in links.items() if '' in v}, {
            'feX': {'': (None, None, "every fill of SPY on 2026-09-29 already carries its order's reported fee")},
            'ghost': {'': (None, None, 'no fill of its order o-ghost in the ledger (yet)')},
            'nofill': {'': (None, None, 'no fill of QQQ on 2026-09-27 in the ledger')},
            'unval': {'': (None, None, 'unvalued (unvalued): its amount could not be established')},
            'blank': {'': (None, None, 'names no order, and no symbol with a readable time')}})
        self.assertEqual(sorted(links['fe_spy1']), ['a1', 'a2'])
        self.assertAlmostEqual(sum(v[0] for v in links['fe_spy1'].values()), 0.05)  # the order's fee, once
        self.assertAlmostEqual(sum(v[0] for v in links['fe2'].values()), 0.01)
        self.assertEqual(dump6(self.con), self.sources)  # fills, alpaca_fees, meta: untouched
        self.assertEqual(outputs(self.con), golden_v7())  # the default readers: byte for byte
        self.assertEqual(self.attach(T2)['written'], 0)  # settled: nothing rewritten, no clock moves
        self.assertEqual(fill_fee_rows(self.con), rows)

    def test_the_reported_fee_reaches_the_fill_record_and_executions_fee_figures(self):
        from lab.marketdata import execution
        from lab.marketdata import fills as record
        self.assertIsNone(self.record_fee('a4'))
        self.assertEqual(self.attach()['record'], 1)  # a4 is the one recorded fill
        self.assertEqual(self.record_fee('a4'), 52.5)
        self.assertEqual(self.attach(T2)['record'], 0)
        rows = record.recent('alpaca', 50, db=self.dir / 'fill_quality.sqlite')
        q = execution.quality('alpaca', rows)
        self.assertEqual((q['fee_actual_bps'], q['fee_basis']), (12.5, {'reported': 1, 'estimated': 0, 'omitted': 0}))
        (self.dir / 'fill_quality.sqlite').unlink()
        self.assertEqual(self.attach(T2)['record'], 0)
        self.assertFalse((self.dir / 'fill_quality.sqlite').exists())  # never created by the join

    def test_served_rows_and_coverage(self):
        self.attach()
        rows = {r['id']: r for r in ledger.fee_fields(ledger.summary()['recent_fills'], self.con)}
        self.assertEqual({k: rows['a4'][k] for k in ledger.FEE_FIELDS},
                         {'fee_estimated': 105.0, 'fee_reported': 52.5, 'fee_basis': 'reported', 'fee_matched_by': 'order',
                          'fee_late': False, 'fee_observed_at': SYNCED})
        self.assertEqual(rows['a4']['fee'], 105.0)  # ``fee`` stays the estimate
        self.assertEqual((rows['a5']['fee_basis'], rows['a5']['fee_reported'], rows['a7']['fee_basis']), ('estimated', None, 'none'))
        self.assertEqual({k: rows['k1'][k] for k in ledger.FEE_FIELDS},
                         {'fee_estimated': None, 'fee_reported': 0.17, 'fee_basis': 'reported', 'fee_matched_by': 'exchange',
                          'fee_late': False, 'fee_observed_at': None})
        cov = ledger.fee_coverage(self.con, limit=3)
        self.assertEqual({k: v for k, v in cov.items() if k != 'unmatched_rows'},
                         {'account': ledger.STRATEGY, 'fills': {'reported': 6, 'estimated': 1, 'none': 4, 'omitted': 0, 'late': 0},
                          'activities': 9, 'matched': 4, 'unmatched': 5, 'unvalued': 1,
                          'fee_replacement': round(52.5 - 105.0 + 0.05 + 0.03 + 0.01, 6), 'as_of': T1})
        self.assertEqual([(r['id'], r['why'][:12]) for r in cov['unmatched_rows']],
                         [('ghost', 'no fill of i'), ('feX', 'every fill o'), ('blank', 'names no ord')])  # newest first, 3 of 5
        # a fill with no pass yet (another fill synced after the join) says its basis from its estimate
        fresh = ledger.fee_fields([{'id': 'new', 'venue': 'alpaca', 'fee': 1.5}, {'id': 'eq', 'venue': 'alpaca', 'fee': 0.0, 'symbol': 'SPY'},
                                   {'id': 'c0', 'venue': 'alpaca', 'fee': 0.0, 'symbol': 'BTC/USD'}, {'id': 'nosym', 'venue': 'alpaca', 'fee': 0.0},
                                   {'id': 'x', 'venue': 'okx', 'fee': 0.2}], self.con)
        self.assertEqual([(r['fee_basis'], r['fee_reported'], r['fee_estimated']) for r in fresh],
                         [('estimated', None, 1.5), ('none', None, 0.0), ('omitted', None, 0.0), ('omitted', None, 0.0), (None, None, None)])

    def test_a_late_fee_attaches_to_its_fill_and_the_row_says_so(self):
        self.attach()
        self.assertEqual(fill_fee_rows(self.con)['a5']['fee_basis'], 'estimated')
        self.strategy.fees.append(cfee('cf2', None, 'BTC/USD', 0.00045, 85000, '2026-09-28'))  # no order: by symbol and date
        self.assertEqual(sync_fees(self.con, now=T2)['new'], 1)
        self.con.commit()
        out = self.attach(T2)
        self.assertEqual((out['written'], out['late'], out['reported'], out['estimated']), (1, 1, 7, 0))
        a5 = fill_fee_rows(self.con)['a5']
        self.assertEqual((a5['fee_basis'], a5['matched_by'], a5['fee_reported'], a5['late'], a5['attached_at'], a5['observed_at']),
                         ('reported', 'symbol_time', 38.25, 1, T2, T2))
        self.assertEqual(ledger.fee_coverage(self.con)['fills']['late'], 1)
        self.assertEqual(ledger.fee_fields([{'id': 'a5', 'venue': 'alpaca', 'fee': 63.75}], self.con)[0]['fee_late'], True)
        self.assertEqual(self.attach('2026-10-01T00:10:00Z')['late'], 1)  # kept for good

    def test_a_fee_waits_for_its_orders_fill_and_the_shares_follow_a_later_fill(self):
        self.attach()
        self.assertIn('', link_rows(self.con)['ghost'])
        self.strategy.activities.append(act('a12', 'QQQ', 'buy', 3, 500, '2026-09-29T15:00:00Z', 'o-ghost'))
        self.strategy.activities.append(act('a13', 'SPY', 'buy', 6, 600, '2026-09-30T15:00:00Z', 'o-spy1'))  # a third fill of o-spy1
        self.strategy.orders['o-ghost'] = {'client_order_id': 'manual-2', 'submitted_at': '2026-09-29T15:00:00Z'}
        self.assertEqual(ledger.sync_alpaca(self.con), 2)
        self.con.commit()
        out = self.attach(T2)
        self.assertEqual((out['unmatched'], out['matched'], out['reported']), (4, 5, 8))
        links = link_rows(self.con)
        self.assertEqual(links['ghost'], {'a12': (0.02, 'order', None)})
        self.assertEqual(sorted(links['fe_spy1']), ['a1', 'a13', 'a2'])  # the order's fee, re-shared as one
        self.assertAlmostEqual(sum(v[0] for v in links['fe_spy1'].values()), 0.05)
        rows = fill_fee_rows(self.con)
        self.assertEqual((rows['a12']['fee_basis'], rows['a12']['late'], rows['a1']['shared_n'], rows['a1']['late']), ('reported', 0, 3, 0))
        self.assertAlmostEqual(rows['a1']['fee_reported'], 0.05 * 6000 / (6000 + 2404 + 3600))

    def test_more_than_a_page_of_fees_is_read_whole_and_charged_once_each(self):
        self.strategy.fees.extend(cash_fee(f'p{i:03d}', 'o-spy2', 0.01, '2026-09-29T10:00:00Z') for i in range(150))
        out = sync_fees(self.con, now=T2)
        self.assertEqual((out['new'], out['pages']), (150, 2))
        self.con.commit()
        self.attach(T2)
        a3 = fill_fee_rows(self.con)['a3']
        self.assertAlmostEqual(a3['fee_reported'], 0.03 + 1.50)
        self.assertEqual((len(json.loads(a3['fee_ids'])), a3['late']), (151, 0))  # a3 was reported before: its sum grew, not its basis
        self.assertEqual(ledger.fee_coverage(self.con)['matched'], 154)

    def test_sync_joins_after_the_fee_read_and_reports_a_dict(self):
        out = ledger.sync()
        self.assertEqual(out['fee_links']['reported'], 6)
        self.assertEqual(sum(v for v in out.values() if isinstance(v, int)), 0)
        with patch.object(ledger, 'attach_fees', side_effect=sqlite3.OperationalError('locked')):
            out = ledger.sync()
        self.assertEqual(out['fee_links'], {'error': 'OperationalError: locked'})
        self.assertIn('attribution_totals', out)  # the later steps still ran



if __name__ == '__main__':
    unittest.main()
