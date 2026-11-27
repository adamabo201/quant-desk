#!/usr/bin/env bash
# Apply the repository settings the workflow relies on (docs/process/github.md "GitHub features"). Idempotent.
# Needs repo admin. Usage: ops/github/settings.sh [--check]   (--check only prints the current state)
set -euo pipefail
repo=$(gh repo view --json nameWithOwner -q .nameWithOwner)

check() {
  gh api "repos/$repo" -q '{merge_commit: .allow_merge_commit, squash: .allow_squash_merge, rebase: .allow_rebase_merge,
    auto_merge: .allow_auto_merge, delete_branch_on_merge, discussions: .has_discussions, wiki: .has_wiki,
    security_and_analysis}'
  echo "dependabot alerts: $(gh api "repos/$repo/vulnerability-alerts" >/dev/null 2>&1 && echo enabled || echo disabled)"
  echo "environments: $(gh api "repos/$repo/environments" -q '[.environments[].name] | join(", ")')"
  echo "INFRA_APPROVAL_READY: $(gh variable get INFRA_APPROVAL_READY 2>/dev/null || echo unset)"
}
if [ "${1:-}" = "--check" ]; then check; exit 0; fi

# Merge commits only (release notes and the review gate read merge history), merged head branches retired,
# auto-merge on (a PR set to auto-merge lands when its required checks pass; needs the rulesets, or it would
# merge at once), no discussions or wiki (issues and docs/ are the record).
gh api -X PATCH "repos/$repo" -F allow_merge_commit=true -F allow_squash_merge=false -F allow_rebase_merge=false \
  -F allow_auto_merge=true -F delete_branch_on_merge=true -F has_discussions=false -F has_wiki=false \
  -f merge_commit_title=PR_TITLE -f merge_commit_message=PR_BODY >/dev/null && echo "repo settings applied"

# Dependabot alerts (this also turns on the dependency graph) and Dependabot security updates.
gh api -X PUT "repos/$repo/vulnerability-alerts" >/dev/null && echo "dependabot alerts + dependency graph on"
gh api -X PUT "repos/$repo/automated-security-fixes" >/dev/null && echo "dependabot security updates on"

# The `production` environment for .github/workflows/deploy.yml (its deploy job is the deployment record): no
# required reviewers, main only.
printf '%s' '{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}' \
  | gh api -X PUT "repos/$repo/environments/production" --input - >/dev/null
gh api "repos/$repo/environments/production/deployment-branch-policies" -q '.branch_policies[].name' | grep -qx main \
  || gh api -X POST "repos/$repo/environments/production/deployment-branch-policies" -f name=main -f type=branch >/dev/null
echo "environment production (main only, no reviewers)"

# GitHub refuses a required reviewer on `infra-approval` for this repo (HTTP 422, #2563), so infra.yml's approval
# jobs stay off: a held terraform plan never applies in CI and the reviewer applies it locally.
gh variable set INFRA_APPROVAL_READY --body false && echo "INFRA_APPROVAL_READY=false"

# Secret scanning, push protection and CodeQL need the paid GitHub Secret Protection / Code Security add-ons on a
# private repo; try them and report instead of failing.
for f in secret_scanning secret_scanning_push_protection; do
  if printf '{"security_and_analysis": {"%s": {"status": "enabled"}}}' "$f" \
     | gh api -X PATCH "repos/$repo" --input - >/dev/null 2>&1; then echo "$f on"; else echo "$f: not available (needs GitHub Secret Protection)"; fi
done
gh api "repos/$repo/code-scanning/default-setup" >/dev/null 2>&1 && echo "code scanning available" \
  || echo "CodeQL code scanning: not available (needs GitHub Code Security)"
check
