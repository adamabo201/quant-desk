"""Ledger v7 (#3552): every fill, settlement and fee time is stored in one fixed-width UTC form (``ledger.STAMP``), so
the ledger's orderings, comparisons and windows follow the time, not the venue's text.

Each venue's real time text is used: Alpaca ``transaction_time`` (``Z``, 0-9 fractional digits), Kalshi
``created_time``/``settled_time`` (``Z``), Bybit through ccxt (``.000Z``; the recorded fixtures carry ``+00:00``).
Before v7, ``2026-10-01T11:00:00Z`` sorted after ``2026-10-01T11:00:00.5Z`` (``Z`` > ``.``), so FIFO matched the
later lot first. Every ledger here is synthetic, in a temp dir; no network.
"""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from lab.accounting import ledger
from lab.venues import Fill
from tests import fsguard
from tests.accounting.test_ledger_accounts import FakeAlpaca, FakeKalshi, act, kfill
from tests.test_venue_broker import FakeSpotVenue

fsguard.pin_live_paths()  # the fill record (lab.marketdata.fills) keeps the LAB_LIVE_DIR of its first import
ROOT = Path(__file__).resolve().parents[2]
LOOKUP = {'o1': {'client_order_id': 'lab-r1-SPY'}, 'o2': {'client_order_id': 'lab-r2-SPY'}, 'o3': {'client_order_id': 'lab-r3-SPY'}}


def spy_day(t1, t2, t3):
    """Buy 1 SPY at 100 (``t1``), buy 1 at 200 (``t2``, later), sell 1 at 300 (``t3``): FIFO closes the 100 lot."""
    return [act('a1', 'SPY', 'buy', 1, 100, t1, 'o1'), act('a2', 'SPY', 'buy', 1, 200, t2, 'o2'),
            act('a3', 'SPY', 'sell', 1, 300, t3, 'o3')]


class _Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.db = self.dir / 'ledger.sqlite'
        for p in (patch.dict(os.environ, {'LAB_LIVE_DIR': self.tmp.name}), patch.object(ledger, 'DB', self.db),
                  patch.object(ledger, '_probe_orders', return_value=set())):
            p.start()
            self.addCleanup(p.stop)
        observe = patch.object(ledger, 'observe')
        self.observe = observe.start()
        self.addCleanup(observe.stop)

    def fifo(self, con, account=None) -> tuple[list, list]:
        m = ledger.match(con, account)
        return [(t['entry_price'], t['exit_price']) for t in m['closed']], [o['price'] for o in m['open']]


class Stamp(unittest.TestCase):
    def test_each_venues_time_text_becomes_one_fixed_width_utc_form(self):
        cases = {
            '2026-10-01T11:00:00Z': '2026-10-01T11:00:00.000000Z',             # Alpaca, Kalshi: no fraction
            '2026-10-01T11:00:00.5Z': '2026-10-01T11:00:00.500000Z',           # Alpaca: digits as sent
            '2026-10-01T11:00:00.123Z': '2026-10-01T11:00:00.123000Z',         # Bybit through ccxt
            '2026-10-01T11:00:00.123456Z': '2026-10-01T11:00:00.123456Z',
            '2026-10-01T11:00:00.123456789Z': '2026-10-01T11:00:00.123456Z',   # nine digits: truncated, never rounded up
            '2026-10-01T11:00:00+00:00': '2026-10-01T11:00:00.000000Z',        # the Bybit fixtures
            '2026-10-01T07:00:00-04:00': '2026-10-01T11:00:00.000000Z',        # an offset is its UTC time, never read as UTC
            '2026-10-01 11:00:00': '2026-10-01T11:00:00.000000Z',              # naive: UTC
        }
        self.assertEqual({raw: ledger.utc_stamp(raw) for raw in cases}, cases)
        for kept in ('2026-10-01', 'pending', '', None, 3):  # a fee's date stays a date; the rest is never guessed
            self.assertEqual(ledger.utc_stamp(kept), kept)
        stamps = [ledger.utc_stamp(raw) for raw in cases]
        self.assertEqual({len(s) for s in stamps}, {27})
        self.assertEqual(sorted(stamps), sorted(stamps, key=lambda s: datetime.fromisoformat(s)))  # text order is time order


class Insert(_Ledger):
    def test_alpaca_fills_in_one_second_match_in_true_time_order(self):
        # 11:00:00Z is before 11:00:00.5Z; as text it sorted after it, so the sale closed the 200 lot
        con = ledger._db()
        alpaca = FakeAlpaca(spy_day('2026-10-01T11:00:00Z', '2026-10-01T11:00:00.5Z', '2026-10-01T11:00:01.123456789Z'), LOOKUP)
        self.assertEqual(ledger.sync_alpaca(con, api=alpaca), 3)
        con.commit()
        self.assertEqual(dict(con.execute('SELECT id, at FROM fills').fetchall()),
                         {'a1': '2026-10-01T11:00:00.000000Z', 'a2': '2026-10-01T11:00:00.500000Z', 'a3': '2026-10-01T11:00:01.123456Z'})
        self.assertEqual(self.fifo(con), ([(100.0, 300.0)], [200.0]))
        observed = {c.kwargs['fill_id']: c.args[-1] for c in self.observe.call_args_list}
        self.assertEqual(observed['a1'], '2026-10-01T11:00:00Z')  # the mainnet fill record keeps the venue's own text

    def test_bybit_fills_with_z_and_an_offset_in_one_second_match_in_true_time_order(self):
        # .1Z is before .15+00:00; as text it sorted after it ('Z' > '5')
        venue = FakeSpotVenue()
        venue.fill_rows = [Fill(id=f, order_id=f'o{f}', symbol='BTC/USDT', side=side, qty=0.01, price=price, fee=0.0, fee_currency=None,
                                ts=ts, client_id=f'lab-{f}')
                           for f, side, price, ts in (('b1', 'buy', 100.0, '2026-10-24T12:15:01.1Z'),
                                                      ('b2', 'buy', 200.0, '2026-10-24T12:15:01.15+00:00'),
                                                      ('b3', 'sell', 300.0, '2026-10-24T12:15:02.000Z'))]
        with patch('lab.venues.get', return_value=venue):
            con = ledger._db()
            self.assertEqual(ledger.sync_bybit_spot(con), 3)
        con.commit()
        self.assertEqual([r[0] for r in con.execute("SELECT at FROM fills ORDER BY at")],
                         ['2026-10-24T12:15:01.100000Z', '2026-10-24T12:15:01.150000Z', '2026-10-24T12:15:02.000000Z'])
        self.assertEqual(self.fifo(con, ledger.BYBIT_DEMO), ([(100.0, 300.0)], [200.0]))

    def test_kalshi_fills_and_settlements_are_stored_in_the_form(self):
        k = FakeKalshi([kfill('k1', 'KXFED', 'bid', 10, 0.40, 'ko1', '2026-09-26T12:00:03Z', 0.17)],
                       [{'ticker': 'KXFED', 'market_result': 'yes', 'yes_count': 10, 'no_count': 0, 'revenue': 1000,
                         'fee_cost': '0.1700', 'settled_time': '2026-09-27T18:00:00Z'}])
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k):
            con = ledger._db()
            self.assertEqual(ledger.sync_kalshi(con), 1)
            ledger.sync_kalshi_settlements(con, k)
        con.commit()
        self.assertEqual(con.execute('SELECT at FROM fills').fetchone()[0], '2026-09-26T12:00:03.000000Z')
        self.assertEqual(con.execute('SELECT settled_at FROM settlements').fetchone()[0], '2026-09-27T18:00:00.000000Z')
        self.assertEqual(ledger._meta(con, ledger.SETTLE_SINCE), '2026-09-27T18:00:00.000000Z')
        self.assertEqual([(t['closed_at'], t['exit']) for t in ledger.match(con)['closed']], [('2026-09-27T18:00:00.000000Z', 'settlement')])


class Window(_Ledger):
    def test_a_window_reads_a_fill_by_its_utc_time_at_the_boundary_and_across_an_offset(self):
        # 07:00-04:00 is 11:00Z, inside a window from 10:30Z; stored as text it fell before the window's second
        con = ledger._db()
        alpaca = FakeAlpaca([act('a1', 'SPY', 'buy', 1, 100, '2026-10-01T07:00:00-04:00', 'o1'),
                             act('a2', 'SPY', 'buy', 1, 100, '2026-10-01T10:29:59.999999Z', 'o2'),
                             act('a3', 'SPY', 'sell', 1, 100, '2026-10-01T10:30:00Z', 'o3')], LOOKUP)
        ledger.sync_alpaca(con, api=alpaca)
        con.commit()
        con.close()
        self.assertEqual([r['id'] for r in ledger.sleeve_fills('2026-10-01T10:30:00Z')], ['a3', 'a1'])  # from the boundary on


class Migration(_Ledger):
    """The v7 step on a file a pre-v7 writer filled: the times only, once, ids, rowids and every other value kept."""
    RAW = {'fills': {'a1': '2026-10-01T11:00:00Z', 'a2': '2026-10-01T11:00:00.5Z', 'a3': '2026-10-01T11:00:01.123456789Z',
                     'k1': '2026-09-26T12:00:03Z', 'b1': '2026-10-24T12:15:01+00:00', 'x1': 'pending'},
           'settlements': {'KXFED': '2026-09-27T18:00:00Z'},
           'alpaca_fees': {'fe1': '2026-10-01T11:00:01.5Z', 'fe2': '2026-10-01'}}
    STAMPED = {'fills': {'a1': '2026-10-01T11:00:00.000000Z', 'a2': '2026-10-01T11:00:00.500000Z',
                         'a3': '2026-10-01T11:00:01.123456Z', 'k1': '2026-09-26T12:00:03.000000Z',
                         'b1': '2026-10-24T12:15:01.000000Z', 'x1': 'pending'},       # an unreadable time is kept as it is
               'settlements': {'KXFED': '2026-09-27T18:00:00.000000Z'},
               'alpaca_fees': {'fe1': '2026-10-01T11:00:01.500000Z', 'fe2': '2026-10-01'}}  # a date stays a date

    def setUp(self):
        super().setUp()
        con = ledger._db()  # the current schema, then the rows a v6 writer stored, and v6's version
        con.close()
        con = sqlite3.connect(self.db)
        for fid, venue, side, price in (('a1', 'alpaca', 'buy', 100), ('a2', 'alpaca', 'buy', 200), ('a3', 'alpaca', 'sell', 300),
                                        ('k1', 'kalshi', 'buy', 0.4), ('b1', 'bybit', 'buy', 100), ('x1', 'alpaca', 'buy', 50)):
            con.execute('INSERT INTO fills(id, venue, symbol, side, qty, price, fee, at, order_id, tag, account) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                        (fid, venue, 'KXFED' if venue == 'kalshi' else 'QQQ' if fid == 'x1' else 'SPY', side, 1.0, price, 0.0,
                         self.RAW['fills'][fid], f'o-{fid}', 'strategy', ledger.LEGACY.get(venue, ledger.BYBIT_DEMO)))
        con.execute("INSERT INTO settlements VALUES('kalshi', 'KXFED', ?, 'yes', 1.0, 1, 0, 1.0, 0.17, '{}')", (self.RAW['settlements']['KXFED'],))
        for fid, at in self.RAW['alpaca_fees'].items():
            con.execute('INSERT INTO alpaca_fees VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (ledger.STRATEGY, fid, 'FEE', 'o-a3', 'SPY', None, None, -0.01, 0.01, 'cash', at, '2026-10-01T11:05:00Z', '{}'))
        con.execute("UPDATE meta SET value='6' WHERE key='version'")
        con.commit()
        self.before = self.dump(con)
        con.close()
        ledger._READY.clear()  # a new process: the file is checked again

    def dump(self, con) -> dict:
        out = {t: sorted(tuple(r) for r in con.execute(f'SELECT rowid, * FROM {t}')) for t in ('fills', 'settlements', 'alpaca_fees')}
        return out | {t: sorted(tuple(r) for r in con.execute(f'SELECT * FROM {t}')) for t in ('order_tags', 'meta')}

    def times(self, con) -> dict:
        return {t: dict(con.execute(f'SELECT {key}, {col} FROM {t}').fetchall())
                for (t, col), key in zip(ledger.STAMPED, ('id', 'ticker', 'id'))}

    def expected(self) -> dict:
        """``before`` with only the stamped times rewritten, and the version moved to v7."""
        out = dict(self.before)
        con = sqlite3.connect(self.db)
        for (t, col), key in zip(ledger.STAMPED, ('id', 'ticker', 'id')):
            names = ['rowid'] + [r[1] for r in con.execute(f'PRAGMA table_info({t})')]
            i, k = names.index(col), names.index(key)
            out[t] = sorted((*r[:i], self.STAMPED[t][r[k]], *r[i + 1:]) for r in self.before[t])
        con.close()
        out['meta'] = sorted((k, str(ledger.SCHEMA) if k == 'version' else v) for k, v in self.before['meta'])
        return out

    def test_an_old_files_times_are_rewritten_once_and_nothing_else_changes(self):
        con = sqlite3.connect(self.db)
        self.assertFalse(ledger._complete(con))
        con.close()
        con = ledger._db()
        self.assertEqual(self.times(con), self.STAMPED)
        self.assertEqual(self.dump(con), self.expected())  # ids, rowids and every other value kept
        self.assertEqual(self.fifo(con, ledger.STRATEGY), ([(100.0, 300.0)], [200.0, 50.0]))
        con.close()
        ledger._READY.clear()
        with patch.object(ledger, '_v7_stamps', side_effect=AssertionError('a second run rewrote the file')):
            con = ledger._db()  # a restart: complete, nothing to do
        self.assertEqual(self.dump(con), self.expected())
        con.close()

    def test_the_first_start_logs_the_rows_rewritten_per_table_and_a_second_start_logs_nothing(self):
        # #3634: a shift in trip pairing on the first start (two same-symbol fills in one second) is visible, not silent
        with self.assertLogs('lab.accounting.ledger', 'WARNING') as logs:
            ledger._db().close()
        self.assertEqual(logs.output, ['WARNING:lab.accounting.ledger:ledger v7: times rewritten to the stored form, '
                                       'rows per table: fills=5, settlements=1, alpaca_fees=1'])
        ledger._READY.clear()
        with self.assertNoLogs('lab.accounting.ledger'):
            ledger._db().close()

    def test_a_file_read_before_its_upgrade_still_matches_in_true_time_order(self):
        ro = sqlite3.connect(f'file:{self.db}?mode=ro', uri=True)
        ro.row_factory = sqlite3.Row
        self.assertEqual(self.fifo(ro, ledger.STRATEGY), ([(100.0, 300.0)], [200.0, 50.0]))  # before v7: the 200 lot closed
        ro.close()

    def test_a_row_a_pre_v7_writer_stores_after_a_rollback_is_rewritten_on_the_next_open(self):
        ledger._db().close()
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO fills(id, venue, symbol, side, qty, price, fee, at, order_id, tag, account) "
                    "VALUES('a4', 'alpaca', 'SPY', 'sell', 1, 310, 0, '2026-10-01T11:00:02Z', 'o-a4', 'strategy', 'alpaca:strategy')")
        con.commit()
        con.close()
        ledger._READY.clear()
        con = ledger._db()
        self.assertEqual(con.execute("SELECT at FROM fills WHERE id='a4'").fetchone()[0], '2026-10-01T11:00:02.000000Z')
        con.close()

    def test_two_processes_opening_the_old_file_at_once_upgrade_it_once(self):
        # DESK_PROCESS=split: the trader and the web process start together; the second waits for the first's lock
        code = 'from lab.accounting import ledger; ledger._db().close()'
        env = {**os.environ, 'LAB_LIVE_DIR': str(self.dir)}
        procs = [subprocess.Popen([sys.executable, '-c', code], cwd=ROOT, env=env, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        for p in procs:
            _, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
        con = sqlite3.connect(self.db)
        self.assertEqual(self.dump(con), self.expected())
        self.assertTrue(ledger._complete(con))
        con.close()


if __name__ == '__main__':
    unittest.main()
