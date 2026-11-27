"""`ops/repo_standards.py`, the dry run of `docs/process/repo-standard.md`, on small fixture trees.

Each fixture starts from a tree that meets the standard (checked to give no finding, so no check fires on clean
input) and breaks one rule; the test fails if that rule's check is removed. The fixtures copy the real standard, so
a rule table the parser no longer reads fails here too. Deterministic, no git, no network (ADR 0013).
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import repo_standards as rs  # noqa: E402

REAL = Path(__file__).resolve().parents[2]
ARCH = 'from diagrams import Diagram\n'
OVERVIEW = '# Overview\n\n## Runtime: who talks\n```mermaid\nflowchart LR\n  a --> b\n```\n'
# The real standard's exceptions name paths the fixture lacks; the fixture's own rows exempt `.claude` instead.
FIXTURE_EXCEPTIONS = ('| S2 | `.claude` | the fixture |\n'
                      '| R3 | `.claude/README.md` | the fixture |\n')


def standard_for_fixture() -> str:
    head, _, tail = (REAL / rs.STANDARD).read_text(encoding='utf-8').partition('## Exceptions\n')
    body, _, rest = tail.partition('\n## ')
    kept = [line for line in body.splitlines() if not rs.EXCEPTION_ROW.match(line) or line.startswith('| Rule')]
    return f'{head}## Exceptions\n' + '\n'.join(kept) + '\n' + FIXTURE_EXCEPTIONS + f'\n## {rest}'


def readme(title: str, purpose: str, rows: str, run: str, see: str, diagram: str = '', owner: str = 'qa-engineer'):
    return (f'# {title}\n> Purpose: {purpose}\n> Owner: {owner} · Last reviewed: 2026-11-12\n\n'
            f"## What's here\n| Entry | What |\n|---|---|\n{rows}\n\n## How to run and test\n{run}\n\n"
            + (f'## Diagram\n{diagram}\n\n' if diagram else '') + f'## See also\n{see}\n')


CLEAN = {
    'AGENTS.md': 'rules\n',
    'README.md': readme('Desk', 'the repository tour.', '| [`ops/`](ops/) | release tooling |',
                        'See [`AGENTS.md`](AGENTS.md).', '- [docs](docs/README.md)'),
    '.claude/registry.json': json.dumps({'agents': {'qa-engineer': {'status': 'active'},
                                                    'old-role': {'status': 'retired'}}}),
    '.claude/README.md': readme('.claude', 'the agent prompts.', '| [`registry.json`](registry.json) | roles |',
                                'Checked by the registry script.', '- [root](../README.md)'),
    'docs/README.md': '# Docs index\n',
    'docs/architecture/overview.md': '# Overview\n',
    'docs/architecture/diagrams/README.md': (
        '# Diagram legend\n\n| Image | Source | Shows | Embedded in | Regenerate |\n|---|---|---|---|---|\n'
        '| ![runtime](arch.svg) | `ops/diagrams/arch.py` | the runtime | [ops](../../../ops/README.md) | '
        '`python3 ops/diagrams/arch.py` |\n'),
    'docs/architecture/diagrams/arch.svg': rs.render.stamped('<svg/>\n', 'ops/diagrams/arch.py', None, ARCH),
    'ops/README.md': readme('ops', 'release and gate tooling.', '| [`diagrams/`](diagrams/) | diagram sources |',
                            '`python3 ops/diagrams/arch.py`', '- [legend](../docs/architecture/diagrams/README.md)',
                            diagram='![runtime](../docs/architecture/diagrams/arch.svg)'),
    'ops/diagrams/README.md': readme('diagrams', 'the scripts that draw the architecture.',
                                     '| [`arch.py`](arch.py) | runtime view |', 'Run the script with python.',
                                     '- [ops](../README.md)'),
    'ops/diagrams/arch.py': ARCH,
}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / 'docs/process').mkdir(parents=True)
        self.write(rs.STANDARD, standard_for_fixture())
        for rel, text in CLEAN.items():
            self.write(rel, text)

    def write(self, rel: str, text: str) -> None:
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')

    def findings(self) -> list[dict]:
        return rs.Check(self.tmp).run()

    def of(self, kind: str) -> list[dict]:
        return [f for f in self.findings() if f['type'] == kind]


class CleanTree(Fixture):
    def test_the_clean_fixture_meets_the_standard(self):
        self.assertEqual(self.findings(), [])

    def test_the_real_standard_parses(self):
        std = rs.Standard((REAL / rs.STANDARD).read_text(encoding='utf-8'))
        self.assertGreaterEqual(len(std.layout), 13)
        self.assertEqual([p[0] for p in std.parts],
                         ['Purpose', 'Owner', "What's here", 'How to run and test', 'Diagram', 'See also'])
        self.assertEqual((std.readme_cap, std.flat_max, std.duplicate_words), (60, 25, 8))
        self.assertIn('.github', std.readme_exempt)
        self.assertIn('lab/*', std.readme_required)
        self.assertIn('various', std.banned)
        self.assertIn('TODO', std.placeholders)
        self.assertIn('lab', [d for _, _, dirs, _ in std.layout for d in dirs])
        for rule in ('S1', 'S2', 'S3', 'S4', 'R1', 'R2', 'R3', 'R4', 'D2', 'D3', 'D5', 'A1', 'A3', 'A5'):
            self.assertIn(rule, std.rule_line, rule)
        self.assertTrue(std.exempt('S2', 'terminal/static'))
        self.assertTrue(std.exempt('S2', 'lab/research/studies'))
        self.assertFalse(std.exempt('S2', 'lab/studies'))  # reorg C11 moved it; the row names only the new home
        self.assertFalse(std.exempt('S2', 'lab/experiments/README.md') or std.exempt('S2', 'tests'))


class Readmes(Fixture):
    def test_missing_readme(self):
        (self.tmp / 'ops/diagrams/README.md').unlink()
        self.assertEqual([f['path'] for f in self.of('readme_missing')], ['ops/diagrams'])

    def test_missing_part_and_unknown_owner(self):
        self.write('ops/diagrams/README.md', '# diagrams\n> Owner: old-role\n\n## See also\n- [ops](../README.md)\n')
        message = self.of('readme_parts')[0]['message']
        for part in ('Purpose', 'old-role', "What's here", 'How to run and test'):
            self.assertIn(part, message)

    def test_diagram_part_required_when_the_legend_lists_the_readme(self):
        text = CLEAN['ops/README.md'].replace('## Diagram\n![runtime](../docs/architecture/diagrams/arch.svg)\n\n', '')
        self.write('ops/README.md', text)
        self.assertIn('Diagram', self.of('readme_parts')[0]['message'])

    def test_parts_out_of_order(self):
        self.write('ops/diagrams/README.md', '# diagrams\n> Purpose: the scripts.\n> Owner: qa-engineer\n\n'
                   '## See also\n- [ops](../README.md)\n\n## What\'s here\n| a | b |\n\n'
                   '## How to run and test\nRun.\n')
        self.assertIn('out of order', self.of('readme_parts')[0]['message'])

    def test_over_the_line_cap(self):
        self.write('ops/diagrams/README.md', CLEAN['ops/diagrams/README.md'] + 'line.\n' * 60)
        self.assertEqual([f['path'] for f in self.of('readme_length')], ['ops/diagrams/README.md'])

    def test_dead_link_and_image(self):
        self.write('ops/diagrams/README.md', CLEAN['ops/diagrams/README.md'] + '- [gone](gone.py)\n![x](nope.svg)\n')
        self.assertEqual(sorted(f['message'].split()[0] for f in self.of('dead_link')), ['image', 'link'])

    def test_links_in_code_blocks_and_urls_are_not_checked(self):
        self.write('ops/diagrams/README.md', CLEAN['ops/diagrams/README.md'] +
                   '- [web](https://example.com/x)\n- [top](#see-also)\n\n```\n[x](gone.py)\n```\n')
        self.assertEqual(self.of('dead_link'), [])


class Layout(Fixture):
    def test_file_outside_the_layout_cites_its_row(self):
        self.write('notes.txt', 'x\n')
        found = self.of('layout')
        self.assertEqual([f['path'] for f in found], ['notes.txt'])
        self.assertRegex(found[0]['rule'], r'^docs/process/repo-standard\.md:\d+ L1$')

    def test_flat_terraform_is_called_out(self):
        self.write('terraform/README.md', CLEAN['ops/diagrams/README.md'].replace('arch.py', 'main.tf'))
        self.write('terraform/main.tf', 'resource "a" "b" {}\nresource "a" "c" {}\nimport {\n}\n')
        found = self.of('terraform_flat')
        self.assertEqual([f['path'] for f in found], ['terraform/main.tf'])
        self.assertEqual(found[0]['blocks']['resource'], 2)
        self.assertEqual(found[0]['blocks']['import'], 1)

    def test_tests_outside_the_test_trees(self):
        self.write('ops/test_x.py', '')
        self.assertEqual([f['path'] for f in self.of('tests_mirror')], ['ops'])

    def test_test_beside_moved_code(self):
        self.write('lab/macro/__init__.py', '')
        self.write('lab/macro/fed.py', '')
        self.write('tests/test_fed_stance.py', 'from lab.macro import fed\n')
        self.write('tests/test_other.py', 'import json\n')
        self.write('tests/nopkg/test_y.py', '')
        paths = [f['path'] for f in self.of('tests_mirror')]
        self.assertEqual(paths, ['tests/nopkg', 'tests/test_fed_stance.py'])

    def test_flat_dumping_ground(self):
        for i in range(26):
            self.write(f'ops/diagrams/extra_{i}.py', '')
        self.assertEqual([f['path'] for f in self.of('flat_dir')], ['ops/diagrams'])

    def test_mixed_purpose(self):
        for name in ('a.py', 'b.py', 'a.sh', 'b.sh', 'notes.md', 'more.md'):
            self.write(f'ops/diagrams/{name}', '')
        self.assertEqual([f['path'] for f in self.of('mixed_purpose')], ['ops/diagrams'])


class Diagrams(Fixture):
    def test_source_without_image(self):
        self.write('ops/diagrams/flow.py', 'import diagrams\n')
        self.write(rs.LEGEND, CLEAN[rs.LEGEND] + '| | `ops/diagrams/flow.py` | flow | | |\n')
        self.assertIn('no rendered image', self.of('diagram')[0]['message'])

    def test_a_source_drawn_with_svgdraw_needs_an_image(self):
        self.write('ops/diagrams/flow.py', 'from svgdraw import Box, Diagram\n')
        self.write(rs.LEGEND, CLEAN[rs.LEGEND] + '| | `ops/diagrams/flow.py` | flow | | |\n')
        self.assertIn('no rendered image', self.of('diagram')[0]['message'])

    def test_a_script_that_draws_nothing_needs_no_image(self):
        self.write('ops/diagrams/render.py', 'import subprocess\n')
        self.assertEqual(self.of('diagram'), [])

    def test_stale_image(self):
        self.write('ops/diagrams/arch.py', ARCH + 'Diagram("changed")\n')
        found = self.of('diagram')
        self.assertEqual([(f['rule'].split()[-1], f['severity']) for f in found], [('D5', 'high')])
        self.assertIn('stale', found[0]['message'])

    def test_image_without_a_stamp_or_whose_source_is_gone(self):
        self.write('docs/architecture/diagrams/arch.svg', '<svg/>\n')
        self.assertIn('names no source', self.of('diagram')[0]['message'])
        self.write('docs/architecture/diagrams/arch.svg', CLEAN['docs/architecture/diagrams/arch.svg'])
        (self.tmp / 'ops/diagrams/arch.py').unlink()
        self.assertIn('is gone', self.of('diagram')[0]['message'])

    def test_missing_from_the_legend(self):
        self.write(rs.LEGEND, '# Diagram legend\n\nNothing listed.\n')
        messages = ' '.join(f['message'] for f in self.of('diagram'))
        self.assertIn('ops/diagrams/arch.py is not in the legend', messages)
        self.assertIn('arch.svg is not in the legend', messages)

    def test_no_legend(self):
        (self.tmp / rs.LEGEND).unlink()
        self.assertTrue(any('no legend' in f['message'] for f in self.of('diagram')))

    def test_mermaid_block_needs_the_legend_and_a_fresh_image(self):
        self.write('docs/architecture/overview.md', OVERVIEW)
        messages = [f['message'] for f in self.of('diagram')]
        self.assertIn('1 Mermaid diagram(s) not listed in the legend', messages)
        self.assertIn("the Mermaid diagram under 'Runtime: who talks' has no rendered image", messages)
        block = rs.render.mermaid_block(OVERVIEW, 'Runtime')
        self.assertEqual(block, 'flowchart LR\n  a --> b\n')
        self.write('docs/architecture/diagrams/runtime.svg',
                   rs.render.stamped('<svg/>', 'docs/architecture/overview.md', 'Runtime', block))
        self.write(rs.LEGEND, CLEAN[rs.LEGEND] + '\n[`runtime.svg`](runtime.svg): [overview](../overview.md#runtime).\n')
        self.assertEqual(self.of('diagram'), [])
        self.write('docs/architecture/overview.md', OVERVIEW + '\nProse after the block does not make it stale.\n')
        self.assertEqual(self.of('diagram'), [])
        self.write('docs/architecture/overview.md', OVERVIEW.replace('a --> b', 'a --> c'))
        self.assertIn('stale', self.of('diagram')[0]['message'])

    def test_a_heading_inside_another_fence_is_not_the_diagrams_heading(self):
        text = '## Runtime\n```bash\n# not a heading\n```\n```mermaid\nflowchart LR\n```\n'
        self.assertEqual(rs.render.mermaid_blocks(text), [(5, 'Runtime', 'flowchart LR\n')])

    def test_embed_from_outside_the_diagrams_folder(self):
        self.write('ops/diagrams/shot.svg', '<svg/>')
        self.write('ops/diagrams/README.md', CLEAN['ops/diagrams/README.md'] + '![shot](shot.svg)\n')
        self.assertIn('from outside', self.of('diagram')[0]['message'])


class Exceptions(Fixture):
    def test_an_exempt_directory_may_be_flat_and_an_exempt_readme_long(self):
        for i in range(26):
            self.write(f'.claude/extra_{i}.py', '')
            self.write(f'ops/extra_{i}.py', '')
        self.write('.claude/README.md', CLEAN['.claude/README.md'] + 'line.\n' * 60)
        self.write('ops/README.md', CLEAN['ops/README.md'] + 'line.\n' * 60)
        found = [(f['type'], f['path']) for f in self.findings() if f['type'] in ('flat_dir', 'readme_length')]
        self.assertEqual(found, [('readme_length', 'ops/README.md'), ('flat_dir', 'ops')])

    def test_the_list_only_shrinks_a_row_whose_path_is_gone_is_reported(self):
        self.write(rs.STANDARD, standard_for_fixture().replace('`.claude` |', '`gone` |'))
        found = self.of('exception')
        self.assertEqual([(f['path'], f['rule'].split()[-1]) for f in found], [(rs.STANDARD, 'S2')])
        self.assertIn('delete the row', found[0]['message'])


class Slop(Fixture):
    def test_empty_section(self):
        self.write('ops/diagrams/README.md', CLEAN['ops/diagrams/README.md'] + '\n## Notes\n\n')
        self.assertIn('empty section', self.of('slop')[0]['message'])

    def test_generic_phrase_placeholder_and_number(self):
        self.write('ops/diagrams/README.md', CLEAN['ops/diagrams/README.md'] +
                   'This directory contains scripts. TODO add one. It keeps 25,000 rows, `90 days` is code.\n')
        rules = sorted(f['rule'].split()[-1] for f in self.of('slop'))
        self.assertEqual(rules, ['A2', 'A4', 'A5'])

    def test_duplicate_sentence_across_readmes(self):
        sentence = 'The trader reads the desk database and writes one record per run.\n'
        self.write('ops/diagrams/README.md', CLEAN['ops/diagrams/README.md'] + sentence)
        self.write('.claude/README.md', CLEAN['.claude/README.md'] + sentence)
        found = self.of('duplicate_text')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['also'], ['ops/diagrams/README.md:15'])


class Cli(Fixture):
    def run_main(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = rs.main(['--root', str(self.tmp), *args])
        return code, out.getvalue()

    def test_dry_run_exits_zero_and_strict_exits_one_on_findings(self):
        self.write('notes.txt', 'x\n')
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.run_main('--strict')[0], 1)

    def test_strict_passes_a_clean_tree_and_json_lists_counts(self):
        code, out = self.run_main('--strict', '--json', '-')
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data['findings'], [])
        self.assertEqual(set(data['counts']), set(rs.SEVERITY))


if __name__ == '__main__':
    unittest.main()
