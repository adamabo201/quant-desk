"""The Polymarket shadow book (lab/predmarkets/poly_shadow.py): the parity signal's Polymarket leg, recorded and settled.
No order is sent; every network read is a recorded fixture (tests/fixtures/predmarkets/poly_shadow_2026-11-13.json)."""
import json
import sqlite3
import unittest
from pathlib import Path

from lab.predmarkets import poly_shadow
from lab.scanners import engine as scanners

FIXTURE = json.loads((Path(__file__).resolve().parents[1] / 'fixtures' / 'predmarkets' / 'poly_shadow_2026-11-13.json')
                     .read_text(encoding='utf-8'))
OPEN, BOOK_NO, CLOSED_NO = FIXTURE['open_market'], FIXTURE['book_no'], FIXTURE['closed_no_market']
RECORDED = '2026-11-13T20:00:00+00:00'


def signal(sid='s1', direction='kalshi_yes_poly_no', slug=OPEN['slug'], side='yes', price=0.004, fee=0.01, **meta):
    leg = {'poly_no_ask': 0.995} if direction == 'kalshi_yes_poly_no' else {'poly_ask': 0.40}
    return {'id': sid, 'scanner': 'probability_parity', 'market': 'KXFED-26DEC-T3.50', 'close_at': '2026-12-09T19:00:00Z',
            'side': side, 'price': price, 'fee': fee, 'created_at': RECORDED,
            'meta': json.dumps({'direction': direction, 'poly_slug': slug, **leg, **meta})}


class PolyShadow(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.con.row_factory = sqlite3.Row
        scanners._init_schema(self.con)
        self.urls = []

    def get(self, routes):
        def fetch(url):
            self.urls.append(url)
            for part, body in routes.items():
                if part in url:
                    if isinstance(body, Exception):
                        raise body
                    return body
            raise AssertionError(f'unexpected url {url}')
        return fetch

    def insert(self, s):
        self.con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                         'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', (s['id'], s['scanner'], s['created_at'], s['market'], s['close_at'],
                                                             s['side'], s['price'], s['fee'], 0.5, 0.5, 0.03, s['meta']))

    def test_records_the_no_leg_at_the_live_ask_with_clob_depth_and_the_markets_own_taker_fee(self):
        row = poly_shadow.record(self.con, signal(), OPEN, self.get({'clob.polymarket.com/book': BOOK_NO}), now=RECORDED)
        no_token = json.loads(OPEN['clobTokenIds'])[1]
        self.assertEqual(self.urls, [f'{poly_shadow.CLOB}/book?token_id={no_token}'])
        self.assertEqual((row['side'], row['poly_token_id'], row['limit_price'], row['size']), ('no', no_token, 0.995, 1.0))
        # only the 0.995 level of the recorded NO book is at or below the limit
        self.assertEqual(row['depth_at_limit'], 1720.12)
        self.assertIsNone(row['book_error'])
        self.assertEqual(row['fee_rate'], OPEN['feeSchedule']['rate'])
        self.assertAlmostEqual(row['fee'], 0.05 * 0.995 * 0.005, places=6)
        self.assertEqual(row['settles_at'], OPEN['endDate'])
        stored = dict(self.con.execute('SELECT * FROM poly_shadow_orders').fetchone())
        self.assertEqual((stored['key'], stored['kalshi_ticker'], stored['poly_slug']), ('s1', 'KXFED-26DEC-T3.50', OPEN['slug']))

    def test_a_poly_yes_leg_takes_the_yes_token(self):
        row = poly_shadow.record(self.con, signal(direction='poly_yes_kalshi_no', side='no'), OPEN,
                                 self.get({'clob': {'asks': [{'price': '0.41', 'size': '9'}, {'price': '0.40', 'size': '5'}]}}))
        self.assertEqual((row['side'], row['poly_token_id'], row['limit_price'], row['depth_at_limit']),
                         ('yes', json.loads(OPEN['clobTokenIds'])[0], 0.40, 5.0))

    def test_an_unreadable_book_is_shown_on_the_row_never_a_zero_depth(self):
        row = poly_shadow.record(self.con, signal(), OPEN, self.get({'clob': OSError('offline')}))
        self.assertIsNone(row['depth_at_limit'])
        self.assertEqual(row['book_error'], 'book unavailable: OSError')

    def test_a_fee_free_market_records_zero_fee_and_a_non_parity_signal_records_nothing(self):
        row = poly_shadow.record(self.con, signal(), {**OPEN, 'feesEnabled': False}, self.get({'clob': BOOK_NO}))
        self.assertEqual((row['fee'], row['fee_rate']), (0.0, 0.0))
        self.assertIsNone(poly_shadow.record(self.con, {**signal('s2'), 'meta': '{}'}, OPEN, self.get({})))
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM poly_shadow_orders').fetchone()[0], 1)

    def test_recording_twice_keeps_the_first_row(self):
        get = self.get({'clob': BOOK_NO})
        poly_shadow.record(self.con, signal(), OPEN, get, now=RECORDED)
        poly_shadow.record(self.con, signal(), OPEN, get, now='2026-11-14T00:00:00+00:00')
        self.assertEqual([r[0] for r in self.con.execute('SELECT recorded_at FROM poly_shadow_orders')], [RECORDED])

    def test_a_resolved_no_market_settles_the_yes_leg_at_zero_and_the_pair_at_its_locked_edge(self):
        s = signal(direction='poly_yes_kalshi_no', slug=CLOSED_NO['slug'], side='no', price=0.55, fee=0.02)
        self.insert(s)
        market = {**CLOSED_NO, 'endDate': '2026-11-13T00:00:00Z'}
        poly_shadow.record(self.con, s, market, self.get({'clob': {'asks': [{'price': '0.40', 'size': '10'}]}}))
        # before Kalshi settles: the leg settles, the pair waits
        out = poly_shadow.settle(self.con, self.get({'gamma-api': [market]}), now='2026-11-14T00:00:00+00:00')
        self.assertEqual(out, {'settled': 1, 'paired': 0, 'failed': 0})
        leg = self.con.execute('SELECT * FROM poly_shadow_orders').fetchone()
        fee = leg['fee']
        self.assertGreater(fee, 0)
        self.assertEqual(leg['outcome'], 0.0)
        self.assertAlmostEqual(leg['pnl'], -0.40 - fee)
        self.assertIsNone(leg['pair_pnl'])
        # Kalshi settles NO (YES outcome 0): its NO leg pays 1 - 0.55 - 0.02, as engine.resolve scores it
        self.con.execute("UPDATE signals SET resolved_at='2026-11-14T00:05:00+00:00', outcome=0, pnl=? WHERE id=?",
                         (1 - 0.55 - 0.02, s['id']))
        self.assertEqual(poly_shadow.settle(self.con, self.get({}), now='2026-11-14T00:10:00+00:00'),
                         {'settled': 0, 'paired': 1, 'failed': 0})
        pair = self.con.execute('SELECT pair_pnl FROM poly_shadow_orders').fetchone()[0]
        self.assertAlmostEqual(pair, 1 - 0.40 - fee - 0.55 - 0.02, places=6)  # the edge locked when the signal fired

    def test_a_voided_kalshi_leg_leaves_the_pair_unscored(self):
        s = signal(direction='poly_yes_kalshi_no', slug=CLOSED_NO['slug'], side='no', price=0.55)
        self.insert(s)
        market = {**CLOSED_NO, 'endDate': '2026-11-13T00:00:00Z'}
        poly_shadow.record(self.con, s, market, self.get({'clob': {'asks': []}}))
        self.con.execute("UPDATE signals SET resolved_at='2026-11-14T00:00:00+00:00' WHERE id=?", (s['id'],))  # void: no pnl
        out = poly_shadow.settle(self.con, self.get({'gamma-api': [market]}), now='2026-11-14T00:10:00+00:00')
        self.assertEqual((out['settled'], out['paired']), (1, 0))
        self.assertIsNone(self.con.execute('SELECT pair_pnl FROM poly_shadow_orders').fetchone()[0])

    def test_settle_waits_for_the_end_date_and_for_resolution_and_keeps_a_failed_read_on_the_row(self):
        poly_shadow.record(self.con, signal(), OPEN, self.get({'clob': BOOK_NO}), now=RECORDED)
        self.urls.clear()
        self.assertEqual(poly_shadow.settle(self.con, self.get({}), now='2026-11-14T00:00:00+00:00'),
                         {'settled': 0, 'paired': 0, 'failed': 0})
        self.assertEqual(self.urls, [])  # before endDate gamma is not read
        after = '2026-12-10T00:00:00+00:00'
        self.assertEqual(poly_shadow.settle(self.con, self.get({'gamma-api': [OPEN]}), now=after)['settled'], 0)  # still open
        out = poly_shadow.settle(self.con, self.get({'gamma-api': OSError('timed out')}), now=after)
        self.assertEqual(out, {'settled': 0, 'paired': 0, 'failed': 1})
        row = self.con.execute('SELECT * FROM poly_shadow_orders').fetchone()
        self.assertEqual((row['settled_at'], row['checked_at'], row['settle_error']), (None, after, 'OSError: timed out'))

    def test_resolution_reads_only_a_closed_market_with_final_payouts(self):
        self.assertEqual(poly_shadow.resolution(CLOSED_NO), [0.0, 1.0])
        self.assertEqual(poly_shadow.resolution({'closed': True, 'outcomePrices': '["0.5", "0.5"]'}), [0.5, 0.5])
        self.assertIsNone(poly_shadow.resolution({'closed': True, 'outcomePrices': '["0.9995", "0.0005"]'}))
        self.assertIsNone(poly_shadow.resolution(OPEN))


if __name__ == '__main__':
    unittest.main()
