# Nightly backups (lab/core/backup.py, docs/operations/ops.md "Backups") go to their own bucket through the GCS JSON API with the
# VM's own token (GCSTarget, BACKUP_GCS_BUCKET set in prod_vm.tf): no key. The organisation forbids service-account
# keys, HMAC included (constraints/iam.disableServiceAccountKeyCreation; the first apply failed on it, 2026-11-01).
#
# Retention, 30 days at the lowest price: lab/core/backup.py keeps the newest 14 dailies (KEEP) and deletes older ones.
# Versioning turns those deletes (and any overwrite) into noncurrent versions, which the lifecycle rule removes 16
# days later: 14 + 16 = 30 days of dailies, and an archive deleted or overwritten by mistake stays recoverable
# for 16 days. Soft delete (7 days) covers what versioning does not: a noncurrent version or the bucket's contents
# deleted for good, by the lifecycle rule, a mistake or a stolen credential, stays recoverable for a week
# (`gcloud storage restore`). It bills each deleted byte 7 more days: about 0.3 GB a day (one daily, 24 hourlies,
# measured 2026-11-13), so about 2.3 GB held, about $0.05 a month (#2539). STANDARD class: an archive is tens of MB, so 30 of them cost cents a month, and Nearline's 30-day
# minimum would bill early deletes on the app's 14-day prune. In var.region (us-central1), not the VM's
# europe-west4: one regional outage cannot take both the disk (and its snapshots' source) and the archives.
resource "google_storage_bucket" "backups" {
  name                        = "${var.project_id}-desk-backups"
  location                    = upper(var.region)
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }
  soft_delete_policy {
    retention_duration_seconds = 604800 # 7 days, GCS's default and its minimum above 0
  }
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 16
      with_state                 = "ARCHIVED"
    }
    action {
      type = "Delete"
    }
  }
}

# desk-prod lists, reads, writes and deletes (the 14-day prune) objects in this bucket only.
resource "google_storage_bucket_iam_member" "prod_backups" {
  bucket = google_storage_bucket.backups.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.prod.email}"
}

output "backup_bucket" {
  description = "BACKUP_BUCKET for production (docs/operations/ops.md, Backups)."
  value       = google_storage_bucket.backups.name
}
