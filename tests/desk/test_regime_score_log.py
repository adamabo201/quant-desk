"""The Markets regime chart keeps its history across a restart (found live on 2026-11-03: ten minutes of history)."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock


class ScoreLog(unittest.TestCase):
    def test_scores_survive_a_new_process(self):
        from lab.desk import regime
        now = datetime(2026, 11, 3, 7, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {'LAB_LIVE_DIR': d}):
            try:
                regime._SCORE_LOG.clear()
                regime._SCORE_LOG_READ = False
                regime._record_score(now - timedelta(minutes=5), -24)
                regime._record_score(now, -26)
                regime._SCORE_LOG.clear()          # what a restart does
                regime._SCORE_LOG_READ = False
                self.assertEqual([s for _, s in regime._score_log()], [-24, -26])
                self.assertEqual(regime.score_series(list(regime._score_log()), now + timedelta(minutes=1), -25)[0]['score'], -24)
            finally:
                regime._SCORE_LOG.clear()
                regime._SCORE_LOG_READ = False

    def test_the_score_when_the_brief_was_written_survives_a_restart(self):
        # #2840: today.analyst_regime.then comes from the persisted log, so a brief accepted before a restart keeps it
        from lab.desk import regime
        written = datetime(2026, 11, 14, 14, 30, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {'LAB_LIVE_DIR': d}):
            try:
                regime._SCORE_LOG.clear()
                regime._SCORE_LOG_READ = False
                regime._record_score(written - timedelta(minutes=4), 0)
                regime._SCORE_LOG.clear()          # what a restart does
                regime._SCORE_LOG_READ = False
                out = regime.analyst_regime(written.isoformat(), -3, list(regime._score_log()), written + timedelta(hours=3))
                self.assertEqual((out['then'], out['then_at'], out['now'], out['moved']),
                                 (0, '2026-11-14T14:26:00+00:00', -3, -3))
            finally:
                regime._SCORE_LOG.clear()
                regime._SCORE_LOG_READ = False

    def test_no_live_dir_writes_nothing(self):
        from lab.desk import regime
        env = {k: v for k, v in os.environ.items() if k != 'LAB_LIVE_DIR'}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(regime._score_file())


if __name__ == '__main__':
    unittest.main()
