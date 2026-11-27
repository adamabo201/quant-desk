"""kalshi-maker-queue-forward (#3573): the cycle and coverage rules, decision times, the queue-aware fill model, fees,
P&L, locked capital, clustered t, the universe check, look-ahead (later snapshots and prints never change an earlier
decision), every refusal and a tiny end-to-end look. Synthetic recorder files in the recorder's own format and a
synthetic tape only: no recorded book and no network."""
import json
import math
import os
import tempfile
import unittest
from collections import defaultdict
from datetime import date
from pathlib import Path
from unittest.mock import patch

from lab.marketdata import kalshi_books as kb
from lab.predmarkets import kalshi
from lab.research.studies import kalshi_maker_queue_forward as m

H, MIN, DAY = m.HOUR_MS, 60_000, m.DAY_MS
T = m.WINDOW[0] + 10 * H                     # 2026-12-14 10:00 UTC
SERIES = {'KXCPI': ['Economics', 'quadratic', 1], 'KXMENTION': ['Mentions', 'quadratic_with_maker_fees', 1]}


def sampled_ticker() -> str:
    return next(f'KXCPI-26DEC-T{i}' for i in range(1000) if m.sampled(f'KXCPI-26DEC-T{i}'))


K = sampled_ticker()                         # the quoted market is also in the universe check's hash sample
FAV = ([['0.8800', '20.00'], ['0.9000', '50.00']], [['0.0500', '30.00'], ['0.0800', '40.00']])  # YES bid 90c x 50


class Fx:
    """Recorder day files under a temporary root, written as ``kalshi_books.Recorder`` writes them."""

    def __init__(self, root):
        self.root, self.lines, self.last = Path(root), defaultdict(list), {}

    def put(self, folder, t, rec):
        self.lines[(folder, kb.day_of(t))].append(json.dumps({'t': t, **rec}))

    def flush(self):
        for (folder, day), lines in self.lines.items():
            (self.root / folder).mkdir(parents=True, exist_ok=True)
            (self.root / folder / f'{day}.ndjson').write_text('\n'.join(lines) + '\n')
        self.lines.clear()

    def setup(self, t, kept, close=None, eet=None, fm=1, structure='linear_cent'):
        self.put('universe', t, {'event': 'series', 'series': SERIES})
        self.put('universe', t + 1, {'event': 'relist', 'kept': sorted(kept),
                                     'candidates': [[k, 1000.0, 'kept'] for k in sorted(kept)]})
        for k in kept:
            ev = k.rsplit('-', 1)[0]
            self.put('first_seen', t + 1, {'event': 'first_seen', 'ticker': k, 'event_ticker': ev,
                                           'series': ev.split('-')[0], 'category': SERIES[ev.split('-')[0]][0],
                                           'close_time': kb.iso(close or T + 3 * DAY),
                                           'expected_expiration_time': kb.iso(eet or T + 3 * DAY),
                                           'price_level_structure': structure, 'fee_type': 'quadratic',
                                           'fee_multiplier': fm})
        self.kept_t, self.kept = t + 1, sorted(kept)

    def sweeps(self, start, n, book_at, reason=None):
        """``n`` sweeps a minute apart from ``start``: one batch, sent at +100 ms, received at +400 ms, line at +500 ms.
        ``book_at(k, s)`` is the market's book at sweep start ``s``, or None when its poll fails."""
        for i in range(n):
            s = start + i * MIN
            sent, got, end = s + 100, s + 400, s + 500
            failed = []
            for k in self.kept:
                b = book_at(k, s)
                if b is None:
                    failed.append(k)
                elif self.last.get(k) != b and reason is None:
                    self.put('books', sent, {'r': got, 'k': k, 'yes': b[0], 'no': b[1]})
                    self.last[k] = b
            polled = len(self.kept) - len(failed)
            self.put('beats', end, {'event': 'beat' if polled >= 0.95 * len(self.kept) and not reason else 'miss',
                                    'start': s, 'universe': len(self.kept), 'polled': polled, 'failed': len(failed),
                                    'failed_tickers': failed[:2], 'relist_t': self.kept_t,
                                    'batches': [[sent, got, 1, 0, len(self.kept)]], **({'reason': reason} if reason else {})})
            if failed:
                self.put('fails', end, {'failed_tickers': failed})


def tape_rows(*rows):
    return [{'ms': t, 'yes': y, 'count': c, 'taker': tk} for t, y, c, tk in rows]


PRIOR = (T - 2 * H, 0.89, 600, 'yes')          # 600 contracts in the 24 hours before: the volume filter holds


def run(fx_build, tapes, modes=m.VARIANTS):
    with tempfile.TemporaryDirectory() as d:
        fx = Fx(d)
        fx_build(fx)
        fx.flush()
        rec = m.Recording(Path(d))
        covered = m.covered_hours(m.cycles(rec))
        return m.simulate(rec, covered, {k: m.Tape(v, 'linear_cent') for k, v in tapes.items()}, modes), rec, covered


def steady(fx, hours=2, book=FAV, start=T):
    fx.setup(start - H, [K])
    fx.sweeps(start, hours * 60, lambda k, s: book)


class Cycles(unittest.TestCase):
    def test_a_cycle_is_successful_on_polled_over_universe_at_0_99_not_on_the_recorders_beat(self):
        self.assertFalse(m.successful_cycle({'event': 'beat', 'universe': 100, 'polled': 96}))   # a 0.95 beat
        self.assertTrue(m.successful_cycle({'event': 'miss', 'universe': 100, 'polled': 99}))
        self.assertFalse(m.successful_cycle({'event': 'miss', 'universe': 100, 'polled': 100,
                                             'reason': 'disk floor: 900 MB free on the volume, under 1024 MB'}))
        self.assertFalse(m.successful_cycle({'event': 'miss', 'reason': 'no universe yet'}))

    def test_an_hour_is_covered_with_54_successful_cycles(self):
        for n, covered in ((54, True), (53, False)):
            with tempfile.TemporaryDirectory() as d:
                fx = Fx(d)
                fx.setup(T - H, [K])
                fx.sweeps(T, n, lambda k, s: FAV)
                fx.flush()
                self.assertEqual(T in m.covered_hours(m.cycles(m.Recording(Path(d)))), covered)

    def test_the_decision_time_is_the_first_successful_poll_of_the_market_in_a_covered_hour(self):
        def build(fx):
            fx.setup(T - H, [K])
            fx.sweeps(T, 60, lambda k, s: None if s < T + 2 * MIN else FAV)  # its first two polls fail
        quotes, _, _ = run(build, {K: tape_rows(PRIOR)})
        self.assertEqual([q.t0 for q in quotes['queue']], [T + 2 * MIN + 400])

    def test_a_disk_floor_sweep_and_an_uncovered_hour_place_nothing(self):
        def build(fx):
            fx.setup(T - H, [K])
            fx.sweeps(T, 40, lambda k, s: FAV)                  # 40 cycles: not covered
            fx.sweeps(T + H, 60, lambda k, s: FAV, reason='disk floor: 10 MB free')
        quotes, _, covered = run(build, {K: tape_rows(PRIOR)})
        self.assertEqual(covered, set())
        self.assertEqual(quotes['queue'], [])


class Prices(unittest.TestCase):
    def test_prices_are_compared_in_ticks_never_as_floats(self):
        self.assertEqual(m.units('0.9000', 'linear_cent'), m.units(0.9 + 1e-12, 'linear_cent'))
        self.assertEqual(m.units('0.9049', 'linear_cent'), 9000)
        self.assertEqual(m.units('0.0549', 'tapered_deci_cent'), 550)
        self.assertEqual(m.units('0.5549', 'tapered_deci_cent'), 5500)

    def test_size_at_is_zero_inside_the_depth_and_unknown_beyond_it(self):
        ten = [(p, 5.0) for p in range(9100, 10000, 100)] + [(9950, 1.0)]
        self.assertIsNone(m.size_at(ten, 9000))
        self.assertEqual(m.size_at(ten[:3], 9000), 0.0)
        self.assertEqual(m.size_at(ten, 9100), 5.0)

    def test_one_favourite_side_in_range(self):
        self.assertEqual(m.favourite(m.ladder(FAV[0], ''), m.ladder(FAV[1], '')), ('yes', 9000))
        self.assertIsNone(m.favourite([(7900, 1.0)], [(2000, 1.0)]))
        self.assertEqual(m.favourite([(500, 1.0)], [(9900, 1.0)]), ('no', 9900))


class QueueModel(unittest.TestCase):
    def q(self, side='yes', b=9000, s0=30.0, mode='queue', t0=T):
        return m.Quote(K, side, b, t0, t0 + m.LIFE_MS, s0, mode)

    def test_ahead_is_s0_plus_arrivals_between_t0_and_t1(self):
        tape = m.Tape(tape_rows((T + 10_000, 0.90, 5, 'no')))
        q = self.q()
        m.set_ahead(q, tape, T + 60_000, 40.0)
        self.assertEqual(q.ahead, 30 + (40 - 30 + 5))
        q = self.q()
        m.set_ahead(q, tape, T + 60_000, 10.0)                 # the level shrank: no arrival is counted
        self.assertEqual(q.ahead, 30)
        for t1, s1 in ((None, 40.0), (T + 60_000, None)):      # t1 missing or late, or b beyond the depth at t1
            q = self.q()
            m.set_ahead(q, tape, t1, s1)
            self.assertEqual(q.ahead, math.inf)

    def test_at_price_prints_of_the_longshot_taker_consume_the_queue_then_fill(self):
        tape = m.Tape(tape_rows((T + 1_000, 0.90, 100, 'no'),     # inside the clock buffer: never counts
                                (T + 5_000, 0.90, 100, 'no'),     # a block trade: off the book
                                (T + 6_000, 0.90, 25, 'no'),
                                (T + 7_000, 0.90, 8, 'no')))
        tape.block[1] = True
        q = self.q()
        q.pos = 1
        m.set_ahead(q, tape, T + 500, 30.0)                    # t1 before any print: ahead 30
        m.advance(q, tape, T + 10_000)
        self.assertEqual((q.ahead, q.filled), (0.0, 3.0))       # 25 then 5 of 8 ahead, 3 fill
        self.assertEqual(q.fills, [(T + 7_000, 3.0, 'at')])

    def test_a_favourite_taker_print_at_b_crosses_and_fills_the_rest_whatever_the_queue(self):
        # amended 2026-11-24 (#3579 review): a taker who bought our side at b would have hit our resting bid first
        tape = m.Tape(tape_rows((T + 5_000, 0.90, 100, 'yes')))
        for t1, s1 in ((T + 500, 30.0), (None, None)):          # a bounded and an unbounded queue
            q = self.q()
            m.set_ahead(q, tape, t1, s1)
            m.advance(q, tape, T + 10_000)
            self.assertEqual(q.fills, [(T + 5_000, 10.0, 'cross')])
        tape.block[0] = True                                     # a block trade crosses nothing
        q = self.q()
        m.set_ahead(q, tape, T + 500, 30.0)
        m.advance(q, tape, T + 10_000)
        self.assertEqual(q.fills, [])

    def test_a_through_trade_fills_the_rest_whatever_the_queue_and_after_the_cancel_nothing_fills(self):
        tape = m.Tape(tape_rows((T + 5_000, 0.89, 1, 'yes'), (T + m.LIFE_MS + 1, 0.80, 50, 'no')))
        q = self.q()
        m.set_ahead(q, tape, None, None)                       # unbounded: only a through-trade fills
        m.advance(q, tape, T + 2 * m.LIFE_MS)
        self.assertEqual(q.fills, [(T + 5_000, 10.0, 'through')])
        q = self.q()
        q.pos = 1
        m.set_ahead(q, tape, None, None)
        m.advance(q, tape, T + 2 * m.LIFE_MS)
        self.assertEqual(q.fills, [])

    def test_a_later_poll_caps_the_queue_at_the_displayed_size(self):
        tape = m.Tape(tape_rows((T + 200_000, 0.90, 15, 'no')))
        q = self.q(s0=50.0)
        m.set_ahead(q, tape, T + 60_000, 50.0)
        m.cap(q, tape, T + 120_000, 10.0)
        m.cap(q, tape, T + 130_000, None)                      # beyond the depth: no information, no cap
        m.cap(q, tape, T + 140_000, 30.0)                      # a larger level never pushes us back
        m.advance(q, tape, T + 300_000)
        self.assertEqual((q.ahead, q.filled), (0.0, 5.0))

    def test_the_no_side_mirrors_the_yes_side(self):
        tape = m.Tape(tape_rows((T + 5_000, 0.15, 4, 'yes'), (T + 6_000, 0.15, 4, 'no'), (T + 7_000, 0.16, 2, 'no')))
        q = self.q(side='no', b=8500, s0=0.0)
        m.set_ahead(q, tape, T + 1_000, 0.0)                   # nothing printed between t0 and t1: ahead 0
        m.advance(q, tape, T + 10_000)
        self.assertEqual(q.fills, [(T + 5_000, 4.0, 'at'), (T + 6_000, 6.0, 'cross')])  # a NO taker at b crosses


class Simulation(unittest.TestCase):
    def test_a_quote_fills_through_its_queue_and_the_market_is_quoted_again_next_hour(self):
        thinner = (FAV[0][:1] + [['0.9000', '20.00']], FAV[1])  # 30 of the 50 at 90c traded before t1

        def build(fx):
            fx.setup(T - H, [K])
            fx.sweeps(T, 120, lambda k, s: FAV if s < T + MIN else thinner)
        tape = [PRIOR, (T + 30_000, 0.90, 30, 'no'), (T + 5 * MIN, 0.90, 25, 'no'), (T + 20 * MIN, 0.89, 1, 'yes')]
        quotes, _, _ = run(build, {K: tape_rows(*tape)})
        q = quotes['queue']
        self.assertEqual([x.t0 for x in q], [T + 400, T + H + 400])
        self.assertEqual(q[0].fills, [(T + 5 * MIN, 5.0, 'at'), (T + 20 * MIN, 5.0, 'through')])
        self.assertEqual(q[0].t1, T + MIN + 400)
        self.assertEqual(q[0].done_at, T + 20 * MIN)
        front = quotes['front'][0]
        self.assertEqual(front.fills[0], (T + 30_000, 10.0, 'at'))  # front of the queue: the first print fills it

    def test_a_live_quote_blocks_the_next_hour_and_is_cancelled_after_24_hours(self):
        def build(fx):
            steady(fx, hours=26)
        quotes, _, _ = run(build, {K: tape_rows(PRIOR, (T + 23 * H, 0.95, 600, 'yes'))})  # volume, never a fill
        q = quotes['queue']
        self.assertEqual([x.t0 for x in q], [T + 400, T + 24 * H + 400])  # the 24-hour volume still holds then
        self.assertEqual(q[0].cancel, T + 400 + m.LIFE_MS)
        self.assertEqual(q[0].fills, [])

    def test_an_ask_resting_at_or_below_our_bid_in_a_later_book_fills_us_there(self):
        # the NO side's best bid reaches 10c (= 1 - b) at the poll of T + 5 min: an ask at 90c rests on our side
        crossed = (FAV[0], [['0.0500', '30.00'], ['0.1000', '5.00']])

        def build(fx):
            fx.setup(T - H, [K])
            fx.sweeps(T, 60, lambda k, s: crossed if s == T + 5 * MIN else FAV)
        quotes, _, _ = run(build, {K: tape_rows(PRIOR)})
        for mode in m.VARIANTS:
            self.assertEqual(quotes[mode][0].fills, [(T + 5 * MIN + 400, 10.0, 'cross')], mode)
        near = (FAV[0], [['0.0500', '30.00'], ['0.0900', '5.00']])  # 9c: the ask is at 91c, above our bid

        def build2(fx):
            fx.setup(T - H, [K])
            fx.sweeps(T, 60, lambda k, s: near if s == T + 5 * MIN else FAV)
        self.assertEqual(run(build2, {K: tape_rows(PRIOR)})[0]['queue'][0].fills, [])

    def test_a_decision_reads_no_print_after_it(self):
        # the hour-0 quote fills only by a through-trade 1 s after the hour-1 decision time (inside the clock buffer):
        # it is still live at that decision, so hour 1 places nothing and hour 2 does
        prints = tape_rows(PRIOR, (T + H + 1_400, 0.89, 1, 'yes'))
        quotes, _, _ = run(lambda fx: steady(fx, hours=3), {K: prints})
        self.assertEqual([q.t0 for q in quotes['queue']], [T + 400, T + 2 * H + 400])
        self.assertEqual(quotes['queue'][0].done_at, T + H + 1_400)

    def test_a_late_t1_leaves_the_queue_unbounded(self):
        def build(fx):
            fx.setup(T - H, [K])
            fx.sweeps(T, 60, lambda k, s: None if T < s < T + 3 * MIN else FAV)  # next good poll 3 minutes on
        quotes, _, _ = run(build, {K: tape_rows(PRIOR, (T + 4 * MIN, 0.90, 500, 'no'))})
        q = quotes['queue'][0]
        self.assertEqual((q.ahead, q.filled, q.t1), (math.inf, 0.0, None))

    def test_placements_stop_at_the_per_market_cap(self):
        prints = [PRIOR] + [(T + h * H + 10 * MIN, 0.89, 1, 'yes') for h in range(14)]
        quotes, _, _ = run(lambda fx: steady(fx, hours=14), {K: tape_rows(*prints)})
        self.assertEqual(sum(q.filled for q in quotes['queue']), m.MAX_HELD)
        self.assertEqual(len(quotes['queue']), m.MAX_HELD // m.QUOTE)


class LookAhead(unittest.TestCase):
    """Later books, sweeps and prints never change a decision taken before them."""
    CUT = T + 3 * H + 30 * MIN

    def scenario(self, later_book, later_prints, until=6):
        def book_at(k, s):
            return FAV if s < self.CUT else later_book
        prints = [PRIOR] + [(T + h * H + 7 * MIN, 0.90, 70, 'no') for h in range(until)] + later_prints

        def build(fx):
            fx.setup(T - H, [K])
            fx.sweeps(T, until * 60, book_at)
        return run(build, {K: tape_rows(*prints)})[0]

    @staticmethod
    def before(quotes, cut):
        return {mode: [(q.t0, q.side, q.b, [f for f in q.fills if f[0] < cut - m.T1_GAP_MS]) for q in qs if q.t0 < cut]
                for mode, qs in quotes.items()}

    def test_mutating_later_snapshots_and_prints_leaves_earlier_decisions_unchanged(self):
        base = self.scenario(FAV, [])
        other = self.scenario(([['0.9500', '999.00']], [['0.0100', '1.00']]),
                              [(self.CUT + 60_000, 0.10, 900, 'yes'), (self.CUT + 2 * H, 0.97, 50, 'no')])
        self.assertTrue(base['queue'])
        self.assertEqual(self.before(base, self.CUT), self.before(other, self.CUT))

    def test_truncating_the_recording_leaves_earlier_decisions_unchanged(self):
        full = self.scenario(FAV, [])
        short = self.scenario(FAV, [], until=4)
        self.assertEqual(self.before(full, self.CUT), self.before(short, self.CUT))


class Scoring(unittest.TestCase):
    meta = {K: m.Meta(K, 'KXCPI-26DEC', 'KXCPI', 'Economics', T + 3 * DAY, T + 3 * DAY, 'linear_cent', 0.0)}

    def quote(self, fills, t0=T):
        q = m.Quote(K, 'yes', 9000, t0, t0 + m.LIFE_MS, 0.0, 'queue')
        q.fills, q.filled = fills, sum(c for _, c, _ in fills)
        q.done_at = fills[-1][0] if q.filled >= m.QUOTE else None
        return q

    def test_the_stressed_maker_fee_is_charged_on_a_series_that_charges_makers_nothing(self):
        q = self.quote([(T + H, 10.0, 'at')])
        rows = m.fill_rows([q], self.meta, {K: {'result': 'yes', 'settlement_ts': kb.iso(T + 2 * DAY)}})
        fee = kalshi.maker_fee(0.90, 10, 1.0, 'quadratic_with_maker_fees')
        self.assertGreater(fee, 0)
        self.assertEqual(rows[0]['fee'], fee)
        self.assertAlmostEqual(rows[0]['net'], 1 - 0.90 - fee / 10)
        lost = m.fill_rows([q], self.meta, {K: {'result': 'no', 'settlement_ts': kb.iso(T + 2 * DAY)}})
        self.assertAlmostEqual(lost[0]['net'], -0.90 - fee / 10)
        void = m.fill_rows([q], self.meta, {K: {'result': 'void', 'settlement_ts': kb.iso(T + 2 * DAY)}})
        self.assertAlmostEqual(void[0]['net'], -fee / 10)

    def test_the_fee_rate_never_falls_below_0_0175(self):
        with patch.object(kalshi, 'MAKER_RATE', 0.01):
            self.assertEqual(m.maker_fee(0.90, 10, 0.5), kalshi.ceil_fee(0.0175 * 10 * 0.9 * 0.1))
        with patch.object(kalshi, 'MAKER_RATE', 0.03):
            self.assertEqual(m.maker_fee(0.90, 10, 2.0), kalshi.ceil_fee(0.03 * 2 * 10 * 0.9 * 0.1))

    def test_a_market_object_that_cannot_be_read_stops_the_look(self):
        def get(path, *a, **k):
            raise RuntimeError('HTTP 503')
        with patch.object(kalshi, 'get', get), self.assertRaises(SystemExit):
            m.PublicSources().outcomes([K])

    def test_the_result_date_and_the_as_of_cut_read_settlement_ts(self):
        self.assertEqual(m.outcome({'result': 'yes', 'settlement_ts': '2026-12-20T15:00:00Z',
                                    'close_time': '2026-12-18T15:00:00Z'}), ('yes', m._ms('2026-12-20T15:00:00Z')))
        self.assertEqual(m.outcome({'result': 'yes', 'settlement_ts': '2027-03-22T00:00:00Z'})[0], 'unsettled')
        self.assertEqual(m.outcome({'result': 'yes', 'close_time': '2026-12-18T15:00:00Z'})[0], 'unsettled')
        q = self.quote([(T + H, 10.0, 'at')])
        rows = m.fill_rows([q], self.meta, {K: {'result': 'yes', 'settlement_ts': '2026-12-20T15:00:00Z'}})
        self.assertEqual((rows[0]['date'], rows[0]['result_date']), ('2026-12-14', '2026-12-20'))

    def test_capital_locks_the_resting_quote_then_the_position_to_settlement(self):
        q = self.quote([(T + H, 4.0, 'at'), (T + 2 * H, 6.0, 'through')])
        settle = T + 2 * DAY
        rows = m.fill_rows([q], self.meta, {K: {'result': 'yes', 'settlement_ts': kb.iso(settle)}})
        got = m.capital([q], rows)
        resting = 0.9 * 10 * H + 0.9 * 6 * H
        held = sum((0.9 * r['contracts'] + r['fee']) * (settle - r['ms']) for r in rows)
        self.assertEqual(got['days'], 3)                        # 12-14 .. 12-16
        self.assertAlmostEqual(got['mean_capital'], (resting + held) / (3 * DAY))
        st = m.stats(rows, [q])
        self.assertAlmostEqual(st['roc'], st['pnl'] / got['mean_capital'] * 365 / 3)

    def test_the_clustered_t_is_contract_weighted_cr1(self):
        x, w, g = [0.1, -0.05, 0.2, 0.0], [10, 5, 10, 2], ['a', 'a', 'b', 'c']
        mean = sum(a * b for a, b in zip(x, w)) / sum(w)
        s = {'a': 10 * (0.1 - mean) + 5 * (-0.05 - mean), 'b': 10 * (0.2 - mean), 'c': 2 * (0.0 - mean)}
        se = math.sqrt(3 / 2 * sum(v * v for v in s.values())) / sum(w)
        self.assertAlmostEqual(m.cluster_t(x, w, g), mean / se)
        from lab.research.studies.kalshi_weather import cluster_t
        self.assertAlmostEqual(m.cluster_t(x, [1] * 4, g), cluster_t(x, g))

    def test_the_bars_pass_only_together(self):
        good = {'events': 60, 'dates': 30, 'net_per_contract': 0.01, 'net_cents': 1.0, 't_event': 2.5, 't_date': 2.1,
                't_result_date': 2.2, 'net_without_top_event': 0.005, 'roc': 0.08}
        self.assertEqual(m.bars(good, 0.04), [])
        for key, bad in (('events', 49), ('dates', 19), ('net_per_contract', 0.0), ('t_event', 1.9), ('t_date', None),
                         ('t_result_date', 1.99), ('net_without_top_event', -0.001), ('roc', 0.059)):
            self.assertTrue(m.bars(good | {key: bad}, 0.04), key)
        self.assertTrue(m.bars(good, None))                    # no T-bill series: the RoC bar cannot pass

    def test_coverage_shares_below_their_floors_are_untestable(self):
        ok = {'hour_share': 0.8, 'universe_share': 0.9, 'tape_share': 0.95, 'unsettled_share': 0.10}
        self.assertEqual(m.coverage_bar(ok), [])
        for key, bad in (('hour_share', 0.79), ('universe_share', 0.89), ('tape_share', 0.94),
                         ('unsettled_share', 0.11), ('universe_share', None)):
            self.assertTrue(m.coverage_bar(ok | {key: bad}), key)


class Universe(unittest.TestCase):
    def test_the_sample_is_the_fixed_hash_of_settled_liquid_markets(self):
        listing = [{'ticker': K, 'settlement_ts': kb.iso(T + DAY), 'volume_fp': '600'},
                   {'ticker': K, 'settlement_ts': kb.iso(T + DAY), 'volume_fp': '600'},
                   {'ticker': 'KXCPI-26DEC-T0', 'settlement_ts': kb.iso(T + DAY), 'volume_fp': '600'},
                   {'ticker': K + 'X', 'settlement_ts': kb.iso(T + DAY), 'volume_fp': '10'},
                   {'ticker': 'KXMVE-' + K, 'settlement_ts': kb.iso(T + DAY), 'volume_fp': '600'}]
        got = [x['ticker'] for x in m.universe_sample(listing, T + 30 * DAY)]
        self.assertEqual(got, [K] + (['KXCPI-26DEC-T0'] if m.sampled('KXCPI-26DEC-T0') else []))
        self.assertEqual(m.universe_sample(listing, T), [])    # not settled by the cut

    def test_the_horizon_gap_reads_the_open_public_listing(self):
        now = T
        mk = lambda t, eet, close, vol=0: {'ticker': t, 'event_ticker': t.rsplit('-', 1)[0], 'volume_24h_fp': vol,  # noqa: E731
                                           'expected_expiration_time': kb.iso(eet), 'close_time': kb.iso(close)}
        got = m.horizon_gap([mk('KXCPI-A-1', now + DAY, now + 30 * DAY, 600), mk('KXCPI-A-2', now + DAY, now + DAY),
                             mk('KXCPI-A-3', now + 9 * DAY, now + 30 * DAY), mk('KXMENTION-B-1', now + DAY, now + 30 * DAY)],
                            SERIES, now)
        self.assertEqual(got['Economics'], {'open': 3, 'gap': 1, 'gap_liquid': 1})


class Src:
    """Public sources for the look, synthetic."""

    def __init__(self, tapes, outcomes, listing, cash=0.04):
        self.tapes, self.out, self.lst, self.rate = tapes, outcomes, listing, cash

    def tape(self, k, lo, hi):
        rows = self.tapes.get(k)
        return None if rows is None else [r for r in rows if lo <= r['ms'] < hi]

    def outcomes(self, tickers):
        return {k: self.out[k] for k in tickers if k in self.out}

    def listing(self, series, lo, hi):
        return list(self.lst)

    def cash(self):
        return self.rate, None


class Look(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        fx = Fx(self.dir.name)
        fx.setup(T - H, [K])
        fx.sweeps(T - 30 * MIN, 5 * 60, lambda k, s: FAV)
        fx.flush()
        self.root = Path(self.dir.name)
        prints = [PRIOR] + [(T + h * H + 7 * MIN, 0.90, 70, 'no') for h in range(4)]
        self.src = Src({K: tape_rows(*prints)}, {K: {'result': 'yes', 'settlement_ts': kb.iso(T + 2 * DAY)}},
                       [{'ticker': K, 'event_ticker': 'KXCPI-26DEC', 'series_ticker': 'KXCPI',
                         'settlement_ts': kb.iso(T + 2 * DAY), 'volume_fp': '5000', 'open_time': kb.iso(T - DAY),
                         'close_time': kb.iso(T + 2 * DAY), 'expected_expiration_time': kb.iso(T + 2 * DAY)}])
        self.trials = self.root / 'trials.jsonl'
        patcher = patch.object(m, 'WINDOW', (T, T + 3 * H))   # a three-hour window for the fixture
        patcher.start()
        self.addCleanup(patcher.stop)

    def look(self, previous=None, today=date(2027, 3, 22), **kw):
        return m.look(previous, lambda: m.Recording(self.root), kw.pop('src', self.src), today=today,
                      frozen=kw.pop('frozen', []), trials=self.trials, **kw)

    def test_end_to_end_a_tiny_window_is_scored_and_fails_on_its_event_count(self):
        res = self.look()
        h = res['holdout']
        self.assertEqual(h['untestable'], [])
        self.assertEqual((h['coverage']['hour_share'], h['coverage']['universe_share'], h['coverage']['tape_share']),
                         (1.0, 1.0, 1.0))
        self.assertEqual(h['coverage']['universe']['pairs'], 3)
        sel = h['selected']
        self.assertEqual((sel['events'], sel['fills'], sel['contracts']), (1, 3, 30.0))
        self.assertEqual(res['verdict'], 'no edge')
        self.assertIn('1 events', res['summary']['verdict_reason'])
        self.assertIn('front_of_queue', h['diagnostics'])
        self.assertEqual(len(self.trials.read_text().splitlines()), 1)
        json.dumps(res, default=str)

    def test_coverage_below_the_bar_is_untestable_and_nothing_is_scored(self):
        res = self.look(src=Src({}, {}, self.src.lst))
        self.assertTrue(res['holdout']['untestable'])
        self.assertNotIn('selected', res['holdout'])
        self.assertTrue(res['summary']['verdict_reason'].startswith('FAIL as untestable'))
        self.assertEqual(res['verdict'], 'no edge')

    def test_more_than_a_tenth_unsettled_is_untestable(self):
        res = self.look(src=Src(self.src.tapes, {}, self.src.lst))
        self.assertEqual(res['holdout']['coverage']['unsettled_share'], 1.0)
        self.assertTrue(any('unsettled' in r for r in res['holdout']['untestable']))
        self.assertNotIn('selected', res['holdout'])

    def test_a_look_before_look_after_is_refused_and_a_forced_one_fails(self):
        with self.assertRaises(SystemExit):
            self.look(today=date(2027, 3, 21))
        res = self.look(today=date(2027, 3, 21), force=True)
        self.assertTrue(res['holdout']['early_look'])
        self.assertEqual(res['verdict'], 'no edge')

    def test_a_second_look_is_refused_and_a_forced_one_keeps_the_first_verdict(self):
        first = self.look() | {'verdict': 'edge'}
        with self.assertRaises(SystemExit):
            self.look(previous=first)
        again = self.look(previous=first, force=True)
        self.assertEqual(again['verdict'], 'edge')
        self.assertTrue(again['contaminated'])
        self.assertEqual(len(again['previous_holdouts']), 1)

    def test_unfrozen_code_is_refused(self):
        with self.assertRaises(SystemExit) as e:
            self.look(frozen=['study_commit is not a commit'])
        self.assertIn('not the frozen one', str(e.exception))
        res = self.look(frozen=['study_commit is not a commit'], force=True)
        self.assertEqual(res['verdict'], 'no edge')
        self.assertTrue(res['contaminated'])

    def test_after_must_look_by_the_look_is_a_fail_not_run_and_reads_nothing(self):
        def load():
            raise AssertionError('read')
        res = m.look(None, load, self.src, today=date(2027, 5, 1), frozen=[], trials=self.trials)
        self.assertEqual((res['verdict'], res['holdout']['not_run']), ('no edge', True))
        self.assertFalse(self.trials.exists())

    def test_refusals_come_before_any_file_is_read(self):
        def load():
            raise AssertionError('read')
        with self.assertRaises(SystemExit):
            m.look(None, load, self.src, today=date(2027, 3, 1), frozen=[], trials=self.trials)


class Frozen(unittest.TestCase):
    def test_the_committed_toml_pins_both_commits_in_full(self):
        # the pins of 2026-11-24: #3579's merge commit and #3504's; frozen_check compares against them at the look
        self.assertEqual((m.FIX['study_commit'], m.FIX['recorder_commit']),
                         ('69bfc4465d8a634c3a86d92a2d88f63e1598d8a7', 'db8fad972dc9fd720e8e41dd1776c1f54ef6d3cb'))
        self.assertEqual(len(m.frozen_check('to be filled', 'to be filled')), 2)

    def test_a_filled_commit_compares_this_module_and_the_recorders_frozen_rule(self):
        here = (m.REPO / m.MODULE_PATH).read_text(encoding='utf-8')
        rec = (m.REPO / m.RECORDER_PATH).read_text(encoding='utf-8')
        toml = (m.REPO / m.TOML_PATH).read_text(encoding='utf-8')
        files = {m.MODULE_PATH: here, m.RECORDER_PATH: rec, m.TOML_PATH: toml}
        show = lambda spec: files[spec.split(':', 1)[1]]  # noqa: E731
        before = lambda c: m.WINDOW[0] - DAY  # noqa: E731
        check = lambda when=before: m.frozen_check('a' * 40, 'b' * 40, show, when)  # noqa: E731
        self.assertEqual(check(), [])
        self.assertEqual(len(check(lambda c: m.WINDOW[0])), 2)  # pinned on the day the window opens: too late
        files[m.TOML_PATH] = toml.replace('min_events = 50', 'min_events = 40')
        self.assertEqual(len(check()), 1)
        files[m.TOML_PATH] = toml.replace('study_commit = "to be filled', 'study_commit = "x').replace(
            'recorder_commit = "to be filled', 'recorder_commit = "y')   # the pins themselves may differ
        self.assertEqual(check(), [])
        files[m.TOML_PATH] = toml
        files[m.RECORDER_PATH] = rec.replace('MIN_VOLUME_24H = 100', 'MIN_VOLUME_24H = 50')
        self.assertEqual(len(check()), 1)
        files[m.RECORDER_PATH] = rec.replace('TIMEOUT_S = 20', 'TIMEOUT_S = 30')  # an operating constant
        self.assertEqual(check(), [])
        files[m.MODULE_PATH] = here + '\n'
        self.assertEqual(len(check()), 1)

    def test_the_look_needs_its_research_review_before_anything_is_read(self):
        with patch.dict(os.environ, {'HOLDOUT_REVIEW': ''}), patch.object(m, 'Recording', side_effect=AssertionError):
            with self.assertRaises(SystemExit) as e:
                m.main(['--look'])
        self.assertIn('HOLDOUT_REVIEW', str(e.exception))

    def test_frozen_b_refuses_window_days_before_reading(self):
        with patch.object(m, 'Recording', side_effect=AssertionError):
            with self.assertRaises(SystemExit):
                m.main(['--feasibility', '--from', '2026-12-01', '--to', '2026-12-20'])


if __name__ == '__main__':
    unittest.main()
