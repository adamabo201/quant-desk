"""v2 trader-room payloads (docs/product/ui-spec.md on frontend/trader-room-v2, "New payload fields"): fill fields, venues[]
with quality and readiness, cross_venue v2 rows and events, the /api/markets/cross series and marketdata.health.
Every field is tested for its value, for null when unknown, and for region-blocked (HTTP 451/403) and failed reads.
No network."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from unittest.mock import patch

from lab import marketdata as md
from lab.trading import perps
from lab.scanners import engine as scanners
from lab.marketdata import board, cross, execution, fills, health

T = 1_790_000_000_000
DAY = 86_400_000
NO_KEYS = tuple(k for k in ('ALPACA_STRATEGY_KEY', 'ALPACA_STRATEGY_SECRET', 'KALSHI_DEMO_CREDENTIALS_JSON', 'BYBIT_DEMO_KEY',
                           'BYBIT_DEMO_SECRET', 'OKX_DEMO_KEY', 'OKX_DEMO_SECRET', 'OKX_DEMO_PASSPHRASE', 'BINANCE_TESTNET_KEY',
                           'BINANCE_TESTNET_PRIVATE_KEY', 'LAB_LIVE_EXECUTE', 'OKX_PERPS_TRADE', 'BYBIT_PERPS_TRADE', 'KALSHI_DEMO_TRADING',
                           'PERPS_VENUE', 'KALSHI_HEDGE', 'KALSHI_PERPS_TRADE', 'BYBIT_SPOT_TRADE', 'CRYPTO_VENUE'))


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / 'fill_quality.sqlite'
        self.patches = [patch.object(fills, 'DB', self.db), patch.object(board, 'DB', self.dir / 'cross_history.sqlite'),
                        patch.object(perps, 'LIVE_DIR', self.dir / 'live'), patch.object(scanners, 'DB', self.dir / 'scanners.sqlite')]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def fill(self, venue, i, price, mid, side='buy', symbol='BTC/USDT:USDT', **kw):
        con = fills.connect(self.db)
        try:
            return fills.record_fill(venue, 'demo' if venue != 'alpaca' else 'paper', symbol, side, price, kw.pop('qty', 1.0), T + i * 60_000,
                                     fill_id=f'{venue}-{i}', mid=mid, con=con, **kw)
        finally:
            con.close()


# ------------------------------------------------------------------ fill rows (Execution -> Fills)


class FillFields(_Tmp):
    def test_recorded_fills_gain_the_mainnet_mid_signed_slippage_alpha_fee_model_and_latency(self):
        self.fill('okx', 1, 100.05, 100.0, alpha='kalshi-hedge', fee_model=0.02, order_ts=T + 60_000 - 250)
        self.fill('kalshi', 2, 0.53, 0.51, symbol='KXFED-X', alpha='cross_venue')
        self.fill('okx', 3, 100.0, 40.0)  # a mid in other units: no slippage and no mid shown
        rows = execution.fill_fields([{'id': 'okx-1', 'venue': 'okx'}, {'id': 'kalshi-2', 'venue': 'kalshi'}, {'id': 'okx-3', 'venue': 'okx'},
                                      {'id': 'never', 'venue': 'alpaca', 'price': 5}])
        okx, kal, mismatch, unknown = rows
        self.assertEqual((okx['alpha'], okx['mainnet_mid'], okx['mainnet_venue'], okx['fee_model'], okx['latency_ms']),
                         ('kalshi-hedge', 100.0, 'okx', 0.02, 250.0))
        self.assertAlmostEqual(okx['slip_bps'], 5.0)  # bought above mainnet: positive = worse for us
        self.assertIsNone(okx['slip_c'])
        self.assertEqual(okx['mid_at'], md.iso(T + 60_000))
        self.assertEqual((kal['slip_c'], kal['slip_bps'], kal['alpha']), (2.0, None, 'cross_venue'))  # Kalshi in cents
        self.assertEqual((mismatch['mainnet_mid'], mismatch['slip_bps'], mismatch['mid_source']), (None, None, 'unit_mismatch'))
        self.assertIn('different units', mismatch['mid_error'])
        self.assertEqual({k: unknown[k] for k in execution.FILL_FIELDS}, dict.fromkeys(execution.FILL_FIELDS))  # null, never a guess
        self.assertEqual(unknown['price'], 5)

    def test_a_scoped_bybit_ledger_fill_finds_its_record_by_the_broker_id(self):
        # the ledger keys Bybit demo fills '<account>/<id>' (ledger._scoped); observe records the raw id (#1466)
        self.fill('bybit', 4, 100.05, 100.0, symbol='BTC/USDT')
        row, = execution.fill_fields([{'id': 'bybit:demo/bybit-4', 'venue': 'bybit', 'account': 'bybit:demo'}])
        self.assertAlmostEqual(row['slip_bps'], 5.0)

    def test_an_unreadable_mainnet_mid_and_a_missing_record_are_null(self):
        with patch.object(fills, 'quote', side_effect=md.SourceError('api.bybit.com in backoff: HTTP 403 (region block?)')):
            fills.record_fill('bybit', 'demo', 'BTC/USDT:USDT', 'sell', 100.0, 1, T, fill_id='b1', db=self.db, now=T)
        row = execution.fill_fields([{'id': 'b1', 'venue': 'bybit'}])[0]
        self.assertEqual((row['mainnet_mid'], row['slip_bps'], row['mid_source'], row['mainnet_venue']), (None, None, 'unavailable', 'bybit'))
        self.assertIn('HTTP 403', row['mid_error'])
        os.remove(self.db)
        self.assertEqual(execution.fill_fields([{'id': 'b1', 'venue': 'bybit'}])[0]['slip_bps'], None)
        self.assertFalse(self.db.exists())  # a read never creates the record

    def test_perps_fills_join_the_list_in_the_ledger_shape(self):
        log = perps.fills_log('okx')
        log.parent.mkdir(parents=True)
        log.write_text('\n'.join(json.dumps(r) for r in (
            {'at': '2026-09-26T10:00:00+00:00', 'fill_id': 'p1', 'ticker': 'BTC-USDT-SWAP', 'symbol': 'BTC/USDT:USDT', 'side': 'sell',
             'contracts': 1.0, 'coins': 0.01, 'price': 84000.0, 'fee': 0.0168, 'ts': '2026-09-26T09:59:58.000Z', 'order_id': 'o', 'label': 'OKX demo'},
            {'at': '2026-09-26T11:00:00+00:00', 'fill_id': 'p2', 'ticker': 'ETH-USDT-SWAP', 'side': 'buy', 'contracts': 2.0, 'price': 2700.0,
             'owners': ['crypto-trend', 'kalshi-hedge']},
            {'at': '2026-09-26T09:00:00+00:00', 'fill_id': 'p0', 'ticker': 'BTC-USDT-SWAP', 'side': 'buy', 'contracts': 1.0, 'price': 84000.0,
             'alpha': 'crypto-trend', 'owners': ['crypto-trend']})) + '\n')
        rows = execution.perps_fill_rows(10)
        self.assertEqual([(r['id'], r['venue'], r['qty'], r['unit']) for r in rows],
                         [('p2', 'okx', 2.0, 'contracts'), ('p1', 'okx', 0.01, 'coins'), ('p0', 'okx', 1.0, 'contracts')])
        self.assertEqual(rows[1]['at'], '2026-09-26T09:59:58.000Z')  # the venue's fill time
        # #67: tagged by their account, not as the Alpaca strategy account's fills; owners are alphas[] ids
        self.assertEqual([(r['tag'], r['owners']) for r in rows],
                         [('perps', ['crypto-trend', 'kalshi-hedge']), ('perps', None), ('perps', ['crypto-trend'])])
        self.assertNotIn('strategy', {r['tag'] for r in rows})
        # QA M2: with no mainnet fill record the API keeps the fill log's own alpha; a recorded alpha still wins
        served = {r['id']: r for r in execution.fill_fields(rows)}
        self.assertEqual((served['p0']['alpha'], served['p2']['alpha'], served['p0']['mid_source']), ('crypto-trend', None, None))
        self.fill('okx', 9, 84000.0, 84000.0, alpha='kalshi-hedge')
        self.assertEqual(execution.fill_fields([dict(rows[2], id='okx-9')])[0]['alpha'], 'kalshi-hedge')
        with patch.dict(os.environ, {'OKX_PERPS_TRADE': '0'}):
            self.assertEqual(execution.perps_orders_24h('okx'), 0)


# ------------------------------------------------------------------ venues[] (Execution -> Venues)


class Venues(_Tmp):
    def venues(self, env=None, status=None):
        with patch.dict(os.environ):
            for k in NO_KEYS:
                os.environ.pop(k, None)
            os.environ.update(env or {})
            return {v['id']: v for v in execution.venues(status, today=date(2026, 9, 26))}

    def test_every_execution_venue_has_the_contract_fields(self):
        vs = self.venues()
        self.assertEqual(list(vs), ['alpaca', 'kalshi', 'okx', 'bybit', 'binance'])
        for v in vs.values():
            self.assertEqual(set(v), {'id', 'name', 'env', 'role', 'keys', 'connected', 'at', 'instruments', 'orders_24h', 'fills_n',
                                      'quality', 'readiness'})
            self.assertEqual(v['role'], 'reference' if v['id'] == 'binance' else 'execute')  # Binance: no order path (R2-BB-15)
            self.assertEqual([c['id'] for c in v['readiness']['checks']], ['data_parity', 'fill_record', 'kill_switch', 'limits', 'prod_keys'])
            self.assertFalse(v['readiness']['checks'][-1]['ok'])  # production keys: always the user's decision
            self.assertNotEqual(v['readiness']['stage'], 'live')
            self.assertLessEqual({'n', 'since', 'series', 'fee_model_bps', 'fee_actual_bps', 'unit'}, set(v['quality']))
        self.assertEqual((vs['kalshi']['quality']['unit'], 'median_slip_c' in vs['kalshi']['quality']), ('c', True))
        self.assertIn('median_slip_bps', vs['okx']['quality'])
        self.assertEqual({k: v['env'] for k, v in vs.items()}, {'alpaca': 'paper', 'kalshi': 'demo', 'okx': 'demo', 'bybit': 'demo', 'binance': 'testnet'})
        # what nobody read is null; a venue with no order path has no orders
        self.assertEqual((vs['alpaca']['connected'], vs['alpaca']['orders_24h'], vs['binance']['orders_24h']), (None, None, 0))
        self.assertEqual((vs['okx']['orders_24h'], vs['okx']['fills_n'], vs['okx']['quality']['median_slip_bps']), (0, 0, None))

    def test_stages_data_demo_measured_ready_and_never_live(self):
        keys = {'OKX_DEMO_KEY': 'k', 'OKX_DEMO_SECRET': 's', 'OKX_DEMO_PASSPHRASE': 'p'}
        self.assertEqual(self.venues()['okx']['readiness']['stage'], 'data')  # no demo keys: mainnet data only
        self.assertEqual(self.venues(keys)['okx']['readiness']['stage'], 'data')  # keys, but the switch is off and nothing filled
        on = {**keys, 'OKX_PERPS_TRADE': '1', 'LAB_LIVE_EXECUTE': '1'}
        self.assertEqual(self.venues(on)['okx']['readiness']['stage'], 'demo')
        self.assertEqual(self.venues({**on, 'PERPS_VENUE': 'bybit'})['okx']['readiness']['stage'], 'data')  # the job trades Bybit instead
        for i in range(20):
            self.fill('okx', i, 100.2, 100.0)  # 20 bp worse than mainnet: measured, not at parity
        okx = self.venues(keys)['okx']
        self.assertEqual(okx['readiness']['stage'], 'measured')
        checks = {c['id']: c for c in okx['readiness']['checks']}
        self.assertEqual((checks['fill_record']['ok'], checks['fill_record']['n'], checks['fill_record']['need']), (True, 20, 20))
        self.assertFalse(checks['data_parity']['ok'])
        self.assertAlmostEqual(okx['quality']['median_slip_bps'], 20.0)
        self.assertEqual(okx['fills_n'], 20)
        for i in range(20, 60):
            self.fill('okx', i, 100.02, 100.0, fee=0.02, fee_model=0.05)
        okx = self.venues(keys)['okx']
        self.assertEqual(okx['readiness']['stage'], 'ready')  # parity, record, switch and limits pass; production keys do not
        self.assertFalse(okx['readiness']['checks'][-1]['ok'])
        q = okx['quality']
        self.assertAlmostEqual(q['median_slip_bps'], 2.0)
        self.assertEqual((q['fee_actual_bps'], q['fee_model_bps']), (2.0, 5.0))
        self.assertEqual(len(q['series']), 60)
        self.assertEqual(q['series'][-1], [md.iso(T + 59 * 60_000), 2.0])
        self.assertEqual(q['since'], md.iso(T))

    def test_stage_ready_and_fills_readiness_ready_are_one_definition(self):
        """#62 QA finding 4: every combination of the seven fills.readiness checks gives stage `ready` exactly when
        fills.readiness() is ready, and then every v2 check but prod_keys passes (and only then)."""
        import itertools
        names = [c['name'] for c in fills.readiness('okx', db=self.db, today=date(2026, 9, 26))['checks']]
        grouped = [n for group in fills.V2_CHECKS.values() for n in group]
        self.assertEqual(sorted(grouped), sorted(names))  # each check in exactly one v2 group
        for oks in itertools.product((True, False), repeat=len(names)):
            rep = {'ready': all(oks), 'checks': [{'name': n, 'ok': ok, 'detail': n} for n, ok in zip(names, oks)], 'gap': {'measured': 0}}
            for sending in (True, False):
                v2 = execution.readiness('okx', rep, sending)
                visible = all(c['ok'] for c in v2['checks'] if c['id'] != 'prod_keys')
                self.assertEqual((v2['stage'] == 'ready', visible), (rep['ready'], rep['ready']), oks)
                self.assertFalse(v2['checks'][-1]['ok'])

    def test_stale_fees_or_missing_demo_keys_keep_a_measured_venue_from_ready(self):
        keys = {'OKX_DEMO_KEY': 'k', 'OKX_DEMO_SECRET': 's', 'OKX_DEMO_PASSPHRASE': 'p'}
        for i in range(25):
            self.fill('okx', i, 100.02, 100.0)
        self.assertEqual(self.venues(keys)['okx']['readiness']['stage'], 'ready')
        # no demo keys: fills.readiness is not ready, so neither is the stage, and the failing check says why
        okx = self.venues()['okx']['readiness']
        record = next(c for c in okx['checks'] if c['id'] == 'fill_record')
        self.assertEqual((okx['stage'], record['ok']), ('measured', False))
        self.assertIn('demo_keys: missing', record['detail'])
        # a fee schedule older than 120 days: not ready either
        with patch.dict(os.environ):
            for k in NO_KEYS:
                os.environ.pop(k, None)
            os.environ.update(keys)
            stale = {v['id']: v for v in execution.venues(today=date(2027, 7, 1))}['okx']['readiness']
            rep = fills.readiness('okx', db=self.db, today=date(2027, 7, 1))
        parity = next(c for c in stale['checks'] if c['id'] == 'data_parity')
        self.assertEqual((stale['stage'], parity['ok'], rep['ready']), ('measured', False, False))
        self.assertIn('fees_known', parity['detail'])

    def test_kalshi_quality_is_in_cents_and_the_status_from_the_jobs_is_carried(self):
        for i in range(5):
            self.fill('kalshi', i, 0.53 if i % 2 else 0.52, 0.52, symbol='KXFED-X', side='buy', qty=10, fee=0.18)
        k = self.venues({'KALSHI_DEMO_CREDENTIALS_JSON': '{}'}, {'kalshi': {'connected': True, 'at': 't', 'orders_24h': 7}})['kalshi']
        self.assertEqual((k['connected'], k['at'], k['orders_24h'], k['keys']), (True, 't', 7, True))
        self.assertEqual((k['quality']['median_slip_c'], k['quality']['p90_slip_c'], k['quality']['n']), (0.0, 1.0, 5))
        self.assertEqual(k['readiness']['stage'], 'demo')  # KALSHI_DEMO_TRADING defaults on
        self.assertIn('KALSHI_DEMO_TRADING', k['readiness']['checks'][2]['detail'])

    def test_binance_has_no_order_path_and_says_so(self):
        b = self.venues({'BINANCE_TESTNET_KEY': 'k', 'BINANCE_TESTNET_PRIVATE_KEY': 'p'})['binance']
        checks = {c['id']: c for c in b['readiness']['checks']}
        self.assertEqual((b['keys'], b['readiness']['stage'], checks['kill_switch']['ok'], checks['limits']['ok']), (True, 'data', False, False))
        self.assertIn('no production order path', checks['kill_switch']['detail'])

    def test_a_broken_fill_record_leaves_quality_empty_not_invented(self):
        self.db.write_text('not a database')
        vs = self.venues()
        self.assertEqual({v['quality']['n'] for v in vs.values()}, {0})


# ------------------------------------------------------------------ cross_venue v2 and /api/markets/cross (Markets)


def leg(venue, kind, symbol, mid, *, funding=None, stale=False, error=None, spread=1.0):
    return {'venue': venue, 'kind': kind, 'symbol': symbol, 'mid': mid, 'mid_usd': mid, 'spread_bp': spread, 'funding_apr': funding,
            'next_funding': '2026-09-26T16:00:00.000Z' if funding is not None else None, 'ts': md.iso(T), 'stale': stale, 'error': error,
            'age_s': 1.0}


def snapshot(at=T, cb=100_000.0):
    blocked = 'SourceError: api.binance.com in backoff: HTTP 451 (region block?)'
    rows = [leg('coinbase', 'spot', 'BTC/USD', cb), leg('kraken', 'spot', 'BTC/USD', 100_010.0), leg('okx', 'spot', 'BTC/USDT', 100_020.0),
            leg('alpaca', 'spot', 'BTC/USD', 99_990.0), leg('binance', 'spot', 'BTC/USDT', None, stale=True, error=blocked),
            leg('bybit', 'spot', 'BTC/USDT', None, stale=True, error='SourceError: api.bybit.com: HTTP 403'),
            leg('okx', 'perp', 'BTC/USDT:USDT', 100_050.0, funding=0.05), leg('hyperliquid', 'perp', 'BTC/USDC:USDC', 100_040.0, funding=0.30),
            leg('kraken', 'perp', 'BTC/USD:USD', None, stale=True, error='timeout'),
            leg('binance', 'perp', 'BTC/USDT:USDT', None, stale=True, error=blocked)]
    return {'symbol': 'BTC', 'at': md.iso(at), 'index': cb, 'rows': rows}


class CrossBoard(_Tmp):
    def test_quotes_best_and_region_blocked_legs(self):
        with patch.object(cross, 'refresh', side_effect=lambda s, now=None: s):
            v2 = board.cross_venue({'BTC': snapshot()}, now=T)
        self.assertEqual((v2['reference'], v2['venues'][0]), ('coinbase', 'coinbase'))
        self.assertEqual(set(v2['venues']), {'coinbase', 'kraken', 'okx', 'alpaca', 'binance', 'bybit', 'hyperliquid'})
        r = v2['rows'][0]
        self.assertEqual(set(r), {'symbol', 'ref_mid', 'change_24h', 'quotes', 'dislocation_bps', 'best', 'best_why', 'scenarios', 'spark'})
        self.assertEqual((r['symbol'], r['ref_mid'], r['change_24h'], r['spark']), ('BTC', 100_000.0, None, []))  # no history yet: null
        self.assertAlmostEqual(r['dislocation_bps'], 3.0)  # (100,020 - 99,990) / 100,000
        q = r['quotes']
        for v in ('binance', 'bybit'):  # refused by region from a cloud host: reported, not hidden, and no invented price
            self.assertEqual((q[v]['mid'], q[v]['perp_mid'], q[v]['stale'], q[v]['blocked']), (None, None, True, True), v)
        self.assertIn('451', q['binance']['error'])
        self.assertEqual((q['kraken']['mid'], q['kraken']['perp_mid'], q['kraken']['blocked']), (100_010.0, None, False))
        self.assertEqual(set(q['okx']), {'mid', 'spread_bps', 'perp_mid', 'perp_spread_bps', 'funding_ann', 'next_funding_at', 'basis_bps', 'stale', 'error', 'blocked'})
        self.assertEqual((q['okx']['funding_ann'], q['okx']['basis_bps']), (0.05, 5.0))
        self.assertEqual(q['coinbase']['perp_mid'], None)
        best = r['best']
        # funding: short Hyperliquid (30%/yr), long OKX (5%/yr) for 7 days = 47.9 bp gross; fees 2 x 2 x (5 + 4.5) = 38 bp
        self.assertEqual((best['kind'], best['long'], best['short'], best['fees_bps']), ('funding', 'okx', 'hyperliquid', 38.0))
        self.assertAlmostEqual(best['gross_bps'], 0.25 * 7 / 365 * 1e4, places=1)
        self.assertAlmostEqual(best['net_bps'], best['gross_bps'] - 38.0 - 2.0, places=1)  # and each leg's 1 bp spread (half on each of 4 fills)
        self.assertTrue(best['tradeable'])
        self.assertIn('if these rates held 7 days', best['why'])
        # #234 part 4: the row serves both scenarios, each with its own horizon, cost basis and shadow mode, and
        # ``best`` is the widest of them (the same row, not a second computation)
        by_kind = {c['scenario_kind']: c for c in r['scenarios']}
        self.assertEqual(set(by_kind), {'spot_gap', 'funding_carry'})
        self.assertEqual((by_kind['spot_gap']['kind'], by_kind['funding_carry']['kind']), ('price', 'funding'))  # kind unchanged
        self.assertIs(max(r['scenarios'], key=lambda c: c['net_bps']), best)
        self.assertEqual((by_kind['spot_gap']['horizon'], by_kind['funding_carry']['horizon']), ('instant', '7d'))
        self.assertEqual({c['mode'] for c in r['scenarios']}, {'shadow'})

    def test_no_fresh_pair_gives_no_best_and_fees_that_beat_the_gap_are_not_tradeable(self):
        s = snapshot()
        for row in s['rows']:
            if row['kind'] == 'perp':
                row.update(stale=True, mid_usd=None, error='timeout')
        qs = board.quotes(s)
        best = board.best(qs)  # spot: long alpaca (99,990), short okx (100,020): 3 bp gross against 2 x 2 x (25 + 10) = 140 bp
        self.assertEqual((best['kind'], best['long'], best['short'], best['tradeable']), ('price', 'alpaca', 'okx', False))
        self.assertEqual(best['why'], 'fees and spreads exceed the spot price gap')
        self.assertIsNone(board.best({v: dict(q, mid=None) for v, q in qs.items()}))
        self.assertIsNone(board.taker_bps('coinbase', 'spot'))  # tiered: not recorded, so Coinbase is never a priced leg

    def test_history_gives_change_24h_spark_and_the_detail_series(self):
        for i, at in enumerate(range(T - DAY - 600_000, T + 1, 3_600_000)):
            board.record({'BTC': snapshot(at, cb=100_000.0 - 100 * (25 - i))}, now=at)
        board.record({'BTC': snapshot(T - 20 * DAY)}, now=T - 20 * DAY)
        board.record({'BTC': snapshot(T)}, now=T)  # prunes the 20-day-old point
        con = sqlite3.connect(board.DB)
        self.assertEqual(con.execute('SELECT MIN(t) FROM points').fetchone()[0], T - DAY - 600_000)
        con.close()
        with patch.object(cross, 'refresh', side_effect=lambda s, now=None: s):
            r = board.cross_venue({'BTC': snapshot()}, now=T)['rows'][0]
        self.assertAlmostEqual(r['change_24h'], round(100_000.0 / 97_500.0 - 1, 5))  # the point 24 h (within 30 min) before
        self.assertEqual(len(r['spark']), 24)  # hourly: the last point of each hour of the last day
        self.assertEqual(r['spark'][-1][1], 3.0)
        d = board.detail('BTC', '1D', now=T)
        self.assertEqual(set(d), {'range', 'since', 'series', 'brackets', 'brackets_note'})
        self.assertEqual(set(d['series']), {'ref', 'dev_bps', 'funding_ann'})
        self.assertEqual(d['series']['ref'][-1], [md.iso(T), 100_000.0])
        self.assertEqual(d['series']['dev_bps']['okx'][-1], [md.iso(T), 2.0])
        self.assertNotIn('binance', d['series']['dev_bps'])  # blocked: no points rather than invented ones
        self.assertEqual(d['series']['funding_ann']['hyperliquid'][-1], [md.iso(T), 0.3])
        self.assertIsNone(d['brackets'])  # no perp-implied model: null and a note, never a guess
        self.assertEqual(len(board.detail('BTC', '7D', now=T)['series']['ref']), 25)  # hourly buckets
        self.assertEqual(board.detail('XRP', '7D', now=T)['series'], {'ref': [], 'dev_bps': {}, 'funding_ann': {}})

    def test_events_from_the_scanners_records(self):
        con = scanners._db()
        now = md.iso(T)[:19] + '+00:00'
        con.execute('INSERT INTO forecast_marks(forecast_id, version, market, at, ai_p, low, high, bid, ask, last, ext_p) '
                    "VALUES('f1', 'v', 'KXFED-26OCT-H25', ?, .7, .6, .8, .70, .72, .71, .78)", (now,))
        con.execute('INSERT INTO forecast_marks(forecast_id, version, market, at, ai_p, low, high, bid, ask, last, ext_p) '
                    "VALUES('f2', 'v', 'KXOLD', '2026-01-01T00:00:00+00:00', .7, .6, .8, .1, .2, .1, .9)")
        meta = {'sources': {'polymarket': 0.60, 'sportsbooks': 0.62}}
        con.execute('INSERT INTO signals(id, scanner, created_at, market, close_at, side, price, fee, model_p, market_p, edge, meta) '
                    "VALUES('s1', 'event_consensus', ?, 'KXMLB-COL', 'x', 'no', 0.62, 0.02, 0.39, 0.40, 0.03, ?)", (now, json.dumps(meta)))
        con.commit()
        con.close()
        with patch.object(scanners, 'load_forecasts', return_value=[{'id': 'f1', 'question': 'Fed hikes 25bp on Oct 28'}]):
            evs = board.events(now=T)
        self.assertEqual(len(evs), 2)  # the stale January mark is not a live question
        fed = next(e for e in evs if e['alpha'] == 'cross_venue')
        self.assertEqual(set(fed), {'question', 'alpha', 'kalshi', 'polymarket', 'sportsbook', 'gap_c', 'fee_c', 'net_c', 'tradeable', 'at'})
        self.assertEqual((fed['question'], fed['kalshi'], fed['polymarket'], fed['sportsbook']),
                         ('Fed hikes 25bp on Oct 28', {'ticker': 'KXFED-26OCT-H25', 'mid': 0.71, 'spread': 0.02}, {'mid': 0.78}, None))
        self.assertAlmostEqual(fed['gap_c'], 7.0)
        self.assertEqual(fed['fee_c'], 1.42)  # ceil(0.07 x 0.72 x 0.28) at the YES ask, one contract
        self.assertAlmostEqual(fed['net_c'], 7.0 - 1.42 - 1.0)
        self.assertTrue(fed['tradeable'])
        game = next(e for e in evs if e['alpha'] == 'event_consensus')
        # the Kalshi market is the other side of the matched game: Polymarket 0.60 -> 0.40, books 0.62 -> 0.38
        self.assertEqual((game['polymarket'], game['sportsbook'], game['kalshi']['spread']), ({'mid': 0.4}, {'mid': 0.38}, 0.04))
        self.assertAlmostEqual(game['gap_c'], -1.0)
        self.assertFalse(game['tradeable'])
        self.assertEqual(board.events(scanners_db=self.dir / 'missing.sqlite', now=T), [])

    def test_events_read_the_marks_by_time_through_an_index_not_a_table_scan(self):
        """#67 item 1: /api/desk -> cross_venue -> events scanned all of forecast_marks on every request, holding a read
        lock the scanners' writes wait on. The index on ``at`` (``scanners._db``) turns both halves into index searches.
        Measured on a synthetic 2,000,000-row table (50 forecasts a minute for ~28 days): events() 823 ms -> 2.7 ms."""
        con = scanners._db()
        self.assertIn('marks_at', {r[1] for r in con.execute("SELECT type, name FROM sqlite_master WHERE type='index'")})
        now = md.iso(T)[:19] + '+00:00'
        for i in range(200):
            con.execute('INSERT INTO forecast_marks(forecast_id, version, market, at, bid, ask, ext_p) VALUES(?,?,?,?,?,?,?)',
                        (f'f{i % 20}', 'v', f'KX{i % 20}', md.iso(T - i * 60_000)[:19] + '+00:00', .4, .5, .6))
        con.commit()
        con.execute('ANALYZE')
        sql = ('SELECT m.* FROM forecast_marks m JOIN (SELECT market, MAX(at) at FROM forecast_marks '
               'WHERE ext_p IS NOT NULL AND at >= ? GROUP BY market) l ON m.market = l.market AND m.at = l.at')
        plan = ' | '.join(r[-1] for r in con.execute('EXPLAIN QUERY PLAN ' + sql, (now,)))
        con.close()
        self.assertIn('USING INDEX marks_at', plan)
        self.assertNotRegex(plan, r'SCAN (forecast_marks|m)\b')  # no full scan of the marks on either side
        with patch.object(scanners, 'load_forecasts', return_value=[]):
            evs = board.events(now=T)  # the query itself is unchanged: the latest mark of each of the 20 markets
        self.assertEqual((len(evs), {e['kalshi']['ticker'] for e in evs} <= {f'KX{i}' for i in range(20)}), (board.EVENTS_MAX, True))


class NetOfFeesMaths(unittest.TestCase):
    """QA (#62): the best-candidate maths from real venue readings: funding annualised per settlement interval
    (hourly Hyperliquid against 8-hourly OKX), fees on both legs at each venue's own taker rate, stressed 2x."""

    @staticmethod
    def snap(okx_rate, hl_rate):
        now = T + 1000
        fx = {'USDT': 1.0, 'USDC': 1.0, 'USD': 1.0}
        tick = lambda v, s: md.Ticker(v, s, 99_995.0, 100_005.0, ts=T)
        rows = [cross._row('coinbase', 'spot', 'BTC/USD', {'ticker': tick('coinbase', 'BTC/USD')}, None, fx, now),
                cross._row('okx', 'perp', 'BTC/USDT:USDT', {'ticker': tick('okx', 'BTC/USDT:USDT'),
                           'funding': md.Funding('okx', 'BTC/USDT:USDT', okx_rate, 8.0, ts=T)}, None, fx, now),
                cross._row('hyperliquid', 'perp', 'BTC/USDC:USDC', {'ticker': tick('hyperliquid', 'BTC/USDC:USDC'),
                           'funding': md.Funding('hyperliquid', 'BTC/USDC:USDC', hl_rate, 1.0, ts=T)}, None, fx, now)]
        return {'rows': rows}

    def test_equal_funding_at_different_intervals_has_no_gross_and_is_not_tradeable(self):
        qs = board.quotes(self.snap(0.0001, 0.0001 / 8))  # 1 bp per 8 h = 1/8 bp per hour = 10.95% a year on both
        self.assertAlmostEqual(qs['okx']['funding_ann'], 0.1095, places=4)
        self.assertAlmostEqual(qs['hyperliquid']['funding_ann'], 0.1095, places=4)
        best = board.best(qs)
        self.assertEqual((best['kind'], best['gross_bps'], best['tradeable']), ('funding', 0.0, False))

    def test_funding_spread_over_the_hold_net_of_both_legs(self):
        best = board.best(board.quotes(self.snap(0.0003, 0.0001 / 8)))  # OKX 32.85%/yr, Hyperliquid 10.95%/yr
        gross = (0.3285 - 0.1095) * board.HOLD_DAYS / 365 * 1e4    # 42.0 bp over 7 days
        self.assertEqual((best['long'], best['short']), ('hyperliquid', 'okx'))  # short the payer of the higher rate
        # four taker fills (open and close both legs) at OKX 5 bp and Hyperliquid 4.5 bp, stressed 2x
        self.assertEqual(best['fees_bps'], board.FEE_STRESS * 2 * (board.taker_bps('okx', 'perp') + board.taker_bps('hyperliquid', 'perp')))
        self.assertEqual(best['fees_bps'], 38.0)
        self.assertAlmostEqual(best['gross_bps'], gross, places=1)
        # #62 QA finding 3: half the 1 bp quoted spread (99,995 / 100,005) on each of the 4 fills = 2 bp
        self.assertEqual(best['spread_bps'], 2.0)
        self.assertAlmostEqual(best['net_bps'], gross - 38.0 - 2.0, places=1)
        self.assertTrue(best['tradeable'])
        best = board.best(board.quotes(self.snap(0.0002, 0.0001 / 8)))  # 21 bp gross does not beat 38 bp of fees
        self.assertFalse(best['tradeable'])
        self.assertEqual(best['why'], f'fees and spreads exceed {board.HOLD_DAYS} days of the funding spread')

    def test_ties_never_pair_a_venue_with_itself_and_one_venue_gives_no_best_with_a_why(self):
        """#62 QA finding 2: funding sits at the 0.01%/8h floor on many perps, so equal rates are common."""
        qs = board.quotes(self.snap(0.0001, 0.0001 / 8))
        qs['bybit'] = dict(qs['okx'])  # three venues at the same rate
        for _ in range(3):
            best = board.best(qs)
            self.assertNotEqual(best['long'], best['short'])
            self.assertEqual(best['gross_bps'], 0.0)
            self.assertFalse(best['tradeable'])
        only = {'okx': qs['okx'], 'coinbase': qs['coinbase']}  # one perp with a fee schedule; Coinbase spot has none
        self.assertEqual(board.best_why(only), (None, board.NO_PAIR))
        with patch.object(cross, 'refresh', side_effect=lambda s, now=None: s):
            snap = self.snap(0.0001, 0.0001 / 8)
            snap['rows'] = snap['rows'][:2]  # coinbase spot and OKX perp only
            snap['at'] = md.iso(T)
            with tempfile.TemporaryDirectory() as d:
                r = board.cross_venue({'BTC': snap}, db=Path(d) / 'h.sqlite', now=T, scanners_db=Path(d) / 's.sqlite')['rows'][0]
        self.assertEqual((r['best'], r['best_why']), (None, board.NO_PAIR))

    def test_ties_are_broken_by_the_widest_net_not_by_venue_order(self):
        """#67 item 3 (QA on #62): venues tied on funding went by venue order; the widest net pair must win."""
        qs = board.quotes(self.snap(0.0003, 0.0001 / 8))  # OKX 32.85%/yr (5 bp taker), Hyperliquid 10.95%/yr (4.5 bp)
        qs = {'bybit': dict(qs['hyperliquid']), **qs}      # Bybit (5.5 bp) ties Hyperliquid on funding and comes first
        best = board.best(qs)
        self.assertEqual((best['long'], best['short']), ('hyperliquid', 'okx'))  # 4.5 bp beats 5.5 bp on the long leg
        self.assertEqual(best['fees_bps'], 38.0)  # 2 x 2 x (4.5 + 5); the Bybit pair would be 2 x 2 x (5.5 + 5) = 42
        tight = dict(qs, bybit=dict(qs['bybit'], perp_spread_bps=0.0), hyperliquid=dict(qs['hyperliquid'], perp_spread_bps=4.0))
        self.assertEqual(board.best(tight)['long'], 'bybit')  # a tighter spread can outweigh the fee: the net decides
        self.assertEqual(sorted(board._ends({'a': 1.0, 'b': 1.0, 'c': 2.0, 'd': 2.0 + 1e-15})),
                         [('a', 'c'), ('a', 'd'), ('b', 'c'), ('b', 'd')])  # float noise counts as a tie
        self.assertEqual(board._ends({'a': 1.0, 'b': 1.0}), [('a', 'b'), ('b', 'a')])  # all tied: never a venue against itself
        # the price candidate pairs the same way: OKX and Bybit tie at the richest spot mid, Bybit (listed last, which
        # venue order would pick) quotes a wider spread, so shorting OKX nets more
        leg = lambda mid, spread: {'mid': mid, 'spread_bps': spread, 'perp_mid': None, 'perp_spread_bps': None, 'funding_ann': None}
        spot = {'alpaca': leg(99.0, 1.0), 'okx': leg(100.0, 1.0), 'bybit': leg(100.0, 6.0)}
        top = board.best(spot)
        self.assertEqual((top['kind'], top['long'], top['short'], top['spread_bps']), ('price', 'alpaca', 'okx', 2.0))

    def test_each_scenario_states_the_horizon_and_costs_of_its_own_net(self):
        """#234 part 4 (Astra's contract): ``horizon`` and ``cost_basis`` describe exactly that row's ``net_bps``; an instant
        spot gap is never labelled as a 7-day figure, and the fee and spread components add up to what came off."""
        qs = board.quotes(self.snap(0.0003, 0.0001 / 8))
        qs['alpaca'] = {'mid': 100_050.0, 'spread_bps': 3.0, 'perp_mid': None, 'perp_spread_bps': None, 'funding_ann': None}
        qs['okx'] = dict(qs['okx'], mid=100_000.0, spread_bps=1.0)  # OKX also quotes spot: two priced spot venues
        cands, why = board.scenarios_why(qs)
        self.assertIsNone(why)
        by_kind = {c['scenario_kind']: c for c in cands}
        self.assertEqual(set(by_kind), {'spot_gap', 'funding_carry'})
        spot, carry = by_kind['spot_gap'], by_kind['funding_carry']
        self.assertEqual((spot['kind'], carry['kind']), ('price', 'funding'))  # the displayed kind keeps its old values
        self.assertEqual((spot['horizon'], carry['horizon']), ('instant', f'{board.HOLD_DAYS}d'))
        self.assertEqual((spot['mode'], carry['mode']), ('shadow', 'shadow'))
        self.assertIn('now', spot['gross_basis'])
        self.assertIn(f'{board.HOLD_DAYS}/365', carry['gross_basis'])
        for c in cands:
            cb = c['cost_basis']
            with self.subTest(kind=c['kind']):
                # the legacy fields are unchanged and agree with the cost basis
                self.assertEqual((cb['fees_bps'], cb['spread_bps']), (c['fees_bps'], c['spread_bps']))
                self.assertAlmostEqual(cb['total_bps'], cb['fees_bps'] + cb['spread_bps'], places=2)
                self.assertAlmostEqual(cb['fees']['long'] + cb['fees']['short'], cb['fees_bps'], places=2)
                self.assertAlmostEqual(cb['spread']['long'] + cb['spread']['short'], cb['spread_bps'], places=2)
                self.assertAlmostEqual(c['net_bps'], c['gross_bps'] - cb['total_bps'], delta=0.011)
                self.assertEqual((cb['fills'], cb['fee_stress']), (4, board.FEE_STRESS))
        self.assertEqual(spot['cost_basis']['instrument'], 'spot')
        self.assertEqual(carry['cost_basis']['instrument'], 'perp')
        self.assertEqual((spot['long'], spot['short']), ('okx', 'alpaca'))  # Coinbase spot has no fee schedule: not priced
        self.assertAlmostEqual(spot['gross_bps'], 5.0, places=2)                # an instant 5 bp gap, not 7 days of anything
        self.assertEqual(spot['cost_basis']['spread'], {'long': 1.0, 'short': 3.0})
        self.assertEqual(carry['cost_basis']['fees'], {'long': 2 * 2 * board.taker_bps('hyperliquid', 'perp'),
                                                       'short': 2 * 2 * board.taker_bps('okx', 'perp')})
        self.assertEqual(carry['cost_basis']['spread'], {'long': 1.0, 'short': 1.0})  # each leg's full 1 bp spread
        self.assertEqual(board.best(qs), max(cands, key=lambda c: c['net_bps']))  # best is the widest scenario, unchanged
        self.assertEqual(board.scenarios_why({'okx': qs['okx']}), ([], board.NO_PAIR))
        # every kind UI_SPEC names maps explicitly: basis is its own scenario, with no horizon and the reason why
        self.assertEqual({k: v['scenario_kind'] for k, v in board.SCENARIOS.items()},
                         {'price': 'spot_gap', 'funding': 'funding_carry', 'basis': 'basis'})
        self.assertIsNone(board.SCENARIOS['basis']['horizon'])
        self.assertTrue(board.SCENARIOS['basis']['horizon_reason'])
        basis = board._candidate('basis', 'okx', 'hyperliquid', 3.0, 'perp', {'okx': 1.0, 'hyperliquid': 1.0})
        self.assertEqual((basis['kind'], basis['scenario_kind'], basis['horizon'], basis['mode']), ('basis', 'basis', None, 'shadow'))
        self.assertIn('horizon_reason', basis)
        self.assertNotIn('horizon_reason', spot)

    def test_spreads_come_off_the_net_and_a_leg_without_a_spread_is_not_priced(self):
        """#62 QA finding 3: half the quoted spread on each of the four fills, unstressed, next to the stressed fees."""
        qs = board.quotes(self.snap(0.0003, 0.0001 / 8))
        tight = board.best(qs)
        wide = dict(qs, okx=dict(qs['okx'], perp_spread_bps=11.0))
        loose = board.best(wide)
        self.assertEqual((tight['spread_bps'], loose['spread_bps']), (2.0, 12.0))
        self.assertAlmostEqual(tight['net_bps'] - loose['net_bps'], 10.0, places=2)
        self.assertEqual(loose['net_bps'], round(loose['gross_bps'] - loose['fees_bps'] - loose['spread_bps'], 2))
        self.assertIn('half the quoted spread', tight['why'])
        unknown = dict(qs, okx=dict(qs['okx'], perp_spread_bps=None))
        self.assertEqual(board.best_why(unknown), (None, board.NO_PAIR))

    def test_a_leg_without_a_fee_schedule_is_never_priced(self):
        qs = board.quotes(self.snap(0.0003, 0.0001 / 8))
        qs['kraken'] = dict(qs['okx'], funding_ann=5.0)  # an absurd rate on a leg whose fee is known (kraken perp 5 bp)
        # Coinbase: tiered, no schedule recorded here. It gets a quoted spread on both legs, so only the missing fee
        # schedule (not a missing spread) can keep it out
        qs['coinbase'] = dict(qs['coinbase'], funding_ann=9.0, mid=1.0, perp_spread_bps=1.0)
        self.assertIsNotNone(qs['coinbase']['spread_bps'])
        best = board.best(qs)
        self.assertNotIn('coinbase', (best['long'], best['short']))
        self.assertEqual(best['short'], 'kraken')


# ------------------------------------------------------------------ marketdata.health (System)


class Health(unittest.TestCase):
    def setUp(self):
        md.reset_backoff()

    def tearDown(self):
        md.reset_backoff()

    def test_region_blocks_failed_reads_and_headroom(self):
        def urlopen(req, timeout=None):
            url = req.full_url
            if 'binance' in url:
                raise urllib.error.HTTPError(url, 451, 'unavailable for legal reasons', {}, None)
            if 'bybit' in url:
                raise urllib.error.HTTPError(url, 403, 'forbidden', {}, None)
            raise TimeoutError('timed out')
        with patch('urllib.request.urlopen', urlopen):
            for url in ('https://api.binance.com/api/v3/ticker/bookTicker', 'https://api.bybit.com/v5/market/tickers',
                        'https://www.okx.com/api/v5/market/ticker', 'https://www.okx.com/api/v5/market/ticker'):
                with self.assertRaises(md.SourceError):
                    md.http_json(url)
        snaps = {'BTC': {'rows': [{'venue': 'coinbase', 'ts': md.iso(T), 'mid': 1.0, 'error': None},
                                  {'venue': 'alpaca', 'ts': None, 'mid': None, 'error': 'SourceError: alpaca down'}]}}
        rows = {r['venue']: r for r in health.rows(snaps)}
        self.assertEqual(list(rows), list(md.VENUES))
        for r in rows.values():
            self.assertLessEqual({'venue', 'last_quote_at', 'rate_headroom', 'errors_1h'}, set(r))
        self.assertEqual((rows['binance']['errors_1h'], rows['bybit']['errors_1h'], rows['okx']['errors_1h']), (1, 1, 2))
        self.assertIn('451', rows['binance']['blocked'])
        self.assertIn('403', rows['bybit']['blocked'])
        self.assertIsNone(rows['okx']['blocked'])  # a timeout is an error, not a region block
        self.assertEqual(rows['okx']['error'], 'TimeoutError')
        self.assertEqual((rows['okx']['requests_1m'], rows['okx']['rate_headroom']), (2, round(1 - 2 / 600, 3)))
        self.assertEqual(rows['coinbase']['last_quote_at'], md.iso(T))
        self.assertIsNone(rows['binance']['last_quote_at'])  # never answered: null
        # Alpaca and Kalshi go through their own clients: not counted here, so null rather than zero
        self.assertEqual((rows['alpaca']['rate_headroom'], rows['alpaca']['errors_1h'], rows['alpaca']['error']), (None, None, 'SourceError: alpaca down'))
        self.assertEqual((rows['kalshi']['rate_headroom'], rows['kalshi']['last_quote_at']), (None, None))
        # a region-blocked host is skipped during its backoff: no request, still reported blocked
        with patch('urllib.request.urlopen', side_effect=AssertionError('no request during backoff')):
            with self.assertRaises(md.SourceError):
                md.http_json('https://api.binance.com/api/v3/ticker/bookTicker')
        self.assertIn('451', {r['venue']: r for r in health.rows()}['binance']['blocked'])

    def test_a_success_clears_the_current_error_and_counts_expire(self):
        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, *a):
                return b'{}'
        with patch('urllib.request.urlopen', side_effect=[TimeoutError('t'), R()]):
            with self.assertRaises(md.SourceError):
                md.http_json('https://api.kraken.com/0/public/Depth')
            md.http_json('https://api.kraken.com/0/public/Depth')
        k = {r['venue']: r for r in health.rows()}['kraken']
        self.assertEqual((k['errors_1h'], k['error']), (1, None))
        self.assertIsNotNone(k['last_quote_at'])
        later = {r['venue']: r for r in health.rows(now=time.time() + 7200)}['kraken']
        self.assertEqual((later['errors_1h'], later['requests_1m'], later['rate_headroom']), (0, 0, 1.0))


if __name__ == '__main__':
    unittest.main()
