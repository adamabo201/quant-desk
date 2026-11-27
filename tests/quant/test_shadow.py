"""Proofs of lab/quant/shadow.py in synthetic worlds where the answer is known: chains priced by lab/quant/bsm.py at a
constant implied vol over a GBM spot path with a chosen realized vol."""
import io
import json
import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

from lab.core import desk_db
from lab.quant import bsm, shadow

R, Q, IV = 0.0, 0.0, 0.2
START = date(2027, 1, 4)  # a Monday
RULES = shadow.load_rules()
BY_ID = {r['id']: r for r in RULES['rule']}


def world(realized=IV, days=120, seed=1, half_spread=0.0, implied=IV, crash_on=None):
    """Sessions (weekdays) with a chain of weekly expiries 7-63 days out, strikes 70-130 step 2."""
    rng = np.random.default_rng(seed)
    s, out = 100.0, []
    d = START
    while len(out) < days:
        if d.weekday() < 5:
            if out:
                dt = 1 / 252
                s *= math.exp(-realized ** 2 / 2 * dt + realized * math.sqrt(dt) * rng.standard_normal())
                if crash_on is not None and len(out) == crash_on:
                    s *= 0.8
            rows = []
            first_friday = d + timedelta(days=(4 - d.weekday()) % 7)
            for w in range(1, 10):
                exp = first_friday + timedelta(days=7 * w)
                t = (exp - d).days / 365
                for k in range(70, 131, 2):
                    for kind in ('call', 'put'):
                        p = bsm.price(kind, s, float(k), t, implied, R, Q)
                        if p - half_spread <= 0:
                            continue
                        rows.append({'symbol': f'X{exp:%y%m%d}{kind[0].upper()}{k:05d}', 'expiry': exp.isoformat(),
                                     'kind': kind, 'strike': float(k), 'bid': p - half_spread, 'ask': p + half_spread,
                                     'spot': s, 'open_interest': 0})
            out.append(shadow.Session(d.isoformat(), rows, R))
        d += timedelta(days=1)
    return out


def total(rows, key='pnl'):
    return sum(r[key] for r in rows)


class Attribution(unittest.TestCase):
    def test_pnl_is_the_sum_of_its_parts_every_session(self):
        rows = shadow.run_options_rule(BY_ID['short-straddle-dh'], world(days=40), 0.05, 1.0)
        for r in rows:
            parts = sum(r[k] for k in ('delta', 'gamma', 'theta', 'vega', 'residual', 'hedge')) - r['costs']
            self.assertAlmostEqual(r['pnl'], parts, delta=1e-9)

    def test_daily_hedge_cancels_the_delta_and_the_greeks_explain_most_of_the_move(self):
        rows = shadow.run_options_rule(BY_ID['short-straddle-dh'], world(days=60), 0.0, 0.0)
        for prev, r in zip(rows, rows[1:]):
            if prev['open'] and r['open'] and prev['detail'] == r['detail']:
                self.assertAlmostEqual(r['delta'] + r['hedge'], 0.0, delta=1e-6)
        s = shadow.summary(rows)
        self.assertLess(s['residual_share'], 0.15)
        self.assertEqual(s['stale_marks'], 0)


class VarianceRiskPremium(unittest.TestCase):
    """Short a delta-hedged straddle priced at 20% vol: it earns when realized vol is lower, loses when higher, and is
    near zero on average when they match (zero spread and fees, so only the variance gap pays)."""

    def mean_pnl(self, realized, seeds=8):
        return [total(shadow.run_options_rule(BY_ID['short-straddle-dh'], world(realized, days=90, seed=k), 0.0, 0.0))
                for k in range(seeds)]

    def test_sign_follows_implied_minus_realized(self):
        low, fair, high = self.mean_pnl(0.10), self.mean_pnl(0.20), self.mean_pnl(0.30)
        self.assertGreater(np.mean(low), 0)
        self.assertLess(np.mean(high), 0)
        se = np.std(fair) / math.sqrt(len(fair))
        self.assertLess(abs(np.mean(fair)), 3 * se + 1.0)
        self.assertGreater(np.mean(low), np.mean(fair))
        self.assertGreater(np.mean(fair), np.mean(high))


class Costs(unittest.TestCase):
    def test_a_fixed_spread_costs_its_half_spread_per_leg_on_entry_and_exit(self):
        sess = world(days=30, half_spread=0.05)
        rule = dict(BY_ID['cash-secured-put-30d'])
        rows = shadow.run_options_rule(rule, sess, 0.05, 0.0)
        opens = [i for i, r in enumerate(rows) if r['open'] and (i == 0 or rows[i - 1]['detail'] != r['detail'])]
        self.assertGreaterEqual(len(opens), 2)  # opened, closed at 7 days, reopened
        self.assertAlmostEqual(rows[0]['costs'], 0.05 * 100 + 0.05, delta=1e-9)
        roll = rows[opens[1]]
        self.assertAlmostEqual(roll['costs'], 2 * (0.05 * 100 + 0.05), delta=1e-9)  # exit one leg, enter one leg

    def test_the_cash_secured_put_is_near_30_delta_and_the_condor_has_four_distinct_legs(self):
        s = world(days=1)[0]
        pos, _ = shadow._open(BY_ID['cash-secured-put-30d'], s, 0.0)
        leg = pos.legs[0]
        d = bsm.greeks('put', s.spot, leg.strike, s.t(leg.expiry), leg.iv).delta
        self.assertAlmostEqual(d, -0.30, delta=0.06)  # the nearest listed strike: $2 apart here, about 0.1 delta
        self.assertEqual(pos.capital, leg.strike * 100)
        condor, _ = shadow._open(BY_ID['iron-condor-25-10'], s, 0.0)
        self.assertEqual(len({leg.symbol for leg in condor.legs}), 4)
        self.assertEqual([leg.qty for leg in condor.legs], [-1, -1, 1, 1])


class DefinedRisk(unittest.TestCase):
    def test_a_20pct_crash_cannot_lose_more_than_the_condor_capital_plus_costs(self):
        rows = shadow.run_options_rule(BY_ID['iron-condor-25-10'], world(days=12, crash_on=5), 0.05, 0.0)
        cap = rows[0]['capital']
        worst = min(r['cum_pnl'] for r in rows[:9])  # the first condor, before its 7-day exit
        self.assertLess(worst, 0)
        self.assertGreaterEqual(worst, -cap - 8 * 0.05 * 100)


class SignalRule(unittest.TestCase):
    def test_holds_only_in_the_top_third_after_the_minimum_history(self):
        rule = BY_ID['vrp-long-spy']
        days = [(f'd{i}', 100.0 + i, ((i * 37) % 101) / 101) for i in range(120)]  # distinct, scrambled
        rows = shadow.run_signal_rule(rule, days, 1.0)
        self.assertTrue(all(r['open'] == 0 for r in rows[:rule['min_history']]))
        held = 0
        for i, r in enumerate(rows):
            prior = [sig for _, _, sig in days[:i]]
            if i >= rule['min_history']:
                above = sum(p > days[i][2] for p in prior)
                self.assertEqual(bool(r['open']), above < len(prior) - int(rule['quantile'] * len(prior)) or
                                 above == 0, i)
                held += r['open']
        self.assertGreater(held, 10)


class Replay(unittest.TestCase):
    def test_refresh_replaces_the_table_and_is_deterministic(self):
        sess = world(days=25)
        with tempfile.TemporaryDirectory() as d:
            con = desk_db.connect(Path(d) / 'desk.sqlite')
            try:
                cols = ('day', 'recorded_at', 'underlying', 'symbol', 'expiry', 'kind', 'strike', 'bid', 'ask',
                        'spot', 'spot_at', 'feed', 'open_interest')
                for s in sess:
                    for row in s.rows.values():
                        con.execute(f'INSERT INTO option_quotes ({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                                    (s.day, 't', 'SPY', row['symbol'], row['expiry'], row['kind'], row['strike'],
                                     row['bid'], row['ask'], row['spot'], 't', 'synthetic', 0))
                con.commit()
                first = shadow.refresh(con)
                a = con.execute('SELECT * FROM option_shadow ORDER BY rule, day').fetchall()
                self.assertEqual(shadow.refresh(con), first)
                b = con.execute('SELECT * FROM option_shadow ORDER BY rule, day').fetchall()
                self.assertEqual([tuple(x) for x in a], [tuple(x) for x in b])
                self.assertEqual(set(first), {r['id'] for r in RULES['rule']})
                self.assertEqual(first['short-straddle-dh'], 25)
            finally:
                con.close()

    def test_the_on_demand_build_writes_metrics_and_the_book_from_the_recording_alone(self):
        def no_bars(symbol):  # the daily bars unreadable: the rate is 0 and realized vol missing, never a crash
            raise OSError(symbol)
        sess = world(days=25)
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'desk.sqlite'
            con = desk_db.connect(db)
            try:
                cols = ('day', 'recorded_at', 'underlying', 'symbol', 'expiry', 'kind', 'strike', 'bid', 'ask',
                        'spot', 'spot_at', 'feed', 'open_interest')
                with con:
                    con.executemany(f'INSERT INTO option_quotes ({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                                    [(s.day, 't', 'SPY', r['symbol'], r['expiry'], r['kind'], r['strike'], r['bid'],
                                      r['ask'], r['spot'], 't', 'synthetic', 0) for s in sess for r in s.rows.values()])
            finally:
                con.close()
            with patch('sys.stdout', new=io.StringIO()) as printed:
                out = shadow.main([str(db)], bars=no_bars)
                self.assertEqual(json.loads(printed.getvalue()), json.loads(json.dumps(out)))
                again = shadow.main([str(db)], bars=no_bars)
            self.assertEqual(out['metrics_days'], 25)
            self.assertEqual(set(out['rules']), {r['id'] for r in RULES['rule']})
            self.assertEqual(out['rules']['short-straddle-dh']['sessions'], 25)
            self.assertEqual(again['metrics_days'], 0)  # the metrics are written once; the book is replayed in full
            self.assertEqual(again['rules'], out['rules'])

    def test_rules_file_is_pre_registered_and_complete(self):
        self.assertEqual(RULES['registered'], '2026-11-13')
        self.assertEqual(len({r['id'] for r in RULES['rule']}), len(RULES['rule']))
        for r in RULES['rule']:
            self.assertIn(r['structure'], ('straddle', 'condor', 'put', 'underlying'))
            self.assertTrue(r['what'])


if __name__ == '__main__':
    unittest.main()
