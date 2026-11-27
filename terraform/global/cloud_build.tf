# Cloud Build runs `gcloud builds submit` as the project's default Compute Engine service account, which new
# projects no longer give broad rights. It gets exactly what one image build needs: the uploaded source in the
# `<project>_cloudbuild` bucket, a push to the `desk` repository and its build log.
# gcloud made that bucket on the first `builds submit`; terraform adopted it (plan
# .claude/plans/2026-11-11-vm-memory-alert-and-cleanup.md step 4) and this root imported it in reorg T3a (imports.tf).
# It holds only `source/`, one tarball per build, which ops/gcp/cd.sh uploads and Cloud Build reads once: after 7 days a
# source is deleted (git holds every commit, and the bucket's soft delete keeps it 7 more days).
locals {
  build_sa     = "serviceAccount:${data.google_project.this.number}-compute@developer.gserviceaccount.com"
  build_bucket = "${var.project_id}_cloudbuild"
}

resource "google_storage_bucket" "cloudbuild" {
  name                        = local.build_bucket
  location                    = "US"
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "inherited"

  soft_delete_policy {
    retention_duration_seconds = 604800
  }

  lifecycle_rule {
    condition {
      age = 7
    }
    action {
      type = "Delete"
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_storage_bucket_iam_member" "build_source" {
  bucket = google_storage_bucket.cloudbuild.name
  role   = "roles/storage.objectUser"
  member = local.build_sa
}

resource "google_artifact_registry_repository_iam_member" "build_push" {
  location   = google_artifact_registry_repository.desk.location
  repository = google_artifact_registry_repository.desk.repository_id
  role       = "roles/artifactregistry.writer"
  member     = local.build_sa
}

resource "google_project_iam_member" "build_logs" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = local.build_sa
}
