"""Regression coverage for explicit issue closure (no network)."""
import copy
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'github'))
import issue_closure as c


class IssueClosure(unittest.TestCase):
    def test_directives_and_lists(self):
        self.assertEqual(c.closing_issues(
            "## Goal\n\nCloses #294, #295\n\nfixes #295\n\nResolves #296\n"
        ), [294, 295, 296])
        self.assertEqual(c.closing_issues(None), [])

    def test_actual_negated_pr_wording(self):
        for body in (
            "Claude reciprocal review, one justified changed-head CI and bounded synthetic browser QA "
            "before release. Do not close #230: broader Desk/Research context remains.",  # PR #287
            "Part of #160 (stream 3: forward record and decision journal). This is an epic slice, so it "
            "does not close #160. It also serves #138 item 3 (`forward_fill.pnl_at`, documented in UI_SPEC). "
            "Items 1 and 2 of #138 stay open.",  # PR #162
        ):
            with self.subTest(body=body):
                self.assertEqual(c.closing_issues(body), [])

    def test_ambiguous_directives_are_ignored(self):
        for body in (
            "Do not Closes #230", "Does not fix #230", "close #230", "Closed #230",
            "Closes #230 later", "Closes #230.", "Closes #230 and #231", "Closes #0",
            "Closes #01", "Closes #-1", "Closes #230, #231; echo bad", "Closes owner/repo#230",
            "- Closes #230", "> Closes #230", '"Closes #230"', "'Closes #230'",
            "`Closes #230`", "**Closes #230**", "    Closes #230", "\tCloses #230",
            "> quoted paragraph\nCloses #230", "Do not\nCloses #230",
            "Closes #230\nwhen the rest is done", "Closes #230\nCloses #231",
        ):
            with self.subTest(body=body):
                self.assertEqual(c.closing_issues(body), [])

    def test_fences_comments_and_unclosed_blocks(self):
        for body in (
            "```markdown\n\nCloses #230\n\n```", "~~~\n\nFixes #230\n\n~~~",
            "````\n```\n\nCloses #230\n\n````", "  ```\n\nCloses #230\n\n  ```",
            "```\n\nCloses #230", "<!--\n\nCloses #230\n\n-->", "<!--\n\nCloses #230",
            "Closes <!-- hidden -->#230", "<!-- -->Closes #230",
        ):
            with self.subTest(body=body):
                self.assertEqual(c.closing_issues(body), [])
        self.assertEqual(c.closing_issues(
            "```\n\nCloses #230\n\n```\n\nCloses #294\n\n<!-- Fixes #231 -->"
        ), [294])

    def event(self, body="Closes #294"):
        return {"action": "closed", "pull_request": {
            "merged": True, "number": 300, "body": body,
            "base": {"ref": "develop", "repo": {"full_name": "owner/repo"}},
        }}

    @patch.object(c.subprocess, "run")
    def test_only_merged_develop_event_closes(self, run):
        for location, value in (("action", "opened"), ("merged", False), ("ref", "main"),
                                ("full_name", "other/repo")):
            event = copy.deepcopy(self.event())
            if location == "action":
                event[location] = value
            elif location == "merged":
                event["pull_request"][location] = value
            elif location == "ref":
                event["pull_request"]["base"][location] = value
            else:
                event["pull_request"]["base"]["repo"][location] = value
            c.close_from_event(event, "owner/repo")
        run.assert_not_called()

    @patch.object(c.subprocess, "run")
    def test_body_is_data_and_issue_list_is_deduplicated(self, run):
        run.return_value.stdout = '{"state": "OPEN"}'
        c.close_from_event(self.event(
            "$(touch /tmp/should-not-exist)\n\nCloses #294, #295\n\nFixes #294\n\n"
            "Closes #296; echo owned\n\n`Closes #297`"
        ), "owner/repo")
        self.assertEqual(run.call_count, 4)
        close_calls = [call for call in run.call_args_list if call.args[0][2] == "close"]
        self.assertEqual([call.args[0][3] for call in close_calls], ["294", "295"])
        for call in close_calls:
            self.assertEqual(call.args[0][4:6], ["--repo", "owner/repo"])
            self.assertEqual(call.kwargs, {"check": True})

    @patch.object(c.subprocess, "run")
    def test_closed_issue_is_idempotent(self, run):
        run.return_value.stdout = '{"state": "CLOSED"}'
        c.close_from_event(self.event(), "owner/repo")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][2], "view")

    @patch.object(c.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "gh"))
    def test_api_failure_is_visible(self, run):
        with self.assertRaises(subprocess.CalledProcessError):
            c.close_from_event(self.event(), "owner/repo")

    def test_workflow_uses_merged_base_and_event_file(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/issues.yml").read_text()
        self.assertIn("ref: ${{ github.sha }}", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("contents: read\n  issues: write", workflow)
        self.assertIn("types: [closed]", workflow)
        self.assertIn("branches: [develop]", workflow)
        self.assertNotIn("pull_request_target", workflow)
        # The PR text appears only in the job's `if:` contains() filter, never in a step (no expression in a shell).
        steps = workflow.split("steps:", 1)[1]
        self.assertNotIn("pull_request.body", steps)
        for keyword in ("closes #", "fixes #", "resolves #"):
            self.assertIn(f"contains(github.event.pull_request.body, '{keyword}')", workflow)
        self.assertNotIn("head.sha", workflow)
        self.assertIn("run: python3 ops/github/issue_closure.py", workflow)


if __name__ == "__main__":
    unittest.main()
