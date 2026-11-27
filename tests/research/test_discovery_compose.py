"""Grammar candidates to target weights (lab/research/discovery/compose.py, #615): no lookahead, the agree truth table, the
short leg only for long/short, and nothing registered. Offline, synthetic prices."""
import itertools
import unittest

import numpy as np
import pandas as pd

from lab.research.discovery import compose, grammar
from lab.research.discovery.grammar import Candidate
from lab.strategies.library import STRATEGIES

SYMBOLS = ['SPY', 'QQQ', 'IWM', 'EFA', 'EEM', 'TLT', 'IEF', 'LQD', 'GLD', 'DBC', 'VNQ']


def prices(rows: int = 800, seed: int = 0) -> dict:
    """A random-walk OHLC panel with slow drift regimes, so trends go both ways."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2010-01-04', periods=rows)
    drift = np.repeat(rng.normal(0, 0.001, (rows // 100 + 1, len(SYMBOLS))), 100, axis=0)[:rows]
    on = rng.normal(0, 0.003, (rows, len(SYMBOLS)))
    intra = drift + rng.normal(0, 0.009, (rows, len(SYMBOLS)))
    close = 100 * np.cumprod((1 + on) * (1 + intra), axis=0)
    open_ = np.vstack([np.full((1, len(SYMBOLS)), 100.0), close[:-1]]) * (1 + on)
    f = lambda a: pd.DataFrame(a, index=idx, columns=SYMBOLS)
    return {'open': f(open_), 'high': f(np.maximum(open_, close)), 'low': f(np.minimum(open_, close)),
            'close': f(close), 'volume': f(np.zeros_like(close))}


def sample() -> list[str]:
    """Every primitive alone and a spread of agree and rank_avg combiners, in every direction, vol target and
    rebalance."""
    combs = [('vote', (p,), None) for p in sorted(grammar.PRIMITIVES)]
    combs += [c for c in grammar.combiners() if c[0] != 'vote'][::37]
    return [Candidate(c, prims, k, d, v, r).canonical for c, prims, k in combs
            for d in grammar.DIRECTIONS for v in grammar.VOL_TARGETS for r in grammar.REBALANCES]


class NoLookahead(unittest.TestCase):
    def test_perturbing_after_t_leaves_targets_at_or_before_t_unchanged(self):
        # Several cut points, so day t + 1 is a rebalance row for 5, for 21, for both and for neither (_every holds
        # targets between rebalance rows, which would hide a one-day lookahead at a single cut).
        p = prices()
        base = compose.Panel(p)
        for t in (503, 524, 529, 560):
            rng = np.random.default_rng(t)
            shock = pd.DataFrame(np.exp(rng.normal(0, 0.2, p['close'].shape)), index=p['close'].index,
                                 columns=SYMBOLS)
            shock.iloc[:t + 1] = 1.0
            q = {k: (v * shock if k != 'volume' else v) for k, v in p.items()}
            q['high'], q['low'] = np.maximum(q['open'], q['close']), np.minimum(q['open'], q['close'])
            moved = compose.Panel(q)
            for name in grammar.PRIMITIVES:
                a, b = base.vote(name), moved.vote(name)
                self.assertTrue(np.array_equal(a.iloc[:t + 1].to_numpy(), b.iloc[:t + 1].to_numpy()), (t, name))
                self.assertFalse(a.equals(b), f'{name}: the shock changed nothing, the test is vacuous')
            changed = 0
            for expr in sample():
                a, b = compose.target_weights(expr, base), compose.target_weights(expr, moved)
                self.assertTrue(np.array_equal(a.iloc[:t + 1].to_numpy(), b.iloc[:t + 1].to_numpy()), (t, expr))
                changed += not a.equals(b)
            self.assertGreater(changed, len(sample()) // 2)


class Agree(unittest.TestCase):
    @staticmethod
    def frames(rows):
        cols = list(zip(*rows))
        return [pd.DataFrame({'X': list(c)}, dtype=float) for c in cols]

    def test_the_truth_table(self):
        cases = {  # (k, votes): expected
            (2, (1, 1, 1)): 1, (2, (1, 1, 0)): 1, (2, (1, 1, -1)): 0, (2, (1, 0, 0)): 0, (2, (0, 0, 0)): 0,
            (2, (-1, -1, 0)): -1, (2, (-1, -1, 1)): 0, (2, (-1, -1, -1)): -1, (2, (1, -1, 0)): 0,
            (3, (1, 1, 1)): 1, (3, (1, 1, 0)): 0, (3, (-1, -1, -1)): -1, (3, (-1, -1, 0)): 0,
            (2, (1, 1)): 1, (2, (1, 0)): 0, (2, (1, -1)): 0, (2, (-1, -1)): -1,
            (3, (1, 1, 1, 0)): 1, (3, (1, 1, 1, -1)): 0, (3, (1, 1, 0, 0)): 0, (3, (-1, -1, -1, 0)): -1,
            (4, (1, 1, 1, 1)): 1, (4, (1, 1, 1, 0)): 0, (4, (-1, -1, -1, -1)): -1,
        }
        for (k, votes), want in cases.items():
            with self.subTest(k=k, votes=votes):
                self.assertEqual(compose.agree(self.frames([votes]), k).iloc[0, 0], want)

    def test_every_vote_pattern_matches_the_rule(self):
        for m, ks in grammar.AGREE_K.items():
            rows = list(itertools.product((-1, 0, 1), repeat=m))
            frames = self.frames(rows)
            for k in ks:
                got = compose.agree(frames, k)['X'].tolist()
                want = [1 if v.count(1) >= k and -1 not in v else -1 if v.count(-1) >= k and 1 not in v else 0
                        for v in rows]
                self.assertEqual(got, want, (m, k))


class Direction(unittest.TestCase):
    def test_a_short_leg_appears_only_for_long_short(self):
        panel = compose.Panel(prices(seed=4))
        for expr in sample():
            w = compose.target_weights(expr, panel)
            if 'long_only' in expr:
                self.assertTrue((w >= 0).all().all(), expr)
            else:
                self.assertTrue((w < 0).any().any(), expr)
            self.assertTrue((w.abs().sum(axis=1) <= 1 + 1e-9).all(), expr)

    def test_votes_are_signs_of_the_registered_strategy(self):
        p = prices(seed=2)
        for name, prim in grammar.PRIMITIVES.items():
            vote = compose.primitive_vote(p, name)
            raw = STRATEGIES[prim.strategy](p, **prim.kwargs())
            self.assertTrue(set(np.unique(vote.to_numpy())) <= {-1.0, 0.0, 1.0}, name)
            self.assertTrue(np.array_equal(vote.to_numpy(), np.sign(raw).fillna(0.0).to_numpy()), name)

    def test_rank_avg_is_cross_sectionally_centred(self):
        panel = compose.Panel(prices(seed=5))
        r = compose.centered_rank(panel.vote('tsmom(126)'))
        self.assertTrue(np.allclose(r.sum(axis=1), 0.0))
        self.assertTrue(((r >= -1) & (r <= 1)).all().all())
        ties = compose.centered_rank(pd.DataFrame([[1.0, 1.0, 1.0], [-1.0, 0.0, 1.0]]))
        self.assertEqual(ties.values.tolist(), [[0.0, 0.0, 0.0], [-1.0, 0.0, 1.0]])

    def test_composing_registers_no_strategy(self):
        before = dict(STRATEGIES)
        panel = compose.Panel(prices(seed=6))
        for expr in sample()[:16]:
            compose.target_weights(expr, panel)
        self.assertEqual(STRATEGIES, before)


if __name__ == '__main__':
    unittest.main()
