"""Tests for ops/pc/trials_guard.py: trials.jsonl must be an append-only extension of develop's own copy
(run: python -m unittest discover -s ops/tests -p 'test_*.py' -q, the `ops` job in `ci`)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'pc'))
from trials_guard import check_files, is_append_only  # noqa: E402


class IsAppendOnly(unittest.TestCase):
    def test_new_lines_appended(self):
        self.assertTrue(is_append_only(b"a\nb\n", b"a\nb\nc\n"))

    def test_identical_content(self):
        self.assertTrue(is_append_only(b"a\nb\n", b"a\nb\n"))

    def test_empty_base_is_a_prefix_of_anything(self):
        self.assertTrue(is_append_only(b"", b"a\n"))

    def test_both_empty(self):
        self.assertTrue(is_append_only(b"", b""))

    def test_edited_line_fails(self):
        self.assertFalse(is_append_only(b"a\nb\n", b"a\nX\nc\n"))

    def test_deleted_line_fails(self):
        self.assertFalse(is_append_only(b"a\nb\nc\n", b"a\nc\n"))

    def test_reordered_lines_fail(self):
        self.assertFalse(is_append_only(b"a\nb\n", b"b\na\n"))

    def test_shrunk_file_fails(self):
        self.assertFalse(is_append_only(b"a\nb\n", b"a\n"))

    def test_new_file_missing_but_base_nonempty_fails(self):
        self.assertFalse(is_append_only(b"a\n", b""))


class CheckFiles(unittest.TestCase):
    def test_missing_base_file_is_append_only(self):
        with tempfile.TemporaryDirectory() as d:
            new = Path(d, "trials.jsonl")
            new.write_text("a\n")
            self.assertIsNone(check_files(Path(d, "missing.jsonl"), new))

    def test_missing_new_file_with_nonempty_base_fails(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d, "base.jsonl")
            base.write_text("a\n")
            error = check_files(base, Path(d, "missing.jsonl"))
            self.assertIsNotNone(error)
            self.assertIn("append-only", error)

    def test_real_trial_files_edit_detected(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d, "base.jsonl")
            base.write_text('{"experiment": "a", "sharpe": 1.0}\n{"experiment": "a", "sharpe": 1.1}\n')
            new = Path(d, "new.jsonl")
            new.write_text('{"experiment": "a", "sharpe": 1.0}\n{"experiment": "a", "sharpe": 9.9}\n'
                            '{"experiment": "a", "sharpe": 1.2}\n')
            self.assertIsNotNone(check_files(base, new))

    def test_real_trial_files_append_passes(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d, "base.jsonl")
            base.write_text('{"experiment": "a", "sharpe": 1.0}\n')
            new = Path(d, "new.jsonl")
            new.write_text('{"experiment": "a", "sharpe": 1.0}\n{"experiment": "a", "sharpe": 1.1}\n')
            self.assertIsNone(check_files(base, new))


if __name__ == "__main__":
    unittest.main()
