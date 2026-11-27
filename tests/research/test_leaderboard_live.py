"""The committed research board (lab/results/leaderboard.json) agrees with the experiment specs on ``live`` (#2931).

The service serves the committed board, so a toml whose ``live`` flag changes without a board rewrite shows the old
flag on /api/research until the next weekly reassess. A change that edits ``live`` rebuilds the board with it
(``python -m lab board``)."""
import json
import unittest

from lab.research import registry


class BoardLiveMatchesTheSpecs(unittest.TestCase):
    def test_every_run_row_carries_the_specs_live_flag(self):
        board = json.loads((registry.RESULTS / 'leaderboard.json').read_text())
        rows = [r for r in board['experiments'] if 'live' in r]
        self.assertTrue(rows)
        stale = {r['experiment']: (r['live'], registry.Experiment.load(r['experiment']).live) for r in rows
                 if registry.Experiment.load(r['experiment']).live != r['live']}
        self.assertEqual(stale, {}, 'board live vs toml live; rebuild it with `python -m lab board`')
