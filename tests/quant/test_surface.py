"""Proofs of lab/quant/surface.py on synthetic chains priced by lab/quant/bsm.py with a known forward, dividend yield,
smile and term structure: every metric must come back as the inputs say it should."""
import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from lab.core import desk_db
from lab.quant import bsm, surface

DAY = date(2026, 11, 12)
S, R, Q = 100.0, 0.04, 0.015
EXPIRIES = (14, 35, 63, 98)


def flat_term(t):
    return 0.2


def rising_term(t):
    return math.sqrt(0.04 + 0.001 / t)  # total variance 0.04 t + 0.001: linear in t, so interpolation is exact


def chain(term=flat_term, slope=0.0, curve=0.0, half_spread=0.005, oi=100, strikes=None, kinds=('call', 'put')):
    """Rows like ``option_quotes``: each European option priced at its own smile vol, quoted mid ± half_spread."""
    rows = []
    for days in EXPIRIES:
        t = days / 365
        f = bsm.forward(S, t, R, Q)
        for k in strikes or [float(x) for x in range(70, 131)]:
            x = math.log(k / f)
            iv = term(t) - slope * x + curve * x * x
            for kind in kinds:
                p = bsm.price(kind, S, k, t, iv, R, Q)
                rows.append({'expiry': (DAY + timedelta(days=days)).isoformat(), 'strike': k, 'kind': kind,
                             'bid': p - half_spread, 'ask': p + half_spread, 'spot': S, 'open_interest': oi,
                             'true_iv': iv})
    return rows


def smile_iv(term, slope, curve, days, k):
    t = days / 365
    x = math.log(k / bsm.forward(S, t, R, Q))
    return term(t) - slope * x + curve * x * x


def true_delta_iv(term, slope, curve, days, kind):
    """IV at |delta| = 0.25 straight from the smile function, by bisection on the strike."""
    t, target = days / 365, (0.25 if kind == 'call' else -0.25)
    lo, hi = 50.0, 200.0
    for _ in range(200):
        k = (lo + hi) / 2
        iv = smile_iv(term, slope, curve, days, k)
        d = bsm.greeks(kind, S, k, t, iv, R, Q).delta
        if d > target:
            lo = k
        else:
            hi = k
    return smile_iv(term, slope, curve, days, (lo + hi) / 2)


class ForwardAndSmile(unittest.TestCase):
    def test_forward_yield_and_every_out_of_the_money_iv_are_recovered(self):
        rows = chain(slope=0.3, curve=0.5)
        for days in EXPIRIES:
            t = days / 365
            exp = [r for r in rows if r['expiry'] == (DAY + timedelta(days=days)).isoformat()]
            e = surface.expiry_smile(exp, S, t, R)
            self.assertAlmostEqual(e['f'], bsm.forward(S, t, R, Q), delta=1e-9)
            self.assertAlmostEqual(e['q'], Q, delta=1e-9)
            self.assertGreater(len(e['smile']), 15)  # far wings worth cents fail the spread filter
            for k, kind, iv, _, row in e['smile']:
                self.assertEqual(kind == 'put', k < e['f'])
                self.assertAlmostEqual(iv, row['true_iv'], delta=1e-6)

    def test_crossed_wide_and_one_sided_quotes_are_ignored(self):
        bad = [{'bid': 2.0, 'ask': 1.0}, {'bid': 0.0, 'ask': 1.0}, {'bid': 1.0, 'ask': 3.0}, {'bid': None, 'ask': 1.0}]
        self.assertEqual([surface._mid(r) for r in bad], [None, None, None, None])
        self.assertEqual(surface._mid({'bid': 1.0, 'ask': 1.2}), 1.1)


class Metrics(unittest.TestCase):
    def test_flat_vol_reads_flat_everywhere(self):
        m = surface.compute(chain(), DAY, R, rv=0.15)
        for tenor in (30, 60, 90):
            self.assertAlmostEqual(m[f'atm_iv_{tenor}d'], 0.2, delta=1e-6)
        self.assertIsNone(m['atm_iv_7d'])  # before the first recorded expiry: never extrapolated
        self.assertAlmostEqual(m['skew_25d_30d'], 0.0, delta=1e-6)
        self.assertAlmostEqual(m['term_30_90'], 1.0, delta=1e-6)
        self.assertAlmostEqual(m['vrp_30d'], 0.2 ** 2 - 0.15 ** 2, delta=1e-6)
        self.assertAlmostEqual(m['move_30d_pct'], 0.2 * math.sqrt(30 / 365), delta=1e-6)

    def test_term_structure_interpolates_total_variance_exactly(self):
        m = surface.compute(chain(term=rising_term), DAY, R)
        for tenor in (30, 60, 90):
            self.assertAlmostEqual(m[f'atm_iv_{tenor}d'], rising_term(tenor / 365), delta=1e-5)
        self.assertGreater(m['term_30_90'], 1.0)  # short vol above long: inverted

    def test_skew_matches_the_smile_at_25_delta(self):
        slope, curve = 0.3, 0.5
        m = surface.compute(chain(slope=slope, curve=curve), DAY, R)
        want = {d: true_delta_iv(flat_term, slope, curve, d, 'put') - true_delta_iv(flat_term, slope, curve, d, 'call')
                for d in (14, 35)}
        expected = want[14] + (want[35] - want[14]) * (30 - 14) / (35 - 14)
        self.assertGreater(m['skew_25d_30d'], 0)  # puts richer than calls
        self.assertAlmostEqual(m['skew_25d_30d'], expected, delta=1e-3)
        self.assertAlmostEqual(m['atm_iv_30d'], 0.2, delta=2e-4)  # curvature between strikes: O(curve x step^2)

    def test_straddle_reads_the_nearest_expiry(self):
        m = surface.compute(chain(), DAY, R)
        t = 14 / 365
        f = bsm.forward(S, t, R, Q)
        k = min(range(70, 131), key=lambda k: abs(k - f))
        want = (bsm.price('call', S, k, t, 0.2, R, Q) + bsm.price('put', S, k, t, 0.2, R, Q)) / S
        self.assertAlmostEqual(m['straddle_near_pct'], want, delta=1e-9)
        self.assertEqual(m['straddle_near_days'], 14.0)

    def test_dealer_gamma_counts_in_the_money_contracts_too(self):
        # Known answer: one 14-day expiry, flat 20% vol, strikes 99/100/101, 10 calls and 20 puts open at each. Call and
        # put gamma are equal at a strike, so GEX = sum_k gamma(k) x (10 - 20) x 100 x S^2 x 1%. Summing only the
        # out-of-the-money side (puts at 99 and 100, the call at 101) gave 10 g101 - 20 (g99 + g100) instead.
        t = 14 / 365
        rows = [dict(r, open_interest=10 if r['kind'] == 'call' else 20)
                for r in chain(strikes=[99.0, 100.0, 101.0]) if r['expiry'] == (DAY + timedelta(days=14)).isoformat()]
        want = sum(bsm.greeks('call', S, k, t, 0.2, R, Q).gamma for k in (99.0, 100.0, 101.0)) * -10 * 100 * S * S * 0.01
        self.assertAlmostEqual(surface.compute(rows, DAY, R)['gex_usd_1pct'], want, delta=abs(want) * 1e-6)

    def test_dealer_gamma_reads_open_interest_without_a_quote_and_skips_none(self):
        exp = (DAY + timedelta(days=14)).isoformat()
        rows = [r for r in chain(strikes=[99.0, 100.0, 101.0]) if r['expiry'] == exp]
        base = surface.compute([dict(r, open_interest=0) for r in rows], DAY, R)['gex_usd_1pct']
        self.assertEqual(base, 0.0)
        unquoted = [dict(r, open_interest=None) for r in rows] + [
            {'expiry': exp, 'strike': 102.0, 'kind': 'call', 'bid': None, 'ask': None, 'spot': S, 'open_interest': 50}]
        g = bsm.greeks('call', S, 102.0, 14 / 365, 0.2, R, Q).gamma  # flat smile beyond the last quoted strike
        self.assertAlmostEqual(surface.compute(unquoted, DAY, R)['gex_usd_1pct'], g * 50 * 100 * S * S * 0.01, delta=1e-3)

    def test_dealer_gamma_sign(self):
        rows = chain()
        calls = [dict(r, open_interest=0) if r['kind'] == 'put' else r for r in rows]
        puts = [dict(r, open_interest=0) if r['kind'] == 'call' else r for r in rows]
        self.assertGreater(surface.compute(calls, DAY, R)['gex_usd_1pct'], 0)
        self.assertLess(surface.compute(puts, DAY, R)['gex_usd_1pct'], 0)

    def test_no_rows_no_metrics(self):
        self.assertEqual(surface.compute([], DAY, R), {})


class Storage(unittest.TestCase):
    def test_update_writes_and_overwrites_one_row_per_metric(self):
        with tempfile.TemporaryDirectory() as d:
            con = desk_db.connect(Path(d) / 'desk.sqlite')
            try:
                cols = ('day', 'recorded_at', 'underlying', 'symbol', 'expiry', 'kind', 'strike', 'bid', 'ask',
                        'spot', 'spot_at', 'feed', 'open_interest')
                for i, r in enumerate(chain()):
                    con.execute(f'INSERT INTO option_quotes ({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                                (DAY.isoformat(), 't', 'SPY', f'SPY{i}', r['expiry'], r['kind'], r['strike'], r['bid'],
                                 r['ask'], S, 't', 'indicative', r['open_interest']))
                con.commit()
                n = surface.update(con, DAY.isoformat(), R, {'SPY': 0.15}, '2026-11-12T21:00:00+00:00')['SPY']
                self.assertEqual(surface.update(con, DAY.isoformat(), R, {'SPY': 0.15}, 'later')['SPY'], n)
                got = dict(con.execute("SELECT metric, value FROM vol_metrics WHERE underlying = 'SPY'").fetchall())
                self.assertEqual(len(got), n)
                self.assertAlmostEqual(got['atm_iv_30d'], 0.2, delta=1e-6)
                self.assertEqual({a for (a,) in con.execute('SELECT DISTINCT as_of FROM vol_metrics')}, {'later'})
            finally:
                con.close()

    def test_refresh_fills_only_days_without_metrics_with_rate_and_realized_vol_from_bars(self):
        import pandas as pd
        idx = pd.date_range('2026-09-01', '2026-11-20', freq='B')
        flat = pd.DataFrame({'open': 100.0, 'high': 101.0, 'low': 99.0, 'close': 100.0}, index=idx)
        irx = pd.DataFrame({'close': [4.0] * len(idx)}, index=idx)
        calls = []

        def bars(symbol):
            calls.append(symbol)
            if symbol == 'QQQ':
                raise OSError('unreachable')
            return irx if symbol == '^IRX' else flat
        with tempfile.TemporaryDirectory() as d:
            con = desk_db.connect(Path(d) / 'desk.sqlite')
            try:
                cols = ('day', 'recorded_at', 'underlying', 'symbol', 'expiry', 'kind', 'strike', 'bid', 'ask',
                        'spot', 'spot_at', 'feed')
                for u in ('SPY', 'QQQ'):
                    for i, r in enumerate(chain()):
                        con.execute(f'INSERT INTO option_quotes ({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                                    (DAY.isoformat(), 't', u, f'{u}{i}', r['expiry'], r['kind'], r['strike'], r['bid'],
                                     r['ask'], S, 't', 'indicative'))
                con.commit()
                self.assertEqual(surface.pending(con), [DAY.isoformat()])
                out = surface.refresh(con, 'now', bars)
                self.assertEqual(set(out[DAY.isoformat()]), {'SPY', 'QQQ'})
                self.assertEqual(surface.pending(con), [])
                self.assertEqual(surface.refresh(con, 'now', bars), {})
                got = {(u, m): v for u, m, v in con.execute('SELECT underlying, metric, value FROM vol_metrics')}
                self.assertEqual(got[('SPY', 'rate')], 0.04)
                self.assertGreater(got[('SPY', 'rv_21d')], 0)  # a 2% daily range
                self.assertIsNone(got[('QQQ', 'rv_21d')])      # unreadable bars: missing, not zero
                self.assertIsNone(got[('QQQ', 'vrp_30d')])
            finally:
                con.close()


if __name__ == '__main__':
    unittest.main()
