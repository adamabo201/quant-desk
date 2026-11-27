"""The BTC-shock alt-lag study (btc-shock-alt-lag, #3462): the minute join, sigma, events, beta, the lag split, costs
and funding, gaps and late exits, the event table, the cost-first stop's order and the windows, on synthetic
1-minute closes. No network."""
import io
import json
import math
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import backtest
from lab.research.studies import btc_shock_alt_lag as m

MIN = pd.Timedelta(minutes=1)
START = pd.Timestamp('2022-03-01 00:01')


def frame(n: int, **cols) -> pd.DataFrame:
    """A minute-end frame of ``n`` rows from START; a column is a constant or an array (NaN: no bar)."""
    idx = pd.date_range(START, periods=n, freq='min')
    return pd.DataFrame({k: (np.full(n, float(v)) if np.isscalar(v) else np.asarray(v, dtype=float))
                         for k, v in cols.items()}, index=idx)


def zipped(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('x.csv', text)
    return buf.getvalue()


class MinuteJoin(unittest.TestCase):
    def test_a_bar_labelled_by_its_start_is_the_close_at_its_end(self):
        raw = zipped('open_time,open,high,low,close,volume\n1646136240000,1,1,1,10.5,3\n1646136300000,1,1,1,11,2\n')
        bars = m.kline_rows(raw)
        self.assertEqual(bars['t'].iloc[0], pd.Timestamp('2022-03-01 12:04'))
        s = pd.Series(bars['close'].to_numpy(), index=pd.DatetimeIndex(bars['t']))
        f = m.close_frame({'BTC': s}, date(2022, 3, 1), date(2022, 3, 1))
        self.assertEqual(f['BTC'][pd.Timestamp('2022-03-01 12:05')], 10.5)
        self.assertTrue(np.isnan(f['BTC'][pd.Timestamp('2022-03-01 12:04')]))
        self.assertEqual(f.index[-1], pd.Timestamp('2022-03-02 00:00'))  # the bar starting 23:59

    def test_a_zero_volume_bar_is_no_bar(self):
        """The archive prints flat zero-volume bars after a delisting; they must not read as a coin standing still."""
        raw = zipped('1646136240000,1,1,1,10.5,3\n1646136300000,1,1,1,10.5,0\n1646136360000,1,1,1,10.5,0.0\n')
        self.assertEqual(list(m.kline_rows(raw)['t']), [pd.Timestamp('2022-03-01 12:04')])

    def test_r_btc_reads_the_closes_at_t_minus_5_and_t_only(self):
        p = np.linspace(100, 101, 30)
        r5 = m.five_minute(frame(30, BTC=p)['BTC'])
        t = r5.index[20]
        self.assertAlmostEqual(r5[t], math.log(p[20] / p[15]))
        q = p.copy()
        q[[14, 16, 19, 21]] *= 1.1                            # every close but t - 5 and t
        self.assertAlmostEqual(m.five_minute(frame(30, BTC=q)['BTC'])[t], r5[t])

    def test_entry_is_the_close_at_t_plus_1_and_exit_at_t_plus_1_plus_h(self):
        p = 100 + np.arange(60.0)
        close = frame(60, BTC=100, A=p)
        t = close.index[10]
        tr = m.trade(close, {}, 'A', t, 1, 15)
        self.assertEqual((tr['entry'], tr['exit'], tr['kind']), (t + MIN, t + 16 * MIN, 'on_time'))
        self.assertAlmostEqual(tr['gross'], p[26] / p[11] - 1)
        self.assertAlmostEqual(tr['net'], tr['gross'] - 0.0028)  # 28 bp a round trip
        short = m.trade(close, {}, 'A', t, -1, 15)
        self.assertAlmostEqual(short['gross'], -(p[26] / p[11] - 1))


class Sigma(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(1)
        self.p = 100 * np.exp(np.cumsum(rng.normal(0, 5e-4, 3000)))
        self.r5 = m.five_minute(frame(3000, BTC=self.p)['BTC'])

    def test_it_is_the_sd_of_the_288_anchored_returns_ending_t_minus_5(self):
        t = self.r5.index[2000]
        want = [self.r5[t - 5 * j * MIN] for j in range(1, 289)]
        self.assertAlmostEqual(m.sigma(self.r5)[t], float(np.std(want, ddof=1)))

    def test_a_shock_inside_its_own_five_minutes_does_not_move_it(self):
        t = self.r5.index[2000]
        q = self.p.copy()
        q[2000:] *= 1.05
        r5 = m.five_minute(frame(3000, BTC=q)['BTC'])
        self.assertAlmostEqual(m.sigma(r5)[t], m.sigma(self.r5)[t])
        self.assertGreater(abs(r5[t]), 0.04)

    def test_a_missing_btc_bar_in_the_24_hours_gives_no_sigma_and_no_event(self):
        q = self.p.copy()
        q[2000 - 1000 - 2] = np.nan                           # a close the anchored grid does not read
        r5 = m.five_minute(frame(3000, BTC=q)['BTC'])
        sig = m.sigma(r5)
        t = r5.index[2000]
        self.assertTrue(np.isnan(sig[t]))
        self.assertFalse(np.isnan(sig.iloc[2000 - 1002 + 1446]))  # the bar has left the 24 hours
        r5.loc[t] = 1.0                                       # a huge move: still no event without a sigma
        self.assertNotIn(t, m.events(r5.loc[t:t], sig.loc[t:t], 3.0, 15).index)


class Events(unittest.TestCase):
    def test_gating_waits_for_the_hold_to_end(self):
        idx = pd.date_range(START, periods=200, freq='min')
        r5 = pd.Series(0.0, index=idx)
        sig = pd.Series(0.001, index=idx)
        for i in (10, 12, 25, 26, 27, 60):
            r5.iloc[i] = 0.004 if i != 27 else -0.0031
        ev = m.events(r5, sig, 3.0, 15)
        # 10 fires; 12 and 25 are inside the hold (exit bar ends at 10 + 1 + 15 = 26); 26 is the first at t + 1 + H
        self.assertEqual(list(ev.index), [idx[10], idx[26], idx[60]])
        self.assertEqual(list(m.events(r5, sig, 4.0, 15).index), [idx[10], idx[26], idx[60]])
        self.assertEqual(list(m.events(r5, sig, 4.5, 15).index), [])
        self.assertAlmostEqual(ev['r_btc'].iloc[0], 0.004)


class Beta(unittest.TestCase):
    N = m.MOVE * (m.BETA_N + 2) + 10

    def setUp(self):
        rng = np.random.default_rng(2)
        b = np.cumsum(rng.normal(0, 5e-4, self.N))
        self.btc = 100 * np.exp(b)
        self.coin = 10 * np.exp(1.5 * b + np.cumsum(rng.normal(0, 3e-4, self.N)))
        self.close = frame(self.N, BTC=self.btc, A=self.coin)
        self.t = self.close.index[-1]

    def test_it_is_the_ols_slope_on_the_grid_ending_t_minus_5(self):
        rows = [self.N - 1 - m.MOVE * j for j in range(m.BETA_N + 1, 0, -1)]
        x, y = np.diff(np.log(self.btc[rows])), np.diff(np.log(self.coin[rows]))
        self.assertEqual(len(x), m.BETA_N)
        self.assertAlmostEqual(m.beta(self.close, 'A', self.t), float(np.polyfit(x, y, 1)[0]), places=10)

    def test_a_move_inside_its_own_five_minutes_does_not_change_it(self):
        moved = self.close.copy()
        moved.iloc[-4:, moved.columns.get_loc('A')] *= 1.2
        moved.iloc[-4:, moved.columns.get_loc('BTC')] *= 0.9
        self.assertAlmostEqual(m.beta(moved, 'A', self.t), m.beta(self.close, 'A', self.t), places=12)

    def test_under_the_minimum_pairs_the_coin_is_skipped(self):
        holed = self.close.copy()
        holed.iloc[:-m.MOVE * (m.MIN_PAIRS - 1) - 5, holed.columns.get_loc('A')] = np.nan
        self.assertIsNone(m.beta(holed, 'A', self.t))
        holed = self.close.copy()
        holed.iloc[:-m.MOVE * (m.MIN_PAIRS + 1) - 6, holed.columns.get_loc('A')] = np.nan
        self.assertIsNotNone(m.beta(holed, 'A', self.t))


def shock(up: bool = True, **moves) -> tuple[pd.DataFrame, pd.Timestamp, float]:
    """BTC moves +-100 bp at row 100; each coin moves by its log return given (bp, same sign convention)."""
    sign = 1 if up else -1
    n = 200
    btc = np.full(n, 100.0)
    btc[100:] *= math.exp(sign * 0.01)
    cols = {'BTC': btc}
    for coin, bp in moves.items():
        p = np.full(n, 50.0)
        p[100:] *= math.exp(sign * bp / 1e4)
        cols[coin] = p
    close = frame(n, **cols)
    return close, close.index[100], sign * 0.01


class Split(unittest.TestCase):
    def test_lagging_and_control_coins_and_the_28_bp_line(self):
        for up in (True, False):
            with self.subTest(up=up):
                close, t, r = shock(up, A=0, B=100, C=73, D=72, E=150)
                lag, control, skipped = m.split(t, r, close, {c: 1.0 for c in 'ABCDE'}, {})
                self.assertEqual(sorted(lag), ['A', 'D'])         # 100 bp and 28 bp behind
                self.assertEqual(sorted(control), ['B', 'C', 'E'])  # caught up, 27 bp behind, overshot
                self.assertAlmostEqual(lag['A'], r)
                self.assertEqual(skipped, 0)

    def test_beta_scales_the_expected_move(self):
        close, t, r = shock(True, A=100)
        lag, _, _ = m.split(t, r, close, {'A': 2.0}, {})
        self.assertAlmostEqual(lag['A'], 0.01)                  # expected 200 bp, moved 100 bp

    def test_a_lagging_coin_is_bought_after_an_up_move_and_sold_after_a_down_move(self):
        for up, side in ((True, 1), (False, -1)):
            close, t, r = shock(up, A=0, B=100)
            ev = pd.DataFrame({'r_btc': [r]}, index=pd.DatetimeIndex([t]))
            b = m.book(ev, close, {}, {t: {'A': 1.0, 'B': 1.0}}, {}, 15)
            self.assertEqual(b.set_index('coin')['side'].to_dict(), {'A': side, 'B': side})
            self.assertEqual(b.set_index('coin')['group'].to_dict(), {'A': 'lag', 'B': 'control'})

    def test_a_coin_without_beta_or_its_entry_bars_is_not_in_the_event(self):
        close, t, r = shock(True, A=0, B=0, C=0)
        close.loc[t + MIN, 'C'] = np.nan
        lag, control, skipped = m.split(t, r, close, {'A': None, 'B': 1.0, 'C': 1.0}, {})
        self.assertEqual((sorted(lag), control, skipped), (['B'], {}, 2))


class CostsAndFunding(unittest.TestCase):
    def test_prints_inside_entry_exit_are_charged_with_the_stress(self):
        close = frame(60, BTC=100, A=100)
        t = close.index[10]
        entry, exit_ = t + MIN, t + 16 * MIN
        prints = pd.Series([0.001, 0.002, 0.004], index=pd.DatetimeIndex([entry, entry + 5 * MIN, exit_]))
        tr = m.trade(close, {'A': prints}, 'A', t, 1, 15)
        s = backtest.FUNDING_STRESS
        self.assertAlmostEqual(tr['funding'], (0.002 + 0.004) * s['long_pay'])  # not the print at entry
        self.assertAlmostEqual(tr['net'], -0.0028 - tr['funding'])
        short = m.trade(close, {'A': prints}, 'A', t, -1, 15)
        self.assertAlmostEqual(short['funding'], -(0.002 + 0.004) * s['short_receive'])

    def test_archive_stamps_are_floored_to_the_minute(self):
        f = m.funding_rows(zipped('calc_time,funding_interval_hours,last_funding_rate\n1646121600002,8,0.0001\n'))
        self.assertEqual(f.index[0], pd.Timestamp('2022-03-01 08:00'))


class Gaps(unittest.TestCase):
    def test_a_btc_outage_ends_no_series_and_a_61_minute_own_gap_ends_it(self):
        n = 400
        btc, a, b, c = (np.full(n, 1.0) for _ in range(4))
        btc[50:200] = np.nan
        a[50:200] = np.nan                                     # missing only while BTC is out too
        b[250:311] = np.nan                                    # 61 minutes while BTC trades
        c[250:310] = np.nan                                    # 60 minutes: not a gap that ends it
        c[:20] = np.nan                                        # before its first bar: no gap
        close = frame(n, BTC=btc, A=a, B=b, C=c)
        ends = m.end_of_series(close)
        self.assertEqual(ends, {'A': None, 'B': close.index[249], 'C': None})

    def test_an_outage_neither_counts_nor_breaks_a_coins_gap(self):
        n = 400
        btc, a = np.full(n, 1.0), np.full(n, 1.0)
        a[100:170] = np.nan
        btc[120:140] = np.nan                                  # 50 own minutes around a 20-minute outage
        self.assertIsNone(m.end_of_series(frame(n, BTC=btc, A=a))['A'])
        a[100:182] = np.nan                                    # 62 own minutes around it
        self.assertEqual(m.end_of_series(frame(n, BTC=btc, A=a))['A'], frame(n, BTC=1).index[99])

    def test_an_ended_series_takes_no_new_event(self):
        close, t, r = shock(True, A=0)
        lag, _, skipped = m.split(t, r, close, {'A': 1.0}, {'A': t})
        self.assertEqual((lag, skipped), ({}, 1))
        lag, _, _ = m.split(t, r, close, {'A': 1.0}, {'A': t + MIN})
        self.assertIn('A', lag)

    def test_a_missing_exit_bar_exits_at_the_first_later_close(self):
        p = 100 + np.arange(80.0)
        p[26:31] = np.nan
        close = frame(80, BTC=100, A=p)
        t = close.index[10]
        tr = m.trade(close, {}, 'A', t, 1, 15)
        self.assertEqual((tr['kind'], tr['exit'], tr['late_minutes']), ('late', close.index[31], 5))
        self.assertAlmostEqual(tr['gross'], p[31] / p[11] - 1)

    def test_a_series_that_ends_in_the_hold_stays_in_the_event_and_books_its_loss(self):
        close, t, r = shock(True, A=0, B=100)
        i = close.index.get_loc(t)
        close.iloc[i + 3, close.columns.get_loc('A')] = 30.0   # the last close: the delisting settlement
        close.iloc[i + 4:, close.columns.get_loc('A')] = np.nan
        ev = pd.DataFrame({'r_btc': [r]}, index=pd.DatetimeIndex([t]))
        b = m.book(ev, close, {}, {t: {'A': 1.0, 'B': 1.0}}, m.end_of_series(close), 15)
        a = b.set_index('coin').loc['A']
        self.assertEqual((a['group'], a['kind'], a['exit']), ('lag', 'final', close.index[i + 3]))
        self.assertAlmostEqual(a['net'], 30.0 / 50.0 - 1 - 0.0028)
        self.assertAlmostEqual(m.event_table(b)['net'].iloc[0], a['net'])
        self.assertAlmostEqual(m.sleeve(b, '2022-03-01', '2022-03-01').sum(), a['net'])
        x = m.late_exits(b)
        self.assertEqual([(e['coin'], e['minutes'], e['group']) for e in x], [('A', 'never', 'lag')])
        self.assertAlmostEqual(x[0]['net_bp'], round(a['net'] * 1e4, 2))


def book_rows(rows) -> pd.DataFrame:
    """A book from (t index, coin, group, net, kind) rows; gross = net + 28 bp, exits at t + 16 minutes."""
    out = []
    for ti, coin, group, net, kind in rows:
        t = START + ti * MIN
        out.append({'t': t, 'coin': coin, 'group': group, 'side': 1, 'residual': 0.003, 'entry': t + MIN,
                    'exit': t + 16 * MIN, 'kind': kind, 'late_minutes': 3 if kind == 'late' else None,
                    'gross': net + 0.0028, 'funding': 0.0, 'net': net})
    return pd.DataFrame(out, columns=m.BOOK_COLUMNS)


class EventTable(unittest.TestCase):
    def test_an_event_with_no_lagging_coin_trades_nothing_and_is_not_counted(self):
        close, t, r = shock(True, B=100)
        ev = pd.DataFrame({'r_btc': [r]}, index=pd.DatetimeIndex([t]))
        b = m.book(ev, close, {}, {t: {'B': 1.0}}, {}, 15)
        self.assertTrue(b.empty)
        self.assertEqual(b.attrs['no_lag_events'], 1)
        _, s = m.stats(b, '2022-03-01', '2022-03-31', None)
        self.assertEqual((s['events'], s['no_lag_events']), (0, 1))

    def test_an_event_without_control_counts_for_net_and_not_for_lag_minus_control(self):
        b = book_rows([(0, 'A', 'lag', 0.010, 'on_time'), (0, 'B', 'lag', 0.020, 'on_time'),
                       (0, 'C', 'control', 0.001, 'on_time'),
                       (100, 'A', 'lag', -0.004, 'on_time')])
        tab = m.event_table(b)
        self.assertEqual(list(tab['n_lag']), [2, 1])
        self.assertAlmostEqual(tab['net'].iloc[0], 0.015)
        self.assertAlmostEqual(tab['diff'].iloc[0], 0.014)
        self.assertTrue(np.isnan(tab['diff'].iloc[1]))
        _, s = m.stats(b, '2022-03-01', '2022-03-31', None)
        self.assertEqual((s['events'], s['events_with_control']), (2, 1))
        self.assertAlmostEqual(s['mean_net_bp'], 55.0)

    def test_the_sleeve_weights_each_lagging_trade_by_its_event(self):
        b = book_rows([(0, 'A', 'lag', 0.010, 'on_time'), (0, 'B', 'lag', 0.020, 'on_time'),
                       (0, 'C', 'control', 0.5, 'on_time'), (2 * 1440, 'A', 'lag', -0.004, 'on_time')])
        r = m.sleeve(b, '2022-03-01', '2022-03-04')
        self.assertEqual(len(r), 4)
        self.assertAlmostEqual(r['2022-03-01'], 0.015)        # the control is not traded by the sleeve
        self.assertAlmostEqual(r['2022-03-03'], -0.004)
        self.assertEqual(r['2022-03-02'], 0.0)

    def test_a_hold_that_crosses_midnight_is_booked_on_its_exit_date(self):
        b = book_rows([(1430, 'A', 'lag', 0.010, 'on_time')])   # t 23:51, exit 00:07 the next day
        r = m.sleeve(b, '2022-03-01', '2022-03-02')
        self.assertEqual(r['2022-03-01'], 0.0)
        self.assertAlmostEqual(r['2022-03-02'], 0.010)

    def test_the_date_cluster_is_the_utc_entry_date(self):
        # t 23:59 enters at 00:00 the next day: it clusters with that day's event, not with its own date's
        b = book_rows([(10, 'A', 'lag', 0.010, 'on_time'), (1438, 'A', 'lag', 0.030, 'on_time'),
                       (1500, 'A', 'lag', 0.002, 'on_time'), (3000, 'A', 'lag', 0.004, 'on_time')])
        _, s = m.stats(b, '2022-03-01', '2022-03-31', None)
        sums = np.array([0.010, 0.032, 0.004])
        self.assertAlmostEqual(s['t_date'], sums.mean() / (sums.std(ddof=1) / np.sqrt(3)), places=3)

    def test_overlapping_trades_and_holds_without_funding_are_counted(self):
        b = book_rows([(0, 'A', 'lag', 0.0, 'on_time'), (10, 'A', 'lag', 0.0, 'on_time'),   # A still open at 10
                       (10, 'B', 'control', 0.0, 'on_time'), (40, 'A', 'lag', 0.0, 'on_time')])
        self.assertEqual(m.overlapping(b), 1)
        _, s = m.stats(b, '2022-02-01', '2022-03-31', None)
        self.assertEqual(s['overlapping_coin_trades'], 1)
        self.assertEqual((s['no_funding_read_coin_trades'], s['no_funding_read_events']), (4, 3))  # in March
        _, s = m.stats(b, '2022-02-01', '2022-04-30', None)
        self.assertEqual(s['no_funding_read_coin_trades'], 0)

    def test_the_coin_report_carries_where_the_60_minute_rule_ended_a_series(self):
        rep = {'A': {'first_bar': '2022-01-01 00:00:00', 'last_bar': '2022-02-01 00:00:00'}, 'B': {'first_bar': None}}
        out = m.coin_report(rep, {'A': pd.Timestamp('2022-01-20 10:00'), 'B': None})
        self.assertEqual(out['A'], {**rep['A'], 'series_ended_at': '2022-01-20 10:00:00'})
        self.assertIsNone(out['B']['series_ended_at'])

    def test_late_exits_are_listed_and_lag_minus_control_is_also_shown_without_them(self):
        rows = []
        for i in range(6):
            rows += [(i * 100, 'A', 'lag', 0.002 + 0.001 * i, 'on_time'), (i * 100, 'B', 'control', 0.0, 'on_time')]
        rows += [(0, 'C', 'lag', -0.2, 'late'), (100, 'D', 'control', -0.1, 'final')]
        b = book_rows(rows)
        x = m.late_exits(b)
        self.assertEqual([(e['coin'], e['kind'], e['minutes']) for e in x], [('C', 'late', 3), ('D', 'final', 'never')])
        with_late, without = m.control_test(b), m.control_test(b[b['kind'] == 'on_time'])
        self.assertLess(with_late['lag_minus_control_bp'], 0)
        self.assertAlmostEqual(without['lag_minus_control_bp'], 45.0)
        self.assertEqual(m.without_late(b), without)
        self.assertIsNone(m.without_late(b[b['coin'] != 'C']))  # only a control exited late
        _, s = m.stats(b, '2022-03-01', '2022-03-31', None)
        self.assertEqual((s['late_exits'], s['final_exits']), (1, 1))
        self.assertAlmostEqual(s['late_final_mean_net_bp'], -1500.0)


class Gate(unittest.TestCase):
    def test_the_cost_first_stop_reads_the_mean_gross_per_lagging_trade(self):
        low = book_rows([(0, 'A', 'lag', 0.0027, 'on_time'), (0, 'B', 'control', 0.5, 'on_time')])  # gross 55 bp
        high = book_rows([(0, 'A', 'lag', 0.0028, 'on_time')])                                     # gross 56 bp
        self.assertTrue(m.costs_stop({'a': low, 'b': low})[0])
        stopped, detail = m.costs_stop({'a': low, 'b': high})
        self.assertFalse(stopped)
        self.assertEqual((detail['a']['ok'], detail['b']['ok']), (False, True))

    def test_the_develop_bar_needs_every_check(self):
        good = {'mean_net_bp': 5.0, 't_event': 2.5, 't_date': 2.1, 'lag_minus_control_bp': 3.0, 't_control': 2.0,
                'events': 300, 'excess_over_cash': 0.03}
        self.assertTrue(m.dev_bar(0.95, good)[0])
        for change in [dict(), dict(t_event=1.9), dict(t_date=1.9), dict(mean_net_bp=-1.0), dict(t_control=1.9),
                       dict(lag_minus_control_bp=-1.0), dict(events=299), dict(excess_over_cash=0.029)]:
            with self.subTest(change=change):
                self.assertFalse(m.dev_bar(0.95 if change else 0.89, {**good, **change})[0])

    def test_family_rows_without_a_per_period_sharpe_use_the_annualised_one(self):
        rows = [{'experiment': m.EXPERIMENT, 'sr_per_period': 0.05},
                {'experiment': 'crypto-intraday-momentum', 'sr_per_period': None, 'sharpe': -6.35},
                {'experiment': 'cross-venue-dislocation', 'sr_per_period': None, 'sharpe': None}]
        with patch.object(m.registry, 'family_rows', return_value=rows) as fr:
            srs = m.family_srs()
        fr.assert_called_once_with(m.EXPERIMENT, ['crypto-intraday-momentum', 'cross-venue-dislocation'])
        self.assertEqual(len(srs), 3)
        self.assertAlmostEqual(srs[1], -6.35 / math.sqrt(365))
        self.assertIsNone(srs[2])

    def test_the_holdout_is_refused_without_a_review_a_passed_develop_or_before_its_date(self):
        import os
        env = {k: v for k, v in os.environ.items() if k != 'HOLDOUT_REVIEW'}
        with patch.dict(os.environ, env, clear=True), patch.object(m, 'load', side_effect=AssertionError('loaded')):
            with self.assertRaisesRegex(SystemExit, 'HOLDOUT_REVIEW'):
                m.main(['--holdout'])
            with self.assertRaises(SystemExit):
                m.holdout(None)
            with self.assertRaises(SystemExit):
                m.holdout({'dev_bar_passed': False})
            with self.assertRaisesRegex(SystemExit, str(m.LOOK_FROM)):
                m.holdout({'dev_bar_passed': True, 'selected': {'k': 3.0, 'hold_minutes': 15}},
                          today=m.LOOK_FROM - pd.Timedelta(days=1))


def synthetic_market(days: int = 5) -> pd.DataFrame:
    """BTC with a 60 bp jump every 181 minutes; every coin follows BTC one minute late (caught up by the entry), plus
    noise."""
    n = days * 1440
    rng = np.random.default_rng(5)
    rb = rng.normal(0, 2e-4, n)
    rb[np.arange(200, n, 181)] += 0.006
    cols = {'BTC': 100 * np.exp(np.cumsum(rb))}
    for k, coin in enumerate(m.COINS):
        rc = np.r_[0.0, rb[:-1]] * (0.8 + 0.02 * k) + rng.normal(0, 2e-4, n)
        cols[coin] = 10 * np.exp(np.cumsum(rc))
    idx = pd.date_range('2022-01-01 00:01', periods=n, freq='min')
    return pd.DataFrame(cols, index=idx)


class Develop(unittest.TestCase):
    def test_all_four_trials_are_appended_before_the_cost_first_stop_is_read(self):
        order = []
        real_stop = m.costs_stop
        close = synthetic_market()
        report = {c: {'first_bar': str(close.index[0]), 'last_bar': str(close.index[-1])} for c in close.columns}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(m, 'OUT', Path(tmp) / 'out.json'), patch.object(m, 'MD', Path(tmp) / 'out.md'), \
                patch.object(m, 'DEV', ('2022-01-02', '2022-01-04')), \
                patch.object(m, 'BETA_N', 200), patch.object(m, 'MIN_PAIRS', 100), \
                patch.object(m, 'load', return_value=(close, {}, report)) as load, \
                patch.object(m.xc, 'cash_rate', return_value=0.04), \
                patch.object(m.registry, 'provenance_start', return_value=(None, 'dirty')), \
                patch.object(m.registry, 'append_trials', side_effect=lambda rows, *a, **k: order.append(('append', rows))), \
                patch.object(m, 'costs_stop', side_effect=lambda books: order.append(('stop', None)) or real_stop(books)), \
                patch.object(m.registry, 'trial_srs', return_value=[0.01, 0.02, 0.03, 0.04]), \
                patch.object(m.registry, 'family_rows', return_value=[{'sr_per_period': 0.01}] * 6):
            m.main([])
            res = json.loads((Path(tmp) / 'out.json').read_text())
            md = (Path(tmp) / 'out.md').read_text()
        load.assert_called_once_with(m.FETCH_START, date(2022, 1, 4))
        self.assertEqual([o[0] for o in order], ['append', 'stop'])
        self.assertEqual([r['config'] for r in order[0][1]], m.configs())
        self.assertTrue(all('sr_per_period' in r for r in order[0][1]))
        detail = res['stops']['costs']
        self.assertTrue(all(detail[k]['mean_gross_bp'] < 56 for k in res['dev']['all']))
        self.assertEqual(res['verdict'], 'FAIL-costs')
        self.assertFalse(res['dev_bar_passed'])
        self.assertGreater(res['dev']['selected']['events'], 5)
        self.assertEqual(res['trials']['deflation'], 6)
        self.assertIn('FAIL-costs', md)
        self.assertEqual(res['dev_lookahead']['status'], 'unchecked')
        self.assertTrue(res['dev_lookahead']['reason'])
        self.assertEqual(set(res['data']['ETH']), {'first_bar', 'last_bar', 'series_ended_at'})
        self.assertIn('no_funding_read_coin_trades', res['dev']['selected'])

    def test_the_holdout_record_carries_lag_minus_control_without_late_exits(self):
        close = synthetic_market()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(m, 'OUT', Path(tmp) / 'out.json'), patch.object(m, 'MD', Path(tmp) / 'out.md'), \
                patch.object(m, 'HOLD', ('2022-01-02', '2022-01-04')), \
                patch.object(m, 'BETA_N', 200), patch.object(m, 'MIN_PAIRS', 100), \
                patch.object(m, 'load', return_value=(close, {}, {c: {} for c in close.columns})), \
                patch.object(m.xc, 'cash_rate', return_value=0.04):
            m.holdout({'dev_bar_passed': True, 'selected': {'k': 3.0, 'hold_minutes': 15}}, force=True,
                      today=m.LOOK_FROM - pd.Timedelta(days=1))
            res = json.loads((Path(tmp) / 'out.json').read_text())
        self.assertIn('lag_minus_control_without_late_exits', res['holdout'])
        self.assertIn('series_ended_at', res['holdout']['data']['ETH'])
        self.assertEqual(res['verdict'], 'FAIL')                # a forced early look fails

    def test_the_develop_pass_requests_nothing_after_the_dev_end(self):
        asked = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, 'CACHE', Path(tmp)), \
                patch.object(m, '_get', side_effect=lambda url: asked.append(url)), \
                patch.object(m.xd, '_save'):
            close, funding, report = m.load(m.FETCH_START, date.fromisoformat(m.DEV[1]))
        self.assertTrue(asked)
        months = {u.rsplit('-', 2)[-2] + '-' + u.rsplit('-', 1)[-1][:2] for u in asked if '/monthly/' in u}
        days = {u.rsplit('-1m-', 1)[-1][:10] for u in asked if '/daily/' in u}
        self.assertEqual(min(months), '2021-12')
        self.assertEqual(max(months), '2026-10')                # the dev end's month is read from daily files
        self.assertEqual(max(days), m.DEV[1])
        self.assertFalse(any('/daily/' in u and 'fundingRate' in u for u in asked))
        self.assertEqual(close.index[-1], pd.Timestamp(m.DEV[1]) + pd.Timedelta(days=1))
        self.assertEqual(set(report), {'BTC', *m.COINS})


if __name__ == '__main__':
    unittest.main()
