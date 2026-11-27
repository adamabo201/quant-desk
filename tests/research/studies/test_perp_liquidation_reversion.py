"""perp-liquidation-reversion (#3255): buckets and the heartbeat's recorded buckets, the burst rule, look-ahead (later
data never changes an earlier signal or trade), one position per coin, pricing with stressed costs and funding, the
daily sleeve series, the no-burst control, coverage, every refusal of the look, the counts-only status and a tiny
end-to-end look; the rulings of the #3640 review (2026-11-25) by number. Synthetic recorder files in the recorder's own format and synthetic klines only: no recorded
liquidation, no network."""
import ast
import json
import math
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import numpy as np

from lab.marketdata import liquidations as liq
from lab.research.studies import perp_liquidation_reversion as m

B, MIN, H, DAY = m.BUCKET_MS, m.MIN_MS, m.HOUR_MS, m.DAY_MS
W0 = m.WINDOW[0]                  # 2026-12-07 00:00 UTC
TRAIL = 12                        # the fixture's trailing window: one hour of buckets, not 7 days
WIN = (W0, W0 + 6 * H)            # the fixture's window: six hours
LO, HI = W0 - (TRAIL + 1) * B, W0 + 8 * H


class Fx:
    """Recorder files under a temporary root, as ``liquidations.Recorder`` writes them."""

    def __init__(self, root):
        self.root = Path(root)

    def _append(self, folder, t, rec):
        path = self.root / folder / f'{liq.day_of(t)}.ndjson'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as f:
            f.write(json.dumps(rec) + '\n')

    def beats(self, start, end, venue='bybit'):
        """One healthy session from ``start`` to ``end``: up, then a beat every 30 s, then down."""
        self._append(f'{venue}/beats', start, {'t': start, 'event': 'up', 'session': start})
        for t in range(start + 30_000, end, 30_000):
            self._append(f'{venue}/beats', t, {'t': t, 'event': 'beat', 'session': start})
        self._append(f'{venue}/beats', end, {'t': end, 'event': 'down', 'session': start, 'reason': 'stopped'})

    def liq(self, t, coin, S, usd, price=100.0, rx=None):
        """One Bybit push holding one liquidation of ``usd`` notional at time ``t``."""
        item = {'T': t, 's': f'{coin}USDT', 'S': S, 'v': str(usd / price), 'p': str(price)}
        self._append('bybit', rx or t + 300, {'rx': rx or t + 300, 'm': {'topic': f'allLiquidation.{coin}USDT',
                                                                     'type': 'snapshot', 'ts': t, 'data': [item]}})

    def okx(self, t, coin, sz, px):
        self._append('okx', t, {'rx': t, 'm': {'arg': {'channel': 'liquidation-orders', 'instType': 'SWAP'},
                                               'data': [{'instId': f'{coin}-USDT-SWAP',
                                                         'details': [{'ts': str(t), 'sz': str(sz), 'bkPx': str(px)}]}]}})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'liquidations'
        self.fx = Fx(self.root)
        for name, value in (('TRAIL', TRAIL), ('WINDOW', WIN)):
            p = patch.object(m, name, value)
            p.start()
            self.addCleanup(p.stop)

    def rec(self, lo=LO, hi=HI):
        return m.Recording(self.root, lo, hi)


def flat_klines(lo, hi, price=100.0, moves=None):
    """``{minute: (open, high, low)}``: a flat price, with ``moves`` {minute: open} changing it from that minute on."""
    out, p = {}, price
    for t in range(lo, hi, MIN):
        p = (moves or {}).get(t, p)
        out[t] = (p, p * 1.001, p * 0.999)
    return out


class Buckets(Base):
    def test_an_item_at_a_bucket_end_belongs_to_the_next_bucket(self):
        self.assertEqual(m.bucket_end(W0), W0 + B)
        self.assertEqual(m.bucket_end(W0 - 1), W0)

    def test_a_bucket_is_recorded_only_when_one_span_covers_it_whole(self):
        flags = m.recorded_flags([(LO + 60_000, LO + 3 * B)], LO, LO + 4 * B)
        self.assertEqual(flags.tolist(), [False, True, True, False])

    def test_items_land_in_their_bucket_by_side_and_notional(self):
        self.fx.beats(LO - H, HI)
        self.fx.liq(W0 + 10, 'BTC', 'Buy', 300_000)
        self.fx.liq(W0 + 20, 'BTC', 'Sell', 1_000)
        self.fx.liq(W0 + 30, 'PEPE', 'Buy', 9e9)        # not in the universe
        r = self.rec()
        i = r.index(W0 + B)
        self.assertAlmostEqual(r.notional[('BTC', 'long')][i], 300_000)
        self.assertAlmostEqual(r.notional[('BTC', 'short')][i], 1_000)
        self.assertEqual(r.counts['items'], 2)

    def test_bybit_side_mapping_and_bad_items(self):
        rec = {'m': {'data': [{'T': 1, 's': 'ETHUSDT', 'S': 'Buy', 'v': '2', 'p': '10'},
                              {'T': 2, 's': 'ETHUSDT', 'S': 'Sell', 'v': '1', 'p': '10'},
                              {'T': 3, 's': 'ETHUSDT', 'S': 'Hold', 'v': '1', 'p': '10'},
                              {'T': 4, 's': 'ETHUSDT', 'v': '1'}]}}
        self.assertEqual([x[:4] for x in m.bybit_items(rec)], [('ETH', 'long', 1, 20.0), ('ETH', 'short', 2, 10.0)])

    def test_exact_duplicates_all_count_and_are_reported(self):  # ruling 5
        self.fx.beats(LO - H, HI)
        self.fx.liq(W0 + 10, 'BTC', 'Buy', 300_000)
        self.fx.liq(W0 + 10, 'BTC', 'Buy', 300_000, rx=W0 + 500)
        r = self.rec()
        self.assertAlmostEqual(r.notional[('BTC', 'long')][r.index(W0 + B)], 600_000)
        self.assertEqual(r.counts['duplicates'], 1)

    def test_okx_notional_uses_the_contract_value(self):
        rec = {'m': {'data': [{'instId': 'BTC-USDT-SWAP', 'details': [{'ts': '5', 'sz': '3', 'bkPx': '100'}]},
                              {'instId': 'PEPE-USDT-SWAP', 'details': [{'ts': '5', 'sz': '3', 'bkPx': '100'}]}]}}
        self.assertEqual(list(m.okx_items(rec, {'BTC': 0.01})), [('BTC', 5, 3.0)])


class Signal(Base):
    def setUp(self):
        super().setUp()
        self.fx.beats(LO - H, HI)

    def test_a_burst_needs_the_quantile_and_the_floor(self):
        self.fx.liq(W0 + 60_000, 'BTC', 'Buy', 300_000)   # above an all-zero trailing window and the $250k floor
        self.fx.liq(W0 + 60_000, 'ETH', 'Buy', 200_000)   # under the floor
        r = self.rec()
        i = r.index(W0 + B)
        self.assertTrue(m.burst(r, 'BTC', 'long', i, 0.99))
        self.assertFalse(m.burst(r, 'ETH', 'long', i, 0.99))
        self.assertFalse(m.burst(r, 'BTC', 'short', i, 0.99))

    def test_an_item_received_after_the_decision_minute_never_decides_its_burst(self):  # ruling 12
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000, rx=W0 + B + m.LATENCY_MS + 1)   # received a millisecond too late
        self.fx.liq(W0 + 1, 'ETH', 'Buy', 300_000, rx=W0 + B + m.LATENCY_MS)       # just in time
        r = self.rec()
        i = r.index(W0 + B)
        self.assertFalse(m.burst(r, 'BTC', 'long', i, 0.99))
        self.assertTrue(m.burst(r, 'ETH', 'long', i, 0.99))
        self.assertEqual((r.counts['late_excluded'], r.counts['items']), (1, 1))
        self.assertEqual([t.coin for t in m.simulate(r, 0.99, 1)[0]], ['ETH'])

    def test_the_quantile_reads_the_trailing_recorded_buckets(self):
        for k in range(TRAIL):                              # every trailing bucket at $400k
            self.fx.liq(W0 - (k + 1) * B + 1, 'BTC', 'Buy', 400_000)
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        r = self.rec()
        self.assertFalse(m.burst(r, 'BTC', 'long', r.index(W0 + B), 0.99))

    def test_no_signal_when_under_eighty_percent_of_the_trailing_window_is_recorded(self):
        (self.root / 'bybit' / 'beats').rename(self.root / 'old')
        self.fx.beats(W0 - 9 * B, HI)                        # 9 of 12 trailing buckets recorded: 75%
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        r = self.rec()
        self.assertFalse(m.valid(r, r.index(W0 + B)))
        self.assertTrue(m.valid(r, r.index(W0 + 2 * B)))    # 10 of 12 one bucket later

    def test_long_liquidations_buy_short_ones_sell_and_both_sides_trade_nothing(self):
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        self.fx.liq(W0 + 1, 'ETH', 'Sell', 300_000)
        self.fx.liq(W0 + 1, 'SOL', 'Buy', 300_000)
        self.fx.liq(W0 + 2, 'SOL', 'Sell', 300_000)
        trades, counts = m.simulate(self.rec(), 0.99, 1)
        self.assertEqual({(t.coin, t.d) for t in trades}, {('BTC', 1), ('ETH', -1)})
        self.assertEqual(counts['both_sides'], 1)
        btc = next(t for t in trades if t.coin == 'BTC')
        self.assertEqual((btc.signal, btc.entry, btc.exit), (W0 + B, W0 + B + MIN, W0 + B + MIN + H))

    def test_a_burst_while_the_coin_is_open_is_ignored(self):
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        self.fx.liq(W0 + 30 * MIN + 1, 'BTC', 'Sell', 5_000_000)  # 30 minutes later, the 1-hour position still open
        self.fx.liq(W0 + 2 * H + 1, 'BTC', 'Sell', 9_000_000)     # after it closed
        trades, counts = m.simulate(self.rec(), 0.99, 1)
        self.assertEqual([(t.d, t.signal) for t in trades], [(1, W0 + B), (-1, W0 + 2 * H + B)])
        self.assertEqual(counts['ignored_open'], 1)
        self.assertEqual(len(m.simulate(self.rec(), 0.99, 4)[0]), 1)  # a 4-hour hold ignores both

    def test_only_the_window_trades(self):
        self.fx.liq(W0 - B + 1, 'BTC', 'Buy', 300_000)       # the bucket ending at the window start
        self.fx.liq(WIN[1] + 1, 'BTC', 'Buy', 300_000)       # after the window
        self.assertEqual(m.simulate(self.rec(), 0.99, 1)[0], [])


class LookAhead(Base):
    def test_later_data_never_changes_an_earlier_signal_or_trade(self):
        self.fx.beats(LO - H, HI)
        r = self.rec()
        rng = np.random.default_rng(7)
        for key in r.notional:
            r.notional[key][:] = rng.choice([0.0, 0.0, 0.0, 3e5, 6e5, 2e6], size=r.n)
        cut = r.index(W0 + 3 * H)
        before = {(c, s, i): m.burst(r, c, s, i, 0.99) for c in m.COINS for s in m.SIDES for i in range(cut + 1)}
        trades = m.simulate(r, 0.99, 1)[0]
        for key in r.notional:
            r.notional[key][cut + 1:] = rng.choice([0.0, 9e6], size=r.n - cut - 1)
        r.flag[cut + 1:] = rng.random(r.n - cut - 1) > 0.5
        r.cum = np.concatenate([[0], np.cumsum(r.flag)])
        after = {(c, s, i): m.burst(r, c, s, i, 0.99) for c in m.COINS for s in m.SIDES for i in range(cut + 1)}
        self.assertEqual(before, after)
        early = [t for t in trades if t.signal <= W0 + 3 * H]
        self.assertTrue(early)
        self.assertEqual([t for t in m.simulate(r, 0.99, 1)[0] if t.signal <= W0 + 3 * H], early)
        for t in trades:   # every input of a signal is dated before its entry
            self.assertLess(t.signal, t.entry)
            self.assertEqual(t.entry - t.signal, m.LATENCY_MS)

    def test_the_control_comes_an_hour_or_more_after_the_signal_with_its_side(self):
        self.fx.beats(LO - H, HI)
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        self.fx.liq(W0 + H + 1, 'BTC', 'Sell', 300_000)       # a burst exactly an hour later: skipped
        r = self.rec()
        t = m.simulate(r, 0.99, 1)[0][0]
        c = m.control(r, t, 0.99)
        self.assertEqual((c.coin, c.d, c.signal), ('BTC', 1, t.signal + H + B))
        self.assertEqual((c.entry - c.signal, c.exit - c.entry), (t.entry - t.signal, t.exit - t.entry))


class Pricing(unittest.TestCase):
    def setUp(self):
        self.t = m.Trade('BTC', 1, W0 + B, W0 + B + MIN, W0 + B + MIN + H)
        self.k = flat_klines(self.t.entry, self.t.exit + MIN, 100.0, {self.t.exit: 101.0})

    def test_gross_costs_and_stressed_funding_on_the_notional_at_the_print(self):  # ruling 9
        prints = [(self.t.entry, 0.01), (self.t.entry + 30 * MIN + 5, 0.001), (self.t.exit, -0.002), (self.t.exit + 5, 0.5)]
        r = m.price(self.t, self.k, prints)
        self.assertAlmostEqual(r['gross'], 0.01)
        # the print at entry is outside (entry, exit]; the exit print is on a notional 1% larger
        self.assertAlmostEqual(r['funding'], 0.001 * 1.5 - 0.002 * 0.5 * 1.01)
        self.assertAlmostEqual(r['net'], 0.01 - r['funding'] - 2 * 0.0015)
        self.assertAlmostEqual(r['range'], 0.002)
        short = m.price(m.Trade('BTC', -1, self.t.signal, self.t.entry, self.t.exit), self.k, prints)
        self.assertAlmostEqual(short['gross'], -0.01)
        self.assertAlmostEqual(short['funding'], -0.001 * 0.5 + 0.002 * 1.5 * 1.01)

    def test_a_missing_kline_takes_the_first_open_within_five_minutes_else_the_trade_is_unpriced(self):  # ruling 6
        k = {self.t.entry + 3 * MIN: (100.0, 100.0, 100.0), self.t.exit + 5 * MIN: (102.0, 102.0, 102.0)}
        rows, unpriced = m.price_all([self.t], {'BTC': k}, {})
        self.assertEqual(unpriced, 0)
        self.assertAlmostEqual(rows[0]['gross'], 0.02)
        s = m.daily_series(rows, {'BTC': k}, (W0, W0 + DAY))
        self.assertAlmostEqual(s.sum(), m.SHARE * rows[0]['net'])
        late = {self.t.entry: (100.0, 100.0, 100.0), self.t.exit + 6 * MIN: (102.0, 102.0, 102.0)}
        self.assertEqual(m.price_all([self.t], {'BTC': late}, {}), ([], 1))
        self.assertEqual(m.price_all([self.t], {'BTC': self.k}, {'BTC': [(self.t.entry + 2 * H, 0.001)]})[1], 0)
        gap = {t: v for t, v in self.k.items() if not self.t.entry + 20 * MIN <= t <= self.t.entry + 40 * MIN}
        self.assertEqual(m.price_all([self.t], {'BTC': gap}, {'BTC': [(self.t.entry + 30 * MIN, 0.001)]})[1], 1)

    def test_the_t_bill_bar_reads_the_lower_annualisation(self):  # ruling 8
        import pandas as pd
        s = pd.Series([0.01, -0.01] * 10)
        a = m.annual(s)
        self.assertAlmostEqual(a['ann_mean'], 0.0)
        self.assertLess(a['ann_compounded'], 0.0)
        self.assertEqual(a['ann_return'], a['ann_compounded'])
        up = m.annual(pd.Series([0.001] * 20))
        self.assertEqual(up['ann_return'], up['ann_mean'])

    def test_the_daily_series_marks_at_midnight_and_sums_to_the_net(self):
        t = m.Trade('ETH', -1, W0 + DAY - 2 * H, W0 + DAY - 2 * H + MIN, W0 + DAY + 2 * H + MIN)
        k = flat_klines(W0, W0 + 2 * DAY, 100.0, {W0 + DAY - H: 98.0, W0 + DAY + H: 99.0})
        row = m.price(t, k, [(W0 + DAY, 0.001)])
        s = m.daily_series([row], {'ETH': k}, (W0, W0 + 3 * DAY))
        self.assertEqual(len(s), 3)
        self.assertAlmostEqual(s.sum(), m.SHARE * row['net'])
        # the 00:00 print, on a notional 2% smaller, is received at half: day one
        self.assertAlmostEqual(s.iloc[0], m.SHARE * (0.02 - 0.0015 + 0.001 * 0.5 * 0.98))
        self.assertAlmostEqual(s.iloc[1], m.SHARE * (-0.01 - 0.0015))
        self.assertEqual(s.iloc[2], 0.0)

    def test_cluster_t(self):
        self.assertAlmostEqual(m.cluster_t([1.0, 3.0, 2.0, 4.0], ['a', 'a', 'b', 'b']), 5.0)
        self.assertTrue(math.isnan(m.cluster_t([1.0, 2.0], ['a', 'a'])))  # one cluster: no t


class Coverage(Base):
    def test_an_hour_needs_the_heartbeat_and_valid_buckets(self):
        self.fx.beats(LO - H, W0 + 2 * H + 10 * MIN)
        self.fx.beats(W0 + 2 * H + 12 * MIN, HI)              # a reconnect inside hour 2
        cov = m.coverage(self.rec())
        self.assertEqual((cov['hours'], cov['covered_hours']), (6, 5))
        self.assertEqual(cov['uncovered'], [liq.iso(W0 + 2 * H)])


class Src:
    """Public data for the look, synthetic: flat klines with a jump after the BTC burst, no funding."""

    def __init__(self, moves=None):
        self.calls = 0
        self.moves = moves or {}

    def klines(self, coin, lo, hi):
        self.calls += 1
        return flat_klines(lo, hi, 100.0, self.moves.get(coin))

    def funding(self, coin, lo, hi):
        return []

    def okx_ct_val(self):
        return {c: 1.0 for c in m.COINS}

    def cash(self):
        return 0.04, None


class Look(Base):
    def setUp(self):
        super().setUp()
        self.trials = Path(self.root.parent) / 'trials.jsonl'
        p = patch.object(m, 'OPEN_POINTS', ())
        p.start()
        self.addCleanup(p.stop)

    def look(self, previous=None, today=date(2027, 3, 9), force=False, src=None, frozen=(), data=()):
        return m.look(previous, lambda: self.rec(), src or Src({'BTC': {W0 + B + MIN + 30 * MIN: 101.0}}),
                      today=today, force=force, trials=self.trials, family=lambda: [0.1, -0.1] * 10,
                      frozen=list(frozen), verify=lambda: list(data))

    def refused(self, previous=None, today=date(2027, 3, 9), force=False, frozen=(), data=()):
        with self.assertRaises(SystemExit) as e:
            m.look(previous, self.fail_read, Src(), today=today, force=force, trials=self.trials,
                   frozen=list(frozen), verify=lambda: list(data))
        self.assertFalse(self.trials.exists())
        return str(e.exception)

    def recorded(self):
        self.fx.beats(LO - H, HI)
        self.fx.beats(LO - H, HI, venue='okx')
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        self.fx.okx(W0 + 1, 'BTC', 3_000, 100.0)

    def test_open_points_refuse_the_look_even_forced(self):
        with patch.object(m, 'OPEN_POINTS', ('study_commit not pinned',)):
            for force in (False, True):
                self.assertIn('study_commit not pinned', self.refused(today=date(2027, 4, 1), force=force))

    def test_unfrozen_code_is_refused_and_a_forced_look_fails(self):  # ruling 11
        self.assertIn('not the frozen one', self.refused(frozen=['study_commit is not a commit']))
        self.recorded()
        res = self.look(force=True, frozen=['study_commit is not a commit'])
        self.assertEqual(res['verdict'], 'no edge')
        self.assertTrue(res['contaminated'])

    def test_a_copy_off_its_manifest_is_refused_before_reading_and_a_forced_look_fails(self):  # A7
        self.assertIn('not the recording', self.refused(data=['bybit/2026-12-07.ndjson differs from the manifest']))
        self.recorded()
        res = self.look(force=True, data=['bybit/2026-12-07.ndjson differs from the manifest'])
        self.assertEqual(res['verdict'], 'no edge')
        self.assertIn('copy off its manifest', res['summary']['verdict_reason'])

    @staticmethod
    def fail_read():
        raise AssertionError('read')

    def test_a_look_before_look_after_is_refused_before_anything_is_read_and_a_forced_one_fails(self):
        self.refused(today=date(2027, 3, 8))
        self.recorded()
        res = self.look(today=date(2027, 3, 8), force=True)
        self.assertTrue(res['holdout']['early_look'])
        self.assertEqual(res['verdict'], 'no edge')
        self.assertIn('early look', res['summary']['verdict_reason'])

    def test_a_second_look_is_refused_and_a_forced_one_keeps_the_first_verdict(self):
        self.recorded()
        first = self.look() | {'verdict': 'edge'}
        self.trials.unlink()
        self.refused(previous=first)
        again = self.look(previous=first, force=True)
        self.assertEqual(again['verdict'], 'edge')
        self.assertTrue(again['contaminated'])
        self.assertEqual(len(again['previous_holdouts']), 1)

    def test_a_tiny_look_appends_four_trials_and_fails_on_too_few_trades(self):
        self.recorded()
        res = self.look()
        hold = res['holdout']
        self.assertEqual(hold['coverage']['share'], 1.0)
        primary = hold['configs'][hold['primary']]
        self.assertEqual(primary['trades'], 1)
        self.assertAlmostEqual(primary['mean'], 0.01 - 2 * m.COST)
        self.assertEqual(res['verdict'], 'no edge')
        self.assertTrue(any('trades < 50' in r for r in hold['reasons']))
        self.assertEqual(hold['dsr_trials'], 24)
        rows = [json.loads(x) for x in self.trials.read_text().splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(r['primary'] for r in rows), 1)
        self.assertEqual({(r['config']['q'], r['config']['hold_hours']) for r in rows}, set(m.GRID))
        self.assertEqual(hold['diagnostics']['bybit_vs_okx']['BTC']['okx_usd'], 300_000.0)
        self.assertEqual(hold['diagnostics']['no_burst_control']['trades'], 1)

    def test_under_eighty_percent_coverage_is_untestable_and_nothing_is_priced(self):
        self.fx.beats(LO - H, W0 + 3 * H)
        src = Src()
        res = self.look(src=src)
        self.assertEqual(src.calls, 0)
        self.assertEqual(res['verdict'], 'no edge')
        self.assertIn('untestable', res['summary']['verdict_reason'])
        self.assertNotIn('configs', res['holdout'])
        self.assertEqual(len(self.trials.read_text().splitlines()), 4)

    def test_the_look_needs_its_research_review_before_anything_is_read(self):
        with patch.dict(os.environ, {'HOLDOUT_REVIEW': ''}), patch.object(m, 'load', side_effect=AssertionError):
            with self.assertRaises(SystemExit) as e:
                m.main(['--look', '--root', str(self.root)])
        self.assertIn('HOLDOUT_REVIEW', str(e.exception))


class Status(Base):
    def test_status_counts_only_and_never_reads_a_price(self):
        self.fx.beats(LO - H, HI)
        self.fx.beats(LO - H, HI, venue='okx')
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        with patch.object(m, 'PublicSources', side_effect=AssertionError('no public data in status')):
            before = m.status(self.root, W0 - H)
            during = m.status(self.root, W0 + 4 * H)
        self.assertIn('opens on', before['window']['note'])
        self.assertEqual(before['venues']['bybit']['days_without_data'], ['2026-12-06'])  # beats only that day
        self.assertEqual(during['window']['covered_hours'], 4)
        self.assertEqual(during['window']['valid_buckets'], 48)
        text = json.dumps(during)
        for word in ('net', 'gross', 'return', 'pnl', 'price', 'sharpe', 'burst', 'long', 'short'):  # ruling A6
            self.assertNotIn(f'"{word}', text)


class Manifest(Base):
    NOW = W0 + 3 * DAY                          # the fixture's last read day (the window's end + a day) is over

    def test_the_copy_must_match_the_manifest_written_where_it_was_recorded(self):  # A7
        self.fx.beats(LO - H, HI)
        self.fx.liq(W0 + 1, 'BTC', 'Buy', 300_000)
        self.assertIn('no readable', m.manifest_problems(self.root)[0])
        with self.assertRaises(SystemExit):
            m.write_manifest(self.root, W0 + DAY)            # the last day it reads is not over
        made = m.write_manifest(self.root, self.NOW)
        self.assertEqual(made['files'], 3)                   # bybit data and two days of beats
        self.assertEqual(m.manifest_problems(self.root), [])
        data = self.root / 'bybit' / '2026-12-07.ndjson'
        data.write_text(data.read_text() + '{}\n')
        self.assertEqual(m.manifest_problems(self.root), ['bybit/2026-12-07.ndjson differs from the manifest'])
        data.unlink()
        self.assertEqual(m.manifest_problems(self.root), ['bybit/2026-12-07.ndjson is in the manifest but not in the copy'])
        self.fx.liq(W0 + 1, 'ETH', 'Buy', 1)
        self.fx.beats(LO - H, HI, venue='okx')
        self.assertTrue(any('okx/beats' in x and 'not in the manifest' in x for x in m.manifest_problems(self.root)))

    def test_status_on_an_empty_root(self):
        res = m.status(self.root, W0 + H)
        self.assertEqual(res['venues']['bybit']['data_days'], 0)
        self.assertEqual(res['window']['covered_hours'], 0)


class Toml(unittest.TestCase):
    def test_the_rule_constants_come_from_the_toml(self):
        self.assertEqual(m.COINS, liq.COINS)
        self.assertIn('1/11', m.FIX['position_share'])
        self.assertEqual(len(m.GRID), 4)
        self.assertIn(m.PRIMARY, m.GRID)
        self.assertEqual((m.COST, m.BASE_COST, m.TRAIL), (0.0015, 0.0008, 2016))
        self.assertEqual(m.WINDOW, (W0, W0 + 91 * DAY))
        self.assertEqual(liq.iso(W0), '2026-12-07T00:00:00+00:00')

    def test_study_commit_is_pinned_so_no_point_is_open(self):  # ruling 11, re-pinned 2026-11-25 (#3653)
        self.assertEqual(m.OPEN_POINTS, ())
        self.assertEqual(m.FIX['study_commit'], 'b349f51e13fca9df550203cc13df773231f41ded')

    def test_the_recorder_is_pinned_in_full(self):  # ruling 11: the last develop commit to the recorder (#3405)
        self.assertEqual(m.FIX['recorder_commit'], '1ab2a9275cd1d302f929c571f3de117890ab9ea7')
        if m._git_show(f"{m.FIX['study_commit']}:{m.MODULE_PATH}") is None:
            self.skipTest('no git history here: the pins are compared where the look runs')
        self.assertEqual(m.frozen_check(), [])

    def test_a_filled_commit_compares_this_module_the_fixed_values_and_the_recorder(self):
        here = (m.REPO / m.MODULE_PATH).read_text(encoding='utf-8')
        rec = (m.REPO / m.RECORDER_PATH).read_text(encoding='utf-8')
        toml = (m.REPO / m.TOML_PATH).read_text(encoding='utf-8')
        files = {m.MODULE_PATH: here, m.RECORDER_PATH: rec, m.TOML_PATH: toml}
        show = lambda spec: files[spec.split(':', 1)[1]]  # noqa: E731
        check = lambda when=lambda c: W0 - DAY: m.frozen_check('a' * 40, 'b' * 40, show, when)  # noqa: E731
        self.assertEqual(check(), [])
        self.assertEqual(len(check(lambda c: W0)), 2)        # dated the day the window opens: too late
        files[m.TOML_PATH] = toml.replace('min_trades = 50', 'min_trades = 40')
        self.assertEqual(len(check()), 1)
        files[m.TOML_PATH] = toml.replace('study_commit = "b349f51e13fca9df550203cc13df773231f41ded', 'study_commit = "x')  # the pins may differ
        self.assertEqual(check(), [])
        files[m.TOML_PATH] = toml
        files[m.RECORDER_PATH] = rec + '\n'
        self.assertEqual(len(check()), 1)
        files[m.RECORDER_PATH] = rec
        files[m.MODULE_PATH] = here + '\n'
        self.assertEqual(len(check()), 1)

    def test_the_frozen_check_compares_the_whole_toml_but_study_commit(self):  # #3653
        files = {p: (m.REPO / p).read_text(encoding='utf-8') for p in (m.MODULE_PATH, m.RECORDER_PATH, m.TOML_PATH)}
        toml = files[m.TOML_PATH]
        show = lambda spec: files[spec.split(':', 1)[1]]  # noqa: E731
        check = lambda: m.frozen_check('a' * 40, 'b' * 40, show, lambda c: W0 - DAY)  # noqa: E731
        for a, b in (('q = [0.99, 0.999]', 'q = [0.99, 0.995]'),
                     ('holdout = ["2026-12-07", "2027-03-07"]', 'holdout = ["2026-12-07", "2027-03-14"]'),
                     ('"LTC", "BCH"', '"LTC", "TRX", "BCH"'),
                     ('kind = "crypto_study"', 'kind = "crypto_studies"'),
                     ('recorder_commit = "1ab2a927', 'recorder_commit = "2ab2a927')):
            files[m.TOML_PATH] = toml.replace(a, b)
            self.assertNotEqual(files[m.TOML_PATH], toml, a)
            self.assertEqual(check(), [f'{m.TOML_PATH} (all of it but fixed.study_commit) differs from study_commit '
                                       'aaaaaaaaaaaa'], a)
        files[m.TOML_PATH] = toml.replace('# No window, cost', '# Still no window, cost')
        self.assertEqual(check(), [])                        # comments are not compared

    def test_no_order_or_venue_code_is_imported(self):
        tree = ast.parse(Path(m.__file__).read_text(encoding='utf-8'))
        names = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
                {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertFalse({x for x in names if x and x.startswith(('lab.trading', 'lab.venues', 'lab.predmarkets'))})


if __name__ == '__main__':
    unittest.main()
