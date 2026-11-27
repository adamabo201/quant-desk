"""Tests for ops/pc/session_stats.py: command families, de-duplication and the safe report
(run: python -m unittest discover -s ops/tests -p 'test_*.py' -q, the `ops` job in `ci`)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pc"))
import session_stats  # noqa: E402


def use(i, name, **inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}


def result(i, text):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i, "content": text}]}}


class Family(unittest.TestCase):
    def test_families(self):
        f = session_stats.family
        self.assertEqual(f("cd /x && gh pr checks 12"), "gh pr checks")
        self.assertEqual(f("git -C /x worktree add y"), "git worktree add")
        self.assertEqual(f("MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu -- bash -lc 'pytest'"), "wsl (suites or git through WSL)")
        self.assertEqual(f(".venv/bin/python -m tests.parallel --workers 8"), "suite: tests.parallel")
        self.assertEqual(f("sed -n 1,80p lab/trading/live.py"), "read: sed")
        self.assertEqual(f("sed -i s/a/b/ x"), "sed -i")
        self.assertEqual(f("python3 ops/check.py lab"), "ops/check.py")


class Collect(unittest.TestCase):
    def test_counts_once_and_reports_no_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [use("a", "Skill", skill="deploy"), use("b", "Agent", subagent_type="risk-officer", prompt="p"),
                    use("c", "Bash", command="gh pr view 1"), result("c", "SECRET-LOOKING OUTPUT"),
                    use("d", "Read", file_path="C:/x/shot.png"), result("d", "x" * 50),
                    {"type": "user", "message": {"content": "<command-name>/loop</command-name>"}}]
            Path(tmp, "s1.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            sub = Path(tmp, "s1", "subagents")
            sub.mkdir(parents=True)
            Path(sub, "a.jsonl").write_text(json.dumps(rows[0]), encoding="utf-8")  # the same call stored twice
            stats = session_stats.collect(Path(tmp), 0)
        self.assertEqual(stats["sessions"], 1)
        self.assertEqual(stats["skills"]["deploy"], 1)
        self.assertEqual(stats["agents"]["risk-officer"], 1)
        self.assertEqual(stats["bash"]["gh pr view"], 1)
        self.assertEqual(stats["read_chars"]["image"], 50)
        self.assertEqual(stats["slash"]["loop"], 1)
        self.assertNotIn("SECRET", session_stats.report(stats, 10))


if __name__ == "__main__":
    unittest.main()
