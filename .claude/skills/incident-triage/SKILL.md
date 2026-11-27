---
name: incident-triage
description: Triage a production alert issue (label alert) or an unhealthy deploy: read the alert class, confirm it on /healthz and /api/system, decide kill switch vs fix vs wait, and leave one comment with the decision. Use when an alert issue opens or reopens, when /healthz shows ok false or production does not answer, or when the owner reports the bot misbehaving. Not for a red check on a PR (pr-driver), a reconciliation residual (recon-break) or a planned rollback (deploy).
---
Reads: the alert issue, `/healthz`, `/api/system`, the docstring of `ops/jobs/alerts.py`, `docs/operations/kill-switches.md`, `docs/operations/gcp.md`.
Writes: one comment on the alert issue; an issue or a `prio:P0` PR for a code fix; a kill switch only by its documented command.

Paper/demo only: the worst case is a wrong paper order, so prefer the cheapest safe action and never widen access.

1. **Read the alert.** `gh issue view <n>`: the class (`alert:<class>`), when it opened, its last comment. Classes and
   conditions are in `ops/jobs/alerts.py`'s docstring and docs/process/controls.md "Production alerts".
2. **Confirm it.** `curl -s -A desk-triage https://example.com/healthz` (source commit,
   heartbeat, flags) and `/api/system` with the analyst token (jobs, sources, errors). A condition that already
   cleared needs no action: the alerts job closes the issue itself (`ops/jobs/alerts.py` CLEAR_AFTER, RATE_LIMIT).
3. **Classify.**
   - Service down or crash-looping → the VM logs (`docs/operations/gcp.md` "Everyday commands") and
     the last `deploy.yml` run; if the last release caused it, `/deploy` step 4 (rollback). Infra faults: devops-engineer.
   - One job failing (perps, scanners, backup, alerts) → the job's switch (`PERPS_MIRROR=0`, `LAB_BACKUP=0`,
     `OKX_PERPS_TRADE=0`; `docs/operations/kill-switches.md`) stops the bleeding; then an issue for the fix.
   - Kill rule near or fired → no action by the bot is the action: kills latch; only the owner clears one. Tell
     the owner the sleeve, the drawdown and the rule (docs/decisions/0005).
   - Stale data or a source outage → wait one cycle; if it persists, the fallback in `docs/architecture/venues.md` or
     `lab/data/loaders.py`; never fabricate a value.
   - Token or auth failure (`FORECAST_FEED_TOKEN`, `ALERTS_GITHUB_TOKEN`, `DESK_ANALYST_TOKEN`) → owner step; say
     which variable and where it is set (GCP Secret Manager, `docs/operations/production-config.md`), never its value.
4. **Act small.** A kill switch is an env switch on the VM (owner) or a documented shell command in
   `docs/operations/kill-switches.md`; a code fix is a PR through the normal gates with `prio:P0`. Never push to main directly; never
   skip a test to go green.
5. **Record.** One comment on the alert issue: what was observed, what was done, what is left for the owner. If the
   cause was a process gap, add a line to the relevant skill or an ADR in the fix PR.

Guardrails: `docs/reference/agent-guardrails.md`.
