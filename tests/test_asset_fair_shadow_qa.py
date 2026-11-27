"""QA for the Kalshi trading gate (``paper_book.allowed``), first written for PR #117 (#110: asset_fair joined EARN_FIRST).
Since 2026-11-22 (simplify step 13) asset_fair, crypto_fair and weather_fair have stopped and left ``SCANNERS``, so the
gate is one rule for every scanner: on SCANNERS, not failing, and an earn-first one only once promising. Checked on every
scanner x status x market, and every order path reads the same gate."""
import inspect
import itertools
import unittest

from lab.predmarkets import paper_book
from lab.scanners import engine as scanners

STATUSES = (None, 'promising', 'failing', 'incubating', 'inconclusive', 'watch')
STOPPED = ('asset_fair', 'crypto_fair', 'weather_fair', 'news_drift')
NAMES = (*paper_book.SCANNERS, *STOPPED, 'range_arb', 'ai_forecast_curated', 'unknown')
MARKETS = ('KXWTI-26SEP28-T70.99', 'KXGOLDW-26OCT02-T3800', 'KXINX-26SEP26-B6500', 'KXBTCD-26SEP2508-T84499.99', '')


class Gate(unittest.TestCase):
    def test_the_stopped_scanners_left_both_lists(self):
        for name in STOPPED:
            self.assertNotIn(name, paper_book.SCANNERS)
            self.assertNotIn(name, paper_book.EARN_FIRST)
        self.assertEqual(paper_book.EARN_FIRST, ('event_consensus',))
        self.assertNotIn('ai_forecast', paper_book.EARN_FIRST)
        self.assertNotIn('cross_venue', paper_book.EARN_FIRST)

    def test_one_rule_for_every_scanner_status_and_market(self):
        n = 0
        for name, own, series in itertools.product(NAMES, STATUSES, STATUSES):
            for market in MARKETS:
                statuses = {k: v for k, v in ((name, own), (f"{name}:{market.split('-')[0]}", series)) if v}
                expected = name in paper_book.SCANNERS and own != 'failing' and not (name in paper_book.EARN_FIRST and own != 'promising')
                self.assertEqual(paper_book.allowed({'scanner': name, 'market': market}, statuses), expected, (name, market, statuses))
                n += 1
        self.assertGreater(n, 1000)

    def test_every_order_path_reads_the_same_gate(self):
        src = inspect.getsource(scanners.run_all)
        for call in ('paper_book.trade(con, fresh, book, gate)', 'kalshi_trader.withdraw(con, demo, gate)',
                     "kalshi_trader.place(con, demo, [s for s in fresh if s['created_at'] >= started], gate, public)"):
            self.assertIn(call, src)


if __name__ == '__main__':
    unittest.main()
