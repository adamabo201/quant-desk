"""The per-venue slippage table read from the fill record (issue #24): known answers on a synthetic record, and proof
that reading never writes it. The mid-age caps (critique round 1, rank 18, BB-17): a fill measured against a stale
mainnet mid is left out of the statistics and counted, on synthetic rows and on the production fills of 2026-10-07.

The record is built here with the writer's own schema and raw inserts, so every figure is set by the test and the
expected values below are worked by hand, not taken from the code under test. No network."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab import marketdata as md
from lab.marketdata import execution, fills
from tests.test_v2_payloads import NO_KEYS

ROOT = Path(__file__).resolve().parents[1]
COLS = 'venue, env, symbol, side, price, ts, mid_source, mid_ts, slippage, slippage_bp, recorded_at'


def stamp(day: int, sec: float = 0.0, month: int = 10) -> str:
    """An ISO fill time like the writer stores (UTC, milliseconds, Z)."""
    base = datetime(2026, month, day, 12, 0, 0, tzinfo=timezone.utc).timestamp() + sec
    return datetime.fromtimestamp(base, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def put(con, venue, ts, bp, source='quote', mid_ts=None, symbol='BTC/USDT'):
    """One fill. ``bp`` None is a fill whose mid could not be read (no slippage)."""
    con.execute(f'INSERT INTO fills({COLS}) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (venue, 'demo', symbol, 'buy', 100.0, ts, source if bp is not None else 'unavailable', mid_ts,
                 None if bp is None else bp / 100, bp, ts))


def build(db: Path) -> None:
    """Five venues, each a different case (worked answers in ``Known``)."""
    con = fills.connect(db)
    # okx: ten measured fills from quotes (read after the fill) and 1-minute bars (start before it), plus one fill
    # whose mid was unavailable (no slippage, no mid time)
    bps = [-4, -2, 0, 1, 2, 3, 5, 6, 8, 20]
    offsets = [0.5, 1, -2, 2, 4, -6, -30, 30, 45, -60]   # mid time minus fill time, seconds
    for i, (bp, off) in enumerate(zip(bps, offsets)):
        ts = stamp(1, i * 10)
        put(con, 'okx', ts, bp, 'bar_1m' if abs(off) >= 30 else 'quote', stamp(1, i * 10 + off))
    put(con, 'okx', stamp(1, 200), None)
    # bybit: measured, but the rows carry no mid time (a record from before mid_ts was filled)
    for i, bp in enumerate([1.5, -0.5, 3.0]):
        put(con, 'bybit', stamp(2, i), bp, 'bar_1m', None)
    # kalshi: two fills, neither measured: a venue with rows and no statistics
    put(con, 'kalshi', stamp(3, 0), None)
    put(con, 'kalshi', stamp(3, 1), None)
    # alpaca: measured against a mid the caller gave, which is stamped with the fill's own time
    for i, bp in enumerate([-3.0, 7.0]):
        ts = stamp(4, i)
        put(con, 'alpaca', ts, bp, 'given', ts)
    con.commit()
    con.close()


class Known(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / 'fill_quality.sqlite'
        build(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def table(self, **kw):
        return {r['venue']: r for r in fills.slippage_table(self.db, **kw)}

    def test_each_venue_has_the_worked_answers(self):
        t = self.table()
        self.assertEqual(list(t), ['alpaca', 'bybit', 'kalshi', 'okx'])
        # sorted bp -4 -2 0 1 2 3 5 6 8 20: median (2+3)/2, mean 39/10, sorted |bp| 0 1 2 2 3 4 5 6 8 20 -> p90 is the 9th
        # (gap's rule); |mid time - fill time| 0.5 1 2 2 4 6 30 30 45 60 -> median (4+6)/2
        okx = t['okx']
        self.assertEqual((okx['fills'], okx['n'], okx['coverage'], okx['stale_mid']), (11, 10, 0.909, 0))  # 60 s at most
        self.assertEqual((okx['median_bp'], okx['mean_bp'], okx['p90_abs_bp']), (2.5, 3.9, 8))
        self.assertEqual((okx['median_mid_age_s'], okx['mid_age_n']), (5.0, 10))
        self.assertAlmostEqual(okx['median_price'], 0.025)

    def test_a_venue_without_mid_times_has_slippage_and_no_age(self):
        b = self.table()['bybit']
        self.assertEqual((b['fills'], b['n'], b['coverage']), (3, 3, 1.0))
        self.assertEqual((b['median_bp'], b['mean_bp'], b['p90_abs_bp']), (1.5, 1.33, 3.0))
        self.assertIsNone(b['median_mid_age_s'])
        self.assertEqual(b['mid_age_n'], 0)

    def test_a_venue_with_no_measured_fill_has_counts_and_no_statistics(self):
        k = self.table()['kalshi']
        self.assertEqual((k['fills'], k['n'], k['coverage']), (2, 0, 0.0))
        for key in ('median_bp', 'mean_bp', 'p90_abs_bp', 'median_price', 'median_mid_age_s'):
            self.assertIsNone(k[key], key)

    def test_a_given_mid_has_no_age_because_it_is_stamped_with_the_fill_time(self):
        a = self.table()['alpaca']
        # sorted |bp| 3 7: gap's p90 index is round(0.9 * 2) - 1 = 1, the larger
        self.assertEqual((a['n'], a['median_bp'], a['mean_bp'], a['p90_abs_bp']), (2, 2.0, 2.0, 7.0))
        self.assertIsNone(a['median_mid_age_s'])
        self.assertEqual(a['mid_age_n'], 0)

    def test_a_requested_venue_with_no_rows_is_listed_empty(self):
        t = self.table(venues=['binance', 'okx'])
        e = t['binance']
        self.assertEqual((e['fills'], e['n']), (0, 0))
        for key in ('coverage', 'median_bp', 'mean_bp', 'p90_abs_bp', 'median_price', 'median_mid_age_s'):
            self.assertIsNone(e[key], key)
        self.assertEqual(t['okx']['n'], 10)          # asking for a venue that has rows changes nothing
        self.assertNotIn('binance', self.table())    # and an unrequested empty venue is not invented

    def test_the_statistics_are_gaps(self):
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute("SELECT * FROM fills WHERE venue='okx'")]
        con.close()
        g = fills.gap(rows)
        okx = self.table()['okx']
        self.assertEqual((okx['median_bp'], okx['mean_bp'], okx['p90_abs_bp'], okx['coverage']),
                         (g['median_bp'], g['mean_bp'], g['p90_abs_bp'], g['coverage']))


class Since(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'fill_quality.sqlite'
        con = fills.connect(self.db)
        put(con, 'okx', '2026-09-30T23:59:59.999Z', 10)
        put(con, 'okx', '2026-10-10T00:00:00.000Z', 2)
        put(con, 'okx', '2026-10-11T08:00:00.000Z', 4)
        put(con, 'bybit', '2026-09-27T08:00:00.000Z', 9)       # only before the window
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_since_keeps_fills_at_or_after_it_and_drops_a_venue_with_none(self):
        t = {r['venue']: r for r in fills.slippage_table(self.db, since='2026-10-10')}
        self.assertEqual(list(t), ['okx'])
        self.assertEqual((t['okx']['fills'], t['okx']['n'], t['okx']['median_bp']), (2, 2, 3.0))
        self.assertEqual(len(fills.slippage_table(self.db)), 2)                     # no since: everything
        self.assertEqual([r['venue'] for r in fills.slippage_table(self.db, since='2026-10-10', venues=['bybit'])],
                         ['bybit', 'okx'])                                          # a requested one stays, empty

    def test_since_takes_iso_time_and_epoch_seconds_and_rejects_nonsense(self):
        epoch = int(datetime(2026, 10, 11, tzinfo=timezone.utc).timestamp())
        for since in ('2026-10-11T00:00:00Z', epoch, str(epoch), epoch * 1000):
            t = fills.slippage_table(self.db, since=since)
            self.assertEqual([(r['venue'], r['n']) for r in t], [('okx', 1)], since)
        with self.assertRaises(ValueError):
            fills.slippage_table(self.db, since='last tuesday')


class ReadOnly(unittest.TestCase):
    """Reading changes nothing: not a byte of the file, not its mtime, no journal beside it, no migration."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def fingerprint(db: Path):
        return hashlib.sha256(db.read_bytes()).hexdigest(), os.stat(db).st_mtime_ns

    def test_a_read_leaves_the_file_and_its_directory_untouched(self):
        db = self.dir / 'fill_quality.sqlite'
        build(db)
        before, names = self.fingerprint(db), sorted(os.listdir(self.dir))
        fills.slippage_table(db)
        fills.slippage_table(db, since='2026-10-02')
        self.assertEqual(self.fingerprint(db), before)
        self.assertEqual(sorted(os.listdir(self.dir)), names)

    def test_the_connection_refuses_every_write(self):
        db = self.dir / 'fill_quality.sqlite'
        build(db)
        con = fills._open_readonly(db)
        try:
            for sql in (f"INSERT INTO fills({COLS}) VALUES('x','demo','s','buy',1,'t','quote',NULL,NULL,NULL,'t')",
                        "DELETE FROM fills", "UPDATE fills SET venue='x'", "DROP TABLE fills",
                        "ALTER TABLE fills ADD COLUMN z TEXT", "CREATE INDEX z ON fills(venue)"):
                with self.assertRaises(sqlite3.OperationalError, msg=sql):
                    con.execute(sql)
        finally:
            con.close()
        self.assertEqual(sqlite3.connect(db).execute('SELECT COUNT(*) FROM fills').fetchone()[0], 18)

    def test_a_record_from_before_the_later_columns_is_read_without_migrating_it(self):
        db = self.dir / 'fill_quality.sqlite'
        con = sqlite3.connect(db)
        con.execute('''CREATE TABLE fills(
            id INTEGER PRIMARY KEY, venue TEXT NOT NULL, env TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
            price REAL NOT NULL, qty REAL NOT NULL, ts TEXT NOT NULL, fill_id TEXT, fee REAL,
            ref_venue TEXT, ref_symbol TEXT, mid REAL, bid REAL, ask REAL, mid_source TEXT, mid_ts TEXT,
            slippage REAL, slippage_bp REAL, recorded_at TEXT NOT NULL, error TEXT, UNIQUE(venue, env, fill_id))''')
        con.execute("INSERT INTO fills(venue, env, symbol, side, price, qty, ts, mid_source, mid_ts, slippage, slippage_bp,"
                    " recorded_at) VALUES('okx','demo','BTC','buy',100,1,'2026-10-01T12:00:00.000Z','quote',"
                    "'2026-10-01T12:00:03.000Z',0.02,2.0,'2026-10-01T12:00:03.000Z')")
        con.commit()
        con.close()
        before = self.fingerprint(db)
        t = fills.slippage_table(db)
        self.assertEqual((t[0]['venue'], t[0]['n'], t[0]['median_bp'], t[0]['median_mid_age_s']), ('okx', 1, 2.0, 3.0))
        self.assertEqual(self.fingerprint(db), before)
        cols = [r[1] for r in sqlite3.connect(db).execute('PRAGMA table_info(fills)')]
        self.assertNotIn('alpha', cols)
        self.assertTrue(next(r for r in sqlite3.connect(db).execute('PRAGMA table_info(fills)') if r[1] == 'qty')[3])

    def test_a_missing_record_raises_and_creates_nothing(self):
        db = self.dir / 'nope' / 'fill_quality.sqlite'
        with self.assertRaises(FileNotFoundError):
            fills.slippage_table(db)
        self.assertFalse(db.parent.exists())
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_path_with_uri_characters_is_opened_as_a_path(self):
        d = self.dir / 'a b#c?d%20e'
        d.mkdir()
        db = d / 'fill_quality.sqlite'
        build(db)
        self.assertEqual([r['venue'] for r in fills.slippage_table(db)], ['alpaca', 'bybit', 'kalshi', 'okx'])
        self.assertEqual(os.listdir(self.dir), ['a b#c?d%20e'])

    def test_a_file_that_is_not_a_fill_record_raises_a_sqlite_error(self):
        db = self.dir / 'junk.sqlite'
        db.write_bytes(b'not a database' * 20)
        with self.assertRaises(sqlite3.DatabaseError):
            fills.slippage_table(db)


class Markdown(unittest.TestCase):
    def test_renders_rows_with_dashes_for_what_is_missing(self):
        table = [{'venue': 'okx', 'fills': 11, 'n': 10, 'stale_mid': 1, 'coverage': 0.909, 'median_bp': 2.5, 'p90_abs_bp': 8.0,
                  'mean_bp': 3.9, 'median_mid_age_s': 5.0},
                 {'venue': 'kalshi', 'fills': 2, 'n': 0, 'stale_mid': 0, 'coverage': 0.0, 'median_bp': None, 'p90_abs_bp': None,
                  'mean_bp': None, 'median_mid_age_s': None},
                 {'venue': 'binance', 'fills': 0, 'n': 0, 'stale_mid': 0, 'coverage': None, 'median_bp': None, 'p90_abs_bp': None,
                  'mean_bp': None, 'median_mid_age_s': None}]
        lines = fills.slippage_markdown(table, since='2026-10-10').splitlines()
        self.assertEqual(lines[:5], [
            '| venue | fills | n measured | stale mid | coverage | median bp | p90 abs bp | mean bp | median mid age s |',
            '|---|---:|---:|---:|---:|---:|---:|---:|---:|',
            '| okx | 11 | 10 | 1 | 91% | 2.50 | 8.00 | 3.90 | 5.0 |',
            '| kalshi | 2 | 0 | 0 | 0% | — | — | — | — |',
            '| binance | 0 | 0 | 0 | — | — | — | — | — |'])
        self.assertEqual(lines[5], '')
        self.assertIn('positive means the fill was worse', lines[6])
        self.assertIn('counts as stale mid, not in n', lines[6])
        self.assertIn('(quote 120 s, bar_1m 90 s)', lines[6])
        self.assertIn('Fills since 2026-10-10T00:00:00.000Z.', lines[6])

    def test_an_empty_table_still_renders_a_header_and_a_row(self):
        lines = fills.slippage_markdown([]).splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[2], '| — | — | — | — | — | — | — | — | — |')
        self.assertNotIn('Fills since', lines[4])


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / 'fill_quality.sqlite'
        build(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fills.main(['slippage-table', *args])
        return rc, out.getvalue(), err.getvalue()

    def test_prints_markdown_by_default_and_json_on_request(self):
        rc, out, _ = self.run_cli('--db', str(self.db))
        self.assertEqual(rc, 0)
        self.assertIn('| okx | 11 | 10 | 0 | 91% | 2.50 | 8.00 | 3.90 | 5.0 |', out)
        self.assertIn('| kalshi | 2 | 0 | 0 | 0% | — | — | — | — |', out)
        rc, out, _ = self.run_cli('--db', str(self.db), '--json', '--since', '2026-10-02', '--venue', 'binance')
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), fills.slippage_table(self.db, since='2026-10-02', venues=['binance']))
        self.assertEqual([r['venue'] for r in json.loads(out)], ['alpaca', 'binance', 'bybit', 'kalshi'])

    def test_a_missing_record_or_bad_since_exits_2_and_writes_nothing(self):
        rc, out, err = self.run_cli('--db', str(self.dir / 'missing.sqlite'))
        self.assertEqual((rc, out), (2, ''))
        self.assertIn('no fill record', err)
        rc, out, err = self.run_cli('--db', str(self.db), '--since', 'soon')
        self.assertEqual((rc, out), (2, ''))
        self.assertIn('unreadable since', err)
        self.assertEqual(sorted(os.listdir(self.dir)), ['fill_quality.sqlite'])

    def test_the_module_runs_as_a_command_and_leaves_the_record_alone(self):
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        env = {**os.environ, 'LAB_LIVE_DIR': str(self.dir)}          # the default path is this temp record, never data/live
        p = subprocess.run([sys.executable, '-m', 'lab.marketdata.fills', 'slippage-table', '--since', '2026-10-01'],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('| okx | 11 | 10 | 0 | 91% | 2.50 | 8.00 | 3.90 | 5.0 |', p.stdout)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), before)
        self.assertEqual(sorted(os.listdir(self.dir)), ['fill_quality.sqlite'])


# ------------------------------------------------------------------ mid age (critique round 1, rank 18, BB-17)

ROW_COLS = ('venue', 'env', 'symbol', 'side', 'price', 'ts', 'fill_id', 'ref_venue', 'mid', 'mid_source', 'mid_ts', 'slippage',
            'slippage_bp', 'recorded_at')


def ms(stamp: str) -> int:
    return md.parse_ms(stamp)


def put_fill(con, venue, fill_id, side, price, ts, mid, source, mid_ts, recorded_at=None, symbol='X', ref_venue=None):
    """One fill as record_fill stores it: the slippage from the writer's own formula, ``ts`` and ``recorded_at`` as ISO."""
    slip, bp = fills.slippage(side, price, mid) if mid is not None else (None, None)
    row = (venue, 'demo', symbol, side, price, ts, fill_id, ref_venue or venue, mid, source if mid is not None else 'unavailable',
           mid_ts, slip, bp, recorded_at or ts)
    con.execute(f'INSERT INTO fills({", ".join(ROW_COLS)}) VALUES({", ".join("?" * len(ROW_COLS))})', row)


# Production, 2026-10-07 (desk.ledger.recent_fills read through the dev proxy on 2026-10-07 23:28 IL): the two
# KXCPI-26SEP-T0.5 demo fills, measured against Kalshi production quotes whose stored mid_ts is the market's
# ``updated_time`` (2026-04-09T09:44:04.616Z on both), and the Alpaca paper fills of that day. The payload does not
# serve ``recorded_at``; a ``quote`` mid is read at most FRESH_S after its fill (mainnet_mid), so the Kalshi rows take
# that bound, the latest the read can have been.
KALSHI_META = '2026-04-09T09:44:04.616Z'
TODAY_KALSHI = (('k-0557', 'sell', 0.5, '2026-10-07T16:57:12.253Z', 0.49), ('k-0551', 'buy', 0.5, '2026-10-07T05:51:22.020Z', 0.54))
TODAY_ALPACA = (('a-spy-1', 'SPY', 'sell', 774.85, '2026-10-07T15:31:21.174Z', 774.9425, 'bar_1m', '2026-10-07T15:31:00Z'),
                ('a-spy-2', 'SPY', 'buy', 774.92, '2026-10-07T15:31:17.168Z', 774.9425, 'bar_1m', '2026-10-07T15:31:00Z'),
                ('a-spy-3', 'SPY', 'sell', 774.53, '2026-10-07T14:00:56.469Z', 774.6624999999999, 'bar_1m', '2026-10-07T14:00:00Z'),
                ('a-btc-1', 'BTC/USD', 'sell', 83668.49, '2026-10-07T12:00:40.468Z', 83606.3665, 'quote', '2026-10-07T12:01:40.905Z'),
                ('a-btc-2', 'BTC/USD', 'sell', 83673.77, '2026-10-07T12:00:40.468Z', 83606.3665, 'quote', '2026-10-07T12:01:40.905Z'),
                ('a-btc-3', 'BTC/USD', 'buy', 83701.642, '2026-10-07T12:00:37.276Z', 83606.3665, 'quote', '2026-10-07T12:01:40.905Z'))


class _Db(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'fill_quality.sqlite'
        self.con = fills.connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def commit(self):
        self.con.commit()

    def table(self):
        return {r['venue']: r for r in fills.slippage_table(self.db)}

    def served(self, venue, *ids):
        return {r['id']: r for r in execution.fill_fields([{'id': i, 'venue': venue} for i in ids], db=self.db)}

    def today(self):
        for fid, side, price, ts, mid in TODAY_KALSHI:
            put_fill(self.con, 'kalshi', fid, side, price, ts, mid, 'quote', KALSHI_META, md.iso(ms(ts) + fills.FRESH_S * 1000),
                     symbol='KXCPI-26SEP-T0.5')
        for fid, symbol, side, price, ts, mid, source, mid_ts in TODAY_ALPACA:
            put_fill(self.con, 'alpaca', fid, side, price, ts, mid, source, mid_ts, symbol=symbol)
        self.commit()


class TodaysRecords(_Db):
    def test_the_kalshi_cpi_mids_were_read_live_so_their_age_is_from_the_read_not_kalshis_metadata_time(self):
        """Both fills carry the same ``updated_time`` while the mid moved from 0.54 to 0.49 between them: that time is
        Kalshi's market metadata, not the quote's (docs/product/ui-spec.md, #213). The mids were read within FRESH_S of each
        fill, so they keep their slippage; before this change their age read as about 181 days."""
        self.today()
        k = self.table()['kalshi']
        self.assertEqual((k['fills'], k['n'], k['stale_mid'], k['mid_age_n']), (2, 2, 0, 2))
        self.assertEqual(k['median_mid_age_s'], 90.0)
        self.assertAlmostEqual(k['median_price'], -0.025)  # (-1¢ + -4¢) / 2
        served = self.served('kalshi', 'k-0557', 'k-0551')
        self.assertEqual([(r['slip_c'], r['slip_bps'], r['mid_age_s'], r['mid_stale'], r['mainnet_mid']) for r in served.values()],
                         [(-1.0, None, 90.0, False, 0.49), (-4.0, None, 90.0, False, 0.54)])
        self.assertEqual([r['mid_at'] for r in served.values()], ['2026-10-07T16:58:42.253Z', '2026-10-07T05:52:52.020Z'])

    def test_the_alpaca_rows_with_mids_from_the_same_minute_are_unchanged(self):
        self.today()
        a = self.table()['alpaca']
        # slippage bp 1.19 -0.29 1.71 -7.43 -8.06 11.40 (the served values): median (-0.29 + 1.19) / 2, mean -1.48 / 6,
        # sorted |bp| 0.29 1.19 1.71 7.43 8.06 11.40 -> gap's p90 is the 5th; mid ages 21.2 17.2 56.5 60.4 60.4 63.6
        self.assertEqual((a['fills'], a['n'], a['stale_mid'], a['coverage']), (6, 6, 0, 1.0))
        self.assertEqual((a['median_bp'], a['mean_bp'], a['p90_abs_bp']), (0.45, -0.25, 8.06))
        self.assertEqual((a['median_mid_age_s'], a['mid_age_n']), (58.5, 6))
        served = self.served('alpaca', *(r[0] for r in TODAY_ALPACA))
        self.assertEqual([served[r[0]]['slip_bps'] for r in TODAY_ALPACA], [1.19, -0.29, 1.71, -7.43, -8.06, 11.4])
        self.assertEqual([served[r[0]]['mid_at'] for r in TODAY_ALPACA], [r[7] for r in TODAY_ALPACA])  # as stored
        self.assertEqual([served[r[0]]['mid_age_s'] for r in TODAY_ALPACA], [21.2, 17.2, 56.5, 60.4, 60.4, 63.6])
        self.assertFalse(any(served[r[0]]['mid_stale'] for r in TODAY_ALPACA))

    def test_a_kalshi_quote_read_beyond_120s_is_stale_and_the_venue_n_falls_by_the_excluded_count(self):
        self.today()
        base = {v['id']: v for v in self.venues()}['kalshi']['quality']
        self.assertEqual((base['n'], base['stale_mid'], base['median_slip_c']), (2, 0, -2.5))
        t = ms('2026-10-07T18:00:00.000Z')
        put_fill(self.con, 'kalshi', 'k-late-1', 'buy', 0.5, md.iso(t), 0.3, 'quote', KALSHI_META, md.iso(t + 121_000))
        put_fill(self.con, 'kalshi', 'k-late-2', 'buy', 0.5, md.iso(t + 1000), 0.3, 'quote', md.iso(t + 201_000), md.iso(t + 1500))
        put_fill(self.con, 'kalshi', 'k-ok', 'buy', 0.5, md.iso(t + 2000), 0.49, 'quote', md.iso(t + 122_000), md.iso(t + 2000))
        self.commit()
        q = {v['id']: v for v in self.venues()}['kalshi']['quality']
        self.assertEqual((q['fills'], q['n'], q['stale_mid']), (5, 3, 2))   # 3 fresh of 5; the two at 121 s and 200 s are out
        self.assertEqual(q['median_slip_c'], -1.0)                          # -4, -1, +1: the 20¢ "slippage" is not in it
        self.assertEqual(q['series'][-1], ['2026-10-07T18:00:02.000Z', -1.0])
        self.assertEqual(len(q['series']), 3)
        k = self.table()['kalshi']
        self.assertEqual((k['fills'], k['n'], k['stale_mid']), (5, 3, 2))
        late = self.served('kalshi', 'k-late-1', 'k-late-2', 'k-ok')
        self.assertEqual({i: (r['slip_c'], r['slip_bps'], r['mid_age_s'], r['mid_stale']) for i, r in late.items()},
                         {'k-late-1': (None, None, 121.0, True), 'k-late-2': (None, None, 200.0, True), 'k-ok': (1.0, None, 120.0, False)})
        # A stale mid is not the mainnet mid at the fill: served like a mid in other units (null, with the reason in
        # mid_error, which the Execution table already titles its "—" with), while its time and age stay served.
        self.assertEqual({i: (r['mainnet_mid'], r.get('mid_error')) for i, r in late.items()},
                         {'k-late-1': (None, 'mainnet mid 121 s from the fill, over its 120 s cap: no slippage against a stale mid'),
                          'k-late-2': (None, 'mainnet mid 200 s from the fill, over its 120 s cap: no slippage against a stale mid'),
                          'k-ok': (0.49, None)})
        self.assertEqual(late['k-late-1']['mid_at'], md.iso(t + 121_000))

    def venues(self):
        # No venue keys or order switches, as tests/test_v2_payloads.py does it; LAB_LIVE_DIR (tests/fsguard.py) stays.
        live_dir = os.environ.get('LAB_LIVE_DIR')
        with patch.dict(os.environ):
            for k in NO_KEYS:
                os.environ.pop(k, None)
            self.assertEqual(os.environ.get('LAB_LIVE_DIR'), live_dir)
            return execution.venues({'okx': {'orders_24h': 0}, 'bybit': {'orders_24h': 0}}, db=self.db, today=date(2026, 10, 8))


class StaleMids(_Db):
    def setUp(self):
        super().setUp()
        t = ms('2026-10-08T12:00:00.000Z')
        self.t = t
        rows = [('fresh', 1, 'quote', t + 500), ('cap', 2, 'quote', t - 120_000), ('old', 50, 'quote', t - 121_000),
                ('after', -40, 'quote', t + 130_000), ('bar-cap', 3, 'bar_1m', t - 90_000), ('bar-old', 30, 'bar_1m', t - 91_000),
                ('given', 4, 'given', t)]
        for i, (fid, bp, source, mid_at) in enumerate(rows):
            ts = md.iso(t + i)
            put_fill(self.con, 'okx', fid, 'buy', 100 + bp / 100, ts, 100.0, source, ts if source == 'given' else md.iso(mid_at + i))
        put_fill(self.con, 'okx', 'none', 'buy', 100.0, md.iso(t + 10), None, None, None)
        self.commit()

    def test_a_mid_beyond_its_cap_either_side_of_the_fill_is_left_out_and_counted(self):
        o = self.table()['okx']
        # kept: 1 (0.5 s), 2 (quote at its 120 s cap), 3 (bar at its 90 s cap), 4 (given: no age); stale: 121 s and 130 s
        # quotes, a 91 s bar. bp 1 2 3 4: median 2.5, mean 2.5, sorted |bp| -> gap's p90 is the 4th; ages 0.5 120 90
        self.assertEqual((o['fills'], o['n'], o['stale_mid'], o['coverage']), (8, 4, 3, 0.5))
        self.assertEqual((o['median_bp'], o['mean_bp'], o['p90_abs_bp']), (2.5, 2.5, 4.0))
        self.assertAlmostEqual(o['median_price'], 0.025)
        self.assertEqual((o['median_mid_age_s'], o['mid_age_n']), (90.0, 3))
        rows = fills.recent('okx', db=self.db)
        g = fills.gap(rows)
        self.assertEqual((g['measured'], g['stale_mid'], g['median_bp'], g['mean_bp'], g['p90_abs_bp']), (4, 3, 2.5, 2.5, 4.0))
        self.assertEqual(sorted(r['fill_id'] for r in rows if fills.mid_stale(r)), ['after', 'bar-old', 'old'])

    def test_fill_fields_serve_a_stale_fill_with_null_slippage_and_its_age(self):
        s = self.served('okx', 'old', 'after', 'bar-old', 'cap', 'given', 'none')
        self.assertEqual({i: (r['slip_bps'], r['slip_c'], r['mid_age_s'], r['mid_stale']) for i, r in s.items()},
                         {'old': (None, None, 121.0, True), 'after': (None, None, 130.0, True), 'bar-old': (None, None, 91.0, True),
                          'cap': (2.0, None, 120.0, False), 'given': (4.0, None, None, False), 'none': (None, None, None, False)})
        # the stale mid is null with its reason; the fresh ones keep theirs and carry no mid_error
        self.assertEqual({i: r['mainnet_mid'] for i, r in s.items()},
                         {'old': None, 'after': None, 'bar-old': None, 'cap': 100.0, 'given': 100.0, 'none': None})
        self.assertEqual(s['old']['mid_error'], 'mainnet mid 121 s from the fill, over its 120 s cap: no slippage against a stale mid')
        self.assertEqual(s['bar-old']['mid_error'], 'mainnet mid 91 s from the fill, over its 90 s cap: no slippage against a stale mid')
        self.assertNotIn('mid_error', s['cap'])
        self.assertEqual(s['old']['mid_at'], md.iso(self.t - 121_000 + 2))
        self.assertEqual(execution.fill_fields([{'id': 'never', 'venue': 'okx'}], db=self.db)[0]['mid_age_s'], None)

    def test_readiness_counts_only_fresh_mids_and_says_how_many_were_stale(self):
        rep = fills.readiness('okx', db=self.db, today=date(2026, 10, 8))
        record = next(c for c in rep['checks'] if c['name'] == 'fill_record')
        self.assertEqual((rep['gap']['measured'], rep['gap']['stale_mid']), (4, 3))
        self.assertIn('4 of the last 8 fills have a fresh mainnet mid (need 20); 3 more have a stale one, not counted', record['detail'])

    def test_the_caps_are_the_slices(self):
        self.assertEqual(fills.MID_MAX_AGE_S, {'quote': 120.0, 'bar_1m': 90.0})
        self.assertEqual(fills.max_mid_age_s({'venue': 'kalshi', 'mid_source': 'quote'}), 120.0)
        self.assertEqual(fills.max_mid_age_s({'venue': 'kalshi', 'mid_source': 'bar_1m'}), 90.0)
        self.assertIsNone(fills.max_mid_age_s({'venue': 'okx', 'mid_source': 'given'}))


class KalshiReadTime(unittest.TestCase):
    """New Kalshi quote mids are stamped with when they were read, never with the market's metadata time."""

    def test_a_kalshi_quote_is_stamped_with_its_read_and_a_venue_quote_time_is_kept(self):
        fill = ms('2026-10-07T16:57:12.253Z')
        read = fill + 31_000
        kq = md.Ticker('kalshi', 'KXCPI-26SEP-T0.5', 0.48, 0.50, ts=ms(KALSHI_META), fetched=read)
        with patch.object(fills, 'quote', return_value=kq):
            m = fills.mainnet_mid('kalshi', 'KXCPI-26SEP-T0.5', fill, now=fill + 30_000)
        self.assertEqual((m['source'], m['mid'], m['ts']), ('quote', 0.49, md.iso(read)))
        with patch.object(fills, 'quote', return_value=md.Ticker('kalshi', 'KXCPI-26SEP-T0.5', 0.48, 0.50, ts=ms(KALSHI_META))):
            self.assertEqual(fills.mainnet_mid('kalshi', 'KXCPI-26SEP-T0.5', fill, now=fill + 30_000)['ts'], md.iso(fill + 30_000))
        oq = md.Ticker('okx', 'BTC/USDT:USDT', 99.0, 101.0, ts=fill - 5000, fetched=read)
        with patch.object(fills, 'quote', return_value=oq):
            self.assertEqual(fills.mainnet_mid('okx', 'BTC/USDT:USDT', fill, now=fill + 30_000)['ts'], md.iso(fill - 5000))

    def test_a_recorded_kalshi_fill_is_aged_from_its_read(self):
        fill = ms('2026-10-07T05:51:22.020Z')
        kq = md.Ticker('kalshi', 'KXCPI-26SEP-T0.5', 0.53, 0.55, ts=ms(KALSHI_META), fetched=fill + 41_000)
        with tempfile.TemporaryDirectory() as d, patch.object(fills, 'quote', return_value=kq):
            db = Path(d) / 'fill_quality.sqlite'
            rec = fills.record_fill('kalshi', 'demo', 'KXCPI-26SEP-T0.5', 'buy', 0.5, 1, fill, fill_id='k1', db=db, now=fill + 40_000)
            self.assertEqual((rec['mid_ts'], fills.mid_stamp(rec), fills.mid_age_s(rec), fills.mid_stale(rec)),
                             (md.iso(fill + 41_000), md.iso(fill + 41_000), 41.0, False))
            row = execution.fill_fields([{'id': 'k1', 'venue': 'kalshi'}], db=db)[0]
        self.assertEqual((row['slip_c'], row['mid_at'], row['mid_age_s'], row['mid_stale']), (-4.0, md.iso(fill + 41_000), 41.0, False))


if __name__ == '__main__':
    unittest.main()
