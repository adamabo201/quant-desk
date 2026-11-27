# `registry`, `infra_identity`, `deploy_identity` and the shared secrets moved to the global root's outputs (reorg T3a).
output "image" {
  description = "The image production runs."
  value       = local.image
}

output "secrets_to_fill" {
  description = "Production's own Secret Manager secrets that need a value from the owner (the shared ones: the global root's output)."
  value       = [for s in google_secret_manager_secret.prod_env : s.secret_id]
}

output "prod_url" {
  description = "Production (ADR 0031): the VM behind Caddy's automatic HTTPS."
  value       = local.prod_origin
}

output "prod_ip" {
  value = local.prod_ip
}

output "prod_mode" {
  value = var.prod_live ? "LIVE (paper trading)" : "staging (STAGING=1, no orders)"
}
