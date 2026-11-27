"""The pipeline map (docs/architecture/pipeline.md "Workflows") tells the truth about every workflow (#2973, pipelines
plan P1; run: python -m unittest discover -s ops/tests -p 'test_*.py' -q, the `ops` job in `ci`).

The map had drifted in six places with no check (render-smoke "against fixtures", hygiene without tflint, the gate's
"every 15 minutes", the required checks counted as two). This holds its five factual columns to the files: the
Workflow column is the set of `.github/workflows/*.yml`; Trigger names each `on:` event in backticks and no other;
Runner reads `GitHub ARM` exactly when every job runs on a literal `ubuntu-24.04-arm`; Writes is the set of `: write`
scopes the file grants; the rows whose Gate is `required` name exactly the contexts in `ops/github/rulesets.sh`.
The prose columns stay prose. Text-based like the other workflow tests (PyYAML is not a dependency), reusing
`workflow_jobs` and the `on:` reader of `test_review_gates.py`.
"""
import re
import unittest
from pathlib import Path

from ops.tests import test_review_gates as rg

ROOT = Path(__file__).resolve().parents[2]
MAP = ROOT / "docs" / "architecture" / "pipeline.md"
WORKFLOWS = ROOT / ".github" / "workflows"
RULESETS = ROOT / "ops" / "github" / "rulesets.sh"
COLUMNS = ["Workflow", "Trigger", "Runner", "Writes", "Gate", "What it does and protects"]
GATES = ("required", "advisory", "manual", "none")
ARM = "ubuntu-24.04-arm"
# The events a workflow's `on:` may name (GitHub's "Events that trigger workflows"); a backticked word in a Trigger
# cell that is one of these must be one of the file's events.
EVENTS = {
    "branch_protection_rule", "check_run", "check_suite", "create", "delete", "deployment", "deployment_status",
    "discussion", "discussion_comment", "fork", "gollum", "issue_comment", "issues", "label", "merge_group",
    "milestone", "page_build", "public", "pull_request", "pull_request_review", "pull_request_review_comment",
    "pull_request_target", "push", "registry_package", "release", "repository_dispatch", "schedule", "status",
    "watch", "workflow_call", "workflow_dispatch", "workflow_run",
}


class _Text:
    """Stands in for the workflows folder so test_review_gates' `on:` reader (`self.WF / name`) reads one text."""

    def __init__(self, text):
        self.WF, self.text = self, text

    def __truediv__(self, name):
        return self

    def read_text(self):
        return self.text


def table(text):
    """{workflow file: {column: cell}} of the map's Workflows table; raises if the header is not COLUMNS."""
    section = text[text.index("\n## Workflows\n") + 1:]
    section = section[:section.index("\n## ")]
    lines = [line for line in section.splitlines() if line.startswith("|")]
    header = [c.strip() for c in lines[0].strip("|").split("|")]
    if header != COLUMNS:
        raise ValueError(f"columns {header} are not {COLUMNS}")
    rows = {}
    for line in lines[2:]:
        cells = dict(zip(COLUMNS, (c.strip() for c in line.strip("|").split("|"))))
        rows[cells["Workflow"].strip("`")] = cells
    return rows


def ticks(cell):
    return set(re.findall(r"`([^`]+)`", cell))


def events(text):
    on = rg.PushRunsWaitForCi.triggers(_Text(text), "")
    return set(re.findall(r"^  ([a-z_]+):", on, re.M))


def runners(text):
    return [m.group(1).strip() for job in rg.workflow_jobs(text).values()
            for m in [re.search(r"^    runs-on: ([^#\n]+)", job, re.M)] if m]


def writes(text):
    return set(re.findall(r"^\s+([a-z-]+): write\b", text, re.M))


def contexts(rulesets):
    return set(re.findall(r'\{"context": "([^"]+)"', rulesets))


def problems(map_text, workflows, rulesets):
    """What in the map disagrees with the workflows ({file name: text}) and the rulesets script, or nothing."""
    try:
        rows = table(map_text)
    except ValueError as e:
        return [str(e)]
    out = []
    if set(rows) != set(workflows):
        out.append(f"rows {sorted(set(rows) ^ set(workflows))} differ from .github/workflows/")
    required = set()
    for name, text in sorted(workflows.items()):
        row = rows.get(name)
        if row is None:
            continue
        named = ticks(row["Trigger"]) & EVENTS
        if named != events(text):
            out.append(f"{name}: Trigger names {sorted(named)}, its on: has {sorted(events(text))}")
        arm = bool(runners(text)) and all(r == ARM for r in runners(text))
        if (row["Runner"] == "GitHub ARM") != arm:
            out.append(f"{name}: Runner {row['Runner']!r}, its runs-on {runners(text)}")
        granted = set() if row["Writes"] == "none" else ticks(row["Writes"])
        if granted != writes(text):
            out.append(f"{name}: Writes {sorted(granted)}, the file grants {sorted(writes(text))}")
        gate = row["Gate"].split(":")[0]
        if gate not in GATES:
            out.append(f"{name}: Gate {row['Gate']!r} is not one of {GATES}")
        if gate == "required":
            required |= ticks(row["Gate"])
    if required != contexts(rulesets):
        out.append(f"the required rows name {sorted(required)}, the rulesets {sorted(contexts(rulesets))}")
    return out


class PipelineMap(unittest.TestCase):
    def setUp(self):
        self.map = MAP.read_text()
        self.workflows = {p.name: p.read_text() for p in sorted(WORKFLOWS.glob("*.yml"))}
        self.rulesets = RULESETS.read_text()

    def check(self, map_text=None, workflows=None, rulesets=None):
        return problems(self.map if map_text is None else map_text,
                        self.workflows if workflows is None else workflows,
                        self.rulesets if rulesets is None else rulesets)

    def row(self, name):
        return next(line for line in self.map.splitlines() if line.startswith(f"| `{name}` |"))

    def edit_row(self, name, old, new):
        line = self.row(name)
        self.assertIn(old, line)
        return self.map.replace(line, line.replace(old, new, 1))

    def edit_file(self, name, old, new):
        self.assertIn(old, self.workflows[name])
        return {**self.workflows, name: self.workflows[name].replace(old, new, 1)}

    def test_the_map_matches_the_workflows_and_the_rulesets(self):
        self.assertEqual(self.check(), [])

    def test_the_readers_see_what_the_files_say(self):
        # The parsers themselves, on files whose answers are known, so an empty set never passes by accident.
        self.assertEqual(contexts(self.rulesets), {"ci", "suites", "service", "ops", "docker", "review-gates"})
        self.assertEqual(events(self.workflows["gates.yml"]),
                         {"pull_request", "workflow_run", "workflow_dispatch", "schedule"})
        self.assertEqual(writes(self.workflows["gates.yml"]), {"statuses", "actions"})
        self.assertEqual(set(runners(self.workflows["deploy.yml"])), {ARM})
        self.assertEqual(len(runners(self.workflows["ci.yml"])), 6)

    def test_a_broken_map_or_workflow_fails(self):
        ci_scopes = "permissions:\n  contents: read\n"
        broken = {
            # (a) one row per workflow file, no row for a file that is gone, the columns as named
            "a row dropped": dict(map_text=self.map.replace(self.row("alerts.yml") + "\n", "")),
            "a workflow without a row": dict(workflows={**self.workflows, "new.yml": self.workflows["alerts.yml"]}),
            "a column renamed": dict(map_text=self.map.replace("| Runner | Writes |", "| Runs on | Writes |")),
            # (b) Trigger names each on: event and no other
            "an event left out": dict(map_text=self.edit_row("gates.yml", "`schedule`", "schedule")),
            "an event the file lacks": dict(map_text=self.edit_row("deploy.yml", "`push`", "`push`, `schedule`")),
            "a new event in the file": dict(workflows=self.edit_file(
                "deploy.yml", "  workflow_dispatch:\n", "  schedule:\n    - cron: '0 0 * * *'\n  workflow_dispatch:\n")),
            # (c) Runner says GitHub ARM exactly when every job runs on a literal ubuntu-24.04-arm
            "an ARM job moved to the PC": dict(workflows=self.edit_file(
                "deploy.yml", "runs-on: ubuntu-24.04-arm", "runs-on: pc")),
            "a PC job called ARM": dict(map_text=self.edit_row("ci.yml", "| PC |", "| GitHub ARM |")),
            # (d) Writes is the set of `: write` scopes, top level or per job
            "a scope granted": dict(workflows=self.edit_file("ci.yml", ci_scopes, ci_scopes + "  issues: write\n")),
            "a scope left out": dict(map_text=self.edit_row("deploy.yml", "`id-token`, `issues`", "`id-token`")),
            "a job-level scope granted": dict(workflows=self.edit_file(
                "gates.yml", "      actions: write\n", "      actions: write\n      contents: write\n")),
            # (e) the required rows name exactly the rulesets' contexts
            "a required check left out": dict(map_text=self.edit_row("ci.yml", ", `docker`", "")),
            "an advisory check called required": dict(map_text=self.edit_row(
                "hygiene.yml", "| advisory |", "| required: `hygiene` |")),
            "a context added to the rulesets": dict(rulesets=self.rulesets.replace(
                '{"context": "ci",', '{"context": "terraform", "integration_id": $ACTIONS},\n{"context": "ci",', 1)),
            "an unknown gate": dict(map_text=self.edit_row("alerts.yml", "| none |", "| sometimes |")),
        }
        for label, change in broken.items():
            with self.subTest(label):
                self.assertNotEqual(self.check(**change), [])


if __name__ == "__main__":
    unittest.main()
