# The shared env secrets, read by the production VM (../prod_vm.tf).
resource "google_secret_manager_secret" "env" {
  for_each  = toset(var.secret_env)
  secret_id = each.value
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

# Project IAM for identities other roots own: only this root (the owner-approved global writer) edits project IAM
# (reorg plan amendment 2). Each member is the account's literal email, never a data source: global applies first,
# and on a fresh project the account would not exist yet for a data source to read.
locals {
  sa_prod = "serviceAccount:desk-prod@${var.project_id}.iam.gserviceaccount.com"
}

# The production VM (desk-prod, ../prod_vm.tf): its logs, metrics and the routine jobs' Vertex AI calls. Its Pub/Sub
# pull is monitoring.tf's `alerts_subscriber`.
resource "google_project_iam_member" "prod_ops" {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter", "roles/aiplatform.user"])
  project  = var.project_id
  role     = each.value
  member   = local.sa_prod
}
