"""#3264: the look-ahead (truncation) and warm-up checks before a holdout, on synthetic fixtures only.

A leaky toy signal (``shift(-1)``, a centred rolling mean, a full-sample z-score) fails the truncation check; one
that depends on where the data begins (an expanding mean) fails the warm-up check; a clean trailing signal passes
both, including one rebalanced every 21 rows from the first row. develop records the check; a recorded failure
refuses the holdout before any data is loaded, and the check never writes a verdict.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import backtest, lookahead, registry


def panel(rows=1200, symbols=('AAA', 'BBB'), seed=7):
    index = pd.bdate_range('2015-01-01', periods=rows)
    rng = np.random.default_rng(seed)
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (rows, len(symbols))), axis=0)),
                         index=index, columns=list(symbols))
    return {'open': close.shift(1).fillna(close), 'high': close * 1.01, 'low': close * 0.99, 'close': close,
            'volume': close * 0 + 1e6}


def trend(p, window=50, rebalance=1):
    close = p['close']
    w = (close > close.rolling(window).mean()).astype(float) / close.shape[1]
    if rebalance > 1:
        keep = pd.Series(np.arange(len(w)) % rebalance == 0, index=w.index)
        w = w.where(keep, np.nan).ffill()
    return w


def peek(p):  # tomorrow's return decides today's weight
    return (p['close'].pct_change().shift(-1) > 0).astype(float)


def centred(p):
    close = p['close']
    return (close > close.rolling(21, center=True).mean()).astype(float)


def zscore(p):  # a full-sample normalisation
    close = p['close']
    return ((close - close.mean()) / close.std()).clip(-1, 1)


def expanding(p):  # no future bar, but anchored to the first one
    r = p['close'].pct_change()
    return (r.rolling(20).mean() > r.expanding().mean()).astype(float)


def legs_peek(p):
    w = peek(p)
    return backtest.Legs(overnight=w * 0, intraday=w)


def legs_same_bar_intraday(p):  # held from the open, decided on that day's close
    w = (p['close'] > p['open']).astype(float)
    return backtest.Legs(overnight=w * 0, intraday=w)


def legs_same_bar_overnight(p):  # held into the open of t, decided on the close of t
    w = (p['close'].pct_change() > 0).astype(float)
    return backtest.Legs(overnight=w, intraday=w * 0)


def legs_overnight_reads_the_open(p):  # held from the close of t-1, decided on the open of t
    w = (p['open'] > p['close'].shift(2)).astype(float)  # the fixture's open of t is the close of t-1
    return backtest.Legs(overnight=w, intraday=w * 0)


def legs_stop_reads_the_next_bar(p):  # a stop filled at tomorrow's low
    w = (p['open'] < p['close'].shift(1)).astype(float)
    return backtest.Legs(overnight=w * 0, intraday=w, exit_price=p['low'].shift(-1))


def legs_clean(p):  # gap fade: overnight on yesterday's close, intraday on today's open, a stop on today's low
    close, open_ = p['close'], p['open']
    on = (close.shift(1) > close.shift(2)).astype(float)
    intra = (open_ < close.shift(1)).astype(float)
    return backtest.Legs(overnight=on, intraday=intra, exit_price=p['low'])


WINDOW = ('2017-01-02', '2019-06-28')


class Checks(unittest.TestCase):
    def test_a_clean_trailing_signal_passes_both(self):
        record = lookahead.check(trend, panel(), WINDOW, {'window': 50})
        self.assertEqual(record['status'], 'pass', record)
        self.assertEqual(record['truncation']['max_gap'], 0.0)
        self.assertEqual(len(record['truncation']['dates']), lookahead.TRUNCATION_DATES)
        self.assertEqual(len(record['warmup']['starts']), 1)  # 1200 rows: only the shorter history fits

    def test_a_rebalance_calendar_keeps_its_phase(self):
        config = {'window': 50, 'rebalance': 21}
        record = lookahead.check(lambda p: trend(p, **config), panel(), WINDOW, config)
        self.assertEqual(record['status'], 'pass', record)
        self.assertEqual(record['warmup']['phase'], 21)
        # Without the phase the same signal differs after the warm-up: the calendar moved, not the indicator.
        moved = lookahead.warmup(lambda p: trend(p, **config), panel(), WINDOW, bars=504, phase=1)
        self.assertEqual(moved['status'], 'fail')

    def test_leaky_signals_fail_the_truncation_check(self):
        for fn in (peek, centred, zscore, legs_peek, legs_same_bar_intraday, legs_same_bar_overnight,
                   legs_overnight_reads_the_open, legs_stop_reads_the_next_bar):
            with self.subTest(signal=fn.__name__):
                record = lookahead.check(fn, panel(), WINDOW)
                self.assertEqual(record['status'], 'fail')
                self.assertEqual(record['truncation']['status'], 'fail')
                self.assertGreater(record['truncation']['mismatched_count'], 0)
                self.assertIn('truncation differs', lookahead.failure(record))

    def test_a_clean_leg_signal_passes_its_per_leg_cuts(self):
        record = lookahead.check(legs_clean, panel(), WINDOW)
        self.assertEqual(record['status'], 'pass', record)
        self.assertEqual(record['truncation']['cut'], lookahead.LEG_CUTS)

    def test_a_stop_filled_inside_its_own_bar_passes(self):
        def stop(p):  # long from the open, stopped at 1% under it, filled at the open on a gap through the stop
            w = (p['open'] < p['close'].shift(1)).astype(float)
            level = p['open'] * 0.99
            fill = level.where(p['low'] <= level).where(p['open'] > level, p['open'])
            return backtest.Legs(overnight=w * 0, intraday=w, exit_price=fill)
        p = panel()
        p['low'] = p['low'] * np.where(np.arange(len(p['low'])) % 7 == 0, 0.97, 1.0)[:, None]
        record = lookahead.truncation(stop, p, WINDOW)
        self.assertEqual(record['status'], 'pass', record)

    def test_a_start_dependent_signal_fails_the_warm_up_check(self):
        record = lookahead.check(expanding, panel(2000), ('2019-01-01', '2021-06-30'))
        self.assertEqual(record['truncation']['status'], 'pass')
        self.assertEqual(record['warmup']['status'], 'fail')
        self.assertEqual(len(record['warmup']['starts']), 2)  # 2000 rows: a shorter and a longer history
        self.assertEqual(record['status'], 'fail')
        self.assertIn('start-dependent', lookahead.failure(record))

    def test_a_dropped_row_is_a_missing_gap(self):
        record = lookahead.truncation(lambda p: trend(p).iloc[:-1], panel(), WINDOW)
        self.assertEqual((record['status'], record['max_gap']), ('fail', 'missing'))
        json.dumps(record, allow_nan=False)  # stored as JSON

    def test_what_cannot_run_is_unchecked_and_does_not_block(self):
        def broken(p):
            raise ValueError('needs an external series')
        short = lookahead.check(trend, panel(300), ('2015-06-01', '2016-01-29'))
        for record in (lookahead.check(broken, panel(), WINDOW), short):
            with self.subTest(record=record):
                self.assertEqual(record['status'], 'unchecked')
                self.assertTrue(record['reason'])
                self.assertIsNone(lookahead.failure(record))
        self.assertEqual(short['truncation']['status'], 'pass')
        self.assertIn('too short', short['warmup']['reason'])

    def test_a_cut_that_raises_never_hides_a_mismatch_found_at_another(self):
        full = panel()

        def peek_then_raise(p):  # leaks on every cut; cannot run on a cut ending in the window's second half
            if len(p['close']) < len(full['close']) and p['close'].index[-1] > pd.Timestamp('2018-06-01'):
                raise ValueError('needs a later series')
            return peek(p)
        record = lookahead.check(peek_then_raise, full, WINDOW)
        self.assertEqual((record['status'], record['truncation']['status']), ('fail', 'fail'), record)
        self.assertTrue(record['truncation']['errored'])
        self.assertTrue(all(cut['cut'] > '2018-06-01' for cut in record['truncation']['errored']))
        self.assertIn('truncation differs', lookahead.failure(record))

        long_panel = panel(2000)
        rows = len(long_panel['close'])

        def expanding_then_raise(p):  # start-dependent from both starts; the longer history cannot run
            if rows - 300 < len(p['close']) < rows:
                raise ValueError('cannot run from this start')
            return expanding(p)
        warm = lookahead.warmup(expanding_then_raise, long_panel, ('2019-01-01', '2021-06-30'))
        self.assertEqual(warm['status'], 'fail', warm)
        self.assertEqual(len(warm['errored']), 1)
        self.assertEqual(len(warm['starts']), 1)

    def test_a_cut_that_raises_without_a_mismatch_is_unchecked_and_named(self):
        full = panel()

        def trend_then_raise(p):
            if len(p['close']) < len(full['close']) and p['close'].index[-1] > pd.Timestamp('2018-06-01'):
                raise ValueError('needs a later series')
            return trend(p)
        record = lookahead.check(trend_then_raise, full, WINDOW, {'window': 50})
        self.assertEqual((record['status'], record['truncation']['status']), ('unchecked', 'unchecked'), record)
        self.assertIn('ValueError', record['truncation']['errored'][0]['error'])
        self.assertIn('truncation', record['reason'])
        self.assertIsNone(lookahead.failure(record))
        json.dumps(record, allow_nan=False)

    def test_warm_up_length_follows_the_longest_parameter(self):
        self.assertEqual(lookahead.warmup_bars({'window': 50, 'flag': True}), lookahead.WARMUP_BARS)
        self.assertEqual(lookahead.warmup_bars({'lookback': 600}), 1200)
        self.assertEqual(lookahead.rebalance_phase({'rebalance': 21, 'scale_rebalance': 5, 'rebalance_on': True}),
                         105)


class Registry(unittest.TestCase):
    """develop records the check of the selected configuration; holdout refuses a recorded failure."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        results = Path(tmp.name)
        prices = panel()
        for patcher in [patch.object(registry, 'RESULTS', results),
                        patch.object(registry, 'TRIALS', results / 'trials.jsonl'),
                        patch.object(registry.Experiment, 'prices', return_value=prices),
                        patch.dict(registry.STRATEGIES, la_clean=trend, la_peek=lambda p, window=1: peek(p)),
                        patch.dict(registry.EXECUTION, la_clean='next_open', la_peek='next_open'),
                        patch.dict('os.environ', HOLDOUT_REVIEW='#3264'),
                        # the synthetic DSRs are below 0.90; the develop-bar refusal is tested in
                        # tests/research/test_registry_holdout_refusal.py (#3621)
                        patch.object(registry, 'holdout_refusal', return_value=None)]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def experiment(self, strategy):
        exp = registry.Experiment(name='synthetic', hypothesis='offline fixture', strategy=strategy,
                                  universe=['AAA', 'BBB'], benchmark='AAA', dev=WINDOW, holdout=('2019-07-01', None),
                                  grid={'window': [20, 50]}, promotion=registry.DEFAULT_PROMOTION.copy())
        patcher = patch.object(registry.Experiment, 'load', return_value=exp)
        patcher.start()
        self.addCleanup(patcher.stop)
        return exp

    def test_develop_records_a_pass_and_the_holdout_runs(self):
        self.experiment('la_clean')
        state = registry.develop('synthetic')
        look = state['dev_lookahead']
        self.assertEqual((look['status'], look['config']), ('pass', state['selected']))
        self.assertEqual(registry.load_state('synthetic')['dev_lookahead']['status'], 'pass')
        self.assertEqual(registry.holdout('synthetic')['holdout']['lookahead']['status'], 'pass')

    def test_a_leaky_strategy_is_refused_its_holdout(self):
        self.experiment('la_peek')
        state = registry.develop('synthetic')
        self.assertEqual(state['dev_lookahead']['status'], 'fail')
        self.assertNotIn('verdict', state)  # the check writes no verdict
        with patch.object(registry.Experiment, 'prices', side_effect=AssertionError('no data is loaded')):
            for force in (False, True):
                with self.subTest(force=force), self.assertRaisesRegex(SystemExit, 'look-ahead check'):
                    registry.holdout('synthetic', force)
        self.assertNotIn('holdout', registry.load_state('synthetic'))

    def test_a_holdout_without_a_record_runs_the_check_first(self):
        for strategy, refused in (('la_peek', True), ('la_clean', False)):
            with self.subTest(strategy=strategy):
                self.experiment(strategy)
                state = registry.develop('synthetic')
                state.pop('dev_lookahead')  # developed before #3264
                state.pop('holdout', None)
                registry._save_state('synthetic', state)
                if refused:
                    with self.assertRaisesRegex(SystemExit, 'look-ahead check'):
                        registry.holdout('synthetic')
                    self.assertNotIn('holdout', registry.load_state('synthetic'))
                else:
                    held = registry.holdout('synthetic')['holdout']
                    self.assertEqual(held['lookahead']['status'], 'pass')

    def test_the_read_only_audit_writes_nothing(self):
        self.experiment('la_peek')
        registry.develop('synthetic')
        before = registry._state_path('synthetic').read_bytes()
        self.assertEqual(registry.lookahead_record('synthetic')['status'], 'fail')
        self.assertEqual(registry._state_path('synthetic').read_bytes(), before)


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
