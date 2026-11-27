#!/usr/bin/env bash
# Ship `develop` to production (main) through a release PR (docs/process/process.md). `main` and `develop` are
# protected: changes arrive only as PRs whose `ci` and `review-gates` checks are green.
#
#   1. Build the candidate on branch release/candidate: origin/develop + origin/main (routine commits: reviews,
#      desk posts, forecasts) + a terminal/RELEASE marker commit + the release notes (docs/releases/). The same
#      commit prepends one CHANGELOG.md entry per released PR, its title, dated with its merge into develop, and folds
#      and deletes any changelog fragment written before 2026-11-22 (ops/changelog.py --apply --prs); the
#      back-merge brings that to develop.
#   2. Fast local checks only: the changelog fragments, and a re-gate of every PR in the release
#      (found from the merge commits in origin/main..origin/develop) with origin/main's ops/review_gates.py (a PR
#      could have edited .github/workflows/gates.yml, which runs from the PR itself, to get a green check without
#      verdicts); refuse if any fails, or if any commit in that range reached develop without a PR. The suites are
#      not run here: they run once, in `ci`, on the release PR's head (the commit that ships), and step 4 waits for
#      that check. The Cloud Build image build does not run them either (Dockerfile). Advisory (#478): every line of
#      those PR bodies that still calls the PR's checks pending, not run, a draft or waiting for hosted CI (the
#      candidate's ops/changelog.py --stale-prs, the copy that checks the fragments) goes into the release PR and the
#      notes as "Stale status lines (advisory)", for correction before the merge. (The advisory acceptance-box check,
#      ops/evidence_gate.py of #523, was removed on 2026-11-09: it never refused a release.)
#   3. Push the candidate and open (or reuse) the PR release/candidate -> main titled "Release YYYY-MM-DD HH:MM",
#      labelled `release`, with notes built from the PRs merged into develop since the last release: each PR with its
#      role: labels, or its commits' Role: trailers when it has none, and a "Redeploys: yes/no" line from deploy.yml's
#      on.push.paths (ops/release_notes.py, #475, #1605).
#   4. Wait for the PR's required checks, merge it with a merge commit pinned to the gated commit, poll /healthz every
#      DEPLOY_POLL (15) s for up to DEPLOY_WAIT (1200) s until the merge commit is live (else "DEPLOY NOT LIVE", exit 2),
#      read the bot's liveness once as /healthz then serves it (advisory only, see liveness_read). The
#      GitHub deployment record is deploy.yml's own: its job runs in the `production` environment.
#   5. Open (or reuse) the back-merge PR main -> develop (label `release`) and turn on auto-merge, without waiting:
#      its `ci` passes at once (ci.yml skips the jobs for a back-merge; the content passed `ci` on the release PR)
#      and GitHub merges it seconds later, so develop holds everything that is live. A refused auto-merge call is
#      tried three times, 10 s and 30 s apart (#3638), then reported (exit 3).
#   6. Run the live smoke check (ops/live_smoke.sh: every page of the live commit rendered with live data at 1440 and
#      375 px). Advisory, the release is already live: a page with problems makes the exit code 7 (unless an earlier
#      step already set one) so the caller fixes forward.
#   7. The one comment a successful release leaves on its PR (2026-11-09: it was up to three) is "Live:", posted as
#      soon as /healthz confirms the merge (the live commit, the liveness read, the smoke check "running") and edited
#      in place with the smoke result once step 6 ends. Only when that edit fails and the check did not pass does the
#      result go in a second comment. A failure posts its own single comment instead (halted, state unknown,
#      DEPLOY NOT LIVE).
#
# Releases are spaced (ADR 0021, the owner 2026-10-20, replacing the "no cap" decision of 2026-09-26): each one costs a
# full ci run on its PR plus the gates and deployment runs, and 44 releases on 2026-10-14 were a fifth of that day's
# GitHub Actions bill. A release within RELEASE_GAP_MINUTES of the last release merge on main is deferred (exit
# 4, nothing pushed); what landed on develop meanwhile rides the next one. The default is 0 since the owner's "don't wait
# for releases, ship as soon as ready" (2026-10-23 18:57 UTC); set it (180 was ADR 0021's gap) to space releases again. --urgent --reason "<why>" ships at once
# (an incident fix or a rollback forward), and the reason is recorded like the other overrides.
# One run at a time, too: a run that finds the release PR claimed by another run less than CLAIM_TTL seconds ago, or
# whose candidate another run re-pushed while it waited for the checks, stops without pushing or merging (exit 5).
#
# Releases run at any time (user decision 2026-10-07): there is no trading-window guard. A deploy restarts the bot,
# so a release that lands during a US equity session (weekdays 10:00-10:10 ET open, 15:35-15:48 ET close, 12:35-12:48
# ET on NYSE early-close days; lab/trading/live.py SESSIONS) or the crypto session (from 00:10 UTC, CRYPTO_START) delays that
# session's order run until the bot is back. The crypto session stays due until it executes, so it catches up after
# the restart; an equity session runs only inside its window, so it is missed for the day if the bot is still down
# when the window ends. The owner accepts that on the paper and demo accounts.
#
# Usage: ops/release.sh [--dry-run] [--force-empty] [--bootstrap] [--reason "<text>"]
#   --dry-run       checks, re-gate and notes only: nothing is committed, pushed or opened
#   --force-empty   release although no change matches deploy.yml's on.push.paths
#   --bootstrap     the first release with the gate: origin/main has no ops/review_gates.py yet, so the merged PRs
#                   cannot be re-gated and the release PR's review-gates check cannot pass; REQUIRED_CHECKS
#                   defaults to "ci". Refused once main has the gate.
#   --urgent        release although the last release merged less than RELEASE_GAP_MINUTES ago (ADR 0021)
#   --reason TEXT   required with --force-empty, --bootstrap and --urgent; recorded in the release PR and the notes
#   --force-cap     accepted and ignored (there is no cap any more); old invocations keep working
#   --force-window  accepted and ignored (there is no window guard any more, user decision 2026-10-07); old
#                   invocations keep working
#   --force-evidence accepted and ignored (the acceptance check was advisory, then removed); old invocations keep
#                   working
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
ROOT=$(pwd)
# DESK_PYTHON, else this checkout's .venv, the main worktree's (from a worktree), then ~/.venvs/desk (a fresh clone, #3626).
. "$ROOT/ops/desk_python.sh"
desk_python "release" "$ROOT/.venv/bin/python" "$(cd "$(git rev-parse --git-common-dir)/.." && pwd)/.venv/bin/python"   "$HOME/.venvs/desk/bin/python" || exit 1
# Every captured Python output goes through py: Windows Python ends its lines in CRLF, and a kept \r broke
# `git rm` of the expired notes and the /healthz sha comparison (2026-11-12). pipefail keeps its exit status.
py() { "$PY" "$@" | tr -d '\r'; }
HEALTH=https://example.com/healthz
# How long /healthz may take to report the merge before the release says DEPLOY NOT LIVE (exit 2), in seconds. 1200
# since deploy review 2026-10-09-1720: of the 14 releases #717 to #811 (2026-10-08 and -09), 13 went live 62 to 582 s
# after the merge (their Live: comments), and #785 was reported not live when the old 600 s (40 polls) ran out, then
# went live without any action (the 2026-10-09-0923 review read it live). Two of the 13 took 580 s and more.
DEPLOY_WAIT=${DEPLOY_WAIT:-1200}
DEPLOY_POLL=15   # seconds between those /healthz reads
DEPLOY_FALLBACK_MARGIN=300   # seconds beyond DEPLOY_WAIT that the deploy.yml run fallback (no /healthz) may wait
CAND=release/candidate; CHECKS_TIMEOUT=${CHECKS_TIMEOUT:-1500}; GATE_DISPATCH_AFTER=${GATE_DISPATCH_AFTER:-300}
DRY=""; F_EMPTY=""; BOOT=""; URGENT=""; REASON=""
RELEASE_GAP_MINUTES=${RELEASE_GAP_MINUTES:-0}
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1;;
    --force-cap) ;;        # no-op: the two-a-day cap was removed (2026-09-26)
    --force-window) ;;     # no-op: the trading-window guard was removed (user decision 2026-10-07)
    --force-evidence) ;;   # no-op: the acceptance check was advisory (2026-10-07), then removed (2026-11-09)
    --force-empty) F_EMPTY=1;;
    --bootstrap) BOOT=1;;
    --urgent) URGENT=1;;
    --reason) shift; REASON=${1:-};;
    --force) echo "plain --force is refused: name the override, --force-empty --reason \"<text>\" (--force-window and --force-evidence are no-ops since 2026-10-07)"; exit 2;;
    *) echo "unknown option $1"; exit 2;;
  esac
  shift
done
FORCED="${F_EMPTY:+empty }${BOOT:+bootstrap }${URGENT:+urgent }"; FORCED=${FORCED% }
if [ -n "$FORCED" ] && [ -z "$(printf '%s' "$REASON" | tr -d '[:space:]')" ]; then
  echo "--force-empty/--bootstrap/--urgent need --reason \"<why>\" (it is recorded in the release PR and the notes)"; exit 2
fi
case "$RELEASE_GAP_MINUTES" in
  ''|*[!0-9]*) echo "RELEASE_GAP_MINUTES must be a whole number of minutes (got '$RELEASE_GAP_MINUTES')"; exit 2;;
esac
case "$DEPLOY_WAIT" in
  ''|*[!0-9]*|0*) echo "DEPLOY_WAIT must be a whole number of seconds above 0, without a leading zero (got '$DEPLOY_WAIT')"; exit 2;;
esac
# The wait as the not-live comment states it: "20 min", or "90 s" when it is not whole minutes.
if [ $(( DEPLOY_WAIT % 60 )) -eq 0 ]; then DEPLOY_WAIT_TEXT="$(( DEPLOY_WAIT / 60 )) min"; else DEPLOY_WAIT_TEXT="$DEPLOY_WAIT s"; fi
TRAILERS="Role: devops-engineer
Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "working tree not clean"; exit 1; }
# changelog.d/ is published by the release commit: nothing untracked, ignored or modified may sit in it (QA review of
# #78: an untracked local draft was folded into CHANGELOG.md and a scratch file committed).
stray=$(git status --porcelain --untracked-files=all --ignored -- changelog.d)
[ -z "$stray" ] || { echo "changelog.d/ has files that are not in the release (untracked, ignored or modified); move them out first:"; printf '%s\n' "$stray"; exit 1; }

# The checks a PR needs before it merges, by name (the rulesets require the same ones). `ci` includes the production
# Docker image build (#40: ci.yml's `ci` job requires its `docker` job); its four jobs are required by name too, since
# `ci` itself appears only once they finish (QA on #128, D1). A bootstrap release has no review-gates to
# wait for (main has no gate).
RC_SET=${REQUIRED_CHECKS+set}   # an explicit REQUIRED_CHECKS is recorded in the release PR and the notes
if [ -z "$RC_SET" ]; then
  if [ -n "$BOOT" ]; then REQUIRED_CHECKS="ci"; else REQUIRED_CHECKS="ci suites service ops docker review-gates"; fi
fi
[ -n "$(printf '%s' "$REQUIRED_CHECKS" | tr -d '[:space:]')" ] || { echo "REQUIRED_CHECKS is empty: refusing to merge without checks"; exit 2; }

# Wait until every required check of PR $1 is reported and finished, then require each to have passed. Other
# checks (Dependabot config, skipped claude.yml jobs) neither count toward "reported" nor block. Polls instead of
# `gh pr checks --watch`, which returned early on 2026-09-26 while a re-queued `ci` run was still pending.
# Returns non-zero when a required check failed, or is missing or pending after CHECKS_TIMEOUT seconds.
# review-gates waits for ci (#2062): gates.yml posts `pending` ("waiting for ci") on a fresh head and judges again when
# ci completes; the hourly `gates-sweep` dispatches it for a PR whose ci finished and whose gate still waits. When
# review-gates is still pending GATE_DISPATCH_AFTER seconds after ci passed (the completion run was lost or queued
# behind the self-hosted runner), the gate is dispatched once on main (`gh workflow run gates.yml --ref main -f
# pr=<n>`), the same command a person would type. Never a run re-run: a re-run joins the PR's concurrency group and
# cancels the queued evaluation. The dispatch does not extend CHECKS_TIMEOUT.
wait_checks() {
  local pr=$1 deadline name rows state waiting bad ci_ok gate ci_passed_at="" dispatched=""
  deadline=$(( $(date +%s) + CHECKS_TIMEOUT ))
  while :; do
    # The head this run gated is the only head it may wait on: when another run re-pushed the candidate (release
    # #1148), the checks below are that run's, and this one stops (exit 5) without a comment or a merge.
    head=$(gh pr view "$pr" --json headRefOid -q '.headRefOid // ""' 2>/dev/null || true)
    if [ -n "$head" ] && [ -n "${cand_sha:-}" ] && [ "$head" != "$cand_sha" ]; then
      echo "release PR #$pr head moved from ${cand_sha:0:7} to ${head:0:7}: another release run re-pushed the candidate and owns the PR now; this run stops and leaves it to that run"; return 5
    fi
    rows=$(gh pr checks "$pr" --json name,bucket -q '.[] | "\(.name)\t\(.bucket)"' 2>/dev/null || true)
    waiting=""; bad=""
    ci_ok=$(printf '%s\n' "$rows" | awk -F'\t' '$1 == "ci" {seen=1; if ($2 != "pass") r=1} END {print (seen && !r) ? 1 : ""}')
    for name in $REQUIRED_CHECKS; do
      # every run of the check must agree: all pass -> pass; any pending -> wait; anything else -> red. A job ci's path
      # filters skipped (#1554: a frontend-only release skips service) counts as passed once ci itself passed, and is
      # waited for until then (ci reports only after every job, so a skip is seen first).
      state=$(printf '%s\n' "$rows" | awk -F'\t' -v n="$name" -v ci="$ci_ok" '$1 == n {seen=1; if ($2 == "pending" || ($2 == "skipping" && !ci)) p=1; else if ($2 != "pass" && $2 != "skipping") r=1}
        END {print (!seen ? "missing" : p ? "pending" : r ? "red" : "pass")}')
      case "$state" in pass) ;; red) bad="$bad $name";; *) waiting="$waiting $name($state)";; esac
    done
    [ -n "$bad" ] && break
    [ -z "$waiting" ] && break
    gate=$(printf '%s
' "$rows" | awk -F'	' '$1 == "review-gates" && $2 == "pending" {p=1} END {print p ? 1 : ""}')
    if [ -n "$ci_ok" ] && [ -n "$gate" ] && [ -z "$dispatched" ]; then
      [ -n "$ci_passed_at" ] || ci_passed_at=$(date +%s)
      if [ $(( $(date +%s) - ci_passed_at )) -ge "$GATE_DISPATCH_AFTER" ]; then
        dispatched=1
        if gh workflow run gates.yml --ref main -f pr="$pr" >/dev/null 2>&1; then
          echo "review-gates still pending $GATE_DISPATCH_AFTER s after ci passed on PR #$pr: dispatched the gate on main once"
          continue   # read the checks again at once
        fi
        echo "review-gates still pending after ci passed on PR #$pr, and the gate dispatch failed: waiting for gates-sweep"
      fi
    fi
    [ "$(date +%s)" -lt "$deadline" ] || { echo "PR #$pr required checks not finished after ${CHECKS_TIMEOUT}s:$waiting"; return 1; }
    sleep 15
  done
  gh pr checks "$pr" || true
  [ -z "$bad" ] || { echo "PR #$pr required checks not green:$bad"; return 1; }
}

# The bot's liveness as /healthz serves it, for the PR comments and the output (deploy review 2026-10-09-1406:
# release #803 went live with /healthz ok while the trader failed its first runs, and nothing here said so). ADVISORY
# ONLY (user decision OWNER245-247: no release gates beyond the existing ones): it never changes the exit code, never
# blocks and never retries a deploy. One read prints one line: `live`; `<status>: <liveness.reason>`, where the reason
# quotes each failed job's error class and kind, a fixed vocabulary and never error text (terminal/service.py
# error_class, #538), and a basis `error` it does not quote is added as `<job>: error class <class>, kind <kind>`; or
# `unread: <why>`. Backticks become quotes and the line is cut at 600 characters, so it sits in one code span.
liveness_read() {
  local b
  b=$(curl -fsS --max-time 10 "$HEALTH" 2>/dev/null) || { echo "unread: /healthz unreachable"; return 0; }
  HEALTHZ_BODY="$b" "$PY" - <<'PY' 2>/dev/null || echo "unread: /healthz liveness could not be parsed"
import json, os

def one(text, n=600):
    text = " ".join(str(text).replace("`", "'").split())
    return text if len(text) <= n else text[:n - 3] + "..."

def label(error):  # as terminal/service.py liveness quotes it in the reason
    return f"error class {error.get('class')}, kind {error.get('kind')}"

try:
    body = json.loads(os.environ.get("HEALTHZ_BODY") or "null")
    view = body.get("liveness") if isinstance(body, dict) else None
    if not isinstance(view, dict) or not isinstance(view.get("status"), str):
        print("unread: no liveness in /healthz")
    elif view["status"] == "live":
        print("live")
    else:
        reason = view.get("reason") if isinstance(view.get("reason"), str) else ""
        extra = [f"{b.get('job')}: {label(b['error'])}" for b in view.get("basis") or []
                 if isinstance(b, dict) and isinstance(b.get("error"), dict) and label(b["error"]) not in reason]
        print(one(f"{view['status']}: " + "; ".join([reason or "no reason served"] + extra)))
except Exception as e:  # noqa: BLE001 - advisory: a body it cannot read is reported, never raised
    print(f"unread: /healthz liveness could not be parsed ({type(e).__name__})")
PY
}

git fetch -q --prune origin
# The spacing (ADR 0021): the newest release merge on main's first-parent line ("Release YYYY-MM-DD HH:MM (#N)").
last=$(git log origin/main --first-parent -1 --format=%ct -E --grep='^Release [0-9]{4}-[0-9]{2}-[0-9]{2} ' || true)
if [ -n "$last" ] && [ -z "$URGENT" ] && [ -z "$DRY" ]; then
  now=$(py -c 'import time; print(int(time.time()))')
  ago=$(( (now - last) / 60 ))
  if [ "$ago" -lt "$RELEASE_GAP_MINUTES" ]; then
    next=$(py -c "import datetime as d; print(d.datetime.fromtimestamp($last + $RELEASE_GAP_MINUTES * 60, d.timezone.utc).strftime('%H:%M'))")
    echo "RELEASE DEFERRED: the last release merged $ago min ago; releases are at least $RELEASE_GAP_MINUTES min apart (ADR 0021). What is on develop ships with the next release, from $next UTC (--urgent --reason \"<why>\" for an incident fix)."
    exit 4
  fi
fi
main_has_gate=""; git cat-file -e origin/main:ops/review_gates.py 2>/dev/null && main_has_gate=1
if [ -n "$BOOT" ] && [ -n "$main_has_gate" ]; then
  echo "--bootstrap refused: origin/main already has ops/review_gates.py"; exit 2
fi
start=$(git rev-parse --abbrev-ref HEAD)
cleanup() { git checkout -q "$start" 2>/dev/null || true; }
trap cleanup EXIT
git checkout -q -B "$CAND" origin/develop
# Routine commits land on main directly (the admin bypass on main); take them into the candidate.
git merge -q --no-edit origin/main || { git merge --abort; echo "develop does not merge cleanly with main: fix it in a PR to develop"; exit 1; }
if git diff --quiet origin/main HEAD; then echo "nothing to release: develop has nothing main lacks"; exit 0; fi
prev=$(git rev-parse --short origin/main)
# Nothing deployable (deploy reviews 6d10185, e727758, ab30004): when no changed file matches a deploy.yml
# on.push.paths pattern, a release would only restart the bot. Docs and ops changes wait on develop for the next code
# release (--force-empty ships them anyway). The matcher is ops/release_notes.py's (#475; moved from here unchanged):
# the last pattern that matches a file decides, and a "!" pattern excludes what an earlier one included (#44: the
# forecast routine's files, which the bot reads at runtime through lab/predmarkets/forecast_feed.py). It checks files only;
# tests/predmarkets/test_forecast_feed.py WatchPatterns checks deploy.yml's paths.
changed=$(git diff --name-only origin/main HEAD)
deployable=$(printf '%s\n' "$changed" | py ops/release_notes.py watched)
if [ -z "$deployable" ] && [ -z "$F_EMPTY" ]; then
  echo "nothing deployable: no change matches deploy.yml's on.push.paths; it stays on develop until the next code release (--force-empty --reason to ship anyway)"; exit 0
fi
log=$(mktemp)
# No local suites: `ci` runs them on the release PR's head, and the merge below waits for it (wait_checks).
# Changelog fragments (changelog.d/<name>.md, one per PR) are folded into CHANGELOG.md by the release commit.
# Fragments tracked in the candidate, whatever their type: a symlinked or other non-regular fragment must reach the
# check and be refused (a link to ../.env.local would otherwise publish it), not be skipped. Untracked files never
# count (refused above; ops/changelog.py folds only tracked ones too).
frags=$(git ls-files -- changelog.d | grep -E '^changelog\.d/[^/]+\.md$' | grep -vx 'changelog.d/README.md' || true)
if [ -n "$frags" ]; then
  echo "gate: changelog"; "$PY" ops/changelog.py --check >"$log" 2>&1 || { cat "$log"; exit 1; }
fi

# The PRs in this release come from the commits being released (origin/main..origin/develop), not from merge
# times: a PR merged into develop while the previous release waited for its checks is not in that release, and a
# `merged:>=<last release>` search would skip it. Each merge commit in the range is looked up
# (commits/<sha>/pulls, paginated, so nothing is truncated); a PR merged into develop whose merge commit it is
# covers itself and its own commits (<merge>^1..<merge>^2). Back-merges (head main) cover main's commits and are not
# re-gated. Any commit in the range that no PR covers was pushed to develop directly: refused.
# GitHub's commit->PR index can miss a merged PR for good (#2699: #2684 merged during a 502 and commits/<sha>/pulls
# never listed it). With no matching row, the PR number in the merge commit subject (this repo's "<PR title> (#N)",
# or GitHub's default "Merge pull request #N from ...") is read from that PR's own record (pulls/N), which covers the
# commit only if it is merged and passes the same select: that exact sha is its merge commit into develop. No number,
# not merged, another sha or base, or a number that is no PR (404): not covered. Any other API error: refused.
# GitHub can also record another commit as a PR's merge_commit_sha for good (#3038: #3016 got aa3f9f88, the commit of
# back-merge #3020 merged 2 s before it). So a merge also counts as the merge of a PR merged into develop whose
# head.sha is its second parent, the PR named by the subject or, with no number there, listed by commits/<head>/pulls,
# but only if its tree is a clean merge of its parents, as GitHub's merge button makes it (git merge-tree): a merge
# made by hand that adds content no PR carried is never covered this way.
range=origin/main..origin/develop
covered=$(mktemp); numbers=""; prs=""; prrows=$(mktemp)   # prrows: ops/changelog.py --prs, one PR per line
row_fields='[(.number | tostring), .head.ref, .title, ([.labels[].name | select(startswith("role:")) | ltrimstr("role:")] | join(", "))] | @tsv'
for m in $(git rev-list --merges "$range"); do
  is_merge="select(.merge_commit_sha == \"$m\" and .base.ref == \"develop\")"
  row=$(gh api --paginate "repos/{owner}/{repo}/commits/$m/pulls" -q ".[] | $is_merge | $row_fields") \
    || { echo "cannot look up the PR of merge commit $m: refusing (fail closed)"; exit 7; }
  if [ -z "$row" ]; then
    h=$(git rev-parse "$m^2"); clean=false
    [ "$(git merge-tree --write-tree "$m^1" "$h" 2>/dev/null | head -1)" = "$(git rev-parse "$m^{tree}")" ] && clean=true
    by_head="($clean and .base.ref == \"develop\" and .head.sha == \"$h\")"
    n=$(git log -1 --format=%s "$m" | sed -n -e 's/^.* (#\([0-9][0-9]*\))$/\1/p' -e 't' \
      -e 's/^Merge pull request #\([0-9][0-9]*\) from .*/\1/p')
    if [ -z "$n" ] && [ "$clean" = true ]; then
      row=$(gh api --paginate "repos/{owner}/{repo}/commits/$h/pulls" -q ".[] | select(.merged_at != null and $by_head) | $row_fields") \
        || { echo "cannot look up the PR of head $h (merge commit $m): refusing (fail closed)"; exit 7; }
    elif [ -n "$n" ]; then
      # A 404 says #N is not a PR: a merge of develop into a PR branch titled "... (#<issue>)" (#2967). It is not
      # covered here; the PR that brought the branch to develop covers it, or it is refused below as pushed directly.
      # gh prints the error body on stdout when the request fails, so the row is emptied, never kept.
      gh_err=$(mktemp)
      by_sha="(.merge_commit_sha == \"$m\" and .base.ref == \"develop\")"
      if row=$(gh api -q "select(.merged == true and ($by_sha or $by_head)) | $row_fields" "repos/{owner}/{repo}/pulls/$n" 2>"$gh_err"); then
        rm -f "$gh_err"
      elif grep -q 'HTTP 404' "$gh_err"; then
        row=""; rm -f "$gh_err"
      else
        cat "$gh_err"; rm -f "$gh_err"
        echo "cannot read PR #$n named by merge commit $m: refusing (fail closed)"; exit 7
      fi
    fi
  fi
  [ -n "$row" ] || continue
  { echo "$m"; git rev-list "$m^1..$m^2"; } >> "$covered"
  # One merge commit can belong to several merged PRs on the same base (a stacked PR landing through the PR above
  # it, e.g. pi-hole #5745/#5747): re-gate and list every one of them, not only the first row.
  # A PR without a role: label is listed with its own commits' Role: trailers (#475; ops/release_notes.py roles).
  while IFS=$'\t' read -r n head ptitle roles; do
    [ -n "$n" ] && [ "$head" != main ] || continue
    numbers="$numbers $n"
    roles=$(py ops/release_notes.py roles "$roles" "$m^1..$m^2" </dev/null)
    prs="${prs:+$prs
}- #$n $ptitle (\`$head\`; $roles)"
    printf '%s\t%s\t%s\t%s\n' "$n" "$head" "$(git log -1 --format=%ct "$m")" "$ptitle" >> "$prrows"
  done <<<"$row"
done
numbers=${numbers# }
direct=$(git rev-list "$range" | grep -vxF -f "$covered" || true)

# Re-gate with the rules that are live on main. The review-gates check on each merged PR came from that PR's own
# gates.yml (GitHub runs pull_request workflows from the PR), which the PR could have edited.
failed=""
if [ -z "$BOOT" ]; then
  if [ -n "$direct" ]; then
    echo "commits on develop that no PR brought in (pushed directly), refusing:"
    git log --no-walk --format='  %h %s' $direct; exit 7
  fi
  if [ -n "$numbers" ]; then
    [ -n "$main_has_gate" ] || { echo "origin/main has no ops/review_gates.py to re-gate PRs $numbers with: the first release with the gate runs with --bootstrap --reason"; exit 7; }
    gate=$(mktemp); git show origin/main:ops/review_gates.py > "$gate"
    for n in $numbers; do
      echo "re-gate: #$n with origin/main's review_gates.py"
      "$PY" "$gate" "$n" >"$log" 2>&1 || { cat "$log"; failed="$failed #$n"; }
    done
  fi
fi
# Stale status lines (#478; advisory): a merged PR body that still says its CI is pending,
# its suites were not run, it is a draft or it waits for hosted CI keeps that false record once the release is live
# (deploy reviews, four flags). The candidate's ops/changelog.py, the copy that just checked the fragments for the same
# wording, reads each body and lists those lines; a line that already carries its result (an Actions run link, "merged
# as <sha>") is not listed. Whatever it lists, or its own failure, goes into the release PR and the notes as "Stale
# status lines (advisory)" for correction (`gh pr edit`); it never refuses a release, dry run or not.
stale=""
if [ -n "$numbers" ]; then
  echo "stale-status check (advisory) of$(printf ' #%s' $numbers)"
  src=0; "$PY" ops/changelog.py --stale-prs $numbers >"$log" 2>&1 || src=$?
  cat "$log"
  if [ "$src" -ne 0 ]; then
    stale=$(grep '^- #' "$log" || true)
    [ -n "$stale" ] || stale="- the stale-status check failed before listing any line: $(tail -n 1 "$log")"
    echo "advisory: the lines above go into the release PR and the notes as stale status lines; the release goes on"
  fi
fi
[ -z "$failed" ] || { echo "re-gate failed for$failed: fix the verdicts on those PRs (or revert them) before releasing"; exit 7; }

commits=$(git log --no-merges --format='- %h %s (%(trailers:key=Role,valueonly,separator=%x2C ))' origin/main..HEAD)
stamp=$(date -u +%Y-%m-%d\ %H:%M); title="Release $stamp"
nf="docs/releases/$(date -u +%Y-%m-%d-%H%M).md"   # the notes file the release commit adds
override=""
if [ -n "$FORCED" ]; then
  override="**Overrides: $FORCED.** Reason: $REASON"
  [ -z "$BOOT" ] || override="$override
Bootstrap release: required checks were \`$REQUIRED_CHECKS\`, and the merged PRs were not re-gated because main had no gate yet."
  [ -z "$BOOT" ] || [ -z "$direct" ] || override="$override
Direct commits on develop (not brought in by a PR): $(printf '%s' "$direct" | cut -c1-7 | tr '\n' ' ')"
  override="$override

"
fi
if [ -n "$RC_SET" ] && [ -z "$BOOT" ]; then
  override="${override}**Required checks overridden:** \`REQUIRED_CHECKS=$REQUIRED_CHECKS\` (default \`ci suites service ops docker review-gates\`).

"
fi
stalesec=""
if [ -n "$stale" ]; then
  stalesec="## Stale status lines (advisory)

Listed, never blocking (#478). These lines of the released PRs' bodies still call the PR's checks pending, not run, a
draft or waiting for hosted CI. Before this PR merges, edit each to say what was verified (the \`ci\` run, the verdicts)
or which open issue carries the rest: \`gh pr edit <n> --body-file <file>\`.

$stale

"
fi
changelog=""
[ -z "$frags" ] || changelog=$(py ops/changelog.py --list | cut -f1 | sed 's/^/- `/; s/$/`/')
# Whether production redeploys (#475; a hand-written note once said it would not while the bot restarted): the files
# this release ships, its diff plus the release commit's own (the marker, the notes, the changelog fold), against the
# candidate's deploy.yml on.push.paths (ops/release_notes.py redeploys).
wiki=""; [ ! -f ops/github/wiki.py ] || wiki=docs/wiki/Changes.md   # the generated wiki page (#2047), when the candidate has it
redeploys=$({ printf '%s\n' "$changed" terminal/RELEASE "$nf"; { [ -z "$frags" ] && [ ! -s "$prrows" ]; } || echo CHANGELOG.md; [ -z "$wiki" ] || echo "$wiki"; } |
  py ops/release_notes.py redeploys)
notes=$(printf '%s%s\n\n## Pull requests in this release\n\n%s\n\n%s## Changelog entries folded into CHANGELOG.md\n\n%s\n\n## Commits (%s..%s)\n\n%s\n' \
  "$override" "$redeploys" "${prs:-_(none through PRs)_}" "$stalesec" "${changelog:-_(none)_}" "$prev" "$(git rev-parse --short HEAD)" "$commits")
echo "$title"; echo "$notes"
[ -n "$DRY" ] && exit 0

# deploy.yml deploys only when a push to main touches one of its on.push.paths. A release whose own diff
# is docs only was SKIPPED once (1732971 on 2026-09-25), so every release carries a marker inside terminal/.
printf 'release %s\nfrom %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$prev" > terminal/RELEASE
mkdir -p docs/releases
printf '# %s\n\nFrom %s.\n\n%s\n' "$title" "$prev" "$notes" > "$nf"
git add terminal/RELEASE "$nf"
# Notes older than the window (ops/release_notes.py expired, docs/process/autonomy.md "Limits") leave the tree in this same
# commit, before the wiki page is generated from what is left (#2292).
expired=$(py ops/release_notes.py expired) || { printf '%s\n' "$expired"; echo "release notes prune failed"; exit 1; }
while IFS= read -r f; do [ -z "$f" ] || git rm -q -- "$f"; done <<<"$expired"
# The wiki's Changes page (ops/github/wiki.py, #2047) is regenerated from the notes just written, git and gh, in this same
# commit: no extra workflow run. Advisory: on a failure the page stays as it was and the release goes on.
if [ -n "$wiki" ]; then
  if "$PY" ops/github/wiki.py --out "$wiki" >"$log" 2>&1; then git add -- "$wiki"
  else cat "$log"; echo "warning: ops/github/wiki.py failed; $wiki is not refreshed in this release"
    git checkout -q -- "$wiki" 2>/dev/null || rm -f "$wiki"; wiki=""; fi
fi
# One CHANGELOG.md entry per released PR (its title), plus any fragment still waiting, folded and deleted, newest first
# and dated, in this same release commit.
logged=""
if [ -n "$frags" ] || [ -s "$prrows" ]; then
  folded=$(py ops/changelog.py --apply --prs "$prrows") || { printf '%s\n' "$folded"; echo "changelog fold failed"; exit 1; }
  logged=$(printf '%s\n' "$folded" | grep -E '^(folded|entry) ' || true)
  folded=$(printf '%s\n' "$folded" | sed -n 's/^folded //p')
  # Stage exact paths: CHANGELOG.md and the deletions of the fragments just folded, nothing else from changelog.d/.
  [ -z "$logged" ] || git add -- CHANGELOG.md
  while IFS= read -r f; do [ -z "$f" ] || git rm -q --cached -- "$f"; done <<<"$folded"
fi
rm -f "$prrows"
# The release commit holds the marker, the notes, the expired notes' deletions, the wiki's Changes page and the
# changelog entries, nothing else.
allowed=$(printf '%s\n' terminal/RELEASE "$nf" "$wiki" "$expired";[ -z "$logged" ] || printf '%s\n' CHANGELOG.md "${folded:-}")
extra=$(git diff --cached --name-only | grep -vxF -f <(printf '%s\n' "$allowed" | sed '/^$/d') || true)
if [ -n "$extra" ]; then
  echo "the release commit would carry unexpected files, refusing:"; printf '%s\n' "$extra"; exit 1
fi
git commit -q -m "release: $stamp ($prev..$(git rev-parse --short HEAD))" -m "$TRAILERS"
cand_sha=$(git rev-parse HEAD)   # the exact commit gated above; the merge refuses any other head
# One run at a time (ADR 0021). Two runs inside the same spacing window both pass the gap check: release #1148
# (2026-10-21, runs at 08:23 and 08:25) had the second force-push its own candidate under the first, and both halted
# on checks that were never about their head. So the run that opens or reuses the release PR writes a claim line in
# the PR body, and a later run that finds the open release PR claimed within CLAIM_TTL seconds (the checks wait
# plus the deploy wait) stops here, before pushing anything (exit 5). A halt releases the claim (release_claim); a
# run killed mid-wait leaves it to expire.
CLAIM_TTL=$(( CHECKS_TIMEOUT + DEPLOY_WAIT + 300 ))
pr=$(gh pr list --base main --head "$CAND" --state open --json number -q '.[0].number // ""')
if [ -n "$pr" ]; then
  claimed=$(gh api -q '.body // ""' "repos/{owner}/{repo}/pulls/$pr" 2>/dev/null | sed -n 's/^Claimed by a release run at \([^ .]*\)\..*/\1/p' | head -1 || true)
  if [ -n "$claimed" ]; then
    age=$(( $(date +%s) - $(date -u -d "$claimed" +%s 2>/dev/null || echo 0) ))
    if [ "$age" -lt "$CLAIM_TTL" ]; then
      echo "release PR #$pr is held by a release run that claimed it at $claimed ($(( age / 60 )) min ago): one run at a time (ADR 0021). That run merges or halts within $(( CLAIM_TTL / 60 )) min of its claim; nothing pushed."
      exit 5
    fi
  fi
fi
git push -q --force-with-lease origin "$CAND"

body=$(mktemp)
printf '%s\n\nMerges `%s` into main: develop + main + the RELEASE marker and notes (`%s`).\n\nMerged with a merge commit by `ops/release.sh` once the required checks (%s) are green, then verified on /healthz; the live result is commented below.\n\nClaimed by a release run at %s. One run at a time (ADR 0021): a second `ops/release.sh` stops while this claim is fresh; a halt releases it.\n' \
  "$notes" "$CAND" "$nf" "$REQUIRED_CHECKS" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$body"
release_claim() {   # the halt paths: the claim line becomes a halt line, so the next run may take the PR over
  sed -i "s/^Claimed by a release run at .*/Released: the run that claimed this PR halted at $(date -u +%Y-%m-%dT%H:%M:%SZ)./" "$body"
  gh pr edit "$pr" --body-file "$body" >/dev/null 2>&1 || true
}
if [ -n "$pr" ]; then
  gh pr edit "$pr" --title "$title" --body-file "$body" --add-label release >/dev/null; echo "reusing release PR #$pr"
else
  url=$(gh pr create --base main --head "$CAND" --title "$title" --body-file "$body" --label release)
  pr=${url##*/}; echo "opened release PR $url"
fi

wait_checks "$pr" || {
  rc=$?; [ "$rc" != 5 ] || exit 5   # the PR belongs to the run that re-pushed it: no comment, no claim to release
  release_claim; gh pr comment "$pr" --body "Release halted: checks are not green. Nothing merged. $TRAILERS" >/dev/null; exit 1
}
gh pr merge "$pr" --merge --match-head-commit "$cand_sha" --subject "$title (#$pr)" --body "$TRAILERS"
sha=$(gh pr view "$pr" --json mergeCommit -q '.mergeCommit.oid // empty' || true)
if [ -z "$sha" ] || [ "$sha" = null ]; then
  gh pr comment "$pr" --body "Release state unknown: GitHub reports no merge commit for this PR, so the deploy cannot be verified. Check the PR and the deploy workflow run (deploy.yml). $TRAILERS" >/dev/null || true
  echo "no merge commit reported for #$pr: cannot verify the deploy"; exit 6
fi
short=${sha:0:7}
echo "merged #$pr as $short; waiting for /healthz"
live=""; reached=""; t0=$(date +%s)
for i in $(seq 1 $(( (DEPLOY_WAIT + DEPLOY_POLL - 1) / DEPLOY_POLL ))); do   # DEPLOY_WAIT s of DEPLOY_POLL s polls
  if body=$(curl -fsS --max-time 10 "$HEALTH" 2>/dev/null); then
    reached=1
    live=$(printf '%s' "$body" | py -c "import json,sys; print(json.load(sys.stdin).get('source') or '')" 2>/dev/null || true)
    [ -n "$live" ] && [ "$live" = "$short" ] && break
  fi
  sleep "$DEPLOY_POLL"
done
# /healthz never answered from here while deploy.yml, which waits
# for /healthz from inside GCP, may have gone live: ask GitHub for that run instead, within DEPLOY_WAIT plus a margin.
# Only when /healthz was never reachable: a reachable /healthz on another commit stays DEPLOY NOT LIVE.
via_run=""
if [ -z "$reached" ]; then
  echo "/healthz unreachable from here; checking the deploy.yml run for $short"
  for i in $(seq 1 $(( (DEPLOY_WAIT + DEPLOY_FALLBACK_MARGIN + DEPLOY_POLL - 1) / DEPLOY_POLL ))); do
    row=$(gh run list --workflow deploy.yml --commit "$sha" --json databaseId,status,conclusion \
          -q '.[0] | select(. != null) | [.databaseId, .status, (.conclusion // "")] | @tsv' 2>/dev/null || true)
    if [ -n "$row" ]; then
      run_id=$(printf '%s' "$row" | cut -f1); run_status=$(printf '%s' "$row" | cut -f2); run_conc=$(printf '%s' "$row" | cut -f3)
      if [ "$run_status" = completed ]; then
        if [ "$run_conc" = success ]; then live="$short"; via_run="deploy.yml run $run_id"; fi
        break
      fi
    fi
    sleep "$DEPLOY_POLL"
  done
fi
if [ -z "$live" ] || [ "$live" != "$short" ]; then
  why="/healthz source is \`${live:-none}\`, expected \`$short\`"; [ -n "$reached" ] || why="/healthz was unreachable, expected \`$short\`"
  gh pr comment "$pr" --body "DEPLOY NOT LIVE after $DEPLOY_WAIT_TEXT: $why. Check the deploy workflow run (deploy.yml): its summary says whether it put the previous image back (the \`alert:deploy\` issue links it). $TRAILERS" >/dev/null
  echo "DEPLOY NOT LIVE after $DEPLOY_WAIT_TEXT: $why"; exit 2
fi
# Advisory (liveness_read): one read now, quoted in the single "Live:" comment below. It changes nothing that
# follows; the old second read 180 s later, in its own comment, was dropped on 2026-11-09.
live_after=$(( $(date +%s) - t0 )); live_at=$(date -u +%H:%M)
lv=$(liveness_read)
if [ -n "$via_run" ]; then echo "live $short (per $via_run; /healthz unreachable from here)"; else echo "live $short"; fi
echo "liveness (advisory): $lv"
# Step 7, first half: the Live: comment now, so an interrupted run still leaves its record; step 6 edits it.
live_body() {   # $1 the live smoke line
  printf '%s' "Live: /healthz reports \`$short\` ${live_after}s after the merge ($live_at UTC).${via_run:+ /healthz was unreachable from the releasing machine; confirmed by the $via_run.} Notes: \`$nf\`.

Liveness (advisory, not a gate): \`$lv\`

Live smoke check (\`ops/live_smoke.sh\`, six pages at 1440 and 375 px with live data): $1

$TRAILERS"
}
live_url=$(gh pr comment "$pr" --body "$(live_body "running after the back-merge; this comment is edited with the result")") \
  || { live_url=""; echo "warning: could not comment the Live: result on #$pr"; }
live_id=${live_url##*#issuecomment-}
case "$live_id" in ''|*[!0-9]*) live_id="" ;; esac
# Each issue a released PR closes is told once that its fix is live (#2047; ops/release_notes.py live-issues). Advisory.
if [ -n "$numbers" ]; then
  "$PY" ops/release_notes.py live-issues "$pr" "$short" "$(date -u +%Y-%m-%d)" $numbers </dev/null 2>&1 \
    || echo "warning: could not tell the released issues they are live"
fi

# Back-merge so develop holds everything that is live (the merge commit, marker, notes and routine commits).
# An earlier back-merge may still be open: reuse it, since it follows main. Auto-merge, no waiting: ci.yml skips its
# jobs for a back-merge (the content passed `ci` on the release PR) and review-gates needs only the `release`
# label, so GitHub merges it within seconds. A merge commit, never a squash, so develop keeps main's history.
back=$(gh pr list --base develop --head main --state open --json number -q '.[0].number // ""')
rc=0
if [ -n "$back" ]; then
  echo "reusing back-merge PR #$back"
else
  url=$(gh pr create --base develop --head main --title "Back-merge main into develop after #$pr" --label release \
    --body "Brings the release merge ($short), its RELEASE marker and notes, and the routines' docs commits into develop. No new code: everything here is already on main.

$TRAILERS") || url=""
  back=${url##*/}
  if [ -z "$back" ]; then
    # An earlier back-merge with auto-merge on (its head is main) can land this release's merge into develop the moment
    # main moves, before this step runs; GitHub then refuses a new PR (HTTP 422, no commits between develop and main).
    # Release #1107 (2026-10-15) ended that way with exit 1 after going live. When develop already carries main there
    # is nothing to back-merge; otherwise the refusal is real.
    git fetch -q origin main develop
    if git merge-base --is-ancestor origin/main origin/develop; then
      echo "released #$pr ($short); develop already carries main (an earlier back-merge landed it): no back-merge needed; notes: $nf"
    else
      echo "released #$pr ($short); could not open the back-merge PR main -> develop: open it by hand; notes: $nf"
      rc=3
    fi
  fi
fi
if [ -n "$back" ]; then
  git fetch -q origin main
  # Three tries, 10 s and 30 s apart: GitHub's GraphQL API answered HTTP 503 to this one call on the 2026-11-24 night
  # release (#3638). Only this call retries; a refusal on the last try is reported as before.
  auto=""
  for wait in 10 30 ""; do
    if gh pr merge "$back" --auto --merge --match-head-commit "$(git rev-parse origin/main)" \
         --subject "Back-merge main into develop after #$pr (#$back)" --body "$TRAILERS"; then
      auto=1
      break
    fi
    if [ -n "$wait" ]; then
      echo "auto-merge on back-merge #$back refused; trying again in ${wait}s"
      sleep "$wait"
    fi
  done
  if [ -n "$auto" ]; then
    echo "released #$pr ($short); back-merge #$back set to auto-merge; notes: $nf"
  else
    echo "released #$pr ($short); could not set auto-merge on back-merge #$back: merge it once its checks pass; notes: $nf"
    rc=3
  fi
fi

# The live smoke check (step 6, the owner 2026-10-23): render every page of what is now live, against live data. Advisory,
# after every required step: the release is already live, so a failure cannot be undone here; it is reported loudly
# in the Live: comment and in the exit code (7) for a fix-forward.
smoke_out=$(mktemp)
git fetch -q origin main || true
if ops/live_smoke.sh "$sha" >"$smoke_out" 2>&1; then smoke=pass; else smoke=$?; fi
case "$smoke" in
  pass) smoke_text="every page passes" ;;
  1) smoke_text="**pages have problems: fix forward now**"; [ "$rc" != 0 ] || rc=7 ;;
  *) smoke_text="could not run (render the pages by hand)" ;;
esac
echo "live smoke: $smoke_text"
smoke_log=""   # the check's last lines, only when it did not pass
[ "$smoke" = pass ] || smoke_log=$(printf '\n\n```\n%s\n```' "$(tail -n 40 "$smoke_out")")
rm -f "$smoke_out"

# Step 7, second half: the smoke result goes into the same Live: comment (PATCH, which notifies nobody). Only when that
# edit is impossible and the check did not pass is it worth a second comment.
body_file=$(mktemp); live_body "$smoke_text$smoke_log" > "$body_file"
if [ -n "$live_id" ] && gh api -X PATCH "repos/{owner}/{repo}/issues/comments/$live_id" -F "body=@$body_file" >/dev/null 2>&1; then
  :
elif [ "$smoke" != pass ]; then
  gh pr comment "$pr" --body "Live smoke check (\`ops/live_smoke.sh\`): $smoke_text$smoke_log

$TRAILERS" >/dev/null || echo "warning: could not comment the live smoke check on #$pr"
else
  echo "warning: could not edit the Live: comment on #$pr with the smoke result ($smoke_text)"
fi
rm -f "$body_file"
exit "$rc"
