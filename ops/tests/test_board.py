"""Tests for ops/github/board.py: the check summary, issue coverage and the worktree classes
(run: python -m unittest discover -s ops/tests -p 'test_*.py' -q, the `ops` job in `ci`)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "github"))
import board  # noqa: E402


class ChecksSummary(unittest.TestCase):
    def test_empty_rollup(self):
        self.assertEqual(board.checks_summary([]), "no checks")

    def test_all_green_counts_skipped_as_green(self):
        rollup = [{"name": "ci", "conclusion": "SUCCESS"}, {"name": "docker", "conclusion": "SKIPPED"}]
        self.assertEqual(board.checks_summary(rollup), "green")

    def test_red_names_the_failing_checks_first(self):
        rollup = [{"name": "ops", "conclusion": "FAILURE"}, {"name": "ci", "status": "IN_PROGRESS"},
                  {"name": "review-gates", "conclusion": "CANCELLED"}]
        self.assertEqual(board.checks_summary(rollup), "red: ops, review-gates")

    def test_pending_is_not_green(self):
        rollup = [{"name": "ci", "conclusion": ""}, {"context": "gates", "state": "PENDING"}]
        self.assertEqual(board.checks_summary(rollup), "pending 2")

    def test_newer_ci_failure_beats_an_older_success_listed_after_it(self):
        # Recorded shape of #2634's rollup (#2649): a rerun of `ci` failed, the older success came later in the list.
        rollup = [
            {"__typename": "CheckRun", "name": "ci", "workflowName": "ci", "status": "COMPLETED",
             "conclusion": "FAILURE", "startedAt": "2026-11-13T21:20:11Z"},
            {"__typename": "CheckRun", "name": "ops", "workflowName": "ci", "status": "COMPLETED",
             "conclusion": "SUCCESS", "startedAt": "2026-11-13T21:10:02Z"},
            {"__typename": "CheckRun", "name": "ci", "workflowName": "ci", "status": "COMPLETED",
             "conclusion": "SUCCESS", "startedAt": "2026-11-13T21:05:40Z"},
            {"__typename": "StatusContext", "context": "review-gates", "state": "SUCCESS",
             "startedAt": "2026-11-13T21:21:00Z"},
        ]
        self.assertEqual(board.checks_summary(rollup), "red: ci")

    def test_stale_pending_status_next_to_a_newer_success_is_green(self):
        rollup = [
            {"__typename": "StatusContext", "context": "review-gates", "state": "SUCCESS",
             "startedAt": "2026-11-14T00:40:00Z"},
            {"__typename": "CheckRun", "name": "ci", "workflowName": "ci", "status": "COMPLETED",
             "conclusion": "SUCCESS", "startedAt": "2026-11-14T00:30:00Z"},
            {"__typename": "StatusContext", "context": "review-gates", "state": "PENDING",
             "startedAt": "2026-11-14T00:31:00Z"},
        ]
        self.assertEqual(board.checks_summary(rollup), "green")

    def test_queued_rerun_without_start_time_is_pending(self):
        rollup = [{"name": "ci", "workflowName": "ci", "status": "QUEUED", "conclusion": "", "startedAt": None},
                  {"name": "ci", "workflowName": "ci", "conclusion": "SUCCESS", "startedAt": "2026-11-14T00:30:00Z"}]
        self.assertEqual(board.checks_summary(rollup), "pending 1")

    def test_same_job_name_in_another_workflow_does_not_mask_ci(self):
        rollup = [{"name": "ci", "workflowName": "ci", "conclusion": "FAILURE", "startedAt": "2026-11-14T00:30:00Z"},
                  {"name": "ci", "workflowName": "other", "conclusion": "SUCCESS", "startedAt": "2026-11-14T00:35:00Z"}]
        self.assertEqual(board.checks_summary(rollup), "red: ci")


class ClosedBy(unittest.TestCase):
    def test_closing_keywords(self):
        prs = [{"body": "Closes #12\n\nfixes #13, Resolves #14"}, {"body": "Refs #15"}, {"body": None}]
        self.assertEqual(board.closed_by(prs), {12, 13, 14})


class Overlaps(unittest.TestCase):
    def test_lists_only_files_two_open_prs_change(self):
        # The shape `gh pr list --json number,files` returns; the coordination job's overlap check moved here (#3200).
        prs = [{"number": 7, "files": [{"path": "lab/trading/live.py", "additions": 1, "deletions": 0},
                                       {"path": "docs/a.md", "additions": 2, "deletions": 0}]},
               {"number": 3, "files": [{"path": "lab/trading/live.py", "additions": 0, "deletions": 4}]},
               {"number": 9, "files": [{"path": "docs/b.md", "additions": 1, "deletions": 1}]},
               {"number": 4}]
        self.assertEqual(board.overlaps(prs), {"lab/trading/live.py": [3, 7]})

    def test_no_shared_file_is_empty(self):
        self.assertEqual(board.overlaps([{"number": 1, "files": [{"path": "a"}]},
                                         {"number": 2, "files": [{"path": "b"}]}]), {})


class ClassifyWorktree(unittest.TestCase):
    def test_recently_touched_work_is_live(self):
        self.assertEqual(board.classify_worktree(3, 0, False, 60), "LIVE")

    def test_old_uncommitted_work_is_orphan(self):
        self.assertEqual(board.classify_worktree(3, 0, True, 7200), "ORPHAN")

    def test_unpushed_commits_without_a_pr_are_orphan(self):
        self.assertEqual(board.classify_worktree(0, 2, False, None), "ORPHAN")

    def test_unpushed_commits_on_a_pr_branch_are_fine(self):
        self.assertIsNone(board.classify_worktree(0, 2, True, None))

    def test_clean_is_not_listed(self):
        self.assertIsNone(board.classify_worktree(0, 0, False, None))


class UnreadableWorktree(unittest.TestCase):
    def test_says_why_git_cannot_read_it(self):
        # #2768: a worktree made by the other side's git (a C:/ gitdir seen from WSL, a /mnt/c one from Windows) or
        # with a corrupt index printed only "git cannot read it", so the cause had to be dug out by hand.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".git").write_text("gitdir: /nonexistent/desk/.git/worktrees/wt\n", newline="\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            with mock.patch.dict(os.environ, {**env, "GIT_CEILING_DIRECTORIES": tmp}, clear=True):
                line = board.describe_worktree(tmp, "feature", set())
        self.assertIn("git cannot read it: fatal: ", line, "git's own reason is on the line")


if __name__ == "__main__":
    unittest.main()
