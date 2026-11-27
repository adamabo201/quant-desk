"""Why a held name moved (lab.desk.attribution) and the sector rotation the brief gets (regime.streak, sector_brief). No network."""
import json
import unittest

import numpy as np

from lab.desk import attribution


def bars_from(rets, start=100.0):
    closes = [start]
    for r in rets:
        closes.append(closes[-1] * (1 + r / 100))
    return [{'d': f'd{i}', 'c': c} for i, c in enumerate(closes)]


def snap(move, prev=100.0):
    return {'price': prev * (1 + move / 100), 'prev_close': prev}


rng = np.random.default_rng(3)
N = 80
F = {f: rng.normal(0, 1, N) for f, _ in attribution.FACTORS}
EEM = 1.0 * F['SPY'] - 0.8 * F['UUP'] + rng.normal(0, 0.3, N)  # an emerging-markets ETF: equities and a weak dollar
BARS = {**{f: bars_from(v) for f, v in F.items()}, 'EEM': bars_from(EEM), 'NOISE': bars_from(rng.normal(0, 1, N))}
LIVE = {'SPY': snap(-1.1), 'TLT': snap(-0.2), 'UUP': snap(0.6), 'USO': snap(0.1)}


class Attribution(unittest.TestCase):
    def test_a_name_that_moved_with_the_market_is_explained_by_its_factors(self):
        r = attribution.split('EEM', BARS, {**LIVE, 'EEM': snap(-1.8)})
        json.dumps(r)
        self.assertEqual(r['verdict'], 'moved with the market')
        self.assertAlmostEqual(r['explained_pts'], -1.6, delta=0.25)
        self.assertGreater(r['r2'], 0.8)
        self.assertTrue(r['text'].startswith('EEM -1.8%: '))
        self.assertIn('the S&P 500 and the dollar', r['text'])

    def test_a_move_the_factors_miss_is_its_own(self):
        r = attribution.split('EEM', BARS, {**LIVE, 'EEM': snap(4.0)})
        self.assertEqual(r['verdict'], 'mostly its own move')
        self.assertGreater(r['own_pts'], 5)

    def test_nothing_is_split_without_a_fit_a_move_or_the_data(self):
        self.assertIsNone(attribution.split('NOISE', BARS, {**LIVE, 'NOISE': snap(3.0)}))  # the factors do not describe it
        self.assertIsNone(attribution.split('EEM', BARS, {**LIVE, 'EEM': snap(0.2)}))  # too small
        self.assertIsNone(attribution.split('SPY', BARS, LIVE))  # a factor itself
        self.assertIsNone(attribution.split('EEM', {**BARS, 'EEM': BARS['EEM'][-30:]}, {**LIVE, 'EEM': snap(-2)}))
        self.assertIsNone(attribution.split('EEM', BARS, {'EEM': snap(-2)}))  # no factor snapshots

    def test_moves_covers_held_stocks_and_etfs_only(self):
        account = {'positions': [{'symbol': 'EEM'}, {'symbol': 'BTCUSD', 'asset_class': 'crypto'}, {'symbol': 'SPY'}]}
        out = attribution.moves(account, BARS, {**LIVE, 'EEM': snap(-1.8)})
        self.assertEqual([r['symbol'] for r in out], ['EEM'])
        self.assertEqual(attribution.moves(None, BARS, LIVE), [])

    def test_the_market_read_and_the_brief_carry_the_held_moves(self):
        from unittest.mock import patch
        from lab.desk import regime
        from tests.desk import test_regime as tr
        row = attribution.split('EEM', BARS, {**LIVE, 'EEM': snap(-1.8)})
        with patch.object(regime, 'rules', return_value=tr.RULES), patch.object(attribution, 'moves', return_value=[row]):
            r = regime.build(tr.INTEL, tr.ACCOUNT, tr.PLAN, {}, tr.HEDGE, tr.CARDS, inputs=tr.inputs(), now=tr.NOW)
        self.assertNotIn('errors', r)
        self.assertEqual(r['held_moves'], [row])
        self.assertEqual(regime.brief_facts(r)['held_moves'], [row['text']])



class Sectors(unittest.TestCase):
    def test_a_run_counts_closes_one_way_back_from_the_last(self):
        from lab.desk import regime
        self.assertEqual([regime.streak(x) for x in ([1, 2, 3, 2, 1, 0.5], [1, 2, 3, 4], [1, 1], [1])], [-3, 3, 0, None])

    def test_the_brief_gets_the_rotation_in_words(self):
        from lab.desk import regime
        rows = [{'symbol': s, 'session': '2026-10-13', 'vs_spy_21d': v, 'trend': t, 'streak': k, 'status': 'ok'}
                for s, v, t, k in (('XLU', 0.031, 'above', 2), ('XLK', -0.042, 'below', -7), ('XLE', 0.012, 'above', 4),
                                   ('XLF', -0.004, 'above', 1))] + [{'symbol': 'XLB', 'status': 'missing', 'vs_spy_21d': None}]
        b = regime.sector_brief(rows)
        self.assertEqual(b['leaders'][0], 'XLU +3.1% vs SPY over 21 sessions')
        self.assertEqual(b['laggards'][0], 'XLK -4.2% vs SPY over 21 sessions')
        self.assertEqual(b['below_200d'], ['XLK'])
        self.assertEqual(b['runs'], ['XLK down 7 sessions in a row', 'XLE up 4 sessions in a row'])
        self.assertIsNone(regime.sector_brief([]))

    def test_the_sector_table_serves_the_run_with_its_metric(self):
        from lab.desk import regime
        from tests.desk import test_regime as tr
        bars = tr.market(up=True)
        bars['XLK'] = [dict(r) for r in bars['SPY']]
        for i, r in enumerate(bars['XLK'][-5:]):
            r['c'] = 100 - i
        row = next(r for r in regime.sectors(bars, tr.NOW) if r['symbol'] == 'XLK')
        self.assertLessEqual(row['streak'], -4)
        self.assertEqual(row['metrics']['streak']['status'], 'ok')


if __name__ == '__main__':
    unittest.main()
