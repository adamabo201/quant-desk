# The project APIs every root's resources need (global applies first). disable_on_destroy = false: dropping one from the list stops managing
# it and never turns it off under a running service.
locals {
  apis = [
    "aiplatform.googleapis.com", # Vertex AI: the routine jobs' Gemini calls when AI Studio's free tier answers 429
    "artifactregistry.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudbilling.googleapis.com", # the billing account's IAM (infra_ci.tf: desk-terraform manages the budget)
    "cloudbuild.googleapis.com",
    "cloudresourcemanager.googleapis.com", # read by data.google_project (budget.tf): enable it first, see the doc
    "compute.googleapis.com",
    "iap.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "monitoring.googleapis.com",
    "sts.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
    # Used and enabled before they were declared (inventory 2026-11-14, API table):
    "cloudasset.googleapis.com",   # the inventory's re-run (Cloud Asset Inventory search)
    "logging.googleapis.com",      # the VM's and builds' logs; the log-based metrics (monitoring.tf)
    "oslogin.googleapis.com",      # IAP SSH logs in with OS Login (../prod_vm.tf enable-oslogin)
    "pubsub.googleapis.com",       # the alerts topic and subscription (monitoring.tf)
    "recommender.googleapis.com",  # the IAM recommender (ops/gcp/terraform_identity.py's role evidence)
    "serviceusage.googleapis.com", # this resource itself
  ]
}

resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}
