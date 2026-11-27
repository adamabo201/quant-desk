"""#2099: the study writers stamp their trial rows through ``registry.append_trials``, so a study re-run on identical
inputs counts once and a changed input, a changed or dirty checkout, or an unhashable input still counts.

Every write goes to a temp file; the checkout identity is patched, never read from git; no study loads real data.
"""
import ast
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import registry
from lab.paths import STUDIES  # #2231: one home for the studies folder (lab/research/studies since C11)
from lab.research.studies import (kalshi_long_horizon, kalshi_maker, kalshi_poly_gap, kalshi_weather_lag, polymarket_favourite,
                         polymarket_ladder, polymarket_maker, polymarket_negrisk, polymarket_smart_money,
                         tokenized_equity_weekend_lead)
from lab.research.studies import xvenue_common as xc

COMMIT = 'b' * 40
PINNED = (COMMIT, 'pinned')
DIRTY = (None, 'dirty')


def frame(bump: float = 0.0, days: int = 10) -> pd.DataFrame:
    idx = pd.date_range('2024-01-01', periods=days)
    return pd.DataFrame({'close': np.arange(days, dtype=float) + bump, 'name': [f'm{i}' for i in range(days)]},
                        index=idx)


class GridRow(dict):
    """A grid row with every key a study writer indexes (``g[k]``); ``g.get`` stays None for the optional ones."""
    def __missing__(self, key):
        return 1


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.trials = Path(tmp.name) / 'trials.jsonl'
        self.trials.write_text('{"experiment": "earlier", "keep": true}\n')
        self.pin(PINNED)

    def pin(self, checkout):
        for p in (patch.object(registry, '_LOADED_PROVENANCE', checkout),
                  patch.object(registry, '_checkout_provenance', return_value=checkout),
                  patch.object(registry, 'TRIALS', self.trials)):
            p.start()
            self.addCleanup(p.stop)

    def rows(self, experiment):
        return [json.loads(line) for line in self.trials.read_text().splitlines()
                if json.loads(line).get('experiment') == experiment]

    def count(self, experiment):
        return len(registry.distinct_trials(self.rows(experiment)))


class InputFingerprint(unittest.TestCase):
    def test_identical_inputs_match_and_any_change_differs(self):
        base = registry.input_fingerprint({'f': frame(), 'meta': {'n': 1, 'when': pd.Timestamp('2024-01-01')}})
        self.assertTrue(base.startswith('sha256:'))
        self.assertEqual(base, registry.input_fingerprint({'f': frame(), 'meta': {'n': 1, 'when': pd.Timestamp('2024-01-01')}}))
        changed = frame()
        changed.iloc[3, 0] += 1e-9
        self.assertNotEqual(base, registry.input_fingerprint({'f': changed, 'meta': {'n': 1, 'when': pd.Timestamp('2024-01-01')}}))
        self.assertNotEqual(base, registry.input_fingerprint({'f': frame(), 'meta': {'n': 2, 'when': pd.Timestamp('2024-01-01')}}))
        with patch.object(registry.data, 'DATA_VERSION', 'other'):
            self.assertNotEqual(base, registry.input_fingerprint({'f': frame(), 'meta': {'n': 1, 'when': pd.Timestamp('2024-01-01')}}))

    def test_through_ignores_rows_after_the_window_only(self):
        late, early = frame(), frame()
        late.iloc[-1, 0] += 5      # 2024-01-10, after the window
        early.iloc[2, 0] += 5      # 2024-01-03, inside it
        fp = registry.input_fingerprint({'f': frame()}, through='2024-01-05')
        self.assertEqual(fp, registry.input_fingerprint({'f': late}, through='2024-01-05'))
        self.assertNotEqual(fp, registry.input_fingerprint({'f': early}, through='2024-01-05'))
        self.assertNotEqual(fp, registry.input_fingerprint({'f': late}))
        utc = frame().tz_localize('UTC')
        self.assertIsNotNone(registry.input_fingerprint({'f': utc}, through='2024-01-05'))

    def test_files_arrays_and_nonfinite_values_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / 'tape.parquet'
            f.write_bytes(b'abc')
            fp = registry.input_fingerprint({'tape': f, 'a': np.arange(3), 'x': float('nan')})
            self.assertEqual(fp, registry.input_fingerprint({'tape': f, 'a': np.arange(3), 'x': float('nan')}))
            f.write_bytes(b'abd')
            self.assertNotEqual(fp, registry.input_fingerprint({'tape': f, 'a': np.arange(3), 'x': float('nan')}))
        self.assertIsNotNone(fp)

    def test_an_unhashable_input_gives_null(self):
        self.assertIsNone(registry.input_fingerprint({'obj': object()}))
        self.assertIsNone(registry.input_fingerprint({'f': frame()}, through='not a date'))  # counts, never crashes


class StampWins(Base):
    def test_a_rows_own_commit_never_passes_for_a_pinned_one(self):
        self.pin(DIRTY)
        registry.append_trials([{'experiment': 'x', 'config': {}, 'sharpe': 1.0, 'code_commit': 'c' * 40,
                                 'data_fingerprint': 'sha256:own'}], 'sha256:data', path=self.trials)
        row = self.rows('x')[0]
        self.assertEqual((row['code_commit'], row['input_provenance'], row['data_fingerprint']),
                         (None, 'dirty', 'sha256:data'))

    def test_existing_rows_stay_byte_identical(self):
        before = self.trials.read_text()
        registry.append_trials([{'experiment': 'x', 'config': {}, 'sharpe': 1.0}], 'sha256:data', path=self.trials)
        self.assertTrue(self.trials.read_text().startswith(before))


class CrossVenueWriter(Base):
    """``xvenue_common.append_trials``: binance/okx basis, funding carry/spread/xs, intraday momentum, kalshi crypto
    vol, dislocation, HL carry shadow."""
    def write(self, inputs, provenance=PINNED):
        with patch.object(xc, 'TRIALS', self.trials):
            xc.append_trials('xv', [{'config': {'k': 1}, 'sharpe': 0.5, 'sr_per_period': np.float64(0.03)},
                                    {'config': {'k': 2}, 'sharpe': 0.7, 'sr_per_period': np.float64(0.04)}],
                             '2024-01-01', '2024-01-05', inputs=inputs, provenance=provenance)

    def test_identical_rerun_counts_once_and_changed_input_counts(self):
        self.write({'data': frame()})
        self.write({'data': frame()})
        self.assertEqual(self.count('xv'), 2)
        later = frame()
        later.iloc[-1, 0] += 1       # holdout-side data: the dev count must not move
        self.write({'data': later})
        self.assertEqual(self.count('xv'), 2)
        self.write({'data': frame(bump=1.0)})
        self.assertEqual(self.count('xv'), 4)
        self.assertTrue(all(r['input_provenance'] == 'pinned' for r in self.rows('xv')))

    def test_dirty_checkout_or_no_inputs_counts_every_run(self):
        self.pin(DIRTY)
        self.write({'data': frame()}, DIRTY)
        self.write({'data': frame()}, DIRTY)
        self.assertEqual(self.count('xv'), 4)
        self.pin(PINNED)
        self.write(None)
        self.write(None)
        self.assertEqual(self.count('xv'), 8)
        self.assertEqual(self.rows('xv')[-1]['input_provenance'], 'no data fingerprint')


class PredictionMarketWriters(Base):
    """The archive studies' own ``append_trials(grid, window, at, inputs, provenance)``."""
    MODULES = (kalshi_long_horizon, kalshi_maker, kalshi_poly_gap, kalshi_weather_lag, polymarket_favourite,
               polymarket_ladder, polymarket_maker, polymarket_negrisk, polymarket_smart_money)

    def test_identical_rerun_counts_once_and_changed_input_counts(self):
        grid = [GridRow(horizon_days=h, min_favourite_price=0.6, min_gap=h, max_taker_price=h, segment='s',
                        decision_hour=h, min_price=h, lead_days=h, skill_quantile=h, delay_minutes=0, min_markets=1,
                        mean_pnl=0.01 * h, t_event=1.5) for h in (1, 2)]
        for study in self.MODULES:
            with self.subTest(study=study.__name__), patch.object(study, 'TRIALS', self.trials):
                window = ['2024-01-01', '2024-06-30']
                for at in ('2026-01-01T00:00:00+00:00', '2026-01-02T00:00:00+00:00'):
                    study.append_trials(grid, window, at, {'obs': frame(), 'sample': {'n': 10}}, PINNED)
                self.assertEqual(self.count(study.EXPERIMENT), 2)
                study.append_trials(grid, window, 'later', {'obs': frame(bump=1.0), 'sample': {'n': 10}}, PINNED)
                self.assertEqual(self.count(study.EXPERIMENT), 4)


class NamedStudiesDevelop(Base):
    """The two experiments #1939 names, end to end through ``develop`` on fixtures."""
    def test_kalshi_long_horizon_rerun_counts_once(self):
        study = kalshi_long_horizon
        cfg = {'dev': ['2021-07-01', '2024-12-31'], 'holdout': ['2025-01-01', '2025-12-31'], 'horizons': [7, 30],
               'thresholds': [0.6, 0.7], 'min_trades': 1, 'min_events': 1}
        bump = {'x': 0.0}

        def fake_build(window, cfg):
            obs = pd.DataFrame({'horizon': [7, 30], 'fav': [0.7, 0.8], 'fav_wins': [1.0, bump['x']]})
            return obs, {'window': list(window)}

        stats = lambda obs, h, x: {'horizon_days': h, 'min_favourite_price': x, 'trades': 100, 'events': 50,
                                   'mean_pnl': float(obs['fav_wins'].sum()) / 100, 't_event': 1.0, 't_date': 1.0,
                                   'hit_rate': 0.5}
        with patch.object(study, 'build', side_effect=fake_build), patch.object(study, 'rule_stats', side_effect=stats), \
                patch.object(study, 'TRIALS', self.trials), patch.object(study.pma, 'manifest', return_value={}), \
                patch.object(study, 'calibration', return_value=[]):
            study.develop(cfg)
            study.develop(cfg)
            self.assertEqual(self.count(study.EXPERIMENT), 4)
            bump['x'] = 1.0
            study.develop(cfg)
        self.assertEqual(self.count(study.EXPERIMENT), 8)
        self.assertTrue(all(r['data_fingerprint'] for r in self.rows(study.EXPERIMENT)))

    def test_tokenized_weekend_lead_rerun_counts_once(self):
        study = tokenized_equity_weekend_lead
        cfg = {'dev': ['2021-01-01', '2025-12-31'], 'grid': {'assets': [['SPY'], ['QQQ']], 'weekend_vol_threshold': [1.0]},
               'cost_bps_roundtrip': 20.0, 'min_excess_over_cash': 0.02}
        bump = {'x': 0.0}

        def evaluate(df, assets, threshold, cost):
            s = round(float(df['close'].sum()), 6)
            return {'assets': assets, 'threshold': threshold, 'trades': 20, 'sharpe': s, 't_stat': 1.0, 'cagr': 0.01,
                    'max_dd': -0.1, 'mean_net_bps': 1.0}

        with patch.object(study, 'load_dataset', side_effect=lambda s, e: {'spy': frame(bump['x']), 'start': s, 'end': e}), \
                patch.object(study, 'compute_weekend_signals', side_effect=lambda ds: ds['spy']), \
                patch.object(study, 'evaluate_trial', side_effect=evaluate), \
                patch.object(study.cash_hurdle, 'cash_rate', return_value=(0.0, None)), \
                patch.object(study.cash_hurdle, 'tbill', return_value=None), patch.object(study, 'TRIALS', self.trials):
            study.develop(cfg)
            study.develop(cfg)
            self.assertEqual(self.count(study.EXPERIMENT), 2)
            bump['x'] = 1.0
            study.develop(cfg)
        self.assertEqual(self.count(study.EXPERIMENT), 4)


class NoDirectTrialWrites(unittest.TestCase):
    """Every study trial writer goes through ``registry.append_trials``. ``consensus.append_references`` is the one
    exception: it refuses a second write (``references already appended``), so it has no re-run to deduplicate, and
    its frozen-input manifest hashes the rows exactly as written."""
    ALLOWED = {'consensus.py'}

    def test_no_study_opens_a_file_for_append(self):
        """Any append-mode open: ``x.open('a')``, builtin ``open(p, 'a')``, or ``mode='a+'`` as a keyword."""
        def append_mode(node):
            method = isinstance(node.func, ast.Attribute) and node.func.attr == 'open'
            if not (method or (isinstance(node.func, ast.Name) and node.func.id == 'open')):
                return False
            modes = node.args[0:1] if method else node.args[1:2]
            modes += [k.value for k in node.keywords if k.arg == 'mode']
            return any(isinstance(m, ast.Constant) and isinstance(m.value, str) and 'a' in m.value for m in modes)

        offenders = []
        for path in sorted(STUDIES.glob('*.py')):
            if path.name in self.ALLOWED:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Call) and append_mode(node):
                    offenders.append(f'{path.name}:{node.lineno}')
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()
