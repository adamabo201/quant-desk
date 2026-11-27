# The terraform version, the provider pins and the state backend of this root: the desk's GCP resources (production
# VM, its disk, backups and deploy rights; docs/operations/gcp.md, ADR 0031).
# .terraform.lock.hcl holds the provider hashes for linux_amd64, linux_arm64 and windows_amd64, so CI and the owner's
# PC resolve the same build.

terraform {
  required_version = "~> 1.16"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
  # State lives in a versioned bucket, `<project_id>-tfstate`, created once with gcloud (not by this state) during
  # the GCP trial (ADR 0030). Any checkout reaches it with `terraform init -backend-config="bucket=<project_id>-tfstate"`;
  # applies run in infra.yml (docs/operations/gcp.md).
  backend "gcs" {
    prefix = "desk"
  }
}
