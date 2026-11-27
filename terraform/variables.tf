variable "project_id" {
  description = "The GCP project that holds the trial (the $300 free-trial project)."
  type        = string
}

variable "region" {
  description = "Region for the CI runner image path, the backups bucket and the desk registry (production's VM uses prod_region). us-central1 is in Cloud Run's and Cloud Storage's free tiers."
  type        = string
  default     = "us-central1"
}

variable "image_tag" {
  description = "Tag of the desk image in Artifact Registry (ops/gcp_deploy.sh passes the git sha)."
  type        = string
  default     = "latest"
}

variable "secret_env" {
  description = <<-EOT
    Names of the shared secret environment variables the production VM reads (version `latest`); the global root
    creates the secrets (global/iam.tf).
  EOT
  type        = list(string)
  default     = []
}

# ---------------------------------------------------------------- production VM (ADR 0031, terraform/prod_vm.tf)

variable "prod_live" {
  description = <<-EOT
    false: the production VM runs in staging mode (STAGING=1, the staging secret set, routines and backups off), for
    burn-in beside Railway. true, at cutover only: no STAGING, the production secrets, routines on. Owner's switch.
  EOT
  type        = bool
  default     = false
}

variable "prod_secret_env" {
  description = "Secrets production needs on top of secret_env (the Alpaca account keys, demo venues, tokens). Names only; values via ops/gcp_secrets_from_railway.py."
  type        = list(string)
  default     = []
}

variable "prod_env" {
  description = "Plain production settings on top of the defaults in prod_vm.tf (non-secret switches)."
  type        = map(string)
  default     = {}
}

variable "prod_machine_type" {
  description = "e2-small: 2 vCPU (shared) and 2 GB; production peaks near 1 GB (ADR 0024)."
  type        = string
  default     = "e2-small"
}

variable "prod_disk_gb" {
  description = "The data disk; the Railway volume held 0.67 GB (ADR 0024)."
  type        = number
  default     = 20
}

variable "prod_restore" {
  description = "One-time restore onto the production disk before the desk starts: a lab.core.backup daily's date (YYYY-MM-DD) or \"latest\"; empty: none. Runs once per value (prod_vm.cloud-init.yaml)."
  type        = string
  default     = ""
}

variable "prod_domain" {
  description = "Production's own domain behind Cloudflare's proxy (e.g. example.com); empty: desk.<ip>.sslip.io. With a domain, ports 80/443 accept Cloudflare's addresses only (cloudflare_ipv4)."
  type        = string
  default     = ""
}

variable "cloudflare_ipv4" {
  description = "Cloudflare's published IPv4 ranges (https://www.cloudflare.com/ips-v4/), the only sources allowed to reach a proxied production."
  type        = list(string)
  default = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18",
    "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
  ]
}

variable "prod_region" {
  description = <<-EOT
    Production's region: europe-west4, where Railway ran. Bybit's demo API answers "blocked from your country" to US
    addresses (and OKX and Binance restrict the US too), so production must not run in a US region (2026-10-30).
  EOT
  type        = string
  default     = "europe-west4"
}

variable "prod_data_snapshot" {
  description = "Snapshot the production data disk is created from (the move to prod_region); empty: a new blank disk."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------- the restore fence and checks (prod_vm.cloud-init.yaml)

variable "prod_fence" {
  description = "The owner's restore-fence command (docs/operations/ops.md Restore), run once per value before the desk starts, output on the serial console: \"status\", \"reconcile\" (read-only) or \"clear:<owner>:<reason>\". Clearing is the owner's decision only."
  type        = string
  default     = ""
}

variable "prod_inspect" {
  description = "A read-only check run once per value before the desk starts, output on the serial console: \"crypto:<label>\" reads the crypto venue's positions and orders against the journal (prod_vm.cloud-init.yaml crypto_check.py)."
  type        = string
  default     = ""
}
