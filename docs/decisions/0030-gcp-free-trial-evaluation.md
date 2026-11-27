# 0030: Evaluate GCP on the free-trial credit, Railway stays production
Date: 2026-10-29 · Status: Superseded by ADR 0031 (2026-10-30: the owner moved production to GCP)
## Context
The owner asked (2026-10-29) to evaluate Google Cloud on its $300 free-trial credit: stay if it is faster, cheaper or more
reliable, otherwise return to Railway with no loss. ADR 0024 chose to stay on Railway (about $30 a month in all,
production about $7.50 of usage) and rejected a platform move on cost and effort; it did not price GCP Cloud Run.
## Decision
- Define the GCP stack as Terraform (`terraform/`): Cloud Run service (1 instance, CPU always on), the volume as a
  Cloud Storage FUSE bucket, Artifact Registry, Secret Manager (names only) and a budget alert. The routine jobs run
  inside the service's scheduler (#1571) and stay off on GCP (`LAB_ROUTINE_JOBS=0`). Deploy with `ops/gcp_deploy.sh`.
- The trial copy runs `STAGING=1` and never trades or posts; Railway, GitHub CI, rulesets and the release path do not change.
  Rollback is `terraform destroy` (`docs/GCP_MIGRATION_AND_ROLLBACK.md`).
- No cutover without a second decision: the state store must move to a persistent disk, or the owner accepts the
  FUSE risk for SQLite in writing.
## Expected outcome (how we will know)
- Priced up front: about $55 a month on GCP before credits against about $7.50 on Railway, so GCP wins only if it is
  clearly faster or more reliable. Measured over the trial: `/api/desk` p50/p95, restarts, `/healthz` failures and
  spend before credits.
- Rollback, if chosen, takes under 30 minutes and leaves no GCP spend.
## Review date
2027-01-27 (the trial's 90 days end around then)
## Outcome (filled at review)
Evaluation completed successfully on 2026-10-30. GCP free trial ($300 credits) enabled deployment of Compute Engine VM `desk-prod` in europe-west4 (ADR 0031) and self-hosted CI runner pools (ADR 0032). Latency, reliability, and venue geo-reach exceeded Railway performance at net zero out-of-pocket cost during the trial. Railway decommissioned on 2026-11-04 (#1791).
