"""The negRisk full-set study (QUEUE row 73) on synthetic tapes: quotes, the scan, confirmation and the bar (no network)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from lab.research.studies import polymarket_negrisk as nr

M = 60
T0 = 1_740_000_000 - 1_740_000_000 % M          # a minute boundary
CFG = {'fill': 15 * M, 'slippage': 0.01, 'min_trades': 2, 'min_events': 2, 'min_capacity': 5000.0}


def leg(cid, yes, created=T0 - 86400, closed=T0 + 86400, rate=0.0):
    return {'cid': cid, 'created': created, 'closed': closed, 'yes': yes, 'rate': rate, 'own_rate': 0.0}


def event(*legs, eid='e1'):
    return {'id': eid, 'category': 'politics', 'legs': list(legs), 'start': min(x['created'] for x in legs),
            'end': max(x['closed'] for x in legs)}


def scan(ev, rows, side='yes', lookback=15, min_edge=0.005, window=(T0 - 3600, T0 + 3600), **kw):
    return nr.scan(ev, nr.quotes(rows, ev['legs']), side, lookback, min_edge, window, 15 * M, 0.01, **kw)


def buy_yes(ts, cid, p, size=100.0):
    return [ts, cid, 1, 0, p, size]


class Quotes(unittest.TestCase):
    def test_each_print_is_one_side_of_the_yes_book(self):
        ev = event(leg('a', 1.0), leg('b', 0.0))
        rows = [[T0, 'a', 1, 0, 0.40, 1.0],     # BUY YES at 0.40: ask 0.40
                [T0, 'a', -1, 1, 0.55, 1.0],    # SELL NO at 0.55: ask 0.45
                [T0, 'b', -1, 0, 0.30, 1.0],    # SELL YES at 0.30: bid 0.30
                [T0, 'b', 1, 1, 0.75, 1.0],     # BUY NO at 0.75: bid 0.25
                [T0, 'zzz', 1, 0, 0.5, 1.0]]    # another event's market: dropped
        q = nr.quotes(rows, ev['legs'])
        self.assertEqual(list(q['kind']), [1, 1, -1, -1])
        self.assertEqual(list(q['leg']), [0, 0, 1, 1])
        np.testing.assert_allclose(q['px'], [0.40, 0.45, 0.30, 0.25])


class Fees(unittest.TestCase):
    def test_stressed_rate_is_the_larger_of_own_and_category(self):
        self.assertEqual(nr.stressed_rate(0.0, False, ['politics']), 0.04)
        self.assertEqual(nr.stressed_rate(0.07, True, ['politics']), 0.07)
        self.assertEqual(nr.stressed_rate(0.07, False, ['politics']), 0.04)    # fees off: the category still stresses
        self.assertEqual(nr.stressed_rate(0.0, False, ['geopolitics']), 0.04)
        self.assertEqual(nr.stressed_rate(0.0, False, ['sports', 'crypto']), 0.07)
        self.assertEqual(nr.stressed_rate(0.0, False, ['nba']), nr.UNKNOWN_RATE)


class Universe(unittest.TestCase):
    def market(self, prices='["0", "1"]', **kw):
        return {'cid': 'c', 'created': '2025-01-01T00:00:00Z', 'closed': '2025-02-01 00:00:00+00', 'prices': prices,
                'fees_enabled': False, 'fee_rate': 0.0} | kw

    def ev(self, **kw):
        return {'id': '7', 'augmented': False, 'volume': 50_000.0, 'tags': ['politics'],
                'markets': [self.market('["1", "0"]'), self.market()]} | kw

    def test_filters(self):
        ok = nr.universe([self.ev()], 10_000, 20e6)
        self.assertEqual(len(ok), 1)
        self.assertEqual([x['yes'] for x in ok[0]['legs']], [1.0, 0.0])
        self.assertEqual(ok[0]['legs'][0]['rate'], 0.04)
        for bad in (self.ev(augmented=True), self.ev(volume=5_000.0), self.ev(volume=30e6),
                    self.ev(markets=[self.market('["1", "0"]')]),
                    self.ev(markets=[self.market('["0.62", "0.38"]'), self.market()])):   # unresolved
            self.assertEqual(nr.universe([bad], 10_000, 20e6), [])


class Scan(unittest.TestCase):
    def test_a_yes_set_under_one_dollar_fills_at_the_next_prints(self):
        ev = event(leg('a', 1.0), leg('b', 0.0), leg('c', 0.0))
        rows = [buy_yes(T0 - 100, 'a', 0.50), buy_yes(T0 - 90, 'b', 0.20), buy_yes(T0 - 30, 'c', 0.10),
                buy_yes(T0 + 60, 'a', 0.51, 40.0), buy_yes(T0 + 120, 'b', 0.20, 80.0), buy_yes(T0 + 200, 'c', 0.12)]
        out, counts = scan(ev, rows)
        self.assertEqual(counts, {'flags': 1, 'unconfirmed': 0})
        t = out[0]
        self.assertEqual(t['ts'], T0)                               # decided at the end of the minute of the last quote
        self.assertAlmostEqual(t['quote_edge'], 1 - (0.80 + 0.03))
        self.assertAlmostEqual(t['cost'], 0.51 + 0.20 + 0.12 + 0.03)   # the confirming prints, never the decision ones
        self.assertAlmostEqual(t['pnl'], 1 - t['cost'])
        self.assertEqual((t['legs'], t['size']), (3, 40.0))

    def test_the_stressed_fee_counts_per_leg(self):
        ev = event(leg('a', 1.0, rate=0.07), leg('b', 0.0, rate=0.07))
        rows = [buy_yes(T0 - 10, 'a', 0.50), buy_yes(T0 - 10, 'b', 0.40),
                buy_yes(T0 + 10, 'a', 0.50), buy_yes(T0 + 10, 'b', 0.40)]
        out, _ = scan(ev, rows)
        fee = 0.07 * 0.5 * 0.5 + 0.07 * 0.4 * 0.6
        self.assertAlmostEqual(out[0]['cost'], 0.92 + fee)

    def test_unconfirmed_when_a_leg_does_not_print_in_the_fill_window(self):
        ev = event(leg('a', 1.0), leg('b', 0.0))
        rows = [buy_yes(T0 - 10, 'a', 0.50), buy_yes(T0 - 10, 'b', 0.30),
                buy_yes(T0 + 10, 'a', 0.50), buy_yes(T0 + 16 * M, 'b', 0.30)]
        out, counts = scan(ev, rows)
        self.assertEqual(out, [])
        self.assertEqual(counts, {'flags': 2, 'unconfirmed': 2})    # at T0, and again at T0 + 1 min on a's print
        at_quote, _ = scan(ev, rows, at_quote=True)             # the diagnostic upper bound ignores confirmation
        self.assertAlmostEqual(at_quote[0]['pnl'], 1 - 0.82)

    def test_a_stale_quote_or_a_small_edge_is_not_flagged(self):
        ev = event(leg('a', 1.0), leg('b', 0.0))
        stale = [buy_yes(T0 - 20 * M, 'a', 0.50), buy_yes(T0 - 10, 'b', 0.30)]
        self.assertEqual(scan(ev, stale)[1]['flags'], 0)
        self.assertEqual(scan(ev, stale, lookback=60)[1]['flags'], 1)
        tight = [buy_yes(T0 - 10, 'a', 0.50), buy_yes(T0 - 10, 'b', 0.475)]    # 1 - 0.995 = 0.5c < 2c
        self.assertEqual(scan(ev, tight, min_edge=0.02)[1]['flags'], 0)

    def test_a_market_listed_later_is_not_in_the_set_and_its_win_is_a_loss(self):
        late = leg('c', 1.0, created=T0 + 3600)
        ev = event(leg('a', 0.0), leg('b', 0.0), late)
        rows = [buy_yes(T0 - 10, 'a', 0.50), buy_yes(T0 - 10, 'b', 0.30),
                buy_yes(T0 + 10, 'a', 0.50), buy_yes(T0 + 10, 'b', 0.30)]
        out, _ = scan(ev, rows)
        self.assertEqual(out[0]['legs'], 2)
        self.assertAlmostEqual(out[0]['pnl'], 0 - 0.82)

    def test_no_minute_after_a_yes_close_is_scanned(self):
        ev = event(leg('a', 1.0, closed=T0 - 60), leg('b', 0.0), leg('c', 0.0))
        rows = [buy_yes(T0 - 10, 'b', 0.01), buy_yes(T0 - 10, 'c', 0.01),
                buy_yes(T0 + 10, 'b', 0.01), buy_yes(T0 + 10, 'c', 0.01)]
        self.assertEqual(scan(ev, rows)[1]['flags'], 0)

    def test_a_leg_closed_no_drops_out(self):
        ev = event(leg('a', 0.0, closed=T0 - 600), leg('b', 1.0), leg('c', 0.0))
        rows = [buy_yes(T0 - 10, 'b', 0.60), buy_yes(T0 - 10, 'c', 0.30),
                buy_yes(T0 + 10, 'b', 0.60), buy_yes(T0 + 10, 'c', 0.30)]
        out, _ = scan(ev, rows)
        self.assertEqual(out[0]['legs'], 2)
        self.assertAlmostEqual(out[0]['pnl'], 1 - 0.92)

    def test_a_no_set_pays_legs_minus_one(self):
        ev = event(leg('a', 1.0), leg('b', 0.0), leg('c', 0.0))
        sell = lambda ts, cid, p: [ts, cid, -1, 0, p, 50.0]     # YES bids
        rows = [sell(T0 - 10, 'a', 0.60), sell(T0 - 10, 'b', 0.30), sell(T0 - 10, 'c', 0.20),
                sell(T0 + 10, 'a', 0.60), sell(T0 + 10, 'b', 0.30), sell(T0 + 10, 'c', 0.20)]
        out, _ = scan(ev, rows, side='no')
        cost = 0.40 + 0.70 + 0.80 + 0.03
        self.assertAlmostEqual(out[0]['quote_edge'], 2 - cost)
        self.assertAlmostEqual(out[0]['payout'], 2.0)
        self.assertAlmostEqual(out[0]['pnl'], 2 - cost)
        self.assertEqual(scan(ev, rows, side='yes')[1]['flags'], 0)   # bids never price the YES set

    def test_one_trade_per_fill_window_and_decisions_inside_the_window_only(self):
        ev = event(leg('a', 1.0), leg('b', 0.0))
        rows = []
        for k in range(30):                                       # a gap printing every minute for 30 minutes
            rows += [buy_yes(T0 + k * M - 10, 'a', 0.40), buy_yes(T0 + k * M - 10, 'b', 0.40)]
        out, _ = scan(ev, rows, window=(T0, T0 + 3600))
        self.assertEqual([t['ts'] - T0 for t in out], [0, 15 * M])
        self.assertEqual(scan(ev, rows, window=(T0 + 3600, T0 + 7200))[0], [])


class Tape(unittest.TestCase):
    def test_the_cursor_walk_is_cached_and_an_expired_cursor_restarts(self):
        page = lambda ts, cur: {'data': [{'timestamp': ts, 'condition_id': 'a', 'side': 'BUY', 'outcome_index': 0,
                                          'price': 0.5, 'size': 1.0}], 'pagination': {'next_cursor': cur}}
        answers = [page(3, 'c1'), {'error': 'bad cursor'}, page(3, 'c1'), page(2, None)]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(nr, 'CACHE', Path(d)), \
                mock.patch.object(nr, 'get', side_effect=answers) as get:
            rows = nr.event_tape('9')
            self.assertEqual([r[0] for r in rows], [3, 2])
            self.assertEqual(get.call_args.args[1]['cursor'], 'c1')
            self.assertEqual(nr.event_tape('9'), rows)            # the second read is the cache
            self.assertEqual(get.call_count, 4)


class Bar(unittest.TestCase):
    def test_select_dev_bar_and_verdict(self):
        grid = [{'side': 'yes', 'trades': 50, 'events': 40, 't_event': 2.5, 'mean_pnl': 0.01},
                {'side': 'no', 'trades': 50, 'events': 1, 't_event': 9.0, 'mean_pnl': 0.05}]
        cfg = CFG | {'min_trades': 30, 'min_events': 30}
        sel = nr.select(grid, cfg)
        self.assertEqual(sel['side'], 'yes')
        self.assertTrue(nr.dev_bar(sel))
        self.assertFalse(nr.dev_bar(sel | {'t_event': 1.9}))
        hold = {'events': 40, 'mean_pnl': 0.01, 't_event': 2.1, 'capacity_usd_year': 6000.0, 'roc_ann': 0.08}
        self.assertEqual(nr.verdict(hold, 0.04, cfg)[0], 'edge')
        self.assertEqual(nr.verdict(hold | {'capacity_usd_year': 4000.0}, 0.04, cfg)[0], 'no edge')
        self.assertEqual(nr.verdict(hold | {'roc_ann': 0.05}, 0.04, cfg)[0], 'no edge')
        self.assertEqual(nr.verdict(hold | {'events': 10}, 0.04, cfg)[0], 'inconclusive')

    def test_the_holdout_refuses_without_a_dev_pass(self):
        with self.assertRaises(SystemExit):
            nr.holdout({'rules': {'selected': {'side': 'yes'}, 'dev_bar': False}}, CFG, False)


class Develop(unittest.TestCase):
    def test_develop_scans_the_dev_window_only_and_appends_every_rule(self):
        june, march = 1_750_000_020 - 1_750_000_020 % M, 1_773_000_000 - 1_773_000_000 % M   # 2025-06, 2026-03
        mk = lambda cid, prices: {'cid': cid, 'created': '2025-01-02T00:00:00Z', 'closed': '2026-06-01 00:00:00+00',
                                  'prices': prices, 'fees_enabled': False, 'fee_rate': 0.0}
        raw = [{'id': '5', 'augmented': False, 'volume': 1e5, 'tags': ['politics'],
                'markets': [mk('a', '["1", "0"]'), mk('b', '["0", "1"]')]}]
        rows = []
        for t in (june, march):     # the same 18c gap in the dev and the holdout window
            rows += [buy_yes(t - 10, 'a', 0.5), buy_yes(t - 10, 'b', 0.3),
                     buy_yes(t + 10, 'a', 0.5), buy_yes(t + 10, 'b', 0.3)]
        cfg = nr.spec() | {'min_trades': 1, 'min_events': 1}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(nr, 'events', return_value=raw), \
                mock.patch.object(nr, 'event_tape', return_value=rows), \
                mock.patch.object(nr, 'TRIALS', Path(d) / 'trials.jsonl'):
            res = nr.develop(cfg)
            trials = (Path(d) / 'trials.jsonl').read_text().splitlines()
        self.assertEqual(len(trials), 8)
        yes = [g for g in res['rules']['grid'] if g['side'] == 'yes']
        self.assertEqual({g['trades'] for g in yes}, {1})                  # June only; March is the holdout's
        self.assertIsNone(res['holdout'])
        self.assertEqual(res['sample']['dev']['events_read'], 1)


class Spec(unittest.TestCase):
    def test_the_toml_loads_with_its_fixed_grid(self):
        cfg = nr.spec()
        self.assertEqual(len(nr.rules(cfg)), 8)
        self.assertEqual((cfg['fill'], cfg['slippage'], cfg['min_capacity']), (15 * M, 0.01, 5000.0))


if __name__ == '__main__':
    unittest.main()
