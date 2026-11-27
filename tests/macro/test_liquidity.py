"""Dollar liquidity and funding (lab.macro.liquidity): net liquidity and what moved it, reserves, SOFR against IORB. No
network."""
import json
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lab.macro import liquidity

WEDS = [date(2026, 8, 12) + timedelta(weeks=i) for i in range(9)]  # .. 2026-10-07


def csv(sid, rows):
    return f'observation_date,{sid}\n' + ''.join(f'{d.isoformat()},{v}\n' for d, v in rows)


def weekly(sid, values):
    return csv(sid, zip(WEDS, values))


def daily(sid, value, last=None):
    days = [WEDS[0] + timedelta(days=i) for i in range((WEDS[-1] - WEDS[0]).days + 2)]
    return csv(sid, [(d, last if last is not None and d == days[-1] else value) for d in days])


def data(tga_last=850_000, sofr=3.89):
    return {'WALCL': weekly('WALCL', [6_700_000] * 8 + [6_705_000]),
            'WTREGEN': weekly('WTREGEN', [900_000] * 8 + [tga_last]),
            'RRPONTSYD': daily('RRPONTSYD', 10.0),
            'WRESBAL': weekly('WRESBAL', [3_000_000] * 8 + [3_060_000]),
            'SOFR': daily('SOFR', sofr), 'EFFR': daily('EFFR', 3.88), 'IORB': daily('IORB', 3.90)}


def fetcher(d):
    def fetch(sid):
        if sid in d:
            return d[sid]
        raise OSError(sid)
    return fetch


class Liquidity(unittest.TestCase):
    def test_net_liquidity_and_the_part_that_moved_it(self):
        r = liquidity.read(fetcher(data()))
        json.dumps(r)
        p = r['net']['points'][-1]
        self.assertEqual((p['date'], p['value'], p['tga'], p['rrp']), ('2026-10-07', 5845.0, 850.0, 10.0))
        self.assertEqual(r['net']['change_1w'], {'since': '2026-09-30', 'net_bn': 55, 'fed_assets_bn': 5, 'tga_bn': -50,
                                                 'rrp_bn': 0})
        line, reserves, funding = r['read']
        self.assertIn('Net liquidity $5.84tn on 2026-10-07', line)
        self.assertIn('+$55bn on the week, +$55bn over four; mostly the TGA (+$50bn to liquidity); a tailwind', line)
        self.assertEqual(reserves, 'Bank reserves $3.06tn (+$60bn on the week)')
        self.assertEqual(funding, 'Funding: SOFR 3.89% vs IORB 3.90% (-1bp), calm')

    def test_a_small_move_is_no_wind_and_sofr_above_iorb_is_pressure(self):
        r = liquidity.read(fetcher(data(tga_last=880_000, sofr=3.97)))
        self.assertNotIn('wind', r['read'][0])
        self.assertEqual(r['funding']['sofr_iorb_bp'], 7)
        self.assertIn('pressure: banks paying up for overnight cash', r['read'][2])

    def test_a_failed_part_reads_as_its_own_error(self):
        d = data()
        del d['WTREGEN']
        r = liquidity.read(fetcher(d))
        self.assertEqual((r['series']['tga']['status'], r['series']['tga']['error']), ('error', 'OSError'))
        self.assertEqual(r['net']['points'], [])
        self.assertTrue(r['read'][0].startswith('Bank reserves'))

    def test_the_brief_leaves_it_out(self):
        # The desk analyst never cited this board in 139 posts (2026-10-14..23): the brief does not read it (2026-10-24).
        from lab.desk import brief
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}), \
                patch.object(liquidity, 'read', side_effect=AssertionError('read')):
            self.assertNotIn('liquidity', brief.facts({}, {}, {}, [], []))

    def test_the_route_serves_it(self):
        from terminal import marketdata
        with patch.object(liquidity, 'read', return_value={'read': []}):
            self.assertEqual(marketdata.handle('/api/liquidity', ''), (200, {'read': []}))


if __name__ == '__main__':
    unittest.main()
