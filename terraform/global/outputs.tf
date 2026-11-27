output "registry" {
  description = "The desk image registry; the image production runs is the flat root's `image` output (the prod root from T4)."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.desk.repository_id}"
}

output "secrets_to_fill" {
  description = "The shared Secret Manager secrets that need a value from the owner (production's own: the flat root's output of the same name)."
  value       = [for s in google_secret_manager_secret.env : s.secret_id]
}

output "infra_identity" {
  description = "Non-secret identifier .github/workflows/infra.yml uses (ops/gcp/infra.sh)."
  value       = google_service_account.terraform.email
}
