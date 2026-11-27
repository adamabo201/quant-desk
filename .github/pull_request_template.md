<!-- One PR per change, base `develop` (release PRs release/candidate -> main are opened by ops/release.sh).
     Keep this description current: it is the record of what changed and why, not the chat. -->

**Role:** <!-- quant-researcher | backend-engineer | frontend-engineer | devops-engineer | risk-officer -->

## Goal
Closes #<!-- issue number; every PR has an issue -->

<!-- One or two sentences: the problem and the outcome. -->

## What changed
-

## Acceptance criteria
<!-- Copied from the issue; tick each one with its evidence below. -->
- [ ]

## Tests and evidence
<!-- The suites by their own exit codes, new tests (fail before, pass after), backtest/trial ids, screenshots. -->
<!-- Use an isolated review environment on the Dockerfile's Python and install both dependency files:
     python -m pip install --require-hashes --no-deps -r requirements-test.lock
     If setup is unavailable, cite appropriate successful exact-head CI covering the required suites or mark
     validation incomplete. Do not skip mandatory test dependencies or claim an unexecuted local pass. -->
- [ ] `python -m unittest discover -s tests -t . -q`
- [ ] `python -m unittest tests.terminal.test_service tests.terminal.test_replay -q`
- [ ] `node --test terminal/static/*-test.mjs` and `node --check` on terminal/static/*.js
- [ ] The title says what changed: the release writes it into CHANGELOG.md (no fragment)

## Risk
- Money paths touched (orders, sizing, stops, limits, venues, allocation, requirements.txt, requirements-test.txt)? <!-- yes -> risk:approve required -->
- Paper/demo only, research gate untouched:
- Service variables (Secret Manager, desk-env) or deploy config changed:

## Rollback
<!-- How to undo: revert the merge commit, flip a kill switch (which variable), or data to restore. -->

## Screens (UI changes)
<!-- 375 / 1024 / 1440 px from the dev proxy against live data. Delete this section for non-UI PRs. -->

<!-- Open as a draft (`gh pr create --draft`) and mark ready (`gh pr ready <n>`) on hand-off: drafts run no CI.
     Reviews: on a money path, risk posts its verdict with ops/verdict.sh (comment + label); `review-gates` accepts
     risk:approve only when the verdict names the current head, and shows pending until then. QA is on demand;
     qa:block / risk:block stop any PR. -->
