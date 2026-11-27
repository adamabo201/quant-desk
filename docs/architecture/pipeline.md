# Pipeline: what runs, when, and what it protects
> Purpose: the one-page map of every GitHub Actions workflow: what runs, when, and what it protects.
> Type: reference · Owner: devops-engineer · Audience: every agent and the owner · Last reviewed: 2026-11-24

The detail and the reasons are in how we ship (the steps) and
controls (each check and gate); each workflow's header comments are its design notes.
Deterministic throughout: no workflow calls a model (ADR 0013), except `claude.yml`, which runs only when someone
writes `@claude` (below).

## Lifecycle of a change
The path from issue to production, with the command for each step, is how we ship; the
rules at each step are release flow; the picture is the delivery diagram in the
[architecture overview](overview.md#delivery-pr-to-production-and-rollback). Routines: where each one writes
is in [routines](../routines/README.md); only the on-demand deploy review still commits docs to `main`, where those
paths do not deploy (`deploy.yml` `on.push.paths`).

## Workflows
One row per file in `.github/workflows/` (`ops/tests/test_pipeline_map.py` keeps the Workflow, Trigger, Runner,
Writes and Gate columns true to the files). Trigger names each `on:` event; Runner is where its jobs run: `PC` (the
owner's PC, label `pc`, local PC "CI runner"; no fallback, a run queues while the PC is
off) or `GitHub ARM` (`ubuntu-24.04-arm`, billed). Writes lists the `: write` scopes the file grants; Gate says whether a PR needs it green. Run times and
minutes: `python3 ops/github/actions_minutes.py --days 7`.

| Workflow | Trigger | Runner | Writes | Gate | What it does and protects |
|---|---|---|---|---|---|
| `ci.yml` | `pull_request`: ready PRs to develop or main (no push trigger) | PC | none | required: `ci`, `suites`, `service`, `ops`, `docker` | `changes` (what the diff touches, which runner) → `suites`, `service`, `ops`, `docker` (the image checked without Docker, `ops/github/image_check.py`), each when its area changed → the `ci` aggregate (controls "ci"); nothing untested reaches develop or main |
| `gates.yml` | `pull_request`: a base change, the four gate labels, any push to a PR into main; `workflow_run`: ci completed; `workflow_dispatch`: by ops/release.sh or a session, on main; `schedule`: hourly, best effort (GitHub may start it hours late, so a session dispatches once) | GitHub ARM | `statuses` (gates-eval), `actions` (gates-sweep) | required: `review-gates` | posts the `review-gates` status from `ops/review_gates.py`: block labels, append-only trials, a current risk verdict on money paths; process rules, not tests |
| `hygiene.yml` | `pull_request`: ready PRs to develop or main; `push`: develop and main (secrets only); `schedule`: weekly; `workflow_dispatch` | PC; the weekly run GitHub ARM | none | advisory | gitleaks secrets scan (also each push to develop and main); pip-audit when requirements change; terraform fmt, validate and tflint in every root when `terraform/` changes. No secret, known-vulnerable dependency or broken plan lands unseen |
| `render-smoke.yml` | `pull_request`: ready PRs touching `terminal/static/**` or `qa/staging/**`; `workflow_dispatch` | PC | none | advisory | renders every page in Chromium at three widths against the real service started with `DESK_ENV=dev` (no login, scheduler or orders; outside requests blocked); a page that does not render |
| `image-build.yml` | `pull_request`: ready PRs to develop touching `Dockerfile` or `.dockerignore`; `workflow_dispatch` | GitHub ARM | none | advisory | the real Docker build of the production image; an image change builds before it merges |
| `deploy.yml` | `push`: to main on image paths; `workflow_dispatch`: a `sha` (rollback) | GitHub ARM | `id-token`, `issues` | none | re-gates the merged PR, builds the image on Cloud Build, points the VM at it (`ops/gcp/cd.sh`), succeeds once `/healthz` reports the commit; its job in the `production` environment is the GitHub deployment record; only reviewed, tested code runs in production |
| `infra.yml` | `push`: to main on `terraform/**` and the infra scripts; `workflow_dispatch` | GitHub ARM | `id-token` | none | `ops/gcp/tf_guard.py`, then a plan and apply per root (global, prod, the flat root); a held plan stops the run, and while `INFRA_APPROVAL_READY` is false the reviewer applies it locally (GCP); infrastructure only changes from reviewed code |
| `alerts.yml` | `schedule`: hourly; `workflow_dispatch`: `dry_run` | GitHub ARM | `issues` | none | watchdog for the service's own hourly alerts job: `healthz`, `alerts-stale`, `watchdog` issues only; the bot cannot report its own death |
| `issues.yml` | `pull_request`: closed, merged into develop | GitHub ARM | `issues` | none | closes issues named `Closes #n` (GitHub only does this on main) |
| `record-hashes.yml` | `schedule`: daily 06:40 UTC; `workflow_dispatch` | GitHub ARM | `contents` | none | appends the day's SHA-256 of the public record's curve to `curve-sha256.txt` on the `record-hashes` branch, after recomputing every earlier line from the public route and failing red on any mismatch (`ops/github/record_hashes.py`, #3263); its one push is fast-forward to that branch, which the rulesets keep append-only; no past day of the public curve changes unseen |
| `claude.yml` | `issue_comment`, `pull_request_review_comment`: one containing `@claude` (never on its own) | GitHub ARM | `id-token` | none | the Claude Code GitHub App does the task the comment asks: answers, or pushes a branch and opens a PR (below) |

The runner rule (`ops/tests/test_pc_runner.py`): a job holding a write-capable token or a secret, or one that must run
while the PC is off (a schedule, the gate, a deploy), runs on GitHub's ARM runner, never on the PC, whose runners run
PR code side by side; every PC job holds the read-only `GITHUB_TOKEN` only and checks out without keeping it. No
workflow names the retired GCP pools (2026-11-24, #3478).

Required to merge: the six checks the branch rulesets name (the rows marked required above;
`ops/github/rulesets.sh`, GitHub setup "Rulesets"). Admins may bypass them on `main` only:
the owner's break-glass, which the deploy review's docs commit still uses.

## The Claude workflow
`claude.yml` (owner, 2026-11-14) lets a session or the owner hand a task to the Claude Code GitHub App by writing
`@claude <task>` in an issue comment or a PR review comment. Only accounts with write access trigger it; bot comments
never do. It runs on the owner's Claude subscription token (`CLAUDE_CODE_OAUTH_TOKEN`), so it shares the
subscription's limits with every interactive session, and on a hosted ARM runner (Actions minutes, up to 30 per run).
It can comment, push a branch and open a PR to `develop`; it never merges, and its PR goes through `ci`,
`review-gates` and the `pr-driver` skill like any other. No money-path tasks (`ops/review_gates.py` MONEY_PATHS): those stay
with a session and the risk officer. One mention per task: each mention is a fresh run, and a second one on the same
issue or PR waits for the first. It works only once it is on `main` (GitHub runs `issue_comment` workflows from the
default branch).

## Where to look
- What shipped: `CHANGELOG.md` (newest first), `docs/releases/`, the release PRs (label `release`).
- What the machine is doing now: `/api/system` and `/healthz` on production; open `alert` issues.
- What it will do: `ROADMAP.md` and the open PRs to develop.
- Why: `docs/decisions/`.
- Cost: running costs; Actions minutes: `python3 ops/github/actions_minutes.py --days 7`.
- What a fill cost: the trade ledger (`lab/accounting/ledger.py`, its schema and fee matching in the module), served as
  `ledger.recent_fills[]` in `/api/desk` (`terminal/service.py` `slim_ledger`); the `ledger` job in
  `terminal/scheduler.py` syncs it.
