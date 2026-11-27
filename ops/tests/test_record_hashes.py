"""The record-hashes file is append-only and a changed past value fails its check (#3263; ops/github/record_hashes.py,
.github/workflows/record-hashes.yml). Run: python -m unittest ops.tests.test_record_hashes -q."""
import hashlib
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from ops.github import record_hashes as rh

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "record-hashes.yml"


def payload(curve):
    return {"status": "ok", "curve": [list(r) for r in curve]}


CURVE = [("2026-11-02", 0.5), ("2026-11-03", -0.0001), ("2026-11-04", 1.25), ("2026-11-05", -2.0),
         ("2026-11-06", 0.1)]


class Canonical(unittest.TestCase):
    def test_the_text_and_hash_are_the_documented_ones(self):
        text = rh.canonical(rh.rows_of(payload(CURVE)), "2026-11-04")
        self.assertEqual(text, "2026-11-02,0.500\n2026-11-03,0.000\n2026-11-04,1.250\n")  # -0.000 written 0.000
        self.assertEqual(rh.line_for(rh.rows_of(payload(CURVE)), "2026-11-04"),
                         f"2026-11-04 {hashlib.sha256(text.encode()).hexdigest()} 3")

    def test_row_order_in_the_payload_does_not_matter(self):
        shuffled = payload(reversed(CURVE))
        self.assertEqual(rh.line_for(rh.rows_of(shuffled), "2026-11-06"),
                         rh.line_for(rh.rows_of(payload(CURVE)), "2026-11-06"))

    def test_a_bad_payload_is_refused(self):
        for bad in ({"status": "unavailable"}, {"status": "ok"}, {"status": "ok", "curve": [["2026-11-02", True]]},
                    {"status": "ok", "curve": [["11/02/2026", 1.0]]},
                    {"status": "ok", "curve": [["2026-11-02", 1.0], ["2026-11-02", 2.0]]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rh.rows_of(bad)

    def test_the_cap_matches_the_service(self):
        # service.py and its view_*.py parts (#2491: the constant lives in view_public.py since the split's S6)
        text = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "terminal").glob("view_*.py")))
        text += "\n" + (ROOT / "terminal" / "service.py").read_text(encoding="utf-8")
        cap = int(re.search(r"^PUBLIC_RECORD_POINTS = (\d+)", text, re.M).group(1))
        self.assertEqual(rh.PUBLIC_RECORD_POINTS, cap)


class AppendOnly(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "curve-sha256.txt"

    def run_day(self, curve, today):
        return rh.append(self.path, payload(curve), today)

    def test_one_settled_line_a_day_and_none_twice(self):
        code, _ = self.run_day(CURVE[:3], date(2026, 11, 6))   # settled: on or before 11-04
        self.assertEqual(code, 0)
        self.assertEqual(self.path.read_text().splitlines()[0].split()[::2], ["2026-11-04", "3"])
        before = self.path.read_text()
        code, msg = self.run_day(CURVE[:3], date(2026, 11, 6))
        self.assertEqual((code, self.path.read_text()), (0, before))
        self.assertIn("no new settled day", msg)
        code, _ = self.run_day(CURVE, date(2026, 11, 8))        # settled: on or before 11-06
        self.assertEqual(code, 0)
        text = self.path.read_text()
        self.assertTrue(text.startswith(before))                # appended, never rewritten
        self.assertEqual(text.splitlines()[1].split()[::2], ["2026-11-06", "5"])

    def test_a_day_newer_than_the_settle_lag_is_not_hashed(self):
        code, msg = self.run_day(CURVE[:1], date(2026, 11, 3))
        self.assertEqual((code, self.path.exists()), (0, False))
        self.assertIn("newest settled None", msg)

    def test_a_changed_past_value_changes_its_hash_and_fails_the_check(self):
        self.run_day(CURVE[:3], date(2026, 11, 6))
        before = self.path.read_text()
        changed = [CURVE[0], ("2026-11-03", 0.002), *CURVE[2:]]
        self.assertNotEqual(rh.line_for(rh.rows_of(payload(changed)), "2026-11-04"), before.strip())
        code, msg = self.run_day(changed, date(2026, 11, 8))
        self.assertEqual(code, 1)
        self.assertIn("line 1:", msg)
        self.assertEqual(self.path.read_text(), before)         # nothing appended on a mismatch

    def test_a_dropped_or_inserted_day_fails_the_check(self):
        self.run_day(CURVE[:3], date(2026, 11, 6))
        for curve in ([CURVE[0], *CURVE[2:]], [("2026-11-01", 0.0), *CURVE]):
            with self.subTest(curve=curve):
                self.assertEqual(self.run_day(curve, date(2026, 11, 8))[0], 1)

    def test_an_edited_reordered_or_malformed_line_fails_the_check(self):
        self.run_day(CURVE[:3], date(2026, 11, 6))
        self.run_day(CURVE, date(2026, 11, 8))
        good = self.path.read_text().splitlines()
        edited = good[0][:-1] + "4"                              # the session count changed
        for lines in ([edited, good[1]], [good[1], good[0]], [good[0], good[1] + " "], [good[0], good[0]]):
            with self.subTest(lines=lines):
                self.assertTrue(rh.check(lines, rh.rows_of(payload(CURVE)))[0])
        self.assertEqual(rh.check(good, rh.rows_of(payload(CURVE))), ([], 0))

    def test_a_file_without_a_final_newline_is_refused(self):
        self.path.write_text("2026-11-04 " + "0" * 64 + " 3")
        with self.assertRaises(ValueError):
            self.run_day(CURVE, date(2026, 11, 8))

    def test_lines_whose_rows_left_the_capped_window_are_skipped_not_failed(self):
        days = [date.fromordinal(date(2026, 1, 1).toordinal() + i).isoformat() for i in range(rh.PUBLIC_RECORD_POINTS + 1)]
        full = [(d, i / 10) for i, d in enumerate(days)]
        old = rh.line_for(full[:-1], days[-2])                  # written while the first day was still served
        self.assertEqual(rh.check([old], full[1:]), ([], 1))    # the cap dropped the first day: out of window
        short = full[1:-1]                                      # below the cap, a missing row is a failure
        self.assertTrue(rh.check([old], short)[0])


class Workflow(unittest.TestCase):
    """The workflow's rights stay minimal: one write scope, GitHub-hosted, no secret, pushes only record-hashes."""

    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_rights_are_contents_write_only_on_a_hosted_runner(self):
        self.assertEqual(set(re.findall(r"^\s+([a-z-]+): write\b", self.text, re.M)), {"contents"})
        self.assertIn("\npermissions:\n  contents: read\n", self.text)
        self.assertNotRegex(self.text, r"secrets|id-token|environment|pull_request_target|workflow_run|write-all")
        self.assertEqual(set(re.findall(r"runs-on:\s*(\S+)", self.text)), {"ubuntu-24.04-arm"})
        for uses in re.findall(r"uses:\s*(\S+)", self.text):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")

    def test_it_pushes_only_the_record_hashes_branch_fast_forward(self):
        pushes = re.findall(r"git push[^\n]*", self.text)
        self.assertEqual(pushes, ["git push origin HEAD:refs/heads/record-hashes"])
        self.assertNotIn("--force", self.text)
        self.assertIn("ref: record-hashes", self.text)
        self.assertIn("persist-credentials: false", self.text)   # the script checkout holds no token

    def test_no_other_workflow_asks_for_contents_write(self):
        # Risk review of #3363: the branch's push ruleset exempts the whole GitHub Actions app, so this workflow must
        # stay the only one whose token can write contents (and so fast-forward record-hashes).
        writers = {p.name for p in WORKFLOW.parent.glob("*.yml")
                   if re.search(r"^\s+contents:\s*write\b|write-all", p.read_text(encoding="utf-8"), re.M)}
        self.assertEqual(writers, {"record-hashes.yml"})

    def test_the_branch_is_never_pruned_and_has_its_rulesets(self):
        from ops.github import prune_branches
        self.assertIn("record-hashes", prune_branches.PROTECTED)
        rulesets = (ROOT / "ops" / "github" / "rulesets.sh").read_text(encoding="utf-8")
        self.assertIn('[{"type": "deletion"}, {"type": "non_fast_forward"}]\' "[]"', rulesets)
        self.assertIn('"actor_id": \'$ACTIONS\', "actor_type": "Integration"', rulesets)

    def test_it_refuses_a_commit_that_removes_or_changes_a_line(self):
        self.assertIn("git show HEAD:curve-sha256.txt | cmp -s - <(head -c \"$size\" curve-sha256.txt)", self.text)
        self.assertIn('[ "$(git diff --cached --name-only)" != "curve-sha256.txt" ]', self.text)
        self.assertIn("run: python3 ../desk/ops/github/record_hashes.py append curve-sha256.txt\n", self.text)


if __name__ == "__main__":
    unittest.main()
