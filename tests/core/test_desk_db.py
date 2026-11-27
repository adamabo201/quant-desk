"""The desk database (lab/core/desk_db.py, ADR 0028): migrations and the step-1 import of the append-only logs."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from lab.core import desk_db


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.live = Path(self.tmp.name) / 'live'
        self.live.mkdir()
        self.db = self.live / 'desk.sqlite'

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text, mode='a'):
        p = self.live / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open(mode, encoding='utf-8', newline='\n') as f:
            f.write(text)
        return p

    def rows(self, stream=None):
        con = sqlite3.connect(self.db)
        try:
            q = 'SELECT stream, at, body, original FROM records' + (' WHERE stream = ?' if stream else '') + ' ORDER BY id'
            return con.execute(q, (stream,) if stream else ()).fetchall()
        finally:
            con.close()


class Migrations(Base):
    def test_applies_once_and_records_checksum(self):
        con = desk_db.connect(self.db)
        self.assertEqual(desk_db.migrate(con), [])  # connect applied them; a second run applies nothing
        applied = con.execute('SELECT version, name, sha256 FROM schema_migrations ORDER BY version').fetchall()
        self.assertEqual([(v, n, sha) for v, n, sha in applied],
                         [(v, n, desk_db._sha(sql.encode())) for v, n, sql in desk_db.migrations()])
        self.assertEqual(applied[0][:2], (1, 'records'))
        self.assertEqual(con.execute('PRAGMA foreign_keys').fetchone()[0], 1)
        self.assertEqual(con.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        con.close()

    def test_changed_applied_migration_is_refused(self):
        folder = Path(self.tmp.name) / 'm'
        folder.mkdir()
        (folder / '0001_t.sql').write_text('CREATE TABLE t(x INTEGER) STRICT;')
        desk_db.connect(self.db, folder).close()
        (folder / '0001_t.sql').write_text('CREATE TABLE t(x INTEGER, y INTEGER) STRICT;')
        with self.assertRaisesRegex(desk_db.MigrationError, 'changed after it was applied'):
            desk_db.connect(self.db, folder)

    def test_database_newer_than_code_is_refused(self):
        folder = Path(self.tmp.name) / 'm'
        folder.mkdir()
        (folder / '0001_t.sql').write_text('CREATE TABLE t(x INTEGER) STRICT;')
        (folder / '0002_u.sql').write_text('CREATE TABLE u(x INTEGER) STRICT;')
        desk_db.connect(self.db, folder).close()
        (folder / '0002_u.sql').unlink()  # a rollback to code without step 2
        with self.assertRaisesRegex(desk_db.MigrationError, 'does not know'):
            desk_db.connect(self.db, folder)

    def test_missing_lower_version_is_applied_after_a_higher_one(self):
        # Two PRs that each add a migration (#2497's 0007, #2554's 0008): a database at 6 takes both in version order,
        # and one that somehow holds 8 but not 7 gets 7 on the next connect, since applied versions are a set, not a max.
        folder = Path(self.tmp.name) / 'm'
        folder.mkdir()
        (folder / '0001_t.sql').write_text('CREATE TABLE t(x INTEGER) STRICT;')
        desk_db.connect(self.db, folder).close()
        (folder / '0002_u.sql').write_text('CREATE TABLE u(x INTEGER) STRICT;')
        (folder / '0003_v.sql').write_text('CREATE TABLE v(x INTEGER) STRICT;')
        con = desk_db.connect(self.db, folder)
        self.assertEqual([r[0] for r in con.execute('SELECT version FROM schema_migrations ORDER BY rowid')], [1, 2, 3])
        con.executescript('DROP TABLE u; DELETE FROM schema_migrations WHERE version = 2;')
        self.assertEqual(desk_db.migrate(con, folder), [2])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'u'").fetchone()[0], 1)
        con.close()

    def test_failed_migration_leaves_nothing(self):
        folder = Path(self.tmp.name) / 'm'
        folder.mkdir()
        (folder / '0001_t.sql').write_text('CREATE TABLE t(x INTEGER) STRICT; CREATE TABLE t(y INTEGER);')
        with self.assertRaises(sqlite3.OperationalError):
            desk_db.connect(self.db, folder)
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 't'").fetchone()[0], 0)
        self.assertEqual(con.execute('SELECT COUNT(*) FROM schema_migrations').fetchone()[0], 0)
        con.close()

    def test_two_processes_racing_a_new_migration_apply_it_once(self):
        # Web and trader (DESK_PROCESS=split) start together after a release that adds a migration: the trader reads
        # schema_migrations, then the web process applies the migration before the trader takes the write lock.
        folder = Path(self.tmp.name) / 'm'
        folder.mkdir()
        (folder / '0001_t.sql').write_text('CREATE TABLE t(x INTEGER) STRICT;')
        desk_db.connect(self.db, folder).close()
        (folder / '0002_u.sql').write_text('CREATE TABLE u(x INTEGER) STRICT;')
        web = sqlite3.connect(self.db, timeout=10)
        won = []

        class Trader(sqlite3.Connection):
            def execute(self, sql, *args):
                cur = super().execute(sql, *args)
                if sql == 'SELECT version, sha256 FROM schema_migrations' and not won:
                    won.append(desk_db.migrate(web, folder))  # the other process, between the read and the lock
                return cur

        trader = sqlite3.connect(self.db, timeout=10, factory=Trader)
        try:
            self.assertEqual(desk_db.migrate(trader, folder), [])
            self.assertEqual(won, [[2]])
            self.assertEqual(trader.execute('SELECT version FROM schema_migrations ORDER BY version').fetchall(),
                             [(1,), (2,)])
            self.assertFalse(trader.in_transaction)
        finally:
            trader.close()
            web.close()

    def test_gap_or_bad_name_is_refused(self):
        folder = Path(self.tmp.name) / 'm'
        folder.mkdir()
        (folder / '0002_t.sql').write_text('SELECT 1;')
        with self.assertRaisesRegex(desk_db.MigrationError, 'without gaps'):
            desk_db.migrations(folder)
        (folder / 'x.sql').write_text('SELECT 1;')
        with self.assertRaisesRegex(desk_db.MigrationError, 'NNNN_name'):
            desk_db.migrations(folder)

    def test_records_are_append_only_and_strict(self):
        con = desk_db.connect(self.db)
        con.execute("INSERT INTO records(stream, at, body, digest, source, imported_at) VALUES ('s', NULL, '{}', ?, 'f', 'now')",
                    ('a' * 64,))
        con.commit()
        for sql in ("UPDATE records SET stream = 't'", 'DELETE FROM records'):
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'append-only'):
                con.execute(sql)
        for body, digest in (('{bad', 'b' * 64), ('{}', 'short'), ('{}', 'a' * 64)):  # not JSON; bad digest; duplicate
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("INSERT INTO records(stream, body, digest, source, imported_at) VALUES ('s', ?, ?, 'f', 'n')",
                            (body, digest))
        con.close()


class Import(Base):
    def test_incremental_import_whole_lines_only(self):
        self.write('activity.jsonl', '{"at": "2026-10-01T00:00:00Z", "kind": "a"}\n{"at": "2026-10-01T00:01:00Z", "ki')
        r = desk_db.import_logs(self.live)
        self.assertEqual((r['added'], r['errors']), (1, {}))
        self.write('activity.jsonl', 'nd": "b"}\n')  # the writer finishes the torn line
        r = desk_db.import_logs(self.live)
        self.assertEqual(r['added'], 1)
        self.assertEqual([json.loads(b)['kind'] for _, _, b, _ in self.rows()], ['a', 'b'])
        self.assertEqual([a for _, a, _, _ in self.rows()], ['2026-10-01T00:00:00Z', '2026-10-01T00:01:00Z'])
        self.assertEqual(desk_db.import_logs(self.live)['added'], 0)  # nothing new

    def test_rewritten_file_adds_only_unseen_lines(self):
        lines = [json.dumps({'at': f't{i}', 'n': i}) + '\n' for i in range(6)]
        self.write('activity.jsonl', ''.join(lines[:4]))
        desk_db.import_logs(self.live)
        self.write('activity.jsonl', ''.join(lines[2:]), mode='w')  # activity.log keeps the newest lines only
        r = desk_db.import_logs(self.live)
        self.assertEqual(r['added'], 2)
        self.assertEqual([json.loads(b)['n'] for _, _, b, _ in self.rows()], [0, 1, 2, 3, 4, 5])

    def test_rotated_file_is_the_same_stream_and_read_first(self):
        self.write('decision_trace.1.jsonl', '{"n": 1}\n')
        self.write('decision_trace.jsonl', '{"n": 2}\n')
        self.write('notifications/events.1.jsonl', '{"id": "e1"}\n')
        desk_db.import_logs(self.live)
        self.assertEqual([(s, json.loads(b)) for s, _, b, _ in self.rows('decision_trace')],
                         [('decision_trace', {'n': 1}), ('decision_trace', {'n': 2})])
        self.assertEqual(len(self.rows('notifications/events')), 1)

    def test_archive_and_warm_are_not_logs(self):
        self.write('archive/signals-1.jsonl', '{"a": 1}\n')
        self.write('warm/x.jsonl', '{"a": 1}\n')
        self.assertEqual(desk_db.import_logs(self.live)['files'], 0)

    def test_bad_lines_are_rejected_not_dropped(self):
        self.write('probes.jsonl', '[1]\nnot json\n{"ok": 1}\n\n')
        r = desk_db.import_logs(self.live)
        self.assertEqual((r['added'], r['rejected']), (1, 2))
        con = sqlite3.connect(self.db)
        self.assertEqual(sorted(x for x, in con.execute('SELECT line FROM import_rejects')), ['[1]', 'not json'])
        con.close()
        self.assertEqual(desk_db.import_logs(self.live)['rejected'], 0)  # once each

    def test_reconciliation_day_verdicts_are_records_every_version_kept(self):
        # #2816: /api/system serves the newest 28 days only; the forward studies need every day, through the warehouse.
        day = {'day': '2026-11-17', 'recorded_at': '2026-11-18T01:05:00Z', 'status': 'partial', 'clean': False,
               'cash': {'residual': 1.25}}
        self.write('reconciliation/2026-11-17.json', json.dumps(day), mode='w')
        self.write('reconciliation/2026-11-18.json', json.dumps({**day, 'day': '2026-11-18', 'status': 'complete',
                                                                 'clean': True, 'recorded_at': '2026-11-19T01:05:00Z'}), mode='w')
        self.write('reconciliation/bad.json', '[1]', mode='w')
        r = desk_db.import_logs(self.live)
        self.assertEqual((r['added'], r['rejected']), (2, 1))
        rows = self.rows('reconciliation')
        self.assertEqual([(at, json.loads(body)['day']) for _, at, body, _ in rows],
                         [('2026-11-18T01:05:00Z', '2026-11-17'), ('2026-11-19T01:05:00Z', '2026-11-18')])
        self.assertEqual(desk_db.import_logs(self.live)['added'], 0)   # read again: nothing new
        self.write('reconciliation/2026-11-17.json', json.dumps({**day, 'status': 'complete', 'clean': True,
                                                                 'recorded_at': '2026-11-18T02:05:00Z'}), mode='w')
        self.assertEqual(desk_db.import_logs(self.live)['added'], 1)   # re-judged: the new version beside the old
        self.assertEqual([json.loads(b)['status'] for _, _, b, _ in self.rows('reconciliation')],
                         ['partial', 'complete', 'complete'])
        # #3560: a day settled by a late fee keeps its first recorded_at; its settlement's time orders it after that one,
        # so the newest by ``at`` is the settled verdict, the first one still inside it
        first = {**day, 'day': '2026-11-18', 'status': 'complete', 'clean': False, 'recorded_at': '2026-11-19T01:05:00Z',
                 'cash': {'residual': -0.25}}
        self.write('reconciliation/2026-11-18.json', json.dumps(first), mode='w')
        self.assertEqual(desk_db.import_logs(self.live)['added'], 1)
        self.write('reconciliation/2026-11-18.json', json.dumps({**first, 'clean': True, 'cash': {'residual': 0.0}, 'original': first,
                                                                 'settled': {'reason': 'fee_published_late',
                                                                             'at': '2026-11-20T08:00:00Z'}}), mode='w')
        self.assertEqual(desk_db.import_logs(self.live)['added'], 1)
        con = sqlite3.connect(self.db)
        try:
            at, body = con.execute("SELECT at, body FROM records WHERE stream = 'reconciliation' AND "
                                   "json_extract(body, '$.day') = '2026-11-18' ORDER BY at DESC, id DESC LIMIT 1").fetchone()
        finally:
            con.close()
        self.assertEqual((at, json.loads(body)['clean'], json.loads(body)['original']['clean']), ('2026-11-20T08:00:00Z', True, False))
        # A pass reads only the files that changed since this process imported them; a restart reads all once more.
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(desk_db.import_snapshots(con, self.live), {'added': 0, 'rejected': 0, 'skipped': 3})
            path = self.live / 'reconciliation' / '2026-11-18.json'
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000_000))  # touched, same bytes
            self.assertEqual(desk_db.import_snapshots(con, self.live), {'added': 0, 'rejected': 0, 'skipped': 2})
            desk_db._SNAPSHOTS_SEEN.clear()  # a new process remembers nothing
            self.assertEqual(desk_db.import_snapshots(con, self.live), {'added': 0, 'rejected': 0, 'skipped': 0})
        finally:
            con.close()
        self.write('reconciliation/2026-11-19.json', json.dumps({'status': 'failed'}), mode='w')  # no day, no time inside
        desk_db.import_logs(self.live)
        self.assertEqual([at for _, at, _, _ in self.rows('reconciliation')][-1], '2026-11-19')  # placed by its file name

    def test_wal_checkpoint_executed_when_bytes_imported(self):
        from unittest.mock import patch
        self.write('activity.jsonl', '{"at": "2026-10-01T00:00:00Z", "kind": "a"}\n')
        executed = []

        class TrackingConnection(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                if 'wal_checkpoint' in sql:
                    executed.append(sql)
                return super().execute(sql, *args, **kwargs)

        orig_connect = sqlite3.connect

        def connect_factory(*a, **k):
            k['factory'] = TrackingConnection
            return orig_connect(*a, **k)

        with patch('sqlite3.connect', side_effect=connect_factory):
            r = desk_db.import_logs(self.live)
            self.assertEqual(r['added'], 1)
            self.assertIn('PRAGMA wal_checkpoint(PASSIVE)', executed)

    def test_nan_becomes_null_and_the_line_is_kept(self):
        self.write('valuations.jsonl', '{"nav": NaN, "note": "NaN in text"}\n{"note": "NaN in text only"}\n')
        desk_db.import_logs(self.live)
        (_, _, body, original), (_, _, body2, original2) = self.rows()
        self.assertEqual(json.loads(body), {'nav': None, 'note': 'NaN in text'})
        self.assertEqual(original, '{"nav": NaN, "note": "NaN in text"}')
        self.assertEqual((body2, original2), ('{"note": "NaN in text only"}', None))

    def test_crlf_lines_match_lf_digests_and_strip_cr(self):
        (self.live / 'activity.jsonl').write_bytes(b'{"at": "t1", "n": 1}\r\nbad\r\n')
        r = desk_db.import_logs(self.live)
        self.assertEqual((r['added'], r['rejected']), (1, 1))
        self.assertEqual(self.rows(), [('activity', 't1', '{"at": "t1", "n": 1}', None)])
        (self.live / 'activity.jsonl').write_bytes(b'{"at": "t1", "n": 1}\n')
        self.assertEqual(desk_db.import_logs(self.live)['added'], 0)

    def test_budget_spreads_a_large_import_over_passes(self):
        self.write('activity.jsonl', ''.join(json.dumps({'n': i}) + '\n' for i in range(100)))
        r = desk_db.import_logs(self.live, max_bytes=300)
        self.assertTrue(r['behind'])
        self.assertLess(r['added'], 100)
        while desk_db.import_logs(self.live, max_bytes=300)['behind']:
            pass
        self.assertEqual(len(self.rows()), 100)

    def test_status_and_verify(self):
        self.write('activity.jsonl', '{"at": "t1"}\n')
        desk_db.import_logs(self.live)
        s = desk_db.status(self.db)
        self.assertEqual(s['streams'], {'activity': {'rows': 1, 'newest': 't1'}})
        self.assertEqual((s['cursors'], s['rejects'], s['migrations']), ({'activity.jsonl': 13}, 0, [v for v, _, _ in desk_db.migrations()]))
        self.assertEqual(desk_db.verify(self.db), [])


class Read(Base):
    def test_missing_streams_and_pages(self):
        self.assertEqual(desk_db.read_records(self.db), {'status': 'missing'})
        self.assertFalse(self.db.exists())  # a read never creates the file
        self.write('activity.jsonl', ''.join(json.dumps({'at': f'2026-10-0{i}', 'n': i}) + '\n' for i in range(1, 6)))
        desk_db.import_logs(self.live)
        self.assertEqual(desk_db.read_records(self.db)['streams'], [{'stream': 'activity', 'rows': 5, 'newest': '2026-10-05'}])
        p1 = desk_db.read_records(self.db, 'activity', limit=2)
        self.assertEqual([r['body']['n'] for r in p1['records']], [5, 4])
        p2 = desk_db.read_records(self.db, 'activity', before=p1['next'], limit=2)
        self.assertEqual([r['body']['n'] for r in p2['records']], [3, 2])
        p3 = desk_db.read_records(self.db, 'activity', before=p2['next'], limit=2)
        self.assertEqual(([r['body']['n'] for r in p3['records']], p3['next']), ([1], None))
        since = desk_db.read_records(self.db, 'activity', since='2026-10-04')
        self.assertEqual([r['body']['n'] for r in since['records']], [5, 4])

    def test_api_route(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'terminal'))
        import service
        self.write('probes.jsonl', '{"at": "t1"}\n')
        desk_db.import_logs(self.live)
        self.assertEqual(service.api_records('stream=probes', self.db)[1]['records'][0]['body'], {'at': 't1'})
        self.assertEqual(service.api_records('', self.db)[1]['streams'][0]['stream'], 'probes')
        for q, code in (('limit=0', 'bad_limit'), ('limit=501', 'bad_limit'), ('before=0', 'bad_before'),
                        ('stream=A%3B', 'bad_stream'), ('since=x%27', 'bad_since'), ('foo=1', 'bad_query')):
            self.assertEqual(service.api_records(q, self.db), (400, {'error': code}), q)
        self.assertIn('/api/records', service.Handler.QUERY_API)


class ActivityFeed(Base):
    def test_recent_merges_unimported_tail_and_sqlite_history_without_duplicates(self):
        from unittest.mock import patch
        from lab.core import activity

        lines = [json.dumps({'at': f'2026-10-25T10:0{i}:00Z', 'kind': 'trade' if i % 2 == 0 else 'info', 'n': i}) + '\n' for i in range(1, 4)]
        self.write('activity.jsonl', ''.join(lines))
        desk_db.import_logs(self.live)

        line4 = json.dumps({'at': '2026-10-25T10:04:00Z', 'kind': 'trade', 'n': 4}) + '\n'
        self.write('activity.jsonl', line4)

        with patch.object(activity, 'LOG', self.live / 'activity.jsonl'):
            res = activity.recent(limit=10)
            self.assertEqual([r['n'] for r in res], [4, 3, 2, 1])
            ids = [r['id'] for r in res]
            self.assertEqual(len(ids), len(set(ids)))

            # Truncating activity.jsonl so it only holds line 4 retains older records from desk.sqlite
            self.write('activity.jsonl', line4, mode='w')
            res2 = activity.recent(limit=10)
            self.assertEqual([r['n'] for r in res2], [4, 3, 2, 1])
            ids2 = [r['id'] for r in res2]
            self.assertEqual(len(ids2), len(set(ids2)))
            self.assertEqual(ids, ids2)

            # Filtering by kinds works across un-imported lines and desk.sqlite
            trades = activity.recent(limit=10, kinds={'trade'})
            self.assertEqual([r['n'] for r in trades], [4, 2])

            # Deleting activity.jsonl falls back to desk.sqlite alone
            (self.live / 'activity.jsonl').unlink()
            res3 = activity.recent(limit=10)
            self.assertEqual([r['n'] for r in res3], [3, 2, 1])

    def test_recent_falls_back_when_desk_sqlite_missing_or_corrupt(self):
        from unittest.mock import patch
        from lab.core import activity

        line = json.dumps({'at': '2026-10-25T10:00:00Z', 'kind': 'info', 'msg': 'hello'}) + '\n'
        self.write('activity.jsonl', line)

        with patch.object(activity, 'LOG', self.live / 'activity.jsonl'):
            self.assertFalse(self.db.exists())
            res = activity.recent(limit=10)
            self.assertEqual([r['msg'] for r in res], ['hello'])

            self.db.write_text('corrupt db file not sqlite')
            res2 = activity.recent(limit=10)
            self.assertEqual([r['msg'] for r in res2], ['hello'])


class VetoesReader(Base):
    def test_read_merges_unimported_tail_and_sqlite_history_without_duplicates(self):
        from lab.analyst import vetoes

        started = {'schema': 1, 'type': 'recording_started', 'at': '2026-10-25T10:00:00Z'}
        v1 = {'schema': 1, 'type': 'veto', 'veto_id': 'vt-1', 'idea_id': 'idea-1', 'symbol': 'AAPL', 'reason_code': 'analyst_veto', 'at': '2026-10-25T10:01:00Z'}
        v2 = {'schema': 1, 'type': 'veto', 'veto_id': 'vt-2', 'idea_id': 'idea-2', 'symbol': 'TSLA', 'reason_code': 'short_refused', 'at': '2026-10-25T10:02:00Z'}
        lines = [json.dumps(r) + '\n' for r in (started, v1, v2)]
        self.write('vetoes.jsonl', ''.join(lines))
        desk_db.import_logs(self.live)

        v3 = {'schema': 1, 'type': 'veto', 'veto_id': 'vt-3', 'idea_id': 'idea-3', 'symbol': 'MSFT', 'reason_code': 'analyst_veto', 'at': '2026-10-25T10:03:00Z'}
        self.write('vetoes.jsonl', json.dumps(v3) + '\n')

        rows = vetoes._read_rows(self.live)
        self.assertEqual([r.get('veto_id') for r in rows if r.get('type') == 'veto'], ['vt-1', 'vt-2', 'vt-3'])

        state = vetoes.read(self.live)
        self.assertEqual(state['started'], '2026-10-25T10:00:00Z')
        self.assertEqual(list(state['vetoes'].keys()), ['vt-1', 'vt-2', 'vt-3'])

        # Truncating vetoes.jsonl so it only holds v3 retains older records from desk.sqlite
        self.write('vetoes.jsonl', json.dumps(v3) + '\n', mode='w')
        rows2 = vetoes._read_rows(self.live)
        self.assertEqual([r.get('veto_id') for r in rows2 if r.get('type') == 'veto'], ['vt-1', 'vt-2', 'vt-3'])
        state2 = vetoes.read(self.live)
        self.assertEqual(state2['started'], '2026-10-25T10:00:00Z')
        self.assertEqual(list(state2['vetoes'].keys()), ['vt-1', 'vt-2', 'vt-3'])

        # Appending duplicate of v2 to file does not duplicate records in _read_rows or state
        self.write('vetoes.jsonl', json.dumps(v2) + '\n', mode='a')
        rows_dup = vetoes._read_rows(self.live)
        self.assertEqual([r.get('veto_id') for r in rows_dup if r.get('type') == 'veto'], ['vt-1', 'vt-2', 'vt-3'])

        # Deleting vetoes.jsonl falls back to desk.sqlite alone
        (self.live / 'vetoes.jsonl').unlink()
        rows3 = vetoes._read_rows(self.live)
        self.assertEqual([r.get('veto_id') for r in rows3 if r.get('type') == 'veto'], ['vt-1', 'vt-2'])
        state3 = vetoes.read(self.live)
        self.assertEqual(list(state3['vetoes'].keys()), ['vt-1', 'vt-2'])

    def test_read_falls_back_when_desk_sqlite_missing_or_corrupt(self):
        from lab.analyst import vetoes

        started = {'schema': 1, 'type': 'recording_started', 'at': '2026-10-25T10:00:00Z'}
        v1 = {'schema': 1, 'type': 'veto', 'veto_id': 'vt-1', 'idea_id': 'idea-1', 'symbol': 'AAPL', 'reason_code': 'analyst_veto', 'at': '2026-10-25T10:01:00Z'}
        self.write('vetoes.jsonl', ''.join(json.dumps(r) + '\n' for r in (started, v1)))

        self.assertFalse(self.db.exists())
        state = vetoes.read(self.live)
        self.assertEqual(list(state['vetoes'].keys()), ['vt-1'])

        self.db.write_text('corrupt db file not sqlite')
        state2 = vetoes.read(self.live)
        self.assertEqual(list(state2['vetoes'].keys()), ['vt-1'])

    def test_read_scores_merges_unimported_tail_and_sqlite_history_without_duplicates(self):
        from lab.analyst import vetoes

        sc1 = {'schema': 1, 'type': 'score', 'veto_id': 'vt-1', 'status': 'scored', 'scored_at': '2026-10-25T12:00:00Z', 'return_pct': -2.5}
        sc2 = {'schema': 1, 'type': 'score', 'veto_id': 'vt-2', 'status': 'scored', 'scored_at': '2026-10-25T12:01:00Z', 'return_pct': 1.0}
        self.write('veto_scores.jsonl', ''.join(json.dumps(s) + '\n' for s in (sc1, sc2)))
        desk_db.import_logs(self.live)

        sc3 = {'schema': 1, 'type': 'score', 'veto_id': 'vt-3', 'status': 'scored', 'scored_at': '2026-10-25T12:02:00Z', 'return_pct': -0.5}
        self.write('veto_scores.jsonl', json.dumps(sc3) + '\n')

        scores = vetoes.read_scores(self.live)
        self.assertEqual([s['veto_id'] for s in scores], ['vt-1', 'vt-2', 'vt-3'])

        # read() indexes scores from both SQLite and unimported file tail
        state = vetoes.read(self.live)
        self.assertEqual(set(state['scores'].keys()), {'vt-1', 'vt-2', 'vt-3'})

        # Deleting veto_scores.jsonl falls back to desk.sqlite alone
        (self.live / 'veto_scores.jsonl').unlink()
        scores_db = vetoes.read_scores(self.live)
        self.assertEqual([s['veto_id'] for s in scores_db], ['vt-1', 'vt-2'])
        state_db = vetoes.read(self.live)
        self.assertEqual(set(state_db['scores'].keys()), {'vt-1', 'vt-2'})

        # Appending duplicate line to flat file does not duplicate records
        self.write('veto_scores.jsonl', json.dumps(sc2) + '\n')
        scores_dedup = vetoes.read_scores(self.live)
        self.assertEqual([s['veto_id'] for s in scores_dedup], ['vt-1', 'vt-2'])


class DecisionTraceReader(Base):
    def test_read_merges_unimported_tail_and_sqlite_history_without_duplicates(self):
        from lab.trading import decision_trace

        t1 = {
            'schema': 1, 'trace_id': 'dt-1', 'decided_at': '2026-10-25T10:00:00Z',
            'sleeve': 'etf-sma-trend', 'status': 'decided',
            'decision': {'symbol': 'SPY', 'reason_code': 'hold'},
        }
        t2 = {
            'schema': 1, 'trace_id': 'dt-2', 'decided_at': '2026-10-25T10:01:00Z',
            'sleeve': 'crypto-trend', 'status': 'sent',
            'decision': {'symbol': 'BTC/USD', 'reason_code': 'enter'},
        }
        self.write('decision_trace.1.jsonl', json.dumps(t1) + '\n')
        self.write('decision_trace.jsonl', json.dumps(t2) + '\n')
        desk_db.import_logs(self.live)

        t3 = {
            'schema': 1, 'trace_id': 'dt-3', 'decided_at': '2026-10-25T10:02:00Z',
            'sleeve': 'etf-tsmom-ls', 'status': 'decided',
            'decision': {'symbol': 'QQQ', 'reason_code': 'rebalance'},
        }
        self.write('decision_trace.jsonl', json.dumps(t3) + '\n')

        # Read merges SQLite history (dt-1, dt-2) and live tail (dt-3)
        traces = decision_trace.read(self.live)
        self.assertEqual([t['trace_id'] for t in traces], ['dt-1', 'dt-2', 'dt-3'])
        self.assertEqual(decision_trace.read_traces(self.live), traces)
        self.assertEqual(set(decision_trace.latest_by_sleeve(self.live).keys()), {'etf-sma-trend', 'crypto-trend', 'etf-tsmom-ls'})
        summary = decision_trace.trace_summary(self.live)
        self.assertEqual(summary['total'], 3)
        self.assertEqual(summary['by_status']['decided'], 2)
        self.assertEqual(summary['by_status']['sent'], 1)

        # Deleting flat files falls back to SQLite seamlessly
        (self.live / 'decision_trace.1.jsonl').unlink()
        (self.live / 'decision_trace.jsonl').unlink()
        traces_db_only = decision_trace.read(self.live)
        self.assertEqual([t['trace_id'] for t in traces_db_only], ['dt-1', 'dt-2'])

        # Appending duplicate line to flat file does not duplicate records or bump attempts
        self.write('decision_trace.jsonl', json.dumps(t2) + '\n')
        traces_dedup = decision_trace.read(self.live)
        self.assertEqual([t['trace_id'] for t in traces_dedup], ['dt-1', 'dt-2'])
        rec_dt2 = next(t for t in traces_dedup if t['trace_id'] == 'dt-2')
        self.assertEqual(rec_dt2.get('attempts', 1), 1)

    def test_read_falls_back_when_desk_sqlite_missing_or_corrupt(self):
        from lab.trading import decision_trace

        t1 = {
            'schema': 1, 'trace_id': 'dt-1', 'decided_at': '2026-10-25T10:00:00Z',
            'sleeve': 'etf-sma-trend', 'status': 'decided',
            'decision': {'symbol': 'SPY', 'reason_code': 'hold'},
        }
        self.write('decision_trace.jsonl', json.dumps(t1) + '\n')

        self.assertFalse(self.db.exists())
        self.assertEqual([t['trace_id'] for t in decision_trace.read(self.live)], ['dt-1'])

        self.db.write_text('corrupt db file not sqlite')
        self.assertEqual([t['trace_id'] for t in decision_trace.read(self.live)], ['dt-1'])


class RetrosReader(Base):
    def test_read_merges_unimported_tail_and_sqlite_history_without_duplicates(self):
        from lab.analyst import retros

        r1 = {'schema': 1, 'retro_id': 'rt-1', 'subject': 'analyst_veto', 'period': '2026-W40', 'observation': 'first'}
        r2 = {'schema': 1, 'retro_id': 'rt-2', 'subject': 'analyst_veto', 'period': '2026-W41', 'observation': 'second'}
        self.write('retros.jsonl', ''.join(json.dumps(r) + '\n' for r in (r1, r2)))
        desk_db.import_logs(self.live)

        r3 = {'schema': 1, 'retro_id': 'rt-3', 'subject': 'analyst_veto', 'period': '2026-W42', 'observation': 'third'}
        self.write('retros.jsonl', json.dumps(r3) + '\n')

        # Read merges SQLite history (rt-1, rt-2) and live tail (rt-3)
        res = retros.read(self.live)
        self.assertEqual(list(res.keys()), ['rt-1', 'rt-2', 'rt-3'])
        self.assertEqual(res['rt-1']['observation'], 'first')

        # Deleting retros.jsonl falls back to desk.sqlite seamlessly
        (self.live / 'retros.jsonl').unlink()
        res_db = retros.read(self.live)
        self.assertEqual(list(res_db.keys()), ['rt-1', 'rt-2'])

        # Appending duplicate line to flat file does not duplicate records
        self.write('retros.jsonl', json.dumps(r2) + '\n')
        res_dedup = retros.read(self.live)
        self.assertEqual(list(res_dedup.keys()), ['rt-1', 'rt-2'])

    def test_read_falls_back_when_desk_sqlite_missing_or_corrupt(self):
        from lab.analyst import retros

        r1 = {'schema': 1, 'retro_id': 'rt-1', 'subject': 'analyst_veto', 'period': '2026-W40'}
        self.write('retros.jsonl', json.dumps(r1) + '\n')

        self.assertFalse(self.db.exists())
        self.assertEqual(list(retros.read(self.live).keys()), ['rt-1'])

        self.db.write_text('corrupt db file not sqlite')
        self.assertEqual(list(retros.read(self.live).keys()), ['rt-1'])


class DriftReader(Base):
    def test_read_merges_unimported_tail_and_sqlite_history_without_duplicates(self):
        from lab.research import drift

        d1 = {'schema': 1, 'date': '2026-10-20', 'sleeve': 'sleeve-a', 'verdict': 'in_range'}
        d2 = {'schema': 1, 'date': '2026-10-21', 'sleeve': 'sleeve-a', 'verdict': 'watch'}
        self.write('drift.jsonl', ''.join(json.dumps(d) + '\n' for d in (d1, d2)))
        desk_db.import_logs(self.live)

        d3 = {'schema': 1, 'date': '2026-10-22', 'sleeve': 'sleeve-a', 'verdict': 'below'}
        self.write('drift.jsonl', json.dumps(d3) + '\n')

        # Read merges SQLite history (d1, d2) and live tail (d3)
        res = drift.read(self.live)
        self.assertEqual([r['date'] for r in res], ['2026-10-20', '2026-10-21', '2026-10-22'])
        v = drift.view(res)
        self.assertEqual(v['sleeve-a']['checked'], '2026-10-22')
        self.assertTrue(v['sleeve-a']['flag'])
        self.assertEqual(drift.latest(self.live), v)

        # Deleting drift.jsonl falls back to desk.sqlite alone
        (self.live / 'drift.jsonl').unlink()
        res_db = drift.read(self.live)
        self.assertEqual([r['date'] for r in res_db], ['2026-10-20', '2026-10-21'])
        self.assertEqual(drift.served(self.live)['sleeve-a']['checked'], '2026-10-21')

        # Appending duplicate line to flat file does not duplicate records
        self.write('drift.jsonl', json.dumps(d2) + '\n')
        res_dedup = drift.read(self.live)
        self.assertEqual([r['date'] for r in res_dedup], ['2026-10-20', '2026-10-21'])

    def test_read_falls_back_when_desk_sqlite_missing_or_corrupt(self):
        from lab.research import drift

        d1 = {'schema': 1, 'date': '2026-10-20', 'sleeve': 'sleeve-a', 'verdict': 'in_range'}
        self.write('drift.jsonl', json.dumps(d1) + '\n')

        self.assertFalse(self.db.exists())
        self.assertEqual([r['date'] for r in drift.read(self.live)], ['2026-10-20'])

        self.db.write_text('corrupt db file not sqlite')
        self.assertEqual([r['date'] for r in drift.read(self.live)], ['2026-10-20'])


class TypedMoneyEvidence(Base):
    """ADR 0028 step 5 (first part, #1583): valuations and fill splits projected from records, once each."""
    VAL = {'id': 'r1:etf-sma-trend', 'at': '2026-10-29T20:05:00Z', 'date': '2026-10-29', 'sleeve': 'etf-sma-trend',
           'status': 'ok', 'capital': 10000.0, 'capital_flow': 0.0, 'model_nav': 1.02, 'fill_nav': 1.01,
           'divergence': 0.01, 'fees': 0.12, 'fees_total': 3.4, 'killed': False}
    SPLIT = {'schema': 1, 'cid': 'c-1', 'order_id': 'o-1', 'submitted_at': '2026-10-29T14:31:00Z', 'symbol': 'SPY',
             'side': 'buy', 'kind': 'entry', 'status': 'accepted', 'ref_price': 580.5, 'split': {'etf-sma-trend': 1.0}}

    def typed(self, table):
        con = sqlite3.connect(self.db)
        try:
            con.row_factory = sqlite3.Row
            return [dict(r) for r in con.execute(f'SELECT * FROM {table} ORDER BY record_id')]
        finally:
            con.close()

    def test_valuations_and_splits_are_typed_once(self):
        self.write('valuations.jsonl', json.dumps(self.VAL) + '\n' + json.dumps({'at': 'x'}) + '\n')
        self.write('fill_splits.jsonl', json.dumps(self.SPLIT) + '\n')
        out = desk_db.import_logs(self.live)
        self.assertEqual(out['typed'], {'valuations': 1, 'fill_splits': 1})   # the line without id/sleeve stays raw
        [v] = self.typed('valuations')
        self.assertEqual((v['sleeve'], v['fill_nav'], v['divergence'], v['killed']), ('etf-sma-trend', 1.01, 0.01, 0))
        [s] = self.typed('fill_splits')
        self.assertEqual((s['symbol'], s['ref_price'], json.loads(s['split'])), ('SPY', 580.5, {'etf-sma-trend': 1.0}))
        con = desk_db.connect(self.db)
        try:
            self.assertEqual(desk_db.project_typed(con), {'valuations': 0, 'fill_splits': 0})
            with self.assertRaises(sqlite3.IntegrityError):
                with con:
                    con.execute('UPDATE valuations SET fill_nav = 2')
        finally:
            con.close()
        self.assertEqual(desk_db.verify(self.db), [])

    def test_job_tables_migrate_over_ones_the_jobs_created_first(self):
        con = sqlite3.connect(self.db)
        con.execute('''CREATE TABLE job_runs (id INTEGER PRIMARY KEY, job TEXT NOT NULL, started_at TEXT NOT NULL,
            day TEXT NOT NULL, status TEXT NOT NULL, triggers TEXT NOT NULL, model TEXT,
            tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0, output TEXT) STRICT''')
        con.execute("INSERT INTO job_runs(job, started_at, day, status, triggers) VALUES ('j', 't', 'd', 'idle', '[]')")
        con.commit()
        con.close()
        con = desk_db.connect(self.db)
        try:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM job_runs').fetchone()[0], 1)
            self.assertIn(4, [r[0] for r in con.execute('SELECT version FROM schema_migrations')])
            con.execute("INSERT INTO anomalies(job, at, check_name, subject, detail) VALUES ('j','t','c','s','{}')")
        finally:
            con.close()


class Job(unittest.TestCase):
    def test_scheduler_job_imports_and_fails_on_unreadable_log(self):
        from unittest.mock import patch
        import os
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {'LAB_LIVE_DIR': d}):
            from terminal import scheduler
            Path(d, 'activity.jsonl').write_text('{"a": 1}\n')
            self.assertEqual(scheduler.desk_db_job()['added'], 1)
            with patch.object(desk_db, 'import_file', side_effect=OSError('boom')):
                with self.assertRaisesRegex(RuntimeError, '1 log'):
                    scheduler.desk_db_job()


if __name__ == '__main__':
    unittest.main()
