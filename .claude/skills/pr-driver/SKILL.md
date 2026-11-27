---
name: pr-driver
description: Drive one pull request from open to merged into develop without the owner's click: watch its CI and reviews, fix what is red, merge when every required check is green, hand it to the next release, and leave a plain-language summary the owner can read later. Use for any PR you opened or were asked to get merged, and whenever a PR event (CI, review, conflict) arrives. Not for releasing develop to main (deploy) or reviewing someone else's PR (risk-officer).
---
Reads: the PR's checks, reviews and diff; MONEY_PATHS in `ops/review_gates.py`.
Writes: fix pushes to its own PR, the PR body, the merge into `develop`, issue comments and labels; the release goes to `deploy`.

Owner decision (2026-10-13, ADR 0017): approve and merge PRs and release to production without asking, provided
every required check is green, no ruleset is bypassed, and the owner can trace each change in plain words.

1. **Scope.** A PR you opened, or one the owner asked you to drive. Never touch a PR another session is driving
   (its last comment or a push in the last hour says so). Never push to someone else's branch with history rewrites.
2. **Green means all of it.** `ci`, `suites`, `service`, `ops`, `docker`, `review-gates` (rulesets,
   `ops/github/rulesets.sh`). On a money path (`MONEY_PATHS` in `ops/review_gates.py`) a `risk:approve` naming the
   head is required: start the risk-officer agent, once, with the plan and the diff; never self-approve as the
   builder (ADR 0016). After the verdict, a non-merge commit keeps it only when every file is a test or docs file
   by the gate's own lists (`is_test_file`, `is_doc_file` in `ops/review_gates.py`; a plan in `.claude/plans/` is
   neither): put a reviewer's wording fix in before the verdict is recorded, or expect one re-review.
   Pending is not green. Every push to a PR costs a ci run (ADR 0021): batch your fixes, run
   `python3 ops/check.py` first (the suites the diff needs, including the ops suite for `.claude/` and `docs/` that a
   feature PR's ci skips; the release PR runs everything), and push once. A red check is yours: reproduce it with
   `python3 ops/check.py <suite>`, fix, push once validated. A failure that is red on `develop` too is reported, not worked around.
   Retry limit: two rework rounds (a red `ci` or a risk BLOCK, then a fix push). At the third, stop: `gh pr edit <n>
   --add-label status:needs-user`, comment once what failed, add a `Recommendation:` line to its issue's body (step 6),
   and leave it to the owner (the label puts it on #1220).
   Never skip, disable or quarantine a test to get green; never kick CI with an empty commit; never bypass a
   ruleset or use an admin override. If GitHub blocks the merge, say which rule and what setting would change it.
   `review-gates` pending "waiting for ci" is not red: the gate judges again when `ci` completes. `gates-sweep` is
   best effort (GitHub starts its cron every few hours, not every 15 minutes), so do not wait for it. Still pending
   some minutes after `ci` concluded: dispatch it once
   (`gh workflow run gates.yml --ref main -f pr=<n>`). Never re-run a gates run: the rerun joins the PR's
   concurrency group and cancels the queued evaluation. A gate fix merged to develop reaches your PR only after you
   merge develop into it and push (the gate runs the PR's base rules; a label toggle reuses them).
   `ci` pending with no jobs while an older run of the same PR sits queued: that run holds the `ci-<PR#>` concurrency
   group; `gh run cancel` may not free it, `gh api -X POST repos/example-owner/polymarket-research-desk/actions/runs/<id>/force-cancel` does (#2549).
   No check at all ten minutes after a push: read `gh pr view <n> --json mergeable --jq .mergeable` before waiting
   longer. `CONFLICTING` gets no `ci` run: rebase on `origin/develop`, resolve, run `ops/check.py`, push once (#2859).
3. **Reviews.** A human reviewer's small ask (nit, rename, a test) is pushed; a large one (design, schema, API) is
   answered with a proposal and left to the owner. Bot findings are claims to verify, not orders.
4. **Merge.** Merge commit into `develop` (`gh pr merge <n> --merge --delete-branch=false`), one PR at a time,
   then the next green one. A PR that changes `terminal/static/` or `qa/staging/` waits for the non-required
   `pages` check first: `gh pr merge` succeeds with it red (#3618). This is the one merge procedure; the `deploy` skill uses it for every waiting PR. If the session's permission check refuses the merge, do not retry it or look for
   another route: say so on the PR and to the owner in one line.
   Conflicts: merge `develop` into the branch, resolve, re-run the suites, push. After any rebase or develop merge,
   a new migration in `lab/core/migrations/` whose number develop took meanwhile is renumbered to the next free one
   (`python3 ops/check.py` flags it).
5. **Release.** Hand over to the `deploy` skill. `ops/release.sh` runs one at a time (exit 5: another run owns
   the release PR; stop at the develop merge and say "rides the next release" on the PR); releases ship as soon as
   ready (no gap, owner 2026-10-23). Once it is live, open the item on the live page (`deploy` step 5). Not live or
   `ok: false` → `deploy` step 4 and one message to the owner; a red live smoke check → fix forward now.
6. **Trace, quietly** (owner, 2026-11-09: ~1,400 machine comments in 30 days). **At most one comment per PR, and
   none for a routine merge into develop.** The PR body is the trace: keep its What & Why and Verification current
   (`gh pr edit <n> --body-file <file>`, which notifies nobody) so the owner can read in 30 seconds what changed,
   why, what it does not do and where to look. The body file is this PR's own (`mktemp`, or a file in its worktree
   named for the branch), never a shared name like `body.md`: two sessions once swapped PR bodies that way (#2174).
   A question the owner must answer goes on the PR's issue with `status:needs-user`, which #1220 lists until he
   answers, and that issue's body gets one line starting `Recommendation:` with the answer you advise: the tower
   lifts the first such body line, never a comment, and shows "no recommendation written" without it (#2928). A comment is for what the body cannot hold: a blocker that needs a
   human, or a reviewer's question answered. Tell the owner the same lines in your final report.
   No model names, no session ids in commits or PR bodies. The PR title is its `CHANGELOG.md` line: keep it saying
   what changed.
7. **Issues, every time, unasked** (owner, 2026-11-01: the owner tracks work through issues, not chat).
   - No PR without an issue: reuse an open one (`gh issue list --state open`) or open one with Scope and Acceptance
     Criteria, label it `in-progress`; the PR body's first paragraph is only `Closes #n` (a blank line after it;
     `Closes #n. more text` or a `Refs` line in the same paragraph closes nothing, `ops/github/issue_closure.py`).
   - When the PR opens, one comment on the issue: the PR link and one line on the approach (owner, 2026-11-09). The
     merge and the live release comment by themselves (below, and `ops/release.sh`); otherwise comment only when the
     issue is blocked: why, and who unblocks.
   - On the merge into develop, `issues.yml` closes each `Closes #n` issue with its own one comment (GitHub fires
     `Closes` only on main). Check it closed and remove `in-progress`; close it by hand, with one line naming the PR,
     only if the workflow did not.
   - A follow-up found on the way gets its own issue at once, linked from the parent. A duplicate, superseded or
     abandoned issue is closed as not planned, with one line saying why. Never delete an issue; closing keeps the trail.
   - Before ending a turn, every issue you touched is in its true state. No status comments on #1220 or #1522: the
     control tower rewrites #1220's body (`ops/jobs/control_tower.py --apply` after a merge).
8. **Stop conditions** (tell the owner, do not proceed): a change that needs a secret, a purchase, a live order,
   a dashboard-only change, an admin bypass, or a disagreement with a reviewer that a second round did not settle.

## PR hygiene (AGENTS.md "Shipping")
- Conventional-commit titles, What & Why + Verification in the body, regression test with every fix, targeted
  suite locally before one batched push.
- Leases, rebase before opening, a develop merge once open, and suites: AGENTS.md "Session start and leases" and "Shipping".
  Only the owner changes `LAB_LIVE_EXECUTE` (AGENTS.md "Execution safety"); releases only via `ops/release.sh`.

Guardrails: `docs/reference/agent-guardrails.md`.

## Never again
- Never resolve a rebase conflict by taking one side's whole file; re-apply your hunks and check `git diff origin/develop -- <file>` before pushing. (2026-10-29; seen 1x)
