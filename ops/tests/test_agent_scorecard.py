"""ops/github/agent_scorecard.py on a recorded-shape fixture: five PRs, their trailers, their ci runs, one revert."""
import datetime as dt
import unittest

from ops.github import agent_scorecard as sc

FLD, REC = sc.FLD, sc.REC
SINCE = dt.datetime(2026, 11, 1, tzinfo=dt.timezone.utc)
TRAIL = "\n\nRole: {role}\nCo-Authored-By: {model} <noreply@example.invalid>"


def commit(sha, parents, at, message):
    return f"{sha}{FLD}{' '.join(parents)}{FLD}{at}{FLD}{message}{REC}\n"


# develop's first-parent line, newest first: m5 (revert), m4 ... m1, base. Each PR branch starts at the line.
LOG = "".join([
    commit("m6", ["m5", "x6"], "2026-11-06T10:00:00+01:00", "Revert \"feat: b (#2)\" (#6)\n\nRole: backend-engineer"),
    commit("x6", ["m5"], "2026-11-06T09:00:00Z", "Revert \"feat: b (#2)\"" + TRAIL.format(role="backend-engineer",
                                                                                          model="Model A")),
    commit("m5", ["m4", "fc"], "2026-11-05T10:00:00Z", "Back-merge main into develop after #4 (#7)"),
    commit("fc", ["m4"], "2026-11-05T09:00:00Z", "Release"),
    commit("m4", ["m3", "e1"], "2026-11-04T10:00:00Z", "docs: e, no trailer (#5)"),
    commit("e1", ["m3"], "2026-11-04T09:00:00Z", "docs: e"),
    commit("m3", ["m2", "d2"], "2026-11-03T10:00:00Z", "fix: d (#4)"),
    commit("d2", ["d1", "m2"], "2026-11-03T09:30:00Z", "Merge develop" + TRAIL.format(role="ai-engineer",
                                                                                    model="Model B")),
    commit("d1", ["m2"], "2026-11-03T09:00:00Z", "fix: d" + TRAIL.format(role="ai-engineer", model="Model B")),
    commit("m2", ["m1", "b1"], "2026-11-02T10:00:00Z", "feat: b (#2)"),
    commit("b1", ["m1"], "2026-11-02T09:00:00Z", "feat: b" + TRAIL.format(role="backend-engineer", model="Model A")),
    commit("m1", ["m0", "a2"], "2026-11-01T10:00:00Z", "Merge pull request #1 from x/a"),
    commit("a2", ["a1"], "2026-11-01T09:30:00Z", "fix: a again" + TRAIL.format(role="backend-engineer",
                                                                             model="Model A")),
    commit("a1", ["m0"], "2026-11-01T09:00:00Z", "feat: a" + TRAIL.format(role="backend-engineer", model="Model A")),
    commit("m0", ["old", "z1"], "2026-10-20T10:00:00Z", "feat: before the window (#0)"),
])
LINE = ["m6", "m5", "m4", "m3", "m2", "m1", "m0"]


def run(sha, at, conclusion):
    return {"head_sha": sha, "created_at": at, "conclusion": conclusion}


RUNS = [
    run("a1", "2026-11-01T09:01:00Z", "failure"),     # PR 1: red first, then fixed: not first pass, rework 1
    run("a2", "2026-11-01T09:31:00Z", "success"),
    run("b1", "2026-11-02T09:01:00Z", "skipped"),     # PR 2: a draft's skipped run does not count
    run("b1", "2026-11-02T09:05:00Z", "success"),
    run("d1", "2026-11-03T09:01:00Z", "cancelled"),   # PR 4: cancelled ignored; green first
    run("d2", "2026-11-03T09:31:00Z", "success"),
    run("zz", "2026-11-03T09:31:00Z", "failure"),     # another branch's run
]


class Scorecard(unittest.TestCase):
    def setUp(self):
        commits = sc.parse_log(LOG)
        self.prs = sc.merged_prs(commits, LINE, SINCE)
        self.rows = {r["pr"]: r for r in sc.score(self.prs, RUNS, sc.reverted(commits, SINCE))}

    def test_prs_are_develop_merges_in_the_window(self):
        self.assertEqual([p["pr"] for p in self.prs], [6, 5, 4, 2, 1])  # no back-merge, nothing before SINCE
        self.assertEqual(next(p for p in self.prs if p["pr"] == 4)["shas"], ["d2", "d1"])

    def test_trailers_give_role_and_model(self):
        self.assertEqual((self.rows[1]["role"], self.rows[1]["model"]), ("backend-engineer", "Model A"))
        self.assertEqual((self.rows[4]["role"], self.rows[4]["model"]), ("ai-engineer", "Model B"))
        self.assertEqual((self.rows[5]["role"], self.rows[5]["model"]), ("unknown", "unknown"))

    def test_first_pass_rework_and_reverts(self):
        self.assertEqual((self.rows[1]["first_pass"], self.rows[1]["rework"]), (False, 1))
        self.assertEqual((self.rows[2]["first_pass"], self.rows[2]["rework"], self.rows[2]["reverted"]),
                         (True, 0, True))
        self.assertEqual((self.rows[4]["first_pass"], self.rows[4]["rework"]), (True, 0))
        self.assertIsNone(self.rows[5]["first_pass"])

    def test_grouped_by_role_and_model(self):
        s = sc.summarize(list(self.rows.values()), 30)
        backend = next(g for g in s["by_role"] if g["role"] == "backend-engineer")
        self.assertEqual({k: backend[k] for k in ("prs", "with_ci", "first_pass_pct", "reverts")},
                         {"prs": 3, "with_ci": 2, "first_pass_pct": 50, "reverts": 1})
        unknown = next(g for g in s["by_model"] if g["model"] == "unknown")
        self.assertIsNone(unknown["first_pass_pct"])
        text = sc.render(s)
        self.assertIn("5 PRs merged into develop", text)
        self.assertIn("By model:", text)

    def test_runs_are_listed_per_day(self):
        asked = []

        def get(path):
            asked.append(path)
            return {"workflow_runs": [{"n": 1}] * (100 if len(asked) == 1 else 3)}
        runs = sc.fetch_runs(dt.date(2026, 11, 1), dt.date(2026, 11, 2), repo="o/r", get=get)
        self.assertEqual(len(runs), 106)
        self.assertEqual(len(asked), 3)  # day one took two pages
        self.assertIn("created=2026-11-02", asked[-1])


if __name__ == "__main__":
    unittest.main()
