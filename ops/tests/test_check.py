"""Tests for ops/check.py: which suites a change needs, and the environment they run in
(run: python -m unittest discover -s ops/tests -p 'test_*.py' -q, the `ops` job in `ci`)."""
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import check  # noqa: E402

CI = (Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text(encoding="utf-8")


class Select(unittest.TestCase):
    def test_lab_change_runs_lab_and_service(self):
        self.assertEqual(set(check.select(["lab/desk/regime.py"])), {"lab", "service", "lint"})

    def test_static_change_runs_ui_only(self):
        self.assertEqual(set(check.select(["terminal/static/v2.js"])), {"ui", "lint"})

    def test_a_page_html_change_runs_the_service_suite(self):
        # #3616: the service suite checks every file a page's HTML loads is served; #3613 broke develop without it.
        self.assertIn("service", check.select(["terminal/static/index.html"]))

    def test_service_change_runs_lab_service_ui(self):
        self.assertEqual(set(check.select(["terminal/service.py"])), {"lab", "service", "ui", "lint"})

    def test_prompts_docs_and_root_files_run_ops(self):
        # ci leaves these to the release PR; the ops suite reads them (registry, docs standard, always-loaded size).
        for path in (".claude/registry.json", "docs/process/work-as-code.md", "AGENTS.md", "CLAUDE.md"):
            self.assertEqual(set(check.select([path])), {"ops", "lint"}, path)

    def test_nested_markdown_is_not_a_root_file(self):
        self.assertNotIn("ops", check.select(["terminal/static/README.md"]))

    def test_live_py_runs_ops_too(self):
        self.assertIn("ops", check.select(["lab/trading/live.py"]))

    def test_a_live_part_runs_ops_and_the_type_check(self):
        # #2491 (split plan P1): a part of live.py is the same money path, so it needs what live.py needs.
        self.assertEqual(set(check.select(["lab/trading/live_ai.py"])), {"lab", "service", "ops", "types", "lint"})
        self.assertNotIn("types", check.select(["lab/trading/livestock.py"]))

    def test_ops_rules_hold_cis_live_paths(self):
        for name in ("ops", "ops_full"):
            block = CI.split(f"            {name}:\n", 1)[1].split("\n\n")[0]
            paths = re.findall(r"(?m)^\s*- '([^']+)'\s*$", block)
            self.assertIn("lab/trading/live*.py", paths, name)   # live.py and its parts, one glob that matches today
        self.assertIn("lab/trading/live*.py", check.RULES["ops"])

    def test_terraform_change_runs_ops(self):
        # Regression (pipelines plan P2): ops tests read terraform files (test_prod_vm_start,
        # test_terraform_identity, test_tf_guard), but a terraform-only diff chose no suite.
        self.assertEqual(set(check.select(["terraform/envs/prod/main.tf"])), {"ops", "lint"})

    def test_ops_rules_cover_cis_ops_filter(self):
        # Every path ci's `ops` filter sends to the ops suite, check.py sends there too, so the lists cannot drift
        # (P2: neither listed terraform/). A sample path per glob; `!(reviews)` is any other docs/ directory.
        block = CI.split("            ops:\n", 1)[1].split("\n\n")[0]
        globs = re.findall(r"(?m)^\s*- '([^']+)'\s*$", block)
        self.assertIn("terraform/**", globs)
        for glob in globs:
            sample = glob.replace("!(reviews)", "process").replace("**", "a/b.txt").replace("*", "x")
            self.assertTrue(any(check.matches(sample, p) for p in check.RULES["ops"]), (glob, sample))

    def test_review_gates_change_runs_the_lab_suite(self):
        # Regression (#2644): tests/test_scheduler_split.py reads MONEY_PATHS, but an ops/review_gates.py-only diff
        # ran just the ops suite, so a list change could turn develop's lab suite red after merge (#2642).
        self.assertIn("lab", check.select(["ops/review_gates.py"]))

    def test_lab_rules_are_cis_lab_filter(self):
        block = CI.split("            lab:\n", 1)[1].split("\n\n")[0]
        self.assertEqual(re.findall(r"(?m)^\s*- '([^']+)'\s*$", block), list(check.RULES["lab"]))

    def test_service_rules_are_cis_service_filter(self):
        block = CI.split("            service:\n", 1)[1].split("\n\n")[0]
        self.assertEqual(re.findall(r"(?m)^\s*- '([^']+)'\s*$", block), list(check.RULES["service"]))

    def test_the_idea_loops_own_records_skip_the_lab_and_service_suites(self):
        # #3198: #3087 changed only QUEUE.md, which would have run the lab suite (6.3 min) and the service suite
        # (1.5 min); lab/research/local_ideas.py only appends to these two, and its tests use temp copies.
        files = ["lab/results/local_ideas_raw.jsonl", "lab/experiments/QUEUE.md", "changelog.d/research-local-ideas-x.md"]
        self.assertEqual(set(check.select(files)), {"ops", "lint"})

    def test_research_files_a_test_reads_keep_both_suites(self):
        # The board (tests/research/test_leaderboard_live.py, tests/test_figures.py, /api/research in the service
        # suite), the verdicts live.passing() reads, the trial log, the tomls, the explore roster and the idea record
        # (tests/research/test_local_ideas.py ContextBudget sizes the real prompt from it).
        for path in ("lab/results/leaderboard.json", "lab/results/cash_hurdle.json", "lab/results/etf-sma-trend.json",
                     "lab/results/trials.jsonl", "lab/results/agent_trials.jsonl", "lab/results/local_ideas.jsonl",
                     "lab/results/baselines/x.json", "lab/experiments/etf-sma-trend.toml", "lab/experiments/README.md",
                     "lab/experiments/sub/QUEUE.md", "lab/explore/cohort-2026-10.toml", "lab/research/local_ideas.py"):
            self.assertTrue({"lab", "service"} <= set(check.select([path])), path)
        # One such file beside the loop's records still runs both.
        self.assertTrue({"lab", "service"} <= set(check.select(["lab/experiments/QUEUE.md",
                                                                 "lab/results/x-trend.json"])))

    def test_ci_honours_its_excludes(self):
        # Under paths-filter's default `some`, a `!` pattern matches every other file, so each filter holding one would
        # run on every PR; only `some-with-excludes` makes it drop the files it names.
        filters = CI.split("id: filter\n", 1)[1].split("      - name: Which jobs this diff needs", 1)[0]
        self.assertRegex(filters, r"(?m)^\s*- '!")
        self.assertRegex(filters, r"(?m)^          predicate-quantifier: some-with-excludes$")

    def test_money_path_changes_run_the_type_check(self):
        # Regression (#2653, found on #2647): ci type-checks live.py and lab/venues/; check.py did not, so a branch
        # green here went red in ci.
        for path in ("lab/trading/live.py", "lab/venues/okx.py", "pyproject.toml"):
            self.assertIn("types", check.select([path]), path)
        self.assertNotIn("types", check.select(["lab/desk/regime.py"]))

    def test_first_unstaged_file_keeps_its_name(self):
        # Regression (found on #2653): git() stripped the leading space of the first `status --porcelain` line, so
        # " M .github/workflows/ci.yml" became "github/workflows/ci.yml" and chose no suite.
        out = {"diff": "", "status": " M .github/workflows/ci.yml\n M ops/check.py\n?? new.md\n"}

        def fake(cmd, **_):
            return subprocess.CompletedProcess(cmd, 0, stdout=out[cmd[1]])
        with mock.patch.object(check.subprocess, "run", side_effect=fake):
            files = check.changed_files("base")
        self.assertEqual(files, [".github/workflows/ci.yml", "new.md", "ops/check.py"])

    def test_nothing_changed_still_lints(self):
        self.assertEqual(check.select([]), {"lint": []})


class Matches(unittest.TestCase):
    def test_single_star_stays_in_one_directory(self):
        self.assertTrue(check.matches("terminal/service.py", "terminal/*.py"))
        self.assertFalse(check.matches("terminal/static/x.py", "terminal/*.py"))

    def test_double_star_crosses_directories(self):
        self.assertTrue(check.matches("lab/a/b/c.py", "lab/**"))
        self.assertFalse(check.matches("labx/a.py", "lab/**"))


class Environment(unittest.TestCase):
    def test_git_overrides_are_dropped_and_utf8_is_set(self):
        # Regression (2026-11-11): an exported GIT_DIR reached a test's new repository and rewrote the shared .git/config.
        env = check.suite_env({"GIT_DIR": "/x/.git", "GIT_WORK_TREE": "/x", "GIT_INDEX_FILE": "i", "PATH": "/bin"})
        self.assertEqual(env, {"PATH": "/bin", "PYTHONUTF8": "1"})

    def test_wsl_path(self):
        self.assertEqual(check.wsl_path("C:/Users/user/Desktop/x"), "/mnt/c/Users/user/Desktop/x")
        self.assertEqual(check.wsl_path("C:\\Users\\user\\.git"), "/mnt/c/Users/user/.git")
        self.assertEqual(check.wsl_path("/home/owner/desk"), "/home/owner/desk")


class OnlyModules(unittest.TestCase):
    """#2590: `--only` runs just the named modules, each in the suite that owns it, with `--workers` passed on."""

    def test_modules_go_to_the_suite_that_owns_them(self):
        only = ["tests.data.test_news_labels", "tests/macro/test_fed.py", "ops/tests/test_check.py",
                "ops.tests.test_tf_guard", "test_review_gates"]
        self.assertEqual(check.split_only(only), {"lab": only[:2], "ops": only[2:]})

    def test_the_commands_carry_the_modules_and_the_workers(self):
        cmds = check.commands("py", 2, ["tests.test_x", "test_y"])
        self.assertEqual(cmds["lab"], ["py", "-m", "tests.parallel", "--workers", "2", "--only", "tests.test_x"])
        self.assertEqual(cmds["ops"], ["py", "-m", "tests.parallel", "--start", "ops", "--workers", "2",
                                       "--only", "test_y"])
        self.assertNotIn("--only", check.commands("py", 2)["lab"])

    def test_only_runs_no_other_suite(self):
        with mock.patch.object(check, "run", return_value=0) as run, \
                mock.patch.object(check, "branch_facts", return_value=([], [], [])):
            self.assertEqual(check.main(["--only", "ops/tests/test_check.py", "--workers", "3", "--here"]), 0)
        suites, _, workers, _, only = run.call_args.args
        self.assertEqual((suites, workers, only), (["ops"], 3, ["ops/tests/test_check.py"]))

    def test_modules_and_suites_together_are_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            check.main(["lab", "--only", "tests.test_x"])


class TypeCheck(unittest.TestCase):
    def test_same_pin_and_files_as_ci(self):
        step = CI.split("- name: Type check money paths\n", 1)[1].split("\n\n", 1)[0] + "\n"
        self.assertIn("shopt -s nullglob\n", step)
        self.assertIn(f"files=({' '.join(check.MYPY_FILES)})\n", step)
        self.assertIn(f'pip install {check.MYPY_PIN} && mypy {" ".join(check.MYPY_CONFIG)} "${{files[@]}}"\n', step)
        self.assertEqual(check.commands("py", 1)["types"], ["py", "-m", "mypy", *check.mypy_args()])
        self.assertIn(check.MYPY_PIN, check.setup("py")["types"])

    def test_live_parts_are_type_checked_when_they_exist(self):
        # #2491 (split plan P1): the glob expands like ci's nullglob, so no part yet means just live.py and venues.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lab/trading").mkdir(parents=True)
            self.assertEqual(check.mypy_args(root), [*check.MYPY_CONFIG, "lab/trading/live.py", "lab/venues/"])
            for name in ("live_fills.py", "live_ai.py", "livestock.py"):
                (root / "lab/trading" / name).write_text("", encoding="utf-8")
            self.assertEqual(check.mypy_args(root), [*check.MYPY_CONFIG, "lab/trading/live.py",
                                                     "lab/trading/live_ai.py", "lab/trading/live_fills.py",
                                                     "lab/venues/"])

    def run_types(self, codes):
        calls = []

        def fake(cmd, **_):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, codes[len(calls) - 1])
        with mock.patch.object(check.subprocess, "run", side_effect=fake), \
                contextlib.redirect_stdout(io.StringIO()) as out, tempfile.TemporaryDirectory() as tmp:
            code = check.run(["types"], "py", 1, Path(tmp))
        return code, calls, out.getvalue()

    def test_a_type_error_fails_the_check(self):
        # mypy exits 1 on a type error in lab/trading/live.py; check.py must report the suite red, not green.
        code, calls, out = self.run_types([0, 1])
        self.assertEqual(code, 1)
        self.assertEqual([c[2] for c in calls], ["pip", "mypy"])
        self.assertIn("FAIL types", out)

    def test_a_failed_install_fails_without_running_mypy(self):
        code, calls, _ = self.run_types([1])
        self.assertEqual((code, len(calls)), (1, 1))

    def test_clean_types_pass(self):
        self.assertEqual(self.run_types([0, 0])[0], 0)


class BranchProblems(unittest.TestCase):
    def test_clean_branch_passes(self):
        self.assertEqual(check.branch_problems([], []), [])

    def test_migration_number_taken_on_base_fails(self):
        # Regression (#2497, #2554): two parallel PRs both added 0007; the second had to renumber to 0008.
        base = ["0006_options.sql", "0007_option_shadow.sql"]
        out = check.branch_problems(["lab/core/migrations/0007_ratings.sql"], base)
        self.assertEqual(len(out), 1)
        self.assertIn("0007_option_shadow.sql", out[0])
        self.assertEqual(check.branch_problems(["lab/core/migrations/0008_ratings.sql"], base), [])

    def test_same_migration_already_on_base_is_not_a_collision(self):
        base = ["0007_option_shadow.sql"]
        self.assertEqual(check.branch_problems(["lab/core/migrations/0007_option_shadow.sql"], base), [])

    def test_plan_skips_the_branch_check(self):
        with mock.patch.object(check, "branch_facts", side_effect=AssertionError("ran")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.main(["--plan", "--files", "lab/x.py"]), 0)

    def test_a_problem_stops_before_any_suite(self):
        facts = (["lab/core/migrations/0007_ratings.sql"], ["0007_option_shadow.sql"])
        with mock.patch.object(check, "branch_facts", return_value=facts), \
                mock.patch.object(check, "run", side_effect=AssertionError("suites ran")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(check.main(["lint"]), 1)
        self.assertIn("FAIL branch", out.getvalue())


class Cli(unittest.TestCase):
    def plan(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = check.main(["--plan", *argv])
        return code, out.getvalue()

    def test_plan_names_suites_and_the_files_behind_them(self):
        code, out = self.plan("--files", "lab/x.py", "AGENTS.md")
        self.assertEqual(code, 0)
        self.assertEqual([line.split()[0] for line in out.splitlines()], ["lab", "service", "ops", "lint"])
        self.assertIn("AGENTS.md", out)

    def test_all_runs_every_suite(self):
        _, out = self.plan("all")
        self.assertEqual([line.split()[0] for line in out.splitlines()], list(check.SUITES))

    def test_unknown_suite_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            check.main(["--plan", "bogus"])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
