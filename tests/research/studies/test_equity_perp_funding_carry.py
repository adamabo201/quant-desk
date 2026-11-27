"""equity-perp-funding-carry (#2945, built in #3647): the calendar and the marks, the funding signal and its coverage,
the pair's P&L (stressed funding on the notional at the print, costs, the margin close, splits, missing prices, the
window-end close), look-ahead (later data never changes an earlier decision or return), the annualisation and the
T-bill series, the DSR family, every refusal of develop and the look, the counts-only status, the OKX pull and the
frozen check. Synthetic prints, candles and minutes only: no recorded funding or price, no network."""
import ast
import json
import math
import os
import random
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.research.studies import equity_perp_funding_carry as m

H, DAY, MIN, C4 = m.HOUR_MS, m.DAY_MS, m.MIN_MS, m.CANDLE_MS
RICH = 3e-5                                   # an hourly print: x 24 x 365 = 26% a year, above both entry rates
N = 1 / 4 / 1.5                               # one active name: 1/max(1, 4) of capital over 1.5 notional a leg
WEEK = [date(2025, 10, 20) + timedelta(days=i) for i in range(5)]   # Mon-Fri, all decision days


def fx(names=('NVDA',), start='2025-10-01', end='2025-11-30', rate=lambda n, t: RICH, perp=lambda n, t: 100.0,
       stock=lambda n, t: 50.0, splits=None, tbill=0.04, skip_hours=()):
    """Hourly prints (stamped 50 ms after the hour, as Hyperliquid does), 4h candle opens and a stock bar at minute
    59 of every hour, for every name over [start, end]; a flat T-bill yield."""
    lo, hi = m._ms(start), m._ms(end) + DAY
    funding = {n: [(t + 50, rate(n, t)) for t in range(lo, hi, H) if t not in skip_hours] for n in names}
    candles = {n: {t: perp(n, t) for t in range(lo, hi, C4)} for n in names}
    minutes = {n: m.Minutes.of({t + 59 * MIN: stock(n, t + 59 * MIN) for t in range(lo, hi, H)}) for n in names}
    tb = pd.Series(tbill, index=pd.date_range('2025-09-01', '2027-12-31', freq='D'))
    return m.Data(funding, candles, minutes, splits or {}, tb)


def at(d: date, hour: int) -> int:
    return m._ms(d) + hour * H


class Calendar(unittest.TestCase):
    def test_decision_days_skip_weekends_holidays_and_early_closes(self):
        days = m.decision_days('2025-11-24', '2025-12-01')
        self.assertEqual([d.isoformat() for d in days], ['2025-11-24', '2025-11-25', '2025-11-26', '2025-12-01'])
        self.assertEqual(m.previous_mark(date(2025, 12, 1)), at(date(2025, 11, 26), 20))  # Thu holiday, Fri early

    def test_the_stock_mark_is_the_1959_bar_else_an_earlier_one_never_a_later_one(self):  # P9
        d, mark = date(2025, 10, 20), at(date(2025, 10, 20), 20)
        mins = m.Minutes.of({mark - MIN: 10.0, mark - 3 * MIN: 9.0, mark: 11.0})
        self.assertEqual(mins.at_mark(mark), 10.0)
        mins = m.Minutes.of({mark - 3 * MIN: 9.0, mark: 11.0, mark + MIN: 12.0})
        self.assertEqual(mins.at_mark(mark), 9.0)
        mins = m.Minutes.of({mark - 6 * MIN: 9.0, mark: 11.0})
        self.assertIsNone(mins.at_mark(mark))
        self.assertEqual(mins.next_close(mark), 11.0)
        self.assertEqual(m.Minutes.of({at(d, 8) + 30 * MIN: 7.0}).next_close(at(d, 4)), 7.0)

    def test_the_perp_price_at_a_print_is_the_latest_4h_open(self):  # P8
        candles = {at(WEEK[0], 20): 100.0, at(WEEK[1], 0): 110.0}
        self.assertEqual(m.perp_at(candles, at(WEEK[0], 23)), 100.0)
        self.assertEqual(m.perp_at(candles, at(WEEK[1], 0)), 110.0)
        self.assertEqual(m.perp_at(candles, at(WEEK[1], 9)), 110.0)   # the 04:00 and 08:00 candles are missing


class Funding(unittest.TestCase):
    def test_a_print_belongs_to_the_day_of_the_hour_it_pays_for(self):  # ruling P3 (changed by the review)
        self.assertEqual(m.paid_day(m._ms('2025-10-20') + 50), date(2025, 10, 19))
        self.assertEqual(m.paid_day(m._ms('2025-10-20') + H + 50), date(2025, 10, 20))

    def test_the_signal_reads_the_hours_paying_for_d_minus_l_to_d_minus_1_only(self):  # ruling P3
        stamps = list(range(m._ms('2025-10-01'), m._ms('2025-10-20') + 1, H))     # through the 10-20 00:00 print
        prints = [(t + 50, RICH) for t in stamps]
        self.assertAlmostEqual(m.Signal(prints).apr(WEEK[0], 3), RICH * 24 * 365)
        later = prints + [(t + 50, -1.0) for t in range(m._ms('2025-10-20') + H, m._ms('2025-10-25'), H)]
        self.assertAlmostEqual(m.Signal(later).apr(WEEK[0], 3), RICH * 24 * 365)   # day D's own hours never count
        last = prints[:-1] + [(stamps[-1] + 50, -1.0)]                             # 10-20 00:00 pays for 10-19
        self.assertAlmostEqual(m.Signal(last).apr(WEEK[0], 3), (71 * RICH - 1) / 72 * 24 * 365)
        first = [(t, -1.0 if t == m._ms('2025-10-17') + 50 else r) for t, r in prints]   # 10-17 00:00 pays 10-16
        self.assertAlmostEqual(m.Signal(first).apr(WEEK[0], 3), RICH * 24 * 365)

    def test_the_signal_needs_half_of_the_lookback_hours(self):  # ruling P3, as funding_carry's min_periods
        full = [(t + 50, RICH) for t in range(m._ms('2025-10-01'), m._ms('2025-10-17') + 1, H)]
        window = [(t + 50, RICH) for t in range(m._ms('2025-10-17') + H, m._ms('2025-10-20') + 1, H)]
        self.assertAlmostEqual(m.Signal(full + window[:36]).apr(WEEK[0], 3), RICH * 24 * 365)
        self.assertIsNone(m.Signal(full + window[:35]).apr(WEEK[0], 3))

    def test_missing_hours_are_skipped_and_the_name_waits_for_a_complete_day(self):  # P3, P4
        lo = m._ms('2025-10-16')
        gaps = {lo + 4 * H, lo + 2 * DAY + 5 * H, lo + 2 * DAY + 6 * H}   # 10-16 pays 23 hours, 10-18 pays 22
        prints = [(m._ms('2025-10-15') + 5 * H, 1e-5)] + [(t, 2e-5) for t in range(lo + H, m._ms('2025-10-20') + 1, H)
                                                          if t not in gaps]
        s = m.Signal(prints)
        self.assertEqual(s.first, date(2025, 10, 17).toordinal())
        self.assertIsNone(s.apr(WEEK[0], 7))                  # its lookback starts before the first complete day
        self.assertAlmostEqual(s.apr(WEEK[0], 3), 2e-5 * 24 * 365)
        self.assertIsNone(m.Signal([]).apr(WEEK[0], 3))

    def test_coverage_counts_and_drops_over_five_percent(self):
        lo = m._ms('2025-11-01')
        full = [(t, 1e-5) for t in range(lo, m._ms('2025-11-13') + DAY, H)]
        c = m.coverage(full, '2025-10-14', '2025-11-13')
        self.assertEqual((c['prints'], c['base_hours'], c['missing_hours'], c['drop']), (312, 312, 0, False))
        holes = [p for i, p in enumerate(full) if i % 10]   # 10% missing
        self.assertTrue(m.coverage(holes, '2025-10-14', '2025-11-13')['drop'])
        self.assertTrue(m.coverage([], '2025-10-14', '2025-11-13')['drop'])
        self.assertNotIn('rate', json.dumps(c))

    def test_funding_is_stressed_per_side(self):
        self.assertAlmostEqual(m.funding_paid(1e-4), -0.5e-4)   # longs pay: the short receives half
        self.assertAlmostEqual(m.funding_paid(-1e-4), 1.5e-4)   # shorts pay: half again


class Rule(unittest.TestCase):
    def test_one_pair_earns_half_its_funding_less_costs_and_closes_at_the_end(self):
        sim = m.simulate(fx(), 3, 0.10, WEEK, ('NVDA',))
        rows = sim['rows']
        self.assertEqual([r['active'] for r in rows], [('NVDA',)] * 4 + [()])
        self.assertAlmostEqual(rows[0]['ret'], -N * (m.STOCK_COST + m.PERP_COST))
        self.assertAlmostEqual(rows[1]['funding'] * (1 + rows[0]['ret']), 24 * 0.5 * RICH * N)
        self.assertAlmostEqual(rows[1]['cost'], 0.0)              # nothing changed: no re-size
        self.assertAlmostEqual(rows[4]['cost'] * (1 + sum(r['ret'] for r in rows[:4])),
                               N * (m.STOCK_COST + m.PERP_COST), places=6)
        self.assertEqual([r['held'] for r in rows], [0, 1, 1, 1, 1])
        self.assertEqual((sim['counts']['entries'], sim['counts']['exits']), (1, 1))

    def test_funding_is_charged_on_the_notional_at_the_print(self):  # P8
        jump = at(WEEK[1], 0)
        sim = m.simulate(fx(perp=lambda n, t: 100.0 if t < jump else 110.0), 3, 0.10, WEEK[:3], ('NVDA',))
        cap0 = 1 + sim['rows'][0]['ret']
        want = 0.5 * RICH * N / 100 * (3 * 100 + 21 * 110)   # Mon 21-23 at 100, Tue 00-20 at 110
        self.assertAlmostEqual(sim['rows'][1]['funding'] * cap0, want)
        self.assertAlmostEqual(sim['rows'][1]['basis'] * cap0, -N / 100 * 10)

    def test_a_rate_under_entry_does_not_enter_and_under_exit_exits(self):
        lo = m._ms('2025-10-21')
        rate = lambda n, t: 2e-5 if t < lo else 1e-6           # noqa: E731 - 17.5% a year, then 0.9%
        sim = m.simulate(fx(rate=rate), 3, 0.20, WEEK, ('NVDA',))
        self.assertEqual(sim['counts']['entries'], 0)
        sim = m.simulate(fx(rate=rate), 1, 0.10, WEEK, ('NVDA',))
        self.assertEqual([r['active'] for r in sim['rows']], [('NVDA',), ('NVDA',), (), (), ()])

    def test_the_book_splits_capital_by_max_of_active_names_and_four(self):  # P5
        names = ('NVDA', 'TSLA', 'AMD', 'MU', 'ORCL')
        late = m._ms('2025-10-21')
        rate = lambda n, t: RICH if n != 'ORCL' or t >= late else 0.0   # noqa: E731 - ORCL turns rich a day later
        sim = m.simulate(fx(names, rate=rate), 1, 0.10, WEEK, names)
        rows = sim['rows']
        self.assertEqual(len(rows[0]['active']), 4)
        self.assertAlmostEqual(rows[0]['ret'], -4 * N * (m.STOCK_COST + m.PERP_COST))
        self.assertEqual(len(rows[2]['active']), 5)
        self.assertEqual(sim['counts']['resizes'], 4)         # the four held pairs re-sized from 1/4 to 1/5

    def test_the_margin_check_closes_the_pair_at_the_4h_mark_with_the_penalty(self):  # P7
        trigger = at(WEEK[2], 4)
        sim = m.simulate(fx(perp=lambda n, t: 100.0 if t < trigger else 145.0), 3, 0.10, WEEK, ('NVDA',))
        rows = sim['rows']
        self.assertEqual(sim['counts']['margin_closes'], 1)
        self.assertEqual(rows[2]['active'], ())                 # not re-entered at the same mark
        self.assertEqual(rows[3]['active'], ('NVDA',))          # re-entered at the next, its entry price now 145
        cap = (1 + rows[0]['ret']) * (1 + rows[1]['ret'])
        self.assertAlmostEqual(rows[2]['penalty'] * cap, m.MARGIN_PENALTY * N / 100 * 145, places=9)
        self.assertAlmostEqual(rows[2]['basis'] * cap, -N / 100 * 45, places=9)
        # Tue 21:00 to Wed 03:00 on 100, the 04:00 print on the trigger candle's 145; none after the close
        self.assertAlmostEqual(rows[2]['funding'] * cap, 0.5 * RICH * N / 100 * (7 * 100 + 145), places=12)

    def test_a_split_flattens_the_pair_across_its_ex_date(self):  # P10
        sim = m.simulate(fx(splits={'NVDA': {WEEK[2]}}), 3, 0.10, WEEK, ('NVDA',))
        self.assertEqual([r['active'] for r in sim['rows']], [('NVDA',), (), ('NVDA',), ('NVDA',), ()])
        self.assertEqual(sim['counts']['split_flats'], 1)

    def test_a_missing_mark_carries_a_held_pair_and_blocks_an_entry(self):  # P9
        gone = {at(WEEK[0], 19) + 59 * MIN, at(WEEK[2], 19) + 59 * MIN}
        d = fx()
        mins = d.stock['NVDA']
        keep = [i for i, t in enumerate(mins.t) if int(t) not in gone]
        d.stock['NVDA'] = m.Minutes(mins.t[keep], mins.c[keep])
        sim = m.simulate(d, 3, 0.10, WEEK, ('NVDA',))
        self.assertEqual([r['active'] for r in sim['rows']], [(), ('NVDA',), ('NVDA',), ('NVDA',), ()])
        self.assertEqual(sim['counts']['missing_marks']['NVDA'], 2)
        self.assertEqual(sim['counts']['carried_unpriced'], 1)

    def test_a_held_pair_unpriced_at_the_last_mark_is_closed_at_its_last_prices(self):  # A6
        gone = at(WEEK[4], 19) + 59 * MIN
        d = fx()
        mins = d.stock['NVDA']
        keep = [i for i, t in enumerate(mins.t) if int(t) != gone]
        d.stock['NVDA'] = m.Minutes(mins.t[keep], mins.c[keep])
        sim = m.simulate(d, 3, 0.10, WEEK, ('NVDA',))
        self.assertEqual(sim['rows'][-1]['active'], ())
        self.assertEqual((sim['counts']['closed_unpriced_at_end'], sim['counts']['exits']), (1, 1))
        cap = math.prod(1 + r['ret'] for r in sim['rows'][:4])
        self.assertAlmostEqual(sim['rows'][-1]['cost'] * cap, N * (m.STOCK_COST + m.PERP_COST), places=6)

    def test_later_data_never_changes_a_decision(self):
        rng = random.Random(7)
        names = ('NVDA', 'TSLA', 'AMD')
        regime = {n: [rng.choice([-1e-5, 1e-6, 2e-5, 4e-5]) for _ in range(80)] for n in names}
        walk = {n: [100.0] for n in names}
        for n in names:
            for _ in range(80 * 6):
                walk[n].append(walk[n][-1] * math.exp(rng.gauss(0, 0.02)))
        lo = m._ms('2025-10-01')
        rate = lambda n, t: regime[n][(t - lo) // DAY] + rng.gauss(0, 5e-6)      # noqa: E731
        perp = lambda n, t: walk[n][(t - lo) // C4]                               # noqa: E731
        stock = lambda n, t: walk[n][(t - lo) // C4] / 2 * (1 + 0.001 * math.sin(t))   # noqa: E731
        d = fx(names, rate=rate, perp=perp, stock=stock)
        days = m.decision_days('2025-10-14', '2025-11-21')
        full = m.simulate(d, 3, 0.10, days, names, close_at_end=False)
        self.assertGreater(full['counts']['entries'], 3)
        self.assertGreater(full['counts']['exits'], 1)
        for k in (0, 5, 11, 17, len(days) - 2):
            cut = m.mark_of(days[k])
            part = m.Data({n: [(t, r) for t, r in v if t <= cut] for n, v in d.funding.items()},
                          {n: {t: p for t, p in v.items() if t <= cut} for n, v in d.perp.items()},
                          {n: m.Minutes(v.t[v.t < cut], v.c[v.t < cut]) for n, v in d.stock.items()}, {}, d.tbill)
            got = m.simulate(part, 3, 0.10, days[:k + 1], names, close_at_end=False)
            self.assertEqual([r['active'] for r in got['rows']], [r['active'] for r in full['rows'][:k + 1]])
            for a, b in zip(got['rows'], full['rows'][:k + 1]):     # the units each mark sized, to the last
                self.assertEqual(a['units'].keys(), b['units'].keys())
                for n in a['units']:
                    for u, v in zip(a['units'][n], b['units'][n]):
                        self.assertAlmostEqual(u, v, places=12)
            for a, b in zip(got['rows'][:k], full['rows'][:k]):     # the mark's own hour's print comes 50 ms later
                self.assertAlmostEqual(a['ret'], b['ret'], places=12)


class Stats(unittest.TestCase):
    def test_the_t_bill_bar_reads_the_lower_annualisation_over_calendar_days(self):  # P12
        r = pd.Series([0.10, -0.05])
        got = m.annual(r, 365)
        self.assertAlmostEqual(got['ann_mean'], 0.05)
        self.assertAlmostEqual(got['ann_compounded'], 1.10 * 0.95 - 1)
        self.assertEqual(got['ann_return'], min(got['ann_mean'], got['ann_compounded']))
        self.assertIsNone(m.annual(pd.Series([], dtype=float), 0)['ann_return'])

    def test_the_t_bill_accrues_by_calendar_days_from_the_previous_mark(self):  # P12
        sim = m.simulate(fx(tbill=0.0365), 3, 0.10, WEEK, ('NVDA',))
        rf = m.rf_series(sim['rows'], fx(tbill=0.0365).tbill)
        self.assertAlmostEqual(rf.iloc[0], 0.0365 * 3 / 365)   # Fri 20:00 to Mon 20:00
        self.assertAlmostEqual(rf.iloc[1], 0.0365 / 365)

    def test_stats_report_the_bars_inputs_and_the_funding_share(self):  # P14, P15
        d = fx(rate=lambda n, t: 10 * RICH)
        s = m.stats(m.simulate(d, 3, 0.10, WEEK, ('NVDA',)), d.tbill, ('2025-10-20', '2025-10-24'))
        self.assertEqual((s['sessions'], s['active_sessions']), (5, 4))
        self.assertAlmostEqual(s['cash_rate'], 0.04)
        self.assertGreater(s['net_sum'], 0)
        self.assertAlmostEqual(s['funding_share'], s['funding_sum'] / s['net_sum'])
        self.assertGreater(s['funding_share'], 1)              # costs ate part of the funding
        bad = m.stats(m.simulate(d, 3, 0.10, WEEK[:2], ('NVDA',)), d.tbill, ('2025-10-20', '2025-10-21'))
        self.assertIsNone(bad['funding_share'])                # net <= 0: the share bar fails
        self.assertTrue(any('funding share' in x for x in m.holdout_reasons(bad)))

    def test_no_t_bill_no_score(self):
        d = fx()
        d.tbill = d.tbill.loc['2026-01-01':]
        with self.assertRaises(SystemExit):
            m.stats(m.simulate(d, 3, 0.10, WEEK, ('NVDA',)), d.tbill, ('2025-10-20', '2025-10-24'))

    def test_the_family_sharpe_falls_back_to_sharpe_over_root_365(self):  # P16
        rows = [{'sr_per_period': 0.1}, {'sharpe': math.sqrt(365) * 0.2}, {'sr_per_period': None, 'sharpe': 0.0}]
        self.assertEqual([round(x, 9) for x in m.family_srs(rows)], [0.1, 0.2, 0.0])
        with self.assertRaises(SystemExit):
            m.family_srs([{'experiment': 'x'}])

    def test_the_bars_name_every_miss(self):
        s = {'excess_over_cash': 0.01, 't_stat': 1.0, 'active_sessions': 10, 'max_dd': -0.2, 'funding_share': 0.4,
             'net_sum': 0.1}
        self.assertEqual(len(m.develop_reasons(s, 0.5)), 4)
        self.assertEqual(len(m.holdout_reasons(s)), 5)
        ok = {'excess_over_cash': 0.03, 't_stat': 2.5, 'active_sessions': 200, 'max_dd': -0.05, 'funding_share': 0.8,
              'net_sum': 0.1}
        self.assertEqual(m.develop_reasons(ok, 0.95), [])
        self.assertEqual(m.holdout_reasons(ok), [])


class Runs(unittest.TestCase):
    NAMES = ('NVDA', 'TSLA', 'AMD')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.trials = Path(self.tmp.name) / 'trials.jsonl'
        holes = {t for t in range(m._ms('2025-10-01'), m._ms('2025-11-30'), H) if t % (8 * H) == 0}
        self.data = fx(self.NAMES)
        self.data.funding['AMD'] = [p for p in self.data.funding['AMD'] if p[0] - 50 not in holes]   # 12.5% missing
        self.data.files = []
        for p in (patch.object(m, 'NAMES', self.NAMES), patch.object(m, 'DEV', ('2025-10-20', '2025-11-07')),
                  patch.object(m, 'HOLDOUT', ('2025-11-10', '2025-11-21'))):
            p.start()
            self.addCleanup(p.stop)

    def loader(self):
        return self.data

    def develop(self, **kw):
        with patch.object(m, 'OPEN_POINTS', ()):
            return m.develop({}, self.loader, now_ms=m._ms('2026-01-15'), trials=self.trials,
                             family=lambda: [0.01, 0.02, -0.01], frozen=[], **kw)

    def test_open_points_refuse_develop_and_look_before_anything_is_read(self):
        loader = lambda: self.fail('read')   # noqa: E731
        with patch.object(m, 'OPEN_POINTS', ('an open point',)):
            with self.assertRaises(SystemExit) as e:
                m.develop({}, loader, now_ms=m._ms('2026-01-15'), trials=self.trials, frozen=[])
            self.assertIn('pre-registration points are open', str(e.exception))
            state = {'dev': {'selected': 'L3_in0.1', 'cleared': True}}
            with self.assertRaises(SystemExit) as e:
                m.look(state, loader, today=date(2027, 12, 1), force=True, frozen=[])
            self.assertIn('pre-registration points are open', str(e.exception))
        self.assertFalse(self.trials.exists())

    def test_study_commit_is_pinned_so_no_point_is_open(self):  # the review of #3651 ruled P1-P17; pinned 2026-11-25
        self.assertEqual(m.OPEN_POINTS, ())
        self.assertEqual(m.FIX['study_commit'], '17587a16ab04358a76867138e906e82f3c0a8b7f')

    def test_the_pins_are_frozen_against_this_checkout(self):
        if m._git_show(f"{m.FIX['study_commit']}:{m.MODULE_PATH}") is None:
            self.skipTest('no git history here: the pins are compared where develop and the look run')
        self.assertEqual(m.frozen_check(int(time.time() * 1000)), [])

    def test_develop_drops_thin_names_appends_four_trials_and_misses_on_too_few_sessions(self):
        res = self.develop()
        dev = res['dev']
        self.assertEqual(dev['dropped'], ['AMD'])
        self.assertEqual(dev['names'], ['NVDA', 'TSLA'])
        rows = [json.loads(x) for x in self.trials.read_text().splitlines()]
        self.assertEqual({(r['config']['lookback_days'], r['config']['entry_apr']) for r in rows}, set(m.GRID))
        self.assertTrue(all(r['kind'] == 'alpha_study' and r['sr_basis'] == 'over_tbills' for r in rows))
        best = max(dev['configs'].values(), key=lambda c: c['t_stat'])['t_stat']
        self.assertEqual(dev['configs'][dev['selected']]['t_stat'], best)
        self.assertEqual(dev['dsr_trials'], 3)
        self.assertTrue(any('active sessions' in x for x in dev['reasons']))
        self.assertFalse(dev['cleared'])
        self.assertEqual(res['verdict'], 'no edge')
        self.assertIsNone(res['holdout'])
        self.assertEqual(len(dev['disclosures']), 2)                          # A7, A8
        self.assertTrue(dev['disclosures'][0].startswith('A7'))

    def test_develop_refuses_after_a_look_a_second_time_and_on_unfrozen_code(self):
        with patch.object(m, 'OPEN_POINTS', ()):
            with self.assertRaises(SystemExit) as e:                          # A1: develop runs once
                m.develop(self.develop(), self.fail, now_ms=0, trials=self.trials, frozen=[])
            self.assertIn('already ran', str(e.exception))
            self.assertEqual(len(self.trials.read_text().splitlines()), 4)
            with self.assertRaises(SystemExit):
                m.develop({'holdout': {'at': 'x'}}, self.fail, now_ms=0, trials=self.trials, frozen=[])
            with self.assertRaises(SystemExit) as e:
                m.develop({}, self.fail, now_ms=0, trials=self.trials, frozen=['differs'])
        self.assertIn('frozen', str(e.exception))

    def cleared(self):
        res = self.develop()
        res['dev']['cleared'], res['dev']['reasons'] = True, []
        res.pop('verdict')
        return res

    def look(self, state, today=date(2027, 11, 15), force=False, frozen=()):
        with patch.object(m, 'OPEN_POINTS', ()):
            return m.look(state, self.loader, today=today, force=force, frozen=list(frozen))

    def test_every_refusal_that_force_never_lifts(self):
        with patch.object(m, 'OPEN_POINTS', ()):
            for state, word in (({}, 'develop first'), (self.develop(), 'verdict'),
                                ({'dev': {'selected': 'x', 'cleared': False, 'reasons': ['t']}}, 'develop bar')):
                with self.subTest(word), self.assertRaises(SystemExit) as e:
                    m.look(state, self.fail, today=date(2027, 12, 1), force=True, frozen=[])
                self.assertIn(word, str(e.exception))

    def test_a_look_on_time_scores_the_holdout_bar(self):
        res = self.look(self.cleared())
        hold = res['holdout']
        self.assertFalse(hold['early_look'])
        self.assertEqual(res['verdict'], 'no edge')             # 10 sessions: under 126
        self.assertTrue(any('active sessions' in x for x in hold['reasons']))
        self.assertEqual(hold['selected']['start'], '2025-11-10')
        self.assertIn('summary_line', hold['selected'])
        self.assertIn('manifest', hold)
        self.assertEqual([x[:2] for x in hold['disclosures']], ['A7', 'A8'])
        self.assertFalse(res['contaminated'])

    def test_an_early_look_is_refused_and_a_forced_one_fails(self):
        state = self.cleared()
        with self.assertRaises(SystemExit):
            self.look(state, today=date(2027, 11, 14))
        with patch.object(m, 'holdout_reasons', return_value=[]):
            res = self.look(state, today=date(2027, 11, 14), force=True)
        self.assertTrue(res['holdout']['early_look'])
        self.assertEqual(res['verdict'], 'no edge')
        self.assertIn('early look', res['summary']['verdict_reason'])

    def test_unfrozen_code_is_refused_and_a_forced_look_fails(self):
        state = self.cleared()
        with self.assertRaises(SystemExit):
            self.look(state, frozen=['module differs'])
        with patch.object(m, 'holdout_reasons', return_value=[]):
            res = self.look(state, force=True, frozen=['module differs'])
        self.assertEqual(res['verdict'], 'no edge')
        self.assertTrue(res['contaminated'])

    def test_a_second_look_is_refused_and_a_forced_one_keeps_the_first_verdict(self):
        with patch.object(m, 'holdout_reasons', return_value=[]):
            first = self.look(self.cleared())
        self.assertEqual(first['verdict'], 'edge')
        with self.assertRaises(SystemExit):
            self.look(first)
        again = self.look(first, force=True)
        self.assertEqual(again['verdict'], 'edge')
        self.assertEqual(len(again['previous_holdouts']), 1)
        self.assertTrue(again['contaminated'])

    def test_the_look_needs_its_research_review_before_anything_is_read(self):
        with patch.dict(os.environ, {'HOLDOUT_REVIEW': ''}), patch.object(m, 'Sources', side_effect=AssertionError):
            with self.assertRaises(SystemExit) as e:
                m.main(['--look'])
        self.assertIn('HOLDOUT_REVIEW', str(e.exception))

    def test_a_window_still_open_is_never_read(self):
        with self.assertRaises(SystemExit):
            m.Sources('holdout', '2026-11-16', '2027-11-12', m._ms('2027-11-12'))

    def sources(self):
        p = patch.object(m, 'CACHE', Path(self.tmp.name) / 'cache')
        p.start()
        self.addCleanup(p.stop)
        return m.Sources('dev', '2025-10-20', '2025-11-07', m._ms('2026-01-15'))

    def test_a_truncated_funding_fetch_is_refused_and_never_cached(self):  # A3
        src = self.sources()
        short = lambda c, lo, hi: [(t + 50, 1e-5) for t in range(lo, hi - 3 * H, H)]   # noqa: E731
        with self.assertRaises(SystemExit) as e:
            src.funding('NVDA', short)
        self.assertIn('truncated', str(e.exception))
        self.assertFalse((src.dir / 'hl-funding-NVDA.json').exists())
        whole = lambda c, lo, hi: [(t + 50, 1e-5) for t in range(lo, hi, H)]   # noqa: E731
        self.assertEqual(len(src.funding('NVDA', whole)), (src.hi - src.lo) // H)
        self.assertEqual(len(src.funding('NVDA', short)), (src.hi - src.lo) // H)   # cached once, never refetched

    def test_truncated_candles_are_refused_and_never_cached(self):  # A3
        src = self.sources()
        candles = lambda end: lambda url, body: [{'t': t, 'o': '100'} for t in range(src.lo, end, C4)]  # noqa: E731
        with self.assertRaises(SystemExit):
            src.perp('NVDA', candles(src.hi - 2 * C4))
        self.assertFalse((src.dir / 'hl-4h-NVDA.json').exists())
        self.assertEqual(len(src.perp('NVDA', candles(src.hi + C4))), (src.hi - src.lo) // C4)

    def test_the_okx_archive_read_is_in_the_manifest(self):  # A5
        src = self.sources()
        arch = Path(self.tmp.name) / 'okx.json'
        arch.write_text(json.dumps({'NVDA': {'1': 1e-4}}))
        empty = m.Minutes.of({})
        with patch.object(m.Sources, 'funding', return_value=[]), patch.object(m.Sources, 'perp', return_value={}), \
                patch.object(m.Sources, 'stock', return_value=empty), patch.object(m.Sources, 'splits', return_value=set()), \
                patch.object(m.cash_hurdle, 'tbill', return_value=pd.Series(dtype=float)):
            d = src.load(('NVDA',), arch)
        self.assertEqual(d.okx, {'NVDA': {'1': 1e-4}})
        self.assertIn(str(arch), m.manifest(d.files)['files'])

    def test_the_manifest_hashes_every_file_read(self):
        a, b = Path(self.tmp.name) / 'a.json', Path(self.tmp.name) / 'b.json'
        a.write_text('1')
        b.write_text('2')
        one = m.manifest([a, b, a])
        self.assertEqual(len(one['files']), 2)
        b.write_text('3')
        self.assertNotEqual(m.manifest([a, b])['sha256'], one['sha256'])


class Status(unittest.TestCase):
    def test_status_counts_only(self):
        d = fx(('NVDA', 'TSLA'), start='2025-10-01', end='2026-12-31')
        calls = []

        def funding(n, lo, hi):
            calls.append(n)
            return [p for p in d.funding[n] if lo <= p[0] < hi]
        with patch.object(m, 'NAMES', ('NVDA', 'TSLA')), patch.object(m, 'Sources', side_effect=AssertionError), \
                patch.object(m, 'read_okx', return_value={}):
            res = m.status(m._ms('2026-11-25'), funding)
        self.assertEqual(calls, ['NVDA', 'TSLA'])
        self.assertEqual(res['names']['NVDA']['dev']['missing_hours'], 0)
        self.assertEqual(res['names']['NVDA']['forward']['missing_hours'], 0)
        self.assertEqual(res['dropped_at_develop'], [])
        text = json.dumps(res)
        for word in ('apr', 'rate', 'return', 'pnl', 'price', 'sharpe', 'net', 'funding_sum'):
            self.assertNotIn(f'"{word}', text)


class Okx(unittest.TestCase):
    def test_the_pull_merges_counts_and_flags_a_lost_span(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, now = Path(tmp) / 'okx.json', m._ms('2026-12-15')
            first = lambda n, lo, hi: [(now - 2 * DAY, 1e-4), (now - DAY, 2e-4)]   # noqa: E731
            ok = lambda: {'SPY-USDT-SWAP', 'QQQ-USDT-SWAP', 'NVDA-USDT-SWAP'}   # noqa: E731
            starts = []
            seen = lambda n, lo, hi: starts.append(lo) or first(n, lo, hi)       # noqa: E731
            with patch.object(m, 'NAMES', ('NVDA',)):
                made = m.pull_okx(now, seen, path, ok)
                self.assertEqual((made['NVDA']['new'], made['NVDA']['listed']), (2, True))
                again = m.pull_okx(now, seen, path, ok)
                self.assertEqual(starts, [m._ms(m.DEV[0]), now - m.OKX_HISTORY_DAYS * DAY])   # P17: dev start first
                self.assertEqual((again['NVDA']['new'], again['NVDA']['archived']), (0, 2))
                later = now + 120 * DAY
                gap = m.pull_okx(later, lambda n, lo, hi: [(later - DAY, 3e-4)], path, ok)
                self.assertTrue(gap['NVDA']['span_lost_before_this_pull'])
                broken = m.pull_okx(later, lambda n, lo, hi: (_ for _ in ()).throw(ValueError('51001')), path, ok)
            self.assertIn('51001', broken['NVDA']['error'])
            self.assertEqual(len(json.loads(path.read_text())['NVDA']), 3)
            self.assertNotIn('e-04', json.dumps(gap))

    def test_an_unknown_spy_or_qqq_inst_id_refuses_the_pull_before_any_funding(self):  # P17
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'okx.json'
            with self.assertRaises(SystemExit) as e:
                m.pull_okx(m._ms('2026-12-15'), lambda *a: self.fail('read'), path, lambda: {'SPY-USDT-SWAP'})
            self.assertIn('QQQ-USDT-SWAP', str(e.exception))
            self.assertFalse(path.exists())

    def test_the_okx_comparison_reads_the_overlap(self):
        hl = [(m._ms('2026-12-01') + i * H, 1e-5) for i in range(24 * 10)]
        okx = {m._ms('2026-12-05') + i * 8 * H: 8e-5 for i in range(3 * 10)}
        got = m.okx_compare(hl, okx)
        self.assertGreater(got['overlap_days'], 5)
        self.assertAlmostEqual(got['hl_apr'], got['okx_apr'], delta=0.01)


class Frozen(unittest.TestCase):
    def setUp(self):
        self.files = {p: (m.REPO / p).read_text(encoding='utf-8') for p in (m.MODULE_PATH, m.TOML_PATH, *m.READER)}
        self.show = lambda spec: self.files[spec.split(':', 1)[1]]

    def check(self, when=lambda c: 0):
        return m.frozen_check(m._ms('2026-12-01'), 'a' * 40, 'b' * 40, self.show, when)

    def test_a_filled_commit_compares_the_module_the_fixed_values_and_the_readers(self):  # P2
        self.assertEqual(self.check(), [])
        self.assertEqual(len(self.check(lambda c: m._ms('2026-12-01'))), 2)
        toml = self.files[m.TOML_PATH]
        self.files[m.TOML_PATH] = toml.replace('exit_apr = 0.05', 'exit_apr = 0.04')
        self.assertEqual(len(self.check()), 1)
        self.files[m.TOML_PATH] = toml.replace('study_commit = "17587a16ab04358a76867138e906e82f3c0a8b7f"', 'study_commit = "x"')
        self.assertEqual(self.check(), [])                     # only the study pin may differ
        for a, b in (('lookback_days = [3, 7]', 'lookback_days = [3, 5]'),          # A2: the whole toml
                     ('holdout = ["2026-11-16", "2027-11-12"]', 'holdout = ["2026-11-16", "2027-11-19"]'),
                     ('dev = ["2025-10-14"', 'dev = ["2025-10-15"'), ('"CRWV"]', '"CRWV", "IBM"]'),
                     ('recorder_commit = "5a73f711', 'recorder_commit = "6a73f711')):
            self.files[m.TOML_PATH] = toml.replace(a, b)
            self.assertNotEqual(toml, self.files[m.TOML_PATH], a)
            self.assertEqual(len(self.check()), 1, a)
        self.files[m.TOML_PATH] = toml
        xv = 'lab/research/studies/xvenue_data.py'
        text = self.files[xv]
        self.files[xv] = text + '\n\ndef unrelated():\n    return 1\n'
        self.assertEqual(self.check(), [])                     # a change outside the pinned functions
        self.files[xv] = text.replace("'User-Agent': 'Mozilla/5.0 (research-desk)'", "'User-Agent': 'x'").replace(
            'def _funding_hyperliquid(coin: str, start: int, end: int)', 'def _funding_hyperliquid(coin, start, end)')
        self.assertEqual(self.check(), [f'{xv} _funding_hyperliquid differs from recorder_commit bbbbbbbbbbbb'])
        self.files[xv] = text
        self.files[m.MODULE_PATH] += '\n'
        self.assertEqual(len(self.check()), 1)

    def test_unpinned_commits_are_problems(self):
        self.assertEqual(len(m.frozen_check(0, 'to be filled', 'b' * 40, self.show, lambda c: 0)), 1)

    def test_the_recorder_pin_is_the_readers_last_develop_commit(self):
        self.assertEqual(m.FIX['recorder_commit'], '5a73f71176cb4de984b29f3c7c2b21c7d23a5eb2')
        pinned = {p: m._git_show(f"{m.FIX['recorder_commit']}:{p}") for p in m.READER}
        if any(v is None for v in pinned.values()):
            self.skipTest('no git history here: the pin is compared where develop runs')
        for p, names in m.READER.items():
            self.assertEqual(m.defs(pinned[p], names), m.defs(self.files[p], names))


class Toml(unittest.TestCase):
    def test_the_rule_constants_come_from_the_toml(self):
        self.assertEqual(len(m.NAMES), 16)
        self.assertEqual(m.GRID, ((3, 0.1), (3, 0.2), (7, 0.1), (7, 0.2)))
        self.assertEqual((m.STOCK_COST, m.PERP_COST, m.K, m.MIN_DIVISOR), (0.001, 0.0014, 1.5, 4))
        self.assertEqual((m.EXIT_APR, m.MARGIN_MOVE, m.MARGIN_PENALTY), (0.05, 0.40, 0.005))
        self.assertEqual(m.DECISION_MS, 20 * H)
        self.assertEqual((m.perp_name('QQQ'), m.perp_name('SPY'), m.perp_name('NVDA')),
                         ('xyz:XYZ100', 'xyz:SP500', 'xyz:NVDA'))
        self.assertEqual((m.DEV, m.HOLDOUT), (('2025-10-14', '2026-11-13'), ('2026-11-16', '2027-11-12')))
        self.assertEqual(m.LOOK_AFTER, date(2027, 11, 15))
        self.assertEqual(m.EXP.registered, '2026-11-15')

    def test_no_order_or_venue_code_is_imported(self):
        tree = ast.parse(Path(m.__file__).read_text(encoding='utf-8'))
        names = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
                {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertFalse({x for x in names if x and x.startswith(('lab.trading', 'lab.venues', 'lab.predmarkets'))})


if __name__ == '__main__':
    unittest.main()
