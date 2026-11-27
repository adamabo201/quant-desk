"""QA on the nightly volume backup (lab/core/backup.py, PR #111): restore refuses unsafe archives, the schedule never
overlaps a trading window, the scheduler's check never blocks, and a misconfigured or failing bucket fails safe
without its credentials. Two tests pinned the defects sent back on #111 as expectedFailure (an archive member
``files//<absolute path>`` was written outside the restore directory, and a member the manifest does not list was
unpacked unverified); both pass since the fix, and their decorators are gone. No network: the only socket is a refused 127.0.0.1 port."""
from __future__ import annotations

import datetime as dt
import errno
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.core import backup
from tests.core.test_backup import KEY_ID, NOW, SECRET, UTC, _Vol

# UTC trading windows (AGENTS.md / docs/process/process.md): US sessions on weekdays, in summer (EDT) and winter (EST) time,
# and the daily crypto session around 00:10 UTC.
US_WINDOWS = (((13, 40), (14, 20)), ((19, 15), (20, 5)))
CRYPTO_WINDOW = ((23, 50), (0, 25))


def _in(t: dt.time, lo, hi) -> bool:
    lo, hi = dt.time(*lo), dt.time(*hi)
    return lo <= t < hi if lo <= hi else (t >= lo or t < hi)


def trading(now: dt.datetime) -> bool:
    t = now.time()
    if _in(t, *CRYPTO_WINDOW):
        return True
    if now.weekday() >= 5:
        return False
    for shift in (0, 1):  # EST sessions are an hour later in UTC
        for (h0, m0), (h1, m1) in US_WINDOWS:
            if _in(t, (h0 + shift, m0), (h1 + shift, m1)):
                return True
    return False


def archive(path: Path, members: dict, manifest_files: list | None = None) -> None:
    """A gzipped tar with ``manifest.json`` (listing ``manifest_files``) and raw ``members`` (name -> bytes)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {'version': 1, 'created_at': NOW.isoformat(), 'files': manifest_files or [], 'bytes': 0}
    with tarfile.open(path, 'w:gz') as tar:
        for name, data in {'manifest.json': json.dumps(manifest).encode(), **members}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


class RestoreRefusesUnsafeArchives(_Vol):
    def setUp(self):
        super().setUp()
        self.base = Path(self.tmp.name)
        self.key = self.bucket / 'volume' / '2026-09-27.tar.gz'
        self.to = self.base / 'restored'
        self.outside = self.base / 'outside' / 'evil.txt'

    def assertRefused(self):
        with self.assertRaises(backup.BackupError):
            backup.restore(self.to, tgt=self.target)
        self.assertFalse(self.outside.exists(), 'a member was written outside the restore directory')
        self.assertFalse(self.to.exists() and any(self.to.rglob('*')), 'something was unpacked from a refused archive')

    def test_a_dotdot_member_is_refused(self):
        archive(self.key, {'files/../outside/evil.txt': b'x'})
        self.assertRefused()

    def test_an_absolute_member_is_refused(self):
        archive(self.key, {str(self.outside): b'x'})
        self.assertRefused()

    def test_a_link_member_is_refused(self):
        self.key.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(self.key, 'w:gz') as tar:
            data = json.dumps({'version': 1, 'created_at': NOW.isoformat(), 'files': [], 'bytes': 0}).encode()
            info = tarfile.TarInfo('manifest.json')
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
            link = tarfile.TarInfo('files/lab-live/state.json')
            link.type, link.linkname = tarfile.SYMTYPE, str(self.outside)
            tar.addfile(link)
        self.assertRefused()

    def test_a_member_that_is_absolute_after_the_files_prefix_is_refused(self):
        archive(self.key, {'files/' + str(self.outside): b'x'})
        self.assertRefused()

    def test_a_member_the_manifest_does_not_list_is_refused(self):
        backup.run(self.target, self.root, NOW)
        with tarfile.open(self.key) as tar:
            members = [(m, tar.extractfile(m).read() if m.isfile() else None) for m in tar.getmembers()]
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
            for m, data in members:
                tar.addfile(m, io.BytesIO(data) if data is not None else None)
            extra = tarfile.TarInfo('files/lab-live/unlisted.json')
            extra.size = 2
            tar.addfile(extra, io.BytesIO(b'{}'))
        self.key.write_bytes(buf.getvalue())
        with self.assertRaises(backup.BackupError):
            backup.restore(self.to, tgt=self.target)
        self.assertFalse((self.to / 'lab-live' / 'unlisted.json').exists())
        self.assertFalse(self.to.exists())  # refused before the target is even created

    # Re-check of the D1/D2 fix (7de6f8a): the manifest LISTS the unsafe path with its correct sha256, so only the
    # path checks, never the unlisted-member rule, can refuse it.

    def listed(self, members: dict, **restore_kw):
        archive(self.key, {f'files/{p}': b for p, b in members.items()},
                [{'path': p, 'kind': 'file', 'bytes': len(b), 'sha256': hashlib.sha256(b).hexdigest()} for p, b in members.items()])
        return backup.restore(self.to, tgt=self.target, **restore_kw)

    def test_a_listed_dotdot_inside_a_path_is_refused(self):
        rel = os.path.relpath(self.outside, self.to)  # restored/a/../../outside/evil.txt
        for path in (f'a/../{rel}', 'a/./b.json', f'a//{rel}'):
            with self.subTest(path), self.assertRaises(backup.BackupError):
                self.listed({path: b'x'})
            self.assertFalse(self.outside.exists())

    def test_a_listed_absolute_path_after_the_prefix_is_refused(self):
        with self.assertRaises(backup.BackupError):
            self.listed({str(self.outside).lstrip('/'): b'ok', '/' + str(self.outside).lstrip('/'): b'x'})
        self.assertFalse(self.outside.exists())

    def test_windows_style_paths_are_refused(self):
        for path in ('..\\..\\outside\\evil.txt', 'lab-live\\state.json'):
            with self.subTest(path), self.assertRaises(backup.BackupError):
                self.listed({path: b'x'})
        self.assertFalse(self.to.exists())

    def test_a_file_listed_under_another_listed_file_is_refused_before_the_target_is_created(self):
        # No volume holds both ``venues`` (a file) and ``venues/v.json``; unpacking such an archive would write the first
        # and then fail at the second, so verify refuses it before restore writes anything.
        with self.assertRaisesRegex(backup.BackupError, r'venues/v\.json: listed under a file the manifest also lists'):
            self.listed({'venues': b'a file', 'venues/v.json': b'V'})
        self.assertFalse(self.to.exists())

    def test_a_file_listed_under_a_listed_file_further_up_is_refused_too(self):
        # verify checks every ancestor, not only the parent or the top level: ``x`` (a file) with ``x/y/z.json``, and
        # ``x/y`` (a file) with ``x/y/z/w.json``, are refused before restore writes anything.
        for files, under in (({'x': b'X', 'x/y/z.json': b'Z'}, r'x/y/z\.json'),
                             ({'x/y': b'Y', 'x/y/z/w.json': b'W'}, r'x/y/z/w\.json')):
            with self.subTest(sorted(files)), \
                    self.assertRaisesRegex(backup.BackupError, under + ': listed under a file the manifest also lists'):
                self.listed(files)
            self.assertFalse(self.to.exists())

    def test_a_symlinked_directory_already_in_the_target_is_not_followed(self):
        self.outside.parent.mkdir(parents=True)
        self.to.mkdir()
        (self.to / 'lab-live').symlink_to(self.outside.parent, target_is_directory=True)
        with self.assertRaisesRegex(backup.BackupError, 'outside'):
            self.listed({'lab-live/evil.txt': b'x'}, force=True)
        self.assertFalse(self.outside.exists())

    def test_a_symlinked_file_already_in_the_target_is_not_written_through(self):
        self.outside.parent.mkdir(parents=True)
        self.outside.write_bytes(b'original')
        (self.to / 'lab-live').mkdir(parents=True)
        (self.to / 'lab-live' / 'state.json').symlink_to(self.outside)
        with self.assertRaisesRegex(backup.BackupError, 'outside'):
            self.listed({'lab-live/state.json': b'x'}, force=True)
        self.assertEqual(self.outside.read_bytes(), b'original')


class RestoreNeverFollowsItsTemporaryFile(_Vol):
    """Issue #131: restore writes each file to ``<file>.restore-part`` and renames it over ``<file>``. Whatever already
    sits at that name must never be opened: a symlink (dangling or not, pointing outside ``to`` or inside it), a
    directory or any other non-regular entry is refused and left in place, and a regular file (the leftover of an
    interrupted restore) is unlinked, never written through, so a hard link elsewhere keeps its bytes."""

    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name)
        self.key = self.bucket / 'volume' / '2026-09-27.tar.gz'
        self.to = base / 'restored'
        self.outside = base / 'outside' / 'evil.txt'
        self.part = self.to / 'lab-live' / 'state.json.restore-part'
        self.part.parent.mkdir(parents=True)
        self.outside.parent.mkdir(parents=True)

    listed = RestoreRefusesUnsafeArchives.listed

    def leftovers(self):
        return sorted(p.relative_to(self.to).as_posix() for p in self.to.rglob('*.restore-part'))

    def test_a_planted_symlink_at_the_temporary_name_is_refused_and_nothing_is_written_through_it(self):
        inside = self.to / 'keep.txt'
        inside.write_bytes(b'keep')
        dangling = self.outside.parent / 'never-created.txt'
        for label, link_to, before in (('outside', self.outside, b'original'), ('dangling', dangling, None),
                                       ('inside', inside, b'keep')):
            with self.subTest(label):
                if label == 'outside':
                    self.outside.write_bytes(b'original')
                self.part.unlink(missing_ok=True)
                self.part.symlink_to(link_to)
                with self.assertRaisesRegex(backup.BackupError, r'state\.json\.restore-part exists and is not a regular file'):
                    self.listed({'lab-live/state.json': b'restored'}, force=True)
                self.assertEqual(link_to.read_bytes() if link_to.exists() else None, before)
                self.assertTrue(self.part.is_symlink(), 'the planted link is left in place for inspection')
                self.assertEqual(os.readlink(self.part), str(link_to))
                self.assertFalse((self.to / 'lab-live' / 'state.json').exists(), 'nothing is renamed over the file')
        self.assertFalse(dangling.exists())

    def test_a_planted_directory_at_the_temporary_name_is_refused(self):
        (self.part / 'sub').mkdir(parents=True)
        with self.assertRaisesRegex(backup.BackupError, 'not a regular file'):
            self.listed({'lab-live/state.json': b'restored'}, force=True)
        self.assertTrue((self.part / 'sub').is_dir())
        self.assertFalse((self.to / 'lab-live' / 'state.json').exists())

    def test_a_hard_linked_leftover_is_replaced_not_written_through(self):
        self.outside.write_bytes(b'original')
        os.link(self.outside, self.part)
        self.listed({'lab-live/state.json': b'restored'}, force=True)
        self.assertEqual(self.outside.read_bytes(), b'original')
        dst = self.to / 'lab-live' / 'state.json'
        self.assertEqual(dst.read_bytes(), b'restored')
        self.assertEqual(dst.stat().st_nlink, 1)
        self.assertNotEqual(dst.stat().st_ino, self.outside.stat().st_ino)
        self.assertEqual(self.leftovers(), [])

    def test_a_stale_leftover_of_an_interrupted_restore_does_not_block_a_force_restore(self):
        self.part.write_bytes(b'half a file from a killed restore')
        out = self.listed({'lab-live/state.json': b'restored', 'venues/v.json': b'{}'}, force=True)
        self.assertEqual(out['files'], 2)
        self.assertEqual((self.to / 'lab-live' / 'state.json').read_bytes(), b'restored')
        self.assertEqual(self.leftovers(), [])

    def test_the_cli_reports_a_planted_link_and_exits_1(self):
        self.outside.write_bytes(b'original')
        backup.run(self.target, self.root, NOW)
        self.part.symlink_to(self.outside)
        spec = f'dir:{self.bucket}'
        with patch('sys.stderr', new_callable=io.StringIO) as err, patch('sys.stdout', new_callable=io.StringIO):
            rc = backup.main(['--target', spec, 'restore', '--to', str(self.to), '--force'])
        self.assertEqual(rc, 1)
        self.assertIn('state.json.restore-part exists and is not a regular file', err.getvalue())
        self.assertEqual(self.outside.read_bytes(), b'original')

    def test_a_normal_force_restore_over_a_restored_volume_still_works(self):
        backup.run(self.target, self.root, NOW)
        spec = f'dir:{self.bucket}'
        with patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(backup.main(['--target', spec, 'restore', '--to', str(self.to), '--force']), 0)
            (self.to / 'lab-live' / 'state.json').write_text('{"runs": ["changed since"]}')
            self.assertEqual(backup.main(['--target', spec, 'restore', '--to', str(self.to), '--force']), 0)
        for rel in ('lab-live/state.json', 'lab-live/activity.jsonl', 'venues/binance-testnet-baseline.json'):
            self.assertEqual((self.to / rel).read_bytes(), (self.root / rel).read_bytes(), rel)
        con = sqlite3.connect(self.to / 'lab-live' / 'scanners.sqlite')  # a backup-API copy: same rows, not same bytes
        try:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM signals').fetchone()[0], 500)
        finally:
            con.close()
        self.assertEqual(self.leftovers(), [])

    def test_a_failed_write_or_rename_leaves_no_temporary_file(self):
        with self.assertRaisesRegex(backup.BackupError, 'sha256 differs while unpacking'):
            backup._write_part(self.part, io.BytesIO(b'abc'), hashlib.sha256(b'abd').hexdigest(), 'lab-live/state.json')
        self.assertFalse(self.part.exists())
        (self.to / 'lab-live' / 'state.json' / 'a-directory').mkdir(parents=True)  # the file's name is a directory
        with self.assertRaises(OSError):
            self.listed({'lab-live/state.json': b'restored'}, force=True)
        self.assertEqual(self.leftovers(), [])

    def write_with_a_plant_after_the_check(self, plant):
        """``_write_part`` with ``plant()`` done once, right after its last check of ``self.part`` (``_leftover_part``,
        which really finds nothing there) and before the create. The check is wrapped, not ``os.lstat`` patched:
        ``os.lstat`` is process-wide, and inside ``os.symlink``/``os.link`` the audit hook of tests/fsguard.py resolves
        the new name with ``os.path.realpath``, which lstats every component. A plant made from a patched lstat therefore
        re-entered itself and failed with EEXIST wherever the temp path has no symlink in it (Linux ``/tmp``; macOS
        ``/var`` hid it by resolving to ``/private/var``)."""
        check, seen = backup._leftover_part, []

        def check_then_plant(part, rel, **kw):
            found = check(part, rel, **kw)
            seen.append((part, found))
            if len(seen) == 1:
                plant()
            return found

        with patch.object(backup, '_leftover_part', check_then_plant), \
                self.assertRaisesRegex(backup.BackupError, r'state\.json\.restore-part appeared while restoring'):
            backup._write_part(self.part, io.BytesIO(b'restored'), hashlib.sha256(b'restored').hexdigest(),
                               'lab-live/state.json')
        self.assertEqual(seen, [(self.part, False)], 'one check, which found nothing; the entry appeared after it')

    def test_a_link_that_appears_between_the_check_and_the_create_is_refused_not_followed(self):
        # Every static plant is caught by the lstat check alone; what closes the gap after it is creating the file with
        # O_CREAT|O_EXCL|O_NOFOLLOW (_PART_FLAGS). Here the check sees nothing and the link appears right after it.
        self.outside.write_bytes(b'original')
        self.write_with_a_plant_after_the_check(lambda: self.part.symlink_to(self.outside))
        self.assertEqual(self.outside.read_bytes(), b'original')
        self.assertTrue(self.part.is_symlink(), 'the link that appeared is left in place for inspection')
        self.assertEqual(os.readlink(self.part), str(self.outside))

    def test_a_hard_link_that_appears_between_the_check_and_the_create_is_refused_not_written_through(self):
        # O_NOFOLLOW alone stops a symlink; only O_EXCL stops a regular file (here a hard link of a file outside ``to``)
        # that appears after the check from being opened and written through.
        self.outside.write_bytes(b'original')
        self.write_with_a_plant_after_the_check(lambda: os.link(self.outside, self.part))
        self.assertEqual(self.outside.read_bytes(), b'original')
        self.assertEqual(self.part.stat().st_ino, self.outside.stat().st_ino, 'the entry that appeared is left in place')

    def test_a_directory_linked_out_after_the_up_front_check_is_still_refused_when_its_file_is_written(self):
        # The place check also runs again per file: a directory that becomes a link out of ``to`` while an earlier file
        # is written is refused at its own file, and nothing lands outside.
        self.outside.write_bytes(b'original')
        write_part = backup._write_part

        def link_out_while_writing_the_first(part, src, sha256, rel, **kw):
            if rel == 'a.json':
                (self.to / 'venues').symlink_to(self.outside.parent, target_is_directory=True)
            return write_part(part, src, sha256, rel, **kw)

        with patch.object(backup, '_write_part', link_out_while_writing_the_first), \
                self.assertRaisesRegex(backup.BackupError, r"refusing to write 'venues/v\.json' outside"):
            self.listed({'a.json': b'A', 'venues/v.json': b'V'}, force=True)
        self.assertEqual(sorted(p.name for p in self.outside.parent.iterdir()), ['evil.txt'])
        self.assertEqual(self.outside.read_bytes(), b'original')

    def tree(self):
        """Every entry under ``to``, links not followed: a file's bytes and inode, a link's target, or a directory."""
        return {p.relative_to(self.to).as_posix(): ('link', os.readlink(p)) if p.is_symlink() else ('dir',) if p.is_dir()
                else ('file', p.read_bytes(), p.stat().st_ino) for p in self.to.rglob('*')}

    def test_a_refusal_at_a_later_file_leaves_the_whole_target_unchanged(self):
        # All or nothing: every file's place inside ``to`` and its .restore-part name are checked before the first file
        # is written, so a plant at the second of two files refuses before the first one is renamed into the target.
        self.outside.write_bytes(b'original')
        (self.to / 'a.json').write_bytes(b'old a')
        (self.to / 'lab-live' / 'state.json').write_bytes(b'old state')
        cases = (('a planted link at its .restore-part', 'lab-live/state.json',
                  lambda: self.part.symlink_to(self.outside), r'state\.json\.restore-part exists and is not a regular file'),
                 ('its directory a link out of the target', 'venues/v.json',
                  lambda: (self.to / 'venues').symlink_to(self.outside.parent, target_is_directory=True), 'outside'))
        for label, second, plant, error in cases:
            with self.subTest(label):
                plant()
                before = self.tree()
                with self.assertRaisesRegex(backup.BackupError, error):
                    self.listed({'a.json': b'new a', second: b'new'}, force=True)
                self.assertEqual(self.tree(), before, 'nothing in the target changed, the first file included')
                self.assertEqual(self.outside.read_bytes(), b'original')
                self.assertEqual(sorted(p.name for p in self.outside.parent.iterdir()), ['evil.txt'])

    def test_a_file_where_a_directory_belongs_is_refused_before_anything_is_written(self):
        # ``to/venues`` is not a directory but the manifest needs ``venues/v.json``. This used to replace a.json and then
        # fail at mkdir (a partial restore); every existing parent component is now checked before the first write.
        (self.to / 'elsewhere.txt').write_bytes(b'a file inside the target')
        (self.to / 'lab-live' / 'sub').write_bytes(b'a file one level down')
        cases = (('a regular file', 'venues/v.json', 'venues', lambda p: p.write_bytes(b'not a directory')),
                 ('a link to a file inside the target', 'venues/v.json', 'venues',
                  lambda p: p.symlink_to(self.to / 'elsewhere.txt')),
                 ('a dangling link', 'venues/v.json', 'venues',
                  lambda p: p.symlink_to(self.to / 'nowhere', target_is_directory=True)),
                 ('a regular file deeper down', 'lab-live/sub/deeper/x.json', 'lab-live/sub', lambda p: None))
        for label, second, where, plant in cases:
            with self.subTest(label):
                (self.to / 'venues').unlink(missing_ok=True)  # the previous case's plant
                (self.to / 'a.json').write_bytes(b'old a')
                plant(self.to / where)
                before = self.tree()
                with self.assertRaisesRegex(backup.BackupError,
                                            rf"refusing to restore '{second}': \S*{where} exists and is not a directory"):
                    self.listed({'a.json': b'new a', second: b'new'}, force=True)
                self.assertEqual(self.tree(), before, 'nothing in the target changed, the first file included')
                self.assertEqual(self.leftovers(), [])
        self.assertFalse((self.to / 'nowhere').exists(), 'the dangling link was not followed to create its target')

    def test_a_file_that_appears_where_a_directory_belongs_after_the_up_front_check_is_refused_at_its_own_file(self):
        # The parent check also runs again per file: a regular file that appears at ``venues`` while an earlier file is
        # written is refused with restore's own error (not a bare FileExistsError from mkdir) and left in place.
        write_part = backup._write_part

        def plant_while_writing_the_first(part, src, sha256, rel, **kw):
            if rel == 'a.json':
                (self.to / 'venues').write_bytes(b'not a directory')
            return write_part(part, src, sha256, rel, **kw)

        with patch.object(backup, '_write_part', plant_while_writing_the_first), \
                self.assertRaisesRegex(backup.BackupError,
                                       r"refusing to restore 'venues/v\.json': \S*venues exists and is not a directory"):
            self.listed({'a.json': b'A', 'venues/v.json': b'V'}, force=True)
        self.assertEqual((self.to / 'venues').read_bytes(), b'not a directory')
        self.assertEqual(self.leftovers(), [])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'needs os.mkfifo')
    def test_a_fifo_where_a_directory_belongs_is_refused_before_anything_is_written(self):
        # Only a directory (or a link to one inside ``to``) may stand where a directory belongs, not merely a non-file.
        (self.to / 'a.json').write_bytes(b'old a')
        os.mkfifo(self.to / 'venues')
        with self.assertRaisesRegex(backup.BackupError, r"refusing to restore 'venues/v\.json': \S*venues exists and is not a directory"):
            self.listed({'a.json': b'new a', 'venues/v.json': b'V'}, force=True)
        self.assertEqual((self.to / 'a.json').read_bytes(), b'old a')
        self.assertTrue((self.to / 'venues').is_fifo(), 'the fifo is left in place')

    def test_a_link_to_a_directory_inside_the_target_is_still_restored_through(self):
        # The parent check follows links, as ``resolve`` does: a directory link that stays inside ``to`` was restored
        # through before #131 and still is (a link out of ``to`` is refused as outside).
        (self.to / 'real-venues').mkdir()
        (self.to / 'venues').symlink_to(self.to / 'real-venues', target_is_directory=True)
        self.assertEqual(self.listed({'venues/v.json': b'V'}, force=True)['files'], 1)
        self.assertTrue((self.to / 'venues').is_symlink())
        self.assertEqual((self.to / 'real-venues' / 'v.json').read_bytes(), b'V')

    def test_a_link_planted_after_the_up_front_check_is_still_refused_when_its_file_is_written(self):
        # The check before writing does not replace the one at write time: a link that appears after it (here, while
        # the first file is written) is refused when its own file is written, and never followed. Such a race is not
        # all or nothing: the first file is already restored (docs/operations/backup-restore.md).
        self.outside.write_bytes(b'original')
        write_part = backup._write_part

        def plant_while_writing_the_first(part, src, sha256, rel, **kw):
            if rel == 'a.json':
                self.part.symlink_to(self.outside)
            return write_part(part, src, sha256, rel, **kw)

        with patch.object(backup, '_write_part', plant_while_writing_the_first), \
                self.assertRaisesRegex(backup.BackupError, r'state\.json\.restore-part exists and is not a regular file'):
            self.listed({'a.json': b'A', 'lab-live/state.json': b'restored'}, force=True)
        self.assertEqual(self.outside.read_bytes(), b'original')
        self.assertTrue(self.part.is_symlink())
        self.assertFalse((self.to / 'lab-live' / 'state.json').exists())
        self.assertEqual((self.to / 'a.json').read_bytes(), b'A')


class RestoreWhileTheTargetChanges(_Vol):
    """Issue #406: another process changes the target while restore runs. Restore opens ``to`` once. It reaches each
    file's directory from there one name at a time, never through a link, and does every later step inside that open
    directory. It renames a temporary file into place only while the name still holds the file whose sha256 it checked.
    Each change is injected at its exact point by wrapping restore's own step, as
    ``RestoreNeverFollowsItsTemporaryFile.write_with_a_plant_after_the_check`` does (never by patching ``os.lstat``)."""

    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name)
        self.key = self.bucket / 'volume' / '2026-09-27.tar.gz'
        self.to = base / 'restored'
        self.outside = base / 'outside'
        (self.to / 'lab-live').mkdir(parents=True)
        self.outside.mkdir()
        self.dst = self.to / 'lab-live' / 'state.json'
        self.part = self.to / 'lab-live' / 'state.json.restore-part'

    listed = RestoreRefusesUnsafeArchives.listed

    def outside_names(self):
        return sorted(p.relative_to(self.outside).as_posix() for p in self.outside.rglob('*'))

    def restore_with_a_plant_after_the_place_check(self, plant, error):
        """Restore ``venues/v.json`` with ``plant()`` done right after the check of its place that writes it (the second
        check: restore first checks every file before it writes any), before its directory is opened."""
        check, seen = backup._restore_dst, []

        def check_then_plant(root, rel, to):
            out = check(root, rel, to)
            if rel == 'venues/v.json':
                seen.append(rel)
                if len(seen) == 2:
                    plant()
            return out

        with patch.object(backup, '_restore_dst', check_then_plant), self.assertRaisesRegex(backup.BackupError, error):
            self.listed({'venues/v.json': b'V'}, force=True)
        self.assertEqual(len(seen), 2, 'checked up front, then again when written; the change came after both')

    def test_a_directory_swapped_for_a_link_out_after_its_place_check_never_receives_the_file(self):
        # The file used to be created by path: a directory swapped for a link out of ``to`` between the check and the
        # create was followed, the file landed outside, and restore reported success.
        aside = self.to / 'venues-aside'
        link_out = lambda: (self.to / 'venues').symlink_to(self.outside, target_is_directory=True)
        cases = (('an existing directory moved aside for a link out', True,
                  lambda: (os.rename(self.to / 'venues', aside), link_out())),
                 ('a missing directory that appears as a link out', False, link_out),
                 ('an existing directory moved aside for a regular file', True,
                  lambda: (os.rename(self.to / 'venues', aside), (self.to / 'venues').write_bytes(b'not a directory'))))
        for label, exists, plant in cases:
            with self.subTest(label):
                for p in (self.to / 'venues', aside):
                    if p.is_symlink() or p.is_file():
                        p.unlink()
                    elif p.is_dir():
                        shutil.rmtree(p)
                if exists:
                    (self.to / 'venues').mkdir()
                self.restore_with_a_plant_after_the_place_check(
                    plant, r"refusing to restore 'venues/v\.json': \S*venues changed while restoring")
                self.assertEqual(self.outside_names(), [], 'nothing was created outside the target')
                self.assertFalse(aside.exists() and any(aside.iterdir()), 'nor in the directory moved aside')

    def test_a_directory_moved_after_restore_opened_it_fails_the_restore_and_a_link_there_never_receives_the_file(self):
        # Restore writes into the directory it opened. If another process moves that directory while the file is
        # written, the file goes with it; restore then finds a different directory, or none, at the place and fails
        # rather than report the file restored. A link put in its place is never written through.
        elsewhere, write_part = self.outside / 'elsewhere', backup._write_part
        cases = (('moved out of the target, a link out in its place', self.outside / 'moved',
                  lambda: (self.to / 'venues').symlink_to(elsewhere, target_is_directory=True)),
                 ('moved aside inside the target, a new directory in its place', self.to / 'venues-aside',
                  lambda: (self.to / 'venues').mkdir()))
        for label, moved, replace in cases:
            with self.subTest(label):
                for p in (self.to / 'venues', self.outside / 'moved', self.to / 'venues-aside', elsewhere):
                    if p.is_symlink():
                        p.unlink()
                    elif p.is_dir():
                        shutil.rmtree(p)
                (self.to / 'venues').mkdir()
                elsewhere.mkdir()
                bait = elsewhere / 'v.json.restore-part'  # a step done by path, through the link, would unlink it
                bait.write_bytes(b'not restore\'s')

                def move_then_write(part, src, sha256, rel, **kw):
                    if rel == 'venues/v.json':
                        os.rename(self.to / 'venues', moved)
                        replace()
                    return write_part(part, src, sha256, rel, **kw)

                with patch.object(backup, '_write_part', move_then_write), \
                        self.assertRaisesRegex(backup.BackupError, r"venues/v\.json: \S*venues moved while restoring"):
                    self.listed({'venues/v.json': b'V'}, force=True)
                self.assertEqual(sorted(elsewhere.iterdir()), [bait], 'the link in its place never receives the file')
                self.assertEqual(bait.read_bytes(), b'not restore\'s')
                self.assertFalse(os.path.lexists(self.to / 'venues' / 'v.json'))
                self.assertEqual((moved / 'v.json').read_bytes(), b'V', 'it went with the directory restore opened')

    def reset_target(self, moved):
        """``to`` back as a directory holding only ``lab-live``, with nothing at ``moved``."""
        for p in (self.to, moved):
            if p.is_symlink():
                p.unlink()
            elif p.is_dir():
                shutil.rmtree(p)
        (self.to / 'lab-live').mkdir(parents=True)

    def fence_status(self, base):
        return json.loads((base / backup.FENCE).read_text())['status']

    def test_a_target_moved_after_the_first_fence_fails_the_restore_and_receives_nothing_more(self):
        # #492: restore writes every file from the target it opened once. A target renamed after the first fence took
        # every later file with it, and restore reported success for a place that held none of them.
        moved, write_fence = self.outside / 'moved', backup._write_fence
        cases = (('nothing in its place', lambda: None), ('a new directory in its place', lambda: self.to.mkdir()))
        for label, replace in cases:
            with self.subTest(label):
                self.reset_target(moved)
                fences = []

                def fence_then_move(root, to, fence, root_fd):
                    out = write_fence(root, to, fence, root_fd)
                    fences.append(fence['status'])
                    if len(fences) == 1:
                        os.rename(self.to, moved)
                        replace()
                    return out

                with patch.object(backup, '_write_fence', fence_then_move), \
                        self.assertRaisesRegex(backup.BackupError,
                                               r"lab-live/state\.json: \S*restored moved while restoring"):
                    self.listed({'lab-live/state.json': b'S', 'venues/v.json': b'V'}, force=True)
                self.assertEqual(fences, ['restoring'], 'the restore stopped before its last fence')
                self.assertEqual(self.fence_status(moved), 'restoring', 'the moved target stays fenced')
                self.assertEqual(sorted(p.relative_to(moved).as_posix() for p in moved.rglob('*')),
                                 ['lab-live', 'lab-live/restore-fence.json'], 'no file was written after the move')
                self.assertFalse(self.to.exists() and any(self.to.iterdir()), 'nor into what stands at to now')

    def test_a_target_moved_while_a_file_is_written_fails_that_file_even_the_last_fence(self):
        # The second check runs after the rename: a move while a file is written fails that file's restore. For the
        # last fence nothing later would notice, and restore reported success for a target that had moved away. A link
        # put in its place is not the directory restore opened, even though it leads there.
        moved, write_part = self.outside / 'moved', backup._write_part
        names = ['lab-live', 'lab-live/restore-fence.json', 'lab-live/state.json', 'venues', 'venues/v.json']
        new_dir = lambda: self.to.mkdir()
        link = lambda: self.to.symlink_to(moved, target_is_directory=True)
        cases = (('venues/v.json', 1, 'restoring', 'a new directory in its place', new_dir),
                 (backup.FENCE, 2, 'restored', 'a new directory in its place', new_dir),
                 (backup.FENCE, 2, 'restored', 'a link to it in its place', link))
        for rel, nth, status, label, replace in cases:
            with self.subTest(rel=rel, replaced_by=label):
                self.reset_target(moved)
                seen = []

                def write_then_move(part, src, sha256, rel_, **kw):
                    out = write_part(part, src, sha256, rel_, **kw)
                    if rel_ == rel:
                        seen.append(rel_)
                        if len(seen) == nth:
                            os.rename(self.to, moved)
                            replace()
                    return out

                with patch.object(backup, '_write_part', write_then_move), \
                        self.assertRaisesRegex(backup.BackupError,
                                               rf"{re.escape(rel)}: \S*restored moved while restoring"):
                    self.listed({'lab-live/state.json': b'S', 'venues/v.json': b'V'}, force=True)
                self.assertEqual(len(seen), nth)
                self.assertEqual(sorted(p.relative_to(moved).as_posix() for p in moved.rglob('*')), names,
                                 'the file went with the target restore opened')
                self.assertEqual(self.fence_status(moved), status)
                if not self.to.is_symlink():
                    self.assertEqual(list(self.to.iterdir()), [], 'nothing went into the new directory at to')

    def test_a_directory_linked_out_whose_entry_links_back_in_is_refused_before_anything_is_written(self):
        # Found with #406, without any race: ``venues`` links out of the target and ``outside/v.json`` links back into
        # it, so the file's own resolved path was inside ``to`` and passed the check, and restore wrote v.json outside.
        # The directory the file goes in must now resolve inside ``to`` too.
        (self.to / 'venues').symlink_to(self.outside, target_is_directory=True)
        (self.outside / 'v.json').symlink_to(self.to / 'x.json')
        with self.assertRaisesRegex(backup.BackupError, r"refusing to write 'venues/v\.json' outside"):
            self.listed({'venues/v.json': b'V'}, force=True)
        self.assertEqual(self.outside_names(), ['v.json'])
        self.assertTrue((self.outside / 'v.json').is_symlink(), 'the link outside is left as it was')
        self.assertFalse((self.to / 'x.json').exists())

    def test_a_temporary_file_replaced_after_its_hash_check_is_never_renamed_into_place(self):
        # The rename went by name after the hash check. A second restore into the same directory removes the first
        # one's .restore-part as a leftover and writes its own; the first then renamed bytes it never verified over
        # the file and reported success. The name must still hold the file whose sha256 was checked.
        self.dst.write_bytes(b'old state')
        write_part = backup._write_part

        def replace_after_the_hash_check(part, src, sha256, rel, **kw):
            out = write_part(part, src, sha256, rel, **kw)  # written, and its sha256 checked
            if rel == 'lab-live/state.json':
                self.part.unlink()
                self.part.write_bytes(b'never verified')
            return out

        with patch.object(backup, '_write_part', replace_after_the_hash_check), \
                self.assertRaisesRegex(backup.BackupError,
                                       r"state\.json\.restore-part was replaced after its sha256 was checked"):
            self.listed({'lab-live/state.json': b'restored'}, force=True)
        self.assertEqual(self.dst.read_bytes(), b'old state', 'nothing was renamed over the file')
        self.assertEqual(self.part.read_bytes(), b'never verified', 'the replacement is left for inspection')

    def test_a_temporary_file_replaced_between_its_last_check_and_the_rename_fails_the_restore(self):
        # The check just before the rename leaves a gap up to the rename itself. The file's name is checked again
        # after the rename, so a replacement renamed in through that gap fails the restore instead of passing as
        # restored. It is left at the file's name for inspection, and the error says so.
        self.dst.write_bytes(b'old state')
        check, seen = backup._same_file, []

        def check_then_replace(fd, path, dir_fd):
            same = check(fd, path, dir_fd)
            if path.name == self.part.name:
                seen.append(same)
                self.part.unlink()
                self.part.write_bytes(b'never verified')
            return same

        with patch.object(backup, '_same_file', check_then_replace), \
                self.assertRaisesRegex(backup.BackupError, r"lab-live/state\.json: \S*state\.json was replaced while "
                                                           r"restoring; it does not hold the file whose sha256 was checked"):
            self.listed({'lab-live/state.json': b'restored'}, force=True)
        self.assertEqual(seen, [True], 'the check before the rename passed; the replacement came after it')
        self.assertEqual(self.dst.read_bytes(), b'never verified')
        self.assertFalse(self.part.exists())


class DirTargetNeverFollowsItsPartFile(_Vol):
    """Issue #393: ``DirTarget.put`` (the ``dir:`` target) copies the archive to ``<key>.part`` and renames it over
    ``<key>``. It used to open that name with ``shutil.copyfile``, which follows whatever is there. Now anything
    other than a regular file there (a symlink, dangling or not, or a directory) is refused and left in place. A
    regular file, the leftover of an interrupted put, is unlinked and never written through. Something that appears
    after that check makes the create fail (``O_EXCL``/``O_NOFOLLOW``)."""

    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name)
        self.key = 'volume/2026-09-27.tar.gz'
        self.dst = self.bucket / 'volume' / '2026-09-27.tar.gz'
        self.part = self.dst.with_name('2026-09-27.tar.gz.part')
        self.part.parent.mkdir(parents=True)
        self.outside = base / 'outside' / 'victim.txt'
        self.outside.parent.mkdir()
        self.archive = base / 'archive.tar.gz'
        self.archive.write_bytes(b'ARCHIVE')

    def parts(self):
        return sorted(p.name for p in self.bucket.rglob('*') if p.name.endswith('.part'))

    def test_a_planted_symlink_at_the_part_name_is_refused_and_nothing_is_written_through_it(self):
        self.dst.write_bytes(b'previous')
        dangling = self.outside.parent / 'never-created.txt'
        for label, link_to, before in (('outside', self.outside, b'original'), ('dangling', dangling, None)):
            with self.subTest(label):
                if label == 'outside':
                    self.outside.write_bytes(b'original')
                self.part.unlink(missing_ok=True)
                self.part.symlink_to(link_to)
                with self.assertRaisesRegex(backup.BackupError, r'2026-09-27\.tar\.gz\.part exists and is not a regular file'):
                    self.target.put(self.key, self.archive)
                self.assertEqual(link_to.read_bytes() if link_to.exists() else None, before)
                self.assertTrue(self.part.is_symlink(), 'the planted link is left in place for inspection')
                self.assertEqual(os.readlink(self.part), str(link_to))
                self.assertFalse(self.dst.is_symlink(), 'the link is not renamed over the key')
                self.assertEqual(self.dst.read_bytes(), b'previous')
        self.assertFalse(dangling.exists(), 'the dangling link was not followed to create its target')

    def test_a_planted_directory_at_the_part_name_is_refused_and_left_in_place(self):
        (self.part / 'sub').mkdir(parents=True)
        with self.assertRaisesRegex(backup.BackupError, 'not a regular file'):
            self.target.put(self.key, self.archive)
        self.assertTrue((self.part / 'sub').is_dir())
        self.assertFalse(self.dst.exists())

    def test_a_hard_linked_leftover_is_replaced_not_written_through(self):
        self.outside.write_bytes(b'original')
        os.link(self.outside, self.part)
        self.target.put(self.key, self.archive)
        self.assertEqual(self.outside.read_bytes(), b'original')
        self.assertEqual(self.dst.read_bytes(), b'ARCHIVE')
        self.assertEqual(self.dst.stat().st_nlink, 1)
        self.assertNotEqual(self.dst.stat().st_ino, self.outside.stat().st_ino)
        self.assertEqual(self.parts(), [])

    def test_a_stale_leftover_does_not_block_a_run_into_a_dir_target(self):
        self.part.write_bytes(b'half an archive from a killed run')
        out = backup.run(self.target, self.root, NOW)
        self.assertEqual(out['key'], self.key)
        self.assertEqual(backup.verify(self.dst)['files'][0]['path'], 'lab-live/analyst/brief.json')
        self.assertEqual(self.parts(), [])

    def put_with_a_plant_after_the_check(self, plant):
        """``put`` with ``plant()`` done once, right after its check of ``<key>.part`` (``_leftover_part``, which really
        finds nothing there) and before the create; the check is wrapped, not ``os.lstat`` patched (see
        ``RestoreNeverFollowsItsTemporaryFile.write_with_a_plant_after_the_check``)."""
        check, seen = backup._leftover_part, []

        def check_then_plant(part, rel, **kw):
            found = check(part, rel, **kw)
            seen.append((part.name, found))
            if len(seen) == 1:
                plant()
            return found

        with patch.object(backup, '_leftover_part', check_then_plant), \
                self.assertRaisesRegex(backup.BackupError, r'2026-09-27\.tar\.gz\.part appeared while uploading'):
            self.target.put(self.key, self.archive)
        self.assertEqual(seen, [(self.part.name, False)], 'one check, which found nothing; the entry appeared after it')
        self.assertFalse(self.dst.exists(), 'nothing is renamed over the key')

    def test_a_link_that_appears_between_the_check_and_the_create_is_refused_not_followed(self):
        self.outside.write_bytes(b'original')
        self.put_with_a_plant_after_the_check(lambda: self.part.symlink_to(self.outside))
        self.assertEqual(self.outside.read_bytes(), b'original')
        self.assertTrue(self.part.is_symlink(), 'the link that appeared is left in place for inspection')

    def test_a_hard_link_that_appears_between_the_check_and_the_create_is_refused_not_written_through(self):
        self.outside.write_bytes(b'original')
        self.put_with_a_plant_after_the_check(lambda: os.link(self.outside, self.part))
        self.assertEqual(self.outside.read_bytes(), b'original')
        self.assertEqual(self.part.stat().st_ino, self.outside.stat().st_ino, 'the entry that appeared is left in place')

    def test_a_failed_copy_or_rename_leaves_no_part_file(self):
        def disk_full(src, dst, *args):
            dst.write(b'ARCH')
            raise OSError(errno.ENOSPC, 'No space left on device')

        with patch.object(backup.shutil, 'copyfileobj', disk_full), self.assertRaises(OSError):
            self.target.put(self.key, self.archive)
        self.assertEqual(self.parts(), [])
        self.assertFalse(self.dst.exists())
        (self.dst / 'a-directory').mkdir(parents=True)  # the key's own name is a directory: the rename fails
        with self.assertRaises(OSError):
            self.target.put(self.key, self.archive)
        self.assertEqual(self.parts(), [])


class ScheduleAvoidsTradingWindows(unittest.TestCase):
    def test_no_minute_of_a_week_is_due_inside_a_trading_window(self):
        start = dt.datetime(2026, 9, 28, tzinfo=UTC)  # a Monday
        due = [start + dt.timedelta(minutes=i) for i in range(7 * 24 * 60)]
        due = [t for t in due if backup.due(t, {})]
        self.assertEqual(len(due), 7 * (6 * 60 + 30))  # 06:30-13:00 every day
        self.assertEqual([t for t in due if trading(t)], [])
        # the latest possible start leaves 40 minutes before the first US session
        self.assertLessEqual(max(t.time() for t in due), dt.time(12, 59))


class NightlyNeverBlocks(_Vol):
    def test_a_slow_upload_runs_on_its_own_thread_and_is_not_started_twice(self):
        class Slow(backup.DirTarget):
            def put(self, key, path, **kw):
                time.sleep(1.5)
                return super().put(key, path, **kw)
        tgt = Slow(self.bucket)
        t0 = time.monotonic()
        first = backup.nightly(NOW, None, tgt, self.root)
        self.assertLess(time.monotonic() - t0, 0.5)  # the scheduler's call returns while the upload runs
        self.assertEqual(first['status'], 'started')
        thread = backup._RUN['thread']
        self.assertEqual(backup.nightly(NOW + dt.timedelta(minutes=40), None, tgt, self.root)['status'], 'running')
        self.assertIs(backup._RUN['thread'], thread)
        thread.join(30)
        self.assertEqual(backup.nightly(NOW + dt.timedelta(minutes=45), None, tgt, self.root)['status'], 'idle')


class FailsSafeWithoutLeakingCredentials(_Vol):
    def test_a_bucket_without_an_endpoint_is_misconfigured_not_an_exception(self):
        env = {'BACKUP_BUCKET': 'desk-backups', 'BACKUP_ACCESS_KEY_ID': KEY_ID, 'BACKUP_SECRET_ACCESS_KEY': SECRET}
        with patch.dict(os.environ, env):
            os.environ.pop('BACKUP_ENDPOINT', None)
            status = backup.nightly(NOW)
        self.assertEqual(status['status'], 'misconfigured')
        self.assertIsNone(backup._RUN['thread'])
        self.assertNotIn(SECRET, json.dumps(status))
        self.assertNotIn(KEY_ID, json.dumps(status))

    def test_an_unreachable_bucket_is_logged_and_recorded_without_its_credentials(self):
        logged = []
        tgt = backup.S3Target('desk-backups', 'http://127.0.0.1:1', KEY_ID, SECRET, path_style=True)
        self.assertNotIn(SECRET, repr(tgt))
        with patch.object(backup, 'TIMEOUT', 2.0):
            backup.nightly(NOW, lambda kind, text, **kw: logged.append((kind, text)), tgt, self.root)
            backup._RUN['thread'].join(30)
        status = backup.nightly(NOW + dt.timedelta(minutes=5), None, tgt, self.root)
        self.assertEqual(status['last_error']['attempt'], 1)
        self.assertEqual([k for k, _ in logged], ['error'])
        text = json.dumps(status) + json.dumps(logged) + backup.state_path().read_text()
        for secret in (SECRET, KEY_ID, 'Signature='):
            self.assertNotIn(secret, text)
        self.assertEqual(backup.dailies(backup.DirTarget(self.bucket)), [])  # nothing half-written anywhere


if __name__ == '__main__':
    unittest.main()
