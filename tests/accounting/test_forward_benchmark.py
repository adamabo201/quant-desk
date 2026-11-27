"""#775: synthetic dated epochs and read-only reference adapters; no outcome/provider reads."""
import ast
import copy
import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pandas as pd

from lab.accounting import fill_nav, forward_benchmark as fb
from lab.desk import risk

NOW = datetime(2026, 10, 9, 10, tzinfo=timezone.utc)
THROUGH = {'stocks': '2026-10-08', 'crypto': '2026-10-08'}
NAME = 'synthetic-sleeve'
DECLARED = {NAME: {'symbol': 'SPY', 'file_sha256': 'fixture-declaration', 'error': None}}


def row(day, nav=1.0, model=None, **extra):
    return {'id': str(day) + ':' + NAME, 'sleeve': NAME, 'date': day, 'session': 'open',
        'at': str(day) + 'T13:20:00+00:00', 'inception': '2026-10-05T13:20:00+00:00',
        'config': {'hash': 'fixture-config'}, 'status': 'inception' if day == '2026-10-05' else 'reconciled',
        'fill_nav': nav, 'model_nav': nav if model is None else model, 'capital_flow': 0,
        **extra}


def reference(**extra):
    return {'prices': {'2026-10-05': 100, '2026-10-06': 101, '2026-10-07': 102, '2026-10-08': 103},
            'provider': 'alpaca', 'feed': 'sip', 'quote_currency': 'USD', 'basis': 'price return', **extra}


def built(records=None, ref=None):
    return fb.build(records if records is not None else [row('2026-10-05'), row('2026-10-06', 1.04)],
                    DECLARED, {'SPY': ref or reference()}, NOW, THROUGH)


class DatedEpochs(unittest.TestCase):
    def test_dates_sessions_and_full_epoch_do_not_use_processing_time(self):
        records = [row('2026-10-05', at='2026-10-08T10:00:00Z'), row('2026-10-06', 1.04, at='2026-10-09T10:00:00Z')]
        epoch = fb.dated_points(records)[NAME]
        leg = fb.compare(epoch, reference(), 'fill', THROUGH['stocks'])
        self.assertEqual((leg['start'], leg['end']), ('2026-10-05', '2026-10-06'))
        self.assertAlmostEqual(leg['sleeve_return'], .04)
        self.assertAlmostEqual(leg['reference_return'], .01)
        self.assertIsNone(leg['difference_pp'])
        wrong = [dict(r, date=r['at'][:10]) for r in records]
        self.assertIsNone(fb.compare(fb.dated_points(wrong)[NAME], reference(), 'fill', THROUGH['stocks'])['difference_pp'])

    def test_history_parity_preserves_levels_but_not_its_truncation(self):
        records = [row((datetime(2024, 1, 1) + timedelta(days=i)).date().isoformat(), 1 + i / 10000, session='crypto',
                       status='inception' if i == 0 else 'reconciled') for i in range(450)]
        epoch = fb.dated_points(records)[NAME]
        old = fill_nav.history(records)[NAME]
        self.assertEqual(len(epoch['points']), 450)
        self.assertEqual(len(old['fill']), fill_nav.HISTORY_POINTS)
        self.assertEqual([[p['at'], p['fill']] for p in epoch['points']][-400:], old['fill'])

    def test_last_date_wins_but_a_new_config_never_splices_epochs(self):
        records = [row('2026-10-05'), row('2026-10-06', 1.1), row('2026-10-06', 1.2)]
        self.assertEqual([p['fill'] for p in fb.dated_points(records)[NAME]['points']], [1, 1.2])
        records.append(row('2026-10-07', .9, config={'hash': 'new-config'}))
        epoch = fb.dated_points(records)[NAME]
        self.assertEqual(epoch['config_hash'], 'new-config')
        self.assertEqual([p['date'] for p in epoch['points']], ['2026-10-07'])
        self.assertIsNone(epoch['inception_date'])

    def test_inception_coverage_is_not_inferred_from_first_retained_row(self):
        records = [row('2026-10-06'), row('2026-10-07', 1.04)]
        leg = fb.compare(fb.dated_points(records)[NAME], reference(), 'model', THROUGH['stocks'])
        self.assertEqual(leg['state'], 'partial')
        self.assertFalse(leg['inception_covered'])
        self.assertIn('inception', leg['reason'])

    def test_undated_records_and_interior_unavailable_remain_gaps(self):
        records = [row('2026-10-05'), row('2026-10-06', None, model=1.02, status='unavailable'),
                   row('2026-10-07', 1.04), row(None, at='2026-10-08T12:00:00Z')]
        epoch = fb.dated_points(records)[NAME]
        leg = fb.compare(epoch, reference(), 'fill', THROUGH['stocks'])
        self.assertEqual((leg['state'], leg['gaps']), ('partial', 2))
        self.assertEqual(len(epoch['points']), 3)

    def test_each_leg_has_own_anchors_and_no_cross_span_difference(self):
        records = [row('2026-10-05', None, model=1, status='inception'), row('2026-10-06', 1.01, model=1.02),
                   row('2026-10-07', 1.02, model=1.04)]
        value = built(records)
        summary = value['sleeves'][NAME]
        self.assertEqual(summary['fill']['start'], '2026-10-06')
        self.assertEqual(summary['model']['start'], '2026-10-05')
        self.assertIsNone(summary['fill_minus_model_pp'])
        self.assertAlmostEqual(summary['model']['sleeve_return'], .04)

    def test_nav_ratio_not_capital_flow_or_divergence(self):
        records = [row('2026-10-05', 1.5, model=2, divergence=9000, capital=100),
                   row('2026-10-06', 1.65, model=2.4, divergence=-9000, capital=10000, capital_flow=9900)]
        summary = built(records)['sleeves'][NAME]
        self.assertAlmostEqual(summary['fill']['sleeve_return'], .1)
        self.assertAlmostEqual(summary['model']['sleeve_return'], .2)
        self.assertAlmostEqual(summary['fill_minus_model_pp'], -10)

    def test_seeded_and_estimated_inputs_are_modelled_and_expired_orders_partial(self):
        records = [row('2026-10-05', reason='seeded from account positions'),
                   row('2026-10-06', 1.04, fee_basis=['schedule-25bp'], expired_orders=['opaque-fixture'])]
        summary = built(records)['sleeves'][NAME]
        self.assertEqual(summary['fill']['basis'], 'modelled')
        self.assertIn('expired orders', summary['fill']['reason'])

    def test_kill_ends_and_revival_starts_new_epoch(self):
        records = [row('2026-10-05'), row('2026-10-06', .8, killed=True, epoch_closed=True)]
        self.assertEqual(built(records)['sleeves'][NAME]['fill']['state'], 'ended')
        records.append(row('2026-10-07', 1, status='inception', inception='2026-10-07T13:20:00Z'))
        epoch = fb.dated_points(records)[NAME]
        self.assertIsNone(epoch['ended'])
        self.assertEqual(len(epoch['points']), 1)

    def test_explicit_venue_change_cannot_splice_demo_values(self):
        records = [row('2026-10-05'), row('2026-10-06', 1.04), row('2026-10-07', 5000, venue='bybit')]
        epoch = fb.dated_points(records)[NAME]
        self.assertIn('venue change', epoch['ended'])
        self.assertEqual([p['fill'] for p in epoch['points']], [1, 1.04])

    def test_early_threshold_is_only_126_observations(self):
        records = [row((datetime(2026, 1, 1) + timedelta(days=i)).date().isoformat(), 1 + i / 10000,
                       session='crypto', status='inception' if i == 0 else 'reconciled') for i in range(126)]
        prices = {r['date']: 100 for r in records}
        for count, expected in ((125, 'early'), (126, 'established')):
            leg = fb.compare(fb.dated_points(records[:count])[NAME], reference(prices=prices), 'fill', '2026-10-08')
            self.assertEqual(leg['maturity'], expected)

    def test_missing_failed_and_stale_sources_never_claim_returns(self):
        for status in ('missing', 'failed'):
            summary = built(ref=reference(prices={}, error='fixture outage', status=status))['sleeves'][NAME]
            self.assertEqual(summary['meta']['status'], status)
            self.assertIsNone(summary['fill']['sleeve_return'])
        value = fb.build([row('2026-09-01'), row('2026-09-02', 1.04)], DECLARED,
                         {'SPY': reference(prices={'2026-09-01': 100, '2026-09-02': 101})}, NOW, THROUGH)
        self.assertEqual(value['sleeves'][NAME]['meta']['status'], 'stale')
        self.assertIsNone(value['sleeves'][NAME]['fill']['sleeve_return'])

    def test_price_and_total_return_stay_distinct(self):
        ref = reference(prices={'2026-10-05': 100, '2026-10-06': 99},
                        secondary={'prices': {'2026-10-05': 100, '2026-10-06': 100}, 'basis': 'adjusted total-return proxy'})
        summary = built(ref=ref)['sleeves'][NAME]
        self.assertEqual(summary['fill']['reference_return'], -.01)
        self.assertEqual(summary['secondary']['return'], 0)
        self.assertIsNone(summary['fill']['difference_pp'])  # no durable sleeve mark provenance

    def test_unverified_epochs_never_subtract_even_if_a_row_claims_receipts(self):
        records = [row('2026-10-05', marks_basis={'status': 'receipted'}), row('2026-10-06', 1.04)]
        summary = built(records)['sleeves'][NAME]
        self.assertEqual(summary['basis_check'], 'unverified')
        self.assertEqual(summary['reference']['label'], 'reference context')
        for leg in ('model', 'fill'):
            self.assertIsNone(summary[leg]['difference_pp'])
            self.assertIn('recorded ' + leg + ' return', summary[leg]['label'])
            self.assertIn('dividends not credited', summary[leg]['label'])
            self.assertIn('ex-date drops booked at the open run', summary[leg]['label'])


class SourceAdapters(unittest.TestCase):
    def test_declaration_is_toml_only_and_hashes_exact_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / f'{NAME}.toml'
            content = b'benchmark = "SPY"\n'
            path.write_bytes(content)
            got = fb.declaration(NAME, d)
            self.assertEqual(got['symbol'], 'SPY')
            self.assertEqual(got['file_sha256'], hashlib.sha256(content).hexdigest())
            path.write_text('benchmark = "EW"\n')
            self.assertTrue(fb.declaration(NAME, d)['error'])
            self.assertTrue(fb.declaration('../private', d)['error'])
            self.assertTrue(fb.declaration('unknown', d)['error'])
        tree = ast.parse(Path(fb.__file__).read_text())
        imports = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertFalse({'registry', 'live', 'data'} & imports)
        self.assertNotIn('leaderboard', Path(fb.__file__).read_text())
        self.assertNotIn('lab/results', Path(fb.__file__).read_text())
        self.assertFalse(any(isinstance(n, ast.ImportFrom) and any(a.name in ('registry', 'data') for a in n.names)
                             for n in ast.walk(tree)))

    def test_split_only_sip_bounds_and_iex_partial(self):
        queries = []
        def fetch(url, headers):
            q = parse_qs(urlsplit(url).query); queries.append(q)
            if q['feed'] == ['sip']:
                raise OSError('synthetic SIP outage')
            return {'bars': {'SPY': [{'t': '2026-10-07T04:00:00Z', 'c': 100},
                                    {'t': '2026-10-08T04:00:00Z', 'c': 103},
                                    {'t': '2026-10-09T04:00:00Z', 'c': 104}]}}
        got = fb.price_reference('SPY', '2026-09-28T00:00:00Z', NOW, {'fixture': 'yes'}, fetch)
        self.assertEqual(got['feed'], 'iex')
        self.assertNotIn('2026-10-09', got['prices'])
        self.assertTrue(all(q['adjustment'] == ['split'] for q in queries))
        self.assertTrue(all(q['end'] == ['2026-10-09T09:45:00+00:00'] for q in queries))
        self.assertIn('IEX-only', fb.compare(fb.dated_points([row('2026-10-07'), row('2026-10-08')])[NAME],
                                          got, 'fill', THROUGH['stocks'])['reason'])

    def test_completed_boundaries_exclude_0012_utc_and_1605_et(self):
        self.assertEqual(risk.sessions_through(datetime(2026, 10, 9, 0, 12, tzinfo=timezone.utc))['crypto'], '2026-10-07')
        self.assertEqual(risk.sessions_through(datetime(2026, 10, 8, 20, 5, tzinfo=timezone.utc))['stocks'], '2026-10-07')
        records = [row('2026-10-07'), row('2026-10-08', 2)]
        got = fb.build(records, DECLARED, {'SPY': reference()}, NOW, {'stocks': '2026-10-07', 'crypto': '2026-10-07'})
        self.assertEqual(len(got['details'][NAME]['rows']), 1)

    def test_one_cache_read_requires_matching_receipt_and_preserves_quote(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'BTC-USD.parquet'
            pd.DataFrame({'close': [100, 101, 999]}, index=pd.to_datetime(['2026-10-05', '2026-10-06', '2026-10-09'])).to_parquet(path)
            raw = path.read_bytes()
            receipt = {'status': 'receipt', 'receipt': 'fixture', 'retrieved_at': '2026-10-09T09:00:00Z',
                       'source': {'key': 'binance', 'provider': 'binance', 'feed': 'spot klines 1d', 'quote_currency': 'USDT'}}
            with patch('lab.data.receipts._cache_provenance', return_value=receipt):
                got = fb.cached_reference('BTC/USD', d, NOW, THROUGH)
            self.assertEqual(got['quote_currency'], 'USDT')
            from lab.data import receipts as data_receipts
            self.assertEqual(got['cache_sha256'], data_receipts.frame_sha256(pd.read_parquet(path)))
            self.assertEqual(got['file_sha256'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(got['prices'], {'2026-10-05': 100, '2026-10-06': 101})
            self.assertEqual(path.read_bytes(), raw)
            with patch('lab.data.receipts._cache_provenance', return_value={'status': 'unknown'}):
                self.assertFalse(fb.cached_reference('BTC/USD', d, NOW, THROUGH)['prices'])

    def test_refresh_never_reads_outcomes_accounts_or_mutates_price_caches(self):
        from lab.data import loaders as data
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); (root / f'{NAME}.toml').write_text('benchmark = "SPY"\n')
            (root / fill_nav.LEDGER).write_text('\n'.join(json.dumps(r) for r in [row('2026-10-05'), row('2026-10-06', 1.04)]))
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            with patch.object(data, 'bars', side_effect=AssertionError('no data fetch')), \
                 patch.object(data, 'panel', side_effect=AssertionError('no panel')), \
                 patch.object(fb, 'price_reference', return_value=reference()) as adapter, \
                 patch.object(fb, 'cached_reference', return_value=reference()):
                got = fb.refresh(state_dir=root, experiments_dir=root, cache_dir=root, now=NOW, headers={})
            self.assertIn(NAME, got['sleeves'])
            self.assertEqual(adapter.call_args.args[1], '2026-09-28T00:00:00Z')
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, before)


class PrimaryWithoutProxy(unittest.TestCase):
    """Deploy review 2026-10-09-0836, risk 1: the SIP split-only price return is the comparator whatever the parquet
    cache holds. The cached adjusted total-return proxy is secondary context with its own status, never a gate."""

    def refreshed(self, cache=None, sip=True):
        """One unpatched refresh over a synthetic SPY epoch: real cache read, real price_reference, fixture fetch."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / f'{NAME}.toml').write_text('benchmark = "SPY"\n')
        (root / fill_nav.LEDGER).write_text('\n'.join(json.dumps(r) for r in [row('2026-10-05'), row('2026-10-06', 1.04)]))
        if cache is not None:
            cache(root / 'SPY.parquet')
        feeds = []
        def fetch(url, headers):
            feed = parse_qs(urlsplit(url).query)['feed'][0]; feeds.append(feed)
            if not sip:
                raise OSError(f'synthetic {feed} outage')
            return {'bars': {'SPY': [{'t': '2026-10-05T04:00:00Z', 'c': 100}, {'t': '2026-10-06T04:00:00Z', 'c': 101},
                                     {'t': '2026-10-07T04:00:00Z', 'c': 102}, {'t': '2026-10-08T04:00:00Z', 'c': 103}]}}
        got = fb.refresh(state_dir=root, experiments_dir=root, cache_dir=root, now=NOW, headers={'fixture': 'yes'}, fetch=fetch)
        return got['sleeves'][NAME], feeds

    @staticmethod
    def unreceipted(path):
        pd.DataFrame({'close': [100., 101.]}, index=pd.to_datetime(['2026-10-05', '2026-10-06'])).to_parquet(path)

    def assert_sip_served_without_proxy(self, summary, feeds, reason):
        self.assertEqual(feeds, ['sip'])
        self.assertEqual(summary['meta']['status'], 'ok')
        self.assertEqual(summary['reference']['feed'], 'sip')
        self.assertNotIn('error', summary['reference'])
        for leg in ('fill', 'model'):
            self.assertAlmostEqual(summary[leg]['reference_return'], .01)
            self.assertAlmostEqual(summary[leg]['sleeve_return'], .04)
            self.assertIsNone(summary[leg]['difference_pp'])
        self.assertEqual(summary['basis_check'], 'unverified')
        proxy = summary['secondary']
        self.assertIsNone(proxy['return'])
        self.assertEqual(proxy['error'], reason)
        self.assertEqual(proxy['status'], 'missing')
        self.assertEqual(proxy['basis'], 'adjusted total-return proxy')
        self.assertNotIn('prices', proxy)

    def test_spy_cache_missing_sip_available(self):
        summary, feeds = self.refreshed()
        self.assert_sip_served_without_proxy(summary, feeds, 'declared reference cache missing')

    def test_spy_cache_unreceipted_sip_available(self):
        summary, feeds = self.refreshed(cache=self.unreceipted)
        self.assert_sip_served_without_proxy(summary, feeds, 'cache adjustment/quote provenance unverified')
        self.assertTrue(summary['secondary']['cache_sha256'])  # the unverified frame stays identified

    def test_sip_and_cache_both_fail_unavailable_with_both_reasons(self):
        for cache, reason in ((None, 'declared reference cache missing'),
                              (self.unreceipted, 'cache adjustment/quote provenance unverified')):
            with self.subTest(cache=reason):
                summary, feeds = self.refreshed(cache=cache, sip=False)
                self.assertEqual(feeds, ['sip', 'iex'])
                self.assertEqual(summary['meta']['status'], 'failed')
                self.assertEqual(summary['meta']['reason'], 'reference market-data read failed')
                self.assertEqual((summary['reference']['sip_error'], summary['reference']['iex_error']), ('OSError', 'OSError'))
                for leg in ('fill', 'model'):
                    self.assertEqual(summary[leg]['state'], 'unavailable')
                    self.assertIsNone(summary[leg]['reference_return'])
                    self.assertIsNone(summary[leg]['sleeve_return'])
                    self.assertIsNone(summary[leg]['difference_pp'])
                self.assertEqual(summary['basis_check'], 'unverified')
                self.assertIsNone(summary['secondary']['return'])
                self.assertEqual(summary['secondary']['error'], reason)

    def test_a_proxy_error_never_yields_a_return_even_with_prices(self):
        ref = reference(secondary={'prices': {'2026-10-05': 100, '2026-10-06': 101}, 'error': 'fixture proxy failure',
                                   'status': 'failed'})
        summary = built(ref=ref)['sleeves'][NAME]
        self.assertIsNotNone(summary['fill']['reference_return'])
        self.assertIsNone(summary['secondary']['return'])
        self.assertEqual(summary['secondary']['status'], 'failed')

    def test_crypto_stays_cache_only(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / f'{NAME}.toml').write_text('benchmark = "BTC/USD"\n')
        (root / fill_nav.LEDGER).write_text('\n'.join(json.dumps(r) for r in
                                            [row('2026-10-05', session='crypto'), row('2026-10-06', 1.04, session='crypto')]))
        with patch.object(fb, 'price_reference', side_effect=AssertionError('crypto never reads stock bars')):
            summary = fb.refresh(state_dir=root, experiments_dir=root, cache_dir=root, now=NOW,
                                 headers={'fixture': 'yes'})['sleeves'][NAME]
        self.assertEqual(summary['meta']['reason'], 'declared reference cache missing')
        self.assertNotIn('secondary', summary)


class JobProjection(unittest.TestCase):
    def test_failed_and_unrun_jobs_null_every_figure_and_series(self):
        for job in ({}, {'value': built(), 'error': 'synthetic failure', 'ok_at': '2026-10-09T10:00:00Z'}):
            detail = fb.detail(job, NAME)
            self.assertIsNone(detail['summary']['fill']['sleeve_return'])
            self.assertIsNone(detail['summary']['model']['reference_return'])
            self.assertFalse(detail['series']['rows'])

    def test_restored_and_current_outcomes_are_distinct_and_detail_stable(self):
        value = built(); snapshot = copy.deepcopy(value)
        job = {'value': value, 'ok_at': '2026-10-09T10:00:00Z'}
        self.assertEqual(fb.detail(job, NAME, NOW), fb.detail(job, NAME, NOW + timedelta(seconds=30)))
        self.assertEqual(fb.view(job)[NAME]['job']['status'], 'current')
        job.update(restored={'ok_at': '2026-10-09T09:00:00Z'}, ok_at=None)
        self.assertEqual(fb.view(job)[NAME]['job'], {'status': 'restored', 'ok_at': '2026-10-09T09:00:00Z'})
        self.assertEqual(value, snapshot)
        self.assertIsNone(fb.detail(job, 'unknown'))

    def test_no_points_in_summary_and_no_freshness_forever(self):
        job = {'value': built(), 'ok_at': '2026-10-09T10:00:00Z'}
        summary = fb.view(job)[NAME]
        self.assertNotIn('rows', json.dumps(summary))
        self.assertNotIn('prices', json.dumps(summary))
        stale = fb.detail(job, NAME, NOW + timedelta(hours=3))
        self.assertEqual(stale['summary']['meta']['status'], 'stale')
        self.assertIsNone(stale['summary']['fill']['sleeve_return'])
        self.assertFalse(stale['series']['rows'])

    def test_source_failure_or_staleness_nulls_secondary_and_hides_detail(self):
        secondary = {'prices': {'2026-10-05': 100, '2026-10-06': 101}, 'basis': 'adjusted total-return proxy'}
        for status in ('missing', 'failed', 'stale'):
            ref = reference(secondary=secondary, error='fixture source failure', status=status)
            job = {'value': built(ref=ref), 'ok_at': '2026-10-09T10:00:00Z'}
            body = fb.detail(job, NAME, NOW)
            self.assertIsNone(body['summary']['secondary']['return'])
            self.assertIsNone(body['summary']['fill']['reference_return'])
            self.assertFalse(body['series']['rows'])
        job = {'value': built(ref=reference(secondary=secondary)), 'ok_at': '2026-10-09T10:00:00Z'}
        self.assertIsNone(fb.detail(job, NAME, NOW + timedelta(hours=3))['summary']['secondary']['return'])

    def test_summary_size_is_bounded_and_measured(self):
        size = len(json.dumps(fb.view({'value': built(), 'ok_at': '2026-10-09T10:00:00Z'})[NAME], separators=(',', ':')).encode())
        print(f'forward_benchmark synthetic summary: {size} bytes; no points')
        self.assertLess(size, 3000)


class MarkBasisCounterexample(unittest.TestCase):
    def test_no_ex_date_tracks_the_unadjusted_price_change(self):
        from lab.trading.live import track_sleeve
        nav, _ = track_sleeve({'nav': 1, 'peak': 1, 'capital': 100, 'shares': {'A': 1}, 'marks': {'A': 100}},
                             pd.Series({'A': 105.0}))
        self.assertAlmostEqual(nav, 1.05)

    def test_ex_date_open_anchor_does_not_match_same_date_raw_reference(self):
        from lab.trading.live import track_sleeve
        nav, _ = track_sleeve({'nav': 1, 'peak': 1, 'capital': 100, 'shares': {'A': 1}, 'marks': {'A': 100}},
                             pd.Series({'A': 99.0}))
        summary = built([row('2026-10-05'), row('2026-10-06', nav)],
                        reference(prices={'2026-10-05': 100, '2026-10-06': 100}))['sleeves'][NAME]
        self.assertAlmostEqual(summary['model']['sleeve_return'], -.01)
        self.assertEqual(summary['model']['reference_return'], 0)
        self.assertEqual(summary['basis_check'], 'unverified')
        self.assertIsNone(summary['model']['difference_pp'])

    def test_interior_ex_date_cancellation_depends_on_capital_and_holdings(self):
        from lab.trading.live import track_sleeve
        prev = {'nav': 1, 'peak': 1, 'capital': 100, 'shares': {'A': 1}, 'marks': {'A': 100}}
        interim, peak = track_sleeve(prev, pd.Series({'A': 99.0}))  # open ex-date vintage f=.99
        unchanged, _ = track_sleeve({**prev, 'nav': interim, 'peak': peak, 'marks': {'A': 99}}, pd.Series({'A': 100.0}))
        self_financing, _ = track_sleeve({**prev, 'nav': interim, 'peak': peak, 'capital': 99, 'marks': {'A': 99}},
                                        pd.Series({'A': 100.0}))
        rotated, _ = track_sleeve({**prev, 'nav': interim, 'peak': peak, 'shares': {'B': 1}, 'marks': {'B': 100}}, pd.Series({'B': 100.0}))
        self.assertAlmostEqual(unchanged, .9999)  # fixed allocation denominator does not telescope, even at fixed quantity
        self.assertAlmostEqual(self_financing, 1)  # cancellation needs both fixed holdings and this capital evolution
        self.assertAlmostEqual(rotated, .99)  # guarded clean endpoints do not repair the interior rebalance
        self.assertNotAlmostEqual(rotated, 1)  # true raw prices of both held assets never changed


class QARegression(unittest.TestCase):
    """Real recorder/index and same-book provenance regressions from the independent QA round."""

    def cache_fixture(self, symbol, equity_source='alpaca-sip'):
        from lab.data import receipts as rx
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = cache / (symbol.replace('/', '-') + '.parquet')
        frame = pd.DataFrame({'open': [100., 101.], 'high': [100., 101.], 'low': [100., 101.],
                              'close': [100., 101.], 'volume': [10., 11.]},
                             index=pd.DatetimeIndex(['2026-10-05', '2026-10-06'], name='date'))
        crypto = symbol.endswith('/USD')
        source, instrument = ('binance', 'BTCUSDT') if crypto else (equity_source, symbol)
        body = {'bars': {symbol: [{'t': '2026-10-05T00:00:00Z', 'c': 100},
                                  {'t': '2026-10-06T00:00:00Z', 'c': 101}]}}
        with patch.dict(os.environ, {'LAB_DATA_RECEIPTS': '1'}):
            with rx.recording(cache, symbol, path, True, crypto, 12, 2) as rec:
                rx.attempt(source, instrument)
                rx.page('https://fixture.invalid/bars', json.dumps(body).encode(), body)
                rec.fetched(frame)
                frame.to_parquet(path)
                rec.written()
        records = rx.read(cache / 'receipts', symbol=symbol, kind='bars')
        self.assertEqual(len(records), 1)
        receipt = records[0]
        pointer = json.loads((cache / 'receipts' / 'current' / (path.name + '.json')).read_text())
        self.assertEqual(pointer['output_sha256'], rx.frame_sha256(frame))
        self.assertEqual(pointer['receipt'], receipt['id'])
        self.assertNotEqual(pointer['output_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
        return cache, path, frame, receipt

    def test_real_retained_receipt_matches_decoded_frame_and_allows_spy_read(self):
        from lab.data import receipts as rx
        for symbol in ('SPY', 'BTC/USD'):
            with self.subTest(symbol=symbol):
                cache, path, frame, receipt = self.cache_fixture(symbol)
                before = path.read_bytes()
                got = fb.cached_reference(symbol, cache, NOW, THROUGH)
                self.assertEqual(got['prices'], {'2026-10-05': 100, '2026-10-06': 101})
                self.assertEqual(got['cache_sha256'], rx.frame_sha256(frame))
                self.assertEqual(got['file_sha256'], hashlib.sha256(before).hexdigest())
                self.assertEqual(got['receipt_status'], 'receipt')
                self.assertEqual(got['receipt'], receipt['id'])
                self.assertEqual(path.read_bytes(), before)
                if symbol == 'SPY':
                    (cache / f'{NAME}.toml').write_text('benchmark = "SPY"\n')
                    (cache / fill_nav.LEDGER).write_text('\n'.join(json.dumps(r) for r in [row('2026-10-05'), row('2026-10-06', 1.04)]))
                    with patch.object(fb, 'price_reference', return_value=reference()) as adapter:
                        result = fb.refresh(state_dir=cache, experiments_dir=cache, cache_dir=cache, now=NOW, headers={})
                    adapter.assert_called_once()
                    self.assertIsNotNone(result['sleeves'][NAME]['fill']['reference_return'])
                    self.assertEqual(result['sleeves'][NAME]['basis_check'], 'unverified')

    def test_both_alpaca_equity_feeds_are_accepted_reference_sources(self):
        for source in ('alpaca-sip', 'alpaca-iex'):   # SIP since #2465; IEX where Alpaca refuses SIP
            with self.subTest(source=source):
                cache, _, _, receipt = self.cache_fixture('SPY', source)
                got = fb.cached_reference('SPY', cache, NOW, THROUGH)
                self.assertEqual((got['prices'], got['receipt']), ({'2026-10-05': 100, '2026-10-06': 101}, receipt['id']))

    def test_real_rotated_receipt_is_explicitly_index_only_context(self):
        from lab.data import receipts as rx
        cache, path, frame, receipt = self.cache_fixture('BTC/USD')
        with patch.object(rx, 'LOG_SEGMENT_BYTES', 8000), patch.object(rx, 'LOG_SEGMENTS_KEPT', 1):
            for i in range(12):
                rx.append(cache / 'receipts', {'kind': 'bars', 'symbol': 'OTHER', 'n': i, 'pad': 'x' * 1500})
        self.assertFalse(rx.in_log(cache / 'receipts', receipt['id']))
        got = fb.cached_reference('BTC/USD', cache, NOW, THROUGH)
        self.assertEqual(got['prices'], {'2026-10-05': 100, '2026-10-06': 101})
        self.assertEqual(got['receipt_status'], 'receipt_rotated')
        self.assertIn('only the index entry remains', got['provenance_reason'])
        self.assertEqual(got['cache_sha256'], rx.frame_sha256(frame))
        self.assertEqual(got['quote_currency'], 'USDT')

    def test_real_receipt_never_certifies_modified_frame(self):
        cache, path, frame, _ = self.cache_fixture('SPY')
        frame.loc[pd.Timestamp('2026-10-06'), 'close'] = 999
        frame.to_parquet(path)
        got = fb.cached_reference('SPY', cache, NOW, THROUGH)
        self.assertFalse(got['prices'])
        self.assertEqual(got['status'], 'missing')

    def test_seeded_book_provenance_survives_same_inception_config_partition(self):
        records = [row('2026-10-05', reason='seeded from account positions pro rata by targets'),
                   row('2026-10-06', 1.01), row('2026-10-07', 1.02, config={'hash': 'new-config'}),
                   row('2026-10-08', 1.03, config={'hash': 'new-config'})]
        summary = built(records)['sleeves'][NAME]
        self.assertEqual(summary['epoch']['config_hash'], 'new-config')
        self.assertEqual(summary['fill']['basis'], 'modelled')
        self.assertIn('seeded', summary['fill']['basis_reason'])

    def test_estimated_fees_survive_same_inception_config_partition(self):
        records = [row('2026-10-05', reason='new sleeve, starts flat'),
                   row('2026-10-06', 1.01, fee_basis=['schedule-25bp']),
                   row('2026-10-07', 1.02, config={'hash': 'new-config'}),
                   row('2026-10-08', 1.03, config={'hash': 'new-config'})]
        summary = built(records)['sleeves'][NAME]
        self.assertEqual(summary['fill']['basis'], 'modelled')
        self.assertIn('estimated fees', summary['fill']['basis_reason'])

    def test_missing_inception_cannot_default_to_broker_confirmed(self):
        summary = built([row('2026-10-06', 1.01), row('2026-10-07', 1.02)])['sleeves'][NAME]
        self.assertEqual(summary['fill']['basis'], 'modelled')
        self.assertIn('inception', summary['fill']['basis_reason'])

    def test_known_flat_book_stays_confirmed_and_new_inception_clears_old_estimates(self):
        clean = [row('2026-10-05', reason='new sleeve, starts flat'),
                 row('2026-10-06', 1.01, config={'hash': 'new-config'}),
                 row('2026-10-07', 1.02, config={'hash': 'new-config'})]
        self.assertEqual(built(clean)['sleeves'][NAME]['fill']['basis'], 'broker-confirmed')
        prior = [row('2026-10-05', reason='seeded from account positions', fee_basis=['schedule-25bp'])]
        revived = [row('2026-10-07', 1, status='inception', reason='new sleeve, starts flat',
                       inception='2026-10-07T13:20:00Z'),
                   row('2026-10-08', 1.01, inception='2026-10-07T13:20:00Z')]
        summary = built(prior + revived)['sleeves'][NAME]
        self.assertEqual(summary['fill']['basis'], 'broker-confirmed')
        self.assertIsNone(summary['fill']['basis_reason'])


if __name__ == '__main__':
    unittest.main()
