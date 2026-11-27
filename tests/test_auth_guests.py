"""Guest logins (#3256): the owner creates, lists and revokes 24-hour read-only logins; never real credentials."""
import base64
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from terminal import auth
from tests.test_auth import ANALYST, CODEX, ORIGIN, OWNER, AdapterTests, body_headers, cookie, headers


class GuestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.codex_hash = auth.password_hash(CODEX, b'0123456789abcdef')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / 'auth'
        self.env = {'DESK_DASHBOARD_PASSWORD': OWNER, 'DESK_CODEX_PASSWORD_HASH': self.codex_hash,
                    'DESK_ANALYST_TOKEN': ANALYST, 'DESK_AUTH_ORIGIN': ORIGIN}
        self.now, self.wall = 1000.0, 1_800_000_000.0
        self.manager = self.start()
        self.owner = cookie(self.login('desk', OWNER))
        self.csrf = self.state(self.owner).body['csrf']

    def start(self):
        """A new process: the monotonic clock restarts, the wall clock keeps going."""
        self.now = 50.0
        return auth.AuthManager(self.env, clock=lambda: self.now, state_dir=self.dir, wall=lambda: self.wall)

    def advance(self, seconds):
        self.now += seconds
        self.wall += seconds

    def login(self, name, password, client='test', cookie_value=None):
        body = json.dumps({'username': name, 'password': password}).encode()
        h = body_headers(body)
        if cookie_value:
            h['Cookie'] = cookie_value
        return self.manager.response('POST', '/auth/login', h, body, client)

    def state(self, value):
        return self.manager.response('GET', '/auth/session', headers(Cookie=value))

    def post(self, path, doc, session=None, csrf=None, **extra):
        body = json.dumps(doc).encode()
        h = body_headers(body, **extra)
        del h['X-Desk-Login']
        if session is not False:
            h['Cookie'] = session or self.owner
        if csrf is not False:
            h['X-CSRF-Token'] = csrf or self.csrf
        return self.manager.response('POST', path, h, body, 'owner-pc')

    def create(self, label='Dana from the fund', **kw):
        return self.post('/auth/guests', {'label': label}, **kw)

    def revoke(self, username, **kw):
        return self.post('/auth/guests/revoke', {'username': username}, **kw)

    def listing(self, session=None):
        return self.manager.response('GET', '/auth/guests', headers(Cookie=session or self.owner))

    def guest(self, label='Dana from the fund'):
        made = self.create(label)
        self.assertEqual(made.status, 200, made.body)
        return made.body['username'], made.body['password']

    def audit(self):
        return [json.loads(line) for line in (self.dir / 'guest_audit.jsonl').read_text().splitlines()]

    # Authorization

    def test_owner_creates_lists_and_revokes(self):
        name, password = self.guest()
        self.assertRegex(name, r'^guest-[a-z0-9]{6}$')
        self.assertEqual(len(password), 32)
        listed = self.listing()
        self.assertEqual(listed.status, 200)
        self.assertEqual(listed.body['active'], 1)
        row = listed.body['guests'][0]
        self.assertEqual((row['username'], row['label'], row['expires_in_s'], row['sessions']),
                         (name, 'Dana from the fund', 24 * 3600, 0))
        self.assertEqual(self.revoke(name).body, {'ok': True, 'username': name, 'already_revoked': False,
                                                  'sessions_ended': 0})
        self.assertEqual(self.revoke(name).body['already_revoked'], True)
        self.assertEqual(self.listing().body['active'], 0)
        self.assertEqual(self.revoke('guest-zzzzzz').status, 404)

    def test_only_an_owner_cookie_session_manages_guests(self):
        name, password = self.guest()
        viewer = cookie(self.login('codex', CODEX))
        guest = cookie(self.login(name, password))
        for value, status in ((viewer, 403), (guest, 403)):
            csrf = self.state(value).body['csrf']
            self.assertEqual(self.listing(value).status, status)
            self.assertEqual(self.create(session=value, csrf=csrf).status, status)
            self.assertEqual(self.revoke(name, session=value, csrf=csrf).status, status)
        anonymous = self.manager.response('GET', '/auth/guests', headers())
        self.assertEqual((anonymous.status, anonymous.body), (401, {'error': 'authentication_required'}))
        self.assertEqual(self.create(session=False, csrf=False).status, 401)
        basic = 'Basic ' + base64.b64encode(('desk:' + OWNER).encode()).decode()
        self.assertEqual(self.manager.response('GET', '/auth/guests', headers(Authorization=basic)).status, 401)
        self.assertEqual(self.create(session=False, csrf=False, Authorization=basic).status, 401)
        # The analyst bearer never reaches the session check: a mixed or bearer credential is refused as ambiguous.
        bearer = self.manager.response('GET', '/auth/guests', headers(Authorization='Bearer ' + ANALYST))
        self.assertEqual((bearer.status, bearer.body), (400, {'error': 'ambiguous_credentials'}))
        self.assertEqual(self.listing().body['active'], 1)

    def test_a_post_needs_the_session_csrf_and_same_origin(self):
        self.assertEqual(self.create(csrf=False).status, 403)
        self.assertEqual(self.create(csrf='x' * 43).status, 403)
        self.assertEqual(self.create(Origin='https://evil.example').status, 403)
        self.assertEqual(self.create(label='').status, 400)
        self.assertEqual(self.create(label='x' * 41).status, 400)
        self.assertEqual(self.create(label='tab\there').status, 400)
        self.assertEqual(self.listing().body['active'], 0)
        self.assertEqual(self.manager.response('PUT', '/auth/guests', headers(Cookie=self.owner)).headers['Allow'],
                         'GET, POST')
        self.assertEqual(self.manager.response('GET', '/auth/guests/revoke', headers()).status, 405)

    def test_the_password_is_shown_once_and_never_listed(self):
        name, password = self.guest()
        stored = json.loads((self.dir / 'guests.json').read_text())['guests'][name]
        text = json.dumps(self.listing().body)
        self.assertNotIn(password, text)
        self.assertNotIn(stored['hash'], text)
        self.assertNotIn('password', text)
        self.assertNotIn(password, (self.dir / 'guests.json').read_text())
        self.assertEqual((self.dir / 'guests.json').stat().st_mode & 0o777, 0o600)

    # Sign-in

    def test_a_guest_reads_the_dashboard_and_nothing_else(self):
        name, password = self.guest()
        result = self.login(name, password)
        self.assertEqual((result.status, result.body['principal']), (200, 'guest'))
        value = cookie(result)
        state = self.state(value).body
        self.assertEqual((state['principal'], state['role'], state['scope']), ('guest', 'guest', 'dashboard:read'))
        self.assertEqual(state['expires_in_s'], 3600)
        self.assertEqual(self.manager.authorize(headers(Cookie=value), 'GET', '/api/desk'), 'guest:' + name)
        self.assertIsNone(self.manager.authorize(headers(Cookie=value), 'GET', '/api/inbox'))
        for method in ('POST', 'PUT', 'DELETE'):
            self.assertIsNone(self.manager.authorize(headers(Cookie=value), method, '/api/desk'))
        self.assertEqual(self.listing().body['guests'][0]['sessions'], 1)

    def test_a_guest_session_never_outlives_the_guest(self):
        name, password = self.guest()
        self.advance(24 * 3600 - 600)
        result = self.login(name, password)
        self.assertIn('Max-Age=600', result.headers['Set-Cookie'])
        value = cookie(result)
        self.advance(599)
        self.assertTrue(self.state(value).body['authenticated'])
        self.advance(2)
        self.assertFalse(self.state(value).body['authenticated'])
        self.assertEqual(self.login(name, password).status, 401)
        self.assertEqual(self.audit()[-1]['event'], 'guest_login_refused_expired')

    def test_wall_clock_expiry_holds_even_if_the_monotonic_clock_lags(self):
        name, password = self.guest()
        self.advance(24 * 3600 - 1800)
        value = cookie(self.login(name, password))
        self.wall += 1801  # a suspended VM: wall time moved, monotonic did not
        self.assertFalse(self.state(value).body['authenticated'])

    def test_a_restart_keeps_guests_and_never_extends_them(self):
        name, password = self.guest()
        value = cookie(self.login(name, password))
        self.advance(600)
        self.manager = self.start()
        self.assertTrue(self.state(value).body['authenticated'])
        self.assertEqual(self.listing().body['guests'][0]['expires_in_s'], 24 * 3600 - 600)
        self.advance(24 * 3600 - 600 + 1)
        self.manager = self.start()
        self.assertEqual(self.login(name, password).status, 401)
        doc = json.loads((self.dir / 'guests.json').read_text())
        doc['guests'][name]['expires'] += 10 * 24 * 3600  # an edited file cannot lengthen the 24 hours
        (self.dir / 'guests.json').write_text(json.dumps(doc))
        self.manager = self.start()
        self.assertEqual(self.login(name, password).status, 401)

    def test_revoke_ends_live_sessions_and_refuses_the_next_sign_in(self):
        name, password = self.guest()
        first, second = cookie(self.login(name, password)), cookie(self.login(name, password))
        other_name, other_password = self.guest('Other')
        other = cookie(self.login(other_name, other_password))
        self.assertEqual(self.revoke(name).body['sessions_ended'], 2)
        for value in (first, second):
            self.assertIsNone(self.manager.authorize(headers(Cookie=value), 'GET', '/'))
        self.assertEqual(self.manager.authorize(headers(Cookie=other), 'GET', '/'), 'guest:' + other_name)
        self.assertEqual(self.login(name, password).status, 401)
        self.assertEqual(self.audit()[-1]['event'], 'guest_login_refused_revoked')
        self.manager = self.start()
        self.assertEqual(self.login(name, password).status, 401)

    def test_wrong_passwords_are_rate_limited_and_unknown_names_still_hash(self):
        name, _ = self.guest()
        for _ in range(auth.CLIENT_ATTEMPTS):
            self.assertEqual(self.login(name, 'w' * 32, client='guesser').status, 401)
        self.assertEqual(self.login(name, 'w' * 32, client='guesser').status, 429)
        self.assertEqual(self.login('guest-abcdef', 'w' * 32, client='guesser').status, 429)  # one bucket for guests
        self.assertEqual(self.login('desk', OWNER, client='guesser').status, 200)  # the owner's bucket is separate
        hashed = []
        original = auth.Credential.matches

        def spy(credential, password):
            hashed.append(credential.salt is not None)
            return original(credential, password)

        with patch.object(auth.Credential, 'matches', new=spy):
            self.assertEqual(self.login('guest-nobody', 'w' * 32, client='other').status, 401)
        self.assertEqual(hashed, [True])

    def test_caps_on_guests_creates_and_sessions(self):
        made = [self.guest(f'g{i}') for i in range(auth.GUEST_MAX_ACTIVE)]
        full = self.create('one more')
        self.assertEqual((full.status, full.body['error']), (429, 'guest_limit'))
        self.assertIn('Retry-After', full.headers)
        self.assertFalse(self.listing().body['can_create'])
        self.revoke(made[0][0])
        hourly = self.create('one more')  # an active place is free, but 20 were created this hour
        self.assertEqual((hourly.status, hourly.body['error']), (429, 'guest_rate_limited'))
        self.advance(3601)
        self.assertEqual(self.create('next hour').status, 200)
        name, password = made[1]
        for _ in range(auth.GUEST_SESSIONS_EACH):
            self.assertEqual(self.login(name, password).status, 200)
        self.assertEqual(self.login(name, password).body, {'error': 'session_capacity'})

    def test_total_guest_sessions_are_capped_below_the_owners_capacity(self):
        with patch.object(auth, 'GUEST_MAX_SESSIONS', 2):
            a, b, c = self.guest('a'), self.guest('b'), self.guest('c')
            self.assertEqual(self.login(*a).status, 200)
            self.assertEqual(self.login(*b).status, 200)
            self.assertEqual(self.login(*c).status, 503)
            self.assertEqual(self.login('desk', OWNER).status, 200)

    # Store and audit

    def test_each_event_writes_one_line_and_no_secret_anywhere(self):
        with self.assertLogs('desk.auth', logging.INFO) as logs:
            name, password = self.guest()
            value = cookie(self.login(name, password, client='203.0.113.9'))
            self.login(name, 'w' * 32)
            self.revoke(name)
            self.login(name, password)
            self.advance(25 * 3600)
            self.login(self.guest('later')[0], 'w' * 32)
        rows = self.audit()
        self.assertEqual([r['event'] for r in rows], ['guest_created', 'guest_login_ok', 'guest_login_failed',
                                                      'guest_revoked', 'guest_login_refused_revoked',
                                                      'guest_created', 'guest_login_failed'])
        for row in rows:
            self.assertEqual(set(row), {'ts', 'event', 'guest', 'label', 'client'})
        self.assertEqual(rows[1]['client'], '203.0.113.9')
        stored = json.loads((self.dir / 'guests.json').read_text())['guests'][name]['hash']
        text = (self.dir / 'guest_audit.jsonl').read_text() + '\n'.join(logs.output)
        for secret in (password, stored, stored.split('$')[2], value.split('=', 1)[1], self.csrf, OWNER):
            self.assertNotIn(secret, text)
        self.assertEqual((self.dir / 'guest_audit.jsonl').stat().st_mode & 0o777, 0o600)
        listed = self.listing().body['audit']
        self.assertEqual(listed[0]['event'], 'guest_login_failed')  # newest first
        self.manager = self.start()
        self.assertEqual(self.listing(cookie(self.login('desk', OWNER))).body['audit'], listed)

    def test_free_text_typed_as_a_username_is_never_logged(self):
        self.login('guest-My Secret Pass', 'w' * 32)
        self.assertEqual(self.audit()[-1]['guest'], 'unknown')

    def test_the_audit_log_rotates_at_its_size_and_keeps_one_old_file(self):
        with patch.object(auth, 'GUEST_AUDIT_MAX_BYTES', 400):
            for i in range(12):
                self.login('guest-abcdef', 'w' * 32, client=f'c{i}')
        files = sorted(p.name for p in self.dir.iterdir() if p.name.startswith('guest_audit'))
        self.assertEqual(files, ['guest_audit.jsonl', 'guest_audit.jsonl.1'])
        self.assertLessEqual((self.dir / 'guest_audit.jsonl').stat().st_size, 400)

    def test_old_rows_leave_the_store_after_a_week(self):
        name, _ = self.guest()
        self.advance(24 * 3600 + auth.GUEST_RETAIN_SECONDS)
        self.assertEqual(self.listing(cookie(self.login('desk', OWNER))).status, 200)
        self.assertNotIn(name, json.loads((self.dir / 'guests.json').read_text())['guests'])

    def test_a_corrupt_or_unknown_store_means_no_guests(self):
        name, password = self.guest()
        good = (self.dir / 'guests.json').read_text()
        for text in ('{not json', json.dumps({'v': 2, 'guests': {}}), json.dumps({'v': 1, 'guests': []}),
                     good.replace('scrypt-v1$', 'scrypt-v9$')):
            with self.subTest(text=text[:20]):
                (self.dir / 'guests.json').write_text(text)
                self.manager = self.start()
                self.assertEqual(self.login(name, password).status, 401)

    def test_the_http_adapter_reads_the_guest_bodies(self):
        name, _ = self.guest()
        for path, doc in (('/auth/guests', {'label': 'Via the adapter'}), ('/auth/guests/revoke', {'username': name})):
            body = json.dumps(doc).encode()
            h = body_headers(body, Cookie=self.owner, **{'X-CSRF-Token': self.csrf})
            del h['X-Desk-Login']
            handler = AdapterTests.Handler(path, h, body)
            auth.handle(handler, self.manager)
            self.assertEqual(handler.output[0], 200, handler.output[1])
            self.assertTrue(handler.close_connection)

    def test_without_a_state_dir_guests_stay_in_memory(self):
        self.manager = auth.AuthManager(self.env, clock=lambda: self.now, wall=lambda: self.wall)
        self.owner = cookie(self.login('desk', OWNER))
        self.csrf = self.state(self.owner).body['csrf']
        name, password = self.guest()
        self.assertEqual(self.login(name, password).status, 200)
        self.assertEqual(self.listing().body['audit'][0]['event'], 'guest_login_ok')


if __name__ == '__main__':
    unittest.main()
