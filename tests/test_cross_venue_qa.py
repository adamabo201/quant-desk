"""QA regression tests for the cross-venue studies (research/cross-venue-edges).

* Funding-print bucketing and trailing means: a print only reaches a decision once it is stamped at or
  before that decision; moving a print one bucket later never changes an earlier decision.
* Selection never sees the holdout: each study's ``main`` is run twice on synthetic data that differs
  only inside the holdout window; the selected configuration, the appended dev trials and the dev DSR
  must be identical, while the holdout result must differ (so the perturbation was seen).
* DVOL is used only after its hourly bar has closed.
"""
import json
import math
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import registry
from lab.research.studies import funding_carry as fc
from lab.research.studies import funding_spread as fs
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd


def _prints(days: int, start='2024-01-01', offset_ms=5, seed=0) -> pd.Series:
    """8-hourly funding prints stamped a few ms after 00:00, 08:00 and 16:00 UTC (like Binance)."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days * 3, freq='8h') + pd.Timedelta(milliseconds=offset_ms)
    return pd.Series(rng.normal(0.0001, 0.0002, len(idx)), index=idx)


class FundingPrintShiftNoLookahead(unittest.TestCase):
    """The signal at decision D (00:00 UTC) may use only prints stamped <= D (the spec's rule)."""

    def setUp(self):
        self.prints = _prints(30)
        self.days = pd.date_range('2023-12-31', '2024-01-31', freq='D')

    def _sig(self, prints, lookback=3):
        return fc.signal(xd.daily_funding(prints).reindex(self.days), lookback)

    def test_truncating_future_prints_never_changes_a_decision(self):
        full = self._sig(self.prints)
        for d in self.days[3:-1]:
            known = self.prints[self.prints.index.round('min') <= d]  # stamped at or before the decision
            trunc = self._sig(known)
            a, b = full.loc[d], trunc.loc[d]
            self.assertTrue((math.isnan(a) and math.isnan(b)) or abs(a - b) < 1e-15, (d, a, b))

    def test_shifting_a_print_one_bucket_later_removes_it_from_that_decision_only(self):
        d = pd.Timestamp('2024-01-10')
        at_decision = self.prints.index[(self.prints.index >= d) & (self.prints.index < d + pd.Timedelta(minutes=1))][0]
        moved = self.prints.copy()
        moved.index = moved.index.where(moved.index != at_decision, at_decision + pd.Timedelta(hours=8))
        moved = moved.groupby(level=0).sum()  # lands on the 08:00 print of the same day
        base, alt = self._sig(self.prints), self._sig(moved)
        pd.testing.assert_series_equal(base.loc[:d - pd.Timedelta(days=1)], alt.loc[:d - pd.Timedelta(days=1)])
        # the print stamped D 00:00:00.005 is part of decision D; one bucket later it is not
        self.assertNotAlmostEqual(base.loc[d], alt.loc[d], places=12)
        expected = xd.daily_funding(self.prints).loc[d - pd.Timedelta(days=3):d - pd.Timedelta(days=1)].mean() * 365
        self.assertAlmostEqual(base.loc[d], expected, places=12)

    def test_print_one_minute_after_the_decision_is_not_used(self):
        d = pd.Timestamp('2024-01-10')
        extra = pd.Series([0.05], index=[d + pd.Timedelta(minutes=1)])
        base = self._sig(self.prints)
        alt = self._sig(pd.concat([self.prints, extra]).groupby(level=0).sum())
        self.assertAlmostEqual(base.loc[d], alt.loc[d], places=15)          # not known at D 00:00
        self.assertGreater(alt.loc[d + pd.Timedelta(days=1)], base.loc[d + pd.Timedelta(days=1)])  # known at D+1

    def test_hyperliquid_hourly_prints_with_ms_offsets_bucket_like_the_cex(self):
        idx = pd.date_range('2024-01-01 01:00', '2024-01-03 00:00', freq='h') + pd.Timedelta(milliseconds=48)
        p = pd.Series(0.00001, index=idx)
        d = xd.daily_funding(p)
        self.assertEqual(list(d.index), [pd.Timestamp('2024-01-01'), pd.Timestamp('2024-01-02')])
        self.assertAlmostEqual(d.iloc[0], 24 * 0.00001)
        self.assertAlmostEqual(d.iloc[1], 24 * 0.00001)

    def test_sleeve_positions_before_a_shifted_print_are_unchanged(self):
        days = pd.date_range('2024-01-01', '2024-01-29', freq='D')
        px = pd.Series(100.0, index=pd.date_range('2024-01-01', '2024-01-30', freq='D'))
        rule = {'rule': 'filter', 'lookback_days': 3, 'enter_apr': 0.0, 'reverse': True}
        prints = _prints(30, seed=4)
        d = pd.Timestamp('2024-01-15')
        at = prints.index[(prints.index >= d) & (prints.index < d + pd.Timedelta(minutes=1))][0]
        big = prints.copy()
        big.loc[at] = -0.05                                      # stamped D 00:00:00.005: bucket D-1
        later = big.copy()
        later.index = later.index.where(later.index != at, at + pd.Timedelta(days=1))  # one bucket later: bucket D
        later = later.groupby(level=0).sum()
        a = fc.simulate_sleeve(xd.daily_funding(big).reindex(days), px, px, rule, 0.0, 0.0, 0.1, days[0])
        b = fc.simulate_sleeve(xd.daily_funding(later).reindex(days), px, px, rule, 0.0, 0.0, 0.1, days[0])
        # decisions up to and including D-1 cannot know either print: identical
        pd.testing.assert_series_equal(a['pos'].loc[:d - pd.Timedelta(days=1)], b['pos'].loc[:d - pd.Timedelta(days=1)])
        # returns before D-1 are identical (day D-1 earns bucket D-1, which differs by construction)
        pd.testing.assert_frame_equal(a.loc[:d - pd.Timedelta(days=2)], b.loc[:d - pd.Timedelta(days=2)])
        self.assertNotEqual(a['pos'].loc[d], b['pos'].loc[d])    # decision D sees the print only in `a`

    def test_spread_trailing_mean_ignores_the_current_and_later_buckets(self):
        days = pd.date_range('2024-01-01', periods=20, freq='D')
        rng = np.random.default_rng(7)
        f = pd.DataFrame({'a': rng.normal(0, 1e-4, 20), 'b': rng.normal(0, 1e-4, 20)}, index=days)
        base = fs.trailing(f, 7)
        for i in range(8, 20):
            g = f.copy()
            g.iloc[i:] = 1.0
            pd.testing.assert_frame_equal(base.iloc[:i + 1], fs.trailing(g, 7).iloc[:i + 1])


class DvolNoLookahead(unittest.TestCase):
    def test_hourly_dvol_is_used_only_after_its_hour_closes(self):
        from lab.research.studies import kalshi_crypto_vol as kv
        idx = pd.date_range('2026-08-01 00:00', periods=5, freq='h')
        dv = pd.Series([50.0, 60.0, 70.0, 80.0, 90.0], index=idx)
        t = int(pd.Timestamp('2026-08-01 02:30').timestamp())   # the 02:00 bar is still open
        self.assertAlmostEqual(kv.dvol_sigma(dv, t), 60.0 / 100 / math.sqrt(525600))
        t_close = int(pd.Timestamp('2026-08-01 03:00').timestamp())
        self.assertAlmostEqual(kv.dvol_sigma(dv, t_close), 70.0 / 100 / math.sqrt(525600))


# ---------------------------------------------------------------- selection never sees the holdout

# A fixed clean checkout: the git reads behind trial provenance time out under a loaded parallel suite (#2663, #2828),
# so one of two compared runs would record ``code_commit: None`` and the comparison would test git, not the holdout.
_PINNED = ('0' * 40, 'pinned')


def _provenance_patches():
    return [mock.patch.object(registry, '_checkout_provenance', lambda: _PINNED),
            mock.patch.object(registry, '_LOADED_PROVENANCE', _PINNED)]


class _Sandbox:
    """Redirect results and trials to a temp dir, pin provenance and stub network calls for a study's main()."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.trials = tmp / 'trials.jsonl'

    def patches(self, btc: pd.Series):
        return [*_provenance_patches(),
                mock.patch.object(xc, 'RESULTS', self.tmp), mock.patch.object(xc, 'TRIALS', self.trials),
                mock.patch.object(registry, 'TRIALS', self.trials),
                mock.patch.object(xc, 'cash_rate', lambda *a: None),
                mock.patch.object(xd, 'snapshot', lambda *a, **k: {'at': 'test'}),
                mock.patch.object(xd, 'daily_close', lambda *a, **k: btc)]


def _dev_trials(path: Path) -> list[dict]:
    return [{k: v for k, v in json.loads(line).items() if k != 'at'} for line in path.read_text().splitlines()]


def _run_twice(module, make_data, btc, coins=None):
    out = []
    for perturb in (False, True):
        with tempfile.TemporaryDirectory() as d, ExitStack() as st:
            box = _Sandbox(Path(d))
            for p in box.patches(btc):
                st.enter_context(p)
            st.enter_context(mock.patch.object(module, 'load', lambda p=perturb: make_data(p)))
            st.enter_context(mock.patch('builtins.print'))
            if coins:
                st.enter_context(mock.patch.object(module, 'COINS', coins))
            module.main(['--holdout'])
            res = json.loads((Path(d) / f'{module.STUDY}.json').read_text())
            out.append((res, _dev_trials(box.trials)))
    return out


def _btc(start='2021-11-01', end='2026-09-26'):
    idx = pd.date_range(start, end, freq='D')
    return pd.Series(30000 * np.exp(np.cumsum(np.random.default_rng(11).normal(0, 0.03, len(idx)))), index=idx)


HOLD0 = pd.Timestamp(fc.HOLD[0])


class CarrySelectionIgnoresHoldout(unittest.TestCase):
    def _data(self, perturb: bool) -> dict:
        days = pd.date_range('2023-01-01', '2026-09-26', freq='D')
        out = {}
        for vi, v in enumerate(fc.VENUES):
            rng = np.random.default_rng(100 + vi)
            coins = {}
            for c in fc.COINS:
                f = pd.Series(rng.normal(0.0002 + 0.0001 * vi, 0.0004, len(days)), index=days)
                spot = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.02, len(days)))), index=days)
                perp = spot * (1 + rng.normal(0, 0.0005, len(days)))
                if perturb:  # holdout only: flip which venue pays, and move holdout prices
                    f.loc[HOLD0:] = 0.003 if v == 'binance' else -0.003
                    spot.loc[HOLD0 + pd.Timedelta(days=1):] *= 1.3
                coins[c] = {'f': f, 'spot': spot, 'perp': perp, 'first_full_day': days[0] + pd.Timedelta(days=1), 'prints': len(f) * 3}
            out[v] = {'coins': coins, 'start': days[0] + pd.Timedelta(days=1)}
        return out

    def test_selection_trials_and_dsr_do_not_depend_on_holdout_data(self):
        (a, ta), (b, tb) = _run_twice(fc, self._data, _btc())
        self.assertEqual(a['selected'], b['selected'])
        self.assertEqual(a['dev_dsr'], b['dev_dsr'])
        self.assertEqual(ta, tb)                                 # the 36 appended dev trials are identical
        self.assertEqual(len(ta), 36)
        self.assertTrue(all(t['end'] == fc.DEV[1] for t in ta))
        self.assertNotEqual(a['holdout']['selected']['ann_return'], b['holdout']['selected']['ann_return'])
        self.assertFalse(a['contaminated'])


class SpreadSelectionIgnoresHoldout(unittest.TestCase):
    def _data(self, perturb: bool) -> dict:
        days = pd.date_range('2023-01-01', '2026-09-26', freq='D')
        out = {}
        for ci, c in enumerate(fs.COINS):
            rng = np.random.default_rng(200 + ci)
            f, px = {}, {}
            base = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, len(days))))
            for vi, v in enumerate(fs.VENUE_SETS['cex3+hyperliquid']):
                f[v] = pd.Series(rng.normal(0.0001 * vi, 0.0004, len(days)), index=days)
                px[v] = pd.Series(base * (1 + rng.normal(0, 0.0005, len(days))), index=days)
                if perturb:
                    f[v].loc[HOLD0:] = 0.004 * (-1) ** vi
                    px[v].loc[HOLD0 + pd.Timedelta(days=1):] *= 1 + 0.01 * vi
            start = {v: days[0] + pd.Timedelta(days=1) for v in f}
            out[c] = {'f': pd.DataFrame(f), 'px': pd.DataFrame(px), 'start': start}
        return out

    def test_selection_trials_and_dsr_do_not_depend_on_holdout_data(self):
        (a, ta), (b, tb) = _run_twice(fs, self._data, _btc(), coins=('BTC',))  # one coin keeps the test fast
        self.assertEqual(a['selected'], b['selected'])
        self.assertEqual(a['dev_dsr'], b['dev_dsr'])
        self.assertEqual(ta, tb)
        self.assertEqual(len(ta), 8)
        self.assertNotEqual(a['holdout']['selected']['ann_return'], b['holdout']['selected']['ann_return'])


class DislocationSelectionIgnoresHoldout(unittest.TestCase):
    def _load(self, perturb: bool):
        from lab.research.studies import xvenue_dislocation as xv
        start = pd.Timestamp(xv.WINDOW[0]) - pd.Timedelta(days=1)
        grid = pd.date_range(start, xv.WINDOW[1], freq='5min', inclusive='left')
        hold0 = pd.Timestamp(xv.HOLD[0]) + pd.Timedelta(days=1)

        def load_market(coin, market):
            rng = np.random.default_rng({'spot': 1, 'perp': 2}[market] * 10 + len(coin))
            closes = {v: pd.Series(100.0 * (1 + rng.normal(0, 1e-5, len(grid))), index=grid) for v in xv.VENUES[market]}
            a = xv.VENUES[market][0]
            # dev: 40 persistent 3% gaps on venue a, one per day at noon
            for day in pd.date_range(xv.DEV[0], periods=40, freq='D'):
                i = grid.get_loc(day + pd.Timedelta(hours=12))
                closes[a].iloc[i:i + 4] *= 1.03
            if perturb:  # holdout only: gaps that revert before the fill (all losers)
                for day in pd.date_range(hold0, periods=30, freq='D'):
                    i = grid.get_loc(day + pd.Timedelta(hours=12))
                    closes[a].iloc[i] *= 1.05
            c = pd.DataFrame(closes)
            return c, pd.DataFrame(1e6, index=grid, columns=c.columns)
        return load_market

    def test_selection_and_dev_trials_do_not_depend_on_holdout_data(self):
        from lab.research.studies import xvenue_dislocation as xv
        out = []
        for perturb in (False, True):
            with tempfile.TemporaryDirectory() as d, ExitStack() as st:
                box = _Sandbox(Path(d))
                for p in (*_provenance_patches(),
                          mock.patch.object(xc, 'RESULTS', box.tmp), mock.patch.object(xc, 'TRIALS', box.trials),
                          mock.patch.object(registry, 'TRIALS', box.trials),
                          mock.patch.object(xv, 'load_market', self._load(perturb)),
                          mock.patch.object(xv, 'COINS', ('BTC',)), mock.patch('builtins.print')):
                    st.enter_context(p)
                xv.main(['--holdout'])
                out.append((json.loads((Path(d) / f'{xv.STUDY}.json').read_text()), _dev_trials(box.trials)))
        (a, ta), (b, tb) = out
        self.assertEqual(a['rules']['selected'], b['rules']['selected'])
        self.assertEqual(a['dev_grid'], b['dev_grid'])
        self.assertEqual(ta, tb)
        self.assertEqual(len(ta), 12)
        self.assertGreater(a['selected_stats']['trades'], 0)
        self.assertNotEqual(a['holdout']['grid_diagnostic'], b['holdout']['grid_diagnostic'])


class SandboxProvenance(unittest.TestCase):
    def test_a_failing_git_read_in_one_run_leaves_the_trial_stamp_unchanged(self):
        """The holdout-independence runs compare trial rows; a git timeout in one run must not change them."""
        with ExitStack() as st:
            for p in _provenance_patches():
                st.enter_context(p)
            calm = registry.trial_fingerprints('sha256:x', registry.provenance_start())
            st.enter_context(mock.patch('subprocess.run', side_effect=subprocess.TimeoutExpired('git', 2)))
            loaded = registry.trial_fingerprints('sha256:x', registry.provenance_start())
        self.assertEqual(calm, loaded)
        self.assertEqual(calm['input_provenance'], 'pinned')


class PassingExcludesStudies(unittest.TestCase):
    def test_even_a_faked_pass_state_never_reaches_the_alpaca_trader(self):
        """live.passing() needs live = true and instrument = spot; all four specs are live = false."""
        from lab.trading import live
        names = ('perp-funding-carry', 'cross-venue-funding-spread', 'cross-venue-dislocation', 'kalshi-crypto-vol-fair')
        real_load = registry.load_state
        fake = {'verdict': 'PASS', 'selected': {}, 'holdout': {'stress': {'sharpe': 5.0}}}
        with mock.patch.object(registry, 'load_state', lambda n: fake if n in names else real_load(n)):
            got = {e.name for e in live.passing()}
        for n in names:
            self.assertNotIn(n, got)
            exp = registry.Experiment.load(n)
            self.assertFalse(exp.live)


if __name__ == '__main__':
    unittest.main()
