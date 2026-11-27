"""What is unusual in macro, ranked (lab.macro.flags): deterministic, over the reads the brief already loads."""
import unittest
from unittest.mock import patch

from lab.macro import flags as macro_flags


def series(**kw):
    return {'status': 'ok', 'name': '', 'text': '', **kw}


RATES = {'series': {
    'two_year': series(name='2-year Treasury', value=4.79, rank_1y=96),
    'ten_year': series(name='10-year Treasury', value=5.21, rank_1y=97, change_1w_bp=-24),
    'real_10y': series(name='10-year real yield (TIPS)', value=1.1, rank_1y=2),
    'hy_oas': series(name='High-yield spread (OAS)', value=3.5, rank_1y=60, change_1w_bp=30),
    'thirty_year': {'status': 'error'}}}
LIQ = {'net': {'change_1w': {'net_bn': -150}, 'points': [{'date': '2026-10-07'}]},
       'funding': {'state': 'pressure: banks paying up for overnight cash', 'sofr_iorb_bp': 8}}
EXP = {'series': {'forward_5y5y': series(value=2.4, change_1m_bp=20)}}
LAB = {'sahm': {'value': 0.4, 'month': 'Sep 2026'}, 'claims': {'initial': {'change_y_y_pct': 15.0}}}


class MacroFlags(unittest.TestCase):
    def test_each_kind_of_flag_ranked(self):
        f = macro_flags.flags(RATES, LIQ, EXP, LAB)
        self.assertEqual(len(f), macro_flags.TOP)
        self.assertEqual([x['score'] for x in f], sorted((x['score'] for x in f), reverse=True))
        every = macro_flags._rates(RATES) + macro_flags._liquidity(LIQ) + macro_flags._expectations(EXP) + macro_flags._labor(LAB)
        what = [x['what'] for x in every]
        self.assertIn('Highs of the past year: 2-year Treasury 4.79%, 10-year Treasury 5.21%', what)
        self.assertIn('Lows of the past year: 10-year real yield (TIPS) 1.10%', what)
        self.assertIn('10-year -24bp this week', what)
        self.assertIn('High-yield spread +30bp this week', what)
        self.assertIn('Net liquidity -$150bn in the week to 2026-10-07', what)
        self.assertIn('SOFR +8bp over IORB', what)
        self.assertIn('5y5y inflation forward +20bp on the month', what)
        self.assertIn('Sahm rule 0.40 (Sep 2026)', what)
        self.assertIn('Initial claims +15.0% on a year ago', what)
        self.assertEqual(f[0]['what'], 'SOFR +8bp over IORB')  # 70 + 3 * 8

    def test_hot_and_cold_prints(self):
        ok = lambda **kw: {'status': 'ok', 'period': 'Sep 2026', **kw}
        prints = {'series': {'cpi': ok(name='CPI', mom_pct=0.65), 'core_cpi': ok(name='Core CPI', mom_pct=0.3),
                             'pce': ok(name='PCE prices', mom_pct=-0.2), 'core_pce': {'status': 'error'},
                             'payrolls': ok(change_k=-40), 'unemployment': ok(value=4.4, previous=4.1)}}
        got = {f['what']: (f['why'], f['score']) for f in macro_flags._prints(prints)}
        self.assertEqual(got, {'CPI +0.65% m/m (Sep 2026)': ('hot: about 8.1% annualized', 77),
                               'PCE prices -0.20% m/m (Sep 2026)': ('cold: about -2.4% annualized', 60),
                               'Nonfarm payrolls -40k (Sep 2026)': ('jobs lost', 75),
                               'Unemployment rate 4.4% from 4.1% (Sep 2026)': ('a jump in one month', 65)})
        extreme = {'side': 'highest', 'months': 31, 'since': None, 'record_from': 'Feb 2024'}
        prints['series']['ppi'] = ok(name='PPI final demand', mom_pct=1.34, extreme=extreme)
        prints['series']['cpi']['extreme'] = {'side': 'highest', 'months': 8, 'since': 'Jan 2026', 'record_from': 'Feb 2024'}
        got = {f['what']: f['why'] for f in macro_flags._prints(prints)}
        self.assertEqual(got['PPI final demand +1.34% m/m (Sep 2026)'], 'the highest since at least Feb 2024')
        self.assertEqual(got['CPI +0.65% m/m (Sep 2026)'], 'hot: about 8.1% annualized, the highest since Jan 2026')
        calm = {'series': {'cpi': ok(name='CPI', mom_pct=0.2), 'payrolls': ok(change_k=150),
                           'unemployment': ok(value=4.2, previous=4.1)}}
        self.assertEqual(macro_flags.flags(prints_read=calm), [])
        self.assertEqual(macro_flags.flags(prints_read=prints)[0]['what'], 'CPI +0.65% m/m (Sep 2026)')

    def test_an_ordinary_day_has_no_flags(self):
        calm = {'series': {'ten_year': series(name='10-year Treasury', value=4.0, rank_1y=50, change_1w_bp=3)}}
        self.assertEqual(macro_flags.flags(calm, {}, {'series': {'forward_5y5y': series(value=2.3, change_1m_bp=2)}},
                                           {'sahm': {'value': 0.1, 'month': 'Sep 2026'}}), [])
        self.assertEqual(macro_flags.flags(), [])

    def test_the_brief_carries_the_flags(self):
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}):
            got = brief.facts({}, {}, {}, [], [], rates_read=RATES)['macro_flags']  # the brief flags rates, prints, dollar
            self.assertEqual(got, macro_flags.brief_text(macro_flags.flags(RATES)))
            self.assertTrue(got)
            self.assertNotIn('(liquidity)', ' '.join(got))
            self.assertEqual(brief.facts({}, {}, {}, [], [])['macro_flags'], [])


if __name__ == '__main__':
    unittest.main()
