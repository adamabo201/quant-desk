"""The Quant Desk ratings sleeve (ADR 0038, #2478): targets from the stored ratings, its stops, kill and guards."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.trading import live
from tests.trading.test_live import FakeAlpaca, synthetic_panel
from tests.trading.test_tokenized_gap_execution import SnapApi, TradeApi

NOW = datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc)  # 10:05 New York, Thursday; FakeAlpaca's calendar day
NEXT_WEEK = datetime(2026, 9, 28, 14, 5, tzinfo=timezone.utc)  # the Monday after
DAY, PREVIOUS = '2026-09-24', pd.Timestamp('2026-09-23')
ON = {live.RATINGS_ENV: '1'}


def rating(sym, grade='OW', conviction=0.5, at='2026-09-22T22:00:00Z', target=20.0, asset='stock'):
    return {'symbol': sym, 'asset': asset, 'rating': grade, 'conviction': conviction, 'target_pct': target, 'at': at}


def names(n):
    return [f'S{chr(65 + i // 26)}{chr(65 + i % 26)}' for i in range(n)]


class Refresh(unittest.TestCase):
    """``refresh_ratings_sleeve`` on its own: selection, sizing, exits and the switch."""

    def setUp(self):
        patcher = patch.object(live.data, 'panel', synthetic_panel)
        patcher.start()
        self.addCleanup(patcher.stop)

    def refresh(self, journal, ratings, universe=None, now=NOW, equity=1_000_000.0, cash=1_000_000.0, env=ON, **kw):
        with patch.dict(os.environ, env):
            return live.refresh_ratings_sleeve(None, journal, equity, now, now.astimezone(live.NY).date().isoformat(),
                                               PREVIOUS, cash=cash,
                                               ratings=ratings, universe=universe or {r['symbol'] for r in ratings}, **kw)

    def test_the_top_20_overweights_by_conviction_are_held_and_nothing_else(self):
        syms = names(25)
        ratings = [rating(s, conviction=round(0.1 + 0.03 * i, 2)) for i, s in enumerate(syms)]
        ratings += [rating('NEUT', 'N', 1.0), rating('UNDER', 'UW', 1.0), rating('BTC/USD', asset='crypto', conviction=1.0),
                    rating('OUTSIDE', conviction=1.0)]
        j = {'sleeves': {}}
        out = self.refresh(j, ratings, universe=set(syms) | {'NEUT', 'UNDER', 'BTC/USD'})
        self.assertEqual(out['chosen'], syms[::-1][:20])
        self.assertEqual(set(j['sleeves'][live.RATINGS_SLEEVE]['shares']), set(syms[5:]))
        self.assertEqual(out['beyond_top'], 5)
        self.assertTrue(all(q > 0 for q in out['shares'].values()))  # long only
        self.assertLessEqual(out['capital'], out['budget'])
        self.assertEqual(out['budget'], 100_000.0)  # 10% of equity

    def test_a_name_is_at_most_10_percent_of_the_sleeve_and_the_rest_stays_cash(self):
        self.assertEqual(live.ratings_weights({'A': 0.01, 'B': 0.02, 'C': 0.04}), {'A': 0.1, 'B': 0.1, 'C': 0.1})
        w = live.ratings_weights({f'N{i}': 0.01 for i in range(18)} | {'LOW': 0.001, 'HIGH': 0.05})
        self.assertAlmostEqual(w['LOW'], 0.10)
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertLess(w['HIGH'], w['N0'])  # equal risk: the more volatile name is smaller
        j = {'sleeves': {}}
        out = self.refresh(j, [rating('AAA'), rating('BBB'), rating('CCC')])
        marks = j['sleeves'][live.RATINGS_SLEEVE]['marks']
        for s, q in out['shares'].items():
            self.assertLessEqual(q * marks[s], 0.10 * out['budget'] + 1e-6)
            self.assertGreater((q + 1) * marks[s], 0.10 * out['budget'])

    def test_a_name_is_never_sized_over_the_per_order_ceiling(self):
        j = {'sleeves': {}}
        out = self.refresh(j, [rating('AAA'), rating('BBB')], equity=10_000_000.0, cash=10_000_000.0)
        marks = j['sleeves'][live.RATINGS_SLEEVE]['marks']
        for s, q in out['shares'].items():  # 10% of a $1M budget is $100k; the ceiling (default $25k) binds
            self.assertLessEqual(q * marks[s], live.ORDER_CEILING_DEFAULT)

    def test_the_budget_comes_from_free_cash_above_the_buffer(self):
        j = {'sleeves': {}}
        out = self.refresh(j, [rating('AAA')], equity=1_000_000.0, cash=60_000.0)  # 10,000 above the 5% buffer
        self.assertEqual((out['budget'], out['funding']['free_cash_above_buffer']), (10_000.0, 10_000.0))
        out = self.refresh({'sleeves': {}}, [rating('AAA')], cash=None)  # cash unread: nothing new is funded
        self.assertEqual((out['budget'], out['shares']), (0.0, {}))

    def held(self, shares, week='2026-W39', marks=None):
        return {'sleeves': {live.RATINGS_SLEEVE: {'shares': dict(shares), 'marks': {s: 100.0 for s in shares} if marks is None else marks,
                                                  'budget': 100_000.0, 'signal_at': '2026-09-21T14:05:00+00:00'}},
                'ai_ratings': {'week': week}}

    def test_a_cut_to_neutral_or_a_name_leaving_the_universe_exits_the_same_week(self):
        j = self.held({'AAA': 50, 'BBB': 40, 'CCC': 30})
        out = self.refresh(j, [rating('AAA', 'N'), rating('BBB'), rating('CCC')], universe={'AAA', 'BBB'})
        self.assertFalse(out['rebalance'])
        self.assertEqual(out['exits'], {'AAA': 'cut to N', 'CCC': 'left the universe'})
        self.assertEqual(j['sleeves'][live.RATINGS_SLEEVE]['shares'], {'BBB': 40})  # nothing else moves mid-week

    def test_the_first_open_of_a_new_week_rebalances_and_drops_names_out_of_the_top(self):
        j = self.held({'OLD': 10})
        ratings = [rating('OLD', conviction=0.1)] + [rating(s, conviction=0.9) for s in names(20)]
        out = self.refresh(j, ratings, now=NEXT_WEEK)
        self.assertTrue(out['rebalance'])
        self.assertEqual(out['exits'], {'OLD': 'not in the top 20 Overweights by conviction'})
        self.assertNotIn('OLD', j['sleeves'][live.RATINGS_SLEEVE]['shares'])
        self.assertEqual(j['ai_ratings']['week'], '2026-W40')

    def test_a_held_name_inside_the_drift_band_keeps_its_shares(self):
        first = self.refresh({'sleeves': {}}, [rating('AAA'), rating('BBB')])
        target = first['shares']['AAA']
        j = self.held({'AAA': target - 1, 'BBB': max(1, target // 2)}, week='2026-W38')
        out = self.refresh(j, [rating('AAA'), rating('BBB')])
        self.assertEqual(out['shares']['AAA'], target - 1)  # within 25%: no trade
        self.assertEqual(out['banded'], ['AAA'])

    def test_a_stale_rating_opens_nothing_and_only_shrinks_a_held_name(self):
        old = '2026-09-05T22:00:00Z'  # 18 days before NOW
        out = self.refresh({'sleeves': {}}, [rating('AAA', at=old), rating('BBB')])
        self.assertNotIn('AAA', out['shares'])
        self.assertIn('opens nothing', out['held_back']['AAA'])
        j = self.held({'AAA': 3}, week='2026-W38')
        out = self.refresh(j, [rating('AAA', at=old)])
        self.assertEqual(out['shares'], {'AAA': 3})  # held, not added to

    def test_a_name_without_a_fresh_bar_keeps_its_held_shares_at_the_rebalance(self):
        def gappy(symbols, refresh=False):
            frames = synthetic_panel(symbols, refresh)
            frames['close'].loc[frames['close'].index[-1], 'GAP'] = float('nan')
            return frames
        j = self.held({'GAP': 7}, week='2026-W38', marks={})  # no mark kept for it either
        with patch.object(live.data, 'panel', gappy):
            out = self.refresh(j, [rating('GAP'), rating('AAA')])
        self.assertEqual(out['shares']['GAP'], 7)  # a data gap holds, never sells
        self.assertIn('GAP', out['unsized'])
        self.assertGreater(out['shares']['AAA'], 0)

    def test_the_budget_is_what_free_cash_leaves_after_the_sessions_other_commitments(self):  # #2764
        # 200,000 cash on 1,000,000 equity: 150,000 above the buffer; the session already plans 120,000 of other buys
        # and reserves 25,000 of unused AI budget, so 5,000 is left (it was min(100,000, 150,000) = 100,000).
        committed = {'buys': 120_000.0, 'ai': 25_000.0, 'crypto': 0.0, 'total': 145_000.0}
        out = self.refresh({'sleeves': {}}, [rating('AAA')], cash=200_000.0, committed=committed)
        self.assertEqual((out['budget'], out['funding']['free_cash_above_buffer']), (5_000.0, 5_000.0))
        self.assertEqual(out['funding']['committed'], committed)
        self.assertLessEqual(sum(q * 100 for q in out['shares'].values()), 5_000.0 * 1.2)

    def test_the_committed_cash_counts_planned_buys_the_unused_ai_budget_and_alpaca_crypto(self):  # #2764
        j = {'sleeves': {'trend': {'shares': {'SPY': 100, 'GLD': 10}, 'marks': {'SPY': 500.0, 'GLD': 200.0}},
                         live.RATINGS_SLEEVE: {'shares': {'SPY': 20}}, live.TREASURY: {'shares': {'BIL': 999}}},
             'ai_ideas': {'ideas': {'a': {'status': 'open', 'entry_price': 100.0, 'shares': 100},
                                    'b': {'status': 'pending', 'quote_price': 50.0, 'shares': 10}}}}
        rows = [{'symbol': 'SPY', 'qty': '50', 'side': 'long'}, {'symbol': 'GLD', 'qty': '10', 'side': 'long'}]
        crypto = type('E', (), {'name': 'crypto-trend', 'allocation': 0.1, 'universe': ['BTC/USD']})()
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'):
            out = live.ratings_committed(j, rows, 1_000_000.0, [crypto])
        # SPY: 100 wanted, 50 held of which 20 are the ratings sleeve's, so 70 to buy at 500; GLD held in full
        self.assertEqual(out, {'buys': 35_000.0, 'ai': 40_000.0, 'crypto': 0.0, 'total': 75_000.0})
        with patch.object(live, 'CRYPTO_VENUE', 'alpaca'):
            self.assertEqual(live.ratings_committed(j, rows, 1_000_000.0, [crypto])['crypto'], 100_000.0)
        j['ai_ideas']['killed'] = '2026-09-26T09:00:00+00:00'
        self.assertEqual(live.ratings_committed(j, rows, 1_000_000.0, [])['ai'], 0.0)

    def test_a_held_name_with_no_fresh_rating_for_30_days_is_sold_at_the_next_open(self):  # #2764
        j = self.held({'AAA': 5, 'BBB': 4})
        out = self.refresh(j, [rating('AAA', at='2026-08-24T13:00:00Z'), rating('BBB', at='2026-09-01T22:00:00Z')])
        self.assertFalse(out['rebalance'])  # mid-week: the exit does not wait for the rebalance
        self.assertEqual(out['exits'], {'AAA': 'rating 31 days old: sold past 30'})
        self.assertEqual(j['sleeves'][live.RATINGS_SLEEVE]['shares'], {'BBB': 4})  # 23 days: held, as before

    def test_the_weekly_rebalance_waits_under_the_restore_fence(self):  # #2764
        j = self.held({'AAA': 5}, week='2026-W38')
        out = self.refresh(j, [rating('AAA'), rating('BBB', conviction=0.9)], fence={'at': '2026-09-24T13:00:00Z'})
        self.assertEqual(out['rebalance'], 'fenced')
        self.assertEqual(j['sleeves'][live.RATINGS_SLEEVE]['shares'], {'AAA': 5})  # nothing opened, nothing resized
        self.assertEqual(j['ai_ratings']['week'], '2026-W38')  # the rebalance is still due once the fence clears
        out = self.refresh(j, [rating('AAA', 'N')], fence={'at': '2026-09-24T13:00:00Z'})
        self.assertEqual(out['exits'], {'AAA': 'cut to N'})  # exits still apply under the fence

    def test_no_stored_rating_keeps_the_last_targets(self):
        j = self.held({'AAA': 5})
        out = self.refresh(j, [])
        self.assertEqual((out['skipped'], j['sleeves'][live.RATINGS_SLEEVE]['shares']), ('no_ratings', {'AAA': 5}))

    def test_with_the_switch_off_the_sleeve_plans_no_target(self):
        j = self.held({'AAA': 5})
        out = self.refresh(j, [rating('AAA')], env={live.RATINGS_ENV: '0'})
        self.assertEqual(out['skipped'], 'switch_off')
        self.assertNotIn(live.RATINGS_SLEEVE, j['sleeves'])
        self.assertNotIn('week', j['ai_ratings'])

    def test_under_staging_nothing_is_booked(self):
        j = {'sleeves': {}}
        out = self.refresh(j, [rating('AAA')], env={**ON, 'STAGING': '1'})
        self.assertEqual(out['reason'], 'skipped: staging')
        self.assertEqual(j, {'sleeves': {}})


class Selection(unittest.TestCase):
    """``ratings_selection`` and ``ratings_exits``: the pure parts the trader and the stock lookup share (#2941)."""

    def test_the_ranking_is_conviction_then_newest_then_symbol_and_cuts_at_the_top_20(self):
        newest = {r['symbol']: r for r in [rating(s, conviction=0.4) for s in names(22)]
                  + [rating('HIGH', conviction=0.9), rating('NEWER', conviction=0.4, at='2026-09-23T22:00:00Z'),
                     rating('NEUT', 'N', 1.0), rating('OUTSIDE', conviction=1.0)]}
        pick = live.ratings_selection(newest, set(newest) - {'OUTSIDE'}, {}, {}, NOW)
        self.assertEqual(pick['ranked'][:3], ['HIGH', 'NEWER', 'SAA'])
        self.assertEqual(len(pick['ranked']), 24)  # the Neutral and the name outside the universe are not candidates
        self.assertEqual(pick['chosen'], pick['ranked'][:live.RATINGS_TOP_N])
        self.assertEqual(pick['beyond_top'], 4)

    def test_a_stopped_name_and_a_stale_new_name_are_held_back_with_the_trader_sentences(self):
        newest = {'STOP': rating('STOP'), 'OLD': rating('OLD', at='2026-09-01T22:00:00Z'),
                  'OLDHELD': rating('OLDHELD', at='2026-09-01T22:00:00Z'), 'CLEARED': rating('CLEARED')}
        stopped = {'STOP': '2026-09-23T15:00:00+00:00', 'CLEARED': '2026-09-20T15:00:00+00:00'}
        pick = live.ratings_selection(newest, set(newest), stopped, {'OLDHELD': 3}, NOW)
        self.assertEqual(pick['held_back'], {'STOP': 'its stop sold it: waits for a rating made after the stop',
                                             'OLD': 'rating 23 days old: opens nothing past 14'})
        self.assertEqual(pick['stopped'], {'STOP': '2026-09-23T15:00:00+00:00'})  # a rating after the stop clears it
        self.assertEqual(sorted(pick['ranked']), ['CLEARED', 'OLDHELD'])

    def test_each_held_name_gets_its_exit_reason_or_none(self):
        newest = {'CUT': rating('CUT', 'N'), 'STALE': rating('STALE', at='2026-08-20T22:00:00Z'), 'KEEP': rating('KEEP'),
                  'GONE': rating('GONE')}
        exits = live.ratings_exits({'CUT': 1, 'STALE': 1, 'KEEP': 1, 'GONE': 1, 'NONE': 1}, newest,
                                   {'CUT', 'STALE', 'KEEP', 'NONE'}, NOW)
        self.assertEqual(exits, {'CUT': 'cut to N', 'STALE': 'rating 35 days old: sold past 30',
                                 'GONE': 'left the universe', 'NONE': 'no rating'})

    def test_the_sleeve_rebalance_chooses_exactly_what_the_selection_ranks_first(self):
        ratings = [rating(s, conviction=round(0.1 + 0.03 * i, 2)) for i, s in enumerate(names(25))]
        j = {'sleeves': {}}
        with patch.object(live.data, 'panel', synthetic_panel), patch.dict(os.environ, ON):
            out = live.refresh_ratings_sleeve(None, j, 1_000_000.0, NOW, DAY, PREVIOUS, cash=1_000_000.0, ratings=ratings,
                                              universe={r['symbol'] for r in ratings})
        pick = live.ratings_selection({r['symbol']: r for r in ratings}, {r['symbol'] for r in ratings}, {}, {}, NOW)
        self.assertEqual(out['chosen'], pick['chosen'])
        self.assertEqual(out['beyond_top'], pick['beyond_top'])


class StopsAndKill(unittest.TestCase):
    """The -20% per-name stop and the latched -15% kill on the sleeve's own fill book."""

    AT = datetime(2026, 9, 24, 15, 5, tzinfo=timezone.utc)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(live, 'STATE_DIR', Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def journal(self, qty=10, price=100.0):
        sleeve = {'shares': {'NVDA': qty}, 'updated': '2026-09-24T14:05:00+00:00', 'signal_at': '2026-09-24T14:05:00+00:00'}
        trade = {'symbol': 'NVDA', 'qty': float(qty), 'price': price, 'fee': 0.0, 'order': 'lab-2026-09-24-open-NVDA',
                 'filled_at': '2026-09-24T14:06:00Z'}
        return {'sleeves': {live.RATINGS_SLEEVE: sleeve},
                'fill_book': {'sleeves': {live.RATINGS_SLEEVE: {'kind': 'shares', 'qty': {'NVDA': float(qty)},
                                                                'trades': [trade], 'valued': True}},
                              'pending': {}, 'outbox': []}}

    def test_the_stop_fires_20_percent_under_the_entry_fill_and_the_name_waits_for_a_newer_rating(self):
        j = self.journal()
        self.assertEqual(live.check_ratings_stops(TradeApi({'NVDA': 80.01}), j, self.AT)['fired'], [])
        (fired,) = live.check_ratings_stops(TradeApi({'NVDA': 80.0}), j, self.AT)['fired']
        self.assertAlmostEqual(fired['stop'], 80.0)
        self.assertEqual(live.net_shares(j).get('NVDA', 0), 0)
        self.assertEqual(j['ai_ratings']['stopped'], {'NVDA': self.AT.isoformat()})
        with patch.object(live.data, 'panel', synthetic_panel), patch.dict(os.environ, ON):
            before = live.refresh_ratings_sleeve(None, j, 1e6, NEXT_WEEK, '2026-09-28', PREVIOUS, cash=1e6,
                                                 ratings=[rating('NVDA')], universe={'NVDA'})
            self.assertNotIn('NVDA', before['shares'])
            self.assertIn('stop', before['held_back']['NVDA'])
            j['ai_ratings'].pop('week')
            after = live.refresh_ratings_sleeve(None, j, 1e6, NEXT_WEEK, '2026-09-28', PREVIOUS, cash=1e6,
                                                ratings=[rating('NVDA', at='2026-09-25T22:00:00Z')], universe={'NVDA'})
        self.assertGreater(after['shares']['NVDA'], 0)
        self.assertEqual(j['ai_ratings']['stopped'], {})

    def valued(self):
        """A valued book long 100 NVDA from 150 on 10,000 of capital (10% of 100,000): a 10% drop is -15% NAV."""
        book = {'kind': 'shares', 'qty': {'NVDA': 100.0}, 'marks': {'NVDA': 150.0}, 'trades': [], 'capital': 10000.0,
                'nav': 1.0, 'peak': 1.0, 'inception': '2026-09-01', 'valued': True}
        return {'sleeves': {live.RATINGS_SLEEVE: {'shares': {'NVDA': 100}}},
                'fill_book': {'sleeves': {live.RATINGS_SLEEVE: book}, 'pending': {}, 'outbox': []}}

    def test_a_15_percent_drawdown_latches_the_kill_and_a_bounce_does_not_rearm(self):
        j = self.valued()
        live.value_sleeve_book(SnapApi({'NVDA': 136.0}), j, live.RATINGS_BOOK, 100000.0, NOW, 'r1', None, {'NVDA': 100.0})
        self.assertNotIn('killed', j)  # -14%
        j = self.valued()
        out = live.value_sleeve_book(SnapApi({'NVDA': 135.0}), j, live.RATINGS_BOOK, 100000.0, NOW, 'r2', None,
                                     {'NVDA': 100.0})
        self.assertAlmostEqual(out['drawdown'], -0.15)
        kill = j['killed'][live.RATINGS_SLEEVE]
        self.assertEqual((kill['rule'], kill['kill_drawdown'], kill['by']), ('sleeve_kill', -0.15, 'user'))
        with patch.dict(os.environ, ON):
            res = live.refresh_ratings_sleeve(None, j, 100000.0, NOW, DAY, PREVIOUS, cash=1e5, ratings=[rating('NVDA')],
                                              universe={'NVDA'})
        self.assertEqual(res['skipped'], 'killed')
        self.assertEqual(live.net_shares(j).get('NVDA', 0), 0)  # the session sells the long
        live.value_sleeve_book(SnapApi({'NVDA': 300.0}), j, live.RATINGS_BOOK, 100000.0, NOW, 'r3', None, {})
        self.assertEqual(j['killed'][live.RATINGS_SLEEVE]['at'], kill['at'])


class Session(unittest.TestCase):
    """The open session books the sleeve, and its orders meet the same guards as every sleeve's."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_open(self, api, journal=None, ratings=(), env=None, now=NOW, read_error=None):
        state = Path(self.tmp.name)
        if journal is not None:
            (state / 'state.json').write_text(json.dumps({'runs': [], **journal}))
        with patch.object(live, 'STATE_DIR', state), patch.object(live.data, 'panel', synthetic_panel), \
                patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live, 'Alpaca', return_value=api), \
                patch.object(live, 'passing', return_value=[]), \
                patch.object(live, '_stored_ratings', return_value=list(ratings), side_effect=read_error), \
                patch.object(live, '_ratings_universe', return_value={r['symbol'] for r in ratings}), \
                patch.object(live, 'refresh_tokenized_gap_sleeve', return_value={'candidates': 0}), \
                patch('lab.core.activity.log'), \
                patch.dict(os.environ, {'TREASURY_SWEEP': '0', 'MAX_ORDER_NOTIONAL_USD': '25000', **(env or ON)}):
            return live.run(execute=True, session='open', now=now)

    def test_the_open_session_buys_the_overweights(self):
        api = FakeAlpaca()
        api.account = {'equity': '100000', 'cash': '100000'}
        report = self.run_open(api, ratings=[rating('AAA', conviction=0.9), rating('BBB', 'UW', 0.9)])
        self.assertEqual(list(report['ai_ratings']['shares']), ['AAA'])
        (order,) = api.orders
        self.assertEqual((order['symbol'], order['side']), ('AAA', 'buy'))
        self.assertEqual(int(order['qty']), report['ai_ratings']['shares']['AAA'])

    def test_an_order_over_the_25k_ceiling_is_withheld_not_trimmed(self):
        api = FakeAlpaca()
        api.account = {'equity': '1000000', 'cash': '1000000'}
        held = {'sleeves': {live.RATINGS_SLEEVE: {'shares': {'AAA': 400}, 'marks': {'AAA': 90.5}, 'budget': 100000.0}},
                'ai_ratings': {'week': '2026-W39'}}  # this week's target, $36k at the 90.5 last trade
        report = self.run_open(api, held, ratings=[rating('AAA')])
        (row,) = [o for o in report['orders'] if o['symbol'] == 'AAA']
        self.assertTrue(row['result'].startswith('withheld:'))
        self.assertEqual(api.orders, [])

    def test_the_daily_loss_breaker_withholds_the_buys(self):
        api = FakeAlpaca()
        api.account = {'equity': '96000', 'last_equity': '100000', 'cash': '96000'}  # -4% on the prior close
        report = self.run_open(api, ratings=[rating('AAA')])
        self.assertTrue(report['daily_loss']['tripped'])
        self.assertEqual(api.orders, [])

    def test_switched_off_the_session_sells_what_the_sleeve_held(self):
        api = FakeAlpaca(positions={'AAA': 7})
        held = {'sleeves': {live.RATINGS_SLEEVE: {'shares': {'AAA': 7}, 'marks': {'AAA': 90.0}}},
                'ai_ratings': {'week': '2026-W39'}}
        report = self.run_open(api, held, ratings=[rating('AAA')], env={live.RATINGS_ENV: ''})
        self.assertEqual(report['ai_ratings']['skipped'], 'switch_off')
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('AAA', 'sell', '7')])

    def test_the_open_session_funds_the_sleeve_only_from_uncommitted_cash(self):  # #2764, on the path that sends orders
        api = FakeAlpaca()
        api.account = {'equity': '100000', 'cash': '12000'}  # 7,000 above the 5% buffer; the unused AI budget is 5,000
        report = self.run_open(api, ratings=[rating('AAA', conviction=0.9)])
        funding = report['ai_ratings']['funding']
        self.assertEqual(funding['committed']['total'], 5000.0)
        self.assertEqual(funding['free_cash_above_buffer'], 2000.0)
        self.assertLessEqual(report['ai_ratings']['budget'], 2000.0)  # it was min(10,000, 7,000) = 7,000
        self.assertLessEqual(report['ai_ratings']['capital'], 2000.0)  # the target at its marks
        (order,) = api.orders
        self.assertEqual((order['symbol'], order['side'], int(order['qty'])), ('AAA', 'buy', report['ai_ratings']['shares']['AAA']))

    def test_a_ratings_read_that_raises_keeps_the_last_targets_and_shows_the_error(self):  # #2764
        api = FakeAlpaca(positions={'AAA': 7})
        api.account = {'equity': '100000', 'cash': '100000'}
        held = {'sleeves': {live.RATINGS_SLEEVE: {'shares': {'AAA': 7}, 'marks': {'AAA': 90.0}}},
                'ai_ratings': {'week': '2026-W39'}}
        report = self.run_open(api, held, ratings=[rating('AAA')], read_error=RuntimeError('desk.sqlite locked'))
        self.assertEqual(report['ai_ratings'], {'error': 'RuntimeError: desk.sqlite locked'})
        self.assertNotIn('AAA', [o['symbol'] for o in api.orders])  # the held name is not sold on a failed read
        saved = json.loads((Path(self.tmp.name) / 'state.json').read_text())
        self.assertEqual(saved['sleeves'][live.RATINGS_SLEEVE]['shares'], {'AAA': 7})

    def test_a_staging_process_sends_nothing(self):
        api = FakeAlpaca()
        api.account = {'equity': '100000', 'cash': '100000'}
        report = self.run_open(api, ratings=[rating('AAA')], env={**ON, 'STAGING': '1'})
        self.assertEqual(report['reason'], 'skipped: staging')
        self.assertEqual(api.orders, [])


if __name__ == '__main__':
    unittest.main()
