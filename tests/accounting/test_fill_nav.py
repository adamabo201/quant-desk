"""Fill-attributed net NAV beside the model-target NAV (issue #124, lab/accounting/fill_nav.py). Offline: fake brokers only."""
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from lab.accounting import fill_nav
from lab.desk import alphas


def sleeve(name, allocation=0.1, tier='promoted', universe=('SPY',)):
    return SimpleNamespace(name=name, strategy='sma_trend', universe=list(universe), fixed={'window': 200},
                           allocation=allocation, tier=tier)


class Broker:
    """Order list and fee activities as Alpaca reports them."""

    def __init__(self, orders=None, activities=None):
        self.orders, self.activities = orders or [], activities

    def get(self, path):
        if path.startswith('/v2/orders?'):
            return self.orders
        if path.startswith('/v2/account/activities'):
            if self.activities is None:
                raise RuntimeError('activities unavailable')
            return self.activities
        raise AssertionError(path)

    def fill(self, cid, qty, price, status='filled', oid=None):
        self.orders.append({'client_order_id': cid, 'id': oid or cid, 'status': status, 'filled_qty': str(qty),
                            'filled_avg_price': str(price) if price else None})

def cfee(i, oid=None, usd=1.5):
    """A CFEE activity as Alpaca reports it: the coin quantity and price give the USD fee (``net_amount`` is 0)."""
    return {'id': f'a{i:04d}', 'activity_type': 'CFEE', 'order_id': oid or f'x{i}', 'qty': str(-usd / 100000),
            'price': '100000', 'net_amount': '0'}


class PagedActivities(Broker):
    """Activities as Alpaca pages them: ``page_size`` rows after ``page_token`` (the id of the previous page's last
    row). ``activities`` is the whole history, or a function ``(page_token, request number) -> page`` for a feed the
    test scripts. Every activities query is kept in ``queries``."""

    def __init__(self, activities, orders=None):
        super().__init__(orders=orders, activities=activities)
        self.queries = []

    def get(self, path):
        if not path.startswith('/v2/account/activities'):
            return super().get(path)
        q = dict(urllib.parse.parse_qsl(path.split('?', 1)[1]))
        self.queries.append(q)
        if callable(self.activities):
            return self.activities(q.get('page_token'), len(self.queries))
        ids = [r['id'] for r in self.activities]
        start = ids.index(q['page_token']) + 1 if q.get('page_token') else 0
        return self.activities[start:start + int(q['page_size'])]


def marks(**px):
    return pd.Series(px, dtype=float)


def value(journal, exp, px, capital=1000.0, run='r', model=None, recon=None, account=None, killed=False, kind='shares'):
    return fill_nav.value(journal, exp, kind, px, capital, run, run, model, model, recon or {}, account, None, killed, 'open')


NOW = '2026-09-25T00:00:00+00:00'  # a day after the test orders: well inside fill_nav.PENDING_MAX_AGE


def sync(api, journal, now=NOW):
    return fill_nav.sync(api, journal, now)


def send(journal, cid, symbol, side, size, kind='shares', price=None, error=None):
    frac = fill_nav.split(journal, symbol, kind, side, size, price)
    fill_nav.record_order(journal, {'symbol': symbol, 'side': side, 'client_order_id': cid}, kind, '2026-09-24T14:00:00+00:00',
                          frac, None if error else {'id': cid, 'status': 'accepted'}, error, price)
    return frac


class AstraRepro(unittest.TestCase):
    """Astra's offline repro (#124): real ``_plan_crypto``, marks 100 -> 110, $10k equity, a 10% sleeve, every order
    rejected. The model NAV rises to 1.1 (unchanged behaviour); the fill NAV never shows that profit."""

    def run_days(self, api):
        exp = SimpleNamespace(name='audit-only', universe=['BTC/USD'], allocation=.1, tier='INCUBATE', strategy='crypto_trend', fixed={})
        journal = {'sleeves': {}, 'runs': []}
        reports = []
        with patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'is_crypto', return_value=True), \
                patch.object(live, '_killed', return_value=False), patch.object(live, 'sleeve_targets', return_value={'BTC/USD': 1.0}), \
                patch.object(live, 'explain', return_value={}), patch.object(live.exits, 'rule_for', return_value=None), \
                patch.object(live, 'crypto_buy_holds', return_value={}):  # the price guard has its own tests (test_live)
            for day, price in [('2026-09-24', 100.), ('2026-09-25', 110.)]:
                panel = {'close': pd.DataFrame({'BTC/USD': [price]}, index=pd.to_datetime([day]))}
                now = (pd.Timestamp(day) + pd.Timedelta(days=1)).to_pydatetime().replace(tzinfo=timezone.utc)
                with patch.object(live.data, 'panel', return_value=panel):
                    reports.append(live._plan_crypto(api, journal, now, str(now.date()) + '-crypto', True))
        return journal, [r['sleeves']['audit-only'] for r in reports]

    class Rejecting:
        def __init__(self, error, listable):
            self.error, self.listable, self.sent = error, listable, 0

        def get(self, path):
            if path == '/v2/account':
                return {'equity': '10000'}
            if path == '/v2/positions':
                return []
            if path.startswith('/v2/orders?') and self.listable:
                return []
            raise AssertionError(path)

        def order(self, payload):
            self.sent += 1
            raise self.error

        def _call(self, url):  # the latest-trades read (the buy guard is passed in run_days)
            assert 'latest/trades' in url, url
            return {'trades': {'BTC/USD': {}}}

    def test_unknown_rejection_leaves_fill_nav_unavailable(self):
        api = self.Rejecting(RuntimeError('synthetic rejected order; zero fills'), listable=False)
        journal, (d1, d2) = self.run_days(api)
        self.assertEqual(api.sent, 2)  # an unreadable order list never stops the next session's order
        self.assertEqual((d1['nav'], d2['nav']), (1.0, 1.1))  # the model NAV: unchanged behaviour
        self.assertEqual((d1['fill_nav'], d1['fill_status']), (1.0, 'inception'))
        self.assertIsNone(d2['fill_nav'])
        self.assertEqual(d2['fill_status'], 'unavailable')
        self.assertIn('order list unreadable', d2['fill_reason'])
        self.assertIsNone(d2['divergence'])
        self.assertEqual(d2['nav_basis'], 'model')

    def test_refused_orders_give_flat_fill_nav(self):
        refused = urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/orders', 403, 'insufficient buying power', None, None)
        journal, (d1, d2) = self.run_days(self.Rejecting(refused, listable=False))
        self.assertEqual(d2['nav'], 1.1)
        self.assertEqual((d2['fill_nav'], d2['fill_status']), (1.0, 'reconciled'))
        self.assertAlmostEqual(d2['divergence'], 0.1)
        self.assertEqual(journal['fill_book']['sleeves']['audit-only']['qty'], {})  # no position

    def test_failed_submission_absent_from_order_list_is_not_placed(self):
        journal, (d1, d2) = self.run_days(self.Rejecting(TimeoutError('timed out'), listable=True))
        self.assertEqual((d2['fill_nav'], d2['fill_status']), (1.0, 'reconciled'))
        self.assertIn('not placed', [s['status'] for s in journal['fill_book']['settled']])

    def test_duplicate_client_order_id_4xx_stays_pending_until_order_list_settles_it(self):
        """#1794: a resend after a crash gets an HTTP 422 duplicate client_order_id for an order that already filled;
        record_order keeps it pending so sync books the broker's actual fill instead of settling it as refused (0)."""
        import io
        journal = {'sleeves': {}}
        value(journal, sleeve('a'), marks(SPY=100))
        journal['sleeves']['a'] = {'shares': {'SPY': 10}}
        order = {'symbol': 'SPY', 'side': 'buy', 'qty': '10', 'client_order_id': 'lab-2026-09-24-open-SPY'}
        dup = urllib.error.HTTPError(
            'https://paper-api.alpaca.markets/v2/orders', 422, 'Unprocessable Entity', None,
            io.BytesIO(b'{"message":"client_order_id must be unique"}'))
        order['result'] = f'error: {dup}'
        order['error'] = live.broker_error(dup)
        fill_nav.record_order(journal, order, 'shares', '2026-09-24T14:05:00+00:00', {'a': 1.0}, error=dup)
        self.assertIn(order['client_order_id'], journal['fill_book']['pending'])
        self.assertEqual(journal['fill_book'].get('settled', []), [])
        broker = Broker()
        broker.fill(order['client_order_id'], 10, 100)
        self.assertEqual(sync(broker, journal), {'unreconciled': {}})
        out = value(journal, sleeve('a'), marks(SPY=110), model=1.1, account={'SPY': 10})
        self.assertEqual(out['fill_status'], 'reconciled')
        self.assertAlmostEqual(out['fill_nav'], 1.1)

    def test_sigterm_during_save_finishes_save_before_exiting(self):
        """#1794: SIGTERM arriving during _save finishes writing state.json before raising SystemExit(0)."""
        import signal
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
            real_flush = fill_nav.flush

            def flush_and_sigterm(j, state_dir):
                real_flush(j, state_dir)
                handler = signal.getsignal(signal.SIGTERM)
                self.assertTrue(callable(handler))
                handler(signal.SIGTERM, None)

            with patch.object(fill_nav, 'flush', side_effect=flush_and_sigterm):
                with self.assertRaises(SystemExit) as ctx:
                    live._save({'sleeves': {'a': {'shares': {'SPY': 10}}}, 'runs': [{'id': '2026-09-24-open', 'executed': True}]})
            self.assertEqual(ctx.exception.code, 0)
            saved = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['runs'][0]['id'], '2026-09-24-open')
            self.assertEqual(saved['sleeves']['a']['shares'], {'SPY': 10})

    def test_abort_mid_session_saves_already_sent_orders(self):
        """#1794: if a session aborts mid-loop after sending an order, _save_on_abort persists the sent order."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
            journal = {'sleeves': {'a': {'shares': {'SPY': 10}}}, 'runs': []}

            def aborting_plan():
                order = {'symbol': 'SPY', 'side': 'buy', 'qty': '10', 'client_order_id': 'lab-2026-09-24-open-SPY'}
                fill_nav.record_order(journal, order, 'shares', '2026-09-24T14:05:00+00:00', {'a': 1.0},
                                      result={'id': 'o1', 'status': 'new'})
                raise RuntimeError('mid-session abort')

            with self.assertRaises(RuntimeError):
                live._save_on_abort(True, journal, aborting_plan)
            saved = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertIn('lab-2026-09-24-open-SPY', saved['fill_book']['pending'])


class Fills(unittest.TestCase):
    def setUp(self):
        self.a = sleeve('a')
        self.journal = {'sleeves': {}}
        value(self.journal, self.a, marks(SPY=100))  # inception, flat
        self.journal['sleeves']['a'] = {'shares': {'SPY': 10}}

    def test_full_fill_marks_filled_shares_at_fill_price(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker()
        broker.fill('c1', 10, 101)
        self.assertEqual(sync(broker, self.journal), {'unreconciled': {}})
        out = value(self.journal, self.a, marks(SPY=110), model=1.1, account={'SPY': 10})
        self.assertAlmostEqual(out['fill_nav'], 1 + 10 * (110 - 101) / 1000)
        self.assertAlmostEqual(out['divergence'], 1.1 - 1.09)

    def test_partial_fill_counts_only_filled_shares(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker()
        broker.fill('c1', 4, 100, status='canceled')
        sync(broker, self.journal)
        out = value(self.journal, self.a, marks(SPY=110), account={'SPY': 4})
        self.assertAlmostEqual(out['fill_nav'], 1 + 4 * 10 / 1000)
        self.assertEqual(self.journal['fill_book']['sleeves']['a']['qty'], {'SPY': 4})

    def test_zero_fill_is_flat_not_profit(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker()
        broker.fill('c1', 0, None, status='expired')
        sync(broker, self.journal)
        out = value(self.journal, self.a, marks(SPY=110), model=1.1, account={})
        self.assertEqual((out['fill_nav'], out['fill_status']), (1.0, 'reconciled'))

    def test_working_order_is_unavailable_then_catches_up(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker([{'client_order_id': 'c1', 'id': 'c1', 'status': 'new', 'filled_qty': '0'}])
        recon = sync(broker, self.journal)['unreconciled']
        self.assertIn('still new', recon['a'])
        out = value(self.journal, self.a, marks(SPY=105), recon=recon, account={})
        self.assertEqual((out['fill_nav'], out['fill_status']), (None, 'unavailable'))
        broker.orders = []
        broker.fill('c1', 10, 100)
        sync(broker, self.journal)
        out = value(self.journal, self.a, marks(SPY=110), run='r2', account={'SPY': 10})
        self.assertAlmostEqual(out['fill_nav'], 1.1)  # the gap day's move is booked, not lost

    def test_overlapping_sleeves_split_a_netted_order(self):
        b = sleeve('b')
        value(self.journal, b, marks(SPY=100))
        self.journal['sleeves']['b'] = {'shares': {'SPY': -4}}
        frac = send(self.journal, 'c1', 'SPY', 'buy', 6)  # the account order nets +10 and -4
        self.assertAlmostEqual(frac['a'], 10 / 6)
        self.assertAlmostEqual(frac['b'], -4 / 6)
        broker = Broker()
        broker.fill('c1', 3, 100, status='canceled')  # half filled: each sleeve gets half its change
        sync(broker, self.journal)
        qty = {n: bk['qty'] for n, bk in self.journal['fill_book']['sleeves'].items()}
        self.assertAlmostEqual(qty['a']['SPY'], 5)
        self.assertAlmostEqual(qty['b']['SPY'], -2)
        ra = value(self.journal, self.a, marks(SPY=110), run='r2', account={'SPY': 3})
        rb = value(self.journal, b, marks(SPY=110), run='r2', account={'SPY': 3})
        self.assertAlmostEqual(ra['fill_nav'], 1 + 5 * 10 / 1000)
        self.assertAlmostEqual(rb['fill_nav'], 1 - 2 * 10 / 1000)

    def test_failed_submission_stays_unreconciled_while_the_order_list_is_truncated(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10, error=TimeoutError('timed out'))
        broker = Broker([{'client_order_id': f'x{i}', 'status': 'filled'} for i in range(fill_nav.ORDER_PAGE)])
        recon = sync(broker, self.journal)['unreconciled']
        self.assertIn('not in the order list', recon['a'])  # it may be beyond the page: never assume "not placed"
        broker.orders = []
        self.assertEqual(sync(broker, self.journal)['unreconciled'], {})

    def test_an_order_unresolved_for_a_week_expires_and_stops_pinning_the_query(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10, error=TimeoutError('timed out'))  # 2026-09-24T14:00Z
        queries = []

        class Paged(Broker):
            def get(self, path):
                queries.append(path)
                return super().get(path)
        broker = Paged([{'client_order_id': f'x{i}', 'status': 'filled'} for i in range(fill_nav.ORDER_PAGE)])
        self.assertIn('not in the order list', sync(broker, self.journal, '2026-09-30T00:00:00+00:00')['unreconciled']['a'])
        recon = sync(broker, self.journal, '2026-10-01T14:00:01+00:00')['unreconciled']
        self.assertIn('unreconciled-expired', recon['a'])
        self.assertEqual(self.journal['fill_book']['pending'], {})
        self.assertEqual(self.journal['fill_book']['settled'][-1]['status'], 'unreconciled-expired')
        out = value(self.journal, self.a, marks(SPY=110), run='r2', recon=recon, account={})
        self.assertEqual((out['fill_nav'], out['fill_status']), (None, 'unavailable'))
        self.assertEqual(self.journal['fill_book']['outbox'][-1]['expired_orders'], ['c1'])
        # The next order is looked up from its own submission time, not the expired one's.
        send(self.journal, 'c2', 'SPY', 'buy', 10)
        self.journal['fill_book']['pending']['c2']['submitted_at'] = '2026-10-02T14:00:00+00:00'
        broker.orders = []
        broker.fill('c2', 10, 100)
        self.assertEqual(sync(broker, self.journal, '2026-10-02T15:00:00+00:00'), {'unreconciled': {}})
        self.assertIn('after=2026-10-02T13%3A59%3A59', [q for q in queries if q.startswith('/v2/orders')][-1])
        out = value(self.journal, self.a, marks(SPY=110), run='r3', account={'SPY': 10})
        self.assertAlmostEqual(out['fill_nav'], 1.1)

    def test_order_beyond_the_sleeves_requests_is_not_attributed(self):
        frac = send(self.journal, 'c1', 'SPY', 'buy', 20)  # 10 for the sleeve, 10 for no sleeve (an orphan short)
        self.assertEqual(frac, {'a': 0.5})

    def test_claiming_more_than_the_account_holds_is_unavailable(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker()
        broker.fill('c1', 10, 100)
        sync(broker, self.journal)
        out = value(self.journal, self.a, marks(SPY=110), account={'SPY': 5})
        self.assertEqual(out['fill_status'], 'unavailable')
        self.assertIn('claim more than the account holds', out['fill_reason'])

    def test_missing_mark_is_unavailable_and_the_move_waits(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker()
        broker.fill('c1', 10, 100)
        sync(broker, self.journal)
        value(self.journal, self.a, marks(SPY=100), run='r1', account={'SPY': 10})
        out = value(self.journal, self.a, marks(SPY=float('nan')), run='r2', account={'SPY': 10})
        self.assertEqual((out['fill_nav'], out['fill_status']), (None, 'unavailable'))
        self.assertIn('no mark for SPY', out['fill_reason'])
        out = value(self.journal, self.a, marks(SPY=120), run='r3', account={'SPY': 10})
        self.assertAlmostEqual(out['fill_nav'], 1.2)

    def test_allocation_change_is_a_capital_flow_not_pnl(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker()
        broker.fill('c1', 10, 100)
        sync(broker, self.journal)
        value(self.journal, self.a, marks(SPY=100), run='r1', capital=1000, account={'SPY': 10})
        out = value(self.journal, self.a, marks(SPY=100), run='r2', capital=2000, account={'SPY': 10})
        self.assertAlmostEqual(out['fill_nav'], 1.0)
        self.assertEqual(self.journal['fill_book']['outbox'][-1]['capital_flow'], 1000)
        out = value(self.journal, self.a, marks(SPY=110), run='r3', capital=2000, account={'SPY': 10})
        self.assertAlmostEqual(out['fill_nav'], 1 + 100 / 2000)  # the new capital is the base from here

    def test_killed_sleeve_books_its_flattening_then_closes_its_epoch(self):
        send(self.journal, 'c1', 'SPY', 'buy', 10)
        broker = Broker()
        broker.fill('c1', 10, 100)
        sync(broker, self.journal)
        value(self.journal, self.a, marks(SPY=100), run='r1', account={'SPY': 10})
        self.journal['sleeves'].pop('a')  # killed: its target is gone, the account sells its shares
        self.assertEqual(send(self.journal, 'c2', 'SPY', 'sell', 10), {'a': 1.0})
        broker.fill('c2', 10, 95)
        sync(broker, self.journal)
        out = value(self.journal, self.a, marks(SPY=96), run='r2', killed=True, account={})
        self.assertAlmostEqual(out['fill_nav'], 1 + (10 * (96 - 100) - 10 * (96 - 95)) / 1000)
        self.assertTrue(self.journal['fill_book']['outbox'][-1]['epoch_closed'])
        self.assertNotIn('a', self.journal['fill_book']['sleeves'])
        self.assertIsNone(value(self.journal, self.a, marks(SPY=97), run='r3', killed=True, account={}))

class FeePages(unittest.TestCase):
    """The CFEE/FEE read pages through the history (#372): a fee past the first 100 rows is read, and a read that is
    truncated or unreadable gives no fees at all, so every order keeps its labelled estimate."""
    SINCE = datetime(2026, 10, 1, tzinfo=timezone.utc)

    def test_fees_past_the_first_page_are_read(self):
        rows = [cfee(i) for i in range(250)]
        rows[5], rows[230] = cfee(5, 'o1'), cfee(230, 'o1', usd=2.0)  # one order's fees on the first and the third page
        broker = PagedActivities(rows)
        self.assertEqual(fill_nav._fees(broker, {'c1': 'o1'}, self.SINCE), {'o1': 3.5})
        qs = broker.queries
        self.assertEqual([q.get('page_token') for q in qs], [None, 'a0099', 'a0199'])
        self.assertEqual({q['after'] for q in qs}, {self.SINCE.isoformat()})
        self.assertEqual({(q['activity_types'], q['direction'], q['page_size']) for q in qs}, {('CFEE,FEE', 'asc', '100')})

    def test_a_row_re_delivered_across_a_page_boundary_is_counted_once(self):
        # QA (#573): if the second page repeats the first page's last row, its fee is not charged twice
        first = [cfee(i) for i in range(100)]
        first[99] = cfee(99, 'o1')
        pages = [first, [cfee(99, 'o1'), cfee(100, 'o1', usd=2.0)]]

        class Pages:
            def get(self, path):
                return pages.pop(0)
        self.assertEqual(fill_nav._fees(Pages(), {'c1': 'o1'}, self.SINCE), {'o1': 3.5})

    def test_a_history_of_exactly_one_full_page_is_complete(self):
        broker = PagedActivities([cfee(i) for i in range(100)])  # the next page is empty: the end, not a truncation
        self.assertEqual(fill_nav._fees(broker, {'c1': 'x7'}, self.SINCE), {'x7': 1.5})
        self.assertEqual(len(broker.queries), 2)

    def test_the_fee_on_a_later_page_is_charged_as_reported(self):
        rows = [cfee(i) for i in range(150)]
        rows[120] = cfee(120, 'o1')
        out, rec = self.one_crypto_order(rows)
        self.assertAlmostEqual(out['fill_nav'], 1 - 1.5 / 10000)
        self.assertEqual(rec['fee_basis'], ['reported'])

    def test_the_page_count_is_bounded_and_a_full_last_page_is_a_truncated_read(self):
        def endless(token, n):  # history that never ends: every page is full, o1's fee is on the first
            return [cfee(i + 100 * n, 'o1' if (n, i) == (1, 0) else None) for i in range(100)]
        with patch.object(fill_nav, 'FEE_PAGES', 3):
            broker = PagedActivities(endless)
            self.assertIsNone(fill_nav._fees(broker, {'c1': 'o1'}, self.SINCE))
        self.assertEqual(len(broker.queries), 3)

    def test_a_history_that_ends_on_the_last_allowed_page_is_complete(self):
        rows = [cfee(i, 'o1' if i == 0 else None) for i in range(250)]  # 100 + 100 + 50
        with patch.object(fill_nav, 'FEE_PAGES', 3):
            self.assertEqual(fill_nav._fees(PagedActivities(rows), {'c1': 'o1'}, self.SINCE), {'o1': 1.5})
        with patch.object(fill_nav, 'FEE_PAGES', 2):  # one page too few: the third was never read
            self.assertIsNone(fill_nav._fees(PagedActivities(rows), {'c1': 'o1'}, self.SINCE))

    def test_a_malformed_page_is_an_error_not_the_end_of_the_history(self):
        first = [cfee(i, 'o1' if i == 0 else None) for i in range(100)]
        feeds = {
            'first page is not a list': lambda token, n: {'message': 'rate limited'},
            'first page is null': lambda token, n: None,
            'later page is not a list': lambda token, n: first if n == 1 else 'oops',
            'full page whose last row has no id': lambda token, n: first[:-1] + [{'activity_type': 'CFEE'}],
            'full page whose last row is not an object': lambda token, n: first[:-1] + ['x'],
            'later read raises': lambda token, n: first if n == 1 else (_ for _ in ()).throw(RuntimeError('boom')),
        }
        for name, feed in feeds.items():
            with self.subTest(name):
                self.assertIsNone(fill_nav._fees(PagedActivities(feed), {'c1': 'o1'}, self.SINCE))

    def one_crypto_order(self, feed):
        """Sync one filled crypto order (id o1) against ``feed`` and return the fee record of its sleeve's valuation."""
        c = sleeve('c', universe=('BTC/USD',))
        journal = {'sleeves': {}}
        value(journal, c, marks(**{'BTC/USD': 100000}), capital=10000, kind='crypto')
        journal['sleeves']['c'] = {'kind': 'crypto', 'notional': {'BTC/USD': 1000.0}}
        send(journal, 'c1', 'BTC/USD', 'buy', 1000.0, kind='crypto', price=100000)
        broker = PagedActivities(feed)
        broker.fill('c1', 0.01, 100000, oid='o1')
        sync(broker, journal)
        out = value(journal, c, marks(**{'BTC/USD': 100000}), capital=10000, kind='crypto', run='r2', account={'BTC/USD': 0.01})
        return out, journal['fill_book']['outbox'][-1]

    def test_a_truncated_read_leaves_the_order_on_the_labelled_estimate(self):
        with patch.object(fill_nav, 'FEE_PAGES', 3):  # o1's fee is on the first page, but the history goes on and on
            out, rec = self.one_crypto_order(lambda token, n: [cfee(i + 100 * n, 'o1' if (n, i) == (1, 0) else None) for i in range(100)])
        self.assertAlmostEqual(out['fill_nav'], 1 - 1000 * 25e-4 / 10000)
        self.assertEqual(rec['fee_basis'], ['schedule 25 bp'])

    def test_a_malformed_page_leaves_the_order_on_the_labelled_estimate(self):
        first = [cfee(i, 'o1' if i == 0 else None) for i in range(100)]  # o1's fee is on the first page
        out, rec = self.one_crypto_order(lambda token, n: first if n == 1 else {'message': 'x'})
        self.assertAlmostEqual(out['fill_nav'], 1 - 1000 * 25e-4 / 10000)
        self.assertEqual(rec['fee_basis'], ['schedule 25 bp'])


class Fees(unittest.TestCase):
    def setUp(self):
        self.c = sleeve('c', universe=('BTC/USD',))
        self.journal = {'sleeves': {}}
        value(self.journal, self.c, marks(**{'BTC/USD': 100000}), capital=10000, kind='crypto')
        self.journal['sleeves']['c'] = {'kind': 'crypto', 'notional': {'BTC/USD': 1000.0}}
        send(self.journal, 'c1', 'BTC/USD', 'buy', 1000.0, kind='crypto', price=100000)

    def test_reported_crypto_fee_is_charged(self):
        broker = Broker(activities=[{'activity_type': 'CFEE', 'order_id': 'o1', 'qty': '-0.000015', 'price': '100000', 'net_amount': '0'}])
        broker.fill('c1', 0.01, 100000, oid='o1')
        sync(broker, self.journal)
        out = value(self.journal, self.c, marks(**{'BTC/USD': 100000}), capital=10000, kind='crypto', run='r2', account={'BTC/USD': 0.01})
        self.assertAlmostEqual(out['fill_nav'], 1 - 1.5 / 10000)
        self.assertEqual(self.journal['fill_book']['outbox'][-1]['fee_basis'], ['reported'])

    def test_unreported_crypto_fee_uses_the_schedule(self):
        broker = Broker(activities=None)
        broker.fill('c1', 0.01, 100000, oid='o1')
        sync(broker, self.journal)
        out = value(self.journal, self.c, marks(**{'BTC/USD': 100000}), capital=10000, kind='crypto', run='r2', account={'BTC/USD': 0.01})
        self.assertAlmostEqual(out['fill_nav'], 1 - 1000 * 25e-4 / 10000)
        rec = self.journal['fill_book']['outbox'][-1]
        self.assertEqual(rec['fee_basis'], ['schedule 25 bp'])
        self.assertAlmostEqual(rec['fees'], 2.5)


class Inception(unittest.TestCase):
    def test_seeds_existing_sleeves_pro_rata_capped_at_targets(self):
        journal = {'sleeves': {'a': {'shares': {'SPY': 10}}, 'b': {'shares': {'SPY': 10, 'GLD': 5}}}}
        fill_nav.seed(journal, 'shares', {'SPY': 15, 'GLD': 8})  # GLD: 3 extra shares belong to no sleeve (a probe)
        books = journal['fill_book']['sleeves']
        self.assertEqual((books['a']['qty'], books['b']['qty']), ({'SPY': 7.5}, {'SPY': 7.5, 'GLD': 5.0}))
        out = value(journal, sleeve('a'), marks(SPY=100), account={'SPY': 15})
        self.assertEqual(out['fill_status'], 'inception')
        self.assertIn('seeded from account positions', out['fill_reason'])
        self.assertEqual(fill_nav.seed(journal, 'shares', {'SPY': 15}), [])  # once only

    def test_killed_sleeves_are_not_seeded(self):
        journal = {'sleeves': {'a': {'shares': {'SPY': 10}}}, 'killed': {'a': {}}}
        self.assertEqual(fill_nav.seed(journal, 'shares', {'SPY': 10}), [])


class Restart(unittest.TestCase):
    def test_records_survive_a_restart_and_a_repeated_key_counts_once(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
            journal = {'sleeves': {}, 'runs': []}
            a = sleeve('a')
            value(journal, a, marks(SPY=100), run='r1', model=1.0)
            journal['sleeves']['a'] = {'shares': {'SPY': 10}}
            send(journal, 'c1', 'SPY', 'buy', 10)
            live._save(journal)
            journal = live._journal()  # a restart: the book and its pending order come back from state.json
            self.assertIn('c1', journal['fill_book']['pending'])
            broker = Broker()
            broker.fill('c1', 10, 100)
            sync(broker, journal)
            value(journal, a, marks(SPY=110), run='r2', model=1.1, account={'SPY': 10})
            fill_nav.flush(journal, Path(tmp))  # crash before state.json: r2 is valued again after the restart
            journal = live._journal()
            sync(broker, journal)
            value(journal, a, marks(SPY=110), run='r2', model=1.1, account={'SPY': 10})
            live._save(journal)
            rows = fill_nav.read(Path(tmp))
            self.assertEqual([r['id'] for r in rows], ['r1:a', 'r2:a'])
            self.assertAlmostEqual(rows[-1]['fill_nav'], 1.1)
            self.assertEqual(rows[0]['inception'], rows[-1]['inception'])  # from the book, not from the reports
            for k in ('date', 'sleeve', 'config', 'model_nav', 'fill_nav', 'capital_flow', 'fees', 'status'):
                self.assertIn(k, rows[-1])
            lines = (Path(tmp) / fill_nav.LEDGER).read_text().splitlines()
            self.assertEqual(len(lines), 3)  # append-only: the repeat is kept on disk, read once


class LedgerFailure(unittest.TestCase):
    """Risk block on #137: a failed append to valuations.jsonl must never stop state.json from being saved, or the
    session re-runs (orders sent twice) and a fired stop fires again."""

    def setUp(self):
        from tests.trading.test_live import synthetic_panel
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(fill_nav, 'flush', side_effect=OSError('disk full'))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def saved(self):
        return json.loads((Path(self.tmp.name) / 'state.json').read_text())

    def test_session_is_saved_as_executed_and_not_sent_twice(self):
        from tests.trading.test_live import FakeAlpaca, experiment
        api = FakeAlpaca()
        exps = [experiment('ibs', 'ibs_reversion', ['SPY', 'QQQ'], {'entry': 0.2, 'exit': 0.8})]
        at = datetime(2026, 9, 24, 19, 40, tzinfo=timezone.utc)  # the close session, 15:40 New York
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=at)
            sent = len(api.orders)
            again = live.run(execute=True, now=at.replace(minute=42))
        self.assertTrue(sent)
        self.assertEqual(report['session'], 'close')
        self.assertIn(report['id'], [r['id'] for r in self.saved()['runs'] if r.get('executed')])
        self.assertEqual((again['status'], len(api.orders)), ('already_ran', sent))
        self.assertTrue(self.saved()['fill_book']['outbox'])  # kept for the next save to retry

    def test_fired_stop_is_saved(self):
        from tests.trading.test_live import FakeAlpaca
        api = FakeAlpaca(positions={'BTCUSD': 0.5})
        api.trades = {'BTC/USD': 80.0}
        journal = {'sleeves': {'btc': {'kind': 'crypto', 'notional': {'BTC/USD': 50.0}, 'marks': {'BTC/USD': 100.0}}}, 'runs': [],
                   'exits': {'btc': {'BTC/USD': {'entry_price': 100.0, 'entry_date': '2026-09-20', 'entry_atr': 5.0,
                                                 'running_high': 100.0, 'atr': 5.0, 'blocked': False}}}}
        rule = SimpleNamespace(trigger='intraday')
        with patch.object(live.exits, 'rule_for', return_value=rule), \
                patch.object(live.exits, 'evaluate', return_value=SimpleNamespace(exit=True, stop=90.0)):
            fired = live.check_intraday_stops(api, journal, datetime(2026, 9, 24, 15, 0, tzinfo=timezone.utc), True)
        self.assertEqual(len(fired), 1)
        self.assertEqual(len(api.orders), 1)
        self.assertTrue(self.saved()['exits']['btc']['BTC/USD']['blocked'])

    def test_retry_queue_is_capped(self):
        fb = {'outbox': []}
        for i in range(fill_nav.OUTBOX_MAX + 5):
            fill_nav._queue(fb, {'id': str(i)})
        self.assertEqual(len(fb['outbox']), fill_nav.OUTBOX_MAX)
        self.assertEqual(fb['outbox'][0]['id'], '5')

    def test_a_retried_batch_is_read_once(self):
        journal = {'fill_book': {'outbox': [{'id': 'r1:a', 'sleeve': 'a', 'at': 't1'}]}}
        self.patches[-1].stop()  # the real flush for this one
        try:
            fill_nav.flush({'fill_book': {'outbox': list(journal['fill_book']['outbox'])}}, Path(self.tmp.name))
            fill_nav.flush(journal, Path(self.tmp.name))  # the same batch again after a partial failure
        finally:
            self.patches[-1].start()
        self.assertEqual([r['id'] for r in fill_nav.read(Path(self.tmp.name))], ['r1:a'])
        self.assertEqual(journal['fill_book']['outbox'], [])


class Serving(unittest.TestCase):
    def test_alpha_serves_model_and_fill_series_with_divergence(self):
        recs = [{'id': 'r1:a', 'at': 't1', 'sleeve': 'a', 'model_nav': 1.0, 'fill_nav': 1.0, 'divergence': 0.0,
                 'status': 'inception', 'inception': 't1'},
                {'id': 'r2:a', 'at': 't2', 'sleeve': 'a', 'model_nav': 1.1, 'fill_nav': None, 'divergence': None,
                 'status': 'unavailable', 'reason': 'order c1 still new', 'inception': 't1'},
                {'id': 'r3:a', 'at': 't3', 'sleeve': 'a', 'model_nav': 1.1, 'fill_nav': 1.05, 'divergence': 0.05,
                 'status': 'reconciled', 'inception': 't1', 'fees_total': 1.2}]
        v = fill_nav.history(recs)['a']
        ff = alphas.fill_forward(v)
        self.assertEqual(ff['series'], [['t1', 0.0], ['t2', None], ['t3', 0.05]])
        self.assertEqual((ff['basis'], ff['available_n'], ff['n'], ff['pnl'], ff['since']), ('fill', 2, 3, 0.05, 't1'))
        self.assertEqual(alphas.divergence(v)['latest'], 0.05)
        self.assertEqual(ff['fill_nav'], [['t1', 1.0], ['t2', None], ['t3', 1.05]])  # the level the series is read from
        row = alphas.sleeve_alpha('a', spec={'tier': 'promoted', 'allocation': 0.1}, killed=None, sleeve={'nav': 1.1, 'peak': 1.1},
                                  history={'nav': [['t1', 1.0], ['t3', 1.1]]}, row=None, items=[], plan=None, hedge_value=None,
                                  now=datetime(2026, 9, 26, tzinfo=timezone.utc), valuation=v)
        self.assertEqual((row['forward']['basis'], set(row['risk'])), ('model', {'drawdown', 'kill', 'kill_level', 'kill_basis', 'used', 'as_of', 'live'}))
        self.assertIsNone(row['risk']['kill_level'])  # no kill rule, no level
        ruled = alphas.sleeve_alpha('a', spec={'tier': 'promoted', 'allocation': 0.1, 'kill': -0.2}, killed=None, sleeve={'nav': 1.0, 'peak': 1.25},
                                    history={'nav': [['t1', 1.0], ['t3', 1.1]]}, row=None, items=[], plan=None, hedge_value=None,
                                    now=datetime(2026, 9, 26, tzinfo=timezone.utc), valuation=v)['risk']
        self.assertEqual((ruled['drawdown'], ruled['kill_level']), (-0.2, 1.0))  # the page draws the served level: peak x (1 + kill)
        self.assertIsNone(row['risk']['live'])  # critic round 3, rank 12: no kill rule and no Alpaca read, so no estimate
        self.assertEqual(row['forward_fill']['status'], 'reconciled')
        self.assertEqual(row['divergence']['series'][1], ['t2', None])

    def test_pnl_carries_its_own_date_and_the_status_is_the_latest_records(self):
        # #138 item 3 (UI_SPEC `forward_fill`): pnl is the last *available* point and pnl_at its time; status and reason
        # are the latest record's. A stale pnl keeps its older date, never the latest record's; both are null together.
        def rec(i, nav, status, reason=None):
            return {'id': f'r{i}:a', 'at': f't{i}', 'sleeve': 'a', 'model_nav': 1.0, 'fill_nav': nav, 'status': status,
                    'reason': reason, 'inception': 't1'}
        flat, up = rec(1, 1.0, 'inception', 'new sleeve, starts flat'), rec(2, 1.02, 'reconciled')
        gap, gap2 = rec(3, None, 'unavailable', 'order c1 still new'), rec(4, None, 'unavailable', 'order c2 still new')
        revived = {**rec(5, 1.0, 'inception', 'revived after the kill'), 'inception': 't5'}
        cases = [([flat], (0.0, 't1', 'inception', 'new sleeve, starts flat')),
                 ([flat, up], (0.02, 't2', 'reconciled', None)),
                 ([flat, up, gap, gap2], (0.02, 't2', 'unavailable', 'order c2 still new')),  # stale: dated t2, not t4
                 ([flat, up, gap, revived], (0.0, 't5', 'inception', 'revived after the kill')),  # the current epoch only
                 ([rec(1, None, 'unavailable', 'no mark for BTC/USD')], (None, None, 'unavailable', 'no mark for BTC/USD')),
                 ([], (None, None, 'unavailable', 'no valuation records yet'))]
        for records, want in cases:
            with self.subTest(n=len(records), last=records[-1]['status'] if records else None):
                ff = alphas.fill_forward(fill_nav.history(records).get('a'))
                self.assertEqual((ff['pnl'], ff['pnl_at'], ff['status'], ff['reason']), want)
        failed = alphas.fill_forward(None, error='disk gone')
        self.assertEqual((failed['pnl'], failed['pnl_at'], failed['status'], failed['reason']),
                         (None, None, 'unavailable', 'valuation records unreadable: disk gone'))

    def test_the_fill_nav_is_broker_confirmed_only_when_no_input_is_estimated(self):
        # #162 review: broker fills do not make every derived component confirmed. A pro-rata seed or a scheduled fee
        # makes the series modelled, with the reason; reported fees keep it broker-confirmed. An equity fee booked as
        # 0 (``commission-free``, before #2826) is modelled until the catch-up line lands (FeeCatchUp).
        base = [{'id': 'r1:a', 'at': '2026-09-24T20:00:00+00:00', 'sleeve': 'a', 'model_nav': 1.0, 'fill_nav': 1.0, 'status': 'inception',
                 'reason': 'new sleeve, starts flat', 'inception': 't1'},
                {'id': 'r2:a', 'at': '2026-09-25T20:00:00+00:00', 'sleeve': 'a', 'model_nav': 1.01, 'fill_nav': 1.0, 'status': 'reconciled',
                 'fee_basis': ['reported', 'reported-activity']}]
        now = datetime(2026, 9, 26, tzinfo=timezone.utc)
        ff = alphas.fill_forward(fill_nav.history(base)['a'], now=now)
        self.assertEqual((ff['meta']['basis'], ff['estimated']), ('broker-confirmed', []))
        self.assertNotIn('basis_reason', ff['meta'])
        est = base[:1] + [dict(base[1], fee_basis=['reported', 'schedule 25 bp'])]
        ff = alphas.fill_forward(fill_nav.history(est)['a'], now=now)
        self.assertEqual(ff['meta']['basis'], 'modelled')
        self.assertEqual(ff['meta']['basis_reason'], 'fees estimated (schedule 25 bp) on 1 valuation: the account reported none')
        seeded = [dict(base[0], reason='seeded from account positions pro rata by targets')] + base[1:]
        ff = alphas.fill_forward(fill_nav.history(seeded)['a'], now=now)
        self.assertEqual((ff['meta']['basis'], ff['estimated']), ('modelled', ['inception holdings allocated pro rata from account positions, not filled']))
        # A new epoch (revived after a kill) starts clean: the old epoch's estimates do not carry into it.
        revived = est + [dict(base[0], id='r9:a', at='2026-09-26T20:00:00+00:00', inception='t9')]
        self.assertEqual(alphas.fill_forward(fill_nav.history(revived)['a'], now=now)['meta']['basis'], 'broker-confirmed')

    def test_no_records_is_unavailable_not_zero(self):
        ff = alphas.fill_forward(None)
        self.assertEqual((ff['status'], ff['pnl'], ff['series']), ('unavailable', None, []))

    def test_a_revived_sleeve_starts_a_new_series(self):
        recs = [{'id': 'r1:a', 'at': 't1', 'sleeve': 'a', 'fill_nav': 1.0, 'status': 'inception', 'inception': 't1'},
                {'id': 'r2:a', 'at': 't2', 'sleeve': 'a', 'fill_nav': 0.7, 'status': 'reconciled', 'inception': 't1'},
                {'id': 'r9:a', 'at': 't9', 'sleeve': 'a', 'fill_nav': 1.0, 'status': 'inception', 'inception': 't9'}]
        v = fill_nav.history(recs)['a']
        self.assertEqual((v['fill'], v['inception']), ([['t9', 1.0]], 't9'))


class EquitySessions(unittest.TestCase):
    """The real equity ``_plan`` with a broker that fills every order at its own price: the fill NAV marks the filled
    shares from the fill price, the model NAV the targets from the previous close; a stale day is unavailable."""

    def test_two_sessions_and_a_stale_day(self):
        import numpy as np
        from tests.trading.test_live import FillingAlpaca, experiment

        def panel_until(end):
            def panel(symbols, refresh=False):
                idx = pd.bdate_range('2020-01-01', end)
                rng = np.random.default_rng(0)
                close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0.0004, 0.01, (len(idx), len(symbols))), axis=0), idx, symbols)
                return {'open': close, 'high': close * 1.01, 'low': close * 0.99, 'close': close, 'volume': close * 0 + 1e6}
            return panel

        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        api, journal = FillingAlpaca(), {'sleeves': {}, 'runs': []}
        days = [('2026-09-24', '2026-09-23', '2026-09-23'), ('2026-09-25', '2026-09-24', '2026-09-24'),
                ('2026-09-28', '2026-09-25', '2026-09-25'),
                ('2026-09-29', '2026-09-28', '2026-09-25')]  # the last session's data stops a day early: stale
        out = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)), \
                patch.object(live, 'passing', return_value=exps), patch.object(live, 'explain', return_value={}):
            for day, prev, end in days:
                now = datetime.fromisoformat(f'{day}T14:05:00+00:00')
                api.clock = now
                with patch.object(live.data, 'panel', panel_until(end)):
                    out.append(live._plan(api, journal, 'open', day, pd.Timestamp(prev), now, f'{day}-open', True))
                live._save(journal)
            rows = fill_nav.read(Path(tmp))
        first, bought_day, second, stale = (r['sleeves']['trend'] for r in out)
        self.assertEqual(first['fill_status'], 'inception')
        self.assertEqual((bought_day['fill_status'], bought_day['fill_nav']), ('reconciled', 1.0))  # nothing held yet
        self.assertEqual(second['fill_status'], 'reconciled')
        closes = panel_until('2026-09-25')(['SPY', 'GLD'])['close']
        bought = {o['symbol']: float(o['qty']) for o in api.orders if o['client_order_id'].startswith('lab-2026-09-25')}
        self.assertTrue(bought)
        pnl = sum(q * (closes[s].iloc[-1] - api.fill_price) for s, q in bought.items())
        self.assertAlmostEqual(second['fill_nav'], 1 + pnl / first['capital'], places=9)
        self.assertAlmostEqual(second['divergence'], second['nav'] - second['fill_nav'], places=7)
        self.assertEqual(stale['skipped'], 'stale_data')
        self.assertEqual([(r['status'], r['model_nav'], r['fill_nav']) for r in rows][-1], ('unavailable', None, None))
        self.assertIn('stale data', rows[-1]['reason'])
        self.assertEqual(len(rows), 4)
        self.assertNotAlmostEqual(second['fill_nav'], second['nav'])  # filled at 200.4, not at the previous close


if __name__ == '__main__':
    unittest.main()
