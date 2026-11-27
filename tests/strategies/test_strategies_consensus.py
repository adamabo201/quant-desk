"""The consensus vote (#613): the regime-1 port's parity with lab.desk.regime, the vote truth table, warm-up abstention,
gross and short limits, and no lookahead. Synthetic prices only (no network)."""
import itertools
import statistics
import unittest
from fractions import Fraction

import numpy as np
import pandas as pd

from lab.strategies import consensus as sc
from lab.desk import regime
from lab.strategies.library import EXECUTION, STRATEGIES

ASSETS = ['SPY', 'QQQ', 'IWM', 'EFA', 'EEM', 'TLT', 'IEF', 'LQD', 'GLD', 'DBC', 'VNQ']
SIGNALS = ['cboe:VIX', 'cboe:VIX3M', 'HYG', 'RSP', 'UUP']
SIGNS = {'SPY': 1, 'QQQ': 1, 'IWM': 1, 'EFA': 1, 'EEM': 1, 'VNQ': 1, 'DBC': 1, 'TLT': -1, 'IEF': -1, 'LQD': 0, 'GLD': 0}
FIXED = {'assets': ASSETS, 'sma_window': 200, 'mom_lookback': 252, 'mom_skip': 21, 'value_lookback': 1260,
         'regime_threshold': 25, 'regime_signs': SIGNS, 'vix': 'cboe:VIX', 'vix3m': 'cboe:VIX3M', 'target_vol': 0.10,
         'vol_window': 63, 'max_gross': 1.0, 'rebalance': 21}
CONFIGS = ([{'rule': r, 'short_rule': 'none'} for r in ('3of4', '3of4-scaled', '4of4')]
           + [{'rule': '3of4', 'short_rule': s} for s in ('4of4', '3of4')]
           + [{'reference': r, 'short_rule': 'none'} for r in ('V1', 'V2', 'V3', 'V4', 'mean')]
           + [{'reference': 'short_leg', 'short_rule': '4of4'}])


def synthetic_panel(start='2003-01-01', end='2017-12-29', seed=7, late=None):
    """Random-walk ETFs with slow common trends (both signs), a mean-reverting VIX and a VIX3M above it on average.
    ``late`` = {symbol: rows before its first price}."""
    idx = pd.bdate_range(start, end)
    n = len(idx)
    rng = np.random.default_rng(seed)
    cycle = np.sin(np.arange(n) / 120.0)
    cols = {}
    for i, sym in enumerate(ASSETS + ['HYG', 'RSP', 'UUP']):
        drift = 0.0012 * cycle * (1 if i % 3 else -1) + 0.0002 * np.sin(np.arange(n) / (300.0 + 25 * i))
        cols[sym] = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.01, n)))
    lv = np.empty(n)
    lv[0] = np.log(20)
    shocks = rng.normal(0, 0.06, n) - 0.02 * cycle
    for t in range(1, n):
        lv[t] = lv[t - 1] + 0.04 * (np.log(20) - lv[t - 1]) + shocks[t]
    cols['cboe:VIX'] = np.exp(lv)
    cols['cboe:VIX3M'] = np.exp(lv) * np.exp(0.08 + rng.normal(0, 0.04, n))
    close = pd.DataFrame(cols, index=idx)
    for sym, rows in (late or {}).items():
        close.iloc[:rows, close.columns.get_loc(sym)] = np.nan
    open_ = (close * np.exp(rng.normal(0, 0.003, close.shape))).where(close.notna())
    return {'open': open_, 'high': np.maximum(open_, close), 'low': np.minimum(open_, close), 'close': close,
            'volume': close * 0 + 1e6}


def run(p, **config):
    return STRATEGIES['consensus_vote'](p, **{**FIXED, **config})


class RegimeParity(unittest.TestCase):
    """The vectorised port against lab.desk.regime's own functions, day by day (read-only use of lab.desk.regime)."""

    @classmethod
    def setUpClass(cls):
        cls.p = synthetic_panel('2015-01-01', '2016-10-31', seed=3, late={'HYG': 30, 'UUP': 90, 'cboe:VIX3M': 140})
        cls.close = cls.p['close']
        cls.comps = sc.regime_components(cls.close)
        cls.score = sc.regime_score(cls.comps)

    def test_constants_are_pinned(self):
        self.assertEqual((sc.WINDOW, sc.YEAR, sc.Z_CLIP, sc.LABEL_AT), (20, 252, 2.0, 25))
        self.assertEqual((sc.WINDOW, sc.YEAR, sc.Z_CLIP, sc.LABEL_AT),
                         (regime.WINDOW, regime.YEAR, regime.Z_CLIP, regime.LABEL_AT))
        self.assertEqual(regime.CALC_VERSION['regime_score'], 'regime-1')
        live = tuple((k, a, b, sign) for k, _, a, b, sign, scored in regime.RATIOS if scored and k != 'crypto')
        self.assertEqual(sc.RATIOS, live)  # the 8 non-crypto scored components: VIX level, VIX term and these six
        self.assertEqual(len(sc.COMPONENTS), 8)

    def reference(self, t):
        """lab.desk.regime's z-scores (rounded as its components are) and score on the series up to row t."""
        c = self.close.iloc[:t + 1]
        zs = {}
        vix = c['cboe:VIX'].dropna().tolist()
        z = regime.level_z(vix, log=True)
        zs['vix'] = -z if z is not None else None
        term = (c['cboe:VIX'] / c['cboe:VIX3M']).dropna().tolist()
        z = regime.level_z(term)
        zs['vix_term'] = -z if z is not None else None
        for key, a, b, sign in sc.RATIOS:
            xs = (c[a] if b is None else c[a] / c[b]).dropna().tolist()
            z = regime.trend_z(xs)
            zs[key] = z * sign if z is not None else None
        comps = [{'key': k, 'scored': True, 'z': regime._r(z)} for k, z in zs.items()]
        # The port keeps the pre-registered rule (737a0283): round(50 x fmean) on the float, half-even, as lab.desk.regime.score
        # computed it then. #682 (critic round 1) later moved lab.desk.regime.score to half away from zero on the exact value.
        clipped = [max(-regime.Z_CLIP, min(regime.Z_CLIP, c['z'])) for c in comps if c['z'] is not None]
        frozen = round(50 * statistics.fmean(clipped)) if len(clipped) >= 3 else None
        return zs, regime.score(comps), frozen

    def test_z_scores_score_and_label_match_lab_regime_every_day(self):
        compared = scored = ties = 0
        for t in range(len(self.close)):
            zs, (s, read), frozen = self.reference(t)
            for key, z in zs.items():
                port = self.comps[key].iloc[t]
                if z is None:
                    self.assertTrue(np.isnan(port), (t, key))
                else:
                    self.assertAlmostEqual(port, z, delta=1e-9, msg=(t, key))
                    compared += 1
            port_s = self.score.iloc[t]
            if s is None:
                self.assertTrue(np.isnan(port_s), t)
                self.assertIsNone(frozen, t)
            else:
                self.assertEqual(port_s, frozen, t)  # exactly the pre-registered rule
                # lab.desk.regime's current score differs from it only on an exact .5 tie, by one point (#682's rounding)
                if port_s != s:
                    self.assertEqual(abs(port_s - s), 1, t)
                    exact = [Fraction(repr(max(-regime.Z_CLIP, min(regime.Z_CLIP, regime._r(z))))) for z in zs.values() if z is not None]
                    self.assertEqual((2 * 50 * sum(exact) / len(exact)).denominator, 1, t)  # an exact .5: a tie
                    ties += 1
                scored += 1
                label = sc.regime_label(self.score.iloc[[t]]).iloc[0]
                self.assertEqual(label, 1.0 if frozen >= sc.LABEL_AT else -1.0 if frozen <= -sc.LABEL_AT else 0.0, t)
                if port_s == s:
                    self.assertEqual(label, {'risk-on': 1.0, 'risk-off': -1.0, 'neutral': 0.0}[read], t)
        self.assertGreater(compared, 2000)
        self.assertGreater(scored, 300)
        self.assertLess(ties, scored // 20)  # rare: a different rule beyond ties would show up everywhere
        labels = set(sc.regime_label(self.score.dropna()))
        self.assertEqual(labels, {-1.0, 0.0, 1.0})  # the synthetic regime visits all three reads

    def test_score_needs_three_components_and_ties_round_as_lab_regime(self):
        comps = pd.DataFrame({'a': [0.3, 0.3, 0.125], 'b': [0.2, np.nan, 0.125], 'c': [3.0, np.nan, 0.25],
                              'd': [np.nan, np.nan, 0.5]})
        score = sc.regime_score(comps)
        self.assertEqual(score.iloc[0], regime.score([{'scored': True, 'z': z} for z in (0.3, 0.2, 3.0)])[0])
        self.assertEqual(score.iloc[0], 42)  # 3.0 is clipped to 2: 50 x 2.5 / 3 = 41.67
        self.assertTrue(np.isnan(score.iloc[1]))  # one component: no score
        self.assertEqual(score.iloc[2], regime.score([{'scored': True, 'z': z} for z in (0.12, 0.12, 0.25, 0.5)])[0])


class Votes(unittest.TestCase):
    def test_vote_truth_table(self):
        combos = list(itertools.product((-1.0, 0.0, 1.0), repeat=4))
        vs = [pd.DataFrame({'X': [c[i] for c in combos]}) for i in range(4)]
        for rule, short in itertools.product(('3of4', '3of4-scaled', '4of4'), ('none', '4of4', '3of4')):
            got = sc.consensus(vs, rule, short)['X'].tolist()
            for combo, value in zip(combos, got):
                pos, neg = combo.count(1.0), combo.count(-1.0)
                k = 4 if rule == '4of4' else 3
                want = (pos / 4 if rule.endswith('scaled') else 1.0) if pos >= k and neg == 0 else 0.0
                if short != 'none' and neg >= int(short[0]) and pos == 0:
                    want = -1.0
                self.assertEqual(value, want, (rule, short, combo))
        self.assertEqual(sc.consensus(vs, '3of4')['X'].tolist().count(1.0), 5)  # four +1, or three +1 and one 0
        with self.assertRaises(ValueError):
            sc.consensus(vs, '3of5')
        with self.assertRaises(ValueError):
            sc.consensus(vs, '3of4', '3of4-scaled')

    def test_terciles_split_3_5_3_and_abstain_below_three_assets(self):
        score = pd.DataFrame([list(range(11)), [1.0, 2.0] + [np.nan] * 9], columns=ASSETS, dtype=float)
        v = sc.tercile_vote(score)
        self.assertEqual(v.iloc[0].tolist(), [-1, -1, -1, 0, 0, 0, 0, 0, 1, 1, 1])
        self.assertEqual(v.iloc[1].abs().sum(), 0)

    def test_references(self):
        vs = {k: pd.DataFrame({'X': [x]}) for k, x in zip(('V1', 'V2', 'V3', 'V4'), (1.0, -1.0, 1.0, 0.0))}
        self.assertEqual(sc.reference_conviction(vs, 'V1')['X'].iloc[0], 1.0)
        self.assertEqual(sc.reference_conviction(vs, 'V2')['X'].iloc[0], 0.0)  # long-only: a -1 vote is flat
        self.assertEqual(sc.reference_conviction(vs, 'mean')['X'].iloc[0], 0.25)  # (1 - 1 + 1 + 0) / 4
        bear = {k: pd.DataFrame({'X': [-1.0]}) for k in vs}
        self.assertEqual(sc.reference_conviction(bear, 'short_leg', '4of4')['X'].iloc[0], -1.0)
        self.assertEqual(sc.reference_conviction(vs, 'short_leg', '4of4')['X'].iloc[0], 0.0)
        with self.assertRaises(ValueError):
            sc.reference_conviction(bear, 'short_leg')

    def test_warm_up_abstains(self):
        p = synthetic_panel('2003-01-01', '2009-06-30', seed=11, late={'DBC': 300, 'HYG': 400, 'UUP': 450,
                                                                         'RSP': 500, 'cboe:VIX3M': 520})
        close = p['close']
        vs = sc.votes(close, ASSETS, regime_signs=SIGNS)
        first = close['DBC'].first_valid_index()
        at = close.index.get_loc(first)
        self.assertTrue((vs['V1']['DBC'].iloc[:at + 199] == 0).all())
        self.assertTrue((vs['V1']['DBC'].iloc[at + 199:at + 260] != 0).any())
        self.assertTrue((vs['V2']['DBC'].iloc[:at + 252] == 0).all())
        self.assertTrue((vs['V4']['DBC'].iloc[:at + 1260] == 0).all())
        self.assertTrue((vs['V4']['SPY'].iloc[:1260] == 0).all())
        self.assertTrue((vs['V4'].iloc[1260:].abs().sum(axis=1) > 0).all())
        score = sc.regime_score(sc.regime_components(close))
        self.assertTrue(score.iloc[:79].isna().all())  # no ratio has 80 closes yet; the VIX level alone is not enough
        self.assertTrue(score.iloc[100:].notna().all())
        self.assertTrue((vs['V3'].iloc[:79] == 0).all().all())
        for v in vs.values():
            self.assertEqual(v.where(close[ASSETS].isna(), 0.0).abs().sum().sum(), 0.0)  # no vote without a price
            self.assertTrue(set(np.unique(v.to_numpy())) <= {-1.0, 0.0, 1.0})


class TercileTies(unittest.TestCase):
    """The tomls' TERCILE TIES (red team of #644): one total order per day, score descending with ties broken by the
    universe order; the first and last floor(n/3) of it vote +1 and -1 (disjoint); a NaN score abstains and is not
    counted; below 3 scored assets every vote is 0."""

    def vote(self, *rows):
        return sc.tercile_vote(pd.DataFrame(list(rows), columns=ASSETS, dtype=float)).astype(int).to_numpy().tolist()

    def test_all_equal_scores_split_3_5_3_by_universe_order(self):
        want = [1, 1, 1, 0, 0, 0, 0, 0, -1, -1, -1]
        self.assertEqual(self.vote([0.2] * 11, [0.0, -0.0] * 5 + [0.0]), [want, want])  # -0.0 ties with 0.0

    def test_ties_crossing_a_group_boundary(self):
        # QQQ .9; IWM, EFA and EEM tie at .7 across the top boundary; IEF, LQD and GLD tie at .1 across the bottom one
        row = [0.5, 0.9, 0.7, 0.7, 0.7, 0.4, 0.1, 0.1, 0.1, 0.3, 0.0]
        self.assertEqual(self.vote(row), [[0, 1, 1, 1, 0, 0, 0, -1, -1, 0, -1]])

    def test_missing_scores_abstain_and_are_not_counted(self):
        n = np.nan
        self.assertEqual(self.vote([n, 1, 1, n, 1, 1, 1, n, 1, 1, n],    # 7 scored, all equal: 2/3/2
                                   [3, n, 1, 2, n, n, n, n, n, n, 5],    # 4 scored: VNQ +1, IWM -1
                                   [n] * 11),
                         [[0, 1, 1, 0, 0, 0, 0, 0, -1, -1, 0], [0, 0, -1, 0, 0, 0, 0, 0, 0, 0, 1], [0] * 11])

    def test_fewer_than_three_scored_assets_vote_zero(self):
        n = np.nan
        self.assertEqual(self.vote([n] * 11, [1.0] + [n] * 10, [1.0, 1.0] + [n] * 9, [n] * 9 + [2.0, 1.0]),
                         [[0] * 11] * 4)
        self.assertEqual(self.vote([n, 4, n, 4, n, n, n, n, n, 4, n]), [[0, 1, 0, 0, 0, 0, 0, 0, 0, -1, 0]])  # n = 3

    def test_random_ties_and_gaps_follow_one_total_order(self):
        rng = np.random.default_rng(13)
        score = pd.DataFrame(rng.integers(0, 4, (500, 11)).astype(float), columns=ASSETS)
        score = score.mask(rng.random(score.shape) < 0.3)
        got = sc.tercile_vote(score)
        for t in range(len(score)):
            scored = score.iloc[t].dropna()
            k = len(scored) // 3
            order = sorted(scored.index, key=lambda a: (-scored[a], ASSETS.index(a)))
            want = pd.Series(0.0, index=ASSETS)
            want[order[:k]] = 1.0
            want[order[len(order) - k:]] = -1.0
            self.assertEqual(got.iloc[t].tolist(), want.tolist(), t)
            self.assertEqual((int((got.iloc[t] > 0).sum()), int((got.iloc[t] < 0).sum())), (k, k), t)

    def test_votes_break_ties_by_the_assets_order_not_the_panel_order(self):
        idx = pd.bdate_range('2003-01-01', periods=1300)
        flat = pd.DataFrame(100.0, index=idx, columns=ASSETS[::-1])  # flat prices: every momentum and value score ties
        vs = sc.votes(flat, ASSETS, regime_signs=SIGNS)
        want = [1.0] * 3 + [0.0] * 5 + [-1.0] * 3
        for key in ('V2', 'V4'):
            self.assertEqual(list(vs[key].columns), ASSETS)
            self.assertEqual(vs[key].iloc[-1].tolist(), want, key)


class Sizing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = synthetic_panel('2003-01-01', '2012-12-31', seed=5, late={'DBC': 700, 'GLD': 400})
        cls.w = {str(c): run(cls.p, **c) for c in CONFIGS}

    def test_registered_next_open(self):
        self.assertEqual(EXECUTION['consensus_vote'], 'next_open')

    def test_gross_at_most_one(self):
        for key, w in self.w.items():
            self.assertLessEqual(w.abs().sum(axis=1).max(), 1.0 + 1e-12, key)
            self.assertGreater(w.abs().sum(axis=1).max(), 0.2, key)  # it does trade

    def test_no_negative_weight_unless_short_rule_is_set(self):
        for c in CONFIGS:
            w = self.w[str(c)]
            if c['short_rule'] == 'none':
                self.assertGreaterEqual(w.min().min(), 0.0, c)
        self.assertLess(self.w[str({'rule': '3of4', 'short_rule': '3of4'})].min().min(), 0.0)
        self.assertLessEqual(self.w[str({'reference': 'short_leg', 'short_rule': '4of4'})].max().max(), 0.0)

    def test_neutral_regime_assets_never_held_under_4of4(self):
        w = self.w[str({'rule': '4of4', 'short_rule': 'none'})]
        self.assertEqual(w[['LQD', 'GLD']].abs().sum().sum(), 0.0)  # V3 is always 0 for them

    def test_targets_change_only_on_rebalance_rows(self):
        w = self.w[str({'rule': '3of4', 'short_rule': 'none'})]
        changed = np.flatnonzero(w.diff().abs().sum(axis=1).to_numpy()[1:] > 0) + 1
        self.assertTrue(len(changed) > 10 and (changed % 21 == 0).all())


class NoLookahead(unittest.TestCase):
    """Targets up to day t are unchanged when the rows after t are dropped or perturbed."""

    def test_truncate_and_perturb(self):
        p = synthetic_panel('2003-01-01', '2009-12-31', seed=9, late={'DBC': 500})
        n = len(p['close'])
        rng = np.random.default_rng(1)
        for cut in (1300, 1500, n - 30):
            trunc = {k: v.iloc[:cut + 1] for k, v in p.items()}
            noise = np.exp(np.cumsum(rng.normal(0, 0.05, (n - cut - 1, p['close'].shape[1])), axis=0))
            pert = {k: v.copy() for k, v in p.items()}
            for f in ('open', 'high', 'low', 'close'):
                pert[f].iloc[cut + 1:] = p[f].iloc[cut + 1:].to_numpy() * noise
            for c in CONFIGS:
                full = run(p, **c).iloc[:cut + 1]
                for other in (run(trunc, **c), run(pert, **c).iloc[:cut + 1]):
                    np.testing.assert_allclose(other.to_numpy(), full.to_numpy(), rtol=0, atol=1e-12,
                                               err_msg=f'{c} cut {cut}')
        vs_full = sc.votes(p['close'], ASSETS, regime_signs=SIGNS)
        vs_trunc = sc.votes(p['close'].iloc[:1401], ASSETS, regime_signs=SIGNS)
        for k in vs_full:
            pd.testing.assert_frame_equal(vs_full[k].iloc[:1401], vs_trunc[k])


if __name__ == '__main__':
    unittest.main()
