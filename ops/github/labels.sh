#!/usr/bin/env bash
# Create or update the repo's labels and milestones (idempotent: `gh label create --force` updates in place).
# The label set is the workflow's vocabulary (docs/process/process.md): who owns an item, what kind it is, how urgent,
# where it came from, and the review verdicts the `review-gates` check reads. Usage: ops/github/labels.sh
set -euo pipefail
label() { gh label create "$1" --color "$2" --description "$3" --force >/dev/null && echo "label $1"; }

for r in frontend-engineer backend-engineer quant-researcher devops-engineer risk-officer; do
  label "role:$r" 5319e7 "Owned by the $r agent (.claude/agents/$r.md)"
done

label type:feature 1d76db "New capability or change"
label type:bug d73a4a "Something is wrong"
label type:research 0e8a16 "Experiment through the research gate"
label type:chore c5def5 "Maintenance, docs, tooling"
label type:hotfix b60205 "Fix for a live trading bug; may ship alone"
label type:review-finding fbca04 "From a deploy review, product critique, QA or risk"

label prio:P0 b60205 "Live trading bug or blocker: now"
label prio:P1 d93f0b "Next up"
label prio:P2 fef2c0 "Later"

label status:needs-user e99695 "Waiting for a decision by the user"

label qa:pass 0e8a16 "QA PASS on the current head (verdict comment via ops/verdict.sh)"
label qa:block b60205 "QA BLOCK: back to the owner"
label risk:approve 0e8a16 "Risk APPROVE on the current head (verdict comment via ops/verdict.sh)"
label risk:block b60205 "Risk BLOCK: back to the owner"
label release 006b75 "Release PR release/candidate -> main, or its back-merge (ops/release.sh)"
label author:astra 10a37f "Written by Astra 6 (gpt-6-astra) via ops/astra.sh build; Claude QA/risk review it (docs/ASTRA.md)"

label source:deploy-review bfd4f2 "From docs/reviews (deploy reviewer routine)"
label source:product-critic bfd4f2 "From docs/product-reviews (product critic routine)"
label source:user bfd4f2 "Requested by the user"
label source:internal-review bfd4f2 "From a QA, risk or orchestrator review"
label source:dependabot bfd4f2 "Dependency update opened by Dependabot"
label source:runner bfd4f2 "Opened by the retired hosted research runner (research.yml, #1801)"

label area:ui 0052cc "Terminal UI (terminal/static)"
label area:engine 0052cc "Trading engine, jobs, APIs (lab, terminal/service.py)"
label area:venues 0052cc "Brokers and exchanges (lab/venues, perps)"
label area:research 0052cc "Experiments, studies, the research gate"
label area:ops 0052cc "CI, release, process, infrastructure"

# Production alerts (.github/workflows/alerts.yml, ops/jobs/alerts.py): one open issue per class. The script also creates
# a missing label itself; these keep the colours and descriptions in one place.
label alert b60205 "Production alert (ops/jobs/alerts.py)"
for c in healthz api jobs activity-errors kill-rule nav-divergence crypto-session fill-record venue-read kalshi-entries position alerts-stale watchdog; do
  label "alert:$c" d93f0b "Alert class $c (ops/jobs/alerts.py CLASSES)"
done

# Milestones (the REST API has no upsert: create only the missing ones).
repo=$(gh repo view --json nameWithOwner -q .nameWithOwner)
existing=$(gh api "repos/$repo/milestones?state=all&per_page=100" -q '.[].title')
milestone() {
  if printf '%s\n' "$existing" | grep -qxF "$1"; then echo "milestone $1 (exists)"
  else gh api "repos/$repo/milestones" -f title="$1" -f description="$2" >/dev/null && echo "milestone $1"; fi
}
milestone "Trader room v2" "docs/archive/PROGRAM.md: cross-venue edge research, market-data plane, design, build, OKX demo perps"
milestone "Hardening" "Deploy-review, QA and risk findings on the running bot and terminal"
