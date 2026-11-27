#!/usr/bin/env bash
# Render every page of a commit the way production shows it, against live data, and report what a reader would notice
# (qa/live/smoke.mjs: script errors, failed API calls, collapsed panels, blank charts, sideways scroll, empty pages; six
# pages at 1440 and 375 px, with a valid locale and with the browser's own). The owner 2026-10-23: review what shipped once
# it is live, not only /healthz.
#
# The public pages (/, /record, /strategies, /method, /about) are checked signed out where production serves them,
# SMOKE_PUBLIC_URL (default https://example.com), which after a release is the live commit; there a CSP violation
# other than the chart library's inline styles and the Cloudflare beacon, or content cut off by its box, also fails
# (#3323). Every page view has a 30 s limit: one that hangs is "could not run", never a stalled release.
#
# Production needs a dashboard login, so this serves the commit's terminal/static through terminal/dev_proxy.py, which
# forwards GET /api/* to production with DESK_ANALYST_TOKEN (read-only; never printed). For the live commit that is the
# page production serves, with production's data.
#
# Usage: ops/live_smoke.sh [<ref>, default origin/main] [<screenshot dir>]
# Exit: 0 every page view passes, 1 at least one has problems, 2 could not run (no token, no node, no browser).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
ROOT=$(pwd); REF=${1:-origin/main}; SHOTS=${2:-}
# ops/release.sh runs this non-interactively, so the ~/.bashrc export never happens: read the token's file (#2665),
# without CR, LF or a BOM. xtrace stays off while the value is in play: even the `[ -n ]` check would print it.
{ xtrace=${-//[^x]/}; set +x; } 2>/dev/null
token_file=${DESK_ANALYST_TOKEN_FILE:-$HOME/.config/desk/analyst_token}
if [ -z "${DESK_ANALYST_TOKEN:-}" ] && [ -r "$token_file" ]; then
  DESK_ANALYST_TOKEN=$(<"$token_file"); DESK_ANALYST_TOKEN=${DESK_ANALYST_TOKEN#$'\xef\xbb\xbf'}
  DESK_ANALYST_TOKEN=${DESK_ANALYST_TOKEN//[$'\r\n']/}; export DESK_ANALYST_TOKEN
fi
[ -n "${DESK_ANALYST_TOKEN:-}" ] || { echo "live smoke: DESK_ANALYST_TOKEN is not set and $token_file is not readable, cannot read live data"; exit 2; }
[ -z "$xtrace" ] || set -x
# A Linux Python: a Windows one never sees DESK_ANALYST_TOKEN, so the proxy died and every page was refused (#2233).
. "$ROOT/ops/desk_python.sh"
desk_python "live smoke" "$ROOT/.venv/bin/python" "$HOME/.venvs/desk/bin/python" python3 || exit 2
command -v node >/dev/null || { echo "live smoke: node is not installed"; exit 2; }
if [ ! -d qa/live/node_modules/playwright-core ]; then
  (cd qa/live && PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --silent) || { echo "live smoke: could not install qa/live"; exit 2; }
fi
tmp=$(mktemp -d); proxy=""
trap '[ -z "$proxy" ] || kill "$proxy" 2>/dev/null; rm -rf "$tmp"' EXIT
git archive "$REF" terminal/static | tar -x -C "$tmp"
port=$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
"$PY" terminal/dev_proxy.py "$tmp/terminal/static" "$port" >/dev/null 2>&1 & proxy=$!
for _ in $(seq 1 50); do curl -fs -o /dev/null "http://127.0.0.1:$port/" && break; sleep 0.2; done
echo "live smoke: $(git rev-parse --short "$REF") with live data"
[ -z "$SHOTS" ] || mkdir -p "$SHOTS"
rc=0; node qa/live/smoke.mjs "http://127.0.0.1:$port" $SHOTS --public "${SMOKE_PUBLIC_URL:-https://example.com}" || rc=$?
[ "$rc" -le 1 ] || rc=2
# Do the served numbers add up (ops/figures_audit.py, #3025)? Through the same proxy, which adds the token: a finding
# fails the smoke, an unread route or a copy read on two snapshots (#3329) is a warning line only.
audit=0; FIGURES_AUDIT_URL="http://127.0.0.1:$port" "$PY" ops/figures_audit.py > "$tmp/audit.txt" 2>&1 || audit=$?
tail -n 20 "$tmp/audit.txt"
case $audit in
  0) ;;
  1) echo "live smoke: the figures audit found a figure that does not add up"; [ "$rc" -ne 0 ] || rc=1 ;;
  *) echo "live smoke: warning: the figures audit could not read every route (exit $audit)" ;;
esac
exit "$rc"
