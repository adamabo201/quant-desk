"""Every living doc meets the "Docs" section of `docs/process/repo-standard.md` (#2365).

A living doc fails when its header block is missing or incomplete, its type or owner role is unknown, its review date
is malformed, in the future or older than its type allows, it lacks a section its type requires, or it is longer
than its type's limit. The types, sections and limits are read from the standard's "Doc types" table, so the doc is
their one home. Relative links are `ops/tests/test_paths_exist.py`'s job. Deterministic, no AI (ADR 0013).
"""
import datetime
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ops.tests import test_paths_exist  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
STANDARD = 'docs/process/repo-standard.md'
# Not living docs: the dated records (test_paths_exist.HISTORY), the routine prompts and the synced wiki.
EXEMPT = ('docs/routines/', 'docs/wiki/')
FIELDS = ('purpose', 'type', 'owner', 'audience', 'last reviewed')

# Living docs below the standard, each with the date it must be fixed by. Empty since the plan's last folder PR
# (2026-11-12); a new doc never joins it. The list only shrinks: a doc that now passes, a missing doc or a passed date fails.
KNOWN_GAPS: dict[str, str] = {}

HEADING = re.compile(r'^#{2,6}\s+(.+?)\s*$', re.M)
# A link labelled with a file name: `[`ops.md`](../operations/ops.md)`, `[decisions/LEDGER.md](x)`.
FILE_LABEL = re.compile(r'\[`?([^\]`]*?\.md)`?\]\(([^)\s#]+)')


def living_docs(root: Path = ROOT) -> list[str]:
    return sorted(p for p in test_paths_exist.repo_files(root)
                  if p.startswith('docs/') and p.endswith('.md')
                  and not test_paths_exist.is_history(p) and not p.startswith(EXEMPT))


def doc_types(text: str) -> dict:
    """{type: (required sections, max lines, max age in days)} from the standard's "Doc types" table."""
    section = text.split('## Doc types', 1)[1].split('\n## ', 1)[0]
    types = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) == 5 and cells[3].isdigit():
            sections = () if cells[2] == 'none' else tuple(s.strip() for s in cells[2].split(','))
            types[cells[0]] = (sections, int(cells[3]), int(cells[4]))
    return types


def owner_roles(registry: dict) -> set:
    return {name for name, entry in registry.get('agents', {}).items() if entry.get('status', 'active') != 'retired'}


def header(text: str) -> dict:
    """The header block's fields: the blockquote right under the first `# ` title, split on lines and ` · `."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith('# ')), None)
    if start is None:
        return {}
    fields = {}
    for line in lines[start + 1:]:
        if not line.startswith('>'):
            break
        for part in line.lstrip('> ').split(' · '):
            key, sep, value = part.partition(':')
            if sep:
                fields[key.strip().lower()] = value.strip()
    return fields


def problems(text: str, types: dict, owners: set, today: datetime.date) -> list[str]:
    """What keeps one doc below the standard; empty when it meets it."""
    fields = header(text)
    missing = [f for f in FIELDS if not fields.get(f)]
    if missing:
        return [f'header block lacks {", ".join(missing)}']
    found = []
    kind = fields['type']
    if kind not in types:
        return [f'type {kind!r} is not one of {", ".join(types)}']
    sections, max_lines, max_age = types[kind]
    if fields['owner'] not in owners:
        found.append(f'owner {fields["owner"]!r} is not an active role in .claude/registry.json')
    try:
        reviewed = datetime.date.fromisoformat(fields['last reviewed'])
    except ValueError:
        found.append(f'last reviewed {fields["last reviewed"]!r} is not YYYY-MM-DD')
    else:
        if reviewed > today:
            found.append(f'last reviewed {reviewed} is in the future')
        elif (today - reviewed).days > max_age:
            found.append(f'last reviewed {reviewed} is over {max_age} days old for a {kind}')
    headings = [h.lower() for h in HEADING.findall(text)]
    lacking = [s for s in sections if not any(h.startswith(s.lower()) for h in headings)]
    if lacking:
        found.append(f'a {kind} needs sections: {", ".join(lacking)}')
    lines = text.count('\n') + (not text.endswith('\n'))
    if lines > max_lines:
        found.append(f'{lines} lines, over the {max_lines} of a {kind}; split it by task')
    return found


def stale_labels(text: str) -> list[str]:
    """Links whose label names a file other than the one they open (an old name kept after a move)."""
    return [f'[{label}]({target})' for label, target in FILE_LABEL.findall(text)
            if target.endswith('.md') and label.rsplit('/', 1)[-1] != target.rsplit('/', 1)[-1]]


def check(root: Path = ROOT, today: datetime.date | None = None) -> dict:
    """{doc: [problems]} for every living doc under `root` that is below the standard."""
    today = today or datetime.date.today()
    types = doc_types((root / STANDARD).read_text(encoding='utf-8'))
    owners = owner_roles(json.loads((root / '.claude/registry.json').read_text(encoding='utf-8')))
    out = {}
    for rel in living_docs(root):
        found = problems((root / rel).read_text(encoding='utf-8'), types, owners, today)
        if found:
            out[rel] = found
    return out


class DocsStandard(unittest.TestCase):
    def test_every_living_doc_meets_the_standard(self):
        below = {doc: found for doc, found in check().items() if doc not in KNOWN_GAPS}
        self.assertEqual(below, {}, f'fix the doc to {STANDARD}; a new doc never joins KNOWN_GAPS')

    def test_link_labels_name_the_file_they_open(self):
        stale = {doc: found for doc in living_docs()
                 if (found := stale_labels((ROOT / doc).read_text(encoding='utf-8')))}
        self.assertEqual(stale, {}, 'label the link with the current file name or the page title')

    def test_known_gaps_only_shrink(self):
        below, docs, today = check(), set(living_docs()), datetime.date.today().isoformat()
        self.assertEqual([d for d in KNOWN_GAPS if d not in docs], [], 'gone or exempt now: delete from KNOWN_GAPS')
        self.assertEqual([d for d in KNOWN_GAPS if d in docs and d not in below], [],
                         'meets the standard now: delete from KNOWN_GAPS')
        self.assertEqual({d: by for d, by in KNOWN_GAPS.items() if by < today}, {},
                         'past its fix-by date: bring the doc to the standard (or move the date in a PR that says why)')

    def test_the_standard_defines_its_types(self):
        types = doc_types((ROOT / STANDARD).read_text(encoding='utf-8'))
        self.assertEqual(set(types), {'runbook', 'how-to', 'reference', 'explanation'})
        self.assertEqual(types['runbook'][0],
                         ('Trigger', 'Impact', 'Commands', 'Verification', 'Rollback', 'Escalation'))


class PlantedDocs(unittest.TestCase):
    """The check on a planted tree, so a quiet parser cannot make it pass by finding nothing."""
    TODAY = datetime.date(2026, 11, 12)
    GOOD = ('# Restore\n> Purpose: restore production from a backup.\n'
            '> Type: runbook · Owner: devops-engineer · Audience: the owner · Last reviewed: 2026-11-01\n\n'
            '## Trigger\n## Impact\n## Commands\n## Verification\n## Rollback\n## Escalation\n')

    def run_tree(self, docs: dict) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {STANDARD: (ROOT / STANDARD).read_text(encoding='utf-8'),
                     '.claude/registry.json': json.dumps({'agents': {
                         'devops-engineer': {'status': 'active'}, 'ai-engineer': {'status': 'active'},
                         'venue-engineer': {'status': 'retired'}}}),
                     **docs}
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding='utf-8')
            return check(root, self.TODAY)

    def test_a_good_doc_passes_and_history_is_exempt(self):
        found = self.run_tree({'docs/operations/restore.md': self.GOOD, 'docs/research/2026-01-01-old.md': '# Old\n',
                               'docs/wiki/Home.md': '# Home\n', 'docs/routines/x.md': '# X\n'})
        self.assertEqual(found, {})

    def test_bad_docs_fail_with_the_reason(self):
        found = self.run_tree({
            'docs/a/no-header.md': '# A\n\nText.\n',
            'docs/a/stale.md': self.GOOD.replace('2026-11-01', '2026-07-01'),
            'docs/a/future.md': self.GOOD.replace('2026-11-01', '2026-12-01'),
            'docs/a/bad-date.md': self.GOOD.replace('2026-11-01', 'last week'),
            'docs/a/retired-owner.md': self.GOOD.replace('devops-engineer', 'venue-engineer'),
            'docs/a/bad-type.md': self.GOOD.replace('runbook', 'notes'),
            'docs/a/no-rollback.md': self.GOOD.replace('## Rollback\n', ''),
            'docs/a/long.md': self.GOOD + 'line\n' * 200,
        })
        self.assertEqual(found['docs/a/no-header.md'], ['header block lacks purpose, type, owner, audience, last reviewed'])
        self.assertIn('over 90 days old', found['docs/a/stale.md'][0])
        self.assertIn('in the future', found['docs/a/future.md'][0])
        self.assertIn('is not YYYY-MM-DD', found['docs/a/bad-date.md'][0])
        self.assertIn('not an active role', found['docs/a/retired-owner.md'][0])
        self.assertIn("type 'notes'", found['docs/a/bad-type.md'][0])
        self.assertEqual(found['docs/a/no-rollback.md'], ['a runbook needs sections: Rollback'])
        self.assertIn('over the 200 of a runbook', found['docs/a/long.md'][0])

    def test_a_label_with_an_old_file_name_is_found(self):
        text = ('[`OPS.md`](../operations/ops.md), [`ops.md`](../operations/ops.md), [ledger](../decisions/LEDGER.md), '
                '[decisions/LEDGER.md](../decisions/LEDGER.md), [`ui_contract.md`](ui-contract.md#fields)')
        self.assertEqual(stale_labels(text), ['[OPS.md](../operations/ops.md)', '[ui_contract.md](ui-contract.md)'])


if __name__ == '__main__':
    unittest.main()
