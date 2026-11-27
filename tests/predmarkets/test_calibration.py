"""Forecast scoring (``lab.predmarkets.calibration``): known Brier and Murphy answers, the decomposition identity as a generated
property, log-score clipping, skill against the market and edge after Kalshi and Polymarket fees. Synthetic only."""
from __future__ import annotations

import math
import unittest

from hypothesis import HealthCheck, given, settings, strategies as st

from lab.predmarkets import calibration as C, forecast_review, kalshi

BOUNDED = settings(derandomize=True, max_examples=200, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])
PAIRS = st.lists(st.tuples(st.floats(0, 1), st.sampled_from((0, 1))), min_size=1, max_size=60)


class KnownAnswers(unittest.TestCase):
    def test_perfect_and_climatology(self):
        d = C.decompose([(1, 1), (0, 0), (1, 1), (0, 0)])
        self.assertEqual((d['brier'], d['reliability'], d['resolution'], d['uncertainty']), (0.0, 0.0, 0.25, 0.25))
        clim = C.decompose([(0.5, 1), (0.5, 0)] * 3)
        self.assertAlmostEqual(clim['brier'], 0.25)
        self.assertAlmostEqual(clim['resolution'], 0.0)
        self.assertAlmostEqual(clim['reliability'], 0.0)
        self.assertAlmostEqual(clim['log_score'], math.log(2))

    def test_overconfident_forecast_has_reliability_loss(self):
        d = C.decompose([(0.9, 1), (0.9, 0)] * 5)
        self.assertAlmostEqual(d['reliability'], 0.16)
        self.assertAlmostEqual(d['brier'], 0.41)

    def test_table_bins(self):
        t = C.reliability_table([(0.05, 0), (0.95, 1), (1.0, 1), (0.55, 1)], bins=10)
        self.assertEqual([r['bin'] for r in t], [[0.0, 0.1], [0.5, 0.6], [0.9, 1.0]])
        self.assertEqual(t[-1]['n'], 2)  # p = 1.0 lands in the last bin

    def test_invalid_pairs_are_dropped(self):
        self.assertIsNone(C.decompose([]))
        self.assertIsNone(C.decompose([(1.2, 1), (float('nan'), 0), (True, 1), (0.5, 0.5), ('x', 1), None, (0.5,)]))
        self.assertEqual(C.decompose([(0.3, 0), (1.2, 1)])['n'], 1)

    def test_log_score_is_finite_on_certain_misses(self):
        self.assertAlmostEqual(C.log_loss(0.0, 1), -math.log(C.EPS))
        self.assertAlmostEqual(C.log_loss(1.0, 0), -math.log(C.EPS))

    def test_skill(self):
        s = C.skill([(0.8, 1), (0.2, 0)], [(0.6, 1), (0.4, 0)])
        self.assertAlmostEqual(s['skill'], 1 - 0.04 / 0.16)
        self.assertEqual(s['wins'], 2)
        self.assertIsNone(C.skill([(0.8, 1)], [(None, 1)]))
        self.assertIsNone(C.skill([(0.5, 1)], [(0.5, 0)]))  # different outcomes do not pair

    def test_edge_after_kalshi_fee(self):
        e = C.edge(0.70, 0.55, 0.60)
        self.assertEqual(e['side'], 'yes')
        self.assertAlmostEqual(e['yes'], 0.70 - 0.60 - kalshi.taker_fee(0.60))
        self.assertAlmostEqual(e['no'], 0.30 - 0.45 - kalshi.taker_fee(0.45))
        thin = C.edge(0.61, 0.59, 0.60)
        self.assertIsNone(thin['side'])
        self.assertIn('fee', thin['reason'])
        self.assertEqual(C.edge(0.2, 0.55, 0.60)['side'], 'no')
        self.assertEqual(C.edge(None, 0.5, 0.6)['reason'], 'no probability')
        self.assertEqual(C.edge(0.5, None, None)['reason'], 'no two-sided price')

    def test_polymarket_fee(self):
        self.assertEqual(C.fee(0.4, 10, 'polymarket'), 0.0)
        self.assertAlmostEqual(C.fee(0.4, 10, 'polymarket', polymarket_bps=100), 10 * 0.01 * 0.4)
        with self.assertRaises(ValueError):
            C.fee(0.4, 1, 'nyse')

    def test_realized(self):
        trades = [{'p': 0.8, 'bid': 0.5, 'ask': 0.55, 'outcome': 1}, {'p': 0.8, 'bid': 0.5, 'ask': 0.55, 'outcome': 0},
                  {'p': 0.5, 'bid': 0.49, 'ask': 0.51, 'outcome': 1}]
        r = C.realized(trades)
        self.assertEqual(r['n'], 2)  # the third clears no fee
        fee = kalshi.taker_fee(0.55)
        self.assertAlmostEqual(r['total'], (1 - 0.55 - fee) + (0 - 0.55 - fee))
        self.assertEqual(C.realized([])['n'], 0)


class TrackRecord(unittest.TestCase):
    def test_track_record_serves_the_decomposition(self):
        rows = [{'outcome': 1.0, 'brier_ai': 0.04, 'brier_market': 0.09, 'probability': 0.8, 'market_at_forecast': 0.7},
                {'outcome': 0.0, 'brier_ai': 0.25, 'brier_market': 0.16, 'probability': 0.5, 'market_at_forecast': 0.4}]
        rec = forecast_review.track_record(rows)
        self.assertEqual((rec['settled'], rec['ai_beats_market']), (2, 1))
        self.assertAlmostEqual(rec['decomposition']['brier'], (0.04 + 0.25) / 2)
        self.assertEqual(rec['vs_market']['n'], 2)

    def test_old_rows_without_probability_still_count(self):
        rec = forecast_review.track_record([{'outcome': 1.0, 'brier_ai': 0.04, 'brier_market': None}])
        self.assertEqual(rec['settled'], 1)
        self.assertIsNone(rec['decomposition'])


class Properties(unittest.TestCase):
    @BOUNDED
    @given(PAIRS, st.integers(1, 20))
    def test_decomposition_identity(self, pairs, bins):
        d = C.decompose(pairs, bins)
        self.assertAlmostEqual(d['brier'], d['reliability'] - d['resolution'] + d['uncertainty'] + d['within_bin'], places=9)
        self.assertGreaterEqual(d['reliability'], -1e-12)
        self.assertGreaterEqual(d['resolution'], -1e-12)
        self.assertLessEqual(d['uncertainty'], 0.25 + 1e-12)
        self.assertEqual(sum(r['n'] for r in d['table']), d['n'])

    @BOUNDED
    @given(st.lists(st.tuples(st.sampled_from([i / 10 for i in range(11)]), st.sampled_from((0, 1))), min_size=1, max_size=60))
    def test_within_bin_vanishes_with_one_value_per_bin(self, pairs):
        # forecasts on the 0.1 grid with bins of width 0.1: each bin holds one forecast value (1.0 joins 0.9's bin,
        # so leave 0.9 out when 1.0 is present to keep one value per bin)
        if any(p == 1.0 for p, _ in pairs):
            pairs = [(p, o) for p, o in pairs if p != 0.9]
        self.assertAlmostEqual(C.decompose(pairs, 10)['within_bin'], 0.0, places=9)

    @BOUNDED
    @given(st.floats(0, 1), st.floats(0.02, 0.97), st.floats(0.0, 0.02))
    def test_edge_never_exceeds_the_raw_gap(self, p, ask, half):
        bid = max(0.01, ask - 2 * half)
        e = C.edge(p, bid, ask)
        if e['yes'] is not None:
            self.assertLessEqual(e['yes'], p - ask + 1e-12)
        if e['no'] is not None:
            self.assertLessEqual(e['no'], bid - p + 1e-12)


def _row(market, p, m, o, day='2026-12-01', version='v1', history=None):
    return {'market': market, 'probability': p, 'outcome': o, 'settled_at': f'{day}T19:00:00', 'model': 'm',
            'prompt_version': version,
            'history': history if history is not None else [{'at': '2026-11-19T12:45:00Z', 'action': 'set', 'p': p, 'mid': m}]}


class VersusMarket(unittest.TestCase):
    """E8 (#2801) on fixtures: every pair scored, weighted per ticker, clustered by family; counts between looks."""

    def test_known_mean_skill_and_families(self):
        rows = [_row('KXCPI-26NOV-T0.3', 0.8, 0.6, 1), _row('KXCPIYOY-26DEC-T3', 0.3, 0.5, 0),
                _row('KXFEDDECISION-26DEC-H25', 0.4, 0.2, 1, version='v2')]
        r = C.versus_market(rows, draws=200)
        d = [(0.2 ** 2 - 0.4 ** 2), (0.3 ** 2 - 0.5 ** 2), (0.6 ** 2 - 0.8 ** 2)]
        self.assertEqual((r['n'], r['clusters']), (3, 2))                # KXCPI and KXCPIYOY are one family
        self.assertAlmostEqual(r['mean'], sum(d) / 3)
        self.assertAlmostEqual(r['skill'], 1 - (0.04 + 0.09 + 0.36) / (0.16 + 0.25 + 0.64))
        self.assertEqual(r['versions'], {'m@v1': 2, 'm@v2': 1})
        self.assertLessEqual(r['ci'][0], r['mean'])
        self.assertGreaterEqual(r['ci'][1], r['mean'])
        self.assertEqual(r['verdict'], 'insufficient')

    def test_every_pair_counts_and_each_ticker_weighs_one(self):
        """The review's blocker: a move toward the market after it went against the forecast does not erase the
        losing pair, and a retired forecast is scored at the outcome."""
        hist = [{'at': '2026-11-19T12:45:00Z', 'action': 'set', 'p': 0.8, 'mid': 0.5},
                {'at': '2026-11-20T12:45:00Z', 'action': 'move', 'p': 0.3, 'mid': 0.2},
                {'at': '2026-11-21T12:45:00Z', 'action': 'retire', 'p': 0.3, 'mid': 0.1}]
        moved = _row('KXA-1', 0.3, 0.2, 0, history=hist)
        r = C.versus_market([moved, _row('KXB-1', 0.6, 0.6, 1)], draws=100)
        d_a = ((0.8 ** 2 - 0.5 ** 2) + (0.3 ** 2 - 0.2 ** 2)) / 2           # set and move; the retire is not scored
        self.assertAlmostEqual(r['mean'], (d_a + 0.0) / 2)
        self.assertEqual(r['n'], 2)

    def test_one_row_per_ticker_and_none_without_history(self):
        early = _row('KXA-1', 0.9, 0.5, 1, history=[{'at': '2026-11-19T06:45:00Z', 'action': 'set', 'p': 0.9, 'mid': 0.5}])
        late = _row('KXA-1', 0.1, 0.5, 1, history=[{'at': '2026-11-19T18:45:00Z', 'action': 'set', 'p': 0.1, 'mid': 0.5}])
        r = C.versus_market([late, early, _row('KXB-1', 0.5, 0.5, 1, history=[])], draws=100)
        self.assertEqual((r['n'], r['duplicates'], r['no_history']), (1, 1, 1))
        self.assertAlmostEqual(r['mean'], (0.9 - 1) ** 2 - (0.5 - 1) ** 2)   # the first writer's row, p 0.9

    def test_unscoreable_rows_are_dropped_and_empty_is_safe(self):
        bad = [{'at': 'x', 'action': 'set', 'p': True, 'mid': 0.5}, {'at': 'x', 'action': 'set', 'p': 0.5, 'mid': None}]
        r = C.versus_market([_row('KXA-1', 0.5, 0.5, 1, history=bad), 'x', _row('KXA-3', 0.5, 0.5, 2)])
        self.assertEqual((r['n'], r['mean'], r['ci'], r['verdict'], r['no_history']), (0, None, None, 'insufficient', 1))
        self.assertEqual(r['needed'], {'0.02': 283, '0.01': 1131})   # planning SD 0.12 under PLAN_MIN events
        self.assertEqual(r['still_needed'], r['needed'])

    def test_counts_between_looks_carry_no_result(self):
        c = C.counts([_row('KXA-1', 0.9, 0.5, 1), _row('KXB-1', 0.2, 0.5, 0)])
        self.assertEqual((c['n'], c['clusters']), (2, 2))
        self.assertFalse({'mean', 'ci', 'skill', 'verdict'} & set(c))

    def test_cluster_floor_is_twenty_families(self):
        def rows(fams):
            return [_row(f'KXS{i % fams}-26-{i}', 0.9 if i % 3 else 0.2, 0.6, 1 if i % 3 else 0) for i in range(60)]
        self.assertEqual(C.versus_market(rows(12), draws=500)['verdict'], 'insufficient')   # would pass at 10
        self.assertEqual(C.versus_market(rows(20), draws=500)['verdict'], 'skill')

    def test_decision_rule(self):
        beat = [_row(f'KXS{i % 20}-26-{i}', 0.9 if i % 3 else 0.2, 0.6, 1 if i % 3 else 0) for i in range(60)]
        self.assertEqual(C.versus_market(beat, draws=500)['verdict'], 'skill')
        lose = [_row(r['market'], 0.6, r['probability'], r['outcome']) for r in beat]
        self.assertEqual(C.versus_market(lose, draws=500)['verdict'], 'worse than the market')
        tie = [_row(f'KXS{i % 20}-26-{i}', 0.6, 0.6, i % 2) for i in range(60)]
        self.assertEqual(C.versus_market(tie, draws=500)['verdict'], 'no skill')

    def test_clustering_widens_the_interval(self):
        """Correlated tickers inside one family are one bet: the same 60 events in 6 families give a wider interval
        than in 60 families."""
        def rows(size):
            return [_row(f'KXF{i // size}-26-{i}', 0.7 if (i // 10) % 2 else 0.6, 0.55, (i // 10) % 2) for i in range(60)]
        wide, narrow = C.versus_market(rows(10), draws=2000), C.versus_market(rows(1), draws=2000)
        self.assertGreater(wide['ci'][1] - wide['ci'][0], narrow['ci'][1] - narrow['ci'][0])

    def test_window_opens_after_the_first_seed_and_looks_cut_off(self):
        seed = [{'at': '2026-11-24T06:45:00Z', 'action': 'seed', 'p': 0.5, 'mid': 0.5}]
        self.assertEqual(C.window_start([_row('KXA-1', 0.5, 0.5, 1, history=seed)]), '2026-11-25')
        early = [{'at': '2026-11-16T06:45:00Z', 'action': 'seed', 'p': 0.5, 'mid': 0.5}]
        self.assertEqual(C.window_start([_row('KXA-1', 0.5, 0.5, 1, history=early)]), C.E8_START)
        self.assertIsNone(C.window_start([_row('KXA-1', 0.5, 0.5, 1, history=[])]))
        rows = [_row('KXA-1', 0.7, 0.5, 1, day='2026-11-19'), _row('KXA-2', 0.7, 0.5, 1, day='2026-11-20'),
                _row('KXB-1', 0.2, 0.4, 0, day='2027-01-14'), _row('KXB-2', 0.2, 0.4, 0, day='2027-01-15')]
        self.assertEqual([r['market'] for r in C.in_window(rows, C.E8_START, C.E8_LOOKS[0])], ['KXA-2', 'KXB-1'])
        self.assertEqual(C.versus_market(rows, draws=300), C.versus_market(rows, draws=300))
        self.assertEqual((C.family('KXFEDDECISION-26DEC-H25'), C.family('KXHIGHNY-26DEC01-T50'), C.family('KXNBA-X')),
                         ('fed', 'temperature', 'KXNBA'))


if __name__ == '__main__':
    unittest.main()
