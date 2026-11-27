"""#3009: the crypto sleeves size, and the daily-loss breaker judges, on the Bybit demo spot account's own equity.

Bybit demo credits coins nobody bought (BTC, USDC, ...). The sleeves' base is the USDT balance plus the coins held
beyond the registered baseline (``CcxtVenue.positions``), never the credited coins (ADR 0010, LEDGER.md 2026-10-28:
the sleeves size on the demo account's own equity, no top-up). The real ``_plan_crypto`` runs over a real
``VenueBroker`` and ``CcxtVenue`` on a scripted exchange, shaped like production on 2026-11-18: $61,288.51 USDT, and
credited BTC and USDC that put the raw sum near $168k.
"""
import copy
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

import pandas as pd

from lab.core import activity
from lab.trading import live, probe
from lab.venues import broker_shape, ccxt_venue
from lab.venues.broker_shape import VenueBroker
from lab.venues.ccxt_venue import CcxtVenue
from tests.test_seeded_coins import PX, journal, session
from tests.test_session_rejections import Clock
from tests.test_venues import FakeExchange, fixture

USDT = 61_288.51
CREDITED = {'BTC': 0.871, 'USDC': 50_000.0}  # what the demo account holds that the desk never bought
BTC_PX = 65_059.0


def spot_markets(rec: dict) -> dict:
    tpl = {**rec['markets']['BTC/USDT:USDT'], 'type': 'spot', 'spot': True, 'swap': False, 'linear': None, 'settle': None}
    return {f'{c}/USDT': {**tpl, 'symbol': f'{c}/USDT', 'id': f'{c}USDT', 'base': c, 'baseId': c}
            for c in ('BTC', 'ETH', 'USDC')}


class CryptoBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        rec = copy.deepcopy(fixture('ccxt_public.json')['bybit'])
        rec['markets'] = spot_markets(rec)
        self.ex = FakeExchange(rec, venue='bybit')
        self.ex.balance = {'total': {'USDT': USDT, **CREDITED}}
        self.ex.tickers = {'BTC/USDT': {'last': BTC_PX}, 'ETH/USDT': {'last': PX}, 'USDC/USDT': {'last': 1.0}}
        self.venue = CcxtVenue('bybit', kind='spot', exchange=self.ex, cache_dir=root / 'cache', baseline_dir=root / 'venues',
                               keys={'apiKey': 'k', 'secret': 's'})
        self.state = root / 'live'
        self.broker = VenueBroker(self.venue, self.state)

    def tearDown(self):
        self.tmp.cleanup()

    def prior_close(self, own: float):
        """Yesterday's equity on each basis: the old seeded-sum book (never read again) and the broker's own book."""
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'venue_equity.json').write_text(json.dumps({yesterday: 167_208.59}))
        (self.state / broker_shape.EQUITY_FILE).write_text(json.dumps({yesterday: own}))

    def test_a_010_sleeve_sizes_on_the_usdt_equity_and_the_breaker_uses_the_same_base(self):
        self.assertGreater(USDT + 0.871 * BTC_PX + 50_000, 167_000)  # the raw sum the session sized on before #3009
        self.venue.register_baseline()  # the owner step, while the sleeves hold nothing on Bybit
        self.prior_close(USDT + 100.0)
        report = session(self.broker, journal(), 0.5, 0)
        self.assertAlmostEqual(report['sleeves']['basket']['capital'], 0.10 * USDT, places=6)  # $6,128.85
        self.assertAlmostEqual(report['equity'], USDT, places=6)
        self.assertAlmostEqual(report['daily_loss']['equity'], USDT, places=6)
        self.assertAlmostEqual(report['daily_loss']['last_equity'], USDT + 100.0, places=6)  # the own book, not $167k
        self.assertFalse(report['daily_loss']['tripped'])
        buy = next(o for o in report['orders'] if o['symbol'] == 'ETH/USD')
        self.assertAlmostEqual(float(buy['notional']), 0.10 * USDT * 0.5, places=2)
        self.assertNotIn('BTC/USD', [o['symbol'] for o in report['orders']])  # the credited BTC is not a position

    def test_a_coin_the_sleeve_bought_counts_and_sells_in_full_while_the_seed_stays(self):
        self.venue.register_baseline()
        self.ex.balance = {'total': {'USDT': USDT - 2 * PX, 'BTC': 0.871, 'USDC': 50_000.0, 'ETH': 2.0}}  # the sleeve bought 2 ETH
        self.assertEqual([(p['symbol'], float(p['qty'])) for p in self.broker.get('/v2/positions')], [('ETHUSD', 2.0)])
        self.assertAlmostEqual(float(self.broker.get('/v2/account')['equity']), USDT, places=6)  # cash out, coins in
        held = journal(fill_book={'sleeves': {'basket': {'kind': 'crypto', 'qty': {'ETH/USD': 2.0}, 'trades': []}},
                                  'pending': {}, 'outbox': []})
        report = session(self.broker, held, 0.0, 0)  # the sleeve exits
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['orders']], [('ETH/USD', 'sell', '2')])
        self.assertNotIn('seed_sales_skipped', report)

    def test_without_a_baseline_the_session_never_sizes_on_the_credited_coins(self):
        with self.assertRaisesRegex(ccxt_venue.BaselineError, '--register-baseline'):
            self.broker.get('/v2/account')
        with self.assertRaisesRegex(ccxt_venue.BaselineError, '--register-baseline'):
            session(self.broker, journal(), 0.5, 0)
        self.assertFalse((self.state / broker_shape.EQUITY_FILE).exists())  # nothing recorded on the seeded sum

    def test_the_owner_step_registers_the_bybit_spot_baseline_from_the_cli(self):
        from lab.venues import __main__ as cli
        with patch.object(cli, 'check', return_value=0) as check:
            cli.main(['check', 'bybit', '--kind', 'spot', '--register-baseline'])
        check.assert_called_once_with('bybit', None, None, reset_baseline=False, register_baseline=True, kind='spot')
        seen, out = {}, io.StringIO()

        def get(vid, env=None, **kw):
            seen.update(kw)
            return self.venue
        with patch.object(cli, 'get', get), patch.dict(os.environ, {'BYBIT_DEMO_KEY': 'k', 'BYBIT_DEMO_SECRET': 's'}):
            cli.check('bybit', out=out, register_baseline=True, kind='spot')
        self.assertEqual(seen, {'kind': 'spot'})
        self.assertIn('positions    0', out.getvalue())  # the credited coins are not positions
        self.assertIn('quote        BTC/USDT: bid', out.getvalue())  # the spot symbol, not the perp's
        self.assertEqual(self.venue.baseline()['balances']['BTC'], 0.871)
        self.assertAlmostEqual(self.venue.equity(), USDT, places=6)

    def test_only_bybit_demo_spot_is_seeded(self):
        self.assertTrue(self.venue.seeded)
        rec = fixture('ccxt_public.json')['bybit']
        self.assertFalse(CcxtVenue('bybit', exchange=FakeExchange(rec), cache_dir=Path(self.tmp.name) / 'c').seeded)  # perps
        self.assertFalse(CcxtVenue('bybit', env='live', kind='spot', exchange=FakeExchange(rec, mainnet=True),
                                   cache_dir=Path(self.tmp.name) / 'c').seeded)
        self.assertEqual(live.SEEDED_CRYPTO_VENUES, ('bybit',))


class AutoBaseline(CryptoBase):
    """#3022: the executed crypto session registers the missing baseline itself, only while the desk is provably flat
    on Bybit (``live._venue_baseline``); anything else leaves it unregistered and sends nothing."""

    AT = datetime(2026, 11, 19, 0, 10, tzinfo=timezone.utc)  # 19:10 New York: after the 08:15 probe

    def setUp(self):
        super().setUp()
        self.probes = [{'kind': 'bybit_spot', 'day': '2026-11-18', 'status': 'ok'}]
        self.log = Path(self.tmp.name) / 'activity.jsonl'

    def run_session(self, j, at=None, weight=0.5):
        exp = SimpleNamespace(name='basket', universe=['ETH/USD'], allocation=0.1, tier='promoted', strategy='x', fixed={})
        panel = {'close': pd.DataFrame({'ETH/USD': [PX]}, index=pd.to_datetime(['2026-11-18']))}
        with patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'is_crypto', return_value=True), \
                patch.object(live, '_killed', return_value=False), patch.object(live, 'CRYPTO_VENUE', 'bybit'), \
                patch.object(live, 'crypto_api', return_value=self.broker), \
                patch.object(live, 'alpaca_crypto_held', return_value=0.0), \
                patch.object(live, 'sleeve_targets', return_value={'ETH/USD': weight}), \
                patch.object(live, 'explain', return_value={}), patch.object(live.exits, 'rule_for', return_value=None), \
                patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live.data, 'panel', return_value=panel), \
                patch.object(live, 'coinbase_mid', side_effect=OSError('offline')), patch.object(live, '_capture_now', Clock()), \
                patch.object(live, '_fill_sync', return_value=None), patch.object(live, 'stale_quotes', return_value={}), \
                patch.object(live, 'latest_crypto_trades', return_value={}), \
                patch.object(probe, 'history', return_value=self.probes), patch.object(activity, 'LOG', self.log), \
                patch.dict(os.environ, {'BYBIT_SPOT_TRADE': '1', 'LAB_PROBES': '1'}):
            return live._crypto_session(None, j, at or self.AT, '2026-11-19-crypto', True, None)

    def assert_unregistered(self, j, reason, at=None):
        with self.assertRaisesRegex(ccxt_venue.BaselineError, reason):
            self.run_session(j, at)
        self.assertIsNone(self.venue.baseline())
        self.assertEqual(self.ex.created, [])  # nothing sent
        self.assertFalse(self.log.exists())

    def test_flat_and_no_baseline_registers_once_and_sizes_on_its_own_equity(self):
        report = self.run_session(journal())
        self.assertEqual(report['venue_baseline']['assets'], 3)
        self.assertAlmostEqual(report['venue_baseline']['equity'], USDT, places=6)
        self.assertAlmostEqual(report['sleeves']['basket']['capital'], 0.10 * USDT, places=6)
        self.assertIsNone(report['daily_loss']['last_equity'])  # the breaker's book starts today: no prior close
        self.assertFalse(report['daily_loss']['tripped'])
        today = datetime.now(timezone.utc).date().isoformat()
        self.assertEqual(json.loads((self.state / broker_shape.EQUITY_FILE).read_text()), {today: USDT})
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['kind'], rows[0]['data']['assets']), ('trader', 3))
        self.assertNotIn("'s'", self.log.read_text())  # no key or secret
        self.assertEqual([c['symbol'] for c in self.ex.created], ['ETH/USDT'])  # the entry, sized on 0.10 x USDT
        first = self.venue.baseline()
        self.ex.balance = {'total': {'USDT': USDT, 'BTC': 0.9, 'USDC': 50_000.0}}  # later drift: never auto-replaced
        report = self.run_session(journal())
        self.assertNotIn('venue_baseline', report)
        self.assertEqual(self.venue.baseline(), first)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_a_held_position_leaves_it_unregistered(self):
        j = journal(fill_book={'sleeves': {'basket': {'kind': 'crypto', 'qty': {'ETH/USD': 0.5}, 'marks': {'ETH/USD': PX},
                                                      'trades': []}}, 'pending': {}, 'outbox': []})
        self.assert_unregistered(j, 'fill book holds 0.5 ETH/USD')

    def test_dust_in_the_fill_book_is_flat(self):
        j = journal(fill_book={'sleeves': {'crypto-trend': {'kind': 'crypto', 'qty': {'BTC/USD': 3.597e-06},
                                                            'marks': {'BTC/USD': 77991.89}, 'trades': []}},
                               'pending': {}, 'outbox': []})
        self.assertIn('venue_baseline', self.run_session(j))

    def test_a_coin_marked_at_zero_is_not_flat(self):  # #3039: 10 ETH at mark 0 read as dust
        j = journal(fill_book={'sleeves': {'basket': {'kind': 'crypto', 'qty': {'ETH/USD': 10.0}, 'marks': {'ETH/USD': 0.0},
                                                      'trades': []}}, 'pending': {}, 'outbox': []})
        self.assert_unregistered(j, 'fill book holds 10 ETH/USD')

    def test_a_fill_book_without_a_kind_is_read(self):  # #3039: it was skipped
        j = journal(fill_book={'sleeves': {'basket': {'qty': {'ETH/USD': 0.5}, 'marks': {'ETH/USD': PX}, 'trades': []}},
                               'pending': {}, 'outbox': []})
        self.assert_unregistered(j, 'fill book holds 0.5 ETH/USD')
        equity = journal(fill_book={'sleeves': {'trend': {'kind': 'shares', 'qty': {'SPY': 10}, 'marks': {'SPY': 500.0},
                                                          'trades': []}}, 'pending': {}, 'outbox': []})
        with patch.object(probe, 'history', return_value=self.probes):
            self.assertIsNone(live._venue_not_flat(self.broker, equity, self.AT))

    def test_a_pending_order_the_venue_settled_is_settled_before_the_flat_check(self):  # #3039: it held every retry
        j = journal(fill_book={'sleeves': {}, 'outbox': [],
                               'pending': {'lab-x-ETHUSD': {'symbol': 'ETH/USD', 'side': 'sell', 'kind': 'crypto'}}})
        settled = lambda api, journal, at: journal['fill_book']['pending'].clear() or {'unreconciled': {}}
        with patch.object(live.fill_nav, 'sync', side_effect=settled) as sync:
            self.assertIn('venue_baseline', self.run_session(j))
        self.assertIs(sync.call_args_list[0].args[0], self.broker)
        with patch.object(live.fill_nav, 'sync', side_effect=RuntimeError('bybit 10016')):
            j['fill_book']['pending'] = {'lab-y-ETHUSD': {'symbol': 'ETH/USD', 'side': 'sell', 'kind': 'crypto'}}
            live._settle_crypto_pending(self.broker, j, self.AT)  # a failed read never raises; the order stays pending
        self.assertIn('lab-y-ETHUSD', j['fill_book']['pending'])

    def test_the_crypto_sessions_bybit_order_names_its_venue_in_the_attempt_record(self):  # #2839
        j = journal()
        self.run_session(j)
        recs = j['fill_book']['split_outbox']  # queued for fill_splits.jsonl by fill_nav.record_split
        self.assertTrue(recs)
        self.assertEqual({r['venue'] for r in recs}, {'bybit'})

    def test_a_pending_order_leaves_it_unregistered(self):
        j = journal(fill_book={'sleeves': {}, 'outbox': [],
                               'pending': {'lab-x-ETHUSD': {'symbol': 'ETH/USD', 'side': 'buy', 'kind': 'crypto'}}})
        self.assert_unregistered(j, 'pending')

    def test_an_open_venue_order_leaves_it_unregistered(self):
        self.ex.open_orders = [{'id': 'x1', 'clientOrderId': 'lab-x', 'symbol': 'ETH/USDT', 'side': 'buy', 'type': 'limit',
                                'amount': 0.1, 'price': 1.0, 'filled': 0.0, 'average': None, 'status': 'open',
                                'datetime': '2026-11-18T23:00:00.000Z'}]
        self.assert_unregistered(journal(), '1 open orders')

    def test_an_unreadable_order_list_leaves_it_unregistered(self):
        with patch.object(self.ex, 'fetch_open_orders', side_effect=RuntimeError('bybit 10016')):
            self.assert_unregistered(journal(), 'open orders unreadable')

    def test_a_probe_in_flight_leaves_it_unregistered(self):
        at = datetime(2026, 11, 18, 13, 15, 30, tzinfo=timezone.utc)  # 08:15 New York, today's probe not recorded yet
        self.probes = [{'kind': 'bybit_spot', 'day': '2026-11-17', 'status': 'ok'}]
        self.assert_unregistered(journal(), 'probe is due or in flight', at)
        with patch.object(probe, 'history', side_effect=ValueError('torn line')):
            self.assertEqual(live._venue_not_flat(self.broker, journal(), at), 'probe records unreadable (ValueError)')

    def test_a_crypto_target_leaves_it_unregistered(self):
        j = journal(sleeves={'basket': {'kind': 'crypto', 'notional': {'ETH/USD': 3000.0}}})
        self.assert_unregistered(j, 'basket has crypto targets')


class PreviewWithoutBaseline(CryptoBase):
    """#3044: after #3023 went live with no Bybit baseline, the hourly preview raised ``BaselineError`` from the crypto
    plan's account read, so the job failed and the Desk lost the US-session plan too. The preview never registers a
    baseline: it plans the US session and serves the crypto part as waiting for it."""

    def preview(self):
        from tests.test_preview_stop_eval import PREVIEW_AT, desk, panel, seeded_journal
        with desk(seeded_journal(), panel()) as (state_dir, api), patch.object(live, 'CRYPTO_VENUE', 'bybit'), \
                patch.object(live, 'crypto_api', return_value=self.broker), \
                patch.object(live, '_save', side_effect=AssertionError('the preview wrote the journal')):
            return live.preview(now=PREVIEW_AT), api

    def test_the_preview_plans_the_us_session_and_waits_for_the_baseline(self):
        view, api = self.preview()
        self.assertEqual(view['status'], 'preview')
        self.assertIn('orders', view)  # the US session's plan is served
        crypto = view['crypto']
        self.assertEqual((crypto['status'], crypto['orders'], crypto['sleeves']), ('waiting_baseline', [], {}))
        self.assertIn('waiting for the bybit baseline', crypto['error'])
        self.assertTrue(crypto['session_at'].startswith('2026-10-09T00:10'))
        self.assertIsNone(self.venue.baseline())  # never registered by a preview
        self.assertFalse(self.venue.baseline_file.parent.exists())
        self.assertEqual((self.ex.created, api.orders), ([], []))

    def test_without_venue_keys_the_crypto_plan_is_unavailable_not_empty(self):
        # #3058: a not_configured plan was served as {sleeves: {}, orders: []}, which every reader takes as usable
        with patch.object(VenueBroker, 'configured', new_callable=PropertyMock, return_value=False):
            crypto = self.preview()[0]['crypto']
        self.assertEqual((crypto['status'], crypto['orders'], crypto['sleeves']), ('not_configured', [], {}))
        self.assertEqual(crypto['error'], f"crypto venue not configured: {live.crypto_api_detail('bybit')}")

    def test_with_a_baseline_the_preview_plans_the_crypto_session(self):
        self.venue.register_baseline()
        crypto = self.preview()[0]['crypto']
        self.assertNotIn('status', crypto)
        self.assertNotIn('error', crypto)
        self.assertEqual(crypto['venue'], 'bybit')


if __name__ == '__main__':
    unittest.main()
