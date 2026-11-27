#!/usr/bin/env python3
"""The `review-gates` check on every pull request (docs/process/process.md, .github/workflows/gates.yml).

The review rules are enforced by this check (required by the branch rulesets of the org's Team plan, once
applied: ops/github/rulesets.sh) and by ops/release.sh, which merges nothing whose checks are red.

Lean process (user decision 2026-09-26: ship a lot while the desk is young; guard rails get re-tightened by user
decision once it is production- or latency-sensitive). QA is on demand, not a gate; the one required verdict is risk's,
and only on money paths, which since the user's 2026-10-07 decision ("less bureaucracy") are the order core alone: code
that can place, size, stop or kill orders, or decide what trades. A PR passes when:

- feature PR (base develop, or main since the trunk-based flow, #1636) that touches no money path: no verdict is needed (`ci` is its own required check);
- feature PR that touches a money path: label `risk:approve`, backed by a RISK verdict comment posted with
  ops/verdict.sh (its marker: the comment ends with `Verdict: RISK APPROVE <sha>` then `Role: risk-officer`, a
  session's attribution footer after it allowed; any other `Verdict:` line is ignored, #208). One verdict counts per commit (the last posted for it), and the one on
  the newest reviewed commit decides; verdicts on older heads are ignored. It names a commit V of this PR such
  that every non-merge commit of the PR is V or an ancestor of V, except that commits after V that touch only test
  files (TEST_FILES, #65) or docs and changelog files (DOC_FILES), none of them a money path, keep it current. Merges of the PR's base branch (develop or main) after the verdict keep it
  current when each money-path file at the head is the base's version or the clean three-way merge of the reviewed one
  with the base's (#78, merged_money_changes; the reviewed text alone passes only when the base left the file alone, #113). The risk officer runs the suites itself; a QA verdict is not required;
- release PR (release/candidate -> main only, opened by ops/release.sh): label `release`;
- back-merge PR (main -> develop, opened by ops/release.sh after a release): label `release`;
- any PR but a back-merge: `lab/results/trials.jsonl` only grows (AGENTS.md: append-only; the rule of
  ops/pc/trials_guard.py): its text at the PR's merge base is an exact prefix of its text at the head, so a PR that edits,
  reorders or deletes a trial row fails whatever its labels (trials_rewrite, #2102);
- any PR: no `qa:block` / `risk:block` label (any reviewer can still stop a PR; ops/verdict.sh sets them).
Since 2026-11-22 (owner, simplification 9a) no commit needs a `Role:` trailer and no PR a changelog fragment:
ops/release.sh writes CHANGELOG.md from the released PRs' titles (ops/changelog.py).

A PR into main from a feature branch is judged exactly like a feature PR into develop (trunk-based flow, #1636 step
1); the release-candidate and back-merge rules above stay until ops/release.sh retires (#1636 step 4).
A PR from or into `staging` fails: that branch was the staging preview's deploy pointer (preview.yml, removed in
#3484), never merged anywhere.

Money paths are code files (MONEY_PATHS) plus data that decides what trades: an experiment switched live, a
change to or deletion of a live experiment, a verdict/selected/holdout/holdout_stale change in
lab/results/*.json, and a new results file whose verdict is PASS or INCUBATE. Files on NOTIFY_PATHS (the scheduler,
the service, data, scanners, forecasts, the image, the test guards, the controls other than this
file, MONEY_PATHS since #2662) were money paths until 2026-10-07: the check names them in a `risk notice: <files> (no
verdict required)` line and never fails on them. NOT_MONEY (2026-11-22, plan step 12) takes out of MONEY_PATHS' globs
the files that hold no secret, identity or deploy right and move nothing; a NOT_MONEY workflow whose head text gains
one is a money path again (workflow_rights).

API limits: GitHub's PR commits endpoint returns at most 250 commits, so a feature PR with 250 or more fails
(split it); the PR files endpoint returns at most 3,000 files and omits the patch of very large diffs (a toml
without a patch counts as switching live).

gates.yml runs this file from the PR's base commit. The workflow YAML itself runs from the PR (GitHub's rule for
`pull_request`; `pull_request_target` now always runs the default branch's copy, which is main, and a probe on
2026-09-26 produced no run at all), so a PR could still edit gates.yml to skip the check. ops/release.sh closes that:
it re-runs origin/main's copy of this file against every PR merged since the last release and refuses the release if
any fails. (Until 2026-10-07 every .github/* change also needed risk:approve; since 2026-10-24 the workflows do again,
all but NOT_MONEY's since 2026-11-22.)
The check itself is the commit status `review-gates` that gates.yml posts from this script's exit code: 0 success,
3 pending (only WAITING failures: the PR waits for its risk reviewer; no red X, no failure notification), anything
else failure. Every caller other than gates.yml (ops/release.sh's re-gate) treats a non-zero exit as a fail.

Stdlib only; talks to GitHub through the `gh` CLI. Usage: review_gates.py <pr-number> [--repo owner/name]
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from urllib.parse import quote

# A changed experiment file whose diff adds `live = true` (or whose patch GitHub omits) is reported as this
# pseudo-path, so the money-path list and the check's output both name it.
LIVE_TOML = "lab/experiments/*.toml (*)"
LIVE_LINE = re.compile(r"^\+\s*live\s*=\s*true\b|^-\s*live\s*=", re.M)
# Changes to these fields of lab/results/<name>.json are money paths (see content_changes).
RESULTS_JSON = "lab/results/*.json (*)"
TRADING_FIELDS = ("verdict", "selected", "holdout", "holdout_stale")  # lab/trading/live.py passing() and weights
TRADES = ("PASS", "INCUBATE")  # verdicts lab/trading/live.py trades
TRIALS = "lab/results/trials.jsonl"  # append-only (trials_rewrite)
# The PR commits API lists at most 250 commits; past that the ancestry check cannot see every commit.
MAX_COMMITS = 250

# The order core (user decision 2026-10-07, "less bureaucracy"): code that can place, size, stop or kill orders, or that
# decides what trades. A diff touching any of them needs a risk-officer APPROVE. Every other PR ships on green `ci` and
# this check (block labels, the append-only trials file) with an optional, non-blocking review (QA on demand).
# Every order, cancel and transfer goes through lab/trading/live.py, lab/venues/* or
# lab/predmarkets/kalshi_account.py, each of which calls lab/trading/safety.py's guard first.
MONEY_PATHS = (
    "lab/venues/*",            # the venue adapters: every order, cancel and transfer
    "ops/jobs/desk_ideas.py",  # the model's ideas the AI-ideas sleeve books with AI_IDEAS_TRADE=1 (ADR 0035)
    "ops/jobs/desk_brief.py",  # builds the news and catalyst inputs the AI-ideas prompt reads (#2032 risk review)
    # Quant Desk ratings (#2478, ADR 0038): the universe, facts, contract and store the ratings sleeve trades from, and
    # the PC rater and the production rater that make them (the batch rater, #3163)
    "lab/ratings/*",
    "ops/pc/ratings_local.py",
    "ops/jobs/ratings_fallback.py",
    # The explore tier (lab/explore/PROTOCOL.md, ADR 0007; #2291): the trader the scheduler runs every session, the rules
    # it sizes, kills and pauses by (lab/explore/trader.py and roster.py, in the C6 lines below), and the committed
    # roster (start, members, sizes) and cards they read.
    "lab/explore/*.toml",
    # The files that decide what production runs (ADR 0031, #1605; they replace the old platform file: a second
    # production copy would run every order job twice): the deploy workflow (under .github/workflows/* below), its script (ops/gcp/cd.sh, below) and the VM.
    "terraform/prod_vm*",      # the production VM: one desk container, its env and its restart rules
    "terraform/variables.tf",  # variable defaults and switches (prod_live, ...)
    "terraform/*.tfvars",      # variable values applied by infra.yml
    # The workflows (owner decision 2026-10-24; narrowed 2026-11-22, plan step 12): every workflow but NOT_MONEY's
    # two, since each other one holds a secret, a Google identity, a write right or the self-hosted runners, and a new
    # workflow is reviewed until it is shown to hold none; a moved one that gains any is a money path again
    # (workflow_rights). The GCP runner image (ops/ci-runner/*) left with its pools (#3502).
    ".github/workflows/*",
    "terraform/deploy.tf",     # the deploy identity's rights on the production VM (added 2026-11-22, step 12)
    LIVE_TOML,                 # an experiment switched live, or a live one changed or deleted (see fetch)
    RESULTS_JSON,              # a verdict/selected/holdout_stale change in a results file (see fetch)
    # The homes the repository reorganization moves the files above into (.claude/plans/2026-11-11-repo-organization-
    # code.md, phase C0b): registered before any move, so a moved file never ships without a verdict. Each matches no
    # file until its phase (ops/tests/test_paths_exist.py PENDING_MOVE); that phase removes the old entry above.
    "lab/trading/*",                      # C13: the order paths. live.py: the Alpaca strategy trader (orders,
                                          # weights, allocation caps, sleeve kills, the entry fence); perps.py:
                                          # OKX/Bybit demo perps, the hedge and the mirror, their sizes and budget;
                                          # safety.py: STAGING=1, the switch that turns every order and transfer
                                          # off, and the explore entry gate; exits.py: stops and exits;
                                          # switch_crypto_venue.py: the venue-switch flatten (sells through
                                          # live._send) and the fill-book epoch/re-incept; probe.py: probes buy and
                                          # sell; pretrade.py: the price and short checks that hold AI-sleeve
                                          # entries (#1997); switches.py, decision_trace.py: the owner switches
                                          # and the traces of what the trader decided
    "lab/predmarkets/kalshi_trader.py",   # C9: Kalshi demo orders for tradeable signals
    "lab/predmarkets/kalshi_perps.py",    # C9: Kalshi demo perps: the unwind
    "lab/predmarkets/kalshi_account.py",  # C9: the Kalshi order wire: order POSTs, re-sends adopted by client order
                                          # id, transfers
    "lab/predmarkets/paper_book.py",      # C9: EARN_FIRST: which Kalshi scanners may send demo orders at all
                                          # (shadow-only rule)
    "lab/strategies/*",                   # C12: signals and weights of live sleeves (the strategy library and
                                          # its family modules)
    "lab/analyst/documents.py",           # C8: the AI-ideas sleeve's entries, exits and stops
    "lab/research/registry.py",           # C10: the research gate: which experiments PASS or INCUBATE, and so
                                          # trade
    # #2933 (ADR 0040 on): read on every Experiment.load through registry.gate_problems, so they decide what loads live
    "lab/research/spent_windows.py",            # the spent-window rule: refuses a toml, which then loads live = False
    "lab/research/spent_windows_baseline.txt",  # the exempt tomls: a dropped or malformed line refuses or halts
    "lab/research/studies/desk_reality_check.py",  # counts the looks the rule reads for a toml outside the baseline
    "lab/research/studies/__init__.py",         # package init that runs on every import of desk_reality_check
    "lab/explore/roster.py",              # C6: the explore tier's rules (#2291, above)
    "lab/explore/trader.py",              # C6: the explore trader (#2291, above)
    "lab/scanners/tokenized.py",          # #2393: which names the tokenized-gap sleeve trades, the side, the order
                                          # they take its budget in and the price it is sized on
    "lab/accounting/fill_nav.py",         # #2393: its unreconciled count clears or holds the restore fence and the
                                          # venue switch's re-incept; split/targets book fenced exits to sleeves
    # #2393: package __init__ files that run on every import of a money module above (an ungated hook otherwise)
    "lab/scanners/__init__.py",
    "lab/explore/__init__.py",
    "lab/accounting/__init__.py",
    # #2645: the same for every other package above a money module, and lab/core (fill_nav imports lab.core.build_info)
    "lab/__init__.py",
    "lab/predmarkets/__init__.py",
    "lab/analyst/__init__.py",
    "lab/research/__init__.py",
    "lab/core/__init__.py",
    "ops/jobs/__init__.py",
    # #2662: run at import by fill_nav (build_info.commit, its source_commit) and live.py (the lab.data package init)
    "lab/core/build_info.py",
    "lab/data/__init__.py",
    # #2662: the gate itself. Its lists decide what needs a verdict, so dropping a MONEY_PATHS entry needs one too
    # (ops/tests/test_review_gates.py pins the lists, but a test file changes without a verdict).
    "ops/review_gates.py",
    "ops/gcp/cd.sh",                      # O3: builds the image and points the production VM at it
    "terraform/global/*",                 # T1: the terraform roots and the VM module (terraform plan T0)
    "terraform/envs/prod/*",              # T1
    "terraform/modules/desk_vm/*",        # T4
    "terraform/*variables.tf",            # T1: every root's variables.tf (fnmatch's `*` crosses `/`)
)

# Files a MONEY_PATHS glob matches that cannot move money (2026-11-22, plan step 12): each holds no secret, no Google
# identity and no deploy right, and sends, sizes and stops nothing. They get a risk notice (NOTIFY_PATHS) instead.
NOT_MONEY = (
    ".github/workflows/image-build.yml",  # a test build of the image on a GitHub-hosted runner; contents: read only
    ".github/workflows/issues.yml",       # closes the issues a merged PR names; GitHub-hosted, issues: write only
    "terraform/*README.md",               # the roots' and modules' docs
    "terraform/global/budget.tf",         # the billing budget: it e-mails the owner and stops nothing
)
# What makes a NOT_MONEY workflow a money path again (workflow_rights). It fails closed: when in doubt, money. A word
# in WORKFLOW_ANY_TEXT anywhere in the text, comments included: a secret (`secrets.X`, `secrets['X']`, `toJSON(secrets)`,
# `secrets: inherit`), an OIDC identity, a deployment environment, a base-context trigger (pull_request_target,
# workflow_run), a call into or from another workflow (by `./` or full repository path), write-all, a YAML escape or
# tag that could spell any of these in disguise. Then, in the text without its comments, each token in WORKFLOW_LINES
# only on a line its pattern allows: a write right only as a block-style `issues: write`, `permissions:` only as a
# block (flow-style `{contents: write}` and quoted keys fail), a runner only a GitHub-hosted ubuntu one, an action only
# pinned by commit sha, a concurrency group only the workflow's own (`<stem>-...`, never another workflow's group).
WORKFLOW_ANY_TEXT = re.compile(r"secrets|id-token|environment|pull_request_target|workflow_run|workflow_call"
                               r"|\.github/workflows|write-all|\\[xuUN]|!!|!<", re.I)
WORKFLOW_LINES = {
    r"\bwrite\b": r"[ \t]*issues[ \t]*:[ \t]*write[ \t]*",
    r"\bpermissions\b": r"[ \t]*permissions[ \t]*:[ \t]*",
    r"\bruns-on\b": r"[ \t]*runs-on[ \t]*:[ \t]*ubuntu-[\w.-]+[ \t]*",
    r"\buses\b": r"[ \t]*(?:-[ \t]+)?uses[ \t]*:[ \t]*[\w-]+/[\w./-]+@[0-9a-f]{40}[ \t]*",
    r"\bconcurrency\b": r"[ \t]*concurrency[ \t]*:[ \t]*",
    r"\bgroup\b": r"[ \t]*group[ \t]*:[ \t]*{stem}-.*",
}
# A comment is dropped only where no quote comes before its `#` on the line: inside a quoted string a ` #` is text,
# and dropping the rest of that line could hide a right.
YAML_COMMENT = re.compile(r"^([^'\"\n#]*?)(?:^|[ \t])#.*$", re.M)
# Spellings that join or hide a key or value across lines: an explicit `? key` line, and a line ending in a backslash
# (inside a double-quoted scalar it joins the next line, so `"wri\` + `te"` is `write`) unless it is shell inside a
# block scalar (`run: |`) and holds no double quote.
EXPLICIT_KEY = re.compile(r"[ \t]*(?:-[ \t]+)*\?(?:[ \t].*)?")
BLOCK_HEADER = re.compile(r"[^'\"]*(?::|^[ \t]*-)[ \t]*[|>][-+0-9]*[ \t]*")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _block_scalar_lines(lines: list[str]) -> set[int]:
    """Indexes of the lines inside a block scalar (`key: |` or `>` and the lines indented below it); a header with a
    quote on its line is not one (it may be text inside a quoted scalar)."""
    inside, header = set(), None
    for i, line in enumerate(lines):
        if header is not None and (not line.strip() or _indent(line) > header):
            inside.add(i)
            continue
        header = _indent(line) if BLOCK_HEADER.fullmatch(line) else None
    return inside


def workflow_holds_rights(name: str, text: str) -> bool:
    """True when a NOT_MONEY workflow's text may hold a secret, an identity, a write right, a base-context trigger, a
    workflow call or a runner other than GitHub's ubuntu ones (WORKFLOW_ANY_TEXT, WORKFLOW_LINES), spells a key or
    value across lines (EXPLICIT_KEY, a line-joining backslash), or has no top-level block `permissions:` (the
    repository default token then decides its rights); fails closed."""
    if WORKFLOW_ANY_TEXT.search(text):
        return True
    lines = YAML_COMMENT.sub(r"\1", text).splitlines()
    block = _block_scalar_lines(lines)
    if any(EXPLICIT_KEY.fullmatch(line) or (line.rstrip().endswith("\\") and ('"' in line or i not in block))
           for i, line in enumerate(lines)):
        return True
    if not any(re.fullmatch(r"permissions[ \t]*:[ \t]*", line) for line in lines):
        return True
    stem = re.escape(name.rsplit("/", 1)[-1].rsplit(".", 1)[0])
    for token, allowed in WORKFLOW_LINES.items():
        ok = re.compile(allowed.replace("{stem}", stem))
        if any(re.search(token, line) and not ok.fullmatch(line) for line in lines):
            return True
    return False


# Paths that needed a RISK verdict until 2026-10-07. They shape what the order core sees, when it runs or what ships,
# but none of them places, sizes, stops or kills an order itself, so a PR touching them needs no verdict: the check
# prints a `risk notice` naming them and never fails on them (an optional review stays welcome). Moving a path back to
# MONEY_PATHS is the way to make its review binding again. Display and research code is on neither list
# (terminal/static, lab/desk/book.py, lab/desk/alphas.py, lab/desk/regime.py, lab/desk/brief.py,
# lab/predmarkets/weather.py, studies).
NOTIFY_PATHS = (
    # The scheduler (jobs, cadences, start-up, the execution switches the jobs read) and the HTTP service with its login.
    # The order code the jobs call is core; POST /api/inbox hands AI-sleeve ideas to lab/analyst/documents.py, which is core.
    "terminal/scheduler.py",
    "terminal/service.py",
    "terminal/auth.py",
    "tests/test_scheduler_split.py",  # still keeps the scheduler out of terminal/service.py, as hygiene
    # The image and the test environment.
    "Dockerfile",
    ".dockerignore",
    "requirements.txt",
    "requirements-test.txt",
    "requirements.lock",       # what the image and ci actually install: every package, hashed (ops/deps_lock.py)
    "requirements-test.lock",
    "tests/__init__.py",       # installs the network guard every suite run relies on (the Mac holds paper/demo keys)
    "tests/netguard.py",
    "tests/fsguard.py",        # refuses writes to the real data/live journal (#55)
    # The controls. gates.yml runs ops/review_gates.py (MONEY_PATHS since #2662) from the PR's base commit, and
    # ops/release.sh re-runs origin/main's copy against every PR merged since the last release, so a PR cannot loosen
    # its own check.
    ".github/*",               # CODEOWNERS, dependabot.yml, templates, NOT_MONEY's workflows (the rest are money)
    "ops/release.sh",
    "ops/changelog.py",
    "ops/release_notes.py",    # run by ops/release.sh: the "nothing deployable" gate (deploy.yml paths, #475)
    "ops/python_version.sh",
    "ops/desk_python.sh",      # sourced by ops/release.sh: the Python it gates and releases with (#3626)
    # The homes of the files above after the reorganization (phase C0b, like the MONEY_PATHS block): the old entry
    # goes in the phase that moves it.
    "lab/core/backup.py",                    # C2
    "lab/core/sessions.py",                  # C2
    "lab/desk/intel.py",                     # C3: BIG_NAMES / OVERVIEW, the AI sleeve's liquid-name list
    "lab/data/loaders.py",                   # C4: the price panel the trader reads; signals, weights and kills are
                                             # computed in the core
    "lab/data/receipts.py",                  # C4
    "lab/scanners/engine.py",                # C6: Kalshi signals; paper_book.EARN_FIRST and kalshi_trader.py (core)
                                             # decide which send orders
    "lab/predmarkets/event_match.py",        # C9: which Kalshi market a signal maps to
    "lab/predmarkets/forecast_feed.py",      # C9: which forecasts drive ai_forecast demo orders
    "lab/predmarkets/forecast_review.py",    # C9: the integrity check for forecasts ingested at runtime
    # lab/predmarkets/weather.py is on neither list while `weather_fair` is shadow-only (paper_book.EARN_FIRST).
    "ops/github/rulesets.sh",                # O3: the branch rulesets that require these checks
    "ops/jobs/alerts.py",                    # O3: runs hourly with DESK_ANALYST_TOKEN (a GET-only use of a token
                                             # that can post ideas)
    # #2393: the books behind the nav-divergence alert (#1561) and the daily reconciliation verdict; no order reads them
    "lab/accounting/ledger.py",
    "lab/accounting/reconcile.py",
    "terraform/*",             # NOT_MONEY's terraform and the old root's files outside MONEY_PATHS (2026-11-22, step 12)
)
# The note evaluate() adds for NOTIFY_PATHS files; main() prints it as is (not as an `ok:` line).
NOTICE = "risk notice: "

# Test files: a commit touching only these or DOC_FILES (and none of MONEY_PATHS) after a RISK verdict keeps it
# current (#65).
# They cannot change what ships: the Dockerfile runs them in its own `test` stage, and the runtime image is built
# from the shared base and the build context again, taking only the /tests-passed marker from that stage (a failing
# test still fails the build). ops/ is not in the image at all. A test file that is itself a money path would stay
# strict (is_test_file); since 2026-10-07 none is (the test guards tests/__init__.py, tests/netguard.py and
# tests/fsguard.py are NOTIFY_PATHS).
# Matched per path segment (QA review of #78: fnmatch's `*` also matches `/`, so `terminal/test_*.py` accepted
# terminal/test_helpers/sizing.py, which ships): anything under tests/ or ops/tests/ (the ops tests' home from
# reorganization phase O1, registered in C0b; ops/ is not in the image), and the other three only at their own level.
TEST_FILES = ("tests/**", "terminal/test_*.py", "ops/test_*.py", "ops/tests/**", "terminal/static/*-test.mjs")
TEST_FILE_RES = tuple(re.compile(p) for p in (r"^tests/.+$", r"^terminal/test_[^/]*\.py$", r"^ops/test_[^/]*\.py$",
                                              r"^ops/tests/.+$", r"^terminal/static/[^/]*-test\.mjs$"))
# Docs and changelog files: a commit touching only these (or test files), none a money path, after a RISK verdict
# keeps it current too (2026-09-26: a changelog or docs fix must not cost a risk re-review). Per path segment, like
# TEST_FILE_RES: changelog fragments, CHANGELOG.md, anything under docs/, and top-level *.md (AGENTS.md, README.md).
DOC_FILES = ("changelog.d/*.md", "CHANGELOG.md", "docs/**", "*.md (top level)")
DOC_FILE_RES = tuple(re.compile(p) for p in (r"^changelog\.d/[^/]+\.md$", r"^CHANGELOG\.md$", r"^docs/.+$",
                                             r"^[^/]+\.md$"))

# Pseudo-path suffix for a money-path file a merge changed after a verdict (see merged_money_changes).
MERGED_AFTER = "(merged in after the"

# The only head branch whose PRs into main skip the verdicts: the candidate ops/release.sh builds from develop.
RELEASE_BRANCH = "release/candidate"
# The staging preview's old deploy pointer (preview.yml force-pushed any commit to it until #3484): never merged.
STAGING_BRANCH = "staging"

# Failures that only wait for the reviewer (a missing or stale risk verdict) start with this. When they are the only
# failures the check is pending, not red: gates.yml posts the `review-gates` commit status as `pending`, which blocks
# the merge without a failure notification. Block labels and everything else stay red.
WAITING = "waiting for risk review: "
# main()'s exit codes: gates.yml maps them to the `review-gates` status; ops/release.sh treats anything but 0 as a fail.
EXIT_PASS, EXIT_FAIL, EXIT_PENDING = 0, 1, 3

VERDICT = re.compile(r"^\s*Verdict:\s*(QA|RISK)\s+(PASS|BLOCK|APPROVE)\b[ \t]*([0-9a-f]{7,40})?", re.I | re.M)
# The marker ops/verdict.sh writes: its comment ends with the `Verdict: <KIND> <DECISION> <sha>` line directly followed
# by `Role: <role>`, the role matching the kind (#208). Only such a verdict counts; a `Verdict:` line anywhere else (a
# comment pasted from a live session, quoted evidence) is ignored. A QA verdict is advisory (only its qa:block label
# stops a PR) and, since the QA role retired (2026-11-22, plan step 8), is signed `Role: reviewer`.
MARKED_VERDICT = re.compile(r"(?:\A|\n)Verdict:[ \t]*(QA|RISK)[ \t]+(PASS|BLOCK|APPROVE)[ \t]+([0-9a-f]{7,40})[ \t]*\n"
                            r"Role:[ \t]*(reviewer|risk-officer)[ \t]*\Z", re.I)
VERDICT_ROLE = {"QA": "reviewer", "RISK": "risk-officer"}
# First line of every comment the retired Astra wrapper posted (advisory; docs/archive/ASTRA.md). Those comments are
# posted through the user's account like the verdicts, so they are dropped by marker, not by author type.
ASTRA_MARKER = "<!-- astra:advisory"


def money_files(files: list[str]) -> list[str]:
    # "(merged in after the ... verdict)" markers are staleness notes about files already listed, not new paths.
    return [f for f in files if MERGED_AFTER not in f and any(fnmatch.fnmatch(f, p) for p in MONEY_PATHS)
            and not any(fnmatch.fnmatch(f, p) for p in NOT_MONEY)]


def notify_files(files: list[str]) -> list[str]:
    """Changed files on NOTIFY_PATHS and not on MONEY_PATHS: named in a risk notice, never a failure."""
    return [f for f in files if " (" not in f and any(fnmatch.fnmatch(f, p) for p in NOTIFY_PATHS)
            and not money_files([f])]


def _test_path(path: str) -> bool:
    return any(r.match(path) for r in TEST_FILE_RES)


def is_test_file(path: str) -> bool:
    """A test file (TEST_FILE_RES, per path segment) that is not itself a money path (those stay strict)."""
    return _test_path(path) and not money_files([path])


def is_doc_file(path: str) -> bool:
    """A docs or changelog file (DOC_FILE_RES, per path segment) that is not itself a money path."""
    return any(r.match(path) for r in DOC_FILE_RES) and not money_files([path])


def tests_or_docs_only(commit: dict) -> bool:
    """The commit's files are known (fetched), not empty, and every one is a test or docs file outside MONEY_PATHS.
    Unknown or empty lists count as code (QA review of #78: `all([])` is True, so an unread list must never pass)."""
    files = commit.get("files")
    return bool(files) and all(is_test_file(f) or is_doc_file(f) for f in files)


# The attribution footer the Project's sessions append to every GitHub comment they post (a `---` rule, then the
# italic "Generated by Claude Code" link); it lands after ops/verdict.sh's marker, so the marker is read before it.
ATTRIBUTION_FOOTER = re.compile(r"(?:\n\s*)*\n---\s*\n_Generated by \[Claude Code\]\([^)]*\)_\s*\Z")


def marked_verdict(body: str) -> tuple[str, str, str] | None:
    """(kind, decision, sha) when the comment ends with ops/verdict.sh's marked verdict, else None. A trailing
    ATTRIBUTION_FOOTER is not part of the comment's text: the marker closes what the author wrote. A comment typed in
    the browser on Windows arrives with CRLF line ends (#1599); they read as plain newlines."""
    body = (body or "").replace("\r\n", "\n")
    m = MARKED_VERDICT.search(ATTRIBUTION_FOOTER.sub("", body.rstrip()).rstrip())
    if not m or VERDICT_ROLE[m.group(1).upper()] != m.group(4).lower():
        return None
    return m.group(1).upper(), m.group(2).upper(), m.group(3).lower()


def latest_verdict(comments: list[str], kind: str) -> tuple[str, str] | None:
    """(decision, sha) of the last marked `Verdict: <kind> ...` across the PR's comments, oldest first."""
    found = None
    for body in comments:
        v = marked_verdict(body)
        if v and v[0] == kind:
            found = v[1:]
    return found


def verdicts_by_head(comments: list[str], kind: str, commits: list[dict]) -> dict[str, tuple[str, str]]:
    """One marked verdict per commit of the PR: {full sha: (decision, sha as written)}, the last posted for that
    commit winning (#208: two runs posting on the same head count once). Verdicts naming no commit of the PR are
    dropped."""
    out = {}
    for body in comments:
        v = marked_verdict(body)
        if not v or v[0] != kind:
            continue
        full = next((c["sha"] for c in commits if c["sha"].startswith(v[2])), None)
        if full:
            out.pop(full, None)       # re-insert so dict order is the order of each head's last verdict
            out[full] = (v[1], v[2])
    return out


def select_verdict(comments: list[str], kind: str, commits: list[dict]) -> tuple[str, str] | None:
    """(decision, sha) of the verdict on the newest reviewed head: among one verdict per commit (verdicts_by_head),
    the commit with the most ancestors in the PR; verdicts on older heads are ignored (#208). Ties (parallel
    commits) go to the later-posted verdict."""
    heads = verdicts_by_head(comments, kind, commits)
    if not heads:
        return None
    order = list(heads)
    best = max(order, key=lambda s: (len(_reviewed(s, commits) or ()), order.index(s)))
    return heads[best]


def _reviewed(sha: str, commits: list[dict]) -> set[str] | None:
    """The verdict commit (matched by prefix) and its ancestors among the PR's commits; None if it is not in the PR."""
    if not sha:
        return None
    by_sha = {c["sha"]: c for c in commits}
    verdict = next((c for c in commits if c["sha"].startswith(sha)), None)
    if verdict is None:
        return None
    reviewed, todo = set(), [verdict["sha"]]
    while todo:
        s = todo.pop()
        if s in reviewed or s not in by_sha:
            continue
        reviewed.add(s)
        todo.extend(by_sha[s]["parents"])
    return reviewed


def verdict_is_current(sha: str, commits: list[dict], neutral_ok: bool = False) -> bool:
    """The verdict names a commit V of this PR, and every non-merge commit of the PR is V or an ancestor of V.

    With `neutral_ok` (#65, and docs since 2026-09-26), a non-merge commit outside V's ancestry is also accepted when
    it touches only test or docs files and no money path (`tests_or_docs_only`: its `files` must have been fetched;
    unknown counts as code).

    Decided by ancestry (the commits' parents), not by the API's list order: a commit written before the review on
    another branch and merged in afterwards is listed before V, yet it was never reviewed. Merge commits that are
    not ancestors of V are accepted (the base branch merged into the branch); what such a merge does to money-path files is
    checked separately (merged_money_changes).
    """
    reviewed = _reviewed(sha, commits)
    return reviewed is not None and all(c["sha"] in reviewed or (neutral_ok and tests_or_docs_only(c))
                                        for c in commits if len(c["parents"]) < 2)


def unreviewed(sha: str, commits: list[dict]) -> list[dict]:
    """Non-merge commits of the PR outside the verdict commit's ancestry ([] when the verdict is not in the PR)."""
    reviewed = _reviewed(sha, commits)
    return [] if reviewed is None else [c for c in commits if len(c["parents"]) < 2 and c["sha"] not in reviewed]


def three_way(ours: str | None, base: str | None, theirs: str | None) -> str | None:
    """`git merge-file -p` of the three texts: the clean merge, or None on a conflict, an error or a missing side."""
    if ours is None or base is None or theirs is None:
        return None
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            paths.append(os.path.join(d, name))
            with open(paths[-1], "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        r = subprocess.run(["git", "merge-file", "-p", "--quiet", *paths], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else None


def last_merged_base(sha: str, commits: list[dict], head_sha: str) -> str | None:
    """The base-branch commit (develop or main) brought in by the newest merge after the verdict: walk the head's
    first parents back to a reviewed commit and return the second parent of the first merge met (None when there is no such merge)."""
    reviewed = _reviewed(sha, commits) or set()
    by_sha = {c["sha"]: c for c in commits}
    cur = head_sha
    while cur in by_sha and cur not in reviewed:
        c = by_sha[cur]
        if len(c["parents"]) > 1:
            return c["parents"][1]
        cur = c["parents"][0]
    return None


def merged_money_changes(sha: str, commits: list[dict], money: list[str], file_at, base_sha: str,
                         head_sha: str, base_side=None) -> list[str]:
    """Money-path files of the PR (`money`) that a merge after the RISK verdict changed in a way nobody reviewed.

    When merges that are not ancestors of the verdict commit exist (the PR's base branch, develop or main, merged
    into the branch), each such file of the PR must, at the head, equal one of:
    - the base branch's version (the PR no longer changes it);
    - the clean three-way merge of the reviewed version with the base's, over their merge base (#78). The base's side
      was reviewed on its own PRs, so a merge that only combines the two needs no new verdict. When the base did not
      touch the file this is the reviewed version itself; when it did, the reviewed version alone is a merge
      resolved 'keep ours' that drops the base's reviewed change, and is stale (#113). `base_side()` returns
      (D, merge base of the verdict and D), D being the base-branch commit the newest merge brought in and checked to
      be on the base, or None when that cannot be established (then only the base's version passes: fail closed).
    A file the PR adds, absent from both D and the merge base, passes only as the reviewed version itself (#618:
    three_way has no base for it). Anything else (a hand-resolved conflict, an edit inside the merge, a side branch
    that is not the base) makes the verdict stale. `file_at(path, ref)` returns the text or None.
    """
    reviewed = _reviewed(sha, commits)
    # Only merges the reviewer did not see matter here; a later non-merge commit is already stale by ancestry.
    if reviewed is None or all(c["sha"] in reviewed for c in commits if len(c["parents"]) > 1):
        return []
    verdict_sha = next(c["sha"] for c in commits if c["sha"].startswith(sha))
    out, side = [], ...
    for path in money:
        now = file_at(path, head_sha)
        if now == file_at(path, base_sha):
            continue
        if side is ...:
            side = base_side() if base_side else None
        reviewed_text = file_at(path, verdict_sha)
        if side and now is not None and file_at(path, side[0]) is None and file_at(path, side[1]) is None:
            if now == reviewed_text:  # a file the PR adds: the base never had it, so the merge left it as reviewed
                continue
        elif side and now is not None and now == three_way(reviewed_text, file_at(path, side[1]),
                                                           file_at(path, side[0])):
            continue
        out.append(path)
    return out


def evaluate(pr: dict, files: list[str], commits: list[dict], comments: list[str]) -> tuple[list[str], list[str]]:
    """Return (failures, notes). `pr` has base, head, labels; commits are in PR order with sha, parents."""
    labels = set(pr["labels"])
    fail, notes = [], []
    base, head = pr["base"], pr["head"]
    for block in ("qa:block", "risk:block"):
        if block in labels:
            fail.append(f"`{block}` is set: the owner fixes the verdict's items, then the reviewer re-reviews")
    if STAGING_BRANCH in (base, head):
        fail.append(f"`{STAGING_BRANCH}` was the staging preview's deploy pointer (preview.yml, removed in #3484), "
                    "never merged anywhere: open the PR from and into develop")
        return fail, notes
    if pr.get("trials_rewrite") and head != "main":
        fail.append(pr["trials_rewrite"])
    if base == "main" and head == RELEASE_BRANCH:
        # The old two-branch flow's release PR (ops/release.sh) until #1636 step 4; any other PR into main is a
        # feature PR (trunk-based flow, #1636 step 1) and takes the feature rules below.
        if "release" not in labels:
            fail.append("release PR needs the `release` label (ops/release.sh sets it)")
        notes.append("release PR: every included PR passed its own gates; CI must be green on this one")
    elif head == "main":
        # Back-merge after a release: only what is already live on main (plus the routines' docs commits), so no
        # verdict.
        if "release" not in labels:
            fail.append("back-merge PR main -> develop needs the `release` label (ops/release.sh sets it)")
        notes.append("back-merge main -> develop: content is already on main")
        return fail, notes
    else:
        if len(commits) >= MAX_COMMITS:
            fail.append(f"{len(commits)} commits: the PR commits API lists at most {MAX_COMMITS}, so the verdict "
                        "cannot be checked against every commit; split the PR")
        money = money_files(files)
        if not money:
            notes.append("no money paths touched: no verdict required (QA on demand)")
        else:
            label, why = "risk:approve", "money paths: " + ", ".join(money)
            decision = select_verdict(comments, "RISK", commits)
            # A missing or stale verdict is waiting for the reviewer (the check goes pending, not red); a verdict
            # that says BLOCK under an approve label is a real failure.
            if label not in labels:
                fail.append(f"{WAITING}needs `{label}` ({why})")
            elif decision is None:
                fail.append(f"{WAITING}`{label}` is set but the `Verdict: RISK ...` comment is missing (only "
                            "ops/verdict.sh's marked verdicts on a commit of this PR count)")
            elif decision[0] != "APPROVE":
                fail.append(f"`{label}` is set but the latest `Verdict: RISK ...` comment is {decision[0]}")
            elif not verdict_is_current(decision[1], commits, neutral_ok=True):
                fail.append(f"{WAITING}`{label}` is stale: the verdict names {decision[1] or 'no commit'}, and "
                            "non-merge commits that touch more than test or docs files were pushed after it (or it "
                            "is not a commit of this PR); re-review the new head")
            elif any(f.endswith(f"{MERGED_AFTER} RISK verdict)") for f in files):
                changed = [f.split(" (")[0] for f in files if f.endswith(f"{MERGED_AFTER} RISK verdict)")]
                fail.append(f"{WAITING}`{label}` is stale: a merge after the verdict changed money-path files it "
                            f"did not review ({', '.join(changed)}); re-review the new head")
            else:
                extra = len(unreviewed(decision[1], commits))
                notes.append(f"RISK APPROVE at {decision[1]}"
                             + (f" (+{extra} tests/docs-only commit{'s' * (extra > 1)} after it)" if extra else ""))
        notify = notify_files(files)
        if notify:
            notes.append(f"{NOTICE}{', '.join(notify)} (no verdict required)")
    return fail, notes


def outcome(fail: list[str]) -> str:
    """`success` with no failures, `pending` when every failure only waits for the reviewer (WAITING), else
    `failure`."""
    if not fail:
        return "success"
    return "pending" if all(f.startswith(WAITING) for f in fail) else "failure"


GH_ATTEMPTS = 3  # one dropped GitHub API call failed the whole gate twice on 2026-11-11 (#2205)


def _gh(*args: str):
    """`gh` with its JSON parsed. A transient failure is retried; a 404 or 422 is not, and the last error names
    gh's stderr."""
    for attempt in range(1, GH_ATTEMPTS + 1):
        r = subprocess.run([shutil.which("gh") or "gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            return json.loads(r.stdout) if r.stdout.strip() else None
        permanent = any(code in r.stderr for code in ("HTTP 404", "HTTP 422", "Not Found"))
        if permanent or attempt == GH_ATTEMPTS:
            raise RuntimeError(f"gh {' '.join(args)} failed (attempt {attempt}): {r.stderr.strip()}")
        time.sleep(2 * attempt)


def _paged(path: str) -> list:
    # `--paginate --slurp` gives one JSON array of pages.
    pages = _gh("api", "--paginate", "--slurp", path)
    return [item for page in pages for item in page]


def _file_at(repo: str, path: str, ref: str) -> str | None:
    """The file's text at `ref`, or None when it does not exist there."""
    r = subprocess.run([shutil.which("gh") or "gh", "api", "-H", "Accept: application/vnd.github.raw+json",
                        f"repos/{repo}/contents/{quote(path)}?ref={ref}"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode == 0:
        return r.stdout
    if "404" in r.stderr or "Not Found" in r.stderr:
        return None
    raise RuntimeError(f"cannot read {path}@{ref}: {r.stderr.strip()}")


def fetch(repo: str, number: int) -> tuple[dict, list[str], list[dict], list[str]]:
    p = _gh("api", f"repos/{repo}/pulls/{number}")
    pr = {"base": p["base"]["ref"], "head": p["head"]["ref"], "labels": [lb["name"] for lb in p["labels"]]}
    changed = _paged(f"repos/{repo}/pulls/{number}/files?per_page=100")
    # A rename out of a money path counts as touching it.
    files = [f["filename"] for f in changed] + [f["previous_filename"] for f in changed if f.get("previous_filename")]
    files += live_toml_changes(changed)
    base_sha, head_sha = p["base"].get("sha"), p["head"].get("sha")
    # Without a head commit to read, a NOT_MONEY workflow counts as holding rights (workflow_rights).
    files += workflow_rights(changed, lambda path: _file_at(repo, path, head_sha) if head_sha else None)
    if base_sha and head_sha:
        files += content_changes(changed, lambda path: _file_at(repo, path, base_sha),
                                 lambda path: _file_at(repo, path, head_sha))
        if pr["head"] != "main" and TRIALS in {f.get(k) for f in changed for k in ("filename", "previous_filename")}:
            # The PR's own diff: its merge base, not the base tip (which may hold trials the branch has not merged).
            mb = ((_gh("api", f"repos/{repo}/compare/{base_sha}...{head_sha}") or {})
                  .get("merge_base_commit") or {}).get("sha") or base_sha
            pr["trials_rewrite"] = trials_rewrite(_file_at(repo, TRIALS, mb), _file_at(repo, TRIALS, head_sha))
    commits = [{"sha": c["sha"], "parents": [x["sha"] for x in c["parents"]]}
               for c in _paged(f"repos/{repo}/pulls/{number}/commits?per_page=100")]
    comments = human_comments(_paged(f"repos/{repo}/issues/{number}/comments?per_page=100"))
    # #65: the files of the commits pushed after the RISK verdict decide whether it stays current (tests/docs only).
    risk = select_verdict(comments, "RISK", commits)
    if risk and risk[1]:
        for c in unreviewed(risk[1], commits):
            c["files"] = commit_files(repo, c["sha"])
    if base_sha and head_sha and risk and risk[1]:
        money = [f for f in money_files(files) if " (" not in f]
        if money:
            side = (lambda v=risk[1]: base_side(repo, v, commits, base_sha, head_sha))
            for path in merged_money_changes(risk[1], commits, money, lambda path, ref: _file_at(repo, path, ref),
                                             base_sha, head_sha, side):
                files.append(f"{path} {MERGED_AFTER} RISK verdict)")
    return pr, files, commits, comments


# The commit API lists at most 3000 files of one commit; a list that long may be cut short.
MAX_COMMIT_FILES = 3000


def base_side(repo: str, verdict: str, commits: list[dict], base_sha: str, head_sha: str):
    """(D, merge base of the verdict and D) for merged_money_changes, or None. D is the base-branch commit the newest
    merge after the verdict brought in; it counts only when the PR's base tip (develop's or main's, whichever the PR
    targets) contains it, so a merge of some other branch is never treated as reviewed."""
    d = last_merged_base(verdict, commits, head_sha)
    full = next((c["sha"] for c in commits if c["sha"].startswith(verdict)), None)
    if not d or not full:
        return None
    on_base = _gh("api", f"repos/{repo}/compare/{d}...{base_sha}")
    if (on_base or {}).get("status") not in ("ahead", "identical"):
        return None
    mb = ((_gh("api", f"repos/{repo}/compare/{d}...{full}") or {}).get("merge_base_commit") or {}).get("sha")
    return (d, mb) if mb else None


def commit_files(repo: str, sha: str) -> list[str] | None:
    """Every file one commit changed (a rename lists both names), or None when the list may be truncated (the API
    lists at most MAX_COMMIT_FILES): unknown files count as code. The commit API pages its `files`."""
    pages = _gh("api", "--paginate", "--slurp", f"repos/{repo}/commits/{sha}?per_page=100")
    if not pages or any(not isinstance(page, dict) or not isinstance(page.get("files"), list) for page in pages):
        return None                                   # a page without a file list: unknown, so code
    files = [f for page in pages for f in page["files"]]
    if len(files) >= MAX_COMMIT_FILES:
        return None
    return [f["filename"] for f in files] + [f["previous_filename"] for f in files if f.get("previous_filename")]


def live_toml_changes(changed: list[dict]) -> list[str]:
    """Pseudo-paths for experiment files whose diff switches them live: a `live = true` line added, or any `live =`
    line removed (`Experiment.live` defaults to True, so deleting `live = false` switches it on). GitHub omits the
    patch of very large diffs: count those too."""
    return [f"{f['filename']} (switches live)" for f in changed
            if fnmatch.fnmatch(f["filename"], "lab/experiments/*.toml")
            and ("patch" not in f or LIVE_LINE.search(f.get("patch") or ""))]


def _is_live(toml_text: str | None) -> bool:
    """An experiment file at the base is live unless its top-level `live` is false (the dataclass default is True).
    An unreadable file counts as live."""
    if toml_text is None:
        return False
    try:
        return tomllib.loads(toml_text).get("live", True) is not False
    except tomllib.TOMLDecodeError:
        return True


def _trading_state(json_text: str | None):
    """The fields of lab/results/<name>.json that lab/trading/live.py trades on; None for a missing file."""
    if json_text is None:
        return None
    try:
        d = json.loads(json_text)
    except ValueError:
        return "unparseable"
    return {k: d.get(k) for k in TRADING_FIELDS} if isinstance(d, dict) else "not an object"


def content_changes(changed: list[dict], base_text, head_text) -> list[str]:
    """Pseudo-paths for changes that move money through data, judged on the base and head file contents:

    - a change to, or the deletion of, an experiment file that is live at the base (its parameters are what trades;
      deleting it stops a sleeve) — adding a new experiment is not, since it trades only once its results pass;
    - a change of `verdict`, `selected` or `holdout_stale` in lab/results/<name>.json (what lab/trading/live.py trades on).

    `base_text(path)` / `head_text(path)` return the file's text at the PR's base / head, or None if it is absent.
    """
    out = []
    for f in changed:
        name, status = f["filename"], f.get("status", "modified")
        old = f.get("previous_filename") or name
        if fnmatch.fnmatch(old, "lab/experiments/*.toml") and status != "added" and _is_live(base_text(old)):
            out.append(f"{old} ({'deletes' if status == 'removed' else 'changes'} a live experiment)")
        if fnmatch.fnmatch(name, "lab/results/*.json") or fnmatch.fnmatch(old, "lab/results/*.json"):
            before = _trading_state(None if status == "added" else base_text(old))
            after = _trading_state(None if status == "removed" else head_text(name))
            # A new results file matters only when it can trade at once (study outputs without a verdict do not).
            new_file = before is None
            if new_file and not (isinstance(after, dict) and after.get("verdict") in TRADES):
                continue
            if before != after:
                out.append(f"{name} (changes {'/'.join(TRADING_FIELDS)})")
    return out


def workflow_rights(changed: list[dict], head_text) -> list[str]:
    """Pseudo-paths for NOT_MONEY workflows whose text at the PR's head holds a secret, an identity, a write right or
    the self-hosted runners (workflow_holds_rights): such a workflow is a money path like every other one. A file whose head
    text cannot be read counts as holding them; a deleted one holds nothing."""
    out = []
    for f in changed:
        name = f["filename"]
        if f.get("status") == "removed" or not name.startswith(".github/workflows/") or name not in NOT_MONEY:
            continue
        text = head_text(name)
        if text is None or workflow_holds_rights(name, text):
            out.append(f"{name} (holds a secret, an identity, a write right or the self-hosted runners)")
    return out


def trials_rewrite(base: str | None, head: str | None) -> str | None:
    """None when trials.jsonl's `head` text append-only extends its `base` text (ops/pc/trials_guard.py's rule, inlined:
    ops/release.sh runs this file alone from a temp copy), else the failure. A missing file is empty."""
    if (head or "").startswith(base or ""):
        return None
    return (f"{TRIALS} is not append-only: the PR edits, reorders or deletes existing trial rows (AGENTS.md research "
            "rules); only new rows at the end may be added")


def human_comments(raw: list[dict]) -> list[str]:
    """Verdicts come from people (the role agents act through the user's account), never from a bot: the Claude
    Code action's advisory reviews must not be able to post a `Verdict:` line that the gate would accept. Astra's
    the retired Astra advisory reviews (first line ASTRA_MARKER) never count either, although they were posted through
    the user's account. Dropping a comment can only remove verdict lines, never add one."""
    return [c.get("body") or "" for c in raw if (c.get("user") or {}).get("type") != "Bot"
            and not (c.get("body") or "").lstrip().startswith(ASTRA_MARKER)]


def main(argv: list[str]) -> int:
    if not argv or not argv[0].isdigit():
        print(__doc__)
        return 2
    repo = argv[argv.index("--repo") + 1] if "--repo" in argv else os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        repo = _gh("repo", "view", "--json", "nameWithOwner")["nameWithOwner"]
    pr, files, commits, comments = fetch(repo, int(argv[0]))
    fail, notes = evaluate(pr, files, commits, comments)
    state = outcome(fail)
    word = {"success": "PASS", "pending": "PENDING", "failure": "FAIL"}[state]
    lines = [f"## review-gates: {word} (#{argv[0]} {pr['head']} -> {pr['base']})", ""]
    lines += [f"- {'WAITING' if f.startswith(WAITING) else 'FAIL'}: {f.removeprefix(WAITING)}" for f in fail]
    lines += [f"- {n}" if n.startswith(NOTICE) else f"- ok: {n}" for n in notes]
    text = "\n".join(lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return {"success": EXIT_PASS, "pending": EXIT_PENDING, "failure": EXIT_FAIL}[state]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
