#!/usr/bin/env bash
# Set up the desk inside WSL Ubuntu-24.04 (docs/operations/local-pc.md); safe to re-run. Run as root:
#   wsl -d Ubuntu-24.04 -u root -- bash /mnt/c/Users/owner/Documents/projects/polymarket-research-desk/ops/pc/wsl_setup.sh
# Check only the Ollama models the local work needs (any user, installs nothing): bash ops/pc/wsl_setup.sh --models
# Installs jq, Python 3.12, gh (GitHub CLI apt repo), Node 22 (NodeSource), Claude Code and, for DESK_USER, uv in
# ~/.local/bin (UV_VERSION, the astral installer, PATH untouched: Ubuntu's ~/.profile adds it); creates the non-root user
# DESK_USER (default owner, the WSL default user from the next `wsl --shutdown`) with git settings and the Linux venv
# DESK_VENV (default ~/.venvs/desk) for DESK_REPO, the Windows Desktop checkout the desk runs from (its own .venv is a
# Windows venv). No clone: git and `gh` work in DESK_REPO through its /mnt/c path.
# No credential is read or written here: the owner runs `gh auth login` and `claude` himself in an Ubuntu tab.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
DESK_USER=${DESK_USER:-owner}

# The Ollama models the local work needs (lab/research/local_ideas.py: LAB_OLLAMA_MODEL writes, LAB_OLLAMA_EMBED embeds,
# and the idea loop refuses every idea without embeddings). Ollama runs on Windows, so a missing model is pulled there,
# by hand: nothing here pulls one. WSL reaches it directly with mirrored networking, else through Windows' curl.exe.
ollama_models() {
  local url=${LAB_OLLAMA_URL:-http://127.0.0.1:11434} tags m missing=0
  tags=$(curl -fsS -m 5 "$url/api/tags" 2>/dev/null || /mnt/c/Windows/System32/curl.exe -fsS -m 5 "$url/api/tags" 2>/dev/null) ||
    { echo "Ollama does not answer at $url: start it on Windows, then run: bash ops/pc/wsl_setup.sh --models" >&2; return 1; }
  for m in "${LAB_OLLAMA_MODEL:-qwen3:14b}" "${LAB_OLLAMA_EMBED:-nomic-embed-text}"; do
    if jq -e --arg m "$m" '[.models[]?.name] | index($m) or index($m + ":latest")' <<<"$tags" >/dev/null 2>&1; then
      echo "Ollama model $m: present"
    else
      echo "Ollama model $m: MISSING; on Windows run: ollama pull $m" >&2; missing=1
    fi
  done
  return "$missing"
}
if [ "${1:-}" = --models ]; then ollama_models; exit; fi

# The checkout this script sits in, unless DESK_REPO names another; a missing one stops here, by name.
DESK_REPO=${DESK_REPO:-$(cd "$(dirname "$0")/../.." && pwd)}
[ -e "$DESK_REPO/.git" ] || { echo "no desk checkout at $DESK_REPO: run this script from the repo or set DESK_REPO to its WSL path" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run as root: wsl -d Ubuntu-24.04 -u root -- bash $0" >&2; exit 2; }
# Started from a Windows checkout, the cwd's .git names a Windows path Linux git cannot read.
cd /

apt-get update -qq
apt-get install -y -qq ca-certificates curl gpg python3.12-venv python3-pip jq git make >/dev/null
install -d -m 0755 /etc/apt/keyrings
if [ ! -f /etc/apt/sources.list.d/github-cli.list ]; then
  curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
    > /etc/apt/sources.list.d/github-cli.list
fi
if [ ! -f /etc/apt/sources.list.d/nodesource.list ]; then
  curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/nodesource.gpg
  echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" \
    > /etc/apt/sources.list.d/nodesource.list
fi
apt-get update -qq
apt-get install -y -qq gh nodejs >/dev/null
# The libraries Playwright's headless Chromium needs and Ubuntu 24.04 does not ship: without them ops/live_smoke.sh
# cannot start a browser after a release (#3285).
apt-get install -y -qq libnspr4 libnss3 libasound2t64 >/dev/null
# /usr/bin/npm, not the Windows npm WSL appends to PATH.
[ -x /usr/bin/claude ] || /usr/bin/npm install -g -q @anthropic-ai/claude-code >/dev/null

id -u "$DESK_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$DESK_USER"
grep -q '^\[user\]' /etc/wsl.conf 2>/dev/null || printf '\n[user]\ndefault=%s\n' "$DESK_USER" >> /etc/wsl.conf

# The identity the Windows checkout commits with (Windows git through WSL interop), unless given.
GIT_NAME=${DESK_GIT_NAME:-$(git.exe -C "$(wslpath -w "$DESK_REPO")" config user.name 2>/dev/null | tr -d '\r' || true)}
GIT_EMAIL=${DESK_GIT_EMAIL:-$(git.exe -C "$(wslpath -w "$DESK_REPO")" config user.email 2>/dev/null | tr -d '\r' || true)}
as_user() { runuser -u "$DESK_USER" -- env HOME="$(getent passwd "$DESK_USER" | cut -d: -f6)" "$@"; }
as_user git config --global core.autocrlf input
as_user git config --global init.defaultBranch main
as_user git config --global pull.rebase true
as_user git config --global fetch.prune true
[ -z "$GIT_NAME" ] || as_user git config --global user.name "$GIT_NAME"
[ -z "$GIT_EMAIL" ] || as_user git config --global user.email "$GIT_EMAIL"
for d in "$DESK_REPO" "$DESK_REPO/.git"; do  # /mnt/c is owned by another uid: trust the one checkout the desk runs from
  as_user git config --global --get-all safe.directory | grep -qxF "$d" || as_user git config --global --add safe.directory "$d"
done

UV_VERSION=${UV_VERSION:-0.13.7}
as_user bash -c '[ -x ~/.local/bin/uv ] && [ "$(~/.local/bin/uv --version | cut -d" " -f2)" = "$1" ] ||
  curl -LsSf "https://astral.sh/uv/$1/install.sh" | env UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 sh -s -- -q' _ "$UV_VERSION"

as_user bash -s "$DESK_REPO" <<'EOF'
set -euo pipefail
venv=${DESK_VENV:-$HOME/.venvs/desk}
[ -x "$venv/bin/python" ] || python3.12 -m venv "$venv"
cd "$1"
"$venv/bin/pip" install -q --require-hashes --no-deps -r requirements-test.lock
"$venv/bin/pip" install -q ruff==0.16.8
if gh auth status >/dev/null 2>&1; then gh auth setup-git; else echo "next: in an Ubuntu tab run gh auth login"; fi
echo "repo: $PWD on $(git rev-parse --abbrev-ref HEAD), venv $venv ($("$venv/bin/python" --version))"
EOF
echo "setup done: $(python3.12 --version), gh $(gh --version | head -1 | cut -d' ' -f3), node $(node --version), claude $(claude --version 2>/dev/null | head -1), $(as_user bash -c '~/.local/bin/uv --version')"
ollama_models || echo "next: the Ollama step above, or the idea and ratings loops fail"
