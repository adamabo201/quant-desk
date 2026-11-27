"""Nightly backup of the desk's data volume to object storage, and its restore (docs/operations/backup-restore.md, issue #101).

What is copied: every file under the volume (``DESK_DATA_DIR``, in production ``/app/outputs/trading-desk/data``) except
the re-derivable caches (``SKIP_DIRS``: ``lab-cache``, ``lost+found``) and SQLite side files (``-wal``, ``-shm``,
``-journal``). Each SQLite database is copied with sqlite3's online backup API (``Connection.backup``), so the copy is
one consistent state even while the bot writes, and the copy's ``PRAGMA integrity_check`` goes in the manifest. Every
other file (``state.json``, the append-only ``*.jsonl`` logs, ``venues/*.json``) is copied as it is: state files and
databases first, the append-only logs after them (``_copy_rank``), so a save between two copies never leaves a state
whose cleared outbox points at a log line the archive lacks; ``summarize`` checks that pair. One gzipped tar
per UTC day, ``volume/YYYY-MM-DD.tar.gz``, holds ``manifest.json`` (paths, sizes, sha256, integrity) and the files
under their volume paths. After a successful upload the oldest dailies beyond ``KEEP`` (14) are deleted.

Recorder day files (#3504, #3501): the raw market-data recorders' closed days are not in the daily archive. A closed
day (``closed_recorder_day``) is a file under ``RECORDER_DIRS`` (``liquidations/``, ``kalshi_books/``) named exactly
``YYYY-MM-DD.ndjson.gz`` for a UTC day before the backup's own: the recorders write only ``<day>.ndjson`` and gzip a
past day to ``<day>.ndjson.gz.tmp``, renamed complete over that name and never opened again
(``lab.marketdata.liquidations.compact_days``). So the file being written (``.ndjson``), a gzip in progress
(``.gz.tmp``) and anything dated today stay in the daily archive. ``sync_recorder_days`` uploads each closed day once,
straight from the volume with no staging copy, to ``recorders/<its volume path>``; one already there is never
overwritten, on the server too (a create-only put, #3660; a size that differs from the volume's is a failure, left
for the owner), and nothing under ``recorders/`` is ever deleted. Its sha256 is computed once and kept in
``RECORDER_INDEX`` next to the backup's state. The daily's
manifest lists every closed day in the bucket (``recorder_days``: path, bytes, sha256) and every one that is not
(``recorder_days_missing``): a day whose upload failed is reported (the run's ``recorder_days.failed``, the job log and
``stale``, checked after the desk archive's own alarms) and tried again on the next run, and never fails the desk's
own archive; until then that day is on the volume only. ``restore`` puts back the archive alone, so the desk's state
never waits on or fails for the recorders' history; ``restore --recorders`` and ``restore-recorders`` (into the volume
in use, after the desk is up) backfill the listed days, each against its sha256, retried, skipping what is there, and
never touching the fence. The nightly drill restores the archive, checks every listed day is in the bucket at its
size, and downloads and hashes the days uploaded that run, so each day file is read back once (``drill``);
``drill --recorders`` backfills them all too: the daily plus ``recorders/`` is the whole volume.

Where it goes (``target()``): on GCP, ``BACKUP_GCS_BUCKET`` (``GCSTarget``: the JSON API with the VM's own token, no
key; production since 2026-11-01). Else an S3-compatible bucket (``S3Target``, stdlib SigV4, no SDK) when ``BACKUP_BUCKET``,
``BACKUP_ENDPOINT``, ``BACKUP_ACCESS_KEY_ID`` and ``BACKUP_SECRET_ACCESS_KEY`` are set. Production uses Cloud Storage's
XML API: bucket ``<project>-desk-backups`` (terraform/backups.tf), endpoint ``https://storage.googleapis.com``, an HMAC
key of ``desk-prod``, all from Secret Manager (``BACKUP_REGION`` defaults to ``auto``, ``BACKUP_S3_PATH_STYLE=1`` for a
bucket that wants path-style URLs; GCS serves both). Else a local
directory (``DirTarget``, ``BACKUP_DIR``) with the same interface, which the tests and a local run use. Credentials are
read from the environment only and never logged, printed or put in an error message.

When (``due``): the terminal scheduler asks every 5 minutes; a backup is due from ``AT`` (06:30 UTC) until
``UNTIL`` (13:00 UTC), when today's has not succeeded yet and fewer than ``MAX_ATTEMPTS`` were tried (at least
``RETRY_S`` apart). That window is outside every trading window (crypto session 00:10 UTC; US sessions 13:40-14:20
and 19:15-20:05 UTC). It runs on its own thread, never on the scheduler's. ``LAB_BACKUP=0`` stops it. It reads the
volume and writes only the bucket: it places, cancels or changes nothing.

CLI (``python3 -m lab.core.backup``): ``run`` (one backup now), ``list``, ``restore --date YYYY-MM-DD --to DIR`` (download,
verify every sha256 and SQLite integrity, then unpack into an empty DIR). Against the bucket from a Mac: export the
``BACKUP_*`` values from Secret Manager first (docs/operations/backup-restore.md, "Check the backups").

Every restore also writes the post-restore entry fence (``FENCE``, #373) into the restored ``lab-live`` directory: first
with ``status: 'restoring'``, then, after the last file, ``'restored'``. ``lab.trading.live`` reads it on every run and opens no
new entry while it exists (docs/operations/backup-restore.md, "Post-restore entry fence").
"""
from __future__ import annotations

import argparse
import datetime as dt
import errno
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

DATA = Path(os.environ.get('DESK_DATA_DIR', '/app/outputs/trading-desk/data'))
SKIP_DIRS = ('lab-cache', 'lost+found', 'auth')  # caches the bot rebuilds; auth/ holds the session key, never archived
RECORDER_DIRS = ('liquidations', 'kalshi_books')  # raw recorders whose closed day files go up once (recorder_files)
RECORDER_PREFIX = 'recorders/'
RECORDER_DAY = re.compile(r'^(\d{4}-\d{2}-\d{2})\.ndjson\.gz$')  # what compact_days renames a finished gzip to
RECORDER_INDEX = 'backup_recorders.json'          # next to state_path(): {volume path: [bytes, sha256]}, days in the bucket
SIDE_FILES = ('-wal', '-shm', '-journal')        # SQLite's own side files: the backup API copy already includes them
SQLITE_SUFFIXES = ('.sqlite', '.sqlite3', '.db')
PREFIX = 'volume/'
KEEP = 14                                        # daily archives kept in the bucket
HOURLY_PREFIX = 'hourly/'
HOURLY_KEEP = 48                                 # hourly decision-record archives kept in the bucket (2 days, #1793)
HOURLY_MAX_ATTEMPTS = 2                          # per UTC hour
HOURLY_RETRY_S = 900                             # between two hourly attempts in the same hour
AT = dt.time(6, 30)                              # UTC: the nightly backup starts here...
UNTIL = dt.time(13, 0)                           # ...and is not started after this (US sessions from 13:40)
MAX_ATTEMPTS = 3                                 # per day
RETRY_S = 1800                                   # between two attempts on one day
SWITCH = 'LAB_BACKUP'                            # 0 stops the nightly job
TIMEOUT = 60.0                                   # seconds per bucket request
MANIFEST = 'manifest.json'
NAME = re.compile(r'^volume/(\d{4}-\d{2}-\d{2})\.tar\.gz$')
HOURLY_NAME = re.compile(r'^hourly/(\d{4}-\d{2}-\d{2}T\d{2})\.tar\.gz$')
# The post-restore entry fence (#373), in the volume layout: ``lab-live`` is the volume's LAB_LIVE_DIR, so the marker is
# uploaded back with the restored journal and lab.trading.live reads it as ``<LAB_LIVE_DIR>/restore-fence.json``.
FENCE = 'lab-live/restore-fence.json'
FENCE_SCHEMA = 'restore-fence/v1'
SPLITS_FILE = 'fill_splits.jsonl'  # lab.accounting.fill_nav.SPLITS (a test pins the equality; fill_nav needs pandas)


class BackupError(RuntimeError):
    """A backup or restore step failed. The message never carries credentials."""


def enabled() -> bool:
    from lab.trading import safety  # STAGING=1: a preview never writes the backup bucket, even if its variables leak in
    return os.environ.get(SWITCH, '1') == '1' and not safety.staging()


def state_path() -> Path:
    return Path(os.environ.get('LAB_LIVE_DIR', DATA / 'lab-live')) / 'backup.json'


# ------------------------------------------------------------------ snapshot


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def closed_recorder_day(rel: Path, today: dt.date) -> bool:
    """Whether the volume path ``rel`` is a recorder's closed day file (module doc): under ``RECORDER_DIRS``, named
    ``YYYY-MM-DD.ndjson.gz`` exactly, for a day before ``today`` (UTC)."""
    m = RECORDER_DAY.match(rel.name)
    return bool(m) and len(rel.parts) > 1 and rel.parts[0] in RECORDER_DIRS and m.group(1) < today.isoformat()


def _today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


ROTATED_LOG = re.compile(r'\.\d+\.jsonl$')       # decision_trace.1.jsonl: what the live log held before a rotation


def _copy_rank(p: Path) -> int:
    """The order the snapshot copies files in, so a pair is never newer on the side that points at the other. The writers
    append a log line and only then save what claims it (``lab.trading.live._save_now`` appends ``fill_splits.jsonl``,
    ``valuations.jsonl``, ``decision_trace.jsonl`` and ``vetoes.jsonl`` and then writes ``state.json`` with their outboxes
    cleared; ``ledger.sqlite`` attributes fills to ``fill_splits.jsonl`` lines). So the claims (state files, databases)
    are copied first (0) and the append-only logs after them (1): a save in between leaves a log line the state still
    queues, which the next save appends again byte for byte and every reader drops as an exact duplicate
    (``ledger.split_records``, ``decision_trace``, ``vetoes``; ``fill_nav.read`` keeps one per id), never a cleared outbox
    whose line is missing. A rotated log (2) after its live one: a rotation in between duplicates lines, never loses them."""
    if ROTATED_LOG.search(p.name):
        return 2
    return 1 if p.name.endswith(('.jsonl', '.ndjson')) else 0


def _files(root: Path, today: dt.date | None = None) -> list[Path]:
    """The files the daily snapshot copies, in ``_copy_rank`` order (then by path): all but the closed recorder days
    (``closed_recorder_day`` on ``today``, the backup's UTC day), which ``sync_recorder_days`` uploads once."""
    today = today or _today()
    out = []
    for p in sorted(root.rglob('*'), key=lambda p: (_copy_rank(p), p)):
        rel = p.relative_to(root)
        if rel.parts[0] in SKIP_DIRS or not p.is_file() or p.is_symlink() or p.name.endswith(SIDE_FILES):
            continue
        if closed_recorder_day(rel, today):
            continue
        out.append(p)
    return out


def recorder_files(root: Path, today: dt.date | None = None) -> list[Path]:
    """The closed recorder day files under ``root`` (``closed_recorder_day`` on ``today``), by path."""
    root, today = Path(root), today or _today()
    return sorted(p for d in RECORDER_DIRS for p in (root / d).rglob('*.ndjson.gz')
                  if p.is_file() and not p.is_symlink() and closed_recorder_day(p.relative_to(root), today))


def _index_path() -> Path:
    return state_path().with_name(RECORDER_INDEX)


def _load_index() -> dict:
    try:
        got = json.loads(_index_path().read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_index(index: dict) -> None:
    p = _index_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_text(json.dumps(index, sort_keys=True))
    tmp.replace(p)


def _held_at_another_size(held: int, size: int) -> str:
    return f'the bucket holds {held} bytes, the volume {size} (not overwritten)'


def sync_recorder_days(tgt, root: Path, today: dt.date | None = None) -> tuple[list[dict], dict]:
    """Upload every closed recorder day file (``recorder_files``) not yet in the bucket, from the volume itself, to
    ``recorders/<volume path>``. Never overwrites or deletes an object: a key already there at the volume file's size
    is kept, one at another size is a failure. The put is create-only on the server too (``create_only``, #3660), so a
    key another writer made between the listing and the put is left alone and judged like one the listing showed: by
    its size in the listing after the upload. Each file's sha256 is computed once (``RECORDER_INDEX`` keeps it while
    the size holds). A failure (the listing, a read, a put, a key missing or at another size after the upload) is
    collected, never raised, so the desk's own archive goes up whatever happens here; the next run tries again.

    Returns ``(entries, summary)``: ``entries`` the days in the bucket (path, bytes, sha256), what the daily's manifest
    lists; ``summary`` the counts, ``failed`` with the first ``error``, ``missing`` (the failed paths) and ``new`` (the
    keys this call uploaded, which the nightly drill reads back)."""
    root = Path(root)
    files = recorder_files(root, today)
    rels = [p.relative_to(root).as_posix() for p in files]
    index, entries, failed, sent, found = _load_index(), [], {}, [], []
    try:
        have = {r['key']: r['bytes'] for r in tgt.list(RECORDER_PREFIX)}
    except BackupError as e:
        have, failed = None, {rel: f'listing {RECORDER_PREFIX}: {e}' for rel in rels}
    for p, rel in zip(files, rels) if have is not None else ():
        key = RECORDER_PREFIX + rel
        try:
            size = p.stat().st_size
            known = index.get(rel)
            sha = known[1] if isinstance(known, list) and len(known) == 2 and known[0] == size else _sha256(p)
            if key not in have:
                # False: the key exists now (another writer, or an earlier upload whose reply was lost); not written
                (found if tgt.put(key, p, create_only=True) is False else sent).append(key)
            elif have[key] != size:
                raise BackupError(_held_at_another_size(have[key], size))
            entries.append({'path': rel, 'bytes': size, 'sha256': sha})
        except (BackupError, OSError) as e:
            failed[rel] = f'{type(e).__name__}: {e}'
    if sent or found:
        try:
            listed = {r['key']: r['bytes'] for r in tgt.list(RECORDER_PREFIX)}
        except BackupError as e:
            listed = have  # the days already there stay held; the ones sent or found now are unconfirmed
            failed.update({k[len(RECORDER_PREFIX):]: f'listing after the upload: {e}' for k in sent + found})
        for e in entries:
            key = RECORDER_PREFIX + e['path']
            got = listed.get(key)
            if e['path'] in failed or got == e['bytes']:
                continue
            failed[e['path']] = (f'BackupError: {_held_at_another_size(got, e["bytes"])}' if key in found and got is not None
                                 else 'not in the bucket at its size after the upload')
        entries = [e for e in entries if e['path'] not in failed]
    kept = {**{r: index[r] for r in rels if r in index}, **{e['path']: [e['bytes'], e['sha256']] for e in entries}}
    if kept != index:
        _save_index(kept)
    new = [k for k in sent if k[len(RECORDER_PREFIX):] not in failed]
    first = sorted(failed)[0] if failed else None
    return entries, {'uploaded': len(new), 'held': len(entries), 'bytes': sum(e['bytes'] for e in entries),
                     'failed': len(failed), 'error': f'{first}: {failed[first]}'[:300] if first else None,
                     'missing': sorted(failed), 'new': new}


def _hourly_files(root: Path, today: dt.date | None = None) -> list[Path]:
    """Decision records and state copied hourly (#1793): desk.sqlite, state.json, and all *.jsonl* tails."""
    return [p for p in _files(root, today) if p.name in ('desk.sqlite', 'state.json') or '.jsonl' in p.name]


def _sqlite_copy(src: Path, dst: Path) -> str:
    """A consistent copy of a live database (online backup API), and its integrity check."""
    s = sqlite3.connect(f'file:{src}?mode=ro', uri=True, timeout=30)
    try:
        d = sqlite3.connect(dst)
        try:
            s.backup(d)
            check = d.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            d.close()
    finally:
        s.close()
    return check


def snapshot(root: Path, out: Path, now: dt.datetime | None = None, files_fn=_files,
             recorders: tuple[list[dict], list[str]] | None = None) -> dict:
    """Write the gzipped tar of ``root`` to ``out``; returns the manifest (also stored in the archive). ``recorders``
    (``sync_recorder_days``' entries and missing paths) go in the manifest as ``recorder_days`` and
    ``recorder_days_missing``: the closed day files the archive leaves to ``recorders/``."""
    root, now = Path(root), now or dt.datetime.now(dt.timezone.utc)
    if not root.is_dir():
        raise BackupError(f'nothing to back up: {root} is not a directory')
    files = []
    with tempfile.TemporaryDirectory(prefix='backup-') as tmp:
        stage = Path(tmp)
        for p in files_fn(root, now.date()):
            rel = p.relative_to(root).as_posix()
            copy = stage / 'files' / rel
            copy.parent.mkdir(parents=True, exist_ok=True)
            entry = {'path': rel}
            if p.suffix in SQLITE_SUFFIXES:
                try:
                    entry.update(kind='sqlite', integrity=_sqlite_copy(p, copy))
                except sqlite3.DatabaseError as e:  # preserve evidence, never downgrade a failed DB to a plain file
                    copy.unlink(missing_ok=True)
                    shutil.copy2(p, copy)
                    entry.update(kind='sqlite', integrity='unverified',
                                 note=f'sqlite backup failed ({type(e).__name__}); raw copy')
            else:
                try:
                    shutil.copy2(p, copy)
                except FileNotFoundError:  # rotated away between the listing and the copy
                    continue
                entry['kind'] = 'file'
            entry.update(bytes=copy.stat().st_size, sha256=_sha256(copy))
            files.append(entry)
        from lab.core.build_info import commit as _commit
        manifest = {'version': 1, 'created_at': now.isoformat(timespec='seconds'), 'source': str(root),
                    'commit': (_commit() or 'local')[:12], 'skipped_dirs': list(SKIP_DIRS),
                    'files': files, 'bytes': sum(f['bytes'] for f in files)}
        if recorders is not None:
            manifest.update(recorder_days=recorders[0], recorder_days_missing=recorders[1])
        bad = [f['path'] for f in files if f.get('kind') == 'sqlite' and f.get('integrity') != 'ok']
        if bad:
            manifest['integrity_failed'] = bad
        out.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(out, 'w:gz') as tar:
            data = json.dumps(manifest, indent=1).encode()
            info = tarfile.TarInfo(MANIFEST)
            info.size, info.mtime = len(data), int(now.timestamp())
            tar.addfile(info, io.BytesIO(data))
            for f in files:
                tar.add(stage / 'files' / f['path'], arcname=f'files/{f["path"]}', recursive=False)
    return manifest


# ------------------------------------------------------------------ targets (one interface: put, get, list, delete)


class DirTarget:
    """A local directory with the bucket's interface (tests, a local run, a copy onto another disk)."""

    def __init__(self, root):
        self.root = Path(root)
        self.label = f'dir:{self.root}'

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise BackupError(f'key {key!r} leaves the target directory')
        return p

    def put(self, key: str, path: Path, create_only: bool = False) -> bool:
        """Copy ``path`` to ``<key>.part``, then rename that over ``<key>``. ``<key>.part`` is always a file this call
        creates (``_new_part``, #393). A regular file already there, left by an interrupted put, is unlinked (its name
        only, so a hard link keeps its bytes). Anything else there (a symlink, dangling or not, a directory) raises
        ``BackupError`` and is left in place. Something that appears after that check makes the create fail; it is
        never followed or written through. The temporary file is removed if the copy or the rename fails.

        Every target's put returns True once the object is written. ``create_only`` (recorder days, #3660) never
        replaces an object: here ``<key>`` is made by a hard link, which fails when anything is at that name, and
        the put returns False with ``<key>`` untouched, as GCS (``ifGenerationMatch=0``) and S3 (``If-None-Match``)
        return False on their HTTP 412."""
        dst = self._path(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + '.part')
        with open(path, 'rb') as src:
            fd = _new_part(tmp, key, os.O_WRONLY | _NEW_FILE, verb='upload', doing='uploading')
            try:
                with os.fdopen(fd, 'wb') as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                if not create_only:
                    tmp.replace(dst)
                    return True
                try:
                    os.link(tmp, dst)
                except FileExistsError:
                    return False
                finally:
                    tmp.unlink(missing_ok=True)
                return True
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise

    def get(self, key: str, path: Path) -> None:
        src = self._path(key)
        if not src.exists():
            raise BackupError(f'{key}: not found')
        shutil.copyfile(src, path)

    def list(self, prefix: str = '') -> list[dict]:
        base = self.root / prefix
        found = base.rglob('*') if base.is_dir() else self.root.glob(prefix + '*')
        return sorted(({'key': p.relative_to(self.root).as_posix(), 'bytes': p.stat().st_size}
                       for p in found if p.is_file() and not p.name.endswith('.part')), key=lambda r: r['key'])

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


def _q(s: str, safe: str = '-_.~') -> str:
    return urllib.parse.quote(s, safe=safe)


def sigv4(method: str, host: str, path: str, query: dict, headers: dict, payload_hash: str, key_id: str, secret: str,
          region: str, amz_date: str, service: str = 's3') -> str:
    """The AWS Signature Version 4 ``Authorization`` header value (S3 flavour: the path is encoded once).
    ``headers`` are the headers to sign besides host (names any case); ``amz_date`` is ``YYYYMMDDTHHMMSSZ``."""
    signed = {'host': host, **{k.lower(): str(v).strip() for k, v in headers.items()}}
    names = sorted(signed)
    canonical = '\n'.join([method, _q(path, '/-_.~'),
                           '&'.join(f'{_q(k)}={_q(str(v))}' for k, v in sorted(query.items())),
                           ''.join(f'{n}:{signed[n]}\n' for n in names), ';'.join(names), payload_hash])
    scope = f'{amz_date[:8]}/{region}/{service}/aws4_request'
    to_sign = '\n'.join(['AWS4-HMAC-SHA256', amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = ('AWS4' + secret).encode()
    for part in (amz_date[:8], region, service, 'aws4_request'):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return f'AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={";".join(names)}, Signature={sig}'


EMPTY_SHA = hashlib.sha256(b'').hexdigest()


class S3Target:
    """An S3-compatible bucket (Cloud Storage's XML API in production) over plain HTTPS with SigV4. Virtual-hosted URLs by
    default (``bucket.endpoint-host``); ``path_style`` for buckets that want ``endpoint-host/bucket``."""

    def __init__(self, bucket: str, endpoint: str, key_id: str, secret: str, region: str = 'auto', path_style: bool = False,
                 opener=None):
        parts = urllib.parse.urlsplit(endpoint if '://' in endpoint else f'https://{endpoint}')
        if not bucket or not parts.hostname or not key_id or not secret:
            raise BackupError('bucket, endpoint and credentials are all required')
        self.bucket, self.scheme, self.region, self.path_style = bucket, parts.scheme or 'https', region or 'auto', path_style
        self.endpoint_host = parts.netloc
        self._key_id, self._secret = key_id, secret
        self._open = opener or urllib.request.urlopen
        self.label = f's3:{bucket}'

    def __repr__(self):  # never the credentials
        return f'S3Target({self.bucket!r}, {self.endpoint_host!r})'

    def _request(self, method: str, key: str = '', query: dict | None = None, body: bytes | None = None, sink=None,
                 source: Path | None = None, create_only: bool = False):
        """The response body; None for a ``create_only`` PUT (``If-None-Match: *``) refused because the key exists."""
        query = query or {}
        host = self.endpoint_host if self.path_style else f'{self.bucket}.{self.endpoint_host}'
        path = (f'/{self.bucket}/{key}' if self.path_style else f'/{key}') if key else (f'/{self.bucket}' if self.path_style else '/')
        try:
            f = Path(source).open('rb') if source is not None else None
            try:
                if f is not None:
                    h = hashlib.sha256()
                    for chunk in iter(lambda: f.read(1 << 20), b''):
                        h.update(chunk)
                    payload, length, data = h.hexdigest(), f.tell(), f
                    f.seek(0)
                elif body is not None:
                    payload, length, data = hashlib.sha256(body).hexdigest(), len(body), body
                else:
                    payload, length, data = EMPTY_SHA, None, None
                amz = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
                headers = {'x-amz-content-sha256': payload, 'x-amz-date': amz}
                auth = sigv4(method, host, path, query, headers, payload, self._key_id, self._secret, self.region, amz)
                qs = '&'.join(f'{_q(k)}={_q(str(v))}' for k, v in sorted(query.items()))
                url = f'{self.scheme}://{host}{_q(path, "/-_.~")}' + (f'?{qs}' if qs else '')
                req = urllib.request.Request(url, data=data, method=method, headers={**headers, 'Authorization': auth})
                if length is not None:
                    req.add_header('Content-Length', str(length))
                if create_only:
                    req.add_header('If-None-Match', '*')
                with self._open(req, timeout=TIMEOUT) as resp:
                    if sink is not None:
                        shutil.copyfileobj(resp, sink)
                        return b''
                    return resp.read()
            finally:
                if f is not None:
                    f.close()
        except urllib.error.HTTPError as e:
            if create_only and e.code == 412:
                return None
            code = ''
            try:
                code = (ET.fromstring(e.read()).findtext('Code') or '')[:60]
            except Exception:
                pass
            raise BackupError(f'{method} {key or "(bucket)"}: HTTP {e.code} {code}'.strip()) from None
        except (urllib.error.URLError, OSError) as e:
            raise BackupError(f'{method} {key or "(bucket)"}: {type(e).__name__}: {getattr(e, "reason", e)}'[:200]) from None

    def put(self, key: str, path: Path, create_only: bool = False) -> bool:
        """True once written; ``create_only`` sends ``If-None-Match: *`` and returns False on its 412 (``DirTarget.put``)."""
        return self._request('PUT', key, source=Path(path), create_only=create_only) is not None

    def get(self, key: str, path: Path) -> None:
        with Path(path).open('wb') as f:
            self._request('GET', key, sink=f)

    def list(self, prefix: str = '') -> list[dict]:
        out, token = [], None
        while True:
            q = {'list-type': '2', 'prefix': prefix, **({'continuation-token': token} if token else {})}
            root = ET.fromstring(self._request('GET', query=q))
            ns = re.match(r'\{.*\}', root.tag)
            ns = ns.group(0) if ns else ''
            for c in root.iter(f'{ns}Contents'):
                out.append({'key': c.findtext(f'{ns}Key'), 'bytes': int(c.findtext(f'{ns}Size') or 0)})
            token = root.findtext(f'{ns}NextContinuationToken')
            if root.findtext(f'{ns}IsTruncated') != 'true' or not token:
                return sorted(out, key=lambda r: r['key'])

    def delete(self, key: str) -> None:
        self._request('DELETE', key)


METADATA_TOKEN = 'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token'
GCS_API = 'https://storage.googleapis.com'


class GCSTarget:
    """A Cloud Storage bucket over its JSON API with no key (2026-11-01): the bearer token is the VM service account's,
    from the metadata server (refreshed a minute before it expires), or ``BACKUP_GCS_TOKEN`` for a run from a Mac
    (``gcloud auth print-access-token``). The organisation forbids service-account keys, HMAC included
    (``constraints/iam.disableServiceAccountKeyCreation``), so this replaces ``S3Target`` on GCP."""

    def __init__(self, bucket: str, token: str = '', opener=None, api: str = GCS_API):
        if not bucket:
            raise BackupError('bucket is required')
        self.bucket, self.api = bucket, api.rstrip('/')
        self._static, self._token, self._expires = token, '', 0.0
        self._open = opener or urllib.request.urlopen
        self.label = f'gcs:{bucket}'

    def __repr__(self):  # never the token
        return f'GCSTarget({self.bucket!r})'

    def _bearer(self) -> str:
        if self._static:
            return self._static
        if not self._token or time.time() > self._expires - 60:
            req = urllib.request.Request(METADATA_TOKEN, headers={'Metadata-Flavor': 'Google'})
            try:
                with self._open(req, timeout=TIMEOUT) as resp:
                    tok = json.loads(resp.read())
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise BackupError(f'no token from the metadata server: {type(e).__name__}') from None
            self._token, self._expires = tok['access_token'], time.time() + float(tok.get('expires_in', 300))
        return self._token

    def _object(self, key: str) -> str:
        return f'{self.api}/storage/v1/b/{_q(self.bucket)}/o/{_q(key, "")}'

    def _request(self, method: str, url: str, what: str, source: Path | None = None, sink=None, missing_ok=False,
                 exists_ok=False):
        """The response body; None for an HTTP 412 when ``exists_ok`` (an ``ifGenerationMatch=0`` upload of a key
        that exists)."""
        try:
            f = Path(source).open('rb') if source is not None else None
            try:
                req = urllib.request.Request(url, data=f, method=method,
                                             headers={'Authorization': f'Bearer {self._bearer()}'})
                if f is not None:
                    req.add_header('Content-Type', 'application/gzip')
                    req.add_header('Content-Length', str(os.fstat(f.fileno()).st_size))
                with self._open(req, timeout=TIMEOUT) as resp:
                    if sink is not None:
                        shutil.copyfileobj(resp, sink)
                        return b''
                    return resp.read()
            finally:
                if f is not None:
                    f.close()
        except urllib.error.HTTPError as e:
            if missing_ok and e.code == 404:
                return b''
            if exists_ok and e.code == 412:
                return None
            reason = ''
            try:
                reason = (json.loads(e.read()).get('error', {}).get('message') or '')[:80]
            except Exception:
                pass
            raise BackupError(f'{method} {what}: HTTP {e.code} {reason}'.strip()) from None
        except (urllib.error.URLError, OSError) as e:
            raise BackupError(f'{method} {what}: {type(e).__name__}: {getattr(e, "reason", e)}'[:200]) from None

    def put(self, key: str, path: Path, create_only: bool = False) -> bool:
        """True once written; ``create_only`` adds ``ifGenerationMatch=0`` (only if no live object has the name) and
        returns False on its 412 (``DirTarget.put``)."""
        url = f'{self.api}/upload/storage/v1/b/{_q(self.bucket)}/o?uploadType=media&name={_q(key, "")}'
        if create_only:
            url += '&ifGenerationMatch=0'
        return self._request('POST', url, key, source=Path(path), exists_ok=create_only) is not None

    def get(self, key: str, path: Path) -> None:
        with Path(path).open('wb') as f:
            self._request('GET', self._object(key) + '?alt=media', key, sink=f)

    def list(self, prefix: str = '') -> list[dict]:
        out, token = [], None
        while True:
            q = {'prefix': prefix, 'fields': 'items(name,size),nextPageToken', **({'pageToken': token} if token else {})}
            url = f'{self.api}/storage/v1/b/{_q(self.bucket)}/o?' + urllib.parse.urlencode(q)
            page = json.loads(self._request('GET', url, '(bucket)') or b'{}')
            out += [{'key': i['name'], 'bytes': int(i.get('size') or 0)} for i in page.get('items', [])]
            token = page.get('nextPageToken')
            if not token:
                return sorted(out, key=lambda r: r['key'])

    def delete(self, key: str) -> None:
        self._request('DELETE', self._object(key), key, missing_ok=True)


def target():
    """The configured target: ``BACKUP_GCS_BUCKET`` (Cloud Storage, keyless), else the S3 bucket (``BACKUP_*``
    variables), else ``BACKUP_DIR``, else None."""
    env = os.environ
    if env.get('BACKUP_GCS_BUCKET'):
        return GCSTarget(env['BACKUP_GCS_BUCKET'], env.get('BACKUP_GCS_TOKEN', ''))
    if env.get('BACKUP_BUCKET'):
        return S3Target(env['BACKUP_BUCKET'], env.get('BACKUP_ENDPOINT', ''), env.get('BACKUP_ACCESS_KEY_ID', ''),
                        env.get('BACKUP_SECRET_ACCESS_KEY', ''), env.get('BACKUP_REGION') or 'auto',
                        env.get('BACKUP_S3_PATH_STYLE') == '1')
    if env.get('BACKUP_DIR'):
        return DirTarget(env['BACKUP_DIR'])
    return None


# ------------------------------------------------------------------ one run, retention, schedule


def key_for(day: dt.date) -> str:
    return f'{PREFIX}{day.isoformat()}.tar.gz'


def dailies(tgt) -> list[dict]:
    return [r for r in tgt.list(PREFIX) if NAME.match(r['key'])]


def hourly_key_for(now: dt.datetime) -> str:
    return f'{HOURLY_PREFIX}{now.strftime("%Y-%m-%dT%H")}.tar.gz'


def hourlies(tgt) -> list[dict]:
    return [r for r in tgt.list(HOURLY_PREFIX) if HOURLY_NAME.match(r['key'])]


def prune_hourlies(tgt, keep: int = HOURLY_KEEP) -> list[str]:
    """Delete the oldest hourly decision-record archives beyond ``keep`` (keys sort by UTC hour). Returns deleted keys."""
    rows = hourlies(tgt)
    old = [r['key'] for r in rows[:-keep]] if keep > 0 and len(rows) > keep else []
    for k in old:
        tgt.delete(k)
    return old


def snapshot_hourly(root: Path, out: Path, now: dt.datetime | None = None) -> dict:
    """Write the hourly gzipped tar of decision records (desk.sqlite, state.json, *.jsonl*) from ``root`` to ``out``."""
    return snapshot(root, out, now, files_fn=_hourly_files)


def run_hourly(tgt=None, root: Path | None = None, now: dt.datetime | None = None, keep: int = HOURLY_KEEP) -> dict:
    """One hourly decision-record backup (#1793): snapshot ``_hourly_files``, upload as this UTC hour's archive, prune."""
    tgt = tgt or target()
    if tgt is None:
        raise BackupError('no backup target: set the BACKUP_* bucket variables or BACKUP_DIR')
    now = now or dt.datetime.now(dt.timezone.utc)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='backup-hourly-') as tmp:
        archive = Path(tmp) / 'hourly.tar.gz'
        manifest = snapshot_hourly(Path(root or DATA), archive, now)
        if manifest.get('integrity_failed'):
            raise BackupError('SQLite integrity failed; hourly backup not uploaded')
        key = hourly_key_for(now)
        tgt.put(key, archive)
        size = archive.stat().st_size
    kept = hourlies(tgt)
    if key not in {r['key'] for r in kept}:
        raise BackupError(f'{key} is not in the target after the upload')
    deleted = prune_hourlies(tgt, keep)
    return {'key': key, 'target': tgt.label, 'files': len(manifest['files']), 'bytes': manifest['bytes'], 'archive_bytes': size,
            'integrity_failed': manifest.get('integrity_failed', []), 'deleted': deleted, 'hourlies': len(kept) - len(deleted),
            'seconds': round(time.monotonic() - started, 2), 'at': now.isoformat(timespec='seconds')}


def prune(tgt, keep: int = KEEP) -> list[str]:
    """Delete the oldest dailies beyond ``keep`` (keys sort by date). Returns the deleted keys."""
    rows = dailies(tgt)
    old = [r['key'] for r in rows[:-keep]] if keep > 0 and len(rows) > keep else []
    for k in old:
        tgt.delete(k)
    return old


def run(tgt=None, root: Path | None = None, now: dt.datetime | None = None, keep: int = KEEP) -> dict:
    """One backup: the closed recorder days up once (``sync_recorder_days``, whose failures are reported in
    ``recorder_days`` and never stop the rest), then snapshot, upload as today's daily, then prune. Returns a summary
    (no credentials in it)."""
    tgt = tgt or target()
    if tgt is None:
        raise BackupError('no backup target: set the BACKUP_* bucket variables or BACKUP_DIR')
    now = now or dt.datetime.now(dt.timezone.utc)
    started = time.monotonic()
    entries, recorders = sync_recorder_days(tgt, Path(root or DATA), now.date())
    with tempfile.TemporaryDirectory(prefix='backup-out-') as tmp:
        archive = Path(tmp) / 'volume.tar.gz'
        manifest = snapshot(Path(root or DATA), archive, now, recorders=(entries, recorders['missing']))
        if manifest.get('integrity_failed'):
            raise BackupError('SQLite integrity failed; backup not uploaded')
        key = key_for(now.date())
        tgt.put(key, archive)
        size = archive.stat().st_size
    kept = dailies(tgt)
    if key not in {r['key'] for r in kept}:
        raise BackupError(f'{key} is not in the target after the upload')
    deleted = prune(tgt, keep)
    return {'key': key, 'target': tgt.label, 'files': len(manifest['files']), 'bytes': manifest['bytes'], 'archive_bytes': size,
            'recorder_days': {k: v for k, v in recorders.items() if k not in ('missing', 'new')},
            'recorder_new': recorders['new'],
            'integrity_failed': manifest.get('integrity_failed', []), 'deleted': deleted, 'dailies': len(kept) - len(deleted),
            'seconds': round(time.monotonic() - started, 2), 'at': now.isoformat(timespec='seconds')}


def _load_state() -> dict:
    try:
        return json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(p)


def due(now: dt.datetime, state: dict) -> bool:
    """Inside [AT, UNTIL) UTC, today's backup not done, attempts left and the last attempt at least RETRY_S ago."""
    if not AT <= now.time() < UNTIL:
        return False
    today = now.date().isoformat()
    if (state.get('last_ok') or {}).get('day') == today:
        return False
    tries = state.get('attempts') or {}
    if tries.get('day') == today:
        if tries.get('n', 0) >= MAX_ATTEMPTS:
            return False
        last = tries.get('at')
        if last and (now - dt.datetime.fromisoformat(last)).total_seconds() < RETRY_S:
            return False
    return True


STALE_S = 26 * 3600  # no success within this long (of the last one, or of the first attempt): an alarm


def stale(status: dict, now: dt.datetime | None = None) -> str | None:
    """Why ``nightly``'s status is an alarm, or None. A misconfigured target (bucket variables half set) is one at
    once. Otherwise: no success within ``STALE_S`` of the last success or, when none ever succeeded, of the first
    attempt. A failed restore drill of the newest daily is one too, until a later daily drills cleanly. Checked only
    after both of those, a newest success that left recorder day files out of the bucket is one, worded as the
    recorder copies' (research data), until a later run uploads them (#3501). Off
    (``LAB_BACKUP=0``) and not configured at all (no bucket variables) are not alarms."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if status.get('status') == 'misconfigured':
        return f"volume backup misconfigured: {status.get('why')}"
    if status.get('status') in ('off', 'not_configured'):
        return None
    drilled, newest = status.get('last_drill') or {}, (status.get('last_ok') or {}).get('key')
    if drilled.get('ok') is False and newest and drilled.get('key') == newest:
        return f"restore drill of {newest} failed: {drilled.get('error')}"
    ok = (status.get('last_ok') or {}).get('at')
    since = ok or status.get('first_attempt_at')
    try:
        age = (now - dt.datetime.fromisoformat(str(since).replace('Z', '+00:00'))).total_seconds() if since else None
    except ValueError:
        age = None
    if age is not None and age > STALE_S:
        err = (status.get('last_error') or {}).get('error')
        head = f'no volume backup since {ok}' if ok else f'no volume backup has succeeded since the first attempt at {since}'
        return f'{head} (last error: {err})'
    # Last, so it never hides the two alarms above about the desk's own state (#3650 risk review).
    rec = (status.get('last_ok') or {}).get('recorder_days') or {}
    if rec.get('failed'):
        return (f"recorder copies only (the desk's state is backed up, {newest}): {rec['failed']} closed recorder "
                f"day files not in the bucket: {rec.get('error')}")
    return None


_RUN = {'thread': None}
_HOURLY_RUN = {'thread': None}
_LOCK = threading.Lock()


def hourly_due(now: dt.datetime, state: dict) -> bool:
    """Whether this UTC hour's decision-record backup is due (#1793): not yet succeeded this hour, attempts left,
    and at least HOURLY_RETRY_S since the last attempt in this hour."""
    hour = now.strftime('%Y-%m-%dT%H')
    if (state.get('last_hourly_ok') or {}).get('hour') == hour:
        return False
    tries = state.get('hourly_attempts') or {}
    if tries.get('hour') == hour:
        if tries.get('n', 0) >= HOURLY_MAX_ATTEMPTS:
            return False
        last = tries.get('at')
        if last and (now - dt.datetime.fromisoformat(last)).total_seconds() < HOURLY_RETRY_S:
            return False
    return True


def hourly(now: dt.datetime | None = None, log=None, tgt=None, root: Path | None = None) -> dict:
    """The scheduler's hourly check (#1793): copy JSONL tails, state.json and desk.sqlite to the bucket once per UTC
    hour on its own thread. Waits if the nightly or an earlier hourly thread is still running."""
    now = now or dt.datetime.now(dt.timezone.utc)
    state = _load_state()
    base = {'enabled': enabled(), 'keep': HOURLY_KEEP,
            'last_ok': state.get('last_hourly_ok'), 'last_error': state.get('last_hourly_error')}
    if not enabled():
        return {**base, 'status': 'off', 'why': f'{SWITCH}=0'}
    try:
        tgt = tgt or target()
    except BackupError as e:
        return {**base, 'status': 'misconfigured', 'why': str(e)}
    if tgt is None:
        return {**base, 'status': 'not_configured', 'why': 'no BACKUP_* bucket variables and no BACKUP_DIR'}
    base['target'] = tgt.label
    hour = now.strftime('%Y-%m-%dT%H')
    with _LOCK:
        state = _load_state()
        running = ((_HOURLY_RUN['thread'] is not None and _HOURLY_RUN['thread'].is_alive())
                   or (_RUN['thread'] is not None and _RUN['thread'].is_alive()))
        if running or not hourly_due(now, state):
            return {**base, 'status': 'running' if (_HOURLY_RUN['thread'] is not None and _HOURLY_RUN['thread'].is_alive()) else 'idle'}
        tries = state.get('hourly_attempts') or {}
        n = tries.get('n', 0) + 1 if tries.get('hour') == hour else 1
        state['hourly_attempts'] = {'hour': hour, 'n': n, 'at': now.isoformat(timespec='seconds')}
        _save_state(state)

        def work():
            try:
                out = run_hourly(tgt, root, now)
                if out.get('integrity_failed'):
                    raise BackupError('SQLite integrity failed; hourly backup not successful')
                with _LOCK:
                    s = _load_state()
                    s.update(last_hourly_ok={'hour': hour, **out}, last_hourly_error=None)
                    _save_state(s)
            except Exception as e:
                with _LOCK:
                    s = _load_state()
                    s['last_hourly_error'] = {'at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
                                              'error': f'{type(e).__name__}: {e}'[:300], 'attempt': n}
                    _save_state(s)
                if log:
                    log('error', f'Hourly decision backup failed (attempt {n} of {HOURLY_MAX_ATTEMPTS}): {type(e).__name__}: {e}'[:300])
        _HOURLY_RUN['thread'] = threading.Thread(target=work, name='hourly-backup', daemon=True)
        _HOURLY_RUN['thread'].start()
        return {**base, 'status': 'started', 'attempt': n}


def nightly(now: dt.datetime | None = None, log=None, tgt=None, root: Path | None = None) -> dict:
    """The scheduler's check (every few minutes): start today's backup on its own thread when ``due``. Returns the
    status: switch, target, whether one is running, the last success, the last error and ``first_attempt_at`` (when
    the first backup was tried: with no success since, the alarm in ``stale`` counts from there)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    state = _load_state()
    base = {'enabled': enabled(), 'window_utc': f'{AT:%H:%M}-{UNTIL:%H:%M}', 'keep': KEEP,
            'last_ok': state.get('last_ok'), 'last_error': state.get('last_error'), 'last_drill': state.get('last_drill'),
            'first_attempt_at': state.get('first_attempt_at') or (state.get('attempts') or {}).get('at')}
    if not enabled():
        return {**base, 'status': 'off', 'why': f'{SWITCH}=0'}
    try:
        tgt = tgt or target()
    except BackupError as e:
        return {**base, 'status': 'misconfigured', 'why': str(e)}
    if tgt is None:
        return {**base, 'status': 'not_configured', 'why': 'no BACKUP_* bucket variables and no BACKUP_DIR'}
    base['target'] = tgt.label
    with _LOCK:
        running = _RUN['thread'] is not None and _RUN['thread'].is_alive()
        if running or not due(now, state):
            return {**base, 'status': 'running' if running else 'idle'}
        tries = state.get('attempts') or {}
        n = tries.get('n', 0) + 1 if tries.get('day') == now.date().isoformat() else 1
        state['attempts'] = {'day': now.date().isoformat(), 'n': n, 'at': now.isoformat(timespec='seconds')}
        state.setdefault('first_attempt_at', now.isoformat(timespec='seconds'))
        _save_state(state)

        def work():
            try:
                out = run(tgt, root, now)
                new = out.pop('recorder_new', [])
                if out.get('integrity_failed'):
                    raise BackupError('SQLite integrity failed; backup not successful')
                with _LOCK:
                    s = _load_state()
                    s.update(last_ok={'day': now.date().isoformat(), **out}, last_error=None)
                    _save_state(s)
                rec = {'uploaded': 0, 'held': 0, 'failed': 0, **(out.get('recorder_days') or {})}
                if log:
                    log('system', f"Volume backup {out['key']} to {out['target']}: {out['files']} files, "
                                  f"{out['archive_bytes'] / 1e6:.1f} MB, {out['dailies']} dailies kept; recorder days "
                                  f"{rec['uploaded']} uploaded, {rec['held']} held"
                                  + (f"; SQLite integrity FAILED: {', '.join(out['integrity_failed'])}" if out['integrity_failed'] else ''))
                    if rec['failed']:
                        log('error', f"{rec['failed']} recorder day files not backed up (tried again next run): "
                                     f"{rec['error']}"[:300])
            except Exception as e:
                with _LOCK:
                    s = _load_state()
                    s['last_error'] = {'at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
                                       'error': f'{type(e).__name__}: {e}'[:300], 'attempt': n}
                    _save_state(s)
                if log:
                    log('error', f'Volume backup failed (attempt {n} of {MAX_ATTEMPTS}): {type(e).__name__}: {e}'[:300])
                return
            try:  # the restore drill: today's daily, downloaded back, verified and unpacked into a temporary directory,
                # every recorder day it lists checked in the bucket, and the ones uploaded tonight read back
                record = {**drill_record(drill(tgt=tgt, key=out['key'], fetch=new)),
                          'at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}
                if log:
                    log('system', f"Restore drill of {out['key']}: {record['files']} files back in "
                                  f"{record['restore_seconds']} s, SQLite {', '.join(sorted(set(record['integrity'].values()))) or 'none'}")
            except Exception as e:
                record = {'ok': False, 'key': out['key'], 'at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
                          'error': f'{type(e).__name__}: {e}'[:300]}
                if log:
                    log('error', f"Restore drill of {out['key']} failed: {record['error']}"[:300])
            with _LOCK:
                s = _load_state()
                s['last_drill'] = record
                _save_state(s)
        _RUN['thread'] = threading.Thread(target=work, name='volume-backup', daemon=True)
        _RUN['thread'].start()
        return {**base, 'status': 'started', 'attempt': n}


# ------------------------------------------------------------------ restore


def _rel_parts(path: str) -> tuple[str, ...]:
    """The components of a relative volume path, or BackupError. Every component must be a plain name: no empty one
    (``files//abs`` would become ``/abs`` once the prefix is stripped), no ``.``/``..``, no leading ``/``, no ``\\``."""
    parts = str(path).split('/')
    if not path or '\\' in path or any(p in ('', '.', '..') for p in parts):
        raise BackupError(f'refusing archive path {path!r}')
    return tuple(parts)


def _safe_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """The archive's members, refused as a whole unless every one is a regular file named ``manifest.json`` or
    ``files/<clean relative path>`` (the only shape ``snapshot`` writes): no links, devices, directories, absolute
    or ``..`` paths, or empty path components."""
    out = []
    for m in tar.getmembers():
        if not m.isfile() or (m.name != MANIFEST and (not m.name.startswith('files/') or len(_rel_parts(m.name)) < 2)):
            raise BackupError(f'refusing archive member {m.name!r}')
        out.append(m)
    return out


def _read_manifest(tar: tarfile.TarFile, members: list) -> dict:
    m = next((m for m in members if m.name == MANIFEST), None)
    if m is None:
        raise BackupError('archive has no manifest.json')
    try:
        manifest = json.loads(tar.extractfile(m).read())
        files = manifest['files']
        for f in files:
            _rel_parts(f['path'])
        for r in manifest.get('recorder_days') or []:  # restore fetches these from recorders/: closed day files only
            if not closed_recorder_day(Path(*_rel_parts(r['path'])), dt.date.max) or not isinstance(r['sha256'], str):
                raise BackupError(f"refusing recorder day path {r['path']!r}")
        return manifest
    except BackupError:
        raise
    except Exception as e:
        raise BackupError(f'unreadable manifest.json ({type(e).__name__})') from None


def verify(archive: Path) -> dict:
    """Check an archive against its manifest before anything is unpacked: only regular files under clean paths
    (``_safe_members``), exactly the files the manifest lists (none missing, none extra, none listed under another
    listed file, which no volume can hold), each with its sha256, and every SQLite file passing ``integrity_check``.
    Returns the manifest; raises BackupError on any mismatch."""
    with tempfile.TemporaryDirectory(prefix='backup-verify-') as tmp, tarfile.open(archive, 'r:gz') as tar:
        members = _safe_members(tar)
        manifest = _read_manifest(tar, members)
        by_path = {m.name[len('files/'):]: m for m in members if m.name != MANIFEST}
        listed = {f['path'] for f in manifest['files']}
        problems = [f'{p}: not in the manifest' for p in sorted(set(by_path) - listed)]
        if manifest.get('integrity_failed'):
            problems.append('manifest records failed SQLite integrity')
        if len(listed) != len(manifest['files']):
            problems.append('the manifest lists a path twice')
        problems += [f"{r['path']}: listed both as a file and as a recorder day"
                     for r in manifest.get('recorder_days') or [] if r['path'] in listed]
        problems += [f'{p}: listed under a file the manifest also lists' for p in sorted(listed)
                     if any('/'.join(p.split('/')[:i]) in listed for i in range(1, p.count('/') + 1))]
        for f in manifest['files']:
            m = by_path.get(f['path'])
            if m is None:
                problems.append(f"{f['path']}: missing")
                continue
            p = Path(tmp) / 'check'
            with tar.extractfile(m) as src, p.open('wb') as out:
                shutil.copyfileobj(src, out)
            if _sha256(p) != f.get('sha256'):
                problems.append(f"{f['path']}: sha256 differs")
            elif f.get('kind') == 'sqlite' or Path(f['path']).suffix in SQLITE_SUFFIXES:
                # Old archives could label a failed raw DB copy as kind=file. Neither
                # that label nor a correct hash establishes database integrity.
                if f.get('kind') == 'sqlite' and f.get('integrity') != 'ok':
                    problems.append(f"{f['path']}: SQLite snapshot integrity unverified")
                con = sqlite3.connect(p)
                try:
                    if con.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                        problems.append(f"{f['path']}: integrity_check failed")
                except sqlite3.DatabaseError:
                    problems.append(f"{f['path']}: not a readable SQLite file")
                finally:
                    con.close()
            p.unlink()
        if problems:
            raise BackupError('archive does not match its manifest: ' + '; '.join(problems[:10]))
        return manifest


# A new file only: fail rather than open whatever already sits at the name, and never through a symlink (#131, #393).
_NEW_FILE = os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
_PART_FLAGS = os.O_RDWR | _NEW_FILE
# A directory, opened by one name inside an already open directory and never through a symlink (#406).
_DIR_FLAGS = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)


def _restore_dst(root: Path, rel: str, to: Path) -> tuple[Path, tuple[str, ...]]:
    """Where restore writes the manifest path ``rel``: ``(dst, where)``, with ``dst`` under ``root`` (``to`` resolved)
    and ``where`` the directory it goes in, resolved, as names below ``root`` (``_open_dir`` opens it). ``BackupError``
    if the file or its directory resolves outside ``root`` (``resolve`` follows every component, so a symlink already
    inside ``to`` is caught too, and so is a directory linked out of ``to`` whose entry links back in, #406), or if one
    of its directories is already something else. Each parent component that exists must be a directory (a link to a
    directory inside ``to`` counts, and ``where`` names the directory it links to): a regular file, or a dangling link,
    where a directory belongs is refused and left in place, rather than failing at ``mkdir`` after earlier files were
    written. Components that do not exist yet are created later, by ``_open_dir``."""
    parts = _rel_parts(rel)
    dst = root.joinpath(*parts)
    home = dst.parent.resolve()
    if root not in dst.resolve().parents or (home != root and root not in home.parents):
        raise BackupError(f'refusing to write {rel!r} outside {to}')
    parent = root
    for name in parts[:-1]:
        parent = parent / name
        try:
            is_dir = stat.S_ISDIR(os.stat(parent).st_mode)
        except FileNotFoundError:
            if not os.path.lexists(parent):
                break  # neither it nor anything below it exists yet
            is_dir = False  # a dangling link
        if not is_dir:
            raise BackupError(f'refusing to restore {rel!r}: {parent} exists and is not a directory (restore never '
                              'replaces it; inspect and remove it, then restore again)')
    return dst, home.relative_to(root).parts


def _leftover_part(part: Path, rel: str, *, dir_fd: int | None = None, verb: str = 'restore') -> bool:
    """Whether a regular file, the leftover of an interrupted restore, sits at restore's temporary name ``part``
    (``<file>.restore-part``), looked at without following it (``lstat``). Anything else there (a symlink, dangling or
    not, a directory, a fifo) raises ``BackupError`` and is left in place for inspection: restore never creates one
    (#131). False when nothing is there, or when a parent is not a directory (``_restore_dst`` refuses that before
    anything is written, so only a change while restore runs gets here, and creating the file then fails). With
    ``dir_fd``, ``part``'s name is looked up in that open directory, not by path (#406). ``DirTarget.put`` checks its
    ``<key>.part`` the same way (``verb`` 'upload', #393)."""
    try:
        st = os.lstat(part.name, dir_fd=dir_fd) if dir_fd is not None else os.lstat(part)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if not stat.S_ISREG(st.st_mode):
        raise BackupError(f'refusing to {verb} {rel!r}: {part} exists and is not a regular file ({verb} never '
                          f'creates one; inspect and remove it, then {verb} again)')
    return True


def _new_part(part: Path, rel: str, flags: int, *, dir_fd: int | None = None, verb: str = 'restore',
              doing: str = 'restoring') -> int:
    """Create the temporary file ``part`` with ``flags`` (which include ``_NEW_FILE``) and return its open descriptor.
    ``part`` is always a file this call creates. A regular file already at that name, the leftover of an interrupted
    run, is unlinked first: only its name goes, never its bytes, so a hard link to a file elsewhere is left as it was.
    Anything else there is refused (``_leftover_part``). Something that appears after that check (a symlink, a hard
    link) makes the create fail (``O_EXCL``/``O_NOFOLLOW``); it is never followed or written through. With ``dir_fd``
    each step names ``part`` inside that open directory, never by path (#406). Restore (#131) and ``DirTarget.put``
    (#393) share it."""
    name = part.name if dir_fd is not None else part
    if _leftover_part(part, rel, dir_fd=dir_fd, verb=verb):
        os.unlink(name, dir_fd=dir_fd)
    try:
        return os.open(name, flags, 0o666, dir_fd=dir_fd)
    except FileExistsError:
        raise BackupError(f'refusing to {verb} {rel!r}: {part} appeared while {doing}') from None


def _same_file(fd: int, path: Path, dir_fd: int | None) -> bool:
    """Whether ``path``'s name (inside the open directory ``dir_fd``, else by path; a link there is not followed) is the
    file open at ``fd``: the same device and inode. ``fd`` is still open, so its inode cannot have been freed and handed
    to a file that replaced it (#406)."""
    try:
        st = os.stat(path.name if dir_fd is not None else path, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    own = os.fstat(fd)
    return (st.st_dev, st.st_ino) == (own.st_dev, own.st_ino)


def _discard(fd: int, part: Path, dir_fd: int | None) -> None:
    """After a failure, remove the temporary file ``part``, but only while its name is still the file open at ``fd``.
    Anything else that stands there now is left in place."""
    try:
        if _same_file(fd, part, dir_fd):
            os.unlink(part.name if dir_fd is not None else part, dir_fd=dir_fd)
    except FileNotFoundError:
        pass


def _write_part(part: Path, src, sha256: str, rel: str, *, dir_fd: int | None = None) -> int:
    """Write ``src`` to restore's temporary file ``part`` (``<file>.restore-part``), check its sha256 (issue #131),
    and return the written file's descriptor, still open; the caller closes it.

    ``part`` is always a file this call creates (``_new_part`` with ``_PART_FLAGS``: a regular leftover is unlinked
    first, its name only; anything else there is refused, checked again here although ``restore`` checked every name
    before writing its first file; something that appears after this check makes the create fail rather than be
    followed). ``_place`` passes
    ``dir_fd``, the directory it opened for the file, and every step then names ``part`` inside it (#406). The written
    bytes are read back through the same descriptor, not by name, to be hashed. The descriptor stays open so that
    ``_place`` can check that the name it renames is still this file (``_same_file``). On any failure the temporary
    file is removed (``_discard``); ``BackupError`` if the bytes differ."""
    fd = _new_part(part, rel, _PART_FLAGS, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, 'w+b', closefd=False) as out:
            shutil.copyfileobj(src, out)
            out.flush()
            out.seek(0)
            h = hashlib.sha256()
            for chunk in iter(lambda: out.read(1 << 20), b''):
                h.update(chunk)
        if h.hexdigest() != sha256:
            raise BackupError(f'{rel}: sha256 differs while unpacking')
        return fd
    except BaseException:
        _discard(fd, part, dir_fd)
        os.close(fd)
        raise


def _open_dir(root_fd: int, where: tuple[str, ...], rel: str, root: Path, *, create: bool = True) -> int:
    """The directory ``root/where`` as a new open descriptor, reached from ``root_fd`` one name at a time with
    ``O_NOFOLLOW`` (``_DIR_FLAGS``), so no path is resolved again after ``_restore_dst`` checked it (#406). ``where`` is
    that check's resolved directory, so a link to a directory inside ``to`` has already been followed there. A name that
    is a symlink now, or no longer a directory, changed while restoring: ``BackupError``, and nothing is followed.
    With ``create``, a missing directory is made (``os.mkdir`` inside its parent's descriptor), then opened the same
    way."""
    fd = os.dup(root_fd)
    try:
        for i, name in enumerate(where):
            try:
                try:
                    nxt = os.open(name, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(name, 0o777, dir_fd=fd)
                    except FileExistsError:
                        pass  # made meanwhile: it is opened, and so checked, just below
                    nxt = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except OSError as e:
                if e.errno not in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT):
                    raise
                raise BackupError(f'refusing to restore {rel!r}: {root.joinpath(*where[:i + 1])} changed while '
                                  'restoring (it is no longer a directory there; restore never follows a link '
                                  'there)') from None
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def _still_there(root_fd: int, where: tuple[str, ...], rel: str, root: Path, dir_fd: int) -> bool:
    """Whether walking from ``root_fd`` to ``where`` again (``_open_dir``, nothing created) reaches the directory open
    at ``dir_fd``: the same device and inode. False when it no longer leads to a directory, or leads to another one."""
    try:
        again = _open_dir(root_fd, where, rel, root, create=False)
    except BackupError:
        return False
    try:
        a, b = os.fstat(again), os.fstat(dir_fd)
        return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
    finally:
        os.close(again)


def _root_unmoved(root: Path, root_fd: int, rel: str) -> None:
    """``BackupError`` unless ``root`` (``to``, resolved once when restore starts) still names the directory open at
    ``root_fd``: the same device and inode, with a link now at ``root`` itself not followed (``lstat``). Restore writes
    every file from ``root_fd``, so a target that another process moves (renames) while restoring would take every
    later file with it, and restore would report success at a place that no longer holds them (#492). ``root``'s
    ancestors are not resolved again: one that is moved makes ``root`` missing (refused), one swapped for a link to
    where the same directory now stands passes, since restore still writes into the directory that stands at
    ``root``."""
    try:
        st = os.lstat(root)
    except (FileNotFoundError, NotADirectoryError):
        st = None
    own = os.fstat(root_fd)
    if st is None or (st.st_dev, st.st_ino) != (own.st_dev, own.st_ino):
        raise BackupError(f'{rel}: {root} moved while restoring; restore writes into the target directory it opened, '
                          'which is no longer at that place, and what it wrote went with it (inspect both and restore '
                          'again)')


def _place(root: Path, to: Path, rel: str, src, sha256: str, root_fd: int, exclusive: bool = False) -> Path:
    """Write ``src`` to ``rel`` under ``root`` the way restore writes every file (#131, #406):

    - its place is checked (``_restore_dst``), which also resolves the directory it goes in;
    - that directory is opened from ``root_fd`` (``root``, opened once per restore), one name at a time and never
      through a link (``_open_dir``). Every later step names the file inside that open directory, not by path, so a
      directory swapped for a link out of ``to`` after the check is refused rather than followed;
    - a new temporary file there is checked against ``sha256`` (``_write_part``) and stays open;
    - the temporary name is checked to still be that file (``_same_file``), renamed over the file itself (a symlink
      there, inside ``to``, is replaced, not followed), and the file's name is checked to be that file again. A
      temporary file replaced after its hash was checked is therefore never reported as restored. With ``exclusive``
      (the recorder backfill, #3659) it is hard-linked to the file's name instead, which fails if anything stands
      there by then, even a file that appeared after the caller checked the name was free; the temporary name is
      then removed;
    - the directory is walked to again from ``root_fd``, and must still be the one the file was written into;
    - ``root`` must still be the directory open at ``root_fd`` (``_root_unmoved``) after the place check, before
      anything is written, and again after the rename, before that walk (#492).

    ``BackupError`` when any of these changed while restoring; the file is then not reported restored."""
    dst, where = _restore_dst(root, rel, to)
    _root_unmoved(root, root_fd, rel)
    part = dst.with_name(dst.name + '.restore-part')
    dir_fd = _open_dir(root_fd, where, rel, root)
    try:
        fd = _write_part(part, src, sha256, rel, dir_fd=dir_fd)
        try:
            if not _same_file(fd, part, dir_fd):
                raise BackupError(f'refusing to restore {rel!r}: {part} was replaced after its sha256 was checked '
                                  f'(nothing was renamed over {dst.name}; inspect it and restore again)')
            try:
                if exclusive:  # a hard link fails on any name already there, so nothing is ever replaced
                    os.link(part.name, dst.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
                else:
                    os.rename(part.name, dst.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except FileExistsError:
                _discard(fd, part, dir_fd)
                raise BackupError(f'{rel}: something else appeared there while restoring (left in place)') from None
            except BaseException:
                _discard(fd, part, dir_fd)
                raise
            if exclusive:
                _discard(fd, part, dir_fd)  # the temporary name only; the file stays at dst
            if not _same_file(fd, dst, dir_fd):
                raise BackupError(f'{rel}: {dst} was replaced while restoring; it does not hold the file whose sha256 '
                                  'was checked (left for inspection; restore again)')
        finally:
            os.close(fd)
        _root_unmoved(root, root_fd, rel)
        if not _still_there(root_fd, where, rel, root, dir_fd):
            raise BackupError(f'{rel}: {dst.parent} moved while restoring; the file went into the directory restore '
                              'had opened, which is no longer at that place (inspect it and restore again)')
    finally:
        os.close(dir_fd)
    return dst


def _write_fence(root: Path, to: Path, fence: dict, root_fd: int) -> Path:
    """Write the post-restore entry fence (``FENCE``, #373) with the same checks as a restored file."""
    data = (json.dumps(fence, indent=1, sort_keys=True) + '\n').encode()
    return _place(root, to, FENCE, io.BytesIO(data), hashlib.sha256(data).hexdigest(), root_fd)


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def _recorder_problems(tgt, entries: list[dict]) -> list[str]:
    """The manifest's recorder days (``recorder_days``) that ``recorders/`` lacks, or holds at another size."""
    if not entries:
        return []
    have = {r['key']: r['bytes'] for r in tgt.list(RECORDER_PREFIX)}
    out = []
    for e in entries:
        got = have.get(RECORDER_PREFIX + e['path'])
        if got != e['bytes']:
            out.append(f"{e['path']}: " + ('not in the bucket' if got is None else f"{got} bytes, archived {e['bytes']}"))
    return out


def check_recorder_days(tgt, entries: list[dict], fetch=()) -> dict:
    """The nightly drill's recorder check (#3501), with no restore of them: every day ``entries`` lists is in
    ``recorders/`` at its size, and each one whose key is in ``fetch`` (the run's uploads) is downloaded into a
    temporary file and its sha256 checked, so every day file is read back once. ``BackupError`` on any difference."""
    problems = _recorder_problems(tgt, entries)
    fetch, fetched = set(fetch), 0
    with tempfile.TemporaryDirectory(prefix='backup-recorders-') as tmp:
        p = Path(tmp) / 'day.ndjson.gz'
        for e in entries:
            if RECORDER_PREFIX + e['path'] not in fetch:
                continue
            tgt.get(RECORDER_PREFIX + e['path'], p)
            fetched += 1
            if _sha256(p) != e['sha256']:
                problems.append(f"{e['path']}: sha256 differs in the bucket")
            p.unlink()
    if problems:
        raise BackupError(f'{len(problems)} recorder day files do not match the archive: ' + '; '.join(problems[:5]))
    return {'listed': len(entries), 'in_bucket': len(entries), 'read_back': fetched}


def restore(to: Path, day: str | None = None, key: str | None = None, tgt=None, force: bool = False,
            hourly: bool = False, recorders: bool = False) -> dict:
    """Download a daily (``day`` YYYY-MM-DD, ``key``, or the newest; or the newest hourly with ``hourly=True``), verify it (``verify``: nothing is written from
    an archive that fails), then unpack exactly the manifest's files into ``to`` (the volume layout: ``lab-live/…``,
    ``venues/…``), each resolved inside ``to`` and hashed again as it is written (``_write_part``: a new temporary file,
    never a symlink or other entry already at its name). Every file's place (inside ``to``, each existing parent a
    directory) and temporary name are checked before the first file is written, so a refusal leaves ``to`` as it was.
    ``to`` must be empty or absent unless ``force``. ``to`` is opened once, and each file is written from that
    descriptor into a directory reached one name at a time, never through a link, and is renamed into place only while
    its temporary name still holds the file that was hashed (``_place``, #406). ``to`` and its ancestors are resolved
    once; before and after each file, that resolved path must still name the directory opened, so a target moved while
    restoring fails the restore rather than receive the rest of it elsewhere (``_root_unmoved``, #492).

    The post-restore entry fence (#373): once those checks pass and before the first file, restore writes ``FENCE``
    (``lab-live/restore-fence.json``) with ``status: 'restoring'`` and the backup's identity (key, manifest time and
    commit, the archive's sha256); after the last file it writes it again with ``status: 'restored'``. A restore that
    stops part way therefore leaves a fence that no reconciliation accepts. The backup's own copy of the fence (a backup
    taken while an earlier fence stood) is never written over the new one; ``backup_was_fenced`` records it.

    Recorder day files (#3501): the archive alone by default, so the desk's state comes back first and never waits on,
    or fails for, the recorders' history (the production restore, ``terraform/prod_vm.cloud-init.yaml``, runs this).
    ``recorders`` (``--recorders``) then backfills the days the manifest lists (``backfill_recorders``) after the fence
    reads ``restored``, so a recorder file never leaves it at ``restoring``. ``restore_recorders`` does the same later,
    into a volume already in use."""
    out, manifest = _restore(to, day, key, tgt, force, hourly)
    if recorders:
        out['recorder_days'].update(backfill_recorders(to, manifest.get('recorder_days') or [], tgt or target()))
    return out


def _pick_key(tgt, day: str | None, key: str | None, hourly: bool) -> str:
    if key:
        return key
    if hourly:
        rows = hourlies(tgt)
        if not rows:
            raise BackupError('the target holds no hourly backup')
        return rows[-1]['key']
    if day:
        return key_for(dt.date.fromisoformat(day))
    rows = dailies(tgt)
    if not rows:
        raise BackupError('the target holds no daily backup')
    return rows[-1]['key']


def _restore(to: Path, day: str | None = None, key: str | None = None, tgt=None, force: bool = False,
             hourly: bool = False) -> tuple[dict, dict]:
    """``restore`` of the archive alone, and the manifest it restored from (``drill`` reads its ``recorder_days``)."""
    tgt = tgt or target()
    if tgt is None:
        raise BackupError('no backup target: set the BACKUP_* bucket variables or BACKUP_DIR')
    to = Path(to)
    if to.exists() and any(to.iterdir()) and not force:
        raise BackupError(f'{to} is not empty (use --force to unpack over it)')
    key = _pick_key(tgt, day, key, hourly)
    with tempfile.TemporaryDirectory(prefix='backup-restore-') as tmp:
        archive = Path(tmp) / 'volume.tar.gz'
        tgt.get(key, archive)
        manifest = verify(archive)
        files = [f for f in manifest['files'] if f['path'] != FENCE]
        fence = {'schema': FENCE_SCHEMA, 'status': 'restoring', 'fenced_at': _utc_now(), 'restored_at': None,
                 'backup': {'key': key, 'created_at': manifest.get('created_at'), 'commit': manifest.get('commit'),
                            'files': len(manifest['files']), 'archive_sha256': _sha256(archive)},
                 'backup_was_fenced': len(files) != len(manifest['files'])}
        for f in files:
            if FENCE.startswith(f['path'] + '/'):
                raise BackupError(f"refusing to restore: the manifest lists {f['path']!r} as a file, where the fence's "
                                  f'directory belongs ({FENCE})')
        to.mkdir(parents=True, exist_ok=True)
        root = to.resolve()
        # All or nothing (#131): every file's place (inside ``to``, every existing parent a directory) and its temporary
        # name are checked before the first file is written, so a refusal at file N leaves files 1..N-1 as they were.
        # Both are checked again per file. The fence's own place is checked with them (#373).
        for rel in [f['path'] for f in files] + [FENCE]:
            dst, _ = _restore_dst(root, rel, to)
            _leftover_part(dst.with_name(dst.name + '.restore-part'), rel)
        root_fd = os.open(root, _DIR_FLAGS)  # every file is written from here, one name at a time (#406)
        try:
            fence_path = _write_fence(root, to, fence, root_fd)  # before the first file: a partial restore is fenced
            with tarfile.open(archive, 'r:gz') as tar:
                by_path = {m.name[len('files/'):]: m for m in _safe_members(tar) if m.name != MANIFEST}
                for f in files:
                    with tar.extractfile(by_path[f['path']]) as src:
                        _place(root, to, f['path'], src, f['sha256'], root_fd)
            fence.update(status='restored', restored_at=_utc_now())
            _write_fence(root, to, fence, root_fd)
        finally:
            os.close(root_fd)
    return {'key': key, 'to': str(to), 'files': len(manifest['files']), 'bytes': manifest['bytes'],
            'created_at': manifest['created_at'], 'commit': manifest.get('commit'), 'fence': str(fence_path),
            'recorder_days': {'listed': len(manifest.get('recorder_days') or []), 'restored': 0,
                              'missing_at_backup': len(manifest.get('recorder_days_missing') or [])}}, manifest


BACKFILL_TRIES = 3        # downloads of one recorder day file before it counts as failed
BACKFILL_PAUSE_S = 10.0   # between two of them


def backfill_recorders(to: Path, days: list[dict], tgt) -> dict:
    """Put the recorder day files ``days`` (a manifest's ``recorder_days``) back under ``to`` from ``recorders/``, one at
    a time through a temporary file, each checked against its sha256 and written with the restore's checks
    (``_place``). A file already there with that sha256 is counted ``present`` and left alone; anything else already
    there (another file, a link) is a failure and left in place, so a re-run is safe, also into the volume in use; so
    is one that appears during the download, as the final write is an exclusive create (``_place`` ``exclusive``). A
    download or sha256 failure is tried ``BACKFILL_TRIES`` times. Failures are collected, never raised, and nothing
    touches the fence. Returns the counts, ``failed`` and its first ``error``."""
    to = Path(to)
    root = to.resolve()
    restored = present = size = 0
    failed: dict[str, str] = {}
    root_fd = os.open(root, _DIR_FLAGS)
    try:
        with tempfile.TemporaryDirectory(prefix='backup-backfill-') as tmp:
            got = Path(tmp) / 'day.ndjson.gz'
            for d in days:
                try:
                    dst, _ = _restore_dst(root, d['path'], to)
                    if os.path.lexists(dst):
                        if stat.S_ISREG(os.lstat(dst).st_mode) and _sha256(dst) == d['sha256']:
                            present += 1
                            continue
                        raise BackupError('something else is already there (left in place)')
                    for attempt in range(1, BACKFILL_TRIES + 1):
                        try:
                            tgt.get(RECORDER_PREFIX + d['path'], got)
                            if _sha256(got) != d['sha256']:
                                raise BackupError('sha256 differs in the bucket')
                            break
                        except BackupError:
                            if attempt == BACKFILL_TRIES:
                                raise
                            time.sleep(BACKFILL_PAUSE_S)
                    with got.open('rb') as src:
                        _place(root, to, d['path'], src, d['sha256'], root_fd, exclusive=True)
                    restored, size = restored + 1, size + d['bytes']
                except (BackupError, OSError) as e:
                    failed[d['path']] = f'{type(e).__name__}: {e}'
                finally:
                    got.unlink(missing_ok=True)
    finally:
        os.close(root_fd)
    first = sorted(failed)[0] if failed else None
    return {'restored': restored, 'present': present, 'bytes': size, 'failed': len(failed),
            'error': f'{first}: {failed[first]}'[:300] if first else None}


def restore_recorders(to: Path, day: str | None = None, key: str | None = None, tgt=None) -> dict:
    """The backfill after a restore (``restore-recorders``): read a daily's manifest (``day``, ``key`` or the newest;
    verified) and ``backfill_recorders`` its days into ``to``, an existing volume, the desk's own while it runs
    (docs/operations/backup-restore.md "Restoring production"). It writes only recorder day files that are absent.
    Pass the ``day`` the volume was restored from: a newer daily lists as closed the day the restored one was still
    recording, whose partial file then differs from the bucket's on every run (#3659)."""
    tgt = tgt or target()
    if tgt is None:
        raise BackupError('no backup target: set the BACKUP_* bucket variables or BACKUP_DIR')
    if not Path(to).is_dir():
        raise BackupError(f'{to} is not a directory')
    key = _pick_key(tgt, day, key, False)
    with tempfile.TemporaryDirectory(prefix='backup-backfill-') as tmp:
        archive = Path(tmp) / 'volume.tar.gz'
        tgt.get(key, archive)
        days = verify(archive).get('recorder_days') or []
    return {'key': key, 'to': str(to), 'listed': len(days), **backfill_recorders(to, days, tgt)}


def _ids_digest(ids) -> str:
    return hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest()[:16]


def summarize(to: Path, cutoff: str | None = None) -> dict:
    """What a restored volume holds, in numbers a live read can be checked against: each SQLite database's
    ``integrity_check`` and table row counts, the ledger's fills per venue (count, newest ``at``) and a digest of the
    fill ids at or before ``cutoff`` (the backup's time; both sides compared as instants in the ledger's ``STAMP`` form,
    ``ledger.utc_stamp``, #3633), ``state.json``'s top-level keys, and ``splits``
    (``split_coherence``: pending orders whose split record is in neither the state nor the log). Counts and digests
    only: no id, account or price leaves this function."""
    out = {'databases': {}, 'state_keys': None}
    stamp = None
    if cutoff:  # only then: the ledger module imports pandas, which the owner's drill (no cutoff) does without
        from lab.accounting.ledger import utc_stamp as stamp
    live = Path(to) / 'lab-live'
    for db in sorted(live.glob('*.sqlite')):
        con = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
        try:
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            out['databases'][db.name] = {
                'integrity': con.execute('PRAGMA integrity_check').fetchone()[0],
                'rows': {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}}
            cols = {r[1] for r in con.execute('PRAGMA table_info(fills)')} if 'fills' in tables else set()
            if db.name == 'ledger.sqlite' and {'id', 'venue', 'at'} <= cols:
                venues = {}
                for venue, n, last in con.execute('SELECT venue, COUNT(*), MAX(at) FROM fills GROUP BY venue'):
                    venues[venue or ''] = {'fills': n, 'last_at': last}
                if stamp:
                    con.create_function('utc_stamp', 1, stamp, deterministic=True)
                    ids = [r[0] for r in con.execute('SELECT id FROM fills WHERE utc_stamp(at) <= ?', (stamp(cutoff),))]
                else:
                    ids = [r[0] for r in con.execute('SELECT id FROM fills')]
                out['ledger'] = {'venues': venues, 'fills_to_cutoff': len(ids), 'fill_ids_digest': _ids_digest(ids),
                                 'cutoff': cutoff}
        finally:
            con.close()
    state = live / 'state.json'
    if state.exists():
        journal = json.loads(state.read_text())
        out['state_keys'] = sorted(journal)
        out['splits'] = split_coherence(journal, live)
    return out


def split_coherence(journal: dict, live: Path) -> dict:
    """The cross-file check of a restored ``lab-live``: every order ``state.json`` still has pending
    (``fill_book.pending``: sent within ``fill_nav.PENDING_MAX_AGE``, so after split records began) has its split
    record, either still queued (``split_outbox``) or in ``fill_splits.jsonl``. ``missing`` > 0 means the state was
    captured after a save that the log was not (the pair ``_copy_rank`` orders). Counts only. Reads no pandas, so the
    owner's drill (ops/gcp_restore_drill.sh) runs it without the research stack."""
    fb = journal.get('fill_book') if isinstance(journal.get('fill_book'), dict) else {}
    pending = fb.get('pending') if isinstance(fb.get('pending'), dict) else {}
    cids = set(pending)
    have = {r.get('cid') for r in fb.get('split_outbox') or [] if isinstance(r, dict)}
    path = live / SPLITS_FILE
    if path.exists():
        with path.open('rb') as fh:
            for raw in fh:
                try:
                    r = json.loads(raw)
                except ValueError:  # a torn line, as the readers skip it
                    continue
                if isinstance(r, dict):
                    have.add(r.get('cid'))
    return {'pending': len(cids), 'missing': len(cids - have)}


def drill_record(d: dict) -> dict:
    """The part of a ``drill`` the nightly status keeps and ``/api/system`` serves: counts and digests only."""
    dbs = d.get('databases') or {}
    return {'ok': True, 'key': d['key'], 'created_at': d.get('created_at'), 'restore_seconds': d.get('restore_seconds'),
            'files': d.get('files'), 'bytes': d.get('bytes'), 'fence_status': d.get('fence_status'),
            'recorder_days': d.get('recorder_days'),
            'integrity': {n: v['integrity'] for n, v in dbs.items()},
            'rows': {n: sum(v['rows'].values()) for n, v in dbs.items()}, 'ledger': d.get('ledger'),
            'state_keys': len(d.get('state_keys') or [])}


def drill(day: str | None = None, tgt=None, keep: Path | None = None, key: str | None = None,
          hourly: bool = False, recorders: bool = False, fetch=()) -> dict:
    """The restore drill (docs/operations/backup-restore.md, "Restore drill"): ``restore`` the newest daily (or ``day``, or the newest hourly
    with ``hourly=True``) into a new
    temporary directory, time it, ``summarize`` what came back, and delete the directory unless ``keep``. It reads
    the bucket and writes only that directory: never the volume, never the bucket. The nightly job runs it on each
    new daily right after the upload (``nightly``), so every backup is proven restorable the day it is made.

    Recorder day files (#3501): by default the drill does not download them all (that is the history the nightly no
    longer stages): ``check_recorder_days`` proves every day the daily lists is in ``recorders/`` at its size and reads
    back and hashes those in ``fetch`` (the nightly passes the run's uploads, so each day file is read back once).
    ``recorders=True`` (``drill --recorders``) backfills them too (``backfill_recorders``), each against its sha256:
    the whole volume, and any day that does not come back fails the drill."""
    tgt = tgt or target()
    with tempfile.TemporaryDirectory(prefix='restore-drill-') as tmp:
        to = Path(keep) if keep else Path(tmp) / 'volume'
        t0 = time.monotonic()
        out, manifest = _restore(to, day=day, key=key, tgt=tgt, hourly=hourly)
        days = manifest.get('recorder_days') or []
        if recorders:
            out['recorder_days'].update(backfill_recorders(to, days, tgt))
            if out['recorder_days']['failed']:
                raise BackupError(f"{out['recorder_days']['failed']} recorder day files did not restore: "
                                  f"{out['recorder_days']['error']}")
        else:
            out['recorder_days'].update(check_recorder_days(tgt, days, fetch))
        seconds = round(time.monotonic() - t0, 2)
        fence = json.loads((to / FENCE).read_text())
        cutoff = (out['created_at'] or '').replace('+00:00', 'Z') or None
        return {**out, 'restore_seconds': seconds, 'fence_status': fence.get('status'),
                **summarize(to, cutoff), 'kept': bool(keep)}


# ------------------------------------------------------------------ CLI


def _target_arg(spec: str | None):
    if spec and spec.startswith('dir:'):
        return DirTarget(spec[4:])
    if spec:
        raise SystemExit('--target takes dir:/path (the bucket comes from the BACKUP_* variables)')
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python3 -m lab.core.backup', description=__doc__.split('\n\n')[0])
    ap.add_argument('--target', help='dir:/path for a local directory target (default: the BACKUP_* bucket, else BACKUP_DIR)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='back up the volume now')
    r.add_argument('--root', help=f'the directory to back up (default {DATA})')
    r.add_argument('--keep', type=int, default=None)
    r.add_argument('--hourly', action='store_true', help='copy only decision records (desk.sqlite, state.json, *.jsonl*) as hourly/')
    ls = sub.add_parser('list', help='the dailies (or --hourly archives) in the target')
    ls.add_argument('--hourly', action='store_true')
    s = sub.add_parser('restore', help='download, verify and unpack a daily (or --hourly), fenced for new entries (#373)')
    s.add_argument('--date', help='YYYY-MM-DD (default: the newest)')
    s.add_argument('--key')
    s.add_argument('--hourly', action='store_true', help='restore the newest hourly decision-record archive')
    s.add_argument('--to', required=True)
    s.add_argument('--force', action='store_true')
    s.add_argument('--recorders', action='store_true',
                   help='then backfill the closed recorder day files from recorders/ (after the fence reads restored)')
    b = sub.add_parser('restore-recorders', help="backfill a daily's recorder day files into an existing volume")
    b.add_argument('--date', help='YYYY-MM-DD (default: the newest)')
    b.add_argument('--key')
    b.add_argument('--to', required=True, help='the volume (absent day files only are written)')
    d = sub.add_parser('drill', help='restore a daily (or --hourly) into a temporary directory, time it and summarize it')
    d.add_argument('--date', help='YYYY-MM-DD (default: the newest)')
    d.add_argument('--key')
    d.add_argument('--hourly', action='store_true', help='drill the newest hourly decision-record archive')
    d.add_argument('--keep', help='restore here and keep it (an empty or new directory)')
    d.add_argument('--recorders', action='store_true',
                   help='also backfill every closed recorder day file, each against its sha256 (the whole volume)')
    v = sub.add_parser('verify', help='verify a local archive against its manifest')
    v.add_argument('archive')
    a = ap.parse_args(argv)
    try:
        tgt = _target_arg(a.target)
        if a.cmd == 'run':
            if a.hourly:
                out = run_hourly(tgt, Path(a.root) if a.root else None, keep=a.keep if a.keep is not None else HOURLY_KEEP)
            else:
                out = run(tgt, Path(a.root) if a.root else None, keep=a.keep if a.keep is not None else KEEP)
        elif a.cmd == 'list':
            t = tgt or target() or _none()
            out = hourlies(t) if a.hourly else dailies(t)
        elif a.cmd == 'restore':
            out = restore(Path(a.to), a.date, a.key, tgt, a.force, hourly=a.hourly, recorders=a.recorders)
        elif a.cmd == 'restore-recorders':
            out = restore_recorders(Path(a.to), a.date, a.key, tgt)
        elif a.cmd == 'drill':
            out = drill(a.date, tgt, Path(a.keep) if a.keep else None, key=a.key, hourly=a.hourly,
                        recorders=a.recorders)
        else:
            m = verify(Path(a.archive))
            out = {'ok': True, 'files': len(m['files']), 'created_at': m['created_at']}
    except BackupError as e:
        print(f'backup: {e}', file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1))
    rec = out.get('recorder_days', out) if isinstance(out, dict) else {}
    if isinstance(rec, dict) and rec.get('failed'):  # a backfill that left days out: re-run it (it is safe to)
        print(f"backup: {rec['failed']} recorder day files did not restore: {rec.get('error')}", file=sys.stderr)
        return 1
    return 0


def _none():
    raise BackupError('no backup target: set the BACKUP_* bucket variables or BACKUP_DIR')


if __name__ == '__main__':
    sys.exit(main())
