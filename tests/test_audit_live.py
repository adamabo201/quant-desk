"""Audit 2026-09-25: regressions for bugs found in the live trader and the AI-ideas sleeve."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from lab.analyst import documents as analyst
from tests.trading.test_live import PRINTED, FakeAlpaca, experiment, history, synthetic_panel

NOW = datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc)


def idea(i, symbol, side='long', conviction=1.0, stop=5, target=None, horizon=5):
    return {'venue': 'alpaca', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up', 'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'}, 'invalidation': 'closes below the breakout level', 'id': i, 'symbol': symbol, 'side': side, 'stop_pct': stop, 'target_pct': target,
            'horizon_days': horizon, 'conviction': conviction, 'thesis': 't', 'sources': []}


class Prices:
    """Alpaca stand-in for the AI sleeve: snapshots at set prices, borrow status per symbol."""

    def __init__(self, prices, assets=None, orders=None):
        self.prices, self.assets, self.orders = dict(prices), assets or {}, orders or []

    def snapshots(self, symbols):  # a two-sided quote at the trade: the price check passes (#2005 holds an unquoted one)
        return {s: {'latestTrade': {'p': p, 't': PRINTED}, 'latestQuote': {'bp': p, 'ap': p}, **history(p)}
                for s, p in ((s, self.prices.get(s)) for s in symbols) if p is not None}

    def get(self, path):
        if path.startswith('/v2/orders?'):  # the bot's orders with their fills (ideas are booked from fills)
            return self.orders
        return self.assets.get(path.rsplit('/', 1)[1], {'shortable': True, 'easy_to_borrow': True})


def fill(symbol, side, qty, price, at):
    return {'symbol': symbol, 'side': side, 'qty': str(qty), 'filled_qty': str(qty), 'filled_avg_price': str(price), 'status': 'filled',
            'client_order_id': f'lab-rec-{symbol}', 'submitted_at': at.isoformat(), 'filled_at': at.isoformat()}


def run_sleeve(api, journal, doc, now, equity=100_000):
    with patch.object(analyst, 'load', lambda kind, max_age_hours=None: doc):
        return live.refresh_ai_sleeve(api, journal, equity, now)


class AISleeve(unittest.TestCase):
    def test_an_id_containing_a_colon_is_not_re_entered_every_run(self):
        # The legacy-key migration split every key on ':', so "msft:copilot" became "copilot" on the next
        # run, the posted id looked fresh again, and a second position was entered at the new price each run.
        api, journal = Prices({'MSFT': 100.0}), {'sleeves': {}}
        doc = {'at': NOW.isoformat(), 'items': [idea('msft:copilot', 'MSFT', conviction=0.5)]}
        for k in range(4):
            run_sleeve(api, journal, doc, NOW + timedelta(minutes=5 * k))
        self.assertEqual(list(journal['ai_ideas']['ideas']), ['msft:copilot'])
        self.assertEqual(journal['sleeves'][live.AI_SLEEVE]['shares'], {'MSFT': 20})

    def test_a_legacy_idea_is_not_extended_by_the_post_it_came_from(self):
        entered = NOW - timedelta(days=2)
        doc = {'at': (NOW - timedelta(days=2, minutes=5)).isoformat(), 'items': [idea('nvda-1', 'NVDA', horizon=3)]}
        key = f"{doc['at'][:10]}:nvda-1"
        journal = {'sleeves': {}, 'ai_ideas': {'closed': [], 'ideas': {key: {
            **idea('nvda-1', 'NVDA', horizon=3), 'key': key, 'entry_price': 100.0, 'entered_at': entered.isoformat(), 'shares': 20}}}}
        api = Prices({'NVDA': 101.0}, orders=[fill('NVDA', 'buy', 20, 100.0, entered + timedelta(seconds=2))])  # its entry fill
        run_sleeve(api, journal, doc, NOW)
        self.assertNotIn('horizon_from', journal['ai_ideas']['ideas']['nvda-1'])  # the horizon still counts from the entry
        out = run_sleeve(api, journal, doc, entered + timedelta(days=3, minutes=1))
        self.assertEqual((out['exiting'], journal['ai_ideas']['ideas']['nvda-1']['exit_reason']), (['NVDA'], 'horizon'))

    def test_a_legacy_closed_idea_is_not_re_entered_from_the_same_post(self):
        doc = {'at': NOW.isoformat(), 'items': [idea('nvda-1', 'NVDA')]}
        journal = {'sleeves': {}, 'ai_ideas': {'ideas': {}, 'closed': [{
            **idea('nvda-1', 'NVDA'), 'key': f"{NOW.isoformat()[:10]}:nvda-1", 'entry_price': 100.0, 'shares': 20,
            'exit_reason': 'stop', 'exited_at': (NOW + timedelta(minutes=30)).isoformat(), 'pnl': -100.0}]}}
        out = run_sleeve(Prices({'NVDA': 94.0}), journal, doc, NOW + timedelta(hours=1))
        self.assertEqual(out['opened'], [])

    def test_the_kill_rule_remembers_losses_trimmed_off_the_closed_list(self):
        closed = [{'id': 'big', 'status': 'closed', 'pnl': -800.0}] + [{'id': f'z{n}', 'status': 'closed', 'pnl': 0.0} for n in range(299)]
        journal = {'sleeves': {}, 'ai_ideas': {'ideas': {'flat': {
            **idea('flat', 'KO', horizon=1), 'key': 'flat', 'status': 'open', 'entry_price': 60.0,
            'entered_at': (NOW - timedelta(days=2)).isoformat(), 'shares': 10, 'doc_at': 'x'}}, 'closed': closed}}
        api, doc = Prices({'KO': 60.0}), {'at': NOW.isoformat(), 'items': []}
        self.assertEqual(run_sleeve(api, journal, doc, NOW, equity=100_000)['exiting'], ['KO'])  # the horizon passed
        api.orders.append(fill('KO', 'sell', 10, 60.0, NOW + timedelta(minutes=1)))  # the exit fills flat...
        out = run_sleeve(api, journal, doc, NOW + timedelta(minutes=5), equity=100_000)
        self.assertEqual(out['closed'], [('KO', 'horizon', -1.2)])  # ...less stressed costs; closing it pushes the -$800 idea off the list...
        self.assertEqual(len(journal['ai_ideas']['closed']), 300)
        self.assertTrue(out['killed'])  # ...but -$800 of the $5,000 budget (-16%) still trips the kill rule

    def test_short_idea_is_not_booked_when_the_account_cannot_borrow(self):
        api = Prices({'TSLA': 200.0}, assets={'TSLA': {'shortable': True, 'easy_to_borrow': False}})
        doc = {'at': NOW.isoformat(), 'items': [idea('t', 'TSLA', side='short')]}
        out = run_sleeve(api, {'sleeves': {}}, doc, NOW)
        self.assertEqual((out['opened'], out['skipped']), ([], {'t': 'hard to borrow at Alpaca'}))
        # #1994: nor when it only trims another sleeve's long (a real borrow once that long exits), nor at the
        # vetoed quarter-size tier (live.AI_VETO_SIZE), nor when the asset record cannot be read.
        held = {'sleeves': {'etf-sma-trend': {'shares': {'TSLA': 100}}}}
        self.assertEqual(run_sleeve(api, held, doc, NOW)['skipped'], {'t': 'hard to borrow at Alpaca'})
        vetoed = {'at': NOW.isoformat(), 'items': [], 'vetoed': [{**idea('v', 'TSLA', side='short'),
                                                                  'risk_check': {'verdict': 'veto', 'reason': 'crowded'}}]}
        self.assertEqual(run_sleeve(api, held, vetoed, NOW)['skipped'], {'v': 'hard to borrow at Alpaca'})

        class Down(Prices):
            def get(self, path):
                if path.startswith('/v2/assets/'):
                    raise OSError('assets down')
                return super().get(path)
        out = run_sleeve(Down({'TSLA': 200.0}), {'sleeves': {}}, doc, NOW)
        self.assertEqual((out['opened'], out['skipped']), ([], {'t': 'asset lookup failed (OSError)'}))


class LiveSessions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live.data, 'panel', synthetic_panel)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def at(self, hh, mm):  # 2026-09-24 in New York (UTC-4)
        return datetime(2026, 9, 24, hh + 4, mm, tzinfo=timezone.utc)

    def test_a_missed_open_session_runs_late_instead_of_losing_the_day(self):
        api = FakeAlpaca(positions={'XYZ': 5})  # an orphan the session sells: proof that orders go out
        exps = [experiment('trend', 'sma_trend', ['SPY'], {'window': 20}, 0.5)]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(analyst, 'load', lambda kind, max_age_hours=None: None):
            dry = live.run(execute=False, now=self.at(10, 30))
            late = live.run(execute=True, now=self.at(10, 30))
            after = live.run(execute=True, now=self.at(10, 36))
        self.assertEqual(dry['status'], 'idle')  # dry runs do not replay the open all day
        self.assertEqual((late['session'], late.get('late')), ('open', True))
        self.assertIn('trend', late['sleeves'])
        self.assertIn('XYZ', [o['symbol'] for o in api.orders])
        self.assertEqual(after['session'], 'reconcile')  # and the reconciler takes over as usual

    def test_an_exit_keeps_its_own_reconcile_attempts_after_the_run_it_closed_in(self):
        # Two attempts were spent entering SPY. The AI idea closed in an earlier reconcile whose exit order
        # was rejected; this run must still send the exit (a new target), not "give up after 2 attempts".
        api = FakeAlpaca(positions={'SPY': 17})
        journal = {'runs': [], 'sleeves': {'etf-sma-trend': {'shares': {}}}, 'reconcile_tries': {'day': '2026-09-24', 'SPY': {'want': 17, 'n': 2}}}
        with patch.object(analyst, 'load', lambda kind, max_age_hours=None: None):
            report = live.reconcile(api, journal, self.at(14, 0), '2026-09-24', execute=True)
            self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['orders']], [('SPY', 'sell', '17')])
            live.reconcile(api, journal, self.at(14, 5), '2026-09-24', execute=True)
            third = live.reconcile(api, journal, self.at(14, 10), '2026-09-24', execute=True)
        self.assertEqual(third['skipped'], {'SPY': 'gave up after 2 attempts today'})  # still capped per target


class IntradayStopNav(unittest.TestCase):
    def setUp(self):  # an executed stop saves the journal: into this test's own directory, never data/live (#55)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        state = patch.object(live, 'STATE_DIR', Path(self.tmp.name))
        state.start()
        self.addCleanup(state.stop)

    def test_a_stopped_out_loss_reaches_the_sleeve_nav(self):
        api = FakeAlpaca(positions={'BTCUSD': 0.1})
        api.trades = {'BTC/USD': 79000.0}
        journal = {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0}, 'marks': {'BTC/USD': 85000.0},
                                                            'capital': 10000.0, 'nav': 1.0, 'peak': 1.0}},
                   'exits': {'crypto-trend': {'BTC/USD': {'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0,
                                                          'running_high': 86000.0, 'atr': 2500.0, 'blocked': False}}}}
        live.check_intraday_stops(api, journal, NOW, execute=True)
        self.assertIn('crypto-trend', (Path(self.tmp.name) / 'state.json').read_text())  # the fired stop was saved here
        # Next session BTC closes at 90,000: the sleeve no longer holds it, but it lost $600 getting out.
        nav, _ = live.track_sleeve(journal['sleeves']['crypto-trend'], pd.Series({'BTC/USD': 90000.0}))
        self.assertAlmostEqual(nav, 1 + 8500 * (79000 / 85000 - 1) / 10000)

    def test_a_killed_sleeve_left_in_exits_fires_no_empty_stop(self):
        api = FakeAlpaca(positions={'BTCUSD': 0.1})
        api.trades = {'BTC/USD': 79000.0}
        journal = {'runs': [], 'sleeves': {}, 'exits': {'crypto-trend': {'BTC/USD': {
            'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0, 'running_high': 86000.0, 'atr': 2500.0}}}}
        self.assertEqual(live.check_intraday_stops(api, journal, NOW, execute=True), [])


if __name__ == '__main__':
    unittest.main()
