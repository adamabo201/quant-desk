"""ADR 0010: flattening the Alpaca crypto positions before the sleeves move venue."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from lab.trading import live, switch_crypto_venue as sw
from lab.accounting import fill_nav
from lab.venues import broker_shape
from tests.trading.test_live import FillingAlpaca
from tests.test_seeded_coins import Account
from tests.test_session_rejections import Clock

NOW = datetime(2026, 10, 25, 0, 20, tzinfo=timezone.utc)


def journal_with_sleeve(qty=0.5):
    j = {'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 50.0}, 'marks': {'BTC/USD': 100.0}}}, 'runs': []}
    fill_nav.seed(j, 'crypto', {'BTC/USD': qty}, {'BTC/USD': 100.0}, NOW.isoformat())
    return j


class Flatten(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch.object(live, 'STATE_DIR', Path(self.tmp.name)).start()
        patch.object(sw.time, 'sleep', lambda s: None).start()
        self.addCleanup(patch.stopall)

    def api(self):
        api = FillingAlpaca(positions={'BTCUSD': 0.5, 'SPY': 10})  # crypto 0.5 BTC marked at 100 USD each (50 USD)
        api.clock, api.fill_price = NOW, 99.0
        return api

    def test_plan_only_sends_nothing_and_names_every_sell(self):
        api = self.api()
        out = sw.flatten_alpaca_crypto(api, journal_with_sleeve(), NOW, execute=False)
        self.assertEqual(api.orders, [])
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in out['orders']], [('BTC/USD', 'sell', '0.5')])
        self.assertEqual(out['orders'][0]['checks']['ladder'][0], {'name': 'switch', 'status': 'withheld', 'detail': out['orders'][0]['checks']['ladder'][0]['detail']})
        self.assertEqual((out['executed'], out['flatten'], out['positions']['BTC/USD']['qty']), (False, True, 0.5))

    def test_execute_sells_the_whole_position_and_settles_it_before_saving(self):
        api = self.api()
        j = journal_with_sleeve()
        out = sw.flatten_alpaca_crypto(api, j, NOW, execute=True)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('BTC/USD', 'sell', '0.5')])
        self.assertTrue(api.orders[0]['client_order_id'].startswith('lab-2026-10-25-crypto-flatten-0020-BTCUSD-'))
        self.assertEqual((out['unsettled'], out['unreconciled']), ([], {}))
        self.assertEqual(j['fill_book']['pending'], {})
        self.assertEqual(j['runs'][-1]['id'], '2026-10-25-crypto-flatten')
        self.assertEqual(j['sleeves']['crypto-trend']['notional'], {'BTC/USD': 50.0})  # the target stays for the new venue
        self.assertTrue((Path(self.tmp.name) / 'state.json').exists())

    def test_a_position_over_the_ceiling_goes_in_several_orders_under_it(self):
        api = self.api()
        with patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': '20'}):  # 50 USD held, 18 USD per order: three sells
            out = sw.flatten_alpaca_crypto(api, journal_with_sleeve(), NOW, execute=True)
        qtys = [float(o['qty']) for o in api.orders]
        self.assertEqual(len(qtys), 3)
        self.assertAlmostEqual(sum(qtys), 0.5)
        self.assertEqual(api.orders[-1]['qty'], '0.166666667')
        self.assertFalse(any(str(o.get('result', '')).startswith('withheld') for o in out['orders']))

    def test_seed_equity_records_the_venues_equity_through_the_broker(self):
        from lab.venues.broker_shape import VenueBroker
        from tests.test_venue_broker import FakeSpotVenue
        broker = VenueBroker(FakeSpotVenue(), Path(self.tmp.name))
        with patch.object(live, 'crypto_api', return_value=broker):
            out = sw.seed_equity('bybit')
        self.assertEqual((out['status'], float(out['equity']), out['last_equity']), ('ok', 50_000.0, None))
        self.assertTrue((Path(self.tmp.name) / broker_shape.EQUITY_FILE).exists())

    def test_execute_refuses_while_a_session_wrote_the_journal_recently(self):
        api = self.api()
        state = Path(self.tmp.name) / 'state.json'
        state.write_text('{}')
        stamp = (NOW - sw.timedelta(minutes=2)).timestamp()
        os.utime(state, (stamp, stamp))  # its real mtime too, for the unpatched check below (whatever the wall clock)
        with patch.object(sw, 'datetime') as dt:  # the file is 2 minutes old
            dt.fromtimestamp = lambda ts, tz: NOW - sw.timedelta(minutes=2)
            out = sw.flatten_alpaca_crypto(api, journal_with_sleeve(), NOW, execute=True)
        self.assertEqual((out['status'], out['executed'], api.orders), ('journal_busy', False, []))
        self.assertIn('a session may be running', out['detail'])
        self.assertIsNone(sw.journal_busy(NOW + sw.SESSION_QUIET * 2))  # quiet again later
        self.assertEqual(sw.flatten_alpaca_crypto(api, journal_with_sleeve(), NOW, execute=False)['executed'], False)  # a plan never waits

    def test_the_flatten_run_is_not_the_days_crypto_session(self):
        api = self.api()
        j = journal_with_sleeve()
        out = sw.flatten_alpaca_crypto(api, j, NOW, execute=True)
        self.assertEqual(out['session'], 'crypto-flatten')
        self.assertEqual(live.crypto_session_record(j, expected=True)['last'], None)  # the real session is still owed

    def test_the_journal_is_saved_after_each_sell(self):
        api = self.api()
        saves = []
        with patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': '20'}), patch.object(sw, '_save', lambda j: saves.append(len(api.orders))):
            sw.flatten_alpaca_crypto(api, journal_with_sleeve(), NOW, execute=True)
        self.assertEqual(saves, [1, 2, 3, 3])  # one save per sell, then the final one

    def test_seed_equity_names_the_day_the_breaker_arms(self):
        from lab.venues.broker_shape import VenueBroker
        from tests.test_venue_broker import FakeSpotVenue
        broker = VenueBroker(FakeSpotVenue(), Path(self.tmp.name))
        today = datetime.now(timezone.utc).date()
        with patch.object(live, 'crypto_api', return_value=broker):
            first = sw.seed_equity('bybit')
            (Path(self.tmp.name) / broker_shape.EQUITY_FILE).write_text('{"%s": 49000.0, "%s": 50000.0}' % ((today - sw.timedelta(days=1)).isoformat(), today.isoformat()))
            second = sw.seed_equity('bybit')
        self.assertEqual(first['breaker_armed_from'], (today + sw.timedelta(days=1)).isoformat())
        self.assertIn('disarmed', first['note'])
        self.assertEqual((second['breaker_armed_from'], second['last_equity']), (today.isoformat(), '49000.0'))

    def test_staging_sends_nothing(self):
        api = self.api()
        with patch.dict(os.environ, {'STAGING': '1'}):
            out = sw.flatten_alpaca_crypto(api, journal_with_sleeve(), NOW, execute=True)
        self.assertEqual((out['status'], api.orders), ('skipped', []))


def crypto_exp(name='crypto-trend'):
    return SimpleNamespace(name=name, universe=['BTC/USD'], allocation=0.1, tier='promoted', strategy='x', fixed={})


def session(api, journal, day, venue):
    """One crypto session on ``venue`` (targets flat, so it sends nothing): the session loop as the trader runs it."""
    exp = crypto_exp()
    panel = {'close': pd.DataFrame({'BTC/USD': [100.0]}, index=pd.to_datetime([f'2026-10-{26 + day}']))}
    with patch.object(live, 'passing', return_value=[exp]), patch.object(live, 'is_crypto', return_value=True), \
            patch.object(live, '_killed', return_value=False), patch.object(live, 'CRYPTO_VENUE', venue), \
            patch.object(live, 'sleeve_targets', return_value={'BTC/USD': 0.0}), patch.object(live, 'explain', return_value={}), \
            patch.object(live.exits, 'rule_for', return_value=None), patch.object(live, 'crypto_buy_holds', return_value={}), \
            patch.object(live.data, 'panel', return_value=panel), patch.object(live, 'coinbase_mid', side_effect=OSError('offline')), \
            patch.object(live, '_capture_now', Clock()), patch.object(live, '_fill_sync', return_value=None), \
            patch.object(live, 'stale_quotes', return_value={}), patch.object(live, 'latest_crypto_trades', return_value={}):
        at = datetime(2026, 10, 27 + day, 0, 11, tzinfo=timezone.utc)
        return live._plan_crypto(api, journal, at, f'2026-10-{27 + day}-crypto', True)


def epoch(journal, to, **kw):
    with patch.object(live, 'passing', return_value=[crypto_exp()]), patch.object(live, 'is_crypto', return_value=True):
        return sw.start_venue_epoch(journal, to, NOW, **kw)


def at_drawdown(venue='alpaca', qty=0.0):
    """crypto-trend 24% under its peak (one point above a -25% kill), its fill book flat after the flatten."""
    j = journal_with_sleeve(qty)
    j['sleeves']['crypto-trend'].update(nav=0.76, peak=1.0, capital=9895.0)
    j['fill_book']['sleeves']['crypto-trend'].update(nav=0.94, peak=1.0174, capital=9895.0, valued=True,
                                                     inception='2026-09-27T00:10:32+00:00')
    j['killed'] = {'crypto-basket': {'at': '2026-10-20T00:10:00+00:00', 'drawdown': -0.26}}
    j['crypto_venue'] = venue
    return j


class VenueEpoch(unittest.TestCase):
    """LEDGER 2026-11-09 #468: the kill basis carries over a venue switch; only the fill-NAV record gets a new epoch,
    and only through the explicit tool, which records the target venue (risk BLOCK 8ccef2bfb488, #1918)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch.object(live, 'STATE_DIR', Path(self.tmp.name)).start()
        patch.object(sw.time, 'sleep', lambda s: None).start()
        self.addCleanup(patch.stopall)

    def test_the_epoch_keeps_the_kill_basis_and_latched_kills_and_records_the_target(self):
        j = at_drawdown()
        out = epoch(j, 'bybit')
        self.assertEqual((out['status'], out['venue_from'], out['venue_to'], out['epochs']), ('ok', 'alpaca', 'bybit', ['crypto-trend']))
        self.assertEqual((j['sleeves']['crypto-trend']['nav'], j['sleeves']['crypto-trend']['peak']), (0.76, 1.0))
        self.assertEqual(j['killed'], {'crypto-basket': {'at': '2026-10-20T00:10:00+00:00', 'drawdown': -0.26}})
        self.assertEqual(j['crypto_venue'], 'bybit')
        closed = j['fill_book']['closed']
        self.assertEqual([(c['sleeve'], c['venue'], c['nav']) for c in closed], [('crypto-trend', 'alpaca', 0.94)])
        self.assertNotIn('closed_sleeves', j)  # the model record is the kill basis: never archived or restarted
        stub = j['fill_book']['sleeves']['crypto-trend']
        self.assertEqual((stub['valued'], stub['epoch_start'], stub['venue'], stub['qty']), (False, 'model', 'bybit', {}))

    def test_a_dry_run_writes_nothing(self):
        j = at_drawdown()
        before = repr(j)
        out = epoch(j, 'bybit', execute=False)
        self.assertEqual((out['status'], out['executed'], out['epochs']), ('ok', False, ['crypto-trend']))
        self.assertEqual(repr(j), before)

    def test_a_book_still_holding_coins_is_refused_and_nothing_written(self):
        j = at_drawdown(qty=0.5)
        before = repr(j)
        out = epoch(j, 'bybit')
        self.assertEqual(out['status'], 'not_flat')
        self.assertIn('crypto-trend', out['detail'])
        self.assertEqual(repr(j), before)

    def test_passing_failing_aborts_the_switch_visibly(self):
        j = at_drawdown()
        before = repr(j)
        with patch.object(live, 'passing', side_effect=RuntimeError('registry unreadable')):
            with self.assertRaises(RuntimeError):
                sw.start_venue_epoch(j, 'bybit', NOW)
        self.assertEqual(repr(j), before)

    def test_a_paused_sleeve_book_is_kept_and_named(self):
        j = at_drawdown()
        book = dict(j['fill_book']['sleeves']['crypto-trend'])
        with patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': {'decided': '2026-10-24', 'by': 'user', 'reason': 'test'}}):
            out = epoch(j, 'bybit')
        self.assertEqual(out['epochs'], [])
        self.assertEqual(list(out['paused_kept']), ['crypto-trend'])
        self.assertIn('paused', out['paused_kept']['crypto-trend'])
        self.assertEqual(j['fill_book']['sleeves']['crypto-trend'], book)
        self.assertNotIn('closed', j['fill_book'])
        self.assertEqual(j['crypto_venue_switches'][-1]['paused_kept'], ['crypto-trend'])

    def test_a_sleeve_paused_only_on_alpaca_starts_a_new_book_on_bybit(self):
        j = at_drawdown()
        with patch.dict(live.SLEEVE_PAUSES, {'crypto-trend': {'decided': '2026-10-24', 'by': 'user', 'reason': 'test',
                                                              'venue': 'alpaca'}}):
            out = epoch(j, 'bybit')
        self.assertEqual((out['epochs'], out['paused_kept']), (['crypto-trend'], {}))
        self.assertEqual(j['fill_book']['sleeves']['crypto-trend']['venue'], 'bybit')

    def test_re_run_is_a_no_op_and_rollback_starts_one_more_epoch(self):
        j = at_drawdown()
        epoch(j, 'bybit')
        again = epoch(j, 'bybit')
        self.assertEqual((again['status'], len(j['fill_book']['closed'])), ('already', 1))
        back = epoch(j, 'alpaca')  # rollback: the bybit stub ends, the kill basis still carries
        self.assertEqual((back['status'], back['venue_from'], j['crypto_venue']), ('ok', 'bybit', 'alpaca'))
        self.assertEqual([c['venue'] for c in j['fill_book']['closed']], ['alpaca', 'bybit'])
        self.assertEqual((j['sleeves']['crypto-trend']['nav'], j['sleeves']['crypto-trend']['peak']), (0.76, 1.0))

    def test_flatten_then_epoch_then_two_sessions_archive_once_and_fill_starts_at_the_model_nav(self):
        j = at_drawdown(qty=0.5)
        alpaca = FillingAlpaca(positions={'BTCUSD': 0.5})
        alpaca.clock, alpaca.fill_price = NOW, 99.0
        sw.flatten_alpaca_crypto(alpaca, j, NOW, execute=True)
        self.assertEqual((j['crypto_venue'], j['fill_book'].get('closed')), ('alpaca', None))  # the flatten switches nothing
        self.assertEqual(epoch(j, 'bybit')['status'], 'not_flat')  # the fake reports no fill activity: the book still holds
        j['fill_book']['sleeves']['crypto-trend']['qty'] = {'BTC/USD': 0.0}  # the sells settled (fill_nav.sync)
        self.assertEqual(epoch(j, 'bybit')['status'], 'ok')
        bybit = Account({})
        r1, r2 = session(bybit, j, 0, 'bybit'), session(bybit, j, 1, 'bybit')
        self.assertEqual(len(j['fill_book']['closed']), 1)
        self.assertNotIn('venue_mismatch', r1)
        first = [r for r in j['fill_book']['outbox'] if r['status'] == 'inception'][-1]
        self.assertEqual((first['venue'], first['fill_nav'], first['divergence']), ('bybit', first['model_nav'], 0.0))
        self.assertLess(first['model_nav'], 0.8)  # the drawdown carried: no restart at 1.0
        self.assertEqual(j['sleeves']['crypto-trend']['peak'], 1.0)
        self.assertIn('venue switch', first['reason'])
        self.assertEqual((r2['sleeves']['crypto-trend']['fill_status'], r2['sleeves']['crypto-trend']['divergence']), ('reconciled', 0.0))


class SessionLoopNeverResets(unittest.TestCase):
    """The session loop never touches the kill basis or the fill record on a venue change: a config change (switch,
    restart, re-run, rollback, env flip) only reports the mismatch until the explicit tool is run."""

    def setUp(self):
        patch.object(live, 'STATE_DIR', Path(tempfile.mkdtemp())).start()
        self.addCleanup(patch.stopall)

    def test_a_venue_change_in_the_env_resets_nothing_and_is_reported(self):
        for was, now in (('alpaca', 'bybit'), ('bybit', 'alpaca')):  # a switch, and a rollback
            with self.subTest(was=was, now=now):
                j = at_drawdown(venue=was)
                report = session(Account({}), j, 0, now)
                session(Account({}), j, 0, now)  # a re-run of the same session
                self.assertEqual(j['sleeves']['crypto-trend']['peak'], 1.0)
                self.assertLess(j['sleeves']['crypto-trend']['nav'], 0.8)
                self.assertNotIn('closed', j['fill_book'])
                self.assertEqual(j['crypto_venue'], was)
                self.assertEqual((report['venue_mismatch']['journal'], report['venue_mismatch']['env']), (was, now))
                self.assertIn('lab.trading.switch_crypto_venue epoch --to ' + now, report['venue_mismatch']['detail'])
                self.assertIn('crypto-trend', j['fill_book']['sleeves'])  # the old epoch's book is still the live one

    def test_a_journal_without_a_venue_records_it_and_resets_nothing(self):
        j = at_drawdown()
        del j['crypto_venue']  # production today: nothing wrote one before
        report = session(Account({}), j, 0, 'bybit')
        self.assertEqual(j['crypto_venue'], 'bybit')
        self.assertNotIn('venue_mismatch', report)
        self.assertNotIn('closed', j['fill_book'])
        self.assertEqual(j['sleeves']['crypto-trend']['peak'], 1.0)


class EpochHistory(unittest.TestCase):
    def test_the_archived_epoch_keeps_its_own_inception(self):
        recs = [
            {'sleeve': 's', 'at': '2026-10-23T00:10:00Z', 'model_nav': 0.94, 'fill_nav': 0.93, 'divergence': 0.01,
             'status': 'reconciled', 'inception': '2026-09-27T00:10:32Z', 'venue': 'alpaca'},
            {'sleeve': 's', 'at': '2026-10-27T00:11:00Z', 'model_nav': 0.95, 'fill_nav': 0.95, 'divergence': 0.0,
             'status': 'inception', 'inception': '2026-10-27T00:11:00Z', 'venue': 'bybit'},
        ]
        h = fill_nav.history(recs)['s']
        self.assertEqual((h['inception'], h['venue']), ('2026-10-27T00:11:00Z', 'bybit'))
        self.assertEqual(len(h['epochs']), 1)
        old = h['epochs'][0]
        self.assertEqual((old['inception'], old['venue'], old['fill'][-1][1]), ('2026-09-27T00:10:32Z', 'alpaca', 0.93))
        self.assertEqual(h['fill'], [['2026-10-27T00:11:00Z', 0.95]])


if __name__ == '__main__':
    unittest.main()
