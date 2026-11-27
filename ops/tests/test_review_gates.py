"""Tests for ops/review_gates.py (run: python -m unittest discover -s ops/tests -p 'test_*.py')."""
import contextlib
import datetime
import fnmatch
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'github'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'pc'))
import gate_sweep  # noqa: E402
import review_gates as g  # noqa: E402
from ops.tests import gitquiet  # noqa: E402
from ops.tests.bash_env import bash_env  # noqa: E402

TRAILER = "\n\nRole: backend-engineer\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
FRAGMENT = "changelog.d/backend-x.md"   # a pre-2026-11-22 changelog fragment: a docs file, never required now
BRIEF = ["lab/desk/brief.py", FRAGMENT]
LIVE = ["lab/trading/live.py", FRAGMENT]        # a money path: needs a current RISK APPROVE
# Every ci job, the release path too, runs on the owner's PC (label `pc`; 2026-11-24, #3478; ops/tests/test_pc_runner.py).
RUNNER = "pc"


def commit(sha, msg="Fix a thing" + TRAILER, merge=False):
    return {"sha": sha * 40 if len(sha) == 1 else sha, "parents": ["p1", "p2"] if merge else ["p1"], "message": msg}


def verdict(text):
    """A verdict as ops/verdict.sh posts it: the `Verdict:` line, then its `Role:` marker line, ending the comment."""
    return f"Verdict: {text}\nRole: {'risk-officer' if text.startswith('RISK') else 'reviewer'}"


def pr(labels=(), base="develop", head="backend/x"):
    return {"base": base, "head": head, "labels": list(labels)}


class ReviewGates(unittest.TestCase):
    def test_feature_pr_without_a_money_path_needs_no_verdict(self):
        # Lean process (user decision 2026-09-26): QA is on demand, not a gate.
        fail, notes = g.evaluate(pr(), BRIEF, [commit("a")], [])
        self.assertEqual(fail, [])
        self.assertIn("no money paths touched: no verdict required (QA on demand)", notes)
        self.assertEqual(g.outcome(fail), "success")

    def test_a_qa_verdict_is_harmless(self):
        fail, _ = g.evaluate(pr(["qa:pass"]), BRIEF, [commit("a")], ["Checked.\n\n" + verdict("QA PASS aaaaaaa") + "\n"])
        self.assertEqual(fail, [])

    def test_a_verdict_typed_on_windows_counts(self):
        body = "Owner approval.\r\n\r\nVerdict: RISK APPROVE d276a6a1ad06\r\nRole: risk-officer"
        self.assertEqual(g.marked_verdict(body), ("RISK", "APPROVE", "d276a6a1ad06"))

    def test_label_without_verdict_comment_waits(self):
        fail, _ = g.evaluate(pr(["risk:approve"]), LIVE, [commit("a")], ["looks fine"])
        self.assertTrue(any("missing" in f for f in fail))
        self.assertEqual(g.outcome(fail), "pending")

    def test_verdict_goes_stale_when_code_is_pushed_after_it(self):
        commits = [commit("a"), commit("b")]
        fail, _ = g.evaluate(pr(["risk:approve"]), LIVE, commits, [verdict("RISK APPROVE aaaaaaa")])
        self.assertTrue(any("stale" in f for f in fail))
        self.assertEqual(g.outcome(fail), "pending")

    def test_merge_commits_after_verdict_keep_it_current(self):
        commits = [commit("a"), commit("m", "Merge develop", merge=True)]
        fail, _ = g.evaluate(pr(["risk:approve"]), LIVE, commits, [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(fail, [])

    def test_latest_verdict_wins(self):
        comments = [verdict("RISK APPROVE aaaaaaa"), "- sizing unbounded\n\n" + verdict("RISK BLOCK aaaaaaa")]
        fail, _ = g.evaluate(pr(["risk:approve"]), LIVE, [commit("a")], comments)
        self.assertTrue(any("BLOCK" in f for f in fail))
        self.assertEqual(g.outcome(fail), "failure")   # a BLOCK is a real failure, not a wait

    def test_money_path_needs_risk_approve_and_only_that(self):
        fail, _ = g.evaluate(pr(["qa:pass"]), ["lab/venues/ccxt_venue.py"], [commit("a")],
                             [verdict("QA PASS aaaaaaa")])
        self.assertTrue(any("risk:approve" in f for f in fail))
        fail, _ = g.evaluate(pr(["risk:approve"]), ["lab/trading/perps.py", FRAGMENT], [commit("a")],
                             [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(fail, [])

    def test_money_paths(self):
        # 2026-10-07: the requirements files are notify-only; the order core still is a money path.
        files = ["requirements.txt", "requirements-test.txt", "lab/venues/kalshi.py", "lab/desk/brief.py",
                 "terminal/static/desk.js", "lab/trading/live.py"]
        self.assertEqual(g.money_files(files), ["lab/venues/kalshi.py", "lab/trading/live.py"])
        self.assertEqual(g.notify_files(files), ["requirements.txt", "requirements-test.txt"])

    def test_the_venue_switch_tool_is_a_money_path(self):
        # It sells through live._send (flatten) and rewrites the crypto fill books (epoch, --reincept): #2174 review.
        self.assertEqual(g.money_files(["lab/trading/switch_crypto_venue.py"]), ["lab/trading/switch_crypto_venue.py"])

    def test_block_labels_fail(self):
        for block in ("risk:block", "qa:block"):
            fail, _ = g.evaluate(pr([block]), BRIEF, [commit("a")], [])
            self.assertTrue(any(block in f for f in fail), block)
            self.assertEqual(g.outcome(fail), "failure", block)

    def test_a_commit_without_a_role_trailer_passes(self):
        # Owner 2026-11-22 (simplification 9a): the trailer check is gone; it failed on these two before.
        bare = commit("b", "Fix a thing\n\nCo-Authored-By: Someone <x@y>")
        inline = commit("c", "Fix\n\nRole: qa-engineer\n\nmore text after")
        fail, _ = g.evaluate(pr(), BRIEF, [commit("a"), bare, inline], [])
        self.assertEqual((fail, g.outcome(fail)), ([], "success"))

    def test_bot_commits_are_exempt_from_the_trailer_but_not_from_risk(self):
        # Dependabot's weekly pip group bumps both requirements files: notify-only since 2026-10-07, so the bump ships
        # on green ci with a risk notice. A bot commit touching the order core still waits for risk.
        bump = dict(commit("d", "deps: bump numpy"), author="dependabot[bot]")
        for files in (["requirements.txt"], ["requirements-test.txt"], ["requirements.txt", "requirements-test.txt"]):
            fail, notes = g.evaluate(pr(head="dependabot/pip/develop/python-abc"), files, [bump], [])
            self.assertEqual(fail, [], files)
            self.assertIn(f"risk notice: {', '.join(files)} (no verdict required)", notes)
            self.assertEqual(g.outcome(fail), "success", files)
        fail, _ = g.evaluate(pr(head="claude/fix-x"), ["lab/trading/live.py"], [dict(bump, author="claude[bot]")], [])
        self.assertEqual(fail, [g.WAITING + "needs `risk:approve` (money paths: lab/trading/live.py)"])
        self.assertEqual(g.outcome(fail), "pending")

    def test_the_requirements_files_are_notify_only_but_still_code(self):
        # #398 put requirements-test.txt beside requirements.txt on MONEY_PATHS; since 2026-10-07 both are NOTIFY_PATHS:
        # no verdict and a risk notice; neither test nor docs, so a commit of one after a verdict makes it stale.
        for req in ("requirements.txt", "requirements-test.txt", "requirements.lock", "requirements-test.lock"):
            self.assertEqual(g.money_files([req]), [], req)
            self.assertEqual(g.notify_files([req]), [req], req)
            self.assertFalse(g.is_test_file(req), req)
            self.assertFalse(g.is_doc_file(req), req)
            fail, notes = g.evaluate(pr(), [req], [commit("a")], [])
            self.assertEqual(fail, [], req)
            self.assertIn(f"risk notice: {req} (no verdict required)", notes)
            # in an order-core PR, a push touching it after the verdict is code, not tests/docs: the verdict goes stale
            later = {**commit("b"), "parents": ["a" * 40], "files": [req, "tests/test_x.py"]}
            fail, _ = g.evaluate(pr(["risk:approve"]), [req, *LIVE], [commit("a"), later],
                                 [verdict("RISK APPROVE aaaaaaa")])
            self.assertTrue(any("`risk:approve` is stale" in f for f in fail), (req, fail))

    def test_bot_comments_cannot_carry_a_verdict(self):
        raw = [{"user": {"type": "Bot", "login": "claude[bot]"}, "body": verdict("RISK APPROVE aaaaaaa")},
               {"user": {"type": "User", "login": "example-user"}, "body": "Verdict: QA BLOCK"}]
        self.assertEqual(g.human_comments(raw), ["Verdict: QA BLOCK"])
        fail, _ = g.evaluate(pr(["risk:approve"]), LIVE, [commit("a")], g.human_comments(raw[:1]))
        self.assertTrue(any("missing" in f for f in fail))

    def test_release_pr_needs_release_label_only(self):
        head = "release/candidate"
        fail, _ = g.evaluate(pr(["release"], base="main", head=head), ["lab/trading/live.py"], [commit("a")], [])
        self.assertEqual(fail, [])
        fail, _ = g.evaluate(pr([], base="main", head=head), ["lab/trading/live.py"], [commit("a")], [])
        self.assertTrue(any("release" in f for f in fail))
        # develop -> main directly is not a release PR any more: ops/release.sh ships release/candidate.
        fail, _ = g.evaluate(pr(["release"], base="main", head="develop"), ["lab/trading/live.py"], [commit("a")], [])
        self.assertTrue(fail)

    def test_money_paths_cover_signals_and_the_analyst(self):
        files = ["lab/analyst/documents.py", "lab/strategies/library.py", "lab/strategies/crypto.py", "lab/scanners/engine.py", "lab/desk/brief.py"]
        self.assertEqual(g.money_files(files), files[:3])
        # 2026-10-07: the scanners score signals; paper_book.EARN_FIRST and kalshi_trader.py decide which send orders.
        self.assertEqual(g.notify_files(files), ["lab/scanners/engine.py"])

    def test_the_forecast_feed_and_its_integrity_gate_are_notify_only(self):
        # Risk review of #410 (#44) put lab/predmarkets/forecast_feed.py and lab/predmarkets/forecast_review.py on MONEY_PATHS; since 2026-10-07
        # they are NOTIFY_PATHS. The lists match names, never the working tree, so the answer is the same from a
        # directory that holds neither file.
        files = ["lab/predmarkets/forecast_feed.py", "lab/predmarkets/forecast_review.py"]
        with tempfile.TemporaryDirectory() as d, contextlib.chdir(d):
            self.assertFalse(os.path.exists("lab"))
            self.assertEqual(g.money_files(files), [])
            self.assertEqual(g.notify_files(files), files)
        for path in files:
            self.assertFalse(g.is_test_file(path), path)
            self.assertFalse(g.is_doc_file(path), path)
            # a PR adding or changing either one (with its tests) passes with no verdict and a risk notice
            fail, notes = g.evaluate(pr(), [path, "tests/predmarkets/test_forecast_feed.py", FRAGMENT], [commit("a")], [])
            self.assertEqual(fail, [], path)
            self.assertIn(f"risk notice: {path} (no verdict required)", notes)
            self.assertEqual(g.outcome(fail), "success", path)
        # the forecasts themselves stay data the routine commits (lab/forecasts/PLAYBOOK.md), not money paths
        self.assertEqual(g.money_files(["lab/forecasts/forecasts.json", "lab/forecasts/last_review.json",
                                        "lab/forecasts/PLAYBOOK.md"]), [])

    def test_alerts_script_holding_the_analyst_token_is_notify_only(self):
        self.assertEqual(g.money_files(["ops/jobs/alerts.py", "ops/tests/test_alerts.py"]), [])
        self.assertEqual(g.notify_files(["ops/jobs/alerts.py", "ops/tests/test_alerts.py"]), ["ops/jobs/alerts.py"])

    def test_experiment_switched_live_is_a_money_path(self):
        changed = [{"filename": "lab/experiments/a.toml", "patch": "@@ -9 +9 @@\n-live = false\n+live = true"},
                   {"filename": "lab/experiments/b.toml", "patch": "@@ -9 +9 @@\n-live = true\n+live = false"},
                   {"filename": "lab/experiments/c.toml", "patch": "+hypothesis = \"x\"\n+live = false"},
                   {"filename": "lab/experiments/huge.toml"},  # GitHub omits very large patches: count it
                   {"filename": "docs/x.toml", "patch": "+live = true"}]
        live = g.live_toml_changes(changed)
        # b.toml removes a `live =` line: conservative (switching live off also changes what trades).
        self.assertEqual(live, ["lab/experiments/a.toml (switches live)", "lab/experiments/b.toml (switches live)",
                                "lab/experiments/huge.toml (switches live)"])
        self.assertEqual(g.money_files(["lab/experiments/a.toml"] + live), live)
        fail, _ = g.evaluate(pr(["qa:pass"]), ["lab/experiments/a.toml"] + live, [commit("a")],
                             [verdict("QA PASS aaaaaaa")])
        self.assertTrue(any("risk:approve" in f for f in fail))

    def test_content_changes_to_live_experiments_and_results(self):
        live_toml, paper_toml = 'name = "x"\nlookback = 20\n', 'name = "y"\nlive = false\n'
        base = {"lab/experiments/live.toml": live_toml, "lab/experiments/paper.toml": paper_toml,
                "lab/experiments/gone.toml": live_toml,
                "lab/results/live.json": json.dumps({"verdict": "PASS", "selected": {"n": 20}, "sharpe": 1.0}),
                "lab/results/other.json": json.dumps({"verdict": "FAIL", "selected": {}, "sharpe": 0.1})}
        head = {"lab/experiments/live.toml": live_toml.replace("20", "30"),
                "lab/experiments/paper.toml": paper_toml + "notes = \"x\"\n",
                "lab/experiments/new.toml": 'name = "n"\n',
                "lab/results/live.json": json.dumps({"verdict": "PASS", "selected": {"n": 30}, "sharpe": 1.0}),
                "lab/results/other.json": json.dumps({"verdict": "FAIL", "selected": {}, "sharpe": 0.2}),
                "lab/results/fresh.json": json.dumps({"verdict": "INCUBATE", "selected": {"n": 5}})}
        changed = [{"filename": "lab/experiments/live.toml", "status": "modified"},
                   {"filename": "lab/experiments/paper.toml", "status": "modified"},
                   {"filename": "lab/experiments/gone.toml", "status": "removed"},
                   {"filename": "lab/experiments/new.toml", "status": "added"},
                   {"filename": "lab/results/live.json", "status": "modified"},
                   {"filename": "lab/results/other.json", "status": "modified"},
                   {"filename": "lab/results/fresh.json", "status": "added"}]
        got = g.content_changes(changed, base.get, head.get)
        self.assertEqual(got, ["lab/experiments/live.toml (changes a live experiment)",
                               "lab/experiments/gone.toml (deletes a live experiment)",
                               "lab/results/live.json (changes verdict/selected/holdout/holdout_stale)",
                               "lab/results/fresh.json (changes verdict/selected/holdout/holdout_stale)"])
        self.assertEqual(g.money_files(got), got)

    def test_controls_and_runtime_files_are_notify_only_except_the_deploy_files_workflows_and_gate(self):
        # Risk review of #21 put these on MONEY_PATHS; since 2026-10-07 only the production deploy config (the old platform file,
        # since #1605 ops/gcp/cd.sh and terraform/prod_vm*) still needs risk, since 2026-10-24 the workflows again, and
        # since #2662 the gate itself.
        files = [".github/workflows/gates.yml", ".github/workflows/ci.yml", ".github/workflows/alerts.yml",
                 "ops/review_gates.py", "ops/release.sh", "ops/github/rulesets.sh", "terminal/service.py",
                 "terminal/scheduler.py", "lab/desk/intel.py", "ops/gcp/cd.sh", "Dockerfile", "lab/core/sessions.py", "lab/predmarkets/event_match.py",
                 "terraform/prod_vm.tf", "terraform/prod_vm.cloud-init.yaml", "terraform/variables.tf",
                 "terraform/production.tfvars"]
        money = [f for f in files if f in ("ops/gcp/cd.sh", "terraform/prod_vm.tf", "terraform/prod_vm.cloud-init.yaml",
                                           "terraform/variables.tf", "terraform/production.tfvars", "ops/review_gates.py")
                 or f.startswith(".github/workflows/")]
        self.assertEqual(g.money_files(files), money)
        self.assertEqual(g.notify_files(files), [f for f in files if f not in money])
        for none in (["ops/verdict.sh", "docs/process/process.md", "terminal/static/desk.js", "lab/desk/brief.py"],):
            self.assertEqual(g.money_files(none), [])
            self.assertEqual(g.notify_files(none), [])
        # Since 2026-11-22 (plan step 12) terraform outside MONEY_PATHS gets a notice.
        tf = ["terraform/storage.tf", "terraform/terraform.tfvars.example"]
        self.assertEqual(g.money_files(tf), [])
        self.assertEqual(g.notify_files(tf), tf)

    def test_the_release_notes_helper_is_a_notify_only_control(self):
        # #475: the "nothing deployable" gate moved from ops/release.sh into ops/release_notes.py; since 2026-10-07 it
        # shares ops/release.sh's place on NOTIFY_PATHS (a risk notice, no verdict).
        self.assertEqual(g.money_files(["ops/release_notes.py"]), [])
        self.assertEqual(g.notify_files(["ops/release_notes.py"]), ["ops/release_notes.py"])

    def test_display_and_research_code_needs_no_verdict(self):
        # #78 (user decision 2026-09-26): risk reviews orders, sizing, stops, limits, venues/credentials, allocation
        # and the controls. Display and research code places no order by itself.
        display = ["terminal/static/desk.js", "terminal/static/v2.html", "lab/desk/book.py", "lab/desk/alphas.py",
                   "lab/desk/regime.py", "lab/desk/brief.py", "lab/predmarkets/weather.py", "lab/research/studies/ibs_timing.py",
                   "terminal/dev_proxy.py"]   # lab/predmarkets/forecast_review.py left this list with #410's risk review
        self.assertEqual(g.money_files(display), [])
        self.assertEqual(g.notify_files(display), [])
        # #78 round 4 (lab/data/loaders.py), #390 (lab/data/receipts.py) and #373 (lab/core/backup.py, which writes the entry fence
        # lab/trading/live.py enforces) were money paths; since 2026-10-07 a PR touching only one (and its tests) passes with a
        # risk notice.
        for path in ("lab/data/loaders.py", "lab/data/receipts.py", "lab/core/backup.py"):
            self.assertEqual(g.money_files([path]), [], path)
            fail, notes = g.evaluate(pr(), [path, "tests/test_x.py", FRAGMENT], [commit("a")], [])
            self.assertEqual(fail, [], path)
            self.assertIn(f"risk notice: {path} (no verdict required)", notes)
            self.assertEqual(g.outcome(fail), "success", path)
        orders = ["lab/trading/live.py", "lab/trading/perps.py", "lab/predmarkets/kalshi_trader.py", "lab/predmarkets/kalshi_perps.py", "lab/predmarkets/kalshi_account.py",
                  "lab/venues/okx.py", "lab/trading/exits.py", "lab/trading/probe.py", "lab/predmarkets/paper_book.py", "lab/trading/safety.py",
                  "lab/research/registry.py", "lab/strategies/library.py", "lab/analyst/documents.py", "ops/gcp/cd.sh", "terraform/prod_vm.tf"]
        self.assertEqual(g.money_files(orders), orders)
        fail, notes = g.evaluate(pr(), ["lab/desk/regime.py", "terminal/static/desk.js", FRAGMENT], [commit("a")], [])
        self.assertEqual(fail, [])
        self.assertIn("no money paths touched: no verdict required (QA on demand)", notes)
        self.assertFalse(any(n.startswith(g.NOTICE) for n in notes), notes)   # nothing listed: no notice either
        self.assertEqual(g.notify_files([".github/CODEOWNERS", ".github/dependabot.yml", ".dockerignore"]),
                         [".github/CODEOWNERS", ".github/dependabot.yml", ".dockerignore"])

    def test_new_results_file_flags_only_a_tradeable_verdict(self):
        head = {"lab/results/study.json": json.dumps({"rows": 3, "edge": 0.1}),
                "lab/results/fail.json": json.dumps({"verdict": "FAIL", "selected": {}}),
                "lab/results/pass.json": json.dumps({"verdict": "PASS", "selected": {"n": 1}}),
                "lab/results/inc.json": json.dumps({"verdict": "INCUBATE", "selected": {"n": 1}})}
        changed = [{"filename": k, "status": "added"} for k in head]
        got = g.content_changes(changed, {}.get, head.get)
        self.assertEqual([f.split(" (")[0] for f in got], ["lab/results/pass.json", "lab/results/inc.json"])

    def test_is_live_reads_the_top_level_key_only(self):
        self.assertTrue(g._is_live('name = "x"\n'))                         # default True
        self.assertFalse(g._is_live('name = "x"\nlive = false\n'))
        self.assertTrue(g._is_live('name = "x"\n[fixed]\nlive = false\n'))  # a table's `live` is not the flag
        self.assertTrue(g._is_live('notes = """\nlive = false\n"""\n'))     # nor text inside a string
        self.assertTrue(g._is_live("not = [valid toml"))                   # unreadable counts as live
        self.assertFalse(g._is_live(None))

    def test_merge_after_the_verdict_that_changes_a_money_file_is_stale(self):
        a = commit("a")
        merge = {"sha": "m" * 40, "parents": ["a" * 40, "d" * 40], "message": "Merge develop"}
        texts = {("lab/trading/live.py", "a" * 40): "reviewed", ("lab/trading/live.py", "base"): "develop",
                 ("lab/trading/perps.py", "a" * 40): "reviewed-p", ("lab/trading/perps.py", "base"): "develop-p",
                 # develop's side of the merge (d, over merge base mb) did not touch either file
                 ("lab/trading/live.py", "d"): "orig", ("lab/trading/live.py", "mb"): "orig",
                 ("lab/trading/perps.py", "d"): "orig-p", ("lab/trading/perps.py", "mb"): "orig-p"}
        at = lambda path, ref: texts.get((path, ref))  # noqa: E731
        side = lambda: ("d", "mb")  # noqa: E731
        # head equals the reviewed text (develop did not touch the file), or develop's: nothing unreviewed
        for head_text in ("reviewed", "develop"):
            texts[("lab/trading/live.py", "head")] = head_text
            texts[("lab/trading/perps.py", "head")] = "reviewed-p"
            self.assertEqual(g.merged_money_changes("aaaaaaa", [a, merge], ["lab/trading/live.py", "lab/trading/perps.py"], at,
                                                    "base", "head", side), [])
        # the reviewed text with develop's side unknown: fail closed (#113)
        self.assertEqual(g.merged_money_changes("aaaaaaa", [a, merge], ["lab/trading/live.py", "lab/trading/perps.py"], at,
                                                "base", "head"), ["lab/trading/perps.py"])
        # a conflict resolution: neither the reviewed nor develop's version
        texts[("lab/trading/live.py", "head")] = "resolved by hand"
        changed = g.merged_money_changes("aaaaaaa", [a, merge], ["lab/trading/live.py", "lab/trading/perps.py"], at, "base", "head",
                                         side)
        self.assertEqual(changed, ["lab/trading/live.py"])
        # without a merge after the verdict nothing is read (a later non-merge commit is stale by ancestry already)
        self.assertEqual(g.merged_money_changes("aaaaaaa", [a], ["lab/trading/live.py"], None, "base", "head"), [])
        self.assertEqual(g.merged_money_changes("aaaaaaa", [a, commit("b")], ["lab/trading/live.py"], None, "base", "head"),
                         [])
        # a merge the reviewer saw (an ancestor of the verdict commit) is not re-checked
        seen = {"sha": "s" * 40, "parents": ["p1", "d" * 40], "message": "Merge develop"}
        after = {"sha": "v" * 40, "parents": ["s" * 40], "message": "Reviewed" + TRAILER}
        self.assertEqual(g.merged_money_changes("vvvvvvv", [seen, after], ["lab/trading/live.py"], None, "base", "head"), [])
        # the markers are not listed as money paths of their own
        self.assertEqual(g.money_files(["lab/trading/live.py", f"lab/trading/live.py {g.MERGED_AFTER} QA verdict)"]), ["lab/trading/live.py"])
        # evaluate reports it as stale for that verdict kind only
        files = ["lab/trading/live.py", f"lab/trading/live.py {g.MERGED_AFTER} RISK verdict)", FRAGMENT]
        fail, _ = g.evaluate(pr(["qa:pass", "risk:approve"]), files, [a, merge],
                             [verdict("QA PASS aaaaaaa"), verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(len(fail), 1)
        self.assertIn("risk:approve", fail[0])
        self.assertIn("merge after the verdict", fail[0])

    def test_250_commits_cannot_be_checked(self):
        commits = [commit(f"{i:040x}") for i in range(250)]
        fail, _ = g.evaluate(pr(["qa:pass"]), BRIEF, commits, [verdict("QA PASS " + f"{249:040x}")])
        self.assertTrue(any("at most 250" in f for f in fail))

    def test_release_candidate_branch_is_a_release_pr(self):
        fail, _ = g.evaluate(pr(["release"], base="main", head="release/candidate"), ["lab/trading/live.py"],
                             [commit("a")], [])
        self.assertEqual(fail, [])

    def test_back_merge_needs_release_label_and_skips_trailers(self):
        routine = commit("r", "Deploy review 53da770")  # the routines' docs commits carry no Role trailer
        fail, _ = g.evaluate(pr(["release"], base="develop", head="main"), ["docs/reviews/x.md"], [routine], [])
        self.assertEqual(fail, [])
        fail, _ = g.evaluate(pr([], base="develop", head="main"), ["docs/reviews/x.md"], [routine], [])
        self.assertTrue(any("back-merge" in f for f in fail))

    def test_pr_into_main_from_a_feature_branch_is_a_feature_pr(self):
        # #1636 step 1 (trunk-based flow): no "merge a hotfix to develop first" any more.
        fail, notes = g.evaluate(pr([], base="main", head="backend/hotfix"), BRIEF, [commit("a")], [])
        self.assertEqual(fail, [])
        self.assertIn("no money paths touched: no verdict required (QA on demand)", notes)


class TrunkFeatureIntoMain(unittest.TestCase):
    """#1636 step 1: a feature PR into main is judged exactly like a feature PR into develop (fragment, Role trailers,
    a current RISK APPROVE on money paths, block labels); the release-candidate and back-merge rules are unchanged."""

    def main_pr(self, labels=()):
        return pr(labels, base="main", head="backend/x")

    def test_a_money_path_pr_into_main_needs_a_current_risk_verdict(self):
        fail, _ = g.evaluate(self.main_pr(), LIVE, [commit("a")], [])
        self.assertTrue(any("needs `risk:approve`" in f for f in fail), fail)
        self.assertEqual(g.outcome(fail), "pending")
        fail, _ = g.evaluate(self.main_pr(["risk:approve"]), LIVE, [commit("a"), commit("b")],
                             [verdict("RISK APPROVE aaaaaaa")])
        self.assertTrue(any("stale" in f for f in fail), fail)
        fail, notes = g.evaluate(self.main_pr(["risk:approve"]), LIVE, [commit("a")], [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(fail, [])
        self.assertIn("RISK APPROVE at aaaaaaa", notes)

    def test_a_non_money_pr_into_main_passes(self):
        fail, _ = g.evaluate(self.main_pr(), BRIEF, [commit("a")], [])
        self.assertEqual((fail, g.outcome(fail)), ([], "success"))

    def test_feature_rules_hold_into_main(self):
        fail, _ = g.evaluate(self.main_pr(), ["lab/trading/live.py"], [commit("a", "No trailer")], [])
        self.assertEqual(fail, [g.WAITING + "needs `risk:approve` (money paths: lab/trading/live.py)"])
        fail, _ = g.evaluate(self.main_pr(["risk:approve", "risk:block"]), LIVE, [commit("a")],
                             [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(g.outcome(fail), "failure")

    def test_release_candidate_and_back_merge_rules_are_unchanged(self):
        self.assertEqual(g.evaluate(pr(["release"], base="main", head="release/candidate"), ["lab/trading/live.py"],
                                    [commit("a")], [])[0], [])
        back = commit("r", "Deploy review 53da770")
        self.assertEqual(g.evaluate(pr(["release"], base="develop", head="main"), ["docs/reviews/x.md"], [back], [])[0],
                         [])

    BASE = "".join(f"line {i}\n" for i in range(1, 21))
    PR = BASE.replace("line 2\n", "line 2 (the PR's reviewed change)\n")
    MAIN = BASE.replace("line 18\n", "line 18 (main's reviewed change)\n")
    BOTH = PR.replace("line 18\n", "line 18 (main's reviewed change)\n")

    def fetch_into_main(self, head_text, status="ahead"):
        """fetch() of a PR into main: a (verdict) -> c (the head: a merge of main's commit d); b is their merge base,
        e main's tip (hex shas: verdicts name hex commits)."""
        orig = (g._gh, g._paged, g._file_at)
        compare = {f"{'d' * 40}...{'e' * 40}": {"status": status},
                   f"{'d' * 40}...{'a' * 40}": {"merge_base_commit": {"sha": "b" * 40}}}

        def gh(*args):
            if "/compare/" in args[-1]:
                return compare.get(args[-1].split("/compare/")[1])
            return {"base": {"ref": "main", "sha": "e" * 40}, "head": {"ref": "backend/x", "sha": "c" * 40},
                    "labels": [{"name": "risk:approve"}]}

        api = [{"sha": "a" * 40, "parents": [{"sha": "b" * 40}], "commit": {"message": "Work" + TRAILER},
                "author": {"login": "u"}},
               {"sha": "c" * 40, "parents": [{"sha": "a" * 40}, {"sha": "d" * 40}],
                "commit": {"message": "Merge main"}, "author": {"login": "u"}}]
        comments = [{"user": {"type": "User"}, "body": verdict("RISK APPROVE aaaaaaa")}]
        pages = {"files": [{"filename": "lab/trading/live.py", "status": "modified", "patch": "+x"},
                           {"filename": FRAGMENT, "status": "added"}], "commits": api, "comments": comments}
        texts = {"a": self.PR, "b": self.BASE, "d": self.MAIN, "e": self.MAIN + "tip\n", "c": head_text}
        g._gh = gh
        g._paged = lambda path: pages["files" if "/files" in path else "commits" if "/commits" in path else "comments"]
        g._file_at = lambda repo, path, ref: texts.get(ref[0])
        try:
            return g.evaluate(*g.fetch("o/r", 1))
        finally:
            g._gh, g._paged, g._file_at = orig

    def test_main_merged_into_the_branch_keeps_the_verdict_when_clean(self):
        fail, notes = self.fetch_into_main(self.BOTH)
        self.assertEqual(fail, [])
        self.assertIn("RISK APPROVE at aaaaaaa", notes)

    def test_main_merged_into_the_branch_with_an_edit_makes_the_verdict_stale(self):
        fail, _ = self.fetch_into_main(self.BOTH + "an edit inside the merge\n")
        self.assertTrue(any("a merge after the verdict changed" in f for f in fail), fail)
        self.assertEqual(g.outcome(fail), "pending")
        # the merged commit is not on main's tip: not treated as reviewed, so the clean combination is stale too
        fail, _ = self.fetch_into_main(self.BOTH, status="diverged")
        self.assertTrue(any("a merge after the verdict changed" in f for f in fail), fail)


class TrialsAppendOnly(unittest.TestCase):
    """#2102: lab/results/trials.jsonl only grows. fetch() compares it at the PR's merge base (m) with the head (h);
    the base tip (b) may hold rows the branch has not merged. Stubbed `gh`: no network."""

    ROWS = "".join(f'{{"trial": {i}}}\n' for i in range(1, 4))

    def run_gate(self, head_text, status="modified", head="backend/x", labels=(), base_tip=None):
        orig = (g._gh, g._paged, g._file_at)

        def gh(*args):
            if "/compare/" in args[-1]:
                return {"merge_base_commit": {"sha": "m" * 40}}
            return {"base": {"ref": "develop", "sha": "b" * 40}, "head": {"ref": head, "sha": "h" * 40},
                    "labels": [{"name": n} for n in labels]}
        texts = {"m": self.ROWS, "b": base_tip if base_tip is not None else self.ROWS, "h": head_text}
        pages = {"files": [{"filename": g.TRIALS, "status": status}, {"filename": FRAGMENT, "status": "added"}],
                 "commits": [{"sha": "a" * 40, "parents": [{"sha": "m" * 40}], "commit": {"message": "Run" + TRAILER},
                              "author": {"login": "u"}}]}
        g._gh = gh
        g._paged = lambda path: pages["files"] if "/files" in path else pages["commits"] if "/commits" in path else []
        g._file_at = lambda repo, path, ref: texts.get(ref[0]) if path == g.TRIALS else None
        try:
            return g.evaluate(*g.fetch("o/r", 1))
        finally:
            g._gh, g._paged, g._file_at = orig

    @staticmethod
    def rewrites(fail):
        return [f for f in fail if "is not append-only" in f]

    def test_a_pure_append_passes(self):
        fail, _ = self.run_gate(self.ROWS + '{"trial": 4}\n')
        self.assertEqual(fail, [])

    def test_an_edited_reordered_or_deleted_row_fails_whatever_the_labels(self):
        for head_text in (self.ROWS.replace('"trial": 2', '"trial": 22'),            # edited
                          '{"trial": 2}\n{"trial": 1}\n{"trial": 3}\n',               # reordered
                          self.ROWS.replace('{"trial": 2}\n', ""),                    # a row deleted
                          self.ROWS.replace('{"trial": 2}\n', "") + '{"trial": 4}\n'):  # deleted, then appended
            fail, _ = self.run_gate(head_text, labels=("risk:approve",))
            self.assertEqual(len(self.rewrites(fail)), 1, (head_text, fail))
            self.assertEqual(g.outcome(fail), "failure")

    def test_deleting_the_file_fails(self):
        fail, _ = self.run_gate(None, status="removed")
        self.assertEqual(len(self.rewrites(fail)), 1, fail)

    def test_a_branch_behind_the_base_tip_is_judged_on_its_merge_base(self):
        fail, _ = self.run_gate(self.ROWS + '{"trial": 4}\n', base_tip=self.ROWS + '{"trial": 9}\n')
        self.assertEqual(fail, [])

    def test_a_back_merge_is_not_judged(self):
        fail, _ = self.run_gate(self.ROWS.replace('{"trial": 2}\n', ""), head="main", labels=("release",))
        self.assertEqual(self.rewrites(fail), [])

    def test_trials_rewrite_is_the_trials_guard_rule(self):
        import trials_guard
        for base, head in (("", ""), ("a\n", "a\nb\n"), ("a\nb\n", "a\n"), ("a\n", "b\n"), ("a\n", "")):
            self.assertEqual(g.trials_rewrite(base, head) is None,
                             trials_guard.is_append_only(base.encode(), head.encode()), (base, head))
        self.assertIsNone(g.trials_rewrite(None, "a\n"))
        self.assertIsNotNone(g.trials_rewrite("a\n", None))


class StagingPointer(unittest.TestCase):
    """The `staging` branch was the staging preview's deploy pointer (preview.yml, removed in #3484): never merged."""

    def test_a_pr_from_staging_fails_even_when_everything_else_passes(self):
        for base, labels in (("develop", ["risk:approve"]), ("main", ["release"])):
            fail, _ = g.evaluate(pr(labels, base=base, head="staging"), BRIEF, [commit("a")], [verdict("RISK APPROVE aaaaaaa")])
            self.assertTrue(any("deploy pointer" in f for f in fail), (base, fail))
            self.assertEqual(g.outcome(fail), "failure")

    def test_a_pr_into_staging_fails(self):
        fail, _ = g.evaluate(pr([], base="staging", head="backend/x"), BRIEF, [commit("a")], [])
        self.assertTrue(any("deploy pointer" in f for f in fail), fail)

    def test_the_staging_switch_is_a_money_path(self):
        self.assertEqual(g.money_files(["lab/trading/safety.py"]), ["lab/trading/safety.py"])


class ExploreTier(unittest.TestCase):
    """#2291: the explore trader runs every session in production, so it, its rules and its roster need a verdict;
    the protocol is a doc and the trader's tests are test files."""

    FILES = ["lab/explore/trader.py", "lab/explore/roster.py", "lab/explore/cohort-2026-10.toml",
             "lab/explore/sleeve-cards.toml"]

    def test_the_explore_tier_is_a_money_path(self):
        for path in self.FILES:
            self.assertEqual(g.money_files([path]), [path], path)
            fail, _ = g.evaluate(pr(), [path, FRAGMENT], [commit("a")], [])
            self.assertEqual(fail, [g.WAITING + f"needs `risk:approve` (money paths: {path})"], path)

    def test_its_protocol_and_tests_need_no_verdict(self):
        for path in ("lab/explore/PROTOCOL.md", "tests/explore/test_explore_trader.py", "tests/test_explore.py"):
            self.assertEqual(g.money_files([path]), [], path)


class ReorgHomes(unittest.TestCase):
    """Reorganization phase C0b (.claude/plans/2026-11-11-repo-organization-code.md): the future home of every money
    and notify file is on its list before any file moves, so a moved money file can never ship without a verdict.
    The old entries stay until their move phase; every new glob waits in ops/tests/test_paths_exist.py PENDING_MOVE."""

    # Concrete files at each future money home, named as the move map names them (the old file in the comment).
    MONEY = ["lab/trading/live.py", "lab/trading/perps.py", "lab/trading/exits.py", "lab/trading/probe.py",
             "lab/trading/pretrade.py", "lab/trading/safety.py", "lab/trading/switch_crypto_venue.py",
             "lab/trading/switches.py", "lab/trading/decision_trace.py", "lab/trading/__init__.py",
             "lab/predmarkets/kalshi_trader.py", "lab/predmarkets/kalshi_perps.py", "lab/predmarkets/kalshi_account.py",
             "lab/predmarkets/paper_book.py",
             "lab/strategies/library.py",     # strategies.py
             "lab/strategies/crypto.py",      # strategies_crypto.py
             "lab/strategies/ls.py", "lab/strategies/__init__.py",
             "lab/analyst/documents.py",      # analyst.py
             "lab/research/registry.py",
             "lab/explore/roster.py",         # explore.py
             "lab/explore/trader.py",         # explore_trader.py
             "ops/gcp/cd.sh",                 # gcp_cd.sh
             "lab/venues/stats.py",           # venue_stats.py (#2412, C13b)
             "terraform/global/main.tf", "terraform/envs/prod/main.tf", "terraform/envs/prod/variables.tf",
             "terraform/envs/prod/prod.tfvars", "terraform/modules/desk_vm/main.tf",
             "terraform/modules/desk_vm/cloud-init.yaml"]
    NOTIFY = ["lab/core/backup.py", "lab/core/sessions.py", "lab/desk/intel.py", "lab/data/loaders.py",
              "lab/data/receipts.py", "lab/scanners/engine.py", "lab/predmarkets/event_match.py",
              "lab/predmarkets/forecast_feed.py", "lab/predmarkets/forecast_review.py", "ops/github/rulesets.sh",
              "ops/jobs/alerts.py"]

    def test_every_future_money_home_needs_a_risk_verdict(self):
        for path in self.MONEY:
            self.assertEqual(g.money_files([path]), [path], path)
            self.assertFalse(g.is_test_file(path), path)
            fail, _ = g.evaluate(pr(), [path, FRAGMENT], [commit("a")], [])
            self.assertEqual(fail, [g.WAITING + f"needs `risk:approve` (money paths: {path})"], path)
            self.assertEqual(g.outcome(fail), "pending", path)

    def test_a_move_of_a_money_file_needs_a_verdict(self):
        # What a move phase's diff lists: the old path removed and the new one added.
        for old, new in (("lab/live.py", "lab/trading/live.py"), ("lab/strategies.py", "lab/strategies/library.py"),
                         ("lab/analyst.py", "lab/analyst/documents.py"), ("ops/gcp_cd.sh", "ops/gcp/cd.sh"),
                         ("lab/kalshi_account.py", "lab/predmarkets/kalshi_account.py"),
                         ("lab/explore_trader.py", "lab/explore/trader.py"),
                         ("terraform/prod_vm.tf", "terraform/modules/desk_vm/main.tf")):
            self.assertEqual(g.money_files([new]), [new], new)
            fail, _ = g.evaluate(pr(), [old, new, FRAGMENT], [commit("a")], [])
            self.assertTrue(any("risk:approve" in f and new in f for f in fail), (new, fail))

    def test_the_old_entries_stay_until_their_move_phase(self):
        for path in ("lab/trading/live.py", "lab/trading/safety.py", "lab/predmarkets/kalshi_trader.py", "lab/strategies/ls.py", "lab/analyst/documents.py",
                     "lab/research/registry.py", "ops/gcp/cd.sh", "terraform/variables.tf"):
            self.assertEqual(g.money_files([path]), [path], path)
        old_notify = ["lab/data/loaders.py", "ops/jobs/alerts.py", "ops/github/rulesets.sh"]
        self.assertEqual(g.notify_files(old_notify), old_notify)

    def test_every_future_notify_home_prints_a_notice_and_no_verdict(self):
        for path in self.NOTIFY:
            self.assertEqual(g.notify_files([path]), [path], path)
            self.assertEqual(g.money_files([path]), [], path)
            fail, notes = g.evaluate(pr(), [path, FRAGMENT], [commit("a")], [])
            self.assertEqual(fail, [], path)
            self.assertIn(f"risk notice: {path} (no verdict required)", notes)

    def test_display_and_research_homes_stay_off_both_lists(self):
        for path in ("lab/analyst/scorecard.py", "lab/research/backtest.py", "lab/research/studies/x.py",
                     "lab/desk/brief.py", "lab/predmarkets/weather.py", "lab/data/alt.py", "ops/gcp/infra.sh"):
            self.assertEqual(g.money_files([path]), [], path)
            self.assertEqual(g.notify_files([path]), [], path)

    def test_the_ops_tests_home_is_a_test_file(self):
        for path in ("ops/tests/test_review_gates.py", "ops/tests/gitquiet.py", "ops/tests/fixtures/plan.json"):
            self.assertTrue(g.is_test_file(path), path)
        for path in ("ops/testsx/a.py", "ops/review_gates.py", "ops/tests"):
            self.assertFalse(g.is_test_file(path), path)

    def test_every_new_glob_waits_in_pending_move_or_matches_a_file(self):
        from ops.tests import test_paths_exist
        new = OrderCoreOnly.REORG_MONEY | OrderCoreOnly.REORG_NOTIFY
        # A glob leaves PENDING_MOVE in the phase that fills it (terraform/*variables.tf matched a file from the start)
        files = test_paths_exist.repo_files()
        for glob in sorted(new - set(test_paths_exist.PENDING_MOVE)):
            self.assertTrue(any(fnmatch.fnmatch(f, glob) for f in files), f"{glob} neither waits nor matches a file")
        self.assertEqual(set(test_paths_exist.PENDING_MOVE) - new, set(), "a PENDING_MOVE glob on neither list")


class MarkedVerdicts(unittest.TestCase):
    """#208: only ops/verdict.sh's marked verdicts count, one per head commit, and older heads are ignored."""

    def gate(self, comments, commits=None):
        fail, _ = g.evaluate(pr(["risk:approve"]), LIVE, commits or [commit("a")], comments)
        return fail

    def test_an_unmarked_verdict_is_rejected(self):
        # A `Verdict:` line pasted from a live session, without the `Role:` marker line ops/verdict.sh writes.
        for body in ("Verdict: RISK APPROVE aaaaaaa", "Looks fine.\n\nVerdict: RISK APPROVE aaaaaaa\n",
                     "Verdict: RISK APPROVE aaaaaaa\nRole: reviewer",             # role does not match the kind
                     "Verdict: RISK APPROVE aaaaaaa\n\nRole: risk-officer",      # marker not on the next line
                     verdict("RISK APPROVE aaaaaaa") + "\nthanks"):               # marker not closing the comment
            fail = self.gate([body])
            self.assertTrue(any(f.startswith(g.WAITING) and "missing" in f for f in fail), (body, fail))
            self.assertIsNone(g.latest_verdict([body], "RISK"), body)

    def test_a_marked_verdict_passes(self):
        body = "## Risk review\n\nSizing bounded.\n\n" + verdict("RISK APPROVE " + "a" * 12) + "\n"
        self.assertEqual(g.marked_verdict(body), ("RISK", "APPROVE", "a" * 12))
        self.assertEqual(self.gate([body]), [])

    def test_a_marked_verdict_followed_by_the_sessions_attribution_footer_passes(self):
        # The Project's sessions append an attribution footer to every GitHub comment (2026-10-13, #867: the verdict
        # posted with ops/verdict.sh then ended with the footer and the gate read it as missing).
        footer = "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_"
        body = "## Risk review\n\nSizing bounded.\n\n" + verdict("RISK APPROVE " + "a" * 12) + footer
        self.assertEqual(g.marked_verdict(body), ("RISK", "APPROVE", "a" * 12))
        self.assertEqual(self.gate([body]), [])
        self.assertEqual(g.marked_verdict(body + "\n"), ("RISK", "APPROVE", "a" * 12))
        # only the footer is forgiven: any other trailing text still breaks the marker, and the footer alone is nothing
        self.assertIsNone(g.marked_verdict(verdict("RISK APPROVE " + "a" * 12) + "\nthanks" + footer))
        self.assertIsNone(g.marked_verdict(verdict("RISK APPROVE " + "a" * 12) + footer + "\nthanks"))
        self.assertIsNone(g.marked_verdict("Looks fine." + footer))

    def test_two_marked_verdicts_on_the_same_head_count_as_one(self):
        # Two risk-officer runs posting on the same head (352e961 on #185).
        a, b = commit("a"), {**commit("b"), "parents": ["a" * 40]}
        comments = ["run 1\n\n" + verdict("RISK APPROVE bbbbbbb"), "run 2\n\n" + verdict("RISK APPROVE " + "b" * 12)]
        self.assertEqual(g.verdicts_by_head(comments, "RISK", [a, b]), {"b" * 40: ("APPROVE", "b" * 12)})
        self.assertEqual(self.gate(comments, [a, b]), [])
        # On one head, the later of the two decides.
        comments.append("run 3\n\n" + verdict("RISK BLOCK bbbbbbb"))
        self.assertEqual(len(g.verdicts_by_head(comments, "RISK", [a, b])), 1)
        self.assertTrue(any("BLOCK" in f for f in self.gate(comments, [a, b])))

    def test_a_verdict_on_a_stale_head_is_ignored(self):
        a, b = commit("a"), {**commit("b"), "parents": ["a" * 40]}
        # A BLOCK on the older head a, posted after the APPROVE of the current head b, does not override it.
        comments = [verdict("RISK APPROVE bbbbbbb"), verdict("RISK BLOCK aaaaaaa")]
        self.assertEqual(g.select_verdict(comments, "RISK", [a, b]), ("APPROVE", "bbbbbbb"))
        self.assertEqual(self.gate(comments, [a, b]), [])
        # And an APPROVE on the older head does not stand in for the current head's BLOCK.
        comments = [verdict("RISK BLOCK bbbbbbb"), verdict("RISK APPROVE aaaaaaa")]
        self.assertTrue(any("BLOCK" in f for f in self.gate(comments, [a, b])))


class CraftedVerdicts(unittest.TestCase):
    """QA: attempts to get a label accepted without a real, current verdict (PR #21 review)."""

    def gate(self, comments, labels=("risk:approve",), files=("lab/trading/live.py", FRAGMENT), commits=None):
        fail, _ = g.evaluate(pr(labels), list(files), commits or [commit("a")], comments)
        return fail

    def test_quoted_or_indented_verdict_lines(self):
        # A reply quoting an old verdict is not a verdict, and neither is an indented one: ops/verdict.sh writes
        # the line flush left (#208).
        self.assertTrue(any("missing" in f for f in self.gate(["> " + verdict("RISK APPROVE aaaaaaa")])))
        self.assertTrue(any("missing" in f for f in self.gate(["   " + verdict("RISK APPROVE aaaaaaa")])))

    def test_verdict_must_be_on_its_own_line_start(self):
        self.assertTrue(any("missing" in f for f in self.gate(["I would say " + verdict("RISK APPROVE aaaaaaa")])))

    def test_near_miss_words_do_not_count(self):
        for body in (verdict("RISK APPROVED aaaaaaa"), verdict("RISK PASS aaaaaaa"), verdict("RISK APPROVE-ish aaaaaaa")):
            fail = self.gate([body])
            self.assertTrue(fail, body)

    def test_qa_pass_does_not_satisfy_risk(self):
        fail = self.gate([verdict("QA PASS aaaaaaa")], labels=("qa:pass", "risk:approve"))
        self.assertTrue(any("RISK" in f and "missing" in f for f in fail))
        fail = self.gate([verdict("QA PASS aaaaaaa"), verdict("RISK PASS aaaaaaa")], labels=("qa:pass", "risk:approve"))
        self.assertTrue(any("risk:approve" in f for f in fail))

    def test_verdict_without_sha_or_with_a_foreign_sha_is_ignored(self):
        # #208: a verdict that names no commit of this PR (none, or an older head rebased away) does not count.
        self.assertTrue(any("missing" in f for f in self.gate([verdict("RISK APPROVE")])))
        self.assertTrue(any("missing" in f for f in self.gate([verdict("RISK APPROVE 1234567")])))

    def test_uppercase_sha_and_lowercase_words_still_match(self):
        self.assertEqual(self.gate(["verdict: risk approve AAAAAAA\nRole: risk-officer"]), [])

    def test_only_the_closing_verdict_of_a_comment_counts(self):
        # ops/verdict.sh ends its comment with the marked verdict; a `Verdict:` line in the evidence above it is text.
        self.assertTrue(any("BLOCK" in f for f in self.gate(["Verdict: RISK APPROVE aaaaaaa\n" + verdict("RISK BLOCK aaaaaaa")])))
        self.assertEqual(self.gate(["Verdict: RISK BLOCK aaaaaaa\n" + verdict("RISK APPROVE aaaaaaa")]), [])

    def test_qa_block_label_fails_even_with_a_pass_verdict(self):
        fail = self.gate([verdict("RISK APPROVE aaaaaaa")], labels=("risk:approve", "qa:block"))
        self.assertTrue(any("qa:block" in f for f in fail))

    def test_block_label_also_fails_a_back_merge(self):
        fail, _ = g.evaluate(pr(["release", "qa:block"], base="develop", head="main"), [], [commit("r", "x")], [])
        self.assertTrue(any("qa:block" in f for f in fail))

    def test_non_merge_after_a_merge_after_the_verdict_is_stale(self):
        commits = [commit("a"), commit("m", "Merge develop", merge=True), commit("b")]
        self.assertTrue(any("stale" in f for f in self.gate([verdict("RISK APPROVE aaaaaaa")], commits=commits)))

    def test_a_single_paragraph_commit_needs_only_the_verdict(self):
        only = commit("b", "Role: backend-engineer")
        self.assertEqual(self.gate([verdict("RISK APPROVE bbbbbbb")], commits=[only]), [])

    def test_money_globs_cover_nested_venue_files_and_renames(self):
        self.assertEqual(g.money_files(["lab/venues/okx/client.py"]), ["lab/venues/okx/client.py"])

    def test_human_comments_keeps_ghost_users_and_drops_every_bot(self):
        raw = [{"user": None, "body": verdict("QA PASS aaaaaaa")},
               {"user": {"type": "Bot", "login": "github-actions[bot]"}, "body": verdict("QA PASS aaaaaaa")},
               {"user": {"type": "User", "login": "example-user"}, "body": None}]
        self.assertEqual(g.human_comments(raw), [verdict("QA PASS aaaaaaa"), ""])

    def test_side_branch_commit_merged_after_the_verdict_makes_it_stale(self):
        # `side` was written before the review on another local branch, so the PR commits API (chronological)
        # lists it before `a`; it is merged into the PR after risk approved `a`. The code in `side` was never reviewed.
        side = {"sha": "s" * 40, "parents": ["base000"], "message": "Unreviewed change" + TRAILER}
        a = {"sha": "a" * 40, "parents": ["base000"], "message": "Reviewed" + TRAILER}
        merge = {"sha": "m" * 40, "parents": ["a" * 40, "s" * 40], "message": "Merge side"}
        fail = self.gate([verdict("RISK APPROVE aaaaaaa")], commits=[side, a, merge])
        self.assertTrue(any("stale" in f for f in fail), fail)

    def test_only_the_release_candidate_branch_is_a_release_pr(self):
        fail, _ = g.evaluate(pr(["release"], base="main", head="release/my-hotfix"), ["lab/trading/live.py"],
                             [commit("a")], [])
        self.assertTrue(fail)


class Recheck(unittest.TestCase):
    """QA re-review of PR #21 at 61e14bd: attempts to break the fixes for the BLOCK at f54ec0c."""

    def gate(self, comments, commits, labels=("risk:approve",)):
        fail, _ = g.evaluate(pr(labels), LIVE, commits, comments)
        return fail

    def test_ancestry_not_list_order_decides(self):
        # An ancestor of the verdict listed after it (API order is by date; a rebase can reorder dates) is reviewed.
        old = {"sha": "o" * 40, "parents": ["base000"], "message": "Older" + TRAILER}
        v = {"sha": "a" * 40, "parents": ["o" * 40], "message": "Reviewed" + TRAILER}
        self.assertEqual(self.gate([verdict("RISK APPROVE aaaaaaa")], [v, old]), [])

    def test_verdict_on_a_merge_head_covers_both_sides(self):
        a = {"sha": "a" * 40, "parents": ["base000"], "message": "Work" + TRAILER}
        side = {"sha": "c" * 40, "parents": ["base000"], "message": "Side" + TRAILER}
        m = {"sha": "e" * 40, "parents": ["a" * 40, "c" * 40], "message": "Merge"}
        self.assertEqual(self.gate([verdict("RISK APPROVE eeeeeee")], [a, side, m]), [])
        # ...and a commit on top of that merge is not.
        b = {"sha": "b" * 40, "parents": ["e" * 40], "message": "After" + TRAILER}
        self.assertTrue(any("stale" in f for f in self.gate([verdict("RISK APPROVE eeeeeee")], [a, side, m, b])))

    def test_verdict_on_a_commit_rebased_away_is_ignored(self):
        new = {"sha": "n" * 40, "parents": ["base000"], "message": "Same change, rebased" + TRAILER}
        self.assertTrue(any("missing" in f for f in self.gate([verdict("RISK APPROVE aaaaaaa")], [new])))

    def test_money_file_renamed_to_a_harmless_name_needs_risk(self):
        fail, _ = g.evaluate(pr(["qa:pass"]), ["lab/old_live.py", "lab/trading/live.py"], [commit("a")],
                             [verdict("QA PASS aaaaaaa")])
        self.assertTrue(any("risk:approve" in f for f in fail))

    def test_live_toml_forms_that_are_caught(self):
        for patch in ("+live = true", "+live=true", "+  live = true  # promoted", "@@ -1 +1 @@\n-live = false\n+live = true"):
            self.assertTrue(g.live_toml_changes([{"filename": "lab/experiments/x.toml", "patch": patch}]), patch)

    def test_removing_live_false_is_a_money_path(self):
        # lab/experiments/ibs-reversion.toml has `live = false` and lab/results/ibs-reversion.json says PASS, so
        # deleting that one line makes lab/trading/live.py trade IBS (which failed the close-timing study, AGENTS.md).
        changed = [{"filename": "lab/experiments/ibs-reversion.toml",
                    "patch": "@@ -1,4 +1,3 @@\n name = \"ibs-reversion\"\n-live = false\n notes = \"\""}]
        live = g.live_toml_changes(changed)
        self.assertTrue(live)
        fail, _ = g.evaluate(pr(["qa:pass"]), ["lab/experiments/ibs-reversion.toml"] + live, [commit("a")],
                             [verdict("QA PASS aaaaaaa")])
        self.assertTrue(any("risk:approve" in f for f in fail))


class Fetch(unittest.TestCase):
    """fetch() maps the GitHub API payloads; stubbed so no network is touched."""

    def test_fetch_maps_renames_bot_comments_and_commits(self):
        pages = {
            "files": [{"filename": "lab/new_name.py", "previous_filename": "lab/trading/live.py"}, {"filename": "README.md"}],
            "commits": [{"sha": "a" * 40, "parents": [{"sha": "p"}], "commit": {"message": "m"},
                         "author": {"login": "dependabot[bot]"}},
                        {"sha": "b" * 40, "parents": [{"sha": "p"}], "commit": {"message": "m"}, "author": None}],
            "comments": [{"user": {"type": "Bot"}, "body": verdict("QA PASS aaaaaaa")},
                         {"user": {"type": "User"}, "body": "hello"}],
        }
        orig_gh, orig_paged = g._gh, g._paged
        g._gh = lambda *a: {"base": {"ref": "develop"}, "head": {"ref": "x/y"}, "labels": [{"name": "qa:pass"}]}
        g._paged = lambda path: pages["files" if "/files" in path else "commits" if "/commits" in path else "comments"]
        try:
            p, files, commits, comments = g.fetch("o/r", 1)
        finally:
            g._gh, g._paged = orig_gh, orig_paged
        self.assertEqual(p, {"base": "develop", "head": "x/y", "labels": ["qa:pass"]})
        self.assertIn("lab/trading/live.py", files)
        self.assertEqual(g.money_files(files), ["lab/trading/live.py"])
        self.assertEqual(commits, [{"sha": "a" * 40, "parents": ["p"]}, {"sha": "b" * 40, "parents": ["p"]}])
        self.assertEqual(comments, ["hello"])

    def test_main_exit_codes(self):
        orig = g.fetch
        out = io.StringIO()
        try:
            g.fetch = lambda repo, n: (pr(["risk:block"]), BRIEF, [commit("a")], [])
            with contextlib.redirect_stdout(out):
                self.assertEqual(g.main(["5", "--repo", "o/r"]), 1)
            g.fetch = lambda repo, n: (pr(), LIVE, [commit("a")], [])       # waits for risk: pending, exit 3
            with contextlib.redirect_stdout(out):
                self.assertEqual(g.main(["5", "--repo", "o/r"]), 3)
            g.fetch = lambda repo, n: (pr(), BRIEF, [commit("a")], [])
            with contextlib.redirect_stdout(out):
                self.assertEqual(g.main(["5", "--repo", "o/r"]), 0)
                self.assertEqual(g.main([]), 2)
        finally:
            g.fetch = orig
        self.assertIn("review-gates: FAIL", out.getvalue())
        self.assertIn("review-gates: PENDING", out.getvalue())
        self.assertIn("- WAITING: needs `risk:approve`", out.getvalue())


class ContentProbes(unittest.TestCase):
    """QA third review of #21: content-level money paths must flag what trades and nothing that does not."""

    RESULT = {"verdict": "PASS", "selected": {"lookback": 20, "atr": 3.0}, "holdout_stale": False,
              "sharpe": 1.1, "trials": 12}

    def results(self, before, after, status="modified", name="lab/results/x.json"):
        changed = [{"filename": name, "status": status}]
        return g.content_changes(changed, {name: before}.get, {name: after}.get)

    def test_reordered_keys_reformatting_and_non_trading_fields_do_not_flag(self):
        before = json.dumps(self.RESULT)
        reordered = json.dumps({"trials": 12, "holdout_stale": False, "sharpe": 1.1,
                                "selected": {"atr": 3.0, "lookback": 20}, "verdict": "PASS"}, indent=4)
        self.assertEqual(self.results(before, reordered), [])
        self.assertEqual(self.results(before, json.dumps({**self.RESULT, "sharpe": 0.4, "trials": 13})), [])

    def test_each_trading_field_flags(self):
        before = json.dumps(self.RESULT)
        for field, value in (("verdict", "INCUBATE"), ("selected", {"lookback": 30, "atr": 3.0}),
                             ("holdout", {"stress": {"sharpe": 0.1}}), ("holdout_stale", True)):
            self.assertEqual(self.results(before, json.dumps({**self.RESULT, field: value})),
                             ["lab/results/x.json (changes verdict/selected/holdout/holdout_stale)"], field)
        # dropping a field changes what lab/trading/live.py sees (state.get(...) -> None)
        self.assertTrue(self.results(before, json.dumps({k: v for k, v in self.RESULT.items() if k != "verdict"})))

    def test_new_removed_unparseable_and_non_object_results_flag(self):
        good = json.dumps(self.RESULT)
        self.assertTrue(self.results(None, good, status="added"))
        self.assertTrue(self.results(good, None, status="removed"))
        self.assertTrue(self.results(good, "{not json"))
        self.assertTrue(self.results(good, "[1, 2]"))

    def test_renamed_results_file_compares_old_base_with_new_head(self):
        good = json.dumps(self.RESULT)
        changed = [{"filename": "lab/results/y.json", "previous_filename": "lab/results/x.json", "status": "renamed"}]
        self.assertEqual(g.content_changes(changed, {"lab/results/x.json": good}.get,
                                           {"lab/results/y.json": good}.get), [])
        self.assertTrue(g.content_changes(changed, {"lab/results/x.json": good}.get,
                                          {"lab/results/y.json": json.dumps({**self.RESULT, "verdict": "FAIL"})}.get))

    def test_param_change_on_a_live_experiment_flags_and_on_a_paper_one_does_not(self):
        explicit = 'strategy = "s"\nlive = true\n\n[fixed]\nlookback = 20\n'
        default = 'strategy = "s"\n\n[fixed]\nlookback = 20\n'
        paper = 'strategy = "s"\nlive = false\n\n[fixed]\nlookback = 20\n'
        for text, flagged in ((explicit, True), (default, True), (paper, False)):
            name = "lab/experiments/e.toml"
            changed = [{"filename": name, "status": "modified", "patch": "-lookback = 20\n+lookback = 30"}]
            got = g.content_changes(changed, {name: text}.get, {name: text.replace("20", "30")}.get)
            self.assertEqual(bool(got), flagged, text)
            # the patch does not touch a `live =` line, so only the content rule can catch it
            self.assertEqual(g.live_toml_changes(changed), [])

    def test_live_experiment_renamed_or_deleted_flags_new_one_does_not(self):
        live = 'strategy = "s"\n'
        renamed = [{"filename": "lab/experiments/b.toml", "previous_filename": "lab/experiments/a.toml",
                    "status": "renamed"}]
        self.assertEqual(g.content_changes(renamed, {"lab/experiments/a.toml": live}.get, lambda p: live),
                         ["lab/experiments/a.toml (changes a live experiment)"])
        gone = [{"filename": "lab/experiments/a.toml", "status": "removed"}]
        self.assertEqual(g.content_changes(gone, {"lab/experiments/a.toml": live}.get, lambda p: None),
                         ["lab/experiments/a.toml (deletes a live experiment)"])
        new = [{"filename": "lab/experiments/n.toml", "status": "added"}]
        self.assertEqual(g.content_changes(new, lambda p: None, lambda p: live), [])

    def test_is_live_agrees_with_the_registry_on_every_real_experiment(self):
        # _is_live reads `live = false` with a regex; lab.research.registry reads the top-level key with tomllib.
        import pathlib
        import tomllib
        exps = pathlib.Path(__file__).resolve().parents[2] / "lab" / "experiments"
        tomls = sorted(exps.glob("*.toml"))
        self.assertTrue(tomls)
        for p in tomls:
            text = p.read_text()
            self.assertEqual(g._is_live(text), tomllib.loads(text).get("live", True), p.name)

    def test_live_line_ignores_context_lines_and_similar_keys(self):
        for patch in (" live = false\n+notes = \"x\"", "+livestream = true", "+alive = true", "+# live = true"):
            self.assertEqual(g.live_toml_changes([{"filename": "lab/experiments/x.toml", "patch": patch}]), [], patch)
        for patch in ("-live = true", "-  live=false", "+live = true # promoted"):
            self.assertTrue(g.live_toml_changes([{"filename": "lab/experiments/x.toml", "patch": patch}]), patch)

    def test_249_commits_are_still_checked(self):
        commits = [commit(f"{i:040x}") for i in range(249)]
        commits = [{**c, "parents": [commits[i - 1]["sha"]] if i else ["p"]} for i, c in enumerate(commits)]
        fail, _ = g.evaluate(pr(["qa:pass"]), BRIEF, commits, [verdict("QA PASS " + f"{248:040x}")])
        self.assertEqual(fail, [])


class FileAt(unittest.TestCase):
    """_file_at and fetch() read base/head contents through `gh api` (stubbed: no network)."""

    def run_gh(self, returncode, stdout="", stderr=""):
        calls = []
        orig = g.subprocess.run

        def fake(cmd, **kw):
            calls.append(cmd)
            return g.subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
        g.subprocess.run = fake
        self.addCleanup(setattr, g.subprocess, "run", orig)
        return calls

    def test_found_missing_and_error(self):
        calls = self.run_gh(0, stdout="live = false\n")
        self.assertEqual(g._file_at("o/r", "lab/experiments/a b.toml", "abc123"), "live = false\n")
        self.assertIn("repos/o/r/contents/lab/experiments/a%20b.toml?ref=abc123", calls[0])
        self.run_gh(1, stderr="gh: Not Found (HTTP 404)")
        self.assertIsNone(g._file_at("o/r", "lab/results/x.json", "abc"))
        self.run_gh(1, stderr="gh: Server Error (HTTP 502)")
        with self.assertRaises(RuntimeError):   # fail closed: the check goes red instead of passing
            g._file_at("o/r", "lab/results/x.json", "abc")

    def test_fetch_reads_base_and_head_at_their_shas(self):
        reads = []
        orig = (g._gh, g._paged, g._file_at)
        g._gh = lambda *a: {"base": {"ref": "develop", "sha": "b" * 40}, "head": {"ref": "x", "sha": "h" * 40},
                            "labels": []}
        g._paged = lambda path: ([{"filename": "lab/results/x.json", "status": "modified", "patch": ""}]
                                 if "/files" in path else [])

        def file_at(repo, path, ref):
            reads.append((path, ref[:1]))
            return json.dumps({"verdict": "PASS" if ref.startswith("b") else "INCUBATE"})
        g._file_at = file_at
        try:
            _, files, _, _ = g.fetch("o/r", 1)
        finally:
            g._gh, g._paged, g._file_at = orig
        self.assertEqual(sorted(reads), [("lab/results/x.json", "b"), ("lab/results/x.json", "h")])
        self.assertIn("lab/results/x.json (changes verdict/selected/holdout/holdout_stale)", files)


class PushRunsWaitForCi(unittest.TestCase):
    """#78: the old host's "Wait for CI" held each production deploy until every GitHub Actions
    workflow run on the pushed main commit had finished. Since #1636 step 2 `ci` runs on pull requests only (the PR's
    own run tested the tree that merges), and no workflow on push to main may wait for the deploy."""

    WF = Path(__file__).resolve().parents[2] / ".github" / "workflows"

    def triggers(self, name):
        import re
        text = (self.WF / name).read_text()
        start = text.index("\non:\n") + 1
        nxt = re.search(r"^[A-Za-z]", text[start + 4:], re.M)
        return text[start:start + 4 + nxt.start()] if nxt else text[start:]

    def test_ci_runs_on_pull_requests_only(self):
        # #1636 step 2: no `ci` on a push to main. deploy.yml does not wait on one; it re-gates the merged PR with
        # the parent's ops/review_gates.py instead (DeployRegate).
        on = self.triggers("ci.yml")
        self.assertNotIn("push:", on)
        self.assertIn("  pull_request:\n    branches: [develop, main]\n", on)
        self.assertNotIn("paths", on)       # a path filter would leave some PRs without `ci`
        # the only skip is for pull_request back-merges
        self.assertIn("github.event_name == 'pull_request' && github.head_ref == 'main'", CiWorkflow.BACK_MERGE)

    def test_no_workflow_on_push_to_main_waits_for_the_deploy(self):
        # Production moved to GCP (ADR 0031): deploy.yml *is* the deploy on a push to main, so it waits for its own
        # /healthz; nothing holds it on the other checks. Every other push workflow still must not wait on the deploy.
        for path in sorted(self.WF.glob("*.yml")):
            on = self.triggers(path.name)
            if "  push:" in on and path.name != "deploy.yml":
                self.assertNotIn("healthz", path.read_text().lower(), path.name)
        # Simplify step 9: deploy.yml's job in the `production` environment is the one GitHub deployment record.
        envs = {p.name for p in self.WF.glob("*.yml") if re.search(r"^ +name: production$", p.read_text(), re.M)}
        self.assertEqual(envs, {"deploy.yml"})


class DeployRegate(unittest.TestCase):
    """#1636 step 2: deploy.yml re-gates the PR a push to main merged with the PARENT commit's ops/review_gates.py
    before it builds (the control ops/release.sh ran at release time), skips a release PR's merge, fails closed on
    anything else, and leaves the `sha` dispatch (rollback) without a re-gate."""

    YML = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "deploy.yml"
    STEP = "Re-gate the merged PR with the parent's review_gates.py"

    def block(self):
        text = self.YML.read_text()
        step = text[text.index(f"- name: {self.STEP}\n"):]
        m = re.search(r"\n(\s+)run: \|\n((?:\1  .*\n|\s*\n)+)", step)
        return "\n".join(line[len(m.group(1)) + 2:] for line in m.group(2).splitlines())

    def test_the_regate_runs_on_a_push_before_the_build(self):
        text = self.YML.read_text()
        build = "- name: Build, deploy and wait for /healthz"
        self.assertLess(text.index(self.STEP), text.index(build))
        step = text[text.index(self.STEP):text.index(build)]
        self.assertIn("if: github.event_name == 'push'\n", step)
        self.assertIn("\n  pull-requests: read", text.split("\njobs:")[0])
        self.assertIn("DEPLOY_SHA: ${{ inputs.sha || github.sha }}", text)   # the rollback path is unchanged
        self.assertIn("\n  workflow_dispatch:\n", text)
        block = self.block()
        self.assertIn('git show "$parent:ops/review_gates.py" > "$gate"', block)
        self.assertIn('python3 -I "$gate" "$pr"', block)
        self.assertNotIn("python3 ops/", block)        # never the pushed commit's copy

    def run_step(self, prs, parent_exit=0, pushed=None):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            root, tools = Path(d, "repo"), Path(d, "bin")
            (root / "ops").mkdir(parents=True)
            tools.mkdir()

            def git(*args):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root,
                                      check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q")
            gitquiet.quiet(git)
            (root / "ops/review_gates.py").write_text(
                f"import sys\nprint('PARENT GATE', sys.argv[1:])\nsys.exit({parent_exit})\n", newline="\n")
            git("add", ".")
            git("commit", "-qm", "parent")
            (root / "ops/review_gates.py").write_text("print('PUSHED GATE RAN')\n", newline="\n")
            git("commit", "-qam", "pushed")
            gh = tools / "gh"
            gh.write_text('#!/bin/sh\necho "$*" >> "$GH_LOG"\nprintf "%s" "$FAKE_PRS"\n', newline="\n")
            gh.chmod(0o755)
            log = Path(d, "gh.log")
            env = bash_env({**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
                            "PUSHED": pushed or git("rev-parse", "HEAD"), "FAKE_PRS": prs,
                            "GITHUB_REPOSITORY": "o/r", "RUNNER_TEMP": d, "GH_LOG": str(log),
                            "GITHUB_STEP_SUMMARY": str(Path(d, "summary"))})
            r = subprocess.run(["bash", "-c", self.block()], cwd=root, capture_output=True, text=True, env=env)
            return r, (log.read_text() if log.exists() else "")

    def test_a_feature_pr_merge_is_judged_by_the_parents_gate(self):
        r, log = self.run_step("12 backend/x")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PARENT GATE ['12', '--repo', 'o/r']", r.stdout)
        self.assertNotIn("PUSHED GATE RAN", r.stdout)
        self.assertRegex(log, r"api repos/o/r/commits/[0-9a-f]{40}/pulls")
        r, _ = self.run_step("12 backend/x", parent_exit=1)     # a red or pending verdict stops the deploy
        self.assertNotEqual(r.returncode, 0)
        r, _ = self.run_step("12 backend/x", parent_exit=3)
        self.assertNotEqual(r.returncode, 0)

    def test_a_release_pr_merge_skips_the_regate(self):
        r, _ = self.run_step("40 release/candidate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("GATE", r.stdout)

    def test_no_pr_two_prs_or_a_bad_sha_fail_closed(self):
        for prs in ("", "12 backend/x\n13 backend/y"):
            r, _ = self.run_step(prs)
            self.assertEqual(r.returncode, 1, (prs, r.stdout))
            self.assertIn("not the merge of exactly one PR", r.stdout)
            self.assertNotIn("GATE", r.stdout)
        r, log = self.run_step("12 backend/x", pushed="HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(log, "")


class GatesWorkflow(unittest.TestCase):
    """gates.yml runs the base commit's review_gates.py, checks out nothing of the PR, never falls back, and turns the
    script's exit code into the `review-gates` commit status (pending while a PR waits for its risk verdict)."""

    YML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".github", "workflows", "gates.yml")

    def run_blocks(self):
        import re
        text = Path(self.YML).read_text()
        blocks = re.findall(r"\n(\s+)run: \|\n((?:\1  .*\n|\s*\n)+)", text)
        self.assertEqual(len(blocks), 3, "gates.yml: a find-the-PR step, an evaluate step and a status step")
        return ["\n".join(line[len(ind) + 2:] for line in body.splitlines()) for ind, body in blocks]

    def which_copy_runs(self, base_has, head_has, base_exit=0):
        """Run the evaluate step; (rc, stdout, the `state` it wrote to GITHUB_OUTPUT)."""
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for side, has in (("base", base_has), ("head", head_has)):
                if has:
                    os.makedirs(os.path.join(d, side, "ops"))
                    with open(os.path.join(d, side, "ops", "review_gates.py"), "w") as fh:
                        fh.write(f"import sys; print('{side}', sys.argv[1:]); sys.exit({base_exit})\n")
            out = os.path.join(d, "out")
            Path(out).write_text("")
            r = subprocess.run(["bash", "-c", self.run_blocks()[1]], cwd=d, capture_output=True, text=True,
                               env=bash_env({**os.environ, "PR": "21", "GITHUB_OUTPUT": out}))
            return r.returncode, r.stdout.strip(), Path(out).read_text().strip()

    def test_base_copy_judges(self):
        self.assertEqual(self.which_copy_runs(base_has=True, head_has=True), (0, "base ['21']", "state=success"))

    def test_the_exit_code_maps_to_the_status_state(self):
        for code, state in ((0, "success"), (3, "pending"), (1, "failure"), (2, "failure")):
            rc, _, out = self.which_copy_runs(base_has=True, head_has=False, base_exit=code)
            self.assertEqual((rc, out), (0, f"state={state}"), code)

    def test_no_bootstrap_fallback_to_the_prs_copy(self):
        # Risk review of #21: the PR's own copy must never judge it (bootstrap ships with REQUIRED_CHECKS=ci).
        rc, out, state = self.which_copy_runs(base_has=False, head_has=True)
        self.assertEqual(state, "state=failure")
        self.assertIn("::error::", out)
        self.assertNotIn("head [", out)

    def post_status(self, state, live_suites="1", back_merge="false"):
        """Run the status step with a stub `gh`: the check-runs query answers `live_suites` (non-skipped `suites`
        runs on the head), every other call records its arguments; (rc, recorded args)."""
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            gh = os.path.join(d, "gh")
            Path(gh).write_text('#!/bin/sh\ncase "$*" in *check-runs*) echo "$LIVE_SUITES"; '
                                'echo x >> "$(dirname "$0")/polls"; exit 0;; esac\n'
                                'printf "%s\\n" "$@" > "$(dirname "$0")/args"\n')
            os.chmod(gh, 0o755)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "STATE": state, "SHA": "f" * 40,
                   "GITHUB_REPOSITORY": "o/r", "RUN_URL": "https://example.invalid/run/1", "LIVE_SUITES": live_suites,
                   "BACK_MERGE": back_merge}
            r = subprocess.run(["bash", "-c", self.run_blocks()[2]], cwd=d, capture_output=True, text=True,
                               env=bash_env(env))
            args = Path(d, "args").read_text().splitlines() if Path(d, "args").exists() else []
            self.polls = len(Path(d, "polls").read_text().split()) if Path(d, "polls").exists() else 0
            return r.returncode, args

    def test_no_success_before_the_heads_ci_run_exists_and_pending_not_failure(self):
        # QA on #128 (D1): after `gh pr ready` the draft's skipped checks count as passing until ci's run exists.
        # 2026-11-09 (#2026, #2038): on every path, a develop PR's ci-completion run of the draft's skipped ci and a
        # release PR's push run alike, "no ci result yet" is pending, never failure, and polls once without waiting.
        code, args = self.post_status("success", live_suites="0")
        self.assertEqual((code, self.polls), (0, 1))
        self.assertIn("state=pending", args)
        self.assertIn("description=waiting for ci: the gate runs again when it completes", args)
        self.assertNotIn("sleep", self.run_blocks()[2])
        code, args = self.post_status("success", live_suites="1")
        self.assertEqual((code, self.polls), (0, 1))
        self.assertIn("state=success", args)
        # a back-merge skips ci's jobs by design; pending and failure do not wait
        for state, back in (("success", "true"), ("pending", "false"), ("failure", "false")):
            self.post_status(state, live_suites="0", back_merge=back)
            self.assertEqual(self.polls, 0, (state, back))

    def test_a_docs_only_head_counts_a_successful_ci_run(self):
        # #276: a docs-only PR never runs the suites, so the wait must also accept this head's completed, successful
        # ci check run; a skipped ci (the draft's) still does not count.
        block = self.run_blocks()[2]
        self.assertIn('(.name == "suites" and .conclusion != "skipped")', block)
        self.assertIn('(.name == "ci" and .conclusion == "success")', block)
        self.assertNotIn("check_name=suites", block)

    def test_a_risk_pending_verdict_keeps_its_own_description(self):
        self.assertIn("description=waiting for risk review (risk:approve on a money path)",
                      self.post_status("pending", live_suites="0")[1])

    def find_pr(self, event, pulls=None, pr="", dispatch=""):
        """Run the find-the-PR step with a stub `gh`; the GITHUB_OUTPUT it wrote, as a dict."""
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            gh = os.path.join(d, "gh")
            Path(gh).write_text('#!/bin/sh\ncase "$*" in *"/pulls "*|*"/pulls -q"*) printf "%s" "$PULLS";; '
                                '*) printf "%s" "$PR_LINE";; esac\n')
            os.chmod(gh, 0o755)
            out = os.path.join(d, "out")
            Path(out).write_text("")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "GITHUB_OUTPUT": out, "GITHUB_REPOSITORY": "o/r",
                   "EVENT": event, "PR_NUMBER": "7", "PR_HEAD": "h" * 40, "PR_BASE": "b" * 40, "BACK_MERGE": "false",
                   "RUN_PR": "", "RUN_SHA": "" if dispatch else "h" * 40, "PULLS": pulls or "", "PR_LINE": pr,
                   "DISPATCH_PR": dispatch}
            subprocess.run(["bash", "-c", self.run_blocks()[0]], cwd=d, capture_output=True, text=True, env=bash_env(env),
                           check=True)
            return dict(line.split("=", 1) for line in Path(out).read_text().split())

    def test_the_ci_completion_run_judges_the_open_ready_pr_at_that_head(self):
        self.assertEqual(self.find_pr("pull_request"),
                         {"skip": "false", "number": "7", "head": "h" * 40, "base": "b" * 40, "back_merge": "false"})
        self.assertEqual(self.find_pr("workflow_run", pulls="9", pr=f"open false {'h' * 40} {'c' * 40} false o/r"),
                         {"skip": "false", "number": "9", "head": "h" * 40, "base": "c" * 40, "back_merge": "false"})
        for line in (f"open true {'h' * 40} {'c' * 40} false o/r",     # a draft
                     f"closed false {'h' * 40} {'c' * 40} false o/r",   # merged or closed since
                     f"open false {'n' * 40} {'c' * 40} false o/r",     # a newer push: its own ci run follows
                     f"open false {'h' * 40} {'c' * 40} false fork/r",  # a fork's PR
                     ""):                                               # no PR at all (a push to main)
            self.assertEqual(self.find_pr("workflow_run", pulls="9", pr=line)["skip"], "true", line)
        self.assertEqual(self.find_pr("workflow_run", pulls="", pr="")["skip"], "true")

    def test_a_dispatch_judges_the_named_pr_at_its_current_head(self):
        # 2026-11-09: gates-sweep (or a person) dispatches the gate for a PR whose ci-completion run never posted.
        self.assertEqual(self.find_pr("workflow_dispatch", pr=f"open false {'n' * 40} {'c' * 40} false o/r", dispatch="9"),
                         {"skip": "false", "number": "9", "head": "n" * 40, "base": "c" * 40, "back_merge": "false"})
        for line in (f"open true {'n' * 40} {'c' * 40} false o/r", f"closed false {'n' * 40} {'c' * 40} false o/r",
                     f"open false {'n' * 40} {'c' * 40} false fork/r", ""):
            self.assertEqual(self.find_pr("workflow_dispatch", pr=line, dispatch="9")["skip"], "true", line)
        # anything but a number names no PR
        self.assertEqual(self.find_pr("workflow_dispatch", pr=f"open false {'n' * 40} {'c' * 40} false o/r",
                                      dispatch="9; rm -rf /")["skip"], "true")

    def test_the_status_step_posts_review_gates_and_fails_the_job_only_on_failure(self):
        for state, rc in (("success", 0), ("pending", 0), ("failure", 1), ("", 1), ("weird", 1)):
            code, args = self.post_status(state)
            self.assertEqual(code, rc, state)
            self.assertIn("repos/o/r/statuses/" + "f" * 40, args, state)
            self.assertIn("context=review-gates", args, state)
            self.assertIn(f"state={state if state in ('success', 'pending') else 'failure'}", args, state)
        self.assertIn("description=waiting for risk review (risk:approve on a money path)", self.post_status("pending")[1])

    def test_the_job_is_not_named_like_the_status_and_skips_drafts(self):
        import re
        text = Path(self.YML).read_text()
        jobs = re.findall(r"^  ([A-Za-z0-9_-]+):\n", text.split("\njobs:\n")[1], re.M)
        self.assertEqual(jobs, ["gates-eval", "gates-sweep"])  # a job named review-gates would shadow the status
        cond = text.split("  gates-eval:\n    if: >-\n", 1)[1].split("\n    runs-on:", 1)[0]
        self.assertIn("github.event_name == 'workflow_run' && github.event.workflow_run.event == 'pull_request'", cond)
        # a dispatch is honoured only by main's copy: a PR's own YAML cannot judge it that way (2026-11-09)
        self.assertIn("(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main')", cond)
        self.assertNotIn("schedule", cond)
        self.assertIn("github.event.workflow_run.head_repository.full_name == github.repository", cond)
        self.assertIn("github.event_name == 'pull_request' && !github.event.pull_request.draft", cond)
        # ADR 0021: a title or body edit and a label the gate does not read cost no run; the four labels
        # review_gates.py judges, a base change and ci's completion run it; pushes, ready and (re)open run it
        # directly only on a PR into main (2026-10-23).
        self.assertIn("(github.event.action == 'edited' && github.event.changes.base != null)", cond)
        self.assertIn("(github.base_ref == 'main'", cond)
        self.assertIn("workflow_run:\n    workflows: [ci]\n    types: [completed]\n", text)
        self.assertIn("""contains(fromJSON('["risk:approve", "risk:block", "qa:block", "release"]'), """
                      "github.event.label.name)", cond)
        gate = (Path(self.YML).resolve().parents[2] / "ops/review_gates.py").read_text()
        for label in ("risk:approve", "risk:block", "qa:block", "release"):
            self.assertIn(f"`{label}`", gate)
        perms = text.split("\npermissions:")[1].split("\njobs:")[0]
        self.assertIn("statuses: write", perms)
        self.assertIn("checks: read", perms)
        self.assertIn("if: ${{ !cancelled() && steps.pr.outputs.skip != 'true' }}", text)  # a cancelled run posts nothing
        # On the job, not the workflow (risk review of #1123): a run whose job is skipped cancels nothing.
        self.assertNotIn("\nconcurrency:", text)
        self.assertIn("    concurrency:\n      group: gates-${{ github.event.pull_request.number || github.event.workflow_run.pull_requests[0].number || inputs.pr || github.event.workflow_run.head_sha }}\n"
                      "      cancel-in-progress: true\n", text.split("  gates-eval:\n", 1)[1])
        for t in ("labeled", "unlabeled", "ready_for_review", "synchronize"):
            self.assertIn(t, text.split("types: [")[1].split("]")[0])

    def test_only_the_base_commit_is_checked_out_read_only(self):
        text = Path(self.YML).read_text()
        evaluate = workflow_jobs(text)["gates-eval"]
        self.assertEqual(evaluate.count("uses: actions/checkout"), 1)
        self.assertIn("ref: ${{ steps.pr.outputs.base }}", evaluate)
        self.assertIn("PR_BASE: ${{ github.event.pull_request.base.sha }}", text)
        self.assertNotIn("pull_request.head.ref", text)
        self.assertEqual(text.count("persist-credentials: false"), text.count("uses: actions/checkout"))
        perms = text.split("\npermissions:")[1].split("\njobs:")[0]
        self.assertEqual([l.strip() for l in perms.splitlines() if "write" in l], ["statuses: write"])

    def test_the_sweep_runs_mains_script_hourly_on_the_hosted_runner(self):
        # 2026-11-09: the backstop for a ci-completion run that never posts. On GitHub's ARM runner since #3478: a
        # schedule must run while the PC is off, and its dispatch right never runs beside PR code; hourly, so at most
        # 720 billed minutes a month (ADR 0021). It checks out main's ops/ (a schedule's ref), never a PR, and its one
        # write permission is the dispatch.
        import re
        text = Path(self.YML).read_text()
        self.assertIn('  schedule:\n    - cron: "4 * * * *"', text)
        self.assertIn("  workflow_dispatch:\n    inputs:\n      pr:\n", text)
        sweep = workflow_jobs(text)["gates-sweep"]
        self.assertIn("if: ${{ github.event_name == 'schedule' }}", sweep)
        self.assertEqual(re.findall(r"^    runs-on: (.+)$", sweep, re.M), ["ubuntu-24.04-arm"])
        self.assertNotIn("ref:", sweep)
        self.assertIn("run: python3 -I ops/github/gate_sweep.py", sweep)
        perms = sweep.split("    permissions:\n", 1)[1].split("\n    concurrency:", 1)[0]
        self.assertEqual([l.strip() for l in perms.splitlines() if "write" in l], ["actions: write"])
        self.assertNotIn("statuses: write", sweep)


    def test_the_rulesets_and_release_require_the_status_name(self):
        root = Path(self.YML).resolve().parents[2]
        self.assertIn('{"context": "review-gates", "integration_id": $ACTIONS}',
                      (root / "ops/github/rulesets.sh").read_text())
        required = ("ci", "suites", "service", "ops", "docker", "review-gates")
        self.assertIn(f'REQUIRED_CHECKS="{" ".join(required)}"', (root / "ops/release.sh").read_text())
        rulesets = (root / "ops/github/rulesets.sh").read_text()
        for name in required:
            self.assertIn(f'{{"context": "{name}", "integration_id": $ACTIONS}}', rulesets, name)
        # every required job name is a job of ci.yml (a renamed job would block every merge). `changes` is not
        # required by name: it is a helper that decides what a feature PR needs, never itself a status the
        # rulesets or release.sh wait on (a push or the release PR never even runs it; see ci.yml).
        self.assertEqual((set(CiWorkflow().jobs()) - {"changes"}) | {"review-gates"}, set(required))


class GateSweep(unittest.TestCase):
    """ops/github/gate_sweep.py picks the ready PRs whose ci finished long enough ago and whose review-gates still waits."""

    NOW = datetime.datetime(2026, 11, 9, 16, 40, tzinfo=datetime.timezone.utc)

    def pr(self, n, minutes_ago=20, gate=None, draft=False, same_repo=True):
        return {"number": n, "draft": draft, "same_repo": same_repo, "gate": gate,
                "ci_completed_at": None if minutes_ago is None else self.NOW - datetime.timedelta(minutes=minutes_ago)}

    def test_picks_missing_or_waiting_statuses_after_ci_finished(self):
        waiting = {"state": "pending", "description": "waiting for ci: the gate runs again when it completes"}
        legacy = {"state": "failure", "description": "ci has not started on this head: re-run gates once it has"}
        prs = [self.pr(1),                                          # #2035: ci done, no status at all
               self.pr(2, gate=waiting),                            # #2026: the draft's ci run judged it early
               self.pr(3, gate=legacy),                             # main's copy before this change
               self.pr(4, gate={"state": "success", "description": "gates pass"}),
               self.pr(5, gate={"state": "pending", "description": "waiting for risk review (risk:approve on a money path)"}),
               self.pr(6, gate={"state": "failure", "description": "gate failed: see the gates-eval run"}),
               self.pr(7, minutes_ago=3),                           # the ci-completion run still has time
               self.pr(8, minutes_ago=None),                        # ci not finished: its completion run follows
               self.pr(9, draft=True),
               self.pr(10, same_repo=False)]
        self.assertEqual(gate_sweep.stale(prs, self.NOW), [1, 2, 3])

    def test_dispatches_at_most_a_few_per_sweep(self):
        self.assertEqual(len(gate_sweep.stale([self.pr(n) for n in range(40)], self.NOW)), gate_sweep.MAX_DISPATCH)

    def test_main_dispatches_on_main_and_dry_run_dispatches_nothing(self):
        calls = []
        with mock.patch.object(gate_sweep, "collect", return_value=[self.pr(12)]), \
                mock.patch.object(gate_sweep, "_gh", side_effect=lambda *a: calls.append(a) or ""), \
                mock.patch.object(gate_sweep, "_now", return_value=self.NOW):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(gate_sweep.main(["--repo", "o/r", "--dry-run"]), 0)
                self.assertEqual(calls, [])
                self.assertEqual(gate_sweep.main(["--repo", "o/r"]), 0)
        self.assertIn("#12", out.getvalue())
        self.assertEqual(calls, [("workflow", "run", "gates.yml", "--repo", "o/r", "--ref", "main", "-f", "pr=12")])


class MergedAfterVerdictFetch(unittest.TestCase):
    """QA fourth review of #21 at 37979d8: fetch() wires merged_money_changes into the file list per verdict kind."""

    def fetch_with(self, head_text, commits, comments):
        orig = (g._gh, g._paged, g._file_at)
        g._gh = lambda *a: {"base": {"ref": "develop", "sha": "b" * 40}, "head": {"ref": "x", "sha": "h" * 40},
                            "labels": []}
        pages = {"files": [{"filename": "lab/trading/live.py", "status": "modified", "patch": "+x"},
                           {"filename": FRAGMENT, "status": "added"}],
                 "commits": commits, "comments": [{"user": {"type": "User"}, "body": c} for c in comments]}
        g._paged = lambda path: pages["files" if "/files" in path else "commits" if "/commits" in path else "comments"]
        texts = {"a": "reviewed", "b": "develop", "h": head_text}
        g._file_at = lambda repo, path, ref: texts[ref[0]]
        try:
            return g.fetch("o/r", 1)[1]
        finally:
            g._gh, g._paged, g._file_at = orig

    def api_commit(self, sha, parents):
        return {"sha": sha * 40, "parents": [{"sha": p * 40} for p in parents], "commit": {"message": "m" + TRAILER},
                "author": {"login": "u"}}

    def test_a_merge_after_the_verdict_that_rewrites_a_money_file_makes_risk_stale(self):
        commits = [self.api_commit("a", ["p"]), self.api_commit("m", ["a", "d"])]
        verdicts = [verdict("QA PASS aaaaaaa"), verdict("RISK APPROVE aaaaaaa")]
        files = self.fetch_with("resolved by hand", commits, verdicts)
        self.assertNotIn(f"lab/trading/live.py {g.MERGED_AFTER} QA verdict)", files)   # QA is not a gate any more
        self.assertIn(f"lab/trading/live.py {g.MERGED_AFTER} RISK verdict)", files)
        fail, _ = g.evaluate(pr(["qa:pass", "risk:approve"]), files,
                             [{"sha": c["sha"], "parents": [x["sha"] for x in c["parents"]],
                               "message": c["commit"]["message"]} for c in commits], verdicts)
        self.assertEqual(len(fail), 1, fail)
        self.assertEqual(g.outcome(fail), "pending")
        # the head equal to develop's version: nothing marked
        self.assertFalse([f for f in self.fetch_with("develop", commits, verdicts) if g.MERGED_AFTER in f])
        # the reviewed version while develop's side of the merge is unknown may be a 'keep ours' (#113): marked
        self.assertIn(f"lab/trading/live.py {g.MERGED_AFTER} RISK verdict)", self.fetch_with("reviewed", commits, verdicts))

    def test_no_verdict_or_no_merge_after_it_marks_nothing(self):
        self.assertFalse([f for f in self.fetch_with("x", [self.api_commit("a", ["p"]), self.api_commit("m", ["a", "d"])],
                                                     []) if g.MERGED_AFTER in f])
        self.assertFalse([f for f in self.fetch_with("x", [self.api_commit("a", ["p"])], [verdict("QA PASS aaaaaaa")])
                          if g.MERGED_AFTER in f])


class DevelopMergeKeepsVerdict(unittest.TestCase):
    """#78: a verdict stays current across a develop merge that only combines the reviewed change with develop's own
    (reviewed) changes. Re-staling on every develop merge caused most of the review rework."""

    BASE = "".join(f"line {i}\n" for i in range(1, 21))
    PR = BASE.replace("line 2\n", "line 2 (the PR's reviewed change)\n")
    DEV = BASE.replace("line 18\n", "line 18 (develop's reviewed change)\n")
    BOTH = PR.replace("line 18\n", "line 18 (develop's reviewed change)\n")

    # commits: v (verdict) -> m (merge of develop commit d) ; merge base of v and d is b
    V = {"sha": "v" * 40, "parents": ["b" * 40], "message": "Work" + TRAILER}
    M = {"sha": "m" * 40, "parents": ["v" * 40, "d" * 40], "message": "Merge develop"}

    def changes(self, head_text, side=("d" * 40, "b" * 40), base_text=None):
        texts = {"v": self.PR, "b": self.BASE, "d": self.DEV, "t": base_text or self.DEV + "tip\n", "h": head_text}
        at = lambda path, ref: texts.get(ref[0])  # noqa: E731
        return g.merged_money_changes("vvvvvvv", [self.V, self.M], ["lab/trading/live.py"], at, "t" * 40, "h" * 40,
                                      (lambda: side) if side is not ... else None)

    def test_three_way(self):
        self.assertEqual(g.three_way(self.PR, self.BASE, self.DEV), self.BOTH)
        conflict = self.BASE.replace("line 2\n", "line 2 (develop)\n")
        self.assertIsNone(g.three_way(self.PR, self.BASE, conflict))
        self.assertIsNone(g.three_way(None, self.BASE, self.DEV))
        self.assertEqual(g.three_way(self.PR, self.BASE, self.BASE), self.PR)

    def test_a_clean_combination_with_develop_keeps_the_verdict(self):
        self.assertEqual(self.changes(self.BOTH), [])
        self.assertEqual(self.changes(self.DEV + "tip\n"), [])          # develop's version: the PR dropped the file
        # develop did not touch the file: the reviewed version is the clean combination
        self.assertEqual(self.changes(self.PR, side=("b" * 40, "b" * 40)), [])

    def test_a_file_the_pr_adds_stays_current_across_a_develop_merge(self):
        # #618: lab/strategies/breakout.py is new in the PR; develop and the merge base never had it
        texts = {"v": self.PR, "t": None, "h": self.PR}
        at = lambda path, ref: texts.get(ref[0])  # noqa: E731
        merged = lambda head: g.merged_money_changes(  # noqa: E731
            "vvvvvvv", [self.V, self.M], ["lab/new.py"], lambda p, r: {**texts, "h": head}.get(r[0]),
            "t" * 40, "h" * 40, lambda: ("d" * 40, "b" * 40))
        self.assertEqual(merged(self.PR), [])
        self.assertEqual(merged(self.PR + "an edit inside the merge\n"), ["lab/new.py"])
        self.assertEqual(merged(None), [])            # dropped at the head: develop's version, no longer the PR's change
        # develop added the same path since the merge base: no longer the PR's own file, three-way or stale
        both = {"v": self.PR, "b": None, "d": self.DEV, "t": self.DEV, "h": self.PR}
        self.assertEqual(g.merged_money_changes("vvvvvvv", [self.V, self.M], ["lab/new.py"],
                                                lambda p, r: both.get(r[0]), "t" * 40, "h" * 40,
                                                lambda: ("d" * 40, "b" * 40)), ["lab/new.py"])
        # no develop side established: fail closed as before
        self.assertEqual(g.merged_money_changes("vvvvvvv", [self.V, self.M], ["lab/new.py"], at, "t" * 40, "h" * 40,
                                                lambda: None), ["lab/new.py"])

    def test_keep_ours_that_drops_develops_reviewed_change_is_stale(self):
        # #113: develop changed the file since the merge base; a merge resolved 'keep ours' keeps the reviewed text
        # and silently drops develop's reviewed fix
        self.assertEqual(self.changes(self.PR), ["lab/trading/live.py"])
        # the reviewed version with no develop side established: fail closed
        self.assertEqual(self.changes(self.PR, side=None), ["lab/trading/live.py"])
        self.assertEqual(self.changes(self.PR, side=...), ["lab/trading/live.py"])

    def test_anything_beyond_the_clean_combination_is_stale(self):
        self.assertEqual(self.changes(self.BOTH + "one more line\n"), ["lab/trading/live.py"])   # an edit inside the merge
        self.assertEqual(self.changes(self.BOTH.replace("reviewed change)", "hand-resolved)")), ["lab/trading/live.py"])
        self.assertEqual(self.changes(None), ["lab/trading/live.py"])                               # deleted at the head
        # no develop side established (not on develop, or the API said no): the old strict rule
        self.assertEqual(self.changes(self.BOTH, side=None), ["lab/trading/live.py"])
        self.assertEqual(self.changes(self.BOTH, side=...), ["lab/trading/live.py"])

    def test_a_conflicting_develop_change_is_stale(self):
        dev = self.BASE.replace("line 2\n", "line 2 (develop)\n")
        texts = {"v": self.PR, "b": self.BASE, "d": dev, "t": dev, "h": self.PR.replace("change)", "change + develop)")}
        at = lambda path, ref: texts.get(ref[0])  # noqa: E731
        self.assertEqual(g.merged_money_changes("vvvvvvv", [self.V, self.M], ["lab/trading/live.py"], at, "t" * 40, "h" * 40,
                                                lambda: ("d" * 40, "b" * 40)), ["lab/trading/live.py"])

    def test_the_develop_side_is_only_read_when_needed(self):
        calls = []
        texts = {"v": self.PR, "t": self.DEV, "h": self.DEV}                # the head is develop's version
        g.merged_money_changes("vvvvvvv", [self.V, self.M], ["lab/trading/live.py"], lambda p, r: texts.get(r[0]),
                               "t" * 40, "h" * 40, lambda: calls.append(1))
        self.assertEqual(calls, [])

    def test_last_merged_base_is_the_newest_merge_after_the_verdict(self):
        t = {**commit("t"), "parents": ["m" * 40]}                     # a tests-only commit after the merge
        m2 = {"sha": "n" * 40, "parents": ["t" * 40, "e" * 40], "message": "Merge develop again"}
        self.assertEqual(g.last_merged_base("vvvvvvv", [self.V, self.M], "m" * 40), "d" * 40)
        self.assertEqual(g.last_merged_base("vvvvvvv", [self.V, self.M, t, m2], "n" * 40), "e" * 40)
        self.assertEqual(g.last_merged_base("vvvvvvv", [self.V, self.M, t], "t" * 40), "d" * 40)
        self.assertIsNone(g.last_merged_base("vvvvvvv", [self.V], "v" * 40))

    def test_base_side_needs_the_merged_commit_on_the_base(self):
        answers = {}

        def gh(*args):
            path = args[-1]
            return answers.get(path.split("/compare/")[1])

        orig = g._gh
        g._gh = gh
        try:
            for status, want in (("ahead", ("d" * 40, "b" * 40)), ("identical", ("d" * 40, "b" * 40)),
                                 ("diverged", None), ("behind", None), (None, None)):
                answers.clear()
                answers[f"{'d' * 40}...{'t' * 40}"] = {"status": status} if status else None
                answers[f"{'d' * 40}...{'v' * 40}"] = {"merge_base_commit": {"sha": "b" * 40}}
                self.assertEqual(g.base_side("o/r", "vvvvvvv", [self.V, self.M], "t" * 40, "m" * 40), want, status)
            answers[f"{'d' * 40}...{'t' * 40}"] = {"status": "ahead"}
            answers[f"{'d' * 40}...{'v' * 40}"] = {}
            self.assertIsNone(g.base_side("o/r", "vvvvvvv", [self.V, self.M], "t" * 40, "m" * 40))
        finally:
            g._gh = orig

    def test_fetch_keeps_both_verdicts_across_a_clean_develop_merge(self):
        api = lambda sha, parents: {"sha": sha * 40, "parents": [{"sha": p * 40} for p in parents],  # noqa: E731
                                    "commit": {"message": "m" + TRAILER}, "author": {"login": "u"}}
        pages = {"files": [{"filename": "lab/trading/live.py", "status": "modified", "patch": "+x"},
                           {"filename": FRAGMENT, "status": "added"}],
                 "commits": [api("a", ["b"]), api("c", ["a", "d"])],
                 "comments": [{"user": {"type": "User"}, "body": c}
                              for c in (verdict("QA PASS aaaaaaa"), verdict("RISK APPROVE aaaaaaa"))]}

        def gh(*args):
            path = args[-1]
            if "/compare/" in path:
                return {"status": "ahead"} if path.endswith("e" * 40) else {"merge_base_commit": {"sha": "b" * 40}}
            return {"base": {"ref": "develop", "sha": "e" * 40}, "head": {"ref": "x", "sha": "c" * 40}, "labels": []}

        for head, stale in ((self.BOTH, False), (self.BOTH + "extra\n", True)):
            texts = {"a": self.PR, "b": self.BASE, "d": self.DEV, "e": self.DEV, "c": head}
            orig = (g._gh, g._paged, g._file_at)
            g._gh, g._file_at = gh, (lambda repo, path, ref: texts[ref[0]] if path == "lab/trading/live.py" else "")
            g._paged = lambda path: pages["files" if "/files" in path else "commits" if "/commits" in path
                                          else "comments"]
            try:
                p, files, commits, comments = g.fetch("o/r", 1)
            finally:
                g._gh, g._paged, g._file_at = orig
            fail, _ = g.evaluate({**p, "labels": ["risk:approve"]}, files, commits, comments)
            self.assertEqual(bool(fail), stale, (head[-30:], fail))
            if stale:
                self.assertEqual(len(fail), 1, fail)   # risk only: QA is not a gate


class DevelopMergeRiskScope(unittest.TestCase):
    """The develop-merge check covers the money-path files the RISK verdict reviewed. The QA every-file scope of #78
    went with the QA gate (2026-09-26): an edit slipped into a display file during a merge no longer stales a verdict."""

    T = DevelopMergeKeepsVerdict

    def run_fetch(self, brief_head):
        api = lambda sha, parents: {"sha": sha * 40, "parents": [{"sha": p * 40} for p in parents],  # noqa: E731
                                    "commit": {"message": "m" + TRAILER}, "author": {"login": "u"}}
        pages = {"files": [{"filename": "lab/trading/live.py", "status": "modified", "patch": "+x"},
                           {"filename": "lab/desk/brief.py", "status": "modified", "patch": "+x"},
                           {"filename": FRAGMENT, "status": "added"}],
                 "commits": [api("a", ["b"]), api("c", ["a", "d"])],
                 "comments": [{"user": {"type": "User"}, "body": c}
                              for c in (verdict("QA PASS aaaaaaa"), verdict("RISK APPROVE aaaaaaa"))]}

        def gh(*args):
            path = args[-1]
            if "/compare/" in path:
                return {"status": "ahead"} if path.endswith("e" * 40) else {"merge_base_commit": {"sha": "b" * 40}}
            return {"base": {"ref": "develop", "sha": "e" * 40}, "head": {"ref": "x", "sha": "c" * 40}, "labels": []}

        brief = {"a": "brief reviewed\n", "b": "brief\n", "d": "brief\n", "e": "brief\n", "c": brief_head}
        live = {"a": self.T.PR, "b": self.T.BASE, "d": self.T.DEV, "e": self.T.DEV, "c": self.T.BOTH}

        def file_at(repo, path, ref):
            return {"lab/trading/live.py": live, "lab/desk/brief.py": brief}.get(path, {}).get(ref[0], "")

        orig = (g._gh, g._paged, g._file_at)
        g._gh, g._file_at = gh, file_at
        g._paged = lambda path: pages["files" if "/files" in path else "commits" if "/commits" in path else "comments"]
        try:
            p, files, commits, comments = g.fetch("o/r", 1)
        finally:
            g._gh, g._paged, g._file_at = orig
        return g.evaluate({**p, "labels": ["risk:approve"]}, files, commits, comments)[0]

    def test_an_edit_slipped_into_a_non_money_file_keeps_risk(self):
        self.assertEqual(self.run_fetch("brief reviewed\nand a line nobody reviewed\n"), [])

    def test_the_reviewed_version_of_a_non_money_file_keeps_risk(self):
        self.assertEqual(self.run_fetch("brief reviewed\n"), [])



class MoneyPathsGithub(unittest.TestCase):
    def test_workflows_need_risk_the_rest_of_github_is_notify_only(self):
        # Owner decision 2026-10-24: the test pipeline is a money path again (reversing 2026-10-07); the GCP runner
        # image (ops/ci-runner/*) left with its pools (#3502), so its files are on neither list.
        money = [".github/workflows/gates.yml", ".github/workflows/alerts.yml"]
        self.assertEqual(g.money_files(money), money)
        self.assertEqual(g.notify_files(money), [])
        files = [".github/ISSUE_TEMPLATE/bug.yml", ".github/pull_request_template.md", ".github/CODEOWNERS",
                 ".dockerignore"]
        self.assertEqual(g.money_files(files), [])
        self.assertEqual(g.notify_files(files), files)
        self.assertEqual(g.money_files(["ops/tests/test_ci_runner.py", "ops/ci-runner/entrypoint.sh",
                                        "terraform/modules/ci_runner_pool/main.tf"]), [])
        self.assertEqual(g.notify_files(["docs/github.md", "ops/github/labels.sh", "x/.github/y"]), [])
        self.assertEqual(g.notify_files(["ops/changelog.py", "ops/github/review_target.py", "changelog.d/x.md"]),
                         ["ops/changelog.py"])


class NarrowedMoneyPaths(unittest.TestCase):
    """Plan step 12 (2026-11-22, simplification 9b): MONEY_PATHS keeps what can order, size, stop or set a verdict, or
    holds a secret, a Google identity or deploy rights; NOT_MONEY's files get a risk notice instead."""

    ROOT = Path(__file__).resolve().parents[2]
    MOVED = [".github/workflows/image-build.yml", ".github/workflows/issues.yml", "terraform/README.md",
             "terraform/global/README.md", "terraform/envs/prod/README.md",
             "terraform/global/budget.tf"]
    # Kept on purpose: a secret, an identity, deploy rights or the self-hosted runners.
    KEPT = ["terraform/global/iam.tf",
            "terraform/global/monitoring.tf", "terraform/production.tfvars", "terraform/prod_vm.tf",
            ".github/workflows/new.yml"]
    ADDED = ["terraform/deploy.tf"]

    def workflows(self):
        return sorted(p.relative_to(self.ROOT).as_posix() for p in (self.ROOT / ".github" / "workflows").glob("*.y*ml"))

    def test_a_moved_path_gets_a_notice_not_a_wait(self):
        for path in self.MOVED:
            self.assertEqual(g.money_files([path]), [], path)
            fail, notes = g.evaluate(pr(), [path], [commit("a")], [])
            self.assertEqual(fail, [], path)
            self.assertIn(f"risk notice: {path} (no verdict required)", notes)
            self.assertEqual(g.outcome(fail), "success", path)

    def test_kept_and_added_paths_still_wait_for_risk(self):
        kept = [w for w in self.workflows() if w not in g.NOT_MONEY] + self.KEPT + self.ADDED
        for path in kept:
            fail, _ = g.evaluate(pr(), [path], [commit("a")], [])
            self.assertEqual(fail, [g.WAITING + f"needs `risk:approve` (money paths: {path})"], path)

    def test_every_kept_workflow_holds_rights_and_the_moved_ones_none(self):
        # The reason each workflow stays is in its own text; a moved one shows none today.
        for path in self.workflows():
            text = (self.ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(g.workflow_holds_rights(path, text), path not in g.NOT_MONEY, path)

    def test_a_moved_workflow_that_gains_rights_is_a_money_path_again(self):
        base = (self.ROOT / ".github/workflows/issues.yml").read_text(encoding="utf-8")
        name = ".github/workflows/issues.yml"
        gains = ["      - run: echo ${{ secrets.X }}\n", "  contents: write\n", "  id-token: write\n",
                 "    runs-on: ${{ vars.CI_RUNS_ON || 'ubuntu-24.04-arm' }}\n", "    runs-on: [self-hosted, gcp]\n",
                 "    environment: production\n", "on: pull_request_target\n", "permissions: write-all\n",
                 "    uses: ./.github/workflows/deploy.yml\n", "    secrets: inherit\n",
                 # The RISK BLOCK on #3253: each of these passed the first line regex.
                 "      - run: echo ${{ secrets['GH_PAT'] }}\n", "      - run: echo '${{ toJSON(secrets) }}'\n",
                 "permissions: {contents: write}\n", "permissions: {pull-requests: write}\n",
                 "  'contents': write\n", "  \"contents\": write\n",
                 "    uses: example-owner/polymarket-research-desk/.github/workflows/deploy.yml@main\n",
                 "on: workflow_run\n", "on: [workflow_run]\n", "on: workflow_call\n",
                 # Fail closed on the rest: a ` #` inside a quoted string is text, not a comment; a YAML escape or
                 # tag could spell a right; an unpinned or local action; another workflow's concurrency group.
                 "  x: 'a #b', contents: write\n", '    "runs\\x2don": [self-hosted]\n', "  ? !!binary eA==\n",
                 "      - uses: actions/checkout@v4\n", "      - uses: ./.github/actions/x\n",
                 "      - uses: docker://alpine:3\n", "  group: deploy-production\n", "concurrency: deploy\n",
                 "    runs-on: ${{ matrix.os }}\n", "    runs-on: ubuntu-24.04 # ok\n    runs-on: [ubuntu-24.04]\n",
                 # The RISK BLOCK on #3282: a backslash ending a line inside a double-quoted scalar joins it to the
                 # next (`"wri\` + `te"` loads as `write`); an explicit `? key` line spells a key across lines.
                 '  contents: "wri\\\n    te"\n', '  contents: "a\n    wri\\\n    te"\n',
                 '    ? "runs-\\\n      on"\n    : self-hosted\n', "    ? runs-on\n    : [self-hosted]\n"]
        for line in gains:
            got = g.workflow_rights([{"filename": name, "status": "modified"}], {name: base + line}.get)
            self.assertEqual(len(got), 1, line)
            self.assertEqual(g.money_files(got), got, line)
            fail, _ = g.evaluate(pr(), [name] + got, [commit("a")], [])
            self.assertTrue(fail and fail[0].startswith(g.WAITING), (line, fail))
        for line in ("    # never the self-hosted runner; no permissions: write here\n", "  issues: write\n",
                     "    runs-on: ubuntu-24.04\n", "    runs-on: ubuntu-24.04-arm   # GitHub's ARM runner\n",
                     "      - uses: actions/setup-python@" + "a" * 40 + " # v6\n"):
            self.assertEqual(g.workflow_rights([{"filename": name}], {name: base + line}.get), [], line)
        self.assertEqual(len(g.workflow_rights([{"filename": name}], {}.get)), 1)   # unreadable: counts
        self.assertEqual(g.workflow_rights([{"filename": name, "status": "removed"}], {}.get), [])
        # Only NOT_MONEY workflows are probed: the others are money by their path alone.
        self.assertEqual(g.workflow_rights([{"filename": ".github/workflows/ci.yml"}], {}.get), [])

    def test_a_line_joining_backslash_is_text_only_in_shell(self):
        # image-build.yml's `docker run ... \` sits in a `run: |` block with no quote: shell, not YAML.
        name = ".github/workflows/image-build.yml"
        text = (self.ROOT / name).read_text(encoding="utf-8")
        self.assertIn("\\\n", text)
        self.assertFalse(g.workflow_holds_rights(name, text))
        self.assertTrue(g.workflow_holds_rights(name, text + '      - run: |\n          echo "a \\\n'))

    def test_a_moved_workflow_without_a_top_level_permissions_block_counts(self):
        # Without one the repository's default token decides the workflow's rights.
        name = ".github/workflows/issues.yml"
        text = (self.ROOT / name).read_text(encoding="utf-8")
        self.assertFalse(g.workflow_holds_rights(name, text))
        bare = text.replace("permissions:\n  contents: read\n  issues: write\n", "")
        self.assertNotEqual(bare, text)
        self.assertTrue(g.workflow_holds_rights(name, bare))

    def test_a_secret_named_even_in_a_comment_counts(self):
        # Fails closed: a secret, an identity or a base-context trigger counts wherever its word stands.
        name = ".github/workflows/issues.yml"
        self.assertTrue(g.workflow_holds_rights(name, "# uses secrets.X\non: pull_request\n"))

    def fetch_moved_workflow(self, head_text, head_sha="c" * 40):
        """fetch() of a PR that changes issues.yml (a NOT_MONEY workflow), with gh stubbed: no network."""
        orig = (g._gh, g._paged, g._file_at)
        name = ".github/workflows/issues.yml"
        reads = []
        g._gh = lambda *args: {"base": {"ref": "develop", "sha": "e" * 40},
                               "head": {"ref": "devops/x", "sha": head_sha}, "labels": []}
        g._paged = lambda path: ([{"filename": name, "status": "modified", "patch": "+x"}] if "/files" in path
                                 else [{"sha": "a" * 40, "parents": [{"sha": "e" * 40}],
                                        "commit": {"message": "Work" + TRAILER}, "author": {"login": "u"}}]
                                 if "/commits" in path else [])
        g._file_at = lambda repo, path, ref: reads.append((path, ref)) or {"c": head_text}.get(ref[0])
        try:
            return g.evaluate(*g.fetch("o/r", 1)), reads
        finally:
            g._gh, g._paged, g._file_at = orig

    def test_fetch_reads_a_moved_workflow_at_the_head(self):
        # The RISK BLOCK on #3253: fetch read head_sha before assigning it (NameError on every such PR).
        base = (self.ROOT / ".github/workflows/issues.yml").read_text(encoding="utf-8")
        (fail, notes), reads = self.fetch_moved_workflow(base)
        self.assertIn((".github/workflows/issues.yml", "c" * 40), reads)
        self.assertEqual(fail, [])
        self.assertIn("risk notice: .github/workflows/issues.yml (no verdict required)", notes)
        (fail, _), _ = self.fetch_moved_workflow(base + "      - run: echo ${{ secrets['GH_PAT'] }}\n")
        self.assertTrue(fail and fail[0].startswith(g.WAITING), fail)
        (fail, _), _ = self.fetch_moved_workflow(base, head_sha=None)    # no head to read: counts as money
        self.assertTrue(fail and fail[0].startswith(g.WAITING), fail)

    def test_a_qa_verdict_is_signed_reviewer(self):
        # The qa-engineer role retired (step 8); ops/verdict.sh signs QA verdicts `Role: reviewer`.
        self.assertEqual(g.marked_verdict("ok\n\nVerdict: QA PASS aaaaaaa\nRole: reviewer"), ("QA", "PASS", "aaaaaaa"))
        self.assertIsNone(g.marked_verdict("ok\n\nVerdict: QA PASS aaaaaaa\nRole: qa-engineer"))
        script = (self.ROOT / "ops" / "verdict.sh").read_text(encoding="utf-8")
        self.assertIn("qa/pass) good=qa:pass; bad=qa:block; role=reviewer;;", script)
        self.assertNotIn("qa-engineer", script)


# ci.yml's jobs: the ruleset's required checks are these names (ops/github/rulesets.sh, ops/release.sh).
CI_JOBS = ("changes", "suites", "service", "ops", "docker", "ci")


def workflow_jobs(text):
    """{job id: its text} of a workflow."""
    body = text[text.index("\njobs:\n"):]
    starts = [(m.group(1), m.start()) for m in re.finditer(r"^  ([A-Za-z0-9_-]+):\n", body, re.M)]
    return {name: body[s:(starts[i + 1][1] if i + 1 < len(starts) else len(body))]
            for i, (name, s) in enumerate(starts)}


def check_run_name_problems(text):
    """The rulesets and ops/release.sh require ci.yml's check runs by name (CI_JOBS). A check run
    carries its job's id unless the job sets `name:`, a matrix (which suffixes it) or calls a reusable workflow
    (`uses:`, which names it `<job> / <called job>`), so ci.yml's jobs must be exactly those ids, the aggregate job (the
    one that needs every other job) must be `ci`, and every job must run on its own runner (`runs-on:`) with none of
    the three. What breaks that, or nothing."""
    jobs, problems = workflow_jobs(text), []
    if set(jobs) != set(CI_JOBS):
        problems.append(f"jobs {sorted(jobs)} are not the proof's {sorted(CI_JOBS)}")
    aggregate = []
    for name, job in jobs.items():
        needs = re.search(r"^    needs: \[([^\]]*)\]$", job, re.M)
        if needs and {n.strip() for n in needs.group(1).split(",")} == set(jobs) - {name}:
            aggregate.append(name)
        keys = re.findall(r"^    ([A-Za-z0-9_-]+):", job, re.M)
        problems += [f"job {name} sets {key}:" for key in keys if key in ("name", "strategy", "uses")]
        if "runs-on" not in keys:
            problems.append(f"job {name} has no runs-on:")
    if aggregate != ["ci"]:
        problems.append(f"the aggregate job is {aggregate}, not ci")
    return problems


class CiWorkflow(unittest.TestCase):
    """#40, #78: the required `ci` check runs every suite once and builds the production image (same Dockerfile and
    .dockerignore as Cloud Build), which runs no suites itself."""

    BACK_MERGE = ("github.event_name == 'pull_request' && github.head_ref == 'main' && github.base_ref == 'develop' "
                  "&& github.event.pull_request.head.repo.full_name == github.repository")
    DRAFT = "github.event_name == 'pull_request' && github.event.pull_request.draft"

    YML = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"

    def run_block(self, step):
        """The bash of a `changes` step, dedented as the runner gets it."""
        changes = self.jobs()["changes"]
        body = changes[changes.index(f"- name: {step}\n"):]
        m = re.search(r"\n(\s+)run: \|\n((?:\1  .*\n|\s*\n)+)", body)
        return "\n".join(line[len(m.group(1)) + 2:] for line in m.group(2).splitlines())

    def test_the_required_checks_match_ci_yml_check_run_names(self):
        # Renaming the aggregate `ci` job, or giving a job a `name:`, a matrix or a reusable workflow, would rename a
        # required check run, and no PR could merge; this fails instead.
        text = self.YML.read_text()
        self.assertEqual(check_run_name_problems(text), [])
        broken = [("the aggregate job renamed", text.replace("\n  ci:\n", "\n  required:\n")),
                  ("a new job", text + "\n  lint:\n    runs-on: ubuntu-latest\n"),
                  ("a matrix", text.replace("\n  ops:\n", "\n  ops:\n    strategy:\n      matrix:\n        py: [a, b]\n")),
                  ("ci needs less", text.replace("needs: [changes, suites, service, ops, docker]",
                                                 "needs: [changes, suites, service, ops]"))]
        broken += [(f"{job} named", text.replace(f"\n  {job}:\n", f"\n  {job}:\n    name: {job.title()}\n"))
                   for job in CI_JOBS]
        broken.append(("ci named ci", text.replace("\n  ci:\n", "\n  ci:\n    name: ci\n")))
        # A job that calls a reusable workflow names its check runs `<job> / <called job>` (#476 review).
        docker, ops = workflow_jobs(text)["docker"], workflow_jobs(text)["ops"]
        broken += [("docker a reusable workflow",
                    text.replace(docker, "  docker:\n    needs: changes\n    uses: ./.github/workflows/docker.yml\n")),
                   ("ops calls a workflow too", text.replace("\n  ops:\n", "\n  ops:\n    uses: ./.github/x.yml\n")),
                   ("ops without runs-on",  # ARM runner since #874, the self-hosted runner first since ADR 0021
                    text.replace(ops, ops.replace("    runs-on: " + RUNNER + "\n", "")))]
        for label, variant in broken:
            with self.subTest(label):
                self.assertNotEqual(variant, text)
                self.assertNotEqual(check_run_name_problems(variant), [])

    def test_every_ci_job_runs_on_the_pc(self):
        # #3478 (owner, 2026-11-24: "move things more locally, especially CI/CD"): every ci job, the release path too,
        # runs on the owner's PC, which nobody bills by the minute; no fallback to GCP or to GitHub's billed runners
        # (GitHub-hosted minutes outran the $50 cap once releases shipped when ready, ADR 0024 note, 2026-10-23).
        jobs = self.jobs()
        runner = {name: re.search(r"^    runs-on: (.+?)(?:   #.*)?$", job, re.M).group(1) for name, job in jobs.items()}
        self.assertEqual(runner, dict.fromkeys(["changes", "suites", "service", "ops", "docker", "ci"], RUNNER))
        # The real Docker build runs on GitHub's ARM runner by hand, or on a ready PR into develop that changes the
        # Dockerfile or .dockerignore (risk review of #1470); never on a push, never on any other PR.
        build = (self.YML.parent / "image-build.yml").read_text()
        self.assertEqual(build.split("\non:\n")[1].split("\n\n")[0],
                         "  pull_request:\n    branches: [develop]\n"
                         "    types: [opened, synchronize, reopened, ready_for_review]\n"
                         "    paths: [Dockerfile, .dockerignore]\n  workflow_dispatch:")
        self.assertIn("if: ${{ !github.event.pull_request.draft }}", build)
        self.assertEqual(re.findall(r"^    runs-on: (.+?)(?:   #.*)?$", build, re.M), ["ubuntu-24.04-arm"])
        # close-linked (issues: write) and gates-eval (statuses: write) never run beside PR code on a self-hosted runner
        # (risk review of #1123): GitHub's ARM runner (#3478).
        runs_on = r"^    runs-on: (.+?)(?:   #.*)?$"
        issues = workflow_jobs((self.YML.parent / "issues.yml").read_text())["close-linked"]
        self.assertEqual(re.findall(runs_on, issues, re.M), ["ubuntu-24.04-arm"])
        self.assertNotIn("CI_RUNS_ON", issues)
        gates = workflow_jobs((self.YML.parent / "gates.yml").read_text())["gates-eval"]
        self.assertEqual(re.findall(runs_on, gates, re.M), ["ubuntu-24.04-arm"])

    def jobs(self):
        return workflow_jobs(self.YML.read_text())

    def test_the_required_ci_job_needs_the_suites_and_the_image_and_runs_when_they_fail(self):
        jobs = self.jobs()
        self.assertEqual(set(jobs), {"changes", "suites", "service", "ops", "docker", "ci"})
        ci = jobs["ci"]
        self.assertIn("needs: [changes, suites, service, ops, docker]", ci)
        # Always runs, even in a cancelled run (risk review of #78): a skipped required check counts as passing, and
        # `!cancelled()` would skip it when the head's whole run is cancelled.
        self.assertIn(f"if: ${{{{ always() && !({self.DRAFT}) }}}}", ci)
        self.assertNotIn("cancelled()", ci.split("steps:")[0])

    def dockerfile_stages(self):
        """{stage name: its lines} of the Dockerfile, in order."""
        stages, name = {}, None
        for line in (self.YML.parents[2] / "Dockerfile").read_text().splitlines():
            if line.startswith("FROM "):
                name = line.split(" AS ")[-1].strip() if " AS " in line else f"#{len(stages)}"
                stages[name] = [line]
            elif name and line.strip() and not line.lstrip().startswith("#"):
                stages[name].append(line)
        return stages

    def test_the_production_image_runs_no_suites(self):
        # #78: the suites run once, in `ci`. The image Cloud Build builds is one stage with no test run in it, so neither
        # a deploy waits for the suites again nor can a test write into what ships (risk review of #78, B1).
        stages = self.dockerfile_stages()
        self.assertEqual(list(stages), ["runtime"])
        runtime = stages["runtime"]
        # #199: pulled through Docker Hub, not public.ecr.aws (which 429'd CI three times), and pinned by digest.
        self.assertTrue(runtime[0].startswith("FROM docker.io/library/python:3.12-slim-bookworm@sha256:"), runtime[0])
        self.assertRegex(runtime[0], r"@sha256:[0-9a-f]{64} AS runtime$")
        self.assertNotIn("public.ecr.aws", runtime[0])
        self.assertFalse([l for l in runtime if "unittest" in l or "node" in l or "tests/" in l or "--from=" in l],
                         runtime)
        self.assertIn("COPY terminal/ ./terminal/", runtime)
        self.assertIn("COPY lab/ ./lab/", runtime)
        # The routines' forecast commits reach main without `ci`: the build still validates those two files.
        self.assertIn("RUN python3 -m lab.predmarkets.forecast_review --check", runtime)
        self.assertEqual(runtime[-1], 'CMD ["python3","terminal/service.py"]')
        self.assertIn('ENTRYPOINT ["/usr/bin/tini","-g","--"]', runtime)
        ignore = (self.YML.parents[2] / ".dockerignore").read_text().split()
        # AGENTS.md, docs/decisions/LEDGER.md and docs/releases/ are read-only data for /api/system's decision journal (lab/desk/journal.py, #162): repo
        # files with no secrets and no tests. ops/jobs/ (the routine jobs the scheduler runs, #1569, and the hourly
        # alerts job it runs in-process, ops/jobs/alerts.py, #454) and ops/review_gates.py (their money-path list) are
        # stdlib code with no secrets; their tests live
        # in ops/tests/test_jobs.py, outside the image. Nothing else outside terminal/ and lab/ ships, except the release notes
        # and the wiki the terminal serves read-only (docs/releases, docs/wiki), with the rendered diagram SVGs its pages
        # embed (GET /diagrams/<name>.svg, #2401): images only, no code and no tests.
        self.assertEqual([l for l in ignore if l.startswith("!")],
                         ["!Dockerfile", "!requirements.lock", "!terminal/**", "!lab/**",
                          "!ops/review_gates.py", "!ops/jobs/**", "!AGENTS.md", "!docs/decisions/LEDGER.md",
                          "!docs/releases/**", "!docs/wiki/**", "!docs/architecture/diagrams/*.svg"])
        self.assertIn("COPY ops/jobs/ ./ops/jobs/", runtime)  # with ops/jobs/alerts.py, the hourly alerts job
        self.assertIn("COPY docs/wiki/ ./docs/wiki/", runtime)  # the wiki the terminal serves (GET /api/wiki), #2053
        self.assertIn("**/.env*", ignore)

    def ci_step(self, env):
        import re
        import subprocess
        m = re.search(r"\n(\s+)run: \|\n((?:\1  .*\n|\s*\n)+)", self.jobs()["ci"])
        block = "\n".join(line[len(m.group(1)) + 2:] for line in m.group(2).splitlines())
        return subprocess.run(["bash", "-c", block], capture_output=True, text=True,
                              env=bash_env({**os.environ, **env}))

    # A plain feature PR where `changes` said every job was needed: the baseline every other scenario varies from.
    NEEDED = {"EVENT": "pull_request", "CHANGES": "success", "EXPECT_CODE": "true", "EXPECT_DOCKER": "true",
              "EXPECT_SERVICE": "true", "EXPECT_OPS": "true"}

    def test_the_ci_step_passes_only_when_all_jobs_succeeded(self):
        names = ("SUITES", "SERVICE", "OPS", "DOCKER")
        all_ok = {n: "success" for n in names}
        r = self.ci_step({"BACK_MERGE": "false", **self.NEEDED, **all_ok})
        self.assertEqual(r.returncode, 0, r.stdout)
        for name in names:
            for bad in ("failure", "skipped", "cancelled", ""):
                r = self.ci_step({"BACK_MERGE": "false", **self.NEEDED, **all_ok, name: bad})
                self.assertEqual(r.returncode, 1, (name, bad, r.stdout))

    def test_only_a_back_merge_from_this_repos_main_skips_the_jobs(self):
        # #78: a back-merge PR's content is main, which passed `ci` on its release PR; its jobs are skipped and `ci`
        # passes, so it auto-merges in seconds. Every other event runs all four jobs (or lets `changes` narrow them).
        jobs = self.jobs()
        self.assertIn(f"if: ${{{{ always() && !({self.BACK_MERGE}) && !({self.DRAFT}) && "
                      f"(needs.changes.result != 'success' || needs.changes.outputs.code != 'false') }}}}\n", jobs["suites"])
        for name in ("service", "ops"):   # #875: their own area flag, on top of the code flag
            self.assertIn(f"if: ${{{{ always() && !({self.BACK_MERGE}) && !({self.DRAFT}) && "
                          f"(needs.changes.result != 'success' || (needs.changes.outputs.code != 'false' && "
                          f"needs.changes.outputs.{name} != 'false')) }}}}\n", jobs[name], name)
        self.assertIn(f"if: ${{{{ always() && !({self.BACK_MERGE}) && !({self.DRAFT}) && "
                      f"(needs.changes.result != 'success' || needs.changes.outputs.docker != 'false') }}}}\n", jobs["docker"])
        self.assertIn(f"BACK_MERGE: ${{{{ {self.BACK_MERGE} }}}}\n", jobs["ci"])
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", self.BACK_MERGE)
        skipped = {n: "skipped" for n in ("SUITES", "SERVICE", "OPS", "DOCKER")}
        r = self.ci_step({"BACK_MERGE": "true", "EVENT": "pull_request", "CHANGES": "skipped", **skipped})
        self.assertEqual(r.returncode, 0, r.stdout)
        # "false", empty or anything else is not a back-merge
        for flag in ("false", "", "True", "1"):
            r = self.ci_step({"BACK_MERGE": flag, **self.NEEDED, **skipped})
            self.assertEqual(r.returncode, 1, flag)

    def test_drafts_run_nothing_and_a_new_push_cancels_the_stale_run(self):
        # 2026-09-26: no CI (and no failure mail) while a PR is still a draft; marking it ready runs it.
        text = self.YML.read_text()
        on = PushRunsWaitForCi().triggers("ci.yml")
        self.assertIn("  pull_request:\n    branches: [develop, main]\n"
                      "    types: [opened, synchronize, reopened, ready_for_review]\n", on)
        jobs = self.jobs()
        for name in ("changes", "suites", "service", "ops", "docker", "ci"):
            self.assertIn(f"!({self.DRAFT})", jobs[name].split("runs-on:")[0], name)
        self.assertIn("concurrency:\n  group: ci-${{ github.event.pull_request.number }}\n"
                      "  cancel-in-progress: true", text)

    def test_push_runs_are_never_grouped_by_branch(self):
        # QA on #128 (D2): a group keyed on github.ref made consecutive pushes to main cancel each other, so
        # the deploy host's Wait for CI skipped the release commit (#128). No workflow that runs on push may group by ref, and none
        # may cancel push runs by a shared group.
        import re
        for path in sorted(self.YML.parent.glob("*.yml")):
            text = path.read_text()
            groups = re.findall(r"^\s*group:\s*(.+)$", text, re.M)
            for g_ in groups:
                self.assertNotIn("github.ref", g_, (path.name, g_))
                self.assertNotIn("head_ref", g_, (path.name, g_))
            if "\n  push:" in text.split("\njobs:")[0]:
                cancels = re.findall(r"cancel-in-progress:\s*(\S+)", text)
                for g_, c in zip(groups, cancels):
                    if c == "true":
                        self.assertIn("github.sha", g_, (path.name, g_))

    def test_the_image_is_checked_from_the_dockerfile_and_built_like_production_by_hand(self):
        # ci's docker job replays the Dockerfile without Docker (ops/github/image_check.py; ops/tests/test_image_check.py).
        docker = self.jobs()["docker"]
        self.assertIn("run: python ops/github/image_check.py\n", docker)
        self.assertNotIn("docker/build-push-action", docker)
        # The manual real build: the repo root as context (its .dockerignore applies), the default target, the cache.
        build = (self.YML.parent / "image-build.yml").read_text()
        self.assertIn("uses: docker/build-push-action@", build)
        self.assertIn("context: .\n", build)
        self.assertIn("file: Dockerfile\n", build)
        self.assertIn("push: false", build)
        self.assertNotIn("target:", build)
        self.assertIn("cache-from: type=gha", build)
        self.assertIn("cache-to: type=gha", build)
        self.assertIn("docker run --rm --network none", build)
        self.assertIn("sys.path.insert(0, '/app/terminal'); import service", build)

    def python_step(self, dockerfile_text, job="suites"):
        """Run a job's "Python version from the Dockerfile" step on a Dockerfile; (rc, GITHUB_OUTPUT)."""
        import re
        import subprocess
        import tempfile
        job = self.jobs()[job]
        step = job[job.index("- name: Python version from the Dockerfile"):]
        m = re.search(r"\n(\s+)run: \|\n((?:\1  .*\n|\s*\n)+)", step)
        block = "\n".join(line[len(m.group(1)) + 2:] for line in m.group(2).splitlines())
        with tempfile.TemporaryDirectory() as d:
            Path(d, "Dockerfile").write_text(dockerfile_text)
            Path(d, "ops").mkdir()
            Path(d, "ops/python_version.sh").write_text((self.YML.parents[2] / "ops/python_version.sh").read_text())
            out = Path(d, "out")
            out.write_text("")
            r = subprocess.run(["bash", "-c", block], cwd=d, capture_output=True, text=True,
                               env=bash_env({**os.environ, "GITHUB_OUTPUT": str(out)}))
            return r.returncode, out.read_text().strip()

    def test_ci_tests_the_python_minor_version_of_the_production_image(self):
        import re
        dockerfile = (self.YML.parents[2] / "Dockerfile").read_text()
        prod = re.search(r"^FROM \S*python:(\d+\.\d+)", dockerfile, re.M).group(1)
        for name in ("suites", "service", "ops", "docker"):
            self.assertEqual(self.python_step(dockerfile, name), (0, f"version={prod}"), name)
            job = self.jobs()[name]
            self.assertIn("python-version: ${{ steps.py.outputs.version }}", job)
            self.assertLess(job.index("id: py"), job.index("actions/setup-python"))
        self.assertEqual(re.findall(r"python-version:.*", self.YML.read_text()),
                         ["python-version: ${{ steps.py.outputs.version }}"] * 4, "a hard-coded version can drift")

    def test_the_version_step_reads_base_image_forms_and_fails_without_one(self):
        for text, want in (("FROM python:3.13\n", "3.13"),
                           ("FROM node:22 AS n\nFROM python:3.11.9-slim AS app\n", "3.11"),
                           ("FROM docker.io/library/python:3.12-slim-bookworm\n", "3.12"),
                           # #199: the production Dockerfile's actual form, digest-pinned against Docker Hub.
                           ("FROM docker.io/library/python:3.12-slim-bookworm@sha256:" + "a" * 64 + " AS runtime\n",
                            "3.12"),
                           ("FROM public.ecr.aws/docker/library/python:3.14-alpine\n", "3.14"),
                           # QA review of #78: the final stage decides, not the first python line
                           ("FROM python:3.11 AS build\nFROM python:3.12-slim\n", "3.12"),
                           ("FROM python:3.12-slim AS base\nFROM base AS test\nRUN x\nFROM base AS runtime\n", "3.12"),
                           ("from --platform=linux/amd64 python:3.13-slim as base\nfrom BASE\n", "3.13"),
                           ("FROM python:3.10 AS old\nFROM python:3.12 AS base\nFROM base AS mid\nFROM mid\n", "3.12")):
            self.assertEqual(self.python_step(text), (0, f"version={want}"), text)
        for text in ("FROM node:22-bookworm-slim\n", "# FROM python:3.12\nFROM debian:12\n",
                     "FROM python:3.12 AS base\nFROM node:22\n", "FROM a AS b\nFROM b AS a\nFROM a\n", ""):
            self.assertEqual(self.python_step(text)[0], 1, text)

    def test_release_sh_reads_the_python_version_with_the_same_expression_as_ci(self):
        # QA review of #78: the readers must not drift apart. There is one copy, ops/python_version.sh, which both ci
        # jobs call; release.sh no longer runs suites, so it no longer reads the version at all.
        release = (self.YML.parents[2] / "ops/release.sh").read_text()
        for name in ("suites", "service", "ops"):
            self.assertIn("bash ops/python_version.sh Dockerfile", self.jobs()[name])
            self.assertNotIn("python:([0-9]", self.jobs()[name])
        self.assertNotIn("python:([0-9]", release)
        self.assertEqual(g.notify_files(["ops/python_version.sh"]), ["ops/python_version.sh"])

    def test_no_ci_checkout_persists_the_token(self):
        # Risk review of #46: nothing in ci.yml needs git auth after the checkout, so the PR's test code (and the
        # Docker build context) must not find the workflow token in .git/config or an includeIf file.
        code = "\n".join(line.split("#")[0] for line in self.YML.read_text().splitlines())
        jobs = self.jobs()
        self.assertEqual(code.count("uses: actions/checkout"), 4)   # `changes` checks out nothing (#1636)
        self.assertNotIn("uses: actions/checkout", jobs["changes"])
        for name in ("suites", "service", "ops", "docker"):
            checkout = jobs[name].split("uses: actions/checkout")[1].split("- ")[0]
            self.assertIn("persist-credentials: false", checkout, name)
        self.assertNotIn("uses: actions/checkout", jobs["ci"])

    def test_every_suite_runs_once_in_ci(self):
        jobs = self.jobs()
        where = {"run: python -m tests.parallel\n": "suites", "unittest tests.terminal.test_service": "service",
                 "node --test terminal/static/*-test.mjs": "suites", "node --check": "suites",
                 "run: python -m tests.parallel --start ops": "ops"}
        for step, job in where.items():
            self.assertEqual([n for n in jobs if step in jobs[n]], [job], step)
        # ...and nowhere else: not in the image, not in release.sh.
        root = self.YML.parents[2]
        for path in ("Dockerfile", "ops/release.sh"):
            text = (root / path).read_text()
            for step in ("unittest", "node --test", "node --check"):
                self.assertNotIn(step, text, (path, step))

    def test_classification_failure_fails_required_jobs(self):
        for name in ("suites", "service", "ops", "docker"):
            job = self.jobs()[name]
            self.assertIn("needs.changes.result != 'success'", job.split("runs-on:")[0])
            self.assertIn('[ "$CHANGES" = success ] || exit 1', job)
        skipped = {n: "skipped" for n in ("SUITES", "SERVICE", "OPS", "DOCKER")}
        flags = {"BACK_MERGE": "false", "EVENT": "pull_request", "CHANGES": "success",
                 "EXPECT_CODE": "false", "EXPECT_DOCKER": "false", "EXPECT_SERVICE": "false", "EXPECT_OPS": "false"}
        self.assertEqual(self.ci_step({**flags, **skipped}).returncode, 0)
        for event in ("pull_request",):
            for status in ("failure", "cancelled", "skipped", ""):
                self.assertEqual(self.ci_step({**flags, **skipped, "EVENT": event,
                                              "CHANGES": status}).returncode, 1)
            for code, docker in (("", ""), ("invalid", "false"), ("false", "true")):
                self.assertEqual(self.ci_step({**flags, **skipped, "EVENT": event,
                                              "EXPECT_CODE": code, "EXPECT_DOCKER": docker}).returncode, 1)

    def test_changes_job_filters_code_and_docker_paths(self):
        changes = self.jobs()["changes"]
        # v4 (#428), pinned to its commit rather than the movable tag (#453; ops/tests/test_action_pins.py)
        self.assertRegex(changes, r"uses: dorny/paths-filter@[0-9a-f]{40} # v4\.\d+\.\d+\n")
        self.assertIn("token: ${{ github.token }}", changes)
        code_block = changes.split("code:\n")[1].split("docker:\n")[0]
        docker_block = changes.split("docker:\n")[1].split("\n\n")[0]
        # requirements-test.txt (#397, pinned by #398): the suites install it, so a PR changing only it runs them.
        # It stays out of docker's filter: the image never installs it (.dockerignore ships requirements.lock only).
        for path in ("lab/**", "terminal/**", "ops/**", "tests/**", "requirements.txt", "requirements-test.txt",
                     "requirements.lock", "requirements-test.lock", "Dockerfile", ".dockerignore", ".github/**", "changelog.d/**"):
            # a whole filter line, not a substring of a comment or of a longer pattern (review of #413)
            self.assertRegex(code_block, rf"(?m)^\s*- '{re.escape(path)}'\s*$", path)
        for path in ("Dockerfile", ".dockerignore", "requirements.txt", "requirements.lock", ".github/**",
                     "ops/github/image_check.py"):
            self.assertRegex(docker_block, rf"(?m)^\s*- '{re.escape(path)}'\s*$", path)
        # docker's filter must be a subset of code's: nothing that needs the image check can skip the suites too
        for glob in re.findall(r"(?m)^\s*- '([^']+)'\s*$", docker_block):
            self.assertTrue(self.filter_matches("code", [glob.replace("**", "x/y")]), glob)

    def filter_matches(self, name, files):
        """Does the `changes` job's paths filter `name` match any of `files`? Globs as paths-filter (picomatch)
        reads them here: `**` any path, `*` within one directory, `!(x)` one directory other than x; a leading `!`
        drops the files it names (`predicate-quantifier: some-with-excludes`, #3198)."""
        changes = self.jobs()["changes"]
        block = changes.split(f"{name}:\n", 1)[1].split("\n\n")[0]
        if name == "code":
            block = block.split("docker:\n")[0]
        globs = re.findall(r"(?m)^\s*- '([^']+)'\s*$", block)
        self.assertTrue(globs, name)

        def rx(glob):
            return "^" + re.sub(r"!\\\((\w+)\\\)", r"(?!\1(?:/|$))[^/]*",
                                re.escape(glob).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")) + "$"
        keep = [rx(g) for g in globs if not g.startswith("!")]
        drop = [rx(g[1:]) for g in globs if g.startswith("!")]
        return any(any(re.match(r, f) for r in keep) and not any(re.match(r, f) for r in drop) for f in files)

    def test_a_pr_that_changes_only_prompts_or_docs_runs_the_ops_suite(self):
        # #2481: the ops suite checks the registry, the always-loaded size cap and the docs, but a PR touching only
        # .claude/, docs/ or the root *.md skipped it; two such PRs merged green together and turned develop red.
        for path in (".claude/registry.json", ".claude/skills/pr-driver/SKILL.md", "AGENTS.md", "CLAUDE.md",
                     "ROADMAP.md", "docs/process/work-as-code.md"):
            for name in ("code", "ops", "ops_full"):
                self.assertTrue(self.filter_matches(name, [path]), (name, path))
            self.assertFalse(self.filter_matches("docker", [path]), path)    # the image never reads them
            self.assertFalse(self.filter_matches("lab", [path]), path)       # nor does the lab suite
        # a PR adding only a review record still takes the ops job's light path (#477), docs/** notwithstanding
        self.assertTrue(self.filter_matches("ops", ["docs/reviews/2026-11-13-0000-abcdef0.md"]))
        self.assertFalse(self.filter_matches("ops_full", ["docs/reviews/2026-11-13-0000-abcdef0.md"]))

    def test_a_pr_that_changes_only_pyproject_runs_lint_and_type_check(self):
        # #2450: reorg D2 moved ruff.toml and ops/mypy.ini into pyproject.toml, which the `code` filter did not list,
        # so a PR changing only the ruff or mypy config skipped the suites job and with it Lint and the mypy step.
        self.assertTrue(self.filter_matches("code", ["pyproject.toml"]))
        self.assertFalse(self.filter_matches("docker", ["pyproject.toml"]))   # the image never reads it
        suites = self.jobs()["suites"]
        for name, command in (("Lint", "ruff check ."), ("Type check money paths", "--config-file pyproject.toml")):
            step = suites.split(f"- name: {name}\n", 1)[1].split("\n\n", 1)[0]
            self.assertNotIn("if:", step, name)                               # runs on every code PR
            self.assertIn(command, step, name)

    def test_a_pr_that_adds_or_edits_a_fragment_runs_the_ops_suite(self):
        # #478 (review of #676): ops/tests/test_release.py's test_the_repos_fragments_are_valid runs ops/changelog.py
        # --check on the merge ref, in the ops job. Before, a docs-only PR's fragment skipped that job, landed green
        # and halted the next release's changelog gate (13 of ~300 merged PRs were docs-only with a fragment).
        for files in (["changelog.d/docs-x.md"], ["docs/process/process.md", "changelog.d/docs-x.md"],
                      [".claude/agents/qa.md", "AGENTS.md", "changelog.d/codex-y.md"]):
            self.assertTrue(self.filter_matches("code", files), files)
            self.assertFalse(self.filter_matches("docker", files), files)    # no image build for a fragment
        self.assertFalse(self.filter_matches("code", ["qa/notes.md", "README.md"]))   # other docs stay light
        self.assertTrue(self.filter_matches("code", ["lab/trading/live.py"]))
        for files in (["changelog.d/docs-x.md"], ["docs/process/process.md", "changelog.d/docs-x.md"]):
            self.assertTrue(self.filter_matches("ops", files), files)       # #875: the fragment check is the ops job's
        ops = self.jobs()["ops"]
        self.assertIn("needs.changes.outputs.code != 'false' && needs.changes.outputs.ops != 'false'", ops)
        self.assertIn("python -m tests.parallel --start ops", ops)
        self.assertTrue(self.filter_matches("ops", ["tests/parallel.py"]))   # the runner the ops suite runs on
        tests = (Path(__file__).resolve().parent / "test_release.py").read_text(encoding="utf-8")
        self.assertIn("def test_the_repos_fragments_are_valid(self):", tests)

    LIGHT = ("changelog.d/**", "CHANGELOG.md", "docs/reviews/**")

    def test_ops_full_is_the_ops_filter_without_fragments_and_review_records(self):
        # Owner, 2026-10-30: a PR whose ops-relevant files were only fragments, CHANGELOG.md or review records ran the
        # whole ops suite (~700 tests, ~4 min). ops_full is the ops filter minus exactly those three, so every other
        # ops-relevant path runs the suite; a path added to `ops` but not to `ops_full` fails here.
        changes = self.jobs()["changes"]

        def lines(name):
            block = changes.split(f"            {name}:\n", 1)[1].split("\n\n")[0]
            return [line.strip()[3:-1] for line in block.splitlines() if line.strip().startswith("- '")]
        self.assertEqual(lines("ops_full"), [p for p in lines("ops") if p not in self.LIGHT])
        self.assertEqual([p for p in lines("ops") if p in self.LIGHT], list(self.LIGHT))
        self.assertIn("ops_full: ${{ steps.decide.outputs.ops_full }}", changes)
        self.assertIn("FILTER_OPS_FULL: ${{ steps.filter.outputs.ops_full }}", changes)
        light = (["changelog.d/docs-x.md"], ["CHANGELOG.md"], ["docs/reviews/2026-10-14.md"],
                 ["terminal/static/desk.css", "changelog.d/docs-x.md"], ["changelog.d/a.md", "docs/reviews/r.md"])
        for files in light:
            self.assertEqual((self.filter_matches("ops", files), self.filter_matches("ops_full", files)),
                             (True, False), files)
        full = (["changelog.d/a.md", "ops/review_gates.py"], ["CHANGELOG.md", ".github/workflows/alerts.yml"],
                ["docs/reviews/r.md", "lab/trading/live.py"], ["changelog.d/a.md", "requirements.txt"], ["tests/parallel.py"],
                ["changelog.d/a.md", "Dockerfile"], ["docs/reviews/r.md", "AGENTS.md"],    # #2498: prompts and docs
                ["changelog.d/a.md", "docs/process/process.md"], [".claude/STATE.md"], ["docs/README.md"],
                ["terraform/envs/prod/main.tf"])
        for files in full:
            self.assertEqual((self.filter_matches("ops", files), self.filter_matches("ops_full", files)),
                             (True, True), files)

    def test_the_ops_job_runs_only_the_cheap_checks_on_the_light_path(self):
        ops = self.jobs()["ops"]
        steps = {m.group(1): m.group(0) for m in re.finditer(r"(?ms)^      - (?:name|uses): (\S[^\n]*)\n.*?(?=^      - |\Z)",
                                                               ops)}
        full_if = "        if: needs.changes.outputs.ops_full != 'false'\n"
        for step in ("Install", "Ops suite (review gates, release script)"):
            self.assertIn(full_if, steps[step], step)    # any flag but 'false' (empty, odd) runs the whole suite
        light = steps["Fragments and review records only"]
        self.assertIn("        if: needs.changes.outputs.ops_full == 'false'\n", light)
        self.assertIn("python ops/changelog.py --check\n", light)
        self.assertIn("python -m unittest ops.tests.test_review_records ops.tests.test_repo_budget -q\n", light)
        self.assertRegex(light, r'\n\s+REVIEW_RECORDS_REQUIRE_HISTORY: "1"\n')
        self.assertNotIn("pip install", light)
        setup = next(v for k, v in steps.items() if k.startswith("actions/setup-python@"))
        self.assertIn("cache: ${{ needs.changes.outputs.ops_full != 'false' && 'pip' || '' }}\n", setup)
        self.assertNotIn("        if:", setup)   # Python itself is set up on both paths
        # the guard, the checkout and Python stay unconditional, so the required `ops` check always reports
        for step in ("Classification succeeded", "Python version from the Dockerfile"):
            self.assertNotIn("        if:", steps[step], step)
        checkout = next(v for k, v in steps.items() if k.startswith("actions/checkout@"))
        self.assertNotIn("        if:", checkout)
        self.assertIn("fetch-depth: 0", checkout)
        self.assertNotIn("ops_full", ops.split("    steps:\n", 1)[0])   # the job's own `if` is unchanged

    def test_the_light_checks_need_only_the_standard_library(self):
        # The light step skips `pip install`: what it runs must import nothing outside the stdlib and ops/.
        import ast
        root = self.YML.parents[2]
        for rel in ("ops/changelog.py", "ops/tests/test_review_records.py", "ops/tests/test_repo_budget.py",
                    "ops/tests/gitquiet.py"):
            for node in ast.walk(ast.parse((root / rel).read_text())):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                         [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else [])
                for name in names:
                    top = name.split(".")[0]
                    self.assertTrue(top in sys.stdlib_module_names or top in ("ops", "__future__"), (rel, name))

    def test_ci_judges_the_ops_job_the_same_on_both_paths(self):
        # The light path is still the `ops` job reporting success or failure, and `ci` reads only its result.
        # Docs-only: nothing needed. Fragment-only and fragment + ops code classify alike (suites and ops needed;
        # which ops steps run is decided inside the job). The release PR: everything.
        skipped = {n: "skipped" for n in ("SUITES", "SERVICE", "OPS", "DOCKER")}
        docs_only = {"BACK_MERGE": "false", "EVENT": "pull_request", "CHANGES": "success", "EXPECT_CODE": "false",
                     "EXPECT_DOCKER": "false", "EXPECT_SERVICE": "false", "EXPECT_OPS": "false"}
        self.assertEqual(self.ci_step({**docs_only, **skipped}).returncode, 0)
        fragment = {**docs_only, **skipped, "EXPECT_CODE": "true", "EXPECT_OPS": "true", "SUITES": "success"}
        self.assertEqual(self.ci_step({**fragment, "OPS": "success"}).returncode, 0)
        for bad in ("failure", "skipped", "cancelled"):
            self.assertEqual(self.ci_step({**fragment, "OPS": bad}).returncode, 1, bad)
        everything = {n: "success" for n in ("SUITES", "SERVICE", "OPS", "DOCKER")}
        self.assertEqual(self.ci_step({"BACK_MERGE": "false", **self.NEEDED, **everything}).returncode, 0)
        self.assertEqual(self.ci_step({"BACK_MERGE": "false", **self.NEEDED, **everything,
                                       "OPS": "failure"}).returncode, 1)

    def test_the_lab_and_ui_suites_run_only_when_their_inputs_change(self):
        # CI minutes (2026-10-15, the Actions limit ran out): the suites job runs on every code PR (lint, the
        # conflict-copy check, and the non-skipped `suites` run gates.yml waits for), but its lab-suite and UI-suite
        # steps run only when the diff touches what each reads. A main push and the release PR run both.
        changes = self.jobs()["changes"]
        # ADR 0021 (2026-10-20): on a feature PR the lab suite runs only for lab/, the tests, the requirements and
        # ci.yml and terminal/*.py (the API contract tests live in tests/, #1664); the release PR covers qa/staging and ops/,
        # except ops/review_gates.py, whose lists tests/test_scheduler_split.py reads (#2644).
        # #3198: less the two files the PC idea loop only appends to, which no test reads from the checkout.
        want = {"lab": ("lab/**", "terminal/*.py", "tests/**", "requirements.txt", "requirements-test.txt",
                        "requirements-test.lock", ".github/workflows/ci.yml", "ops/review_gates.py",
                        "!lab/results/local_ideas_raw.jsonl", "!lab/experiments/QUEUE.md"),
                "ui": ("terminal/**", "lab/research/decisions/**", ".github/workflows/ci.yml")}
        for name, paths in want.items():
            block = changes.split(f"{name}:\n", 1)[1].split("\n\n")[0]
            lines = [line.strip() for line in block.splitlines() if line.strip().startswith("- '")]
            self.assertEqual(lines, [f"- '{p}'" for p in paths], name)
            for path in (p for p in paths if not p.startswith("!")):   # a subset of code's: the guard refuses a step flag without the code flag
                self.assertTrue(self.filter_matches("code", [path.replace("**", "a/b.py").replace("*", "x")]),
                                (name, path))
            self.assertIn(f"{name}: ${{{{ steps.decide.outputs.{name} }}}}", changes)
            self.assertIn(f"FILTER_{name.upper()}: ${{{{ steps.filter.outputs.{name} }}}}", changes)
        cases = ((["terminal/static/desk.js"], False, True), (["lab/trading/perps.py"], True, False),
                 (["lab/research/decisions/shortfall-feasibility-v1.json"], True, True), (["tests/test_x.py"], True, False),
                 (["ops/jobs/alerts.py"], False, False), (["ops/github/ghrest/gh.py"], False, False),
                 (["qa/staging/smoke.js"], False, False),
                 ([".github/workflows/ci.yml"], True, True), ([".github/workflows/alerts.yml"], False, False),
                 (["ops/release.sh"], False, False), (["changelog.d/docs-x.md"], False, False),
                 (["docs/reviews/2026-10-14.md"], False, False), (["Dockerfile"], False, False),
                 (["terraform/envs/prod/main.tf"], False, False),
                 (["lab/experiments/QUEUE.md", "lab/results/local_ideas_raw.jsonl", "changelog.d/r-x.md"], False, False),
                 (["lab/experiments/QUEUE.md", "lab/results/local_ideas.jsonl"], True, False),
                 (["lab/results/leaderboard.json"], True, False), (["lab/experiments/x-trend.toml"], True, False))
        for files, lab, ui in cases:
            self.assertEqual((self.filter_matches("lab", files), self.filter_matches("ui", files)), (lab, ui), files)
            self.assertTrue(self.filter_matches("code", files), files)
        suites = self.jobs()["suites"]
        guard = suites.split("- uses: actions/checkout")[0]
        for flag in ("LAB: ${{ needs.changes.outputs.lab }}", "UI: ${{ needs.changes.outputs.ui }}",
                     '"$LAB" "$UI"', '[ "$DOCKER:$SERVICE:$OPS:$LAB:$UI" = false:false:false:false:false ]'):
            self.assertIn(flag, guard)
        steps = {m.group(1): m.group(0) for m in re.finditer(r"(?ms)^      - (?:name|uses): (\S[^\n]*)\n.*?(?=^      - |\Z)",
                                                               suites)}
        gated = {"Install": "lab", "Python suite": "lab", "UI suite": "ui", "UI syntax": "ui"}
        for step, flag in gated.items():
            self.assertIn(f"        if: needs.changes.outputs.{flag} == 'true'\n", steps[step], step)
        node = next(v for k, v in steps.items() if k.startswith("actions/setup-node@"))
        self.assertIn("        if: needs.changes.outputs.ui == 'true'\n", node)
        for step in ("Lint", "Python version from the Dockerfile"):
            self.assertNotIn("        if:", steps[step], step)   # every code PR

    def decide_step(self, always, filter_code="", filter_docker="", filter_service="", filter_ops="", filter_lab="",
                    filter_ui="", filter_ops_full=""):
        """Run the `changes` job's "Which jobs this diff needs" step; (rc, GITHUB_OUTPUT)."""
        import re
        import subprocess
        step = self.jobs()["changes"]
        step = step[step.index("- name: Which jobs this diff needs"):]
        m = re.search(r"\n(\s+)run: \|\n((?:\1  .*\n|\s*\n)+)", step)
        block = "\n".join(line[len(m.group(1)) + 2:] for line in m.group(2).splitlines())
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            outp = os.path.join(d, "out")
            open(outp, "w").close()
            r = subprocess.run(["bash", "-c", block], capture_output=True, text=True,
                                env=bash_env({**os.environ, "GITHUB_OUTPUT": outp, "ALWAYS": always,
                                     "FILTER_CODE": filter_code, "FILTER_DOCKER": filter_docker,
                                     "FILTER_SERVICE": filter_service, "FILTER_OPS": filter_ops,
                                     "FILTER_OPS_FULL": filter_ops_full,
                                     "FILTER_LAB": filter_lab, "FILTER_UI": filter_ui}))
            return r.returncode, Path(outp).read_text()

    def test_the_release_pr_respects_filters_and_runs_ops(self):
        rc, out = self.decide_step(always="true", filter_code="true", filter_docker="false",
                                   filter_service="false", filter_ops="false", filter_lab="false", filter_ui="true",
                                   filter_ops_full="false")
        # the release PR runs the whole ops suite even when its ops-relevant files are only fragments
        self.assertEqual((rc, out), (0, "code=true\ndocker=false\nservice=false\nops=true\nops_full=true\nlab=false\n"
                                        "ui=true\n"))

    def test_a_feature_pr_gets_exactly_what_the_filter_found(self):
        for code, docker, service, ops, full, lab, ui in (("true", "true", "true", "true", "true", "true", "true"),
                                                          ("true", "false", "true", "false", "false", "true", "false"),
                                                          ("true", "false", "false", "true", "true", "false", "false"),
                                                          ("true", "false", "false", "true", "false", "false", "false"),
                                                          ("true", "false", "false", "true", "true", "true", "false"),
                                                          ("false", "false", "false", "false", "false", "false",
                                                           "false")):
            rc, out = self.decide_step(always="false", filter_code=code, filter_docker=docker, filter_service=service,
                                       filter_ops=ops, filter_lab=lab, filter_ui=ui, filter_ops_full=full)
            self.assertEqual((rc, out), (0, f"code={code}\ndocker={docker}\nservice={service}\nops={ops}\n"
                                            f"ops_full={full}\nlab={lab}\nui={ui}\n"),
                             (code, docker, service, ops, full, lab, ui))

    def test_service_and_ops_run_only_for_their_areas_on_a_pr(self):
        # #875 (cost review 2026-10-13 rank 4): `service` runs when the diff touches what the service suite loads and
        # `ops` when it touches what the ops suite reads (its own files, the workflows, fragments and the changelog,
        # the review records, the two lab modules ops/tests/test_release_windows.py imports, and the image and deploy
        # files it parses); `suites` stays on every code PR. The release PR runs ops and what changed.
        changes = self.jobs()["changes"]
        # ADR 0021 (2026-10-20): `service` on a feature PR follows terminal's own Python and its tests (tests/terminal
        # since reorg C14); since the push to main runs no ci (risk review of #1644), lab/ too, which the service imports.
        # #3198: less the two files the PC idea loop only appends to, which no test reads from the checkout. #3616: the
        # pages' HTML, whose loaded files the service suite checks are served.
        want = {"service": ("terminal/*.py", "terminal/static/*.html", "tests/terminal/**", "lab/**", "requirements.txt", "requirements-test.txt",
                            "requirements.lock", "Dockerfile",
                            "!lab/results/local_ideas_raw.jsonl", "!lab/experiments/QUEUE.md"),
                "ops": ("ops/**", "tests/parallel.py", ".github/**", "changelog.d/**", "CHANGELOG.md", "docs/reviews/**", "lab/trading/live*.py",
                        "lab/calendars/nyse.py", "Dockerfile", ".dockerignore", "requirements.txt",
                        "requirements-test.txt", "requirements.lock", "requirements-test.lock", "requirements-research.txt",
                        "requirements-research.lock", "terraform/**", ".claude/**", "AGENTS.md", "CLAUDE.md", "ROADMAP.md",
                        "docs/*", "docs/!(reviews)/**")}
        for name, paths in want.items():
            block = changes.split(f"{name}:\n", 1)[1].split("\n\n")[0]
            lines = [line.strip() for line in block.splitlines() if line.strip().startswith("- '")]
            self.assertEqual(lines, [f"- '{p}'" for p in paths], name)
            for path in (p for p in paths if not p.startswith("!")):   # each area filter is a subset of code's: the job also keeps the code flag
                self.assertTrue(self.filter_matches("code", [path.replace("**", "a/b.py")]), (name, path))
            self.assertIn(f"{name}: ${{{{ steps.decide.outputs.{name} }}}}", changes)
            self.assertIn(f"FILTER_{name.upper()}: ${{{{ steps.filter.outputs.{name} }}}}", changes)
        cases = ((["terminal/static/desk.js"], False, False),
                 (["terminal/service.py", "changelog.d/b-x.md"], True, True),
                 (["lab/trading/perps.py"], True, False), (["lab/trading/live.py"], True, True), (["tests/test_x.py"], False, False),
                 (["ops/review_gates.py"], False, True), ([".github/workflows/ci.yml"], False, True),
                 (["changelog.d/docs-x.md"], False, True), (["docs/reviews/2026-10-14.md"], False, True),
                 (["Dockerfile"], True, True), (["requirements.txt"], True, True),
                 (["docs/process/process.md", "AGENTS.md"], False, True), (["qa/notes.md"], False, False),
                 (["terraform/envs/prod/main.tf"], False, True),   # pipelines plan P2: ops tests read terraform/
                 (["lab/experiments/QUEUE.md", "lab/results/local_ideas_raw.jsonl"], False, False),   # #3198
                 (["lab/results/leaderboard.json"], True, False), (["lab/results/local_ideas.jsonl"], True, False))
        for files, service, ops in cases:
            self.assertEqual((self.filter_matches("service", files), self.filter_matches("ops", files)),
                             (service, ops), files)
            if service or ops:
                self.assertTrue(self.filter_matches("code", files), files)
        # The guards and the `ci` aggregate judge each job from its own flag, and refuse a classification that needs
        # an area without needing the suites.
        for name in ("suites", "service", "ops", "docker"):
            guard = self.jobs()[name].split("- uses: actions/checkout")[0]
            self.assertIn("SERVICE: ${{ needs.changes.outputs.service }}", guard, name)
            self.assertIn("OPS: ${{ needs.changes.outputs.ops }}", guard, name)
        ok = {n: "success" for n in ("SUITES", "SERVICE", "OPS", "DOCKER")}
        ui_only = {**self.NEEDED, "EXPECT_DOCKER": "false", "EXPECT_OPS": "false"}
        self.assertEqual(self.ci_step({"BACK_MERGE": "false", **ui_only, **ok, "OPS": "skipped",
                                       "DOCKER": "skipped"}).returncode, 0)
        self.assertEqual(self.ci_step({"BACK_MERGE": "false", **ui_only, **ok, "SERVICE": "skipped"}).returncode, 1)
        ops_only = {**self.NEEDED, "EXPECT_DOCKER": "false", "EXPECT_SERVICE": "false"}
        self.assertEqual(self.ci_step({"BACK_MERGE": "false", **ops_only, **ok, "SERVICE": "skipped",
                                       "DOCKER": "skipped"}).returncode, 0)
        self.assertEqual(self.ci_step({"BACK_MERGE": "false", **ops_only, **ok, "OPS": "skipped"}).returncode, 1)
        self.assertEqual(self.ci_step({"BACK_MERGE": "false", **ops_only, **ok, "SUITES": "skipped"}).returncode, 1)
        for bad in ({"EXPECT_SERVICE": ""}, {"EXPECT_OPS": "yes"}, {"EXPECT_CODE": "false", "EXPECT_DOCKER": "false"},
                    {"EXPECT_CODE": "false", "EXPECT_DOCKER": "false", "EXPECT_SERVICE": "false"}):
            self.assertEqual(self.ci_step({"BACK_MERGE": "false", **self.NEEDED, **ok, **bad}).returncode, 1, bad)

    def test_the_always_flag_is_the_release_pr_head_ref(self):
        changes = self.jobs()["changes"]
        self.assertIn("ALWAYS: ${{ github.head_ref == 'release/candidate' }}", changes)


class TestsOnlyAfterRisk(unittest.TestCase):
    """#65: commits after a RISK verdict that touch only test (or docs) files, none a money path, keep it current."""

    VERDICTS = [verdict("QA PASS aaaaaaa"), verdict("RISK APPROVE aaaaaaa")]

    def after(self, files, sha="b"):
        return {**commit(sha), "parents": ["a" * 40], "files": files}

    def gate(self, later, comments=None, labels=("qa:pass", "risk:approve")):
        commits = [commit("a")] + later
        return g.evaluate(pr(labels), ["lab/trading/perps.py", FRAGMENT], commits, comments or self.VERDICTS)

    def test_a_tests_only_push_keeps_risk_current(self):
        for path in ("tests/trading/test_perps.py", "tests/fixtures/okx/book.json", "terminal/test_service.py",
                     "ops/tests/test_review_gates.py", "terminal/static/desk-test.mjs"):
            fail, notes = self.gate([self.after([path])])
            self.assertEqual(fail, [], path)
            self.assertIn("RISK APPROVE at aaaaaaa (+1 tests/docs-only commit after it)", notes)
        two = [self.after(["tests/test_a.py"]), {**self.after(["ops/test_x.py"], "c"), "parents": ["b" * 40]}]
        fail, notes = self.gate(two, [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(fail, [])
        self.assertIn("RISK APPROVE at aaaaaaa (+2 tests/docs-only commits after it)", notes)

    def test_a_money_path_or_non_test_push_makes_risk_stale(self):
        for files in (["lab/trading/perps.py"], ["lab/desk/brief.py"], ["tests/trading/test_perps.py", "lab/desk/brief.py"],
                      ["terminal/static/desk.js"], ["ops/review_gates.py"], [".github/workflows/ci.yml"],
                      ["terminal/test_data/x.json"], ["lab/tests/test_x.py"]):
            fail, _ = self.gate([self.after(files)], [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
            self.assertTrue(any("`risk:approve` is stale" in f for f in fail), (files, fail))

    def test_the_scheduler_split_guard_is_a_notify_only_test_file(self):
        # #338: tests/test_scheduler_split.py keeps the scheduler out of terminal/service.py. Since 2026-10-07 neither
        # needs risk, so the guard is an ordinary test file: a push that edits it after a RISK verdict keeps it current.
        path = "tests/test_scheduler_split.py"
        self.assertTrue(g.is_test_file(path))
        self.assertEqual(g.notify_files([path]), [path])
        fail, notes = self.gate([self.after([path])], [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
        self.assertEqual(fail, [])
        self.assertIn("RISK APPROVE at aaaaaaa (+1 tests/docs-only commit after it)", notes)

    def test_a_test_file_that_is_a_money_path_stays_strict(self):
        orig = g.MONEY_PATHS
        g.MONEY_PATHS = orig + ("tests/test_orders.py",)
        try:
            self.assertFalse(g.is_test_file("tests/test_orders.py"))
            fail, _ = self.gate([self.after(["tests/test_orders.py"])],
                                [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
            self.assertTrue(any("`risk:approve` is stale" in f for f in fail), fail)
        finally:
            g.MONEY_PATHS = orig

    def test_unknown_files_count_as_code(self):
        later = {**commit("b"), "parents": ["a" * 40]}   # no "files": never fetched
        fail, _ = self.gate([later], [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
        self.assertTrue(any("`risk:approve` is stale" in f for f in fail), fail)

    def test_the_verdict_commit_must_still_be_in_the_pr(self):
        fail, _ = self.gate([self.after(["tests/test_x.py"])],
                            [verdict("RISK APPROVE 1234567"), verdict("QA PASS bbbbbbb")])
        self.assertTrue(any(f.startswith(g.WAITING) and "missing" in f for f in fail), fail)

    def test_fetch_reads_the_files_of_commits_after_the_risk_verdict_only(self):
        api = lambda sha, parents: {"sha": sha * 40, "parents": [{"sha": p * 40} for p in parents],  # noqa: E731
                                    "commit": {"message": "m" + TRAILER}, "author": {"login": "u"}}
        pages = {"files": [{"filename": "lab/trading/perps.py", "status": "modified", "patch": "+x"}],
                 "commits": [api("a", ["p"]), api("b", ["a"]), api("m", ["b", "d"])],
                 "comments": [{"user": {"type": "User"}, "body": c} for c in self.VERDICTS]}
        asked = []

        def gh(*args):
            if "/commits/" in args[-1]:
                asked.append(args[-1])
                return [{"files": [{"filename": "tests/trading/test_perps.py"}]},
                        {"files": [{"filename": "ops/test_x.py", "previous_filename": "ops/test_y.py"}]}]
            return {"base": {"ref": "develop"}, "head": {"ref": "x"}, "labels": []}

        orig = (g._gh, g._paged)
        g._gh = gh
        g._paged = lambda path: pages["files" if "/files" in path else "commits" if "/commits" in path else "comments"]
        try:
            _, _, commits, _ = g.fetch("o/r", 1)
        finally:
            g._gh, g._paged = orig
        self.assertEqual(asked, ["repos/o/r/commits/" + "b" * 40 + "?per_page=100"])   # not a, not the merge
        self.assertEqual(commits[1]["files"], ["tests/trading/test_perps.py", "ops/test_x.py", "ops/test_y.py"])
        self.assertNotIn("files", commits[0])

    def test_a_commit_listing_3000_files_counts_as_code(self):
        # Risk review of #78: the commit API lists at most 3000 files, so a list that long may hide a money path.
        orig = g._gh
        try:
            for n, want in ((2999, 2999), (3000, None), (3500, None)):
                g._gh = lambda *a, n=n: [{"files": [{"filename": f"tests/t{i}.py"} for i in range(n)]}]
                files = g.commit_files("o/r", "b" * 40)
                self.assertEqual(None if files is None else len(files), want, n)
        finally:
            g._gh = orig
        self.assertFalse(g.tests_or_docs_only({**commit("b"), "files": None}))
        fail, _ = self.gate([self.after(None)], [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
        self.assertTrue(any("`risk:approve` is stale" in f for f in fail), fail)

    def test_a_commit_listed_without_files_counts_as_code(self):
        # QA review of #78 (D1): a page without `files` gave [], and all([]) kept risk current.
        orig = g._gh
        g._gh = lambda *args: [{"sha": "b" * 40}]           # a page without "files"
        try:
            files = g.commit_files("o/r", "b" * 40)
        finally:
            g._gh = orig
        self.assertIsNone(files)
        for listed in (files, []):
            fail, _ = self.gate([self.after(listed)], [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
            self.assertTrue(any("`risk:approve` is stale" in f for f in fail), (listed, fail))
        for pages in ([], [{"files": [{"filename": "tests/t.py"}]}, {"sha": "x"}], ["not a page"],
                      [{"files": None}]):
            g._gh = lambda *args, pages=pages: pages
            try:
                self.assertIsNone(g.commit_files("o/r", "b" * 40), pages)
            finally:
                g._gh = orig

    def test_test_globs_do_not_cross_directories(self):
        # QA review of #78 (D2): fnmatch's `*` matches `/`, so shipped code under terminal/test_helpers/ counted.
        for path in ("terminal/test_helpers/sizing.py", "ops/test_x/review.py", "terminal/static/vendor/x-test.mjs",
                     "x/terminal/test_a.py", "tests", "terminal/static/x-test.mjs.bak", "lab/tests/test_x.py"):
            self.assertFalse(g.is_test_file(path), path)
        for path in ("terminal/test_service.py", "ops/tests/test_release.py", "terminal/static/desk-test.mjs",
                     "tests/fixtures/okx/book.json", "tests/test_x.py"):
            self.assertTrue(g.is_test_file(path), path)
        # ...so code under a test-like directory pushed after a verdict makes it stale.
        fail, _ = self.gate([self.after(["terminal/test_helpers/sizing.py"])],
                            [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
        self.assertTrue(any("`risk:approve` is stale" in f for f in fail), fail)

    def test_the_test_guards_are_notify_only_test_files(self):
        # Risk review of #78 made tests/__init__.py, tests/netguard.py (the "tests never reach the network" control the
        # Mac's suite runs rely on) and tests/fsguard.py money paths. Since 2026-10-07 they are NOTIFY_PATHS: test files
        # that print a risk notice, and a push touching one after a RISK verdict keeps it current.
        for path in ("tests/__init__.py", "tests/netguard.py", "tests/fsguard.py"):
            self.assertEqual(g.money_files([path]), [], path)
            self.assertEqual(g.notify_files([path]), [path], path)
            self.assertTrue(g.is_test_file(path), path)
            fail, _ = self.gate([self.after(["tests/test_x.py", path])],
                                [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
            self.assertEqual(fail, [], path)
        self.assertTrue(g.is_test_file("tests/test_netguard.py"))
        self.assertTrue(g.is_test_file("tests/test_fsguard.py"))


    # -- QA review of #78 at 3bef90f: merges, renames and API failures after a RISK verdict -------------------------
    def test_a_merge_after_a_tests_only_push_that_changes_a_money_file_makes_risk_stale(self):
        merge = {**commit("e"), "parents": ["b" * 40, "d" * 40]}      # develop (d) merged in after the test push
        commits = [commit("a"), self.after(["tests/trading/test_perps.py"]), merge]
        text = {("lab/trading/perps.py", "a" * 40): "reviewed", ("lab/trading/perps.py", "base"): "develop's",
                ("lab/trading/perps.py", "head"): "a combination nobody reviewed"}
        at = lambda path, ref: text.get((path, ref))   # noqa: E731
        self.assertEqual(g.merged_money_changes("aaaaaaa", commits, ["lab/trading/perps.py"], at, "base", "head"),
                         ["lab/trading/perps.py"])
        files = ["lab/trading/perps.py", FRAGMENT, f"lab/trading/perps.py {g.MERGED_AFTER} RISK verdict)"]
        fail, _ = g.evaluate(pr(("qa:pass", "risk:approve")), files, commits,
                             [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS eeeeeee")])
        self.assertEqual(len(fail), 1, fail)
        self.assertIn("`risk:approve` is stale: a merge after the verdict changed money-path files", fail[0])
        # The same merge leaving the reviewed version at the head keeps the verdict current when develop's side did
        # not touch the file (otherwise it is a 'keep ours', #113).
        text[("lab/trading/perps.py", "head")] = "reviewed"
        text[("lab/trading/perps.py", "d")] = text[("lab/trading/perps.py", "mb")] = "orig"
        self.assertEqual(g.merged_money_changes("aaaaaaa", commits, ["lab/trading/perps.py"], at, "base", "head",
                                                lambda: ("d", "mb")), [])
        text[("lab/trading/perps.py", "d")] = "develop's"
        self.assertEqual(g.merged_money_changes("aaaaaaa", commits, ["lab/trading/perps.py"], at, "base", "head",
                                                lambda: ("d", "mb")), ["lab/trading/perps.py"])
        fail, notes = g.evaluate(pr(("qa:pass", "risk:approve")), ["lab/trading/perps.py", FRAGMENT], commits,
                                 [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS eeeeeee")])
        self.assertEqual(fail, [])
        self.assertIn("RISK APPROVE at aaaaaaa (+1 tests/docs-only commit after it)", notes)

    def test_a_rename_from_code_into_tests_makes_risk_stale(self):
        def files_of(entries):
            orig = g._gh
            g._gh = lambda *args: [{"files": entries}]
            try:
                return g.commit_files("o/r", "b" * 40)
            finally:
                g._gh = orig

        moved = files_of([{"filename": "tests/test_sizing.py", "previous_filename": "lab/sizing.py",
                           "status": "renamed"}])
        self.assertEqual(moved, ["tests/test_sizing.py", "lab/sizing.py"])
        fail, _ = self.gate([self.after(moved)], [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
        self.assertTrue(any("`risk:approve` is stale" in f for f in fail), fail)
        within = files_of([{"filename": "tests/test_b.py", "previous_filename": "tests/test_a.py",
                            "status": "renamed"}])
        fail, _ = self.gate([self.after(within)], [verdict("RISK APPROVE aaaaaaa"), verdict("QA PASS bbbbbbb")])
        self.assertEqual(fail, [])

    def test_a_failing_commits_api_fails_the_gate_closed(self):
        import subprocess
        api = lambda sha, parents: {"sha": sha * 40, "parents": [{"sha": p * 40} for p in parents],  # noqa: E731
                                    "commit": {"message": "m" + TRAILER}, "author": {"login": "u"}}
        pages = {"files": [{"filename": "lab/trading/perps.py", "status": "modified", "patch": "+x"}],
                 "commits": [api("a", ["p"]), api("b", ["a"])],
                 "comments": [{"user": {"type": "User"}, "body": c} for c in self.VERDICTS]}

        def gh(*args):
            if "/commits/" in args[-1]:
                raise subprocess.CalledProcessError(1, ["gh", *args], stderr="HTTP 502")
            return {"base": {"ref": "develop"}, "head": {"ref": "x"}, "labels": []}

        orig = (g._gh, g._paged)
        g._gh = gh
        g._paged = lambda path: pages["files" if "/files" in path else "commits" if "/commits" in path else "comments"]
        try:
            with self.assertRaises(subprocess.CalledProcessError):   # the check errors out: no PASS is printed
                g.fetch("o/r", 1)
        finally:
            g._gh, g._paged = orig


class LeanGate(unittest.TestCase):
    """User decision 2026-09-26 ("keep shipping, reduce bureaucracy"): QA is on demand, risk is the one verdict and
    only on money paths; docs, changelog and test commits after a RISK verdict keep it current."""

    def after(self, files, sha="b", parent="a"):
        return {**commit(sha), "parents": [parent * 40], "files": files}

    APPROVED = (verdict("RISK APPROVE aaaaaaa"),)

    def risk_gate(self, later=(), labels=("risk:approve",), comments=APPROVED):
        return g.evaluate(pr(labels), LIVE, [commit("a"), *later], list(comments))

    def test_non_money_pr_with_no_verdict_passes(self):
        for files in (BRIEF, ["terminal/static/desk.js", FRAGMENT], ["docs/process/process.md"], ["lab/research/studies/x.py", FRAGMENT]):
            fail, _ = g.evaluate(pr(), files, [commit("a")], [])
            self.assertEqual(fail, [], files)

    def test_money_pr_with_only_a_risk_verdict_passes(self):
        fail, notes = self.risk_gate()
        self.assertEqual(fail, [])
        self.assertIn("RISK APPROVE at aaaaaaa", notes)

    def test_money_pr_without_risk_fails_as_pending(self):
        fail, _ = g.evaluate(pr(), LIVE, [commit("a")], [])
        self.assertEqual(len(fail), 1, fail)
        self.assertIn("needs `risk:approve` (money paths: lab/trading/live.py)", fail[0])
        self.assertEqual(g.outcome(fail), "pending")
        # a QA PASS is no substitute
        fail, _ = g.evaluate(pr(["qa:pass"]), LIVE, [commit("a")], [verdict("QA PASS aaaaaaa")])
        self.assertEqual(g.outcome(fail), "pending")

    def test_qa_block_still_fails(self):
        for files in (BRIEF, LIVE):
            fail, _ = g.evaluate(pr(["qa:block", "risk:approve"]), files, [commit("a")], [verdict("RISK APPROVE aaaaaaa")])
            self.assertTrue(any("`qa:block` is set" in f for f in fail), files)
            self.assertEqual(g.outcome(fail), "failure")

    def test_risk_stays_current_after_a_changelog_fragment_only_commit(self):
        for files in ([FRAGMENT], ["changelog.d/ops-ship-more.md"], ["CHANGELOG.md"], [FRAGMENT, "CHANGELOG.md"]):
            fail, notes = self.risk_gate([self.after(files)])
            self.assertEqual(fail, [], files)
            self.assertIn("RISK APPROVE at aaaaaaa (+1 tests/docs-only commit after it)", notes)

    def test_risk_stays_current_after_a_docs_only_commit(self):
        for files in (["docs/process/process.md"], ["docs/reviews/2026-09-26-x.md"], ["AGENTS.md"], ["README.md"],
                      ["docs/process/process.md", "tests/trading/test_perps.py", FRAGMENT]):
            fail, _ = self.risk_gate([self.after(files)])
            self.assertEqual(fail, [], files)

    def test_risk_goes_stale_after_a_money_path_commit(self):
        for files in (["lab/trading/live.py"], ["lab/trading/perps.py"], ["ops/review_gates.py"], [".github/workflows/ci.yml"]):
            fail, _ = self.risk_gate([self.after(files)])
            self.assertTrue(any("`risk:approve` is stale" in f for f in fail), (files, fail))
            self.assertEqual(g.outcome(fail), "pending")

    def test_a_docs_commit_that_touches_a_money_path_makes_risk_stale(self):
        for files in (["docs/process/process.md", "lab/trading/live.py"], [FRAGMENT, "lab/trading/live.py"], ["AGENTS.md", "ops/gcp/cd.sh"],
                      ["CHANGELOG.md", "lab/trading/perps.py"], [".github/pull_request_template.md"]):
            fail, _ = self.risk_gate([self.after(files)])
            self.assertTrue(any("`risk:approve` is stale" in f for f in fail), (files, fail))

    def test_a_non_doc_non_money_commit_still_makes_risk_stale(self):
        # Only tests and docs are neutral: display code after the verdict is unreviewed code in a money-path PR.
        for files in (["lab/desk/brief.py"], ["terminal/static/desk.js"], ["changelog.d/sub/x.md"], ["lab/README.md"],
                      ["docs"], []):
            fail, _ = self.risk_gate([self.after(files)])
            self.assertTrue(any("`risk:approve` is stale" in f for f in fail), (files, fail))

    def test_doc_file_rules(self):
        for path in ("changelog.d/x.md", "changelog.d/README.md", "CHANGELOG.md", "docs/process/process.md", "docs/a/b.png",
                     "AGENTS.md", "README.md"):
            self.assertTrue(g.is_doc_file(path), path)
        for path in ("changelog.d/sub/x.md", "changelog.d/x.txt", "lab/README.md", "docs", ".github/pull_request_template.md",
                     "lab/forecasts/PLAYBOOK.md", "x/docs/y.md", "CHANGELOG.md.bak"):
            self.assertFalse(g.is_doc_file(path), path)
        orig = g.MONEY_PATHS
        g.MONEY_PATHS = orig + ("docs/ORDERS.md",)     # a doc that became a money path stays strict
        try:
            self.assertFalse(g.is_doc_file("docs/ORDERS.md"))
        finally:
            g.MONEY_PATHS = orig

    def test_money_paths_did_not_shrink_past_the_order_core(self):
        # The 2026-10-07 decision narrowed MONEY_PATHS to the order core; nothing in it may drop off without a decision.
        for path in ("lab/trading/live.py", "lab/trading/perps.py", "lab/predmarkets/kalshi_trader.py", "lab/predmarkets/kalshi_perps.py", "lab/predmarkets/kalshi_account.py",
                     "lab/predmarkets/paper_book.py", "lab/venues/okx.py", "lab/venues/alpaca/client.py", "lab/trading/safety.py",
                     "lab/trading/exits.py", "lab/trading/probe.py", "lab/strategies/library.py", "lab/strategies/crypto.py", "lab/analyst/documents.py",
                     "lab/research/registry.py", "ops/gcp/cd.sh", "terraform/prod_vm.tf", "lab/explore/trader.py",
                     "lab/explore/roster.py", "lab/explore/cohort-2026-10.toml", "lab/explore/sleeve-cards.toml"):
            self.assertEqual(g.money_files([path]), [path], path)

    def test_the_dashboard_login_is_notify_only(self):
        # #510 put terminal/auth.py on MONEY_PATHS (main() starts the scheduler only after its validate_config); since
        # 2026-10-07 it is a NOTIFY_PATHS entry. Its tests and login assets are on neither list.
        files = ["terminal/auth.py", "tests/test_auth.py", "terminal/static/login.js", "terminal/static/login.html"]
        self.assertEqual(g.money_files(files), [])
        self.assertEqual(g.notify_files(files), ["terminal/auth.py"])


class OrderCoreOnly(unittest.TestCase):
    """User decision 2026-10-07 ("less bureaucracy"): a RISK verdict is required only for the order core (code that can
    place, size, stop or kill orders, or decide what trades). The rest of the old list is NOTIFY_PATHS: a notice, never
    a failure."""

    # #2393 (risk officer, C6 and C7 reviews): fill_nav gates the restore fence; the package inits run on every import.
    ACCOUNTING_AND_INITS = {"lab/accounting/fill_nav.py", "lab/scanners/__init__.py", "lab/explore/__init__.py",
                            "lab/accounting/__init__.py"}
    OTHER_INITS = {"lab/__init__.py", "lab/predmarkets/__init__.py", "lab/analyst/__init__.py",   # #2645
                   "lab/research/__init__.py", "lab/core/__init__.py", "ops/jobs/__init__.py"}
    IMPORTED = {"lab/core/build_info.py", "lab/data/__init__.py"}   # run at import by fill_nav and live.py (#2662)
    BOOKS = {"lab/accounting/ledger.py", "lab/accounting/reconcile.py"}   # notice only (#2393)
    # #2933 (risk review of #3591): read on every Experiment.load once ADR 0040's rule is on
    SPENT_WINDOW = {"lab/research/spent_windows.py", "lab/research/spent_windows_baseline.txt",
                    "lab/research/studies/desk_reality_check.py", "lab/research/studies/__init__.py"}
    # MONEY_PATHS before 2026-10-07; every entry is now on exactly one of the two lists.
    BEFORE = {"lab/trading/*", "lab/predmarkets/kalshi_trader.py", "lab/predmarkets/kalshi_perps.py", "lab/predmarkets/kalshi_account.py",
              "lab/predmarkets/paper_book.py", "lab/core/backup.py", "lab/research/registry.py",
              "lab/venues/*", "lab/analyst/documents.py", "lab/strategies/*", "lab/scanners/engine.py", "lab/desk/intel.py",
              "lab/core/sessions.py", "lab/predmarkets/event_match.py", "lab/predmarkets/forecast_feed.py", "lab/predmarkets/forecast_review.py", "lab/data/loaders.py",
              "lab/data/receipts.py", "terminal/scheduler.py", "tests/test_scheduler_split.py", "terminal/service.py",
              "terminal/auth.py", "Dockerfile", ".dockerignore", "requirements.txt",
              "requirements-test.txt", "tests/__init__.py", "tests/netguard.py", "tests/fsguard.py", ".github/*",
              "ops/review_gates.py", "ops/release.sh", "ops/changelog.py", "ops/evidence_gate.py",
              "ops/release_notes.py", "ops/python_version.sh",
              "ops/github/rulesets.sh", "ops/jobs/alerts.py", g.LIVE_TOML, g.RESULTS_JSON}
    CORE = {"lab/trading/*", "lab/predmarkets/kalshi_trader.py", "lab/predmarkets/kalshi_perps.py", "lab/predmarkets/kalshi_account.py",
            "lab/predmarkets/paper_book.py", "lab/venues/*", "lab/strategies/*",
            "lab/analyst/documents.py", "lab/research/registry.py", g.LIVE_TOML, g.RESULTS_JSON,
            ".github/workflows/*",   # the pipeline, back on 2026-10-24
            "terraform/deploy.tf",  # step 12
            "ops/gcp/cd.sh", "terraform/prod_vm*",      # what decides production, replacing the old platform file (#1605)
            "terraform/variables.tf", "terraform/*.tfvars",  # variable defaults and tfvars (#1766)
            "ops/jobs/desk_ideas.py",  # the model's ideas the AI-ideas sleeve books (ADR 0035)
            "ops/jobs/desk_brief.py",  # the inputs the AI-ideas prompt reads (#2032 risk review)
            "lab/explore/trader.py", "lab/explore/roster.py", "lab/explore/*.toml",  # the explore tier (#2291)
            "lab/scanners/tokenized.py",  # the tokenized-gap sleeve's candidates (#2393)
            *ACCOUNTING_AND_INITS, *OTHER_INITS, *IMPORTED, *SPENT_WINDOW,
            "ops/review_gates.py",  # the gate itself: dropping a MONEY_PATHS entry needs a verdict (#2662)
            "lab/ratings/*", "ops/pc/ratings_local.py",  # what the ratings sleeve trades from (#2478, ADR 0038)
            "ops/jobs/ratings_fallback.py"}  # the production rater (#3163)
    # The reorganization's future homes (C0b), money and notify: see ReorgHomes.
    REORG_MONEY = {"lab/trading/*", "lab/predmarkets/kalshi_trader.py", "lab/predmarkets/kalshi_perps.py",
                   "lab/predmarkets/kalshi_account.py", "lab/predmarkets/paper_book.py", "lab/strategies/*",
                   "lab/analyst/documents.py", "lab/research/registry.py", "lab/explore/roster.py",
                   "lab/explore/trader.py", "ops/gcp/cd.sh", "terraform/global/*",
                   "terraform/envs/prod/*", "terraform/modules/desk_vm/*", "terraform/*variables.tf"}
    REORG_NOTIFY = {"lab/core/backup.py", "lab/core/sessions.py", "lab/desk/intel.py", "lab/data/loaders.py",
                    "lab/data/receipts.py", "lab/scanners/engine.py", "lab/predmarkets/event_match.py",
                    "lab/predmarkets/forecast_feed.py", "lab/predmarkets/forecast_review.py", "ops/github/rulesets.sh",
                    "ops/jobs/alerts.py"}
    CORE |= REORG_MONEY
    ADDED = {".github/workflows/*", "ops/ci-runner/*", "ops/gcp/cd.sh", "terraform/prod_vm*",
             "terraform/deploy.tf", "terraform/envs/staging/*", "terraform/modules/cloud_run_desk/*", "terraform/*",
             "terraform/variables.tf", "terraform/*.tfvars", "ops/jobs/desk_ideas.py",
             "ops/jobs/desk_brief.py", "lab/explore/trader.py", "lab/explore/roster.py", "lab/explore/*.toml",
             "lab/trading/*", "lab/scanners/tokenized.py", "lab/ratings/*",
             "ops/pc/ratings_local.py", "ops/jobs/ratings_fallback.py",
             "requirements.lock", "requirements-test.lock", "ops/desk_python.sh"} | REORG_MONEY | REORG_NOTIFY | ACCOUNTING_AND_INITS | BOOKS | OTHER_INITS | IMPORTED | SPENT_WINDOW  # pretrade (#1997) and switch_crypto_venue (#2174) since C13
    # The advisory acceptance check (removed 2026-11-09); the GCP runner image and the pool module (#3502); Cloud Run
    # staging's root and module (destroyed 2026-11-24).
    RETIRED = {"ops/evidence_gate.py", "ops/ci-runner/*", "terraform/modules/ci_runner_pool/*",
               "terraform/envs/staging/*", "terraform/modules/cloud_run_desk/*"}
    # One concrete file per NOTIFY_PATHS pattern.
    NOTIFY = ["terminal/scheduler.py", "terminal/service.py", "terminal/auth.py", "tests/test_scheduler_split.py",
              "lab/core/backup.py", "lab/data/loaders.py", "lab/data/receipts.py", "lab/scanners/engine.py", "lab/desk/intel.py", "lab/core/sessions.py",
              "lab/predmarkets/event_match.py", "lab/predmarkets/forecast_feed.py", "lab/predmarkets/forecast_review.py", "Dockerfile", ".dockerignore",
              "requirements.txt", "requirements-test.txt", "tests/__init__.py", "tests/netguard.py", "tests/fsguard.py",
              ".github/CODEOWNERS", "ops/release.sh", "ops/changelog.py", "terraform/backups.tf",
              "ops/release_notes.py", "ops/python_version.sh", "ops/desk_python.sh",
              "ops/github/rulesets.sh", "ops/jobs/alerts.py", *sorted(REORG_NOTIFY), *sorted(BOOKS)]

    def test_the_two_lists_split_the_old_one(self):
        self.assertEqual(set(g.MONEY_PATHS), self.CORE)
        self.assertEqual(set(g.MONEY_PATHS) | set(g.NOTIFY_PATHS), (self.BEFORE | self.ADDED) - self.RETIRED)
        self.assertEqual(set(g.MONEY_PATHS) & set(g.NOTIFY_PATHS), set())
        self.assertEqual(len(g.MONEY_PATHS) + len(g.NOTIFY_PATHS), len((self.BEFORE | self.ADDED) - self.RETIRED))   # no duplicates
        self.assertEqual(g.notify_files(self.NOTIFY), self.NOTIFY)
        self.assertEqual(g.money_files(self.NOTIFY), [])

    def test_the_tokenized_scanner_needs_risk_its_siblings_do_not(self):
        # #2393: tokenized.py picks the names, sides and sizing price the tokenized-gap sleeve trades.
        self.assertEqual(g.money_files(["lab/scanners/tokenized.py", "lab/scanners/engine.py"]),
                         ["lab/scanners/tokenized.py"])

    def test_fill_nav_and_the_package_inits_need_risk_the_books_only_notify(self):
        # #2393: fill_nav clears or holds the restore fence; an __init__ runs on every import of a money module.
        money = sorted(self.ACCOUNTING_AND_INITS)
        self.assertEqual(g.money_files(money), money)
        self.assertEqual(g.notify_files(money), [])
        books = sorted(self.BOOKS)
        self.assertEqual(g.money_files(books), [])
        self.assertEqual(g.notify_files(books), books)
        # The other accounting modules (reports, census, reads) stay off both lists.
        self.assertEqual(g.money_files(["lab/accounting/census.py"]) + g.notify_files(["lab/accounting/census.py"]), [])

    def test_every_package_init_above_a_money_module_needs_risk(self):
        # #2645: a package __init__ runs on every import of the modules under it, so it is gated like them; lab/core's
        # runs on fill_nav's import of lab.core.build_info.
        inits = sorted(self.OTHER_INITS)
        self.assertEqual(g.money_files(inits), inits)
        self.assertEqual(g.notify_files(inits), [])
        root = Path(__file__).resolve().parents[2]
        modules = [p.relative_to(root).as_posix() for top in ("lab", "ops") for p in (root / top).rglob("*.py")]
        missing = set()
        for path in g.money_files(modules):
            parts = path.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                init = "/".join(parts[:i]) + "/__init__.py"
                if (root / init).is_file() and not g.money_files([init]):
                    missing.add(init)
        self.assertEqual(missing, set())

    def test_the_gate_and_the_modules_money_code_imports_need_risk(self):
        # #2662: the gate's own lists decide what needs a verdict, so a PR dropping a MONEY_PATHS entry (and editing
        # the test that pins them, a test file) needs one; build_info and lab/data's init run at a money module's import.
        for path in ("ops/review_gates.py", *sorted(self.IMPORTED)):
            self.assertEqual(g.money_files([path]), [path], path)
            self.assertEqual(g.notify_files([path]), [], path)
            fail, _ = g.evaluate(pr(), [path, "ops/tests/test_review_gates.py", FRAGMENT], [commit("a")], [])
            self.assertEqual(fail, [g.WAITING + f"needs `risk:approve` (money paths: {path})"], path)

    def test_the_order_core_still_needs_risk(self):
        core = ["lab/trading/live.py", "lab/trading/perps.py", "lab/predmarkets/kalshi_trader.py", "lab/predmarkets/kalshi_perps.py", "lab/predmarkets/kalshi_account.py",
                "lab/predmarkets/paper_book.py", "lab/venues/okx.py", "lab/venues/alpaca/client.py", "lab/trading/safety.py", "lab/trading/exits.py",
                "lab/trading/probe.py", "lab/strategies/library.py", "lab/strategies/crypto.py", "lab/analyst/documents.py", "lab/research/registry.py",
                "ops/gcp/cd.sh", "terraform/prod_vm.cloud-init.yaml"]
        for path in core:
            self.assertEqual(g.money_files([path]), [path], path)
            self.assertEqual(g.notify_files([path]), [], path)
            fail, notes = g.evaluate(pr(), [path, FRAGMENT], [commit("a")], [])
            self.assertEqual(fail, [g.WAITING + f"needs `risk:approve` (money paths: {path})"], path)
            self.assertEqual(g.outcome(fail), "pending", path)
            self.assertFalse(any(n.startswith(g.NOTICE) for n in notes), (path, notes))
            fail, notes = g.evaluate(pr(["risk:approve"]), [path, FRAGMENT], [commit("a")],
                                     [verdict("RISK APPROVE aaaaaaa")])
            self.assertEqual(fail, [], path)
            self.assertIn("RISK APPROVE at aaaaaaa", notes)
        # the data that decides what trades stays core too: a live experiment changed, a results verdict changed
        for pseudo in ("lab/experiments/x.toml (switches live)", "lab/experiments/x.toml (changes a live experiment)",
                       "lab/results/x.json (changes verdict/selected/holdout/holdout_stale)"):
            self.assertEqual(g.money_files([pseudo]), [pseudo], pseudo)
            self.assertEqual(g.notify_files([pseudo]), [], pseudo)

    def test_notify_only_files_need_no_verdict_and_print_a_notice(self):
        for path in self.NOTIFY:
            files = [path] if g._test_path(path) else [path, FRAGMENT]
            fail, notes = g.evaluate(pr(), files, [commit("a")], [])
            self.assertEqual(fail, [], path)
            self.assertEqual(g.outcome(fail), "success", path)
            self.assertIn("no money paths touched: no verdict required (QA on demand)", notes)
            self.assertIn(f"risk notice: {path} (no verdict required)", notes)
        fail, notes = g.evaluate(pr(), self.NOTIFY + [FRAGMENT], [commit("a")], [])
        self.assertEqual(fail, [])
        self.assertIn(f"risk notice: {', '.join(self.NOTIFY)} (no verdict required)", notes)

    def test_a_notice_never_fails_but_the_rest_of_the_gate_still_does(self):
        # the block labels apply to notify-only PRs as to any other
        fail, notes = g.evaluate(pr(), ["terminal/service.py"], [commit("a")], [])
        self.assertEqual(fail, [])
        self.assertIn("risk notice: terminal/service.py (no verdict required)", notes)
        fail, _ = g.evaluate(pr(["risk:block"]), [".github/workflows/ci.yml", FRAGMENT], [commit("a")], [])
        self.assertTrue(any("`risk:block` is set" in f for f in fail), fail)
        self.assertEqual(g.outcome(fail), "failure")

    def test_a_mixed_pr_waits_for_risk_on_the_core_and_notes_the_rest(self):
        files = ["lab/trading/live.py", "terminal/scheduler.py", "Dockerfile", "lab/desk/brief.py", FRAGMENT]
        fail, notes = g.evaluate(pr(), files, [commit("a")], [])
        self.assertEqual(fail, [g.WAITING + "needs `risk:approve` (money paths: lab/trading/live.py)"])
        self.assertIn("risk notice: terminal/scheduler.py, Dockerfile (no verdict required)", notes)
        fail, notes = g.evaluate(pr(["risk:approve"]), files, [commit("a")], [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(fail, [])
        self.assertIn("RISK APPROVE at aaaaaaa", notes)
        self.assertIn("risk notice: terminal/scheduler.py, Dockerfile (no verdict required)", notes)

    def test_release_and_back_merge_prs_print_no_notice(self):
        fail, notes = g.evaluate(pr(["release"], base="main", head="release/candidate"), ["terminal/service.py"],
                                 [commit("a")], [])
        self.assertEqual(fail, [])
        self.assertFalse(any(n.startswith(g.NOTICE) for n in notes), notes)
        fail, notes = g.evaluate(pr(["release"], base="develop", head="main"), ["terminal/service.py"], [commit("a")], [])
        self.assertEqual(fail, [])
        self.assertFalse(any(n.startswith(g.NOTICE) for n in notes), notes)

    def test_main_prints_the_notice_and_passes(self):
        orig, out = g.fetch, io.StringIO()
        try:
            g.fetch = lambda repo, n: (pr(), ["terminal/service.py", "ops/release.sh", FRAGMENT], [commit("a")], [])
            with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}):
                self.assertEqual(g.main(["7", "--repo", "o/r"]), g.EXIT_PASS)
        finally:
            g.fetch = orig
        text = out.getvalue()
        self.assertIn("## review-gates: PASS (#7 backend/x -> develop)", text)
        self.assertIn("\n- risk notice: terminal/service.py, ops/release.sh (no verdict required)", text)
        self.assertNotIn("ok: risk notice", text)
        self.assertIn("\n- ok: no money paths touched: no verdict required (QA on demand)", text)


class WaitingIsPending(unittest.TestCase):
    """The `review-gates` status is pending, not red, while a PR only waits for its risk reviewer (no failure
    notification); every other failure stays red."""

    def test_outcome(self):
        self.assertEqual(g.outcome([]), "success")
        self.assertEqual(g.outcome([g.WAITING + "needs `risk:approve` (money paths: lab/trading/live.py)"]), "pending")
        self.assertEqual(g.outcome([g.WAITING + "a", g.WAITING + "b"]), "pending")
        self.assertEqual(g.outcome([g.WAITING + "a", "code changed without a changelog entry"]), "failure")
        self.assertEqual(g.outcome(["`risk:block` is set"]), "failure")

    def test_missing_and_stale_verdicts_wait(self):
        cases = [(pr(), [commit("a")], []),                                            # no label
                 (pr(["risk:approve"]), [commit("a")], []),                            # label, no verdict
                 (pr(["risk:approve"]), [commit("a")], [verdict("RISK APPROVE 1234567")]),       # foreign sha
                 (pr(["risk:approve"]), [commit("a"), {**commit("b"), "parents": ["a" * 40]}],  # code after it
                  [verdict("RISK APPROVE aaaaaaa")])]
        for p, commits, comments in cases:
            fail, _ = g.evaluate(p, LIVE, commits, comments)
            self.assertTrue(fail and all(f.startswith(g.WAITING) for f in fail), (p, fail))
            self.assertEqual(g.outcome(fail), "pending")
        # a merge after the verdict that rewrote a money file waits for a re-review too
        fail, _ = g.evaluate(pr(["risk:approve"]), LIVE + [f"lab/trading/live.py {g.MERGED_AFTER} RISK verdict)"],
                             [commit("a"), {"sha": "m" * 40, "parents": ["a" * 40, "d" * 40], "message": "Merge"}],
                             [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(g.outcome(fail), "pending", fail)

    def test_real_failures_stay_red_even_while_waiting(self):
        blocked = g.evaluate(pr(["risk:block"]), LIVE, [commit("a")], [])[0]
        self.assertEqual(g.outcome(blocked), "failure")
        block_verdict = g.evaluate(pr(["risk:approve"]), LIVE, [commit("a")], [verdict("RISK BLOCK aaaaaaa")])[0]
        self.assertEqual(g.outcome(block_verdict), "failure")
        release = g.evaluate(pr([], base="main", head="release/candidate"), ["lab/trading/live.py"], [commit("a")], [])[0]
        self.assertEqual(g.outcome(release), "failure")
        many = [commit(f"{i:040x}") for i in range(250)]
        self.assertEqual(g.outcome(g.evaluate(pr(), BRIEF, many, [])[0]), "failure")

    def test_structural_failures_stay_red_even_on_a_money_path_waiting_for_risk(self):
        # QA of #128: each non-waiting failure keeps the status red, alone or next to a waiting risk verdict.
        fail, _ = g.evaluate(pr([], base="main", head="release/candidate"), LIVE, [commit("a")], [])
        self.assertTrue(any("needs the `release` label" in f for f in fail), fail)
        self.assertEqual(g.outcome(fail), "failure")
        # #1636: a feature PR into main waiting only for risk is pending
        fail, _ = g.evaluate(pr([], base="main", head="backend/hotfix"), LIVE, [commit("a")], [])
        self.assertEqual(g.outcome(fail), "pending", fail)
        back = g.evaluate(pr([], base="develop", head="main"), ["docs/reviews/x.md"], [commit("r", "Review")], [])[0]
        self.assertEqual(g.outcome(back), "failure")
        many = [commit(f"{i:040x}") for i in range(250)]
        fail, _ = g.evaluate(pr(), LIVE, many, [])            # waits for risk AND cannot check every commit
        self.assertTrue(any(f.startswith(g.WAITING) for f in fail), fail)
        self.assertEqual(g.outcome(fail), "failure")
        fail, _ = g.evaluate(pr(), LIVE, [commit(f"{i:040x}") for i in range(249)], [])   # 249: only waiting
        self.assertEqual(g.outcome(fail), "pending", fail)
        # ops/verdict.sh swaps risk:approve for risk:block on a BLOCK: red, whatever the verdict comment says
        fail, _ = g.evaluate(pr(["risk:block"]), LIVE, [commit("a")], [verdict("RISK BLOCK aaaaaaa")])
        self.assertEqual(g.outcome(fail), "failure")
        fail, _ = g.evaluate(pr(["risk:block", "risk:approve"]), LIVE, [commit("a")], [verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual(g.outcome(fail), "failure")

    def test_a_verdict_flips_pending_to_success(self):
        # ops/verdict.sh comments the verdict, then (re)sets the label; the label event re-runs the gate.
        before, _ = g.evaluate(pr(), LIVE, [commit("a")], [])
        after, _ = g.evaluate(pr(["risk:approve"]), LIVE, [commit("a")], ["evidence\n\n" + verdict("RISK APPROVE aaaaaaa")])
        self.assertEqual((g.outcome(before), g.outcome(after)), ("pending", "success"))

    def test_the_exit_code_carries_the_state(self):
        orig = g.fetch
        try:
            for fetched, code in (((pr(), BRIEF, [commit("a")], []), 0), ((pr(), LIVE, [commit("a")], []), 3),
                                  ((pr(["qa:block"]), LIVE, [commit("a")], []), 1)):
                g.fetch = lambda repo, n, f=fetched: f
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(g.main(["7", "--repo", "o/r"]), code, fetched)
        finally:
            g.fetch = orig


class NoFragmentNoTrailer(unittest.TestCase):
    """Owner 2026-11-22 (simplification 9a): no changelog fragment and no `Role:` trailer is asked of any PR; the
    release writes CHANGELOG.md from PR titles. The risk verdict on money paths is unchanged."""

    BARE = "fix(x): a change\n\nCo-Authored-By: A <a@b>"   # no Role: trailer, no fragment anywhere in the PR

    def test_code_without_a_fragment_or_trailer_passes(self):
        for code in ("lab/desk/brief.py", "terminal/static/desk.js", "ops/release.sh", "Dockerfile", ".dockerignore",
                     "requirements.txt", "requirements-test.txt", "terminal/service.py"):
            fail, _ = g.evaluate(pr(), [code], [commit("a", self.BARE)], [])
            self.assertEqual((fail, g.outcome(fail)), ([], "success"), code)
        fail, _ = g.evaluate(pr(), ["lab/desk/brief.py"], [commit("a", "single paragraph"), commit("b", "x\n\ny")], [])
        self.assertEqual(fail, [])

    def test_a_money_path_still_waits_for_risk_and_passes_with_it(self):
        for files in (["lab/trading/live.py"], [".github/workflows/ci.yml"], ["ops/review_gates.py"]):
            fail, _ = g.evaluate(pr(), files, [commit("a", self.BARE)], [])
            self.assertEqual(fail, [g.WAITING + f"needs `risk:approve` (money paths: {files[0]})"], files)
            self.assertEqual(g.outcome(fail), "pending", files)
            fail, _ = g.evaluate(pr(["risk:approve"]), files, [commit("a", self.BARE)], [verdict("RISK APPROVE aaaaaaa")])
            self.assertEqual((fail, g.outcome(fail)), ([], "success"), files)

    def test_the_helpers_are_gone(self):
        for name in ("code_files", "has_changelog", "has_role_trailer", "CHANGELOG_CODE", "FRAGMENT", "ROLE"):
            self.assertFalse(hasattr(g, name), name)


if __name__ == "__main__":
    unittest.main()


class GhRetry(unittest.TestCase):
    """#2205: one dropped GitHub API call must not fail the whole gate; a 404 still fails at once."""

    def run_with(self, results):
        seq = iter(results)

        def fake(*a, **k):
            code, err = next(seq)
            return mock.Mock(returncode=code, stdout='{"n": 1}' if code == 0 else "", stderr=err)
        with mock.patch.object(g.subprocess, "run", side_effect=fake) as run, mock.patch.object(g.time, "sleep"):
            try:
                return g._gh("api", "x"), run.call_count, None
            except RuntimeError as e:
                return None, run.call_count, str(e)

    def test_a_transient_failure_is_retried(self):
        out, calls, err = self.run_with([(1, "HTTP 502: Bad Gateway"), (0, "")])
        self.assertEqual((out, calls, err), ({"n": 1}, 2, None))

    def test_a_404_fails_at_once_and_names_stderr(self):
        out, calls, err = self.run_with([(1, "gh: Not Found (HTTP 404)")])
        self.assertEqual(calls, 1)
        self.assertIn("HTTP 404", err)

    def test_it_gives_up_after_the_last_attempt(self):
        out, calls, err = self.run_with([(1, "connection reset")] * g.GH_ATTEMPTS)
        self.assertEqual(calls, g.GH_ATTEMPTS)
        self.assertIn("connection reset", err)


class TextEncoding(unittest.TestCase):
    """2026-11-11: the release's re-gate of #2174 crashed on Windows (cp1252) writing a money file that holds a
    non-ASCII character into three_way's temp files, which read as a failed verdict. Every text open names UTF-8."""

    def test_every_text_open_and_subprocess_names_its_encoding(self):
        import ast
        tree = ast.parse(Path(g.__file__).read_text(encoding="utf-8"))
        missing = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            kw = {k.arg for k in node.keywords}
            mode = node.args[1] if len(node.args) > 1 else None
            binary = isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value
            if name == "open" and not binary and "encoding" not in kw:
                missing.append(f"open at line {node.lineno}")
            if name == "run" and "text" in kw and "encoding" not in kw:
                missing.append(f"subprocess.run at line {node.lineno}")
        self.assertEqual(missing, [])

    def test_three_way_merges_non_ascii_text(self):
        base = "a\nmid ≈ 1\nz\n"
        ours = base.replace("a\n", "a2\n")
        theirs = base.replace("z\n", "z2\n")
        self.assertEqual(g.three_way(ours, base, theirs), "a2\nmid ≈ 1\nz2\n")
