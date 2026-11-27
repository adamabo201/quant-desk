"""Audit 2026-09-25: regressions for bugs found in the Kalshi demo trader, the perps hedge/mirror, the
analyst's forecasts, intel and the data brief."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.predmarkets import kalshi_perps, kalshi_trader
from lab.analyst import documents as analyst
from lab.scanners import engine as scanners
from tests.analyst.test_analyst import analyst_clock
from tests.predmarkets.test_kalshi_perps import ABOVE_85K, NOW as PERPS_NOW, FakePerps
from tests.predmarkets.test_kalshi_trader import OPEN, FakeDemo, public, signal

NOW = datetime(2026, 9, 25, 11, 0, tzinfo=timezone.utc)


class PerpsHoldOnMissingData(unittest.TestCase):
    def test_a_bet_without_volatility_keeps_its_hedge_instead_of_unwinding_it(self):
        positions = [{'ticker': ABOVE_85K['ticker'], 'position_fp': '100'}]
        missing = set()
        exposure = kalshi_perps.target_hedges(positions, {ABOVE_85K['ticker']: ABOVE_85K}, {'BTC-USD': 85000}, {},  # vol fit failed
                                              scanners._prob, PERPS_NOW, missing)
        self.assertEqual((exposure, missing), ({}, {'BTC-USD'}))
        p = FakePerps(held={'KXBTCPERP1': -1200})
        out = kalshi_perps.rebalance(p, exposure, {'BTC-USD': 85000}, {'KXBTCPERP1': 0.0001}, hold=missing)
        self.assertEqual(p.orders, [])  # before: target 0 -> the whole short was bought back
        self.assertTrue(out[0]['status'].startswith('held'))
        # A market fetch that failed is missing data too.
        missing = set()
        kalshi_perps.target_hedges(positions, {}, {'BTC-USD': 85000}, {'BTC-USD': 0.0005}, scanners._prob, PERPS_NOW, missing)
        self.assertEqual(missing, {'BTC-USD'})

    def test_no_perps_trades_without_the_perps_balance(self):
        class Demo:
            configured = True

            def positions(self):
                return []

        class P(FakePerps):
            configured = True
            sized = []

            def balance(self):
                raise RuntimeError('kalshi demo GET /margin/balance -> 503')

            def market(self, ticker):
                self.sized.append(ticker)
                return {'contract_size': '0.001'}

        perps = P(held={'KXETHPERP1': 40.0})  # the trend-sleeve mirror: long 0.04 ETH
        journal = {'sleeves': {'crypto-trend': {'kind': 'crypto', 'capital': 1000, 'notional': {'ETH/USD': 1000}}}}

        class Con:
            """An empty scanners database (no demo bets). Since PR #107 an unreadable one makes the hedge hold instead."""
            def __init__(self):
                import sqlite3
                self.c = sqlite3.connect(':memory:')
                self.c.row_factory = sqlite3.Row

            def execute(self, *a):
                return self.c.execute(*a)

            def close(self):
                self.c.close()
        from lab.trading import live
        with patch.object(kalshi_perps, 'Kalshi', lambda *a, **k: Demo()), patch.object(kalshi_perps, 'Perps', lambda: perps), \
                patch.object(live, '_journal', lambda: journal), patch.object(scanners, '_db', Con), \
                patch.object(scanners, 'best_window', lambda con: '6h'), patch.object(scanners, '_spot', lambda p: 2500.0), \
                patch.object(scanners, '_vol_per_minute', lambda p: {'6h': 0.0005}), patch.dict('os.environ', {'KALSHI_PERPS_MIRROR': '1'}):
            out = kalshi_perps.hedge_cycle(execute=True)
        self.assertEqual(perps.orders, [])  # before: equity None -> mirror empty -> the 40-contract long was sold
        self.assertEqual(out['status'], 'skipped')


class DemoOrders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()

    def test_an_order_whose_response_was_lost_is_found_and_managed(self):
        class Lossy(FakeDemo):
            def order(self, *a, **k):
                super().order(*a, **k)  # the order reaches the exchange...
                self.cid = k['client_order_id']
                raise RuntimeError('timed out')  # ...but the response never arrives

            def resting_orders(self):
                return [{'order_id': oid, 'client_order_id': self.cid, 'ticker': signal(1)['market']}
                        for oid, st in self.status.items() if st['status'] == 'resting']
        k = Lossy(fill=2)
        rows = kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        self.assertEqual(rows[0]['status'], 'error')
        kalshi_trader.manage(self.con, k, NOW + timedelta(minutes=1))
        row = self.con.execute("SELECT * FROM demo_orders WHERE signal_id='sig1'").fetchone()
        self.assertEqual((row['order_id'], row['shard'], row['filled']), ('o1', 2, 2.0))  # adopted; its fills are the bot's
        kalshi_trader.manage(self.con, k, NOW + timedelta(minutes=11))
        self.assertEqual(k.cancelled, ['o1'])  # and a good-till-cancelled order no longer rests forever

    def test_fills_that_land_during_the_cancel_are_counted(self):
        class Racy(FakeDemo):
            def cancel(self, oid, shard, ticker):
                self.status[oid]['fill_count_fp'] = '4'  # 4 contracts traded between our read and the cancel
                super().cancel(oid, shard, ticker)
        k = Racy(fill=0)
        kalshi_trader.place(self.con, k, [signal(1)], OPEN, public, NOW)
        kalshi_trader.manage(self.con, k, NOW + timedelta(minutes=11))
        row = self.con.execute("SELECT * FROM demo_orders WHERE signal_id='sig1'").fetchone()
        self.assertEqual(row['filled'], 4.0)  # before: 0, so exits never sold these contracts
        self.assertIn('filled 4/', row['status'])


class AnalystForecasts(unittest.TestCase):
    KALSHI = {'venue': 'kalshi', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up', 'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'}, 'invalidation': 'closes below the breakout level', 'id': 'cpi', 'ticker': 'KXCPI-26SEP-T0.5', 'question': 'CPI above 0.5%?', 'probability': 0.55,
              'low': 0.45, 'high': 0.65, 'thesis': 'Gasoline up 3% in September', 'sources': []}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(analyst, 'STATE', Path(self.tmp.name) / 'analyst'), patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def post(self, at, **change):
        # lab.analyst.documents's clock is frozen at the post time: on the real clock a post stamped 2026-09-25 goes stale
        # after 36 h and kalshi_forecasts() returns nothing, so the test would fail from 2026-09-27 on.
        with patch.object(analyst, '_now', return_value=at), analyst_clock(self, datetime.fromisoformat(at)):
            analyst.save('ideas', analyst.validate('ideas', {'items': [{**self.KALSHI, **change}]}))
            return analyst.kalshi_forecasts()[0]

    def test_reposting_an_unchanged_view_does_not_open_another_demo_bet(self):
        first = self.post('2026-09-25T15:00:00+00:00')
        again = self.post('2026-09-25T18:00:00+00:00', id='cpi-v2')  # same numbers, new post time and idea id
        self.assertEqual((first['id'], scanners._version(first)), (again['id'], scanners._version(again)))
        moved = self.post('2026-09-25T19:00:00+00:00', probability=0.6)
        self.assertNotEqual(scanners._version(moved), scanners._version(first))  # a changed view is a new signal

    def test_expired_analyst_forecasts_are_still_scored_at_settlement(self):
        con = scanners._db()
        con.execute('INSERT INTO forecast_marks(forecast_id,version,market,at,ai_p,low,high,bid,ask,last,ext_p) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    ('analyst-KXCPI-26SEP-T0.5', 'v', 'KXCPI-26SEP-T0.5', '2026-09-20T10:00:00+00:00', 0.55, 0.45, 0.65, 0.40, 0.44, None, None))
        con.commit()
        with patch.object(scanners, 'load_forecasts', lambda: []), patch.object(scanners, '_market_result', lambda t: 1.0), \
                patch.object(scanners.activity, 'log', lambda *a, **k: None):
            scanners.resolve(con)
        row = con.execute('SELECT * FROM forecast_outcomes').fetchone()
        self.assertEqual((row['forecast_id'], row['outcome'], row['ai_p']), ('analyst-KXCPI-26SEP-T0.5', 1.0, 0.55))
        con.close()

    def test_ids_are_plain_and_unique(self):
        idea = {'venue': 'alpaca', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up', 'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'}, 'invalidation': 'closes below the breakout level', 'id': 'msft:copilot', 'symbol': 'MSFT', 'side': 'long', 'stop_pct': 4, 'thesis': 'x'}
        self.assertEqual(analyst.validate('ideas', {'items': [idea]})['items'][0]['id'], 'msft-copilot')
        with self.assertRaisesRegex(ValueError, 'unique'):
            analyst.validate('ideas', {'items': [idea, {**idea, 'id': 'msft-copilot', 'symbol': 'NVDA'}]})
        with self.assertRaisesRegex(ValueError, 'one Kalshi idea per ticker'):
            analyst.validate('ideas', {'items': [self.KALSHI, {**self.KALSHI, 'id': 'cpi-2'}]})


class HeldNamesAndBrief(unittest.TestCase):
    def test_held_names_survive_the_symbol_filter_and_the_row_cap(self):
        from lab.desk import intel
        gainers = [{'symbol': f'N{k:02d}', 'price': 50.0, 'percent_change': 30.0 - k} for k in range(20)]
        gainers.append({'symbol': 'ABCDW', 'price': 20.0, 'percent_change': 1.0})  # held, though it looks like a warrant

        def fake_get(url, headers=None, timeout=20):
            if 'movers' in url:
                return {'gainers': gainers + [{'symbol': 'N19X', 'price': 50.0, 'percent_change': 0.5}], 'losers': []}
            if 'most-actives' in url:
                return {'most_actives': []}
            return {'news': []}
        with patch.object(intel, '_get', fake_get), patch.dict('os.environ', {'ALPACA_STRATEGY_KEY': 'k', 'ALPACA_STRATEGY_SECRET': 's'}), \
                patch.object(intel, 'overview', lambda h: {}), patch.object(intel, 'standouts', lambda *a: []), \
                patch.object(intel, 'calendar', lambda now: []):
            out = intel.run(['ABCDW', 'N19'])
        symbols = [r['symbol'] for r in out['gainers']]
        self.assertEqual(len(symbols), 17)  # the top 15 plus the two held names ranked below them
        self.assertIn('ABCDW', symbols)
        self.assertIn('N19', symbols)

    def test_a_flat_market_is_a_price_not_a_missing_one(self):
        from lab.desk import brief
        f = brief.facts({'overview': {'groups': [{'name': 'World', 'rows': [
            {'label': 'Japan', 'change_pct': 0.0}, {'label': 'UK', 'change_pct': -0.4}, {'label': 'India', 'change_pct': -0.9}]}]}},
            {}, {}, [], [])
        world = next(p for p in brief.compose(f)['points'] if p['title'] == 'World markets')
        self.assertEqual(world['detail'], 'Best Japan +0.0%, worst India -0.9%.')


if __name__ == '__main__':
    unittest.main()
