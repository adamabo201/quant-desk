#!/usr/bin/env bash
# Print the Python minor version (X.Y) that production runs: the `python:<X.Y>` base image of the Dockerfile's final
# stage, following `FROM <stage>` back through named stages (runtime -> base -> python:3.12-slim-bookworm). A builder
# stage on another Python placed earlier does not count. Exit 1 when the final stage is not built on a python image.
# One copy, used by .github/workflows/ci.yml (the `suites` job's Python) and ops/release.sh (the .venv warning).
# Usage: ops/python_version.sh [Dockerfile]
set -euo pipefail
awk '
  toupper($1) == "FROM" {
    img = ""; name = ""
    for (i = 2; i <= NF; i++) {
      if ($i ~ /^--/) continue                     # --platform=... and other flags
      img = $i
      if (toupper($(i + 1)) == "AS") name = $(i + 2)
      break
    }
    if (name != "") stage[tolower(name)] = img
    last = img
  }
  END {
    img = last
    for (hops = 0; (tolower(img) in stage) && hops < 50; hops++) img = stage[tolower(img)]
    if (match(img, /(^|\/)python:[0-9]+\.[0-9]+([.-]|$)/)) {
      v = substr(img, RSTART, RLENGTH)
      sub(/^.*python:/, "", v); sub(/[.-]$/, "", v)
      print v
      exit 0
    }
    exit 1
  }' "${1:-Dockerfile}"
