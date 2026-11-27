# Sourced, not run: the Linux Python a desk shell script runs its Python with. One copy, used by ops/release.sh and
# ops/live_smoke.sh (#3626). On the owner's PC the repo's .venv is a Windows venv that WSL runs through interop, and a
# Windows process never sees exported variables (#2233); a fresh WSL clone, the clean way to release, has no .venv at
# all (#3626), so ~/.venvs/desk (docs/operations/local-pc.md) is the next candidate.
# Usage: desk_python <who> <candidate>...  sets PY to DESK_PYTHON when that is set (refused unless it is a working
# Linux Python), else to the first candidate that is one; otherwise prints one line naming what it tried, returns 2.
linux_py() { [ -x "$(command -v "$1" 2>/dev/null)" ] && "$1" -c 'import sys; sys.exit(sys.platform == "win32")' 2>/dev/null; }
desk_python() {
  local who=$1 c; shift
  if [ -n "${DESK_PYTHON:-}" ]; then
    linux_py "$DESK_PYTHON" || { echo "$who: DESK_PYTHON=$DESK_PYTHON is not a working Linux Python"; return 2; }
    PY=$DESK_PYTHON; return 0
  fi
  for c in "$@"; do linux_py "$c" && { PY=$c; return 0; }; done
  echo "$who: no Linux Python found (tried $*; set DESK_PYTHON)"; return 2
}
