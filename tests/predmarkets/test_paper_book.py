import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.predmarkets import kalshi_names, paper_book
from lab.scanners import engine as scanners
from lab.predmarkets.kalshi_account import fee

# Production-style orderbook: bids per side, ascending. YES can be bought at 1 - NO bid.
BOOK = {'yes_dollars': [['0.8500', '40'], ['0.8700', '10']],
        'no_dollars': [['0.0800', '500'], ['0.1100', '3'], ['0.1200', '5']]}
# The book's mechanics are tested with a scanner that may trade (cross_venue: on SCANNERS, not earn-first).
OPEN = {'cross_venue': 'promising'}


def signal(i, side='yes', price=0.88, model_p=0.97, scanner='cross_venue', market='KXBTCD-26SEP2507-T1', meta=None):
    return {'id': f's{i}', 'scanner': scanner, 'market': market, 'close_at': '2026-09-25T11:00:00Z', 'side': side,
            'price': price, 'fee': fee(price), 'model_p': model_p, 'market_p': 0.87, 'edge': 0.05, 'meta': json.dumps(meta or {})}


class PaperBook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.offline = patch.object(kalshi_names, 'fetch_market', side_effect=OSError('offline in tests'))  # names fall back to tickers
        self.offline.start()
        self.con = scanners._db()
        paper_book.schema(self.con)

    def tearDown(self):
        self.con.close()
        self.offline.stop()
        self.p.stop()
        self.tmp.cleanup()

    def insert(self, s):
        self.con.execute('INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta) '
                         'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', (s['id'], s['scanner'], '2026-09-25T10:00:00+00:00', s['market'],
                                                             s['close_at'], s['side'], s['price'], s['fee'], s['model_p'],
                                                             s['market_p'], s['edge'], s['meta']))

    def test_buying_yes_walks_no_bids_up_to_the_signal_price(self):
        self.assertEqual(paper_book.asks(BOOK, 'yes')[:2], [(0.88, 5.0), (0.89, 3.0)])
        got = paper_book.fill(signal(1), BOOK, budget=100)
        self.assertEqual(got['levels'], [(0.88, 5)])  # 0.89 is past the signal price
        self.assertAlmostEqual(got['cost'], 4.40)
        self.assertAlmostEqual(got['fee'], fee(0.88, 5))

    def test_sizing_is_quarter_kelly_capped_per_order(self):
        s = signal(1, side='no', price=0.13, model_p=0.70)  # NO wins with p 0.30 at 13c: big Kelly, order cap binds
        deep = {'yes_dollars': [['0.8700', '100000']], 'no_dollars': []}
        rows = paper_book.trade(self.con, [s], lambda t: deep, OPEN)
        self.assertEqual(rows[0]['status'], 'filled')
        self.assertLessEqual(rows[0]['cost'] + rows[0]['fee'], paper_book.BANKROLL * paper_book.MAX_ORDER + 1e-9)
        self.assertEqual(rows[0]['contracts'], int(paper_book.BANKROLL * paper_book.MAX_ORDER // (0.13 + fee(0.13))))

    def test_event_cap_and_failing_scanner(self):
        book = {'yes_dollars': [['0.8600', '10000000']], 'no_dollars': [['0.8600', '10000000']]}
        signals = [signal(i, side='no', price=0.14, model_p=0.5, market=f'KXBTCD-26SEP2507-T{i}') for i in range(6)]
        rows = paper_book.trade(self.con, signals, lambda t: book, OPEN)
        at_risk = sum(r['cost'] + r['fee'] for r in rows)
        self.assertLessEqual(at_risk, paper_book.BANKROLL * paper_book.MAX_EVENT + 1e-9)  # strikes of one event are one bet
        self.assertEqual(rows[-1]['reason'], 'risk limit reached')
        self.assertEqual(paper_book.trade(self.con, [signal(9, scanner='ai_forecast')], lambda t: book,
                                          {'ai_forecast': 'failing'}), [])
        # Earn-first scanners (event_consensus) stay shadow-only until their scorecard is promising; AI forecasts
        # trade on demo by the user's decision of 2026-09-25 (unless failing, as above).
        self.assertEqual(paper_book.trade(self.con, [signal(10, scanner='event_consensus', market='KXCPI-26SEP-T0.5')], lambda t: book,
                                          {'event_consensus': 'incubating'}), [])

    def test_the_stopped_scanners_never_book_even_when_promising(self):
        # 2026-11-22, owner (simplify step 13): crypto_fair, asset_fair and weather_fair stopped scanning and left
        # SCANNERS, so a stored signal of theirs books nothing, whatever its scorecard says.
        deep = {'yes_dollars': [['0.8700', '100000']], 'no_dollars': []}
        for name, market in (('crypto_fair', 'KXBTCD-26SEP2507-T1'), ('asset_fair', 'KXWTI-26SEP26-T70.99'),
                             ('weather_fair', 'KXHIGHNY-26SEP26-B70.5'), ('news_drift', 'SPY')):
            self.assertNotIn(name, paper_book.SCANNERS)
            self.assertNotIn(name, paper_book.EARN_FIRST)
            s = signal(1, side='no', price=0.13, model_p=0.70, scanner=name, market=market)
            promising = {name: 'promising', f'{name}:{market.split("-")[0]}': 'promising'}
            for statuses in (None, {}, promising):
                self.assertFalse(paper_book.allowed(s, statuses), (name, statuses))
                self.assertEqual(paper_book.trade(self.con, [s], lambda t: deep, statuses), [])
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0], 0)
        self.assertEqual(paper_book.trade(self.con, [signal(2, side='no', price=0.13, model_p=0.70)], lambda t: deep, OPEN)[0]['status'],
                         'filled')  # a scanner that may trade still books

    def test_ai_forecast_is_sized_on_its_band_not_its_point(self):
        s = signal(1, scanner='ai_forecast', model_p=0.95, meta={'band': [0.86, 0.99]})
        self.assertEqual(paper_book.side_probability(s), 0.86)
        rows = paper_book.trade(self.con, [s], lambda t: BOOK, {'ai_forecast': 'promising'})
        self.assertEqual((rows[0]['contracts'], rows[0]['reason']), (0, 'edge too small to size'))

    def test_moved_book_is_a_no_fill_and_settlement_pays_out(self):
        s1, s2 = signal(1), signal(2, market='KXBTCD-26SEP2507-T2', price=0.80)
        for s in (s1, s2):
            self.insert(s)
        rows = paper_book.trade(self.con, [s1, s2], lambda t: BOOK, OPEN)
        self.assertEqual(rows[1]['reason'], 'book moved past the signal price')
        self.con.execute("UPDATE signals SET resolved_at='2026-09-25T11:06:00Z', outcome=1.0")
        settled = paper_book.settle(self.con)
        self.assertEqual(len(settled), 1)
        self.assertAlmostEqual(settled[0]['pnl'], 5 * (1 - 0.88) - fee(0.88, 5))
        summary = paper_book.summary(self.con)
        self.assertAlmostEqual(summary['realized'], round(settled[0]['pnl'], 2))
        self.assertEqual(summary['by_scanner']['cross_venue']['fill_rate'], 0.5)
        self.assertEqual(len(summary['curve']), 1)

    def test_an_order_on_a_voided_signal_is_refunded(self):
        s1, s2 = signal(1), signal(2, market='KXBTCD-26SEP2507-T2')
        for s in (s1, s2):
            self.insert(s)
        rows = paper_book.trade(self.con, [s1], lambda t: BOOK, OPEN)
        self.assertEqual(rows[0]['status'], 'filled')
        before = paper_book.equity(self.con)
        self.assertGreater(before['at_risk'], 0)
        self.con.execute("UPDATE signals SET resolved_at='2026-09-25T11:06:00Z' WHERE id='s1'")  # voided: no outcome
        self.assertEqual(paper_book.settle(self.con), [])                                       # nothing paid out
        order = self.con.execute("SELECT resolved_at, outcome, pnl, exit_reason FROM paper_orders WHERE signal_id='s1'").fetchone()
        self.assertEqual((order[0] is not None, order[1], order[2], order[3]), (True, None, 0.0, 'void'))
        after = paper_book.equity(self.con)
        self.assertEqual((after['at_risk'], after['realized'], after['equity']), (0, 0.0, paper_book.BANKROLL))
        by = paper_book.summary(self.con)['by_scanner']['cross_venue']
        self.assertEqual((by['settled'], by['win_rate'], by['open']), (0, None, 0))  # a refund is not a settled trade

    def test_marks_value_open_positions_at_the_exit_price(self):
        s = signal(1, side='no', price=0.13, model_p=0.70)
        self.insert(s)
        deep = {'yes_dollars': [['0.8700', '100000']], 'no_dollars': []}
        row = paper_book.trade(self.con, [s], lambda t: deep, OPEN)[0]
        paper_book.mark(self.con, lambda t: {'yes_bid_dollars': '0.80', 'yes_ask_dollars': '0.82', 'status': 'active'})
        pos = paper_book.positions(self.con)[0]
        self.assertEqual((pos['side'], pos['contracts'], pos['mark']), ('no', row['contracts'], 0.18))  # NO exits at 1 - YES ask
        self.assertAlmostEqual(pos['pnl'], row['contracts'] * 0.18 - row['cost'] - row['fee'])
        self.assertAlmostEqual(paper_book.summary(self.con)['unrealized'], round(pos['pnl'], 2))

    def test_old_v1_book_is_archived_not_deleted(self):
        self.con.execute("DROP TABLE paper_orders")
        self.con.execute("DELETE FROM paper_meta")
        self.con.execute("CREATE TABLE paper_orders(id TEXT, signal_id TEXT, contracts INTEGER)")
        self.con.execute("INSERT INTO paper_orders VALUES('x','s',3635)")
        paper_book.schema(self.con)
        self.assertEqual(self.con.execute('SELECT contracts FROM paper_orders_archive_v1').fetchone()[0], 3635)
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0], 0)
        self.assertTrue(paper_book.summary(self.con)['simulated'])

    def test_exit_sells_when_the_market_pays_more_than_model_value(self):
        s = signal(1, side='no', price=0.13, model_p=0.70)  # we bought NO at 13c; model value of NO was 30c
        self.insert(s)
        row = paper_book.trade(self.con, [s], lambda t: {'yes_dollars': [['0.8700', '100000']], 'no_dollars': []}, OPEN)[0]
        paper_book.set_fair(self.con, s['market'], 'cross_venue', 0.70)
        paper_book.mark(self.con, lambda t: {'yes_bid_dollars': '0.60', 'yes_ask_dollars': '0.62'})
        pos = paper_book.positions(self.con)[0]
        self.assertAlmostEqual(pos['fair'], 0.30)
        self.assertTrue(pos['tp'] - fee(pos['tp']) >= 0.31)  # take-profit level = model value + fee + 1c
        # NO bid at 38c (YES ask 62c) beats the 30c model value: sell into the real NO bids.
        book = {'yes_dollars': [], 'no_dollars': [['0.3700', '100000'], ['0.3800', str(row['contracts'])]]}
        out = paper_book.exits(self.con, lambda t: book)
        self.assertEqual((out[0]['reason'], out[0]['price']), ('take profit', 0.38))
        self.assertAlmostEqual(out[0]['pnl'], row['contracts'] * 0.38 - row['cost'] - row['fee'] - fee(0.38, row['contracts']))
        self.assertEqual(paper_book.positions(self.con), [])
        self.con.execute("UPDATE signals SET resolved_at='x', outcome=0.0")
        self.assertEqual(paper_book.settle(self.con), [])  # exited positions are not settled twice

    def test_model_turning_against_us_cuts_the_loss_and_thin_books_wait(self):
        s = signal(1, side='yes', price=0.40, model_p=0.60, market='KXBTCD-26SEP2507-T9')
        self.insert(s)
        paper_book.trade(self.con, [s], lambda t: {'yes_dollars': [], 'no_dollars': [['0.6000', '100000']]}, OPEN)
        paper_book.set_fair(self.con, s['market'], 'cross_venue', 0.20)  # spot moved: model now says 20%
        paper_book.mark(self.con, lambda t: {'yes_bid_dollars': '0.30', 'yes_ask_dollars': '0.32'})
        thin = {'yes_dollars': [['0.3000', '1']], 'no_dollars': []}
        self.assertEqual(paper_book.exits(self.con, lambda t: thin), [])  # not enough depth above model value: wait
        deep = {'yes_dollars': [['0.3000', '100000']], 'no_dollars': []}
        out = paper_book.exits(self.con, lambda t: deep)
        self.assertEqual(out[0]['reason'], 'model turned against us')
        self.assertLess(out[0]['pnl'], 0)
        self.assertEqual(paper_book.summary(self.con)['exits'][0]['reason'], 'model turned against us')

    def test_probability_parity_is_allowed_and_memoizes_book_lookups(self):
        self.assertIn('probability_parity', paper_book.SCANNERS)
        self.assertNotIn('probability_parity', paper_book.EARN_FIRST)
        s = signal(1, scanner='probability_parity', side='yes', price=0.40, model_p=0.55)
        self.assertTrue(paper_book.allowed(s, {'probability_parity': 'incubating'}))
        self.insert(s)
        row = paper_book.trade(self.con, [s], lambda t: {'yes_dollars': [], 'no_dollars': [['0.6000', '100000']]}, {'probability_parity': 'incubating'})[0]
        self.assertGreater(row['contracts'], 0)
        calls = []
        paper_book.mark(self.con, lambda t: (calls.append(t) or {'yes_bid_dollars': '0.50', 'yes_ask_dollars': '0.52'}))
        self.assertEqual(calls, [s['market']])


if __name__ == '__main__':
    unittest.main()
