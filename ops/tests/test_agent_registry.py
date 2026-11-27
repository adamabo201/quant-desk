"""Tests for ops/github/agent_registry.py: the role agents and skills stay in sync with .claude/registry.json."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'github'))
import agent_registry as ar  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def agent(name, model="opus", skills="pr-driver", desc="Does x. Use for x.", body_lines=3):
    return f"---\nname: {name}\ndescription: {desc}\nmodel: {model}\nskills: {skills}\n---\n" + "line\n" * body_lines


def skill(name, desc="Does y. Use for y. Not for z."):
    return f"---\nname: {name}\ndescription: {desc}\n---\nReads: the PR.\nWrites: one comment.\n\n1. Step.\n"


class Sandbox:
    """A minimal repo tree: one agent, one skill, a registry and a PR template."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.reg = {
            "agents": {"backend-engineer": {"status": "active", "purpose": "p", "triggers": ["t"], "model": "opus",
                                            "skills": ["pr-driver"], "last_reviewed": "2026-10-30"}},
            "skills": {"pr-driver": {"status": "active", "purpose": "p", "triggers": ["t"], "model": "caller",
                                   "last_reviewed": "2026-10-30"}},
            "aliases": {"backend": "backend-engineer"},
        }
        self.write(".claude/agents/backend-engineer.md", agent("backend-engineer"))
        self.write(".claude/skills/pr-driver/SKILL.md", skill("pr-driver"))
        self.write(".github/pull_request_template.md", "**Role:** <!-- backend-engineer -->\n")
        self.save()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def save(self):
        self.write(".claude/registry.json", json.dumps(self.reg))

    def problems(self):
        self.save()
        return ar.check(self.root)


class Check(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)

    def assertProblem(self, fragment):
        found = self.box.problems()
        self.assertTrue(any(fragment in p for p in found), f"{fragment!r} not in {found}")

    def test_a_tree_in_sync_passes(self):
        self.assertEqual(self.box.problems(), [])

    def test_an_agent_file_without_an_entry_fails(self):
        self.box.write(".claude/agents/devops-engineer.md", agent("devops-engineer"))
        self.assertProblem(".claude/agents/devops-engineer.md: no entry")

    def test_a_skill_file_without_an_entry_fails(self):
        self.box.write(".claude/skills/new/SKILL.md", skill("new"))
        self.assertProblem(".claude/skills/new/SKILL.md: no entry")

    def test_a_skill_named_after_a_harness_built_in_fails(self):
        # 2026-11-24: roles that preloaded the repo's `steward` got Claude Code's own /steward and exited with no work.
        known = "steward ship code-review simplify loop schedule run init security-review update-config"
        self.assertLessEqual(set(known.split()), ar.HARNESS_BUILTINS)
        self.box.write(".claude/skills/steward/SKILL.md", skill("steward"))
        self.box.reg["skills"]["steward"] = dict(self.box.reg["skills"]["pr-driver"])
        self.assertProblem("skill steward: named after a Claude Code built-in command")

    def test_a_skill_without_its_reads_and_writes_contract_fails(self):
        self.box.write(".claude/skills/pr-driver/SKILL.md", skill("pr-driver").replace("Reads: the PR.\n", ""))
        self.assertProblem(".claude/skills/pr-driver/SKILL.md: no `Reads:` line")
        self.box.write(".claude/skills/pr-driver/SKILL.md", skill("pr-driver").replace(" one comment.", ""))
        self.assertProblem(".claude/skills/pr-driver/SKILL.md: no `Writes:` line")

    def test_an_active_entry_without_a_file_fails(self):
        self.box.reg["skills"]["ghost"] = dict(self.box.reg["skills"]["pr-driver"])
        self.assertProblem("skill ghost: active in the registry but has no file")

    def test_a_retired_entry_must_name_its_replacement_and_have_no_file(self):
        self.box.reg["agents"]["backend-engineer"]["status"] = "retired"
        found = self.box.problems()
        self.assertTrue(any("lacks replaced_by" in p for p in found), found)
        self.assertTrue(any("retired in the registry but" in p for p in found), found)

    def test_model_and_skills_must_match_the_frontmatter(self):
        self.box.write(".claude/agents/backend-engineer.md", agent("backend-engineer", model="sonnet", skills="deploy"))
        found = self.box.problems()
        self.assertTrue(any("frontmatter model 'sonnet' != registry 'opus'" in p for p in found), found)
        self.assertTrue(any("frontmatter skills ['deploy'] != registry ['pr-driver']" in p for p in found), found)
        self.assertTrue(any("preloads skill 'deploy', which is not an active skill" in p for p in found), found)

    def test_a_skill_description_must_say_when_not_to_use_it(self):
        self.box.write(".claude/skills/pr-driver/SKILL.md", skill("pr-driver", desc="Does y. Use for y."))
        self.assertProblem("('Not for' missing)")

    def test_an_agent_body_over_the_limit_fails(self):
        self.box.write(".claude/agents/backend-engineer.md", agent("backend-engineer", body_lines=ar.MAX_AGENT_BODY + 1))
        self.assertProblem(f"body is {ar.MAX_AGENT_BODY + 1} lines")

    def test_an_alias_may_point_at_a_retired_role(self):
        self.box.reg["agents"]["venue-engineer"] = {"status": "retired", "purpose": "p", "replaced_by": "backend-engineer",
                                                    "last_reviewed": "2026-10-30"}
        self.box.reg["aliases"]["venue"] = "venue-engineer"
        self.assertEqual(self.box.problems(), [])

    def test_an_alias_must_point_at_an_agent(self):
        self.box.reg["aliases"]["x"] = "nobody"
        self.assertProblem("alias x: points at 'nobody'")

    def test_the_pr_template_lists_exactly_the_active_agents(self):
        self.box.write(".github/pull_request_template.md", "**Role:** <!-- backend-engineer | venue-engineer -->\n")
        self.assertProblem("Role list")

    def test_the_agent_system_map_matches_the_active_agents_and_their_preloads(self):
        head = "# W\n\n## Agent system map\nText.\n\n| Role | Preloads | Routine | Check |\n|---|---|---|---|\n"
        tail = "\nWhere state lives:\n\n| State | File |\n|---|---|\n| Plans | `x` |\n\n## Next\n"
        self.box.write("docs/process/work-as-code.md", head + "| backend-engineer | `pr-driver` | on demand | x |\n" + tail)
        self.assertEqual(self.box.problems(), [])
        self.box.write("docs/process/work-as-code.md", head + "| backend-engineer | `deploy` | on demand | x |\n"
                       "| venue-engineer | — | on demand | x |\n" + tail)
        found = self.box.problems()
        self.assertTrue(any("preloads ['deploy'] for backend-engineer" in p for p in found), found)
        self.assertTrue(any("lists 'venue-engineer'" in p for p in found), found)
        self.box.write("docs/process/work-as-code.md", head + tail)
        self.assertProblem("Agent system map has no row for backend-engineer")


class Repository(unittest.TestCase):
    """The real repository is in sync: adding or retiring a role or skill means its file and its entry together."""

    def test_the_repository_registry_is_in_sync(self):
        self.assertEqual(ar.check(ROOT), [])


if __name__ == "__main__":
    unittest.main()
