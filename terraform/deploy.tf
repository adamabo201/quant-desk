# What `desk-deployer` (global/deploy.tf, keyless deploy from main, ADR 0031) may do to the production VM; these move
# with the VM to the prod root in reorg T4. The deployer's email and the custom role's id are literals: both live in
# the global root.
locals {
  deployer       = "serviceAccount:desk-deployer@${var.project_id}.iam.gserviceaccount.com"
  deploy_vm_role = "projects/${var.project_id}/roles/deskDeployVm" # global/deploy.tf google_project_iam_custom_role.deploy_vm
}

# Starting a build that runs as the default Compute account, and changing a VM that runs as desk-prod, both need
# permission to act as those accounts.
resource "google_service_account_iam_member" "deployer_acts_as" {
  for_each           = toset([google_service_account.prod.name, "projects/${var.project_id}/serviceAccounts/${data.google_project.this.number}-compute@developer.gserviceaccount.com"])
  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = local.deployer
}

# Read desk-prod, set its metadata and read the zone operation (global/deploy.tf `deploy_vm`), on this VM alone.
resource "google_compute_instance_iam_member" "deployer_vm_metadata" {
  zone          = local.prod_zone
  instance_name = google_compute_instance.prod.name
  role          = local.deploy_vm_role
  member        = local.deployer
}
