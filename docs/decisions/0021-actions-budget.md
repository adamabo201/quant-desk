# 0021: GitHub Actions on a budget: fewer runs, and a CI runner on Railway
Date: 2026-10-20 · Status: Accepted; the Railway runner part superseded by ADR 0032 (2026-11-01, CI on GCP runner pools)
## Context
GitHub stopped every Actions job on 2026-10-15 01:00 UTC: the $50 spending limit was used up. Measured from the runs
API (5,237 runs, 2026-10-01 to 15): 12,556 billable minutes, about $88 at list price before the plan's 3,000
included minutes, so the overage passed $20 on 2026-10-13 and $50 a day later. The limit was not eaten in two days by
one thing: it was a month of overage at a pace of about $255 per 30 days. 2026-10-14 alone was 4,652 minutes: 212
full `ci` runs over 58 PR branches (3.7 per PR, each about 15 billed minutes across six jobs), 44 releases (each a full
`ci` run on its PR plus gates and deployment runs, about a fifth of the day), gates 7 times per PR (every title, body
and label edit), and one PR pushed 70 times. The cuts of ADR 0018 (ARM runners, per-area jobs, data branch) lowered
the price per minute but not the volume. Modelled on October's runs, hosted-only cuts still land near $90 per 30
days at that pace, because six jobs with a one-minute floor run on every push of every PR. The owner (2026-10-20): cut it
massively so $50 covers a month, ideally half; offer something other than GitHub if it is cheaper.
## Decision
- Fewer and lighter runs, in code: the lab suite on a feature PR only for lab/, tests/ and the requirements, the
  service suite only for terminal's Python (the release PR still runs every suite); gates only on pushes, ready,
  base changes and the four labels it reads; releases at least three hours apart (`ops/release.sh`, exit 4,
  `--urgent --reason` for an incident fix), reversing the 2026-09-26 "no cap" decision. #1120's parallel lab suite
  is folded in.
- A self-hosted runner on Railway (`ops/ci-runner/`): two replicas, one job per fresh container, jobs as a
  non-root user that cannot read the registration key. GitHub bills no minutes for self-hosted runners; Railway
  bills the CPU and memory the jobs use. Every `ci` job but `docker` runs on it when the repository variable
  `CI_RUNS_ON` is `railway`, and falls back to GitHub's ARM runners when it is unset. `docker` (needs Docker),
  `gates-eval` (its token can post `review-gates`), `issues` and the workflows that use secrets (research, alerts,
  production, preview, staging smoke) stay on GitHub, inside the 3,000 included minutes (risk review of #1123).
- Rejected: moving CI to another hosted CI (CircleCI, Buildkite) means rewriting the rulesets and the review gate
  around foreign checks for the same per-minute model; a runner on the owner's Mac is offline six days a week.
## Expected outcome (how we will know)
- GitHub Actions overage under $5 per month (`ops/actions_minutes.py --days 30`), and the Railway runner service
  under $12 per month (Railway usage page), at October's PR pace.
- No release reaches production with a suite red: the release PR runs everything. Count release PRs that went red
  on a test a feature PR skipped; more than two a week means widening the feature-PR filters again.
## Status note (2026-10-23)
The Railway runner went live on 2026-10-23 at 08:03 UTC after three fixes: runner 2.338.0 (GitHub's minimum), 4 GB a replica and a worker count sized by the CPU quota (#1172). The first green run on it is 39921941321. Its cost is measured at the review.
## Status note (2026-10-23 19:00 UTC)
The owner: "don't wait for releases, ship as soon as ready." `RELEASE_GAP_MINUTES` now defaults to 0: a release runs whenever develop has merged code, still one at a time, with the live page check after each. Release ci runs on GitHub-hosted runners, so Actions minutes are watched against the $50 budget; set the variable to 180 to space releases again if they climb fast.
## Status note (2026-10-25)
The Actions budget reached 90% on 2026-10-24. The last hosted job of a release, ci's `docker` image build, now runs on
the Railway runner as `ops/image_check.py` (the Dockerfile replayed without Docker); the real build is the manual
`image-build` workflow. Hosted minutes left: `alerts` and `issues` (issues: write, kept off the self-hosted runner)
and the manual workflows.

## Review date
2026-11-20
## Outcome (filled at review)
Superseded on 2026-11-02 by ADR 0032: Self-hosted runner infrastructure migrated from Railway to dedicated GCP spot VM runner pools (`CI_RUNS_ON` and `CI_LIGHT_RUNS_ON`), eliminating GitHub Actions overage while accelerating heavy test execution and browser render-smoke. Hosted minutes stay well below monthly limits.
