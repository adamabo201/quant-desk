"""Tests for ops/dora.py: the four delivery metrics on a tiny git history and recorded gh JSON (ops/tests/fixtures/dora)."""
import copy
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ops import dora
from ops.tests import gitquiet

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "dora"
SINCE = dt.datetime(2026, 11, 1, 12, tzinfo=dt.timezone.utc)
NOW = dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)
TOKEN_LIKE = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class History:
    """develop and main with three releases: one before the window, one with two PRs, one docs-only."""

    def __init__(self, root):
        self.root = root
        self.base = ["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        self.run("init", "-q")
        gitquiet.quiet(lambda *a: self.run(*a))
        self.run("checkout", "-q", "-b", "develop")
        self.commit("base", "2026-10-31T00:00:00Z")
        self.run("branch", "main")
        self.pr("f0", "feat(z): zero (#5)", "2026-10-31T01:00:00Z")
        self.release("Release 2026-11-01 09:00 (#1)", "2026-11-01T09:00:00Z")
        self.pr("a", "feat(a): one (#11)", "2026-11-02T09:00:00Z")
        self.pr("b", "Merge #12 claude/b (two)", "2026-11-02T09:30:00Z", branch_subject="fix(b): two (#99)")
        self.r1 = self.release("Release 2026-11-02 10:00 (#13)", "2026-11-02T10:00:00Z")
        self.merge("main", "Back-merge main into develop (#16)", "2026-11-02T10:06:00Z")
        self.pr("c", "docs(c): three (#14)", "2026-11-03T09:30:00Z")
        self.release("Release 2026-11-03 10:00 (#15)", "2026-11-03T10:00:00Z")
        self.pr("d", "feat(d): not released yet (#17)", "2026-11-04T09:00:00Z")

    def run(self, *args, date=None):
        env = {**os.environ, **({"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else {})}
        return subprocess.run([*self.base, *args], check=True, capture_output=True, text=True, env=env).stdout

    def commit(self, subject, date):
        self.run("commit", "-q", "--allow-empty", "-m", subject, date=date)

    def merge(self, branch, subject, date):
        self.run("merge", "-q", "--no-ff", "-m", subject, branch, date=date)

    def pr(self, branch, subject, date, branch_subject="work"):
        self.run("checkout", "-q", "-b", branch, "develop")
        self.commit(branch_subject, date)
        self.run("checkout", "-q", "develop")
        self.merge(branch, subject, date)

    def release(self, subject, date):
        self.run("checkout", "-q", "main")
        self.merge("develop", subject, date)
        sha = self.run("rev-parse", "HEAD").strip()
        self.run("checkout", "-q", "develop")
        return sha

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True, text=True).stdout


@unittest.skipUnless(shutil.which("git"), "needs git")
class Metrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = History(cls.tmp.name)
        runs = json.loads(json.dumps(fixture("runs.json")).replace("RELEASE_1", cls.repo.r1))
        cls.inputs = {"run": runs, "pr": fixture("prs.json"), "issue": fixture("issues.json")}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def gh(self, *args):
        return copy.deepcopy(self.inputs[args[0]])

    def collect(self):
        return dora.collect(SINCE, NOW, git=self.repo.git, gh=self.gh, main="main")

    def test_releases_and_their_prs_come_from_the_develop_range(self):
        rels = dora.releases(self.repo.git, "main")
        self.assertEqual([r["subject"][:18] for r in rels], ["Release 2026-11-01", "Release 2026-11-02", "Release 2026-11-03"])
        self.assertEqual(sorted(dora.release_prs(rels[1], self.repo.git)), [11, 12, 99])
        self.assertEqual(dora.release_prs(rels[2], self.repo.git), [14])  # the back-merge and release are not PRs

    def test_two_prs_yield_two_lead_times_from_creation_to_the_release(self):
        lt = self.collect()["lead_time_hours"]
        # 11: 08:00 -> 10:00 = 2 h; 12: 06:00 -> 10:00 = 4 h; 14: 09:00 -> 10:00 next day's release = 1 h; 99 is an issue
        self.assertEqual((lt["median"], lt["p90"], lt["prs_traced"], lt["prs_merged"]), (2.0, 3.6, 3, 4))

    def test_a_docs_only_release_is_a_release_and_not_a_deployment(self):
        f = self.collect()["deploy_frequency"]
        self.assertEqual((f["releases"], f["deployments"], f["releases_without_deployment"]), (2, 6, 1))

    def test_failure_reasons_a_b_c_and_another_alert_class_is_no_failure(self):
        cf = self.collect()["change_failure_rate"]
        # 102 failed (a); 103 was followed by a hand dispatch (b); 105 by a healthz alert within 2 h (c);
        # 106 by a nav-divergence alert, not a class a deploy causes; 107 was cancelled, 100 is before the window
        self.assertEqual(cf["failed_runs"], {"102": "a", "103": "b", "105": "c"})
        self.assertEqual((cf["failed"], cf["deployments"], cf["rate"], cf["failed_run_rate"]), (3, 6, 50.0, 16.7))

    def test_time_to_restore_uses_fixed_at_then_last_seen_then_approx(self):
        tr = self.collect()["time_to_restore_hours"]
        # 201 fixed_at 1.5 h; 202 last seen 2.0 h; 203 closed 5.5 h less CLEAR_AFTER 1.5 h = 4.0 h; 204 still open
        self.assertEqual(tr["basis"], {"fixed_at": 1, "seen": 1, "approx": 1})
        self.assertEqual((tr["median"], tr["measured"], tr["alerts"], tr["close_median"]), (2.0, 3, 4, 5.5))

    def test_metrics_is_pure_and_prints_no_token(self):
        rels = dora.releases(self.repo.git, "main")
        for rel in rels:
            rel["prs"] = dora.release_prs(rel, self.repo.git)
        args = (rels, dora.develop_prs(SINCE, self.gh), dora.deployments(SINCE, self.gh), dora.alert_issues(SINCE, self.gh))
        before = copy.deepcopy(args)
        first = dora.metrics(*args, SINCE, NOW)
        self.assertEqual(first, dora.metrics(*args, SINCE, NOW))
        self.assertEqual(args, before)
        text = dora.render(first) + json.dumps(first)
        self.assertEqual(len(dora.render(first).splitlines()), 6)
        self.assertIsNone(TOKEN_LIKE.search(text))


class Exit(unittest.TestCase):
    def test_an_unreadable_input_exits_2_and_names_it(self):
        with mock.patch.object(dora, "collect", side_effect=dora.InputError("gh run list: CalledProcessError")), \
                mock.patch("sys.stderr") as err:
            self.assertEqual(dora.main(["--days", "7"]), 2)
        self.assertIn("gh run list", "".join(c.args[0] for c in err.write.call_args_list))

    def test_quantile_interpolates_and_is_none_when_empty(self):
        self.assertIsNone(dora.quantile([], 0.5))
        self.assertAlmostEqual(dora.quantile([4, 1, 2], 0.9), 3.6)


if __name__ == "__main__":
    unittest.main()
