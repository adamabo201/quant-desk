# 0024: Architecture: one service on Railway, no Kubernetes; split the hot UI file by page
Date: 2026-10-23 · Status: Accepted; platform part superseded by ADR 0031 (2026-10-30). One service, no
Kubernetes or microservices, and the page split still stand (re-evaluated in ADR 0031)
## Context
The owner (2026-10-23) asked whether the desk should move to Kubernetes and microservices, or to another platform (AWS,
Azure, Azure DevOps) that gives more for less. Measured the same day (Railway connector, 7 days unless noted):
- Production is one process (`terminal/service.py` with the scheduler on threads): 0.017 vCPU average (peak 0.13),
  0.69 GB RAM average (peak 0.98), 0.67 GB of volume. About $7.50 a month of usage.
- `ci-runner` (two replicas, ADR 0021): 0.21 vCPU and 1.74 GB average over 72 h (peak 7.5 GB while both run a
  suite). About $21.50 a month at that pace, above ADR 0021's $12 target. Staging is stopped (under $1).
- Railway in all, with the $5 Hobby fee that includes $5 of usage: about $30 a month.
- `/api/desk` took 1.5 s at p50 and up to 3.3 s at p95 over 24 h; the pre-built body (release #1200) answers polls
  from memory. Its body is 61 KB, 9 KB gzipped.
- Friction in the last two weeks, from git: release-only files aside, the most edited code file was
  `terminal/static/v2-views.js` (40 commits from parallel threads, 1,382 lines, every page's markup in one file).
  Deploys: on 2026-10-21 Railway created no deployment for three merged releases until a manual deploy.
Prices used (list, October 2026): Railway $10/GB-month RAM, $20/vCPU-month; EKS $0.10 an hour per cluster
(~$73 a month) before nodes; AKS free control plane plus nodes; Azure DevOps one free self-hosted parallel job,
$15 per extra, Microsoft-hosted one free job with 1,800 minutes then $40 per job; GitHub's $0.002 a minute
platform charge on self-hosted runners (from 2026-03-01, counted against the plan's included minutes); Hetzner
CAX21 (4 vCPU, 8 GB) about €8 when available.
## Decision
- Stay on Railway with one production service. No Kubernetes, no microservices. At this load a cluster costs
  3 to 5 times today's bill (EKS: ~$73 control plane + two small nodes ~$50 + a load balancer ~$18, about $140 a
  month; AKS: about $60 to $80) and adds a cluster, network calls between services and an on-call duty for one
  person. Splitting into services pays when separate teams own separate parts; here every part has one owner.
- No platform move. AWS (Lightsail or EC2 plus a runner box) or Azure (Container Apps plus Azure DevOps) land at
  $30 to $60 a month for the same two workloads, about what Railway costs, and each needs IAM keys the agents may
  not hold, rewritten deploys and the loss of the Railway connector the agents use for logs and metrics. Moving CI
  to Azure DevOps also moves the required checks off GitHub's rulesets and review gate (ADR 0021 rejected the
  same move to CircleCI and Buildkite). A Hetzner box is the only clearly cheaper host (about $10 to $20 for
  everything) and saves ~$15 a month at the price of running the OS, TLS, backups and deploys by hand.
- Keep the trading engine and the web service in one process for paper and demo. On Railway a volume mounts on
  one service only, so a split needs an internal API or a database between them (more code on the order path and
  ~$5 to $10 a month more). The owner already accepts that a deploy restarts the bot on paper (AGENTS.md,
  2026-10-07). Revisit before real money: an order engine that a UI deploy cannot restart is then worth its cost.
- Split `terminal/static/v2-views.js` by page so threads on different pages edit different files: `v2-ui.js`
  (shared markup primitives), `v2-markets.js`, `v2-execution.js`, `v2-research.js` (with the strategy table);
  `v2-views.js` keeps the header, the Desk side panels and System and re-exports every name, so no importer
  changes. A new page module is listed in `Handler.FILES` and the import-graph test, as before.
- The CI runner stays on Railway (owner left the call to the team, 2026-10-23: "do as you see fit"). A ~€8 VPS
  would save about $15 a month but needs an account, keys and upkeep from the owner. Railway bills what the
  runner uses, not its limits, and the runner uses almost nothing between jobs (minimum 0.0004 GB), so lower
  limits save nothing and it cannot sleep (a GitHub runner polls all the time). Its cost is the work it does, so
  the levers are fewer and shorter jobs. At the 2026-11-20 review (ADR 0021), compare its bill with what the same
  month would cost on GitHub's ARM runners (`ops/actions_minutes.py`) and keep the cheaper of the two.
- Deploys stop waiting on the runner queue: on 2026-10-23 release #1200's required `ci` job (four seconds of
  work) waited 12 minutes for a free Railway runner behind feature PRs, and the Desk hotfix's suites 7 minutes;
  Railway's "Wait for CI" held each deploy that long. On the release path (a push to `main`, the release PR, the
  back-merge) every `ci` job now runs on GitHub's ARM runners: about one full run per release (the merge reuses
  the release PR's run), roughly 12 billed minutes, so 1,000 to 1,500 a month inside the plan's 3,000.
## Expected outcome (how we will know)
- Fewer UI merge conflicts: by the review, no file under `terminal/static/` has more than 20 thread commits in two
  weeks (v2-views.js had 40).
- Railway stays under $35 a month in all; production under $10 of usage.
- A release's `ci` check finishes within a minute of its last suite (Railway deploys within ~10 minutes of merge).
- `/api/desk` p50 under 300 ms once the pre-built body is live (Railway `http-response-time`, path `/api/desk`).
## Status note (2026-10-23 19:40 UTC)
The release path is back on the Railway runner. Once the owner asked to ship as soon as ready (18:57), releases came
every hour or two and GitHub-hosted use reached 725 minutes that day (70-80 an hour from 16:00), a $120-170 a month
pace against the $50 cap. The runner now has four replicas, so a release waits less for a free one. If deploys
queue again, the lever is more runner replicas, not GitHub's minutes.

## Review date
2026-11-20 (with ADR 0021)
## Outcome (filled at review)
Superseded in part: The platform decision to stay on Railway was superseded on 2026-10-30 by ADR 0031 (migration to a dedicated GCP Compute Engine VM in europe-west4 behind Cloudflare), cutting hosting costs to ~$24/mo while eliminating US geographic IP blocks from crypto venues. The code architecture decision was kept: the desk remains a single service without microservices, with UI markup split across per-page modules.
