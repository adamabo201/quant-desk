import math
import os
import unittest
from datetime import datetime, timezone
from unittest import mock

import numpy as np
import pandas as pd

from lab.predmarkets.event_match import stressed_fee
from lab.research.studies import kalshi_spot_lag as study

S = 1_790_000_000 - 1_790_000_000 % 60   # a minute boundary, UTC seconds


def tape(closes, start=S, session=None):
    idx = pd.to_datetime([start + 60 * i for i in range(len(closes))], unit='s')   # bar START times
    return study.Tape(pd.Series(closes, index=idx, dtype=float), session=session)


def walk(n, seed=0):
    rng = np.random.default_rng(seed)
    return list(100 * np.exp(np.cumsum(rng.normal(0, 1e-3, n))))


class TimestampJoin(unittest.TestCase):
    """The toml's ``timestamps``: the close 'at t' is the bar that starts at t - 1 minute and ends at t; the move
    (t - m, t] never includes a bar ending after t; sigma is the 60 one-minute returns ending at t - m."""

    def setUp(self):
        self.c = walk(200)
        self.i = 120                       # bar i starts at S + 60 i and ends at t
        self.t = S + 60 * (self.i + 1)

    def test_close_at_t_is_the_bar_that_ends_at_t(self):
        self.assertAlmostEqual(float(tape(self.c).price([self.t])[0]), self.c[self.i])

    def test_move_and_sigma(self):
        for m in (1, 3):
            r, s = tape(self.c).move([self.t], m)
            self.assertAlmostEqual(r[0], math.log(self.c[self.i] / self.c[self.i - m]))
            rets = np.diff(np.log(self.c))[self.i - m - 60:self.i - m]   # returns ending at bar ends t-m-59min..t-m
            self.assertAlmostEqual(s[0], float(np.std(rets, ddof=1)))

    def test_a_bar_ending_after_t_changes_nothing(self):
        later = list(self.c)
        later[self.i + 1] *= 1.05            # starts at t, ends at t + 1 minute
        for m in (1, 3):
            self.assertEqual([float(x[0]) for x in tape(self.c).move([self.t], m)],
                             [float(x[0]) for x in tape(later).move([self.t], m)])

    def test_sigma_excludes_the_move(self):
        for m in (1, 3):
            inside = list(self.c)
            inside[self.i - m + 1] *= 1.05   # a bar ending inside (t - m, t]
            self.assertEqual(tape(self.c).move([self.t], m)[1][0], tape(inside).move([self.t], m)[1][0])
            edge = list(self.c)
            edge[self.i - m] *= 1.05         # the bar ending at t - m is the last return of sigma
            self.assertNotEqual(tape(self.c).move([self.t], m)[1][0], tape(edge).move([self.t], m)[1][0])

    def test_no_sigma_without_sixty_returns_and_no_decision_without_the_bar_at_t(self):
        c = list(self.c)
        c[self.i - 30] = np.nan              # one missing minute inside the 60-return window
        r, s = tape(c).move([self.t], 1)
        self.assertTrue(np.isfinite(r[0]) and np.isnan(s[0]))
        c = list(self.c)
        c[self.i] = np.nan
        self.assertTrue(np.isnan(tape(c).move([self.t], 1)[0][0]))

    def test_index_bars_outside_regular_hours_are_dropped(self):
        open_ = int(datetime(2026, 11, 13, 14, 30, tzinfo=timezone.utc).timestamp())   # 09:30 ET, a Friday
        tp = tape([100.0, 101.0, 102.0], start=open_ - 60, session='equity')          # 09:29, 09:30, 09:31 starts
        self.assertTrue(np.isnan(tp.price([open_])[0]))                                # the 09:29 bar is gone
        self.assertEqual(float(tp.price([open_ + 60])[0]), 101.0)
        self.assertTrue(np.isnan(tp.move([open_ + 60], 1)[0][0]))                      # no return across the open


class Quotes(unittest.TestCase):
    def test_standing_quote_is_the_latest_candle_within_ten_minutes(self):
        grid = np.arange(S, S + 20 * 60 + 1, 60)
        m = {'ticker': 'A', 'floor_strike': 1}
        cand = {'A': [{'t': S, 'bid': 0.40, 'ask': 0.42, 'vol': 5.0}, {'t': S + 12 * 60, 'bid': 0.5, 'ask': 0.52, 'vol': 2.0}]}
        q = study.quote_grid([m], cand, grid)
        self.assertEqual(q['bid'][0, 10], 0.40)          # 10 minutes old: still standing
        self.assertEqual(q['age'][0, 10], 600)
        self.assertTrue(np.isnan(q['bid'][0, 11]))       # 11 minutes old: no quote
        self.assertEqual(q['bid'][0, 12], 0.5)           # never a candle ending after the minute
        self.assertEqual(q['vol'][0].tolist().count(0.0), len(grid) - 2)
        self.assertEqual((q['vol'][0, 0], q['vol'][0, 12]), (5.0, 2.0))

    def test_no_quote_before_the_market_lists(self):
        grid = np.arange(S, S + 5 * 60 + 1, 60)
        listed = datetime.fromtimestamp(S + 180, timezone.utc).isoformat()
        q = study.quote_grid([{'ticker': 'A', 'open_time': listed}], {'A': [{'t': S, 'bid': 0.4, 'ask': 0.42}]}, grid)
        self.assertTrue(np.isnan(q['bid'][0, 2]) and q['bid'][0, 3] == 0.4)

    def test_strike_two_sided_tight_nearest_fifty_lower_on_tie(self):
        bid = np.array([[0.45], [0.53], [0.40], [0.00]])
        ask = np.array([[0.47], [0.55], [0.60], [0.50]])   # mids 0.46, 0.54 (tie), 0.50 wide, one-sided
        self.assertEqual(study.select_strike(bid, ask).tolist(), [0])
        self.assertEqual(study.select_strike(np.array([[0.0]]), np.array([[0.5]])).tolist(), [-1])
        self.assertEqual(study.select_strike(np.array([[0.47]]), np.array([[0.50]])).tolist(), [0])   # 3c is allowed


def row(event, t, r1=0.0, s1=1e-3, r3=0.0, s3=1e-3, ticker='E-T1', bid=0.48, ask=0.50, age=0.0, vol=200.0,
        series='KXBTCD', close=None):
    out = {'series': series, 'event': event, 'close': close or t + 3600, 'date': '2026-08-01', 't': t, 'r1': r1, 's1': s1,
           'r3': r3, 's3': s3, 'ticker': ticker, 'strike': 1.0}
    for o in (0, 1, 2):
        out |= {f'bid{o}': bid, f'ask{o}': ask, f'age{o}': age, f'vol{o}': vol}
    return out


class Rules(unittest.TestCase):
    def test_signal_side_entry_and_first_per_event(self):
        df = pd.DataFrame([row('E', S, r1=1.5e-3), row('E', S + 60, r1=2.5e-3), row('E', S + 120, r1=-3e-3),
                           row('F', S, r1=-2.2e-3, ticker='F-T1')])
        tr = study.first_per_event(study.signals(df, 2.0, 1))
        self.assertEqual(tr[['event', 't', 'side']].values.tolist(), [['E', S + 60, 'yes'], ['F', S, 'no']])
        self.assertEqual(tr['price'].round(4).tolist(), [0.51, 0.53])     # ask + 1c, 1 - bid + 1c
        tr = study.price_trades(tr, {'E-T1': 1.0, 'F-T1': 1.0})
        self.assertAlmostEqual(tr['pnl'][0], 1 - 0.51 - stressed_fee(0.51))
        self.assertAlmostEqual(tr['pnl'][1], 0 - 0.53 - stressed_fee(0.53))
        self.assertEqual(stressed_fee(0.51), 0.02)

    def test_m3_scales_by_root_three_and_price_band(self):
        df = pd.DataFrame([row('E', S, r3=3.3e-3), row('G', S, r3=3.6e-3, ask=0.96)])
        self.assertEqual(len(study.signals(df, 2.0, 3)), 0)               # 3.3e-3 < 2 sqrt(3) 1e-3; G priced 0.97
        self.assertEqual(len(study.signals(df.assign(r3=3.5e-3), 2.0, 3)), 1)

    def test_no_entry_without_the_t_plus_one_quote(self):
        df = pd.DataFrame([row('E', S, r1=3e-3)]).assign(ask1=np.nan)
        self.assertTrue(study.signals(df, 2.0, 1).empty)
        self.assertEqual(len(study.signals(df, 2.0, 1, offset=0)), 1)

    def test_control_is_the_first_calm_minute_five_minutes_away_same_side(self):
        df = pd.DataFrame([row('E', S, r1=0.1e-3, ticker='E-C0'), row('E', S + 300, r1=3e-3),
                           row('E', S + 420, r1=0.6e-3, ticker='E-C1'), row('E', S + 600, r1=0.1e-3, ticker='E-C2'),
                           row('E', S + 660, r1=-0.2e-3, ticker='E-C3')])
        tr = study.first_per_event(study.signals(df, 2.0, 1))
        ctl = study.controls(df, tr)
        self.assertEqual((ctl['t'][0], ctl['ticker'][0], ctl['side'][0]), (S, 'E-C0', 'yes'))
        ctl = study.controls(df.iloc[1:], tr)          # S + 420 is not calm (0.6 sigma); S + 600 is the first
        self.assertEqual(ctl['ticker'][0], 'E-C2')

    def test_capacity_and_free_cash(self):
        tr = pd.DataFrame([{'event': 'A', 'entry_t': S, 'close': S + 3600, 'price': 0.5, 'fee': 0.02, 'pnl': 0.48,
                            'entry_vol': 5000.0},
                           {'event': 'B', 'entry_t': S + 60, 'close': S + 7200, 'price': 0.5, 'fee': 0.02, 'pnl': -0.52,
                            'entry_vol': 37.0}])
        self.assertEqual(study.capacity(tr).tolist(), [100.0, 3.0])
        with mock.patch.object(study, 'BANKROLL', 60.0):
            b = study.bankroll(tr, ['2026-08-01', '2026-08-01'])
        self.assertEqual(b['contracts'], 100 + 3)      # 8 left would buy 15; B's capacity is 3
        self.assertAlmostEqual(b['net_usd'], 100 * 0.48 + 3 * -0.52)

    def test_free_cash_limits_the_size(self):
        tr = pd.DataFrame([{'event': 'A', 'entry_t': S, 'close': S + 3600, 'price': 0.5, 'fee': 0.02, 'pnl': 0.48,
                            'entry_vol': 1000.0},
                           {'event': 'B', 'entry_t': S + 60, 'close': S + 7200, 'price': 0.5, 'fee': 0.02, 'pnl': 0.48,
                            'entry_vol': 1000.0},
                           {'event': 'C', 'entry_t': S + 3600, 'close': S + 7200, 'price': 0.5, 'fee': 0.02, 'pnl': 0.48,
                            'entry_vol': 1000.0}])
        with mock.patch.object(study, 'BANKROLL', 60.0):
            b = study.bankroll(tr, ['2026-08-01', '2026-08-01'])
        # A takes 52.00 for 100; B gets floor(8 / 0.52) = 15; at A's close 100 x 1.00 comes back, so C gets 100
        self.assertEqual((b['trades_sized'], b['contracts']), (3, 215))
        self.assertAlmostEqual(b['return'], 215 * 0.48 / 60.0, places=4)


class Gate(unittest.TestCase):
    def test_spec_reads_the_toml(self):
        first = study.spec('kalshi-hourly-spot-lag', superseded_ok=True)
        self.assertEqual((first['k'], first['m'], first['min_dev_trades'], first['min_holdout_events']),
                         ([2.0, 3.0], [1, 3], 300, 200))
        self.assertEqual((first['dev'], first['holdout'], first['study'], first['look_after']),
                         (['2026-07-27', '2026-11-12'], ['2026-11-16', '2027-01-15'], 'kalshi_spot_lag', '2027-01-20'))
        self.assertEqual(len(study.rules(first)), 4)

    def test_the_first_registration_is_superseded_and_never_runs(self):  # #2958 review: one hypothesis, one look
        with self.assertRaises(SystemExit) as e:
            study.spec('kalshi-hourly-spot-lag')
        self.assertIn('superseded by kalshi-hourly-spot-lag-post-cutoff', str(e.exception))
        with self.assertRaises(SystemExit):
            study.main(['--experiment', 'kalshi-hourly-spot-lag', '--feasibility'])  # no such option any more

    def test_the_default_is_the_post_cutoff_reregistration_with_only_its_windows_changed(self):  # #2958
        cfg, first = study.spec(), study.spec('kalshi-hourly-spot-lag', superseded_ok=True)
        self.assertEqual(cfg['experiment'], 'kalshi-hourly-spot-lag-post-cutoff')
        self.assertEqual((cfg['dev'], cfg['holdout'], cfg['study'], cfg['look_after']),
                         (['2026-09-17', '2026-11-12'], ['2026-11-30', '2027-01-29'], 'kalshi_spot_lag_post_cutoff',
                          '2027-02-03'))
        self.assertLess(cfg['dev'][1], cfg['holdout'][0])  # the windows never overlap; the days between are unused
        self.assertGreater(cfg['dev'][0], '2026-09-16')  # every development event settles after Kalshi's cutoff
        self.assertEqual({k: v for k, v in cfg.items() if k not in ('experiment', 'study', 'look_after', 'dev', 'holdout')},
                         {k: v for k, v in first.items() if k not in ('experiment', 'study', 'look_after', 'dev', 'holdout')})
        from lab.research import registry
        new, old = (registry.Experiment.load(n) for n in (cfg['experiment'], first['experiment']))
        self.assertEqual((new.hypothesis, new.grid, new.universe, new.benchmark),
                         (old.hypothesis, old.grid, old.universe, old.benchmark))
        self.assertEqual({k: v for k, v in new.fixed.items() if k != 'look_after'}, old.fixed)

    def test_selection_and_develop_bar(self):
        good = {'k': 2.0, 'm': 1, 'trades': 400, 't_event': 2.5, 'mean_pnl': 0.01, 'control': {'matched': 300, 'diff_mean': 0.02}}
        thin = {'k': 3.0, 'm': 1, 'trades': 299, 't_event': 9.0, 'mean_pnl': 0.05, 'control': {'matched': 200, 'diff_mean': 0.1}}
        self.assertIs(study.select([good, thin], 300), good)
        self.assertIsNone(study.select([thin], 300))
        self.assertEqual(study.develop_bar(good, 300), (True, ''))
        self.assertFalse(study.develop_bar(good | {'control': {'matched': 300, 'diff_mean': -0.01}}, 300)[0])
        self.assertFalse(study.develop_bar(good | {'t_event': 1.9}, 300)[0])
        self.assertFalse(study.develop_bar(None, 300)[0])

    def test_holdout_bar_needs_every_clause(self):
        h = {'events': 250, 'mean_pnl': 0.01, 't_event': 2.1, 't_date': 2.2, 'control': {'diff_mean': 0.01, 'diff_t_event': 2.0},
             'bankroll': {'return_ann': 0.07}}
        self.assertEqual(study.holdout_verdict(h, 0.04, 200)[0], 'edge')
        self.assertEqual(study.holdout_verdict(h, 0.06, 200)[0], 'no edge')        # below T-bill + 2%
        self.assertEqual(study.holdout_verdict(h | {'t_date': 1.9}, 0.04, 200)[0], 'no edge')
        self.assertEqual(study.holdout_verdict(h | {'events': 199}, 0.04, 200)[0], 'inconclusive')

    def test_holdout_needs_the_review_then_the_date(self):
        with mock.patch.dict(os.environ, {'HOLDOUT_REVIEW': ''}):
            with self.assertRaises(SystemExit):
                study.main(['--holdout'])
        res = {'rules': {'selected': {'k': 2.0, 'm': 1}, 'develop_bar_met': True}}
        with self.assertRaises(SystemExit) as e:
            study.holdout(res, study.spec(), False)
        if datetime.now(timezone.utc).date().isoformat() < '2027-02-03':
            self.assertIn('2027-02-03', str(e.exception))  # the re-registration's own look date

    def test_feasibility_drops_thin_series(self):
        rows = [row(f'E{i}', S, r1=3e-3) for i in range(study.MIN_FEASIBLE)]
        rows += [row(f'X{i}', S, r1=3e-3, series='KXINXU') for i in range(study.MIN_FEASIBLE - 1)]
        f = study.feasibility(pd.DataFrame(rows), study.spec())
        self.assertFalse(f['KXBTCD']['dropped'])
        self.assertTrue(f['KXINXU']['dropped'] and f['KXETHD']['dropped'])
        self.assertEqual(f['KXBTCD']['signals_k2_m1'], study.MIN_FEASIBLE)


class EventRows(unittest.TestCase):
    def test_strike_chosen_at_t_bought_at_t_plus_one(self):
        close = S + 7200
        dec = close - 50 * 60
        c = walk(400, seed=3)
        tp = tape(c, start=close - 400 * 60)
        mk = [{'ticker': f'E-T{k}', 'event_ticker': 'E', 'floor_strike': k, 'close_time':
               datetime.fromtimestamp(close, timezone.utc).isoformat(), 'result': 'yes'} for k in (1, 2, 3)]
        cand = {'E-T1': [{'t': dec - 120, 'bid': 0.80, 'ask': 0.82}],
                'E-T2': [{'t': dec - 60, 'bid': 0.46, 'ask': 0.48}, {'t': dec + 60, 'bid': 0.55, 'ask': 0.57, 'vol': 4.0},
                         {'t': dec + 180, 'bid': 0.5, 'ask': 0.52, 'vol': 30.0}],
                'E-T3': [{'t': dec, 'bid': 0.10, 'ask': 0.20}]}
        rows = study.event_rows('KXBTCD', 'E', mk, cand, tp)
        self.assertEqual(len(rows), 41)
        first = rows[0]
        self.assertEqual((first['t'], first['ticker'], first['ask0'], first['ask1']), (dec, 'E-T2', 0.48, 0.57))
        self.assertEqual((first['age0'], first['age1']), (60, 0))
        self.assertEqual(first['vol1'], 30.0)            # candles ending in (t + 1, t + 6] minutes
        r, s = tp.move([dec], 1)
        self.assertEqual((first['r1'], first['s1']), (r[0], s[0]))


if __name__ == '__main__':
    unittest.main()
