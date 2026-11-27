"""Unit tests for execution quality metrics and book history cache (Batch 4, #1536)."""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from lab.marketdata import execution
from lab.desk import book


class TestExecutionMetrics(unittest.TestCase):
    def test_metrics_empty(self):
        res = execution.metrics([])
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['count'], 0)
        self.assertEqual(res['measured'], 0)
        self.assertIsNone(res['slippage_bp']['p50'])
        self.assertIsNone(res['slippage_bp']['max'])
        self.assertIsNone(res['latency_ms']['p50'])
        self.assertEqual(res['price_improvement'], {'count': 0, 'volume_pct': 0.0, 'avg_improvement_bp': None})
        self.assertEqual(res['venues'], {})
        # Backwards compatibility keys
        self.assertEqual(res['slippage'], res['slippage_bp'])
        self.assertEqual(res['latency'], res['latency_ms'])

    def test_the_window_is_served_with_the_figures(self):
        # #3010: "380 fills analyzed" beside 188 and 755 elsewhere, with no window; the page names count, limit and start day.
        fills = [{'venue': 'alpaca', 'slippage_bp': 1.0, 'ts': f'2026-11-0{d}T15:00:00Z'} for d in (3, 1, 2)]
        res = execution.metrics(fills, limit=2)
        self.assertEqual((res['count'], res['limit'], res['since'], res['measured']), (2, 2, '2026-11-01T15:00:00Z', 2))
        self.assertIsNone(execution.metrics([])['since'])

    def test_metrics_computation(self):
        sample_fills = [
            {'venue': 'alpaca', 'alpha': 'sma-trend', 'slippage_bp': -2.0, 'latency_ms': 100.0, 'qty': 10.0, 'price': 100.0},
            {'venue': 'alpaca', 'alpha': 'sma-trend', 'slippage_bp': 1.0, 'latency_ms': 150.0, 'qty': 10.0, 'price': 100.0},
            {'venue': 'okx', 'alpha': 'crypto-trend', 'slippage_bp': 3.0, 'latency_ms': 200.0, 'qty': 20.0, 'price': 50.0},
            {'venue': 'okx', 'alpha': 'crypto-trend', 'slippage_bp': 5.0, 'latency_ms': 250.0, 'qty': 20.0, 'price': 50.0},
        ]
        res = execution.metrics(sample_fills)
        self.assertEqual(res['count'], 4)
        self.assertEqual(res['measured'], 4)

        # Slippage distribution: [-2.0, 1.0, 3.0, 5.0]
        self.assertEqual(res['slippage_bp']['min'], -2.0)
        self.assertEqual(res['slippage_bp']['max'], 5.0)
        self.assertEqual(res['slippage_bp']['p50'], 2.0)
        self.assertIsNotNone(res['slippage_bp']['p10'])
        self.assertIsNotNone(res['slippage_bp']['p90'])
        self.assertIsNotNone(res['slippage_bp']['p99'])

        # Latency distribution: [100.0, 150.0, 200.0, 250.0]
        self.assertEqual(res['latency_ms']['max'], 250.0)
        self.assertEqual(res['latency_ms']['p50'], 175.0)
        self.assertIsNotNone(res['latency_ms']['p90'])
        self.assertIsNotNone(res['latency_ms']['p99'])

        # Price improvement: 1 fill (-2.0), qty = 10 out of 60 total
        pi = res['price_improvement']
        self.assertEqual(pi['count'], 1)
        self.assertEqual(pi['volume_pct'], 16.67)
        self.assertEqual(pi['avg_improvement_bp'], 2.0)

        # Venues breakdown
        self.assertIn('alpaca', res['venues'])
        self.assertIn('okx', res['venues'])
        self.assertEqual(res['venues']['alpaca']['count'], 2)
        self.assertEqual(res['venues']['alpaca']['slippage_p50'], -0.5)
        self.assertEqual(res['venues']['alpaca']['latency_p50'], 125.0)
        self.assertEqual(res['venues']['okx']['count'], 2)
        self.assertEqual(res['venues']['okx']['slippage_p50'], 4.0)
        self.assertEqual(res['venues']['okx']['latency_p50'], 225.0)

        # Filtering by venue
        filtered_alpaca = execution.metrics(sample_fills, venue='alpaca')
        self.assertEqual(filtered_alpaca['count'], 2)
        self.assertEqual(set(filtered_alpaca['venues'].keys()), {'alpaca'})

        # Filtering by alpha
        filtered_alpha = execution.metrics(sample_fills, alpha='crypto-trend')
        self.assertEqual(filtered_alpha['count'], 2)
        self.assertEqual(set(filtered_alpha['venues'].keys()), {'okx'})

    def test_kalshi_latency_is_labelled_as_the_resting_window(self):
        """#2981: Kalshi's median order-to-fill near 400 s is its limit orders resting up to 10 minutes, not a delay."""
        from lab.predmarkets import kalshi_trader as kt
        fills = [{'venue': 'kalshi', 'latency_ms': 405_795.0, 'slippage_bp': 125.7, 'ts': '2026-11-17T15:00:00Z'},
                 {'venue': 'alpaca', 'latency_ms': 820.0, 'slippage_bp': 1.4, 'ts': '2026-11-17T15:00:00Z'}]
        res = execution.metrics(fills)
        basis = res['venues']['kalshi']['basis']
        self.assertIn(f'resting up to {kt.REST_MINUTES} min ({kt.FAST_REST_MINUTES} min on fast crypto', basis['latency'])
        self.assertIn('mainnet mid at the fill', basis['slippage'])
        self.assertIn('decision price', basis['scorecards'])
        self.assertNotIn('basis', res['venues']['alpaca'])

    def test_metrics_from_database(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "fill_quality.sqlite"
            con = sqlite3.connect(db_path)
            con.execute('''CREATE TABLE fills(
                id INTEGER PRIMARY KEY, venue TEXT NOT NULL, env TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                price REAL NOT NULL, qty REAL, ts TEXT NOT NULL, fill_id TEXT, fee REAL,
                ref_venue TEXT, ref_symbol TEXT, mid REAL, bid REAL, ask REAL, mid_source TEXT, mid_ts TEXT,
                slippage REAL, slippage_bp REAL, recorded_at TEXT NOT NULL, error TEXT,
                alpha TEXT, order_ts TEXT, latency_ms REAL, fee_model REAL, alpha_basis TEXT)''')
            con.execute('''INSERT INTO fills(venue, env, symbol, side, price, qty, ts, recorded_at, slippage_bp, latency_ms, alpha)
                VALUES('alpaca', 'paper', 'SPY', 'buy', 500.0, 10.0, '2026-10-27T10:00:00Z', '2026-10-27T10:00:01Z', 0.5, 120.0, 'etf-sma-trend')''')
            con.execute('''INSERT INTO fills(venue, env, symbol, side, price, qty, ts, recorded_at, slippage_bp, latency_ms, alpha)
                VALUES('okx', 'demo', 'BTC/USDT:USDT', 'sell', 65000.0, 1.0, '2026-10-27T10:05:00Z', '2026-10-27T10:05:01Z', -1.5, 180.0, 'crypto-trend')''')
            con.commit()
            con.close()

            res = execution.metrics(db=db_path)
            self.assertEqual(res['count'], 2)
            self.assertEqual(res['measured'], 2)
            self.assertEqual(res['venues']['alpaca']['slippage_p50'], 0.5)
            self.assertEqual(res['venues']['okx']['slippage_p50'], -1.5)
            self.assertEqual(res['price_improvement']['count'], 1)


class TestBookHistoryCache(unittest.TestCase):
    def test_history_cache_mtime(self):
        with tempfile.TemporaryDirectory() as td:
            history_dir = Path(td)
            test_file = history_dir / "test_venue.jsonl"
            test_file.write_text("[1700000000, 10000.5]\n[1700000060, 10050.2]\n", encoding="utf-8")

            # Patch HISTORY_DIR in book
            orig_dir = book.HISTORY_DIR
            try:
                book.HISTORY_DIR = history_dir
                book.clear_history_cache()

                # First call loads and caches
                pts1 = book.history("test_venue")
                self.assertEqual(len(pts1), 2)
                self.assertEqual(pts1[0], [1700000000, 10000.5])

                # Cache hit
                self.assertIn("test_venue", book._BOOK_HISTORY_CACHE)

                # Mutating returned points should not affect internal cache
                pts1.append([1700000120, 10100.0])
                pts2 = book.history("test_venue")
                self.assertEqual(len(pts2), 2)

                # Appending line and recording
                test_file.write_text("[1700000000, 10000.5]\n[1700000060, 10050.2]\n[1700000120, 10100.0]\n", encoding="utf-8")
                pts3 = book.history("test_venue")
                self.assertEqual(len(pts3), 3)

                book.clear_history_cache()
                self.assertNotIn("test_venue", book._BOOK_HISTORY_CACHE)
            finally:
                book.HISTORY_DIR = orig_dir
                book.clear_history_cache()


if __name__ == '__main__':
    unittest.main()
