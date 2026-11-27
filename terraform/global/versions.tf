# The terraform version, the provider pins and the state backend of the global root: the project-wide resources
# (APIs, registry, identities, every project IAM binding, budget, monitoring, network). Empty until reorg phase T3a
# imports them (.claude/plans/2026-11-11-repo-organization-terraform.md). .terraform.lock.hcl holds the flat root's
# provider hashes for linux_amd64, linux_arm64 and windows_amd64.

terraform {
  required_version = "~> 1.16"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
  # The flat root's state bucket, `<project_id>-tfstate`, under this root's own prefix, so no state collides
  # (`terraform init -backend-config="bucket=<project_id>-tfstate"`; docs/operations/gcp.md).
  backend "gcs" {
    prefix = "global"
  }
}
