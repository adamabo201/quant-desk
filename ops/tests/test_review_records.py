"""Tests for the deploy-review records in docs/reviews/: `reviewed_through` must be a full, resolvable commit sha (#477).

The deploy-review routine writes `reviewed_through: <sha>` on line 3 of each record, and the next run starts from it.
Four records once carried a hand-completed sha that is not a commit in this repository, so nothing could resolve
where that review stopped. docs/process/deploy-review-playbook.md now says to take the sha from `git rev-parse HEAD`; these
tests hold the records to it (run: python -m unittest discover -s ops/tests -p 'test_*.py').

Two checks, because they need different things from the checkout:
  * the format (exactly 40 lowercase hex characters) needs only the files, so it runs everywhere;
  * the resolution (`git cat-file -e <sha>^{commit}`) needs the commit's history. ci.yml's ops job checks out the
    full history (`fetch-depth: 0`) and sets REVIEW_RECORDS_REQUIRE_HISTORY=1, so in `ci` the check always runs and
    a missing history fails it. Elsewhere it is skipped, with the reason and the records it could not decide, only
    when the history is genuinely absent: no git or no work tree, or a shallow clone whose missing shas may lie
    beyond its boundary. A value git resolves passes even on a shallow clone; one it cannot resolve never passes.

Where ci runs it: the ops job runs on code PRs, on PRs that add or correct a record (docs/reviews/** is in the `changes`
job's `code` filter) and on every release PR. The deploy-review routine's own push to main is an inert review push
that skips it, so a bad record is first caught by the next release PR (its candidate merges origin/main), or by a
code PR into develop once a back-merge has carried the record there.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ops.tests import gitquiet

ROOT = Path(__file__).resolve().parents[2]
REVIEWS = ROOT / "docs" / "reviews"
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"
PLAYBOOK = ROOT / "docs" / "process" / "deploy-review-playbook.md"
FULL_SHA = re.compile(r"[0-9a-f]{40}")
FIELD = re.compile(r"^reviewed_through:[ \t]*(.*?)[ \t]*$", re.M)
# Set to 1 where the checkout is meant to hold the full history (ci.yml's ops job): a missing history then fails the
# resolution check instead of skipping it.
REQUIRE_HISTORY = "REVIEW_RECORDS_REQUIRE_HISTORY"
NAMED = 10  # records a message names before it counts the rest (a depth-1 clone misses nearly all of them)


def reviewed_through(text: str) -> str | None:
    """The value of the first `reviewed_through:` line that starts a line (prose that mentions the field in
    backticks does not start with it), or None when the record has none."""
    m = FIELD.search(text)
    return m.group(1) if m else None


def format_problem(sha: str | None) -> str | None:
    """Why this value is not an acceptable `reviewed_through`, or None when it is a full 40-hex sha."""
    if sha is None:
        return "no `reviewed_through:` line"
    if not FULL_SHA.fullmatch(sha):
        return f"{sha!r} is not 40 lowercase hex characters"
    return None


def records(root: Path = ROOT) -> list[Path]:
    return sorted((root / "docs" / "reviews").glob("*.md"))


def history_required(env=os.environ) -> bool:
    return env.get(REQUIRE_HISTORY) == "1"


def git(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """git in `root`; a missing git binary reads as a failed command (exit 127), never as an exception."""
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, env=env)
    except FileNotFoundError:
        return subprocess.CompletedProcess(["git", *args], 127, "", "git: not found")


def unresolved(root: Path, env: dict | None = None) -> dict[str, str]:
    """{record name: sha} for each record whose 40-hex `reviewed_through` `git cat-file -e` cannot resolve in `root`.
    A malformed value is left to the format check, so git is never asked about it."""
    missing = {}
    for p in records(root):
        sha = reviewed_through(p.read_text(encoding="utf-8"))
        if sha is None or not FULL_SHA.fullmatch(sha):
            continue
        if git(root, "cat-file", "-e", f"{sha}^{{commit}}", env=env).returncode != 0:
            missing[p.name] = sha
    return missing


def decide(missing: dict[str, str], *, git_ok: bool, shallow: bool, required: bool) -> tuple[str, str]:
    """The resolution check's outcome, ("pass" | "fail" | "skip", why), from what git could tell.

    A value git resolves is a commit, so an empty `missing` passes, shallow clone or not. A value it cannot resolve
    is made up on a full clone (fail); on a shallow clone it may be a real commit beyond the boundary, so it is
    undecidable there: skipped with the records named, unless the history is required (ci), which fails. Without
    git or a work tree nothing can be decided: skipped, or failed where required. Never "pass" while a 40-hex
    value is unresolved."""
    if not git_ok:
        why = "git or a git work tree is unavailable here, so no reviewed_through can be resolved"
        if required:
            return "fail", f"{why}, but {REQUIRE_HISTORY}=1 requires the history (ci.yml's ops job)"
        return "skip", why
    if not missing:
        return "pass", ""
    listed = sorted(missing.items())
    names = ", ".join(f"{name} ({sha})" for name, sha in listed[:NAMED])
    if len(listed) > NAMED:
        names += f" and {len(listed) - NAMED} more"
    if shallow:
        if required:
            return "fail", (f"shallow clone, but {REQUIRE_HISTORY}=1 requires the full history: ci.yml's ops job "
                            f"must check out with fetch-depth: 0 so these can be resolved: {names}")
        return "skip", (f"shallow clone: history before its boundary is absent, so these may be real commits or made "
                        f"up; a full clone (or ci) decides: {names}")
    return "fail", (f"reviewed_through is not a commit in this repository (git cat-file -e failed): {names}; "
                    f"take it from `git rev-parse HEAD` (#477). The deploy-review routine pushes records to main "
                    f"unchecked, so a PR can inherit one it never touched: correct line 3 in a PR into develop that "
                    f"edits only that record (back-merge main first if develop lacks it)")


def resolution(root: Path, required: bool, env: dict | None = None) -> tuple[str, str]:
    """Probe the checkout at `root`, resolve every record's sha there and decide."""
    git_ok = git(root, "rev-parse", "--git-dir", env=env).returncode == 0
    shallow = git_ok and git(root, "rev-parse", "--is-shallow-repository", env=env).stdout.strip() == "true"
    return decide(unresolved(root, env) if git_ok else {}, git_ok=git_ok, shallow=shallow, required=required)


def job(workflow: str, name: str) -> str:
    """The text of one job of a workflow, from its `  <name>:` line to the next job's."""
    body = workflow[workflow.index("\njobs:\n"):]
    starts = [(m.group(1), m.start()) for m in re.finditer(r"^  ([A-Za-z0-9_-]+):\n", body, re.M)]
    for i, (found, start) in enumerate(starts):
        if found == name:
            return body[start:starts[i + 1][1] if i + 1 < len(starts) else len(body)]
    raise KeyError(f"no job {name!r}")


def steps(job_text: str) -> list[str]:
    """The job's steps, each from its `      - ` line to the next one."""
    return ["- " + s for s in job_text.split("\n      - ")[1:]]


class Validator(unittest.TestCase):
    """The checks themselves: what they accept and what they refuse, on synthetic text."""

    def test_accepts_a_full_sha_on_its_own_line(self):
        sha = "53e06ff7ee109cb2abeeed9396d0bc3fae409841"
        text = f"# Post-deploy review: 53e06ff\n\nreviewed_through: {sha}\n\nRange: a..b\n"
        self.assertEqual(reviewed_through(text), sha)
        self.assertIsNone(format_problem(sha))

    def test_refuses_short_long_uppercase_and_non_hex(self):
        for bad in ("53e06ff", "53e06ff7ee109cb2abeeed9396d0bc3fae40984", "53e06ff7ee109cb2abeeed9396d0bc3fae4098411",
                    "53E06FF7EE109CB2ABEEED9396D0BC3FAE409841", "53e06ff7ee109cb2abeeed9396d0bc3fae40984g", ""):
            with self.subTest(bad=bad):
                self.assertIsNotNone(format_problem(bad))

    def test_a_record_without_the_field_is_refused(self):
        self.assertIsNone(reviewed_through("# Review\n\nOnly prose about `reviewed_through` in backticks.\n"))
        self.assertIn("no `reviewed_through:` line", format_problem(None))

    def test_the_first_line_that_starts_with_the_field_counts(self):
        a, b = "a" * 40, "b" * 40
        self.assertEqual(reviewed_through(f"reviewed_through: {a}\nreviewed_through: {b}\n"), a)
        self.assertEqual(reviewed_through(f"reviewed_through:   {a}   \n"), a)


class Decide(unittest.TestCase):
    """When the resolution check passes, fails or skips (#477: it may skip only when the history is genuinely
    absent, and never pass on a sha git could not resolve)."""
    BAD = {"2026-09-26-1734-53e06ff.md": "53e06ff8a1b01b6a8cf6d2da3ea2f86e1ccd67e5"}

    def test_everything_resolved_passes_even_on_a_shallow_clone(self):
        for shallow in (False, True):
            for required in (False, True):
                self.assertEqual(decide({}, git_ok=True, shallow=shallow, required=required), ("pass", ""))

    def test_an_unresolved_sha_on_a_full_clone_fails_whether_or_not_history_is_required(self):
        for required in (False, True):
            outcome, why = decide(self.BAD, git_ok=True, shallow=False, required=required)
            self.assertEqual(outcome, "fail")
            self.assertIn("53e06ff8a1b01b6a8cf6d2da3ea2f86e1ccd67e5", why)
            self.assertIn("git rev-parse HEAD", why)
            # A PR that never touched the record goes red for it: the message says where it came from and the fix.
            self.assertIn("pushes records to main unchecked", why)
            self.assertIn("PR into develop that edits only that record", why)

    def test_an_unresolved_sha_on_a_shallow_clone_skips_naming_it_unless_history_is_required(self):
        outcome, why = decide(self.BAD, git_ok=True, shallow=True, required=False)
        self.assertEqual(outcome, "skip")
        self.assertIn("shallow clone", why)
        self.assertIn("2026-09-26-1734-53e06ff.md (53e06ff8a1b01b6a8cf6d2da3ea2f86e1ccd67e5)", why)
        outcome, why = decide(self.BAD, git_ok=True, shallow=True, required=True)
        self.assertEqual(outcome, "fail")
        self.assertIn("fetch-depth: 0", why)

    def test_no_git_skips_unless_history_is_required(self):
        self.assertEqual(decide({}, git_ok=False, shallow=False, required=False)[0], "skip")
        outcome, why = decide({}, git_ok=False, shallow=False, required=True)
        self.assertEqual(outcome, "fail")
        self.assertIn(REQUIRE_HISTORY, why)

    def test_never_pass_with_an_unresolved_sha(self):
        for git_ok in (False, True):
            for shallow in (False, True):
                for required in (False, True):
                    missing = self.BAD if git_ok else {}
                    outcome = decide(missing, git_ok=git_ok, shallow=shallow, required=required)[0]
                    if missing or not git_ok:
                        self.assertNotEqual(outcome, "pass", (git_ok, shallow, required))

    def test_a_long_list_names_the_first_records_and_counts_the_rest(self):
        missing = {f"r{i:03d}.md": f"{i:040x}" for i in range(NAMED + 5)}
        why = decide(missing, git_ok=True, shallow=False, required=False)[1]
        self.assertIn(f"r000.md ({0:040x})", why)
        self.assertIn(f"r{NAMED - 1:03d}.md", why)
        self.assertNotIn(f"r{NAMED:03d}.md", why)
        self.assertIn(" and 5 more", why)

    def test_only_the_value_1_requires_the_history(self):
        self.assertTrue(history_required({REQUIRE_HISTORY: "1"}))
        for env in ({}, {REQUIRE_HISTORY: ""}, {REQUIRE_HISTORY: "0"}, {REQUIRE_HISTORY: "true"}):
            self.assertFalse(history_required(env), env)


@unittest.skipUnless(shutil.which("git"), "needs git")
class RealGit(unittest.TestCase):
    """resolution() against real repositories: a full clone, a depth-1 clone and a directory without git."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="review-records-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        cfg = self.tmp / "gitconfig"
        cfg.write_text("[user]\n\tname = T\n\temail = t@example.invalid\n[commit]\n\tgpgsign = false\n"
                       + gitquiet.GITCONFIG)  # no detached auto-maintenance in these repos (#559)
        # The ceiling keeps git from reading a directory here as part of an outer repository.
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                    "GIT_CONFIG_GLOBAL": str(cfg), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CEILING_DIRECTORIES": str(self.tmp.resolve())}
        self.origin = self.tmp / "origin"
        self.origin.mkdir()
        self.run_git(self.origin, "init", "-q")
        self.shas = []
        for n in range(3):
            self.run_git(self.origin, "commit", "-q", "--allow-empty", "-m", f"c{n}")
            self.shas.append(self.run_git(self.origin, "rev-parse", "HEAD").stdout.strip())

    def run_git(self, cwd, *args):
        result = git(cwd, *args, env=self.env)
        self.assertEqual(result.returncode, 0, (args, result.stderr))
        return result

    def record(self, repo: Path, sha: str, name: str = "r.md"):
        (repo / "docs" / "reviews").mkdir(parents=True, exist_ok=True)
        (repo / "docs" / "reviews" / name).write_text(f"# Review\n\nreviewed_through: {sha}\n")

    def made_up(self, sha: str) -> str:
        return sha[:7] + ("0" if sha[7] != "0" else "1") + sha[8:]

    def test_a_full_clone_passes_real_shas_and_fails_a_made_up_one(self):
        self.record(self.origin, self.shas[0], "old.md")
        self.record(self.origin, self.shas[2], "head.md")
        self.assertEqual(resolution(self.origin, required=True, env=self.env), ("pass", ""))
        bad = self.made_up(self.shas[0])                          # same 7-char prefix, as in #477
        self.assertEqual(bad[:7], self.shas[0][:7])
        self.record(self.origin, bad, "bad.md")
        for required in (False, True):
            outcome, why = resolution(self.origin, required=required, env=self.env)
            self.assertEqual(outcome, "fail")
            self.assertIn(f"bad.md ({bad})", why)
            self.assertNotIn("old.md", why)

    def test_a_shallow_clone_resolves_what_it_holds_and_never_passes_what_it_does_not(self):
        clone = self.tmp / "clone"
        self.run_git(self.tmp, "clone", "-q", "--depth", "1", self.origin.as_uri(), str(clone))
        self.assertEqual(self.run_git(clone, "rev-parse", "--is-shallow-repository").stdout.strip(), "true")
        self.record(clone, self.shas[2], "head.md")               # the checked-out commit is present
        self.assertEqual(resolution(clone, required=True, env=self.env), ("pass", ""))
        self.record(clone, self.shas[0], "old.md")                # real, but beyond the depth-1 boundary
        outcome, why = resolution(clone, required=False, env=self.env)
        self.assertEqual(outcome, "skip")
        self.assertIn(f"old.md ({self.shas[0]})", why)
        self.assertEqual(resolution(clone, required=True, env=self.env)[0], "fail")
        self.record(clone, self.made_up(self.shas[2]), "bad.md")  # made up: still never a pass
        self.assertEqual(resolution(clone, required=False, env=self.env)[0], "skip")
        self.assertEqual(resolution(clone, required=True, env=self.env)[0], "fail")

    def test_a_directory_without_git_history_skips_or_fails_where_required(self):
        plain = self.tmp / "export"
        plain.mkdir()
        self.record(plain, self.shas[0])
        outcome, why = resolution(plain, required=False, env=self.env)
        self.assertEqual(outcome, "skip")
        self.assertIn("unavailable", why)
        self.assertEqual(resolution(plain, required=True, env=self.env)[0], "fail")


class Records(unittest.TestCase):
    """Every docs/reviews/*.md as committed."""

    def test_the_reviews_directory_has_records(self):
        self.assertTrue(records(), f"no review records under {REVIEWS}")

    def test_every_record_has_a_full_40_hex_reviewed_through(self):
        bad = {p.name: why for p in records()
               if (why := format_problem(reviewed_through(p.read_text(encoding="utf-8"))))}
        self.assertEqual(bad, {}, "write reviewed_through from `git rev-parse HEAD`, never by hand "
                                  "(docs/process/deploy-review-playbook.md, #477)")

    def test_every_reviewed_through_resolves_to_a_commit(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # git finds this repo from ROOT
        outcome, why = resolution(ROOT, history_required(), env=env)
        if outcome == "skip":
            self.skipTest(why)
        self.assertEqual(outcome, "pass", why)


class WhereItRuns(unittest.TestCase):
    """ci runs the resolution check for real (#477): before, the ops job's depth-1 checkout made it skip there."""

    def test_the_ops_job_checks_out_the_full_history_and_requires_it(self):
        ops = job(CI_YML.read_text(), "ops")
        checkout = [s for s in steps(ops) if "uses: actions/checkout" in s]
        self.assertEqual(len(checkout), 1)
        self.assertRegex(checkout[0], r"\n\s+fetch-depth: 0\n")
        suite = [s for s in steps(ops) if "python -m tests.parallel --start ops" in s]
        self.assertEqual(len(suite), 1)
        self.assertRegex(suite[0], rf'\n\s+{REQUIRE_HISTORY}: "1"\n')

    def test_a_records_only_pr_still_runs_this_check_with_history_required(self):
        # 2026-10-30: when a PR's ops-relevant files are only records, fragments or CHANGELOG.md, the ops job skips
        # the whole suite and runs this module by name instead; it must still require the full history.
        ops = job(CI_YML.read_text(), "ops")
        light = [s for s in steps(ops) if "needs.changes.outputs.ops_full == 'false'" in s]
        self.assertEqual(len(light), 1)
        self.assertIn("python -m unittest ops.tests.test_review_records", light[0])
        self.assertRegex(light[0], rf'\n\s+{REQUIRE_HISTORY}: "1"\n')
        changes = job(CI_YML.read_text(), "changes")
        ops_full = changes.split("            ops_full:\n", 1)[1].split("\n\n")[0]
        self.assertNotIn("docs/reviews", ops_full)    # a records-only PR takes the light path

    def test_a_pr_that_adds_or_corrects_a_record_runs_the_ops_job(self):
        # The ops job runs when the `changes` job's `code` filter matches (a docs-only PR skips it), so the filter must
        # list docs/reviews/**: otherwise a PR that adds or fixes a record merges green without the check (#477 review).
        workflow = CI_YML.read_text()
        gate = job(workflow, "ops").split("\n    steps:\n", 1)[0]
        self.assertIn("needs.changes.outputs.code != 'false' && needs.changes.outputs.ops != 'false'", gate)  # #875
        changes = job(workflow, "changes")
        filters = changes[changes.index("filters: |\n"):]
        code = filters.split("            code:\n", 1)[1].split("            docker:\n")[0]
        self.assertRegex(code, r"(?m)^\s+- 'docs/reviews/\*\*'$")
        ops = filters.split("            ops:\n", 1)[1].split("\n\n")[0]
        self.assertRegex(ops, r"(?m)^\s+- 'docs/reviews/\*\*'$")

    def test_the_job_parser_reads_one_job_only(self):
        ops = job(CI_YML.read_text(), "ops")
        self.assertTrue(ops.startswith("  ops:\n"))
        self.assertIn("discover -s ops", ops)
        self.assertNotIn("\n  docker:\n", ops)
        self.assertNotIn("unittest discover -s tests", ops)

    def test_the_playbook_says_git_rev_parse_head(self):
        # The review runs on demand from the playbook alone (the routine prompt was retired on 2026-11-12, #2307).
        text = PLAYBOOK.read_text()
        writing = text.split("### 3. Writing it", 1)[1].split("\n### ", 1)[0]
        self.assertIn("git rev-parse HEAD", writing)
        self.assertIn("git cat-file -e", writing)
        self.assertNotIn("<full head sha>", text)         # the old stored prompt's wording that invited #477


if __name__ == "__main__":
    unittest.main()
