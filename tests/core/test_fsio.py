"""lab.core.fsio: the one atomic write (#2186)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.core import fsio
from lab.data import positioning


class WriteAtomicTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / 'sub' / 'state.json'

    def leftovers(self):
        return [p.name for p in self.path.parent.iterdir() if p.name.endswith(fsio.TMP_SUFFIX)]

    def test_text_and_bytes_land_whole_and_create_the_parent(self):
        fsio.write_atomic(self.path, 'héllo')
        self.assertEqual(self.path.read_bytes(), 'héllo'.encode())
        fsio.write_atomic(self.path, b'\x00\x01')
        self.assertEqual(self.path.read_bytes(), b'\x00\x01')
        self.assertEqual(self.leftovers(), [])

    def test_fsync_once_by_default_and_never_when_off(self):
        with patch.object(fsio.os, 'fsync', wraps=os.fsync) as sync:
            fsio.write_atomic(self.path, 'a')
        self.assertEqual(sync.call_count, 1)
        with patch.object(fsio.os, 'fsync') as sync:
            fsio.write_atomic(self.path, 'b', fsync=False)
        sync.assert_not_called()

    def test_a_failed_write_keeps_the_old_file_and_leaves_no_tmp(self):
        fsio.write_atomic(self.path, 'old')
        with patch.object(fsio.os, 'replace', side_effect=OSError('disk full')), self.assertRaises(OSError):
            fsio.write_atomic(self.path, 'new')
        self.assertEqual(self.path.read_text(), 'old')
        self.assertEqual(self.leftovers(), [])

    def test_atomic_path_streams_and_cleans_up_on_an_exception(self):
        with fsio.atomic_path(self.path, fsync=False) as tmp:
            tmp.write_bytes(b'streamed')
        self.assertEqual(self.path.read_bytes(), b'streamed')
        with self.assertRaises(RuntimeError), fsio.atomic_path(self.path, fsync=False) as tmp:
            tmp.write_bytes(b'half')
            raise RuntimeError('download cut')
        self.assertEqual(self.path.read_bytes(), b'streamed')
        self.assertEqual(self.leftovers(), [])

    def test_write_json_passes_the_dumps_options(self):
        fsio.write_json_atomic(self.path, {'b': 1, 'a': [1, 2]}, separators=(',', ':'), sort_keys=True)
        self.assertEqual(self.path.read_text(), '{"a":[1,2],"b":1}')
        self.assertEqual(json.loads(self.path.read_text()), {'a': [1, 2], 'b': 1})

    def test_tmp_names_are_unique_and_hidden(self):
        names = {fsio.tmp_path(self.path).name for _ in range(200)}
        self.assertEqual(len(names), 200)
        self.assertTrue(all(n.startswith('.state.json.') and n.endswith('.tmp') for n in names))

    def test_concurrent_writers_each_land_whole(self):
        bodies = [str(i) * 5000 for i in range(8)]
        threads = [threading.Thread(target=fsio.write_atomic, args=(self.path, b), kwargs={'fsync': False})
                   for b in bodies]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertIn(self.path.read_text(), bodies)
        self.assertEqual(self.leftovers(), [])


class CallersKeepTheirFsyncTest(unittest.TestCase):
    """The writers moved onto fsio keep what they did before: these never fsynced."""

    def test_positioning_does_not_fsync(self):
        with tempfile.TemporaryDirectory() as d, patch.object(fsio.os, 'fsync') as sync:
            positioning._write_atomic(Path(d) / 'p.json', b'{}')
            self.assertEqual((Path(d) / 'p.json').read_bytes(), b'{}')
        sync.assert_not_called()


if __name__ == '__main__':
    unittest.main()
