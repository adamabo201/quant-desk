"""options-strategy-indices: option pricing helpers, the index hold, its roll cost and no look-ahead."""
import math
import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.strategies import optidx
from lab.strategies.library import EXECUTION, STRATEGIES, monthly_expirations
from lab.research.studies import option_indices

IDX = 'cboe:BXMD'


def panel(days=120, start='2024-01-02', vix=20.0, seed=0):
    """Close-only index levels (open = close), a VIX column and a SPY column on business days."""
    idx = pd.bdate_range(start, periods=days)
    rng = np.random.default_rng(seed)
    cols = {}
    for i, name in enumerate(optidx.OVERLAYS):
        cols[name] = 100 * np.cumprod(1 + rng.normal(0.0003, 0.008, days))
    cols['SPY'] = 400 * np.cumprod(1 + rng.normal(0.0004, 0.01, days))
    cols['^VIX'] = np.full(days, vix) if np.isscalar(vix) else np.asarray(vix, dtype=float)
    close = pd.DataFrame(cols, index=idx)
    return {'open': close.copy(), 'high': close.copy(), 'low': close.copy(), 'close': close,
            'volume': close * 0}


class BlackScholes(unittest.TestCase):
    def test_atm_call_known_value(self):
        # S = K, sigma 20%, one year, zero rates: C/S = 2 N(0.1) - 1 = 0.0796557
        self.assertAlmostEqual(optidx.bs_premium('call', 1.0, 0.2, 1.0), 0.0796557, places=6)
        self.assertAlmostEqual(optidx.bs_premium('put', 1.0, 0.2, 1.0), 0.0796557, places=6)

    def test_put_call_parity_at_zero_rates(self):
        for k in (0.9, 0.95, 1.0, 1.1):
            c, p = optidx.bs_premium('call', k, 0.25, 1 / 12), optidx.bs_premium('put', k, 0.25, 1 / 12)
            self.assertAlmostEqual(c - p, 1 - k, places=12)

    def test_zero_volatility_is_intrinsic(self):
        self.assertAlmostEqual(optidx.bs_premium('call', 0.9, 0.0, 1 / 12), 0.1, places=12)
        self.assertEqual(optidx.bs_premium('put', 0.9, 0.0, 1 / 12), 0.0)

    def test_strike_for_delta_inverts_the_delta(self):
        for kind, delta in (('call', 0.30), ('call', 0.05), ('put', 0.20), ('put', 0.05)):
            sigma, t = 0.22, 1 / 12
            k = optidx.strike_for_delta(kind, delta, sigma, t)
            v = sigma * math.sqrt(t)
            n_d1 = optidx.N.cdf((-math.log(k) + v * v / 2) / v)
            self.assertAlmostEqual(n_d1 if kind == 'call' else 1 - n_d1, delta, places=10)
            self.assertTrue(k > 1 if kind == 'call' else k < 1)  # out of the money

    def test_bad_inputs_raise(self):
        with self.assertRaises(ValueError):
            optidx.strike_for_delta('call', 1.2, 0.2, 1 / 12)
        with self.assertRaises(ValueError):
            optidx.bs_premium('straddle', 1.0, 0.2, 1 / 12)


class PremiumTurnover(unittest.TestCase):
    def test_buy_write_known_answer(self):
        sigma, t = 0.2, 1 / 12
        k = optidx.strike_for_delta('call', 0.30, sigma, t)
        c = optidx.bs_premium('call', k, sigma, t)
        expected = 2 * c / (1 - c)  # open and close one call; account = index - call
        self.assertAlmostEqual(optidx.premium_turnover('cboe:BXMD', sigma), expected, places=12)
        self.assertAlmostEqual(optidx.roll_units('cboe:BXMD', sigma), expected / 0.01, places=9)
        self.assertAlmostEqual(expected, 0.02156, places=4)  # about 1.1% of notional each way at VIX 20

    def test_protective_put_known_answer(self):
        p = optidx.bs_premium('put', 0.95, 0.3, 1 / 12)
        self.assertAlmostEqual(optidx.premium_turnover('cboe:PPUT', 0.3), 2 * p / (1 + p), places=12)

    def test_iron_condor_uses_ten_times_the_wider_wing_as_collateral(self):
        sigma, t = 0.2, 1 / 12
        k = {(kind, d): optidx.strike_for_delta(kind, d, sigma, t)
             for kind in ('put', 'call') for d in (0.20, 0.05)}
        prem = {key: optidx.bs_premium(key[0], strike, sigma, t) for key, strike in k.items()}
        wing = max(k[('call', 0.05)] - k[('call', 0.20)], k[('put', 0.20)] - k[('put', 0.05)])
        value = 10 * wing + prem[('put', 0.05)] + prem[('call', 0.05)] - prem[('put', 0.20)] - prem[('call', 0.20)]
        expected = 2 * sum(prem.values()) / value
        self.assertAlmostEqual(optidx.premium_turnover('cboe:CNDR', sigma), expected, places=12)

    def test_turnover_scales_with_transactions(self):
        one = optidx.premium_turnover('cboe:CNDR', 0.25, transactions=1)
        self.assertAlmostEqual(optidx.premium_turnover('cboe:CNDR', 0.25), 2 * one, places=12)


class Strategy(unittest.TestCase):
    def test_registered_as_legs(self):
        self.assertIs(STRATEGIES['option_index_hold'], optidx.option_index_hold)
        self.assertEqual(EXECUTION['option_index_hold'], 'legs')

    def test_holds_only_the_chosen_index_at_the_next_open(self):
        p = panel()
        legs = optidx.option_index_hold(p, index=IDX)
        self.assertEqual(list(legs.intraday.columns), [IDX])
        self.assertEqual(legs.intraday[IDX].iloc[0], 0.0)    # decided at the first close, held from the next open
        self.assertTrue((legs.intraday[IDX].iloc[1:] == 1.0).all())
        self.assertTrue((legs.overnight[IDX].iloc[:2] == 0.0).all())
        self.assertTrue((legs.overnight[IDX].iloc[2:] == 1.0).all())

    def test_no_position_before_vix_exists(self):
        p = panel()
        p['close'].loc[p['close'].index[:10], '^VIX'] = np.nan
        legs = optidx.option_index_hold(p, index=IDX)
        self.assertTrue((legs.intraday[IDX].iloc[:11] == 0.0).all())
        self.assertEqual(legs.intraday[IDX].iloc[11], 1.0)

    def test_roll_charged_on_expirations_from_the_prior_close_vix(self):
        days = 120
        vix = np.linspace(15, 40, days)
        p = panel(days, vix=vix)
        legs = optidx.option_index_hold(p, index='cboe:CNDR')
        idx = p['close'].index
        exp = monthly_expirations(idx)
        self.assertGreaterEqual(len(exp), 4)
        roll = legs.roll['cboe:CNDR']
        self.assertTrue((roll[~idx.isin(exp)] == 0).all())
        for day in exp:
            prior = vix[idx.get_loc(day) - 1] / 100
            self.assertAlmostEqual(roll[day], optidx.roll_units('cboe:CNDR', prior), places=9)

    def test_unknown_index_raises(self):
        with self.assertRaises(ValueError):
            optidx.option_index_hold(panel(), index='cboe:PUT')

    def test_no_lookahead_truncation_and_future_vix(self):
        p = panel(150, vix=np.linspace(12, 45, 150), seed=3)
        full = optidx.option_index_hold(p, index='cboe:BXMD')
        cut = p['close'].index[100]
        trunc = optidx.option_index_hold({k: v.loc[:cut] for k, v in p.items()}, index='cboe:BXMD')
        pd.testing.assert_frame_equal(trunc.intraday, full.intraday.loc[:cut])
        pd.testing.assert_frame_equal(trunc.roll, full.roll.loc[:cut])
        # VIX on a roll day itself (and later) never changes that day's charge or position
        day = monthly_expirations(p['close'].index)[2]
        q = {k: v.copy() for k, v in p.items()}
        q['close'].loc[day:, '^VIX'] = 80.0
        moved = optidx.option_index_hold(q, index='cboe:BXMD')
        self.assertEqual(moved.roll.loc[day, 'cboe:BXMD'], full.roll.loc[day, 'cboe:BXMD'])
        pd.testing.assert_frame_equal(moved.intraday, full.intraday)

    def test_backtest_cost_is_percent_of_premium(self):
        # At 5 bp per unit, a roll day's cost is 5% of the premium traded (2 transactions x premium).
        p = panel(80, vix=25.0)
        trade = {k: v[list(optidx.OVERLAYS)] for k, v in p.items()}
        legs = optidx.option_index_hold(p, index=IDX)
        res = backtest.run(trade, legs, 'legs', cost_bps=5.0)
        day = monthly_expirations(p['close'].index)[1]
        self.assertAlmostEqual(res.daily.loc[day, 'cost'], 0.05 * optidx.premium_turnover(IDX, 0.25), places=12)
        no_cost = backtest.run(trade, legs, 'legs', cost_bps=0.0)
        idx_r = p['close'][IDX].pct_change()
        self.assertAlmostEqual(no_cost.daily.loc[day, 'net'], idx_r[day], places=12)  # held 1.0x, open = close


class Spec(unittest.TestCase):
    def test_pre_registered_spec(self):
        exp = registry.Experiment.load('options-strategy-indices')
        self.assertEqual(exp.strategy, 'option_index_hold')
        self.assertEqual(sorted(exp.universe), sorted(optidx.OVERLAYS))
        self.assertEqual([c['index'] for c in exp.configs()], sorted(optidx.OVERLAYS))  # 3 trials
        self.assertEqual((exp.cost_bps, exp.stress_cost_bps), (2, 5))
        self.assertEqual(exp.dev, ('1993-02-01', '2017-12-31'))
        self.assertEqual(exp.holdout, ('2018-01-01', None))
        self.assertEqual(exp.signal_symbols, ['^VIX'])
        self.assertEqual(exp.benchmark, 'SPY')
        self.assertFalse(exp.live)
        self.assertEqual(exp.promotion, registry.DEFAULT_PROMOTION)


class Study(unittest.TestCase):
    def test_cvar_is_the_mean_of_the_worst_tail(self):
        r = pd.Series(np.arange(1, 101) / 1000.0 - 0.05, index=pd.bdate_range('2020-01-01', periods=100))
        self.assertAlmostEqual(option_indices.cvar(r, 0.95), float(np.mean(r.sort_values().iloc[:5])), places=12)

    def test_feasibility_flags_gaps_late_starts_and_lone_big_moves(self):
        days = pd.bdate_range('2000-01-03', periods=400)
        spy = pd.Series(100 * np.cumprod(np.full(400, 1.001)), index=days)
        good = pd.Series(50 * np.cumprod(np.full(400, 1.0005)), index=days)
        dev, hold = ('2000-01-03', str(days[299].date())), (str(days[300].date()), None)
        rules = {**option_indices.RULES, 'start_by': '2000-01-03'}
        self.assertTrue(option_indices.check_one(good, spy, dev, hold, rules)['usable'])
        gappy = good.drop(days[50:57])  # 7 missing SPY days in dev
        out = option_indices.check_one(gappy, spy, dev, hold, rules)
        self.assertFalse(out['usable'])
        self.assertEqual(out['windows']['dev']['longest_missing_run'], 7)
        late = good.loc[days[5]:]
        self.assertFalse(option_indices.check_one(late, spy, dev, hold, rules)['usable'])
        jump = good.copy()
        jump.iloc[100:] *= 1.2  # a 20% index print on a day SPY moved 0.1%
        out = option_indices.check_one(jump, spy, dev, hold, rules)
        self.assertFalse(out['usable'])
        self.assertEqual(out['windows']['dev']['lone_big_move_days'], [str(days[100].date())])

    def test_breakeven_is_linear_in_the_cost_drag(self):
        stats = {'sharpe': 0.8, 'vol': 0.10, 'turnover_per_year': 30.0}
        # mean 8%; SPY Sharpe 0.5 needs mean 5%: 3% of slack over 30 units/yr = 10 bp/unit more than the 5 charged
        self.assertAlmostEqual(option_indices.breakeven(stats, 0.5, 5.0), 15.0, places=9)


if __name__ == '__main__':
    unittest.main()
