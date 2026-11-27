"""Held positions' human names (user report 2026-10-10: "the first page doesn't even show the name of the assets that we
hold anymore"). The Desk's position rows carried only the ticker (``'name': p['symbol']`` in the pulse, nothing in
``positions_index``), so DBC, EFA, BMY and PEPE showed with no name.

Every Alpaca position row the Desk reads (``accounts.positions_index``, ``accounts.alpaca_positions``,
``/api/list?kind=positions`` and the pulse's ``positions``) now carries ``name``: a US equity's or ETF's from the asset
list the intel job already caches (``lab.desk.intel.listings``, at most one /v2/assets read a day), a coin's from
``lab.desk.intel.COIN_NAMES``; null when unknown, never the ticker. Serving names makes no broker call. No network: netguard
refuses it."""
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py
from lab.desk import intel  # noqa: E402
from tests import netguard  # noqa: E402
from tests.test_api_trims import _Service  # noqa: E402

netguard.install()

NOW = datetime(2026, 10, 10, 14, 0, tzinfo=timezone.utc)
ASSETS = [{'symbol': 'DBC', 'name': 'Invesco DB Commodity Index Tracking Fund', 'exchange': 'ARCA', 'status': 'active', 'tradable': True},
          {'symbol': 'BMY', 'name': 'Bristol-Myers Squibb Company Common Stock', 'exchange': 'NYSE', 'status': 'active', 'tradable': True},
          {'symbol': 'EFA', 'name': 'iShares MSCI EAFE ETF', 'exchange': 'ARCA', 'status': 'active', 'tradable': True},
          {'symbol': 'NONAME', 'name': '', 'exchange': 'NYSE', 'status': 'active', 'tradable': True}]


def row(symbol, cls='us_equity', pl=1.0):
    return {'symbol': symbol, 'asset_class': cls, 'side': 'long', 'qty': 1.0, 'market_value': 100.0, 'unrealized_pl': pl,
            'unrealized_intraday_pl': 0.5, 'current_price': 100.0, 'owners': ['etf-sma-trend']}


POSITIONS = [row('DBC', pl=5), row('BMY', pl=4), row('PEPEUSD', 'crypto', 3), row('ZZZZ', pl=2), row('NONAME', pl=1)]
WANT = {'DBC': 'Invesco DB Commodity Index Tracking Fund', 'BMY': 'Bristol-Myers Squibb Company', 'PEPEUSD': 'Pepe',
        'ZZZZ': None, 'NONAME': None}


class Cache(unittest.TestCase):
    """The intel asset cache keeps names, and an older cache kept without them is read again once."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        for p in (patch.object(intel, 'CACHE', Path(self.tmp.name)), patch.dict(intel._ASSETS, clear=True),
                  patch.object(intel, '_get', self.fake_get)):
            p.start()
            self.addCleanup(p.stop)

    def fake_get(self, url, headers=None, timeout=20):
        self.calls.append(url)
        assert url == intel.ASSETS_URL, url
        return ASSETS

    def test_names_are_kept_and_cleaned(self):
        amap, _ = intel.listings({}, NOW)
        self.assertEqual(amap['DBC']['name'], 'Invesco DB Commodity Index Tracking Fund')
        self.assertIsNone(amap['NONAME']['name'])  # a blank name is no name
        names = intel.asset_names()
        self.assertEqual(intel.asset_name('BMY', 'us_equity', names), 'Bristol-Myers Squibb Company')  # no share-class boilerplate
        self.assertIsNone(intel.asset_name('ZZZZ', 'us_equity', names))  # unknown: null, never the ticker
        self.assertIsNone(intel.asset_name('NONAME', 'us_equity', names))
        self.assertIsNone(intel.asset_name('', 'us_equity', names))
        intel._ASSETS.clear()  # a restart: the names come from the file, with no read
        self.assertEqual(intel.asset_names()['EFA'], 'iShares MSCI EAFE ETF')
        self.assertEqual(len(self.calls), 1)

    def test_a_cache_written_without_names_is_read_again_once(self):
        path = Path(self.tmp.name) / 'intel' / 'assets.json'
        path.parent.mkdir(parents=True)
        old = {a['symbol']: {'exchange': a['exchange'], 'status': a['status'], 'tradable': a['tradable']} for a in ASSETS}
        path.write_text(json.dumps({'at': NOW.timestamp() - 60, 'map': old}))
        self.assertEqual(intel.asset_names(), {})  # the old file: no names, and reading it calls nobody
        self.assertEqual(self.calls, [])
        amap, _ = intel.listings({}, NOW)  # fresh by age, but kept without names: read again
        self.assertEqual((len(self.calls), amap['DBC']['name']), (1, 'Invesco DB Commodity Index Tracking Fund'))
        intel.listings({}, NOW + timedelta(hours=1))
        self.assertEqual(len(self.calls), 1)  # then once a day again

    def test_coins_are_named_from_the_map(self):
        for sym in ('BTCUSD', 'BTC/USD', 'btc/usdt'):
            self.assertEqual(intel.asset_name(sym, 'crypto', {}), 'Bitcoin')
        self.assertEqual([intel.asset_name(s + 'USD', 'crypto', {}) for s in ('PEPE', 'SHIB', 'BONK', 'XTZ', 'BAT', 'AAVE', 'AVAX', 'DOT',
                                                                            'FIL', 'RENDER')],
                         ['Pepe', 'Shiba Inu', 'Bonk', 'Tezos', 'Basic Attention Token', 'Aave', 'Avalanche', 'Polkadot', 'Filecoin', 'Render'])
        self.assertIsNone(intel.asset_name('NOPECOINUSD', 'crypto', {}))

    def test_every_coin_in_the_experiments_universes_has_a_name(self):
        coins = set()
        for f in (ROOT / 'lab' / 'experiments').glob('*.toml'):
            coins |= set(re.findall(r'"([A-Z0-9]{2,10})/USDT?"', f.read_text()))
        self.assertTrue(coins)
        self.assertEqual(sorted(coins - set(intel.COIN_NAMES)), [])


class Served(_Service):
    """The Desk payloads serve the names, from the cache, with no broker call per request."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        for p in (patch.object(intel, 'CACHE', Path(self.tmp.name)), patch.dict(intel._ASSETS, clear=True),
                  patch.object(intel, '_get', self.fake_get)):
            self.stack.enter_context(p)
        intel.listings({}, NOW)  # the intel job's one daily read
        scheduler.JOBS['account']['value'] = {**scheduler.JOBS['account']['value'], 'positions': POSITIONS}

    def fake_get(self, url, headers=None, timeout=20):
        self.calls.append(url)
        assert url == intel.ASSETS_URL, url
        return ASSETS

    def test_desk_list_and_pulse_rows_carry_the_name(self):
        acc = service.desk()['accounts']
        self.assertEqual({r['symbol']: r['name'] for r in acc['positions_index']}, WANT)
        self.assertTrue(all('name' in r for r in acc['positions_index']))  # null is served, not left out
        self.assertEqual({r['symbol']: r['name'] for r in acc['alpaca_positions']}, {s: WANT[s] for s in [r['symbol'] for r in acc['alpaca_positions']]})
        rows, _ = service.list_source('positions', 50)
        self.assertEqual({r['symbol']: r['name'] for r in rows}, WANT)
        pulse = {p['symbol']: p['name'] for p in service.pulse()['positions'] if p['venue'] == 'alpaca'}
        self.assertEqual(pulse, WANT)  # before: the ticker as the name
        self.assertEqual(len(self.calls), 1)  # only the job's read: serving names calls no broker
        self.assertNotIn('name', POSITIONS[0])  # the account job's rows are not changed

    def test_no_asset_list_means_null_names_except_coins(self):
        intel._ASSETS.clear()
        with patch.object(intel, 'CACHE', Path(self.tmp.name) / 'empty'):
            acc = service.desk()['accounts']
        self.assertEqual({r['symbol']: r['name'] for r in acc['positions_index']},
                         {'DBC': None, 'BMY': None, 'PEPEUSD': 'Pepe', 'ZZZZ': None, 'NONAME': None})
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()
