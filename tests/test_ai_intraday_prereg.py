"""W6a: the AI same-day news sleeve's pre-registration (lab/experiments/ai-intraday-news.toml) loads through the
registry's own loader, stays a forward study (no backtest, no trial rows, never live, never PASS), and its scorecard
reads 'insufficient' until the pre-registered 400 ideas."""
import hashlib
import math
import re
import tomllib
import unittest

from lab.research import registry
from lab.research.studies import ai_intraday_news as study

NAME = 'ai-intraday-news'
PAIRED_OK = {'chase-the-tape': (12.0, 1.5), 'spy-open-momentum': (18.0, 2.1)}


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


class PreRegistration(unittest.TestCase):
    def setUp(self):
        self.exp = registry.Experiment.load(NAME)
        self.raw = tomllib.loads((registry.EXPERIMENTS / f'{NAME}.toml').read_text())

    def test_loads_as_a_forward_study_that_never_trades_through_the_gate(self):
        e = self.exp
        self.assertEqual((e.kind, e.study, e.live, e.instrument), ('forward_study', 'ai_intraday_news', False, 'spot'))
        self.assertIs(self.raw['live'], False)  # written out: Experiment.live defaults to True
        self.assertNotIn('promotion', self.raw)  # no gate override; the scorecard bars live in [fixed.scorecard]
        self.assertNotIn('grid', self.raw)  # one pre-registered rule, no configurations to select among
        self.assertEqual((e.dev, e.holdout), (('none', 'none'), ('2026-10-05', None)))

    def test_the_hypothesis_is_one_sentence_naming_the_effect_and_the_papers(self):
        h = self.exp.hypothesis
        self.assertEqual(h.count('. '), 0)
        self.assertTrue(h.endswith('.'))
        for words in ('post-news continuation', 'under-react', 'Jiang, Li & Wang 2021', 'Chan 2003',
                      'chase-the-tape', 'SPY-open-momentum', 'after stressed costs'):
            self.assertIn(words, h)

    def test_universe_is_the_analysts_whitelist_frozen_sorted_and_unique(self):
        u = self.exp.universe
        self.assertEqual(u, sorted(set(u)))
        self.assertEqual(len(u), 137)
        self.assertTrue(all(re.fullmatch(r'[A-Z]{1,5}', s) for s in u))
        self.assertTrue({'SPY', 'NVDA', 'TSLA', 'QQQ'} <= set(u))

    def test_baselines_are_named_and_share_the_ideas_minutes_and_costs(self):
        self.assertEqual((self.exp.benchmark, self.exp.report_benchmarks), ('chase-the-tape', ['spy-open-momentum']))
        base = self.exp.fixed['baselines']
        self.assertEqual(set(study.BASELINES) | {'pricing', 'comparison'}, set(base))
        self.assertIn('previous session', base['chase-the-tape'])
        self.assertIn('09:30 opening print', base['spy-open-momentum'])
        self.assertIn("idea's own entry and exit minutes", base['pricing'])
        self.assertIn('same per-side stress', base['pricing'])
        self.assertIn('paired per idea', base['comparison'])

    def test_costs_are_the_fills_plus_the_stressed_floor_or_the_spread(self):
        from lab.trading import live
        f = self.exp.fixed
        self.assertEqual(f['cost_floor_bps_per_side'], live.AI_COST_BPS)  # the sleeve's own stress, not a lower one
        self.assertEqual(self.exp.stress_cost_bps, live.AI_COST_BPS['stock'])
        for words in ('paper fills', 'half-spread', 'larger of', 'borrow', 'registry.BORROW'):
            self.assertIn(words, f['cost_model'])

    def test_session_rules_follow_the_program(self):
        f = self.exp.fixed
        self.assertEqual((f['entry_cutoff_before_close_min'], f['flatten_before_close_min'], f['latest_flatten_et']),
                         (90, 10, '15:50'))
        self.assertEqual(16 * 60 - f['entry_cutoff_before_close_min'], 14 * 60 + 30)  # 14:30 ET on a normal day (6c)
        self.assertEqual(13 * 60 - f['entry_cutoff_before_close_min'], 11 * 60 + 30)  # 11:30 ET on a 13:00 early close
        self.assertIn('lab/nyse_calendar.py', f['session'])  # the frozen pre-registration's words (reorg C5 keeps them)
        self.assertIn('regular-hours', f['flatten'])

    def test_the_bars_are_explicit_and_400_ideas_is_the_power_arithmetic(self):
        b = study.bars()
        self.assertEqual(tuple(b['states']), study.STATES)
        self.assertEqual((b['min_ideas'], b['promising_mean_bp'], b['promising_t']), (400, 20.0, 2.0))
        self.assertEqual(study.ideas_needed(b['promising_mean_bp'], b['assumed_sd_bp'], b['promising_t']), b['min_ideas'])
        self.assertEqual((b['early_stop_min_ideas'], b['early_stop_t'], b['kill_drawdown']), (100, -2.0, -0.15))
        self.assertGreaterEqual(b['baseline_paired_t'], 1.0)
        self.assertIn('insufficient', b['insufficient'] + self.exp.notes)

    def test_the_scorecards_words_can_never_read_as_a_gate_verdict(self):
        self.assertFalse(set(study.STATES) & set(registry.STUDY_VERDICT))
        self.assertFalse(set(study.STATES) & {'PASS', 'INCUBATE', 'FAIL'})


class NoBacktestNoTrials(unittest.TestCase):
    def test_no_trial_rows_no_results_and_develop_refuses_it(self):
        trials = _digest(registry.TRIALS)
        self.assertEqual(registry.trial_count(NAME), 0)
        self.assertEqual(registry.load_state(NAME), {})  # no results/ai-intraday-news.json
        self.assertFalse((registry.RESULTS / f'{study.EXPERIMENT}.json').exists())
        with self.assertRaises(SystemExit):
            registry.develop(NAME)  # a forward study has no development window to run
        self.assertEqual(_digest(registry.TRIALS), trials)

    def test_the_leaderboard_row_is_not_run_and_lab_live_never_trades_it(self):
        from lab.trading import live
        row = registry.study_row(registry.Experiment.load(NAME))
        self.assertEqual((row['verdict'], row['trials'], row['live'], row['kind']), ('NOT_RUN', 0, False, 'forward_study'))
        self.assertNotIn(NAME, [e.name for e in live.passing()])


class Reading(unittest.TestCase):
    def test_insufficient_until_400_ideas_over_50_sessions_however_good(self):
        self.assertEqual(study.reading(0, 0, math.nan, math.nan, {})[0], 'insufficient')
        state, why = study.reading(399, 120, 80.0, 5.0, PAIRED_OK)
        self.assertEqual((state, why), ('insufficient', ['399 of 400 scored ideas over 120 of 50 sessions']))
        self.assertEqual(study.reading(500, 49, 80.0, 5.0, PAIRED_OK)[0], 'insufficient')  # a burst of ideas

    def test_promising_needs_the_mean_the_t_and_both_baselines_at_the_look(self):
        self.assertEqual(study.reading(400, 50, 20.0, 2.0, PAIRED_OK)[0], 'promising')
        for mean, t, paired in ((19.9, 2.5, PAIRED_OK), (25.0, 1.99, PAIRED_OK),
                                (25.0, 2.5, {**PAIRED_OK, 'chase-the-tape': (0.0, 3.0)}),
                                (25.0, 2.5, {**PAIRED_OK, 'spy-open-momentum': (5.0, 0.99)}),
                                (25.0, 2.5, {'chase-the-tape': (5.0, 1.2)}),  # a missing baseline never passes
                                (math.inf, math.inf, PAIRED_OK), (None, 2.5, PAIRED_OK)):
            with self.subTest(mean=mean, t=t, paired=paired):
                state, why = study.reading(400, 50, mean, t, paired)
                self.assertEqual((state, why[0]), ('stop', 'the look at 400 is not promising'))

    def test_stops_on_the_kill_or_a_significant_early_loss(self):
        self.assertEqual(study.reading(10, 3, 50.0, 3.0, PAIRED_OK, killed=True)[0], 'stop')
        self.assertEqual(study.reading(100, 30, -15.0, -2.0, {})[0], 'stop')
        self.assertEqual(study.reading(99, 30, -15.0, -3.0, {})[0], 'insufficient')  # too early to stop
        self.assertEqual(study.reading(150, 30, -15.0, -1.9, {})[0], 'insufficient')  # not significant
        self.assertEqual(study.reading(150, 30, math.nan, math.nan, {})[0], 'insufficient')


if __name__ == '__main__':
    unittest.main()
