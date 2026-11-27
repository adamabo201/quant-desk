# What this root reads from resources the global root owns (reorg T3a): data sources read live GCP with this root's
# own rights, never another root's state (plan default 1).

data "google_project" "this" {
  project_id = var.project_id
}

data "google_artifact_registry_repository" "desk" {
  location      = var.region
  repository_id = "desk"
}

# The desk image (root Dockerfile) production runs; ops/gcp/cd.sh builds and pushes it.
locals {
  image = "${var.region}-docker.pkg.dev/${var.project_id}/${data.google_artifact_registry_repository.desk.repository_id}/desk:${var.image_tag}"
}
