"""#3612 batch 3 (backend half): the decision fields the trader-lens audit asked for, each served once with its reason
when it cannot be computed (never a false zero), and the fields already served left as they were.

* ``alphas[].vs_benchmark``: the sleeve's fill return beside its own declared benchmark over the same sessions.
* ``/api/equity`` daily ranges: ``change_return`` (on ``ALL``: the account's return since its first funded day) and
  ``benchmarks`` (SPY and T-bills over the range's first and last days).
* ``accounts.alpaca_strategy.invested``: gross and ex cash equivalents (the treasury buffer instrument).
* ``/api/research whats_next``: the dated research calendar from the experiment tomls.
No network, no credentials."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tests import netguard  # install filesystem/network guards before importing the service

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminal'))
import service  # noqa: E402  terminal/service.py

from lab.accounting import forward_benchmark  # noqa: E402
from lab.desk import alphas, book, research_dates  # noqa: E402
from lab.trading import live  # noqa: E402

SUMMARY = {'declared': {'symbol': 'SPY', 'file': 'lab/experiments/etf-sma-trend.toml', 'error': None},
           'label': forward_benchmark.LABEL, 'basis_check': 'unverified',
           'reference': {'label': 'reference context', 'provider': 'alpaca', 'feed': 'sip', 'basis': 'price return'},
           'fill': {'state': 'partial', 'reason': 'same-date reference context; sleeve mark adjustment basis unverified',
                    'start': '2026-09-25', 'end': '2026-11-24', 'sleeve_return': 0.0123, 'reference_return': 0.0456,
                    'matched': 41, 'expected': 41, 'gaps': 0},
           'model': {}, 'meta': {'as_of': '2026-11-24T00:00:00+00:00', 'status': 'ok'}}


def stamp(day: str) -> int:
    return int(datetime.fromisoformat(day + 'T21:00:00+00:00').timestamp())


class VsBenchmark(unittest.TestCase):
    def test_a_served_pair_carries_both_returns_their_sessions_and_the_declared_benchmark(self):
        v = alphas.vs_benchmark(SUMMARY)
        self.assertEqual((v['benchmark'], v['fill_return'], v['benchmark_return'], v['start'], v['end'], v['sessions']),
                         ('SPY', 0.0123, 0.0456, '2026-09-25', '2026-11-24', 41))
        self.assertEqual((v['declared_in'], v['source'], v['basis'], v['reason']),
                         ('lab/experiments/etf-sma-trend.toml', 'alpaca · sip', 'price return', None))
        self.assertIn('unverified', v['note'])  # the job's caveat rides with the pair
        self.assertNotIn('excess', v)  # no difference: the job keeps the pair as context (basis_check)

    def test_the_buy_and_hold_universe_is_unavailable_with_the_declarations_reason(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'ew-sleeve.toml').write_text('benchmark = "EW"\n', encoding='utf-8')
            declared = forward_benchmark.declaration('ew-sleeve', d)
        empty = forward_benchmark._empty_leg('no supported declared reference series', None)
        v = alphas.vs_benchmark({**SUMMARY, 'declared': declared, 'fill': empty})
        self.assertEqual((v['benchmark'], v['fill_return'], v['benchmark_return'], v['sessions']), ('EW', None, None, None))
        self.assertEqual(v['reason'], 'no supported declared reference series')

    def test_a_failed_job_serves_null_returns_and_says_so(self):
        failed = forward_benchmark.view({'error': 'boom', 'at': '2026-11-24T00:00:00+00:00'})['_default']
        v = alphas.vs_benchmark(failed)
        self.assertEqual((v['fill_return'], v['benchmark_return'], v['benchmark']), (None, None, None))
        self.assertEqual(v['reason'], 'benchmark job failed')
        self.assertIsNone(alphas.vs_benchmark(None))

    def test_every_alpha_row_gets_it_and_forward_benchmark_is_unchanged(self):
        from tests.desk.test_alphas_held_planned import NOW, ROWS, SPECS, desk
        full, items = desk()
        out = {a['id']: a for a in alphas.build(full, items, {'coins': []}, specs=SPECS, rows=ROWS, now=NOW,
                                                 forward_benchmarks={'etf-sma-trend': SUMMARY})}
        self.assertIs(out['etf-sma-trend']['forward_benchmark'], SUMMARY)
        self.assertEqual(out['etf-sma-trend']['vs_benchmark']['benchmark_return'], 0.0456)
        self.assertTrue(all('vs_benchmark' in a and 'vs_tbills' in a for a in out.values()))
        self.assertIsNone(out['etf-tsmom-ls']['vs_benchmark'])  # no job summary: null, never a guess


ACCOUNT = {'status': 'current', 'equity': '100000', 'asOf': '2026-11-24T20:00:00+00:00'}


class Invested(unittest.TestCase):
    def test_the_treasury_buffer_is_left_out_of_ex_cash_and_named_once(self):
        rows = [{'symbol': 'SPY', 'market_value': '30000'}, {'symbol': live.TREASURY_SYMBOL, 'market_value': '20000'},
                {'symbol': 'TLT', 'market_value': '-5000'}]
        v = book.invested(ACCOUNT, rows)
        self.assertEqual((v['gross_usd'], v['ex_cash_usd'], v['cash_equivalent_usd'], v['equity_usd']), (55000.0, 35000.0, 20000.0, 100000.0))
        self.assertEqual((v['gross_pct'], v['ex_cash_pct'], v['cash_equivalents'], v['reason']), (0.55, 0.35, [live.TREASURY_SYMBOL], None))
        with patch.object(live, 'TREASURY_SYMBOL', 'SPY'):  # one home: the set follows live.TREASURY_SYMBOL
            self.assertEqual(book.invested(ACCOUNT, rows)['ex_cash_usd'], 25000.0)

    def test_an_unread_account_or_an_unvalued_position_is_unknown_never_zero(self):
        failed = book.invested({'status': 'failed', 'error': 'timeout'}, [{'symbol': 'SPY', 'market_value': '1'}])
        self.assertEqual((failed['gross_usd'], failed['ex_cash_usd'], failed['reason']), (None, None, 'the account was not read'))
        self.assertEqual(book.invested(None, [])['reason'], 'no current account read')
        blind = book.invested(ACCOUNT, [{'symbol': 'SPY', 'market_value': None}])
        self.assertEqual((blind['gross_usd'], blind['reason']), (None, 'no market value for SPY'))
        empty = book.invested(ACCOUNT, [])  # a current read with nothing held is 0 invested
        self.assertEqual((empty['gross_usd'], empty['ex_cash_pct'], empty['reason']), (0.0, 0.0, None))

    def test_the_desk_serves_it_beside_the_existing_account_fields(self):
        rows = [{'symbol': 'SPY', 'market_value': '30000', 'qty': '50', 'unrealized_pl': '1'},
                {'symbol': live.TREASURY_SYMBOL, 'market_value': '20000', 'qty': '200', 'unrealized_pl': '0'}]
        account = {**ACCOUNT, 'cash': '50000', 'lastEquity': '99000'}
        desk = service.light_desk({'accounts': {'alpaca_strategy': account, 'alpaca_positions': rows}})
        served = desk['accounts']['alpaca_strategy']
        self.assertEqual((served['invested']['gross_usd'], served['invested']['ex_cash_usd']), (50000.0, 30000.0))
        self.assertEqual({k: served[k] for k in account}, account)  # the account's own fields as they were
        self.assertIn('positions_index', desk['accounts'])


class RangeBenchmarks(unittest.TestCase):
    BODY = {'points': [[stamp('2026-10-01'), 100000.0], [stamp('2026-10-31'), 103000.0]], 'change': 2000.0}
    CLOSES = {'2026-09-30': 500.0, '2026-10-01': 600.0, '2026-10-30': 630.0}
    TBILLS = [('2026-09-01', 0.04), ('2026-11-20', 0.04)]

    def test_the_account_spy_and_t_bills_over_the_same_first_and_last_days(self):
        v = book.range_benchmarks(self.BODY, self.CLOSES, self.TBILLS)
        self.assertEqual((v['change_return'], v['change_return_reason']), (0.02, None))  # the change already omits flows
        b = v['benchmarks']
        self.assertEqual((b['start'], b['end']), ('2026-10-01', '2026-10-31'))
        self.assertEqual((b['spy']['return'], b['spy']['start'], b['spy']['end'], b['spy']['reason']), (0.05, '2026-10-01', '2026-10-30', None))
        self.assertEqual((b['tbills']['return'], b['tbills']['days'], b['tbills']['reason']), (round(0.04 * 30 / 365, 6), 30, None))

    def test_missing_inputs_are_null_with_their_reason(self):
        v = book.range_benchmarks(self.BODY, {}, [])
        self.assertEqual(v['change_return'], 0.02)
        self.assertIsNone(v['benchmarks']['spy']['return'])
        self.assertIn('no SPY closes', v['benchmarks']['spy']['reason'])
        self.assertEqual((v['benchmarks']['tbills']['return'], v['benchmarks']['tbills']['reason']), (None, 'no DTB3 read yet by the drift job'))
        late = book.range_benchmarks(self.BODY, {'2026-10-20': 610.0, '2026-10-30': 630.0}, self.TBILLS)
        self.assertIsNone(late['benchmarks']['spy']['return'])
        self.assertIn('before 2026-10-01', late['benchmarks']['spy']['reason'])
        short = book.range_benchmarks({'points': [[stamp('2026-10-01'), 1.0]], 'change': None}, self.CLOSES, self.TBILLS)
        self.assertEqual((short['change_return'], short['benchmarks']['spy']['return']), (None, None))
        self.assertEqual(short['change_return_reason'], 'fewer than two daily points in the range')

    def test_the_total_route_serves_them_and_keeps_its_fields(self):
        alpaca = {'points': self.BODY['points']}
        with patch('marketdata.equity', return_value=alpaca), \
                patch.object(book, 'bars_view', return_value={'points': []}), \
                patch.object(service, '_public_stock_closes', return_value=self.CLOSES), \
                patch('lab.research.drift.cached', return_value=self.TBILLS):
            code, body = service.total_equity('ALL')
        self.assertEqual(code, 200)
        self.assertEqual(body['change'], 3000.0)  # total_view's own change, untouched
        self.assertEqual((body['change_return'], body['benchmarks']['spy']['return']), (0.03, 0.05))
        self.assertTrue({'points', 'markers', 'accounts', 'excluded', 'label', 'basis', 'first_at'} <= set(body))

    def test_the_alpaca_daily_route_serves_them_and_the_intraday_route_does_not(self):
        daily = {'period': 'ALL', 'timeframe': '1D', **self.BODY}
        with patch('marketdata.handle', return_value=(200, daily)), \
                patch.object(service, '_public_stock_closes', return_value=self.CLOSES), \
                patch('lab.research.drift.cached', return_value=self.TBILLS):
            code, body = service.market_response('/api/equity', 'period=ALL')
        self.assertEqual((code, body['change_return'], body['benchmarks']['tbills']['days']), (200, 0.02, 30))
        intraday = {'period': '1W', 'timeframe': '15Min', **self.BODY}
        with patch('marketdata.handle', return_value=(200, intraday)):
            self.assertNotIn('benchmarks', service.market_response('/api/equity', 'period=1W')[1])


TOML = 'holdout = ["{start}", "{end}"]\n[fixed]\n{fixed}\n'


class WhatsNext(unittest.TestCase):
    def tree(self, d: Path, specs: dict, results: tuple = ()) -> tuple:
        (d / 'experiments').mkdir()
        (d / 'results').mkdir()
        for name, (start, end, fixed) in specs.items():
            (d / 'experiments' / f'{name}.toml').write_text(TOML.format(start=start, end=end, fixed=fixed), encoding='utf-8')
        for name in results:
            (d / 'results' / f'{name}.json').write_text('{"verdict": "FAIL"}', encoding='utf-8')
        return d / 'experiments', d / 'results'

    def test_dates_come_from_the_tomls_soonest_first_and_decided_or_past_ones_drop_out(self):
        with tempfile.TemporaryDirectory() as d:
            exp, res = self.tree(Path(d), {
                'opens': ('2026-12-07', '2027-03-07', 'look_after = "2027-03-09"'),
                'closes': ('2026-10-15', '2027-06-22', ''),
                'look': ('2026-10-01', '2026-11-20', 'look_after = "2027-02-01"\nmust_look_by = "2027-04-30"'),
                'past': ('2018-01-01', '2026-09-24', ''),
                'decided': ('2026-10-26', '2027-10-29', '')}, results=('decided',))
            (exp / 'broken.toml').write_text('holdout = [', encoding='utf-8')
            v = research_dates.build(exp, res, '2026-11-25')
        self.assertEqual([(r['experiment'], r['next']['date'], r['next']['event'], r['phase']) for r in v['rows']],
                         [('opens', '2026-12-07', 'window opens', 'before window'),
                          ('look', '2027-02-01', 'one look', 'awaiting look'),
                          ('closes', '2027-06-22', 'window closes', 'in window')])
        self.assertEqual((v['count'], v['decided'], v['unreadable'], v['as_of']), (3, 1, ['broken'], '2026-11-25'))
        look = v['rows'][1]
        self.assertEqual((look['window'], look['look_after'], look['must_look_by']),
                         ({'start': '2026-10-01', 'end': '2026-11-20'}, '2027-02-01', '2027-04-30'))
        self.assertTrue(all(set(r) == {'experiment', 'window', 'look_after', 'must_look_by', 'next', 'phase'} for r in v['rows']))

    def test_the_real_tomls_give_the_dates_they_declare(self):
        v = research_dates.build(today='2026-11-25')
        by = {r['experiment']: r for r in v['rows']}
        self.assertEqual(by['kalshi-maker-queue-forward']['look_after'], '2027-03-22')
        self.assertEqual(by['perp-liquidation-reversion']['next'], {'date': '2026-12-07', 'event': 'window opens'})
        self.assertEqual(by['perp-funding-carry-hl1']['window']['end'], '2027-06-22')
        self.assertEqual(v['unreadable'], [])

    def test_research_serves_it_and_keeps_its_other_keys(self):
        netguard.reset()
        with patch('lab.desk.alphas.sleeve_specs', return_value={}), patch('lab.desk.alphas.killed_sleeves', return_value={}):
            body = service.research_view()
        self.assertTrue({'leaderboard', 'forecast_feed', 'whats_next'} <= set(body))
        self.assertGreater(body['whats_next']['count'], 0)
        with patch.object(research_dates, 'cached', side_effect=OSError('disk')), \
                patch('lab.desk.alphas.sleeve_specs', return_value={}), patch('lab.desk.alphas.killed_sleeves', return_value={}):
            failed = service.research_view()['whats_next']
        self.assertEqual((failed['rows'], failed['error']), (None, 'OSError: disk'))
        self.assertEqual(netguard.attempts(), [])


if __name__ == '__main__':
    unittest.main()
