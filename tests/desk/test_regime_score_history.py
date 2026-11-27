"""regime.score_history: the served scores, oldest first, bounded, ending with the one just computed (#1648 C5)."""
import unittest
from datetime import datetime, timedelta, timezone

from lab.desk import regime

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)


class ScoreSeriesTest(unittest.TestCase):
    def test_bounded_ordered_and_ends_with_now(self):
        hist = [(NOW - timedelta(minutes=5 * i), 20 + i % 3) for i in range(1, 400)]
        rows = regime.score_series(hist, NOW, 31)
        self.assertLessEqual(len(rows), 96)
        self.assertEqual(rows[-1]['score'], 31)
        self.assertEqual(rows, sorted(rows, key=lambda r: r['at']))

    def test_ignores_bad_rows_and_no_score(self):
        rows = regime.score_series([('x', 1), (NOW + timedelta(hours=1), 5), (NOW - timedelta(hours=1), True), (NOW - timedelta(hours=2), 7)], NOW, None)
        self.assertEqual([r['score'] for r in rows], [7])


if __name__ == '__main__':
    unittest.main()
