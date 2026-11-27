"""ops/github/ghrest/gh, the `gh` REST adapter for cloud sessions: each modelled subcommand becomes the REST call the real
`gh api` would make, the result is reshaped to gh's `--json` names, and anything else is handed to the real gh. The
real gh is a stub here that logs its argv and answers from a state file; nothing touches the network."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ADAPTER = Path(__file__).resolve().parents[1] / "github" / "ghrest" / "gh"

# The stub for the real gh: logs every call, answers `api` from the state's `answers` (by method and path prefix).
REAL = r'''#!PYTHON
import json, os, sys
args = sys.argv[1:]
state = json.load(open(os.environ["STUB_STATE"]))
with open(os.environ["STUB_LOG"], "a") as fh:
    fh.write(json.dumps({"args": args, "stdin": sys.stdin.read() if "--input" in args else None}) + "\n")
if args[:1] != ["api"]:
    print("real gh handled: " + " ".join(args)); sys.exit(0)
method = args[args.index("-X") + 1] if "-X" in args else "GET"
path = next(a for a in args[1:] if not a.startswith("-") and a not in (method, "-"))
for key, answer in state.get("answers", {}).items():
    m, _, prefix = key.partition(" ")
    if m == method and path.startswith(prefix):
        if answer == "FAIL":
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps(answer)); sys.exit(0)
sys.exit("stub: no answer for %s %s" % (method, path))
'''

REPO = {"full_name": "o/r", "name": "r", "owner": {"login": "o"}, "html_url": "https://github.com/o/r",
        "default_branch": "main"}
PR = {"number": 7, "title": "T", "body": "B", "html_url": "https://github.com/o/r/pull/7", "state": "open",
      "draft": False, "head": {"ref": "release/candidate", "sha": "c" * 40}, "base": {"ref": "main"},
      "labels": [{"name": "release"}], "merged_at": None, "merge_commit_sha": "m" * 40, "user": {"login": "o"}}


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class GhRest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ghrest-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        stubs = self.tmp / "real"
        stubs.mkdir()
        (stubs / "gh").write_text(REAL.replace("PYTHON", sys.executable, 1))
        (stubs / "gh").chmod(0o755)
        self.state = self.tmp / "state.json"
        self.log = self.tmp / "log"
        self.log.write_text("")
        # The adapter sits in front of the stub, as the session hook puts it in front of the real gh.
        self.env = {**os.environ, "PATH": f"{ADAPTER.parent}:{stubs}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "STUB_STATE": str(self.state), "STUB_LOG": str(self.log)}
        self.answers({"GET repos/{owner}/{repo}": REPO, "GET repos/o/r/pulls/7": PR})

    def answers(self, extra: dict):
        cur = json.loads(self.state.read_text()) if self.state.exists() else {"answers": {}}
        cur["answers"].update(extra)
        self.state.write_text(json.dumps(cur))

    def gh(self, *args, stdin=None):
        r = subprocess.run(["gh", *args], env=self.env, input=stdin, capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines() if line]

    def test_unknown_subcommands_go_to_the_real_gh(self):
        rc, out, _ = self.gh("auth", "status")
        self.assertEqual((rc, out.strip()), (0, "real gh handled: auth status"))
        rc, out, _ = self.gh("api", "repos/o/r/pulls/7", "--jq", ".number")
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls()[-1]["args"][:2], ["api", "repos/o/r/pulls/7"])

    def test_repo_view_and_jq(self):
        rc, out, _ = self.gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner")
        self.assertEqual((rc, out.strip()), (0, "o/r"))
        rc, out, _ = self.gh("repo", "view", "--json", "nameWithOwner")
        self.assertEqual(json.loads(out), {"nameWithOwner": "o/r"})

    def test_pr_view_maps_rest_fields_to_gh_names(self):
        rc, out, _ = self.gh("pr", "view", "7", "--json", "mergeCommit,headRefOid,labels,state")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out), {"mergeCommit": None, "headRefOid": "c" * 40,
                                           "labels": [{"name": "release"}], "state": "OPEN"})
        self.answers({"GET repos/o/r/pulls/7": {**PR, "merged_at": "2026-10-13T18:00:00Z", "state": "closed"}})
        rc, out, _ = self.gh("pr", "view", "7", "--json", "mergeCommit", "-q", ".mergeCommit.oid // empty")
        self.assertEqual(out.strip(), "m" * 40)

    def test_pr_list_prefixes_the_head_with_the_owner_and_pages_by_number(self):
        self.answers({"GET repos/o/r/pulls?": [PR]})
        rc, out, _ = self.gh("pr", "list", "--base", "main", "--head", "release/candidate", "--state", "open",
                             "--json", "number", "-q", '.[0].number // ""')
        self.assertEqual((rc, out.strip()), (0, "7"))
        path = next(c["args"][1] for c in self.calls() if c["args"][1].startswith("repos/o/r/pulls?"))
        self.assertIn("head=o%3Arelease%2Fcandidate", path)
        self.assertIn("per_page=100&page=1", path)
        self.assertNotIn("--paginate", sum((c["args"] for c in self.calls()), []))

    def test_pr_checks_buckets_check_runs_and_statuses(self):
        runs = {"check_runs": [{"name": "ci", "status": "completed", "conclusion": "success"},
                               {"name": "docker", "status": "completed", "conclusion": "skipped"},
                               {"name": "suites", "status": "in_progress", "conclusion": None},
                               {"name": "ops", "status": "completed", "conclusion": "cancelled"}]}
        status = {"statuses": [{"context": "review-gates", "state": "success"}]}
        self.answers({"GET repos/o/r/commits/" + "c" * 40 + "/check-runs": runs,
                      "GET repos/o/r/commits/" + "c" * 40 + "/status": status})
        rc, out, _ = self.gh("pr", "checks", "7", "--json", "name,bucket", "-q", '.[] | "\\(.name)\\t\\(.bucket)"')
        self.assertEqual(rc, 8, out)   # pending or failing checks: gh's exit 8
        self.assertEqual(out.splitlines(), ["ci\tpass", "docker\tskipping", "suites\tpending", "ops\tfail",
                                            "review-gates\tpass"])

    def test_pr_merge_pins_the_head_and_sets_the_titles(self):
        self.answers({"PUT repos/o/r/pulls/7/merge": {"merged": True, "sha": "m" * 40}})
        rc, out, _ = self.gh("pr", "merge", "7", "--merge", "--match-head-commit", "c" * 40,
                             "--subject", "Release X (#7)", "--body", "Role: release-manager")
        self.assertEqual(rc, 0, out)
        call = next(c for c in self.calls() if "repos/o/r/pulls/7/merge" in c["args"])
        self.assertEqual(call["args"][:3], ["api", "-X", "PUT"])
        self.assertEqual(json.loads(call["stdin"]), {"merge_method": "merge", "sha": "c" * 40,
                                                     "commit_title": "Release X (#7)",
                                                     "commit_message": "Role: release-manager"})

    def test_pr_merge_auto_fails_like_gh_when_the_route_refuses(self):
        self.answers({"PUT repos/o/r/pulls/7/ccr/auto_merge": "FAIL"})
        rc, _, err = self.gh("pr", "merge", "7", "--auto", "--merge")
        self.assertEqual(rc, 1)
        self.assertIn("auto-merge could not be enabled", err)

    def test_pr_create_posts_the_body_file_and_labels(self):
        body = self.tmp / "body.md"
        body.write_text("notes\n")
        self.answers({"POST repos/o/r/pulls": {"number": 8, "html_url": "https://github.com/o/r/pull/8"},
                      "POST repos/o/r/issues/8/labels": []})
        rc, out, _ = self.gh("pr", "create", "--base", "main", "--head", "release/candidate", "--title", "Release X",
                             "--body-file", str(body), "--label", "release")
        self.assertEqual((rc, out.strip()), (0, "https://github.com/o/r/pull/8"))
        create = next(c for c in self.calls() if c["args"][-3:-2] == ["repos/o/r/pulls"] or "repos/o/r/pulls" in c["args"])
        self.assertEqual(json.loads(create["stdin"]), {"base": "main", "head": "release/candidate", "title": "Release X",
                                                       "body": "notes\n", "draft": False})
        labels = next(c for c in self.calls() if "repos/o/r/issues/8/labels" in c["args"])
        self.assertEqual(json.loads(labels["stdin"]), {"labels": ["release"]})

    def test_pr_comment_edit_and_workflow_run(self):
        self.answers({"POST repos/o/r/issues/7/comments": {"html_url": "https://github.com/o/r/pull/7#c1"},
                      "PATCH repos/o/r/pulls/7": PR, "POST repos/o/r/issues/7/labels": [],
                      "DELETE repos/o/r/issues/7/labels/qa%3Apass": [],
                      "POST repos/o/r/actions/workflows/gates.yml/dispatches": {}})
        rc, out, _ = self.gh("pr", "comment", "7", "--body", "Live: ok")
        self.assertEqual((rc, out.strip()), (0, "https://github.com/o/r/pull/7#c1"))
        rc, out, _ = self.gh("pr", "edit", "7", "--title", "New", "--add-label", "release", "--remove-label", "qa:pass")
        self.assertEqual(rc, 0, out)
        def method_path(args):
            method = args[args.index("-X") + 1] if "-X" in args else "GET"
            path = next(a for a in args[1:] if not a.startswith("-") and a not in (method, "-"))
            return method, path
        methods = [method_path(c["args"]) for c in self.calls()]
        self.assertIn(("PATCH", "repos/o/r/pulls/7"), methods)
        self.assertIn(("DELETE", "repos/o/r/issues/7/labels/qa%3Apass"), methods)
        rc, out, _ = self.gh("workflow", "run", "gates.yml", "--ref", "main", "-f", "sha=abc", "-f", "pr=7")
        self.assertEqual(rc, 0, out)
        run = next(c for c in self.calls() if any("dispatches" in a for a in c["args"]))
        self.assertEqual(json.loads(run["stdin"]), {"ref": "main", "inputs": {"sha": "abc", "pr": "7"}})

    def test_api_paginate_pages_by_number_never_by_link_header(self):
        # The real gh follows Link headers naming the repository by numeric id, which the cloud proxy refuses; the
        # adapter asks for page=1, page=2, ... and stops at the first short page (ops/review_gates.py `_paged`).
        first = [{"filename": f"f{i}"} for i in range(100)]
        self.answers({"GET repos/o/r/pulls/8/files?per_page=100&page=1": first,
                      "GET repos/o/r/pulls/8/files?per_page=100&page=2": [{"filename": "last"}]})
        rc, out, err = self.gh("api", "--paginate", "--slurp", "repos/o/r/pulls/8/files?per_page=100")
        self.assertEqual(rc, 0, err)
        pages = json.loads(out)
        self.assertEqual([len(pg) for pg in pages], [100, 1])
        rc, out, _ = self.gh("api", "--paginate", "repos/o/r/pulls/8/files?per_page=100", "--jq", "length")
        self.assertEqual((rc, out.strip()), (0, "101"))
        paths = [c["args"][-1] for c in self.calls() if c["args"][:1] == ["api"]]
        self.assertEqual(paths[-2:], ["repos/o/r/pulls/8/files?per_page=100&page=1",
                                      "repos/o/r/pulls/8/files?per_page=100&page=2"])
        self.assertFalse(any("--paginate" in c["args"] for c in self.calls()))
        # A non-GET paginate call is not modelled: it goes to the real gh unchanged.
        rc, _, _ = self.gh("api", "--paginate", "-X", "POST", "repos/o/r/pulls/8/files")
        self.assertIn(["api", "--paginate", "-X", "POST", "repos/o/r/pulls/8/files"], [c["args"] for c in self.calls()])

    def test_another_copy_of_the_adapter_on_path_is_never_the_real_gh(self):
        # The session hook installs a copy in ~/.local/ghrest; with the repo's copy also on PATH, each would exec the
        # other forever. A copy is recognised by its first line and skipped.
        copy = self.tmp / "copy"
        copy.mkdir()
        shutil.copy(ADAPTER, copy / "gh")
        env = {**self.env, "PATH": f"{copy}:{self.env['PATH']}"}
        r = subprocess.run(["gh", "auth", "status"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "real gh handled: auth status"))

    def test_an_unmodelled_flag_is_refused_not_guessed(self):
        rc, _, err = self.gh("pr", "merge", "7", "--squash", "--admin")
        self.assertEqual(rc, 1)
        self.assertIn("--admin is not modelled", err)


if __name__ == "__main__":
    unittest.main()
