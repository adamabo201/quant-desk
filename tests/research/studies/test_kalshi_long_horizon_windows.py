"""QA: a development run of kalshi_long_horizon reads no holdout market and appends exactly its nine trials.

test_kalshi_long_horizon.py covers the pieces (candidates, with_expiry, observations); these pin how build() and
develop() wire them: only markets whose scheduled expiry is in the dev window reach the trade reader, even when a
holdout market closed early inside the dev period, and develop() never builds the holdout window.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.research.studies import kalshi_long_horizon as study


def ts(s):
    return pd.Timestamp(s, tz='UTC')


MARKETS = pd.DataFrame([
    # scheduled in dev, closed on schedule
    {'ticker': 'CPI-24JUN-T3', 'event_ticker': 'CPI-24JUN', 'status': 'finalized', 'result': 'yes', 'volume': 9,
     'open_time': ts('2024-01-02'), 'close_time': ts('2024-06-30 12:00')},
    # scheduled in the holdout but closed early (resolved) inside the dev period: must stay out of a dev run
    {'ticker': 'TOP-25-X', 'event_ticker': 'TOP-25', 'status': 'finalized', 'result': 'yes', 'volume': 9,
     'open_time': ts('2024-06-01'), 'close_time': ts('2024-12-20')},
    # scheduled and closed in the holdout
    {'ticker': 'CPI-25MAR-T3', 'event_ticker': 'CPI-25MAR', 'status': 'finalized', 'result': 'no', 'volume': 9,
     'open_time': ts('2024-12-01'), 'close_time': ts('2025-01-20')},
])
EXPIRY = {'CPI-24JUN-T3': {'expected_expiration_time': '2024-06-30T12:00:00Z'},
          'TOP-25-X': {'expected_expiration_time': '2025-03-31T15:00:00Z'},
          'CPI-25MAR-T3': {'expected_expiration_time': '2025-01-20T12:00:00Z'}}


class Build(unittest.TestCase):
    def run_build(self, window):
        cfg = study.spec()
        seen = {}

        def fake_trades(tickers, columns=None):
            seen['tickers'] = sorted(tickers)
            rows = [{'ticker': t, 'created_time': ts('2024-06-22 10:00'), 'yes_price': 80, 'taker_side': 'yes'}
                    for t in tickers]
            return pd.DataFrame(rows, columns=['ticker', 'created_time', 'yes_price', 'taker_side'])

        with mock.patch.object(study.kalshi, 'all_series', return_value=[{'ticker': 'CPI', 'frequency': 'monthly'}]), \
                mock.patch.object(study.pma, 'markets', return_value=MARKETS.copy()), \
                mock.patch.object(study, 'scheduled_expiry', side_effect=lambda t: {k: EXPIRY[k] for k in t}), \
                mock.patch.object(study.pma, 'trades', side_effect=fake_trades):
            obs, sample = study.build(tuple(window), cfg)
        return obs, sample, seen

    def test_a_dev_build_reads_trades_only_for_markets_scheduled_in_the_dev_window(self):
        obs, sample, seen = self.run_build(study.spec()['dev'])
        self.assertEqual(seen['tickers'], ['CPI-24JUN-T3'])  # not the early-closed holdout market
        self.assertEqual(sample['in_window'], 1)
        self.assertEqual(set(obs['ticker']), {'CPI-24JUN-T3'})
        self.assertTrue((obs['date'] <= study.spec()['dev'][1]).all())

    def test_a_holdout_build_takes_the_early_closer_by_its_scheduled_expiry(self):
        _, sample, seen = self.run_build(study.spec()['holdout'])
        self.assertEqual(seen['tickers'], ['CPI-25MAR-T3', 'TOP-25-X'])
        self.assertEqual(sample['in_window'], 2)


class Develop(unittest.TestCase):
    def test_develop_builds_only_the_dev_window_and_appends_the_nine_trials(self):
        cfg = study.spec()
        calls = []

        def fake_build(window, c):
            calls.append(tuple(window))
            return pd.DataFrame(columns=['ticker', 'event', 'series', 'horizon', 'date', 'ref', 'fav', 'raw',
                                         'age_h', 'fav_wins']), {'window': list(window)}

        with tempfile.TemporaryDirectory() as tmp:
            trials = Path(tmp) / 'trials.jsonl'
            trials.write_text('{"experiment": "earlier", "keep": true}\n')
            with mock.patch.object(study, 'build', side_effect=fake_build), \
                    mock.patch.object(study, 'TRIALS', trials), \
                    mock.patch.object(study.pma, 'manifest', return_value={}):
                res = study.develop(cfg)
            lines = trials.read_text().splitlines()
        self.assertEqual(calls, [tuple(cfg['dev'])])  # never the holdout window
        self.assertIsNone(res['holdout'])
        self.assertEqual(lines[0], '{"experiment": "earlier", "keep": true}')  # appended, not rewritten
        rows = [json.loads(line) for line in lines[1:]]
        self.assertEqual(len(rows), 9)
        self.assertEqual({(r['start'], r['end']) for r in rows}, {tuple(cfg['dev'])})
        self.assertEqual(sorted((r['config']['horizon_days'], r['config']['min_favourite_price']) for r in rows),
                         sorted((h, x) for h in cfg['horizons'] for x in cfg['thresholds']))


if __name__ == '__main__':
    unittest.main()
