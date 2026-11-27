"""The crypto venue's order census (lab/accounting/venue_census.py, #2839): receipted cursor walks of Bybit's own order
record through the venue adapter, one file per UTC day, the judgement of a settled day's Bybit attempts
(``fill_splits.jsonl`` lines naming ``venue: bybit``) and its place in the kept verdict
(``reconcile.record_settled_day``). Replies are the documented shapes in
``tests/fixtures/venues/bybit_order_record_documented.json``; nothing touches the network."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from lab.accounting import reconcile as R, venue_census as V
from lab.venues import LiveTradingRefused, Unsupported
from lab.venues.ccxt_venue import CcxtVenue

ROOT = Path(__file__).resolve().parents[2]
DOC = json.loads((ROOT / 'tests' / 'fixtures' / 'venues' / 'bybit_order_record_documented.json').read_text())
START, END = '2026-11-20T00:01:00Z', '2026-11-21T00:01:00Z'  # the settled day's window
READ = datetime(2026, 11, 21, 0, 2, tzinfo=timezone.utc)  # the day's read, right after the next opening snapshot


class Venue:
    """The adapter as the census uses it: ``configured`` and ``order_record_page`` only, serving the fixture's pages
    by cursor. Any order method would be an AttributeError."""
    configured = True

    def __init__(self, history=None, realtime=None, fail=None):
        self.pages = {V.HISTORY: list(history or DOC['history_pages']), V.REALTIME: list(realtime or DOC['realtime_pages'])}
        self.fail, self.calls = fail, []

    def order_record_page(self, endpoint, params):
        self.calls.append((endpoint, dict(params)))
        if self.fail:
            raise self.fail
        pages = self.pages[endpoint]
        i = 0 if 'cursor' not in params else 1 + [p['result']['nextPageCursor'] for p in pages].index(params['cursor'])
        reply = pages[i]
        return reply, json.dumps(reply, separators=(',', ':')).encode()


def line(cid, at, order_id=None, venue='bybit', **kw):
    return json.dumps({'schema': 1, 'cid': cid, 'submitted_at': at, 'order_id': order_id, 'venue': venue,
                       'symbol': kw.pop('symbol', 'BTC/USD'), 'side': kw.pop('side', 'buy'), 'status': kw.pop('status', 'new'), **kw})


ATTEMPTS = [
    line('lab-2026-11-20-crypto-0010-BTCUSD', '2026-11-20T00:10:05Z', '1000000000000000001'),  # found by its client id
    line(DOC['long_cid'], '2026-11-20T00:10:07Z', '1000000000000000002', symbol='SOL/USD'),  # found by the hashed client id
    line('lab-2026-11-20-stop-ETHUSD', '2026-11-20T15:00:00Z', '1000000000000000004', symbol='ETH/USD', side='sell'),  # open
    line('lab-2026-11-20-raised-BTCUSD', '2026-11-20T16:00:00Z', None, submit_error='RequestTimeout: bybit'),  # raised, absent
    line('lab-2026-11-20-equity-SPY', '2026-11-20T14:30:00Z', '6b1e0c1a-1111-4c4c-9a9a-000000000001', venue='alpaca',
         symbol='SPY'),  # Alpaca's: not this census's
]
MISSING = line('lab-2026-11-20-crypto-1800-ETHUSD', '2026-11-20T18:00:00Z', '1000000000000000099', symbol='ETH/USD')


class Census(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.root, self.splits = self.tmp / 'venue_orders' / 'bybit', self.tmp / 'fill_splits.jsonl'
        V._LAST_TRY.clear()

    def write(self, *lines):
        self.splits.write_text('\n'.join(lines) + '\n')

    def began(self, at='2026-11-19T00:02:00.000Z'):
        """The census began before the judged day (its first read was the day before)."""
        (self.root / V.SINCE_FILE).write_text(json.dumps({'venue': 'bybit', 'since': at}))

    def read(self, now=READ, venue=None):
        return V.daily(now, self.root, venue or Venue())

    def test_the_read_walks_both_endpoints_by_cursor_and_keeps_receipted_bytes_once_a_day(self):
        got = self.read()
        self.assertEqual(got['walks'], {V.REALTIME: {'status': 'terminated', 'pages': 1},
                                        V.HISTORY: {'status': 'terminated', 'pages': 2}})
        self.assertEqual((got['as_of'], got['read_start']), ('2026-11-21T00:02:00.000Z', '2026-11-18T00:02:00.000Z'))
        hist = [r['params'] for r in got['receipts'] if r['endpoint'] == V.HISTORY]
        self.assertEqual(hist[1]['cursor'], DOC['history_pages'][0]['result']['nextPageCursor'])
        self.assertEqual(hist[0]['endTime'] - hist[0]['startTime'], int(V.SPAN.total_seconds() * 1000))
        self.assertEqual(len(V._rows(got)), 4)
        self.assertEqual(json.loads((self.root / V.SINCE_FILE).read_text())['since'], got['as_of'])
        again = Venue()  # the day has its file: no second read
        self.assertEqual(self.read(READ + timedelta(hours=3), again)['as_of'], got['as_of'])
        self.assertEqual(again.calls, [])

    def test_a_venue_outage_leaves_no_file_raises_nothing_and_is_retried_later(self):
        with self.assertLogs(V.log, 'WARNING') as logged:
            self.assertIsNone(self.read(venue=Venue(fail=RuntimeError('bybit 10016: service unavailable'))))
        self.assertIn('10016', logged.output[0])
        self.assertFalse(self.root.exists())  # neither the day's file nor the census start
        self.assertIsNone(self.read(READ + timedelta(minutes=5)))  # within RETRY: not asked again
        self.assertIsNotNone(self.read(READ + V.RETRY))

    def test_nothing_is_read_while_the_crypto_venue_is_not_bybit(self):
        with patch('lab.trading.live.CRYPTO_VENUE', 'alpaca'), patch('lab.venues.get') as get:
            self.assertIsNone(V.daily(READ, self.root))
        get.assert_not_called()

    def test_a_bybit_attempt_missing_from_bybits_record_is_reported_for_its_day(self):
        """The acceptance test of #2839: an accepted Bybit attempt that a complete read taken within 24 hours does not
        hold is ``attempt_missing``, named; the found ones, the raise the venue agrees with, the probe and Alpaca's
        attempt are not findings."""
        self.read()
        self.began()
        self.write(*ATTEMPTS, MISSING)
        src = V.judge(START, END, self.splits, self.root)
        self.assertEqual((src['status'], src['reason']), ('partial', 'attempt_missing:1'))
        self.assertEqual([m['cid'] for m in src['missing']], ['lab-2026-11-20-crypto-1800-ETHUSD'])
        self.assertEqual((src['attempts'], src['found'], src['raised_absent'], src['unrecorded']), (5, 3, 1, 1))
        self.write(*ATTEMPTS)
        src = V.judge(START, END, self.splits, self.root)
        self.assertEqual((src['status'], src['reason'], src['as_of'], src['file']),
                         ('complete', None, '2026-11-21T00:02:00.000Z', '2026-11-21.json'))

    def test_an_attempt_older_than_bybits_24_hour_window_for_unfilled_orders_is_not_called_missing(self):
        """Bybit serves a cancelled order with no fill for 24 hours: a read taken later proves nothing about it."""
        self.read(READ + timedelta(days=1))  # the only read is a day late (the day-after read failed)
        self.began()
        self.write(*ATTEMPTS, MISSING)
        src = V.judge(START, END, self.splits, self.root)
        self.assertEqual((src['status'], src['reason'], src['missing']), ('partial', 'beyond_retention:1', []))

    def test_an_incomplete_walk_or_no_read_is_never_complete(self):
        self.write(*ATTEMPTS)
        self.read(datetime(2026, 11, 19, 23, 1, tzinfo=timezone.utc))  # read before the window ended: not its evidence
        self.began()
        src = V.judge(START, END, self.splits, self.root)
        self.assertEqual(src['status'], 'unavailable')
        self.assertIn('no bybit order census read at or after the window end', src['reason'])
        V._LAST_TRY.clear()
        endless = Venue(history=[DOC['history_pages'][0]] * 2)
        endless.pages[V.HISTORY][1] = DOC['history_pages'][0]  # the cursor never advances
        self.read(READ, endless)
        self.write(*ATTEMPTS, MISSING)
        src = V.judge(START, END, self.splits, self.root)
        self.assertEqual(src['status'], 'partial')
        self.assertIn('read_incomplete:', src['reason'])

    def test_a_stored_read_that_does_not_match_its_receipts_is_not_evidence(self):
        self.read()
        p = self.root / '2026-11-21.json'
        d = json.loads(p.read_text())
        sha = next(k for k, body in d['bodies'].items() if 'Filled' in body)
        d['bodies'][sha] = d['bodies'][sha].replace('Filled', 'Cancelled')
        p.write_text(json.dumps(d))
        self.began()
        self.write(*ATTEMPTS)
        src = V.judge(START, END, self.splits, self.root)
        self.assertEqual(src['status'], 'unavailable')
        self.assertIn('1 stored read(s) do not match their receipts', src['reason'])

    def test_a_raise_the_venue_holds_an_order_for_is_a_finding(self):
        self.read()
        self.began()
        self.write(line('lab-2026-11-20-crypto-0010-BTCUSD', '2026-11-20T00:10:05Z', None, submit_error='RequestTimeout'))
        src = V.judge(START, END, self.splits, self.root)
        self.assertEqual((src['status'], src['raised_but_at_venue']), ('partial', ['lab-2026-11-20-crypto-0010-BTCUSD']))

    def test_no_attempt_record_is_unavailable_and_a_day_before_the_census_began_is_not_judged(self):
        self.read()
        self.began()
        self.assertEqual(V.judge(START, END, self.splits, self.root)['reason'].split(':')[0], 'attempts_not_supplied')
        self.write(*ATTEMPTS)
        self.assertIsNone(V.judge('2026-11-18T00:01:00Z', '2026-11-19T00:01:00Z', self.splits, self.root))
        self.assertIsNone(V.judge(START, END, self.splits, self.tmp / 'never-read'))


class InTheKeptVerdict(unittest.TestCase):
    """``reconcile._with_venue``: the census is its own source of the settled day's verdict from the day it began."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.root, self.splits = self.tmp / 'venue_orders' / 'bybit', self.tmp / 'fill_splits.jsonl'
        V._LAST_TRY.clear()
        V.daily(READ, self.root, Venue())
        (self.root / V.SINCE_FILE).write_text(json.dumps({'venue': 'bybit', 'since': '2026-11-19T00:02:00.000Z'}))
        self.rec = {'day': '2026-11-20', 'window': {'start': START, 'end': END}, 'status': 'complete', 'clean': True,
                    'cash': {'status': 'complete', 'balanced': True}, 'sources': {'orders': {'status': 'complete', 'reason': None}}}

    def test_report_only_a_partial_or_unavailable_census_leaves_status_and_clean_as_they_were(self):
        """Risk review of #3641: while ``GATES_CLEAN`` is off the verdict shows the source and its detail, and the day's
        ``status``, ``clean`` and blockers are exactly what they are without it."""
        self.assertFalse(V.GATES_CLEAN)
        self.splits.write_text('\n'.join([*ATTEMPTS, MISSING]) + '\n')
        rec = R._with_venue(self.rec, self.splits, self.root)
        self.assertEqual((rec['status'], rec['clean']), ('complete', True))
        self.assertEqual(rec['sources'][V.KEY], {'status': 'partial', 'reason': 'attempt_missing:1'})
        self.assertEqual(rec['venue_orders']['missing'][0]['cid'], 'lab-2026-11-20-crypto-1800-ETHUSD')
        unclean = {**self.rec, 'status': 'partial', 'clean': False, 'cash': {'status': 'partial'}}
        rec = R._with_venue(unclean, self.splits, self.tmp / 'no-read')  # no census read: no since, not judged
        self.assertIs(rec, unclean)
        (self.tmp / 'no-read').mkdir()
        (self.tmp / 'no-read' / V.SINCE_FILE).write_text((self.root / V.SINCE_FILE).read_text())
        rec = R._with_venue(unclean, self.splits, self.tmp / 'no-read')
        self.assertEqual(rec['sources'][V.KEY]['status'], 'unavailable')
        self.assertEqual((rec['status'], rec['clean']), ('partial', False))
        self.assertEqual(R.day_blockers(rec), ['cash:partial'])  # the report-only source blocks nothing
        with patch.object(V, 'judge', side_effect=RuntimeError('boom')):
            rec = R._with_venue(self.rec, self.splits, self.root)
        self.assertEqual((rec['status'], rec['clean']), ('complete', True))
        self.assertEqual(rec['sources'][V.KEY]['reason'], 'venue_census_failed: RuntimeError: boom')

    def test_gating_on_a_missing_bybit_attempt_makes_the_day_partial_and_not_clean(self):
        self.splits.write_text('\n'.join([*ATTEMPTS, MISSING]) + '\n')
        with patch.object(V, 'GATES_CLEAN', True):
            rec = R._with_venue(self.rec, self.splits, self.root)
            self.assertEqual((rec['status'], rec['clean']), ('partial', False))
            self.assertEqual(rec['sources'][V.KEY], {'status': 'partial', 'reason': 'attempt_missing:1'})
            self.assertEqual(R.day_blockers(rec), ['source:bybit_orders:partial'])
            self.splits.write_text('\n'.join(ATTEMPTS) + '\n')
            rec = R._with_venue(self.rec, self.splits, self.root)
            self.assertEqual((rec['status'], rec['clean'], rec['venue_orders']['found']), ('complete', True, 3))
            with patch.object(V, 'judge', side_effect=RuntimeError('boom')):
                rec = R._with_venue(self.rec, self.splits, self.root)
            self.assertEqual((rec['status'], rec['clean']), ('unavailable', False))

    def test_a_day_before_the_census_began_keeps_its_verdict(self):
        early = {**self.rec, 'window': {'start': '2026-11-18T00:01:00Z', 'end': '2026-11-19T00:01:00Z'}}
        self.assertIs(R._with_venue(early, self.splits, self.root), early)


OKX = [line('lab-2026-11-20-crypto-0010-BTCUSD-okx', '2026-11-20T00:10:05Z', '2000000000000000001', venue='okx'),
       line('lab-2026-11-20-crypto-0010-BTCUSD-okx', '2026-11-20T00:10:05Z', '2000000000000000001', venue='okx'),  # resent: one
       line('lab-2026-11-20-raised-ETHUSD-okx', '2026-11-20T16:00:00Z', None, venue='okx', submit_error='RequestTimeout: okx'),
       line('lab-2026-11-21-crypto-0010-BTCUSD-okx', '2026-11-21T00:10:05Z', '2000000000000000003', venue='okx')]  # next day


class UncheckedVenues(unittest.TestCase):
    """#3644: a day with attempts on a venue no census reads (OKX demo with ``CRYPTO_VENUE=okx``) carries the count on its
    kept verdict and is never clean; a Bybit-only or Alpaca-only day is kept exactly as before."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.root, self.splits, self.kept = self.tmp / 'venue_orders' / 'bybit', self.tmp / 'fill_splits.jsonl', self.tmp / 'rec'
        V._LAST_TRY.clear()
        V.daily(READ, self.root, Venue())
        (self.root / V.SINCE_FILE).write_text(json.dumps({'venue': 'bybit', 'since': '2026-11-19T00:02:00.000Z'}))
        self.rec = {'day': '2026-11-20', 'window': {'start': START, 'end': END}, 'status': 'complete', 'clean': True,
                    'recorded_at': '2026-11-21T00:05:00.000Z', 'cash': {'status': 'complete', 'balanced': True},
                    'positions': {'unsolved': []}, 'orders': {'status': 'complete', 'balanced': True},
                    'sources': {'orders': {'status': 'complete', 'reason': None}}}

    def keep(self, lines):
        self.splits.write_text('\n'.join(lines) + '\n')
        out = {'sources': {'closing': {'status': 'complete'}}, 'window': self.rec['window']}
        with patch.object(R, 'view_closed_day', return_value=out), patch.object(R, '_record', return_value=dict(self.rec)):
            return R.record_settled_day(now=READ + timedelta(minutes=5), root=self.kept, venue_dir=self.root, splits=self.splits)

    def test_okx_attempts_are_counted_unchecked_and_the_day_is_not_clean(self):
        rec = self.keep([*ATTEMPTS, *OKX])
        self.assertEqual(rec['unchecked_orders'], {
            'n': 2, 'by_venue': {'okx': 2}, 'checked_venues': ['alpaca', 'bybit'],
            'reason': '2 order attempt(s) on okx that no census reads (checked: alpaca, bybit); the day is not clean until one does'})
        self.assertEqual((rec['status'], rec['clean']), ('complete', False))
        self.assertEqual(R.day_blockers(rec), ['orders_unchecked:okx'])
        self.assertEqual(json.loads((self.kept / '2026-11-20.json').read_text()), rec)
        self.assertIsNone(R.last_clean_day(self.kept))
        self.assertEqual(R.record_history(self.kept, now=READ)['weeks'][0]['clean_days'], 0)
        # a late fee row never settles it: nothing checked those orders
        owed = {**rec, 'cash': {'status': 'complete', 'balanced': False, 'residual': -0.25}}
        fee = {'id': 'f1', 'at': '2026-11-20T12:00:00Z', 'observed_at': '2026-11-23T00:05:00Z', 'valuation': 'cash',
               'cost_usd': 0.25}
        self.assertIsNone(R._settle(owed, [fee], READ + timedelta(days=3)))
        self.assertFalse(R._settleable(owed))
        self.assertIsNotNone(R._settle({k: v for k, v in owed.items() if k != 'unchecked_orders'} | {'clean': False},
                                       [fee], READ + timedelta(days=3)))  # the same day without them would settle

    def test_bybit_only_and_alpaca_only_days_are_unchanged(self):
        bybit_only = [a for a in ATTEMPTS if '"venue": "alpaca"' not in a]
        alpaca_only = [a for a in ATTEMPTS if '"venue": "alpaca"' in a]
        for lines in (bybit_only, alpaca_only, [*ATTEMPTS, OKX[-1]]):  # an OKX attempt outside the window counts nothing
            self.splits.write_text('\n'.join(lines) + '\n')
            self.assertIs(R._with_unchecked(self.rec, self.splits), self.rec)
            rec = self.keep(lines)
            self.assertNotIn('unchecked_orders', rec)
            self.assertEqual((rec['status'], rec['clean']), ('complete', True))
            (self.kept / '2026-11-20.json').unlink()
        self.assertEqual(R.unchecked_attempts(START, END, self.tmp / 'absent.jsonl'), None)  # absent is not empty
        self.assertIs(R._with_unchecked(self.rec, self.tmp / 'absent.jsonl'), self.rec)


class AdapterRead(unittest.TestCase):
    """``CcxtVenue.order_record_page``: one GET of Bybit's order record with its exact bytes; nothing else."""

    def venue(self, reply, venue='bybit', env=None, host='https://api-demo.bybit.com'):
        ex = MagicMock()
        ex.has = {}
        ex.urls = {'api': {'private': host}}
        getter = MagicMock(return_value=reply)

        def call(params):
            ex.last_http_response = json.dumps(reply)
            return getter(params)
        ex.private_get_v5_order_history = call
        ex.private_get_v5_order_realtime = call
        return CcxtVenue(venue, env=env, kind='spot', keys={'apiKey': 'k', 'secret': 's', 'password': 'p'}, exchange=ex), ex, getter

    def test_the_page_comes_back_with_the_bytes_the_venue_sent_and_no_order_call(self):
        reply = DOC['history_pages'][1]
        v, ex, getter = self.venue(reply)
        got, body = v.order_record_page(V.HISTORY, {'category': 'spot', 'limit': 50})
        self.assertEqual((got, body), (reply, json.dumps(reply).encode()))
        getter.assert_called_once_with({'category': 'spot', 'limit': 50})
        for name in ('create_order', 'cancel_order', 'edit_order', 'cancel_all_orders'):
            getattr(ex, name).assert_not_called()

    def test_an_error_reply_another_venue_or_mainnet_is_refused(self):
        v, _, _ = self.venue({'retCode': 10002, 'retMsg': 'invalid request, please check your server timestamp'})
        with self.assertRaisesRegex(RuntimeError, '10002'):
            v.order_record_page(V.HISTORY, {'category': 'spot'})
        with self.assertRaises(Unsupported):
            self.venue({}, venue='okx')[0].order_record_page(V.HISTORY, {})
        with self.assertRaises(Unsupported):
            self.venue({})[0].order_record_page('/v5/order/create', {})
        with self.assertRaises((LiveTradingRefused, Unsupported)):
            self.venue({}, env='live')[0].order_record_page(V.HISTORY, {})
        v, _, getter = self.venue({'retCode': 0}, host='https://api.bybit.com')  # a demo env on the mainnet host
        with self.assertRaises(LiveTradingRefused):
            v.order_record_page(V.HISTORY, {})
        getter.assert_not_called()


if __name__ == '__main__':
    unittest.main()
