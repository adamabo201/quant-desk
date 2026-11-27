"""#624 perps research plumbing: a one-day-lagged funding signal for perps strategies, and a ``[funding_stress]`` table.

Both are off by default and byte-identical when off. The Golden cases run crypto-trend-ls-perp (registry.develop with
its committed toml and strategy) and perp-funding-carry (lab.research.studies.funding_carry) on a frozen synthetic panel and
compare their trial rows with the rows the pre-change code produced (develop at 9d75441b). Only crypto-trend-ls-perp's
golden is evidence that the off path is unchanged: lab.research.studies.funding_carry never calls registry.simulate,
backtest.run, Experiment.funding, develop or holdout, so its golden pins the study (the issue names it) but would pass
whatever #624 did. The reproduction of the committed trial rows from the real Binance and xvenue caches is in the PR:
CI has no cache, so it cannot run here.

Synthetic only: temp RESULTS, TRIALS and EXPERIMENTS, patched data reads; nothing touches the repo or the network.
"""
import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research import backtest, registry

COINS = ['BTC/USD', 'ETH/USD']


# --------------------------------------------------------------------------- frozen synthetic inputs
def frozen_prices(symbols, start, end, seed):
    """Daily OHLCV on every UTC day. Steps are integers / 10_000, so the panel is the same bytes on every platform."""
    idx = pd.date_range(start, end, freq='D')
    rng = np.random.default_rng(seed)
    close, open_ = {}, {}
    for i, symbol in enumerate(symbols):
        c = 100.0 * (1 + i) * np.cumprod(1 + rng.integers(-400, 421, len(idx)) / 10_000)
        gap = 1 + rng.integers(-20, 21, len(idx)) / 100_000
        close[symbol] = c
        open_[symbol] = np.concatenate([[c[0]], c[:-1]]) * gap
    close, open_ = pd.DataFrame(close, index=idx), pd.DataFrame(open_, index=idx)
    return {'open': open_, 'high': np.maximum(open_, close) * 1.01, 'low': np.minimum(open_, close) * 0.99,
            'close': close, 'volume': close * 0 + 1000.0}


def frozen_funding(starts, end, seed, source='binance'):
    """``lab.data.loaders.funding``'s shape: per symbol, the day's summed rate on UTC days (from its start), attrs['source']."""
    rng = np.random.default_rng(seed)
    out = {}
    for symbol, start in starts.items():
        idx = pd.date_range(start, end, freq='D')
        rates = pd.Series(rng.integers(-150, 451, len(idx)) / 1_000_000, index=idx)
        rates.attrs['source'] = source
        out[symbol] = rates
    return out


def served(series):
    """A ``data.funding`` stand-in that serves a fresh copy (with its attrs) of each symbol's series."""
    def funding(symbol, refresh=False):
        out = series[symbol].copy()
        out.attrs = dict(series[symbol].attrs)
        return out
    return funding


def panel_reader(prices):
    return lambda symbols, refresh=False: {f: frame[list(symbols)].copy() for f, frame in prices.items()}


def canon(rows):
    # The input stamp (#1939) names the checkout and data, not the computation this golden pins; the robustness
    # diagnostics (#2700) are derived from the pinned statistics.
    drop = ('at', *registry.TRIAL_STAMP, *registry.TRIAL_DIAGNOSTICS)
    return json.dumps([{k: v for k, v in row.items() if k not in drop} for row in rows], sort_keys=True, default=str)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


# --------------------------------------------------------------------------- golden: nothing changes when off
# Produced by the pre-change code (develop 9d75441b, before #624) from the builders above; see trend_ls_golden and
# carry_golden. A real-data reproduction of the committed rows (6 and 36, byte-identical) is in the PR.
TREND_LS_ROWS_SHA256 = 'affce1c98c63706387a096db4c27590c97e30ae57b0dce64add55cea5deb76e7'
TREND_LS_STATE_SHA256 = '8c763f6ccc81c87647a2c0e80e229532d19e55ba2910351748cc85021bba60f9'  # selected, dev_dsr, trials, dev_stats, grid_sharpes, gap
TREND_LS_SHARPES = [0.870566, 0.844748, 1.23903, 0.638924, 1.408449, 1.243564]
CARRY_ROWS_SHA256 = '31fd4193da6412b96f95bdc058e902302df0596a744107cb1332b000ba7cd870'


def trend_ls_golden():
    """registry.develop('crypto-trend-ls-perp') (the committed toml and crypto_trend_ls) on the frozen panel, in temp
    RESULTS/TRIALS: its trial rows (minus the timestamp) and the state fields develop derives from them."""
    prices = frozen_prices(COINS, '2017-08-17', '2022-03-31', 624)
    series = frozen_funding({'BTC/USD': '2019-09-10', 'ETH/USD': '2019-11-27'}, '2022-03-31', 6241)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(registry, 'RESULTS', root), patch.object(registry, 'TRIALS', root / 'trials.jsonl'), \
                patch.object(registry.data, 'panel', panel_reader(prices)), \
                patch.object(registry.data, 'funding', served(series)):
            state = registry.develop('crypto-trend-ls-perp')
            rows = [json.loads(line) for line in (root / 'trials.jsonl').read_text().splitlines()]
    picked = {k: state[k] for k in ('selected', 'dev_dsr', 'trials', 'dev_stats', 'grid_sharpes', 'dev_funding_gap')}
    return rows, json.dumps(picked, sort_keys=True, default=str)


def carry_inputs(seed=6242):
    """Frozen per-venue funding prints (8-hourly) and daily spot/perp closes for lab.research.studies.funding_carry."""
    from lab.research.studies import funding_carry as fc
    rng = np.random.default_rng(seed)
    days = pd.date_range('2021-11-01', '2024-02-02', freq='D')
    prints, closes = {}, {}
    for venue in fc.VENUES:
        start = '2023-05-12' if venue == 'hyperliquid' else '2021-12-01'
        stamps = pd.date_range(start, '2024-02-01', freq='8h') + pd.Timedelta(milliseconds=5)
        for coin in fc.COINS:
            prints[venue, coin] = pd.Series(rng.integers(-60, 181, len(stamps)) / 1_000_000, index=stamps,
                                            name='rate')
            spot = 100.0 * np.cumprod(1 + rng.integers(-300, 311, len(days)) / 10_000)
            closes[venue, coin, 'spot'] = pd.Series(spot, index=days, name='close')
            closes[venue, coin, 'perp'] = pd.Series(spot * (1 + rng.integers(-20, 21, len(days)) / 100_000),
                                                    index=days, name='close')
    return prints, closes


def carry_golden():
    """perp-funding-carry's 36 development trial rows, built as lab.research.studies.funding_carry.main builds them. The study
    books funding itself and never goes through registry.simulate or backtest.run, so this pins the study; it is not
    evidence about the #624 path (crypto-trend-ls-perp's golden is)."""
    from lab.research.studies import funding_carry as fc
    from lab.research.studies import xvenue_common as xc
    prints, closes = carry_inputs()
    with patch.object(fc.xd, 'funding', lambda venue, coin: prints[venue, coin].copy()), \
            patch.object(fc.xd, 'daily_close', lambda venue, coin, market: closes[venue, coin, market].copy()):
        data = fc.load()
    days = pd.date_range(min(x['start'] for x in data.values()) - pd.Timedelta(days=30), '2024-01-31', freq='D')
    rows = []
    for c in fc.configs():
        s = xc.stats(fc.run_config(data, c, days)['returns'].loc[fc.DEV[0]:fc.DEV[1]])
        rows.append({'experiment': fc.EXPERIMENT, 'kind': 'crypto_study', 'start': fc.DEV[0], 'end': fc.DEV[1],
                     'config': c, 'days': s.get('days'), 'cagr': s.get('cagr'), 'sharpe': s.get('sharpe'),
                     'max_dd': s.get('max_dd'), 't_stat': s.get('t_stat'), 'sr_per_period': s.get('sr_per_period')})
    return rows


class Golden(unittest.TestCase):
    """funding_stress off (no table): both perps experiments' trial rows are byte-identical to the pre-change code.
    Only the crypto-trend-ls-perp case runs code #624 changed (see the module docstring)."""

    def test_crypto_trend_ls_perp_trial_rows_are_byte_identical(self):
        rows, state = trend_ls_golden()
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(r['funding_source'] == 'binance' and r['funding_from'] == '2019-11-27' for r in rows))
        self.assertFalse(any('funding_stress' in r for r in rows))
        self.assertEqual([r['sharpe'] for r in rows], TREND_LS_SHARPES)
        self.assertEqual(sha(canon(rows)), TREND_LS_ROWS_SHA256, canon(rows))
        self.assertEqual(sha(state), TREND_LS_STATE_SHA256, state)

    def test_perp_funding_carry_trial_rows_are_byte_identical(self):
        rows = carry_golden()
        self.assertEqual(len(rows), 36)
        self.assertEqual(sha(canon(rows)), CARRY_ROWS_SHA256, canon(rows))

    def test_off_books_funding_with_the_pre_change_formula_bit_for_bit(self):
        prices, target, rates = booking_fixture()
        for execution in ('next_open', 'close'):
            with self.subTest(execution):
                daily = backtest.run(prices, target, execution, 12, 0.0, rates).daily
                legs = backtest.to_legs(target, execution)
                close = prices['close']
                intra = legs.intraday.reindex_like(close).fillna(0.0)
                intra = intra.where(close.notna() & prices['open'].notna(), 0.0)
                before = (intra * rates.reindex_like(close).fillna(0.0)).sum(axis=1)  # backtest.run before #624
                pd.testing.assert_series_equal(daily['funding'], before.loc[daily.index], check_exact=True,
                                               check_names=False)
                self.assertTrue((daily['net'] == daily['gross'] - daily['cost'] - daily['borrow']
                                 - daily['funding']).all())


def booking_fixture():
    prices = frozen_prices(COINS, '2020-01-01', '2020-12-31', 7)
    target = pd.DataFrame({'BTC/USD': 0.6, 'ETH/USD': -0.4}, index=prices['close'].index)
    target.iloc[::5] *= -1  # both sides on both coins
    rates = pd.concat(frozen_funding({c: '2020-02-01' for c in COINS}, '2020-12-31', 8), axis=1)
    rates.columns = COINS
    return prices, target, rates.reindex(prices['close'].index)  # NaN before February: booked as zero, as before


class CommittedTomls(unittest.TestCase):
    def test_committed_perps_tomls_have_no_stress_and_pass_the_gate(self):
        """The perps experiments committed before #624: no table, and no backtest strategy that uses the signal
        (crypto-funding-contrarian reads funding through its own ``funding`` argument), so their rows cannot move.
        A5 (#616) gave crypto_trend_ls a ``funding_signal`` parameter, so crypto-trend-ls-perp is now handed the
        signal; only a ``short_filter`` reads it, its toml sets none, and Golden pins that its rows did not move."""
        for name in ('crypto-trend-ls-perp', 'perp-funding-carry', 'crypto-weekend-reversal', 'rsi-divergence-crypto',
                     'cross-venue-funding-spread', 'crypto-funding-contrarian'):
            with self.subTest(name):
                exp = registry.Experiment.load(name)
                self.assertEqual(registry.gate_problems(exp), [])
                self.assertIsNone(exp.funding_stress)
                self.assertIsNone(exp.funding_multipliers())
                if exp.kind == 'backtest':
                    asks = registry.wants_funding_signal(registry.STRATEGIES[exp.strategy])
                    self.assertEqual(asks, exp.strategy == 'crypto_trend_ls')
                    if asks:
                        self.assertTrue(all(c.get('short_filter') is None for c in exp.configs()))


# --------------------------------------------------------------------------- the lagged funding signal
def day(s):
    return pd.Timestamp(s)


class LaggedFunding(unittest.TestCase):
    def test_the_7_day_mean_through_the_day_before_the_row(self):
        idx = pd.date_range('2021-01-01', periods=13, freq='D')
        rates = pd.Series(np.arange(1.0, 12.0), index=idx[:11])  # prints on Jan 1-11 only
        out = registry.lagged_funding({'BTC/USD': rates}, idx)['BTC/USD']
        self.assertEqual((registry.FUNDING_SIGNAL_DAYS, registry.FUNDING_SIGNAL_LAG), (7, 1))
        self.assertTrue(out.loc[:'2021-01-08'].isna().all())  # Jan 8's window (Jan 1-7) holds the first day
        self.assertEqual(out.loc[day('2021-01-09')], 5.0)     # mean of Jan 2-8
        self.assertEqual(out.loc[day('2021-01-10')], 6.0)     # mean of Jan 3-9: the row's own day is not used
        self.assertEqual(out.loc[day('2021-01-11')], 7.0)     # mean of Jan 4-10
        self.assertTrue(math.isnan(out.loc[day('2021-01-12')]))  # Jan 5-11 holds the newest day, maybe in progress
        self.assertTrue(math.isnan(out.loc[day('2021-01-13')]))  # Jan 12 has no print: never stale

    def test_a_day_without_a_print_blanks_every_window_that_holds_it_or_its_neighbours(self):
        idx = pd.date_range('2021-01-01', '2021-01-31', freq='D')
        rates = pd.Series(1e-4, index=idx).drop(day('2021-01-15'))
        out = registry.lagged_funding({'BTC/USD': rates}, idx)['BTC/USD']
        self.assertTrue(out.loc['2021-01-09':'2021-01-14'].eq(1e-4).all())  # windows Jan 2-8 .. Jan 7-13
        # Windows Jan 8-14 .. Jan 16-22 hold Jan 15 (no print) or a day next to it (Jan 14, Jan 16), which may be
        # partial: the venue stopped or resumed printing that day.
        self.assertTrue(out.loc['2021-01-15':'2021-01-23'].isna().all())
        self.assertTrue(out.loc['2021-01-24':].eq(1e-4).all())

    def test_symbols_are_independent_and_listing_dates_differ(self):
        idx = pd.date_range('2021-01-01', periods=30, freq='D')
        series = {'BTC/USD': pd.Series(1e-4, index=idx), 'SOL/USD': pd.Series(2e-4, index=idx[15:])}
        out = registry.lagged_funding(series, idx)
        self.assertEqual(list(out.columns), ['BTC/USD', 'SOL/USD'])
        self.assertTrue(out['BTC/USD'].iloc[:8].isna().all())
        self.assertTrue(out['BTC/USD'].iloc[8:].eq(1e-4).all())   # from Jan 9: Jan 2-8
        self.assertTrue(out['SOL/USD'].iloc[:23].isna().all())    # listed Jan 16, a day that may be partial
        self.assertTrue(out['SOL/USD'].iloc[23:].eq(2e-4).all())  # from Jan 24: Jan 17-23

    def test_funding_after_a_day_never_changes_the_signal_on_or_before_it(self):
        """Values: perturbing days >= cut leaves rows <= cut alone (the row's own day is not read). Presence: the
        prints known at row t's decision (its close, 00:00 UTC t+1) are days <= t, and keeping only those leaves rows
        <= t alone, though day t is then the newest day."""
        series = frozen_funding({c: '2020-01-01' for c in COINS}, '2020-04-30', 11)
        idx = pd.date_range('2019-12-20', '2020-05-10', freq='D')
        base = registry.lagged_funding(series, idx)
        changed = 0
        for cut in pd.date_range('2020-01-05', '2020-04-30', freq='D'):
            later = {s: r.where(r.index < cut, r + 0.5) for s, r in series.items()}
            known = {s: r[r.index <= cut] for s, r in series.items()}
            for name, other in (('perturbed', later), ('known at the decision', known)):
                out = registry.lagged_funding(other, idx)
                pd.testing.assert_frame_equal(out.loc[:cut], base.loc[:cut], check_exact=True,
                                              obj=f'{name} from {cut.date()}')
            after = cut + pd.Timedelta(days=1)
            if base.loc[after].notna().all():  # the next row's window reads day ``cut``
                moved = registry.lagged_funding(later, idx).loc[after]
                self.assertTrue((moved.notna() & (moved != base.loc[after])).all())
                changed += 1
        self.assertGreater(changed, 100)

    def test_bad_inputs_are_refused(self):
        idx = pd.date_range('2021-01-01', periods=10, freq='D')
        intraday = pd.Series(1e-4, index=idx + pd.Timedelta(hours=8))
        with self.assertRaises(ValueError):
            registry.lagged_funding({'BTC/USD': intraday}, idx)
        with self.assertRaises(ValueError):
            registry.lagged_funding({'BTC/USD': pd.Series(1e-4, index=idx.append(idx[:1]))}, idx)
        with self.assertRaises(ValueError):
            registry.lagged_funding({'BTC/USD': pd.Series(1e-4, index=idx)}, idx.tz_localize('UTC'))
        with self.assertRaises(ValueError):  # rows that are not UTC days would match no funding day: all NaN
            registry.lagged_funding({'BTC/USD': pd.Series(1e-4, index=idx)}, idx + pd.Timedelta(hours=5))
        empty = registry.lagged_funding({'BTC/USD': pd.Series([], dtype=float)}, idx)
        self.assertTrue(empty['BTC/USD'].isna().all())


def funding_prints(start, end, seed, every='8h'):
    """Per-print funding as the venue stamps it (a few ms after the hour), for the stamp-level tests."""
    stamps = pd.date_range(start, end, freq=every) + pd.Timedelta(milliseconds=3)
    rng = np.random.default_rng(seed)
    return pd.Series(rng.integers(-150, 451, len(stamps)) / 1_000_000, index=stamps)


def day_sums(prints):
    """``lab.data.loaders.funding``'s aggregation: the sum of each UTC day's prints, on the days that have one."""
    return prints.groupby(prints.index.normalize()).sum()


class StampedFunding(unittest.TestCase):
    """The signal against print timestamps. Row t is the UTC day t's bar, decided at its close (00:00 UTC t+1)."""

    def setUp(self):
        self.prints = funding_prints('2021-01-01 00:00', '2021-04-30 16:00', 31)
        self.idx = pd.date_range('2021-01-01', '2021-05-05', freq='D')
        self.full = registry.lagged_funding({'BTC/USD': day_sums(self.prints)}, self.idx)['BTC/USD']

    def signal(self, prints):
        return registry.lagged_funding({'BTC/USD': day_sums(prints)}, self.idx)['BTC/USD']

    def test_prints_stamped_at_or_after_the_decision_never_change_the_row(self):
        for t in pd.date_range('2021-01-09', '2021-04-29', freq='D'):
            decision = t + pd.Timedelta(days=1)
            known = self.prints[self.prints.index < decision]
            moved = self.prints.where(self.prints.index < decision, self.prints + 0.25)
            for name, prints in (('known at the decision', known), ('later prints moved', moved)):
                got = self.signal(prints)
                self.assertEqual(got.loc[t], self.full.loc[t], f'{name}, row {t.date()}')
                self.assertTrue(np.isfinite(got.loc[t]))
            for hours in (8, 16):  # also with the decision day partly printed
                partial = self.prints[self.prints.index < decision + pd.Timedelta(hours=hours)]
                self.assertEqual(self.signal(partial).loc[t], self.full.loc[t])

    def test_the_rows_own_day_is_one_day_more_than_the_minimum_lag(self):
        """Day t's prints (00:00, 08:00 and 16:00 UTC of t) are stamped before row t's decision, but only row t+1
        reads them: at the decision the newest window day is t-1, so its newest print is 32 hours old."""
        for t in pd.date_range('2021-01-09', '2021-04-28', freq='D'):
            on_t = (self.prints.index >= t) & (self.prints.index < t + pd.Timedelta(days=1))
            got = self.signal(self.prints.where(~on_t, self.prints + 0.25))
            self.assertEqual(got.loc[t], self.full.loc[t])
            self.assertNotEqual(got.loc[t + pd.Timedelta(days=1)], self.full.loc[t + pd.Timedelta(days=1)])
        newest_used = self.prints[self.prints.index < day('2021-03-10')].index[-1]
        self.assertEqual(day('2021-03-11') - newest_used.floor('h'), pd.Timedelta(hours=32))  # row Mar 10

    def test_a_partial_newest_or_first_day_never_enters_a_window(self):
        d = day('2021-03-01')
        cut = self.prints[self.prints.index < d + pd.Timedelta(hours=10)]  # day D printed at 00:00 and 08:00 only
        got = self.signal(cut)
        self.assertTrue(np.isfinite(self.full.loc[d + pd.Timedelta(days=1)]))
        self.assertTrue(math.isnan(got.loc[d + pd.Timedelta(days=1)]))  # its window D-6 .. D holds the partial day
        self.assertEqual(got.loc[d], self.full.loc[d])                    # D-7 .. D-1 are complete
        late = self.prints[self.prints.index >= day('2021-01-01 08:00')]  # listed at 08:00: Jan 1 has 2 prints
        got = self.signal(late)
        self.assertTrue(got.loc[:'2021-01-08'].isna().all())  # Jan 8's window (Jan 1-7) holds the partial first day
        self.assertAlmostEqual(got.loc[day('2021-01-09')], day_sums(late).loc['2021-01-02':'2021-01-08'].mean(),
                               delta=1e-15)  # Jan 9's window (Jan 2-8) is the first without it

    def test_a_venue_on_four_hour_funding_is_read_the_same_way(self):
        prints = funding_prints('2021-01-01 00:00', '2021-02-28 20:00', 32, every='4h')
        for t in pd.date_range('2021-01-09', '2021-02-26', freq='D'):
            known = prints[prints.index < t + pd.Timedelta(days=1)]
            self.assertEqual(registry.lagged_funding({'X': day_sums(known)}, self.idx)['X'].loc[t],
                             registry.lagged_funding({'X': day_sums(prints)}, self.idx)['X'].loc[t])


def perp_experiment(strategy='probe', **kw):
    base = dict(name='synthetic-perp', hypothesis='offline fixture', strategy=strategy, universe=list(COINS),
                benchmark='BTC/USD', dev=('2020-03-01', '2020-12-31'), holdout=('2021-01-01', None),
                instrument='perp', cost_bps=7, stress_cost_bps=12, live=False,
                promotion=dict(registry.DEFAULT_PROMOTION))
    base.update(kw)
    return registry.Experiment(**base)


class SignalStrategies(unittest.TestCase):
    """Strategies: one that asks for the signal (names ``funding_signal``) and one that does not."""

    def setUp(self):
        self.calls = []

        def probe(p, scale=0.5, funding_signal=None):
            """Short a coin whose lagged funding is positive, long one whose funding is negative, flat without one."""
            self.calls.append({'scale': scale, 'funding_signal': funding_signal})
            sig = funding_signal.reindex(index=p['close'].index, columns=p['close'].columns)
            target = (-np.sign(sig) * scale).fillna(0.0)
            self.calls[-1]['target'] = target
            return target

        def plain(p, scale=0.5, **kwargs):
            self.calls.append({'scale': scale, 'kwargs': kwargs})
            return pd.DataFrame(-scale, index=p['close'].index, columns=p['close'].columns)

        def scribble(p, scale=0.5, funding_signal=None):
            """Writes into the signal it was handed, after noting what it saw."""
            self.calls.append({'scale': scale, 'seen': float(funding_signal.abs().sum().sum()),
                               'source': funding_signal.attrs.get('funding_source')})
            funding_signal.iloc[:, :] = 0.0
            return pd.DataFrame(-scale, index=p['close'].index, columns=p['close'].columns)

        for patcher in (patch.dict(registry.STRATEGIES, probe=probe, plain=plain, scribble=scribble),
                        patch.dict(registry.EXECUTION, probe='next_open', plain='next_open', scribble='next_open')):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.prices = frozen_prices(COINS, '2019-12-01', '2021-06-30', 21)
        self.series = frozen_funding({c: '2019-12-01' for c in COINS}, '2021-06-30', 22)


class SignalInput(SignalStrategies):
    def test_only_a_strategy_that_names_the_parameter_asks(self):
        self.assertTrue(registry.wants_funding_signal(registry.STRATEGIES['probe']))
        self.assertFalse(registry.wants_funding_signal(registry.STRATEGIES['plain']))  # **kwargs is not asking
        self.assertTrue(registry.wants_funding_signal(lambda p, *, lookback=7, funding_signal=None: p))
        self.assertFalse(registry.wants_funding_signal(lambda p, funding=None: p))
        self.assertFalse(registry.wants_funding_signal(lambda p, *funding_signal: p))

    def test_a_strategy_that_does_not_ask_is_called_exactly_as_before(self):
        exp = perp_experiment('plain')
        with patch.object(registry.data, 'funding', served(self.series)), \
                patch.object(exp, 'funding_signal', side_effect=AssertionError('no signal read')):
            registry.simulate(exp, self.prices, {'scale': 0.25}, 12)
        self.assertEqual(self.calls, [{'scale': 0.25, 'kwargs': {}}])

    def test_a_spot_experiment_never_reads_funding_and_passes_no_signal(self):
        exp = perp_experiment('probe', instrument='spot', universe=['SPY', 'QQQ'], benchmark='SPY')
        prices = {f: frame.set_axis(['SPY', 'QQQ'], axis=1) for f, frame in self.prices.items()}
        with patch.object(registry.data, 'funding', side_effect=AssertionError('no funding read')), \
                self.assertRaises(AttributeError):  # the probe's own default (None) reached it: nothing was passed
            registry.simulate(exp, prices, {}, 12)
        self.assertIsNone(self.calls[0]['funding_signal'])

    def test_the_strategy_receives_the_lagged_signal_with_its_provenance(self):
        exp = perp_experiment('probe')
        with patch.object(registry.data, 'funding', served(self.series)):
            registry.simulate(exp, self.prices, {}, 12)
        got = self.calls[0]['funding_signal']
        pd.testing.assert_frame_equal(got, registry.lagged_funding(self.series, self.prices['close'].index),
                                      check_exact=True)
        self.assertEqual((got.attrs['funding_source'], got.attrs['funding_from']), ('binance', '2019-12-01'))

    def test_funding_after_a_day_never_changes_targets_or_positions_on_or_before_it(self):
        """Values of days >= cut never move targets <= cut; keeping only the days known at row cut's decision (its
        close, 00:00 UTC cut+1: days <= cut) never moves them either."""
        exp = perp_experiment('probe')

        def run(series):
            self.calls.clear()
            with patch.object(registry.data, 'funding', served(series)):
                result = registry.simulate(exp, self.prices, {}, 12)
            return self.calls[0]['target'], result

        base_target, base = run(self.series)
        self.assertGreater((base_target != 0).sum().sum(), 300)
        for cut in pd.date_range('2020-01-10', '2021-06-20', freq='37D'):
            later = {s: r.where(r.index < cut, r - 0.5) for s, r in self.series.items()}
            known = {s: r[r.index <= cut] for s, r in self.series.items()}
            for name, series in (('perturbed', later), ('known at the decision', known)):
                target, result = run(series)
                pd.testing.assert_frame_equal(target.loc[:cut], base_target.loc[:cut], check_exact=True,
                                              obj=f'{name} from {cut.date()}')
                pd.testing.assert_frame_equal(result.weights.loc[:cut], base.weights.loc[:cut], check_exact=True)
            self.assertFalse(run(later)[0].loc[cut + pd.Timedelta(days=1):].equals(
                base_target.loc[cut + pd.Timedelta(days=1):]))  # the next day's decision reads day ``cut``

    def test_a_signal_from_another_source_than_the_pnl_is_refused(self):
        exp = perp_experiment('probe')
        okx = {s: r.copy() for s, r in self.series.items()}
        for r in okx.values():
            r.attrs['source'] = 'okx'
        signal = registry.lagged_funding(okx, self.prices['close'].index)
        signal.attrs.update({'funding_source': 'okx', 'funding_from': '2019-12-01'})
        with patch.object(registry.data, 'funding', served(self.series)), self.assertRaises(ValueError):
            registry.simulate(exp, self.prices, {}, 12, funding_signal=signal)

    def test_the_strategy_gets_its_own_copy_and_the_callers_signal_is_untouched(self):
        exp = perp_experiment('scribble')
        signal = registry.lagged_funding(self.series, self.prices['close'].index)
        signal.attrs.update({'funding_source': 'binance', 'funding_from': '2019-12-01'})
        before = signal.copy()
        with patch.object(registry.data, 'funding', served(self.series)):
            for scale in (0.25, 0.5):
                registry.simulate(exp, self.prices, {'scale': scale}, 12, funding_signal=signal)
        pd.testing.assert_frame_equal(signal, before, check_exact=True)
        self.assertEqual([c['seen'] for c in self.calls], [float(before.abs().sum().sum())] * 2)
        self.assertGreater(self.calls[0]['seen'], 0)
        self.assertEqual({c['source'] for c in self.calls}, {'binance'})


# --------------------------------------------------------------------------- funding_stress arithmetic
F = 2.0 ** -10  # exact in binary, so every product below is exact


def flat(symbols, n=3):
    idx = pd.date_range('2021-01-01', periods=n, freq='D')
    close = pd.DataFrame(1.0, index=idx, columns=symbols)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close}


class StressArithmetic(unittest.TestCase):
    def run_one(self, weight, rate, stress, symbols=('A',)):
        p = flat(list(symbols))
        idx = p['close'].index
        w = pd.DataFrame(weight, index=idx, columns=list(symbols))
        f = pd.DataFrame(rate, index=idx, columns=list(symbols))
        return backtest.run(p, w, 'close', 0, funding=f, funding_stress=stress).daily

    def test_defaults_are_the_issue_multipliers(self):
        self.assertEqual(backtest.FUNDING_STRESS,
                         {'long_pay': 1.5, 'long_receive': 0.5, 'short_pay': 1.5, 'short_receive': 0.5})
        self.assertIsNone(backtest.funding_stress_multipliers(None))
        self.assertEqual(backtest.funding_stress_multipliers({}), backtest.FUNDING_STRESS)
        self.assertEqual(backtest.funding_stress_multipliers({'short_pay': 2}),
                         {**backtest.FUNDING_STRESS, 'short_pay': 2.0})

    def test_both_sides_and_both_signs(self):
        stress = backtest.funding_stress_multipliers({})
        cases = [  # (weight, day's rate, funding paid: positive = a cost)
            (1.0, F, 1.5 * F),     # a long pays 150% of positive funding
            (1.0, -F, -0.5 * F),   # a long receives 50% of negative funding
            (-1.0, F, -0.5 * F),   # a short receives 50% of positive funding
            (-1.0, -F, 1.5 * F),   # a short pays 150% of negative funding
            (0.5, F, 0.75 * F), (-0.25, -F, 0.375 * F),
        ]
        for weight, rate, paid in cases:
            with self.subTest(weight=weight, rate=rate):
                off = self.run_one(weight, rate, None)
                on = self.run_one(weight, rate, stress)
                self.assertEqual(off['funding'].iloc[1], weight * rate)  # actual funding, as before
                self.assertEqual(on['funding'].iloc[1], paid)
                self.assertEqual(on['net'].iloc[1], on['gross'].iloc[1] - on['cost'].iloc[1] - paid)
                self.assertEqual(on.attrs['funding_stress'], stress)
                self.assertNotIn('funding_stress', off.attrs)

    def test_each_cell_takes_its_own_side_and_sign_and_the_table_values(self):
        stress = backtest.funding_stress_multipliers(
            {'long_pay': 2.0, 'long_receive': 0.25, 'short_pay': 1.75, 'short_receive': 0.0})
        p = flat(['L', 'S'])
        idx = p['close'].index
        w = pd.DataFrame({'L': 1.0, 'S': -1.0}, index=idx)
        f = pd.DataFrame({'L': [F, F, -F], 'S': [-F, F, -F]}, index=idx)  # day 0's rates are never booked
        d = backtest.run(p, w, 'close', 0, funding=f, funding_stress=stress).daily
        # Day 0: bought at that close, nothing held. Day 1 (both rates positive): the long pays 2F, the short receives
        # 0 x F. Day 2 (both negative): the long receives 0.25F, the short pays 1.75F.
        self.assertEqual(d['funding'].tolist(), [0.0, 2 * F, -0.25 * F + 1.75 * F])

    def test_off_is_the_same_frame_as_no_argument(self):
        prices, target, rates = booking_fixture()
        for execution in ('next_open', 'close'):
            with self.subTest(execution):
                plain = backtest.run(prices, target, execution, 12, 0.0, rates)
                off = backtest.run(prices, target, execution, 12, 0.0, rates, funding_stress=None)
                pd.testing.assert_frame_equal(off.daily, plain.daily, check_exact=True)
                pd.testing.assert_frame_equal(off.weights, plain.weights, check_exact=True)
                self.assertEqual(off.daily.attrs, plain.daily.attrs)

    def test_unit_multipliers_reduce_the_stress_formula_to_the_actual_funding(self):
        """The arithmetic only: a table of ones is milder than the #624 stress, so no toml or run may use it."""
        ones = dict.fromkeys(backtest.FUNDING_STRESS, 1.0)
        prices = frozen_prices(COINS, '2020-01-01', '2020-06-30', 5)
        target = pd.DataFrame({'BTC/USD': 0.7, 'ETH/USD': -0.3}, index=prices['close'].index)
        target.iloc[::4] *= -1
        rates = pd.concat(frozen_funding({c: '2020-01-01' for c in COINS}, '2020-06-30', 6), axis=1)
        rates.columns = COINS
        intra = backtest.to_legs(target, 'next_open').intraday.reindex_like(prices['close']).fillna(0.0)
        pd.testing.assert_series_equal(backtest._stressed_funding(intra, rates, ones), (intra * rates).sum(axis=1),
                                       check_exact=True)
        with self.assertRaises(ValueError):
            backtest.run(prices, target, 'next_open', 12, 0.0, rates, funding_stress=ones)

    def test_the_stress_never_lowers_a_cost_or_raises_a_receipt(self):
        prices = frozen_prices(COINS, '2020-01-01', '2020-06-30', 9)
        target = pd.DataFrame({'BTC/USD': 0.7, 'ETH/USD': -0.3}, index=prices['close'].index)
        target.iloc[::3] *= -1
        rates = pd.concat(frozen_funding({c: '2020-01-01' for c in COINS}, '2020-06-30', 10), axis=1)
        rates.columns = COINS
        off = backtest.run(prices, target, 'next_open', 12, 0.0, rates).daily
        on = backtest.run(prices, target, 'next_open', 12, 0.0, rates, funding_stress=backtest.FUNDING_STRESS).daily
        self.assertTrue((on['funding'] >= off['funding']).all())
        self.assertTrue((on['net'] <= off['net']).all())
        self.assertGreater((on['funding'] > off['funding']).sum(), 100)
        self.assertTrue(on[['gross', 'cost', 'turnover', 'gross_long', 'gross_short']].equals(
            off[['gross', 'cost', 'turnover', 'gross_long', 'gross_short']]))

    def test_tables_that_are_not_a_stress_are_refused(self):
        for table in ({'long_pay': 0.9}, {'short_pay': 0.5}, {'long_receive': 1.1}, {'short_receive': -0.1},
                      {'long_pay': float('nan')}, {'long_pay': float('inf')}, {'long_pay': True},
                      {'long_pay': '1.5'}, {'longs_pay': 1.5}, ['long_pay'], 1.5):
            with self.subTest(table=table):
                self.assertTrue(backtest.funding_stress_problems(table))
                with self.assertRaises(ValueError):
                    backtest.funding_stress_multipliers(table)
        self.assertEqual(backtest.funding_stress_problems({'long_pay': 1.5, 'long_receive': 0}), [])
        self.assertEqual(backtest.funding_stress_problems({'long_pay': 3, 'short_pay': 2.0, 'short_receive': 0.5}),
                         [])

    def test_a_table_milder_than_the_issue_stress_is_refused(self):
        """Tighten-only against backtest.FUNDING_STRESS, as [promotion] is against DEFAULT_PROMOTION: a *_pay below
        1.5 or a *_receive above 0.5 would stress funding less than #624 specifies (all ones: not at all)."""
        for table in ({'long_pay': 1.2}, {'short_pay': 1.0}, {'long_receive': 0.8}, {'short_receive': 1.0},
                      {'long_pay': 1.4999}, {'short_receive': 0.5001}, dict.fromkeys(backtest.FUNDING_STRESS, 1.0)):
            with self.subTest(table=table):
                self.assertTrue(backtest.funding_stress_problems(table))
                with self.assertRaises(ValueError):
                    backtest.funding_stress_multipliers(table)
        self.assertEqual(backtest.funding_stress_problems(dict(backtest.FUNDING_STRESS)), [])

    def test_a_number_too_large_for_a_float_is_refused_not_raised(self):
        for table in ({'long_pay': 10 ** 400}, {'short_receive': -10 ** 400}, {'short_pay': 10 ** 400}):
            with self.subTest(table=next(iter(table))):
                problems = backtest.funding_stress_problems(table)
                self.assertEqual(len(problems), 1)
                self.assertIn('not a finite number', problems[0])
                with self.assertRaises(ValueError):
                    backtest.funding_stress_multipliers(table)
        with self.assertRaises(ValueError):
            backtest.run(flat(['A']), pd.DataFrame(1.0, index=flat(['A'])['close'].index, columns=['A']), 'close', 0,
                         funding_stress=backtest.FUNDING_STRESS)  # a stress without funding


# --------------------------------------------------------------------------- tomls, develop and holdout
class TempLab(SignalStrategies):
    """Temp RESULTS, TRIALS and EXPERIMENTS, patched price and funding reads; nothing touches the repo."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.results, self.experiments = root / 'results', root / 'experiments'
        self.results.mkdir()
        self.experiments.mkdir()
        self.funding = served(self.series)
        for patcher in (patch.object(registry, 'RESULTS', self.results),
                        patch.object(registry, 'TRIALS', self.results / 'trials.jsonl'),
                        patch.object(registry, 'EXPERIMENTS', self.experiments),
                        patch.object(registry.data, 'panel', panel_reader(self.prices)),
                        patch.object(registry.data, 'funding', side_effect=lambda s, refresh=False: self.funding(s)),
                        patch.object(registry, '_checkout_provenance', return_value=('a' * 40, 'pinned')),
                        patch.object(registry, '_LOADED_PROVENANCE', ('a' * 40, 'pinned'))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def toml(self, name, strategy='probe', extra='', instrument='perp', kind=None):
        text = (f'hypothesis = "fixture"\nstrategy = "{strategy}"\nuniverse = ["BTC/USD", "ETH/USD"]\n'
                f'benchmark = "BTC/USD"\ninstrument = "{instrument}"\ndev = ["2020-03-01", "2020-12-31"]\n'
                f'holdout = ["2021-01-01"]\ncost_bps = 7\nstress_cost_bps = 12\nlive = false\n')
        if kind:
            text += f'kind = "{kind}"\nstudy = "x"\n'
        (self.experiments / f'{name}.toml').write_text(text + extra)

    def trial_rows(self):
        path = self.results / 'trials.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def use_source(self, source):
        series = {s: r.copy() for s, r in self.series.items()}
        for r in series.values():
            r.attrs['source'] = source
        self.funding = served(series)


STRESS_TABLE = '[grid]\nscale = [0.25, 0.5]\n[funding_stress]\n'


class TomlTable(TempLab):
    def test_absent_is_off_and_an_empty_table_is_the_issue_stress(self):
        self.toml('off')
        self.toml('on', extra='[funding_stress]\n')
        self.toml('partial', extra='[funding_stress]\nlong_pay = 2.0\nshort_receive = 0.25\n')
        off, on, partial = (registry.Experiment.load(n) for n in ('off', 'on', 'partial'))
        self.assertEqual((off.funding_stress, off.funding_multipliers()), (None, None))
        self.assertEqual((on.funding_stress, on.funding_multipliers()), ({}, backtest.FUNDING_STRESS))
        self.assertEqual(partial.funding_multipliers(),
                         {**backtest.FUNDING_STRESS, 'long_pay': 2.0, 'short_receive': 0.25})
        for exp in (off, on, partial):
            self.assertEqual(registry.gate_problems(exp), [])

    def test_a_table_that_is_not_a_perps_backtest_stress_is_refused_everywhere(self):
        bad = {'loosens': ('[funding_stress]\nlong_pay = 0.8\n', 'perp', None),
               'milder': ('[funding_stress]\nlong_pay = 1.0\nshort_receive = 1.0\n', 'perp', None),
               'huge': ('[funding_stress]\nlong_pay = 1' + '0' * 400 + '\n', 'perp', None),
               'unknown': ('[funding_stress]\nlong_pays = 1.5\n', 'perp', None),
               'not-a-table': ('funding_stress = true\n', 'perp', None),
               'spot': ('[funding_stress]\n', 'spot', None),
               'study': ('[funding_stress]\n', 'perp', 'crypto_study')}
        for name, (extra, instrument, kind) in bad.items():
            self.toml(name, extra=extra, instrument=instrument, kind=kind)
            with self.subTest(name):
                exp = registry.Experiment.load(name)
                self.assertTrue(registry.gate_problems(exp))
                self.assertFalse(exp.live)
                if kind is None:
                    with self.assertRaises(SystemExit):
                        registry.develop(name)
        self.assertEqual(self.trial_rows(), [])
        board = {r['experiment']: r for r in registry.leaderboard(write=False)['experiments']}
        self.assertTrue(all(board[n]['verdict'] == 'ERROR' for n in bad))


class DevelopAndHoldout(TempLab):
    def setUp(self):
        super().setUp()
        # the synthetic DSRs are below 0.90; the develop-bar refusal is tested in
        # tests/research/test_registry_holdout_refusal.py (#3621)
        patcher = patch.object(registry, 'holdout_refusal', return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_develop_records_provenance_and_the_stress_only_when_on(self):
        self.toml('plain-off', strategy='plain', extra='[grid]\nscale = [0.25, 0.5]\n')
        self.toml('plain-on', strategy='plain', extra=STRESS_TABLE)
        self.toml('probe-off', extra='[grid]\nscale = [0.25, 0.5]\n')
        registry.develop('plain-off')
        registry.develop('plain-on')
        registry.develop('probe-off')
        rows = {}
        for row in self.trial_rows():
            rows.setdefault(row['experiment'], []).append(row)
        for name in rows:
            for row in rows[name]:
                self.assertEqual((row['funding_source'], row['funding_from']), ('binance', '2019-12-01'))
        self.assertFalse(any('funding_stress' in r for r in rows['plain-off'] + rows['probe-off']))
        self.assertTrue(all(r['funding_stress'] == backtest.FUNDING_STRESS for r in rows['plain-on']))
        for off, on in zip(rows['plain-off'], rows['plain-on']):
            self.assertEqual(off['config'], on['config'])
            self.assertGreater(on['funding_drag_per_year'], off['funding_drag_per_year'])  # shorts receive less
            self.assertLess(on['sharpe'], off['sharpe'])
            for key in ('turnover_per_year', 'cost_drag_per_year', 'avg_short', 'short_gross_per_year'):
                self.assertEqual(on[key], off[key])
        state = registry.load_state('plain-on')
        self.assertEqual(state['dev_stats']['funding_stress'], backtest.FUNDING_STRESS)
        self.assertNotIn('funding_stress', registry.load_state('plain-off')['dev_stats'])

    def test_develop_reads_the_signal_once_and_hands_it_to_every_configuration(self):
        self.toml('probe', extra='[grid]\nscale = [0.25, 0.5]\n')
        with patch.object(registry.Experiment, 'funding_signal', autospec=True,
                          side_effect=registry.Experiment.funding_signal) as read, \
             patch.object(registry, 'lookahead_check', return_value={'status': 'pass'}):  # its own calls: #3264
            registry.develop('probe')
        read.assert_called_once()
        signals = [c['funding_signal'] for c in self.calls]
        self.assertEqual(len(signals), 2)
        self.assertIsNot(signals[0], signals[1])  # one read, and each configuration its own copy of it
        pd.testing.assert_frame_equal(signals[0], signals[1], check_exact=True)
        self.assertEqual(signals[0].attrs, signals[1].attrs)
        self.assertEqual(signals[0].index[-1], pd.Timestamp('2020-12-31'))  # the development panel only

    def test_a_strategy_that_writes_into_its_signal_cannot_reach_another_configuration_or_run(self):
        self.toml('scribble', strategy='scribble', extra='[grid]\nscale = [0.25, 0.5]\n')
        with patch.object(registry, 'lookahead_check', return_value={'status': 'pass'}):  # its own calls: #3264
            registry.develop('scribble')
        registry.holdout('scribble')
        seen = [c['seen'] for c in self.calls]  # two configurations, then the holdout's base and stress runs
        self.assertEqual(len(seen), 4)
        self.assertGreater(seen[0], 0)
        self.assertEqual(seen[1], seen[0])
        self.assertEqual(seen[3], seen[2])
        self.assertGreater(seen[2], seen[0])  # the holdout's panel is longer
        self.assertEqual({c['source'] for c in self.calls}, {'binance'})

    def test_a_clean_data_fix_relook_refuses_a_stress_changed_after_the_look(self):
        """AGENTS.md: costs do not change after a holdout look. A DATA_VERSION bump permits one clean re-look of the
        same configuration, but not one priced with a different [funding_stress] than the look it replaces, even
        after develop was re-run with the new table; --force records it as a second, contaminated look."""
        one = '[grid]\nscale = [0.5]\n'
        for name, before, after in (('milder', '[funding_stress]\nlong_pay = 2.0\nshort_receive = 0.25\n',
                                     '[funding_stress]\n'),
                                    ('added', '', '[funding_stress]\n'),
                                    ('removed', '[funding_stress]\n', '')):
            with self.subTest(name):
                self.toml(name, strategy='plain', extra=one + before)
                registry.develop(name)
                first = registry.holdout(name)['holdout']
                self.assertEqual(first['looks'], 1)
                self.toml(name, strategy='plain', extra=one + after)
                registry.develop(name)  # the same selection, now priced with the new table
                state = registry.load_state(name)
                self.assertNotIn('holdout_stale', state)
                saved = registry._state_path(name).read_bytes()
                with patch.object(registry.data, 'DATA_VERSION', first['data_version'] + 1):
                    with self.assertRaises(SystemExit) as refused:
                        registry.holdout(name)
                    self.assertIn('[funding_stress]', str(refused.exception))
                    self.assertEqual(registry._state_path(name).read_bytes(), saved)
                    forced = registry.holdout(name, force=True)
                self.assertEqual(forced['holdout']['looks'], 2)
                self.assertEqual(forced['verdict'], 'FAIL')
                self.assertTrue(any('viewed 2 times' in r for r in forced['reasons']))

    def test_a_clean_data_fix_relook_with_the_same_stress_is_still_clean(self):
        self.toml('same', strategy='plain', extra='[grid]\nscale = [0.5]\n[funding_stress]\nshort_pay = 2.0\n')
        registry.develop('same')
        first = registry.holdout('same')['holdout']
        with patch.object(registry.data, 'DATA_VERSION', first['data_version'] + 1):
            again = registry.holdout('same')
        self.assertEqual(again['holdout']['looks'], 1)
        self.assertEqual(again['previous_holdouts'][-1]['at'], first['at'])
        self.assertEqual(again['holdout']['stress']['funding_stress'], first['stress']['funding_stress'])

    def test_develop_refuses_a_signal_whose_source_differs_from_the_pnl_before_any_trial(self):
        self.toml('probe')
        reads = {s: 0 for s in COINS}
        okx = {s: r.copy() for s, r in self.series.items()}
        for r in okx.values():
            r.attrs['source'] = 'okx'

        def flip(symbol, refresh=False):  # the P&L read says binance, the signal read okx
            reads[symbol] += 1
            return served(self.series if reads[symbol] == 1 else okx)(symbol)
        self.funding = flip
        with self.assertRaises(SystemExit):
            registry.develop('probe')
        self.assertEqual(self.trial_rows(), [])
        self.assertEqual(self.calls, [])

    def test_holdout_stresses_the_stress_run_and_books_actual_funding_in_the_base_run(self):
        self.toml('plain-on', strategy='plain', extra=STRESS_TABLE)
        registry.develop('plain-on')
        with patch.object(registry.backtest, 'run', wraps=backtest.run) as run:
            state = registry.holdout('plain-on')
        kinds = [call.kwargs.get('funding_stress') for call in run.call_args_list]
        self.assertEqual(kinds, [None, backtest.FUNDING_STRESS])  # base, then stress
        self.assertNotIn('funding_stress', run.call_args_list[0].kwargs)  # base: called exactly as before
        hold = state['holdout']
        self.assertEqual(hold['stress']['funding_stress'], backtest.FUNDING_STRESS)
        self.assertNotIn('funding_stress', hold['base'])
        self.assertGreater(hold['stress']['funding_drag_per_year'], hold['base']['funding_drag_per_year'])
        payload = registry.baselines.read(hold['baseline'], self.results / 'baselines')['payload']
        self.assertEqual(payload['cost']['funding_stress'], backtest.FUNDING_STRESS)

    def test_holdout_without_a_table_records_nothing_new(self):
        self.toml('plain-off', strategy='plain', extra='[grid]\nscale = [0.25, 0.5]\n')
        registry.develop('plain-off')
        with patch.object(registry.backtest, 'run', wraps=backtest.run) as run:
            state = registry.holdout('plain-off')
        self.assertTrue(all('funding_stress' not in call.kwargs for call in run.call_args_list))
        self.assertNotIn('funding_stress', json.dumps(state))

    def test_a_stress_changed_after_develop_refuses_the_holdout_before_any_outcome(self):
        for name, before, after in (('added', '', '[funding_stress]\n'),
                                    ('removed', '[funding_stress]\n', ''),
                                    ('changed', '[funding_stress]\n', '[funding_stress]\nshort_pay = 2.0\n')):
            with self.subTest(name):
                self.toml(name, strategy='plain', extra=before)
                registry.develop(name)
                self.toml(name, strategy='plain', extra=after)
                path = registry._state_path(name)
                saved = path.read_bytes()
                self.calls.clear()
                with patch.object(registry.backtest, 'run', side_effect=AssertionError('no outcome')):
                    with self.assertRaises(SystemExit):
                        registry.holdout(name, force=True)
                self.assertEqual(path.read_bytes(), saved)
                self.assertEqual(self.calls, [])

    def test_a_dev_holdout_source_mismatch_is_refused_and_an_override_is_contaminated(self):
        self.toml('probe')
        registry.develop('probe')
        self.assertEqual(registry.load_state('probe')['dev_stats']['funding_source'], 'binance')
        self.use_source('okx')
        saved = registry._state_path('probe').read_bytes()
        self.calls.clear()
        with self.assertRaises(SystemExit):
            registry.holdout('probe')
        self.assertEqual((registry._state_path('probe').read_bytes(), self.calls), (saved, []))
        state = registry.holdout('probe', allow_funding_source_change='okx')
        hold = state['holdout']
        self.assertEqual(hold['funding_comparison']['status'], 'incomparable')
        self.assertTrue(hold['funding_source_contaminated'])
        self.assertEqual(state['verdict'], 'FAIL')
        self.assertTrue(any('funding source changed' in r for r in state['reasons']))
        self.assertEqual({c['funding_signal'].attrs['funding_source'] for c in self.calls}, {'okx'})
        self.assertEqual(hold['stress']['funding_source'], 'okx')


def setUpModule():  # synthetic tomls without `registered`: the spent-window rule is tested elsewhere (#2933)
    from tests import spent_rule
    spent_rule.off_for_module()


if __name__ == '__main__':
    unittest.main()
