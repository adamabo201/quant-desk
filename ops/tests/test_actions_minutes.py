import unittest

from ops.github import actions_minutes as am


def job(name, start, end, conclusion="success"):
    return {"name": name, "started_at": start, "completed_at": end, "conclusion": conclusion}


RUNS = [
    {"id": 1, "name": "ci", "event": "push", "display_title": "desk: 2026-10-13 12:30 ideas"},
    {"id": 2, "name": "ci", "event": "pull_request", "display_title": "Desk: fills"},
    {"id": 3, "name": "ci", "event": "push", "display_title": "review: 2026-10-13 deploy"},
    {"id": 4, "name": "gates", "event": "pull_request", "display_title": "Desk: fills"},
]
JOBS = {
    1: [job("suites", "2026-10-13T12:00:00Z", "2026-10-13T12:07:30Z"), job("ops", "2026-10-13T12:00:00Z", "2026-10-13T12:03:01Z"),
        job("docker", None, None, "skipped")],
    2: [job("suites", "2026-10-13T13:00:00Z", "2026-10-13T13:08:00Z")],
    3: [job("ci", "2026-10-13T14:00:00Z", "2026-10-13T14:00:20Z"), job("changes", "2026-10-13T14:00:00Z", "2026-10-13T14:00:00Z")],
    4: [job("gates-eval", "2026-10-13T13:00:00Z", "2026-10-13T13:00:40Z")],
}


class JobMinutes(unittest.TestCase):
    def test_rounds_up_per_job_and_ignores_skipped(self):
        self.assertEqual(am.job_minutes(JOBS[1][0]), 8)
        self.assertEqual(am.job_minutes(JOBS[1][1]), 4)
        self.assertEqual(am.job_minutes(JOBS[1][2]), 0)
        self.assertEqual(am.job_minutes(JOBS[3][1]), 0)

    def test_push_kind_uses_commit_prefix(self):
        self.assertEqual(am.push_kind(RUNS[0]), "push desk")
        self.assertEqual(am.push_kind(RUNS[1]), "pull_request")
        self.assertEqual(am.push_kind({"event": "push", "display_title": "Release 2026-10-13 20:01 (#855)"}), "push Release")

    def test_runner_tier_separates_self_hosted_arm_and_x64(self):
        self.assertEqual(am.runner_tier({"labels": ["self-hosted", "gcp"]}), "self_hosted")
        self.assertEqual(am.runner_tier({"labels": ["gcp"]}), "self_hosted")
        self.assertEqual(am.runner_tier({"labels": ["ubuntu-24.04-arm"]}), "arm")
        self.assertEqual(am.runner_tier({"labels": ["ubuntu-latest"]}), "x64")
        self.assertEqual(am.runner_tier({}), "x64")


class Summary(unittest.TestCase):
    def test_totals_and_shapes(self):
        s = am.summarize(RUNS, JOBS)
        self.assertEqual(s["total_minutes"], 8 + 4 + 8 + 1 + 1)
        self.assertEqual(s["by_workflow"], {"ci": 21, "gates": 1})
        self.assertEqual(s["by_job"]["ci / suites"], {"minutes": 16, "jobs": 2})
        kinds = {(r["workflow"], r["kind"], r["shape"]): r for r in s["by_kind"]}
        self.assertEqual(kinds[("ci", "push desk", "full")]["minutes"], 12)
        self.assertEqual(kinds[("ci", "push review", "light")]["runs"], 1)
        self.assertEqual(s["full_ci_runs"], 2)
        self.assertEqual(s["full_ci_median_minutes"], 12)
        self.assertEqual((s["hosted_minutes"], s["self_hosted_minutes"]), (22, 0))

    def test_render_scales_to_a_month(self):
        text = am.render(am.summarize(RUNS, JOBS), days=5)
        self.assertIn("22 billable-equivalent minutes (~132 per 30 days", text)
        self.assertIn("push desk", text)

    def test_fetch_paginates_and_drops_skipped(self):
        calls = []

        def get(path):
            calls.append(path)
            if "/jobs" in path:
                return {"jobs": []}
            return {"workflow_runs": [{"id": 9, "conclusion": "success"}, {"id": 10, "conclusion": "skipped"}]}

        runs, jobs = am.fetch(7, repo="o/r", get=get)
        self.assertEqual([r["id"] for r in runs], [9])
        self.assertEqual(list(jobs), [9])
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
