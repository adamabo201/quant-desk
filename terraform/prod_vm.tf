# Production (ADR 0031): one Compute Engine VM running the desk image, exactly the process Railway runs, with its
# data on a persistent disk (SQLite needs a real disk) and Caddy in front for automatic HTTPS. Container-Optimized OS:
# no packages to patch, Google updates it. cloud-init (prod_vm.cloud-init.yaml) mounts the disk and runs its systemd
# units; secrets come from Secret Manager at each start and never touch the disk.
#
# Staging mode first (`prod_live = false`): STAGING=1, the staging secret set, routines off. Cutover sets
# prod_live = true: no STAGING, the full production secret set, routines on (docs/operations/gcp.md).

variable "prod_zone" {
  description = "Production's zone inside prod_region; empty: <prod_region>-a. Moving it recreates the VM and its data disk (docs/operations/backup-restore.md, Zone or disk loss)."
  type        = string
  default     = ""
}

locals {
  prod_zone = var.prod_zone != "" ? var.prod_zone : "${var.prod_region}-a"
  prod_ip   = google_compute_address.prod.address
  prod_host = var.prod_domain != "" ? var.prod_domain : "desk.${replace(google_compute_address.prod.address, ".", "-")}.sslip.io"
  # Behind Cloudflare's proxy only Cloudflare reaches the VM, and Caddy trusts its X-Forwarded-For.
  prod_proxies = var.prod_domain != "" ? var.cloudflare_ipv4 : []
  prod_origin  = "https://${local.prod_host}"
  # What the container gets: the plain env and the secret names. Live adds the production-only secrets.
  prod_secrets = var.prod_live ? concat(var.secret_env, var.prod_secret_env) : var.secret_env
  prod_env = merge(
    {
      DESK_DATA_DIR    = "/app/outputs/trading-desk/data"
      LAB_VENUES_DIR   = "/app/outputs/trading-desk/data/venues"
      DESK_AUTH_ORIGIN = local.prod_origin
      LAB_ROUTINE_JOBS = var.prod_live ? "1" : "0"
    },
    # The routine jobs call Gemini on AI Studio's free tier first; on its 429 they go once to Vertex AI in this project
    # with the VM's own token (ops/jobs/common.py), billed to the GCP credit. No key (2026-11-01, tools review).
    var.prod_live ? { LAB_LLM_VERTEX_PROJECT = var.project_id } : {},
    # Nightly backups to the GCS bucket with the VM's token, no key (backups.tf); it takes precedence over BACKUP_*.
    var.prod_live ? { BACKUP_GCS_BUCKET = google_storage_bucket.backups.name } : {},
    # The desk-liq container records the liquidation feeds and holds their lock (#3374); the trader only reads its
    # heartbeat and never tries for the lock (#3407).
    var.prod_live ? { LIQ_RECORD = "status" } : {},
    # The desk-kbooks container records the Kalshi order books (#3498); the trader only reads its heartbeat.
    var.prod_live ? { KALSHI_BOOKS = "status" } : {},
    var.prod_live ? {} : { STAGING = "1", LAB_BACKUP = "0" },
    var.prod_env,
  )
}

resource "google_compute_address" "prod" {
  name   = "desk-prod"
  region = var.prod_region
}

resource "google_compute_disk" "prod_data" {
  name     = "desk-prod-data"
  zone     = local.prod_zone
  type     = "pd-balanced"
  size     = var.prod_disk_gb
  snapshot = var.prod_data_snapshot != "" ? var.prod_data_snapshot : null

  lifecycle {
    prevent_destroy = true # the desk's whole state: a destroy must be a deliberate edit of this line
  }
}

resource "google_compute_resource_policy" "prod_snapshots" {
  name   = "desk-prod-daily"
  region = var.prod_region
  snapshot_schedule_policy {
    schedule {
      daily_schedule {
        days_in_cycle = 1
        start_time    = "04:00" # UTC, before the US session; Railway's own backup runs from 06:30
      }
    }
    retention_policy {
      max_retention_days    = 14
      on_source_disk_delete = "KEEP_AUTO_SNAPSHOTS"
    }
  }
}

resource "google_compute_disk_resource_policy_attachment" "prod_snapshots" {
  name = google_compute_resource_policy.prod_snapshots.name
  disk = google_compute_disk.prod_data.name
  zone = local.prod_zone
}

resource "google_service_account" "prod" {
  account_id   = "desk-prod"
  display_name = "Desk production VM"
}

resource "google_secret_manager_secret_iam_member" "prod" {
  for_each  = toset(local.prod_secrets)
  secret_id = "projects/${var.project_id}/secrets/${each.value}"
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.prod.email}"
  # The shared secrets (secret_env) are the global root's, which applies first.
  depends_on = [google_secret_manager_secret.prod_env]
}

resource "google_artifact_registry_repository_iam_member" "prod_pull" {
  location   = data.google_artifact_registry_repository.desk.location
  repository = data.google_artifact_registry_repository.desk.repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.prod.email}"
}

# desk-prod's project bindings (logs, metrics, Vertex AI, the alerts pull) are project IAM: global/iam.tf and
# global/monitoring.tf hold them (reorg plan amendment 2).

resource "google_secret_manager_secret" "prod_env" {
  for_each  = toset(var.prod_secret_env)
  secret_id = each.value
  replication {
    auto {}
  }
}

# The owner created DESK_INGEST_TOKEN and its value by hand on 2026-11-13 (#2478): adopt the secret, never recreate it.
import {
  to = google_secret_manager_secret.prod_env["DESK_INGEST_TOKEN"]
  id = "projects/${var.project_id}/secrets/DESK_INGEST_TOKEN"
}

# ANTHROPIC_API_KEY was created with its value by hand on 2026-11-21 at the owner's request: adopt it, never recreate it.
import {
  to = google_secret_manager_secret.prod_env["ANTHROPIC_API_KEY"]
  id = "projects/${var.project_id}/secrets/ANTHROPIC_API_KEY"
}

# The owner created the market-data account's pair with its values by hand on 2026-11-23 (#2987): adopt, never recreate.
import {
  for_each = toset(["ALPACA_DATA_KEY", "ALPACA_DATA_SECRET"])
  to       = google_secret_manager_secret.prod_env[each.value]
  id       = "projects/${var.project_id}/secrets/${each.value}"
}

# Authenticated Origin Pulls. The firewall below admits Cloudflare's addresses, which any Cloudflare customer's proxy
# shares; with this on, Caddy (prod_vm.cloud-init.yaml run-caddy.sh) also requires a client certificate signed by
# origin-pull-ca.crt. That file is Cloudflare's global origin-pull CA, vendored from
# https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem on 2026-11-13 (sha256
# c14fed0ce5210db0719fea11d1f10b33750dc17d609aeaf47c75e9eff0d7b843, valid to 2029-11-01; ops/tests/test_prod_vm_start.py
# checks it). Cloudflare shares that certificate across all its accounts, so it proves "Cloudflare", not "this zone";
# replacing the file with the owner's own zone-level CA closes the rest (#2520). Order: turn AOP on in Cloudflare
# first, then this; the reverse takes the site down. Off fast: `gcloud compute instances remove-metadata desk-prod
# --keys desk-origin-ca` (desk-watch restarts caddy without it), then set the variable back.
variable "prod_origin_pull" {
  description = "Require Cloudflare's Authenticated Origin Pull certificate on 443 (origin-pull-ca.crt). Turn AOP on in Cloudflare first."
  type        = bool
  default     = false
}

resource "google_compute_firewall" "prod_web" {
  name          = "desk-prod-web"
  network       = "default"
  direction     = "INGRESS"
  source_ranges = var.prod_domain != "" ? var.cloudflare_ipv4 : ["0.0.0.0/0"]
  target_tags   = ["desk-prod"]
  allow {
    protocol = "tcp"
    ports    = ["80", "443"] # 80 only for the HTTPS certificate challenge and the redirect
  }
}

resource "google_compute_firewall" "prod_ssh_iap" {
  name          = "desk-prod-ssh-iap"
  network       = "default"
  direction     = "INGRESS"
  source_ranges = ["35.235.240.0/20"] # Identity-Aware Proxy only: `gcloud compute ssh --tunnel-through-iap`
  target_tags   = ["desk-prod"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}

resource "google_compute_instance" "prod" {
  name                      = "desk-prod"
  zone                      = local.prod_zone
  machine_type              = var.prod_machine_type
  tags                      = ["desk-prod"]
  allow_stopping_for_update = true
  deletion_protection       = true

  boot_disk {
    initialize_params {
      image = "cos-cloud/cos-stable"
      size  = 10
      type  = "pd-balanced"
    }
  }

  attached_disk {
    source      = google_compute_disk.prod_data.id
    device_name = "desk-data"
  }

  network_interface {
    network = "default"
    access_config {
      nat_ip = google_compute_address.prod.address
    }
  }

  service_account {
    email  = google_service_account.prod.email
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  metadata = merge({
    user-data              = file("${path.module}/prod_vm.cloud-init.yaml")
    google-logging-enabled = "true"
    enable-oslogin         = "TRUE"
    # Read by the desk unit at every start; a change here restarts the desk within seconds (desk-watch).
    desk-image   = local.image
    desk-host    = local.prod_host
    desk-secrets = join(",", local.prod_secrets)
    desk-env     = join("\n", [for k, v in local.prod_env : "${k}=${v}"])
    desk-restore = var.prod_restore
    desk-fence   = var.prod_fence
    desk-inspect = var.prod_inspect
    desk-proxies = join(" ", local.prod_proxies)
    },
    # Caddy accepts on 443 only TLS clients that present a certificate this CA signed (prod_origin_pull); no key: off.
    var.prod_origin_pull ? { desk-origin-ca = file("${path.module}/origin-pull-ca.crt") } : {},
  )

  # Deploys set desk-image (ops/gcp/cd.sh, from main); Terraform sets it only when it creates the VM, so an apply
  # never rolls a deploy back. desk-nonce is the owner's restart button (docs/operations/kill-switches.md): no apply
  # removes it, since a removal would restart the desk again.
  # desk-liq-nonce is the recorder's (prod_vm.cloud-init.yaml run-liq.sh, #3374): a removal would restart it mid-hour;
  # desk-kbooks-nonce the Kalshi book recorder's (run-kbooks.sh, #3498), the same.
  lifecycle {
    ignore_changes = [metadata["desk-image"], metadata["desk-nonce"], metadata["desk-liq-nonce"], metadata["desk-kbooks-nonce"]]
  }

  depends_on = [
    google_secret_manager_secret_iam_member.prod,
    google_artifact_registry_repository_iam_member.prod_pull,
  ]
}
