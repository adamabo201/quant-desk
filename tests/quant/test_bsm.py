"""Proofs of lab/quant/bsm.py: textbook values, analytic Greeks against finite differences, put-call parity, the
implied-vol round trip, limiting cases, and monotonicity and convexity as generated properties."""
import itertools
import math
import unittest

from hypothesis import HealthCheck, given, settings, strategies as st

from lab.quant import bsm

BOUNDED = settings(derandomize=True, max_examples=200, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])
KINDS = (bsm.CALL, bsm.PUT)
# A grid of strikes from deep OTM to deep ITM, short to long expiries, low to high vol, with rates and dividends.
GRID = list(itertools.product(KINDS, (60.0, 90.0, 100.0, 110.0, 150.0), (0.05, 0.5, 2.0), (0.1, 0.3, 0.8),
                              (0.0, 0.05), (0.0, 0.03)))
S = 100.0


class TextbookValues(unittest.TestCase):
    """Hull, Options, Futures and Other Derivatives, values printed to two or three significant places."""

    def test_hull_example_15_6(self):
        # S=42, K=40, r=10%, sigma=20%, T=0.5: c = 4.76, p = 0.81.
        self.assertAlmostEqual(bsm.price('call', 42, 40, 0.5, 0.2, 0.1), 4.76, delta=0.005)
        self.assertAlmostEqual(bsm.price('put', 42, 40, 0.5, 0.2, 0.1), 0.81, delta=0.005)

    def test_hull_example_17_1_index_option_with_dividend_yield(self):
        # S=930, K=900, r=8%, q=3%, sigma=20%, T=2/12: c = 51.83.
        self.assertAlmostEqual(bsm.price('call', 930, 900, 2 / 12, 0.2, 0.08, 0.03), 51.83, delta=0.005)

    def test_hull_greeks_chapter(self):
        # S=49, K=50, r=5%, sigma=20%, T=20 weeks: delta 0.522, gamma 0.066, vega 12.1, theta -4.31/yr, rho 8.91.
        g = bsm.greeks('call', 49, 50, 20 / 52, 0.2, 0.05)
        self.assertAlmostEqual(g.delta, 0.522, delta=0.0005)
        self.assertAlmostEqual(g.gamma, 0.066, delta=0.0005)
        self.assertAlmostEqual(g.vega, 12.1, delta=0.05)
        self.assertAlmostEqual(g.theta, -4.31, delta=0.005)
        self.assertAlmostEqual(g.rho, 8.91, delta=0.005)


def first(f, x, h):
    """Central first difference with one Richardson step: error O(h^4)."""
    d = lambda h: (f(x + h) - f(x - h)) / (2 * h)  # noqa: E731
    return (4 * d(h / 2) - d(h)) / 3


def second(f, x, h):
    """Central second difference with one Richardson step: error O(h^4)."""
    d = lambda h: (f(x + h) - 2 * f(x) + f(x - h)) / h ** 2  # noqa: E731
    return (4 * d(h / 2) - d(h)) / 3


class GreeksMatchFiniteDifferences(unittest.TestCase):
    """Each analytic Greek equals a Richardson-extrapolated central difference of the price (vanna and volga: of
    the analytic vega) to 1e-6 of its own size, steps scaled to the option's own spread of outcomes."""

    def close(self, analytic, numeric):
        self.assertLessEqual(abs(analytic - numeric), 1e-6 * max(1.0, abs(analytic)), (analytic, numeric))

    def test_every_greek_on_the_grid(self):
        for kind, k, t, sig, r, q in GRID:
            with self.subTest(kind=kind, k=k, t=t, sigma=sig, r=r, q=q):
                g = bsm.greeks(kind, S, k, t, sig, r, q)
                hs, hv = 0.01 * S * sig * math.sqrt(t), 0.01 * sig
                self.close(g.delta, first(lambda x: bsm.price(kind, x, k, t, sig, r, q), S, hs))
                self.close(g.gamma, second(lambda x: bsm.price(kind, x, k, t, sig, r, q), S, hs))
                self.close(g.vega, first(lambda x: bsm.price(kind, S, k, t, x, r, q), sig, hv))
                self.close(g.theta, -first(lambda x: bsm.price(kind, S, k, x, sig, r, q), t, 0.01 * t))
                self.close(g.rho, first(lambda x: bsm.price(kind, S, k, t, sig, x, q), r, 1e-3))
                self.close(g.vanna, first(lambda x: bsm.greeks(kind, x, k, t, sig, r, q).vega, S, hs))
                self.close(g.volga, first(lambda x: bsm.greeks(kind, S, k, t, x, r, q).vega, sig, hv))


class PutCallParity(unittest.TestCase):
    def test_parity_holds_and_recovers_the_forward_and_the_yield(self):
        for _, k, t, sig, r, q in GRID:
            with self.subTest(k=k, t=t, sigma=sig, r=r, q=q):
                c, p = bsm.price('call', S, k, t, sig, r, q), bsm.price('put', S, k, t, sig, r, q)
                self.assertAlmostEqual(bsm.parity_gap(c, p, S, k, t, r, q), 0.0, delta=1e-10)
                f = bsm.implied_forward(c, p, k, t, r)
                self.assertAlmostEqual(f, bsm.forward(S, t, r, q), delta=1e-9)
                self.assertAlmostEqual(bsm.dividend_yield(S, f, t, r), q, delta=1e-9)

    def test_call_and_put_deltas_differ_by_the_dividend_discount(self):
        for _, k, t, sig, r, q in GRID:
            gc, gp = bsm.greeks('call', S, k, t, sig, r, q), bsm.greeks('put', S, k, t, sig, r, q)
            self.assertAlmostEqual(gc.delta - gp.delta, math.exp(-q * t), delta=1e-12)
            self.assertAlmostEqual(gc.gamma, gp.gamma, delta=1e-12)
            self.assertAlmostEqual(gc.vega, gp.vega, delta=1e-9)


class ImpliedVol(unittest.TestCase):
    def test_round_trip_on_the_grid(self):
        for kind, k, t, sig, r, q in GRID:
            target = bsm.price(kind, S, k, t, sig, r, q)
            lower, _ = bsm.bounds(kind, S, k, t, r, q)
            if target - lower < 1e-6:  # no time value left to read a volatility from at double precision
                continue
            with self.subTest(kind=kind, k=k, t=t, sigma=sig, r=r, q=q):
                self.assertAlmostEqual(bsm.implied_vol(kind, target, S, k, t, r, q), sig, delta=1e-8)

    def test_no_volatility_outside_the_bounds(self):
        lower, upper = bsm.bounds('call', S, 90, 0.5, 0.05, 0.0)
        self.assertIsNone(bsm.implied_vol('call', lower, S, 90, 0.5, 0.05))
        self.assertIsNone(bsm.implied_vol('call', lower - 0.01, S, 90, 0.5, 0.05))
        self.assertIsNone(bsm.implied_vol('call', upper, S, 90, 0.5, 0.05))
        self.assertIsNone(bsm.implied_vol('put', 1.0, S, 90, 0.0, 0.05))

    def test_very_high_and_very_low_vol_recovered(self):
        for sig in (0.01, 3.0):
            target = bsm.price('call', S, S, 1.0, sig)
            self.assertAlmostEqual(bsm.implied_vol('call', target, S, S, 1.0), sig, delta=1e-8)


class Limits(unittest.TestCase):
    def test_expiry_and_zero_vol_give_discounted_intrinsic_on_the_forward(self):
        self.assertEqual(bsm.price('call', 110, 100, 0, 0.3, 0.05), 10.0)
        self.assertEqual(bsm.price('put', 110, 100, 0, 0.3, 0.05), 0.0)
        f, df = bsm.forward(100, 1, 0.05, 0.02), math.exp(-0.05)
        self.assertAlmostEqual(bsm.price('call', 100, 95, 1, 0, 0.05, 0.02), df * (f - 95), delta=1e-12)
        self.assertEqual(bsm.price('put', 100, 95, 1, 0, 0.05, 0.02), 0.0)

    def test_price_converges_to_the_limit(self):
        self.assertAlmostEqual(bsm.price('call', 110, 100, 1e-8, 0.3), 10.0, delta=1e-9)
        self.assertAlmostEqual(bsm.price('put', 90, 100, 1e-8, 0.3), 10.0, delta=1e-9)
        self.assertAlmostEqual(bsm.price('call', 100, 95, 1, 1e-9, 0.05, 0.02),
                               bsm.price('call', 100, 95, 1, 0, 0.05, 0.02), delta=1e-9)

    def test_deep_in_and_out_of_the_money_deltas(self):
        q, t = 0.03, 0.5
        self.assertAlmostEqual(bsm.greeks('call', S, 20, t, 0.2, 0.0, q).delta, math.exp(-q * t), delta=1e-12)
        self.assertAlmostEqual(bsm.greeks('put', S, 500, t, 0.2, 0.0, q).delta, -math.exp(-q * t), delta=1e-12)
        self.assertAlmostEqual(bsm.greeks('call', S, 500, t, 0.2, 0.0, q).delta, 0.0, delta=1e-12)
        self.assertAlmostEqual(bsm.greeks('put', S, 20, t, 0.2, 0.0, q).delta, 0.0, delta=1e-12)

    def test_price_never_leaves_its_bounds(self):
        for kind, k, t, sig, r, q in GRID:
            lower, upper = bsm.bounds(kind, S, k, t, r, q)
            self.assertTrue(lower - 1e-12 <= bsm.price(kind, S, k, t, sig, r, q) <= upper + 1e-12)

    def test_bad_inputs_are_refused(self):
        for args in (('straddle', S, 100, 1, 0.2), ('call', 0, 100, 1, 0.2), ('call', S, 100, -1, 0.2),
                     ('call', S, 100, 1, -0.2)):
            with self.assertRaises(ValueError):
                bsm.price(*args)
        with self.assertRaises(ValueError):
            bsm.greeks('call', S, 100, 0, 0.2)

    def test_escrowed_spot_subtracts_only_dividends_inside_the_life(self):
        got = bsm.escrowed_spot(100, [(0.25, 1.0), (0.75, 1.0), (1.5, 1.0)], 1.0, 0.04)
        self.assertAlmostEqual(got, 100 - math.exp(-0.01) - math.exp(-0.03), delta=1e-12)


kinds = st.sampled_from(KINDS)
spots = st.floats(50, 200)
strikes = st.floats(50, 200)
times = st.floats(0.02, 3)
vols = st.floats(0.05, 1.5)
rates = st.floats(0, 0.1)


class Properties(unittest.TestCase):
    """No-arbitrage shape: monotone in spot, vol and (no carry) time; convex in strike and in spot."""

    @BOUNDED
    @given(kinds, spots, strikes, times, vols, rates, rates)
    def test_monotone_in_spot_and_vol(self, kind, s, k, t, sig, r, q):
        w = 1 if kind == 'call' else -1
        p = bsm.price(kind, s, k, t, sig, r, q)
        self.assertGreaterEqual(w * (bsm.price(kind, s * 1.01, k, t, sig, r, q) - p), -1e-10)
        self.assertGreaterEqual(bsm.price(kind, s, k, t, sig * 1.01, r, q) - p, -1e-10)

    @BOUNDED
    @given(kinds, spots, strikes, times, vols)
    def test_monotone_in_time_without_carry(self, kind, s, k, t, sig):
        self.assertGreaterEqual(bsm.price(kind, s, k, t * 1.01, sig) - bsm.price(kind, s, k, t, sig), -1e-10)

    @BOUNDED
    @given(kinds, spots, strikes, times, vols, rates, rates)
    def test_convex_in_strike_and_spot(self, kind, s, k, t, sig, r, q):
        h = 0.5
        p = lambda s_, k_: bsm.price(kind, s_, k_, t, sig, r, q)  # noqa: E731
        self.assertGreaterEqual(p(s, k - h) + p(s, k + h) - 2 * p(s, k), -1e-9)
        self.assertGreaterEqual(p(s - h, k) + p(s + h, k) - 2 * p(s, k), -1e-9)


if __name__ == '__main__':
    unittest.main()
