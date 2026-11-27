"""Reconciling the Kalshi demo account (issues #76 and #41, docs/state/2026-09-26.md (in git history) sections 4 and 7).

The responses below are recorded from the demo and production APIs on 2026-09-26 (read-only): the demo API answers
some balance and positions reads from an older snapshot of the account (cash $917.99 with shard 0 $898.74, shard 2
$19.25, portfolio_value 0, no positions) while the account holds $861.93 (shard 0 $52.77, shard 2 $789.19, shard 3
$19.97) and 45 YES contracts of KXPAYROLLS-26SEP-T100000 bought for $17.55. The demo market quoted that contract
6c/93c, production 40c/43c."""
import copy
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.trading import live, perps
from lab.predmarkets import kalshi_account, kalshi_names, kalshi_trader, paper_book
from lab.scanners import engine as scanners
from lab.desk import book
from lab.core import activity
from lab.predmarkets.kalshi_account import Kalshi, KalshiError
from tests.predmarkets.test_kalshi_trader import OPEN, FakeDemo, public, signal

NOW = datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)
TICKER = 'KXPAYROLLS-26SEP-T100000'
FRESH = {'balance': 86192, 'balance_dollars': '861.9280', 'portfolio_value': 1755, 'updated_ts': 1790424202,
         'balance_breakdown': [{'balance': '52.7671', 'exchange_index': 0}, {'balance': '0.0000', 'exchange_index': 1},
                               {'balance': '789.1878', 'exchange_index': 2}, {'balance': '19.9731', 'exchange_index': 3}]}
STALE_SHARDS = [{'balance': '898.7374', 'exchange_index': 0}, {'balance': '0.0000', 'exchange_index': 1},
                {'balance': '19.2507', 'exchange_index': 2}, {'balance': '0.0000', 'exchange_index': 3}]
STALE = {'balance': 91798, 'balance_dollars': '917.9881', 'portfolio_value': 0, 'updated_ts': 1790424311, 'balance_breakdown': STALE_SHARDS}
TORN = {**FRESH, 'portfolio_value': 0, 'balance_breakdown': STALE_SHARDS}  # cash of now, shards of the old snapshot
FRESH_PV0 = {**FRESH, 'portfolio_value': 0}  # only portfolio_value stale
POSITION = {'ticker': TICKER, 'position_fp': '45.00', 'market_exposure_dollars': '17.550000', 'realized_pnl_dollars': '0.000000',
            'fees_paid_dollars': '0.749400', 'last_updated_ts': '2026-09-26T00:11:21.1165Z', 'exchange_index': 0}
FLAT = {'ticker': 'KXBTCD-26SEP2517-T80499.99', 'position_fp': '0.00', 'market_exposure_dollars': '0.000000',
        'last_updated_ts': '2026-09-25T21:05:00.0000Z', 'exchange_index': 2}
POSITIONS = {'market_positions': [POSITION, FLAT], 'event_positions': [{}, {}], 'cursor': ''}
NO_POSITIONS = {'market_positions': [], 'event_positions': [], 'cursor': ''}  # the stale answer: 1 read in 4
DEMO_MARKET = {'ticker': TICKER, 'status': 'active', 'result': '', 'yes_bid_dollars': '0.0600', 'yes_ask_dollars': '0.9300',
               'exchange_index': 0, 'close_time': '2026-10-02T12:29:00Z', 'title': 'Payrolls'}
PROD_MARKET = {**DEMO_MARKET, 'yes_bid_dollars': '0.4000', 'yes_ask_dollars': '0.4300', 'last_price_dollars': '0.4000'}


def scripted(balances=(), positions=(), per_shard=None):
    """A real demo client whose GETs of the balance and positions follow the recorded sequences (the last repeats)."""
    with patch.dict(os.environ, {'KALSHI_DEMO_CREDENTIALS_JSON': ''}):
        k = Kalshi('demo')
    k.sent = []
    seq = {'/portfolio/balance': list(balances), '/portfolio/positions': list(positions)}

    def send(method, path, body=None, timeout=20):
        k.sent.append(path)
        base, _, query = path.partition('?')
        if base == '/portfolio/balance' and 'exchange_index=' in query:
            return copy.deepcopy(per_shard[int(query.split('exchange_index=')[1])])
        todo = seq[base]
        return copy.deepcopy(todo.pop(0) if len(todo) > 1 else todo[0])
    k._send = send
    k._key = object()
    return k


class StaleReads(unittest.TestCase):
    def test_the_balance_is_the_one_most_reads_agree_on_not_the_first(self):
        # Before: one read, so the recorded series flipped to $917.99 whenever that read came from the old snapshot.
        k = scripted([STALE, TORN, FRESH, FRESH_PV0, FRESH])
        b = k.balance()
        self.assertEqual((b['total_usd'], b['confirmed']), (861.928, True))
        self.assertEqual(b['shards'], {0: 52.7671, 1: 0.0, 2: 789.1878, 3: 19.9731})
        self.assertEqual(len(k.sent), 5)  # the torn read is not counted; three sane reads agree on cash and shards

    def test_a_read_that_disagrees_with_itself_never_counts(self):
        k = scripted([TORN, TORN, TORN, TORN, TORN, TORN])
        b = k.balance()
        self.assertFalse(b['confirmed'])
        self.assertEqual(len(k.sent), 6)

    def test_no_majority_is_unconfirmed(self):
        b = scripted([STALE, FRESH, STALE, FRESH, TORN, TORN]).balance()
        self.assertFalse(b['confirmed'])

    def test_positions_come_from_the_newest_read(self):
        k = scripted(positions=[NO_POSITIONS, POSITIONS, NO_POSITIONS])
        rows = k.positions()
        self.assertEqual([r['ticker'] for r in rows], [TICKER])  # flat rows dropped, the stale empty read loses
        self.assertTrue(k.positions_confirmed)
        old = {'market_positions': [{**FLAT, 'last_updated_ts': '2026-09-20T09:24:44.0175Z'}], 'event_positions': [{}]}
        k = scripted(positions=[old, POSITIONS, old])  # an older snapshot loses to the newer one
        self.assertEqual([r['ticker'] for r in k.positions()], [TICKER])

    def test_an_empty_answer_is_read_six_times_before_it_is_accepted(self):
        # QA #107: a traded account is never empty (flat rows are listed), so three empty reads were three stale reads
        # (1 in 64) and were confirmed. Now "empty" takes six reads (1 in 4,000), and stops at the first listed read.
        k = scripted(positions=[NO_POSITIONS])
        self.assertEqual(k.positions(), [])
        self.assertEqual(len(k.sent), kalshi_account.POSITION_EMPTY_READS)
        k = scripted(positions=[NO_POSITIONS] * 4 + [POSITIONS])
        self.assertEqual(([r['ticker'] for r in k.positions()], k.positions_confirmed, len(k.sent)), ([TICKER], True, 5))

    def test_per_shard_balance_checks_its_own_shard(self):
        shard0 = {**FRESH, 'balance': 5276, 'balance_dollars': '52.7671'}
        k = scripted(per_shard={0: shard0})
        b = k.balance(0)
        self.assertEqual((b['total_usd'], b['confirmed']), (52.7671, True))
        self.assertTrue(all(p == '/portfolio/balance?exchange_index=0' for p in k.sent))
        stale0 = {**STALE, 'balance': 89873, 'balance_dollars': '898.7374'}
        self.assertTrue(scripted(per_shard={0: stale0}).balance(0)['confirmed'])  # sane on its own: the vote decides


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite'),
                        patch.object(activity, 'LOG', Path(self.tmp.name) / 'a.jsonl'),
                        patch.object(book, 'HISTORY_DIR', Path(self.tmp.name) / 'venue_equity'),
                        patch.object(kalshi_names, 'fetch_market', side_effect=OSError('offline in tests'))]
        for p in self.patches:
            p.start()
        self.con = scanners._db()
        kalshi_trader.schema(self.con)
        kalshi_trader._LOGGED.clear()

    def tearDown(self):
        self.con.close()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


def market_reader(market):
    return lambda path: {'market': copy.deepcopy(market)}


class Marks(Harness):
    """#76: the payrolls bet was marked 6c (the demo YES bid) while production quoted 40c/43c."""

    def view(self, prod_market=PROD_MARKET, positions=(POSITIONS,)):
        k = scripted([FRESH], list(positions))
        k.fills = lambda n: []
        k.resting_orders = lambda: []
        return kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET),
                                          prod=None if prod_market is None else market_reader(prod_market))

    def test_the_mark_is_the_production_mid_not_the_demo_bid(self):
        v = self.view()
        p = v['positions'][0]
        self.assertEqual((p['side'], p['contracts'], p['mark'], p['cost']), ('YES', 45, 0.415, 17.55))
        self.assertAlmostEqual(p['value'], 45 * 0.415)  # $18.68, not $2.70
        self.assertAlmostEqual(p['pnl'], 45 * 0.415 - 17.55)  # +$1.13, not -$14.85
        self.assertEqual(p['state'], 'open')

    def test_a_no_position_is_marked_at_one_minus_the_mid(self):
        self.assertEqual(kalshi_trader.mark_price('no', PROD_MARKET), 0.585)

    def test_no_two_sided_quote_no_mark(self):
        for quote in ({'yes_bid_dollars': '0.4000', 'yes_ask_dollars': '0'}, {'yes_bid_dollars': '0', 'yes_ask_dollars': '0.4300'},
                      {'yes_bid_dollars': '0.4000', 'yes_ask_dollars': '1.0000'}, {'yes_bid_dollars': '0.45', 'yes_ask_dollars': '0.43'}):
            self.assertIsNone(kalshi_trader.mark_price('yes', {**PROD_MARKET, **quote}), quote)
        p = self.view({**PROD_MARKET, 'yes_ask_dollars': '0'})['positions'][0]
        self.assertEqual((p['mark'], p['value'], p['pnl']), (None, None, None))

    def test_a_failed_production_read_is_no_mark_never_the_demo_book(self):
        k = scripted([FRESH], [POSITIONS])
        k.fills, k.resting_orders = (lambda n: []), (lambda: [])

        def down(path):
            raise OSError('production unreachable')
        p = kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET), prod=down)['positions'][0]
        self.assertEqual((p['mark'], p['state']), (None, 'open'))

    def test_a_decided_market_is_worth_one_or_zero(self):
        k = scripted([FRESH], [POSITIONS])
        k.fills, k.resting_orders = (lambda n: []), (lambda: [])
        p = kalshi_trader.account_view(self.con, k, market_reader({**DEMO_MARKET, 'result': 'no'}), prod=market_reader(PROD_MARKET))['positions'][0]
        self.assertEqual((p['mark'], p['state']), (0.0, 'settling'))


class AccountValue(Harness):
    """The chip and the /api/equity?venue=kalshi series: one definition, cash + positions at their marks."""

    def test_equity_is_cash_plus_positions_and_kalshis_stale_portfolio_value_is_not_served(self):
        k = scripted([STALE, FRESH_PV0, FRESH, FRESH], [NO_POSITIONS, POSITIONS, NO_POSITIONS])
        k.fills, k.resting_orders = (lambda n: []), (lambda: [])
        v = kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET), prod=market_reader(PROD_MARKET))
        b = v['balance']
        self.assertEqual((b['cash_usd'], b['positions_value_usd'], b['confirmed']), (861.928, 18.675, True))
        self.assertAlmostEqual(b['equity_usd'], 861.928 + 18.675)
        self.assertNotIn('portfolio_value_usd', b)  # Kalshi's figure read 0.0 next to a $2.70 position
        old = Path(self.tmp.name) / 'venue_equity' / 'kalshi.jsonl'  # the cash series recorded before this change
        old.parent.mkdir(parents=True)
        old.write_text('[%d, 917.9881]\n' % (NOW.timestamp() - 600))
        book.job(None, None, {'value': v | {'at': NOW.isoformat()}, 'error': None}, NOW, readers={})
        self.assertEqual(book.history('kalshi'), [[int(NOW.timestamp()), b['equity_usd']]])  # never mixed with cash points
        self.assertTrue((Path(self.tmp.name) / 'venue_equity' / 'kalshi_equity.jsonl').exists())
        self.assertEqual(book.equity_view('kalshi', '1D', NOW)['series'], 'equity')

    def test_an_unmarked_position_counts_at_cost(self):
        k = scripted([FRESH], [POSITIONS])
        k.fills, k.resting_orders = (lambda n: []), (lambda: [])
        b = kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET), prod=None)['balance']
        self.assertEqual(b['positions_value_usd'], 17.55)

    def test_an_unconfirmed_read_is_not_recorded(self):
        k = scripted([STALE, FRESH, STALE, FRESH, TORN, TORN], [POSITIONS])
        k.fills, k.resting_orders = (lambda n: []), (lambda: [])
        v = kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET), prod=market_reader(PROD_MARKET))
        self.assertFalse(v['balance']['confirmed'])
        book.job(None, None, {'value': v | {'at': NOW.isoformat()}, 'error': None}, NOW, readers={})
        self.assertEqual(book.history('kalshi'), [])


class Transfers(Harness):
    """Deploy review 2026-09-26 11:42, item 4: the ~$400 transfer out of shard 0 rejected every round. The breakdown it
    was planned on is the demo API's old snapshot (shard 0 $898.74, shard 2 $19.25); shard 0 really held ~$53."""

    def test_the_round_is_planned_on_the_real_breakdown(self):
        k = scripted([STALE, FRESH, STALE, FRESH, FRESH])
        b = k.balance()
        self.assertEqual(b['shards'][0], 52.7671)  # not 898.74: no $400 is asked of shard 0

    def test_an_unconfirmed_breakdown_moves_nothing_and_is_retried_next_cycle(self):
        k = FakeDemo()
        k.shards = {0: 898.7374, 2: 19.2507}
        with patch.object(kalshi_trader, 'shard_floors', return_value={0: 50.0, 2: 419.16}):
            out = kalshi_trader.rebalance_shards(self.con, k, k.shards, 917.99, [], NOW, {}, confirmed=False)
            self.assertEqual(k.transfers, [])
            self.assertIn('not confirmed', out['error'])
            kalshi_trader.rebalance_shards(self.con, k, k.shards, 917.99, [], NOW + timedelta(minutes=1), {}, confirmed=True)
        self.assertEqual(len(k.transfers), 1)  # not held back ten minutes by the skipped round

    def rejecting(self, available):
        class Shard0(FakeDemo):
            def __init__(self):
                super().__init__()
                self.shards, self.attempts = {0: 898.7374, 2: 19.2507}, []

            def balance(self, exchange_index=None):
                if exchange_index is None:
                    return super().balance()
                return {'total_usd': available, 'confirmed': True}

            def transfer(self, amount, source, dest):
                self.attempts.append(amount)
                if amount > available:
                    raise KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 400', 400,
                                      'insufficient_balance', 'insufficient balance')
                super().transfer(amount, source, dest)
        return Shard0()

    def test_a_rejected_transfer_is_cut_to_what_the_shard_can_spare(self):
        k = self.rejecting(52.7671)
        with patch.object(kalshi_trader, 'shard_floors', return_value={0: 20.0, 2: 419.16}):
            out = kalshi_trader.rebalance_shards(self.con, k, k.shards, 917.99, [], NOW, {})
        self.assertEqual(k.attempts, [399.90, 32.76])  # not half ($199.95), which the shard could not pay either
        self.assertEqual((out['transfers'][0]['amount'], out['transfers'][0]['available']), (32.76, 52.7671))
        self.assertIsNone(out['error'])

    def test_a_retry_never_asks_for_more_than_the_shard_holds(self):
        # Astra (PR #107, 3b6d02a): $52.7671 with no floor rounded up to $52.77 and was rejected again
        k = self.rejecting(52.7671)
        with patch.object(kalshi_trader, 'shard_floors', return_value={0: 0.0, 2: 419.16}):
            out = kalshi_trader.rebalance_shards(self.con, k, k.shards, 917.99, [], NOW, {})
        self.assertEqual(k.attempts, [399.90, 52.76])
        self.assertIsNone(out['error'])
        k = FakeDemo()
        k.shards = {0: 52.7671, 2: 0.0}
        with patch.object(kalshi_trader, 'shard_floors', return_value={0: 0.0, 2: 419.16}):
            kalshi_trader.rebalance_shards(self.con, k, dict(k.shards), 52.77, [], NOW + timedelta(hours=1), {})
        self.assertEqual(k.transfers[0][0], 52.76)  # the first ask too: never $52.77 out of $52.7671

    def test_nothing_to_spare_ends_the_round_with_the_breakdown(self):
        k = self.rejecting(52.7671)
        with patch.object(kalshi_trader, 'shard_floors', return_value={0: 52.77, 2: 419.16}):
            out = kalshi_trader.rebalance_shards(self.con, k, k.shards, 917.99, [], NOW, {})
        self.assertEqual(k.attempts, [399.90])
        self.assertIn('shard 0 holds $52.77, nothing to spare over its floor', out['error'])
        self.assertIn('planned on shards 0: $898.74, 2: $19.25', out['error'])

    def test_orders_are_not_sized_on_unconfirmed_reads(self):
        k = FakeDemo()
        k.positions_confirmed = False  # the positions reads disagreed: the exposure may be missing what is held
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual((rows[0]['status'], rows[0]['order_id'], k.orders, k.transfers), ('skipped', None, [], []))
        self.assertIn('reads disagreed', rows[0]['reason'])


class ShadowExits(Harness):
    """#41: the bets of a shadow-only scanner settle; no model exit."""

    def held(self, scanners_filled):
        kalshi_trader.schema(self.con)
        ticker = 'KXBTCD-26SEP2612-T86499.99'
        for i, (scanner, n) in enumerate(scanners_filled):
            self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,limit_price,filled) "
                             "VALUES('entry',?,?,?,?,'yes',?,0.5,?)", (f's{i}', NOW.isoformat(), scanner, ticker, n, n))
        paper_book.schema(self.con)
        paper_book.set_fair(self.con, ticker, 'crypto_fair', 0.50)  # the model says 50c; the demo bid is 90c
        paper_book.set_fair(self.con, ticker, 'cross_venue', 0.70)
        k = FakeDemo()
        k.book_positions = [{'ticker': ticker, 'position_fp': str(sum(n for _, n in scanners_filled))}]
        return k

    def test_crypto_fair_bets_settle_now_that_it_has_stopped(self):
        k = self.held([('crypto_fair', 5)])
        self.assertEqual(kalshi_trader.exits(self.con, k, public, NOW, statuses={}), [])  # before #107: sold 5 into the 90c bid
        self.assertEqual(kalshi_trader.exits(self.con, k, public, NOW), [])  # no statuses: no exits
        # stopped on 2026-11-22 (simplify step 13): even a promising card no longer lets its model sell; the bets settle
        self.assertEqual(kalshi_trader.exits(self.con, k, public, NOW, statuses={'crypto_fair': 'promising'}), [])
        self.assertEqual(k.orders, [])

    def test_a_shared_position_is_valued_by_the_scanners_that_may_still_trade(self):
        k = self.held([('crypto_fair', 3), ('cross_venue', 2)])
        out = kalshi_trader.exits(self.con, k, public, NOW, statuses={})
        # cross_venue's model only (not the average 0.60), and only cross_venue's 2 contracts: crypto_fair's 3 settle
        self.assertEqual((out[0]['fair'], out[0]['contracts']), (0.70, 2))
        row = self.con.execute("SELECT scanner, filled FROM demo_orders WHERE kind='exit'").fetchone()
        self.assertEqual(row['scanner'], 'cross_venue')

    def test_an_allowed_opener_that_already_exited_leaves_the_shadow_share_alone(self):
        # Astra (PR #107, 3b6d02a): after cross_venue sold its 2, the next exit sold crypto_fair's 3
        k = self.held([('crypto_fair', 3), ('cross_venue', 2)])
        self.con.execute("INSERT INTO demo_orders(kind,at,scanner,ticker,side,contracts,limit_price,filled,closed_at) "
                         "VALUES('exit',?,'cross_venue','KXBTCD-26SEP2612-T86499.99','yes',2,0.9,2,?)",
                         ((NOW - timedelta(hours=1)).isoformat(), (NOW - timedelta(hours=1)).isoformat()))
        k.book_positions = [{'ticker': 'KXBTCD-26SEP2612-T86499.99', 'position_fp': '3'}]
        self.assertEqual(kalshi_trader.exits(self.con, k, public, NOW, statuses={}), [])
        self.assertEqual(k.orders, [])

    def test_the_cycle_passes_the_gate(self):
        import inspect
        self.assertIn('kalshi_trader.exits(con, demo, public, statuses=gate)', inspect.getsource(scanners.run_all))


class StaleEmptyPositions(Harness):
    """QA block on #107 (3b6d02a): every positions read stale (empty) was taken as an empty account, and place() sized a
    full 2% order into an event already at its 6% limit (165 contracts instead of 26)."""
    BIG = {**POSITION, 'market_exposure_dollars': '50.000000'}  # $50 on KXPAYROLLS-26SEP; 6% of ~$880 is $52.8
    HELD = {'market_positions': [BIG, FLAT], 'event_positions': [{}, {}], 'cursor': ''}

    def setUp(self):
        super().setUp()
        # the bot's own entry, as production has it (cross_venue bought the 45 payrolls contracts, 2026-09-26 00:11)
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,filled,close_time,"
                         "closed_at) VALUES('entry','s0','2026-09-26T00:11:00+00:00','cross_venue',?,?,'yes',45,0.39,45,"
                         "'2026-10-02T12:29:00Z','2026-09-26T00:12:00+00:00')", (TICKER, TICKER.rsplit('-', 1)[0]))
        self.con.commit()  # the hedge job reads it on its own connection

    @staticmethod
    def signal():
        return {'id': 'sigA', 'scanner': 'ai_forecast', 'market': 'KXPAYROLLS-26SEP-T150000', 'close_at': '2026-10-02T12:29:00Z',
                'side': 'no', 'price': 0.13, 'model_p': 0.70, 'meta': '{}', 'created_at': NOW.isoformat()}

    @staticmethod
    def demo_market(path):
        if path.endswith('/orderbook'):
            return {'orderbook_fp': {'yes_dollars': [['0.9000', '100000']], 'no_dollars': []}}
        return {'market': {'exchange_index': 0, 'ticker': path.rsplit('/', 1)[-1], 'title': 'Payrolls', 'yes_sub_title': 'above',
                           'close_time': '2026-10-02T12:29:00Z', 'status': 'active'}}

    def place(self, positions, balances=(FRESH,)):
        k = scripted(balances, positions)
        k.orders, k.transfers = [], []
        k.resting_orders = lambda: []
        k.order = lambda *a, **kw: k.orders.append(a) or {'order_id': f'o{len(k.orders)}', 'fill_count': '0'}
        k.transfer = lambda *a: k.transfers.append(a)
        rows = kalshi_trader.place(self.con, k, [self.signal()], {}, self.demo_market, NOW)
        return k, rows

    def test_astras_cap_repro_stale_empty_reads_cannot_pass_the_event_cap(self):
        # Astra (PR #107, 3b6d02a): $1,000 equity, $55 on the event, 6% cap $60. Fresh reads allowed $59.9961; three
        # stale empty reads let 188 contracts through, $74.98 on the event.
        cash = {'balance': 100000, 'balance_dollars': '1000.0000', 'portfolio_value': 0, 'updated_ts': 1790424202,
                'balance_breakdown': [{'balance': '1000.0000', 'exchange_index': 0}]}
        held = {'market_positions': [{**POSITION, 'market_exposure_dollars': '55.000000'}, FLAT], 'event_positions': [{}, {}]}

        def run(positions):
            k = scripted([cash], positions)
            k.orders, k.transfers = [], []
            k.resting_orders = lambda: []
            k.order = lambda *a, **kw: k.orders.append(a) or {'order_id': f'o{len(k.orders)}', 'fill_count': '0'}
            k.transfer = lambda *a: k.transfers.append(a)
            self.con.execute("DELETE FROM demo_orders WHERE signal_id='sigA'")
            return k, kalshi_trader.place(self.con, k, [self.signal()], {}, self.demo_market, NOW)[0]

        k, row = run([held])
        per = 0.10 + kalshi_trader.fee(0.10)
        self.assertLessEqual(55 + row['contracts'] * per, 60 + 1e-9)  # fresh: sized to the room under $60
        self.assertGreater(row['contracts'], 0)
        k, row = run([NO_POSITIONS])
        self.assertEqual((row['status'], k.orders), ('skipped', []))  # stale: nothing, never $74.98 on the event

    def test_an_uncertain_transfer_then_unconfirmed_balances_send_no_order(self):
        # Astra (PR #107, 3b6d02a): a transfer answered 504, then six inconsistent balance reads; place() still sent
        k = scripted([FRESH, FRESH, FRESH, STALE, FRESH, STALE, FRESH, TORN, TORN], [self.HELD])
        k.orders, k.sent_transfers = [], []
        k.resting_orders = lambda: []
        k.order = lambda *a, **kw: k.orders.append(a) or {'order_id': f'o{len(k.orders)}', 'fill_count': '0'}

        def transfer(*a):
            k.sent_transfers.append(a)
            raise KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 504: timeout', 504)
        k.transfer = transfer
        rows = kalshi_trader.place(self.con, k, [self.signal()], {}, self.demo_market, NOW)
        self.assertEqual(len(k.sent_transfers), 1)  # the round tried to move collateral to shard 0 and the answer was lost
        self.assertEqual((rows[0]['status'], rows[0]['order_id'], k.orders), ('skipped', None, []))
        self.assertIn('could not be confirmed', rows[0]['reason'])

    def test_fresh_reads_leave_only_the_event_room(self):
        k, rows = self.place([self.HELD])
        self.assertEqual(rows[0]['contracts'], 26)  # the ~$2.77 left under the event limit

    def test_all_stale_reads_send_no_order(self):
        k, rows = self.place([NO_POSITIONS])  # before: 165 contracts, the event at ~$67.6 against $52.8
        self.assertEqual((rows[0]['status'], rows[0]['order_id'], k.orders, k.transfers), ('skipped', None, [], []))
        self.assertFalse(kalshi_trader.positions_trusted(self.con, k, [], NOW))

    def test_a_skip_for_an_unaccounted_bet_names_it_and_its_close_time(self):
        # #465: after a demo reset this skip lasts until the bet's market closes (weeks maybe); it read like a one-cycle
        # hiccup ("reads disagreed (stale snapshots)") and named nothing
        k, rows = self.place([NO_POSITIONS])
        self.assertEqual(rows[0]['reason'],
                         "the demo positions read does not account for the bot's bet on KXPAYROLLS-26SEP-T100000 (closes "
                         "2026-10-02 12:29 UTC): no order this cycle (a stale read clears next cycle; a bet gone in a demo "
                         "reset or an exit the bot did not record keeps entries closed until its market closes)")
        self.assertNotIn('reads disagreed', rows[0]['reason'])
        stored = self.con.execute("SELECT status, reason FROM demo_orders WHERE signal_id='sigA'").fetchone()
        self.assertEqual(tuple(stored), ('skipped', rows[0]['reason']))  # the orders table shows it too

    def test_reads_that_disagree_keep_the_transient_reason(self):
        # the balance reads disagree (a stale snapshot) while the bet is also unseen: a genuine read failure, one cycle
        k, rows = self.place([NO_POSITIONS], balances=[STALE, FRESH, STALE, FRESH, TORN, TORN])
        self.assertEqual((rows[0]['status'], k.orders), ('skipped', []))
        self.assertEqual(rows[0]['reason'], kalshi_trader.READS_DISAGREED)
        self.assertNotIn(TICKER, rows[0]['reason'])

    def test_several_unaccounted_bets_are_named_up_to_three(self):
        for i in range(4):
            t = f'KXCPI-26OCT-T{i}'
            self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,filled,"
                             "close_time,closed_at) VALUES('entry',?,'2026-09-26T00:11:00+00:00','ai_forecast',?,'KXCPI-26OCT',"
                             "'yes',5,0.3,5,'2026-10-15T12:30:00Z','2026-09-26T00:12:00+00:00')", (f'c{i}', t))
        gate = kalshi_trader.entry_gate(self.con, FakeDemo(), {'confirmed': True}, [], NOW)
        self.assertEqual((gate['blocked'], gate['cause'], len(gate['bets'])), (True, 'unaccounted_bets', 5))
        self.assertEqual(gate['bets'][0], {'ticker': 'KXCPI-26OCT-T0', 'close_time': '2026-10-15T12:30:00Z'})
        self.assertIn("bets on KXCPI-26OCT-T0 (closes 2026-10-15 12:30 UTC), KXCPI-26OCT-T1 (closes 2026-10-15 12:30 UTC), "
                      "KXCPI-26OCT-T2 (closes 2026-10-15 12:30 UTC) and 2 more: no order this cycle", gate['reason'])

    def test_the_account_view_serves_the_gate_and_when_it_closed(self):
        # #465: ops/jobs/alerts.py alerts past 2 h of closed entries; the account job judges every 5 min, signals or not
        def view(positions, at):
            k = scripted([FRESH], positions)
            k.fills, k.resting_orders = (lambda n: []), (lambda: [])
            with patch.object(kalshi_trader, '_now', lambda: at):
                return kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET), prod=market_reader(PROD_MARKET))
        v = view([NO_POSITIONS], NOW)
        self.assertEqual(v['entry_gate'] | {'reason': None}, {
            'blocked': True, 'cause': 'unaccounted_bets', 'since': NOW.isoformat(), 'reason': None,
            'bets': [{'ticker': TICKER, 'close_time': '2026-10-02T12:29:00Z'}]})
        self.assertIn(TICKER, v['entry_gate']['reason'])
        self.assertFalse(v['balance']['confirmed'])
        later = view([NO_POSITIONS], NOW + timedelta(hours=3))
        self.assertEqual(later['entry_gate']['since'], NOW.isoformat())  # kept across runs (demo_state, restarts too)
        held = view([self.HELD], NOW + timedelta(hours=4))
        self.assertEqual((held['entry_gate']['blocked'], held['entry_gate']['since'], held['balance']['confirmed']), (False, None, True))
        self.assertIsNone(kalshi_trader._state(self.con, 'entry_gate'))
        again = view([NO_POSITIONS], NOW + timedelta(hours=5))
        self.assertEqual(again['entry_gate']['since'], (NOW + timedelta(hours=5)).isoformat())  # a new block starts afresh

    def test_no_bet_of_the_bots_open_means_empty_is_believed(self):
        self.assertTrue(kalshi_trader.positions_trusted(self.con, FakeDemo(), [], NOW + timedelta(days=7)))  # market closed
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,limit_price,filled) "
                         "VALUES('exit',NULL,?,'cross_venue',?,'yes',45,0.5,45)", (NOW.isoformat(), TICKER))
        self.assertTrue(kalshi_trader.positions_trusted(self.con, FakeDemo(), [], NOW))  # sold: nothing held

    def test_the_equity_series_skips_a_stale_empty_read(self):
        k = scripted([FRESH], [NO_POSITIONS])
        k.fills, k.resting_orders = (lambda n: []), (lambda: [])
        # account_view reads the wall clock (_now): pin it to NOW, or the bot's bet (closing 2026-10-02) counts as
        # closed once the real date passes it, and the empty read is believed (a date bomb that turned CI red on Oct 5).
        with patch.object(kalshi_trader, '_now', lambda: NOW):
            v = kalshi_trader.account_view(self.con, k, market_reader(DEMO_MARKET), prod=market_reader(PROD_MARKET))
        self.assertFalse(v['balance']['confirmed'])  # cash only would have been recorded as the account's value
        book.job(None, None, {'value': v | {'at': NOW.isoformat()}, 'error': None}, NOW, readers={})
        self.assertEqual(book.history('kalshi'), [])

    def btc_bet(self, closes='2026-09-26T21:00:00Z'):
        btc = 'KXBTCD-26SEP2617-T85499.99'
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,filled,close_time) "
                         "VALUES('entry','s-btc','2026-09-26T11:30:00+00:00','crypto_fair',?,?,'yes',10,0.4,10,?)",
                         (btc, btc.rsplit('-', 1)[0], closes))
        self.con.commit()
        return btc

    def test_the_perps_hedge_of_an_unseen_crypto_bet_is_held(self):
        self.btc_bet()
        k = scripted([FRESH], [NO_POSITIONS])
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k), patch.object(Kalshi, 'configured', True):
            exposure, unknown, note = perps.kalshi_exposure(NOW)
        self.assertEqual((exposure, unknown), ({}, {'BTC-USD'}))  # BTC only: ETH hedges, unwinds and mirror go on
        self.assertIn('hedges held', note)
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=scripted([FRESH], [NO_POSITIONS])), patch.object(Kalshi, 'configured', True):
            self.assertEqual(perps.kalshi_exposure(NOW + timedelta(hours=10))[1], set())  # bounded by the bet's own close

    def test_a_stale_non_crypto_row_never_freezes_btc_or_eth(self):
        # risk, PR #107: an unseen payrolls bet (closes 2026-10-02) used to hold BTC and ETH, kills and mirror included
        k = scripted([FRESH], [NO_POSITIONS])
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=k), patch.object(Kalshi, 'configured', True):
            self.assertEqual(perps.kalshi_exposure(NOW), ({}, set(), None))
        self.assertFalse(kalshi_trader.positions_trusted(self.con, k, [], NOW))  # while place() still waits

    def test_the_rollback_hedge_cycle_does_not_act_on_an_untrusted_read(self):
        from lab.predmarkets import kalshi_perps
        self.btc_bet()
        k = scripted([FRESH], [NO_POSITIONS])

        class Perps:
            """A previous cycle's post-only GTC hedge quote still rests (Astra, PR #107): it could fill while "held"."""
            configured = True

            def __init__(self, cancel_fails=False):
                self.resting = [{'order_id': 'q1', 'client_order_id': 'lab-hedge-prev', 'status': 'resting'}]
                self.cancel_fails, self.orders = cancel_fails, []

            def resting_hedges(self):
                return [o for o in self.resting if o['client_order_id'].startswith('lab-hedge-')]

            def cancel(self, order_id):
                if self.cancel_fails:
                    raise OSError('504 timeout')
                self.resting = [o for o in self.resting if o['order_id'] != order_id]

            def positions(self):
                raise AssertionError('no new hedge on an untrusted read')

            def order(self, *a, **kw):
                raise AssertionError('no new hedge on an untrusted read')

        for fails in (False, True):
            perps_acct = Perps(fails)
            with patch.object(kalshi_perps, 'Kalshi', return_value=scripted([FRESH], [NO_POSITIONS])), \
                    patch.object(kalshi_perps, 'Perps', return_value=perps_acct), patch.object(Kalshi, 'configured', True):
                out = kalshi_perps.hedge_cycle(execute=True, now=NOW)
            self.assertEqual((out['status'], out['unseen']), ('held', ['KXBTCD-26SEP2617-T85499.99']))
            if not fails:  # the old quote is gone before the cycle holds
                self.assertEqual((perps_acct.resting, out['quotes']['cancelled'], out['quotes']['uncertain']), ([], ['q1'], []))
            else:  # a cancel that may not have landed is said so, not reported as done
                self.assertEqual((out['quotes']['cancelled'], out['quotes']['uncertain']), ([], ['q1']))
        with patch.object(kalshi_perps, 'Kalshi', return_value=k), patch.object(kalshi_perps, 'Perps', return_value=Perps()), \
                patch.object(Kalshi, 'configured', True):
            dry = kalshi_perps.hedge_cycle(execute=False, now=NOW)
        self.assertEqual((dry['status'], dry['quotes']['dry_run'], dry['quotes']['cancelled']), ('held', True, []))

    def test_opposite_sides_of_one_market_net_to_nothing_held(self):
        # risk, PR #107: 10 YES by one scanner and 10 NO by another net to 0 on the exchange; bot_holds counted both
        self.con.execute("DELETE FROM demo_orders")
        for sig, scanner, side in (('a', 'cross_venue', 'yes'), ('b', 'ai_forecast', 'no')):
            self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,limit_price,filled,close_time) "
                             "VALUES('entry',?,?,?,?,?,10,0.4,10,'2026-10-08T12:00:00Z')", (sig, NOW.isoformat(), scanner, TICKER, side))
        self.assertEqual(kalshi_trader.bot_holds(self.con, NOW), {})
        self.assertTrue(kalshi_trader.positions_trusted(self.con, scripted([FRESH], [NO_POSITIONS]), [], NOW))
        k, rows = self.place([NO_POSITIONS])
        self.assertTrue(rows[0]['order_id'])  # orders go on; before, nothing until the market closed

    def test_a_listed_flat_row_newer_than_the_fill_is_believed_an_older_one_is_not(self):
        newer = {**POSITION, 'position_fp': '0.00', 'market_exposure_dollars': '0.000000', 'last_updated_ts': '2026-09-26T11:00:00.0000Z'}
        older = {**newer, 'last_updated_ts': '2026-09-20T09:24:44.0175Z'}  # the old snapshot's kind of row
        for row, trusted in ((newer, True), (older, False)):
            k = scripted([FRESH], [{'market_positions': [row, FLAT], 'event_positions': [{}, {}], 'cursor': ''}])
            self.assertEqual(k.positions(), [])
            self.assertEqual(kalshi_trader.positions_trusted(self.con, k, [], NOW), trusted, row['last_updated_ts'])

    def test_a_stale_reread_after_transfers_is_not_used_for_sizing(self):
        class After(FakeDemo):
            def balance(self, exchange_index=None):  # the re-read after the round comes back from the stale snapshot
                return {**super().balance(), 'shards': {0: 898.74, 2: 19.25}, 'confirmed': False}
        k = After()
        k.shards = {0: 900.0, 2: 0.0}
        with patch.object(kalshi_trader, 'shard_floors', return_value={0: 400.0, 2: 450.0}):
            out = kalshi_trader.rebalance_shards(self.con, k, dict(k.shards), 900.0, [], NOW, {})
        self.assertEqual(out['shards'], {0: 450.0, 2: 450.0})  # its own bookkeeping, not the unconfirmed re-read


class FillTime(Harness):
    """Astra's cross-review of PR #107 (ead855f): ``bot_holds`` dated a bet by the order's submission time, so a flat
    snapshot taken between submission and fill passed as newer than the fill."""
    T0 = datetime(2026, 9, 26, 10, 0, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        self.clock = None  # the wall clock after an exchange call; by default the cycle's own time
        self.cycle = None
        p = patch.object(kalshi_trader, '_clock', side_effect=lambda: self.clock or self.cycle, create=True)
        p.start()
        self.addCleanup(p.stop)

    def manage(self, k, minutes, clock=None):
        self.cycle, self.clock = self.at(minutes), clock
        return kalshi_trader.manage(self.con, k, self.at(minutes))

    def at(self, minutes):
        return self.T0 + timedelta(minutes=minutes)

    def flat_read(self, minutes):
        row = {**POSITION, 'position_fp': '0.00', 'market_exposure_dollars': '0.000000',
               'last_updated_ts': self.at(minutes).isoformat().replace('+00:00', 'Z')}
        k = scripted([FRESH], [{'market_positions': [row, FLAT], 'event_positions': [{}, {}], 'cursor': ''}])
        self.assertEqual(k.positions(), [])  # the read lists the market, flat
        return k

    def send(self, contracts=10):
        """A resting GTC entry on the payrolls market, sent at 10:00 through ``place``'s bookkeeping."""
        k = FakeDemo(fill=0)
        k.status['o1'] = {'status': 'resting', 'fill_count_fp': '0'}
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,shard,order_id,"
                         "status,filled,reported,rest_minutes,close_time) VALUES('entry','s1',?,'cross_venue',?,?,'yes',?,0.39,0,'o1',"
                         "?,0,0,30,'2026-10-02T12:29:00Z')",
                         (self.at(0).isoformat(), TICKER, TICKER.rsplit('-', 1)[0], contracts, f'resting, filled 0/{contracts}'))
        self.con.commit()
        return k

    def test_astras_timeline_a_flat_snapshot_before_the_fill_is_not_believed(self):
        k = self.send()
        k.status['o1'].update(status='executed', fill_count_fp='10', taker_fill_cost_dollars='3.90')  # fills at 10:10
        self.manage(k, 11)  # the bot sees it at 10:11 (closes the row then)
        stale = self.flat_read(5)  # the account as it was at 10:05, before the fill
        self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, stale, [], self.at(11)), [TICKER])  # before: []
        self.assertFalse(kalshi_trader.positions_trusted(self.con, stale, [], self.at(11)))
        fresh = self.flat_read(20)  # flat at 10:20, after the fill: really gone (settled early, netted, closed by hand)
        self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, fresh, [], self.at(21)), [])

    def test_a_filled_row_not_yet_closed_has_no_known_fill_time(self):
        k = self.send()
        k.status['o1'].update(fill_count_fp='4', taker_fill_cost_dollars='1.56')  # 4 of 10 filled, still resting
        self.manage(k, 6)
        self.assertEqual(kalshi_trader.bot_holds(self.con, self.at(6)), {TICKER: None})  # more can fill: time unknown
        for minutes in (5, 30):  # even a flat row newer than everything seen so far proves nothing yet
            self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, self.flat_read(minutes), [], self.at(31)), [TICKER])

    def test_a_partial_fill_cancelled_later_is_dated_by_the_cancel(self):
        k = self.send()
        k.status['o1'].update(fill_count_fp='4', taker_fill_cost_dollars='1.56')
        self.manage(k, 6)
        k.status['o1']['fill_count_fp'] = '7'  # 3 more fill while the cancel lands at 10:30 (rest time)
        self.manage(k, 30)
        row = self.con.execute("SELECT filled, closed_at FROM demo_orders WHERE signal_id='s1'").fetchone()
        self.assertEqual((row['filled'], row['closed_at']), (7.0, kalshi_trader._iso(self.at(30))))
        self.assertEqual(kalshi_trader.bot_holds(self.con, self.at(31)), {TICKER: self.at(30)})
        self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, self.flat_read(20), [], self.at(31)), [TICKER])  # 10:20 < 10:30
        self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, self.flat_read(31), [], self.at(32)), [])


class FillClock(FillTime):
    """Astra's re-review of PR #107 (390e260): ``closed_at`` is the cycle's start, taken before the order is read or
    cancelled. Cycle 10:30:00, a flat snapshot at 10:30:01, 7 fills counted by the cancel's re-read at 10:30:02: the bet
    was dated 10:30:00 and the 10:30:01 flat row passed as newer than the fill."""

    def cancel_with_fills(self, k, fills='7', **extra):
        original = k.cancel

        def cancel(oid, shard, ticker):  # the fills land while the cancel is in flight
            k.status[oid].update(fill_count_fp=fills, taker_fill_cost_dollars='2.73', **extra)
            return original(oid, shard, ticker)
        k.cancel = cancel

    def test_astras_repro_a_fill_during_the_cycle_is_dated_after_the_read(self):
        k = self.send()
        self.cancel_with_fills(k)
        self.manage(k, 30, clock=self.at(30 + 2 / 60))  # cycle 10:30:00; the re-read answers at 10:30:02
        row = self.con.execute("SELECT filled, closed_at, seen_at FROM demo_orders WHERE signal_id='s1'").fetchone()
        self.assertEqual((row['filled'], row['closed_at']), (7.0, kalshi_trader._iso(self.at(30))))  # closed_at: the cycle
        self.assertEqual(kalshi_trader._when(row['seen_at']), self.at(30 + 2 / 60))  # seen_at: after the read
        stale = self.flat_read(30 + 1 / 60)  # the 10:30:01 snapshot
        self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, stale, [], self.at(31)), [TICKER])  # before: []
        self.assertFalse(kalshi_trader.positions_trusted(self.con, stale, [], self.at(31)))
        self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, self.flat_read(30 + 3 / 60), [], self.at(31)), [])

    def test_the_exchanges_update_time_wins_when_it_is_later(self):
        k = self.send()
        self.cancel_with_fills(k, last_update_time='2026-09-26T10:30:05.250Z')  # our clock runs 3 s behind the exchange
        self.manage(k, 30, clock=self.at(30 + 2 / 60))
        self.assertEqual(kalshi_trader.bot_holds(self.con, self.at(31)), {TICKER: self.at(30 + 5.25 / 60)})
        self.assertEqual(kalshi_trader.unconfirmed_bets(self.con, self.flat_read(30 + 4 / 60), [], self.at(31)), [TICKER])

    def test_withdraw_and_an_ioc_exit_are_stamped_after_their_calls(self):
        k = self.send()
        k.resting_orders = lambda: [{'order_id': 'o1', 'client_order_id': 'lab-s1', 'ticker': TICKER}]
        self.cancel_with_fills(k)
        self.con.execute("UPDATE demo_orders SET scanner='crypto_fair' WHERE signal_id='s1'")  # shadow-only: withdrawn
        self.cycle, self.clock = self.at(30), self.at(30 + 2 / 60)
        kalshi_trader.withdraw(self.con, k, {}, self.at(30))
        seen = self.con.execute("SELECT seen_at FROM demo_orders WHERE signal_id='s1'").fetchone()['seen_at']
        self.assertEqual(kalshi_trader._when(seen), self.at(30 + 2 / 60))
        self.clock = self.at(40 + 1 / 60)  # an IOC exit sent in the 10:40 cycle answers at 10:40:01
        paper_book.schema(self.con)
        paper_book.set_fair(self.con, TICKER, 'cross_venue', 0.10)
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,limit_price,filled,closed_at,close_time) "
                         "VALUES('entry','s2',?,'cross_venue',?,'yes',5,0.4,5,?,'2026-10-02T12:29:00Z')",
                         (self.at(0).isoformat(), TICKER, self.at(1).isoformat()))
        exit_demo = FakeDemo(fill=5)
        exit_demo.book_positions = [{'ticker': TICKER, 'position_fp': '12'}]
        kalshi_trader.exits(self.con, exit_demo, public, self.at(40), statuses={})
        seen = self.con.execute("SELECT seen_at FROM demo_orders WHERE kind='exit'").fetchone()['seen_at']
        self.assertEqual(kalshi_trader._when(seen), self.at(40 + 1 / 60))


class LegacySchema(unittest.TestCase):
    """Astra's reciprocal review of PR #107 (ba771d2): the hedge job reads ``demo_orders`` through ``scanners._db()``,
    which does not migrate it. On production's table from before ``seen_at``, ``bot_holds`` hit the missing column,
    caught the error and said "no bets", so a stale empty read could unwind a live hedge."""
    BTC = 'KXBTCD-26SEP2617-T85499.99'
    OLD = ('CREATE TABLE demo_orders(id INTEGER PRIMARY KEY, kind TEXT, signal_id TEXT UNIQUE, at TEXT, scanner TEXT, ticker TEXT, '
           'event TEXT, side TEXT, contracts INTEGER, limit_price REAL, shard INTEGER, order_id TEXT, status TEXT, filled REAL, '
           'avg_price REAL, reason TEXT, closed_at TEXT, close_time TEXT, reported REAL, rest_minutes INTEGER, edge REAL)')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 's.sqlite'
        p = patch.object(scanners, 'DB', self.db)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def table(self, ddl):
        import sqlite3
        con = sqlite3.connect(self.db)
        con.execute(ddl)
        con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,limit_price,filled,closed_at,close_time) "
                    "VALUES('entry','s1','2026-09-26T11:30:00+00:00','crypto_fair',?,'yes',10,0.4,10,'2026-09-26T11:31:00+00:00',"
                    "'2026-09-26T21:00:00Z')", (self.BTC,))
        con.commit()
        con.close()

    def exposure(self, positions):
        with patch('lab.predmarkets.kalshi_account.Kalshi', return_value=scripted([FRESH], positions)), patch.object(Kalshi, 'configured', True):
            return perps.kalshi_exposure(NOW)

    def test_an_unmigrated_table_holds_the_coin_on_a_stale_empty_read(self):
        self.table(self.OLD)  # no kalshi_trader.schema: the column is still missing
        exposure, hold, note = self.exposure([NO_POSITIONS])
        self.assertEqual((exposure, hold), ({}, {'BTC-USD'}))  # before: ({}, set()), the hedge unwound
        con = scanners._db()
        try:
            self.assertEqual(kalshi_trader.bot_holds(con, NOW), {self.BTC: None})  # fill time unknown: no flat row counts
            cols = {r[1] for r in con.execute('PRAGMA table_info(demo_orders)')}
        finally:
            con.close()
        self.assertNotIn('seen_at', cols)  # the read path migrated nothing

    def test_a_missing_table_is_a_first_run_with_no_bets(self):
        exposure, hold, note = self.exposure([NO_POSITIONS])
        self.assertEqual((exposure, hold, note), ({}, set(), None))

    def test_any_other_database_error_holds_every_bet_product(self):
        self.table(self.OLD)
        import sqlite3
        con = sqlite3.connect(self.db)
        con.execute('ALTER TABLE demo_orders RENAME COLUMN filled TO filled_old')  # a table the query cannot read
        con.commit()
        con.close()
        exposure, hold, note = self.exposure([NO_POSITIONS])
        self.assertEqual(hold, set(perps.BET_PRODUCTS))  # held, never "no bets"
        self.assertIn('read failed', note)


class SleeveNav(unittest.TestCase):
    def test_the_plan_carries_no_second_sleeve_nav(self):
        # 2026-09-26: accounts.sleeves.crypto-trend.nav 1.0 (the journal) vs plan...crypto-trend.nav 1.0004 (a projection)
        preview = {'crypto-trend': {'capital': 10004.996, 'tier': 'incubation', 'nav': 1.0004115, 'drawdown': 0.0, 'weights': {'BTC/USD': 0.5}},
                   'etf-sma-trend': {'skipped': 'killed', 'tier': 'incubation'}}
        out = live.plan_sleeves(preview)
        self.assertEqual(out['crypto-trend'], {'capital': 10004.996, 'tier': 'incubation', 'weights': {'BTC/USD': 0.5}})
        self.assertEqual(out['etf-sma-trend'], preview['etf-sma-trend'])
        self.assertEqual(live.plan_sleeves(None), {})


if __name__ == '__main__':
    unittest.main()
