import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.trading import live
from lab.scanners import tokenized
from tests.trading.test_live import FakeAlpaca, experiment, synthetic_panel


class TokenizedGapExecutionTest(unittest.TestCase):
    """Test tokenized stock overnight gap execution on Alpaca paper."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(live, 'STATE_DIR', Path(self.tmp.name)),
            patch.object(live.data, 'panel', synthetic_panel),
            patch.object(live, 'crypto_buy_holds', return_value={}),
        ]
        for p in self.patches:
            p.start()
        self.exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50}, 0.5)]

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_refresh_tokenized_gap_sleeve_generates_orders(self):
        api = FakeAlpaca()
        journal = {'sleeves': {}}
        now = datetime(2026, 11, 6, 14, 30, tzinfo=timezone.utc)  # 09:30 AM New York

        mock_signals = {
            'composite_direction': 'bullish',
            'composite_confidence': 'high',
            'summary_line': 'Overnight tokenized equities indicate BULLISH bias',
            'execution_candidates': [
                {
                    'symbol': 'NVDA',
                    'side': 'buy',
                    'qty': 20,
                    'mark_price': 140.0,
                    'gap_bp': 85.0,
                    'conviction': 'high',
                    'stop_loss_price': 136.0,
                    'take_profit_price': 148.0,
                },
                {
                    'symbol': 'TSLA',
                    'side': 'buy',
                    'qty': 15,
                    'mark_price': 250.0,
                    'gap_bp': 62.0,
                    'conviction': 'high',
                    'stop_loss_price': 240.0,
                    'take_profit_price': 270.0,
                },
            ],
            'symbols': {
                'NVDA': {'overnight_gap_bp': 85.0},
                'TSLA': {'overnight_gap_bp': 62.0},
            },
        }

        with patch.object(tokenized, 'gap_signals', return_value=mock_signals):
            res = live.refresh_tokenized_gap_sleeve(api, journal, 100000.0, now)

        self.assertEqual(res['candidates'], 2)
        self.assertIn('NVDA', res['shares'])
        self.assertIn('TSLA', res['shares'])
        self.assertGreater(res['shares']['NVDA'], 0)
        self.assertGreater(res['shares']['TSLA'], 0)
        self.assertIn(live.TOKENIZED_GAP_SLEEVE, journal['sleeves'])
        sleeve = journal['sleeves'][live.TOKENIZED_GAP_SLEEVE]
        self.assertEqual(sleeve['shares'], res['shares'])
        self.assertGreater(sleeve['capital'], 0)

    def test_with_the_ceiling_off_a_name_is_still_bounded_by_the_default_constant(self):
        # #2031: MAX_ORDER_NOTIONAL_USD=off (tests/__init__.py) leaves no order ceiling, and the sleeve's per-name bound
        # falls back to live.ORDER_CEILING_DEFAULT, the one constant, not a second 25000.0 literal
        signals = {'summary_line': 'gap', 'execution_candidates': [
            {'symbol': 'NVDA', 'side': 'buy', 'mark_price': 100.0, 'gap_bp': 85.0, 'conviction': 'high'}]}
        with patch.object(tokenized, 'gap_signals', return_value=signals), patch.object(live, 'ORDER_CEILING_DEFAULT', 1000.0), \
                patch.dict(os.environ, {live.ORDER_CEILING_VAR: 'off'}):
            res = live.refresh_tokenized_gap_sleeve(FakeAlpaca(), {'sleeves': {}}, 1_000_000.0,
                                                    datetime(2026, 11, 6, 14, 30, tzinfo=timezone.utc))
        self.assertEqual(res['shares'], {'NVDA': 10})  # min(5% of $1M, $1,000) / $100

    def test_open_session_includes_tokenized_orders_in_plan(self):
        api = FakeAlpaca()
        now = datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc)  # 10:05 New York

        mock_signals = {
            'composite_direction': 'bullish',
            'composite_confidence': 'high',
            'summary_line': 'Overnight tokenized equities indicate BULLISH bias',
            'execution_candidates': [
                {
                    'symbol': 'NVDA',
                    'side': 'buy',
                    'qty': 10,
                    'mark_price': 150.0,
                    'gap_bp': 75.0,
                    'conviction': 'high',
                    'stop_loss_price': 145.0,
                    'take_profit_price': 160.0,
                }
            ],
            'symbols': {'NVDA': {'overnight_gap_bp': 75.0}},
        }

        with patch.object(live, 'Alpaca', return_value=api), \
             patch.object(live, 'passing', return_value=self.exps), \
             patch.object(tokenized, 'gap_signals', return_value=mock_signals), \
             patch.dict(os.environ, {'TREASURY_SWEEP': '0', 'MAX_ORDER_NOTIONAL_USD': '25000'}):
            report = live.run(execute=True, session='open', now=now)

        self.assertIn('tokenized_gap', report)
        self.assertEqual(report['tokenized_gap']['candidates'], 1)
        # Verify NVDA order was planned and placed by Alpaca paper execution
        symbols = [o['symbol'] for o in api.orders]
        self.assertIn('NVDA', symbols)
        nvda_order = next(o for o in api.orders if o['symbol'] == 'NVDA')
        self.assertEqual(nvda_order['side'], 'buy')
        self.assertGreater(int(nvda_order['qty']), 0)


class TokenizedGapPauseKillTest(unittest.TestCase):
    """#2400: SLEEVE_PAUSES and SLEEVE_KILLS reach the tokenized-gap sleeve; a held sleeve plans target 0."""

    NOW = datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc)  # 10:05 New York, a session FakeAlpaca's calendar has
    SIGNALS = {'summary_line': 'gap', 'execution_candidates': [
        {'symbol': 'NVDA', 'side': 'buy', 'mark_price': 160.0, 'gap_bp': 901.0, 'conviction': 'high'}]}
    PAUSE = {live.TOKENIZED_GAP_SLEEVE: {'decided': '2026-11-12', 'by': 'user', 'reason': 'test pause'}}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)),
                        patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(live, 'crypto_buy_holds', return_value={})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def journal(**extra):
        return {'sleeves': {live.TOKENIZED_GAP_SLEEVE: {'shares': {'NVDA': 30}, 'capital': 4913.0}}, **extra}

    def refresh(self, journal):
        with patch.object(tokenized, 'gap_signals', return_value=self.SIGNALS) as sig:
            res = live.refresh_tokenized_gap_sleeve(FakeAlpaca(), journal, 100000.0, self.NOW)
        return res, sig

    def test_a_paused_sleeve_plans_no_target(self):
        journal = self.journal()
        with patch.dict(live.SLEEVE_PAUSES, self.PAUSE):
            res, sig = self.refresh(journal)
        self.assertEqual((res['skipped'], res['reason'], res['shares']), ('paused', 'test pause', {}))
        self.assertNotIn(live.TOKENIZED_GAP_SLEEVE, journal['sleeves'])
        self.assertEqual(live.net_shares(journal).get('NVDA', 0), 0)
        sig.assert_not_called()

    def test_a_latched_kill_plans_no_target(self):
        journal = self.journal(killed={live.TOKENIZED_GAP_SLEEVE: {'at': '2026-11-12T15:00:00+00:00', 'drawdown': -0.3}})
        res, _ = self.refresh(journal)
        self.assertEqual(res['skipped'], 'killed')
        self.assertNotIn(live.TOKENIZED_GAP_SLEEVE, journal['sleeves'])
        self.assertIn(live.TOKENIZED_GAP_SLEEVE, journal['killed'])  # latched: only a person clears it

    def test_a_sleeve_kill_rule_is_checked_on_the_book_not_held_flat(self):
        # #2405: SLEEVE_KILLS['tokenized-gap'] is a checked rule (value_tokenized_gap_book); unlatched, the sleeve plans.
        journal = self.journal()
        self.assertIn(live.TOKENIZED_GAP_SLEEVE, live.SLEEVE_KILLS)
        res, _ = self.refresh(journal)
        self.assertNotIn('skipped', res)
        self.assertEqual(res['shares'], {'NVDA': 31})
        self.assertNotIn('killed', journal)

    def test_a_paused_sleeve_sends_only_the_reduction_at_the_open_session(self):
        (Path(self.tmp.name) / 'state.json').write_text(json.dumps(self.journal(runs=[])))
        api = FakeAlpaca(positions={'NVDA': 30})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]), \
                patch.object(tokenized, 'gap_signals', return_value=self.SIGNALS), \
                patch.dict(live.SLEEVE_PAUSES, self.PAUSE), \
                patch.dict(os.environ, {'TREASURY_SWEEP': '0', 'MAX_ORDER_NOTIONAL_USD': '25000'}):
            report = live.run(execute=True, session='open', now=self.NOW)
        self.assertEqual(report['tokenized_gap']['skipped'], 'paused')
        nvda = [(o['side'], int(o['qty'])) for o in api.orders if o['symbol'] == 'NVDA']
        self.assertEqual(nvda, [('sell', 30)])

    def test_the_planned_order_carries_the_stop_rule_not_a_stop_order(self):
        journal = {'sleeves': {}}
        res, _ = self.refresh(journal)
        (order,) = journal['sleeves'][live.TOKENIZED_GAP_SLEEVE]['orders']
        self.assertNotIn('stop_loss', order)
        self.assertNotIn('take_profit', order)
        self.assertEqual((order['protection'], order['stop_pct']), (live.TOKENIZED_GAP_PROTECTION, 3.0))
        self.assertEqual(res['orders'], [order])


class TokenizedGapOpenTiming(unittest.TestCase):
    """#2353 (owner approved 2026-11-13): the 10:00 open session trades the pre-bell gap; no flip at the close."""

    @staticmethod
    def _signals(*cands):
        return {'summary_line': 'x', 'signal_at': '2026-11-12T14:29:00Z', 'symbols': {},
                'execution_candidates': [{'symbol': s, 'side': side, 'mark_price': 100.0, 'gap_bp': 90.0}
                                         for s, side in cands]}

    def test_the_open_session_asks_for_the_pre_open_reading(self):
        now = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)   # 10:00 New York
        with patch.object(tokenized, 'gap_signals', return_value=self._signals(('NVDA', 'buy'))) as sig:
            res = live.refresh_tokenized_gap_sleeve(FakeAlpaca(), {'sleeves': {}}, 100000.0, now)
        sig.assert_called_once_with(now=now, pre_open=True)
        self.assertEqual(res['shares'], {'NVDA': 50})
        self.assertEqual(res.get('signal_at'), None)   # the planned report carries the orders, the why only when held

    def test_a_gap_against_the_held_position_is_skipped_as_a_flip_day(self):
        # 2026-11-12: 39 NVDA held long, a -377 bp gap; develop planned -30 and the short opened at the close auction.
        now = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)
        journal = {'sleeves': {}}
        with patch.object(tokenized, 'gap_signals', return_value=self._signals(('NVDA', 'sell'), ('TSLA', 'buy'))):
            res = live.refresh_tokenized_gap_sleeve(FakeAlpaca(), journal, 100000.0, now,
                                                    positions={'NVDA': 39, 'TSLA': 0})
        self.assertEqual(res['shares'], {'TSLA': 50})
        self.assertNotIn('NVDA', journal['sleeves'][live.TOKENIZED_GAP_SLEEVE]['shares'])

    def test_a_flip_alone_leaves_the_sleeve_flat_and_says_why(self):
        now = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)
        journal = {'sleeves': {live.TOKENIZED_GAP_SLEEVE: {'shares': {'NVDA': 30}}}}
        with patch.object(tokenized, 'gap_signals', return_value=self._signals(('NVDA', 'sell'))):
            res = live.refresh_tokenized_gap_sleeve(FakeAlpaca(), journal, 100000.0, now, positions={'NVDA': 30})
        self.assertEqual(res['shares'], {})
        self.assertIn('flip_day', res['flip_day']['NVDA'])
        self.assertNotIn(live.TOKENIZED_GAP_SLEEVE, journal['sleeves'])   # targets to zero: the long is sold at the open



class SnapApi:
    """Latest trades only: what value_tokenized_gap_book reads."""

    def __init__(self, prices):
        self.prices = prices

    def snapshots(self, symbols):
        return {sym: {'latestTrade': {'p': self.prices[sym]}} for sym in symbols if sym in self.prices}


class TokenizedGapBook(unittest.TestCase):
    """#2405 item 2 and #2353 AC 2: the sleeve's own fill-NAV book, its latched kill and the entry facts."""

    EQUITY = 100000.0  # capital 15,000 at TOKENIZED_GAP_ALLOCATION
    D1 = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)
    D2 = datetime(2026, 11, 13, 15, 0, tzinfo=timezone.utc)
    D3 = datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc)
    D4 = datetime(2026, 11, 17, 15, 0, tzinfo=timezone.utc)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def trade(sym, qty, price, cid):
        return {'symbol': sym, 'qty': qty, 'price': price, 'fee': 0.0, 'fee_basis': 'commission-free', 'order': cid,
                'filled_at': '2026-11-12T15:01:02Z'}

    def journal(self, qty, trades=(), valued=False, marks=None, nav=1.0, peak=1.0):
        book = {'kind': 'shares', 'qty': dict(qty), 'marks': dict(marks or {}), 'trades': list(trades),
                'capital': 15000.0 if valued else None, 'nav': nav, 'peak': peak, 'inception': '2026-11-11',
                'valued': valued}
        return {'sleeves': {live.TOKENIZED_GAP_SLEEVE: {'shares': dict(qty), 'signal_at': '2026-11-12T14:29:00Z'}},
                'fill_book': {'sleeves': {live.TOKENIZED_GAP_SLEEVE: book}, 'pending': {}, 'outbox': []}}

    def value(self, journal, prices, now, recon=None, positions=None):
        return live.value_tokenized_gap_book(SnapApi(prices), journal, self.EQUITY, now, f'{now.date()}-open', recon,
                                             positions if positions is not None else
                                             dict(journal['fill_book']['sleeves'][live.TOKENIZED_GAP_SLEEVE]['qty']))

    def test_the_sleeves_fills_give_the_entry_and_the_nav(self):
        j = self.journal({'NVDA': 10.0}, [self.trade('NVDA', 10.0, 100.0, 'lab-2026-11-12-open-NVDA')])
        out = self.value(j, {'NVDA': 100.0}, self.D1)
        self.assertEqual((out['status'], out['nav']), ('inception', 1.0))
        pos = j['tokenized_gap']['positions']['NVDA']
        self.assertEqual((pos['qty'], pos['entry_price'], pos['entry_session'], pos['signal_at'], pos['entry_filled_at']),
                         (10.0, 100.0, 'open', '2026-11-12T14:29:00Z', '2026-11-12T15:01:02Z'))
        # Next open: the long was sold at 90 and the book marks the exit: -100 on 15,000 of capital.
        book = j['fill_book']['sleeves'][live.TOKENIZED_GAP_SLEEVE]
        book['qty'] = {}
        book['trades'] = [self.trade('NVDA', -10.0, 90.0, 'lab-2026-11-13-open-NVDA')]
        out = self.value(j, {'NVDA': 95.0}, self.D2, positions={})
        self.assertEqual(out['status'], 'reconciled')
        self.assertAlmostEqual(out['nav'], 1 - 100 / 15000)
        self.assertAlmostEqual(out['realized_usd'], -100.0)
        self.assertEqual(j['tokenized_gap']['positions'], {})
        self.assertEqual(out['as_of'], self.D2.isoformat())

    def test_a_sleeve_that_never_filled_writes_no_record(self):
        j = {'sleeves': {}}
        out = live.value_tokenized_gap_book(SnapApi({}), j, self.EQUITY, self.D1, 'r', None, {})
        self.assertEqual((out['status'], out['nav'], out['unavailable_streak']), ('no_book', None, 0))
        self.assertNotIn('fill_book', j)

    def test_a_holding_without_a_booked_fill_is_unavailable_never_zero(self):
        j = self.journal({'TSLA': 5.0})  # seeded from the account: no fill of the sleeve's own
        out = self.value(j, {'TSLA': 250.0}, self.D1)
        pos = j['tokenized_gap']['positions']['TSLA']
        self.assertIsNone(pos['entry_price'])
        self.assertIn('unavailable', pos['entry_status'])
        self.assertIsNone(out['unrealized_usd'])

    def held(self):
        """A valued book long 200 NVDA from 150 (30,000 on 15,000 of capital: a 20% drop is a 40% NAV loss)."""
        return self.journal({'NVDA': 200.0}, valued=True, marks={'NVDA': 150.0})

    def test_a_drawdown_past_the_kill_latches_and_a_recovery_does_not_rearm(self):
        j = self.held()
        out = self.value(j, {'NVDA': 135.0}, self.D1)  # -3,000 on 15,000: -20%, at the kill
        self.assertAlmostEqual(out['drawdown'], -0.2)
        kill = j['killed'][live.TOKENIZED_GAP_SLEEVE]
        self.assertEqual((kill['at'], kill['rule'], kill['kill_drawdown'], kill['by']),
                         (self.D1.isoformat(), 'sleeve_kill', -0.20, 'risk-officer'))
        with patch.object(tokenized, 'gap_signals', return_value=TokenizedGapPauseKillTest.SIGNALS):
            res = live.refresh_tokenized_gap_sleeve(SnapApi({}), j, self.EQUITY, self.D1)
        self.assertEqual(res['skipped'], 'killed')
        self.assertEqual(live.net_shares(j).get('NVDA', 0), 0)  # targets to zero: the session sells the long
        self.value(j, {'NVDA': 300.0}, self.D2)  # a bounce
        self.assertEqual(j['killed'][live.TOKENIZED_GAP_SLEEVE]['at'], self.D1.isoformat())

    def test_a_loss_across_an_unavailable_day_trips_the_kill_on_the_next_available_one(self):
        j = self.held()
        out = self.value(j, {'NVDA': 120.0}, self.D1, recon={live.TOKENIZED_GAP_SLEEVE: 'order x still new'})
        self.assertEqual((out['status'], out['nav'], out['unavailable_streak']), ('unavailable', None, 1))
        self.assertNotIn('killed', j)
        out = self.value(j, {'NVDA': 120.0}, self.D2)
        self.assertEqual(out['status'], 'reconciled')
        self.assertAlmostEqual(out['nav'], 1 - 6000 / 15000)
        self.assertIn(live.TOKENIZED_GAP_SLEEVE, j['killed'])

    def test_three_unavailable_sessions_hold_the_sleeve_flat_without_latching(self):
        j = self.held()
        for now in (self.D1, self.D2, self.D3):
            self.value(j, {}, now)  # no mark: unavailable
        with patch.object(tokenized, 'gap_signals', return_value=TokenizedGapPauseKillTest.SIGNALS):
            res = live.refresh_tokenized_gap_sleeve(SnapApi({}), j, self.EQUITY, self.D3)
        self.assertEqual((res['skipped'], res['sessions']), ('book_unavailable', 3))
        self.assertNotIn('killed', j)
        self.value(j, {'NVDA': 150.0}, self.D4)  # a valuation succeeds: the hold lifts
        self.assertEqual(j['tokenized_gap']['unavailable_streak'], 0)
        self.assertIsNone(live._tokenized_gap_held(j))

    def test_a_valuation_that_keeps_raising_holds_the_sleeve_flat_until_one_succeeds(self):
        j = self.held()
        with patch.object(live.fill_nav, 'value', side_effect=RuntimeError('boom')):
            for now in (self.D1, self.D2, self.D3):
                out = live._guarded_tokenized_gap_book(SnapApi({'NVDA': 150.0}), j, self.EQUITY, now, 'r', None,
                                                       {'NVDA': 200.0})
        self.assertEqual((out['status'], out['unavailable_streak']), ('unavailable', 3))
        self.assertIn('boom', out['reason'])
        self.assertEqual(live._tokenized_gap_held(j)['skipped'], 'book_unavailable')
        self.assertNotIn('killed', j)
        live._guarded_tokenized_gap_book(SnapApi({'NVDA': 150.0}), j, self.EQUITY, self.D4, 'r', None, {'NVDA': 200.0})
        self.assertIsNone(live._tokenized_gap_held(j))

    def test_a_failure_booking_the_entries_leaves_the_fills_for_the_next_valuation(self):
        j = self.journal({'NVDA': 10.0}, [self.trade('NVDA', 10.0, 100.0, 'lab-2026-11-12-open-NVDA')])
        with patch.object(live, '_book_fills', side_effect=RuntimeError('boom')):
            out = live._guarded_tokenized_gap_book(SnapApi({'NVDA': 100.0}), j, self.EQUITY, self.D1, 'r', None,
                                                   {'NVDA': 10.0})
        self.assertEqual((out['status'], out['unavailable_streak']), ('unavailable', 1))
        self.assertEqual(len(j['fill_book']['sleeves'][live.TOKENIZED_GAP_SLEEVE]['trades']), 1)
        self.value(j, {'NVDA': 100.0}, self.D2)
        self.assertEqual(j['tokenized_gap']['positions']['NVDA']['entry_price'], 100.0)

    def test_the_open_session_values_the_book_and_a_tripped_kill_sells_at_once(self):
        state = Path(self.tmp.name)
        j = self.held()
        j['runs'] = []
        (state / 'state.json').write_text(json.dumps(j))
        api = FakeAlpaca(positions={'NVDA': 200})  # latest trade 90.5: far past the kill
        with patch.object(live, 'STATE_DIR', state), patch.object(live.data, 'panel', synthetic_panel), \
                patch.object(live, 'crypto_buy_holds', return_value={}), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]), \
                patch.object(tokenized, 'gap_signals', return_value=TokenizedGapPauseKillTest.SIGNALS), \
                patch.dict(os.environ, {'TREASURY_SWEEP': '0', 'MAX_ORDER_NOTIONAL_USD': '25000'}):
            report = live.run(execute=True, session='open', now=TokenizedGapPauseKillTest.NOW)
        self.assertEqual(report['tokenized_gap_book']['killed']['rule'], 'sleeve_kill')
        self.assertEqual(report['tokenized_gap']['skipped'], 'killed')
        self.assertEqual([(o['side'], int(o['qty'])) for o in api.orders if o['symbol'] == 'NVDA'], [('sell', 200)])


class TradeApi(SnapApi):
    """Latest trades with their print time; ``fail`` makes the read raise."""

    def __init__(self, prices, fail=False, at='2026-09-24T15:04:59Z'):
        super().__init__(prices)
        self.fail, self.at = fail, at

    def snapshots(self, symbols):
        if self.fail:
            raise TimeoutError('read timed out')
        return {s: {'latestTrade': {'p': self.prices[s], 't': self.at}} for s in symbols if s in self.prices}


class StampedAlpaca(FakeAlpaca):
    """FakeAlpaca whose latest trade (90.5) carries a print time after the entry fill."""

    def snapshots(self, symbols):
        snaps = super().snapshots(symbols)
        for s in snaps.values():
            s['latestTrade']['t'] = '2026-09-24T15:04:59Z'
        return snaps


class TokenizedGapStop(unittest.TestCase):
    """#2405 item 1 (Q2 on PR #2657): a stop 3% adverse from the sleeve's own entry fill, checked each reconcile pass."""

    AT = datetime(2026, 9, 24, 15, 5, tzinfo=timezone.utc)
    LATER = datetime(2026, 9, 24, 15, 10, tzinfo=timezone.utc)
    PLAN = '2026-09-24T14:05:00+00:00'
    SIGNAL = '2026-09-24T13:29:00Z'
    NEXT_SIGNAL = '2026-09-25T13:29:00Z'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    @classmethod
    def journal(cls, qty, trades=(), booked=None, marks=None):
        """The open session planned ``qty`` NVDA; its entry fills sit on the fill book, not yet valued."""
        sleeve = {'shares': {'NVDA': qty}, 'updated': cls.PLAN, 'signal_at': cls.SIGNAL, 'marks': dict(marks or {})}
        j = {'sleeves': {live.TOKENIZED_GAP_SLEEVE: sleeve},
             'fill_book': {'sleeves': {live.TOKENIZED_GAP_SLEEVE: {'kind': 'shares', 'qty': {'NVDA': float(qty)},
                                                                  'trades': list(trades), 'valued': True}},
                           'pending': {}, 'outbox': []}}
        if booked is not None:
            j['tokenized_gap'] = {'positions': booked}
        return j

    @staticmethod
    def fill(qty, price, at='2026-09-24T14:06:00Z'):
        return {'symbol': 'NVDA', 'qty': float(qty), 'price': price, 'fee': 0.0, 'order': 'lab-2026-09-24-open-NVDA',
                'filled_at': at}

    def add(self, j, *fills):
        j['fill_book']['sleeves'][live.TOKENIZED_GAP_SLEEVE]['trades'].extend(fills)

    def check(self, j, prices, now=None, **kw):
        return live.check_tokenized_gap_stops(TradeApi(prices, **kw), j, now or self.AT)

    def stop(self, j):
        return j['tokenized_gap']['stops']['NVDA']

    def test_the_open_entry_gets_its_stop_the_same_day_and_holds_above_it(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        out = self.check(j, {'NVDA': 97.01})
        st = self.stop(j)
        self.assertEqual((st['side'], st['stop_basis'], st['basis_price'], st['status']), ('long', 'entry_fill', 100.0, 'armed'))
        self.assertAlmostEqual(st['stop'], 97.0)
        self.assertEqual(out['fired'], [])
        self.assertEqual(live.net_shares(j)['NVDA'], 10)
        self.assertNotIn('positions', j['tokenized_gap'])  # the projection is a copy: the book is untouched
        self.assertEqual(len(j['fill_book']['sleeves'][live.TOKENIZED_GAP_SLEEVE]['trades']), 1)

    def test_a_long_fires_at_the_level_and_drops_the_target_once(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        (fired,) = self.check(j, {'NVDA': 97.0})['fired']
        self.assertEqual((fired['symbol'], fired['price'], fired['trade_at']), ('NVDA', 97.0, '2026-09-24T15:04:59Z'))
        st = self.stop(j)
        self.assertEqual((st['status'], st['trigger_price'], st['triggered_at']), ('exiting', 97.0, self.AT.isoformat()))
        self.assertEqual(live.net_shares(j).get('NVDA', 0), 0)
        again = self.check(j, {'NVDA': 90.0}, self.LATER)  # the next pass: already exiting, nothing fires again
        self.assertEqual(again['fired'], [])
        self.assertEqual(self.stop(j)['trigger_price'], 97.0)

    def test_a_short_holds_below_and_fires_at_and_through_its_level(self):
        j = self.journal(-10, [self.fill(-10, 100.0)])
        self.assertEqual(self.check(j, {'NVDA': 102.99})['fired'], [])
        (fired,) = self.check(j, {'NVDA': 103.0}, self.LATER)['fired']
        self.assertEqual(fired['side'], 'short')
        self.assertAlmostEqual(fired['stop'], 103.0)
        j = self.journal(-10, [self.fill(-10, 100.0)])
        self.assertEqual(len(self.check(j, {'NVDA': 110.0})['fired']), 1)

    def test_a_print_from_before_the_entry_never_fires(self):
        j = self.journal(10, [self.fill(10, 100.0, at='2026-09-24T15:06:00Z')])
        out = self.check(j, {'NVDA': 80.0})  # printed 15:04:59, before the 15:06 entry fill
        self.assertEqual((out['fired'], out['before_entry']), ([], ['NVDA']))
        self.assertEqual(self.stop(j)['status'], 'armed')

    def test_an_add_rebases_only_when_that_tightens_and_a_reduction_keeps_the_level(self):
        j = self.journal(20, [self.fill(10, 100.0)])
        self.check(j, {'NVDA': 100.0})
        self.add(j, self.fill(10, 110.0))  # entry 105: tighter
        self.check(j, {'NVDA': 104.0}, self.LATER)
        self.assertAlmostEqual(self.stop(j)['stop'], 105 * 0.97)
        self.add(j, self.fill(20, 80.0))  # entry 92.5: wider, so kept
        self.check(j, {'NVDA': 102.0}, self.LATER)
        self.assertAlmostEqual(self.stop(j)['stop'], 105 * 0.97)
        self.add(j, self.fill(-15, 101.0))  # a partial reduction
        self.check(j, {'NVDA': 102.0}, self.LATER)
        self.assertAlmostEqual(self.stop(j)['stop'], 105 * 0.97)

    def test_a_flip_through_zero_starts_a_fresh_record_on_the_new_side(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        self.check(j, {'NVDA': 100.0})
        self.add(j, self.fill(-20, 120.0))  # through flat: short 10 from 120
        self.check(j, {'NVDA': 121.0}, self.LATER)
        st = self.stop(j)
        self.assertEqual((st['side'], st['basis_price'], st['status']), ('short', 120.0, 'armed'))
        self.assertAlmostEqual(st['stop'], 123.6)

    def test_a_holding_without_an_entry_fill_stops_on_the_plan_mark_else_is_unprotected(self):
        booked = {'NVDA': {'qty': 5.0, 'entry_price': None}}
        j = self.journal(5, booked=booked, marks={'NVDA': 100.0})
        (fired,) = self.check(j, {'NVDA': 96.0})['fired']
        self.assertEqual((fired['stop_basis'], fired['basis_price']), ('plan_mark', 100.0))
        self.assertIsNone(j['tokenized_gap']['positions']['NVDA']['entry_price'])  # never an entry or P&L
        j = self.journal(5, booked=dict(booked))
        out = self.check(j, {'NVDA': 1.0})
        self.assertEqual((out['unprotected'], out['fired'], out['stops']), (['NVDA'], [], {}))
        self.assertEqual(self.check(j, {'NVDA': 1.0}, self.LATER)['unprotected'], ['NVDA'])  # said on every pass

    def test_unreadable_marks_fire_nothing_and_say_why(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        out = self.check(j, {'NVDA': 50.0}, fail=True)
        self.assertIn('marks unreadable (TimeoutError', out['error'])
        self.assertEqual(out['fired'], [])
        self.assertEqual(live.net_shares(j)['NVDA'], 10)
        self.assertEqual(self.check(j, {})['unpriced'], ['NVDA'])  # no trade for the name: said, not passed over

    def test_no_buy_back_before_a_newer_signal_and_exiting_holds_across_the_day(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        self.check(j, {'NVDA': 96.0})
        sleeve = j['sleeves'][live.TOKENIZED_GAP_SLEEVE]
        sleeve['shares']['NVDA'] = 10  # something put the name back on the target the same day
        self.check(j, {'NVDA': 99.0}, self.LATER)
        self.assertEqual((self.stop(j)['status'], live.net_shares(j).get('NVDA', 0)), ('exiting', 0))
        # The next open plans without the name while the exit is still unfilled: it stays exiting.
        j['sleeves'][live.TOKENIZED_GAP_SLEEVE] = {'shares': {}, 'signal_at': self.NEXT_SIGNAL}
        self.check(j, {'NVDA': 99.0}, datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(self.stop(j)['status'], 'exiting')
        # A newer signal that targets the name again starts a fresh record on what is held.
        j['sleeves'][live.TOKENIZED_GAP_SLEEVE] = {'shares': {'NVDA': 10}, 'signal_at': self.NEXT_SIGNAL}
        out = self.check(j, {'NVDA': 99.0}, datetime(2026, 9, 25, 15, 5, tzinfo=timezone.utc))
        self.assertEqual((self.stop(j)['status'], out['fired'], live.net_shares(j)['NVDA']), ('armed', [], 10))
        self.add(j, self.fill(-10, 99.0))  # flat: the record ends
        self.assertEqual(self.check(j, {'NVDA': 99.0}, self.LATER)['stops'], {})

    def test_a_sleeve_that_holds_nothing_writes_nothing(self):
        j = {'sleeves': {}}
        self.assertEqual(self.check(j, {})['fired'], [])
        self.assertNotIn('tokenized_gap', j)

    def test_a_killed_sleeve_still_sells_everything(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        j['sleeves'].pop(live.TOKENIZED_GAP_SLEEVE)  # held flat by its kill: no target at all
        j['killed'] = {live.TOKENIZED_GAP_SLEEVE: {'at': '2026-09-24T14:00:00+00:00'}}
        out = self.check(j, {'NVDA': 96.0})
        self.assertEqual(len(out['fired']), 1)
        self.assertEqual(live.net_shares(j).get('NVDA', 0), 0)
        self.assertNotIn(live.TOKENIZED_GAP_SLEEVE, j['sleeves'])

    def reconcile(self, api, j, *passes):
        with patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live, 'Alpaca', return_value=api), \
                patch.object(live, 'passing', return_value=[]), \
                patch.dict(os.environ, {'TREASURY_SWEEP': '0', 'MAX_ORDER_NOTIONAL_USD': '25000'}):
            return [(step(), live.reconcile(api, j, now, '2026-09-24', execute=True))[1] for now, step in passes]

    def test_a_reconcile_pass_through_the_stop_sends_one_market_sell_and_the_next_sends_nothing(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        api = StampedAlpaca(positions={'NVDA': 10})  # latest trade 90.5: through the 97 stop
        j['reconcile_tries'] = {'day': '2026-09-24', 'NVDA': {'want': 10, 'n': live.RECONCILE_ATTEMPTS, 'seq': 3}}

        def working():
            api.open_orders = [{'symbol': 'NVDA', 'side': 'sell', 'qty': '10'}]

        def filled():
            api.open_orders, api.positions = [], {}
        first, second, third = self.reconcile(api, j, (self.AT, lambda: None), (self.LATER, working),
                                              (self.LATER, filled))
        (order,) = [o for o in api.orders if o['symbol'] == 'NVDA']  # attempts spent: the stop exit still goes out
        self.assertEqual((order['side'], order['qty'], order['type'], order['time_in_force']), ('sell', '10', 'market', 'day'))
        self.assertTrue(order['client_order_id'].startswith('lab-rec-2026-09-24-'))
        self.assertEqual(first['tokenized_gap_stops']['fired'][0]['symbol'], 'NVDA')
        self.assertEqual((second['tokenized_gap_stops']['fired'], third['tokenized_gap_stops']['fired']), ([], []))

    def test_a_cancelled_exit_is_sent_again_on_the_next_pass(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        api = StampedAlpaca(positions={'NVDA': 10})
        self.reconcile(api, j, (self.AT, lambda: None), (self.LATER, lambda: None))  # the first exit died unfilled
        self.assertEqual([(o['side'], o['qty']) for o in api.orders if o['symbol'] == 'NVDA'], [('sell', '10')] * 2)

    def test_the_exit_nets_toward_the_other_sleeves_and_never_crosses_zero(self):
        j = self.journal(10, [self.fill(10, 100.0)])
        j['sleeves']['trend'] = {'shares': {'NVDA': -5}}
        api = StampedAlpaca(positions={'NVDA': 5})  # the account nets the two sleeves: long 5
        self.reconcile(api, j, (self.AT, lambda: None))
        self.assertEqual([(o['side'], o['qty']) for o in api.orders if o['symbol'] == 'NVDA'], [('sell', '5')])


class AssetAlpaca(FakeAlpaca):
    """FakeAlpaca whose assets are shortable and easy to borrow, so ``check_shorts`` passes and the limits decide."""

    def get(self, path):
        if path.startswith('/v2/assets/'):
            return {'symbol': path.rsplit('/', 1)[1], 'shortable': True, 'easy_to_borrow': True}
        return super().get(path)


def thin_panel(symbols, refresh=False):
    """``synthetic_panel`` with 1,000 shares a day: 1% of the 20-day ADV is 10 shares."""
    p = synthetic_panel(symbols, refresh)
    return {**p, 'volume': p['volume'] * 0 + 1_000}


def no_volume_panel(symbols, refresh=False):
    p = synthetic_panel(symbols, refresh)
    return {**p, 'volume': p['volume'] * float('nan')}


class ShortLimitsWiring(unittest.TestCase):
    """#2405 item 3: ADR 0019's short limits on every Alpaca strategy-account order that opens or enlarges a short,
    before the per-order ceiling; withheld whole, with the reason as ``short_limit`` in the report."""

    NOW = TokenizedGapPauseKillTest.NOW
    SHORT = {'summary_line': 'gap', 'execution_candidates': [
        {'symbol': 'QQQ', 'side': 'sell', 'mark_price': 100.0, 'gap_bp': -901.0, 'conviction': 'high'}]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def open_session(self, api, panel, journal=None):
        if journal is not None:
            (Path(self.tmp.name) / 'state.json').write_text(json.dumps(journal))
        with patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live.data, 'panel', panel), \
                patch.object(live, 'crypto_buy_holds', return_value={}), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]), \
                patch.object(tokenized, 'gap_signals', return_value=self.SHORT), \
                patch.dict(os.environ, {'TREASURY_SWEEP': '0', 'MAX_ORDER_NOTIONAL_USD': '25000'}):
            return live.run(execute=True, session='open', now=self.NOW)

    def test_a_short_over_1_percent_of_its_adv_is_withheld_whole_at_the_open(self):
        api = AssetAlpaca()
        report = self.open_session(api, thin_panel)
        self.assertEqual(report['tokenized_gap']['orders'][0]['shares'], -50)  # what the sleeve planned
        self.assertEqual(report['short_limit']['QQQ']['limit'], 'name_adv')
        self.assertEqual(report['short_limit']['QQQ']['adv20'], 1000.0)
        self.assertNotIn('QQQ', [o['symbol'] for o in api.orders])  # never trimmed to 10 shares
        self.assertIn('short_limit: the short is 50 shares',
                      report['sleeves'][live.TOKENIZED_GAP_SLEEVE]['shorts_skipped']['QQQ'])

    def test_a_short_without_a_20_day_adv_is_withheld(self):
        api = AssetAlpaca()
        report = self.open_session(api, no_volume_panel)
        self.assertEqual(report['short_limit']['QQQ']['limit'], 'adv_unknown')
        self.assertEqual(api.orders, [])

    def test_a_short_inside_the_limits_goes_out(self):
        api = AssetAlpaca()
        report = self.open_session(api, synthetic_panel)  # 1,000,000 shares a day; $5,000 short of $100,000
        self.assertNotIn('short_limit', report)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('QQQ', 'sell', '50')])

    def test_the_reduction_of_a_short_always_goes_out(self):
        api = AssetAlpaca(positions={'QQQ': -80})  # held -80, the sleeve wants -50: a cover, with no ADV at all
        report = self.open_session(api, no_volume_panel)
        self.assertNotIn('short_limit', report)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('QQQ', 'buy', '30')])

    def test_a_reconcile_pass_withholds_a_short_past_the_account_short_gross(self):
        # another sleeve's SPY short of $45,000 counts: the limits are the account's, not the sleeve's
        j = {'sleeves': {live.TOKENIZED_GAP_SLEEVE: {'shares': {'QQQ': -60}, 'marks': {'QQQ': 100.0},
                                                     'updated': '2026-09-24T13:35:00+00:00'},  # a fresh mark (#2677)
                         'trend': {'shares': {'SPY': -450, 'GLD': 300}}}}
        api = AssetAlpaca(positions={'SPY': -450, 'GLD': 300})  # net -21%: inside -25%
        with patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live.data, 'panel', synthetic_panel), \
                patch.object(live, 'passing', return_value=[]), \
                patch.dict(os.environ, {'TREASURY_SWEEP': '0', 'MAX_ORDER_NOTIONAL_USD': '25000'}):
            report = live.reconcile(api, j, self.NOW, '2026-09-24', execute=True)
            self.assertEqual(report['short_limit']['QQQ']['limit'], 'short_gross')
            self.assertTrue(report['skipped']['QQQ'].startswith('short_limit: short gross would be 51.0%'))
            self.assertEqual(api.orders, [])
            j['sleeves']['trend']['shares']['SPY'] = -400
            api.positions['SPY'] = -400  # gross 46%, net -16%: inside every limit, the short goes out
            report = live.reconcile(api, j, self.NOW, '2026-09-24', execute=True)
        self.assertNotIn('short_limit', report)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('QQQ', 'sell', '60')])


class CommittedPauseTests(unittest.TestCase):
    """#2915: the owner's pause is in the committed ``SLEEVE_PAUSES`` (tests/__init__.py clears the live dict, so the
    source is read), on every venue, and the sleeve it names is the one ``_book_held`` looks up."""

    def test_the_owner_pause_of_the_sleeve_is_committed(self):
        import ast
        tree = ast.parse(Path(live.__file__).read_text(encoding='utf-8'))
        pauses = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                      and getattr(n.targets[0], 'id', None) == 'SLEEVE_PAUSES')
        pause = pauses[live.TOKENIZED_GAP_SLEEVE]
        self.assertEqual((pause['decided'], pause['by']), ('2026-11-15', 'user'))
        self.assertNotIn('venue', pause)
        with patch.object(live, 'SLEEVE_PAUSES', pauses):
            self.assertEqual(live._tokenized_gap_held({'sleeves': {}})['skipped'], 'paused')


if __name__ == '__main__':
    unittest.main()
