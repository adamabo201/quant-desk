import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.predmarkets import kalshi_names, kalshi_trader, paper_book
from lab.scanners import engine as scanners
from lab.predmarkets.kalshi_account import fee


class FakeDemo:
    """The demo account as the API reports it."""

    def __init__(self, balance=900.0, fill=0):
        self.shards, self.fill, self.orders, self.cancelled, self.transfers = {0: balance, 2: 0.0}, fill, [], [], []
        self.book_positions, self.status = [], {}

    def balance(self):
        return {'total_usd': sum(self.shards.values()), 'portfolio_value_usd': 0.0, 'shards': dict(self.shards)}

    def positions(self):
        return self.book_positions

    def resting_orders(self):
        return []

    def transfer(self, amount, source, dest):
        self.transfers.append((amount, source, dest))
        self.shards[source] -= amount
        self.shards[dest] += amount

    def order(self, ticker, side, price, count, shard, tif='immediate_or_cancel', reduce_only=False, client_order_id=None):
        self.orders.append({'ticker': ticker, 'side': side, 'price': price, 'count': count, 'shard': shard, 'tif': tif, 'reduce_only': reduce_only})
        oid = f'o{len(self.orders)}'
        self.status[oid] = {'status': 'resting', 'fill_count_fp': str(min(self.fill, count))}
        return {'order_id': oid, 'fill_count': str(min(self.fill, count))}

    def get_order(self, oid):
        return self.status[oid]

    def cancel(self, oid, shard, ticker):
        self.cancelled.append(oid)
        self.status[oid]['status'] = 'canceled'


class RestingDemo(FakeDemo):
    """A demo account that lists its resting orders with their client order ids."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.cids, self.tickers = {}, {}

    def order(self, ticker, *a, client_order_id=None, **kw):
        o = super().order(ticker, *a, client_order_id=client_order_id, **kw)
        self.cids[o['order_id']], self.tickers[o['order_id']] = client_order_id, ticker
        return o

    def resting_orders(self):
        return [{'order_id': oid, 'client_order_id': self.cids.get(oid), 'ticker': self.tickers.get(oid, 'KXBTCD-26SEP2508-T86499.99')}
                for oid, st in self.status.items() if st['status'] == 'resting']


def public(path):
    if path.endswith('/orderbook'):
        return {'orderbook_fp': {'yes_dollars': [['0.9000', '500']], 'no_dollars': []}}
    return {'market': {'exchange_index': 2, 'ticker': path.rsplit('/', 1)[-1], 'title': 'Bitcoin price on Sep 25, 2026?',
                       'yes_sub_title': '$8' + path.rsplit('-T8', 1)[-1][:1] + ',500 or above' if '-T8' in path else '$85,500 or above', 'close_time': '2026-09-25T12:00:00Z', 'yes_bid_dollars': '0.60', 'yes_ask_dollars': '0.62'}}


# The execution tests below use crypto tickers for their mechanics (the fast-market rest time) under a scanner that may
# trade: event_consensus with a promising scorecard (earn-first). crypto_fair stopped on 2026-11-22 and may not trade.
OPEN = {'event_consensus': 'promising'}


def signal(i, side='no', price=0.13, model_p=0.70, scanner='event_consensus'):
    return {'id': f'sig{i}', 'scanner': scanner, 'market': f'KXBTCD-26SEP2508-T8{i}499.99', 'close_at': '2026-09-25T12:00:00Z',
            'side': side, 'price': price, 'model_p': model_p, 'meta': '{}', 'created_at': '2026-09-25T11:00:00+00:00'}


class DemoTrader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()
        self.now = datetime(2026, 9, 25, 11, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()

    def test_real_order_is_sized_on_the_real_balance_and_collateral_moves_to_the_shard(self):
        k = FakeDemo(balance=900.0)
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, self.now)
        # The demo book offers NO at 0.10 (YES bid 0.90), below the +EV limit for P(NO) = 0.30: the order takes it.
        per = 0.10 + fee(0.10)
        self.assertEqual(rows[0]['contracts'], int(900 * kalshi_trader.MAX_ORDER // per))  # 2% of $900, not a made-up bankroll
        o = k.orders[0]
        self.assertEqual((o['side'], o['price'], o['shard'], o['tif']), ('ask', 0.90, 2, 'good_till_canceled'))  # buying NO = selling YES
        self.assertEqual(k.transfers[0][1:], (0, 2))  # the proactive shard rebalance, before any order
        self.assertEqual(rows[0]['status'], f"resting, filled 0/{rows[0]['contracts']}")
        # Already handled signals are never sent twice.
        self.assertEqual(kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, self.now), [])

    def test_no_entry_rests_against_an_empty_demo_book(self):
        """An entry that would rest with no demo bid on its side (and no ask worth taking) is skipped, quietly; a bid
        on its side, or an ask worth taking, is traded as before; the fill rate is labelled as demo evidence."""
        books = {'empty': {'yes_dollars': [], 'no_dollars': []},
                 'bid_on_our_side': {'yes_dollars': [], 'no_dollars': [['0.0800', '50']]},
                 'ask_only_too_dear': {'yes_dollars': [['0.5000', '50']], 'no_dollars': []}}

        def pub(name):
            return lambda path: {'orderbook_fp': books[name]} if path.endswith('/orderbook') else public(path)
        k = FakeDemo(balance=900.0)
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, pub('empty'), self.now)
        self.assertEqual((rows[0]['status'], rows[0]['contracts'], rows[0]['order_id'], k.orders), ('skipped', 0, None, []))
        self.assertEqual(rows[0]['reason'], 'no demo bid on the NO side: bid 0.13 (no demo bid); edge 16.2c after fee')
        self.assertTrue(rows[0]['reason'].startswith(kalshi_trader.QUIET_SKIPS))  # routine: in the table, not the log
        rows = kalshi_trader.place(self.con, k, [signal(2)], OPEN, pub('ask_only_too_dear'), self.now)
        self.assertEqual((rows[0]['status'], k.orders), ('skipped', []))
        self.assertEqual(rows[0]['reason'], 'no demo bid on the NO side: bid 0.13 (no demo bid); ask 0.50 not worth taking; edge 16.2c after fee')
        rows = kalshi_trader.place(self.con, k, [signal(3)], OPEN, pub('bid_on_our_side'), self.now)
        self.assertEqual((rows[0]['limit_price'], len(k.orders)), (0.09, 1))  # 1c over the demo bid on the NO side
        self.assertTrue(rows[0]['reason'].startswith('bid 0.09 over the demo bid 0.08'))
        quote = kalshi_trader.entry_price(0.30, books['empty'], 'no', 0.13)
        self.assertEqual((quote['empty'], quote['price']), (True, 0.13))
        self.assertFalse(kalshi_trader.entry_price(0.30, {'yes_dollars': [['0.9000', '500']]}, 'no', 0.13)['empty'])  # takes the ask
        view = kalshi_trader.orders_view(self.con)
        self.assertEqual((view['fill_rate_label'], view['sent']), (kalshi_trader.NOT_EVIDENCE, 1))
        self.assertIn('no entry when the demo book shows no bid on the order\'s side', view['rules'])

    def test_earn_first_and_failing_scanners_do_not_trade(self):
        k = FakeDemo()
        self.assertEqual(kalshi_trader.place(self.con, k, [signal(1, scanner='event_consensus')], {'event_consensus': 'incubating'}, public, self.now), [])  # earn-first
        self.assertEqual(kalshi_trader.place(self.con, k, [signal(2, scanner='ai_forecast')], {'ai_forecast': 'failing'}, public, self.now), [])
        self.assertEqual(k.orders, [])

    def test_the_stopped_scanners_send_no_demo_order_even_when_promising(self):
        # 2026-11-22, owner (simplify step 13): crypto_fair, asset_fair and weather_fair stopped and left
        # paper_book.SCANNERS; a stored signal of theirs sends nothing, whatever its scorecard says. AI forecasts still trade.
        k = FakeDemo()
        stopped = [{**signal(30, scanner='crypto_fair'), 'id': 'c30'},
                   {**signal(31, scanner='asset_fair'), 'market': 'KXWTI-26SEP28-T70.99', 'close_at': '2026-09-28T12:00:00Z'},
                   {**signal(32, scanner='weather_fair'), 'market': 'KXHIGHNY-26SEP26-B75.5', 'close_at': '2026-09-26T04:00:00Z'}]
        promising = {'crypto_fair': 'promising', 'asset_fair': 'promising', 'asset_fair:KXWTI': 'promising',
                     'weather_fair': 'promising'}
        self.assertEqual(kalshi_trader.place(self.con, k, stopped, promising, public, self.now), [])
        self.assertEqual((k.orders, self.con.execute('SELECT COUNT(*) FROM demo_orders').fetchone()[0]), ([], 0))
        ai = {**signal(33, scanner='ai_forecast'), 'close_at': '2026-09-28T12:00:00Z'}
        rows = kalshi_trader.place(self.con, k, [*stopped, ai], {**promising, 'ai_forecast': 'incubating'}, public, self.now)
        self.assertEqual([r['scanner'] for r in rows], ['ai_forecast'])
        self.assertEqual([o['ticker'] for o in k.orders], [ai['market']])

    def _withdraw_setup(self):
        """One resting event_consensus entry of ours (2 of its contracts filled: a position now), one resting ai_forecast
        entry of ours, an event_consensus row whose exchange order is not under our client id, and someone else's order."""
        k = RestingDemo(fill=2)
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, self.now)  # sent while event_consensus could trade
        slow = {**signal(2, scanner='ai_forecast'), 'close_at': '2026-09-28T12:00:00Z'}
        kalshi_trader.place(self.con, k, [slow], {}, public, self.now)
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,shard,order_id,status,"
                         "filled,reported,rest_minutes) VALUES('entry','sigx',?,'event_consensus','KXBTCD-26SEP2508-T86499.99','KXBTCD-26SEP2508',"
                         "'no',5,0.1,2,'m1','resting, filled 0/5',0,0,3)", (kalshi_trader._iso(self.now),))
        k.status['m1'], k.cids['m1'] = {'status': 'resting', 'fill_count_fp': '0'}, 'manual-1'
        k.status['f1'], k.cids['f1'] = {'status': 'resting', 'fill_count_fp': '0'}, 'web-1'
        k.book_positions = [{'ticker': signal(1)['market'], 'position_fp': '-2', 'market_exposure_dollars': '0.20'}]
        self.con.commit()
        return k

    def test_withdraw_cancels_only_our_resting_orders_of_a_scanner_that_may_not_trade_and_leaves_the_bets(self):
        k = self._withdraw_setup()
        sent, at = len(k.orders), self.now + timedelta(minutes=1)  # before the 3-minute rest is up
        gate = {'event_consensus': 'incubating', 'ai_forecast': 'incubating'}
        self.assertEqual(kalshi_trader.withdraw(self.con, k, {**gate, 'event_consensus': 'promising'}, at), [])  # still allowed: untouched
        out = kalshi_trader.withdraw(self.con, k, gate, at)
        self.assertEqual([(w['order_id'], w['scanner'], w['filled']) for w in out], [('o1', 'event_consensus', 2.0)])
        self.assertEqual(k.cancelled, ['o1'])  # not the ai_forecast order, not 'm1' (no lab- id), not someone else's
        self.assertEqual(len(k.orders), sent)  # nothing sold or bought: the 2 filled contracts stay and settle
        self.assertEqual(k.book_positions, [{'ticker': signal(1)['market'], 'position_fp': '-2', 'market_exposure_dollars': '0.20'}])
        rows = {r['signal_id']: r for r in self.con.execute('SELECT * FROM demo_orders')}
        self.assertTrue(rows['sig1']['status'].startswith('cancelled: event_consensus may not trade now (incubating), filled 2/'))
        self.assertEqual((rows['sig1']['filled'], rows['sig1']['closed_at']), (2.0, kalshi_trader._iso(at)))
        self.assertIsNone(rows['sig2']['closed_at'])
        self.assertIsNone(rows['sigx']['closed_at'])
        self.assertEqual(kalshi_trader.withdraw(self.con, k, gate, at), [])  # once
        # the filled contracts are still the bot's position: exits and the hedge still see them as ours
        bot = self.con.execute("SELECT SUM(filled) FROM demo_orders WHERE ticker=? AND kind='entry'", (signal(1)['market'],)).fetchone()[0]
        self.assertEqual(bot, 2.0)

    def test_the_cycle_withdraws_before_placing_and_logs_it(self):
        from lab.core import activity
        k = self._withdraw_setup()
        with patch.object(scanners, '_demo_client', lambda: k), patch.object(scanners, '_get', side_effect=OSError('offline')), \
                patch.object(scanners, '_cycle_get', side_effect=OSError('offline')), \
                patch.object(activity, 'LOG', Path(self.tmp.name) / 'activity.jsonl'):
            scanners.run_all()
            logged = [e['message'] for e in activity.recent(20)]
        # (the cycle runs at the real clock, so manage() then also expires the other rows placed at self.now)
        self.assertEqual(k.cancelled[0], 'o1')
        status = self.con.execute("SELECT status FROM demo_orders WHERE signal_id='sig1'").fetchone()[0]
        self.assertTrue(status.startswith('cancelled: event_consensus may not trade now'), status)
        self.assertTrue(any('cancelled 1 resting order of scanners that may not trade now (event_consensus)' in t for t in logged), logged)

    def test_a_failed_read_of_resting_orders_does_not_block_the_cycle(self):
        k = self._withdraw_setup()
        k.resting_orders = lambda: (_ for _ in ()).throw(OSError('503'))
        out = kalshi_trader.withdraw(self.con, k, {}, self.now)
        self.assertEqual((k.cancelled, out[0]['error']), ([], 'reading resting orders: 503'))

    def test_ai_forecasts_trade_on_demo_while_incubating_curated_and_analyst_alike(self):
        # User decision 2026-09-25: AI probabilities build their record with real demo orders (not earn-first).
        k = FakeDemo()
        sigs = [{**signal(i, scanner='ai_forecast'), 'meta': json.dumps({'forecast_id': fid})} for i, fid in ((3, 'cpi-sep'), (4, 'analyst-u3'))]
        rows = kalshi_trader.place(self.con, k, sigs, {'ai_forecast': 'incubating'}, public, self.now)
        self.assertEqual(([r['scanner'] for r in rows], len(k.orders)), (['ai_forecast', 'ai_forecast'], 2))
        self.assertEqual(kalshi_trader.place(self.con, FakeDemo(), [{**sigs[0], 'id': 'sig9'}], {'ai_forecast': 'failing'}, public, self.now), [])

    def test_resting_orders_are_cancelled_after_ten_minutes(self):
        k = FakeDemo(fill=3)
        slow = {**signal(1, scanner='ai_forecast'), 'close_at': '2026-09-28T12:00:00Z'}  # not a fast market: settles in days
        kalshi_trader.place(self.con, k, [slow], {}, public, self.now)
        self.assertEqual(kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=5)), [])
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=11))
        self.assertEqual(k.cancelled, ['o1'])
        view = kalshi_trader.orders_view(self.con)
        self.assertTrue(view['orders'][0]['status'].startswith('cancelled after 10 min, filled 3/'))
        self.assertEqual(view['orders'][0]['name'], 'Bitcoin $81,500 or above at 8am ET, Sep 25')  # from the market we fetched

    def test_fast_crypto_orders_rest_three_minutes(self):
        k = FakeDemo(fill=0)
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, self.now)
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=2))
        self.assertEqual(k.cancelled, [])
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=3))
        self.assertEqual(k.cancelled, ['o1'])
        self.assertTrue(kalshi_trader.orders_view(self.con)['orders'][0]['status'].startswith('cancelled after 3 min, filled 0/'))

    def test_exit_sells_a_bot_position_when_the_demo_bid_beats_model_value(self):
        k = FakeDemo(fill=100)
        kalshi_trader.place(self.con, k, [signal(1, side='yes', price=0.80, model_p=0.95)], OPEN, public, self.now)
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=11))
        ticker = signal(1)['market']
        k.book_positions = [{'ticker': ticker, 'position_fp': '5', 'market_exposure_dollars': '4.0'}]
        paper_book.schema(self.con)
        paper_book.set_fair(self.con, ticker, 'event_consensus', 0.85)  # model now values YES at 85c; demo bid is 90c
        out = kalshi_trader.exits(self.con, k, public, self.now, statuses=OPEN)
        self.assertEqual(out[0]['contracts'], 5)
        self.assertEqual((k.orders[-1]['side'], k.orders[-1]['reduce_only']), ('ask', True))
        self.assertGreaterEqual(k.orders[-1]['price'] - fee(k.orders[-1]['price']), 0.86)
        # Positions the bot did not open (probes, manual trades) are never touched.
        k.book_positions = [{'ticker': 'KXOTHER-1', 'position_fp': '5'}]
        self.assertEqual(kalshi_trader.exits(self.con, k, public, self.now, statuses=OPEN), [])

    def _exit_ready(self):
        """A bot YES position whose model value (85c) the demo bid (90c) beats: exits() tries to sell it."""
        k = FakeDemo(fill=100)
        kalshi_trader.place(self.con, k, [signal(1, side='yes', price=0.80, model_p=0.95)], OPEN, public, self.now)
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=11))
        ticker = signal(1)['market']
        k.book_positions = [{'ticker': ticker, 'position_fp': '5', 'market_exposure_dollars': '4.0'}]
        paper_book.schema(self.con)
        paper_book.set_fair(self.con, ticker, 'event_consensus', 0.85)
        return k

    def _exit_row(self):
        return self.con.execute("SELECT * FROM demo_orders WHERE kind='exit'").fetchone()

    def _logged(self, out):
        from lab.core import activity
        with patch.object(activity, 'LOG', Path(self.tmp.name) / 'activity.jsonl'), patch.dict(kalshi_trader._LOGGED, clear=True):
            kalshi_trader.log([], [], out, self.con, now_ts=1e9)
            return [e['message'] for e in activity.recent(10) if e['kind'] == 'error']

    def test_the_record_beside_an_order_carries_its_decision_price_and_an_exits_split(self):  # #529 item 5
        k = self._exit_ready()
        entry = self.con.execute("SELECT decision_price, split FROM demo_orders WHERE kind='entry'").fetchone()
        self.assertEqual((entry['decision_price'], entry['split']), (0.80, None))  # the signal's production price
        sent = [dict(o) for o in k.orders]
        out = kalshi_trader.exits(self.con, k, public, self.now, statuses=OPEN)
        self.assertEqual(out[0]['contracts'], 5)
        self.assertEqual([dict(o) for o in k.orders][:len(sent)], sent)
        self.assertEqual((k.orders[-1]['side'], k.orders[-1]['count'], k.orders[-1]['reduce_only']), ('ask', 5, True))
        row = self._exit_row()
        self.assertEqual((row['decision_price'], json.loads(row['split'])), (0.9, {'event_consensus': 1.0}))  # the demo bid it sold into
        # a failed book read decided on no price: the record says so, and still names its split
        self.con.execute("DELETE FROM demo_orders WHERE kind='exit'")
        kalshi_trader.exits(self.con, k, lambda p: (_ for _ in ()).throw(TimeoutError('timed out')), self.now, statuses=OPEN)
        row = self._exit_row()
        self.assertEqual((row['decision_price'], json.loads(row['split']), row['order_id']), (None, {'event_consensus': 1.0}, None))

    def test_an_exit_split_follows_each_scanners_open_contracts(self):
        rows = [{'kind': 'entry', 'scanner': 'a', 'filled': 6, 'split': None}, {'kind': 'entry', 'scanner': 'b', 'filled': 4, 'split': None}]
        self.assertEqual(kalshi_trader._exit_split(rows, ['a', 'b']), {'a': 0.6, 'b': 0.4})
        legacy = rows + [{'kind': 'exit', 'scanner': 'a,b', 'filled': 5, 'split': None}]  # spread by entries: a 3, b 2
        self.assertEqual(kalshi_trader._exit_split(legacy, ['a', 'b']), {'a': 0.6, 'b': 0.4})
        recorded = rows + [{'kind': 'exit', 'scanner': 'a,b', 'filled': 5, 'split': json.dumps({'a': 1.0})}]  # a has 1 left, b 4
        self.assertEqual(kalshi_trader._exit_split(recorded, ['a', 'b']), {'a': 0.2, 'b': 0.8})
        self.assertEqual(kalshi_trader._exit_split(recorded, ['b']), {'b': 1.0})  # only the scanners that may trade
        gone = rows + [{'kind': 'exit', 'scanner': 'a,b', 'filled': 10, 'split': json.dumps({'a': 0.6, 'b': 0.4})}]
        self.assertEqual(kalshi_trader._exit_split(gone, ['a', 'b']), {'a': 0.5, 'b': 0.5})  # nothing left on record: equal parts
        self.assertIsNone(kalshi_trader._exit_split(rows, []))
        self.assertIsNone(kalshi_trader._exit_split([{'kind': 'entry'}], ['a']))  # a broken row: None, never a raise

    def test_an_older_demo_orders_table_gains_the_record_columns(self):
        con = sqlite3.connect(':memory:')
        con.execute('''CREATE TABLE demo_orders(id INTEGER PRIMARY KEY, kind TEXT, signal_id TEXT UNIQUE, at TEXT, scanner TEXT,
            ticker TEXT, event TEXT, side TEXT, contracts INTEGER, limit_price REAL, shard INTEGER, order_id TEXT, status TEXT,
            filled REAL, avg_price REAL, reason TEXT, closed_at TEXT, close_time TEXT)''')
        con.execute("INSERT INTO demo_orders(kind, scanner, filled) VALUES('entry', 'a', 2)")
        kalshi_trader.schema(con)
        cols = {r[1] for r in con.execute('PRAGMA table_info(demo_orders)')}
        self.assertTrue({'decision_price', 'split'} <= cols)
        self.assertEqual(con.execute('SELECT decision_price, split, filled FROM demo_orders').fetchone(), (None, None, 2.0))

    def test_an_exit_whose_read_fails_names_the_read_step_and_sends_nothing(self):  # #520
        k = self._exit_ready()
        sent = len(k.orders)

        def failing(path):  # the same text a timed-out order POST gives (Kalshi._call re-raises it as it is)
            if path.endswith('/orderbook'):
                raise TimeoutError('The read operation timed out')
            return public(path)
        out = kalshi_trader.exits(self.con, k, failing, self.now, statuses=OPEN)
        self.assertEqual(len(k.orders), sent)  # no order was sent
        self.assertEqual(out[0]['error'], 'read: The read operation timed out')
        row = self._exit_row()
        self.assertEqual((row['reason'], row['filled'], row['order_id']),
                         ('model value 0.85; error: read: The read operation timed out', 0.0, None))
        self.assertEqual(self._logged(out), ['Kalshi demo: exit failed: read: The read operation timed out'])
        # the market read (the shard) is a read too, and an empty message still names its class
        self.con.execute("DELETE FROM demo_orders WHERE kind='exit'")
        out = kalshi_trader.exits(self.con, k, lambda p: public(p) if p.endswith('/orderbook') else {}, self.now, statuses=OPEN)
        self.assertEqual((out[0]['error'], len(k.orders)), ("read: 'market'", sent))
        self.con.execute("DELETE FROM demo_orders WHERE kind='exit'")
        out = kalshi_trader.exits(self.con, k, lambda p: (_ for _ in ()).throw(ConnectionResetError()), self.now, statuses=OPEN)
        self.assertEqual(out[0]['error'], 'read: ConnectionResetError')

    def test_an_exit_whose_order_call_fails_names_the_order_step(self):  # #520
        k = self._exit_ready()
        k.order = lambda *a, **kw: (_ for _ in ()).throw(TimeoutError('The read operation timed out'))
        out = kalshi_trader.exits(self.con, k, public, self.now, statuses=OPEN)
        self.assertEqual(out[0]['error'], 'order: The read operation timed out')
        row = self._exit_row()
        self.assertEqual((row['reason'], row['filled'], row['order_id'], row['status']),
                         ('model value 0.85; error: order: The read operation timed out', 0.0, None, 'exit not filled'))
        self.assertEqual(self._logged(out), ['Kalshi demo: exit failed: order: The read operation timed out'])
        # an answer that cannot be read is the order step's too: the order may have executed
        self.con.execute("DELETE FROM demo_orders WHERE kind='exit'")
        k.order = lambda *a, **kw: {'order_id': 'o9', 'fill_count': 'n/a'}
        out = kalshi_trader.exits(self.con, k, public, self.now, statuses=OPEN)
        self.assertTrue(out[0]['error'].startswith('order: could not convert'), out[0]['error'])

    def test_account_view_uses_real_positions_with_names_and_marks(self):
        k = FakeDemo()
        k.book_positions = [{'ticker': 'KXBTCD-26SEP2508-T85499.99', 'position_fp': '-10', 'market_exposure_dollars': '3.00',
                             'realized_pnl_dollars': '0', 'fees_paid_dollars': '0.1'}]
        k.fills = lambda n: []
        view = kalshi_trader.account_view(self.con, k, public, prod=public)
        p = view['positions'][0]
        self.assertEqual((p['side'], p['contracts'], p['mark']), ('NO', 10, 0.39))  # NO at 1 - the YES mid 0.61 (#76)
        self.assertAlmostEqual(p['pnl'], 10 * 0.39 - 3.0)
        self.assertEqual(p['name'], 'Bitcoin $85,500 or above at 8am ET, Sep 25')


FLAG = 'review_by 2026-11-10 has passed'


def forecast_signal(i, flags=None, **kw):
    """An ai_forecast signal as scan_forecasts records it, with the review flags the scanner wrote into its meta."""
    meta = {'forecast_id': 'fed-dec-2026-hike25', 'version': 'v1', **({'review_flags': flags} if flags is not None else {})}
    return {**signal(i, scanner='ai_forecast', **kw), 'meta': json.dumps(meta)}


class FlaggedForecast(unittest.TestCase):
    """#2850: an AI forecast stored with ``review_flags``, or a curated one past its ``review_by``, opens no new demo
    entry; the skip names the flag. Unflagged forecasts and the exits of bets already held are unchanged."""

    AI = {'ai_forecast': 'incubating'}
    setUp, tearDown = DemoTrader.setUp, DemoTrader.tearDown

    def test_a_flagged_forecast_opens_no_entry_and_the_skip_names_the_flag(self):
        k = FakeDemo(balance=900.0)
        rows = kalshi_trader.place(self.con, k, [forecast_signal(1, [FLAG])], self.AI, public, self.now)
        self.assertEqual((k.orders, k.transfers), ([], []))  # no order, and no collateral moved for it
        self.assertEqual((rows[0]['status'], rows[0]['contracts'], rows[0]['order_id']), ('skipped', 0, None))
        self.assertEqual(rows[0]['reason'], f'{kalshi_trader.UNDER_REVIEW}: fed-dec-2026-hike25: {FLAG}')
        self.assertFalse(rows[0]['reason'].startswith(kalshi_trader.QUIET_SKIPS))  # it reaches the activity log
        ladder = [(r['name'], r['status']) for r in rows[0]['checks']['ladder']]
        self.assertEqual(ladder[:4], [('switch', 'passed'), ('earn_first', 'passed'), ('forecast_review', 'withheld'),
                                      ('entry_gate', 'n/a')])
        stored = self.con.execute("SELECT status, reason FROM demo_orders WHERE signal_id='sig1'").fetchone()
        self.assertEqual(tuple(stored), ('skipped', rows[0]['reason']))
        self.assertEqual(sum(kalshi_trader._state(self.con, 'last_cycle')['skipped'].values()), 1)
        self.assertEqual(kalshi_trader.place(self.con, k, [forecast_signal(1, [FLAG])], self.AI, public, self.now), [])  # once
        with patch.object(kalshi_names, 'name', return_value='Fed hike in December'):
            self.assertIn('review flags', kalshi_trader.orders_view(self.con)['rules'])

    def test_an_unflagged_forecast_with_the_same_numbers_gets_the_entry_it_gets_today(self):
        k = FakeDemo(balance=900.0)
        rows = kalshi_trader.place(self.con, k, [forecast_signal(1), forecast_signal(2, [])], self.AI, public, self.now)
        per = 0.10 + fee(0.10)
        self.assertEqual([r['contracts'] for r in rows], [int(900 * kalshi_trader.MAX_ORDER // per)] * 2)
        self.assertEqual(len(k.orders), 2)
        self.assertEqual(rows[0]['checks']['ladder'][2], {'name': 'forecast_review', 'status': 'passed',
                                                         'detail': 'no review flag on the forecast, review_by not passed'})
        # the flag is read only on ai_forecast signals: another scanner's meta never holds an entry
        other = {**signal(3), 'meta': json.dumps({'review_flags': [FLAG]})}
        self.assertEqual(kalshi_trader.place(self.con, k, [other], OPEN, public, self.now)[0]['contracts'], rows[0]['contracts'])

    def test_a_bet_already_held_on_a_flagged_forecast_still_exits(self):
        k = FakeDemo(fill=100)
        kalshi_trader.place(self.con, k, [forecast_signal(1, side='yes', price=0.80, model_p=0.95)], self.AI, public, self.now)
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=11))
        ticker = signal(1)['market']
        later = self.now + timedelta(minutes=20)
        # the forecast is now flagged: its next signal is withheld...
        rows = kalshi_trader.place(self.con, k, [forecast_signal(5, [FLAG], side='yes', price=0.80, model_p=0.95)], self.AI, public, later)
        self.assertEqual(rows[0]['status'], 'skipped')
        sent = len(k.orders)
        # ...and the bet it already holds is still valued and sold by its exit rule
        k.book_positions = [{'ticker': ticker, 'position_fp': '5', 'market_exposure_dollars': '4.0'}]
        paper_book.schema(self.con)
        paper_book.set_fair(self.con, ticker, 'ai_forecast', 0.85)  # model now values YES at 85c; demo bid is 90c
        out = kalshi_trader.exits(self.con, k, public, later, statuses=self.AI)
        self.assertEqual((out[0]['contracts'], len(k.orders)), (5, sent + 1))
        self.assertEqual((k.orders[-1]['side'], k.orders[-1]['reduce_only']), ('ask', True))

    def test_the_scanner_writes_the_hold_into_the_signal_meta(self):
        now = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
        market = {'yes_bid_dollars': '0.86', 'yes_ask_dollars': '0.88', 'last_price_dollars': '0.87', 'status': 'active',
                  'close_time': '2026-12-10T19:00:00Z', 'ticker': 'KXFEDDECISION-26DEC-H25'}
        base = {'market': market['ticker'], 'question': 'Fed hikes 25bp in December?', 'probability': 0.25, 'low': 0.2,
                'high': 0.3, 'updated_at': '2026-11-13T13:46:00Z', 'review_by': '2026-11-20'}
        forecasts = [{**base, 'id': 'clean'}, {**base, 'id': 'flagged', 'review_flags': ['thesis says 0.79, stored 0.25']},
                     {**base, 'id': 'overdue', 'review_by': '2026-11-15'},
                     {**base, 'id': 'analyst-KXFEDDECISION-26DEC-H25', 'review_by': '2026-11-14'}]
        from lab.predmarkets import forecast_feed
        paper_book.schema(self.con)
        with patch.object(scanners, '_now', return_value=now), patch.object(scanners, 'load_forecasts', return_value=forecasts), \
                patch.object(scanners, '_get', return_value={'market': market}), \
                patch.object(scanners, 'external_probability', return_value=None), \
                patch.object(forecast_feed, 'curated_signals_ok', return_value=True):
            self.assertEqual(scanners.scan_forecasts(self.con)['signals'], 4)  # still shadow signals, still scored
        metas = {m['forecast_id']: m for m in (json.loads(r[0]) for r in self.con.execute("SELECT meta FROM signals"))}
        self.assertEqual({k: m.get('review_flags') for k, m in metas.items()},
                         {'clean': None, 'flagged': ['thesis says 0.79, stored 0.25'], 'overdue': ['review_by 2026-11-15 has passed'],
                          'analyst-KXFEDDECISION-26DEC-H25': None})  # an analyst forecast's review_by is its post date

    def _scan(self, forecasts, now=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)):
        market = {'yes_bid_dollars': '0.86', 'yes_ask_dollars': '0.88', 'last_price_dollars': '0.87', 'status': 'active',
                  'close_time': '2026-12-10T19:00:00Z', 'ticker': 'KXFEDDECISION-26DEC-H25'}
        from lab.predmarkets import forecast_feed
        paper_book.schema(self.con)
        with patch.object(scanners, '_now', return_value=now), patch.object(scanners, 'load_forecasts', return_value=forecasts), \
                patch.object(scanners, '_get', return_value={'market': market}), \
                patch.object(scanners, 'external_probability', return_value=None), \
                patch.object(forecast_feed, 'curated_signals_ok', return_value=True):
            return scanners.scan_forecasts(self.con)['signals']

    def test_a_hold_cleared_by_a_keep_lets_the_same_version_signal_once_and_scores_once(self):
        # #2854: the held signal used up the version's once-key, so after a keep cleared the flag (review_by, not
        # updated_at) the forecast opened no entry until its next move.
        base = {'id': 'fed', 'market': 'KXFEDDECISION-26DEC-H25', 'question': 'Fed hikes 25bp in December?', 'probability': 0.25,
                'low': 0.2, 'high': 0.3, 'updated_at': '2026-11-13T13:46:00Z', 'review_by': '2026-11-15'}
        self.assertEqual(self._scan([base]), 1)  # overdue: a held shadow signal
        kept = {**base, 'review_by': '2026-11-22'}  # the forecaster's keep: same updated_at and probability
        self.assertEqual(self._scan([kept]), 1)  # the same version, now clean: one signal the trader may place
        self.assertEqual(self._scan([kept]), 0)
        self.assertEqual(self._scan([base]), 0)  # flagged again: a version signalled clean is not signalled held
        metas = [json.loads(r[0]) for r in self.con.execute("SELECT meta FROM signals ORDER BY rowid")]
        self.assertEqual([m.get('review_flags') for m in metas], [['review_by 2026-11-15 has passed'], None])
        self.assertEqual(kalshi_trader.review_hold({'scanner': 'ai_forecast', 'meta': json.dumps(metas[1])}), [])
        self.assertEqual(scanners._build_scorecards(self.con)['ai_forecast']['pending'], 1)  # one signal per version

    def test_a_held_version_that_never_clears_still_scores(self):
        base = {'id': 'fed', 'market': 'KXFEDDECISION-26DEC-H25', 'question': 'Fed hikes 25bp in December?', 'probability': 0.25,
                'low': 0.2, 'high': 0.3, 'updated_at': '2026-11-13T13:46:00Z', 'review_by': '2026-11-15'}
        self.assertEqual((self._scan([base]), self._scan([base])), (1, 0))
        self.assertEqual(scanners._build_scorecards(self.con)['ai_forecast']['pending'], 1)


class Names(unittest.TestCase):
    def test_crypto_range_and_macro_names(self):
        f = kalshi_names.format_name
        self.assertEqual(f({'ticker': 'KXBTC-26SEP2508-B84750', 'title': 'Bitcoin price range on Sep 25, 2026?',
                            'yes_sub_title': '$84,700 to 84,799.99', 'close_time': '2026-09-25T12:00:00Z'}),
                         'Bitcoin between $84,700 and $84,799.99 at 8am ET, Sep 25')
        self.assertEqual(f({'ticker': 'KXPAYROLLS-26SEP-T100000', 'title': 'Will above 100000 jobs be added in September 2026?',
                            'yes_sub_title': 'Above 100,000'}), 'Will above 100000 jobs be added in September 2026?')
        self.assertEqual(f({'ticker': 'KXAAAGASM-26SEP30-4.50', 'title': 'Will average **gas prices** be above $4.50?',
                            'yes_sub_title': 'Above 4.50'}), 'Will average gas prices be above $4.50?')

    def test_name_fetches_a_market_once_and_falls_back_to_the_ticker_offline(self):
        import sqlite3
        con = sqlite3.connect(':memory:')
        market = {'ticker': 'KXBTC-26SEP2508-B84750', 'title': 'Bitcoin price range on Sep 25, 2026?',
                  'yes_sub_title': '$84,700 to 84,799.99', 'close_time': '2026-09-25T12:00:00Z'}
        with patch.object(kalshi_names, 'fetch_market', return_value=market) as fetch:
            for _ in range(2):
                self.assertEqual(kalshi_names.name(con, market['ticker']), 'Bitcoin between $84,700 and $84,799.99 at 8am ET, Sep 25')
        fetch.assert_called_once_with(market['ticker'])  # cached after the first read
        with patch.object(kalshi_names, 'fetch_market', side_effect=OSError('offline')):
            self.assertEqual(kalshi_names.name(con, 'KXOTHER-1'), 'KXOTHER-1')

    def test_fetch_market_reads_the_public_market_endpoint(self):
        """QA: the extracted seam keeps the request the inline code made (URL, User-Agent, timeout, ['market'])."""
        import io
        seen = {}

        def fake_urlopen(request, timeout):
            seen.update(url=request.full_url, agent=request.get_header('User-agent'), timeout=timeout)
            return io.BytesIO(json.dumps({'market': {'ticker': 'KXBTC-1', 'title': 'T'}}).encode())
        with patch.object(kalshi_names.urllib.request, 'urlopen', fake_urlopen):
            self.assertEqual(kalshi_names.fetch_market('KXBTC-1'), {'ticker': 'KXBTC-1', 'title': 'T'})
        self.assertEqual(seen, {'url': f'{kalshi_names.KALSHI}/markets/KXBTC-1', 'agent': 'desk', 'timeout': 15})


if __name__ == '__main__':
    unittest.main()


class IntelAlerts(unittest.TestCase):
    def test_held_name_news_raises_one_alert(self):
        from lab.desk import intel
        from lab.core import activity
        tmp = tempfile.TemporaryDirectory()
        news = {'news': [{'id': 7, 'created_at': '2026-09-25T12:00:00Z', 'headline': 'Acme raises full-year guidance', 'symbols': ['ACME'],
                          'source': 'benzinga', 'url': 'https://x'}]}

        def fake_get(url, headers=None, timeout=20):
            if 'movers' in url:
                return {'gainers': [{'symbol': 'ACME', 'price': 50, 'percent_change': 7.5}], 'losers': []}
            if 'most-actives' in url:
                return {'most_actives': []}
            if 'news' in url:
                return news
            if 'snapshots' in url and 'ACME' in url:  # the held name's move is checked against its own pair (#500)
                return {'ACME': {'latestTrade': {'p': 53.75, 't': '2026-09-25T14:55:00Z'},
                                 'dailyBar': {'t': '2026-09-25T04:00:00Z', 'c': 53.75},
                                 'prevDailyBar': {'t': '2026-09-24T04:00:00Z', 'c': 50.0}}}
            raise AssertionError(url)
        seen = set()
        now = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc)  # Fri 11:00 ET
        with patch.object(intel, '_get', fake_get), patch.object(activity, 'LOG', Path(tmp.name) / 'a.jsonl'), \
                patch.object(intel, 'calendar', return_value=[]), \
                patch.dict('os.environ', {'ALPACA_STRATEGY_KEY': 'k', 'ALPACA_STRATEGY_SECRET': 's'}):
            out = intel.run(['ACME'], now, seen=lambda key: not (key in seen or seen.add(key)))
            again = intel.run(['ACME'], now, seen=lambda key: not (key in seen or seen.add(key)))
            logged = activity.recent(10, {'alert'})
        self.assertEqual({a['kind'] for a in out['alerts']}, {'guidance', 'big move'})
        self.assertEqual(out['news'][0]['importance'], 3)
        self.assertEqual(again['alerts'], [])  # each alert fires once
        self.assertEqual(len(logged), 2)
        tmp.cleanup()


class IntelLiquidity(unittest.TestCase):
    def test_thin_and_penny_movers_are_dropped(self):
        from lab.desk import intel

        def fake_get(url, headers=None, timeout=20):
            if 'movers' in url:
                return {'gainers': [{'symbol': 'THIN', 'price': 12.0, 'percent_change': 11000.0},
                                    {'symbol': 'PENY', 'price': 0.4, 'percent_change': 900.0},
                                    {'symbol': 'NVDA', 'price': 180.0, 'percent_change': 6.0}], 'losers': []}
            if 'most-actives' in url:
                return {'most_actives': []}
            return {'news': []}
        vols = {'THIN': 50_000, 'PENY': 10_000_000, 'NVDA': 150_000_000}  # average shares/day
        with patch.object(intel, '_get', fake_get), patch.object(intel, 'average_volumes', lambda syms, today, key, **k: {s: vols[s] for s in syms if s in vols}), \
                patch.object(intel, 'calendar', return_value=[]), patch.dict('os.environ', {'ALPACA_STRATEGY_KEY': 'k', 'ALPACA_STRATEGY_SECRET': 's', 'MASSIVE_API_KEY': 'm'}):
            out = intel.run([])
        self.assertEqual([g['symbol'] for g in out['gainers']], ['NVDA'])
        self.assertEqual(out['filtered'], {'thin': 1, 'price': 1})
        self.assertAlmostEqual(out['gainers'][0]['avg_dollar_volume'], 180.0 * 150_000_000)


class WithdrawEdges(unittest.TestCase):
    """QA (PR #39): the paths of ``kalshi_trader.withdraw`` the author's tests leave open: contracts filling while the
    cancel lands, cancel errors, rows without an order id, exit and closed rows, other scanners' gates and the stopped
    scanners. withdraw only ever cancels: it must never send an order."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()
        kalshi_trader.schema(self.con)
        self.now = datetime(2026, 9, 25, 11, 0, tzinfo=timezone.utc)
        self.k = RestingDemo()
        self.reads = 0
        listed = self.k.resting_orders

        def counted():
            self.reads += 1
            return listed()
        self.k.resting_orders = counted

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()

    def rest(self, sig, scanner, ticker, oid, cid=None, kind='entry', filled=0, closed=None, contracts=10, exchange=True):
        """A demo_orders row of ours and (``exchange``) its order resting on the demo exchange."""
        self.con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,event,side,contracts,limit_price,shard,order_id,status,"
                         "filled,avg_price,reported,rest_minutes,closed_at) VALUES(?,?,?,?,?,?,'no',?,0.1,0,?,?,?,?,?,10,?)",
                         (kind, sig, kalshi_trader._iso(self.now), scanner, ticker, ticker.rsplit('-', 1)[0], contracts, oid,
                          f'resting, filled {filled}/{contracts}', filled, 0.1 if filled else None, filled, closed))
        if oid and exchange:
            self.k.status[oid] = {'status': 'resting', 'fill_count_fp': str(filled)}
            self.k.cids[oid], self.k.tickers[oid] = cid or f'lab-{sig}', ticker
        self.con.commit()

    def row(self, sig):
        return self.con.execute('SELECT * FROM demo_orders WHERE signal_id=?', (sig,)).fetchone()

    def test_contracts_that_fill_while_the_cancel_lands_are_recorded_and_reported_once(self):
        self.rest('c1', 'crypto_fair', 'KXBTCD-26SEP2512-T86499.99', 'o1', filled=2)
        cancel = self.k.cancel

        def cancel_after_fill(oid, shard, ticker):  # 3 more contracts fill between the resting read and the cancel
            self.k.status[oid].update(fill_count_fp='5', taker_fill_cost_dollars='0.40', maker_fill_cost_dollars='0.10')
            cancel(oid, shard, ticker)
        self.k.cancel = cancel_after_fill
        out = kalshi_trader.withdraw(self.con, self.k, {}, self.now)
        self.assertEqual([(w['order_id'], w['filled']) for w in out], [('o1', 5.0)])
        r = self.row('c1')
        self.assertEqual((r['filled'], r['avg_price'], r['closed_at']), (5.0, 0.1, kalshi_trader._iso(self.now)))
        self.assertTrue(r['status'].endswith('filled 5/10'), r['status'])
        self.assertEqual(self.k.orders, [])  # a cancel only: no order sent, the 5 contracts stay and settle
        fills = kalshi_trader.manage(self.con, self.k, self.now)
        self.assertEqual([(f['ticker'], f['filled']) for f in fills], [('KXBTCD-26SEP2512-T86499.99', 3.0)])  # the new 3, once
        self.assertEqual(kalshi_trader.manage(self.con, self.k, self.now), [])
        self.assertEqual(self.k.cancelled, ['o1'])  # manage does not touch the closed row again

    def test_a_failed_reread_after_the_cancel_keeps_the_row_open_until_the_final_count_is_read(self):
        # #41: the row used to close with the count read before the cancel, so contracts that filled while the cancel
        # landed were never recorded (and the bot's own net, which exits() sells at most, stayed short).
        self.rest('c1', 'crypto_fair', 'KXBTCD-26SEP2512-T86499.99', 'o1', filled=2)
        get = self.k.get_order
        self.k.get_order = lambda oid: (_ for _ in ()).throw(OSError('502')) if oid in self.k.cancelled else get(oid)
        cancel = self.k.cancel

        def cancel_after_fill(oid, shard, ticker):  # 3 more contracts fill while the cancel lands
            self.k.status[oid].update(fill_count_fp='5', taker_fill_cost_dollars='0.50')
            cancel(oid, shard, ticker)
        self.k.cancel = cancel_after_fill
        out = kalshi_trader.withdraw(self.con, self.k, {}, self.now)
        self.assertEqual([(w['order_id'], w['filled']) for w in out], [('o1', 2.0)])
        r = self.row('c1')
        self.assertEqual((r['filled'], r['avg_price']), (2.0, 0.1))  # what is known so far is kept
        self.assertIsNone(r['closed_at'])  # not closed on a count it could not confirm
        self.assertIn('final count not read yet', r['status'])
        self.assertEqual(kalshi_trader.withdraw(self.con, self.k, {}, self.now), [])  # not resting: no second cancel
        self.k.get_order = get  # the next pass reads the order again
        fills = kalshi_trader.manage(self.con, self.k, self.now + timedelta(minutes=1))
        r = self.row('c1')
        self.assertEqual((r['filled'], r['status']), (5.0, 'filled 5/10'))
        self.assertIsNotNone(r['closed_at'])
        self.assertEqual([(f['ticker'], f['filled']) for f in fills], [('KXBTCD-26SEP2512-T86499.99', 3.0)])  # the 3, once
        self.assertEqual(self.k.cancelled, ['o1'])

    def test_manage_keeps_a_cancelled_row_open_when_the_reread_fails(self):
        k = FakeDemo(fill=0)
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, self.now)
        get = k.get_order
        k.get_order = lambda oid: (_ for _ in ()).throw(OSError('502')) if oid in k.cancelled else get(oid)
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=4))  # due: cancelled, then the re-read fails
        row = self.con.execute("SELECT * FROM demo_orders WHERE kind='entry'").fetchone()
        self.assertEqual(k.cancelled, ['o1'])
        self.assertIsNone(row['closed_at'])
        k.status['o1']['fill_count_fp'] = '4'  # 4 filled while the cancel landed
        k.get_order = get
        kalshi_trader.manage(self.con, k, self.now + timedelta(minutes=5))
        row = self.con.execute("SELECT * FROM demo_orders WHERE kind='entry'").fetchone()
        self.assertEqual((row['filled'], row['status']), (4.0, f"filled 4/{row['contracts']}"))
        self.assertIsNotNone(row['closed_at'])
        self.assertEqual(k.cancelled, ['o1'])  # cancelled once

    def test_a_failed_cancel_leaves_the_row_open_logs_an_error_and_is_retried(self):
        from lab.core import activity
        self.rest('c1', 'crypto_fair', 'KXBTCD-26SEP2512-T86499.99', 'o1')
        cancel = self.k.cancel
        self.k.cancel = lambda *a: (_ for _ in ()).throw(OSError('409 conflict'))
        out = kalshi_trader.withdraw(self.con, self.k, {}, self.now)
        self.assertEqual((out[0]['order_id'], out[0]['error']), ('o1', '409 conflict'))
        r = self.row('c1')
        self.assertIsNone(r['closed_at'])
        self.assertTrue(r['status'].startswith('cancel failed: 409 conflict'), r['status'])
        self.assertEqual(self.k.orders, [])
        with patch.object(activity, 'LOG', Path(self.tmp.name) / 'activity.jsonl'), patch.dict(kalshi_trader._LOGGED, clear=True):
            kalshi_trader.log([], [], [], self.con, now_ts=1e9, withdrawn=out)
            logged = activity.recent(10)
        self.assertEqual([(e['kind'], e['message']) for e in logged if 'cancel' in e['message']],
                         [('error', 'Kalshi demo: cancel of a withdrawn order failed: 409 conflict')])
        self.assertFalse(any('cancelled 1 resting' in e['message'] for e in logged))  # a failure is not reported as done
        self.k.cancel = cancel  # next cycle: the cancel goes through
        out = kalshi_trader.withdraw(self.con, self.k, {}, self.now + timedelta(minutes=1))
        self.assertEqual([w['order_id'] for w in out], ['o1'])
        self.assertIsNotNone(self.row('c1')['closed_at'])

    def test_rows_without_an_order_id_exit_rows_and_closed_rows_are_left_alone(self):
        self.rest('n1', 'crypto_fair', 'KXBTCD-26SEP2512-T86499.99', None)  # never reached the exchange (error / skipped)
        self.rest('x1', 'crypto_fair', 'KXBTCD-26SEP2512-T87499.99', 'x1', kind='exit')  # a reduce-only exit sale
        self.rest('d1', 'crypto_fair', 'KXBTCD-26SEP2512-T88499.99', 'd1', closed=kalshi_trader._iso(self.now))
        self.assertEqual(kalshi_trader.withdraw(self.con, self.k, {}, self.now), [])
        self.assertEqual((self.k.cancelled, self.k.orders), ([], []))
        self.assertEqual(self.reads, 0)  # nothing to withdraw: the exchange is not even read
        self.assertEqual(self.row('n1')['status'], 'resting, filled 0/10')

    def test_an_order_of_ours_no_longer_resting_is_left_to_manage(self):
        self.rest('c1', 'crypto_fair', 'KXBTCD-26SEP2512-T86499.99', 'o1')
        self.k.status['o1'].update(status='executed', fill_count_fp='10')  # filled completely before this cycle
        self.assertEqual(kalshi_trader.withdraw(self.con, self.k, {}, self.now), [])
        self.assertEqual(self.k.cancelled, [])
        self.assertEqual(self.reads, 1)
        kalshi_trader.manage(self.con, self.k, self.now)
        self.assertEqual((self.row('c1')['filled'], self.row('c1')['status']), (10.0, 'filled 10/10'))

    def test_other_scanners_follow_their_own_gate(self):
        rows = (('a1', 'ai_forecast', 'KXFED-26OCT-T4.25'), ('v1', 'cross_venue', 'KXCPI-26OCT-T0.3'),
                ('e1', 'event_consensus', 'KXNFLGAME-26SEP28-KC'), ('w1', 'weather_fair', 'KXHIGHNY-26SEP26-B75.5'),
                ('c1', 'crypto_fair', 'KXBTCD-26SEP2512-T86499.99'), ('u1', 'range_arb', 'KXRANGE-26SEP26-B1'))
        for sig, scanner, ticker in rows:
            self.rest(sig, scanner, ticker, f'o-{sig}')
        gate = {'ai_forecast': 'failing', 'cross_venue': 'incubating', 'event_consensus': 'promising',
                'weather_fair': 'promising', 'crypto_fair': 'incubating'}
        out = kalshi_trader.withdraw(self.con, self.k, gate, self.now)
        # a failing ai_forecast, the stopped scanners (weather_fair even when promising, 2026-11-22) and a scanner that may
        # not trade at all are withdrawn; an incubating cross_venue and a promising earn-first event_consensus keep theirs.
        self.assertEqual(sorted(w['scanner'] for w in out), ['ai_forecast', 'crypto_fair', 'range_arb', 'weather_fair'])
        self.assertEqual(sorted(self.k.cancelled), ['o-a1', 'o-c1', 'o-u1', 'o-w1'])
        self.assertIsNone(self.row('v1')['closed_at'])
        self.assertIsNone(self.row('e1')['closed_at'])
        self.assertIn('ai_forecast may not trade now (failing)', self.row('a1')['status'])
        self.assertIn('range_arb may not trade now (no record)', self.row('u1')['status'])
        self.assertEqual(self.k.orders, [])

    def test_asset_fair_resting_entries_are_withdrawn_now_that_it_has_stopped(self):
        # asset_fair stopped on 2026-11-22 (earn-first since 2026-09-26). Its resting WTI/gold entries of ours are cancelled at
        # the next cycle (nothing is sent; what filled stays and settles); the AI forecasts' resting entry is left alone.
        self.rest('wti', 'asset_fair', 'KXWTI-26SEP26-T70.99', 'o-wti', filled=3)
        self.rest('gold', 'asset_fair', 'KXGOLDW-26OCT02-T3800', 'o-gold')
        self.rest('ai', 'ai_forecast', 'KXFED-26OCT-T4.25', 'o-ai')
        # the forward record as of 2026-09-26: 10 events, -7.6c/contract, t -2.57 (incubating: fewer than 50 events)
        gate = scanners.gates({'asset_fair': {'status': 'incubating', 'by_series': {'KXWTI': {'status': 'incubating', 'events': 6},
                                                                                     'KXGOLDW': {'status': 'incubating', 'events': 4}}},
                               'ai_forecast': {'status': 'incubating'}})
        self.assertEqual({gate['asset_fair:KXWTI'], gate['asset_fair:KXGOLDW']}, {'incubating'})  # no series gate is failing
        out = kalshi_trader.withdraw(self.con, self.k, gate, self.now)
        self.assertEqual(sorted(self.k.cancelled), ['o-gold', 'o-wti'])
        self.assertEqual(sorted((w['ticker'], w['filled']) for w in out), [('KXGOLDW-26OCT02-T3800', 0.0), ('KXWTI-26SEP26-T70.99', 3.0)])
        self.assertTrue(self.row('wti')['status'].startswith('cancelled: asset_fair may not trade now (incubating), filled 3/10'),
                        self.row('wti')['status'])
        self.assertIsNone(self.row('ai')['closed_at'])
        self.assertEqual(self.k.orders, [])  # a cancel only: the 3 filled WTI contracts stay and settle
        self.assertEqual(kalshi_trader.withdraw(self.con, self.k, gate, self.now), [])  # once

    def test_a_stopped_scanner_is_withdrawn_even_under_a_promising_card(self):
        # Before 2026-11-22 a promising asset_fair series kept its entry resting; asset_fair has stopped, so none rests.
        self.rest('gold', 'asset_fair', 'KXGOLDW-26OCT02-T3800', 'o-gold')
        gate = scanners.gates({'asset_fair': {'status': 'promising', 'by_series': {'KXGOLDW': {'status': 'promising', 'events': 60}}}})
        out = kalshi_trader.withdraw(self.con, self.k, gate, self.now)
        self.assertEqual((self.k.cancelled, [w['ticker'] for w in out]), (['o-gold'], ['KXGOLDW-26OCT02-T3800']))
        self.assertEqual(self.k.orders, [])  # a cancel only, no new order


class EntryReceipt(DemoTrader):
    """Every entry row carries ``checks`` (``kalshi_trader.order_checks``): the controls it cleared in KALSHI_LADDER
    order, the rung that skipped it, and ``n/a: not reached`` after that. Display and audit only."""

    @staticmethod
    def ladder(row):
        return [(r['name'], r['status']) for r in row['checks']['ladder']]

    def test_a_sent_entry_passes_every_rung(self):
        rows = kalshi_trader.place(self.con, FakeDemo(balance=900.0), [signal(1)], OPEN, public, self.now)
        c = rows[0]['checks']
        self.assertEqual([r['name'] for r in c['ladder']], list(kalshi_trader.KALSHI_LADDER))
        self.assertEqual((c['passed'], c['of']), (10, 10))
        self.assertEqual([r['detail'] for r in c['ladder']][:4],
                         ['KALSHI_DEMO_TRADING on (the cycle places only while it is)', 'event_consensus is promising on its own scorecard',
                          'not an AI forecast', 'demo reads agree and every bet is accounted for'])
        self.assertEqual([r['detail'] for r in c['ladder']][4:],
                         ['took the demo ask 0.10; edge 19.4c after fee',
                          '19.4c after the taker fee; quarter-Kelly wants $18, at most 2% of the account',
                          '$0 of $450 at risk', '$0 of $54 on KXBTCD-26SEP2508',
                          "169 within the demo book's depth of 1000", 'shard 2 holds $450.00'])
        stored = self.con.execute("SELECT checks FROM demo_orders WHERE signal_id='sig1'").fetchone()[0]
        self.assertEqual(json.loads(stored), c)  # JSON in the table, a dict on the served row
        self.assertEqual(kalshi_trader.orders_view(self.con)['orders'][0]['checks'], c)

    def test_a_skipped_entry_names_its_rung_and_the_rest_is_not_reached(self):
        empty = lambda path: {'orderbook_fp': {'yes_dollars': [], 'no_dollars': []}} if path.endswith('/orderbook') else public(path)
        rows = kalshi_trader.place(self.con, FakeDemo(balance=900.0), [signal(1)], OPEN, empty, self.now)
        self.assertEqual(self.ladder(rows[0]), [('switch', 'passed'), ('earn_first', 'passed'), ('forecast_review', 'passed'),
                                                ('entry_gate', 'passed'),                                                 ('demo_bid', 'withheld'), ('edge', 'n/a'), ('risk_limit', 'n/a'),
                                                ('event_limit', 'n/a'), ('depth', 'n/a'), ('collateral', 'n/a')])
        self.assertEqual((rows[0]['checks']['passed'], rows[0]['checks']['of']), (4, 5))
        self.assertEqual(rows[0]['checks']['ladder'][4]['detail'], rows[0]['reason'])
        self.assertEqual([r['detail'] for r in rows[0]['checks']['ladder']][5:], ['not reached'] * 5)
        # no edge at any price is decided before the book is read: the demo bid rung was not evaluated
        rows = kalshi_trader.place(self.con, FakeDemo(balance=900.0), [signal(9, model_p=0.99)], OPEN, empty, self.now)
        self.assertEqual(self.ladder(rows[0])[4:7], [('demo_bid', 'n/a'), ('edge', 'withheld'), ('risk_limit', 'n/a')])
        self.assertEqual([r['detail'] for r in rows[0]['checks']['ladder']][4:7],
                         ['not evaluated', 'no edge after the taker fee at any price', 'not reached'])
        self.assertEqual((rows[0]['checks']['passed'], rows[0]['checks']['of']), (4, 5))
        # the entry gate, blocked: nothing past it is reached
        gate = {'blocked': True, 'reason': kalshi_trader.READS_DISAGREED, 'cause': 'reads'}
        with patch.object(kalshi_trader, 'entry_gate', return_value=gate):
            rows = kalshi_trader.place(self.con, FakeDemo(balance=900.0), [signal(2)], OPEN, public, self.now)
        self.assertEqual(self.ladder(rows[0])[:5], [('switch', 'passed'), ('earn_first', 'passed'), ('forecast_review', 'passed'),
                                                    ('entry_gate', 'withheld'), ('demo_bid', 'n/a')])
        self.assertEqual((rows[0]['checks']['passed'], rows[0]['checks']['of']), (3, 4))
        # the risk limit: no room left for one contract
        with patch.object(kalshi_trader, 'MAX_OPEN', 0.0001):
            rows = kalshi_trader.place(self.con, FakeDemo(balance=900.0), [signal(4)], OPEN, public, self.now)
        self.assertEqual(self.ladder(rows[0])[4:8], [('demo_bid', 'passed'), ('edge', 'passed'), ('risk_limit', 'withheld'), ('event_limit', 'n/a')])
        self.assertTrue(rows[0]['checks']['ladder'][6]['detail'].startswith('risk limit reached'))
        # a failed market read: the demo bid rung is unchecked, the row is an error
        def broken(path):
            raise RuntimeError('demo api down')
        rows = kalshi_trader.place(self.con, FakeDemo(balance=900.0), [signal(5)], OPEN, broken, self.now)
        self.assertEqual((rows[0]['status'], self.ladder(rows[0])[4]), ('error', ('demo_bid', 'unchecked')))
        self.assertEqual((rows[0]['checks']['passed'], rows[0]['checks']['of']), (4, 5))
        # unconfirmed collateral after the transfer round: the limits were never sized, the collateral rung held it
        unconfirmed = {'shards': {0: 900.0, 2: 0.0}, 'collateral_unconfirmed': True, 'ran': True}
        with patch.object(kalshi_trader, 'rebalance_shards', return_value=unconfirmed):
            rows = kalshi_trader.place(self.con, FakeDemo(balance=900.0), [signal(6)], OPEN, public, self.now)
        self.assertEqual(self.ladder(rows[0])[5:], [('edge', 'passed'), ('risk_limit', 'n/a'), ('event_limit', 'n/a'),
                                                    ('depth', 'n/a'), ('collateral', 'withheld')])
        self.assertEqual([r['detail'] for r in rows[0]['checks']['ladder']][6:9], ['not evaluated'] * 3)
        self.assertEqual((rows[0]['checks']['passed'], rows[0]['checks']['of'], rows[0]['checks']['ladder'][9]['detail']),
                         (6, 7, rows[0]['reason']))

    def test_older_rows_serve_no_receipt_and_a_broken_receipt_never_raises(self):
        kalshi_trader.schema(self.con)
        self.con.execute("INSERT INTO demo_orders(kind, signal_id, at, ticker, status) VALUES('entry', 'old', '2026-09-01T00:00:00+00:00', 'X', 'skipped')")
        with patch.object(kalshi_names, 'name', return_value='X'):
            self.assertIsNone(kalshi_trader.orders_view(self.con)['orders'][0]['checks'])
        self.assertEqual(kalshi_trader._loads('not json'), None)
        c = kalshi_trader.order_checks({'switch': 'on'}, 'earn_first', 'shadow only')
        self.assertEqual((c['passed'], c['of'], c['ladder'][1]['status'], c['ladder'][2]['detail']), (1, 2, 'withheld', 'not reached'))
        gap = kalshi_trader.order_checks({'switch': 'on', 'entry_gate': 'ok'}, 'edge', 'too small')
        self.assertEqual([(r['status'], r['detail']) for r in gap['ladder']][1:6],
                         [('n/a', 'not evaluated'), ('n/a', 'not evaluated'), ('passed', 'ok'), ('n/a', 'not evaluated'),
                          ('withheld', 'too small')])
        self.assertEqual((gap['passed'], gap['of']), (2, 3))
        with patch.object(kalshi_trader, 'KALSHI_LADDER', None), self.assertLogs('lab.predmarkets.kalshi_trader', 'ERROR'):
            broken = kalshi_trader.order_checks({})
        self.assertEqual(broken['ladder'][0]['name'], 'receipt')
