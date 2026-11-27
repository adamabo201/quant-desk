"""GET /api/lookup (#2941): the desk's view on one ticker, behind the dashboard login, one strict query key; and
POST /api/lookup/rate (step D): "Rate this now", the owner's session only (the model call stubbed: no paid call)."""
import base64
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'terminal'))  # the service's own modules
import scheduler  # noqa: E402
import service  # noqa: E402
from lab.core import desk_db  # noqa: E402
from lab.ratings import store  # noqa: E402
from lab.trading import live  # noqa: E402
from tests import fsguard, netguard  # noqa: E402
from lab.ratings import on_demand  # noqa: E402
from ops.jobs import common, ratings_fallback  # noqa: E402
from tests.ratings.test_on_demand import OW  # noqa: E402
from tests.ratings.test_ratings_fallback import Fake, bars  # noqa: E402
from tests.ratings.test_store import rating  # noqa: E402

netguard.install()
fsguard.pin_live_paths()

PASSWORD = 'fixture-password-with-32-characters'
AUTH = 'Basic ' + base64.b64encode(('desk:' + PASSWORD).encode()).decode()


class LookupApi(unittest.TestCase):
    def setUp(self):
        once = patch.object(scheduler, '_WORKER', None)
        once.start()
        self.addCleanup(once.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        con = desk_db.connect(d / 'desk.sqlite')
        store.ingest(con, {'ratings': [rating('MSFT', at='2026-11-20T01:30:00Z')]})
        con.close()
        (d / 'state.json').write_text(json.dumps({'sleeves': {'etf-sma-trend': {'shares': {'MSFT': 3}}}}))
        for p in (patch.dict(os.environ, {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'LAB_LIVE_DIR': self.dir.name}),
                  patch.object(live, 'STATE_DIR', d)):
            p.start()
            self.addCleanup(p.stop)
        server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        self.base = f'http://127.0.0.1:{server.server_port}'

    def get(self, path, auth=True):
        req = urllib.request.Request(self.base + path, headers={'Authorization': AUTH} if auth else {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_a_ticker_answers_with_its_rating_action_and_holders(self):
        code, body = self.get('/api/lookup?symbol=msft')
        self.assertEqual(code, 200)
        self.assertEqual((body['symbol'], body['label'], body['rating']['rating']), ('MSFT', store.LABEL, 'OW'))
        self.assertEqual(body['position']['owners'], ['etf-sma-trend'])
        self.assertIn(body['action']['code'], ('switch_off', 'buys_next_rebalance'))
        self.assertEqual(body['decisions']['status'], 'not recorded')
        self.assertEqual(self.get('/api/lookup?symbol=BTC%2FUSD')[0], 200)  # a pair is a valid symbol

    def test_a_bad_symbol_an_extra_key_or_no_login_is_refused(self):
        self.assertEqual(self.get('/api/lookup?symbol=not-a-ticker')[0], 400)
        self.assertEqual(self.get('/api/lookup')[0], 400)
        self.assertEqual(self.get('/api/lookup?symbol=MSFT&x=1')[0], 400)
        self.assertEqual(self.get('/api/lookup?symbol=MSFT', auth=False)[0], 401)

    def test_the_body_stays_small(self):
        code, body = service.api_lookup('symbol=MSFT')
        self.assertEqual(code, 200)
        self.assertLess(len(json.dumps(body)), 6_000)  # one name's view: the page reads it whole

    def test_it_is_in_the_api_contract(self):
        self.assertIn('/api/lookup', service.api_spec()['paths'])


class LookupRate(unittest.TestCase):
    """The first dashboard write outside /auth/*: owner cookie, same origin, CSRF, exactly {"symbol"}; viewers, guests,
    Basic and the tokens stay read-only and reach no model call."""
    CODEX = 'fixture-codex-viewer-password-with-32-chars'
    ANALYST = 'fixture-analyst-token-with-32-characters'

    def setUp(self):
        once = patch.object(scheduler, '_WORKER', None)
        once.start()
        self.addCleanup(once.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.db = d / 'desk.sqlite'
        (d / 'state.json').write_text(json.dumps({'sleeves': {}}))
        self.fakes = []
        real = ratings_fallback.rate_now

        def stubbed(symbol, **kw):  # the service's own call, with a stubbed model and fixture bars
            fake = Fake(OW)
            self.fakes.append(fake)
            return real(symbol, cfg=common.LLMConfig(api_key='test', budget_usd=6.5), llm=common.OneCall(fake),
                        bars=bars, **kw)
        server = ThreadingHTTPServer(('127.0.0.1', 0), service.Handler)
        self.origin = f'http://127.0.0.1:{server.server_port}'
        env = {'DESK_DASHBOARD_PASSWORD': PASSWORD, 'LAB_LIVE_DIR': self.dir.name, 'DESK_AUTH_ORIGIN': self.origin,
               'DESK_AUTH_LEGACY_BASIC': '1', 'DESK_ANALYST_TOKEN': self.ANALYST, 'STAGING': '',
               'DESK_CODEX_PASSWORD_HASH': service.auth.password_hash(self.CODEX, b'0123456789abcdef')}
        for p in (patch.dict(os.environ, env), patch.object(service, 'DEV', False), patch.object(service, 'LIFECYCLE', None),
                  patch.object(service, 'AUTH', service.auth.AuthManager(allow_loopback_http=True, state_dir=d / 'auth')),
                  patch.object(live, 'STATE_DIR', d), patch.object(ratings_fallback, 'rate_now', stubbed)):
            p.start()
            self.addCleanup(p.stop)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        self.port = server.server_port

    def call(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            if body is not None:
                headers = {'Content-Type': 'application/json', **(headers or {})}
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, json.loads(r.read() or b'null')
        finally:
            conn.close()

    def login(self, name='desk', password=PASSWORD):
        body = json.dumps({'username': name, 'password': password}).encode()
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            conn.request('POST', '/auth/login', body=body, headers={'Origin': self.origin, 'X-Desk-Login': '1',
                                                                    'Content-Type': 'application/json'})
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 200, name)
            cookie = {'Cookie': r.headers['Set-Cookie'].split(';', 1)[0]}
        finally:
            conn.close()
        csrf = self.call('GET', '/auth/session', cookie)[1]['csrf']
        return {**cookie, 'Origin': self.origin, 'X-CSRF-Token': csrf}

    def rate(self, who, doc=None, raw=None):
        return self.call('POST', '/api/lookup/rate', who, raw if raw is not None else json.dumps({'symbol': 'zzzt'} if doc is None else doc).encode())

    def calls(self):
        con = common.connect(self.db)
        try:
            return con.execute('SELECT COUNT(*) FROM job_runs WHERE job = ?', (on_demand.JOB,)).fetchone()[0]
        finally:
            con.close()

    def test_the_owner_rates_a_name_and_the_lookup_shows_it_labelled_on_demand(self):
        owner = self.login()
        code, body = self.rate(owner)
        self.assertEqual((code, body['rating']['symbol'], body['label'], body['used']), (200, 'ZZZT', on_demand.LABEL, 1))
        code, view = self.call('GET', '/api/lookup?symbol=ZZZT', {'Cookie': owner['Cookie']})
        self.assertEqual(code, 200)
        self.assertIsNone(view['rating'])  # the book's rating: none, so the sleeve's action is unchanged
        self.assertEqual(view['action']['would']['code'] if 'would' in view['action'] else view['action']['code'], 'no_rating')
        part = view['on_demand']
        self.assertEqual((part['rating']['rating'], part['label'], part['used'], part['left'], part['eligible']),
                         ('OW', on_demand.LABEL, 1, 4, True))

    def test_viewers_guests_basic_tokens_and_foreign_or_forged_requests_are_refused_without_a_call(self):
        owner = self.login()
        viewer = self.login('codex', self.CODEX)
        made = self.call('POST', '/auth/guests', owner, json.dumps({'label': 'Visitor'}).encode())[1]
        guest = self.login(made['username'], made['password'])
        cases = {
            'viewer': (viewer, 403), 'guest': (guest, 403),
            'basic': ({'Authorization': AUTH, 'Origin': self.origin}, 401),
            'analyst token': ({'Authorization': 'Bearer ' + self.ANALYST, 'Origin': self.origin}, 400),
            'no login': ({'Origin': self.origin}, 401),
            'no origin': ({k: v for k, v in owner.items() if k != 'Origin'}, 400),
            'foreign origin': ({**owner, 'Origin': 'https://evil.example'}, 403),
            'cross-site fetch': ({**owner, 'Sec-Fetch-Site': 'cross-site'}, 403),
            'no csrf': ({k: v for k, v in owner.items() if k != 'X-CSRF-Token'}, 403),
            'wrong csrf': ({**owner, 'X-CSRF-Token': 'x' * 43}, 403),
        }
        for name, (headers, status) in cases.items():
            self.assertEqual(self.rate(headers)[0], status, name)
        for doc in ({'symbol': 'ZZZT', 'extra': '1'}, {}, {'symbol': 5}):
            self.assertEqual(self.rate(owner, doc)[0], 400, doc)
        self.assertEqual(self.rate(owner, raw=b'{"symbol": "ZZZT", "symbol": "ZZZU"}')[0], 400)  # duplicate key
        self.assertEqual(self.call('POST', '/api/lookup/rate?symbol=ZZZT', owner, b'{"symbol": "ZZZT"}')[0], 400)
        self.assertEqual(self.rate(owner, {'symbol': 'not a ticker'})[0], 400)
        self.assertEqual((self.calls(), sum(f.calls for f in self.fakes)), (0, 0))
        for who in (viewer, guest):  # read-only holds: they still read the lookup, and wrote nothing
            self.assertEqual(self.call('GET', '/api/lookup?symbol=ZZZT', {'Cookie': who['Cookie']})[0], 200)

    def test_a_book_name_is_refused_and_the_cap_holds_over_http(self):
        owner = self.login()
        self.assertEqual(self.rate(owner, {'symbol': 'MSFT'})[1]['error'], 'in_book')
        with patch.dict(os.environ, {'RATINGS_ON_DEMAND_PER_DAY': '1'}):
            self.assertEqual(self.rate(owner)[0], 200)
            code, body = self.rate(owner)
        self.assertEqual((code, body['error']), (429, 'daily_cap'))
        self.assertEqual([f.calls for f in self.fakes], [0, 1, 0])  # the book name and the second: refused before the call

    def test_staging_refuses_before_reading_anything(self):
        with patch.dict(os.environ, {'STAGING': '1'}):
            self.assertEqual(self.rate(self.login())[1]['error'], 'staging')
        self.assertEqual(self.fakes, [])

    def test_it_is_in_the_api_contract_as_a_dashboard_write(self):
        post = service.api_spec()['paths']['/api/lookup/rate']['post']
        self.assertEqual(post['security'], service.openapi.SECURITY['dashboard'])


if __name__ == '__main__':
    unittest.main()
