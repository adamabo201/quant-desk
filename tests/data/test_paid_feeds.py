"""The paid feeds (lab.data.paid_feeds): idle without a key, documented response shapes parsed, the key never in an error,
and the CoinGlass or Coinalyze readings in the sentiment read. The network is never touched.

The Coinalyze fixtures (tests/fixtures/coinalyze) follow the schemas of its OpenAPI spec (api.coinalyze.net/v1/doc,
read 2026-11-13); they are not recordings, since no key existed yet. Replace them with a scrubbed recording from the
first ``python -m lab.data.paid_feeds --check`` after the key is set (#2473)."""
import io
import json
import os
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

from lab.data import paid_feeds
from lab.desk import sentiment


def days(n, start=date(2025, 6, 1)):
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


class NoKey(unittest.TestCase):
    def test_without_keys_nothing_is_fetched(self):
        with patch.dict(os.environ, {'COINGLASS_API_KEY': '', 'FMP_API_KEY': ''}), \
                patch.object(paid_feeds, '_get', side_effect=AssertionError('fetched')):
            self.assertEqual(paid_feeds.coinglass('BTC'), {'status': 'no_key'})
            e = paid_feeds.earnings('amat, nvda')
            self.assertEqual((e['status'], e['reports']), ('no_key', {}))
            self.assertIn('unconfirmed', e['note'])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(paid_feeds.check(), 0)


class Parsers(unittest.TestCase):
    def test_open_interest_rows_by_day(self):
        body = {'code': '0', 'data': [{'time': 1760400000000, 'open': '1', 'high': 2, 'low': 1, 'close': '5.5e10'},
                                      {'time': 1760313600, 'close': 5e10}, {'time': None, 'close': 1}]}
        self.assertEqual(paid_feeds.parse_open_interest(body), [('2025-10-13', 5e10), ('2025-10-14', 5.5e10)])
        self.assertEqual(paid_feeds.parse_open_interest(None), [])

    def test_liquidation_rows_accept_the_documented_names(self):
        body = {'data': [{'time': 1760400000000, 'aggregated_long_liquidation_usd': 3e7, 'aggregated_short_liquidation_usd': 1e7},
                         {'time': 1760313600000, 'long_liquidation_usd': 1, 'short_liquidation_usd': 2},
                         {'time': 1760227200000, 'aggregated_long_liquidation_usd': 1}]}
        self.assertEqual(paid_feeds.parse_liquidations(body), [('2025-10-13', 1.0, 2.0), ('2025-10-14', 3e7, 1e7)])

    def test_earnings_keeps_each_symbols_next_report(self):
        today = date.today()
        rows = [{'symbol': 'AMAT', 'date': (today + timedelta(days=20)).isoformat(), 'epsEstimated': 2.3, 'time': 'amc'},
                {'symbol': 'AMAT', 'date': (today + timedelta(days=110)).isoformat()},
                {'symbol': 'NVDA', 'date': (today - timedelta(days=3)).isoformat()},
                {'symbol': 'MSFT', 'date': (today + timedelta(days=5)).isoformat()}]
        out = paid_feeds.parse_earnings(rows, {'AMAT', 'NVDA'})
        self.assertEqual(list(out), ['AMAT'])
        self.assertEqual((out['AMAT']['eps_estimate'], out['AMAT']['timing']), (2.3, 'amc'))

    def test_an_earnings_error_never_carries_the_key(self):
        secret = 'k' * 32
        with patch.dict(os.environ, {'FMP_API_KEY': secret}), patch.dict(paid_feeds._CACHE, clear=True), \
                patch.object(paid_feeds, '_get', side_effect=OSError(f'boom apikey={secret}')):
            e = paid_feeds.earnings('AMAT')
        self.assertEqual(e['status'], 'error')
        self.assertNotIn(secret, str(e))

    def test_fmp_plan_restriction_dict_is_reported_as_restricted(self):
        with patch.dict(os.environ, {'FMP_API_KEY': 'fmp_test'}), patch.dict(paid_feeds._CACHE, clear=True), \
                patch.object(paid_feeds, '_get', return_value={'Error Message': 'Special Endpoint: This endpoint is not available for your subscription.'}):
            e = paid_feeds.earnings('AMAT')
        self.assertEqual(e['status'], 'restricted')
        self.assertIn('Special Endpoint', e['note'])

    def test_a_coinglass_error_code_is_reported(self):
        with patch.dict(os.environ, {'COINGLASS_API_KEY': 'x'}), patch.dict(paid_feeds._CACHE, clear=True), \
                patch.object(paid_feeds, '_get', return_value={'code': '401', 'msg': 'plan'}):
            r = paid_feeds.coinglass('BTC')
        self.assertEqual(r['status'], 'error')
        self.assertIn('401', r['error'])


class CoinGlassReadings(unittest.TestCase):
    def test_open_interest_piling_in_reads_greed(self):
        vals = [5e10 * (1 + 0.02 * np.sin(i / 9)) for i in range(400)] + [5e10 * 1.3 ** (i / 7) for i in range(1, 8)]
        r = sentiment.open_interest_reading(list(zip(days(len(vals)), vals)), 'BTC')
        self.assertEqual((r['key'], r['lean'], r['tier']), ('btc_oi', 'greed', 2))
        self.assertIn('leverage is piling in', r['why'])
        self.assertIsNotNone(r['change_1d'])
        self.assertIsNone(sentiment.open_interest_reading([], 'BTC'))
        self.assertEqual(sentiment.open_interest_reading(list(zip(days(20), vals[:20])), 'BTC')['status'], 'missing')

    def test_longs_forced_out_read_fear(self):
        rows = [(d, 1e7 * (1 + 0.3 * np.sin(i / 5)), 1e7) for i, d in enumerate(days(400))]
        rows += [(d, 9e8, 1e7) for d in days(7, date(2026, 7, 6))]
        r = sentiment.liquidation_reading(rows, 'BTC')
        self.assertEqual(r['lean'], 'fear')
        self.assertIn('a flush', r['why'])

    def test_the_read_adds_them_only_with_the_feed(self):
        keys = lambda h: [r['key'] for r in sentiment.read([], None, {}, h)['crypto']['readings']]
        self.assertNotIn('btc_oi', keys({}))
        vals = [5e10] * 100
        self.assertIn('btc_oi', keys({'positioning_btc': {'open_interest': list(zip(days(100), vals)), 'liquidations': []}}))


CZ = Path(__file__).resolve().parents[1] / 'fixtures' / 'coinalyze'
SECRET = 'cz' * 16


def cz(name):
    return json.loads((CZ / name).read_text())


def fake_coinalyze(calls):
    """A ``paid_feeds._get`` that answers each Coinalyze path with its fixture and records (url, headers)."""
    files = {'/exchanges': 'exchanges.json', '/future-markets': 'future_markets.json',
             '/open-interest-history': 'open_interest_history.json', '/liquidation-history': 'liquidation_history.json'}

    def get(url, headers=None):
        calls.append((url, headers))
        return cz(files[urllib.parse.urlsplit(url).path.removeprefix('/v1')])
    return get


class Coinalyze(unittest.TestCase):
    def test_without_its_key_nothing_is_fetched(self):
        with patch.dict(os.environ, {'COINALYZE_API_KEY': '', 'CRYPTO_POSITIONING_SOURCE': 'coinalyze'}), \
                patch.object(paid_feeds, '_get', side_effect=AssertionError('fetched')):
            self.assertEqual(paid_feeds.coinalyze('BTC'), {'status': 'no_key'})
            self.assertEqual(paid_feeds.positioning('BTC'), {'status': 'no_key', 'source': 'coinalyze'})

    def test_markets_are_the_coins_perpetuals_on_the_listed_exchanges(self):
        symbols, dropped = paid_feeds.select_markets(cz('exchanges.json'), cz('future_markets.json'), 'BTC')
        # BitMEX and Deribit are not on EXCHANGES, the dated future and ETH are not BTC perpetuals; Gate.io is Gate
        self.assertEqual(symbols, ['BTCUSDT_PERP.A', 'BTCUSD_PERP.A', 'BTCUSDT_PERP.3', 'BTCUSDT.6', 'BTC_USDT.Y'])
        self.assertEqual(dropped, 0)
        with patch.object(paid_feeds, 'COINALYZE_MAX_MARKETS', 2):
            self.assertEqual(paid_feeds.select_markets(cz('exchanges.json'), cz('future_markets.json'), 'BTC'),
                             (['BTCUSDT_PERP.A', 'BTCUSD_PERP.A'], 3))
        self.assertEqual(paid_feeds.select_markets({'message': 'x'}, None, 'BTC'), ([], 0))

    def test_open_interest_is_summed_and_a_missing_venue_day_is_a_gap_not_a_drop(self):
        rows, gaps = paid_feeds.parse_coinalyze_open_interest(cz('open_interest_history.json'))
        # OKX has no row on 2025-11-11 after starting on the 10th: that day is dropped, never summed without it;
        # Gate starts on the 12th and counts from then
        self.assertEqual([d for d, _ in rows], ['2025-11-10', '2025-11-12', '2025-11-13'])
        for (_, got), want in zip(rows, (12.75e9, 13.90e9, 14.07e9)):
            self.assertAlmostEqual(got, want, delta=1)
        self.assertEqual(gaps, 1)
        self.assertEqual(paid_feeds.parse_coinalyze_open_interest({'message': 'Invalid/Missing API key'}), ([], 0))

    def test_liquidations_are_summed_by_day(self):
        self.assertEqual(paid_feeds.parse_coinalyze_liquidations(cz('liquidation_history.json')),
                         [('2025-11-10', 5.0e7, 1.5e7), ('2025-11-11', 2.0e6, 9.5e6), ('2025-11-13', 6.0e6, 6.0e6)])

    def test_a_keyed_load_asks_for_daily_usd_history_with_the_key_in_a_header(self):
        calls = []
        with patch.dict(os.environ, {'COINALYZE_API_KEY': SECRET}), patch.dict(paid_feeds._CACHE, clear=True), \
                patch.object(paid_feeds, '_get', side_effect=fake_coinalyze(calls)):
            r = paid_feeds.coinalyze('BTC', now=1763000000)
            self.assertIs(paid_feeds.coinalyze('BTC'), r)  # cached: one load per TTL
        self.assertEqual((r['status'], r['error'], r['gap_days'], r['dropped']), ('ok', None, 1, 0))
        self.assertEqual(r['markets'][0], 'BTCUSDT_PERP.A')
        self.assertEqual(r['open_interest'][-1][0], '2025-11-13')
        self.assertEqual(len(calls), 4)
        for url, headers in calls:
            self.assertNotIn(SECRET, url)
            self.assertEqual(headers, {'api_key': SECRET})
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[2][0]).query)
        self.assertEqual((q['interval'], q['convert_to_usd'], q['to']), (['daily'], ['true'], ['1763000000']))
        self.assertEqual(int(q['from'][0]), 1763000000 - paid_feeds.HISTORY_DAYS * 86400)
        self.assertEqual(q['symbols'][0].split(','), r['markets'])

    def test_a_rate_limit_is_an_error_with_its_wait_never_an_empty_ok(self):
        err = urllib.error.HTTPError('https://api.coinalyze.net/v1/exchanges', 429, 'Too Many Requests',
                                     {'Retry-After': '7'}, None)
        with patch.dict(os.environ, {'COINALYZE_API_KEY': SECRET}), patch.dict(paid_feeds._CACHE, clear=True), \
                patch.object(paid_feeds, '_get', side_effect=err):
            r = paid_feeds.coinalyze('BTC')
        self.assertEqual(r['status'], 'error')
        self.assertIn('HTTP 429, retry after 7s', r['error'])
        self.assertNotIn(SECRET, str(r))

    def test_no_market_found_is_an_error(self):
        with patch.dict(os.environ, {'COINALYZE_API_KEY': SECRET}), patch.dict(paid_feeds._CACHE, clear=True), \
                patch.object(paid_feeds, '_get', return_value=[]):
            r = paid_feeds.coinalyze('BTC')
        self.assertEqual(r['status'], 'error')
        self.assertIn('no BTC perpetual market', r['error'])


class Positioning(unittest.TestCase):
    def test_coinglass_is_the_default_and_coinalyze_serves_when_chosen(self):
        with patch.dict(os.environ, {'CRYPTO_POSITIONING_SOURCE': ''}), \
                patch.object(paid_feeds, 'coinglass', return_value={'status': 'ok'}) as cg, \
                patch.object(paid_feeds, 'coinalyze', side_effect=AssertionError('coinalyze read')):
            self.assertEqual(paid_feeds.positioning('BTC'), {'status': 'ok', 'source': 'coinglass'})
        cg.assert_called_once_with('BTC')
        with patch.dict(os.environ, {'CRYPTO_POSITIONING_SOURCE': ' Coinalyze '}), \
                patch.object(paid_feeds, 'coinglass', side_effect=AssertionError('coinglass read')), \
                patch.object(paid_feeds, 'coinalyze', return_value={'status': 'ok'}):
            self.assertEqual(paid_feeds.positioning('BTC')['source'], 'coinalyze')

    def test_an_unknown_source_is_an_error_not_a_silent_switch(self):
        with patch.dict(os.environ, {'CRYPTO_POSITIONING_SOURCE': 'coinglas'}), \
                patch.object(paid_feeds, '_get', side_effect=AssertionError('fetched')):
            r = paid_feeds.positioning('BTC')
        self.assertEqual((r['status'], r['source'], r['open_interest']), ('error', 'coinglas', []))
        self.assertIn('not one of coinglass, coinalyze', r['error'])

    def test_the_read_names_the_feed_that_served_and_the_rows_date(self):
        vals = [5e10 * (1 + 0.02 * np.sin(i / 9)) for i in range(120)]
        liq = [(d, 1e7 * (1 + 0.5 * np.sin(i / 4)), 2e7) for i, d in enumerate(days(120))]
        h = {'positioning_btc': {'source': 'coinalyze', 'open_interest': list(zip(days(120), vals)), 'liquidations': liq}}
        rs = {r['key']: r for r in sentiment.read([], None, {}, h)['crypto']['readings']}
        for k in ('btc_oi', 'btc_liquidations'):
            self.assertEqual((rs[k]['source'], rs[k]['tier'], rs[k]['status']), ('coinalyze', 2, 'ok'))
            self.assertEqual(rs[k]['as_of'], days(120)[-1])  # the newest row's day, never the fetch time

    def test_load_history_names_a_failed_feed_and_skips_an_unkeyed_one(self):
        from lab.data import loaders
        failed = {'status': 'error', 'source': 'coinalyze', 'open_interest': [], 'liquidations': [], 'error': 'HTTP 500'}
        with patch.object(loaders, 'bars', side_effect=OSError('offline')), \
                patch.object(loaders, 'funding', side_effect=OSError('offline')):
            with patch.object(paid_feeds, 'positioning', return_value=failed):
                h = sentiment.load_history()
            self.assertEqual((h['errors']['coinalyze'], h['positioning_btc']['status']), ('HTTP 500', 'error'))
            with patch.object(paid_feeds, 'positioning', return_value={'status': 'no_key', 'source': 'coinglass'}):
                h = sentiment.load_history()
            self.assertNotIn('positioning_btc', h)
            self.assertNotIn('coinglass', h['errors'])


class Change(unittest.TestCase):
    def test_mood_serves_the_change_and_yesterdays_stance(self):
        xs = [15 + 3 * np.sin(i / 9) for i in range(299)] + [10.0, 9.5]
        ts = [0.9 + 0.04 * np.sin(i / 7) for i in range(299)] + [0.8, 0.79]
        m = sentiment.mood(sentiment.read([], {'series': xs, 'term_series': ts}, {}, {}))
        vix = next(d for d in m['drivers'] if d['id'] == 'vix')
        self.assertAlmostEqual(vix['change_1d'], -0.5)
        self.assertEqual((m['stance'], m['change']), ('risk_on', 'risk_on'))


if __name__ == '__main__':
    unittest.main()
