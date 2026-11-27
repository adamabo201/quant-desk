import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import kalshi_news_drift as study

H = study.HOUR
T0 = int(pd.Timestamp('2025-03-01', tz='UTC').timestamp())  # a dev-window hour
CFG = {'dev': ['2025-01-01', '2025-12-31'], 'holdout': ['2026-01-01', '2026-10-12'], 'J': [0.10, 0.20], 'L': [1, 6],
       'max_days': 30, 'min_dev_trades': 200, 'min_holdout_events': 100}
WINDOW = CFG['dev']


def mkt(ticker, quotes, *, event=None, category='Politics', result='yes', open_=T0 - 100 * H, lexp=T0 + 10 * 86400,
        vol=6000.0, close=None):
    """A market from {hour offset from T0: (bid, ask)}; the first candle carries ``vol`` so liquidity passes."""
    hours = sorted(quotes)
    t = np.array([T0 + h * H for h in hours], dtype=np.int64)
    bid = np.array([quotes[h][0] for h in hours], dtype=float)
    ask = np.array([quotes[h][1] for h in hours], dtype=float)
    v = np.array([vol] + [50.0] * (len(hours) - 1))
    return study.Market(ticker, event or ticker.rsplit('-', 1)[0], ticker.split('-')[0], category, result, open_,
                        close or lexp, lexp, close or lexp, t, bid, ask, v)


class Universe(unittest.TestCase):
    def test_categories_match_the_toml_universe(self):
        exp = registry.Experiment.load(study.EXPERIMENT)
        allowed = exp.universe[0].split(';')[0]
        for c in study.CATEGORIES:
            self.assertIn(c, allowed)
        for c in ('Sports', 'Crypto', 'Financials', 'Commodities', 'Climate and Weather', 'Mentions', 'Exotics'):
            self.assertNotIn(c, study.CATEGORIES)

    def test_universe_keeps_categories_and_drops_combos(self):
        got = study.universe([{'ticker': 'KXPRES', 'category': 'Elections'}, {'ticker': 'KXNBA', 'category': 'Sports'},
                              {'ticker': 'KXMVEPOL', 'category': 'Politics'}, {'ticker': 'KXBTC', 'category': 'Crypto'}])
        self.assertEqual(got, {'KXPRES': 'Elections'})

    def test_spec_reads_the_toml(self):
        cfg = study.spec()
        self.assertEqual((cfg['J'], cfg['L'], cfg['max_days'], cfg['min_dev_trades']), ([0.10, 0.20], [1, 6], 30, 200))
        self.assertEqual(cfg['dev'], ['2025-01-01', '2025-12-31'])

    def test_prefilter_uses_listing_facts_and_necessary_conditions_only(self):
        iso = lambda s: pd.Timestamp(s, unit='s', tz='UTC').isoformat().replace('+00:00', 'Z')  # noqa: E731
        base = {'event_ticker': 'E-1', 'result': 'yes', 'open_time': iso(T0 - 50 * 86400),
                'close_time': iso(T0 + 5 * 86400), 'latest_expiration_time': iso(T0 + 7 * 86400), 'volume_fp': '9000'}
        rows = [dict(base, ticker='A'),
                dict(base, ticker='VOID', result=''),                      # no yes/no result
                dict(base, ticker='THIN', volume_fp='4999'),               # can never reach 5,000 cumulative
                dict(base, ticker='FAR', latest_expiration_time=iso(T0 + 400 * 86400)),  # never within 30 days
                dict(base, ticker='NOEXP', latest_expiration_time=None)]
        got = study.prefilter(rows, 'KXS', 'Politics', WINDOW, CFG)
        self.assertEqual([m['ticker'] for m in got], ['A'])
        self.assertEqual(got[0]['settle'], got[0]['close'])  # no settlement_ts: the close


class Quote(unittest.TestCase):
    def test_quote_is_the_candle_ending_exactly_at_the_hour_two_sided_and_tight(self):
        m = mkt('S-E-A', {0: (0.40, 0.42), 1: (0.40, 0.46), 2: (0.0, 0.42), 3: (0.40, 1.0), 4: (0.40, 0.45)})
        self.assertEqual(m.quoted(T0), 0)
        self.assertIsNone(m.quoted(T0 + H))       # spread 6c
        self.assertIsNone(m.quoted(T0 + 2 * H))   # no bid
        self.assertIsNone(m.quoted(T0 + 3 * H))   # no ask
        self.assertEqual(m.quoted(T0 + 4 * H), 4)  # spread exactly 5c
        self.assertIsNone(m.quoted(T0 + 30 * 60))  # not an hour with a candle: no quote, never the previous one

    def test_liquidity_open_and_latest_expiry_filters_use_only_facts_known_at_t(self):
        q = {0: (0.30, 0.32), 1: (0.45, 0.47)}
        self.assertIsNotNone(mkt('S-E-A', q).eligible(1, 1, 30))
        self.assertIsNone(mkt('S-E-A', q, vol=4000.0).eligible(1, 1, 30))            # cumulative < 5,000
        self.assertIsNone(mkt('S-E-A', q, open_=T0 - H + 1).eligible(1, 1, 30))  # open < L + 1 hours before t
        self.assertIsNone(mkt('S-E-A', q, lexp=T0 + 2 * H + 30 * 86400 + 1).eligible(1, 1, 30))  # > entry + 30d
        self.assertIsNotNone(mkt('S-E-A', q, lexp=T0 + 2 * H + 30 * 86400).eligible(1, 1, 30))  # exactly 30 days


class Signals(unittest.TestCase):
    def test_follow_buys_yes_at_ask_plus_1c_an_hour_after_an_up_move(self):
        m = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)}, result='yes')
        df, counts = study.signals([m], 0.10, 1, CFG, WINDOW)
        self.assertEqual(len(df), 1)
        r = df.iloc[0]
        self.assertEqual((r['side'], r['price'], r['entry_ts']), ('yes', 0.53, T0 + 2 * H))
        self.assertAlmostEqual(r['fee'], 0.02)  # ceil(0.07 * 0.53 * 0.47 * 100) / 100
        self.assertAlmostEqual(r['pnl'], 1 - 0.53 - 0.02)
        self.assertEqual(counts['signals'], 1)

    def test_down_move_buys_no_at_one_minus_bid_plus_1c(self):
        m = mkt('S-E-A', {0: (0.60, 0.62), 1: (0.45, 0.47), 2: (0.40, 0.42)}, result='yes')
        r = study.signals([m], 0.10, 1, CFG, WINDOW)[0].iloc[0]
        self.assertEqual((r['side'], r['price'], r['win']), ('no', 0.61, 0))
        self.assertAlmostEqual(r['pnl'], -0.61 - 0.02)

    def test_fade_mirror_takes_the_other_side(self):
        m = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)})
        r = study.signals([m], 0.10, 1, CFG, WINDOW, follow=False)[0].iloc[0]
        self.assertEqual((r['side'], r['price']), ('no', 0.51))

    def test_first_signal_only_and_a_failed_entry_gives_no_trade(self):
        # first signal at hour 1 has no candle at hour 2; a later signal at hour 5 is not a second chance
        m = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 4: (0.45, 0.47), 5: (0.60, 0.62), 6: (0.60, 0.62)})
        df, counts = study.signals([m], 0.10, 1, CFG, WINDOW)
        self.assertEqual(len(df), 0)
        self.assertEqual((counts['signals'], counts['no_entry_quote']), (1, 1))

    def test_entry_outside_15_85c_is_counted_not_traded(self):
        m = mkt('S-E-A', {0: (0.70, 0.72), 1: (0.84, 0.86), 2: (0.85, 0.87)})
        df, counts = study.signals([m], 0.10, 1, CFG, WINDOW)
        self.assertEqual((len(df), counts['out_of_band']), (0, 1))

    def test_move_must_reach_J_and_is_measured_over_exactly_L_hours(self):
        q = {0: (0.30, 0.32), 5: (0.35, 0.37), 6: (0.45, 0.47), 7: (0.45, 0.47)}
        self.assertEqual(len(study.signals([mkt('S-E-A', q)], 0.20, 1, CFG, WINDOW)[0]), 0)
        r = study.signals([mkt('S-E-A', q)], 0.10, 6, CFG, WINDOW)[0].iloc[0]  # 0.46 - 0.31 over 6 hours
        self.assertEqual((r['t'], r['move']), (T0 + 6 * H, 0.15))

    def test_window_splits_on_the_entry_time(self):
        late = int(pd.Timestamp('2025-12-31 23:00', tz='UTC').timestamp()) - T0
        q = {late // H - 1: (0.30, 0.32), late // H: (0.45, 0.47), late // H + 1: (0.50, 0.52)}
        m = mkt('S-E-A', q, lexp=T0 + late + 10 * 86400)
        self.assertEqual(len(study.signals([m], 0.10, 1, CFG, WINDOW)[0]), 0)  # entry at 2026-01-01 00:00
        self.assertEqual(len(study.signals([m], 0.10, 1, CFG, CFG['holdout'])[0]), 1)

    def test_at_most_three_trades_per_event_first_by_entry_time(self):
        ms = [mkt(f'S-E-{c}', {k: (0.30, 0.32), k + 1: (0.45, 0.47), k + 2: (0.50, 0.52)}, event='S-E')
              for c, k in zip('ABCD', (3, 0, 2, 1))]
        df, counts = study.signals(ms, 0.10, 1, CFG, WINDOW)
        self.assertEqual(sorted(df['ticker']), ['S-E-B', 'S-E-C', 'S-E-D'])
        self.assertEqual(counts['event_cap'], 1)

    def test_capacity_is_10pct_of_the_entry_hour_volume_capped_at_100(self):
        m = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)})
        m.vol[2] = 457.0
        self.assertEqual(study.signals([m], 0.10, 1, CFG, WINDOW)[0].iloc[0]['size'], 45)
        m.vol[2] = 5000.0
        self.assertEqual(study.signals([m], 0.10, 1, CFG, WINDOW)[0].iloc[0]['size'], 100)

    def test_no_haircut_secondary_drops_only_the_1c(self):
        m = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)}, result='no')
        r = study.signals([m], 0.10, 1, CFG, WINDOW)[0].iloc[0]
        self.assertAlmostEqual(r['pnl_no_haircut'], -0.52 - 0.02)

    def test_exit_after_24_hours_at_the_bid_or_settlement(self):
        m = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52), 20: (0.60, 0.62), 30: (0.9, 0.92)},
                result='no')
        r = study.signals([m], 0.10, 1, CFG, WINDOW)[0].iloc[0]
        self.assertAlmostEqual(r['pnl_exit24'], 0.60 - 0.02 - 0.53 - 0.02)  # sold at the hour-20 bid, exit fee
        early = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)}, result='no', close=T0 + 5 * H)
        self.assertAlmostEqual(study.signals([early], 0.10, 1, CFG, WINDOW)[0].iloc[0]['pnl_exit24'], -0.53 - 0.02)

    def test_event_cap_ties_on_entry_time_go_by_ticker(self):
        q = {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)}
        ms = [mkt(f'S-E-{c}', q, event='S-E') for c in 'DCBA']
        self.assertEqual(study.signals(ms, 0.10, 1, CFG, WINDOW)[0]['ticker'].tolist(), ['S-E-A', 'S-E-B', 'S-E-C'])


class Boundaries(unittest.TestCase):
    """Float edges: each pre-registered threshold is inclusive or strict exactly as the toml says."""

    def test_move_of_exactly_J_signals(self):
        m = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.40, 0.42), 2: (0.40, 0.42)})
        self.assertEqual(study.signals([m], 0.10, 1, CFG, WINDOW)[1]['signals'], 1)

    def test_entry_at_exactly_15c_and_85c_trades(self):
        up = mkt('S-E-A', {0: (0.60, 0.62), 1: (0.72, 0.74), 2: (0.82, 0.84)})        # YES at 0.84 + 1c
        down = mkt('S-F-A', {0: (0.30, 0.32), 1: (0.18, 0.20), 2: (0.86, 0.88)})      # NO at 1 - 0.86 + 1c
        self.assertEqual(study.signals([up], 0.10, 1, CFG, WINDOW)[0].iloc[0]['price'], 0.85)
        self.assertEqual(study.signals([down], 0.10, 1, CFG, WINDOW)[0].iloc[0]['price'], 0.15)

    def test_control_move_of_exactly_2c_is_out_and_a_2c_price_gap_is_in(self):
        tr = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)})
        moved = mkt('S-F-A', {0: (0.49, 0.51), 1: (0.51, 0.53), 2: (0.51, 0.53)})     # moved exactly 2c
        gap = mkt('S-G-A', {0: (0.52, 0.54), 1: (0.52, 0.54), 2: (0.52, 0.54)})       # price 0.55, gap exactly 2c
        ms = [tr, moved, gap]
        df = study.signals(ms, 0.10, 1, CFG, WINDOW)[0]
        df = df[df['ticker'] == 'S-E-A']
        self.assertEqual(study.match_controls(df, ms, study.hour_index(ms), 1, CFG).iloc[0]['ctrl_ticker'], 'S-G-A')

    def test_bankroll_cash_settling_at_the_entry_hour_is_free(self):
        df = pd.DataFrame({'entry_ts': [0, 5], 'ticker': ['A', 'B'], 'price': [0.48, 0.48], 'fee': [0.02] * 2,
                           'size': [100, 100], 'win': [1, 1], 'settle': [5, 9]})
        with mock.patch.object(study, 'BANKROLL', 50.0):
            self.assertEqual(study.bankroll(df, WINDOW)['contracts'], 200)


class Cache(unittest.TestCase):
    def test_candles_are_cached_per_window_so_the_holdout_never_reuses_a_truncated_dev_history(self):
        m = {'ticker': 'S-E-A', 'series': 'S', 'open': T0, 'close': T0 + 400 * 86400, 'settle': T0 + 400 * 86400}
        calls = []

        def fetch(series, ticker, start, end, historical):
            calls.append(end)
            return [[start, 0.4, 0.42, 1.0]]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(study, 'CACHE', Path(d)), \
                mock.patch.object(study, '_fetch_candles', side_effect=fetch):
            study.event_candles('S-E', [m], CFG['dev'], 0)
            study.event_candles('S-E', [m], CFG['dev'], 0)          # cached: no new request
            study.event_candles('S-E', [m], CFG['holdout'], 0)      # another window: read again to its own end
        self.assertEqual(len(calls), 2)
        self.assertGreater(calls[1], calls[0])

    def test_listing_reads_the_live_endpoint_only_when_asked_and_keeps_the_close_window(self):
        paths = []
        rows = [{'ticker': 'S-E-A', 'close_time': '2025-03-01T00:00:00Z'},
                {'ticker': 'S-E-B', 'close_time': '2024-12-31T22:00:00Z'}]  # before lo: out

        def page(p, params, stop_before_close_ts=None):
            paths.append(p)
            return iter(rows)
        lo = int(pd.Timestamp('2024-12-31 23:00', tz='UTC').timestamp())
        with tempfile.TemporaryDirectory() as d, mock.patch.object(study, 'CACHE', Path(d)), \
                mock.patch.object(study.kalshi, '_page', side_effect=page):
            got = study.listing('S', lo, lo + 400 * 86400, live=False)
            study.listing('S2', lo, lo + 400 * 86400)
        self.assertEqual([m['ticker'] for m in got], ['S-E-A'])
        self.assertEqual(paths, ['/historical/markets', '/markets', '/historical/markets'])

    def test_prefilter_counts_why_markets_left(self):
        iso = lambda s: pd.Timestamp(s, unit='s', tz='UTC').isoformat().replace('+00:00', 'Z')  # noqa: E731
        base = {'event_ticker': 'E-1', 'result': 'yes', 'open_time': iso(T0 - 50 * 86400),
                'close_time': iso(T0 + 5 * 86400), 'latest_expiration_time': iso(T0 + 7 * 86400), 'volume_fp': '9000'}
        drops = Counter()
        study.prefilter([dict(base, ticker='A', volume_fp=None), dict(base, ticker='B', open_time=None),
                         dict(base, ticker='C', close_time=iso(T0 - 400 * 86400),
                              latest_expiration_time=iso(T0 - 399 * 86400))], 'S', 'Politics', WINDOW, CFG, drops)
        self.assertEqual(drops, Counter(missing_volume=1, missing_time=1, no_entry_span=1))


class Control(unittest.TestCase):
    def trade_and(self, *controls):
        tr = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)})
        ms = [tr, *controls]
        df, _ = study.signals(ms, 0.10, 1, CFG, WINDOW)
        df = df[df['ticker'] == 'S-E-A']
        return study.match_controls(df, ms, study.hour_index(ms), 1, CFG).iloc[0]

    def test_nearest_price_quiet_market_of_another_event_same_side(self):
        r = self.trade_and(
            mkt('S-F-A', {0: (0.50, 0.52), 1: (0.50, 0.52), 2: (0.51, 0.53)}, result='no'),  # price 0.54, gap 1c
            mkt('S-G-A', {0: (0.50, 0.52), 1: (0.50, 0.52), 2: (0.50, 0.52)}),               # price 0.53, gap 0
            mkt('S-E-B', {0: (0.50, 0.52), 1: (0.50, 0.52), 2: (0.50, 0.52)}))               # same event: never
        self.assertEqual((r['ctrl_ticker'], r['ctrl_price']), ('S-G-A', 0.53))
        self.assertAlmostEqual(r['ctrl_pnl'], 1 - 0.53 - 0.02)

    def test_control_must_not_have_moved_2c_and_must_be_in_the_category_and_price_window(self):
        r = self.trade_and(
            mkt('S-F-A', {0: (0.48, 0.50), 1: (0.50, 0.52), 2: (0.50, 0.52)}),                       # moved 2c
            mkt('S-G-A', {0: (0.50, 0.52), 1: (0.50, 0.52), 2: (0.50, 0.52)}, category='Economics'),  # other category
            mkt('S-H-A', {0: (0.54, 0.56), 1: (0.54, 0.56), 2: (0.54, 0.56)}),                       # 4c away
            mkt('S-I-A', {0: (0.50, 0.52), 1: (0.50, 0.52), 2: (0.50, 0.52)}, vol=4000.0))           # illiquid
        self.assertTrue(np.isnan(r['ctrl_pnl']))

    def test_ties_go_to_the_higher_cumulative_volume_then_the_lower_ticker(self):
        q = {0: (0.50, 0.52), 1: (0.50, 0.52), 2: (0.50, 0.52)}
        r = self.trade_and(mkt('S-G-A', q, vol=7000.0), mkt('S-F-A', q, vol=9000.0), mkt('S-H-A', q, vol=9000.0))
        self.assertEqual(r['ctrl_ticker'], 'S-F-A')

    def test_each_control_market_is_used_once_per_rule(self):
        a = mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)})
        b = mkt('S-F-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)})
        c = mkt('S-G-A', {0: (0.50, 0.52), 1: (0.50, 0.52), 2: (0.50, 0.52)})
        ms = [a, b, c]
        df, _ = study.signals(ms, 0.10, 1, CFG, WINDOW)
        out = study.match_controls(df, ms, study.hour_index(ms), 1, CFG)
        self.assertEqual(out['ctrl_ticker'].iloc[0], 'S-G-A')
        self.assertTrue(pd.isna(out['ctrl_ticker'].iloc[1]))


class Stats(unittest.TestCase):
    def trades(self, pnls, events=None):
        n = len(pnls)
        return pd.DataFrame({'pnl': pnls, 'event': events or [f'E{i}' for i in range(n)],
                             'date': [f'2025-03-{1 + i % 28:02d}' for i in range(n)], 'series': [f'S{i % 5}' for i in range(n)],
                             'win': [int(p > 0) for p in pnls], 'price': [0.5] * n, 'fee': [0.02] * n,
                             'ctrl_pnl': [0.0] * n, 'pnl_no_haircut': pnls, 'pnl_exit24': pnls, 'size': [10] * n,
                             'entry_ts': [T0 + i * H for i in range(n)], 'ticker': [f'T{i}' for i in range(n)],
                             'settle': [T0 + (i + 5) * H for i in range(n)], 'category': ['Politics'] * n})

    def test_bankroll_locks_capital_until_settlement_and_limits_by_free_cash(self):
        df = pd.DataFrame({'entry_ts': [0, 1, 10], 'ticker': ['A', 'B', 'C'], 'price': [0.48, 0.48, 0.48],
                           'fee': [0.02] * 3, 'size': [100, 100, 100], 'win': [1, 0, 1], 'settle': [5, 20, 30]})
        with mock.patch.object(study, 'BANKROLL', 75.0):
            b = study.bankroll(df, WINDOW)
        # A: 100 @ 0.50 (cash 25); B: 50 @ 0.50 (cash 0); A settles at 5 (+100); C: 100 @ 0.50
        self.assertEqual(b['contracts'], 250)
        self.assertAlmostEqual(b['net_usd'], 100 * 0.5 - 50 * 0.5 + 100 * 0.5)

    def test_rule_stats_and_dev_gate(self):
        df = self.trades([0.45, -0.52, 0.47, 0.46, -0.53, 0.44] * 50)
        g = study.rule_stats(df, Counter(signals=300), 0.10, 1, WINDOW)
        self.assertEqual((g['trades'], g['events']), (300, 300))
        self.assertGreater(g['t_event'], 2)
        self.assertEqual(g['control']['matched'], 300)
        ok, why = study.dev_gate(g)
        self.assertTrue(ok, why)
        bad = dict(g, control=dict(g['control'], diff_mean=-0.01))
        self.assertFalse(study.dev_gate(bad)[0])
        self.assertFalse(study.dev_gate(None)[0])

    def test_select_needs_min_trades_and_takes_the_highest_event_t(self):
        grid = [{'trades': 250, 't_event': 1.0}, {'trades': 199, 't_event': 5.0}, {'trades': 300, 't_event': 1.5}]
        self.assertEqual(study.select(grid, 200)['t_event'], 1.5)
        self.assertIsNone(study.select(grid[1:2], 200))

    def test_holdout_bar(self):
        good = {'events': 120, 'mean_pnl': 0.02, 't_event': 2.3, 't_date': 2.1, 't_series': 2.0,
                'control': {'diff_mean': 0.01, 't_event': 2.0}, 'bankroll': {'cagr': 0.07}}
        self.assertEqual(study.verdict(good, 0.04, CFG)[0], 'edge')
        self.assertEqual(study.verdict(dict(good, t_event=2.2), 0.04, CFG)[0], 'no edge')    # family threshold 2.24
        self.assertEqual(study.verdict(dict(good, bankroll={'cagr': 0.05}), 0.04, CFG)[0], 'no edge')  # < cash + 2%
        self.assertEqual(study.verdict(dict(good, events=99), 0.04, CFG)[0], 'inconclusive')
        self.assertEqual(study.verdict(good, None, CFG)[0], 'no edge')


class Feasibility(unittest.TestCase):
    def test_categories_under_50_signals_are_dropped(self):
        ms = [mkt(f'S-E{i}-A', {0: (0.30, 0.32), 1: (0.45, 0.47)}, category='Politics') for i in range(50)]
        ms += [mkt('S-X-A', {0: (0.30, 0.32), 1: (0.45, 0.47)}, category='Health')]
        mk = [{'ticker': m.ticker, 'category': m.category} for m in ms]
        f = study.feasibility(mk, {m.ticker: [[0]] for m in ms}, ms, CFG, WINDOW)
        self.assertEqual(f['signals_by_category']['Politics'], 50)
        self.assertIn('Health', f['dropped'])
        self.assertNotIn('Politics', f['dropped'])
        self.assertEqual(f['signals_by_month'], {'2025-03': 51})


class Run(unittest.TestCase):
    def test_develop_appends_four_trials_and_fails_on_dev_without_enough_trades(self):
        ms = [mkt('S-E-A', {0: (0.30, 0.32), 1: (0.45, 0.47), 2: (0.50, 0.52)})]
        mk = [{'ticker': 'S-E-A', 'category': 'Politics'}]
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(study, 'TRIALS', Path(d) / 'trials.jsonl'), \
                mock.patch.object(study, 'load', return_value=(mk, {'S-E-A': [[0]]}, {'window': WINDOW})), \
                mock.patch.object(study, 'markets_from', return_value=ms):
            res = study.develop(CFG)
            rows = [json.loads(x) for x in (Path(d) / 'trials.jsonl').read_text().splitlines()]
        self.assertEqual([r['config'] for r in rows], [{'J': 0.1, 'L': 1}, {'J': 0.1, 'L': 6}, {'J': 0.2, 'L': 1},
                                                      {'J': 0.2, 'L': 6}])
        self.assertEqual(res['verdict'], 'no edge')
        self.assertIsNone(res['holdout'])
        self.assertTrue(res['summary']['verdict_reason'].startswith('FAIL on the development window'))

    def test_holdout_needs_a_review_and_a_dev_pass(self):
        with mock.patch.dict('os.environ', {'HOLDOUT_REVIEW': ''}), self.assertRaises(SystemExit):
            study.main(['--holdout'])
        with self.assertRaises(SystemExit):
            study.holdout({'rules': {'selected': {'J': 0.1, 'L': 1}}, 'dev_gate': {'passed': False}}, CFG, False)


if __name__ == '__main__':
    unittest.main()
