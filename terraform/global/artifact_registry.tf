# The desk image (root Dockerfile) that production runs; ops/gcp/cd.sh builds and pushes it. The
# `description` below still names Railway: rewording it is an in-place update, left for a phase that may plan one.
# The other roots read the repository through a data source (`data.google_artifact_registry_repository.desk`).

resource "google_artifact_registry_repository" "desk" {
  location      = var.region
  repository_id = "desk"
  format        = "DOCKER"
  description   = "The desk image (root Dockerfile), the same one Railway builds."

  # A `desk:<sha12>` tag never moves once pushed (#2537): ops/gcp/cd.sh reads a kept tag's digest instead of building
  # again, and with DEPLOY_BY_DIGEST the VM runs that digest, so a re-pushed tag must fail, not replace the image.
  docker_config {
    immutable_tags = true
  }

  # 0.5 GB is free; one image is about 0.3 GB. Keep the five newest, delete the rest.
  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "keep-5"
    action = "KEEP"
    most_recent_versions {
      keep_count = 5
    }
  }
  cleanup_policies {
    id     = "delete-rest"
    action = "DELETE"
    condition {
      tag_state = "ANY"
    }
  }

  depends_on = [google_project_service.apis]
}
