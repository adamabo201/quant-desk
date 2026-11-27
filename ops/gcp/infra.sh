#!/usr/bin/env bash
# Apply one terraform root after a release (.github/workflows/infra.yml, terraform/global/infra_ci.tf), keyless:
#   1. GitHub's OIDC token -> Google STS -> a one-hour desk-terraform token (only infra.yml on main may get one)
#   2. terraform init against the state bucket (the root's versions.tf names its prefix), plan with the root's tfvars:
#      `terraform` (the flat root, `legacy`) with production.tfvars, `terraform/global` with global.tfvars,
#      `terraform/envs/prod` with prod.tfvars
#   3. ops/gcp/tf_guard.py --root <root>: `auto` applies the saved plan when it may apply on its own, else stops with
#      needs_approval=true (the workflow's approval job then waits for the owner); `approved` applies what it plans.
#      A held plan in `auto` also applies when an infra.yml dispatch carries its hash and the owner's one-time code
#      (APPROVE_PLAN_SHA256, APPROVE_CODE, INFRA_APPROVAL_TOTP; tf_guard.py --approve, #3250).
# Usage: ops/gcp/infra.sh auto|approved <root-dir>. Needs: curl, jq, python3, unzip. Never prints a token.
set -euo pipefail

MODE=${1:?usage: ops/gcp/infra.sh auto|approved <root-dir>}
DIR=${2:?usage: ops/gcp/infra.sh auto|approved <root-dir>}
DIR=${DIR%/}
case "$DIR" in
  terraform) ROOT=legacy; VARS=production.tfvars;;
  terraform/global) ROOT=global; VARS=global.tfvars;;
  terraform/envs/prod) ROOT=prod; VARS=prod.tfvars;;
  *) echo "::error::unknown terraform root $DIR"; exit 1;;
esac
case "$MODE" in auto|approved) ;; *) echo "::error::unknown mode $MODE"; exit 1;; esac
: "${PROJECT:?}" "${WIF_PROVIDER:?}" "${INFRA_SA:?}" "${TF_VERSION:?}" "${TF_SHA256:?}"
: "${ACTIONS_ID_TOKEN_REQUEST_URL:?needs permissions: id-token: write}" "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:?}"
OUT=${GITHUB_OUTPUT:-/dev/null}
cd "$(git rev-parse --show-toplevel)"
bin=$(mktemp -d)

# The owner's remote approval of a held plan (#3250, docs/operations/infra-approval.md): the plan's hash and his
# authenticator's code, the two inputs of an infra.yml dispatch. Read from the event file, never from the step's env
# (the runner prints a step's env in the log), and checked for shape before the mask line so no input can write a
# workflow command. ASKED: no (nothing typed), yes, or bad (malformed, or a root that never applies remotely).
unset APPROVE_PLAN_SHA256 APPROVE_CODE APPROVE_RUN_CREATED APPROVE_OTHER_DISPATCHES APPROVE_PREVIOUS_LISTED \
  APPROVE_STEP_FREE INFRA_APPROVAL_TOTP
ASKED=no
if [ "${GITHUB_EVENT_NAME:-}" = workflow_dispatch ] && [ -r "${GITHUB_EVENT_PATH:-}" ]; then
  APPROVE_PLAN_SHA256=$(jq -r '.inputs.approve_plan_sha256 // "" | tostring' "$GITHUB_EVENT_PATH")
  APPROVE_CODE=$(jq -r '.inputs.approve_code // "" | tostring' "$GITHUB_EVENT_PATH")
  if [ -n "$APPROVE_PLAN_SHA256$APPROVE_CODE" ]; then
    if [[ "$APPROVE_CODE" =~ ^[0-9]{6}$ ]] && [[ "$APPROVE_PLAN_SHA256" =~ ^[0-9a-f]{64}$ ]] && [ "$MODE" = auto ] \
        && case "$ROOT" in global|prod|legacy) true;; *) false;; esac; then
      echo "::add-mask::$APPROVE_CODE"
      ASKED=yes
    else
      ASKED=bad; unset APPROVE_PLAN_SHA256 APPROVE_CODE
    fi
  fi
fi
[ -f "$DIR/$VARS" ] || { echo "::error::$DIR/$VARS is missing: nothing to apply with"; exit 1; }

# 0. The wait for any active deploy.yml run, so an apply that replaces a runner VM cannot kill an in-flight deploy
# (#1756). It runs after the sign-in and a typed approval's marker (1b), before terraform plans.
wait_for_deploy() {
  [ -n "${GITHUB_REPOSITORY:-}" ] && [ -n "${GH_TOKEN:-}" ] || return 0
  [ "${GITHUB_EVENT_NAME:-}" = push ] && sleep 10
  for _ in $(seq 1 90); do
    active=$(curl -fsS -H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/$GITHUB_REPOSITORY/actions/workflows/deploy.yml/runs?per_page=10" \
      | jq '[.workflow_runs[]? | select(.status != "completed")] | length')
    [ "$active" = 0 ] && return 0
    echo "waiting for $active active deploy.yml run(s) to finish before planning or applying terraform..."
    sleep 20
  done
  echo "::error::timed out waiting for deploy.yml to finish"
  exit 1
}

# 1. Keyless sign-in (as ops/gcp/cd.sh, for desk-terraform).
oidc=$(curl -fsS -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
  "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=//iam.googleapis.com/$WIF_PROVIDER" | jq -r .value)
federated=$(curl -fsS -X POST https://sts.googleapis.com/v1/token -H 'Content-Type: application/json' -d "$(jq -n \
  --arg aud "//iam.googleapis.com/$WIF_PROVIDER" --arg tok "$oidc" '{audience: $aud, subjectToken: $tok,
  grantType: "urn:ietf:params:oauth:grant-type:token-exchange", requestedTokenType: "urn:ietf:params:oauth:token-type:access_token",
  subjectTokenType: "urn:ietf:params:oauth:token-type:jwt", scope: "https://www.googleapis.com/auth/cloud-platform"}')" \
  | jq -r .access_token)
GOOGLE_OAUTH_ACCESS_TOKEN=$(curl -fsS -X POST -H "Authorization: Bearer $federated" -H 'Content-Type: application/json' \
  -d '{"scope": ["https://www.googleapis.com/auth/cloud-platform"], "lifetime": "3600s"}' \
  "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/$INFRA_SA:generateAccessToken" | jq -r .accessToken)
unset oidc federated
[ -n "$GOOGLE_OAUTH_ACCESS_TOKEN" ] && [ "$GOOGLE_OAUTH_ACCESS_TOKEN" != null ] \
  || { echo "::error::no Google token (Workload Identity Federation)"; exit 1; }
echo "::add-mask::$GOOGLE_OAUTH_ACCESS_TOKEN"
export GOOGLE_OAUTH_ACCESS_TOKEN   # read by the google provider and the gcs backend
gcp() { curl -sS -H "Authorization: Bearer $GOOGLE_OAUTH_ACCESS_TOKEN" "$@"; }

# 1b. A typed approval, before any plan: what the guard needs to know about this run (its start, the dispatches just
# before it, whether the run before it is still listed: a deleted run leaves a gap), and one use per code. The three
# 30 s steps around the run's start are marked in the state bucket, create-only (only this identity writes there), so
# a code copied from this run's inputs can never approve a second run, whatever happens to this one.
approval_context() {
  local api=${GITHUB_API_URL:-https://api.github.com} runs created step s code owner
  runs=$(curl -fsS -H "Authorization: Bearer ${GH_TOKEN:-}" -H "Accept: application/vnd.github+json" \
    "$api/repos/${GITHUB_REPOSITORY:-}/actions/workflows/infra.yml/runs?per_page=50") || return 0
  created=$(jq -r --arg id "${GITHUB_RUN_ID:-}" '[.workflow_runs[]? | select((.id | tostring) == $id) | .created_at | fromdateiso8601][0] // empty' <<<"$runs")
  [ -n "$created" ] || return 0
  APPROVE_RUN_CREATED=$created
  APPROVE_OTHER_DISPATCHES=$(jq --arg id "${GITHUB_RUN_ID:-}" --argjson at "$created" --argjson quiet "$APPROVAL_QUIET" \
    '[.workflow_runs[]? | select(.event == "workflow_dispatch" and (.id | tostring) != $id) | (.created_at | fromdateiso8601) | select(. <= $at and . >= $at - $quiet)] | length' <<<"$runs")
  APPROVE_PREVIOUS_LISTED=$(jq --argjson n "${GITHUB_RUN_NUMBER:-0}" 'if $n == 1 then 1 else [.workflow_runs[]? | select(.run_number == $n - 1)] | length end' <<<"$runs")
  export APPROVE_RUN_CREATED APPROVE_OTHER_DISPATCHES APPROVE_PREVIOUS_LISTED
  step=$((created / 30))
  for s in $((step - 1)) "$step" $((step + 1)); do
    code=$(gcp -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: text/plain' --data "${GITHUB_RUN_ID:-}" \
      "https://storage.googleapis.com/upload/storage/v1/b/$PROJECT-tfstate/o?uploadType=media&name=remote-approvals/$s&ifGenerationMatch=0") || return 0
    case "$code" in
      200) ;;
      412) owner=$(gcp -f "https://storage.googleapis.com/storage/v1/b/$PROJECT-tfstate/o/remote-approvals%2F$s?alt=media") || return 0
           [ "$owner" = "${GITHUB_RUN_ID:-}" ] || return 0;;   # another job of this same run marked it: fine
      *) return 0;;
    esac
  done
  export APPROVE_STEP_FREE=1
}
APPROVAL_QUIET=$(python3 -c 'import sys; sys.path.insert(0, "ops/gcp"); import tf_guard; print(tf_guard.APPROVAL_QUIET)')
if [ "$ASKED" = yes ]; then approval_context; fi
wait_for_deploy

# 2. Terraform, checked against its published SHA-256.
arch=$(uname -m); case "$arch" in aarch64|arm64) arch=arm64;; x86_64) arch=amd64;; esac
curl -fsS -o "$bin/tf.zip" "https://releases.hashicorp.com/terraform/$TF_VERSION/terraform_${TF_VERSION}_linux_$arch.zip"
echo "$TF_SHA256  $bin/tf.zip" | sha256sum -c - >/dev/null || { echo "::error::terraform download checksum mismatch"; exit 1; }
unzip -q "$bin/tf.zip" -d "$bin"
tf() { "$bin/terraform" -chdir="$DIR" "$@"; }
tf init -input=false -backend-config="bucket=$PROJECT-tfstate" >/dev/null
tf plan -input=false -lock-timeout=5m -var-file="$VARS" -out=desk.plan >/dev/null
tf show -json desk.plan > "$bin/plan.json"

# 3. Guard, then apply or wait. Its report (the changes, the held ones, a held plan's hash) goes to the log and the summary.
say() { cat "$1"; [ -z "${GITHUB_STEP_SUMMARY:-}" ] || cat "$1" >> "$GITHUB_STEP_SUMMARY"; }
set +e
python3 ops/gcp/tf_guard.py --root "$ROOT" "$bin/plan.json" > "$bin/guard.md"
verdict=$?
set -e
say "$bin/guard.md"

# A held plan with a typed approval: the guard decides (tf_guard.py --approve) with the seed only this identity and the
# owner's authenticator hold (Secret Manager, never a GitHub secret a branch workflow could read). 0: apply the plan
# that was hashed; 3: the dispatch names another plan, this one stays held; anything else: refused.
approved_remotely() {
  local rc
  INFRA_APPROVAL_TOTP=$(gcp -f "https://secretmanager.googleapis.com/v1/projects/$PROJECT/secrets/$TOTP_SECRET/versions/latest:access" \
    | jq -r '.payload.data // empty' | base64 -d 2>/dev/null) || INFRA_APPROVAL_TOTP=""
  if [ -n "$INFRA_APPROVAL_TOTP" ]; then echo "::add-mask::$INFRA_APPROVAL_TOTP"; fi
  export APPROVE_PLAN_SHA256 APPROVE_CODE INFRA_APPROVAL_TOTP
  set +e
  python3 ops/gcp/tf_guard.py --root "$ROOT" --approve "$bin/plan.json" > "$bin/approval.md"
  rc=$?
  set -e
  unset INFRA_APPROVAL_TOTP
  say "$bin/approval.md"
  return "$rc"
}
TOTP_SECRET=desk-infra-approval-totp
remote=3
if [ "$MODE/$verdict" = auto/3 ]; then
  case "$ASKED" in
    yes) approved_remotely && remote=0 || remote=$?;;
    bad) remote=4
         echo "the remote approval is malformed or not for this root (a 64-character lowercase hash and a six-digit code, global, prod or legacy only)";;
  esac
fi
case "$MODE/$verdict/$remote" in
  auto/0/*|approved/0/*|approved/3/*|auto/3/0)
    tf apply -input=false -lock-timeout=5m desk.plan
    echo "needs_approval=false" >> "$OUT";;
  auto/3/3)
    echo "needs_approval=true" >> "$OUT"
    echo "::notice::the $ROOT plan needs the owner (ops/gcp/tf_guard.py --root $ROOT): nothing applied";;
  auto/3/*) echo "::error::the remote approval of the $ROOT plan was refused: nothing applied"; exit 1;;
  *) echo "::error::tf_guard could not read the plan ($verdict): nothing applied"; exit 1;;
esac
