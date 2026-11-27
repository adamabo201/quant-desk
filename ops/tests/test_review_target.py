"""Tests for ops/github/review_target.py: which release the deploy-review routine reviews (#37). Each test builds a tiny
repo whose main has release merges written the way ops/release.sh writes them (run: python -m unittest discover
-s ops/tests -p 'test_*.py')."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'github'))
import review_target as rt  # noqa: E402
from ops.tests import gitquiet  # noqa: E402


@unittest.skipUnless(shutil.which("git"), "needs git")
class ReviewTarget(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="review-target-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.repo = tmp / "repo"
        self.repo.mkdir()
        cfg = tmp / "gitconfig"
        cfg.write_text("[user]\n\tname = T\n\temail = t@example.invalid\n[init]\n\tdefaultBranch = main\n"
                       "[commit]\n\tgpgsign = false\n" + gitquiet.GITCONFIG)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q")
        self.commit("seed", {"lab/x.py": "X = 1\n"})
        self.cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.cwd)
        self.orig_git = rt.git
        rt.git = lambda *a: subprocess.run(["git", *a], cwd=self.repo, env=self.env, check=True,
                                           capture_output=True, text=True).stdout
        self.addCleanup(setattr, rt, "git", self.orig_git)

    def git(self, *args, when=None):
        env = dict(self.env, **({"GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when} if when else {}))
        return subprocess.run(["git", *args], cwd=self.repo, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, msg, files, when=None):
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg, when=when)
        return self.git("rev-parse", "HEAD")

    def release(self, pr, stamp, when, into="main"):
        """release/candidate (a code change + the release commit with its notes) merged into main like release.sh."""
        self.git("checkout", "-q", "-b", f"cand{pr}")
        self.commit(f"code for #{pr}", {"lab/x.py": f"X = {pr}\n"})
        self.commit(f"release: {stamp}", {f"docs/releases/{stamp.replace(' ', '-').replace(':', '')}.md": "notes\n",
                                          "terminal/RELEASE": stamp})
        self.git("checkout", "-q", into)
        self.git("merge", "-q", "--no-ff", f"cand{pr}", "-m", f"Release {stamp} (#{pr})", when=when)
        return self.git("rev-parse", "HEAD")

    def test_the_latest_release_without_a_review_is_the_target(self):
        first = self.release(45, "2026-09-26 00:29", "2026-09-26T00:32:30Z")
        second = self.release(56, "2026-09-26 04:55", "2026-09-26T04:58:05Z")
        t = rt.target("main", "docs/reviews")
        self.assertEqual(t["merge"], second)
        self.assertEqual((t["release"], t["pr"], t["live"]), ("Release 2026-09-26 04:55", 56, second[:7]))
        self.assertEqual(t["previous"], first[:7])
        self.assertEqual(t["range"], f"{first[:7]}..{second[:7]}")
        self.assertEqual(t["notes"], "docs/releases/2026-09-26-0455.md")
        self.assertEqual(t["review_file"], f"docs/reviews/2026-09-26-0458-{second[:7]}.md")

    def test_routine_docs_commits_and_other_merges_after_the_release_do_not_move_the_target(self):
        rel = self.release(56, "2026-09-26 04:55", "2026-09-26T04:58:05Z")
        self.commit("forecasts: re-price", {"lab/forecasts/forecasts.json": "{}\n"})
        self.git("checkout", "-q", "-b", "side")
        self.commit("side", {"docs/x.md": "x\n"})
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "side", "-m", "Merge #42 hotfix backend/fix (backend-engineer)")
        self.assertEqual(rt.target("main", "docs/reviews")["merge"], rel)

    def test_a_written_review_or_addendum_means_nothing_to_do(self):
        rel = self.release(56, "2026-09-26 04:55", "2026-09-26T04:58:05Z")
        for name in (f"2026-09-26-0458-{rel[:7]}.md", f"2026-09-26-0612-{rel[:7]}-addendum.md"):
            self.commit("review", {f"docs/reviews/{name}": "# review\n"})
            self.assertIsNone(rt.target("main", "docs/reviews"), name)
            self.git("rm", "-q", f"docs/reviews/{name}")
            self.git("commit", "-q", "-m", "drop")
        # a review of another commit whose sha merely contains these characters elsewhere does not count
        self.commit("review", {f"docs/reviews/2026-09-26-0458-x{rel[:7]}.md": "# review\n"})
        self.assertIsNotNone(rt.target("main", "docs/reviews"))

    def test_a_record_waiting_on_develop_counts_as_reviewed(self):
        # The record is written by a PR to develop (no push to main), so main does not hold it until the next release.
        rel = self.release(56, "2026-09-26 04:55", "2026-09-26T04:58:05Z")
        self.git("checkout", "-q", "-b", "develop")
        self.commit("review", {f"docs/reviews/2026-09-26-0458-{rel[:7]}.md": "# review\n"})
        self.git("checkout", "-q", "main")
        self.assertFalse((self.repo / "docs/reviews").exists())   # main's checkout has no record
        self.assertIsNone(rt.target("main", "docs/reviews", pending="develop"))
        self.assertIsNotNone(rt.target("main", "docs/reviews", pending=None))
        self.assertIsNotNone(rt.target("main", "docs/reviews", pending="no-such-branch"))  # a missing ref adds none

    def test_no_release_merge_means_nothing_to_do(self):
        self.commit("release: 2026-09-25 19:46 (old push flow)", {"terminal/RELEASE": "x"})
        self.git("checkout", "-q", "-b", "b")
        self.commit("work", {"lab/y.py": "Y = 1\n"})
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "b", "-m", "Release notes typo fix (#3) and more")
        self.assertIsNone(rt.target("main", "docs/reviews"))

    def test_a_release_merged_into_a_side_branch_is_not_mains(self):
        self.git("branch", "develop")
        self.release(56, "2026-09-26 04:55", "2026-09-26T04:58:05Z", into="develop")   # not main
        self.git("checkout", "-q", "main")
        self.assertIsNone(rt.target("main", "docs/reviews"))

    def test_main_prints_json_or_nothing(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(rt.main(["--ref", "main"]), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("nothing to review", err.getvalue())
        rel = self.release(56, "2026-09-26 04:55", "2026-09-26T04:58:05Z")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(rt.main(["--ref", "main", "--reviews", "docs/reviews"]), 0)
        self.assertEqual(json.loads(out.getvalue())["merge"], rel)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rt.main(["--bogus"]), 2)
            self.assertEqual(rt.main(["--ref", "no-such-ref"]), 2)


class Playbook(unittest.TestCase):
    def test_the_playbook_names_this_script_and_the_process_says_on_demand(self):
        root = Path(__file__).resolve().parents[2]
        playbook = (root / "docs/process/deploy-review-playbook.md").read_text()
        self.assertIn("python3 ops/github/review_target.py", playbook)
        self.assertIn("review_file", playbook)
        self.assertNotIn("to main and push", playbook)   # the record goes through a PR to develop, never a push to main
        self.assertIn("a pull request to `develop`", playbook)
        process = (root / "docs/process/release-flow.md").read_text()
        self.assertIn("the devops-engineer runs `docs/process/deploy-review-playbook.md` on demand", process)


if __name__ == "__main__":
    unittest.main()
