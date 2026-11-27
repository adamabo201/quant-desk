import unittest

import numpy as np
import pandas as pd

from lab.trading import exits
from lab.research import backtest


def bars(o, h, l, c, cols=('A',)):
    idx = pd.bdate_range('2021-01-01', periods=len(c))
    frame = lambda x: pd.DataFrame(np.array(x, float).reshape(len(x), -1), idx, list(cols))
    return {'open': frame(o), 'high': frame(h), 'low': frame(l), 'close': frame(c)}


def flat_bars(closes, width=1.0):
    """Bars with open = previous close and a symmetric range, so ATR is known."""
    c = np.array(closes, float)
    o = np.r_[c[0], c[:-1]]
    return bars(o, np.maximum(o, c) + width, np.minimum(o, c) - width, c)


class LiveRule(unittest.TestCase):
    def test_fixed_stop_and_take_profit_levels(self):
        rule = exits.ExitRule(k=3, tp=6)
        pos = exits.start(100, '2026-01-02', entry_atr=2)
        self.assertEqual(exits.levels(rule, pos, atr=5), (94, 112))  # latest ATR ignored when fixed
        self.assertEqual(exits.evaluate(rule, pos, 2, 95).action, exits.HOLD)
        self.assertEqual(exits.evaluate(rule, pos, 2, 94).action, exits.STOP)
        self.assertEqual(exits.evaluate(rule, pos, 2, 112.5).action, exits.TAKE_PROFIT)

    def test_trailing_stop_follows_highest_close_and_is_never_looser_than_initial(self):
        rule = exits.ExitRule(k=2, trailing=True)
        pos = exits.start(100, '2026-01-02', entry_atr=2)
        for c in (103, 110, 105):
            pos = exits.roll(pos, c)
        self.assertEqual(pos.running_high, 110)
        self.assertEqual(exits.levels(rule, pos, atr=3)[0], 104)       # 110 - 2*3
        self.assertEqual(exits.levels(rule, pos, atr=10)[0], 96)       # floored at 100 - 2*2
        self.assertTrue(exits.evaluate(rule, pos, 3, 103.9).exit)
        self.assertFalse(exits.evaluate(rule, pos, 3, 104.1).exit)

    def test_no_take_profit_when_zero_and_nan_atr_never_triggers(self):
        rule = exits.ExitRule(k=3, tp=0)
        pos = exits.start(100, '2026-01-02', entry_atr=float('nan'))
        self.assertIsNone(exits.levels(rule, pos, float('nan'))[1])
        self.assertEqual(exits.evaluate(rule, pos, float('nan'), 1.0).action, exits.HOLD)
        self.assertEqual(exits.evaluate(rule, pos, 10.0, 69.0).action, exits.STOP)  # falls back to latest ATR

    def test_bar_fill_honours_gaps_and_assumes_stop_first(self):
        self.assertEqual(exits.bar_fill(95, 110, 90, 96, 89), ('stop', 90))       # gap down through stop
        self.assertEqual(exits.bar_fill(95, 110, 112, 115, 111), ('take_profit', 112))
        self.assertEqual(exits.bar_fill(95, 110, 100, 101, 94), ('stop', 95))
        self.assertEqual(exits.bar_fill(95, 110, 100, 111, 94), ('stop', 95))     # both touched
        self.assertEqual(exits.bar_fill(95, 110, 100, 111, 96), ('take_profit', 110))
        self.assertIsNone(exits.bar_fill(95, None, 100, 200, 96))

    def test_reentry_needs_a_signal_reset_or_the_cooloff(self):
        wait = exits.ExitRule(k=3)
        self.assertFalse(exits.may_reenter(wait, signal_reset=False, bars_since_exit=500))
        self.assertTrue(exits.may_reenter(wait, signal_reset=True, bars_since_exit=1))
        cool = exits.ExitRule(k=3, cooloff=5)
        self.assertFalse(exits.may_reenter(cool, False, 4))
        self.assertTrue(exits.may_reenter(cool, False, 5))

    def test_rule_from_config(self):
        self.assertIsNone(exits.ExitRule.from_config({'window': 150}))
        rule = exits.ExitRule.from_config({'window': 150, 'exit_k': 2, 'exit_trailing': True,
                                           'exit_tp': 0, 'exit_atr': 10, 'exit_trigger': 'intraday'})
        self.assertEqual(rule, exits.ExitRule(k=2, trailing=True, tp=None, atr_window=10, trigger='intraday'))
        self.assertEqual(exits.ExitRule.from_config({'exit_cooloff': 5}).cooloff, 5)
        with self.assertRaises(ValueError):
            exits.ExitRule(trigger='sometime')

    def test_atr_is_trailing_true_range(self):
        p = bars([10, 11, 12], [11, 13, 12.5], [9, 10, 11], [10, 12, 11])
        a = exits.atr(p['high'], p['low'], p['close'], 2)['A']
        self.assertTrue(np.isnan(a.iloc[0]))
        self.assertAlmostEqual(a.iloc[1], (2 + 3) / 2)
        self.assertAlmostEqual(a.iloc[2], (3 + 1.5) / 2)


class Recommended(unittest.TestCase):
    def test_recommended_rules_are_the_validated_selections(self):
        from lab.research import registry
        for sleeve, rule in exits.RECOMMENDED.items():
            state = registry.load_state(f'{sleeve}-atr-stop')
            self.assertIn('holdout', state, sleeve)
            if rule is None:
                continue
            self.assertEqual(state['verdict'], 'PASS', sleeve)
            self.assertEqual(exits.ExitRule.from_config(state['selected']), rule, sleeve)
            self.assertIs(exits.rule_for(sleeve), rule)
        self.assertIsNone(exits.rule_for('etf-sma-trend'))


class Overlay(unittest.TestCase):
    def setUp(self):
        # Quiet bars (ATR(3) = 2), entry decided at close 4 and filled at open 5 (100), so the
        # initial stop is 96. The price rises to 104, then drops to 95 on day 9.
        self.closes = [100] * 5 + [101, 102, 103, 104, 95, 94, 96, 97, 98]
        self.p = flat_bars(self.closes)
        idx = self.p['close'].index
        self.long = pd.DataFrame({'A': [0.0] * 4 + [1.0] * 10}, index=idx)

    def test_close_trigger_exits_next_open_and_stays_flat_until_signal_resets(self):
        rule = exits.ExitRule(k=2, atr_window=3)
        legs = exits.overlay(self.p, self.long, 'next_open', rule)
        self.assertEqual(list(legs.intraday['A'].iloc[4:10]), [0, 1, 1, 1, 1, 1])
        self.assertEqual(legs.intraday['A'].iloc[10], 0.0)         # close 9 (95) < 96: sold at open 10
        self.assertEqual(legs.overnight['A'].iloc[10], 1.0)        # held into that open
        self.assertTrue((legs.intraday['A'].iloc[10:] == 0).all())  # signal never reset
        signal = self.long.copy()
        signal.iloc[11] = 0.0                                      # reset, then a fresh entry at close 12
        legs = exits.overlay(self.p, signal, 'next_open', rule)
        self.assertEqual(list(legs.intraday['A'].iloc[10:]), [0, 0, 0, 1])
        # With a 2-bar cool-off the still-long strategy re-enters: decided at close 11.
        legs = exits.overlay(self.p, self.long, 'next_open', exits.ExitRule(k=2, atr_window=3, cooloff=2))
        self.assertEqual(list(legs.intraday['A'].iloc[10:]), [0, 0, 1, 1])

    def test_take_profit_and_trailing_stop(self):
        tp = exits.overlay(self.p, self.long, 'next_open', exits.ExitRule(k=2, tp=1.5, atr_window=3))
        self.assertEqual(list(tp.intraday['A'].iloc[5:9]), [1, 1, 1, 0])  # close 7 (103) >= 100 + 3
        trail = exits.overlay(self.p, self.long, 'next_open', exits.ExitRule(k=1, trailing=True, atr_window=3))
        # Chandelier k=1: close 8 = 104 -> stop 104 - ATR(8) = 101; close 9 = 95 exits at open 10.
        self.assertEqual(list(trail.intraday['A'].iloc[5:11]), [1, 1, 1, 1, 1, 0])

    def test_intraday_trigger_fills_at_stop_and_holds_nothing_overnight(self):
        rule = exits.ExitRule(k=2, atr_window=3, trigger='intraday')
        legs = exits.overlay(self.p, self.long, 'next_open', rule)
        r = backtest.run(self.p, legs, 'next_open', 0).daily['gross']
        day9 = self.p['close'].index[9]
        # Day 9 opens at 104 and trades down to 94: filled at the stop (96); nothing held after.
        self.assertAlmostEqual(legs.exit_price['A'].iloc[9], 96.0)
        self.assertAlmostEqual(r.loc[day9], 96 / 104 - 1)
        self.assertEqual(legs.overnight['A'].iloc[10], 0.0)
        self.assertTrue((r.loc[day9:].iloc[1:] == 0).all())

    def test_close_execution_enters_at_the_close(self):
        legs = exits.overlay(self.p, self.long, 'close', exits.ExitRule(k=2, atr_window=3))
        # Entry at close 4 (100, stop 96); close 9 breaks the stop and is sold at that close.
        self.assertEqual(legs.intraday['A'].iloc[9], 1.0)
        self.assertEqual(legs.overnight['A'].iloc[10], 0.0)

    def test_wide_stop_reproduces_the_base_strategy(self):
        rng = np.random.default_rng(1)
        c = 100 * np.cumprod(1 + rng.normal(0, 0.01, 300))
        p = flat_bars(c, 0.5)
        target = (p['close'] > p['close'].rolling(20).mean()).astype(float)
        base = backtest.run(p, target, 'next_open', 5).net
        for trigger in ('close', 'intraday'):
            legs = exits.overlay(p, target, 'next_open', exits.ExitRule(k=1e6, tp=None, trigger=trigger))
            pd.testing.assert_series_equal(backtest.run(p, legs, 'next_open', 5).net, base)

    def test_no_lookahead(self):
        rng = np.random.default_rng(2)
        c = 100 * np.cumprod(1 + rng.normal(0, 0.02, 200))
        p = flat_bars(c, 1.0)
        target = (p['close'] > p['close'].rolling(10).mean()).astype(float)
        rule = exits.ExitRule(k=1.5, trailing=True, tp=3, atr_window=5, trigger='intraday')
        full = exits.overlay(p, target, 'next_open', rule)
        cut = 120
        q = {k: v.copy() for k, v in p.items()}
        for k in q:
            q[k].iloc[cut + 1:] *= 0.5                     # change the future
        other = exits.overlay(q, target, 'next_open', rule)
        # Decisions through close `cut` (intraday leg through day cut+1) are unchanged.
        pd.testing.assert_frame_equal(full.intraday.iloc[:cut + 2], other.intraday.iloc[:cut + 2])
        pd.testing.assert_frame_equal(full.exit_price.iloc[:cut + 1], other.exit_price.iloc[:cut + 1])


if __name__ == '__main__':
    unittest.main()
