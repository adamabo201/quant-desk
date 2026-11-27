"""The production image, checked without Docker: ci's `docker` job on the self-hosted runner (Actions budget 2026-10-25).

The self-hosted runner has no Docker, and GitHub's hosted runner was the last hosted cost of a release (the image build on
every release PR). This replays the Dockerfile's final stage in a temporary directory instead:

- every COPY takes exactly the files Docker's build context would hold, filtered by .dockerignore with Docker's own
  rules (last match wins, `!` re-includes, a pattern that matches a parent directory matches what is inside it);
- `pip install` runs into a fresh venv on the Python the Dockerfile names (the job's setup-python reads the same tag);
- every `python3 ...` RUN runs inside the copied tree (today `lab.predmarkets.forecast_review --check`);
- `apt-get` lines (and the `dpkg-query` record of package versions that may end one) are system packages of the base
  image; Cloud Build's build of main proves them, and a failed Cloud Build build leaves the running deployment in place
  (ops/release.sh then reports the deploy as not live);
- then the service module imports from the copied tree with every socket connect refused, as `docker run --network
  none` did. Code that needs a file the image leaves out fails here, not at deploy (#40, #78).

Any other instruction or RUN fails the check with a note to teach it here, so a Dockerfile change can never be skipped
silently. The real Docker build is still one click away: the manual `image-build` workflow.

    python3 ops/github/image_check.py            # replay and check (CI)
    python3 ops/github/image_check.py --plan     # print the steps only
"""
import argparse
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KNOWN = {"FROM", "RUN", "WORKDIR", "COPY", "ENV", "EXPOSE", "ENTRYPOINT", "CMD", "ARG", "LABEL"}
# The Dockerfile's record of its apt package versions (apt is not version-pinned); skipped with the apt-get RUN it ends.
APT_MANIFEST = " && dpkg-query -W > /opt/apt-packages.txt"
IMPORT_CHECK = (
    "import socket, sys\n"
    "def _refused(*a, **k):\n"
    "    raise OSError('no network in the image check')\n"
    "socket.socket.connect = socket.socket.connect_ex = _refused\n"
    "socket.create_connection = socket.getaddrinfo = _refused\n"
    "sys.path.insert(0, 'terminal')\n"
    "import service\n"
    "print('service imports:', len(service.JOB_FNS), 'jobs')\n"
)


def instructions(text):
    """The final stage's (instruction, argument) pairs: comments dropped, `\\` continuations joined."""
    out, buf = [], ""
    for line in text.splitlines():
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        if buf and stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
            continue
        buf += stripped
        word, _, arg = buf.partition(" ")
        out.append((word.upper(), arg.strip()))
        buf = ""
    last_from = max((i for i, (w, _) in enumerate(out) if w == "FROM"), default=0)
    return out[last_from:]


def _pattern_regex(pattern):
    """Docker's .dockerignore pattern (Go filepath.Match plus `**`) as an anchored regex."""
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            continue
        if c == "*":
            out += "[^/]*"
        elif c == "?":
            out += "[^/]"
        elif c == "[":
            end = pattern.find("]", i + 1)
            if end < 0:
                raise ValueError(f"unclosed [ in .dockerignore pattern {pattern!r}")
            body = pattern[i + 1:end]
            out += "[" + ("^" + body[1:] if body.startswith("^") else body) + "]"
            i = end
        elif c == "\\" and i + 1 < len(pattern):
            i += 1
            out += re.escape(pattern[i])
        else:
            out += re.escape(c)
        i += 1
    return re.compile(out + r"\Z")


def ignore_rules(text):
    """[(negated, regex)] from .dockerignore text, in file order."""
    rules = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pat = posixpath.normpath(line[1:].strip() if negated else line).lstrip("/")
        rules.append((negated, _pattern_regex(pat)))
    return rules


def ignored(path, rules):
    """Whether Docker leaves `path` (posix, relative to the context) out of the build context."""
    parts = path.split("/")
    candidates = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
    result = False
    for negated, rx in rules:
        if any(rx.match(c) for c in candidates):
            result = not negated
    return result


def context_files(source, root, rules):
    """The context files a COPY of `source` takes: (relative to the source, relative to the context)."""
    src = (root / source).resolve()
    rel = src.relative_to(root.resolve()).as_posix()
    if src.is_file():
        return [] if ignored(rel, rules) else [(src.name, rel)]
    if not src.is_dir():
        raise FileNotFoundError(f"COPY source {source} is not in the build context")
    out = []
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames.sort()
        for name in sorted(filenames):
            full = Path(dirpath) / name
            crel = full.relative_to(root.resolve()).as_posix()
            if not ignored(crel, rules):
                out.append((full.relative_to(src).as_posix(), crel))
    return out


def _commands(arg):
    """A RUN's commands split on `&&`; any other shell control (`;`, `|`, `||`, `&`, redirects, substitutions,
    newlines) is refused, so no command can hide in a line this check skips or replays as one command."""
    raw = arg.replace("&&", "\0")
    if any(c in raw for c in ";|&`$<>\n"):
        raise ValueError(f"RUN {arg}: only `&&` may join commands, so ops/github/image_check.py can replay it")
    return [shlex.split(part) for part in raw.split("\0")]


def plan(dockerfile, root):
    """The steps the check runs, as (kind, detail) tuples. Raises ValueError on anything it cannot replay."""
    steps, workdir = [], "/"
    for word, arg in instructions(dockerfile):
        if word not in KNOWN:
            raise ValueError(f"Dockerfile instruction {word} is unknown to ops/github/image_check.py; teach it there")
        if word == "WORKDIR":
            workdir = posixpath.normpath(posixpath.join(workdir, arg))
            steps.append(("workdir", workdir))
        elif word == "ENV":
            tokens = shlex.split(arg)
            if tokens and "=" not in tokens[0]:
                # The legacy `ENV KEY value with spaces` form: one variable, the rest of the line its value.
                steps.append(("env", (tokens[0], arg.split(None, 1)[1].strip() if len(tokens) > 1 else "")))
            for pair in tokens if tokens and "=" in tokens[0] else []:
                key, _, value = pair.partition("=")
                steps.append(("env", (key, value)))
        elif word == "COPY":
            flags = [a for a in shlex.split(arg) if a.startswith("--")]
            if any(not f.startswith(("--chown=", "--chmod=")) for f in flags):
                # --from copies out of another stage or image, which this check cannot see; --chown and --chmod
                # change nothing an import can notice while the image sets no USER.
                raise ValueError(f"COPY {arg}: only --chown and --chmod are replayed (as plain copies)")
            args = [a for a in shlex.split(arg) if not a.startswith("--")]
            if len(arg) != len(arg.lstrip("[")) or len(args) < 2:
                raise ValueError(f"COPY {arg}: only the plain `COPY <src>... <dest>` form is replayed")
            *sources, dest = args
            slash = "/" if dest.endswith("/") or dest in (".", "./") else ""
            dest = posixpath.normpath(posixpath.join(workdir, dest)).rstrip("/") + slash
            steps.append(("copy", (sources, dest)))
        elif word == "RUN":
            # The one redirect allowed: an apt-get RUN may end by recording the image's package versions, exactly so.
            manifest = arg.startswith("apt-get ") and arg.endswith(APT_MANIFEST)
            commands = _commands(arg[:-len(APT_MANIFEST)] if manifest else arg)
            argv = commands[0]
            if argv[:1] == ["apt-get"]:
                for cmd in commands:
                    if cmd[:1] != ["apt-get"] and cmd != ["rm", "-rf", "/var/lib/apt/lists/*"]:
                        raise ValueError(f"RUN {arg}: only apt-get (and its list cleanup) may share an apt-get RUN")
                steps.append(("skip", f"system packages, proven by Cloud Build's build: {arg}"))
            elif len(commands) > 1:
                raise ValueError(f"RUN {arg}: one command per RUN, so ops/github/image_check.py can replay it")
            elif argv[:2] in (["pip", "install"], ["pip3", "install"]) or argv[:4] == ["python3", "-m", "pip", "install"]:
                args = argv[2:] if argv[0] != "python3" else argv[4:]
                steps.append(("pip", [a for a in args if a != "--no-cache-dir"]))
            elif argv[:1] == ["python3"]:
                steps.append(("python", argv[1:]))
            else:
                raise ValueError(f"RUN {arg}: ops/github/image_check.py cannot replay this; teach it there")
    return steps


def run(steps, root):
    tmp = Path(tempfile.mkdtemp(prefix="image-check-"))
    try:
        _replay(steps, root, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _replay(steps, root, tmp):
    image, venv = tmp / "image", tmp / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    bindir = venv / ("Scripts" if os.name == "nt" else "bin")   # a Windows venv keeps its interpreter in Scripts/
    py = str(bindir / "python")
    # The runner's environment minus every PYTHON* variable (no path into the checkout); setup-python's
    # LD_LIBRARY_PATH stays, since its interpreter (and so the venv's) loads libpython from the tool cache.
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update({"PATH": f"{bindir}{os.pathsep}{env.get('PATH', '/usr/bin:/bin')}", "HOME": str(tmp),
                "DESK_DATA_DIR": str(tmp / "desk")})
    cwd = image
    rules = ignore_rules((root / ".dockerignore").read_text() if (root / ".dockerignore").exists() else "")
    for kind, detail in steps:
        if kind == "workdir":
            cwd = image / detail.lstrip("/")
            cwd.mkdir(parents=True, exist_ok=True)
        elif kind == "env":
            env[detail[0]] = detail[1]
        elif kind == "copy":
            sources, dest = detail
            for source in sources:
                files = context_files(source, root, rules)
                if not files:
                    raise SystemExit(f"COPY {source}: .dockerignore leaves nothing of it in the build context")
                target = image / dest.lstrip("/")
                for inner, crel in files:
                    # A file COPY to a non-directory destination takes that name, as Docker does.
                    out = target / inner if (dest.endswith("/") or (root / source).is_dir()) else target
                    out.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(root / crel, out)
                print(f"COPY {source} -> {dest}: {len(files)} file(s)")
        elif kind == "skip":
            print("SKIP", detail)
        elif kind == "pip":
            # Requirement files resolve against the working directory, where the Dockerfile copied them.
            print("RUN pip install", " ".join(detail), flush=True)
            subprocess.run([py, "-m", "pip", "install", "--quiet", *detail], cwd=cwd, env=env, check=True)
        elif kind == "python":
            print("RUN python3", " ".join(detail), flush=True)
            subprocess.run([py, *detail], cwd=cwd, env=env, check=True)
    print("import check", flush=True)
    subprocess.run([py, "-c", IMPORT_CHECK], cwd=cwd, env=env, check=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--plan", action="store_true", help="print the steps and stop")
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args(argv)
    root = Path(args.root)
    try:
        steps = plan((root / "Dockerfile").read_text(), root)
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1
    if args.plan:
        for kind, detail in steps:
            print(kind, detail)
        return 0
    run(steps, root)
    print("image check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
