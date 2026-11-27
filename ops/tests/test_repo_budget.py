"""The repo limits of docs/process/autonomy.md: generated output and oversized documents cannot grow back unnoticed.

Reads only what git tracks, so local caches and untracked files never count. Runs in the ops suite, which every
release PR runs in full.
"""
import os
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOCS_MAX_BYTES = 3 * 1024 * 1024
CHANGELOG_MAX_BYTES = 300 * 1024      # 100 KB once entries are short (docs/process/autonomy.md rollout step 3)
README_MAX_LINES = 100
UI_SPEC_MAX_LINES = 400               # binding rules only; payload lists live in docs/product/ui-contract.md
IMAGES = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.pdf')


def tracked(prefix: str = '') -> list[str]:
    out = subprocess.run(['git', 'ls-files', '-z', '--', prefix] if prefix else ['git', 'ls-files', '-z'],
                         cwd=ROOT, capture_output=True, check=True).stdout.decode()
    return [p for p in out.split('\0') if p and os.path.isfile(os.path.join(ROOT, p))]


def size(path: str) -> int:
    return os.path.getsize(os.path.join(ROOT, path))


class RepoBudget(unittest.TestCase):
    def test_docs_stay_under_their_size_limit(self):
        total = sum(size(p) for p in tracked('docs'))
        self.assertLessEqual(total, DOCS_MAX_BYTES, f'docs/ is {total / 1e6:.1f} MB; prune generated records')

    def test_no_images_in_docs(self):
        found = [p for p in tracked('docs') if p.lower().endswith(IMAGES)]
        self.assertEqual(found, [], 'screenshots and prototypes go in the PR, not the tree')

    def test_routine_output_stays_off_develop_and_main(self):
        self.assertEqual(tracked('docs/desk'), [], 'analyst posts belong on the data branch')

    def test_no_symlink_is_tracked(self):
        # A committed .venv link to one machine's venv broke `python3.12 -m venv .venv` in every fresh clone (#2923).
        out = subprocess.run(['git', 'ls-files', '-s', '-z'], cwd=ROOT, capture_output=True, check=True).stdout.decode()
        links = [line.split('\t', 1)[1] for line in out.split('\0') if line.startswith('120000 ')]
        self.assertEqual(links, [], 'a symlink points at one machine; commit the target or ignore it')

    def test_changelog_stays_under_its_size_limit(self):
        self.assertLessEqual(size('CHANGELOG.md'), CHANGELOG_MAX_BYTES, 'drop entries older than 14 days')

    def test_readme_stays_a_short_tour(self):
        with open(os.path.join(ROOT, 'README.md')) as fh:
            lines = sum(1 for _ in fh)
        self.assertLessEqual(lines, README_MAX_LINES, 'detail belongs in docs/operations/ops.md or lab/experiments/README.md')

    def test_ui_spec_stays_the_binding_rules_only(self):
        with open(os.path.join(ROOT, 'docs', 'product', 'ui-spec.md'), encoding='utf-8') as fh:
            lines = sum(1 for _ in fh)
        self.assertLessEqual(lines, UI_SPEC_MAX_LINES, 'payload fields go to terminal/openapi.py or docs/product/ui-contract.md')


if __name__ == '__main__':
    unittest.main()
