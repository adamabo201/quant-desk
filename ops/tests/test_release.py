"""Tests for ops/release.sh: the real script against a throwaway origin, with `gh`, `curl`, `date`, `sleep` and
`node` stubbed on PATH, so nothing touches GitHub, GCP or the network (run: python -m unittest discover -s ops/tests
-p 'test_*.py'). Each test builds a tiny repo (main + develop) in a temp dir, runs the script, then checks what
reached origin and which `gh` calls were made.
"""
import contextlib
import fnmatch
import io
import json
import os
import re
import shutil
import subprocess
import time
import sys
import tempfile
import unittest
from pathlib import Path

from ops import release_notes as rn
from ops.github import wiki
from ops.tests import gitquiet


def _can_symlink() -> bool:
    """Whether this OS lets the suite create symlinks: Windows refuses without Developer Mode or admin rights."""
    with tempfile.TemporaryDirectory() as d:
        try:
            os.symlink("x", Path(d) / "link")
            return True
        except (OSError, NotImplementedError):
            return False


SYMLINKS = _can_symlink()

RELEASE_SH = Path(__file__).resolve().parents[1] / "release.sh"
CHANGELOG_PY = Path(__file__).resolve().parents[1] / "changelog.py"
RELEASE_NOTES_PY = Path(__file__).resolve().parents[1] / "release_notes.py"


def deploy_yml(paths: list[str]) -> str:
    """A deploy workflow whose push to main watches `paths` (ops/release_notes.py reads on.push.paths, #1605)."""
    return ("name: deploy\n\non:\n  push:\n    branches: [main]\n    paths:\n"
            + "".join(f'      - "{p}"\n' for p in paths) + "  workflow_dispatch:\n")
TRAILER = "\n\nRole: backend-engineer\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
# A fragment ops/changelog.py --check accepts (#478: a title that says what changed, tried / result / decision wording).
FRAGMENT_X = "## X is cached\n\nTried: caching x. Result: one read a cycle. Decision: kept.\n"

# gh stub: logs argv (one JSON line per call) and answers from a JSON state file; `-q` is evaluated with jq.
GH = r'''#!PYTHON
import json, os, re, subprocess, sys
args = sys.argv[1:]
state_path = os.environ["STUB_STATE"]
state = json.load(open(state_path))
with open(os.environ["STUB_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")

def save():
    json.dump(state, open(state_path, "w"))

def emit(data):
    if "-q" in args:
        expr = args[args.index("-q") + 1]
        out = subprocess.run(["jq", "-r", expr], input=json.dumps(data), capture_output=True, text=True, check=True).stdout
        out = "\n".join("" if line == "null" else line for line in out.splitlines())
        print(out)
    else:
        print(json.dumps(data))

def fields(rows):
    keys = args[args.index("--json") + 1].split(",")
    return [{k: r.get(k) for k in keys} for r in rows]

cmd = args[:2]
if cmd == ["pr", "checks"]:
    if state.get("clock_on_checks"):
        state["clock"] = state["clock_on_checks"]; save()
    if "--json" in args:
        emit(fields(state["checks"]))
    else:
        for c in state["checks"]:
            print(c["name"] + "\t" + c["bucket"])
elif cmd == ["pr", "list"]:
    base = args[args.index("--base") + 1] if "--base" in args else ""
    key = "open_release_prs" if base == "main" else "open_back_merge_prs"
    if "--head" in args:
        rows = state.get(key, [])
    elif base == "develop" and "merged" in args:   # the PRs merged since the last release
        rows = state.get("merged_prs", [])
        search = args[args.index("--search") + 1] if "--search" in args else ""
        if search.startswith("merged:>="):          # GitHub's filter, for rows that carry a mergedAt
            since = search[len("merged:>="):]
            rows = [r for r in rows if "mergedAt" not in r or r["mergedAt"] >= since]
    elif base == "main" and "merged" in args:      # the last release PR (its mergedAt starts the next range)
        rows = state.get("release_prs", [])
    else:
        rows = []
    emit(fields(rows) if "--json" in args else rows)
elif cmd == ["run", "list"]:   # deploy.yml runs for the merge sha: a queue of reads, the last one repeats
    reads = state.get("deploy_runs", [])
    state.setdefault("deploy_run_reads", []).append(args[args.index("--commit") + 1]); save()
    row = reads[0] if reads else None
    if len(reads) > 1:
        state["deploy_runs"] = reads[1:]; save()
    emit([row] if row else [])
elif cmd == ["pr", "create"]:
    if args[args.index("--base") + 1] == "develop" and state.get("back_merge_create_fails"):   # GitHub: no commits between
        sys.exit("gh: Validation Failed (HTTP 422)")
    state["next_pr"] = state.get("next_pr", 100) + 1; save()
    print("https://github.com/o/r/pull/%d" % state["next_pr"])
elif cmd == ["pr", "merge"]:
    if "--auto" in args and state.get("auto_merge_fails"):
        sys.exit("GraphQL: Auto merge is not allowed for this repository")
    if "--auto" in args and state.get("auto_merge_fails_times", 0) > 0:   # a transient refusal, then it works (#3638)
        state["auto_merge_fails_times"] -= 1; save()
        sys.exit("gh: Service Unavailable (HTTP 503)")
    state.setdefault("merged", []).append(args[2]); save()
elif args[:1] == ["api"] and any("/commits/" in a and a.endswith("/pulls") for a in args):
    import re
    if state.get("api_fails"):
        sys.exit("gh: Server Error (HTTP 502)")
    path = next(a for a in args if "/commits/" in a)
    sha = path.split("/commits/")[1].split("/")[0]
    subject = subprocess.run(["git", "log", "-1", "--format=%s", sha], capture_output=True, text=True).stdout.strip()
    m = re.match(r"Merge pull request #(\d+) from [^/]+/(.+)$", subject)
    rows = ([{"number": int(m.group(1)), "merge_commit_sha": sha, "base": {"ref": "develop"},
              "head": {"ref": m.group(2)}, "title": "PR " + m.group(1), "labels": []}] if m else [])
    rows = state.get("pulls_override", {}).get(sha, rows)   # a test's own answer for this commit
    state.setdefault("pull_lookups", []).append(sha); save()
    emit(rows)
elif cmd == ["workflow", "run"] and args[2] == "gates.yml":   # a dispatch of the gate (#2059)
    if state.get("dispatch_fails"):
        sys.exit("gh: Server Error (HTTP 502)")
    if state.get("dispatch_flips_gates"):   # the dispatched gate passes: the next `pr checks` read says so
        for c in state["checks"]:
            if c["name"] == "review-gates":
                c["bucket"] = "pass"
        save()
elif cmd == ["repo", "view"]:
    print(state.get("repo", "o/r"))
elif args[:1] == ["api"] and re.search(r"/pulls/\d+$", args[-1]):   # a PR's record: its body (ops/changelog.py
    n = args[-1].rsplit("/", 1)[1]                                   # --stale-prs) and a test's `pr_records` fields
    state.setdefault("body_reads", []).append(n); save()
    # A failed request: gh skips -q and prints the error body on stdout, the message on stderr (gh 2.103).
    if n in state.get("body_fails", []):
        print('{"message":"Server Error","status":"502"}')
        sys.exit("gh: Server Error (HTTP 502)")
    if n in state.get("not_prs", []):   # an issue's number: GitHub has no pulls/<n> for it
        print('{"message":"Not Found","documentation_url":"https://docs.github.com/rest","status":"404"}')
        sys.exit("gh: Not Found (HTTP 404)")
    emit({"number": int(n), "body": state.get("bodies", {}).get(n), **state.get("pr_records", {}).get(n, {})})
elif cmd == ["pr", "comment"]:                                   # prints the new comment's URL, as gh does
    state["comment_count"] = state.get("comment_count", 0) + 1; save()
    print(f"https://github.com/o/r/pull/{args[2]}#issuecomment-{9000 + state['comment_count']}")
elif args[:1] == ["api"] and "PATCH" in args and any("/issues/comments/" in a for a in args):   # edit a comment
    if state.get("edit_fails"):
        sys.exit("gh: Server Error (HTTP 502)")
    path = next(a for a in args if "/issues/comments/" in a)
    body = open(args[args.index("-F") + 1].split("@", 1)[1]).read()
    state.setdefault("comment_edits", []).append({"id": path.rsplit("/", 1)[1], "body": body}); save()
    emit({})
elif cmd == ["pr", "view"]:
    sha = state.get("merge_sha", "")
    emit({"mergeCommit": {"oid": sha} if sha else None, "headRefOid": state.get("head_sha"), "labels": []})
'''

# curl stub: /healthz answers with the state's `healthz` source, or fails like an unreachable host when null. With a
# `liveness` list in the state, call N (from 0: the deploy poll, then the liveness reads) also serves its N-th entry as
# `liveness` (the last one repeats), or fails like an unreachable host where the entry is "down". With
# `healthz_live_from` K, calls before the K-th serve the previous release's source (`0000000`): a slow build.
CURL = r'''#!PYTHON
import json, os, sys
path = os.environ["STUB_STATE"]
state = json.load(open(path))
n = state.get("curl_calls", 0)
state["curl_calls"] = n + 1
json.dump(state, open(path, "w"))
live = state.get("healthz")
if n < state.get("healthz_live_from", 0):
    live = "0000000"
if live is None:
    sys.exit(7)
if live == "MERGE":
    live = state.get("merge_sha", "")[:7]
body = {"ok": True, "source": live}
seq = state.get("liveness")
if seq:
    view = seq[min(n, len(seq) - 1)]
    if view == "down":
        sys.exit(7)
    body["liveness"] = view
print(json.dumps(body))
'''

# date stub: the ET and UTC clock (HHMM) and the ET ISO weekday ("dow", 1=Monday..7=Sunday, `date +%u`; Wednesday by
# default) come from the state; the rest is real. The trading-window guard that read them is gone (user decision
# 2026-10-07): tests pin a clock inside a former window to show a release now goes on there.
DATE = r'''#!PYTHON
import json, os, sys
args = sys.argv[1:]
state = json.load(open(os.environ["STUB_STATE"]))
if args == ["+%H%M"] and os.environ.get("TZ") == "America/New_York":
    print(state["clock"]["et"]); sys.exit(0)
if args == ["+%u"] and os.environ.get("TZ") == "America/New_York":
    print(state["clock"].get("dow", "3")); sys.exit(0)
if args == ["-u", "+%H%M"]:
    print(state["clock"]["utc"]); sys.exit(0)
os.execv("/bin/date", ["date"] + args)
'''

GREEN = [{"name": n, "bucket": "pass"} for n in ("ci", "suites", "service", "ops", "docker", "review-gates")]
OUTSIDE = {"et": "1200", "utc": "1600"}


@unittest.skipUnless(shutil.which("jq") and shutil.which("git") and os.path.exists("/bin/date"),
                     "needs git, jq and /bin/date")
class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="release-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = QA\n\temail = qa@example.invalid\n[init]\n\tdefaultBranch = main\n"
                             "[commit]\n\tgpgsign = false\n" + gitquiet.GITCONFIG)
        self.state_path = self.tmp / "state.json"
        self.log_path = self.tmp / "gh.log"
        self.log_path.write_text("")
        stubs = self.tmp / "bin"
        stubs.mkdir()
        for name, src in (("gh", GH), ("curl", CURL), ("date", DATE)):
            (stubs / name).write_text(src.replace("PYTHON", sys.executable, 1))
        # sleep: no wait, logged.
        (stubs / "sleep").write_text('#!/bin/sh\necho "$*" >> "${STUB_SLEEPS:-/dev/null}"\nexit 0\n')
        (stubs / "node").write_text("#!/bin/sh\nexit 0\n")
        for f in stubs.iterdir():
            f.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_", "GITHUB_"))}
        self.env.update(PATH=f"{stubs}:{os.environ.get('PATH', '/usr/bin:/bin')}", GIT_CONFIG_GLOBAL=str(gitconfig),
                        GIT_CONFIG_NOSYSTEM="1", STUB_STATE=str(self.state_path), STUB_LOG=str(self.log_path),
                        STUB_SLEEPS=str(self.tmp / "sleeps.log"), CHECKS_TIMEOUT="0")
        self.state = {"clock": dict(OUTSIDE), "checks": GREEN, "merge_sha": "abcdef1234567890" * 2 + "abcdef12",
                      "healthz": "MERGE"}

        self.origin = self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "--bare", str(self.origin))
        seed = self.tmp / "seed"
        self.git(self.tmp, "clone", "-q", str(self.origin), str(seed))
        files = {
            ".github/workflows/deploy.yml": deploy_yml(["terminal/**", "lab/**", "!lab/forecasts/**", "tests/**",
                                                        "requirements.txt"]),
            "lab/x.py": "X = 1\n",
            "tests/__init__.py": "",
            "tests/test_ok.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
            "terminal/test_service.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
            "terminal/static/app.js": "export const a = 1;\n",
            "terminal/static/app-test.mjs": "",
            "ops/test_ok.py": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
            "docs/notes.md": "notes\n",
            "ops/review_gates.py": "import sys\nprint('seed gate', sys.argv[1])\n",
            "CHANGELOG.md": "# Changelog\n\n## 2026-09-15: Old entry\n\nOld paragraph.\n",
            "changelog.d/README.md": "How to write a fragment.\n",
        }
        for rel, text in files.items():
            (seed / rel).parent.mkdir(parents=True, exist_ok=True)
            (seed / rel).write_text(text)
        shutil.copy(RELEASE_SH, seed / "ops/release.sh")
        shutil.copy(CHANGELOG_PY, seed / "ops/changelog.py")
        shutil.copy(RELEASE_NOTES_PY, seed / "ops/release_notes.py")
        shutil.copy(RELEASE_SH.parent / "python_version.sh", seed / "ops/python_version.sh")
        shutil.copy(RELEASE_SH.parent / "desk_python.sh", seed / "ops/desk_python.sh")
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "seed" + TRAILER)
        self.git(seed, "push", "-q", "origin", "HEAD:main", "HEAD:develop")
        self.seed = seed
        self.work = self.tmp / "work"
        self.git(self.tmp, "clone", "-q", "-b", "develop", str(self.origin), str(self.work))
        (self.work / ".venv/bin").mkdir(parents=True)
        (self.work / ".venv/bin/python").symlink_to(sys.executable)

    # -- helpers ---------------------------------------------------------------------------------------------
    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=getattr(self, "env", None), check=True,
                              capture_output=True, text=True).stdout.strip()

    def develop_change(self, rel="lab/x.py", text="X = 2\n", direct=False):
        """A change on develop: merged through a PR (numbered from 900), or pushed directly with direct=True."""
        if not direct:
            self.next_pr = getattr(self, "next_pr", 899) + 1
            return self.merged_pr_on_develop(self.next_pr, f"change/{self.next_pr}", rel, text)
        self.git(self.seed, "checkout", "-q", "develop") if self.git(self.seed, "branch", "--list", "develop") \
            else self.git(self.seed, "checkout", "-q", "-b", "develop", "origin/develop")
        (self.seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.seed / rel).write_text(text)
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", f"Change {rel}" + TRAILER)
        self.git(self.seed, "push", "-q", "origin", "HEAD:develop")
        self.git(self.work, "pull", "-q", "--ff-only")

    def main_marker(self, n):
        self.git(self.seed, "checkout", "-q", "main") if self.git(self.seed, "branch", "--list", "main") \
            else self.git(self.seed, "checkout", "-q", "-b", "main", "origin/main")
        self.git(self.seed, "pull", "-q", "--ff-only", "origin", "main")
        stamp = subprocess.run(["/bin/date", "-u", "+%Y-%m-%d %H:%M"], capture_output=True, text=True).stdout.strip()
        for i in range(n):
            self.git(self.seed, "commit", "-q", "--allow-empty", "-m", f"release: {stamp} (earlier {i})")
        self.git(self.seed, "push", "-q", "origin", "HEAD:main")

    def main_gate(self, fail_for=()):
        """Put a stand-in ops/review_gates.py on main: it fails for the PR numbers in `fail_for`."""
        self.git(self.seed, "checkout", "-q", "main") if self.git(self.seed, "branch", "--list", "main") \
            else self.git(self.seed, "checkout", "-q", "-b", "main", "origin/main")
        self.git(self.seed, "pull", "-q", "--ff-only", "origin", "main")
        (self.seed / "ops/review_gates.py").write_text(
            "import sys\nprint('main gate', sys.argv[1])\nsys.exit(1 if sys.argv[1] in %r else 0)\n"
            % [str(n) for n in fail_for])
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", "gate on main" + TRAILER)
        self.git(self.seed, "push", "-q", "origin", "HEAD:main")

    def drop_main_gate(self):
        self.git(self.seed, "checkout", "-q", "main") if self.git(self.seed, "branch", "--list", "main") \
            else self.git(self.seed, "checkout", "-q", "-b", "main", "origin/main")
        self.git(self.seed, "pull", "-q", "--ff-only", "origin", "main")
        self.git(self.seed, "rm", "-q", "ops/review_gates.py")
        self.git(self.seed, "commit", "-q", "-m", "no gate on main yet" + TRAILER)
        self.git(self.seed, "push", "-q", "origin", "HEAD:main")

    def run_release(self, *args):
        self.state_path.write_text(json.dumps(self.state))
        self.main_before = self.git(self.origin, "rev-parse", "main")
        r = subprocess.run(["bash", "ops/release.sh", *args], cwd=self.work, env=self.env, capture_output=True,
                           text=True, timeout=120)
        self.out = r.stdout + r.stderr
        return r.returncode

    def state_now(self):
        return json.loads(self.state_path.read_text())

    def gh_calls(self, *prefix):
        calls = [json.loads(line) for line in self.log_path.read_text().splitlines() if line]
        return [c for c in calls if c[:len(prefix)] == list(prefix)]

    def comments(self):
        return [c[c.index("--body") + 1] for c in self.gh_calls("pr", "comment") if "--body" in c]

    def origin_branches(self):
        return set(self.git(self.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def assert_main_untouched(self):
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), self.main_before,
                         "release.sh must never push main: main changes only by merging the release PR")

    # -- spacing (ADR 0021) ------------------------------------------------------------------------------------
    def release_merge_on_main(self, minutes_ago):
        self.env["RELEASE_GAP_MINUTES"] = "180"  # the default is 0 (ship as soon as ready); these tests set a gap
        """A release merge on main's first-parent line, `minutes_ago` minutes old."""
        self.git(self.seed, "checkout", "-q", "main") if self.git(self.seed, "branch", "--list", "main") \
            else self.git(self.seed, "checkout", "-q", "-b", "main", "origin/main")
        self.git(self.seed, "pull", "-q", "--ff-only", "origin", "main")
        when = f"@{int(time.time()) - minutes_ago * 60} +0000"
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "Release 2026-10-20 08:00 (#90)" + TRAILER],
                       cwd=self.seed, env={**self.env, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when},
                       check=True, capture_output=True)
        self.git(self.seed, "push", "-q", "origin", "HEAD:main")

    def test_a_release_soon_after_the_last_one_is_deferred(self):
        self.release_merge_on_main(30)
        self.develop_change()
        self.assertEqual(self.run_release(), 4, self.out)
        self.assertIn("RELEASE DEFERRED: the last release merged 30 min ago", self.out)
        self.assertIn("at least 180 min apart", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())
        self.assertEqual(self.gh_calls("pr", "create"), [])

    def test_no_gap_by_default_a_release_ships_right_after_the_last(self):
        self.release_merge_on_main(30)
        del self.env["RELEASE_GAP_MINUTES"]
        self.develop_change()
        self.run_release()
        self.assertNotIn("RELEASE DEFERRED", self.out)

    def test_urgent_ships_inside_the_gap_and_records_its_reason(self):
        self.release_merge_on_main(30)
        self.develop_change()
        self.assertEqual(self.run_release("--urgent"), 2, self.out)   # the reason is required
        self.assertIn("need --reason", self.out)
        self.assertEqual(self.run_release("--urgent", "--reason", "fix the stuck crypto session"), 0, self.out)
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "102"])
        notes = next(f for f in self.git(self.origin, "diff", "--name-only", "release/candidate^",
                                         "release/candidate").split() if f.startswith("docs/releases/"))
        self.assertIn("**Overrides: urgent.** Reason: fix the stuck crypto session",
                      self.git(self.origin, "show", "release/candidate:" + notes))

    def test_a_release_after_the_gap_goes_ahead(self):
        self.release_merge_on_main(181)
        self.develop_change()
        self.assertEqual(self.run_release(), 0, self.out)
        self.env["RELEASE_GAP_MINUTES"] = "x"
        self.assertEqual(self.run_release(), 2, self.out)
        self.assertIn("RELEASE_GAP_MINUTES must be a whole number", self.out)

    # -- happy path ------------------------------------------------------------------------------------------
    def test_release_goes_through_the_pr_and_never_pushes_main(self):
        self.develop_change()
        rc = self.run_release()
        self.assertEqual(rc, 0, self.out)
        self.assert_main_untouched()
        self.assertIn("release/candidate", self.origin_branches())
        # The candidate is develop + one marker commit touching only the changelog, the marker and the notes.
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        self.assertEqual(self.git(self.origin, "rev-parse", f"{tip}^"), self.git(self.origin, "rev-parse", "develop"))
        changed = self.git(self.origin, "diff", "--name-only", f"{tip}^", tip).split()
        self.assertEqual(len(changed), 3, changed)
        self.assertEqual(changed[0], "CHANGELOG.md")
        self.assertTrue(changed[1].startswith("docs/releases/") and changed[1].endswith(".md"), changed)
        self.assertEqual(changed[2], "terminal/RELEASE")
        msg = self.git(self.origin, "log", "-1", "--format=%B", tip)
        self.assertTrue(msg.startswith("release: "))
        self.assertIn("Role: devops-engineer", msg.strip().split("\n\n")[-1])
        # PR flow: create -> checks -> merge (merge commit) -> healthz -> comment -> back-merge PR -> merge.
        creates = self.gh_calls("pr", "create")
        self.assertEqual([c[c.index("--base") + 1] for c in creates], ["main", "develop"])
        self.assertIn("release", creates[0])
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "102"])
        self.assertTrue(all("--merge" in c for c in self.gh_calls("pr", "merge")))
        self.assertTrue(any(b.startswith("Live: /healthz reports `abcdef1`") for b in self.comments()), self.comments())

    # -- the wiki's Changes page and the live issues (#2047) -------------------------------------------------------
    def test_the_release_commit_regenerates_the_wiki_changes_page(self):
        self.develop_change("ops/github/wiki.py", (RELEASE_SH.parent / "github" / "wiki.py").read_text(encoding="utf-8"))   # #900
        self.develop_change()                                                                           # #901
        rc = self.run_release()
        self.assertEqual(rc, 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        self.assertIn("docs/wiki/Changes.md", self.git(self.origin, "diff", "--name-only", f"{tip}^", tip).split())
        page = self.git(self.origin, "show", f"{tip}:docs/wiki/Changes.md")
        self.assertIn("## Releases, newest first", page)
        self.assertIn("- #901 PR 901 (backend-engineer)", page)

    def test_without_ops_wiki_the_release_commit_is_unchanged(self):
        self.develop_change()
        self.assertEqual(self.run_release(), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        self.assertNotIn("docs/wiki/Changes.md", self.git(self.origin, "diff", "--name-only", f"{tip}^", tip))

    def test_each_issue_a_released_pr_closes_is_told_once_that_it_is_live(self):
        self.develop_change("ops/github/issue_closure.py", (RELEASE_SH.parent / "github" / "issue_closure.py").read_text(encoding="utf-8"))
        self.develop_change()                                                                           # #901
        self.state["bodies"] = {"901": "Fixes a thing.\n\nCloses #55"}
        self.assertEqual(self.run_release(), 0, self.out)
        posts = [c for c in self.gh_calls("api") if "POST" in c and c[-1].endswith("/issues/55/comments")]
        self.assertEqual(len(posts), 1, self.out)
        self.assertTrue(any(a.startswith("body=Live in production: release #101 (abcdef1), ") for a in posts[0]), posts)
        self.assertFalse([c for c in self.gh_calls("api") if "POST" in c and "/issues/" in c[-1]
                          and not c[-1].endswith("/issues/55/comments")])

    def test_open_release_pr_is_reused(self):
        self.develop_change()
        self.state["open_release_prs"] = [{"number": 7}]
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual([c[c.index("--base") + 1] for c in self.gh_calls("pr", "create")], ["develop"])
        self.assertEqual(self.gh_calls("pr", "edit")[0][:3], ["pr", "edit", "7"])
        self.assertEqual(self.gh_calls("pr", "merge")[0][2], "7")

    def test_a_back_merge_that_already_landed_is_not_an_error(self):
        # Release #1107: an earlier back-merge's auto-merge landed main into develop first; GitHub refused a new PR (422).
        # In this harness develop always carries main (the fake merge never moves main), as develop did then.
        self.develop_change()
        self.state["back_merge_create_fails"] = True
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("develop already carries main", self.out)
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101"])   # no back-merge merge call
        self.assertTrue(any(b.startswith("Live: /healthz reports") for b in self.comments()))

    def test_open_back_merge_pr_is_reused(self):
        self.develop_change()
        self.state["open_back_merge_prs"] = [{"number": 9}]
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual([c[c.index("--base") + 1] for c in self.gh_calls("pr", "create")], ["main"])
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "9"])

    def test_release_merge_is_pinned_to_the_gated_commit(self):
        self.develop_change()
        self.assertEqual(self.run_release(), 0, self.out)
        merge = self.gh_calls("pr", "merge")[0]
        self.assertEqual(merge[merge.index("--match-head-commit") + 1],
                         self.git(self.origin, "rev-parse", "release/candidate"))

    # -- nothing to ship -------------------------------------------------------------------------------------
    def test_nothing_to_release(self):
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("nothing to release", self.out)
        self.assertEqual(self.gh_calls("pr"), [])
        self.assertNotIn("release/candidate", self.origin_branches())

    def test_docs_only_is_not_deployable_unless_forced(self):
        self.develop_change("docs/notes.md", "more notes\n")
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("nothing deployable", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())
        self.assertEqual(self.run_release("--force-empty", "--reason", "ship the ops docs"), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        # The forced release still carries the terminal/ marker, so deploy.yml's paths see it.
        self.assertIn("terminal/RELEASE", self.git(self.origin, "diff", "--name-only", "main", tip).split())
        create = self.gh_calls("pr", "create")[0]
        self.assertEqual(create[create.index("--base") + 1], "main")
        self.assertIn("**Overrides: empty.** Reason: ship the ops docs",
                      Path(create[create.index("--body-file") + 1]).read_text())

    def test_forecast_files_alone_are_not_deployable(self):
        # #44: production does not deploy lab/forecasts/** ("!" in deploy.yml's paths); the bot reads them at runtime, so a
        # release carrying only those files would only restart it. The same diff with code in it deploys.
        self.develop_change("lab/forecasts/forecasts.json", "[]\n")
        self.develop_change("lab/forecasts/PLAYBOOK.md", "playbook\n")
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("nothing deployable", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())
        self.develop_change("lab/predmarkets/forecast_feed.py", "FEED = 1\n")
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertNotIn("nothing deployable", self.out)

    def test_dirty_tree_refuses(self):
        self.develop_change()
        (self.work / "lab/x.py").write_text("X = 3\n")
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertIn("not clean", self.out)

    # -- dry run ---------------------------------------------------------------------------------------------
    def test_dry_run_pushes_and_opens_nothing(self):
        self.develop_change()
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #900", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())
        self.assert_main_untouched()
        self.assertEqual(self.gh_calls("pr"), [])   # PRs come from the released commits, not from `gh pr list`
        self.assertEqual(len([c for c in self.gh_calls("api") if any("/commits/" in a for a in c)]), 1)
        # the stale-status check (#478) reads the PR body, once
        self.assertEqual(self.state_after()["body_reads"], ["900"])
        self.assertEqual(self.git(self.work, "rev-parse", "--abbrev-ref", "HEAD"), "develop")

    def test_a_fresh_clone_without_a_venv_releases_with_the_desk_venv(self):
        # #3626: release #3622 died at its first Python call in a fresh WSL clone; ~/.venvs/desk is the next candidate.
        shutil.rmtree(self.work / ".venv")
        home = self.tmp / "home"
        (home / ".venvs/desk/bin").mkdir(parents=True)
        (home / ".venvs/desk/bin/python").symlink_to(sys.executable)
        self.env.update(HOME=str(home))
        self.env.pop("DESK_PYTHON", None)
        self.develop_change()
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #900", self.out)

    def test_with_no_linux_python_it_stops_in_one_line_before_any_push(self):
        shutil.rmtree(self.work / ".venv")
        self.env.update(HOME=str(self.tmp / "empty-home"))
        self.env.pop("DESK_PYTHON", None)
        self.develop_change()
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(len(self.out.strip().splitlines()), 1, self.out)
        self.assertIn("release: no Linux Python found", self.out)
        self.assertIn(".venvs/desk/bin/python", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())
        self.assert_main_untouched()
        self.assertEqual(self.gh_calls("pr"), [])

    # -- no trading-window guard (user decision 2026-10-07: releases run at any time) ----------------------------
    # Each clock below sat inside a former blocked window (or on its boundary): the US open 09:40-10:20 ET, the early
    # close 12:15-13:05 ET and the close 15:15-16:05 ET on weekdays, and the crypto window 23:50-00:25 UTC every day.
    FORMER_WINDOWS = ({"et": "0940", "utc": "1340"}, {"et": "1000", "utc": "1400", "dow": "1"},
                      {"et": "1020", "utc": "1420"}, {"et": "1215", "utc": "1615"}, {"et": "1240", "utc": "1640"},
                      {"et": "1305", "utc": "1705"}, {"et": "1515", "utc": "1915"}, {"et": "1545", "utc": "1945"},
                      {"et": "1605", "utc": "2005"}, {"et": "1950", "utc": "2350", "dow": "7"},
                      {"et": "2010", "utc": "0010"}, {"et": "2025", "utc": "0025", "dow": "6"})

    def test_a_former_window_no_longer_stops_the_start(self):
        # A dirty tree stops the run at its first check (exit 1); the window guard used to stop it earlier (exit 4).
        (self.work / "lab/x.py").write_text("dirty\n")
        for clock in self.FORMER_WINDOWS:
            with self.subTest(clock=clock):
                self.state["clock"] = clock
                self.assertEqual(self.run_release(), 1, f"{clock}: {self.out}")
                self.assertIn("working tree not clean", self.out)
                self.assertNotIn("trading-session window", self.out)
        self.assertEqual(self.gh_calls(), [])

    def test_a_release_inside_a_former_window_ships(self):
        self.develop_change()
        self.state["clock"] = {"et": "1545", "utc": "1945"}             # inside the US close session's former window
        self.assertEqual(self.run_release(), 0, self.out)
        self.assert_main_untouched()
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "102"])
        self.assertTrue(any(b.startswith("Live: /healthz reports `abcdef1`") for b in self.comments()), self.comments())

    def test_a_former_window_opening_while_checks_run_does_not_stop_the_merge(self):
        # Started at 23:40 UTC; by the time the release PR's checks are green it is 23:51 UTC, the former crypto lead.
        self.develop_change()
        self.state["clock"] = {"et": "1940", "utc": "2340"}
        self.state["clock_on_checks"] = {"et": "1951", "utc": "2351"}
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual(self.gh_calls("pr", "merge")[0][2], "101")
        self.assertFalse(any(b.startswith("Release paused") for b in self.comments()), self.comments())

    def test_force_window_is_an_accepted_no_op(self):
        # Old invocations keep working: --force-window needs no reason, records no override and changes nothing.
        (self.work / "lab/x.py").write_text("dirty\n")
        self.assertEqual(self.run_release("--force-window"), 1, self.out)   # not 2: no --reason needed
        self.assertIn("working tree not clean", self.out)
        (self.work / "lab/x.py").write_text("X = 1\n")
        self.develop_change()
        self.state["clock"] = {"et": "1545", "utc": "1945"}
        self.assertEqual(self.run_release("--force-window", "--reason", "hotfix #99"), 0, self.out)
        create = self.gh_calls("pr", "create")[0]
        body = Path(create[create.index("--body-file") + 1]).read_text()
        self.assertNotIn("Overrides", body)
        self.assertNotIn("hotfix #99", body)
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "102"])

    # -- checks ----------------------------------------------------------------------------------------------
    def test_red_checks_halt_the_release_without_merging(self):
        self.develop_change()
        self.state["checks"] = [{"name": "ci", "bucket": "fail"}, {"name": "review-gates", "bucket": "pass"}]
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])
        self.assertTrue(any("Release halted" in b for b in self.comments()))

    def test_a_job_skipped_by_ci_path_filters_does_not_halt_the_release(self):
        # #1554: a frontend-only release skips the service job; ci (which needs it) still passes, so the merge goes on.
        self.develop_change()
        self.state["checks"] = [c for c in GREEN if c["name"] != "service"] + [{"name": "service", "bucket": "skipping"}]
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual(len(self.gh_calls("pr", "merge")), 2)  # the release PR, then the back-merge
        # ci not green: the same skipped job holds the release
        self.log_path.write_text("")
        self.state["checks"] = [c for c in GREEN if c["name"] not in ("service", "ci")] + [
            {"name": "service", "bucket": "skipping"}, {"name": "ci", "bucket": "pending"}]
        self.assertNotEqual(self.run_release(), 0, self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])

    PENDING_GATE = [c for c in GREEN if c["name"] != "review-gates"] + [{"name": "review-gates", "bucket": "pending"}]

    def gate_dispatches(self):
        return [c for c in self.gh_calls("workflow", "run") if c[2] == "gates.yml"]

    def test_a_gate_still_pending_after_ci_passed_is_dispatched_once_and_the_release_goes_on(self):
        # #2059: gates.yml posts "waiting for ci" and judges again when ci completes; when that run is lost, the
        # release dispatches the gate on main once (never a run re-run, which cancels the queued evaluation).
        self.develop_change()
        self.env["GATE_DISPATCH_AFTER"] = "0"
        self.state["checks"] = self.PENDING_GATE
        self.state["dispatch_flips_gates"] = True
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual(self.gate_dispatches(), [["workflow", "run", "gates.yml", "--ref", "main", "-f", "pr=101"]])
        self.assertEqual([c for c in self.gh_calls("api") if c[-1].endswith("/rerun")], [])
        self.assertEqual(self.gh_calls("pr", "merge")[0][2], "101")
        self.assertIn("dispatched the gate on main once", self.out)

    def test_a_gate_dispatch_happens_at_most_once_and_the_wait_still_times_out(self):
        self.develop_change()
        self.env["GATE_DISPATCH_AFTER"] = "0"
        self.state["checks"] = self.PENDING_GATE   # the dispatched gate never reports
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(len(self.gate_dispatches()), 1)
        self.assertIn("required checks not finished after 0s: review-gates(pending)", self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])

    def test_a_failed_gate_dispatch_is_reported_and_left_to_the_sweep(self):
        self.develop_change()
        self.env["GATE_DISPATCH_AFTER"] = "0"
        self.state["checks"] = self.PENDING_GATE
        self.state["dispatch_fails"] = True
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(len(self.gate_dispatches()), 1)
        self.assertIn("the gate dispatch failed: waiting for gates-sweep", self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])

    def test_the_gate_is_not_dispatched_before_ci_passed_or_before_the_grace(self):
        self.develop_change()
        self.env["GATE_DISPATCH_AFTER"] = "0"
        self.state["checks"] = [c for c in self.PENDING_GATE if c["name"] != "ci"] + [{"name": "ci", "bucket": "pending"}]
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(self.gate_dispatches(), [])
        self.log_path.write_text("")
        self.env["GATE_DISPATCH_AFTER"] = "300"   # ci passed, but the completion run still has time to judge
        self.state["checks"] = self.PENDING_GATE
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(self.gate_dispatches(), [])

    def test_a_release_pr_claimed_by_another_run_stops_this_one_before_the_push(self):
        # Release #1148 (2026-10-21): a second ops/release.sh started two minutes after the first and force-pushed its
        # own candidate under it; both halted. The claim line in the PR body now stops the second run.
        self.develop_change()
        self.state["open_release_prs"] = [{"number": 7}]
        claimed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 120))
        self.state["bodies"] = {"7": "Notes.\n\nClaimed by a release run at %s. One run at a time." % claimed}
        self.assertEqual(self.run_release(), 5, self.out)
        self.assertIn("release PR #7 is held by a release run that claimed it at %s (2 min ago)" % claimed, self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])
        self.assertEqual(self.comments(), [])
        self.assertNotIn("release/candidate", self.git(self.origin, "branch", "--list", "release/candidate"))

    def test_an_expired_claim_on_the_release_pr_is_taken_over(self):
        self.develop_change()
        self.state["open_release_prs"] = [{"number": 7}]
        claimed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 4000))   # past CLAIM_TTL
        self.state["bodies"] = {"7": "Notes.\n\nClaimed by a release run at %s. One run at a time." % claimed}
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual(self.gh_calls("pr", "merge")[0][2], "7")
        self.assertIn("reusing release PR #7", self.out)

    def test_the_release_pr_body_claims_the_run_and_a_halt_releases_the_claim(self):
        self.develop_change()
        self.state["checks"] = [{"name": "ci", "bucket": "fail"}, {"name": "review-gates", "bucket": "pass"}]
        self.assertEqual(self.run_release(), 1, self.out)
        bodies = [Path(c[c.index("--body-file") + 1]).read_text() for c in self.gh_calls("pr", "edit") if "--body-file" in c]
        self.assertTrue(bodies and "Released: the run that claimed this PR halted at " in bodies[-1], bodies)
        self.assertNotIn("Claimed by a release run at", bodies[-1])
        created = [c for c in self.gh_calls("pr", "create") if "--base" in c and c[c.index("--base") + 1] == "main"]
        self.assertTrue(created, self.gh_calls("pr", "create"))

    def test_a_candidate_re_pushed_by_another_run_stops_this_run_without_a_comment(self):
        # The run whose candidate was replaced under it leaves the PR to the run that pushed the new head.
        self.develop_change()
        self.state["head_sha"] = "e" * 40
        self.assertEqual(self.run_release(), 5, self.out)
        self.assertIn("another release run re-pushed the candidate and owns the PR now", self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])
        self.assertEqual(self.comments(), [])

    def test_a_red_review_gates_is_not_dispatched(self):
        self.develop_change()
        self.env["GATE_DISPATCH_AFTER"] = "0"
        self.state["checks"] = [c for c in GREEN if c["name"] != "review-gates"] + [{"name": "review-gates", "bucket": "fail"}]
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(self.gate_dispatches(), [])
        self.assertEqual(self.gh_calls("pr", "merge"), [])
        self.assertIn("required checks not green: review-gates", self.out)

    def test_pending_checks_time_out_without_merging(self):
        self.develop_change()
        self.state["checks"] = [{"name": "ci", "bucket": "pending"}, {"name": "review-gates", "bucket": "pass"}]
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])

    def test_merge_waits_for_ci_by_name(self):
        # Right after the PR opens, `review-gates` and a skipped job (claude.yml `respond`) or the Dependabot config
        # check can be reported before `ci` is queued: two checks, none pending, none red.
        self.develop_change()
        self.state["checks"] = [{"name": "review-gates", "bucket": "pass"}, {"name": "respond", "bucket": "skipping"}]
        self.run_release()
        self.assertEqual(self.gh_calls("pr", "merge"), [], "merged into main without a ci result")

    def test_the_four_ci_jobs_are_required_by_name(self):
        # QA on #128 (D1): `ci` appears only once its jobs finish; each job is waited for by name. A skipped job passes
        # only once ci passed (#1554 path filters), so here, with ci not reported, skipping still holds the release.
        self.develop_change()
        for job in ("suites", "service", "ops", "docker"):
            self.log_path.write_text("")
            for bucket in (None, "pending", "fail", "skipping"):
                rest = [c for c in GREEN if c["name"] not in (job, "ci")]
                self.state["checks"] = rest + ([{"name": job, "bucket": bucket}] if bucket else [])
                self.assertNotEqual(self.run_release(), 0, f"{job} {bucket}: {self.out}")
                self.assertEqual(self.gh_calls("pr", "merge"), [], f"{job} {bucket}")

    # -- /healthz --------------------------------------------------------------------------------------------
    def test_deploy_not_live_is_reported_and_skips_the_back_merge(self):
        self.develop_change()
        self.state["healthz"] = "0000000"
        self.assertEqual(self.run_release(), 2, self.out)
        self.assertTrue(any(b.startswith("DEPLOY NOT LIVE") for b in self.comments()))
        self.assertEqual([c[c.index("--base") + 1] for c in self.gh_calls("pr", "create")], ["main"])
        self.assertEqual(self.gh_calls("workflow"), [])     # no dispatch for a release that is not live

    # -- the live wait: DEPLOY_WAIT (deploy review 2026-10-09-1720, next change 4) ------------------------------
    # 13 of the 14 releases #717..#811 went live 62 to 582 s after the merge (their Live: comments); #785 was reported
    # not live when the old 600 s (40 polls of 15 s) ran out, and went live without any action. The wait is 1200 s.
    def polls(self):
        return self.sleeps().count("15")   # the /healthz poll's sleeps (CHECKS_TIMEOUT=0: wait_checks never sleeps)

    def curl_calls(self):
        return json.loads(self.state_path.read_text()).get("curl_calls", 0)

    def test_the_wait_is_deploy_wait_long_and_a_deploy_never_live_still_exits_2_saying_20_min(self):
        self.develop_change()
        self.state["healthz"] = "0000000"
        self.assertEqual(self.run_release(), 2, self.out)
        self.assertEqual((self.polls(), self.curl_calls()), (80, 80))   # 80 polls x 15 s = DEPLOY_WAIT 1200 s
        (comment,) = [b for b in self.comments() if b.startswith("DEPLOY NOT LIVE")]
        self.assertTrue(comment.startswith(
            "DEPLOY NOT LIVE after 20 min: /healthz source is `0000000`, expected `abcdef1`."), comment)
        self.assertIn("DEPLOY NOT LIVE after 20 min: /healthz source is `0000000`", self.out)
        self.assertNotIn("10 min", self.out + "\n".join(self.comments()))
        self.assertFalse(any(b.startswith("Live:") for b in self.comments()))
        self.assertEqual([c[c.index("--base") + 1] for c in self.gh_calls("pr", "create")], ["main"])  # no back-merge
        self.assertEqual(self.gh_calls("workflow"), [])
        self.assertNotIn("180", self.sleeps())   # and no advisory liveness wait

    def test_a_deploy_that_goes_live_at_700_s_is_reported_live_not_not_live(self):
        # /healthz serves the previous release until 700 s; polls run at 0, 15, ... s, so the 48th (705 s) sees the
        # merge. The old 600 s wait gave up after its 40th poll (585 s) and exited 2 on this deploy.
        self.develop_change()
        self.state["healthz_live_from"] = 47
        self.state["liveness"] = [self.LIVE]
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual(self.polls(), 47)
        self.assertGreater(self.polls() * 15, 600)
        self.assertFalse(any(b.startswith("DEPLOY NOT LIVE") for b in self.comments()), self.comments())
        self.assertRegex(self.live_comment(),
                         r"^Live: /healthz reports `abcdef1` \d+s after the merge \(\d\d:\d\d UTC\)\. ")
        self.assertIn("Liveness (advisory, not a gate): `live`", self.live_comment())
        self.assertIn("live abcdef1", self.out)
        self.assertEqual(self.gh_calls("workflow", "run"), [])          # deploy.yml is the deployment record
        self.assertEqual([c[c.index("--base") + 1] for c in self.gh_calls("pr", "create")], ["main", "develop"])
        self.assertNotIn("180", self.sleeps())   # live at once: no second liveness read

    def test_deploy_wait_is_overridable_and_its_text_follows_it(self):
        for wait, polls, text in (("300", 20, "5 min"), ("90", 6, "90 s"), ("100", 7, "100 s")):
            with self.subTest(wait=wait):
                self.setUp()
                self.develop_change()
                self.state["healthz"] = "0000000"
                self.env["DEPLOY_WAIT"] = wait
                self.assertEqual(self.run_release(), 2, self.out)
                self.assertEqual(self.polls(), polls)
                self.assertTrue(any(b.startswith(f"DEPLOY NOT LIVE after {text}: ") for b in self.comments()),
                                self.comments())

    def test_a_malformed_deploy_wait_is_refused_before_anything_happens(self):
        self.develop_change()
        for wait in ("abc", "0", "0600", "-5", "20m", "1 200"):
            with self.subTest(wait=wait):
                self.env["DEPLOY_WAIT"] = wait
                self.assertEqual(self.run_release(), 2, self.out)
                self.assertIn("DEPLOY_WAIT must be a whole number of seconds", self.out)
                self.assertEqual(self.gh_calls(), [])   # not one gh call
                self.assertNotIn("release/candidate", self.origin_branches())

    # -- liveness once live: advisory only (deploy review 2026-10-09-1406; user decision OWNER245-247) ----------
    LIVE = {"status": "live", "reason": None, "basis": [{"job": "trader", "status": "fresh"}, {"job": "account", "status": "fresh"}]}
    # 13:51Z on 2026-10-09 as terminal/service.py liveness serves it: each failed job's error class and kind from a fixed
    # vocabulary, never its text (#538), so nothing here can quote an error's text either.
    TRADER_ERROR = "error class URLError, kind tls_handshake_timeout"
    STALLED = {"status": "stalled",
               "reason": f"Strategy trader: last run failed at 13:51 UTC, no good run since the restart ({TRADER_ERROR}); "
                         "Alpaca strategy account: last run failed at 13:51 UTC, last good run 13:50 UTC "
                         "(error class TimeoutError, kind timeout)",
               "basis": [{"job": "trader", "status": "error", "error": {"class": "URLError", "kind": "tls_handshake_timeout"}},
                         {"job": "account", "status": "error", "error": {"class": "TimeoutError", "kind": "timeout"}}]}

    def sleeps(self):
        path = self.tmp / "sleeps.log"
        return path.read_text().split() if path.exists() else []

    def live_comment(self):
        found = [b for b in self.comments() if b.startswith("Live: /healthz reports `abcdef1`")]
        self.assertEqual(len(found), 1, self.comments())
        return found[0]

    def assert_released_as_usual(self, rc):
        self.assertEqual(rc, 0, self.out)
        self.assertIn("live abcdef1", self.out.splitlines())
        self.assertEqual([c[c.index("--base") + 1] for c in self.gh_calls("pr", "create")], ["main", "develop"])
        self.assertEqual(self.gh_calls("workflow", "run"), [])  # deploy.yml is the deployment record
        self.assertIn("back-merge #102 set to auto-merge", self.out)

    def test_a_live_bot_is_read_once_and_quoted_in_the_live_comment(self):
        self.develop_change()
        self.state["liveness"] = [self.LIVE]
        self.assert_released_as_usual(self.run_release())
        self.assertIn("\n\nLiveness (advisory, not a gate): `live`\n\n", self.live_comment())
        self.assertIn("liveness (advisory): live", self.out.splitlines())
        self.assertEqual(self.sleeps(), [])  # no advisory wait

    def test_a_stalled_bot_is_read_once_and_quoted_in_the_one_comment(self):
        # 13:51Z on 2026-10-09: /healthz reported the release while the trader's first runs failed on a TLS timeout.
        # Since 2026-11-09 there is no second read 180 s later in its own comment: the release posts one comment.
        self.develop_change()
        self.state["liveness"] = [self.STALLED]
        self.assert_released_as_usual(self.run_release())
        self.assertEqual(self.sleeps(), [])
        comment = self.live_comment()
        self.assertIn(f"Liveness (advisory, not a gate): `stalled: {self.STALLED['reason']}`\n\n", comment)
        self.assertEqual(comment.count(self.TRADER_ERROR), 1)  # the reason quotes the class and kind: not repeated from the basis
        self.assertEqual(comment.count("error class TimeoutError, kind timeout"), 1)
        self.assertIn(f"liveness (advisory): stalled: {self.STALLED['reason']}", self.out.splitlines())

    SMOKE = "\n\nLive smoke check (`ops/live_smoke.sh`, six pages at 1440 and 375 px with live data): "

    def edits(self):
        return self.state_after().get("comment_edits", [])

    def test_a_release_posts_one_comment_and_edits_the_smoke_result_into_it(self):
        # Before 2026-11-09 a release posted Live:, the live smoke check and the second liveness read as three comments.
        # The Live: comment goes out as soon as /healthz confirms the merge (an interrupted run keeps its record), and
        # the smoke result is edited into that same comment, which notifies nobody.
        self.develop_change()
        self.state["liveness"] = [self.STALLED]
        self.assert_released_as_usual(self.run_release())
        self.assertEqual(len(self.comments()), 1, self.comments())
        self.assertIn(self.SMOKE + "running after the back-merge; this comment is edited with the result",
                      self.live_comment())
        edits = self.edits()
        self.assertEqual([e["id"] for e in edits], ["9001"], edits)          # the Live: comment, once
        final = edits[0]["body"]
        self.assertTrue(final.startswith("Live: /healthz reports `abcdef1`"), final)
        self.assertIn(f"Liveness (advisory, not a gate): `stalled: {self.STALLED['reason']}`", final)
        self.assertIn(self.SMOKE + "could not run (render the pages by hand)", final)   # the seed has no live_smoke.sh
        self.assertIn("\n```\n", final)                                     # a smoke run that did not pass shows its tail
        self.assertIn("\n\nRole: ", final)
        lines = self.out.splitlines()
        released = next(i for i, x in enumerate(lines) if x.startswith("released #101 (abcdef1); back-merge #102"))
        self.assertLess(lines.index("live abcdef1"), released)   # the back-merge comes first

    def test_a_failed_edit_posts_a_smoke_result_that_did_not_pass_separately(self):
        # The edit can fail (an API error); a smoke result that is not a pass must still reach the PR.
        self.develop_change()
        self.state["edit_fails"] = True
        self.assert_released_as_usual(self.run_release())
        self.assertEqual(self.edits(), [])
        self.assertEqual(len(self.comments()), 2, self.comments())   # the smoke check could not run: worth saying
        self.assertTrue(self.comments()[0].startswith("Live: /healthz reports `abcdef1`"))
        self.assertTrue(self.comments()[1].startswith("Live smoke check (`ops/live_smoke.sh`): could not run"))

    def test_liveness_never_changes_the_outcome(self):
        # Stalled on both reads, then unreadable, then a body without liveness (an older deploy): the release goes on
        # exactly as before, exit 0, back-merge included; nothing is retried.
        cases = {
            "stalled twice": ([self.STALLED], f"stalled: {self.STALLED['reason']}"),
            "unreachable": ([self.LIVE, "down"], "unread: /healthz unreachable"),  # served for the deploy poll only
            "no liveness": (None, "unread: no liveness in /healthz"),
        }
        for name, (seq, first) in cases.items():
            with self.subTest(name):
                self.setUp()  # a fresh origin, state and stub logs for each case
                self.__dict__.pop("next_pr", None)
                self.develop_change()
                if seq:
                    self.state["liveness"] = seq
                self.assert_released_as_usual(self.run_release())
                self.assertEqual(self.sleeps(), [])
                self.assertEqual(len(self.gh_calls("pr", "merge")), 2)  # the release and the back-merge, once each
                self.assertIn(f"Liveness (advisory, not a gate): `{first}`\n\n", self.live_comment())

    def test_a_refused_auto_merge_still_exits_3_and_still_comments_live(self):
        self.develop_change()
        self.state["liveness"] = [self.LIVE]
        self.state["auto_merge_fails"] = True
        self.assertEqual(self.run_release(), 3, self.out)
        self.assertIn("could not set auto-merge on back-merge #102", self.out)
        self.assertIn("(advisory, not a gate): `live`", self.live_comment())

    def test_a_transient_auto_merge_refusal_is_tried_again_and_the_release_ends_clean(self):
        # #3638: GitHub answered HTTP 503 once to the back-merge's auto-merge call; the next try, 10 s later, works.
        self.develop_change()
        self.state["liveness"] = [self.LIVE]
        self.state["auto_merge_fails_times"] = 1
        self.assert_released_as_usual(self.run_release())
        self.assertNotIn("could not set auto-merge", self.out)
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge") if "--auto" in c], ["102", "102"])
        self.assertEqual(self.sleeps(), ["10"])

    def test_an_auto_merge_refused_on_every_try_still_exits_3_after_three_tries(self):
        self.develop_change()
        self.state["liveness"] = [self.LIVE]
        self.state["auto_merge_fails"] = True
        self.assertEqual(self.run_release(), 3, self.out)
        self.assertIn("could not set auto-merge on back-merge #102: merge it once its checks pass", self.out)
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge") if "--auto" in c], ["102"] * 3)
        self.assertEqual(self.sleeps(), ["10", "30"])

    def test_a_basis_error_the_reason_does_not_quote_is_added_and_backticks_cannot_break_the_comment(self):
        self.develop_change()
        odd = {"status": "stalled", "reason": "Strategy trader: last run failed at 13:51 UTC, `x`",
               "basis": [{"job": "trader", "status": "error", "error": {"class": "TimeoutError", "kind": "time`out"}},
                         {"job": "account", "status": "error", "error": "free text PA3XK29QZ7L1"}]}  # never quoted: not class/kind
        self.state["liveness"] = [odd]
        self.assert_released_as_usual(self.run_release())
        self.assertNotIn("PA3XK29QZ7L1", self.out + "".join(self.comments()))
        line = "stalled: Strategy trader: last run failed at 13:51 UTC, 'x'; trader: error class TimeoutError, kind time'out"
        self.assertIn(f"Liveness (advisory, not a gate): `{line}`\n\n", self.live_comment())

    def test_unreachable_healthz_is_not_live(self):
        self.develop_change()
        self.state["healthz"] = None
        self.assertEqual(self.run_release(), 2, self.out)
        self.assertFalse(any(b.startswith("Live:") for b in self.comments()))

    # -- /healthz unreachable from here: the deploy.yml run for the merge sha decides (#1648 D1) -------------------
    def test_unreachable_healthz_with_successful_deploy_run_is_live(self):
        self.develop_change()
        self.state["healthz"] = None
        self.state["deploy_runs"] = [{"databaseId": 4242, "status": "in_progress", "conclusion": None},
                                     {"databaseId": 4242, "status": "completed", "conclusion": "success"}]
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("live abcdef1 (per deploy.yml run 4242; /healthz unreachable from here)", self.out)
        self.assertTrue(any(b.startswith("Live: /healthz reports `abcdef1`") and "deploy.yml run 4242" in b
                            for b in self.comments()), self.comments())
        self.assertFalse(any("DEPLOY NOT LIVE" in b for b in self.comments()))
        self.assertGreaterEqual(len(self.gh_calls("pr", "create")), 2)   # release PR and the back-merge PR

    def test_unreachable_healthz_with_failed_deploy_run_is_not_live(self):
        self.develop_change()
        self.state["healthz"] = None
        self.state["deploy_runs"] = [{"databaseId": 4243, "status": "completed", "conclusion": "failure"}]
        self.assertEqual(self.run_release(), 2, self.out)
        self.assertIn("DEPLOY NOT LIVE after 20 min: /healthz was unreachable", self.out)
        self.assertFalse(any(b.startswith("Live:") for b in self.comments()))

    def test_reachable_healthz_on_another_commit_ignores_the_deploy_run(self):
        self.develop_change()
        self.state["healthz"] = "0000000"
        self.state["deploy_runs"] = [{"databaseId": 4244, "status": "completed", "conclusion": "success"}]
        self.assertEqual(self.run_release(), 2, self.out)
        self.assertIn("DEPLOY NOT LIVE after 20 min: /healthz source is `0000000`", self.out)
        self.assertNotIn("deploy_run_reads", json.loads(self.state_path.read_text()))   # the run was never asked

    def test_missing_merge_sha_never_counts_as_live(self):
        self.develop_change()
        self.state["merge_sha"] = ""
        self.state["healthz"] = None
        rc = self.run_release()
        self.assertFalse(any(b.startswith("Live:") for b in self.comments()), "reported live without a deploy")
        self.assertNotEqual(rc, 0)

    # -- overrides (risk review of #21) --------------------------------------------------------------------
    def test_plain_force_is_refused_and_every_override_needs_a_reason(self):
        self.develop_change()
        self.assertEqual(self.run_release("--force"), 2, self.out)
        self.assertIn("--force-empty", self.out)
        for flag in ("--force-empty", "--bootstrap"):
            self.assertEqual(self.run_release(flag), 2, flag + ": " + self.out)
            self.assertEqual(self.run_release(flag, "--reason", "   "), 2, flag + ": " + self.out)
        self.assertEqual(self.gh_calls("pr"), [])

    def test_empty_required_checks_refuses(self):
        self.develop_change()
        self.env["REQUIRED_CHECKS"] = " "
        self.assertEqual(self.run_release(), 2, self.out)
        self.assertIn("REQUIRED_CHECKS is empty", self.out)
        self.assertEqual(self.gh_calls("pr"), [])

    def test_force_reason_is_recorded_in_the_pr_and_the_notes(self):
        self.develop_change()
        self.assertEqual(self.run_release("--force-empty", "--reason", "hotfix #99: stop double orders"), 0, self.out)
        create = self.gh_calls("pr", "create")[0]
        body = Path(create[create.index("--body-file") + 1]).read_text()
        self.assertIn("**Overrides: empty.** Reason: hotfix #99: stop double orders", body)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        notes = [f for f in self.git(self.origin, "diff", "--name-only", f"{tip}^", tip).split()
                 if f.startswith("docs/releases/")][0]
        self.assertIn("hotfix #99", self.git(self.origin, "show", f"{tip}:{notes}"))

    # -- re-gate with main's review_gates.py --------------------------------------------------------------
    def test_merged_prs_are_re_gated_with_mains_gate(self):
        self.merged_pr_on_develop(12, "backend/a", "lab/a.py", "A = 1\n")
        self.main_gate()
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("re-gate: #12", self.out)
        create = self.gh_calls("pr", "create")[0]
        self.assertIn("#12 PR 12 (`backend/a`", Path(create[create.index("--body-file") + 1]).read_text())

    def test_a_commit_pushed_to_develop_directly_is_refused(self):
        self.develop_change()                                  # through PR #900
        self.develop_change("lab/y.py", "Y = 1\n", direct=True)  # straight onto develop
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertIn("Change lab/y.py", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())

    def test_a_failing_pr_lookup_fails_closed(self):
        self.develop_change()
        self.state["api_fails"] = True
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("fail closed", self.out)

    def test_a_failing_re_gate_refuses_before_anything_is_pushed(self):
        self.merged_pr_on_develop(12, "backend/a", "lab/a.py", "A = 1\n")
        self.merged_pr_on_develop(13, "frontend/b", "lab/b.py", "B = 1\n")
        self.main_gate(fail_for=[13])
        self.assertEqual(self.run_release(), 7, self.out)
        self.assertIn("re-gate failed for #13", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())
        self.assertEqual(self.gh_calls("pr", "create"), [])
        # the dry run re-gates too
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)

    def test_without_a_gate_on_main_merged_prs_need_bootstrap(self):
        self.drop_main_gate()
        self.merged_pr_on_develop(21, "ops/x", "lab/gate.py", "G = 1\n")
        self.assertEqual(self.run_release(), 7, self.out)
        self.assertIn("--bootstrap", self.out)
        # bootstrap: only `ci` is required (main has no review-gates), and the notes say so
        self.state["checks"] = [{"name": "ci", "bucket": "pass"}]
        self.assertEqual(self.run_release("--bootstrap", "--reason", "first release with the gate (#21)"), 0,
                         self.out)
        create = self.gh_calls("pr", "create")[0]
        body = Path(create[create.index("--body-file") + 1]).read_text()
        self.assertIn("Bootstrap release: required checks were `ci`", body)

    def test_bootstrap_is_refused_once_main_has_the_gate(self):
        self.develop_change()
        self.main_gate()
        self.assertEqual(self.run_release("--bootstrap", "--reason", "x"), 2, self.out)
        self.assertIn("already has ops/review_gates.py", self.out)

    # -- no daily cap (user decision 2026-09-26: ship a lot while the desk is young) ---------------------------
    def test_no_daily_release_cap(self):
        self.develop_change()
        self.main_marker(5)
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("release/candidate", self.origin_branches())

    def test_force_cap_is_an_accepted_no_op(self):
        # Old invocations keep working: --force-cap needs no reason and records no override.
        self.develop_change()
        self.main_marker(3)
        self.assertEqual(self.run_release("--force-cap"), 0, self.out)
        create = self.gh_calls("pr", "create")[0]
        self.assertNotIn("Overrides", Path(create[create.index("--body-file") + 1]).read_text())

    # -- QA re-review of PR #21 at 61e14bd: attempts to break the fixes for the BLOCK at f54ec0c ---------------

    def test_skipped_or_cancelled_required_check_halts(self):
        # A required check that was skipped or cancelled never ran green: no merge.
        self.develop_change()
        for bucket in ("skipping", "cancel"):
            self.log_path.write_text("")
            self.state["checks"] = [{"name": "ci", "bucket": bucket}, {"name": "review-gates", "bucket": "pass"}]
            self.assertEqual(self.run_release(), 1, f"{bucket}: {self.out}")
            self.assertEqual(self.gh_calls("pr", "merge"), [], bucket)

    def test_a_pending_rerun_of_a_passed_check_is_waited_for(self):
        self.develop_change()
        self.state["checks"] = [{"name": "ci", "bucket": "pass"}, {"name": "ci", "bucket": "pending"},
                                {"name": "review-gates", "bucket": "pass"}]
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])

    def test_a_failed_run_next_to_a_passed_one_is_red(self):
        self.develop_change()
        self.state["checks"] = [{"name": "ci", "bucket": "pass"}, {"name": "review-gates", "bucket": "pass"},
                                {"name": "review-gates", "bucket": "fail"}]
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])
        self.assertIn("review-gates", self.out)

    def test_duplicate_green_runs_and_extra_checks_merge(self):
        self.develop_change()
        self.state["checks"] = GREEN + [{"name": "ci", "bucket": "pass"}, {"name": "respond", "bucket": "skipping"},
                                        {"name": "dependabot", "bucket": "fail"}]
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "102"])

    def test_a_name_that_only_contains_ci_does_not_count_as_ci(self):
        self.develop_change()
        self.state["checks"] = [{"name": "ci-lint", "bucket": "pass"}, {"name": "review-gates", "bucket": "pass"}]
        self.run_release()
        self.assertEqual(self.gh_calls("pr", "merge"), [])

    def test_missing_merge_sha_exits_6_comments_and_skips_the_back_merge(self):
        self.develop_change()
        self.state["merge_sha"] = ""
        self.state["healthz"] = "MERGE"  # would equal "" if the guard were missing
        self.assertEqual(self.run_release(), 6, self.out)
        self.assertTrue(any(b.startswith("Release state unknown") for b in self.comments()), self.comments())
        self.assertFalse(any(b.startswith("Live:") for b in self.comments()))
        self.assertEqual([c[c.index("--base") + 1] for c in self.gh_calls("pr", "create")], ["main"])

    def test_back_merge_is_pinned_to_the_fetched_main(self):
        self.develop_change()
        self.assertEqual(self.run_release(), 0, self.out)
        back = self.gh_calls("pr", "merge")[1]
        self.assertEqual(back[back.index("--match-head-commit") + 1], self.git(self.origin, "rev-parse", "main"))


    # -- QA fourth review of PR #21 at 37979d8 ----------------------------------------------------------------
    def merged_pr_on_develop(self, number, branch, rel, text, subject=None):
        """A PR merged into develop with GitHub's merge-commit message, as the merge button writes it; its one commit
        says `subject` (default "Change <rel>")."""
        self.git(self.seed, "checkout", "-q", "develop") if self.git(self.seed, "branch", "--list", "develop") \
            else self.git(self.seed, "checkout", "-q", "-b", "develop", "origin/develop")
        self.git(self.seed, "pull", "-q", "--ff-only", "origin", "develop")
        self.git(self.seed, "checkout", "-q", "-b", branch)
        (self.seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.seed / rel).write_text(text)
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", (subject or f"Change {rel}") + TRAILER)
        self.git(self.seed, "checkout", "-q", "develop")
        self.git(self.seed, "merge", "-q", "--no-ff", branch, "-m", f"Merge pull request #{number} from o/{branch}")
        self.git(self.seed, "push", "-q", "origin", "HEAD:develop")
        self.git(self.work, "pull", "-q", "--ff-only")

    def test_a_pr_merged_after_the_last_release_is_re_gated(self):
        # The stub honours `merged:>=<last release mergedAt>`: a PR merged after the last release PR is re-gated.
        self.merged_pr_on_develop(31, "backend/after", "lab/x.py", "X = 3\n")
        self.main_gate(fail_for=[31])
        self.state["release_prs"] = [{"mergedAt": "2026-09-26T12:00:00Z"}]
        self.state["merged_prs"] = [{"number": 31, "title": "After", "headRefName": "backend/after", "labels": [],
                                     "mergedAt": "2026-09-26T12:10:00Z"}]
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("re-gate failed for #31", self.out)

    def test_a_pr_merged_while_the_last_release_was_in_flight_is_re_gated(self):
        # Release N cuts release/candidate from develop at 11:40, waits ~25 min for checks and merges at 12:00. PR #30
        # merges into develop at 11:50: it is not in release N (the merge is pinned to the 11:40 candidate), and the
        # next release searches `merged:>=12:00`, so #30 ships in release N+1 without ever being re-gated. The PRs to
        # re-gate must come from the commits being released (origin/main..candidate), not from merge timestamps.
        # (A commit-based fix may need this stub to answer its lookup; the scenario and the assertion stay.)
        self.merged_pr_on_develop(30, "backend/late", "lab/x.py", "X = 30\n")
        self.main_gate(fail_for=[30])
        self.state["release_prs"] = [{"mergedAt": "2026-09-26T12:00:00Z"}]
        self.state["merged_prs"] = [{"number": 30, "title": "Late", "headRefName": "backend/late", "labels": [],
                                     "mergedAt": "2026-09-26T11:50:00Z"}]
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("#30", self.out)

    # -- QA fifth review of PR #21 at efec8c7 -----------------------------------------------------------------
    def branch_commit(self, branch, start, rel, text):
        """A commit changing `rel` on a new local `branch` of the seed, started from `start`."""
        self.git(self.seed, "fetch", "-q", "origin")
        self.git(self.seed, "checkout", "-q", "-B", branch, start)
        (self.seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.seed / rel).write_text(text)
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", f"Change {rel}" + TRAILER)

    def merge_into(self, target, branch, subject):
        """`git merge --no-ff branch` into the seed's `target` with `subject`; returns the merge commit."""
        self.git(self.seed, "checkout", "-q", target)
        self.git(self.seed, "merge", "-q", "--no-ff", branch, "-m", subject)
        return self.git(self.seed, "rev-parse", "HEAD")

    def push_develop(self):
        self.git(self.seed, "push", "-q", "origin", "develop:develop")
        self.git(self.work, "pull", "-q", "--ff-only")

    @staticmethod
    def pull_row(number, merge_sha, base, head):
        return {"number": number, "merge_commit_sha": merge_sha, "base": {"ref": base}, "head": {"ref": head},
                "title": f"PR {number}", "labels": []}

    def seed_develop(self):
        self.git(self.seed, "fetch", "-q", "origin")
        self.git(self.seed, "checkout", "-q", "-B", "develop", "origin/develop")

    def test_every_pr_a_merge_commit_resolves_to_is_re_gated(self):
        # GitHub gives one merge commit to two merged PRs on the same base when a stacked PR's commits land through
        # the PR above it: pi-hole/pi-hole #5745 (resolve_merge) and #5747 (fix/status_not_ready), both base
        # development-v6, both report merge_commit_sha 8014332 (GET /repos/pi-hole/pi-hole/pulls/5745 and /5747).
        # release.sh keeps only the first row (`head -1`) the lookup returns, and the API lists PRs by number, so
        # the lower PR #50 is re-gated and #51, which carries the extra content, ships without its re-gate.
        self.main_gate(fail_for=[51])
        self.merged_pr_on_develop(51, "backend/top", "lab/top.py", "T = 1\n")
        m = self.git(self.work, "rev-parse", "origin/develop")
        self.state["pulls_override"] = {m: [self.pull_row(50, m, "develop", "backend/lower"),
                                            self.pull_row(51, m, "develop", "backend/top")]}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("re-gate failed for #51", self.out)

    def test_a_merge_commit_no_pr_made_is_refused_with_its_commits(self):
        # A branch merged locally and pushed to develop: commits/<merge>/pulls answers [] for the merge commit.
        self.main_gate()
        self.seed_develop()
        self.branch_commit("backend/local", "origin/develop", "lab/l.py", "L = 1\n")
        m = self.merge_into("develop", "backend/local", "Merge branch 'backend/local' into develop")
        self.push_develop()
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertIn("Merge branch 'backend/local'", self.out)
        self.assertIn("Change lab/l.py", self.out)
        self.assertIn(m, self.state_after()["pull_lookups"])

    def test_a_lookup_listing_only_prs_that_did_not_make_the_merge_is_refused(self):
        # commits/<sha>/pulls also lists open PRs whose head contains the commit (pi-hole/pi-hole 1fd0e07 lists
        # open #6575, #6704, #6705 next to the merged #6672): only a PR whose merge_commit_sha is the commit counts.
        self.main_gate()
        self.merged_pr_on_develop(61, "backend/p", "lab/p.py", "P = 1\n")
        m = self.git(self.work, "rev-parse", "origin/develop")
        self.state["pulls_override"] = {m: [self.pull_row(70, "0" * 40, "develop", "backend/other"),
                                            self.pull_row(71, m, "main", "release/candidate")]}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertNotIn("re-gate: #70", self.out)
        self.assertNotIn("re-gate: #71", self.out)

    def missed_by_the_index(self, number, branch, rel, subject=None):
        """A PR merged into develop with this repo's merge subject "<PR title> (#N)" (b694cf89's shape) that
        commits/<merge>/pulls never lists (#2699: #2684 merged during a GitHub 502; the lookup listed only open #2697,
        which contains the commit). Returns the merge commit."""
        self.seed_develop()
        self.branch_commit(branch, "origin/develop", rel, "V = 1\n")
        m = self.merge_into("develop", branch, subject or f"feat(service): /api/desk serves the sleeve (#{number})")
        self.push_develop()
        self.state["pulls_override"] = {m: [self.pull_row(97, "0" * 40, "develop", "backend/open")]}
        return m

    @classmethod
    def record(cls, number, merge_sha, base="develop", head="backend/missed", merged=True):
        """A PR's own record as pulls/<n> serves it."""
        return {**cls.pull_row(number, merge_sha, base, head), "merged": merged}

    def test_a_pr_the_commit_index_misses_is_covered_by_its_own_record(self):
        self.main_gate(fail_for=[84])
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        self.state["pr_records"] = {"84": self.record(84, m)}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertNotIn("pushed directly", self.out)
        self.assertIn("re-gate failed for #84", self.out)    # re-gated like any other PR
        self.assertNotIn("#97", self.out)

    def test_a_pr_found_by_its_own_record_is_listed_like_any_other(self):
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        self.state["pr_records"] = {"84": self.record(84, m)}
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #84", self.out)
        self.assertIn("#84 PR 84 (`backend/missed`", self.out)

    def test_githubs_default_merge_subject_is_read_too(self):
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py", "Merge pull request #84 from o/backend/missed")
        self.state["pr_records"] = {"84": self.record(84, m)}
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #84", self.out)

    def test_a_subject_naming_a_pr_whose_record_does_not_make_the_merge_is_refused(self):
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        for record in (self.record(84, "1" * 40),            # another merge commit
                       self.record(84, m, base="main"),       # merged into another base
                       self.record(84, m, merged=False)):     # not merged
            with self.subTest(record=record):
                self.state["pr_records"] = {"84": record}
                self.assertEqual(self.run_release("--dry-run"), 7, self.out)
                self.assertIn("pushed directly", self.out)
                self.assertNotIn("re-gate: #84", self.out)

    def test_a_subject_naming_another_pr_is_refused(self):
        # The subject names merged #85, whose own record has another merge sha: not covered, though #84's record
        # would cover the commit (the subject alone decides which record is read).
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py", "feat(x): borrowed title (#85)")
        self.state["pr_records"] = {"85": self.record(85, "2" * 40, head="backend/other"), "84": self.record(84, m)}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertIn("borrowed title (#85)", self.out)
        self.assertNotIn("re-gate: #85", self.out)
        self.assertNotIn("re-gate: #84", self.out)

    def test_a_failing_read_of_the_named_pr_fails_closed(self):
        self.main_gate()
        self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        self.state["body_fails"] = ["84"]
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("cannot read PR #84", self.out)
        self.assertIn("fail closed", self.out)

    def head_record(self, m, number=84, other_sha="a" * 40, head_sha=None, **kw):
        """#3038's shape: PR #number's own record names another commit as its merge_commit_sha (#3016 got aa3f9f88,
        the commit of back-merge #3020 merged 2 s earlier), while its head.sha is the second parent of merge `m`."""
        record = self.record(number, other_sha, **kw)
        record["head"]["sha"] = head_sha or self.git(self.seed, "rev-parse", f"{m}^2")
        return record

    def test_a_pr_with_a_wrong_merge_sha_is_covered_by_its_head(self):
        self.main_gate(fail_for=[84])
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        self.state["pr_records"] = {"84": self.head_record(m)}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertNotIn("pushed directly", self.out)
        self.assertIn("re-gate failed for #84", self.out)    # re-gated like any other PR

    def test_a_pr_covered_by_its_head_is_listed_like_any_other(self):
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        self.state["pr_records"] = {"84": self.head_record(m)}
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #84", self.out)
        self.assertIn("#84 PR 84 (`backend/missed`", self.out)

    def test_a_merge_with_no_number_is_covered_by_the_merged_pr_its_head_lists(self):
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py", "Merge branch 'backend/missed' into develop")
        h = self.git(self.seed, "rev-parse", f"{m}^2")
        row = {**self.head_record(m), "merged_at": "2026-11-18T19:18:10Z"}
        self.state["pulls_override"][h] = [self.pull_row(97, "0" * 40, "develop", "backend/open"), row]
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #84", self.out)
        self.assertNotIn("re-gate: #97", self.out)    # open, its head is another commit
        for refused in ({**row, "merged_at": None},                                  # not merged
                        {**row, "base": {"ref": "main"}},                            # merged into another base
                        {**row, "head": {"ref": "backend/x", "sha": "3" * 40}}):     # another head
            with self.subTest(row=refused):
                self.state["pulls_override"][h] = [refused]
                self.assertEqual(self.run_release("--dry-run"), 7, self.out)
                self.assertIn("pushed directly", self.out)
                self.assertNotIn("re-gate: #84", self.out)

    def test_a_merge_whose_second_parent_is_no_merged_prs_head_is_refused(self):
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        for record in (self.head_record(m, merged=False),            # the PR is not merged
                       self.head_record(m, base="main"),             # merged into another base
                       self.head_record(m, head_sha="4" * 40)):      # a foreign branch: not the PR's head
            with self.subTest(record=record):
                self.state["pr_records"] = {"84": record}
                self.assertEqual(self.run_release("--dry-run"), 7, self.out)
                self.assertIn("pushed directly", self.out)
                self.assertIn("Change lab/v.py", self.out)
                self.assertNotIn("re-gate: #84", self.out)

    def test_a_hand_made_merge_of_a_merged_prs_head_that_adds_content_is_refused(self):
        # The second parent is #84's head, but the merge itself carries a file no PR brought: no clean merge.
        self.main_gate()
        self.seed_develop()
        self.branch_commit("backend/missed", "origin/develop", "lab/v.py", "V = 1\n")
        self.git(self.seed, "checkout", "-q", "develop")
        self.git(self.seed, "merge", "-q", "--no-ff", "--no-commit", "backend/missed")
        (self.seed / "lab/extra.py").write_text("EXTRA = 1\n")
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", "fix(x): looks like a PR merge (#84)")
        m = self.git(self.seed, "rev-parse", "HEAD")
        self.push_develop()
        self.state["pr_records"] = {"84": self.head_record(m)}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertIn("looks like a PR merge (#84)", self.out)
        self.assertNotIn("re-gate: #84", self.out)

    def test_a_direct_push_beside_a_merge_covered_by_its_head_is_refused(self):
        self.main_gate()
        m = self.missed_by_the_index(84, "backend/missed", "lab/v.py")
        self.state["pr_records"] = {"84": self.head_record(m)}
        self.develop_change("lab/d.py", "D = 1\n", direct=True)
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertIn("lab/d.py", self.out)
        self.assertNotIn("Change lab/v.py", self.out)    # #84's own commit is covered

    def develop_merged_into_a_branch(self, subject):
        """A merge of develop into branch backend/h whose subject ends in an issue's number (#2967: fb382ccc,
        "Merge origin/develop into claude/prereg-247-ideas (#2945)", stopped every release). Returns that commit."""
        self.seed_develop()
        self.branch_commit("backend/h", "origin/develop", "lab/h.py", "H = 1\n")
        self.branch_commit("backend/other", "origin/develop", "lab/o.py", "O = 1\n")
        self.seed_develop()
        self.merge_into("develop", "backend/other", "Merge pull request #43 from o/backend/other")
        self.push_develop()
        inner = self.merge_into("backend/h", "develop", subject)
        self.state["not_prs"] = ["77"]
        return inner

    def test_a_branch_merge_whose_subject_ends_in_an_issue_number_ships_under_its_pr(self):
        self.main_gate()
        self.develop_merged_into_a_branch("Merge origin/develop into backend/h (#77)")
        self.seed_develop()
        self.merge_into("develop", "backend/h", "Merge pull request #44 from o/backend/h")
        self.push_develop()
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #44", self.out)
        self.assertNotIn("cannot read PR #77", self.out)
        self.assertNotIn("re-gate: #77", self.out)
        self.assertNotIn("Not Found", self.out)   # gh's error body never becomes a row (a PR to re-gate)

    def test_an_issue_number_in_the_subject_covers_nothing_by_itself(self):
        # The same subject on a merge that reaches develop with no PR: the 404 covers nothing, so it is refused.
        self.main_gate()
        inner = self.develop_merged_into_a_branch("Merge origin/develop into backend/h (#77)")
        self.git(self.seed, "push", "-q", "origin", f"{inner}:develop")
        self.git(self.work, "pull", "-q", "--ff-only")
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertIn("into backend/h (#77)", self.out)

    def test_a_pr_merged_into_a_feature_branch_ships_under_the_pr_that_brought_it_to_develop(self):
        self.main_gate()
        self.seed_develop()
        self.branch_commit("feature/f", "origin/develop", "lab/f.py", "F = 1\n")
        self.branch_commit("backend/g", "feature/f", "lab/g.py", "G = 1\n")
        inner = self.merge_into("feature/f", "backend/g", "Merge pull request #41 from o/backend/g")
        self.seed_develop()
        self.merge_into("develop", "feature/f", "Merge pull request #42 from o/feature/f")
        self.push_develop()
        self.state["pulls_override"] = {inner: [self.pull_row(41, inner, "feature/f", "backend/g")]}
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #42", self.out)
        self.assertNotIn("re-gate: #41", self.out)   # its content is in #42's diff, which #42's verdicts cover
        self.assertIn("#42 PR 42 (`feature/f`", self.out)

    def test_a_feature_branch_merged_into_develop_without_a_pr_is_refused(self):
        self.main_gate()
        self.seed_develop()
        self.branch_commit("feature/f", "origin/develop", "lab/f.py", "F = 1\n")
        self.branch_commit("backend/g", "feature/f", "lab/g.py", "G = 1\n")
        inner = self.merge_into("feature/f", "backend/g", "Merge pull request #41 from o/backend/g")
        self.seed_develop()
        self.merge_into("develop", "feature/f", "Merge branch 'feature/f' into develop")
        self.push_develop()
        self.state["pulls_override"] = {inner: [self.pull_row(41, inner, "feature/f", "backend/g")]}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("pushed directly", self.out)
        self.assertIn("Change lab/f.py", self.out)
        self.assertNotIn("re-gate: #41", self.out)

    def test_a_squash_merged_pr_is_refused(self):
        # Squash and rebase merges are off (ops/github/settings.sh); if one happens anyway, its commit is not a merge
        # commit, so no PR covers it and the release refuses rather than shipping it un-re-gated.
        self.main_gate()
        self.seed_develop()
        (self.seed / "lab/s.py").write_text("S = 1\n")
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "-q", "-m", "Squashed change (#44)" + TRAILER)
        sq = self.git(self.seed, "rev-parse", "HEAD")
        self.push_develop()
        self.state["pulls_override"] = {sq: [self.pull_row(44, sq, "develop", "backend/s")]}
        self.assertEqual(self.run_release("--dry-run"), 7, self.out)
        self.assertIn("Squashed change (#44)", self.out)

    def test_a_back_merge_is_covered_but_not_re_gated(self):
        self.main_gate(fail_for=[14])
        self.merged_pr_on_develop(12, "backend/a", "lab/a.py", "A = 1\n")
        self.seed_develop()
        self.git(self.seed, "fetch", "-q", "origin")
        self.merge_into("develop", "origin/main", "Merge pull request #14 from o/main")
        self.push_develop()
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("re-gate: #12", self.out)
        self.assertNotIn("re-gate: #14", self.out)
        self.assertNotIn("#14", self.out.split("## Commits")[0])   # nor listed as a PR in the release

    def test_the_pr_lookup_is_paginated(self):
        self.main_gate()
        self.develop_change()
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        api = [c for c in self.gh_calls("api") if any("/commits/" in a for a in c)]   # not the body reads (#523)
        self.assertTrue(api and all("--paginate" in c for c in api), api)

    def test_an_explicit_required_checks_is_recorded_in_the_pr_and_notes(self):
        self.main_gate()
        self.develop_change()
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertNotIn("Required checks overridden", self.out)
        self.env["REQUIRED_CHECKS"] = "ci"
        self.state["checks"] = [{"name": "ci", "bucket": "pass"}]
        self.assertEqual(self.run_release(), 0, self.out)
        create = self.gh_calls("pr", "create")[0]
        body = Path(create[create.index("--body-file") + 1]).read_text()
        self.assertIn("**Required checks overridden:** `REQUIRED_CHECKS=ci`", body)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        notes = [f for f in self.git(self.origin, "diff", "--name-only", f"{tip}^", tip).split()
                 if f.startswith("docs/releases/")][0]
        self.assertIn("REQUIRED_CHECKS=ci", self.git(self.origin, "show", f"{tip}:{notes}"))

    def test_bootstrap_lists_direct_commits_in_the_notes(self):
        self.drop_main_gate()
        self.develop_change("lab/y.py", "Y = 1\n", direct=True)
        y = self.git(self.work, "rev-parse", "--short=7", "origin/develop")
        self.state["checks"] = [{"name": "ci", "bucket": "pass"}]
        self.assertEqual(self.run_release("--bootstrap", "--reason", "first release with the gate (#21)"), 0,
                         self.out)
        create = self.gh_calls("pr", "create")[0]
        body = Path(create[create.index("--body-file") + 1]).read_text()
        self.assertIn("Direct commits on develop (not brought in by a PR): " + y, body)

    def state_after(self):
        return json.loads(self.state_path.read_text())

    # -- changelog fragments (changelog.d/<name>.md, folded by the release commit) -------------------------------
    def fragment_pr(self, number, name, text, when):
        """A PR that adds changelog.d/<name> from the branch the name is made of (`backend-x.md` from `backend/x`),
        merged into develop at `when` (the committer date of the merge)."""
        self.env["GIT_COMMITTER_DATE"] = when
        try:
            self.merged_pr_on_develop(number, name[:-3].replace("-", "/", 1), f"changelog.d/{name}", text)
        finally:
            self.env.pop("GIT_COMMITTER_DATE")

    def old_change(self):
        """develop_change() merged on 2026-09-19, so its title entry sits among the fragments' 2026-09 dates."""
        self.env["GIT_COMMITTER_DATE"] = "2026-09-19T10:00:00Z"
        try:
            self.develop_change()
        finally:
            self.env.pop("GIT_COMMITTER_DATE")

    def test_release_notes_older_than_the_window_leave_the_tree_in_the_release_commit(self):
        # #2292: nothing pruned docs/releases/ (175 files, 108 past docs/process/autonomy.md's 14 days).
        recent = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 3 * 86400))
        self.develop_change("docs/releases/2020-01-01-0000.md", "# Old release\n")
        self.develop_change(f"docs/releases/{recent}-0000.md", "# Recent release\n")
        self.develop_change()
        self.assertEqual(self.run_release(), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        changed = self.git(self.origin, "diff", "--name-status", f"{tip}^", tip).splitlines()
        self.assertIn("D\tdocs/releases/2020-01-01-0000.md", changed)
        self.assertNotIn(f"docs/releases/{recent}-0000.md", " ".join(changed))
        self.assertEqual(self.git(self.origin, "show", f"{tip}:docs/releases/{recent}-0000.md"), "# Recent release")

    def test_a_python_that_ends_lines_in_crlf_still_prunes_and_folds(self):
        # 2026-11-12: Windows Python printed the expired notes as CRLF lines, `git rm` got "<path>\r" and the release
        # stopped. The wrapper adds the \r the way Windows Python does; the release must read past it.
        py = self.work / ".venv/bin/python"
        py.unlink()
        py.write_text(f'#!/usr/bin/env bash\nset -o pipefail\n"{sys.executable}" "$@" | sed "s/\\$/\\r/"\n')
        py.chmod(0o755)
        self.develop_change("docs/releases/2020-01-01-0000.md", "# Old release\n")
        self.develop_change()
        self.fragment_pr(803, "c-crlf.md", "## CRLF title\n\nTried, result, decision.\n", "2026-09-22T10:00:00Z")
        self.assertEqual(self.run_release(), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        changed = self.git(self.origin, "diff", "--name-status", f"{tip}^", tip).splitlines()
        self.assertIn("D\tdocs/releases/2020-01-01-0000.md", changed)
        self.assertIn("D\tchangelog.d/c-crlf.md", changed)
        self.assertNotIn("\r", self.out)   # the roles in the notes and the /healthz sha were read with it too

    def test_fragments_are_folded_newest_first_dated_and_deleted_in_the_release_commit(self):
        # A PR whose own fragment is folded gets no title entry (#801, #802); one without (#900) gets its title.
        self.old_change()
        # Merge order, not the name, decides: the older fragment sorts first by name.
        self.fragment_pr(801, "a-older.md", "## Older title\n\nTried, result, decision: older.\n", "2026-09-20T10:00:00Z")
        self.fragment_pr(802, "b-newer.md", "## 2026-09-30: Newer title\n\nTried, result, decision.\n",
                         "2026-09-21T10:00:00Z")
        self.assertEqual(self.run_release(), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        changed = self.git(self.origin, "diff", "--name-status", f"{tip}^", tip).splitlines()
        self.assertIn("M\tCHANGELOG.md", changed)
        self.assertIn("D\tchangelog.d/a-older.md", changed)
        self.assertIn("D\tchangelog.d/b-newer.md", changed)
        self.assertEqual(self.git(self.origin, "show", f"{tip}:changelog.d/README.md"), "How to write a fragment.")
        self.assertEqual(self.git(self.origin, "show", f"{tip}:CHANGELOG.md"),
                         "# Changelog\n\n"
                         "## 2026-09-21: Newer title\n\nTried, result, decision.\n\n"   # the author's date is dropped
                         "## 2026-09-20: Older title\n\nTried, result, decision: older.\n\n"
                         "## 2026-09-19: PR 900 (#900)\n\n"
                         "## 2026-09-15: Old entry\n\nOld paragraph.")
        notes = self.git(self.origin, "show", f"{tip}:" + next(c.split("\t")[1] for c in changed
                                                               if "docs/releases/" in c))
        self.assertIn("## Changelog entries folded into CHANGELOG.md\n\n- `changelog.d/b-newer.md`\n"
                      "- `changelog.d/a-older.md`", notes)

    def test_dry_run_lists_the_fragments_and_writes_nothing(self):
        self.develop_change()
        self.fragment_pr(801, "backend-x.md", FRAGMENT_X, "2026-09-20T10:00:00Z")
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("gate: changelog", self.out)
        self.assertIn("- `changelog.d/backend-x.md`", self.out)
        self.assertTrue((self.work / "changelog.d/backend-x.md").exists())
        self.assertEqual(self.git(self.work, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertNotIn("release/candidate", self.origin_branches())

    def test_an_empty_fragment_halts_before_anything_is_pushed(self):
        self.develop_change()
        self.fragment_pr(801, "backend-x.md", "## Only a title\n", "2026-09-20T10:00:00Z")
        self.assertEqual(self.run_release(), 1, self.out)
        self.assertIn("changelog.d/backend-x.md: no paragraph", self.out)
        self.assertNotIn("release/candidate", self.origin_branches())
        self.assertEqual(self.gh_calls("pr"), [])

    def test_a_symlinked_fragment_halts_the_release_and_publishes_nothing(self):
        # Risk review of #78 (B2): a fragment linked to ../.env.local was folded into CHANGELOG.md by --apply.
        (self.work / ".env.local").write_text("ALPACA_SECRET=do-not-publish\n")   # untracked, as on the Mac
        self.develop_change()
        os.symlink("../.env.local", self.seed / "changelog.d/leak.md")   # committed by the PR below as a symlink
        self.fragment_pr(801, "backend-x.md", FRAGMENT_X, "2026-09-20T10:00:00Z")
        self.assertEqual(self.git(self.origin, "cat-file", "-p", "develop:changelog.d/leak.md"), "../.env.local")
        for args in (("--dry-run",), ()):
            self.assertEqual(self.run_release(*args), 1, self.out)
            self.assertIn("changelog.d/leak.md: is a symlink", self.out)
            self.assertNotIn("do-not-publish", self.out)
            self.assertNotIn("release/candidate", self.origin_branches())
            self.assertEqual(self.gh_calls("pr"), [])
        self.assertNotIn("do-not-publish", (self.work / "CHANGELOG.md").read_text())

    def test_untracked_files_in_changelog_d_are_neither_folded_nor_committed(self):
        # QA review of #78 (D3): the clean-tree check ignored untracked files, and the fold picked them up.
        self.develop_change()
        self.fragment_pr(801, "backend-x.md", FRAGMENT_X, "2026-09-20T10:00:00Z")
        (self.work / "changelog.d/local-draft.md").write_text("## Draft\n\nNot reviewed.\n")
        (self.work / "changelog.d/scratch.txt").write_text("junk\n")
        for args in (("--dry-run",), ()):
            self.assertEqual(self.run_release(*args), 1, self.out)
            self.assertIn("changelog.d/ has files that are not in the release", self.out)
            self.assertIn("changelog.d/local-draft.md", self.out)
            self.assertNotIn("release/candidate", self.origin_branches())
            self.assertEqual(self.gh_calls("pr"), [])
        # Moved out of the way, the release folds only the tracked fragment and commits no stray file.
        (self.work / "changelog.d/local-draft.md").unlink()
        (self.work / "changelog.d/scratch.txt").unlink()
        self.assertEqual(self.run_release(), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        self.assertNotIn("Not reviewed", self.git(self.origin, "show", f"{tip}:CHANGELOG.md"))
        self.assertEqual(sorted(self.git(self.origin, "diff", "--name-only", f"{tip}^", tip).split())[:2],
                         ["CHANGELOG.md", "changelog.d/backend-x.md"])

    def test_files_a_test_writes_into_changelog_d_during_the_gate_are_never_committed(self):
        # QA review of #78 at 2424341: the untracked-file refusal runs before the gate, so a file that a test writes
        # into changelog.d/ while the gate runs gets past it. A tests-only commit no longer needs a risk re-review,
        # so the fold (tracked fragments only) and the exact staging must keep such a file out of the release.
        self.develop_change()
        self.fragment_pr(801, "backend-x.md", FRAGMENT_X, "2026-09-20T10:00:00Z")
        self.develop_change("tests/test_ok.py",
                            "import pathlib, unittest\n"
                            "class T(unittest.TestCase):\n"
                            "    def test_ok(self):\n"
                            "        pathlib.Path('changelog.d/leak.md').write_text('## Leak\\n\\nWritten by a test.\\n')\n"
                            "        pathlib.Path('changelog.d/leak.txt').write_text('junk\\n')\n")
        rc = self.run_release()
        if rc != 0:                                   # refusing is fine, as long as nothing is published
            self.assertNotIn("release/candidate", self.origin_branches(), self.out)
            return
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        changed = self.git(self.origin, "diff", "--name-only", f"{tip}^", tip).split()
        self.assertNotIn("changelog.d/leak.md", changed)
        self.assertNotIn("changelog.d/leak.txt", changed)
        self.assertNotIn("Written by a test", self.git(self.origin, "show", f"{tip}:CHANGELOG.md"))
        self.assertIn("changelog.d/backend-x.md", changed)

    def test_an_ignored_file_in_changelog_d_is_refused_too(self):
        self.develop_change()
        (self.work / ".git/info/exclude").write_text("changelog.d/*.local\n")
        (self.work / "changelog.d/keys.local").write_text("SECRET\n")
        self.assertEqual(self.run_release("--dry-run"), 1, self.out)
        self.assertIn("changelog.d/keys.local", self.out)

    def test_the_suites_run_in_ci_not_locally(self):
        # #78: the release waits for `ci` on the release PR's head instead of re-running the suites on the Mac.
        # A failing local suite (and a node that fails) no longer matters; a red `ci` still halts (next test).
        self.develop_change("tests/test_ok.py", "import unittest\nclass T(unittest.TestCase):\n"
                            "    def test_bad(self): self.fail('local suites must not run')\n")
        self.develop_change("lab/x.py", "X = 5\n")
        (self.tmp / "bin/node").write_text("#!/bin/sh\necho node ran >&2\nexit 1\n")
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertNotIn("gate: python", self.out)
        self.assertNotIn("node ran", self.out)
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "102"])
        checks = self.gh_calls("pr", "checks")
        self.assertTrue(checks and all(c[2] == "101" for c in checks), checks)   # waited on the release PR only

    def test_red_ci_on_the_release_pr_still_halts_before_the_merge(self):
        self.develop_change()
        self.state["checks"] = [{"name": "ci", "bucket": "fail"}, {"name": "review-gates", "bucket": "pass"}]
        self.assertNotEqual(self.run_release(), 0, self.out)
        self.assertEqual(self.gh_calls("pr", "merge"), [])
        self.assert_main_untouched()

    def test_the_back_merge_auto_merges_without_waiting(self):
        # #78: the back-merge PR's content is already on main; release.sh turns on auto-merge and returns.
        self.develop_change()
        self.assertEqual(self.run_release(), 0, self.out)
        back = self.gh_calls("pr", "merge")[1]
        self.assertEqual(back[2], "102")
        self.assertIn("--auto", back)
        self.assertIn("--merge", back)
        self.assertNotIn("--squash", back)
        self.assertIn("set to auto-merge", self.out)
        self.assertNotIn("102", [c[2] for c in self.gh_calls("pr", "checks")])
        release = self.gh_calls("pr", "merge")[0]
        self.assertNotIn("--auto", release)    # the release PR itself merges only after its checks, pinned

    def test_a_refused_auto_merge_is_reported(self):
        self.develop_change()
        self.state["auto_merge_fails"] = True
        self.assertEqual(self.run_release(), 3, self.out)
        self.assertIn("could not set auto-merge on back-merge #102", self.out)
        self.assertIn("Live: /healthz reports", "\n".join(self.comments()))   # the release itself went out

    def test_without_fragments_each_pr_title_is_a_changelog_entry(self):
        # Owner 2026-11-22 (simplification 9a): no fragment is asked of a PR; its title, dated with its merge into
        # develop, is its CHANGELOG.md entry. Before, a release without fragments left CHANGELOG.md untouched.
        self.env["GIT_COMMITTER_DATE"] = "2026-09-19T10:00:00Z"
        try:
            self.develop_change()
            self.env["GIT_COMMITTER_DATE"] = "2026-09-20T10:00:00Z"
            self.merged_pr_on_develop(901, "claude/feat-y", "lab/y.py", "Y = 1\n")
        finally:
            self.env.pop("GIT_COMMITTER_DATE")
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertNotIn("gate: changelog", self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        self.assertEqual(self.git(self.origin, "show", f"{tip}:CHANGELOG.md"),
                         "# Changelog\n\n## 2026-09-20: PR 901 (#901)\n\n## 2026-09-19: PR 900 (#900)\n\n"
                         "## 2026-09-15: Old entry\n\nOld paragraph.")
        self.assertEqual(self.git(self.origin, "show", f"{tip}:changelog.d/README.md"), "How to write a fragment.")

    # -- QA review of #78 at 3bef90f ---------------------------------------------------------------------------------
    def test_fragments_follow_the_develop_merge_order_not_the_branch_commit_dates(self):
        # A is written first but merged last, the same day as B: A is the newer entry, both carry the merge date.
        self.old_change()
        self.git(self.seed, "checkout", "-q", "develop")
        self.git(self.seed, "pull", "-q", "--ff-only", "origin", "develop")
        for name, written in (("a-written-first", "2026-09-19T09:00:00Z"), ("b-written-second", "2026-09-20T09:00:00Z")):
            self.git(self.seed, "checkout", "-q", "-b", f"backend/{name}", "develop")
            (self.seed / f"changelog.d/backend-{name}.md").write_text(f"## {name.replace('-', ' ')}\n\nTried, result, decision.\n")
            self.git(self.seed, "add", "-A")
            self.env["GIT_COMMITTER_DATE"] = self.env["GIT_AUTHOR_DATE"] = written
            self.git(self.seed, "commit", "-q", "-m", f"Fragment {name}" + TRAILER)
            self.git(self.seed, "checkout", "-q", "develop")
        for number, name, merged in ((811, "b-written-second", "2026-09-21T10:00:00Z"),
                                     (812, "a-written-first", "2026-09-21T15:00:00Z")):
            self.env["GIT_COMMITTER_DATE"] = self.env["GIT_AUTHOR_DATE"] = merged
            self.git(self.seed, "merge", "-q", "--no-ff", f"backend/{name}", "-m",
                     f"Merge pull request #{number} from o/backend/{name}")
        self.env.pop("GIT_COMMITTER_DATE"); self.env.pop("GIT_AUTHOR_DATE")
        self.git(self.seed, "push", "-q", "origin", "HEAD:develop")
        self.git(self.work, "pull", "-q", "--ff-only")
        self.assertEqual(self.run_release(), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        self.assertTrue(self.git(self.origin, "show", f"{tip}:CHANGELOG.md").startswith(
            "# Changelog\n\n## 2026-09-21: a written first\n\nTried, result, decision.\n\n"
            "## 2026-09-21: b written second\n\nTried, result, decision.\n\n## 2026-09-19: PR 900 (#900)\n\n"
            "## 2026-09-15: Old entry"), self.out)

    def test_a_reverted_prs_fragment_is_not_folded(self):
        self.develop_change()
        self.fragment_pr(801, "backend-bad.md", "## Bad\n\nTried, result, decision: reverted later.\n",
                         "2026-09-20T10:00:00Z")
        merge = self.git(self.seed, "rev-parse", "HEAD")
        self.git(self.seed, "checkout", "-q", "-b", "revert/801")
        self.git(self.seed, "revert", "--no-edit", "-m", "1", merge)
        self.git(self.seed, "commit", "-q", "--amend", "-m", "Revert #801" + TRAILER)
        self.git(self.seed, "checkout", "-q", "develop")
        self.git(self.seed, "merge", "-q", "--no-ff", "revert/801", "-m", "Merge pull request #802 from o/revert/801")
        self.git(self.seed, "push", "-q", "origin", "HEAD:develop")
        self.git(self.work, "pull", "-q", "--ff-only")
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertNotIn("gate: changelog", self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        changelog = self.git(self.origin, "show", f"{tip}:CHANGELOG.md")
        self.assertNotIn("reverted later", changelog)
        self.assertIn(": PR 802 (#802)\n", changelog)   # the revert is listed by its title

    def test_the_fold_stages_only_the_changelog_and_the_folded_fragments(self):
        self.develop_change()
        self.develop_change("docs/notes.md", "edited\n")
        self.fragment_pr(801, "backend-x.md", FRAGMENT_X, "2026-09-20T10:00:00Z")
        self.assertEqual(self.run_release(), 0, self.out)
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        changed = sorted(self.git(self.origin, "diff", "--name-status", f"{tip}^", tip).splitlines())
        self.assertEqual([c for c in changed if "docs/releases/" not in c],
                         ["A\tterminal/RELEASE", "D\tchangelog.d/backend-x.md", "M\tCHANGELOG.md"])

    def test_a_branch_titled_or_stale_fragment_halts_before_anything_is_pushed(self):
        # #478: the release gate runs ops/changelog.py --check, which now refuses the two kinds the deploy reviews
        # flagged: a fragment titled with its branch (here: no title line) and one with stale status wording.
        self.develop_change()
        self.fragment_pr(801, "backend-x.md", "Tried: x. Result: y. Decision: ship as a draft for QA and RISK.\n",
                         "2026-09-20T10:00:00Z")
        for args in (("--dry-run",), ()):
            self.assertEqual(self.run_release(*args), 1, self.out)
            self.assertIn("changelog.d/backend-x.md: titled with its branch or file name ('backend-x')", self.out)
            self.assertIn("changelog.d/backend-x.md:1: stale status wording", self.out)
            self.assertNotIn("release/candidate", self.origin_branches())
            self.assertEqual(self.gh_calls("pr"), [])

    def test_a_fragment_already_in_the_changelog_halts_before_anything_is_pushed(self):
        # Deploy reviews 2026-10-09 13:01 and 14:06: a fragment a release already folded, brought back by a merge, is
        # refused by the gate (ops/changelog.py --check) instead of being folded a second time.
        self.develop_change()
        title, para = FRAGMENT_X.split("\n\n", 1)
        self.develop_change("CHANGELOG.md", f"# Changelog\n\n{title.replace('## ', '## 2026-09-20: ')}\n\n{para}\n"
                                            "## 2026-09-15: Old entry\n\nOld paragraph.\n")
        self.fragment_pr(801, "backend-x.md", FRAGMENT_X, "2026-09-21T10:00:00Z")
        for args in (("--dry-run",), ()):
            self.assertEqual(self.run_release(*args), 1, self.out)
            self.assertIn("gate: changelog", self.out)
            self.assertIn("changelog.d/backend-x.md: already folded: CHANGELOG.md:3 ('## 2026-09-20: X is cached')",
                          self.out)
            self.assertNotIn("release/candidate", self.origin_branches())
            self.assertEqual(self.gh_calls("pr"), [])

    def release_pr_body(self):
        create = self.gh_calls("pr", "create")[0]
        return Path(create[create.index("--body-file") + 1]).read_text()

    def candidate_notes(self):
        tip = self.git(self.origin, "rev-parse", "release/candidate")
        notes = [f for f in self.git(self.origin, "diff", "--name-only", f"{tip}^", tip).split()
                 if f.startswith("docs/releases/")][0]
        return self.git(self.origin, "show", f"{tip}:{notes}")

    # -- #478: stale status lines in the released PRs' bodies (advisory, listed for correction) --------------------
    STALE = "## Stale status lines (advisory)\n"
    STALE_BODY = ("## Tests\n\n"
                  "The full suite was not run locally; CI runs it at landing.\n"
                  "- [x] CI pending earlier, now green: https://github.com/o/r/actions/runs/123\n"
                  "- [ ] Owner sign-in on production (pending: the owner)\n"
                  "`suites: not run` in a code span, and <!-- CI pending --> in a comment.\n\n"
                  "Fixes #77 once the risk review is pending no more; @claude please look.\n")

    def stale_section(self, text):
        self.assertIn(self.STALE, text)
        return text[text.index(self.STALE):text.index("## Changelog entries")]

    def test_stale_status_lines_are_listed_and_the_release_ships(self):
        self.develop_change()                                   # PR #900
        self.state["bodies"] = {"900": self.STALE_BODY}
        listed = ('- #900: "The full suite was not run locally; CI runs it at landing."',
                  '- #900: "F\u200bixes #77 once the risk review is pending no more; @\u200bclaude please look."')
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("stale-status check (advisory) of #900", self.out)
        self.assertIn("advisory: the lines above go into the release PR and the notes as stale status lines", self.out)
        section = self.stale_section(self.out)
        for line in listed:
            self.assertIn(line, section)
        for quiet in ("actions/runs/123", "Owner sign-in", "code span", "<!--"):   # evidence, marker, code, comment
            self.assertNotIn(quiet, section)
        self.assertEqual(self.run_release(), 0, self.out)       # advisory: the release ships with the list
        self.assertEqual([c[2] for c in self.gh_calls("pr", "merge")], ["101", "102"], self.out)
        for text in (self.release_pr_body(), self.candidate_notes()):
            section = self.stale_section(text)
            for line in listed:
                self.assertIn(line, section)
            self.assertNotRegex(section, r"(?i)\bfixes\s+#77")     # the release PR cannot close #77
            self.assertNotIn("@claude", section)                   # nor ping anyone
            self.assertIn("`gh pr edit <n> --body-file <file>`", section)

    def test_clean_bodies_add_no_stale_section(self):
        self.develop_change()
        self.state["bodies"] = {"900": "## Tests\n\nThe ops suite passes (412 tests).\n"}
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("stale status: #900: no body line calls its checks pending", self.out)
        self.assertNotIn(self.STALE, self.release_pr_body())
        self.assertNotIn(self.STALE, self.candidate_notes())

    def test_a_body_the_stale_check_cannot_read_is_listed(self):
        self.develop_change()
        self.state["body_fails"] = ["900"]
        self.assertEqual(self.run_release(), 0, self.out)
        line = "- #900: cannot read the PR body (gh: Server Error (HTTP 502)), so its status lines are unchecked"
        self.assertIn(line, self.stale_section(self.release_pr_body()))
        self.assertIn(line, self.stale_section(self.candidate_notes()))

    def test_a_failing_stale_check_is_listed_and_the_release_goes_on(self):
        # The candidate's ops/changelog.py runs the check; if it dies before listing anything, the notes say so.
        self.develop_change()
        self.develop_change("ops/changelog.py", CHANGELOG_PY.read_text().replace(
            "def stale_prs(numbers", "def stale_prs(numbers, *_):\n    raise SystemExit('boom')\n\n\ndef _old(numbers"))
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("- the stale-status check failed before listing any line: boom",
                      self.stale_section(self.release_pr_body()))

    # -- #475: the notes' roles and the redeploy line ---------------------------------------------------------
    def pr_with_commits(self, number, branch, commits):
        """A PR merged into develop whose commits are (rel, text, role); role None leaves the Role: trailer out.
        Returns its merge commit."""
        self.seed_develop()
        self.git(self.seed, "checkout", "-q", "-B", branch)
        for rel, text, role in commits:
            (self.seed / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.seed / rel).write_text(text)
            self.git(self.seed, "add", "-A")
            trailers = f"\n\nRole: {role}\nCo-Authored-By: QA <qa@example.invalid>" if role else ""
            self.git(self.seed, "commit", "-q", "-m", f"Change {rel}" + trailers)
        merge = self.merge_into("develop", branch, f"Merge pull request #{number} from o/{branch}")
        self.push_develop()
        return merge

    def test_a_pr_without_a_role_label_is_listed_with_its_commits_role_trailers(self):
        # #475 (deploy reviews, 12 flags): a PR without a role: label rendered as `(branch; )` although each of its
        # commits names a role. Its own commits' trailers fill in, unique and sorted; none at all says so.
        self.pr_with_commits(41, "codex/two-roles", [("lab/a.py", "A = 1\n", "backend-engineer"),
                                                     ("lab/b.py", "B = 1\n", "qa-engineer"),
                                                     ("lab/c.py", "C = 1\n", "backend-engineer")])
        self.pr_with_commits(42, "codex/no-trailer", [("lab/d.py", "D = 1\n", None)])
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("- #41 PR 41 (`codex/two-roles`; backend-engineer, qa-engineer)\n", self.out)
        self.assertIn("- #42 PR 42 (`codex/no-trailer`; no role)\n", self.out)
        self.assertNotIn("; )", self.out)

    def test_a_role_label_still_decides_over_the_trailers(self):
        merge = self.pr_with_commits(43, "codex/labelled", [("lab/a.py", "A = 1\n", "backend-engineer")])
        row = self.pull_row(43, merge, "develop", "codex/labelled")
        row["labels"] = [{"name": "role:quant-researcher"}, {"name": "qa:pass"}]
        self.state["pulls_override"] = {merge: [row]}
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn("- #43 PR 43 (`codex/labelled`; quant-researcher)\n", self.candidate_notes())
        self.assertIn("- #43 PR 43 (`codex/labelled`; quant-researcher)\n", self.release_pr_body())

    def test_the_notes_say_the_release_redeploys_and_which_watched_files_do_it(self):
        # #475: the notes never said whether production redeploys (a hand-written note said it would not while the bot
        # restarted). The line comes from deploy.yml's on.push.paths over what ships, the marker included (#1605).
        self.develop_change("lab/x.py", "X = 2\n")
        self.develop_change("docs/notes.md", "more notes\n")
        line = ("**Redeploys: yes.** Production is rebuilt and the bot restarts: the deploy.yml paths "
                "match 1 changed file (`lab/x.py`), plus the `terminal/RELEASE` marker.")
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn(line, self.out)
        self.assertEqual(self.run_release(), 0, self.out)
        self.assertIn(line + "\n\n## Pull requests in this release", self.candidate_notes())
        self.assertIn(line, self.release_pr_body())

    def test_a_forced_docs_release_redeploys_through_the_marker_only(self):
        self.develop_change("docs/notes.md", "more notes\n")
        self.assertEqual(self.run_release("--force-empty", "--reason", "ship the docs"), 0, self.out)
        self.assertIn("**Redeploys: yes**, through the `terminal/RELEASE` marker only: no other change in this release "
                      "matches the deploy.yml paths, so production is rebuilt and the bot restarts on "
                      "unchanged code.", self.candidate_notes())

    def test_the_redeploy_line_reads_the_candidates_deploy_workflow(self):
        # A candidate whose deploy.yml no longer watches terminal/** and a docs change: production would not
        # rebuild, and the notes say so instead of claiming a deploy.
        self.develop_change(".github/workflows/deploy.yml", deploy_yml(["lab/**"]))
        self.develop_change("docs/notes.md", "more notes\n")
        self.assertEqual(self.run_release("--dry-run"), 0, self.out)
        self.assertIn("nothing deployable", self.out)
        self.assertEqual(self.run_release("--dry-run", "--force-empty", "--reason", "docs"), 0, self.out)
        self.assertIn("**Redeploys: no.** No file in this release matches the deploy.yml paths", self.out)


class DeployWaitDocs(unittest.TestCase):
    """Deploy review 2026-10-09-1720, next change 4: the docs name the live wait release.sh uses (DEPLOY_WAIT) and leave
    its value to the script, and nothing still says the old "after 10 min"."""

    def test_the_docs_state_the_wait_release_sh_uses(self):
        root = RELEASE_SH.parent.parent
        process = " ".join((root / "docs/process/controls.md").read_text().split())
        self.assertIn("polls every `DEPLOY_POLL` seconds for up to `DEPLOY_WAIT` seconds", process)
        self.assertIn("DEPLOY_POLL=15", RELEASE_SH.read_text())
        ship = " ".join((root / ".claude/skills/deploy/SKILL.md").read_text().split())
        self.assertIn("If it prints DEPLOY NOT LIVE (after `DEPLOY_WAIT`, 20 min by default)", ship)
        for text in (process, ship):
            self.assertNotIn("after 10 min", text)


class ChangelogFragments(unittest.TestCase):
    """ops/changelog.py on its own, and the repo's own fragments (the ops suite in `ci` checks them)."""

    def setUp(self):
        sys.path.insert(0, str(CHANGELOG_PY.parent))
        import changelog
        self.c = changelog
        self.tmp = Path(tempfile.mkdtemp(prefix="changelog-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_the_repos_fragments_are_valid(self):
        self.assertEqual(self.c.problems(str(CHANGELOG_PY.parent.parent)), [])
        self.assertTrue((CHANGELOG_PY.parent.parent / "changelog.d/README.md").exists())

    def test_pr_titles_become_entries_and_a_pr_with_its_own_fragment_keeps_it(self):
        # Owner 2026-11-22 (simplification 9a): the release writes one entry per PR from its title.
        (self.tmp / "changelog.d").mkdir()
        (self.tmp / "changelog.d/claude-old-way.md").write_text("## Written the old way\n\nTried, result, decision.\n")
        (self.tmp / "CHANGELOG.md").write_text("# Changelog\n\n## 2026-11-20: Earlier\n")
        rows = self.tmp / "prs.tsv"
        day = 1795305600   # 2026-11-22 00:00 UTC
        rows.write_text(f"12\tclaude/new-way\t{day + 60}\tfeat(x):  quotes are   cached (#12)\n"
                        f"11\tclaude/old-way\t{day}\tfix(y): written the old way\n\n"
                        f"13\tcodex/z\t{day - 86400}\tdocs(z): a page\n")
        prs = self.c.read_prs(str(rows))
        self.assertEqual(prs[0], (12, "claude/new-way", day + 60, "feat(x): quotes are cached (#12)"))
        self.assertEqual([n for _, n, _ in self.c.pr_entries(prs, str(self.tmp))], ["#12", "#13"])
        self.assertEqual(sorted(self.c.apply(str(self.tmp), prs)), ["#12", "#13", "claude-old-way.md"])
        text = (self.tmp / "CHANGELOG.md").read_text()
        self.assertIn("## 2026-11-22: feat(x): quotes are cached (#12)\n", text)   # one (#12), spacing collapsed
        self.assertIn("## 2026-11-21: docs(z): a page (#13)\n", text)
        self.assertNotIn("(#11)", text)                                        # its fragment is its entry
        self.assertIn("## 2026-11-20: Earlier", text)
        self.assertFalse((self.tmp / "changelog.d/claude-old-way.md").exists())
        self.assertEqual(self.c.apply(str(self.tmp), []), [])                  # nothing left, nothing written

    def test_a_title_with_a_form_feed_or_line_separator_stays_one_row(self):
        # Risk review of #3220: str.splitlines() split rows on characters jq's @tsv leaves alone, and the fold crashed.
        rows = self.tmp / "prs.tsv"
        rows.write_text("7\tx/y\t1795305600\tfix(a): b\x0cc\u2028d\n", encoding="utf-8")
        self.assertEqual(self.c.read_prs(str(rows)), [(7, "x/y", 1795305600, "fix(a): b c d")])

    def test_parse_titles(self):
        self.assertEqual(self.c.parse("x.md", "## Title\n\nBody.\n"), ("Title", "Body."))
        self.assertEqual(self.c.parse("x.md", "# 2026-09-26: Title\nBody."), ("Title", "Body."))
        self.assertEqual(self.c.parse("ops-pr-churn.md", "Body only.\n"), ("ops-pr-churn", "Body only."))
        self.assertEqual(self.c.parse("x.md", "##\n\nBody."), ("x", "Body."))

    def test_problems_name_empty_and_bad_names(self):
        d = self.tmp / "changelog.d"
        d.mkdir()
        (d / "README.md").write_text("")                  # never a fragment
        (d / "ok.md").write_text("## A title\n\nTried, result, decision.\n")
        (d / "empty.md").write_text("## Title only\n")
        (d / "bad name.md").write_text("## A title\n\nTried, result, decision.\n")
        (d / "notes.txt").write_text("")                  # not .md: ignored
        self.assertEqual(self.c.fragments(str(self.tmp)), ["bad name.md", "empty.md", "ok.md"])
        found = self.c.problems(str(self.tmp))
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("bad name.md" in p for p in found) and any("empty.md: no paragraph" in p for p in found))

    @unittest.skipUnless(SYMLINKS and hasattr(os, 'mkfifo'), 'needs symlinks and fifos (not on Windows)')
    def test_only_regular_files_are_fragments(self):
        # Risk review of #78 (B2): symlinks (to a file outside changelog.d, or to another fragment), directories and
        # fifos are never read or folded; --check and --apply refuse them.
        d = self.tmp / "changelog.d"
        d.mkdir()
        (self.tmp / ".env.local").write_text("ALPACA_SECRET=do-not-publish\n")
        (d / "ok.md").write_text("## OK\n\nPara.\n")
        os.symlink("../.env.local", d / "outside.md")
        os.symlink("ok.md", d / "twin.md")
        (d / "dir.md").mkdir()
        os.mkfifo(d / "pipe.md")
        self.assertEqual(self.c.fragments(str(self.tmp)), ["ok.md"])
        self.assertEqual(self.c.irregular(str(self.tmp)),
                         [("dir.md", "directory"), ("outside.md", "symlink"), ("pipe.md", "fifo"), ("twin.md", "symlink")])
        found = self.c.problems(str(self.tmp))
        for name, kind in (("outside.md", "symlink"), ("twin.md", "symlink"), ("dir.md", "directory"),
                           ("pipe.md", "fifo")):
            self.assertTrue(any(p.startswith(f"changelog.d/{name}: is a {kind}") for p in found), (name, found))
        with self.assertRaises(ValueError):
            self.c.apply(str(self.tmp))
        self.assertFalse((self.tmp / "CHANGELOG.md").exists())
        self.assertTrue((d / "ok.md").exists() and os.path.islink(d / "outside.md"))
        with self.assertRaises(OSError):                     # read() never follows a link, whoever calls it
            self.c.read(str(d / "outside.md"))
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.c.main(["--check"]), 1)
                self.assertEqual(self.c.main(["--apply"]), 1)
        finally:
            os.chdir(cwd)
        self.assertNotIn("do-not-publish", out.getvalue())
        self.assertFalse((self.tmp / "CHANGELOG.md").exists())

    @unittest.skipUnless(SYMLINKS, 'needs symlinks (Windows refuses them without Developer Mode)')
    def test_in_a_git_repo_only_tracked_fragments_count(self):
        # QA review of #78 (D3): an untracked draft next to the tracked fragments is never listed or folded.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        run = lambda *a: subprocess.run(["git", *a], cwd=self.tmp, env=env, check=True,  # noqa: E731
                                        capture_output=True, text=True)
        run("init", "-q")
        gitquiet.quiet(run)
        d = self.tmp / "changelog.d"
        d.mkdir()
        (d / "tracked.md").write_text("## T\n\nPara.\n")
        run("add", "changelog.d/tracked.md")
        (d / "draft.md").write_text("## Draft\n\nNot reviewed.\n")
        os.symlink("tracked.md", d / "untracked-link.md")
        self.assertEqual(self.c.fragments(str(self.tmp)), ["tracked.md"])
        self.assertEqual(self.c.irregular(str(self.tmp)), [])
        self.assertEqual(self.c.apply(str(self.tmp)), ["tracked.md"])
        self.assertNotIn("Not reviewed", (self.tmp / "CHANGELOG.md").read_text())
        self.assertTrue((d / "draft.md").exists())

    def test_apply_without_a_header_or_a_changelog(self):
        d = self.tmp / "changelog.d"
        d.mkdir()
        (d / "x.md").write_text("## X\n\nPara.\n")
        self.assertEqual(self.c.apply(str(self.tmp)), ["x.md"])   # not a git repo: dated today, still folded
        text = (self.tmp / "CHANGELOG.md").read_text()
        self.assertTrue(text.startswith("# Changelog\n\n## 20") and text.endswith(": X\n\nPara.\n"), text)
        self.assertEqual(list(d.iterdir()), [])
        self.assertEqual(self.c.apply(str(self.tmp)), [])          # nothing left: nothing written
        self.assertEqual((self.tmp / "CHANGELOG.md").read_text(), text)

    def test_apply_drops_entries_older_than_keep_days(self):
        # #2287: nothing pruned CHANGELOG.md, which grew to 278 KB of the 300 KB cap (ops/tests/test_repo_budget.py).
        d = self.tmp / "changelog.d"
        d.mkdir()
        (d / "new.md").write_text("## New\n\nPara.\n")
        today = time.strftime("%Y-%m-%d", time.gmtime())
        recent = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 5 * 86400))
        (self.tmp / "CHANGELOG.md").write_text(f"# Changelog\n\n## {recent}: Recent\n\nKept.\n\n## Undated\n\nKept "
                                               "too.\n\n## 2020-01-01: Old\n\nDropped.\n")
        self.assertEqual(self.c.apply(str(self.tmp)), ["new.md"])
        text = (self.tmp / "CHANGELOG.md").read_text()
        self.assertIn(f"## {today}: New", text)
        self.assertIn("Kept.", text)
        self.assertIn("Kept too.", text)
        self.assertNotIn("Dropped.", text)
        self.assertTrue(text.endswith("\n\n" + self.c.OLDER + "\n"), text)
        self.assertEqual(self.c.prune(text), text)                  # a second release keeps one pointer line

    # -- #478: content rules (deploy reviews: branch-name titles, no tried/result/decision, stale status) ---------
    GOOD = "Tried: caching quotes. Result: one read a cycle. Decision: kept."

    def content(self, name, text):
        return self.c.content_problems(name, text)

    def test_a_fragment_titled_with_its_branch_is_refused(self):
        for name, text in (("codex-foo-bar.md", self.GOOD),                       # no title line: the file name
                           ("codex-foo-bar.md", "## codex/foo-bar\n\n" + self.GOOD),
                           ("codex-foo-bar.md", "## Codex-Foo-Bar\n\n" + self.GOOD),
                           ("x.md", "## `frontend-chart-source-bars-230`\n\n" + self.GOOD),   # any one-token slug
                           ("70.md", "## 70\n\n" + self.GOOD),
                           ("x.md", "##\n\n" + self.GOOD)):                         # an empty title: the file name
            found = self.content(name, text)
            self.assertEqual(len(found), 1, (name, text, found))
            self.assertIn("titled with its branch or file name", found[0])
        for title in ("Foo quotes are cached for one cycle (#70)", "etf-tsmom-ls: capped at 10%", "X",
                      "2026-09-26: Dated title"):
            self.assertEqual(self.content("codex-foo-bar.md", f"## {title}\n\n" + self.GOOD), [], title)

    def test_a_fragment_longer_than_three_lines_is_refused(self):
        self.assertEqual(self.content("x.md", "## A title\n\nChanged a thing."), [])
        long = "word " * 100
        found = self.content("x.md", "## A title\n\n" + long)
        self.assertEqual(len(found), 1, found)
        self.assertIn("the paragraph is 499 characters; keep it to 400", found[0])
        self.assertEqual(self.content("x.md", "## A title\n\n" + "word\n" * 80), [])  # spacing collapsed: 399

    # Stale status wording, each taken from a fragment folded before #478 (or a merged PR body it was flagged in).
    STALE_WORDING = (
        "Decision: kept as a draft for a strict risk review.",
        "Decision: draft for a strict risk review (a security path).",
        "Decision: ship as a draft for QA and RISK.",
        "Result: draft #375, not merged or deployed.",
        "Not run: the full suites, the terminal suite, any network.",
        "The full `tests/` and `ops/` suites, the Docker build and CI on 3.12 were not run.",
        "The other suites were not run locally.",
        "Hosted CI has not run yet.",
        "`tests/test_fill_splits.py` was written but **NOT RUN** (owner rule).",
        "Decision: pending review of the diff in `lab/results/` on this PR.",
        "Decision: pending the\nreviewer's re-review and a read of the billing UI.",
        "hosted CI and staging visual QA remain pending.",
        "No tests were repeated, and formal risk review remains pending.",
        "Browser validation is pending the reviewed hosted dispatch.",
        "focused execution is pending.",
        "Pristine integrated-tree/CI evidence still pending.",
        "This is source evidence only, separate from the pending formal gated risk verdict.",
        "A delta RISK review is pending.",
        "Keep #6 open, pending QA and the risk review.",
        "Use hosted CI for execution and retain the existing checks.",
        "Execution is deferred to hosted CI under the local resource restriction.",
        "Tests await hosted CI under the local resource restriction.",
        "Hosted CI is required before this merges.",
        "This draft has been refreshed with develop.",
        "Keep this PR draft until its gated review/CI turn.",
        "CI not dispatched by this task; PR stays draft.",
        "Node suites: not run. No `terminal/static` file is touched.",
        "- [ ] Full `ci` suites: at landing (the PR is a draft).",
    )
    # Domain uses and quoted, coded or marked text: never stale (#478 checked them against every folded fragment).
    NOT_STALE = (
        "Decision: FAIL at the develop bar and the holdout is not run, as pre-registered.",
        "Both experiments stop at the develop bar (DSR below 0.90) and their holdouts were not run.",
        "Decision: FAIL at the develop bar, holdout not run, nothing trades (`live = false`).",
        "It reports `signal`, pending, `rebalance` and `next_rebalance`; pending compares targets.",
        "Since the oldest pending order, an order whose fee sat past the first page was missed.",
        "A first HTTP 401 stops polling and pending retries.",
        "History snapshots preserve focused summaries, lookup drafts and caret positions.",
        "Raised the WIP limit from 3 to 10 open feature PRs per role, drafts included.",
        "Agents open PRs as drafts and mark them ready on hand-off.",
        "A skipped `ci` (the draft's) still doesn't count, so the draft protection holds.",
        "ops/jobs/alerts.py says the trader and account job have not run cleanly.",
        "The deployment record is written after /healthz is live, not run on push.",
        "Pinned the fixture clock after hosted CI crossed the day boundary.",
        "Whether a forced look should count as contaminated or fail the verdict is left pending the owner.",
        "Kills and stops say only what their source proves (a sleeve kill's flatten is pending).",
        "An idea is pending until its order fills; a pending AI idea is dropped at the end of its day.",
        "An order's execution is pending until the fill arrives.",
        "The scanner's verdict stays pending until 50 bets settle.",
        "An unticked box passes only when marked `(follow-up #N)` or (pending: Claude, at landing).",
        "That entry says the test was \"never executed\" and \"NOT RUN\"; CI ran it.",
        "A comment <!-- CI pending, not run locally --> is not shown.",
        "```\nsuites: not run\nCI pending\n```",
        "Hosted CI: run 36342324171 ran the full suites, 1,388 tests OK.",
    )

    def test_stale_status_wording_is_refused(self):
        for sentence in self.STALE_WORDING:
            text = f"## A title\n\n{self.GOOD}\n{sentence}\n"
            found = self.content("x.md", text)
            self.assertEqual(len(found), 1, (sentence, found))
            self.assertTrue(found[0].startswith("changelog.d/x.md:4: stale status wording in "), found)
        found = self.content("feat-split-capture.md", "## Draft: queue one record per fill split\n\n" + self.GOOD)
        self.assertEqual([f.split(" in ")[0] for f in found], ["changelog.d/feat-split-capture.md:1: stale status "
                                                               "wording"])   # a "Draft:" title

    def test_domain_uses_and_quoted_text_are_not_stale(self):
        for sentence in self.NOT_STALE:
            self.assertEqual(self.content("x.md", f"## A title\n\n{self.GOOD}\n\n{sentence}\n"), [], sentence)

    def test_mechanism_descriptions_in_the_docs_are_not_stale(self):
        # Review of #676: the free word after "pending" took a conjunction ("pending until risk"), and a bare "pending
        # review" counted after any word. Both sentences below are in today's docs and describe a mechanism, not a PR.
        for sentence in ("`review-gates` goes back to pending until risk reviews again.",          # docs/process/controls.md
                         "An unfamiliar message remains inconclusive pending review.",              # docs/architecture/venues.md
                         "Orders stay pending until risk checks pass; ideas stay pending once QA flags them.",
                         "The paper fill is pending if CI-built images lag."):
            self.assertEqual(self.content("x.md", f"## A title\n\n{self.GOOD}\n\n{sentence}\n"), [], sentence)
        root = CHANGELOG_PY.parent.parent
        for doc, words in (("docs/process/controls.md", "pending until risk reviews again"),
                           ("docs/architecture/venues.md", "inconclusive pending review")):
            listed = [line for _, line in self.c.stale_status((root / doc).read_text())]
            self.assertFalse([line for line in listed if words in line], (doc, listed))
        # the PR's own status stays stale, with or without a free word, after a status verb, label or clause break
        for sentence in ("Decision: keep, pending review.", "The eleventh fixture remains pending review.",
                         "Status: pending review.", "Kept (pending review).", "- [ ] pending review",
                         "Keep it, pending the review.", "Merged pending Codex review.", "Keep, pending re-review.",
                         "Merge pending on CI.", "Verification pending at landing.", "Keep, pending for review."):
            found = self.content("x.md", f"## A title\n\n{self.GOOD}\n{sentence}\n")
            self.assertEqual(len(found), 1, (sentence, found))
            self.assertIn("stale status wording", found[0])

    def test_ci_green_clears_only_its_own_sentence_and_never_when_negated(self):
        # Review of #676: "CI ... green/passed" anywhere on a PR body line hid every stale phrase on it, negated or not.
        listed = ("CI is not green yet; the risk review is pending.",
                  "Hosted CI has not passed; tests are not run locally.",
                  "CI pending until green.",
                  "CI hasn't passed, QA pending.",
                  "QA pending, CI green on the merge ref; the risk review is pending.",   # one cleared, one not
                  # #550's body (line 26, shortened): the CI clause is a sentence of its own
                  "Both commits have Role trailers. Hosted CI is green at81b1a7e (run37293861252); combined staging "
                  "acceptance remains pending.")
        for line in listed:
            self.assertEqual(self.c.stale_status(line, evidenced_ok=True), [(1, line)], line)
        cleared = ("Risk review pending, CI passed on the merge ref.",
                   "- [x] CI pending, then green: https://github.com/o/r/actions/runs/9",
                   "- [x] Suites not run locally; merged as 1426fbd",
                   # #647's corrected item: the run link and sha were appended after a later sentence
                   "- [x] Full `tests` suites: not run locally (pending: Claude, at landing via CI). Drafts run no CI.: "
                   "https://github.com/o/r/actions/runs/37665426011, merged as b59368a.")
        for line in cleared:
            self.assertEqual(self.c.stale_status(line, evidenced_ok=True), [], line)
            self.assertTrue(self.c.stale_status(line), line)          # a fragment gets no such pass
        rc, lines = self.c.stale_prs([550], lambda n: listed[-1] + "\n")
        self.assertEqual((rc, lines[1]), (1, f'- #550: "{listed[-1]}"'))

    def test_stale_status_names_the_line_a_phrase_starts_on(self):
        text = "## T\n\nTried a.\nResult b, and the suites\nwere not run locally.\n\nDecision: pending\nQA.\n"
        self.assertEqual(self.c.stale_status(text), [(4, "Result b, and the suites"), (7, "Decision: pending")])
        self.assertEqual(self.c.stale_status("CI\n\npending"), [])        # never across a blank line
        # GitHub serves bodies with CRLF line ends (and a lone CR inside a comment must not shift the line numbers)
        self.assertEqual(self.c.stale_status("x\r\n<!-- a\rb -->\r\nCI pending\r\n"), [(4, "CI pending")])
        long = "  " + "word " * 50 + "and the risk review is pending, see above " + "tail " * 30
        [(n, shown)] = self.c.stale_status(long)                       # a long line is shown from near the phrase
        self.assertTrue(shown.startswith("...") and "risk review is pending" in shown[:self.c.SNIPPET], shown)

    def test_check_refuses_each_rule_and_names_the_file(self):
        d = self.tmp / "changelog.d"
        d.mkdir()
        (d / "ok.md").write_text("## A title\n\n" + self.GOOD + "\n")
        (d / "codex-x.md").write_text(self.GOOD + "\n")
        (d / "long.md").write_text("## A title\n\n" + "word " * 100 + "\n")
        (d / "stale.md").write_text("## A title\n\n" + self.GOOD + " The other suites were not run locally.\n")
        found = self.c.problems(str(self.tmp))
        self.assertEqual([p.split(":")[0] for p in found],
                         ["changelog.d/codex-x.md", "changelog.d/long.md", "changelog.d/stale.md"], found)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.c.main(["--check"]), 1)
                self.assertEqual(self.c.main(["--apply"]), 1)      # --apply refuses what --check refuses
        finally:
            os.chdir(cwd)
        self.assertIn("changelog.d/stale.md:3: stale status wording", out.getvalue())
        self.assertFalse((self.tmp / "CHANGELOG.md").exists())

    # -- already folded (deploy reviews 2026-10-09 13:01 and 14:06): a release folded #778's fragment and deleted it,
    # #791's back-merge brought the file back, and release 11:24 folded it a second time. -------------------------
    TITLE_778 = "Valuation records receipt the price basis of their marks (#778)"
    PARA_778 = ("Tried: every new record carries `marks_basis`. Result: three open sessions record the factor.\n"
                "Decision: kept display only.")
    FOLDED = (f"# Changelog\n\n## 2026-10-09: {TITLE_778}\n\n{PARA_778}\n\n"
              "## 2026-10-08: Older entry\n\nTried: x. Result: y. Decision: z.\n")

    def in_tmp(self, *argv):
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = self.c.main(list(argv))
        finally:
            os.chdir(cwd)
        return rc, out.getvalue()

    def test_entries_key_each_heading_by_title_and_paragraph(self):
        text = (self.FOLDED.replace("\n", "\r\n", 3)
                + "## 2026-10-07: Multi\n\nTried: a.\n\n### Detail\n\nResult: b. Decision: c.")
        self.assertEqual(self.c.entries(text), [
            (3, f"2026-10-09: {self.TITLE_778}", (self.TITLE_778.casefold(), " ".join(self.PARA_778.split()))),
            (8, "2026-10-08: Older entry", ("older entry", "Tried: x. Result: y. Decision: z.")),
            (11, "2026-10-07: Multi", ("multi", "Tried: a. ### Detail Result: b. Decision: c."))])
        self.assertEqual(self.c.entries("# Changelog\n"), [])

    def test_a_fragment_already_folded_is_refused_naming_the_fragment_and_the_entry(self):
        (self.tmp / "CHANGELOG.md").write_text(self.FOLDED)
        d = self.tmp / "changelog.d"
        d.mkdir()
        # The same entry, rewrapped, with a date prefix and other case in the title: still the same entry.
        again = f"## 2026-10-10: {self.TITLE_778.upper()}\n\n" + " ".join(self.PARA_778.split()).replace(". ", ".\n") + "\n"
        (d / "backend-778-marks-basis.md").write_text(f"## {self.TITLE_778}\n\n{self.PARA_778}\n")
        (d / "again.md").write_text(again)
        (d / "new.md").write_text("## A new title\n\n" + self.GOOD + "\n")
        self.assertEqual(self.c.already_folded(str(self.tmp)),
                         [("again.md", 3, f"2026-10-09: {self.TITLE_778}"),
                          ("backend-778-marks-basis.md", 3, f"2026-10-09: {self.TITLE_778}")])
        found = self.c.problems(str(self.tmp))
        self.assertEqual(len(found), 2, found)
        self.assertTrue(found[1].startswith(
            f"changelog.d/backend-778-marks-basis.md: already folded: CHANGELOG.md:3 ('## 2026-10-09: {self.TITLE_778}')"
            " has the same title and paragraph"), found[1])
        self.assertIn("`git rm changelog.d/backend-778-marks-basis.md`", found[1])
        for argv in (["--check"], ["--apply"]):
            rc, out = self.in_tmp(*argv)
            self.assertEqual(rc, 1, argv)
            self.assertIn("changelog.d/again.md: already folded: CHANGELOG.md:3", out)
        with self.assertRaisesRegex(ValueError, r"changelog\.d/again\.md \(line 3\), "
                                                r"changelog\.d/backend-778-marks-basis\.md \(line 3\)"):
            self.c.apply(str(self.tmp))
        self.assertEqual((self.tmp / "CHANGELOG.md").read_text(), self.FOLDED)    # nothing folded, nothing deleted
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["again.md", "backend-778-marks-basis.md", "new.md"])

    def test_a_different_paragraph_or_title_still_folds(self):
        self.c.KEEP_DAYS, keep = 10 ** 5, self.c.KEEP_DAYS        # the 2026-10-09 entry must outlive the prune
        self.addCleanup(setattr, self.c, "KEEP_DAYS", keep)
        (self.tmp / "CHANGELOG.md").write_text(self.FOLDED)
        d = self.tmp / "changelog.d"
        d.mkdir()
        para = " ".join(self.PARA_778.split())
        fragments = {
            "same-title.md": f"## {self.TITLE_778}\n\n{para} A follow-up adds the factor.\n",   # paragraph differs
            "similar-title.md": f"## {self.TITLE_778.replace('#778', '#784')}\n\n{para}\n",     # title differs
            "fewer-words.md": f"## {self.TITLE_778}\n\n{para.replace(' display only', '')}\n",
            "crossed.md": f"## {self.TITLE_778}\n\nTried: x. Result: y. Decision: z.\n",      # another entry's text
            "case.md": f"## {self.TITLE_778}\n\n{para.replace('Decision: kept', 'Decision: Kept')}\n",
        }
        for name, text in fragments.items():
            (d / name).write_text(text)
        self.assertEqual(self.c.already_folded(str(self.tmp)), [])
        self.assertEqual(self.c.problems(str(self.tmp)), [])
        self.assertEqual(sorted(self.c.apply(str(self.tmp))), sorted(fragments))
        text = (self.tmp / "CHANGELOG.md").read_text()
        self.assertEqual(text.count(f": {self.TITLE_778}\n"), 5)        # the four new same-title entries and the old one
        self.assertTrue(text.endswith(self.FOLDED[len("# Changelog\n\n"):]), text)

    def test_a_fragment_brought_back_after_its_fold_is_never_folded_twice(self):
        d = self.tmp / "changelog.d"
        d.mkdir()
        fragment = f"## {self.TITLE_778}\n\n{self.PARA_778}\n"
        (d / "backend-778-marks-basis.md").write_text(fragment)
        self.assertEqual(self.c.apply(str(self.tmp)), ["backend-778-marks-basis.md"])     # the 09:37 release
        once = (self.tmp / "CHANGELOG.md").read_text()
        (d / "backend-778-marks-basis.md").write_text(fragment)                           # the back-merge
        rc, out = self.in_tmp("--check")
        self.assertEqual(rc, 1)
        self.assertIn("changelog.d/backend-778-marks-basis.md: already folded: CHANGELOG.md:3", out)
        with self.assertRaises(ValueError):                                                # the 11:24 release
            self.c.apply(str(self.tmp))
        self.assertEqual((self.tmp / "CHANGELOG.md").read_text(), once)
        self.assertEqual(once.count(self.TITLE_778), 1)

    def test_the_repos_changelog_has_no_entry_twice(self):
        # #778's entry was there twice (lines 19 and 23) until this check landed; keep it at one.
        seen, twice = {}, []
        for line, heading, key in self.c.entries((CHANGELOG_PY.parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")):
            if key in seen:
                twice.append((seen[key], line, heading))
            seen.setdefault(key, line)
        self.assertEqual(twice, [])

    LEGACY = {"codex-execution-expired-plans-641", "frontend-chart-source-bars-230",
              "frontend-execution-concentration-538", "frontend-settings-venue-answer-538"}

    def test_the_newest_changelog_entries_pass_except_the_known_branch_titled_ones(self):
        # #478: the rules must not refuse today's valid content. Of the newest 30 entries in CHANGELOG.md when they
        # landed, only these four Astra/Codex-path entries fail (branch title, no tried/result/decision), never for
        # stale wording. Later releases fold only fragments that passed --check, so the set can only shrink.
        text = (CHANGELOG_PY.parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
        entries = re.split(r"(?m)^## (?=\d{4}-\d{2}-\d{2}: )", text)[1:31]
        self.assertEqual(len(entries), 30)
        failed = {}
        for i, entry in enumerate(entries):
            head, _, body = entry.partition("\n")
            found = [f for f in self.content(f"entry-{i}.md", f"## {head}\n\n{body.strip()}\n")
                     if "the paragraph is" not in f]   # the length cap (2026-10-14) applies to new fragments only
            if found:
                failed[self.c.parse("x.md", "## " + head)[0]] = found
        self.assertLessEqual(set(failed), self.LEGACY, failed)
        for title, found in failed.items():
            self.assertFalse(any("stale status" in f for f in found), found)

    def test_stale_prs_lists_body_lines_and_never_passes_an_unread_body(self):
        bodies = {12: "## Tests\n\nThe full suite was not run locally; CI runs it at landing.\n"
                      "- [x] CI pending, then green: https://github.com/o/r/actions/runs/9\n"
                      "- [x] Suites not run locally; merged as 1426fbd\n"
                      "- [ ] Owner sign-in (pending: the owner)\n",
                  13: "Closes #77 when QA is pending; @claude look.\n",
                  14: "",
                  15: None}

        def fetch(n):
            if bodies.get(n, "") is None:
                raise RuntimeError("gh: Server Error (HTTP 502)")
            return bodies.get(n, "")
        rc, lines = self.c.stale_prs([12, 13, 14, 15], fetch)
        self.assertEqual(rc, 1)
        self.assertEqual(lines[0], "stale status: 3 lines in the bodies of #12, #13, #14, #15:")
        self.assertEqual(lines[1:4], [
            '- #12: "The full suite was not run locally; CI runs it at landing."',
            '- #13: "C\u200bloses #77 when QA is pending; @\u200bclaude look."',
            "- #15: cannot read the PR body (gh: Server Error (HTTP 502)), so its status lines are unchecked"])
        self.assertEqual(lines[-1], self.c.STALE_FIX)
        self.assertEqual(len(lines), 5)
        rc, lines = self.c.stale_prs([14], fetch)
        self.assertEqual((rc, lines), (0, ["stale status: #14: no body line calls its checks pending, not run, a "
                                           "draft or waiting for hosted CI"]))
        long = "Hosted CI is required. " + "x" * 400
        rc, lines = self.c.stale_prs([16], lambda n: long)
        self.assertEqual(len(lines[1]), len('- #16: ""') + self.c.SNIPPET)

    def test_the_stale_prs_command_line(self):
        calls = []

        def fetch(n):
            calls.append(n)
            return "CI pending\n" if n == 7 else ""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.c.main(["--stale-prs", "7", "8", "7"], fetch=fetch), 1)
        self.assertEqual(calls, [7, 8])                               # each PR once, in order
        self.assertIn('- #7: "CI pending"', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            for argv in (["--stale-prs"], ["--stale-prs", "x"], ["--stale-prs", "-1"], ["--stale-prs", "\u0661"]):
                self.assertEqual(self.c.main(argv, fetch=fetch), 2, argv)
        self.assertEqual(calls, [7, 8])



class ReleaseNotesHelper(unittest.TestCase):
    """ops/release_notes.py on its own (#475): the watch matcher behind the "nothing deployable" gate, the notes'
    Redeploys line and each PR's roles."""

    @staticmethod
    def inline_watched(f, pats):
        """The matcher release.sh carried inline before #475, verbatim: the helper must agree with it everywhere."""
        hit = False
        for p in pats:
            if fnmatch.fnmatch(f, p.lstrip("!").lstrip("/").replace("**", "*")):
                hit = not p.startswith("!")
        return hit

    PATHS = ("lab/x.py", "lab/venues/okx.py", "lab/forecasts", "lab/forecasts/forecasts.json",
             "lab/forecasts/archive/old.json", "terminal/RELEASE", "terminal/static/app.js", "tests/test_x.py",
             "requirements.txt", "requirements-test.txt", "ops/jobs/alerts.py", "ops/release.sh", "Dockerfile",
             "x/Dockerfile", ".dockerignore", ".github/workflows/deploy.yml", "AGENTS.md", "docs/decisions/LEDGER.md",
             "docs/decisions/0001.md", "docs/x.md",
             "docs/releases/2026-10-06-1200.md", "CHANGELOG.md", "changelog.d/ops-x.md", "README.md", "lab.py")

    def setUp(self):
        self.pats = rn.load_patterns(str(RELEASE_SH.parent.parent / ".github" / "workflows" / "deploy.yml"))

    def test_expired_lists_notes_older_than_keep_days_before_the_newest(self):
        d = Path(tempfile.mkdtemp(prefix="notes-"))
        self.addCleanup(shutil.rmtree, d, True)
        for name in ("2026-10-01-0900.md", "2026-10-27-2359.md", "2026-10-28-0000.md", "2026-11-11-1753.md",
                     "README.md", "2026-01-01.md"):
            (d / name).write_text("x")
        self.assertEqual(rn.expired(str(d), 14), [f"{d}/2026-10-01-0900.md", f"{d}/2026-10-27-2359.md"])
        self.assertEqual(rn.expired(str(d / "missing")), [])
        self.assertEqual(rn.KEEP_DAYS, wiki.DAYS)                    # the wiki's Changes page covers the same window

    def run_cli(self, *args, stdin=""):
        r = subprocess.run([sys.executable, str(RELEASE_NOTES_PY), *args], input=stdin, capture_output=True, text=True)
        return r.returncode, r.stdout

    def test_the_repos_deploy_workflow(self):
        for f in ("lab/x.py", "lab/venues/okx.py", "terminal/RELEASE", "requirements.txt", "requirements.lock", "ops/jobs/alerts.py",
                  "Dockerfile", "AGENTS.md", "docs/decisions/LEDGER.md"):   # #1935: a ledger-only release redeploys
            self.assertTrue(rn.watched(f, self.pats), f)
        for f in ("lab/forecasts/forecasts.json", "lab/forecasts/archive/old.json", "docs/x.md", "docs/decisions/0001.md",
                  "docs/releases/2026-10-06-1200.md", "ops/release.sh",
                  "CHANGELOG.md", "changelog.d/ops-x.md", "tests/test_x.py"):
            self.assertFalse(rn.watched(f, self.pats), f)

    def test_the_workflow_parser_reads_only_on_push_paths(self):
        text = (deploy_yml(["lab/**", "!lab/forecasts/**", "Dockerfile"])
                + "jobs:\n  x:\n    paths:\n      - nope\n")
        self.assertEqual(rn.parse_push_paths(text), ["lab/**", "!lab/forecasts/**", "Dockerfile"])
        same_indent = 'on:\n  push:\n    branches: [main]\n    paths:\n    - "lab/**"  # code\n    - \'x.py\'\n'
        self.assertEqual(rn.parse_push_paths(same_indent), ["lab/**", "x.py"])
        for broken in ("", "on:\n  push:\n    branches: [main]\n", "on:\n  pull_request:\n    paths:\n      - a\n"):
            with self.assertRaises(ValueError):
                rn.parse_push_paths(broken)

    def test_the_matcher_is_the_one_release_sh_carried(self):
        # A move, not a change of rules: the gate refuses and passes exactly what it did before #475.
        for pats in (self.pats, ["lab/**", "!lab/a/**"], ["!lab/a/**", "lab/**"], ["/terminal/**"], ["**", "!docs/**"],
                     ["*.md", "!docs/*.md"], ["Dockerfile"], []):
            for f in self.PATHS:
                self.assertEqual(rn.watched(f, pats), self.inline_watched(f, pats), (f, pats))

    def test_deployable_keeps_the_input_order_and_drops_blanks(self):
        self.assertEqual(rn.deployable(["terminal/t.py", "", "docs/x.md", "lab/a.py"], self.pats),
                         ["terminal/t.py", "lab/a.py"])
        self.assertEqual(rn.deployable(["docs/x.md", "lab/forecasts/forecasts.json"], self.pats), [])

    def test_the_redeploy_line(self):
        yes = rn.redeploy_line(["docs/x.md", "lab/a.py", "terminal/t.py", "terminal/RELEASE", "lab/a.py"], self.pats)
        self.assertEqual(yes, "**Redeploys: yes.** Production is rebuilt and the bot restarts: the deploy.yml "
                              "paths match 2 changed files (`lab/a.py`, `terminal/t.py`), plus the "
                              "`terminal/RELEASE` marker.")
        self.assertTrue(rn.redeploy_line(["lab/a.py"], self.pats).endswith("match 1 changed file (`lab/a.py`)."))
        self.assertTrue(rn.redeploy_line(["docs/x.md", "terminal/RELEASE"], self.pats).startswith(
            "**Redeploys: yes**, through the `terminal/RELEASE` marker only:"))
        for files, pats in ((["docs/x.md", "lab/forecasts/forecasts.json"], self.pats),
                            (["terminal/RELEASE"], ["lab/**"]), ([], self.pats)):
            self.assertTrue(rn.redeploy_line(files, pats).startswith("**Redeploys: no.**"), files)

    def test_a_long_release_names_ten_watched_files_and_counts_the_rest(self):
        files = [f"lab/m{i:02d}.py" for i in range(13)] + ["terminal/RELEASE"]
        line = rn.redeploy_line(files, self.pats)
        self.assertIn("match 13 changed files (`lab/m00.py`, ", line)
        self.assertIn("`lab/m09.py` and 3 more), plus the `terminal/RELEASE` marker.", line)
        self.assertNotIn("lab/m10.py", line)

    def test_pr_roles(self):
        trailers = "backend-engineer\n\nqa-engineer\n backend-engineer \n\n"
        self.assertEqual(rn.pr_roles("", trailers), "backend-engineer, qa-engineer")
        self.assertEqual(rn.pr_roles("risk-officer", trailers), "risk-officer")      # a label decides
        self.assertEqual(rn.pr_roles("  ", ""), "no role")
        # Only plain role names render: `(branch; roles)` must stay parseable (lab/desk/journal.py _RELEASE_PR).
        self.assertEqual(rn.pr_roles("", "x) [y](z)\nrelease manager\nrelease-manager\n"), "release-manager")

    def test_the_command_line(self):
        rj = Path(tempfile.mkdtemp(prefix="release-notes-test-")) / "deploy.yml"
        self.addCleanup(shutil.rmtree, rj.parent, True)
        rj.write_text(deploy_yml(["lab/**", "terminal/**"]) + "  pull_request:\n    paths:\n      - '**'\n")
        files = "docs/x.md\nlab/a.py\n\nterminal/RELEASE\n"
        self.assertEqual(self.run_cli("watched", "--workflow", str(rj), stdin=files),
                         (0, "lab/a.py\nterminal/RELEASE\n"))
        self.assertEqual(self.run_cli("watched", "--workflow", str(rj), stdin="docs/x.md\n"), (0, ""))
        rc, out = self.run_cli("redeploys", "--workflow", str(rj), stdin="docs/x.md\n")   # on.push only
        self.assertEqual((rc, out.startswith("**Redeploys: no.**")), (0, True))
        self.assertEqual(self.run_cli("roles", "role-a, role-b", "HEAD~1..HEAD"), (0, "role-a, role-b\n"))
        for bad in ((), ("watched", "--workflow"), ("watched", "extra"), ("roles", "x"), ("nope",)):
            self.assertEqual(self.run_cli(*bad)[0], 2, bad)
        # A workflow without on.push.paths fails loudly rather than reading as "nothing deployable".
        rj.write_text("on:\n  workflow_dispatch:\n")
        self.assertEqual(self.run_cli("watched", "--workflow", str(rj), stdin="lab/a.py\n")[0], 1)


class _Recorder(unittest.TestResult):
    """What one test reports, recorded so its outcome can be replayed onto the runner's result in suite order."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def startTest(self, test):
        self.calls.append(("startTest", (test,)))

    def stopTest(self, test):
        self.calls.append(("stopTest", (test,)))

    def addSuccess(self, test):
        self.calls.append(("addSuccess", (test,)))

    def addFailure(self, test, err):
        self.calls.append(("addFailure", (test, err)))

    def addError(self, test, err):
        self.calls.append(("addError", (test, err)))

    def addSkip(self, test, reason):
        self.calls.append(("addSkip", (test, reason)))

    def addExpectedFailure(self, test, err):
        self.calls.append(("addExpectedFailure", (test, err)))

    def addUnexpectedSuccess(self, test):
        self.calls.append(("addUnexpectedSuccess", (test,)))

    def addSubTest(self, test, subtest, err):
        self.calls.append(("addSubTest", (test, subtest, err)))

    def addDuration(self, test, elapsed):
        self.calls.append(("addDuration", (test, elapsed)))


class _ConcurrentSuite(unittest.TestSuite):
    """Runs its tests on ``workers`` threads and replays each outcome onto the runner's result in suite order.

    For ``Release`` only: each of its tests builds its own temporary origin and hands its own environment to the
    subprocesses it runs (git, bash ops/release.sh, the stubs), with no class fixture, no chdir and no patching, so
    the tests share no process state. They spend their time waiting on those subprocesses, which is why threads help:
    ``ci / ops`` billed the most minutes of any job in the week to 2026-10-23 (888 of 3098) and this class was 205 of
    the suite's 250 s. ``OPS_TEST_WORKERS=1`` runs them one by one as before."""

    def __init__(self, tests, workers):
        super().__init__(tests)
        self.workers = workers

    def run(self, result, debug=False):
        from concurrent.futures import ThreadPoolExecutor
        tests = list(self)
        if self.workers <= 1 or len(tests) < 2:
            return super().run(result, debug)

        def one(test):
            rec = _Recorder()
            test(rec)
            return rec
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for rec in pool.map(one, tests):
                for name, args in rec.calls:
                    method = getattr(result, name, None)
                    if method is not None:
                        method(*args)
        return result


def _flat(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _flat(test)
        else:
            yield test


class NoRoleTrailerWarning(unittest.TestCase):
    def test_the_release_never_warns_of_a_trailer_no_gate_requires(self):
        # Since 2026-11-22 review-gates needs no `Role:` trailer (ops/review_gates.py), so a warning that it "will fail"
        # without one was false and is gone.
        self.assertNotIn("Role trailer", RELEASE_SH.read_text(encoding="utf-8"))


def load_tests(loader, standard_tests, pattern):
    """The discovered tests, with ``Release``'s on threads (``_ConcurrentSuite``) and every other class as before."""
    try:
        workers = int(os.environ.get("OPS_TEST_WORKERS") or min(4, os.cpu_count() or 1))
    except ValueError:
        workers = 1
    tests = list(_flat(standard_tests))
    release = [t for t in tests if isinstance(t, Release)]
    rest = [t for t in tests if not isinstance(t, Release)]
    return unittest.TestSuite([_ConcurrentSuite(release, workers), unittest.TestSuite(rest)])


if __name__ == "__main__":
    unittest.main()
