"""The broker's daily cashflow (lab/accounting/cashflow.py, #2437) and the reconciliation's ``cash.broker_cashflow``
evidence (docs/operations/reconciliation.md). The portfolio-history body is the strategy paper account's own response
for 2026-10-12 to 2026-10-24 (tests/fixtures/alpaca_portfolio_history_cashflow_2026-10.json, recorded 2026-11-13 by a
read-only GET): JNLC +2,067.46 on the 2026-10-14 bar and -2,067.46 on the 2026-10-22 bar, which
``GET /v2/account/activities`` never served (#372). Every other record is invented; nothing touches the network."""
import copy
import json
import logging
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl

from lab.accounting import cashflow, census, ledger, reconcile as R

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'alpaca_portfolio_history_cashflow_2026-10.json'
BODY = FIXTURE.read_bytes().strip()
READ_AT = datetime(2026, 10, 24, 0, 2, tzinfo=timezone.utc)  # the read that holds the settled 2026-10-22 bar
S0, S1 = '2026-10-22T00:00:57Z', '2026-10-23T00:00:07Z'  # the settled day of #372


class Api:
    """The account client as the read uses it: ``get_bytes`` only (lab.trading.live.Alpaca)."""
    key, secret, configured = 'PKTEST', 'secret', True

    def __init__(self, body=BODY, status=200, fail=None):
        self.body, self.status, self.fail, self.calls = body, status, fail, []

    def get_bytes(self, path):
        self.calls.append(path)
        if self.fail:
            raise self.fail
        return self.status, self.body


def source(rows, status='complete', as_of=S1):
    return {'source': 'fixture', 'as_of': as_of, 'status': status, 'reason': None, 'rows': rows}


def day(stream_has_jnlc=False):
    """The settled day of #372, cut down: opening cash 10,000, no fill, one reported FEE of 0.07 (in the ledger and the
    stream), and the broker's -2,067.46 JNLC, which the closing cash carries and the stream, as Alpaca's did, lacks
    (unless ``stream_has_jnlc``)."""
    fee = {'id': 'fee1', 'activity_type': 'FEE', 'order_id': 'o1', 'symbol': 'SPY', 'qty': None, 'net_amount': -0.07,
           'cost_usd': 0.07, 'valuation': 'cash', 'at': '2026-10-22T20:00:00Z', 'observed_at': '2026-10-22T20:05:00Z'}
    stream = [{'id': 'fee1', 'activity_type': 'FEE', 'date': '2026-10-22', 'order_id': 'o1', 'symbol': 'SPY', 'qty': None,
               'net_amount': '-0.07'}]
    if stream_has_jnlc:
        stream.append({'id': 'j1', 'activity_type': 'JNLC', 'transaction_time': '2026-10-22T20:00:00Z',
                       'net_amount': '-2067.46', 'status': 'executed'})
    return {'account': ledger.STRATEGY,
            'opening': {'source': 'fixture', 'as_of': S0, 'status': 'complete', 'reason': None, 'cash': '10000', 'positions': {}},
            'closing': {'source': 'fixture', 'as_of': S1, 'status': 'complete', 'reason': None, 'cash': '7932.47', 'positions': {}},
            'fills': source([]), 'fees': source([fee]), 'activities': source(stream), 'orders': source([]),
            'allocations': source([])}


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name) / 'cashflow'

    def stored(self):
        cashflow.daily(Api(), READ_AT, self.root)
        return cashflow.latest(self.root)


class Read(Store):
    def test_the_recorded_body_parses_by_bar_day(self):
        bars = cashflow.bars(census.parse_body(BODY))
        self.assertEqual(bars['2026-10-14']['JNLC'], Decimal('2067.46'))
        self.assertEqual(bars['2026-10-22'], {'FEE': Decimal('-0.07'), 'CFEE': Decimal('-0.5'), 'JNLC': Decimal('-2067.46')})
        self.assertNotIn('2026-10-18', bars)  # no bar is stamped on a Sunday or a Monday
        self.assertNotIn('2026-10-19', bars)

    def test_one_receipted_read_per_utc_day(self):
        api = Api()
        first = cashflow.daily(api, READ_AT, self.root)
        again = cashflow.daily(api, READ_AT.replace(hour=15), self.root)
        self.assertEqual(len(api.calls), 1)
        self.assertEqual(first, again)
        endpoint, _, qs = api.calls[0].partition('?')
        self.assertEqual((endpoint, dict(parse_qsl(qs))), (cashflow.ENDPOINT, cashflow.PARAMS))
        self.assertEqual(first['receipt']['sha256'], census.receipt(cashflow.ENDPOINT, cashflow.PARAMS,
                                                                      first['as_of'], 200, BODY)['sha256'])
        got = cashflow.latest(self.root)
        self.assertEqual((got['status'], got['as_of'], got['file']), ('complete', '2026-10-24T00:02:00.000Z', '2026-10-24.json'))

    def test_a_failed_or_malformed_read_never_raises_and_writes_nothing(self):
        bad = [Api(fail=OSError('down')), Api(status=500), Api(body=b'[]'),
               Api(body=b'{"timestamp":[1792627200],"cashflow":{"JNLC":[]}}'), Api(body=b'{"timestamp":[1792627200]}')]
        with self.assertLogs('lab.accounting.cashflow', logging.WARNING):
            for i, api in enumerate(bad):
                self.assertIsNone(cashflow.daily(api, READ_AT.replace(day=1 + i), self.root))
        self.assertIsNone(cashflow.latest(self.root))
        self.assertIsNone(cashflow.daily(type('U', (), {'configured': False})(), READ_AT, self.root))

    def test_a_stored_body_that_does_not_match_its_receipt_is_unavailable(self):
        cashflow.daily(Api(), READ_AT, self.root)
        p = self.root / '2026-10-24.json'
        d = json.loads(p.read_text())
        d['body'] = d['body'].replace('-2067.46', '-2067.47')
        p.write_text(json.dumps(d))
        got = cashflow.latest(self.root)
        self.assertEqual(got['status'], 'unavailable')
        self.assertIn('receipt_mismatch', got['reason'])

    def test_the_newest_files_are_kept(self):
        for i in range(cashflow.KEEP + 2):
            cashflow.daily(Api(), datetime(2026, 9, 1, tzinfo=timezone.utc) + timedelta(days=i), self.root)
        self.assertEqual(len(list(self.root.glob('*.json'))), cashflow.KEEP)


class Evidence(Store):
    """``cash.broker_cashflow``: named beside the residual, never in the identity, never a status or a verdict."""

    def test_a_journal_the_stream_lacks_is_named_beside_the_residual(self):
        """Regression (#2437): before, the 2026-10-22 residual of -2,067.46 had nothing beside it."""
        out = R.reconcile({**day(), 'cashflow': self.stored()})
        cash = out['cash']
        self.assertEqual((cash['status'], cash['residual'], cash['balanced']), ('complete', -2067.46, False))
        ev = cash['broker_cashflow']
        self.assertEqual((ev['status'], ev['bars']), ('complete', ['2026-10-22']))
        self.assertEqual(ev['by_type'], {'CFEE': -0.5, 'FEE': -0.07, 'JNLC': -2067.46})
        self.assertEqual(ev['not_in_stream'], {'CFEE': -0.5, 'JNLC': -2067.46})  # the FEE is posted in the stream
        self.assertEqual(ev['explained_by'], ['JNLC'])
        rec = R._record(out, READ_AT)
        self.assertFalse(rec['clean'])  # a residual is shown, never smoothed
        self.assertEqual(rec['cash']['broker_cashflow']['explained_by'], ['JNLC'])
        self.assertEqual(R.day_blockers(rec), ['cash_residual', 'cash_residual_explained_by:JNLC'])

    def test_the_identity_and_the_verdict_are_unchanged_by_the_evidence(self):
        with_ev, without = R.reconcile({**day(), 'cashflow': self.stored()}), R.reconcile(day())
        for o in (with_ev, without):
            o['cash'].pop('broker_cashflow')
        self.assertEqual(with_ev, without)

    def test_a_journal_the_stream_posts_counts_once_and_is_not_named_again(self):
        out = R.reconcile({**day(stream_has_jnlc=True), 'cashflow': self.stored()})
        cash = out['cash']
        self.assertEqual(cash['lines']['external_flows']['amount'], -2067.46)
        self.assertEqual((cash['residual'], cash['balanced']), (0.0, True))
        self.assertEqual(cash['broker_cashflow']['not_in_stream'], {'CFEE': -0.5})
        self.assertEqual(cash['broker_cashflow']['explained_by'], [])

    def test_missing_or_malformed_history_is_unavailable_never_zero(self):
        for ev in (None, {'source': 'x', 'as_of': '2026-10-24T00:02:00Z', 'status': 'complete', 'bars': None},
                   {'source': 'x', 'as_of': '2026-10-24T00:02:00Z', 'status': 'complete', 'bars': {'2026-10-22': {'JNLC': 'x'}}},
                   {'source': 'x', 'as_of': None, 'status': 'complete', 'bars': {}}):
            got = R.reconcile({**day(), 'cashflow': ev})['cash']['broker_cashflow']
            self.assertEqual(got['status'], 'unavailable', ev)
            self.assertIsNone(got['by_type'])
            self.assertIsNone(got['explained_by'])

    def test_a_bar_read_before_its_day_ended_or_missing_is_partial(self):
        early = {**self.stored(), 'as_of': '2026-10-22T18:00:00Z'}
        got = R.reconcile({**day(), 'cashflow': early})['cash']['broker_cashflow']
        self.assertEqual((got['status'], got['reason']), ('partial', 'bar_read_before_day_end:2026-10-22'))
        sun = copy.deepcopy(day())
        sun['opening']['as_of'], sun['closing']['as_of'] = '2026-10-18T00:00:57Z', '2026-10-19T00:00:07Z'
        got = R.reconcile({**sun, 'cashflow': self.stored()})['cash']['broker_cashflow']
        self.assertEqual((got['status'], got['reason'], got['by_type']), ('partial', 'no_bar:2026-10-18', {}))

    def test_without_a_complete_stream_nothing_is_named(self):
        recs = day()
        recs['activities']['status'] = 'partial'
        got = R.reconcile({**recs, 'cashflow': self.stored()})['cash']['broker_cashflow']
        self.assertEqual(got['by_type']['JNLC'], -2067.46)
        self.assertIsNone(got['not_in_stream'])
        self.assertIsNone(got['explained_by'])

    def test_the_settled_day_reads_the_stored_cashflow(self):
        self.stored()
        with patch.object(R.cashflow, 'directory', return_value=self.root):
            self.assertEqual(R.closed_day(path=Path(self.dir.name) / 'none.sqlite', snapshots=Path(self.dir.name) / 's',
                                          activity_dir=Path(self.dir.name) / 'a', order_dir=Path(self.dir.name) / 'o')
                             ['cashflow']['status'], 'complete')


if __name__ == '__main__':
    unittest.main()
