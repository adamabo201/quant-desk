# 0003: develop → release PR → main; Railway deploys only green main
Date: 2026-09-26 · Status: Accepted; the deploy target (Railway) superseded by ADR 0031 (2026-10-30). The
develop → release PR → main flow stands; routine writes go to the `data` branch (`docs/routines/README.md`)
## Context
Early pushes to `main` deployed untested code and a broken image once reached production.
## Decision
Feature PRs merge into `develop` on green `ci` and `review-gates`. `ops/release.sh` opens a release PR to `main`,
waits for `ci`, merges, polls `/healthz`, writes release notes and auto-merges the back-merge. Railway's Wait for CI
deploys a `main` commit only when `ci` passed on that exact commit. Routines commit docs and forecasts to `main`
directly under an admin bypass; those commits do not deploy (`railway.json` watch patterns).
## Expected outcome
No deploy of an untested tree; a release is live within ~8 minutes of the merge; rollback is one revert.
## Review date
2026-12: count deploys that went live without green `ci` (target 0) and median merge-to-live time.
## Outcome
Flow held; deployment target updated from Railway to GCP (ADR 0031) on 2026-10-30. Feature PRs land on `develop` with required checks (`ci`, `review-gates`). Releases proceed through `ops/release.sh` to `main`, triggering Cloud Build and automated container restart verified via `/healthz` polling. Zero untested trees deployed.
