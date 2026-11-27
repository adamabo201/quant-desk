"""crypto-trend-basket-voltarget (queue row 6): the spec, the overlay on the coin basket, and the Binance mirror."""
from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import registry
from lab.data import loaders as data, receipts as rx
from lab.strategies.library import STRATEGIES
from tests.data.test_data_receipts import NOW, Script, http_error, kline, utc_days

NAME = 'crypto-trend-basket-voltarget'


def panel(close: pd.DataFrame) -> dict:
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def coins(n_days=400, seed=7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range('2020-01-01', periods=n_days, freq='D')
    vol = np.where(np.arange(n_days) % 120 < 30, 0.08, 0.02)[:, None]   # calm and violent spells
    rets = rng.normal(0.001, 1.0, (n_days, 5)) * vol
    return pd.DataFrame(100 * np.exp(np.cumsum(rets, axis=0)), index=idx, columns=[f'C{i}/USD' for i in range(5)])


class Spec(unittest.TestCase):
    def test_the_pre_registered_spec_loads_with_six_trials_a_pinned_holdout_and_the_raised_bar(self):
        exp = registry.Experiment.load(NAME)
        self.assertFalse(exp.live)
        self.assertEqual(registry.gate_problems(exp), [])
        self.assertEqual(len(exp.configs()), 6)
        self.assertEqual(list(exp.dev), ['2019-10-01', '2022-12-31'])
        self.assertEqual(list(exp.holdout), ['2023-01-01', '2026-09-25'])
        self.assertEqual(exp.promotion['min_holdout_sharpe'], 1.14)
        self.assertEqual(exp.promotion['max_holdout_dd'], registry.DEFAULT_PROMOTION['max_holdout_dd'])
        self.assertEqual(exp.trial_family, ['crypto-trend-basket', 'crypto-trend-basket-atr-stop'])

    def test_the_base_is_frozen_at_the_basket_selected_config_on_its_universe_and_window(self):
        exp, base = registry.Experiment.load(NAME), registry.Experiment.load('crypto-trend-basket')
        selected = json.loads((registry.RESULTS / 'crypto-trend-basket.json').read_text())['selected']
        self.assertEqual(exp.fixed['base'], base.strategy)
        self.assertEqual({k: exp.fixed[k] for k in selected}, selected)
        self.assertEqual((exp.universe, exp.benchmark, list(exp.dev)), (base.universe, base.benchmark, list(base.dev)))
        self.assertEqual((exp.cost_bps, exp.stress_cost_bps), (base.cost_bps, base.stress_cost_bps))


class Overlay(unittest.TestCase):
    CFG = dict(base='crypto_trend_basket', window=50, band=0.0, rebalance=7, min_history=90, vol_window=30,
               scale_rebalance=7)

    def test_the_overlay_only_de_risks_the_basket(self):
        close = coins()
        base = STRATEGIES['crypto_trend_basket'](panel(close), window=50, band=0.0, rebalance=7, vol_window=30,
                                                 min_history=90)
        for power in (1, 2):
            w = STRATEGIES['vol_managed'](panel(close), target_vol=0.20, power=power, **self.CFG)
            self.assertTrue((w.abs() <= base.abs() + 1e-12).all().all())
            self.assertTrue((w.sum(axis=1) < base.sum(axis=1) - 1e-6).any())   # the violent spells are scaled down

    def test_no_lookahead(self):
        close = coins()
        full = STRATEGIES['vol_managed'](panel(close), target_vol=0.30, power=2, **self.CFG)
        for cut in (200, 301, 377):
            part = STRATEGIES['vol_managed'](panel(close.iloc[:cut]), target_vol=0.30, power=2, **self.CFG)
            pd.testing.assert_frame_equal(part, full.iloc[:cut])


class BinanceMirror(unittest.TestCase):
    def load(self, script):
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with contextlib.ExitStack() as stack:
            for p in [patch.object(data, 'CACHE', cache), patch.object(data, '_BLOCKED', set()), patch.object(data, '_YAHOO_DOWN', [0.0]), patch.object(data, 'YAHOO_BACKOFF_HOURS', 0),
                      patch('urllib.request.urlopen', script), patch('time.sleep'), patch('time.time', return_value=NOW),
                      patch.dict('os.environ', {'LAB_DATA_RECEIPTS': '1'})]:
                stack.enter_context(p)
            df = data.bars('BTC/USD', refresh=True)
        return df, rx.read(cache / 'receipts')

    def test_a_451_reads_the_same_klines_from_the_mirror_and_the_receipt_says_so(self):
        rows = [kline(d, 100.0 + i) for i, d in enumerate(utc_days('2019-09-01', 5))]
        direct, _ = self.load(Script(binance=lambda *a: rows))
        mirrored, [r] = self.load(Script(binance=lambda *a: http_error(451), mirror=lambda *a: rows))
        pd.testing.assert_frame_equal(mirrored, direct, check_exact=True)
        self.assertEqual([(a['source'], a['ok']) for a in r['attempts']], [('binance', False), ('binance-vision', True)])
        self.assertEqual((r['source']['key'], r['source']['fallback_used']), ('binance-vision', True))

    def test_an_outage_that_is_not_a_451_does_not_try_the_mirror(self):
        seen = []

        def mirror(*a):
            seen.append(a)
            return []
        with contextlib.suppress(Exception):   # Alpaca crypto is down too; only the mirror's silence matters
            self.load(Script(binance=lambda *a: http_error(500), mirror=mirror))
        self.assertEqual(seen, [])


if __name__ == '__main__':
    unittest.main()
