# Uptime (ADR 0031): Cloud Monitoring checks https://<prod_domain>/healthz from three regions every minute and
# e-mails the owner when it fails from two of them for three minutes (an outage mails within about five minutes).
# 3 regions x 1 check a minute is about 130,000 executions a month, inside the 1 million a project gets free. It
# watches from outside, so it also catches Cloudflare, DNS or certificate failures the desk's own alerts job (inside
# the VM) cannot see. The same check measures ADR 0031's 99.5% availability target (google_monitoring_slo below).

# The owner's phone (Cloud Monitoring mobile app): a mobile channel exists only once the app is signed in on a device,
# so terraform cannot create it; its id goes here (docs/process/controls.md, Production alerts, "On the phone").
variable "owner_mobile_channels" {
  description = "Ids of Cloud Monitoring mobile_app notification channels (projects/<p>/notificationChannels/<n>) the uptime alert also pages."
  type        = list(string)
  default     = []
}

resource "google_monitoring_notification_channel" "owner" {
  count        = var.owner_email == "" ? 0 : 1
  display_name = "Desk owner"
  type         = "email"
  labels = {
    email_address = var.owner_email
  }
  depends_on = [google_project_service.apis]
}

resource "google_monitoring_uptime_check_config" "prod" {
  count        = var.prod_domain == "" ? 0 : 1
  display_name = "desk-prod-healthz"
  timeout      = "10s"
  period       = "60s"

  http_check {
    path         = "/healthz"
    port         = 443
    use_ssl      = true
    validate_ssl = true
  }

  monitored_resource {
    type = "uptime_url"
    labels = {
      project_id = var.project_id
      host       = var.prod_domain
    }
  }

  content_matchers {
    content = "\"status\": \"live\"|\"paused\": true|\"orders\": \"skipped: staging\""
    matcher = "MATCHES_REGEX"
  }

  selected_regions = ["EUROPE", "USA_IOWA", "USA_VIRGINIA"]
  depends_on       = [google_project_service.apis]
}

resource "google_monitoring_alert_policy" "prod_down" {
  count        = var.prod_domain == "" || var.owner_email == "" ? 0 : 1
  display_name = "Desk production down (/healthz)"
  combiner     = "OR"

  conditions {
    display_name = "/healthz failing from 2+ regions for 3 minutes"
    # Each region's newest result (ALIGN_NEXT_OLDER over 2 minutes, so one late point is not a gap); fires when 2 or
    # more regions fail for 3 minutes running, so one region's blip never mails.
    condition_threshold {
      filter          = "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type=\"uptime_url\" AND metric.label.check_id=\"${google_monitoring_uptime_check_config.prod[0].uptime_check_id}\""
      comparison      = "COMPARISON_GT"
      threshold_value = 1
      duration        = "180s"
      aggregations {
        alignment_period     = "120s"
        per_series_aligner   = "ALIGN_NEXT_OLDER"
        cross_series_reducer = "REDUCE_COUNT_FALSE"
        group_by_fields      = ["resource.label.*"]
      }
      trigger {
        count = 1
      }
    }
  }

  notification_channels = concat([google_monitoring_notification_channel.owner[0].id], var.owner_mobile_channels)
  documentation {
    content   = "Production /healthz is failing from two or more regions. Triage: the incident-triage skill and docs/operations/gcp.md (Everyday commands, Roll back a release)."
    mime_type = "text/markdown"
  }
}

# Availability (ADR 0031: 99.5%): the share of one-minute windows in which /healthz passed, over a rolling 30 days,
# read from the uptime check above (a window is good when a check in it passed, from any region). The error budget is
# 0.5% of 30 days, about 3.6 hours. Read it in Monitoring > SLOs, service `desk-prod`. No alert is attached, so it adds
# no alerting condition; SLOs themselves are not billed.
resource "google_monitoring_custom_service" "prod" {
  count        = var.prod_domain == "" ? 0 : 1
  service_id   = "desk-prod"
  display_name = "Desk production (${var.prod_domain})"
  depends_on   = [google_project_service.apis]
}

# Moved here from the flat root (#2997). The google provider's import never sets an SLO's `service`, so an import plans
# a replace; instead this root creates it under a new id and the flat root deletes `healthz-availability`. An SLO is
# computed from the uptime check's metrics when it is read, so the new one shows the same 30 days at once.
resource "google_monitoring_slo" "prod_availability" {
  count               = var.prod_domain == "" ? 0 : 1
  service             = google_monitoring_custom_service.prod[0].service_id
  slo_id              = "healthz-availability-30d"
  display_name        = "99.5% of minutes /healthz passes (ADR 0031), rolling 30 days"
  goal                = 0.995
  rolling_period_days = 30

  windows_based_sli {
    window_period          = "60s"
    good_bad_metric_filter = "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type=\"uptime_url\" AND metric.label.check_id=\"${google_monitoring_uptime_check_config.prod[0].uptime_check_id}\""
  }
}

# Memory (plan .claude/plans/2026-11-11-vm-memory-alert-and-cleanup.md): the production VM at or above 90% of its RAM
# for 15 minutes (deploy peaks pass in under 10) opens an `alert:gcp` GitHub issue, the desk's one alert path (owner,
# 2026-09-26). The policy publishes to the Pub/Sub topic desk-alerts; the service's hourly alerts job pulls
# desk-alerts-prod with the VM's own identity (ops/jobs/alerts.py, class `gcp`) and keeps the issue. The VM being down
# is prod_down's job (e-mail). A few messages a month: inside Pub/Sub's free tier. The Pub/Sub API is already enabled
# on the project (2026-11-13) and is in local.apis (apis.tf).
# The grants are project-level because desk-terraform (roles/editor) cannot set a topic's or a subscription's own IAM;
# the project has no other topic or subscription (2026-11-13).
resource "google_pubsub_topic" "alerts" {
  name       = "desk-alerts"
  depends_on = [google_project_service.apis]
}

resource "google_pubsub_subscription" "alerts_prod" {
  name                       = "desk-alerts-prod"
  topic                      = google_pubsub_topic.alerts.id
  ack_deadline_seconds       = 60
  message_retention_duration = "604800s" # 7 days: an alerts job down for a week still finds the incident
  expiration_policy {
    ttl = "" # never expires
  }
}

# The Monitoring notification agent publishes a policy's incidents to the topic.
# Google creates that agent on demand; a project without one fails this grant ("does not exist"). It was made once
# with `gcloud beta services identity create --service=monitoring.googleapis.com` (2026-11-14, #2812).
resource "google_project_iam_member" "alerts_publisher" {
  project = var.project_id
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-monitoring-notification.iam.gserviceaccount.com"
}

# The production VM's identity (desk-prod, ../prod_vm.tf) pulls and acknowledges them (ops/jobs/alerts.py `read_gcp`):
# its literal email, as for iam.tf's bindings of accounts other roots own.
resource "google_project_iam_member" "alerts_subscriber" {
  project = var.project_id
  role    = "roles/pubsub.subscriber"
  member  = local.sa_prod
}

resource "google_monitoring_notification_channel" "alerts_pubsub" {
  display_name = "desk-alerts (GitHub issue through the alerts job)"
  type         = "pubsub"
  labels = {
    topic = google_pubsub_topic.alerts.id
  }
  depends_on = [google_project_iam_member.alerts_publisher]
}

# The production VM's name (../prod_vm.tf `google_compute_instance.prod`), a literal: the VM lives in another root.
locals {
  prod_vm = "desk-prod"
}

resource "google_monitoring_alert_policy" "prod_memory" {
  display_name = "Desk VM memory at or above 90% for 15 minutes"
  combiner     = "OR"

  conditions {
    display_name = "${local.prod_vm} memory used / size >= 0.9"
    condition_prometheus_query_language {
      query               = "compute_googleapis_com:instance_memory_balloon_ram_used{monitored_resource=\"gce_instance\",instance_name=\"${local.prod_vm}\"} / compute_googleapis_com:instance_memory_balloon_ram_size{monitored_resource=\"gce_instance\",instance_name=\"${local.prod_vm}\"} >= 0.9"
      duration            = "900s"
      evaluation_interval = "60s"
    }
  }

  alert_strategy {
    auto_close = "1800s"
  }

  notification_channels = [google_monitoring_notification_channel.alerts_pubsub.id]
  documentation {
    content   = "desk-prod has used 90% or more of its RAM for 15 minutes (steady state about 65% of 2 GB, no swap). Triage: the incident-triage skill; /api/system resources (rss_mb, jobs[].rss_max_delta_mb) names the job. Resize to e2-medium only if steady state passes 1.6 GB or an out-of-memory kill appears (docs/reference/infrastructure-inventory.md section 3)."
    mime_type = "text/markdown"
  }
}

# Errors (2026-11-01, tools review): an unhandled Python exception in the desk container mails the owner at most once
# an hour. Log-match on the container's own log stream (cos_containers, container `desk`); zero matches in the three
# days before it was added, so a mail means something new broke. Free at this volume. Triage: incident-triage skill.
resource "google_monitoring_alert_policy" "prod_errors" {
  count        = var.owner_email == "" ? 0 : 1
  display_name = "Desk production error (Traceback)"
  combiner     = "OR"

  conditions {
    display_name = "Traceback in the desk container log"
    condition_matched_log {
      filter = "logName=\"projects/${var.project_id}/logs/cos_containers\" AND jsonPayload.\"cos.googleapis.com/container_name\"=\"desk\" AND jsonPayload.message:\"Traceback\""
    }
  }

  alert_strategy {
    notification_rate_limit {
      period = "3600s"
    }
    auto_close = "86400s"
  }

  notification_channels = [google_monitoring_notification_channel.owner[0].id]
  documentation {
    content   = "The desk logged a Python traceback. Logs Explorer: logName cos_containers, container_name desk, around the alert time. Triage: the incident-triage skill."
    mime_type = "text/markdown"
  }
}

# The watchdog (terminal/scheduler.py loop_watchdog): one job held the scheduler past 10
# minutes or the scheduler thread died, every thread's stack is in the log and the service restarted itself. Mails the owner at most once an hour.
resource "google_monitoring_alert_policy" "scheduler_stalled" {
  count        = var.owner_email == "" ? 0 : 1
  display_name = "Desk scheduler stalled"
  combiner     = "OR"

  conditions {
    display_name = "scheduler stalled in the desk container log"
    condition_matched_log {
      filter = "logName=\"projects/${var.project_id}/logs/cos_containers\" AND jsonPayload.\"cos.googleapis.com/container_name\"=\"desk\" AND jsonPayload.message:\"scheduler stalled\""
    }
  }

  alert_strategy {
    notification_rate_limit {
      period = "3600s"
    }
    auto_close = "86400s"
  }

  notification_channels = [google_monitoring_notification_channel.owner[0].id]
  documentation {
    content   = "One job held the scheduler past 10 minutes or the scheduler thread died; the service restarted itself. The line names the job or thread and the next lines hold every thread's stack. Logs Explorer: logName cos_containers, container_name desk, search `scheduler stalled`."
    mime_type = "text/markdown"
  }
}

resource "google_monitoring_alert_policy" "web_restarted" {
  count        = var.owner_email == "" ? 0 : 1
  display_name = "Desk web process restarted"
  combiner     = "OR"

  conditions {
    display_name = "split: web exited in the desk container log"
    condition_matched_log {
      filter = "logName=\"projects/${var.project_id}/logs/cos_containers\" AND jsonPayload.\"cos.googleapis.com/container_name\"=\"desk\" AND jsonPayload.message:\"split: web exited\""
    }
  }

  alert_strategy {
    notification_rate_limit {
      period = "3600s"
    }
    auto_close = "86400s"
  }

  notification_channels = [google_monitoring_notification_channel.owner[0].id]
  documentation {
    content   = "DESK_PROCESS=split: the web process exited and the supervisor restarted it; the trader kept running. Repeats back off from 2 s to 60 s. /api/system resources.process shows the restart count and the last exit code (-9: killed, often out of memory). Logs Explorer: logName cos_containers, container_name desk, search `split: web exited`."
    mime_type = "text/markdown"
  }
}

# ------------------------------------------------------------------ Log-based metrics (issue #1768)
# Each scheduler job's completion logs a structured JSON line {"event":"job_end","job":...,"status":...,"duration_s":...}.
# These metrics extract job durations and execution counts into Cloud Monitoring time series.

resource "google_logging_metric" "job_duration" {
  name   = "desk/job_duration"
  filter = "logName=\"projects/${var.project_id}/logs/cos_containers\" AND jsonPayload.\"cos.googleapis.com/container_name\"=\"desk\" AND jsonPayload.event=\"job_end\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "s"
    labels {
      key         = "job"
      value_type  = "STRING"
      description = "Scheduler job name"
    }
    labels {
      key         = "status"
      value_type  = "STRING"
      description = "Job status (ok or error)"
    }
  }

  value_extractor = "EXTRACT(jsonPayload.duration_s)"
  label_extractors = {
    "job"    = "EXTRACT(jsonPayload.job)"
    "status" = "EXTRACT(jsonPayload.status)"
  }

  bucket_options {
    exponential_buckets {
      num_finite_buckets = 64
      growth_factor      = 2
      scale              = 0.01
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_logging_metric" "job_executions" {
  name   = "desk/job_executions"
  filter = "logName=\"projects/${var.project_id}/logs/cos_containers\" AND jsonPayload.\"cos.googleapis.com/container_name\"=\"desk\" AND jsonPayload.event=\"job_end\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    labels {
      key         = "job"
      value_type  = "STRING"
      description = "Scheduler job name"
    }
    labels {
      key         = "status"
      value_type  = "STRING"
      description = "Job status (ok or error)"
    }
  }

  label_extractors = {
    "job"    = "EXTRACT(jsonPayload.job)"
    "status" = "EXTRACT(jsonPayload.status)"
  }

  depends_on = [google_project_service.apis]
}

# ------------------------------------------------------------------ Health and jobs dashboard (ADR 0031, issue #1768)
# A single Cloud Monitoring dashboard as code: job durations, trader execution rate & freshness,
# brief AI job success rate, errors across all jobs, and /healthz uptime.
# The JSON is written in the API's normalised form (issue #2256): the provider ignores keys the API adds
# (etag, name) but not keys it drops, so no proto3 default such as crossSeriesReducer = "REDUCE_NONE" (the
# API omits it and the plan shows a perpetual in-place update); targetAxis = "Y1" is what the API stores.

resource "google_monitoring_dashboard" "desk_health" {
  dashboard_json = jsonencode({
    displayName = "Desk Production - Jobs and Health"
    gridLayout = {
      columns = "2"
      widgets = [
        {
          title = "Job Execution Times (seconds)"
          xyChart = {
            dataSets = [
              {
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/desk/job_duration\" AND resource.type=\"gce_instance\""
                    aggregation = {
                      alignmentPeriod  = "60s"
                      perSeriesAligner = "ALIGN_PERCENTILE_99"
                      groupByFields    = ["metric.label.job"]
                    }
                  }
                }
                plotType   = "LINE"
                targetAxis = "Y1"
              }
            ]
          }
        },
        {
          title = "Trader Job Execution (Runs & Freshness)"
          xyChart = {
            dataSets = [
              {
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/desk/job_executions\" AND metric.label.job=\"trader\" AND resource.type=\"gce_instance\""
                    aggregation = {
                      alignmentPeriod  = "60s"
                      perSeriesAligner = "ALIGN_RATE"
                      groupByFields    = ["metric.label.status"]
                    }
                  }
                }
                plotType   = "STACKED_BAR"
                targetAxis = "Y1"
              }
            ]
          }
        },
        {
          title = "Brief Job Execution (Success / Failure)"
          xyChart = {
            dataSets = [
              {
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/desk/job_executions\" AND metric.label.job=\"brief\" AND resource.type=\"gce_instance\""
                    aggregation = {
                      alignmentPeriod  = "300s"
                      perSeriesAligner = "ALIGN_DELTA"
                      groupByFields    = ["metric.label.status"]
                    }
                  }
                }
                plotType   = "STACKED_BAR"
                targetAxis = "Y1"
              }
            ]
          }
        },
        {
          title = "Job Execution Errors (All Jobs)"
          xyChart = {
            dataSets = [
              {
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/desk/job_executions\" AND metric.label.status=\"error\" AND resource.type=\"gce_instance\""
                    aggregation = {
                      alignmentPeriod  = "300s"
                      perSeriesAligner = "ALIGN_DELTA"
                      groupByFields    = ["metric.label.job"]
                    }
                  }
                }
                plotType   = "LINE"
                targetAxis = "Y1"
              }
            ]
          }
        }
      ]
    }
  })
  depends_on = [google_project_service.apis]
}
