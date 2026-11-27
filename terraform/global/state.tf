# The state bucket every root's backend uses (`<project_id>-tfstate`, one prefix per root). The owner made it with
# gcloud during the GCP trial (ADR 0030), before any state existed to hold it; reorg T3a imported it as it is.
# Versioning keeps every earlier state object (the rollback of a state move restores a generation), and soft delete
# keeps a deleted one 7 more days. Never destroyed by terraform: losing it loses every root's state.
resource "google_storage_bucket" "tfstate" {
  name                        = "${var.project_id}-tfstate"
  location                    = upper(var.region)
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  versioning {
    enabled = true
  }
  soft_delete_policy {
    retention_duration_seconds = 604800
  }

  lifecycle {
    prevent_destroy = true
  }
}
