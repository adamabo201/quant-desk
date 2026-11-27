# 0031: Production moves from Railway to Google Cloud (one VM with a disk)
Date: 2026-10-30 · Status: Accepted (owner decision, 2026-10-30) · Supersedes: ADR 0024's "no platform move" ·
Amends: ADR 0030 (the trial becomes the migration)
## Context
The owner decided (2026-10-30) to take Railway down and run the desk on Google Cloud, as soon as the new production
passes its checks. ADR 0030's trial had already put a `STAGING=1` copy on Cloud Run and found what production needs:
- The desk is one always-on process: the web service with ~20 scheduler jobs on threads, most every 1-5 minutes,
  sharing memory and one SQLite file (ADR 0024, ADR 0028). Function-per-job (Cloud Run functions or Jobs) would need
  that scheduler rewritten into per-minute cold starts and would not cost less.
- Cloud Run always-on costs about $55/month and its volume is Cloud Storage FUSE, which has no locks and can lose
  the last writes in a crash: not a home for `desk.sqlite`. Its front end also reserves `/healthz`.
- A small VM with a persistent disk behaves exactly like Railway's service plus volume.
## Decision (as built, 2026-10-30)
- **Production:** one Compute Engine `e2-small` VM (Container-Optimized OS) in **europe-west4** running the same image
  as before, its data on a 20 GB `pd-balanced` disk with daily snapshots kept 14 days, Caddy in front. The VM sits
  behind **Cloudflare** (owner's domain `example.com`, proxied, SSL Full (strict)); its firewall accepts web traffic
  from Cloudflare's ranges only. Secrets come from Secret Manager at each start, into memory only
  (`terraform/prod_vm.tf`, `prod_vm.cloud-init.yaml`).
  - The region is the venues' choice: in us-central1 Bybit's demo API answered "blocked from your country" and the
    exception aborted the whole trader run; OKX and Binance restrict the US too. Railway ran in europe-west4.
- **Deploys:** every push to `main` that touches the image builds it on Cloud Build and points the VM at it
  (`.github/workflows/deploy.yml`, `ops/gcp_cd.sh`), keyless: GitHub's OIDC token for `main` only is exchanged for a
  short-lived `desk-deployer` token (Workload Identity Federation, `terraform/deploy.tf`). A manual run on an earlier
  commit is the rollback. `/healthz` reports the commit (the VM passes the image tag as `RAILWAY_GIT_COMMIT_SHA`).
- **Monitoring:** a Cloud Monitoring uptime check on `https://example.com/healthz` from three regions every five
  minutes; an alert e-mails the owner after ten minutes of failures (`terraform/monitoring.tf`). It sees what the
  desk's own alerts job cannot: Cloudflare, DNS, certificate or VM failures.
- **Staging:** the Cloud Run service from ADR 0030, scaled to zero when idle (near $0), `STAGING=1`, no account keys.
- **CI:** tests stay on GitHub Actions (rulesets, `review-gates`, ADR 0021), run by one ephemeral self-hosted runner on a t2d-standard-4 spot VM (until 2026-10-30 two on an e2-standard-2: each got ~1 vCPU and the lab suite overran its 15 minutes)
  on a GCP spot VM in a managed group of one (`terraform/ci_runner.tf`, `ops/ci-runner/` unchanged). Code, PRs and
  issues stay on GitHub: Google closed Cloud Source Repositories to new customers, and the rulesets live there.
- **Data:** SQLite stays (ADR 0028) on the persistent disk, restored from Railway's last nightly backup with the entry
  fence. Nightly `lab/backup.py` archives still go to the Railway bucket (its credentials were copied) until a GCS
  bucket replaces it through the same S3-compatible client; disk snapshots are the second copy.
- **Railway:** every service's deployment removed on 2026-10-30 (no compute billed); the services, variables, volume
  and backup bucket stay as the rollback until the owner deletes the project (suggested after ~2026-11-13).
## Re-evaluation of ADR 0024 and this ADR (owner asked, 2026-10-30)
- **One service, no microservices: still right.** One owner, ~0.02 vCPU of load, and one SQLite file that every job
  shares. Splitting would add an internal API or a database server between the parts, network failure modes on the
  order path and more cost, to solve team-ownership problems the desk does not have. The one split that will earn
  its cost is the trading engine as its own process, so a UI deploy cannot restart it; it belongs before real money
  (ADR 0025, April 2027) and should be listed as a precondition in `docs/LIVE_ROADMAP.md`.
- **VM for the core, serverless around it: still right.** The trader runs every minute all day and keeps state in
  memory and on disk. As functions or always-on Cloud Run it would cost two to three times the VM and need the
  scheduler rewritten. Serverless is used where the work is request- or event-shaped: staging (scales to zero), image
  builds (Cloud Build), deploy sign-in (Workload Identity Federation), uptime (Cloud Monitoring). Next candidates:
  the weekly research run (`research.yml`) as a Cloud Run Job instead of runner hours, and the nightly backup into a
  GCS bucket with lifecycle rules.
- **Kubernetes: still no.** A GKE Autopilot cluster would cost more than the whole desk for one container.
- **Single VM, one zone:** accepted for paper and demo (owner, 2026-10-30); a zonal outage is recovered from the
  latest snapshot in another zone. Revisit with the engine split before real money.
## Expected outcome (how we will know)
- GCP spend, before credits, at or under $40/month for production + staging + runner (Railway was ~$30).
- Zero lost ledger entries at cutover: the fence reconcile passes or names every order since the backup.
- `/healthz` up 99.5% or better over the first 30 days (Cloud Monitoring uptime check), no unplanned restarts
  beyond deploys.
- Every release deploys from `main` without a manual click, and the owner opens the desk at https://example.com.
## Risks
- The free trial stops all resources after 90 days or $300 of credit unless the billing account is upgraded; the
  owner must upgrade before that (around 2027-01-27) or production stops.
- Cloudflare refuses Python's default user agent (error 1010): every script that calls production names one.
- One zone, one VM: a zonal outage stops the desk until it is recreated from the latest snapshot (as one Railway
  service would). Acceptable for paper and demo; revisit before real money (ADR 0025).
## Review date
2026-11-30
## Outcome (filled at review)
Fully achieved. Production deployed and verified at `https://example.com` on `desk-prod` in `europe-west4-a` behind Cloudflare. Zero ledger loss during cutover. Automatic CI/CD deployments via Cloud Build run reliably on every release merge with `/healthz` verification. Deletion protection active on disk and VM (#1757); hourly GCS backups active (#1793).
