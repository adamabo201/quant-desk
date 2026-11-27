"""Accounting conservation on the read-only reconciliation (``lab.accounting.reconcile``) and the four-week blocker report
(``reconcile.blockers``), on generated synthetic records only: a window built so that cash and positions move exactly
by its fills, fees, flows and dividends always balances to the cent with a zero residual, and any perturbation of
the closing cash shows up as that same residual, never smoothed. Nothing reaches a broker (``tests.netguard``)."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from hypothesis import HealthCheck, given, settings, strategies as st

from lab.accounting import reconcile as R
from tests.accounting.test_reconcile import S0, S1, fee_posting, fill, posting, source

BOUNDED = settings(derandomize=True, max_examples=150, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])
SYMBOLS = ('SPY', 'QQQ', 'TLT', 'GLD')
CENTS = st.integers(1, 50_000).map(lambda c: Decimal(c) / 100)


@st.composite
def windows(draw):
    """Opening cash and positions, then equity fills (whole shares, cent prices), reported fees, a deposit or
    withdrawal and dividends, all inside the window; the closing snapshot is computed from them."""
    start = cash = Decimal(draw(st.integers(10_000, 1_000_000)))
    opening = {s: draw(st.integers(0, 200)) for s in SYMBOLS}
    held = dict(opening)
    fills, fees, acts, orders = [], [], [], []
    for i in range(draw(st.integers(0, 12))):
        sym = draw(st.sampled_from(SYMBOLS))
        side = draw(st.sampled_from(('buy', 'sell'))) if held[sym] else 'buy'
        qty = draw(st.integers(1, held[sym])) if side == 'sell' else draw(st.integers(1, 50))
        price = draw(CENTS)
        at = f'2026-10-01T{10 + i // 6:02d}:{(i % 6) * 9:02d}:00Z'
        oid = f'o{i}'
        f = fill(f'f{i}', sym, side, qty, float(price), at, oid, 'none')
        notional = (Decimal(qty) * price).quantize(Decimal('0.01'))
        cash += notional if side == 'sell' else -notional
        held[sym] += -qty if side == 'sell' else qty
        if side == 'sell' and draw(st.booleans()):
            amt = draw(st.integers(1, 99)) / 100
            f.update(fee_basis='reported', fee_reported=amt)
            fees.append({'id': f'fee{i}', 'activity_type': 'FEE', 'order_id': oid, 'symbol': sym, 'qty': None,
                         'net_amount': -amt, 'cost_usd': amt, 'valuation': 'cash', 'at': at, 'observed_at': at})
            cash -= Decimal(str(amt))
        fills.append(f)
        orders.append({'id': oid, 'symbol': sym, 'side': side, 'qty': qty, 'filled_qty': qty, 'status': 'filled'})
    flow = draw(st.integers(-5000, 5000))
    if flow:
        acts.append({'id': 'x1', 'activity_type': 'CSD' if flow > 0 else 'CSW', 'date': '2026-10-01',
                     'net_amount': str(flow), 'status': 'executed'})
        cash += Decimal(flow)
    for j, sym in enumerate(s for s in SYMBOLS if opening[s] and draw(st.booleans())):
        div = draw(CENTS)
        acts.append({'id': f'd{j}', 'activity_type': 'DIV', 'date': '2026-10-01', 'net_amount': str(div), 'symbol': sym,
                     'status': 'executed'})
        cash += div
    acts += [posting(f) for f in fills] + [fee_posting(r) for r in fees]
    return {'account': fills[0]['account'] if fills else R.ledger.STRATEGY,
            'opening': {'source': 'fixture', 'as_of': S0, 'status': 'complete', 'reason': None,
                        'cash': str(start),
                        'positions': {s: q for s, q in opening.items() if q}},
            'closing': {'source': 'fixture', 'as_of': S1, 'status': 'complete', 'reason': None, 'cash': str(cash),
                        'positions': [{'symbol': s, 'qty': q} for s, q in held.items() if q]},
            'fills': source(fills), 'fees': source(fees), 'activities': source(acts), 'orders': source(orders),
            'allocations': source([])}


class Conservation(unittest.TestCase):
    @BOUNDED
    @given(windows())
    def test_a_consistent_window_balances_to_the_cent(self, rec):
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['status'], 'complete', out['cash']['reason'])
        self.assertEqual(out['cash']['residual'], 0.0)
        self.assertTrue(out['cash']['balanced'])
        for sym, p in out['positions']['symbols'].items():
            self.assertTrue(p['balanced'], (sym, p))
            self.assertEqual(p['residual'], 0.0)

    @BOUNDED
    @given(windows(), st.integers(-100_000, 100_000).filter(bool))
    def test_a_cash_error_is_its_own_residual(self, rec, cents):
        delta = Decimal(cents) / 100
        rec['closing']['cash'] = str(Decimal(rec['closing']['cash']) + delta)
        cash = R.reconcile(rec)['cash']
        self.assertFalse(cash['balanced'])
        self.assertAlmostEqual(cash['residual'], float(delta), places=6)

    @BOUNDED
    @given(windows())
    def test_unavailable_activity_never_balances_by_assumption(self, rec):
        rec['activities'] = {**rec['activities'], 'status': 'unavailable', 'rows': []}
        cash = R.reconcile(rec)['cash']
        self.assertNotEqual(cash['status'], 'complete')
        self.assertIsNone(cash['residual'])


def rec(day, clean=True, **kw):
    base = {'day': day, 'clean': clean, 'status': 'complete',
            'cash': {'status': 'complete', 'reason': None, 'residual': 0.0, 'balanced': True},
            'positions': {'status': 'complete', 'symbols': 3, 'unbalanced': [], 'unsolved': []},
            'orders': {'status': 'complete'},
            'sources': {k: {'status': 'complete', 'reason': None} for k in R.SOURCES}}
    for k, v in kw.items():
        base[k] = {**base[k], **v} if isinstance(v, dict) else v
    return base


NOW = datetime(2026, 10, 29, 12, tzinfo=timezone.utc)  # a Thursday; the last whole week ended Sunday 2026-10-25


class Blockers(unittest.TestCase):
    def test_reasons_of_one_day(self):
        self.assertEqual(R.day_blockers(rec('2026-10-20')), [])
        d = rec('2026-10-20', clean=False, cash={'balanced': False, 'residual': 0.52},
                positions={'unbalanced': ['SPY'], 'unsolved': ['BTCUSD']}, orders={'status': 'partial'},
                sources={'fees': {'status': 'partial', 'reason': 'cursor'}})
        self.assertEqual(R.day_blockers(d), ['source:fees:partial', 'cash_residual', 'position_unbalanced:SPY',
                                             'position_unsolved:BTCUSD', 'orders:partial'])
        self.assertEqual(R.day_blockers(rec('2026-10-20', clean=False, cash={'status': 'partial'})), ['cash:partial'])
        self.assertEqual(R.day_blockers(rec('2026-10-20', clean=False)), ['unclean_unexplained'])
        self.assertEqual(R.day_blockers(None), ['unreadable'])

    def test_report_ranks_reasons_and_dates_the_target(self):
        days = [rec(f'2026-10-{d:02d}') for d in range(19, 29)]
        days[2] = rec('2026-10-21', clean=False, cash={'balanced': False, 'residual': -0.01})
        days[3] = rec('2026-10-22', clean=False, cash={'balanced': False, 'residual': 0.02},
                      positions={'unbalanced': ['ETHUSD']})
        out = R.blockers({'days': days[::-1], 'clean_weeks_in_a_row': 0, 'target': 4}, now=NOW)
        self.assertEqual([u['day'] for u in out['unclean_days']], ['2026-10-22', '2026-10-21'])
        self.assertEqual(out['by_reason'], {'cash_residual': 2, 'position_unbalanced': 1})
        self.assertEqual(out['missing_days'], [])
        # this week (Mon 26 - Wed 28) is clean so far: four weeks can end Sunday 2026-11-22
        self.assertEqual(out['earliest_target'], '2026-11-22')

    def test_an_unclean_day_this_week_pushes_the_target(self):
        days = [rec(f'2026-10-{d:02d}') for d in range(19, 29)]
        days[-1] = rec('2026-10-28', clean=False, sources={'activities': {'status': 'unavailable'}})
        out = R.blockers({'days': days, 'clean_weeks_in_a_row': 1, 'target': 4}, now=NOW)
        self.assertEqual(out['by_reason'], {'source:activities': 1})
        self.assertEqual(out['earliest_target'], '2026-11-29')

    def test_a_running_streak_counts(self):
        days = [rec(f'2026-10-{d:02d}') for d in range(19, 29)]
        out = R.blockers({'days': days, 'clean_weeks_in_a_row': 2, 'target': 4}, now=NOW)
        self.assertEqual(out['earliest_target'], '2026-11-08')
        done = R.blockers({'days': days, 'clean_weeks_in_a_row': 4, 'target': 4}, now=NOW)
        self.assertEqual(done['earliest_target'], '2026-10-25')

    def test_missing_days_are_named(self):
        days = [rec('2026-10-20'), rec('2026-10-27')]
        out = R.blockers({'days': days, 'clean_weeks_in_a_row': 0}, now=NOW)
        self.assertEqual(out['missing_days'], ['2026-10-19', '2026-10-21', '2026-10-22', '2026-10-23', '2026-10-24',
                                               '2026-10-25', '2026-10-26', '2026-10-28'])
        self.assertEqual(out['target'], R.CLEAN_WEEKS_TARGET)
        self.assertEqual(out['earliest_target'], '2026-11-29')  # Monday 26 is not recorded: this week cannot count
        self.assertEqual(R.blockers({}, now=NOW)['unclean_days'], [])


if __name__ == '__main__':
    unittest.main()
