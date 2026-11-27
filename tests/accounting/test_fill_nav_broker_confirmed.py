"""Seed attestation and Alpaca's regulatory fees in the fill NAV (#2826, lab/accounting/fill_nav.py, lab/accounting/fill_attest.py).
Offline: fake brokers only; the fixtures are the 2026-09-25 fills and the FEE rows as Alpaca paper reports them."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from lab.accounting import fill_attest, fill_nav
from lab.desk import alphas

NOW = datetime(2026, 11, 14, 15, tzinfo=timezone.utc)
INCEPTION = '2026-09-28T13:35:00+00:00'
SEED = {'id': '2026-09-28-open:etf-sma-trend', 'at': INCEPTION, 'date': '2026-09-25', 'sleeve': 'etf-sma-trend',
        'status': 'inception', 'reason': 'seeded from account positions pro rata by targets', 'inception': INCEPTION,
        'model_nav': 1.0, 'fill_nav': 1.0, 'capital': 55848.0, 'fee_basis': None,
        'holdings': {'VNQ': 146.0, 'EFA': 127.0, 'SPY': 17.0, 'DBC': 401.0}}
NEXT = {'id': '2026-09-29-open:etf-sma-trend', 'at': '2026-09-29T13:35:00+00:00', 'sleeve': 'etf-sma-trend',
        'status': 'reconciled', 'inception': INCEPTION, 'model_nav': 1.001, 'fill_nav': 1.0009, 'fee_basis': None,
        'holdings': SEED['holdings']}
# The account's FILL activities of 2026-09-25 (diagnosis on #2813): the seed's quantities exactly.
FILLS = [{'id': f'2026092519{i:04d}::f{i}', 'activity_type': 'FILL', 'transaction_time': f'2026-09-25T19:5{i}:00Z',
          'symbol': s, 'side': 'buy', 'qty': str(q), 'price': str(p), 'order_id': o}
         for i, (s, q, p, o) in enumerate([('EFA', 127, 105.16, '8f6aead2'), ('SPY', 17, 767.86, '82ea5ab5'),
                                           ('VNQ', 146, 90.97, '12fdba5d'), ('DBC', 78, 32.90, 'e7ddd180'),
                                           ('DBC', 323, 32.90, 'e7ddd180')])]
# Inception closes giving the diagnosed gaps: EFA +52.07, SPY +59.33, VNQ 0, DBC -110.28 (sum +1.12).
MARKS = {'EFA': 105.16 + 52.07 / 127, 'SPY': 767.86 + 59.33 / 17, 'VNQ': 90.97, 'DBC': 32.90 - 110.28 / 401}


def fee(i, kind, usd, day, desc):
    """A regulatory FEE activity as Alpaca paper posts it: the trade date, no order id, no symbol."""
    return {'id': f'{day.replace("-", "")}000000000::{kind}{i}', 'activity_type': 'FEE', 'activity_sub_type': kind,
            'date': day, 'created_at': f'{day}T23:50:00Z', 'net_amount': f'-{usd}', 'status': 'executed',
            'currency': 'USD', 'description': f'{kind} fee for proceed of {desc} on {day} by PA3U7XMB9O9X'}


class FakeAlpaca:
    """GETs only: the order list, FILL activities and FEE activities. ``fees`` None raises (an unreadable read)."""

    def __init__(self, orders=None, fills=None, fees=()):
        self.orders, self.fills, self.fees, self.paths = list(orders or []), list(fills or []), fees, []

    def get(self, path):
        self.paths.append(path)
        if path.startswith('/v2/orders?'):
            return self.orders
        if path.startswith('/v2/account/activities/FILL'):
            return self.fills
        if path.startswith('/v2/account/activities?'):
            if self.fees is None:
                raise RuntimeError('activities unavailable')
            return list(self.fees)
        raise AssertionError(path)


def attested(fills=FILLS, others=None):
    return fill_attest.attest_seed(SEED, fills, MARKS, 'test closes', others or {}, NOW.isoformat())


class SeedAttestation(unittest.TestCase):
    def serve(self, records, atts):
        return alphas.fill_forward(fill_nav.history(records, atts)['etf-sma-trend'], now=NOW.replace(month=9, day=30))

    def test_a_seed_equal_to_the_sleeves_own_fills_is_broker_confirmed_with_the_close_to_fill_gap(self):
        ff = self.serve([SEED, NEXT], [attested()])
        self.assertEqual(ff['meta']['basis'], 'broker-confirmed')
        self.assertEqual(ff['estimated'], [])
        self.assertAlmostEqual(ff['meta']['seed_basis_residual_usd'], 1.12, delta=0.006)
        self.assertEqual(ff['meta']['seed_attestation']['fills'], 5)
        # The served NAV series is the records' own, attestation or not.
        self.assertEqual(ff['series'], self.serve([SEED, NEXT], [])['series'])

    def test_without_an_attestation_the_seed_stays_modelled(self):
        ff = self.serve([SEED, NEXT], [])
        self.assertEqual(ff['meta']['basis'], 'modelled')
        self.assertIn('inception holdings allocated pro rata', ff['meta']['basis_reason'])
        self.assertNotIn('seed_basis_residual_usd', ff['meta'])

    def test_a_fill_one_share_short_keeps_it_modelled_and_names_the_symbol(self):
        short = FILLS[:4] + [dict(FILLS[4], qty='322')]
        ff = self.serve([SEED, NEXT], [attested(short)])
        self.assertEqual(ff['meta']['basis'], 'modelled')
        self.assertIn('seed attestation failed: DBC: filled 400, seeded 401', ff['meta']['basis_reason'])

    def test_a_symbol_another_sleeve_held_keeps_it_modelled(self):
        ff = self.serve([SEED, NEXT], [attested(others={'SPY': ['etf-tsmom-ls']})])
        self.assertEqual(ff['meta']['basis'], 'modelled')
        self.assertIn('SPY: also held by etf-tsmom-ls', ff['meta']['basis_reason'])

    def test_an_attestation_of_another_inception_does_not_apply(self):
        ff = self.serve([SEED, NEXT], [dict(attested(), inception='2026-10-01T13:35:00+00:00')])
        self.assertEqual(ff['meta']['basis'], 'modelled')

    def test_the_command_is_a_dry_run_then_appends_one_line_and_never_touches_the_valuations(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = Path(d) / fill_nav.LEDGER
            ledger.write_text(json.dumps(SEED) + '\n' + json.dumps(NEXT) + '\n')
            before = ledger.read_bytes()
            api = FakeAlpaca(fills=FILLS)
            out = fill_attest.run_seed(api, Path(d), 'etf-sma-trend', MARKS, apply=False, now=NOW)
            self.assertEqual((out['status'], out['check']['status']), ('dry run', 'attested'))
            self.assertFalse((Path(d) / fill_nav.ATTESTATIONS).exists())
            out = fill_attest.run_seed(api, Path(d), 'etf-sma-trend', MARKS, apply=True, now=NOW)
            self.assertEqual(out['status'], 'appended')
            again = fill_attest.run_seed(api, Path(d), 'etf-sma-trend', MARKS, apply=True, now=NOW.replace(hour=16))
            self.assertEqual(again['status'], 'already recorded')
            self.assertEqual(len(fill_nav.read_attestations(Path(d))), 1)
            self.assertEqual(ledger.read_bytes(), before)
            self.assertTrue(all(p.startswith('/v2/account/activities/FILL') for p in api.paths))
            ff = alphas.fill_forward(fill_nav.history(fill_nav.read(Path(d)), fill_nav.read_attestations(Path(d)))['etf-sma-trend'],
                                     now=NOW.replace(month=9, day=30))
            self.assertEqual(ff['meta']['basis'], 'broker-confirmed')


def sleeve(name):
    return SimpleNamespace(name=name, strategy='sma_trend', universe=['SPY'], fixed={}, allocation=0.1, tier='promoted')


class RegulatoryFees(unittest.TestCase):
    """Two sleeves buy SPY together on 2026-09-28; ``a`` sells its 10 on 2026-09-29. Alpaca posts each day's fees
    that evening with the trade date."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = Path(self.dir.name)
        self.a, self.b = sleeve('a'), sleeve('b')
        self.j = {'sleeves': {}}
        self.api = FakeAlpaca(fees=[])
        self.sync('2026-09-28T13:00:00+00:00')  # the first read stamps reg_fee_from: 2026-09-28
        for s in (self.a, self.b):
            self.value(s, 100, 'r0')
        self.j['sleeves'] = {'a': {'shares': {'SPY': 10}}, 'b': {'shares': {'SPY': 10}}}
        self.order('c1', 'buy', 20, 100.0, '2026-09-28T14:00:00Z')
        self.sync('2026-09-28T20:00:00+00:00')

    def tearDown(self):
        self.dir.cleanup()

    def sync(self, now):
        return fill_nav.sync(self.api, self.j, now, state_dir=self.state)

    def value(self, s, px, run):
        fill_nav.value(self.j, s, 'shares', pd.Series({'SPY': px}, dtype=float), 1000.0, run, run, None, None, {},
                       {'SPY': sum(b['qty'].get('SPY', 0.0) for b in self.j.get('fill_book', {}).get('sleeves', {}).values())},
                       None, False, 'open')
        return self.j['fill_book']['outbox'][-1]

    def order(self, cid, side, qty, px, at):
        frac = fill_nav.split(self.j, 'SPY', 'shares', side, qty)
        fill_nav.record_order(self.j, {'symbol': 'SPY', 'side': side, 'client_order_id': cid}, 'shares', at, frac,
                              {'id': cid, 'status': 'accepted'})
        self.api.orders.append({'client_order_id': cid, 'id': cid, 'status': 'filled', 'filled_qty': str(qty),
                                'filled_avg_price': str(px), 'filled_at': at})

    def test_a_fee_is_pending_until_read_then_booked_to_its_day_and_sleeve(self):
        rec = self.value(self.a, 100, 'r1')
        self.assertEqual((rec['fees'], rec['fee_basis'], rec['fees_pending']), (0.0, ['fee pending'], ['2026-09-28']))
        ff = alphas.fill_forward(fill_nav.history([rec])['a'], now=NOW)
        self.assertEqual(ff['meta']['basis'], 'modelled')
        self.assertIn('fee pending: regulatory fees for 2026-09-28 not read yet', ff['meta']['basis_reason'])
        self.value(self.b, 100, 'r1')
        # 2026-09-29: a sells its 10 @ 110; the evening's rows for both days.
        self.j['sleeves']['a'] = {'shares': {}}
        self.order('c2', 'sell', 10, 110.0, '2026-09-29T14:00:00Z')
        self.api.fees = [fee(1, 'CAT', '0.01', '2026-09-28', '1 trades'),
                         fee(2, 'REG', '0.03', '2026-09-29', '$1,100.00'), fee(3, 'TAF', '0.01', '2026-09-29', '10 shares (1 trades)'),
                         fee(4, 'CAT', '0.01', '2026-09-29', '1 trades')]
        self.sync('2026-09-29T20:00:00+00:00')  # 2026-09-28's fees are posted; 2026-09-29's not yet read
        rec_a, rec_b = self.value(self.a, 110, 'r2'), self.value(self.b, 110, 'r2')
        self.assertAlmostEqual(rec_b['fees'], 0.005)  # CAT of the joint buy, half each by gross USD
        self.assertEqual((rec_b['fee_basis'], 'fees_pending' in rec_b), (['reported-activity'], False))
        self.assertEqual((rec_a['fee_basis'], rec_a['fees_pending']), (['fee pending', 'reported-activity'], ['2026-09-29']))
        self.sync('2026-09-30T14:00:00+00:00')
        rec_a = self.value(self.a, 110, 'r3')
        self.assertAlmostEqual(rec_a['fees'], 0.05)  # REG, TAF and CAT of its own sell
        self.assertAlmostEqual(rec_a['fees_total'], 0.055)
        self.assertEqual(rec_a['fee_basis'], ['reported-activity'])
        self.assertNotIn('fees_pending', rec_a)
        # The fees came off the fill NAV: +10 x (110 - 100) on 1000, less the 0.055 USD booked.
        self.assertAlmostEqual(rec_a['fill_nav'], (1 + (100 - 0.005) / 1000) * (1 - 0.05 / 1000))
        self.assertEqual(self.j['fill_book'].get('account_fees_total', 0.0), 0.0)
        ff = alphas.fill_forward(fill_nav.history([rec_a])['a'], now=NOW)
        self.assertEqual(ff['meta']['basis'], 'broker-confirmed')

    def test_an_unreadable_fee_read_keeps_the_day_pending_with_the_reason(self):
        self.api.fees = None
        self.sync('2026-09-30T14:00:00+00:00')
        rec = self.value(self.a, 100, 'r1')
        self.assertEqual(rec['fees_pending'], ['2026-09-28'])
        self.assertIn('unreadable', rec['fee_error'])
        self.api.fees = [fee(1, 'CAT', '0.02', '2026-09-28', '1 trades')]
        self.sync('2026-10-01T14:00:00+00:00')
        rec = self.value(self.a, 100, 'r2')
        self.assertAlmostEqual(rec['fees'], 0.01)
        self.assertNotIn('fees_pending', rec)

    def test_what_no_sleeve_explains_is_booked_at_account_level_and_labelled(self):
        self.j['sleeves']['a'] = {'shares': {}}
        self.order('c2', 'sell', 10, 110.0, '2026-09-29T14:00:00Z')
        # The account sold $2,200 that day (a probe outside the fill book): half the REG is a's. 2026-10-01: no sleeve traded.
        self.api.fees = [fee(1, 'REG', '0.04', '2026-09-29', '$2,200.00'), fee(2, 'CAT', '0.01', '2026-10-01', '1 trades')]
        self.sync('2026-10-03T14:00:00+00:00')
        rec = self.value(self.a, 110, 'r1')
        self.assertAlmostEqual(rec['fees'], 0.02)
        fb = self.j['fill_book']
        self.assertAlmostEqual(fb['account_fees_total'], 0.03)
        self.assertEqual([(r['date'], r['kind']) for r in fb['account_fees']], [('2026-09-29', 'REG'), ('2026-10-01', 'CAT')])
        self.assertIn('orders outside the fill book', fb['account_fees'][0]['reason'])
        self.assertEqual(fb['account_fees'][1]['reason'], 'no sleeve of the fill book traded that day')

    def test_a_venue_broker_reads_no_regulatory_fees(self):
        api = FakeAlpaca(fees=None)
        api.venue_client_id = lambda cid: cid
        fill_nav.sync(api, self.j, '2026-10-03T14:00:00+00:00', state_dir=self.state)
        self.assertFalse([p for p in api.paths if 'activities' in p])
        self.assertIn('2026-09-28', self.j['fill_book']['fee_days'])


class AllocationRule(unittest.TestCase):
    def test_two_sleeves_selling_the_same_day_share_each_fee_by_its_measure(self):
        parts = {'a': {'sold_usd': 300.0, 'sold_qty': 3.0, 'gross_usd': 300.0},
                 'b': {'sold_usd': 100.0, 'sold_qty': 1.0, 'gross_usd': 500.0}}
        rows = [fee(1, 'REG', '0.04', '2026-10-01', '$400.00'), fee(2, 'TAF', '0.04', '2026-10-01', '4 shares (2 trades)'),
                fee(3, 'CAT', '0.08', '2026-10-01', '3 trades')]
        shares, account = fill_nav.allocate_fees(rows, parts)
        self.assertAlmostEqual(shares['a'], 0.03 + 0.03 + 0.03)
        self.assertAlmostEqual(shares['b'], 0.01 + 0.01 + 0.05)
        self.assertEqual(account, [])

    def test_an_order_fee_and_a_non_fee_row_are_not_regulatory(self):
        self.assertIsNone(fill_nav.fee_kind({'activity_type': 'FEE', 'order_id': 'x', 'activity_sub_type': 'REG'}))
        self.assertIsNone(fill_nav.fee_kind({'activity_type': 'FILL'}))
        self.assertEqual(fill_nav.fee_kind({'activity_type': 'FEE', 'description': 'TAF fee for proceed of 1 shares'}), 'TAF')


class FeeCatchUp(unittest.TestCase):
    """The fees of the days before the first read (2026-09-29 .. 2026-11-13), booked once as one labelled line."""

    OLD = {'id': 'r1:a', 'at': '2026-09-30T13:35:00+00:00', 'sleeve': 'a', 'status': 'reconciled', 'inception': 't0',
           'model_nav': 1.0, 'fill_nav': 1.0, 'fee_basis': ['commission-free']}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = Path(self.dir.name)
        self.a, self.b = sleeve('a'), sleeve('b')
        self.j = {'sleeves': {'a': {'shares': {'SPY': 10}}, 'b': {'shares': {'SPY': 10}}}}
        for s in (self.a, self.b):
            fill_nav.value(self.j, s, 'shares', pd.Series({'SPY': 100.0}), 1000.0, 'r0', 't0', None, None, {}, None, None, False, 'open')
            self.j['fill_book']['sleeves'][s.name]['qty'] = {'SPY': 10.0}
            self.j['fill_book']['sleeves'][s.name]['marks'] = {'SPY': 100.0}
        self.api = FakeAlpaca(fees=[])
        fill_nav.sync(self.api, self.j, '2026-11-14T13:00:00+00:00', state_dir=self.state)
        (self.state / 'state.json').write_text(json.dumps(self.j))
        (self.state / fill_nav.LEDGER).write_text(json.dumps(dict(self.OLD, at='2026-09-28T13:35:00+00:00', id='r0:a',
                                                                   status='inception')) + '\n')
        splits = [{'cid': 's1', 'kind': 'shares', 'side': 'sell', 'split': {'a': 0.75, 'b': 0.25}},
                  {'cid': 's2', 'kind': 'shares', 'side': 'buy', 'split': {'b': 1.0}}]
        (self.state / fill_nav.SPLITS).write_text(''.join(json.dumps(r) + '\n' for r in splits))
        self.api.orders = [{'id': 'o1', 'client_order_id': 's1', 'filled_qty': '4', 'filled_avg_price': '100',
                            'filled_at': '2026-10-01T14:00:00Z', 'submitted_at': '2026-10-01T13:59:00Z', 'status': 'filled'},
                           {'id': 'o2', 'client_order_id': 's2', 'filled_qty': '2', 'filled_avg_price': '100',
                            'filled_at': '2026-10-02T14:00:00Z', 'submitted_at': '2026-10-02T13:59:00Z', 'status': 'filled'}]
        self.api.fees = [fee(1, 'REG', '0.04', '2026-10-01', '$400.00'), fee(2, 'CAT', '0.02', '2026-10-02', '1 trades'),
                         fee(3, 'REG', '0.10', '2026-11-14', '$9,000.00')]  # the last is the forward path's

    def tearDown(self):
        self.dir.cleanup()

    def value(self, s, run):
        fill_nav.value(self.j, s, 'shares', pd.Series({'SPY': 100.0}), 1000.0, run, run, None, None, {}, None, None, False, 'open')
        return self.j['fill_book']['outbox'][-1]

    def test_the_catch_up_is_one_labelled_line_booked_once(self):
        dry = fill_attest.run_catchup(self.api, self.state, apply=False, now=NOW)
        self.assertEqual(dry['status'], 'dry run')
        self.assertFalse((self.state / fill_nav.FEE_CATCHUP).exists())
        line = fill_attest.run_catchup(self.api, self.state, apply=True, now=NOW)['line']
        self.assertEqual((line['id'], line['from'], line['through']), ('fee-catchup:2026-09-28..2026-11-13', '2026-09-28', '2026-11-13'))
        self.assertEqual(line['sleeves'], {'a': 0.03, 'b': 0.03})  # REG 3:1 by sold USD; CAT all b's buy
        self.assertAlmostEqual(line['total'], 0.06)
        self.assertIn('catch-up', line['label'])
        self.assertEqual(fill_attest.run_catchup(self.api, self.state, apply=True, now=NOW)['status'], 'already recorded')
        self.assertEqual(len(fill_nav.read_catchups(self.state)), 1)
        # The trader books it at its next sync, once.
        fill_nav.sync(self.api, self.j, '2026-11-14T14:00:00+00:00', state_dir=self.state)
        fill_nav.sync(self.api, self.j, '2026-11-14T15:00:00+00:00', state_dir=self.state)
        rec = self.value(self.a, 'r1')
        self.assertAlmostEqual(rec['fees'], 0.03)
        self.assertEqual(rec['fee_basis'], ['reported-activity (catch-up)'])
        self.assertEqual(rec['fee_catchup'][0]['id'], 'fee-catchup:2026-09-28..2026-11-13')
        self.assertAlmostEqual(rec['fill_nav'], 1 - 0.03 / 1000)
        fill_nav.sync(self.api, self.j, '2026-11-14T16:00:00+00:00', state_dir=self.state)
        self.assertEqual(self.value(self.a, 'r2')['fees'], 0.0)
        # Before the line the commission-free record reads modelled; with it, broker-confirmed.
        before = alphas.fill_forward(fill_nav.history([self.OLD])['a'], now=NOW)
        self.assertEqual(before['meta']['basis'], 'modelled')
        self.assertIn('booked as 0 on 1 valuation', before['meta']['basis_reason'])
        after = alphas.fill_forward(fill_nav.history([self.OLD, rec])['a'], now=NOW)
        self.assertEqual(after['meta']['basis'], 'broker-confirmed')

    def test_a_line_that_overlaps_the_forward_reads_is_not_booked(self):
        (self.state / fill_nav.FEE_CATCHUP).write_text(json.dumps({'id': 'fee-catchup:x', 'from': '2026-09-28',
                                                                   'through': '2026-11-14', 'sleeves': {'a': 1.0}}) + '\n')
        fill_nav.sync(self.api, self.j, '2026-11-14T14:00:00+00:00', state_dir=self.state)
        self.assertIn('not before the first fee read', self.j['fill_book']['fee_catchup_error'])
        self.assertEqual(self.value(self.a, 'r1')['fees'], 0.0)

    def test_the_command_refuses_before_the_first_fee_read(self):
        (self.state / 'state.json').write_text(json.dumps({'fill_book': {}}))
        with self.assertRaises(fill_attest.AttestError):
            fill_attest.run_catchup(self.api, self.state, apply=True, now=NOW)
        self.assertFalse((self.state / fill_nav.FEE_CATCHUP).exists())


class AppendOnly(unittest.TestCase):
    def test_existing_valuation_lines_never_change(self):
        with tempfile.TemporaryDirectory() as d:
            j = {'sleeves': {}}
            s = sleeve('a')
            fill_nav.value(j, s, 'shares', pd.Series({'SPY': 100.0}), 1000.0, 'r0', 't0', None, None, {}, None, None, False, 'open')
            fill_nav.flush(j, Path(d))
            first = (Path(d) / fill_nav.LEDGER).read_bytes()
            fill_nav.sync(FakeAlpaca(fees=[fee(1, 'CAT', '0.01', '2026-09-28', '1 trades')]), j, '2026-10-03T14:00:00+00:00',
                          state_dir=Path(d))
            fill_nav.value(j, s, 'shares', pd.Series({'SPY': 100.0}), 1000.0, 'r1', 't1', None, None, {}, None, None, False, 'open')
            fill_nav.flush(j, Path(d))
            after = (Path(d) / fill_nav.LEDGER).read_bytes()
            self.assertTrue(after.startswith(first))
            self.assertEqual(len(after.splitlines()), 2)


if __name__ == '__main__':
    unittest.main()
