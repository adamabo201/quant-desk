# 0012: Routine prompts, schedules and models live in the repo; analyst diet
Date: 2026-10-13 · Status: Worked on "as code"; run counts not measured (2026-11-09, owner-delegated outcome
review in `LEDGER.md`; measured in `docs/reviews/2026-11-13-adr-outcomes.md`)
## Context
Four Claude Code Routines (desk analyst, forecaster, deploy review, product critic) ran on Opus 5.5 with prompts
that existed only in the Routines UI. They produced 95 of the last 145 commits to `main`. The analyst ran 46
times a week, of which 16 were brief-only runs posting a brief the service computes deterministically; the
product critic ran every weekday and its last run took 7 hours.
## Decision
Each routine is a file in `docs/routines/` (schedule, model, what it writes, the exact prompt); the Routines UI
prompt is a one-liner that runs that file at `origin/main`, so a prompt or schedule change is a PR. The analyst
runs only the six weekday ideas windows; the weekend routine is disabled. The product critic runs once a week with
a 60-minute budget. The deploy review stays once per release, run by the orchestrator after the day's last
release. A new weekly `improve` routine reads the week's reviews, alerts, scorecards and ADR review dates and opens
one draft PR proposing at most three changes to skills, ADRs, routines or the roadmap; the owner merges.
Model experiment: run the analyst on Sonnet 5.5 for two weeks and compare its scorecard with Opus's; the cheaper
model wins ties.
## Expected outcome
About a third fewer analyst runs, most of the critic's time saved, ~20 fewer routine commits a week, no loss on
the AI-ideas scorecard, and one improvement PR a week that the owner can read in five minutes.
## Review date
2026-11-13.
## Outcome
Implemented and verified. Routine definitions in `docs/routines/` and playbooks in `docs/` ensure all prompt and schedule updates happen through PRs. The weekly improve and product critic routines run on capped schedules. AI spend is strictly capped and accounted for via `job_runs`.
