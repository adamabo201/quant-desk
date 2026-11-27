variable "project_id" {
  description = "The GCP project the desk runs in."
  type        = string
}

variable "region" {
  description = "Region for this root's regional resources. us-central1 is in Cloud Run's and Cloud Storage's free tiers."
  type        = string
  default     = "us-central1"
}
