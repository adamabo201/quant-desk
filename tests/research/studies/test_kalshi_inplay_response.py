"""The in-play jump study (kalshi-inplay-scoring-response, #2630): quotes, jumps, the favourite, entries, the control,
the bankroll, the coverage floor and the bars, on synthetic candles. No network."""
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.predmarkets.event_match import stressed_fee
from lab.research import registry
from lab.research.studies import kalshi_inplay_response as study

T0 = 1_760_000_040 // 60 * 60   # a minute end


def market(ticker: str, result: str) -> dict:
    return {'ticker': ticker, 'event_ticker': 'EV', 'result': result, 'open_time': '2025-10-09T00:00:00Z',
            'close_time': '2025-10-10T03:00:00Z'}


def path(quotes: list[tuple[float, float]], vol: float = 10.0) -> list[list]:
    """One candle per minute from T0: (bid, ask)."""
    return [[T0 + 60 * i, b, a, vol] for i, (b, a) in enumerate(quotes)]


def flat(bid: float, ask: float, n: int) -> list[tuple[float, float]]:
    return [(bid, ask)] * n


class Quotes(unittest.TestCase):
    def test_wide_stale_and_one_sided_quotes_are_no_quote(self):
        cands = {'A': [[T0, 0.50, 0.55, 1], [T0 + 60, 0.50, 0.52, 1], [T0 + 120, None, 0.52, 1]],
                 'B': [[T0, 0.45, 0.47, 1]]}
        p = study.Panel([market('A', 'yes'), market('B', 'no')], cands)
        self.assertTrue(pd.isna(p.bid[0, 0]))              # spread 5c > 4c
        self.assertAlmostEqual(p.mid[0, 1], 0.51)
        self.assertTrue(pd.isna(p.bid[0, 2]))              # no bid: one-sided
        self.assertAlmostEqual(p.mid[1, 10], 0.46)         # the candle stands 10 minutes
        self.assertTrue(pd.isna(p.mid[1, 11]))             # then it is stale

    def test_favourite_is_taken_two_minutes_before_and_a_tie_gives_none(self):
        cands = {'A': path(flat(0.59, 0.61, 4)), 'B': path([(0.39, 0.41), (0.59, 0.61), (0.59, 0.61), (0.59, 0.61)])}
        p = study.Panel([market('A', 'yes'), market('B', 'no')], cands)
        self.assertEqual(p.fav[2], 0)                       # at minute 0, A 0.60 vs B 0.40
        self.assertEqual(p.fav[3], -1)                      # at minute 1, both 0.60: a tie


class Rules(unittest.TestCase):
    def game(self, a, b, ra='yes', rb='no'):
        return study.Panel([market('A', ra), market('B', rb)], {'A': path(a), 'B': path(b)})

    def test_follow_expected_buys_the_favourite_after_it_jumps_up(self):
        # A is the favourite at 0.60 and jumps to 0.70 at minute 2; entry at minute 3's ask + 1c.
        a = flat(0.59, 0.61, 2) + [(0.69, 0.71), (0.70, 0.72)] + flat(0.70, 0.72, 20)
        b = flat(0.39, 0.41, 2) + [(0.29, 0.31), (0.28, 0.30)] + flat(0.28, 0.30, 20)
        t, skipped = study.first_trade(self.game(a, b), 0.08, 'follow_expected')
        self.assertEqual((t['ticker'], t['side']), ('A', 'yes'))   # A +0.10 beats B -0.10 on the ticker tie-break
        self.assertAlmostEqual(t['price'], 0.73)
        self.assertAlmostEqual(t['fee'], stressed_fee(0.73))
        self.assertAlmostEqual(t['pnl'], 1 - 0.73 - stressed_fee(0.73))
        self.assertEqual(t['entry_ts'] - t['jump_ts'], 60)
        self.assertAlmostEqual(t['size'], min(0.1 * 50, 100))       # 10% of the next five minutes' volume
        self.assertEqual(skipped, {'no_quote': 0, 'band': 0})
        self.assertIsNone(study.first_trade(self.game(a, b), 0.15, 'follow_expected')[0])   # 10c < J
        self.assertIsNone(study.first_trade(self.game(a, b), 0.08, 'fade_surprising')[0])  # an expected jump

    def test_fade_surprising_buys_the_side_the_favourite_fell_from(self):
        a = flat(0.59, 0.61, 2) + [(0.49, 0.51)] + flat(0.48, 0.50, 20)
        b = flat(0.39, 0.41, 2) + [(0.49, 0.51)] + flat(0.50, 0.52, 20)
        p = self.game(a, b, ra='no', rb='yes')
        t, _ = study.first_trade(p, 0.08, 'fade_surprising')
        self.assertEqual((t['ticker'], t['side']), ('A', 'yes'))   # A fell: buy A YES at 0.50 + 1c
        self.assertAlmostEqual(t['price'], 0.51)
        self.assertAlmostEqual(t['pnl'], 0 - 0.51 - stressed_fee(0.51))
        m, _ = study.first_trade(p, 0.08, 'follow_surprising')     # the mirror buys A NO at 1 - 0.48 + 1c
        self.assertEqual((m['side'], round(m['price'], 2)), ('no', 0.53))
        self.assertIsNone(study.first_trade(p, 0.08, 'follow_expected')[0])

    def test_an_underdog_falling_is_expected_and_the_lower_ticker_wins_a_tie(self):
        # three-way: A 0.50 favourite, B 0.30 drops 0.10, C 0.20 rises 0.10 at the same minute.
        ms = [market('A', 'yes'), market('B', 'no'), market('C', 'no')]
        p = study.Panel(ms, {'A': path(flat(0.49, 0.51, 10)),
                             'B': path(flat(0.29, 0.31, 2) + flat(0.19, 0.21, 8)),
                             'C': path(flat(0.19, 0.21, 2) + flat(0.29, 0.31, 8))})
        t, _ = study.first_trade(p, 0.08, 'follow_expected')
        self.assertEqual((t['ticker'], t['side'], t['favourite']), ('B', 'no', False))
        self.assertIsNone(study.first_trade(p, 0.08, 'fade_surprising')[0])   # C's rise loses the tie-break

    def test_a_band_skip_is_counted_and_the_scan_goes_on(self):
        a = flat(0.84, 0.86, 2) + flat(0.94, 0.96, 3) + flat(0.74, 0.76, 3) + flat(0.84, 0.86, 10)
        b = flat(0.14, 0.16, 18)
        t, skipped = study.first_trade(self.game(a, b), 0.08, 'follow_expected')
        self.assertEqual(skipped, {'no_quote': 0, 'band': 2})     # the rise to 0.95 twice: YES at 0.97 is outside
        self.assertEqual((t['side'], t['jump_ts'] - T0), ('yes', 8 * 60))   # the fall is surprising; the next rise trades
        self.assertAlmostEqual(t['price'], 0.87)

    def test_the_control_is_the_first_quiet_minute_ten_minutes_on(self):
        a = flat(0.59, 0.61, 2) + flat(0.69, 0.71, 30)
        b = flat(0.39, 0.41, 2) + flat(0.29, 0.31, 30)
        p = self.game(a, b)
        t, _ = study.first_trade(p, 0.08, 'follow_expected')
        c = study.control(p, t)
        self.assertEqual(c['n'], 2 + 10)
        self.assertAlmostEqual(c['price'], 0.72)
        self.assertAlmostEqual(c['pnl'], 1 - 0.72 - stressed_fee(0.72))

    def test_the_four_grid_rules_are_the_trials(self):
        cfg = study.spec()
        self.assertEqual(cfg['dev'], ['2025-08-01', '2026-03-31'])
        self.assertEqual(cfg['holdout'], ['2026-04-01', '2026-11-12'])
        grid = [c for c in study.configs(cfg) if c['set'] == 'grid']
        self.assertEqual([(c['J'], c['arm']) for c in grid],
                         [(0.08, 'follow_expected'), (0.08, 'fade_surprising'), (0.15, 'follow_expected'),
                          (0.15, 'fade_surprising')])
        self.assertTrue(all(c['lag'] == 1 and c['slip'] == 0.01 for c in grid))
        self.assertEqual((cfg['min_dev_trades'], cfg['min_holdout_games']), (300, 150))


class Sample(unittest.TestCase):
    def test_the_coverage_floor_moves_the_start_to_the_first_covered_month(self):
        gs = [{'event': f'E{i}', 'close': f'2025-{m}-15T00:00:00Z'} for i, m in enumerate(['08', '08', '09', '09', '10'])]
        has = {'E0': False, 'E1': False, 'E2': True, 'E3': False, 'E4': True}
        cov = study.coverage(gs, has, ('2025-08-01', '2025-12-31'))
        self.assertEqual(cov['start_month'], '2025-09')            # August: all missing; September: half
        self.assertEqual(cov['months_left'], 4)
        self.assertEqual(cov['months']['2025-11']['games'], 0)

    def test_the_bankroll_is_limited_by_free_cash(self):
        r = pd.DataFrame([{'entry_ts': 0, 'event': 'a', 'price': 0.5, 'fee': 0.0, 'size': 100, 'won': 1.0, 'pnl': 0.5,
                           'close_ts': 10},
                          {'entry_ts': 5, 'event': 'b', 'price': 0.5, 'fee': 0.0, 'size': 100, 'won': 0.0, 'pnl': -0.5,
                           'close_ts': 20}])
        with patch.object(study, 'BANKROLL', 60.0):
            b = study.bankroll(r, 365)
        self.assertAlmostEqual(b['net_usd'], 100 * 0.5 - 20 * 0.5)  # the second trade has $10 free: 20 contracts
        self.assertAlmostEqual(b['return_ann'], 40 / 60)


class CandleCache(unittest.TestCase):
    def test_an_unreadable_cache_file_is_downloaded_again(self):
        fresh = {'M-A': [[60, 40, 42, 5]]}
        bad = {'zero-filled': b'\x00' * 64, 'empty': b'', 'truncated': gzip.compress(b'{"M-A": [[60, 40')[:-6],
               'not json': gzip.compress(b'{"M-A": [[')}
        for name, raw in bad.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(study, 'CACHE', Path(tmp)), \
                    patch.object(study, 'market_candles', return_value=fresh['M-A']) as download:
                path = Path(tmp) / 'candles' / 'KXS' / 'EV.json.gz'
                path.parent.mkdir(parents=True)
                path.write_bytes(raw)
                self.assertEqual(study.event_candles('KXS', 'EV', [{'ticker': 'M-A'}], 0), fresh)
                download.assert_called_once()
                self.assertEqual(json.loads(gzip.decompress(path.read_bytes())), fresh)

    def test_a_good_cache_file_is_not_downloaded_again(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(study, 'CACHE', Path(tmp)), \
                patch.object(study, 'market_candles') as download:
            path = Path(tmp) / 'candles' / 'KXS' / 'EV.json.gz'
            path.parent.mkdir(parents=True)
            path.write_bytes(gzip.compress(b'{"M-A": [[60, 40, 42, 5]]}'))
            self.assertEqual(study.event_candles('KXS', 'EV', [{'ticker': 'M-A'}], 0), {'M-A': [[60, 40, 42, 5]]})
            download.assert_not_called()


class Bars(unittest.TestCase):
    def test_selection_and_the_develop_bar(self):
        grid = [{'J': 0.08, 'arm': 'a', 'trades': 299, 't_event': 5.0}, {'J': 0.15, 'arm': 'b', 'trades': 400, 't_event': 2.5,
                                                                          'mean_pnl': 0.01, 'beats_control': True}]
        sel = study.select(grid, 300)
        self.assertEqual(sel['J'], 0.15)
        self.assertTrue(study.dev_go(sel))
        self.assertFalse(study.dev_go(sel | {'beats_control': False}))
        self.assertFalse(study.dev_go(sel | {'t_event': 1.99}))
        self.assertIsNone(study.select(grid[:1], 300))

    def test_the_holdout_bar_uses_the_family_threshold(self):
        hold = {'games': 200, 'mean_pnl': 0.02, 't_event': 2.3, 't_date': 2.1, 'bankroll': {'return_ann': 0.10}}
        self.assertEqual(study.verdict(hold, 0.04, 150)[0], 'edge')
        self.assertEqual(study.verdict(hold | {'t_event': 2.2}, 0.04, 150)[0], 'no edge')
        self.assertEqual(study.verdict(hold | {'bankroll': {'return_ann': 0.05}}, 0.04, 150)[0], 'no edge')
        self.assertEqual(study.verdict(hold | {'games': 149}, 0.04, 150)[0], 'inconclusive')

    def test_the_trials_are_stamped_and_appended(self):
        with tempfile.TemporaryDirectory() as tmp:
            trials = Path(tmp) / 'trials.jsonl'
            trials.write_text('')
            grid = [{'J': 0.08, 'arm': 'follow_expected', 'trades': 3, 'games': 3, 'mean_pnl': 0.01, 't_event': 1.0,
                     't_date': 1.0, 'control': {'mean_pnl': 0.0}, 'bankroll': {'return_ann': 0.1}}]
            with patch.object(study, 'TRIALS', trials), \
                    patch.object(registry, '_checkout_provenance', return_value=('b' * 40, 'pinned')):
                study.append_trials(grid, ['2025-08-01', '2026-03-31'], 'now', {'x': pd.DataFrame({'a': [1]})},
                                    ('b' * 40, 'pinned'))
            row = json.loads(trials.read_text().splitlines()[0])
        self.assertEqual((row['experiment'], row['config']), (study.EXPERIMENT, {'J': 0.08, 'arm': 'follow_expected'}))
        self.assertTrue(row['data_fingerprint'].startswith('sha256:'))


if __name__ == '__main__':
    unittest.main()
