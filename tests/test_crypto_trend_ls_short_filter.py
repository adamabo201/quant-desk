"""A5 (#616): crypto_trend_ls's ``short_filter`` for crypto-perp-trend-ls-funding-filter.

``short_filter="funding_nonnegative"`` keeps a short only on rows where the coin's lagged funding signal (#624,
``registry.lagged_funding``: the mean daily funding over the complete UTC days t-7..t-1) is >= 0. A NaN signal drops
the short too. Longs are never changed. Off (the default) is byte-identical to the code before A5.

Golden: the targets of every committed crypto-trend-ls-perp and crypto-trend-ls-etf configuration on a frozen fixture
panel, as sha256 digests recorded on the pre-change code (strategies_ls.py at d582da49, before A5). The fixture uses
an integer LCG (no numpy RNG stream). Rolling statistics still differ in the last bits between platforms (Linux CI
against macOS), so each value is rounded to 1e-10 and -0.0 is folded into 0.0 before hashing: a real change of a
target moves it far more than that, and platform noise never reaches it.

Synthetic only: no network, no cache, no repo results; registry calls use patched data reads.
"""
import hashlib
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.strategies import ls as strategies_ls
from lab.research import backtest, registry
from lab.strategies.library import STRATEGIES

COINS = ['BTC/USD', 'ETH/USD']
NAME = 'crypto-perp-trend-ls-funding-filter'
FILTER = 'funding_nonnegative'


# --------------------------------------------------------------------------- frozen fixtures
def lcg(seed: int, n: int) -> np.ndarray:
    """n integers in [0, 2**15) from a fixed linear congruential generator (platform- and numpy-independent)."""
    out, x = np.empty(n, dtype=np.int64), seed
    for i in range(n):
        x = (1103515245 * x + 12345) % 2 ** 31
        out[i] = x >> 16
    return out


def frozen_closes(symbols, index, seed, late=None):
    """Integer-step random walks (steps of -4%..+4.2% in 1/10_000) on ``index``; ``late`` = {symbol: first row}."""
    closes = {}
    for i, symbol in enumerate(symbols):
        steps = lcg(seed + 97 * i, len(index)) % 821 - 400
        closes[symbol] = 100.0 * (1 + i) * np.cumprod(1 + steps / 10_000)
    close = pd.DataFrame(closes, index=index)
    for symbol, first in (late or {}).items():
        close.iloc[:first, close.columns.get_loc(symbol)] = np.nan
    return close


def ohlcv(close):
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1.0}


def perp_panel():
    """crypto-trend-ls-perp's shape: two coins on every UTC day, ETH listing 200 days late."""
    idx = pd.date_range('2017-08-17', '2022-12-31', freq='D')
    return ohlcv(frozen_closes(COINS, idx, 616, late={'ETH/USD': 200}))


def etf_panel():
    """crypto-trend-ls-etf's shape: coin closes on exchange days drive IBIT/ETHA (signals)."""
    idx = pd.bdate_range('2017-08-17', '2022-12-31')
    return ohlcv(frozen_closes(COINS + ['IBIT', 'ETHA'], idx, 6160))


def digest(frame: pd.DataFrame) -> str:
    """sha256 of a target frame: columns, UTC days and its float64 values rounded to 1e-10 with -0.0 folded into 0.0
    (platform-stable; see the module docstring)."""
    h = hashlib.sha256()
    h.update(json.dumps([str(c) for c in frame.columns]).encode())
    h.update('\n'.join(frame.index.strftime('%Y-%m-%d')).encode())
    values = np.round(frame.to_numpy(dtype='float64'), 10) + 0.0
    h.update(np.ascontiguousarray(values).tobytes())
    return h.hexdigest()


def committed_targets(name, panel, **extra):
    """{grid point: target digest} for every configuration of the committed toml ``name`` (its [fixed] values are
    in every call, so they are in every digest)."""
    exp, out = registry.Experiment.load(name), {}
    for config in exp.configs():
        key = ' '.join(f'{k}={config[k]}' for k in sorted(exp.grid))
        out[key] = digest(STRATEGIES['crypto_trend_ls'](panel, **config, **extra))
    return out


# Recorded on the pre-change code (lab/strategies/ls.py at d582da49) with the builders above, rounded as digest() says.
PANEL_DIGESTS = {
    'perp': '91ec61c932318e3f19e1770089be7ea5c95ff2f501e06c4af004073fc03d5a96',
    'etf': '53c1c8501c9e6b7eebc867ffe71229fc3a0b3bdc190516e4ddda2afc4d224290',
}
GOLDEN = {
    'crypto-trend-ls-perp': {
        'lookback=112 rebalance=14': '64cb18a088a275765d3009287afd888e4a5efe8983e5f9a43b74f7e257bc4198',
        'lookback=112 rebalance=7': '39370745df4f20644351caa0dda5d7dffd05f6c6739f1486fd9b32354c009c44',
        'lookback=28 rebalance=14': '6e1df70e25c3f5021d615f10c4df44c6ca84712eeceed909e7f3edc1e4616e63',
        'lookback=28 rebalance=7': '5129a89f598bedc9d624e414dfe76985ab9674c6cd81af8c867394c60025e976',
        'lookback=56 rebalance=14': '4b379d82c504f15142e1b4093b4a57f5669be6c09538106ff9ed6f119215b0d3',
        'lookback=56 rebalance=7': '184c0e5ef431ad974e18b3d200d288e949c1051b0140a0194f571d375f731b23',
    },
    'crypto-trend-ls-etf': {
        'lookback=20 rebalance=10': '1083f57e5c73c1699d8079b6ba217ad8b0856e6668263a1ada864002e8500929',
        'lookback=20 rebalance=5': '3031289c4383d5f883d23fcb276b484132ca9e61515c0bbaa2c1c4c661024de1',
        'lookback=40 rebalance=10': 'eaa30c76b85a76f3fd4e4b056c8ba6f7b2b3073c1fb294c9acc98d6419cdeeed',
        'lookback=40 rebalance=5': '998a5d83a9eda1c603fa394357d055204e616cda270fa29cf14d7e1cb47337a9',
        'lookback=80 rebalance=10': '661d5f5987ca362961731af0edd2f96e3ebc503074261dafeef13206bc8d1a5a',
        'lookback=80 rebalance=5': '1ff94a9689afbe8ff964c21503e11d997b1cdaf5061dcd5f2e1fb1b5c4475761',
    },
}


def regime_signal(index, columns, block=(23, 31)):
    """A funding signal with every case the filter distinguishes, in blocks per coin: positive, exactly zero,
    negative and NaN (no complete window). Values are dyadic, so comparisons are exact."""
    cycle = [2.0 ** -12, 0.0, -(2.0 ** -13), np.nan]
    data = {}
    for i, column in enumerate(columns):
        rows = np.arange(len(index)) // block[i % len(block)]
        data[column] = [cycle[(r + i) % len(cycle)] for r in rows]
    return pd.DataFrame(data, index=index)


def config(**kw):
    base = {'lookback': 28, 'rebalance': 7, 'target_vol': 0.4, 'vol_window': 30, 'periods': 365}
    base.update(kw)
    return base


def trend(p, **kw):
    return STRATEGIES['crypto_trend_ls'](p, **config(**kw))


# --------------------------------------------------------------------------- golden: off is byte-identical
class OffIsByteIdentical(unittest.TestCase):
    def test_the_fixture_panels_are_frozen(self):
        self.assertEqual(digest(perp_panel()['close']), PANEL_DIGESTS['perp'])
        self.assertEqual(digest(etf_panel()['close']), PANEL_DIGESTS['etf'])

    def test_committed_crypto_trend_ls_configs_give_the_pre_change_targets(self):
        """Every committed configuration of both crypto-trend-ls experiments (6 + 6), short_filter absent."""
        for name, panel in (('crypto-trend-ls-perp', perp_panel()), ('crypto-trend-ls-etf', etf_panel())):
            with self.subTest(name):
                got = committed_targets(name, panel)
                self.assertEqual(len(got), 6)
                self.assertEqual(got, GOLDEN[name])

    def test_a_signal_handed_to_an_unfiltered_config_is_ignored(self):
        """#624 hands crypto-trend-ls-perp the signal now that crypto_trend_ls names ``funding_signal``; without a
        short_filter the targets are still the pre-change bytes, whatever the signal says."""
        panel = perp_panel()
        idx = panel['close'].index
        for signal in (regime_signal(idx, COINS), pd.DataFrame(-1.0, index=idx, columns=COINS),
                       pd.DataFrame(np.nan, index=idx, columns=COINS)):
            self.assertEqual(committed_targets('crypto-trend-ls-perp', panel, funding_signal=signal),
                             GOLDEN['crypto-trend-ls-perp'])
            self.assertEqual(committed_targets('crypto-trend-ls-perp', panel, short_filter=None,
                                               funding_signal=signal), GOLDEN['crypto-trend-ls-perp'])

    def test_the_strategy_asks_for_the_signal_by_name(self):
        self.assertTrue(registry.wants_funding_signal(STRATEGIES['crypto_trend_ls']))
        self.assertEqual(strategies_ls.SHORT_FILTERS, (FILTER,))


# --------------------------------------------------------------------------- the filter
class ShortFilter(unittest.TestCase):
    def setUp(self):
        self.p = perp_panel()
        self.idx = self.p['close'].index
        self.signal = regime_signal(self.idx, COINS)

    def test_drops_shorts_exactly_where_the_signal_is_negative_or_nan_and_never_touches_longs(self):
        for kw in ({}, {'lookback': 112, 'rebalance': 14}, {'lookback': 28, 'rebalance': 1}):
            with self.subTest(**kw):
                off = trend(self.p, **kw)
                on = trend(self.p, **kw, short_filter=FILTER, funding_signal=self.signal)
                s = self.signal
                cases = {'short, F > 0': (off < 0) & (s > 0), 'short, F = 0': (off < 0) & (s == 0),
                         'short, F < 0': (off < 0) & (s < 0), 'short, F NaN': (off < 0) & s.isna(),
                         'long, F < 0': (off > 0) & (s < 0), 'long, F NaN': (off > 0) & s.isna()}
                for case, mask in cases.items():
                    self.assertGreater(int(mask.sum().sum()), 20, f'the fixture lacks "{case}"')
                expected = off.where(~((off < 0) & ~(s >= 0)), 0.0)
                pd.testing.assert_frame_equal(on, expected, check_exact=True)
                kept, dropped = (off < 0) & (s >= 0), (off < 0) & ~(s >= 0)
                pd.testing.assert_frame_equal(on.where(kept), off.where(kept), check_exact=True)  # shorts at F >= 0
                self.assertTrue((on.where(dropped).fillna(0.0) == 0).all().all())                 # the rest flat
                longs = off >= 0
                pd.testing.assert_frame_equal(on.where(longs), off.where(longs), check_exact=True)  # longs untouched
                self.assertTrue((on >= off).all().all())
                self.assertTrue((on.abs().sum(axis=1) <= off.abs().sum(axis=1)).all())  # gross only falls

    def test_a_nan_signal_drops_every_short_and_keeps_every_long(self):
        off = trend(self.p)
        on = trend(self.p, short_filter=FILTER, funding_signal=pd.DataFrame(np.nan, index=self.idx, columns=COINS))
        pd.testing.assert_frame_equal(on, off.clip(lower=0.0), check_exact=True)
        self.assertLess(off.min().min(), 0)

    def test_a_nonnegative_signal_changes_nothing_and_zero_allows_the_short(self):
        off = trend(self.p)
        for value in (0.0, 2.0 ** -10):
            on = trend(self.p, short_filter=FILTER, funding_signal=pd.DataFrame(value, index=self.idx, columns=COINS))
            pd.testing.assert_frame_equal(on, off, check_exact=True)

    def test_the_filter_reads_each_row_s_own_signal_between_rebalances(self):
        """A short dropped mid-period comes back at its held weight while the signal is >= 0 again."""
        off = trend(self.p, rebalance=14)
        phase = np.arange(len(off)) % 14  # _every changes targets on phase 0 rows only
        mid = (off['BTC/USD'] < 0) & (phase != 0) & (phase != 13)
        day = mid[mid].index[40]
        nxt = day + pd.Timedelta(days=1)
        self.assertEqual(off.loc[nxt, 'BTC/USD'], off.loc[day, 'BTC/USD'])  # the same held short the next row
        signal = pd.DataFrame(1.0, index=self.idx, columns=COINS)
        signal.loc[day, 'BTC/USD'] = -1.0
        on = trend(self.p, rebalance=14, short_filter=FILTER, funding_signal=signal)
        self.assertEqual(on.loc[day, 'BTC/USD'], 0.0)
        self.assertEqual(on.loc[nxt, 'BTC/USD'], off.loc[nxt, 'BTC/USD'])
        others = on.index != day
        pd.testing.assert_frame_equal(on.loc[others], off.loc[others], check_exact=True)

    def test_refusals(self):
        with self.assertRaisesRegex(ValueError, 'needs the lagged funding signal'):
            trend(self.p, short_filter=FILTER)  # spot experiments never receive it
        with self.assertRaisesRegex(ValueError, 'needs the lagged funding signal'):
            trend(self.p, short_filter=FILTER, funding_signal=None)
        with self.assertRaisesRegex(ValueError, 'unknown short_filter'):
            trend(self.p, short_filter='funding', funding_signal=self.signal)
        with self.assertRaisesRegex(ValueError, 'no funding signal column'):
            trend(self.p, short_filter=FILTER, funding_signal=self.signal[['BTC/USD']])
        with self.assertRaisesRegex(ValueError, 'does not cover'):
            trend(self.p, short_filter=FILTER, funding_signal=self.signal.iloc[1:])

    def test_a_spot_style_call_with_signals_needs_the_signal_too(self):
        p = etf_panel()
        with self.assertRaisesRegex(ValueError, 'needs the lagged funding signal'):
            STRATEGIES['crypto_trend_ls'](p, signals={'IBIT': 'BTC/USD', 'ETHA': 'ETH/USD'}, short_filter=FILTER)


# --------------------------------------------------------------------------- no lookahead
class NoLookahead(unittest.TestCase):
    def setUp(self):
        self.p = perp_panel()
        self.idx = self.p['close'].index
        self.signal = regime_signal(self.idx, COINS)
        self.cuts = [500, 777, 1000, 1234, 1500, 1800]

    def run_on(self, p, signal, **kw):
        return trend(p, **kw, short_filter=FILTER, funding_signal=signal)

    def test_truncating_prices_and_signal_after_t_never_changes_targets_up_to_t(self):
        for kw in ({}, {'lookback': 112, 'rebalance': 14}):
            full = self.run_on(self.p, self.signal, **kw)
            for cut in self.cuts:
                with self.subTest(cut=cut, **kw):
                    part = self.run_on({k: v.iloc[:cut + 1] for k, v in self.p.items()}, self.signal.iloc[:cut + 1],
                                       **kw)
                    pd.testing.assert_frame_equal(part, full.iloc[:cut + 1], check_exact=True)

    def test_perturbing_prices_and_signal_after_t_never_changes_targets_up_to_t(self):
        full = self.run_on(self.p, self.signal)
        for cut in self.cuts:
            with self.subTest(cut=cut):
                after = np.arange(len(self.idx)) > cut
                close = self.p['close'].copy()
                close.loc[after] = close.loc[after] * np.where(np.arange(after.sum())[:, None] % 2, 0.7, 1.4)
                signal = self.signal.copy()
                signal.loc[after] = -signal.loc[after].fillna(1.0)  # flips every sign and fills every NaN
                moved = self.run_on(ohlcv(close), signal)
                pd.testing.assert_frame_equal(moved.iloc[:cut + 1], full.iloc[:cut + 1], check_exact=True)
                self.assertFalse(moved.iloc[cut + 1:].equals(full.iloc[cut + 1:]))  # the perturbation is visible


# --------------------------------------------------------------------------- through the registry (#624 path)
def raw_funding(index_start, end):
    """data.funding's shape: per coin, daily summed rates on UTC days with negative, zero-ish and positive regimes,
    and a 5-day outage on BTC (no prints) so some windows are NaN."""
    out = {}
    for i, coin in enumerate(COINS):
        days = pd.date_range(index_start[coin], end, freq='D')
        k = lcg(624 + i, len(days)) % 301 - 150                       # noise in [-150, 150] / 1e6
        regime = np.where((np.arange(len(days)) // (37 + 11 * i)) % 2 == 0, 250, -250)
        rates = pd.Series((regime + k) / 1_000_000, index=days)
        if coin == 'BTC/USD':
            rates = rates.drop(pd.date_range('2021-03-03', periods=5, freq='D'))
        rates.attrs['source'] = 'binance'
        out[coin] = rates
    return out


def served(series):
    def funding(symbol, refresh=False):
        out = series[symbol].copy()
        out.attrs = dict(series[symbol].attrs)
        return out
    return funding


class ThroughTheRegistry(unittest.TestCase):
    """registry.simulate on the committed toml hands crypto_trend_ls the lagged signal; the strategy is spied on to
    see the target it returns."""

    def setUp(self):
        self.exp = registry.Experiment.load(NAME)
        self.prices = perp_panel()
        self.series = raw_funding({'BTC/USD': '2019-09-10', 'ETH/USD': '2019-11-27'}, '2022-12-31')
        self.calls = []
        real = STRATEGIES['crypto_trend_ls']

        def spy(p, funding_signal=None, **kw):
            target = real(p, funding_signal=funding_signal, **kw)
            self.calls.append({'signal': funding_signal, 'target': target, 'config': kw})
            return target

        patcher = patch.dict(registry.STRATEGIES, crypto_trend_ls=spy)
        patcher.start()
        self.addCleanup(patcher.stop)

    def simulate(self, series=None, prices=None, cfg=None):
        self.calls.clear()
        with patch.object(registry.data, 'funding', served(series or self.series)):
            result = registry.simulate(self.exp, prices or self.prices, cfg or self.exp.configs()[0],
                                       self.exp.stress_cost_bps)
        return self.calls[-1], result

    def test_the_committed_toml_is_the_pre_registration(self):
        exp = self.exp
        self.assertEqual(registry.gate_problems(exp), [])
        self.assertEqual((exp.strategy, exp.universe, exp.instrument, exp.benchmark),
                         ('crypto_trend_ls', COINS, 'perp', 'BTC/USD'))
        self.assertEqual((tuple(exp.dev), tuple(exp.holdout)), (('2019-10-01', '2022-12-31'), ('2023-01-01', None)))
        self.assertEqual((exp.cost_bps, exp.stress_cost_bps, exp.live), (10, 20, False))
        self.assertEqual(exp.trial_family, ['crypto-trend-ls-perp'])
        self.assertEqual(exp.promotion, registry.DEFAULT_PROMOTION)
        self.assertEqual(exp.funding_multipliers(), backtest.FUNDING_STRESS)
        # [fixed] eligible_from: the contract-eligibility amendment (68ecbe83, ASTRA-RISK271), tested in
        # tests/test_crypto_trend_ls_eligibility.py
        eligible = {'BTC/USD': '2019-09-14', 'ETH/USD': '2019-11-30'}
        self.assertEqual(exp.configs(), [config(lookback=lb, rebalance=rb, short_filter=FILTER, eligible_from=eligible)
                                         for lb in (28, 112) for rb in (7, 14)])

    def test_the_strategy_receives_the_lagged_signal_and_shorts_only_where_it_is_nonnegative(self):
        for cfg in self.exp.configs():
            with self.subTest(**cfg):
                call, result = self.simulate(cfg=cfg)
                index = self.prices['close'].index
                pd.testing.assert_frame_equal(call['signal'], registry.lagged_funding(self.series, index),
                                              check_exact=True)
                self.assertEqual(call['signal'].attrs['funding_source'], 'binance')
                target, signal = call['target'], call['signal']
                self.assertTrue((~(target < 0) | (signal >= 0)).all().all())
                self.assertGreater(int((target < 0).sum().sum()), 50)
                self.assertGreater(int(((signal < 0) | signal.isna()).sum().sum()), 50)
                # next_open: the position held on row t+1 is row t's target, so a short is held on t+1 only when
                # row t's signal (decided at 00:00 UTC t+1) was >= 0
                held = result.weights.reindex(columns=COINS)
                decided = signal.shift(1).reindex(held.index)
                self.assertTrue((~(held < 0) | (decided >= 0)).all().all())
                self.assertGreater(int((held < 0).sum().sum()), 50)

    def test_funding_or_prices_after_a_day_never_change_targets_or_positions_on_or_before_it(self):
        """Funding values of days >= cut, prices after cut, and dropping every print after day cut (what a live run
        knows at row cut's decision, 00:00 UTC cut+1) never move targets or weights on rows <= cut."""
        base, base_result = self.simulate()
        for cut in pd.date_range('2020-02-01', '2022-10-01', freq='97D'):
            later = {s: r.where(r.index < cut, r * -3 + 0.001) for s, r in self.series.items()}
            known = {s: r[r.index <= cut] for s, r in self.series.items()}
            close = self.prices['close'].copy()
            close.loc[close.index > cut] *= 1.5
            for what, series, prices in (('funding perturbed', later, None), ('funding known', known, None),
                                         ('prices perturbed', None, ohlcv(close))):
                with self.subTest(what, cut=str(cut.date())):
                    call, result = self.simulate(series=series, prices=prices)
                    pd.testing.assert_frame_equal(call['target'].loc[:cut], base['target'].loc[:cut],
                                                  check_exact=True)
                    pd.testing.assert_frame_equal(result.weights.loc[:cut], base_result.weights.loc[:cut],
                                                  check_exact=True)
                    after = cut + pd.Timedelta(days=1)
                    self.assertFalse(call['target'].loc[after:].equals(base['target'].loc[after:]))  # it is visible


if __name__ == '__main__':
    unittest.main()
