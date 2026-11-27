"""Every permission rule in .claude/settings.json is one Claude Code can match (run: python -m unittest discover
-s ops/tests -p 'test_*.py' -q, the `ops` job in `ci`).

A rule that mixes a `*` wildcard with the trailing `:*` prefix syntax, such as `Bash(terraform -chdir=* apply:*)`,
is matched as a literal prefix: the inner `*` is not expanded, so the deny rule never fires. Claude Code only warns
about it at start-up (seen in the 2026-11-11 research loop log). Write `Bash(terraform -chdir=* apply*)` instead.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / ".claude" / "settings.json"
REPO_SETTINGS = ROOT / "ops" / "github" / "settings.sh"
RULE = re.compile(r"^\w+\((?P<body>.*)\)$")
# Terraform state changes are the owner's (reorg A3; terraform plan T2 to T5): no agent runs them, with or without -chdir.
OWNER_ONLY = ("terraform apply", "terraform destroy", "terraform import", "terraform state")
# Under WSL every Windows-registered worktree looks missing, so a prune drops live ones (#2607; 2026-11-12, 2026-11-13).
WORKTREE_PRUNE = ("Bash(git worktree prune*)", "Bash(git -C * worktree prune*)")


def mixed_rules(rules: list[str]) -> list[str]:
    """The rules whose body has a `*` before a trailing `:*`: never matched as written."""
    out = []
    for rule in rules:
        m = RULE.match(rule)
        body = m.group("body") if m else ""
        if body.endswith(":*") and "*" in body[:-2]:
            out.append(rule)
    return out


class SettingsPermissions(unittest.TestCase):
    def test_detector(self):
        self.assertEqual(mixed_rules(["Bash(terraform -chdir=* apply:*)", "Bash(terraform apply:*)",
                                      "Bash(terraform -chdir=* apply*)"]),
                         ["Bash(terraform -chdir=* apply:*)"])

    def test_no_rule_mixes_wildcard_with_prefix_syntax(self):
        perms = json.loads(SETTINGS.read_text(encoding="utf-8")).get("permissions", {})
        rules = [r for key in ("allow", "ask", "deny") for r in perms.get(key, [])]
        self.assertEqual(mixed_rules(rules), [])

    def test_owner_only_terraform_is_denied(self):
        deny = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]["deny"]
        for cmd in OWNER_ONLY:
            verb = cmd.split()[1]
            self.assertIn(f"Bash({cmd}:*)", deny)
            self.assertIn(f"Bash(terraform -chdir=* {verb}*)", deny)

    def test_worktree_prune_is_denied(self):
        deny = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]["deny"]
        for rule in WORKTREE_PRUNE:
            self.assertIn(rule, deny)


class RepoSettings(unittest.TestCase):
    def test_infra_approval_stays_off(self):
        # GitHub refuses a reviewer on `infra-approval` (#2563), so the approval jobs in infra.yml must stay off.
        self.assertRegex(REPO_SETTINGS.read_text(encoding="utf-8"),
                         r"(?m)^gh variable set INFRA_APPROVAL_READY --body false\b")


if __name__ == "__main__":
    unittest.main()
