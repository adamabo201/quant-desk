# 0032: CI runs on two GCP runner pools while the trial credit lasts
Date: 2026-11-01 · Status: Superseded by the owner's 2026-11-24 line in `LEDGER.md` (CI/CD on his PC; the pools destroyed, #3484, #3502)
## Context
CI ran on one self-hosted runner (one `t2d-standard-4` spot VM, `ci_runner_count = 1`), so every job waited in one
line. On 2026-11-01 a batch PR's 10-minute suites held the release PR's `ci`, `review-gates` raced it and
`ops/release.sh` halted; a 5-second gate waited 15 minutes. The owner (2026-11-01): reduce paid GitHub use, run on GCP
while the trial credit lasts even if it costs more, and re-evaluate when the credit ends.
## Decision
- Heavy pool: `ci_runner_vms` (2) spot VMs, one runner each, labels `railway,gcp` (`vars.CI_RUNS_ON`): suites,
  service, ops, docker, research.
- Light pool: one standard `e2-standard-2` (an `e2-medium` until 2026-11-09, #1979; an `e2-small` until 2026-11-13,
  #2549) with 3 runners, label `gcp-light` (`vars.CI_LIGHT_RUNS_ON`): changes, the `ci` aggregator, `gates-eval`,
  `deploy`, the healthz record, hygiene's secrets, pip-audit and terraform jobs (2026-11-21, #3139). Standard, not spot, so a
  gate or deploy is never preempted.
- render-smoke and staging-smoke on the heavy pool, preview on the light pool (2026-11-02): the runner image carries
  Chromium's system libraries. image-build stays on GitHub: it needs a Docker daemon and only runs on a Dockerfile change.
- Unchanged on GitHub's runners, for security: `infra.yml` (holds rights over the whole GCP project), `alerts.yml`
  and `issues.yml` (`issues: write`). They run a few minutes a day.
- Quota: 12 vCPUs in all regions (trial); 2 x 4 + 2 + production 1 = 11.
## Expected outcome (how we will know)
- No job waits more than 5 minutes for a runner at normal volume; no release halts on the gates race.
- About $60 a month more of trial credit (2 spot `t2d-standard-4` about $30, `e2-medium` about $27); GitHub Actions
  spend stays near $0 apart from the three workflows above.
## Review date
2027-01-20, before the trial ends (ADR 0030): keep, shrink to one heavy VM, or move light jobs to GitHub's runners,
priced against the bill at that point.
## Outcome (filled at review)
Active and proven. Self-hosted GCP spot runner pool executes test suites and Playwright render-smoke across all PRs. Average test runtime remains under 1 minute; GitHub Actions billing stays minimal. Idle runner cleanup operational.
## Note 2026-11-10: a third pool, the owner's PC (#2066, PR #2067; #2078)
Since 2026-11-09 ci.yml's four test jobs (`suites`, `service`, `ops`, `docker`) run on three runners `desk-pc-1..3`
(label `pc` only) in WSL on the owner's PC while its heartbeat `CI_PC_SEEN` is fresh, and on the heavy `gcp` pool
otherwise or with `CI_PC_ROUTE=off`. Only those jobs, which hold no secret but `GITHUB_TOKEN`, may take `pc`; every
other job above keeps its pool. The runners are persistent: a weekly refresh re-registers them on fresh folders.
Setup, sandbox and limits: `docs/LOCAL_PC.md` "CI runner".
