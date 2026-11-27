---
name: deploy
description: Release develop to production: merge the waiting green PRs, run ops/release.sh (release PR, CI, merge, health check, live smoke check, release notes, auto-merged back-merge), then roll back if the deploy is not healthy. Use when asked to release, ship to production, deploy or roll back, when production is not live after a release, or when two or more green PRs are waiting. Not for driving one PR to green (pr-driver) or changing the deploy pipeline, CI or infra (devops-engineer).
---
Reads: the open PRs into `develop` and their checks, `/healthz`, the `deploy.yml` run, `docs/operations/gcp.md`, `docs/operations/kill-switches.md`.
Writes: merges into `develop`; the release through `ops/release.sh` (the release PR, `CHANGELOG.md`, the `Live:` comment, issue comments, the back-merge); a revert PR after a rollback.

1. **Land the waiting PRs** (`gh pr list --base develop`, `gh pr checks <n>`): only ready PRs whose required
   checks are all green, merged one at a time exactly as the `pr-driver` skill's steps 2 and 4 say (green means all of
   it, merge commit, conflicts by merging develop into the branch). Release after each landed batch: no daily cap.
2. **Release-only conflict rule.** On a `lab/results/trials.jsonl` conflict take the union (append-only; drop
   identical duplicate lines) and rebuild the leaderboard with
   `.venv/bin/python -c "from lab.research import registry; registry.leaderboard()"`. A clean develop merge keeps the risk
   verdict; only a hand-resolved conflict or an edit inside the merge needs a new one.
3. **Run it.** On a clean tree, after `git fetch --prune` (a stale `release/candidate` ref fails as "stale info")
   and at least a minute after the last merge into develop (GitHub links a merge commit to its PR with a lag, so the gate reads "commits on develop that no PR brought
   in"), run `ops/release.sh --dry-run` to see the checks and notes, then `ops/release.sh`. Releases ship
   as soon as ready (owner, 2026-10-23 and 2026-10-30: no gap; `RELEASE_GAP_MINUTES` defaults to 0). A gap only
   applies when someone sets that variable: then `RELEASE DEFERRED` (exit 4) pushes nothing and `--urgent --reason
   "<why>"` overrides it. One release run at a time: if the release PR is claimed by another run (its body says
   so, under ~50 min old) or that run re-pushes the candidate, this run stops with exit 5 and leaves the PR to it.
   It runs no suites locally: it opens or reuses the release PR, waits for its `ci`, merges, polls `/healthz`, sets the
   back-merge PR to auto-merge, runs the live smoke check and posts one `Live:` comment on the release PR (the live
   commit, liveness and the smoke result; a failed release posts its own single comment instead). About 2.5 minutes to the merge and 5.5 to 7.5 until
   live. A PR that needs a look first runs on the owner's PC or the dev proxy (staging previews are retired, #3478). Never merge or
   release the `staging` branch; it is a deploy pointer.
   If `/healthz` is unreachable from this machine, release.sh falls back to the `deploy.yml` run for the
   merge sha and prints "live <sha> (per deploy.yml run <id>; /healthz unreachable from here)" on success.
4. **Not live or unhealthy.** If it prints DEPLOY NOT LIVE (after `DEPLOY_WAIT`, 20 min by default) or `/healthz`
   shows `ok: false` after the deploy, first check whether `deploy.yml` ran for the merge at all
   (`gh api 'repos/{owner}/{repo}/actions/workflows/deploy.yml/runs?per_page=3' -q '.workflow_runs[] | [.head_sha,
   .conclusion] | @tsv'`; it runs only for a push that touches its `paths`, and can queue behind PR jobs on the
   self-hosted runners). If it
   did not run, release.sh also skipped the back-merge: open it by hand (`gh pr create --base develop --head main
   --label release`, then auto-merge). Otherwise read its run summary first: a deploy that never went live has
   already put the previous image back when that was safe ("reverted": `/healthz` reports the previous release, and
   the `alert:deploy` issue links the run; go straight to the revert PR below), or says why it did not ("not
   reverted": a migration or a kill, pause, cap or state-file change). Then its job log and the VM logs
   (`docs/operations/gcp.md` "Everyday commands", owner's gcloud). Rollback, the commands in `docs/operations/gcp.md` "Roll back a release":
   first its step 0: if the faulty release added a migration (`lab/core/migrations`) or changed what `lab/trading/live.py`
   writes to `state.json`, what `lab/explore/trader.py` writes to `explore_state.json`, or a kill, pause or cap, do not redeploy the old sha (the old code refuses the database or
   can drop a latched kill): revert forward. Otherwise `gh workflow run deploy.yml --ref main -f sha=<previous release
   commit>` (no PR, no gate; no rebuild while its image is among the five the registry keeps, so it is a metadata
   flip of a minute or two), and after any rollback check that every latched kill, pause and the restore fence are
   as before (gcp.md "After any rollback"). Then revert the
   faulty PR's merge commit in a PR to `develop` and release, or the next release deploys it again. `review-gates`
   judges a revert as a feature PR, and a `release` label does nothing on it: a money-path diff
   needs `risk:approve`. A kill switch beats a rollback
   when the fault is one job: the switches and sleeve kills in `docs/operations/kill-switches.md` (`PERPS_MIRROR=0`,
   `OKX_PERPS_TRADE=0`, `DESK_PAUSE=1`); the release rollback commands are `docs/operations/gcp.md`. Never force-push main, and never push code to main directly. Tell the owner what happened.
5. **Check what shipped, live** (owner rule 2026-10-23: green `ci` and `/healthz` passed release #1200 while the
   Desk had collapsed to one chart). Once it prints `live <sha>`, `ops/release.sh` renders every page of the live
   commit against live data at 1440 and 375 px (`ops/live_smoke.sh`, PR #1219) and puts the result in the `Live:`
   comment: exit 7 means a page has problems, so fix forward now (`--urgent`). If the check could not run, run
   `ops/live_smoke.sh` by hand. Then open each shipped item on its page and say in your report to the owner that you
   saw it (no extra comment on the release PR).
6. Deploy review, on demand only (no schedule since 2026-11-12, #2307): when the owner asks, or the release touches
   MONEY_PATHS, start one fresh subagent as the devops-engineer that follows `docs/process/deploy-review-playbook.md`
   (`python3 ops/github/review_target.py` makes a repeated run write nothing).
7. The release commit writes one CHANGELOG.md entry per PR from its title (and folds any old `changelog.d/`
   fragment). A review's "Next changes" go to `ROADMAP.md` or an
   existing tracking issue, never to one issue per finding (ADR 0011).
8. Tell the owner what shipped (the release PR and its notes), in plain words.
9. **Issues.** Once live, `ops/release.sh` comments once on each issue a released PR closes ("Live in production:
   release #N"); add nothing by hand. A halted or failed release that leaves work blocked gets one comment on each
   affected issue saying what blocks it (`pr-driver` step 7).

Guardrails: `docs/reference/agent-guardrails.md`.
