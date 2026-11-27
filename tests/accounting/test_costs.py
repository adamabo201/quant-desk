"""The cost ledger (``lab/accounting/costs.py``): per-fill fee, impact and shortfall, per-strategy cost against the backtest's.

Synthetic ledgers and fill records in a temp dir only; no production ledger or outcome is read."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lab.accounting import costs, ledger
from lab.marketdata import fills as fq

NOW = datetime(2026, 10, 25, tzinfo=timezone.utc)
INSERT = 'INSERT INTO fills(id, venue, symbol, side, qty, price, fee, at, order_id, tag, account) VALUES(?,?,?,?,?,?,?,?,?,?,?)'


class Desk:
    def __init__(self, d: Path):
        self.dir = d
        self.ledger = d / 'ledger.sqlite'
        self.record = d / 'fill_quality.sqlite'
        con = sqlite3.connect(self.ledger)
        ledger._ensure(con)
        con.commit()
        self.con = con
        self.rec = fq.connect(self.record)
        (d / 'exp').mkdir()
        self.exps = d / 'exp'
        self.hurdle = d / 'hurdle.json'
        self.hurdle.write_text(json.dumps({'experiments': {}}))

    def fill(self, fid, venue, symbol, side, qty, price, fee, at, tag='strategy', owners=(), ref=None, effect=None,
             reported=None, mid=None, mid_source='quote', fee_model=None):
        account = {'alpaca': ledger.STRATEGY, 'kalshi': ledger.KALSHI_DEMO, 'bybit': ledger.BYBIT_DEMO}[venue]
        self.con.execute(INSERT, (fid, venue, symbol, side, qty, price, fee, at, f'o-{fid}', tag, account))
        self.con.execute('INSERT INTO fill_meta(fill_id, venue, effect, attribution_status, split_ref_price) VALUES(?,?,?,?,?)',
                         (fid, venue, effect, 'split' if owners else 'unattributed', ref))
        for name, frac in owners:
            self.con.execute('INSERT INTO fill_alloc(fill_id, strategy, frac, qty, status) VALUES(?,?,?,?,?)',
                             (fid, name, frac, qty * frac, 'split'))
        if reported is not None:
            self.con.execute("INSERT INTO fill_fees(fill_id, account, fee_estimated, fee_reported, fee_basis, updated_at) "
                             "VALUES(?,?,?,?,'reported',?)", (fid, account, fee, reported, at))
        if mid is not None or fee_model is not None:
            sign = 1 if side == 'buy' else -1
            slip = sign * (price - mid) if mid is not None else None
            self.rec.execute('INSERT INTO fills(venue, env, symbol, side, price, qty, ts, fill_id, mid, mid_source, mid_ts, '
                             'slippage, slippage_bp, recorded_at, fee_model) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                             (venue, 'paper', symbol, side, price, qty, at, fid, mid, mid_source, at, slip,
                              slip / mid * 1e4 if slip is not None else None, at, fee_model))
        self.con.commit()
        self.rec.commit()

    def exp(self, name, strategy, base, stress):
        (self.exps / f'{name}.toml').write_text(f'strategy = "{strategy}"\ncost_bps = {base}\nstress_cost_bps = {stress}\n')

    def build(self, **kw):
        return costs.build(self.ledger, self.record, self.dir, experiments=self.exps, hurdle_path=self.hurdle, now=NOW, **kw)


class CostLedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.desk = Desk(Path(self.tmp.name))

    def tearDown(self):
        self.desk.con.close()
        self.desk.rec.close()
        self.tmp.cleanup()

    def row(self, report, name):
        return next(r for r in report['strategies'] if r['strategy'] == name)

    def test_equity_fill_costs_against_mid_and_decision(self):
        d = self.desk
        d.exp('etf-sma-trend', 'sma_trend', 3, 8)
        # buy 100 @ 100.05, mid 100.00, decided at 99.00: impact 5 bp, shortfall 106 bp (the overnight move included)
        d.fill('a1', 'alpaca', 'SPY', 'buy', 100, 100.05, 0.0, '2026-10-01T13:30:00Z', owners=[('etf-sma-trend', 1.0)],
               ref=99.0, mid=100.0)
        c, = costs.fill_costs(d.ledger, d.record)[0]
        self.assertAlmostEqual(c['impact'], 5.0)
        self.assertAlmostEqual(c['shortfall'], 105.0)
        self.assertAlmostEqual(c['delay'], 100.0)
        r = self.row(d.build(), 'etf-sma-trend')
        self.assertAlmostEqual(r['impact_bp'], 5.0, places=1)
        # next_open backtest: comparable cost is fee + impact, not the overnight move
        self.assertAlmostEqual(r['cost_bp'], 5.0, places=1)
        self.assertEqual(r['assumed_bp'], 8.0)
        self.assertEqual(r['verdict'], 'too_few_fills')

    def test_sell_slippage_sign(self):
        d = self.desk
        d.fill('s1', 'alpaca', 'TLT', 'sell', 10, 99.9, 0.0, '2026-10-01T13:30:00Z', owners=[('x', 1.0)], ref=100.0, mid=100.0)
        c, = costs.fill_costs(d.ledger, d.record)[0]
        self.assertAlmostEqual(c['impact'], 1.0)      # sold 0.1 below the mid on 10 shares: a $1 cost
        self.assertAlmostEqual(c['shortfall'], 1.0)

    def test_a_bybit_fee_the_venue_did_not_report_is_omitted_not_reported(self):
        # #3547: the ledger stores an unreported Bybit fee as NULL; a cost row must not call that a reported zero
        d = self.desk
        d.fill('b1', 'bybit', 'BTC/USDT', 'buy', 0.01, 100_000.0, None, '2026-10-01T00:10:00Z')
        d.fill('b2', 'bybit', 'BTC/USDT', 'sell', 0.01, 100_000.0, 1.0, '2026-10-01T00:20:00Z')
        rows = costs.fill_costs(d.ledger, d.record)[0]
        self.assertEqual([(c['id'], c['fee'], c['fee_basis']) for c in rows], [('b1', 0.0, 'omitted'), ('b2', 1.0, 'reported')])

    def test_crypto_on_alpaca_has_its_shortfall(self):
        # #321 closed as superseded: Alpaca crypto (BTC/USD or BTCUSD) and the basket get decision-price slippage
        d = self.desk
        d.exp('crypto-trend', 'crypto_trend', 30, 40)
        for i in range(6):
            d.fill(f'c{i}', 'alpaca', 'BTC/USD' if i % 2 else 'BTCUSD', 'buy', 0.01, 50100.0, 1.2525,
                   f'2026-10-0{i + 1}T00:10:00Z', owners=[('crypto-trend', 1.0)], ref=50050.0, mid=50000.0)
        rows = costs.fill_costs(d.ledger, d.record)[0]
        self.assertEqual({c['shortfall_status'] for c in rows}, {'computed'})
        r = self.row(d.build(), 'crypto-trend')
        self.assertAlmostEqual(r['fee_bp'], 25.0, places=1)
        self.assertAlmostEqual(r['impact_bp'], 20.0, places=1)
        self.assertAlmostEqual(r['shortfall_bp'], 10.0, places=0)
        self.assertAlmostEqual(r['cost_bp'], 45.0, places=1)
        self.assertEqual(r['verdict'], 'above_assumed')

    def test_basket_and_unattributed_bybit_fill_have_their_shortfall(self):
        d = self.desk
        d.fill('k1', 'alpaca', 'ETHUSD', 'buy', 1, 2010.0, 5.0, '2026-10-01T00:10:00Z',
               owners=[('crypto-trend-basket', 1.0)], ref=2000.0)
        d.fill('y1', 'bybit', 'BTC/USDT', 'buy', 0.01, 50100.0, 0.5, '2026-10-01T00:10:00Z', ref=50000.0)
        rows = costs.fill_costs(d.ledger, d.record)[0]
        self.assertEqual([c['shortfall_status'] for c in rows], ['computed', 'computed'])
        self.assertAlmostEqual(rows[0]['shortfall'], 10.0)
        self.assertAlmostEqual(rows[1]['shortfall'], 1.0)

    def test_bybit_fill_joins_its_record_by_the_broker_id(self):
        d = self.desk
        d.fill('bybit:demo/77', 'bybit', 'BTC/USDT', 'buy', 0.01, 50050.0, 0.5005, '2026-10-01T00:10:00Z', mid=50000.0)
        # the record is keyed by the raw id, as ledger.observe writes it
        d.rec.execute("UPDATE fills SET fill_id='77' WHERE fill_id='bybit:demo/77'")
        d.rec.commit()
        c, = costs.fill_costs(d.ledger, d.record)[0]
        self.assertAlmostEqual(c['impact'], 0.5)
        self.assertAlmostEqual(d.build()['venues']['bybit crypto']['impact_bp'], 10.0, places=1)

    def test_fee_only_basis_gives_no_within_verdict(self):
        d = self.desk
        d.exp('etf-sma-trend', 'sma_trend', 3, 8)
        for i in range(6):
            d.fill(f'e{i}', 'alpaca', 'SPY', 'buy', 1, 100.0, 0.0, f'2026-10-0{i + 1}T13:30:00Z', owners=[('etf-sma-trend', 1.0)])
        r = self.row(d.build(), 'etf-sma-trend')
        self.assertTrue(r['basis'].startswith('fee only'))
        self.assertIsNone(r['verdict'])

    def test_edge_gone_at_real_cost(self):
        d = self.desk
        d.exp('crypto-trend', 'crypto_trend', 30, 40)
        d.hurdle.write_text(json.dumps({'experiments': {'crypto-trend': {'holdout_excess_cash': 0.02}}}))
        (d.dir / 'valuations.jsonl').write_text(json.dumps({'id': 'r1:crypto-trend', 'sleeve': 'crypto-trend', 'capital': 1000.0}) + '\n')
        for i in range(6):  # $3000 traded in 24 days on $1000: turnover ~45x a year
            d.fill(f'c{i}', 'alpaca', 'ETH/USD', 'buy', 0.25, 2010.0, 1.25625, f'2026-10-0{i + 1}T00:10:00Z',
                   owners=[('crypto-trend', 1.0)], mid=2000.0)
        r = self.row(d.build(), 'crypto-trend')
        self.assertGreater(r['turnover'], 40)
        self.assertEqual(r['verdict'], 'edge_gone')
        self.assertLess(r['edge']['real'], 0)
        self.assertEqual(r['edge']['assumed'], 0.02)

    def test_reported_fee_replaces_estimate(self):
        d = self.desk
        d.fill('f1', 'alpaca', 'SOL/USD', 'buy', 1, 100.0, 0.25, '2026-10-01T00:10:00Z', owners=[('a', 1.0)], reported=0.40)
        c, = costs.fill_costs(d.ledger, d.record)[0]
        self.assertEqual((c['fee'], c['fee_basis']), (0.40, 'reported'))

    def test_unattributed_remainder_and_probe(self):
        d = self.desk
        d.fill('u1', 'alpaca', 'SPY', 'buy', 10, 100.0, 0.0, '2026-10-01T13:30:00Z', owners=[('a', 0.6)])
        d.fill('p1', 'alpaca', 'SPY', 'buy', 1, 100.0, 0.0, '2026-10-01T13:31:00Z', tag='probe')
        names = {r['strategy']: r['notional_usd'] for r in d.build()['strategies']}
        self.assertEqual(names, {'a': 600.0, 'unattributed': 400.0, 'probe': 100.0})

    def test_stale_mid_gives_no_impact(self):
        d = self.desk
        d.fill('m1', 'alpaca', 'SPY', 'buy', 10, 100.0, 0.0, '2026-10-01T13:30:00Z', owners=[('a', 1.0)], mid=99.0,
               mid_source='unavailable')
        c, = costs.fill_costs(d.ledger, d.record)[0]
        self.assertIsNone(c['impact'])

    def test_kalshi_no_side_decision_in_yes_terms(self):
        d = self.desk
        # bought NO at 0.40 (a YES sale at 0.60); the signal priced NO at 0.38: 2c per contract worse
        d.fill('k1', 'kalshi', 'KXBTC-X', 'sell', 10, 0.60, 0.17, '2026-10-01T12:00:00Z', tag='crypto_fair',
               owners=[('crypto_fair', 1.0)], ref=0.38, effect='open', fee_model=0.15)
        c, = costs.fill_costs(d.ledger, d.record)[0]
        self.assertAlmostEqual(c['shortfall'], 0.2)
        # a YES entry is not converted
        d.fill('k2', 'kalshi', 'KXBTC-Y', 'buy', 10, 0.41, 0.17, '2026-10-01T12:01:00Z', tag='crypto_fair',
               owners=[('crypto_fair', 1.0)], ref=0.40, effect='open', fee_model=0.17)
        rows = costs.fill_costs(d.ledger, d.record)[0]
        self.assertAlmostEqual(rows[1]['shortfall'], 0.1)
        r = self.row(d.build(), 'crypto_fair')
        self.assertEqual(r['basis'], 'fee + slippage vs the decision price')
        # extra per contract over the scorecard: fees 0.34 - modelled 0.32 + slippage 0.30, over 20 contracts
        self.assertAlmostEqual(r['extra_per_contract'], 0.016)

    def test_attach_kalshi_edge(self):
        report = {'strategies': [{'strategy': 'crypto_fair', 'venues': ['kalshi'], 'verdict': 'above_assumed',
                                  'extra_per_contract': 0.03, 'cost_bp': 500.0, 'fills': 20}]}
        a, b = costs.attach([{'id': 'crypto_fair', 'forward': {'mean': 0.02}}, {'id': 'other'}], report)
        self.assertEqual(a['cost']['verdict'], 'edge_gone')
        self.assertAlmostEqual(a['cost']['edge']['real'], -0.01)
        self.assertNotIn('cost', b)

    def test_missing_ledger(self):
        report = costs.build(Path(self.tmp.name) / 'none.sqlite', Path(self.tmp.name) / 'none2.sqlite', now=NOW)
        self.assertEqual((report['fills'], report['strategies'], report['sources']['ledger']), (0, [], 'missing'))

    def test_judge(self):
        self.assertEqual(costs.judge(10, 8, 3, 0.05, 2)[0], 'too_few_fills')
        self.assertEqual(costs.judge(10, 8, 10, -0.01, 2)[0], 'no_edge')
        self.assertEqual(costs.judge(10, 8, 10, 0.05, 2)[0], 'above_assumed')
        self.assertEqual(costs.judge(6, 8, 10, 0.05, 2)[0], 'within')
        verdict, edge = costs.judge(60, 40, 10, 0.05, 30)
        self.assertEqual((verdict, edge['real']), ('edge_gone', -0.01))


if __name__ == '__main__':
    unittest.main()
