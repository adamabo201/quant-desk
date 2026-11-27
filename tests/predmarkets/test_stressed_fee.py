"""One stressed Kalshi fee (#2186): the scanner and the NWS weather study read event_match.stressed_fee, and it is
the formula all three copies held: ceil(0.07 * P * (1 - P)) for one contract, rounded up to the whole cent."""
from __future__ import annotations

import math
import random
import unittest

from lab.predmarkets import event_match as em, kalshi
from lab.research.studies import kalshi_weather_nws as nws
from lab.scanners import engine


def former_copy(price: float) -> float:
    """The body each of the three copies held before #2186, verbatim."""
    return math.ceil(round(0.07 * price * (1 - price) * 100, 6)) / 100


class StressedFeeTest(unittest.TestCase):
    def test_the_scanner_and_the_study_read_the_one_fee(self):
        self.assertFalse(hasattr(engine, 'stressed_fee'))  # its last reader, weather_fair, stopped on 2026-11-22
        self.assertIs(nws.stressed_fee, em.stressed_fee)
        self.assertFalse(hasattr(engine, '_stressed_fee'))

    def test_it_agrees_with_the_former_copies_on_random_prices_and_the_grid(self):
        rng = random.Random(2186)
        prices = [rng.uniform(0.01, 0.99) for _ in range(50)] + [c / 100 for c in range(1, 100)]
        for p in prices:
            with self.subTest(p=p):
                self.assertEqual(em.stressed_fee(p), former_copy(p))

    def test_it_is_never_below_the_exact_one_contract_taker_fee(self):
        """Stressed on purpose: Kalshi charges to $0.0001 (kalshi.taker_fee); the stress rounds up to the cent."""
        rng = random.Random(14)
        for _ in range(50):
            p = rng.uniform(0.01, 0.99)
            self.assertGreaterEqual(em.stressed_fee(p) + 1e-12, kalshi.taker_fee(p, 1))


if __name__ == '__main__':
    unittest.main()
