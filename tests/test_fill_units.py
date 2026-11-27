"""The mainnet fill record gets sizes and mids it can use on the next real fills (issue #101).

* A perps fill's size is contracts × the instrument's contract value (OKX ``ctVal``) from the venue, else the contract
  size logged with the order's quote. When neither is known the size is recorded as NULL, never as the contract count
  (``coins or f.qty`` recorded 1 OKX BTC contract as 1 BTC, 100× too much).
* The record accepts a NULL size (records written with ``qty NOT NULL`` are rebuilt once, keeping every row), and the
  slippage of such a fill is still measured.
* The ccxt adapter lists no contract size for a derivative whose market has none (it used to guess 1.0).
* Alpaca bars are the LATEST ``limit`` bars: without ``start`` Alpaca answers from 00:00 UTC, so every Alpaca fill
  older than 90 s found no 1-minute bar and was recorded without a mid (0 measured fills after any session).
* Kalshi candles are stamped with their period start, as every other source (they were stamped with the end, so a
  fill was measured against the minute before it).
No network: every venue reply is a local fake."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from lab import marketdata as md
from lab.trading import perps
from lab.marketdata import clients, fills
from lab.venues import Fill, Instrument
from lab.venues import alpaca as alpaca_venue
from lab.venues import ccxt_venue
from tests.test_fill_record import _Recorder
from tests.trading.test_perps import REC
from tests.trading.test_perps_minors import MIRROR, _Minors

T = 1_790_000_000_000  # epoch ms
# The record as releases before v3 wrote it: qty NOT NULL, then the v2 columns added in place.
SCHEMA_V1 = '''CREATE TABLE IF NOT EXISTS fills(
    id INTEGER PRIMARY KEY, venue TEXT NOT NULL, env TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
    price REAL NOT NULL, qty REAL NOT NULL, ts TEXT NOT NULL, fill_id TEXT, fee REAL,
    ref_venue TEXT, ref_symbol TEXT, mid REAL, bid REAL, ask REAL, mid_source TEXT, mid_ts TEXT,
    slippage REAL, slippage_bp REAL, recorded_at TEXT NOT NULL, error TEXT,
    UNIQUE(venue, env, fill_id))'''


def fill(qty=3.0, symbol='BTC/USDT:USDT'):
    return Fill(id='f1', order_id='o1', symbol=symbol, side='sell', qty=qty, price=84000.0, ts='2026-09-26T12:00:00Z',
                taker=False, client_id='lab1')


class FillCoins(unittest.TestCase):
    BTC = {'BTC/USDT:USDT': Instrument('okx', 'BTC/USDT:USDT', 'perp', contract_size=0.01)}

    def test_the_venue_contract_value_converts_contracts_to_coins(self):
        self.assertEqual(perps.fill_coins(fill(3.0), {}, self.BTC), 0.03)
        self.assertEqual(perps.fill_coins(fill(3.0), {'contract_size': 0.1}, self.BTC), 0.03)  # the venue's ctVal wins

    def test_the_quote_contract_size_is_the_fallback(self):
        self.assertEqual(perps.fill_coins(fill(2.0), {'contract_size': 0.1}, {}), 0.2)
        no_size = {'BTC/USDT:USDT': Instrument('okx', 'BTC/USDT:USDT', 'perp', contract_size=None)}
        self.assertEqual(perps.fill_coins(fill(2.0), {'contract_size': 0.1}, no_size), 0.2)

    def test_an_unknown_contract_value_is_none_never_the_contract_count(self):
        no_size = {'BTC/USDT:USDT': Instrument('okx', 'BTC/USDT:USDT', 'perp', contract_size=None)}
        for quote, insts in (({}, {}), ({}, no_size), ({'contract_size': None}, {}), ({'contract_size': 'x'}, {}),
                             ({'contract_size': 0}, {}), ({'contract_size': -0.01}, {})):
            with self.subTest(quote=quote, insts=insts):
                self.assertIsNone(perps.fill_coins(fill(3.0), quote, insts))


class CcxtContractSize(unittest.TestCase):
    def test_a_derivative_without_a_listed_contract_size_gets_none(self):
        self.assertEqual(ccxt_venue._contract_size({'contractSize': 0.01}, 'perp'), 0.01)
        self.assertEqual(ccxt_venue._contract_size({'contractSize': '0.1'}, 'perp'), 0.1)
        self.assertIsNone(ccxt_venue._contract_size({}, 'perp'))
        self.assertIsNone(ccxt_venue._contract_size({'contractSize': None}, 'future'))
        self.assertEqual(ccxt_venue._contract_size({}, 'spot'), 1.0)

    def test_the_perps_client_leaves_such_a_market_out(self):
        class V:
            id, env, kind, configured = 'okx', 'demo', 'perp', True

            def instruments(self, kind=None):
                return [Instrument('okx', 'BTC/USDT:USDT', 'perp', active=True, contract_size=0.01, settle='USDT'),
                        Instrument('okx', 'ETH/USDT:USDT', 'perp', active=True, contract_size=None, settle='USDT')]
        self.assertEqual(list(perps.DemoPerps(V()).instruments()), ['BTC-USD'])  # no size: not sized, not traded


class PerpsFillSizes(_Minors):
    """The real ``perps.cycle`` on recorded OKX demo replies (BTC ctVal 0.01): one contract fills."""

    def fill_after_first_cycle(self, drop_contract_size: bool):
        out = self.run_cycle({}, MIRROR)
        cid = out['trades'][0]['client_id']
        log = perps.orders_log('okx')
        if drop_contract_size:  # a quote logged without contract_size: the case that recorded contracts as coins
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            for r in rows:
                r.pop('contract_size', None)
            log.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        self.http.fills = json.loads(json.dumps(REC['synthetic']['fills_history']).replace('{clOrdId}', cid))

    def test_a_quote_without_contract_size_records_coins_from_the_venue_ctval(self):
        self.fill_after_first_cycle(drop_contract_size=True)
        with patch.object(fills, 'observe_fill') as observe:
            self.run_cycle({}, MIRROR)
        row = json.loads(perps.fills_log('okx').read_text().splitlines()[-1])
        self.assertEqual((row['contracts'], row['coins']), (1.0, 0.01))
        self.assertEqual(observe.call_args.args[5], 0.01)  # 1 contract × 0.01 BTC, not 1 BTC
        self.assertAlmostEqual(observe.call_args.kwargs['fee_model'], 0.01 * row['price'] * 2 / 1e4)

    def test_an_unknown_contract_value_records_a_null_size(self):
        self.fill_after_first_cycle(drop_contract_size=True)
        with patch.object(fills, 'observe_fill') as observe:
            perps.record_fills(self.okx, {}, datetime(2026, 9, 26, tzinfo=timezone.utc), instruments={})
        row = json.loads(perps.fills_log('okx').read_text().splitlines()[-1])
        self.assertEqual((row['contracts'], row['coins']), (1.0, None))
        self.assertIsNone(observe.call_args.args[5])  # never the contract count
        self.assertIsNone(observe.call_args.kwargs['fee_model'])  # no size, no modelled fee

    def test_record_fills_reads_the_venue_instruments_when_not_given(self):
        self.fill_after_first_cycle(drop_contract_size=True)
        with patch.object(fills, 'observe_fill') as observe:
            perps.record_fills(self.okx, {}, datetime(2026, 9, 26, tzinfo=timezone.utc))
        self.assertEqual(observe.call_args.args[5], 0.01)


class NullSizeRecord(_Recorder):
    def test_a_fill_without_a_size_is_recorded_and_measured(self):
        rec = fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.1, None, T, fill_id='n1', mid=100.0, db=self.db)
        self.assertIsNone(rec['qty'])
        self.assertAlmostEqual(rec['slippage_bp'], 10.0)
        row = self.rows()[0]
        self.assertIsNone(row['qty'])
        self.assertEqual(fills.gap([row])['measured'], 1)  # counts toward the readiness fill record
        for bad in (0, -1.0):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.1, bad, T, fill_id=f'b{bad}', mid=100.0, db=self.db)

    def test_observe_hands_a_null_size_through_the_worker(self):
        self.assertTrue(fills.observe_fill('okx', 'demo', 'BTC/USDT:USDT', 'sell', 100.0, None, T, fill_id='w1', mid=100.1))
        self.assertTrue(fills.drain(10))
        self.assertEqual((fills.STATS['recorded'], fills.STATS['errors']), (1, 0))
        self.assertIsNone(self.rows()[0]['qty'])

    def old_record(self, n=5):
        con = sqlite3.connect(self.db)
        con.execute(SCHEMA_V1)
        for col, kind in fills.EXTRA_COLUMNS:
            con.execute(f'ALTER TABLE fills ADD COLUMN {col} {kind}')
        con.execute('CREATE INDEX IF NOT EXISTS fills_venue_ts ON fills(venue, env, ts)')
        for i in range(n):
            con.execute('INSERT INTO fills(id, venue, env, symbol, side, price, qty, ts, fill_id, mid, mid_source, slippage_bp, '
                        "recorded_at, alpha) VALUES(?, 'okx', 'demo', 'BTC/USDT:USDT', 'buy', 100, 0.01, ?, ?, 100, 'quote', 0, 't', 'a')",
                        (10 + i, md.iso(T + i * 60_000), f'old-{i}'))
        con.commit()
        before = [tuple(r) for r in con.execute('SELECT * FROM fills ORDER BY id')]
        con.close()
        return before

    def test_an_old_not_null_record_is_rebuilt_keeping_every_row_id_and_dedupe(self):
        before = self.old_record()
        con = fills.connect(self.db)
        try:
            self.assertFalse(fills._qty_not_null(con))
            cols = [r[1] for r in con.execute('PRAGMA table_info(fills)')]
            after = [tuple(dict(r)[c] for c in cols) for r in con.execute('SELECT * FROM fills ORDER BY id')]
            self.assertEqual(after, before)  # same ids, same values, same column order
            again = fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'sell', 1.0, None, T, fill_id='old-0', mid=1.0, con=con)
            self.assertEqual(again['qty'], 0.01)  # the unique (venue, env, fill_id) still deduplicates
            fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'sell', 100.0, None, T + 1, fill_id='new', mid=100.0, con=con)
            self.assertIn('fills_venue_ts', [r[1] for r in con.execute('PRAGMA index_list(fills)')])
            self.assertEqual(con.execute("SELECT name FROM sqlite_master WHERE name='fills_v3'").fetchall(), [])
        finally:
            con.close()
        self.assertEqual(len(self.rows()), 6)
        self.assertIsNone(self.rows()[-1]['qty'])

    def test_concurrent_opens_of_an_old_record_rebuild_it_once(self):
        for trial in range(15):
            self.db.unlink(missing_ok=True)
            self.old_record(3)
            barrier, errors = threading.Barrier(6), []

            def open_and_record(i):
                try:
                    barrier.wait(5)
                    c = fills.connect(self.db)
                    fills.record_fill('okx', 'demo', 'BTC/USDT:USDT', 'buy', 100.0, None, T + i, fill_id=f'c{i}', mid=100.0, con=c)
                    c.close()
                except Exception as e:  # pragma: no cover - the failure being tested for
                    errors.append(f'{type(e).__name__}: {e}')
            threads = [threading.Thread(target=open_and_record, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(errors, [], f'trial {trial}')
            self.assertEqual(len(self.rows()), 9, f'trial {trial}')


# ------------------------------------------------------------------ Alpaca: the latest bars, not the day's first


NOW = datetime(2026, 9, 27, 0, 14, 30, tzinfo=timezone.utc)  # 4 minutes after the Sunday crypto session


class AlpacaBarsServer:
    """Alpaca's crypto/stock bars endpoints as they behave: a bar for every minute of the day so far; without
    ``start`` the window starts at 00:00 UTC of the current day; ``sort`` asc (default) or desc; at most ``limit``."""
    configured = True

    def __init__(self, now=NOW, first=None):
        self.now, self.urls = now, []
        first = first or now.replace(hour=0, minute=0, second=0) - timedelta(days=1)
        n = int((now - first).total_seconds() // 60)
        self.minutes = [first + timedelta(minutes=i) for i in range(n)]

    def _call(self, url):
        self.urls.append(url)
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        start = datetime.fromisoformat(q['start'].replace('Z', '+00:00')) if 'start' in q else self.now.replace(hour=0, minute=0, second=0)
        rows = [m for m in self.minutes if m >= start]
        rows = sorted(rows, reverse=q.get('sort') == 'desc')[:int(q['limit'])]
        bars = [{'t': m.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': 100 + m.minute, 'h': 101 + m.minute, 'l': 99 + m.minute,
                 'c': 100 + m.minute, 'v': 1} for m in rows]
        return {'bars': {q['symbols']: bars}} if 'symbols' in q else {'bars': bars}


class AlpacaLatestBars(unittest.TestCase):
    def setUp(self):
        self.api = AlpacaBarsServer()
        self.venue = alpaca_venue.AlpacaVenue(api=self.api)
        self.clock = patch.object(alpaca_venue.time, 'time', return_value=NOW.timestamp())
        self.clock.start()

    def tearDown(self):
        self.clock.stop()

    def test_bars_are_the_latest_limit_oldest_first(self):
        for symbol in ('BTC/USD', 'SPY'):
            with self.subTest(symbol):
                bars = self.venue.bars(symbol, '1m', 5)
                self.assertEqual([b.ts for b in bars], ['2026-09-27T00:09:00Z', '2026-09-27T00:10:00Z', '2026-09-27T00:11:00Z',
                                                        '2026-09-27T00:12:00Z', '2026-09-27T00:13:00Z'])
                self.assertIn('sort=desc', self.api.urls[-1])
                self.assertIn('start=', self.api.urls[-1])
        self.assertIn('feed=iex', self.api.urls[-1])

    def test_an_alpaca_fill_minutes_old_is_measured_against_its_own_minute(self):
        """The Sunday 00:10 crypto session: the ledger sees the fill minutes later, past the live-quote window."""
        src = clients.AlpacaData(api=self.api)
        ts = md.parse_ms('2026-09-27T00:10:05Z')
        with patch.dict(md._sources, {('alpaca', 'client'): src}):
            rec = fills.record_fill('alpaca', 'paper', 'BTC/USD', 'buy', 111.0, 0.01, ts, fill_id='a1',
                                    db=Path(self.tmp_db()), now=int(NOW.timestamp() * 1000))
        self.assertEqual((rec['mid_source'], rec['mid_ts'], rec['mid']), ('bar_1m', '2026-09-27T00:10:00Z', 110.0))
        self.assertAlmostEqual(rec['slippage'], 1.0)

    def tmp_db(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return Path(d.name) / 'fill_quality.sqlite'


# ------------------------------------------------------------------ Kalshi: candles stamped with their start


class KalshiCandleStart(unittest.TestCase):
    def test_a_candle_is_stamped_with_its_period_start(self):
        end = 1790367300
        candles = {'candlesticks': [{'end_period_ts': end, 'price': {'close_dollars': '0.52', 'open_dollars': '0.50'},
                                     'yes_bid': {'close_dollars': '0.51'}, 'yes_ask': {'close_dollars': '0.53'}}]}

        def public(path):
            return candles if '/candlesticks' in path else {'market': {'event_ticker': 'KXBTCD-26SEP2617'}}
        k = clients.KalshiData(public=public)
        self.assertEqual(k.bars('KXBTCD-26SEP2617-T1', '1m', 1)[0].ts, md.iso((end - 60) * 1000))
        self.assertEqual(k.bars('KXBTCD-26SEP2617-T1', '1h', 1)[0].ts, md.iso((end - 3600) * 1000))
        # a fill inside that minute is measured against that candle, not the one before
        with patch.dict(md._sources, {('kalshi', 'client'): k}):
            m = fills.mainnet_mid('kalshi', 'KXBTCD-26SEP2617-T1', (end - 30) * 1000, now=(end + 240) * 1000)
        self.assertEqual((m['source'], m['mid']), ('bar_1m', 0.51))


if __name__ == '__main__':
    unittest.main()
