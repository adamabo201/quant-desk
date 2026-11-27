"""PostToolUse hook: `ruff check --fix` on a `.py` file an Edit, Write or MultiEdit just changed.

Quiet on success (exit 0, no output). When ruff leaves a finding it cannot fix, it exits 2 with ruff's output on
stderr, which Claude Code shows to Claude (the edit has already happened). Unused imports and variables (F401,
F841) are reported, never auto-removed: an import written one edit before its first use must survive. No ruff on
the machine: exit 0 silently (CI's `ruff check .` is the gate). Listed in `docs/reference/agent-guardrails.md`.
"""
import json
import os
import shutil
import subprocess
import sys


def find_ruff(root: str) -> str | None:
    venv = [os.path.join(root, ".venv", "bin", "ruff")]
    if sys.platform == "win32":  # under WSL a Windows ruff.exe cannot open the /mnt/c path it is handed (#3090)
        venv.append(os.path.join(root, ".venv", "Scripts", "ruff.exe"))
    for path in venv:
        if os.path.isfile(path):
            return path
    near = os.pathsep.join([os.path.dirname(sys.executable), os.path.expanduser("~/.local/bin")])
    return shutil.which("ruff") or shutil.which("ruff", path=near)


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    path = (event.get("tool_input") or {}).get("file_path") or ""
    if event.get("tool_name") not in {"Edit", "Write", "MultiEdit"} or not path.endswith(".py"):
        return 0
    if not os.path.isfile(path):
        return 0
    root = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd()
    ruff = find_ruff(root)
    if not ruff:
        return 0
    try:
        out = subprocess.run([ruff, "check", "--fix", "--quiet", "--extend-unfixable", "F401,F841", path],
                             cwd=root, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return 0
    if out.returncode == 0:
        return 0
    print((out.stdout + out.stderr).strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
