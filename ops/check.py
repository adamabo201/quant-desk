#!/usr/bin/env python3
"""Run the suites `ci` runs (CLAUDE.md "Run, test, deploy") for what this branch changed, one line per suite.

Usage:
    python3 ops/check.py                 # the suites the changed files need, and the lint
    python3 ops/check.py lab ops         # named suites: lab service ops ui lint types, or all
    python3 ops/check.py --plan          # print the suites it would run and why, run nothing
    python3 ops/check.py --base <ref>    # compare with <ref> instead of origin/develop
    python3 ops/check.py --only tests.data.test_news_labels ops/tests/test_check.py --workers 2
                                         # just these test modules (lab or ops, by name or path), nothing else

Why: sessions ran the suites by hand about 2,000 times in a month, each with its own WSL path, venv and flags, and
two of those hand-rolled runs broke shared state (an exported GIT_DIR, 2026-11-11; cp1252 output, 2026-11-11). This
is the one way to run them: the same commands as `ci`, chosen by the same path rules plus the files the ops suite
reads that `ci` leaves to the release PR (`.claude/`, `docs/`, the root `*.md`), the environment cleaned of `GIT_*`
and set to UTF-8, the output of each suite kept in a log and printed only when it fails.

On Windows (Git Bash or PowerShell) it runs itself in WSL (docs/operations/local-pc.md "Work in WSL"): it records the
working tree, untracked files included, as a commit object through a temporary index (the real index and the branch
are not touched), checks that commit out in a throwaway clone at ~/.cache/desk-check/<name> that shares the repo's
objects, and runs there with ~/.venvs/desk. WSL git cannot read a Windows-made worktree, and the doc forbids the
GIT_DIR work-around, so the clone is the supported route. Exit 0 when every suite passed, 1 when one failed, 2 on
a usage or setup error.

Before any suite it checks the branch for what a push only finds out later (retro 2026-11-13,
`.claude/failures.jsonl`): a new `lab/core/migrations/NNNN_*.sql` whose number the base already uses (two parallel PRs
both adding 0007) exits 1 with the fix. (Its `Role:` trailer check went with review-gates' own, 2026-11-22.)

`types` is ci's "Type check money paths" step (#2653): the same pinned mypy, installed into the suites' venv as ci
installs it, on the same files (`lab/trading/live_*.py` expanded here as ci's nullglob does); ops/tests/test_check.py
pins the command to ci.yml.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SUITES = ("lab", "service", "ops", "ui", "lint", "types")
MYPY_PIN = "mypy==1.15.0"
MYPY_CONFIG = ("--config-file", "pyproject.toml")
# ci's `files=(...)`: live.py, its split parts (#2491; a glob that matches nothing drops out) and the venues.
MYPY_FILES = ("lab/trading/live.py", "lab/trading/live_*.py", "lab/venues/")
# The path rules of .github/workflows/ci.yml `changes` (keep in step with it), plus, for ops, what the ops suite
# reads that ci defers to the release PR: the registry and prompts, the docs and the always-loaded root files.
# `types` has no ci filter (ci runs it on every code PR); here it runs when its files or its config change.
# A `!` rule drops the file it names whatever else matched it, as ci's `predicate-quantifier: some-with-excludes`.
# The two are only ever appended to by the PC idea loop; no test reads them from the checkout (#3198).
LOOP_RECORDS = ("!lab/results/local_ideas_raw.jsonl", "!lab/experiments/QUEUE.md")
RULES = {
    "lab": ("lab/**", "terminal/*.py", "tests/**", "requirements.txt", "requirements-test.txt", "requirements-test.lock",
            ".github/workflows/ci.yml", "ops/review_gates.py", *LOOP_RECORDS),
    "service": ("terminal/*.py", "terminal/static/*.html", "tests/terminal/**", "lab/**", "requirements.txt",
                "requirements-test.txt", "requirements.lock", "Dockerfile", *LOOP_RECORDS),
    "ops": ("ops/**", "tests/parallel.py", ".github/**", "changelog.d/**", "CHANGELOG.md", "docs/**",
            "lab/trading/live*.py", "lab/calendars/nyse.py", "Dockerfile", ".dockerignore", "requirements.txt",
            "requirements-test.txt", "requirements.lock", "requirements-test.lock", "requirements-research.txt",
            "requirements-research.lock", "terraform/**", ".claude/**", "*.md"),
    "ui": ("terminal/**", "lab/research/decisions/**", ".github/workflows/ci.yml"),
    "types": ("lab/trading/live.py", "lab/trading/live_*.py", "lab/venues/**", "pyproject.toml"),
}
TAIL_LINES = 40
STRIPPED_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
MIGRATIONS = "lab/core/migrations/"
MIGRATION_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def matches(path: str, pattern: str) -> bool:
    """A ci paths-filter glob: `**` crosses directories, `*` stays inside one."""
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    return fnmatch.fnmatchcase(path, pattern) and path.count("/") == pattern.count("/")


def selects(path: str, rules: tuple[str, ...]) -> bool:
    """A file is in a suite's filter when one rule matches it and no `!` rule names it."""
    if any(matches(path, r[1:]) for r in rules if r.startswith("!")):
        return False
    return any(matches(path, r) for r in rules if not r.startswith("!"))


def select(files: list[str]) -> dict[str, list[str]]:
    """Suite -> the changed files that need it; lint always runs, on everything."""
    chosen = {s: [f for f in files if selects(f, RULES[s])] for s in RULES}
    chosen = {s: fs for s, fs in chosen.items() if fs}
    chosen["lint"] = []
    return chosen


def mypy_args(root: Path = Path(".")) -> list[str]:
    """MYPY_CONFIG plus MYPY_FILES with each glob expanded under `root`, sorted, as bash nullglob expands ci's list."""
    files: list[str] = []
    for f in MYPY_FILES:
        files += sorted(p.relative_to(root).as_posix() for p in root.glob(f)) if "*" in f else [f]
    return [*MYPY_CONFIG, *files]


def split_only(only: list[str]) -> dict[str, list[str]]:
    """``--only`` modules by suite: ``ops/tests/...``, ``ops.tests.*`` and a bare ``test_x`` are ops modules (the ops
    runner names them ``test_x``); everything else is a lab module (``tests.x.test_y`` or ``tests/x/test_y.py``)."""
    out: dict[str, list[str]] = {}
    for name in only:
        dotted = name.replace("\\", "/").removesuffix(".py").replace("/", ".")
        suite = "ops" if dotted.startswith("ops.tests.") or "." not in dotted else "lab"
        out.setdefault(suite, []).append(name)
    return out


def commands(py: str, workers: int, only: list[str] | None = None) -> dict[str, list[str]]:
    picked = split_only(only or [])
    ruff = shutil.which("ruff") or next((str(p) for p in [Path.home() / ".local/bin/ruff"] if p.exists()), None)
    nodes = sorted(str(p) for p in Path("terminal/static").glob("*-test.mjs"))
    return {
        "lab": [py, "-m", "tests.parallel", "--workers", str(workers),
                *(["--only", *picked["lab"]] if "lab" in picked else [])],
        "service": [py, "-m", "unittest", "tests.terminal.test_service", "tests.terminal.test_replay", "-q"],
        "ops": [py, "-m", "tests.parallel", "--start", "ops", "--workers", str(workers),
                *(["--only", *picked["ops"]] if "ops" in picked else [])],
        "ui": ["node", "--test", *nodes],
        "lint": [ruff, "check", "."] if ruff else [py, "-m", "ruff", "check", "."],
        "types": [py, "-m", "mypy", *mypy_args()],
    }


def setup(py: str) -> dict[str, list[str]]:
    """What a suite installs first, as ci does; pip is a no-op once the pinned version is there."""
    return {"types": [py, "-m", "pip", "install", "-q", "--disable-pip-version-check", MYPY_PIN]}


def suite_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The caller's environment without GIT_* overrides (a test's `git init` would inherit them and write into the
    shared .git/config, docs/operations/local-pc.md) and with UTF-8 I/O."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if k not in STRIPPED_ENV}
    env["PYTHONUTF8"] = "1"
    return env


def python_for_suites() -> str:
    for cand in (os.environ.get("DESK_PY"), str(Path.home() / ".venvs/desk/bin/python"), ".venv/bin/python"):
        if cand and Path(cand).exists():
            return cand
    return sys.executable


def git(*args: str, env: dict[str, str] | None = None) -> str:
    # rstrip only: `status --porcelain` starts with a status column that may be a space (" M ci.yml").
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, env=env).stdout.rstrip()


def changed_files(base: str) -> list[str]:
    """Committed on this branch since `base`, plus staged, unstaged and untracked files."""
    files = set(git("diff", "--name-only", f"{base}...HEAD").splitlines())
    for line in git("status", "--porcelain", "--untracked-files=all").splitlines():
        files.add(line[3:].split(" -> ")[-1].strip('"'))
    return sorted(f for f in files if f)


def branch_problems(added: list[str], on_base: list[str]) -> list[str]:
    """`added`: paths the branch adds; `on_base`: the migration file names on the base. Returns one line per
    migration the migration runner would refuse."""
    out = []
    taken = {m.group(1): name for name in on_base if (m := MIGRATION_NAME.match(name))}
    for path in added:
        name = path.rsplit("/", 1)[-1]
        m = MIGRATION_NAME.match(name) if path.startswith(MIGRATIONS) else None
        if m and taken.get(m.group(1), name) != name:
            out.append(f"{path}: migration {m.group(1)} is already {taken[m.group(1)]} on the base; renumber it to "
                       f"the next free number after rebasing (lab/core/desk_db.py refuses duplicates and gaps)")
    return out


def branch_facts(base: str) -> tuple[list[str], list[str]]:
    """The inputs of branch_problems from git; empty when the base cannot be resolved (a clone without it)."""
    try:
        added = git("diff", "--name-only", "--diff-filter=A", f"{base}...HEAD", "--", MIGRATIONS).splitlines()
        added += git("ls-files", "--others", "--exclude-standard", "--", MIGRATIONS).splitlines()
        on_base = git("ls-tree", "--name-only", base, MIGRATIONS).splitlines()
    except subprocess.CalledProcessError:
        return [], []
    return added, [p.rsplit("/", 1)[-1] for p in on_base]


def run(suites: list[str], py: str, workers: int, log_dir: Path, only: list[str] | None = None) -> int:
    cmds, pre, env, failed = commands(py, workers, only), setup(py), suite_env(), []
    log_dir.mkdir(parents=True, exist_ok=True)
    for s in suites:
        log = log_dir / f"{s}.log"
        start = time.monotonic()
        with log.open("w", encoding="utf-8") as out:
            code = 0
            for cmd in ([pre[s]] if s in pre else []) + [cmds[s]]:
                code = code or subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, env=env).returncode
        took = f"{time.monotonic() - start:.0f}s"
        if code == 0:
            print(f"PASS {s:<8}{took:>6}", flush=True)
            continue
        failed.append(s)
        print(f"FAIL {s:<8}{took:>6}  {' '.join(cmds[s])}  (full log: {log})", flush=True)
        print("".join(log.read_text(encoding="utf-8", errors="replace").splitlines(True)[-TAIL_LINES:]), flush=True)
    print(f"{'red: ' + ' '.join(failed) if failed else 'green'} ({len(suites)} suites)")
    return 1 if failed else 0


def wsl_path(win: str) -> str:
    """C:/Users/x or C:\\Users\\x -> /mnt/c/Users/x."""
    win = win.replace("\\", "/")
    m = re.match(r"^([A-Za-z]):/(.*)$", win)
    return f"/mnt/{m.group(1).lower()}/{m.group(2)}" if m else win


def snapshot_commit() -> str:
    """The working tree, untracked files included, as a commit on top of HEAD, built through a throwaway index so
    neither the real index nor any ref changes. The object stays unreferenced; git gc drops it later."""
    with tempfile.TemporaryDirectory() as tmp:
        idx = Path(tmp) / "index"
        real = Path(git("rev-parse", "--git-path", "index"))
        if real.exists():
            shutil.copyfile(real, idx)
        env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
        git("add", "-A", env=env)
        tree = git("write-tree", env=env)
    return git("commit-tree", tree, "-p", "HEAD", "-m", "ops/check.py snapshot")


def run_in_wsl(argv: list[str], base: str) -> int:
    if not shutil.which("wsl.exe") and not shutil.which("wsl"):
        print("ops/check.py: no WSL here; run it from WSL (docs/operations/local-pc.md)", file=sys.stderr)
        return 2
    top = git("rev-parse", "--show-toplevel")
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    sha, base_sha = snapshot_commit(), git("rev-parse", base)
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", Path(top).name) + "-" + hashlib.sha1(top.encode()).hexdigest()[:6]
    dest = f"$HOME/.cache/desk-check/{name}"
    script = (
        "set -e; "
        f'd="{dest}"; '
        f'[ -d "$d/.git" ] || git clone -q --shared --no-checkout "{wsl_path(common)}" "$d"; '
        f'cd "$d"; git checkout -q -f --detach {sha}; git clean -fdq; '
        f'exec python3 ops/check.py --base {base_sha} --here {" ".join(argv)}'
    )
    distro = os.environ.get("DESK_WSL_DISTRO", "Ubuntu-24.04")
    print(f"running in WSL ({distro}) on a snapshot of {top} ({sha[:9]})", flush=True)
    env = {**suite_env(), "MSYS_NO_PATHCONV": "1"}
    return subprocess.run(["wsl.exe", "-d", distro, "--exec", "bash", "-lc", script], env=env).returncode


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("suites", nargs="*", help="lab service ops ui lint types, or all (default: the changed files decide)")
    ap.add_argument("--plan", action="store_true", help="print the suites and why, run nothing")
    ap.add_argument("--base", default="origin/develop")
    ap.add_argument("--files", nargs="*", help="use these changed files instead of git's")
    ap.add_argument("--workers", type=int, default=int(os.environ.get("CI_WORKERS", "8")))
    ap.add_argument("--only", nargs="+", metavar="MODULE",
                    help="run only these test modules (tests.x.test_y, ops/tests/test_z.py); no other suite, no lint")
    ap.add_argument("--here", action="store_true", help=argparse.SUPPRESS)  # set by the WSL re-run
    args = ap.parse_args(argv)
    if args.only and args.suites:
        ap.error("--only picks the suites itself; name modules or suites, not both")
    unknown = [s for s in args.suites if s not in (*SUITES, "all")]
    if unknown:
        ap.error(f"unknown suite(s) {unknown}; choose from {', '.join(SUITES)} or all")
    os.chdir(git("rev-parse", "--show-toplevel"))
    if not args.plan and not args.here:  # --here runs on a snapshot commit; its caller checked
        problems = branch_problems(*branch_facts(args.base))
        for line in problems:
            print(f"FAIL branch   {line}", flush=True)
        if problems:
            return 1
    if os.name == "nt" and not args.plan and not args.here:
        rest = [*args.suites, "--workers", str(args.workers), *(["--files", *args.files] if args.files else []),
                *(["--only", *args.only] if args.only else [])]
        return run_in_wsl(rest, args.base)
    if args.only:
        chosen = split_only(args.only)
    elif args.suites:
        chosen = {s: [] for s in (SUITES if "all" in args.suites else args.suites)}
    else:
        chosen = select(args.files if args.files is not None else changed_files(args.base))
    order = [s for s in SUITES if s in chosen]
    if args.plan:
        for s in order:
            why = chosen[s]
            print(f"{s:<8} {', '.join(why[:3]) + (f' (+{len(why) - 3})' if len(why) > 3 else '') if why else 'always'}")
        return 0
    log_dir = Path(tempfile.gettempdir()) / "desk-check" / str(os.getpid())
    return run(order, python_for_suites(), args.workers, log_dir, args.only)


if __name__ == "__main__":
    sys.exit(main())
