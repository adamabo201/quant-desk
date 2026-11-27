"""The ladder monotonicity study (QUEUE row 74) on synthetic events and tapes: the matcher, the pair and develop."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np

from lab.research.studies import polymarket_ladder as ld
from lab.research.studies import polymarket_negrisk as nr

M = 60


def mk(title, question='', order=None, prices='["0", "1"]', cid=None, created='2025-01-02T00:00:00Z',
       closed='2026-06-01 00:00:00+00'):
    return {'cid': cid or title, 'question': question, 'title': title, 'order': order, 'created': created,
            'closed': closed, 'prices': prices, 'fees_enabled': False, 'fee_rate': 0.0}


class Dates(unittest.TestCase):
    def test_titles_parse_in_display_order_and_roll_the_year(self):
        ms = [mk('October 31', 'X by October 31?'), mk('December 31', 'X by December 31?'),
              mk('March 31', 'X by March 31?')]
        self.assertEqual(ld.date_values(ms, 2025), [date(2025, 10, 31), date(2025, 12, 31), date(2026, 3, 31)])
        self.assertEqual(ld.date_values([mk('June 30, 2026', 'X by June 30?'), mk('Dec 31', 'X by Dec 31?')], 2025),
                         [date(2026, 6, 30), date(2026, 12, 31)])

    def test_not_a_date_ladder(self):
        self.assertIsNone(ld.date_values([mk('June 30', 'X on June 30?'), mk('July 31', 'X by July 31?')], 2025))
        self.assertIsNone(ld.date_values([mk('Q2', 'X by Q2?'), mk('July 31', 'X by July 31?')], 2025))
        self.assertIsNone(ld.date_values([mk('June 30, 2026', 'X by'), mk('May 31, 2026', 'X by')], 2025))


class Thresholds(unittest.TestCase):
    def test_numbers_suffixes_and_directions(self):
        self.assertEqual(ld.threshold(mk('↑ 120,000')), ('↑ #', 'up', 120000.0))
        self.assertEqual(ld.threshold(mk('$110k', 'Will BTC be above $110k?')), ('$#', 'up', 110000.0))
        self.assertEqual(ld.threshold(mk('Inflation 40+')), ('Inflation #+', 'up', 40.0))
        self.assertEqual(ld.threshold(mk('↓ 80k')), ('↓ #', 'down', 80000.0))
        self.assertEqual(ld.threshold(mk('3.5%', 'Unemployment below 3.5%?'))[1:], ('down', 3.5))

    def test_ranges_signs_and_no_direction_are_dropped(self):
        self.assertIsNone(ld.threshold(mk('100-105k', 'Will BTC be above')))
        self.assertIsNone(ld.threshold(mk('between 3 and 4', 'above')))
        self.assertIsNone(ld.threshold(mk('Spread +1.5', 'Will B cover +1.5?')))   # a sign, not a direction
        self.assertIsNone(ld.threshold(mk('2.5', 'Total goals 2.5?')))
        self.assertIsNone(ld.threshold(mk('2.5', 'above or below 2.5?')))

    def test_ladders_order_nested_first_and_split_by_direction(self):
        ms = [mk('↑ 100k', cid='a'), mk('↑ 120k', cid='b'), mk('↓ 80k', cid='c'), mk('↓ 70k', cid='d'),
              mk('↑ 110k', cid='e')]
        got = dict((tuple(ms[i]['cid'] for i in ix), k) for k, ix in ld.ladders(ms, 2025))
        self.assertEqual(set(got), {('b', 'e', 'a'), ('d', 'c')})        # 120k in 110k in 100k; 70k in 80k
        dates = [mk('Dec 31', 'X by Dec 31?', order=1, cid='late'), mk('Jun 30', 'X by Jun 30?', order=0, cid='early')]
        self.assertEqual(ld.ladders(dates, 2025), [('date', [1, 0])])


class Pairs(unittest.TestCase):
    def ev(self, markets, **kw):
        return {'id': '9', 'volume': 1e5, 'tags': ['crypto'], 'markets': markets} | kw

    def test_adjacent_pairs_are_wide_yes_and_nested_no(self):
        ms = [mk('↑ 100k', cid='a', prices='["1", "0"]'), mk('↑ 110k', cid='b'), mk('↑ 120k', cid='c')]
        ps = ld.pairs([self.ev(ms)], 1e4, 2e7)
        self.assertEqual([p['cids'] for p in ps], [('b', 'c'), ('a', 'b')])
        a_b = ps[1]
        self.assertEqual([x['yes'] for x in a_b['legs']], [1.0, 1.0])     # a resolved YES; NO on b pays 1
        self.assertEqual(a_b['legs'][0]['rate'], 0.07)
        self.assertFalse(any(p['broken'] for p in ps))
        broken = ld.pairs([self.ev([mk('↑ 100k', cid='a'), mk('↑ 110k', cid='b', prices='["1", "0"]')])], 1e4, 2e7)
        self.assertTrue(broken[0]['broken'])
        self.assertEqual(ld.pairs([self.ev(ms, volume=5e3)], 1e4, 2e7), [])

    def test_pair_quotes_turn_the_nested_bid_into_its_no_ask(self):
        legs = [{'cid': 'w'}, {'cid': 'n'}]
        rows = [[100, 'w', 1, 0, 0.40, 5.0],     # w YES ask 0.40: kept
                [101, 'w', -1, 0, 0.38, 5.0],    # w YES bid: not part of the pair
                [102, 'n', -1, 0, 0.50, 7.0],    # n YES bid 0.50: n NO ask 0.50
                [103, 'n', 1, 1, 0.45, 7.0]]     # BUY NO at 0.45 is a YES bid 0.55: NO ask 0.45
        pq = ld.pair_quotes(nr.quotes(rows, legs), ('w', 'n'), legs)
        self.assertEqual(list(pq['leg']), [0, 1, 1])
        self.assertTrue((pq['kind'] == 1).all())
        np.testing.assert_allclose(pq['px'], [0.40, 0.50, 0.45])


class Develop(unittest.TestCase):
    def test_a_confirmed_violation_in_the_dev_window_is_one_trade_per_rule(self):
        t0 = 1_750_000_020 - 1_750_000_020 % M
        raw = [{'id': '9', 'volume': 1e5, 'tags': ['politics'],
                'markets': [mk('June 30', 'X by June 30?', order=0, cid='n'),
                            mk('December 31', 'X by December 31?', order=1, cid='w', prices='["1", "0"]')]}]
        rows = [[t0 - 10, 'w', 1, 0, 0.40, 50.0], [t0 - 10, 'n', -1, 0, 0.50, 30.0],    # nested bid above wide ask
                [t0 + 10, 'w', 1, 0, 0.41, 50.0], [t0 + 20, 'n', -1, 0, 0.50, 30.0]]
        cfg = ld.spec() | {'min_trades': 1, 'min_events': 1}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ld, 'events', return_value=raw), \
                mock.patch.object(nr, 'event_tape', return_value=rows), \
                mock.patch.object(ld, 'TRIALS', Path(d) / 'trials.jsonl'):
            scans, sample, _ = ld.collect(cfg['dev'], cfg, ld.rules(cfg))
            res = ld.develop(cfg)
            trials = (Path(d) / 'trials.jsonl').read_text().splitlines()
        self.assertEqual(len(trials), 8)
        self.assertEqual((sample['pairs'], sample['pairs_by_ladder']['date']), (1, 1))
        tr = scans['grid', 0][0]                                    # date, 15 min, 0.5c
        self.assertEqual(len(tr), 1)
        fee = 0.04 * 0.41 * 0.59 + 0.04 * 0.5 * 0.5
        self.assertAlmostEqual(tr['cost'].iloc[0], 0.41 + 0.50 + 0.02 + fee)
        self.assertAlmostEqual(tr['pnl'].iloc[0], 2 - tr['cost'].iloc[0])   # w YES and n NO both pay
        self.assertEqual(tr['size'].iloc[0], 30.0)
        self.assertTrue(all(g['trades'] == 0 for g in res['rules']['grid'] if g['ladder'] == 'threshold'))


if __name__ == '__main__':
    unittest.main()
