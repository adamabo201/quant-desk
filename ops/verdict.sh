#!/usr/bin/env bash
# Post a QA or risk verdict on a PR: the evidence as a comment ending in a machine-readable
# `Verdict: <QA|RISK> <PASS|BLOCK|APPROVE> <sha>` line, then the matching label. The label event re-runs the
# `review-gates` check, which accepts the label only with a verdict naming the current head (ops/review_gates.py).
#
# Usage: ops/verdict.sh <pr> qa pass|block <evidence.md> [--sha <reviewed sha>]
#        ops/verdict.sh <pr> risk approve|block <evidence.md> [--sha <reviewed sha>]
# --sha refuses to post when the PR head moved past the commit you reviewed (default: the current head).
set -euo pipefail
[ $# -ge 4 ] || { sed -n '2,9p' "$0"; exit 2; }
pr=$1; kind=$2; decision=$3; evidence=$4; reviewed=${6:-}
[ "${5:-}" = "--sha" ] || [ -z "${5:-}" ] || { echo "unknown option ${5}"; exit 2; }
case "$kind/$decision" in
  qa/pass) good=qa:pass; bad=qa:block; role=reviewer;;
  qa/block) good=qa:block; bad=qa:pass; role=reviewer;;
  risk/approve) good=risk:approve; bad=risk:block; role=risk-officer;;
  risk/block) good=risk:block; bad=risk:approve; role=risk-officer;;
  *) echo "kind/decision must be qa pass|block or risk approve|block"; exit 2;;
esac
[ -s "$evidence" ] || { echo "evidence file $evidence is empty or missing: a verdict needs its evidence"; exit 2; }
head=$(gh pr view "$pr" --json headRefOid -q .headRefOid)
if [ -n "$reviewed" ] && [ "${head#"$reviewed"}" = "$head" ]; then
  echo "PR #$pr head is ${head:0:12}, not the reviewed $reviewed: review the new commits first"; exit 3
fi
upper=$(printf '%s %s' "$kind" "$decision" | tr '[:lower:]' '[:upper:]')
body=$(mktemp); trap 'rm -f "$body"' EXIT
{ cat "$evidence"; printf '\n\nVerdict: %s %s\nRole: %s\n' "$upper" "${head:0:12}" "$role"; } > "$body"
gh pr comment "$pr" --body-file "$body"
labels=$(gh pr view "$pr" --json labels -q '.labels[].name')
for l in "$good" "$bad"; do
  if printf '%s\n' "$labels" | grep -qx "$l"; then gh pr edit "$pr" --remove-label "$l" >/dev/null; fi
done
gh pr edit "$pr" --add-label "$good" >/dev/null
echo "PR #$pr: $upper at ${head:0:12}, label $good"
