# Reorg phase T3a: these resources moved to the global root, which imports them (global/imports.tf). This root forgets
# them without destroying anything; infra.yml applies it after global. T5 deletes this file.

# APIs, registry, budget, network (global/apis.tf, artifact_registry.tf, budget.tf, network.tf)

removed {
  from = google_project_service.apis
  lifecycle { destroy = false }
}

removed {
  from = google_artifact_registry_repository.desk
  lifecycle { destroy = false }
}

removed {
  from = google_billing_budget.desk
  lifecycle { destroy = false }
}

removed {
  from = google_compute_network.default
  lifecycle { destroy = false }
}

# Cloud Build (global/cloud_build.tf)

removed {
  from = google_storage_bucket.cloudbuild
  lifecycle { destroy = false }
}

removed {
  from = google_storage_bucket_iam_member.build_source
  lifecycle { destroy = false }
}

removed {
  from = google_artifact_registry_repository_iam_member.build_push
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.build_logs
  lifecycle { destroy = false }
}

# Deploy and infra identities (global/deploy.tf, global/infra_ci.tf)

removed {
  from = google_iam_workload_identity_pool.github
  lifecycle { destroy = false }
}

removed {
  from = google_iam_workload_identity_pool_provider.github
  lifecycle { destroy = false }
}

removed {
  from = google_service_account.deployer
  lifecycle { destroy = false }
}

removed {
  from = google_service_account_iam_member.deployer_wif_deploy
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.deployer
  lifecycle { destroy = false }
}

removed {
  from = google_storage_bucket_iam_member.deployer_source
  lifecycle { destroy = false }
}

removed {
  from = google_artifact_registry_repository_iam_member.deployer_reads_tags
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_custom_role.deploy_vm
  lifecycle { destroy = false }
}

removed {
  from = google_service_account.terraform
  lifecycle { destroy = false }
}

removed {
  from = google_service_account_iam_member.terraform_wif
  lifecycle { destroy = false }
}

removed {
  from = google_billing_account_iam_member.terraform_budget
  lifecycle { destroy = false }
}

# Shared secrets and every project IAM binding and custom role (global/iam.tf)

removed {
  from = google_secret_manager_secret.env
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.previewer
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.preview_build_logs
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.prod_ops
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.ci_runner_logs
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_custom_role.ci_runner_scale
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.ci_runner_scale
  lifecycle { destroy = false }
}

# Monitoring (global/monitoring.tf)

removed {
  from = google_monitoring_notification_channel.owner
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_notification_channel.alerts_pubsub
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_uptime_check_config.prod
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_custom_service.prod
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_alert_policy.prod_down
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_alert_policy.prod_memory
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_alert_policy.prod_errors
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_alert_policy.scheduler_stalled
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_alert_policy.web_restarted
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_alert_policy.ci_wake_failed
  lifecycle { destroy = false }
}

removed {
  from = google_pubsub_topic.alerts
  lifecycle { destroy = false }
}

removed {
  from = google_pubsub_subscription.alerts_prod
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.alerts_publisher
  lifecycle { destroy = false }
}

removed {
  from = google_project_iam_member.alerts_subscriber
  lifecycle { destroy = false }
}

removed {
  from = google_logging_metric.job_duration
  lifecycle { destroy = false }
}

removed {
  from = google_logging_metric.job_executions
  lifecycle { destroy = false }
}

removed {
  from = google_monitoring_dashboard.desk_health
  lifecycle { destroy = false }
}

# desk-terraform's own project grants, forgotten in #2233 (already out of state): ops/gcp/terraform_identity.sh owns them.
removed {
  from = google_project_iam_member.terraform
  lifecycle { destroy = false }
}
