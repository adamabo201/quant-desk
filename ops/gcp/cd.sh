#!/usr/bin/env bash
# Deploy a commit of main to production on GCP (ADR 0031), from GitHub Actions (.github/workflows/deploy.yml):
#   1. GitHub's OIDC token -> Google STS -> a 30-minute desk-deployer token (Workload Identity Federation, no key;
#      terraform/deploy.tf allows only this repository's main branch)
#   2. desk:<sha12> already in the registry (Artifact Registry keeps the five newest): no build, so a rollback to a
#      recent release is a metadata flip. Otherwise the commit's tree (git archive) -> the build bucket -> Cloud Build
#      builds and pushes desk:<sha12>
#   3. the production VM's desk-image metadata -> the image; the VM restarts the desk within seconds (desk-watch).
#      By default the tag (desk:<sha12>), as before. With DEPLOY_BY_DIGEST=1 (the owner's repository variable
#      DEPLOY_BY_DIGEST, deploy.yml) the digest (desk@sha256:...), so a restart pulls exactly what was deployed. The
#      owner sets it only once the VM boots a start script that keeps the image's own DESK_COMMIT_SHA for a digest
#      reference (#2536): an older one exports the part after the last ':' as the commit, so /healthz would report the
#      digest, the deploy would never read as live, and the auto-revert would undo every release.
#   4. https://$HOST/healthz reports the commit, or the job fails. Before failing it puts the previous desk-image back
#      (auto-revert) when that is safe: not when the release added a migration, stepped the ledger's SCHEMA
#      (lab/accounting/ledger.py) or changed a kill, pause, cap or state-file key (the same check as docs/operations/gcp.md "Roll back a release" step 0), since the older code
#      would refuse the database or could drop a latched kill. deploy.yml then opens an `alert:deploy` issue.
# It is the only deploy path to production (ADR 0031). Rollback: run this workflow by hand on main with the previous
# release commit as its `sha` input (a metadata flip while its image is among the five kept), or set desk-image back
# by hand (docs/operations/gcp.md, "Roll back a release").
# Needs: curl, jq, git, python3. Never prints a token. DEPLOY_LIVE_POLLS / DEPLOY_REVERT_POLLS: /healthz polls 15 s
# apart before failing (48: 12 min) and after a revert (24: 6 min).
set -euo pipefail

ZONE=${ZONE:-$(python3 "$(dirname "$0")/prod_zone.py")}   # terraform/'s zone for desk-prod (#2581)
: "${PROJECT:?}" "${WIF_PROVIDER:?}" "${DEPLOYER:?}" "${REGION:?}" "${ZONE:?}" "${VM:?}" "${HOST:?}"
: "${ACTIONS_ID_TOKEN_REQUEST_URL:?needs permissions: id-token: write}" "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:?}"
SHA=${DEPLOY_SHA:-${GITHUB_SHA:?}}
LIVE_POLLS=${DEPLOY_LIVE_POLLS:-48}
REVERT_POLLS=${DEPLOY_REVERT_POLLS:-24}
BY_DIGEST=${DEPLOY_BY_DIGEST:-0}   # exactly 1 turns it on; anything else keeps the tag
REPOSITORY="$REGION-docker.pkg.dev/$PROJECT/desk/desk"
AR="https://artifactregistry.googleapis.com/v1/projects/$PROJECT/locations/$REGION/repositories/desk/packages/desk"
VMURL="https://compute.googleapis.com/compute/v1/projects/$PROJECT/zones/$ZONE/instances/$VM"
BUCKET="${PROJECT}_cloudbuild"
summary() { [ -z "${GITHUB_STEP_SUMMARY:-}" ] || printf '%s\n\n' "$1" >> "$GITHUB_STEP_SUMMARY"; }

api() {  # api METHOD URL [json body]: a Google API call with the deployer token
  local method=$1 url=$2
  shift 2
  curl -fsS -X "$method" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' "$@" "$url"
}

# Only a commit on main may reach production (risk review of #1574): a manual run names any sha, and the checkout
# fetches every branch, so a commit that skipped ci, review-gates and the risk verdict must be refused here.
# Rollbacks still work: every earlier release commit is on main.
SHA=$(git rev-parse --verify "$SHA^{commit}")
git merge-base --is-ancestor "$SHA" origin/main || { echo "::error::$SHA is not on main: refusing to deploy it"; exit 1; }
TAG=${SHA:0:12}
OBJECT="source/deploy-$TAG.tgz"

echo "deploy $TAG to $VM ($ZONE) from $REPOSITORY"

# 1. Keyless sign-in.
oidc=$(curl -fsS -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
  "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=//iam.googleapis.com/$WIF_PROVIDER" | jq -r .value)
federated=$(curl -fsS -X POST https://sts.googleapis.com/v1/token -H 'Content-Type: application/json' -d "$(jq -n \
  --arg aud "//iam.googleapis.com/$WIF_PROVIDER" --arg tok "$oidc" '{audience: $aud, subjectToken: $tok,
  grantType: "urn:ietf:params:oauth:grant-type:token-exchange", requestedTokenType: "urn:ietf:params:oauth:token-type:access_token",
  subjectTokenType: "urn:ietf:params:oauth:token-type:jwt", scope: "https://www.googleapis.com/auth/cloud-platform"}')" \
  | jq -r .access_token)
TOKEN=$(curl -fsS -X POST -H "Authorization: Bearer $federated" -H 'Content-Type: application/json' \
  -d '{"scope": ["https://www.googleapis.com/auth/cloud-platform"], "lifetime": "1800s"}' \
  "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/$DEPLOYER:generateAccessToken" | jq -r .accessToken)
unset oidc federated
[ -n "$TOKEN" ] && [ "$TOKEN" != null ] || { echo "::error::no Google token (Workload Identity Federation)"; exit 1; }
echo "::add-mask::$TOKEN"

tag_digest() {  # tag_digest TAG: the sha256 digest desk:TAG points at; nothing when the tag does not exist
  local out code
  out=$(curl -sS -w '\n%{http_code}' -H "Authorization: Bearer $TOKEN" "$AR/tags/$1")
  code=${out##*$'\n'}
  case "$code" in
    200) jq -r '.version // "" | capture("/versions/(?<d>sha256:[0-9a-f]{64})$").d // empty' <<< "${out%$'\n'*}" ;;
    404) ;;
    *) echo "::error::Artifact Registry tag lookup for desk:$1 answered HTTP $code" >&2; return 1 ;;
  esac
}

healthz_source() {  # the commit /healthz reports (7 characters), or nothing
  curl -fsS --max-time 10 -A desk-deploy "https://$HOST/healthz" 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin).get("source",""))' 2>/dev/null || true
}

wait_live() {  # wait_live SOURCE POLLS: until /healthz reports SOURCE; LIVE holds the last source seen
  local i
  for i in $(seq 1 "$2"); do
    LIVE=$(healthz_source)
    [ "$LIVE" = "$1" ] && return 0
    [ "$i" = "$2" ] || sleep 15
  done
  return 1
}

current_image() {
  api GET "$VMURL" | jq -r '[.metadata.items[]? | select(.key == "desk-image") | .value][0] // ""'
}

set_image() {  # set_image REF: desk-image -> REF (optimistic concurrency on the metadata fingerprint), and wait
  local meta op state
  meta=$(api GET "$VMURL" | jq --arg i "$1" '.metadata | {fingerprint, items: [.items[] | if .key == "desk-image" then .value = $i else . end]}')
  op=$(api POST "$VMURL/setMetadata" -d "$meta" | jq -r .name)
  # A failed read of the operation is a retry, not an exit: the metadata may already be set, and the /healthz wait
  # (and its revert) must still run.
  for _ in $(seq 1 30); do
    state=$(api GET "https://compute.googleapis.com/compute/v1/projects/$PROJECT/zones/$ZONE/operations/$op" \
      | jq -r 'if .status != "DONE" then "running" elif .error then "failed" else "done" end') || state=running
    case "$state" in
      done) return 0 ;;
      failed) echo "::error::setMetadata operation $op failed" >&2; return 1 ;;
    esac
    sleep 2
  done
  echo "::error::setMetadata operation $op not done after 60 s" >&2
  return 1
}

revert_blocker() {  # revert_blocker FROM TO: why putting FROM's image back over TO is unsafe, or nothing when it is safe
  # No `grep -q` in these pipes: its early exit would fail the pipe under pipefail and hide a match.
  local from added schema guards
  from=$(git rev-parse --verify --quiet "$1^{commit}") || { echo "the live commit '$1' is unknown here"; return; }
  added=$(git diff --name-status "$from" "$2" -- lab/migrations lab/core/migrations | grep '^A' || true)
  # The ledger versions its own schema (lab/accounting/ledger.py SCHEMA, _migrate): older code may not write a newer one.
  schema=$(git diff "$from" "$2" -- lab/accounting/ledger.py | grep -E '^[-+][[:space:]]*SCHEMA[[:space:]]*=' || true)
  guards=$(git diff "$from" "$2" -- lab/trading/live.py lab/explore/trader.py lab/explore/roster.py \
    lab/core/backup.py | grep -E '^[-+]' \
    | grep -E "journal\[|setdefault\('|killed|paused|_KILLS|_PAUSES|ALLOCATION_CAPS|STATE_FILE|restore_fence|RESTORE_FENCE" || true)
  if [ -n "$added" ]; then
    echo "the release adds a migration (the older code refuses the database)"
  elif [ -n "$schema" ]; then
    echo "the release changes the ledger SCHEMA (lab/accounting/ledger.py; the older code may not write the new one)"
  elif [ -n "$guards" ]; then
    echo "the release changes a kill, pause, cap or state-file key (the older code could drop a latched kill)"
  fi
}

# 2. The image: reuse desk:<sha12> when the registry has it, else build exactly this commit on Cloud Build.
DIGEST=$(tag_digest "$TAG")
if [ -n "$DIGEST" ]; then
  echo "desk:$TAG is in the registry ($DIGEST): no build"
else
  src=$(mktemp)
  git archive --format=tar.gz -o "$src" "$SHA"
  curl -fsS -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/gzip' --data-binary @"$src" \
    "https://storage.googleapis.com/upload/storage/v1/b/$BUCKET/o?uploadType=media&name=$OBJECT" >/dev/null
  rm -f "$src"
  build=$(api POST "https://cloudbuild.googleapis.com/v1/projects/$PROJECT/locations/$REGION/builds" -d "$(jq -n \
    --arg b "$BUCKET" --arg o "$OBJECT" --arg i "$REPOSITORY:$TAG" --arg sha "$SHA" '{source: {storageSource: {bucket: $b, object: $o}},
    steps: [{name: "gcr.io/cloud-builders/docker",
             args: ["build", "--build-arg", ("DESK_COMMIT_SHA=" + $sha), "-t", $i, "."]}], images: [$i],
    options: {logging: "CLOUD_LOGGING_ONLY"}, timeout: "1200s"}')" | jq -r .metadata.build.id)
  echo "build $build"
  for _ in $(seq 1 120); do
    status=$(api GET "https://cloudbuild.googleapis.com/v1/projects/$PROJECT/locations/$REGION/builds/$build" | jq -r .status)
    case "$status" in
      SUCCESS) echo "built $REPOSITORY:$TAG"; break ;;
      QUEUED|PENDING|WORKING) sleep 10 ;;
      *) echo "::error::Cloud Build $build ended $status (logs: Cloud Build history, region $REGION)"; exit 1 ;;
    esac
  done
  [ "$status" = SUCCESS ] || { echo "::error::Cloud Build $build still $status after 20 minutes"; exit 1; }
  DIGEST=$(tag_digest "$TAG")
  [ -n "$DIGEST" ] || { echo "::error::Cloud Build pushed desk:$TAG but the registry has no digest for it"; exit 1; }
fi
if [ "$BY_DIGEST" = 1 ]; then
  IMAGE="$REPOSITORY@$DIGEST"
else
  IMAGE="$REPOSITORY:$TAG"   # DEPLOY_BY_DIGEST off: the tag, which every VM start script reads as the commit
fi

# 3. Point the VM at the image.
before=$(healthz_source)
prev=$(current_image)
if [ "$prev" = "$IMAGE" ]; then
  echo "desk-image is already $IMAGE"
else
  if set_image "$IMAGE"; then
    echo "desk-image set to $IMAGE (was ${prev:-unset}); the VM restarts the desk"
  else
    echo "::warning::setting desk-image to $IMAGE did not confirm; waiting on /healthz anyway (it may be set)"
  fi
fi

# 4. Live when /healthz reports the commit; else put the previous image back when that is safe, and fail.
want=${SHA:0:7}
if wait_live "$want" "$LIVE_POLLS"; then
  echo "live: https://$HOST runs $want"
  summary "### Production live: \`$want\`"$'\n\n'"$IMAGE on $VM"
  exit 0
fi
echo "::error::DEPLOY NOT LIVE after $((LIVE_POLLS / 4)) min: /healthz source is '${LIVE:-none}', expected '$want'"
blocker=
if [ -z "$prev" ] || [ "$prev" = "$IMAGE" ]; then
  blocker="no earlier desk-image to put back"
elif [ -z "$before" ]; then
  blocker="/healthz did not answer before the deploy, so the previous release is unknown"
else
  blocker=$(revert_blocker "$before" "$SHA")
fi
if [ -n "$blocker" ]; then
  echo "::error::NOT REVERTED: $blocker. desk-image stays $IMAGE: roll back by hand (docs/operations/gcp.md, Roll back a release)"
  summary "### DEPLOY NOT LIVE, not reverted: \`$want\`"$'\n\n'"$blocker. desk-image stays $IMAGE."
  exit 1
fi
echo "::error::putting the previous image back: $prev (commit $before)"
if ! set_image "$prev"; then
  echo "::error::REVERT FAILED: desk-image stays $IMAGE; set it back by hand (docs/operations/gcp.md, Roll back a release)"
  summary "### DEPLOY NOT LIVE, revert failed: \`$want\`"$'\n\n'"desk-image stays $IMAGE; the previous was $prev."
  exit 1
fi
if wait_live "$before" "$REVERT_POLLS"; then
  echo "::error::REVERTED: https://$HOST runs $before again ($prev); $want never went live"
  summary "### DEPLOY NOT LIVE, reverted: \`$want\`"$'\n\n'"Production runs \`$before\` again ($prev). Revert the faulty PR before the next release."
else
  echo "::error::REVERT NOT LIVE: desk-image is back to $prev but /healthz reports '${LIVE:-none}', expected '$before'"
  summary "### DEPLOY NOT LIVE, revert not live: \`$want\`"$'\n\n'"desk-image is back to $prev; /healthz reports '${LIVE:-none}'."
fi
exit 1
