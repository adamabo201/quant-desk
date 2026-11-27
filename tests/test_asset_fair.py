import math
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

from lab.predmarkets import kalshi_names, paper_book
from lab.scanners import engine as scanners
from lab.predmarkets.event_match import stressed_fee

NY = ZoneInfo('America/New_York')


def ny(*args):
    return datetime(*args, tzinfo=NY).astimezone(timezone.utc)


class Pricing(unittest.TestCase):
    def test_every_strike_type(self):
        level, sig, mins = 7700.0, 0.0004, 60
        geq = scanners.asset_prob({'strike_type': 'greater_or_equal', 'floor_strike': 7720}, level, sig, mins)
        gt = scanners.asset_prob({'strike_type': 'greater', 'floor_strike': 7720}, level, sig, mins)
        lt = scanners.asset_prob({'strike_type': 'less', 'cap_strike': 7720}, level, sig, mins)
        leq = scanners.asset_prob({'strike_type': 'less_or_equal', 'cap_strike': 7720}, level, sig, mins)
        self.assertAlmostEqual(geq, gt)          # continuous model: >= and > coincide
        self.assertAlmostEqual(gt + lt, 1.0)
        self.assertAlmostEqual(lt, leq)
        self.assertLess(gt, 0.5)                 # strike above the level
        between = scanners.asset_prob({'strike_type': 'between', 'floor_strike': 7680, 'cap_strike': 7720}, level, sig, mins)
        lower = scanners.asset_prob({'strike_type': 'greater', 'floor_strike': 7680}, level, sig, mins)
        self.assertAlmostEqual(between, lower - gt)
        self.assertIsNone(scanners.asset_prob({'strike_type': 'custom', 'floor_strike': 1}, level, sig, mins))
        self.assertIsNone(scanners.asset_prob({'strike_type': 'greater', 'floor_strike': 7720}, level, 0.0, mins))

    def test_ratio_maps_the_proxy_onto_the_settlement_value(self):
        ratio = scanners.asset_ratio(7704.13, 767.29)  # S&P close / SPY at the same minute
        self.assertAlmostEqual(770.0 * ratio, 770.0 / 767.29 * 7704.13)
        self.assertIsNone(scanners.asset_ratio(7704.13, 0))
        self.assertIsNone(scanners.asset_ratio(None, 767.29))

    def test_trade_uses_the_stressed_fee_and_the_3c_bar(self):
        side, price, fee_, edge = scanners.asset_trade(0.70, 0.60, 0.62)
        self.assertEqual((side, price), ('yes', 0.62))
        self.assertAlmostEqual(fee_, stressed_fee(0.62))
        self.assertAlmostEqual(edge, 0.70 - 0.62 - 0.02)
        self.assertEqual(scanners.asset_trade(0.20, 0.30, 0.32)[:2], ('no', 0.70))
        self.assertIsNone(scanners.asset_trade(0.645, 0.60, 0.62))   # 2.5c after fee: below the bar
        self.assertIsNone(scanners.asset_trade(0.9999, 0.985, 0.99))   # price above 98c
        self.assertIsNone(scanners.asset_trade(0.7, 0.0, 0.62))        # one-sided book


class Clock(unittest.TestCase):
    def test_equity_session(self):
        self.assertTrue(scanners.clock_open('equity', ny(2026, 9, 25, 9, 30)))
        self.assertFalse(scanners.clock_open('equity', ny(2026, 9, 25, 9, 29)))
        self.assertFalse(scanners.clock_open('equity', ny(2026, 9, 25, 16, 0)))
        self.assertFalse(scanners.clock_open('equity', ny(2026, 9, 26, 12, 0)))  # Saturday
        self.assertFalse(scanners.clock_open('equity', ny(2026, 9, 7, 12, 0)))   # Labor Day

    def test_cme_week(self):
        self.assertTrue(scanners.clock_open('cme', ny(2026, 9, 27, 18, 30)))    # Sunday evening
        self.assertFalse(scanners.clock_open('cme', ny(2026, 9, 27, 12, 0)))    # Sunday midday
        self.assertFalse(scanners.clock_open('cme', ny(2026, 9, 25, 17, 30)))   # Friday after the close
        self.assertFalse(scanners.clock_open('cme', ny(2026, 9, 24, 17, 30)))   # daily break
        self.assertTrue(scanners.clock_open('cme', ny(2026, 9, 24, 3, 0)))

    def test_variance_clock_minutes(self):
        m = scanners.clock_minutes
        self.assertEqual(m('equity', ny(2026, 9, 25, 15, 0), ny(2026, 9, 25, 16, 0)), 60)
        self.assertEqual(m('equity', ny(2026, 9, 24, 16, 0), ny(2026, 9, 25, 10, 0), gap=100), 30 + 100)
        self.assertEqual(m('equity', ny(2026, 9, 25, 15, 0), ny(2026, 9, 28, 10, 0), gap=100), 60 + 30 + 100)  # weekend: one opening bell
        self.assertEqual(m('equity', ny(2026, 9, 4, 15, 0), ny(2026, 9, 8, 10, 0), gap=100), 60 + 30 + 100)    # Labor Day skipped
        self.assertEqual(m('cme', ny(2026, 9, 25, 16, 0), ny(2026, 9, 28, 10, 0)), 60 + 16 * 60)             # Fri 16-17, Sun 18 - Mon 10
        self.assertEqual(m('cme', ny(2026, 9, 24, 16, 0), ny(2026, 9, 24, 19, 0)), 60 + 60)                   # the 17-18 break is skipped
        self.assertEqual(m('equity', ny(2026, 9, 25, 16, 0), ny(2026, 9, 25, 15, 0)), 0)

    def test_session_returns_skip_overnight_jumps(self):
        bars = [(ny(2026, 9, 24, 15, 50), 100.0), (ny(2026, 9, 24, 15, 55), 101.0),
                (ny(2026, 9, 25, 9, 30), 110.0), (ny(2026, 9, 25, 9, 35), 111.0), (ny(2026, 9, 25, 9, 36), 110.0)]
        rets = scanners.session_returns(bars, 'equity')
        self.assertEqual(len(rets), 2)  # 15:50->15:55 and 09:30->09:35 (last close of the bucket); no overnight return
        self.assertAlmostEqual(rets[0][1], math.log(101 / 100))
        self.assertAlmostEqual(rets[1][1], math.log(110 / 110))

    def test_window_sigmas_and_implied(self):
        rets = [(None, 0.001 * (1 if i % 2 else -1), 5.0) for i in range(400)]
        s = scanners.window_sigmas(rets)
        for w in ('1h', '1d', '5d'):
            self.assertAlmostEqual(s[w], 0.001 / math.sqrt(5))
        self.assertEqual(set(scanners.window_sigmas(rets[:20])), {'1h'})  # not enough history for 1d/5d
        self.assertAlmostEqual(scanners.implied_sigma(16.0, 'equity', gap=110), 0.16 / math.sqrt(252 * 500))
        self.assertAlmostEqual(scanners.implied_sigma(16.0, 'cme'), 0.16 / math.sqrt(252 * 1380))
        self.assertIsNone(scanners.implied_sigma(None, 'equity'))


class Scanner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite')
        self.p.start()
        self.con = scanners._db()

    def tearDown(self):
        self.con.close()
        self.p.stop()
        self.tmp.cleanup()

    def test_per_series_scorecards_feed_the_gate(self):
        def add(i, market, pnl):
            self.con.execute("INSERT INTO signals(id,scanner,created_at,market,close_at,side,price,fee,model_p,market_p,edge,meta,"
                             "resolved_at,outcome,pnl) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (f's{i}', 'asset_fair', '2026-09-25T13:00:00Z', market, '2026-09-25T14:00:00Z', 'yes', 0.5, 0.02,
                              0.6, 0.5, 0.08, '{}', '2026-09-25T14:05:00Z', 1, pnl))
        for i in range(60):  # 60 losing index events, 3 winning oil events
            add(i, f'KXINXU-EV{i}-T1', -0.05 - 0.01 * (i % 3))
        for i in range(3):
            add(100 + i, f'KXWTI-EV{i}-T1', 0.05 + 0.01 * i)
        cards = scanners.scorecards(self.con)
        self.assertEqual(cards['asset_fair']['status'], 'failing')
        self.assertEqual(cards['asset_fair']['by_series']['KXINXU']['status'], 'failing')
        self.assertEqual(cards['asset_fair']['by_series']['KXWTI']['events'], 3)
        g = scanners.gates(cards)
        self.assertEqual((g['asset_fair'], g['asset_fair:KXINXU'], g['asset_fair:KXWTI']), ('failing', 'failing', 'incubating'))
        # asset_fair stopped on 2026-11-22: its stored signals keep scoring per series, and none may trade, even promising
        self.assertFalse(paper_book.allowed({'scanner': 'asset_fair', 'market': 'KXWTI-EV9-T1'},
                                            {**g, 'asset_fair': 'promising', 'asset_fair:KXWTI': 'promising'}))

    def test_window_competition_per_underlying(self):
        for i in range(40):
            y = float(i % 2)
            for window, p in (('1h', 0.5), ('1d', 0.5), ('5d', 0.9 if y else 0.1)):
                self.con.execute('INSERT INTO asset_calibration VALUES(?,?,?,?,?,?,?,?,?)',
                                 (f'KXINXU-EV{i % 4}-T{i}', window, 'SPX', 'a', 'b', p, 0.5, 0.02, y))
        self.assertEqual(scanners.best_asset_window(self.con, 'SPX'), '5d')
        self.assertEqual(scanners.best_asset_window(self.con, 'GOLD'), scanners.ASSET_DEFAULT_WINDOW)
        cal = scanners.scorecards(self.con)['asset_calibration']['SPX']
        self.assertEqual(cal['chosen_window'], '5d')
        self.assertEqual({w['window']: w['events'] for w in cal['windows']}, {'1h': 4, '1d': 4, '5d': 4})


class Trading(unittest.TestCase):
    def test_the_stopped_scanners_never_trade(self):
        # 2026-11-22, owner (simplify step 13): asset_fair, crypto_fair and weather_fair left paper_book.SCANNERS.
        for scanner, market in (('asset_fair', 'KXWTI-26SEP28-T99.99'), ('crypto_fair', 'KXBTCD-X-T1'),
                                ('weather_fair', 'KXHIGHNY-X-B70.5'), ('news_drift', 'SPY')):
            promising = {scanner: 'promising', f"{scanner}:{market.split('-')[0]}": 'promising'}
            self.assertFalse(paper_book.allowed({'scanner': scanner, 'market': market}, promising), scanner)
        self.assertFalse(hasattr(paper_book, 'ASSET_TRADE_SERIES'))
        self.assertFalse(paper_book.allowed({'scanner': 'event_consensus', 'market': 'KXNFLGAME-X-A'}, {'event_consensus': 'inconclusive'}))
        self.assertTrue(paper_book.allowed({'scanner': 'event_consensus', 'market': 'KXNFLGAME-X-A'}, {'event_consensus': 'promising'}))


class Names(unittest.TestCase):
    def test_index_gold_oil_names(self):
        f = kalshi_names.format_name
        cases = [
            ({'ticker': 'KXINXU-26SEP25H1400-T6650', 'strike_type': 'greater_or_equal', 'floor_strike': 6650,
              'close_time': '2026-09-25T18:00:00Z'}, 'S&P 500 6,650 or above at 2pm ET, Sep 25'),
            ({'ticker': 'KXINX-26SEP25H1600-T7974.9999', 'strike_type': 'greater', 'floor_strike': 7974.9999,
              'close_time': '2026-09-25T20:00:00Z'}, 'S&P 500 7,975 or above at 4pm ET, Sep 25'),
            ({'ticker': 'KXINX-26SEP25H1600-B7262', 'strike_type': 'between', 'floor_strike': 7250, 'cap_strike': 7274.9999,
              'close_time': '2026-09-25T20:00:00Z'}, 'S&P 500 between 7,250 and 7,275 at 4pm ET, Sep 25'),
            ({'ticker': 'KXINX-26SEP25H1600-T7275', 'strike_type': 'less', 'cap_strike': 7275,
              'close_time': '2026-09-25T20:00:00Z'}, 'S&P 500 below 7,275 at 4pm ET, Sep 25'),
            ({'ticker': 'KXNASDAQ100U-26SEP25H1100-T32390', 'strike_type': 'greater_or_equal', 'floor_strike': 32390,
              'close_time': '2026-09-25T15:00:00Z'}, 'Nasdaq-100 32,390 or above at 11am ET, Sep 25'),
            ({'ticker': 'KXGOLDW-26SEP2517-T4722.99', 'strike_type': 'greater', 'floor_strike': 4722.99,
              'close_time': '2026-09-25T21:00:00Z'}, 'Gold $4,723 or above at 5pm ET, Sep 25 (weekly)'),
            ({'ticker': 'KXGOLDD-26SEP2817-T4481', 'strike_type': 'greater', 'floor_strike': 4481,
              'close_time': '2026-09-28T21:00:00Z'}, 'Gold above $4,481 at 5pm ET, Sep 28'),
            ({'ticker': 'KXWTI-26SEP2814-T99.49', 'strike_type': 'greater', 'floor_strike': 99.49,
              'close_time': '2026-09-28T18:30:00Z'}, 'WTI crude settles $99.50 or above, Sep 28'),
            ({'ticker': 'KXEURUSD-26SEP2810-T1.15199', 'strike_type': 'greater', 'floor_strike': 1.15199,
              'close_time': '2026-09-28T14:00:00Z'}, 'EUR/USD 1.15200 or above at 10am ET, Sep 28'),
        ]
        for market, want in cases:
            self.assertEqual(f(market), want)
        # unknown strike shapes fall back to the title
        self.assertEqual(f({'ticker': 'KXINX-X-Y', 'strike_type': 'custom', 'title': 'Something', 'close_time': '2026-09-25T20:00:00Z'}),
                         'Something')


class Study(unittest.TestCase):
    def test_ratio_uses_only_settled_anchors_and_tracking(self):
        from lab.research.studies import kalshi_assets as ka
        t0 = int(ny(2026, 9, 24, 16, 0).timestamp())
        idx = pd.DatetimeIndex([datetime.fromtimestamp(t0 - 60 + i * 60, timezone.utc) for i in range(3)]
                               + [datetime.fromtimestamp(t0 + 86400 - 60, timezone.utc)])
        closes = pd.Series([100.0, 101.0, 102.0, 110.0], index=idx)
        proxy = ka.Proxy('X', closes, 'cme')
        self.assertEqual(proxy.price_at(t0, 10), 100.0)           # the bar that ended at t0
        self.assertIsNone(proxy.price_at(t0 + 3600, 10))          # stale
        anchors = [(t0, 1000.0), (t0 + 86400, 1111.0)]
        r, at = ka.ratio_at(anchors, proxy, t0 + 600, 90)
        self.assertEqual((r, at), (10.0, t0))
        r, at = ka.ratio_at(anchors, proxy, t0 + 86400 + 60, 90)  # the new settlement is not 2 minutes old yet
        self.assertEqual(at, t0)
        tr = ka.tracking(anchors, proxy, 90)
        self.assertEqual(tr['n'], 1)
        self.assertAlmostEqual(tr['mean_bp'], math.log(110 * 10 / 1111) * 1e4, places=1)

    def test_quote_and_rule(self):
        from lab.research.studies import kalshi_assets as ka
        candles = [{'t': 100, 'bid': 0.40, 'ask': 0.45}, {'t': 200, 'bid': 0.41, 'ask': 0.43}]
        self.assertEqual(ka.quote_at(candles, 199), (0.40, 0.45))
        self.assertEqual(ka.quote_at(candles, 200), (0.41, 0.43))
        self.assertEqual(ka.quote_at(candles, 200 + ka.LOOKBACK_MIN * 60 + 1), (None, None))
        df = pd.DataFrame([  # one market, two horizons: only the first qualifying horizon trades
            dict(series='KXINXU', underlying='SPX', event='E1', date='2026-09-25', ticker='E1-T1', horizon=60, t=1, bid=0.40,
                 ask=0.42, y=1.0, p_1d=0.60, spread=0.02, two_sided=True),
            dict(series='KXINXU', underlying='SPX', event='E1', date='2026-09-25', ticker='E1-T1', horizon=30, t=2, bid=0.50,
                 ask=0.52, y=1.0, p_1d=0.80, spread=0.02, two_sided=True),
            dict(series='KXINXU', underlying='SPX', event='E1', date='2026-09-25', ticker='E1-T2', horizon=60, t=1, bid=0.40,
                 ask=0.42, y=0.0, p_1d=0.43, spread=0.02, two_sided=True),
        ])
        t = ka.trades(df, fixed='1d')
        self.assertEqual(len(t), 1)
        self.assertEqual((t.iloc[0]['horizon'], t.iloc[0]['side']), (60, 'yes'))
        self.assertAlmostEqual(t.iloc[0]['pnl'], 1 - 0.42 - stressed_fee(0.42))

    def test_verdicts(self):
        from lab.research.studies import kalshi_assets as ka
        self.assertEqual(ka.verdict({'trades': 100, 'mean_pnl': 0.02, 't_event': 2.5, 't_date': 2.1}), 'edge')
        self.assertEqual(ka.verdict({'trades': 100, 'mean_pnl': 0.02, 't_event': 2.5, 't_date': 1.5}), 'inconclusive')
        self.assertEqual(ka.verdict({'trades': 100, 'mean_pnl': -0.02, 't_event': -1.2, 't_date': -1}), 'negative')
        self.assertEqual(ka.verdict({'trades': 0}), 'inconclusive')


if __name__ == '__main__':
    unittest.main()


class EarlyStop(unittest.TestCase):
    def test_a_losing_demo_series_stops_after_twenty_events(self):
        from lab.scanners import engine as scanners
        cards = {'asset_fair': {'status': 'incubating', 'by_series': {
            'KXWTI': {'events': 20, 'mean_pnl': -0.01, 'status': 'incubating'},
            'KXGOLDW': {'events': 19, 'mean_pnl': -0.05, 'status': 'incubating'}}}}
        g = scanners.gates(cards)
        self.assertEqual((g['asset_fair:KXWTI'], g['asset_fair:KXGOLDW']), ('failing', 'incubating'))


class EarlyStopLatch(unittest.TestCase):
    """Deploy-review carry-over: the early stop latches; a later positive mean does not restart the series."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(scanners, 'DB', Path(self.tmp.name) / 's.sqlite'), patch.object(scanners.activity, 'log')]
        for p in self.patches:
            p.start()
        self.con = scanners._db()

    def tearDown(self):
        self.con.close()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def cards(events, mean):
        return {'asset_fair': {'status': 'incubating', 'by_series': {
            'KXWTI': {'events': events, 'mean_pnl': mean, 'status': 'incubating'},
            'KXGOLDW': {'events': 5, 'mean_pnl': 0.01, 'status': 'incubating'}}}}

    def test_a_fired_early_stop_stays_failing_after_the_mean_recovers(self):
        losing, recovered = self.cards(20, -0.01), self.cards(25, 0.02)
        self.assertEqual(scanners.latch_stops(self.con, losing, datetime(2026, 9, 25, 14, tzinfo=timezone.utc)), {'asset_fair:KXWTI'})
        self.assertEqual(scanners.gates(recovered)['asset_fair:KXWTI'], 'incubating')  # the record alone would restart it
        g = scanners.gates(recovered, scanners.latch_stops(self.con, recovered))
        self.assertEqual((g['asset_fair:KXWTI'], g['asset_fair:KXGOLDW']), ('failing', 'incubating'))
        row = self.con.execute('SELECT at, reason FROM stops WHERE gate=?', ('asset_fair:KXWTI',)).fetchone()
        self.assertEqual(row['at'][:16], '2026-09-25T14:00')  # recorded once, when it fired
        self.assertIn('after 20 settled events', row['reason'])
        self.assertEqual(scanners.activity.log.call_count, 1)  # logged once, not every cycle
        self.con.execute("DELETE FROM stops WHERE gate='asset_fair:KXWTI'")  # cleared by hand
        self.assertEqual(scanners.gates(recovered, scanners.latched_stops(self.con))['asset_fair:KXWTI'], 'incubating')

    def test_the_scan_cycle_trades_against_the_latch(self):
        self.con.execute("INSERT INTO stops VALUES('asset_fair:KXWTI', '2026-09-25T14:00:00Z', 'early stop')")
        self.con.commit()
        self.assertEqual(scanners.latched_stops(), {'asset_fair:KXWTI'})
        seen = {}
        from lab.predmarkets import forecast_feed
        with patch.object(scanners, '_get', side_effect=OSError('offline')), patch.object(scanners, '_cycle_get', side_effect=OSError('offline')), \
                patch.object(forecast_feed, 'refresh', lambda now: {}), \
                patch.object(scanners, '_demo_client', lambda: None), patch.object(scanners, 'resolve', lambda con: 0), \
                patch.object(paper_book, 'trade', lambda con, fresh, book, gate: seen.update(gate) or []), \
                patch.object(paper_book, 'exits', lambda con, book: []), patch.object(paper_book, 'settle', lambda con: []), \
                patch.object(paper_book, 'mark', lambda con, fn: 0), patch.object(paper_book, 'log_cycle', lambda *a: None):
            scanners.run_all()
        self.assertEqual(seen.get('asset_fair:KXWTI'), 'failing')
