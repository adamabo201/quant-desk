"""Tests of ops/tests/gitquiet.py (#559): the quiet-git settings stop git's background gc and maintenance, and every
ops test module that initialises a repo uses them."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.tests.gitquiet import GITCONFIG, quiet


@unittest.skipUnless(shutil.which("git"), "needs git")
class Quiet(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gitquiet-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def lifecycle(self, extra="", after_init=None, remote=True):
        """init + commit, then (remote) a push into a bare origin, a clone and a fetch: every command that starts
        auto maintenance in the ops tests' repos. The only global git config is a throwaway file plus `extra`; returns
        the argv of each gc or maintenance child process git started (trace2)."""
        base = Path(tempfile.mkdtemp(dir=self.tmp))
        cfg, trace = base / "gitconfig", base / "trace.json"
        cfg.write_text("[user]\n\tname = T\n\temail = t@example.invalid\n[init]\n\tdefaultBranch = main\n"
                       "[commit]\n\tgpgsign = false\n" + extra)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1", GIT_TRACE2_EVENT=str(trace))
        repo, origin, clone = base / "repo", base / "origin.git", base / "clone"
        repo.mkdir()
        (repo / "f").write_text("x\n")

        def git(*args, cwd=repo):
            return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                                  text=True).stdout
        git("init", "-q")
        if after_init:
            after_init(git)
        git("add", "f")
        git("commit", "-qm", "one")
        if remote:
            git("init", "-q", "--bare", str(origin))
            git("push", "-q", str(origin), "HEAD:main")
            git("clone", "-q", str(origin), str(clone))
            git("fetch", "-q", "origin", cwd=clone)
        events = [json.loads(line) for line in trace.read_text().splitlines() if line.strip()]
        children = [e.get("argv") or [] for e in events if e.get("event") == "child_start"]
        return [argv for argv in children if argv[1:2] in (["maintenance"], ["gc"])]

    def test_default_git_starts_background_maintenance(self):
        # The control: without the fix a commit launches `git maintenance run --auto --detach`.
        started = self.lifecycle()
        self.assertTrue(any(argv[1:3] == ["maintenance", "run"] for argv in started), started)

    def test_gitconfig_text_stops_every_child(self):
        self.assertEqual(self.lifecycle(GITCONFIG), [])

    def test_quiet_helper_stops_the_commit_child(self):
        # quiet() configures the one repo it is given (a push or fetch elsewhere is that repo's own business).
        self.assertTrue(self.lifecycle(remote=False))
        self.assertEqual(self.lifecycle(after_init=quiet, remote=False), [])

    def test_quiet_helper_sets_both_keys_in_the_repo(self):
        asked = []
        quiet(lambda *args: asked.append(args))
        self.assertEqual(asked, [("config", "gc.auto", "0"), ("config", "maintenance.auto", "false")])

    def test_every_ops_test_that_inits_a_repo_quiets_it(self):
        # A guard for the next test someone writes: each `git init` in an ops test module needs a `quiet(`
        # call or a `GITCONFIG` in that module (count by count, so a second repo helper is not forgotten).
        ops = Path(__file__).resolve().parent
        init = re.compile(r"""["']init["']|\bgit init\b""")
        used = re.compile(r"\bgitquiet\.(?:quiet\(|GITCONFIG\b)")
        seen = 0
        for path in sorted(ops.glob("test_*.py")):
            if path.name == Path(__file__).name:
                continue
            text = path.read_text(encoding='utf-8')
            inits, uses = len(init.findall(text)), len(used.findall(text))
            if inits:
                seen += 1
            self.assertLessEqual(inits, uses, f"{path.name}: {inits} git init without gitquiet.quiet(...) or "
                                              f"gitquiet.GITCONFIG ({uses}); see ops/tests/gitquiet.py (#559)")
        self.assertGreaterEqual(seen, 5, "the scan found too few ops test modules that init a repo")


if __name__ == "__main__":
    unittest.main()
