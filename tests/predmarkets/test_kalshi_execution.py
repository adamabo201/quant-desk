"""Kalshi demo execution fixes (2026-09-25 production log: 94 of 238 entries skipped at the risk limit, 18 shard
transfer errors, 5xx bursts on orders and reads, ~5% of orders filled): client retries and lost-response
recovery, proactive shard rebalancing, budget freeing and edge priority, pricing toward the touch, depth caps,
log throttling and per-cycle counters."""
import io
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.predmarkets import kalshi_account, kalshi_names, kalshi_perps, kalshi_trader
from lab.scanners import engine as scanners
from lab.core import activity
from lab.predmarkets.kalshi_account import Kalshi, KalshiError, fee
from tests.predmarkets.test_kalshi_trader import OPEN, FakeDemo, public, signal

NOW = datetime(2026, 9, 25, 11, 0, tzinfo=timezone.utc)


def client(script):
    """A demo client whose single requests follow ``script`` (a function of method, path, body)."""
    with patch.dict('os.environ', {'KALSHI_DEMO_CREDENTIALS_JSON': ''}):
        k = Kalshi('demo')
    k.sent = []

    def send(method, path, body=None, timeout=20):
        k.sent.append((method, path.split('?')[0]))
        return script(method, path, body)
    k._send = send
    return k


def http(code):
    return KalshiError(f'kalshi demo X /x -> {code}: {{"code":"service_unavailable"}}', code)


class ClientRetries(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self.p = patch.object(kalshi_account, '_sleep', self.sleeps.append)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_reads_retry_5xx_with_backoff_then_succeed(self):
        replies = iter([http(500), http(503), {'orders': []}])

        def script(method, path, body):
            r = next(replies)
            if isinstance(r, Exception):
                raise r
            return r
        k = client(script)
        self.assertEqual(k.get('/portfolio/orders'), {'orders': []})
        self.assertEqual((len(k.sent), k.retries, len(self.sleeps)), (3, 2, 2))
        self.assertTrue(0.25 <= self.sleeps[0] <= 0.5 and 0.5 <= self.sleeps[1] <= 1.0)  # jittered, doubling

    def test_only_429_and_500_502_503_504_are_retried(self):
        for code in (400, 404, 409):
            k = client(lambda m, p, b, code=code: (_ for _ in ()).throw(http(code)))
            with self.assertRaises(KalshiError):
                k.get('/portfolio/balance')
            self.assertEqual(len(k.sent), 1, code)
        k = client(lambda m, p, b: (_ for _ in ()).throw(http(429)))
        with self.assertRaises(KalshiError):
            k.get('/portfolio/balance')
        self.assertEqual(len(k.sent), kalshi_account.RETRY_ATTEMPTS)

    def test_an_order_rate_limited_with_429_is_looked_up_then_sent_again_after_a_second(self):
        # Production 2026-09-25 19:01: two orders of an 18-order burst on shard 2 got 429 and were recorded as errors.
        posts = []

        def script(method, path, body):
            if method == 'POST':
                posts.append(body['client_order_id'])
                if len(posts) == 1:
                    raise KalshiError('kalshi demo POST /portfolio/events/orders -> 429: '
                                      '{"error":{"code":"too_many_requests","message":"too many requests"}}', 429)
                return {'order_id': 'o1', 'fill_count': '0'}
            return {'orders': []}  # the lookup: the rate-limited order did not land
        k = client(script)
        self.assertEqual(k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')['order_id'], 'o1')
        self.assertEqual(posts, ['lab-sig1', 'lab-sig1'])
        self.assertIn(('GET', '/portfolio/orders'), k.sent)  # looked up before the re-send
        self.assertGreaterEqual(self.sleeps[0], kalshi_account.RATE_LIMIT_WAIT)

    def test_a_429_is_not_retried_for_transfers(self):
        k = client(lambda m, p, b: (_ for _ in ()).throw(http(429)))
        with self.assertRaises(KalshiError):
            k.transfer(10, 0, 2)
        self.assertEqual(len(k.sent), 1)

    def test_an_http_error_keeps_kalshis_code_and_message(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        with patch.dict('os.environ', {'KALSHI_DEMO_CREDENTIALS_JSON': ''}):
            k = Kalshi('demo')
        k.key_id, k._key = 'kid', rsa.generate_private_key(public_exponent=65537, key_size=2048)
        body = (b'{"error":{"code":"insufficient_balance","message":"insufficient balance on exchange shard 0",'
                b'"details":"' + b'x' * 400 + b'"}}')  # longer than the 300 bytes kept

        def urlopen(req, timeout=20):
            raise urllib.error.HTTPError(req.full_url, 400, 'Bad Request', {}, io.BytesIO(body))
        with patch.object(kalshi_account.urllib.request, 'urlopen', urlopen):
            with self.assertRaises(KalshiError) as caught:
                k.transfer(400.97, 0, 2)
        e = caught.exception
        self.assertEqual((e.status, e.code, e.reason), (400, 'insufficient_balance', 'insufficient balance on exchange shard 0'))
        self.assertEqual(e.brief(), '400 insufficient_balance: insufficient balance on exchange shard 0')
        self.assertIn('-> 400:', str(e))  # the full text is unchanged
        self.assertEqual(KalshiError('HTTP Error 500', 500).brief(), 'HTTP Error 500')  # no body code: the text as is

    def test_retries_are_bounded_per_call_and_per_client(self):
        k = client(lambda m, p, b: (_ for _ in ()).throw(http(503)))
        with self.assertRaises(KalshiError):
            k.get('/margin/positions')
        self.assertEqual(len(k.sent), kalshi_account.RETRY_ATTEMPTS)
        k.slept = kalshi_account.RETRY_CLIENT_SECONDS  # this cycle's backoff budget is spent: fail fast
        k.sent.clear()
        with self.assertRaises(KalshiError):
            k.get('/margin/positions')
        self.assertEqual(len(k.sent), 1)

    def test_an_order_accepted_behind_a_504_is_found_by_client_id_not_sent_twice(self):
        def script(method, path, body):
            if method == 'POST':
                script.cid = body['client_order_id']
                raise http(504)  # DeadlineExceeded, but the exchange took the order
            return {'orders': [{'order_id': 'o9', 'client_order_id': script.cid, 'fill_count_fp': '4.00', 'status': 'resting'}]}
        k = client(script)
        o = k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')
        self.assertEqual((o['order_id'], o['fill_count'], o['recovered']), ('o9', '4.00', True))
        self.assertEqual([m for m, _ in k.sent].count('POST'), 1)
        self.assertEqual(k.recovered, 1)

    def test_an_order_not_found_after_a_503_is_sent_again_with_the_same_client_id(self):
        posts = []

        def script(method, path, body):
            if method == 'POST':
                posts.append(body['client_order_id'])
                if len(posts) == 1:
                    raise http(503)
                return {'order_id': 'o1', 'fill_count': '0'}
            return {'orders': []}
        k = client(script)
        self.assertEqual(k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')['order_id'], 'o1')
        self.assertEqual(posts, ['lab-sig1', 'lab-sig1'])

    def test_a_duplicate_rejection_on_the_retry_adopts_the_first_order(self):
        state = {'posts': 0, 'visible': False}

        def script(method, path, body):
            if method == 'POST':
                state['posts'] += 1
                if state['posts'] == 1:
                    raise http(503)
                state['visible'] = True  # the first attempt had landed after all
                raise KalshiError('kalshi demo POST /portfolio/events/orders -> 409: order_already_exists', 409)
            return {'orders': [{'order_id': 'o1', 'client_order_id': 'lab-sig1', 'fill_count_fp': '0'}] if state['visible'] else []}
        k = client(script)
        self.assertEqual(k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')['order_id'], 'o1')

    def test_a_timed_out_order_is_looked_up_and_not_resent(self):
        def script(method, path, body):
            if method == 'POST':
                raise TimeoutError('timed out')
            return {'orders': [{'order_id': 'o3', 'client_order_id': 'lab-sig1', 'fill_count_fp': '10.00'}]}
        k = client(script)
        self.assertEqual(k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')['fill_count'], '10.00')
        lost = client(lambda m, p, b: (_ for _ in ()).throw(TimeoutError('timed out')) if m == 'POST' else {'orders': []})
        with self.assertRaises(TimeoutError):
            lost.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')
        self.assertEqual([m for m, _ in lost.sent].count('POST'), 1)

    def test_transfers_and_cancels_are_sent_once(self):
        k = client(lambda m, p, b: (_ for _ in ()).throw(http(503)))
        with self.assertRaises(KalshiError):
            k.transfer(10, 0, 2)
        with self.assertRaises(KalshiError):
            k.cancel('o1', 2, 'KXBTCD-X-T1')
        self.assertEqual(len(k.sent), 2)

    def test_public_reads_retry_5xx(self):
        calls = []

        def urlopen(url, timeout=20):
            calls.append(url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(url, 502, 'Bad Gateway', {}, io.BytesIO(b''))
            return io.BytesIO(b'{"market": {"ticker": "X"}}')
        with patch.object(kalshi_account.urllib.request, 'urlopen', urlopen):
            self.assertEqual(kalshi_account.public('/markets/X'), {'market': {'ticker': 'X'}})
        self.assertEqual(len(calls), 2)

    def test_perps_quote_is_recovered_by_client_id(self):
        with patch.dict('os.environ', {'KALSHI_DEMO_CREDENTIALS_JSON': ''}):
            perps = kalshi_perps.Perps()
        seen = {}

        def send(method, path, body=None, timeout=20):
            if method == 'POST':
                seen['cid'] = body['client_order_id']
                raise http(503)
            return {'orders': [{'order_id': 'h1', 'client_order_id': seen['cid']}]}
        perps.k._send = send
        self.assertEqual(perps.order('KXBTCPERP1', 'bid', 8.5, 3)['order_id'], 'h1')


class RequestCounts(unittest.TestCase):
    """#2261: each signed request is timed into lab.venues.stats as ``kalshi`` (demo); a recorder that raises never
    changes a request's result, its retries or its error, GET or POST."""

    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric import rsa

        from lab.venues import stats as venue_stats
        self.vs = venue_stats
        for p in (patch.dict(venue_stats.SAMPLES, clear=True), patch.dict(venue_stats.BASIS, clear=True),
                  patch.object(kalshi_account, '_sleep', lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        with patch.dict('os.environ', {'KALSHI_DEMO_CREDENTIALS_JSON': ''}):
            self.k = Kalshi('demo')
        self.k.key_id, self.k._key = 'kid', rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def wire(self, replies):
        calls = []

        def urlopen(req, timeout=20):
            calls.append(req.get_method())
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return io.BytesIO(json.dumps(reply).encode())
        return calls, patch.object(kalshi_account.urllib.request, 'urlopen', urlopen)

    def test_each_request_is_counted_and_a_timeout_is_a_timeout(self):
        calls, wire = self.wire([urllib.error.URLError('timed out'), {'balance': 100}])
        with wire, self.assertRaises(urllib.error.URLError):
            self.k.get('/portfolio/balance')  # a URLError is not retried: raised as it was
        with wire:
            self.assertEqual(self.k.get('/portfolio/balance'), {'balance': 100})
        row = self.vs.snapshot()['kalshi']
        self.assertEqual((row['requests_1h'], row['errors_1h'], row['timeouts_1h'], row['basis']), (2, 1, 1, 'request'))

    def test_a_raising_recorder_never_changes_a_request(self):
        def body():
            return io.BytesIO(b'{"error":{"code":"service_unavailable"}}')
        with patch.object(self.vs, 'note', side_effect=RuntimeError('recorder broke')):
            calls, wire = self.wire([urllib.error.HTTPError('u', 503, 'x', {}, body()), {'orders': []}])
            with wire:
                self.assertEqual(self.k.get('/portfolio/orders'), {'orders': []})
            self.assertEqual(calls, ['GET', 'GET'])  # the 503 was retried once, as without the recorder
            calls, wire = self.wire([urllib.error.HTTPError('u', 400, 'x', {}, body())])
            with wire, self.assertRaises(KalshiError) as caught:
                self.k.transfer(10, 0, 2)
            self.assertEqual((calls, caught.exception.status), (['POST'], 400))  # a POST: sent once, its error intact


class Pricing(unittest.TestCase):
    def test_max_limit_keeps_a_cent_of_edge_after_the_exact_taker_fee(self):
        # P(side) = 0.30: 0.27 + fee 0.0138 = 0.2838 <= 0.29, but 0.28 + fee 0.0142 = 0.2942 > 0.29.
        self.assertEqual(kalshi_trader.max_limit(0.30), 0.27)
        self.assertEqual(fee(0.28), 0.0142)
        self.assertIsNone(kalshi_trader.max_limit(0.015))

    def test_takes_the_ask_when_still_positive_after_fee(self):
        book = {'yes_dollars': [['0.7900', '40']], 'no_dollars': [['0.1500', '25']]}  # NO ask 0.21 (40), NO bid 0.15 (25)
        q = kalshi_trader.entry_price(0.30, book, 'no', 0.13)
        self.assertEqual(q['price'], 0.21)  # within the 0.27 limit, so it pays more than the 0.13 signal price and fills
        self.assertEqual(q['cap'], 40 + max(kalshi_trader.DEPTH_FLOOR, 40))
        self.assertAlmostEqual(q['edge'], 0.30 - 0.21 - fee(0.21))
        self.assertIn('took the demo ask', q['how'])

    def test_otherwise_bids_a_cent_over_the_best_bid_never_above_the_limit(self):
        book = {'yes_dollars': [['0.6000', '50']], 'no_dollars': [['0.2000', '30']]}  # NO ask 0.40 (too dear), NO bid 0.20
        q = kalshi_trader.entry_price(0.30, book, 'no', 0.13)
        self.assertEqual(q['price'], 0.21)
        self.assertEqual(q['cap'], max(kalshi_trader.DEPTH_FLOOR, 50))  # nothing takeable: rest at most the touch size
        high = {'yes_dollars': [['0.6000', '50']], 'no_dollars': [['0.2700', '30']]}
        self.assertEqual(kalshi_trader.entry_price(0.30, high, 'no', 0.13)['price'], 0.27)  # capped at the +EV limit
        self.assertEqual(kalshi_trader.entry_price(0.30, {}, 'no', 0.13)['price'], 0.13)  # empty book: the signal's price

    def test_yes_side_reads_the_other_leg(self):
        book = {'yes_dollars': [['0.4000', '12']], 'no_dollars': [['0.5500', '8']]}  # YES bid 0.40, YES ask 0.45
        q = kalshi_trader.entry_price(0.60, book, 'yes', 0.44)
        self.assertEqual(q['price'], 0.45)
        self.assertEqual(q['cap'], 8 + max(kalshi_trader.DEPTH_FLOOR, 12))


class TradeHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite'),
                        patch.object(activity, 'LOG', Path(self.tmp.name) / 'a.jsonl'),
                        patch.object(kalshi_names, 'fetch_market', side_effect=OSError('offline in tests'))]  # names fall back to tickers
        for p in self.patches:
            p.start()
        self.con = scanners._db()
        kalshi_trader._LOGGED.clear()

    def tearDown(self):
        self.con.close()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


class Resting(FakeDemo):
    """The fake demo account with its resting orders visible (they count in the budget)."""

    def resting_orders(self):
        out = []
        for i, o in enumerate(self.orders, 1):
            st = self.status.get(f'o{i}')
            if st and st['status'] == 'resting':
                no = o['side'] == 'ask'
                out.append({'order_id': f'o{i}', 'ticker': o['ticker'], 'side': 'no' if no else 'yes',
                            'no_price_dollars': str(round(1 - o['price'], 4)), 'yes_price_dollars': str(o['price']),
                            'remaining_count_fp': str(o['count'] - float(st['fill_count_fp']))})
        return out


def deep(path):
    """The fixture market with a deep book (NO offered at 0.10 in size)."""
    if path.endswith('/orderbook'):
        return {'orderbook_fp': {'yes_dollars': [['0.9000', '100000']], 'no_dollars': []}}
    return public(path)


class Budget(TradeHarness):
    def test_orders_are_capped_by_the_demo_depth(self):
        thin = lambda path: {'orderbook_fp': {'yes_dollars': [['0.9000', '6']], 'no_dollars': []}} if path.endswith('/orderbook') else public(path)
        rows = kalshi_trader.place(self.con, FakeDemo(), [signal(1)], OPEN, thin, NOW)
        self.assertEqual(rows[0]['contracts'], 6 + kalshi_trader.DEPTH_FLOOR)  # not 169 into a 6-lot book
        self.assertIn('depth', rows[0]['reason'])

    def test_stale_resting_orders_are_cancelled_before_new_signals_are_sized(self):
        k = Resting()
        with patch.object(kalshi_trader, 'KELLY', 10), patch.object(kalshi_trader, 'MAX_ORDER', 0.5), patch.object(kalshi_trader, 'MAX_EVENT', 1.0):
            first = kalshi_trader.place(self.con, k, [signal(1)], OPEN, deep, NOW)
            self.assertEqual(first[0]['status'][:7], 'resting')  # it holds the whole 50% budget
            blocked = kalshi_trader.place(self.con, k, [signal(2)], OPEN, deep, NOW + timedelta(minutes=1))
            self.assertIn('risk limit reached', blocked[0]['reason'])
            freed = kalshi_trader.place(self.con, k, [signal(3)], OPEN, deep, NOW + timedelta(minutes=3))
        self.assertEqual(k.cancelled, ['o1'])  # the 3-minute crypto order was cancelled first...
        self.assertEqual(freed[0]['order_id'], 'o2')  # ...so the new signal had budget
        self.assertTrue(self.con.execute("SELECT status FROM demo_orders WHERE signal_id='sig1'").fetchone()[0].startswith('cancelled after 3 min'))

    def test_fills_found_while_cancelling_before_sizing_are_still_reported(self):
        k = Resting()
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        k.status['o1']['fill_count_fp'] = '7'
        kalshi_trader.place(self.con, k, [signal(2)], OPEN, public, NOW + timedelta(minutes=4))
        fills = kalshi_trader.manage(self.con, k, NOW + timedelta(minutes=4))
        self.assertEqual([(f['ticker'], f['filled']) for f in fills], [(signal(1)['market'], 7.0)])
        self.assertEqual(kalshi_trader.manage(self.con, k, NOW + timedelta(minutes=5)), [])  # once

    def test_a_short_budget_goes_to_the_largest_edge_first(self):
        k = Resting()
        k.book_positions = [{'ticker': 'KXOTHER-1', 'position_fp': '100', 'market_exposure_dollars': str(900 * 0.5 - 12)}]
        small, large = signal(1, model_p=0.85), signal(2, model_p=0.70)  # P(NO) 0.15 vs 0.30 against a 0.10 NO ask
        rows = {r['signal_id']: r for r in kalshi_trader.place(self.con, k, [small, large], OPEN, public, NOW)}
        self.assertTrue(rows['sig2']['order_id'])
        self.assertEqual(rows['sig1']['status'], 'skipped')
        self.assertIn('risk limit reached', rows['sig1']['reason'])
        self.assertGreater(rows['sig2']['edge'], rows['sig1']['edge'])

    def test_resting_orders_count_at_full_value(self):
        k = Resting()
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        at_risk, _ = kalshi_trader.exposure(k)
        o = k.orders[0]
        no_price = round(1 - o['price'], 4)
        self.assertAlmostEqual(at_risk, o['count'] * (no_price + fee(no_price)))


class Shards(TradeHarness):
    def test_collateral_moves_proactively_at_most_once_per_interval(self):
        k = Resting(balance=900.0)
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual(len(k.transfers), 1)
        amount, src, dest = k.transfers[0]
        self.assertEqual((src, dest), (0, 2))
        self.assertAlmostEqual(amount, 900 * kalshi_trader.MAX_OPEN, delta=1)  # all recent signals trade on shard 2
        k.shards[2] = 0.0  # say the shard emptied
        rows = kalshi_trader.place(self.con, k, [signal(2)], OPEN, public, NOW + timedelta(minutes=2))
        self.assertEqual(len(k.transfers), 1)  # no transfer inside an order, none before the interval
        self.assertEqual(rows[0]['status'], 'skipped')
        self.assertIn('next shard rebalance', rows[0]['reason'])
        kalshi_trader.place(self.con, k, [signal(3)], OPEN, public, NOW + timedelta(minutes=kalshi_trader.REBALANCE_MINUTES))
        self.assertEqual(len(k.transfers), 2)

    def test_a_failed_transfer_skips_the_order_with_its_reason(self):
        class Down(FakeDemo):
            def transfer(self, amount, source, dest):
                raise KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 503: service_unavailable', 503)
        k = Down()
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual((rows[0]['status'], k.orders), ('skipped', []))
        self.assertIn('transfer', rows[0]['reason'])
        self.assertIn('503', rows[0]['reason'])
        self.assertEqual(kalshi_trader.orders_view(self.con)['last_cycle']['transfer_error'][:8], 'transfer')

    def test_floors_follow_where_recent_signals_traded(self):
        kalshi_trader.schema(self.con)
        for i, shard in enumerate([2, 2, 2, 0]):
            self.con.execute("INSERT INTO demo_orders(kind, signal_id, at, shard) VALUES('entry', ?, ?, ?)", (f's{i}', NOW.isoformat(), shard))
        floors = kalshi_trader.shard_floors(self.con, 1000.0, 1000.0, [], NOW)
        self.assertEqual(floors, {2: 375.0, 0: 125.0})
        self.assertEqual(kalshi_trader.shard_floors(self.con, 1000.0, 250.0, [], NOW), {2: 187.5, 0: 62.5})  # scaled to the cash

    def test_an_insufficient_balance_rejection_sends_half_once_and_reports_kalshis_reason(self):
        # Production 2026-09-25 18:05/21:49/00:05: shard 0 reported enough, the exchange rejected ~$400 every round and
        # shard 2 got nothing (26 signals skipped at 18:05).
        class Short(FakeDemo):
            def transfer(self, amount, source, dest):
                if amount > 300:
                    raise KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 400: {"error":{"code":"insu',
                                      400, 'insufficient_balance', 'insufficient balance')
                super().transfer(amount, source, dest)
        k = Short()
        logged = []
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual(len(k.transfers), 1)
        amount, src, dest = k.transfers[0]
        self.assertEqual((src, dest), (0, 2))
        self.assertAlmostEqual(amount, round(900 * kalshi_trader.MAX_OPEN / 2, 2), delta=1)
        self.assertTrue(rows[0]['order_id'])  # shard 2 was funded, the signal traded
        last = kalshi_trader.orders_view(self.con)['last_cycle']
        self.assertIsNone(last['transfer_error'])
        self.assertEqual(last['transfers'][0]['rejected'], '400 insufficient_balance: insufficient balance')
        with patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append((kind, text))):
            kalshi_trader.log(rows, [], [], self.con, now_ts=1000.0)
        moved = [t for kind, t in logged if 'moved $' in t]
        self.assertEqual(len(moved), 1)
        self.assertIn('was rejected (400 insufficient_balance: insufficient balance)', moved[0])
        self.assertFalse([t for kind, t in logged if kind == 'error'])

    def test_a_second_rejection_ends_the_round_with_both_reasons(self):
        class Empty(FakeDemo):
            def transfer(self, amount, source, dest):
                self.transfers.append((amount, source, dest))
                raise KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 400: {"error":{"code":"insu',
                                  400, 'insufficient_balance', 'insufficient balance')
        k = Empty()
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual(len(k.transfers), 2)  # the full amount, then half, then no more
        self.assertAlmostEqual(k.transfers[1][0], k.transfers[0][0] / 2, delta=0.01)
        self.assertEqual((rows[0]['status'], rows[0]['order_id']), ('skipped', None))
        error = kalshi_trader.orders_view(self.con)['last_cycle']['transfer_error']
        self.assertIn('failed: 400 insufficient_balance: insufficient balance;', error)
        self.assertIn('failed too: 400 insufficient_balance', error)

    def test_other_transfer_errors_are_not_retried(self):
        class Down(FakeDemo):
            def transfer(self, amount, source, dest):
                self.transfers.append((amount, source, dest))
                raise KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 504: timeout', 504)
        k = Down()
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual(len(k.transfers), 1)  # a 5xx may have moved the money: never re-sent

    def test_floors_ignore_scanners_that_may_not_trade_now(self):
        # Production 2026-09-26 07:38: floors {0: 52.77, 2: 415.75} with $789 of $862 on shard 2 after crypto_fair
        # went shadow-only; only the scanners that can still trade decide where collateral waits.
        kalshi_trader.schema(self.con)
        rows = [('crypto_fair', 'KXBTCD-26SEP2508-T84499.99', 2)] * 3 + [('ai_forecast', 'KXPAYROLLS-26SEP-T100000', 0)]
        for i, (scanner, ticker, shard) in enumerate(rows):
            self.con.execute("INSERT INTO demo_orders(kind, signal_id, at, scanner, ticker, shard) VALUES('entry', ?, ?, ?, ?, ?)",
                             (f's{i}', NOW.isoformat(), scanner, ticker, shard))
        self.assertEqual(kalshi_trader.shard_floors(self.con, 1000.0, 1000.0, [], NOW), {2: 375.0, 0: 125.0})
        self.assertEqual(kalshi_trader.shard_floors(self.con, 1000.0, 1000.0, [], NOW, {}), {0: 500.0})  # crypto_fair may not trade
        # stopped on 2026-11-22: a promising card no longer brings its history back
        self.assertEqual(kalshi_trader.shard_floors(self.con, 1000.0, 1000.0, [], NOW, {'crypto_fair': 'promising'}), {0: 500.0})
        k = FakeDemo()
        k.shards = {0: 52.77, 2: 789.19, 3: 19.97}
        kalshi_trader.rebalance_shards(self.con, k, k.shards, 880.0, [], NOW, {})
        self.assertEqual(len(k.transfers), 1)
        amount, src, dest = k.transfers[0]
        self.assertEqual((src, dest), (2, 0))  # the idle crypto-shard cash comes back to where signals trade
        self.assertAlmostEqual(amount, 440.0 - 52.77, delta=0.01)

    def test_shard_zero_cash_moves_where_the_signals_are(self):
        k = FakeDemo()
        k.shards = {0: 898.7, 1: 0.0, 2: 19.25, 3: 0.0}  # production, 2026-09-25
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertTrue(rows[0]['order_id'])
        self.assertEqual(k.transfers[0][1:], (0, 2))


class LogNoise(TradeHarness):
    def test_identical_errors_are_logged_at_most_every_thirty_minutes(self):
        logged = []
        failing = lambda path: (_ for _ in ()).throw(urllib.error.HTTPError(path, 500, 'boom', {}, None))
        with patch.object(activity, 'log', side_effect=lambda kind, text, **kw: logged.append((kind, text))):
            for minute in range(3):
                rows = kalshi_trader.place(self.con, FakeDemo(), [signal(10 * minute + 1), signal(10 * minute + 2)], OPEN, failing,
                                           NOW + timedelta(minutes=minute))
                kalshi_trader.log(rows, [], [], self.con, now_ts=1000.0 + 60 * minute)
            rows = kalshi_trader.place(self.con, FakeDemo(), [signal(99)], OPEN, failing, NOW + timedelta(minutes=31))
            kalshi_trader.log(rows, [], [], self.con, now_ts=1000.0 + 60 * 31)
        errors = [t for kind, t in logged if kind == 'error']
        self.assertEqual(len(errors), 2)
        self.assertIn('(×2 this cycle)', errors[0])
        self.assertIn('repeated 4× since last reported', errors[1])

    def test_each_cycle_keeps_its_counters(self):
        k = Resting()
        k.book_positions = [{'ticker': 'KXOTHER-1', 'position_fp': '1', 'market_exposure_dollars': '450'}]
        kalshi_trader.place(self.con, k, [signal(1), signal(2, model_p=0.99)], OPEN, public, NOW)
        last = kalshi_trader.orders_view(self.con)['last_cycle']
        self.assertEqual((last['signals'], last['sent']), (2, 0))
        self.assertEqual(sum(last['skipped'].values()), 2)
        self.assertTrue(any(key.startswith('risk limit reached') for key in last['skipped']))


class LostOrders(TradeHarness):
    def test_a_lost_order_that_filled_completely_is_adopted(self):
        class Lossy(FakeDemo):
            def order(self, *a, **kw):
                super().order(*a, **kw)
                self.status['o1'].update(status='executed', fill_count_fp='12')
                raise RuntimeError('connection reset')

            def find_order(self, cid, ticker):
                return {'order_id': 'o1', 'client_order_id': cid, 'status': 'executed'}
        k = Lossy()
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual(rows[0]['status'], 'error')
        fills = kalshi_trader.manage(self.con, k, NOW + timedelta(minutes=1))
        self.assertEqual(fills[0]['filled'], 12.0)  # not resting, so the resting scan alone would never find it
        row = self.con.execute("SELECT order_id, closed_at FROM demo_orders WHERE signal_id='sig1'").fetchone()
        self.assertEqual(row['order_id'], 'o1')
        self.assertIsNotNone(row['closed_at'])


def rate_limited():
    return KalshiError('kalshi demo POST /portfolio/events/orders -> 429: '
                       '{"error":{"code":"too_many_requests","message":"too many requests"}}', 429)


class RateLimitEdges(unittest.TestCase):
    """QA for #90 (PR #92): a 429 on an order never becomes two orders, and 429 retries stay bounded."""

    setUp, tearDown = ClientRetries.setUp, ClientRetries.tearDown

    def test_a_429_whose_order_landed_is_adopted_not_sent_again(self):
        def script(method, path, body):
            if method == 'POST':
                raise rate_limited()
            return {'orders': [{'order_id': 'o7', 'client_order_id': 'lab-sig1', 'fill_count_fp': '3.00'}]}
        k = client(script)
        o = k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')
        self.assertEqual((o['order_id'], o['fill_count'], o['recovered']), ('o7', '3.00', True))
        self.assertEqual([m for m, _ in k.sent].count('POST'), 1)
        self.assertEqual(self.sleeps, [])  # found before any wait

    def test_a_failed_lookup_resends_only_with_the_same_client_id(self):
        posts = []

        def script(method, path, body):
            if method == 'POST':
                posts.append(body['client_order_id'])
                if len(posts) == 1:
                    raise rate_limited()
                return {'order_id': 'o1', 'fill_count': '0'}
            raise KalshiError('kalshi demo GET /portfolio/orders -> 429: too_many_requests', 429)  # the lookup fails too
        k = client(script)
        self.assertEqual(k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')['order_id'], 'o1')
        self.assertEqual(posts, ['lab-sig1', 'lab-sig1'])  # the exchange rejects a second order with this id

    def test_a_failed_lookup_then_a_duplicate_rejection_adopts_or_raises_never_sends_a_third(self):
        for visible_later in (True, False):
            state = {'posts': 0, 'gets': 0}

            def script(method, path, body):
                if method == 'POST':
                    state['posts'] += 1
                    if state['posts'] == 1:
                        raise rate_limited()
                    raise KalshiError('kalshi demo POST /portfolio/events/orders -> 409: order_already_exists', 409)
                state['gets'] += 1
                if state['gets'] == 1 or not visible_later:
                    raise OSError('lookup timed out')
                return {'orders': [{'order_id': 'o1', 'client_order_id': 'lab-sig1', 'fill_count_fp': '0'}]}
            k = client(script)
            if visible_later:
                self.assertEqual(k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')['order_id'], 'o1')
            else:
                with self.assertRaises(KalshiError) as caught:
                    k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')
                self.assertEqual(caught.exception.status, 409)
            self.assertEqual(state['posts'], 2, visible_later)

    def test_repeated_429s_on_an_order_are_bounded_and_each_resend_is_preceded_by_a_lookup(self):
        k = client(lambda m, p, b: (_ for _ in ()).throw(rate_limited()) if m == 'POST' else {'orders': []})
        with self.assertRaises(KalshiError) as caught:
            k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id='lab-sig1')
        self.assertEqual(caught.exception.status, 429)
        methods = [m for m, _ in k.sent]
        self.assertEqual(methods.count('POST'), kalshi_account.RETRY_ATTEMPTS)
        self.assertEqual(methods[:4], ['POST', 'GET', 'POST', 'GET'])
        self.assertEqual(len(self.sleeps), kalshi_account.RETRY_ATTEMPTS - 1)
        self.assertTrue(all(s >= kalshi_account.RATE_LIMIT_WAIT for s in self.sleeps))

    def test_a_burst_of_429s_stays_inside_the_clients_backoff_budget(self):
        k = client(lambda m, p, b: (_ for _ in ()).throw(rate_limited()) if m == 'POST' else {'orders': []})
        for i in range(30):
            with self.assertRaises(KalshiError):
                k.order('KXBTCD-X-T1', 'bid', 0.4, 10, 2, client_order_id=f'lab-sig{i}')
        self.assertLessEqual(sum(self.sleeps), kalshi_account.RETRY_CLIENT_SECONDS)
        self.assertLessEqual([m for m, _ in k.sent].count('POST'), 30 + int(kalshi_account.RETRY_CLIENT_SECONDS))

    def test_a_429_on_a_cancel_is_sent_once(self):
        k = client(lambda m, p, b: (_ for _ in ()).throw(rate_limited()))
        with self.assertRaises(KalshiError):
            k.cancel('o1', 2, 'KXBTCD-X-T1')
        self.assertEqual(len(k.sent), 1)

    def test_a_5xx_on_a_transfer_is_sent_once(self):
        for code in (500, 502, 503, 504):
            k = client(lambda m, p, b, code=code: (_ for _ in ()).throw(http(code)))
            with self.assertRaises(KalshiError):
                k.transfer(400.0, 0, 2)
            self.assertEqual(len(k.sent), 1, code)
            self.assertEqual(self.sleeps, [])

    def test_a_body_without_kalshi_fields_keeps_the_plain_text(self):
        e = KalshiError('kalshi demo POST /x -> 502: <html>Bad Gateway</html>', 502,
                        kalshi_account._error_field('<html>Bad Gateway</html>', 'code'), None)
        self.assertEqual((e.code, e.brief()), (None, str(e)))
        self.assertEqual(kalshi_account._error_field('{"error":{"code":"x","message":"a \\"quoted\\" b"}}', 'message'),
                         'a \\"quoted\\" b')
        self.assertEqual(kalshi_trader._api_error(OSError()), 'OSError')  # an empty message still says what failed


class Attempts(FakeDemo):
    """Records every transfer attempt; ``reject(amount, source)`` returns an exception to raise, or None."""

    def __init__(self, shards, reject):
        super().__init__()
        self.shards, self.reject, self.attempts = dict(shards), reject, []

    def transfer(self, amount, source, dest):
        self.attempts.append((amount, source, dest))
        e = self.reject(amount, source)
        if e:
            raise e
        super().transfer(amount, source, dest)


def insufficient():
    return KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 400: '
                       '{"error":{"code":"insufficient_balance","message":"insufficient balance"}}',
                       400, 'insufficient_balance', 'insufficient balance')


class HalfTransferEdges(TradeHarness):
    """QA for #89 (PR #92): the half-size retry happens once, only for insufficient_balance, and the source is then
    left alone for the round."""

    def rebalance(self, k, floors):
        kalshi_trader.schema(self.con)
        with patch.object(kalshi_trader, 'shard_floors', return_value=floors):
            return kalshi_trader.rebalance_shards(self.con, k, k.shards, 1000.0, [], NOW, {})

    def test_the_rejected_source_is_skipped_and_the_next_source_covers_the_rest(self):
        k = Attempts({0: 500.0, 1: 300.0, 2: 0.0}, lambda a, s: insufficient() if s == 0 and a > 250 else None)
        out = self.rebalance(k, {2: 400.0})
        self.assertEqual(k.attempts, [(400.0, 0, 2), (200.0, 0, 2), (200.0, 1, 2)])
        self.assertIsNone(out['error'])
        self.assertEqual([t['amount'] for t in out['transfers']], [200.0, 200.0])
        self.assertEqual(out['transfers'][0]['reduced_from'], 400.0)

    def test_the_rejected_source_is_not_drawn_on_for_a_second_destination(self):
        k = Attempts({0: 1000.0, 2: 0.0, 3: 0.0}, lambda a, s: insufficient() if a > 200 else None)
        out = self.rebalance(k, {2: 300.0, 3: 300.0})
        self.assertEqual(len(k.attempts), 2)  # 300 rejected, 150 sent, then shard 0 is left alone this round
        self.assertEqual(k.attempts[1][0], 150.0)
        self.assertIsNone(out['error'])

    def test_a_5xx_on_the_half_transfer_ends_the_round_without_a_third_send(self):
        k = Attempts({0: 900.0, 2: 0.0}, lambda a, s: insufficient() if a > 300 else
                     KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 504: timeout', 504))
        out = self.rebalance(k, {2: 400.0})
        self.assertEqual(k.attempts, [(400.0, 0, 2), (200.0, 0, 2)])
        self.assertIn('400 insufficient_balance', out['error'])
        self.assertIn('$200.00 failed too', out['error'])
        self.assertEqual(out['transfers'], [])

    def test_no_half_retry_when_half_is_below_the_minimum_transfer(self):
        k = Attempts({0: 100.0, 2: 0.0}, lambda a, s: insufficient())
        out = self.rebalance(k, {2: 3.5})
        self.assertEqual(k.attempts, [(3.5, 0, 2)])
        self.assertIn('insufficient_balance', out['error'])

    def test_other_400s_are_not_halved(self):
        other = KalshiError('kalshi demo POST /portfolio/intra_exchange_instance_transfer -> 400: '
                            '{"error":{"code":"invalid_parameters","message":"bad shard"}}', 400, 'invalid_parameters', 'bad shard')
        k = Attempts({0: 900.0, 2: 0.0}, lambda a, s: other)
        out = self.rebalance(k, {2: 400.0})
        self.assertEqual(len(k.attempts), 1)
        self.assertIn('400 invalid_parameters: bad shard', out['error'])


def shard0(path):
    """A macro market on shard 0 with a deep book."""
    if path.endswith('/orderbook'):
        return {'orderbook_fp': {'yes_dollars': [['0.9000', '100000']], 'no_dollars': []}}
    return {'market': {'exchange_index': 0, 'ticker': path.rsplit('/', 1)[-1], 'title': 'Payrolls?', 'yes_sub_title': 'above 100k',
                       'close_time': '2026-09-25T12:00:00Z', 'yes_bid_dollars': '0.60', 'yes_ask_dollars': '0.62'}}


class FloorsFromTradeableScanners(TradeHarness):
    """QA for #91 (PR #92): idle crypto-shard collateral follows the scanners that may still trade."""

    def history(self, rows):
        kalshi_trader.schema(self.con)
        for i, (scanner, ticker, shard) in enumerate(rows):
            self.con.execute("INSERT INTO demo_orders(kind, signal_id, at, scanner, ticker, shard) VALUES('entry', ?, ?, ?, ?, ?)",
                             (f'h{i}', (NOW - timedelta(hours=1)).isoformat(), scanner, ticker, shard))

    def test_place_moves_idle_crypto_shard_cash_to_a_tradeable_signal_while_crypto_fair_is_shadow_only(self):
        self.history([('crypto_fair', 'KXBTCD-26SEP2508-T84499.99', 2)] * 3)
        ai = {**signal(1, scanner='ai_forecast'), 'market': 'KXPAYROLLS-26SEP-T100000'}
        shadow = FakeDemo()
        shadow.shards = {0: 52.77, 2: 789.19}
        rows = kalshi_trader.place(self.con, shadow, [ai, signal(2)], {}, shard0, NOW)
        self.assertEqual([r['signal_id'] for r in rows], ['sig1'])  # the crypto_fair signal is not sent
        self.assertEqual(shadow.transfers[0][1:], (2, 0))
        self.assertGreater(shadow.transfers[0][0], 300)  # shard 0 gets the open-risk budget, not one event's
        floors = kalshi_trader.shard_floors(self.con, 842.0, 842.0, [0], NOW, {'crypto_fair': 'promising'})
        self.assertNotIn(2, floors)  # crypto_fair stopped on 2026-11-22: its history never counts again

    def test_asset_fair_history_never_counts_now_that_it_has_stopped(self):
        self.history([('asset_fair', 'KXBTC-26SEP25-T1', 2), ('asset_fair', 'KXWTI-26SEP25-T70', 1)])
        self.assertEqual(set(kalshi_trader.shard_floors(self.con, 1000.0, 1000.0, [], NOW, {})), set())
        back = {'asset_fair': 'promising', 'asset_fair:KXWTI': 'promising'}  # before 2026-11-22 this counted shard 1
        self.assertEqual(set(kalshi_trader.shard_floors(self.con, 1000.0, 1000.0, [], NOW, back)), set())
        self.assertEqual(set(kalshi_trader.shard_floors(self.con, 1000.0, 1000.0, [], NOW)), {1, 2})  # no statuses: all count

    def test_limits_are_unchanged(self):
        self.assertEqual((kalshi_trader.KELLY, kalshi_trader.MAX_ORDER, kalshi_trader.MAX_EVENT, kalshi_trader.MAX_OPEN),
                         (0.25, 0.02, 0.06, 0.50))


if __name__ == '__main__':
    unittest.main()
