# Reorg phase T3a: the global resources move here from the flat root (state `desk`), which forgets them with `removed`
# blocks (../global_moved.tf), plus the state bucket, which no state held before. infra.yml applies this root before
# the flat root, so a failed import leaves the flat root still managing everything. T5 deletes this file.
# Import ids: the google 6.x provider's documented formats. Monitoring's generated ids (channels, the uptime check,
# alert policies, the dashboard) and the budget's were read from the flat root's state on 2026-11-17.

locals {
  p          = var.project_id
  number     = data.google_project.this.number
  repo_desk  = "projects/${local.p}/locations/${var.region}/repositories/desk"
  pool       = "projects/${local.number}/locations/global/workloadIdentityPools/github"
  sa_deploy  = "desk-deployer@${local.p}.iam.gserviceaccount.com"
  sa_tf      = "desk-terraform@${local.p}.iam.gserviceaccount.com"
  monitoring = "projects/${local.p}"
  budget_id  = "<budget-id>"
}

# ---------------------------------------------------------------- APIs, registry, budget, network, state bucket

import {
  for_each = toset(local.apis)
  to       = google_project_service.apis[each.value]
  id       = "${local.p}/${each.value}"
}

import {
  to = google_artifact_registry_repository.desk
  id = local.repo_desk
}

import {
  to = google_billing_budget.desk[0]
  id = "billingAccounts/${var.billing_account}/budgets/${local.budget_id}"
}

import {
  to = google_compute_network.default
  id = "projects/${local.p}/global/networks/default"
}

import {
  to = google_storage_bucket.tfstate
  id = "${local.p}-tfstate"
}

# ---------------------------------------------------------------- Cloud Build

import {
  to = google_storage_bucket.cloudbuild
  id = local.build_bucket
}

import {
  to = google_storage_bucket_iam_member.build_source
  id = "b/${local.build_bucket} roles/storage.objectUser ${local.build_sa}"
}

import {
  to = google_artifact_registry_repository_iam_member.build_push
  id = "${local.repo_desk} roles/artifactregistry.writer ${local.build_sa}"
}

import {
  to = google_project_iam_member.build_logs
  id = "${local.p} roles/logging.logWriter ${local.build_sa}"
}

# ---------------------------------------------------------------- deploy and infra identities

import {
  to = google_iam_workload_identity_pool.github
  id = "projects/${local.p}/locations/global/workloadIdentityPools/github"
}

import {
  to = google_iam_workload_identity_pool_provider.github
  id = "projects/${local.p}/locations/global/workloadIdentityPools/github/providers/github"
}

import {
  to = google_service_account.deployer
  id = "projects/${local.p}/serviceAccounts/${local.sa_deploy}"
}

import {
  to = google_service_account_iam_member.deployer_wif_deploy
  id = "projects/${local.p}/serviceAccounts/${local.sa_deploy} roles/iam.workloadIdentityUser principalSet://iam.googleapis.com/${local.pool}/attribute.workflow_ref/${var.github_repo}/.github/workflows/deploy.yml@refs/heads/main"
}

import {
  for_each = toset(["roles/cloudbuild.builds.editor", "roles/serviceusage.serviceUsageConsumer"])
  to       = google_project_iam_member.deployer[each.value]
  id       = "${local.p} ${each.value} serviceAccount:${local.sa_deploy}"
}

import {
  to = google_storage_bucket_iam_member.deployer_source
  id = "b/${local.build_bucket} roles/storage.objectUser serviceAccount:${local.sa_deploy}"
}

import {
  to = google_artifact_registry_repository_iam_member.deployer_reads_tags
  id = "${local.repo_desk} roles/artifactregistry.reader serviceAccount:${local.sa_deploy}"
}

import {
  to = google_project_iam_custom_role.deploy_vm
  id = "projects/${local.p}/roles/deskDeployVm"
}

import {
  to = google_service_account.terraform
  id = "projects/${local.p}/serviceAccounts/${local.sa_tf}"
}

import {
  to = google_service_account_iam_member.terraform_wif
  id = "projects/${local.p}/serviceAccounts/${local.sa_tf} roles/iam.workloadIdentityUser principalSet://iam.googleapis.com/${local.pool}/attribute.workflow_ref/${var.github_repo}/.github/workflows/infra.yml@refs/heads/main"
}

import {
  to = google_billing_account_iam_member.terraform_budget[0]
  id = "${var.billing_account} roles/billing.costsManager serviceAccount:${local.sa_tf}"
}

# ---------------------------------------------------------------- shared secrets and project IAM (iam.tf)

import {
  for_each = toset(var.secret_env)
  to       = google_secret_manager_secret.env[each.value]
  id       = "projects/${local.p}/secrets/${each.value}"
}

import {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter", "roles/aiplatform.user"])
  to       = google_project_iam_member.prod_ops[each.value]
  id       = "${local.p} ${each.value} ${local.sa_prod}"
}

# ---------------------------------------------------------------- monitoring

import {
  to = google_monitoring_notification_channel.owner[0]
  id = "${local.monitoring}/notificationChannels/<notification-channel-id>"
}

import {
  to = google_monitoring_notification_channel.alerts_pubsub
  id = "${local.monitoring}/notificationChannels/<notification-channel-id>"
}

import {
  to = google_monitoring_uptime_check_config.prod[0]
  id = "${local.monitoring}/uptimeCheckConfigs/desk-prod-healthz-<uptime-check-id>"
}

import {
  to = google_monitoring_alert_policy.prod_down[0]
  id = "${local.monitoring}/alertPolicies/<alert-policy-id>"
}

import {
  to = google_monitoring_alert_policy.prod_errors[0]
  id = "${local.monitoring}/alertPolicies/<alert-policy-id>"
}

import {
  to = google_monitoring_alert_policy.scheduler_stalled[0]
  id = "${local.monitoring}/alertPolicies/<alert-policy-id>"
}

import {
  to = google_monitoring_alert_policy.web_restarted[0]
  id = "${local.monitoring}/alertPolicies/<alert-policy-id>"
}

import {
  to = google_monitoring_alert_policy.prod_memory
  id = "${local.monitoring}/alertPolicies/<alert-policy-id>"
}

import {
  to = google_monitoring_custom_service.prod[0]
  id = "${local.monitoring}/services/desk-prod"
}

import {
  to = google_pubsub_topic.alerts
  id = "projects/${local.p}/topics/desk-alerts"
}

import {
  to = google_pubsub_subscription.alerts_prod
  id = "projects/${local.p}/subscriptions/desk-alerts-prod"
}

import {
  to = google_project_iam_member.alerts_publisher
  id = "${local.p} roles/pubsub.publisher serviceAccount:service-${local.number}@gcp-sa-monitoring-notification.iam.gserviceaccount.com"
}

import {
  to = google_project_iam_member.alerts_subscriber
  id = "${local.p} roles/pubsub.subscriber ${local.sa_prod}"
}

import {
  to = google_logging_metric.job_duration
  id = "${local.p} desk/job_duration"
}

import {
  to = google_logging_metric.job_executions
  id = "${local.p} desk/job_executions"
}

import {
  to = google_monitoring_dashboard.desk_health
  id = "${local.monitoring}/dashboards/<dashboard-id>"
}
