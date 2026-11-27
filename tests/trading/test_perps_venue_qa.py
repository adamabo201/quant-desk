"""QA regression tests for the configurable perps venue (``PERPS_VENUE`` = okx | bybit, ``lab.trading.perps``).

The paths the venue-engineer's ``VenueConfig`` tests left open: Bybit selected with its own switch unset sends nothing
(no order, cancel or leverage change, whatever OKX's switch says); the switch that arms a cycle is the one of the
client's venue, never the one ``PERPS_VENUE`` names; an unknown venue is refused before any client is built; a Bybit
account that is not unified cross margin in one-way mode is refused; and the Bybit-specific keys (``markPrice`` for a
held coin without a book, fills logged per venue) behave like OKX's."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.trading import perps
from lab.desk import regime
from lab.venues import Book, Fill, Instrument, LiveTradingRefused, Order, Position
from tests.trading.test_perps import NOW

BTC = Instrument('bybit', 'BTC/USDT:USDT', 'perp', base='BTC', quote='USDT', lot_size=0.001, min_qty=0.001, min_notional=5.0,
                 contract_size=1.0, settle='USDT', venue_symbol='BTCUSDT')
ETH = Instrument('bybit', 'ETH/USDT:USDT', 'perp', base='ETH', quote='USDT', lot_size=0.01, min_qty=0.01, min_notional=5.0,
                 contract_size=1.0, settle='USDT', venue_symbol='ETHUSDT')


class BybitEx:
    """The ccxt bybit client as ``DemoPerps`` and ``CcxtVenue.account_info`` see it (demo host, unified cross, one-way)."""
    urls = {'api': {'public': 'https://api-demo.bybit.com', 'private': 'https://api-demo.bybit.com'}}
    headers: dict = {}

    def __init__(self):
        self.markets, self.leverage_calls = {}, []
        self.account = {'retCode': 0, 'retMsg': 'OK', 'result': {'marginMode': 'REGULAR_MARGIN', 'unifiedMarginStatus': 3}}
        self.position_idx = 0

    def load_markets(self):
        return self.markets

    def set_markets(self, markets):
        self.markets = {m['symbol']: m for m in markets}

    def private_get_v5_account_info(self):
        return self.account

    def fetch_leverage(self, symbol):
        return {'info': {'info': {'symbol': 'BTCUSDT', 'leverage': '2', 'positionIdx': self.position_idx}}}

    def fetch_balance(self):
        return {'total': {'USDT': 5000.0}, 'free': {'USDT': 5000.0}, 'used': {'USDT': 0.0},
                'info': {'result': {'list': [{'totalEquity': '50000'}]}}}

    def set_leverage(self, leverage, symbol, params=None):
        self.leverage_calls.append((leverage, symbol, params))
        return {'retCode': 0}


class SpyBybit:
    """A Bybit demo perps venue (the adapter's methods) that records every write: place, cancel, set_leverage."""
    id, env, kind, configured = 'bybit', 'demo', 'perp', True

    def __init__(self, cache_dir, instruments=(BTC,), held=(), books=None, resting=(), fills=()):
        from lab.venues.ccxt_venue import CcxtVenue
        self.ex = BybitEx()
        self.adapter = CcxtVenue('bybit', env='demo', kind='perp', keys={'apiKey': 'k', 'secret': 's'}, exchange=self.ex, cache_dir=cache_dir)
        self.insts, self.held, self.resting, self.fill_rows = list(instruments), list(held), list(resting), list(fills)
        self.books = books if books is not None else {'BTC/USDT:USDT': Book('BTC/USDT:USDT', ((83953.5, 5.0),), ((83953.6, 5.0),))}
        self.writes = []

    def account_info(self):
        return self.adapter.account_info()

    def instruments(self, kind=None):
        return self.insts

    def positions(self):
        return self.held

    def book(self, symbol, depth=5):
        b = self.books.get(symbol)
        if b is None:
            raise RuntimeError(f'bybit 10016: book unavailable for {symbol}')
        return b

    def funding_history(self, symbol, limit=9):
        return []

    def open_orders(self):
        return self.resting

    def fills(self, symbol=None, limit=50):
        return self.fill_rows

    def order_by_client_id(self, client_id, symbol):
        return None

    def cancel(self, order_id, symbol):
        self.writes.append(('cancel', order_id))
        self.resting = [o for o in self.resting if o.id != order_id]  # the cancel took effect: no longer resting

    def set_leverage(self, symbol, leverage, margin_mode='cross'):
        self.writes.append(('leverage', symbol))
        return self.adapter.set_leverage(symbol, leverage, margin_mode)

    def place(self, req):
        self.writes.append(('place', req.symbol, req.side, req.qty, req.reduce_only))
        return Order('b1', req.client_id, req.symbol, req.side, 'open', qty=req.qty)


RESTING = (Order('b0', 'labstale0000000000000000000000', 'BTC/USDT:USDT', 'sell', 'open', qty=0.005),)
ENV_BASE = {'KALSHI_PERPS_TRADE': '0', 'PERPS_BUDGET_USD': '1000', 'PERPS_WHOLE_CONTRACTS': '', 'PERPS_LEVERAGE': '2',
            'PERPS_MIRROR': '1'}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.p = [patch.object(perps, 'LIVE_DIR', self.dir / 'live'), patch.dict(perps._UNKNOWN, clear=True),
                  patch.dict(perps._LEVERAGE_SET, clear=True), patch.dict(perps._CLIENTS, clear=True)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        self.tmp.cleanup()

    def spy(self, **kw):
        return SpyBybit(self.dir / 'cache', **kw)

    def cycle(self, env, venue=None, exposure=None, execute=True, **kw):
        """One cycle with ``env`` over ENV_BASE; the venue switches not named in ``env`` are unset."""
        full = {**ENV_BASE, **env}
        with patch.dict(os.environ, full):
            for k in ('OKX_PERPS_TRADE', 'BYBIT_PERPS_TRADE', 'BINANCE_PERPS_TRADE', 'LAB_LIVE_EXECUTE'):
                if k not in env:
                    os.environ.pop(k, None)
            return perps.cycle(execute=execute, now=NOW, okx=venue, journal={'runs': [], 'sleeves': {}},
                               exposure_fn=lambda now: (exposure if exposure is not None else {'BTC-USD': 0.0053}, set(), None), **kw)


# ------------------------------------------------------------------ Bybit's own kill switch


class BybitKillSwitch(_Base):
    def selected_by_env(self, env, execute=True):
        """The production path: no client passed, ``PERPS_VENUE=bybit`` picks it through ``client()`` / ``venues.get``."""
        spy = self.spy(resting=RESTING)
        with patch('lab.venues.get', side_effect=lambda vid, env=None: spy if (vid, env) == ('bybit', 'demo') else self.fail((vid, env))):
            out = self.cycle({'PERPS_VENUE': 'bybit', **env}, execute=execute)
        return out, spy

    def assert_nothing_sent(self, out, spy, why, execute=True):
        self.assertEqual((out['status'], out['venue'], out['mode']), ('ok', 'bybit_demo', 'dry-run'), why)
        # no order, no leverage change; with execute on our own resting quote is cancelled (cancel-only, #3536)
        self.assertEqual(spy.writes, [('cancel', 'b0')] if execute else [], why)
        self.assertEqual(spy.ex.leverage_calls, [], why)
        planned = [(t['ticker'], t['side'], t['count'], t['status']) for t in out['trades']]
        self.assertEqual(planned, [('BTCUSDT', 'sell', 0.005, 'planned')], why)  # it did plan: the silence is the switch
        self.assertFalse(perps.orders_log('bybit').exists(), why)
        self.assertFalse(perps.orders_log('okx').exists(), why)

    def test_bybit_with_its_switch_unset_sends_nothing_even_with_okx_armed(self):
        out, spy = self.selected_by_env({'OKX_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'})
        self.assert_nothing_sent(out, spy, 'BYBIT_PERPS_TRADE unset')
        self.assertEqual(out['switches'], {'BYBIT_PERPS_TRADE': False, 'LAB_LIVE_EXECUTE': True, 'KALSHI_PERPS_TRADE': False})
        self.assertNotIn('OKX_PERPS_TRADE', out['switches'])  # OKX's switch is not even consulted for Bybit

    def test_bybit_switch_values_other_than_1_and_the_other_gates_keep_it_dry(self):
        for env, execute in (({'BYBIT_PERPS_TRADE': '0'}, True), ({'BYBIT_PERPS_TRADE': 'true'}, True),
                             ({'BYBIT_PERPS_TRADE': ' 1'}, True), ({'BYBIT_PERPS_TRADE': '1'}, False),
                             ({'BYBIT_PERPS_TRADE': '1', 'KALSHI_PERPS_TRADE': '1'}, True)):
            perps._CLIENTS.clear()
            out, spy = self.selected_by_env(env, execute)
            self.assert_nothing_sent(out, spy, (env, execute), execute)

    def test_control_bybit_armed_cancels_sets_leverage_and_quotes(self):
        out, spy = self.selected_by_env({'BYBIT_PERPS_TRADE': '1', 'OKX_PERPS_TRADE': '0'})
        self.assertEqual(out['mode'], 'trading')
        self.assertEqual(spy.writes, [('cancel', 'b0'), ('leverage', 'BTC/USDT:USDT'), ('place', 'BTC/USDT:USDT', 'sell', 0.005, False)])
        row = json.loads(perps.orders_log('bybit').read_text().splitlines()[-1])
        self.assertEqual((row['venue'], row['ticker'], row['contracts']), ('bybit_demo', 'BTCUSDT', 0.005))

    def test_the_switch_follows_the_clients_venue_not_perps_venue(self):
        # A Bybit client passed in while PERPS_VENUE names OKX (armed): Bybit's own switch decides, and it is unset.
        spy = self.spy()
        out = self.cycle({'PERPS_VENUE': 'okx', 'OKX_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}, venue=perps.DemoPerps(spy))
        self.assertEqual((out['venue'], out['mode'], spy.writes), ('bybit_demo', 'dry-run', []))
        self.assertIn('BYBIT_PERPS_TRADE', out['switches'])

    def test_a_dry_run_via_the_cli_with_bybit_armed_sends_nothing(self):
        spy = self.spy(resting=RESTING)
        buf = io.StringIO()
        with patch('lab.venues.get', lambda vid, env=None: spy), contextlib.redirect_stdout(buf), \
                patch.dict(os.environ, {**ENV_BASE, 'PERPS_VENUE': 'okx', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}), \
                patch.object(perps, 'kalshi_exposure', lambda now: ({'BTC-USD': 0.0053}, set(), None)), \
                patch.object(perps, '_journal', lambda: {'runs': [], 'sleeves': {}}):
            code = perps.main(['--venue', 'bybit'])
        self.assertEqual(code, 0)
        self.assertIn('venue bybit_demo env demo mode dry-run', buf.getvalue())
        self.assertIn('planned orders: 1', buf.getvalue())
        self.assertEqual(spy.writes, [])


# ------------------------------------------------------------------ unknown venues are refused


class UnknownVenue(_Base):
    def test_an_unknown_perps_venue_is_refused_before_any_client_is_built(self):
        for name in ('binance', 'binanceusdm', 'kalshi-perps', 'okx_demo', 'okx-live'):
            with self.subTest(name=name), patch('lab.venues.get', side_effect=AssertionError('no client for an unknown venue')):
                out = self.cycle({'PERPS_VENUE': name, 'OKX_PERPS_TRADE': '1', 'BINANCE_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'})
                self.assertEqual((out['status'], out['mode'], out['trades']), ('refused', 'dry-run', []))
                self.assertIn('PERPS_VENUE', out['reason'])
                self.assertFalse(any(out['switches'][k] for k in out['switches'] if k.endswith('_PERPS_TRADE')))
            self.assertEqual(perps._CLIENTS, {})  # nothing cached for a refused name
        self.assertFalse(perps.trading_enabled('binance'))  # a matching env name never arms an unlisted venue

    def test_an_explicit_unknown_venue_argument_is_refused_and_the_cli_rejects_it(self):
        with patch('lab.venues.get', side_effect=AssertionError('no client')), \
                patch.dict(os.environ, {'PERPS_VENUE': 'okx', 'OKX_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}):
            out = perps.cycle(execute=True, now=NOW, venue='kraken', exposure_fn=lambda now: ({}, set(), None),
                              journal={'runs': [], 'sleeves': {}})
        self.assertEqual(out['status'], 'refused')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            perps.main(['--venue', 'binance'])
        self.assertEqual(e.exception.code, 2)

    def test_a_venue_object_not_in_venues_is_refused(self):
        class Other(SpyBybit):
            id = 'binanceusdm'
        with self.assertRaises(LiveTradingRefused):
            perps.DemoPerps(Other(self.dir / 'c'))
        spy = self.spy()
        spy.env = 'testnet'
        with self.assertRaises(LiveTradingRefused):
            perps.DemoPerps(spy)

    def test_case_and_whitespace_select_a_known_venue(self):
        with patch.dict(os.environ, {'PERPS_VENUE': '  BYBIT '}):
            self.assertEqual((perps.venue_id(), perps.label()), ('bybit', 'bybit_demo'))
        with patch.dict(os.environ, {'PERPS_VENUE': 'OKX'}):
            self.assertEqual(perps.venue_id(), 'okx')


# ------------------------------------------------------------------ Bybit account prerequisites


class BybitAccount(_Base):
    def refused(self, mutate):
        spy = self.spy(resting=RESTING)
        mutate(spy.ex)
        out = self.cycle({'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}, venue=perps.DemoPerps(spy))
        self.assertEqual((out['status'], out['trades'], spy.writes), ('refused', [], [('cancel', 'b0')]))  # quote withdrawn first
        return out

    def test_a_classic_account_isolated_or_portfolio_margin_or_hedge_mode_is_refused(self):
        out = self.refused(lambda ex: ex.account['result'].update(unifiedMarginStatus=1))
        self.assertIn('classic (status 1)', out['reason'])
        self.refused(lambda ex: ex.account['result'].update(marginMode='ISOLATED_MARGIN'))
        self.refused(lambda ex: ex.account['result'].update(marginMode='PORTFOLIO_MARGIN'))
        out = self.refused(lambda ex: setattr(ex, 'position_idx', 1))
        self.assertIn('long_short_mode', out['reason'])
        self.refused(lambda ex: setattr(ex, 'position_idx', ''))  # position mode unknown: not assumed one-way

    def test_an_account_info_error_raises_after_our_quote_is_withdrawn_and_before_any_order(self):
        spy = self.spy(resting=RESTING)
        spy.ex.account = {'retCode': 10003, 'retMsg': 'API key is invalid.'}
        with self.assertRaisesRegex(RuntimeError, '10003'):
            self.cycle({'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}, venue=perps.DemoPerps(spy))
        self.assertEqual(spy.writes, [('cancel', 'b0')])

    def test_a_client_off_the_demo_host_is_refused(self):
        spy = self.spy()
        spy.ex.urls = {'api': {'public': 'https://api.bybit.com', 'private': 'https://api.bybit.com'}}
        out = self.cycle({'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}, venue=perps.DemoPerps(spy))
        self.assertEqual((out['status'], spy.writes), ('refused', []))
        self.assertIn('Bybit demo', out['reason'])


# ------------------------------------------------------------------ Bybit's own keys through the risk fixes


class BybitRiskPaths(_Base):
    def test_a_held_coin_without_a_book_reserves_its_markprice_notional_in_the_cap(self):
        # ETH +1 held, its book read fails: Bybit's markPrice (2,700) reserves $2,700 of the $5,000 budget. Since deploy
        # review a8f2eff item 2 a reserve squeezes only the mirror, so the BTC hedge of 0.05 BTC ($4,198) keeps its full
        # size (it was scaled to the $2,300 left, 0.027 BTC).
        eth = Position('ETH/USDT:USDT', 1.0, 'perp', avg_price=2600.0, raw={'symbol': 'ETHUSDT', 'markPrice': '2700'})
        spy = self.spy(instruments=(BTC, ETH), held=[eth])
        out = self.cycle({'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1', 'PERPS_BUDGET_USD': '5000'},
                         venue=perps.DemoPerps(spy), exposure={'BTC-USD': 0.05})
        by = {t['product']: t for t in out['trades']}
        self.assertEqual(by['ETH-USD']['status'], 'no Bybit demo quote')
        self.assertEqual((by['BTC-USD']['side'], by['BTC-USD']['count']), ('sell', 0.05))
        self.assertEqual([w for w in spy.writes if w[0] == 'place'], [('place', 'BTC/USDT:USDT', 'sell', 0.05, False)])
        # No price at all (no markPrice, no entry): reserve the whole cap and block new hedge exposure too.
        bare = Position('ETH/USDT:USDT', 1.0, 'perp', raw={'symbol': 'ETHUSDT'})
        spy2 = self.spy(instruments=(BTC, ETH), held=[bare])
        out2 = self.cycle({'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1', 'PERPS_BUDGET_USD': '5000'},
                          venue=perps.DemoPerps(spy2), exposure={'BTC-USD': 0.05})
        by2 = {t['product']: t for t in out2['trades']}
        self.assertEqual(by2['ETH-USD']['status'], 'no Bybit demo quote')
        self.assertEqual((by2['BTC-USD']['side'], by2['BTC-USD']['status']),
                         ('hold', 'held: ETH-USD has no usable price: only reducing orders until valued'))
        self.assertEqual([w for w in spy2.writes if w[0] == 'place'], [])

    def test_a_bybit_flatten_is_reduce_only_at_the_lot_and_the_stale_quote_is_cancelled_first(self):
        eth = Position('ETH/USDT:USDT', 0.37, 'perp', raw={'symbol': 'ETHUSDT', 'markPrice': '2700'})
        books = {'ETH/USDT:USDT': Book('ETH/USDT:USDT', ((2699.9, 5.0),), ((2700.0, 5.0),))}
        spy = self.spy(instruments=(BTC, ETH), held=[eth], books=books, resting=RESTING)
        self.cycle({'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}, venue=perps.DemoPerps(spy), exposure={})
        self.assertEqual(spy.writes[0], ('cancel', 'b0'))
        self.assertIn(('place', 'ETH/USDT:USDT', 'sell', 0.37, True), spy.writes)

    def test_bybit_fills_are_logged_in_its_own_file_with_its_mark(self):
        fill = Fill('f1', 'b1', 'BTC/USDT:USDT', 'sell', 0.005, 83953.6, fee=0.08, fee_currency='USDT', taker=False,
                    client_id='lab' + 'a' * 28, raw={'info': {'symbol': 'BTCUSDT', 'markPrice': '83953.2'}})
        spy = self.spy(fills=[fill])
        out = self.cycle({'PERPS_VENUE': 'bybit', 'BYBIT_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}, venue=perps.DemoPerps(spy))
        rows = [json.loads(l) for l in perps.fills_log('bybit').read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['venue'], rows[0]['ticker'], rows[0]['mark_at_fill'], rows[0]['maker']), ('bybit_demo', 'BTCUSDT', 83953.2, True))
        self.assertTrue(rows[0]['label'].startswith('Bybit demo'))
        self.assertIn('not evidence', rows[0]['label'])
        self.assertFalse(perps.fills_log('okx').exists())
        self.assertEqual(out['account']['label'], rows[0]['label'])


# ------------------------------------------------------------------ the bot plan names the right switch


class BotPlanVenue(unittest.TestCase):
    def setUp(self):
        from lab.scanners import engine as scanners
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = patch.object(scanners, 'DB', Path(self.tmp.name) / 'scanners.sqlite')
        db.start()
        self.addCleanup(db.stop)

    def test_a_bybit_dry_run_names_bybits_switch(self):
        from tests.desk.test_regime import ACCOUNT, CARDS, HEDGE, PLAN
        with patch.dict(os.environ, {'KALSHI_DEMO_TRADING': '1', 'KALSHI_HEDGE': '1'}):
            rows = regime.bot_plan(PLAN, ACCOUNT, {}, {**HEDGE, 'venue': 'bybit_demo', 'mode': 'dry-run'}, CARDS, None, NOW)
            live = regime.bot_plan(PLAN, ACCOUNT, {}, {**HEDGE, 'venue': 'bybit_demo', 'mode': 'trading'}, CARDS, None, NOW)
        hedge = next(r for r in rows if r['action'] == 'hedge')
        self.assertEqual((hedge['venue'], hedge['symbol']), ('bybit_demo', 'Bybit demo perps'))
        self.assertIn('plan only: BYBIT_PERPS_TRADE is off', hedge['why'])
        self.assertNotIn('OKX', hedge['why'])
        self.assertNotIn('plan only', next(r for r in live if r['action'] == 'hedge')['why'])


if __name__ == '__main__':
    unittest.main()
