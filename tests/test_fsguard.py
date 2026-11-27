"""The live-journal guard (tests/fsguard.py, #55): no test writes under the repo's data/live, and the run's
LAB_LIVE_DIR is a temporary directory."""
import importlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

from tests import fsguard


class Refused(unittest.TestCase):
    def setUp(self):
        self.existed = fsguard.LIVE.exists()  # a developer checkout has a journal there; CI has none
        self.probe = fsguard.LIVE / f'.fsguard-probe-{uuid.uuid4().hex}'  # never an existing journal file
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def assertRefused(self, write):
        fsguard.reset()
        with self.assertRaises(PermissionError) as caught:  # not FileNotFoundError: refused before the disk is touched
            write()
        self.assertIn('tests.fsguard', str(caught.exception))
        seen = fsguard.attempts()
        self.assertTrue(seen)
        self.assertTrue(all(str(fsguard.LIVE) in a for a in seen), seen)

    def test_every_kind_of_write_under_data_live_is_refused_and_touches_nothing(self):
        src = self.tmp / 'moved.json'
        src.write_text('{}')
        for write in (lambda: open(self.probe, 'w'),
                      lambda: open(self.probe, 'a'),
                      lambda: open(self.probe, 'r+'),
                      lambda: self.probe.write_text('{}'),                      # live._save's state.json.tmp
                      lambda: os.open(self.probe, os.O_WRONLY | os.O_CREAT),
                      lambda: os.replace(src, self.probe),                      # live._save's tmp.replace(state.json)
                      lambda: os.rename(src, self.probe),
                      lambda: os.mkdir(self.probe),
                      lambda: self.probe.touch(),
                      lambda: os.remove(self.probe),
                      lambda: sqlite3.connect(self.probe),                      # ledger.sqlite, scanners.sqlite
                      lambda: sqlite3.connect(f'file:{self.probe}?mode=rwc', uri=True)):
            self.assertRefused(write)
        fsguard.reset()  # expected attempts: do not fail this test at cleanup
        self.assertFalse(self.probe.exists())
        self.assertEqual(fsguard.LIVE.exists(), self.existed)  # not even data/live was created
        self.assertEqual(src.read_text(), '{}')  # the source of the refused move stays where it was

    def test_reads_and_writes_elsewhere_are_allowed(self):
        with self.assertRaises(FileNotFoundError):  # a read goes through to the disk
            open(self.probe)
        with self.assertRaises(sqlite3.OperationalError):  # a read-only connection too (the file does not exist)
            sqlite3.connect(f'file:{self.probe}?mode=ro', uri=True)
        (self.tmp / 'state.json').write_text('{}')
        os.replace(self.tmp / 'state.json', self.tmp / 'kept.json')
        sqlite3.connect(self.tmp / 'ok.sqlite').close()
        self.assertEqual(fsguard.attempts(), [])

    def test_the_protected_path_is_data_live_and_what_resolves_into_it(self):
        repo = fsguard.REPO
        link = self.tmp / 'link'
        link.symlink_to(repo / 'data', target_is_directory=True)  # dangling is fine: realpath still follows it
        for path in (fsguard.LIVE, fsguard.LIVE / 'state.json', fsguard.LIVE / 'venues' / 'a.json', str(fsguard.LIVE / 'x'),
                     os.fsencode(fsguard.LIVE / 'x'), link / 'live' / 'state.json', repo / 'data' / 'x' / '..' / 'live' / 'y'):
            self.assertTrue(fsguard.protected(path), path)
        for path in (repo / 'data', repo / 'data' / 'live2' / 'x', repo / 'data' / 'lab-live' / 'state.json',
                     self.tmp / 'live' / 'state.json', 3, None, ':memory:', ''):
            self.assertFalse(fsguard.protected(path), path)


class FailsTheTest(unittest.TestCase):
    def test_a_write_swallowed_in_a_thread_still_fails_the_test_that_made_it(self):
        probe = fsguard.LIVE / f'.fsguard-probe-{uuid.uuid4().hex}'

        class Leaky(unittest.TestCase):
            def test_swallowed(self):
                def save():
                    try:  # production code that never lets a failed write stop it (live._save's flushes)
                        probe.write_text('{}')
                    except OSError:
                        pass
                t = threading.Thread(target=save)
                t.start(); t.join()

            def test_clean(self):
                pass
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(Leaky).run(result)
        self.assertEqual(result.testsRun, 2)
        self.assertEqual([t.id().rsplit('.', 1)[1] for t, _ in result.failures], ['test_swallowed'])
        self.assertIn(str(fsguard.LIVE), result.failures[0][1])
        self.assertEqual(result.errors, [])
        self.assertFalse(probe.exists())


class RunDirectory(unittest.TestCase):
    def test_the_run_points_every_live_path_at_its_own_temporary_directory(self):
        scratch = fsguard.scratch()
        self.assertIsNotNone(scratch)  # the tests package imports no lab module before tests/__init__.py
        self.assertEqual(os.environ['LAB_LIVE_DIR'], scratch)
        self.assertFalse(fsguard.protected(scratch))
        # Every lab path that defaults to data/live or reads LAB_LIVE_DIR (grep LAB_LIVE_DIR lab/): the ones kept from
        # import (fsguard.LATCHED) and backup's, read on each call.
        from lab.core import backup
        for name, path in fsguard.pin_live_paths() + [('backup.state_path()', backup.state_path())]:
            self.assertFalse(fsguard.protected(path), name)
            self.assertTrue(Path(os.path.realpath(path)).is_relative_to(scratch), (name, path))

    def test_a_test_writing_the_shared_directory_is_noted_and_one_with_its_own_is_not(self):
        scratch = Path(fsguard.scratch())
        own = Path(tempfile.mkdtemp())
        name = f'fsguard-{uuid.uuid4().hex}.jsonl'

        class Writers(unittest.TestCase):
            def test_shared(self):
                (scratch / name).write_text('{}\n')

            def test_own(self):
                (own / name).write_text('{}\n')
        shared, private = Writers('test_shared'), Writers('test_own')
        for case in (shared, private):
            result = unittest.TestResult()
            case.run(result)
            self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        noted = fsguard.shared()
        self.assertEqual(noted.get(shared.id()), {name})
        self.assertNotIn(private.id(), noted)
        fsguard.forget(shared.id())  # written on purpose: keep it out of the exit note
        (scratch / name).unlink()
        (own / name).unlink()
        own.rmdir()


class FirstImports(unittest.TestCase):
    def test_a_test_that_first_imports_a_latched_module_under_its_own_lab_live_dir_fails(self):
        # tests/test_alerts_job.py patched LAB_LIVE_DIR to its own store, and service.health imported lab.analyst.documents (and
        # lab.trading.live, lab.scanners.engine) first inside the patch: they kept that directory, and RunDirectory failed after it.
        src = Path(self.enterContext(tempfile.TemporaryDirectory()))
        own = self.enterContext(tempfile.TemporaryDirectory())
        names = [f'fsguard_latch_{uuid.uuid4().hex}' for _ in range(2)]
        for name in names:
            (src / f'{name}.py').write_text("import os\nSTATE = os.environ.get('LAB_LIVE_DIR')\n")
            self.addCleanup(sys.modules.pop, name, None)
        self.enterContext(patch.object(sys, 'path', [str(src), *sys.path]))
        self.enterContext(patch.dict(fsguard.LATCHED, {name: ('STATE',) for name in names}))

        class Importers(unittest.TestCase):
            def test_inside_its_own_directory(self):
                with patch.dict(os.environ, {'LAB_LIVE_DIR': own}):
                    importlib.import_module(names[0])

            def test_in_the_runs_directory(self):
                importlib.import_module(names[1])
        latched, pinned = Importers('test_inside_its_own_directory'), Importers('test_in_the_runs_directory')
        results = {}
        for case in (latched, pinned):
            results[case] = unittest.TestResult()
            case.run(results[case])
        [(_, failure)] = results[latched].failures
        self.assertIn(f'{names[0]} imported with LAB_LIVE_DIR={own!r} during {latched.id()}', failure)
        self.assertIn('tests.fsguard.pin_live_paths()', failure)
        self.assertTrue(results[pinned].wasSuccessful(), results[pinned].failures + results[pinned].errors)
        self.assertEqual(sys.modules[names[1]].STATE, fsguard.scratch())


if __name__ == '__main__':
    unittest.main()
