"""The desk database (ADR 0028): one SQLite file, ``<LAB_LIVE_DIR>/desk.sqlite``, that becomes the trader's source of
truth in steps, so that nothing about this trader has to live in git once the repository is public.

**Schema.** Numbered SQL files in ``lab/core/migrations/`` (``NNNN_name.sql``), applied in order, each in one transaction
with its row in ``schema_migrations`` (version, name, sha256 of the file, when). A migration already applied whose
file changed is refused (``MigrationError``): a schema step is never edited, a new one is added. Every connection
turns on foreign keys and waits on a lock (``busy_timeout``); the file runs in WAL mode, so readers never block the
writer. The nightly volume backup (lab/core/backup.py) copies it with SQLite's backup API like every ``*.sqlite`` file.

**Step 1: the append-only logs (``import_logs``).** Every ``*.jsonl`` under ``LAB_LIVE_DIR`` (activity, valuations,
split records, decision traces, probes, vetoes, retros, analyst history, options, carry, notifications, ...) is read
into ``records``, one row per line, from the byte offset its cursor reached (``import_cursors``). The writers are not
touched: this job only reads their files, so no order path changes. Rules:

* A record is a complete line (ending in a newline) holding a JSON object; a torn last line waits for the next pass.
  A complete line that is not a JSON object goes to ``import_rejects`` with the reason, never silently dropped.
* ``records`` refuses UPDATE and DELETE (triggers) and keeps each line once per stream (``UNIQUE(stream, digest)``),
  so a file read again from the start (rotated, or rewritten to its newest lines as ``activity.jsonl`` is) adds only
  the lines it has not seen. Two byte-identical lines in one stream are one record; every writer stamps its lines.
* A rotated file (``decision_trace.1.jsonl``, ``notifications/events.1.jsonl``) is the same stream as its live file.
* At most ``MAX_BYTES`` are read per pass, so a first import of a large volume spreads over several passes.
* ``archive/`` (scanners' settled rows, already gzipped) and the caches are not logs and are not read.

Readers keep reading the files in step 1; step 2 serves the records read-only at ``/api/records``
(``read_records``) and then moves the readers to it (ADR 0028). CLI: ``python3 -m
lab.core.desk_db import`` (one pass now), ``status`` (rows per stream, cursors, rejects), ``verify`` (integrity check,
foreign keys, migration checksums).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

from lab.data.loaders import ROOT
from lab.paths import MIGRATIONS
from lab.core.clock import now_iso  # noqa: F401 - desk_db.now_iso, read across the desk

LIVE = Path(os.environ.get('LAB_LIVE_DIR', ROOT / 'data' / 'live'))
DB = LIVE / 'desk.sqlite'
MAX_BYTES = 16 << 20                 # read per pass, over all files: a first import of ~10 MB of logs fits in one pass
SKIP_DIRS = ('archive', 'warm')      # gzipped scanner archives; the warm-restart copies of display jobs (not records)
_MIGRATION = re.compile(r'^(\d{4})_([a-z0-9_]+)\.sql$')
_ROTATED = re.compile(r'\.\d+$')     # decision_trace.1 -> decision_trace
TIME_KEYS = ('at', 'ts', 'time')


class MigrationError(RuntimeError):
    """A migration file is missing, misnamed or changed after it was applied."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def migrations(folder: Path = MIGRATIONS) -> list[tuple[int, str, str]]:
    """``(version, name, sql)`` of every migration file, in order. Versions start at 1 and have no gaps."""
    out = []
    for p in sorted(folder.glob('*.sql')):
        m = _MIGRATION.match(p.name)
        if not m:
            raise MigrationError(f'{p.name}: not NNNN_name.sql')
        out.append((int(m.group(1)), m.group(2), p.read_text()))
    if [v for v, _, _ in out] != list(range(1, len(out) + 1)):
        raise MigrationError(f'versions must run 1..n without gaps: {[v for v, _, _ in out]}')
    return out


def migrate(con: sqlite3.Connection, folder: Path = MIGRATIONS) -> list[int]:
    """Apply every migration not applied yet, each in its own transaction with its ``schema_migrations`` row; return
    the versions applied. Refuses a database whose applied migrations no longer match their files, or that is newer
    than this code (a rollback): nothing is written then."""
    con.execute('CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, name TEXT NOT NULL, '
                'sha256 TEXT NOT NULL, applied_at TEXT NOT NULL) STRICT')
    files = migrations(folder)
    applied = {v: sha for v, sha in con.execute('SELECT version, sha256 FROM schema_migrations')}
    known = {v for v, _, _ in files}
    if set(applied) - known:
        raise MigrationError(f'database has migrations this code does not know: {sorted(set(applied) - known)}')
    for v, name, sql in files:
        if v in applied and applied[v] != _sha(sql.encode()):
            raise MigrationError(f'migration {v:04d}_{name} changed after it was applied; add a new migration instead')
    done = []
    for v, name, sql in files:
        if v in applied:
            continue
        # executescript commits any open transaction first, then runs the script as written: the BEGIN below makes
        # the schema step and its row one transaction (SQLite's DDL is transactional). The row goes in first, under
        # the write lock: another process (web and trader share this file) that applied it since the read above
        # makes this INSERT fail on the primary key, and the step is skipped instead of run twice.
        sha = _sha(sql.encode())
        try:
            con.executescript(f"BEGIN IMMEDIATE;\nINSERT INTO schema_migrations VALUES ({v}, '{name}', '{sha}', "
                              f"'{now_iso()}');\n{sql}\n;COMMIT;")
        except sqlite3.IntegrityError as e:
            if con.in_transaction:
                con.execute('ROLLBACK')
            row = con.execute('SELECT sha256 FROM schema_migrations WHERE version = ?', (v,)).fetchone()
            if row is None:
                raise
            if row[0] != sha:
                raise MigrationError(f'migration {v:04d}_{name} was applied by another process from a different file') from e
            continue
        except BaseException:
            if con.in_transaction:
                con.execute('ROLLBACK')
            raise
        done.append(v)
    return done


def connect(path: Path | None = None, folder: Path = MIGRATIONS) -> sqlite3.Connection:
    """The desk database at ``path`` (default ``DB``), migrated, with foreign keys on and WAL."""
    path = DB if path is None else Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    try:
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('PRAGMA busy_timeout=10000')
        migrate(con, folder)
        return con
    except BaseException:
        con.close()
        raise


# ------------------------------------------------------------------ step 1: the append-only logs


# ------------------------------------------------------------------ step 5 (first part): typed money evidence

def _real(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _text(v):
    return None if v is None else str(v)


def project_typed(con: sqlite3.Connection) -> dict:
    """Rows of ``valuations`` and ``fill_splits`` for every imported record that has none yet (ADR 0028 step 5,
    migration 0005); returns ``{valuations, fill_splits}`` added. Idempotent: a record is projected once (its
    ``record_id`` is the key); a line missing a key field is left out here and stays in ``records``."""
    added = {'valuations': 0, 'fill_splits': 0}
    with con:
        for rid, body in con.execute(
                "SELECT r.id, r.body FROM records r LEFT JOIN valuations v ON v.record_id = r.id "
                "WHERE r.stream = 'valuations' AND v.record_id IS NULL").fetchall():
            b = json.loads(body)
            if not (b.get('id') and b.get('at') and b.get('sleeve')):
                continue
            cur = con.execute('INSERT OR IGNORE INTO valuations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                rid, str(b['id']), str(b['at']), _text(b.get('date')), str(b['sleeve']), _text(b.get('status')),
                _real(b.get('capital')), _real(b.get('capital_flow')), _real(b.get('model_nav')),
                _real(b.get('fill_nav')), _real(b.get('divergence')), _real(b.get('fees')),
                _real(b.get('fees_total')), 1 if b.get('killed') else 0))
            added['valuations'] += cur.rowcount
        for rid, body in con.execute(
                "SELECT r.id, r.body FROM records r LEFT JOIN fill_splits s ON s.record_id = r.id "
                "WHERE r.stream = 'fill_splits' AND s.record_id IS NULL").fetchall():
            b = json.loads(body)
            split = b.get('split') if isinstance(b.get('split'), dict) else {}
            cur = con.execute('INSERT OR IGNORE INTO fill_splits VALUES (?,?,?,?,?,?,?,?,?,?)', (
                rid, _text(b.get('cid')), _text(b.get('order_id')), _text(b.get('submitted_at')),
                _text(b.get('symbol')), _text(b.get('side')), _text(b.get('kind')), _text(b.get('status')),
                _real(b.get('ref_price')), json.dumps(split)))
            added['fill_splits'] += cur.rowcount
    return added



def stream_of(rel: Path) -> str:
    """``analyst/history.jsonl`` -> ``analyst/history``; a rotated ``decision_trace.1.jsonl`` -> ``decision_trace``."""
    return _ROTATED.sub('', rel.with_suffix('').as_posix())


def log_files(live: Path) -> list[Path]:
    """Every ``*.jsonl`` under ``live`` outside ``SKIP_DIRS``, rotated files first (their lines are the older ones)."""
    if not live.exists():
        return []
    out = [p for p in live.rglob('*.jsonl') if p.is_file() and not p.is_symlink()
           and p.relative_to(live).parts[0] not in SKIP_DIRS]
    return sorted(out, key=lambda p: (stream_of(p.relative_to(live)), not _ROTATED.search(p.stem), p.name))


def _time(row: dict) -> str | None:
    for k in TIME_KEYS:
        if isinstance(row.get(k), str) and row[k]:
            return row[k]
    return None


def _nonfinite(text: str) -> bool:
    return 'NaN' in text or 'Infinity' in text


def _finite(v):
    """``v`` with every NaN or infinite float as None (strict JSON)."""
    if isinstance(v, float):
        return v if v == v and v not in (float('inf'), float('-inf')) else None
    if isinstance(v, dict):
        return {k: _finite(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_finite(x) for x in v]
    return v


def _head(f) -> str | None:
    f.seek(0)
    first = f.readline()
    return _sha(first) if first.endswith(b'\n') else None


def import_file(con: sqlite3.Connection, live: Path, path: Path, budget: int) -> dict:
    """Read ``path`` from its cursor into ``records`` (at most ``budget`` bytes, whole lines only), in one transaction
    with the new cursor. Returns ``{read, added, rejected, reset, cut}`` (``cut``: the budget ended the read)."""
    source = path.relative_to(live).as_posix()
    stream = stream_of(path.relative_to(live))
    cur = con.execute('SELECT "offset", head FROM import_cursors WHERE source = ?', (source,)).fetchone()
    with path.open('rb') as f:
        size = os.fstat(f.fileno()).st_size
        head = _head(f)
        offset, reset = (cur['offset'], False) if cur else (0, False)
        if cur and (size < offset or (cur['head'] is not None and head != cur['head'])):
            offset, reset = 0, True  # rotated or rewritten: read it all again; seen lines are skipped by digest
        f.seek(offset)
        chunk = f.read(max(0, min(budget, size - offset)))
    end = chunk.rfind(b'\n') + 1  # whole lines only: a torn last line waits for the writer to finish it
    lines, at = chunk[:end].split(b'\n')[:-1], now_iso()
    added = rejected = 0
    with con:
        for raw in lines:
            raw = raw.rstrip(b'\r')
            if not raw.strip():
                continue
            digest = _sha(raw)
            try:
                row = json.loads(raw)
                reason = None if isinstance(row, dict) else f'not a JSON object ({type(row).__name__})'
            except ValueError as e:  # also a line that is not UTF-8 (UnicodeDecodeError)
                row, reason = None, f'invalid JSON: {e}'[:200]
            if reason:
                rejected += con.execute('INSERT OR IGNORE INTO import_rejects(source, digest, reason, line, at) '
                                        'VALUES (?, ?, ?, ?, ?)',
                                        (source, digest, reason, raw.decode('utf-8', 'replace'), at)).rowcount
                continue
            text = raw.decode('utf-8')
            body, original = text, None
            if _nonfinite(text):
                try:
                    json.dumps(row, allow_nan=False, default=str)  # the word was only inside a string
                except ValueError:  # Python's NaN/Infinity is not JSON: the body gets null there, the line is kept
                    body, original = json.dumps(_finite(row), ensure_ascii=False, default=str), text
            added += con.execute('INSERT OR IGNORE INTO records(stream, at, body, original, digest, source, imported_at) '
                                 'VALUES (?, ?, ?, ?, ?, ?, ?)',
                                 (stream, _time(row), body, original, digest, source, at)).rowcount
        con.execute('INSERT INTO import_cursors(source, "offset", head, updated_at) VALUES (?, ?, ?, ?) '
                    'ON CONFLICT(source) DO UPDATE SET "offset" = excluded."offset", head = excluded.head, '
                    'updated_at = excluded.updated_at', (source, offset + end, head, at))
    cut = len(chunk) == budget and offset + end < size
    return {'read': end, 'added': added, 'rejected': rejected, 'reset': reset, 'cut': cut}


SNAPSHOT_DIRS = {'reconciliation': 'reconciliation'}  # <dir>/<day>.json files kept as records of a stream (#2816)
_SNAPSHOTS_SEEN: dict[str, dict[str, tuple[int, int]]] = {}  # database file -> {snapshot path: (size, mtime_ns)} imported


def _snapshot_at(row: dict):
    """A kept verdict's time: its settlement's (#3560), else its ``recorded_at``, else its ``day``."""
    settled = row.get('settled')
    return (settled.get('at') if isinstance(settled, dict) else None) or row.get('recorded_at') or row.get('day')


def import_snapshots(con: sqlite3.Connection, live: Path) -> dict:
    """Each ``<dir>/*.json`` of ``SNAPSHOT_DIRS`` (the per-day reconciliation verdicts, ``lab.accounting.reconcile``
    ``record_settled_day``) as one record of its stream, ``at`` its ``settled.at`` when a late fee settled it
    (``settle_kept_days``: it keeps the first verdict's ``recorded_at``), else its ``recorded_at`` (else its ``day``, else
    the file's name). A day re-judged and rewritten adds the new version beside the old (``UNIQUE(stream, digest)``), so
    a reader takes each ``day``'s newest by ``at``, which is the settled verdict once there is one; a file that is not a JSON object goes to ``import_rejects``. A file whose size and
    modification time are those this process last imported into this database is not read again (``skipped``): the
    pass runs every five minutes and the days only accumulate. Returns ``{added, rejected, skipped}``."""
    added = rejected = skipped = 0
    at = now_iso()
    seen = _SNAPSHOTS_SEEN.setdefault(con.execute('PRAGMA database_list').fetchone()[2], {})
    done: dict[str, tuple[int, int]] = {}
    for folder, stream in SNAPSHOT_DIRS.items():
        root = live / folder
        if not root.is_dir():
            continue
        with con:
            for path in sorted(root.glob('*.json')):
                if not path.is_file() or path.is_symlink():
                    continue
                stat = path.stat()
                stamp = (stat.st_size, stat.st_mtime_ns)
                if seen.get(str(path)) == stamp:
                    skipped += 1
                    continue
                done[str(path)] = stamp
                raw, source = path.read_bytes(), path.relative_to(live).as_posix()
                digest = _sha(raw)
                try:
                    row = json.loads(raw)
                    reason = None if isinstance(row, dict) else f'not a JSON object ({type(row).__name__})'
                except ValueError as e:
                    row, reason = None, f'invalid JSON: {e}'[:200]
                if reason:
                    rejected += con.execute('INSERT OR IGNORE INTO import_rejects(source, digest, reason, line, at) '
                                            'VALUES (?, ?, ?, ?, ?)',
                                            (source, digest, reason, raw.decode('utf-8', 'replace')[:2000], at)).rowcount
                    continue
                body = json.dumps(_finite(row), ensure_ascii=False, default=str, separators=(',', ':'))
                added += con.execute('INSERT OR IGNORE INTO records(stream, at, body, original, digest, source, imported_at) '
                                     'VALUES (?, ?, ?, ?, ?, ?, ?)',
                                     (stream, _snapshot_at(row) or path.stem, body, None, digest, source, at)).rowcount
    seen.update(done)  # only once every folder's transaction has committed
    return {'added': added, 'rejected': rejected, 'skipped': skipped}


def import_logs(live: Path | None = None, db: Path | None = None, max_bytes: int = MAX_BYTES) -> dict:
    """One pass of step 1 over every log file; a file that fails is reported under ``errors`` and the others go on.
    Returns ``{files, added, rejected, bytes, behind, errors}`` (``behind``: files with bytes left for the next pass)."""
    live = LIVE if live is None else Path(live)
    con = connect(live / 'desk.sqlite' if db is None else db)
    out = {'files': 0, 'added': 0, 'rejected': 0, 'bytes': 0, 'behind': 0, 'errors': {}}
    try:
        for path in log_files(live):
            budget = max_bytes - out['bytes']
            if budget <= 0:
                out['behind'] += 1
                continue
            try:
                r = import_file(con, live, path, budget)
            except (OSError, UnicodeDecodeError, sqlite3.Error) as e:
                out['errors'][path.relative_to(live).as_posix()] = f'{type(e).__name__}: {e}'[:200]
                continue
            out['files'] += 1
            out['added'] += r['added']
            out['rejected'] += r['rejected']
            out['bytes'] += r['read']
            out['behind'] += r['cut']
        try:
            snap = import_snapshots(con, live)
            out['added'] += snap['added']
            out['rejected'] += snap['rejected']
        except (OSError, sqlite3.Error) as e:
            out['errors']['snapshots'] = f'{type(e).__name__}: {e}'[:200]
        if out['added']:
            out['typed'] = project_typed(con)
        if out['bytes'] > 0:
            try:
                con.execute('PRAGMA wal_checkpoint(PASSIVE)')
            except sqlite3.Error:
                pass
    finally:
        con.close()
    return out


def status(db: Path | None = None) -> dict:
    """Rows and newest record time per stream, every cursor and the reject count."""
    con = connect(db)
    try:
        return {'streams': {r['stream']: {'rows': r['n'], 'newest': r['newest']} for r in con.execute(
                    'SELECT stream, COUNT(*) n, MAX(at) newest FROM records GROUP BY stream ORDER BY stream')},
                'cursors': {r['source']: r['offset'] for r in con.execute('SELECT source, "offset" FROM import_cursors')},
                'rejects': con.execute('SELECT COUNT(*) FROM import_rejects').fetchone()[0],
                'migrations': [r[0] for r in con.execute('SELECT version FROM schema_migrations ORDER BY version')]}
    finally:
        con.close()


READ_MAX = 500  # records per /api/records page


def read_records(db: Path | None = None, stream: str | None = None, since: str | None = None,
                 before: int | None = None, limit: int = 100) -> dict:
    """``/api/records`` (step 2): without ``stream``, every stream with its rows and newest time; with one, its records
    newest first (``id`` below ``before``, ``at`` at or after ``since``), at most ``limit`` (``READ_MAX``), each
    ``{id, at, body}``, and ``next``: the ``before`` of the next page, or None on the last. Read-only (``mode=ro``):
    ``{status: 'missing'}`` before the first import, never a file created here."""
    path = DB if db is None else Path(db)
    if not path.exists():
        return {'status': 'missing'}
    con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        if stream is None:
            return {'status': 'ok', 'streams': [{'stream': r['stream'], 'rows': r['n'], 'newest': r['newest']} for r in con.execute(
                'SELECT stream, COUNT(*) n, MAX(at) newest FROM records GROUP BY stream ORDER BY stream')]}
        limit = max(1, min(int(limit), READ_MAX))
        where, args = ['stream = ?'], [stream]
        if since is not None:
            where.append('at >= ?')
            args.append(since)
        if before is not None:
            where.append('id < ?')
            args.append(int(before))
        rows = con.execute(f'SELECT id, at, body FROM records WHERE {" AND ".join(where)} ORDER BY id DESC LIMIT ?',
                           (*args, limit + 1)).fetchall()
        page = rows[:limit]
        return {'status': 'ok', 'stream': stream,
                'records': [{'id': r['id'], 'at': r['at'], 'body': json.loads(r['body'])} for r in page],
                'next': page[-1]['id'] if len(rows) > limit else None}
    finally:
        con.close()


def verify(db: Path | None = None) -> list[str]:
    """Problems found, or ``[]``: SQLite's integrity check, foreign keys, and the migration checksums (``connect``)."""
    try:
        con = connect(db)
    except (MigrationError, sqlite3.Error) as e:
        return [f'{type(e).__name__}: {e}']
    try:
        problems = [r[0] for r in con.execute('PRAGMA integrity_check') if r[0] != 'ok']
        problems += [f'foreign key: {tuple(r)}' for r in con.execute('PRAGMA foreign_key_check')]
        return problems
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='python3 -m lab.core.desk_db', description=__doc__.split('\n\n')[0])
    ap.add_argument('command', choices=('import', 'status', 'verify'))
    ap.add_argument('--live', type=Path, help='the live directory (default LAB_LIVE_DIR)')
    a = ap.parse_args(argv)
    db = (a.live / 'desk.sqlite') if a.live else None
    if a.command == 'import':
        print(json.dumps(import_logs(a.live, db), indent=1))
    elif a.command == 'status':
        print(json.dumps(status(db), indent=1))
    else:
        problems = verify(db)
        print('\n'.join(problems) or 'ok')
        return 1 if problems else 0
    return 0




def import_decisions_and_releases(con: sqlite3.Connection, root: Path | None = None) -> dict:
    """ADR 0028 step 4: import owner decisions from docs/decisions/LEDGER.md and releases from docs/releases into desk.sqlite."""
    from lab.desk import journal
    root = ROOT if root is None else Path(root)
    at = now_iso()
    dec_added = 0
    ledger = root / journal.LEDGER
    if ledger.exists():
        text_md = ledger.read_text(errors='replace')
        entries = journal.decisions(text_md, journal.LEDGER)
        for e in entries:
            if e.get('kind') != 'decision':
                continue
            day = e['meta'].get('as_of') or ''
            words = e.get('text') or ''
            detail = e.get('detail') or ''
            src = e['meta'].get('source') or ''
            lnk = e['meta'].get('link') or ''
            rel = (e.get('related') or {}).get('id')
            digest = _sha(f'{day}:{words}'.encode())
            dec_added += con.execute(
                'INSERT OR IGNORE INTO owner_decisions(decided_at, words, detail, source, link, related_id, digest, imported_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (day, words, detail, src, lnk, rel, digest, at)).rowcount

    rel_added = 0
    rel_dir = root / 'docs' / 'releases'
    if rel_dir.is_dir():
        rel_entries = journal.releases(rel_dir, n=100)
        for r in rel_entries:
            name = Path(r['meta']['source']).name.replace('.md', '') if r['meta'].get('source') else ''
            rel_at = r['meta'].get('as_of')
            title = r.get('text', '').rsplit(':', 1)[0].strip() if ': ' in r.get('text', '') and 'PR' in r.get('text', '') else r.get('text', '')
            detail = r.get('detail') or ''
            prs = json.dumps(r.get('prs') or [])
            src = r['meta'].get('source') or ''
            lnk = r['meta'].get('link') or ''
            rel_added += con.execute(
                'INSERT OR IGNORE INTO releases(name, released_at, title, detail, prs, source, link, imported_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (name, rel_at, title, detail, prs, src, lnk, at)).rowcount

    con.commit()
    return {'decisions_added': dec_added, 'releases_added': rel_added}


if __name__ == '__main__':
    sys.exit(main())
