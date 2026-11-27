"""Tests for ops/github/wiki.py (the generated docs/wiki/Changes.md), the wiki's links, and the live-issue comments of
ops/release_notes.py (#2047). No network: gh is a fake."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from ops import release_notes as rn
from ops.github import wiki

ROOT = Path(__file__).resolve().parents[2]
WIKI = ROOT / 'docs' / 'wiki'

NOTES = """# Release 2026-11-09 15:53

From bddd3a82.

**Redeploys: yes.** Production is rebuilt.

## Pull requests in this release

- #2024 fix(ui): a Desk link to a position opens its drawer (`claude/desk-deeplink-drawer`; frontend-engineer)
- #2022 fix(intel): weekend news (with a parenthesis) reaches the desk (`claude/news-gap`; data-engineer, ai-engineer)

## Changelog entries folded into CHANGELOG.md

- `changelog.d/claude-news-gap.md`

## Commits (bddd3a82..fa13f204)

- 3431466d fix(ui): a Desk link to a position opens its drawer (frontend-engineer)
"""
LOG = ("dde27d22\tRelease 2026-11-09 15:53 (#2029)\n56b660c1\trelease: 2026-11-09 15:53 (bddd3a82..fa13f204)\n"
       "bddd3a82\tRelease 2026-11-09 15:03 (#2016)\n")


class Generator(unittest.TestCase):
    def test_notes_give_the_stamp_the_head_and_the_prs(self):
        rel = wiki.parse_notes('2026-11-09-1553.md', NOTES)
        self.assertEqual((rel['stamp'], rel['head']), ('2026-11-09 15:53', 'fa13f204'))
        self.assertEqual([(p['number'], p['roles']) for p in rel['prs']],
                         [(2024, 'frontend-engineer'), (2022, 'data-engineer, ai-engineer')])
        self.assertEqual(rel['prs'][1]['title'], 'fix(intel): weekend news (with a parenthesis) reaches the desk')
        self.assertIsNone(wiki.parse_notes('README.md', NOTES))

    def test_release_merges_come_from_mains_subjects(self):
        self.assertEqual(wiki.parse_merges(LOG), {'2026-11-09 15:53': {'pr': 2029, 'sha': 'dde27d22'},
                                                  '2026-11-09 15:03': {'pr': 2016, 'sha': 'bddd3a82'}})

    def test_the_page_links_each_fact_to_its_home_and_is_deterministic(self):
        rels = [wiki.parse_notes('2026-11-09-1553.md', NOTES)]
        prs = [{'number': 2045, 'title': 'fix(ai): scorecard', 'labels': [{'name': 'risk:approve'}], 'isDraft': True}]
        issues = [{'number': 2042, 'title': 'One home per fact', 'labels': [{'name': 'in-progress'}]},
                  {'number': 2018, 'title': '[alert] Jobs', 'labels': [{'name': 'alert'}, {'name': 'alert:jobs'}]},
                  {'number': 2028, 'title': 'news_drift', 'labels': []}]
        page = wiki.render(rels, wiki.parse_merges(LOG), prs, issues, 'o/r')
        self.assertEqual(page, wiki.render(rels, wiki.parse_merges(LOG), prs, issues, 'o/r'))
        for part in ('### 2026-11-09 15:53 UTC: release [#2029](https://github.com/o/r/issues/2029), merge `dde27d22`, '
                     'develop at `fa13f204` ([notes](../releases/2026-11-09-1553.md))',
                     '- [#2024](https://github.com/o/r/issues/2024) fix(ui): a Desk link to a position opens its drawer '
                     '(frontend-engineer)',
                     '- [#2045](https://github.com/o/r/issues/2045) fix(ai): scorecard (draft) `risk:approve`',
                     '- [#2042](https://github.com/o/r/issues/2042) One home per fact `in-progress`',
                     '`alert` `alert:jobs`', '1 other open issue(s)'):
            self.assertIn(part, page)
        self.assertNotIn('news_drift', page)   # an unlabelled issue is counted, not listed

    def test_an_unmerged_release_and_an_unread_github_say_so(self):
        rels = [wiki.parse_notes('2026-11-09-1629.md', NOTES)]
        page = wiki.render(rels, {}, None, None)
        self.assertIn('release PR not merged at generation', page)
        self.assertEqual(page.count('_GitHub was not read for this run._'), 2)
        self.assertIn('- #2024 fix(ui)', page)   # no repo: plain numbers

    def test_the_window_is_days_before_the_newest_release_not_today(self):
        old = wiki.parse_notes('2026-10-25-0900.md', NOTES)
        edge = wiki.parse_notes('2026-10-26-0900.md', NOTES)          # DAYS (14) before the newest
        new = wiki.parse_notes('2026-11-09-1553.md', NOTES)
        page = wiki.render([old, edge, new], {}, [], [])
        self.assertNotIn('2026-10-25 09:00', page)
        self.assertIn('2026-10-26 09:00', page)
        self.assertLess(page.index('2026-11-09 15:53'), page.index('2026-10-26 09:00'))   # newest first

    def test_main_writes_lf_offline(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'Changes.md'
            self.assertEqual(wiki.main(['--out', str(out), '--offline', '--repo', 'o/r']), 0)
            data = out.read_bytes()
        self.assertNotIn(b'\r\n', data)
        self.assertTrue(data.startswith(b'# Changes\n'))


class WikiLinks(unittest.TestCase):
    def test_every_relative_link_in_the_wiki_resolves(self):
        broken = []
        for page in sorted(WIKI.rglob('*.md')):
            for target in re.findall(r'\]\(([^)\s]+)\)', page.read_text(encoding='utf-8')):
                if re.match(r'^(https?:|mailto:|#)', target):
                    continue
                path = (page.parent / target.split('#', 1)[0]).resolve()
                if not path.exists():
                    broken.append(f'{page.relative_to(ROOT)} -> {target}')
        self.assertEqual(broken, [])

    def test_the_wiki_home_links_every_page(self):
        home = (WIKI / 'Home.md').read_text(encoding='utf-8')
        for page in sorted(WIKI.glob('*.md')):
            if page.name != 'Home.md':
                self.assertIn(f'({page.name})', home, page.name)
        self.assertIn('(Sessions/)', home)


class FakeGh:
    def __init__(self, bodies, comments=None, fail=()):
        self.bodies, self.comments, self.fail, self.calls = bodies, comments or {}, set(fail), []

    def __call__(self, args):
        self.calls.append(args)
        path = args[-1]
        if any(f in path for f in self.fail):
            raise subprocess.CalledProcessError(1, ['gh', *args])
        m = re.search(r'/pulls/(\d+)$', path)
        if m:
            return self.bodies.get(m.group(1), '')
        m = re.search(r'/issues/(\d+)/comments$', path)
        if m and 'POST' in args:
            self.comments.setdefault(m.group(1), []).append(args[args.index('-f') + 1][5:])
            return '{}'
        if m:
            return '\n'.join(self.comments.get(m.group(1), []))
        raise AssertionError(args)


class LiveIssues(unittest.TestCase):
    BODIES = {'10': 'What.\n\nCloses #5, #6', '11': 'Fixes #6', '12': 'Mentions #7 in prose. Closes #7 too.'}

    def test_dry_run_lists_each_closed_issue_once_and_posts_nothing(self):
        gh = FakeGh(self.BODIES)
        out = rn.live_issues('2029', 'dde27d2', '2026-11-09', ['10', '11', '12'], dry_run=True, gh=gh)
        self.assertEqual(out, [
            '#5: would comment: Live in production: release #2029 (dde27d2), 2026-11-09. Shipped by #10; notes in '
            '`docs/releases/`.',
            '#6: would comment: Live in production: release #2029 (dde27d2), 2026-11-09. Shipped by #10, #11; notes '
            'in `docs/releases/`.'])
        self.assertFalse([c for c in gh.calls if 'POST' in c])

    def test_a_rerun_never_comments_twice(self):
        gh = FakeGh(self.BODIES)
        self.assertEqual(rn.live_issues('2029', 'dde27d2', '2026-11-09', ['10'], gh=gh),
                         ['#5: commented', '#6: commented'])
        self.assertEqual(rn.live_issues('2029', 'dde27d2', '2026-11-09', ['10'], gh=gh),
                         ['#5: already told', '#6: already told'])
        self.assertEqual(len(gh.comments['5']), 1)

    def test_a_failed_read_or_post_is_reported_never_raised(self):
        gh = FakeGh(self.BODIES, fail=('/pulls/11', '/issues/6/'))
        out = rn.live_issues('2029', 'dde27d2', '2026-11-09', ['10', '11'], gh=gh)
        self.assertEqual(out, ['#11: could not read the PR body; its issues get no live comment', '#5: commented',
                               '#6: comment failed'])


if __name__ == '__main__':
    unittest.main()
