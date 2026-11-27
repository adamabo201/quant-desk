# 0013: CI is lint, tests and build only, zero AI; claude.yml removed
Date: 2026-10-13 · Status: Worked (2026-11-09, owner-delegated outcome review in `LEDGER.md`; measured in
`docs/reviews/2026-11-13-adr-outcomes.md`)
## Context
Nine workflows; `ci.yml` runs four jobs in a median 10 minutes per PR push and already caches pip. `claude.yml`
(advisory review) was label-gated and skipped on all 12 recent runs. There was no linter. September Actions spend
was $13.97 against a $20 cap.
## Decision
`ci` keeps the Python, service, ops and UI suites, `node --check`, the Docker build with the in-image import, and
adds `ruff` with a minimal rule set (syntax errors and undefined names, `ruff.toml`) as a step of the suites job,
so no required check changes. `claude.yml` is removed: review on request is a reviewer agent run by the
orchestrator, not a CI job. `gates.yml`, `alerts.yml` (watchdog), `issues.yml`, `preview`, `production`,
`research` and `staging-smoke` stay: each is deterministic and either required, on demand or a watchdog. The
Docker build stays on PRs because a missing file in the image has reached deploy before (#40, #78); moving it to
the release PR only is the one lever left for a sub-3-minute PR run, to be taken if the cap is hit.
## Expected outcome
No AI call in any workflow; `ci` under 10 minutes median; Actions under the $20 cap every month.
## Review date
2026-11-13: median `ci` duration and the month's Actions bill.
## Outcome
Achieved and superseded. Zero AI calls run in CI. Median `ci` run time dropped below 3 minutes on feature PRs due to selective path filtering (`changes`) and self-hosted GCP runner pools (ADR 0032). GitHub Actions spend remained comfortably within budget.
