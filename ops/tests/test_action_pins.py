"""Every action a workflow runs is pinned to a full commit SHA (#453; run: python -m unittest discover -s ops/tests -p
'test_*.py' -q, the `ops` job in `ci`).

A tag such as `dorny/paths-filter@v4` can be moved by whoever controls that repo. The `changes` job in ci.yml feeds
paths-filter's answer into which suites, service, ops and docker jobs run, so a retagged release could report
code=false, skip the suites on a money-path PR and leave `ci` green. A 40-hex commit SHA cannot be moved. Each pin
carries a `# vX.Y.Z` comment naming the release it was resolved from, which is what Dependabot (.github/
dependabot.yml, `github-actions`) reads to bump the SHA and the comment together.

PyYAML is not a project dependency, so this reads the files as text: a `uses:` key at the start of a line (bare or
as a list item), which is the only shape these workflows use. A `uses:` line the parser cannot read fails the test
rather than being skipped.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GITHUB = ROOT / ".github"

USES_KEY = re.compile(r"^\s*(?:-\s+)?uses:")
USES = re.compile(r"""^\s*(?:-\s+)?uses:\s*(?P<q>['"]?)(?P<ref>[^'"\s#]+)(?P=q)\s*(?P<comment>#.*)?$""")
SHA = re.compile(r"[0-9a-f]{40}")
VERSION_COMMENT = re.compile(r"#\s*v\d+\.\d+\.\d+\s*$")
DIGEST = re.compile(r"docker://[^@\s]+@sha256:[0-9a-f]{64}")


def workflow_files() -> list[Path]:
    """The workflows plus any local composite action (none today); both can run third-party code via `uses:`."""
    files = sorted((GITHUB / "workflows").glob("*.y*ml"))
    files += sorted((GITHUB / "actions").glob("**/action.y*ml")) if (GITHUB / "actions").is_dir() else []
    return files


def uses_lines(path: Path) -> list[tuple[int, str]]:
    """(1-based line number, line) for every `uses:` key in the file; commented-out lines are not run."""
    out = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if USES_KEY.match(line):
            out.append((n, line))
    return out


def problem(line: str) -> str | None:
    """Why this `uses:` line is not an acceptable pin, or None when it is."""
    m = USES.match(line)
    if not m:
        return "unparseable uses: line"
    ref, comment = m.group("ref"), m.group("comment") or ""
    if ref.startswith("./"):
        return None  # a local action: it is this repo's own code at the checked-out commit
    if ref.startswith("docker://"):
        return None if DIGEST.fullmatch(ref) else "docker:// image not pinned to a sha256 digest"
    if "@" not in ref:
        return "no @ref"
    name, at = ref.rsplit("@", 1)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(/[A-Za-z0-9_./-]+)?", name):
        return "not an owner/repo action"
    if not SHA.fullmatch(at):
        return f"{name} pinned to {at!r}, not a full 40-hex commit SHA"
    if not VERSION_COMMENT.search(comment):
        return f"{name} pin has no '# vX.Y.Z' version comment"
    return None


def pins() -> list[tuple[str, int, str, str, str]]:
    """(file, line number, action, sha, version comment) for every remote action pin."""
    out = []
    for path in workflow_files():
        for n, line in uses_lines(path):
            m = USES.match(line)
            if not m or m.group("ref").startswith(("./", "docker://")) or "@" not in m.group("ref"):
                continue
            name, at = m.group("ref").rsplit("@", 1)
            out.append((path.name, n, name, at, (m.group("comment") or "").lstrip("#").strip()))
    return out


class ActionPins(unittest.TestCase):
    def test_every_uses_line_is_pinned_to_a_commit_sha_with_a_version_comment(self):
        bad = [f"{p.relative_to(ROOT)}:{n}: {why}: {line.strip()}"
               for p in workflow_files() for n, line in uses_lines(p) if (why := problem(line))]
        self.assertEqual(bad, [], "\n".join(bad))

    def test_the_scan_sees_the_actions_that_gate_ci(self):
        # A parser that silently matched nothing would pass the test above, so pin what it must find.
        found = {(f, a) for f, _, a, _, _ in pins()}
        for expected in (("ci.yml", "dorny/paths-filter"), ("image-build.yml", "docker/setup-buildx-action"),
                         ("image-build.yml", "docker/build-push-action"), ("ci.yml", "actions/checkout"),
                         ("alerts.yml", "actions/checkout"), ("gates.yml", "actions/checkout")):
            self.assertIn(expected, found)
        total = sum(len(uses_lines(p)) for p in workflow_files())
        self.assertEqual(total, len(pins()), "every uses: line is a remote action pin today")

    def test_one_pin_per_action_across_workflows(self):
        # Dependabot's grouped update moves every occurrence together; two SHAs for one action means a hand edit
        # left an old (or a different) commit behind.
        seen: dict[str, set[tuple[str, str]]] = {}
        for _, _, name, sha, version in pins():
            seen.setdefault(name, set()).add((sha, version))
        mixed = {name: sorted(v) for name, v in seen.items() if len(v) > 1}
        self.assertEqual(mixed, {})

    def test_dependabot_keeps_the_pins_current(self):
        text = (GITHUB / "dependabot.yml").read_text()
        self.assertRegex(text, r"(?m)^\s*-\s*package-ecosystem:\s*github-actions\s*$")

    def test_problem_rejects_movable_refs(self):
        sha = "ceb8a2b8f2d89434be7ff52d3de7ec3738c5cc9d"
        self.assertIsNone(problem(f"      - uses: dorny/paths-filter@{sha} # v4.0.3"))
        self.assertIsNone(problem(f"        uses: 'docker/build-push-action@{sha}'  # v7.4.0"))
        self.assertIsNone(problem("      - uses: ./.github/actions/setup"))
        self.assertIsNone(problem("      - uses: docker://alpine@sha256:" + "a" * 64))
        for line in ("      - uses: dorny/paths-filter@v4",                      # a tag
                     f"      - uses: dorny/paths-filter@{sha}",                   # no version comment
                     f"      - uses: dorny/paths-filter@{sha[:7]} # v4.0.3",      # a short SHA
                     f"      - uses: dorny/paths-filter@{sha.upper()} # v4.0.3",  # not a lowercase hex SHA
                     f"      - uses: dorny/paths-filter@{sha} # v4",              # a major-only comment
                     "      - uses: dorny/paths-filter@main # v4.0.3",            # a branch
                     "      - uses: dorny/paths-filter",                          # no ref at all
                     "      - uses: docker://alpine:3.20",                        # a movable image tag
                     "      - uses: ${{ matrix.action }}"):                       # not readable
            self.assertIsNotNone(problem(line), line)

    def test_statuses_key_is_not_a_uses_line(self):
        # gates.yml has `statuses: write`; the key match is anchored so it is not read as `uses:`.
        self.assertIsNone(USES_KEY.match("  statuses: write"))


if __name__ == "__main__":
    unittest.main()
