"""A5 amendment (ASTRA-RISK271): crypto_trend_ls's per-symbol contract eligibility, ``eligible_from``.

crypto-perp-trend-ls-funding-filter trades the BTC and ETH USDT perps on Binance spot closes, which exist years
before the ETH perp listed (late November 2019). ``eligible_from`` ({traded symbol: 'YYYY-MM-DD'}) zeros a symbol's
target, long or short, on every row dated before its date, after the rebalance hold and after the short filter, as its
own step; spot history before the date still drives the signal. Off (None, the default) is byte-identical, and the
parents (crypto-trend-ls-perp, crypto-trend-ls-etf) declare none.

The regression the RISK verdict asked for (``Regression``): on the committed A5 toml through registry.simulate, a
coin whose unmasked targets are long before the boundary and whose funding is absent there (priced at the base rate
by the registry) holds nothing and books nothing (gross, cost, funding, net) up to the boundary, and behaves exactly
as the unmasked book after it.

Synthetic only: no network, no cache, no repo results; registry calls use patched data reads.
"""
import datetime
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.strategies import ls as strategies_ls
from lab.research import backtest, registry
from lab.strategies.library import STRATEGIES
from tests.test_crypto_trend_ls_short_filter import (COINS, FILTER, GOLDEN, NAME, committed_targets, config, etf_panel,
                                                     frozen_closes, lcg, ohlcv, perp_panel, raw_funding, regime_signal,
                                                     served)

PRE_REGISTERED = {'BTC/USD': '2019-09-14', 'ETH/USD': '2019-11-30'}   # the amendment's dates (68ecbe83)
BOUNDARY = pd.Timestamp(PRE_REGISTERED['ETH/USD'])
LAST_DARK_DAY = BOUNDARY                       # next_open: row D's target is first held on D + 1
FIRST_HELD_DAY = BOUNDARY + pd.Timedelta(days=1)


def trend(p, **kw):
    return STRATEGIES['crypto_trend_ls'](p, **config(**kw))


def masked(book, dates):
    """The rule, written out independently: each column zero on rows dated before its date, else unchanged."""
    out = book.copy()
    for symbol, day in dates.items():
        out.loc[out.index < pd.Timestamp(day), symbol] = 0.0
    return out


def listing_panel():
    """BTC: a frozen integer walk. ETH: strictly rising (+0.5%..+2.5% a day) through 2020-01-31, so every lookback
    sees an uptrend and its unmasked targets are long on every row around the boundary; a walk after that, through
    2023 so the holdout window has rows."""
    idx = pd.date_range('2017-08-17', '2023-12-31', freq='D')
    close = frozen_closes(COINS, idx, 6161)
    rising = idx <= pd.Timestamp('2020-01-31')
    steps = np.where(rising, lcg(6262, len(idx)) % 201 + 50, lcg(6363, len(idx)) % 821 - 400)
    close['ETH/USD'] = 100.0 * np.cumprod(1 + steps / 10_000)
    return ohlcv(close)


# --------------------------------------------------------------------------- the rule on the strategy
class EligibilityRule(unittest.TestCase):
    def setUp(self):
        self.p = perp_panel()  # ETH's spot history starts 200 days late (2018-03-05); both coins trend both ways
        self.idx = self.p['close'].index
        self.dates = {'BTC/USD': '2018-06-01', 'ETH/USD': '2019-11-30'}

    def test_off_is_byte_identical_for_the_parents(self):
        """eligible_from=None, explicit, gives every committed parent configuration its pre-change target bytes (the
        golden recorded before A5, tests/test_crypto_trend_ls_short_filter.py)."""
        for name, panel in (('crypto-trend-ls-perp', perp_panel()), ('crypto-trend-ls-etf', etf_panel())):
            with self.subTest(name):
                self.assertEqual(committed_targets(name, panel, eligible_from=None), GOLDEN[name])

    def test_the_parents_declare_no_eligibility(self):
        for name in ('crypto-trend-ls-perp', 'crypto-trend-ls-etf'):
            exp = registry.Experiment.load(name)
            self.assertTrue(all('eligible_from' not in c for c in exp.configs()), name)

    def test_dates_on_or_before_the_first_row_change_nothing(self):
        first = str(self.idx[0].date())
        for dates in ({c: first for c in COINS}, {c: '2010-01-01' for c in COINS}):
            for kw in ({}, {'short_filter': FILTER, 'funding_signal': regime_signal(self.idx, COINS)}):
                with self.subTest(dates=dates, filtered=bool(kw)):
                    pd.testing.assert_frame_equal(trend(self.p, eligible_from=dates, **kw), trend(self.p, **kw),
                                                  check_exact=True)

    def test_zeroes_both_sides_before_the_date_and_changes_nothing_on_or_after_it(self):
        for kw in ({}, {'lookback': 112, 'rebalance': 14}):
            with self.subTest(**kw):
                off = trend(self.p, **kw)
                on = trend(self.p, eligible_from=self.dates, **kw)
                eth_before = off.loc[off.index < BOUNDARY, 'ETH/USD']
                self.assertGreater(int((eth_before > 0).sum()), 50)   # the fixture has longs ...
                self.assertGreater(int((eth_before < 0).sum()), 50)   # ... and shorts before the boundary
                pd.testing.assert_frame_equal(on, masked(off, self.dates), check_exact=True)
                self.assertTrue((on.loc[on.index < BOUNDARY, 'ETH/USD'] == 0).all())
                pd.testing.assert_frame_equal(on.loc[BOUNDARY:], off.loc[BOUNDARY:], check_exact=True)
                self.assertTrue((on.abs().sum(axis=1) <= off.abs().sum(axis=1)).all())  # never redistributed

    def test_a_separate_step_after_the_short_filter(self):
        """With the filter on, the result is the filtered book masked by date; the mask zeros longs too, which the
        filter never does, and reads no funding (the same mask whatever the signal)."""
        signal = regime_signal(self.idx, COINS)
        filtered = trend(self.p, short_filter=FILTER, funding_signal=signal)
        both = trend(self.p, short_filter=FILTER, funding_signal=signal, eligible_from=self.dates)
        pd.testing.assert_frame_equal(both, masked(filtered, self.dates), check_exact=True)
        self.assertGreater(int((filtered.loc[filtered.index < BOUNDARY, 'ETH/USD'] > 0).sum()), 50)
        for value in (1.0, -1.0):
            other = pd.DataFrame(value, index=self.idx, columns=COINS)
            moved = trend(self.p, short_filter=FILTER, funding_signal=other, eligible_from=self.dates)
            self.assertTrue((moved.loc[moved.index < BOUNDARY, 'ETH/USD'] == 0).all())

    def test_spot_history_before_the_date_keeps_the_signal_warm(self):
        """The first eligible rows carry the warm targets, not a cold start: hiding ETH's spot closes before the
        boundary (what a perp-only price history would give) changes them."""
        on = trend(self.p, eligible_from=self.dates)
        cold_close = self.p['close'].copy()
        cold_close.loc[cold_close.index < BOUNDARY, 'ETH/USD'] = np.nan
        cold = trend(ohlcv(cold_close), eligible_from=self.dates)
        window = slice(BOUNDARY, BOUNDARY + pd.Timedelta(days=27))
        self.assertTrue((on.loc[window, 'ETH/USD'] != 0).any())
        self.assertFalse(on.loc[window, 'ETH/USD'].equals(cold.loc[window, 'ETH/USD']))

    def test_refusals(self):
        cases = {
            'every traded symbol needs one': {'ETH/USD': '2019-11-30'},
            'does not trade': {**self.dates, 'SOL/USD': '2020-09-14'},
            'must map every traded symbol': [('BTC/USD', '2019-09-14'), ('ETH/USD', '2019-11-30')],
        }
        for message, value in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                trend(self.p, eligible_from=value)
        for bad in (datetime.date(2019, 11, 30), '2019-11-3', '30/11/2019', '2019-11-30T00:00', 20191130):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'not a YYYY-MM-DD string'):
                trend(self.p, eligible_from={**self.dates, 'ETH/USD': bad})
        with self.assertRaisesRegex(ValueError, 'is not a date'):
            trend(self.p, eligible_from={**self.dates, 'ETH/USD': '2019-02-30'})
        undated = {k: v.reset_index(drop=True) for k, v in self.p.items()}
        with self.assertRaisesRegex(ValueError, 'indexed by date'):
            trend(undated, eligible_from=self.dates)

    def test_truncating_prices_and_signal_after_t_never_changes_targets_up_to_t(self):
        signal = regime_signal(self.idx, COINS)
        full = trend(self.p, short_filter=FILTER, funding_signal=signal, eligible_from=self.dates)
        at = self.idx.get_loc(BOUNDARY)
        for cut in (700, at - 1, at, at + 1, 1000, 1500):  # straddling the 2019-11-30 boundary
            with self.subTest(cut=cut):
                part = trend({k: v.iloc[:cut + 1] for k, v in self.p.items()}, short_filter=FILTER,
                             funding_signal=signal.iloc[:cut + 1], eligible_from=self.dates)
                pd.testing.assert_frame_equal(part, full.iloc[:cut + 1], check_exact=True)


# --------------------------------------------------------------------------- the regression, through the registry
class Regression(unittest.TestCase):
    """registry.simulate on the committed A5 toml: positive ETH targets and absent ETH funding before the boundary."""

    def setUp(self):
        self.exp = registry.Experiment.load(NAME)
        self.prices = listing_panel()
        # ETH funding starts on its first archived print (2019-11-27): absent, so priced at the base rate, before it.
        self.series = raw_funding({'BTC/USD': '2019-09-10', 'ETH/USD': '2019-11-27'}, '2023-12-31')
        self.calls = []
        real = STRATEGIES['crypto_trend_ls']

        def spy(p, funding_signal=None, **kw):  # names funding_signal, so the registry hands it the signal
            target = real(p, funding_signal=funding_signal, **kw)
            self.calls.append(target)
            return target

        patcher = patch.dict(registry.STRATEGIES, crypto_trend_ls=spy)
        patcher.start()
        self.addCleanup(patcher.stop)

    def simulate(self, cfg):
        self.calls.clear()
        with patch.object(registry.data, 'funding', served(self.series)):
            result = registry.simulate(self.exp, self.prices, cfg, self.exp.stress_cost_bps)
            funding = self.exp.funding(self.prices['close'].index)
        return self.calls[-1], result, funding

    def test_the_committed_toml_declares_the_amendment(self):
        self.assertEqual(self.exp.fixed['eligible_from'], PRE_REGISTERED)
        self.assertEqual(len(self.exp.configs()), 4)
        self.assertTrue(all(c['eligible_from'] == PRE_REGISTERED for c in self.exp.configs()))
        self.assertEqual(registry.gate_problems(self.exp), [])

    def test_no_position_and_no_pnl_before_eligibility_and_the_unmasked_book_after(self):
        for cfg in self.exp.configs():
            unmasked_cfg = {k: v for k, v in cfg.items() if k != 'eligible_from'}
            with self.subTest(lookback=cfg['lookback'], rebalance=cfg['rebalance']):
                target, result, funding = self.simulate(cfg)
                free, free_result, _ = self.simulate(unmasked_cfg)
                dev_rows = (target.index >= pd.Timestamp(self.exp.dev[0])) & (target.index < BOUNDARY)

                # the case: long ETH targets before the boundary, on days without ETH funding prints
                self.assertTrue((free.loc[dev_rows, 'ETH/USD'] > 0).all())
                self.assertTrue((free_result.weights.loc['2019-10-01':LAST_DARK_DAY, 'ETH/USD'] > 0).all())
                no_prints = set(funding.attrs['base_rate_dates'])
                self.assertTrue({str(d.date()) for d in pd.date_range('2019-10-01', '2019-11-26')} <= no_prints)

                # before eligibility: zero target, zero overnight and intraday position on either side
                self.assertTrue((target.loc[target.index < BOUNDARY, 'ETH/USD'] == 0).all())
                legs = backtest.to_legs(target, 'next_open')
                self.assertTrue((legs.intraday.loc[:LAST_DARK_DAY, 'ETH/USD'] == 0).all())
                self.assertTrue((legs.overnight.loc[:FIRST_HELD_DAY, 'ETH/USD'] == 0).all())
                self.assertTrue((result.weights.loc[:LAST_DARK_DAY, 'ETH/USD'] == 0).all())

                # ... and zero P&L: every day up to the boundary is what BTC alone books (gross, cost, funding, net)
                btc = ['BTC/USD']
                alone = backtest.run({k: v[btc] for k, v in self.prices.items()}, target[btc], 'next_open',
                                     self.exp.stress_cost_bps, 0.0, funding[btc],
                                     funding_stress=self.exp.funding_multipliers())
                cols = ['gross', 'cost', 'funding', 'net', 'turnover', 'long', 'short']
                pd.testing.assert_frame_equal(result.daily.loc[:LAST_DARK_DAY, cols],
                                              alone.daily.loc[:LAST_DARK_DAY, cols], check_exact=True)
                self.assertFalse(free_result.daily.loc['2019-10-01':LAST_DARK_DAY, 'net'].equals(
                    alone.daily.loc['2019-10-01':LAST_DARK_DAY, 'net']))  # the unmasked book did book ETH there

                # after: the unmasked book's targets from the boundary row, its positions from the first held day,
                # and its daily P&L once the entry is done
                pd.testing.assert_frame_equal(target.loc[BOUNDARY:], free.loc[BOUNDARY:], check_exact=True)
                pd.testing.assert_frame_equal(result.weights.loc[FIRST_HELD_DAY:],
                                              free_result.weights.loc[FIRST_HELD_DAY:], check_exact=True)
                self.assertGreater(result.weights.loc[FIRST_HELD_DAY, 'ETH/USD'], 0)
                after = FIRST_HELD_DAY + pd.Timedelta(days=1)
                pd.testing.assert_frame_equal(result.daily.loc[after:], free_result.daily.loc[after:],
                                              check_exact=True)
                # BTC's date (2019-09-14) precedes dev: its dev-window weights are the unmasked ones
                pd.testing.assert_series_equal(result.weights.loc['2019-10-01':, 'BTC/USD'],
                                               free_result.weights.loc['2019-10-01':, 'BTC/USD'], check_exact=True)

    def test_the_holdout_rows_are_untouched(self):
        cfg = self.exp.configs()[-1]
        target, result, _ = self.simulate(cfg)
        free, free_result, _ = self.simulate({k: v for k, v in cfg.items() if k != 'eligible_from'})
        start = self.exp.holdout[0]
        self.assertGreater(len(result.daily.loc[start:]), 300)
        pd.testing.assert_frame_equal(target.loc[start:], free.loc[start:], check_exact=True)
        pd.testing.assert_frame_equal(result.daily.loc[start:], free_result.daily.loc[start:], check_exact=True)


if __name__ == '__main__':
    unittest.main()
