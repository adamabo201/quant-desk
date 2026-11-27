"""Guard on the context every agent session starts with (#2160).

`AGENTS.md`, `CLAUDE.md` and `.claude/STATE.md` (printed by the session-start hook) are loaded into every session, so
their size is a cost on every turn. The owner keeps the money-path and execution-safety rules always loaded, so the
cap is a ratchet at today's size, not the generic 8,000 B: lower it whenever a section moves out, never raise it
without the owner's yes in the PR body. The cost guardrails live once in `docs/reference/agent-guardrails.md`.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALWAYS_LOADED = ("AGENTS.md", "CLAUDE.md", ".claude/STATE.md")
MAX_BYTES = 15_800
STATE_MAX_BYTES = 2_500  # "Dated milestones" stays: ops/jobs/control_tower.py posts the overdue ones
GUARDRAIL_LINES = (
    "Halt if the budget is exceeded",
    "Deterministic first: if a script or `ops/jobs/` check answers it",
    "No sub-agents unless the task strictly needs one",
)


class AlwaysLoadedContext(unittest.TestCase):
    def test_total_under_cap(self):
        sizes = {name: (ROOT / name).stat().st_size for name in ALWAYS_LOADED}
        self.assertLessEqual(sum(sizes.values()), MAX_BYTES,
                             f"always-loaded context grew past {MAX_BYTES:,} B: {sizes}; move a section to its "
                             "folder or a linked doc instead of raising the cap")

    def test_state_is_a_handover(self):
        size = (ROOT / ".claude/STATE.md").stat().st_size
        self.assertLessEqual(size, STATE_MAX_BYTES, f".claude/STATE.md is {size:,} B; link to the fact's home")

    def test_guardrails_have_one_home(self):
        copies = [str(p.relative_to(ROOT))
                  for p in [*(ROOT / ".claude/agents").glob("*.md"), *(ROOT / ".claude/skills").glob("*/SKILL.md")]
                  if any(line in p.read_text(encoding="utf-8") for line in GUARDRAIL_LINES)]
        self.assertEqual(copies, [], "link `docs/reference/agent-guardrails.md` instead of copying its lines")
        home = (ROOT / "docs/reference/agent-guardrails.md").read_text(encoding="utf-8")
        for line in GUARDRAIL_LINES:
            self.assertIn(line, home)


if __name__ == "__main__":
    unittest.main()
