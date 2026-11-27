# Architecture
> Purpose: what the desk is made of, how its processes, jobs and venues connect, and the diagrams read from the code.
> Type: explanation · Owner: devops-engineer · Audience: every agent and the owner · Last reviewed: 2026-11-12

The desk is one Python service and a research lab; it trades paper and demo accounts only. The five-minute owner
version: [how the desk works](how-the-desk-works.md). How data becomes a verdict and a verdict an order:
[decision architecture](decision-architecture.md). Binding rules: [`AGENTS.md`](../../AGENTS.md). Run and test
commands: [`CLAUDE.md`](../../CLAUDE.md) "Run, test, deploy". Every other document, one line each, with its owner in
its own header: [the docs index](../README.md).

## Components
1. **`lab/`, the engine.** One package per job (the live trader in `lab/trading/`, the research gate in
   `lab/research/`, the books in `lab/accounting/`, the venue adapters in `lab/venues/`); the map is
   [`lab/README.md`](../../lab/README.md).
2. **`terminal/service.py`**: a stdlib HTTP service serving `/api/*` JSON, `/healthz` and the read-only UI in
   `terminal/static/` (one module per page, `AGENTS.md` "Owner decisions now in force"). Its only write routes are
   `POST /api/inbox` (the routines, analyst token) and the sign-in (`terminal/auth.py`, sessions under the volume's
   `auth/`). Both big modules are split into sibling parts that the parent binds back, so
   `live.X` and `service.X` resolve as before (#2491): `lab/trading/live_*.py` read every shared or patched name as
   `live.X` through a bottom import; `terminal/view_*.py` are leaves that never import `service` (it runs as
   `__main__`). `tests/test_split_guard.py` fails when a test's patch would no longer reach the code it targets.
3. **`terminal/scheduler.py`**: runs every job (trader, probes, scanners, ledger, alerts, backup, the routine jobs in
   `ops/jobs/`) on threads; the jobs and cadences are its `CADENCE`.
4. **Process mode** (`terminal/split.py`): with `DESK_PROCESS=split`, set in production (`terraform/production.tfvars`
   `prod_env`), one container runs a supervisor, a trader process (the scheduler, no HTTP) and a web process (HTTP,
   no jobs). The trader copies its job records to `/dev/shm` as pickles and the web process loads them back; a web
   crash restarts the web process alone, a trader exit restarts both. Unset, the scheduler's threads run inside the
   web service (local runs).
5. **Data**: parquet caches under `data/`; live state and the SQLite desk database (`desk.sqlite`, ADR 0028) under
   `LAB_LIVE_DIR`; append-only research trials in `lab/results/trials.jsonl`.
6. **Research gate**: `lab/experiments/<name>.toml` → `develop` window (every configuration a trial, Deflated Sharpe) →
   one holdout look → PASS / INCUBATE / FAIL ([the research gate](../reference/research-gate.md), `AGENTS.md`
   "Research rules"); the explore tier forward-trades on paper and is never evidence.
7. **Execution**: deterministic code only. Language models never size, price or send an order; the in-service AI jobs
   (`ops/jobs/`) write briefs, forecasts and ideas, each with at most one capped call per run and a record in
   `job_runs`; with `AI_IDEAS_TRADE=1` the ideas trade on the AI-ideas paper sleeve, sized and stopped by
   `lab/trading/live.py` (ADR 0035). Fences: `AGENTS.md` "Execution safety"; each order's receipt:
   kill switches "Order receipt (checks)".
8. **Venues** ([venues](venues.md)): the Alpaca paper strategy and explore accounts through `lab/trading/live.py`'s own
   client; the crypto session through `lab/venues/broker_shape.py` when `CRYPTO_VENUE` names a demo venue; OKX or
   Bybit demo perps through the ccxt adapter (`lab/trading/perps.py`); Kalshi demo through `lab/predmarkets/kalshi_trader.py`. Kalshi and
   Polymarket production data are read-only inputs to shadow scanners and studies.

## Platform
- Production: one GCP VM behind Cloudflare at https://example.com (`terraform/prod_vm.tf`, ADR 0031), deployed
  from `main` by `.github/workflows/deploy.yml`; the image carries its commit as `DESK_COMMIT_SHA`.
- No staging: Cloud Run staging was destroyed on 2026-11-24 (tag `infra/staging-last`); a change is looked at on the
  owner's PC or the read-only dev proxy. CI runners: the owner's PC (`docs/operations/local-pc.md` "CI runner"); the GCP pools went in #3502.
- Alerts: GitHub issues written by the service's hourly `alerts` job, with `.github/workflows/alerts.yml` as its
  watchdog; Cloud Monitoring's uptime check and log alerts mail the owner (`terraform/global/monitoring.tf`).
- AI jobs and routines: the brief, AI ideas, analyst, forecaster and coordination note run in the service at the
  slots in `ops/jobs/schedule.py`; the research, idea and ratings loops run on the owner's PC; the
  deploy review runs on demand. All of them: [routines](../routines/README.md).
- What exists in the GCP project against `terraform/`: infrastructure inventory.

## Diagrams
Read from the code named on each box; names only, no project id, address or secret. The network version of the same
facts, with every protocol and port, is drawn by `ops/diagrams/architecture.py`: change both together. Each view below is also rendered to SVG for
READMEs and the wiki; the images, their embeds and the redraw command are in [the diagram legend](diagrams/README.md).
`?` marks what the code does not settle.

![The desk's architecture: every connection with its protocol and port](diagrams/architecture.svg)

### Runtime: who talks to whom
```mermaid
flowchart LR
  owner["Owner browser / phone"] -->|HTTPS| cf["Cloudflare: DNS + proxy, SSL Full strict<br/>(dashboard, not terraform)"]
  cf -->|"HTTPS :443, firewall admits Cloudflare IPv4 only"| caddy
  subgraph vm["VM desk-prod, europe-west4-a, COS (terraform/prod_vm.tf, prod_vm.cloud-init.yaml)"]
    units["systemd: desk, caddy, desk-watch"]
    caddy["caddy 2.11.9 pinned by digest, auto TLS, origin-pull check when on"]
    subgraph ctr["desk container: tini, terminal/service.py, DESK_PROCESS=split (terminal/split.py)"]
      web["web process: :8080 /api, /healthz, UI"]
      trader["trader process: terminal/scheduler.py, the CADENCE jobs"]
      trader -->|"job records as pickles, /dev/shm (split.EVERY)"| web
    end
    caddy -->|"HTTP :8080, docker network desk"| web
    disk[("PD desk-prod-data: lab-live/desk.sqlite, state.json, *.jsonl, auth/, lab-cache parquet")]
    trader -->|read/write| disk
    web -->|"read; writes only POST /api/inbox and sign-in sessions"| disk
    units -->|"docker run, restart on metadata change"| ctr
  end
  sm["Secret Manager"] -->|"HTTPS + VM token, at each container start, into env"| units
  disk -.->|"daily snapshot schedule"| snap["PD snapshots"]
  trader -->|"backup job: hourly tails + daily, GCS JSON API, VM token"| bak[("GCS desk-backups, us-central1")]
  trader -->|"HTTPS orders + data"| alpaca["Alpaca paper: strategy + explore accounts"]
  trader -->|"HTTPS demo orders"| demo["OKX demo, Bybit demo, Kalshi demo"]
  trader -->|"HTTPS GET"| data["Coinbase mid, Kalshi + Polymarket read-only, FRED, Yahoo, Cboe, SEC, Treasury, Binance/CoinGecko ..."]
  trader -->|"routine jobs, 1 capped call per run"| llm["Anthropic API (Claude)"]
  trader -->|"alerts job hourly, ALERTS_GITHUB_TOKEN"| issues["GitHub issues alert:class"]
  gha["alerts.yml, GitHub-hosted, hourly"] -->|"watchdog GET /healthz"| cf
  gha --> issues
  uptime["Cloud Monitoring: uptime check, log alerts (terraform/global/monitoring.tf)"] -->|"GET /healthz"| cf
  uptime -->|"e-mail"| owner
  iap["IAP"] -.->|"SSH :22, owner only"| units
```

### Delivery: PR to production and rollback
```mermaid
flowchart TB
  dev["Session or owner: branch from develop"] -->|"gh pr create, ready"| pr["PR into develop"]
  pr -->|pull_request| ci["ci.yml"]
  ci -->|"every job; queues while the PC is off"| pc["owner's PC: label pc"]
  pr -->|"pull_request, workflow_run, hourly sweep"| gates["gates.yml on GitHub-hosted ubuntu-24.04-arm: review-gates (ops/review_gates.py)"]
  ci --> merge["merge commit into develop"]
  gates --> merge
  merge -->|issues.yml, hosted| closed["issues closed"]
  merge --> rel["ops/release.sh: release/candidate + notes + changelog fold"]
  rel -->|"PR into main: full ci + review-gates"| main["merge into main"]
  main -->|"push, image paths"| deploy["deploy.yml, hosted: re-gate, ops/gcp/cd.sh"]
  deploy -->|"OIDC, Workload Identity, main only"| build["Cloud Build us-central1"]
  build -->|"desk:sha12"| ar["Artifact Registry"]
  deploy -->|"set VM metadata desk-image"| vmm["desk-watch restarts desk; caddy only on a host, proxy or origin CA change"]
  ar -->|docker pull| vmm
  vmm -->|"/healthz source = sha"| live["live"]
  main -->|"push terraform/**"| infra["infra.yml, hosted: tf_guard; destroy or prod VM change waits for infra-approval"]
  rel -->|"poll /healthz, live_smoke.sh"| live
  rel -->|"auto-merge"| back["back-merge PR main into develop"]
  roll["Rollback: Actions, deploy, Run workflow, sha = previous release on main"] --> deploy
  review["On-demand deploy review (devops-engineer)"] -->|"docs/reviews on main"| pr
```

### The owner's PC research loop (`docs/operations/local-pc.md`, ADR 0034, 0036)
```mermaid
flowchart LR
  ts["Windows Task Scheduler: research weekly if QUEUE.md has a ready idea, ideas weekly, ratings nightly (ops/pc/pc_loop.ps1)"] -->|"powershell ops/pc/pc_loop.ps1, wsl.exe"| loop["WSL Ubuntu-24.04: ops/pc/pc_loop.sh, fresh worktree of origin/develop"]
  loop -->|"research: claude -p, docs/routines/research.md"| rl["ops/pc/research_local.sh develop / holdout / study"]
  loop -->|"ideas: no Claude call, at most 5"| ideas["lab/research/local_ideas.py"]
  ideas -->|"HTTP 127.0.0.1:11434 (mirrored net, else curl.exe)"| ollama["Ollama on Windows: LAB_OLLAMA_MODEL"]
  rl -->|"HTTPS GET, paper keys from ops/pc/local_env.ps1"| src["Alpaca data, Yahoo, FRED ... into data/ parquet cache"]
  ideas --> rl
  rl -->|"git push branch, gh pr create: lab/results, experiments"| pr["PR into develop: normal ci + review-gates"]
  runner["desk-pc-runner@ systemd units in WSL, label pc"] -->|"every ci job of a PR"| pr
  hb["ops/pc/pc_runner.ps1, Windows logon task"] -.->|"keeps WSL up"| runner
```

### Single points and open questions
- One VM, one zone, one disk: a zone or disk loss means a restore (backup and restore
  "Zone or disk loss"); the newest hourly archive (`lab/core/backup.py`) bounds the loss.
- A deploy or settings change restarts the desk container (a short outage and a trader restart); Caddy restarts only
  when its host, proxy list or origin CA changes, and a registry outage starts the cached image.
- Cloudflare DNS, proxy and SSL mode are not in code; only its IPv4 list and origin-pull CA are
  (`terraform/variables.tf`, `terraform/origin-pull-ca.crt`; both can drift).
- Secrets enter the container's environment at start: a rotated value needs a restart. `?`: whether all of
  `prod_secret_env` still has values (the legacy `BACKUP_*` names).
