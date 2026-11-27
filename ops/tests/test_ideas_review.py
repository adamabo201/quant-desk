"""ops/jobs/ideas_review.py: scored shadow ideas by prompt version, from the shadow files alone (#2523)."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from lab.analyst import shadow_ideas  # noqa: E402
from ops.jobs import ideas_review  # noqa: E402

FIXTURE = Path(__file__).parent / 'fixtures' / 'ideas_review'


class ByPromptVersion(unittest.TestCase):
    def setUp(self):
        self.rows = {r['prompt_version']: r for r in ideas_review.by_prompt_version(FIXTURE)}

    def test_groups_the_fixture_by_version_oldest_first(self):
        got = [r['prompt_version'] for r in ideas_review.by_prompt_version(FIXTURE)]
        self.assertEqual(got, [ideas_review.UNRECORDED, 'aaaa111111', 'bbbb222222'])

    def test_counts_approved_ideas_by_their_first_score_and_vetoed_apart(self):
        a = self.rows['aaaa111111']
        self.assertEqual((a['first'], a['last'], a['ideas'], a['open']), ('2026-11-04', '2026-11-06', 3, 0))
        # XLE's first score (-2.0) is its score, as shadow_ideas.read keeps it; NVDA is vetoed and counted apart
        self.assertEqual((a['scored'], a['wins'], a['mean_return_pct'], a['vetoed_scored']), (2, 1, 0.5, 1))
        self.assertEqual(a['mean_excess_pct'], 2.0, 'a score with no SPY comparison is left out of the mean')

    def test_open_ideas_and_ideas_written_before_versions_were_recorded(self):
        b, u = self.rows['bbbb222222'], self.rows[ideas_review.UNRECORDED]
        self.assertEqual((b['ideas'], b['open'], b['scored'], b['wins'], b['mean_return_pct']), (2, 1, 1, 0, -1.0))
        self.assertEqual((u['ideas'], u['scored'], u['mean_excess_pct']), (1, 1, 1.0))

    def test_flags_a_version_with_fewer_than_twenty_scored_ideas(self):
        self.assertTrue(all(r['too_few'] for r in self.rows.values()))
        with tempfile.TemporaryDirectory() as d:
            ideas = [{'id': f'i{n}', 'decided_at': '2026-11-03T14:45:00+00:00', 'verdict': 'approve', 'prompt_version': 'v'}
                     for n in range(ideas_review.MIN_SCORED)]
            scores = [{'idea_id': f'i{n}', 'return_pct': 1.0, 'excess_pct': 0.5} for n in range(ideas_review.MIN_SCORED)]
            for name, rows in ((shadow_ideas.FILE, ideas), (shadow_ideas.SCORES, scores)):
                Path(d, name).write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
            (row,) = ideas_review.by_prompt_version(d)
            self.assertEqual((row['scored'], row['too_few']), (20, False))

    def test_cli_prints_a_markdown_table_and_handles_no_ideas(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(ideas_review.main(['--state-dir', str(FIXTURE)]), 0)
        self.assertIn('| aaaa111111 | 2026-11-04 to 2026-11-06 | 3 | 0 | 2 | 1 | +0.50% | +2.00% | 1 | too few (<20) |', out.getvalue())
        with tempfile.TemporaryDirectory() as d:
            self.assertIn('no shadow ideas', ideas_review.format_table(ideas_review.by_prompt_version(d)))


if __name__ == '__main__':
    unittest.main()
