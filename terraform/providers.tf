provider "google" {
  project = var.project_id
  region  = var.region
  # The billing budget API bills the quota to a project when called with user credentials.
  user_project_override = true
  billing_project       = var.project_id
}
