# Deploy from main (ADR 0031), keyless: GitHub Actions' OIDC token for .github/workflows/deploy.yml on main is
# exchanged for a short-lived token of `desk-deployer` (Workload Identity Federation). No key exists to leak or rotate,
# and no other workflow can act as it (#2513 added the pinned member and the metadata-only VM role, #2542 removed the
# repository-wide member and roles/compute.instanceAdmin.v1).
# `desk-deployer` may only: upload a build's source, start and read Cloud Builds (run as the default Compute account,
# terraform/global/cloud_build.tf), read the desk registry's tags, and change the production VM's metadata (a new desk-image
# restarts the desk).
# The workflow is .github/workflows/deploy.yml; the steps are ops/gcp/cd.sh.

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub OIDC"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
    # The workflow file a job runs (`<repo>/.github/workflows/<f>.yml@refs/heads/main`): only infra.yml may act as
    # desk-terraform (terraform/infra_ci.tf).
    "attribute.workflow_ref" = "assertion.job_workflow_ref"
  }
  # Only this repository's main branch can get a token at all.
  attribute_condition = "assertion.repository == '${var.github_repo}' && assertion.ref == 'refs/heads/main'"
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "deployer" {
  account_id   = "desk-deployer"
  display_name = "Deploys main to the production VM (GitHub Actions)"
  depends_on   = [google_project_service.apis]
}

# Only .github/workflows/deploy.yml on main may act as desk-deployer (plan .claude/plans/2026-11-11-iam-least-privilege.md
# step 1, the pattern terraform_wif uses).
resource "google_service_account_iam_member" "deployer_wif_deploy" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.workflow_ref/${var.github_repo}/.github/workflows/deploy.yml@refs/heads/main"
}

resource "google_project_iam_member" "deployer" {
  for_each = toset(["roles/cloudbuild.builds.editor", "roles/serviceusage.serviceUsageConsumer"])
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.deployer.email}"
}

resource "google_storage_bucket_iam_member" "deployer_source" {
  bucket = local.build_bucket
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.deployer.email}"
}

# ops/gcp/cd.sh reads a tag's digest (desk:<sha12> -> sha256:...) to set the VM by digest and to skip the build of a
# commit the registry already holds: read-only, on the desk repository alone.
resource "google_artifact_registry_repository_iam_member" "deployer_reads_tags" {
  project    = var.project_id
  location   = google_artifact_registry_repository.desk.location
  repository = google_artifact_registry_repository.desk.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.deployer.email}"
}

# What ops/gcp/cd.sh does to the VM, and nothing else: read it, set its metadata, and read the zone operation that sets
# it; not stop, delete, SSH or set the VM's IAM policy, which roles/compute.instanceAdmin.v1 allowed until #2542. The
# deployer keeps roles/iam.serviceAccountUser on desk-prod (../deploy.tf `deployer_acts_as`, with the VM-level binding
# `deployer_vm_metadata`, the prod root from T4): Google asks for actAs to change a VM that runs as a service account.
resource "google_project_iam_custom_role" "deploy_vm" {
  role_id     = "deskDeployVm"
  title       = "Desk deploy: set the production VM's metadata"
  description = "ops/gcp/cd.sh: read desk-prod, set its desk-image metadata, read the operation (terraform/deploy.tf)."
  permissions = ["compute.instances.get", "compute.instances.setMetadata", "compute.zoneOperations.get"]
}

output "deploy_identity" {
  description = "Non-secret identifiers .github/workflows/deploy.yml uses (ops/gcp/cd.sh)."
  value = {
    provider        = google_iam_workload_identity_pool_provider.github.name
    service_account = google_service_account.deployer.email
  }
}
