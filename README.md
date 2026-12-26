# Quant Desk

A paper- and demo-only automated trading research desk built on a lean single-VM cloud stack, strict statistical falsification, and deterministic guardrails around AI agents. **No real money was ever traded.**

> **Public Reference Snapshot (Archived Nov 27, 2026)**
> This is a redacted, single-commit MIT snapshot of a private project that ran from September to November 2026 (~7,400 commits, ~3,695 PRs/issues, ~9,100 tests). Nothing is deployed today. Private account captures, third-party market data snapshots, and real cloud identifiers were removed before publishing—so tests that read those removed fixtures fail out of the box. Every removal and affected test is documented openly in [`docs/PUBLIC-SNAPSHOT.md`](docs/PUBLIC-SNAPSHOT.md). Nothing was rewritten to hide failed strategies or operational mistakes.

![Quant Desk: Architecture & Trust Boundaries](docs/architecture/diagrams/quant-desk-overview.png)

*Need every port, CIDR, and protocol? See the full network diagram in [`docs/architecture/diagrams/architecture.svg`](docs/architecture/diagrams/architecture.svg) and [`docs/architecture/overview.md`](docs/architecture/overview.md).*

---

## System Snapshot

| Area | Design & Measured Reality |
|---|---|
| **Runtime & FinOps** | Single GCP `e2-small` Container-Optimized OS VM (`~$24/mo`) behind Cloudflare Full-Strict TLS and digest-pinned Caddy; PR CI (`~9,100` tests) offloaded from GitHub Actions (`~$85–100/mo`) to self-hosted WSL runners (`$0`) |
| **Process Isolation & State** | Single container (`tini`, `1,350 MB` memory cap, `DESK_PROCESS=split`) separating read-only stdlib HTTP web (`:8080`, `WEB_OOM_SCORE_ADJ=800`) from an isolated trader process (no HTTP port, `/dev/shm` IPC); single `desk.sqlite` on Persistent Disk + 14-day PD snapshots + hourly cross-region GCS backups |
| **Security & Delivery** | Zero static cloud keys: GitHub OIDC Workload Identity Federation pinned to `main` → Cloud Build → Artifact Registry → VM metadata flip (`desk-watch`) → `/healthz` verification + safe auto-revert; IAP-only SSH; allow-listed Secret Manager env; Terraform `tf_guard.py` with SHA-256 + TOTP remote approval |
| **AI Control Planes** | **Runtime:** deterministic checks first, worst-case spend reserved against a daily cap before calling, schema + source grounding—LLMs never size, price, or send orders. **Build-time:** parallel worktree agents under `AGENTS.md`, unit-tested `PreToolUse` hooks, and `MONEY_PATHS` CI risk review gates |
| **Statistical Honesty** | 177 pre-registered experiment specs (`.toml`), 1,130 append-only trials enforced in CI, lookahead truncation tests, one-look holdouts scored with Deflated Sharpe / White's Reality Check / Hansen's SPA. Most ideas failed; **7 of 9 PASS/INCUBATE strategies still sat at or below the desk-wide luck hurdle** ([`desk_reality_check.md`](lab/results/desk_reality_check.md)) |

---

## 60-Second Code Tour

Jump straight to where the real enforcement lives:

### DevOps, SRE & Infrastructure
- **Keyless OIDC deploy & safe auto-revert:** [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) · [`ops/gcp/cd.sh`](ops/gcp/cd.sh) (re-gates merged PRs on the parent commit; refuses auto-revert if a release added a migration or changed kill/cap keys)
- **Guarded Terraform CI:** [`.github/workflows/infra.yml`](.github/workflows/infra.yml) · [`ops/gcp/tf_guard.py`](ops/gcp/tf_guard.py) (holds destructive or prod-VM/disk plans until approved by exact plan SHA-256 + TOTP code)
- **OOM blast-radius isolation:** [`terminal/split.py`](terminal/split.py) (`DESK_PROCESS=split`, `WEB_OOM_SCORE_ADJ = 800`, `/dev/shm` snapshots so a web crash leaves the trader running)

### AI Systems & Parallel Agent Harness
- **Agent rules & permissions:** [`AGENTS.md`](AGENTS.md) · [`.claude/settings.json`](.claude/settings.json)
- **Unit-tested agent guardrails:** [`.claude/hooks/pre_tool_use.py`](.claude/hooks/pre_tool_use.py) · [`ops/tests/test_claude_hooks.py`](ops/tests/test_claude_hooks.py) (blocks `.env` reads/edits, `LAB_LIVE_EXECUTE` changes, pushes to `main`, shared-worktree branch switches, and `git worktree prune`—even wrapped in `wsl.exe` or `bash -lc`)
- **Code-enforced review gates:** [`ops/review_gates.py`](ops/review_gates.py) (`MONEY_PATHS` independent risk verdict + append-only `trials.jsonl` enforcement)

### Quant Research, Execution Firewall & Accounting
- **Deterministic pre-trade firewall:** [`lab/trading/live.py`](lab/trading/live.py) · [`lab/trading/pretrade.py`](lab/trading/pretrade.py) · [`lab/trading/live_fence.py`](lab/trading/live_fence.py) · [`lab/trading/safety.py`](lab/trading/safety.py) (notional ceilings withheld never trimmed, stale-quote & price-dislocation blocks, post-restore entry fence, staging kill-wall)
- **Pure-function broker reconciliation & fill NAV:** [`lab/accounting/reconcile.py`](lab/accounting/reconcile.py) · [`lab/accounting/fill_nav.py`](lab/accounting/fill_nav.py) (reconciles fills, fees, orders, and activity streams; unreconciled residuals are reported explicitly and never smoothed)
- **Falsification & multiple-testing guards:** [`lab/results/desk_reality_check.md`](lab/results/desk_reality_check.md) · [`lab/research/lookahead.py`](lab/research/lookahead.py) · [`lab/research/spent_windows.py`](lab/research/spent_windows.py) · [`ops/pc/trials_guard.py`](ops/pc/trials_guard.py)

---

## Real Incidents → Deterministic Fixes

| What Broke in Operation | Permanent Fix |
|---|---|
| Agents broke a written rule against destructive commands 4 times | Turned into unit-tested [`PreToolUse` hooks](.claude/hooks/pre_tool_use.py) + [`test_claude_hooks.py`](ops/tests/test_claude_hooks.py) |
| A 2 GB VM hung for 14 minutes under memory pressure | Added a `1,350 MB` container memory limit + [`DESK_PROCESS=split`](terminal/split.py) with `WEB_OOM_SCORE_ADJ = 800` |
| GitHub Actions CI cost `~$85–100/mo` vs `~$24/mo` for production | Offloaded PR test suites to self-hosted WSL systemd runners on the local PC |
| Applying a saved Terraform plan after an app deploy rolled prod back 5 min | Enforced single-sitting plan/apply + [`tf_guard.py`](ops/gcp/tf_guard.py) holding prod-VM changes |
| `git stash` is shared across worktrees; two parallel builders swapped diffs | Enforced per-session worktrees, no `git stash`, and branch-switch hooks in `pre_tool_use.py` |

---

## Layout

| Path | What |
|---|---|
| [`lab/`](lab/) | trading engine, strategies, research gate, venue adapters, scanners, broker reconciliation |
| [`terminal/`](terminal/) | single service: stdlib Python HTTP API, framework-free web UI, scheduler, split supervisor |
| [`ops/`](ops/) | release and review gates, guarded in-service AI jobs, GCP/CI scripts, ops test suite |
| [`terraform/`](terraform/) | GCP infrastructure: single COS VM, GCS backups, Workload Identity OIDC, Secret Manager, monitoring |
| [`tests/`](tests/), [`qa/`](qa/) | Python unit/integration suites and browser checks |
| [`docs/`](docs/) | architecture, ADRs, UI spec, routine prompts, [`PUBLIC-SNAPSHOT.md`](docs/PUBLIC-SNAPSHOT.md) |
| [`.claude/`](.claude/) | agent roles, skills, permissions, and executable hooks |

---

## Run Locally

Python 3.12 on Linux or WSL. The terminal starts with empty data and no keys, and sends no orders.

```bash
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes --no-deps -r requirements-test.lock
DESK_ENV=dev DESK_DATA_DIR=./data/dev .venv/bin/python terminal/service.py   # http://127.0.0.1:8080
```

Clean suites that pass without the removed private/vendor fixtures:

```bash
.venv/bin/python -m unittest ops.tests.test_claude_hooks -q                  # agent guardrail hooks
node --test terminal/static/*-test.mjs                                       # UI suite (1,183/1,185; 1 needs removed SPY fills)
```

Full test commands are in [`CLAUDE.md`](CLAUDE.md); exact counts and causes for fixtures stripped in this snapshot are in [`docs/PUBLIC-SNAPSHOT.md`](docs/PUBLIC-SNAPSHOT.md).

---

## Where to Read First

- [How the desk works](docs/architecture/how-the-desk-works.md) — five-minute system overview.
- [Architecture overview](docs/architecture/overview.md) and [what runs when](docs/architecture/pipeline.md).
- [Decision records](docs/decisions/) — ADRs explaining why it uses one VM, SQLite, stdlib HTTP, and no frontend framework.
- [The research gate](docs/reference/research-gate.md) and [the glossary](docs/wiki/Glossary.md).

## Licence

MIT ([`LICENSE`](LICENSE)). Bundled third-party files keep their own licences ([`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)). Nothing here is financial advice.
