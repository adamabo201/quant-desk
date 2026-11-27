import unittest
from datetime import date

from lab.research.studies import okx_basis_data as ob


class OkxBasisFeasibilityTest(unittest.TestCase):
    def test_last_friday_matches_known_okx_expiries(self):
        self.assertEqual(ob.last_friday(2021, 3), date(2021, 3, 26))
        self.assertEqual(ob.last_friday(2021, 12), date(2021, 12, 31))
        self.assertEqual(ob.last_friday(2023, 12), date(2023, 12, 29))
        self.assertEqual(ob.last_friday(2024, 3), date(2024, 3, 29))

    def test_expiry_windows_count(self):
        self.assertEqual(len(ob.quarterly_expiries(*ob.DEV_EXPIRIES)), 12)
        self.assertEqual(len(ob.quarterly_expiries(*ob.HOLD_EXPIRIES)), 11)
        self.assertEqual(ob.inst_id('BTC', 'USD', date(2021, 6, 25)), 'BTC-USD-210625')

    def test_window_cover(self):
        x = date(2021, 3, 26)
        days = [date.fromordinal(x.toordinal() - k) for k in range(1, 92)]
        self.assertEqual(ob.window_cover(days, x), 1.0)
        self.assertLess(ob.window_cover(days[:45], x), 0.9)

    def _rep(self, cover):
        rep = {'reachable': True, 'contracts': {}, 'spot': {c: {'cover': 1.0} for c in ob.COINS}}
        for coin in ob.COINS:
            for fam in ob.FAMILIES:
                for x in ob.quarterly_expiries(ob.DEV_EXPIRIES[0], ob.HOLD_EXPIRIES[1]):
                    rep['contracts'][ob.inst_id(coin, fam, x)] = {'cover': cover(coin, fam, x), 'in_file': False}
        return rep

    def test_verdict_needs_one_full_family_per_coin(self):
        v = ob.verdict(self._rep(lambda c, f, x: 1.0 if f == 'USD' else 0.0))
        self.assertTrue(v['feasible'])
        v = ob.verdict(self._rep(lambda c, f, x: 0.0 if (c == 'ETH' and x == date(2022, 6, 24)) else 1.0
                                 if f == 'USD' else 0.0))
        self.assertFalse(v['F2_dev_expiries'])
        self.assertFalse(v['feasible'])

    def test_verdict_spot_and_holdout(self):
        rep = self._rep(lambda c, f, x: 1.0 if x.year < 2025 else 0.0)
        v = ob.verdict(rep)
        self.assertTrue(v['F2_dev_expiries'])
        self.assertFalse(v['F3_holdout_expiries'])  # only 4 holdout expiries in 2024
        rep = self._rep(lambda c, f, x: 1.0)
        rep['spot']['ETH']['cover'] = 0.95
        self.assertFalse(ob.verdict(rep)['F4_spot'])


if __name__ == '__main__':
    unittest.main()
