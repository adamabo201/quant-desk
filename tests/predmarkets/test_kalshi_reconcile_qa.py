"""QA for PR #107 (issues #76, #41): stale Kalshi demo reads never lead to an order or a transfer, the extra reads stay
bounded under 429s, and a null production mark never breaks a total."""
import sqlite3
import unittest
from unittest.mock import patch

from lab.trading import perps
from lab.predmarkets import kalshi_account, kalshi_trader
from lab.scanners import engine as scanners
from lab.desk import brief
from lab.predmarkets.kalshi_account import Kalshi, KalshiError
from tests.predmarkets.test_kalshi_reconcile import (FLAT, FRESH, NO_POSITIONS, NOW, POSITION, POSITIONS, STALE, TICKER, TORN, Harness,
                                         scripted, DEMO_MARKET, market_reader)
from tests.predmarkets.test_kalshi_trader import FakeDemo


def prod0(path):
    """A macro market on shard 0 with a deep book (the demo market the order would go to)."""
    if path.endswith('/orderbook'):
        return {'orderbook_fp': {'yes_dollars': [['0.9000', '100000']], 'no_dollars': []}}
    return {'market': {'exchange_index': 0, 'ticker': path.rsplit('/', 1)[-1], 'title': 'Payrolls', 'yes_sub_title': 'above',
                       'close_time': '2026-10-02T12:29:00Z', 'yes_bid_dollars': '0.60', 'yes_ask_dollars': '0.62', 'status': 'active'}}


def payrolls_signal():
    return {'id': 'sigA', 'scanner': 'ai_forecast', 'market': 'KXPAYROLLS-26SEP-T150000', 'close_at': '2026-10-02T12:29:00Z',
            'side': 'no', 'price': 0.13, 'model_p': 0.70, 'meta': '{}', 'created_at': NOW.isoformat()}


def trading(k):
    """Record orders and transfers instead of sending them."""
    k.orders, k.transfers = [], []
    k.resting_orders = lambda: []
    k.order = lambda *a, **kw: k.orders.append(a) or {'order_id': f'o{len(k.orders)}', 'fill_count': '0'}
    k.transfer = lambda *a: k.transfers.append(a)
    return k


class ReadsUnderRateLimits(Harness):
    def setUp(self):
        super().setUp()
        self.sleeps = []
        self.p = patch.object(kalshi_account, '_sleep', self.sleeps.append)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def test_a_balance_vote_cut_short_by_429s_raises_and_nothing_is_sent(self):
        k = trading(scripted([FRESH], [POSITIONS]))
        reads = {'n': 0}
        send = k._send

        def limited(method, path, body=None, timeout=20):
            if path.startswith('/portfolio/balance'):
                reads['n'] += 1
                if reads['n'] > 1:  # one good read, then the read bucket is empty
                    raise KalshiError('kalshi demo GET /portfolio/balance -> 429: too_many_requests', 429)
            return send(method, path, body, timeout)
        k._send = limited
        with self.assertRaises(KalshiError):
            kalshi_trader.place(self.con, k, [payrolls_signal()], {}, prod0, NOW)
        self.assertEqual((k.orders, k.transfers), ([], []))  # a single read is never used in place of the vote
        self.assertEqual(reads['n'], 1 + kalshi_account.RETRY_ATTEMPTS)
        self.assertTrue(all(s >= kalshi_account.RATE_LIMIT_WAIT for s in self.sleeps))

    def test_a_fresh_cycle_costs_three_balance_and_three_positions_reads(self):
        k = trading(scripted([FRESH], [POSITIONS]))
        kalshi_trader.place(self.con, k, [payrolls_signal()], {}, prod0, NOW)
        balance = [p for p in k.sent if p == '/portfolio/balance']
        positions = [p for p in k.sent if p.startswith('/portfolio/positions')]
        # 3 agreeing reads settle the balance; a transfer round re-reads it once more (3 again)
        self.assertIn(len(balance), (kalshi_account.BALANCE_VOTES, 2 * kalshi_account.BALANCE_VOTES))
        self.assertEqual(len(positions), kalshi_account.POSITION_READS)

    def test_the_worst_case_balance_call_is_bounded(self):
        k = scripted([STALE, FRESH, TORN] * 2)  # two and two, never three: all six reads spent
        b = k.balance()
        self.assertFalse(b['confirmed'])
        self.assertEqual(len(k.sent), kalshi_account.BALANCE_READS)


class MixedFieldStaleness(unittest.TestCase):
    def test_cents_that_disagree_with_dollars_never_count(self):
        cents_stale = {**FRESH, 'balance': 91798}  # the cents of the old snapshot, the dollars and shards of now
        b = scripted([cents_stale] * 6).balance()
        self.assertFalse(b['confirmed'])

    def test_stale_portfolio_value_never_changes_the_vote(self):
        b = scripted([{**FRESH, 'portfolio_value': 0}, FRESH, {**FRESH, 'portfolio_value': 0}]).balance()
        self.assertEqual((b['total_usd'], b['confirmed']), (861.928, True))

    def test_a_malformed_read_is_not_sane(self):
        self.assertFalse(kalshi_account._balance_sane({'balance_dollars': 'x'}))
        self.assertFalse(kalshi_account._balance_sane({**FRESH, 'balance_breakdown': [{'balance': '1'}]}))


class NullMarks(Harness):
    def test_mark_price_needs_a_two_sided_uncrossed_quote(self):
        mp = kalshi_trader.mark_price
        self.assertIsNone(mp('yes', {'yes_bid_dollars': '0.45', 'yes_ask_dollars': '0.43'}))  # crossed
        self.assertIsNone(mp('yes', {'yes_bid_dollars': '0.40', 'yes_ask_dollars': '1.00'}))  # no offer
        self.assertIsNone(mp('yes', {'yes_bid_dollars': None, 'yes_ask_dollars': '0.43'}))
        self.assertIsNone(mp('yes', {'yes_bid_dollars': 'n/a', 'yes_ask_dollars': '0.43'}))
        self.assertIsNone(mp('no', None))
        self.assertEqual(mp('yes', {'yes_bid_dollars': '0.42', 'yes_ask_dollars': '0.42'}), 0.42)
        self.assertEqual(mp('no', {'yes_bid_dollars': '0.40', 'yes_ask_dollars': '0.43'}), 0.585)

    def test_an_unmarked_position_keeps_every_total_a_number(self):
        k = scripted([FRESH], [POSITIONS])
        k.fills = lambda n: []
        k.resting_orders = lambda: []
        one_sided = {**DEMO_MARKET, 'yes_bid_dollars': '0.0000', 'yes_ask_dollars': '0.4300'}
        view = kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET), prod=market_reader(one_sided))
        p = view['positions'][0]
        self.assertEqual((p['mark'], p['value'], p['pnl']), (None, None, None))
        self.assertAlmostEqual(view['balance']['equity_usd'], 861.928 + 17.55, places=2)  # at cost
        facts = brief.facts({}, {}, view, [], [])
        kal = facts['our_book']['kalshi_demo']
        self.assertEqual((kal['balance'], kal['open_pl']), (view['balance']['equity_usd'], 0))


class TrustedPositions(Harness):
    """QA re-review of #107 at 3877e82: ``positions_trusted``/``bot_holds`` read ``demo_orders`` from the hedge job's own
    thread, so they must not need a write lock; an unconfirmed read is never trusted; a trusted read lets the hedge run."""

    def setUp(self):
        super().setUp()
        # cross_venue's 45 payrolls contracts, as production has them (market closes 2026-10-02; the row was closed
        # 00:16:43 once manage() saw the order filled, which bounds the fill time, see kalshi_trader.bot_holds)
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,filled,close_time,"
                         "closed_at) VALUES('entry','s0','2026-09-26T00:11:00+00:00','cross_venue',?,?,'yes',45,0.39,45,"
                         "'2026-10-02T12:29:00Z','2026-09-26T00:16:43+00:00')",
                         (TICKER, TICKER.rsplit('-', 1)[0]))
        self.con.commit()

    def test_bot_holds_reads_while_another_connection_holds_the_write_lock(self):
        writer = sqlite3.connect(scanners.DB, timeout=0)
        writer.execute('BEGIN IMMEDIATE')  # a scanner mid-write
        try:
            ro = sqlite3.connect(f'file:{scanners.DB}?mode=ro', uri=True, timeout=0)  # read-only, and no waiting
            ro.row_factory = sqlite3.Row
            try:
                self.assertTrue(kalshi_trader.bot_holds(ro, NOW))
                self.assertFalse(kalshi_trader.positions_trusted(ro, FakeDemo(), [], NOW))
            finally:
                ro.close()
        finally:
            writer.rollback()
            writer.close()

    def test_no_demo_orders_table_means_no_bets(self):
        bare = sqlite3.connect(':memory:')
        bare.row_factory = sqlite3.Row
        self.assertFalse(kalshi_trader.bot_holds(bare, NOW))
        self.assertTrue(kalshi_trader.positions_trusted(bare, FakeDemo(), [], NOW))

    def test_an_unconfirmed_read_is_never_trusted_even_when_it_lists_positions(self):
        k = FakeDemo()
        k.positions_confirmed = False
        self.assertFalse(kalshi_trader.positions_trusted(self.con, k, [POSITION], NOW))
        k.positions_confirmed = True
        self.assertTrue(kalshi_trader.positions_trusted(self.con, k, [POSITION], NOW))

    def test_a_trusted_read_without_crypto_bets_lets_the_hedge_unwind(self):
        k = scripted([FRESH], [POSITIONS])  # the payrolls bet (not crypto) and a flat BTC row
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k), patch.object(Kalshi, 'configured', True):
            self.assertEqual(perps.kalshi_exposure(NOW), ({}, set(), None))
        k = scripted([FRESH], [NO_POSITIONS])  # same account, every read stale
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k), patch.object(Kalshi, 'configured', True):
            # the unseen bet is payrolls, not crypto: BTC/ETH are not frozen by it (risk, PR #107; was: all held)
            self.assertEqual(perps.kalshi_exposure(NOW), ({}, set(), None))

    def test_a_fresh_read_listing_the_bots_market_as_flat_is_believed(self):
        """A read that lists rows is fresh (stale reads are empty, the PR's own premise). Here it shows the payrolls
        position flat and newer than the bot's fill: settled early, netted against an opposite-side entry by another
        scanner (``place`` has no opposite-side guard), or closed outside ``demo_orders``. ``bot_holds`` overrides it,
        so every scanner's orders stop, the equity series stops and the bet hedges are held, until 2026-10-02."""
        gone = {**POSITION, 'position_fp': '0.00', 'market_exposure_dollars': '0.000000',
                'last_updated_ts': '2026-09-26T11:00:00.0000Z'}
        k = scripted([FRESH], [{'market_positions': [gone, FLAT], 'event_positions': [{}, {}], 'cursor': ''}])
        trading(k)
        rows = kalshi_trader.place(self.con, k, [payrolls_signal()], {}, prod0, NOW)
        self.assertTrue(k.positions_confirmed)  # the read itself is confirmed
        self.assertNotEqual(rows[0]['status'], 'skipped', rows[0]['reason'])
        self.assertEqual(len(k.orders), 1)


if __name__ == '__main__':
    unittest.main()
