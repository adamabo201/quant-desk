"""lab/paths.py: every repository path a lab module opens comes from one module, so a package move changes no path
(repository reorganization C0c, #2231)."""
import ast
import unittest
from pathlib import Path

from lab import paths

LAB_DIR = Path(paths.__file__).resolve().parent


class Values(unittest.TestCase):
    def test_repo_is_the_checkout_root(self):
        self.assertEqual(paths.REPO, LAB_DIR.parent)
        self.assertTrue((paths.REPO / 'AGENTS.md').is_file())
        self.assertEqual(paths.LAB, LAB_DIR)

    def test_every_directory_and_file_exists(self):
        for name in ('EXPERIMENTS', 'RESULTS', 'FORECASTS', 'EXPLORE', 'STUDIES', 'DATA_SNAPSHOTS', 'MIGRATIONS'):
            with self.subTest(name=name):
                self.assertTrue(getattr(paths, name).is_dir(), getattr(paths, name))
        self.assertTrue(paths.RELEASE_CALENDAR.is_file())

    def test_data_live_is_the_checkout_default_of_lab_live_dir(self):
        self.assertEqual(paths.DATA_LIVE, LAB_DIR.parent / 'data' / 'live')


class Users(unittest.TestCase):
    def test_no_lab_module_finds_a_file_through_its_own_location(self):
        users = []
        for f in sorted(LAB_DIR.rglob('*.py')):
            if f.name == 'paths.py' and f.parent == LAB_DIR:
                continue
            tree = ast.parse(f.read_text(encoding='utf-8'))
            if any(isinstance(n, ast.Name) and n.id == '__file__' for n in ast.walk(tree)):
                users.append(f.relative_to(LAB_DIR.parent).as_posix())
        self.assertEqual(users, [], 'import the path from lab/paths.py instead')

    def test_users_take_their_paths_from_lab_paths(self):
        from lab.accounting import ledger
        from lab.calendars import events as calendars, schedule as event_schedule
        from lab.data import loaders as data
        from lab.core import desk_db
        from lab.macro import fed
        for value in (calendars.RELEASE_TABLE, event_schedule.TABLE, fed.RELEASES):
            self.assertEqual(value, paths.RELEASE_CALENDAR)
        self.assertEqual(desk_db.MIGRATIONS, paths.MIGRATIONS)
        self.assertEqual(data.FRED_SNAPSHOTS, paths.DATA_SNAPSHOTS / 'fred')
        self.assertEqual(data.ROOT, paths.REPO)
        self.assertEqual(ledger._TRIALS, paths.RESULTS / 'trials.jsonl')
        names = ledger._sleeve_names()
        self.assertIn('ai-ideas', names)
        self.assertTrue({x.stem for x in paths.EXPERIMENTS.glob('*.toml')} <= names)
        self.assertGreater(len(names), 1)

if __name__ == '__main__':
    unittest.main()
