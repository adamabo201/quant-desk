"""The Hyperliquid carry shadow (perp-funding-carry-hl1, #982): the keyless recorder, its shadow P&L and the one look.

Fixtures only: the container cannot reach api.hyperliquid.xyz, so every /info call goes to ``FakeInfo``, which serves
recorded-shape responses (spotMetaAndAssetCtxs, fundingHistory in pages of 500, candleSnapshot, l2Book)."""
import fnmatch
import json
import math
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.scanners import hl_carry
from lab.research.studies import funding_carry as fc
from lab.research.studies import hl_carry_shadow as study
from lab.research.studies import xvenue_common as xc

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py

HOUR, DAY = hl_carry.HOUR, hl_carry.DAY
PAIRS = {'BTC': '@142', 'ETH': '@151', 'SOL': '@156'}
PRICE = {'BTC': 100_000.0, 'ETH': 4_000.0, 'SOL': 200.0}


def ms(day: str) -> int:
    return hl_carry._ms(day)


class FakeInfo:
    """Serves /info bodies from synthetic hourly funding (``rate`` per hour), flat daily candles and fixed books."""

    def __init__(self, first='2026-09-20', until='2026-10-20T05:30', rate=1.25e-5, spread_bp=None, fail=()):
        self.t0 = ms(first)
        self.until = int(datetime.fromisoformat(until).replace(tzinfo=timezone.utc).timestamp() * 1000)
        self.rate = rate if callable(rate) else (lambda coin, t: rate)
        self.spread_bp = spread_bp or {'BTC': 0.2, 'ETH': 0.4, 'SOL': 1.0}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, body):
        self.calls.append(body)
        kind = body['type']
        if kind in self.fail or (kind, body.get('coin')) in self.fail:
            raise OSError(f'refused {kind}')
        if kind == 'spotMetaAndAssetCtxs':
            tokens = [{'index': 0, 'name': 'USDC'}, {'index': 1, 'name': 'UBTC'}, {'index': 2, 'name': 'UETH'},
                      {'index': 3, 'name': 'USOL'}, {'index': 4, 'name': 'USDT0'}]
            universe = [{'name': PAIRS['BTC'], 'tokens': [1, 0], 'index': 0},
                        {'name': PAIRS['ETH'], 'tokens': [2, 0], 'index': 1},
                        {'name': PAIRS['SOL'], 'tokens': [3, 0], 'index': 2},
                        {'name': '@999', 'tokens': [1, 4], 'index': 3},   # UBTC/USDT0: not the USDC pair
                        {'name': '@998', 'tokens': [1, 0], 'index': 4}]   # a thinner UBTC/USDC pair
            ctxs = [{'dayNtlVlm': '48000000'}, {'dayNtlVlm': '12000000'}, {'dayNtlVlm': '3800000'},
                    {'dayNtlVlm': '90000000'}, {'dayNtlVlm': '1000'}]
            return [{'tokens': tokens, 'universe': universe}, ctxs]
        if kind == 'fundingHistory':
            coin, lo = body['coin'], max(body['startTime'], self.t0)
            hi = min(body['endTime'], self.until)
            first = -(-lo // HOUR) * HOUR
            out = []
            for t in range(first, hi + 1, HOUR):
                out.append({'coin': coin, 'time': t + 48, 'fundingRate': repr(self.rate(coin, t)), 'premium': '0.0'})
                if len(out) == 500:
                    break
            return out
        if kind == 'candleSnapshot':
            req = body['req']
            coin = next((c for c, p in PAIRS.items() if p == req['coin']), req['coin'])
            lo = -(-max(req['startTime'], self.t0) // DAY) * DAY
            hi = min(req['endTime'], self.until)
            return [{'t': t, 'T': t + DAY - 1, 's': req['coin'], 'i': '1d', 'o': str(PRICE[coin]),
                     'c': str(PRICE[coin]), 'h': str(PRICE[coin]), 'l': str(PRICE[coin]), 'v': '1', 'n': 1}
                    for t in range(lo, hi + 1, DAY)]
        if kind == 'l2Book':
            coin = next((c for c, p in PAIRS.items() if p == body['coin']), body['coin'])
            mid, half = PRICE[coin], PRICE[coin] * self.spread_bp[coin] / 2e4
            bids = [{'px': str(mid - half - i * mid * 1e-5), 'sz': '1000', 'n': 1} for i in range(5)]
            asks = [{'px': str(mid + half + i * mid * 1e-5), 'sz': '1000', 'n': 1} for i in range(5)]
            return {'coin': body['coin'], 'time': self.until, 'levels': [bids, asks]}
        raise AssertionError(body)


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def run_at(self, when, fake=None):
        fake = fake or FakeInfo(until=when)
        now = datetime.fromisoformat(when).replace(tzinfo=timezone.utc)
        return hl_carry.refresh(self.dir, call=fake, now=now), fake

    def rows(self, name):
        return hl_carry.read(self.dir / hl_carry.DIR / name)


class Recorder(Temp):
    def test_first_run_records_from_the_signal_warmup_and_a_second_run_only_what_is_new(self):
        out, _ = self.run_at('2026-10-20T05:30')
        funding = self.rows(hl_carry.FUNDING_FILE)
        first = min(r['time'] for r in funding)
        self.assertEqual(first, ms('2026-09-30') + 48)  # 15 days before the window opens on 2026-10-15
        hours = (ms('2026-10-20') + 5 * HOUR - ms('2026-09-30')) // HOUR + 1
        self.assertEqual(len(funding), 3 * hours)       # paged past the 500-print limit, each print once
        self.assertEqual(out['added']['funding'], 3 * hours)
        daily = self.rows(hl_carry.DAILY_FILE)
        self.assertEqual({r['spot_pair'] for r in daily if r['coin'] == 'BTC'}, {'@142'})  # USDC pair, most volume
        self.assertEqual(len(daily), 3 * 21)            # 2026-09-30 .. 2026-10-20, today's open included
        books = self.rows(hl_carry.BOOKS_FILE)
        self.assertEqual([b['coin'] for b in books], ['BTC', 'ETH', 'SOL'])
        self.assertAlmostEqual(books[0]['spot']['spread_bp'], 0.2, places=3)
        self.assertIsNotNone(books[2]['spot']['sweep_bp'])
        self.assertEqual(out['errors'], {})
        again, _ = self.run_at('2026-10-20T06:30')
        self.assertEqual(again['added'], {'funding': 3, 'daily': 0, 'books': 3})
        self.assertEqual(len(self.rows(hl_carry.FUNDING_FILE)), 3 * (hours + 1))

    def test_a_cut_line_is_skipped_and_the_next_run_carries_on(self):
        self.run_at('2026-10-16T01:30')
        path = self.dir / hl_carry.DIR / hl_carry.FUNDING_FILE
        with path.open('a') as f:
            f.write('{"coin": "BTC", "ti')  # a crash mid-write
        out, _ = self.run_at('2026-10-16T02:30')
        self.assertEqual(out['added']['funding'], 3)

    def test_one_coin_failing_records_the_others_and_names_it(self):
        out, _ = self.run_at('2026-10-16T01:30', FakeInfo(until='2026-10-16T01:30', fail={('l2Book', '@156')}))
        self.assertEqual([b['coin'] for b in self.rows(hl_carry.BOOKS_FILE)], ['BTC', 'ETH'])
        self.assertIn('SOL book', out['errors'])

    def test_a_venue_that_answers_nothing_is_the_jobs_failure(self):
        fake = FakeInfo(fail={'spotMetaAndAssetCtxs', 'fundingHistory', 'candleSnapshot', 'l2Book'})
        with self.assertRaises(RuntimeError):
            self.run_at('2026-10-16T01:30', fake)

    def test_only_public_info_calls_on_mainnet_and_no_money_path(self):
        _, fake = self.run_at('2026-10-16T01:30')
        self.assertEqual({b['type'] for b in fake.calls},
                         {'spotMetaAndAssetCtxs', 'fundingHistory', 'candleSnapshot', 'l2Book'})
        self.assertEqual(hl_carry.INFO, 'https://api.hyperliquid.xyz/info')
        src = Path(hl_carry.__file__).read_text()
        for word in ('/exchange', 'private_key', 'signature', 'nonce', 'os.environ['):  # no signed action, no secret
            self.assertNotIn(word, src)
        from ops import review_gates
        paths = [p for p in review_gates.MONEY_PATHS if isinstance(p, str)]
        for f in ('lab/scanners/hl_carry.py', 'lab/research/studies/hl_carry_shadow.py'):
            self.assertFalse(any(fnmatch.fnmatch(f, p) for p in paths), f)


class Shadow(Temp):
    def test_prints_belong_to_the_hour_they_close(self):
        rows = [{'coin': 'BTC', 'time': ms('2026-10-16') + 48, 'rate': 1.0},       # 00:00:00.048: day 10-15
                {'coin': 'BTC', 'time': ms('2026-10-16') + HOUR + 48, 'rate': 2.0}]  # 01:00: day 10-16
        self.assertEqual(hl_carry.daily_funding(rows), {'2026-10-15': 1.0, '2026-10-16': 2.0})

    def test_half_spreads_use_the_last_snapshot_at_or_before_the_decision_within_a_day(self):
        books = [{'at': ms('2026-10-15') - HOUR, 'coin': 'BTC', 'spot': {'spread_bp': 0.4}, 'perp': {'spread_bp': 0.1}},
                 {'at': ms('2026-10-15') + HOUR, 'coin': 'BTC', 'spot': {'spread_bp': 9.0}, 'perp': {'spread_bp': 9.0}}]
        days = ['2026-10-14', '2026-10-15', '2026-10-16', '2026-10-18']
        self.assertEqual(hl_carry.half_spreads(books, 'BTC', 'spot', days, 0.5), [0.5, 0.2, 4.5, 0.5])

    def test_steady_positive_funding_earns_the_carry_net_of_costs_in_each_arm(self):
        self.run_at('2026-10-25T05:30')
        self.run_at('2026-10-25T06:30')
        sh = hl_carry.shadow(self.dir)
        self.assertEqual(sh['window'], ['2026-10-15', '2027-06-22'])
        self.assertEqual(sh['look_on_or_after'], '2027-06-23')
        uni, pm = sh['arms']['unified-1.5x'], sh['arms']['pm-btc-1.1x']
        self.assertEqual((uni['from'], pm['from']), ('2026-10-15', '2026-10-15'))
        self.assertEqual(uni['in_market'], ['BTC', 'ETH', 'SOL'])
        self.assertEqual(pm['in_market'], ['BTC'])
        day = 24 * 1.25e-5
        # day 1 pays entry costs on both legs, on notional = capital / k. The recorder's first snapshot came after
        # the decision, so the half-spread is the pre-registered fallback: 2 x (7 + 0.5 + 4.5 + 0.5) bp for BTC
        r = hl_carry.replay(self.rows(hl_carry.FUNDING_FILE), self.rows(hl_carry.DAILY_FILE),
                            self.rows(hl_carry.BOOKS_FILE), '2026-10-15', '2027-06-22', ['pm-btc-1.1x'])
        ret = r['pm-btc-1.1x']['returns']
        cost = 2 * (7.0 + 0.5 + 4.5 + 0.5) / 1e4
        self.assertAlmostEqual(ret.iloc[0], (day - cost) / 1.1, places=12)
        self.assertAlmostEqual(ret.iloc[1], day / 1.1 / (1 + ret.iloc[0]), places=12)  # same coins, smaller capital
        self.assertGreater(pm['ann_return'], uni['ann_return'])  # less capital per unit of carry

    def test_negative_funding_keeps_the_arm_flat(self):
        self.run_at('2026-10-25T05:30', FakeInfo(until='2026-10-25T05:30', rate=-1e-5))
        sh = hl_carry.shadow(self.dir)
        self.assertEqual(sh['arms']['unified-1.5x']['net_return'], 0.0)
        self.assertEqual(sh['arms']['unified-1.5x']['in_market'], [])


class SimulateSleeveCosts(unittest.TestCase):
    """perp-funding-carry's simulate_sleeve takes per-day costs now; a number must give the old result exactly."""

    def setUp(self):
        self.days = pd.date_range('2024-01-01', periods=60, freq='D')
        rng = np.random.default_rng(3)
        self.f = pd.Series(rng.normal(3e-4, 4e-4, 60), index=self.days)
        px = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.05, 61))), index=pd.date_range('2024-01-01', periods=61))
        self.spot, self.perp = px, px * 1.0005
        self.rule = {'rule': 'filter', 'lookback_days': 14, 'enter_apr': 0.0, 'reverse': False}

    def test_a_number_and_a_constant_array_agree_bit_for_bit(self):
        a = fc.simulate_sleeve(self.f, self.spot, self.perp, self.rule, 0.0015, 0.001, 0.1, self.days[0])
        b = fc.simulate_sleeve(self.f, self.spot, self.perp, self.rule, [0.0015] * 60, np.full(60, 0.001), 0.1, self.days[0])
        pd.testing.assert_frame_equal(a, b, check_exact=True)

    def test_a_dearer_day_charges_only_the_fills_on_that_day(self):
        base = fc.simulate_sleeve(self.f, self.spot, self.perp, self.rule, 0.0015, 0.001, 0.1, self.days[0])
        fills = base.index[base['cost'] > 0]
        quiet = next(d for d in base.index if d not in fills)
        costs = pd.Series(0.0015, index=self.days)
        costs[quiet] = 0.05
        alt = fc.simulate_sleeve(self.f, self.spot, self.perp, self.rule, costs.to_numpy(), 0.001, 0.1, self.days[0])
        pd.testing.assert_series_equal(alt['cost'], base['cost'])
        costs[fills[0]] = 0.05
        alt = fc.simulate_sleeve(self.f, self.spot, self.perp, self.rule, costs.to_numpy(), 0.001, 0.1, self.days[0])
        self.assertGreater(alt.loc[fills[0], 'cost'], base.loc[fills[0], 'cost'])


class Look(Temp):
    def setUp(self):
        super().setUp()
        self.out = self.dir / 'hl_carry_shadow.json'
        self.trials = self.dir / 'trials.jsonl'
        for p in (patch.object(study, 'OUT', self.out), patch.object(xc, 'TRIALS', self.trials),
                  patch.object(xc, 'cash_rate', lambda a, b: 0.04)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_look_before_the_pinned_end_is_refused_without_force(self):
        with self.assertRaises(SystemExit) as e:
            study.look_main(None, False, call=FakeInfo(), today=date(2027, 6, 22))
        self.assertIn('2027-06-23', str(e.exception))
        self.assertFalse(self.out.exists())
        self.assertFalse(self.trials.exists())

    def test_an_early_forced_look_is_recorded_and_fails(self):
        rate = lambda coin, t: 1.25e-5 * (1 + 0.5 * math.sin(t / HOUR / 37.0))  # noqa: E731
        fake = FakeInfo(until='2026-12-20T05:30', rate=rate)
        res = study.look_main(None, True, call=fake, today=date(2026, 12, 20))
        self.assertEqual(res['verdict'], 'no edge')
        self.assertTrue(res['contaminated'])
        self.assertTrue(res['holdout']['selected']['early_look'])
        for arm in ('unified-1.5x', 'pm-btc-1.1x'):
            self.assertTrue(any('early look' in m for m in res['holdout']['selected']['arms'][arm]['reasons']))
        rows = [json.loads(x) for x in self.trials.read_text().splitlines()]
        self.assertEqual([r['config'] for r in rows], [{'arm': 'unified-1.5x'}, {'arm': 'pm-btc-1.1x'}])
        self.assertEqual({r['experiment'] for r in rows}, {'perp-funding-carry-hl1'})
        with self.assertRaises(SystemExit):  # the one look
            study.look_main(None, False, call=fake, today=date(2027, 7, 1))

    def test_recorded_prints_that_disagree_with_the_public_ones_are_listed(self):
        rec = [{'coin': 'BTC', 'time': 5, 'rate': 1e-5}, {'coin': 'BTC', 'time': 6, 'rate': 1e-5}]
        pub = [{'coin': 'BTC', 'time': 5, 'rate': 1e-5}, {'coin': 'BTC', 'time': 6, 'rate': 2e-5}]
        self.assertEqual([m['time'] for m in study.mismatches(rec, pub)], [6])


class SchedulerJob(Temp):
    """terminal/scheduler.py ``hl_carry_job``: hourly, on its own thread, after the veto job, publishing refresh."""

    def setUp(self):
        super().setUp()
        for p in (patch.object(scheduler, '_HL_CARRY', scheduler.Background('hl_carry')),
                  patch.dict(scheduler.JOBS['hl_carry'], value=None, at=None, error=None, ok_at=None, running=None, runs=0),
                  patch.object(scheduler, 'log_failure')):
            p.start()
            self.addCleanup(p.stop)

    def test_registered_hourly_after_the_veto_job(self):
        order = list(scheduler.JOB_FNS)
        self.assertEqual((scheduler.CADENCE['hl_carry'], scheduler.JOB_FNS['hl_carry']), (3600, scheduler.hl_carry_job))
        self.assertEqual(order.index('hl_carry'), order.index('vetoes') + 1)
        self.assertLess(order.index('hl_carry'), order.index('notifications'))
        self.assertNotIn('hl_carry', scheduler.WARM_JOBS)  # a fresh read after every start

    def test_a_run_records_under_the_live_dir_and_publishes_its_summary(self):
        fake = FakeInfo(until='2026-10-16T01:30')
        real = hl_carry.refresh
        with patch.dict('os.environ', {'LAB_LIVE_DIR': str(self.dir)}), \
                patch.object(hl_carry, 'refresh', lambda: real(call=fake, now=datetime(2026, 10, 16, 1, 30, tzinfo=timezone.utc))):
            scheduler.run_job('hl_carry', scheduler.hl_carry_job)
            scheduler._HL_CARRY.thread.join(5)
        job = scheduler.JOBS['hl_carry']
        self.assertIsNone(job['error'])
        self.assertEqual(job['value']['experiment'], 'perp-funding-carry-hl1')
        self.assertTrue((self.dir / 'hl_carry' / 'funding.jsonl').exists())


class Spec(unittest.TestCase):
    def test_the_pre_registration_pins_what_the_recorder_reads(self):
        spec = hl_carry.spec()
        self.assertIs(spec['live'], False)
        self.assertEqual(spec['kind'], 'crypto_study')
        self.assertEqual(spec['holdout'], ['2026-10-15', '2027-06-22'])
        self.assertGreaterEqual((date(2027, 6, 22) - date(2026, 10, 15)).days + 1, 250)
        fx = spec['fixed']
        self.assertEqual(fx['rule'], {'rule': 'filter', 'lookback_days': 14, 'enter_apr': 0.0, 'reverse': False})
        self.assertEqual(fx['taker_fee_bp'], {'hyperliquid_spot': 7.0, 'hyperliquid_perp': 4.5})
        self.assertEqual((fx['cost_stress'], fx['transfer_cost_bp']), (2.0, 0.0))
        self.assertEqual({a: (v['coins'], v['capital_per_notional']) for a, v in fx['arms'].items()},
                         {'unified-1.5x': (['BTC', 'ETH', 'SOL'], 1.5), 'pm-btc-1.1x': (['BTC'], 1.1)})
        self.assertEqual(spec['grid']['arm'], ['unified-1.5x', 'pm-btc-1.1x'])
        selected = json.loads((xc.RESULTS / 'funding_carry.json').read_text())['selected']
        self.assertEqual({k: v for k, v in selected.items() if k != 'venue'}, fx['rule'])  # the rule as selected
        self.assertEqual(selected['venue'], 'hyperliquid')
        self.assertEqual(date.fromisoformat(spec['holdout'][0]) - timedelta(days=1), date(2026, 10, 14))  # registration


if __name__ == '__main__':
    unittest.main()
