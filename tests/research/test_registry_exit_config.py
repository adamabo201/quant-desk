"""Synthetic config-routing regressions: no research runs, data access or journal writes."""
import unittest
from unittest.mock import Mock, patch, sentinel

import pandas as pd

from lab.trading import exits
from lab.research import registry


class ExitConfigRouting(unittest.TestCase):
    def test_strategy_exit_key_does_not_enable_overlay(self):
        self.assertIsNone(exits.ExitRule.from_config({'entry': 10, 'exit_sma': 3}))

    def test_supported_overlay_keys_and_atr_alias_are_preserved(self):
        for atr_key in ('exit_atr', 'exit_atr_window'):
            with self.subTest(atr_key=atr_key):
                config = {'exit_sma': 10, 'exit_k': 2, 'exit_trailing': True,
                          'exit_tp': 4, atr_key: 7, 'exit_trigger': 'intraday', 'exit_cooloff': 3}
                original = config.copy()
                rule = exits.ExitRule.from_config(config)
                self.assertEqual(rule, exits.ExitRule(k=2, trailing=True, tp=4, atr_window=7,
                                                     trigger='intraday', cooloff=3))
                self.assertEqual(config, original)

    def test_registry_routes_rsi_grid_key_with_and_without_overlay(self):
        exp = registry.Experiment(name='synthetic-rsi', hypothesis='config-routing fixture',
                                  strategy='rsi2', universe=['SPY'], benchmark='SPY',
                                  dev=('2020-01-01', '2020-01-08'), holdout=('2020-01-09', None))
        close = pd.DataFrame({'SPY': [100., 104., 102., 99., 103., 105., 101., 106.]},
                             index=pd.date_range('2020-01-01', periods=8))
        prices = {key: close.copy() for key in ('open', 'high', 'low', 'close')}
        for exit_sma in (3, 5, 10):
            for overlay_config in ({}, {'exit_k': 2, 'exit_atr': 3, 'exit_cooloff': 1}):
                with self.subTest(exit_sma=exit_sma, overlay=bool(overlay_config)):
                    config = {'entry': 10, 'exit_sma': exit_sma, **overlay_config}
                    original = config.copy()
                    strategy = Mock(wraps=registry.STRATEGIES['rsi2'])
                    with patch.dict(registry.STRATEGIES, rsi2=strategy), \
                         patch.object(exits, 'overlay', side_effect=lambda p, t, e, r: t) as overlay, \
                         patch.object(registry.backtest, 'run', return_value=sentinel.result):
                        result = registry.simulate(exp, prices, config, 5)
                    self.assertIs(result, sentinel.result)
                    self.assertEqual(strategy.call_args.kwargs, {'entry': 10, 'exit_sma': exit_sma})
                    self.assertEqual(config, original)
                    if overlay_config:
                        overlay.assert_called_once()
                        self.assertEqual(overlay.call_args.args[3],
                                         exits.ExitRule(k=2, atr_window=3, cooloff=1))
                    else:
                        overlay.assert_not_called()

    def test_unknown_exit_key_is_not_silently_dropped_by_registry(self):
        exp = registry.Experiment(name='synthetic-rsi', hypothesis='config-routing fixture',
                                  strategy='rsi2', universe=['SPY'], benchmark='SPY',
                                  dev=('2020-01-01', '2020-01-02'), holdout=('2020-01-03', None))
        prices = {'close': pd.DataFrame({'SPY': [100., 101.]})}
        with self.assertRaisesRegex(TypeError, 'exit_typo'):
            registry.simulate(exp, prices, {'exit_typo': 3}, 5)


if __name__ == '__main__':
    unittest.main()
