variable "project_id" {
  description = "The GCP project the desk runs in."
  type        = string
}

variable "region" {
  description = "Region for this root's regional resources. us-central1 is in Cloud Run's and Cloud Storage's free tiers."
  type        = string
  default     = "us-central1"
}

variable "secret_env" {
  description = <<-EOT
    Names of the shared secret environment variables. Terraform creates an empty Secret Manager secret per name;
    the production VM reads them (version `latest`). The owner adds every value with
    `gcloud secrets versions add NAME --data-file=-`; no value ever passes through this repo or the Terraform state.
  EOT
  type        = list(string)
  default     = []
}

variable "billing_account" {
  description = "Billing account id (XXXXXX-XXXXXX-XXXXXX) for the budget alert. Empty: no budget is created."
  type        = string
  default     = ""
}

variable "monthly_budget" {
  description = "Monthly budget in the billing account's own currency (75 for USD; the equivalent in another billing currency); alerts go to its admins at 25, 50, 90 and 100 percent (actual) and 100 percent (forecast)."
  type        = number
  default     = 75
}

variable "github_repo" {
  description = "owner/name of the repository whose main branch may deploy (Workload Identity Federation)."
  type        = string
  default     = "example-owner/polymarket-research-desk"
}

variable "owner_email" {
  description = "Where the uptime and log alerts e-mail; empty: no e-mail channel and no alert policy that needs it."
  type        = string
  default     = ""
}

variable "prod_domain" {
  description = "Production's own domain (the uptime check's host); empty: no uptime check, SLO or down alert. The production VM reads the same value."
  type        = string
  default     = ""
}
