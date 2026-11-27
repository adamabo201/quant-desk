"""The parallel runner finds the test modules ``unittest discover`` finds, subpackages included (tests/parallel.py).
The repository reorganization moves tests into ``tests/<package>/`` (phase C0a of
`.claude/plans/2026-11-11-repo-organization-code.md`); a runner that only globbed ``tests/test*.py`` would silently
stop running every moved module."""
import sys
import tempfile
import unittest
from pathlib import Path

from tests import parallel

TEST = 'import unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n'


def discovered(top: Path, start: Path) -> set:
    """Module names of the tests ``unittest discover -s <start> -t <top>`` loads."""
    def ids(suite):
        for item in suite:
            yield from ids(item) if isinstance(item, unittest.TestSuite) else [item.id()]
    loaded = unittest.TestLoader().discover(str(start), top_level_dir=str(top))
    return {i.rsplit('.', 2)[0] for i in ids(loaded)}


class Discovery(unittest.TestCase):
    def test_nested_packages_are_found_and_plain_folders_are_not_as_discover_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)
            root = top / 'c0a_tests'  # not `tests`: the real tests package is already imported
            for rel, text in {'__init__.py': '', 'test_a.py': TEST, 'helper.py': '',
                              'macro/__init__.py': '', 'macro/test_fed.py': TEST,
                              'macro/deep/__init__.py': '', 'macro/deep/test_deep.py': TEST,
                              'fixtures/test_not_a_module.py': TEST}.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding='utf-8')
            names = parallel.modules(tests=root)
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith('c0a_tests')])
            self.addCleanup(lambda: sys.path.remove(str(top)) if str(top) in sys.path else None)
            self.assertEqual(sorted(names), ['c0a_tests.macro.deep.test_deep', 'c0a_tests.macro.test_fed',
                                             'c0a_tests.test_a'])
            self.assertEqual(set(names), discovered(top, root))

    def test_every_top_level_test_file_is_still_found(self):
        flat = {f'tests.{p.stem}' for p in parallel.TESTS.glob('test*.py')}
        self.assertTrue(flat <= set(parallel.modules()))


class Only(unittest.TestCase):
    """#2590: ``--only`` keeps the named modules, in run order, and names any that do not exist."""

    def test_names_paths_and_ops_prefixes_pick_the_same_modules(self):
        names = ['tests.macro.test_fed', 'tests.test_x', 'tests.test_y']
        self.assertEqual(parallel.pick(names, ['tests.test_y', 'tests/macro/test_fed.py']),
                         (['tests.macro.test_fed', 'tests.test_y'], []))
        self.assertEqual(parallel.pick(['test_a', 'test_b'], ['ops/tests/test_b.py', 'ops.tests.test_a'], 'ops'),
                         (['test_a', 'test_b'], []))

    def test_an_unknown_module_is_reported(self):
        self.assertEqual(parallel.pick(['tests.test_x'], ['tests.test_x', 'tests.test_nope']),
                         (['tests.test_x'], ['tests.test_nope']))

    def test_an_unknown_module_fails_the_run(self):
        self.assertEqual(parallel.main(['--only', 'tests.test_nope', '--workers', '1']), 2)


if __name__ == '__main__':
    unittest.main()
