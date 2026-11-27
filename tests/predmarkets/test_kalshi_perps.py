import unittest
from datetime import datetime, timezone

from lab.predmarkets import kalshi_perps
from lab.scanners import engine as scanners

NOW = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)
ABOVE_85K = {'ticker': 'KXBTCD-26SEP2509-T84999.99', 'floor_strike': 85000, 'strike_type': 'greater', 'close_time': '2026-09-25T13:00:00Z'}


class FakePerps:
    def __init__(self, held=None, book=None):
        self.held, self.orders = held or {}, []
        self._book = book or {'bids': [['8.4990', '500']], 'asks': [['8.5010', '500']]}

    def positions(self):
        return self.held

    def book(self, ticker):
        return self._book

    def order(self, ticker, side, price, count, reduce_only=False, maker=True):
        self.orders.append((ticker, side, price, count, reduce_only))
        return {'order_id': 'p1', 'fill_count': str(count)}

    cancelled = []

    def resting_hedges(self):
        return [{'order_id': 'old1'}]

    def cancel(self, oid):
        self.cancelled.append(oid)


class Hedge(unittest.TestCase):
    def test_yes_above_strike_is_long_bitcoin_and_no_is_short(self):
        yes = kalshi_perps.position_delta(ABOVE_85K, 'yes', 100, 85000, 0.0005, 60, scanners._prob)
        no = kalshi_perps.position_delta(ABOVE_85K, 'no', 100, 85000, 0.0005, 60, scanners._prob)
        self.assertGreater(yes, 0)
        self.assertAlmostEqual(no, -yes)
        # At the money, 60 min, 5 bp/min: dP/dS = phi(0)/(S*sigma*sqrt(T)) = 0.3989/(85000*0.003873) ~ 0.00121 per contract.
        self.assertAlmostEqual(yes / 100, 0.3989 / (85000 * 0.0005 * 60 ** 0.5), places=5)

    def test_positions_near_settlement_are_not_hedged(self):
        positions = [{'ticker': ABOVE_85K['ticker'], 'position_fp': '100'}]
        live = kalshi_perps.target_hedges(positions, {ABOVE_85K['ticker']: ABOVE_85K}, {'BTC-USD': 85000}, {'BTC-USD': 0.0005},
                                          scanners._prob, NOW)
        late = kalshi_perps.target_hedges(positions, {ABOVE_85K['ticker']: ABOVE_85K}, {'BTC-USD': 85000}, {'BTC-USD': 0.0005},
                                          scanners._prob, datetime(2026, 9, 25, 12, 57, tzinfo=timezone.utc))
        self.assertGreater(live['BTC-USD'], 0)
        self.assertEqual(late, {'BTC-USD': 0.0})  # known and deliberately unhedged: 0, not absent (absent = unknown)

    def test_rebalance_quotes_maker_orders_within_a_band_and_cap(self):
        p = FakePerps()
        kalshi_perps.rebalance(p, {'BTC-USD': 0.12}, {'BTC-USD': 85000}, {'KXBTCPERP1': 0.0001, 'KXETHPERP1': 0.01})
        ticker, side, price, count, reduce_only = p.orders[0]
        self.assertEqual((ticker, side, count, reduce_only), ('KXBTCPERP1', 'ask', 1200.0, False))  # 0.12 BTC / 0.0001 = 1,200 short
        self.assertEqual(price, 8.5010)  # a maker sell joins the best ask, it never takes the bid
        self.assertIn('old1', p.cancelled)  # stale quotes are cancelled first
        inside = FakePerps(held={'KXBTCPERP1': -1000})
        self.assertEqual(kalshi_perps.rebalance(inside, {'BTC-USD': 0.12}, {'BTC-USD': 85000}, {'KXBTCPERP1': 0.0001}), [])  # 17% gap < 30% band
        capped = FakePerps()
        kalshi_perps.rebalance(capped, {'BTC-USD': 0.12}, {'BTC-USD': 85000}, {'KXBTCPERP1': 0.0001}, equity=500)
        self.assertEqual(capped.orders[0][3], float(int(500 / (0.0001 * 85000))))  # at most 1x equity
        # QA (backend/plan-fields): hedge.limits reports the constant rebalance enforces, not a copy of it.
        from unittest.mock import patch
        with patch.object(kalshi_perps, 'EQUITY_CAP', 0.5):
            half = FakePerps()
            kalshi_perps.rebalance(half, {'BTC-USD': 0.12}, {'BTC-USD': 85000}, {'KXBTCPERP1': 0.0001}, equity=500)
            self.assertEqual(half.orders[0][3], float(int(0.5 * 500 / (0.0001 * 85000))))
            self.assertEqual(kalshi_perps.limits()['equity_cap'], 0.5)
        self.assertEqual(kalshi_perps.limits(), {'band': kalshi_perps.BAND, 'min_notional': kalshi_perps.MIN_NOTIONAL,
                                                 'stop_before_settle_min': kalshi_perps.STOP_MINUTES, 'equity_cap': 1.0})
        unwind = FakePerps(held={'KXBTCPERP1': -1200})
        kalshi_perps.rebalance(unwind, {}, {'BTC-USD': 85000}, {'KXBTCPERP1': 0.0001})
        self.assertEqual((unwind.orders[0][1], unwind.orders[0][3], unwind.orders[0][4]), ('bid', 1200.0, False))  # unwind sized to the position; no reduce_only on post-only


class Mirror(unittest.TestCase):
    JOURNAL = {'runs': [{'equity': 4000}], 'sleeves': {
        'crypto-trend': {'kind': 'crypto', 'capital': 1000, 'notional': {'BTC/USD': 500, 'ETH/USD': 500}},
        'crypto-trend-basket': {'kind': 'crypto', 'capital': 1000, 'notional': {'SOL/USD': 1000}},
        'etf-sma-trend': {'capital': 5000, 'shares': {'SPY': 3}},
    }}

    def test_weights_follow_the_crypto_sleeves_only(self):
        w = kalshi_perps.mirror_weights(self.JOURNAL)
        self.assertEqual(w, {'BTC-USD': 0.125, 'ETH-USD': 0.125, 'SOL-USD': 0.25})  # share of the Alpaca account

    def test_weights_use_the_crypto_sessions_own_equity(self):
        journal = {**self.JOURNAL, 'runs': [{'session': 'crypto', 'equity': 2000}, {'session': 'open', 'equity': 4000}]}
        self.assertEqual(kalshi_perps.mirror_weights(journal), {'BTC-USD': 0.25, 'ETH-USD': 0.25, 'SOL-USD': 0.5})  # not the US session's

    def test_weights_wait_for_the_first_session_on_another_venue(self):
        from unittest import mock
        from lab.trading import live
        journal = {**self.JOURNAL, 'runs': [{'session': 'open', 'equity': 4000}]}
        with mock.patch.object(live, 'CRYPTO_VENUE', 'bybit'):
            self.assertEqual(kalshi_perps.mirror_weights(journal), {})  # no US-account equity stands in
            journal['runs'].append({'session': 'crypto', 'equity': 2000})
            self.assertEqual(kalshi_perps.mirror_weights(journal)['SOL-USD'], 0.5)

    def test_plan_skips_coins_with_abnormal_demo_funding(self):
        funding = {'KXBTCPERP1': 0.0062, 'KXETHPERP1': 0.0003, 'KXSOLPERP1': 0.0}
        old = kalshi_perps.demo_funding
        kalshi_perps.demo_funding = lambda perps, t: funding[t]
        try:
            coins, tickers, skipped = kalshi_perps.mirror_plan(None, self.JOURNAL, 1000, {'BTC-USD': 100000, 'ETH-USD': 2500, 'SOL-USD': 200})
        finally:
            kalshi_perps.demo_funding = old
        self.assertIn('BTC-USD', skipped)
        self.assertAlmostEqual(coins['ETH-USD'], 1000 * 0.125 / 2500)
        self.assertEqual(tickers, {'ETH-USD': 'KXETHPERP1', 'SOL-USD': 'KXSOLPERP1'})

    def test_funding_guard_has_hysteresis(self):
        old = kalshi_perps.demo_funding
        kalshi_perps.demo_funding = lambda perps, t: 0.0007  # between re-entry (0.05%) and exit (0.1%)
        try:
            spots = {'BTC-USD': 100000, 'ETH-USD': 2500, 'SOL-USD': 200}
            fresh = kalshi_perps.mirror_plan(None, self.JOURNAL, 1000, spots)[0]
            held = kalshi_perps.mirror_plan(None, self.JOURNAL, 1000, spots, {'KXETHPERP1': 40})[0]
        finally:
            kalshi_perps.demo_funding = old
        self.assertEqual(fresh, {})  # not held: wait for funding to calm down
        self.assertEqual(set(held), {'ETH-USD'})  # held: keep it until funding passes the exit line

    def test_mirror_nets_against_the_bet_hedge(self):
        p = FakePerps()
        # the strategy wants +0.1 ETH; the Kalshi bets are already +0.04 ETH long, so buy only 0.06 ETH
        out = kalshi_perps.rebalance(p, {'ETH-USD': 0.04}, {'ETH-USD': 2500}, {'KXETHPERP1': 0.001}, equity=1000,
                                     mirror={'ETH-USD': 0.1}, tickers={'ETH-USD': 'KXETHPERP1'})
        self.assertEqual((out[0]['side'], out[0]['count']), ('buy', 60.0))
        self.assertEqual(p.orders[0][1], 'bid')


class ReviewFixes(unittest.TestCase):
    def test_promoted_sleeves_weighted_by_holdout_sharpe_with_a_cap(self):
        from lab.trading import live
        w = live.promoted_weights([0.97, 0.42])
        self.assertAlmostEqual(sum(w), 1.0)
        self.assertAlmostEqual(w[0], 0.97 / 1.39)
        self.assertEqual(live.promoted_weights([0.5, 0.5, 3.0])[2], live.MAX_SLEEVE_SHARE)  # capped, excess spread
        self.assertEqual(live.promoted_weights([-0.2, 0.0]), [0.5, 0.5])

    def test_exits_sell_only_contracts_the_bot_bought(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from lab.predmarkets import kalshi_trader, paper_book
        from lab.scanners import engine as scanners
        tmp = tempfile.TemporaryDirectory()
        with patch.object(scanners, 'DB', Path(tmp.name) / 's.sqlite'):
            con = scanners._db()
            kalshi_trader.schema(con)
            con.execute("INSERT INTO demo_orders(kind,signal_id,at,scanner,ticker,side,contracts,limit_price,filled) "
                        "VALUES('entry','s1','2026-09-25T11:00:00+00:00','cross_venue','KXBTCD-X-T1','yes',3,0.5,3)")
            paper_book.schema(con)
            paper_book.set_fair(con, 'KXBTCD-X-T1', 'cross_venue', 0.5)

            class K:
                orders = []

                def positions(self):
                    return [{'ticker': 'KXBTCD-X-T1', 'position_fp': '10'}]  # 3 from the bot, 7 from a probe/manual trade

                def order(self, *a, **k):
                    self.orders.append((a, k))
                    return {'order_id': 'x', 'fill_count': '0'}
            public = lambda path: {'orderbook_fp': {'yes_dollars': [['0.9000', '50']]}} if path.endswith('orderbook') else {'market': {'exchange_index': 0}}
            k = K()
            live = {'cross_venue': 'promising'}  # a scanner that may trade may exit (#41)
            kalshi_trader.exits(con, k, public, NOW, statuses=live)
            self.assertEqual(k.orders[0][0][3], 3)  # count = the bot's 3, not the 10 held
            kalshi_trader.exits(con, k, public, NOW, statuses=live)
            self.assertEqual(len(k.orders), 1)  # an unfilled exit is not retried within 10 minutes
            con.close()
        tmp.cleanup()
