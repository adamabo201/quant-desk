"""The Claude Code hooks in `.claude/hooks/` give the verdicts `docs/reference/agent-guardrails.md` lists (#2471).

Each case feeds the hook the JSON Claude Code sends on stdin (https://code.claude.com/docs/en/hooks) and checks the
exit code: 2 blocks a PreToolUse call (its stderr is the reason Claude sees), 0 lets the permission flow decide; a
PostToolUse exit 2 shows ruff's findings to Claude. Run: `python -m unittest ops.tests.test_claude_hooks -q`.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS = ROOT / ".claude" / "hooks"
sys.path.insert(0, str(ROOT))
from ops.tests import gitquiet  # noqa: E402


def run(script: str, payload, env: dict | None = None) -> subprocess.CompletedProcess:
    data = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, str(HOOKS / script)], input=data, capture_output=True, text=True,
                          timeout=30, env={**os.environ, **(env or {})})


def pre(tool: str, cwd: str = "", **tool_input) -> subprocess.CompletedProcess:
    return run("pre_tool_use.py", {"session_id": "t", "cwd": cwd or str(ROOT), "hook_event_name": "PreToolUse",
                                   "permission_mode": "default", "tool_name": tool, "tool_input": tool_input})


def git_repo(path: str, branch: str) -> None:
    subprocess.run(["git", "init", "-q", "-b", branch, path], check=True, capture_output=True)
    gitquiet.quiet(lambda *args: subprocess.run(["git", "-C", path, *args], check=True, capture_output=True))


class PreToolUseEdits(unittest.TestCase):
    def assertBlocked(self, r):
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Blocked by .claude/hooks/pre_tool_use.py", r.stderr)

    def test_env_files_are_blocked(self):
        for path in ("/repo/.env", "/repo/.env.local", "/repo/sub/.envrc", r"C:\Users\x\repo\.env.prod"):
            with self.subTest(path=path):
                self.assertBlocked(pre("Write", file_path=path, content="A=1\n"))
                self.assertBlocked(pre("Edit", file_path=path, old_string="A=1", new_string="A=2"))

    def test_files_named_like_env_pass(self):
        for path in ("/repo/lab/env.py", "/repo/.environment.md", "/repo/docs/.env-notes.txt"):
            with self.subTest(path=path):
                self.assertEqual(pre("Write", file_path=path, content="x = 1\n").returncode, 0)

    def test_setting_the_live_flag_is_blocked(self):
        for new in ("LAB_LIVE_EXECUTE=1", "export LAB_LIVE_EXECUTE=0", "os.environ['LAB_LIVE_EXECUTE'] = '1'",
                    'LAB_LIVE_EXECUTE = "1"', "  LAB_LIVE_EXECUTE: '1'", "os.environ.setdefault('LAB_LIVE_EXECUTE', '1')"):
            with self.subTest(new=new):
                self.assertBlocked(pre("Edit", file_path="/repo/ops/gcp/env.sh", old_string="X=1", new_string=new))
        self.assertBlocked(pre("Edit", file_path="/repo/ops/gcp/env.sh", old_string="LAB_LIVE_EXECUTE=0",
                               new_string="LAB_LIVE_EXECUTE=1"))
        self.assertBlocked(pre("MultiEdit", file_path="/repo/terraform/vm.tf",
                               edits=[{"old_string": "a", "new_string": "b"},
                                      {"old_string": "c", "new_string": 'LAB_LIVE_EXECUTE = "1"'}]))
        self.assertBlocked(pre("Write", file_path="/repo/new_service.env.sh", content="LAB_LIVE_EXECUTE=1\n"))

    def test_reading_or_naming_the_live_flag_passes(self):
        reads = ("execute = os.environ.get('LAB_LIVE_EXECUTE') == '1'", "if env['LAB_LIVE_EXECUTE'] == '1':",
                 "# planned under LAB_LIVE_EXECUTE off")
        for new in reads:
            with self.subTest(new=new):
                self.assertEqual(pre("Edit", file_path="/repo/lab/trading/live.py", old_string="x",
                                     new_string=new).returncode, 0)
        kept = "    switches = {'LAB_LIVE_EXECUTE': bool(execute)}\n"
        self.assertEqual(pre("Edit", file_path="/repo/lab/trading/perps.py", old_string=kept + "a = 1\n",
                             new_string=kept + "a = 2\n").returncode, 0)
        for path in ("/repo/docs/operations/ops.md", "/repo/tests/trading/test_live.py",
                     "/repo/terminal/static/batch1-test.mjs"):
            with self.subTest(path=path):
                self.assertEqual(pre("Write", file_path=path, content="LAB_LIVE_EXECUTE=1\n").returncode, 0)

    def test_write_compares_with_the_file_on_disk(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "env.sh"
            path.write_text("LAB_LIVE_EXECUTE=0\nA=1\n", encoding="utf-8")
            self.assertEqual(pre("Write", file_path=str(path), content="LAB_LIVE_EXECUTE=0\nA=2\n").returncode, 0)
            self.assertBlocked(pre("Write", file_path=str(path), content="LAB_LIVE_EXECUTE=1\nA=1\n"))


class PreToolUseBash(unittest.TestCase):
    def test_push_to_main_is_blocked(self):
        for cmd in ("git push origin main", "git push origin HEAD:main", "git push -f origin +main",
                    "git push origin refs/heads/main", "cd /x && git push -u origin main",
                    "git -C /repo push origin main", "git push --all origin", "git push --mirror origin",
                    "git fetch origin; git push origin feature:main"):
            with self.subTest(cmd=cmd):
                r = pre("Bash", command=cmd)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("main", r.stderr)

    def test_other_pushes_and_commands_pass(self):
        with tempfile.TemporaryDirectory() as d:  # a clone with no other worktree, so the switch rule stays out
            git_repo(d, "develop")
            for cmd in ("git push -u origin claude/claude-code-hooks", "git push origin maintenance",
                        "git push origin main-fix", "git log origin/main --oneline", "git checkout main",
                        "gh pr create --base develop", "ls -la"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(pre("Bash", cwd=d, command=cmd).returncode, 0)

    def test_bare_push_depends_on_the_current_branch(self):
        with tempfile.TemporaryDirectory() as d:
            git_repo(d, "main")
            self.assertEqual(pre("Bash", cwd=d, command="git push").returncode, 2)
            self.assertEqual(pre("Bash", cwd=d, command="git push origin HEAD").returncode, 2)
        with tempfile.TemporaryDirectory() as d:
            git_repo(d, "claude/topic")
            self.assertEqual(pre("Bash", cwd=d, command="git push").returncode, 0)
            self.assertEqual(pre("Bash", cwd=d, command="git push origin HEAD").returncode, 0)

    def test_worktree_prune_is_blocked_also_through_wsl(self):
        # 2026-11-24: a prune run through WSL dropped the registrations of the worktrees Windows git had made; the
        # settings deny rules match only a command that starts with `git`.
        for cmd in ("git worktree prune", "git -C /repo worktree prune --expire now", "cd /x && git worktree prune",
                    "wsl.exe -e bash -lc 'cd /mnt/c/x && git worktree prune'", 'wsl -e bash -lc "git worktree prune"',
                    "wsl.exe -d Ubuntu-24.04 -- git -C /mnt/c/x worktree prune", "bash -c 'git worktree prune -v'",
                    "sudo git worktree prune", "env GIT_TRACE=1 git worktree prune"):
            with self.subTest(cmd=cmd):
                r = pre("Bash", command=cmd)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("git worktree remove", r.stderr)
        with tempfile.TemporaryDirectory() as d:
            git_repo(d, "develop")
            for cmd in ("git worktree list", "git worktree remove /home/x/wt/topic", "git fetch --prune",
                        "git remote prune origin", 'grep -rn "git worktree prune" docs/',
                        'git commit -m "ops: block git worktree prune from WSL"',
                        "wsl.exe -e bash -lc 'cd /mnt/c/x && git worktree list'"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(pre("Bash", cwd=d, command=cmd).returncode, 0)

    def test_other_tools_and_bad_input_pass(self):
        self.assertEqual(pre("Read", file_path="/repo/lab/trading/live.py").returncode, 0)
        self.assertEqual(run("pre_tool_use.py", "not json").returncode, 0)


class PreToolUseMainCheckoutSwitch(unittest.TestCase):
    """#2176: an agent's `git switch` in the owner's main checkout moved it off develop under the other sessions."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.main = Path(self.tmp.name, "main").as_posix()  # forward slashes: the commands below go through shlex
        os.mkdir(self.main)
        git_repo(self.main, "develop")
        g = ["git", "-C", self.main, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        Path(self.main, "f.txt").write_text("x\n", encoding="utf-8")
        subprocess.run([*g, "add", "f.txt"], check=True, capture_output=True)
        subprocess.run([*g, "commit", "-q", "-m", "first"], check=True, capture_output=True)
        self.wt = Path(self.tmp.name, "wt").as_posix()
        subprocess.run([*g, "worktree", "add", "-q", self.wt, "-b", "claude/topic"], check=True, capture_output=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_switches_in_the_shared_main_checkout_are_blocked(self):
        for cmd in ("git switch foo", "git switch -c foo", "git checkout -b foo", "git checkout foo",
                    "git switch -", "gh pr checkout 12", f"cd {self.wt} && cd {self.main} && git checkout foo"):
            with self.subTest(cmd=cmd):
                r = pre("Bash", cwd=self.main, command=cmd)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("git worktree add", r.stderr)
        for cmd in (f"cd {self.main} && git switch foo", f"git -C {self.main} switch foo"):
            with self.subTest(cmd=cmd):
                self.assertEqual(pre("Bash", cwd=self.wt, command=cmd).returncode, 2)

    def test_safe_forms_pass_in_the_main_checkout(self):
        for cmd in ("git switch develop", "git checkout develop", "git checkout -- f.txt", "git checkout f.txt",
                    "git status", "git log --oneline -1", "git worktree list"):
            with self.subTest(cmd=cmd):
                self.assertEqual(pre("Bash", cwd=self.main, command=cmd).returncode, 0)

    def test_worktrees_lone_clones_and_the_owner_switch_pass(self):
        self.assertEqual(pre("Bash", cwd=self.wt, command="git switch -c other").returncode, 0)
        with tempfile.TemporaryDirectory() as lone:
            git_repo(lone, "develop")
            self.assertEqual(pre("Bash", cwd=lone, command="git checkout -b claude/x").returncode, 0)
        r = run("pre_tool_use.py", {"tool_name": "Bash", "cwd": self.main, "tool_input": {"command": "git switch foo"}},
                env={"DESK_GUARD_MAIN_SWITCH": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_outside_a_repo_or_unparseable_passes(self):
        with tempfile.TemporaryDirectory() as plain:
            self.assertEqual(pre("Bash", cwd=plain, command="git switch foo").returncode, 0)
        self.assertEqual(pre("Bash", cwd=self.main, command="git switch 'unclosed").returncode, 0)


FAKE_RUFF = """#!/bin/sh
echo "$@" > "$(dirname "$0")/args"
[ -n "$FAKE_RUFF_FAIL" ] && { echo "x.py:1:1: F841 Local variable is assigned to but never used"; exit 1; }
exit 0
"""


def post(path: str, env: dict, tool: str = "Edit") -> subprocess.CompletedProcess:
    return run("post_tool_use.py", {"hook_event_name": "PostToolUse", "tool_name": tool,
                                    "tool_input": {"file_path": path}, "tool_response": {"filePath": path}}, env)


@unittest.skipIf(os.name == "nt", "the fake ruff is a POSIX sh script")
class PostToolUse(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        fake = self.dir / "bin" / "ruff"
        fake.parent.mkdir()
        fake.write_text(FAKE_RUFF, encoding="utf-8")
        fake.chmod(0o755)
        self.py = self.dir / "mod.py"
        self.py.write_text("x = 1\n", encoding="utf-8")
        self.env = {"PATH": f"{fake.parent}{os.pathsep}{os.environ.get('PATH', '')}",
                    "CLAUDE_PROJECT_DIR": str(self.dir)}

    def tearDown(self):
        self.tmp.cleanup()

    def test_clean_file_is_quiet(self):
        r = post(str(self.py), self.env)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        args = (self.dir / "bin" / "args").read_text(encoding="utf-8")
        self.assertIn("check --fix", args)
        self.assertIn("--extend-unfixable F401,F841", args)

    def test_remaining_finding_goes_to_claude(self):
        r = post(str(self.py), {**self.env, "FAKE_RUFF_FAIL": "1"}, tool="Write")
        self.assertEqual(r.returncode, 2)
        self.assertIn("F841", r.stderr)

    def test_non_python_and_missing_files_are_skipped(self):
        txt = self.dir / "notes.md"
        txt.write_text("x\n", encoding="utf-8")
        for path in (str(txt), str(self.dir / "gone.py")):
            with self.subTest(path=path):
                self.assertEqual(post(path, {**self.env, "FAKE_RUFF_FAIL": "1"}).returncode, 0)
        self.assertFalse((self.dir / "bin" / "args").exists())

    @unittest.skipIf(sys.platform == "win32", "the Windows venv is the right one on Windows")
    def test_linux_skips_a_windows_venv_ruff(self):
        exe = self.dir / ".venv" / "Scripts" / "ruff.exe"
        exe.parent.mkdir(parents=True)
        exe.write_text("#!/bin/sh\necho windows ruff >&2\nexit 2\n", encoding="utf-8")
        exe.chmod(0o755)
        r = post(str(self.py), self.env)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("check --fix", (self.dir / "bin" / "args").read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("ruff"), "ruff is not on PATH")
class PostToolUseRealRuff(unittest.TestCase):
    def test_fixes_what_it_can_and_keeps_unused_imports(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ruff.toml").write_text('[lint]\nselect = ["F401", "UP004"]\n', encoding="utf-8")
            py = Path(d) / "mod.py"
            py.write_text("class A(object):\n    pass\n", encoding="utf-8")
            r = post(str(py), {"CLAUDE_PROJECT_DIR": d})
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertEqual(py.read_text(encoding="utf-8"), "class A:\n    pass\n")
            py.write_text("import os\n", encoding="utf-8")
            r = post(str(py), {"CLAUDE_PROJECT_DIR": d})
            self.assertEqual(r.returncode, 2)
            self.assertIn("F401", r.stderr)
            self.assertEqual(py.read_text(encoding="utf-8"), "import os\n")


class Stop(unittest.TestCase):
    """The live flag set through Bash (sed, heredoc, a script) never passes pre_tool_use.py; the Stop hook sees git."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        git_repo(self.tmp.name, "develop")
        self.git("config", "user.name", "t")  # CI runners have no global git identity
        self.git("config", "user.email", "t@example.invalid")
        (self.dir / "ops").mkdir()
        (self.dir / "ops" / "env.sh").write_text("LAB_LIVE_EXECUTE=0\nX=1\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/develop", "HEAD")
        self.git("switch", "-q", "-c", "claude/topic")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-C", self.tmp.name, *args], check=True, capture_output=True)

    def stop(self, **extra) -> dict | None:
        r = run("stop.py", {"session_id": "t", "cwd": self.tmp.name, "hook_event_name": "Stop",
                            "stop_hook_active": False, **extra})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def assertBlocked(self, path: str):
        out = self.stop()
        self.assertIsNotNone(out)
        self.assertEqual(out["decision"], "block")
        self.assertIn("Blocked by .claude/hooks/stop.py", out["reason"])
        self.assertIn(path, out["reason"])

    def test_a_working_tree_change_is_blocked(self):
        (self.dir / "ops" / "env.sh").write_text("LAB_LIVE_EXECUTE=1\nX=1\n", encoding="utf-8")
        self.assertBlocked("ops/env.sh")

    def test_a_committed_change_is_blocked(self):
        (self.dir / "ops" / "env.sh").write_text("LAB_LIVE_EXECUTE=1\nX=1\n", encoding="utf-8")
        self.git("commit", "-q", "-am", "flip")
        self.assertBlocked("ops/env.sh")

    def test_an_untracked_file_is_blocked(self):
        (self.dir / "ops" / "new.py").write_text("os.environ['LAB_LIVE_EXECUTE'] = '1'\n", encoding="utf-8")
        self.assertBlocked("ops/new.py")

    def test_docs_tests_reads_and_unchanged_lines_pass(self):
        (self.dir / "ops" / "env.sh").write_text("# moved\nX=2\nLAB_LIVE_EXECUTE=0\n", encoding="utf-8")
        (self.dir / "notes.md").write_text("LAB_LIVE_EXECUTE=1\n", encoding="utf-8")
        (self.dir / "tests").mkdir()
        (self.dir / "tests" / "test_x.py").write_text("LAB_LIVE_EXECUTE = '1'\n", encoding="utf-8")
        (self.dir / "ops" / "read.py").write_text("v = os.environ.get('LAB_LIVE_EXECUTE')\n", encoding="utf-8")
        self.assertIsNone(self.stop())

    def test_stop_hook_active_and_outside_a_repo_pass(self):
        (self.dir / "ops" / "env.sh").write_text("LAB_LIVE_EXECUTE=1\n", encoding="utf-8")
        self.assertIsNone(self.stop(stop_hook_active=True))
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(self.stop(cwd=d))


class StatusLine(unittest.TestCase):
    def test_model_branch_context_and_cost(self):
        with tempfile.TemporaryDirectory() as d:
            git_repo(d, "claude/topic")
            sub = Path(d) / "lab"
            sub.mkdir()
            r = run("statusline.py", {"model": {"id": "x", "display_name": "Opus"},
                                      "workspace": {"current_dir": str(sub), "project_dir": d},
                                      "cost": {"total_cost_usd": 0.41666},
                                      "context_window": {"used_percentage": 23.5}})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "Opus | claude/topic | ctx 23% | $0.42")

    def test_early_session_fields_may_be_null(self):
        with tempfile.TemporaryDirectory() as d:
            r = run("statusline.py", {"model": {"display_name": "Sonnet"}, "workspace": {"current_dir": d},
                                      "cost": {"total_cost_usd": None}, "context_window": {"used_percentage": None}})
        self.assertEqual(r.stdout.strip(), "Sonnet | no git | ctx - | $0.00")


@unittest.skipUnless(shutil.which("sh"), "no POSIX sh")
class Launcher(unittest.TestCase):
    def test_run_sh_passes_stdin_and_exit_code(self):
        payload = json.dumps({"tool_name": "Bash", "cwd": str(ROOT), "tool_input": {"command": "git push origin main"}})
        r = subprocess.run(["sh", str(HOOKS / "run.sh"), "pre_tool_use.py"], input=payload, capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stderr)

    def pick(self, system: str, desk_venv: bool = False) -> str:
        """Run a copy of run.sh in a fake checkout whose only venv is a Windows `.venv/Scripts/python.exe` stub,
        with `uname -s` reporting `system`; returns which interpreter ran the hook."""
        with tempfile.TemporaryDirectory() as tmp:
            root, home, bin_ = Path(tmp, "repo"), Path(tmp, "home"), Path(tmp, "bin")
            hooks = root / ".claude" / "hooks"
            for folder in (hooks, root / ".venv" / "Scripts", home, bin_):
                folder.mkdir(parents=True)
            shutil.copy(HOOKS / "run.sh", hooks / "run.sh")
            (hooks / "probe.py").write_text("print('python3')\n", encoding="utf-8")

            def stub(path: Path, body: str) -> None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
                path.chmod(0o755)

            stub(root / ".venv" / "Scripts" / "python.exe", "echo exe")
            stub(bin_ / "uname", f"echo {system}")
            if desk_venv:
                stub(home / ".venvs" / "desk" / "bin" / "python", "echo desk")
            (bin_ / "python3").symlink_to(sys.executable)
            env = {**os.environ, "HOME": str(home), "PATH": f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}"}
            r = subprocess.run(["sh", str(hooks / "run.sh"), "probe.py"], capture_output=True, text=True,
                               timeout=30, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()

    def test_wsl_skips_a_windows_venv(self):
        self.assertEqual(self.pick("Linux"), "python3")
        self.assertEqual(self.pick("Linux", desk_venv=True), "desk")

    def test_git_bash_keeps_the_windows_venv(self):
        self.assertEqual(self.pick("MINGW64_NT-10.0-26100"), "exe")


class Wiring(unittest.TestCase):
    def setUp(self):
        self.settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))

    def commands(self, event: str) -> dict:
        return {g.get("matcher", ""): [h["command"] for h in g["hooks"]] for g in self.settings["hooks"][event]}

    def test_hooks_and_status_line_are_wired(self):
        pre_hooks = self.commands("PreToolUse")
        self.assertTrue(any(set("Edit|Write|MultiEdit|Bash".split("|")) <= set(m.split("|"))
                            and any("pre_tool_use.py" in c for c in cmds) for m, cmds in pre_hooks.items()))
        self.assertTrue(any("post_tool_use.py" in c for cmds in self.commands("PostToolUse").values() for c in cmds))
        self.assertTrue(any("stop.py" in c for cmds in self.commands("Stop").values() for c in cmds))
        self.assertIn("statusline.py", self.settings["statusLine"]["command"])
        for script in ("run.sh", "pre_tool_use.py", "post_tool_use.py", "stop.py", "statusline.py"):
            self.assertTrue((HOOKS / script).is_file(), script)

    def test_no_allow_entry_for_an_unconfigured_mcp_server(self):
        servers = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        for rule in self.settings["permissions"].get("allow", []):
            if rule.startswith("mcp__"):
                self.assertIn(rule.split("__")[1], servers, rule)

    def test_playwright_mcp_is_pinned(self):
        args = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["playwright"]["args"]
        pkg = next(a for a in args if a.startswith("@playwright/mcp@"))
        version = pkg.rsplit("@", 1)[1]
        self.assertRegex(version, r"^\d+\.\d+\.\d+$", "pin an exact version, never @latest")
        self.assertIn("--isolated", args, "keep the in-memory profile: no saved logins or cookies between sessions")


if __name__ == "__main__":
    unittest.main()
