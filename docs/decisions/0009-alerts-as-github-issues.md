# 0009: Production alerts are GitHub issues, no new service
Date: 2026-09-26, in-service job 2026-09-28 (#454) · Status: Accepted
## Context
The bot needed to tell the owner about kills, stale data and failed jobs without another paid service.
## Decision
The service's hourly `alerts` job writes one issue per alert class (`alert:<class>`) with a fine-grained token;
`.github/workflows/alerts.yml` is the watchdog for the service's own death and writes only `healthz`,
`alerts-stale` and `watchdog`. One writer per issue.
## Expected outcome
Every production condition that matters reaches the owner's phone through GitHub notifications at $0; flapping
conditions stay quiet (one comment per class per 6 h).
## Review date
2026-12: missed incidents (target 0) and noise (comments per open alert issue).
## Outcome
Operational and proven. In-service alerts job runs hourly on loopback with watchdog fallback in Actions. Alerts deduplicate into single per-class issues with 6-hour flapping dampening. Zero missed critical incidents, zero extra SaaS spend.
