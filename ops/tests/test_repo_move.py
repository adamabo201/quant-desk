"""ops/repo_move.py on a fixture repository in a temp dir: every rewrite rule, the token boundaries, a split
multi-name import, mock.patch strings, history left alone, the gate entries, a second run changing nothing, and
--check failing on a leftover (run: python -m tests.parallel --start ops)."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import repo_move  # noqa: E402
from ops.tests import gitquiet  # noqa: E402

MAP = '''
[modules]
"lab.macro" = "lab.macro.board"
"lab.macro_flags" = "lab.macro.flags"
"lab.fed" = "lab.macro.fed"
"lab.markets" = "lab.desk.markets"

[paths]
"lab/release_calendar.json" = "lab/calendars/release_calendar.json"

[globs]
"lab/macro*.py" = "lab/macro/*"

[packages]
"lab.macro" = "Official macro sources."
"lab.desk" = "What the desk reads."
'''

FILES = {
    'lab/__init__.py': '',
    'lab/macro.py': 'from lab import fed\nVALUE = fed.RATE\n',
    'lab/macro_flags.py': 'FLAG = 1\n',
    'lab/fed.py': 'RATE = 5\n',
    'lab/costs.py': 'COST = 1\n',
    'lab/markets/__init__.py': '',
    'lab/markets/quotes.py': 'Q = 1\n',
    'lab/release_calendar.json': '{}\n',
    'lab/brief.py': textwrap.dedent('''\
        from lab import costs, fed as f, macro, macro_flags  # the board
        from lab.markets import quotes
        import lab.macro
        from lab.macro_flags import FLAG


        def run():
            return lab.macro.VALUE + f.RATE + macro.VALUE + macro_flags.FLAG + FLAG + costs.COST + quotes.Q
        '''),
    'lab/multi.py': textwrap.dedent('''\
        def run():
            from lab import (
                costs,  # cheap
                macro,
            )
            return costs.COST + macro.VALUE
        '''),
    'tests/__init__.py': '',
    'tests/test_macro.py': textwrap.dedent('''\
        import unittest
        from unittest import mock


        class T(unittest.TestCase):
            def test_patch(self):
                with mock.patch('lab.macro.VALUE', 7), mock.patch("lab.macro_flags.FLAG", 2):
                    from lab import macro
                    self.assertEqual(macro.VALUE, 7)
        '''),
    'tests/test_macro_flags_more.py': 'import lab.macro_flags\n',
    'tests/test_fedora.py': 'X = 1\n',
    'docs/OPS.md': 'Run `python -m lab.macro`; see [board](../lab/macro.py), `lab/macro_flags.py`, `lab/markets/`, '
                   '`lab/release_calendar.json` and `ops/tests/test_macro.py`.\n',
    'CHANGELOG.md': 'lab/macro.py and lab.macro were added.\n',
    '.gitleaksignore': '0123abc:tests/test_macro.py:generic-api-key:7\n',  # commit:path:rule:line
    'ops/review_gates.py': textwrap.dedent('''\
        MONEY_PATHS = (
            "lab/macro/*",            # registered ahead by C0b
            "lab/macro*.py",          # the old glob
            "lab/fed.py",             # covered by lab/macro/* now
            "lab/costs.py",
        )
        NOTIFY_PATHS = (
            "lab/release_calendar.json",
        )
        '''),
}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for rel, text in FILES.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_bytes(text.encode())
        self.map = self.root / 'ops' / 'repo_moves' / 'C1.toml'
        self.map.parent.mkdir(parents=True)
        self.map.write_text(MAP, encoding='utf-8')
        self.git('init', '-q')
        gitquiet.quiet(self.git)
        self.git('config', 'core.autocrlf', 'false')
        self.git('add', '-A')

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True)

    def run_tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = repo_move.main([*args, '--root', str(self.root), str(self.map)])
        return code, out.getvalue()

    def read(self, rel):
        return (self.root / rel).read_text(encoding='utf-8')


class Apply(Fixture):
    def setUp(self):
        super().setUp()
        self.code, self.out = self.run_tool()

    def test_files_directories_and_tests_move_and_packages_are_created(self):
        self.assertEqual(self.code, 0, self.out)
        for rel in ('lab/macro/board.py', 'lab/macro/flags.py', 'lab/macro/fed.py', 'lab/desk/markets/quotes.py',
                    'lab/calendars/release_calendar.json', 'tests/macro/test_macro.py',
                    'tests/macro/test_macro_flags_more.py'):
            self.assertTrue((self.root / rel).is_file(), rel)
        for rel in ('lab/macro.py', 'lab/fed.py', 'lab/markets', 'tests/test_macro.py'):
            self.assertFalse((self.root / rel).exists(), rel)
        self.assertEqual(self.read('lab/macro/__init__.py'), '"""Official macro sources."""\n')
        self.assertEqual(self.read('lab/desk/__init__.py'), '"""What the desk reads."""\n')
        self.assertEqual(self.read('tests/macro/__init__.py'), '"""Tests of the lab/macro package."""\n')
        self.assertTrue((self.root / 'tests/test_fedora.py').is_file(), 'test_fed* must not catch test_fedora')

    def test_a_multi_name_import_is_split_per_package_and_keeps_every_bound_name(self):
        self.assertEqual(self.read('lab/brief.py').splitlines()[:4], [
            'from lab import costs  # the board',
            'from lab.macro import fed as f, board as macro, flags as macro_flags',
            'from lab.desk.markets import quotes',
            'import lab.macro.board',
        ])
        self.assertIn('from lab.macro.flags import FLAG', self.read('lab/brief.py'))
        self.assertIn('return lab.macro.board.VALUE + f.RATE', self.read('lab/brief.py'))
        self.assertEqual(self.read('lab/macro/board.py'), 'from lab.macro import fed\nVALUE = fed.RATE\n')

    def test_a_parenthesized_import_is_rewritten(self):
        self.assertIn('    from lab import costs\n    from lab.macro import board as macro\n',
                      self.read('lab/multi.py'))

    def test_mock_patch_strings_and_boundaries(self):
        text = self.read('tests/macro/test_macro.py')
        self.assertIn("mock.patch('lab.macro.board.VALUE', 7)", text)
        self.assertIn('mock.patch("lab.macro.flags.FLAG", 2)', text)
        self.assertEqual(self.read('tests/macro/test_macro_flags_more.py'), 'import lab.macro.flags\n')

    def test_docs_paths_are_rewritten_and_history_is_not(self):
        self.assertEqual(self.read('docs/OPS.md'),
                         'Run `python -m lab.macro.board`; see [board](../lab/macro/board.py), '
                         '`lab/macro/flags.py`, `lab/desk/markets/`, `lab/calendars/release_calendar.json` and '
                         '`ops/tests/test_macro.py`.\n')
        self.assertEqual(self.read('CHANGELOG.md'), FILES['CHANGELOG.md'])
        self.assertEqual(self.read('.gitleaksignore'), FILES['.gitleaksignore'])
        self.assertEqual(self.read('ops/repo_moves/C1.toml'), MAP)

    def test_gate_entries_covered_by_a_registered_glob_are_deleted_and_others_rewritten(self):
        self.assertEqual(self.read('ops/review_gates.py'), textwrap.dedent('''\
            MONEY_PATHS = (
                "lab/macro/*",            # registered ahead by C0b
                "lab/costs.py",
            )
            NOTIFY_PATHS = (
                "lab/calendars/release_calendar.json",
            )
            '''))

    def test_the_moved_code_imports_and_a_second_run_changes_nothing(self):
        self.assertIn('ok: nothing old left', self.out)
        self.assertEqual(self.run_tool('--check')[0], 0)
        self.assertEqual(repo_move.rewrite(self.root, repo_move.build(
            repo_move.tomllib.loads(MAP), self.root), write=False), {})


class Modes(Fixture):
    def test_dry_run_lists_everything_and_writes_nothing(self):
        code, out = self.run_tool('--dry-run')
        self.assertEqual(code, 0, out)
        self.assertIn('move  lab/macro.py -> lab/macro/board.py', out)
        self.assertIn('move  lab/markets -> lab/desk/markets', out)
        self.assertIn('test  tests/test_macro.py -> tests/macro/test_macro.py', out)
        self.assertIn('edit  lab/brief.py', out)
        self.assertNotIn('tests/test_fedora.py', out)
        self.assertEqual(self.read('lab/brief.py'), FILES['lab/brief.py'])

    def test_check_fails_on_a_leftover_and_before_the_move(self):
        code, out = self.run_tool('--check', '--no-import')
        self.assertEqual(code, 1)
        self.assertIn('still there: lab/macro.py', out)
        self.run_tool()
        (self.root / 'lab/late.py').write_text('from lab.fed import RATE\n', encoding='utf-8')
        self.git('add', 'lab/late.py')
        code, out = self.run_tool('--check', '--no-import')
        self.assertEqual(code, 1)
        self.assertIn('old name left in lab/late.py', out)

    def test_check_fails_when_a_module_does_not_import(self):
        self.run_tool()
        (self.root / 'lab/macro/board.py').write_text('import lab.nowhere\n', encoding='utf-8')
        code, out = self.run_tool('--check')
        self.assertEqual(code, 1)
        self.assertIn('a lab module does not import', out)

    def test_rewrite_only_and_tests_only_catch_up_a_branch(self):
        self.run_tool()
        (self.root / 'lab/late.py').write_text('from lab import macro\n', encoding='utf-8')
        (self.root / 'tests/test_fed_new.py').write_text('import lab.fed\n', encoding='utf-8')
        self.git('add', '-A')
        self.assertEqual(self.run_tool('--rewrite-only')[0], 0)
        self.assertEqual(self.read('lab/late.py'), 'from lab.macro import board as macro\n')
        self.assertTrue((self.root / 'tests/test_fed_new.py').exists(), '--rewrite-only moves nothing')
        self.assertEqual(self.run_tool('--tests-only')[0], 0)
        self.assertEqual(self.read('tests/macro/test_fed_new.py'), 'import lab.macro.fed\n')
        self.assertEqual(self.run_tool('--check')[0], 0)

    def test_a_test_the_map_keeps_stays_and_an_unknown_one_is_refused(self):
        self.map.write_text(MAP + '\n[tests]\nstay = ["test_macro_flags_more.py"]\n', encoding='utf-8')
        self.assertEqual(self.run_tool()[0], 0)
        self.assertEqual(self.read('tests/test_macro_flags_more.py'), 'import lab.macro.flags\n')
        self.assertTrue((self.root / 'tests/macro/test_macro.py').is_file())
        self.assertEqual(self.run_tool('--check')[0], 0)
        self.map.write_text(MAP + '\n[tests]\nstay = ["test_nothing.py"]\n', encoding='utf-8')
        code, out = self.run_tool('--dry-run')
        self.assertEqual(code, 1)
        self.assertIn('[tests] stay names test_nothing.py', out)

    def test_a_new_package_without_a_docstring_is_refused(self):
        self.map.write_text(MAP.replace('"lab.desk" = "What the desk reads."\n', ''), encoding='utf-8')
        code, out = self.run_tool()
        self.assertEqual(code, 1)
        self.assertIn('no docstring for the new package lab.desk', out)
        self.assertTrue((self.root / 'lab/macro.py').exists(), 'nothing moved')


if __name__ == '__main__':
    unittest.main()
