provider "google" {
  project = var.project_id
  region  = var.region
  # The billing budget API (budget.tf) bills the quota to a project when called with user credentials.
  user_project_override = true
  billing_project       = var.project_id
  # Every resource here was imported (reorg T3a). An import leaves `goog-terraform-provisioned` out of terraform_labels,
  # so with the attribution label on, each labelled resource would plan an update to add a label GCP already holds.
  add_terraform_attribution_label = false
}
