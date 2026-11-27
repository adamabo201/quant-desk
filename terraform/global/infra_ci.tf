# Infrastructure applies itself after a release (owner, 2026-10-30): a push to main that changes terraform/ runs
# .github/workflows/infra.yml, which plans each root with its own tfvars and applies what ops/gcp/tf_guard.py lets
# through alone. This root applies only a plan with no changes; any other waits for the owner's click on the GitHub
# environment `infra-approval` (required reviewer: the owner; docs/operations/ops.md).
#
# `desk-terraform` is the identity that applies. Only the infra.yml workflow on this repository's main branch can act
# as it: the pool already admits main only (deploy.tf), and the binding below names the workflow file. Created once by
# the owner's own apply (the identity cannot create itself): docs/operations/gcp.md.
#
# Its project roles are in no state (the flat root forgot them in #2233, ../global_moved.tf), so it cannot edit its
# own grants (plan .claude/plans/2026-11-11-iam-least-privilege.md step 2): ops/gcp/terraform_identity.sh holds them
# and only the owner runs it. Named roles replace roles/editor, iam.roleViewer replaces roleAdmin, and projectIamAdmin
# carries a condition that lets it grant only the roles terraform grants to other accounts at project level (never
# owner or editor).

resource "google_service_account" "terraform" {
  account_id   = "desk-terraform"
  display_name = "Applies terraform/ after a release (GitHub Actions infra.yml)"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account_iam_member" "terraform_wif" {
  service_account_id = google_service_account.terraform.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.workflow_ref/${var.github_repo}/.github/workflows/infra.yml@refs/heads/main"
}

# budget.tf's budget lives on the billing account, outside the project.
resource "google_billing_account_iam_member" "terraform_budget" {
  count              = var.billing_account == "" ? 0 : 1
  billing_account_id = var.billing_account
  role               = "roles/billing.costsManager"
  member             = "serviceAccount:${google_service_account.terraform.email}"
}

# The seed of the owner's remote approval of a held plan (#3250, docs/operations/infra-approval.md): the container
# only. The owner adds the value by hand; it is shared with his authenticator app and nothing else. Only desk-terraform
# (so only infra.yml on main) reads it; no GitHub secret holds it, so no branch workflow can.
resource "google_secret_manager_secret" "infra_approval_totp" {
  secret_id = "desk-infra-approval-totp"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "infra_approval_totp_read" {
  secret_id = google_secret_manager_secret.infra_approval_totp.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.terraform.email}"
}
