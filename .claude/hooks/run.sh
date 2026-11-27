#!/bin/sh
# Run one Python hook from this folder with stdin passed through: `sh .claude/hooks/run.sh pre_tool_use.py`.
# POSIX sh so it works in Git Bash on Windows and in WSL or Linux. It picks the first Python that exists: the repo's
# venv (Linux, then Windows layout), the PC's Linux venv ~/.venvs/desk, then python3 and python, skipping the
# Microsoft Store alias in WindowsApps, which runs nothing. Under Linux (WSL on the Windows checkout) a Windows
# python.exe is skipped: it cannot open the hook's /mnt/c path. With no Python it exits 1, a non-blocking error:
# the permission denies stay the hard rule.
d=$(dirname "$0")
os=$(uname -s 2>/dev/null)
for p in "$d/../../.venv/bin/python" "$d/../../.venv/Scripts/python.exe" "$HOME/.venvs/desk/bin/python" python3 python; do
  case $os:$p in
    Linux:*.exe) continue ;;
  esac
  case $(command -v "$p" 2>/dev/null) in
    "" | *WindowsApps*) continue ;;
  esac
  exec "$p" "$d/$1"
done
echo "claude hook: no Python found to run $1" >&2
exit 1
