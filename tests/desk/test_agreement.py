import json
import unittest
from pathlib import Path

from lab.desk import agreement

PLAN = json.loads((Path(__file__).parents[1] / 'fixtures' / 'plan_2026-10-08_full.json').read_text())


def desk(**extra):
    return {'plan': PLAN, 'accounts': {'positions_index': [{'symbol': 'SPY', 'qty': 11, 'side': 'long'},
                                                           {'symbol': 'IEF', 'qty': -22, 'side': 'short'},
                                                           {'symbol': 'BTCUSD', 'qty': 0.1, 'side': 'long'}]}} | extra


def row(out, symbol):
    return next(r for r in out['rows'] if r['symbol'] == symbol)


class Agreement(unittest.TestCase):
    def test_rule_sleeves_agree_split_or_stand_alone(self):
        out = agreement.build(desk())
        spy, ief, btc = row(out, 'SPY'), row(out, 'IEF'), row(out, 'BTCUSD')
        self.assertEqual((spy['status'], spy['held']), ('agree', 'long'))
        self.assertEqual([v['stance'] for v in spy['votes']], ['long', 'long'])
        self.assertEqual(ief['status'], 'split')  # the trend sleeve is out, momentum L/S is short
        self.assertEqual(btc['status'], 'agree')  # 'BTC/USD' in the plan and 'BTCUSD' in the account are one name
        self.assertEqual(row(out, 'EEM')['status'], 'single')
        self.assertIn('Methods split: etf-sma-trend out, etf-tsmom-ls short. We hold it short.', ief['text'])
        # QQQ: momentum L/S tracks it with 0 shares, nobody else holds or wants it: not listed
        self.assertNotIn('QQQ', [r['symbol'] for r in out['rows']])
        self.assertEqual(sum(out['counts'].values()), len(out['rows']))

    def test_opposed_sleeves_sort_first(self):
        plan = json.loads(json.dumps(PLAN))
        plan['value']['sleeves']['etf-sma-trend']['shares']['TLT'] = 5
        out = agreement.build(desk(plan=plan))
        self.assertEqual((out['rows'][0]['symbol'], out['rows'][0]['status']), ('TLT', 'opposed'))

    def test_ai_votes_keep_is_no_vote_exit_is_flat_veto_is_a_pass(self):
        d = desk(ai_ideas={'open': [{'symbol': 'NFLX', 'side': 'short', 'id': 'nflx', 'status': 'open'}]},
                 analyst={'reviews': {'items': [{'venue': 'alpaca', 'symbol': 'SPY', 'verdict': 'keep', 'why': 'no news'},
                                                {'venue': 'alpaca', 'symbol': 'DBC', 'verdict': 'exit', 'why': 'thesis broken'},
                                                {'venue': 'alpaca', 'symbol': 'IEF', 'verdict': 'watch', 'why': 'Fed'}]},
                          'ideas': {'items': [], 'vetoed': [{'venue': 'alpaca', 'symbol': 'AMD', 'side': 'short', 'id': 'amd',
                                                                'risk_check': {'verdict': 'veto', 'reason': 'no cause'}}]}})
        out = agreement.build(d)
        self.assertEqual(row(out, 'SPY')['status'], 'agree')  # keep adds no agreement, and takes none away
        self.assertEqual(row(out, 'DBC')['status'], 'split')  # both sleeves long, the analyst says exit
        self.assertTrue(row(out, 'IEF')['watch'])
        amd = row(out, 'AMD')
        self.assertEqual((amd['status'], amd['votes'][0]['stance']), ('single', 'pass'))
        self.assertIn('no cause', amd['votes'][0]['detail'])
        self.assertEqual(row(out, 'NFLX')['votes'][0]['stance'], 'short')

    def test_kalshi_forecast_against_the_markets(self):
        f = lambda bid, ask, ext: {'market': 'KXFED-X', 'status': 'active', 'probability': 0.6, 'low': 0.5, 'high': 0.7,  # noqa: E731
                                   'author': 'desk analyst', 'marks': [{'bid': bid, 'ask': ask, 'ext_p': ext}]}
        status = lambda fc: agreement.build({'forecasts': [fc]})['rows'][0]['status']  # noqa: E731
        self.assertEqual(status(f(0.3, 0.34, 0.31)), 'opposed')
        self.assertEqual(status(f(0.58, 0.62, None)), 'agree')
        self.assertEqual(status(f(0.3, 0.34, None)), 'split')
        self.assertEqual(status(f(None, None, None)), 'single')
        self.assertEqual(agreement.build({'forecasts': [f(0.3, 0.34, 0.31) | {'status': 'settled'}]})['rows'], [])

    def test_missing_or_odd_inputs_build_an_empty_view(self):
        for d in (None, {}, {'plan': {'error': 'ReadFailed', 'value': None}}, {'plan': {'value': {'sleeves': {'x': None}}}}):
            out = agreement.build(d)
            self.assertEqual(out['rows'], [])
            self.assertEqual(set(out['counts']), set(agreement.STATUSES))


if __name__ == '__main__':
    unittest.main()
