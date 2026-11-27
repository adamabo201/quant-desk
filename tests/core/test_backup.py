"""Nightly volume backup (lab/core/backup.py, issue #101): consistent SQLite copies, 14 dailies, the 06:30 UTC schedule,
restore with verification, and the bucket client (SigV4) against AWS's published signatures and a local fake S3.
No network: the fake S3 listens on 127.0.0.1."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape

from lab.core import backup
from tests import fsguard

fsguard.pin_live_paths()  # SplitPair imports lab.trading.live and lab.accounting.ledger under a patched LAB_LIVE_DIR

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 9, 27, 6, 35, tzinfo=UTC)
KEY_ID, SECRET = 'tid_backup_test_key', 'tsec_backup_test_secret/with+chars'


def make_volume(root: Path) -> None:
    """A volume shaped like production's: lab-live databases and state, venues, and caches that are skipped."""
    live = root / 'lab-live'
    (live / 'analyst').mkdir(parents=True)
    con = sqlite3.connect(live / 'scanners.sqlite')
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('CREATE TABLE signals(id INTEGER PRIMARY KEY, a INTEGER, b INTEGER)')
    con.executemany('INSERT INTO signals(a, b) VALUES(?, ?)', [(i, i) for i in range(500)])
    con.commit()
    con.close()
    con = sqlite3.connect(live / 'ledger.sqlite')
    con.execute('CREATE TABLE fills(id TEXT PRIMARY KEY, qty REAL)')
    con.execute("INSERT INTO fills VALUES('f1', 0.5)")
    con.commit()
    con.close()
    (live / 'state.json').write_text(json.dumps({'runs': [1, 2, 3]}))
    (live / 'activity.jsonl').write_text('{"a": 1}\n{"a": 2}\n')
    (live / 'analyst' / 'brief.json').write_text('{}')
    (root / 'venues').mkdir()
    (root / 'venues' / 'binance-testnet-baseline.json').write_text('{"x": 1}')
    (root / 'lab-cache' / 'venues').mkdir(parents=True)
    (root / 'lab-cache' / 'SPY.parquet').write_bytes(b'x' * 1000)
    (root / 'lost+found').mkdir()


class _Vol(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, self.bucket = base / 'volume', base / 'bucket'
        self.root.mkdir()
        make_volume(self.root)
        self.target = backup.DirTarget(self.bucket)
        self.env = patch.dict(os.environ, {'LAB_LIVE_DIR': str(base / 'state'), 'LAB_BACKUP': '1'})
        self.env.start()
        for k in ('BACKUP_BUCKET', 'BACKUP_DIR', 'BACKUP_GCS_BUCKET', 'BACKUP_GCS_TOKEN'):
            os.environ.pop(k, None)

    def tearDown(self):
        for runner in (backup._RUN, backup._HOURLY_RUN):
            t = runner['thread']
            if t is not None:
                t.join(30)
            runner['thread'] = None
        self.env.stop()
        self.tmp.cleanup()


class Snapshot(_Vol):
    def test_corrupt_database_raw_copy_stays_failed_database_evidence(self):
        db = self.root / 'lab-live' / 'ledger.sqlite'
        db.write_bytes(b'corrupt database, not SQLite')
        archive = Path(self.tmp.name) / 'corrupt.tar.gz'
        manifest = backup.snapshot(self.root, archive, NOW)
        entry = next(f for f in manifest['files'] if f['path'] == 'lab-live/ledger.sqlite')
        self.assertEqual((entry['kind'], entry['integrity']), ('sqlite', 'unverified'))
        self.assertEqual(manifest['integrity_failed'], ['lab-live/ledger.sqlite'])
        with tarfile.open(archive) as tar:
            self.assertEqual(tar.extractfile('files/lab-live/ledger.sqlite').read(), db.read_bytes())
        with self.assertRaises(backup.BackupError):
            backup.verify(archive)

    def test_the_auth_directory_with_the_session_key_is_never_archived(self):
        (self.root / 'auth').mkdir()
        (self.root / 'auth' / 'key').write_bytes(b'k' * 32)
        (self.root / 'auth' / 'sessions.json').write_text('{}')
        m = backup.snapshot(self.root, Path(self.tmp.name) / 'a.tar.gz', NOW)
        self.assertFalse(any(f['path'].startswith('auth/') for f in m['files']))
        self.assertIn('auth', m['skipped_dirs'])

    def test_the_archive_holds_state_and_databases_and_skips_caches(self):
        out = Path(self.tmp.name) / 'a.tar.gz'
        m = backup.snapshot(self.root, out, NOW)
        paths = [f['path'] for f in m['files']]
        self.assertEqual(paths, ['lab-live/analyst/brief.json', 'lab-live/ledger.sqlite', 'lab-live/scanners.sqlite',
                                 'lab-live/state.json', 'venues/binance-testnet-baseline.json',
                                 'lab-live/activity.jsonl'])  # state and databases first, the logs after (_copy_rank)
        self.assertFalse(any(p.endswith(('-wal', '-shm')) for p in paths))  # the backup API copy already has the WAL
        self.assertEqual({f['path']: f['integrity'] for f in m['files'] if f['kind'] == 'sqlite'},
                         {'lab-live/ledger.sqlite': 'ok', 'lab-live/scanners.sqlite': 'ok'})
        self.assertNotIn('integrity_failed', m)
        with tarfile.open(out) as tar:
            names = tar.getnames()
            self.assertEqual(json.loads(tar.extractfile(backup.MANIFEST).read()), m)
            state = tar.extractfile('files/lab-live/state.json').read()
        self.assertIn('files/lab-live/scanners.sqlite', names)
        self.assertEqual(state, (self.root / 'lab-live' / 'state.json').read_bytes())
        self.assertEqual(backup.verify(out)['files'], m['files'])

    def test_a_database_written_during_the_backup_is_copied_consistently(self):
        """Pairs of rows are committed together while the snapshot runs: the copy holds whole transactions only."""
        db = self.root / 'lab-live' / 'scanners.sqlite'
        stop = threading.Event()

        def writer():
            con = sqlite3.connect(db, timeout=30)
            i = 0
            while not stop.is_set():
                with con:
                    con.execute('INSERT INTO signals(a, b) VALUES(?, ?)', (10_000 + i, -1))
                    con.execute('INSERT INTO signals(a, b) VALUES(?, ?)', (10_000 + i, -2))
                i += 1
            con.close()
        t = threading.Thread(target=writer)
        t.start()
        try:
            for k in range(3):
                out = Path(self.tmp.name) / f'c{k}.tar.gz'
                backup.snapshot(self.root, out, NOW)
                restored = Path(self.tmp.name) / f'r{k}'
                with tarfile.open(out) as tar:
                    tar.extractall(restored, members=backup._safe_members(tar), **({'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}))
                con = sqlite3.connect(restored / 'files' / 'lab-live' / 'scanners.sqlite')
                self.assertEqual(con.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                n1, n2 = (con.execute('SELECT COUNT(*) FROM signals WHERE b=?', (b,)).fetchone()[0] for b in (-1, -2))
                con.close()
                self.assertEqual(n1, n2)  # never half a transaction
        finally:
            stop.set()
            t.join(10)

    def test_a_missing_volume_is_an_error(self):
        with self.assertRaises(backup.BackupError):
            backup.snapshot(self.root / 'nope', Path(self.tmp.name) / 'x.tar.gz')


class SplitPair(_Vol):
    """lab.trading.live._save_now appends the split line to fill_splits.jsonl and then writes state.json with the outbox
    cleared. A save between the snapshot's copies of the two must not restore a state whose cleared outbox points at a
    line the restored log lacks: each file's sha256 is valid, the pair would not be."""

    JOURNAL = {'runs': [1], 'fill_book': {
        'pending': {'c1': {'symbol': 'SPY', 'side': 'buy', 'submitted_at': '2026-09-27T06:34:00+00:00', 'split': {'a': 1.0}}},
        'split_outbox': [{'schema': 1, 'cid': 'c1', 'symbol': 'SPY', 'side': 'buy', 'split': {'a': 1.0}}]}}

    def setUp(self):
        super().setUp()
        self.live_dir = self.root / 'lab-live'

    def _volume_before_the_save(self):
        (self.live_dir / backup.SPLITS_FILE).write_text('{"schema":1,"cid":"c0","symbol":"QQQ"}\n')
        (self.live_dir / 'state.json').write_text(json.dumps(self.JOURNAL, indent=1))

    def _restore_with_a_save_between_the_copies(self, name: str) -> tuple[Path, str]:
        """Snapshot the volume; right after the first of the pair is copied, the trader saves. Returns the restored
        volume and which file was copied before the save."""
        from lab.trading import live
        self._volume_before_the_save()
        real, first = shutil.copy2, []

        def copy2(src, dst, *a, **k):
            out = real(src, dst, *a, **k)
            if not first and Path(src).parent == self.live_dir and Path(src).name in ('state.json', backup.SPLITS_FILE):
                first.append(Path(src).name)
                with patch.object(live, 'STATE_DIR', self.live_dir):
                    live._save_now(json.loads(json.dumps(self.JOURNAL)))
            return out
        archive = Path(self.tmp.name) / f'{name}.tar.gz'
        with patch.object(backup.shutil, 'copy2', copy2):
            backup.snapshot(self.root, archive, NOW)
        self.target.put(f'volume/{name}.tar.gz', archive)
        to = Path(self.tmp.name) / f'restored-{name}'
        backup.restore(to, key=f'volume/{name}.tar.gz', tgt=self.target)
        return to, first[0]

    def test_a_save_between_the_copies_restores_a_consistent_pair(self):
        from lab.accounting import ledger
        from lab.trading import live
        to, first = self._restore_with_a_save_between_the_copies('ordered')
        self.assertEqual(first, 'state.json')  # the state is captured before the log it points at
        journal = json.loads((to / 'lab-live' / 'state.json').read_text())
        self.assertEqual(backup.split_coherence(journal, to / 'lab-live'), {'pending': 1, 'missing': 0})
        log = to / 'lab-live' / backup.SPLITS_FILE
        self.assertEqual([r['cid'] for r in ledger.split_records(log)], ['c0', 'c1'])
        with patch.object(live, 'STATE_DIR', to / 'lab-live'):  # the restored trader's first save appends c1 again...
            live._save_now(journal)
        self.assertEqual(len(log.read_text().splitlines()), 3)
        self.assertEqual([r['cid'] for r in ledger.split_records(log)], ['c0', 'c1'])  # ...which readers drop

    def test_in_path_order_the_same_save_loses_the_split_record(self):
        """The regression: fill_splits.jsonl sorts before state.json, so the old path order captured the log first."""
        with patch.object(backup, '_copy_rank', lambda p: 0):
            to, first = self._restore_with_a_save_between_the_copies('path-order')
        self.assertEqual(first, backup.SPLITS_FILE)
        journal = json.loads((to / 'lab-live' / 'state.json').read_text())
        self.assertEqual(journal['fill_book']['split_outbox'], [])
        self.assertEqual(backup.split_coherence(journal, to / 'lab-live'), {'pending': 1, 'missing': 1})
        self.assertEqual(backup.summarize(to)['splits'], {'pending': 1, 'missing': 1})

    def test_logs_are_copied_after_state_and_a_rotated_log_after_its_live_one(self):
        for name in ('decision_trace.1.jsonl', 'decision_trace.jsonl', 'valuations.jsonl', 'vetoes.jsonl',
                     backup.SPLITS_FILE):
            (self.live_dir / name).write_text('{}\n')
        names = [p.name for p in backup._files(self.root) if p.parent == self.live_dir]
        self.assertEqual(names, ['ledger.sqlite', 'scanners.sqlite', 'state.json', 'activity.jsonl',
                                 'decision_trace.jsonl', backup.SPLITS_FILE, 'valuations.jsonl', 'vetoes.jsonl',
                                 'decision_trace.1.jsonl'])
        self.assertEqual([p.name for p in backup._hourly_files(self.root)][:2], ['state.json', 'activity.jsonl'])

    def test_the_split_file_name_is_fill_navs(self):
        from lab.accounting import fill_nav
        self.assertEqual(backup.SPLITS_FILE, fill_nav.SPLITS)


class RecorderDays(_Vol):
    """#3501 (#3504 began it): the recorders' closed day files go up once to recorders/, never staged nightly; the
    restore puts them back, so the daily plus recorders/ is the whole volume."""

    CLOSED = ('kalshi_books/books/2026-09-25.ndjson.gz', 'kalshi_books/books/2026-09-26.ndjson.gz',
              'liquidations/bybit/2026-09-26.ndjson.gz', 'liquidations/bybit/beats/2026-09-26.ndjson.gz')
    OPEN = ('kalshi_books/books/2026-09-27.ndjson',          # today's file, being written
            'kalshi_books/books/2026-09-26.ndjson.gz.tmp',   # a gzip in progress
            'liquidations/bybit/2026-09-27.ndjson.gz',       # named like a closed day but dated today
            'liquidations/bybit/beats/2026-09-27.ndjson', 'kalshi_books/status.json')

    def setUp(self):
        super().setUp()
        for i, rel in enumerate(self.CLOSED + self.OPEN):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(os.urandom(64 + i))

    def keys(self):
        return sorted(r['key'] for r in self.target.list(backup.RECORDER_PREFIX))

    def archived(self, key=None):
        with tempfile.TemporaryDirectory() as tmp:
            self.target.get(key or backup.key_for(NOW.date()), Path(tmp) / 'a.tar.gz')
            return backup.verify(Path(tmp) / 'a.tar.gz')

    def test_only_a_gzipped_past_day_under_a_recorder_folder_is_closed(self):
        closed = lambda rel: backup.closed_recorder_day(Path(rel), NOW.date())
        self.assertTrue(all(closed(rel) for rel in self.CLOSED))
        self.assertFalse(any(closed(rel) for rel in self.OPEN))
        self.assertFalse(closed('lab-live/2026-09-26.ndjson.gz'))  # not a recorder folder
        self.assertFalse(closed('kalshi_books/2026-09-26.ndjson.gz.part'))
        self.assertEqual([p.relative_to(self.root).as_posix() for p in backup.recorder_files(self.root, NOW.date())],
                         sorted(self.CLOSED))

    def test_the_daily_holds_everything_but_the_closed_days_and_the_desks_state_as_before(self):
        backup.run(self.target, self.root, NOW)
        m = self.archived()
        every = {p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file()
                 and p.relative_to(self.root).parts[0] not in backup.SKIP_DIRS and not p.name.endswith(backup.SIDE_FILES)}
        self.assertEqual({f['path'] for f in m['files']}, every - set(self.CLOSED))
        self.assertLessEqual({'lab-live/ledger.sqlite', 'lab-live/scanners.sqlite', 'lab-live/state.json',
                              'lab-live/activity.jsonl', *self.OPEN}, {f['path'] for f in m['files']})
        self.assertEqual(sorted(r['path'] for r in m['recorder_days']), sorted(self.CLOSED))
        self.assertEqual(m['recorder_days_missing'], [])
        for r in m['recorder_days']:
            self.assertEqual(r['sha256'], hashlib.sha256((self.root / r['path']).read_bytes()).hexdigest())

    def test_the_daily_does_not_grow_with_the_recorders_history(self):
        first = backup.run(self.target, self.root, NOW)
        for d in range(1, 21):  # twenty more closed days of each recorder, ~5 MB of history
            for rel in ('kalshi_books/books', 'liquidations/okx'):
                p = self.root / rel / f'2026-08-{d:02d}.ndjson.gz'
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(os.urandom(128_000))
        later = backup.run(self.target, self.root, NOW)
        self.assertEqual(later['bytes'], first['bytes'])
        self.assertEqual(later['files'], first['files'])
        self.assertEqual(later['recorder_days']['uploaded'], 40)
        # only the manifest's index grows: under 100 bytes a day file (gzipped), against the day's whole size
        self.assertLess(later['archive_bytes'] - first['archive_bytes'], 40 * 100)

    def test_each_closed_day_is_uploaded_once_hashed_once_and_never_overwritten_or_deleted(self):
        first = backup.run(self.target, self.root, NOW)
        self.assertEqual(first['recorder_days'], {'uploaded': 4, 'held': 4, 'bytes': sum(
            (self.root / r).stat().st_size for r in self.CLOSED), 'failed': 0, 'error': None})
        self.assertEqual(sorted(first['recorder_new']), [backup.RECORDER_PREFIX + r for r in sorted(self.CLOSED)])
        self.assertEqual(self.keys(), [backup.RECORDER_PREFIX + r for r in sorted(self.CLOSED)])
        sha = backup._sha256
        with patch.object(backup.DirTarget, 'put', wraps=self.target.put) as put, \
                patch.object(backup.DirTarget, 'delete', wraps=self.target.delete) as delete, \
                patch.object(backup, '_sha256', side_effect=sha) as hashed:
            again = backup.run(self.target, self.root, NOW + dt.timedelta(days=1), keep=1)
        puts = [c.args[0] for c in put.call_args_list]
        self.assertEqual(sorted(puts), sorted([backup.key_for(NOW.date() + dt.timedelta(days=1)),
                                               backup.RECORDER_PREFIX + 'liquidations/bybit/2026-09-27.ndjson.gz']))
        self.assertEqual([c.args[0] for c in delete.call_args_list], [backup.key_for(NOW.date())])  # the old daily only
        hashed_days = [str(c.args[0]) for c in hashed.call_args_list if str(c.args[0]).endswith('.ndjson.gz')]
        self.assertEqual([Path(h).name for h in hashed_days], ['2026-09-27.ndjson.gz'])  # only the newly closed day
        self.assertEqual(again['recorder_days']['held'], 5)
        self.assertEqual(again['recorder_days']['uploaded'], 1)
        self.assertTrue(all((self.root / r).exists() for r in self.CLOSED + self.OPEN))  # the volume is left as it was
        # a key already in the bucket at another size is a failure, and the bucket's copy is left alone
        obj = self.bucket / backup.RECORDER_PREFIX / self.CLOSED[0]
        obj.write_bytes(b'short')
        third = backup.run(self.target, self.root, NOW + dt.timedelta(days=1))
        self.assertEqual(third['recorder_days']['failed'], 1)
        self.assertIn('not overwritten', third['recorder_days']['error'])
        self.assertEqual(obj.read_bytes(), b'short')

    def test_a_failed_upload_is_reported_left_out_tried_again_and_never_fails_the_desks_archive(self):
        real, bad = self.target.put, backup.RECORDER_PREFIX + self.CLOSED[2]

        def flaky(key, path, **kw):
            if key == bad:
                raise backup.BackupError(f'POST {key}: HTTP 503')
            return real(key, path, **kw)

        logged = []
        with patch.object(self.target, 'put', side_effect=flaky):
            backup.nightly(NOW, lambda kind, text: logged.append((kind, text)), self.target, self.root)
            backup._RUN['thread'].join(30)
        state = backup._load_state()
        self.assertEqual(state['last_ok']['key'], backup.key_for(NOW.date()))  # the desk's archive went up
        self.assertEqual(state['last_ok']['recorder_days']['failed'], 1)
        self.assertIn('HTTP 503', state['last_ok']['recorder_days']['error'])
        self.assertTrue(any(k == 'error' and '1 recorder day files not backed up' in t for k, t in logged))
        self.assertEqual(self.archived()['recorder_days_missing'], [self.CLOSED[2]])
        self.assertNotIn(bad, self.keys())
        self.assertTrue(state['last_drill']['ok'])  # what the archive lists is in the bucket
        alarm = backup.stale({'status': 'idle', **state}, NOW)
        self.assertIn("recorder copies only (the desk's state is backed up", alarm)
        self.assertIn('1 closed recorder day files not in the bucket', alarm)
        tomorrow = NOW + dt.timedelta(days=1)
        backup.nightly(tomorrow, None, self.target, self.root)
        backup._RUN['thread'].join(30)
        state = backup._load_state()
        self.assertIn(bad, self.keys())  # tried again, and in
        self.assertEqual(state['last_ok']['recorder_days']['failed'], 0)
        self.assertIsNone(backup.stale({'status': 'idle', **state}, tomorrow))

    def test_a_stale_desk_archive_is_named_before_a_recorder_failure(self):
        """#3650 risk review: a recorder failure must never hide that the desk's own state has gone unbacked."""
        obj = self.bucket / backup.RECORDER_PREFIX / self.CLOSED[0]
        obj.parent.mkdir(parents=True)
        obj.write_bytes(b'short')  # a copy at another size: a failure every run until the owner looks
        backup.nightly(NOW, None, self.target, self.root)
        backup._RUN['thread'].join(30)
        state = backup._load_state()
        self.assertEqual(state['last_ok']['recorder_days']['failed'], 1)
        three_days = NOW + dt.timedelta(days=3)
        state['last_error'] = {'at': three_days.isoformat(), 'error': 'BackupError: POST volume/...: HTTP 503'}
        alarm = backup.stale({'status': 'idle', **state}, three_days)
        self.assertTrue(alarm.startswith('no volume backup since '), alarm)
        self.assertIn('HTTP 503', alarm)
        self.assertNotIn('recorder', alarm)
        state['last_drill'] = {'ok': False, 'key': state['last_ok']['key'], 'error': 'BackupError: sha256 differs'}
        self.assertTrue(backup.stale({'status': 'idle', **state}, NOW).startswith('restore drill of '))

    def test_restore_recorders_rebuilds_the_whole_volume_byte_for_byte(self):
        backup.run(self.target, self.root, NOW)
        to = Path(self.tmp.name) / 'restored'
        out = backup.restore(to, tgt=self.target, recorders=True)
        self.assertEqual(out['recorder_days'], {'listed': 4, 'restored': 4, 'present': 0, 'bytes': sum(
            (self.root / r).stat().st_size for r in self.CLOSED), 'missing_at_backup': 0, 'failed': 0, 'error': None})

        def tree(root):  # every file and its bytes; a database by name (its copy is checked by integrity instead)
            return {p.relative_to(root).as_posix(): (b'' if p.suffix == '.sqlite' else p.read_bytes())
                    for p in root.rglob('*') if p.is_file() and p.relative_to(root).parts[0] not in backup.SKIP_DIRS
                    and p.relative_to(root).as_posix() != backup.FENCE and not p.name.endswith(backup.SIDE_FILES)}

        self.assertEqual(tree(to), tree(self.root))
        self.assertEqual(json.loads((to / backup.FENCE).read_text())['status'], 'restored')

    def test_the_default_restore_is_the_desks_state_alone_whatever_the_bucket_holds(self):
        """#3650 risk review: the production restore must never wait on, or fail for, the recorders' history."""
        backup.run(self.target, self.root, NOW)
        (self.bucket / backup.RECORDER_PREFIX / self.CLOSED[0]).unlink()  # missing
        bad = self.bucket / backup.RECORDER_PREFIX / self.CLOSED[1]
        bad.write_bytes(bytes(bad.stat().st_size))  # same size, other bytes
        with patch.object(backup.DirTarget, 'get', wraps=self.target.get) as got:
            out = backup.restore(Path(self.tmp.name) / 'restored', tgt=self.target)
        to = Path(out['to'])
        self.assertEqual([c.args[0] for c in got.call_args_list], [backup.key_for(NOW.date())])  # the archive only
        self.assertEqual(json.loads((to / backup.FENCE).read_text())['status'], 'restored')
        self.assertEqual(out['recorder_days'], {'listed': 4, 'restored': 0, 'missing_at_backup': 0})
        self.assertTrue(all((to / f).exists() for f in ('lab-live/state.json', 'lab-live/ledger.sqlite', *self.OPEN)))
        self.assertFalse(any((to / r).exists() for r in self.CLOSED))
        with patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(backup.main(['--target', f'dir:{self.bucket}', 'restore', '--to',
                                          str(Path(self.tmp.name) / 'cli')]), 0)

    def test_recorders_backfill_after_the_fence_reads_restored_and_a_rerun_fills_only_the_gaps(self):
        backup.run(self.target, self.root, NOW)
        missing = self.bucket / backup.RECORDER_PREFIX / self.CLOSED[0]
        keep = missing.read_bytes()
        missing.unlink()
        to = Path(self.tmp.name) / 'restored'
        with patch.object(backup, 'BACKFILL_PAUSE_S', 0), patch('sys.stdout', new_callable=io.StringIO), \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(backup.main(['--target', f'dir:{self.bucket}', 'restore', '--recorders', '--to',
                                          str(to)]), 1)
        self.assertIn('1 recorder day files did not restore', err.getvalue())
        self.assertEqual(json.loads((to / backup.FENCE).read_text())['status'], 'restored')  # never left restoring
        self.assertTrue((to / 'lab-live' / 'state.json').exists())
        self.assertEqual(sum((to / r).exists() for r in self.CLOSED), 3)
        missing.write_bytes(keep)  # the object is back: the backfill into the volume in use fills the gap only
        with patch.object(backup.DirTarget, 'get', wraps=self.target.get) as got:
            again = backup.restore_recorders(to, tgt=self.target)
        self.assertEqual((again['restored'], again['present'], again['failed']), (1, 3, 0))
        self.assertEqual([c.args[0] for c in got.call_args_list if c.args[0].startswith('recorders/')],
                         [backup.RECORDER_PREFIX + self.CLOSED[0]])
        self.assertEqual((to / self.CLOSED[0]).read_bytes(), (self.root / self.CLOSED[0]).read_bytes())
        third = backup.restore_recorders(to, tgt=self.target)
        self.assertEqual((third['restored'], third['present'], third['failed']), (0, 4, 0))  # idempotent

    def test_a_backfill_retries_a_failed_download_checks_each_sha256_and_never_replaces_a_file(self):
        backup.run(self.target, self.root, NOW)
        to = Path(self.tmp.name) / 'restored'
        backup.restore(to, tgt=self.target)
        real, calls = self.target.get, []

        def flaky(key, path):
            calls.append(key)
            if calls.count(key) == 1 and key.endswith(self.CLOSED[2]):
                raise backup.BackupError(f'GET {key}: HTTP 503')
            real(key, path)

        other = to / self.CLOSED[3]
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(b'another file')
        bad = self.bucket / backup.RECORDER_PREFIX / self.CLOSED[1]
        bad.write_bytes(bytes(bad.stat().st_size))
        with patch.object(backup, 'BACKFILL_PAUSE_S', 0), patch.object(self.target, 'get', side_effect=flaky):
            out = backup.restore_recorders(to, tgt=self.target)
        self.assertEqual(calls.count(backup.RECORDER_PREFIX + self.CLOSED[2]), 2)  # retried once, then in
        self.assertEqual(calls.count(backup.RECORDER_PREFIX + self.CLOSED[1]), backup.BACKFILL_TRIES)
        self.assertEqual((out['restored'], out['failed']), (2, 2))
        self.assertIn('sha256 differs in the bucket', out['error'])
        self.assertEqual(other.read_bytes(), b'another file')  # left in place
        self.assertFalse((to / self.CLOSED[1]).exists())
        self.assertEqual(json.loads((to / backup.FENCE).read_text())['status'], 'restored')  # untouched

    def test_a_file_that_appears_during_the_download_is_left_in_place_and_reported(self):
        """#3659: the absent check comes before the download, so the last write must refuse a name taken meanwhile."""
        backup.run(self.target, self.root, NOW)
        to = Path(self.tmp.name) / 'restored'
        backup.restore(to, tgt=self.target)
        real, late = self.target.get, to / self.CLOSED[0]

        def recorder_writes_meanwhile(key, path):
            real(key, path)
            if key.endswith(self.CLOSED[0]):
                late.parent.mkdir(parents=True, exist_ok=True)
                late.write_bytes(b'written by the recorder')

        with patch.object(self.target, 'get', side_effect=recorder_writes_meanwhile):
            out = backup.restore_recorders(to, tgt=self.target)
        self.assertEqual((out['restored'], out['failed']), (3, 1))
        self.assertIn(f'{self.CLOSED[0]}: BackupError: {self.CLOSED[0]}: something else appeared there', out['error'])
        self.assertEqual(late.read_bytes(), b'written by the recorder')  # left in place
        self.assertEqual([p.name for p in late.parent.iterdir() if p.name.endswith('.restore-part')], [])

    def test_a_backfill_after_an_older_restore_takes_the_same_date_and_then_ends(self):
        """#3659: after a restore from an older daily, the newest lists as closed the day that daily was recording,
        whose partial file differs from the bucket's on every run; the restore's own --date lists only older days."""
        old = NOW - dt.timedelta(days=1)  # the 09-26 files are still being recorded then
        backup.run(self.target, self.root, old)
        for rel in self.CLOSED[1:]:
            with (self.root / rel).open('ab') as f:
                f.write(b'the rest of the day')
        backup.run(self.target, self.root, NOW)
        to = Path(self.tmp.name) / 'restored'
        cli, day = ['--target', f'dir:{self.bucket}'], ['--date', old.date().isoformat()]
        backfill = cli + ['restore-recorders', '--to', str(to)]
        with patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(backup.main(cli + ['restore', *day, '--to', str(to)]), 0)
            self.assertEqual(backup.main(backfill + day), 0)  # the restore's own date: the days closed by then
            self.assertEqual((to / self.CLOSED[0]).read_bytes(), (self.root / self.CLOSED[0]).read_bytes())
            self.assertEqual(backup.main(backfill + day), 0)  # and a re-run ends too
            self.assertEqual(err.getvalue(), '')
            self.assertEqual(backup.main(backfill), 1)  # the newest: the partly recorded days conflict
            self.assertIn('3 recorder day files did not restore', err.getvalue())
            self.assertEqual(backup.main(backfill), 1)  # on every run

    def test_the_nightly_drill_reads_back_tonights_days_and_checks_the_rest_are_there(self):
        with patch.object(backup.DirTarget, 'get', wraps=self.target.get) as got:
            backup.nightly(NOW, None, self.target, self.root)
            backup._RUN['thread'].join(30)
        drilled = backup._load_state()['last_drill']
        self.assertTrue(drilled['ok'])
        self.assertEqual(drilled['recorder_days'], {'listed': 4, 'restored': 0, 'missing_at_backup': 0,
                                                    'in_bucket': 4, 'read_back': 4})
        self.assertEqual(sorted(c.args[0] for c in got.call_args_list if c.args[0].startswith('recorders/')),
                         [backup.RECORDER_PREFIX + r for r in sorted(self.CLOSED)])
        # a day the bucket holds at the wrong bytes fails the read back; one gone from the bucket fails the check
        bad = self.bucket / backup.RECORDER_PREFIX / self.CLOSED[1]
        bad.write_bytes(bytes(bad.stat().st_size))
        with self.assertRaisesRegex(backup.BackupError, 'sha256 differs in the bucket'):
            backup.drill(tgt=self.target, fetch=[backup.RECORDER_PREFIX + self.CLOSED[1]])
        bad.unlink()
        with self.assertRaisesRegex(backup.BackupError, 'do not match the archive.*not in the bucket'):
            backup.drill(tgt=self.target)

    def test_drill_recorders_restores_every_day_against_its_sha256(self):
        backup.run(self.target, self.root, NOW)
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(backup.main(['--target', f'dir:{self.bucket}', 'drill', '--recorders']), 0)
        self.assertEqual(json.loads(out.getvalue())['recorder_days']['restored'], 4)
        (self.bucket / backup.RECORDER_PREFIX / self.CLOSED[0]).unlink()
        with patch.object(backup, 'BACKFILL_PAUSE_S', 0),                 self.assertRaisesRegex(backup.BackupError, '1 recorder day files did not restore'):
            backup.drill(tgt=self.target, recorders=True)

    def test_a_manifest_naming_a_non_recorder_path_as_a_recorder_day_is_refused(self):
        backup.run(self.target, self.root, NOW)
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / 'a.tar.gz', Path(tmp) / 'b.tar.gz'
            self.target.get(backup.key_for(NOW.date()), src)
            with tarfile.open(src, 'r:gz') as a, tarfile.open(dst, 'w:gz') as b:
                for m in a.getmembers():
                    data = a.extractfile(m).read()
                    if m.name == backup.MANIFEST:
                        man = json.loads(data)
                        man['recorder_days'][0]['path'] = 'lab-live/2026-09-26.ndjson.gz'
                        data = json.dumps(man).encode()
                        m.size = len(data)
                    b.addfile(m, io.BytesIO(data))
            with self.assertRaisesRegex(backup.BackupError, 'refusing recorder day path'):
                backup.verify(dst)


class RunAndRetention(_Vol):
    def test_failed_integrity_neither_replaces_today_nor_prunes_previous_objects(self):
        backup.run(self.target, self.root, NOW - dt.timedelta(days=1))
        backup.run(self.target, self.root, NOW)
        before = {p.relative_to(self.bucket): p.read_bytes() for p in self.bucket.rglob('*.gz')}
        (self.root / 'lab-live' / 'ledger.sqlite').write_bytes(b'corrupt database')
        with self.assertRaisesRegex(backup.BackupError, 'integrity failed'):
            backup.run(self.target, self.root, NOW, keep=1)
        self.assertEqual({p.relative_to(self.bucket): p.read_bytes() for p in self.bucket.rglob('*.gz')}, before)

    def test_integrity_check_failure_without_sqlite_exception_blocks_upload(self):
        original = backup._sqlite_copy

        def bad_check(src, dst):
            original(src, dst)
            return 'row missing from index'

        with patch.object(backup, '_sqlite_copy', side_effect=bad_check):
            with self.assertRaisesRegex(backup.BackupError, 'integrity failed'):
                backup.run(self.target, self.root, NOW)
        self.assertEqual(backup.dailies(self.target), [])

    def test_restore_rejects_historical_raw_database_even_when_hash_matches(self):
        data = b'corrupt database'
        manifest = {'files': [{'path': 'ledger.sqlite', 'kind': 'file',
                               'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}],
                    'bytes': len(data), 'created_at': NOW.isoformat()}
        archive = Path(self.tmp.name) / 'legacy.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            for name, content in ((backup.MANIFEST, json.dumps(manifest).encode()), ('files/ledger.sqlite', data)):
                member = tarfile.TarInfo(name)
                member.size = len(content)
                tar.addfile(member, io.BytesIO(content))
        self.target.put(backup.key_for(NOW.date()), archive)
        destination = Path(self.tmp.name) / 'refused-restore'
        with self.assertRaisesRegex(backup.BackupError, 'not a readable SQLite file'):
            backup.restore(destination, tgt=self.target)
        self.assertFalse(destination.exists())

    def test_one_daily_per_day_and_only_the_newest_14_are_kept(self):
        for d in range(20):
            out = backup.run(self.target, self.root, NOW - dt.timedelta(days=19 - d))
        keys = [r['key'] for r in backup.dailies(self.target)]
        self.assertEqual(len(keys), backup.KEEP)
        self.assertEqual(keys[0], 'volume/2026-09-14.tar.gz')
        self.assertEqual(keys[-1], 'volume/2026-09-27.tar.gz')
        self.assertEqual((out['key'], out['dailies'], out['files']), ('volume/2026-09-27.tar.gz', 14, 6))
        self.assertEqual(out['deleted'], ['volume/2026-09-13.tar.gz'])
        again = backup.run(self.target, self.root, NOW)  # a second run the same day replaces that day's archive
        self.assertEqual((again['dailies'], again['deleted']), (14, []))

    def test_restore_verifies_and_unpacks_the_volume_layout(self):
        backup.run(self.target, self.root, NOW - dt.timedelta(days=1))
        backup.run(self.target, self.root, NOW)
        to = Path(self.tmp.name) / 'restored'
        out = backup.restore(to, tgt=self.target)
        self.assertEqual(out['key'], 'volume/2026-09-27.tar.gz')  # the newest by default
        for rel in ('lab-live/state.json', 'lab-live/activity.jsonl', 'venues/binance-testnet-baseline.json'):
            self.assertEqual((to / rel).read_bytes(), (self.root / rel).read_bytes())
        con = sqlite3.connect(to / 'lab-live' / 'scanners.sqlite')
        self.assertEqual(con.execute('SELECT COUNT(*) FROM signals').fetchone()[0], 500)
        con.close()
        self.assertFalse((to / 'lab-cache').exists())
        with self.assertRaises(backup.BackupError):  # never over an existing directory by accident
            backup.restore(to, tgt=self.target)
        self.assertEqual(backup.restore(to, day='2026-09-26', tgt=self.target, force=True)['key'], 'volume/2026-09-26.tar.gz')

    def test_a_tampered_archive_is_refused(self):
        backup.run(self.target, self.root, NOW)
        key = self.bucket / 'volume' / '2026-09-27.tar.gz'
        with tarfile.open(key) as tar:
            members = [(m, tar.extractfile(m).read() if m.isfile() else None) for m in tar.getmembers()]
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
            for m, data in members:
                if m.name == 'files/lab-live/state.json':
                    data = b'{"runs": []}'
                    m.size = len(data)
                tar.addfile(m, io.BytesIO(data) if data is not None else None)
        key.write_bytes(buf.getvalue())
        with self.assertRaisesRegex(backup.BackupError, 'sha256 differs'):
            backup.restore(Path(self.tmp.name) / 'r', tgt=self.target)
        self.assertFalse((Path(self.tmp.name) / 'r' / 'lab-live').exists())  # nothing unpacked

    def test_the_cli_runs_lists_and_restores_against_a_directory_target(self):
        spec = f'dir:{self.bucket}'
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(backup.main(['--target', spec, 'run', '--root', str(self.root)]), 0)
            self.assertEqual(backup.main(['--target', spec, 'list']), 0)
            self.assertEqual(backup.main(['--target', spec, 'restore', '--to', str(Path(self.tmp.name) / 'cli')]), 0)
        self.assertIn('"files": 6', out.getvalue())
        self.assertTrue((Path(self.tmp.name) / 'cli' / 'lab-live' / 'state.json').exists())
        with patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(backup.main(['list']), 1)  # no target configured
        self.assertIn('no backup target', err.getvalue())


    def test_the_drill_restores_into_a_temporary_directory_and_summarizes_it(self):
        con = sqlite3.connect(self.root / 'lab-live' / 'ledger.sqlite')
        con.execute('DROP TABLE fills')
        con.execute('CREATE TABLE fills(id TEXT PRIMARY KEY, venue TEXT, at TEXT)')
        con.executemany('INSERT INTO fills VALUES(?, ?, ?)', [('a', 'alpaca', '2026-09-27T06:00:00.5Z'),
                                                            ('b', 'okx', '2026-09-27T06:34:00Z'),
                                                            ('c', 'alpaca', '2026-09-27T07:00:00Z')])
        con.commit()
        con.close()
        backup.run(self.target, self.root, NOW)
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(backup.main(['--target', f'dir:{self.bucket}', 'drill']), 0)
        got = json.loads(out.getvalue())
        self.assertEqual(got['key'], 'volume/2026-09-27.tar.gz')
        self.assertEqual(got['fence_status'], 'restored')
        self.assertEqual(got['databases']['scanners.sqlite'], {'integrity': 'ok', 'rows': {'signals': 500}})
        self.assertEqual(got['ledger']['venues'], {'alpaca': {'fills': 2, 'last_at': '2026-09-27T07:00:00Z'},
                                                   'okx': {'fills': 1, 'last_at': '2026-09-27T06:34:00Z'}})
        self.assertEqual(got['ledger']['cutoff'], '2026-09-27T06:35:00Z')  # the backup's time
        self.assertEqual(got['ledger']['fills_to_cutoff'], 2)
        self.assertEqual(got['ledger']['fill_ids_digest'], backup._ids_digest(['b', 'a']))
        self.assertEqual(got['state_keys'], ['runs'])
        self.assertFalse(Path(got['to']).exists())  # the temporary restore is gone
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['lab-cache', 'lab-live', 'lost+found', 'venues'])

    def test_a_fill_half_a_second_after_the_cutoff_is_after_it(self):
        """#3633: the ledger stores ``...00.500000Z`` (``ledger.STAMP``); as text it sorts before a ``...00Z`` cutoff."""
        con = sqlite3.connect(self.root / 'lab-live' / 'ledger.sqlite')
        con.execute('DROP TABLE fills')
        con.execute('CREATE TABLE fills(id TEXT PRIMARY KEY, venue TEXT, at TEXT)')
        con.executemany('INSERT INTO fills VALUES(?, ?, ?)', [('on', 'alpaca', '2026-09-27T06:35:00.000000Z'),
                                                            ('late', 'alpaca', '2026-09-27T06:35:00.500000Z'),
                                                            ('early', 'okx', '2026-09-27T06:34:59.999999Z')])
        con.commit()
        con.close()
        backup.run(self.target, self.root, NOW)
        got = backup.drill(tgt=self.target)
        self.assertEqual(got['ledger']['cutoff'], '2026-09-27T06:35:00Z')
        self.assertEqual(got['ledger']['fills_to_cutoff'], 2)
        self.assertEqual(got['ledger']['fill_ids_digest'], backup._ids_digest(['on', 'early']))


class RestoreFence(_Vol):
    """#373: every restore writes the post-restore entry fence into the restored lab-live directory, so the trader
    that starts on the uploaded state opens no new entry until the reconciliation (lab.trading.live) or the owner clears it."""

    def setUp(self):
        super().setUp()
        self.to = Path(self.tmp.name) / 'restored'
        self.fence = self.to / 'lab-live' / 'restore-fence.json'

    def test_a_restore_writes_a_finished_fence_naming_the_backup(self):
        backup.run(self.target, self.root, NOW)
        out = backup.restore(self.to, tgt=self.target)
        doc = json.loads(self.fence.read_text())
        archive = self.bucket / 'volume' / '2026-09-27.tar.gz'
        self.assertEqual((doc['schema'], doc['status']), (backup.FENCE_SCHEMA, 'restored'))
        self.assertEqual(doc['backup'], {'key': 'volume/2026-09-27.tar.gz', 'created_at': NOW.isoformat(timespec='seconds'),
                                         'commit': out['commit'], 'files': 6,
                                         'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest()})
        self.assertFalse(doc['backup_was_fenced'])
        self.assertLessEqual(doc['fenced_at'], doc['restored_at'])
        # restore resolves ``to`` once and writes below that, so it reports the fence under the resolved target
        # (macOS's temp dir /var/... is a link to /private/var/...); the fence is still read above through ``to``
        fence = str(self.to.resolve() / 'lab-live' / 'restore-fence.json')
        self.assertEqual(out['fence'], fence)
        self.assertEqual(out['files'], 6)  # the manifest's files; the fence is not one of them
        self.assertEqual(sorted(p.name for p in self.to.rglob('*.restore-part')), [])
        # a --force restore over it writes a fresh fence
        again = backup.restore(self.to, tgt=self.target, force=True)
        self.assertEqual(json.loads(self.fence.read_text())['status'], 'restored')
        self.assertEqual(again['fence'], fence)

    def test_a_restore_that_stops_part_way_leaves_the_fence_unfinished(self):
        backup.run(self.target, self.root, NOW)
        write_part, seen = backup._write_part, []

        def fail_at_the_second_file(part, src, sha256, rel, **kw):
            if rel != backup.FENCE:
                seen.append(rel)
                if len(seen) == 2:
                    raise backup.BackupError(f'{rel}: disk full')
            return write_part(part, src, sha256, rel, **kw)

        with patch.object(backup, '_write_part', fail_at_the_second_file), self.assertRaisesRegex(backup.BackupError, 'disk full'):
            backup.restore(self.to, tgt=self.target)
        doc = json.loads(self.fence.read_text())
        self.assertEqual((doc['status'], doc['restored_at']), ('restoring', None))  # written before the first file

    def test_the_backups_own_copy_of_a_fence_never_replaces_the_new_one(self):
        old = {'schema': backup.FENCE_SCHEMA, 'status': 'restored', 'fenced_at': '2026-09-01T00:00:00+00:00',
               'backup': {'key': 'volume/2026-09-01.tar.gz'}}
        (self.root / 'lab-live' / 'restore-fence.json').write_text(json.dumps(old))  # backed up while fenced
        backup.run(self.target, self.root, NOW)
        out = backup.restore(self.to, tgt=self.target)
        doc = json.loads(self.fence.read_text())
        self.assertEqual((doc['status'], doc['backup']['key'], doc['backup_was_fenced']), ('restored', 'volume/2026-09-27.tar.gz', True))
        self.assertEqual((out['files'], doc['backup']['files']), (7, 7))

    def test_a_planted_link_at_the_fences_temporary_name_is_refused_before_anything_is_written(self):
        backup.run(self.target, self.root, NOW)
        outside = Path(self.tmp.name) / 'outside.txt'
        outside.write_bytes(b'original')
        self.fence.parent.mkdir(parents=True)
        self.fence.with_name('restore-fence.json.restore-part').symlink_to(outside)
        with self.assertRaisesRegex(backup.BackupError, r'restore-fence\.json\.restore-part exists and is not a regular file'):
            backup.restore(self.to, tgt=self.target, force=True)
        self.assertEqual(outside.read_bytes(), b'original')
        self.assertFalse(self.fence.exists())
        self.assertFalse((self.to / 'lab-live' / 'state.json').exists(), 'refused before the first file')

    def test_a_manifest_file_where_the_fences_directory_belongs_is_refused_before_the_target_is_created(self):
        data = b'not a directory'
        manifest = {'version': 1, 'created_at': NOW.isoformat(), 'bytes': len(data),
                    'files': [{'path': 'lab-live', 'kind': 'file', 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}]}
        archive = Path(self.tmp.name) / 'odd.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            for name, content in ((backup.MANIFEST, json.dumps(manifest).encode()), ('files/lab-live', data)):
                member = tarfile.TarInfo(name)
                member.size = len(content)
                tar.addfile(member, io.BytesIO(content))
        self.target.put(backup.key_for(NOW.date()), archive)
        with self.assertRaisesRegex(backup.BackupError, "lists 'lab-live' as a file, where the fence's directory belongs"):
            backup.restore(self.to, tgt=self.target)
        self.assertFalse(self.to.exists())


class Schedule(_Vol):
    def test_corrupt_backup_keeps_last_success_and_records_failure(self):
        previous = {'day': '2026-09-26', 'at': '2026-09-26T06:35:00+00:00'}
        backup._save_state({'last_ok': previous})
        (self.root / 'lab-live' / 'ledger.sqlite').write_bytes(b'corrupt database')
        logged = []
        backup.nightly(NOW, lambda kind, text: logged.append(kind), self.target, self.root)
        backup._RUN['thread'].join(30)
        state = backup._load_state()
        self.assertEqual(state['last_ok'], previous)
        self.assertIn('integrity failed', state['last_error']['error'])
        self.assertEqual(logged, ['error'])
        self.assertTrue(backup.due(NOW + dt.timedelta(minutes=31), state))
        self.assertEqual(backup.dailies(self.target), [])

    def test_nightly_rejects_a_returned_failure_summary(self):
        previous = {'day': '2026-09-26'}
        backup._save_state({'last_ok': previous})
        with patch.object(backup, 'run', return_value={'integrity_failed': ['ledger.sqlite']}):
            backup.nightly(NOW, None, self.target, self.root)
            backup._RUN['thread'].join(30)
        state = backup._load_state()
        self.assertEqual(state['last_ok'], previous)
        self.assertIn('integrity failed', state['last_error']['error'])

    def test_due_only_in_the_morning_window_once_a_day_with_bounded_retries(self):
        at = lambda h, m: NOW.replace(hour=h, minute=m)
        for t, want in ((at(6, 29), False), (at(6, 30), True), (at(12, 59), True), (at(13, 0), False), (at(0, 10), False),
                        (at(14, 0), False), (at(19, 30), False)):
            self.assertEqual(backup.due(t, {}), want, t)
        self.assertFalse(backup.due(NOW, {'last_ok': {'day': '2026-09-27'}}))
        self.assertTrue(backup.due(NOW, {'last_ok': {'day': '2026-09-26'}}))
        recent = {'attempts': {'day': '2026-09-27', 'n': 1, 'at': (NOW - dt.timedelta(minutes=10)).isoformat()}}
        self.assertFalse(backup.due(NOW, recent))  # a failed attempt 10 minutes ago: wait RETRY_S
        later = {'attempts': {'day': '2026-09-27', 'n': 1, 'at': (NOW - dt.timedelta(minutes=31)).isoformat()}}
        self.assertTrue(backup.due(NOW, later))
        spent = {'attempts': {'day': '2026-09-27', 'n': 3, 'at': (NOW - dt.timedelta(hours=2)).isoformat()}}
        self.assertFalse(backup.due(NOW, spent))
        self.assertTrue(backup.due(NOW, {'attempts': {'day': '2026-09-26', 'n': 3, 'at': '2026-09-26T07:00:00+00:00'}}))

    def test_the_nightly_check_runs_once_on_its_own_thread_and_records_the_result(self):
        logged = []
        log = lambda kind, text, **kw: logged.append((kind, text))
        self.assertEqual(backup.nightly(NOW.replace(hour=5), log, self.target, self.root)['status'], 'idle')
        first = backup.nightly(NOW, log, self.target, self.root)
        self.assertEqual((first['status'], first['attempt'], first['target']), ('started', 1, f'dir:{self.bucket}'))
        backup._RUN['thread'].join(30)
        status = backup.nightly(NOW + dt.timedelta(minutes=5), log, self.target, self.root)
        self.assertEqual(status['status'], 'idle')  # done for today
        self.assertEqual(status['last_ok']['key'], 'volume/2026-09-27.tar.gz')
        self.assertEqual([k for k, _ in logged], ['system', 'system'])
        self.assertIn('Volume backup volume/2026-09-27.tar.gz', logged[0][1])
        self.assertIn('Restore drill of volume/2026-09-27.tar.gz: 6 files back', logged[1][1])
        drilled = status['last_drill']  # the new daily was downloaded back, verified and unpacked into a temporary dir
        self.assertEqual((drilled['ok'], drilled['key'], drilled['files'], drilled['fence_status']),
                         (True, 'volume/2026-09-27.tar.gz', 6, 'restored'))
        self.assertEqual(drilled['integrity'], {'ledger.sqlite': 'ok', 'scanners.sqlite': 'ok'})
        self.assertEqual(drilled['rows'], {'ledger.sqlite': 1, 'scanners.sqlite': 500})
        self.assertIsNone(backup.stale(status, NOW + dt.timedelta(minutes=5)))

    def test_a_failed_restore_drill_of_the_newest_daily_is_an_alarm(self):
        logged = []
        with patch.object(backup, 'drill', side_effect=backup.BackupError('volume/2026-09-27.tar.gz: sha256 differs')):
            backup.nightly(NOW, lambda kind, text, **kw: logged.append((kind, text)), self.target, self.root)
            backup._RUN['thread'].join(30)
        status = backup.nightly(NOW + dt.timedelta(minutes=5), None, self.target, self.root)
        self.assertEqual(status['last_ok']['key'], 'volume/2026-09-27.tar.gz')  # the upload itself succeeded
        self.assertEqual((status['last_drill']['ok'], status['status']), (False, 'idle'))  # and is not retried today
        self.assertEqual([k for k, _ in logged], ['system', 'error'])
        self.assertIn('restore drill of volume/2026-09-27.tar.gz failed', backup.stale(status, NOW))
        status['last_ok']['key'] = 'volume/2026-09-28.tar.gz'  # a newer daily (its own drill pending or clean): quiet
        self.assertIsNone(backup.stale(status, NOW))

    def test_a_failed_backup_is_logged_and_retried_later(self):
        class Broken(backup.DirTarget):
            def put(self, key, path, **kw):
                raise backup.BackupError('PUT volume/x: HTTP 503 SlowDown')
        logged = []
        tgt = Broken(self.bucket)
        backup.nightly(NOW, lambda kind, text, **kw: logged.append((kind, text)), tgt, self.root)
        backup._RUN['thread'].join(30)
        status = backup.nightly(NOW + dt.timedelta(minutes=5), None, tgt, self.root)
        self.assertEqual(status['status'], 'idle')  # waits RETRY_S before attempt 2
        self.assertIn('HTTP 503', status['last_error']['error'])
        self.assertEqual(logged[0][0], 'error')
        self.assertEqual(backup.nightly(NOW + dt.timedelta(minutes=31), None, self.target, self.root)['attempt'], 2)

    def test_the_alarm_counts_from_the_first_attempt_until_a_success(self):
        """QA D3 on #111: a backup that never succeeded, or half-set bucket variables, is an alarm."""
        class Broken(backup.DirTarget):
            def put(self, key, path, **kw):
                raise backup.BackupError('PUT volume/x: HTTP 403 AccessDenied')
        first = backup.nightly(NOW, None, Broken(self.bucket), self.root)
        backup._RUN['thread'].join(30)
        status = backup.nightly(NOW + dt.timedelta(minutes=10), None, Broken(self.bucket), self.root)  # idle: RETRY_S
        self.assertEqual(status['status'], 'idle')
        self.assertEqual((first['status'], status['first_attempt_at']), ('started', NOW.isoformat(timespec='seconds')))
        self.assertIsNone(backup.stale(status, NOW + dt.timedelta(hours=25)))  # still inside 26 h of the first attempt
        alarm = backup.stale(status, NOW + dt.timedelta(hours=27))
        self.assertIn('no volume backup has succeeded since the first attempt', alarm)
        self.assertIn('HTTP 403 AccessDenied', alarm)
        backup.nightly(NOW + dt.timedelta(days=1), None, self.target, self.root)  # the next day's attempt succeeds
        backup._RUN['thread'].join(30)
        ok = backup.nightly(NOW + dt.timedelta(days=1, hours=1), None, self.target, self.root)
        self.assertEqual(ok['first_attempt_at'], NOW.isoformat(timespec='seconds'))  # kept, but a success now counts
        self.assertIsNone(backup.stale(ok, NOW + dt.timedelta(days=2)))
        self.assertIn('no volume backup since', backup.stale(ok, NOW + dt.timedelta(days=2, hours=3)))
        self.assertIn('misconfigured', backup.stale({'status': 'misconfigured', 'why': 'bucket, endpoint and credentials are all required'}))
        for quiet in ('off', 'not_configured'):
            self.assertIsNone(backup.stale({'status': quiet, 'first_attempt_at': '2020-01-01T00:00:00+00:00'}))

    def test_off_switch_and_no_target(self):
        with patch.dict(os.environ, {'LAB_BACKUP': '0'}):
            self.assertEqual(backup.nightly(NOW, None, self.target, self.root)['status'], 'off')
        self.assertEqual(backup.nightly(NOW)['status'], 'not_configured')
        self.assertIsNone(backup._RUN['thread'])


# ------------------------------------------------------------------ the bucket client


class _CreateOnly:
    """#3660: a recorder day upload is create-only on the server, on every target (``DirTarget`` a hard link,
    ``GCSTarget`` ``ifGenerationMatch=0``, ``S3Target`` ``If-None-Match: *``): a key that appears between the listing
    and the put is never replaced and is judged by its size as the listing's own check does. The daily and the hourly
    keep overwriting their own key on a re-run. Each host class gives ``new_target``, ``plant`` and ``stored``."""

    DAYS = ('liquidations/okx/2026-09-25.ndjson.gz', 'liquidations/okx/2026-09-26.ndjson.gz')
    KEYS = tuple(backup.RECORDER_PREFIX + d for d in DAYS)

    def days(self) -> list[Path]:
        for i, rel in enumerate(self.DAYS):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(os.urandom(200 + i))
        return [self.root / r for r in self.DAYS]

    def stale_listing(self, tgt):
        """The first recorders/ listing shows nothing: what the bucket holds appeared after it, before the puts."""
        real, calls = tgt.list, []

        def listing(prefix=''):
            calls.append(prefix)
            return [] if prefix == backup.RECORDER_PREFIX and calls.count(prefix) == 1 else real(prefix)
        return patch.object(tgt, 'list', side_effect=listing)

    def test_create_only_writes_an_absent_key_and_never_replaces_one(self):
        tgt, (a, b) = self.new_target(), self.days()
        self.assertTrue(tgt.put(self.KEYS[0], a, create_only=True))
        self.assertFalse(tgt.put(self.KEYS[0], b, create_only=True))
        self.assertEqual(self.stored(self.KEYS[0]), a.read_bytes())
        self.assertEqual([r['key'] for r in tgt.list(backup.RECORDER_PREFIX)], [self.KEYS[0]])  # nothing left aside
        self.assertTrue(tgt.put(self.KEYS[0], b))  # the plain put still replaces
        self.assertEqual(self.stored(self.KEYS[0]), b.read_bytes())

    def test_create_only_a_day_put_between_the_listing_and_the_upload_is_never_overwritten(self):
        tgt, (same, other) = self.new_target(), self.days()
        self.plant(self.KEYS[0], same.read_bytes())  # an upload whose reply was lost, or another run's
        self.plant(self.KEYS[1], b'short')  # another writer's different copy
        with self.stale_listing(tgt):
            out = backup.run(tgt, self.root, NOW)
        rec = out['recorder_days']
        self.assertEqual((rec['uploaded'], rec['held'], rec['failed']), (0, 1, 1))
        self.assertEqual(out['recorder_new'], [])
        self.assertEqual(rec['error'], f'{self.DAYS[1]}: BackupError: the bucket holds 5 bytes, the volume '
                                       f'{other.stat().st_size} (not overwritten)')
        self.assertEqual((self.stored(self.KEYS[0]), self.stored(self.KEYS[1])), (same.read_bytes(), b'short'))
        self.assertIn(out['key'], {r['key'] for r in backup.dailies(tgt)})  # the desk's archive went up all the same
        again = backup.run(tgt, self.root, NOW)  # the listing's own check gives the alarm the same words
        self.assertEqual(again['recorder_days']['error'], rec['error'])
        self.assertEqual(self.stored(self.KEYS[1]), b'short')

    def test_create_only_is_for_recorder_days_alone_a_daily_or_hourly_rerun_overwrites_its_key(self):
        tgt = self.new_target()
        first, hour = backup.run(tgt, self.root, NOW), backup.run_hourly(tgt, self.root, NOW)
        state = self.root / 'lab-live' / 'state.json'
        state.write_text('{"rerun": true}')
        again, hour_again = backup.run(tgt, self.root, NOW), backup.run_hourly(tgt, self.root, NOW)
        self.assertEqual((again['key'], hour_again['key']), (first['key'], hour['key']))
        for key in (first['key'], hour['key']):
            with tempfile.TemporaryDirectory() as tmp:
                Path(tmp, 'a.tar.gz').write_bytes(self.stored(key))
                m = backup.verify(Path(tmp) / 'a.tar.gz')
            got = {f['path']: f['sha256'] for f in m['files']}['lab-live/state.json']
            self.assertEqual(got, hashlib.sha256(state.read_bytes()).hexdigest(), key)


class CreateOnlyDir(_CreateOnly, _Vol):
    def new_target(self):
        return self.target

    def plant(self, key, data):
        (self.bucket / key).parent.mkdir(parents=True, exist_ok=True)
        (self.bucket / key).write_bytes(data)

    def stored(self, key):
        return (self.bucket / key).read_bytes()

    def test_create_only_never_follows_a_link_at_the_key(self):
        (a, _), dst = self.days(), self.bucket / self.KEYS[0]
        aside = self.bucket / 'aside'  # inside the bucket: _path refuses a link that leaves it
        dst.parent.mkdir(parents=True)
        aside.write_bytes(b'not the bucket')
        dst.symlink_to(aside)
        self.assertFalse(self.target.put(self.KEYS[0], a, create_only=True))
        self.assertEqual((aside.read_bytes(), dst.is_symlink()), (b'not the bucket', True))
        self.assertFalse(dst.with_name(dst.name + '.part').exists())


class SigV4(unittest.TestCase):
    """The signer against the examples in AWS's S3 SigV4 documentation ("Signature Calculations for the Authorization
    Header: Transferring Payload in a Single Chunk"): same key, date and requests, same signatures."""
    KEY, SECRET = 'AKIAIOSFODNN7EXAMPLE', 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'
    HOST, DATE = 'examplebucket.s3.amazonaws.com', '20130524T000000Z'

    def sig(self, path, query, extra=None):
        h = {'x-amz-content-sha256': backup.EMPTY_SHA, 'x-amz-date': self.DATE, **(extra or {})}
        return backup.sigv4('GET', self.HOST, path, query, h, backup.EMPTY_SHA, self.KEY, self.SECRET, 'us-east-1', self.DATE)

    def test_aws_published_signatures(self):
        self.assertTrue(self.sig('/test.txt', {}, {'Range': 'bytes=0-9'}).endswith(
            'SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, '
            'Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41'))
        self.assertTrue(self.sig('/', {'lifecycle': ''}).endswith(
            'Signature=fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543'))
        self.assertTrue(self.sig('/', {'max-keys': '2', 'prefix': 'J'}).endswith(
            'Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7'))


class FakeS3(BaseHTTPRequestHandler):
    """Just enough S3 (Tigris) for the client: PUT/GET/DELETE object, ListObjectsV2 in pages of 2. Every request's
    SigV4 is recomputed with the secret and refused (403 SignatureDoesNotMatch) when it differs."""
    objects: dict = {}
    bucket = 'desk-backups-abc123'
    path_style = True
    requests: list = []
    conditional: list = []  # (key, If-None-Match) of every PUT

    def log_message(self, *a):
        pass

    def _key(self) -> tuple[str, dict]:
        parts = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parts.path)
        if self.path_style:
            assert path.startswith(f'/{self.bucket}'), path
            path = path[len(self.bucket) + 1:]
        return path.lstrip('/'), {k: v[0] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}

    def _authorized(self, body: bytes) -> bool:
        parts = urllib.parse.urlsplit(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
        payload = self.headers['x-amz-content-sha256']
        if hashlib.sha256(body).hexdigest() != payload:
            return False
        amz = self.headers['x-amz-date']
        want = backup.sigv4(self.command, self.headers['Host'], urllib.parse.unquote(parts.path), query,
                            {'x-amz-content-sha256': payload, 'x-amz-date': amz}, payload, KEY_ID, SECRET, 'auto', amz)
        return self.headers['Authorization'] == want

    def _reply(self, code, body=b'', ctype='application/xml'):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        type(self).requests.append((self.command, self.headers['Host'], self.path))
        if not self._authorized(body):
            return self._reply(403, b'<Error><Code>SignatureDoesNotMatch</Code></Error>')
        key, q = self._key()
        if self.command == 'PUT':
            type(self).conditional.append((key, self.headers.get('If-None-Match')))
            if self.headers.get('If-None-Match') == '*' and key in self.objects:
                return self._reply(412, b'<Error><Code>PreconditionFailed</Code></Error>')
            self.objects[key] = body
            return self._reply(200)
        if self.command == 'DELETE':
            self.objects.pop(key, None)
            return self._reply(204)
        if key:
            if key not in self.objects:
                return self._reply(404, b'<Error><Code>NoSuchKey</Code></Error>')
            return self._reply(200, self.objects[key], 'application/octet-stream')
        keys = sorted(k for k in self.objects if k.startswith(q.get('prefix', '')))
        start = int(q.get('continuation-token') or 0)
        page, more = keys[start:start + 2], start + 2 < len(keys)
        xml = ''.join(f'<Contents><Key>{escape(k)}</Key><Size>{len(self.objects[k])}</Size></Contents>' for k in page)
        xml = (f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{xml}<IsTruncated>{str(more).lower()}'
               f'</IsTruncated>' + (f'<NextContinuationToken>{start + 2}</NextContinuationToken>' if more else '') + '</ListBucketResult>')
        return self._reply(200, xml.encode())

    do_GET = do_PUT = do_DELETE = _handle


class S3Client(_CreateOnly, _Vol):
    def setUp(self):
        super().setUp()
        FakeS3.objects, FakeS3.requests, FakeS3.conditional = {}, [], []
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeS3)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.endpoint = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        super().tearDown()

    def s3(self, secret=SECRET, path_style=True, opener=None):
        return backup.S3Target(FakeS3.bucket, self.endpoint, KEY_ID, secret, 'auto', path_style, opener)

    new_target = s3

    def plant(self, key, data):
        FakeS3.objects[key] = data

    def stored(self, key):
        return FakeS3.objects[key]

    def test_only_a_recorder_day_put_sends_if_none_match(self):
        self.days()
        out = backup.run(self.s3(), self.root, NOW)
        self.assertEqual(dict(FakeS3.conditional), {**dict.fromkeys(self.KEYS, '*'), out['key']: None})

    def test_run_list_prune_and_restore_through_the_bucket(self):
        tgt = self.s3()
        for d in range(16):
            backup.run(tgt, self.root, NOW - dt.timedelta(days=15 - d))
        keys = [r['key'] for r in backup.dailies(tgt)]  # listed over 7 pages of 2
        self.assertEqual((len(keys), keys[0], keys[-1]), (14, 'volume/2026-09-14.tar.gz', 'volume/2026-09-27.tar.gz'))
        self.assertEqual(sorted(FakeS3.objects), keys)
        to = Path(self.tmp.name) / 'from-s3'
        self.assertEqual(backup.restore(to, tgt=tgt)['files'], 6)
        self.assertEqual((to / 'lab-live' / 'state.json').read_bytes(), (self.root / 'lab-live' / 'state.json').read_bytes())

    def test_virtual_hosted_urls_put_the_bucket_in_the_host(self):
        port = self.server.server_port

        def to_local(req, timeout):  # bucket.127.0.0.1 does not resolve here: send it to the fake, Host header intact
            parts = urllib.parse.urlsplit(req.full_url)
            self.assertEqual(parts.hostname, f'{FakeS3.bucket}.127.0.0.1')
            local = urllib.request.Request(parts._replace(netloc=f'127.0.0.1:{port}').geturl(), data=req.data,
                                           method=req.get_method(), headers={**dict(req.header_items()), 'Host': parts.netloc})
            return urllib.request.urlopen(local, timeout=timeout)
        FakeS3.path_style = False
        try:
            tgt = self.s3(path_style=False, opener=to_local)
            backup.run(tgt, self.root, NOW)
            self.assertEqual([r['key'] for r in backup.dailies(tgt)], ['volume/2026-09-27.tar.gz'])
        finally:
            FakeS3.path_style = True
        self.assertTrue(all(host == f'{FakeS3.bucket}.127.0.0.1:{port}' for _, host, _ in FakeS3.requests))

    def test_errors_name_the_s3_code_and_never_the_credentials(self):
        bad = self.s3(secret='wrong-secret')
        with self.assertRaises(backup.BackupError) as e:
            backup.run(bad, self.root, NOW)
        self.assertIn('HTTP 403 SignatureDoesNotMatch', str(e.exception))
        with self.assertRaisesRegex(backup.BackupError, 'HTTP 404 NoSuchKey'):
            backup.restore(Path(self.tmp.name) / 'x', day='2020-01-01', tgt=self.s3())
        for text in (str(e.exception), repr(bad), bad.label, json.dumps(backup.nightly(NOW, None, bad, self.root))):
            self.assertNotIn('wrong-secret', text)
            self.assertNotIn(KEY_ID, text)

    def test_the_target_comes_from_the_bucket_variables(self):
        env = {'BACKUP_BUCKET': 'b-1', 'BACKUP_ENDPOINT': 'https://t3.storageapi.dev', 'BACKUP_ACCESS_KEY_ID': 'k',
               'BACKUP_SECRET_ACCESS_KEY': 's'}
        with patch.dict(os.environ, env):
            t = backup.target()
            self.assertEqual((type(t), t.bucket, t.endpoint_host, t.region, t.path_style), (backup.S3Target, 'b-1', 't3.storageapi.dev', 'auto', False))
        with patch.dict(os.environ, {**env, 'BACKUP_SECRET_ACCESS_KEY': ''}), self.assertRaises(backup.BackupError):
            backup.target()
        with patch.dict(os.environ, {**env, 'BACKUP_SECRET_ACCESS_KEY': ''}):
            self.assertEqual(backup.nightly(NOW)['status'], 'misconfigured')
        with patch.dict(os.environ, {'BACKUP_DIR': str(self.bucket)}):
            self.assertEqual(type(backup.target()), backup.DirTarget)
        self.assertIsNone(backup.target())


class GCS(unittest.TestCase):
    """The same client against Cloud Storage's S3-compatible XML API (terraform/backups.tf): BACKUP_ENDPOINT
    https://storage.googleapis.com, BACKUP_REGION auto, an HMAC key. GCS serves virtual-hosted URLs for a bucket name
    without dots, signs SigV4 with region ``auto``, and answers ListObjectsV2 in its own namespace with base64
    continuation tokens; the page below has the shape of its documented response (no live call: tests/netguard.py)."""
    BUCKET = 'example-gcp-project-desk-backups'
    PAGES = [
        '<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://doc.s3.amazonaws.com/2006-03-01">'
        f'<Name>{BUCKET}</Name><Prefix>volume/</Prefix><KeyCount>1</KeyCount><MaxKeys>1</MaxKeys><IsTruncated>true</IsTruncated>'
        '<NextContinuationToken>Chh2b2x1bWUvMjAyNi0xMC0yOS50YXIuZ3o=</NextContinuationToken><Contents><Key>volume/2026-10-29.tar.gz</Key>'
        '<Generation>1761811234567890</Generation><MetaGeneration>1</MetaGeneration><LastModified>2026-10-29T06:31:02.000Z</LastModified>'
        '<ETag>"9b2cf535f27731c974343645a3985328"</ETag><Size>48213</Size></Contents></ListBucketResult>',
        '<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://doc.s3.amazonaws.com/2006-03-01">'
        f'<Name>{BUCKET}</Name><Prefix>volume/</Prefix><KeyCount>1</KeyCount><MaxKeys>1</MaxKeys><IsTruncated>false</IsTruncated>'
        '<Contents><Key>volume/2026-10-30.tar.gz</Key><Generation>1761897634567890</Generation><MetaGeneration>1</MetaGeneration>'
        '<LastModified>2026-10-30T06:31:05.000Z</LastModified><ETag>"0cc175b9c0f1b6a831c399e269772661"</ETag><Size>48990</Size>'
        '</Contents></ListBucketResult>',
    ]

    def test_urls_signature_and_listing_match_the_xml_api(self):
        env = {'BACKUP_BUCKET': self.BUCKET, 'BACKUP_ENDPOINT': 'https://storage.googleapis.com', 'BACKUP_REGION': 'auto',
               'BACKUP_ACCESS_KEY_ID': KEY_ID, 'BACKUP_SECRET_ACCESS_KEY': SECRET}
        with patch.dict(os.environ, env):
            tgt = backup.target()
        seen, pages = [], iter(self.PAGES)

        def opener(req, timeout):
            parts = urllib.parse.urlsplit(req.full_url)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
            h = {k.lower(): v for k, v in req.header_items()}
            want = backup.sigv4(req.get_method(), parts.netloc, urllib.parse.unquote(parts.path), query,
                                {'x-amz-content-sha256': h['x-amz-content-sha256'], 'x-amz-date': h['x-amz-date']},
                                h['x-amz-content-sha256'], KEY_ID, SECRET, 'auto', h['x-amz-date'])
            self.assertEqual(h['authorization'], want)
            self.assertIn('/auto/s3/aws4_request', want)
            seen.append((req.get_method(), parts.scheme, parts.netloc, parts.path, query))
            return io.BytesIO(next(pages).encode() if req.get_method() == 'GET' else b'')

        tgt._open = lambda req, timeout: _Ctx(opener(req, timeout))
        self.assertEqual(backup.dailies(tgt), [{'key': 'volume/2026-10-29.tar.gz', 'bytes': 48213},
                                               {'key': 'volume/2026-10-30.tar.gz', 'bytes': 48990}])
        host = f'{self.BUCKET}.storage.googleapis.com'
        self.assertEqual([(m, s, n, p) for m, s, n, p, _ in seen], [('GET', 'https', host, '/')] * 2)
        self.assertEqual(seen[1][4]['continuation-token'], 'Chh2b2x1bWUvMjAyNi0xMC0yOS50YXIuZ3o=')
        tgt.delete('volume/2026-10-29.tar.gz')
        self.assertEqual(seen[-1][:4], ('DELETE', 'https', host, '/volume/2026-10-29.tar.gz'))


class _Ctx:
    def __init__(self, f):
        self.f = f

    def __enter__(self):
        return self.f

    def __exit__(self, *a):
        return False


TOKEN = 'ya29.backup-test-token'


class FakeGCSJson(BaseHTTPRequestHandler):
    """Just enough of Cloud Storage's JSON API for GCSTarget: media upload, alt=media download, delete (404 when
    missing), and object listing in pages of 2. A request without ``Bearer <TOKEN>`` gets 401."""
    objects: dict = {}
    bucket = 'example-gcp-project-desk-backups'
    uploads: list = []  # the query of every upload

    def log_message(self, *a):
        pass

    def _reply(self, code, body=b'', ctype='application/json'):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        if self.headers.get('Authorization') != f'Bearer {TOKEN}':
            return self._reply(401, json.dumps({'error': {'code': 401, 'message': 'Invalid Credentials'}}).encode())
        parts = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
        upload, objects = f'/upload/storage/v1/b/{self.bucket}/o', f'/storage/v1/b/{self.bucket}/o'
        if self.command == 'POST' and parts.path == upload and q.get('uploadType') == 'media':
            type(self).uploads.append(q)
            if q.get('ifGenerationMatch') == '0' and q['name'] in self.objects:
                return self._reply(412, json.dumps({'error': {'code': 412, 'message': 'Precondition Failed'}}).encode())
            self.objects[q['name']] = body
            return self._reply(200, json.dumps({'name': q['name'], 'size': str(len(body))}).encode())
        if parts.path == objects and self.command == 'GET':
            keys = sorted(k for k in self.objects if k.startswith(q.get('prefix', '')))
            start = int(q.get('pageToken') or 0)
            page = {'items': [{'name': k, 'size': str(len(self.objects[k]))} for k in keys[start:start + 2]]}
            if start + 2 < len(keys):
                page['nextPageToken'] = str(start + 2)
            return self._reply(200, json.dumps(page).encode())
        if parts.path.startswith(objects + '/'):
            key = urllib.parse.unquote(parts.path[len(objects) + 1:])
            if key not in self.objects:
                return self._reply(404, json.dumps({'error': {'code': 404, 'message': 'No such object'}}).encode())
            if self.command == 'DELETE':
                del self.objects[key]
                return self._reply(204)
            if q.get('alt') == 'media':
                return self._reply(200, self.objects[key], 'application/gzip')
        return self._reply(400)

    do_GET = do_POST = do_DELETE = _handle


class GCSJsonClient(_CreateOnly, _Vol):
    """GCSTarget: keyless Cloud Storage over the JSON API (the org forbids HMAC keys), against a local fake."""

    def setUp(self):
        super().setUp()
        FakeGCSJson.objects, FakeGCSJson.uploads = {}, []
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeGCSJson)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.api = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        super().tearDown()

    def gcs(self, token=TOKEN, opener=None):
        return backup.GCSTarget(FakeGCSJson.bucket, token, opener, api=self.api)

    new_target = gcs

    def plant(self, key, data):
        FakeGCSJson.objects[key] = data

    def stored(self, key):
        return FakeGCSJson.objects[key]

    def test_only_a_recorder_day_upload_carries_if_generation_match_0(self):
        self.days()
        urls = []

        def opener(req, timeout):
            urls.append(req.full_url)
            return urllib.request.urlopen(req, timeout=timeout)
        tgt = self.gcs(opener=opener)
        daily, hourly = backup.run(tgt, self.root, NOW)['key'], backup.run_hourly(tgt, self.root, NOW)['key']
        sent = {q['name']: q.get('ifGenerationMatch') for q in FakeGCSJson.uploads}
        self.assertEqual(sent, {**dict.fromkeys(self.KEYS, '0'), daily: None, hourly: None})
        upload = f'{self.api}/upload/storage/v1/b/{FakeGCSJson.bucket}/o?uploadType=media&name='
        self.assertIn(upload + urllib.parse.quote(self.KEYS[0], safe='') + '&ifGenerationMatch=0', urls)
        self.assertIn(upload + urllib.parse.quote(daily, safe=''), urls)

    def test_a_recorder_upload_whose_reply_is_lost_is_done_on_the_retry_not_a_conflict(self):
        day, _ = self.days()
        lost = 'name=' + urllib.parse.quote(self.KEYS[0], safe='')

        def reply_lost(req, timeout):
            resp = urllib.request.urlopen(req, timeout=timeout)
            if lost in req.full_url:
                resp.close()
                raise urllib.error.URLError('connection reset by peer')
            return resp
        first = backup.run(self.gcs(opener=reply_lost), self.root, NOW)['recorder_days']
        self.assertEqual((first['uploaded'], first['failed']), (1, 1))
        self.assertIn('URLError', first['error'])
        self.assertEqual(FakeGCSJson.objects[self.KEYS[0]], day.read_bytes())  # it landed all the same
        tgt = self.gcs()
        with self.stale_listing(tgt):  # the retry's listing has not seen it: the put meets the 412
            again = backup.run(tgt, self.root, NOW + dt.timedelta(minutes=30))['recorder_days']
        self.assertEqual((again['uploaded'], again['held'], again['failed'], again['error']), (0, 2, 0, None))
        self.assertEqual([q['name'] for q in FakeGCSJson.uploads].count(self.KEYS[0]), 2)
        self.assertEqual(FakeGCSJson.objects[self.KEYS[0]], day.read_bytes())

    def test_run_list_prune_and_restore_through_the_bucket(self):
        tgt = self.gcs()
        for d in range(16):
            backup.run(tgt, self.root, NOW - dt.timedelta(days=15 - d))
        keys = [r['key'] for r in backup.dailies(tgt)]  # listed over 7 pages of 2
        self.assertEqual((len(keys), keys[0], keys[-1]), (14, 'volume/2026-09-14.tar.gz', 'volume/2026-09-27.tar.gz'))
        self.assertEqual(sorted(FakeGCSJson.objects), keys)
        to = Path(self.tmp.name) / 'from-gcs'
        self.assertEqual(backup.restore(to, tgt=tgt)['files'], 6)
        self.assertEqual((to / 'lab-live' / 'state.json').read_bytes(), (self.root / 'lab-live' / 'state.json').read_bytes())
        tgt.delete('volume/2000-01-01.tar.gz')  # a missing object is already deleted

    def test_the_token_comes_from_the_metadata_server_and_is_reused(self):
        calls = []

        def opener(req, timeout):
            if req.full_url == backup.METADATA_TOKEN:
                calls.append(dict(req.header_items()))
                return _Ctx(io.BytesIO(json.dumps({'access_token': TOKEN, 'expires_in': 3599}).encode()))
            return urllib.request.urlopen(req, timeout=timeout)
        tgt = self.gcs(token='', opener=opener)
        backup.run(tgt, self.root, NOW)
        backup.dailies(tgt)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get('Metadata-flavor'), 'Google')

    def test_errors_name_the_status_and_never_the_token(self):
        bad = self.gcs(token='ya29.wrong-token')
        with self.assertRaisesRegex(backup.BackupError, 'HTTP 401 Invalid Credentials') as e:
            backup.run(bad, self.root, NOW)
        with self.assertRaisesRegex(backup.BackupError, 'HTTP 404'):
            backup.restore(Path(self.tmp.name) / 'x', day='2020-01-01', tgt=self.gcs())
        for text in (str(e.exception), repr(bad), bad.label, json.dumps(backup.nightly(NOW, None, bad, self.root))):
            self.assertNotIn('wrong-token', text)

    def test_the_gcs_bucket_variable_wins_over_the_s3_ones(self):
        env = {'BACKUP_GCS_BUCKET': 'b-gcs', 'BACKUP_GCS_TOKEN': 't', 'BACKUP_BUCKET': 'b-s3'}
        with patch.dict(os.environ, env):
            t = backup.target()
        self.assertEqual((type(t), t.bucket), (backup.GCSTarget, 'b-gcs'))


class HourlyDecisionRecords(_Vol):
    """#1793: hourly decision-record backups (desk.sqlite, state.json, *.jsonl*) to hourly/YYYY-MM-DDTHH.tar.gz."""

    def setUp(self):
        super().setUp()
        live = self.root / 'lab-live'
        con = sqlite3.connect(live / 'desk.sqlite')
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('CREATE TABLE decision_traces(id INTEGER PRIMARY KEY, order_id TEXT)')
        con.execute("INSERT INTO decision_traces(order_id) VALUES('lab-open-1')")
        con.commit()
        con.close()
        (live / 'decision_trace.jsonl').write_text('{"order_id": "lab-open-1"}\n')
        (live / 'fill_splits.jsonl').write_text('{"id": "f1", "sleeve": "etf-sma-trend"}\n')

    def test_run_hourly_copies_decision_records_and_prunes_beyond_48(self):
        backup.run(self.target, self.root, NOW)  # daily under volume/ stays untouched
        out = backup.run_hourly(self.target, self.root, NOW)
        self.assertEqual(out['key'], 'hourly/2026-09-27T06.tar.gz')
        m = backup.verify(self.bucket / out['key'])
        paths = [f['path'] for f in m['files']]
        self.assertEqual(paths, ['lab-live/desk.sqlite', 'lab-live/state.json', 'lab-live/activity.jsonl',
                                 'lab-live/decision_trace.jsonl', 'lab-live/fill_splits.jsonl'])
        self.assertEqual(next(f['integrity'] for f in m['files'] if f['path'] == 'lab-live/desk.sqlite'), 'ok')
        for h in range(50):
            last = backup.run_hourly(self.target, self.root, NOW + dt.timedelta(hours=h + 1))
        keys = [r['key'] for r in backup.hourlies(self.target)]
        self.assertEqual(len(keys), backup.HOURLY_KEEP)
        self.assertEqual(last['hourlies'], backup.HOURLY_KEEP)
        self.assertEqual(len(backup.dailies(self.target)), 1)

    def test_hourly_schedule_and_timed_restore_drill(self):
        first = backup.hourly(NOW, None, self.target, self.root)
        self.assertEqual((first['status'], first['attempt']), ('started', 1))
        backup._HOURLY_RUN['thread'].join(30)
        same_hour = backup.hourly(NOW + dt.timedelta(minutes=10), None, self.target, self.root)
        self.assertEqual(same_hour['status'], 'idle')
        self.assertEqual(same_hour['last_ok']['key'], 'hourly/2026-09-27T06.tar.gz')
        next_hour = backup.hourly(NOW + dt.timedelta(hours=1), None, self.target, self.root)
        self.assertEqual(next_hour['status'], 'started')
        backup._HOURLY_RUN['thread'].join(30)
        drilled = backup.drill(tgt=self.target, hourly=True)
        self.assertEqual(drilled['key'], 'hourly/2026-09-27T07.tar.gz')
        self.assertEqual(drilled['fence_status'], 'restored')
        self.assertEqual(drilled['databases']['desk.sqlite'], {'integrity': 'ok', 'rows': {'decision_traces': 1}})
        self.assertGreaterEqual(drilled['restore_seconds'], 0.0)


if __name__ == '__main__':
    unittest.main()
