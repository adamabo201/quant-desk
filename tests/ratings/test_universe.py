"""The rated universe (lab.ratings.universe and lab.ratings.crypto, #2478).

The parsers run on recorded downloads in tests/fixtures/ratings/: State Street's SPY holdings workbook of 2026-11-12 and
the Nasdaq screener of 2026-11-13 (trimmed to the fields used and to names worth at least $2B). The committed
universe.csv is checked against the floors."""
import unittest
from pathlib import Path

from lab.data.loaders import CRYPTO
from lab.ratings import crypto, universe

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'ratings'


class Parsers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.as_of, cls.spy = universe.parse_spy((FIXTURES / 'spy_holdings_2026-11-13.xlsx').read_bytes())
        cls.screener = universe.parse_screener((FIXTURES / 'nasdaq_screener_2026-11-13.json').read_bytes())

    def test_spy_holdings(self):
        self.assertEqual(self.as_of, '2026-11-12')
        symbols = {h['symbol'] for h in self.spy}
        self.assertTrue(495 <= len(symbols) <= 510, len(symbols))
        self.assertTrue({'AAPL', 'NVDA', 'BRK.B', 'GOOGL', 'GOOG'} <= symbols)
        self.assertFalse([s for s in symbols if not universe.TICKER.match(s)])

    def test_share_classes_spelled_one_way(self):
        self.assertEqual(universe.ticker('BRK/B'), 'BRK.B')
        self.assertIn('BRK.B', {r['symbol'] for r in self.screener})

    def test_build_applies_the_floors(self):
        asked = []

        def volume(symbol):
            asked.append(symbol)
            return 60e6 if symbol != 'NOTLIQUID' else 1e6

        screener = self.screener + [
            {'symbol': 'NOTLIQUID', 'name': 'Thin', 'sector': 'Finance', 'country': 'United States', 'market_cap': 20e9},
            {'symbol': 'ABROAD', 'name': 'Foreign', 'sector': 'Energy', 'country': 'Canada', 'market_cap': 90e9},
            {'symbol': 'SMALL', 'name': 'Small', 'sector': 'Energy', 'country': 'United States', 'market_cap': 9e9},
            {'symbol': 'BIGM', 'name': 'Big Inc. Depositary Shares representing a 1/20th Interest in a Share of '
             'Series A Mandatory Convertible Preferred Stock', 'sector': 'Technology', 'country': 'United States',
             'market_cap': 500e9}]
        rows = universe.build(self.spy, screener, volume, self.as_of)
        symbols = {r['symbol'] for r in rows}
        self.assertTrue({h['symbol'] for h in self.spy} <= symbols)
        self.assertFalse({'NOTLIQUID', 'ABROAD', 'SMALL', 'BIGM', 'GOOGM', 'METAM', 'MPLX'} & symbols)
        self.assertNotIn('SMALL', asked)  # bars are fetched only for names over the cap floor
        self.assertFalse(set(asked) & {h['symbol'] for h in self.spy})
        for row in rows:
            if row['source'] == 'large-us':
                self.assertGreaterEqual(row['market_cap_usd'], universe.MIN_MARKET_CAP)
                self.assertGreaterEqual(row['dollar_volume_20d'], universe.MIN_DOLLAR_VOLUME)
        self.assertEqual([r['symbol'] for r in rows], sorted(symbols))

    def test_dollar_volume(self):
        import pandas as pd
        frame = pd.DataFrame({'close': [10.0] * 30, 'volume': [1e6] * 29 + [3e6]})
        self.assertAlmostEqual(universe.dollar_volume(frame), (19 * 10e6 + 30e6) / 20)


class Committed(unittest.TestCase):
    def test_universe_csv(self):
        rows = universe.load()
        self.assertTrue(480 <= len(rows) <= 800, len(rows))  # 715 on 2026-11-12; the plan guessed about 550
        self.assertEqual(len({r['as_of'] for r in rows}), 1)
        _, spy = universe.parse_spy((FIXTURES / 'spy_holdings_2026-11-13.xlsx').read_bytes())
        symbols = {r['symbol'] for r in rows}
        self.assertFalse({h['symbol'] for h in spy} - symbols, 'every S&P 500 holding is rated')
        for row in rows:
            self.assertIn(row['source'], ('sp500', 'large-us'))
            self.assertIn(row['sector_etf'], set(universe.SECTOR_ETF.values()) | {'SPY'})
            if row['source'] == 'large-us':
                self.assertIsNone(universe.NOT_COMMON.search(row['name']), row['symbol'])
                self.assertGreaterEqual(float(row['market_cap_usd']), universe.MIN_MARKET_CAP)
                self.assertGreaterEqual(float(row['dollar_volume_20d']), universe.MIN_DOLLAR_VOLUME)


class Coins(unittest.TestCase):
    def test_fixed_list_has_bars_and_no_stablecoin(self):
        self.assertEqual(len(crypto.SYMBOLS), 10)
        self.assertTrue(all(s in CRYPTO for s in crypto.SYMBOLS))
        self.assertFalse({'USDT/USD', 'USDC/USD', 'DOGE/USD', 'SHIB/USD', 'PEPE/USD'} & set(crypto.SYMBOLS))
        self.assertEqual(crypto.BENCHMARK, 'BTC/USD')


if __name__ == '__main__':
    unittest.main()
