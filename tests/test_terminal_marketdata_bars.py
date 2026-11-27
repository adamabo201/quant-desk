"""Chart bars on the signals' feed (expert critique round 3, rank 18: R3-TV-08). terminal/marketdata.py requested every
stock timeframe with ``feed=iex&adjustment=split``, while the signals read SIP daily bars adjusted for splits and
dividends (lab/desk/regime.py, lab/trading/live.py), so a rule level drawn on a daily chart was measured on other closes. Daily (and
weekly) stock bars now request SIP with ``adjustment=all``, ending 15 minutes back (Alpaca's basic plan refuses newer SIP
data), fall back to IEX with the same adjustment when SIP fails, and say which feed answered. Intraday is unchanged.

The response is ``tests/fixtures/alpaca/stock_bars_1day_sip.json``, one recorded exchange (review of #731): the request
``bars()`` builds for SPY, 1Day, limit 10 with the clock at 2026-10-08 19:27:12 UTC, sent once with staging's market-data
key (GET only; the key is not stored), and Alpaca's answer: status 200, its request id, and the body as received, ``n``
and ``vw`` included. The tests run on that clock, so the request the code builds here is the recorded one. No network:
``fetch_json`` is replaced, and ``urlopen`` refuses."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
import sys
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'terminal') not in sys.path:
    sys.path.insert(0, str(ROOT / 'terminal'))
import marketdata  # noqa: E402  terminal/marketdata.py

# One recorded GET /v2/stocks/bars exchange (see the module docstring)
EXCHANGE = json.loads((ROOT / 'tests' / 'fixtures' / 'alpaca' / 'stock_bars_1day_sip.json').read_text())
RESPONSE = EXCHANGE['response']
KEYS = {'ALPACA_DATA_KEY': '', 'ALPACA_DATA_SECRET': '', 'ALPACA_STRATEGY_KEY': 'PKTEST', 'ALPACA_STRATEGY_SECRET': 'test-secret',
        'STAGING': ''}  # test values
NOW = datetime(2026, 10, 8, 19, 27, 12, tzinfo=timezone.utc).timestamp()  # the recording's clock (``recorded_at``)


def refuse(*a, **k):
    raise AssertionError('a test request left the process')


class ChartBars(unittest.TestCase):
    def setUp(self):
        self.calls, self.urls, self.sip_error, self.response = [], [], None, RESPONSE
        for p in (patch.dict(os.environ, KEYS), patch('urllib.request.urlopen', side_effect=refuse),
                  patch.object(marketdata, 'fetch_json', side_effect=self.fetch), patch.dict(marketdata._cache, clear=True),
                  patch.object(marketdata.time, 'time', return_value=NOW)):
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, url, headers=None, timeout=10):
        path, query = url.split('?', 1)
        q = dict(urllib.parse.parse_qsl(query))
        self.calls.append((path, q))
        self.urls.append(url)
        if path.endswith('/v2/stocks/bars') and q.get('feed') == 'sip' and self.sip_error:
            raise self.sip_error
        return self.response if path.endswith('/v2/stocks/bars') else {'bars': {}}

    def bars(self, query):
        status, body = marketdata.handle('/api/bars', query)
        self.assertEqual(status, 200, body)
        return body

    def test_the_response_is_one_recorded_exchange_for_the_request_this_code_sends(self):
        """The fixture is one recorded exchange (review of #731): at the recording's clock the code builds the recorded URL
        byte for byte, and the file records a 200 with Alpaca's request id. The last check claims only this: the stored
        body's compact JSON matches the length and SHA-256 recorded beside it in the same file. Both sit in the fixture, so
        an edit that recomputes them passes too (#735): the check catches an accidental edit, not a deliberate one."""
        self.assertEqual(EXCHANGE.get('recorded_at'), '2026-10-08T19:27:12Z')
        self.bars('symbol=SPY&tf=1Day&limit=10')
        (url,) = self.urls
        self.assertEqual(EXCHANGE.get('request'), {'method': 'GET', 'url': url})
        self.assertEqual(EXCHANGE.get('status'), 200)
        self.assertRegex(EXCHANGE.get('request_id') or '', r'^[0-9a-f]{32}$')
        raw = json.dumps(RESPONSE, separators=(',', ':'), ensure_ascii=False).encode()
        self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), (EXCHANGE.get('response_bytes'), EXCHANGE.get('response_sha256')))

    def test_daily_stock_bars_come_from_sip_all_adjusted_and_15_minutes_back(self):
        body = self.bars('symbol=SPY&tf=1Day&limit=10')
        (path, q), = self.calls
        self.assertEqual(path, 'https://data.alpaca.markets/v2/stocks/bars')
        self.assertEqual((q['feed'], q['adjustment'], q['timeframe'], q['sort']), ('sip', 'all', '1Day', 'desc'))
        self.assertEqual(q['end'], '2026-10-08T19:12:12Z')  # now - 15 min
        self.assertEqual((body['feed_id'], body['adjustment'], body['basis'], body['end']), ('sip', 'all', 'total', '2026-10-08T19:12:12Z'))
        self.assertEqual(body['feed'], 'Alpaca SIP (consolidated US tape) through 15 min ago, split and dividend adjusted')
        self.assertNotIn('fallback', body)
        # the recorded response, newest first, served oldest first; the newest bar is 2026-10-08's session through ``end``
        self.assertEqual([b['c'] for b in body['bars']], [771.35, 765.61, 764.2, 762.63, 763.99, 769.64, 774.83, 779.09, 777.22, 773.86])
        first = int(datetime(2026, 9, 25, 4, tzinfo=timezone.utc).timestamp())  # the session's New York midnight
        self.assertEqual(body['bars'][0], {'t': first, 'o': 768.78, 'h': 772.28, 'l': 766.29, 'c': 771.35, 'v': 36735822.0})
        self.assertEqual(self.bars('symbol=SPY&tf=1Week&limit=52')['feed_id'], 'sip')  # weekly bars too

    def test_the_fields_alpaca_also_sends_change_nothing(self):
        """The recorded bars also carry each bar's trade count ``n`` and volume-weighted price ``vw``, and a response may
        carry a field added later: the chart reads t, o, h, l, c and v only, so the bars are the same without them."""
        rows = RESPONSE['bars']['SPY']
        self.assertTrue(rows and all({'n', 'vw'} <= set(b) for b in rows), 'the recorded bars carry n and vw')
        full = self.bars('symbol=SPY&tf=1Day&limit=10')['bars']
        self.response = {**RESPONSE, 'bars': {'SPY': [{**{k: v for k, v in b.items() if k not in ('n', 'vw')}, 'x_later': 'ignored'}
                                                      for b in rows]}}
        marketdata._cache.clear()
        plain = self.bars('symbol=SPY&tf=1Day&limit=10')['bars']
        self.assertEqual(plain, full)
        self.assertEqual(set(full[0]), {'t', 'o', 'h', 'l', 'c', 'v'})

    def test_sip_refused_falls_back_to_iex_with_the_same_adjustment_and_says_so(self):
        self.sip_error = urllib.error.HTTPError('https://data.alpaca.markets/v2/stocks/bars?feed=sip', 403,
                                                'subscription does not permit querying recent SIP data', {}, None)
        body = self.bars('symbol=SPY&tf=1Day&limit=365')
        self.assertEqual([(q['feed'], q['adjustment'], 'end' in q) for _, q in self.calls], [('sip', 'all', True), ('iex', 'all', False)])
        self.assertEqual((body['feed_id'], body['adjustment'], body['fallback']), ('iex', 'all', {'from': 'sip', 'error': 'HTTP 403'}))
        self.assertEqual(body['feed'], 'Alpaca IEX (a subset of US volume) (SIP unavailable: HTTP 403), split and dividend adjusted')
        self.assertNotIn('end', body)
        self.assertEqual(len(body['bars']), len(RESPONSE['bars']['SPY']))

    def test_both_feeds_failing_is_an_upstream_error(self):
        self.sip_error = urllib.error.URLError('down')

        def fetch(url, headers=None, timeout=10):
            raise urllib.error.URLError('down')
        with patch.object(marketdata, 'fetch_json', side_effect=fetch):
            status, body = marketdata.handle('/api/bars', 'symbol=SPY&tf=1Day&limit=365')
        self.assertEqual((status, body['error']), (502, 'upstream_error'))

    def test_intraday_and_crypto_requests_are_unchanged(self):
        body = self.bars('symbol=SPY&tf=1Hour&limit=300')
        (_, q), = self.calls
        self.assertEqual((q['feed'], q['adjustment']), ('iex', 'split'))
        self.assertNotIn('end', q)
        self.assertEqual((body['feed'], body['feed_id'], body['adjustment'], body['basis']),
                         ('Alpaca IEX (a subset of US volume)', 'iex', 'split', 'price'))
        crypto = self.bars('symbol=BTC/USD&tf=1Day&limit=365')
        path, q = self.calls[-1]
        self.assertEqual(path, 'https://data.alpaca.markets/v1beta3/crypto/us/bars')
        self.assertNotIn('feed', q)
        self.assertEqual((crypto['feed'], crypto['feed_id'], crypto['adjustment'], crypto['basis']), ('Alpaca crypto (US)', 'crypto', None, 'price'))


if __name__ == '__main__':
    unittest.main()
