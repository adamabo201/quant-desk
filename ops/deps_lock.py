"""The hashed lock files: every package (transitive ones too) pinned to one version and its PyPI sha256 hashes.

The requirement files stay the human-edited inputs (top-level pins only); each lock is generated from them with uv,
for the Dockerfile's Python on every platform (`--universal`: the image builds on Cloud Build's x86_64 for the VM and on
the arm64 image-build runner, CI on the x86_64 self-hosted runner). pip installs a lock with `--require-hashes
--no-deps`, so two builds of one commit install the same bytes.

    requirements.lock           <- requirements.txt                                    the image, the service and ops jobs
    requirements-test.lock      <- requirements.txt + requirements-test.txt            the suites (ci, a local .venv)
    requirements-research.lock  <- requirements-research.txt + requirements-test.txt   the PC's research venv

The test and research locks are constrained by requirements.lock, so every package the image has is the same version
in CI and on the PC.

    python3 ops/deps_lock.py             # refresh the locks after editing a requirements file (needs uv)
    python3 ops/deps_lock.py --upgrade   # also move the unpinned transitive packages to their newest versions
    python3 ops/deps_lock.py --check     # stdlib, offline: each lock matches its inputs (ops/tests/test_deps_lock.py)
"""
import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "requirements.lock"
# (lock, its inputs, the lock that constrains it)
LOCKS = (
    (BASE, ("requirements.txt",), None),
    ("requirements-test.lock", ("requirements.txt", "requirements-test.txt"), BASE),
    ("requirements-research.lock", ("requirements-research.txt", "requirements-test.txt"), BASE),
)
REFRESH = "python3 ops/deps_lock.py"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)")


def norm(name: str) -> str:
    """PEP 503: one spelling per project (typing_extensions == typing-extensions == Typing.Extensions)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def input_pins(path: Path) -> dict[str, str]:
    """The top-level `name==version` pins of a requirements file, following `-r` includes. Any other requirement
    form is refused: the inputs pin exact versions (AGENTS.md "Zero debt")."""
    pins: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.split(" #")[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r "):
            pins.update(input_pins(path.parent / line[3:].strip()))
            continue
        m = PIN.match(line)
        if not m:
            raise ValueError(f"{path.name}: {line!r} is not an exact `name==version` pin")
        pins[norm(m.group(1))] = m.group(2)
    return pins


def lock_entries(text: str) -> dict[str, dict]:
    """A uv-compiled lock: name -> {version, hashes, via}; `via` is the `-r`/`-c` files the annotation names."""
    entries: dict[str, dict] = {}
    current = None
    for line in text.splitlines():
        if not line.strip():
            continue
        m = PIN.match(line)
        if m:
            current = {"version": m.group(2), "hashes": 0, "via": set()}
            entries[norm(m.group(1))] = current
        elif current is not None and line.strip().startswith("--hash=sha256:"):
            current["hashes"] += 1
        elif current is not None and (f := re.search(r"#\s+(?:via\s+)?-[rc]\s+(\S+)", line)):
            current["via"].add(f.group(1))
        elif not line.startswith(("#", " ")):
            raise ValueError(f"unexpected lock line {line!r}")
    return entries


def check(root: Path = ROOT) -> list[str]:
    """Every problem that makes a lock stale or unsafe, as one line each; empty when all are current."""
    problems: list[str] = []
    parsed = {}
    for lock, inputs, constraint in LOCKS:
        path = root / lock
        if not path.exists():
            problems.append(f"{lock} is missing")
            continue
        entries = parsed[lock] = lock_entries(path.read_text())
        direct: dict[str, str] = {}
        for name in inputs:
            direct.update(input_pins(root / name))
        for name, version in sorted(direct.items()):
            got = entries.get(name, {}).get("version")
            if got != version:
                problems.append(f"{lock}: {name} is {got or 'absent'}, the inputs pin {version}")
        # A package the lock says an input asks for, but no input names any more (a removed top-level pin).
        listed = {name for name, e in entries.items() if any(v.endswith(".txt") for v in e["via"])}
        for name in sorted(listed - set(direct)):
            problems.append(f"{lock}: {name} is pinned as a top-level input, but no input names it")
        for name, e in sorted(entries.items()):
            if not e["hashes"]:
                problems.append(f"{lock}: {name} has no --hash")
        if constraint and constraint in parsed:
            for name, e in sorted(parsed[constraint].items()):
                if name in entries and entries[name]["version"] != e["version"]:
                    problems.append(f"{lock}: {name} {entries[name]['version']} differs from {constraint}'s {e['version']}")
    return problems


def compile_locks(upgrade: bool) -> int:
    uv = shutil.which("uv")
    if not uv:
        print("uv is not on PATH (docs/operations/local-pc.md: ~/.local/bin/uv)", file=sys.stderr)
        return 2
    py = subprocess.run(["bash", "ops/python_version.sh", "Dockerfile"], cwd=ROOT, capture_output=True, text=True,
                        check=True).stdout.strip()
    for lock, inputs, constraint in LOCKS:
        cmd = [uv, "pip", "compile", *inputs, *(["-c", constraint] if constraint else []), "--universal",
               "--python-version", py, "--generate-hashes", "--custom-compile-command", REFRESH, "-o", lock, "-q",
               *(["--upgrade"] if upgrade else [])]
        print(" ".join(cmd[1:]), flush=True)
        subprocess.run(cmd, cwd=ROOT, check=True)
    problems = check()
    for p in problems:
        print(p, file=sys.stderr)
    return 1 if problems else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="verify the locks against their inputs, offline")
    ap.add_argument("--upgrade", action="store_true", help="refresh the transitive packages to their newest versions")
    args = ap.parse_args(argv)
    if args.check:
        problems = check()
        for p in problems:
            print(p)
        print(f"stale: run `{REFRESH}`" if problems else "locks current")
        return 1 if problems else 0
    return compile_locks(args.upgrade)


if __name__ == "__main__":
    sys.exit(main())
